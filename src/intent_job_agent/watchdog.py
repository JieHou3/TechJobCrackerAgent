"""Keeping an apply step from hanging (spec 4.10 item 11, section 10 items 107-114).

- The process table (`ps`), an agent's process tree and how to end all of it: its process group, and every
  descendant seen while it ran, told apart by pid and start time, even after it left the group or lost its parent.
- `LIVE`: the agent run in progress in this process (one applying Chrome, so one at a time), so apply_status can say
  when it last wrote anything and stop_applying can stop it.
- `follow`: feed an agent its instructions and read its output line by line until it ends, with a limit on every wait.
- `own_driver`, `kill_drivers`: the Playwright driver a read started, ended when the read runs out of time.
- `me`, `alive`, `kill_orphans`: which tool server runs a step, whether it still does, and the agents one that
  stopped left behind.
- `ChromeWatch`: the applying Chrome's tabs while an agent works (CDP Target.getTargets, which knows which tab opened
  which), and what changed that the agent did not do: someone may be using that Chrome (spec section 10 item 114).

Nothing here clicks, types or navigates: the Chrome is only listed.
"""

import os
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    pgid: int
    started: str  # ps lstart: with the pid, it tells a process apart from a later one given the same pid
    command: str


def processes() -> dict[int, Proc]:
    """Every process: pid, parent, process group, start time and command line. The start time is written the same
    way whatever the caller's locale and time zone, so two tool servers read the same process the same way; command
    lines read as written, in UTF-8 (review #7). Raises SubprocessError when ps fails or its list leaves out this very
    process: such a list says nothing (review #1)."""
    env = {k: v for k, v in os.environ.items() if k != "LANG" and not k.startswith("LC_")}
    # Darwin accepts UTF-8; Linux procps needs the supported C.UTF-8 locale name.
    ctype = "C.UTF-8" if sys.platform.startswith("linux") else "UTF-8"
    result = subprocess.run(
        ["ps", "-A", "-ww", "-o", "pid=,ppid=,pgid=,lstart=,command="],
        capture_output=True,
        timeout=10,
        env={**env, "LC_TIME": "C", "LC_CTYPE": ctype, "TZ": "UTC"},
    )
    if result.returncode != 0:
        raise subprocess.SubprocessError(f"ps exited with {result.returncode}")
    table = {}
    for line in result.stdout.decode("utf-8", errors="replace").split("\n"):
        parts = line.split(maxsplit=3)
        if len(parts) < 4 or not all(part.isdigit() for part in parts[:3]):
            continue
        rest = parts[3]  # lstart is always 24 characters ("Tue Oct 21 18:37:30 2026"), then the command
        pid, ppid, pgid = (int(part) for part in parts[:3])
        table[pid] = Proc(pid, ppid, pgid, rest[:24], rest[24:].strip())
    if os.getpid() not in table:
        raise subprocess.SubprocessError("ps did not list this process")
    return table


def descendants(root: int, table: dict[int, Proc]) -> set[int]:
    children: dict[int, list[int]] = {}
    for proc in table.values():
        children.setdefault(proc.ppid, []).append(proc.pid)
    found, todo = set(), [root]
    while todo:
        for child in children.get(todo.pop(), []):
            if child not in found and child != root:
                found.add(child)
                todo.append(child)
    return found


def _kill(pid: int) -> bool:
    try:
        os.kill(pid, signal.SIGKILL)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _windows_identity(pid: int) -> str | None:
    """Creation time on the same process handle used to check for exit, including PID reuse."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER for a PID that no longer exists
            return None
        raise ctypes.WinError(error)
    try:
        wait = kernel.WaitForSingleObject(handle, 0)
        if wait == 0:  # terminated
            return None
        if wait != 258:  # anything other than WAIT_TIMEOUT is an error
            raise ctypes.WinError(ctypes.get_last_error())
        created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in (created, exited, system, user))):
            raise ctypes.WinError(ctypes.get_last_error())
        return f"win32:{created.dwHighDateTime << 32 | created.dwLowDateTime}"
    finally:
        kernel.CloseHandle(handle)


def me() -> tuple[int, str]:
    """This process: its pid and start time (a tool server, as the apply_running table names it). Raises
    SubprocessError when ps cannot tell."""
    pid = os.getpid()
    if sys.platform == "win32":
        identity = _windows_identity(pid)
        if identity is None:
            raise subprocess.SubprocessError("Cannot identify the running Windows process")
        return pid, identity
    return pid, processes()[pid].started


def alive(pid: int, started: str) -> bool:
    """Whether the process with this pid and start time still runs. Only a process list that could be read, or then
    the system itself, can say it is gone; when ps fails, or the list leaves the pid out while the system still has
    it, the process counts as alive (review #1)."""
    if sys.platform == "win32":
        try:
            return _windows_identity(int(pid)) == started
        except OSError:
            return True
    try:
        proc = processes().get(int(pid))
    except (OSError, subprocess.SubprocessError):
        return True  # cannot tell: never treat a live tool server as gone
    if proc is not None:
        return proc.started == started  # the same pid with another start time is another process
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:  # PermissionError: it exists, under another user
        return True
    return True


def kill_agent(pid: int | None, started: str | None) -> list[int]:
    """End an agent a stopped tool server recorded (spec section 10 item 112): its process group (it leads one) and
    everything it started, only while that pid is still the same process (its start time)."""
    if not pid or not started:
        return []
    try:
        table = processes()
    except (OSError, subprocess.SubprocessError):
        return []
    if pid not in table or table[pid].started != started:
        return []
    found = descendants(pid, table) | {pid}
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    return sorted(p for p in found if _kill(p))


def kill_orphans(marks) -> list[int]:
    """End the agents a stopped tool server left behind, with everything they started (spec section 10 item 112):
    processes whose parent is now the system (1) and whose command line holds one of `marks` (this data folder's
    MCP configs). Another live tool server's agents have that server as their parent."""
    try:
        table = processes()
    except (OSError, subprocess.SubprocessError):
        return []
    left = {p.pid for p in table.values() if p.ppid == 1 and any(mark in p.command for mark in marks)}
    found = set(left)
    for pid in left:
        found |= descendants(pid, table)
        try:
            os.killpg(pid, signal.SIGKILL)  # an agent leads its own process group (start_new_session)
        except (ProcessLookupError, PermissionError):
            pass
    return sorted(pid for pid in found if _kill(pid))


def children() -> set[tuple[int, str]]:
    """This process's child processes now, as (pid, start time)."""
    me = os.getpid()
    try:
        return {(p.pid, p.started) for p in processes().values() if p.ppid == me}
    except (OSError, subprocess.SubprocessError):
        return set()


def identify(pids) -> set[tuple[int, str]]:
    """These processes as (pid, start time), the ones that run."""
    try:
        table = processes()
    except (OSError, subprocess.SubprocessError):
        return set()
    return {(pid, table[pid].started) for pid in pids if pid in table}


def own_driver(playwright, before: set[tuple[int, str]]) -> set[tuple[int, str]]:
    """The driver process a sync Playwright just started, as (pid, start time): the one its connection talks to
    (Playwright 1.56), or else the drivers this process started since `before` (`children()` then)."""
    try:
        return identify([int(playwright._impl_obj._connection._transport._proc.pid)])
    except (AttributeError, TypeError, ValueError):
        me = os.getpid()
        try:
            table = processes()
        except (OSError, subprocess.SubprocessError):
            return set()
        return {
            (p.pid, p.started)
            for p in table.values()
            if p.ppid == me and (p.pid, p.started) not in before and "run-driver" in p.command
        }


def kill_drivers(drivers: set[tuple[int, str]]) -> list[int]:
    """End these Playwright drivers (pid and start time, so never another process given the same pid) with their
    descendants: a read stuck on a page that never answers fails once its own driver is gone, and no other thread's
    driver is touched (spec section 10 item 108; review #6)."""
    try:
        table = processes()
    except (OSError, subprocess.SubprocessError):
        return []
    found = {pid for pid, started in drivers if pid in table and table[pid].started == started}
    for pid in list(found):
        found |= descendants(pid, table)
    return sorted(pid for pid in found if _kill(pid))


class Tree:
    """An agent and the processes it started. `scan` remembers every descendant (pid and start time) while the agent
    runs, so one that moved to its own session, or whose parent already quit, is still found when the run ends."""

    def __init__(self, pid: int):
        self.pid = pid
        self.started: str | None = None  # the agent's own start time, once seen
        self.seen: dict[int, str] = {}

    def scan(self) -> None:
        try:
            table = processes()
        except (OSError, subprocess.SubprocessError):
            return
        agent = table.get(self.pid)
        if agent is None or (self.started is not None and agent.started != self.started):
            return  # the agent is gone: its pid now belongs to someone else, or to no one
        self.started = agent.started
        for pid in descendants(self.pid, table):
            self.seen[pid] = table[pid].started

    def kill(self, alive: bool) -> list[int]:
        """SIGKILL the agent's process group (only while it is the agent's: `alive`, or a member seen before), then
        every descendant seen that is still the same process, and their descendants now. Returns the pids signalled."""
        try:
            table = processes()
        except (OSError, subprocess.SubprocessError):
            table = {}
        same = {pid for pid, started in self.seen.items() if pid in table and table[pid].started == started}
        if alive or any(table[pid].pgid == self.pid for pid in same):
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        agent = table.get(self.pid)
        if agent is not None and agent.started == self.started:
            same |= descendants(self.pid, table)
        for pid in list(same):
            same |= descendants(pid, table)
        return sorted(pid for pid in same if _kill(pid))


class Live:
    """The agent run in progress in this process: which job, its mode, when it started and last wrote anything, its
    state ("starting": set up, its agent not started yet; "alive"; "ended") and a stop signal. The last run's job and
    end time stay until the next one begins. A stop asked for a job whose agent has not been set up yet is kept for
    it (`begin`)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._run: dict | None = None
        self._armed: str | None = None  # the job a stop was asked for before its agent was set up
        self._listener = None  # told the pid of each agent that starts (the step's thread records it, review #7)

    def listen(self, listener) -> None:
        """`listener(pid)` is called, in the thread that starts it, for each agent that starts; None: nobody."""
        with self._lock:
            self._listener = listener

    def spawned(self, stop: threading.Event, pid: int) -> None:
        """The agent of the run whose stop signal is `stop` started as `pid`."""
        with self._lock:
            listener = self._listener if self._run is not None and self._run["stop"] is stop else None
            if listener is not None:
                self._run["pid"] = pid
        if listener is not None:
            listener(pid)

    def begin(self, job_id: str, mode: str) -> threading.Event:
        """A job's agent is being set up, not started yet; its stop signal is already set when a stop was asked."""
        stop = threading.Event()
        now = time.time()
        with self._lock:
            if self._armed == job_id:
                stop.set()
                self._armed = None
            self._run = {"job_id": job_id, "mode": mode, "started": now, "last": now, "state": "starting", "stop": stop}
        return stop

    def launch(self, stop: threading.Event) -> bool:
        """The agent is about to start. False when a stop came first: then it never starts, in either mode (review
        #5); from here on an auto-submitting agent is left to finish (spec section 10 item 109)."""
        with self._lock:
            run = self._run
            if run is None or run["stop"] is not stop or stop.is_set():
                return False
            run.update(state="alive", last=time.time())
            return True

    def start_process(self, stop, factory):
        """Stop and Popen are serialized. A permitted launch cannot race a prelaunch stop."""
        with self._lock:
            run = self._run
            if run is None or run["stop"] is not stop or stop.is_set():
                return None
            proc = factory()
            run.update(state="alive", last=time.time(), pid=proc.pid)
            return proc

    def touch(self) -> None:
        with self._lock:
            if self._run is not None and self._run["state"] == "alive":
                self._run["last"] = time.time()

    def end(self, stop: threading.Event) -> None:
        with self._lock:
            if self._run is not None and self._run["stop"] is stop:
                self._run.update(state="ended", last=time.time())

    def view(self) -> dict | None:
        with self._lock:
            if self._run is None:
                return None
            return {**{k: v for k, v in self._run.items() if k != "stop"}, "alive": self._run["state"] == "alive"}

    def stop(self, job_id: str, modes=("stop",)) -> str:
        """Stop `job_id`'s agent. "running": it runs in a mode not in `modes` (auto-submitting) and is left to finish;
        "stopped": it ran and is told to stop; "armed": it has not started, and now never will."""
        with self._lock:
            run = self._run
            if run is not None and run["job_id"] == job_id and run["state"] in ("starting", "alive"):
                if run["state"] == "alive" and run["mode"] not in modes:
                    return "running"
                run["stop"].set()
                return "stopped" if run["state"] == "alive" else "armed"
            self._armed = job_id
            return "armed"

    def disarm(self) -> None:
        """Forget a stop still waiting for its agent (the step it was asked in has ended)."""
        with self._lock:
            self._armed = None


LIVE = Live()


def _feed(pipe, data: bytes) -> None:
    """The agent's instructions, written from their own thread: an agent that never reads them cannot hold the run."""
    try:
        pipe.write(data)
        pipe.close()
    except (OSError, ValueError):  # the agent is gone or was ended; its run ends on its own terms
        pass


def follow(
    proc: subprocess.Popen,
    text: str,
    on_line,
    *,
    timeout: float,
    stall: float,
    drain: float,
    interval: float,
    stop: threading.Event | None = None,
    ticks=(),
) -> str | None:
    """Feed `text` to the agent and hand each line of its output to `on_line` until it ends. Returns why the run was
    cut short: "timeout" (`timeout` seconds in all), "stalled" (no output for `stall` seconds), "stopped" (`stop` was
    set), or None when it ended on its own: its output closed, or it quit and `drain` seconds passed (whatever still
    holds the output open is not the agent). `ticks` run every `interval` seconds, the first before any wait."""
    threading.Thread(target=_feed, args=(proc.stdin, text.encode("utf-8")), name="agent-input", daemon=True).start()
    fd = proc.stdout.fileno()
    start = last = time.monotonic()
    exited, next_tick, buffer, why = None, start, b"", None
    while True:
        now = time.monotonic()
        if now >= next_tick:
            for tick in ticks:
                try:
                    tick()
                except Exception as error:  # identity failure has priority over user stop
                    from .browser_session import BrowserIdentityLost

                    if isinstance(error, BrowserIdentityLost):
                        return "browser_identity_lost"
                    pass
            next_tick = time.monotonic() + interval
        if exited is None and proc.poll() is not None:
            exited = now
        if exited is not None:
            if now - exited >= drain:
                break
        elif stop is not None and stop.is_set():
            why = "stopped"
            break
        elif now - start >= timeout:
            why = "timeout"
            break
        elif now - last >= stall:
            why = "stalled"
            break
        ready, _, _ = select.select([fd], [], [], max(0.0, min(interval, next_tick - time.monotonic())))
        if not ready:
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        last = time.monotonic()
        *lines, buffer = (buffer + chunk).split(b"\n")
        for line in lines:
            on_line(line.decode("utf-8", errors="replace") + "\n")
    if buffer:
        on_line(buffer.decode("utf-8", errors="replace"))
    return why


# --- the applying Chrome while an agent works (spec section 10 item 114) -------------------------------------------

CHROME_USE = "可能有人在用投递用的 Chrome"
IGNORED = ("chrome-extension://", "devtools://")  # not tabs a person uses (as readback.IGNORED_SCHEMES)
PAGE_URL = re.compile(r"Page URL: (\S+)")
MAX_MESSAGE = 32 * 2**20


class ChromeDown(OSError):
    """The applying Chrome does not answer on its debugging port."""


def _clock(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%H:%M:%S")


def _send(sock: socket.socket, payload: bytes) -> None:
    """One masked text frame (a client must mask, RFC 6455 5.3)."""
    mask, size = os.urandom(4), len(payload)
    if size < 126:
        length = bytes([0x80 | size])
    elif size < 2**16:
        length = bytes([0x80 | 126]) + struct.pack(">H", size)
    else:
        length = bytes([0x80 | 127]) + struct.pack(">Q", size)
    sock.sendall(bytes([0x81]) + length + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def _receive(reader) -> bytes:
    """One whole message: its frames joined (text, then continuations); pings and pongs skipped."""
    parts, total = [], 0
    while True:
        head = reader.read(2)
        if len(head) < 2:
            raise ConnectionError("the websocket closed")
        fin, opcode, size = head[0] & 0x80, head[0] & 0x0F, head[1] & 0x7F
        if size == 126:
            size = struct.unpack(">H", reader.read(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", reader.read(8))[0]
        mask = reader.read(4) if head[1] & 0x80 else b""
        total += size
        if total > MAX_MESSAGE:
            raise ConnectionError("the websocket message is too large")
        payload = reader.read(size)
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 0x8:
            raise ConnectionError("the websocket closed")
        if opcode in (0x9, 0xA):
            continue
        parts.append(payload)
        if fin:
            return b"".join(parts)


def cdp_targets(binding, timeout: float = 3.0, *, expected) -> list[dict]:
    """Verified browser metadata only: no HTTP rediscovery or page attachment."""
    from . import browser_session

    return browser_session.targets(binding, expected=expected)


def _host(url: str) -> str:
    parts = urlsplit(str(url))
    return (parts.hostname or "").lower() if parts.scheme in ("http", "https") else ""


def _same(a: str, b: str) -> bool:
    return a.split("#", 1)[0].rstrip("/") == b.split("#", 1)[0].rstrip("/")


def _tab_action(event: dict) -> str | None:
    """What an agent tool call did to the tabs: "new", "close" or nothing."""
    tool, data = str(event.get("name", "")).rsplit("__", 1)[-1], event.get("input") or {}
    if tool == "browser_tabs":
        return data.get("action") if data.get("action") in ("new", "close") else None
    return {"browser_tab_new": "new", "browser_tab_close": "close", "browser_close": "close"}.get(tool)


class ChromeWatch:
    """The applying Chrome's tabs while one agent works, listed every few seconds (`check`), never touched: the tabs
    open before it started, every tab seen since with the tab that opened it and the addresses it showed, and when
    Chrome stopped answering. `report` tells what changed that the agent's own tool calls do not explain. `own`: tabs
    open before the run that the agent works in (a resumed job's held tab, spec section 10 item 100)."""

    def __init__(
        self,
        binding,
        blocked_origins,
        targets=cdp_targets,
        clock=time.time,
        own=(),
        down_after: int = 3,
        *,
        expected,
        control=False,
    ):
        self.binding, self._targets, self._clock = binding, targets, clock
        self.expected = expected
        self.control = control
        self.own = {tab_id for tab_id in own if tab_id}
        self.down_after = down_after  # misses in a row before Chrome counts as gone: one slow answer is not (review #8)
        self.misses, self.first_miss = 0, None
        self.blocked = {(urlsplit(o).hostname or "").lower().removeprefix("www.") for o in blocked_origins} - {""}
        self.before: dict[str, str] | None = None  # the tabs open before the agent started, and their addresses
        self.tabs: dict[str, dict] = {}  # every tab seen: its opener and the addresses it showed
        self.present: set[str] = set()  # the tabs at the last check
        self.down: float | None = None  # when Chrome stopped answering, after it had answered
        self.up: float | None = None  # when it answered again

    def check(self) -> None:
        now = self._clock()
        try:
            if self.control:
                from .browser_session import validate_owner

                validate_owner(self.binding, expected=self.expected)
            listed = (
                self._targets(self.binding, expected=self.expected)
                if self._targets is cdp_targets
                else self._targets(self.binding)
            )
        except ChromeDown as error:
            from . import browser_session as bs

            if isinstance(error, bs.BrowserProbeTimeout):
                # A timeout says nothing about identity. Recheck independent evidence,
                # including changes made while the blocking socket operation waited.
                if self.control:
                    bs.validate_owner(self.binding, expected=self.expected)
                else:
                    bs.validate_os(self.binding, expected=self.expected)
                    bs.validate_generation(self.binding, expected=self.expected)
            self.misses += 1
            self.first_miss = self.first_miss if self.misses > 1 else now
            if self.misses >= self.down_after and self.down is None:
                self.down = self.first_miss
            return
        except Exception as error:
            from .browser_session import BrowserIdentityLost

            if isinstance(error, BrowserIdentityLost):
                raise
            return
        pages = [t for t in listed if t.get("type") == "page" and not str(t.get("url", "")).startswith(IGNORED)]
        self.misses = 0
        if self.down is not None and self.up is None:
            self.up = now
        if self.before is None:
            self.before = {t["id"]: str(t.get("url", "")) for t in pages}
        for t in pages:
            entry = self.tabs.setdefault(t["id"], {"opener": t.get("openerId"), "urls": []})
            if str(t.get("url", "")) not in entry["urls"]:
                entry["urls"].append(str(t.get("url", "")))
        self.present = {t["id"] for t in pages}

    def _personal(self, host: str) -> bool:
        """A site the agent cannot open (apply.blocked_origins and their subdomains) or a school system."""
        return any(host == site or host.endswith("." + site) for site in self.blocked) or "edu" in host.split(".")

    def report(self, events: list[dict], pages=()) -> list[str]:
        """What changed in the applying Chrome that the agent's own tool calls (`events`; `pages`: the Page URLs its
        browser answered with) do not explain, one short line each, naming only sites (spec section 10 item 114):
        Chrome stopped answering; more new tabs without an opener than the agent opened; more of them closed than the
        agent closed; tabs open before the run closed or moved; a tab of the run on a site the agent cannot open."""
        lines = []
        if self.down is not None:  # then the tabs are compared all the same (review #8)
            line = f"投递用的 Chrome 从 {_clock(self.down)} 起探测连续超时（未据此判定浏览器关闭或身份失效）"
            lines.append(line + (f"，{_clock(self.up)} 又响应了" if self.up is not None else ""))
        if self.before is None:
            return lines
        actions = [_tab_action(event) for event in events]
        visited = {_host((e.get("input") or {}).get("url", "")) for e in events} | {_host(url) for url in pages}
        new = {tab_id: entry for tab_id, entry in self.tabs.items() if tab_id not in self.before}
        # Opened without an opener and used: a blank tab nobody used (Playwright may open one) says nothing.
        bare = {
            tab_id: entry
            for tab_id, entry in new.items()
            if not entry["opener"] and any(url not in ("", "about:blank") for url in entry["urls"])
        }
        extra = len(bare) - actions.count("new")
        if extra > 0:
            hosts = sorted({h for e in bare.values() for h in map(_host, e["urls"]) if h and h not in visited})
            lines.append(f"运行中多了 {extra} 个不是 agent 开的新标签页（{'、'.join(hosts) or '新标签页'}）")
        gone = len([tab_id for tab_id in bare if tab_id not in self.present]) - actions.count("close")
        if gone > 0:
            lines.append(f"这次运行开的标签页有 {gone} 个被关掉了，不是 agent 关的")
        old = {tab_id: url for tab_id, url in self.before.items() if tab_id not in self.own}
        shut = [tab_id for tab_id in old if tab_id not in self.present]
        moved = {
            tab_id: [u for u in self.tabs[tab_id]["urls"] if not _same(u, url)]
            for tab_id, url in old.items()
            if tab_id in self.present
        }
        moved = {tab_id: urls for tab_id, urls in moved.items() if urls}
        if shut or moved:
            counts = [f"{len(shut)} 个被关掉"] * bool(shut) + [f"{len(moved)} 个换了地址"] * bool(moved)
            hosts = sorted({_host(u) for urls in moved.values() for u in urls} - {""})
            lines.append("开始前就开着的标签页里，" + "、".join(counts) + (f"（{'、'.join(hosts)}）" if hosts else ""))
        personal = sorted({h for e in new.values() for h in map(_host, e["urls"]) if h and self._personal(h)})
        if personal:
            lines.append(f"这次运行开的标签页打开过 {'、'.join(personal)}：agent 打不开这类网站")
        return lines
