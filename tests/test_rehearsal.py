"""Synthetic workbench rehearsal checkpoints."""

import json
from contextlib import closing

import pytest

from intent_job_agent import rehearsal as r
from intent_job_agent.workbench import private


@pytest.fixture
def setup(tmp_path, monkeypatch):
    state = tmp_path / "private"
    with closing(private(state, False)) as db, db:
        db.execute("INSERT INTO draft_registry VALUES ('draft','post','v',1,'library','pdf')")
    data = dict(post="post", version="v", ticket="draft.pdf.signature")

    def prepared(state, payload, digest, secret):
        if secret != "current":
            raise ValueError("expired")
        return {"review_seq": 1}, object()

    monkeypatch.setattr(r, "_prepared_job", prepared)
    monkeypatch.setattr(r, "source", lambda job: None)
    return state, data


def test_reopen_without_browser_and_redaction(setup, monkeypatch):
    state, data = setup
    report = r.review(state, data, "library", "current")
    assert report["status"] == "awaiting_user"
    assert len(report["fields"]) == 8
    assert [f["result"] for f in report["fields"]].count("verified") == 5
    assert report["requests"] == report["submits"] == 0
    assert all(x not in json.dumps(report) for x in ["signature", "Sam", "example.invalid"])
    monkeypatch.setattr(r, "rehearse", lambda: pytest.fail("second fill"))
    assert r.review(state, data, "library", "current") == report
    for key, value in [("post", "other"), ("version", "new"), ("ticket", "draft.different.signature")]:
        with pytest.raises(ValueError):
            r.review(state, {**data, key: value}, "library", "current")
    with pytest.raises(ValueError):
        r.review(state, data, "library", "expired")


def test_crash_and_concurrent_retry(setup, monkeypatch):
    state, data = setup

    def crash():
        with pytest.raises(ValueError):
            r.review(state, data, "library", "current")
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(r, "rehearse", crash)
        with pytest.raises(KeyboardInterrupt):
            r.review(state, data, "library", "current")
    assert r.review(state, data, "library", "current")["status"] == "awaiting_user"
    with closing(private(state)) as db:
        assert [row[0] for row in db.execute("select status from rehearsals order by rowid")] == [
            "interrupted",
            "awaiting_user",
        ]


def test_change_mid_run_blocks_result(setup, monkeypatch):
    state, data = setup

    def change():
        with closing(private(state, False)) as db, db:
            db.execute("UPDATE draft_registry SET checksum='changed'")
        return dict(status="awaiting_user", filled=5, manual=r.MANUAL, submits=0, requests=0)

    monkeypatch.setattr(r, "rehearse", change)
    with pytest.raises(ValueError):
        r.review(state, data, "library", "current")
    with closing(private(state)) as db:
        assert db.execute("select status from rehearsals").fetchone()[0] == "blocked"


def test_fixture_matches_bundled_page():
    from pathlib import Path

    assert r.PAGE == (Path(__file__).parent / "fixtures/p5i/application.html").read_text(encoding="utf8")
