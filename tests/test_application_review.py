"""Synthetic public forms. Network traffic is confined to MockTransport."""

import subprocess
import sys

import httpx
import pytest

from intent_job_agent import watchdog
from intent_job_agent.discovery import stable_job_id
from intent_job_agent.domain import InvariantError, Job
from intent_job_agent.store import Store
from intent_job_agent.tools import SCHEDULED_TOOLS, Toolbox

from .conftest import settings


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process identity")
def test_windows_board_worker_identity():
    pid, identity = watchdog.me()
    assert watchdog.alive(pid, identity)
    assert not watchdog.alive(pid, identity + "-previous")
    with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
        child.wait(timeout=15)
        assert not watchdog.alive(child.pid, identity)


@pytest.fixture
def scenario(tmp_path):
    fields = [{"type": "multi_value_single_select", "name": "question_1", "values": [{"label": "No", "value": 0}]}]
    question = {"label": "Will you need sponsorship?", "required": True, "fields": fields}
    form = {"id": 12, "questions": [question, dict(question, label="Referral", required=False)]}
    response = {"status": 200, "form": form}
    calls = []

    def handle(request):
        calls.append(request)
        assert request.method == "GET"
        assert str(request.url) == "https://boards-api.greenhouse.io/v1/boards/acme/jobs/12?questions=true"
        return httpx.Response(response["status"], json=response["form"], headers={"Retry-After": "120"})

    s = settings()
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        box = Toolbox(s, Store(tmp_path / "agent.sqlite", s), data_dir=tmp_path, http_client=client)
        job = Job(
            id=stable_job_id("greenhouse", "acme:12"),
            source="greenhouse",
            board="acme",
            tags=[],
            url="https://jobs.example.com/careers?gh_jid=12",
            title="SYNTHETIC Engineer",
        )
        box.store.add_job(job)
        yield box, job, response, calls


def test_cached_public_versions_and_review_history(scenario):
    box, job, response, calls = scenario
    packet = box.prepare_application_review(job.id)
    assert packet["version"] == 1
    assert packet["questions"][0]["fields"][0]["values"][0]["value"] == 0
    assert box.prepare_application_review(job.id) == packet
    assert len(calls) == 1
    assert box.prepare_application_review(job.id, refresh=True)["version"] == 1
    key = packet["questions"][1]["key"]
    result = box.revise_application_review(job.id, 1, key, "skip_optional", 0)
    assert result["history"][-1]["disposition"] == "skip_optional"
    with pytest.raises(InvariantError, match="revision"):
        box.revise_application_review(job.id, 1, key, "needs_review", 0)
    result = box.revise_application_review(job.id, 1, key, "needs_review", 1)
    assert [e["disposition"] for e in result["history"]] == ["skip_optional", "needs_review"]
    with pytest.raises(InvariantError, match="required"):
        box.revise_application_review(job.id, 1, packet["questions"][0]["key"], "skip_optional", 0)
    response["form"]["questions"][0]["label"] = "Changed"
    assert box.prepare_application_review(job.id, refresh=True)["version"] == 2
    assert box.get_application_review(job.id, 1)["history"] == result["history"]
    with pytest.raises(InvariantError, match="version"):
        box.revise_application_review(job.id, 1, key, "needs_review", 2)
    assert box.store.applications() == {}
    assert not {"revise_application_review", "prepare_application_review"} & SCHEDULED_TOOLS


def test_bad_refresh_retains_old_packet_and_429_pauses_across_runs(scenario):
    box, job, response, calls = scenario
    original = box.prepare_application_review(job.id)
    for bad in ({"id": 99, "questions": []}, {"id": 12}, {"id": 12, "questions": [{"fields": []}]}):
        response["form"] = bad
        with pytest.raises(InvariantError):
            box.prepare_application_review(job.id, refresh=True)
        assert box.get_application_review(job.id) == original
    response["status"] = 429
    with pytest.raises(InvariantError):
        box.prepare_application_review(job.id, refresh=True)
    before = len(calls)
    with pytest.raises(InvariantError, match="rate_limit"):
        box.prepare_application_review(job.id, refresh=True)
    assert len(calls) == before
    assert box.prepare_application_review(job.id) == original


def test_notices_and_custom_ids_survive_reopening(scenario):
    box, job, response, _ = scenario
    job = job.model_copy(update={"url": "https://example.com/opaque", "attributes": {"greenhouse_post_id": "12"}})
    box.store.add_job(job)
    q = response["form"]["questions"][0]
    response["form"].update(
        {
            "compliance": [q, {"type": "eeo", "questions": [q]}],
            "data_compliance": [{"requires_retention_consent": True}],
            "demographic_questions": {"questions": [{"id": 11, "required": False, "answer_options": []}]},
        }
    )
    p = box.prepare_application_review(job.id)
    assert [q["group"] for q in p["questions"]][-2:] == ["compliance", "compliance"]
    assert p["employer_notices"]["data_compliance"][0]["requires_retention_consent"]
    assert box.get_application_review(job.id, 1) == p


def test_unverified_job_ids_cannot_trigger_requests(scenario):
    box, job, _, calls = scenario
    for changes in ({"source": "lever"}, {"url": "https://jobs.example.com/?gh_jid=999"}, {"board": "../tenant"}):
        box.store.add_job(job.model_copy(update=changes))
        with pytest.raises(InvariantError):
            box.prepare_application_review(job.id)
    assert calls == []
