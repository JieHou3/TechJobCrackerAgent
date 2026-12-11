"""Synthetic user-provided LinkedIn links and alerts. No network access."""

import json
from datetime import UTC, datetime

import httpx
import pytest
import yaml

from intent_job_agent.discovery_leads import LeadFile, ingest, linkedin_id, parse_file, status
from intent_job_agent.domain import InvariantError
from intent_job_agent.workspace import main

from . import test_incremental_discovery as samples
from .test_incremental_discovery import posting

feed_fixture = samples.feed
LINK = "https://www.linkedin.com/jobs/view/1234567890"
OFFICIAL = "https://careers.example/jobs/1"


def parse(*rows):
    return LeadFile.model_validate({"observations": list(rows)}).observations


@pytest.mark.parametrize("link", [LINK, f"{LINK}?trk=synthetic", LINK.replace("/123", "/ml-engineer-at-synthetic-123")])
def test_exact_linkedin_post_id(link):
    assert linkedin_id(link) == "1234567890"


@pytest.mark.parametrize(
    "link",
    [
        "https://www.linkedin.com.evil.example/jobs/view/1234567890",
        "https://user@www.linkedin.com/jobs/view/1234567890",
        "https://www.linkedin.com/jobs/search/?currentJobId=1234567890",
        "https://127.0.0.1/jobs/view/1234567890",
        "https://www.linkedin.com/jobs/view/1234567890?access_token=never-log-this#fragment?x=y",
    ],
)
def test_only_public_posting_links_are_accepted(link):
    if link.startswith(LINK):
        raw = parse({"url": link})[0]
        assert raw.url == LINK
    else:
        with pytest.raises(ValueError):
            linkedin_id(link)


def test_multiple_channels_keep_provenance_without_tracking_and_repeat_is_idempotent(feed):
    rows = parse(
        {"url": f"{LINK}?trk=email_personal", "channel": "manual", "query_cell": "ai.intern"},
        {
            "url": LINK,
            "channel": "provided_alert",
            "source_reported_at": "2026-01-04",
            "observed_at": "2026-01-05T06:00:00Z",
            "query_cell": "industrial.broad",
        },
    )
    when = datetime(2026, 1, 5, 22, tzinfo=UTC)
    result = ingest(feed.store, rows, when)
    assert result["new_leads"] == 1
    assert result["new_observations"] == 2
    assert result["needs_review"] == 1
    assert ingest(feed.store, rows, when)["new_observations"] == 0
    report = status(feed.store.db)
    [lead] = report["leads"]
    assert lead["url"] == LINK and lead["job_id"] is None
    assert "email_personal" not in json.dumps(report)
    assert report["coverage"]["manual"] == {"ai.intern": 1}
    assert report["coverage"]["provided_alert"] == {"industrial.broad": 1}
    alert = next(row for row in lead["observations"] if row["channel"] == "provided_alert")
    assert alert["source_reported_at"] == "2026-01-04"
    assert alert["source_time_precision"] == "day"
    assert alert["first_observed_at"].startswith("2026-01-05T06:00:00")


def test_candidate_joins_only_observed_official_posting_and_preserves_application_history(feed):
    incoming = parse({"url": LINK, "official_url": f"{OFFICIAL}?utm_source=alert"})
    ingest(feed.store, incoming, feed.now)
    assert status(feed.store.db)["leads"][0]["job_id"] is None
    feed.run(synthetic=[posting(1)])
    [job] = feed.store.jobs()
    feed.store.list_applications([job.id], "2026-01-05")
    feed.store.set_application_status([job.id], "applied", by_user=True)
    report = status(feed.store.db)
    assert report["verified"] == 1
    assert report["leads"][0]["job_id"] == job.id
    assert feed.store.applications()[job.id]["status"] == "applied"
    assert feed.store.job(job.id) == job


def test_conflicting_confirmed_official_destinations_remain_uncertain(feed):
    feed.run(synthetic=[posting(1), posting(2)])
    incoming = parse(
        {"url": LINK, "official_url": OFFICIAL},
        {"url": LINK, "official_url": "https://careers.example/jobs/2"},
    )
    result = ingest(feed.store, incoming, feed.now)
    assert result["needs_review"] == 1
    [lead] = status(feed.store.db)["leads"]
    assert lead["status"] == "ambiguous"
    assert lead["job_id"] is None


def test_completed_manual_check_with_zero_results_remains_visible(feed):
    document = LeadFile.model_validate(
        {"checks": [{"query_cell": "industrial.intern", "checked_at": feed.now, "observed_results": 0}]}
    )
    for _ in range(2):
        assert ingest(feed.store, document.observations, feed.now, checks=document.checks)["new_leads"] == 0
    [check] = status(feed.store.db)["manual_checks"]
    assert check["observed_results"] == 0
    assert check["date_filter"] == "Past 24 hours"
    assert check["country"] == "US"


def test_bad_batch_fails_before_writing(tmp_path):
    invalid = tmp_path / "bad.yaml"
    invalid.write_text(
        f"observations: [{{url: {LINK}}}, {{url: 'https://wrong.example/jobs/view/123'}}]", encoding="utf-8"
    )
    with pytest.raises(InvariantError, match="row 2"):
        parse_file(invalid)


def test_local_cli_import_and_status_make_zero_network_requests(feed, monkeypatch, capsys):
    def no_http(*args, **kwargs):
        pytest.fail("Opening an HTTP client for local lead import")

    monkeypatch.setattr(httpx, "Client", no_http)
    root = feed.store.path.parent
    config = root / "settings.yaml"
    config.write_text(yaml.safe_dump(feed.store.settings.model_dump(mode="json")), encoding="utf-8")
    leads = root / "links.txt"
    leads.write_text(f"SYNTHETIC manual link\n{LINK}?trk=sensitive\n", encoding="utf-8")
    args = ["--config", str(config)]
    assert main(["discovery", "import-linkedin", "--file", "links.txt", *args]) == 0
    assert json.loads(capsys.readouterr().out)["new_leads"] == 1
    assert main(["discovery", "leads", *args]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["needs_review"] == 1
    assert report["leads"][0]["url"] == LINK
