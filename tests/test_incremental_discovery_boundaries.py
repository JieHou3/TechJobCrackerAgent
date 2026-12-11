"""Phase 1 boundaries using synthetic HTTP responses, including interrupted board reads."""

import json
from datetime import timedelta

import httpx
import pytest
import yaml

from intent_job_agent import avature, discovery
from intent_job_agent import discovery_store as ledger
from intent_job_agent.boards import BoardSpec
from intent_job_agent.discovery_service import collect_once
from intent_job_agent.domain import Job, Label
from intent_job_agent.workspace import initialize, main

from . import test_incremental_discovery as sample
from .test_discovery import ashby_job, lever_job
from .test_incremental_discovery import BOARD, SECOND, kinds, posting

feed_fixture = sample.feed


def test_nullable_ashby_remote_stays_unknown():
    row = ashby_job(1)
    row["isRemote"] = None
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"jobs": [row]}))
    ) as client:
        [job] = discovery.fetch_board("ashby", "synthetic", company="Synthetic", timeout_seconds=2, client=client)
    assert "is_remote" not in job.attributes


def test_server_error_keeps_last_complete_watermark(feed):
    first = feed.run(BOARD, SECOND, synthetic=[posting(1)], **{"synthetic-second": []})
    result = feed.run(BOARD, SECOND, synthetic=httpx.Response(500))
    assert result["status"] == "partial"
    assert result["sources"][0]["error"] == "http_500"
    assert result["sources"][0]["last_complete_at"] == first["sources"][0]["last_complete_at"]
    assert kinds(result) == []
    assert feed.store.is_open(feed.store.jobs()[0])


@pytest.mark.parametrize("problem", ["http", "loop"])
def test_lever_failure_on_page_four_keeps_previous_membership(feed, problem):
    spec = BoardSpec(provider="lever", board="synthetic")
    broken = False

    def handler(request):
        skip, size = int(request.url.params["skip"]), int(request.url.params["limit"])
        if not broken:
            return httpx.Response(200, json=[lever_job(900)])
        if skip == 3 * size:
            if problem == "http":
                return httpx.Response(500)
            return httpx.Response(200, json=[lever_job(0)])
        return httpx.Response(200, json=[lever_job(i) for i in range(skip, skip + size)])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = collect_once(feed.store, [spec], clock=lambda: feed.now, http_client=client)
        broken = True
        feed.now += timedelta(hours=2)
        for _ in range(2):
            result = collect_once(feed.store, [spec], clock=lambda: feed.now, http_client=client)
            feed.now += timedelta(hours=2)
            assert result["status"] == "failed"
            assert result["sources"][0]["status"] == "incomplete"
            assert result["sources"][0]["pages"] >= 3
            assert result["sources"][0]["last_complete_at"] == first["sources"][0]["last_complete_at"]
            assert result["events"] == []
        assert feed.store.is_open(feed.store.jobs()[0])


def test_avature_detail_retry_and_backfill_budget(feed, monkeypatch):
    spec = BoardSpec(provider="avature", board="https://careers.example.com/en_US/careers")
    jobs = [
        Job(
            id=str(index),
            title=f"Synthetic {index}",
            source="avature",
            board=spec.board,
            tags=[],
            url=f"{spec.board}/JobDetail/Synthetic/{index}",
        )
        for index in (1, 2)
    ]
    seen = []

    def list_site(*args, on_page, **kwargs):
        on_page()
        return jobs

    def details(job, **kwargs):
        seen.append(job.id)
        if len(seen) == 1:
            raise discovery.DiscoveryError("Synthetic detail timeout")
        return job.model_copy(update={"description": "Synthetic full description"})

    settings = feed.store.settings
    feed.store.settings = settings.model_copy(
        update={"discovery": settings.discovery.model_copy(update={"incremental_detail_limit": 1})}
    )
    monkeypatch.setattr(avature, "list_site", list_site)
    monkeypatch.setattr(avature, "read_detail", details)
    first = feed.run(spec)
    assert first["status"] == "success"
    assert first["sources"][0]["detail_pending"] == 2
    assert kinds(feed.run(spec)) == ["changed"]
    report = feed.run(spec)
    assert report["sources"][0]["detail_pending"] == 0
    assert seen == ["1", "2", "1"]
    assert feed.count("analysis_queue") == 2


def test_first_discovery_preserves_label_application_review_and_unregistered_board(feed):
    old = Job(
        id="synthetic-legacy",
        title="ML Engineer",
        tags=[],
        source="greenhouse",
        board="legacy",
        url=posting(1)["absolute_url"],
        description="Old reviewed JD",
    )
    unregistered = old.model_copy(update={"id": "unregistered", "url": posting(2)["absolute_url"]})
    feed.store.add_job(old)
    feed.store.add_job(unregistered)
    feed.store.record_board_snapshot("greenhouse", "legacy", [old.id, unregistered.id])
    label = Label(id="label", job_id=old.id, day="2026-01-05", slot="recommended", value="want")
    feed.store.add_label(label)
    feed.store.list_applications([old.id], "2026-01-05")
    feed.store.set_application_status([old.id], "applied", by_user=True)
    with feed.store.db:
        feed.store.db.execute(
            "INSERT INTO application_form_reviews VALUES (?,?,?,?,?,?)",
            (old.id, 1, "synthetic-question", 2, "approved", "2026-01-05"),
        )
    feed.run(synthetic=[posting(1)])
    report = feed.run(synthetic=[posting(1, text="Revised qualification")])
    assert kinds(report) == ["changed"]
    assert report["events"][0]["already_applied"] is True
    assert report["events"][0]["analysis_pending"] is False
    assert feed.store.label(label.id) == label
    assert feed.count("application_form_reviews") == 1
    assert feed.store.job(old.id) == old
    assert feed.store.is_open(unregistered)
    assert feed.store.applications()[old.id]["status"] == "applied"


def test_discovery_cli_status_is_read_only_and_run_respects_workspace_boundary(tmp_path, capsys):
    root = initialize(tmp_path / "isolated")
    assert main(["discovery", "status", "--workspace", str(root)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "not_run"
    assert not (root / "agent.sqlite").exists()
    assert main(["discovery", "run", "--workspace", str(root)]) == 2
    assert "local-only" in capsys.readouterr().err
    assert not (root / "agent.sqlite").exists()


def test_cli_run_then_status_uses_identical_durable_report(feed, monkeypatch, capsys):
    path = feed.store.path.parent
    settings = feed.store.settings
    config = path / "settings.yaml"
    config.write_text(yaml.safe_dump(settings.model_dump(mode="json")), encoding="utf-8")
    boards = path / settings.discovery.boards_file
    boards.write_text(yaml.safe_dump({"boards": [BOARD.model_dump(mode="json")]}), encoding="utf-8")
    feed.responses[BOARD.board] = [posting(1)]
    client_type = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda: client_type(transport=httpx.MockTransport(feed.get)))
    selected = ["--config", str(config)]
    assert main(["discovery", "run", *selected]) == 0
    result = json.loads(capsys.readouterr().out)
    assert kinds(result) == ["baseline"]
    assert main(["discovery", "status", *selected, "--run-id", str(result["run_id"])]) == 0
    assert json.loads(capsys.readouterr().out) == result
    assert feed.count("analysis_queue") == 1


def test_old_source_result_cannot_rewind_new_complete_snapshot(feed):
    ledger.migrate(feed.store)
    old = ledger.begin_run(feed.store, [BOARD], feed.now)
    feed.now += timedelta(minutes=1)
    current = feed.run(synthetic=[posting(1)])
    stale = ledger.ingest_result(feed.store, old, BOARD, ledger.FetchResult(), feed.now)
    assert stale["status"] == "superseded"
    assert stale["last_complete_at"] == current["sources"][0]["last_complete_at"]
    assert feed.store.is_open(feed.store.jobs()[0])
