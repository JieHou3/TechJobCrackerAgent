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
            company="Synthetic",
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


def test_workbench_cache_is_current_read_only_and_post_specific(scenario, tmp_path):
    import json

    from intent_job_agent.application_review import cached_summary

    box, job, response, calls = scenario
    path = tmp_path / "agent.sqlite"
    absent = tmp_path / "absent.sqlite"
    with pytest.raises(ValueError):
        cached_summary(absent, job)
    assert not absent.exists()
    with pytest.raises(ValueError):
        cached_summary(path, job)
    response["form"]["ai_disclaimer"] = "Synthetic notice"
    box.prepare_application_review(job.id)
    box.revise_application_review(job.id, 1, "questions.1", "ready_for_manual_entry", 0)
    box.revise_application_review(job.id, 1, "questions.2", "skip_optional", 0)
    before = path.read_bytes()
    view = cached_summary(path, job)
    assert view["pending_required"] == 0
    assert view["questions"][1]["disposition"] == "skip_optional"
    assert view["notices"] == {"ai_disclaimer": "Synthetic notice"}
    assert path.read_bytes() == before
    assert len(calls) == 1
    box.revise_application_review(job.id, 1, "questions.1", "needs_review", 1)
    assert cached_summary(path, job)["pending_required"] == 1
    response["form"]["questions"][0]["label"] = "Updated"
    box.prepare_application_review(job.id, refresh=True)
    current = cached_summary(path, job)
    assert current["version"] == 2 and current["questions"][0]["label"] == "Updated"
    assert current["questions"][1]["disposition"] == "needs_review"
    for change in (
        {"board": "other"},
        {"id": stable_job_id("greenhouse", "acme:13")},
        {"source": "lever"},
        {"company": "Other"},
        {"title": "Other"},
        {"url": job.url + "&extra=1"},
    ):
        with pytest.raises(ValueError):
            cached_summary(path, job.model_copy(update=change))
    db = box.store.db
    raw = db.execute("SELECT data FROM application_forms WHERE version=2").fetchone()[0]
    items = json.loads(raw)["questions"]
    for change in (
        {"source_url": "wrong"},
        {"job_id": "other"},
        {"questions": [{}]},
        {"questions": items[1:]},
        {"questions": [dict(items[0], key="questions.1.1")]},
        {"questions": [dict(items[0], label=chr(0xD800))]},
    ):
        with db:
            db.execute("UPDATE application_forms SET data=? WHERE version=2", (json.dumps(json.loads(raw) | change),))
        with pytest.raises(ValueError):
            cached_summary(path, job)
    assert len(calls) == 2
    with db:
        db.execute("ALTER TABLE application_forms RENAME COLUMN data TO old_data")
    with pytest.raises(InvariantError):
        cached_summary(path, job)


@pytest.mark.parametrize(
    "url,attribute",
    [
        ("https://jobs.example.org/?gh_jid=99", "12"),
        ("https://jobs.example.org/?gh_jid=12", "99"),
        ("https://jobs.example.org/?gh_jid=12&gh_jid=99", "12"),
        ("https://job-boards.greenhouse.io/acme/jobs/99", "12"),
        ("https://boards.greenhouse.io/other/jobs/12", "12"),
    ],
)
def test_conflicting_identifiers_block_cached_check(scenario, tmp_path, url, attribute):
    from intent_job_agent.application_review import cached_summary

    box, job, _, _ = scenario
    job = job.model_copy(update=dict(url=url, attributes={"greenhouse_post_id": attribute}))
    box.store.add_job(job)
    box.prepare_application_review(job.id)
    with pytest.raises(InvariantError):
        cached_summary(tmp_path / "agent.sqlite", job)


def test_cached_display_limits_metadata(scenario, tmp_path):
    import json

    from intent_job_agent.application_review import cached_summary

    box, job, response, _ = scenario
    q = response["form"]["questions"][0]
    q["fields"][0]["values"][0]["answer"] = "PRIVATE_SENTINEL"
    response["form"]["data_compliance"] = [{"requires_retention_consent": True, "email": "PRIVATE_SENTINEL"}]
    response["form"]["compliance"] = [dict(q, answer="PRIVATE_SENTINEL")]
    box.prepare_application_review(job.id)
    db = box.store.db
    with db:
        db.execute(
            "UPDATE application_forms SET data=json_set(data,'$.employer_notices.private_answer','PRIVATE_SENTINEL')"
        )
    view = cached_summary(tmp_path / "agent.sqlite", job)
    assert "PRIVATE_SENTINEL" not in json.dumps(view)
    assert view["notices"]["data_compliance"] == [{"requires_retention_consent": True}]
    assert view["omitted"]
    assert view["questions"][0]["fields"][0]["values"] == [{"label": "No", "value": 0}]


@pytest.mark.parametrize("field", [False, True])
def test_initial_hidden_condition(scenario, tmp_path, field):
    from intent_job_agent.application_review import cached_summary

    box, job, response, _ = scenario
    q = response["form"]["questions"][0]
    target = q["fields"][0] if field else q
    target["description"] = "PRIVATE_CONDITION"
    box.prepare_application_review(job.id)
    view = cached_summary(tmp_path / "agent.sqlite", job)
    assert view["omitted"] and "PRIVATE_CONDITION" not in str(view)


def test_compliance_question_order():
    from intent_job_agent.application_review import visible_changes

    a = dict(label="one", values=[1, 2])
    b = dict(label="two")

    def view(items):
        return dict(
            questions=[], notices={"compliance": [dict(title="Notice", questions=items)]}, omitted=False, version=1
        )

    old = view([a, b, a])
    assert not visible_changes(old, view([b, a, a]))["notices_changed"]
    assert visible_changes(old, view([a, b]))["notices_changed"]
    assert visible_changes(old, view([a, b, dict(a, values=[2, 1])]))["notices_changed"]
    assert old == view([a, b, a])
    assert visible_changes(view([dict(a, values=[0, False])]), view([dict(a, values=[False, 0])]))["notices_changed"]
    swapped = view([a, b])
    swapped["notices"]["compliance"].append(dict(title="Other", questions=[a]))
    assert visible_changes(old, swapped)["notices_changed"]


def test_extra_condition_warning_does_not_reset_existing_personal_history():
    from intent_job_agent.workbench_prep import _snapshot

    prepared = dict(post="test", version="v1")
    payload = dict(ticket="draft.synthetic")
    old = dict(omitted=False, version=1)
    new = dict(old, omitted=True, extra_warning=True)
    assert _snapshot(prepared, payload, old)["snapshot"] == _snapshot(prepared, payload, new)["snapshot"]
    assert new["omitted"]
    assert (
        _snapshot(prepared, payload, dict(new, version=2))["snapshot"] != _snapshot(prepared, payload, old)["snapshot"]
    )
