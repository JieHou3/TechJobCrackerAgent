"""Bind one Windows Scheduler task to the local discovery database."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from importlib import resources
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
foreach ($existing in $root.GetTasks(1)) {
    if ($existing.Name -ieq $request.task_name) {
        $task = $existing
        break
    }
}
if ($task -and $task.Definition.RegistrationInfo.Source -cne $request.owner_marker) {
    throw "A different task already owns the selected name."
}
if ($request.operation -eq 'install') {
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
$result = @{registered = ($null -ne $task)}
if ($task) {
    $definition = $task.Definition
    $action = $definition.Actions.Item(1)
    $result.enabled = [bool]$task.Enabled
    $result.state = [int]$task.State
    $result.last_result = [int]$task.LastTaskResult
    if ($task.LastRunTime.Year -ge 2000) { $result.last_run = $task.LastRunTime.ToString('o') }
    if ($task.NextRunTime.Year -ge 2000) { $result.next_run = $task.NextRunTime.ToString('o') }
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


def _fingerprint() -> str:
    digest = hashlib.sha256()
    package = resources.files("intent_job_agent")
    for filename in (
        "discovery.py",
        "discovery_lock.py",
        "discovery_schedule.py",
        "discovery_service.py",
        "discovery_store.py",
        "discovery_windows_task.py",
        "network_experience.py",
        "workspace.py",
    ):
        digest.update(package.joinpath(filename).read_bytes())
    return digest.hexdigest()[:16]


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
    fingerprint = _fingerprint()
    request = {"task_name": name, "operation": operation, "owner_marker": f"{TASK_SOURCE}/{name}"}
    if operation in {"preview", "install"}:
        if operation == "install":
            settings.require_external("scheduled public job discovery")
        executable = _interpreter()
        filename = str(Path(config).resolve())
        arguments = ["-m", "intent_job_agent.workspace", "discovery", "tick", "--scheduled", "--config", filename]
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
            schedule=settings.discovery.schedule.model_dump(mode="json"),
        )
        if operation == "preview":
            return {key: value for key, value in request.items() if key != "owner_marker"}
        if not configured_boards(settings, catalog):
            raise InvariantError("Configure at least one public board before installing the discovery task")
        if not executable.is_file() or executable.name.casefold() != "pythonw.exe":
            raise InvariantError("Install the Windows discovery task from an environment with pythonw.exe")
    elif operation not in {"status", "disable"}:
        raise InvariantError("Unsupported Windows discovery task operation")
    observed = _invoke(request)
    return observed | {
        "task_name": name,
        "current_fingerprint": fingerprint,
        "matches_version": observed.get("fingerprint") == fingerprint if observed["registered"] else None,
        "ticks": read_ticks(settings),
    }
