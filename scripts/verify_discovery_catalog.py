"""Select public board candidates from local curated snapshots and optionally verify them."""

from __future__ import annotations

import argparse
import json
import re
import tempfile
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from intent_job_agent.boards import BoardSpec
from intent_job_agent.config import Settings
from intent_job_agent.discovery_schedule import RequestBudget
from intent_job_agent.discovery_service import _root_url, collect_once
from intent_job_agent.discovery_store import scope_key
from intent_job_agent.network_experience import FETCH_PREFLIGHT
from intent_job_agent.source_catalog import US_STATES_AND_DC, Catalog, Source, load_catalog
from intent_job_agent.store import Store

HOSTS = {
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "jobs.ashbyhq.com": "ashby",
    "jobs.lever.co": "lever",
}
PUBLIC_BOARD_HOSTS = {
    "greenhouse": "job-boards.greenhouse.io",
    "ashby": "jobs.ashbyhq.com",
    "lever": "jobs.lever.co",
}
FAMILIES = {
    "ai": re.compile(r"\b(ai|machine learning|ml|forward[- ]deployed|research engineer)\b", re.I),
    "applied": re.compile(r"\b(data scien\w*|applied scien\w*|data analy\w*|research scientist)\b", re.I),
    "industrial": re.compile(r"\b(semiconductor|yield|manufactur\w*|process engineer|metrology|robotics)\b", re.I),
    "data_platform": re.compile(r"\b(data engine\w*|data platform|analytics engine\w*|data infra\w*)\b", re.I),
}
US = re.compile(r",\s*(?:" + "|".join(US_STATES_AND_DC) + r")\b|\b(?:United States|Remote in USA)\b", re.I)
TOKEN = re.compile(r"[A-Za-z0-9_-]{1,128}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


@dataclass
class Candidate:
    company: str
    board: BoardSpec
    role_families: set[str] = field(default_factory=set)
    post_keys: set[str] = field(default_factory=set)


def _company_id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")[:80].rstrip("-")


def posting_identity(value: str) -> tuple[str, str, str] | None:
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.netloc not in HOSTS:
            return None
    except ValueError:
        return None
    kind = HOSTS[url.netloc]
    parts = url.path.strip("/").split("/")
    if not parts or not TOKEN.fullmatch(parts[0]):
        return None
    if kind == "greenhouse" and len(parts) == 3 and parts[1] == "jobs" and parts[2].isascii() and parts[2].isdigit():
        return kind, parts[0], parts[-1]
    public_path = len(parts) == 2 or (len(parts) == 3 and parts[2] in {"apply", "application"})
    if kind != "greenhouse" and public_path and UUID.fullmatch(parts[1]):
        return kind, parts[0], parts[1].casefold()
    return None


def _read_rows(path: Path):
    with path.open("rb") as stream:
        data = stream.read(32 * 1024 * 1024 + 1)
    if len(data) > 32 * 1024 * 1024:
        raise ValueError(f"Snapshot exceeds 32 MiB: {path.name}")
    rows = json.loads(data)
    if not isinstance(rows, list):
        raise ValueError(f"Expected a listings array: {path.name}")
    return rows


def candidates(paths: list[Path], existing: Catalog) -> list[Candidate]:
    occupied_tenants = {(s.provider, s.board.casefold()) for s in existing.sources}
    occupied_names = {s.company_id for s in existing.sources} | {_company_id(s.company) for s in existing.sources}
    grouped = defaultdict(dict)
    for path in paths:
        for row in _read_rows(path):
            if not isinstance(row, dict) or row.get("active") is not True or row.get("is_visible", True) is not True:
                continue
            raw_url, company, title, locations = (row.get(k) for k in ("url", "company_name", "title", "locations"))
            if not all(isinstance(v, str) for v in (raw_url, company, title)) or not isinstance(locations, list):
                continue
            name_key = _company_id(company)
            if (
                not name_key
                or name_key in occupied_names
                or not any(isinstance(loc, str) and US.search(loc) for loc in locations)
            ):
                continue
            tenant = posting_identity(raw_url)
            roles = {role for role, pattern in FAMILIES.items() if pattern.search(title)}
            if not tenant or not roles or (tenant[0], tenant[1].casefold()) in occupied_tenants:
                continue
            provider, board, post_id = tenant
            # Inconsistent company/tenant labels from third-party snapshots need manual resolution.
            compact_name, compact_board = name_key.replace("-", ""), _company_id(board).replace("-", "")
            if min(len(compact_name), len(compact_board)) < 5 or (
                compact_name not in compact_board and compact_board not in compact_name
            ):
                continue
            candidate = grouped[provider, board.casefold()].setdefault(
                name_key, Candidate(company, BoardSpec(provider=provider, board=board, company=company))
            )
            candidate.role_families.update(roles)
            candidate.post_keys.add(post_id)
    distinct = [next(iter(group.values())) for group in grouped.values() if len(group) == 1]
    distinct.sort(
        key=lambda item: (-len(item.post_keys), -len(item.role_families), item.company.casefold(), item.board.board)
    )
    unique = {}
    for item in distinct:
        unique.setdefault(_company_id(item.company), item)
    return list(unique.values())


def verify(selected: list[Candidate], directory: Path) -> dict:
    settings = Settings.load(Path(__file__).resolve().parents[1] / "configs/default.yaml")
    temp = settings.storage.model_copy(update={"data_dir": str(directory), "db_path": str(directory / "seed.sqlite")})
    settings = settings.model_copy(update={"storage": temp})
    per_scope = {scope_key(item.board): item for item in selected}
    token = FETCH_PREFLIGHT.set(RequestBudget(settings.discovery.schedule, time.monotonic, time.sleep))
    store = Store(temp.db_path, settings)
    accepted, rejected = [], []
    try:
        with closing(store.db), httpx.Client() as client:
            result = collect_once(store, [item.board for item in selected], http_client=client)
            zone = ZoneInfo(settings.discovery.schedule.timezone)
            at = datetime.fromisoformat(result["started_at"]).astimezone(zone).date()
            for source in result["sources"]:
                candidate = per_scope[source["scope"]]
                links = {
                    key[2]
                    for row in store.db.execute("SELECT url FROM discovery_job_links WHERE scope=?", (source["scope"],))
                    if (key := posting_identity(row["url"]))
                    and key[0] == candidate.board.provider
                    and key[1].casefold() == candidate.board.board.casefold()
                }
                matches = candidate.post_keys & links
                if source["status"] != "complete" or not matches:
                    rejected.append(
                        {
                            "company": candidate.company,
                            "provider": candidate.board.provider,
                            "board": candidate.board.board,
                            "reason": source.get("error") or "no_seed_link_match",
                        }
                    )
                    continue
                board = candidate.board
                configured = Source(
                    company_id=_company_id(candidate.company),
                    company=candidate.company,
                    provider=board.provider,
                    board=board.board,
                    official_careers_url=f"https://{PUBLIC_BOARD_HOSTS[board.provider]}/{board.board}",
                    verification_url=_root_url(board),
                    verified_at=at,
                    verification_status="verified",
                    role_families=tuple(sorted(candidate.role_families)),
                    enabled=True,
                )
                accepted.append(
                    {
                        "source": configured.model_dump(mode="json"),
                        "received": source["received"],
                        "seed_links_matched": len(matches),
                    }
                )
    finally:
        FETCH_PREFLIGHT.reset(token)
    return {"tested": len(selected), "accepted": accepted, "rejected": rejected}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, action="append", required=True)
    parser.add_argument("--limit", type=int, default=65, choices=range(1, 101), metavar="1..100")
    parser.add_argument("--verify", action="store_true", help="request the selected official boards with throttling")
    args = parser.parse_args()
    all_candidates = candidates(args.snapshot, load_catalog(args.inventory))
    selected = all_candidates[: args.limit]
    if args.verify and selected:
        with tempfile.TemporaryDirectory(prefix="discovery-seed-verification-") as temp:
            print(json.dumps({"distinct_candidates": len(all_candidates)} | verify(selected, Path(temp))))
    else:
        print(
            json.dumps(
                {
                    "distinct_candidates": len(all_candidates),
                    "selected": [
                        {
                            "company": c.company,
                            "provider": c.board.provider,
                            "board": c.board.board,
                            "roles": sorted(c.role_families),
                            "seed_links": len(c.post_keys),
                        }
                        for c in selected
                    ],
                }
            )
        )


if __name__ == "__main__":
    main()
