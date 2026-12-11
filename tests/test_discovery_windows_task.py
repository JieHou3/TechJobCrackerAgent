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
