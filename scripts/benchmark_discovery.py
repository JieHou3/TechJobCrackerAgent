"""Run reproducible synthetic discovery sweeps without public network or model calls."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import sys
import tempfile
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter

import httpx

from intent_job_agent.boards import BoardSpec
from intent_job_agent.config import Settings
from intent_job_agent.discovery_service import collect_once
from intent_job_agent.store import Store


def peak_rss() -> int | None:
    if sys.platform == "win32":

        class Counters(ctypes.Structure):
            _fields_ = [
                ("size", ctypes.c_uint32),
                ("faults", ctypes.c_uint32),
                ("peak", ctypes.c_size_t),
                ("working", ctypes.c_size_t),
                ("peak_paged", ctypes.c_size_t),
                ("paged", ctypes.c_size_t),
                ("peak_nonpaged", ctypes.c_size_t),
                ("nonpaged", ctypes.c_size_t),
                ("pagefile", ctypes.c_size_t),
                ("peak_pagefile", ctypes.c_size_t),
            ]

        data = Counters()
        data.size = ctypes.sizeof(data)
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        if ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(handle), ctypes.byref(data), data.size):
            return data.peak
        return None
    import resource

    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == "darwin" else rss * 1024


def benchmark(base: Path, sources: int, per_board: int) -> dict:
    configured = Settings.load(Path(__file__).resolve().parents[1] / "configs/default.yaml")
    storage = configured.storage.model_copy(update={"data_dir": str(base), "db_path": str(base / "scale.sqlite")})
    settings = configured.model_copy(update={"storage": storage})
    requests = 0
    boards = [
        BoardSpec(provider="greenhouse", board=f"synthetic-{i}", company=f"Synthetic Employer {i}")
        for i in range(sources)
    ]

    def response(request):
        nonlocal requests
        requests += 1
        board = int(request.url.path.split("/")[-2].split("-")[-1])
        jobs = [
            {
                "id": board * per_board + i + 1,
                "absolute_url": f"https://careers.example/jobs/{board * per_board + i + 1}",
                "title": f"Synthetic Data Engineer {i}",
                "location": {"name": "Seattle, WA"},
                "content": "<p>Synthetic description of work with production datasets.</p>",
            }
            for i in range(per_board)
        ]
        return httpx.Response(200, json={"jobs": jobs, "meta": {"total": len(jobs)}})

    now = datetime(2026, 12, 11, 18, tzinfo=UTC)
    phases = []
    store = Store(storage.db_path, settings)
    with closing(store.db), httpx.Client(transport=httpx.MockTransport(response)) as client:
        for _ in range(2):
            start = perf_counter()
            report = collect_once(store, boards, clock=lambda now=now: now, http_client=client)
            elapsed = perf_counter() - start
            phases.append(
                {
                    "seconds": round(elapsed, 2),
                    "source_runs": len(report["sources"]),
                    "events": len(report["events"]),
                    "outcome": report["status"],
                    "rss_bytes": peak_rss(),
                }
            )
            assert report["status"] == "success"
            del report
            now += timedelta(minutes=30)
        unique = store.db.execute("SELECT count(*) FROM jobs").fetchone()[0]
        pending = store.db.execute("SELECT count(*) FROM analysis_queue").fetchone()[0]
    assert sources * per_board == unique == pending == phases[0]["events"]
    assert phases[1]["events"] == 0 and requests == 2 * sources
    return {
        "synthetic": True,
        "sources": sources,
        "jobs": unique,
        "pending": pending,
        "http_mock_requests": requests,
        "network_requests": 0,
        "model_calls": 0,
        "python": platform.python_version(),
        "os": platform.system(),
        "cpu_threads": os.cpu_count(),
        "cpu": platform.processor(),
        "passes": phases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=int, default=200)
    parser.add_argument("--per-board", type=int, default=250)
    args = parser.parse_args()
    if min(args.sources, args.per_board) < 1:
        parser.error("sources and per-board must be positive")
    with tempfile.TemporaryDirectory(prefix="discovery-synthetic-scale-") as temp:
        print(json.dumps(benchmark(Path(temp), args.sources, args.per_board)))


if __name__ == "__main__":
    main()
