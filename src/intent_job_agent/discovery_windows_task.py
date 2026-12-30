"""Bind one Windows Scheduler task to the local discovery database."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import Settings
from .discovery_schedule import configured_boards, read_ticks
from .domain import InvariantError

TASK_SOURCE = "TechJobCrackerAgent.discovery.v1"
BRIDGE = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$service = New-Object -ComObject Schedule.Service
$service.Connect()
$root = $service.GetFolder('\')
$task = $null
$other = 0
$pattern = 'TechJobCrackerAgent.discovery.*/TechJobCrackerAgent-Discovery-*'
foreach ($existing in $root.GetTasks(1)) {
    if ($existing.Name -ieq $request.task_name) {
        $task = $existing
    } elseif ($existing.Enabled -and
        $existing.Definition.RegistrationInfo.Source -like $pattern) {
        $other++
    }
}
if ($task -and $task.Definition.RegistrationInfo.Source -cne $request.owner_marker) {
    throw "A different task already owns the selected name."
}
if ($request.operation -eq 'install') {
    if ($other) { throw 'Another discovery task is enabled.' }
    if ($task -and [int]$task.State -eq 4) {
        throw "The discovery task is running. Update it after the current run finishes."
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $definition = $service.NewTask(0)
    $definition.RegistrationInfo.Source = $request.owner_marker
    $definition.RegistrationInfo.Version = $request.fingerprint
    $definition.RegistrationInfo.Description = 'Local public job-board discovery, gated by configured business hours.'
    $definition.Principal.UserId = $identity.User.Value
    $definition.Principal.LogonType = 3
    $definition.Principal.RunLevel = 0
    $definition.Settings.Hidden = $true
    $definition.Settings.Enabled = $true
    $definition.Settings.WakeToRun = $false
    $definition.Settings.DisallowStartIfOnBatteries = $false
    $definition.Settings.StopIfGoingOnBatteries = $false
    $definition.Settings.StartWhenAvailable = $true
    $definition.Settings.MultipleInstances = 2
    $definition.Settings.ExecutionTimeLimit = 'PT25M'
    $timer = $definition.Triggers.Create(1)
    $timer.StartBoundary = $request.start_boundary
    $timer.Repetition.Interval = 'PT30M'
    $onLogon = $definition.Triggers.Create(9)
    $onLogon.UserId = $identity.User.Value
    $action = $definition.Actions.Create(0)
    $action.Path = $request.command
    $action.Arguments = $request.argument_line
    $action.WorkingDirectory = $request.working_directory
    $task = $root.RegisterTaskDefinition($request.task_name, $definition, 6, $identity.User.Value, $null, 3, $null)
}
if ($task -and $request.operation -eq 'disable') {
    $task.Enabled = $false
    $task = $root.GetTask($request.task_name)
}
$result = @{other_enabled = $other; registered = ($null -ne $task)}
if ($task) {
    $definition = $task.Definition
    $action = $definition.Actions.Item(1)
    $result.enabled = [bool]$task.Enabled
    $result.state = [int]$task.State
    $result.last_result = [int]$task.LastTaskResult
    if ($task.LastRunTime.Year -ge 2000) { $result.last_run = $task.LastRunTime.ToString('o') }
    if ($task.NextRunTime.Year -ge 2000) { $result.next_run = $task.NextRunTime.ToString('o') }
    $result.action_count = $definition.Actions.Count
    $result.working_directory = $action.WorkingDirectory
    $result.command = $action.Path
    $result.argument_line = $action.Arguments
    $result.fingerprint = $definition.RegistrationInfo.Version
}
$result | ConvertTo-Json -Compress
"""


def task_name(db_path: Path) -> str:
    path = os.path.normcase(str(db_path.resolve()))
    suffix = hashlib.sha256(path.encode("utf-8")).hexdigest()[:24]
    return f"TechJobCrackerAgent-Discovery-{suffix}"


def runtime_info(settings: Settings, catalog: str | None, executable: Path) -> dict:
    from .discovery_service import _source_file

    root = Path(__file__).resolve().parents[2]
    revision = None
    if (root / ".git").exists():
        try:
            revision = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True, timeout=5
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    lock = root / "uv.lock"
    digest = hashlib.sha256()
    for module in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(module.name.encode())
        digest.update(hashlib.sha256(module.read_bytes()).digest())
    config = hashlib.sha256(json.dumps(settings.model_dump(mode="json"), sort_keys=True).encode())
    for filename in (settings.discovery.boards_file, catalog):
        if filename:
            root_dir = Path(settings.storage.data_dir)
            source = root_dir / filename
            config.update(filename.encode())
            config.update(
                hashlib.sha256(_source_file(root_dir, filename).read_bytes()).digest()
                if source.exists()
                else b"missing"
            )
    info = dict(
        revision=revision,
        lock_sha256=hashlib.sha256(lock.read_bytes()).hexdigest() if lock.exists() else None,
        code_sha256=digest.hexdigest(),
        config_sha256=config.hexdigest(),
        interpreter=str(executable),
        database=task_name(Path(settings.storage.db_path)),
    )
    return info | {"fingerprint": hashlib.sha256(json.dumps(info, sort_keys=True).encode()).hexdigest()}


def _interpreter() -> Path:
    executable = Path(sys.executable)
    return executable.with_name("pythonw.exe") if os.name == "nt" else executable


def _invoke(request: dict) -> dict:
    if os.name != "nt":
        raise InvariantError("Windows Task Scheduler is required for this operation")
    powershell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    script = base64.b64encode(BRIDGE.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", script],
            input=json.dumps(request).encode("ascii"),
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=25,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise InvariantError("Windows Task Scheduler did not respond within 25 seconds") from error
    if result.returncode:
        raw = result.stderr.decode("utf-8", errors="replace")
        if "different task already owns" in raw:
            raise InvariantError("A different task already owns the selected Windows task name")
        if "task is running" in raw:
            raise InvariantError("The Windows task is running. Update it after the current run finishes")
        reason = next((line.strip() for line in raw.splitlines() if line.strip()), "no details")
        raise InvariantError(
            f"Windows Task Scheduler {request['operation']} failed ({result.returncode}): {reason[:450]}"
        )
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise InvariantError("Windows Task Scheduler returned an unreadable status") from error


def manage(settings: Settings, operation: str, *, config: str, catalog: str | None = None) -> dict:
    settings.validate_storage_boundary()
    name = task_name(Path(settings.storage.db_path))
    executable = _interpreter()
    runtime = runtime_info(settings, catalog, executable) if operation != "disable" else {}
    fingerprint = runtime.get("fingerprint")
    request = {"task_name": name, "operation": operation, "owner_marker": f"{TASK_SOURCE}/{name}"}
    if operation in {"preview", "install", "status"}:
        if operation == "install":
            settings.require_external("scheduled public job discovery")
        filename = str(Path(config).resolve())
        arguments = [
            "-m",
            "intent_job_agent.workspace",
            "discovery",
            "tick",
            "--scheduled",
            "--expected-runtime",
            fingerprint,
            "--config",
            filename,
        ]
        if catalog:
            arguments.extend(["--catalog", catalog])
        now = datetime.now(UTC)
        boundary = now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0) + timedelta(minutes=30)
        request.update(
            command=str(executable),
            arguments=arguments,
            argument_line=subprocess.list2cmdline(arguments),
            working_directory=str(Path(filename).parent),
            start_boundary=boundary.isoformat(timespec="seconds"),
            fingerprint=fingerprint,
            runtime=runtime,
            schedule=settings.discovery.schedule.model_dump(mode="json"),
        )
        if operation == "preview":
            return {key: value for key, value in request.items() if key != "owner_marker"}
        if operation == "install" and not configured_boards(settings, catalog):
            raise InvariantError("Configure at least one public board before installing the discovery task")
        if operation == "install" and (not executable.is_file() or executable.name.casefold() != "pythonw.exe"):
            raise InvariantError("Install the Windows discovery task from an environment with pythonw.exe")
    elif operation not in {"status", "disable"}:
        raise InvariantError("Unsupported Windows discovery task operation")
    observed = _invoke(request)
    ticks = read_ticks(settings)
    final = next((t for t in ticks if t["state"] not in {"running", "interrupted"}), {})
    last = (final.get("runtime") or {}).get("fingerprint")
    matches = (
        bool(
            observed.get("enabled")
            and observed.get("action_count") == 1
            and observed.get("other_enabled") == 0
            and all(
                observed.get(k) == request[k] for k in ("command", "argument_line", "working_directory", "fingerprint")
            )
        )
        if observed["registered"] and runtime
        else None
    )
    return observed | {
        "task_name": name,
        "current_fingerprint": fingerprint,
        "runtime": runtime,
        "matches_version": matches,
        "last_tick_matches": last == fingerprint if last and runtime else None,
        "ticks": ticks,
    }
