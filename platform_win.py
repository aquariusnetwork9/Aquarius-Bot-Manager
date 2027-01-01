"""
Windows-native supervision backend for Aquarius Bot Manager.

Replaces tmux (process supervision), /proc (CPU/RSS monitoring), and
systemd-run/cgroups (resource limits) with Windows-native equivalents. Mirrors
the function contracts of the Linux implementation in manager.py so the rest
of the file (web UI, CLI, order/routing logic) needs no changes:

    start(inst) -> status string
    stop(inst) -> status string
    instance_status(inst) -> "stopped" | "crashed" | "running"
    instance_stats(inst) -> {"pid", "cpu_pct", "rss", "procs"} or None
    logs(inst, lines) -> str
    send_command(inst, command) -> "sent"  (raises ValueError if not running)
    rename(old_name, new_name) -> None
    adopt(inst, pid) -> bool

ARCHITECTURE -- why a detached helper process, not just a thread:
tmux is a long-lived daemon that outlives any single `manager.py` invocation,
so the Linux CLI's `start` in one process and a later `send`/`status`/`stop`
in a separate process both talk to the same tmux server. Python has no
equivalent daemon, and `python manager.py start ...` is a short-lived
process that exits almost immediately after launching the bot -- an
in-process reader thread would die with it before capturing any output, and
a later CLI invocation has no access to another process's pipe handles at
all on Windows.

So win_start() launches a small DETACHED HELPER (this same file, run as
`python platform_win.py _helper <name> <config_path>`) instead of launching
the bot directly. The helper: owns the actual bot Popen (stdout/stderr/stdin
pipes), runs the reader thread that appends raw bytes to <name>.log, and
listens on a localhost TCP port for control commands (LOGS/SEND/STOP) so
ANY later process -- the CLI or `serve` -- can reach the bot's live stdin
and recent output, not just whichever process happened to call win_start.
The helper's own PID and port are written to <name>.pid; that file is the
only state any other function in this module needs to read.

This gives the Windows path the same operational shape tmux gives Linux:
start from one process, manage from any other, including live console
input -- which a simpler "redirect stdout to a file" design could not do.

ONE REAL GAP VS. TMUX, STRUCTURAL, NOT A BUG:
Adopted instances (an already-running java.exe found via WMI, not launched
by us -- see the Adoption section below) have no helper, so no stdin pipe
and no log file capturing from process start -- only status/stats/stop work
for them, via the bare PID. send_command()/logs() raise/report this
explicitly rather than silently doing nothing.
"""

import collections
import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from ctypes import wintypes

import psutil

CREATE_NEW_PROCESS_GROUP = 0x00000200
CTRL_BREAK_EVENT = 1
DETACHED_PROCESS = 0x00000008
LOG_BUFFER_LINES = 2000
LOG_TAIL_READ_BYTES = 256 * 1024  # cap how much of the on-disk log file a read scans
CONTROL_TIMEOUT_SEC = 5
HELPER_EXIT_WAIT_SEC = 3
HELPER_SCAN_TTL_SEC = 15
_HELPER_SCAN = {"t": 0.0, "by_name": {}}
_HELPER_SCAN_LOCK = threading.Lock()   # one process-list scan at a time; parallel status checks share its result

kernel32 = ctypes.windll.kernel32


def _helper_launch_args():
    """Argv prefix that runs this file's _helper mode as a subprocess.
    Unfrozen (plain `python manager.py ...`): sys.executable IS a real
    interpreter and __file__ IS this real .py file, so `[sys.executable,
    __file__]` works exactly as it always has.
    Frozen (PyInstaller): sys.executable is the frozen exe itself (not a
    real interpreter) and there's no standalone platform_win.py file to
    hand it -- the exe's own build bundles a minimal real Python runtime
    plus a copy of this script under a 'pyrt/' subdirectory next to the
    exe for exactly this purpose (see docs/windows-exe-build.md), and this
    returns a path into THAT bundle instead."""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
        bundled_python = os.path.join(base, "pyrt", "python.exe")
        bundled_script = os.path.join(base, "pyrt", "platform_win.py")
        if not os.path.exists(bundled_python) or not os.path.exists(bundled_script):
            raise RuntimeError(
                f"frozen build is missing its bundled helper runtime "
                f"(expected {bundled_python} and {bundled_script} -- "
                f"see docs/windows-exe-build.md's manager.exe build step)")
        return [bundled_python, bundled_script]
    return [sys.executable, os.path.abspath(__file__)]


# Where state files (<name>.pid, <name>.log) live, and the instances.json
# path itself -- both set once by manager.py's load_config() at startup,
# since platform_win.py has no config object of its own and win_start() needs
# to pass the config path to the detached helper process (see win_start).
# Falls back to a local "state" dir if never set, so this module still works
# if imported standalone (e.g. in a test).
_STATE_DIR = None
_CONFIG_PATH = None


def set_state_dir(path):
    global _STATE_DIR
    _STATE_DIR = path
    os.makedirs(path, exist_ok=True)


def set_config_path(path):
    global _CONFIG_PATH
    _CONFIG_PATH = path


def _state_dir():
    if _STATE_DIR is None:
        set_state_dir(os.path.join(os.getcwd(), ".abm-state"))
    return _STATE_DIR


def _pid_file(name):
    return os.path.join(_state_dir(), f"{name}.pid")


def _log_file(name):
    return os.path.join(_state_dir(), f"{name}.log")


def _lock_file(name):
    return os.path.join(_state_dir(), f"{name}.startlock")


def _crash_file(name):
    """Marker left by the helper when the bot dies on its own. The helper itself exits a few
    seconds later, and the scheduler's watchdog only polls every ~30s, so without a marker that
    outlives the helper every crash would read as a plain "stopped" and never be restarted."""
    return os.path.join(_state_dir(), f"{name}.crashed")


def _clear_crash(name):
    try:
        os.remove(_crash_file(name))
    except OSError:
        pass


LOCK_STALE_SEC = 30  # a lock older than this is assumed abandoned by a dead/crashed process


class _StartLock:
    """Serializes win_start()'s check-then-launch sequence for one instance
    name across processes. Without this, two 'start' calls close together
    (a manual CLI start racing the service's own autostart, say) can both
    pass the "not already running" check before either writes its pid file
    -- launching two independent helper+bot pairs, where the second one's
    pid-file write silently orphans the first (confirmed hitting this for
    real while testing: a helper+java pair left running with no pid file
    pointing at it anymore, unreachable and unstoppable through the manager).
    Implemented as an exclusive-create lock file -- plain and dependency-free,
    which is all this needs since the critical section is just a few
    milliseconds of file I/O, not something worth a real IPC mutex for."""

    def __init__(self, name):
        self.path = _lock_file(name)
        self._fd = None

    def __enter__(self):
        deadline = time.time() + 10
        while True:
            try:
                self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self._fd, str(time.time()).encode())
                return self
            except FileExistsError:
                try:
                    age = time.time() - os.path.getmtime(self.path)
                    if age > LOCK_STALE_SEC:
                        os.remove(self.path)
                        continue
                except OSError:
                    continue  # someone else just removed it; retry the create
                if time.time() > deadline:
                    raise TimeoutError(f"timed out waiting for start lock on {self.path}")
                time.sleep(0.1)

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
        try:
            os.remove(self.path)
        except OSError:
            pass


def _write_pid_file(name, helper_pid, port, launch_cmd):
    with open(_pid_file(name), "w", encoding="utf-8") as f:
        json.dump({"pid": helper_pid, "port": port, "launch_cmd": launch_cmd,
                   "started": time.time()}, f)


def _read_pid_file(name):
    try:
        with open(_pid_file(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _remove_pid_file(name):
    try:
        os.remove(_pid_file(name))
    except OSError:
        pass


def _is_alive(pidinfo):
    """A helper record is "alive" if its process exists AND it still answers
    on its control port -- catches the case where the helper process died
    but something else later reused the same PID."""
    if not pidinfo or not psutil.pid_exists(pidinfo.get("pid", -1)):
        return False
    return _control_request(pidinfo, "PING") == "PONG"


def _is_helper_pid(pid, name):
    """True if `pid` really is this bot's helper (a bare pid check can match a recycled PID)."""
    try:
        cmd = psutil.Process(pid).cmdline()
    except (psutil.Error, OSError):
        return False
    return "_helper" in cmd and name in cmd


def _scan_helpers(fresh=False):
    """{bot name: helper pid} for every helper of THIS config, read from the process list.
    Cached briefly: the status path calls this for every bot without a pid file on every poll."""
    asked = time.time()
    if not fresh and asked - _HELPER_SCAN["t"] < HELPER_SCAN_TTL_SEC:
        return _HELPER_SCAN["by_name"]
    with _HELPER_SCAN_LOCK:
        if _HELPER_SCAN["t"] >= asked:              # another thread scanned while we waited: use its result
            return _HELPER_SCAN["by_name"]
        return _scan_helpers_now()


def _scan_helpers_now():
    now = time.time()
    found = {}
    want = os.path.normcase(os.path.abspath(_CONFIG_PATH or ""))
    for p in psutil.process_iter(["pid", "name"]):
        # helpers are always a python interpreter (or the frozen ABM exe): reading a command line is the slow
        # part on Windows, so only do it for those, not for every process on the box
        pname = (p.info.get("name") or "").lower()
        if not (pname.startswith("python") or pname.startswith("abm") or pname.startswith("aquarius")):
            continue
        try:
            cmd = p.cmdline() or []
        except (psutil.Error, OSError):
            continue
        if "_helper" not in cmd:
            continue
        i = cmd.index("_helper")
        if len(cmd) > i + 2 and os.path.normcase(os.path.abspath(cmd[i + 2])) == want:
            found[cmd[i + 1]] = p.info["pid"]
    _HELPER_SCAN.update(t=now, by_name=found)
    return found


def _recover_pidinfo(name, fresh=False):
    """Re-attach to a bot whose pid file is gone but whose helper still runs. Without this a live bot
    reads as stopped, Stop can't reach it, and Start launches a second copy on top of it."""
    pid = _scan_helpers(fresh).get(name)
    if not pid or not _is_helper_pid(pid, name):
        return None
    try:
        ports = [c.laddr.port for c in psutil.Process(pid).net_connections("tcp")
                 if c.status == psutil.CONN_LISTEN]
    except (psutil.Error, OSError):
        return None
    for port in ports:
        if _control_request({"pid": pid, "port": port}, "STATUS") == "RUNNING":
            _write_pid_file(name, pid, port, "")
            _clear_crash(name)
            return _read_pid_file(name)
    return None


def _live_pidinfo(name, fresh=False):
    return _read_pid_file(name) or _recover_pidinfo(name, fresh)


def _wait_helper_exit(pid, timeout=HELPER_EXIT_WAIT_SEC):
    """Wait out a helper after STOP. A start that overlaps the old helper's exit gets its new pid
    file deleted by that helper, which is how live bots used to end up untracked."""
    try:
        psutil.Process(pid).wait(timeout)
    except (psutil.Error, OSError):
        pass


def _control_request(pidinfo, request, timeout=CONTROL_TIMEOUT_SEC):
    """Send one line to the helper's control port, return its one-line reply,
    or None on any failure (helper gone, port closed, timeout)."""
    if not pidinfo or not pidinfo.get("port"):
        return None
    try:
        with socket.create_connection(("127.0.0.1", pidinfo["port"]), timeout=timeout) as s:
            s.sendall((request + "\n").encode("utf-8"))
            s.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks).decode("utf-8", errors="replace")
    except OSError:
        return None


def _merged_env(inst):
    env = os.environ.copy()
    extra = inst.get("env") or {}
    env.update({str(k): str(v) for k, v in extra.items()})
    # A start from the CLI (not the long-running manager, whose serve() already did this) may have no
    # java on PATH: fall back to the private JRE the setup wizard downloaded, if there is one.
    if not shutil.which("java", path=env.get("PATH", "")):
        b = _bundled_java_bin()
        if b:
            env["PATH"] = b + os.pathsep + env.get("PATH", "")
    return env


# ---------------------------------------------------------------------------
# Public API: start / stop / status / logs / send_command
# ---------------------------------------------------------------------------

def win_start(inst):
    name = inst["name"]

    if inst.get("adopted_pid"):
        pid = inst["adopted_pid"]
        return "already running" if psutil.pid_exists(pid) else \
            "error: adopted process is no longer running (un-adopt it to launch fresh)"

    # Serializes the whole check-then-launch sequence across processes --
    # see _StartLock's docstring for the real orphaned-helper bug this
    # closes (two concurrent starts for the same name both passing the
    # "not already running" check before either's pid file existed).
    try:
        with _StartLock(name):
            return _win_start_locked(inst)
    except TimeoutError as e:
        return f"error: {e}"


def _win_start_locked(inst):
    name = inst["name"]

    existing = _live_pidinfo(name, fresh=True)
    if _is_alive(existing):
        return "already running"
    _clear_crash(name)      # a fresh start supersedes any earlier crash

    d = inst["dir"]
    if not os.path.isdir(d):
        return f"error: dir not found: {d}"

    launch_cmd, note = _win_launch_command(inst)
    lim = inst.get("limits") or {}
    mem_bytes = None
    if lim.get("memory"):
        try:
            from manager import parse_mem_to_bytes
            mem_bytes = parse_mem_to_bytes(lim["memory"])
        except Exception:
            note += " (memory limit not applied: could not parse limit value)"

    if not _CONFIG_PATH:
        return "error: internal: config path not set (platform_win.set_config_path was never called)"
    try:
        helper_args = _helper_launch_args() + ["_helper", name, _CONFIG_PATH]
    except RuntimeError as e:
        return f"error: {e}"
    if mem_bytes:
        helper_args += ["--mem-limit", str(int(mem_bytes))]

    # DETACHED_PROCESS + its own process group: the helper must survive this
    # CLI process exiting, and not receive Ctrl+C/console-close signals meant
    # for whoever invoked `manager.py` interactively.
    helper = subprocess.Popen(
        helper_args,
        cwd=d,
        env=_merged_env(inst),
        creationflags=CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )

    # Wait for the helper to report its control port via the pid file (it
    # writes this itself once its listener socket is bound).
    deadline = time.time() + 10
    port = None
    while time.time() < deadline:
        info = _read_pid_file(name)
        if info and info.get("pid") == helper.pid and info.get("port"):
            port = info["port"]
            break
        if helper.poll() is not None:
            return "error: helper process exited before starting (check logs)"
        time.sleep(0.1)
    if port is None:
        return "error: helper did not become ready in time"

    return "started" + note


def win_stop(inst):
    name = inst["name"]

    if inst.get("adopted_pid"):
        pid = inst["adopted_pid"]
        if psutil.pid_exists(pid):
            try:
                psutil.Process(pid).terminate()
            except psutil.Error:
                pass
        return "stopped"

    pidinfo = _live_pidinfo(name, fresh=True)
    if not _is_alive(pidinfo):
        _remove_pid_file(name)
        _clear_crash(name)      # an explicit stop acknowledges a crash, so the watchdog won't revive it
        return "not running"

    timeout = int(inst.get("stop_timeout", 15))
    reply = _control_request(pidinfo, f"STOP {timeout}", timeout=timeout + 5)
    if reply is None:
        # helper didn't answer at all -- force-kill whatever's left (helper + bot)
        _kill_tree(pidinfo["pid"])
    _wait_helper_exit(pidinfo["pid"])
    _remove_pid_file(name)
    _HELPER_SCAN["t"] = 0.0
    return "stopped"


def win_instance_status(inst):
    name = inst["name"]

    if inst.get("adopted_pid"):
        pid = inst["adopted_pid"]
        return "running" if psutil.pid_exists(pid) else "stopped"

    pidinfo = _live_pidinfo(name)
    if not pidinfo:
        return "crashed" if os.path.isfile(_crash_file(name)) else "stopped"
    reply = _control_request(pidinfo, "STATUS")
    if reply in ("RUNNING", "CRASHED", "STOPPED"):
        if reply != "RUNNING":
            _remove_pid_file(name)
        if reply != "CRASHED":
            _clear_crash(name)
        return reply.lower()
    # No answer. A helper that is merely slow keeps its pid file: dropping it here would orphan a live bot.
    if _is_helper_pid(pidinfo.get("pid", -1), name):
        return "running"
    # helper process itself is gone (killed externally, box rebooted, etc.)
    _remove_pid_file(name)
    return "crashed" if os.path.isfile(_crash_file(name)) else "stopped"


def win_logs(inst, lines=300):
    name = inst["name"]

    if inst.get("adopted_pid"):
        return ("(adopted process: no captured output -- Aquarius Bot Manager did not "
                "launch this process, so it has no stdout pipe to read from)")

    pidinfo = _live_pidinfo(name)
    if _is_alive(pidinfo):
        reply = _control_request(pidinfo, f"LOGS {int(lines)}")
        if reply is not None:
            return reply

    # Helper unreachable/gone: fall back to the tail of the on-disk log file
    # (still useful right after a crash, before the pid file gets cleaned up).
    path = _log_file(name)
    if not os.path.exists(path):
        return "(not running)"
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - LOG_TAIL_READ_BYTES))
            data = f.read()
        text = data.decode("utf-8", errors="replace")
        return "\n".join(text.splitlines()[-int(lines):])
    except OSError as e:
        return f"(error reading logs: {e})"


def win_send_command(inst, command):
    name = inst["name"]

    if inst.get("adopted_pid"):
        raise ValueError("adopted process: no input pipe available (Aquarius Bot Manager did not launch this process)")

    pidinfo = _live_pidinfo(name)
    if not _is_alive(pidinfo):
        raise ValueError("instance is not running")
    command = (command or "").rstrip("\n")
    reply = _control_request(pidinfo, f"SEND {command}")
    if reply != "OK":
        raise ValueError(f"could not write to instance stdin: {reply or 'helper unreachable'}")
    return "sent"


def win_rename(old_name, new_name):
    pidinfo = _read_pid_file(old_name)
    if _is_alive(pidinfo):
        _control_request(pidinfo, f"RENAME {new_name}")
    for mover in (_pid_file, _log_file):
        old_path, new_path = mover(old_name), mover(new_name)
        if os.path.exists(old_path):
            try:
                os.replace(old_path, new_path)
            except OSError:
                pass


def live_session_count():
    """How many .pid files on disk point at a still-alive helper -- the
    durable, cross-process analog of len(tmux list-sessions)."""
    d = _state_dir()
    try:
        names = [f[:-4] for f in os.listdir(d) if f.endswith(".pid")]
    except OSError:
        return 0
    return sum(1 for name in names if _is_alive(_read_pid_file(name)))


def win_sweep(known_names):
    """Stop every live helper+bot pair found on disk under .abm-state/, not
    just the ones in the current instances.json (known_names). For full box
    teardown or cleaning up after a deleted/renamed instance whose pid file
    was never reached by a normal `stop` -- the one gap a config-driven
    `stop all` can't cover, since it only ever walks cfg["instances"].
    Reuses win_stop() exactly as every other caller does (same timeout
    default, same force-kill-on-no-reply fallback) rather than a second kill
    path. Returns a list of (name, result, known) tuples."""
    d = _state_dir()
    try:
        names = [f[:-4] for f in os.listdir(d) if f.endswith(".pid")]
    except OSError:
        return []
    results = []
    for name in names:
        pidinfo = _read_pid_file(name)
        if not _is_alive(pidinfo):
            _remove_pid_file(name)
            continue
        result = win_stop({"name": name})
        results.append((name, result, name in known_names))
    return results


def win_pid_for(inst):
    """Live PID of the actual bot process (not the helper) for stats/monitoring,
    or None. Works regardless of which process started it."""
    if inst.get("adopted_pid"):
        pid = inst["adopted_pid"]
        return pid if psutil.pid_exists(pid) else None

    pidinfo = _live_pidinfo(inst["name"])
    if not _is_alive(pidinfo):
        return None
    reply = _control_request(pidinfo, "PID")
    try:
        return int(reply)
    except (TypeError, ValueError):
        return None


def _kill_tree(pid):
    try:
        root = psutil.Process(pid)
        for p in [root] + root.children(recursive=True):
            try:
                p.kill()
            except psutil.Error:
                pass
    except psutil.Error:
        pass


# ---------------------------------------------------------------------------
# Adoption: attach to an already-running, unmanaged process via WMI/psutil.
#
# Persisted as inst["adopted_pid"] in instances.json itself (see
# manager.py's adopt_session_win) -- the Windows analog of Linux's
# inst["session"] pin. No helper, no state file -- every function above
# checks inst.get("adopted_pid") first and goes straight to the bare PID.
# ---------------------------------------------------------------------------

def list_candidate_processes():
    """List java.exe (and similar) processes with their command line, for the
    adoption UI to match against an instance's launch_cmd/jar name."""
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline", "cwd"]):
        try:
            info = p.info
            name = (info.get("name") or "").lower()
            if "java" in name or name.startswith("aquariusproxy"):
                out.append({
                    "pid": info["pid"],
                    "name": info.get("name"),
                    "cmdline": " ".join(info.get("cmdline") or []),
                    "cwd": info.get("cwd"),
                })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return out


def adopt(inst, pid):
    """Confirm pid is alive before manager.py persists it as inst['adopted_pid'].
    Returns True on success, False if the PID is no longer alive."""
    return psutil.pid_exists(pid)


# ---------------------------------------------------------------------------
# Resource limits: Windows Job Objects (memory cap only for v1 -- CPU
# throttling via JOBOBJECT_CPU_RATE_CONTROL_INFORMATION is a deferred
# fast-follow, same as the Linux side's cgroup-unavailable degrade path).
# Applied by the HELPER process (see _HelperServer._launch below), since
# AssignProcessToJobObject needs a handle to the bot process, which only
# the helper (its direct parent) has.
# ---------------------------------------------------------------------------

JobObjectExtendedLimitInformation = 9
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _apply_job_memory_limit(proc_handle, mem_bytes):
    """Create a Job Object capping total memory, assign proc_handle to it.
    Returns (job_handle_or_None, error_note_str)."""
    try:
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None, " (memory limit not applied: CreateJobObjectW failed)"

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_JOB_MEMORY
        info.JobMemoryLimit = int(mem_bytes)

        ok = kernel32.SetInformationJobObject(
            job, JobObjectExtendedLimitInformation,
            ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(job)
            return None, " (memory limit not applied: SetInformationJobObject failed)"

        ok = kernel32.AssignProcessToJobObject(job, proc_handle)
        if not ok:
            kernel32.CloseHandle(job)
            return None, " (memory limit not applied: AssignProcessToJobObject failed)"

        return job, ""
    except Exception as e:
        return None, f" (memory limit not applied: {e})"


def job_objects_supported():
    """Windows Job Objects are available on every supported Windows version;
    this always returns True and exists only to mirror the Linux side's
    _supports_cgroup_limits() check/UI-note shape."""
    return True


def _win_launch_command(inst):
    """Shell string for Popen(shell=True). CPU limits aren't enforced yet on
    Windows (deferred fast-follow) -- note that explicitly, same shape as the
    Linux "(limits not enforced)" degrade path."""
    launch = inst["launch_cmd"]
    # A bare "launch.bat" relies on cmd searching the current folder, which fails when
    # NoDefaultCurrentDirectoryInExePath is set (a common hardening). If the first word is a
    # file sitting in the bot's own folder, spell it ".\launch.bat" so it always resolves.
    first = launch.split(None, 1)[0] if launch.strip() else ""
    if first and not any(c in first for c in '\\/:"') \
            and os.path.isfile(os.path.join(inst.get("dir") or "", first)):
        launch = ".\\" + launch.lstrip()
    lim = {k: v for k, v in (inst.get("limits") or {}).items() if v}
    if lim.get("cpu"):
        return launch, " (CPU limit not enforced on Windows yet — memory limits only)"
    return launch, ""


# ---------------------------------------------------------------------------
# Host-level sysinfo (replaces /proc/meminfo, os.statvfs, os.getloadavg, etc.)
# ---------------------------------------------------------------------------

def win_sysinfo():
    info = {}
    try:
        vm = psutil.virtual_memory()
        info["mem_total"] = vm.total
        info["mem_available"] = vm.available
    except Exception:
        info["mem_total"] = info["mem_available"] = None
    try:
        du = shutil.disk_usage("C:\\")
        info["disk_total"] = du.total
        info["disk_free"] = du.free
    except Exception:
        info["disk_total"] = info["disk_free"] = None
    # No Windows equivalent of load average -- omit rather than approximate.
    info["load"] = None
    try:
        import platform as _platform
        info["os"] = _platform.platform()
    except Exception:
        info["os"] = None
    return info


# ---------------------------------------------------------------------------
# System actions: winget / shutdown (replaces apt-get / sudo reboot).
# Dropped on Windows: the "pip" action (installs python3-pip via apt --
# meaningless on Windows, where this script already requires a real Python).
# Gated by the same settings["system_actions_enabled"] flag as Linux.
#
# Consumed by manager.py's run_system_action_win(), which reuses the existing
# SYS_JOB-based output streaming ("update") and detached-Popen ("reboot") paths
# rather than duplicating that logic here.
# ---------------------------------------------------------------------------

SYSTEM_COMMANDS_WIN = {
    "update": ["winget", "upgrade", "--all", "--silent",
               "--accept-source-agreements", "--accept-package-agreements"],
    "reboot": ["shutdown", "/r", "/t", "5"],
}

# Where the app keeps the things it downloads for itself (Java). Lives next to the
# code so a customer never installs anything system-wide, and so the boot task
# (which runs as SYSTEM, with a different PATH) finds the same JRE the wizard installed.
RUNTIME_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime")
JAVA_DIR = os.path.join(RUNTIME_DIR, "java")
# Adoptium's "latest GA" redirect: always resolves to the current Temurin 21 JRE zip.
# A JRE (not JDK) is enough -- bot instances only ever run `java -jar ...`.
JAVA_URL = "https://api.adoptium.net/v3/binary/latest/21/ga/windows/x64/jre/hotspot/normal/eclipse"


def _bundled_java_bin():
    """<runtime>/java/<jdk-folder>/bin if a previous ensure_java() put a JRE there, else None."""
    try:
        for d in sorted(os.listdir(JAVA_DIR)):
            b = os.path.join(JAVA_DIR, d, "bin")
            if os.path.isfile(os.path.join(b, "java.exe")):
                return b
    except OSError:
        pass
    return None


def ensure_java():
    """Make `java` reachable for this process, installing a private JRE if there is none.
    No winget, no installer UI, no admin needed: downloads Temurin 21 as a zip into
    runtime/java and prepends it to this process's PATH (children -- the bots -- inherit it).
    A Java already on PATH, or a per-instance JAVA_HOME, is never overridden. Returns True if
    java is available on return, False if the download/unpack failed (callers surface that)."""
    if shutil.which("java"):
        return True
    b = _bundled_java_bin()
    if not b:
        import tempfile
        import urllib.request
        import zipfile
        print("No Java found -- downloading Temurin 21 JRE (one-time)...")
        try:
            os.makedirs(JAVA_DIR, exist_ok=True)
            with tempfile.TemporaryDirectory() as tmp:
                zpath = os.path.join(tmp, "jre.zip")
                # Adoptium's CDN 403s urllib's default "Python-urllib" agent, so identify ourselves.
                req = urllib.request.Request(JAVA_URL, headers={"User-Agent": "AquariusBotManager"})
                with urllib.request.urlopen(req, timeout=120) as r, open(zpath, "wb") as f:
                    shutil.copyfileobj(r, f)
                with zipfile.ZipFile(zpath) as z:
                    z.extractall(JAVA_DIR)
        except Exception as e:
            print(f"Java download failed: {e}")
            return False
        b = _bundled_java_bin()
    if not b:
        print("Java download finished but java.exe wasn't found in it.")
        return False
    os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")
    print(f"Java ready: {b}")
    return bool(shutil.which("java"))


# ---------------------------------------------------------------------------
# Start-at-boot, without NSSM or a command line: a built-in Windows scheduled
# task that runs the manager as SYSTEM at startup (so it's up before anyone logs
# in) and restarts it if it dies. Needs the process to be elevated, which the
# double-click start file arranges (the user just clicks "Yes" on the UAC prompt).
# ---------------------------------------------------------------------------
BOOT_TASK_NAME = "AquariusBotManager"


def _ps(script, timeout=60):
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-Command", script], capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def boot_task_state():
    """'enabled' | 'disabled' | 'absent' for the start-at-boot task."""
    rc, out = _ps(f"(Get-ScheduledTask -TaskName '{BOOT_TASK_NAME}' -ErrorAction SilentlyContinue).State")
    if rc != 0 or not out:
        return "absent"
    return "disabled" if out.strip().lower() == "disabled" else "enabled"


_RESTART = """
import json, subprocess, sys, time
import psutil
a = json.loads(sys.argv[1])
time.sleep(1.5)
p = psutil.Process(a["pid"])
p.kill(); p.wait(20)
for _ in range(10):
    if not a["task"]:
        subprocess.Popen(a["cmd"], cwd=a["cwd"], creationflags=a["flags"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        break
    if subprocess.run(["schtasks", "/Run", "/TN", a["task"]], capture_output=True, creationflags=0x08000000).returncode == 0:
        break
    time.sleep(1)
"""


def restart_self():
    """End this manager in a moment and start it again the way it was started. The bots run in helpers of their own
    and stay up. Under the startup task it has to come back through the task, or Windows loses track of it."""
    me = psutil.Process()
    parent = me.parent()
    flags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS
    info = {"pid": me.pid, "cmd": me.cmdline(), "cwd": me.cwd(), "flags": flags,
            "task": BOOT_TASK_NAME if parent and parent.name().lower() == "svchost.exe" else ""}
    subprocess.Popen([sys.executable, "-c", _RESTART, json.dumps(info)], cwd=me.cwd(), creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def set_boot_task(enabled, config_path, host="127.0.0.1", port=8765):
    """Create/refresh (enabled=True) or remove (False) the start-at-boot task. Returns (ok, message)."""
    if not enabled:
        _ps(f"Unregister-ScheduledTask -TaskName '{BOOT_TASK_NAME}' -Confirm:$false -ErrorAction SilentlyContinue")
        return True, "Start-at-boot turned off."
    if not is_admin():
        return False, "Needs administrator rights -- close this, then right-click the start file and choose Run as administrator."
    app_dir = os.path.dirname(os.path.abspath(__file__))
    # pythonw, not python: no console window for a service-style task.
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(exe):
        exe = sys.executable
    args = f'manager.py --config "{config_path}" serve --host {host} --port {port}'
    script = (
        f"$a = New-ScheduledTaskAction -Execute '{exe}' -Argument '{args}' -WorkingDirectory '{app_dir}'; "
        "$t = New-ScheduledTaskTrigger -AtStartup; "
        "$p = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest; "
        "$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable "
        "-ExecutionTimeLimit ([TimeSpan]::Zero); "
        f"Register-ScheduledTask -TaskName '{BOOT_TASK_NAME}' -Action $a -Trigger $t -Principal $p "
        "-Settings $s -Force | Out-Null"
    )
    rc, out = _ps(script)
    if rc != 0:
        return False, f"Couldn't create the startup task: {out[-300:]}"
    return True, "The manager will now start automatically whenever this PC boots."


# ---------------------------------------------------------------------------
# The detached helper process itself: `python platform_win.py _helper <name> <config_path>`
# ---------------------------------------------------------------------------

class _HelperServer:
    """Owns the bot's Popen, the reader thread, and a localhost TCP control
    socket. One instance per helper process (one helper per bot instance)."""

    def __init__(self, name, inst, mem_limit_bytes):
        self.name = name
        self.inst = inst
        self.mem_limit_bytes = mem_limit_bytes
        self.proc = None
        self.job_handle = None
        self.log = collections.deque(maxlen=LOG_BUFFER_LINES)
        self.log_lock = threading.Lock()
        self.log_fh = None
        self.expected_stop = False
        self.sock = None

    def launch(self):
        d = self.inst["dir"]
        launch_cmd, _note = _win_launch_command(self.inst)
        log_path = _log_file(self.name)
        try:
            open(log_path, "wb").close()  # fresh log for a fresh run, like a new tmux pane
        except OSError:
            pass
        self.proc = subprocess.Popen(
            launch_cmd,
            cwd=d,
            env=_merged_env(self.inst),
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE,
            creationflags=CREATE_NEW_PROCESS_GROUP,
        )
        try:
            self.log_fh = open(log_path, "ab")
        except OSError:
            self.log_fh = None
        if self.mem_limit_bytes:
            self.job_handle, _note = _apply_job_memory_limit(int(self.proc._handle), self.mem_limit_bytes)
        threading.Thread(target=self._reader_loop, daemon=True).start()

    def _reader_loop(self):
        try:
            for raw_line in self.proc.stdout:
                with self.log_lock:
                    self.log.append(raw_line)
                if self.log_fh:
                    try:
                        self.log_fh.write(raw_line)
                        self.log_fh.flush()
                    except OSError:
                        pass
        except (OSError, ValueError):
            pass
        finally:
            if self.log_fh:
                try:
                    self.log_fh.close()
                except OSError:
                    pass

    def status(self):
        rc = self.proc.poll()
        if rc is None:
            return "RUNNING"
        return "STOPPED" if self.expected_stop else "CRASHED"

    def logs(self, lines):
        with self.log_lock:
            buf = list(self.log)[-lines:]
        try:
            return b"".join(buf).decode("utf-8", errors="replace")
        except Exception:
            return "(error decoding log buffer)"

    def send(self, command):
        if self.proc.poll() is not None:
            return "ERR instance is not running"
        try:
            self.proc.stdin.write((command + "\r\n").encode())
            self.proc.stdin.flush()
            return "OK"
        except (OSError, ValueError) as e:
            return f"ERR {e}"

    def stop(self, timeout):
        # self.proc is the cmd.exe wrapper (see _win_launch_command/launch()
        # above) -- terminating just that one process orphans the real java
        # child instead of killing it, so every exit path here must kill the
        # whole tree (cmd.exe + java.exe + any of java's own children), via
        # _kill_tree, not self.proc.terminate()/.kill() alone.
        self.expected_stop = True
        if self.proc.poll() is not None:
            return
        # Remember who's in the tree now: once the wrapper exits its children are no longer
        # reachable through it, and a straggler would keep holding the bot's port and lock file.
        try:
            tree = psutil.Process(self.proc.pid).children(recursive=True)
        except psutil.Error:
            tree = []
        cmd = self._graceful_command()
        if cmd:
            # Typed into the bot's own console, exactly like the dashboard's console box. There is
            # no console to signal on Windows (the helper is detached), so this is the only clean
            # way to get the bot's shutdown path (save config, close the server) to run.
            self.send(cmd)
        else:
            try:
                kernel32.GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, self.proc.pid)
            except OSError:
                pass
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                break
            time.sleep(0.4)
        else:
            _kill_tree(self.proc.pid)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for p in tree:
            try:
                if p.is_running():
                    p.kill()
            except psutil.Error:
                pass

    def _graceful_command(self):
        """Console command that makes this bot exit cleanly, or None if we don't know one.
        An instance can set "stop_command" (empty string disables it). Otherwise a bot with a
        launch_config.json is an AquariusProxy/ZenithProxy launcher, whose `shutdown` command
        saves config, closes the server and stops the launcher from restarting it."""
        if "stop_command" in self.inst:
            return (self.inst.get("stop_command") or "").strip() or None
        if os.path.isfile(os.path.join(self.inst.get("dir") or "", "launch_config.json")):
            return "shutdown"
        return None

    def close_job(self):
        if self.job_handle:
            try:
                kernel32.CloseHandle(self.job_handle)
            except Exception:
                pass
            self.job_handle = None


def _run_helper(name, config_path, mem_limit_bytes):
    """Entry point when this file is run as `python platform_win.py _helper ...`.
    Loads just enough of instances.json to find this one instance's launch
    config (not manager.py's full config machinery, to keep this process's
    own footprint tiny and independent of the rest of the app)."""
    with open(config_path, encoding="utf-8") as f:
        data = json.load(f)
    inst = next((i for i in data.get("instances", []) if i["name"] == name), None)
    if inst is None:
        print(f"platform_win helper: no such instance '{name}' in {config_path}", file=sys.stderr)
        sys.exit(1)
    inst.setdefault("launch_cmd", "./launch.sh")

    set_state_dir(os.path.join(os.path.dirname(os.path.abspath(config_path)), ".abm-state"))

    srv = _HelperServer(name, inst, mem_limit_bytes)
    srv.launch()

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]
    _write_pid_file(name, os.getpid(), port, inst["launch_cmd"])

    def handle_conn(conn):
        try:
            conn.settimeout(CONTROL_TIMEOUT_SEC)
            data = b""
            while b"\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            line = data.decode("utf-8", errors="replace").strip()
            if line == "PING":
                conn.sendall(b"PONG")
            elif line == "STATUS":
                conn.sendall(srv.status().encode())
            elif line == "PID":
                conn.sendall(str(srv.proc.pid).encode())
            elif line.startswith("LOGS"):
                parts = line.split(maxsplit=1)
                n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 300
                conn.sendall(srv.logs(n).encode("utf-8", errors="replace"))
            elif line == "SEND" or line.startswith("SEND "):     # "SEND" alone: just Enter
                conn.sendall(srv.send(line[5:]).encode())
            elif line.startswith("STOP"):
                parts = line.split(maxsplit=1)
                timeout = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 15
                srv.stop(timeout)
                conn.sendall(b"OK")
                clean_stop.set()
                shutdown_event.set()
            elif line.startswith("RENAME "):
                # best-effort live rename of the in-memory name; the pid/log
                # file rename itself is done by win_rename() in the caller's
                # process, not here.
                srv.name = line[7:]
                conn.sendall(b"OK")
            else:
                conn.sendall(b"ERR unknown command")
        except (OSError, ValueError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    shutdown_event = threading.Event()
    clean_stop = threading.Event()  # set only by an explicit STOP command, never by a crash
    listener.settimeout(1.0)  # periodic wakeup so the exit-watcher below is actually checked

    def exit_watcher():
        # The bot can die on its own (crash) with nobody ever polling again --
        # this is what makes the helper exit anyway instead of lingering as a
        # dead listener forever. On a crash we deliberately do NOT delete the
        # pid file ourselves (see the finally block below): the file still
        # points at this helper's now-dead PID once it exits, so the next
        # win_instance_status call's "helper process itself is gone" branch
        # reports CRASHED and cleans the file up itself at that point. The
        # grace sleep below keeps the helper alive and answering STATUS/LOGS
        # for a few seconds after the crash, so a poller checking right away
        # gets "crashed" directly from the still-running helper, not from the
        # (also correct, but less immediate) gone-pid-file fallback.
        while not shutdown_event.is_set():
            if srv.proc.poll() is not None:
                if not srv.expected_stop:
                    try:
                        with open(_crash_file(name), "w", encoding="utf-8") as f:
                            f.write(f"exit {srv.proc.returncode} at {int(time.time())}\n")
                    except OSError:
                        pass
                time.sleep(5)
                shutdown_event.set()
                break
            time.sleep(1)

    threading.Thread(target=exit_watcher, daemon=True).start()

    try:
        while not shutdown_event.is_set():
            try:
                conn, _addr = listener.accept()
            except socket.timeout:
                continue
            threading.Thread(target=handle_conn, args=(conn,), daemon=True).start()
    finally:
        srv.close_job()
        if clean_stop.is_set():
            info = _read_pid_file(name)
            if info and info.get("pid") == os.getpid():     # never a newer helper's file
                _remove_pid_file(name)


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "_helper":
        _name, _config_path = sys.argv[2], sys.argv[3]
        _mem_limit = None
        if "--mem-limit" in sys.argv:
            _mem_limit = int(sys.argv[sys.argv.index("--mem-limit") + 1])
        _run_helper(_name, _config_path, _mem_limit)
    else:
        print("platform_win.py is a support module for manager.py, not meant to be run directly "
              "(except as its own '_helper' subcommand, which manager.py launches itself).",
              file=sys.stderr)
        sys.exit(1)
