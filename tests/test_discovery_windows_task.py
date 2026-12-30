"""Synthetic Windows Task Scheduler binding tests."""

import json

import pytest
import yaml

from intent_job_agent import discovery_windows_task as tasks
from intent_job_agent.domain import InvariantError
from intent_job_agent.workspace import main

from . import test_incremental_discovery as samples

feed_fixture = samples.feed


def test_preview_is_scoped_and_has_absolute_config_with_unicode_and_spaces(feed, capsys):
    root = feed.store.path.parent
    config = root / "jobs 配置 with spaces.yaml"
    config.write_text(yaml.safe_dump(feed.store.settings.model_dump(mode="json")), encoding="utf-8")
    args = ["discovery", "schedule", "preview", "--config", str(config)]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["task_name"] == tasks.task_name(feed.store.path)
    assert report["task_name"] != tasks.task_name(root / "another.sqlite")
    assert report["arguments"][-1] == str(config)
    assert "--scheduled" in report["arguments"]


def test_manage_dispatch_targets_only_this_workspace(feed, monkeypatch):
    calls = []
    monkeypatch.setattr(tasks, "_invoke", lambda payload: calls.append(payload) or {"registered": True})
    root = feed.store.path.parent
    config = root / "settings.yaml"
    config.write_text(yaml.safe_dump(feed.store.settings.model_dump(mode="json")), encoding="utf-8")
    root.joinpath("boards.yaml").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(tasks, "configured_boards", lambda *args: [(None, 30, True)])
    monkeypatch.setattr(tasks, "_interpreter", lambda: root / "pythonw.exe")
    monkeypatch.setattr(tasks.Path, "is_file", lambda _path: True)
    for operation in ("install", "status", "disable"):
        tasks.manage(feed.store.settings, operation, config=str(config))
    assert [request["operation"] for request in calls] == ["install", "status", "disable"]
    assert {request["task_name"] for request in calls} == {tasks.task_name(feed.store.path)}
    assert calls[0]["command"].endswith("pythonw.exe")
    assert calls[0]["arguments"][-1] == str(config)


def test_install_refuses_an_empty_or_local_only_configuration(feed, monkeypatch):
    config = feed.store.path.parent / "settings.yaml"
    monkeypatch.setattr(tasks, "configured_boards", lambda *_args: [])
    with pytest.raises(InvariantError, match="at least one"):
        tasks.manage(feed.store.settings, "install", config=str(config))
    settings = feed.store.settings.model_copy(update={"execution_mode": "local_only"})
    with pytest.raises(InvariantError, match="local-only"):
        tasks.manage(settings, "install", config=str(config))


def test_registration_is_not_runtime_evidence(feed, monkeypatch):
    settings = feed.store.settings
    config = str(feed.store.path.parent / "settings.yaml")
    preview = tasks.manage(settings, "preview", config=config)
    observed = dict(preview, registered=True, enabled=True, action_count=1, other_enabled=0)
    monkeypatch.setattr(tasks, "_invoke", lambda request: observed)

    def status():
        return tasks.manage(settings, "status", config=config)

    assert status()["matches_version"]
    assert status()["last_tick_matches"] is None
    ticks = [dict(state=s, runtime=dict(fingerprint="old")) for s in ("running", "interrupted")]
    monkeypatch.setattr(tasks, "read_ticks", lambda _: ticks)
    assert status()["last_tick_matches"] is None
    ticks.append(dict(state="partial", runtime=dict(fingerprint="old")))
    assert status()["last_tick_matches"] is False
    for field, value in [
        ("command", "old.exe"),
        ("working_directory", "elsewhere"),
        ("argument_line", "old"),
        ("action_count", 2),
        ("other_enabled", 1),
        ("enabled", False),
    ]:
        with monkeypatch.context() as patch:
            patch.setitem(observed, field, value)
            assert not status()["matches_version"]
    (feed.store.path.parent / settings.discovery.boards_file).write_text("[]", encoding="utf8")
    assert not status()["matches_version"]


def test_scheduled_runtime_drift_stops_before_fetch(feed, monkeypatch):
    from intent_job_agent import discovery_schedule as schedule

    settings = feed.store.settings
    root = feed.store.path.parent
    preview = tasks.manage(settings, "preview", config=str(root / "settings.yaml"))
    calls = []
    monkeypatch.setattr(
        schedule, "run_configured_tick", lambda *a, **kw: calls.append(kw) or {"status": "outside_window"}
    )
    monkeypatch.setattr(tasks.sys, "executable", preview["command"])
    assert schedule.logged_tick(settings, None, preview["fingerprint"]) == 0
    assert calls[0]["runtime"]["fingerprint"] == preview["fingerprint"]
    assert schedule.logged_tick(settings, None, "obsolete") == 2
    assert len(calls) == 1
    report = json.loads(feed.store.path.with_suffix(".discovery-last-tick.json").read_text())
    assert report["runtime"]["expected"] == "obsolete"
    assert report["status"] == "error"
