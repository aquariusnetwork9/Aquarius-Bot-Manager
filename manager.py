#!/usr/bin/env python3
"""
Aquarius Bot Manager
--------------------
Single-file controller for many AquariusProxy / ZenithProxy bot instances
running in tmux on a headless Ubuntu server. Provides a CLI and a stdlib-only
web UI.

No third-party dependencies. Requires: python3, tmux.

Usage:
  python3 manager.py serve [--host H] [--port P]
  python3 manager.py list
  python3 manager.py status
  python3 manager.py start   <name|all>
  python3 manager.py stop    <name|all>
  python3 manager.py restart <name|all>
  python3 manager.py logs    <name> [--lines N]
  python3 manager.py discover <basedir>   # bootstrap instances.json

Config file (instances.json) is looked up next to this script, or via
$ABM_CONFIG, or --config PATH.
"""

import argparse
import base64
import getpass
import hashlib
import hmac
import html
import json
import os
import platform
import posixpath
import queue
import random
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

__version__ = "4.0.12-test"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = (os.environ.get("ABM_CONFIG") or os.environ.get("ZP_CONFIG")
                  or os.path.join(SCRIPT_DIR, "instances.json"))
SESSION_PREFIX = os.environ.get("ABM_PREFIX") or os.environ.get("ZP_PREFIX") or "abm_"

# True on a native Windows host. Gates every OS-sensitive function below
# (process supervision, monitoring, resource limits, system actions) between
# this file's Linux/tmux implementation and platform_win.py's Windows one.
# Everything else in this file (the HTTP server, web UI, CLI, order/routing
# logic, limit config storage, and the SSH/remote-node path) is OS-agnostic
# and untouched by this split.
IS_WINDOWS = platform.system() == "Windows"
if IS_WINDOWS:
    import platform_win

import bot_api   # token-authenticated /api/bot/* surface for the Discord ticket bot
import route_rank   # measured route ping/reliability per proxy -> the best free proxy is handed out first

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def load_config(path):
    if not os.path.exists(path):
        if IS_WINDOWS:
            # Self-initializing on Windows: an installed service/exe has no
            # terminal for a user to run `discover` in first, and the whole
            # point of the installer is a config-free first launch. The
            # app's own normal first-save pass (see every *.example.json's
            # settings shape) fills in theme/notification/etc. defaults the
            # first time anything actually saves — this just needs to be
            # valid JSON load_config can parse, not a fully-populated file.
            os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"instances": [], "settings": {}}, f, indent=2)
        else:
            die(f"config not found: {path}\nRun:  python3 manager.py discover <basedir>  to create one.")
    if IS_WINDOWS:
        # .pid/.log state files live next to instances.json (see
        # platform_win.py's module docstring on why these need to be durable
        # across separate CLI invocations, unlike Linux's tmux-backed sessions).
        platform_win.set_state_dir(os.path.join(os.path.dirname(os.path.abspath(path)), ".abm-state"))
        platform_win.set_config_path(os.path.abspath(path))
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    insts = data.get("instances", [])
    by_name = {}
    for i in insts:
        name = i["name"]
        i.setdefault("launch_cmd", "./launch.sh")
        i.setdefault("config_file", "config.json")
        # stop_keys: list of tmux send-keys args. Default: Ctrl-C.
        i.setdefault("stop_keys", ["C-c"])
        i.setdefault("stop_timeout", 15)
        i.setdefault("autostart", False)
        by_name[name] = i
    # settings block (theme + system-action gating)
    s = data.setdefault("settings", {})
    theme = s.setdefault("theme", {})
    theme.setdefault("preset", "midnight")
    theme.setdefault("accent", "")          # "" = use the preset's accent
    theme.setdefault("font", "aquarius")    # font pairing (see FONT_PRESETS)
    s.setdefault("system_actions_enabled", False)
    s.setdefault("shares", [])               # shareable-link guest grants
    s.setdefault("shares_epoch", 0)          # revoke-all generation for shares
    s.setdefault("users", [])                # named multi-user accounts (RBAC)
    s.setdefault("invites", [])              # pending invite links (preset role+scope)
    ps = s.setdefault("public_share", {})    # public-exposure provider for guest links (multi-provider menu)
    ps.setdefault("enabled", False)
    ps.setdefault("provider", "cloudflare-quick")
    ps.setdefault("providers", {})           # per-provider config (secrets b64-obfuscated)
    return {"raw": data, "instances": insts, "by_name": by_name, "path": path}


def _atomic_write_text(path, text):
    """Write a whole file or nothing: a crash, freeze or power cut mid-write leaves the old file intact instead of a
    half-written one. On Windows the final rename can briefly fail while another thread has the file open; retry."""
    tmp = f"{path}.tmp-{os.getpid()}-{threading.get_ident()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 19:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.1)


def save_config(cfg):
    _atomic_write_text(cfg["path"], json.dumps(cfg["raw"], indent=2))


# ---------------------------------------------------------------------------
# tmux helpers
# ---------------------------------------------------------------------------

def session_name(inst):
    # Adopted instances pin to an existing tmux session via "session".
    if inst.get("session"):
        return inst["session"]
    # tmux session names may contain hyphens; '.' and ':' are target separators.
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", inst["name"])
    return SESSION_PREFIX + safe


def tmux(*args, check=False):
    try:
        p = subprocess.run(["tmux", *args], capture_output=True, text=True)
    except FileNotFoundError:
        # tmux not installed / not on PATH: degrade gracefully (no sessions) instead of
        # 500-ing every endpoint. check=True callers (start) still get a clear error.
        if check:
            raise RuntimeError("tmux not found on PATH (install it: sudo apt install tmux)")
        return subprocess.CompletedProcess(args, 1, "", "tmux not found")
    if check and p.returncode != 0:
        raise RuntimeError(f"tmux {' '.join(args)} failed: {p.stderr.strip()}")
    return p


def session_exists(s):
    return tmux("has-session", "-t", s).returncode == 0


def pane_dead(s):
    p = tmux("list-panes", "-t", s, "-F", "#{pane_dead}")
    return p.returncode == 0 and "1" in p.stdout.split()


def instance_status_linux(inst):
    s = session_name(inst)
    if not session_exists(s):
        return "stopped"
    return "crashed" if pane_dead(s) else "running"


def instance_status(inst):
    return platform_win.win_instance_status(inst) if IS_WINDOWS else instance_status_linux(inst)


# instance name -> epoch of the last manager-initiated (re)start. Powers the brief
# "restarting" connection state so it never sticks (cleared once the bot connects).
_RESTART_FLAG = {}


def start_linux(inst):
    s = session_name(inst)
    if session_exists(s):
        if pane_dead(s):
            tmux("kill-session", "-t", s)
        else:
            return "already running"
    d = inst["dir"]
    if not os.path.isdir(d):
        return f"error: dir not found: {d}"
    outer, note = _launch_command(inst)
    tmux("new-session", "-d", "-s", s, "-c", d, "bash", "-lc", outer, check=True)
    # keep crash output visible after the process exits
    tmux("set-option", "-t", s, "remain-on-exit", "on")
    _RESTART_FLAG[inst.get("name")] = time.time()
    return "started" + note


def start(inst):
    try:
        prestart_ports(inst)                   # every port it listens on is its own and bindable
    except Exception as e:
        print(f"[ports] {inst.get('name')}: {e}")
    try:
        prio_policy_prestart(inst)             # 2b2t: prio -> direct, otherwise through a proxy
    except Exception as e:
        print(f"[prio] {inst.get('name')}: {e}")
    try:
        route_rank.prestart(sys.modules[__name__], inst)   # 2b2t on a proxy: not a failing/slow one if a better is free
    except Exception as e:
        print(f"[route-rank] {inst.get('name')}: {e}")
    try:
        bot_api.prestart_public(inst)          # public hostname as proxyIP + mc-router route
    except Exception as e:
        print(f"[public-address] {inst.get('name')}: {e}")
    result = platform_win.win_start(inst) if IS_WINDOWS else start_linux(inst)
    _RESTART_FLAG[inst.get("name")] = time.time()
    return result


def stop_linux(inst):
    s = session_name(inst)
    if not session_exists(s):
        return "not running"
    if not pane_dead(s):
        for k in inst.get("stop_keys", ["C-c"]):
            tmux("send-keys", "-t", s, k)
        deadline = time.time() + int(inst.get("stop_timeout", 15))
        while time.time() < deadline:
            if not session_exists(s) or pane_dead(s):
                break
            time.sleep(0.4)
    if session_exists(s):
        tmux("kill-session", "-t", s)
    return "stopped"


def stop(inst):
    return platform_win.win_stop(inst) if IS_WINDOWS else stop_linux(inst)


def restart(inst):
    was_connected = bot_link(inst) is True
    stop(inst)
    time.sleep(0.5)
    result = start(inst)
    if was_connected:
        reconnect_after_boot(inst)
    return result


def _autoconnect_off(inst):
    """True when the bot's own config says it won't join the server by itself after a boot."""
    try:
        text, _ = read_instance_config(inst)
        return json.loads(text).get("client", {}).get("autoConnect") is False
    except (TypeError, ValueError, AttributeError):
        return False


def reconnect_after_boot(inst, timeout=120):
    """A restart must not quietly leave a bot offline: one with autoConnect off stays out of the server until
    told otherwise. Once the fresh boot is ready, send the same `connect` as the dashboard's Reconnect button."""
    if not _autoconnect_off(inst):
        return

    def run():
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(2)
            try:
                if instance_status(inst) == "running" and "proxy started" in logs(inst, lines=100).lower():
                    send_command(inst, "connect")
                    return
            except ValueError:
                pass
    threading.Thread(target=run, daemon=True).start()


def logs_linux(inst, lines=300):
    s = session_name(inst)
    if not session_exists(s):
        return "(not running)"
    # -e keeps the pane's SGR color/style escapes so the console can render them instead of
    # discarding all formatting at capture time.
    p = tmux("capture-pane", "-t", s, "-p", "-e", "-J", "-S", f"-{int(lines)}")
    return p.stdout if p.returncode == 0 else f"(error reading logs: {p.stderr})"


def logs(inst, lines=300):
    return platform_win.win_logs(inst, lines) if IS_WINDOWS else logs_linux(inst, lines)


# ---------------------------------------------------------------------------
# per-instance resource stats  (Linux /proc; degrades to None elsewhere)
# ---------------------------------------------------------------------------

try:
    _CLK_TCK = os.sysconf("SC_CLK_TCK")
except (ValueError, OSError, AttributeError):
    _CLK_TCK = 100
try:
    _PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
except (ValueError, OSError, AttributeError):
    _PAGE_SIZE = 4096

_CPU_SAMPLES = {}   # session -> (total_jiffies, ts) for CPU% deltas between polls


def _pane_pid(session):
    p = tmux("display-message", "-p", "-t", session, "#{pane_pid}")
    if p.returncode != 0:
        return None
    try:
        return int(p.stdout.strip())
    except ValueError:
        return None


def _read_proc_stat(pid):
    """(/proc/<pid>/stat) -> (ppid, utime+stime jiffies, rss_pages) or None."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            data = f.read()
    except OSError:
        return None
    rp = data.rfind(")")           # comm (field 2) is parenthesized and may contain spaces
    if rp < 0:
        return None
    after = data[rp + 2:].split()  # after[0] == field 3 (state)
    try:
        return int(after[1]), int(after[11]) + int(after[12]), int(after[21])
    except (IndexError, ValueError):
        return None


def _proc_tree_stats(root_pid):
    """Sum CPU jiffies / RSS bytes / process count for root_pid and its descendants."""
    entries = {}
    for d in os.listdir("/proc"):          # raises OSError on non-Linux -> caller handles
        if d.isdigit():
            r = _read_proc_stat(int(d))
            if r:
                entries[int(d)] = r
    children = {}
    for pid, (ppid, _, _) in entries.items():
        children.setdefault(ppid, []).append(pid)
    total_j = total_rss = 0
    seen, stack = set(), [root_pid]
    while stack:
        pid = stack.pop()
        if pid in seen or pid not in entries:
            continue
        seen.add(pid)
        _, j, rss = entries[pid]
        total_j += j
        total_rss += rss
        stack.extend(children.get(pid, []))
    return total_j, total_rss * _PAGE_SIZE, len(seen)


def instance_stats_linux(inst):
    """Live CPU%/RSS for a running instance, or None. CPU% is normalized to one
    core (100 = a full core; can exceed 100 up to cores*100), sampled between polls."""
    s = session_name(inst)
    if not session_exists(s) or pane_dead(s):
        _CPU_SAMPLES.pop(s, None)
        return None
    pid = _pane_pid(s)
    if not pid:
        return None
    try:
        total_j, rss_bytes, nproc = _proc_tree_stats(pid)
    except OSError:
        return None                         # no /proc (e.g. Windows dev box)
    now = time.time()
    prev = _CPU_SAMPLES.get(s)
    _CPU_SAMPLES[s] = (total_j, now)
    cpu_pct = None
    if prev:
        dj, dt = total_j - prev[0], now - prev[1]
        if dt > 0 and dj >= 0:
            cpu_pct = round(100.0 * dj / (dt * _CLK_TCK), 1)
    return {"pid": pid, "cpu_pct": cpu_pct, "rss": rss_bytes, "procs": nproc}


def instance_stats_win(inst):
    """Live CPU%/RSS for a running (or adopted) instance on Windows, via psutil.
    Mirrors instance_stats_linux's contract and graceful-None-on-failure shape."""
    pid = platform_win.win_pid_for(inst)
    if not pid:
        _CPU_SAMPLES.pop(inst.get("name"), None)
        return None
    key = inst.get("name")
    try:
        import psutil
        p = psutil.Process(pid)
        procs = [p] + p.children(recursive=True)
        rss_bytes = sum(c.memory_info().rss for c in procs if c.is_running())
        cpu_pct = round(sum(c.cpu_percent(interval=None) for c in procs if c.is_running()), 1)
        nproc = len(procs)
    except (psutil.Error, OSError):
        return None
    now = time.time()
    _CPU_SAMPLES[key] = now
    return {"pid": pid, "cpu_pct": cpu_pct, "rss": rss_bytes, "procs": nproc}


def instance_stats(inst):
    return instance_stats_win(inst) if IS_WINDOWS else instance_stats_linux(inst)


# tiny mtime cache so we don't re-parse launch_config.json on every poll
_PROXY_CACHE = {}
_VIEWER_PORT_CACHE = {}


def viewer_port_for(inst):
    """Which loopback port a bot's diagnostic viewer feed listens on, or **None** if the bot
    has no viewer feed enabled. Resolution order: an explicit `viewer_port` in instances.json
    (our own config) wins; otherwise auto-discover it from the bot's own config.json
    (`server.viewer.port`, only when `server.viewer.enabled`) or the zenith-abm-bridge config,
    so several viewer-enabled bots on one box each get their own port. A bot whose viewer is
    OFF returns None — callers then show "offline" for it instead of silently falling back to
    whichever bot happens to own the 2998 default. Only the integer port is read — never tokens —
    and the parse is mtime-cached so the hot polling path doesn't re-read the file."""
    explicit = inst.get("viewer_port")
    if explicit:
        try:
            p = int(explicit)
            if 1024 <= p <= 65535:
                return p
        except (ValueError, TypeError):
            pass
    directory = inst.get("dir") or ""
    path = os.path.join(directory, inst.get("config_file") or "config.json")
    # ZenithProxy bots serve the viewer feed via the zenith-abm-bridge plugin, which keeps its
    # port in plugins/config/abm-bridge.json — check that too so bridge bots auto-detect (an
    # AquariusProxy bot has the native server.viewer.port instead). Both default to 2998.
    bridge = os.path.join(directory, "plugins", "config", "abm-bridge.json")
    try:
        cfg_m = os.path.getmtime(path)
    except OSError:
        cfg_m = None
    try:
        br_m = os.path.getmtime(bridge)
    except OSError:
        br_m = None
    if cfg_m is None and br_m is None:
        return None
    cached = _VIEWER_PORT_CACHE.get(path)
    if cached and cached[0] == (cfg_m, br_m):
        return cached[1]
    port = None
    if cfg_m is not None:                       # AquariusProxy native: server.viewer.{enabled,port}
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            sv = (data.get("server") or {}).get("viewer")
            # only resolve a port when the viewer is actually ON — otherwise return None so the relay
            # shows "offline" for this bot instead of silently falling back to whoever owns 2998.
            if isinstance(sv, dict) and sv.get("enabled"):
                p = int(sv.get("port", 2998))
                if 1024 <= p <= 65535:
                    port = p
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    if port is None and br_m is not None:       # ZenithProxy bridge plugin: abm-bridge.json -> {enabled,port}
        try:
            with open(bridge, encoding="utf-8") as f:
                bdata = json.load(f)
            if bdata.get("enabled", True):
                p = int(bdata.get("port", 2998))
                if 1024 <= p <= 65535:
                    port = p
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    _VIEWER_PORT_CACHE[path] = ((cfg_m, br_m), port)
    return port


def _assigned_viewer_ports(cfg, exclude=None):
    """Every viewer port already spoken for across instances (each bot's config.json server.viewer.port
    plus any instances.json viewer_port override), so we never hand two bots the same one."""
    used = set()
    for inst in cfg.get("instances", []):
        if exclude and inst.get("name") == exclude:
            continue
        vp = inst.get("viewer_port")
        if vp:
            try:
                used.add(int(vp))
            except (ValueError, TypeError):
                pass
        path = os.path.join(inst.get("dir") or "", inst.get("config_file") or "config.json")
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            sv = (data.get("server") or {}).get("viewer")
            if isinstance(sv, dict) and sv.get("port"):
                used.add(int(sv["port"]))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return used


def _next_free_viewer_port(cfg, exclude=None, base=2998):
    """Lowest free viewer port: no bot configured for it (any kind of port, bridge plugins included), nothing
    listening on it, and bindable right now. See the port registry."""
    return pick_port(cfg, "viewer", exclude=exclude)


def set_viewer(inst, cfg, on=True, control=True):
    """Enable/disable a bot's diagnostic viewer in its config.json. On enable, keeps the bot's current port
    if it's already unique, else assigns the next free one (co-located bots can't share a port). Backs up the
    config once. Returns the chosen port (or None when disabling). The bot must be (re)started to apply it —
    callers stop the bot first so it can't overwrite the file on shutdown."""
    path = os.path.join(inst.get("dir") or "", inst.get("config_file") or "config.json")
    if not os.path.isfile(path):
        raise ValueError(f"no config.json for {inst.get('name')}")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    sv = data.setdefault("server", {}).setdefault("viewer", {})
    port = None
    if on:
        cur = sv.get("port")
        used = set(port_claims(cfg, exclude=inst.get("name")))
        port = cur if (isinstance(cur, int) and 1024 <= cur <= 65535 and cur not in used
                       and not _port_off_limits(cur) and cur not in _listeners()) \
            else _next_free_viewer_port(cfg, exclude=inst.get("name"))
        sv["enabled"] = True
        sv["control"] = bool(control)
        sv["port"] = port
        sv["bindHost"] = "127.0.0.1"
    else:
        sv["enabled"] = False
    bak = path + ".bak-viewer"
    if not os.path.exists(bak):
        shutil.copy2(path, bak)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)
    return port


_MC_USER_CACHE = {}


def mc_username(inst):
    """The Minecraft account name the bot plays as: authentication.username in its config (ZenithProxy and
    AquariusProxy write the real profile name there after every sign-in). None when it has never signed in
    (they keep the placeholder 'Unknown') or the config can't be read. Cached by the config file's mtime."""
    path = os.path.join(inst.get("dir") or "", inst.get("config_file") or "config.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _MC_USER_CACHE.pop(path, None)
        return None
    cached = _MC_USER_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    name = None
    try:
        with open(path, encoding="utf-8") as f:
            auth = json.load(f).get("authentication")
        u = str((auth or {}).get("username") or "").strip() if isinstance(auth, dict) else ""
        name = u if u and u.lower() != "unknown" else None
    except (OSError, ValueError, AttributeError):
        name = None
    _MC_USER_CACHE[path] = (mtime, name)
    return name


def proxy_info(directory):
    """Which proxy fork + version a bot runs, read from its launcher's launch_config.json.
    Returns {"fork", "version", "version_full"} or None when it can't be determined
    (e.g. a hand-rolled launch with no launch_config.json). Cached by file mtime."""
    path = os.path.join(directory or "", "launch_config.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _PROXY_CACHE.pop(path, None)
        return None
    cached = _PROXY_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        with open(path, encoding="utf-8") as f:
            lc = json.load(f)
    except (OSError, ValueError):
        return None
    repo = (lc.get("repo_name") or "").strip()
    owner = (lc.get("repo_owner") or "").strip()
    if repo:
        fork = repo
    elif owner:
        fork = {"aquariusnetwork9": "AquariusProxy", "rfresh2": "ZenithProxy"}.get(owner, owner)
    else:
        fork = "ZenithProxy"          # rfresh's stock launcher layout
    # e.g. "3.5.2+java.1.21.4" -> version "3.5.2", platform "Java" (drop the MC version)
    ver = (lc.get("local_version") or lc.get("version") or "").strip()
    core, _, meta = ver.partition("+")
    platform = ""
    if meta:
        first = meta.split(".", 1)[0].lower()
        if first in ("java", "linux"):
            platform = first.capitalize()
    info = {"fork": fork, "version": core, "platform": platform, "version_full": ver}
    _PROXY_CACHE[path] = (mtime, info)
    return info


_QUEUE_RE = re.compile(r"(?:queue\s*position|position\s+in\s+queue|in\s+queue)\D*?(\d+)", re.I)
# leading "[YYYY/MM/DD HH:MM:SS]" stamp ZenithProxy/AquariusProxy prefix every log line with
_TS_RE = re.compile(r"^\[(\d{4})/(\d{2})/(\d{2}) (\d{2}):(\d{2}):(\d{2})\]")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
# 2b2t parks queued players at 0.5, 64, 0.5; any other teleport means the queue is over
_QUEUE_ROOM_RE = re.compile(r"to: 0\.50*,\s*64\.0+,\s*0\.50*d?\s*$")


def _log_line_age(line):
    """Seconds since a log line's leading timestamp (box-local clock, same as ours),
    or None if it has no parseable stamp."""
    m = _TS_RE.match(line.lstrip())
    if not m:
        return None
    try:
        ts = time.mktime((int(m.group(1)), int(m.group(2)), int(m.group(3)),
                          int(m.group(4)), int(m.group(5)), int(m.group(6)), 0, 0, -1))
        return time.time() - ts
    except (ValueError, OverflowError):
        return None


def _log_connection(inst):
    """Scan a bot's console tail for the most recent connection event and classify it:
    online | in-queue (+position) | offline | updating. Calibrated to ZenithProxy /
    AquariusProxy log tags: MC connection lives in [Client]; the Minecraft world chat
    in [Chat]; queue in 2b2t's "Position in queue: N" + the [QueueWarning] module.
    [Discord] lines are IGNORED — their "Session disconnected/resumed" is the Discord
    bot link, NOT the server connection (matching it made every bot read offline).
    A boot banner settles nothing by itself: with autoConnect on, "ZenithProxy started!"
    is printed AFTER "Connected to", so the scan keeps looking past it. Only when nothing
    connection-y is found does it mean coming up (fresh) or booted and never connected (old)."""
    try:
        tail = logs(inst, lines=200)
    except Exception:
        return {"state": "online", "queue": None}
    tail = _ANSI_RE.sub("", tail)
    boot_age = False                                       # False = no boot banner seen yet
    in_queue_room = False
    lines = [l for l in tail.splitlines() if l.strip()][-200:]
    for line in reversed(lines):
        ll = line.lower()
        if "[discord]" in ll or "[debug]" in ll:
            continue                                       # Discord link ≠ MC connection
        if ("downloading version" in ll or "removing existing file" in ll
                or "fetching latest" in ll):
            return {"state": "updating", "queue": None}
        if "[chat]" in ll and "<" in ll:                   # a player talking = in-game, whatever they typed
            return {"state": "online", "queue": None}
        if "reconnecting in" in ll:
            age = _log_line_age(line)
            state = "reconnecting" if age is not None and age < 60 else "offline"
            return {"state": state, "queue": None, "detail": _proxy_fault_detail(lines)}
        m = _QUEUE_RE.search(line)
        if m:
            pos = int(m.group(1))
            return {"state": "in-queue", "queue": pos} if pos > 0 else {"state": "online", "queue": None}
        if "already queued" in ll or "queued for server" in ll:
            return {"state": "in-queue", "queue": None}
        if ll.strip() in ("online", "queue duration"):     # the "queue complete" notice
            return {"state": "online", "queue": None}
        if "[client]" in ll and "server teleport" in ll:
            if _QUEUE_ROOM_RE.search(ll):                  # queued, position line not printed yet
                in_queue_room = True
                continue
            return {"state": "online", "queue": None}      # past the queue room, in the real world
        if "[client]" in ll and ("disconnect" in ll or "timed out" in ll
                                 or "connection closed" in ll or "lost connection" in ll):
            return {"state": "offline", "queue": None, "detail": _proxy_fault_detail(lines)}
        if "[client]" in ll and "connected to" in ll:
            return {"state": "in-queue" if in_queue_room else "online", "queue": None}
        if "[chat]" in ll:                                 # seeing world chat = in-game
            return {"state": "online", "queue": None}
        if ("proxy started" in ll or "command to log in" in ll or "booting" in ll
                or "loading modules" in ll or "starting aquariusproxy" in ll
                or "starting zenithproxy" in ll) and boot_age is False:
            boot_age = _log_line_age(line)
    if boot_age is False:
        return {"state": "online", "queue": None}
    if boot_age is not None and boot_age < 30:
        return {"state": "restarting", "queue": None}
    return {"state": "offline", "queue": None}


def _proxy_fault_detail(lines):
    """Short reason for the dashboard when a bot's recent console shows its proxy refusing it."""
    recent = "\n".join(lines[-40:]).lower()
    if "proxyconnectexception" not in recent and "socks_proxy" not in recent:
        return None
    return "proxy login rejected" if "authstatus" in recent else "proxy error"


_LINK_CACHE = {"t": 0.0, "conns": {}, "listen": {}}
LINK_CACHE_SEC = 2


def _tcp_table():
    """System-wide TCP table, one pass shared by every bot in a dashboard poll: ({pid: [conn]}, {pid: {port}})."""
    import psutil
    now = time.time()
    if now - _LINK_CACHE["t"] >= LINK_CACHE_SEC:
        conns, listen = {}, {}
        for c in psutil.net_connections("tcp"):
            if c.status == psutil.CONN_LISTEN:
                listen.setdefault(c.pid, set()).add(c.laddr.port)
            elif c.status == psutil.CONN_ESTABLISHED and c.raddr:
                conns.setdefault(c.pid, []).append(c)
        _LINK_CACHE.update(t=now, conns=conns, listen=listen)
    return _LINK_CACHE["conns"], _LINK_CACHE["listen"]


_PORT_CLASH_WARNED = set()


def viewer_port_foreign(inst, port):
    """True when `port` is held by a process that is NOT this bot (two bots configured with the same viewer port:
    the first one up owns it, and relaying would show, and toggle, the other bot). False when it's this bot's or
    nobody's; also False when we can't tell (never hide a working panel on a guess)."""
    try:
        import psutil
        if IS_WINDOWS:
            pid = platform_win.win_pid_for(inst)
        else:
            s = session_name(inst)
            pid = _pane_pid(s) if session_exists(s) else None
        _, listen = _tcp_table()
        holders = {p for p, ports in listen.items() if int(port) in ports}
        if not holders:
            return False
        if not pid:
            return True                              # this bot isn't running, so whoever listens there is someone else
        root = psutil.Process(pid)
        mine = {root.pid} | {c.pid for c in root.children(recursive=True)}
        if holders & mine:
            return False
        key = (inst.get("name"), int(port))
        if key not in _PORT_CLASH_WARNED:
            _PORT_CLASH_WARNED.add(key)
            print(f"[viewer] {inst.get('name')}: viewer port {port} is held by another process (pid "
                  f"{', '.join(str(h) for h in sorted(h for h in holders if h))}) - give each bot its own viewer port")
        return True
    except Exception:
        return False


def bot_link(inst):
    """Is the bot holding a live connection to the game (through its proxy, if it has one)? The OS socket table
    is the ground truth, a log line is only ever a guess about it. True | False | None (can't tell here)."""
    try:
        import psutil
        if IS_WINDOWS:
            pid = platform_win.win_pid_for(inst)
        else:
            s = session_name(inst)
            pid = _pane_pid(s) if session_exists(s) else None
        if not pid:
            return None
        root = psutil.Process(pid)
        pids = [root.pid] + [p.pid for p in root.children(recursive=True)]
        conns, listen = _tcp_table()
        proxy = get_proxy(inst)
        via_proxy = proxy.get("found") and proxy.get("enabled") is not False and proxy.get("host")
        for p in pids:
            for c in conns.get(p, []):
                if via_proxy:
                    if str(c.raddr.port) == str(proxy.get("port")):
                        return True
                elif (not c.raddr.ip.startswith("127.") and c.raddr.port not in (80, 443)
                      and c.laddr.port not in listen.get(p, ())):
                    return True                        # direct to the server, not a client connecting IN to the bot
        return False
    except Exception:
        return None


def connection_state(inst, status=None):
    """In-game connection state of a bot: offline | reconnecting | in-queue (+position) | online |
    restarting | updating. Distinct from the OS-process status the badge shows. Whether it is
    connected at all comes from bot_link(); the log only tells queue from in-game, and stands in
    where the socket check isn't available. 'restarting' is a brief, manager-tracked transient
    (set when we (re)start a bot, cleared the moment it connects or the window lapses) so it never sticks."""
    if status is None:
        status = instance_status(inst)
    name = inst.get("name")
    if status != "running":
        _RESTART_FLAG.pop(name, None)
        return {"state": "offline", "queue": None}
    st = _log_connection(inst)
    link = bot_link(inst)
    if link is True:
        _RESTART_FLAG.pop(name, None)          # it's up — end any restart window
        return st if st["state"] in ("online", "in-queue") else {"state": "online", "queue": None}
    if link is None and st["state"] in ("online", "in-queue"):
        _RESTART_FLAG.pop(name, None)
        return st
    ts = _RESTART_FLAG.get(name)
    if ts is not None and time.time() - ts < 30:
        return {"state": "restarting", "queue": None}
    _RESTART_FLAG.pop(name, None)
    if st["state"] in ("online", "in-queue"):
        return {"state": "offline", "queue": None}   # the log's last word is stale: there is no socket
    return st                                  # offline, reconnecting or updating


def bot_connected_now(inst):
    """True when a RUNNING bot is connected to its server right now: in a queue or in game. A restart would cost it
    that place, so proxy changes wait for it to disconnect. Can't tell (an error): False, so a fix is never blocked."""
    try:
        if instance_status(inst) != "running":
            return False
        return connection_state(inst, "running").get("state") in ("online", "in-queue")
    except Exception:
        return False


def send_command_linux(inst, command):
    """Type a command into the instance's live console (tmux pane stdin) and press Enter.
    An empty command is a bare Enter keypress — same as a regular terminal, this is how you
    accept a bracketed default in an interactive prompt (e.g. a launcher's first-run wizard).
    Returns a status string. Raises ValueError if not running."""
    s = session_name(inst)
    if not session_exists(s):
        raise ValueError("instance is not running")
    if pane_dead(s):
        raise ValueError("instance has crashed; restart it before sending commands")
    command = (command or "").rstrip("\n")
    # -l sends the text literally (so 'C-c', spaces, etc. aren't read as key names);
    # '--' stops option parsing so commands starting with '-' work; then Enter submits.
    if command:
        tmux("send-keys", "-t", s, "-l", "--", command)
    tmux("send-keys", "-t", s, "Enter")
    return "sent"


def send_command(inst, command):
    """Type a command into the instance's live console and press Enter. See
    send_command_linux/platform_win.win_send_command for the per-OS contract
    (Windows: raises ValueError for adopted instances, which have no stdin pipe)."""
    if IS_WINDOWS:
        return platform_win.win_send_command(inst, command)
    return send_command_linux(inst, command)


def read_instance_config(inst):
    path = os.path.join(inst["dir"], inst["config_file"])
    if not os.path.exists(path):
        return None, path
    with open(path, encoding="utf-8") as f:
        return f.read(), path


def write_instance_config(inst, text):
    path = os.path.join(inst["dir"], inst["config_file"])
    # validate JSON only if the target is a .json file
    if path.endswith(".json"):
        json.loads(text)
    _atomic_write_text(path, text)
    return path


# ---------------------------------------------------------------------------
# proxy quick-edit  (find host/port fields for IP-proxy instances)
# ---------------------------------------------------------------------------

_HOST_KEYS = ("host", "address", "ip", "server", "hostname")
_PORT_KEYS = ("port",)
_USER_KEYS = ("user", "username", "login")
_PASS_KEYS = ("password", "pass", "pwd", "secret")


def _find_proxy_paths(obj, base=None):
    """Locate proxy host/port (and optional enabled/type) paths in a config object.
    Returns dict of {host:[path], port:[path], enabled?:[path], type?:[path]} or None."""
    base = base or []
    if not isinstance(obj, dict):
        return None
    # 1) a nested object under a key containing 'proxy'
    for k, v in obj.items():
        if "proxy" in k.lower() and isinstance(v, dict):
            host = next((kk for kk in v if kk.lower() in _HOST_KEYS), None)
            port = next((kk for kk in v if kk.lower() in _PORT_KEYS), None)
            if host and port:
                out = {"host": base + [k, host], "port": base + [k, port],
                       "container": base + [k]}
                en = next((kk for kk in v if kk.lower() in ("enabled", "enable", "use")), None)
                ty = next((kk for kk in v if kk.lower() in ("type", "kind", "protocol")), None)
                us = next((kk for kk in v if kk.lower() in _USER_KEYS), None)
                pw = next((kk for kk in v if kk.lower() in _PASS_KEYS), None)
                if en: out["enabled"] = base + [k, en]
                if ty: out["type"] = base + [k, ty]
                if us: out["user"] = base + [k, us]
                if pw: out["password"] = base + [k, pw]
                return out
    # 2) flat keys like proxyHost / proxyPort
    fh = next((k for k in obj if "proxy" in k.lower() and any(h in k.lower() for h in _HOST_KEYS)), None)
    fp = next((k for k in obj if "proxy" in k.lower() and "port" in k.lower()), None)
    if fh and fp:
        return {"host": base + [fh], "port": base + [fp]}
    # 3) recurse into nested objects
    for k, v in obj.items():
        if isinstance(v, dict):
            r = _find_proxy_paths(v, base + [k])
            if r:
                return r
    return None


def _dig(obj, path):
    for k in path:
        obj = obj[k]
    return obj


def _set(obj, path, val):
    for k in path[:-1]:
        obj = obj[k]
    obj[path[-1]] = val


def get_proxy(inst):
    """Return {found, host, port, enabled?, path?} for an instance, or {found:False}."""
    text, _ = read_instance_config(inst)
    if not text:
        return {"found": False, "reason": "no config file"}
    try:
        cfg = json.loads(text)
    except json.JSONDecodeError:
        return {"found": False, "reason": "config not valid JSON"}
    paths = _find_proxy_paths(cfg)
    if not paths:
        return {"found": False, "reason": "no proxy field"}
    out = {"found": True,
           "host": _dig(cfg, paths["host"]),
           "port": _dig(cfg, paths["port"]),
           "host_key": ".".join(map(str, paths["host"]))}
    if "enabled" in paths:
        out["enabled"] = bool(_dig(cfg, paths["enabled"]))
    if "user" in paths:
        out["user"] = _dig(cfg, paths["user"]) or ""
    # report whether credentials are set, but never echo the password back
    pw = _dig(cfg, paths["password"]) if "password" in paths else ""
    out["has_auth"] = bool(out.get("user")) or bool(pw)
    return out


def set_proxy(inst, host=None, port=None, enabled=None, user=None, password=None,
              ptype=None):
    """Update the proxy host/port/enabled/user/password/type in an instance's config.
    user/password/type keys are created under the proxy object if the config lacks
    them (e.g. an IP-auth config that never had credentials). Returns updated values."""
    text, _ = read_instance_config(inst)
    if not text:
        raise ValueError("no config file to edit")
    cfg = json.loads(text)
    paths = _find_proxy_paths(cfg)
    if not paths:
        raise ValueError("no proxy field found in this config")
    container = paths.get("container")

    def _put(key, conventional, val):
        # write to the discovered path, or create the conventional key under the proxy object
        if key in paths:
            _set(cfg, paths[key], val)
        elif container is not None:
            _dig(cfg, container)[conventional] = val

    if host is not None:
        _set(cfg, paths["host"], str(host))
    if port is not None:
        _set(cfg, paths["port"], int(port))
    if enabled is not None:
        _put("enabled", "enabled", bool(enabled))
    if user is not None:
        _put("user", "user", str(user))
    if password is not None:
        _put("password", "password", str(password))
    if ptype is not None:
        _put("type", "type", str(ptype))
    write_instance_config(inst, json.dumps(cfg, indent=2))
    return get_proxy(inst)


def list_proxies(cfg):
    """Per-instance proxy summary for the quick-edit view."""
    rows = []
    for i in cfg["instances"]:
        p = get_proxy(i)
        rows.append({"name": i["name"], **p})
    return rows


def _parse_proxy_entry(entry):
    """Parse one proxy into (host, port, user, password); user/password may be None.

    Accepts:
      - {'host':..,'port':..,'user':..,'password':..}
      - 'host:port'
      - 'user:pass@host:port'              (creds prefix)
      - 'host:port:user:pass'              (Webshare download format)
    """
    user = password = None
    if isinstance(entry, dict):
        host, port = entry.get("host"), entry.get("port")
        user = entry.get("user") if entry.get("user") not in ("", None) else None
        password = entry.get("password") if entry.get("password") not in ("", None) else None
    else:
        s = str(entry).strip()
        if not s:
            raise ValueError("empty proxy entry")
        if "@" in s:                                  # user:pass@host:port
            creds, s = s.rsplit("@", 1)
            if ":" in creds:
                user, password = creds.split(":", 1)
            else:
                user = creds
        parts = s.split(":")
        if len(parts) == 2:                           # host:port
            host, port = parts
        elif len(parts) == 4 and user is None:        # host:port:user:pass
            host, port, user, password = parts
        else:
            raise ValueError(f"proxy '{entry}' must be host:port (optionally with creds)")
    host = (str(host).strip() if host is not None else "")
    if not host:
        raise ValueError("proxy host is empty")
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise ValueError(f"proxy port is not a number: {port!r}")
    user = str(user).strip() if user not in (None, "") else None
    password = str(password) if password not in (None, "") else None
    return host, port, user, password


def set_proxies_bulk(cfg, target_names, proxies, mode="roundrobin", do_restart=False,
                     enable=None, ptype=None, clear_auth=False):
    """Assign proxies across many instances at once.
    target_names: list of instance names, ['all'], or ['errored'] (only bots whose
        console currently shows proxy errors — see detect_proxy_issues).
    proxies: list of {host,port,user?,password?} dicts or 'host:port[:user:pass]' strings.
    mode: 'roundrobin' (cycle the list across targets), 'same' (first to all), or
        'random' (a random proxy per target — unique when the pool is large enough),
        'random_unique' (a distinct IP no other bot holds), or 'best' (like random_unique, but the best
        measured route to the server first — see route_rank; unmeasured proxies come after the good ones).
    enable: if not None, set proxy.enabled on each target.
    ptype: if set, write proxy.type (e.g. 'HTTP'/'SOCKS5').
    clear_auth: wipe user/password on each target (IP-authorization mode).
    Returns a list of per-target result dicts."""
    if mode not in ("roundrobin", "same", "random", "random_unique", "best"):
        raise ValueError("mode must be 'roundrobin', 'same', 'random', 'random_unique' or 'best'")
    parsed = [_parse_proxy_entry(p) for p in (proxies or [])]
    if not parsed:
        raise ValueError("no proxies provided")
    if list(target_names) == ["all"]:
        insts = list(cfg["instances"])
    elif list(target_names) == ["errored"]:
        names = errored_proxy_names(cfg)
        if not names:
            raise ValueError("no instances currently show proxy errors")
        insts = [cfg["by_name"][n] for n in names]
    else:
        insts = []
        for n in target_names:
            inst = cfg["by_name"].get(n)
            if not inst:
                raise ValueError(f"no such instance: {n}")
            insts.append(inst)
    if not insts:
        raise ValueError("no target instances")
    # pick a proxy per target up-front according to the assignment mode
    if mode == "same":
        chosen = [parsed[0]] * len(insts)
    elif mode == "random":
        # unique sampling when the pool is large enough, else random with replacement
        chosen = (random.sample(parsed, len(insts)) if len(parsed) >= len(insts)
                  else [random.choice(parsed) for _ in range(len(insts))])
    elif mode in ("random_unique", "best"):
        # Globally-unique: each target gets a DISTINCT IP that no OTHER bot (outside this batch)
        # currently holds, and prefer an IP different from the target's own current one. If the free
        # pool runs out, the remaining targets get None → reported as a clear failure (never a dup).
        # 'best' hands the free IPs out best measured route first and doesn't avoid the bot's own IP.
        target_set = {ins["name"] for ins in insts}
        taken, current = set(), {}
        for other in cfg["instances"]:
            pr = get_proxy(other)
            h = str(pr["host"]) if pr.get("found") and pr.get("host") else None
            if not h:
                continue
            if other["name"] in target_set:
                current[other["name"]] = h          # freed, but used to prefer a NEW ip
            else:
                taken.add(h)                          # held by a bot we're not touching → off-limits
        seen, avail = set(), []                       # dedup the pool by IP, drop taken IPs
        for e in parsed:
            h = e[0]
            if h in taken or h in seen:
                continue
            seen.add(h); avail.append(e)
        if mode == "best":
            avail = [d["_e"] for d in route_rank.order(sys.modules[__name__], cfg,
                                                       [{"host": e[0], "port": e[1], "_e": e} for e in avail])]
        else:
            random.shuffle(avail)
        chosen, used = [], set()
        for ins in insts:
            cur = None if mode == "best" else current.get(ins["name"])
            pick = next((e for e in avail if e[0] not in used and e[0] != cur), None)  # prefer a new IP
            if pick is None:
                pick = next((e for e in avail if e[0] not in used), None)              # else any free IP
            if pick is not None:
                used.add(pick[0])
            chosen.append(pick)                       # may be None when the free pool is exhausted
    else:  # roundrobin
        chosen = [parsed[i % len(parsed)] for i in range(len(insts))]
    results = []
    for idx, inst in enumerate(insts):
        if chosen[idx] is None:                       # random_unique ran out of free, unique IPs
            results.append({"name": inst["name"], "ok": False,
                            "error": "no free proxy left in the pool (every unique IP is already in use)"})
            continue
        host, port, user, password = chosen[idx]
        if clear_auth:
            user = password = ""        # wipe stale creds for IP-auth proxies
        row = {"name": inst["name"], "host": host, "port": port,
               "auth": bool(user) and not clear_auth}
        try:
            set_proxy(inst, host=host, port=port, user=user, password=password,
                      enabled=enable, ptype=ptype)
            row["ok"] = True
            if do_restart:
                row["restart"] = restart(inst)
        except ValueError as e:
            row["ok"] = False
            row["error"] = str(e)
        results.append(row)
    return results


# ---------------------------------------------------------------------------
# Webshare proxy import  (fetch a subscription's proxy list and assign it)
# ---------------------------------------------------------------------------

WEBSHARE_API = "https://proxy.webshare.io/api/v2/proxy/list/"
WEBSHARE_PLAN_API = "https://proxy.webshare.io/api/v2/subscription/plan/"


def _enc_token(t):
    # Obfuscation at rest, NOT encryption — keeps the token from being
    # eyeball-plaintext in instances.json. The 'b64:' marker lets us tell
    # encoded from any legacy plaintext value.
    t = (t or "").strip()
    return "b64:" + base64.b64encode(t.encode()).decode() if t else ""


def _dec_token(s):
    s = s or ""
    if s.startswith("b64:"):
        try:
            return base64.b64decode(s[4:]).decode()
        except Exception:
            return ""
    return s   # tolerate a legacy plaintext token


def _webshare_token(cfg, token=None):
    """Resolve the API token: explicit arg > env > saved (decoded) setting."""
    saved = cfg["raw"].get("settings", {}).get("webshare", {}).get("token") or ""
    return (token or os.environ.get("WEBSHARE_TOKEN") or _dec_token(saved) or "").strip()


def save_webshare_token(cfg, token):
    cfg["raw"].setdefault("settings", {}).setdefault("webshare", {})["token"] = _enc_token(token)
    save_config(cfg)


def get_proxy_pool(cfg):
    """The remembered proxy pool (one host:port per line) used by the Proxies page's bulk/random tools."""
    return (cfg["raw"].get("settings", {}) or {}).get("proxy_pool", "") or ""


def save_proxy_pool(cfg, text):
    cfg["raw"].setdefault("settings", {})["proxy_pool"] = (text or "").strip()
    save_config(cfg)


def webshare_list_plans(token):
    """List every plan on this Webshare account → [{id, subtype, status, count, countries}].

    A Webshare account can hold several plans at once — commonly a large shared
    'default' (datacenter) plan plus a smaller 'isp' (static residential) one — and
    a bare /proxy/list/ call silently returns the 'default' plan's proxies with no
    error if plan_id is left out. Datacenter-range IPs are exactly what anti-bot
    systems on game servers flag, so picking the wrong plan isn't cosmetic. This
    lets the UI/CLI show both, labeled, instead of the operator guessing a plan_id."""
    import urllib.request, urllib.error
    if not token:
        raise ValueError("no Webshare API token (pass --token, set WEBSHARE_TOKEN, or save one)")
    req = urllib.request.Request(WEBSHARE_PLAN_API,
                                  headers={"Authorization": f"Token {token}",
                                           "User-Agent": "aquarius-bot-manager"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise ValueError("Webshare API rejected the token (401/403) — check the API key")
        raise ValueError(f"Webshare API error {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        raise ValueError(f"could not reach Webshare API: {e.reason}")
    out = []
    for p in data.get("results", []):
        out.append({"id": p.get("id"),
                    "subtype": p.get("proxy_subtype"),
                    "status": p.get("status"),
                    "count": p.get("proxy_count"),
                    "countries": p.get("proxy_countries") or {}})
    return out


# Webshare's own vocabulary for the two plan shapes this tool distinguishes, plus a
# readable label per side — 'isp' is their static-residential product, everything else
# (seen in practice: 'default') is a shared datacenter pool.
WEBSHARE_RESIDENTIAL_SUBTYPE = "isp"
WEBSHARE_PLAN_TYPE_LABELS = {"isp": "Static Residential", "default": "Datacenter"}


def webshare_plan_label(subtype):
    return WEBSHARE_PLAN_TYPE_LABELS.get(subtype, subtype or "unknown")


def webshare_fetch(token, list_mode="direct", valid_only=True, countries=None,
                   plan_id=None, max_pages=50):
    """Fetch the proxy list from the Webshare API → [{host,port,user,password,country,valid}].
    Raises ValueError on auth/HTTP errors with a readable message."""
    import urllib.request, urllib.parse, urllib.error
    if not token:
        raise ValueError("no Webshare API token (pass --token, set WEBSHARE_TOKEN, or save one)")
    if list_mode not in ("direct", "backbone"):
        raise ValueError("list_mode must be 'direct' or 'backbone'")
    out, page, page_size = [], 1, 100
    while page <= max_pages:
        params = {"mode": list_mode, "page": page, "page_size": page_size}
        if plan_id:
            params["plan_id"] = plan_id
        if valid_only:
            params["valid"] = "true"
        if countries:
            params["country_code__in"] = ",".join(c.strip().upper() for c in countries if c.strip())
        url = WEBSHARE_API + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"Authorization": f"Token {token}",
                                                   "User-Agent": "aquarius-bot-manager"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ValueError("Webshare API rejected the token (401/403) — check the API key")
            raise ValueError(f"Webshare API error {e.code}: {e.reason}")
        except urllib.error.URLError as e:
            raise ValueError(f"could not reach Webshare API: {e.reason}")
        for it in data.get("results", []):
            host, port = it.get("proxy_address"), it.get("port")
            if not host or not port:
                continue
            out.append({"host": host, "port": port,
                        "user": it.get("username"), "password": it.get("password"),
                        "country": it.get("country_code"), "valid": it.get("valid")})
        if not data.get("next"):
            break
        page += 1
    return out


def webshare_active_listing(token, fetch=None, list_plans=None):
    """Every proxy on every ACTIVE plan of the account, as one list (the fixer's mix_plans pool) ->
    ([{host, port, user, password, country, valid, subtype, plan}], api_calls). A host:port two plans both list is
    kept once. Webshare API: 1 call + 1 per 100 proxies per active plan."""
    fetch = fetch or webshare_fetch
    list_plans = list_plans or webshare_list_plans
    plans = [p for p in list_plans(token) if p.get("status") == "active"]
    calls = 1
    if not plans:
        raise ValueError("no active Webshare plan on this account")
    out, seen = [], set()
    for p in plans:
        lst = fetch(token, valid_only=False, plan_id=p["id"])
        calls += max(1, -(-len(lst) // 100))
        for e in lst:
            try:
                k = (e["host"], int(e["port"]))
            except (KeyError, TypeError, ValueError):
                continue
            if k not in seen:
                seen.add(k)
                out.append(dict(e, subtype=p.get("subtype"), plan=p.get("id")))
    return out, calls


def webshare_import(cfg, target_names, auth="userpass", token=None, assign_mode="roundrobin",
                    list_mode="direct", valid_only=True, countries=None, plan_id=None,
                    do_restart=False, ptype="HTTP"):
    """Pull the Webshare proxy list and assign it across instances.
    auth: 'userpass' (write per-proxy credentials) or 'ip' (host:port only, wipe creds).
    Returns {fetched, assigned:[...]}."""
    if auth not in ("ip", "userpass"):
        raise ValueError("auth must be 'ip' or 'userpass'")
    tok = _webshare_token(cfg, token)
    proxies = webshare_fetch(tok, list_mode=list_mode, valid_only=valid_only,
                             countries=countries, plan_id=plan_id)
    if not proxies:
        raise ValueError("Webshare returned no proxies (check the plan, filters, or valid-only)")
    clear_auth = (auth == "ip")
    entries = [{"host": p["host"], "port": p["port"],
                "user": None if clear_auth else p.get("user"),
                "password": None if clear_auth else p.get("password")} for p in proxies]
    results = set_proxies_bulk(cfg, target_names, entries, mode=assign_mode,
                               do_restart=do_restart, enable=True, ptype=ptype,
                               clear_auth=clear_auth)
    return {"fetched": len(proxies), "auth": auth, "assigned": results}


# ---------------------------------------------------------------------------
# proxy health  (scan bot consoles for proxy errors → flag dead/removed IPs)
# ---------------------------------------------------------------------------

# Default patterns that flag a proxy problem in a bot's console (case-insensitive).
# Tunable per-deployment via settings.proxy_health.patterns (a list of regexes) — when
# you see the exact wording your proxies produce, add it there. The scan shows the
# matching line as evidence so you can confirm a pattern is hitting the right thing.
DEFAULT_PROXY_ERROR_PATTERNS = [
    r"prox(?:y|ies)\b.{0,60}(?:refus|timed?\s*out|time-?out|unreachable|unable|fail|error|cannot connect|no route|reset|broken|disconnect|denied)",
    r"(?:refus|timed?\s*out|time-?out|unreachable|unable to connect|connection reset|no route|broken pipe).{0,60}\bprox(?:y|ies)\b",
    r"failed to connect to proxy",
    r"proxy[\s_-]*connect(?:ion)?\s*(?:exception|error|failed|refused|timed)",
    r"proxyconnectexception",
    r"clientconnection.{0,60}prox(?:y|ies)",
]


def _proxy_error_patterns(cfg):
    pats = (cfg.get("raw", {}).get("settings", {}) or {}).get("proxy_health", {}).get("patterns")
    return pats if isinstance(pats, list) and pats else DEFAULT_PROXY_ERROR_PATTERNS


def detect_proxy_issues(cfg, names=None, lines=200):
    """Scan each proxy-using instance's live console for proxy-error lines.

    Returns a list of {name, host, port, running, errored, hits, evidence}; instances
    with no proxy field are skipped. Only RUNNING instances can be flagged 'errored'
    (a stopped bot produces no live errors). 'evidence' is the most recent matching line."""
    try:
        pats = [re.compile(p, re.I) for p in _proxy_error_patterns(cfg)]
    except re.error as e:
        raise ValueError(f"invalid proxy-error pattern: {e}")
    if names:
        insts = [cfg["by_name"][n] for n in names if n in cfg["by_name"]]
    else:
        insts = list(cfg["instances"])
    out = []
    for inst in insts:
        try:                                   # one bot with a broken config/log never stops the scan
            prox = get_proxy(inst)
            if not prox.get("found"):
                continue
            running = instance_status(inst) == "running"
            rec = {"name": inst["name"], "host": prox.get("host"), "port": prox.get("port"),
                   "running": running, "errored": False, "hits": 0, "evidence": ""}
            if running:
                text = logs(inst, lines=lines) or ""
                hits = [ln.strip() for ln in text.splitlines() if any(p.search(ln) for p in pats)]
                if hits:
                    rec["errored"] = True
                    rec["hits"] = len(hits)
                    rec["evidence"] = hits[-1][:300]
        except Exception as e:
            print(f"[proxy-health] {inst.get('name')}: skipped ({type(e).__name__}: {e})")
            continue
        out.append(rec)
    return out


def errored_proxy_names(cfg, lines=200):
    """Names of running instances whose console currently shows proxy errors."""
    return [r["name"] for r in detect_proxy_issues(cfg, lines=lines) if r["errored"]]


# ---------------------------------------------------------------------------
# live proxy fixer  (find dead proxy IPs on its own, swap in a healthy one, restart the bot)
# ---------------------------------------------------------------------------
# Two tiers, so it is both fast and cheap:
#   * every `scan_min` (5) minutes: read each running bot's console for proxy errors — local only, no network.
#   * every `sweep_min` (60) minutes, or sooner (at most every `evidence_cooldown_min`) when a console shows a NEW
#     proxy error: ask Webshare for the plan's proxy list (about one request per 100 proxies) and compare.
# A bot's proxy is replaced only when it is actually dead — marked invalid by Webshare, or unreachable (TCP probe),
# or unlisted AND erroring — so a healthy proxy that merely isn't in the managed plan is never touched. The
# replacement is a valid proxy of the same plan that no other bot holds, preferring the old proxy's country.

PROXYFIX_DEFAULTS = {
    "enabled": False,
    "sweep_min": 60,              # Webshare list sweep interval
    "scan_min": 5,                # local console scan interval (no network)
    "evidence_cooldown_min": 10,  # an error-triggered sweep happens at most this often
    "bot_cooldown_min": 15,       # never re-fix the same bot sooner than this
    "max_per_run": 10,            # most proxies replaced in one pass (the rest wait for the next)
    "restart": True,              # restart a running bot after its proxy was swapped
    "plan_id": None,              # None = auto (the active plan most bots already use), remembered after the first run
    "auth": "userpass",           # 'ip' = host:port only (wipes credentials) for IP-authorised accounts
    "ptype": "HTTP",              # proxy type for configs that have none yet; an existing type is kept
    "mix_plans": False,           # True = every active plan is ONE pool (datacenter and static residential alike):
                                  # a bot gets the best free IP of any plan type instead of one of its own type
}
PROXYFIX_HISTORY_MAX = 60
_PROXYFIX_RT = {"last_sweep": 0.0, "last_scan": 0.0, "owner": None, "beat": 0.0,
                "seen_evidence": {}, "bot_fixed": {}, "last_error": ""}


def proxyfix_settings(cfg):
    """settings.proxy_autofix merged over the defaults (never mutates the config)."""
    raw = (cfg["raw"].get("settings", {}) or {}).get("proxy_autofix", {}) or {}
    st = dict(PROXYFIX_DEFAULTS)
    st.update({k: raw[k] for k in PROXYFIX_DEFAULTS if k in raw})
    st["plan_id_auto"] = raw.get("plan_id_auto")
    st["history"] = raw.get("history", [])
    st["last"] = raw.get("last", {})
    return st


def _tcp_reachable(host, port, timeout=3.0, tries=2):
    """True if a TCP connection to host:port opens. Two tries, so one dropped packet isn't a verdict."""
    import socket
    for i in range(tries):
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                return True
        except (OSError, ValueError):
            if i + 1 < tries:
                time.sleep(0.3)
    return False


def classify_bot_proxy(host, port, by_key):
    """'valid' | 'invalid' | 'unlisted' for a bot's proxy against the plan listing {(host, port): entry}."""
    try:
        entry = by_key.get((host, int(port)))
    except (TypeError, ValueError):
        entry = None
    if entry is None:
        return "unlisted"
    return "invalid" if entry.get("valid") is False else "valid"


def _proxy_login_ok(host, port, ptype, user, password, timeout=6.0):
    """Log in to the proxy the way the bot does. An open port proves nothing: a dead account still accepts the
    TCP connection and only refuses at the login step. False = refused, True = accepted, None = can't tell."""
    import base64
    import socket
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as s:
            s.settimeout(timeout)
            if str(ptype or "").upper().startswith("SOCKS"):
                if not user:
                    return None
                s.sendall(b"\x05\x01\x02")
                if s.recv(2) != b"\x05\x02":
                    return None
                u, p = str(user).encode(), str(password or "").encode()
                s.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
                reply = s.recv(2)
                return None if len(reply) < 2 else reply[1] == 0
            auth = base64.b64encode(f"{user}:{password or ''}".encode()).decode()
            s.sendall((f"CONNECT connect.2b2t.org:25565 HTTP/1.1\r\nHost: connect.2b2t.org:25565\r\n"
                       f"Proxy-Authorization: Basic {auth}\r\n\r\n").encode())
            head = s.recv(64).split(b" ", 2)
            return False if len(head) > 1 and head[1] in (b"401", b"403", b"407") else True
    except (OSError, ValueError):
        return None


def _creds_differ(bot, entry):
    """True when Webshare lists different credentials for this proxy than the bot's config holds. Only a listing
    that actually carries a username counts (nothing is ever 'synced' to blank credentials), and only a bot that
    already logs in with a username: one without is using IP authorisation on purpose and is left that way."""
    if not entry or not entry.get("user") or not str(bot.get("user") or ""):
        return False
    return (str(bot.get("user") or ""), str(bot.get("password") or "")) != (str(entry["user"]), str(entry.get("password") or ""))


def plan_proxy_fixes(bots, listing, reach, errored, held, skip=(), max_per_run=10, rng=None, login=None,
                     login_new=None, sync_creds=True, order=None, mix_plans=False):
    """Pure decision step — no I/O. Decides which bots have a dead proxy and what to give them, and which bots
    only need their proxy username/password brought in line with Webshare (same IP, new login).

    bots:    [{name, host, port, enabled, active, user?, password?}]   (active = running or set to autostart)
    listing: [{host, port, user, password, country, valid, subtype?, reserve?}]   the managed Webshare plan, plus
             other active plans marked reserve: those count as known, but only a bot of that same subtype
             (static residential, say) is ever given one, so nothing silently moves between plan types
    reach:   {(host, port): bool}   TCP probe results (a missing key means "not probed")
    errored: names whose console shows a NEW proxy error
    held:    hosts currently assigned to ANY instance (so a replacement is never shared)
    skip:    names to leave alone this pass (recently fixed)
    login:   {(host, port): bool}   proxy login probe results (False = the proxy refused the bot's credentials)
    login_new: {name: bool}   login probe with the credentials Webshare lists now (only for bots whose differ)
    sync_creds: False in IP-authorisation mode (configs then carry no credentials on purpose)
    order:   optional callable(list) -> the same proxies best route first (route_rank). Given, a replacement is the
             best-ranked free proxy of the right plan type instead of a random one of the old proxy's country.
    mix_plans: True = one pool across every plan in `listing` (reserve or not, any subtype): the replacement is
             the best free proxy of ANY plan type (the operator doesn't care which plan gets used).
    Returns {dead, assign, creds, no_pool, deferred, skipped, ok}.
    creds = [{name, host, port, user, password, old_login}] — never put these rows (passwords!) in a summary."""
    rng = rng or random
    login = login or {}
    login_new = login_new or {}
    by_key = {}
    for e in listing:
        try:
            by_key[(e["host"], int(e["port"]))] = e
        except (KeyError, TypeError, ValueError):
            continue
    free = [e for e in listing if e.get("valid") is not False and e.get("host") not in held]
    if order is not None:
        free = list(order(free))
    else:
        rng.shuffle(free)
    out = {"dead": [], "assign": [], "creds": [], "no_pool": [], "deferred": [], "skipped": [], "ok": []}
    for b in bots:
        name, host, port = b["name"], b.get("host"), b.get("port")
        if not host or b.get("enabled") is False:
            out["skipped"].append({"name": name, "why": "no proxy enabled"}); continue
        if not b.get("active"):
            out["skipped"].append({"name": name, "why": "not running and not set to autostart"}); continue
        if name in skip:
            out["skipped"].append({"name": name, "why": "fixed recently (cooldown)"}); continue
        state = classify_bot_proxy(host, port, by_key)
        try:
            key = (host, int(port))
        except (TypeError, ValueError):
            key = (host, port)
        r = reach.get(key)
        bad_console = name in errored
        entry = by_key.get(key)
        stale_login = sync_creds and state == "valid" and _creds_differ(b, entry)
        if stale_login and login_new.get(name) is not False:
            # same proxy, Webshare just has a different username/password for it now: keep the IP, fix the login
            out["creds"].append({"name": name, "host": host, "port": port, "user": entry["user"],
                                 "password": entry.get("password") or "", "old_login": login.get(key)})
            continue
        reason = None
        if stale_login:
            reason = "proxy refuses even the credentials Webshare lists for it"
        elif state == "invalid":
            reason = "Webshare marks this proxy invalid"
        elif r is False:
            reason = "proxy is unreachable (TCP connect failed)" + (" and not in the plan" if state == "unlisted" else "")
        elif login.get(key) is False:
            reason = "proxy refused the login" + (" and is not in the plan" if state == "unlisted" else "")
        elif bad_console and state == "unlisted" and r is not True:
            reason = "console shows proxy errors and the proxy is not in the plan"
        if reason is None:
            out["ok"].append({"name": name, "state": state, "console_errors": bad_console})
            continue
        rec = {"name": name, "host": host, "port": port, "reason": reason}
        out["dead"].append(rec)
        if len(out["assign"]) >= max_per_run:
            out["deferred"].append(name); continue
        old = by_key.get(key)
        if mix_plans:
            pool = list(free)                  # one pool: the best free IP of any plan type
        else:
            want = (old or {}).get("subtype") or ("isp" if "residential" in str(b.get("user") or "").lower() else None)
            pool = [e for e in free if e.get("reserve") and e.get("subtype") == want] if want else []
            pool = pool or [e for e in free if not e.get("reserve")]
        pick = None
        if order is None and old and old.get("country"):
            pick = next((e for e in pool if e.get("country") == old["country"]), None)
        if pick is None:
            pick = next(iter(pool), None)
        if pick is None:
            out["no_pool"].append(name); continue
        free.remove(pick)
        out["assign"].append({"name": name, "old": f"{host}:{port}", "reason": reason, "new": pick})
    return out


def _proxy_host_taken(cfg, host, except_name=None):
    """True when another instance's config, read fresh, holds this proxy host (enabled or not)."""
    for inst in cfg["instances"]:
        if inst.get("name") == except_name:
            continue
        try:
            s = _proxy_snapshot(inst)
        except Exception:
            continue
        if s and s.get("host") and str(s["host"]) == str(host):
            return True
    return False


def _proxy_cfg_has_type(inst):
    try:
        text, _ = read_instance_config(inst)
        return "type" in (_find_proxy_paths(json.loads(text)) or {})
    except Exception:
        return False


def proxyfix_resolve_plan(cfg, token, st, bots, fetch=None, list_plans=None):
    """The plan whose proxies we manage. Explicit setting > remembered auto-pick > pick once: the active plan that
    already holds the most of the bots' current proxies (so the fixer never silently moves a fleet between
    datacenter and residential). Returns (plan_id, api_calls_used)."""
    fetch = fetch or webshare_fetch
    list_plans = list_plans or webshare_list_plans
    if st.get("plan_id"):
        return int(st["plan_id"]), 0
    plans = [p for p in list_plans(token) if p.get("status") == "active"]
    calls = 1
    if not plans:
        raise ValueError("no active Webshare plan on this account")
    # the remembered pick is only kept while that plan is still active: a cancelled/renewed/replaced plan (Webshare
    # gives a renewal a NEW plan id) is re-picked automatically instead of failing every sweep with a 403
    remembered = st.get("plan_id_auto")
    if remembered and any(str(p.get("id")) == str(remembered) for p in plans):
        return int(remembered), calls
    if remembered:
        print(f"[proxyfix] remembered plan {remembered} is no longer active — picking again")
    best, best_hits = plans[0], -1
    hosts = {b["host"] for b in bots if b.get("host")}
    if len(plans) > 1:
        for p in plans:
            lst = fetch(token, valid_only=False, plan_id=p["id"])
            calls += max(1, -(-len(lst) // 100))
            hits = sum(1 for e in lst if e["host"] in hosts)
            if hits > best_hits or (hits == best_hits and p.get("subtype") == "default"):
                best, best_hits = p, hits
    return int(best["id"]), calls


def _proxy_snapshot(inst):
    """What the bot's config says right now: {host, port, user, password, type, enabled} or None when the config
    has no proxy field. Raises on an unreadable/broken config (the caller decides what that means)."""
    text, _ = read_instance_config(inst)
    if not text:
        return None
    data = json.loads(text)
    paths = _find_proxy_paths(data)
    if not paths:
        return None
    snap = {k: (_dig(data, paths[k]) if k in paths else None)
            for k in ("host", "port", "user", "password", "type", "enabled")}
    snap["host"] = str(snap["host"]) if snap["host"] else None
    try:
        snap["port"] = int(snap["port"])
    except (TypeError, ValueError):
        pass
    snap["user"] = str(snap["user"] or "")
    snap["password"] = str(snap["password"] or "")
    snap["has_type"] = "type" in paths
    return snap


def _proxy_login_fields(inst):
    """(type, user, password) from the bot's config, for the login probe."""
    s = _proxy_snapshot(inst) or {}
    return s.get("type") or "", s.get("user") or "", s.get("password") or ""


# --- one pass at a time, and a hung pass can't block the fixer forever ---------------------------------------------
# A pass "owns" the fixer while it runs and checks in before every change it makes. A pass that has shown no sign
# of life for PROXYFIX_STALE_S (a network call that never returned, a frozen or suspended host) loses ownership; if
# it ever wakes up it sees that and stops before touching anything. Monotonic clock: immune to clock changes.
PROXYFIX_STALE_S = 30 * 60
_PROXYFIX_GUARD = threading.Lock()


class _ProxyfixTakenOver(Exception):
    pass


def _pf_claim():
    with _PROXYFIX_GUARD:
        rt, now = _PROXYFIX_RT, time.monotonic()
        if rt.get("owner") and now - rt.get("beat", 0.0) < PROXYFIX_STALE_S:
            return None
        if rt.get("owner"):
            print(f"[proxyfix] previous pass silent for {int(now - rt.get('beat', 0.0))} s — treating it as hung")
        tok = f"{os.getpid()}-{time.time_ns()}-{random.random()}"
        rt["owner"], rt["beat"] = tok, now
        return tok


def _pf_alive(tok):
    """Heartbeat. Raises _ProxyfixTakenOver if this pass no longer owns the fixer."""
    with _PROXYFIX_GUARD:
        if _PROXYFIX_RT.get("owner") != tok:
            raise _ProxyfixTakenOver()
        _PROXYFIX_RT["beat"] = time.monotonic()


def _pf_release(tok):
    with _PROXYFIX_GUARD:
        if _PROXYFIX_RT.get("owner") == tok:
            _PROXYFIX_RT["owner"] = None


def _pf_busy():
    with _PROXYFIX_GUARD:
        rt = _PROXYFIX_RT
        return bool(rt.get("owner")) and time.monotonic() - rt.get("beat", 0.0) < PROXYFIX_STALE_S


# --- crash safety: a bot the fixer stopped is always started again --------------------------------------------------
# Before stopping a running bot the fixer notes it in <instances.json>.proxyfix-inflight.json and removes the note once
# the bot is started again. If the manager dies (or the host freezes and is reset) in between, the next tick finds
# the note and starts the bot.
_PF_INFLIGHT_LOCK = threading.Lock()


def _pf_inflight_path(cfg_path):
    return cfg_path + ".proxyfix-inflight.json"


def _pf_inflight_read(cfg_path):
    try:
        with open(_pf_inflight_path(cfg_path), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _pf_inflight_set(cfg_path, name, rec):
    with _PF_INFLIGHT_LOCK:
        d = _pf_inflight_read(cfg_path)
        if rec is None:
            d.pop(name, None)
        else:
            d[name] = rec
        p = _pf_inflight_path(cfg_path)
        if d:
            _atomic_write_text(p, json.dumps(d, indent=2))
        else:
            try:
                os.remove(p)
            except OSError:
                pass


def proxyfix_recover(cfg_path):
    """Start any bot a fixer pass stopped but never got to start again (manager killed mid-fix). Never runs while a
    live pass owns the fixer. Returns the names started."""
    pending = _pf_inflight_read(cfg_path)
    if not pending or _pf_busy():
        return []
    cfg = load_config(cfg_path)
    started = []
    for name, rec in pending.items():
        try:
            inst = cfg["by_name"].get(name)
            fresh = isinstance(rec, dict) and time.time() - float(rec.get("t", 0)) < 24 * 3600
            if inst and fresh and instance_status(inst) != "running":
                start(inst)
                if rec.get("reconnect"):
                    reconnect_after_boot(inst)
                started.append(name)
                print(f"[proxyfix] {name}: started again (a fix was interrupted after stopping it)")
        except Exception as e:
            print(f"[proxyfix] {name}: could not restart after an interrupted fix: {e}")
        _pf_inflight_set(cfg_path, name, None)
    return started


def _pf_wait_stopped(inst, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if instance_status(inst) != "running":
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _pf_apply(cfg, inst, expect, change, restart_wanted, owner, reconnect_hint=False):
    """Change one bot's proxy settings without ever losing or corrupting anything.

    expect: the snapshot the decision was based on. If the config no longer says that host/port/login (someone
            reassigned it by hand, an import ran, the bot rewrote it), nothing is changed.
    restart_wanted: a RUNNING bot rewrites its config from memory when it shuts down, so writing under it is
            pointless; it is stopped -> written -> started. When restarting isn't wanted, a running bot is left
            alone and reported 'pending' (a later pass fixes it once it is stopped).
    A stopped bot is just written. Whatever happens after a stop, the bot is started again.
    Returns (outcome, restarted, note): outcome in 'changed' | 'pending' | 'skipped'."""
    name = inst["name"]
    fields = ("host", "port", "user", "password")

    def same(s):
        return s is not None and all(s.get(k) == expect.get(k) for k in fields)

    _pf_alive(owner)
    if not same(_proxy_snapshot(inst)):
        return "skipped", False, "its proxy settings changed since the check (edited by hand?) — left as is"
    if instance_status(inst) != "running":
        set_proxy(inst, **change)
        return "changed", False, ""
    if not restart_wanted:
        return "pending", False, "running; will be updated when it is next stopped"
    try:
        was_connected = bot_link(inst) is True
    except Exception:
        was_connected = False
    reconnect = bool(was_connected or reconnect_hint)
    _pf_alive(owner)
    _pf_inflight_set(cfg["path"], name, {"t": time.time(), "reconnect": reconnect})
    try:
        stop(inst)
        if not _pf_wait_stopped(inst):
            return "skipped", False, "the bot did not stop — nothing changed"
        if not same(_proxy_snapshot(inst)):
            note = "its proxy settings changed while stopping — left as is"
            outcome = "skipped"
        else:
            set_proxy(inst, **change)
            note, outcome = "", "changed"
    finally:
        try:
            if instance_status(inst) != "running":
                start(inst)
                if reconnect:
                    reconnect_after_boot(inst)
        finally:
            _pf_inflight_set(cfg["path"], name, None)
    return outcome, True, note


def proxyfix_run(cfg, reason="manual", dry_run=False, fetch=None, probe=None, list_plans=None, now=None,
                 login_probe=None, owner=None):
    """One full pass: list the plan, find dead proxies and stale logins, fix them, restart affected bots.
    Returns a summary dict (never contains passwords). dry_run=True decides and reports but changes nothing."""
    own_claim = False
    if not dry_run and owner is None:
        owner = _pf_claim()
        if owner is None:
            raise ValueError("a proxy check is already running — try again in a minute")
        own_claim = True
    try:
        return _proxyfix_run(cfg, reason, dry_run, fetch, probe, list_plans, now, login_probe, owner)
    finally:
        if own_claim:
            _pf_release(owner)


def _proxyfix_run(cfg, reason, dry_run, fetch, probe, list_plans, now, login_probe, owner):
    fetch = fetch or webshare_fetch
    probe = probe or _tcp_reachable
    login_probe = login_probe or _proxy_login_ok
    list_plans = list_plans or webshare_list_plans
    now = now or time.time()
    st = proxyfix_settings(cfg)
    token = _webshare_token(cfg)
    if not token:
        raise ValueError("no Webshare API token saved (Proxies → Import from Webshare → save token, or set WEBSHARE_TOKEN)")
    # who is using which proxy — one unreadable config never stops the pass for everyone else
    bots, held, snaps, problems = [], set(), {}, []
    for inst in cfg["instances"]:
        try:
            s = _proxy_snapshot(inst)
            if s is None:
                continue
            running = instance_status(inst) == "running"
        except Exception as e:
            problems.append({"name": inst["name"], "error": f"could not read its config/status: {e}"})
            continue
        snaps[inst["name"]] = s
        if s["host"]:
            held.add(s["host"])
        bots.append({"name": inst["name"], "host": s["host"], "port": s["port"], "enabled": s["enabled"],
                     "active": running or bool(inst.get("autostart")), "running": running,
                     "user": s["user"], "password": s["password"]})
    # bots on one of the operator's OWN proxies (route_rank own_hosts, e.g. OVH3) are never swapped for a Webshare
    # one: their host stays held, but they aren't checked here (route ping alerts if one can't connect)
    bots = [b for b in bots if not route_rank.is_own(cfg, b["host"])]
    plan_id, calls = proxyfix_resolve_plan(cfg, token, st, bots, fetch=fetch, list_plans=list_plans)
    try:
        listing = fetch(token, valid_only=False, plan_id=plan_id)   # valid AND invalid, in one pass
    except ValueError as e:
        if st.get("plan_id") and "401/403" in str(e):
            raise ValueError(f"{e} — or the pinned plan {plan_id} was cancelled/replaced: unpin it so the fixer picks "
                             f"the active plan by itself")
        raise
    calls += max(1, -(-len(listing) // 100))
    if not listing:
        # an empty answer is far more likely an API hiccup than a plan with zero proxies: change nothing
        raise ValueError(f"Webshare returned no proxies for plan {plan_id} — nothing changed; will retry")
    managed = listing
    # the account's other active plans, so a proxy on one of those isn't "unknown" and its bot keeps its plan type
    # (with mix_plans they are simply part of the one pool, even when a plan is pinned)
    if not st.get("plan_id") or st.get("mix_plans"):
        try:
            active = [p for p in list_plans(token) if p.get("status") == "active"]
            calls += 1
            subtype = {int(p["id"]): p.get("subtype") for p in active}
            managed = [dict(e, subtype=subtype.get(plan_id)) for e in listing]
            listing = list(managed)
            for p in active:
                if int(p["id"]) != plan_id:
                    extra = fetch(token, valid_only=False, plan_id=p["id"])
                    calls += max(1, -(-len(extra) // 100))
                    listing += [dict(e, subtype=p.get("subtype"), reserve=True) for e in extra]
        except (ValueError, KeyError, TypeError) as e:
            print(f"[proxyfix] other plans not listed this pass: {e}")
    try:
        listing = listing + route_rank.own_entries(sys.modules[__name__], cfg)   # your own proxies: handed out first
    except Exception as e:
        print(f"[proxyfix] own pool skipped: {e}")
    by_key = {}
    for e in listing:
        try:
            by_key.setdefault((e["host"], int(e["port"])), e)
        except (KeyError, TypeError, ValueError):
            pass
    # fresh console evidence (local, free) + a cheap TCP probe only for proxies we can't vouch for
    errored = {r["name"] for r in detect_proxy_issues(cfg) if r["errored"]}
    reach, login, login_new = {}, {}, {}
    sync = st["auth"] != "ip"
    for b in bots:
        if not b["active"] or not b["host"] or b.get("enabled") is False:
            continue
        try:
            key = (b["host"], int(b["port"]))
        except (TypeError, ValueError):
            continue
        state = classify_bot_proxy(b["host"], b["port"], by_key)
        if state == "unlisted" or (state == "valid" and b["name"] in errored):
            reach[key] = bool(probe(b["host"], b["port"]))
        # a login attempt per active proxy: a few bytes each, and the only test that sees a dead account
        ptype = snaps[b["name"]].get("type")
        login[key] = login_probe(b["host"], b["port"], ptype, b["user"], b["password"])
        entry = by_key.get(key)
        if sync and state == "valid" and _creds_differ(b, entry):
            # does the login Webshare lists now actually work? (if not, the proxy itself is dead)
            login_new[b["name"]] = login_probe(b["host"], b["port"], ptype, entry["user"], entry.get("password") or "")
    cool = st["bot_cooldown_min"] * 60
    skip = {n for n, t in _PROXYFIX_RT["bot_fixed"].items() if 0 <= now - t < cool}
    ranked = route_rank.settings(cfg)["enabled"]
    plan = plan_proxy_fixes(bots, listing, reach, errored, held, skip=skip, max_per_run=int(st["max_per_run"]),
                            login=login, login_new=login_new, sync_creds=sync,
                            order=(lambda lst: route_rank.order(sys.modules[__name__], cfg, lst)) if ranked else None,
                            mix_plans=bool(st.get("mix_plans")))
    fixed, pending = [], []

    def act(name, change, restart_wanted, hint, row):
        inst = cfg["by_name"][name]
        if restart_wanted and bot_connected_now(inst):
            # it is in a queue or in game through this proxy right now, so the proxy works for it: a restart would
            # only cost its place. Changed once it disconnects (a dead proxy can't take it back in).
            pending.append({"name": name, "kind": row.get("kind", "replace"),
                            "why": "connected right now (in a queue or in game) — changed once it disconnects, "
                                   "so it keeps its place"})
            return
        try:
            outcome, restarted, note = _pf_apply(cfg, inst, snaps[name], change, restart_wanted, owner, hint)
        except _ProxyfixTakenOver:
            raise
        except Exception as e:
            fixed.append(dict(row, error=f"{type(e).__name__}: {e}", new=None))
            return
        if outcome == "changed":
            _PROXYFIX_RT["bot_fixed"][name] = now
            fixed.append(dict(row, restarted=restarted))
        elif outcome == "pending":
            pending.append({"name": name, "kind": row.get("kind", "replace"), "why": note})
        else:
            fixed.append(dict(row, error=note, new=None))

    aborted = False
    if not dry_run:
        try:
            for c in plan["creds"]:
                name = c["name"]
                act(name, {"user": c["user"], "password": c["password"]},
                    bool(st["restart"] and (c["old_login"] is False or name in errored)), name in errored,
                    {"name": name, "kind": "credentials", "old": f"{c['host']}:{c['port']}",
                     "new": f"{c['host']}:{c['port']}", "reason": "Webshare lists a different login for this proxy"})
            for a in plan["assign"]:
                name, new = a["name"], a["new"]
                if _proxy_host_taken(cfg, new["host"], name):
                    # another path (a bot's pre-start route check, a manual edit) took it after this pass began
                    fixed.append({"name": name, "kind": "replace", "old": a["old"], "new": None,
                                  "reason": a["reason"], "error": "the chosen proxy was taken meanwhile — next pass"})
                    continue
                own = new.get("subtype") == "own"
                clear = (st["auth"] == "ip") and not own
                act(name, {"host": new["host"], "port": new["port"],
                           "user": ("" if clear else new.get("user")), "password": ("" if clear else new.get("password")),
                           "enabled": True, "ptype": ((new.get("type") or "SOCKS5") if own else
                                                      (None if snaps[name].get("has_type") else st["ptype"]))},
                    bool(st["restart"]), name in errored,
                    {"name": name, "kind": "replace", "old": a["old"], "new": f"{new['host']}:{new['port']}",
                     "country": new.get("country"), "reason": a["reason"]})
        except _ProxyfixTakenOver:
            aborted = True
            print("[proxyfix] this pass was declared hung and replaced by a newer one — stopped before changing more")
        # keep the Proxies page's pool fresh — but only if the operator already uses one
        try:
            if not aborted and get_proxy_pool(cfg).strip():
                src = listing if st.get("mix_plans") else managed
                save_proxy_pool(cfg, "\n".join(f"{e['host']}:{e['port']}" for e in src if e.get("valid") is not False))
        except Exception as e:
            print(f"[proxyfix] pool not refreshed: {e}")
    summary = {"t": int(now), "reason": reason, "dry_run": bool(dry_run), "plan_id": plan_id,
               "listed": len(listing), "valid": sum(1 for e in listing if e.get("valid") is not False),
               "api_calls": calls, "checked": len(bots), "dead": plan["dead"], "no_pool": plan["no_pool"],
               "deferred": plan["deferred"], "problems": problems, "aborted": aborted,
               "creds_pending": pending if not dry_run else [],
               "fixed": fixed if not dry_run else
               [{"name": a["name"], "kind": "replace", "old": a["old"], "new": f"{a['new']['host']}:{a['new']['port']}",
                 "reason": a["reason"], "dry_run": True} for a in plan["assign"]]
               + [{"name": c["name"], "kind": "credentials", "old": f"{c['host']}:{c['port']}",
                   "new": f"{c['host']}:{c['port']}", "reason": "Webshare lists a different login for this proxy",
                   "dry_run": True} for c in plan["creds"]]}
    if not dry_run and not aborted:
        _proxyfix_persist(cfg["path"], summary, plan_id_auto=(None if st.get("plan_id") else plan_id))
        reps = [r for r in fixed if r.get("new") and r.get("kind") == "replace"]
        creds = [r for r in fixed if r.get("new") and r.get("kind") == "credentials"]
        try:
            for row in reps:
                notify_event(cfg, "watchdog", f"🔧 proxy replaced: {row['name']}",
                             f"{row['name']}: {row['old']} → {row['new']} ({row['reason']})"
                             + (" — restarted" if row.get("restarted") else ""), bot=row["name"])
            if creds:
                notify_event(cfg, "watchdog", f"🔑 proxy login updated: {len(creds)} bot(s)",
                             ", ".join(r["name"] + (" (restarted)" if r.get("restarted") else "") for r in creds)
                             + " — Webshare credentials changed; same proxy IPs kept.")
        except Exception as e:
            print(f"[proxyfix] notify failed: {e}")
    return summary


def _proxyfix_persist(cfg_path, summary, plan_id_auto=None):
    """Remember the outcome (and the auto-picked plan) in settings.proxy_autofix. Re-loads the file first so a
    settings change made in the UI during the run isn't overwritten with stale data."""
    fresh = load_config(cfg_path)
    pa = fresh["raw"].setdefault("settings", {}).setdefault("proxy_autofix", {})
    pa["last"] = dict({k: v for k, v in summary.items() if k != "fixed"}, fixed_count=len(summary["fixed"]))
    hist = pa.setdefault("history", [])
    if summary["fixed"] or summary["dead"]:
        hist.append({"t": summary["t"], "reason": summary["reason"], "dead": [d["name"] for d in summary["dead"]],
                     "fixed": summary["fixed"], "no_pool": summary["no_pool"]})
        del hist[:-PROXYFIX_HISTORY_MAX]
    if plan_id_auto:
        pa["plan_id_auto"] = plan_id_auto
    save_config(fresh)


def proxyfix_new_evidence(cfg):
    """Names whose console shows a proxy error line we have NOT already acted on. A stale line left in the
    scrollback must not trigger a Webshare call every few minutes."""
    seen, fresh = _PROXYFIX_RT["seen_evidence"], []
    for r in detect_proxy_issues(cfg):
        if r["errored"] and r["evidence"] != seen.get(r["name"]):
            seen[r["name"]] = r["evidence"]
            fresh.append(r["name"])
    return fresh


def _proxyfix_worker(cfg_path, reason, owner):
    rt = _PROXYFIX_RT
    try:
        cfg = load_config(cfg_path)
        s = proxyfix_run(cfg, reason=reason, owner=owner)
        rt["last_error"] = ""
        n_rep = sum(1 for f in s["fixed"] if f.get("new") and f.get("kind") == "replace")
        n_cred = sum(1 for f in s["fixed"] if f.get("new") and f.get("kind") == "credentials")
        if s["fixed"] or s["dead"]:
            print(f"[proxyfix] {reason}: {len(s['dead'])} dead, {n_rep} replaced, {n_cred} login(s) updated"
                  + (f", {len(s['no_pool'])} left without a free proxy" if s["no_pool"] else ""))
    except Exception as e:
        rt["last_error"] = f"{type(e).__name__}: {e}" if not isinstance(e, ValueError) else str(e)
        print(f"[proxyfix] {reason} failed: {rt['last_error']}")
        # retry in ~10 min instead of waiting a full interval, but never hammer the API
        rt["last_sweep"] = time.time() - max(0, PROXYFIX_DEFAULTS["sweep_min"] * 60 - 600)
    finally:
        _pf_release(owner)


# --- a proxy PLANNED for a bot: put on at the first moment it costs the bot nothing ---------------------------------
# settings.proxy_planned = {bot: {host, port, user, password, type, t, label}}. The operator's rule: a bot's IP is only
# changed when it can't lose anything by it. So a planned proxy goes on when the bot is stopped (written now, used at
# its next start), running but not connected (unless it was disconnected by hand: then it waits), or dropped moments
# ago (it's at the back of the queue anyway). A bot in a queue or in game keeps waiting. Logins never leave the config.
PLANNED_HISTORY_MAX = 40


def proxy_plans(cfg):
    raw = (cfg["raw"].get("settings", {}) or {}).get("proxy_planned", {}) or {}
    return raw if isinstance(raw, dict) else {}


def proxy_plan_set(cfg, name, host=None, port=None, user="", password="", ptype="SOCKS5", label=""):
    """Plan a proxy for a bot (host None = cancel the plan). Validated; saved at once."""
    st = cfg["raw"].setdefault("settings", {})
    plans = st.setdefault("proxy_planned", {})
    if host is None:
        plans.pop(name, None)
    else:
        if name not in cfg["by_name"]:
            raise ValueError(f"no bot named {name}")
        if not _port_int(port) or not str(host).strip():
            raise ValueError("a planned proxy needs host and port")
        plans[name] = {"host": str(host).strip(), "port": _port_int(port), "user": str(user or ""),
                       "password": str(password or ""), "type": str(ptype or "SOCKS5"), "t": int(time.time()),
                       "label": str(label or "")}
    save_config(cfg)


def _planned_persist(cfg_path, done=(), events=()):
    fresh = load_config(cfg_path)
    st = fresh["raw"].setdefault("settings", {})
    plans = st.get("proxy_planned") if isinstance(st.get("proxy_planned"), dict) else {}
    for n in done:
        plans.pop(n, None)
    st["proxy_planned"] = plans
    if events:
        hist = st.get("proxy_planned_history") if isinstance(st.get("proxy_planned_history"), list) else []
        hist.extend(events)
        del hist[:-PLANNED_HISTORY_MAX]
        st["proxy_planned_history"] = hist
    save_config(fresh)


def proxy_planned_run(cfg, owner, now=None, logs_fn=None):
    """Put on every planned proxy whose bot has nothing to lose right now. -> {applied, waiting}."""
    now = now or time.time()
    mod = sys.modules[__name__]
    applied, waiting, done, events = [], [], [], []
    for name, p in list(proxy_plans(cfg).items()):
        inst = cfg["by_name"].get(name)
        row = {"t": int(now), "name": name, "proxy": f"{p.get('host')}:{p.get('port')}", "label": p.get("label") or ""}
        if inst is None:
            done.append(name)
            events.append(dict(row, error="the bot no longer exists — plan dropped"))
            continue
        try:
            snap = _proxy_snapshot(inst)
        except Exception as e:
            waiting.append({"name": name, "why": f"its config can't be read ({type(e).__name__})"})
            continue
        if snap is None:
            done.append(name)
            events.append(dict(row, error="its config has no proxy field — plan dropped"))
            continue
        same = (str(snap.get("host")), snap.get("port"), snap.get("user"), snap.get("password")) == \
               (str(p["host"]), _port_int(p["port"]), p.get("user") or "", p.get("password") or "") \
               and snap.get("enabled") is not False and str(snap.get("type") or "").upper() == str(p.get("type")).upper()
        if same:
            done.append(name)
            continue
        running = instance_status(inst) == "running"
        if running and bot_connected_now(inst):
            if not route_rank.just_disconnected(mod, inst, logs_fn=logs_fn):
                waiting.append({"name": name, "why": "in a queue or in game — switches at its next disconnect"})
                continue
        elif running:
            last = route_rank.last_disconnect(mod, inst, logs_fn=logs_fn)
            if last and last[2]:
                waiting.append({"name": name, "why": "disconnected by hand — switches when it next drops or starts"})
                continue
        change = {"host": p["host"], "port": _port_int(p["port"]), "user": p.get("user") or "",
                  "password": p.get("password") or "", "enabled": True, "ptype": p.get("type") or "SOCKS5"}
        try:
            outcome, restarted, note = _pf_apply(cfg, inst, snap, change, True, owner, running)
        except _ProxyfixTakenOver:
            raise
        except Exception as e:
            outcome, restarted, note = "skipped", False, f"{type(e).__name__}: {e}"
        if outcome != "changed":
            events.append(dict(row, error=note or outcome))
            continue
        _PROXYFIX_RT["bot_fixed"][name] = now
        route_rank._RT["drop_moved"][name] = now
        done.append(name)
        events.append(dict(row, old=f"{snap.get('host')}:{snap.get('port')}", restarted=restarted))
        applied.append(name)
        try:
            notify_event(cfg, "watchdog", f"🔀 planned proxy on: {name}",
                         f"{name}: {snap.get('host')}:{snap.get('port')} → {row['proxy']}"
                         + (f" ({row['label']})" if row["label"] else "") + (" — restarted" if restarted else ""), bot=name)
        except Exception:
            pass
    if done or events:
        _planned_persist(cfg["path"], done, events)
    _PLANNED_RT["waiting"] = waiting
    return {"applied": applied, "waiting": waiting}


_PLANNED_RT = {"waiting": [], "last_error": ""}


def proxy_planned_tick(cfg_path):
    cfg = load_config(cfg_path)
    if not proxy_plans(cfg):
        _PLANNED_RT["waiting"] = []
        return
    owner = _pf_claim()
    if owner is None:
        return                                    # the fixer / prio policy / a route move is changing bots: next tick
    try:
        res = proxy_planned_run(cfg, owner)
        _PLANNED_RT["last_error"] = ""
        for n in res["applied"]:
            print(f"[planned] {n}: planned proxy is on")
    except _ProxyfixTakenOver:
        pass
    except Exception as e:
        _PLANNED_RT["last_error"] = f"{type(e).__name__}: {e}"
        print(f"[planned] check failed: {_PLANNED_RT['last_error']}")
    finally:
        _pf_release(owner)


def proxyfix_tick(cfg_path):
    """Called from the Scheduler every ~30 s. Does nothing unless the fixer is enabled AND a scan/sweep is due
    (except finishing an interrupted fix, which always runs)."""
    rt = _PROXYFIX_RT
    try:
        proxyfix_recover(cfg_path)
    except Exception as e:
        print(f"[proxyfix] recovery check failed: {e}")
    try:
        prio_direct_tick(cfg_path)              # cheap local check; only while "prio bots go direct" is on
    except Exception as e:
        print(f"[prio] tick error: {e}")
    try:
        proxy_planned_tick(cfg_path)            # planned proxies, at the first moment that costs the bot nothing
    except Exception as e:
        print(f"[planned] tick error: {e}")
    if _pf_busy():
        return
    cfg = load_config(cfg_path)
    st = proxyfix_settings(cfg)
    if not st["enabled"]:
        return
    now = time.time()
    # the wall clock jumped backwards (manual change, a resumed VM): don't wait for it to catch up
    if rt["last_sweep"] > now + 60:
        rt["last_sweep"] = 0.0
    if rt["last_scan"] > now + 60:
        rt["last_scan"] = 0.0
    due_sweep = now - rt["last_sweep"] >= st["sweep_min"] * 60
    reason = "hourly sweep" if due_sweep and rt["last_sweep"] else ("first sweep" if due_sweep else None)
    if reason is None and now - rt["last_scan"] >= st["scan_min"] * 60:
        rt["last_scan"] = now
        fresh = proxyfix_new_evidence(cfg)
        if fresh and now - rt["last_sweep"] >= st["evidence_cooldown_min"] * 60:
            reason, due_sweep = "console proxy errors: " + ", ".join(fresh[:5]), True
    if due_sweep and reason:
        owner = _pf_claim()
        if owner is None:
            return
        rt["last_sweep"] = now
        try:
            threading.Thread(target=_proxyfix_worker, args=(cfg_path, reason, owner), daemon=True).start()
        except Exception:
            _pf_release(owner)
            raise


def proxyfix_status(cfg):
    st = proxyfix_settings(cfg)
    rt = _PROXYFIX_RT
    now = time.time()
    nxt = None
    if st["enabled"]:
        nxt = max(0, int(rt["last_sweep"] + st["sweep_min"] * 60 - now)) if rt["last_sweep"] else 0
    return {"enabled": st["enabled"], "sweep_min": st["sweep_min"], "scan_min": st["scan_min"],
            "plan_id": st["plan_id"] or st["plan_id_auto"], "plan_pinned": bool(st["plan_id"]),
            "restart": st["restart"], "auth": st["auth"], "mix_plans": bool(st.get("mix_plans")), "running_now": _pf_busy(),
            "next_sweep_in_s": nxt, "last_error": rt["last_error"], "last": st["last"],
            "history": st["history"][-10:][::-1], "prio": prio_status(cfg),
            "planned": [{"name": n, "proxy": f"{p.get('host')}:{p.get('port')}", "label": p.get("label") or "",
                         "since": p.get("t"),
                         "why": next((w["why"] for w in _PLANNED_RT["waiting"] if w["name"] == n), "checked every 30 s")}
                        for n, p in proxy_plans(cfg).items()],
            "planned_history": ((cfg["raw"].get("settings", {}) or {}).get("proxy_planned_history") or [])[-6:][::-1],
            "planned_error": _PLANNED_RT["last_error"]}


# ---------------------------------------------------------------------------
# port registry  (every port a bot LISTENS on: one place that knows them all, hands out new ones, and repairs clashes)
# ---------------------------------------------------------------------------
# A bot listens on: its Minecraft client port (server.bind.port), its viewer/control feed (server.viewer.port, or the
# zenith-abm-bridge plugin's port on ZenithProxy bots), its RBAC API (server.permissions.api.port) and whatever its
# plugins open (plugins/config/*.json "port"). New ports come only from pick_port(), which avoids every port another
# bot is configured for (running or not), anything listening on this machine on ANY address, ports this host's own
# services use, Windows' excluded ranges and Windows' temporary-port range (an outgoing connection can borrow a port
# from there while a bot is stopped, and the bot then can't start). prestart_ports() runs before every start and
# moves a clashing port of the bot being started; only ports whose users find them by themselves are moved (the
# manager reads viewer/bridge ports from the config, mc-router follows the bind port); a plugin's own port is only
# reported, because something outside may be pointed at it.
VIEWER_PORT_POOL = (2998, 3199)
API_PORT_POOL = (2480, 2599)
RESERVED_PORTS = frozenset({21, 22, 53, 80, 135, 139, 443, 445, 2586, 3389, 5985, 8765, 9090, 9100, 25565}
                           | set(range(50000, 50011)) | set(range(8801, 8900)))
_PORT_LOCK = threading.RLock()
_PORT_RECENT = {}                      # port -> time handed out (not yet visible in a config on disk)
_WIN_RANGES = {}


def _port_int(v):
    try:
        p = int(v)
        return p if 1 <= p <= 65535 else None
    except (TypeError, ValueError):
        return None


def _bot_port_specs(inst):
    """[{kind, port, enabled, host, file, key, host_key, movable}] for every port this bot listens on."""
    d = inst.get("dir") or ""
    cpath = os.path.join(d, inst.get("config_file") or "config.json")
    out = []
    try:
        with open(cpath, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        srv = data.get("server") if isinstance(data.get("server"), dict) else {}
        b = srv.get("bind") if isinstance(srv.get("bind"), dict) else {}
        if "port" in b:
            out.append({"kind": "bind", "port": _port_int(b.get("port")), "enabled": srv.get("enabled", True) is not False,
                        "host": b.get("address"), "file": cpath, "key": ("server", "bind", "port"),
                        "host_key": ("server", "bind", "address"), "movable": True})
        v = srv.get("viewer") if isinstance(srv.get("viewer"), dict) else {}
        if "port" in v:
            out.append({"kind": "viewer", "port": _port_int(v.get("port")), "enabled": bool(v.get("enabled")),
                        "host": v.get("bindHost"), "file": cpath, "key": ("server", "viewer", "port"),
                        "host_key": ("server", "viewer", "bindHost"), "movable": True})
        perm = srv.get("permissions") if isinstance(srv.get("permissions"), dict) else {}
        api = perm.get("api") if isinstance(perm.get("api"), dict) else {}
        if "port" in api:
            out.append({"kind": "api", "port": _port_int(api.get("port")), "enabled": bool(api.get("enabled")),
                        "host": api.get("bindHost"), "file": cpath, "key": ("server", "permissions", "api", "port"),
                        "host_key": ("server", "permissions", "api", "bindHost"), "movable": True})
    pdir = os.path.join(d, "plugins", "config")
    try:
        names = sorted(os.listdir(pdir))
    except OSError:
        names = []
    for fn in names:
        if not fn.lower().endswith(".json"):
            continue
        pf = os.path.join(pdir, fn)
        try:
            with open(pf, encoding="utf-8") as f:
                pj = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(pj, dict) and "port" in pj:
            bridge = fn.lower() == "abm-bridge.json"
            out.append({"kind": "bridge" if bridge else "plugin:" + fn, "port": _port_int(pj.get("port")),
                        "enabled": pj.get("enabled", True) is not False, "host": pj.get("bindHost"), "file": pf,
                        "key": ("port",), "host_key": ("bindHost",) if "bindHost" in pj else None, "movable": bridge})
    vp = _port_int(inst.get("viewer_port"))
    if vp:
        out.append({"kind": "viewer-override", "port": vp, "enabled": True, "host": None, "file": None, "key": None,
                    "host_key": None, "movable": False})
    return out


def port_claims(cfg, exclude=None, enabled_only=False):
    """{port: [(bot, kind)]} across all instances (running or not)."""
    claims = {}
    for inst in cfg.get("instances", []):
        if exclude and inst.get("name") == exclude:
            continue
        for s in _bot_port_specs(inst):
            if s["port"] and (s["enabled"] or not enabled_only):
                claims.setdefault(s["port"], []).append((inst.get("name"), s["kind"]))
    return claims


def _listeners():
    """{port: {pid}} of everything listening on TCP right now, on any address."""
    import psutil
    out = {}
    for c in psutil.net_connections("tcp"):
        if c.status == psutil.CONN_LISTEN and c.laddr:
            out.setdefault(c.laddr.port, set()).add(c.pid)
    return out


def _win_port_ranges():
    """(dynamic_lo, dynamic_hi, [(ex_lo, ex_hi)]) from netsh, cached for 10 min. Linux: its ephemeral range."""
    now = time.time()
    if _WIN_RANGES.get("t", 0) > now - 600:
        return _WIN_RANGES["v"]
    dyn, excl = (49152, 65535), []
    if IS_WINDOWS:
        try:
            out = subprocess.run(["netsh", "int", "ipv4", "show", "dynamicport", "tcp"], capture_output=True,
                                 text=True, timeout=10).stdout
            nums = [int(x) for x in re.findall(r":\s*(\d+)", out)]
            if len(nums) >= 2:
                dyn = (nums[0], nums[0] + nums[1] - 1)
            out = subprocess.run(["netsh", "int", "ipv4", "show", "excludedportrange", "protocol=tcp"],
                                 capture_output=True, text=True, timeout=10).stdout
            excl = [(int(a), int(b)) for a, b in re.findall(r"^\s*(\d+)\s+(\d+)", out, re.M)]
        except Exception:
            pass
    else:
        try:
            with open("/proc/sys/net/ipv4/ip_local_port_range", encoding="utf-8") as f:
                a, b = f.read().split()[:2]
                dyn = (int(a), int(b))
        except (OSError, ValueError):
            dyn = (32768, 60999)
    _WIN_RANGES.update(t=now, v=(dyn[0], dyn[1], excl))
    return _WIN_RANGES["v"]


def _port_off_limits(port):
    """Why a port must never be handed out ('' when it may be)."""
    lo, hi, excl = _win_port_ranges()
    if port in RESERVED_PORTS:
        return "used by this host's own services"
    if any(a <= port <= b for a, b in excl):
        return "in a Windows excluded port range"
    if lo <= port <= hi:
        return "in the temporary-port range (an outgoing connection can take it while the bot is stopped)"
    return ""


def _can_bind(port):
    for host in ("0.0.0.0", "127.0.0.1"):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if IS_WINDOWS and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s.bind((host, port))
        except OSError:
            return False
        finally:
            s.close()
    return True


def _port_pool(kind):
    if kind == "bind":
        return MC_PORT_RANGE
    if kind in ("viewer", "bridge"):
        return VIEWER_PORT_POOL
    return API_PORT_POOL


def pick_port(cfg, kind, exclude=None, avoid=()):
    """A port of the right pool that no bot is configured for, nothing listens on, isn't off limits and can really be
    bound right now. Viewer/API pools hand out the lowest free port; client ports are random (harder to guess).
    Remembered for 10 minutes so two starts at the same moment never get the same one."""
    with _PORT_LOCK:
        now = time.time()
        for p, t in list(_PORT_RECENT.items()):
            if now - t > 600:
                _PORT_RECENT.pop(p, None)
        taken = set(port_claims(cfg, exclude=exclude)) | set(avoid) | set(_PORT_RECENT)
        listening = _listeners()
        lo, hi = _port_pool(kind)
        cands = list(range(lo, hi + 1))
        if kind == "bind":
            random.shuffle(cands)
        for p in cands:
            if p in taken or p in listening or _port_off_limits(p) or not _can_bind(p):
                continue
            _PORT_RECENT[p] = now
            return p
        raise ValueError(f"no free {kind} port in {lo}-{hi}")


def _local_addresses():
    import psutil
    addrs = {"0.0.0.0", "::", "127.0.0.1", "::1", "localhost", ""}
    for lst in psutil.net_if_addrs().values():
        for a in lst:
            if a.address:
                addrs.add(a.address.split("%")[0])
    return addrs


def _proc_tree(inst):
    import psutil
    try:
        pid = platform_win.win_pid_for(inst) if IS_WINDOWS else None
        if not IS_WINDOWS:
            s = session_name(inst)
            pid = _pane_pid(s) if session_exists(s) else None
        if not pid:
            return set()
        r = psutil.Process(pid)
        return {r.pid} | {c.pid for c in r.children(recursive=True)}
    except Exception:
        return set()


def port_problems(cfg, inst, listening=None, claims=None, local=None):
    """What's wrong with the ports this bot uses: [{kind, port, why, movable, spec}]. Only enabled ports count."""
    import psutil
    listening = _listeners() if listening is None else listening
    claims = port_claims(cfg, exclude=inst.get("name"), enabled_only=True) if claims is None else claims
    local = _local_addresses() if local is None else local
    mine = _proc_tree(inst)
    d = os.path.normcase(os.path.abspath(inst.get("dir") or ""))
    out = []
    for s in _bot_port_specs(inst):
        if not s["enabled"] or s["kind"] == "viewer-override":
            continue
        p = s["port"]
        why = []
        if not p or p < 1024:
            why.append("not a usable port number")
        else:
            others = [f"{n} ({k})" for n, k in claims.get(p, []) if n != inst.get("name")]
            if others:
                why.append("also configured for " + ", ".join(others))
            holders = (listening.get(p) or set()) - mine
            foreign = []
            for pid in holders:
                try:
                    cwd = os.path.normcase(os.path.abspath(psutil.Process(pid).cwd()))
                    if cwd == d or cwd.startswith(d + os.sep):
                        continue                      # this bot's own (leftover) process: not someone else's port
                    foreign.append(f"{psutil.Process(pid).name()} pid {pid}")
                except Exception:
                    foreign.append(f"pid {pid}")
            if foreign:
                why.append("held by " + ", ".join(foreign))
            off = _port_off_limits(p)
            if off and s["kind"] in ("bind", "viewer", "bridge", "api"):
                why.append(off)
        if s.get("host") not in (None,) and str(s["host"]).strip() not in local:
            out.append({"kind": s["kind"], "port": p, "why": f"binds to {s['host']}, an address this machine doesn't have",
                        "movable": s["host_key"] is not None, "spec": s, "fix": "host"})
        if why:
            out.append({"kind": s["kind"], "port": p, "why": "; ".join(why), "movable": s["movable"], "spec": s,
                        "fix": "port"})
    return out


def _json_set(obj, key, val):
    for k in key[:-1]:
        obj = obj.setdefault(k, {})
    obj[key[-1]] = val


def port_repair(cfg, inst, problems=None, log=print):
    """Fix this bot's movable port problems in its config files. The bot must NOT be running (it rewrites its
    config from memory on shutdown). Returns [{kind, old, new, why}] and [{kind, port, why}] left as is."""
    if instance_status(inst) == "running":
        raise ValueError(f"{inst.get('name')} is running — stop it first")
    problems = port_problems(cfg, inst) if problems is None else problems
    changed, left = [], []
    edits = {}                                           # file -> [(key, value)]
    newly = set()
    for pr in problems:
        s = pr["spec"]
        if not pr["movable"]:
            left.append({"kind": pr["kind"], "port": pr["port"], "why": pr["why"]})
            continue
        if pr["fix"] == "host":
            val = "0.0.0.0" if s["kind"] == "bind" else "127.0.0.1"
            edits.setdefault(s["file"], []).append((s["host_key"], val))
            changed.append({"kind": s["kind"], "old": f"{s['host']}:{s['port']}", "new": f"{val}:{s['port']}", "why": pr["why"]})
            continue
        new = pick_port(cfg, s["kind"], exclude=inst.get("name"), avoid=newly)
        newly.add(new)
        edits.setdefault(s["file"], []).append((s["key"], new))
        changed.append({"kind": s["kind"], "old": s["port"], "new": new, "why": pr["why"]})
    for path, kv in edits.items():
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for key, val in kv:
            _json_set(data, key, val)
        bak = path + ".bak-ports"
        if not os.path.exists(bak):
            shutil.copy2(path, bak)
        _atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False))
    for c in changed:
        log(f"[ports] {inst.get('name')}: {c['kind']} {c['old']} -> {c['new']} ({c['why']})")
    for l in left:
        log(f"[ports] {inst.get('name')}: {l['kind']} port {l['port']} left as is ({l['why']}) — fix it by hand")
    return changed, left


def port_audit(cfg):
    """Every instance's port problems (read-only): {name: [{kind, port, why, movable}]}."""
    listening, local = _listeners(), _local_addresses()
    allc = port_claims(cfg, enabled_only=True)
    out = {}
    for inst in cfg.get("instances", []):
        n = inst.get("name")
        claims = {p: [c for c in lst if c[0] != n] for p, lst in allc.items()}
        probs = port_problems(cfg, inst, listening=listening, claims=claims, local=local)
        if probs:
            out[n] = [{k: v for k, v in p.items() if k != "spec"} for p in probs]
    return out


def prestart_ports(inst):
    """Before a start: repair this bot's clashing ports so it can actually bind them. Never blocks the start."""
    path = _MGR_CFG_PATH[0]
    if not path:
        return [], []
    try:
        cfg = load_config(path)
        me = cfg["by_name"].get(inst.get("name")) or inst
        probs = port_problems(cfg, me)
        if not probs:
            return [], []
        changed, left = port_repair(cfg, me, probs)
        if changed:
            try:
                notify_event(cfg, "watchdog", f"🔌 ports fixed: {me.get('name')}",
                             "; ".join(f"{c['kind']} {c['old']} → {c['new']} ({c['why']})" for c in changed),
                             bot=me.get("name"))
            except Exception:
                pass
        return changed, left
    except Exception as e:
        print(f"[ports] {inst.get('name')}: pre-start check skipped ({type(e).__name__}: {e})")
        return [], []


# ---------------------------------------------------------------------------
# 2b2t proxy policy  (prio accounts connect direct, every other 2b2t account goes through a proxy)
# ---------------------------------------------------------------------------
# 2b2t limits how many NON-prio accounts may connect from one IP, which is why the fleet sits behind proxies. A prio
# account isn't limited, so a proxy only adds ping. ZenithProxy/AquariusProxy detect the account's prio status
# themselves (the "Prio Queue Status Detected/Lost" Discord embed) and keep it in config.json -> authentication.prio.
# Every instance whose server is 2b2t (running, autostart or dormant) is held to:
#   * prio      -> proxy OFF. The proxy's host/port/login stay in the config, reserved for the bot.
#   * not prio  -> proxy ON. A bot without a usable proxy (none, or a local 127.0.0.1 one) is given a free proxy
#                  from the Webshare plan the proxy fixer manages.
# A stopped bot is just edited. A running one is stopped -> edited -> started -> reconnected; the one exception is a
# non-prio bot that is connected direct right now and was put there by hand (not by this policy): restarting would
# throw away its queue place, so it switches the moment it disconnects or is next started (start() applies the
# policy before every launch, so nothing can start in breach of it). A running bot's flag must read the same on two
# checks a minute apart, and going direct waits `cooldown_min` after its last switch; going back on a proxy never
# waits (that's the safe direction). Bots on other servers are never touched; names in `exclude` are skipped.
PRIO_DEFAULTS = {"enabled": False, "check_s": 60, "cooldown_min": 15, "exclude": []}
PRIO_HISTORY_MAX = 60
_PRIO_RT = {"last": 0.0, "seen": {}, "last_flip": {}, "last_error": ""}
_MGR_CFG_PATH = [None]                 # set by serve(): lets start() apply the policy/port checks before a launch


def prio_settings(cfg):
    raw = (cfg["raw"].get("settings", {}) or {}).get("prio_direct", {}) or {}
    st = dict(PRIO_DEFAULTS)
    st.update({k: raw[k] for k in PRIO_DEFAULTS if k in raw})
    st["managed"] = raw.get("managed", {}) if isinstance(raw.get("managed"), dict) else {}
    st["history"] = raw.get("history", []) if isinstance(raw.get("history"), list) else []
    return st


def _is_2b2t(address):
    host = str(address or "").strip().lower().rstrip(".").split(":")[0]
    return host == "2b2t.org" or host.endswith(".2b2t.org")


def _proxy_usable(snap):
    host = str((snap or {}).get("host") or "").strip().lower()
    if not host or host in ("localhost", "0.0.0.0", "::1") or host.startswith("127."):
        return False
    return bool(_port_int((snap or {}).get("port")))


def _prio_snapshot(inst):
    """{prio, server, proxy:{...}} from the bot's config, or None if it has no proxy field."""
    text, _ = read_instance_config(inst)
    if not text:
        return None
    data = json.loads(text)
    snap = _proxy_snapshot(inst)
    if snap is None:
        return None
    auth = data.get("authentication") if isinstance(data.get("authentication"), dict) else {}
    client = data.get("client") if isinstance(data.get("client"), dict) else {}
    server = (client.get("server") or {}).get("address") if isinstance(client.get("server"), dict) else None
    return {"prio": auth.get("prio") is True, "server": server, "proxy": snap}


def plan_prio_moves(bots, managed, seen, last_flip, now_mono, cooldown_s, exclude=()):
    """Pure decision step. bots: [{name, running, connected, just_dropped, server, prio, proxy_enabled,
    proxy_usable}] (connected: in a queue or in game right now; just_dropped: it lost its connection moments ago).
    seen: {name: (prio_value, first_seen_mono, count)} — updated in place (a running bot needs two matching reads).
    A running bot that is connected is never restarted for this (it would lose its place): it is switched once it
    disconnects, gets dropped, or is next started — the operator's rule: an IP changes only after a kick.
    Returns {direct, back, assign, pending, wait}: names to switch direct, names to put back on their own proxy,
    names that need a new proxy, and [{name, why}] for the ones left for later."""
    out = {"direct": [], "back": [], "assign": [], "pending": [], "wait": []}
    names = set()
    for b in bots:
        name = b["name"]
        names.add(name)
        prev = seen.get(name)
        seen[name] = (prev[0], prev[1], prev[2] + 1) if prev and prev[0] == b["prio"] else (b["prio"], now_mono, 1)
        if name in exclude or not _is_2b2t(b["server"]):
            continue
        stable = seen[name][2] >= 2 or not b["running"]     # a stopped bot's flag can't change under us
        busy = b["running"] and b.get("connected") and not b.get("just_dropped")
        if b["prio"]:
            if not b["proxy_enabled"]:
                continue
            if not stable:
                out["wait"].append({"name": name, "why": "prio just seen — confirming on the next check"})
            elif b["running"] and now_mono - last_flip.get(name, -1e12) < cooldown_s:
                out["wait"].append({"name": name, "why": "switched recently (cooldown)"})
            elif busy:
                out["pending"].append({"name": name, "to": "direct",
                                       "why": "connected through its proxy right now; goes direct when it next "
                                              "disconnects or starts, so it keeps its place"})
            else:
                out["direct"].append(name)
            continue
        # not prio: must be on a working proxy
        if b["proxy_enabled"] and b["proxy_usable"]:
            continue
        if not stable:
            out["wait"].append({"name": name, "why": "prio loss just seen — confirming on the next check"})
        elif busy:
            out["pending"].append({"name": name, "to": "proxy",
                                   "why": "connected right now; goes through a proxy when it next disconnects or "
                                          "starts, so its queue place isn't lost"})
        else:
            out["back" if b["proxy_usable"] else "assign"].append(name)
    for gone in [n for n in seen if n not in names]:
        seen.pop(gone, None)
    return out


def _prio_persist(cfg_path, managed_set=None, managed_drop=(), events=()):
    fresh = load_config(cfg_path)
    pd = fresh["raw"].setdefault("settings", {}).setdefault("prio_direct", {})
    m = pd.get("managed") if isinstance(pd.get("managed"), dict) else {}
    for k, v in (managed_set or {}).items():
        m[k] = v
    for k in managed_drop:
        m.pop(k, None)
    pd["managed"] = m
    if events:
        hist = pd.get("history") if isinstance(pd.get("history"), list) else []
        hist.extend(events)
        del hist[:-PRIO_HISTORY_MAX]
        pd["history"] = hist
    save_config(fresh)


def _free_webshare_proxies(cfg, fetch=None, list_plans=None):
    """Valid proxies of the fixer's plan (of every active plan when the fixer pools them: mix_plans) that no instance
    holds (enabled or not), best measured route to 2b2t first when route ranking is on (route_rank.order), otherwise
    shuffled. Webshare API: 1-4 calls."""
    return _webshare_pool(cfg, fetch=fetch, list_plans=list_plans)[1]


def _stale_proxy(snap, listing, cfg):
    """True when a bot's stored proxy is on none of the account's active Webshare plans (a cancelled plan's, another
    provider's): turning it back on would hand the bot an IP nobody vouches for — it may refuse the login, or pass
    every check and still cut the connection every few minutes. False when it is listed, and when not every active
    plan can be seen (then it is kept, as before)."""
    try:
        key = (str(snap.get("host")), int(snap.get("port")))
    except (TypeError, ValueError):
        return False
    if route_rank.is_own(cfg, key[0]):
        return False                                     # the operator's own proxy: always "its own" to go back to
    views = []
    if listing and proxyfix_settings(cfg).get("mix_plans"):
        views.append(listing)                            # one pool: every active plan
    cached = list(route_rank._RT.get("listing") or [])   # route ranking's list: every active plan
    if cached:
        views.append(cached)
    if not views:
        return False
    return all(key not in {(str(e.get("host")), _port_int(e.get("port"))) for e in v} for v in views)


def _webshare_pool(cfg, fetch=None, list_plans=None):
    """(the proxies listed: the fixer's plan, or every active plan with mix_plans; the free ones among them, best
    measured route first — see _free_webshare_proxies). Webshare API: 1-4 calls."""
    st = proxyfix_settings(cfg)
    own = route_rank.own_entries(sys.modules[__name__], cfg)     # the operator's own proxies: handed out first
    token = _webshare_token(cfg)
    if not token:
        if own:
            return own, route_rank.order(sys.modules[__name__], cfg, own)
        raise ValueError("no Webshare API token saved — can't give the bot a proxy")
    held, bots = set(), []
    for inst in cfg["instances"]:
        try:
            s = _proxy_snapshot(inst)
        except Exception:
            s = None
        if s and s.get("host"):
            held.add(s["host"])
            bots.append({"host": s["host"]})
    try:
        if st.get("mix_plans"):
            lst, _ = webshare_active_listing(token, fetch=fetch, list_plans=list_plans)
        else:
            plan_id, _ = proxyfix_resolve_plan(cfg, token, st, bots, fetch=fetch, list_plans=list_plans)
            lst = (fetch or webshare_fetch)(token, valid_only=False, plan_id=plan_id)
    except Exception:
        if not own:
            raise
        lst = []                                              # Webshare unavailable: the own pool still works
    free = [e for e in lst if e.get("valid") is not False and e.get("host") not in held and e.get("user")] + own
    return lst + own, route_rank.order(sys.modules[__name__], cfg, free)      # own first; shuffled if ranking is off


def _proxy_change_for(entry, snap):
    ch = {"host": entry["host"], "port": entry["port"], "user": entry.get("user") or "",
          "password": entry.get("password") or "", "enabled": True}
    if entry.get("subtype") == "own":
        ch["ptype"] = entry.get("type") or "SOCKS5"          # own pool (OVH3): SOCKS5 only, whatever the bot had
    elif not (snap or {}).get("has_type"):
        ch["ptype"] = "SOCKS5"
    return ch


def prio_direct_run(cfg, owner, now=None, fetch=None, list_plans=None):
    """One policy check over every instance. Needs the fixer's ownership token (the two never change bots at once)."""
    now = now or time.time()
    st = prio_settings(cfg)
    bots, snaps, problems = [], {}, []
    for inst in cfg["instances"]:
        try:
            s = _prio_snapshot(inst)
            if s is None:
                continue
            running = instance_status(inst) == "running"
            b = {"name": inst["name"], "running": running, "server": s["server"], "prio": s["prio"],
                 "proxy_enabled": s["proxy"].get("enabled") is not False, "proxy_usable": _proxy_usable(s["proxy"])}
            wants_change = (s["prio"] and b["proxy_enabled"]) or \
                           (not s["prio"] and not (b["proxy_enabled"] and b["proxy_usable"]))
            if running and _is_2b2t(s["server"]) and wants_change:
                b["connected"] = bot_connected_now(inst)
                b["just_dropped"] = bool(b["connected"]) and route_rank.just_disconnected(sys.modules[__name__], inst)
        except Exception as e:
            problems.append({"name": inst["name"], "error": f"{type(e).__name__}: {e}"})
            continue
        snaps[inst["name"]] = s
        bots.append(b)
    plan = plan_prio_moves(bots, st["managed"], _PRIO_RT["seen"], _PRIO_RT["last_flip"], time.monotonic(),
                           int(st["cooldown_min"]) * 60, exclude=set(st["exclude"] or []))
    free, stale = None, set()
    if plan["assign"] or plan["back"]:
        try:
            listed, free = _webshare_pool(cfg, fetch=fetch, list_plans=list_plans)
        except Exception as e:
            listed, free = None, []
            if plan["assign"]:
                problems.append({"name": ", ".join(plan["assign"]), "error": f"no proxy to give: {e}"})
        # a stored proxy that isn't on the account any more is not "its own" to go back to: a fresh one instead (while
        # there are spare free ones: with none left, going back to the old one beats staying without a proxy)
        spare = len(free or []) - len(plan["assign"])
        for name in list(plan["back"]):
            if listed and _stale_proxy(snaps[name]["proxy"], listed, cfg) and len(stale) < spare:
                plan["back"].remove(name)
                plan["assign"].append(name)
                stale.add(name)
    jobs = [(n, "direct") for n in plan["direct"]] + [(n, "back") for n in plan["back"]] + \
           [(n, "assign") for n in plan["assign"]]
    done, events, add, drop = [], [], {}, []
    for name, what in jobs:
        inst = cfg["by_name"][name]
        snap = snaps[name]["proxy"]
        if what == "direct":
            change = {"enabled": False}
        elif what == "back":
            change = {"enabled": True}
        else:
            if not free:
                events.append({"t": int(now), "name": name, "to": "proxy", "error": "no free Webshare proxy"})
                continue
            change = _proxy_change_for(free.pop(0), snap)          # best route first (see _free_webshare_proxies)
        row = {"t": int(now), "name": name, "to": "direct" if what == "direct" else "proxy",
               "proxy": f"{change.get('host', snap.get('host'))}:{change.get('port', snap.get('port'))}",
               "new_proxy": what == "assign"}
        if name in stale:
            row["old_proxy"] = f"{snap.get('host')}:{snap.get('port')}"
            row["why"] = "its old proxy is not on the Webshare account any more"
        try:
            outcome, restarted, note = _pf_apply(cfg, inst, snap, change, True, owner)
        except _ProxyfixTakenOver:
            raise
        except Exception as e:
            outcome, restarted, note = "skipped", False, f"{type(e).__name__}: {e}"
        row["restarted"] = restarted
        if outcome != "changed":
            row["error"] = note or outcome
            events.append(row)
            continue
        _PRIO_RT["last_flip"][name] = time.monotonic()
        _PRIO_RT["seen"].pop(name, None)
        if what == "direct":
            add[name] = {"since": int(now), "proxy": row["proxy"]}
        else:
            drop.append(name)
            _PROXYFIX_RT["last_sweep"] = 0.0          # have the proxy fixer vouch for the proxy soon
        events.append(row)
        done.append(row)
    # adopt prio bots that were already direct, so a later prio loss puts them on a proxy at once
    for b in bots:
        if (b["prio"] and not b["proxy_enabled"] and _is_2b2t(b["server"]) and b["name"] not in st["managed"]
                and b["name"] not in add and b["name"] not in set(st["exclude"] or [])):
            add[b["name"]] = {"since": int(now), "proxy": f"{snaps[b['name']]['proxy'].get('host')}:"
                                                          f"{snaps[b['name']]['proxy'].get('port')}", "adopted": True}
    if add or drop or events:
        _prio_persist(cfg["path"], add, drop, events)
    for row in done:
        try:
            if row["to"] == "direct":
                notify_event(cfg, "watchdog", f"⭐ prio: {row['name']} now connects direct",
                             f"{row['name']} has priority queue — proxy {row['proxy']} turned off (kept reserved)"
                             + (", restarted" if row["restarted"] else ""), bot=row["name"])
            else:
                notify_event(cfg, "watchdog", f"🛡 {row['name']} now goes through a proxy",
                             f"{row['name']} has no priority queue — {'new ' if row['new_proxy'] else ''}proxy "
                             f"{row['proxy']} turned on" + (", restarted" if row["restarted"] else ""), bot=row["name"])
        except Exception as e:
            print(f"[prio] notify failed: {e}")
    return {"moved": done, "failed": [e for e in events if e.get("error")], "wait": plan["wait"],
            "pending": plan["pending"], "problems": problems}


def prio_policy_prestart(inst):
    """Before a start: make the bot's config obey the policy, so it never launches in breach of it (this is also
    how a 'pending' bot gets switched). The bot is stopped here, so a plain config edit is safe. Never blocks."""
    path = _MGR_CFG_PATH[0]
    if not path:
        return None
    try:
        cfg = load_config(path)
        st = prio_settings(cfg)
        name = inst.get("name")
        me = cfg["by_name"].get(name)
        if not st["enabled"] or not me or name in set(st["exclude"] or []) or instance_status(me) == "running":
            return None
        s = _prio_snapshot(me)
        if s is None or not _is_2b2t(s["server"]):
            return None
        snap, on = s["proxy"], s["proxy"].get("enabled") is not False
        now = int(time.time())
        if s["prio"] and on:
            set_proxy(me, enabled=False)
            _prio_persist(path, {name: {"since": now, "proxy": f"{snap.get('host')}:{snap.get('port')}"}}, (),
                          [{"t": now, "name": name, "to": "direct", "proxy": f"{snap.get('host')}:{snap.get('port')}",
                            "at_start": True}])
            return "direct"
        if not s["prio"] and not (on and _proxy_usable(snap)):
            fresh = None
            if _proxy_usable(snap):
                try:                             # its stored proxy isn't on the account any more: a fresh one
                    listed, free = _webshare_pool(cfg)
                    fresh = free[0] if free and _stale_proxy(snap, listed, cfg) else None
                except Exception:
                    fresh = None
            if fresh is not None:
                ch = _proxy_change_for(fresh, snap)
                set_proxy(me, **ch)
                where = f"{ch['host']}:{ch['port']}"
            elif _proxy_usable(snap):
                set_proxy(me, enabled=True)
                where = f"{snap.get('host')}:{snap.get('port')}"
            else:
                free = _free_webshare_proxies(cfg)
                if not free:
                    print(f"[prio] {name}: needs a proxy but none is free — starting it as configured")
                    return None
                ch = _proxy_change_for(free[0], snap)
                set_proxy(me, **ch)
                where = f"{ch['host']}:{ch['port']}"
            row = {"t": now, "name": name, "to": "proxy", "proxy": where, "at_start": True}
            if fresh is not None:
                row.update(old_proxy=f"{snap.get('host')}:{snap.get('port')}",
                           why="its old proxy is not on the Webshare account any more")
            _prio_persist(path, None, (name,), [row])
            _PROXYFIX_RT["last_sweep"] = 0.0
            return "proxy"
        return None
    except Exception as e:
        print(f"[prio] {inst.get('name')}: pre-start policy skipped ({type(e).__name__}: {e})")
        return None


def prio_direct_tick(cfg_path):
    """From proxyfix_tick (every ~30 s): a local check every `check_s`, only while the policy is on."""
    rt = _PRIO_RT
    cfg = load_config(cfg_path)
    st = prio_settings(cfg)
    if not st["enabled"]:
        return
    mono = time.monotonic()
    if mono - rt["last"] < max(30, int(st["check_s"])):
        return
    owner = _pf_claim()
    if owner is None:
        return                                   # a fixer pass is changing bots right now; check next tick
    rt["last"] = mono
    try:
        res = prio_direct_run(cfg, owner)
        rt["last_error"] = ""
        rt["last_result"] = {k: res[k] for k in ("wait", "pending", "problems")}
        for r in res["moved"]:
            print(f"[prio] {r['name']} → {r['to']}" + (" (restarted)" if r["restarted"] else ""))
    except _ProxyfixTakenOver:
        pass
    except Exception as e:
        rt["last_error"] = f"{type(e).__name__}: {e}"
        print(f"[prio] check failed: {rt['last_error']}")
    finally:
        _pf_release(owner)


def prio_status(cfg):
    st = prio_settings(cfg)
    lr = _PRIO_RT.get("last_result") or {}
    return {"enabled": st["enabled"], "managed": st["managed"], "history": st["history"][-8:][::-1],
            "wait": lr.get("wait", []), "pending": lr.get("pending", []), "warn": [],
            "problems": lr.get("problems", []), "last_error": _PRIO_RT["last_error"]}


def prio_configure(cfg, enabled=None, exclude=None):
    pd = cfg["raw"].setdefault("settings", {}).setdefault("prio_direct", {})
    if enabled is not None:
        pd["enabled"] = bool(enabled)
        _PRIO_RT["last"] = 0.0
    if exclude is not None:
        if not isinstance(exclude, list):
            raise ValueError("exclude must be a list of bot names")
        pd["exclude"] = [str(x) for x in exclude]
    save_config(cfg)
    return prio_status(cfg)


def proxyfix_configure(cfg, **kw):
    """Persist proxy-fixer settings (only known keys; values validated)."""
    pa = cfg["raw"].setdefault("settings", {}).setdefault("proxy_autofix", {})
    for k, v in kw.items():
        if k not in PROXYFIX_DEFAULTS or v is None:
            continue
        if k in ("enabled", "restart", "mix_plans"):
            v = bool(v)
        elif k in ("sweep_min", "scan_min", "evidence_cooldown_min", "bot_cooldown_min", "max_per_run"):
            v = int(v)
            if v < 1:
                raise ValueError(f"{k} must be at least 1")
            if k == "sweep_min" and v < 10:
                raise ValueError("sweep_min below 10 minutes would waste API calls; use 10 or more")
        elif k == "plan_id":
            v = int(v) if str(v).strip() else None
        elif k == "auth" and v not in ("ip", "userpass"):
            raise ValueError("auth must be 'ip' or 'userpass'")
        pa[k] = v
    save_config(cfg)
    if kw.get("enabled"):                      # run the first sweep right away
        _PROXYFIX_RT["last_sweep"] = 0.0
    return proxyfix_status(cfg)


# ---------------------------------------------------------------------------
# manager self-update  (git pull in place + restart — no full reinstall)
# ---------------------------------------------------------------------------

MANAGER_DIR = os.path.dirname(os.path.abspath(__file__))
SERVICE_NAME = "aquarius-bot-manager.service"
UPDATE_TIMER = "aquarius-bot-manager-update.timer"


def _git(args, cwd=MANAGER_DIR, timeout=60):
    return subprocess.run(["git", "-C", cwd] + args, capture_output=True, text=True, timeout=timeout)


def self_update(do_restart=True, service=SERVICE_NAME):
    """Update the manager in place: `git pull --ff-only` in MANAGER_DIR, then restart the
    web-UI service so the new code loads. Returns a dict describing what happened.

    Fast-forward only, so it never rewrites history or clobbers local edits; instances.json
    is gitignored, so config is untouched. Raises ValueError if the dir isn't a git clone
    or the pull can't fast-forward (e.g. local commits) — those need manual attention."""
    if not os.path.isdir(os.path.join(MANAGER_DIR, ".git")):
        raise ValueError(f"{MANAGER_DIR} is not a git checkout — was the manager installed "
                         "from the installer/clone? (manual installs can't self-update)")
    before = _git(["rev-parse", "--short", "HEAD"])
    old = before.stdout.strip() if before.returncode == 0 else "?"
    _git(["fetch", "--quiet"])
    pull = _git(["pull", "--ff-only"])
    after = _git(["rev-parse", "--short", "HEAD"])
    new = after.stdout.strip() if after.returncode == 0 else "?"
    if pull.returncode != 0:
        raise ValueError("git pull failed (not a fast-forward?): "
                         + (pull.stderr.strip() or pull.stdout.strip()))
    out = {"old": old, "new": new, "updated": old != new,
           "message": pull.stdout.strip() or pull.stderr.strip()}
    if do_restart:
        # Restart the service so the new manager.py loads — but only AFTER this
        # response has had a chance to flush. A synchronous `systemctl restart`
        # SIGTERMs us mid-request, so the caller (or a controller proxying to us)
        # gets a dropped connection / HTML error page instead of this JSON — that
        # was the "Unexpected token '<'" the update button showed. Detach a tiny
        # helper (its own session, so it survives our SIGTERM under KillMode=process)
        # that waits a beat, then runs the restart.
        #
        # That detach means we can never confirm the restart itself actually landed —
        # it deliberately outlives this request. But we CAN check passwordless sudo
        # works *before* claiming "restarted: true": without it, this silently pulls
        # the new code, reports success, and leaves the old process running forever.
        preflight = subprocess.run(["sudo", "-n", "true"], capture_output=True, text=True, timeout=5)
        if preflight.returncode != 0:
            out["restarted"] = False
            out["restart_error"] = ("passwordless sudo isn't available for this user — code was pulled "
                                     "but the running process wasn't reloaded; restart it manually "
                                     f"(sudo systemctl restart {service})")
        else:
            try:
                subprocess.Popen(
                    ["sh", "-c", "sleep 1.5; sudo -n systemctl restart \"$1\"", "sh", service],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL, start_new_session=True)
                out["restarted"] = True
            except Exception as e:  # noqa: BLE001 — report, don't crash the update
                out["restarted"] = False
                out["restart_error"] = str(e)
    return out


def autoupdate_status():
    """Whether the periodic self-update systemd timer is installed + enabled.
    Degrades to disabled/unavailable where systemd isn't present (non-Linux dev)."""
    try:
        r = subprocess.run(["systemctl", "is-enabled", UPDATE_TIMER],
                           capture_output=True, text=True)
    except (FileNotFoundError, OSError):
        return {"enabled": False, "state": "unavailable"}
    state = r.stdout.strip() or r.stderr.strip()
    return {"enabled": r.returncode == 0 and state == "enabled", "state": state}


# cache so the dashboard's "update available?" check doesn't hit the git remote on every
# settings load — a quiet fetch happens at most once per _UPDATE_TTL seconds.
_UPDATE_TTL = 600
_UPDATE_CHECK = {"ts": 0.0, "data": None}


def update_available(force=False):
    """Best-effort 'is the manager behind its upstream branch?' check. Does a quiet
    `git fetch` (cached for _UPDATE_TTL s) and counts commits HEAD..@{u} WITHOUT pulling,
    so it never changes the working tree. Never raises — returns
    {available, behind, current, latest, state}."""
    now = time.time()
    cached = _UPDATE_CHECK["data"]
    if not force and cached is not None and now - _UPDATE_CHECK["ts"] < _UPDATE_TTL:
        return cached
    data = {"available": False, "behind": 0, "current": "?", "latest": "?", "state": "ok"}
    try:
        if not os.path.isdir(os.path.join(MANAGER_DIR, ".git")):
            data["state"] = "no-git"
        else:
            cur = _git(["rev-parse", "--short", "HEAD"])
            if cur.returncode == 0:
                data["current"] = cur.stdout.strip()
            f = _git(["fetch", "--quiet"], timeout=30)
            if f.returncode != 0:
                data["state"] = "fetch-failed"
            else:
                up = _git(["rev-parse", "--short", "@{u}"])
                if up.returncode != 0:
                    data["state"] = "no-upstream"
                else:
                    data["latest"] = up.stdout.strip()
                    cnt = _git(["rev-list", "--count", "HEAD..@{u}"])
                    n = cnt.stdout.strip()
                    if cnt.returncode == 0 and n.isdigit():
                        data["behind"] = int(n)
                        data["available"] = int(n) > 0
    except Exception as e:
        data["state"] = "error"
        data["error"] = str(e)
    _UPDATE_CHECK["ts"] = now
    _UPDATE_CHECK["data"] = data
    return data


def autoupdate_set(enable, schedule="daily"):
    """Install+enable (or disable) the periodic self-update systemd timer.

    Writes a oneshot service that runs `abm selfupdate` and a timer firing on `schedule`
    (a systemd OnCalendar value, default 'daily'). Needs sudo. Returns a status dict."""
    abm = os.path.join(MANAGER_DIR, "abm")
    svc = "aquarius-bot-manager-update.service"
    if enable:
        svc_unit = (
            "[Unit]\n"
            "Description=Aquarius Bot Manager self-update (git pull + restart)\n"
            "After=network-online.target\n"
            "Wants=network-online.target\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"User={os.environ.get('USER') or 'ubuntu'}\n"
            f"ExecStart={abm} selfupdate\n"
        )
        timer_unit = (
            "[Unit]\n"
            "Description=Run Aquarius Bot Manager self-update on a schedule\n\n"
            "[Timer]\n"
            f"OnCalendar={schedule}\n"
            "Persistent=true\n"
            "RandomizedDelaySec=300\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )
        for name, body in ((svc, svc_unit), (UPDATE_TIMER, timer_unit)):
            w = subprocess.run(["sudo", "-n", "tee", f"/etc/systemd/system/{name}"],
                               input=body, capture_output=True, text=True)
            if w.returncode != 0:
                raise ValueError(f"could not write {name}: {w.stderr.strip()} "
                                 "(needs passwordless sudo)")
        subprocess.run(["sudo", "-n", "systemctl", "daemon-reload"], capture_output=True, text=True)
        r = subprocess.run(["sudo", "-n", "systemctl", "enable", "--now", UPDATE_TIMER],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise ValueError(f"could not enable {UPDATE_TIMER}: {r.stderr.strip()}")
    else:
        subprocess.run(["sudo", "-n", "systemctl", "disable", "--now", UPDATE_TIMER],
                       capture_output=True, text=True)
    return {**autoupdate_status(), "schedule": schedule if enable else None}


# ---------------------------------------------------------------------------
# per-instance resource limits  (enforced via systemd-run --user --scope cgroups)
# ---------------------------------------------------------------------------

_MEM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT])?\s*$", re.I)
_MEM_MULT = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
_CGROUP_OK = None   # cached result of the capability probe


def parse_mem_to_bytes(s):
    """'2G' / '512M' / 1073741824 -> bytes (int), or None if unparseable."""
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)):
        return int(s)
    m = _MEM_RE.match(str(s))
    if not m:
        return None
    return int(float(m.group(1)) * _MEM_MULT[(m.group(2) or "").upper()])


def _mem_high(memstr):
    """Soft throttle a touch below the hard cap (systemd accepts a raw byte count)."""
    b = parse_mem_to_bytes(memstr)
    return str(int(b * 0.9)) if b else None


def _clean_limits(raw):
    """Validate a {memory, cpu} dict -> normalized dict (drops empty); raises on bad input."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    mem = raw.get("memory")
    if mem not in (None, "", 0):
        if parse_mem_to_bytes(mem) is None:
            raise ValueError("memory must look like 512M, 2G, or a byte count")
        out["memory"] = str(mem).strip()
    cpu = raw.get("cpu")
    if cpu not in (None, "", 0, "0"):
        try:
            c = int(cpu)
        except (TypeError, ValueError):
            raise ValueError("cpu must be a number (percent of one core)")
        if c > 0:
            out["cpu"] = c
    return out


def limits_view(inst):
    """API shape for an instance's limits: {memory, memory_bytes, cpu} (only set fields)."""
    lim = inst.get("limits") or {}
    out = {}
    if lim.get("memory"):
        out["memory"] = lim["memory"]
        out["memory_bytes"] = parse_mem_to_bytes(lim["memory"])
    if lim.get("cpu"):
        out["cpu"] = lim["cpu"]
    return out


def set_limits(cfg, name, memory=None, cpu=None):
    """Set/clear an instance's resource caps. memory/cpu == None leaves that field
    unchanged; "" (or 0 for cpu) clears it. Returns the resulting limits dict."""
    inst = cfg["by_name"].get(name)
    if not inst:
        raise ValueError(f"no such instance: {name}")
    cur = dict(inst.get("limits") or {})
    if memory is not None:
        if str(memory).strip() == "":
            cur.pop("memory", None)
        elif parse_mem_to_bytes(memory) is None:
            raise ValueError("memory must look like 512M, 2G, or a byte count")
        else:
            cur["memory"] = str(memory).strip()
    if cpu is not None:
        if cpu in ("", 0, "0"):
            cur.pop("cpu", None)
        else:
            try:
                c = int(cpu)
            except (TypeError, ValueError):
                raise ValueError("cpu must be a number (percent of one core)")
            cur["cpu"] = c if c > 0 else cur.pop("cpu", None)
            if not c > 0:
                cur.pop("cpu", None)
    if cur:
        inst["limits"] = cur
    else:
        inst.pop("limits", None)
    save_config(cfg)
    return inst.get("limits") or {}


def set_env(cfg, name, key, value=None, clear_all=False):
    """Set/clear one environment variable override for an instance's launch
    (Windows only: see platform_win._merged_env, which replaces the implicit
    .bashrc-sourcing env Linux's bash -lc login shell relies on). value=None
    deletes that one key; clear_all=True drops every override. Returns the
    resulting env dict."""
    inst = cfg["by_name"].get(name)
    if not inst:
        raise ValueError(f"no such instance: {name}")
    cur = dict(inst.get("env") or {})
    if clear_all:
        cur = {}
    elif key is not None:
        key = str(key).strip()
        if not key:
            raise ValueError("env key is required")
        if value is None:
            cur.pop(key, None)
        else:
            cur[key] = str(value)
    if cur:
        inst["env"] = cur
    else:
        inst.pop("env", None)
    save_config(cfg)
    return inst.get("env") or {}


def _supports_cgroup_limits():
    """True if resource limits can be enforced on this host: cgroups via
    systemd-run on Linux (cached probe), or Windows Job Objects (always
    available) on Windows. Note: on Windows this governs the memory cap only
    — see platform_win._win_launch_command for the CPU-limit degrade note."""
    if IS_WINDOWS:
        return platform_win.job_objects_supported()
    global _CGROUP_OK
    if _CGROUP_OK is None:
        try:
            r = subprocess.run(
                ["systemd-run", "--user", "--scope", "--quiet", "--collect", "true"],
                capture_output=True, text=True, timeout=8)
            _CGROUP_OK = (r.returncode == 0)
        except (FileNotFoundError, OSError, subprocess.SubprocessError):
            _CGROUP_OK = False
    return _CGROUP_OK


def _launch_command(inst):
    """Shell string for the tmux pane. With resource limits (and cgroup support) the
    launch is wrapped in a transient systemd user scope; otherwise it's the bare command
    (byte-identical to the historical behavior). Returns (outer_cmd, note)."""
    launch = inst["launch_cmd"]
    lim = _clean_limits(inst.get("limits"))
    if not lim:
        return f"exec {launch}", ""
    if not _supports_cgroup_limits():
        return f"exec {launch}", " (limits not enforced — see README)"
    props = []
    if lim.get("memory"):
        props += ["-p", f"MemoryMax={lim['memory']}"]
        hi = _mem_high(lim["memory"])
        if hi:
            props += ["-p", f"MemoryHigh={hi}"]
    if lim.get("cpu"):
        props += ["-p", f"CPUQuota={int(lim['cpu'])}%"]
    quoted = " ".join(shlex.quote(x) for x in props)
    inner = shlex.quote("exec " + launch)
    return (f"exec systemd-run --user --scope --quiet --collect {quoted} bash -lc {inner}", "")


# ---------------------------------------------------------------------------
# file manager  (jailed to an allowlist of roots; realpath + symlink-escape guards)
# ---------------------------------------------------------------------------

_FS_MAX_READ = 1024 * 1024            # 1 MB editable-file ceiling
_FS_MAX_UPLOAD = 2 * 1024 * 1024 * 1024   # 2 GB per-file upload ceiling (note: a cross-box
                                          # upload buffers in the controller's RAM en route)


def _base_dir(cfg):
    """Best guess at where proxies live: settings.base_dir, else the common parent
    of instance dirs, else the manager dir. Also used as the default deploy target."""
    s = cfg["raw"].get("settings", {}).get("base_dir")
    if s:
        return os.path.abspath(os.path.expanduser(s))
    dirs = [os.path.abspath(i["dir"]) for i in cfg["instances"] if i.get("dir")]
    if len(dirs) >= 2:
        try:
            return os.path.commonpath(dirs)
        except ValueError:
            pass
    if dirs:
        return os.path.dirname(dirs[0])
    return SCRIPT_DIR


def file_roots(cfg):
    """Allowlist of directories the file manager may touch (realpath'd, existing)."""
    roots = cfg["raw"].get("settings", {}).get("file_roots")
    cand = ([os.path.abspath(os.path.expanduser(r)) for r in roots if r]
            if isinstance(roots, list) and roots else [_base_dir(cfg), SCRIPT_DIR])
    out, seen = [], set()
    for r in cand:
        try:
            rr = os.path.realpath(r)
        except OSError:
            continue
        if rr not in seen and os.path.isdir(rr):
            seen.add(rr)
            out.append(rr)
    return out or [os.path.realpath(SCRIPT_DIR)]


def _resolve_in_roots(path, roots):
    """Realpath `path` and assert it sits inside one of `roots` (blocks .. and symlink
    escapes). Returns the resolved absolute path; raises ValueError otherwise."""
    if not path:
        raise ValueError("path required")
    rp = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    for root in roots:
        rr = os.path.realpath(root)
        if rp == rr or rp.startswith(rr + os.sep):
            return rp
    raise ValueError("path is outside the allowed roots")


def _safe_name(name):
    name = (name or "").strip()
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise ValueError("invalid name")
    return name


def _is_root(p, roots):
    real = {os.path.realpath(r) for r in roots}
    return os.path.realpath(p) in real


def fs_list(cfg, path):
    roots = file_roots(cfg)
    p = _resolve_in_roots(path, roots) if path else roots[0]
    if not os.path.isdir(p):
        raise ValueError("not a directory")
    entries = []
    for name in os.listdir(p):
        full = os.path.join(p, name)
        try:
            is_dir = os.path.isdir(full)
            st = os.stat(full)
            entries.append({"name": name, "path": full, "type": "dir" if is_dir else "file",
                            "size": None if is_dir else st.st_size, "mtime": int(st.st_mtime)})
        except OSError:
            continue
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    parent = None
    if not _is_root(p, roots):
        try:
            parent = _resolve_in_roots(os.path.dirname(p), roots)
        except ValueError:
            parent = None
    return {"path": p, "parent": parent, "entries": entries, "roots": roots}


def fs_read(cfg, path):
    p = _resolve_in_roots(path, file_roots(cfg))
    if not os.path.isfile(p):
        raise ValueError("not a file")
    size = os.path.getsize(p)
    if size > _FS_MAX_READ:
        raise ValueError(f"file too large to edit ({size // 1024} KB; limit {_FS_MAX_READ // 1024} KB)")
    with open(p, "rb") as f:
        raw = f.read()
    if b"\x00" in raw:
        raise ValueError("binary file — not editable here")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("not a UTF-8 text file — not editable here")
    return {"path": p, "content": text, "size": size}


def fs_write(cfg, path, content):
    roots = file_roots(cfg)
    p = _resolve_in_roots(path, roots)
    _resolve_in_roots(os.path.dirname(p), roots)     # parent must be inside roots too
    if os.path.isdir(p):
        raise ValueError("path is a directory")
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(content if content is not None else "")
    return {"path": p, "size": os.path.getsize(p)}


def fs_mkdir(cfg, parent, name, is_file=False):
    roots = file_roots(cfg)
    base = _resolve_in_roots(parent, roots)
    if not os.path.isdir(base):
        raise ValueError("parent is not a directory")
    target = os.path.join(base, _safe_name(name))
    _resolve_in_roots(target, roots)
    if os.path.exists(target):
        raise ValueError("already exists")
    if is_file:
        open(target, "w", encoding="utf-8").close()
    else:
        os.makedirs(target)
    return {"path": target}


def fs_rename(cfg, path, name):
    roots = file_roots(cfg)
    p = _resolve_in_roots(path, roots)
    if _is_root(p, roots):
        raise ValueError("can't rename a root directory")
    target = os.path.join(os.path.dirname(p), _safe_name(name))
    _resolve_in_roots(target, roots)
    if os.path.exists(target):
        raise ValueError("target already exists")
    os.rename(p, target)
    return {"path": target}


def fs_delete(cfg, path, recursive=False):
    roots = file_roots(cfg)
    p = _resolve_in_roots(path, roots)
    if _is_root(p, roots):
        raise ValueError("can't delete a root directory")
    if os.path.isdir(p):
        if recursive:
            shutil.rmtree(p)
        else:
            try:
                os.rmdir(p)
            except OSError:
                raise ValueError("directory not empty (use recursive delete)")
    else:
        os.remove(p)
    return {"deleted": p}


def fs_upload_target(cfg, dirpath, name):
    """Resolve (and create intermediate dirs for) an upload target under `dirpath`.
    `name` may be a nested a/b/c path (folder uploads carry webkitRelativePath); '..'
    segments and absolute names are rejected, and the realpath'd parent is re-checked
    against the roots so a planted symlink can't escape the jail. Returns the abs path."""
    roots = file_roots(cfg)
    base = _resolve_in_roots(dirpath, roots)
    if not os.path.isdir(base):
        raise ValueError("target is not a directory")
    rel = (name or "").replace("\\", "/").strip("/")
    parts = [seg for seg in rel.split("/") if seg and seg != "."]
    if not parts or any(seg == ".." for seg in parts):
        raise ValueError("invalid name")
    target = os.path.join(base, *parts)
    parent = os.path.dirname(target)
    if not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    _resolve_in_roots(parent, roots)            # symlink-escape guard on the real parent
    if os.path.isdir(target):
        raise ValueError("a directory with that name already exists")
    return target


def fs_download(cfg, path):
    """Resolve a file for download. Returns (abs_path, name, cleanup=False)."""
    p = _resolve_in_roots(path, file_roots(cfg))
    if not os.path.isfile(p):
        raise ValueError("not a file")
    return p, os.path.basename(p), False


def fs_zip_dir(cfg, path):
    """Zip a directory (jailed) to a temp file. Returns (tmp_path, download_name,
    cleanup=True) — the caller must delete tmp_path after streaming."""
    p = _resolve_in_roots(path, file_roots(cfg))
    if not os.path.isdir(p):
        raise ValueError("not a directory")
    base = os.path.basename(p.rstrip("/\\")) or "folder"
    fd, tmp = tempfile.mkstemp(suffix=".zip", prefix="abm_dl_")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            wrote = False
            for root, dirs, files in os.walk(p):
                for fn in files:
                    full = os.path.join(root, fn)
                    if os.path.islink(full):
                        continue
                    try:
                        z.write(full, os.path.join(base, os.path.relpath(full, p)))
                        wrote = True
                    except OSError:
                        continue
                # preserve empty directories so the folder structure round-trips
                if not files and not dirs and root != p:
                    z.writestr(os.path.join(base, os.path.relpath(root, p)) + "/", "")
            if not wrote:
                z.writestr(base + "/", "")      # empty folder -> a single dir entry
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return tmp, base + ".zip", True


# ---------------------------------------------------------------------------
# discover
# ---------------------------------------------------------------------------

def guess_launch_cmd(d):
    """Best guess at a launch command for a directory, or None."""
    if not os.path.isdir(d):
        return None
    if IS_WINDOWS:
        # Windows launcher releases (launcher-v3, -windows-python-amd64.zip)
        # ship a self-bootstrapping launch.bat -- it downloads its own
        # Python runtime and installs requirements.txt on first run, no
        # manual setup needed. No "./" prefix (not a Linux-style relative-
        # path convention) and no shell-script candidates, which would
        # never exist in a Windows launcher release.
        if os.path.exists(os.path.join(d, "launch.bat")):
            return "launch.bat"
    else:
        for cand in ("launch", "launch.sh", "start.sh", "run.sh", "start", "run"):
            if os.path.exists(os.path.join(d, cand)):
                return f"./{cand}"
    try:
        jars = [f for f in os.listdir(d) if f.endswith(".jar")]
    except OSError:
        jars = []
    if jars:
        # prefer a jar that looks like AquariusProxy / ZenithProxy
        jars.sort(key=lambda j: (0 if any(k in j.lower() for k in ("aquarius", "zenith")) else 1, j))
        return f"java -jar {jars[0]} nogui"
    return None


def discover(basedir, out_path):
    basedir = os.path.abspath(basedir)
    found = []
    for name in sorted(os.listdir(basedir)):
        d = os.path.join(basedir, name)
        if not os.path.isdir(d):
            continue
        launch = guess_launch_cmd(d)
        if not launch:
            continue
        found.append({
            "name": name,
            "dir": d,
            "launch_cmd": launch,
            "config_file": "config.json",
            "stop_keys": ["C-c"],
            "stop_timeout": 15,
        })
    data = {"instances": found}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"Discovered {len(found)} instance(s) -> {out_path}")
    for i in found:
        print(f"  - {i['name']}  ({i['launch_cmd']})")
    if not found:
        print("Nothing found. Add instances manually to instances.json.")


# ---------------------------------------------------------------------------
# add / delete
# ---------------------------------------------------------------------------

VALID_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
# Friendly display name for a box (controller or node). Kept to a safe charset so it
# can be dropped into HTML/JS without escaping surprises.
BOX_LABEL_RE = re.compile(r"^[A-Za-z0-9 ._-]{1,40}$")


def clean_box_label(label, default=""):
    """Normalize a user-supplied box display name. '' -> default; raises on bad chars."""
    label = (label or "").strip()
    if not label:
        return default
    if not BOX_LABEL_RE.match(label):
        raise ValueError("name may use letters, digits, spaces, '.', '_' and '-' (max 40)")
    return label


def sanitize_name(name):
    """Turn arbitrary user input into a Linux-safe instance/folder name:
    keep letters/digits/._-, collapse any run of other characters into a single
    '-', and trim leading/trailing separators (so we never make a hidden dir or a
    '..' path component). Returns '' if nothing usable remains."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip())
    s = re.sub(r"-{2,}", "-", s).strip("-._")
    return s


def add_instance(cfg, name, directory, launch_cmd=None, config_file=None,
                 stop_keys=None, stop_timeout=None, autostart=False, limits=None):
    """Add a new instance to the config. Returns the new instance dict.
    Raises ValueError on bad input or duplicate name."""
    name = (name or "").strip()
    if not name:
        raise ValueError("name is required")
    if not VALID_NAME.match(name):
        raise ValueError("name may contain only letters, digits, '.', '_' and '-'")
    if name in cfg["by_name"]:
        raise ValueError(f"instance '{name}' already exists")
    directory = (directory or "").strip()
    if not directory:
        raise ValueError("dir is required")
    directory = os.path.abspath(os.path.expanduser(directory))

    inst = {
        "name": name,
        "dir": directory,
        "launch_cmd": (launch_cmd or "./launch.sh").strip() or "./launch.sh",
        "config_file": (config_file or "config.json").strip() or "config.json",
        "stop_keys": stop_keys if stop_keys else ["C-c"],
        "stop_timeout": int(stop_timeout) if stop_timeout else 15,
        "autostart": bool(autostart),
    }
    cl = _clean_limits(limits)
    if cl:
        inst["limits"] = cl
    cfg["raw"].setdefault("instances", []).append(inst)
    cfg["instances"] = cfg["raw"]["instances"]
    cfg["by_name"][name] = inst
    save_config(cfg)
    return inst


def delete_instance(cfg, name, force=False):
    """Remove an instance from the config. Stops it first if running.
    Does NOT touch the instance's files on disk. Returns a status string."""
    inst = cfg["by_name"].get(name)
    if not inst:
        raise ValueError(f"no such instance: {name}")
    st = instance_status(inst)
    if st in ("running", "crashed"):
        if not force:
            raise ValueError(f"instance '{name}' is {st}; stop it first or use force")
        stop(inst)
    cfg["raw"]["instances"] = [i for i in cfg["raw"].get("instances", []) if i.get("name") != name]
    cfg["instances"] = cfg["raw"]["instances"]
    cfg["by_name"].pop(name, None)
    save_config(cfg)
    return f"deleted (was {st})"


def rename_instance(cfg, old, new, move_dir=True):
    """Rename a bot: its instance key, its tmux session (if one exists), and — when it
    isn't running and its folder is the conventional <base>/<name> — its folder on disk.
    A running bot is renamed in place (live tmux session renamed; folder left until it's
    stopped, since the running process holds it). Returns a summary dict."""
    inst = cfg["by_name"].get(old)
    if not inst:
        raise ValueError(f"no such bot: {old}")
    new = sanitize_name(new)
    if not new:
        raise ValueError("a new name is required (letters & digits, e.g. bot1)")
    if new == old:
        return {"ok": True, "name": old, "dir": inst["dir"], "moved_dir": False, "note": "unchanged"}
    if new in cfg["by_name"]:
        raise ValueError(f"a bot named '{new}' already exists")
    status = instance_status(inst)
    old_session = session_name(inst)
    adopted = bool(inst.get("session"))

    moved, note = False, ""
    if move_dir and os.path.basename(os.path.normpath(inst["dir"])) == old:
        if status == "running":
            note = "folder kept (bot is running) — stop it to rename the folder too"
        else:
            new_dir = os.path.join(os.path.dirname(os.path.normpath(inst["dir"])), new)
            if os.path.exists(new_dir):
                raise ValueError(f"target folder already exists: {new_dir}")
            try:
                os.rename(inst["dir"], new_dir)
            except OSError as e:
                raise ValueError(f"couldn't move folder: {e}")
            inst["dir"] = new_dir
            moved = True

    # rename the live/crashed session so the bot stays managed under the new name
    # (adopted instances pin an external session/process by name — leave that alone)
    if not adopted:
        if IS_WINDOWS:
            platform_win.win_rename(old, new)
        elif session_exists(old_session):
            new_session = SESSION_PREFIX + re.sub(r"[^A-Za-z0-9_-]", "_", new)
            tmux("rename-session", "-t", old_session, new_session)

    inst["name"] = new
    cfg["by_name"].pop(old, None)
    cfg["by_name"][new] = inst
    save_config(cfg)
    return {"ok": True, "name": new, "dir": inst["dir"], "moved_dir": moved, "note": note}


def set_autostart(cfg, name, enabled):
    """Toggle whether an instance is launched by `boot`. Returns the new value."""
    inst = cfg["by_name"].get(name)
    if not inst:
        raise ValueError(f"no such instance: {name}")
    inst["autostart"] = bool(enabled)
    save_config(cfg)
    return inst["autostart"]


SETTABLE_FIELDS = ("launch_cmd", "dir", "config_file", "stop_timeout", "platform")


def set_field(cfg, name, field, value):
    """Edit one editable attribute of an instance. Applies to all if name=='all'."""
    if field not in SETTABLE_FIELDS:
        raise ValueError(f"field must be one of: {', '.join(SETTABLE_FIELDS)}")
    targets = cfg["instances"] if name == "all" else (
        [cfg["by_name"][name]] if name in cfg["by_name"] else None)
    if targets is None:
        raise ValueError(f"no such instance: {name}")
    if field == "stop_timeout":
        value = int(value)
    elif field == "dir":
        value = os.path.abspath(os.path.expanduser(str(value)))
    elif field == "platform":
        value = str(value).strip().lower()
        if value not in ("linux", "windows"):
            raise ValueError("platform must be 'linux' or 'windows'")
    else:
        value = str(value)
    for inst in targets:
        inst[field] = value
    save_config(cfg)
    return [(i["name"], i[field]) for i in targets]


def boot(cfg):
    """Start every instance flagged autostart=true. Idempotent (skips running ones).
    Intended to be run once at host boot via a systemd oneshot unit (Linux)
    or inline at the top of `serve`'s startup path (Windows, which has no
    oneshot idiom of its own). A master settings.bots_autostart_enabled
    override (default True) can skip this pass entirely without touching any
    instance's own autostart flag -- e.g. the tray app's "Start bots at
    login" toggle. Returns a dict of name -> result."""
    if not get_settings(cfg).get("bots_autostart_enabled", True):
        return {}
    results = {}
    for inst in cfg["instances"]:
        if not inst.get("autostart"):
            continue
        st = instance_status(inst)
        if st == "running":
            results[inst["name"]] = "already running"
        else:
            results[inst["name"]] = start(inst)
    return results


# ---------------------------------------------------------------------------
# scan / adopt  (detect already-running tmux sessions)
# ---------------------------------------------------------------------------

def _proc_args(pid):
    """Full command line of pid and its immediate children, best-effort."""
    out = []
    try:
        r = subprocess.run(["ps", "-o", "args=", "-p", str(pid)],
                           capture_output=True, text=True)
        if r.stdout.strip():
            out.append(r.stdout.strip())
        r = subprocess.run(["ps", "-o", "args=", "--ppid", str(pid)],
                           capture_output=True, text=True)
        out.extend(l.strip() for l in r.stdout.splitlines() if l.strip())
    except Exception:
        pass
    return " ".join(out)


def list_tmux_sessions():
    """All live tmux sessions with the active pane's path/command/pid."""
    sessions = []
    r = tmux("list-sessions", "-F", "#{session_name}")
    if r.returncode != 0:
        return sessions  # no server / no sessions
    for s in (l for l in r.stdout.splitlines() if l):
        info = tmux("display-message", "-p", "-t", s,
                    "#{pane_current_path}\t#{pane_current_command}\t#{pane_pid}")
        path = cmd = ""
        pid = None
        if info.returncode == 0 and "\t" in info.stdout:
            parts = info.stdout.strip("\n").split("\t")
            path = parts[0] if len(parts) > 0 else ""
            cmd = parts[1] if len(parts) > 1 else ""
            try:
                pid = int(parts[2]) if len(parts) > 2 else None
            except ValueError:
                pid = None
        sessions.append({"session": s, "path": path, "command": cmd, "pid": pid})
    return sessions


def _looks_like_proxy(sess):
    """Heuristic: is this session/process likely an Aquarius/Zenith proxy? -> (bool, reason).
    On Linux, 'command' is just tmux's short pane_current_command, so _proc_args() fills in
    the real argv; on Windows, scan_win() already puts the full cmdline in 'command'."""
    cmd = (sess.get("command") or "").lower()
    path = (sess.get("path") or "")
    args = cmd if IS_WINDOWS else (_proc_args(sess["pid"]).lower() if sess.get("pid") else "")
    if any(k in path.lower() or k in args for k in ("aquarius", "zenith")):
        return True, "aquarius/zenith in path/args"
    if cmd == "java" or " -jar " in args or args.startswith("java"):
        return True, "java process"
    if guess_launch_cmd(path):
        return True, "launcher/jar in dir"
    return False, "no proxy signal"


def managed_sessions(cfg):
    if IS_WINDOWS:
        return {str(i["adopted_pid"]) for i in cfg["instances"] if i.get("adopted_pid")}
    return {session_name(i) for i in cfg["instances"]}


def scan_linux(cfg):
    """Return unmanaged tmux sessions, flagged by likelihood of being a proxy."""
    managed = managed_sessions(cfg)
    out = []
    for s in list_tmux_sessions():
        if s["session"] in managed:
            continue
        likely, reason = _looks_like_proxy(s)
        out.append({
            "session": s["session"],
            "path": s["path"],
            "command": s["command"],
            "likely_proxy": likely,
            "reason": reason,
            "suggested_launch": guess_launch_cmd(s["path"]) or "./launch.sh",
        })
    # likely proxies first
    out.sort(key=lambda x: (not x["likely_proxy"], x["session"]))
    return out


def scan_win(cfg):
    """Return unmanaged java.exe processes (via WMI/psutil), flagged by likelihood
    of being a proxy. 'session' here is just str(pid) -- Windows has no session
    concept, so the PID itself is the adoption handle (see adopt_session_win)."""
    managed = managed_sessions(cfg)
    out = []
    for p in platform_win.list_candidate_processes():
        session = str(p["pid"])
        if session in managed:
            continue
        path = p.get("cwd") or ""
        cmd = p.get("cmdline") or ""
        likely, reason = _looks_like_proxy({"session": session, "path": path,
                                             "command": cmd, "pid": p["pid"]})
        out.append({
            "session": session,
            "path": path,
            "command": cmd,
            "likely_proxy": likely,
            "reason": reason,
            "suggested_launch": guess_launch_cmd(path) or cmd or "java -jar ZenithProxy.jar nogui",
        })
    out.sort(key=lambda x: (not x["likely_proxy"], x["session"]))
    return out


def scan(cfg):
    return scan_win(cfg) if IS_WINDOWS else scan_linux(cfg)


def adopt_session_linux(cfg, session, name, launch_cmd, config_file, stop_keys, stop_timeout, autostart):
    live = {s["session"]: s for s in list_tmux_sessions()}
    if session not in live:
        raise ValueError(f"no live tmux session named '{session}'")
    path = live[session]["path"] or ""
    return {
        "name": name,
        "dir": os.path.abspath(path) if path else "",
        "launch_cmd": (launch_cmd or "").strip() or guess_launch_cmd(path) or "./launch.sh",
        "config_file": (config_file or "config.json").strip() or "config.json",
        "stop_keys": stop_keys if stop_keys else ["C-c"],
        "stop_timeout": int(stop_timeout) if stop_timeout else 15,
        "session": session,
        "autostart": bool(autostart),
    }


def adopt_session_win(cfg, session, name, launch_cmd, config_file, stop_keys, stop_timeout, autostart):
    try:
        pid = int(session)
    except (TypeError, ValueError):
        raise ValueError("session must be a PID on Windows")
    candidates = {str(p["pid"]): p for p in platform_win.list_candidate_processes()}
    live = candidates.get(session)
    if not live:
        raise ValueError(f"no live process with PID {pid}")
    path = live.get("cwd") or ""
    inst = {
        "name": name,
        "dir": os.path.abspath(path) if path else "",
        "launch_cmd": (launch_cmd or "").strip() or live.get("cmdline") or "java -jar ZenithProxy.jar nogui",
        "config_file": (config_file or "config.json").strip() or "config.json",
        # stop_keys/stop_timeout are tmux-console concepts with no meaning for an
        # adopted Windows process (no stdin pipe -- see platform_win.win_stop);
        # kept in the dict only for config-shape consistency with Linux instances.
        "stop_keys": stop_keys if stop_keys else ["C-c"],
        "stop_timeout": int(stop_timeout) if stop_timeout else 15,
        "adopted_pid": pid,
        "autostart": bool(autostart),
    }
    platform_win.adopt(inst, pid)
    return inst


def adopt_session(cfg, session, name=None, launch_cmd=None, config_file=None,
                  stop_keys=None, stop_timeout=None, autostart=False):
    """Adopt an existing, unmanaged process as a managed instance pinned to it
    (an existing tmux session on Linux, a bare PID on Windows -- see
    scan_win/adopt_session_win)."""
    session = (session or "").strip()
    if not session:
        raise ValueError("session is required")
    if session in managed_sessions(cfg):
        raise ValueError(f"session '{session}' is already managed")

    name = (name or session).strip()
    if not VALID_NAME.match(name):
        raise ValueError("name may contain only letters, digits, '.', '_' and '-'")
    if name in cfg["by_name"]:
        raise ValueError(f"instance name '{name}' already exists")

    if IS_WINDOWS:
        inst = adopt_session_win(cfg, session, name, launch_cmd, config_file,
                                  stop_keys, stop_timeout, autostart)
    else:
        inst = adopt_session_linux(cfg, session, name, launch_cmd, config_file,
                                    stop_keys, stop_timeout, autostart)

    cfg["raw"].setdefault("instances", []).append(inst)
    cfg["instances"] = cfg["raw"]["instances"]
    cfg["by_name"][name] = inst
    save_config(cfg)
    return inst


# ---------------------------------------------------------------------------
# proxy deployer  (download a fork's launcher-v3 release, register a new instance)
# ---------------------------------------------------------------------------

DEPLOY_SOURCES = {"aquarius": "aquariusnetwork9/AquariusProxy", "zenith": "rfresh2/ZenithProxy"}
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


class DeployJob:
    """The single in-flight deploy, with captured log for polling (mirrors SystemJob)."""
    def __init__(self):
        import threading
        self.lock = threading.Lock()
        self.name = None
        self.status = "idle"      # idle | running | done | error
        self.lines = []
        self.started = self.finished = None

    def snapshot(self, tail=400):
        with self.lock:
            return {"name": self.name, "status": self.status, "started": self.started,
                    "finished": self.finished, "output": "".join(self.lines[-tail:])}

    def log(self, msg):
        with self.lock:
            self.lines.append(msg if msg.endswith("\n") else msg + "\n")

    def start(self, name, target):
        import threading
        with self.lock:
            if self.status == "running":
                raise ValueError("a deploy is already running")
            self.name, self.status, self.lines = name, "running", []
            self.started, self.finished = time.time(), None
        threading.Thread(target=self._run, args=(target,), daemon=True).start()

    def _run(self, target):
        try:
            target(self.log)
            with self.lock:
                self.status, self.finished = "done", time.time()
        except Exception as e:
            with self.lock:
                self.lines.append(f"\n[error] {e}\n")
                self.status, self.finished = "error", time.time()


DEPLOY_JOB = DeployJob()


# ---------------------------------------------------------------------------
# plugin install ("Add Plugin" console-tab button)
# ---------------------------------------------------------------------------
# Both ZenithProxy and AquariusProxy already ship a native `plugin download <url>`
# console command that downloads straight into plugins/, validates the jar's manifest,
# and safely replaces a same-id plugin - verified identical in both forks' source. So
# ABM does none of that itself; it just sends the command, watches the bot's own console
# reply for its own success/failure embed text, and restarts on success (neither fork
# hot-reloads - a restart is required either way).
#
# Keyed per-instance (not a single global job like DEPLOY_JOB) since installing a
# plugin on one bot must not block installing a different plugin on another bot at the
# same time.
_PLUGIN_JOBS = {}

_PLUGIN_INSTALL_OK = "Plugin Downloaded"
_PLUGIN_INSTALL_FAIL = ("Invalid URL", "Download Failed", "Invalid Plugin Jar")
_PLUGIN_INSTALL_TIMEOUT = 20   # seconds to wait for the bot's own console reply


def install_plugin(cfg_path, name, url):
    """Start a background job: send `plugin download <url>` to the bot's console, poll
    its own log for the command's own success/failure reply, restart only on a detected
    success. Returns immediately; poll the returned job via plugin_install_job(name)."""
    url = (url or "").strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("link must start with http:// or https://")
    if "?" in url:
        path_part = url.split("?", 1)[0]
    else:
        path_part = url
    if not path_part.lower().endswith(".jar"):
        raise ValueError("link must be a direct .jar download link (right-click the "
                          "release asset itself and copy that link - not the repo or "
                          "release page URL)")
    cfg = load_config(cfg_path)
    inst = cfg["by_name"].get(name)
    if not inst:
        raise ValueError("no such instance")

    job = _PLUGIN_JOBS.setdefault(name, DeployJob())

    def target(log):
        log(f"sending: plugin download {url}")
        send_command(inst, f"plugin download {url}")
        log(f"waiting up to {_PLUGIN_INSTALL_TIMEOUT}s for the bot's own console reply…")
        deadline = time.time() + _PLUGIN_INSTALL_TIMEOUT
        seen_upto = len(logs(inst, lines=400))
        while time.time() < deadline:
            time.sleep(1.5)
            tail = logs(inst, lines=400)
            new_text = tail[seen_upto:] if len(tail) >= seen_upto else tail
            seen_upto = len(tail)
            if _PLUGIN_INSTALL_OK in new_text:
                log("✓ bot confirmed the plugin downloaded — restarting to load it")
                restart(inst)
                log("✓ restarted")
                return
            hit = next((f for f in _PLUGIN_INSTALL_FAIL if f in new_text), None)
            if hit:
                log(f"✗ bot reported \"{hit}\" — not restarting")
                raise RuntimeError(f"plugin install failed: {hit}")
        log("⚠ no confirmation seen in the bot's console within "
            f"{_PLUGIN_INSTALL_TIMEOUT}s — check the console tab and restart manually "
            "if the download actually succeeded")

    job.start(name, target)


def plugin_install_job(name):
    job = _PLUGIN_JOBS.get(name)
    return job.snapshot() if job else {"name": name, "status": "idle", "started": None,
                                       "finished": None, "output": ""}


def _resolve_repo(source, owner_repo=None):
    if source in DEPLOY_SOURCES:
        return DEPLOY_SOURCES[source]
    if source == "custom":
        r = (owner_repo or "").strip()
        if not _REPO_RE.match(r):
            raise ValueError("custom source needs an owner/repo like youruser/YourProxyFork")
        return r
    raise ValueError(f"unknown source: {source!r} (use aquarius, zenith, or custom)")


def _detect_platform():
    if IS_WINDOWS:
        return "windows-python", "amd64"
    m = platform.machine().lower()
    arch = "aarch64" if m in ("aarch64", "arm64") else "amd64"
    osname = "alpine" if os.path.exists("/etc/alpine-release") else "linux"
    return osname, arch


def _launcher_asset(repo, osname, arch, log):
    """Find the launcher zip for this platform in <repo>@launcher-v3. Returns (name, url).
    Windows gets its own asset naming (-launcher-windows-python-amd64.zip, a
    self-bootstrapping launch.bat rather than a shell script) with NO
    linux-fallback match -- a Linux launcher silently "succeeding" to
    download on Windows would register a non-functional ./launch.sh
    launch_cmd (confirmed: this was the actual bug before this fix, found
    by inspecting what _launcher_asset's old fallback suffix would have
    matched on this OS)."""
    import urllib.request
    api = f"https://api.github.com/repos/{repo}/releases/tags/launcher-v3"
    log(f"querying {api}")
    req = urllib.request.Request(api, headers={"User-Agent": "aquarius-bot-manager",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    assets = data.get("assets", [])
    suffixes = (f"-launcher-{osname}-{arch}.zip",) if osname == "windows-python" else (
        f"-launcher-{osname}-{arch}.zip", f"-launcher-linux-{arch}.zip")
    for suffix in suffixes:
        for a in assets:
            if a.get("name", "").endswith(suffix):
                return a["name"], a["browser_download_url"]
    have = ", ".join(a.get("name", "?") for a in assets) or "(no assets)"
    raise ValueError(f"no launcher for {osname}-{arch} in {repo}@launcher-v3 (have: {have})")


# ---------------------------------------------------------------------------
# AquariusProxy jar pinning + viewer seeding
#
# The forked launcher inherited ZenithProxy's update host, github.2b2t.vc, which ONLY serves
# rfresh2's own repos (it 500s on aquariusnetwork9/AquariusProxy and everything else). So a freshly
# deployed AquariusProxy bot can't auto-fetch its jar and dies with "AquariusProxy.jar not found".
# We sidestep that by placing the jar ourselves from api.github.com and pinning auto_update off —
# the same setup the live fleet runs. Do NOT point the launcher back at the mirror for our fork.
# ---------------------------------------------------------------------------
AQUARIUS_REPO = "aquariusnetwork9/AquariusProxy"
AQUARIUS_JAVA_CHANNEL = "java.1.21.4"


def _aquarius_latest_jar(log, channel=AQUARIUS_JAVA_CHANNEL):
    """Newest AquariusProxy release on the launcher's `channel`, via api.github.com (the mirror the
    launcher uses won't serve our fork). Returns (version_tag, jar_download_url)."""
    import urllib.request
    api = f"https://api.github.com/repos/{AQUARIUS_REPO}/releases?per_page=40"
    log(f"querying {api}")
    req = urllib.request.Request(api, headers={"User-Agent": "aquarius-bot-manager",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        rels = json.loads(r.read().decode())
    suffix = "+" + channel
    for rel in rels:                              # GitHub returns releases newest-first
        if not (rel.get("tag_name", "") or "").endswith(suffix):
            continue
        for a in rel.get("assets", []):
            if a.get("name") == "AquariusProxy.jar":
                return rel["tag_name"], a["browser_download_url"]
    raise ValueError(f"no AquariusProxy.jar asset for channel '{channel}' on {AQUARIUS_REPO}")


def place_aquarius_jar(directory, log):
    """Download the latest AquariusProxy.jar into <dir>/launcher/ and pin launch_config.json so the
    launcher runs it without hitting the (fork-incompatible) update mirror. Returns the version tag."""
    import urllib.request
    tag, url = _aquarius_latest_jar(log)
    ldir = os.path.join(directory, "launcher")
    os.makedirs(ldir, exist_ok=True)
    dest = os.path.join(ldir, "AquariusProxy.jar")
    log(f"placing AquariusProxy.jar {tag} (launcher mirror can't serve our fork — pinning it instead)…")
    req = urllib.request.Request(url, headers={"User-Agent": "aquarius-bot-manager"})
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=600) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    os.replace(tmp, dest)
    log(f"downloaded AquariusProxy.jar {tag} ({os.path.getsize(dest) // (1024 * 1024)} MB)")
    lc_path = os.path.join(directory, "launch_config.json")
    lc = {}
    if os.path.isfile(lc_path):
        try:
            with open(lc_path, encoding="utf-8") as f:
                lc = json.load(f)
        except (OSError, ValueError):
            lc = {}
    lc.update({"auto_update": False, "auto_update_launcher": False,
               "release_channel": AQUARIUS_JAVA_CHANNEL, "version": tag, "local_version": tag,
               "repo_owner": "aquariusnetwork9", "repo_name": "AquariusProxy"})
    ltmp = lc_path + ".tmp"
    with open(ltmp, "w", encoding="utf-8") as f:
        json.dump(lc, f, indent=2)
    os.replace(ltmp, lc_path)
    log(f"pinned launch_config.json -> {tag} (auto_update off)")
    return tag


MC_PORT_RANGE = (25600, 29999)   # randomized client-connect ports for new bots: clear of the
                                 # viewer range (2998+), the web UI (8765) + node tunnels (8801+),
                                 # and below Linux's ephemeral range (32768+)


def _assigned_mc_ports(cfg):
    """Every client-connect port already spoken for across instances (each bot's config.json
    server.bind.port), so two bots on this box never fight over one."""
    used = set()
    for inst in cfg.get("instances", []):
        path = os.path.join(inst.get("dir") or "", inst.get("config_file") or "config.json")
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            bp = ((data.get("server") or {}).get("bind") or {}).get("port")
            if bp:
                used.add(int(bp))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return used


def _random_free_mc_port(cfg):
    """A random client-connect port for a new bot: not another bot's bind or viewer port and
    nothing already listening on it."""
    return pick_port(cfg, "bind")


def seed_mc_port(directory, cfg, log):
    """Randomize the port the Minecraft client connects to (server.bind.port) in a new bot's
    config.json — the proxy's own default is 25565, so without this every fresh bot on a box
    tries to bind the same port. An already-customized port is kept. Returns the port in effect."""
    path = os.path.join(directory, "config.json")
    data = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
    bind = data.setdefault("server", {}).setdefault("bind", {})
    cur = bind.get("port")
    if isinstance(cur, int) and 1024 <= cur <= 65535 and cur != 25565 \
            and cur not in port_claims(cfg) and not _port_off_limits(cur) and cur not in _listeners():
        log(f"client connect port kept at {cur} (already customized, verified free)")
        return cur
    port = _random_free_mc_port(cfg)
    bind["port"] = port
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)
    log(f"client connect port randomized -> {port} (proxy default 25565 collides between bots)")
    return port


def seed_viewer_config(directory, cfg, log, control=True):
    """Pre-enable the bot's native viewer (live map + control plane) in config.json on a free
    loopback port, so it's online from first boot. Creates a minimal config.json if absent (the
    proxy fills in the rest of its defaults on first load). Returns the chosen port."""
    path = os.path.join(directory, "config.json")
    data = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
    port = _next_free_viewer_port(cfg)
    sv = data.setdefault("server", {}).setdefault("viewer", {})
    sv.update({"enabled": True, "control": bool(control), "port": port, "bindHost": "127.0.0.1"})
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)
    log(f"viewer + control plane enabled on 127.0.0.1:{port} (live map / Mission Control ready)")
    return port


def deploy_proxy(cfg_path, name, directory, source, owner_repo=None, limits=None,
                 autostart=True, viewer=True):
    """Start a background deploy: download the fork's launcher, unzip into `directory`,
    register the instance. Returns immediately; poll DEPLOY_JOB for progress.
    autostart defaults True so a VPS reboot relaunches the bot via the boot unit.
    `name` is sanitized to a Linux-safe form; when `directory` is omitted the bot's
    folder is created automatically as <base>/<name>."""
    name = sanitize_name(name)
    if not name:
        raise ValueError("a name is required (letters & digits, e.g. bot1)")
    cfg = load_config(cfg_path)
    if name in cfg["by_name"]:
        raise ValueError(f"a bot named '{name}' already exists")
    repo = _resolve_repo(source, owner_repo)
    directory = os.path.abspath(os.path.expanduser(
        directory.strip() if directory and directory.strip() else os.path.join(_base_dir(cfg), name)))
    clean_lim = _clean_limits(limits)

    def target(log):
        import urllib.request, zipfile
        osname, arch = _detect_platform()
        log(f"deploying '{name}' from {repo}  ({osname}-{arch})")
        log(f"install dir: {directory}")
        asset, url = _launcher_asset(repo, osname, arch, log)
        os.makedirs(directory, exist_ok=True)
        zpath = os.path.join(directory, asset)
        log(f"downloading {asset} …")
        req = urllib.request.Request(url, headers={"User-Agent": "aquarius-bot-manager"})
        with urllib.request.urlopen(req, timeout=300) as r, open(zpath, "wb") as f:
            shutil.copyfileobj(r, f)
        log(f"downloaded {os.path.getsize(zpath) // 1024} KB; extracting")
        with zipfile.ZipFile(zpath) as z:
            z.extractall(directory)
        os.remove(zpath)
        launch_cmd = guess_launch_cmd(directory) or ("launch.bat" if IS_WINDOWS else "./launch")
        base = launch_cmd[2:] if launch_cmd.startswith("./") else None
        if base and os.path.isfile(os.path.join(directory, base)):
            try:
                os.chmod(os.path.join(directory, base), 0o755)
            except OSError:
                pass
        log(f"launch command: {launch_cmd}")
        fresh = load_config(cfg_path)
        # Randomize the client-connect port up front — the proxy's default 25565 collides as
        # soon as a second bot shares the box (checked against every registered bot's config
        # AND live listeners before assignment).
        try:
            seed_mc_port(directory, fresh, log)
        except Exception as e:
            log(f"[warn] could not randomize the client connect port ({e}); "
                "the bot will bind the proxy default 25565")
        # AquariusProxy's launcher can't auto-fetch our fork (mirror is rfresh2-only), so place the
        # jar + pin the config here; otherwise the bot dies on first start with "jar not found".
        is_aquarius = (repo == DEPLOY_SOURCES["aquarius"])
        if is_aquarius:
            try:
                place_aquarius_jar(directory, log)
            except Exception as e:
                log(f"[warn] could not pre-place the AquariusProxy jar ({e}); "
                    "the bot may fail to start until a jar is placed manually")
            if viewer:
                try:
                    seed_viewer_config(directory, fresh, log)
                except Exception as e:
                    log(f"[warn] could not enable the viewer by default ({e}); "
                        "turn it on later from the Live viewer panel")
        if name in fresh["by_name"]:
            log(f"'{name}' already registered — files are in place, left config as-is")
        else:
            add_instance(fresh, name, directory, launch_cmd=launch_cmd, limits=clean_lim or None,
                         autostart=autostart)
            log(f"registered instance '{name}'"
                + (f" with limits {clean_lim}" if clean_lim else "")
                + (" [autostart on boot]" if autostart else ""))
        if is_aquarius:
            log("✓ deploy complete — jar pinned"
                + (" + viewer/control plane on" if viewer else "")
                + "; start it from the dashboard, then `connect` to log in the account.")
        else:
            log("✓ deploy complete — start it from the dashboard "
                "(the launcher fetches Java + the proxy jar on first run).")

    DEPLOY_JOB.start(name, target)
    return {"ok": True, "name": name, "dir": directory, "repo": repo}


# ---------------------------------------------------------------------------
# in-place fork migration  (ZenithProxy bot -> AquariusProxy, keep config + account)
# ---------------------------------------------------------------------------
# Reuses the deploy launcher-download. The validated recipe (see the migration memo):
# stop -> back up -> repoint launch_config.json (rfresh2/ZenithProxy ->
# aquariusnetwork9/AquariusProxy, keep the valid version) -> SWAP the launch binary for the
# Aquarius launcher (the key gotcha — repointing alone makes rfresh's launcher fall back to the
# old jar) -> start. config.json + mc_auth_cache.json (the account) are kept untouched.
MIGRATE_JOB = DeployJob()      # background run + polled log, same machinery as Deploy


def _premigrate_backups(directory):
    """Existing pre-migration backup subdirs in a bot dir, oldest..newest."""
    try:
        ds = [d for d in os.listdir(directory)
              if d.startswith("premigrate-") and os.path.isdir(os.path.join(directory, d))]
    except OSError:
        return []
    return sorted(ds)


def _find_launch_binary(root):
    """Locate the `launch` executable inside an extracted launcher-v3 tree."""
    for base, _dirs, files in os.walk(root):
        if "launch" in files:
            return os.path.join(base, "launch")
    return None


def migrate_to_aquarius(cfg_path, name):
    """Migrate a ZenithProxy bot to AquariusProxy IN PLACE, keeping config.json + the account
    (mc_auth_cache.json). Background job; poll MIGRATE_JOB."""
    cfg = load_config(cfg_path)
    inst = cfg["by_name"].get(name)
    if not inst:
        raise ValueError("no such bot")
    directory = inst["dir"]
    info = proxy_info(directory) or {}
    if info.get("fork") == "AquariusProxy":
        raise ValueError("this bot is already AquariusProxy")
    if not os.path.isfile(os.path.join(directory, "launch_config.json")):
        raise ValueError("no launch_config.json in the bot dir — can't migrate a hand-rolled launch")

    def target(log):
        import urllib.request, zipfile, tempfile
        lc_path = os.path.join(directory, "launch_config.json")
        log(f"migrating '{name}'  ({info.get('fork') or 'unknown'} {info.get('version') or ''}) -> AquariusProxy")
        log(f"dir: {directory}")
        pdir = os.path.join(directory, "plugins")
        if os.path.isdir(pdir):
            jars = [f for f in os.listdir(pdir) if f.endswith(".jar")]
            if jars:
                log(f"[warn] {len(jars)} external plugin jar(s) will NOT load on AquariusProxy "
                    f"(package rename): {', '.join(jars)}. Several have baked-in Aquarius equivalents.")
        # 1) stop
        log("stopping bot…")
        stop(inst)
        for _ in range(30):
            if instance_status(inst) != "running":
                break
            time.sleep(0.5)
        # 2) back up what migration changes (+ config/account for safety)
        ts = time.strftime("%Y%m%d-%H%M%S")
        bak = os.path.join(directory, "premigrate-" + ts)
        os.makedirs(bak, exist_ok=True)
        backed = []
        for fn in ("config.json", "mc_auth_cache.json", "launch_config.json", "launch"):
            src = os.path.join(directory, fn)
            if os.path.exists(src):
                shutil.copy2(src, os.path.join(bak, fn)); backed.append(fn)
        for fn in os.listdir(directory):                       # the existing ZenithProxy.jar
            if fn.lower().endswith(".jar") and os.path.isfile(os.path.join(directory, fn)):
                shutil.copy2(os.path.join(directory, fn), os.path.join(bak, fn)); backed.append(fn)
        log(f"backed up -> {os.path.basename(bak)}  ({', '.join(backed)})")
        # 3) repoint launch_config.json -> our fork. We pin the jar ourselves in step 5 (place_aquarius_jar
        #    rewrites version + auto_update), because the launcher's update mirror won't serve our fork.
        with open(lc_path, encoding="utf-8") as f:
            lc = json.load(f)
        lc["repo_owner"] = "aquariusnetwork9"
        lc["repo_name"] = "AquariusProxy"
        lc["auto_update_launcher"] = False     # we manage the launcher binary ourselves
        lc["auto_update"] = False              # mirror can't serve our fork — pinned jar instead
        with open(lc_path, "w", encoding="utf-8") as f:
            json.dump(lc, f, indent=2)
        log("repointed launch_config.json -> aquariusnetwork9/AquariusProxy")
        # 4) swap the launcher binary — the key step (repointing alone falls back to the old jar)
        osname, arch = _detect_platform()
        asset, url = _launcher_asset("aquariusnetwork9/AquariusProxy", osname, arch, log)
        tmp = tempfile.mkdtemp(prefix="aqmig-")
        try:
            zp = os.path.join(tmp, asset)
            log(f"downloading Aquarius launcher: {asset} …")
            req = urllib.request.Request(url, headers={"User-Agent": "aquarius-bot-manager"})
            with urllib.request.urlopen(req, timeout=300) as r, open(zp, "wb") as f:
                shutil.copyfileobj(r, f)
            with zipfile.ZipFile(zp) as z:
                z.extractall(tmp)
            newlaunch = _find_launch_binary(tmp)
            if not newlaunch:
                raise ValueError("the Aquarius launcher zip has no 'launch' binary")
            shutil.copy2(newlaunch, os.path.join(directory, "launch"))
            os.chmod(os.path.join(directory, "launch"), 0o755)
            log("swapped the launch binary -> Aquarius launcher")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        # 5) place the AquariusProxy jar + pin (the launcher's update mirror is rfresh2-only, so it
        #    can't fetch our fork — without this the bot dies on first start with "jar not found")
        try:
            place_aquarius_jar(directory, log)
        except Exception as e:
            log(f"[error] could not place the AquariusProxy jar ({e}). The bot won't start until a "
                "jar is in launcher/AquariusProxy.jar — roll back or place it manually.")
        # 6) start
        log("starting bot…")
        start(inst)
        log("✓ migration done — AquariusProxy jar pinned, account + settings kept.")
        log("  Watch the console for 'config.json loaded.' then 'AquariusProxy started!', then run `connect` to log in.")
        log("  If anything's off, use Roll back (restores " + os.path.basename(bak) + ").")

    MIGRATE_JOB.start(name, target)
    return {"ok": True, "name": name, "dir": directory}


def rollback_migration(cfg_path, name):
    """Restore the most recent pre-migration backup (launcher + configs + the ZenithProxy jar) and
    restart on the old fork. Background job; poll MIGRATE_JOB."""
    cfg = load_config(cfg_path)
    inst = cfg["by_name"].get(name)
    if not inst:
        raise ValueError("no such bot")
    directory = inst["dir"]
    baks = _premigrate_backups(directory)
    if not baks:
        raise ValueError("no pre-migration backup found for this bot")
    bak = os.path.join(directory, baks[-1])

    def target(log):
        log(f"rolling '{name}' back from {os.path.basename(bak)}")
        log("stopping bot…")
        stop(inst)
        for _ in range(30):
            if instance_status(inst) != "running":
                break
            time.sleep(0.5)
        # drop the AquariusProxy jar (top-level legacy spot + the launcher/ dir we now pin into)
        for d in (directory, os.path.join(directory, "launcher")):
            if not os.path.isdir(d):
                continue
            for fn in os.listdir(d):
                if fn.lower().endswith(".jar") and "aquarius" in fn.lower():
                    try:
                        os.remove(os.path.join(d, fn)); log(f"removed {os.path.relpath(os.path.join(d, fn), directory)}")
                    except OSError:
                        pass
        for fn in os.listdir(bak):
            shutil.copy2(os.path.join(bak, fn), os.path.join(directory, fn))
        lpath = os.path.join(directory, "launch")
        if os.path.exists(lpath):
            os.chmod(lpath, 0o755)
        log(f"restored {', '.join(sorted(os.listdir(bak)))}")
        log("starting bot…")
        start(inst)
        log("✓ rolled back — the original launcher + jar are restored; watch the console.")

    MIGRATE_JOB.start(name, target)
    return {"ok": True, "name": name, "restored_from": os.path.basename(bak)}


# ---------------------------------------------------------------------------
# re-run a bot's first-run setup wizard  (fast synchronous op — no download involved,
# unlike migrate, so no background job/log needed)
# ---------------------------------------------------------------------------

def _preinstall_backups(directory):
    """Existing pre-reinstall backup subdirs in a bot dir, oldest..newest."""
    try:
        ds = [d for d in os.listdir(directory)
              if d.startswith("preinstall-") and os.path.isdir(os.path.join(directory, d))]
    except OSError:
        return []
    return sorted(ds)


def reinstall_instance(inst):
    """Back up config.json (timestamped, recoverable) and remove it, then restart the bot so its
    launcher/proxy first-run setup wizard runs again — for when the initial setup got answered wrong
    or was interrupted. mc_auth_cache.json (the Minecraft account), launch_config.json, and the jar
    are left untouched; only the bot's own runtime config is reset."""
    directory = inst["dir"]
    cpath = os.path.join(directory, "config.json")
    was_running = instance_status(inst) == "running"
    if was_running:
        stop(inst)
        for _ in range(30):
            if instance_status(inst) != "running":
                break
            time.sleep(0.5)
    bak = None
    if os.path.isfile(cpath):
        ts = time.strftime("%Y%m%d-%H%M%S")
        bakdir = os.path.join(directory, "preinstall-" + ts)
        os.makedirs(bakdir, exist_ok=True)
        shutil.copy2(cpath, os.path.join(bakdir, "config.json"))
        os.remove(cpath)
        bak = os.path.basename(bakdir)
    start(inst)
    return {"ok": True, "backup": bak, "status": instance_status(inst)}


def rollback_reinstall(inst):
    """Restore the most recent pre-reinstall config.json backup and restart."""
    directory = inst["dir"]
    baks = _preinstall_backups(directory)
    if not baks:
        raise ValueError("no pre-reinstall backup found for this bot")
    src = os.path.join(directory, baks[-1], "config.json")
    if not os.path.isfile(src):
        raise ValueError("backup is missing config.json")
    was_running = instance_status(inst) == "running"
    if was_running:
        stop(inst)
        for _ in range(30):
            if instance_status(inst) != "running":
                break
            time.sleep(0.5)
    shutil.copy2(src, os.path.join(directory, "config.json"))
    start(inst)
    return {"ok": True, "restored_from": baks[-1], "status": instance_status(inst)}


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

# AquariusProxy / ZenithProxy config schema (baseline for the hybrid editor; see schema.py source)
ZENITH_SCHEMA = {'Connection': {'client.connection': {'_label': 'Client Connection', 'autoConnect': {'type': 'bool'}, 'proxy.enabled': {'type': 'bool', 'label': 'Proxy enabled'}, 'proxy.type': {'type': 'enum', 'options': ['SOCKS5', 'SOCKS4', 'HTTP']}, 'proxy.host': {'type': 'string'}, 'proxy.port': {'type': 'int', 'min': 0, 'max': 65535}, 'proxy.user': {'type': 'string'}, 'proxy.password': {'type': 'string', 'secret': True}, 'timeout': {'type': 'int', 'unit': 's'}}, 'server': {'_label': 'Destination Server', 'address': {'type': 'string'}, 'port': {'type': 'int', 'min': 0, 'max': 65535}}}, 'Core Modules': {'autoReconnect': {'enabled': {'type': 'bool'}, 'delay': {'type': 'int', 'unit': 's', 'min': 0, 'max': 300}, 'maxAttempts': {'type': 'int', 'min': 0, 'max': 999}}, 'autoEat': {'enabled': {'type': 'bool'}, 'health': {'type': 'int', 'min': 0, 'max': 20}, 'hunger': {'type': 'int', 'min': 0, 'max': 20}, 'warning': {'type': 'bool'}, 'allowUnsafeFood': {'type': 'bool'}, 'mode': {'type': 'enum', 'options': ['all', 'whitelist', 'blacklist']}}, 'autoTotem': {'enabled': {'type': 'bool'}, 'inGame': {'type': 'bool'}, 'health': {'type': 'int', 'min': 0, 'max': 20}, 'popAlert': {'type': 'bool'}, 'noTotemsAlert': {'type': 'bool'}}, 'autoRespawn': {'enabled': {'type': 'bool'}, 'delay': {'type': 'int', 'unit': 'ms', 'min': 0, 'max': 10000}}, 'autoArmor': {'enabled': {'type': 'bool'}}, 'autoMend': {'enabled': {'type': 'bool'}}}, 'AFK & Anti-Kick': {'antiAFK': {'enabled': {'type': 'bool'}, 'rotate': {'type': 'bool'}, 'swing': {'type': 'bool'}, 'walk': {'type': 'bool'}, 'safeWalk': {'type': 'bool'}, 'jump': {'type': 'bool'}, 'sneak': {'type': 'bool'}, 'walkDistance': {'type': 'int', 'unit': 'ticks', 'min': 0, 'max': 100}}, 'antiKick': {'enabled': {'type': 'bool'}, 'playerInactivityKickMins': {'type': 'int', 'unit': 'min', 'min': 0, 'max': 120}, 'minWalkDistance': {'type': 'int', 'unit': 'blocks', 'min': 0, 'max': 50}}, 'sessionTimeLimit': {'enabled': {'type': 'bool'}}}, 'Combat': {'killAura': {'enabled': {'type': 'bool'}, 'attackDelay': {'type': 'int', 'unit': 'ticks', 'min': 0, 'max': 100}, 'tpsSync': {'type': 'bool'}, 'targetPlayers': {'type': 'bool'}, 'targetHostileMobs': {'type': 'bool'}, 'targetNeutralMobs': {'type': 'bool'}, 'targetCustom': {'type': 'bool'}, 'weaponSwitch': {'type': 'bool'}, 'weaponType': {'type': 'enum', 'options': ['any', 'sword', 'axe']}, 'weaponMaterial': {'type': 'enum', 'options': ['any', 'diamond', 'netherite']}, 'raycast': {'type': 'bool'}, 'priority': {'type': 'enum', 'options': ['none', 'nearest']}}, 'spawnPatrol': {'enabled': {'type': 'bool'}, 'maxPatrolRange': {'type': 'int', 'unit': 'blocks', 'min': 0, 'max': 5000}, 'targetOnlyNakeds': {'type': 'bool'}, 'targetAttackers': {'type': 'bool'}, 'nether': {'type': 'bool'}}, 'spook': {'enabled': {'type': 'bool'}, 'mode': {'type': 'enum', 'options': ['visualRange', 'nearest']}}}, 'Auto Disconnect': {'autoDisconnect': {'enabled': {'type': 'bool'}, 'health': {'type': 'int', 'min': 0, 'max': 20}, 'thunder': {'type': 'bool'}, 'unknownPlayer': {'type': 'bool'}, 'totemPop': {'type': 'bool'}, 'whilePlayerConnected': {'type': 'bool'}, 'autoClientDisconnect': {'type': 'bool'}, 'cancelAutoReconnect': {'type': 'bool'}}}, 'Chat & Spam': {'spammer': {'enabled': {'type': 'bool'}, 'whisper': {'type': 'bool'}, 'whilePlayerConnected': {'type': 'bool'}, 'delayTicks': {'type': 'int', 'unit': 'ticks', 'min': 0, 'max': 2000}, 'randomOrder': {'type': 'bool'}, 'appendRandom': {'type': 'bool'}, 'messages': {'type': 'list'}}, 'autoReply': {'enabled': {'type': 'bool'}, 'cooldown': {'type': 'int', 'unit': 's', 'min': 0, 'max': 600}, 'message': {'type': 'string'}}, 'extraChat': {'enabled': {'type': 'bool'}, 'hideChat': {'type': 'bool'}, 'hideWhispers': {'type': 'bool'}, 'hideDeathMessages': {'type': 'bool'}, 'insertClickableLinks': {'type': 'bool'}}, 'chatRelay': {'enabled': {'type': 'bool'}, 'channel': {'type': 'string', 'label': 'Channel ID'}, 'connectionMessages': {'type': 'bool'}, 'whispers': {'type': 'bool'}, 'publicChat': {'type': 'bool'}, 'deathMessages': {'type': 'bool'}, 'whisperMentions': {'type': 'bool'}, 'nameMentions': {'type': 'bool'}, 'sendMessages': {'type': 'bool'}}}, 'Visual Range': {'visualRange': {'enabled': {'type': 'bool'}, 'enter': {'type': 'bool'}, 'leave': {'type': 'bool'}, 'logout': {'type': 'bool'}, 'ignoreFriends': {'type': 'bool'}, 'replayRecording': {'type': 'bool'}}, 'stalk': {'enabled': {'type': 'bool'}}}, 'Discord': {'discord': {'enabled': {'type': 'bool'}, 'channel': {'type': 'string', 'label': 'Channel ID'}, 'token': {'type': 'string', 'secret': True}, 'role': {'type': 'string', 'label': 'Role ID'}, 'manageProfileImage': {'type': 'bool'}, 'manageNickname': {'type': 'bool'}, 'manageDescription': {'type': 'bool'}, 'managePresence': {'type': 'bool'}, 'ignoreOtherBots': {'type': 'bool'}}}, 'Advanced': {'tickRate': {'rate': {'type': 'float', 'min': 0.1, 'max': 5.0, 'step': 0.1}}, 'actionLimiter': {'enabled': {'type': 'bool'}, 'allowMovement': {'type': 'bool'}, 'movementDistance': {'type': 'int', 'unit': 'blocks', 'min': 0, 'max': 1000}, 'allowInventory': {'type': 'bool'}, 'allowBlockBreaking': {'type': 'bool'}, 'allowChat': {'type': 'bool'}}, 'rateLimiter': {'login': {'type': 'bool'}, 'packet': {'type': 'bool'}}}}


THEME_PRESETS = {
    "midnight":  {"bg": "#0a0e12", "panel": "#11171e", "accent": "#3ddc97"},
    "ember":     {"bg": "#120c0a", "panel": "#1d1411", "accent": "#ff7a45"},
    "ice":       {"bg": "#0a0f14", "panel": "#101820", "accent": "#5cc8ff"},
    "amethyst":  {"bg": "#0e0a14", "panel": "#17111f", "accent": "#b388ff"},
    "paper":     {"bg": "#f4f1ea", "panel": "#fffdf7", "accent": "#1f7a55"},
    "obsidian":  {"bg": "#000000", "panel": "#0c0c0c", "accent": "#e6e6e6"},
    "forest":    {"bg": "#0a120d", "panel": "#101c14", "accent": "#5fd17a"},
    "rose":      {"bg": "#140a0f", "panel": "#1f1117", "accent": "#ff6f9c"},
    "ocean":     {"bg": "#08101a", "panel": "#0e1a28", "accent": "#39b8d6"},
    "gold":      {"bg": "#100d06", "panel": "#1b160c", "accent": "#e8b53a"},
    "sand":      {"bg": "#faf6ee", "panel": "#fffdf8", "accent": "#c2691c"},
}
HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

# Font pairings selectable in Settings -> Appearance. Each entry is a
# (display/sans, monospace) pairing applied to the --sans / --mono CSS vars.
# "q" is the Google Fonts css2 query fragment (families to fetch); "" means the
# pairing is system-only and needs no network fetch. Stored under theme.font.
FONT_PRESETS = {
    "aquarius":  {"label": "Aquarius",  "sans": "'Sora',system-ui,sans-serif",                          "mono": "'Space Mono',ui-monospace,monospace",      "q": "family=Sora:wght@400;600;700;800&family=Space+Mono:wght@400;700"},
    "system":    {"label": "System",    "sans": "system-ui,-apple-system,'Segoe UI',Roboto,sans-serif", "mono": "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace", "q": ""},
    "inter":     {"label": "Inter",     "sans": "'Inter',system-ui,sans-serif",                         "mono": "'JetBrains Mono',ui-monospace,monospace",  "q": "family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;700"},
    "roboto":    {"label": "Roboto",    "sans": "'Roboto',system-ui,sans-serif",                        "mono": "'Roboto Mono',ui-monospace,monospace",     "q": "family=Roboto:wght@400;500;700;900&family=Roboto+Mono:wght@400;700"},
    "rounded":   {"label": "Rounded",   "sans": "'Nunito',system-ui,sans-serif",                        "mono": "'Fira Code',ui-monospace,monospace",       "q": "family=Nunito:wght@400;600;700;800;900&family=Fira+Code:wght@400;700"},
    "grotesk":   {"label": "Grotesk",   "sans": "'Space Grotesk',system-ui,sans-serif",                 "mono": "'IBM Plex Mono',ui-monospace,monospace",   "q": "family=Space+Grotesk:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;600"},
    "terminal":  {"label": "Terminal",  "sans": "'IBM Plex Mono',ui-monospace,monospace",               "mono": "'IBM Plex Mono',ui-monospace,monospace",   "q": "family=IBM+Plex+Mono:wght@400;500;600;700"},
    "geometric": {"label": "Geometric", "sans": "'Poppins',system-ui,sans-serif",                       "mono": "'Source Code Pro',ui-monospace,monospace", "q": "family=Poppins:wght@400;500;600;700;800&family=Source+Code+Pro:wght@400;600"},
    "classic":   {"label": "Classic",   "sans": "'Work Sans',system-ui,sans-serif",                     "mono": "'Ubuntu Mono',ui-monospace,monospace",     "q": "family=Work+Sans:wght@400;500;600;700;800&family=Ubuntu+Mono:wght@400;700"},
    "editorial": {"label": "Editorial", "sans": "'Libre Franklin',system-ui,sans-serif",                "mono": "'Spline Sans Mono',ui-monospace,monospace","q": "family=Libre+Franklin:wght@400;500;600;700;800&family=Spline+Sans+Mono:wght@400;600"},
}

# Quick-command buttons shown in each instance's Console tab. Editable in the UI
# (Settings -> Console) and stored under settings.console_presets. These defaults
# are sensible AquariusProxy/ZenithProxy console commands; change them to taste.
DEFAULT_CONSOLE_PRESETS = [
    {"label": "Reconnect", "command": "connect"},
    {"label": "Disconnect", "command": "disconnect"},
    {"label": "Status", "command": "info"},
]

# Alert thresholds (percent). The dashboard flags a host gauge / instance card warn-colored
# once usage crosses these. Stored under settings.thresholds.
DEFAULT_THRESHOLDS = {"cpu_pct": 85, "mem_pct": 85, "disk_pct": 90}

# Fleet-level notification fan-out (ntfy + optional Apprise + legacy Discord webhook). Stored
# under settings.notifications. Events are things only the manager itself can see: a scheduled
# job ran, a watchdog restarted a bot, or a bot's tmux session went offline/came back — distinct
# from AquariusProxy's own per-bot ntfy notifications (visual range / MC connect-disconnect),
# which live in each bot's own config.json.
DEFAULT_NOTIFICATIONS = {
    "ntfy": {"enabled": False, "server": "https://ntfy.sh", "topic": ""},
    "apprise_urls": [],
    "batching": {"enabled": True, "window_seconds": 45},
    "events": {
        "job":      {"enabled": True,  "priority": 3, "tags": "stopwatch"},
        "watchdog": {"enabled": True,  "priority": 4, "tags": "arrows_counterclockwise"},
        "offline":  {"enabled": True,  "priority": 4, "tags": "red_circle"},
        "online":   {"enabled": True,  "priority": 2, "tags": "green_circle"},
    },
}


def get_settings(cfg):
    s = cfg["raw"].get("settings", {})
    presets = s.get("console_presets")
    notif = _notifications_cfg(cfg)
    if not notif["ntfy"]["topic"]:
        # generate once and persist immediately - regenerating on every read would silently
        # rotate the topic (and break existing ntfy subscriptions) on each unsaved restart.
        notif["ntfy"]["topic"] = secrets.token_hex(3) + "-alerts"
        s.setdefault("notifications", {})["ntfy"] = notif["ntfy"]
        save_config(cfg)
    return {
        "theme": {
            "preset": s.get("theme", {}).get("preset", "midnight"),
            "accent": s.get("theme", {}).get("accent", ""),
            "bg_image": s.get("theme", {}).get("bg_image", ""),
            "bg_dim": s.get("theme", {}).get("bg_dim", 0.6),
            "density": s.get("theme", {}).get("density", ""),
            "font": s.get("theme", {}).get("font", "aquarius"),
        },
        "ui": {
            "sidebar": s.get("ui", {}).get("sidebar", "full"),
            "sidebar_side": s.get("ui", {}).get("sidebar_side", "left"),
            "theme_family": s.get("ui", {}).get("theme_family", "graphite"),
            "console_style": s.get("ui", {}).get("console_style", "feed"),
        },
        "box_name": s.get("box_name") or "Controller",
        "system_actions_enabled": bool(s.get("system_actions_enabled", False)),
        # Master override for boot()'s per-instance autostart pass (each
        # instance keeps its own autostart flag; this can disable the whole
        # pass without touching any of them). Defaults True so existing
        # fleets keep booting instances the way they always have.
        "bots_autostart_enabled": bool(s.get("bots_autostart_enabled", True)),
        "console_presets": presets if isinstance(presets, list) else DEFAULT_CONSOLE_PRESETS,
        "thresholds": {**DEFAULT_THRESHOLDS, **(s.get("thresholds") or {})},
        "schedules": s.get("schedules") or {"notify_webhook": "", "jobs": []},
        "notifications": notif,
        "ntfy_stats": {**_NTFY_STATS, "queued": _NTFY_QUEUE.qsize()},
        "apprise_available": apprise_available(),
        "base_dir": _base_dir(cfg),
        "presets": THEME_PRESETS,
        "fonts": FONT_PRESETS,
        "webshare_saved": bool(s.get("webshare", {}).get("token")),
        "autoupdate": autoupdate_status(),
        # non-blocking cached snapshot; the UI refreshes it via /api/update/check
        "update": _UPDATE_CHECK["data"] or {"state": "checking"},
    }


def save_settings(cfg, theme=None, system_actions_enabled=None, console_presets=None,
                  thresholds=None, ui=None, schedules=None, box_name=None, notifications=None,
                  bots_autostart_enabled=None):
    s = cfg["raw"].setdefault("settings", {})
    if box_name is not None:
        s["box_name"] = clean_box_label(box_name, default="Controller")
    if theme is not None:
        t = s.setdefault("theme", {})
        if "preset" in theme:
            p = theme["preset"]
            if p not in THEME_PRESETS:
                raise ValueError(f"unknown theme preset: {p}")
            t["preset"] = p
        if "accent" in theme:
            a = (theme["accent"] or "").strip()
            if a and not HEX_RE.match(a):
                raise ValueError("accent must be a hex color like #3ddc97")
            t["accent"] = a
        if "bg_image" in theme:
            img = (theme["bg_image"] or "").strip()
            if img and not re.match(r"^https?://", img):
                raise ValueError("background must be an http(s) image URL")
            if len(img) > 2000:
                raise ValueError("background URL is too long")
            t["bg_image"] = img
        if "bg_dim" in theme:
            try:
                t["bg_dim"] = max(0.0, min(0.95, float(theme["bg_dim"])))
            except (TypeError, ValueError):
                raise ValueError("bg_dim must be a number between 0 and 0.95")
        if "density" in theme:
            d = (theme["density"] or "").strip()
            if d not in ("", "compact", "spacious"):
                raise ValueError("density must be '', 'compact' or 'spacious'")
            t["density"] = d
        if "font" in theme:
            fk = (theme["font"] or "").strip()
            if fk not in FONT_PRESETS:
                raise ValueError(f"unknown font: {fk}")
            t["font"] = fk
    if system_actions_enabled is not None:
        s["system_actions_enabled"] = bool(system_actions_enabled)
    if bots_autostart_enabled is not None:
        s["bots_autostart_enabled"] = bool(bots_autostart_enabled)
    if console_presets is not None:
        if not isinstance(console_presets, list):
            raise ValueError("console_presets must be a list")
        cleaned = []
        for p in console_presets:
            if not isinstance(p, dict):
                raise ValueError("each console preset must be an object with label + command")
            label = str(p.get("label", "")).strip()
            command = str(p.get("command", "")).strip()
            if label and command:          # silently drop blank rows
                cleaned.append({"label": label, "command": command})
        s["console_presets"] = cleaned
    if thresholds is not None:
        if not isinstance(thresholds, dict):
            raise ValueError("thresholds must be an object")
        cur = dict(s.get("thresholds") or {})
        for k in ("cpu_pct", "mem_pct", "disk_pct"):
            if k in thresholds and thresholds[k] is not None:
                try:
                    v = int(thresholds[k])
                except (TypeError, ValueError):
                    raise ValueError(f"{k} must be a number")
                cur[k] = max(1, min(100, v))
        s["thresholds"] = cur
    if ui is not None:
        if not isinstance(ui, dict):
            raise ValueError("ui must be an object")
        u = s.setdefault("ui", {})
        if "sidebar" in ui:
            sb = (ui["sidebar"] or "").strip()
            if sb not in ("off", "rail", "full", "cmd"):
                raise ValueError("sidebar must be off, rail, full or cmd")
            u["sidebar"] = sb
        if "sidebar_side" in ui:
            sd = (ui["sidebar_side"] or "").strip()
            if sd not in ("left", "right"):
                raise ValueError("sidebar_side must be left or right")
            u["sidebar_side"] = sd
        if "theme_family" in ui:
            tf = (ui["theme_family"] or "").strip()
            if tf not in ("graphite", "client"):
                raise ValueError("theme_family must be graphite or client")
            u["theme_family"] = tf
        if "console_style" in ui:
            cs = (ui["console_style"] or "").strip()
            if cs not in ("threaded", "feed", "deck"):
                raise ValueError("console_style must be threaded, feed or deck")
            u["console_style"] = cs
    if schedules is not None:
        s["schedules"] = validate_schedule(schedules)
    if notifications is not None:
        s["notifications"] = validate_notifications(notifications)
    save_config(cfg)
    if schedules is not None and SCHEDULER is not None:
        try:
            SCHEDULER._reschedule_all()      # pick up new/changed time jobs immediately
        except Exception:
            pass
    return get_settings(cfg)


def propagate_appearance(theme, ui):
    """Push a just-saved theme/ui to every registered node, so the whole fleet renders the
    same look. Only the controller has entries in its own nodes.json, so this is naturally
    a one-hop broadcast (a node never re-propagates further). Fire-and-forget in the
    background — an unreachable node just misses this update; it's not worth blocking the
    Save button on N node round-trips."""
    nodes = load_nodes()["nodes"]
    if not nodes:
        return
    def push(node):
        try:
            node_request(node, "POST", "/api/settings", body={"theme": theme, "ui": ui}, timeout=10)
        except Exception:
            pass
    for n in nodes:
        threading.Thread(target=push, args=(n,), daemon=True).start()


# ---------------------------------------------------------------------------
# system actions  (run locally on the VPS via sudo; off by default)
# ---------------------------------------------------------------------------

SYSTEM_COMMANDS = {
    "update": ["sudo", "-n", "sh", "-c",
               "DEBIAN_FRONTEND=noninteractive apt-get update "
               "&& DEBIAN_FRONTEND=noninteractive apt-get -y upgrade"],
    "pip": ["sudo", "-n", "sh", "-c",
            "DEBIAN_FRONTEND=noninteractive apt-get update "
            "&& DEBIAN_FRONTEND=noninteractive apt-get install -y python3-pip"],
}
SYSTEM_COMMANDS_OVERRIDE = {}  # for testing without touching the box


def _sysinfo_linux(info):
    try:
        mem = {}
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                k, v = line.split(":", 1)
                mem[k.strip()] = int(v.strip().split()[0]) * 1024
        total = mem.get("MemTotal")
        avail = mem.get("MemAvailable")
        info["mem_total"] = total
        info["mem_used"] = (total - avail) if (total and avail) else None
    except Exception:
        info["mem_total"] = info["mem_used"] = None
    try:
        st = os.statvfs("/")
        info["disk_total"] = st.f_blocks * st.f_frsize
        info["disk_used"] = (st.f_blocks - st.f_bfree) * st.f_frsize
    except Exception:
        info["disk_total"] = info["disk_used"] = None
    try:
        info["load"] = list(os.getloadavg())
    except Exception:
        info["load"] = None
    try:
        with open("/proc/uptime", encoding="utf-8") as f:
            info["uptime_sec"] = int(float(f.read().split()[0]))
    except Exception:
        info["uptime_sec"] = None
    info["os"] = None
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    info["os"] = line.split("=", 1)[1].strip().strip('"')
                    break
    except Exception:
        pass
    info["tmux_sessions"] = len(list_tmux_sessions())


def _sysinfo_win(info):
    win = platform_win.win_sysinfo()
    info["mem_total"] = win.get("mem_total")
    info["mem_used"] = ((win["mem_total"] - win["mem_available"])
                         if win.get("mem_total") and win.get("mem_available") else None)
    info["disk_total"] = win.get("disk_total")
    info["disk_used"] = ((win["disk_total"] - win["disk_free"])
                          if win.get("disk_total") and win.get("disk_free") else None)
    # No Windows equivalent of load average -- omit rather than approximate.
    # Windows has no load average: report real utilisation instead (psutil, BSD).
    info["load"] = None
    try:
        import psutil
        per = psutil.cpu_percent(interval=None, percpu=True)   # since the previous call; no sleeping
        if per:
            info["cpu_per_core"] = [round(x, 1) for x in per]
            info["cpu_pct"] = round(sum(per) / len(per), 1)
        info["cpus_physical"] = psutil.cpu_count(logical=False)
    except Exception:
        pass
    info["uptime_sec"] = None
    try:
        info["uptime_sec"] = int(time.time() - psutil_boot_time())
    except Exception:
        pass
    info["os"] = win.get("os")
    info["tmux_sessions"] = platform_win.live_session_count()


try:
    import psutil as _ps0
    _ps0.cpu_percent(interval=None, percpu=True)   # prime so the first dashboard read isn't 0
except Exception:
    pass


def psutil_boot_time():
    import psutil
    return psutil.boot_time()


def _sysinfo():
    """Read-only snapshot of the host. Best-effort; missing pieces -> None."""
    info = {}
    try:
        info["cpus"] = os.cpu_count()
    except Exception:
        info["cpus"] = None
    if IS_WINDOWS:
        _sysinfo_win(info)
    else:
        _sysinfo_linux(info)
    info["cgroup_limits"] = _supports_cgroup_limits()
    return info


class SystemJob:
    """Tracks the single in-flight system job (e.g. OS update)."""
    def __init__(self):
        import threading
        self.lock = threading.Lock()
        self.name = None
        self.status = "idle"      # idle | running | done | error
        self.lines = []
        self.started = None
        self.finished = None

    def snapshot(self, tail=400):
        with self.lock:
            return {
                "name": self.name, "status": self.status,
                "started": self.started, "finished": self.finished,
                "output": "".join(self.lines[-tail:]),
            }

    def start(self, name, argv):
        import threading
        with self.lock:
            if self.status == "running":
                raise ValueError(f"a system job ({self.name}) is already running")
            self.name = name
            self.status = "running"
            self.lines = []
            self.started = time.time()
            self.finished = None
        threading.Thread(target=self._run, args=(argv,), daemon=True).start()

    def _run(self, argv):
        try:
            p = subprocess.Popen(argv, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in p.stdout:
                with self.lock:
                    self.lines.append(line)
            p.wait()
            with self.lock:
                self.status = "done" if p.returncode == 0 else "error"
                self.lines.append(f"\n[exit code {p.returncode}]\n")
                self.finished = time.time()
        except Exception as e:
            with self.lock:
                self.status = "error"
                self.lines.append(f"\n[failed to run: {e}]\n")
                self.finished = time.time()


SYS_JOB = SystemJob()


def run_system_action_win(action):
    if action == "reboot":
        cmd = SYSTEM_COMMANDS_OVERRIDE.get("reboot", platform_win.SYSTEM_COMMANDS_WIN["reboot"])
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "action": "reboot",
                "note": "rebooting in ~5s; the manager goes down with the host"}
    if action == "update":
        cmd = SYSTEM_COMMANDS_OVERRIDE.get("update", platform_win.SYSTEM_COMMANDS_WIN["update"])
        SYS_JOB.start("update", cmd)
        return {"ok": True, "action": "update",
                "note": "winget upgrade started; poll /api/system/job for output"}
    # "pip" is an apt-specific action (installing python3-pip) with no Windows
    # analog -- Windows already requires a real Python install to run this script.
    raise ValueError(f"unknown system action for Windows: {action}")


def run_system_action(cfg, action):
    if not get_settings(cfg)["system_actions_enabled"]:
        raise PermissionError("system actions are disabled (enable them in Settings)")
    if IS_WINDOWS:
        return run_system_action_win(action)
    if action == "reboot":
        cmd = SYSTEM_COMMANDS_OVERRIDE.get("reboot", ["sudo", "-n", "reboot"])
        delayed = ["sh", "-c", f"sleep 2; {' '.join(cmd)}"]
        subprocess.Popen(delayed, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "action": "reboot",
                "note": "rebooting in ~2s; the manager goes down with the host"}
    if action == "update":
        cmd = SYSTEM_COMMANDS_OVERRIDE.get("update", SYSTEM_COMMANDS["update"])
        SYS_JOB.start("update", cmd)
        return {"ok": True, "action": "update",
                "note": "OS update started; poll /api/system/job for output"}
    if action == "pip":
        cmd = SYSTEM_COMMANDS_OVERRIDE.get("pip", SYSTEM_COMMANDS["pip"])
        SYS_JOB.start("pip", cmd)
        return {"ok": True, "action": "pip",
                "note": "installing python3-pip; poll /api/system/job for output"}
    raise ValueError(f"unknown system action: {action}")


# ---------------------------------------------------------------------------
# auth: password hashing + sessions
# ---------------------------------------------------------------------------
# Password is stored in settings.auth as {user, salt, hash} where
# hash = PBKDF2-HMAC-SHA256(password, salt). Never plaintext.
# Sessions are in-memory: token -> expiry epoch. Cookie is HttpOnly.

_SESSIONS = {}                       # token -> {"exp": epoch, "gen": session_epoch}
SESSION_TTL = 7 * 24 * 3600          # 7 days
_LOGIN_FAILS = {}                    # ip -> [timestamps] for rate limiting
PBKDF2_ROUNDS = 200_000


def _hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt),
                               PBKDF2_ROUNDS).hex()


def session_epoch(cfg):
    """Generation counter; bumping it invalidates all existing sessions across processes."""
    return int(cfg["raw"].get("settings", {}).get("session_epoch", 0))


def bump_session_epoch(cfg):
    s = cfg["raw"].setdefault("settings", {})
    s["session_epoch"] = session_epoch(cfg) + 1
    save_config(cfg)
    return s["session_epoch"]


def set_password(cfg, username, password):
    if not username or not password:
        raise ValueError("username and password are required")
    if len(password) < 6:
        raise ValueError("password must be at least 6 characters")
    salt = secrets.token_hex(16)
    cfg["raw"].setdefault("settings", {})["auth"] = {
        "user": username,
        "salt": salt,
        "hash": _hash_password(password, salt),
    }
    # invalidate all sessions everywhere (including a separate running server)
    cfg["raw"]["settings"]["session_epoch"] = session_epoch(cfg) + 1
    save_config(cfg)
    _SESSIONS.clear()


def auth_configured(cfg):
    a = cfg["raw"].get("settings", {}).get("auth")
    return bool(a and a.get("hash") and a.get("salt"))


def verify_password(cfg, username, password):
    a = cfg["raw"].get("settings", {}).get("auth")
    if not a:
        return False
    if username != a.get("user"):
        return False
    calc = _hash_password(password, a["salt"])
    return hmac.compare_digest(calc, a["hash"])


def _new_session(gen=0, scope=None, user=None):
    """Mint a session token. Owner sessions pass scope=None/user=None. Guest sessions (from a share
    link) pass scope={grant_id, targets, all, capability, shares_epoch} → principal=guest. Named-user
    sessions pass a user record → principal=user (carrying uid + pwgen for live revalidation)."""
    tok = secrets.token_urlsafe(32)
    s = {"exp": time.time() + SESSION_TTL, "gen": gen}
    if scope is not None:
        s["scope"] = scope
        s["principal"] = "guest"
    elif user is not None:
        s["principal"] = "user"
        s["uid"] = user["id"]
        s["pwgen"] = int(user.get("pwgen", 0))
    _SESSIONS[tok] = s
    return tok


def _session_valid(tok, gen=0):
    s = _SESSIONS.get(tok)
    if not s:
        return False
    if time.time() > s["exp"] or s.get("gen", 0) != gen:
        _SESSIONS.pop(tok, None)
        return False
    return True


def _rate_limited(ip):
    """Allow at most 5 failed logins per 5 minutes per ip."""
    now = time.time()
    fails = [t for t in _LOGIN_FAILS.get(ip, []) if now - t < 300]
    _LOGIN_FAILS[ip] = fails
    return len(fails) >= 5


def _record_fail(ip):
    _LOGIN_FAILS.setdefault(ip, []).append(time.time())


# ---------------------------------------------------------------------------
# shareable-link guest access: share grants
# ---------------------------------------------------------------------------
# A "share" is a URL that grants a guest scoped access to specific bots at a
# capability tier. Stored in settings.shares; only the sha256 of the token is
# persisted (the plaintext is revealed once at creation). Capability tiers are
# ordered view < operate < config. shares_epoch is the revoke-all generation.

CAP_RANK = {"view": 0, "operate": 1, "config": 2}


def _share_token_hash(token):
    # 256-bit tokens => unsalted sha256 is sufficient and fast on the redemption path
    return hashlib.sha256(token.encode()).hexdigest()


def _shares(cfg):
    return cfg["raw"].setdefault("settings", {}).setdefault("shares", [])


def shares_epoch(cfg):
    return int(cfg["raw"].get("settings", {}).get("shares_epoch", 0))


def bump_shares_epoch(cfg):
    """Revoke-all: bumping the epoch invalidates every existing share grant + guest session."""
    s = cfg["raw"].setdefault("settings", {})
    s["shares_epoch"] = shares_epoch(cfg) + 1
    save_config(cfg)
    return s["shares_epoch"]


def new_share(cfg, label, targets, all_local, capability, ttl_days):
    if capability not in CAP_RANK:
        raise ValueError("invalid capability")
    token = secrets.token_urlsafe(32)
    now = time.time()
    grant = {
        "id": secrets.token_hex(4),
        "token_hash": _share_token_hash(token),
        "label": (label or "").strip()[:80] or "Shared link",
        "targets": targets or [],          # [{"node": <name|null>, "name": <bot>}]
        "all": bool(all_local),            # all current+future LOCAL bots (targets ignored)
        "capability": capability,
        "created": now,
        "expires": (now + float(ttl_days) * 86400) if ttl_days else None,
        "revoked": False,
        "epoch": shares_epoch(cfg),
    }
    _shares(cfg).append(grant)
    save_config(cfg)
    return grant, token


def _share_active(cfg, g):
    if g.get("revoked"):
        return False
    if g.get("epoch", 0) != shares_epoch(cfg):
        return False
    exp = g.get("expires")
    if exp is not None and time.time() > exp:
        return False
    return True


def find_share_by_token(cfg, token):
    """Constant-time-ish scan: compare the token hash against every grant, accept an active match."""
    th = _share_token_hash(token)
    match = None
    for g in _shares(cfg):
        if hmac.compare_digest(g.get("token_hash", ""), th) and _share_active(cfg, g):
            match = g
    return match


def find_share_by_id(cfg, sid):
    for g in _shares(cfg):
        if g.get("id") == sid:
            return g
    return None


def revoke_share(cfg, sid):
    g = find_share_by_id(cfg, sid)
    if not g:
        return False
    g["revoked"] = True
    save_config(cfg)
    return True


def share_status(cfg, g):
    if g.get("revoked") or g.get("epoch", 0) != shares_epoch(cfg):
        return "revoked"
    exp = g.get("expires")
    if exp is not None and time.time() > exp:
        return "expired"
    return "active"


def share_public_view(cfg, g):
    """Owner-facing view of a grant — never includes the token hash."""
    v = {k: g.get(k) for k in ("id", "label", "targets", "all", "capability", "created", "expires")}
    v["status"] = share_status(cfg, g)
    v["has_notify_prefs"] = bool((g.get("notification_prefs") or {}).get("bots"))
    return v


_GUEST_AUDIT = []        # in-memory ring buffer of recent guest mutations (best-effort)


def audit_guest(entry):
    _GUEST_AUDIT.append(entry)
    if len(_GUEST_AUDIT) > 500:
        del _GUEST_AUDIT[:len(_GUEST_AUDIT) - 500]


# ---------------------------------------------------------------------------
# Named multi-user accounts (RBAC)
# ---------------------------------------------------------------------------
# Beyond the single owner + anonymous share links: real accounts, each with its
# own login. A non-admin user is authorization-identical to a guest link (same
# scope = {targets, all, capability} at tier view < operate < config); an admin
# user is owner-equivalent. Accounts live in settings.users; invite links (a
# preset role+scope the invitee redeems by setting their own password) live in
# settings.invites. Like guest grants, the user is re-resolved from cfg on every
# request, so role/scope edits, disable, and delete take effect instantly.

USER_ROLES = ("view", "operate", "config", "admin")
# Roles assignable PER BOT (admin is account-wide only — it makes a second owner, not a per-bot grant).
BOT_ROLES = ("view", "operate", "config")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{1,31}$")


def role_capability(role):
    """Map a role to its guest-style capability tier. Admin is owner-equivalent (handled separately);
    we report 'config' for completeness."""
    return "config" if role == "admin" else role


def sanitize_targets(targets, default_role="view"):
    """Coerce incoming targets into [{node, name, role}], one per bot, with a valid per-bot role.
    Each bot the user is granted carries its OWN role (view/operate/config); missing/invalid roles
    fall back to the account default. De-dupes by (node, name)."""
    out, seen = [], set()
    dr = default_role if default_role in BOT_ROLES else "view"
    for t in (targets or []):
        if not isinstance(t, dict):
            continue
        name = str(t.get("name", "")).strip()
        if not name:
            continue
        node = t.get("node") or None
        key = (node, name)
        if key in seen:
            continue
        seen.add(key)
        role = t.get("role")
        out.append({"node": node, "name": name, "role": role if role in BOT_ROLES else dr})
    return out


def effective_role_for(u, node, name):
    """The role a user actually has on one bot. Admin → 'admin' (full). Otherwise: the per-bot role of a
    matching target (matched by name; node honored when both are set), else the account default role if the
    user has `all`, else None (no access). Accepts a user record OR a principal scope dict (role/all/targets)."""
    if u is None:
        return None
    if u.get("role") == "admin":
        return "admin"
    default = u.get("role") if u.get("role") in BOT_ROLES else "view"
    for t in (u.get("targets") or []):
        if t.get("name") != name:
            continue
        tn = t.get("node") or None
        if tn is not None and node is not None and tn != node:
            continue
        r = t.get("role")
        return r if r in BOT_ROLES else default
    if u.get("all"):
        return default
    return None


# ---------------------------------------------------------------------------
# Fine-grained permissions — what modules/actions a named user may use
# ---------------------------------------------------------------------------
# Control surface module registry (id, friendly name, raw config-class key, category),
# ported from control/abm-control-data.js (the single source of truth). Used to map a
# /control/command toggle (`<rawlower> on|off`) and a /control/config path
# (client.extra.<lcfirst(raw)>.…) back to a module id so the manager can authorize per module.
CONTROL_MODULES = [
    ("livemap", "Live Map", "LiveViewer", "control"),
    ("elytra", "Elytra Autopilot", "ElytraPilot", "control"),
    ("trader", "Villager Trading", "VillagerTrader", "control"),
    ("pearl", "Pearl Stasis", "PearlManager", "control"),
    ("stash", "Stash Manager", "StashScanner", "control"),
    ("miner", "Auto Miner", "AquariusMiner", "control"),
    ("enchanter", "Auto Enchanter", "Enchanter", "control"),
    ("kitmaker", "Kit Builder", "KitMaker", "control"),
    ("sniffer", "Packet Sniffer", "AquariusSniffer", "control"),
    ("highway", "Highway Builder", "HighwayBuilder", "control"),
    ("schematic", "Schematic Builder", "Litematica", "control"),
    ("boat", "Boat Autopilot", "Boat", "control"),
    ("regear", "Auto Regear", "Regear", "control"),
    ("orderfiller", "Order Filler", "OrderFiller", "control"),
    ("pearldrop", "Pearl Drop", "PearlDrop", "control"),
    ("flightgear", "Flight Gear", "FlightGear", "control"),
    ("killaura", "Combat Assist", "KillAura", "combat"),
    ("autobow", "Auto Bow", "AutoBow", "combat"),
    ("autoarmor", "Auto Armor", "AutoArmor", "combat"),
    ("autoeat", "Auto Eat", "AutoEat", "survival"),
    ("autototem", "Auto Totem", "AutoTotem", "survival"),
    ("autorespawn", "Auto Respawn", "AutoRespawn", "survival"),
    ("automend", "Auto Mend", "AutoMend", "survival"),
    ("autodisconnect", "Auto Disconnect", "AutoDisconnect", "survival"),
    ("account", "Account & Login", "Authentication", "connection"),
    ("autoreconnect", "Auto Reconnect", "AutoReconnect", "connection"),
    ("antikick", "Anti-Kick", "AntiKick", "connection"),
    ("antiafk", "Anti-AFK", "AntiAFK", "connection"),
    ("actionlimiter", "Action Limiter", "ActionLimiter", "connection"),
    ("requeue", "Auto Re-queue", "Requeue", "connection"),
    ("queuewarn", "Queue Alert", "QueueWarning", "connection"),
    ("activehours", "Active Hours", "ActiveHours", "connection"),
    ("sessionlimit", "Session Time Limit", "SessionTimeLimit", "connection"),
    ("coordprivacy", "Coordinate Privacy", "CoordObfuscation", "privacy"),
    ("antileak", "Anti-Leak", "AntiLeak", "privacy"),
    ("visualrange", "Visual Range Alerts", "VisualRange", "privacy"),
    ("whispercontrol", "Whisper Control", "WhisperControl", "privacy"),
    ("bridge", "Proxy Bridge", "Bridge", "privacy"),
    ("autofish", "Auto Fish", "AutoFish", "automation"),
    ("autodrop", "Auto Drop", "AutoDrop", "automation"),
    ("spammer", "Chat Broadcaster", "Spammer", "automation"),
    ("autoreply", "Auto Reply", "AutoReply", "automation"),
    ("autoportal", "Auto Portal", "AutoPortal", "automation"),
    ("autoomen", "Bad Omen", "AutoOmen", "automation"),
    ("chat", "Chat", "Chat", "automation"),
    ("replaymod", "Replay Recorder", "ReplayMod", "diagnostics"),
    ("spawnpatrol", "Spawn Patrol", "SpawnPatrol", "diagnostics"),
    ("discord", "Discord Notifications", "Discord", "diagnostics"),
]
_MOD_BY_ID = {m[0]: {"id": m[0], "name": m[1], "raw": m[2], "cat": m[3]} for m in CONTROL_MODULES}
# raw config key (lowercased) -> module id, used to identify the target of a command/config path
_RAW2MOD = {m[2].lower(): m[0] for m in CONTROL_MODULES}
_RAW2MOD.setdefault("trader", "trader")            # VillagerTrader switches with `trader on|off`
_RAW2MOD.update({"liveviewer": "livemap", "pearlmanager": "pearl"})   # live-name aliases (control-live.js)
_TOGGLE_RE = re.compile(r"^([A-Za-z0-9_]+)\s+(on|off)$", re.I)


def module_catalog():
    """[{id,name,cat}] for the permissions editor UI."""
    return [{"id": m[0], "name": m[1], "cat": m[3]} for m in CONTROL_MODULES]


def resolve_perms(role, perms):
    """Resolve a user's effective control permissions from their role tier + optional perms override.
    Perms only RESTRICT within the tier. Absent perms = full-within-tier (no regression). Returns
    {use_all, config_all, modules:{id:{use,config}}, console, lifecycle, can_use(id), can_config(id)}."""
    p = perms or {}
    has = perms is not None
    tier = role_capability(role)
    rank = CAP_RANK.get(tier, 0)
    op = rank >= CAP_RANK["operate"]
    cf = rank >= CAP_RANK["config"]
    use_all = (not has) or bool(p.get("use_all"))
    config_all = ((not has) or bool(p.get("config_all")))
    mods = p.get("modules") or {}
    console = op and ((not has) or bool(p.get("console", True)))
    lifecycle = op and ((not has) or bool(p.get("lifecycle", True)))

    def can_use(mid):
        if not op:
            return False
        if use_all or config_all:
            return True
        e = mods.get(mid) or {}
        return bool(e.get("use") or e.get("config"))

    def can_config(mid):
        if not cf:
            return False
        if config_all:
            return True
        e = mods.get(mid) or {}
        return bool(e.get("config"))

    return {"use_all": use_all and op, "config_all": config_all and cf,
            "modules": mods, "console": console, "lifecycle": lifecycle,
            "can_use": can_use, "can_config": can_config}


def perms_public(role, perms):
    """JSON-safe effective perms for the browser (control-live.js + the editor): per-module use/config
    booleans + console/lifecycle, with the function fields dropped."""
    r = resolve_perms(role, perms)
    return {"use_all": r["use_all"], "config_all": r["config_all"], "console": r["console"],
            "lifecycle": r["lifecycle"],
            "modules": {m[0]: {"use": r["can_use"](m[0]), "config": r["can_config"](m[0])}
                        for m in CONTROL_MODULES}}


def sanitize_perms(p):
    """Coerce an incoming perms object from the UI into the stored shape (or None to clear)."""
    if not isinstance(p, dict):
        return None
    mods = {}
    for mid, e in (p.get("modules") or {}).items():
        if mid in _MOD_BY_ID and isinstance(e, dict):
            mods[mid] = {"use": bool(e.get("use")), "config": bool(e.get("config"))}
    return {"use_all": bool(p.get("use_all")), "config_all": bool(p.get("config_all")),
            "modules": mods, "console": bool(p.get("console")), "lifecycle": bool(p.get("lifecycle"))}


def _users(cfg):
    return cfg["raw"].setdefault("settings", {}).setdefault("users", [])


def _invites(cfg):
    return cfg["raw"].setdefault("settings", {}).setdefault("invites", [])


def _owner_username(cfg):
    return (cfg["raw"].get("settings", {}).get("auth", {}) or {}).get("user", "") or ""


def find_user_by_id(cfg, uid):
    for u in _users(cfg):
        if u.get("id") == uid:
            return u
    return None


def find_user_by_name(cfg, username):
    un = (username or "").strip().lower()
    if not un:
        return None
    for u in _users(cfg):
        if (u.get("username") or "").lower() == un:
            return u
    return None


def _validate_new_username(cfg, username):
    un = (username or "").strip()
    if not _USERNAME_RE.match(un):
        raise ValueError("username must be 2–32 chars: letters, digits, _ . -")
    if un.lower() == _owner_username(cfg).lower():
        raise ValueError("that name is the owner account")
    if find_user_by_name(cfg, un):
        raise ValueError("username already exists")
    return un


def new_user(cfg, username, password, role, all_, targets):
    if role not in USER_ROLES:
        raise ValueError("invalid role")
    un = _validate_new_username(cfg, username)
    if not password or len(password) < 6:
        raise ValueError("password must be at least 6 characters")
    salt = secrets.token_hex(16)
    u = {
        "id": secrets.token_hex(4),
        "username": un,
        "salt": salt,
        "hash": _hash_password(password, salt),
        "role": role,
        "all": True if role == "admin" else bool(all_),
        "targets": [] if role == "admin" else sanitize_targets(targets, role),
        "pwgen": 0,
        "disabled": False,
        "created": time.time(),
        "last_login": None,
    }
    _users(cfg).append(u)
    save_config(cfg)
    return u


def verify_user(cfg, username, password):
    u = find_user_by_name(cfg, username)
    if not u or u.get("disabled"):
        return None
    calc = _hash_password(password, u.get("salt", ""))
    return u if hmac.compare_digest(calc, u.get("hash", "")) else None


def set_user_password(cfg, uid, password):
    u = find_user_by_id(cfg, uid)
    if not u:
        return False
    if not password or len(password) < 6:
        raise ValueError("password must be at least 6 characters")
    u["salt"] = secrets.token_hex(16)
    u["hash"] = _hash_password(password, u["salt"])
    u["pwgen"] = int(u.get("pwgen", 0)) + 1   # invalidate the user's other live sessions
    save_config(cfg)
    return True


def update_user(cfg, uid, role=None, all_=None, targets=None, disabled=None, perms="__keep__"):
    u = find_user_by_id(cfg, uid)
    if not u:
        return None
    if role is not None:
        if role not in USER_ROLES:
            raise ValueError("invalid role")
        u["role"] = role
        if role == "admin":
            u["all"] = True
            u["targets"] = []
    if all_ is not None and u["role"] != "admin":
        u["all"] = bool(all_)
    if targets is not None and u["role"] != "admin":
        u["targets"] = sanitize_targets(targets, u["role"])
    if disabled is not None:
        u["disabled"] = bool(disabled)
    if perms != "__keep__":
        if perms is None:
            u.pop("perms", None)                 # clear -> full-within-tier
        else:
            u["perms"] = sanitize_perms(perms)
    save_config(cfg)
    return u


def delete_user(cfg, uid):
    us = _users(cfg)
    before = len(us)
    us[:] = [u for u in us if u.get("id") != uid]
    save_config(cfg)
    return len(us) < before


def touch_user_login(cfg, uid):
    u = find_user_by_id(cfg, uid)
    if u:
        u["last_login"] = time.time()
        save_config(cfg)


def user_public_view(cfg, u):
    """Owner-facing view of a user — never includes the salt/hash. Includes the stored perms (may be
    None = full-within-tier) plus the resolved effective perms for the editor."""
    v = {k: u.get(k) for k in
         ("id", "username", "role", "all", "targets", "disabled", "created", "last_login")}
    v["perms"] = u.get("perms")
    v["effective"] = perms_public(u.get("role", "view"), u.get("perms"))
    v["has_notify_prefs"] = bool((u.get("notification_prefs") or {}).get("bots"))
    return v


def new_invite(cfg, label, role, all_, targets, username, ttl_days):
    if role not in USER_ROLES:
        raise ValueError("invalid role")
    un = (username or "").strip()
    if un:
        _validate_new_username(cfg, un)        # fail now rather than issue a doomed invite
    token = secrets.token_urlsafe(32)
    now = time.time()
    inv = {
        "id": secrets.token_hex(4),
        "token_hash": _share_token_hash(token),
        "label": (label or "").strip()[:80] or "Invite",
        "role": role,
        "all": True if role == "admin" else bool(all_),
        "targets": [] if role == "admin" else sanitize_targets(targets, role),
        "username": un or None,
        "created": now,
        "expires": (now + float(ttl_days) * 86400) if ttl_days else None,
        "revoked": False,
        "used_by": None,
    }
    _invites(cfg).append(inv)
    save_config(cfg)
    return inv, token


def _invite_active(inv):
    if inv.get("revoked") or inv.get("used_by"):
        return False
    exp = inv.get("expires")
    if exp is not None and time.time() > exp:
        return False
    return True


def find_invite_by_token(cfg, token):
    th = _share_token_hash(token)
    match = None
    for inv in _invites(cfg):
        if hmac.compare_digest(inv.get("token_hash", ""), th) and _invite_active(inv):
            match = inv
    return match


def find_invite_by_id(cfg, iid):
    for inv in _invites(cfg):
        if inv.get("id") == iid:
            return inv
    return None


def revoke_invite(cfg, iid):
    inv = find_invite_by_id(cfg, iid)
    if not inv:
        return False
    inv["revoked"] = True
    save_config(cfg)
    return True


def invite_status(inv):
    if inv.get("used_by"):
        return "used"
    if inv.get("revoked"):
        return "revoked"
    exp = inv.get("expires")
    if exp is not None and time.time() > exp:
        return "expired"
    return "pending"


def invite_public_view(inv):
    v = {k: inv.get(k) for k in ("id", "label", "role", "all", "targets", "username", "created", "expires")}
    v["status"] = invite_status(inv)
    return v


def redeem_invite(cfg, token, username, password):
    """Consume an active invite → create the user it confers; returns the user record. Raises ValueError."""
    inv = find_invite_by_token(cfg, token)
    if not inv:
        raise ValueError("This invite is invalid, already used, or expired.")
    un = (inv.get("username") or username or "").strip()
    u = new_user(cfg, un, password, inv["role"], inv.get("all"), inv.get("targets"))
    inv["used_by"] = u["id"]
    save_config(cfg)
    return u


# ---------------------------------------------------------------------------
# Public sharing — a pluggable menu of exposure providers
# ---------------------------------------------------------------------------
# A guest share link is only useful if the person can actually reach the
# dashboard. By default the manager is loopback-only (SSH tunnel), so a link
# points at localhost and is useless to anyone else. These providers each give
# the dashboard a public HTTPS address that share_base_url() builds links from.
# We offer a menu so users can pick whatever fits — no account, free account,
# or their own domain:
#
#   cloudflare-quick  no account / no domain, one click; URL re-rolls on restart
#   tailscale         free, sign in once, stable *.ts.net, survives reboots
#   ngrok             free account + authtoken, one reserved *.ngrok-free.app
#   cloudflare-named  your own domain via a Zero-Trust tunnel token; stable host
#   custom            you already run a reverse proxy/domain — just name the URL
#
# Each provider implements start(port, conf)/stop()/status(conf) returning
# {enabled, running, url, error}; _ShareManager picks the active one from
# settings.public_share and feeds its URL to share_base_url(). Secrets in the
# per-provider config are b64-obfuscated at rest (same as the Webshare token).
_AQ_DIR = os.path.join(os.path.expanduser("~"), ".aquarius")

# ---- 2b2t.place satellite-tile proxy (bounded on-demand cache) --------------
# The fullscreen control map pulls its zoom-out "satellite" base from 2b2t.place's
# public tile pyramid (their /tiles/<layer>/<lod>/<dim>/<sx>/<sy>/t.<tx>.<ty>.webp).
# We deliberately NEVER mirror the ~24 TB dataset: a tile is fetched on demand the
# first time it scrolls into view, then kept in a hard-capped LRU on disk so panning
# an area twice is cheap without the cache ever growing unbounded. Tune/disable with
# ABM_TILECACHE_MB (0 = pure pass-through, nothing written to disk).
MAP_TILE_HOST = os.environ.get("ABM_TILE_HOST", "https://2b2t.place").rstrip("/")
MAP_TILE_LAYERS = ("base", "overlay", "newchunks")
MAP_TILE_CACHE_DIR = os.path.join(_AQ_DIR, "map-tile-cache")
try:
    MAP_TILE_CACHE_MB = max(0, int(os.environ.get("ABM_TILECACHE_MB", "64")))
except ValueError:
    MAP_TILE_CACHE_MB = 64
MAP_TILE_MAX_FILES = 24000          # also cap inode count (void region = many 0-byte misses)
MAP_TILE_MISS_TTL = 3600            # re-check "void" tiles at most hourly
MAP_TILE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
# 1x1 transparent PNG — served for void/missing tiles so the browser <img> loads
# cleanly (no console errors) and shows nothing rather than a broken-image icon.
_MAP_TILE_BLANK = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
_MAP_TILE_LOCK = threading.Lock()


def _map_tile_evict():
    """Trim the on-disk tile cache to MAP_TILE_CACHE_MB / MAP_TILE_MAX_FILES (LRU by mtime).
    A cheap single dir scan, run under _MAP_TILE_LOCK after a miss writes a new tile."""
    cap = MAP_TILE_CACHE_MB * 1024 * 1024
    try:
        entries, total = [], 0
        with os.scandir(MAP_TILE_CACHE_DIR) as it:
            for e in it:
                try:
                    if not e.is_file():
                        continue
                    st = e.stat()
                except OSError:
                    continue
                entries.append((st.st_mtime, st.st_size, e.path))
                total += st.st_size
        if total <= cap and len(entries) <= MAP_TILE_MAX_FILES:
            return
        entries.sort()                                   # oldest first
        i = 0
        while i < len(entries) and (total > cap or (len(entries) - i) > MAP_TILE_MAX_FILES):
            mt, sz, p = entries[i]
            try:
                os.remove(p)
                total -= sz
            except OSError:
                pass
            i += 1
    except FileNotFoundError:
        pass


# ---- per-bot "explored chunks" recorder + persistent tile store (Xaero-style) --------------
# A record toggle gates *capture*; the map's Explored layer always serves whatever is already
# stored, so turning recording OFF stops saving new ground but keeps past exploration visible.
# While a bot records, a daemon polls its loopback /viewer/map.png (the same top-down 1px/block
# render the live map uses) and composites each frame — skipping void (pure-black / unloaded)
# pixels — into a persistent per-bot lod0 tile pyramid (512 blocks = 512px, matching the satellite
# native tile). Per-bot maps, per-bot toggle. Compositing needs Pillow (python3-pil); without it
# the recorder is a no-op and the toggle only tracks intent.
EXPLORED_DIR = os.path.join(_AQ_DIR, "explored-map")
EXPLORED_TILE = 512
EXPLORED_POLL_S = 2.0
try:
    EXPLORED_CACHE_MB = max(0, int(os.environ.get("ABM_EXPLORED_MB", "512")))
except ValueError:
    EXPLORED_CACHE_MB = 512
EXPLORED_MAX_FILES = 40000
_EXPLORED_LOCK = threading.Lock()
_EXPLORED_RECORDERS = {}                       # bot name -> threading.Event (set() to stop)
_EXPLORED_STATE = os.path.join(EXPLORED_DIR, "_recording.json")
_EXPLORED_CFG_PATH = [None]                     # cfg path for recorder threads (set on first start / resume)
try:
    from PIL import Image, ImageChops
    _PIL_OK = True
except Exception:
    _PIL_OK = False


def _explored_safe(name):
    return re.sub(r"[^A-Za-z0-9._-]", "_", name or "bot")[:64]


def _explored_dim_id(s):
    s = (s or "").lower()
    return 1 if "nether" in s else 2 if "end" in s else 0


def _explored_tile_path(name, dim, lod, tx, ty):
    return os.path.join(EXPLORED_DIR, _explored_safe(name), str(int(dim)), str(int(lod)),
                        "%d_%d.png" % (int(tx), int(ty)))


def _explored_evict():
    """Trim EXPLORED_DIR to EXPLORED_CACHE_MB / EXPLORED_MAX_FILES (LRU by mtime), like _map_tile_evict."""
    cap = EXPLORED_CACHE_MB * 1024 * 1024
    entries, total = [], 0
    for root, _dirs, files in os.walk(EXPLORED_DIR):
        for fn in files:
            if not fn.endswith(".png"):
                continue
            p = os.path.join(root, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, p))
            total += st.st_size
    if total <= cap and len(entries) <= EXPLORED_MAX_FILES:
        return
    entries.sort()
    i = 0
    while i < len(entries) and (total > cap or (len(entries) - i) > EXPLORED_MAX_FILES):
        _mt, sz, p = entries[i]
        try:
            os.remove(p)
            total -= sz
        except OSError:
            pass
        i += 1


def _explored_composite(name, dim, png_bytes, cx, cz, size):
    """Paste one map.png frame (centered at world cx,cz, side px, 1px/block) into the bot's lod0 tiles.
    Pure-black pixels are void/unloaded and stay transparent, so the void ring around the currently
    loaded area never overwrites previously-saved ground. Tiles are 512-block, Z increases downward
    (matching the satellite pyramid + Leaflet's lat=Z convention)."""
    if not _PIL_OK:
        return
    try:
        frame = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    except Exception:
        return
    fw, fh = frame.size
    x0, z0 = cx - fw // 2, cz - fh // 2                 # world block at the frame's top-left pixel
    r, g, b = frame.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda p: 255 if p > 0 else 0)  # 255 = not void
    if not mask.getbbox():
        return
    T = EXPLORED_TILE
    tx0, tx1 = x0 // T, (x0 + fw - 1) // T              # // floors toward -inf: correct tile index for -coords
    tz0, tz1 = z0 // T, (z0 + fh - 1) // T
    touched = False
    with _EXPLORED_LOCK:
        for tx in range(tx0, tx1 + 1):
            for ty in range(tz0, tz1 + 1):
                wx0, wz0 = tx * T, ty * T               # this tile's world origin
                sx0, sz0 = max(x0, wx0), max(z0, wz0)
                sx1, sz1 = min(x0 + fw, wx0 + T), min(z0 + fh, wz0 + T)
                if sx1 <= sx0 or sz1 <= sz0:
                    continue
                box = (sx0 - x0, sz0 - z0, sx1 - x0, sz1 - z0)   # overlap region in frame pixels
                mcrop = mask.crop(box)
                if not mcrop.getbbox():                 # overlap is entirely void — nothing to write
                    continue
                fcrop = frame.crop(box)
                path = _explored_tile_path(name, dim, 0, tx, ty)
                tile = None
                try:
                    if os.path.exists(path):
                        tile = Image.open(path).convert("RGBA")
                except Exception:
                    tile = None
                if tile is None:
                    tile = Image.new("RGBA", (T, T), (0, 0, 0, 0))
                tile.paste(fcrop, (sx0 - wx0, sz0 - wz0), mcrop)
                try:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    tmp = path + ".tmp"
                    tile.save(tmp, "PNG")
                    os.replace(tmp, path)
                    touched = True
                except Exception:
                    pass
    if touched:
        try:
            _explored_evict()
        except Exception:
            pass


def _explored_recorder(name, stop):
    """Poll a recording bot's loopback map render and composite it into its explored tiles until stopped."""
    while not stop.is_set():
        try:
            inst = {}
            cfg_path = _EXPLORED_CFG_PATH[0]
            if cfg_path:
                try:
                    inst = (load_config(cfg_path).get("by_name") or {}).get(name) or {}
                except Exception:
                    inst = {}
            port = viewer_port_for(inst)
            if port and _PIL_OK:
                dim = 0
                try:
                    with urllib.request.urlopen("http://127.0.0.1:%d/viewer/state.json" % port, timeout=4) as rq:
                        stj = json.loads(rq.read().decode("utf-8", "replace"))
                    dim = _explored_dim_id(stj.get("dimension") or stj.get("dim") or stj.get("world"))
                except Exception:
                    pass
                try:
                    with urllib.request.urlopen(
                            "http://127.0.0.1:%d/viewer/map.png?size=%d" % (port, EXPLORED_TILE), timeout=6) as rq:
                        png = rq.read()
                        cx = int(rq.headers.get("X-Center-X", "0"))
                        cz = int(rq.headers.get("X-Center-Z", "0"))
                        size = int(rq.headers.get("X-Size", str(EXPLORED_TILE)))
                    _explored_composite(name, dim, png, cx, cz, size)
                except Exception:
                    pass
        except Exception:
            pass
        stop.wait(EXPLORED_POLL_S)


def _explored_recording_set():
    try:
        with open(_EXPLORED_STATE, encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()


def _explored_save_recording(s):
    try:
        os.makedirs(EXPLORED_DIR, exist_ok=True)
        tmp = _EXPLORED_STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(sorted(s), f)
        os.replace(tmp, _EXPLORED_STATE)
    except Exception:
        pass


def _explored_start(name):
    with _EXPLORED_LOCK:
        if name in _EXPLORED_RECORDERS:
            return
        ev = threading.Event()
        _EXPLORED_RECORDERS[name] = ev
    threading.Thread(target=_explored_recorder, args=(name, ev), daemon=True).start()


def _explored_stop(name):
    with _EXPLORED_LOCK:
        ev = _EXPLORED_RECORDERS.pop(name, None)
    if ev:
        ev.set()


def explored_set_record(name, on, cfg_path=None):
    if cfg_path:
        _EXPLORED_CFG_PATH[0] = cfg_path
    s = _explored_recording_set()
    if on:
        s.add(name)
        _explored_start(name)
    else:
        s.discard(name)
        _explored_stop(name)
    _explored_save_recording(s)


def explored_is_recording(name):
    with _EXPLORED_LOCK:
        return name in _EXPLORED_RECORDERS


def explored_resume_all(cfg_path):
    """Re-arm recorders for bots that were recording before an ABM restart."""
    _EXPLORED_CFG_PATH[0] = cfg_path
    if not _PIL_OK:
        return
    for n in _explored_recording_set():
        _explored_start(n)


# ---- per-bot map waypoints (named persistent markers dropped from the right-click menu) ----
WAYPOINTS_DIR = os.path.join(_AQ_DIR, "waypoints")


def _waypoints_path(name):
    return os.path.join(WAYPOINTS_DIR, _explored_safe(name) + ".json")


def waypoints_load(name):
    try:
        with open(_waypoints_path(name), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def waypoints_save(name, wps):
    os.makedirs(WAYPOINTS_DIR, exist_ok=True)
    tmp = _waypoints_path(name) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(wps[:500], f)                        # hard cap so a runaway can't grow unbounded
    os.replace(tmp, _waypoints_path(name))


_CF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
_CF_DL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"
_CF_BIN = ("/usr/local/bin/cloudflared", "/usr/bin/cloudflared")


class _ProcTunnel:
    """Base for providers that run a long-lived helper process we own. The process is spawned
    detached (its own session) so it survives manager restarts; on the next start() we *adopt*
    the running one (matched by pgrep) instead of respawning, keeping the public URL stable
    across selfupdates. Output is captured to a per-provider logfile we parse for the URL."""
    id = name = blurb = ""
    needs = []                       # [{key,label,secret,placeholder,help}]
    installable = True               # ABM can fetch/set this provider up itself
    bin_names = ()                   # absolute system paths to prefer
    bin_cache = ""                   # ~/.aquarius/<bin> fallback (auto-downloaded)
    download_url = None              # raw binary URL; override ensure_binary for archives
    url_re = None                    # regex to pull the public URL out of the logfile

    def __init__(self):
        self.lock = threading.Lock()
        self.url = None
        self.enabled = False
        self.error = None
        self.port = None
        self._mon = None
        self.logfile = os.path.join(_AQ_DIR, self.id + ".log")

    # ---- binary acquisition -------------------------------------------------
    def bin_path(self):
        for c in self.bin_names:
            if os.path.exists(c):
                return c
        w = shutil.which(os.path.basename(self.bin_cache))
        return w or self.bin_cache

    def installed(self):
        """Is the helper binary present (system or our cached copy)?"""
        p = self.bin_path()
        return bool(p) and os.path.exists(p)

    def install(self, conf=None):
        """Fetch the helper binary now (so 'choose a provider' can set it up before enabling).
        Returns True on success; on failure records self.error and returns False."""
        try:
            self.ensure_binary()
            return True
        except Exception as e:
            with self.lock:
                self.error = (self.name + " download failed: " + str(e))[:200]
            return False

    def ensure_binary(self):
        p = self.bin_path()
        if os.path.exists(p):
            return p
        if not self.download_url:
            raise RuntimeError(self.name + " isn't installed and can't be auto-downloaded.")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".dl"
        with urllib.request.urlopen(self.download_url, timeout=180) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        os.chmod(tmp, 0o755)
        os.replace(tmp, p)
        return p

    # ---- subclass hooks -----------------------------------------------------
    def argv(self, port, binp, conf):
        raise NotImplementedError

    def match_pat(self, port, conf):
        """pgrep -f pattern that uniquely identifies *our* running process for adopt/liveness."""
        raise NotImplementedError

    def stop_pat(self):
        """pkill -f pattern to tear our process(es) down. Must not match other providers."""
        raise NotImplementedError

    def preflight(self, binp, conf):
        """Return an error string to abort start (e.g. missing token), or None to proceed."""
        return None

    def url_now(self, conf):
        return self._url_from_log()

    # ---- shared lifecycle ---------------------------------------------------
    def _url_from_log(self):
        if not self.url_re:
            return None
        try:
            with open(self.logfile, "r", errors="replace", encoding="utf-8") as f:
                found = self.url_re.findall(f.read())
            return found[-1] if found else None
        except OSError:
            return None

    def _pid_for(self, port, conf):
        try:
            r = subprocess.run(["pgrep", "-f", self.match_pat(port, conf)],
                               capture_output=True, text=True, timeout=8)
            pids = [int(x) for x in r.stdout.split() if x.strip().isdigit()]
            return pids[0] if pids else None
        except Exception:
            return None

    def _spawn(self, port, binp, conf):
        os.makedirs(os.path.dirname(self.logfile), exist_ok=True)
        logf = open(self.logfile, "wb")          # truncate — only the current run's output lives here
        try:
            subprocess.Popen(self.argv(port, binp, conf), stdout=logf,
                             stderr=subprocess.STDOUT, start_new_session=True)
        finally:
            logf.close()

    def start(self, port, conf):
        with self.lock:
            self.enabled = True
            self.port = port
            self.error = None
        try:
            binp = self.ensure_binary()
        except Exception as e:
            with self.lock:
                self.error = str(e)[:200]
            return self.status(conf)
        err = self.preflight(binp, conf)
        if err:
            with self.lock:
                self.error = err[:200]
            return self.status(conf)
        # adopt an already-running process (survived a manager restart) instead of respawning
        if self._pid_for(port, conf) is None:
            try:
                self._spawn(port, binp, conf)
            except Exception as e:
                with self.lock:
                    self.error = str(e)[:200]
                return self.status(conf)
        with self.lock:
            self.url = self.url_now(conf)
            if self._mon is None or not self._mon.is_alive():
                self._mon = threading.Thread(target=self._monitor, args=(conf,), daemon=True)
                self._mon.start()
        return self.status(conf)

    def stop(self):
        with self.lock:
            self.enabled = False
            self.url = None
        try:
            subprocess.run(["pkill", "-f", self.stop_pat()], timeout=8)
        except Exception:
            pass
        try:
            os.remove(self.logfile)
        except OSError:
            pass
        return {"enabled": False, "running": False, "url": None, "error": None}

    def status(self, conf):
        with self.lock:
            port, enabled, url, err = self.port, self.enabled, self.url, self.error
        running = bool(enabled and self._pid_for(port, conf))
        if running and not url:                  # lazily refresh (e.g. after adopt-on-restart)
            url = self.url_now(conf)
            if url:
                with self.lock:
                    self.url = url
        return {"enabled": enabled, "running": running, "url": url, "error": err}

    def _monitor(self, conf):
        """Keep self.url fresh; relaunch if our process dies while still enabled."""
        while True:
            with self.lock:
                enabled, port = self.enabled, self.port
            if not enabled:
                return
            u = self.url_now(conf)
            if u:
                with self.lock:
                    self.url = u
            if self._pid_for(port, conf) is None:
                with self.lock:
                    if not self.enabled:
                        return
                    self.url = None
                try:
                    self._spawn(port, self.bin_path(), conf)
                except Exception:
                    pass
                time.sleep(3)
            time.sleep(2)


class CloudflareQuick(_ProcTunnel):
    id = "cloudflare-quick"
    name = "Cloudflare Quick Tunnel"
    blurb = ("No account, no domain — one click. You get a random https://….trycloudflare.com "
             "address. It changes whenever the tunnel restarts (e.g. after a reboot), so create "
             "links fresh when you need them.")
    needs = []
    bin_names = _CF_BIN
    bin_cache = os.path.join(_AQ_DIR, "cloudflared")
    download_url = _CF_DL
    url_re = _CF_URL_RE

    def argv(self, port, binp, conf):
        return [binp, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]

    def match_pat(self, port, conf):
        return f"cloudflared .*--url http://127.0.0.1:{port}"

    def stop_pat(self):
        return "cloudflared tunnel --no-autoupdate --url"


class CloudflareNamed(_ProcTunnel):
    id = "cloudflare-named"
    name = "Cloudflare Tunnel (your domain)"
    blurb = ("Stable custom hostname on a domain you own. In the Cloudflare Zero Trust dashboard "
             "create a tunnel, add a Public Hostname routing to http://127.0.0.1:<this port>, then "
             "paste the tunnel token + that hostname here. Survives reboots; valid cert.")
    needs = [
        {"key": "token", "label": "Tunnel token", "secret": True,
         "help": "Zero Trust → Networks → Tunnels → your tunnel → Configure → copy the token "
                 "(the long string in the install command)."},
        {"key": "hostname", "label": "Public hostname", "secret": False,
         "placeholder": "bots.example.com",
         "help": "The Public Hostname you routed this tunnel to (it must point at "
                 "http://127.0.0.1:<this dashboard's port>)."},
    ]
    bin_names = _CF_BIN
    bin_cache = os.path.join(_AQ_DIR, "cloudflared")
    download_url = _CF_DL

    def argv(self, port, binp, conf):
        return [binp, "tunnel", "--no-autoupdate", "run", "--token", _b64dec(conf.get("token", ""))]

    def match_pat(self, port, conf):
        return "cloudflared tunnel .*run --token"

    def stop_pat(self):
        return "cloudflared tunnel .*run --token"

    def url_now(self, conf):
        h = (conf.get("hostname") or "").strip().replace("https://", "").replace("http://", "").strip("/")
        return ("https://" + h) if h else None

    def preflight(self, binp, conf):
        if not _b64dec(conf.get("token", "")):
            return "Paste your Cloudflare tunnel token first."
        if not (conf.get("hostname") or "").strip():
            return "Enter the public hostname you configured for this tunnel."
        return None


class Ngrok(_ProcTunnel):
    id = "ngrok"
    name = "ngrok"
    blurb = ("Free account + authtoken. Reserve one free static domain (*.ngrok-free.app) in the "
             "ngrok dashboard so the address stays the same across restarts. NA + EU regions.")
    needs = [
        {"key": "authtoken", "label": "ngrok authtoken", "secret": True,
         "help": "ngrok dashboard → Your Authtoken."},
        {"key": "domain", "label": "Static domain", "secret": False,
         "placeholder": "your-name.ngrok-free.app",
         "help": "Reserve a free static domain in the ngrok dashboard (Universal Gateway → Domains) "
                 "and paste it here. Leave blank for a random URL that changes each restart."},
    ]
    bin_names = ("/usr/local/bin/ngrok", "/usr/bin/ngrok")
    bin_cache = os.path.join(_AQ_DIR, "ngrok")
    _DL = "https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-linux-amd64.tgz"

    def ensure_binary(self):
        p = self.bin_path()
        if os.path.exists(p):
            return p
        os.makedirs(os.path.dirname(p), exist_ok=True)
        import tarfile, io
        with urllib.request.urlopen(self._DL, timeout=180) as r:
            data = r.read()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            member = next((m for m in t.getmembers() if os.path.basename(m.name) == "ngrok"), None)
            if member is None:
                raise RuntimeError("ngrok binary not found in download archive")
            with t.extractfile(member) as src, open(p + ".dl", "wb") as f:
                shutil.copyfileobj(src, f)
        os.chmod(p + ".dl", 0o755)
        os.replace(p + ".dl", p)
        return p

    def argv(self, port, binp, conf):
        a = [binp, "http", "--log", "stdout", "--log-format", "logfmt"]
        dom = (conf.get("domain") or "").strip().replace("https://", "").replace("http://", "").strip("/")
        if dom:
            a += ["--url", "https://" + dom]
        a += [str(port)]
        return a

    def match_pat(self, port, conf):
        return f"ngrok http .* {port}$"

    def stop_pat(self):
        return "ngrok http "

    def preflight(self, binp, conf):
        tok = _b64dec(conf.get("authtoken", ""))
        if not tok:
            return "Paste your ngrok authtoken first."
        try:
            subprocess.run([binp, "config", "add-authtoken", tok], capture_output=True, timeout=20)
        except Exception as e:
            return "ngrok authtoken setup failed: " + str(e)[:120]
        return None

    def url_now(self, conf):
        dom = (conf.get("domain") or "").strip().replace("https://", "").replace("http://", "").strip("/")
        if dom:
            return "https://" + dom
        try:                                      # random URL — read it from ngrok's local API
            with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=4) as r:
                d = json.load(r)
            for t in d.get("tunnels", []):
                if (t.get("public_url") or "").startswith("https"):
                    return t["public_url"]
        except Exception:
            pass
        return None


class Tailscale:
    """Tailscale Funnel — ABM installs and runs it itself, no root required. We download the static
    Linux binaries into ~/.aquarius and run `tailscaled` in **userspace-networking** mode against our
    own socket/state dir (so it needs no /dev/net/tun and no system service). The user signs in once
    via a login URL we surface; tailscaled then persists that login + the funnel config across
    reboots, giving a stable https://<machine>.<tailnet>.ts.net with a valid cert."""
    id = "tailscale"
    name = "Tailscale Funnel"
    blurb = ("Free, no domain. ABM installs Tailscale for you (no root) and runs it in userspace; you "
             "sign in once via a link, then get a stable https://<machine>.<tailnet>.ts.net address "
             "with a valid cert that survives reboots. The best set-and-forget option without a domain.")
    needs = []
    installable = True
    _PKGS = "https://pkgs.tailscale.com/stable/"
    _STATE = os.path.join(_AQ_DIR, "ts-state")
    _SOCK = os.path.join(_AQ_DIR, "tailscaled.sock")
    _LOG = os.path.join(_AQ_DIR, "tailscaled.log")
    _FLOG = os.path.join(_AQ_DIR, "ts-funnel.log")

    _FUNNEL_URL_RE = re.compile(r"https://login\.tailscale\.com/f/funnel\S*")

    def __init__(self):
        self.lock = threading.Lock()
        self.enabled = False
        self.error = None
        self.auth_url = None
        self.funnel_url = None          # tailnet "enable Funnel" URL (a separate one-time step)
        self.port = None
        self._mon = None
        self._worker = None
        self.installing = False
        self._last_funnel_try = 0.0

    def _bin(self, name):
        for c in ("/usr/bin/" + name, "/usr/local/bin/" + name):
            if os.path.exists(c):
                return c
        w = shutil.which(name)
        return w or os.path.join(_AQ_DIR, name)

    def installed(self):
        return os.path.exists(self._bin("tailscale")) and os.path.exists(self._bin("tailscaled"))

    def install(self, conf=None):
        """Download the static tailscale + tailscaled binaries into ~/.aquarius (no root)."""
        if self.installed():
            return True
        import tarfile, io
        try:
            with urllib.request.urlopen(self._PKGS + "?mode=json", timeout=30) as r:
                meta = json.load(r)
            fname = (meta.get("Tarballs") or {}).get("amd64")
            if not fname:
                raise RuntimeError("could not resolve the latest Tailscale version")
            with urllib.request.urlopen(self._PKGS + fname, timeout=300) as r:
                data = r.read()
            os.makedirs(_AQ_DIR, exist_ok=True)
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
                for want in ("tailscale", "tailscaled"):
                    m = next((x for x in t.getmembers()
                              if os.path.basename(x.name) == want and x.isfile()), None)
                    if not m:
                        raise RuntimeError(want + " not found in the Tailscale archive")
                    dst = os.path.join(_AQ_DIR, want)
                    with t.extractfile(m) as src, open(dst + ".dl", "wb") as f:
                        shutil.copyfileobj(src, f)
                    os.chmod(dst + ".dl", 0o755)
                    os.replace(dst + ".dl", dst)
            with self.lock:
                self.error = None
            return True
        except Exception as e:
            with self.lock:
                self.error = ("Tailscale install failed: " + str(e))[:200]
            return False

    def _daemon_pid(self):
        try:
            r = subprocess.run(["pgrep", "-f", "tailscaled .*" + re.escape(self._SOCK)],
                               capture_output=True, text=True, timeout=8)
            pids = [int(x) for x in r.stdout.split() if x.strip().isdigit()]
            return pids[0] if pids else None
        except Exception:
            return None

    def _ensure_daemon(self):
        if not self.installed():
            return False
        if self._daemon_pid():
            return True
        os.makedirs(self._STATE, exist_ok=True)
        logf = open(self._LOG, "ab")
        try:
            subprocess.Popen([self._bin("tailscaled"), "--tun=userspace-networking",
                              "--statedir=" + self._STATE, "--socket=" + self._SOCK],
                             stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        finally:
            logf.close()
        for _ in range(24):                     # wait briefly for the control socket
            if os.path.exists(self._SOCK):
                break
            time.sleep(0.25)
        return True

    def _ts_args(self, *a):
        return [self._bin("tailscale"), "--socket=" + self._SOCK] + list(a)

    def _status_json(self):
        try:
            r = subprocess.run(self._ts_args("status", "--json"), capture_output=True, text=True, timeout=10)
            return json.loads(r.stdout or "{}")
        except Exception:
            return {}

    def _funnel_on(self, dn):
        try:
            r = subprocess.run(self._ts_args("funnel", "status"), capture_output=True, text=True, timeout=10)
            return bool(dn) and dn in ((r.stdout or "") + (r.stderr or ""))
        except Exception:
            return False

    def status(self, conf):
        if not self.installed():
            return {"enabled": self.enabled, "running": False, "url": None, "installed": False,
                    "error": self.error or "Not set up yet — choose Set up to install Tailscale."}
        if not self._daemon_pid():
            return {"enabled": self.enabled, "running": False, "url": None, "installed": True,
                    "error": self.error}
        d = self._status_json()
        state = d.get("BackendState")
        if state in (None, "NoState", "NeedsLogin"):
            return {"enabled": self.enabled, "running": False, "url": None, "installed": True,
                    "needs_login": True, "auth_url": self.auth_url,
                    "error": self.error or "Sign in to Tailscale to finish (open the link below)."}
        dn = ((d.get("Self") or {}).get("DNSName") or "").rstrip(".")
        url = ("https://" + dn) if dn else None
        on = self._funnel_on(dn)                # operational truth; _ShareManager ANDs with settings.enabled
        if on:                                  # live — drop any stale enable-Funnel guidance
            with self.lock:
                self.funnel_url = None
                if self.error and "Funnel" in self.error:
                    self.error = None
        else:
            self._read_funnel_log()             # refresh the enable URL if the tailnet hasn't enabled Funnel
        out = {"enabled": self.enabled, "running": bool(on), "url": url if on else None,
               "installed": True, "error": self.error}
        if not on and self.funnel_url:          # signed in, but the tailnet must enable Funnel (one-time)
            out["needs_funnel"] = True
            out["funnel_url"] = self.funnel_url
        return out

    def start(self, port, conf):
        # NON-BLOCKING: everything slow (download, daemon, `tailscale up`, funnel) runs in a background
        # worker so the HTTP request returns instantly; the UI polls status for progress/login/URL.
        with self.lock:
            self.enabled = True
            self.error = None
            self.port = port
        self._start_worker()
        return self.status(conf)

    def _start_worker(self):
        with self.lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(target=self._run, daemon=True)
            self._worker.start()

    def _run(self):
        if not self.installed():
            with self.lock:
                self.installing = True
            try:
                ok = self.install()
            finally:
                with self.lock:
                    self.installing = False
            if not ok:
                return
        self._ensure_daemon()
        d = self._status_json()
        if d.get("BackendState") in (None, "NoState", "NeedsLogin"):
            # kick off login and capture the auth URL for the UI (returns after the short timeout)
            try:
                r = subprocess.run(self._ts_args("up", "--hostname=aquarius-bots", "--timeout=8s"),
                                   capture_output=True, text=True, timeout=25)
                out = (r.stderr or "") + (r.stdout or "")
                mu = re.search(r"https://login\.tailscale\.com/\S+", out)
                if mu:
                    with self.lock:
                        self.auth_url = mu.group(0)
            except Exception:
                pass
        self._monitor()        # loops while enabled: brings the funnel up once signed in

    def _kill_stale_funnel(self):
        try:
            subprocess.run(["pkill", "-f", "tailscale .*funnel --bg"], timeout=6)
        except Exception:
            pass

    def _funnel_running(self):
        try:
            r = subprocess.run(["pgrep", "-f", "tailscale .*funnel --bg"],
                               capture_output=True, text=True, timeout=6)
            return any(x.strip().isdigit() for x in r.stdout.split())
        except Exception:
            return False

    def _funnel_up(self, port):
        """Spawn `tailscale funnel --bg <port>` DETACHED, capturing its output. We don't wait on it:
        the first run blocks for a long time provisioning the HTTPS cert, and if the tailnet hasn't
        enabled Funnel it prints an enable URL — both are read from the log, never via a blocking
        timeout (which is what produced the old "command timed-out")."""
        self._kill_stale_funnel()              # never let attempts pile up
        with self.lock:
            self._last_funnel_try = time.time()
        try:
            logf = open(self._FLOG, "wb")      # truncate — only this attempt's output matters
            try:
                subprocess.Popen(self._ts_args("funnel", "--bg", str(port)),
                                 stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
            finally:
                logf.close()
        except Exception as e:
            with self.lock:
                self.error = str(e)[:200]

    def _read_funnel_log(self):
        """Pull the 'enable Funnel' URL out of the funnel attempt's log, if the tailnet hasn't enabled it."""
        try:
            with open(self._FLOG, "r", errors="replace", encoding="utf-8") as f:
                out = f.read()
        except OSError:
            return None
        mu = self._FUNNEL_URL_RE.search(out)
        if mu:
            with self.lock:
                self.funnel_url = mu.group(0)
                self.error = ("Funnel isn't enabled on your tailnet yet — open the “Enable Funnel” "
                              "link below (one-time, in your Tailscale admin console).")
            return mu.group(0)
        return None

    def _monitor(self):
        """While enabled and signed in, bring the funnel up automatically. Spawns at most one funnel
        attempt at a time and backs off — Funnel needs a one-time tailnet enable + a slow first cert."""
        while True:
            with self.lock:
                enabled, port, last = self.enabled, self.port, self._last_funnel_try
            if not enabled:
                return
            d = self._status_json()
            if d.get("BackendState") == "Running":
                dn = ((d.get("Self") or {}).get("DNSName") or "").rstrip(".")
                if dn and self._funnel_on(dn):
                    with self.lock:               # we're live — clear any stale guidance
                        self.funnel_url = None
                        self.error = None
                else:
                    self._read_funnel_log()        # surface the enable URL if it was printed
                    if not self._funnel_running() and (time.time() - last) > 15:
                        self._funnel_up(port)
            time.sleep(6)

    def stop(self):
        with self.lock:
            self.enabled = False
        if self.installed() and self._daemon_pid():
            try:
                subprocess.run(self._ts_args("funnel", "--bg", "off"), capture_output=True, timeout=15)
            except Exception:
                try:
                    subprocess.run(self._ts_args("funnel", "reset"), capture_output=True, timeout=15)
                except Exception:
                    pass
        return {"enabled": False, "running": False, "url": None, "error": None}


class CustomUrl:
    """Bring-your-own: the dashboard is already exposed at a public HTTPS address (Caddy, nginx,
    a domain, …). We run nothing — just record the URL so share links build against it."""
    id = "custom"
    name = "My own domain / reverse proxy"
    blurb = ("You already serve this dashboard at a public HTTPS address (Caddy, nginx, a domain). "
             "Tell ABM that address and it builds share links from it. ABM runs nothing here.")
    needs = [
        {"key": "url", "label": "Public base URL", "secret": False,
         "placeholder": "https://bots.example.com",
         "help": "The HTTPS address this dashboard is reachable at from outside — no trailing path."},
    ]
    installable = False              # nothing to install — you bring the URL

    def __init__(self):
        self.enabled = False

    def installed(self):
        return True

    def _url(self, conf):
        return (conf.get("url") or "").strip().rstrip("/")

    def start(self, port, conf):
        self.enabled = True
        u = self._url(conf)
        return {"enabled": True, "running": bool(u), "url": u or None,
                "error": None if u else "Enter your public URL."}

    def stop(self):
        self.enabled = False
        return {"enabled": False, "running": False, "url": None, "error": None}

    def status(self, conf):
        # report operational truth (a URL is configured); _ShareManager ANDs with the settings flag
        u = self._url(conf)
        return {"enabled": self.enabled, "running": bool(u), "url": u or None, "error": None}


class _ShareManager:
    """Owns the provider instances, tracks which one settings.public_share selects, and dispatches
    start/stop/status. Feeds the active provider's public URL to share_base_url()."""
    def __init__(self):
        provs = (CloudflareQuick(), Tailscale(), Ngrok(), CloudflareNamed(), CustomUrl())
        self.providers = {p.id: p for p in provs}
        self.order = [p.id for p in provs]
        self._last_active = None
        self._installing = set()        # provider ids whose (async) install is in flight

    def install_async(self, cfg, pid):
        """Kick off a provider install in the background (downloads can take many seconds — never block
        the HTTP request on them). Returns immediately; status()/catalog() report installing=True until done."""
        prov = self.providers.get(pid)
        if not prov or pid in self._installing:
            return
        conf = self.conf_for(cfg, pid)
        self._installing.add(pid)
        def _do():
            try:
                prov.install(conf)
            finally:
                self._installing.discard(pid)
        threading.Thread(target=_do, daemon=True).start()

    def _ps(self, cfg):
        return (cfg["raw"].get("settings", {}) or {}).get("public_share", {}) or {}

    def active_id(self, cfg):
        pid = self._ps(cfg).get("provider") or "cloudflare-quick"
        return pid if pid in self.providers else "cloudflare-quick"

    def conf_for(self, cfg, pid):
        return ((self._ps(cfg).get("providers", {}) or {}).get(pid, {}) or {})

    def enabled(self, cfg):
        return bool(self._ps(cfg).get("enabled"))

    def status(self, cfg):
        pid = self.active_id(cfg)
        p = self.providers[pid]
        st = p.status(self.conf_for(cfg, pid))
        st["provider"] = pid
        st["enabled"] = self.enabled(cfg)
        st["running"] = bool(st.get("running") and self.enabled(cfg))
        st["installing"] = (pid in self._installing) or bool(getattr(p, "installing", False))
        return st

    def _public_conf(self, p, conf):
        d = {}
        for n in getattr(p, "needs", []):
            if n.get("secret"):
                d[n["key"] + "_set"] = bool(conf.get(n["key"]))
            else:
                d[n["key"]] = conf.get(n["key"]) or ""
        return d

    def catalog(self, cfg):
        out = []
        for pid in self.order:
            p = self.providers[pid]
            try:
                inst = p.installed()
            except Exception:
                inst = True
            out.append({"id": pid, "name": p.name, "blurb": p.blurb,
                        "needs": [dict(n) for n in getattr(p, "needs", [])],
                        "installable": bool(getattr(p, "installable", True)),
                        "installed": bool(inst),
                        "installing": (pid in self._installing) or bool(getattr(p, "installing", False)),
                        "config": self._public_conf(p, self.conf_for(cfg, pid))})
        return out

    def reconcile(self, cfg, port, restart_active=False):
        """Bring reality in line with settings: stop the provider we switched away from, then
        start/stop the active one per the enabled flag. restart_active forces a stop+start (used
        after a config change so a new domain/token actually takes effect)."""
        active = self.active_id(cfg)
        if self._last_active and self._last_active != active:
            try:
                self.providers[self._last_active].stop()
            except Exception:
                pass
        self._last_active = active
        p = self.providers[active]
        if not self.enabled(cfg):
            return p.stop()
        if restart_active:
            try:
                p.stop()
            except Exception:
                pass
        return p.start(port, self.conf_for(cfg, active))

    def base_url(self, cfg, fallback):
        if not self.enabled(cfg):
            return fallback
        st = self.status(cfg)
        return st["url"] if st.get("running") and st.get("url") else fallback


SHARE = _ShareManager()


def share_base_url(handler):
    """Public base URL for share links: the active exposure provider's URL if it's up, else the
    owner's current scheme+host (works when they're already on a public access mode)."""
    proto = handler.headers.get("X-Forwarded-Proto") or "http"
    host = handler.headers.get("Host") or "this-host"
    fallback = f"{proto}://{host}"
    try:
        cfg = handler._cfg()
    except Exception:
        return fallback
    return SHARE.base_url(cfg, fallback)


# ---------------------------------------------------------------------------
# Connection info  (for the dashboard's reconnect panel + tunnel shortcut)
# ---------------------------------------------------------------------------

_PUBLIC_IP_CACHE = None


def public_ip():
    """Best-effort public IP of this VPS (cached). '' if it can't be determined."""
    global _PUBLIC_IP_CACHE
    if _PUBLIC_IP_CACHE is not None:
        return _PUBLIC_IP_CACHE
    ip = ""
    try:
        import urllib.request
        req = urllib.request.Request("https://api.ipify.org",
                                     headers={"User-Agent": "aquarius-bot-manager"})
        with urllib.request.urlopen(req, timeout=5) as r:
            ip = r.read().decode().strip()
    except Exception:
        ip = ""
    _PUBLIC_IP_CACHE = ip
    return ip


def _run_user():
    return (os.environ.get("SUDO_USER") or os.environ.get("USER")
            or os.environ.get("USERNAME") or getpass.getuser() or "ubuntu")


def reconnect_script(ostype, ip, user, port):
    """Generate a one-double-click reconnect helper for the user's LOCAL machine:
    open the SSH tunnel to the VPS, then open the dashboard in a browser.
    Returns (filename, mimetype, text)."""
    ip = (ip or "").strip() or "YOUR_VPS_IP"
    user = (user or _run_user()).strip()
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = 8765
    fwd = f"{port}:127.0.0.1:{port}"
    url = f"http://localhost:{port}"
    if ostype == "windows":
        text = ("@echo off\r\n"
                "REM Aquarius Bot Manager - reconnect (open SSH tunnel + dashboard)\r\n"
                f'start "" ssh -N -L {fwd} {user}@{ip}\r\n'
                "timeout /t 2 >nul\r\n"
                f'start "" {url}\r\n')
        return "reconnect-aquarius.bat", "application/octet-stream", text
    # mac (.command) and linux (.sh) share a body; opener differs
    opener = "open" if ostype == "mac" else "xdg-open"
    name = "reconnect-aquarius.command" if ostype == "mac" else "reconnect-aquarius.sh"
    text = ("#!/bin/bash\n"
            "# Aquarius Bot Manager - reconnect (open SSH tunnel + dashboard)\n"
            f"ssh -fNL {fwd} {user}@{ip} 2>/dev/null || true\n"
            "sleep 1\n"
            f"{opener} {url} >/dev/null 2>&1 &\n")
    return name, "application/octet-stream", text


def multi_reconnect_script(ostype, conn, nodes):
    """A launcher that opens one SSH tunnel per box (the controller + each node) on
    distinct local ports and opens every dashboard — the direct-access fallback for
    when the controller itself isn't up. Returns (filename, mimetype, text)."""
    cip = (conn.get("ip") or "").strip() or "CONTROLLER_VPS_IP"
    cuser = (conn.get("user") or _run_user()).strip()
    try:
        base = int(conn.get("port") or 8765)
    except (TypeError, ValueError):
        base = 8765
    # rows: (user, host, ssh_port, remote_port, local_port)
    rows = [(cuser, cip, 22, base, base)]
    lp = base
    for n in nodes:
        lp += 1
        rows.append((n.get("ssh_user") or "ubuntu", n.get("ssh_host") or "NODE_IP",
                     int(n.get("ssh_port") or 22), int(n.get("remote_port") or 8765), lp))
    if ostype == "windows":
        out = ["@echo off",
               "REM Aquarius Bot Manager - open every box's tunnel + dashboard"]
        for u, h, sp, rp, l in rows:
            out.append(f'start "" ssh -N -p {sp} -L {l}:127.0.0.1:{rp} {u}@{h}')
        out.append("timeout /t 2 >nul")
        for u, h, sp, rp, l in rows:
            out.append(f'start "" http://localhost:{l}')
        return "reconnect-all-aquarius.bat", "application/octet-stream", "\r\n".join(out) + "\r\n"
    opener = "open" if ostype == "mac" else "xdg-open"
    name = "reconnect-all-aquarius.command" if ostype == "mac" else "reconnect-all-aquarius.sh"
    out = ["#!/bin/bash", "# Aquarius Bot Manager - open every box's tunnel + dashboard"]
    for u, h, sp, rp, l in rows:
        out.append(f"ssh -fNL {l}:127.0.0.1:{rp} -p {sp} {u}@{h} 2>/dev/null || true")
    out.append("sleep 1")
    for u, h, sp, rp, l in rows:
        out.append(f"{opener} http://localhost:{l} >/dev/null 2>&1 &")
    return name, "application/octet-stream", "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Multi-VPS controller: node registry + SSH tunnels
# ---------------------------------------------------------------------------
# A "node" is another box running the manager. The controller keeps an SSH tunnel
# (ssh -N -L <local_port>:127.0.0.1:<remote_port>) to each node so it can reach the
# node's manager over loopback, then proxies/aggregates it. Nodes stay bound to
# 127.0.0.1 and are never exposed publicly — the SSH key is the only way in.

DEFAULT_NODES = (os.environ.get("ABM_NODES_CONFIG")
                 or os.path.join(SCRIPT_DIR, "nodes.json"))
_LOCAL_PORT_BASE = 8801          # controller-side loopback ports start here


def _b64enc(t):
    """Obfuscate-at-rest (base64). NOT encryption — just not eyeball-plaintext."""
    t = (t or "").strip()
    return "b64:" + base64.b64encode(t.encode()).decode() if t else ""


def _b64dec(s):
    s = s or ""
    if s.startswith("b64:"):
        try:
            return base64.b64decode(s[4:]).decode()
        except Exception:
            return ""
    return s


def load_nodes(path=DEFAULT_NODES):
    if not os.path.exists(path):
        return {"_path": path, "nodes": [], "settings": {}}
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    raw.setdefault("nodes", [])
    raw.setdefault("settings", {})
    raw["_path"] = path
    return raw


def do_token_saved(reg):
    """The DigitalOcean API token (decoded), or '' if none saved."""
    return _b64dec(reg.get("settings", {}).get("do_token", ""))


def set_do_token(reg, token):
    reg.setdefault("settings", {})["do_token"] = _b64enc(token)
    save_nodes(reg)


def make_backup(cfg):
    """A portable bundle of this box's configs (instances + connected nodes). Includes
    secrets so a restore is complete — the downloaded file is sensitive."""
    bundle = {"abm_backup": 1, "version": __version__, "created": time.time(),
              "host": socket.gethostname(), "files": {}}
    try:
        with open(cfg["path"], encoding="utf-8") as f:
            bundle["files"]["instances.json"] = json.load(f)
    except Exception:
        bundle["files"]["instances.json"] = cfg.get("raw")
    if os.path.exists(DEFAULT_NODES):
        try:
            with open(DEFAULT_NODES, encoding="utf-8") as f:
                bundle["files"]["nodes.json"] = json.load(f)
        except Exception:
            pass
    return bundle


def restore_backup(cfg, bundle):
    """Write configs from a backup bundle after snapshotting the current files
    (.pre-restore-<ts>.bak alongside them). Returns a summary."""
    if not isinstance(bundle, dict) or not bundle.get("abm_backup"):
        raise ValueError("not an Aquarius Bot Manager backup file")
    files = bundle.get("files") or {}
    if not files:
        raise ValueError("backup contains no files")
    ts = time.strftime("%Y%m%d-%H%M%S")
    written = []
    for fname, dest in (("instances.json", cfg["path"]), ("nodes.json", DEFAULT_NODES)):
        if fname not in files:
            continue
        if os.path.exists(dest):
            try:
                shutil.copy2(dest, f"{dest}.pre-restore-{ts}.bak")
            except Exception:
                pass
        tmp = dest + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(files[fname], f, indent=2)
        os.replace(tmp, dest)
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
        written.append(fname)
    return {"restored": written, "snapshot_suffix": f".pre-restore-{ts}.bak"}


def save_nodes(reg):
    path = reg["_path"]
    out = {k: v for k, v in reg.items() if not k.startswith("_")}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    os.replace(tmp, path)
    try:                          # creds at rest — restrict perms (best-effort; no-op on Windows)
        os.chmod(path, 0o600)
    except OSError:
        pass


def find_node(reg, name):
    for n in reg["nodes"]:
        if n.get("name") == name:
            return n
    return None


def node_creds(node):
    """Decoded (user, pass) the controller presents to the node's manager when it
    enforces auth. Empty user => the node runs open behind its tunnel."""
    return node.get("basic_user") or "", _b64dec(node.get("basic_pass"))


def _assign_local_port(reg):
    used = {n.get("local_port") for n in reg["nodes"]}
    p = _LOCAL_PORT_BASE
    while p in used:
        p += 1
    return p


def add_node(reg, name, ssh_host, ssh_user="ubuntu", ssh_port=22, remote_port=8765,
             ssh_key=None, basic_user=None, basic_pass=None, local_port=None):
    name = (name or "").strip()
    if not name:
        raise ValueError("node name is required")
    if not (ssh_host or "").strip():
        raise ValueError("ssh_host is required")
    if find_node(reg, name):
        raise ValueError(f"node already exists: {name}")
    node = {
        "name": name,
        "ssh_host": ssh_host.strip(),
        "ssh_user": (ssh_user or "ubuntu").strip(),
        "ssh_port": int(ssh_port or 22),
        "remote_port": int(remote_port or 8765),
        "local_port": int(local_port) if local_port else _assign_local_port(reg),
    }
    if ssh_key:
        node["ssh_key"] = ssh_key.strip()
    if basic_user:
        node["basic_user"] = basic_user.strip()
    if basic_pass:
        node["basic_pass"] = _b64enc(basic_pass)
    reg["nodes"].append(node)
    save_nodes(reg)
    return node


def set_node_label(reg, name, label):
    """Set (or clear) a node's friendly display name. The registry `name` key — used by
    tunnels, targeting and selection — is left untouched. Returns the cleaned label."""
    node = find_node(reg, name)
    if not node:
        raise ValueError(f"no such box: {name}")
    label = clean_box_label(label, default="")
    if label and label != node.get("name"):
        node["label"] = label
    else:
        node.pop("label", None)          # blank or same-as-name => no override
    save_nodes(reg)
    return node.get("label") or node.get("name")


def remove_node(reg, name):
    n = find_node(reg, name)
    if not n:
        raise ValueError(f"no such node: {name}")
    reg["nodes"] = [x for x in reg["nodes"] if x.get("name") != name]
    save_nodes(reg)
    return n


def node_public_view(node, tunnels=None):
    """Registry row for the UI/CLI — never echoes the stored credential."""
    u, _ = node_creds(node)
    row = {
        "name": node.get("name"),
        "label": node.get("label") or node.get("name"),
        "ssh_host": node.get("ssh_host"),
        "ssh_user": node.get("ssh_user"),
        "ssh_port": node.get("ssh_port", 22),
        "remote_port": node.get("remote_port", 8765),
        "local_port": node.get("local_port"),
        "has_creds": bool(u),
        "do": bool(node.get("do_droplet_id")),
    }
    if tunnels is not None:
        st = tunnels.status().get(node.get("name"))
        row["tunnel"] = st or {"alive": False, "pid": None}
    return row


def node_request(node, method, path, body=None, timeout=10):
    """HTTP to a node's manager over its loopback tunnel, adding the node's
    Basic-auth creds when configured. Raises on transport/HTTP error."""
    port = node["local_port"]
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json", "User-Agent": "abm-controller"}
    u, pw = node_creds(node)
    if u:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{u}:{pw}".encode()).decode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw else {}


CONTROLLER_ROW = "(this box)"          # the controller's own row name in the Fleet view

# ---------------------------------------------------------------------------
# cross-box file transfer (scp over the controller's stored SSH creds)
# ---------------------------------------------------------------------------

# A box id of "" / one of these aliases means the controller's own filesystem;
# anything else is a registered node name.
_LOCAL_BOX_IDS = ("", "local", "controller", "this", CONTROLLER_ROW)


def _is_local_box(box):
    return (box or "") in _LOCAL_BOX_IDS


def _scp_opts(node):
    """scp option list for a node, mirroring the tunnel's SSH conventions
    (note: scp wants -P for the port and -i for the key)."""
    opts = ["-o", "ConnectTimeout=15",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "BatchMode=yes",
            "-P", str(node.get("ssh_port", 22))]
    if node.get("ssh_key"):
        opts += ["-i", node["ssh_key"]]
    return opts


def _scp_remote(node, path):
    return f"{node.get('ssh_user', 'ubuntu')}@{node['ssh_host']}:{path}"


def _run_scp(args, timeout):
    cmd = ["scp", "-r", "-q", "-p"] + args
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError("transfer timed out")
    except FileNotFoundError:
        raise ValueError("scp not found on the controller (install openssh-client)")
    if r.returncode != 0:
        msg = (r.stdout.decode(errors="replace").strip() or f"scp exited {r.returncode}")
        raise ValueError("transfer failed: " + msg[:600])


def _node_roots(node):
    """A node's file-manager roots (asked over its tunnel), for jailing the remote side."""
    try:
        return node_request(node, "GET", "/api/files", timeout=8).get("roots") or []
    except Exception as e:
        raise ValueError(f"couldn't reach box '{node['name']}' to check its allowed roots: {e}")


def _jail_remote(node, path):
    """Best-effort jail of a remote path to the node's roots. scp bypasses the node's
    manager (it writes over raw SSH), so this is a guard against accidents rather than a
    hard boundary — the controller already holds full SSH to the box. Symlinks on the
    node aren't resolved here (no realpath without another round-trip)."""
    if not path:
        raise ValueError("path required")
    # remote boxes are Linux: normalize as POSIX so this is correct regardless of the
    # controller's own OS (and so the path scp sees keeps forward slashes).
    norm = posixpath.normpath(path.replace("\\", "/"))
    for r in _node_roots(node):
        rr = posixpath.normpath(r)
        if norm == rr or norm.startswith(rr + "/"):
            return norm
    raise ValueError(f"path is outside box '{node['name']}'s allowed roots")


def box_roots(cfg, reg, box):
    """The file-manager roots for a box (controller-local or a node), for the UI's
    destination-folder default."""
    if _is_local_box(box):
        return file_roots(cfg)
    node = find_node(reg, box)
    if not node:
        raise ValueError(f"no such box: {box}")
    return _node_roots(node)


def transfer_between(cfg, reg, src_box, src_path, dst_box, dst_dir, timeout=900):
    """Copy a file/folder between two boxes via scp, using the controller's stored SSH
    creds. Either side may be the controller ("" box). Node↔node is relayed through a
    controller temp dir (per-box keys make a single `scp -3` impractical). Each side's
    path is jailed to that box's file_roots."""
    if not src_path or not dst_dir:
        raise ValueError("source path and destination folder are required")
    src_local, dst_local = _is_local_box(src_box), _is_local_box(dst_box)
    src_node = None if src_local else find_node(reg, src_box)
    dst_node = None if dst_local else find_node(reg, dst_box)
    if not src_local and src_node is None:
        raise ValueError(f"no such source box: {src_box}")
    if not dst_local and dst_node is None:
        raise ValueError(f"no such destination box: {dst_box}")

    # both on the controller: a plain jailed copy, no SSH
    if src_local and dst_local:
        roots = file_roots(cfg)
        sp = _resolve_in_roots(src_path, roots)
        dd = _resolve_in_roots(dst_dir, roots)
        if not os.path.exists(sp):
            raise ValueError("source not found")
        if not os.path.isdir(dd):
            raise ValueError("destination is not a directory")
        target = os.path.join(dd, os.path.basename(sp.rstrip("/\\")))
        if os.path.isdir(sp):
            shutil.copytree(sp, target, dirs_exist_ok=True)
        else:
            shutil.copy2(sp, target)
        return {"ok": True, "via": "local copy", "dest": target}

    # jail/normalize each side
    src_path = _resolve_in_roots(src_path, file_roots(cfg)) if src_local else _jail_remote(src_node, src_path)
    if src_local and not os.path.exists(src_path):
        raise ValueError("source not found")
    if dst_local:
        dst_dir = _resolve_in_roots(dst_dir, file_roots(cfg))
        if not os.path.isdir(dst_dir):
            raise ValueError("destination is not a directory")
    else:
        dst_dir = _jail_remote(dst_node, dst_dir)

    if src_local:                                   # controller -> node
        _run_scp(_scp_opts(dst_node) + [src_path, _scp_remote(dst_node, dst_dir)], timeout)
        return {"ok": True, "via": "scp", "direction": f"→ {dst_node['name']}"}
    if dst_local:                                   # node -> controller
        _run_scp(_scp_opts(src_node) + [_scp_remote(src_node, src_path), dst_dir], timeout)
        return {"ok": True, "via": "scp", "direction": f"{src_node['name']} →"}

    # node -> node: stage through a controller temp dir
    tmp = tempfile.mkdtemp(prefix="abm_xfer_")
    try:
        _run_scp(_scp_opts(src_node) + [_scp_remote(src_node, src_path), tmp], timeout)
        staged = [os.path.join(tmp, n) for n in os.listdir(tmp)]
        if not staged:
            raise ValueError("nothing was copied from the source box")
        _run_scp(_scp_opts(dst_node) + [staged[0], _scp_remote(dst_node, dst_dir)], timeout)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"ok": True, "via": "scp relay", "direction": f"{src_node['name']} → {dst_node['name']}"}


def fleet_aggregate(cfg, timeout=8):
    """The controller + every node, summarized for the Fleet view. Never raises
    per-row — unreachable boxes are reported as such."""
    rows = []
    box_name = (cfg["raw"].get("settings", {}).get("box_name") or "Controller")
    try:
        ci = []
        for i in cfg["instances"]:
            st = instance_status(i)
            entry = {"name": i.get("name"), "status": st, "stats": None}
            if st == "running":
                try:
                    entry["stats"] = instance_stats(i)
                except Exception:
                    pass
            ci.append(entry)
        rows.append({"name": CONTROLLER_ROW, "label": box_name, "controller": True,
                     "reachable": True, "bots": len(ci),
                     "running": sum(1 for c in ci if c["status"] == "running"),
                     "bot_names": [c["name"] for c in ci],
                     "instances": ci, "host": _sysinfo()})
    except Exception as e:
        rows.append({"name": CONTROLLER_ROW, "label": box_name, "controller": True,
                     "reachable": False, "error": str(e), "bots": 0, "running": 0,
                     "instances": []})
    for n in load_nodes()["nodes"]:
        row = node_public_view(n, TUNNELS)
        row["controller"] = False
        try:
            inst = node_request(n, "GET", "/api/instances", timeout=timeout).get("instances", [])
            row["reachable"] = True
            row["bots"] = len(inst)
            row["running"] = sum(1 for i in inst if i.get("status") == "running")
            row["bot_names"] = [i.get("name") for i in inst]
            row["instances"] = [{"name": i.get("name"), "status": i.get("status"),
                                 "stats": i.get("stats")} for i in inst]
            try:
                row["host"] = node_request(n, "GET", "/api/system/info", timeout=timeout)
            except Exception:
                row["host"] = None
        except Exception as e:
            row.update(reachable=False, error=str(e), bots=0, running=0, instances=[])
        rows.append(row)
    return rows


def fleet_action(cfg, action, targets):
    """start/stop/restart-all across the controller and/or nodes. targets is a list of
    names (CONTROLLER_ROW for this box) or ['all']. Returns per-target results."""
    if action not in ("start", "stop", "restart"):
        raise ValueError("action must be start, stop or restart")
    fn = {"start": start, "stop": stop, "restart": restart}[action]
    reg = load_nodes()
    allnames = [CONTROLLER_ROW] + [n["name"] for n in reg["nodes"]]
    want = allnames if (not targets or "all" in targets) else targets
    results = []
    for name in want:
        if name == CONTROLLER_ROW:
            try:
                results.append({"name": name, "ok": True,
                                "results": {i["name"]: fn(i) for i in cfg["instances"]}})
            except Exception as e:
                results.append({"name": name, "ok": False, "error": str(e)})
            continue
        n = find_node(reg, name)
        if not n:
            results.append({"name": name, "ok": False, "error": "no such node"})
            continue
        try:
            r = node_request(n, "POST", f"/api/{action}_all", timeout=25)
            results.append({"name": name, "ok": True, "results": r.get("results")})
        except Exception as e:
            results.append({"name": name, "ok": False, "error": str(e)})
    return results


def fleet_update(targets):
    """Trigger selfupdate on node targets. The controller is intentionally excluded —
    it has its own update button, and restarting it would drop this request."""
    reg = load_nodes()
    want = [n["name"] for n in reg["nodes"]] if (not targets or "all" in targets) else \
        [t for t in targets if t != CONTROLLER_ROW]
    results = []
    for name in want:
        n = find_node(reg, name)
        if not n:
            results.append({"name": name, "ok": False, "error": "no such node"})
            continue
        try:
            r = node_request(n, "POST", "/api/selfupdate", body={"restart": True}, timeout=60)
            results.append({"name": name, "ok": True, **r})
        except Exception as e:
            results.append({"name": name, "ok": False, "error": str(e)})
    return results


def _port_open(port, host="127.0.0.1", timeout=0.5):
    with socket.socket() as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


# ---- DigitalOcean: connect existing droplets + provision node-mode droplets ----
# Reuses fleet.py's DO client (imported lazily so the manager stays standalone if
# fleet.py isn't present). New droplets install the manager in node mode via cloud-init
# and trust the controller's own SSH key so the tunnel comes up automatically.

DO_NODE_IMAGE = "ubuntu-24-04-x64"
DO_NODE_SIZE = "s-1vcpu-1gb"           # 1GB default; the manager is tiny, the bot's JVM is capped


def _fleet_mod():
    try:
        import fleet
        return fleet
    except Exception as e:
        raise ValueError(f"DigitalOcean support needs fleet.py alongside the manager: {e}")


def controller_ssh_pubkey():
    """The controller's SSH public key text + matching private key path. Reuses an
    existing key if present, else generates an ed25519 one. (None, None) on failure."""
    sshdir = os.path.expanduser("~/.ssh")
    for name in ("id_ed25519", "id_rsa", "id_ecdsa"):
        pub, priv = os.path.join(sshdir, name + ".pub"), os.path.join(sshdir, name)
        if os.path.exists(pub) and os.path.exists(priv):
            with open(pub, encoding="utf-8") as f:
                return f.read().strip(), priv
    try:
        os.makedirs(sshdir, exist_ok=True)
        priv = os.path.join(sshdir, "id_ed25519")
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", priv, "-q"], check=True)
        with open(priv + ".pub", encoding="utf-8") as f:
            return f.read().strip(), priv
    except Exception:
        return None, None


def do_ensure_controller_key(token):
    """Make sure the controller's public key is registered in the DO account; return
    (do_key_id, private_key_path) so new droplets trust it and the tunnel just works."""
    fleet = _fleet_mod()
    pub, priv = controller_ssh_pubkey()
    if not pub:
        raise ValueError("controller has no SSH key and couldn't generate one (install ssh-keygen)")
    body = pub.split()[1] if len(pub.split()) >= 2 else pub
    for k in fleet.do_list_ssh_keys(token):
        kp = k.get("public_key") or ""
        if len(kp.split()) >= 2 and kp.split()[1] == body:
            return k.get("id"), priv
    name = f"aquarius-controller-{socket.gethostname()}"
    created = fleet._do_request(token, "POST", "/account/keys",
                               {"name": name, "public_key": pub})
    return created.get("ssh_key", {}).get("id"), priv


def node_cloud_init(install_url=None):
    """cloud-init that turns a fresh droplet into a node-mode manager (binds 127.0.0.1,
    no Caddy). The controller reaches it over the SSH tunnel it trusts."""
    install_url = install_url or ("https://raw.githubusercontent.com/aquariusnetwork9/"
                                  "Aquarius-Bot-Manager/main/install.sh")
    return ("#cloud-config\n"
            "package_update: true\n"
            "packages: [python3, tmux, unzip, wget, git, curl]\n"
            "runcmd:\n"
            f"  - 'curl -fsSL {install_url} | ABM_ACCESS=node bash'\n")


def do_provision_node(reg, token, name, region, size, log, image=DO_NODE_IMAGE, vpc_uuid=None):
    """Create a node-mode droplet, wait for its IP, register it as an SSH-tunnel node.
    `log` is a callback for progress lines. Returns the node's public view."""
    fleet = _fleet_mod()
    if find_node(reg, name):
        raise ValueError(f"a node named {name} already exists")
    log("ensuring the controller's SSH key is in your DigitalOcean account…")
    key_id, priv = do_ensure_controller_key(token)
    log(f"creating droplet '{name}' ({size}, {region}, {image})…")
    dro = fleet.do_create_droplet(token, name, region, size, image,
                                  ssh_keys=[key_id] if key_id else [],
                                  user_data=node_cloud_init(), tags=["aquarius-node"],
                                  vpc_uuid=vpc_uuid)
    did = dro.get("id")
    log(f"droplet id {did}; waiting for it to become active…")
    pub = ""
    for i in range(72):                # up to ~6 min
        time.sleep(5)
        d = fleet.do_get_droplet(token, did)
        st = (d or {}).get("status", "?")
        if d and st == "active":
            pub, _priv = fleet.droplet_ips(d)
            if pub:
                break
        if i % 3 == 0:
            log(f"  …status={st} ({(i + 1) * 5}s)")
    if not pub:
        raise ValueError(f"droplet created (id {did}) but no public IP after ~6 min — "
                         "connect it later from the droplet list")
    log(f"public IP {pub}; registering as a node (ssh root@{pub})…")
    node = add_node(reg, name, pub, ssh_user="root", ssh_port=22,
                    remote_port=8765, ssh_key=priv)
    node["do_droplet_id"] = did        # so it can be destroyed from here later
    save_nodes(reg)
    log("bringing up the SSH tunnel (cloud-init may still be installing — it self-heals)…")
    try:
        ensure_node_tunnel(node, wait=10)
    except Exception:
        pass
    log("done — the node will come online once cloud-init finishes the install (~1-2 min).")
    return node_public_view(node, TUNNELS)


class ProvisionJob:
    """Tracks one in-flight DigitalOcean provision (runs in a background thread)."""
    def __init__(self):
        self.lock = threading.Lock()
        self.status = "idle"           # idle | running | done | error
        self.name = None
        self.lines = []
        self.node = None
        self.started = None
        self.finished = None

    def snapshot(self):
        with self.lock:
            return {"status": self.status, "name": self.name, "node": self.node,
                    "started": self.started, "finished": self.finished,
                    "output": "".join(self.lines[-400:])}

    def _log(self, msg):
        with self.lock:
            self.lines.append(str(msg).rstrip("\n") + "\n")

    def start(self, name, fn):
        with self.lock:
            if self.status == "running":
                raise ValueError("a provision is already running")
            self.status, self.name, self.lines = "running", name, []
            self.node, self.started, self.finished = None, time.time(), None

        def run():
            try:
                node = fn(self._log)
                with self.lock:
                    self.status, self.node, self.finished = "done", node, time.time()
            except Exception as e:
                self._log(f"[error] {e}")
                with self.lock:
                    self.status, self.finished = "error", time.time()
        threading.Thread(target=run, daemon=True).start()


PROVISION_JOB = ProvisionJob()


def do_connect_existing(reg, token, droplet_id, name=None, ssh_user="root"):
    """Register an already-running DO droplet as an SSH-tunnel node. The droplet must
    already trust an SSH key the controller holds (we don't push keys to existing boxes)."""
    fleet = _fleet_mod()
    d = fleet.do_get_droplet(token, droplet_id)
    if not d:
        raise ValueError(f"droplet {droplet_id} not found")
    pub, _priv = fleet.droplet_ips(d)
    if not pub:
        raise ValueError("droplet has no public IP")
    name = name or d.get("name") or f"droplet-{droplet_id}"
    _pub, priv = controller_ssh_pubkey()
    node = add_node(reg, name, pub, ssh_user=ssh_user or "root", ssh_port=22,
                    remote_port=8765, ssh_key=priv)
    node["do_droplet_id"] = d.get("id")
    save_nodes(reg)
    return node


def do_destroy_node(reg, token, name):
    """Destroy the DigitalOcean droplet backing a node, then remove the node. Only
    works for nodes provisioned/connected here (they carry do_droplet_id)."""
    n = find_node(reg, name)
    if not n:
        raise ValueError(f"no such node: {name}")
    did = n.get("do_droplet_id")
    if not did:
        raise ValueError(f"node '{name}' isn't a DigitalOcean droplet managed here "
                         "(remove it instead — destroying would need its droplet id)")
    fleet = _fleet_mod()
    fleet.do_destroy_droplet(token, did)
    if TUNNELS is not None:
        TUNNELS.drop(name)
    remove_node(reg, name)
    return {"destroyed_droplet": did, "name": name}


class TunnelManager:
    """Maintains one `ssh -N -L` tunnel per registered node and self-heals dead ones.
    Re-reads nodes.json each supervision tick so add/remove takes effect live."""

    def __init__(self, nodes_path=DEFAULT_NODES, interval=15):
        self.nodes_path = nodes_path
        self.interval = interval
        self._procs = {}              # name -> Popen
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._started = False

    def _ssh_cmd(self, node):
        cmd = ["ssh", "-N",
               "-o", "ExitOnForwardFailure=yes",
               "-o", "ConnectTimeout=10",
               "-o", "ServerAliveInterval=30",
               "-o", "ServerAliveCountMax=3",
               "-o", "StrictHostKeyChecking=accept-new",
               "-o", "BatchMode=yes",
               "-p", str(node.get("ssh_port", 22)),
               "-L", f"127.0.0.1:{node['local_port']}:127.0.0.1:{node.get('remote_port', 8765)}"]
        if node.get("ssh_key"):
            cmd += ["-i", node["ssh_key"]]
        cmd += [f"{node.get('ssh_user', 'ubuntu')}@{node['ssh_host']}"]
        return cmd

    def ensure(self, node):
        """Spawn the tunnel for `node` if it isn't already running."""
        name = node["name"]
        with self._lock:
            p = self._procs.get(name)
            if p and p.poll() is None:
                return
            if p:
                try:
                    p.wait(timeout=0)        # reap our dead child so it isn't left a zombie
                except Exception:
                    pass
            # A prior manager that exited under systemd KillMode=process leaves its
            # `ssh -N -L 127.0.0.1:<port>` tunnel orphaned (reparented to init) but still
            # holding the loopback port. With ExitOnForwardFailure=yes a fresh tunnel then
            # can't bind, so the supervisor would loop forever spawning dead children while
            # the unmanaged orphan does the forwarding (tunnel reported down, no self-heal
            # if it dies). Reap any stale tunnel on this port first so our managed one binds.
            self._kill_stale(node.get("local_port"))
            try:
                self._procs[name] = subprocess.Popen(
                    self._ssh_cmd(node), stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            except Exception:
                self._procs.pop(name, None)

    def _kill_stale(self, port):
        """SIGTERM any ssh tunnel forwarding this loopback port that we don't own
        (orphaned by a KillMode=process restart), so a fresh managed tunnel can bind."""
        if not port:
            return
        ours = {pp.pid for pp in self._procs.values() if pp and pp.poll() is None}
        try:
            out = subprocess.run(["pgrep", "-f", f"ssh -N.*-L 127.0.0.1:{port}:"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=5).stdout.decode()
        except Exception:
            return
        for tok in out.split():
            try:
                pid = int(tok)
            except ValueError:
                continue
            if pid in ours:
                continue
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass

    def drop(self, name):
        with self._lock:
            p = self._procs.pop(name, None)
        if p:
            try:
                p.terminate()
            except Exception:
                pass

    def status(self):
        with self._lock:
            return {name: {"pid": p.pid, "alive": p.poll() is None}
                    for name, p in self._procs.items()}

    def start(self):
        if self._started:
            return
        self._started = True
        reg = load_nodes(self.nodes_path)
        for n in reg["nodes"]:
            self.ensure(n)
        threading.Thread(target=self._supervise, daemon=True).start()

    def _supervise(self):
        while not self._stop.wait(self.interval):
            try:
                reg = load_nodes(self.nodes_path)
            except Exception:
                continue
            names = {n["name"] for n in reg["nodes"]}
            for gone in [n for n in self.status() if n not in names]:
                self.drop(gone)
            for n in reg["nodes"]:
                self.ensure(n)

    def stop(self):
        self._stop.set()
        for name in list(self.status()):
            self.drop(name)


# the live tunnel supervisor (set by serve() when nodes are registered)
TUNNELS = None


# ---------------------------------------------------------------------------
# Automation scheduler (v1.6): time-based jobs (cron / interval / daily) and an
# on-crash watchdog, targeting this box or any connected node, with optional
# Discord notifications. Job *definitions* persist in settings.schedules; runtime
# state (next/last run, watchdog attempts) is kept in-memory by the Scheduler.
# ---------------------------------------------------------------------------
SCHED_ACTIONS = ("restart", "start", "stop", "command")


def _cron_field(expr, lo, hi):
    """Parse one cron field (supports '*', 'a', 'a-b', 'a,b', '*/n', 'a-b/n') -> set of ints."""
    out = set()
    for part in str(expr).split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = max(1, int(s))
        if part in ("*", ""):
            seq = range(lo, hi + 1, step)
        elif "-" in part:
            a, b = part.split("-", 1)
            seq = range(int(a), int(b) + 1, step)
        else:
            v = int(part)
            seq = range(v, v + 1)
        for v in seq:
            if lo <= v <= hi:
                out.add(v)
    if not out:
        raise ValueError(f"empty cron field: {expr!r}")
    return out


def parse_cron(spec):
    """'min hour dom mon dow' -> tuple of 5 sets (dow 0=Sun..6=Sat, 7=Sun too). Raises ValueError."""
    f = spec.split()
    if len(f) != 5:
        raise ValueError("cron needs 5 fields: 'min hour day month weekday'")
    dows = _cron_field(f[4], 0, 7)
    if 7 in dows:
        dows = (dows - {7}) | {0}
    return (_cron_field(f[0], 0, 59), _cron_field(f[1], 0, 23),
            _cron_field(f[2], 1, 31), _cron_field(f[3], 1, 12), dows)


def _cron_match(parsed, t):
    lt = time.localtime(t)
    mins, hrs, doms, mons, dows = parsed
    return (lt.tm_min in mins and lt.tm_hour in hrs and lt.tm_mon in mons
            and lt.tm_mday in doms and ((lt.tm_wday + 1) % 7) in dows)


def normalize_when(when):
    """Accept 'every:Nm|Nh|Nd', 'daily:HH:MM', or a 5-field cron. Returns ('interval', secs)
    or ('cron', parsed). Raises ValueError on bad input."""
    w = (when or "").strip()
    if w.startswith("every:"):
        v = w[6:].strip().lower()
        unit = v[-1] if v and v[-1] in "smhd" else "m"
        num = int(v[:-1] if v and v[-1] in "smhd" else v)
        mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
        secs = max(30, num * mult)
        return ("interval", secs)
    if w.startswith("daily:"):
        hh, mm = w[6:].split(":")
        return ("cron", parse_cron(f"{int(mm)} {int(hh)} * * *"))
    return ("cron", parse_cron(w))


def next_fire(when, after_ts, last_run=None):
    """Next epoch time a time-trigger should fire strictly after `after_ts`."""
    kind, val = normalize_when(when)
    if kind == "interval":
        base = last_run if last_run else after_ts
        nxt = base + val
        return nxt if nxt > after_ts else after_ts + val
    t = (int(after_ts) // 60) * 60 + 60          # next minute boundary
    for _ in range(367 * 24 * 60):               # search up to ~1 year
        if _cron_match(val, t):
            return t
        t += 60
    raise ValueError("cron schedule never matches")


def validate_schedule(sched):
    """Validate + normalize a settings.schedules object. Returns the cleaned dict."""
    if not isinstance(sched, dict):
        raise ValueError("schedules must be an object")
    hook = (sched.get("notify_webhook") or "").strip()
    if hook and not re.match(r"^https://", hook):
        raise ValueError("notify_webhook must be an https URL")
    jobs = sched.get("jobs") or []
    if not isinstance(jobs, list):
        raise ValueError("schedules.jobs must be a list")
    clean = []
    for j in jobs:
        if not isinstance(j, dict):
            raise ValueError("each job must be an object")
        trigger = j.get("trigger", "time")
        if trigger not in ("time", "on_crash"):
            raise ValueError("job trigger must be 'time' or 'on_crash'")
        action = j.get("action", "restart")
        if action not in SCHED_ACTIONS:
            raise ValueError(f"job action must be one of {', '.join(SCHED_ACTIONS)}")
        cj = {
            "id": str(j.get("id") or ("j_" + secrets.token_hex(4))),
            "name": str(j.get("name", "")).strip(),
            "enabled": bool(j.get("enabled", True)),
            "trigger": trigger,
            "box": str(j.get("box", "")).strip(),            # "" = this box, "*" = all, else node name
            "target": str(j.get("target", "all")).strip() or "all",   # "all" or a bot name
            "action": action,
            "command": str(j.get("command", "")).strip(),
            "notify": bool(j.get("notify", False)),
        }
        if action == "command" and not cj["command"]:
            raise ValueError("a 'command' job needs a command")
        if trigger == "time":
            cj["when"] = str(j.get("when", "")).strip()
            next_fire(cj["when"], time.time())              # validates the schedule
        else:
            cj["max_tries"] = max(1, int(j.get("max_tries", 3)))
            cj["cooldown"] = max(10, int(j.get("cooldown", 60)))
        clean.append(cj)
    return {"notify_webhook": hook, "jobs": clean}


def _discord_notify(webhook, text):
    if not webhook:
        return
    try:
        data = json.dumps({"content": text[:1900]}).encode()
        req = urllib.request.Request(webhook, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=8).read()
    except Exception:
        pass


def validate_notifications(notif):
    """Validate + normalize a settings.notifications object. Returns the cleaned dict."""
    if not isinstance(notif, dict):
        raise ValueError("notifications must be an object")
    ntfy = notif.get("ntfy") or {}
    if not isinstance(ntfy, dict):
        raise ValueError("notifications.ntfy must be an object")
    server = (ntfy.get("server") or "https://ntfy.sh").strip()
    if server and not re.match(r"^https?://", server):
        raise ValueError("ntfy server must be an http(s) URL")
    if len(server) > 300:
        raise ValueError("ntfy server URL is too long")
    topic = (ntfy.get("topic") or "").strip()
    if len(topic) > 128:
        raise ValueError("ntfy topic is too long")

    urls = notif.get("apprise_urls") or []
    if not isinstance(urls, list):
        raise ValueError("apprise_urls must be a list")
    if len(urls) > 20:
        raise ValueError("too many apprise URLs (max 20)")

    batching = notif.get("batching") or {}
    if not isinstance(batching, dict):
        raise ValueError("notifications.batching must be an object")
    try:
        window = max(10, min(3600, int(batching.get("window_seconds", 45) or 45)))
    except (TypeError, ValueError):
        raise ValueError("batching.window_seconds must be a number")

    events = notif.get("events") or {}
    if not isinstance(events, dict):
        raise ValueError("notifications.events must be an object")
    clean_events = {}
    for key, default in DEFAULT_NOTIFICATIONS["events"].items():
        ev = events.get(key) or {}
        if not isinstance(ev, dict):
            raise ValueError(f"notifications.events.{key} must be an object")
        try:
            priority = int(ev.get("priority", default["priority"]))
        except (TypeError, ValueError):
            raise ValueError(f"notifications.events.{key}.priority must be a number")
        clean_events[key] = {
            "enabled": bool(ev.get("enabled", default["enabled"])),
            "priority": max(1, min(5, priority)),
            "tags": str(ev.get("tags", default["tags"]))[:200],
        }

    return {
        "ntfy": {"enabled": bool(ntfy.get("enabled", False)), "server": server or "https://ntfy.sh", "topic": topic},
        "apprise_urls": [str(u).strip()[:500] for u in urls if str(u).strip()],
        "batching": {"enabled": bool(batching.get("enabled", True)), "window_seconds": window},
        "events": clean_events,
    }


_APPRISE_AVAILABLE = None


def apprise_available():
    """Cached check for the optional `apprise` package (never a hard dependency, see module
    docstring). Re-checked on demand after an install attempt via reset_apprise_available()."""
    global _APPRISE_AVAILABLE
    if _APPRISE_AVAILABLE is None:
        try:
            import apprise  # noqa: F401
            _APPRISE_AVAILABLE = True
        except ImportError:
            _APPRISE_AVAILABLE = False
    return _APPRISE_AVAILABLE


def reset_apprise_available():
    global _APPRISE_AVAILABLE
    _APPRISE_AVAILABLE = None


# Every ntfy POST in the app (fleet topic, personal fan-out, relay forwarding) funnels through
# this one queue + single worker thread instead of firing straight from whichever thread produced
# the event. That serialization is what actually matters: ntfy.sh's default limiter allows a burst
# of 60 requests then only 1 per 10s - several events firing at once from different threads used to
# send that many *concurrent* requests and could trip the limit outright (confirmed live: HTTP 429,
# silently dropped, since sends used to swallow every exception). A single worker naturally paces
# sends; on a 429 it retries once after backing off (Retry-After if ntfy sends one, else 10s to
# match their replenish rate) before giving up and counting it as dropped.
_NTFY_QUEUE = queue.Queue()
_NTFY_STATS = {"sent": 0, "retried": 0, "dropped": 0}
_NTFY_WORKER_LOCK = threading.Lock()
_NTFY_WORKER_STARTED = False


def _ntfy_post_once(server, topic, title, message, priority, tags):
    body = {"topic": topic, "title": title, "message": message, "priority": priority}
    if tags:
        body["tags"] = [t.strip() for t in tags.split(",") if t.strip()]
    data = json.dumps(body).encode()
    # Explicit User-Agent required, not cosmetic: Python's urllib default ("Python-urllib/3.x")
    # is on Cloudflare's known-bad-signature list (error 1010) and gets hard-blocked by any
    # Cloudflare-proxied ntfy server (confirmed live against a self-hosted instance) - a plain,
    # identifiable UA string is all it takes to pass.
    req = urllib.request.Request(server + "/", data=data, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": f"AquariusBotManager/{__version__}"})
    urllib.request.urlopen(req, timeout=8).read()


def _ntfy_worker():
    while True:
        server, topic, title, message, priority, tags, attempt = _NTFY_QUEUE.get()
        try:
            _ntfy_post_once(server, topic, title, message, priority, tags)
            _NTFY_STATS["sent"] += 1
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 1:
                _NTFY_STATS["retried"] += 1
                try:
                    retry_after = max(1, int(e.headers.get("Retry-After", 10)))
                except (TypeError, ValueError):
                    retry_after = 10
                # scheduled via a Timer, not time.sleep() here - this is the one and only worker
                # thread, so blocking it would stall every other already-queued notification behind
                # this retry too. The Timer re-enqueues after the backoff without holding up anyone else.
                item = (server, topic, title, message, priority, tags, attempt + 1)
                retry_timer = threading.Timer(retry_after, _NTFY_QUEUE.put, args=(item,))
                retry_timer.daemon = True
                retry_timer.start()
            else:
                _NTFY_STATS["dropped"] += 1
                print(f"[ntfy] gave up on {server}/{topic} after {attempt + 1} attempt(s): HTTP {e.code}")
        except Exception as e:
            _NTFY_STATS["dropped"] += 1
            print(f"[ntfy] send failed to {server}/{topic}: {e}")
        finally:
            _NTFY_QUEUE.task_done()
            # floor between sends so a burst of many queued events can't itself trip the limiter
            # even right after the retry backoff above
            time.sleep(0.15)


def _ntfy_ensure_worker():
    global _NTFY_WORKER_STARTED
    if _NTFY_WORKER_STARTED:
        return
    with _NTFY_WORKER_LOCK:
        if not _NTFY_WORKER_STARTED:
            threading.Thread(target=_ntfy_worker, daemon=True).start()
            _NTFY_WORKER_STARTED = True


def _ntfy_send_raw(server, topic, title, message, priority, tags):
    """Queue one ntfy POST for the shared paced sender (_ntfy_worker) - no enabled-flag gating
    here, used both by _ntfy_send (the fleet topic, gated below) and by personal-topic fan-out
    (never gated on the fleet's own ntfy.enabled toggle, since an individual's opt-in is a separate
    decision). Returns immediately; the actual HTTP call happens on the background worker."""
    server = (server or "").rstrip("/")
    topic = (topic or "").strip()
    if not server or not topic:
        return
    _ntfy_ensure_worker()
    _NTFY_QUEUE.put((server, topic, title, message, priority, tags, 0))


def _ntfy_send(ntfy_cfg, title, message, priority, tags):
    if not ntfy_cfg.get("enabled"):
        return
    _ntfy_send_raw(ntfy_cfg.get("server"), ntfy_cfg.get("topic"), title, message, priority, tags)


def _apprise_send(urls, title, message):
    if not urls or not apprise_available():
        return
    try:
        import apprise
        ap = apprise.Apprise()
        for u in urls:
            ap.add(u)
        ap.notify(title=title, body=message)
    except Exception:
        pass


def _notifications_cfg(cfg):
    """Tolerant read of settings.notifications, merged over the defaults - never raises, so a
    stale/hand-edited config.json can't take down notify_event()."""
    s = cfg["raw"].get("settings", {}).get("notifications") or {}
    try:
        return validate_notifications(s)
    except ValueError:
        return dict(DEFAULT_NOTIFICATIONS)


_BATCH_LOCK = threading.Lock()
_BATCH_QUEUE = {}    # event key -> [(title, message), ...]
_BATCH_TIMERS = {}   # event key -> threading.Timer


def _batch_flush(cfg, key):
    with _BATCH_LOCK:
        items = _BATCH_QUEUE.pop(key, [])
        _BATCH_TIMERS.pop(key, None)
    if not items:
        return
    notif = _notifications_cfg(cfg)
    ev = notif["events"].get(key, {"priority": 1, "tags": ""})
    title = f"{len(items)} {key} event(s)"
    shown = items[:20]
    message = "\n".join(f"- {t}: {m}" for t, m in shown)
    if len(items) > 20:
        message += f"\n...and {len(items) - 20} more"
    _ntfy_send(notif["ntfy"], title, message, int(ev.get("priority", 1)), ev.get("tags", ""))
    _apprise_send(notif["apprise_urls"], title, message)
    hook = (cfg["raw"].get("settings", {}).get("schedules") or {}).get("notify_webhook", "")
    _discord_notify(hook, f"{title}\n{message}")


def bot_display_name(inst):
    """The bot's actual in-game Minecraft name if known (read from its cached auth profile),
    falling back to its ABM instance name. Used to tag personal-topic alerts, since one person's
    single personal topic can aggregate several bots at once - without this, "Connected" from two
    different bots looks identical. Tolerant of a missing/corrupt/pre-login cache file - never
    raises, matching the rest of the notification path."""
    try:
        with open(os.path.join(inst["dir"], "mc_auth_cache.json"), encoding="utf-8") as f:
            name = (json.load(f).get("minecraftProfile") or {}).get("name")
        if name:
            return name
    except Exception:
        pass
    return inst.get("name") or "?"


def notify_event(cfg, key, title, message, force=False, bot=None):
    """Fan-out for one fleet-level notification event to ntfy + Apprise + the legacy Discord
    webhook, per settings.notifications. key is one of DEFAULT_NOTIFICATIONS['events'] ('job',
    'watchdog', 'offline', 'online') or 'test' (always force=True, bypasses enabled/batching).

    When `bot` is given (the three per-bot call sites only, never 'job'/'test'), this also fans
    out to every identity personally opted into this exact 'abm' event for this bot via My
    Notifications - sent immediately, independent of the fleet topic's own enabled/batching
    settings, since a person's explicit opt-in is a separate decision from the admin's fleet-wide
    ntfy config."""
    notif = _notifications_cfg(cfg)
    ev = notif["events"].get(key, {"enabled": True, "priority": 3, "tags": ""})
    priority = int(ev.get("priority", 3))
    tags = ev.get("tags", "")
    if bot:
        inst = cfg["by_name"].get(bot)
        personal_title = f"[{bot_display_name(inst)}] {title}" if inst else title
        for _kind, _ident, topic in subscribers_for_bot(cfg, bot, "abm", key):
            _ntfy_send_raw(notif["ntfy"]["server"], topic, personal_title, message, priority, tags)
    if not force and not ev.get("enabled", True):
        return
    if not force and notif["batching"]["enabled"] and priority <= 1:
        window = notif["batching"]["window_seconds"]
        with _BATCH_LOCK:
            _BATCH_QUEUE.setdefault(key, []).append((title, message))
            if key not in _BATCH_TIMERS:
                t = threading.Timer(window, _batch_flush, args=(cfg, key))
                t.daemon = True
                _BATCH_TIMERS[key] = t
                t.start()
        return
    _ntfy_send(notif["ntfy"], title, message, priority, tags)
    _apprise_send(notif["apprise_urls"], title, message)
    hook = (cfg["raw"].get("settings", {}).get("schedules") or {}).get("notify_webhook", "")
    _discord_notify(hook, f"{title} — {message}")


# ---------------------------------------------------------------------------
# Per-person notification preferences ("My Notifications")
# ---------------------------------------------------------------------------
# Unlike settings.notifications (one fleet-wide topic, above), this lets each identity
# (owner / a named user / a guest share link) pick per-bot, per-event-type what THEY
# personally want, delivered to ONE personal ntfy topic generated for them the first
# time they opt into anything. 'abm' events mirror DEFAULT_NOTIFICATIONS['events']
# (job excluded - it's not per-bot); 'proxy' events mirror AquariusProxy's own
# notifications.ntfy.* buckets in schema.py. Kept namespaced (not a flat dict) because
# e.g. abm.offline (bot process died) and proxy.offline (MC client disconnected) mean
# different things.

# Each entry is (key, label, category) - category is UI-grouping only, no behavioral effect.
NOTIFY_EVENT_CATALOG = {
    "abm": [
        ("offline", "Bot crashed / went offline", "Bot status"),
        ("online", "Bot came back online", "Bot status"),
        ("watchdog", "Watchdog restarted the bot", "Bot status"),
    ],
    "proxy": [
        ("visualRange", "Someone got close to the base", "World"),
        ("offline", "Minecraft client disconnected", "Connection"),
        ("online", "Minecraft client connected", "Connection"),
        ("proxyEvent", "Other proxy events", "Connection"),
        ("attacked", "Another player hit you", "Combat/safety"),
        ("death", "Your bot died", "Combat/safety"),
        ("healthDisconnect", "Auto-disconnected: health too low", "Combat/safety"),
        ("totemPop", "A totem saved you", "Combat/safety"),
        ("noTotems", "Out of totems", "Combat/safety"),
        ("outOfFood", "Out of food", "Combat/safety"),
        ("whitelistBlocked", "Non-whitelisted login blocked", "Proxy security"),
        ("blacklistKicked", "Blacklisted player blocked", "Proxy security"),
        ("clientOnline", "Bot fully online (queue done)", "Queue"),
        ("prioStatus", "Priority queue status changed", "Queue"),
        ("queueWarning", "Queue warning threshold crossed", "Queue"),
        ("msaLogin", "Microsoft login needs approval", "Account"),
        ("proxyConnect", "Someone connected to your proxy", "Proxy access"),
        ("proxyDisconnect", "Someone disconnected from your proxy", "Proxy access"),
        ("spectatorConnect", "Spectator connected", "Proxy access"),
        ("spectatorDisconnect", "Spectator disconnected", "Proxy access"),
        ("updateAvailable", "Update available", "Maintenance"),
        ("pluginFailure", "Plugin failed to load", "Maintenance"),
    ],
}


def _empty_bot_notify_prefs():
    return {src: {k: False for k, *_ in evs} for src, evs in NOTIFY_EVENT_CATALOG.items()}


def sanitize_notification_prefs(p):
    """Coerce an incoming notification_prefs object (from a user/share record, owner settings,
    or the My Notifications page) into the stored shape. Tolerant of missing/malformed input -
    never raises, mirrors _notifications_cfg()'s style so a bad record can't take down a request."""
    if not isinstance(p, dict):
        p = {}
    topic = re.sub(r"[^a-zA-Z0-9_-]", "", str(p.get("personal_topic", "") or ""))[:64]
    bots_in = p.get("bots") or {}
    bots = {}
    if isinstance(bots_in, dict):
        for name, ev in bots_in.items():
            name = str(name).strip()
            if not name or not isinstance(ev, dict):
                continue
            out = _empty_bot_notify_prefs()
            for src, evs in NOTIFY_EVENT_CATALOG.items():
                src_in = ev.get(src)
                if not isinstance(src_in, dict):
                    continue
                for k, *_ in evs:
                    out[src][k] = bool(src_in.get(k))
            bots[name] = out
    return {"personal_topic": topic, "bots": bots}


def _notification_prefs_container(cfg, kind, ident):
    """The mutable dict that holds notification_prefs for one identity, or None if it doesn't
    exist. kind: 'owner' (ident ignored) | 'user' (ident=uid) | 'share' (ident=share id)."""
    if kind == "owner":
        return cfg["raw"].setdefault("settings", {})
    if kind == "user":
        return find_user_by_id(cfg, ident)
    if kind == "share":
        return find_share_by_id(cfg, ident)
    return None


def get_notification_prefs(cfg, kind, ident):
    c = _notification_prefs_container(cfg, kind, ident)
    if c is None:
        return sanitize_notification_prefs(None)
    key = "owner_notification_prefs" if kind == "owner" else "notification_prefs"
    return sanitize_notification_prefs(c.get(key))


def set_notification_prefs(cfg, kind, ident, prefs):
    c = _notification_prefs_container(cfg, kind, ident)
    if c is None:
        raise ValueError("unknown identity")
    key = "owner_notification_prefs" if kind == "owner" else "notification_prefs"
    clean = sanitize_notification_prefs(prefs)
    c[key] = clean
    save_config(cfg)
    return clean


def clear_notification_prefs(cfg, kind, ident, bot_name=None):
    """Admin mute: drop this identity's prefs for one bot, or every bot if bot_name is None.
    The personal_topic itself is kept - a later re-opt-in reuses the QR code they already
    scanned instead of silently becoming a dead code."""
    prefs = get_notification_prefs(cfg, kind, ident)
    if bot_name:
        prefs["bots"].pop(bot_name, None)
    else:
        prefs["bots"] = {}
    return set_notification_prefs(cfg, kind, ident, prefs)


def get_or_create_personal_topic(cfg, kind, ident):
    """Lazy-generate-and-persist, mirroring the fleet topic pattern in get_settings() - never
    regenerate on read (would rotate the topic and break an already-scanned QR code)."""
    prefs = get_notification_prefs(cfg, kind, ident)
    if prefs["personal_topic"]:
        return prefs["personal_topic"]
    prefs["personal_topic"] = secrets.token_hex(4) + "-me"
    set_notification_prefs(cfg, kind, ident, prefs)
    return prefs["personal_topic"]


def _share_grants_bot(g, bot_name):
    """Local-box target check for a share grant (mirrors the Handler._guest_target logic, minus
    the node lookup - personal notification routing is local-box-only, see plan's out-of-scope)."""
    for t in (g.get("targets") or []):
        if t.get("name") == bot_name:
            return True
    return bool(g.get("all"))


def subscribers_for_bot(cfg, bot_name, source, event_id):
    """[(kind, ident, personal_topic), ...] currently entitled to `event_id` (from `source`,
    'abm'|'proxy') on `bot_name`. Re-checks access live (effective_role_for / share active+scope)
    on every call rather than trusting the stored prefs alone, so a revoked/rescoped/disabled
    identity stops receiving on the very next event with no separate cleanup step."""
    out = []
    op = _owner_notification_prefs(cfg)
    if op["bots"].get(bot_name, {}).get(source, {}).get(event_id) and op["personal_topic"]:
        out.append(("owner", None, op["personal_topic"]))
    for u in _users(cfg):
        if u.get("disabled"):
            continue
        if not effective_role_for(u, None, bot_name):
            continue
        prefs = sanitize_notification_prefs(u.get("notification_prefs"))
        if prefs["bots"].get(bot_name, {}).get(source, {}).get(event_id) and prefs["personal_topic"]:
            out.append(("user", u["id"], prefs["personal_topic"]))
    for g in _shares(cfg):
        if not _share_active(cfg, g):
            continue
        if not _share_grants_bot(g, bot_name):
            continue
        prefs = sanitize_notification_prefs(g.get("notification_prefs"))
        if prefs["bots"].get(bot_name, {}).get(source, {}).get(event_id) and prefs["personal_topic"]:
            out.append(("share", g["id"], prefs["personal_topic"]))
    return out


def bots_visible_to(cfg, princ):
    """Every local bot name this principal (owner/user/guest, as returned by Handler._principal)
    currently has at least view access to. No ready-made 'list every bot this identity can see'
    enumerator exists elsewhere - every current call site checks one bot at a time."""
    if princ is None:
        return []
    if princ.get("type") == "owner" or (princ.get("type") == "user" and princ.get("role") == "admin"):
        return [i["name"] for i in cfg["instances"]]
    if princ.get("type") == "user":
        u = {"role": princ.get("role"), "all": (princ.get("scope") or {}).get("all"),
             "targets": (princ.get("scope") or {}).get("targets")}
        return [i["name"] for i in cfg["instances"] if effective_role_for(u, None, i["name"])]
    if princ.get("type") == "guest":
        sc = princ.get("scope") or {}
        g = {"all": sc.get("all"), "targets": sc.get("targets")}
        return [i["name"] for i in cfg["instances"] if _share_grants_bot(g, i["name"])]
    return []


def _owner_notification_prefs(cfg):
    return get_notification_prefs(cfg, "owner", None)


def set_ntfy_relay(cfg, inst, relay_base_url):
    """Turn on ABM's notification relay for one bot: point its own notifications.ntfy.server at
    ABM's loopback endpoint instead of wherever it published before, so AquariusProxy's own ntfy
    events (visual range, connect/disconnect) get fanned out per-person (subscribers_for_bot)
    AND forwarded unchanged to the original server (see the relay route). Idempotent: the
    pre-redirect server is only captured on the FIRST call (tracked via notify_relay.enabled, not
    by re-inspecting the live config each time) - a second opt-in before the redirect fully lands
    can't clobber the saved original with ABM's own relay URL. Only meaningful for AquariusProxy
    bots (ZenithProxy has no notifications.ntfy field to redirect)."""
    info = proxy_info(inst.get("dir")) or {}
    if info.get("fork") != "AquariusProxy":
        raise ValueError("this bot doesn't run AquariusProxy (no native ntfy support to relay)")
    text, _ = read_instance_config(inst)
    if not text:
        raise ValueError("no config file to edit")
    bot_cfg = json.loads(text)
    ntfy = bot_cfg.setdefault("notifications", {}).setdefault("ntfy", {})

    relay = dict(inst.get("notify_relay") or {})
    if not relay.get("enabled"):
        relay = {
            "enabled": True,
            "token": secrets.token_hex(12),
            "orig_server": (ntfy.get("server") or "").strip() or "https://ntfy.sh",
        }
    inst["notify_relay"] = relay
    ntfy["server"] = f"{relay_base_url}/{urllib.parse.quote(inst['name'], safe='')}/{relay['token']}"
    write_instance_config(inst, json.dumps(bot_cfg, indent=2))
    save_config(cfg)
    return relay


def clear_ntfy_relay(cfg, inst):
    """Turn off relay for one bot: restore its original ntfy server. No-ops safely if relay was
    never turned on for this bot (nothing was ever captured to restore)."""
    relay = inst.get("notify_relay") or {}
    if not relay.get("enabled"):
        return
    text, _ = read_instance_config(inst)
    if text:
        bot_cfg = json.loads(text)
        ntfy = bot_cfg.setdefault("notifications", {}).setdefault("ntfy", {})
        ntfy["server"] = relay.get("orig_server") or "https://ntfy.sh"
        write_instance_config(inst, json.dumps(bot_cfg, indent=2))
    inst["notify_relay"] = {"enabled": False}
    save_config(cfg)


def _notify_identity(princ):
    """(kind, ident) for get/set_notification_prefs, resolved from Handler._principal()'s shape.
    None if the principal type is unrecognized (shouldn't happen for any authenticated request)."""
    if princ is None:
        return None
    t = princ.get("type")
    if t == "owner":
        return ("owner", None)
    if t == "user":
        return ("user", princ.get("uid"))
    if t == "guest":
        return ("share", princ.get("grant_id"))
    return None


def _catalog_public():
    return {src: [{"id": k, "label": label, "category": cat} for k, label, cat in evs]
            for src, evs in NOTIFY_EVENT_CATALOG.items()}


def notify_prefs_bundle(cfg, princ):
    """Everything the My Notifications page needs in one call: this identity's personal topic +
    the fleet's ntfy server (for the client-side QR) + every bot they can see, each annotated with
    which event checklist to offer (abm always, proxy only for AquariusProxy bots) and their
    current per-bot prefs. None if `princ` isn't a recognized identity."""
    ident = _notify_identity(princ)
    if ident is None:
        return None
    kind, ref = ident
    topic = get_or_create_personal_topic(cfg, kind, ref)
    prefs = get_notification_prefs(cfg, kind, ref)
    notif = _notifications_cfg(cfg)
    bots = []
    for name in bots_visible_to(cfg, princ):
        inst = cfg["by_name"].get(name)
        if not inst:
            continue
        info = proxy_info(inst.get("dir")) or {}
        has_proxy = info.get("fork") == "AquariusProxy"
        cur = prefs["bots"].get(name) or _empty_bot_notify_prefs()
        sources = ["abm", "proxy"] if has_proxy else ["abm"]
        bots.append({"name": name, "ign": bot_display_name(inst), "sources": sources,
                     "prefs": {src: cur[src] for src in sources}})
    return {
        "personal_topic": topic,
        "ntfy_server": notif["ntfy"]["server"],
        "catalog": _catalog_public(),
        "bots": bots,
    }


def save_notify_prefs(cfg, princ, bots_payload, relay_base_url):
    """Save this identity's per-bot prefs from the My Notifications page. Only bots currently
    visible to this identity are accepted - anything else in the payload is silently dropped, so a
    tampered request can't write prefs for a bot the identity can't see. Auto-turns on notify_relay
    the first time any of a bot's proxy-source events gets enabled. Never touches personal_topic -
    that stays server-generated only, never client-writable."""
    ident = _notify_identity(princ)
    if ident is None:
        raise ValueError("no identity")
    kind, ref = ident
    visible = set(bots_visible_to(cfg, princ))
    existing = get_notification_prefs(cfg, kind, ref)
    clean_bots = {}
    if isinstance(bots_payload, dict):
        for name, ev in bots_payload.items():
            if name not in visible or not isinstance(ev, dict):
                continue
            out = _empty_bot_notify_prefs()
            for src, evs in NOTIFY_EVENT_CATALOG.items():
                src_in = ev.get(src) or {}
                if isinstance(src_in, dict):
                    for k, *_ in evs:
                        out[src][k] = bool(src_in.get(k))
            clean_bots[name] = out
            if any(out["proxy"].values()):
                inst = cfg["by_name"].get(name)
                if inst and not (inst.get("notify_relay") or {}).get("enabled"):
                    try:
                        set_ntfy_relay(cfg, inst, relay_base_url)
                    except ValueError:
                        pass   # e.g. not an AquariusProxy bot - the proxy checkboxes just won't fire
    set_notification_prefs(cfg, kind, ref, {"personal_topic": existing["personal_topic"], "bots": clean_bots})
    return notify_prefs_bundle(cfg, princ)


class Scheduler:
    """Background runner for settings.schedules. Re-reads the config each tick so edits
    take effect live; never throws out of the loop (a bad job is reported, not fatal)."""

    def __init__(self, cfg_path, interval=30):
        self.cfg_path = cfg_path
        self.interval = interval
        self._stop = threading.Event()
        self._started = False
        self._rt = {}            # job id -> {next_run,last_run,last_result,tries}
        self._proc_status = {}   # bot name -> last-seen instance_status(), for online/offline events
        self._lock = threading.Lock()

    def start(self):
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        # prime next_run for time jobs so we don't fire everything immediately on boot
        self._reschedule_all()
        while not self._stop.wait(self.interval):
            try:
                self._tick()
            except Exception as e:
                print(f"[scheduler] tick error: {e}")

    def _reschedule_all(self):
        try:
            sched = validate_schedule(load_config(self.cfg_path)["raw"]
                                      .get("settings", {}).get("schedules", {}))
        except Exception:
            return
        now = time.time()
        with self._lock:
            for j in sched["jobs"]:
                if j["trigger"] == "time":
                    rt = self._rt.setdefault(j["id"], {})
                    rt["next_run"] = next_fire(j["when"], now, rt.get("last_run"))

    def snapshot(self):
        with self._lock:
            return {k: dict(v) for k, v in self._rt.items()}

    def run_now(self, cfg, job_id):
        sched = validate_schedule(cfg["raw"].get("settings", {}).get("schedules", {}))
        job = next((j for j in sched["jobs"] if j["id"] == job_id), None)
        if not job:
            raise ValueError("no such job")
        return self._fire(cfg, job, manual=True)

    def _tick(self):
        cfg = load_config(self.cfg_path)
        self._watch_status(cfg)
        try:
            proxyfix_tick(self.cfg_path)          # cheap unless the live proxy fixer is enabled and a scan/sweep is due
        except Exception as e:
            print(f"[proxyfix] tick error: {e}")
        try:
            route_rank.tick(sys.modules[__name__], self.cfg_path)   # route ping measuring rounds, when due
        except Exception as e:
            print(f"[route-rank] tick error: {e}")
        try:
            bot_api.public_tick(sys.modules[__name__], self.cfg_path)
        except Exception as e:
            print(f"[public-address] tick error: {e}")
        sched = validate_schedule(cfg["raw"].get("settings", {}).get("schedules", {}))
        now = time.time()
        ids = {j["id"] for j in sched["jobs"]}
        with self._lock:                       # forget runtime for deleted jobs
            for gone in [k for k in self._rt if k not in ids]:
                self._rt.pop(gone, None)
        for job in sched["jobs"]:
            if not job.get("enabled"):
                continue
            try:
                if job["trigger"] == "time":
                    rt = self._rt.setdefault(job["id"], {})
                    if "next_run" not in rt:
                        rt["next_run"] = next_fire(job["when"], now, rt.get("last_run"))
                    if now >= rt["next_run"]:
                        self._fire(cfg, job)
                        rt["last_run"] = now
                        rt["next_run"] = next_fire(job["when"], now, now)
                else:
                    self._watchdog(cfg, job, now)
            except Exception as e:
                self._rt.setdefault(job["id"], {})["last_result"] = f"error: {e}"

    def _watch_status(self, cfg):
        """Fleet-wide bot process online/offline notification, independent of whether an
        on_crash watchdog job is configured for that bot - a plain diff of instance_status()
        against what we last saw this tick. Skips the first sighting of each bot so a fresh
        ABM restart doesn't fire an 'online' notification for every already-running instance."""
        for inst in cfg["instances"]:
            name = inst["name"]
            st = instance_status(inst)
            prev = self._proc_status.get(name)
            self._proc_status[name] = st
            if prev is None or st == prev:
                continue
            if st == "crashed":
                notify_event(cfg, "offline", f"🔴 {name} offline", f"{name} crashed or stopped responding", bot=name)
            elif st == "running" and prev == "crashed":
                notify_event(cfg, "online", f"🟢 {name} online", f"{name} is back up", bot=name)

    def _statuses(self, cfg, box):
        """Map bot name -> status for a box ('' = this box, else node name)."""
        if not box or box == "(this box)":
            return {i["name"]: instance_status(i) for i in cfg["instances"]}
        node = next((n for n in load_nodes()["nodes"] if n["name"] == box), None)
        if not node:
            return {}
        try:
            inst = node_request(node, "GET", "/api/instances", timeout=8).get("instances", [])
            return {i.get("name"): i.get("status") for i in inst}
        except Exception:
            return {}

    def _boxes_for(self, job):
        if job["box"] == "*":
            return [""] + [n["name"] for n in load_nodes()["nodes"]]
        return [job["box"]]

    def _watchdog(self, cfg, job, now):
        for box in self._boxes_for(job):
            statuses = self._statuses(cfg, box)
            targets = ([job["target"]] if job["target"] != "all" else list(statuses))
            for bot in targets:
                st = statuses.get(bot)
                key = f"{job['id']}@{box}/{bot}"
                rt = self._rt.setdefault(key, {})
                if st == "running":
                    rt["tries"] = 0          # healthy -> reset
                    continue
                if st != "crashed":
                    continue
                if rt.get("tries", 0) >= job["max_tries"]:
                    continue
                if now - rt.get("last_run", 0) < job["cooldown"]:
                    continue
                rt["tries"] = rt.get("tries", 0) + 1
                rt["last_run"] = now
                res = self._dispatch(cfg, box, bot, "restart", "")
                rt["last_result"] = res
                self._rt.setdefault(job["id"], {})["last_result"] = (
                    f"watchdog: {bot} {res} (try {rt['tries']}/{job['max_tries']})")
                if job.get("notify"):
                    # personal fan-out (bot=) is local-box only - notification_prefs doesn't span
                    # nodes yet (see plan's out-of-scope), so a remote box's bot name is never passed
                    local = not box or box == "(this box)"
                    notify_event(cfg, "watchdog", f"🔁 watchdog restarted {bot}",
                                 (f"on {box} " if box else "") + f"(try {rt['tries']}/{job['max_tries']}) — {res}",
                                 bot=bot if local else None)

    def _fire(self, cfg, job, manual=False):
        results = []
        for box in self._boxes_for(job):
            statuses = self._statuses(cfg, box)
            targets = ([job["target"]] if job["target"] != "all" else list(statuses))
            for bot in targets:
                results.append(f"{bot}:{self._dispatch(cfg, box, bot, job['action'], job['command'])}")
        summary = ("manual " if manual else "") + f"{job['action']} -> " + ", ".join(results or ["(no targets)"])
        self._rt.setdefault(job["id"], {})["last_result"] = summary
        if job.get("notify"):
            label = job.get("name") or job["action"]
            notify_event(cfg, "job", f"⏱ {label} ran", summary)
        return summary

    def _dispatch(self, cfg, box, bot, action, command):
        """Run one action on one bot, locally or on a node. Returns a short status string."""
        try:
            if not box or box == "(this box)":
                inst = cfg["by_name"].get(bot)
                if not inst:
                    return "no-such-bot"
                if action == "command":
                    send_command(inst, command)
                    return "sent"
                return {"start": start, "stop": stop, "restart": restart}[action](inst)
            node = next((n for n in load_nodes()["nodes"] if n["name"] == box), None)
            if not node:
                return "no-such-box"
            if action == "command":
                node_request(node, "POST", f"/api/instances/{urllib.parse.quote(bot)}/command",
                             {"command": command}, timeout=12)
                return "sent"
            node_request(node, "POST", f"/api/instances/{urllib.parse.quote(bot)}/{action}", timeout=12)
            return "ok"
        except Exception as e:
            return f"error:{e}"


SCHEDULER = None


def ensure_node_tunnel(node, wait=8.0):
    """Bring up a node's tunnel and block until its loopback port answers (best-effort).
    Used after adding a node at runtime — also starts the supervisor so the tunnel
    self-heals even if the controller had no nodes at boot."""
    global TUNNELS
    if TUNNELS is None:
        TUNNELS = TunnelManager()
    if not TUNNELS._started:
        TUNNELS.start()          # ensures all registered nodes + launches the supervisor
    else:
        TUNNELS.ensure(node)
    deadline = time.time() + wait
    while time.time() < deadline:
        if _port_open(node["local_port"]):
            return True
        time.sleep(0.25)
    return _port_open(node["local_port"])


# A sticky top bar injected into every page (the controller's own and proxied node
# pages) so you can switch which box you're viewing without leaving the browser tab.
SWITCHER_BAR = """
<div id="abmNodeBar" style="position:sticky;top:0;z-index:99999;display:flex;align-items:center;gap:.6rem;padding:.3rem .8rem;background:#0a1016;border-bottom:1px solid #1c2a36;font:600 .8rem/1.25 system-ui,-apple-system,sans-serif;color:#cdd9e2">
  <span style="opacity:.6;font-weight:400">Viewing</span>
  <select id="abmNodeSel" onchange="abmSelectNode(this.value)" style="font:600 .8rem system-ui,sans-serif;background:#06090c;color:#e6f0f7;border:1px solid #1c2a36;border-radius:7px;padding:.22rem .5rem;cursor:pointer">
    <option value="">★ Controller</option>
  </select>
  <span id="abmNodeWhich" style="opacity:.5;font-weight:400"></span>
  <span style="flex:1"></span>
  <a href="#" onclick="abmSelectNode('');return false" style="color:#7fb0d8;text-decoration:none;font-weight:400">controller home</a>
</div>
<script>
window.ABM_CURRENT_NODE="__ABM_NODE__";
window.ABM_CURRENT_LABEL="__ABM_LABEL__";
function abmEsc(s){return (s||'').replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
async function abmSelectNode(name){
  try{ await fetch('/api/node/select',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:name})}); }catch(e){}
  location.href='/';
}
(async function(){
  try{
    var d=await fetch('/api/nodes').then(function(r){return r.json();});
    var sel=document.getElementById('abmNodeSel'); if(!sel)return;
    var cur=window.ABM_CURRENT_NODE||'';
    var html='<option value="">★ Controller</option>';
    (d.nodes||[]).forEach(function(n){
      var off=(n.tunnel&&n.tunnel.alive)?'':' (offline)';
      html+='<option value="'+abmEsc(n.name)+'"'+(n.name===cur?' selected':'')+'>'+abmEsc(n.label||n.name)+off+'</option>';
    });
    sel.innerHTML=html; if(cur)sel.value=cur;
    var w=document.getElementById('abmNodeWhich'); if(w)w.textContent=cur?'remote node':'';
  }catch(e){}
})();
</script>
"""


# ---------------------------------------------------------------------------
# Web server
# ---------------------------------------------------------------------------

# Legacy basic-auth env vars (still honored as a fallback if no password set).
# ZP_USER / ZP_PASS are also accepted for backward compatibility.
ABM_USER = os.environ.get("ABM_USER") or os.environ.get("ZP_USER")
ABM_PASS = os.environ.get("ABM_PASS") or os.environ.get("ZP_PASS")

# ntfy relay: a bot POSTs to /api/notify/relay/<bot>/<token> instead of a real ntfy server once
# notify_relay is on (set_ntfy_relay). Trailing slash tolerated - NtfyApi.java always appends one
# when the configured server doesn't already end in "/".
_NOTIFY_RELAY_RE = re.compile(r"^/api/notify/relay/([^/]+)/([^/]+)/?$")
_NOTIFY_RELAY_MAX_BODY = 16 * 1024   # a bot process is trusted, not unbounded


def _relay_notify_fanout(cfg_path, bot_name, relay, body):
    """Runs on a background thread (never the request-handling thread - see _handle_notify_relay)
    so a slow/unreachable ntfy server can't tie up one of AquariusProxy's only two event-bus
    threads. Two independent legs, each allowed to fail without affecting the other."""
    cfg = load_config(cfg_path)
    topic = str(body.get("topic") or "").strip()
    title = str(body.get("title") or "")
    message = str(body.get("message") or "")
    try:
        priority = int(body.get("priority", 3))
    except (TypeError, ValueError):
        priority = 3
    raw_tags = body.get("tags") or []
    if not isinstance(raw_tags, list):
        raw_tags = []
    evt = None
    other_tags = []
    for t in raw_tags:
        t = str(t)
        if t.startswith("evt:") and evt is None:
            evt = t[len("evt:"):]
        else:
            other_tags.append(t)
    tags = ",".join(other_tags)

    # leg 1: forward unchanged to the bot's original real ntfy server (back-compat for anyone
    # still subscribed to its plain per-bot topic/QR)
    try:
        if topic:
            _ntfy_send_raw(relay.get("orig_server") or "https://ntfy.sh", topic, title, message, priority, tags)
    except Exception:
        pass

    # leg 2: fan out to everyone personally opted into this exact event for this bot. Always the
    # fleet's configured ntfy server (settings.notifications.ntfy.server), same as ABM-native
    # personal fan-out in notify_event() - a person's ONE personal topic must live on one
    # consistent server regardless of which bot's original per-bot server this event came from.
    if evt:
        try:
            notif = _notifications_cfg(cfg)
            inst = cfg["by_name"].get(bot_name)
            personal_title = f"[{bot_display_name(inst)}] {title}" if inst else title
            for _kind, _ident, personal_topic in subscribers_for_bot(cfg, bot_name, "proxy", evt):
                _ntfy_send_raw(notif["ntfy"]["server"], personal_topic, personal_title, message, priority, tags)
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "AquariusBotManager"
    cfg_path = DEFAULT_CONFIG
    bind_port = 8765

    def log_message(self, *a):
        pass  # quiet

    # ---- auth ----
    def _cookie_token(self):
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            part = part.strip()
            if part.startswith("abm_session="):
                return part[len("abm_session="):]
        return None

    def _auth_required(self, cfg):
        # Auth is enforced if a password has been set, or legacy env creds exist.
        return auth_configured(cfg) or bool(ABM_USER and ABM_PASS)

    def _needs_setup(self, cfg):
        # First run: no login configured at all and the user hasn't explicitly
        # chosen to run open. The web setup wizard then takes over the whole UI
        # so onboarding is "open the page → create a login" with no CLI step.
        if auth_configured(cfg) or (ABM_USER and ABM_PASS):
            return False
        return not bool(cfg["raw"].get("settings", {}).get("setup_skipped"))

    def _principal(self, cfg):
        """Resolve the requester to {"type": "owner"|"guest", "scope": ...}, or None if unauthenticated.
        Guest grants are re-validated from cfg on every request, so revoke / expiry / scope edits take
        effect immediately (a now-stale guest session is dropped and returns None)."""
        if not self._auth_required(cfg):
            return {"type": "owner", "scope": None}
        tok = self._cookie_token()
        if tok:
            sess = _SESSIONS.get(tok)
            if sess and _session_valid(tok, session_epoch(cfg)):
                if sess.get("principal") == "guest":
                    scope = sess.get("scope") or {}
                    g = find_share_by_id(cfg, scope.get("grant_id"))
                    if not g or not _share_active(cfg, g):
                        _SESSIONS.pop(tok, None)
                        return None
                    return {"type": "guest", "grant_id": g["id"],
                            "scope": {"targets": g.get("targets", []), "all": bool(g.get("all")),
                                      "capability": g.get("capability", "view")}}
                if sess.get("principal") == "user":
                    # re-resolve the account from cfg every request: role/scope edits, disable, delete,
                    # and password changes (pwgen) all take effect immediately for a live session.
                    u = find_user_by_id(cfg, sess.get("uid"))
                    if (not u or u.get("disabled")
                            or int(u.get("pwgen", 0)) != int(sess.get("pwgen", 0))):
                        _SESSIONS.pop(tok, None)
                        return None
                    role = u.get("role", "view")
                    return {"type": "user", "uid": u["id"], "username": u.get("username", ""),
                            "role": role, "perms": resolve_perms(role, u.get("perms")),
                            "perms_raw": u.get("perms"),   # account-wide module grants; tier applied per-bot
                            "scope": {"targets": u.get("targets", []),
                                      "all": bool(u.get("all")) or role == "admin",
                                      "capability": role_capability(role)}}
                return {"type": "owner", "scope": None}   # sessions without a principal key = owner
        # legacy basic-auth fallback (e.g. behind a tunnel without a set password) — owner
        if ABM_USER and ABM_PASS:
            h = self.headers.get("Authorization", "")
            if h.startswith("Basic "):
                try:
                    u, p = base64.b64decode(h[6:]).decode().split(":", 1)
                    if u == ABM_USER and p == ABM_PASS:
                        return {"type": "owner", "scope": None}
                except Exception:
                    pass
        return None

    def _auth_ok(self, cfg):
        return self._principal(cfg) is not None

    # ---- authorization guards (owner vs scoped guest) ----
    def _is_owner(self, princ):
        # the configured owner, OR a named user with the admin role (admin = a second owner)
        if princ is None:
            return False
        if princ.get("type") == "owner":
            return True
        return princ.get("type") == "user" and princ.get("role") == "admin"

    def _user_scope(self, princ):
        """A user principal as an effective_role_for-shaped dict (role default + all + per-bot targets)."""
        sc = princ.get("scope") or {}
        return {"role": princ.get("role"), "all": sc.get("all"), "targets": sc.get("targets")}

    def _role_for(self, princ, name):
        """The user's effective role on bot `name` (per-bot), or None. Owners → 'admin'."""
        if self._is_owner(princ):
            return "admin"
        if princ and princ.get("type") == "user" and name:
            return effective_role_for(self._user_scope(princ), None, name)
        return None

    def _perms_for(self, princ, name):
        """Effective control perms on bot `name`: account-wide module grants resolved against THIS bot's role
        tier. Owners/admins → full. Used for fine-grained config/console/lifecycle checks + the browser."""
        if self._is_owner(princ):
            return resolve_perms("admin", None)
        r = self._role_for(princ, name) or "view"
        return resolve_perms(r, princ.get("perms_raw"))

    def _cap_ok(self, princ, level, name=None):
        if princ is None:
            return False
        if self._is_owner(princ):
            return True
        cap = (princ.get("scope") or {}).get("capability")
        if name and princ.get("type") == "user":
            r = self._role_for(princ, name)          # per-bot role drives the capability tier for this bot
            cap = role_capability(r) if r else None
        return CAP_RANK.get(cap, -1) >= CAP_RANK.get(level, 99)

    def _guest_target(self, princ, name):
        """For a guest, is `name` in scope and on which node? Returns (in_scope, node|None)."""
        sc = princ["scope"]
        for t in sc.get("targets", []):
            if t.get("name") == name:
                return True, (t.get("node") or None)
        if sc.get("all"):
            return True, None        # `all` covers local bots only
        return False, None

    def _guard_owner(self, princ):
        if self._is_owner(princ):
            return True
        self._json({"error": "forbidden"}, 403)
        return False

    def _guard_cap(self, princ, level, name=None):
        if self._cap_ok(princ, level, name):
            return True
        self._json({"error": "forbidden"}, 403)
        return False

    def _guard_target(self, princ, name):
        """Owner: always ok (node from cookie). Guest: must be in scope, else 404 (enumeration-resistant).
        Returns (ok, node) — node is the box the bot is on for guests (None=local); None for owners."""
        if self._is_owner(princ):
            return True, None
        ok, node = self._guest_target(princ, name)
        if not ok:
            self._json({"error": "no such instance"}, 404)
            return False, None
        return True, node

    # ---- guest route classification (default-deny: anything not listed is owner-only) ----
    _INST_RE = re.compile(r"^/api/instances/([^/]+)/(.+)$")

    @staticmethod
    def _inst_tier(rest, method):
        """Capability tier required for an instance sub-route, or None = owner-only/unknown."""
        if rest == "viewer":                     # POST = enable/disable the viewer (edits config + restarts)
            return "config" if method == "POST" else None
        if rest.startswith("viewer/"):
            return "view"
        if rest.startswith("control/"):
            sub = rest[len("control/"):]
            if sub in ("state", "commands"):
                return "view"
            if sub == "config":
                return "config" if method == "POST" else "view"
            if sub == "command":
                return "operate"
            return None
        if rest.startswith("map/"):              # explored-chunk tiles + record toggle + waypoints
            sub = rest[len("map/"):]
            if sub.startswith("explored/"):
                return "view"
            if sub in ("record", "waypoints"):
                return "view" if method == "GET" else "operate"
            return None
        if method == "GET":
            return "view" if rest in ("logs", "config") else None
        if rest in ("start", "stop", "restart", "command"):
            return "operate"
        if rest in ("config", "proxy", "limits", "autostart", "notify_relay"):
            return "config"
        return None     # delete / rename / anything else => owner-only

    def _classify_guest(self, path, method, q):
        """Classify a guest request: ('open',) allowed non-instance; ('inst', name, tier) instance-scoped;
        None = deny (owner-only / unknown). Default-deny is the safe posture."""
        if path in ("/", "/index.html", "/logout", "/api/authstatus", "/api/instances",
                    "/api/notify_prefs"):
            return ("open",)
        if path in ("/control", "/control/"):
            name = (q.get("inst", [""])[0] or "").strip()
            return ("inst", name, "view") if name else None
        if path.startswith("/control/"):        # static js/html asset, no bot data
            return ("open",)
        if path.startswith("/api/map/"):         # public satellite tiles, no bot data
            return ("open",)
        m = self._INST_RE.match(path)
        if m:
            tier = self._inst_tier(m.group(2), method)
            return ("inst", m.group(1), tier) if tier else None
        return None

    def _guest_gate(self, princ, path, method, q):
        """Enforce a scoped principal's reach for this request. Returns (allow, node): allow=False means a
        response was already sent; node is the box to route instance requests to (None=local). Owners
        (incl. admin users) pass through unchanged. Anonymous guest links AND named non-admin users share
        the same scope={targets,all,capability} gating."""
        if self._is_owner(princ):
            return True, self._selected_node()      # owner/admin: cookie-driven node as today
        if not princ or princ.get("type") not in ("guest", "user"):
            return True, self._selected_node()
        cls = self._classify_guest(path, method, q)
        if cls is None:
            self._json({"error": "forbidden"}, 403)
            return False, None
        if cls[0] == "inst":
            _, name, tier = cls
            ok, gnode = self._guard_target(princ, name)
            if not ok:
                return False, None                  # 404 sent
            if not self._guard_cap(princ, tier, name):
                return False, None                  # 403 sent (per-bot role drives the tier)
            # fine-grained: a named user without the lifecycle grant can't start/stop/restart bots
            if princ.get("type") == "user":
                action = path.rsplit("/", 1)[-1]
                if action in ("start", "stop", "restart") and not self._perms_for(princ, name).get("lifecycle"):
                    self._json({"error": "forbidden"}, 403)
                    return False, None
            if method == "POST":                     # audit scoped mutations (best-effort)
                audit_guest({"ts": time.time(), "grant_id": princ.get("grant_id") or princ.get("uid"),
                             "user": princ.get("username"),
                             "ip": self._client_ip(), "path": path, "target": name, "tier": tier})
            return True, gnode                       # route to the bot's box (None=local)
        return True, None                            # 'open' → handled locally

    # ---- /s/<token> share-link redemption ----
    _SHARE_RE = re.compile(r"^/s/([A-Za-z0-9_-]+)$")

    def _redeem_share(self, cfg, token):
        ip = self._client_ip()
        if _rate_limited(ip):
            return self._json({"error": "too many attempts"}, 429)
        grant = find_share_by_token(cfg, token)
        if not grant:
            _record_fail(ip)
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            body = (b"<!doctype html><meta charset=utf-8><title>Link unavailable</title>"
                    b"<div style='max-width:460px;margin:14vh auto;font:400 15px/1.6 system-ui,sans-serif;"
                    b"color:#cdd9e2;background:#0d141b;border:1px solid #1c2a36;border-radius:12px;padding:1.4rem'>"
                    b"<h2 style='margin:.2rem 0 .6rem'>This link is invalid or has expired</h2>"
                    b"<p style='opacity:.8'>Ask the owner for a new share link.</p></div>")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        # mint a scoped guest session; Lax cookie so the link works clicked from elsewhere
        scope = {"grant_id": grant["id"], "targets": grant.get("targets", []),
                 "all": bool(grant.get("all")), "capability": grant.get("capability", "view"),
                 "shares_epoch": shares_epoch(cfg)}
        tok = _new_session(session_epoch(cfg), scope=scope)
        self.send_response(302)
        self.send_header("Location", "/")
        self._set_session_cookie(tok, samesite="Lax")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- /i/<token> invite redemption (create a named account) ----
    _INVITE_RE = re.compile(r"^/i/([A-Za-z0-9_-]+)$")

    def _serve_invite_page(self, cfg, token):
        inv = find_invite_by_token(cfg, token)
        if not inv:
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            body = (b"<!doctype html><meta charset=utf-8><title>Invite unavailable</title>"
                    b"<div style='max-width:460px;margin:14vh auto;font:400 15px/1.6 system-ui,sans-serif;"
                    b"color:#cdd9e2;background:#0d141b;border:1px solid #1c2a36;border-radius:12px;padding:1.4rem'>"
                    b"<h2 style='margin:.2rem 0 .6rem'>This invite is invalid, used, or expired</h2>"
                    b"<p style='opacity:.8'>Ask the owner for a new invite link.</p></div>")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        # render the account-creation page (token + any preset username are baked in)
        scope = "all bots" if inv.get("all") else (", ".join(t.get("name", "") for t in inv.get("targets", [])) or "selected bots")
        html = (INVITE_PAGE
                .replace("__TOKEN__", token)
                .replace("__ROLE__", inv.get("role", "view"))
                .replace("__SCOPE__", scope)
                .replace("__PRESET_USER__", inv.get("username") or ""))
        return self._html(html)

    def _handle_notify_relay(self, cfg, bot_name, token):
        """Pre-auth POST target a bot process publishes to instead of a real ntfy server, once
        notify_relay is on for it. Loopback-checked against the real TCP peer (never a header -
        there's no other credential a bot process could present) PLUS a per-bot token baked into
        the URL, since multiple bot processes already share one box and loopback alone can't stop
        one from forging events for a different bot by name."""
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return self._json({"error": "forbidden"}, 403)
        inst = cfg["by_name"].get(bot_name)
        relay = (inst.get("notify_relay") or {}) if inst else {}
        # wrong bot name OR wrong/stale token -> identical 404, don't reveal which one was wrong
        if not inst or not relay.get("enabled") or not hmac.compare_digest(relay.get("token", ""), token):
            return self._json({"error": "not found"}, 404)
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n > _NOTIFY_RELAY_MAX_BODY:
            return self._json({"error": "payload too large"}, 413)
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return self._json({"error": "bad request"}, 400)
        if not isinstance(body, dict):
            return self._json({"error": "bad request"}, 400)
        # respond immediately, then do the outbound work (forward + fan-out) off-thread -
        # AquariusProxy's event bus is a fixed 2-thread pool shared by every event type bot-wide,
        # so blocking this response on outbound HTTP would delay unrelated events fleet-wide
        self._json({"ok": True})
        threading.Thread(target=_relay_notify_fanout, args=(self.cfg_path, bot_name, relay, body),
                         daemon=True).start()

    def _authstatus(self, cfg, inst=None):
        princ = self._principal(cfg)
        out = {"required": self._auth_required(cfg),
               "authed": princ is not None,
               "needs_setup": self._needs_setup(cfg)}
        if princ is None:
            out["principal"] = "anon"
        elif princ["type"] == "owner":
            out["principal"] = "owner"
        elif princ["type"] == "user":
            sc = princ["scope"]
            out["principal"] = "user"
            out["username"] = princ.get("username")
            out["role"] = princ.get("role")
            out["is_admin"] = princ.get("role") == "admin"
            out["targets"] = sc.get("targets", [])
            out["all"] = sc.get("all", False)
            _u = find_user_by_id(cfg, princ.get("uid"))
            # When asked about a specific bot (the control plane passes ?inst=), report the user's effective
            # role/capability/perms ON THAT BOT (per-bot roles). Otherwise report the account default.
            if inst:
                bot_role = effective_role_for(_u, None, inst) if _u else None
                out["role"] = bot_role or princ.get("role")
                out["capability"] = role_capability(bot_role) if bot_role else None
                out["perms"] = perms_public(bot_role or "view", _u.get("perms") if _u else None)
            else:
                out["capability"] = sc.get("capability")
                out["perms"] = perms_public(princ.get("role"), _u.get("perms") if _u else None)
        else:
            sc = princ["scope"]
            out["principal"] = "guest"
            out["capability"] = sc.get("capability")
            out["targets"] = sc.get("targets", [])
            out["all"] = sc.get("all", False)
        return self._json(out)

    def _client_ip(self):
        return self.client_address[0] if self.client_address else "?"

    def _set_session_cookie(self, token, clear=False, samesite="Strict"):
        # SameSite=Lax is used only on the /s/<token> redemption hop so a link clicked from
        # Discord/email keeps the cookie; owner login stays Strict. Lax still blocks CSRF on the
        # mutating POSTs (none are top-level navigations).
        if clear:
            self.send_header("Set-Cookie",
                             f"abm_session=; Path=/; HttpOnly; SameSite={samesite}; Max-Age=0")
        else:
            self.send_header("Set-Cookie",
                             f"abm_session={token}; Path=/; HttpOnly; SameSite={samesite}; "
                             f"Max-Age={SESSION_TTL}")

    # ---- helpers ----
    def _json(self, obj, code=200, cookie=None, clear_cookie=False):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if cookie is not None or clear_cookie:
            self._set_session_cookie(cookie, clear=clear_cookie)
        self.end_headers()
        self.wfile.write(body)

    def _html(self, text, code=200):
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        # never let the browser serve a stale dashboard — the inline JS ships with the page, so a
        # cached copy silently runs old code (e.g. a missing/older "Enable viewer" handler).
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_file(self, abspath, download_name, cleanup=False):
        """Stream a file to the client as an attachment (chunked, never fully buffered).
        If cleanup, delete abspath afterwards (used for on-the-fly folder zips)."""
        try:
            size = os.path.getsize(abspath)
            f = open(abspath, "rb")
        except OSError as e:
            return self._json({"error": str(e)}, 404)
        try:
            ascii_name = download_name.encode("ascii", "replace").decode("ascii").replace('"', "_")
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_name}\"; "
                f"filename*=UTF-8''{urllib.parse.quote(download_name)}")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            if self.command != "HEAD":
                shutil.copyfileobj(f, self.wfile, 64 * 1024)
        finally:
            f.close()
            if cleanup:
                try:
                    os.remove(abspath)
                except OSError:
                    pass

    def _read_body(self):
        n = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(n) if n else b""

    def _cfg(self):
        return load_config(self.cfg_path)

    def _find(self, cfg, name):
        return cfg["by_name"].get(name)

    # ---- controller: node selection + reverse proxy ----
    def _selected_node(self):
        """The node chosen via the abm_node cookie, or None for the local controller."""
        raw = self.headers.get("Cookie", "")
        name = None
        for part in raw.split(";"):
            part = part.strip()
            if part.startswith("abm_node="):
                name = part[len("abm_node="):]
        if not name:
            return None
        return find_node(load_nodes(), name)

    def _is_switcher_path(self, path):
        # controller-level paths always served locally so box-switching keeps working
        # even while a remote node is selected
        return (path in ("/logout", "/api/authstatus", "/api/transfer", "/api/box/roots")
                or path.startswith("/api/node/")     # /api/node/select
                or path.startswith("/api/nodes")     # /api/nodes, .../remove, .../do*
                or path.startswith("/api/fleet/")
                or path.startswith("/api/shares")    # share grants live on the controller
                or path.startswith("/api/share/")    # public-sharing tunnel exposes THIS dashboard, never a node
                or path.startswith("/api/users")     # named accounts live on the controller
                or path.startswith("/api/invite"))   # invite links + redemption are controller-local

    def _inject_switcher_str(self, text, current, label=""):
        if "<body>" not in text or "abmNodeBar" in text:
            return text
        bar = (SWITCHER_BAR
               .replace("__ABM_NODE__", html.escape(current or "", quote=True))
               .replace("__ABM_LABEL__", html.escape(label or current or "", quote=True)))
        return text.replace("<body>", "<body>" + bar, 1)

    def _proxy_to_node(self, node):
        """Forward this request verbatim to the node's manager over its loopback tunnel,
        inject the node's Basic-auth, and splice the switcher bar into HTML responses."""
        url = f"http://127.0.0.1:{node['local_port']}{self.path}"
        data = self._read_body() if self.command in ("POST", "PUT", "PATCH", "DELETE") else None
        fwd = {}
        for h in ("Content-Type", "Accept", "User-Agent"):
            v = self.headers.get(h)
            if v:
                fwd[h] = v
        u, pw = node_creds(node)
        if u:
            fwd["Authorization"] = "Basic " + base64.b64encode(f"{u}:{pw}".encode()).decode()
        req = urllib.request.Request(url, data=data, method=self.command, headers=fwd)
        try:
            resp = urllib.request.urlopen(req, timeout=30)
            status, rheaders, rbody = resp.status, resp.getheaders(), resp.read()
        except urllib.error.HTTPError as e:
            status = e.code
            rheaders = list(e.headers.items()) if e.headers else []
            try:
                rbody = e.read()
            except Exception:
                rbody = b""
        except Exception as e:
            return self._node_unreachable(node, str(e))
        ctype = next((v for k, v in rheaders if k.lower() == "content-type"), "")
        if "text/html" in ctype.lower():
            try:
                rbody = self._inject_switcher_str(
                    rbody.decode("utf-8", "replace"), node["name"],
                    node.get("label") or node["name"]).encode("utf-8")
            except Exception:
                pass
        self.send_response(status)
        skip = ("content-length", "transfer-encoding", "connection",
                "set-cookie", "content-encoding", "keep-alive")
        for k, v in rheaders:
            if k.lower() in skip:
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(rbody)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(rbody)

    def _node_unreachable(self, node, err):
        page = (
            "<!doctype html><html><head><meta charset='utf-8'><title>box unreachable</title>"
            "</head><body><div style='max-width:560px;margin:13vh auto;"
            "font:400 15px/1.5 system-ui,sans-serif;color:#cdd9e2;background:#0d141b;"
            "border:1px solid #1c2a36;border-radius:12px;padding:1.4rem'>"
            f"<h2 style='margin:.2rem 0 .6rem'>“{html.escape(node['name'])}” is unreachable</h2>"
            "<p style='opacity:.8'>The controller couldn't reach this box over its SSH tunnel:</p>"
            "<pre style='white-space:pre-wrap;background:#06090c;border:1px solid #1c2a36;"
            f"border-radius:8px;padding:.6rem;font-size:12px;color:#e08a8a'>{html.escape(err)}</pre>"
            "<p style='opacity:.8'>The tunnel keeps retrying in the background. Use the bar above "
            "to return to the controller or pick another box.</p>"
            "<button onclick=\"abmSelectNode('')\" style='background:#1c5;border:0;color:#06240f;"
            "font-weight:700;border-radius:8px;padding:.5rem .9rem;cursor:pointer'>"
            "Back to controller</button></div></body></html>")
        body = self._inject_switcher_str(page, node["name"],
                                         node.get("label") or node["name"]).encode("utf-8")
        self.send_response(502)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # ---- live control surface (Mission Control) ----
    CONTROL_STYLES = {"v1": "index.html", "v2": "v2.html", "v3": "v3.html"}
    CONTROL_ASSETS = {"abm-control-data.js", "abm-item-catalog.js", "control-live.js",
                      "index.html", "v2.html", "v3.html",
                      "control-v4-spatial-map.html",
                      "leaflet.js", "leaflet.css"}

    def _control_dir(self):
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "control")

    def _serve_control_page(self, q):
        """Serve the live Mission-Control surface page (themeable via ?style=v1|v2|v3).
        Assets are referenced absolutely (/control/<file>) so the page URL's trailing
        slash doesn't matter; the live wiring is in control-live.js."""
        style = (q.get("style", ["v1"])[0] or "v1").lower()
        fname = self.CONTROL_STYLES.get(style, "index.html")
        fp = os.path.join(self._control_dir(), fname)
        if not os.path.isfile(fp):
            fp = os.path.join(self._control_dir(), "index.html")
        try:
            with open(fp, "rb") as f:
                body = f.read()
        except OSError:
            return self._json({"error": "control UI not installed on this box"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _serve_control_asset(self, path):
        """Serve a whitelisted static asset from the repo's control/ dir."""
        rel = path[len("/control/"):]
        if rel not in self.CONTROL_ASSETS:
            return self._json({"error": "not found"}, 404)
        fp = os.path.join(self._control_dir(), rel)
        if not os.path.isfile(fp):
            return self._json({"error": "not found"}, 404)
        ctype = ("application/javascript; charset=utf-8" if rel.endswith(".js")
                 else "text/html; charset=utf-8" if rel.endswith(".html")
                 else "text/css; charset=utf-8" if rel.endswith(".css")
                 else "application/octet-stream")
        try:
            with open(fp, "rb") as f:
                body = f.read()
        except OSError:
            return self._json({"error": "not found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _viewer_relay(self, path, q):
        """Relay a bot's loopback viewer feed to the dashboard. The bot binds the viewer to 127.0.0.1 only, so the
        browser can't reach it directly — we fetch it server-side and pass it through. Cross-box is automatic: a
        selected remote node already proxies this whole request to that box's manager, which serves its local bot.
        Path: /api/instances/<name>/viewer/{state|map}. Port is resolved per-bot (instances.json
        `viewer_port`, else the bot's own config.json `server.viewer.port`, else 2998); ?port= overrides."""
        parts = path.split("/")
        # ['', 'api', 'instances', '<name>', 'viewer', 'state'|'map'|'chunks'|'inventory']
        if len(parts) < 6 or parts[4] != "viewer" or parts[5] not in ("state", "map", "chunks", "inventory"):
            return self._json({"error": "not found"}, 404)
        sub = parts[5]
        name = urllib.parse.unquote(parts[3])
        inst = self._cfg()["by_name"].get(name) or {}
        port = viewer_port_for(inst)
        if q.get("port"):                          # explicit override (ad-hoc / testing)
            try:
                p = int(q["port"][0])
                if 1024 <= p <= 65535:
                    port = p
            except (ValueError, TypeError, IndexError):
                pass
        if port and not q.get("port") and viewer_port_foreign(inst, port):
            port = None                            # another bot holds this port: show offline, never the wrong bot
        if not port:                               # viewer not enabled on this bot — don't fall back to 2998
            return self._json({"offline": True})
        upstream = {"state": "state.json", "map": "map.png", "chunks": "chunks", "inventory": "inventory"}[sub]
        url = f"http://127.0.0.1:{port}/viewer/{upstream}"
        if sub == "map":
            try:
                url += f"?size={max(64, min(512, int(q.get('size', ['256'])[0])))}"
            except (ValueError, TypeError, IndexError):
                pass
        elif sub == "chunks":
            try:
                r = max(8, min(64, int(q.get('r', ['48'])[0])))
                yb = max(8, min(96, int(q.get('yb', ['48'])[0])))
                ya = max(8, min(96, int(q.get('ya', ['48'])[0])))
                url += f"?r={r}&yb={yb}&ya={ya}"
            except (ValueError, TypeError, IndexError):
                pass
        try:
            resp = urllib.request.urlopen(url, timeout=5)
            body = resp.read()
            ctype = resp.headers.get("Content-Type") or ("application/json" if sub in ("state", "inventory") else "image/png")
        except Exception as e:
            if sub in ("state", "inventory"):
                return self._json({"offline": True, "error": str(e)[:120]})
            self.send_response(502)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        for hk in ("X-Center-X", "X-Center-Z", "X-Size", "X-Encoding"):  # map pan precision + chunk encoding
            hv = resp.headers.get(hk)
            if hv:
                self.send_header(hk, hv)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _tile_blank(self, max_age=600):
        """Serve the 1x1 transparent PNG for void/missing tiles."""
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(_MAP_TILE_BLANK)))
        self.send_header("Cache-Control", "public, max-age=%d" % max_age)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(_MAP_TILE_BLANK)

    def _map_tile_proxy(self, path):
        """Serve a 2b2t.place satellite tile through the bounded on-demand cache (see MAP_TILE_*).
        Path: /api/map/tile/<layer>/<lod>/<dim>/<tx>/<ty>. Every component is strictly bounded and the
        super-tile folder is recomputed here, so the upstream URL is never attacker-shaped (no SSRF)."""
        parts = path.split("/")
        # ['', 'api', 'map', 'tile', layer, lod, dim, tx, ty]
        if len(parts) != 9:
            return self._json({"error": "not found"}, 404)
        layer = parts[4]
        if layer not in MAP_TILE_LAYERS:
            return self._json({"error": "bad layer"}, 400)
        try:
            lod, dim, tx, ty = int(parts[5]), int(parts[6]), int(parts[7]), int(parts[8])
        except (ValueError, TypeError):
            return self._json({"error": "bad tile coords"}, 400)
        if not (0 <= lod <= 10 and 0 <= dim <= 2 and abs(tx) < (1 << 25) and abs(ty) < (1 << 25)):
            return self._json({"error": "tile out of range"}, 400)
        # super-tile folder: truncate toward zero to match the site's `(t/32)>>0`
        sx, sy = int(tx / 32), int(ty / 32)
        rel = "%s/%d/%d/%d/%d/t.%d.%d.webp" % (layer, lod, dim, sx, sy, tx, ty)
        upstream = "%s/tiles/%s" % (MAP_TILE_HOST, rel)
        key = hashlib.sha1(rel.encode()).hexdigest()
        cpath = os.path.join(MAP_TILE_CACHE_DIR, key + ".webp")
        mpath = cpath + ".miss"

        body = None
        if MAP_TILE_CACHE_MB > 0:
            try:
                with open(cpath, "rb") as f:
                    body = f.read()
                os.utime(cpath, None)                     # bump LRU mtime
            except OSError:
                body = None
            if body is None:
                try:
                    if time.time() - os.path.getmtime(mpath) < MAP_TILE_MISS_TTL:
                        return self._tile_blank()          # fresh negative cache → void
                except OSError:
                    pass

        if body is None:                                   # cache miss → fetch upstream
            try:
                req = urllib.request.Request(
                    upstream, headers={"User-Agent": MAP_TILE_UA, "Accept": "image/webp,image/*,*/*"})
                resp = urllib.request.urlopen(req, timeout=8)
                data = resp.read()
                ctype = resp.headers.get("Content-Type", "")
            except urllib.error.HTTPError as e:
                if e.code in (403, 404, 204, 410):
                    self._tile_mark_miss(mpath)
                    return self._tile_blank()
                self.send_response(502); self.send_header("Content-Length", "0"); self.end_headers()
                return
            except Exception:
                self.send_response(502); self.send_header("Content-Length", "0"); self.end_headers()
                return
            if not data or "image" not in ctype:
                self._tile_mark_miss(mpath)
                return self._tile_blank()
            body = data
            if MAP_TILE_CACHE_MB > 0:
                self._tile_store(cpath, mpath, body)

        self.send_response(200)
        self.send_header("Content-Type", "image/webp")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _tile_mark_miss(self, mpath):
        if MAP_TILE_CACHE_MB <= 0:
            return
        try:
            os.makedirs(MAP_TILE_CACHE_DIR, exist_ok=True)
            with open(mpath, "wb"):
                pass                                       # 0-byte marker, mtime = now
            with _MAP_TILE_LOCK:
                _map_tile_evict()
        except OSError:
            pass

    def _tile_store(self, cpath, mpath, body):
        try:
            os.makedirs(MAP_TILE_CACHE_DIR, exist_ok=True)
            tmp = "%s.tmp-%d" % (cpath, threading.get_ident())
            with open(tmp, "wb") as f:
                f.write(body)
            os.replace(tmp, cpath)
            try:
                os.remove(mpath)                           # clear any stale negative marker
            except OSError:
                pass
        except OSError:
            return
        with _MAP_TILE_LOCK:
            _map_tile_evict()

    def _control_post_allowed(self, princ, sub, data, name):
        """Fine-grained authorization for a named user's control POST (toggles / free-form commands /
        config writes). Owners/admins resolve to all-true perms so they pass. Guests never reach here as
        'user'. Deny-by-default: a non-console user may only send an exact `<allowed-module> on|off`.
        Perms are resolved against the user's role ON THIS BOT (`name`), so per-bot roles apply."""
        perms = self._perms_for(princ, name)
        can_use = perms.get("can_use") or (lambda _i: False)
        can_config = perms.get("can_config") or (lambda _i: False)
        try:
            body = json.loads(data or b"{}")
        except (ValueError, TypeError):
            return False
        if sub == "command":
            if perms.get("console"):
                return True
            m = _TOGGLE_RE.match((body.get("command") or "").strip())
            if not m:
                return False
            mid = _RAW2MOD.get(m.group(1).lower())
            return bool(mid and can_use(mid))
        if sub == "config":
            parts = (body.get("path") or "").split(".")
            if len(parts) >= 3 and parts[0] == "client" and parts[1] == "extra":
                mid = _RAW2MOD.get(parts[2].lower())
                return bool(mid and can_config(mid))
            return False                          # non-module roots (auth/discord/db/server) = owner-only
        return True

    def _control_relay(self, path, q):
        """Relay a bot's loopback /control/* endpoints. GET state|commands; POST command (forwards the JSON body).
        Same per-bot port resolution + cross-box behaviour as the viewer relay. The bot 403s `command` unless its
        `server.viewer.control` flag is on — that status is forwarded through."""
        parts = path.split("/")  # ['', 'api', 'instances', '<name>', 'control', 'state'|'commands'|'command'|'config'|'lookingat']
        if len(parts) < 6 or parts[4] != "control" or parts[5] not in ("state", "commands", "command", "config", "lookingat"):
            return self._json({"error": "not found"}, 404)
        sub = parts[5]
        name = urllib.parse.unquote(parts[3])
        inst = self._cfg()["by_name"].get(name) or {}
        port = viewer_port_for(inst)
        if q.get("port"):
            try:
                p = int(q["port"][0])
                if 1024 <= p <= 65535:
                    port = p
            except (ValueError, TypeError, IndexError):
                pass
        if port and not q.get("port") and viewer_port_foreign(inst, port):
            port = None                            # another bot holds this port: show offline, never the wrong bot
        if not port:                               # viewer not enabled on this bot — don't fall back to 2998
            return self._json({"offline": True})
        url = f"http://127.0.0.1:{port}/control/{sub}"
        # command is always a POST; config mirrors the incoming method (GET read / POST field write)
        is_post = sub == "command" or (sub == "config" and self.command == "POST")
        # read the POST body ONCE up front so we can both authorize it (per-module/console) and relay it
        data = self._read_body() if (is_post and self.command == "POST") else b"{}"
        if is_post and self.command == "POST":
            princ = self._principal(self._cfg())
            if princ and princ.get("type") == "user" and not self._control_post_allowed(princ, sub, data, name):
                return self._json({"error": "forbidden"}, 403)
        try:
            if is_post:
                req = urllib.request.Request(url, data=data or b"{}", method="POST",
                                            headers={"Content-Type": "application/json"})
                resp = urllib.request.urlopen(req, timeout=20)   # a command may take a while
            else:
                resp = urllib.request.urlopen(url, timeout=8)
            body = resp.read()
            ctype = resp.headers.get("Content-Type") or "application/json"
        except urllib.error.HTTPError as e:                       # forward the bot's status (e.g. 403 control off)
            try:
                body = e.read()
            except Exception:
                body = b"{}"
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        except Exception as e:
            return self._json({"offline": True, "error": str(e)[:120]})
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _viewer_stream(self, path, q, node):
        """Stream a bot's ~20 Hz SSE state feed (text/event-stream) straight through to the browser, unbuffered.
        Picks its upstream symmetrically: on the controller (a node is selected) it streams from that box's
        manager — which runs this same code with no node selected and so streams from its local bot; on a leaf
        box it streams from the bot's loopback /viewer/stream. The browser's EventSource falls back to polling
        if this can't be opened, so a 503 here is a soft failure."""
        parts = path.split("/")  # ['', 'api', 'instances', '<name>', 'viewer', 'stream']
        if len(parts) < 6:
            return self._json({"error": "not found"}, 404)
        name = urllib.parse.unquote(parts[3])
        hdrs = {"Accept": "text/event-stream"}
        if node is not None:
            url = f"http://127.0.0.1:{node['local_port']}{self.path}"
            u, pw = node_creds(node)
            if u:
                hdrs["Authorization"] = "Basic " + base64.b64encode(f"{u}:{pw}".encode()).decode()
        else:
            inst = self._cfg()["by_name"].get(name) or {}
            port = viewer_port_for(inst)
            if q.get("port"):
                try:
                    p = int(q["port"][0])
                    if 1024 <= p <= 65535:
                        port = p
                except (ValueError, TypeError, IndexError):
                    pass
            if port and not q.get("port") and viewer_port_foreign(inst, port):
                port = None                            # another bot holds this port: show offline, never the wrong bot
            if not port:                           # viewer not enabled — EventSource sees 503 and stops retrying hard
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            url = f"http://127.0.0.1:{port}/viewer/stream"
        try:
            up = urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=10)
        except Exception:
            self.send_response(503)        # browser EventSource sees this and falls back to polling
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")   # discourage any intermediary buffering
            self.end_headers()
            while True:
                line = up.readline()       # forwards each SSE line as it arrives (low latency)
                if not line:
                    break
                self.wfile.write(line)
                self.wfile.flush()
        except Exception:
            pass                            # client/upstream disconnected — end the stream quietly
        finally:
            try:
                up.close()
            except Exception:
                pass

    # ---- routing ----
    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)
        cfg = self._cfg()

        # Discord ticket bot API: its own bearer-token auth, loopback only (see bot_api.py)
        if path.startswith("/api/bot/"):
            return bot_api.handle(sys.modules[__name__], self, cfg, "GET", path)

        # whether auth is on, expose it so the login page can decide what to show
        if path == "/api/authstatus":
            return self._authstatus(cfg, (q.get("inst", [""])[0] or "").strip() or None)

        # share-link redemption: mints a scoped guest session (before the auth gate)
        msh = self._SHARE_RE.match(path)
        if msh:
            return self._redeem_share(cfg, msh.group(1))

        # invite-link landing page: the invitee sets a username+password to create their account
        # (before the auth gate — they don't have one yet)
        miv = self._INVITE_RE.match(path)
        if miv:
            return self._serve_invite_page(cfg, miv.group(1))

        # First run: the setup wizard owns the UI until a login is created
        # (or the user explicitly skips to run open on localhost).
        if self._needs_setup(cfg):
            if path in ("/", "/index.html", "/login", "/setup"):
                return self._html(SETUP_PAGE)
            return self._json({"error": "setup required"}, 401)

        princ = self._principal(cfg)
        if princ is None:
            # unauthenticated: only the login page and its check are reachable
            if path in ("/", "/index.html", "/login"):
                return self._html(LOGIN_PAGE)
            return self._json({"error": "unauthorized"}, 401)

        # controller: a selected node proxies the whole UI through its SSH tunnel.
        # Guests never drive box-switching — _guest_gate enforces scope/capability and
        # resolves the node from the grant's target instead of the abm_node cookie.
        allow, node = self._guest_gate(princ, path, "GET", q)
        if not allow:
            return
        # The viewer SSE feed must stream, so it bypasses the buffering node-proxy: handle it here and
        # let _viewer_stream pick its upstream (the selected box's manager, else the local bot).
        if path.startswith("/api/instances/") and path.endswith("/viewer/stream"):
            return self._viewer_stream(path, q, node)
        # Satellite tiles are global public map data (no bot/node context): serve them from
        # whichever box the browser is already talking to, never hop to a selected node.
        if path.startswith("/api/map/tile/"):
            return self._map_tile_proxy(path)
        if node is not None and not self._is_switcher_path(path):
            return self._proxy_to_node(node)

        if path == "/" or path == "/index.html":
            page = PAGE.replace("__ABM_VERSION__", __version__)
            if load_nodes()["nodes"]:
                page = self._inject_switcher_str(page, "")
            return self._html(page)

        if path == "/logout":
            tok = self._cookie_token()
            if tok:
                _SESSIONS.pop(tok, None)
            self.send_response(302)
            self.send_header("Location", "/")
            self._set_session_cookie(None, clear=True)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/control" or path == "/control/":
            return self._serve_control_page(q)
        if path.startswith("/control/"):
            return self._serve_control_asset(path)

        if path.startswith("/api/instances/") and "/viewer/" in path:
            return self._viewer_relay(path, q)

        # explored-chunk map tiles + per-bot record state + waypoints (local; a selected remote
        # node was already proxied above, and serves these from its own disk the same way).
        if path.startswith("/api/instances/") and "/map/" in path:
            mm = re.match(r"^/api/instances/([^/]+)/map/explored/(\d+)/(\d+)/(-?\d+)/(-?\d+)$", path)
            if mm:
                name = urllib.parse.unquote(mm.group(1))
                dim, lod, tx, ty = int(mm.group(2)), int(mm.group(3)), int(mm.group(4)), int(mm.group(5))
                if lod != 0:
                    return self._tile_blank(30)          # v1 stores lod0 only; Leaflet scales other zooms
                try:
                    with open(_explored_tile_path(name, dim, 0, tx, ty), "rb") as f:
                        data = f.read()
                except Exception:
                    return self._tile_blank(30)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")   # tiles change as the bot explores
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
                return
            mr = re.match(r"^/api/instances/([^/]+)/map/(record|waypoints)$", path)
            if mr:
                name = urllib.parse.unquote(mr.group(1))
                if mr.group(2) == "record":
                    return self._json({"on": explored_is_recording(name), "pil": _PIL_OK})
                return self._json({"waypoints": waypoints_load(name)})
            return self._json({"error": "not found"}, 404)

        if path.startswith("/api/instances/") and "/control/" in path:
            return self._control_relay(path, q)

        if path == "/api/scan":
            return self._json({"sessions": scan(self._cfg())})

        if path == "/api/proxies":
            c = self._cfg()
            return self._json({"proxies": list_proxies(c), "pool": get_proxy_pool(c)})

        if path == "/api/files":
            try:
                return self._json(fs_list(self._cfg(), q.get("path", [""])[0]))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        if path == "/api/files/read":
            try:
                return self._json(fs_read(self._cfg(), q.get("path", [""])[0]))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # download a file (streamed) or a folder (zipped on the fly)
        if path == "/api/files/download":
            try:
                target = q.get("path", [""])[0]
                rp = _resolve_in_roots(target, file_roots(cfg))
                if os.path.isdir(rp):
                    abspath, name, cleanup = fs_zip_dir(cfg, target)
                else:
                    abspath, name, cleanup = fs_download(cfg, target)
                return self._send_file(abspath, name, cleanup=cleanup)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        if path == "/api/schema":
            return self._json({"schema": ZENITH_SCHEMA})

        if path == "/api/settings":
            return self._json(get_settings(self._cfg()))

        # is the manager behind its upstream branch? (cached quiet git fetch; no pull)
        if path == "/api/update/check":
            force = q.get("force", ["0"])[0] in ("1", "true", "yes")
            return self._json(update_available(force=force))

        # controller: registered nodes (other boxes) + live tunnel status. Always served
        # locally (never proxied) so the box-switcher works while a node is selected.
        if path == "/api/nodes":
            reg = load_nodes()
            return self._json({"nodes": [node_public_view(n, TUNNELS) for n in reg["nodes"]]})

        # controller: a box's file-manager roots (for the cross-box transfer dest default).
        # Served locally so it works even while a node is selected.
        if path == "/api/box/roots":
            try:
                return self._json({"roots": box_roots(self._cfg(), load_nodes(),
                                                       q.get("box", [""])[0])})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # automation: job definitions + live runtime (next/last run, watchdog tries)
        if path == "/api/schedules":
            sched = self._cfg()["raw"].get("settings", {}).get("schedules") or {"notify_webhook": "", "jobs": []}
            rt = SCHEDULER.snapshot() if SCHEDULER is not None else {}
            return self._json({"schedules": sched, "runtime": rt})

        # controller: aggregated status of this box + every node (the Fleet view)
        if path == "/api/fleet/status":
            return self._json({"fleet": fleet_aggregate(self._cfg())})

        # controller: DigitalOcean droplets + regions/sizes for the connect/provision UI
        if path == "/api/nodes/do":
            reg = load_nodes()
            tok = do_token_saved(reg)
            if not tok:
                return self._json({"token_saved": False})
            try:
                fleet = _fleet_mod()
                droplets = []
                for d in fleet.do_list_droplets(tok):
                    pub, _priv = fleet.droplet_ips(d)
                    droplets.append({"id": d.get("id"), "name": d.get("name"),
                                     "region": (d.get("region") or {}).get("slug"),
                                     "status": d.get("status"),
                                     "size": (d.get("size") or {}).get("slug") or d.get("size_slug"),
                                     "public_ip": pub})
                regions = [{"slug": r.get("slug"), "name": r.get("name")}
                           for r in fleet.do_list_regions(tok)]
                sizes = sorted(
                    ({"slug": s.get("slug"), "memory": s.get("memory"),
                      "vcpus": s.get("vcpus"), "price": s.get("price_monthly")}
                     for s in fleet.do_list_sizes(tok) if str(s.get("slug", "")).startswith("s-")),
                    key=lambda s: (s.get("price") or 0))
                return self._json({"token_saved": True, "droplets": droplets,
                                   "regions": regions, "sizes": sizes,
                                   "default_size": DO_NODE_SIZE})
            except ValueError as e:
                # token is saved but the DO call failed (bad token / network) — surface
                # the message in-band so the UI can show it (200, not an HTTP error)
                return self._json({"token_saved": True, "error": str(e)})

        # controller: progress of an in-flight droplet provision
        if path == "/api/nodes/do/job":
            return self._json(PROVISION_JOB.snapshot())

        if path == "/api/system/info":
            return self._json(_sysinfo())

        # connection info for the reconnect panel (bookmark URL + tunnel command)
        if path == "/api/connection":
            return self._json({"port": self.bind_port, "user": _run_user(),
                               "public_ip": public_ip()})

        # download a reconnect shortcut for the user's local machine
        if path == "/api/connection/script":
            ostype = q.get("os", ["windows"])[0]
            if ostype not in ("windows", "mac", "linux"):
                return self._json({"error": "os must be windows|mac|linux"}, 400)
            fname, mime, text = reconnect_script(
                ostype, q.get("ip", [""])[0], q.get("user", [""])[0],
                q.get("port", [str(self.bind_port)])[0])
            body = text.encode()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # download a launcher that tunnels into EVERY box (controller + nodes)
        if path == "/api/connection/multiscript":
            ostype = q.get("os", ["windows"])[0]
            if ostype not in ("windows", "mac", "linux"):
                return self._json({"error": "os must be windows|mac|linux"}, 400)
            conn = {"ip": q.get("ip", [""])[0], "user": q.get("user", [""])[0],
                    "port": q.get("port", [str(self.bind_port)])[0]}
            fname, mime, text = multi_reconnect_script(ostype, conn, load_nodes()["nodes"])
            body = text.encode()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # download a config backup of this box (instances + connected nodes)
        if path == "/api/backup":
            bundle = json.dumps(make_backup(self._cfg()), indent=2).encode()
            fname = f"abm-backup-{socket.gethostname()}-{time.strftime('%Y%m%d')}.json"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(bundle)))
            self.end_headers()
            self.wfile.write(bundle)
            return

        if path == "/api/system/job":
            return self._json(SYS_JOB.snapshot())

        if path == "/api/deploy/job":
            return self._json(DEPLOY_JOB.snapshot())

        if path == "/api/migrate/job":
            return self._json(MIGRATE_JOB.snapshot())

        m = re.match(r"^/api/instances/([^/]+)/plugins/install/job$", path)
        if m:
            return self._json(plugin_install_job(urllib.parse.unquote(m.group(1))))

        # My Notifications: this identity's personal topic + every bot they can see with its
        # event checklist + current prefs. Reachable by owner/user/guest alike (see _classify_guest).
        if path == "/api/notify_prefs":
            bundle = notify_prefs_bundle(cfg, princ)
            if bundle is None:
                return self._json({"error": "unauthorized"}, 401)
            return self._json(bundle)

        if path == "/api/instances":
            cfg = self._cfg()

            def _row(i):
                st = instance_status(i)
                row = {
                    "name": i["name"],
                    "dir": i["dir"],
                    "launch_cmd": i["launch_cmd"],
                    "status": st,
                    "autostart": bool(i.get("autostart")),
                    "limits": limits_view(i),
                    "proxy": proxy_info(i["dir"]),
                    "mc_user": mc_username(i),                                     # the Minecraft account it plays as
                    "conn": connection_state(i, st),
                    "route": route_rank.bot_route(sys.modules[__name__], cfg, i),   # measured ping to 2b2t
                }
                if st == "running":
                    try:
                        row["stats"] = instance_stats(i)
                    except Exception:
                        row["stats"] = None
                return row

            insts = cfg["instances"]
            if princ and not self._is_owner(princ) and princ.get("type") in ("guest", "user"):
                # scoped principals (guest links + non-admin users) see only their granted bots —
                # local filtered here, remote fetched per-node
                sc = princ["scope"]
                local_names = {t["name"] for t in sc.get("targets", []) if not t.get("node")}
                local = cfg["instances"] if sc.get("all") else [i for i in insts if i["name"] in local_names]
                out = [_row(i) for i in local]
                remote = {}
                for t in sc.get("targets", []):
                    if t.get("node"):
                        remote.setdefault(t["node"], set()).add(t["name"])
                for nodename, names in remote.items():
                    nd = find_node(load_nodes(), nodename)
                    if not nd:
                        continue
                    try:
                        data = node_request(nd, "GET", "/api/instances", timeout=8)
                        for row in (data or {}).get("instances", []):
                            if row.get("name") in names:
                                row["node"] = nodename
                                out.append(row)
                    except Exception:
                        pass
                return self._json({"instances": out})

            return self._json({"instances": [_row(i) for i in insts]})

        if path == "/api/shares":
            if not self._guard_owner(princ):
                return
            cfg = self._cfg()
            return self._json({"shares": [share_public_view(cfg, g) for g in _shares(cfg)]})

        if path == "/api/shares/audit":
            if not self._guard_owner(princ):
                return
            return self._json({"audit": list(reversed(_GUEST_AUDIT[-60:]))})

        if path == "/api/users":
            if not self._guard_owner(princ):
                return
            cfg = self._cfg()
            return self._json({"users": [user_public_view(cfg, u) for u in _users(cfg)],
                               "invites": [invite_public_view(i) for i in _invites(cfg)
                                           if invite_status(i) == "pending"],
                               "modules": module_catalog(),
                               "owner": _owner_username(cfg)})

        if path == "/api/share/tunnel":
            if not self._guard_owner(princ):
                return
            cfg = self._cfg()
            st = SHARE.status(cfg)
            st["password_set"] = auth_configured(cfg)
            st["providers"] = SHARE.catalog(cfg)
            return self._json(st)

        m = re.match(r"^/api/instances/([^/]+)/logs$", path)
        if m:
            cfg = self._cfg()
            inst = self._find(cfg, m.group(1))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            lines = int(q.get("lines", ["300"])[0])
            return self._json({"logs": logs(inst, lines)})

        m = re.match(r"^/api/instances/([^/]+)/config$", path)
        if m:
            cfg = self._cfg()
            inst = self._find(cfg, m.group(1))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            text, p = read_instance_config(inst)
            return self._json({"path": p, "exists": text is not None, "config": text or ""})

        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        cfg = self._cfg()

        # Discord ticket bot API: its own bearer-token auth, loopback only (see bot_api.py)
        if path.startswith("/api/bot/"):
            return bot_api.handle(sys.modules[__name__], self, cfg, "POST", path)

        # First-run setup wizard: create the first login from the browser
        # (replaces `abm setpassword`). Only reachable while no auth exists,
        # so it can never be used to reset an existing password.
        if path == "/api/setup":
            if auth_configured(cfg):
                return self._json({"error": "a login is already configured"}, 409)
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            try:
                set_password(cfg, p.get("username", "").strip(), p.get("password", ""))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            # log the new admin straight in
            cfg = self._cfg()
            return self._json({"ok": True}, cookie=_new_session(session_epoch(cfg)))

        # First-run "skip" — run open on localhost, remember the choice so the
        # wizard doesn't reappear every visit.
        if path == "/api/setup/skip":
            if not self._needs_setup(cfg):
                return self._json({"ok": True})
            cfg["raw"].setdefault("settings", {})["setup_skipped"] = True
            save_config(cfg)
            return self._json({"ok": True})

        # login is the one POST reachable without a session
        if path == "/api/login":
            ip = self._client_ip()
            if _rate_limited(ip):
                return self._json({"error": "too many attempts, wait a few minutes"}, 429)
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            user = p.get("username", "")
            pw = p.get("password", "")
            # owner login first (settings.auth or legacy env), then named user accounts
            owner_ok = verify_password(cfg, user, pw) if auth_configured(cfg) else (
                bool(ABM_USER) and user == ABM_USER and pw == ABM_PASS)
            if owner_ok:
                return self._json({"ok": True}, cookie=_new_session(session_epoch(cfg)))
            u = verify_user(cfg, user, pw)
            if u:
                touch_user_login(cfg, u["id"])
                return self._json({"ok": True, "user": u.get("username"), "role": u.get("role")},
                                  cookie=_new_session(session_epoch(cfg), user=u))
            _record_fail(ip)
            return self._json({"error": "invalid credentials"}, 401)

        # invite redemption: create a named account from an invite link, then sign in (pre-auth —
        # the invitee has no account yet). Rate-limited like login/share redemption.
        if path == "/api/invite/redeem":
            ip = self._client_ip()
            if _rate_limited(ip):
                return self._json({"error": "too many attempts, wait a few minutes"}, 429)
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            try:
                u = redeem_invite(cfg, p.get("token", ""), p.get("username", ""), p.get("password", ""))
            except ValueError as e:
                _record_fail(ip)
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "user": u.get("username")},
                              cookie=_new_session(session_epoch(cfg), user=u))

        # ntfy relay: a bot process POSTs here instead of a real ntfy server once notify_relay is
        # on for it (see set_ntfy_relay). No session cookie exists for a local bot process, so this
        # is pre-auth like /api/setup and /api/login above - loopback IP + the per-bot token baked
        # into the URL are the only checks, since there's no other credential to present.
        m = _NOTIFY_RELAY_RE.match(path)
        if m:
            return self._handle_notify_relay(cfg, m.group(1), m.group(2))

        princ = self._principal(cfg)
        if princ is None:
            return self._json({"error": "unauthorized"}, 401)

        # controller: proxy mutating requests to the selected node too (skip switcher controls).
        # Guests are scoped by grant (no box-switch cookie); _guest_gate may route to a remote node.
        pq = parse_qs(urlparse(self.path).query)
        allow, node = self._guest_gate(princ, path, "POST", pq)
        if not allow:
            return
        if node is not None and not self._is_switcher_path(path):
            return self._proxy_to_node(node)

        # Windows host setup, driven from the browser wizard (no command line): Java + start-at-boot.
        # Owner-only and behind the session check above -- both actions change the host. The setup
        # wizard calls this right after creating the login, whose cookie it already carries.
        # Body: {"action": "status" | "java" | "boot_on" | "boot_off"}. Java blocks while it downloads.
        if path == "/api/win_setup":
            if not IS_WINDOWS:
                return self._json({"error": "Windows-only"}, 400)
            if not self._is_owner(princ):
                return self._json({"error": "owner only"}, 403)
            try:
                action = (json.loads(self._read_body() or b"{}").get("action") or "status")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            msg = ""
            ok = True
            if action == "java":
                ok = platform_win.ensure_java()
                msg = "Java is ready." if ok else "Couldn't download Java -- check this PC's internet connection and try again."
            elif action in ("boot_on", "boot_off"):
                ok, msg = platform_win.set_boot_task(action == "boot_on", self.cfg_path, port=Handler.bind_port)
            elif action != "status":
                return self._json({"error": "unknown action"}, 400)
            return self._json({"ok": ok, "message": msg, "java": bool(shutil.which("java")),
                               "boot": platform_win.boot_task_state(), "admin": platform_win.is_admin()})

        # live control plane: POST a command to a bot, or write a config field (forwarded to its loopback /control/*)
        if path.startswith("/api/instances/") and (path.endswith("/control/command") or path.endswith("/control/config")):
            return self._control_relay(path, pq)

        # spatial map: flip a bot's chunk-recording toggle, or add/delete a per-bot waypoint
        mr = re.match(r"^/api/instances/([^/]+)/map/(record|waypoints)$", path)
        if mr:
            name = urllib.parse.unquote(mr.group(1))
            try:
                body = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            if mr.group(2) == "record":
                on = bool(body.get("on"))
                explored_set_record(name, on, self.cfg_path)
                return self._json({"ok": True, "on": on, "pil": _PIL_OK})
            wps = waypoints_load(name)
            if body.get("del") is not None:
                did = str(body.get("del"))
                wps = [w for w in wps if str(w.get("id")) != did]
            else:
                wp = {
                    "id": str(body.get("id") or "wp%d" % (int(time.time() * 1000) % 1000000000)),
                    "x": int(body.get("x", 0)), "z": int(body.get("z", 0)), "dim": int(body.get("dim", 0)),
                    "label": str(body.get("label", "Waypoint"))[:60],
                    "color": str(body.get("color", "#5cc8ff"))[:9],
                }
                wps = [w for w in wps if str(w.get("id")) != wp["id"]] + [wp]
            waypoints_save(name, wps)
            return self._json({"ok": True, "waypoints": wps})

        # controller: set/clear which box this browser is viewing (abm_node cookie)
        if path == "/api/node/select":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            name = (p.get("name") or "").strip()
            if name and not find_node(load_nodes(), name):
                return self._json({"error": "no such node"}, 404)
            body = json.dumps({"ok": True, "selected": name}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if name:
                self.send_header("Set-Cookie",
                                 f"abm_node={name}; Path=/; SameSite=Strict; Max-Age={SESSION_TTL}")
            else:
                self.send_header("Set-Cookie", "abm_node=; Path=/; SameSite=Strict; Max-Age=0")
            self.end_headers()
            self.wfile.write(body)
            return

        # share links (owner-only; controller-local)
        if path == "/api/shares":
            if not self._guard_owner(princ):
                return
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            cfg = self._cfg()
            try:
                grant, token = new_share(cfg, p.get("label"), p.get("targets") or [],
                                         bool(p.get("all")), p.get("capability", "view"),
                                         p.get("ttl_days"))
            except (ValueError, TypeError) as e:
                return self._json({"error": str(e)}, 400)
            url = f"{share_base_url(self)}/s/{token}"
            return self._json({"ok": True, "share": share_public_view(cfg, grant), "url": url})

        if path == "/api/shares/revoke":
            if not self._guard_owner(princ):
                return
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            cfg = self._cfg()
            return self._json({"ok": revoke_share(cfg, (p.get("id") or "").strip())})

        if path == "/api/shares/revoke_all":
            if not self._guard_owner(princ):
                return
            cfg = self._cfg()
            return self._json({"ok": True, "epoch": bump_shares_epoch(cfg)})

        # admin mute: silence a guest link's personal notifications (all bots) without revoking
        # their dashboard access - see clear_notification_prefs
        if path == "/api/shares/mute_notify":
            if not self._guard_owner(princ):
                return
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            cfg = self._cfg()
            sid = (p.get("id") or "").strip()
            if not find_share_by_id(cfg, sid):
                return self._json({"error": "no such share"}, 404)
            clear_notification_prefs(cfg, "share", sid)
            return self._json({"ok": True})

        # named user accounts + invites (owner/admin only; controller-local)
        if path == "/api/users":
            if not self._guard_owner(princ):
                return
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            cfg = self._cfg()
            try:
                u = new_user(cfg, p.get("username", ""), p.get("password", ""),
                             p.get("role", "view"), bool(p.get("all")), p.get("targets") or [])
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "user": user_public_view(cfg, u)})

        mu = re.match(r"^/api/users/([^/]+)/password$", path)
        if mu:
            if not self._guard_owner(princ):
                return
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            cfg = self._cfg()
            try:
                ok = set_user_password(cfg, mu.group(1), p.get("password", ""))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True}) if ok else self._json({"error": "no such user"}, 404)

        mu = re.match(r"^/api/users/([^/]+)/delete$", path)
        if mu:
            if not self._guard_owner(princ):
                return
            cfg = self._cfg()
            return self._json({"ok": delete_user(cfg, mu.group(1))})

        # admin mute: silence a named user's personal notifications (all bots) without touching
        # their role/access - see clear_notification_prefs
        mu = re.match(r"^/api/users/([^/]+)/mute_notify$", path)
        if mu:
            if not self._guard_owner(princ):
                return
            cfg = self._cfg()
            if not find_user_by_id(cfg, mu.group(1)):
                return self._json({"error": "no such user"}, 404)
            clear_notification_prefs(cfg, "user", mu.group(1))
            return self._json({"ok": True})

        mu = re.match(r"^/api/users/([^/]+)$", path)
        if mu:
            if not self._guard_owner(princ):
                return
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            cfg = self._cfg()
            try:
                u = update_user(cfg, mu.group(1), role=p.get("role"), all_=p.get("all"),
                                targets=p.get("targets"), disabled=p.get("disabled"),
                                perms=(p["perms"] if "perms" in p else "__keep__"))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if not u:
                return self._json({"error": "no such user"}, 404)
            return self._json({"ok": True, "user": user_public_view(cfg, u)})

        if path == "/api/invites":
            if not self._guard_owner(princ):
                return
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            cfg = self._cfg()
            try:
                inv, token = new_invite(cfg, p.get("label"), p.get("role", "view"),
                                        bool(p.get("all")), p.get("targets") or [],
                                        p.get("username"), p.get("ttl_days"))
            except (ValueError, TypeError) as e:
                return self._json({"error": str(e)}, 400)
            url = f"{share_base_url(self)}/i/{token}"
            return self._json({"ok": True, "invite": invite_public_view(inv), "url": url})

        mi = re.match(r"^/api/invites/([^/]+)/revoke$", path)
        if mi:
            if not self._guard_owner(princ):
                return
            cfg = self._cfg()
            return self._json({"ok": revoke_invite(cfg, mi.group(1))})

        if path == "/api/share/tunnel":
            if not self._guard_owner(princ):
                return
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            cfg = self._cfg()
            ps = cfg["raw"].setdefault("settings", {}).setdefault("public_share", {})
            ps.setdefault("providers", {})
            ps.setdefault("provider", "cloudflare-quick")
            action = p.get("action") or ("enable" if "enable" in p else None)
            restart_active = False     # NB: don't name this `restart` — that shadows the module-level restart()
            if action == "config":
                pid = p.get("provider")
                prov = SHARE.providers.get(pid)
                if not prov:
                    return self._json({"error": "unknown provider"}, 400)
                store = ps["providers"].setdefault(pid, {})
                incoming = p.get("config") or {}
                for n in getattr(prov, "needs", []):
                    if n["key"] not in incoming:
                        continue
                    val = (incoming.get(n["key"]) or "").strip()
                    if n.get("secret"):
                        if val:
                            store[n["key"]] = _b64enc(val)      # only overwrite a secret if a new one was typed
                        elif incoming.get(n["key"]) == "":
                            store.pop(n["key"], None)           # blank-on-purpose clears it (handled by UI flag)
                    else:
                        store[n["key"]] = val
                restart_active = True                           # new domain/token must actually take effect
            elif action == "select":
                pid = p.get("provider")
                if pid not in SHARE.providers:
                    return self._json({"error": "unknown provider"}, 400)
                ps["provider"] = pid
            elif action == "enable":
                enable = bool(p.get("enable"))
                # never put the dashboard on the public internet without a login in front of it
                if enable and not auth_configured(cfg):
                    return self._json({"error": "Set a dashboard password first — public sharing would "
                                                "otherwise expose full control to anyone with the URL."}, 400)
                ps["enabled"] = enable
            elif action == "install":
                # download / set up the chosen provider's helper in the BACKGROUND (downloads are tens of
                # MB and would otherwise block the request long enough for the browser to time out). Return
                # immediately; the UI polls until catalog.installed flips true. No settings change / reconcile.
                pid = p.get("provider")
                prov = SHARE.providers.get(pid)
                if not prov:
                    return self._json({"error": "unknown provider"}, 400)
                if not getattr(prov, "installable", True):
                    return self._json({"error": "nothing to install for this provider"}, 400)
                try:
                    already = prov.installed()
                except Exception:
                    already = False
                if not already:
                    SHARE.install_async(cfg, pid)
                st = SHARE.status(cfg)
                st["password_set"] = auth_configured(cfg)
                st["providers"] = SHARE.catalog(cfg)
                return self._json(st)
            else:
                return self._json({"error": "bad request"}, 400)
            save_config(cfg)
            SHARE.reconcile(cfg, self.bind_port, restart_active=restart_active)
            st = SHARE.status(cfg)
            st["password_set"] = auth_configured(cfg)
            st["providers"] = SHARE.catalog(cfg)
            return self._json(st)

        # bulk actions
        m = re.match(r"^/api/(start|stop|restart)_all$", path)
        if m:
            action = {"start": start, "stop": stop, "restart": restart}[m.group(1)]
            results = {i["name"]: action(i) for i in cfg["instances"]}
            return self._json({"results": results})

        # save settings (theme / system toggle)
        if path == "/api/settings":
            try:
                p = json.loads(self._read_body() or b"{}")
                out = save_settings(cfg, theme=p.get("theme"),
                                    system_actions_enabled=p.get("system_actions_enabled"),
                                    console_presets=p.get("console_presets"),
                                    thresholds=p.get("thresholds"),
                                    ui=p.get("ui"),
                                    schedules=p.get("schedules"),
                                    box_name=p.get("box_name"),
                                    notifications=p.get("notifications"),
                                    bots_autostart_enabled=p.get("bots_autostart_enabled"))
                if p.get("theme") is not None or p.get("ui") is not None:
                    propagate_appearance(out.get("theme"), out.get("ui"))
                return self._json({"ok": True, "settings": out})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # notifications: install the optional Apprise package on this box (never a hard
        # dependency - see the module docstring). The Settings UI hides this button and shows
        # the Apprise URL fields instead once apprise_available() flips true.
        if path == "/api/notifications/apprise_install":
            try:
                pip_check = subprocess.run([sys.executable, "-m", "pip", "--version"],
                                           capture_output=True, text=True, timeout=15)
                if pip_check.returncode != 0:
                    # try the stdlib bootstrap first (no root needed) before touching apt
                    ensurepip = subprocess.run([sys.executable, "-m", "ensurepip", "--user", "--upgrade"],
                                               capture_output=True, text=True, timeout=60)
                    if ensurepip.returncode != 0:
                        try:
                            run_system_action(cfg, "pip")   # single-flight via SYS_JOB - same
                        except PermissionError:             # gate run_system_action("update") uses
                            return self._json({"ok": False, "error":
                                "pip isn't available on this box's Python and can't self-bootstrap "
                                "(ensurepip is missing too — common on minimal Ubuntu images). Enable "
                                "System actions in Settings → System, then click Install again to let "
                                "the manager run 'sudo apt install -y python3-pip' for you — or run "
                                "that command yourself and click Install again."})
                        except ValueError as e:
                            return self._json({"ok": False, "error": f"couldn't install python3-pip: {e}"})
                        # SYS_JOB now owns the apt-get subprocess in a background thread (no
                        # per-call timeout to kill it early) - wait a bit since a single small
                        # package is normally quick, but give up waiting (not running) if it
                        # takes a while; Settings -> System shows live progress either way.
                        deadline = time.time() + 100
                        snap = SYS_JOB.snapshot()
                        while snap["name"] == "pip" and snap["status"] == "running" and time.time() < deadline:
                            time.sleep(1)
                            snap = SYS_JOB.snapshot()
                        if snap["name"] == "pip" and snap["status"] == "running":
                            return self._json({"ok": False, "error":
                                "still installing python3-pip in the background — check Settings → "
                                "System for progress, then click Install Apprise again once it finishes."})
                        if snap["name"] == "pip" and snap["status"] == "error":
                            return self._json({"ok": False, "error":
                                "apt install python3-pip failed: " + snap["output"][-2000:]})
                r = subprocess.run([sys.executable, "-m", "pip", "install", "--user", "apprise"],
                                   capture_output=True, text=True, timeout=90)
                tail = (r.stdout or "") + (r.stderr or "")
                if r.returncode != 0 and "externally-managed-environment" in tail:
                    r = subprocess.run([sys.executable, "-m", "pip", "install", "--user",
                                       "--break-system-packages", "apprise"],
                                       capture_output=True, text=True, timeout=90)
                    tail = (r.stdout or "") + (r.stderr or "")
                reset_apprise_available()
                ok = r.returncode == 0 and apprise_available()
                return self._json({"ok": ok, "output": tail[-4000:]})
            except Exception as e:
                return self._json({"ok": False, "error": str(e)}, 500)

        # notifications: send a one-off test through ntfy + apprise + the legacy discord webhook
        if path == "/api/notifications/test":
            try:
                notify_event(cfg, "test", "🔔 Test notification",
                             "This is a test from Aquarius Bot Manager.", force=True)
                return self._json({"ok": True})
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        # My Notifications: save this identity's per-bot event checklist (owner/user/guest alike -
        # only bots they can see are ever written, see save_notify_prefs)
        if path == "/api/notify_prefs":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            try:
                relay_base = f"http://127.0.0.1:{self.bind_port}/api/notify/relay"
                bundle = save_notify_prefs(cfg, princ, p.get("bots"), relay_base)
                if bundle is None:
                    return self._json({"error": "unauthorized"}, 401)
                return self._json(bundle)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # automation: fire a job right now ("Run now")
        if path == "/api/schedules/run":
            try:
                p = json.loads(self._read_body() or b"{}")
                if SCHEDULER is None:
                    return self._json({"error": "scheduler not running"}, 503)
                return self._json({"ok": True, "result": SCHEDULER.run_now(cfg, p.get("id", ""))})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # controller: copy a file/folder between two boxes (scp over stored SSH creds).
        # Served locally (switcher path) so it can orchestrate even while a node is selected.
        if path == "/api/transfer":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            try:
                return self._json(transfer_between(
                    self._cfg(), load_nodes(),
                    p.get("src_box", ""), p.get("src_path", ""),
                    p.get("dst_box", ""), p.get("dst_dir", "")))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # controller: register a new node (other VPS box). Accepts user@host[:port] in
        # "target" or explicit fields. Brings the tunnel up and probes it so the UI
        # can report reachable/not on the spot.
        if path == "/api/nodes":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            tgt_user, host, tgt_port = _parse_ssh_target(p.get("target") or p.get("ssh_host") or "")
            reg = load_nodes()
            try:
                node = add_node(
                    reg, p.get("name"), host,
                    ssh_user=p.get("ssh_user") or tgt_user or "ubuntu",
                    ssh_port=int(p.get("ssh_port") or tgt_port or 22),
                    remote_port=int(p.get("remote_port") or 8765),
                    ssh_key=p.get("ssh_key"), basic_user=p.get("basic_user"),
                    basic_pass=p.get("basic_pass"), local_port=p.get("local_port"))
            except (ValueError, TypeError) as e:
                return self._json({"error": str(e)}, 400)
            test = {"reachable": False}
            try:
                if ensure_node_tunnel(node):
                    n = node_request(node, "GET", "/api/instances", timeout=8).get("instances", [])
                    test = {"reachable": True, "instances": len(n)}
                else:
                    test = {"reachable": False,
                            "error": "tunnel did not come up — check ssh user/host/key"}
            except Exception as e:
                test = {"reachable": False, "error": str(e)}
            return self._json({"ok": True, "node": node_public_view(node, TUNNELS), "test": test})

        # controller: remove a node (POST to stay consistent with the rest of the API)
        if path == "/api/nodes/remove":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            reg = load_nodes()
            try:
                remove_node(reg, p.get("name"))
            except ValueError as e:
                return self._json({"error": str(e)}, 404)
            if TUNNELS is not None:
                TUNNELS.drop(p.get("name"))
            return self._json({"ok": True})

        # controller: set a node's friendly display name (registry key is unchanged)
        if path == "/api/nodes/label":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            reg = load_nodes()
            try:
                label = set_node_label(reg, p.get("name"), p.get("label"))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "label": label})

        # controller: re-establish a node's SSH tunnel on demand (manual reconnect)
        if path == "/api/nodes/reconnect":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            node = find_node(load_nodes(), p.get("name"))
            if not node:
                return self._json({"error": f"no such box: {p.get('name')}"}, 404)
            if TUNNELS is not None:
                TUNNELS.drop(node["name"])      # tear down the stale tunnel so it re-binds clean
            try:
                if ensure_node_tunnel(node, wait=10):
                    n = node_request(node, "GET", "/api/instances", timeout=8).get("instances", [])
                    return self._json({"ok": True, "reachable": True, "instances": len(n)})
                return self._json({"ok": True, "reachable": False,
                                   "error": "tunnel did not come up — is the box online? check ssh user/host/key"})
            except Exception as e:
                return self._json({"ok": True, "reachable": False, "error": str(e)})

        # controller: bulk start/stop/restart across this box + nodes
        if path == "/api/fleet/action":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            try:
                res = fleet_action(cfg, p.get("action", ""), p.get("targets") or ["all"])
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "results": res})

        # controller: push self-update to all (or selected) nodes
        if path == "/api/fleet/update":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            return self._json({"ok": True, "results": fleet_update(p.get("targets") or ["all"])})

        # controller: save the DigitalOcean API token (stored b64-obfuscated)
        if path == "/api/nodes/do/token":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            reg = load_nodes()
            set_do_token(reg, (p.get("token") or "").strip())
            return self._json({"ok": True, "token_saved": bool(do_token_saved(reg))})

        # controller: register an existing droplet as an SSH-tunnel node
        if path == "/api/nodes/do/connect":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            reg = load_nodes()
            tok = do_token_saved(reg)
            if not tok:
                return self._json({"error": "no DigitalOcean token saved"}, 400)
            try:
                node = do_connect_existing(reg, tok, p.get("droplet_id"),
                                           p.get("name"), p.get("ssh_user") or "root")
            except (ValueError, TypeError) as e:
                return self._json({"error": str(e)}, 400)
            test = {"reachable": False}
            try:
                if ensure_node_tunnel(node):
                    n = node_request(node, "GET", "/api/instances", timeout=8).get("instances", [])
                    test = {"reachable": True, "instances": len(n)}
                else:
                    test = {"reachable": False, "error": "tunnel did not come up "
                            "(does the droplet trust the controller's SSH key?)"}
            except Exception as e:
                test = {"reachable": False, "error": str(e)}
            return self._json({"ok": True, "node": node_public_view(node, TUNNELS), "test": test})

        # controller: provision a new node-mode droplet (runs as a background job)
        if path == "/api/nodes/do/provision":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            tok = do_token_saved(load_nodes())
            if not tok:
                return self._json({"error": "no DigitalOcean token saved"}, 400)
            name = (p.get("name") or "").strip()
            region = (p.get("region") or "").strip()
            size = (p.get("size") or DO_NODE_SIZE).strip()
            if not name or not region:
                return self._json({"error": "name and region are required"}, 400)
            image = (p.get("image") or DO_NODE_IMAGE).strip()
            vpc = p.get("vpc") or None
            try:
                PROVISION_JOB.start(name, lambda log: do_provision_node(
                    load_nodes(), tok, name, region, size, log, image=image, vpc_uuid=vpc))
            except ValueError as e:
                return self._json({"error": str(e)}, 409)
            return self._json({"ok": True, "started": True})

        # controller: destroy the droplet behind a node, then remove the node
        if path == "/api/nodes/do/destroy":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            reg = load_nodes()
            tok = do_token_saved(reg)
            if not tok:
                return self._json({"error": "no DigitalOcean token saved"}, 400)
            try:
                return self._json({"ok": True, **do_destroy_node(reg, tok, p.get("name"))})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # restore configs from an uploaded backup bundle (snapshots current files first)
        if path == "/api/restore":
            try:
                bundle = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            try:
                return self._json({"ok": True, **restore_backup(self._cfg(), bundle)})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # system actions (reboot / update) — gated by settings + auth
        m = re.match(r"^/api/system/(reboot|update)$", path)
        if m:
            try:
                return self._json(run_system_action(cfg, m.group(1)))
            except PermissionError as e:
                return self._json({"error": str(e)}, 403)
            except ValueError as e:
                return self._json({"error": str(e)}, 409)

        # deploy a new proxy (download a fork's launcher, register it) — background job
        if path == "/api/deploy":
            try:
                p = json.loads(self._read_body() or b"{}")
                return self._json(deploy_proxy(self.cfg_path, p.get("name"), p.get("dir"),
                                               p.get("source"), owner_repo=p.get("owner_repo"),
                                               limits=p.get("limits"),
                                               autostart=p.get("autostart", True),
                                               viewer=p.get("viewer", True)))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # adopt an existing tmux session
        if path == "/api/adopt":
            try:
                p = json.loads(self._read_body() or b"{}")
                sk = p.get("stop_keys")
                if isinstance(sk, str):
                    sk = [s for s in sk.split(",") if s.strip()]
                inst = adopt_session(
                    cfg, p.get("session"), name=p.get("name"),
                    launch_cmd=p.get("launch_cmd"), config_file=p.get("config_file"),
                    stop_keys=sk, stop_timeout=p.get("stop_timeout"),
                )
                return self._json({"ok": True, "instance": {
                    "name": inst["name"], "dir": inst["dir"],
                    "launch_cmd": inst["launch_cmd"], "status": instance_status(inst),
                }})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # add a new instance
        if path == "/api/instances/add":
            try:
                p = json.loads(self._read_body() or b"{}")
                sk = p.get("stop_keys")
                if isinstance(sk, str):
                    sk = [s for s in sk.split(",") if s.strip()]
                inst = add_instance(
                    cfg, p.get("name"), p.get("dir"),
                    launch_cmd=p.get("launch_cmd"), config_file=p.get("config_file"),
                    stop_keys=sk, stop_timeout=p.get("stop_timeout"), limits=p.get("limits"),
                )
                return self._json({"ok": True, "instance": {
                    "name": inst["name"], "dir": inst["dir"],
                    "launch_cmd": inst["launch_cmd"], "status": instance_status(inst),
                }})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # delete an instance
        m = re.match(r"^/api/instances/([^/]+)/delete$", path)
        if m:
            try:
                body = self._read_body()
                force = bool(json.loads(body).get("force")) if body else False
            except Exception:
                force = False
            try:
                result = delete_instance(cfg, m.group(1), force=force)
                return self._json({"ok": True, "result": result})
            except ValueError as e:
                # 409 = conflict (running, needs force); 404 = missing
                code = 404 if str(e).startswith("no such") else 409
                return self._json({"error": str(e)}, code)

        # rename a bot (instance key + tmux session + folder when stopped)
        m = re.match(r"^/api/instances/([^/]+)/rename$", path)
        if m:
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                return self._json({"error": "bad request"}, 400)
            try:
                res = rename_instance(cfg, m.group(1), p.get("new"),
                                      move_dir=p.get("move_dir", True))
                return self._json(res)
            except ValueError as e:
                code = 404 if str(e).startswith("no such") else 400
                return self._json({"error": str(e)}, code)

        # in-place ZenithProxy -> AquariusProxy migration (owner-only; background job) + rollback
        m = re.match(r"^/api/instances/([^/]+)/migrate$", path)
        if m:
            try:
                return self._json(migrate_to_aquarius(self.cfg_path, urllib.parse.unquote(m.group(1))))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
        m = re.match(r"^/api/instances/([^/]+)/migrate/rollback$", path)
        if m:
            try:
                return self._json(rollback_migration(self.cfg_path, urllib.parse.unquote(m.group(1))))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # re-run a bot's first-run setup wizard (owner-only; backs up config.json first) + rollback
        m = re.match(r"^/api/instances/([^/]+)/reinstall$", path)
        if m:
            inst = self._find(cfg, urllib.parse.unquote(m.group(1)))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            try:
                return self._json(reinstall_instance(inst))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
        m = re.match(r"^/api/instances/([^/]+)/reinstall/rollback$", path)
        if m:
            inst = self._find(cfg, urllib.parse.unquote(m.group(1)))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            try:
                return self._json(rollback_reinstall(inst))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # Add Plugin: send `plugin download <url>` to the bot's console, watch its own
        # reply, restart on success — background job, owner-only (not in _inst_tier)
        m = re.match(r"^/api/instances/([^/]+)/plugins/install$", path)
        if m:
            name = urllib.parse.unquote(m.group(1))
            try:
                p = json.loads(self._read_body() or b"{}")
                install_plugin(self.cfg_path, name, p.get("url"))
                return self._json({"ok": True})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # per-instance action
        m = re.match(r"^/api/instances/([^/]+)/(start|stop|restart)$", path)
        if m:
            inst = self._find(cfg, m.group(1))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            action = {"start": start, "stop": stop, "restart": restart}[m.group(2)]
            return self._json({"result": action(inst), "status": instance_status(inst)})

        # enable/disable a bot's native viewer + control plane (config.json server.viewer), then
        # restart so it takes effect. {"enable":bool, "control":bool}. AquariusProxy native — for
        # ZenithProxy the feed comes from the zenith-abm-bridge plugin instead.
        m = re.match(r"^/api/instances/([^/]+)/viewer$", path)
        if m:
            inst = self._find(cfg, m.group(1))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                p = {}
            on = bool(p.get("enable", True))
            control = bool(p.get("control", True))
            was_running = instance_status(inst) == "running"
            if was_running:                          # stop first so the bot can't rewrite config.json on exit
                stop(inst)
                time.sleep(0.5)
            try:
                port = set_viewer(inst, cfg, on=on, control=control)
            except ValueError as e:
                if was_running:
                    start(inst)
                return self._json({"error": str(e)}, 400)
            if was_running:
                start(inst)
            return self._json({"ok": True, "enabled": on, "control": control if on else False,
                               "port": port, "status": instance_status(inst)})

        # bulk proxy assignment (round-robin / same) across many instances
        if path == "/api/proxies/bulk":
            try:
                p = json.loads(self._read_body() or b"{}")
                pls = p.get("proxies") or []
                res = set_proxies_bulk(
                    cfg, p.get("targets") or [], pls,
                    mode=p.get("mode", "roundrobin"), do_restart=bool(p.get("restart")))
                if p.get("save_pool") and pls:                # remember the pool for next time
                    try:
                        save_proxy_pool(cfg, "\n".join(str(x) for x in pls))
                    except Exception:
                        pass
                return self._json({"ok": True, "results": res})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # list this account's Webshare plans (static residential vs datacenter, etc.)
        if path == "/api/proxies/webshare/plans":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)
            token = _webshare_token(cfg, p.get("token"))
            if p.get("save_token") and token:
                save_webshare_token(cfg, token)
            try:
                plans = webshare_list_plans(token)
                for pl in plans:
                    pl["label"] = webshare_plan_label(pl["subtype"])
                return self._json({"ok": True, "plans": plans,
                                   "saved_token": bool(p.get("save_token") and token)})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # import proxies from a Webshare subscription via its API
        if path == "/api/proxies/webshare":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)
            token = _webshare_token(cfg, p.get("token"))
            if p.get("save_token") and token:
                save_webshare_token(cfg, token)
                cfg = self._cfg()
            countries = p.get("countries") or None
            if isinstance(countries, str):
                countries = [c for c in re.split(r"[,\s]+", countries) if c]
            try:
                # count-only preview: fetch and report, change nothing
                if p.get("count_only"):
                    got = webshare_fetch(token, list_mode=p.get("list_mode", "direct"),
                                         valid_only=not p.get("all_proxies"),
                                         countries=countries, plan_id=p.get("plan_id"))
                    return self._json({"ok": True, "count": len(got),
                                       "countries": sorted({g["country"] for g in got
                                                            if g.get("country")}),
                                       "saved_token": bool(p.get("save_token") and token)})
                res = webshare_import(
                    cfg, p.get("targets") or [], auth=p.get("auth", "userpass"), token=token,
                    assign_mode=p.get("mode", "roundrobin"), list_mode=p.get("list_mode", "direct"),
                    valid_only=not p.get("all_proxies"), countries=countries,
                    plan_id=p.get("plan_id"), do_restart=bool(p.get("restart")))
                res["ok"] = True
                res["saved_token"] = bool(p.get("save_token") and token)
                return self._json(res)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # scan bot consoles for proxy errors (dead / removed IPs)
        if path == "/api/proxies/health":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)
            try:
                res = detect_proxy_issues(cfg, names=p.get("names") or None,
                                          lines=int(p.get("lines", 200)))
            except (ValueError, TypeError) as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "results": res,
                               "errored": [r["name"] for r in res if r["errored"]]})

        # live proxy fixer: status / settings / run-now (owner only — it changes bots' proxies and restarts them)
        if path == "/api/proxyfix":
            if not self._is_owner(princ):
                return self._json({"error": "owner only"}, 403)
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)
            act = p.get("action", "status")
            try:
                if act == "status":
                    return self._json({"ok": True, **proxyfix_status(cfg)})
                if act in ("run", "dryrun"):
                    s = proxyfix_run(cfg, reason="manual" if act == "run" else "manual dry run", dry_run=(act == "dryrun"))
                    return self._json({"ok": True, "result": s, **proxyfix_status(load_config(self.cfg_path))})
                if act == "prio_configure":
                    prio_configure(cfg, enabled=p.get("enabled"), exclude=p.get("exclude"))
                    return self._json({"ok": True, **proxyfix_status(load_config(self.cfg_path))})
                if act == "configure":
                    allowed = {k: p.get(k) for k in PROXYFIX_DEFAULTS if k in p}
                    return self._json({"ok": True, **proxyfix_configure(cfg, **allowed)})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:                # never a dead request: say what went wrong
                return self._json({"error": f"proxy fixer: {type(e).__name__}: {e}"}, 500)
            return self._json({"error": "unknown action"}, 400)

        # route ping ranking: status / settings / measure now (owner only — it decides which proxy bots get)
        if path == "/api/proxyrank":
            if not self._is_owner(princ):
                return self._json({"error": "owner only"}, 403)
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)
            act = p.get("action", "status")
            mod = sys.modules[__name__]
            try:
                if act == "status":
                    return self._json({"ok": True, **route_rank.status(mod, cfg)})
                if act == "run":
                    kind = "full" if p.get("kind") == "full" else "quick"
                    if not route_rank.settings(cfg)["enabled"]:
                        return self._json({"error": "route ranking is off — turn it on first"}, 400)
                    started = route_rank.start_round(mod, self.cfg_path, kind)
                    return self._json({"ok": True, "started": started, **route_rank.status(mod, cfg)})
                if act == "configure":
                    allowed = {k: p.get(k) for k in route_rank.DEFAULTS if k in p}
                    return self._json({"ok": True, **route_rank.configure(mod, cfg, **allowed)})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:
                return self._json({"error": f"route ranking: {type(e).__name__}: {e}"}, 500)
            return self._json({"error": "unknown action"}, 400)

        # update the manager itself: git pull + restart (no full reinstall)
        if path == "/api/selfupdate":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                p = {}
            try:
                return self._json({"ok": True, **self_update(do_restart=p.get("restart", True))})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # enable/disable the periodic self-update timer
        if path == "/api/autoupdate":
            try:
                p = json.loads(self._read_body() or b"{}")
            except json.JSONDecodeError:
                p = {}
            try:
                return self._json({"ok": True,
                                   **autoupdate_set(bool(p.get("enable")),
                                                    schedule=p.get("schedule", "daily"))})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        # update proxy host/port
        m = re.match(r"^/api/instances/([^/]+)/proxy$", path)
        if m:
            inst = self._find(cfg, m.group(1))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            try:
                p = json.loads(self._read_body() or b"{}")
                res = set_proxy(inst, host=p.get("host"), port=p.get("port"),
                                enabled=p.get("enabled"), user=p.get("user"),
                                password=p.get("password"))
                return self._json({"ok": True, "proxy": res})
            except ValueError as e:
                return self._json({"error": str(e)}, 409)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # send a command into the live console
        m = re.match(r"^/api/instances/([^/]+)/command$", path)
        if m:
            inst = self._find(cfg, m.group(1))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            try:
                p = json.loads(self._read_body() or b"{}")
                return self._json({"ok": True, "result": send_command(inst, p.get("command", ""))})
            except ValueError as e:
                return self._json({"error": str(e)}, 409)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # set / clear per-instance resource limits
        m = re.match(r"^/api/instances/([^/]+)/limits$", path)
        if m:
            try:
                p = json.loads(self._read_body() or b"{}")
                res = set_limits(cfg, m.group(1), memory=p.get("memory"), cpu=p.get("cpu"))
                return self._json({"ok": True, "limits": res})
            except ValueError as e:
                return self._json({"error": str(e)}, 404 if str(e).startswith("no such") else 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # toggle autostart
        m = re.match(r"^/api/instances/([^/]+)/autostart$", path)
        if m:
            try:
                p = json.loads(self._read_body() or b"{}")
                val = set_autostart(cfg, m.group(1), bool(p.get("enabled")))
                return self._json({"ok": True, "autostart": val})
            except ValueError as e:
                return self._json({"error": str(e)}, 404)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # turn ABM's per-bot ntfy notification relay on/off (see set_ntfy_relay) - auto-called by
        # the My Notifications page the first time anyone opts into a proxy-source event for this bot
        m = re.match(r"^/api/instances/([^/]+)/notify_relay$", path)
        if m:
            inst = self._find(cfg, m.group(1))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            try:
                p = json.loads(self._read_body() or b"{}")
                if p.get("enabled"):
                    relay_base = f"http://127.0.0.1:{self.bind_port}/api/notify/relay"
                    res = set_ntfy_relay(cfg, inst, relay_base)
                else:
                    clear_ntfy_relay(cfg, inst)
                    res = inst.get("notify_relay") or {}
                return self._json({"ok": True, "enabled": bool(res.get("enabled"))})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        # save instance config
        m = re.match(r"^/api/instances/([^/]+)/config$", path)
        if m:
            inst = self._find(cfg, m.group(1))
            if not inst:
                return self._json({"error": "no such instance"}, 404)
            try:
                payload = json.loads(self._read_body() or b"{}")
                p = write_instance_config(inst, payload.get("config", ""))
                return self._json({"ok": True, "path": p})
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid JSON: {e}"}, 400)
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        # upload a file (raw request body; folder uploads send each file with its
        # webkitRelativePath as ?name). Streamed straight to disk — never JSON-parsed,
        # so this must be matched BEFORE the JSON file-manager block below.
        if path == "/api/files/upload":
            q = parse_qs(urlparse(self.path).query)
            n = int(self.headers.get("Content-Length", 0))
            if n > _FS_MAX_UPLOAD:
                # drain so the connection stays usable, then refuse
                try:
                    self.rfile.read(n)
                except Exception:
                    pass
                return self._json(
                    {"error": f"file too large (limit {_FS_MAX_UPLOAD // (1024 * 1024)} MB)"}, 413)
            try:
                target = fs_upload_target(cfg, q.get("dir", [""])[0], q.get("name", [""])[0])
            except ValueError as e:
                try:
                    self.rfile.read(n)        # consume the body so the socket isn't left mid-message
                except Exception:
                    pass
                return self._json({"error": str(e)}, 400)
            written = 0
            try:
                with open(target, "wb") as out:
                    remaining = n
                    while remaining > 0:
                        chunk = self.rfile.read(min(65536, remaining))
                        if not chunk:
                            break
                        out.write(chunk)
                        remaining -= len(chunk)
                        written += len(chunk)
                _resolve_in_roots(target, file_roots(cfg))   # final symlink-escape guard
            except (OSError, ValueError) as e:
                try:
                    os.remove(target)
                except OSError:
                    pass
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True, "path": target, "size": written})

        # file manager (jailed) — create / edit / rename / delete
        if path.startswith("/api/files/"):
            try:
                p = json.loads(self._read_body() or b"{}")
                if path == "/api/files/write":
                    return self._json({"ok": True, **fs_write(cfg, p.get("path"), p.get("content", ""))})
                if path == "/api/files/mkdir":
                    return self._json({"ok": True, **fs_mkdir(cfg, p.get("dir"), p.get("name"))})
                if path == "/api/files/newfile":
                    return self._json({"ok": True, **fs_mkdir(cfg, p.get("dir"), p.get("name"), is_file=True)})
                if path == "/api/files/rename":
                    return self._json({"ok": True, **fs_rename(cfg, p.get("path"), p.get("name"))})
                if path == "/api/files/delete":
                    return self._json({"ok": True, **fs_delete(cfg, p.get("path"), bool(p.get("recursive")))})
                return self._json({"error": "not found"}, 404)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except json.JSONDecodeError as e:
                return self._json({"error": f"invalid request: {e}"}, 400)

        return self._json({"error": "not found"}, 404)


def serve(cfg_path, host, port):
    Handler.cfg_path = cfg_path
    _MGR_CFG_PATH[0] = cfg_path
    Handler.bind_port = port
    cfg = load_config(cfg_path)  # validate early
    try:                         # public hostnames/routes before boot() starts anything
        for n in bot_api.public_sync(sys.modules[__name__], cfg):
            print("[public-address] " + n)
    except Exception as e:
        print(f"[public-address] startup sync error: {e}")
    if IS_WINDOWS:
        platform_win.ensure_java()
        # Windows has no systemd-oneshot-at-boot idiom (the Linux deployment
        # runs `manager.py boot` as a separate unit before this one starts);
        # inlined here instead, gated by the same bots_autostart_enabled
        # override boot() already respects.
        boot_results = boot(cfg)
        if boot_results:
            print(f"boot: autostarted {len(boot_results)} instance(s): "
                  + ", ".join(f"{n} ({r})" for n, r in boot_results.items()))
    httpd = ThreadingHTTPServer((host, port), Handler)
    if auth_configured(cfg):
        auth = "ON (login required)"
    elif ABM_USER and ABM_PASS:
        auth = "ON (basic auth env)"
    elif not cfg["raw"].get("settings", {}).get("setup_skipped"):
        auth = "SETUP — open the UI to create your login (first-run wizard)"
    else:
        auth = "OFF — running open (skipped); keep this bound to 127.0.0.1"
    print(f"Aquarius Bot Manager {__version__} serving http://{host}:{port}   auth: {auth}")
    if host not in ("127.0.0.1", "localhost", "::1") and auth.startswith("OFF"):
        print("WARNING: listening on a non-local address with NO auth. Anyone who can reach "
              f"{host}:{port} has full control. Set a password or bind to 127.0.0.1.")
    print(f"config: {cfg_path}")
    # controller mode: bring up SSH tunnels to any registered nodes
    global TUNNELS
    reg = load_nodes()
    if reg["nodes"]:
        TUNNELS = TunnelManager()
        TUNNELS.start()
        print(f"controller: starting {len(reg['nodes'])} node tunnel(s): "
              + ", ".join(n["name"] for n in reg["nodes"]))
    # automation: start the schedule runner (time jobs + on-crash watchdog)
    global SCHEDULER
    SCHEDULER = Scheduler(cfg_path)
    SCHEDULER.start()
    njobs = len((cfg["raw"].get("settings", {}).get("schedules") or {}).get("jobs", []))
    if njobs:
        print(f"scheduler: {njobs} job(s) loaded")
    # spatial map: re-arm chunk recorders for bots that were recording before this restart
    rec = _explored_recording_set()
    if rec:
        print(f"map recorder: resuming {len(rec)} bot(s)" + ("" if _PIL_OK else " — WARNING: Pillow missing, no-op"))
    explored_resume_all(cfg_path)
    # resume public sharing (active exposure provider) if it was left on and a login is set
    if SHARE.enabled(cfg) and auth_configured(cfg):
        print(f"public sharing: resuming '{SHARE.active_id(cfg)}' provider…")
        threading.Thread(target=lambda: SHARE.reconcile(cfg, port), daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        if TUNNELS is not None:
            TUNNELS.stop()
        if SCHEDULER is not None:
            SCHEDULER.stop()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def die(msg, code=1):
    print(msg, file=sys.stderr)
    sys.exit(code)


def targets(cfg, name):
    if name == "all":
        return cfg["instances"]
    inst = cfg["by_name"].get(name)
    if not inst:
        die(f"no such instance: {name}")
    return [inst]


def cli_status(cfg):
    width = max((len(i["name"]) for i in cfg["instances"]), default=4)
    for i in cfg["instances"]:
        print(f"{i['name']:<{width}}  {instance_status(i)}")


def _parse_ssh_target(s):
    """'ubuntu@1.2.3.4:2222' -> (user, host, port). Missing parts -> (None, host, None)."""
    user, port = None, None
    s = (s or "").strip()
    if "@" in s:
        user, s = s.split("@", 1)
    if ":" in s:
        s, p = s.rsplit(":", 1)
        if p.isdigit():
            port = int(p)
    return (user or None), s, port


def _cli_node_test(node, cleanup=True):
    """Bring the node's tunnel up (transiently for CLI), probe its API, print result."""
    mgr = TUNNELS or TunnelManager()
    mgr.ensure(node)
    up = False
    deadline = time.time() + 6
    while time.time() < deadline:
        if _port_open(node["local_port"]):
            up = True
            break
        time.sleep(0.25)
    try:
        if not up:
            die(f"tunnel to {node['name']} did not come up on 127.0.0.1:{node['local_port']} "
                "— check ssh user/host/key (try: ssh "
                f"{node.get('ssh_user', 'ubuntu')}@{node['ssh_host']})")
        try:
            inst = node_request(node, "GET", "/api/instances", timeout=8).get("instances", [])
            print(f"OK  {node['name']}: reachable over the tunnel; {len(inst)} instance(s)")
        except Exception as e:
            die(f"tunnel is up but the node API didn't answer: {e}\n"
                "(is the manager running on the node? if it enforces login, pass "
                "--basic-user/--basic-pass)")
    finally:
        if cleanup and TUNNELS is None:
            mgr.drop(node["name"])


def cli_node(args):
    reg = load_nodes()
    act = args.action
    if act == "list":
        if not reg["nodes"]:
            print("no nodes registered.  add one:  abm node add <name> <user@host>")
            return
        w = max((len(n["name"]) for n in reg["nodes"]), default=4)
        for n in reg["nodes"]:
            v = node_public_view(n)
            print(f"{v['name']:<{w}}  {v['ssh_user']}@{v['ssh_host']}:{v['ssh_port']}"
                  f"  ->  127.0.0.1:{v['local_port']}  (remote {v['remote_port']})"
                  f"  creds={'yes' if v['has_creds'] else 'no'}")
        return
    if act == "add":
        if not args.name or not args.target:
            die("usage:  abm node add <name> <user@host[:port]> [--key FILE] "
                "[--basic-user U --basic-pass P]")
        u, host, port = _parse_ssh_target(args.target)
        try:
            node = add_node(reg, args.name, host,
                            ssh_user=args.user or u or "ubuntu",
                            ssh_port=args.ssh_port or port or 22,
                            remote_port=args.remote_port, ssh_key=args.key,
                            basic_user=args.basic_user, basic_pass=args.basic_pass,
                            local_port=args.local_port)
        except ValueError as e:
            die(str(e))
        print(f"added node '{node['name']}': {node['ssh_user']}@{node['ssh_host']}:"
              f"{node['ssh_port']}  ->  127.0.0.1:{node['local_port']}")
        print("bringing up tunnel + testing ...")
        return _cli_node_test(node)
    if act == "remove":
        if not args.name:
            die("usage:  abm node remove <name>")
        try:
            remove_node(reg, args.name)
        except ValueError as e:
            die(str(e))
        if TUNNELS is not None:
            TUNNELS.drop(args.name)
        print(f"removed node '{args.name}'")
        return
    if act == "test":
        if not args.name:
            die("usage:  abm node test <name>")
        node = find_node(reg, args.name)
        if not node:
            die(f"no such node: {args.name}")
        return _cli_node_test(node)


def main():
    ap = argparse.ArgumentParser(prog="manager.py")
    ap.add_argument("--version", action="version", version=f"Aquarius Bot Manager {__version__}")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)

    sub.add_parser("list")
    sub.add_parser("status")
    for c in ("start", "stop", "restart"):
        p = sub.add_parser(c)
        p.add_argument("name")
    p = sub.add_parser("logs")
    p.add_argument("name")
    p.add_argument("--lines", type=int, default=300)

    p = sub.add_parser("send", help="send a command to an instance's live console")
    p.add_argument("name")
    p.add_argument("command", nargs="+", help="the command (quote it or pass as words)")
    p = sub.add_parser("discover")
    p.add_argument("basedir")

    p = sub.add_parser("add")
    p.add_argument("name")
    p.add_argument("dir")
    p.add_argument("--launch-cmd", default=None)
    p.add_argument("--config-file", default=None)
    p.add_argument("--stop-keys", default=None, help="comma-separated tmux keys, e.g. 'stop,Enter'")
    p.add_argument("--stop-timeout", type=int, default=None)
    p.add_argument("--autostart", action="store_true", help="launch on `boot`")

    p = sub.add_parser("delete")
    p.add_argument("name")
    p.add_argument("--force", action="store_true", help="stop it first if running")

    sub.add_parser("scan")

    sub.add_parser("proxies", help="list each instance's proxy host:port")

    p = sub.add_parser("proxy", help="view or set an instance's proxy host/port")
    p.add_argument("name")
    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--enable", dest="p_enable", action="store_true")
    p.add_argument("--disable", dest="p_disable", action="store_true")

    p = sub.add_parser("viewer", help="enable/disable a bot's live-map + control viewer on a unique port")
    p.add_argument("name")
    p.add_argument("state", nargs="?", choices=["on", "off"], default="on")
    p.add_argument("--no-control", dest="no_control", action="store_true",
                   help="view-only — enable the feed but not command/config control")
    p.add_argument("--no-restart", dest="no_restart", action="store_true",
                   help="write config only; don't restart (applies on next start)")

    p = sub.add_parser("proxybulk", help="assign proxies across many instances (round-robin / same / random)")
    p.add_argument("--targets", default="all",
                   help="comma-separated instance names, 'all' (default), or 'errored' (only bots with proxy errors)")
    p.add_argument("--list", dest="plist", required=True,
                   help="host:port[:user:pass] entries, comma- or newline-separated")
    p.add_argument("--mode", choices=["roundrobin", "same", "random", "best"], default="roundrobin")
    p.add_argument("--restart", action="store_true", help="restart each instance after assigning")

    p = sub.add_parser("proxyhealth", help="scan bot consoles for proxy errors (dead/removed IPs)")
    p.add_argument("--targets", default="all", help="instance names, or 'all' (default)")
    p.add_argument("--lines", type=int, default=200, help="console lines to scan per bot")

    p = sub.add_parser("proxyfix", help="live proxy fixer: find dead proxy IPs on its own, swap in a healthy one, restart the bot")
    p.add_argument("action", choices=["status", "run", "dryrun", "enable", "disable", "configure"],
                   help="status = show settings + last result; run = check now and fix; dryrun = check now, change nothing; "
                        "enable/disable = turn the automatic hourly checks on/off (runs inside `serve`)")
    p.add_argument("--plan-id", type=int, default=None, help="pin the Webshare plan to draw replacements from (default: auto)")
    p.add_argument("--sweep-min", type=int, default=None, help="Webshare list check interval in minutes (default 60, min 10)")
    p.add_argument("--scan-min", type=int, default=None, help="local console scan interval in minutes (default 5; uses no network)")
    p.add_argument("--no-restart", action="store_true", help="swap the proxy but leave a running bot alone")

    p = sub.add_parser("webshare", help="import proxies from a Webshare subscription via its API")
    p.add_argument("action", choices=["import", "count", "plans"],
                   help="'plans' = list this account's plans (static residential vs datacenter); "
                        "'count' = fetch and report how many (no changes); 'import' = assign them")
    p.add_argument("--token", default=None, help="Webshare API token (else WEBSHARE_TOKEN or saved)")
    p.add_argument("--auth", choices=["ip", "userpass"], default="userpass",
                   help="ip = host:port only (whitelist VPS in Webshare); userpass = per-proxy creds")
    p.add_argument("--targets", default="all",
                   help="instance names, 'all' (default), or 'errored' (only bots with proxy errors)")
    p.add_argument("--mode", choices=["roundrobin", "same", "random", "best"], default="roundrobin")
    p.add_argument("--list-mode", choices=["direct", "backbone"], default="direct",
                   help="Webshare proxy list mode")
    p.add_argument("--countries", default=None, help="comma-separated country codes, e.g. US,CA")
    p.add_argument("--plan-id", default=None, help="target a specific Webshare plan")
    p.add_argument("--all-proxies", action="store_true", help="include proxies Webshare marks invalid")
    p.add_argument("--restart", action="store_true", help="restart each instance after assigning")
    p.add_argument("--save-token", action="store_true", help="save the token for reuse")

    p = sub.add_parser("set", help="edit an instance field (name or 'all')")
    p.add_argument("name")
    p.add_argument("field", choices=SETTABLE_FIELDS)
    p.add_argument("value")

    p = sub.add_parser("limits", help="view/set/clear an instance's resource caps")
    p.add_argument("name")
    p.add_argument("--memory", default=None, help='hard memory cap, e.g. 2G or 512M ("" to clear)')
    p.add_argument("--cpu", default=None, help="CPU cap as percent of one core, e.g. 200 (0 to clear)")
    p.add_argument("--clear", action="store_true", help="remove all limits")

    p = sub.add_parser("env", help="view/set/clear an instance's launch environment variables (Windows only)")
    p.add_argument("name")
    p.add_argument("--set", dest="set_kv", default=None, metavar="KEY=VALUE",
                    help="set one environment variable for the launch")
    p.add_argument("--unset", dest="unset_key", default=None, metavar="KEY",
                    help="remove one environment variable")
    p.add_argument("--clear", action="store_true", help="remove all environment variable overrides")

    p = sub.add_parser("files", help="list files under the allowed roots (jailed)")
    p.add_argument("path", nargs="?", default=None, help="directory to list (default: first root)")

    p = sub.add_parser("deploy", help="download a fork's launcher and register a new instance")
    p.add_argument("name")
    p.add_argument("--source", choices=["aquarius", "zenith", "custom"], default="aquarius")
    p.add_argument("--repo", default=None, help="owner/repo for --source custom")
    p.add_argument("--dir", default=None, help="install dir (default: <base>/<name>)")
    p.add_argument("--memory", default=None, help="optional memory cap, e.g. 2G")
    p.add_argument("--cpu", default=None, help="optional CPU cap, percent of one core")
    p.add_argument("--no-autostart", dest="no_autostart", action="store_true",
                   help="don't relaunch this bot on VPS reboot (autostart is on by default)")
    p.add_argument("--no-viewer", dest="no_viewer", action="store_true",
                   help="don't enable the live map / control plane by default (AquariusProxy only)")

    p = sub.add_parser("adopt")
    p.add_argument("session", help="existing tmux session name (Linux) or PID (Windows)")
    p.add_argument("--name", default=None, help="instance name (default: session name/PID)")
    p.add_argument("--launch-cmd", default=None)
    p.add_argument("--config-file", default=None)
    p.add_argument("--stop-keys", default=None, help="comma-separated tmux keys (Linux only)")
    p.add_argument("--stop-timeout", type=int, default=None)
    p.add_argument("--autostart", action="store_true", help="launch on `boot`")

    p = sub.add_parser("autostart", help="enable/disable autostart for an instance")
    p.add_argument("name")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--on", dest="on", action="store_true")
    g.add_argument("--off", dest="off", action="store_true")

    sub.add_parser("boot", help="start all autostart instances (run at host boot)")

    sub.add_parser("sweep", help="(Windows only) stop every bot found running under "
                    ".abm-state/, including ones no longer in instances.json -- for full "
                    "teardown, not routine restarts")

    sub.add_parser("sysinfo")

    p = sub.add_parser("setpassword", help="set the web UI login (username + password)")
    p.add_argument("--user", default=None, help="username (prompts if omitted)")
    p.add_argument("--password", default=None, help="password (prompts if omitted; safer to omit)")

    sub.add_parser("logout-all", help="invalidate all active web sessions")

    p = sub.add_parser("settings")
    p.add_argument("--theme", default=None, help="preset name: " + ", ".join(THEME_PRESETS))
    p.add_argument("--accent", default=None, help="hex accent, e.g. #3ddc97")
    p.add_argument("--font", default=None, help="font pairing: " + ", ".join(FONT_PRESETS))
    p.add_argument("--enable-system", dest="enable_system", action="store_true")
    p.add_argument("--disable-system", dest="disable_system", action="store_true")

    sub.add_parser("update")   # OS update (requires system actions enabled)
    sub.add_parser("reboot")   # reboot the host (requires system actions enabled)

    p = sub.add_parser("selfupdate", help="update the manager in place (git pull + restart) — no reinstall")
    p.add_argument("--no-restart", dest="no_restart", action="store_true",
                   help="pull only; don't restart the web-UI service")

    p = sub.add_parser("autoupdate", help="enable/disable the periodic self-update timer")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--schedule", default="daily",
                   help="systemd OnCalendar value when enabling (default: daily)")

    p = sub.add_parser("node", help="manage controller nodes (other VPS boxes reached over SSH tunnels)")
    p.add_argument("action", choices=["list", "add", "remove", "test"])
    p.add_argument("name", nargs="?", help="node name (add/remove/test)")
    p.add_argument("target", nargs="?", help="user@host[:port] (add)")
    p.add_argument("--user", default=None, help="ssh user (overrides user@ in target)")
    p.add_argument("--ssh-port", dest="ssh_port", type=int, default=None)
    p.add_argument("--remote-port", dest="remote_port", type=int, default=8765,
                   help="the node manager's bind port (default 8765)")
    p.add_argument("--key", default=None, help="ssh identity file")
    p.add_argument("--local-port", dest="local_port", type=int, default=None)
    p.add_argument("--basic-user", dest="basic_user", default=None,
                   help="node web username (only if the node enforces login)")
    p.add_argument("--basic-pass", dest="basic_pass", default=None, help="node web password")

    args = ap.parse_args()

    if args.cmd == "serve":
        return serve(args.config, args.host, args.port)
    if args.cmd == "discover":
        return discover(args.basedir, args.config)
    if args.cmd == "node":
        return cli_node(args)

    cfg = load_config(args.config)

    if args.cmd == "list":
        for i in cfg["instances"]:
            print(f"{i['name']}\t{i['dir']}\t{i['launch_cmd']}")
    elif args.cmd == "status":
        cli_status(cfg)
    elif args.cmd in ("start", "stop", "restart"):
        action = {"start": start, "stop": stop, "restart": restart}[args.cmd]
        for i in targets(cfg, args.name):
            print(f"{i['name']}: {action(i)}")
    elif args.cmd == "sweep":
        if not IS_WINDOWS:
            die("sweep is Windows-only -- on Linux, `stop all` plus `tmux list-sessions` "
                "already accounts for everything (see list_tmux_sessions()).")
        known = {i["name"] for i in cfg["instances"]}
        found = platform_win.win_sweep(known)
        if not found:
            print("sweep: nothing was running outside normal shutdown")
        for name, result, known_flag in found:
            tag = "" if known_flag else "  [not in instances.json]"
            print(f"{name}: {result}{tag}")
    elif args.cmd == "logs":
        print(logs(cfg["by_name"].get(args.name) or die(f"no such instance: {args.name}"), args.lines))
    elif args.cmd == "send":
        inst = cfg["by_name"].get(args.name) or die(f"no such instance: {args.name}")
        try:
            send_command(inst, " ".join(args.command))
            print(f"{args.name}: sent")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "add":
        sk = [s for s in args.stop_keys.split(",") if s.strip()] if args.stop_keys else None
        try:
            inst = add_instance(cfg, args.name, args.dir, launch_cmd=args.launch_cmd,
                                config_file=args.config_file, stop_keys=sk,
                                stop_timeout=args.stop_timeout, autostart=args.autostart)
            extra = "  [autostart]" if inst.get("autostart") else ""
            print(f"added {inst['name']}  ({inst['dir']}){extra}")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "delete":
        try:
            print(f"{args.name}: {delete_instance(cfg, args.name, force=args.force)}")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "scan":
        rows = scan(cfg)
        if not rows:
            print("No unmanaged tmux sessions found.")
        else:
            w = max((len(r["session"]) for r in rows), default=7)
            for r in rows:
                flag = "proxy?" if r["likely_proxy"] else "      "
                print(f"{flag}  {r['session']:<{w}}  {r['path']}  [{r['command']}]  ({r['reason']})")
            print("\nAdopt one with:  manager.py adopt <session> [--name NAME]")
    elif args.cmd == "proxies":
        rows = list_proxies(cfg)
        w = max((len(r["name"]) for r in rows), default=4)
        for r in rows:
            if r.get("found"):
                en = "" if "enabled" not in r else (" (on)" if r["enabled"] else " (off)")
                print(f"{r['name']:<{w}}  {r['host']}:{r['port']}{en}")
            else:
                print(f"{r['name']:<{w}}  — {r.get('reason','no proxy')}")
    elif args.cmd == "proxy":
        inst = cfg["by_name"].get(args.name) or die(f"no such instance: {args.name}")
        en = True if args.p_enable else (False if args.p_disable else None)
        if args.host is None and args.port is None and en is None:
            p = get_proxy(inst)
            print(f"{args.name}: {p['host']}:{p['port']}" if p.get("found") else f"{args.name}: {p.get('reason')}")
        else:
            try:
                r = set_proxy(inst, host=args.host, port=args.port, enabled=en)
                print(f"{args.name}: set to {r['host']}:{r['port']}")
            except ValueError as e:
                die(str(e))
    elif args.cmd == "viewer":
        inst = cfg["by_name"].get(args.name) or die(f"no such instance: {args.name}")
        on = args.state != "off"
        # stop first so the bot can't overwrite config.json on shutdown, then edit, then start
        if not args.no_restart:
            stop(inst)
            time.sleep(0.5)
        try:
            port = set_viewer(inst, cfg, on=on, control=not args.no_control)
        except ValueError as e:
            if not args.no_restart:
                start(inst)
            die(str(e))
        if on:
            print(f"{args.name}: viewer enabled on port {port} "
                  + ("(+control)" if not args.no_control else "(view-only)"))
        else:
            print(f"{args.name}: viewer disabled")
        if not args.no_restart:
            start(inst)
            print(f"{args.name}: restarted")
        else:
            print(f"(config written; run `abm restart {args.name}` to apply)")
    elif args.cmd == "proxybulk":
        tnames = [t for t in re.split(r"[,\s]+", args.targets) if t]
        if "all" in tnames:
            tnames = ["all"]
        elif "errored" in tnames:
            tnames = ["errored"]
        plist = [s for s in re.split(r"[,\n]+", args.plist) if s.strip()]
        try:
            rows = set_proxies_bulk(cfg, tnames, plist, mode=args.mode, do_restart=args.restart)
        except ValueError as e:
            die(str(e))
        for r in rows:
            if r.get("ok"):
                extra = f"  ({r['restart']})" if "restart" in r else ""
                print(f"{r['name']}: -> {r['host']}:{r['port']}{extra}")
            else:
                print(f"{r['name']}: error: {r.get('error')}")
    elif args.cmd == "proxyhealth":
        names = None if args.targets.strip() == "all" else [t for t in re.split(r"[,\s]+", args.targets) if t]
        try:
            rows = detect_proxy_issues(cfg, names=names, lines=args.lines)
        except ValueError as e:
            die(str(e))
        if not rows:
            print("no proxy-using instances")
        for r in rows:
            tag = "ERRORED" if r["errored"] else ("ok" if r["running"] else "stopped")
            line = f"{r['name']:<20} {(str(r['host']) + ':' + str(r['port'])):<24} {tag}"
            if r["errored"]:
                line += f"  ({r['hits']} hits) {r['evidence']}"
            print(line)
        n = sum(1 for r in rows if r["errored"])
        if rows:
            print(f"\n{n} errored / {len(rows)} proxy bots"
                  + (" — fix with: abm webshare import --targets errored --mode random --restart"
                     if n else ""))
    elif args.cmd == "proxyfix":
        try:
            if args.action in ("run", "dryrun"):
                s = proxyfix_run(cfg, reason="cli" if args.action == "run" else "cli dry run", dry_run=(args.action == "dryrun"))
                print(f"plan {s['plan_id']}: {s['listed']} proxies listed ({s['valid']} valid) · {s['checked']} proxy bots checked "
                      f"· {s['api_calls']} API call(s)" + (" · DRY RUN, nothing changed" if s["dry_run"] else ""))
                for d in s["dead"]:
                    print(f"  dead   {d['name']:<20} {d['host']}:{d['port']}  — {d['reason']}")
                for f in s["fixed"]:
                    if f.get("error"):
                        print(f"  FAILED {f['name']}: {f['error']}")
                    else:
                        print(f"  {'would use' if f.get('dry_run') else 'fixed  '} {f['name']:<20} {f['old']} -> {f['new']}"
                              + (" (restarted)" if f.get("restarted") else ""))
                for n in s["no_pool"]:
                    print(f"  NO FREE PROXY for {n}: every valid IP in the plan is already in use")
                if not s["dead"]:
                    print("  all checked proxies look healthy")
            elif args.action == "configure":
                st = proxyfix_configure(cfg, plan_id=args.plan_id, sweep_min=args.sweep_min, scan_min=args.scan_min,
                                        restart=(False if args.no_restart else None))
                print(json.dumps({k: st[k] for k in ("enabled", "sweep_min", "scan_min", "plan_id", "restart")}))
            elif args.action in ("enable", "disable"):
                st = proxyfix_configure(cfg, enabled=(args.action == "enable"), plan_id=args.plan_id,
                                        sweep_min=args.sweep_min, scan_min=args.scan_min,
                                        restart=(False if args.no_restart else None))
                print(f"live proxy fixer {'ENABLED' if st['enabled'] else 'disabled'} "
                      f"(sweep every {st['sweep_min']} min, console scan every {st['scan_min']} min) — "
                      "it runs inside `serve`, so the manager must be running")
            else:
                st = proxyfix_status(cfg)
                print(f"enabled: {st['enabled']} · plan: {st['plan_id'] or 'auto (picked on first run)'}"
                      f"{' (pinned)' if st['plan_pinned'] else ''} · sweep {st['sweep_min']} min · scan {st['scan_min']} min · "
                      f"restart on fix: {st['restart']}")
                if st["last"]:
                    l = st["last"]
                    print(f"last run: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(l.get('t', 0)))} ({l.get('reason')}) — "
                          f"{l.get('listed')} listed, {len(l.get('dead', []))} dead, {l.get('fixed_count', 0)} fixed, "
                          f"{l.get('api_calls')} API call(s)")
                else:
                    print("last run: never")
                for h in st["history"][:5]:
                    for f in h.get("fixed", []):
                        print(f"  {time.strftime('%m-%d %H:%M', time.localtime(h['t']))}  {f.get('name')}: {f.get('old')} -> {f.get('new', f.get('error'))}")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "selfupdate":
        try:
            res = self_update(do_restart=not args.no_restart)
        except ValueError as e:
            die(str(e))
        if res["updated"]:
            print(f"updated {res['old']} -> {res['new']}")
        else:
            print(f"already up to date ({res['new']})")
        if not args.no_restart:
            print("restarted manager service" if res.get("restarted")
                  else f"NOT restarted: {res.get('restart_error', 'unknown')} "
                       f"(run: sudo systemctl restart {SERVICE_NAME})")
    elif args.cmd == "autoupdate":
        if args.action == "status":
            st = autoupdate_status()
            print(f"auto-update timer: {'enabled' if st['enabled'] else 'disabled'} ({st['state']})")
        else:
            try:
                st = autoupdate_set(args.action == "on", schedule=args.schedule)
            except ValueError as e:
                die(str(e))
            if args.action == "on":
                print(f"auto-update enabled ({st.get('schedule')}); timer {st['state']}")
            else:
                print("auto-update disabled")
    elif args.cmd == "webshare":
        tnames = [t for t in re.split(r"[,\s]+", args.targets) if t]
        if "all" in tnames:
            tnames = ["all"]
        elif "errored" in tnames:
            tnames = ["errored"]
        countries = [c for c in re.split(r"[,\s]+", args.countries or "") if c]
        token = _webshare_token(cfg, args.token)
        if args.save_token and token:
            save_webshare_token(cfg, token)
            print("saved Webshare token")
        try:
            if args.action == "plans":
                plans = webshare_list_plans(token)
                if not plans:
                    print("no plans found on this account")
                else:
                    print(f"{'id':<12}{'subtype':<10}{'label':<20}{'status':<10}{'count':<8}")
                    for pl in plans:
                        print(f"{pl['id']:<12}{pl['subtype'] or '':<10}"
                              f"{webshare_plan_label(pl['subtype']):<20}{pl['status'] or '':<10}"
                              f"{pl['count']:<8}")
            elif args.action == "count":
                got = webshare_fetch(token, list_mode=args.list_mode,
                                     valid_only=not args.all_proxies, countries=countries or None,
                                     plan_id=args.plan_id)
                print(f"Webshare: {len(got)} proxies"
                      + (f" in {','.join(sorted({p['country'] for p in got if p.get('country')}))}"
                         if got else ""))
            else:
                res = webshare_import(cfg, tnames, auth=args.auth, token=token,
                                      assign_mode=args.mode, list_mode=args.list_mode,
                                      valid_only=not args.all_proxies, countries=countries or None,
                                      plan_id=args.plan_id, do_restart=args.restart)
                print(f"fetched {res['fetched']} proxies, auth={res['auth']}:")
                for r in res["assigned"]:
                    if r.get("ok"):
                        extra = f"  ({r['restart']})" if "restart" in r else ""
                        tag = " +auth" if r.get("auth") else ""
                        print(f"  {r['name']}: -> {r['host']}:{r['port']}{tag}{extra}")
                    else:
                        print(f"  {r['name']}: error: {r.get('error')}")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "set":
        try:
            for nm, val in set_field(cfg, args.name, args.field, args.value):
                print(f"{nm}: {args.field} = {val}")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "limits":
        inst = cfg["by_name"].get(args.name) or die(f"no such instance: {args.name}")
        try:
            if args.clear:
                res = set_limits(cfg, args.name, memory="", cpu=0)
            elif args.memory is None and args.cpu is None:
                res = inst.get("limits") or {}
            else:
                res = set_limits(cfg, args.name, memory=args.memory, cpu=args.cpu)
        except ValueError as e:
            die(str(e))
        enf = "" if _supports_cgroup_limits() or not res else "   (NOTE: not enforced here — see README)"
        print(f"{args.name}: " + (", ".join(f"{k}={v}" for k, v in res.items()) if res else "no limits") + enf)
    elif args.cmd == "env":
        inst = cfg["by_name"].get(args.name) or die(f"no such instance: {args.name}")
        try:
            if args.clear:
                res = set_env(cfg, args.name, None, clear_all=True)
            elif args.unset_key:
                res = set_env(cfg, args.name, args.unset_key, value=None)
            elif args.set_kv:
                if "=" not in args.set_kv:
                    die("--set expects KEY=VALUE")
                k, v = args.set_kv.split("=", 1)
                res = set_env(cfg, args.name, k, value=v)
            else:
                res = inst.get("env") or {}
        except ValueError as e:
            die(str(e))
        print(f"{args.name}: " + (", ".join(f"{k}={v}" for k, v in res.items()) if res else "no env overrides"))
    elif args.cmd == "files":
        try:
            d = fs_list(cfg, args.path or "")
        except ValueError as e:
            die(str(e))
        print(d["path"])
        for e in d["entries"]:
            tag = "d" if e["type"] == "dir" else "-"
            sz = "" if e["size"] is None else str(e["size"])
            print(f"  {tag} {e['name']}\t{sz}")
    elif args.cmd == "deploy":
        lim = {"memory": args.memory, "cpu": args.cpu} if (args.memory or args.cpu) else None
        try:
            deploy_proxy(args.config, args.name, args.dir, args.source,
                         owner_repo=args.repo, limits=lim, autostart=not args.no_autostart,
                         viewer=not args.no_viewer)
        except ValueError as e:
            die(str(e))
        seen = 0                       # stream the background job's log to stdout
        while True:
            snap = DEPLOY_JOB.snapshot()
            if len(snap["output"]) > seen:
                sys.stdout.write(snap["output"][seen:]); sys.stdout.flush()
                seen = len(snap["output"])
            if snap["status"] in ("done", "error"):
                break
            time.sleep(0.3)
        if DEPLOY_JOB.snapshot()["status"] == "error":
            sys.exit(1)
    elif args.cmd == "adopt":
        sk = [s for s in args.stop_keys.split(",") if s.strip()] if args.stop_keys else None
        try:
            inst = adopt_session(cfg, args.session, name=args.name,
                                 launch_cmd=args.launch_cmd, config_file=args.config_file,
                                 stop_keys=sk, stop_timeout=args.stop_timeout,
                                 autostart=args.autostart)
            extra = "  [autostart]" if inst.get("autostart") else ""
            print(f"adopted '{args.session}' as {inst['name']}  (dir={inst['dir']}, launch={inst['launch_cmd']}){extra}")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "autostart":
        try:
            val = set_autostart(cfg, args.name, args.on)
            print(f"{args.name}: autostart {'enabled' if val else 'disabled'}")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "boot":
        results = boot(cfg)
        if not results:
            print("No autostart instances configured.")
        else:
            for n, r in results.items():
                print(f"{n}: {r}")
    elif args.cmd == "setpassword":
        import getpass
        user = args.user or input("Username: ").strip()
        pw = args.password or getpass.getpass("Password: ")
        if not args.password:
            pw2 = getpass.getpass("Confirm password: ")
            if pw != pw2:
                die("passwords do not match")
        try:
            set_password(cfg, user, pw)
            print(f"web login set for user '{user}'. All existing sessions were cleared.")
            print("Note: the running server (if any) picks this up immediately.")
        except ValueError as e:
            die(str(e))
    elif args.cmd == "logout-all":
        bump_session_epoch(cfg)
        _SESSIONS.clear()
        print("all web sessions invalidated (running server included)")
    elif args.cmd == "sysinfo":
        info = _sysinfo()
        def gb(n): return f"{n/1e9:.1f} GB" if n else "?"
        up = info.get("uptime_sec") or 0
        print(f"os:      {info.get('os')}")
        print(f"cpus:    {info.get('cpus')}")
        print(f"memory:  {gb(info.get('mem_used'))} / {gb(info.get('mem_total'))} used")
        print(f"disk:    {gb(info.get('disk_used'))} / {gb(info.get('disk_total'))} used")
        load = info.get("load")
        print(f"load:    {', '.join(f'{x:.2f}' for x in load)}" if load else "load:    ?")
        print(f"uptime:  {up // 86400}d {(up % 86400) // 3600}h {(up % 3600) // 60}m")
        print(f"tmux:    {info.get('tmux_sessions')} sessions")
    elif args.cmd == "settings":
        theme = {}
        if args.theme is not None:
            theme["preset"] = args.theme
        if args.accent is not None:
            theme["accent"] = args.accent
        if args.font is not None:
            theme["font"] = args.font
        en = True if args.enable_system else (False if args.disable_system else None)
        try:
            out = save_settings(cfg, theme=theme or None, system_actions_enabled=en)
            print(f"theme preset:   {out['theme']['preset']}")
            print(f"theme accent:   {out['theme']['accent'] or '(preset default)'}")
            print(f"theme font:     {out['theme'].get('font', 'aquarius')}")
            print(f"system actions: {'enabled' if out['system_actions_enabled'] else 'disabled'}")
        except ValueError as e:
            die(str(e))
    elif args.cmd in ("update", "reboot"):
        try:
            print(run_system_action(cfg, args.cmd).get("note", "ok"))
        except PermissionError as e:
            die(str(e) + "\n(enable with:  manager.py settings --enable-system)")
        except ValueError as e:
            die(str(e))


# ---------------------------------------------------------------------------
# Web page (served as a single string)
# ---------------------------------------------------------------------------

SETUP_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Aquarius Bot Manager — Welcome</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Mono:wght@400;700&family=Sora:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
:root{--bg:#0a0e12;--panel:#11171e;--line:#1d2730;--txt:#dfe7ee;--dim:#7b8a98;--acc:#3ddc97;--acc-dim:#1f7a55;--crash:#ff5d5d}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  font-family:'Sora',system-ui,sans-serif;color:var(--txt);
  background:radial-gradient(900px 500px at 80% -10%,#12372a33,transparent 60%),
   radial-gradient(700px 400px at 0% 0%,#10202e55,transparent 55%),var(--bg)}
.card{width:min(400px,92vw);background:linear-gradient(180deg,var(--panel),#0d1319);
  border:1px solid var(--line);border-radius:16px;padding:2rem 1.8rem;box-shadow:0 30px 80px #000a}
.brand{display:flex;align-items:center;gap:.6rem;font-weight:800;font-size:1.2rem;letter-spacing:-.02em;margin-bottom:.3rem}
.brand .dot{width:11px;height:11px;border-radius:50%;background:var(--acc);box-shadow:0 0 14px var(--acc)}
.sub{color:var(--dim);font-size:.82rem;margin-bottom:1.3rem;line-height:1.5}
label{display:block;font-size:.78rem;font-weight:600;color:var(--dim);margin:.8rem 0 .3rem}
input{width:100%;font-family:'Space Mono',monospace;font-size:.85rem;background:#06090c;color:#cdd9e2;
  border:1px solid var(--line);border-radius:9px;padding:.6rem .7rem}
input:focus{outline:none;border-color:var(--acc)}
button{width:100%;margin-top:1.3rem;cursor:pointer;border:1px solid var(--acc-dim);background:var(--panel);
  color:var(--acc);font-weight:700;font-size:.9rem;padding:.65rem;border-radius:10px;font-family:inherit;transition:.15s}
button:hover{background:#15201b}
button:disabled{opacity:.5;cursor:not-allowed}
.skip{margin-top:.9rem;width:100%;background:none;border:none;color:#586675;font-size:.72rem;
  cursor:pointer;text-decoration:underline;padding:.2rem}
.skip:hover{color:var(--dim)}
.msg{margin-top:.9rem;font-family:'Space Mono',monospace;font-size:.74rem;color:var(--crash);min-height:1em;text-align:center}
</style>
</head>
<body>
<div class="card">
  <div class="brand"><span class="dot"></span>Aquarius Bot Manager</div>
  <div id="step1">
  <div class="sub">Welcome — create your admin login to finish setup. This is the only account; you can change it later from Settings.</div>
  <label for="u">Choose a username</label>
  <input id="u" autocomplete="username" autofocus onkeydown="k(event)">
  <label for="p">Choose a password</label>
  <input id="p" type="password" autocomplete="new-password" onkeydown="k(event)">
  <label for="p2">Confirm password</label>
  <input id="p2" type="password" autocomplete="new-password" onkeydown="k(event)">
  <button id="btn" onclick="setup()">Create login &amp; continue</button>
  <button class="skip" onclick="skip()">Skip — run open on localhost only</button>
  </div>
  <div id="step2" style="display:none">
    <div class="sub">Login created. Getting this PC ready to run your bots.</div>
    <div class="msg" id="javamsg" style="color:var(--dim);text-align:left">Java: checking…</div>
    <label style="display:flex;gap:.55rem;align-items:center;margin-top:1.1rem;cursor:pointer;color:var(--txt);font-size:.85rem">
      <input id="bootchk" type="checkbox" checked style="width:auto"> Start the manager automatically when this PC boots</label>
    <button id="finish" onclick="finish()" disabled>Finish setup</button>
  </div>
  <div class="msg" id="msg"></div>
</div>
<script>
const $=id=>document.getElementById(id);
function k(e){ if(e.key==='Enter') setup(); }
async function setup(){
  const username=$('u').value.trim(), password=$('p').value, p2=$('p2').value;
  if(!username||!password){ $('msg').textContent='enter a username and password'; return; }
  if(password.length<6){ $('msg').textContent='password must be at least 6 characters'; return; }
  if(password!==p2){ $('msg').textContent='passwords do not match'; return; }
  $('btn').disabled=true; $('msg').style.color='var(--dim)'; $('msg').textContent='creating…';
  try{
    const r=await fetch('/api/setup',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({username,password})});
    const d=await r.json();
    if(r.ok&&d.ok){ await winStep(); return; }
    $('msg').style.color='var(--crash)'; $('msg').textContent='✗ '+(d.error||'setup failed');
  }catch(e){ $('msg').style.color='var(--crash)'; $('msg').textContent='✗ connection error'; }
  $('btn').disabled=false;
}
// Windows-only second step: the server answers 400 on Linux, which just means "go straight in".
async function winApi(action){
  const r=await fetch('/api/win_setup',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action})});
  return {status:r.status, d:await r.json().catch(()=>({}))};
}
async function winStep(){
  let st; try{ st=await winApi('status'); }catch(e){ location.href='/'; return; }
  if(st.status!==200){ location.href='/'; return; }
  $('step1').style.display='none'; $('step2').style.display=''; $('msg').textContent='';
  if(!st.d.admin){ $('bootchk').checked=false; $('bootchk').disabled=true;
    $('bootchk').parentNode.title='Needs administrator rights: reopen with the start file and click Yes on the Windows prompt'; }
  $('javamsg').textContent=st.d.java?'Java: ready ✓':'Java: downloading (about 50 MB), this can take a minute…';
  if(!st.d.java){
    try{ const j=await winApi('java'); $('javamsg').style.color=j.d.ok?'var(--acc)':'var(--crash)';
      $('javamsg').textContent='Java: '+(j.d.ok?'ready ✓':'✗ '+(j.d.message||'failed'));
    }catch(e){ $('javamsg').textContent='Java: ✗ connection error'; }
  }
  $('finish').disabled=false;
}
async function finish(){
  $('finish').disabled=true;
  if($('bootchk').checked&&!$('bootchk').disabled){
    $('msg').style.color='var(--dim)'; $('msg').textContent='setting up start-at-boot…';
    try{ const b=await winApi('boot_on'); if(!b.d.ok){ $('msg').style.color='var(--crash)'; $('msg').textContent='✗ '+b.d.message;
      $('finish').disabled=false; $('finish').textContent='Continue anyway'; $('bootchk').checked=false; return; } }catch(e){}
  }
  location.href='/';
}
async function skip(){
  if(!confirm('Run with no login? Only do this if the manager stays on localhost (e.g. reached over an SSH tunnel). Anyone who can reach the port will have full control.')) return;
  try{
    const r=await fetch('/api/setup/skip',{method:'POST'});
    if(r.ok){ location.href='/'; return; }
  }catch(e){}
  $('msg').style.color='var(--crash)'; $('msg').textContent='✗ could not save';
}
</script>
</body>
</html>
"""

LOGIN_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Aquarius Bot Manager — Sign in</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Mono:wght@400;700&family=Sora:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
:root{--bg:#0a0e12;--panel:#11171e;--line:#1d2730;--txt:#dfe7ee;--dim:#7b8a98;--acc:#3ddc97;--acc-dim:#1f7a55;--crash:#ff5d5d}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  font-family:'Sora',system-ui,sans-serif;color:var(--txt);
  background:radial-gradient(900px 500px at 80% -10%,#12372a33,transparent 60%),
   radial-gradient(700px 400px at 0% 0%,#10202e55,transparent 55%),var(--bg)}
.card{width:min(380px,92vw);background:linear-gradient(180deg,var(--panel),#0d1319);
  border:1px solid var(--line);border-radius:16px;padding:2rem 1.8rem;box-shadow:0 30px 80px #000a}
.brand{display:flex;align-items:center;gap:.6rem;font-weight:800;font-size:1.2rem;letter-spacing:-.02em;margin-bottom:.3rem}
.brand .dot{width:11px;height:11px;border-radius:50%;background:var(--acc);box-shadow:0 0 14px var(--acc)}
.sub{color:var(--dim);font-size:.8rem;margin-bottom:1.4rem}
label{display:block;font-size:.78rem;font-weight:600;color:var(--dim);margin:.8rem 0 .3rem}
input{width:100%;font-family:'Space Mono',monospace;font-size:.85rem;background:#06090c;color:#cdd9e2;
  border:1px solid var(--line);border-radius:9px;padding:.6rem .7rem}
input:focus{outline:none;border-color:var(--acc)}
button{width:100%;margin-top:1.3rem;cursor:pointer;border:1px solid var(--acc-dim);background:var(--panel);
  color:var(--acc);font-weight:700;font-size:.9rem;padding:.65rem;border-radius:10px;font-family:inherit;transition:.15s}
button:hover{background:#15201b}
button:disabled{opacity:.5;cursor:not-allowed}
.msg{margin-top:.9rem;font-family:'Space Mono',monospace;font-size:.74rem;color:var(--crash);min-height:1em;text-align:center}
.hint{margin-top:1.2rem;font-size:.68rem;color:#586675;text-align:center;line-height:1.5}
</style>
</head>
<body>
<div class="card">
  <div class="brand"><span class="dot"></span>Aquarius Bot Manager</div>
  <div class="sub" id="sub">Sign in to continue</div>
  <label for="u">Username</label>
  <input id="u" autocomplete="username" autofocus onkeydown="k(event)">
  <label for="p">Password</label>
  <input id="p" type="password" autocomplete="current-password" onkeydown="k(event)">
  <button id="btn" onclick="login()">Sign in</button>
  <div class="msg" id="msg"></div>
  <div class="hint" id="hint"></div>
</div>
<script>
const $=id=>document.getElementById(id);
async function init(){
  try{
    const r=await fetch('/api/authstatus'); const d=await r.json();
    if(!d.required){ $('sub').textContent='No password set yet';
      $('hint').innerHTML='This manager is running open (no login). To add one, run <b>abm setpassword</b> on the server, then reload.';
      $('btn').textContent='Open app'; $('btn').onclick=()=>location.href='/'; }
  }catch(e){}
}
function k(e){ if(e.key==='Enter') login(); }
async function login(){
  const username=$('u').value.trim(), password=$('p').value;
  if(!username||!password){ $('msg').textContent='enter username and password'; return; }
  $('btn').disabled=true; $('msg').style.color='var(--dim)'; $('msg').textContent='signing in…';
  try{
    const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({username,password})});
    const d=await r.json();
    if(r.ok&&d.ok){ location.href='/'; return; }
    $('msg').style.color='var(--crash)'; $('msg').textContent='✗ '+(d.error||'login failed');
  }catch(e){ $('msg').style.color='var(--crash)'; $('msg').textContent='✗ connection error'; }
  $('btn').disabled=false;
}
init();
</script>
</body>
</html>
"""

INVITE_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Aquarius Bot Manager — Accept invite</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Space+Mono:wght@400;700&family=Sora:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
:root{--bg:#0a0e12;--panel:#11171e;--line:#1d2730;--txt:#dfe7ee;--dim:#7b8a98;--acc:#3ddc97;--acc-dim:#1f7a55;--crash:#ff5d5d}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  font-family:'Sora',system-ui,sans-serif;color:var(--txt);
  background:radial-gradient(900px 500px at 80% -10%,#12372a33,transparent 60%),
   radial-gradient(700px 400px at 0% 0%,#10202e55,transparent 55%),var(--bg)}
.card{width:min(400px,92vw);background:linear-gradient(180deg,var(--panel),#0d1319);
  border:1px solid var(--line);border-radius:16px;padding:2rem 1.8rem;box-shadow:0 30px 80px #000a}
.brand{display:flex;align-items:center;gap:.6rem;font-weight:800;font-size:1.2rem;letter-spacing:-.02em;margin-bottom:.3rem}
.brand .dot{width:11px;height:11px;border-radius:50%;background:var(--acc);box-shadow:0 0 14px var(--acc)}
.sub{color:var(--dim);font-size:.8rem;margin-bottom:1rem;line-height:1.5}
.grant{display:flex;gap:.5rem;flex-wrap:wrap;margin-bottom:1rem}
.chip{font-family:'Space Mono',monospace;font-size:.7rem;padding:.25rem .55rem;border-radius:20px;
  border:1px solid var(--acc-dim);background:#15201b;color:var(--acc)}
.chip.s{border-color:var(--line);background:#0d141b;color:var(--dim)}
label{display:block;font-size:.78rem;font-weight:600;color:var(--dim);margin:.8rem 0 .3rem}
input{width:100%;font-family:'Space Mono',monospace;font-size:.85rem;background:#06090c;color:#cdd9e2;
  border:1px solid var(--line);border-radius:9px;padding:.6rem .7rem}
input:focus{outline:none;border-color:var(--acc)}
input:disabled{opacity:.7}
button{width:100%;margin-top:1.3rem;cursor:pointer;border:1px solid var(--acc-dim);background:var(--panel);
  color:var(--acc);font-weight:700;font-size:.9rem;padding:.65rem;border-radius:10px;font-family:inherit;transition:.15s}
button:hover{background:#15201b}
button:disabled{opacity:.5;cursor:not-allowed}
.msg{margin-top:.9rem;font-family:'Space Mono',monospace;font-size:.74rem;color:var(--crash);min-height:1em;text-align:center}
.hint{margin-top:1.2rem;font-size:.68rem;color:#586675;text-align:center;line-height:1.5}
</style>
</head>
<body>
<div class="card">
  <div class="brand"><span class="dot"></span>Aquarius Bot Manager</div>
  <div class="sub">You've been invited to control bots. Pick a password to create your account.</div>
  <div class="grant"><span class="chip">role: __ROLE__</span><span class="chip s">access: __SCOPE__</span></div>
  <label for="u">Username</label>
  <input id="u" autocomplete="username" autofocus onkeydown="k(event)">
  <label for="p">Password</label>
  <input id="p" type="password" autocomplete="new-password" onkeydown="k(event)" placeholder="at least 6 characters">
  <label for="p2">Confirm password</label>
  <input id="p2" type="password" autocomplete="new-password" onkeydown="k(event)">
  <button id="btn" onclick="redeem()">Create account &amp; sign in</button>
  <div class="msg" id="msg"></div>
  <div class="hint">This link works once. After you create your account, sign in normally with your username and password.</div>
</div>
<script>
const $=id=>document.getElementById(id);
const TOKEN="__TOKEN__", PRESET="__PRESET_USER__";
if(PRESET){ $('u').value=PRESET; $('u').disabled=true; $('p').focus(); }
function k(e){ if(e.key==='Enter') redeem(); }
async function redeem(){
  const username=(PRESET||$('u').value.trim()), password=$('p').value, p2=$('p2').value;
  if(!username){ $('msg').textContent='enter a username'; return; }
  if(!password||password.length<6){ $('msg').textContent='password must be at least 6 characters'; return; }
  if(password!==p2){ $('msg').textContent='passwords do not match'; return; }
  $('btn').disabled=true; $('msg').style.color='var(--dim)'; $('msg').textContent='creating account…';
  try{
    const r=await fetch('/api/invite/redeem',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({token:TOKEN,username,password})});
    const d=await r.json();
    if(r.ok&&d.ok){ location.href='/'; return; }
    $('msg').style.color='var(--crash)'; $('msg').textContent='✗ '+(d.error||'could not create account');
  }catch(e){ $('msg').style.color='var(--crash)'; $('msg').textContent='✗ connection error'; }
  $('btn').disabled=false;
}
</script>
</body>
</html>
"""

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Aquarius Bot Manager</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Space+Mono:wght@400;700&family=Sora:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
:root{
  --bg:#0a0e12; --panel:#11171e; --panel-2:#0d1319; --line:#1d2730;
  --txt:#dfe7ee; --dim:#7b8a98; --acc:#3ddc97; --acc-dim:#1f7a55;
  --run:#3ddc97; --stop:#5a6b78; --crash:#ff5d5d; --warn:#ffb454;
  --mono:'Space Mono',ui-monospace,monospace; --sans:'Sora',system-ui,sans-serif;
}
*{box-sizing:border-box}
body{margin:0;background:
   radial-gradient(900px 500px at 85% -10%, #12372a22, transparent 60%),
   radial-gradient(700px 400px at 0% 0%, #10202e44, transparent 55%),
   var(--bg);
  color:var(--txt);font-family:var(--sans);min-height:100vh;}
header{display:flex;align-items:center;justify-content:space-between;gap:1rem;
  padding:1.1rem 1.6rem;border-bottom:1px solid var(--line);
  position:sticky;top:0;backdrop-filter:blur(8px);background:#0a0e12cc;z-index:5;}
.brand{display:flex;align-items:center;gap:.7rem;font-weight:800;letter-spacing:-.02em;font-size:1.15rem}
.brand .dot{width:11px;height:11px;border-radius:50%;background:var(--acc);box-shadow:0 0 14px var(--acc)}
.brand small{font-family:var(--mono);font-weight:400;color:var(--dim);font-size:.7rem;letter-spacing:0}
.bulk{display:flex;gap:.5rem;flex-wrap:wrap}
button{font-family:var(--sans);cursor:pointer;border:1px solid var(--line);
  background:var(--panel);color:var(--txt);padding:.5rem .85rem;border-radius:9px;
  font-weight:600;font-size:.82rem;transition:.15s;}
button:hover{border-color:var(--acc-dim);transform:translateY(-1px)}
button:active{transform:translateY(0)}
button.go{border-color:var(--acc-dim);color:var(--acc)}
button.warn{border-color:#5a3b1f;color:var(--warn)}
button.danger{border-color:#5a1f1f;color:var(--crash)}
button:disabled{opacity:.4;cursor:not-allowed;transform:none}
select{font-family:var(--sans);font-size:.82rem;cursor:pointer;border:1px solid var(--line);
  background:var(--panel-2);color:var(--txt);padding:.4rem .6rem;border-radius:7px}
select:hover{border-color:var(--acc-dim)}
select:focus{outline:none;border-color:var(--acc-dim)}
select option{background:var(--panel-2);color:var(--txt)}
main{padding:1.6rem;max-width:1200px;margin:0 auto}
.meta{font-family:var(--mono);font-size:.72rem;color:var(--dim);margin-bottom:1rem}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:1rem}
.card{background:linear-gradient(180deg,var(--panel),var(--panel-2));
  border:1px solid var(--line);border-radius:14px;padding:1.05rem 1.1rem;
  position:relative;overflow:hidden}
.card::before{content:"";position:absolute;inset:0 auto 0 0;width:3px;background:var(--stop)}
.card.running::before{background:var(--run);box-shadow:0 0 18px var(--run)}
.card.crashed::before{background:var(--crash);box-shadow:0 0 18px var(--crash)}
.card .top{display:flex;align-items:flex-start;justify-content:space-between;gap:.5rem}
.name{font-weight:700;font-size:1.05rem;letter-spacing:-.01em;word-break:break-all}
.card .mcuser{font-family:var(--mono);font-size:.74rem;color:var(--acc);margin-top:.18rem;word-break:break-all}
.card .mcuser.none{color:var(--dim);font-style:italic}
.badge{font-family:var(--mono);font-size:.66rem;text-transform:uppercase;letter-spacing:.08em;
  padding:.25rem .5rem;border-radius:6px;border:1px solid var(--line);white-space:nowrap}
.badge.running{color:var(--run);border-color:var(--acc-dim)}
.badge.stopped{color:var(--stop)}
.badge.crashed{color:var(--crash);border-color:#5a1f1f}
.star{cursor:pointer;font-size:1rem;line-height:1;color:var(--stop);user-select:none;transition:.15s}
.star:hover{transform:scale(1.2)}
.star.on{color:var(--warn)}
.path{font-family:var(--mono);font-size:.7rem;color:var(--dim);margin:.45rem 0 .15rem;word-break:break-all}
.cmd{font-family:var(--mono);font-size:.7rem;color:#586675;margin-bottom:.85rem;word-break:break-all}
/* connection state line (replaces the launch-cmd line) — server/queue state, colour-coded */
.cstate{font-family:var(--mono);font-size:.74rem;font-weight:700;margin:.1rem 0 .85rem;display:flex;align-items:center;gap:.45rem;letter-spacing:.01em}
.cstate::before{content:"";width:8px;height:8px;border-radius:50%;background:currentColor;box-shadow:0 0 9px currentColor;flex:none}
.cstate.s-offline{color:#ff3b30}      /* apple red */
.cstate.s-in-queue{color:#ffd60a}     /* yellow */
.cstate.s-online{color:#30d158}       /* light green */
.cstate.s-updating{color:#64d2ff}     /* light blue */
.cstate.s-restarting{color:#d18aff}   /* light purple */
.cstate.s-reconnecting{color:#ff9f0a} /* orange */
.cstate.s-updating::before,.cstate.s-restarting::before,.cstate.s-reconnecting::before{animation:cpulse 1.1s ease-in-out infinite}
@keyframes cpulse{0%,100%{opacity:1}50%{opacity:.3}}
/* measured route ping to 2b2t, after the connection state (route_rank) */
.rping{margin-left:auto;font-weight:600;font-size:.68rem;color:var(--dim);white-space:nowrap}
.rping.r-good{color:#30d158}.rping.r-ok{color:#ffd60a}.rping.r-bad{color:#ff3b30}
.rgrid{display:grid;grid-template-columns:minmax(7rem,1.2fr) 4.6rem 4.4rem minmax(9rem,2.4fr);gap:.12rem .6rem;align-items:baseline}
.rgrid .h{color:var(--dim);font-size:.7rem}
.rgrid .ms{font-family:var(--mono);text-align:right}
/* proxy fork + version chip on each bot card */
.ptag{display:inline-flex;align-items:center;gap:.35rem;font-family:var(--mono);font-size:.66rem;font-weight:600;
  color:var(--dim);border:1px solid var(--line);border-radius:6px;padding:.12rem .45rem;margin:.1rem 0 .15rem}
.ptag .pdot{width:7px;height:7px;border-radius:50%;background:currentColor;flex:none}
.ptag.aqua{color:var(--acc);border-color:var(--acc-dim)}
.ptag.zenith{color:#5cc8ff;border-color:#27506b}
.row{display:flex;gap:.4rem;flex-wrap:wrap}
/* Three centre tracks: the icon sits in the left track hugging the label, while the
   label lives in its own centre track so differing ⟳/▶/■ glyph widths can't shove it. */
.row button{flex:1 1 0;min-width:84px;display:grid;grid-template-columns:1fr auto 1fr;align-items:center}
.row button .ic{grid-column:1;justify-self:end;margin-right:.35rem;font-style:normal;display:inline-flex;align-items:center}
.row button .lbl{grid-column:2;justify-self:center}
/* Icon-only utility buttons (menu / rename / delete) stay compact instead of grabbing an
   equal flex share — that crowding was shrinking the action buttons below usable size. */
.row button.mini{flex:0 0 auto;min-width:40px;display:inline-flex;justify-content:center;padding:.5rem .55rem}
.spin{display:inline-block;width:11px;height:11px;border:2px solid #ffffff33;border-top-color:var(--acc);
  border-radius:50%;animation:sp .7s linear infinite;vertical-align:-1px;margin-right:.3rem}
@keyframes sp{to{transform:rotate(360deg)}}
.empty{color:var(--dim);font-family:var(--mono);font-size:.85rem;padding:2rem 0}
/* drawer */
.scrim{position:fixed;inset:0;background:#000a;backdrop-filter:blur(2px);display:none;z-index:20}
.scrim.open{display:block}
.drawer{position:fixed;top:0;right:0;height:100%;width:min(760px,94vw);background:var(--panel);
  border-left:1px solid var(--line);transform:translateX(100%);transition:.22s;z-index:21;
  display:flex;flex-direction:column}
.drawer.open{transform:none}
.drawer header{position:static;background:none;backdrop-filter:none}
.tabs{display:flex;gap:.4rem;padding:0 1.2rem;border-bottom:1px solid var(--line)}
.tab{padding:.6rem .2rem;margin-right:1rem;color:var(--dim);border-bottom:2px solid transparent;
  cursor:pointer;font-weight:600;font-size:.85rem}
.tab.active{color:var(--acc);border-color:var(--acc)}
.drawer .body{flex:1;overflow:auto;padding:1.2rem}
/* console tab: log box is its own internal scroller so the command bar stays pinned
   and a long log never pushes content past the drawer (no more top/bottom cutoff) */
#tabLogs{display:flex;flex-direction:column;height:100%}
#logWrap{position:relative;flex:1;min-height:0;display:flex}
pre.log{font-family:var(--mono);font-size:.74rem;line-height:1.5;white-space:pre-wrap;word-break:break-word;
  background:#06090c;border:1px solid var(--line);border-radius:10px;padding:.9rem;margin:0;color:#b9c7d2;
  flex:1;min-height:0;overflow:auto;overflow-anchor:none}
/* follow-tail "jump to latest" pill — shown only when the user has scrolled up (paused) */
.logpill{position:absolute;left:50%;bottom:.8rem;transform:translateX(-50%);
  background:var(--acc);color:#062014;border:1px solid var(--acc);border-radius:20px;
  padding:.34rem .8rem;font-size:.72rem;font-weight:700;cursor:pointer;
  box-shadow:0 6px 18px #000a;display:flex;align-items:center;gap:.35rem;animation:pillin .18s ease-out}
.logpill:hover{transform:translateX(-50%) translateY(-1px);border-color:var(--acc)}
@keyframes pillin{from{opacity:0;transform:translateX(-50%) translateY(6px)}}
textarea{width:100%;min-height:55vh;font-family:var(--mono);font-size:.78rem;line-height:1.5;
  background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:10px;padding:.9rem;resize:vertical}
/* live command bar */
.cmdbar{display:flex;align-items:center;gap:.5rem;margin-top:.6rem;
  background:#06090c;border:1px solid var(--line);border-radius:10px;padding:.35rem .55rem}
.cmdbar:focus-within{border-color:var(--acc-dim)}
.cmdbar .prompt{font-family:var(--mono);color:var(--acc);font-weight:700}
.cmdbar input{flex:1;background:none;border:none;color:#cdd9e2;font-family:var(--mono);font-size:.78rem;outline:none}
.cmdbar button{padding:.35rem .7rem;font-size:.78rem}
/* structured config form — schema cards */
#cfgForm{display:flex;flex-direction:column;gap:1rem}
.cfggroup{display:flex;flex-direction:column;gap:.5rem}
.cfggroup .gh{font-family:var(--mono);font-size:.64rem;text-transform:uppercase;letter-spacing:.12em;
  color:var(--acc);font-weight:700;padding:.1rem .2rem;opacity:.85}
.modcard{border:1px solid var(--line);border-radius:12px;overflow:hidden;background:linear-gradient(180deg,var(--panel),var(--panel-2));position:relative}
.modcard::before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:transparent;transition:.15s}
.modcard.active::before{background:var(--acc);box-shadow:0 0 12px var(--acc)}
.mhd{display:flex;align-items:center;gap:.6rem;cursor:pointer;padding:.6rem .8rem;user-select:none}
.mhd:hover{background:#ffffff08}
.mhd .caret{font-size:.65rem;color:var(--dim);transition:.18s}
.modcard.open .mhd .caret{transform:rotate(90deg)}
.mhd .mtitle{flex:1;font-weight:700;font-size:.9rem;letter-spacing:-.01em}
.mbody{display:none;flex-direction:column;padding:.3rem .8rem .7rem;gap:.1rem;border-top:1px solid var(--line)}
.modcard.open .mbody{display:flex}
.frow{display:flex;align-items:center;gap:.7rem;min-height:34px;padding:.15rem 0}
.frow+.frow{border-top:1px solid #ffffff08}
.flabel{flex:1;font-size:.82rem;color:var(--txt);word-break:break-word}
.flabel .unit{font-family:var(--mono);font-size:.6rem;color:#586675;margin-left:.3rem;padding:.05rem .3rem;border:1px solid var(--line);border-radius:5px}
.fctrl{display:flex;align-items:center;gap:.5rem;justify-content:flex-end;min-width:46%}
.fctrl input[type=text],.fctrl input[type=password]{font-family:var(--mono);font-size:.76rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.34rem .5rem;width:100%}
.fctrl input:focus,.fctrl select:focus{outline:none;border-color:var(--acc)}
.fctrl select{font-family:var(--sans);font-size:.78rem;padding:.34rem .5rem}
.snum{width:62px;font-family:var(--mono);font-size:.76rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.34rem .4rem;text-align:right}
.snum.wide{width:110px}
.slider{-webkit-appearance:none;appearance:none;height:5px;border-radius:5px;background:#2a3640;flex:1;max-width:170px;cursor:pointer}
.slider::-webkit-slider-thumb{-webkit-appearance:none;width:15px;height:15px;border-radius:50%;background:var(--acc);box-shadow:0 0 8px var(--acc);cursor:pointer}
.slider::-moz-range-thumb{width:15px;height:15px;border:none;border-radius:50%;background:var(--acc);box-shadow:0 0 8px var(--acc);cursor:pointer}
/* toggle */
.tgl{position:relative;width:38px;height:20px;border-radius:20px;background:#2a3640;border:1px solid var(--line);cursor:pointer;transition:.15s;flex:none}
.tgl::after{content:"";position:absolute;top:2px;left:2px;width:14px;height:14px;border-radius:50%;background:#8696a3;transition:.15s}
.tgl.on{background:var(--acc-dim);border-color:var(--acc)}
.tgl.on::after{left:20px;background:var(--acc)}
.arrlist{display:flex;flex-direction:column;gap:.3rem;width:100%}
.arrlist .ai{display:flex;gap:.35rem}
.arrlist .ai input{flex:1}
.arrlist .ai button,.arrlist .add{padding:.2rem .5rem;font-size:.72rem}
.bar{display:flex;gap:.5rem;align-items:center;padding:.8rem 1.2rem;border-top:1px solid var(--line)}
.bar .msg{font-family:var(--mono);font-size:.74rem;color:var(--dim);flex:1}
.close{font-size:1.2rem;line-height:1;padding:.2rem .55rem}
/* modal */
.modal{position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);
  width:min(520px,92vw);max-height:92vh;overflow-y:auto;background:var(--panel);border:1px solid var(--line);
  border-radius:16px;padding:1.3rem 1.4rem;display:flex;flex-direction:column;gap:.7rem;
  box-shadow:0 30px 80px #000a}
/* the modal is a flex-column scroll container; stop its children (cards) from shrinking +
   clipping (they have overflow:hidden) when content exceeds max-height — let the modal scroll */
.modal>*{flex-shrink:0}
.mhead{font-weight:800;font-size:1.15rem;letter-spacing:-.02em;margin-bottom:.2rem}
.modal label{display:flex;flex-direction:column;gap:.3rem;font-size:.82rem;font-weight:600;color:var(--dim)}
.modal .hint{font-weight:400;font-size:.68rem;color:#586675;font-family:var(--mono)}
.modal input{font-family:var(--mono);font-size:.82rem;background:#06090c;color:#cdd9e2;
  border:1px solid var(--line);border-radius:9px;padding:.55rem .6rem}
.modal input:focus{outline:none;border-color:var(--acc-dim)}
.mrow{display:flex;gap:.7rem}
.mbar{display:flex;align-items:center;gap:.5rem;margin-top:.4rem}
.mbar .msg{flex:1;font-family:var(--mono);font-size:.72rem;color:var(--crash)}
.scand{border:1px solid var(--line);border-radius:10px;padding:.6rem .7rem;display:flex;
  align-items:center;gap:.6rem;background:var(--panel-2)}
.scand.likely{border-color:var(--acc-dim)}
.scand .si{flex:1;min-width:0}
.scand .sn{font-weight:700;font-size:.9rem;display:flex;align-items:center;gap:.4rem}
.scand .tag{font-family:var(--mono);font-size:.6rem;text-transform:uppercase;letter-spacing:.06em;
  padding:.1rem .4rem;border-radius:5px;border:1px solid var(--acc-dim);color:var(--acc)}
.scand .sp{font-family:var(--mono);font-size:.68rem;color:var(--dim);
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.scand .sr{font-family:var(--mono);font-size:.64rem;color:#586675}
.chip{cursor:pointer;border:1px solid var(--line);background:var(--panel-2);border-radius:9px;
  padding:.4rem .6rem;font-size:.78rem;font-weight:600;display:flex;align-items:center;gap:.4rem}
.chip.sel{border-color:var(--acc);color:var(--acc)}
.chip .sw{width:14px;height:14px;border-radius:50%;border:1px solid #fff3}
.sysgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:.6rem}
.sysgrid .s{background:var(--panel-2);border:1px solid var(--line);border-radius:10px;padding:.6rem .7rem}
.sysgrid .s .k{font-family:var(--mono);font-size:.62rem;text-transform:uppercase;letter-spacing:.07em;color:var(--dim)}
.sysgrid .s .v{font-weight:700;font-size:1rem;margin-top:.15rem}
.sysgrid .s .b{height:4px;border-radius:3px;background:#ffffff14;margin-top:.4rem;overflow:hidden}
.sysgrid .s .b i{display:block;height:100%;background:var(--acc)}
/* host gauge strip */
.hoststrip{display:flex;gap:.6rem;flex-wrap:wrap;margin-bottom:1rem}
.gauge{flex:1;min-width:150px;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:.5rem .7rem}
.gauge .k{font-family:var(--mono);font-size:.62rem;text-transform:uppercase;letter-spacing:.07em;color:var(--dim);display:flex;justify-content:space-between}
.gauge .v{font-weight:700;font-size:.88rem;margin:.15rem 0 .35rem}
.gauge .b{height:5px;border-radius:3px;background:#ffffff14;overflow:hidden}
.gauge .b i{display:block;height:100%;background:var(--acc);transition:width .4s}
.gauge.warn .b i{background:var(--warn)} .gauge.warn .v{color:var(--warn)}
.gauge.crit .b i{background:var(--crash)} .gauge.crit .v{color:var(--crash)}
/* file manager */
.fbbar{display:flex;gap:.4rem;flex-wrap:wrap;align-items:center;margin-bottom:.5rem}
.fbbar select{font-family:var(--mono);font-size:.74rem;max-width:50%}
.fbpath{font-family:var(--mono);font-size:.7rem;color:var(--dim);margin-bottom:.5rem;word-break:break-all}
.frow2{display:flex;align-items:center;gap:.55rem;padding:.4rem .55rem;border:1px solid var(--line);border-radius:8px;margin-bottom:.3rem;background:var(--panel-2)}
.frow2:hover{border-color:var(--acc-dim)}
.frow2 .ficon{width:1.1rem;text-align:center}
.frow2 .fn{flex:1;cursor:pointer;font-size:.85rem;word-break:break-all}
.frow2 .fmeta{font-family:var(--mono);font-size:.62rem;color:#586675;white-space:nowrap}
.frow2 button{padding:.25rem .5rem;font-size:.72rem}
/* per-card resource bars */
.cstats{display:flex;gap:.6rem;margin:.1rem 0 .75rem}
.cstats .cs{flex:1}
.cstats .cs .cl{font-family:var(--mono);font-size:.62rem;color:var(--dim);display:flex;justify-content:space-between}
.cstats .cs .b{height:4px;border-radius:3px;background:#ffffff14;margin-top:.25rem;overflow:hidden}
.cstats .cs .b i{display:block;height:100%;background:var(--acc);transition:width .4s}
.cstats .cs.warn .b i{background:var(--warn)} .cstats .cs.crit .b i{background:var(--crash)}
/* ===== sidebar shell (v1.5 — selectable in Settings → Appearance) ===== */
.app{display:flex;min-height:100vh;align-items:stretch}
.app.right{flex-direction:row-reverse}
.content{flex:1;min-width:0;display:flex;flex-direction:column}
.app.has-side .content main{max-width:none;margin:0;width:100%}
.side{flex:none;background:linear-gradient(180deg,var(--panel),var(--panel-2));
  border-right:1px solid var(--line);display:flex;flex-direction:column;position:sticky;top:0;height:100vh;width:238px;
  overflow-y:auto}
.app.right .side{border-right:none;border-left:1px solid var(--line)}
.sbrand{display:flex;align-items:center;gap:.6rem;padding:1.05rem 1rem .7rem;font-weight:800;letter-spacing:-.02em;font-size:1.02rem}
.sbrand .dot{width:11px;height:11px;border-radius:50%;background:var(--acc);box-shadow:0 0 14px var(--acc);flex:none}
.sbrand .txt small{display:block;font-family:var(--mono);font-weight:400;color:var(--dim);font-size:.6rem;letter-spacing:0}
.boxwrap{position:relative;margin:0 .8rem .55rem}
.boxwrap .boxswitch-menu{left:0;right:0;min-width:0}
.boxchip{display:flex;align-items:center;gap:.5rem;padding:.5rem .6rem;border:1px solid var(--line);border-radius:10px;background:var(--panel-2);cursor:pointer;font-size:.8rem}
.boxchip:hover{border-color:var(--acc-dim)}
.boxchip .bdot{width:8px;height:8px;border-radius:50%;background:var(--run);box-shadow:0 0 8px var(--run);flex:none}
.boxchip .car{margin-left:auto;color:var(--dim);font-size:.7rem;transition:transform .15s}
.boxwrap.open .boxchip .car{transform:rotate(180deg)}
.nav{display:flex;flex-direction:column;gap:.12rem;padding:.3rem .6rem}
.navg{font-family:var(--mono);font-size:.55rem;text-transform:uppercase;letter-spacing:.14em;color:#586675;padding:.7rem .65rem .25rem}
.nav a{display:flex;align-items:center;gap:.75rem;padding:.55rem .65rem;border-radius:9px;color:var(--dim);font-weight:600;font-size:.86rem;text-decoration:none;cursor:pointer;position:relative;white-space:nowrap}
.nav a:hover{background:#ffffff08;color:var(--txt)}
.nav a.active{background:#3ddc9714;color:var(--acc)}
.nav a .ic{width:1.15rem;text-align:center;font-size:1.02rem;flex:none}
.nav a .pip{margin-left:auto;font-family:var(--mono);font-size:.58rem;color:var(--dim);background:#ffffff10;border-radius:10px;padding:.05rem .42rem}
.nav a.active .pip{color:var(--acc);background:#3ddc9722}
.nav a .pip.warn{color:var(--warn);background:#ffb45420}
.sgrow{flex:1}
.sfoot{padding:.5rem .6rem;border-top:1px solid var(--line);display:flex;flex-direction:column;gap:.12rem}
.side.rail{width:64px}
.side.rail .sbrand{justify-content:center;padding:1.05rem 0 .7rem}
.side.rail .sbrand .txt,.side.rail .navg,.side.rail .nav a .lbl,.side.rail .nav a .pip,
.side.rail .boxchip .txt,.side.rail .boxchip .car,.side.rail .sfoot .lbl,.side.rail .squick{display:none}
.side.rail .nav a{justify-content:center;padding:.62rem 0}
.side.rail .boxwrap{margin:0 .55rem .55rem}
.side.rail .boxchip{justify-content:center;padding:.5rem 0}
.side.rail .boxwrap .boxswitch-menu{left:auto;right:auto;min-width:220px}
.side.rail .nav a.active{box-shadow:inset 3px 0 0 var(--acc)}
.app.right .side.rail .nav a.active{box-shadow:inset -3px 0 0 var(--acc)}
.railtoggle{margin:.25rem .55rem .35rem;text-align:center;color:var(--dim);cursor:pointer;font-size:.85rem;border:1px dashed var(--line);border-radius:8px;padding:.32rem 0}
.svitals{padding:.55rem .8rem;border-top:1px solid var(--line);display:flex;flex-direction:column;gap:.5rem}
.svit .k{font-family:var(--mono);font-size:.57rem;text-transform:uppercase;letter-spacing:.07em;color:var(--dim);display:flex;justify-content:space-between}
.svit .b{height:5px;border-radius:3px;background:#ffffff14;overflow:hidden;margin-top:.22rem}
.svit .b i{display:block;height:100%;background:var(--acc);transition:width .4s}
.svit.warn .b i{background:var(--warn)} .svit.crit .b i{background:var(--crash)}
.squick{display:flex;gap:.4rem;padding:.45rem .8rem .1rem}
.squick button{flex:1;padding:.42rem 0;font-size:.74rem}
.spalette{margin:.15rem .8rem .55rem;display:flex;align-items:center;gap:.5rem;padding:.5rem .6rem;border:1px solid var(--line);border-radius:10px;background:#06090c;color:var(--dim);font-family:var(--mono);font-size:.72rem;cursor:text}
.spalette .kbd{margin-left:auto;font-size:.58rem;border:1px solid var(--line);border-radius:5px;padding:.05rem .32rem}
.salert{margin:0 .8rem .55rem;display:flex;align-items:center;gap:.5rem;font-size:.75rem;color:var(--warn);border:1px solid #5a3b1f;border-radius:9px;padding:.45rem .6rem;background:#ffb4540d;cursor:pointer}
.roster{flex:1;overflow:auto;padding:.1rem .6rem .5rem}
.rhd{font-family:var(--mono);font-size:.55rem;text-transform:uppercase;letter-spacing:.12em;color:#586675;padding:.55rem .45rem .3rem;display:flex;justify-content:space-between}
.rrow{display:flex;align-items:center;gap:.55rem;padding:.42rem .5rem;border-radius:8px;cursor:pointer}
.rrow:hover{background:#ffffff08}
.rrow.sel{background:#3ddc9714}
.rrow .rd{width:8px;height:8px;border-radius:50%;flex:none;background:var(--stop)}
.rrow.run .rd{background:var(--run);box-shadow:0 0 7px var(--run)}
.rrow.crash .rd{background:var(--crash);box-shadow:0 0 7px var(--crash)}
.rrow .rn{flex:1;font-size:.82rem;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rrow .rc{font-family:var(--mono);font-size:.6rem;color:var(--dim)}
.topbar{display:flex;align-items:center;gap:.9rem;padding:.95rem 1.6rem;border-bottom:1px solid var(--line);position:sticky;top:0;background:#0a0e12cc;backdrop-filter:blur(8px);z-index:5}
.topbar .pt{font-weight:800;font-size:1.08rem;letter-spacing:-.02em}
.topbar .sub{font-family:var(--mono);font-size:.64rem;color:var(--dim)}
.topbar .sp{flex:1}
/* ===== new-page widgets ===== */
.pagehd{display:flex;align-items:baseline;gap:.8rem;margin-bottom:.1rem;flex-wrap:wrap}
.pagehd h1{font-size:1.5rem;margin:0;letter-spacing:-.02em}
.pagehd .sub{font-family:var(--mono);font-size:.7rem;color:var(--dim)}
.sumstrip{display:flex;gap:.7rem;flex-wrap:wrap;margin:1rem 0}
.sumstrip .s{flex:1;min-width:128px;background:linear-gradient(180deg,var(--panel),var(--panel-2));border:1px solid var(--line);border-radius:12px;padding:.7rem .9rem}
.sumstrip .s .k{font-family:var(--mono);font-size:.59rem;text-transform:uppercase;letter-spacing:.08em;color:var(--dim)}
.sumstrip .s .v{font-weight:800;font-size:1.45rem;margin-top:.1rem;letter-spacing:-.02em}
.sumstrip .s.good .v{color:var(--acc)} .sumstrip .s.bad .v{color:var(--crash)} .sumstrip .s.warnv .v{color:var(--warn)}
table.tbl{width:100%;border-collapse:collapse;font-size:.82rem}
table.tbl th{font-family:var(--mono);font-size:.59rem;text-transform:uppercase;letter-spacing:.08em;color:var(--dim);text-align:left;padding:.55rem .7rem;border-bottom:1px solid var(--line)}
table.tbl td{padding:.55rem .7rem;border-bottom:1px solid #ffffff08}
table.tbl tr:hover td{background:#ffffff05}
.panel{background:linear-gradient(180deg,var(--panel),var(--panel-2));border:1px solid var(--line);border-radius:14px;padding:1.1rem 1.2rem}
/* an offline box card: darkened + muted (theme-safe via opacity); brightens on
   hover so its Reconnect button stays easy to read and click */
.panel.boxoff{opacity:.5;filter:grayscale(.5);border-style:dashed;transition:opacity .15s,filter .15s}
.panel.boxoff:hover{opacity:.92;filter:none}
.panel h3{margin:0 0 .85rem;font-size:.95rem;letter-spacing:-.01em;display:flex;align-items:center;gap:.5rem}
.panel h3 .sub{font-family:var(--mono);font-size:.62rem;color:var(--dim);font-weight:400;margin-left:auto}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:1rem}
.cols3{display:grid;grid-template-columns:repeat(3,1fr);gap:1rem}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(124px,1fr));gap:.7rem;margin:1rem 0}
.tile{background:linear-gradient(180deg,var(--panel),var(--panel-2));border:1px solid var(--line);border-radius:12px;padding:.7rem .85rem}
.tile .k{font-family:var(--mono);font-size:.57rem;text-transform:uppercase;letter-spacing:.08em;color:var(--dim)}
.tile .v{font-weight:800;font-size:1.2rem;margin-top:.15rem}
.tile .v small{font-size:.68rem;color:var(--dim);font-weight:600}
.chart{width:100%;height:120px;display:block}
.toggrow{display:flex;align-items:center;gap:.7rem;padding:.5rem 0;border-bottom:1px solid #ffffff08}
.toggrow:last-child{border-bottom:none}
.toggrow .tl{flex:1;font-size:.86rem}
.toggrow .td{font-family:var(--mono);font-size:.62rem;color:var(--dim)}
.feed{display:flex;flex-direction:column}
.ev{display:flex;gap:.8rem;padding:.62rem .2rem;border-bottom:1px solid #ffffff08}
.ev .when{font-family:var(--mono);font-size:.66rem;color:var(--dim);width:64px;flex:none;padding-top:.15rem}
.ev .edot{width:9px;height:9px;border-radius:50%;flex:none;margin-top:.4rem;background:var(--stop)}
.ev.ok .edot{background:var(--run)} .ev.warn .edot{background:var(--warn)}
.ev.crit .edot{background:var(--crash)} .ev.info .edot{background:#5aa9e6}
.ev .eb{flex:1;min-width:0}
.ev .eb .m{font-size:.85rem}
.ev .eb .tag{font-family:var(--mono);font-size:.61rem;color:var(--dim);margin-right:.4rem;border:1px solid var(--line);border-radius:5px;padding:.02rem .35rem}
.filters{display:flex;gap:.4rem;flex-wrap:wrap;margin:.7rem 0 .4rem}
.previewbanner{display:flex;align-items:center;gap:.6rem;border:1px dashed #5a3b1f;background:#ffb4540d;color:var(--warn);border-radius:10px;padding:.6rem .8rem;margin:.8rem 0;font-size:.82rem}
/* command palette (⌘K search) */
.palscrim{position:fixed;inset:0;background:#000a;backdrop-filter:blur(3px);display:none;z-index:40}
.palscrim.open{display:block}
.palbox{position:fixed;left:50%;top:13vh;transform:translateX(-50%);width:min(640px,94vw);background:linear-gradient(180deg,var(--panel),var(--panel-2));border:1px solid var(--line);border-radius:14px;box-shadow:0 24px 60px #000b;z-index:41;overflow:hidden}
.palbox input{width:100%;border:none;border-bottom:1px solid var(--line);background:#06090c;color:var(--txt);font-family:var(--sans);font-size:1rem;padding:.9rem 1rem;outline:none}
.palresults{max-height:52vh;overflow:auto;padding:.35rem}
.palitem{display:flex;align-items:center;gap:.6rem;padding:.55rem .7rem;border-radius:9px;cursor:pointer}
.palitem.sel{background:#3ddc9714}
.palitem .pic{width:1.2rem;text-align:center;flex:none}
.palitem .pl{flex:1;font-size:.88rem;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.palitem .pd{font-family:var(--mono);font-size:.66rem;color:var(--dim)}
.palitem .pk{font-family:var(--mono);font-size:.6rem;color:var(--dim);border:1px solid var(--line);border-radius:5px;padding:.05rem .35rem;white-space:nowrap}
.palhint{padding:.45rem .85rem;font-family:var(--mono);font-size:.62rem;color:#586675;border-top:1px solid var(--line);display:flex;gap:1rem}
</style>
<style>
/* guest access */
.guest-badge{display:inline-flex;align-items:center;gap:.3rem;font-size:.72rem;font-weight:700;color:var(--acc);
  border:1px solid var(--acc);border-radius:8px;padding:.2rem .5rem;background:color-mix(in srgb,var(--acc) 12%,transparent)}
body.guest .owner-only{display:none!important}
/* hide per-card controls above the guest's tier (server enforces regardless) */
body.guest-view .cap-operate,body.guest-view .cap-config,body.guest-operate .cap-config{display:none!important}
.shbots{display:flex;flex-direction:column;gap:.1rem;max-height:230px;overflow:auto;border:1px solid var(--line);border-radius:9px;padding:.3rem;background:#06090c}
.shbot{display:flex;align-items:center;gap:.5rem;padding:.32rem .45rem;border-radius:7px;color:var(--txt);font-weight:400;font-size:.82rem;cursor:pointer}
.shbot:hover{background:rgba(255,255,255,.05)}
.shbot>span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.shbot .botrole{flex:none}
.shrow{display:flex;align-items:center;gap:.6rem;border:1px solid var(--line);border-radius:8px;padding:.4rem .55rem}
.rrow{display:flex;flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400}
.shurl{border:1px solid var(--acc);border-radius:8px;padding:.5rem .6rem;background:color-mix(in srgb,var(--acc) 8%,transparent)}
/* public-sharing provider menu (dropdown + one card for the chosen provider) */
.pf{display:flex;flex-direction:column;gap:.25rem;color:var(--dim);font-size:.8rem}
.pf input{font-family:var(--mono);font-size:.78rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.4rem .5rem}
.pf select{font-family:var(--mono);font-size:.78rem;padding:.4rem .5rem}
.provcard{margin-top:.5rem;padding:.7rem .75rem;border:1px solid var(--line);border-radius:12px;background:var(--panel-2);display:flex;flex-direction:column;gap:.45rem}
.provcard .pblurb{color:var(--dim);font-size:.78rem;line-height:1.4}
.setuprow{display:flex;gap:.6rem;align-items:center;padding:.5rem .6rem;border:1px dashed var(--acc-dim);border-radius:10px;background:color-mix(in srgb,var(--acc) 6%,transparent)}
.provcfg{display:flex;flex-direction:column;gap:.4rem;padding:.6rem .65rem;border:1px dashed var(--line);border-radius:10px}
/* per-user permissions matrix */
.lcSub2{font-family:var(--mono);font-size:.62rem;text-transform:uppercase;letter-spacing:.08em;color:var(--acc);font-weight:700;margin-bottom:.2rem}
.permhdr{display:flex;gap:.5rem;align-items:center;font-family:var(--mono);font-size:.58rem;text-transform:uppercase;letter-spacing:.06em;color:var(--dim);padding:.1rem 0}
.permrow{display:flex;gap:.5rem;align-items:center;padding:.18rem .1rem;font-size:.82rem;border-bottom:1px solid #ffffff08}
.permcol{width:48px;text-align:center;flex:none}
.permcol input{width:auto}

/* ===================== Client theme (tab nav) — additive, scoped under body.tf-client ===================== */
:root{
  --faint:#5c6773; --u-blue:#7aa2f7; --u-violet:#c58eef; --u-rose:#ff9aa6; --u-cyan:#5fd8cf;
}
body.tf-client #abmNodeBar{display:none}
#clientHeader{flex-wrap:wrap;row-gap:.6rem}
.cl-brand{display:flex;align-items:center;gap:.6rem;font-weight:800;letter-spacing:-.02em;font-size:1.05rem;flex:none}
.cl-brand .dot{width:10px;height:10px;border-radius:50%;background:var(--acc);box-shadow:0 0 12px var(--acc)}
.cl-brand small{font-family:var(--mono);font-weight:400;color:var(--dim);font-size:.66rem;letter-spacing:0}

.boxswitch{position:relative;flex:none}
.boxswitch-btn{display:flex;align-items:center;gap:.35rem;font-family:var(--sans);font-weight:600;font-size:.76rem;
  color:var(--txt);background:var(--panel-2);border:1px solid var(--line);border-radius:8px;padding:.35rem .6rem;cursor:pointer}
.boxswitch-btn:hover{border-color:var(--acc-dim)}
.boxswitch-btn .car{color:var(--dim);font-size:.7rem}
.boxswitch-menu{position:absolute;top:calc(100% + 6px);left:0;min-width:200px;background:var(--panel);
  border:1px solid var(--line);border-radius:10px;box-shadow:0 12px 28px #00000060;padding:.35rem;z-index:40;display:none}
.boxswitch-menu.open{display:block}
.boxswitch-menu button{display:flex;align-items:center;gap:.5rem;width:100%;text-align:left;background:none;border:none;
  color:var(--txt);font-family:var(--sans);font-size:.78rem;padding:.42rem .55rem;border-radius:7px;cursor:pointer}
.boxswitch-menu button:hover{background:var(--panel-2)}
.boxswitch-menu button.cur{color:var(--acc)}
.boxswitch-menu button .bd{width:6px;height:6px;border-radius:50%;background:var(--acc);flex:none}
.boxswitch-menu button .bd.off{background:var(--dim)}
.boxswitch-menu .bx-off{color:var(--dim);font-size:.68rem}

.cl-tabs{display:flex;gap:1.3rem;flex:1;min-width:0;overflow-x:auto}
.viewtab{position:relative;font-weight:600;font-size:.83rem;color:var(--dim);padding:.5rem 0;cursor:pointer;
  white-space:nowrap;user-select:none}
.viewtab:hover{color:var(--txt)}
.viewtab.active{color:var(--txt)}
.viewtab.active::after{content:'';position:absolute;left:0;right:0;bottom:-1.05rem;height:2px;background:var(--acc);border-radius:2px 2px 0 0}
.viewtab .pip{margin-left:.35rem;background:#ffb45420;color:var(--warn);font-size:.66rem;font-weight:700;border-radius:5px;padding:0 .35rem}

.cl-overflow{position:relative;flex:none}
.cl-overflow-btn{font-family:var(--sans);font-weight:700;font-size:.85rem;color:var(--txt);background:var(--panel-2);
  border:1px solid var(--line);border-radius:8px;padding:.4rem .6rem;cursor:pointer}
.cl-overflow-menu{position:absolute;top:calc(100% + 6px);right:0;min-width:210px;background:var(--panel);
  border:1px solid var(--line);border-radius:10px;box-shadow:0 12px 28px #00000060;padding:.35rem;z-index:40;display:none}
.cl-overflow-menu.open{display:block}
.cl-overflow-menu button{display:block;width:100%;text-align:left;background:none;border:none;color:var(--txt);
  font-family:var(--sans);font-size:.8rem;font-weight:600;padding:.45rem .6rem;border-radius:7px;cursor:pointer}
.cl-overflow-menu button:hover{background:var(--panel-2)}
.cl-overflow-menu button.danger{color:var(--crash)}
.cl-overflow-menu hr{border:none;border-top:1px solid var(--line);margin:.3rem 0}

/* ---- Client console styles: threaded / feed / deck, layered over the same real log data ---- */
.log.style-thread,.log.style-feed,.log.style-deck{white-space:normal;font-family:var(--sans)}
.logStyleHint{font-size:.7rem;color:var(--dim);margin-bottom:.4rem}
.logStyleHint a{color:var(--acc);cursor:pointer;text-decoration:none;border-bottom:1px dotted var(--acc-dim)}

.a-row{display:flex;align-items:baseline;gap:.7rem;padding:.3rem .2rem;border-left:2px solid transparent;
  font-family:var(--mono);font-size:.78rem;line-height:1.65}
.a-row:hover{background:var(--panel-2)}
.a-row[data-k="sys"]{border-color:var(--acc-dim)}
.a-row[data-k="warn"]{border-color:var(--warn)}
.a-row[data-k="err"]{border-color:var(--crash)}
.a-row .t{color:var(--faint);font-size:.7rem;flex:none;width:4.4em;font-variant-numeric:tabular-nums}
.a-row .tag{flex:none;font-size:.6rem;letter-spacing:.06em;text-transform:uppercase;font-weight:700;
  padding:.05rem .38rem;border-radius:4px;width:3.6em;text-align:center}
.a-row[data-k="sys"] .tag{color:var(--acc);background:#3ddc9714}
.a-row[data-k="chat"] .tag{color:var(--u-cyan);background:#5fd8cf14}
.a-row[data-k="warn"] .tag{color:var(--warn);background:#ffb45418}
.a-row[data-k="err"] .tag{color:var(--crash);background:#ff5d5d18}
.a-row .m{color:#b9c7d2;min-width:0;word-break:break-word}
.a-row .m b.u1{color:var(--u-blue)} .a-row .m b.u2{color:var(--u-violet)} .a-row .m b.u3{color:var(--u-rose)}

.b-group{display:flex;gap:.65rem;padding:.4rem .2rem}
.b-glyph{flex:none;width:26px;height:26px;border-radius:50%;display:flex;align-items:center;justify-content:center;
  font-size:.72rem;font-weight:700;background:var(--panel-2)}
.b-glyph.sys{background:#3ddc9718;color:var(--acc)} .b-glyph.warn{background:#ffb45420;color:var(--warn)}
.b-glyph.err{background:#ff5d5d20;color:var(--crash)} .b-glyph.chat{background:var(--panel-2);color:var(--txt)}
.b-body{min-width:0}
.b-head{display:flex;align-items:baseline;gap:.5rem}
.b-name{font-weight:700;font-size:.82rem}
.b-name.sys{color:var(--acc)} .b-name.warn{color:var(--warn)} .b-name.err{color:var(--crash)}
.b-name.u1{color:var(--u-blue)} .b-name.u2{color:var(--u-violet)} .b-name.u3{color:var(--u-rose)}
.b-time{font-family:var(--mono);font-size:.66rem;color:var(--faint)}
.b-line{font-size:.82rem;color:#c7d2db;line-height:1.6;word-break:break-word}
.b-time-inline{font-family:var(--mono);font-size:.62rem;color:var(--faint);margin-right:.5rem}

.c-row{display:grid;grid-template-columns:8px 4.2em 3.6em 1fr;align-items:baseline;gap:.55rem;padding:.34rem .5rem;border-radius:7px}
.c-row .sq{width:7px;height:7px;border-radius:2px;align-self:center}
.c-row[data-k="sys"] .sq{background:var(--acc)} .c-row[data-k="chat"] .sq{background:var(--u-cyan)}
.c-row[data-k="warn"] .sq{background:var(--warn)} .c-row[data-k="err"] .sq{background:var(--crash)}
.c-row.wash-warn{background:#ffb45410} .c-row.wash-err{background:#ff5d5d14}
.c-row .t{font-family:var(--mono);font-size:.64rem;color:var(--faint);font-variant-numeric:tabular-nums}
.c-row .lbl{font-family:var(--sans);font-weight:700;font-size:.64rem;letter-spacing:.04em;text-transform:uppercase;color:var(--dim)}
.c-row[data-k="sys"] .lbl{color:var(--acc-dim)}
.c-row .m{font-size:.81rem;color:#c7d2db;min-width:0;word-break:break-word}
.c-row .m b.u1{color:var(--u-blue)} .c-row .m b.u2{color:var(--u-violet)} .c-row .m b.u3{color:var(--u-rose)}

/* ---- Appearance tab: Graphite/Client theme cards ---- */
.themecards{display:grid;grid-template-columns:1fr 1fr;gap:.7rem;margin-bottom:1rem}
.themecard{border:1px solid var(--line);border-radius:12px;padding:.7rem;cursor:pointer;background:var(--panel-2)}
.themecard:hover{border-color:var(--acc-dim)}
.themecard.sel{border-color:var(--acc);box-shadow:0 0 0 1px var(--acc) inset}
.themecard .thc-head{display:flex;align-items:center;justify-content:space-between;margin-top:.5rem}
.themecard .thc-name{font-weight:700;font-size:.88rem}
.themecard .thc-radio{width:15px;height:15px;border-radius:50%;border:1px solid var(--line);position:relative}
.themecard.sel .thc-radio{border-color:var(--acc)}
.themecard.sel .thc-radio::after{content:'';position:absolute;inset:2.5px;border-radius:50%;background:var(--acc)}
.themecard .thc-desc{font-size:.72rem;color:var(--dim);margin-top:.3rem;line-height:1.5}
.themecard .thumb{height:56px;border-radius:8px;background:var(--bg);border:1px solid var(--line);display:flex;overflow:hidden}
.themecard .thumb.tabs-thumb{flex-direction:column}
.themecard .thumb .side{width:20px;background:var(--panel);display:flex;flex-direction:column;gap:3px;padding:5px 3px}
.themecard .thumb .side i{height:4px;border-radius:2px;background:var(--line)}
.themecard .thumb .top{height:12px;background:var(--panel);display:flex;gap:3px;align-items:center;padding:0 5px}
.themecard .thumb .top i{width:14px;height:3px;border-radius:2px;background:var(--acc-dim)}
.themecard .thumb .rows{flex:1;padding:6px;display:flex;flex-direction:column;gap:4px;justify-content:center}
.themecard .thumb .rows i{height:5px;border-radius:2px;background:var(--line)}

.stylecards{display:grid;grid-template-columns:1fr;gap:.5rem;margin-bottom:.9rem}
.stylecard{border:1px solid var(--line);border-radius:10px;padding:.55rem .65rem;cursor:pointer;background:var(--panel-2)}
.stylecard:hover{border-color:var(--acc-dim)}
.stylecard.sel{border-color:var(--acc)}
.stylecard .sc-head{display:flex;align-items:center;justify-content:space-between}
.stylecard .sc-name{font-weight:700;font-size:.82rem}
.stylecard.sel .sc-name{color:var(--acc)}
.stylecard .sc-radio{width:13px;height:13px;border-radius:50%;border:1px solid var(--line);position:relative}
.stylecard.sel .sc-radio{border-color:var(--acc)}
.stylecard.sel .sc-radio::after{content:'';position:absolute;inset:2px;border-radius:50%;background:var(--acc)}
.stylecard .sc-preview{margin-top:.4rem;background:var(--bg);border:1px solid var(--line);border-radius:7px;padding:.3rem .2rem;pointer-events:none}
.stylecard .sc-preview .a-row,.stylecard .sc-preview .c-row{font-size:.68rem;padding:.2rem .3rem}
.stylecard .sc-preview .b-group{padding:.25rem .3rem}
</style>
</head>
<body>
<div class="app" id="app"><aside class="side" id="sidebar" style="display:none"></aside><div class="content" id="content">
<header id="classicHeader">
  <div class="brand"><span class="dot"></span>Aquarius Bot Manager <small class="ver">v__ABM_VERSION__</small> <small id="clock"></small></div>
  <div class="bulk">
    <button onclick="manualRefresh(this)" title="Refresh now">🔄 Refresh</button>
    <span id="guestBadge" class="guest-badge" style="display:none"></span>
    <button class="owner-only" onclick="openSettings()">⚙ Settings</button>
    <button class="owner-only" onclick="openConnection()">🔗 Connect</button>
    <button class="owner-only" onclick="openBoxes()">🖥 Boxes</button>
    <button class="owner-only" onclick="openFiles()">📁 Files</button>
    <button class="owner-only" onclick="openProxies()">🌐 Proxies</button>
    <button class="owner-only" onclick="openShares()">👥 Share</button>
    <button class="owner-only" onclick="openUsers()">👤 Users</button>
    <button class="owner-only" onclick="openScan()">⟲ Scan existing</button>
    <button class="go owner-only" onclick="openDeploy()">➕ Add Bot</button>
    <button class="go owner-only" onclick="bulk('start')">▶ Start all</button>
    <button class="warn owner-only" onclick="bulk('restart')">⟳ Restart all</button>
    <button class="danger owner-only" onclick="bulk('stop')">■ Stop all</button>
    <button class="danger" onclick="location.href='/logout'">⎋ Log out</button>
  </div>
</header>
<div class="topbar" id="slimTop" style="display:none"></div>
<header id="clientHeader" style="display:none"></header>
<main>
  <div id="viewDashboard">
    <div class="meta" id="meta"><span id="metaText">loading…</span> <span id="syncState" class="hint" style="opacity:.6"></span></div>
    <div class="hoststrip" id="hostStrip"></div>
    <div class="grid" id="grid"></div>
  </div>
  <div id="viewFleet" style="display:none"></div>
  <div id="viewActivity" style="display:none"></div>
  <div id="viewTelemetry" style="display:none"></div>
  <div id="viewAutomation" style="display:none"></div>
  <div id="viewNotifications" style="display:none"></div>
</main>
</div></div>

<div class="scrim" id="shareScrim" onclick="closeShares(event)">
  <div class="modal" style="width:min(640px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead">👥 Share access</div>
    <div class="hint" style="margin:-.3rem 0 .6rem">Create a link that lets someone operate only the bots you choose, at a capability tier. <b>The link is the credential</b> — anyone with it has access until it expires or you revoke it.</div>
    <div class="modcard open" id="shTunCard">
      <div class="mhd"><span class="mtitle">Public sharing</span></div>
      <div class="mbody" style="gap:.5rem">
        <div class="hint">Your dashboard is private (localhost / SSH-tunnel) by default, so a link only works for people who can already reach it. Pick a way to give it a public HTTPS address that anyone can open — from a one-click Cloudflare quick tunnel (no account or domain) to your own domain.</div>
        <div id="shTunBody"><div class="hint">…</div></div>
      </div>
    </div>
    <div class="modcard open">
      <div class="mhd"><span class="mtitle">New link</span></div>
      <div class="mbody" style="gap:.6rem">
        <label style="color:var(--dim)">Label <input id="shLabel" placeholder="Friend's bots" maxlength="80"></label>
        <label class="rrow"><input type="checkbox" id="shAll" style="width:auto" onchange="shToggleAll()"> All my local bots (current + future)</label>
        <div id="shBotsWrap"><div style="color:var(--dim);font-size:.8rem;margin-bottom:.25rem">Bots</div><div id="shBots" class="shbots"><span class="hint">loading…</span></div></div>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.82rem">
          <span class="hint">Capability</span>
          <label class="rrow"><input type="radio" name="shcap" value="view" checked style="width:auto"> View</label>
          <label class="rrow"><input type="radio" name="shcap" value="operate" style="width:auto"> Operate</label>
          <label class="rrow"><input type="radio" name="shcap" value="config" style="width:auto"> Config</label>
          <span class="hint" style="flex-basis:100%;margin:.1rem 0 0">View = read-only · Operate = + start/stop/commands · Config = + edit settings. Delete/rename/deploy stay owner-only.</span>
        </div>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.82rem">
          <span class="hint">Expires</span>
          <select id="shTtl" style="width:auto"><option value="1">1 day</option><option value="7" selected>7 days</option><option value="30">30 days</option><option value="">Never</option></select>
        </div>
        <div class="mbar"><span class="msg" id="shMsg" style="color:var(--dim);flex:1"></span>
          <button class="go" onclick="createShare(this)">Create link</button></div>
        <div id="shResult" style="display:none"></div>
      </div>
    </div>
    <div class="modcard open" style="margin-top:.4rem">
      <div class="mhd"><span class="mtitle">Existing links</span></div>
      <div class="mbody">
        <div id="shList" style="display:flex;flex-direction:column;gap:.3rem;font-size:.82rem"><span class="hint">No links yet.</span></div>
        <div class="mbar"><span style="flex:1"></span><button class="danger" onclick="revokeAllShares(this)">Revoke all links</button></div>
      </div>
    </div>
    <div class="modcard" id="shAuditCard" style="margin-top:.4rem">
      <div class="mhd" onclick="document.getElementById('shAuditCard').classList.toggle('open')"><span class="caret">▶</span><span class="mtitle">Recent guest activity</span></div>
      <div class="mbody"><div id="shAudit" style="display:flex;flex-direction:column;gap:.2rem;font-size:.76rem;font-family:var(--mono);max-height:200px;overflow:auto"><span class="hint">No guest actions recorded.</span></div></div>
    </div>
  </div>
</div>
<div class="scrim" id="usersScrim" onclick="closeUsers(event)">
  <div class="modal" style="width:min(640px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead">👤 Users &amp; access</div>
    <div class="hint" style="margin:-.3rem 0 .6rem">Give people their own login with a role and a set of bots. Roles: <b>View</b> (read-only) · <b>Operate</b> (+ start/stop/commands) · <b>Config</b> (+ edit settings) · <b>Admin</b> (full control, like a second owner). Your owner account is separate and always full-access.</div>
    <div class="modcard open">
      <div class="mhd"><span class="mtitle">Add a user</span></div>
      <div class="mbody" style="gap:.55rem">
        <label style="color:var(--dim)">Username <input id="usrName" placeholder="alice" maxlength="32" autocomplete="off"></label>
        <label style="color:var(--dim)">Password <input id="usrPass" type="password" placeholder="at least 6 characters" autocomplete="new-password"></label>
        <div id="usrRole_add"></div>
        <div id="usrScope_add"></div>
        <div class="mbar"><span class="msg" id="usrMsg" style="flex:1;color:var(--dim)"></span><button class="go" onclick="addUser(this)">Add user</button></div>
      </div>
    </div>
    <div class="modcard open">
      <div class="mhd"><span class="mtitle">Invite link</span></div>
      <div class="mbody" style="gap:.55rem">
        <div class="hint">Generate a one-time link with a preset role + bots. They open it, pick their own password, and they're in — no password handoff.</div>
        <label style="color:var(--dim)">Preset username <span class="hint">(optional — blank lets them choose)</span><input id="invName" placeholder="(optional)" maxlength="32" autocomplete="off"></label>
        <div id="usrRole_inv"></div>
        <div id="usrScope_inv"></div>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.82rem">
          <span class="hint">Expires</span>
          <select id="invTtl" style="width:auto"><option value="1">1 day</option><option value="7" selected>7 days</option><option value="30">30 days</option><option value="">Never</option></select>
        </div>
        <div class="mbar"><span class="msg" id="invMsg" style="flex:1;color:var(--dim)"></span><button onclick="createInvite(this)">Create invite link</button></div>
        <div id="invResult" style="display:none"></div>
      </div>
    </div>
    <div class="modcard open" style="margin-top:.4rem">
      <div class="mhd"><span class="mtitle">People</span></div>
      <div class="mbody"><div id="usrList" style="display:flex;flex-direction:column;gap:.4rem;font-size:.82rem"><span class="hint">No users yet.</span></div></div>
    </div>
    <div class="modcard" id="invListCard" style="margin-top:.4rem">
      <div class="mhd" onclick="document.getElementById('invListCard').classList.toggle('open')"><span class="caret">▶</span><span class="mtitle">Pending invites</span></div>
      <div class="mbody"><div id="invList" style="display:flex;flex-direction:column;gap:.3rem;font-size:.8rem"><span class="hint">None.</span></div></div>
    </div>
  </div>
</div>
<div class="scrim" id="eaScrim" onclick="closeEditAccess(event)">
  <div class="modal" style="width:min(560px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead" id="eaTitle">Edit access</div>
    <div class="hint" style="margin:-.3rem 0 .6rem">Change which bots this user can reach and their role on each. Admin = full control (a second owner); otherwise pick bots and set a role per bot.</div>
    <div id="eaRole"></div>
    <div id="eaScope"></div>
    <div class="mbar" style="margin-top:.6rem"><span class="msg" id="eaMsg" style="flex:1;color:var(--dim)"></span><button class="go" onclick="saveEditAccess(this)">Save access</button></div>
  </div>
</div>
<div class="scrim" id="permsScrim" onclick="closePerms(event)">
  <div class="modal" style="width:min(620px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead" id="permsTitle">Permissions</div>
    <div class="hint" id="permsNote" style="margin:-.3rem 0 .6rem"></div>
    <div id="permsBody"></div>
    <div class="mbar" style="margin-top:.6rem"><span class="msg" id="permsMsg" style="flex:1;color:var(--dim)"></span>
      <button onclick="resetPerms()">Reset to role default</button>
      <button class="go" onclick="savePerms()">Save permissions</button></div>
  </div>
</div>
<div class="scrim" id="connScrim" onclick="closeConnection(event)">
  <div class="modal" style="width:min(560px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead" id="connHead">Connect / Reconnect</div>
    <div id="connForUser" style="display:none;font-size:.82rem;background:#3ddc970d;border:1px solid var(--acc-dim,#1f7a55);border-radius:9px;padding:.5rem .7rem;margin:-.1rem 0 .5rem"></div>
    <div class="hint" style="margin:-.3rem 0 .6rem">Your bots and this dashboard run on the VPS and keep going if you close the browser, restart your PC, or drop offline. To get back in, just reopen the bookmark below — re-logging in only if your session has expired.</div>

    <label style="color:var(--dim);font-size:.8rem">Bookmark this dashboard
      <div style="display:flex;gap:.4rem;margin-top:.25rem">
        <input id="connUrl" readonly style="flex:1;font-family:var(--mono);font-size:.78rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.4rem .5rem">
        <button onclick="copyText($('connUrl').value,this)">Copy</button>
      </div>
    </label>

    <div id="connTunnel" style="display:none">
      <div class="hint" style="margin:.9rem 0 .3rem">You're on a private (localhost) connection — that means an SSH tunnel. After a PC restart you re-open the tunnel first, then the bookmark. Make it one double-click:</div>
      <label style="color:var(--dim);font-size:.8rem">VPS IP / host
        <input id="connIp" oninput="renderConn()" style="width:100%;margin-top:.25rem;font-family:var(--mono);font-size:.78rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.4rem .5rem"></label>
      <label style="color:var(--dim);font-size:.8rem;margin-top:.5rem;display:block">Tunnel command
        <div style="display:flex;gap:.4rem;margin-top:.25rem">
          <input id="connSsh" readonly style="flex:1;font-family:var(--mono);font-size:.74rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.4rem .5rem">
          <button onclick="copyText($('connSsh').value,this)">Copy</button>
        </div></label>
      <div class="hint" style="margin:.9rem 0 .35rem">Or download a one-click reconnect shortcut (opens the tunnel + this dashboard):</div>
      <div style="display:flex;gap:.5rem;flex-wrap:wrap">
        <button onclick="dlReconnect('windows')">⬇ Windows (.bat)</button>
        <button onclick="dlReconnect('mac')">⬇ macOS (.command)</button>
        <button onclick="dlReconnect('linux')">⬇ Linux (.sh)</button>
      </div>
      <div class="hint" style="margin-top:.4rem;opacity:.75">Save it on your PC; double-click to reconnect. (macOS/Linux: <code>chmod +x</code> it first.)</div>
      <div id="connMulti" style="display:none">
        <div class="hint" style="margin:.9rem 0 .35rem">Or a launcher that tunnels into <b>every box</b> (controller + nodes) on its own port — a direct-access fallback for when the controller is down:</div>
        <div style="display:flex;gap:.5rem;flex-wrap:wrap">
          <button onclick="dlMulti('windows')">⬇ All boxes (.bat)</button>
          <button onclick="dlMulti('mac')">⬇ All boxes (.command)</button>
          <button onclick="dlMulti('linux')">⬇ All boxes (.sh)</button>
        </div>
      </div>
    </div>

    <div id="connDirect" style="display:none">
      <div class="hint" style="margin:.9rem 0 0">You're connecting directly over the network — just bookmark the URL above. Reconnecting after a PC restart or dropout is one step: open the bookmark, then log in.</div>
    </div>

    <div class="mbar" style="margin-top:1rem"><span class="msg" id="connMsg" style="color:var(--dim);flex:1"></span>
      <button onclick="closeConnection()">Close</button></div>
  </div>
</div>

<div class="scrim" id="boxScrim" onclick="closeBoxes(event)">
  <div class="modal" style="width:min(640px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead">Boxes — your VPS fleet</div>
    <div class="hint" style="margin:-.3rem 0 .6rem">Connect other boxes running the manager. The controller opens an SSH tunnel to each one (they stay private — never exposed to the internet) so you can view and control them from here. Click <b>Open</b> on any box to drive its full dashboard in this tab.</div>

    <div id="boxBulk" style="display:none;gap:.4rem;flex-wrap:wrap;align-items:center;margin-bottom:.6rem">
      <button class="go" onclick="fleetAction('start',this)">▶ Start all</button>
      <button class="warn" onclick="fleetAction('restart',this)">⟳ Restart all</button>
      <button class="danger" onclick="fleetAction('stop',this)">■ Stop all</button>
      <button onclick="fleetUpdate(this)">🔄 Update all nodes</button>
      <span class="msg" id="boxBulkMsg" style="color:var(--dim);flex:1"></span>
    </div>

    <div id="boxList" style="display:flex;flex-direction:column;gap:.4rem;margin-bottom:.8rem"><span class="hint">loading…</span></div>

    <div class="modcard open" id="boxAddCard">
      <div class="mhd" onclick="document.getElementById('boxAddCard').classList.toggle('open')">
        <span class="caret">▶</span><span class="mtitle">Connect a box</span>
      </div>
      <div class="mbody" style="gap:.7rem">
        <div style="display:flex;gap:1rem;font-size:.82rem;flex-wrap:wrap">
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="boxmode" value="ssh" checked onchange="boxMode()" style="width:auto"> SSH box</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="boxmode" value="do" onchange="boxMode()" style="width:auto"> DigitalOcean</label>
        </div>

        <div id="boxSsh" style="display:flex;flex-direction:column;gap:.6rem">
          <label>Name <input id="boxName" placeholder="my-second-box"></label>
          <label>SSH target <input id="boxTarget" placeholder="ubuntu@15.204.210.247"></label>
          <div class="hint" style="margin-top:-.2rem">Just <code>user@host</code> — the controller uses its own SSH key. Add <code>:port</code> if SSH isn't on 22.</div>
          <div class="modcard" id="boxAdvCard">
            <div class="mhd" onclick="document.getElementById('boxAdvCard').classList.toggle('open')"><span class="caret">▶</span><span class="mtitle">Advanced (optional)</span></div>
            <div class="mbody" style="gap:.55rem">
              <label>SSH key path <span class="hint" style="font-weight:400">on the controller, if not the default</span><input id="boxKey" placeholder="~/.ssh/id_ed25519"></label>
              <label>Node manager port <input id="boxRemotePort" placeholder="8765"></label>
              <div class="hint">If that box's dashboard has a login, give its username/password so the controller can proxy into it:</div>
              <div style="display:flex;gap:.5rem">
                <input id="boxBasicUser" placeholder="node username">
                <input id="boxBasicPass" type="password" placeholder="node password">
              </div>
            </div>
          </div>
        </div>

        <div id="boxDo" style="display:none;flex-direction:column;gap:.6rem">
          <div id="doTokenBox">
            <label>DigitalOcean API token <span class="hint" style="font-weight:400">stored on the controller, obfuscated</span>
              <input id="doToken" type="password" placeholder="dop_v1_…"></label>
            <div class="mbar" style="margin-top:.4rem"><span class="msg" id="doTokenMsg" style="color:var(--dim);flex:1"></span>
              <button class="go" onclick="saveDoToken(this)">Save token</button></div>
          </div>
          <div id="doMain" style="display:none;flex-direction:column;gap:.7rem">
            <div class="modcard open" id="doProvCard">
              <div class="mhd" onclick="document.getElementById('doProvCard').classList.toggle('open')"><span class="caret">▶</span><span class="mtitle">Spin up a new droplet</span></div>
              <div class="mbody" style="gap:.55rem">
                <label>Name <input id="doNewName" placeholder="aquarius-node-3"></label>
                <div style="display:flex;gap:.5rem;flex-wrap:wrap">
                  <label style="flex:1;min-width:160px">Region <select id="doRegion" style="width:100%"></select></label>
                  <label style="flex:1;min-width:160px">Size <select id="doSize" style="width:100%"></select></label>
                </div>
                <div class="hint">Installs the manager in lightweight node mode and registers it automatically. 1GB is plenty for the manager + one capped bot.</div>
                <div class="mbar"><span class="msg" id="doProvMsg" style="color:var(--dim);flex:1"></span>
                  <button class="go" onclick="doProvision(this)">Create droplet</button></div>
                <pre id="doProvLog" class="log" style="display:none;min-height:60px;max-height:26vh"></pre>
              </div>
            </div>
            <div class="modcard" id="doConnCard">
              <div class="mhd" onclick="document.getElementById('doConnCard').classList.toggle('open')"><span class="caret">▶</span><span class="mtitle">Connect an existing droplet</span></div>
              <div class="mbody" style="gap:.5rem">
                <div class="hint">The droplet must already trust an SSH key the controller holds.</div>
                <div id="doDropletList" style="display:flex;flex-direction:column;gap:.3rem;font-size:.8rem"><span class="hint">loading droplets…</span></div>
                <div class="mbar"><span class="msg" id="doConnMsg" style="color:var(--dim);flex:1"></span>
                  <button onclick="loadDo(true)">Refresh</button>
                  <button onclick="forgetDoToken(this)">Change token</button></div>
              </div>
            </div>
          </div>
        </div>

        <div class="mbar" id="boxSshBar"><span class="msg" id="boxMsg" style="color:var(--dim);flex:1"></span>
          <button class="go" id="boxAddBtn" onclick="addBox(this)">Connect</button></div>
      </div>
    </div>

    <div class="mbar" style="margin-top:1rem"><span style="flex:1"></span><button onclick="closeBoxes()">Close</button></div>
  </div>
</div>

<div class="scrim" id="proxScrim" onclick="closeProxies(event)">
  <div class="modal" style="width:min(680px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead">Proxies</div>
    <div class="hint" style="margin:-.3rem 0 .5rem">Instances with a proxy field (client.connection.proxy). Set host/port and optional user/password — edits write to config.json — restart to apply (use ⟳ to save &amp; restart). Clearing the user field removes the saved credentials.</div>

    <div class="modcard open" id="healthCard" style="margin-bottom:.4rem">
      <div class="mhd" onclick="document.getElementById('healthCard').classList.toggle('open')">
        <span class="caret">▶</span><span class="mtitle">Proxy health &amp; auto-fix</span>
      </div>
      <div class="mbody" style="gap:.6rem">
        <div class="hint">Scans each running bot's console for proxy errors (dead / removed IPs). Re-import fresh IPs from Webshare and reassign to the broken bots in one click. Tune the detection patterns in Settings → Monitoring if your proxies word errors differently.</div>
        <div id="healthList" style="display:flex;flex-direction:column;gap:.25rem;font-size:.78rem"><span class="hint">Click Scan to check bot consoles.</span></div>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.8rem">
          <span class="hint">Fix scope</span>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="fixscope" value="errored" checked style="width:auto"> Errored only</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="fixscope" value="selected" style="width:auto"> Selected</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="fixscope" value="all" style="width:auto"> All</label>
        </div>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.8rem">
          <span class="hint">Assign</span>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400" title="Free IPs no other bot holds, the best measured route to 2b2t first (Route ping card below)"><input type="radio" name="fixmode" value="best" checked style="width:auto"> Best ping</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="fixmode" value="random" style="width:auto"> Random</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="fixmode" value="roundrobin" style="width:auto"> Round-robin</label>
          <span class="hint" style="flex-basis:100%;margin:0">Re-import uses the Webshare token + auth below (saved token reused if the field is blank). Restarts the fixed bots so the new IP takes effect.</span>
        </div>
        <div class="mbar"><span class="msg" id="healthMsg" style="color:var(--dim);flex:1"></span>
          <button onclick="scanHealth(this)">Scan</button>
          <button class="go" onclick="autoFix(this)">Re-import &amp; fix (Webshare)</button></div>
      </div>
    </div>

    <div class="modcard open" id="fixerCard" style="margin-bottom:.4rem">
      <div class="mhd" onclick="document.getElementById('fixerCard').classList.toggle('open')">
        <span class="caret">▶</span><span class="mtitle">Live proxy fixer</span>
        <span class="hint" id="fixerBadge" style="margin-left:auto"></span>
      </div>
      <div class="mbody" style="gap:.6rem">
        <div class="hint">Watches for dead proxy IPs on its own and swaps in a healthy one from the same Webshare plan type — or from any of your plans, with the one-pool option below (never one another bot already holds), then restarts the bot. Cheap by design: a free console check every few minutes, and one small Webshare list request about once an hour — or sooner, but never more than every 10 minutes, when a bot actually reports a proxy error.</div>
        <label style="flex-direction:row;align-items:center;gap:.5rem;color:var(--txt);font-weight:600"><input type="checkbox" id="fixerOn" style="width:auto" onchange="fixerToggle(this)"> Fix dead proxies automatically</label>
        <label style="flex-direction:row;align-items:center;gap:.5rem;color:var(--txt);font-weight:400" title="Off: a bot always gets an IP of its own plan type. On: every active Webshare plan is one pool and the best free IP wins, Datacenter or Static Residential — here and in every other place ABM hands out a proxy."><input type="checkbox" id="fixerMix" style="width:auto" onchange="fixerSet(this,'mix_plans')"> Use every Webshare plan as one pool (best IP wins, any plan type)</label>
        <div id="fixerInfo" class="hint" style="line-height:1.55"></div>
        <div id="fixerHist" style="display:flex;flex-direction:column;gap:.2rem;font-size:.76rem"></div>
        <label style="flex-direction:row;align-items:center;gap:.5rem;color:var(--txt);font-weight:600;margin-top:.4rem"><input type="checkbox" id="prioOn" style="width:auto" onchange="prioToggle(this)"> 2b2t proxy policy: prio direct, everyone else on a proxy</label>
        <div id="prioInfo" class="hint" style="line-height:1.55"></div>
        <div class="mbar"><span class="msg" id="fixerMsg" style="color:var(--dim);flex:1"></span>
          <button onclick="fixerRun(this,true)">Check now (dry run)</button>
          <button class="go" onclick="fixerRun(this,false)">Check &amp; fix now</button></div>
      </div>
    </div>

    <div class="modcard open" id="rankCard" style="margin-bottom:.4rem">
      <div class="mhd" onclick="document.getElementById('rankCard').classList.toggle('open')">
        <span class="caret">▶</span><span class="mtitle">Route ping to 2b2t</span>
        <span class="hint" id="rankBadge" style="margin-left:auto"></span>
      </div>
      <div class="mbody" style="gap:.6rem">
        <div class="hint">Measures every proxy's real route to 2b2t — a server-list ping sent through the proxy, so it sees the ping and whether it gets through at all — and your direct line the same way. Then: the fastest reliable free proxy is always handed out first. A bot's IP is only changed when the IP is the problem and the bot has nothing to lose: before a start if its proxy is failing, or (if allowed below) right after it got dropped through its proxy again, at most once per queue session. Never while it is in a queue or in game, and never just for a better ping. All proxies are checked every few hours, the ones in use every 15 minutes (about 13 KB each).</div>
        <label style="flex-direction:row;align-items:center;gap:.5rem;color:var(--txt);font-weight:600"><input type="checkbox" id="rankOn" style="width:auto" onchange="rankToggle(this,'enabled')"> Rank proxies by route ping &amp; reliability</label>
        <label style="flex-direction:row;align-items:center;gap:.5rem;color:var(--txt);font-weight:600"><input type="checkbox" id="rankMove" style="width:auto" onchange="rankToggle(this,'auto_move')"> <span>Give a running bot a new proxy when it keeps getting dropped or can't connect <span class="hint" id="rankMoveHint" style="font-weight:400"></span></span></label>
        <div id="rankInfo" class="hint" style="line-height:1.55"></div>
        <div id="rankBots" class="rgrid" style="font-size:.76rem"></div>
        <div id="rankMoves" style="display:flex;flex-direction:column;gap:.2rem;font-size:.76rem"></div>
        <div class="mbar"><span class="msg" id="rankMsg" style="color:var(--dim);flex:1"></span>
          <button onclick="rankRun(this,'quick')" title="the proxies bots use now, the best free ones, and your direct line">Re-check bots now</button>
          <button class="go" onclick="rankRun(this,'full')" title="every proxy on the account (about half a minute)">Re-check all proxies</button></div>
      </div>
    </div>

    <div class="modcard" id="bulkCard" style="margin-bottom:.4rem">
      <div class="mhd" onclick="document.getElementById('bulkCard').classList.toggle('open')">
        <span class="caret">▶</span><span class="mtitle">Bulk assign / rotate</span>
      </div>
      <div class="mbody" style="gap:.6rem">
        <label style="color:var(--dim)">Proxy list <span class="hint">one host:port per line</span>
          <textarea id="bulkList" spellcheck="false" placeholder="1.2.3.4:1080&#10;5.6.7.8:1080" style="min-height:84px;font-size:.76rem"></textarea></label>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.8rem">
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="bulkmode" value="roundrobin" checked style="width:auto"> Round-robin</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="bulkmode" value="random" style="width:auto"> Random</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400" title="Each bot gets a distinct IP no other bot holds — never doubles up"><input type="radio" name="bulkmode" value="random_unique" style="width:auto"> Random · unique IP</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400" title="Distinct IPs no other bot holds, the best measured route to 2b2t first"><input type="radio" name="bulkmode" value="best" style="width:auto"> Best ping · unique IP</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="bulkmode" value="same" style="width:auto"> Same to all</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400;margin-left:auto"><input type="checkbox" id="bulkRestart" style="width:auto"> Restart after</label>
        </div>
        <div class="hint"><b>Random · unique IP</b> gives every selected bot a fresh IP from the pool that no other bot is using — an IP can never land on two bots. If the free pool is smaller than the bot count, the extras are skipped (never doubled). The pool is remembered between visits.</div>
        <div class="hint">Targets <span id="bulkCount"></span></div>
        <div id="bulkTargets" style="display:flex;gap:.4rem;flex-wrap:wrap"></div>
        <div class="mbar"><span class="msg" id="bulkMsg" style="color:var(--dim);flex:1"></span>
          <button onclick="bulkSelectAll(true)">All</button>
          <button onclick="bulkSelectAll(false)">None</button>
          <button onclick="bulkSelectErrored(this)" title="select only bots with proxy errors">Errored</button>
          <button onclick="randomizeUnique(this)" title="Give every selected bot a fresh, unique IP from the pool">🎲 Randomize unique</button>
          <button class="go" onclick="applyBulkProxies(this)">Apply</button></div>
      </div>
    </div>

    <div class="modcard" id="wsPlanCard" style="margin-bottom:.4rem">
      <div class="mhd" onclick="document.getElementById('wsPlanCard').classList.toggle('open')">
        <span class="caret">▶</span><span class="mtitle">Plan type</span>
      </div>
      <div class="mbody" style="gap:.6rem">
        <div class="hint">Webshare accounts can hold more than one plan at once — commonly a large shared <b>Datacenter</b> pool plus a smaller <b>Static Residential</b> one. A bare proxy fetch silently returns the datacenter pool with no warning, and datacenter-range IPs are exactly what anti-bot systems on game servers flag. Pick which plan to pull from before importing.</div>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.8rem">
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="wsplantype" value="isp" checked style="width:auto" onchange="wsPlanTypeChanged()"> Static Residential</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="wsplantype" value="default" style="width:auto" onchange="wsPlanTypeChanged()"> Datacenter</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="wsplantype" value="custom" style="width:auto" onchange="wsPlanTypeChanged()"> Custom plan ID</label>
        </div>
        <div id="wsPlanCustomWrap" style="display:none">
          <label style="color:var(--dim)">Plan ID
            <input id="wsPlanCustomId" placeholder="e.g. 12220387" style="width:10rem;font-family:var(--mono);font-size:.76rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.4rem .5rem"></label>
        </div>
        <div class="mbar"><span class="msg" id="wsPlanMsg" style="color:var(--dim);flex:1"></span>
          <button onclick="wsRefreshPlans(this)">Refresh plans</button></div>
        <div id="wsPlanList" style="display:flex;flex-direction:column;gap:.3rem;font-size:.78rem"></div>
      </div>
    </div>

    <div class="modcard" id="wsCard" style="margin-bottom:.4rem">
      <div class="mhd" onclick="document.getElementById('wsCard').classList.toggle('open')">
        <span class="caret">▶</span><span class="mtitle">Import from Webshare</span>
      </div>
      <div class="mbody" style="gap:.6rem">
        <label style="color:var(--dim)">API token <span class="hint" id="wsTokHint"></span>
          <input id="wsToken" type="password" spellcheck="false" autocomplete="off" placeholder="Webshare API key" style="font-family:var(--mono);font-size:.76rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.4rem .5rem"></label>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.8rem">
          <span class="hint">Auth</span>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="wsauth" value="userpass" checked style="width:auto"> User / pass</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="wsauth" value="ip" style="width:auto"> IP-authorized</label>
          <span class="hint" style="flex-basis:100%;margin:0">IP mode writes host:port only — whitelist this VPS's IP in your Webshare dashboard first.</span>
        </div>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.8rem">
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400" title="Free IPs no other bot holds, the best measured route to 2b2t first"><input type="radio" name="wsmode" value="best" checked style="width:auto"> Best ping</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="wsmode" value="roundrobin" style="width:auto"> Round-robin</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="wsmode" value="random" style="width:auto"> Random</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="wsmode" value="same" style="width:auto"> Same to all</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="checkbox" id="wsValid" checked style="width:auto"> Valid only</label>
        </div>
        <div style="display:flex;gap:.9rem;align-items:center;flex-wrap:wrap;font-size:.8rem">
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--dim);font-weight:400">Countries <input id="wsCountries" placeholder="US,CA (optional)" style="width:9rem;font-family:var(--mono);font-size:.72rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.3rem .4rem"></label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="checkbox" id="wsSave" style="width:auto"> Save token</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400;margin-left:auto"><input type="checkbox" id="wsRestart" style="width:auto"> Restart after</label>
        </div>
        <div class="hint">Targets <span id="wsCount"></span> <span style="opacity:.7">— shared with the bulk panel</span></div>
        <div id="wsTargets" style="display:flex;gap:.4rem;flex-wrap:wrap"></div>
        <div class="mbar"><span class="msg" id="wsMsg" style="color:var(--dim);flex:1"></span>
          <button onclick="webshareCount(this)">Count</button>
          <button class="go" onclick="webshareImport(this)">Import &amp; assign</button></div>
      </div>
    </div>

    <div class="modcard open" id="proxListCard" style="margin-bottom:.4rem">
      <div class="mhd" onclick="document.getElementById('proxListCard').classList.toggle('open')">
        <span class="caret">▶</span><span class="mtitle">Per-bot proxies<span id="proxCount" class="hint" style="font-weight:400;margin-left:.4rem"></span></span>
      </div>
      <div class="mbody" style="gap:.5rem">
        <div id="proxList" style="display:flex;flex-direction:column;gap:.5rem">loading…</div>
      </div>
    </div>
    <div class="mbar"><span class="msg" id="proxMsg" style="color:var(--dim)"></span>
      <button onclick="loadProxies()">Refresh</button>
      <button onclick="closeProxies()">Close</button></div>
  </div>
</div>

<div class="scrim" id="deployScrim" onclick="closeDeploy(event)">
  <div class="modal" onclick="event.stopPropagation()">
    <div class="mhead">Add a bot</div>
    <div class="hint" style="margin:-.3rem 0 .4rem">Creates a new folder for the bot, downloads the chosen fork's launcher into it, and registers it. The launcher fetches Java + the jar on first start.</div>
    <label>Source
      <div id="depSrc" style="display:flex;gap:.5rem;flex-wrap:wrap;margin-top:.25rem">
        <div class="chip sel" data-s="aquarius" onclick="pickSrc('aquarius',this)">AquariusProxy</div>
        <div class="chip" data-s="zenith" onclick="pickSrc('zenith',this)">ZenithProxy</div>
        <div class="chip" data-s="custom" onclick="pickSrc('custom',this)">Custom fork</div>
      </div>
    </label>
    <label id="depRepoWrap" style="display:none">Custom repo <span class="hint">owner/repo on GitHub — must publish a launcher-v3 release</span>
      <input id="dep_repo" placeholder="youruser/YourProxyFork" autocomplete="off"></label>
    <label>Name <span class="hint">spaces &amp; symbols become "-" (Linux-safe)</span>
      <input id="dep_name" placeholder="bot1" autocomplete="off" oninput="depPreview()"></label>
    <div class="hint" id="dep_path" style="margin:-.2rem 0 .4rem"></div>
    <div class="mrow">
      <label style="flex:1">Memory cap <span class="hint">e.g. 2G — optional</span>
        <input id="dep_mem" placeholder="2G" autocomplete="off"></label>
      <label style="flex:1">CPU cap % <span class="hint">100 = one core</span>
        <input id="dep_cpu" type="number" placeholder="200" autocomplete="off"></label>
    </div>
    <label style="flex-direction:row;align-items:center;gap:.4rem;color:var(--txt);font-weight:400;margin-top:.2rem">
      <input type="checkbox" id="dep_autostart" checked style="width:auto"> Relaunch on VPS reboot <span class="hint">(autostart — recommended)</span></label>
    <pre class="log" id="depLog" style="display:none;min-height:120px;max-height:32vh">…</pre>
    <div class="mbar"><span class="msg" id="depMsg" style="flex:1;color:var(--dim)"></span>
      <button onclick="closeDeploy()">Close</button>
      <button class="go" id="depBtn" onclick="startDeploy()">Add Bot</button></div>
  </div>
</div>

<div class="scrim" id="migrateScrim" onclick="closeMigrate(event)">
  <div class="modal" style="width:min(620px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead">⇪ Migrate to AquariusProxy</div>
    <div class="hint" style="margin:-.3rem 0 .5rem">Convert <b id="migName">this bot</b> from ZenithProxy to <b>AquariusProxy</b> in place — <b>keeps its config and Minecraft account</b>. The bot is stopped, its files backed up, the launcher swapped, and it's restarted on AquariusProxy.</div>
    <ul class="hint" style="margin:.2rem 0 .5rem;padding-left:1.1rem;line-height:1.6">
      <li>Stops the bot, then backs up <span style="font-family:var(--mono);font-size:.9em">config.json · mc_auth_cache.json · launch_config.json · launch · the jar</span> to a <span style="font-family:var(--mono);font-size:.9em">premigrate-…</span> folder.</li>
      <li>Repoints the launcher to AquariusProxy and swaps the <span style="font-family:var(--mono);font-size:.9em">launch</span> binary, then starts it again.</li>
      <li><b>External plugin jars won't load</b> on AquariusProxy (many have baked-in equivalents). Your account &amp; settings carry over.</li>
      <li>If anything looks off afterward, hit <b>Roll back</b> to restore the backup.</li>
    </ul>
    <pre class="log" id="migLog" style="display:none;min-height:120px;max-height:34vh">…</pre>
    <div class="mbar"><span class="msg" id="migMsg" style="flex:1;color:var(--dim)"></span>
      <button onclick="closeMigrate()">Close</button>
      <button class="warn" id="migRollBtn" style="display:none" onclick="rollbackMigrate()">Roll back</button>
      <button class="go" id="migBtn" onclick="startMigrate()">Migrate</button></div>
  </div>
</div>

<div class="scrim" id="pluginScrim" onclick="closeAddPlugin(event)">
  <div class="modal" style="width:min(560px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead">🧩 Add Plugin — <b id="pluginBotName">this bot</b></div>
    <div class="hint" style="margin:-.3rem 0 .5rem">Sends AquariusProxy/ZenithProxy's own built-in <span style="font-family:var(--mono);font-size:.9em">plugin download</span> console command, which downloads the jar, validates it's a real plugin, and safely replaces an existing plugin with the same id. Neither fork supports hot-reload, so the bot restarts once the download is confirmed.</div>
    <label>Direct <span style="font-family:var(--mono)">.jar</span> download link
      <span class="hint">must be the exact release-asset link, not the repo or release page URL</span>
      <input id="pluginUrl" placeholder="https://github.com/owner/repo/releases/download/v1.0/plugin.jar" autocomplete="off"></label>
    <pre class="log" id="pluginLog" style="display:none;min-height:100px;max-height:30vh">…</pre>
    <div class="mbar"><span class="msg" id="pluginMsg" style="flex:1;color:var(--dim)"></span>
      <button onclick="closeAddPlugin()">Cancel</button>
      <button class="go" id="pluginBtn" onclick="startAddPlugin()">Add</button></div>
  </div>
</div>

<div class="scrim" id="filesScrim" onclick="closeFiles(event)">
  <div class="modal" style="width:min(840px,96vw)" onclick="event.stopPropagation()">
    <div class="mhead">Files</div>
    <div class="hint" style="margin:-.3rem 0 .5rem">Jailed to the manager's allowed roots. Upload &amp; download from your computer, create, edit, rename, delete, and (with boxes registered) ↗ send files between boxes.</div>
    <div id="fbBrowse">
      <div class="fbbar">
        <select id="fbRoot" onchange="fbGotoRoot()" title="jump to a root"></select>
        <button onclick="fbUp()">⬆ Up</button>
        <button onclick="fbMkdir()">+ Folder</button>
        <button onclick="fbNewFile()">+ File</button>
        <button onclick="fbPickUpload(false)" title="upload file(s) from your computer">📤 Upload</button>
        <button onclick="fbPickUpload(true)" title="upload a whole folder from your computer">📤 Folder</button>
        <button onclick="fbReload()">⟳</button>
        <input id="fbUpFiles" type="file" multiple style="display:none" onchange="fbUpload(this.files);this.value='';">
        <input id="fbUpDir" type="file" webkitdirectory style="display:none" onchange="fbUpload(this.files);this.value='';">
      </div>
      <div class="fbpath" id="fbPath"></div>
      <div id="fbList" style="max-height:54vh;overflow:auto">loading…</div>
      <div class="mbar"><span class="msg" id="fbMsg" style="flex:1;color:var(--dim)"></span>
        <button onclick="closeFiles()">Close</button></div>
    </div>
    <div id="fbEdit" style="display:none">
      <div class="fbpath" id="fbEditPath"></div>
      <textarea id="fbContent" spellcheck="false" style="min-height:48vh"></textarea>
      <div class="mbar"><span class="msg" id="fbEditMsg" style="flex:1;color:var(--dim)"></span>
        <button onclick="fbBack()">← Back</button>
        <button class="go" onclick="fbSave()">Save</button></div>
    </div>
  </div>
</div>

<div class="scrim" id="vwScrim" onclick="closeViewer(event)">
  <div class="modal" id="vwModal" style="width:min(760px,96vw)" onclick="event.stopPropagation()">
    <div class="mhead" style="display:flex;align-items:center;gap:.55rem">
      <span>Live viewer — <span id="vwName"></span></span>
      <span id="vwMode" style="font-family:var(--mono);font-size:.6rem;color:var(--acc);border:1px solid var(--acc-dim);border-radius:5px;padding:.05rem .35rem"></span>
      <button id="vwRecenter" onclick="vwRecenter()" title="Recenter + follow the bot"
        style="margin-left:auto;font-size:.7rem;padding:.3rem .55rem;border:1px solid var(--line);background:var(--panel);color:var(--txt);border-radius:7px;cursor:pointer">⌖ follow</button>
    </div>
    <div class="tabs" style="padding:0;margin:.1rem 0 .6rem;display:flex;gap:.4rem">
      <div class="tab active" id="vwTabMap" onclick="vwSetTab('map')">🗺 Map</div>
      <div class="tab" id="vwTabPov" onclick="vwSetTab('pov')">◳ POV</div>
      <div class="tab" id="vwTabCtl" onclick="vwSetTab('control')">🎛 Control</div>
    </div>
    <style>
      .vw-ctl{max-height:70vh;overflow-y:auto;padding:.1rem .3rem .4rem}
      .vw-card{background:linear-gradient(180deg,#ffffff06,#ffffff02);border:1px solid var(--line);border-radius:12px;padding:.65rem .75rem;margin-bottom:.7rem}
      .vw-vitals{display:flex;flex-wrap:wrap;gap:.5rem 1rem;align-items:center}
      .vw-stat{display:flex;align-items:center;gap:.4rem;font-family:var(--mono);font-size:.78rem}
      .vw-stat .vw-i{font-size:.92rem}
      .vw-bar{width:104px;height:10px;border-radius:6px;background:#0007;overflow:hidden;border:1px solid var(--line)}
      .vw-bar i{display:block;height:100%;border-radius:6px;transition:width .3s ease}
      .vw-stat b{min-width:1.5em;text-align:right}
      .vw-chip{font-family:var(--mono);font-size:.67rem;color:var(--txt);background:var(--panel);border:1px solid var(--line);border-radius:999px;padding:.16rem .58rem;white-space:nowrap}
      .vw-banner{font-size:.7rem;color:var(--warn);background:#3a2d0e;border:1px solid #6b520f;border-radius:9px;padding:.45rem .65rem;margin-bottom:.6rem}
      .vw-cols{display:grid;grid-template-columns:320px 1fr;gap:.7rem;align-items:start}
      @media(max-width:760px){.vw-cols{grid-template-columns:1fr}}
      .vw-sec{font-size:.6rem;letter-spacing:.09em;text-transform:uppercase;color:var(--dim);margin:0 0 .5rem;font-weight:700;display:flex;align-items:center;gap:.45rem}
      .vw-sec::before{content:'';width:3px;height:11px;border-radius:2px;background:var(--acc)}
      .vw-mini{position:relative;width:100%;aspect-ratio:1;background:#06090c;border:1px solid var(--line);border-radius:10px;overflow:hidden}
      .vw-equip{display:grid;grid-template-columns:repeat(6,1fr);gap:.4rem}
      .vw-eq{display:flex;flex-direction:column;align-items:center;gap:.22rem}
      .vw-eqlab{font-size:.52rem;color:var(--dim);font-family:var(--mono);text-transform:uppercase;letter-spacing:.04em}
      .vw-grid{display:grid;grid-template-columns:repeat(9,1fr);gap:4px}
      .vw-hot{margin-top:6px;padding-top:6px;border-top:1px dashed #ffffff14}
      .vw-slot{position:relative;aspect-ratio:1;border-radius:8px;background:#ffffff07;border:1px solid var(--line);overflow:hidden;transition:border-color .12s}
      .vw-slot:hover{border-color:var(--acc-dim)}
      .vw-eq .vw-slot{width:100%}
      .vw-slot.vw-ench{box-shadow:inset 0 0 0 1px #a371f7aa,0 0 8px #a371f74d;border-color:#a371f7aa;background:#a371f714}
      .vw-ic{position:absolute;inset:13%;width:74%;height:74%;image-rendering:pixelated;object-fit:contain;z-index:1}
      .vw-lbl{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font:600 .46rem/1.05 var(--mono);color:#8b97a3;text-align:center;padding:2px}
      .vw-cnt{position:absolute;right:2px;bottom:0;font:700 .62rem/1 var(--mono);color:#fff;text-shadow:0 1px 2px #000,0 0 3px #000;z-index:3}
      .vw-dur{position:absolute;left:3px;right:3px;bottom:2px;height:3px;background:#000b;border-radius:2px;overflow:hidden;z-index:3}
      .vw-dur i{display:block;height:100%}
      .vw-quick{display:flex;flex-wrap:wrap;gap:.4rem}
      .vw-qbtn{font-size:.72rem;padding:.38rem .7rem;border:1px solid var(--line);background:var(--panel);color:var(--txt);border-radius:8px;cursor:pointer;transition:all .12s}
      .vw-qbtn:hover{border-color:var(--acc-dim);color:var(--acc);background:var(--bg)}
      .vw-search{width:100%;box-sizing:border-box;font-size:.72rem;padding:.4rem .55rem;border:1px solid var(--line);background:var(--bg);color:var(--txt);border-radius:8px;font-family:var(--mono);margin-bottom:.4rem}
      .vw-modules{max-height:214px;overflow-y:auto;display:grid;grid-template-columns:1fr 1fr;gap:0 1rem}
      @media(max-width:760px){.vw-modules{grid-template-columns:1fr}}
      .vw-mod{display:flex;align-items:center;justify-content:space-between;gap:.5rem;padding:.27rem .1rem;font-size:.72rem;border-bottom:1px solid #ffffff0a}
      .modal label.vw-mod,label.vw-mod{display:flex;flex-direction:row;align-items:center;justify-content:space-between;gap:.5rem;margin:0;padding:.27rem .1rem;font-size:.72rem;font-weight:600;color:var(--txt)}
      .vw-sw.na{opacity:.35;cursor:not-allowed}
      .vw-sw{width:32px;height:18px;border-radius:999px;background:#3a3f46;position:relative;cursor:pointer;flex:0 0 auto;transition:background .15s}
      .vw-sw.on{background:var(--acc)}
      .vw-sw i{position:absolute;top:2px;left:2px;width:14px;height:14px;border-radius:50%;background:#fff;transition:left .15s}
      .vw-sw.on i{left:16px}
      .vw-palette{max-height:184px;overflow-y:auto;display:flex;flex-direction:column;gap:1px;margin-bottom:.45rem}
      .vw-cmd{display:flex;flex-direction:column;padding:.3rem .5rem;border-radius:7px;cursor:pointer;transition:background .12s}
      .vw-cmd:hover{background:#ffffff0e}
      .vw-cmd b{font-size:.75rem;color:var(--acc)}
      .vw-cmd span{font-size:.64rem;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .vw-cmdbar{display:flex;gap:.4rem;margin-bottom:.45rem}
      .vw-cmdbar input{flex:1;font-family:var(--mono);font-size:.74rem;padding:.42rem .55rem;border:1px solid var(--line);background:var(--bg);color:var(--txt);border-radius:8px}
      .vw-result{font-family:var(--mono);font-size:.7rem;color:var(--txt);background:#06090c;border:1px solid var(--line);border-radius:9px;padding:.5rem .6rem;min-height:2.4rem;max-height:170px;overflow-y:auto;white-space:pre-wrap;word-break:break-word}
      .vw-rcmd{color:var(--acc);margin-bottom:.25rem;font-weight:700}
      .vw-flstat{display:flex;flex-direction:column;gap:.45rem;margin-bottom:.6rem}
      .vw-fl-top{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem .9rem}
      .vw-fl-stat{font-family:var(--mono);font-size:.72rem;color:var(--dim)}
      .vw-fl-stat b{color:var(--txt);font-size:.82rem}
      .vw-fl-row{display:flex;align-items:center;gap:.5rem;font-family:var(--mono);font-size:.72rem;color:var(--dim)}
      .vw-fl-row b{color:var(--txt)}
      .vw-fl-ctl{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center}
      .vw-fl-ctl input{width:88px;font-family:var(--mono);font-size:.72rem;padding:.36rem .5rem;border:1px solid var(--line);background:var(--bg);color:var(--txt);border-radius:8px}
    </style>
    <div id="vwPovWrap" style="display:none;position:relative;width:100%;max-width:600px;margin:0 auto;aspect-ratio:1;background:#06090c;border:1px solid var(--line);border-radius:10px;overflow:hidden">
      <canvas id="vwPov" style="position:absolute;inset:0;width:100%;height:100%"></canvas>
      <div id="vwPovMsg" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;text-align:center;color:var(--dim);font-family:var(--mono);font-size:.74rem;padding:1rem">loading 3D…</div>
      <div style="position:absolute;top:.4rem;right:.4rem;display:flex;gap:.3rem">
        <button id="vwCam1" onclick="vwSetCam('1st')" style="font-size:.62rem;padding:.2rem .45rem;border:1px solid var(--acc-dim);background:var(--panel);color:var(--acc);border-radius:6px;cursor:pointer">1st</button>
        <button id="vwCam3" onclick="vwSetCam('3rd')" style="font-size:.62rem;padding:.2rem .45rem;border:1px solid var(--line);background:var(--panel);color:var(--txt);border-radius:6px;cursor:pointer">3rd</button>
      </div>
      <div style="position:absolute;top:.4rem;left:.5rem;font-family:var(--mono);font-size:.6rem;color:#cdd9e2cc;text-shadow:0 1px 2px #000">fullbright</div>
      <div style="position:absolute;bottom:.4rem;right:.4rem;display:flex;gap:.3rem;align-items:center">
        <span style="font-family:var(--mono);font-size:.55rem;color:#cdd9e2aa;text-shadow:0 1px 2px #000">range</span>
        <button id="vwD32" onclick="vwSetDist(32)" style="font-size:.6rem;padding:.15rem .4rem;border:1px solid var(--line);background:var(--panel);color:var(--txt);border-radius:6px;cursor:pointer">32</button>
        <button id="vwD48" onclick="vwSetDist(48)" style="font-size:.6rem;padding:.15rem .4rem;border:1px solid var(--acc-dim);background:var(--panel);color:var(--acc);border-radius:6px;cursor:pointer">48</button>
        <button id="vwD64" onclick="vwSetDist(64)" style="font-size:.6rem;padding:.15rem .4rem;border:1px solid var(--line);background:var(--panel);color:var(--txt);border-radius:6px;cursor:pointer">64</button>
      </div>
    </div>
    <div id="vwWrap" style="position:relative;width:100%;max-width:600px;margin:0 auto;aspect-ratio:1;background:#06090c;border:1px solid var(--line);border-radius:10px;overflow:hidden;cursor:grab;touch-action:none">
      <canvas id="vwCanvas" width="600" height="600" style="position:absolute;inset:0;width:100%;height:100%;image-rendering:pixelated"></canvas>
      <div id="vwOff" style="position:absolute;inset:0;display:flex;flex-direction:column;gap:.8rem;align-items:center;justify-content:center;text-align:center;color:var(--dim);font-family:var(--mono);font-size:.78rem;padding:1rem;line-height:1.6">
        <div id="vwOffMsg">Viewer offline.</div>
        <button id="vwEnableBtn" class="cap-config" onclick="vwEnableViewer()" style="display:none;font-family:inherit;font-size:.8rem;padding:.5rem .9rem;border:1px solid var(--acc-dim);background:var(--panel);color:var(--acc);font-weight:700;border-radius:9px;cursor:pointer">⚡ Enable viewer + control plane</button>
      </div>
      <div style="position:absolute;top:.4rem;left:.5rem;font-family:var(--mono);font-size:.6rem;color:#cdd9e2cc;text-shadow:0 1px 2px #000">N ↑</div>
    </div>
    <div id="vwControlWrap" class="vw-ctl" style="display:none">
      <div id="vwCtlBanner"></div>
      <div style="display:flex;align-items:center;gap:.6rem;margin-bottom:.7rem;flex-wrap:wrap">
        <button class="vw-qbtn" onclick="vwOpenFullControl()"
          style="border-color:var(--acc-dim);color:var(--acc);font-weight:700">⛶ Open full control surface</button>
        <span style="font-size:.64rem;color:var(--dim)">live Mission Control — every module, the world map, vitals &amp; a command palette on one page</span>
        <button class="vw-qbtn cap-config" onclick="vwDisableViewer()" title="Turn the viewer + control plane off for this bot"
          style="margin-left:auto;border-color:var(--line);color:var(--dim)">⏻ Disable viewer</button>
      </div>
      <div class="vw-card"><div id="vwVitals" class="vw-vitals"></div></div>
      <div class="vw-card">
        <div class="vw-sec">Flight — ElytraPilot</div>
        <div id="vwFlightStat" class="vw-flstat"></div>
        <div class="vw-fl-ctl">
          <input id="vwFlX" placeholder="dest X" inputmode="numeric">
          <input id="vwFlZ" placeholder="dest Z" inputmode="numeric">
          <button class="vw-qbtn" onclick="vwFlyTo()">✈ Fly there</button>
          <button class="vw-qbtn" onclick="vwRunCommand('fly stop')">Stop</button>
          <button class="vw-qbtn" onclick="vwRunCommand('fly resupplyspares')">Resupply</button>
          <button class="vw-qbtn" onclick="vwRunCommand('fly restart')">Restart</button>
          <span style="font-size:.62rem;color:var(--dim)">tip: click the map to set a destination</span>
        </div>
      </div>
      <div class="vw-cols">
        <div>
          <div class="vw-card">
            <div class="vw-sec">Location</div>
            <div class="vw-mini">
              <canvas id="vwMiniCanvas" width="520" height="520" onclick="vwMiniClick(event)" style="position:absolute;inset:0;width:100%;height:100%;image-rendering:pixelated;cursor:crosshair"></canvas>
              <div style="position:absolute;top:.3rem;left:.4rem;font-family:var(--mono);font-size:.55rem;color:#cdd9e2cc;text-shadow:0 1px 2px #000">N ↑</div>
            </div>
          </div>
          <div class="vw-card">
            <div class="vw-sec">Quick actions</div>
            <div id="vwQuick" class="vw-quick"></div>
          </div>
        </div>
        <div>
          <div class="vw-card">
            <div class="vw-sec">Equipment</div>
            <div id="vwEquip" class="vw-equip"></div>
          </div>
          <div class="vw-card">
            <div class="vw-sec">Inventory</div>
            <div id="vwInv"></div>
          </div>
          <div class="vw-card">
            <div class="vw-sec">Modules</div>
            <input id="vwModFilter" class="vw-search" placeholder="filter modules…" oninput="vwRenderModules()">
            <div id="vwModules" class="vw-modules"></div>
          </div>
        </div>
      </div>
      <div class="vw-card">
        <div class="vw-sec">Command palette</div>
        <div class="vw-cmdbar">
          <input id="vwCmdInput" placeholder="type a command, or pick one below…" onkeydown="if(event.key==='Enter')vwRunInput()">
          <button class="vw-qbtn" onclick="vwRunInput()">Run</button>
        </div>
        <input id="vwCmdSearch" class="vw-search" placeholder="search commands…" oninput="vwRenderPalette()">
        <div id="vwPalette" class="vw-palette"></div>
        <div id="vwCmdResult" class="vw-result">—</div>
      </div>
    </div>
    <div id="vwHud" style="display:flex;flex-wrap:wrap;gap:.45rem 1rem;justify-content:center;margin-top:.7rem;font-family:var(--mono);font-size:.72rem;color:var(--dim)"></div>
    <div style="text-align:center;margin-top:.4rem;color:var(--dim);font-size:.64rem;font-family:var(--mono)">drag to pan · scroll to zoom · ⌖ to follow</div>
  </div>
</div>

<div class="scrim" id="settingsScrim" onclick="closeSettings(event)">
  <div class="modal" style="width:min(620px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead">Settings</div>
    <div class="tabs" style="padding:0;margin-bottom:.6rem">
      <div class="tab active" id="stApBtn" onclick="setTab('ap')">Appearance</div>
      <div class="tab" id="stPreBtn" onclick="setTab('pre')">Console</div>
      <div class="tab" id="stMonBtn" onclick="setTab('mon')">Monitoring</div>
      <div class="tab" id="stNotBtn" onclick="setTab('not')">Notifications</div>
      <div class="tab" id="stSysBtn" onclick="setTab('sys')">System</div>
    </div>

    <div id="stAp">
      <div class="hint" style="margin-bottom:.5rem">Theme</div>
      <div class="themecards" id="themecards"></div>

      <div id="graphitePanel">
        <div class="hint" style="margin-bottom:.4rem">Sidebar &amp; navigation</div>
        <div id="sidebarRow" style="display:flex;gap:.5rem;flex-wrap:wrap;margin-bottom:.55rem">
          <div class="chip" data-sb="off" onclick="pickSidebar('off')">Off · classic header</div>
          <div class="chip" data-sb="rail" onclick="pickSidebar('rail')">Icon rail</div>
          <div class="chip" data-sb="full" onclick="pickSidebar('full')">Full</div>
          <div class="chip" data-sb="cmd" onclick="pickSidebar('cmd')">Command center</div>
        </div>
        <div id="sideOrientRow" style="display:flex;gap:1rem;margin-bottom:.95rem;font-size:.84rem">
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="sbside" value="left" style="width:auto" onchange="pickSide('left')"> Left</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="sbside" value="right" style="width:auto" onchange="pickSide('right')"> Right</label>
        </div>
        <div class="hint" style="margin-bottom:.5rem">Theme preset</div>
        <div id="presetRow" style="display:flex;gap:.5rem;flex-wrap:wrap;margin-bottom:.9rem"></div>
        <div class="hint" style="margin-bottom:.4rem">Density</div>
        <div id="densityRow" style="display:flex;gap:1rem;margin-bottom:.9rem;font-size:.84rem">
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="density" value="" style="width:auto" onchange="SELDENSITY='';previewTheme()"> Comfortable</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="density" value="compact" style="width:auto" onchange="SELDENSITY='compact';previewTheme()"> Compact</label>
          <label style="flex-direction:row;align-items:center;gap:.35rem;color:var(--txt);font-weight:400"><input type="radio" name="density" value="spacious" style="width:auto" onchange="SELDENSITY='spacious';previewTheme()"> Spacious</label>
        </div>
      </div>

      <div id="clientPanel" style="display:none">
        <div class="hint" style="margin-bottom:.4rem">Console style</div>
        <div class="stylecards" id="clientStyleCards"></div>
        <div class="hint" style="margin:.2rem 0 .6rem;font-size:.68rem;color:var(--dim);text-transform:none;letter-spacing:0">The 48-module Control Surface keeps its existing v1/v2/v3 styles for now — a matching Client style is on the way.</div>
      </div>

      <div class="hint" style="margin-bottom:.4rem">Accent &amp; font <span class="hint" style="text-transform:none;letter-spacing:0">— shared across both themes</span></div>
      <label>Accent colour <span class="hint">blank = preset default</span>
        <div style="display:flex;gap:.5rem;align-items:center">
          <input type="color" id="accentPick" style="width:48px;height:38px;padding:2px;background:#06090c;border:1px solid var(--line);border-radius:9px">
          <input id="accentHex" placeholder="#3ddc97" style="flex:1" autocomplete="off">
          <button onclick="document.getElementById('accentHex').value='';document.getElementById('accentPick').value='#3ddc97';SELACCENT='';previewTheme()">Clear</button>
        </div>
      </label>
      <div id="accentSwatches" style="display:flex;gap:.4rem;flex-wrap:wrap;margin:.45rem 0 .9rem"></div>

      <label>Font <span class="hint">display + monospace pairing</span>
        <select id="fontSel" onchange="SELFONT=this.value;previewTheme()" style="font-size:.84rem;padding:.5rem .6rem;width:100%"></select>
      </label>

      <label>Background image URL <span class="hint">blank = solid theme colour</span>
        <input id="bgImage" placeholder="https://…/wallpaper.jpg" autocomplete="off" oninput="SELBG=this.value.trim();previewTheme()"></label>
      <label style="margin-top:.5rem">Background dim <span class="hint" id="bgDimVal"></span>
        <input type="range" id="bgDim" min="0" max="95" value="60" style="width:100%" oninput="SELBGDIM=this.value/100;document.getElementById('bgDimVal').textContent=this.value+'%';previewTheme()"></label>

      <div class="mbar" style="margin-top:.8rem">
        <span class="msg" id="apMsg" style="color:var(--dim)"></span>
        <button class="go" onclick="saveAppearance()">Save appearance</button>
      </div>
    </div>

    <div id="stPre" style="display:none">
      <div class="hint" style="margin-bottom:.6rem">Quick-command buttons shown in each instance's Console tab. Clicking one sends its command to the live console. Label is what you see; command is what's typed.</div>
      <div id="preList" style="display:flex;flex-direction:column;gap:.4rem"></div>
      <button onclick="addPreset()" style="width:auto;margin-top:.6rem">+ Add preset</button>
      <div class="mbar"><span class="msg" id="preMsg" style="color:var(--dim);flex:1"></span>
        <button class="go" onclick="savePresets()">Save presets</button></div>
    </div>

    <div id="stMon" style="display:none">
      <div class="hint" style="margin-bottom:.6rem">Warn-color a host gauge / instance bar once usage crosses these (percent of capacity).</div>
      <div id="thrRows"></div>
      <div class="mbar"><span class="msg" id="monMsg" style="color:var(--dim);flex:1"></span>
        <button class="go" onclick="saveThresholds()">Save thresholds</button></div>
    </div>

    <div id="stSys" style="display:none">
      <div id="sysInfo" class="sysgrid">loading…</div>
      <div style="margin:.9rem 0;padding:.6rem .7rem;border:1px solid var(--line);border-radius:10px">
        <div style="font-size:.85rem;color:var(--txt);font-weight:600;margin-bottom:.35rem">Manager updates</div>
        <div class="hint" style="margin-bottom:.55rem">Update the manager in place (<code>git pull</code> + restart the web UI) — no reinstall. Enable auto-update to run it on a daily schedule.</div>
        <div class="row" style="align-items:center;gap:.7rem;flex-wrap:wrap">
          <button class="go" onclick="selfUpdate(this)">🔄 Update manager now</button>
          <span id="updAvail" style="display:none"></span>
          <label style="flex-direction:row;align-items:center;gap:.4rem;color:var(--txt);font-weight:400;margin:0"><input type="checkbox" id="autoUpd" onchange="toggleAutoupdate(this)" style="width:auto"> Auto-update daily</label>
          <span class="msg" id="updMsg" style="color:var(--dim);flex:1"></span>
        </div>
      </div>
      <div style="margin:.9rem 0;padding:.6rem .7rem;border:1px solid var(--line);border-radius:10px">
        <div style="font-size:.85rem;color:var(--txt);font-weight:600;margin-bottom:.35rem">Backup &amp; restore</div>
        <div class="hint" style="margin-bottom:.55rem">Download this box's configs (instances + connected boxes). The file contains secrets — keep it safe. Restoring overwrites the current configs (a timestamped copy is saved first) and may require logging in again.</div>
        <div class="row" style="align-items:center;gap:.7rem;flex-wrap:wrap">
          <button class="go" onclick="dlBackup()">⬇ Download backup</button>
          <input type="file" id="restoreFile" accept="application/json,.json" style="width:auto;font-size:.78rem">
          <button class="warn" onclick="doRestore(this)">⬆ Restore</button>
          <span class="msg" id="bkpMsg" style="color:var(--dim);flex:1"></span>
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:.6rem;margin:.9rem 0;padding:.6rem .7rem;border:1px solid var(--line);border-radius:10px">
        <input type="checkbox" id="sysEnable" onchange="toggleSystem()" style="width:18px;height:18px">
        <label for="sysEnable" style="margin:0;color:var(--txt);font-size:.85rem">Enable system actions (reboot / OS update)</label>
      </div>
      <div id="sysDanger" style="opacity:.45;pointer-events:none">
        <div class="row" style="margin-bottom:.7rem">
          <button class="warn" onclick="sysAction('update')">⟳ Update OS (apt upgrade)</button>
          <button class="danger" onclick="sysAction('reboot')">⏻ Reboot VPS</button>
        </div>
        <pre class="log" id="sysJob" style="min-height:90px;max-height:30vh">(no system job run yet)</pre>
      </div>
      <div class="hint" style="margin-top:.6rem">Requires passwordless sudo for <code>reboot</code> and <code>apt-get</code>. See README. Your password is never stored.</div>
    </div>

    <div id="stNot" style="display:none">
      <div class="hint" style="margin-bottom:.6rem">Push alerts for scheduled jobs, watchdog restarts, a bot's process going offline/coming back, and 22 per-bot AquariusProxy events — no Discord account, server, or bot needed for any of it. Per-job <b>Notify</b> toggles live in Automation; per-person filtering lives in 🔔 My Notifications.</div>

      <div style="padding:.6rem .7rem;border:1px solid var(--line);border-radius:10px;margin-bottom:.8rem">
        <div style="font-size:.85rem;color:var(--txt);font-weight:600;margin-bottom:.35rem">ntfy <span class="hint" style="text-transform:none;letter-spacing:0">— no account, subscribe to a topic and go</span></div>
        <div class="frow"><div class="flabel">Enabled</div><div class="fctrl"><div class="tgl" id="notNtfyOn" onclick="this.classList.toggle('on')"></div></div></div>
        <div class="frow"><div class="flabel">Server</div><div class="fctrl"><input type="text" id="notNtfyServer" placeholder="https://ntfy.sh" oninput="renderSubscribeHelper()"></div></div>
        <div class="frow"><div class="flabel">Topic</div><div class="fctrl"><input type="text" id="notNtfyTopic" style="font-family:var(--mono)" oninput="renderSubscribeHelper()"></div></div>
        <div id="notSubscribe" style="display:flex;gap:.7rem;align-items:center;margin:.6rem 0"></div>
        <div class="hint" id="notNtfyStats" style="margin-bottom:.4rem"></div>
        <div class="mbar"><span class="msg" id="notNtfyMsg" style="color:var(--dim);flex:1"></span>
          <button onclick="sendTestNotification('notNtfyMsg')">Send test</button>
          <button class="go" onclick="saveNtfy()">Save</button></div>
      </div>

      <div style="padding:.6rem .7rem;border:1px solid var(--line);border-radius:10px;margin-bottom:.8rem">
        <div style="font-size:.85rem;color:var(--txt);font-weight:600;margin-bottom:.35rem">Fleet events</div>
        <div class="hint" style="margin-bottom:.5rem">What this manager itself notifies on — job runs, watchdog restarts, a bot's process going offline/coming back. Priority 1-5 (ntfy: 5=urgent).</div>
        <div id="notEventRows"></div>
        <div class="mbar"><span class="msg" id="notEventMsg" style="color:var(--dim);flex:1"></span><button class="go" onclick="saveEvents()">Save</button></div>
      </div>

      <div style="padding:.6rem .7rem;border:1px solid var(--line);border-radius:10px;margin-bottom:.8rem">
        <div style="font-size:.85rem;color:var(--txt);font-weight:600;margin-bottom:.35rem">Batching</div>
        <div class="hint" style="margin-bottom:.5rem">Collapses events at priority 1 into one digest per window instead of pinging for each. Priority 2+ always sends immediately.</div>
        <div class="frow"><div class="flabel">Enabled</div><div class="fctrl"><div class="tgl" id="notBatchOn" onclick="this.classList.toggle('on')"></div></div></div>
        <div class="frow"><div class="flabel">Window <span class="unit">seconds</span></div><div class="fctrl"><input type="number" min="10" max="3600" id="notBatchWindow" class="snum wide"></div></div>
        <div class="mbar"><span class="msg" id="notBatchMsg" style="color:var(--dim);flex:1"></span><button class="go" onclick="saveBatching()">Save</button></div>
      </div>

      <div id="notApprisePanel" style="padding:.6rem .7rem;border:1px solid var(--line);border-radius:10px;margin-bottom:.8rem"></div>

      <div style="padding:.6rem .7rem;border:1px solid var(--line);border-radius:10px">
        <div style="font-size:.85rem;color:var(--txt);font-weight:600;margin-bottom:.35rem">Legacy: Discord webhook</div>
        <div class="hint" style="margin-bottom:.55rem">Fully optional — ntfy already covers everything this used to be needed for, plus per-person filtering Discord never could. Only worth setting up if you already have a webhook and want it pinged too.</div>
        <input type="text" id="notDiscordHook" placeholder="https://discord.com/api/webhooks/…" style="width:100%;font-family:var(--mono);font-size:.76rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:8px;padding:.5rem .6rem">
        <div class="mbar" style="margin-top:.6rem"><span class="msg" id="notDiscordMsg" style="color:var(--dim);flex:1"></span><button onclick="saveDiscordHook()">Save webhook</button></div>
      </div>
    </div>
  </div>
</div>

<div class="scrim" id="scanScrim" onclick="closeScan(event)">
  <div class="modal" style="width:min(680px,94vw)" onclick="event.stopPropagation()">
    <div class="mhead">Existing tmux sessions</div>
    <div class="hint" style="margin:-.3rem 0 .4rem">Sessions not yet managed. Adopting binds the manager to the live session — nothing restarts.</div>
    <div id="scanList" style="max-height:55vh;overflow:auto;display:flex;flex-direction:column;gap:.5rem"></div>
    <div class="mbar">
      <span class="msg" id="scanMsg"></span>
      <button onclick="loadScan()">Rescan</button>
      <button onclick="closeScan()">Close</button>
    </div>
  </div>
</div>

<div class="scrim" id="scrim" onclick="closeDrawer()"></div>
<aside class="drawer" id="drawer">
  <header>
    <div class="brand" id="drawerName" style="font-size:1rem"></div>
    <button class="close" onclick="closeDrawer()">×</button>
  </header>
  <div class="tabs">
    <div class="tab active" id="tabLogsBtn" onclick="showTab('logs')">Console</div>
    <div class="tab" id="tabCfgBtn" onclick="showTab('cfg')">Config</div>
    <div class="tab" id="tabLimBtn" onclick="showTab('lim')">Limits</div>
  </div>
  <div class="body">
    <div id="tabLogs">
      <div class="logStyleHint" id="logStyleHint" style="display:none"></div>
      <div id="logWrap">
        <pre class="log" id="logBox" onscroll="onLogScroll()">…</pre>
        <button id="logPill" class="logpill" style="display:none" onclick="jumpLogBottom()">↓ Jump to latest</button>
      </div>
      <div id="presetBar" style="display:flex;gap:.4rem;flex-wrap:wrap;margin-top:.6rem"></div>
      <div class="cmdbar">
        <span class="prompt">&gt;</span>
        <input id="cmdInput" placeholder="send a console command, e.g. killAura on" autocomplete="off" spellcheck="false"
          onkeydown="cmdKey(event)">
        <button class="go" onclick="sendCmd()">Send</button>
      </div>
    </div>
    <div id="tabLim" style="display:none">
      <div class="hint" id="limCap" style="margin-bottom:.8rem"></div>
      <div class="frow"><div class="flabel">Memory cap <span class="unit">hard</span></div>
        <div class="fctrl"><input type="text" id="lim_mem" placeholder="e.g. 2G (blank = none)"></div></div>
      <div class="frow"><div class="flabel">CPU cap <span class="unit">% / core</span></div>
        <div class="fctrl"><input type="text" id="lim_cpu" placeholder="e.g. 200 (blank = none)"></div></div>
      <div class="hint" style="margin-top:.8rem">Enforced via a transient systemd user scope (cgroups). Memory over the cap is OOM-killed inside the scope; CPU is throttled. Takes effect on next start/restart.</div>
      <div class="mbar" style="margin-top:.8rem"><span class="msg" id="limMsg" style="color:var(--dim);flex:1"></span>
        <button onclick="saveLimits(false)">Save</button>
        <button class="warn" onclick="saveLimits(true)">Save &amp; Restart</button></div>
    </div>
    <div id="tabCfg" style="display:none">
      <div style="display:flex;gap:.5rem;align-items:center;margin-bottom:.7rem">
        <input id="cfgFilter" placeholder="Filter settings…" oninput="renderForm()" autocomplete="off"
          style="flex:1;font-family:var(--mono);font-size:.78rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:9px;padding:.45rem .6rem">
        <button id="cfgViewBtn" onclick="toggleCfgView()">Raw JSON</button>
      </div>
      <div id="cfgForm"></div>
      <textarea id="cfgBox" spellcheck="false" style="display:none"></textarea>
    </div>
  </div>
  <div class="bar">
    <span class="msg" id="drawerMsg"></span>
    <button id="logRefresh" onclick="loadLogs()">Refresh</button>
    <button id="cfgSaveRestart" class="warn" style="display:none" onclick="saveAndRestart()">Save &amp; Restart</button>
    <button id="cfgSave" class="go" style="display:none" onclick="saveCfg()">Save</button>
  </div>
</aside>

<div class="palscrim" id="palScrim" onclick="closePalette(event)">
  <div class="palbox" onclick="event.stopPropagation()">
    <input id="palInput" placeholder="Search bots &amp; jump to a page…  (type a bot name)" autocomplete="off" spellcheck="false" oninput="palRender()" onkeydown="palKey(event)">
    <div class="palresults" id="palResults"></div>
    <div class="palhint"><span>↑↓ navigate</span><span>↵ open</span><span>esc close</span><span id="palScope" style="margin-left:auto"></span></div>
  </div>
</div>

<script>
/*
 * QR Code generator library (compiled from TypeScript)
 *
 * Copyright (c) Project Nayuki. (MIT License)
 * https://www.nayuki.io/page/qr-code-generator-library
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy of
 * this software and associated documentation files (the "Software"), to deal in
 * the Software without restriction, including without limitation the rights to
 * use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
 * the Software, and to permit persons to whom the Software is furnished to do so,
 * subject to the following conditions:
 * - The above copyright notice and this permission notice shall be included in
 *   all copies or substantial portions of the Software.
 * - The Software is provided "as is", without warranty of any kind, express or
 *   implied, including but not limited to the warranties of merchantability,
 *   fitness for a particular purpose and noninfringement. In no event shall the
 *   authors or copyright holders be liable for any claim, damages or other
 *   liability, whether in an action of contract, tort or otherwise, arising from,
 *   out of or in connection with the Software or the use or other dealings in the
 *   Software.
 */
"use strict";
var qrcodegen;
(function (qrcodegen) {
    /*---- QR Code symbol class ----*/
    /*
     * A QR Code symbol, which is a type of two-dimension barcode.
     * Invented by Denso Wave and described in the ISO/IEC 18004 standard.
     * Instances of this class represent an immutable square grid of dark and light cells.
     * The class provides static factory functions to create a QR Code from text or binary data.
     * The class covers the QR Code Model 2 specification, supporting all versions (sizes)
     * from 1 to 40, all 4 error correction levels, and 4 character encoding modes.
     *
     * Ways to create a QR Code object:
     * - High level: Take the payload data and call QrCode.encodeText() or QrCode.encodeBinary().
     * - Mid level: Custom-make the list of segments and call QrCode.encodeSegments().
     * - Low level: Custom-make the array of data codeword bytes (including
     *   segment headers and final padding, excluding error correction codewords),
     *   supply the appropriate version number, and call the QrCode() constructor.
     * (Note that all ways require supplying the desired error correction level.)
     */
    class QrCode {
        /*-- Constructor (low level) and fields --*/
        // Creates a new QR Code with the given version number,
        // error correction level, data codeword bytes, and mask number.
        // This is a low-level API that most users should not use directly.
        // A mid-level API is the encodeSegments() function.
        constructor(
        // The version number of this QR Code, which is between 1 and 40 (inclusive).
        // This determines the size of this barcode.
        version, 
        // The error correction level used in this QR Code.
        errorCorrectionLevel, dataCodewords, msk) {
            this.version = version;
            this.errorCorrectionLevel = errorCorrectionLevel;
            // The modules of this QR Code (false = light, true = dark).
            // Immutable after constructor finishes. Accessed through getModule().
            this.modules = [];
            // Indicates function modules that are not subjected to masking. Discarded when constructor finishes.
            this.isFunction = [];
            // Check scalar arguments
            if (version < QrCode.MIN_VERSION || version > QrCode.MAX_VERSION)
                throw new RangeError("Version value out of range");
            if (msk < -1 || msk > 7)
                throw new RangeError("Mask value out of range");
            this.size = version * 4 + 17;
            // Initialize both grids to be size*size arrays of Boolean false
            let row = [];
            for (let i = 0; i < this.size; i++)
                row.push(false);
            for (let i = 0; i < this.size; i++) {
                this.modules.push(row.slice()); // Initially all light
                this.isFunction.push(row.slice());
            }
            // Compute ECC, draw modules
            this.drawFunctionPatterns();
            const allCodewords = this.addEccAndInterleave(dataCodewords);
            this.drawCodewords(allCodewords);
            // Do masking
            if (msk == -1) { // Automatically choose best mask
                let minPenalty = 1000000000;
                for (let i = 0; i < 8; i++) {
                    this.applyMask(i);
                    this.drawFormatBits(i);
                    const penalty = this.getPenaltyScore();
                    if (penalty < minPenalty) {
                        msk = i;
                        minPenalty = penalty;
                    }
                    this.applyMask(i); // Undoes the mask due to XOR
                }
            }
            assert(0 <= msk && msk <= 7);
            this.mask = msk;
            this.applyMask(msk); // Apply the final choice of mask
            this.drawFormatBits(msk); // Overwrite old format bits
            this.isFunction = [];
        }
        /*-- Static factory functions (high level) --*/
        // Returns a QR Code representing the given Unicode text string at the given error correction level.
        // As a conservative upper bound, this function is guaranteed to succeed for strings that have 738 or fewer
        // Unicode code points (not UTF-16 code units) if the low error correction level is used. The smallest possible
        // QR Code version is automatically chosen for the output. The ECC level of the result may be higher than the
        // ecl argument if it can be done without increasing the version.
        static encodeText(text, ecl) {
            const segs = qrcodegen.QrSegment.makeSegments(text);
            return QrCode.encodeSegments(segs, ecl);
        }
        // Returns a QR Code representing the given binary data at the given error correction level.
        // This function always encodes using the binary segment mode, not any text mode. The maximum number of
        // bytes allowed is 2953. The smallest possible QR Code version is automatically chosen for the output.
        // The ECC level of the result may be higher than the ecl argument if it can be done without increasing the version.
        static encodeBinary(data, ecl) {
            const seg = qrcodegen.QrSegment.makeBytes(data);
            return QrCode.encodeSegments([seg], ecl);
        }
        /*-- Static factory functions (mid level) --*/
        // Returns a QR Code representing the given segments with the given encoding parameters.
        // The smallest possible QR Code version within the given range is automatically
        // chosen for the output. Iff boostEcl is true, then the ECC level of the result
        // may be higher than the ecl argument if it can be done without increasing the
        // version. The mask number is either between 0 to 7 (inclusive) to force that
        // mask, or -1 to automatically choose an appropriate mask (which may be slow).
        // This function allows the user to create a custom sequence of segments that switches
        // between modes (such as alphanumeric and byte) to encode text in less space.
        // This is a mid-level API; the high-level API is encodeText() and encodeBinary().
        static encodeSegments(segs, ecl, minVersion = 1, maxVersion = 40, mask = -1, boostEcl = true) {
            if (!(QrCode.MIN_VERSION <= minVersion && minVersion <= maxVersion && maxVersion <= QrCode.MAX_VERSION)
                || mask < -1 || mask > 7)
                throw new RangeError("Invalid value");
            // Find the minimal version number to use
            let version;
            let dataUsedBits;
            for (version = minVersion;; version++) {
                const dataCapacityBits = QrCode.getNumDataCodewords(version, ecl) * 8; // Number of data bits available
                const usedBits = QrSegment.getTotalBits(segs, version);
                if (usedBits <= dataCapacityBits) {
                    dataUsedBits = usedBits;
                    break; // This version number is found to be suitable
                }
                if (version >= maxVersion) // All versions in the range could not fit the given data
                    throw new RangeError("Data too long");
            }
            // Increase the error correction level while the data still fits in the current version number
            for (const newEcl of [QrCode.Ecc.MEDIUM, QrCode.Ecc.QUARTILE, QrCode.Ecc.HIGH]) { // From low to high
                if (boostEcl && dataUsedBits <= QrCode.getNumDataCodewords(version, newEcl) * 8)
                    ecl = newEcl;
            }
            // Concatenate all segments to create the data bit string
            let bb = [];
            for (const seg of segs) {
                appendBits(seg.mode.modeBits, 4, bb);
                appendBits(seg.numChars, seg.mode.numCharCountBits(version), bb);
                for (const b of seg.getData())
                    bb.push(b);
            }
            assert(bb.length == dataUsedBits);
            // Add terminator and pad up to a byte if applicable
            const dataCapacityBits = QrCode.getNumDataCodewords(version, ecl) * 8;
            assert(bb.length <= dataCapacityBits);
            appendBits(0, Math.min(4, dataCapacityBits - bb.length), bb);
            appendBits(0, (8 - bb.length % 8) % 8, bb);
            assert(bb.length % 8 == 0);
            // Pad with alternating bytes until data capacity is reached
            for (let padByte = 0xEC; bb.length < dataCapacityBits; padByte ^= 0xEC ^ 0x11)
                appendBits(padByte, 8, bb);
            // Pack bits into bytes in big endian
            let dataCodewords = [];
            while (dataCodewords.length * 8 < bb.length)
                dataCodewords.push(0);
            bb.forEach((b, i) => dataCodewords[i >>> 3] |= b << (7 - (i & 7)));
            // Create the QR Code object
            return new QrCode(version, ecl, dataCodewords, mask);
        }
        /*-- Accessor methods --*/
        // Returns the color of the module (pixel) at the given coordinates, which is false
        // for light or true for dark. The top left corner has the coordinates (x=0, y=0).
        // If the given coordinates are out of bounds, then false (light) is returned.
        getModule(x, y) {
            return 0 <= x && x < this.size && 0 <= y && y < this.size && this.modules[y][x];
        }
        /*-- Private helper methods for constructor: Drawing function modules --*/
        // Reads this object's version field, and draws and marks all function modules.
        drawFunctionPatterns() {
            // Draw horizontal and vertical timing patterns
            for (let i = 0; i < this.size; i++) {
                this.setFunctionModule(6, i, i % 2 == 0);
                this.setFunctionModule(i, 6, i % 2 == 0);
            }
            // Draw 3 finder patterns (all corners except bottom right; overwrites some timing modules)
            this.drawFinderPattern(3, 3);
            this.drawFinderPattern(this.size - 4, 3);
            this.drawFinderPattern(3, this.size - 4);
            // Draw numerous alignment patterns
            const alignPatPos = this.getAlignmentPatternPositions();
            const numAlign = alignPatPos.length;
            for (let i = 0; i < numAlign; i++) {
                for (let j = 0; j < numAlign; j++) {
                    // Don't draw on the three finder corners
                    if (!(i == 0 && j == 0 || i == 0 && j == numAlign - 1 || i == numAlign - 1 && j == 0))
                        this.drawAlignmentPattern(alignPatPos[i], alignPatPos[j]);
                }
            }
            // Draw configuration data
            this.drawFormatBits(0); // Dummy mask value; overwritten later in the constructor
            this.drawVersion();
        }
        // Draws two copies of the format bits (with its own error correction code)
        // based on the given mask and this object's error correction level field.
        drawFormatBits(mask) {
            // Calculate error correction code and pack bits
            const data = this.errorCorrectionLevel.formatBits << 3 | mask; // errCorrLvl is uint2, mask is uint3
            let rem = data;
            for (let i = 0; i < 10; i++)
                rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
            const bits = (data << 10 | rem) ^ 0x5412; // uint15
            assert(bits >>> 15 == 0);
            // Draw first copy
            for (let i = 0; i <= 5; i++)
                this.setFunctionModule(8, i, getBit(bits, i));
            this.setFunctionModule(8, 7, getBit(bits, 6));
            this.setFunctionModule(8, 8, getBit(bits, 7));
            this.setFunctionModule(7, 8, getBit(bits, 8));
            for (let i = 9; i < 15; i++)
                this.setFunctionModule(14 - i, 8, getBit(bits, i));
            // Draw second copy
            for (let i = 0; i < 8; i++)
                this.setFunctionModule(this.size - 1 - i, 8, getBit(bits, i));
            for (let i = 8; i < 15; i++)
                this.setFunctionModule(8, this.size - 15 + i, getBit(bits, i));
            this.setFunctionModule(8, this.size - 8, true); // Always dark
        }
        // Draws two copies of the version bits (with its own error correction code),
        // based on this object's version field, iff 7 <= version <= 40.
        drawVersion() {
            if (this.version < 7)
                return;
            // Calculate error correction code and pack bits
            let rem = this.version; // version is uint6, in the range [7, 40]
            for (let i = 0; i < 12; i++)
                rem = (rem << 1) ^ ((rem >>> 11) * 0x1F25);
            const bits = this.version << 12 | rem; // uint18
            assert(bits >>> 18 == 0);
            // Draw two copies
            for (let i = 0; i < 18; i++) {
                const color = getBit(bits, i);
                const a = this.size - 11 + i % 3;
                const b = Math.floor(i / 3);
                this.setFunctionModule(a, b, color);
                this.setFunctionModule(b, a, color);
            }
        }
        // Draws a 9*9 finder pattern including the border separator,
        // with the center module at (x, y). Modules can be out of bounds.
        drawFinderPattern(x, y) {
            for (let dy = -4; dy <= 4; dy++) {
                for (let dx = -4; dx <= 4; dx++) {
                    const dist = Math.max(Math.abs(dx), Math.abs(dy)); // Chebyshev/infinity norm
                    const xx = x + dx;
                    const yy = y + dy;
                    if (0 <= xx && xx < this.size && 0 <= yy && yy < this.size)
                        this.setFunctionModule(xx, yy, dist != 2 && dist != 4);
                }
            }
        }
        // Draws a 5*5 alignment pattern, with the center module
        // at (x, y). All modules must be in bounds.
        drawAlignmentPattern(x, y) {
            for (let dy = -2; dy <= 2; dy++) {
                for (let dx = -2; dx <= 2; dx++)
                    this.setFunctionModule(x + dx, y + dy, Math.max(Math.abs(dx), Math.abs(dy)) != 1);
            }
        }
        // Sets the color of a module and marks it as a function module.
        // Only used by the constructor. Coordinates must be in bounds.
        setFunctionModule(x, y, isDark) {
            this.modules[y][x] = isDark;
            this.isFunction[y][x] = true;
        }
        /*-- Private helper methods for constructor: Codewords and masking --*/
        // Returns a new byte string representing the given data with the appropriate error correction
        // codewords appended to it, based on this object's version and error correction level.
        addEccAndInterleave(data) {
            const ver = this.version;
            const ecl = this.errorCorrectionLevel;
            if (data.length != QrCode.getNumDataCodewords(ver, ecl))
                throw new RangeError("Invalid argument");
            // Calculate parameter numbers
            const numBlocks = QrCode.NUM_ERROR_CORRECTION_BLOCKS[ecl.ordinal][ver];
            const blockEccLen = QrCode.ECC_CODEWORDS_PER_BLOCK[ecl.ordinal][ver];
            const rawCodewords = Math.floor(QrCode.getNumRawDataModules(ver) / 8);
            const numShortBlocks = numBlocks - rawCodewords % numBlocks;
            const shortBlockLen = Math.floor(rawCodewords / numBlocks);
            // Split data into blocks and append ECC to each block
            let blocks = [];
            const rsDiv = QrCode.reedSolomonComputeDivisor(blockEccLen);
            for (let i = 0, k = 0; i < numBlocks; i++) {
                let dat = data.slice(k, k + shortBlockLen - blockEccLen + (i < numShortBlocks ? 0 : 1));
                k += dat.length;
                const ecc = QrCode.reedSolomonComputeRemainder(dat, rsDiv);
                if (i < numShortBlocks)
                    dat.push(0);
                blocks.push(dat.concat(ecc));
            }
            // Interleave (not concatenate) the bytes from every block into a single sequence
            let result = [];
            for (let i = 0; i < blocks[0].length; i++) {
                blocks.forEach((block, j) => {
                    // Skip the padding byte in short blocks
                    if (i != shortBlockLen - blockEccLen || j >= numShortBlocks)
                        result.push(block[i]);
                });
            }
            assert(result.length == rawCodewords);
            return result;
        }
        // Draws the given sequence of 8-bit codewords (data and error correction) onto the entire
        // data area of this QR Code. Function modules need to be marked off before this is called.
        drawCodewords(data) {
            if (data.length != Math.floor(QrCode.getNumRawDataModules(this.version) / 8))
                throw new RangeError("Invalid argument");
            let i = 0; // Bit index into the data
            // Do the funny zigzag scan
            for (let right = this.size - 1; right >= 1; right -= 2) { // Index of right column in each column pair
                if (right == 6)
                    right = 5;
                for (let vert = 0; vert < this.size; vert++) { // Vertical counter
                    for (let j = 0; j < 2; j++) {
                        const x = right - j; // Actual x coordinate
                        const upward = ((right + 1) & 2) == 0;
                        const y = upward ? this.size - 1 - vert : vert; // Actual y coordinate
                        if (!this.isFunction[y][x] && i < data.length * 8) {
                            this.modules[y][x] = getBit(data[i >>> 3], 7 - (i & 7));
                            i++;
                        }
                        // If this QR Code has any remainder bits (0 to 7), they were assigned as
                        // 0/false/light by the constructor and are left unchanged by this method
                    }
                }
            }
            assert(i == data.length * 8);
        }
        // XORs the codeword modules in this QR Code with the given mask pattern.
        // The function modules must be marked and the codeword bits must be drawn
        // before masking. Due to the arithmetic of XOR, calling applyMask() with
        // the same mask value a second time will undo the mask. A final well-formed
        // QR Code needs exactly one (not zero, two, etc.) mask applied.
        applyMask(mask) {
            if (mask < 0 || mask > 7)
                throw new RangeError("Mask value out of range");
            for (let y = 0; y < this.size; y++) {
                for (let x = 0; x < this.size; x++) {
                    let invert;
                    switch (mask) {
                        case 0:
                            invert = (x + y) % 2 == 0;
                            break;
                        case 1:
                            invert = y % 2 == 0;
                            break;
                        case 2:
                            invert = x % 3 == 0;
                            break;
                        case 3:
                            invert = (x + y) % 3 == 0;
                            break;
                        case 4:
                            invert = (Math.floor(x / 3) + Math.floor(y / 2)) % 2 == 0;
                            break;
                        case 5:
                            invert = x * y % 2 + x * y % 3 == 0;
                            break;
                        case 6:
                            invert = (x * y % 2 + x * y % 3) % 2 == 0;
                            break;
                        case 7:
                            invert = ((x + y) % 2 + x * y % 3) % 2 == 0;
                            break;
                        default: throw new Error("Unreachable");
                    }
                    if (!this.isFunction[y][x] && invert)
                        this.modules[y][x] = !this.modules[y][x];
                }
            }
        }
        // Calculates and returns the penalty score based on state of this QR Code's current modules.
        // This is used by the automatic mask choice algorithm to find the mask pattern that yields the lowest score.
        getPenaltyScore() {
            let result = 0;
            // Adjacent modules in row having same color, and finder-like patterns
            for (let y = 0; y < this.size; y++) {
                let runColor = false;
                let runX = 0;
                let runHistory = [0, 0, 0, 0, 0, 0, 0];
                for (let x = 0; x < this.size; x++) {
                    if (this.modules[y][x] == runColor) {
                        runX++;
                        if (runX == 5)
                            result += QrCode.PENALTY_N1;
                        else if (runX > 5)
                            result++;
                    }
                    else {
                        this.finderPenaltyAddHistory(runX, runHistory);
                        if (!runColor)
                            result += this.finderPenaltyCountPatterns(runHistory) * QrCode.PENALTY_N3;
                        runColor = this.modules[y][x];
                        runX = 1;
                    }
                }
                result += this.finderPenaltyTerminateAndCount(runColor, runX, runHistory) * QrCode.PENALTY_N3;
            }
            // Adjacent modules in column having same color, and finder-like patterns
            for (let x = 0; x < this.size; x++) {
                let runColor = false;
                let runY = 0;
                let runHistory = [0, 0, 0, 0, 0, 0, 0];
                for (let y = 0; y < this.size; y++) {
                    if (this.modules[y][x] == runColor) {
                        runY++;
                        if (runY == 5)
                            result += QrCode.PENALTY_N1;
                        else if (runY > 5)
                            result++;
                    }
                    else {
                        this.finderPenaltyAddHistory(runY, runHistory);
                        if (!runColor)
                            result += this.finderPenaltyCountPatterns(runHistory) * QrCode.PENALTY_N3;
                        runColor = this.modules[y][x];
                        runY = 1;
                    }
                }
                result += this.finderPenaltyTerminateAndCount(runColor, runY, runHistory) * QrCode.PENALTY_N3;
            }
            // 2*2 blocks of modules having same color
            for (let y = 0; y < this.size - 1; y++) {
                for (let x = 0; x < this.size - 1; x++) {
                    const color = this.modules[y][x];
                    if (color == this.modules[y][x + 1] &&
                        color == this.modules[y + 1][x] &&
                        color == this.modules[y + 1][x + 1])
                        result += QrCode.PENALTY_N2;
                }
            }
            // Balance of dark and light modules
            let dark = 0;
            for (const row of this.modules)
                dark = row.reduce((sum, color) => sum + (color ? 1 : 0), dark);
            const total = this.size * this.size; // Note that size is odd, so dark/total != 1/2
            // Compute the smallest integer k >= 0 such that (45-5k)% <= dark/total <= (55+5k)%
            const k = Math.ceil(Math.abs(dark * 20 - total * 10) / total) - 1;
            assert(0 <= k && k <= 9);
            result += k * QrCode.PENALTY_N4;
            assert(0 <= result && result <= 2568888); // Non-tight upper bound based on default values of PENALTY_N1, ..., N4
            return result;
        }
        /*-- Private helper functions --*/
        // Returns an ascending list of positions of alignment patterns for this version number.
        // Each position is in the range [0,177), and are used on both the x and y axes.
        // This could be implemented as lookup table of 40 variable-length lists of integers.
        getAlignmentPatternPositions() {
            if (this.version == 1)
                return [];
            else {
                const numAlign = Math.floor(this.version / 7) + 2;
                const step = (this.version == 32) ? 26 :
                    Math.ceil((this.version * 4 + 4) / (numAlign * 2 - 2)) * 2;
                let result = [6];
                for (let pos = this.size - 7; result.length < numAlign; pos -= step)
                    result.splice(1, 0, pos);
                return result;
            }
        }
        // Returns the number of data bits that can be stored in a QR Code of the given version number, after
        // all function modules are excluded. This includes remainder bits, so it might not be a multiple of 8.
        // The result is in the range [208, 29648]. This could be implemented as a 40-entry lookup table.
        static getNumRawDataModules(ver) {
            if (ver < QrCode.MIN_VERSION || ver > QrCode.MAX_VERSION)
                throw new RangeError("Version number out of range");
            let result = (16 * ver + 128) * ver + 64;
            if (ver >= 2) {
                const numAlign = Math.floor(ver / 7) + 2;
                result -= (25 * numAlign - 10) * numAlign - 55;
                if (ver >= 7)
                    result -= 36;
            }
            assert(208 <= result && result <= 29648);
            return result;
        }
        // Returns the number of 8-bit data (i.e. not error correction) codewords contained in any
        // QR Code of the given version number and error correction level, with remainder bits discarded.
        // This stateless pure function could be implemented as a (40*4)-cell lookup table.
        static getNumDataCodewords(ver, ecl) {
            return Math.floor(QrCode.getNumRawDataModules(ver) / 8) -
                QrCode.ECC_CODEWORDS_PER_BLOCK[ecl.ordinal][ver] *
                    QrCode.NUM_ERROR_CORRECTION_BLOCKS[ecl.ordinal][ver];
        }
        // Returns a Reed-Solomon ECC generator polynomial for the given degree. This could be
        // implemented as a lookup table over all possible parameter values, instead of as an algorithm.
        static reedSolomonComputeDivisor(degree) {
            if (degree < 1 || degree > 255)
                throw new RangeError("Degree out of range");
            // Polynomial coefficients are stored from highest to lowest power, excluding the leading term which is always 1.
            // For example the polynomial x^3 + 255x^2 + 8x + 93 is stored as the uint8 array [255, 8, 93].
            let result = [];
            for (let i = 0; i < degree - 1; i++)
                result.push(0);
            result.push(1); // Start off with the monomial x^0
            // Compute the product polynomial (x - r^0) * (x - r^1) * (x - r^2) * ... * (x - r^{degree-1}),
            // and drop the highest monomial term which is always 1x^degree.
            // Note that r = 0x02, which is a generator element of this field GF(2^8/0x11D).
            let root = 1;
            for (let i = 0; i < degree; i++) {
                // Multiply the current product by (x - r^i)
                for (let j = 0; j < result.length; j++) {
                    result[j] = QrCode.reedSolomonMultiply(result[j], root);
                    if (j + 1 < result.length)
                        result[j] ^= result[j + 1];
                }
                root = QrCode.reedSolomonMultiply(root, 0x02);
            }
            return result;
        }
        // Returns the Reed-Solomon error correction codeword for the given data and divisor polynomials.
        static reedSolomonComputeRemainder(data, divisor) {
            let result = divisor.map(_ => 0);
            for (const b of data) { // Polynomial division
                const factor = b ^ result.shift();
                result.push(0);
                divisor.forEach((coef, i) => result[i] ^= QrCode.reedSolomonMultiply(coef, factor));
            }
            return result;
        }
        // Returns the product of the two given field elements modulo GF(2^8/0x11D). The arguments and result
        // are unsigned 8-bit integers. This could be implemented as a lookup table of 256*256 entries of uint8.
        static reedSolomonMultiply(x, y) {
            if (x >>> 8 != 0 || y >>> 8 != 0)
                throw new RangeError("Byte out of range");
            // Russian peasant multiplication
            let z = 0;
            for (let i = 7; i >= 0; i--) {
                z = (z << 1) ^ ((z >>> 7) * 0x11D);
                z ^= ((y >>> i) & 1) * x;
            }
            assert(z >>> 8 == 0);
            return z;
        }
        // Can only be called immediately after a light run is added, and
        // returns either 0, 1, or 2. A helper function for getPenaltyScore().
        finderPenaltyCountPatterns(runHistory) {
            const n = runHistory[1];
            assert(n <= this.size * 3);
            const core = n > 0 && runHistory[2] == n && runHistory[3] == n * 3 && runHistory[4] == n && runHistory[5] == n;
            return (core && runHistory[0] >= n * 4 && runHistory[6] >= n ? 1 : 0)
                + (core && runHistory[6] >= n * 4 && runHistory[0] >= n ? 1 : 0);
        }
        // Must be called at the end of a line (row or column) of modules. A helper function for getPenaltyScore().
        finderPenaltyTerminateAndCount(currentRunColor, currentRunLength, runHistory) {
            if (currentRunColor) { // Terminate dark run
                this.finderPenaltyAddHistory(currentRunLength, runHistory);
                currentRunLength = 0;
            }
            currentRunLength += this.size; // Add light border to final run
            this.finderPenaltyAddHistory(currentRunLength, runHistory);
            return this.finderPenaltyCountPatterns(runHistory);
        }
        // Pushes the given value to the front and drops the last value. A helper function for getPenaltyScore().
        finderPenaltyAddHistory(currentRunLength, runHistory) {
            if (runHistory[0] == 0)
                currentRunLength += this.size; // Add light border to initial run
            runHistory.pop();
            runHistory.unshift(currentRunLength);
        }
    }
    /*-- Constants and tables --*/
    // The minimum version number supported in the QR Code Model 2 standard.
    QrCode.MIN_VERSION = 1;
    // The maximum version number supported in the QR Code Model 2 standard.
    QrCode.MAX_VERSION = 40;
    // For use in getPenaltyScore(), when evaluating which mask is best.
    QrCode.PENALTY_N1 = 3;
    QrCode.PENALTY_N2 = 3;
    QrCode.PENALTY_N3 = 40;
    QrCode.PENALTY_N4 = 10;
    QrCode.ECC_CODEWORDS_PER_BLOCK = [
        // Version: (note that index 0 is for padding, and is set to an illegal value)
        //0,  1,  2,  3,  4,  5,  6,  7,  8,  9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40    Error correction level
        [-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
        [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28],
        [-1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30],
        [-1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30], // High
    ];
    QrCode.NUM_ERROR_CORRECTION_BLOCKS = [
        // Version: (note that index 0 is for padding, and is set to an illegal value)
        //0, 1, 2, 3, 4, 5, 6, 7, 8, 9,10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40    Error correction level
        [-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25],
        [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49],
        [-1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68],
        [-1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81], // High
    ];
    qrcodegen.QrCode = QrCode;
    // Appends the given number of low-order bits of the given value
    // to the given buffer. Requires 0 <= len <= 31 and 0 <= val < 2^len.
    function appendBits(val, len, bb) {
        if (len < 0 || len > 31 || val >>> len != 0)
            throw new RangeError("Value out of range");
        for (let i = len - 1; i >= 0; i--) // Append bit by bit
            bb.push((val >>> i) & 1);
    }
    // Returns true iff the i'th bit of x is set to 1.
    function getBit(x, i) {
        return ((x >>> i) & 1) != 0;
    }
    // Throws an exception if the given condition is false.
    function assert(cond) {
        if (!cond)
            throw new Error("Assertion error");
    }
    /*---- Data segment class ----*/
    /*
     * A segment of character/binary/control data in a QR Code symbol.
     * Instances of this class are immutable.
     * The mid-level way to create a segment is to take the payload data
     * and call a static factory function such as QrSegment.makeNumeric().
     * The low-level way to create a segment is to custom-make the bit buffer
     * and call the QrSegment() constructor with appropriate values.
     * This segment class imposes no length restrictions, but QR Codes have restrictions.
     * Even in the most favorable conditions, a QR Code can only hold 7089 characters of data.
     * Any segment longer than this is meaningless for the purpose of generating QR Codes.
     */
    class QrSegment {
        /*-- Constructor (low level) and fields --*/
        // Creates a new QR Code segment with the given attributes and data.
        // The character count (numChars) must agree with the mode and the bit buffer length,
        // but the constraint isn't checked. The given bit buffer is cloned and stored.
        constructor(
        // The mode indicator of this segment.
        mode, 
        // The length of this segment's unencoded data. Measured in characters for
        // numeric/alphanumeric/kanji mode, bytes for byte mode, and 0 for ECI mode.
        // Always zero or positive. Not the same as the data's bit length.
        numChars, 
        // The data bits of this segment. Accessed through getData().
        bitData) {
            this.mode = mode;
            this.numChars = numChars;
            this.bitData = bitData;
            if (numChars < 0)
                throw new RangeError("Invalid argument");
            this.bitData = bitData.slice(); // Make defensive copy
        }
        /*-- Static factory functions (mid level) --*/
        // Returns a segment representing the given binary data encoded in
        // byte mode. All input byte arrays are acceptable. Any text string
        // can be converted to UTF-8 bytes and encoded as a byte mode segment.
        static makeBytes(data) {
            let bb = [];
            for (const b of data)
                appendBits(b, 8, bb);
            return new QrSegment(QrSegment.Mode.BYTE, data.length, bb);
        }
        // Returns a segment representing the given string of decimal digits encoded in numeric mode.
        static makeNumeric(digits) {
            if (!QrSegment.isNumeric(digits))
                throw new RangeError("String contains non-numeric characters");
            let bb = [];
            for (let i = 0; i < digits.length;) { // Consume up to 3 digits per iteration
                const n = Math.min(digits.length - i, 3);
                appendBits(parseInt(digits.substring(i, i + n), 10), n * 3 + 1, bb);
                i += n;
            }
            return new QrSegment(QrSegment.Mode.NUMERIC, digits.length, bb);
        }
        // Returns a segment representing the given text string encoded in alphanumeric mode.
        // The characters allowed are: 0 to 9, A to Z (uppercase only), space,
        // dollar, percent, asterisk, plus, hyphen, period, slash, colon.
        static makeAlphanumeric(text) {
            if (!QrSegment.isAlphanumeric(text))
                throw new RangeError("String contains unencodable characters in alphanumeric mode");
            let bb = [];
            let i;
            for (i = 0; i + 2 <= text.length; i += 2) { // Process groups of 2
                let temp = QrSegment.ALPHANUMERIC_CHARSET.indexOf(text.charAt(i)) * 45;
                temp += QrSegment.ALPHANUMERIC_CHARSET.indexOf(text.charAt(i + 1));
                appendBits(temp, 11, bb);
            }
            if (i < text.length) // 1 character remaining
                appendBits(QrSegment.ALPHANUMERIC_CHARSET.indexOf(text.charAt(i)), 6, bb);
            return new QrSegment(QrSegment.Mode.ALPHANUMERIC, text.length, bb);
        }
        // Returns a new mutable list of zero or more segments to represent the given Unicode text string.
        // The result may use various segment modes and switch modes to optimize the length of the bit stream.
        static makeSegments(text) {
            // Select the most efficient segment encoding automatically
            if (text == "")
                return [];
            else if (QrSegment.isNumeric(text))
                return [QrSegment.makeNumeric(text)];
            else if (QrSegment.isAlphanumeric(text))
                return [QrSegment.makeAlphanumeric(text)];
            else
                return [QrSegment.makeBytes(QrSegment.toUtf8ByteArray(text))];
        }
        // Returns a segment representing an Extended Channel Interpretation
        // (ECI) designator with the given assignment value.
        static makeEci(assignVal) {
            let bb = [];
            if (assignVal < 0)
                throw new RangeError("ECI assignment value out of range");
            else if (assignVal < (1 << 7))
                appendBits(assignVal, 8, bb);
            else if (assignVal < (1 << 14)) {
                appendBits(0b10, 2, bb);
                appendBits(assignVal, 14, bb);
            }
            else if (assignVal < 1000000) {
                appendBits(0b110, 3, bb);
                appendBits(assignVal, 21, bb);
            }
            else
                throw new RangeError("ECI assignment value out of range");
            return new QrSegment(QrSegment.Mode.ECI, 0, bb);
        }
        // Tests whether the given string can be encoded as a segment in numeric mode.
        // A string is encodable iff each character is in the range 0 to 9.
        static isNumeric(text) {
            return QrSegment.NUMERIC_REGEX.test(text);
        }
        // Tests whether the given string can be encoded as a segment in alphanumeric mode.
        // A string is encodable iff each character is in the following set: 0 to 9, A to Z
        // (uppercase only), space, dollar, percent, asterisk, plus, hyphen, period, slash, colon.
        static isAlphanumeric(text) {
            return QrSegment.ALPHANUMERIC_REGEX.test(text);
        }
        /*-- Methods --*/
        // Returns a new copy of the data bits of this segment.
        getData() {
            return this.bitData.slice(); // Make defensive copy
        }
        // (Package-private) Calculates and returns the number of bits needed to encode the given segments at
        // the given version. The result is infinity if a segment has too many characters to fit its length field.
        static getTotalBits(segs, version) {
            let result = 0;
            for (const seg of segs) {
                const ccbits = seg.mode.numCharCountBits(version);
                if (seg.numChars >= (1 << ccbits))
                    return Infinity; // The segment's length doesn't fit the field's bit width
                result += 4 + ccbits + seg.bitData.length;
            }
            return result;
        }
        // Returns a new array of bytes representing the given string encoded in UTF-8.
        static toUtf8ByteArray(str) {
            str = encodeURI(str);
            let result = [];
            for (let i = 0; i < str.length; i++) {
                if (str.charAt(i) != "%")
                    result.push(str.charCodeAt(i));
                else {
                    result.push(parseInt(str.substring(i + 1, i + 3), 16));
                    i += 2;
                }
            }
            return result;
        }
    }
    /*-- Constants --*/
    // Describes precisely all strings that are encodable in numeric mode.
    QrSegment.NUMERIC_REGEX = /^[0-9]*$/;
    // Describes precisely all strings that are encodable in alphanumeric mode.
    QrSegment.ALPHANUMERIC_REGEX = /^[A-Z0-9 $%*+.\/:-]*$/;
    // The set of all legal characters in alphanumeric mode,
    // where each character value maps to the index in the string.
    QrSegment.ALPHANUMERIC_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:";
    qrcodegen.QrSegment = QrSegment;
})(qrcodegen || (qrcodegen = {}));
/*---- Public helper enumeration ----*/
(function (qrcodegen) {
    var QrCode;
    (function (QrCode) {
        /*
         * The error correction level in a QR Code symbol. Immutable.
         */
        class Ecc {
            /*-- Constructor and fields --*/
            constructor(
            // In the range 0 to 3 (unsigned 2-bit integer).
            ordinal, 
            // (Package-private) In the range 0 to 3 (unsigned 2-bit integer).
            formatBits) {
                this.ordinal = ordinal;
                this.formatBits = formatBits;
            }
        }
        /*-- Constants --*/
        Ecc.LOW = new Ecc(0, 1); // The QR Code can tolerate about  7% erroneous codewords
        Ecc.MEDIUM = new Ecc(1, 0); // The QR Code can tolerate about 15% erroneous codewords
        Ecc.QUARTILE = new Ecc(2, 3); // The QR Code can tolerate about 25% erroneous codewords
        Ecc.HIGH = new Ecc(3, 2); // The QR Code can tolerate about 30% erroneous codewords
        QrCode.Ecc = Ecc;
    })(QrCode = qrcodegen.QrCode || (qrcodegen.QrCode = {}));
})(qrcodegen || (qrcodegen = {}));
/*---- Public helper enumeration ----*/
(function (qrcodegen) {
    var QrSegment;
    (function (QrSegment) {
        /*
         * Describes how a segment's data bits are interpreted. Immutable.
         */
        class Mode {
            /*-- Constructor and fields --*/
            constructor(
            // The mode indicator bits, which is a uint4 value (range 0 to 15).
            modeBits, 
            // Number of character count bits for three different version ranges.
            numBitsCharCount) {
                this.modeBits = modeBits;
                this.numBitsCharCount = numBitsCharCount;
            }
            /*-- Method --*/
            // (Package-private) Returns the bit width of the character count field for a segment in
            // this mode in a QR Code at the given version number. The result is in the range [0, 16].
            numCharCountBits(ver) {
                return this.numBitsCharCount[Math.floor((ver + 7) / 17)];
            }
        }
        /*-- Constants --*/
        Mode.NUMERIC = new Mode(0x1, [10, 12, 14]);
        Mode.ALPHANUMERIC = new Mode(0x2, [9, 11, 13]);
        Mode.BYTE = new Mode(0x4, [8, 16, 16]);
        Mode.KANJI = new Mode(0x8, [8, 10, 12]);
        Mode.ECI = new Mode(0x7, [0, 0, 0]);
        QrSegment.Mode = Mode;
    })(QrSegment = qrcodegen.QrSegment || (qrcodegen.QrSegment = {}));
})(qrcodegen || (qrcodegen = {}));
</script>

<script>
let CUR=null, TAB='logs', logTimer=null, INSTMAP={}, LAST_REFRESH=0;
const $=id=>document.getElementById(id);

async function api(path,method='GET',body){
  const o={method,headers:{}};
  if(body){o.headers['Content-Type']='application/json';o.body=JSON.stringify(body);}
  const r=await fetch(path,o);
  return r.json();
}
function badge(s){return `<span class="badge ${s}">${s}</span>`;}
// measured route ping to 2b2t: median of the recent checks (Proxies → Route ping to 2b2t)
function rpClass(ms,state){ if(state==='failing') return 'r-bad'; if(ms==null) return ''; return ms<70?'r-good':(ms<120?'r-ok':'r-bad'); }
function routeTag(r){
  if(!r) return '';
  if(r.state==='failing') return `<span class="rping r-bad" title="this bot's route to 2b2t failed its recent checks">⚠ route failing</span>`;
  if(r.ms==null) return '';
  const tip=`ping to 2b2t ${r.via==='direct'?'on the direct line':'through its proxy'} (median of recent checks`+(r.jitter?`, ±${Math.round(r.jitter)} ms`:'')+')'+(r.state==='flaky'?' — failed a recent check':'');
  return `<span class="rping ${rpClass(r.ms,r.state)}" title="${esc(tip)}">${r.state==='flaky'?'⚠ ':''}${Math.round(r.ms)} ms${r.via==='direct'?' · direct':''}</span>`;
}
function connLabel(c){
  if(!c) return 'Offline';
  if(c.state==='in-queue') return 'In queue'+(c.queue!=null?(' · #'+c.queue):'');
  const label=({offline:'Offline',online:'Online',updating:'Updating…',restarting:'Restarting…',reconnecting:'Reconnecting…'})[c.state]||c.state;
  return label+(c.detail?(' · '+c.detail):'');
}
async function toggleAuto(name,enabled){
  await api(`/api/instances/${encodeURIComponent(name)}/autostart`,'POST',{enabled});
  refresh();
}
function fmtBytes(n){ if(!n)return'0'; if(n>=1e9)return (n/1e9).toFixed(1)+' GB'; if(n>=1e6)return Math.round(n/1e6)+' MB'; return Math.max(1,Math.round(n/1e3))+' KB'; }
function thr(){ return (SETTINGS&&SETTINGS.thresholds)||{cpu_pct:85,mem_pct:85,disk_pct:90}; }
function lvl(pct,t){ return pct>=Math.min(100,t+10)?'crit':(pct>=t?'warn':''); }
let HOST=null;
async function loadHost(){ try{ HOST=await api('/api/system/info'); }catch(e){ return; } renderHost(); updateSidebarLive(); }
function gauge(label,pct,valstr,t){
  pct=Math.max(0,Math.min(100,Math.round(pct||0)));
  return `<div class="gauge ${lvl(pct,t)}"><div class="k"><span>${label}</span><span>${pct}%</span></div><div class="v">${valstr}</div><div class="b"><i style="width:${pct}%"></i></div></div>`;
}
function hostCpu(h){
  // -> {pct, txt}: real utilisation when the host reports it (Windows), else load average / cores (Linux)
  const cores=(h&&h.cpus)||1;
  if(h&&h.cpu_pct!=null){
    const phys=h.cpus_physical?(' ('+h.cpus_physical+' physical)'):'';
    return {pct:Math.min(100,Math.round(h.cpu_pct)), label:'CPU', txt:h.cpu_pct.toFixed(0)+'% of '+cores+' threads'+phys};
  }
  const l0=(h&&h.load)?h.load[0]:0;
  return {pct:Math.min(100,Math.round(100*l0/cores)), label:'CPU load', txt:((h&&h.load)?h.load[0].toFixed(2):'?')+' / '+cores+' cores'};
}
function renderHost(){
  const el=$('hostStrip'); if(!el||!HOST)return;
  const t=thr(), hc=hostCpu(HOST);
  el.innerHTML=
    gauge(hc.label,hc.pct,hc.txt,t.cpu_pct)+
    gauge('Memory',HOST.mem_total?100*HOST.mem_used/HOST.mem_total:0,fmtGB(HOST.mem_used)+' / '+fmtGB(HOST.mem_total),t.mem_pct)+
    gauge('Disk',HOST.disk_total?100*HOST.disk_used/HOST.disk_total:0,fmtGB(HOST.disk_used)+' / '+fmtGB(HOST.disk_total),t.disk_pct);
}
function statBars(s,limits){
  const t=thr(), cores=(HOST&&HOST.cpus)||1, memTotal=(HOST&&HOST.mem_total)||0;
  limits=limits||{};
  // CPU bar: relative to the instance's cpu cap if set, else to all cores
  const cpuCeil=limits.cpu||cores*100;
  const cpuShare=s.cpu_pct==null?0:Math.min(100,100*s.cpu_pct/cpuCeil);
  // RAM bar: relative to the memory cap if set, else to host total
  const memCeil=limits.memory_bytes||memTotal;
  const memPct=memCeil?Math.min(100,100*s.rss/memCeil):0;
  const cpuTxt=(s.cpu_pct==null?'…':s.cpu_pct+'%')+(limits.cpu?(' / '+limits.cpu+'%'):'');
  const memTxt=fmtBytes(s.rss)+(limits.memory?(' / '+limits.memory):'');
  return `<div class="cstats">
    <div class="cs ${lvl(cpuShare,t.cpu_pct)}"><div class="cl"><span>CPU</span><span>${cpuTxt}</span></div><div class="b"><i style="width:${cpuShare}%"></i></div></div>
    <div class="cs ${lvl(memPct,t.mem_pct)}"><div class="cl"><span>RAM</span><span>${memTxt}</span></div><div class="b"><i style="width:${memPct}%"></i></div></div>
  </div>`;
}
function renderThresholds(){
  const t=thr();
  $('thrRows').innerHTML=[['cpu_pct','CPU load'],['mem_pct','Memory'],['disk_pct','Disk']].map(([k,lbl])=>
    `<div class="frow"><div class="flabel">${lbl} <span class="unit">%</span></div><div class="fctrl"><input type="number" min="1" max="100" id="thr_${k}" value="${t[k]}" class="snum wide"></div></div>`).join('');
}
async function saveThresholds(){
  const thresholds={cpu_pct:+$('thr_cpu_pct').value,mem_pct:+$('thr_mem_pct').value,disk_pct:+$('thr_disk_pct').value};
  $('monMsg').style.color='var(--dim)'; $('monMsg').textContent='saving…';
  const d=await api('/api/settings','POST',{thresholds});
  if(d.error){ $('monMsg').style.color='var(--crash)'; $('monMsg').textContent='✗ '+d.error; return; }
  SETTINGS=d.settings; renderHost(); $('monMsg').textContent='✓ saved';
}

const NOT_EVENT_LABELS={job:'Job ran',watchdog:'Watchdog restarted',offline:'Bot offline',online:'Bot online'};
function renderNotifications(){
  const n=(SETTINGS&&SETTINGS.notifications)||{ntfy:{},apprise_urls:[],batching:{},events:{}};
  $('notNtfyOn').classList.toggle('on', !!(n.ntfy&&n.ntfy.enabled));
  $('notNtfyServer').value=(n.ntfy&&n.ntfy.server)||'https://ntfy.sh';
  $('notNtfyTopic').value=(n.ntfy&&n.ntfy.topic)||'';
  renderSubscribeHelper();
  const st=SETTINGS.ntfy_stats||{sent:0,retried:0,dropped:0,queued:0};
  $('notNtfyStats').textContent=`Since last restart: ${st.sent} sent`
    +(st.retried?`, ${st.retried} rate-limited (retried)`:'')
    +(st.dropped?`, ${st.dropped} dropped after retry`:'')
    +(st.queued?`, ${st.queued} queued right now`:'');
  $('notEventRows').innerHTML=Object.keys(NOT_EVENT_LABELS).map(k=>{
    const e=(n.events&&n.events[k])||{enabled:true,priority:3,tags:''};
    return `<div class="frow"><div class="flabel">${NOT_EVENT_LABELS[k]}</div><div class="fctrl" style="display:flex;gap:.4rem;align-items:center">
      <div class="tgl ${e.enabled?'on':''}" id="notEv_${k}_on" onclick="this.classList.toggle('on')" title="enabled"></div>
      <input type="number" min="1" max="5" id="notEv_${k}_pri" value="${e.priority}" class="snum" title="priority 1-5" style="width:3.2rem">
      <input type="text" id="notEv_${k}_tags" value="${esc(e.tags||'')}" placeholder="tags" style="flex:1;font-family:var(--mono);font-size:.72rem">
    </div></div>`;
  }).join('');
  $('notBatchOn').classList.toggle('on', !!(n.batching&&n.batching.enabled));
  $('notBatchWindow').value=(n.batching&&n.batching.window_seconds)||45;
  renderApprisePanel();
  $('notDiscordHook').value=(SETTINGS.schedules&&SETTINGS.schedules.notify_webhook)||'';
}
function renderSubscribeHelper(){
  const server=($('notNtfyServer').value||'https://ntfy.sh').replace(/\/+$/,'');
  const topic=$('notNtfyTopic').value.trim();
  const el=$('notSubscribe');
  if(!topic){ el.innerHTML='<span class="hint">enter a topic to see the subscribe link</span>'; return; }
  const url=server+'/'+encodeURIComponent(topic);
  const deepLink=ntfySchemeUrl(server, topic);
  // rendered client-side (vendored qrcodegen.js) rather than via a third-party image API -
  // the topic is the only secret on this channel, so sending it to an external service would leak it
  el.innerHTML=`<div>${qrSvg(url,90)}</div>
    <div>${deepLink?`<a class="go" href="${esc(deepLink)}" style="display:inline-block;text-decoration:none;padding:.4rem .7rem;border-radius:8px;margin-bottom:.4rem">📱 Open in ntfy app</a><br>`:''}
      <div class="hint" style="margin-bottom:.3rem">Open that on your phone to skip typing entirely, or scan the QR. Entering by hand instead? Server and Topic are two separate fields in the app — don't paste the combined link into the Server box, that 404s:</div>
      <div style="display:grid;grid-template-columns:auto 1fr auto;gap:.3rem .5rem;align-items:center;font-size:.78rem;margin-bottom:.4rem">
        <span class="hint" style="margin:0">Server</span>
        <code style="word-break:break-all">${esc(server)}</code>
        <button onclick="copyText('${jsq(server)}',this)" style="flex:none">Copy</button>
        <span class="hint" style="margin:0">Topic</span>
        <code style="word-break:break-all">${esc(topic)}</code>
        <button onclick="copyText('${jsq(topic)}',this)" style="flex:none">Copy</button>
      </div>
      <div class="hint" style="margin-bottom:.2rem">Full link (only for a "subscribe via URL" option):</div>
      <div style="display:flex;gap:.5rem;align-items:center;flex-wrap:wrap">
        <code style="font-size:.76rem;word-break:break-all">${esc(url)}</code>
        <button onclick="copyText('${jsq(url)}',this)" style="flex:none">Copy</button>
      </div></div>`;
}
function qrSvg(text, px){
  px = px || 160;
  const qr = qrcodegen.QrCode.encodeText(text, qrcodegen.QrCode.Ecc.MEDIUM);
  const n = qr.size, border = 4, dim = n + border*2;
  let cells = '';
  for(let y=0; y<n; y++){
    for(let x=0; x<n; x++){
      if(qr.getModule(x,y)) cells += `<rect x="${x+border}" y="${y+border}" width="1" height="1"/>`;
    }
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${dim} ${dim}" width="${px}" height="${px}" style="border-radius:8px;background:#fff;display:block">`
    + `<rect width="${dim}" height="${dim}" fill="#fff"/><g fill="#000">${cells}</g></svg>`;
}
function ntfySchemeUrl(server, topic){
  // The official ntfy Android app registers a custom "ntfy://" URI scheme (DetailActivity,
  // any host/path - see io.heckel.ntfy source) that opens straight into a pre-filled, correctly
  // split Add Subscription screen: ntfy://<host>[:port]/<topic>[?secure=false for http servers].
  // Tapping this (on the phone, e.g. opened from this page in a mobile browser) skips manual
  // Server/Topic entry - and QR scanning - entirely, so it's the fallback for apps/builds where
  // the QR scanner isn't available.
  try{
    const u = new URL((server||'https://ntfy.sh').trim());
    const secure = u.protocol !== 'http:';
    return `ntfy://${u.host}/${encodeURIComponent(topic||'')}${secure?'':'?secure=false'}`;
  }catch(e){ return ''; }
}
async function saveNtfy(){
  $('notNtfyMsg').style.color='var(--dim)'; $('notNtfyMsg').textContent='saving…';
  const notifications={...(SETTINGS.notifications||{}), ntfy:{
    enabled:$('notNtfyOn').classList.contains('on'),
    server:$('notNtfyServer').value.trim()||'https://ntfy.sh',
    topic:$('notNtfyTopic').value.trim()}};
  const d=await api('/api/settings','POST',{notifications});
  if(d.error){ $('notNtfyMsg').style.color='var(--crash)'; $('notNtfyMsg').textContent='✗ '+d.error; return; }
  SETTINGS=d.settings; $('notNtfyMsg').textContent='✓ saved'; renderSubscribeHelper();
}
async function saveEvents(){
  $('notEventMsg').style.color='var(--dim)'; $('notEventMsg').textContent='saving…';
  const events={};
  Object.keys(NOT_EVENT_LABELS).forEach(k=>{
    events[k]={enabled:$('notEv_'+k+'_on').classList.contains('on'), priority:+$('notEv_'+k+'_pri').value||3, tags:$('notEv_'+k+'_tags').value.trim()};
  });
  const notifications={...(SETTINGS.notifications||{}), events};
  const d=await api('/api/settings','POST',{notifications});
  if(d.error){ $('notEventMsg').style.color='var(--crash)'; $('notEventMsg').textContent='✗ '+d.error; return; }
  SETTINGS=d.settings; $('notEventMsg').textContent='✓ saved';
}
async function saveBatching(){
  $('notBatchMsg').style.color='var(--dim)'; $('notBatchMsg').textContent='saving…';
  const notifications={...(SETTINGS.notifications||{}), batching:{
    enabled:$('notBatchOn').classList.contains('on'), window_seconds:+$('notBatchWindow').value||45}};
  const d=await api('/api/settings','POST',{notifications});
  if(d.error){ $('notBatchMsg').style.color='var(--crash)'; $('notBatchMsg').textContent='✗ '+d.error; return; }
  SETTINGS=d.settings; $('notBatchMsg').textContent='✓ saved';
}
function renderApprisePanel(){
  const el=$('notApprisePanel');
  if(!SETTINGS.apprise_available){
    el.innerHTML=`<div style="font-size:.85rem;color:var(--txt);font-weight:600;margin-bottom:.35rem">Apprise <span class="hint" style="text-transform:none;letter-spacing:0">— optional, for Telegram / Pushover / Slack / etc</span></div>
      <div class="hint" style="margin-bottom:.6rem">Not installed on this box. ntfy above doesn't need this — only install it if you also want to fan out to other services. If this box's Python has no pip, enabling <b>System actions</b> (Settings → System) lets the install button run <code>sudo apt install python3-pip</code> for you automatically.</div>
      <div class="mbar"><span class="msg" id="notAppriseMsg" style="color:var(--dim);flex:1"></span><button class="go" onclick="installApprise()">📦 Install Apprise</button></div>`;
    return;
  }
  const urls=(SETTINGS.notifications&&SETTINGS.notifications.apprise_urls)||[];
  el.innerHTML=`<div style="font-size:.85rem;color:var(--txt);font-weight:600;margin-bottom:.35rem">Apprise <span class="hint" style="text-transform:none;letter-spacing:0">— one URL per line</span></div>
    <div class="hint" style="margin-bottom:.5rem">e.g. <code>tgram://token/chat_id</code>, <code>pover://user@token</code> — see Apprise's supported-services docs for the full URL syntax per service.</div>
    <textarea id="notAppriseUrls" rows="3" style="width:100%;font-family:var(--mono);font-size:.74rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:8px;padding:.5rem .6rem">${esc(urls.join('\n'))}</textarea>
    <div class="mbar" style="margin-top:.6rem"><span class="msg" id="notAppriseMsg" style="color:var(--dim);flex:1"></span>
      <button onclick="sendTestNotification('notAppriseMsg')">Send test</button>
      <button class="go" onclick="saveApprise()">Save</button></div>`;
}
async function installApprise(){
  $('notAppriseMsg').style.color='var(--dim)'; $('notAppriseMsg').textContent='installing… (can take a minute)';
  const d=await api('/api/notifications/apprise_install','POST',{});
  if(!d||!d.ok){ $('notAppriseMsg').style.color='var(--crash)'; $('notAppriseMsg').textContent='✗ install failed: '+((d&&(d.error||d.output))?(d.error||d.output).slice(-300):'unknown error'); return; }
  SETTINGS=await api('/api/settings'); renderApprisePanel();
}
async function saveApprise(){
  $('notAppriseMsg').style.color='var(--dim)'; $('notAppriseMsg').textContent='saving…';
  const urls=$('notAppriseUrls').value.split('\n').map(s=>s.trim()).filter(Boolean);
  const notifications={...(SETTINGS.notifications||{}), apprise_urls:urls};
  const d=await api('/api/settings','POST',{notifications});
  if(d.error){ $('notAppriseMsg').style.color='var(--crash)'; $('notAppriseMsg').textContent='✗ '+d.error; return; }
  SETTINGS=d.settings; $('notAppriseMsg').textContent='✓ saved';
}
async function saveDiscordHook(){
  $('notDiscordMsg').style.color='var(--dim)'; $('notDiscordMsg').textContent='saving…';
  const jobs=(SETTINGS.schedules&&SETTINGS.schedules.jobs)||[];
  const d=await api('/api/settings','POST',{schedules:{notify_webhook:$('notDiscordHook').value.trim(), jobs}});
  if(d.error){ $('notDiscordMsg').style.color='var(--crash)'; $('notDiscordMsg').textContent='✗ '+d.error; return; }
  SETTINGS=d.settings; $('notDiscordMsg').textContent='✓ saved';
}
async function sendTestNotification(msgId){
  const msgEl=$(msgId);
  if(msgEl){ msgEl.style.color='var(--dim)'; msgEl.textContent='sending test…'; }
  const d=await api('/api/notifications/test','POST',{});
  if(msgEl){ msgEl.style.color=(d&&d.ok)?'var(--dim)':'var(--crash)'; msgEl.textContent=(d&&d.ok)?'✓ sent (check your device)':'✗ failed'; }
}

/* ===================== My Notifications (per-person, per-bot prefs) ===================== */
let NOTIFY_PREFS_BUNDLE=null;

async function loadMyNotificationsView(){
  const el=$('viewNotifications');
  el.innerHTML='<div class="pagehd"><h1>🔔 My Notifications</h1><span class="sub">loading…</span></div>';
  let d;
  try{ d=await api('/api/notify_prefs'); }
  catch(e){ el.innerHTML='<div class="pagehd"><h1>🔔 My Notifications</h1></div><div class="panel hint">failed to load</div>'; return; }
  if(d.error){ el.innerHTML=`<div class="pagehd"><h1>🔔 My Notifications</h1></div><div class="panel hint">${esc(d.error)}</div>`; return; }
  NOTIFY_PREFS_BUNDLE=d;
  renderMyNotificationsView();
}

function renderMyNotificationsView(){
  const d=NOTIFY_PREFS_BUNDLE; if(!d) return;
  const el=$('viewNotifications');
  const url=(d.ntfy_server||'https://ntfy.sh').replace(/\/+$/,'')+'/'+encodeURIComponent(d.personal_topic||'');
  const deepLink=ntfySchemeUrl(d.ntfy_server, d.personal_topic);
  const catalog=d.catalog||{abm:[],proxy:[]};
  const chk=(bot,src,ev,checked)=>`<label style="display:inline-flex;align-items:center;gap:.35rem;font-size:.82rem;
      border:1px solid var(--line);padding:.35rem .6rem;border-radius:8px;cursor:pointer;margin:.2rem .4rem .2rem 0">
      <input type="checkbox" data-bot="${esc(bot)}" data-src="${src}" data-ev="${esc(ev.id)}" ${checked?'checked':''}> ${esc(ev.label)}</label>`;
  const groupByCategory=(evs)=>{
    const order=[], groups={};
    evs.forEach(ev=>{
      const c=ev.category||'Other';
      if(!groups[c]){ groups[c]=[]; order.push(c); }
      groups[c].push(ev);
    });
    return order.map(c=>({category:c, evs:groups[c]}));
  };
  const bots=d.bots||[];
  const rows=bots.length ? bots.map((b,bi)=>{
    const cur=b.prefs||{};
    const isAquarius=(b.sources||[]).includes('proxy');
    // flatten this bot's (source, category) groups into one dropdown-selectable list, so only
    // one category's checkboxes show at a time instead of a long wall of every event at once
    const groups=[];
    (b.sources||[]).forEach(src=>{
      groupByCategory(catalog[src]||[]).forEach(g=>groups.push({src, category:g.category, evs:g.evs}));
    });
    const selId=`notifCatSel_${bi}`;
    const options=groups.map((g,gi)=>`<option value="${gi}" data-label="${esc(g.category)}">${esc(g.category)}</option>`).join('');
    const panels=groups.map((g,gi)=>{
      const srcCur=cur[g.src]||{};
      const boxes=g.evs.map(ev=>chk(b.name,g.src,ev,!!srcCur[ev.id])).join('');
      return `<div class="notifCatPanel" data-idx="${gi}" style="display:${gi===0?'flex':'none'};flex-wrap:wrap">${boxes}</div>`;
    }).join('');
    // fork-tinted panel: reuses the same aqua/zenith palette as the fleet view's .ptag chips
    // (manager.py:9710) so a bot's identity reads the same way across the whole app
    const bg=isAquarius
      ? 'linear-gradient(180deg,var(--panel),var(--panel-2))'
      : 'linear-gradient(180deg,rgba(92,200,255,.07),rgba(92,200,255,.02)),linear-gradient(180deg,var(--panel),var(--panel-2))';
    const stripe=isAquarius?'var(--acc-dim)':'#27506b';
    const forkTag=`<span class="ptag ${isAquarius?'aqua':'zenith'}"><span class="pdot"></span>${isAquarius?'AquariusProxy':'ZenithProxy'}</span>`;
    return `<div class="panel" style="padding:.85rem 1rem;box-shadow:0 2px 8px rgba(0,0,0,.22);
        background:${bg};border-left:3px solid ${stripe}">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:.6rem;flex-wrap:wrap;
          padding-bottom:.5rem;margin-bottom:.6rem;border-bottom:1px solid var(--line)">
        <h3 style="margin:0;display:flex;align-items:center;gap:.45rem;font-size:.98rem">${esc(b.name)}${(b.ign&&b.ign!==b.name)?` <span class="hint" style="font-weight:400">(${esc(b.ign)})</span>`:''}</h3>
        ${forkTag}
      </div>
      <select id="${selId}" data-notifsel style="width:100%;margin-bottom:.5rem" onchange="showNotifCategory('${selId}',this.value)">${options}</select>
      ${panels}
    </div>`;
  }).join('') : '<div class="panel hint">No bots visible to you yet.</div>';
  el.innerHTML=`<div class="pagehd"><h1>🔔 My Notifications</h1><span class="sub">Pick what you personally want to hear about, per bot.</span></div>
    <div class="panel" style="margin-bottom:1.1rem;display:flex;gap:1.2rem;align-items:center;flex-wrap:wrap">
      <div id="myNotifQr"></div>
      <div style="flex:1;min-width:260px">
        <div style="font-weight:700;margin-bottom:.3rem">Your personal alert channel</div>
        ${deepLink?`<div style="margin-bottom:.6rem"><a class="go" href="${esc(deepLink)}" style="display:inline-block;text-decoration:none;padding:.45rem .8rem;border-radius:8px">📱 Open in ntfy app</a>
          <div class="hint" style="margin-top:.3rem">Open this page on your phone and tap that — fills in Server + Topic correctly by itself, no QR or typing needed. No QR scanner in your app? This is the one to use.</div></div>`:''}
        <div class="hint" style="margin-bottom:.4rem">Or scan the QR code on the left with the ntfy app's Add subscription screen. Entering it by hand instead? The app wants <b>Server</b> and <b>Topic</b> as two separate fields — don't paste the combined link into the Server box, that's what causes a 404.</div>
        <div style="display:grid;grid-template-columns:auto 1fr auto;gap:.3rem .5rem;align-items:center;font-size:.78rem;margin-bottom:.4rem">
          <span class="hint" style="margin:0">Server</span>
          <code style="word-break:break-all">${esc(d.ntfy_server||'https://ntfy.sh')}</code>
          <button onclick="copyText('${jsq(d.ntfy_server||'https://ntfy.sh')}',this)" style="flex:none">Copy</button>
          <span class="hint" style="margin:0">Topic</span>
          <code style="word-break:break-all">${esc(d.personal_topic||'')}</code>
          <button onclick="copyText('${jsq(d.personal_topic||'')}',this)" style="flex:none">Copy</button>
        </div>
        <div class="hint" style="margin-bottom:.2rem">Full link (only for a "subscribe via URL" option, never the Server field):</div>
        <div style="display:flex;gap:.5rem;align-items:center;flex-wrap:wrap">
          <code style="font-size:.74rem;word-break:break-all">${esc(url)}</code>
          <button onclick="copyText('${jsq(url)}',this)" style="flex:none">Copy</button>
        </div>
      </div>
    </div>
    <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:.9rem">${rows}</div>
    <div class="row" style="margin-top:1rem;align-items:center;gap:.7rem">
      <button class="go" onclick="saveMyNotifications()">💾 Save</button>
      <span class="hint" id="myNotifMsg"></span>
    </div>`;
  const qrEl=$('myNotifQr');
  if(qrEl && d.personal_topic) qrEl.innerHTML=qrSvg(url,120);
  if(!el.dataset.notifListenerBound){
    el.dataset.notifListenerBound='1';
    el.addEventListener('change', e=>{
      if(e.target.matches('input[type=checkbox][data-bot]')) refreshNotifBadges(e.target.closest('.panel'));
    });
  }
  el.querySelectorAll('.panel').forEach(refreshNotifBadges);
}

function showNotifCategory(selId, idx){
  const sel=$(selId);
  const panel=sel.closest('.panel');
  panel.querySelectorAll('.notifCatPanel').forEach(p=>{
    p.style.display=(p.getAttribute('data-idx')===idx)?'flex':'none';
  });
}

function refreshNotifBadges(panel){
  const sel=panel.querySelector('select[data-notifsel]');
  if(!sel) return;
  Array.from(sel.options).forEach(opt=>{
    const catPanel=panel.querySelector(`.notifCatPanel[data-idx="${opt.value}"]`);
    if(!catPanel) return;
    const total=catPanel.querySelectorAll('input[type=checkbox]').length;
    const checkedN=catPanel.querySelectorAll('input[type=checkbox]:checked').length;
    opt.textContent=checkedN?`${opt.getAttribute('data-label')} (${checkedN}/${total} on)`:opt.getAttribute('data-label');
  });
}

async function saveMyNotifications(){
  const msg=$('myNotifMsg');
  msg.style.color='var(--dim)'; msg.textContent='saving…';
  const bots={};
  document.querySelectorAll('#viewNotifications input[type=checkbox][data-bot]').forEach(cb=>{
    const bot=cb.getAttribute('data-bot'), src=cb.getAttribute('data-src'), ev=cb.getAttribute('data-ev');
    bots[bot]=bots[bot]||{};
    bots[bot][src]=bots[bot][src]||{};
    bots[bot][src][ev]=cb.checked;
  });
  const d=await api('/api/notify_prefs','POST',{bots});
  if(d.error){ msg.style.color='var(--crash)'; msg.textContent='✗ '+d.error; return; }
  NOTIFY_PREFS_BUNDLE=d;
  msg.style.color='var(--acc)'; msg.textContent='✓ saved';
  renderMyNotificationsView();
}

// One poll at a time: if a slow reply overlapped a newer one it could land last and repaint old states.
let REFRESH_BUSY=false;
async function refresh(){
  if(REFRESH_BUSY) return;
  REFRESH_BUSY=true;
  try{ await refreshNow(); } finally { REFRESH_BUSY=false; }
}
async function refreshNow(){
  loadHost();
  let d;
  try{ d=await api('/api/instances'); }
  catch(e){ syncAgo(); return; }   // keep last-known counts; the pill below shows staleness
  LAST_REFRESH=Date.now();
  const list=d.instances||[];
  INSTMAP=Object.fromEntries(list.map(i=>[i.name,i]));
  const run=list.filter(i=>i.status==='running').length;
  const cr=list.filter(i=>i.status==='crashed').length;
  $('metaText').textContent=`${list.length} instances · ${run} running`+(cr?` · ${cr} crashed`:'');
  syncAgo();
  const g=$('grid');
  if(!list.length){g.innerHTML='<div class="empty">No bots yet. Click “➕ Add Bot” to create one.</div>';return;}
  g.innerHTML=list.map(i=>`
    <div class="card ${i.status}">
      <div class="top">
        <div style="min-width:0"><div class="name">${esc(i.name)}</div>
          ${i.mc_user?`<div class="mcuser" title="Minecraft account this bot plays as">⛏ ${esc(i.mc_user)}</div>`:(i.proxy?'<div class="mcuser none" title="This bot has not signed in to a Minecraft account yet">⛏ no account signed in</div>':'')}</div>
        <div style="display:flex;align-items:center;gap:.4rem">
          <span class="star cap-config ${i.autostart?'on':''}" title="${i.autostart?'Autostart on — launches on boot':'Autostart off'}" onclick="toggleAuto('${jsq(i.name)}',${!i.autostart})">${i.autostart?'★':'☆'}</span>
          ${badge(i.status)}
        </div>
      </div>
      ${i.proxy?`<div class="ptag ${i.proxy.fork==='AquariusProxy'?'aqua':(i.proxy.fork==='ZenithProxy'?'zenith':'')}" title="${esc(i.proxy.version_full||i.proxy.fork)}"><span class="pdot"></span>${esc(i.proxy.fork)}${i.proxy.version?(' v'+esc(i.proxy.version)):''}${i.proxy.platform?(' '+esc(i.proxy.platform)):''}</div>`:''}
      <div class="cstate s-${i.conn?i.conn.state:'offline'}">${connLabel(i.conn)}${routeTag(i.route)}</div>
      ${i.status==='running'&&i.stats?statBars(i.stats,i.limits):''}
      <div class="row">
        <button class="go cap-operate" onclick="act('${jsq(i.name)}','start',this)"><i class="ic">▶</i><span class="lbl">Start</span></button>
        <button class="warn cap-operate" onclick="act('${jsq(i.name)}','restart',this)"><i class="ic">⟳</i><span class="lbl">Restart</span></button>
        <button class="danger cap-operate" onclick="act('${jsq(i.name)}','stop',this)"><i class="ic">■</i><span class="lbl">Stop</span></button>
        <button class="mini" title="More" onclick="openDrawer('${jsq(i.name)}')">⋯</button>
        <button class="mini" title="Live viewer" onclick="openViewer('${jsq(i.name)}')">👁</button>
        ${i.proxy&&i.proxy.fork==='ZenithProxy'?`<button class="mini owner-only" title="Migrate to AquariusProxy (keeps config + account)" onclick="openMigrate('${jsq(i.name)}')">⇪ Aquarius</button>`:''}
        <button class="mini owner-only" title="Rename bot" onclick="renameBot('${jsq(i.name)}')">✎</button>
        <button class="mini danger owner-only" title="Delete instance" onclick="del('${jsq(i.name)}','${i.status}')">🗑</button>
      </div>
    </div>`).join('');
  updateSidebarLive();
}
async function manualRefresh(btn){
  if(!btn) return refresh();
  const o=btn.innerHTML; btn.disabled=true; btn.innerHTML='<span class="spin"></span> Refreshing…';
  try{ await refresh(); } finally { btn.disabled=false; btn.innerHTML=o; }
}
// Freshness pill next to the instance count, ticked every second from tick().
// Healthy auto-refresh (every 3s) keeps it on "live"; it only escalates once
// updates actually stop arriving: live → last synced Xs ago → interrupted.
function syncAgo(){
  const el=$('syncState'); if(!el) return;
  if(!LAST_REFRESH){ el.textContent=''; return; }            // nothing synced yet
  const s=Math.round((Date.now()-LAST_REFRESH)/1000);
  if(s<10){ el.textContent='● live'; el.style.color='var(--run)'; }
  else if(s<30){ el.textContent='· last synced '+s+'s ago'; el.style.color='var(--warn)'; }
  else { el.textContent='⚠ connection interrupted'; el.style.color='var(--crash)'; }
}

async function renameBot(name){
  const v=prompt('Rename "'+name+'" to:\n(letters & digits; spaces & symbols become "-". The folder is renamed too when the bot is stopped.)', name);
  if(v===null) return;
  const nn=v.trim(); if(!nn||nn===name) return;
  const d=await api('/api/instances/'+encodeURIComponent(name)+'/rename','POST',{new:nn});
  if(d&&d.error){ alert('✗ '+d.error); return; }
  if(CUR===name) CUR=d.name;          // keep an open drawer pointed at the renamed bot
  if(d&&d.note) alert('Renamed to "'+d.name+'".\n'+d.note);
  refresh();
}
async function act(name,action,btn){
  const card=btn.closest('.card');
  card.querySelectorAll('button').forEach(b=>b.disabled=true);
  const ic=btn.querySelector('.ic');               // swap just the icon for a spinner
  if(ic){ ic.innerHTML='<span class="spin"></span>'; } else { btn.innerHTML='<span class="spin"></span>'; }
  await api(`/api/instances/${encodeURIComponent(name)}/${action}`,'POST');
  await refresh();
}
async function bulk(action){
  if(action==='stop'&&!confirm('Stop ALL instances?'))return;
  document.querySelectorAll('.bulk button').forEach(b=>b.disabled=true);
  await api(`/api/${action}_all`,'POST');
  document.querySelectorAll('.bulk button').forEach(b=>b.disabled=false);
  refresh();
}

// ---- live viewer: bot-centered smooth scroll (interpolated @ rAF) + free pan/zoom ----
// State polls ~10 Hz; the canvas renders every frame, easing the bot pose toward the
// latest sample so motion is smooth at display fps even though the data is ~20 TPS.
// The map PNG is bot-centered on the bot (server side) and carries its world-center in
// headers, so the client pans it precisely. Free mode unlocks the camera (drag/zoom);
// since the bot only knows its own loaded chunks, panning past them shows empty space.
let VW=null, vwStateT=null, vwRAF=null, vwHandlersInit=false, vwData=null;
let vwES=null, vwStreamRetry=null;   // SSE push (~20 Hz) with polling fallback
// 2b2t nether ring-road radii (blocks) for the overlay; cardinals at x=0/z=0, diagonals x=±z.
const VW_RINGS=[200,500,1000,1500,2000,2500,5000,7500,10000,15000,20000,25000,50000,55000,62500,100000,125000,250000,500000,750000,1000000,1250000,1568852,1875000,2500000,3750000];
const VW_HOSTILE=new Set(['WITHER','WITHER_SKELETON','WITHER_SKULL','SKELETON','ZOMBIE','ZOMBIFIED_PIGLIN','PIGLIN','PIGLIN_BRUTE','HOGLIN','ZOGLIN','BLAZE','GHAST','MAGMA_CUBE','ENDERMAN','CREEPER','SPIDER','PHANTOM','VEX','PILLAGER','VINDICATOR','RAVAGER','EVOKER']);
let vwSamples=[], vwRender={x:0,y:0,z:0,yaw:0,pitch:0,has:false};
let vwMap={img:null,cx:0,cz:0,size:0,loading:false,fetchedAt:0};
let vwCam={x:0,z:0}, vwZoom=3, vwFollow=true, vwDrag=null;
let vwTab='map', vwCam3rd=false, vwGL=null, vwBox=null, vwChunkBusy=false, vwChunkAt=0, vwPovR=48;
function vwLerpAng(a,b,k){ let d=((b-a+540)%360)-180; return a+d*k; }
function vwUpdMode(){ const m=$('vwMode'); if(m) m.textContent = vwFollow?'FOLLOW':'FREE'; }
function vwOnlineSet(on){ const o=$('vwOff'); if(o) o.style.display = on?'none':'flex'; }
// Populate the offline overlay for the open bot: AquariusProxy gets a one-click enable button
// (we can flip server.viewer for it); ZenithProxy gets the bridge-plugin instructions instead.
function vwSetupOffline(name){
  const inst=(typeof INSTMAP!=='undefined'&&INSTMAP)?INSTMAP[name]:null;
  const fork=inst&&inst.proxy?inst.proxy.fork:null;
  const msg=$('vwOffMsg'), btn=$('vwEnableBtn');
  if(!msg||!btn) return;
  if(fork==='ZenithProxy'){
    msg.innerHTML='Viewer offline.<br>ZenithProxy: install the <code>zenith-abm-bridge</code> plugin, then <code>abmBridge on</code>.';
    btn.style.display='none';
  } else {
    msg.innerHTML='Viewer &amp; control plane are <b>off</b> for this bot.';
    btn.disabled=false; btn.innerHTML='⚡ Enable viewer + control plane'; btn.style.display='';
  }
}
async function vwEnableViewer(){
  if(!VW) return;
  if(!confirm('Enable the live map + control plane for "'+VW+'"?\n\nThis restarts the bot to bind the viewer — it will disconnect and reconnect (re-entering the 2b2t queue once). After that the control plane stays on across reconnects.')) return;
  const btn=$('vwEnableBtn'); const o=btn.innerHTML;
  btn.disabled=true; btn.innerHTML='<span class="spin"></span> Enabling…';
  let d;
  try{
    d=await api('/api/instances/'+encodeURIComponent(VW)+'/viewer','POST',{enable:true,control:true});
  }catch(e){
    alert('✗ Could not reach the server to enable the viewer:\n'+e);
    btn.disabled=false; btn.innerHTML=o; return;
  }
  if(!d || d.error){
    alert('✗ '+((d&&d.error)||'unknown error enabling the viewer'));
    btn.disabled=false; btn.innerHTML=o; return;
  }
  btn.style.display='none';
  $('vwOffMsg').innerHTML='✓ Enabled on port '+(d.port||'?')+' — bot restarting; the live feed comes online in a few seconds…';
  setTimeout(()=>{ if(VW) vwTickState(); }, 3500);   // nudge the poll; it flips online once the bot is back
  refresh();
}
async function vwDisableViewer(){
  if(!VW) return;
  if(!confirm('Turn the viewer + control plane OFF for "'+VW+'"?\nThe bot will restart to apply it (one reconnect).')) return;
  let d;
  try{
    d=await api('/api/instances/'+encodeURIComponent(VW)+'/viewer','POST',{enable:false});
  }catch(e){ alert('✗ Could not reach the server:\n'+e); return; }
  if(!d || d.error){ alert('✗ '+((d&&d.error)||'unknown error disabling the viewer')); return; }
  vwSetTab('map'); vwOnlineSet(false); vwSetupOffline(VW);
  refresh();
}
function openViewer(name){
  VW=name; $('vwName').textContent=name;
  vwSamples=[]; vwRender={x:0,y:0,z:0,yaw:0,pitch:0,has:false};
  vwMap={img:null,cx:0,cz:0,size:0,loading:false,fetchedAt:0};
  vwCam={x:0,z:0}; vwFollow=true; vwDrag=null; vwBox=null; vwChunkAt=0;
  if(vwGL){ vwGL.count=0; }   // drop the old mesh; context is reused on reopen
  vwInvData=null; vwModData=null; vwCmdData=null; vwCmdLoaded=false;   // fresh control data per bot
  vwZoom=$('vwCanvas').width/220;          // ~220 blocks across by default
  vwUpdMode(); vwOnlineSet(false); vwSetupOffline(name); vwSetTab('map'); vwSetCam('1st');
  $('vwScrim').classList.add('open');
  vwInitHandlers(); vwTickState();
  clearInterval(vwStateT); vwStateT=setInterval(vwTickState,100);
  vwOpenStream();          // upgrade to ~20 Hz push; onopen stops the poll, onerror falls back to it
  if(!vwRAF) vwRAF=requestAnimationFrame(vwFrame);
}
function closeViewer(e){
  if(e && e.target!==$('vwScrim')) return;
  $('vwScrim').classList.remove('open');
  clearInterval(vwStateT); vwStateT=null;
  clearTimeout(vwStreamRetry); vwStreamRetry=null;
  vwCloseStream(); vwControlStop();
  if(vwRAF){ cancelAnimationFrame(vwRAF); vwRAF=null; }
  VW=null;
}
function vwCloseStream(){ if(vwES){ try{ vwES.close(); }catch(_){ } vwES=null; } }
function vwOpenStream(){
  if(typeof EventSource==='undefined' || !VW) return;        // ancient browser → polling only
  vwCloseStream();
  let es;
  try{ es=new EventSource('/api/instances/'+encodeURIComponent(VW)+'/viewer/stream'); }
  catch(e){ return; }
  vwES=es;
  es.onopen=()=>{ clearInterval(vwStateT); vwStateT=null; };  // push is live → stop the HTTP poll
  es.onmessage=(ev)=>{ if(!VW) return; let d=null; try{ d=JSON.parse(ev.data); }catch(_){ return; } vwApplyState(d); };
  es.onerror=()=>{
    if(!VW){ vwCloseStream(); return; }
    if(!vwStateT){ vwTickState(); vwStateT=setInterval(vwTickState,100); }   // keep data flowing via polling
    if(es.readyState===EventSource.CLOSED){     // fatal (e.g. 503 from relay); browser won't retry — we do
      vwCloseStream();
      clearTimeout(vwStreamRetry); vwStreamRetry=setTimeout(()=>{ if(VW) vwOpenStream(); }, 8000);
    }
  };
}
function vwRecenter(){ vwFollow=true; vwUpdMode(); }
async function vwTickState(){
  if(!VW) return;
  let d=null;
  try{ d=await (await fetch('/api/instances/'+encodeURIComponent(VW)+'/viewer/state')).json(); }catch(e){}
  vwApplyState(d);
}
function vwApplyState(d){
  if(!d || d.offline){ vwOnlineSet(false); vwData=null; $('vwHud').innerHTML='<span style="color:var(--crash)">● viewer offline</span>'; return; }
  vwOnlineSet(true); vwData=d;
  const s={x:+d.x, y:+d.y, z:+d.z, yaw:+d.yaw||0, pitch:+d.pitch||0};
  const prev=vwSamples[vwSamples.length-1];
  vwSamples.push(s); if(vwSamples.length>4) vwSamples.shift();
  const now=performance.now();   // live horizontal speed (b/s) from position deltas, smoothed
  if(prev&&vwLastSampleT){ const dt=(now-vwLastSampleT)/1000;
    if(dt>0.01&&dt<2){ vwSpeed=vwSpeed*0.6+(Math.hypot(s.x-prev.x,s.z-prev.z)/dt)*0.4; } }
  vwLastSampleT=now;
  if(!vwRender.has){ vwRender.x=s.x; vwRender.y=s.y; vwRender.z=s.z; vwRender.yaw=s.yaw; vwRender.pitch=s.pitch; vwRender.has=true; vwCam.x=s.x; vwCam.z=s.z; }
  if(vwTab==='control'){ vwRenderVitals(); vwRenderFlight(); }
  const band=d.band&&d.band!=='CLEAR'?' <span style="color:var(--warn)">⚠ '+esc(d.band)+'</span>':'';
  $('vwHud').innerHTML='<span>📍 '+Math.round(d.x)+', '+Math.round(d.y)+', '+Math.round(d.z)+'</span>'
    +'<span>'+esc(d.dimension||'?')+'</span>'
    +'<span>❤ '+(+d.health).toFixed(0)+'</span><span>🍗 '+d.food+'</span>'
    +'<span>✈ '+esc(d.flightPhase||'-')+band+'</span><span>↻ '+Math.round(d.yaw)+'°</span>';
}
async function vwFetchMap(size){
  vwMap.loading=true;
  try{
    const r=await fetch('/api/instances/'+encodeURIComponent(VW)+'/viewer/map?size='+size+'&ts='+Date.now());
    if(!r.ok) throw 0;
    const cx=+r.headers.get('X-Center-X'), cz=+r.headers.get('X-Center-Z'), sz=+r.headers.get('X-Size')||size;
    const bmp=await createImageBitmap(await r.blob());
    vwMap.img=bmp;
    vwMap.cx=isFinite(cx)?cx:vwRender.x; vwMap.cz=isFinite(cz)?cz:vwRender.z; vwMap.size=sz;
    vwMap.fetchedAt=performance.now();
  }catch(e){}
  finally{ vwMap.loading=false; }
}
function vwMaybeFetchMap(){
  const W=$('vwCanvas').width, viewB=W/vwZoom;
  const need=Math.min(512, Math.max(64, Math.ceil(viewB*1.3/16)*16));
  const m=vwMap;
  const moved = m.img && Math.hypot(vwRender.x-m.cx, vwRender.z-m.cz) > (m.size*0.5 - viewB*0.5 - 8);
  const tooSmall = m.img && m.size < Math.ceil(viewB/16)*16;
  const stale = (performance.now()-m.fetchedAt) > 4000;
  if(!m.loading && (!m.img || moved || tooSmall || stale)) vwFetchMap(need);
}
function vwFrame(){
  if(VW){
    const s=vwSamples[vwSamples.length-1];
    if(s){ vwRender.x+=(s.x-vwRender.x)*0.30; vwRender.y+=(s.y-vwRender.y)*0.30; vwRender.z+=(s.z-vwRender.z)*0.30;
           vwRender.yaw=vwLerpAng(vwRender.yaw,s.yaw,0.30); vwRender.pitch+=(s.pitch-vwRender.pitch)*0.30; }
    if(vwFollow){ vwCam.x=vwRender.x; vwCam.z=vwRender.z; }
    if(vwTab==='pov'){ if(vwGL) vwPovRender(); }
    else if(vwTab==='control'){ vwMaybeFetchMap(); vwDrawMini(); }
    else { vwMaybeFetchMap(); vwDraw(); }
  }
  vwRAF=requestAnimationFrame(vwFrame);
}
function vwDraw(){
  const c=$('vwCanvas'); if(!c) return;
  const x=c.getContext('2d'), W=c.width, H=c.height, z=vwZoom, camx=vwCam.x, camz=vwCam.z, m=vwMap;
  x.clearRect(0,0,W,H);
  if(m.img){
    x.imageSmoothingEnabled=false;
    const wx0=m.cx-m.size/2, wz0=m.cz-m.size/2;
    x.drawImage(m.img,(wx0-camx)*z+W/2,(wz0-camz)*z+H/2,m.size*z,m.size*z);
  }
  // ---- world overlays (same world->canvas transform) ----
  const P=(wx,wz)=>[(wx-camx)*z+W/2,(wz-camz)*z+H/2];
  const seg=(ax,az,bx,bz)=>{ const a=P(ax,az),b=P(bx,bz); x.beginPath(); x.moveTo(a[0],a[1]); x.lineTo(b[0],b[1]); x.stroke(); };
  const wMinX=camx-W/2/z, wMaxX=camx+W/2/z, wMinZ=camz-H/2/z, wMaxZ=camz+H/2/z;
  // highway network: cardinals (x=0, z=0), diagonals (x=±z), ring squares — clipped to the view
  x.lineWidth=1; x.strokeStyle='rgba(120,150,200,.30)';
  if(wMinX<=0&&wMaxX>=0) seg(0,wMinZ,0,wMaxZ);
  if(wMinZ<=0&&wMaxZ>=0) seg(wMinX,0,wMaxX,0);
  x.strokeStyle='rgba(120,150,200,.20)';
  { const x0=Math.max(wMinX,wMinZ),x1=Math.min(wMaxX,wMaxZ); if(x0<=x1) seg(x0,x0,x1,x1); }
  { const x0=Math.max(wMinX,-wMaxZ),x1=Math.min(wMaxX,-wMinZ); if(x0<=x1) seg(x0,-x0,x1,-x1); }
  x.strokeStyle='rgba(120,150,200,.22)';
  for(const r of VW_RINGS){
    for(const ex of [r,-r]){ if(ex<wMinX-1||ex>wMaxX+1) continue; const z0=Math.max(-r,wMinZ),z1=Math.min(r,wMaxZ); if(z0<=z1) seg(ex,z0,ex,z1); }
    for(const ez of [r,-r]){ if(ez<wMinZ-1||ez>wMaxZ+1) continue; const x0=Math.max(-r,wMinX),x1=Math.min(r,wMaxX); if(x0<=x1) seg(x0,ez,x1,ez); }
  }
  if(vwData){
    // reroute path (bot -> waypoints)
    if(vwData.reroute&&vwData.reroute.length&&vwRender.has){
      x.strokeStyle='#64d2ff'; x.lineWidth=2; x.beginPath();
      const b=P(vwRender.x,vwRender.z); x.moveTo(b[0],b[1]);
      for(const w of vwData.reroute){ const p=P(w[0],w[1]); x.lineTo(p[0],p[1]); }
      x.stroke();
      x.fillStyle='#64d2ff'; for(const w of vwData.reroute){ const p=P(w[0],w[1]); x.beginPath(); x.arc(p[0],p[1],3,0,7); x.fill(); }
    }
    // target
    if(vwData.target){ const p=P(vwData.target[0],vwData.target[1]); x.strokeStyle='#ff9f0a'; x.lineWidth=2;
      x.beginPath(); x.arc(p[0],p[1],7,0,7); x.stroke();
      x.beginPath(); x.moveTo(p[0]-10,p[1]); x.lineTo(p[0]+10,p[1]); x.moveTo(p[0],p[1]-10); x.lineTo(p[0],p[1]+10); x.stroke(); }
    // grief markers (red X)
    if(vwData.grief){ x.strokeStyle='#ff5b4d'; x.lineWidth=2;
      for(const g of vwData.grief){ const p=P(g[0],g[1]);
        x.beginPath(); x.moveTo(p[0]-5,p[1]-5); x.lineTo(p[0]+5,p[1]+5); x.moveTo(p[0]-5,p[1]+5); x.lineTo(p[0]+5,p[1]-5); x.stroke(); } }
    // entities (dots colored by kind)
    if(vwData.entities){
      for(const e of vwData.entities){ const p=P(e.x,e.z), t=(e.type||'').toUpperCase();
        let col='#9aa7b2';
        if(t==='PLAYER') col='#ffffff';
        else if(t==='ITEM'||t==='EXPERIENCE_ORB') col='#ffd60a';
        else if(VW_HOSTILE.has(t)) col='#ff5b4d';
        x.fillStyle=col; x.beginPath(); x.arc(p[0],p[1],3.2,0,7); x.fill();
        if(t==='PLAYER'){ x.strokeStyle='#ffffff'; x.lineWidth=1; x.beginPath(); x.arc(p[0],p[1],5.5,0,7); x.stroke(); } }
    }
  }
  if(!vwRender.has) return;
  const bx=(vwRender.x-camx)*z+W/2, by=(vwRender.z-camz)*z+H/2;
  x.strokeStyle='rgba(255,255,255,.30)'; x.lineWidth=2;
  x.beginPath(); x.moveTo(bx-11,by); x.lineTo(bx+11,by); x.moveTo(bx,by-11); x.lineTo(bx,by+11); x.stroke();
  const yaw=vwRender.yaw*Math.PI/180, dx=-Math.sin(yaw), dz=Math.cos(yaw), L=26;
  const ex=bx+dx*L, ey=by+dz*L, a=Math.atan2(dz,dx);
  x.strokeStyle='#30d158'; x.fillStyle='#30d158'; x.lineWidth=3;
  x.beginPath(); x.moveTo(bx,by); x.lineTo(ex,ey); x.stroke();
  x.beginPath(); x.moveTo(ex,ey);
  x.lineTo(ex-12*Math.cos(a-0.42), ey-12*Math.sin(a-0.42));
  x.lineTo(ex-12*Math.cos(a+0.42), ey-12*Math.sin(a+0.42));
  x.closePath(); x.fill();
  x.fillStyle='#fff'; x.beginPath(); x.arc(bx,by,3.5,0,7); x.fill();
}
function vwInitHandlers(){
  if(vwHandlersInit) return; vwHandlersInit=true;
  const wrap=$('vwWrap');
  wrap.addEventListener('wheel',(e)=>{
    e.preventDefault();
    const W=$('vwCanvas').width, f=e.deltaY<0?1.12:1/1.12;
    vwZoom=Math.max(W/512, Math.min(W/24, vwZoom*f));
  },{passive:false});
  wrap.addEventListener('pointerdown',(e)=>{
    // don't start a map-drag (which captures the pointer) when the press lands on the offline
    // overlay or its buttons — defensive so the enable button always gets its click.
    if(e.target.closest('#vwOff')) return;
    wrap.setPointerCapture(e.pointerId);
    if(vwFollow){ vwFollow=false; vwCam.x=vwRender.x; vwCam.z=vwRender.z; vwUpdMode(); }
    vwDrag={sx:e.clientX, sy:e.clientY, cx:vwCam.x, cz:vwCam.z};
    wrap.style.cursor='grabbing';
  });
  wrap.addEventListener('pointermove',(e)=>{
    if(!vwDrag) return;
    const cv=$('vwCanvas'), sc=cv.width/cv.getBoundingClientRect().width;
    vwCam.x=vwDrag.cx-(e.clientX-vwDrag.sx)*sc/vwZoom;
    vwCam.z=vwDrag.cz-(e.clientY-vwDrag.sy)*sc/vwZoom;
  });
  const end=()=>{ vwDrag=null; $('vwWrap').style.cursor='grab'; };
  wrap.addEventListener('pointerup',end); wrap.addEventListener('pointercancel',end);
}
// ---- POV: three.js fullbright voxel renderer (1st / 3rd person) ----
function vwSetTab(t){
  vwTab=t;
  $('vwTabMap').classList.toggle('active', t==='map');
  $('vwTabPov').classList.toggle('active', t==='pov');
  $('vwTabCtl').classList.toggle('active', t==='control');
  $('vwWrap').style.display = t==='map'?'block':'none';
  $('vwPovWrap').style.display = t==='pov'?'block':'none';
  $('vwControlWrap').style.display = t==='control'?'block':'none';
  const md=$('vwModal'); if(md) md.style.width = (t==='control'?'min(1040px,96vw)':'min(760px,96vw)');
  if(t==='pov'){ vwInitPov(); vwControlStop(); }
  else if(t==='control'){ vwControlStart(); }
  else { vwControlStop(); }
}
function vwSetCam(m){
  vwCam3rd=(m==='3rd');
  const a=$('vwCam1'), b=$('vwCam3');
  if(a){ a.style.color=vwCam3rd?'var(--txt)':'var(--acc)'; a.style.borderColor=vwCam3rd?'var(--line)':'var(--acc-dim)'; }
  if(b){ b.style.color=vwCam3rd?'var(--acc)':'var(--txt)'; b.style.borderColor=vwCam3rd?'var(--acc-dim)':'var(--line)'; }
}
function vwSetDist(r){
  vwPovR=r;
  for(const v of [32,48,64]){ const b=$('vwD'+v); if(b){ const on=(v===r);
    b.style.color=on?'var(--acc)':'var(--txt)'; b.style.borderColor=on?'var(--acc-dim)':'var(--line)'; } }
  vwChunkAt=0; vwFetchChunks();   // re-fetch the voxel box at the new radius
}
// Self-contained WebGL voxel renderer — no three.js, no external fetch (fully offline).
// Column-major 4x4 matrix helpers (gl-matrix conventions, no deps).
function vwM4Mul(a,b){ const o=new Float32Array(16);
  for(let c=0;c<4;c++) for(let r=0;r<4;r++){ let s=0; for(let k=0;k<4;k++) s+=a[k*4+r]*b[c*4+k]; o[c*4+r]=s; }
  return o; }
function vwPerspective(fovy,aspect,near,far){ const f=1/Math.tan(fovy/2), nf=1/(near-far);
  return new Float32Array([ f/aspect,0,0,0, 0,f,0,0, 0,0,(far+near)*nf,-1, 0,0,2*far*near*nf,0 ]); }
function vwLookAt(e,c,up){
  let zx=e[0]-c[0],zy=e[1]-c[1],zz=e[2]-c[2]; const zl=Math.hypot(zx,zy,zz)||1; zx/=zl;zy/=zl;zz/=zl;
  let xx=up[1]*zz-up[2]*zy, xy=up[2]*zx-up[0]*zz, xz=up[0]*zy-up[1]*zx; const xl=Math.hypot(xx,xy,xz)||1; xx/=xl;xy/=xl;xz/=xl;
  const yx=zy*xz-zz*xy, yy=zz*xx-zx*xz, yz=zx*xy-zy*xx;
  return new Float32Array([ xx,yx,zx,0, xy,yy,zy,0, xz,yz,zz,0,
    -(xx*e[0]+xy*e[1]+xz*e[2]), -(yx*e[0]+yy*e[1]+yz*e[2]), -(zx*e[0]+zy*e[1]+zz*e[2]), 1 ]); }
function vwCompileShader(gl,type,src){
  const s=gl.createShader(type); gl.shaderSource(s,src); gl.compileShader(s);
  if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)){ const e=gl.getShaderInfoLog(s); gl.deleteShader(s); throw new Error(e); }
  return s; }
function vwInitPov(){
  if(vwGL){ vwResizePov(); return; }
  try{
    const cv=$('vwPov');
    const gl=cv.getContext('webgl')||cv.getContext('experimental-webgl');
    if(!gl) throw new Error('WebGL not supported');
    const vs=vwCompileShader(gl, gl.VERTEX_SHADER,
      'attribute vec3 aPos;attribute vec3 aCol;uniform mat4 uMVP;uniform vec3 uCam;'
      +'varying vec3 vCol;varying float vDist;'
      +'void main(){vCol=aCol;vDist=length(aPos-uCam);gl_Position=uMVP*vec4(aPos,1.0);}');
    const fs=vwCompileShader(gl, gl.FRAGMENT_SHADER,
      'precision mediump float;varying vec3 vCol;varying float vDist;'
      +'uniform vec3 uFogCol;uniform vec2 uFogRange;'
      +'void main(){float f=clamp((vDist-uFogRange.x)/(uFogRange.y-uFogRange.x),0.0,1.0);'
      +'gl_FragColor=vec4(mix(vCol,uFogCol,f),1.0);}');
    const prog=gl.createProgram(); gl.attachShader(prog,vs); gl.attachShader(prog,fs); gl.linkProgram(prog);
    if(!gl.getProgramParameter(prog,gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
    gl.useProgram(prog);
    gl.enable(gl.DEPTH_TEST); gl.clearColor(0x06/255,0x09/255,0x0c/255,1);
    vwGL={gl,prog,
      locPos:gl.getAttribLocation(prog,'aPos'), locCol:gl.getAttribLocation(prog,'aCol'),
      locMVP:gl.getUniformLocation(prog,'uMVP'), locCam:gl.getUniformLocation(prog,'uCam'),
      locFogCol:gl.getUniformLocation(prog,'uFogCol'), locFogRange:gl.getUniformLocation(prog,'uFogRange'),
      bufPos:gl.createBuffer(), bufCol:gl.createBuffer(), count:0};
    vwResizePov(); $('vwPovMsg').style.display='none';
    vwFetchChunks();
  }catch(e){ const m=$('vwPovMsg'); if(m){ m.style.display='flex'; m.textContent='3D unavailable ('+e+')'; } }
}
function vwResizePov(){
  if(!vwGL) return;
  const cv=$('vwPov'), dpr=Math.min(2, window.devicePixelRatio||1);
  const w=Math.max(1,Math.round((cv.clientWidth||600)*dpr)), h=Math.max(1,Math.round((cv.clientHeight||600)*dpr));
  if(cv.width!==w||cv.height!==h){ cv.width=w; cv.height=h; }
  vwGL.gl.viewport(0,0,cv.width,cv.height);
}
async function vwFetchChunks(){
  if(vwChunkBusy||!VW||!vwRender.has) return;
  vwChunkBusy=true;
  try{
    const r=await fetch('/api/instances/'+encodeURIComponent(VW)+'/viewer/chunks?r='+vwPovR+'&yb='+vwPovR+'&ya='+vwPovR);
    if(!r.ok) throw 0;
    let buf=await r.arrayBuffer();
    if((r.headers.get('X-Encoding')||'')==='deflate'){
      const ds=new DecompressionStream('deflate');
      buf=await new Response(new Blob([buf]).stream().pipeThrough(ds)).arrayBuffer();
    }
    vwBuildMesh(buf); vwChunkAt=performance.now();
  }catch(e){}
  finally{ vwChunkBusy=false; }
}
// n=face normal, s=directional shade, c=4 corner offsets, t=the two tangent axes (for AO sampling)
const VW_FACES=[
  {n:[0,1,0], s:1.00, t:[0,2], c:[[0,1,0],[0,1,1],[1,1,1],[1,1,0]]},
  {n:[0,-1,0],s:0.55, t:[0,2], c:[[0,0,1],[0,0,0],[1,0,0],[1,0,1]]},
  {n:[1,0,0], s:0.80, t:[1,2], c:[[1,0,0],[1,1,0],[1,1,1],[1,0,1]]},
  {n:[-1,0,0],s:0.80, t:[1,2], c:[[0,0,1],[0,1,1],[0,1,0],[0,0,0]]},
  {n:[0,0,1], s:0.70, t:[0,1], c:[[1,0,1],[1,1,1],[0,1,1],[0,0,1]]},
  {n:[0,0,-1],s:0.70, t:[0,1], c:[[0,0,0],[0,1,0],[1,1,0],[1,0,0]]}
];
const VW_AO=[0.45,0.66,0.84,1.0];   // per-vertex occlusion multipliers (inner corner -> open)
function vwBuildMesh(buf){
  if(!vwGL) return;
  const gl=vwGL.gl, dv=new DataView(buf);
  const ox=dv.getInt32(0), oy=dv.getInt32(4), oz=dv.getInt32(8);
  const sx=dv.getUint16(12), sy=dv.getUint16(14), sz=dv.getUint16(16);
  const pal=new Uint8Array(buf,18,192), vox=new Uint8Array(buf,210,sx*sy*sz);
  const at=(x,y,z)=> (x<0||y<0||z<0||x>=sx||y>=sy||z>=sz)?0:vox[(y*sz+z)*sx+x];
  const pos=[], col=[];
  for(let y=0;y<sy;y++) for(let z=0;z<sz;z++) for(let x=0;x<sx;x++){
    const id=vox[(y*sz+z)*sx+x]; if(!id) continue;
    // vertices are LOCAL to the box origin (0..96), not world coords. At a far-out 2b2t base the
    // world coords are in the millions; baking them into float32 vertices + the view matrix blows
    // past float precision (and mediump in the fragment stage), which garbles the whole POV. We add
    // the origin back on the camera side instead (see vwPovRender), keeping every GPU value small.
    const pr=pal[id*3], pg=pal[id*3+1], pb=pal[id*3+2], wx=x, wy=y, wz=z;
    for(const f of VW_FACES){
      const fx=x+f.n[0], fy=y+f.n[1], fz=z+f.n[2];
      if(at(fx,fy,fz)) continue;                 // face hidden by a neighbour
      const c=f.c, ta=f.t[0], tb=f.t[1], base=f.s/255;
      const crf=pr*base, cgf=pg*base, cbf=pb*base;
      // ambient occlusion: darken each corner by its two edge + diagonal neighbours in the front layer
      const ao=[0,0,0,0];
      for(let k=0;k<4;k++){
        const o1=[0,0,0]; o1[ta]=c[k][ta]?1:-1;
        const o2=[0,0,0]; o2[tb]=c[k][tb]?1:-1;
        const e1=at(fx+o1[0],fy+o1[1],fz+o1[2])?1:0;
        const e2=at(fx+o2[0],fy+o2[1],fz+o2[2])?1:0;
        const ec=(e1&&e2)?1:(at(fx+o1[0]+o2[0],fy+o1[1]+o2[1],fz+o1[2]+o2[2])?1:0);
        ao[k]=VW_AO[(e1&&e2)?0:3-(e1+e2+ec)];
      }
      for(const i of [0,1,2,0,2,3]){
        const a=ao[i];
        pos.push(wx+c[i][0],wy+c[i][1],wz+c[i][2]);
        col.push(crf*a, cgf*a, cbf*a);
      }
    }
  }
  gl.bindBuffer(gl.ARRAY_BUFFER, vwGL.bufPos); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(pos), gl.STATIC_DRAW);
  gl.bindBuffer(gl.ARRAY_BUFFER, vwGL.bufCol); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(col), gl.STATIC_DRAW);
  vwGL.count=pos.length/3;
  vwBox={cx:ox+sx/2, cz:oz+sz/2, sx:sx, ox:ox, oy:oy, oz:oz};   // ox/oy/oz: origin to rebase the camera onto
}
function vwPovRender(){
  if(!vwGL) return;
  const gl=vwGL.gl, cv=$('vwPov');
  // rebase the camera into the mesh's LOCAL space (origin = vwBox.ox/oy/oz) so we never feed
  // million-scale world coords to the GPU — that's what garbles the POV at a far-out base.
  const bx=vwBox?vwBox.ox:0, by=vwBox?vwBox.oy:0, bz=vwBox?vwBox.oz:0;
  const ex=(vwRender.x-bx)+0.5, ey=(vwRender.y-by)+1.62, ez=(vwRender.z-bz)+0.5;
  const yaw=vwRender.yaw*Math.PI/180, pit=vwRender.pitch*Math.PI/180;
  const lx=-Math.sin(yaw)*Math.cos(pit), ly=-Math.sin(pit), lz=Math.cos(yaw)*Math.cos(pit);
  let eye, ctr;
  if(vwCam3rd){ const D=5; eye=[ex-lx*D, ey-ly*D+1.4, ez-lz*D]; ctr=[ex,ey,ez]; }
  else { eye=[ex,ey,ez]; ctr=[ex+lx, ey+ly, ez+lz]; }
  const proj=vwPerspective(75*Math.PI/180, (cv.width/cv.height)||1, 0.1, 3000);
  const mvp=vwM4Mul(proj, vwLookAt(eye, ctr, [0,1,0]));
  gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
  if(vwGL.count){
    gl.useProgram(vwGL.prog);
    gl.uniformMatrix4fv(vwGL.locMVP, false, mvp);
    gl.uniform3f(vwGL.locCam, eye[0], eye[1], eye[2]);
    gl.uniform3f(vwGL.locFogCol, 0x06/255, 0x09/255, 0x0c/255);    // fade distant blocks into the backdrop
    const fr=(vwBox?vwBox.sx*0.5:vwPovR);                          // box half-width ~ render radius
    gl.uniform2f(vwGL.locFogRange, fr*0.6, fr*1.15);
    gl.bindBuffer(gl.ARRAY_BUFFER, vwGL.bufPos); gl.enableVertexAttribArray(vwGL.locPos); gl.vertexAttribPointer(vwGL.locPos,3,gl.FLOAT,false,0,0);
    gl.bindBuffer(gl.ARRAY_BUFFER, vwGL.bufCol); gl.enableVertexAttribArray(vwGL.locCol); gl.vertexAttribPointer(vwGL.locCol,3,gl.FLOAT,false,0,0);
    gl.drawArrays(gl.TRIANGLES, 0, vwGL.count);
  }
  if(!vwBox || Math.hypot(vwRender.x-vwBox.cx, vwRender.z-vwBox.cz)>vwBox.sx*0.30 || performance.now()-vwChunkAt>6000) vwFetchChunks();
}
// ---- Control tab: live vitals + inventory (real MC item icons), module toggles, command palette, mini-map ----
let vwInvData=null, vwModData=null, vwCmdData=null, vwInvT=null, vwModT=null, vwCmdLoaded=false, vwSpeed=0, vwLastSampleT=0;
const VW_ICON='https://raw.githubusercontent.com/InventivetalentDev/minecraft-assets/1.21.4/assets/minecraft/textures/';
function vwIconFallback(img,next){ if(img.dataset.f){ img.style.display='none'; } else { img.dataset.f='1'; img.src=next; } }
function vwIconHtml(name){
  if(!name) return '';
  const n=name.replace('minecraft:','');
  return '<img class="vw-ic" loading="lazy" src="'+VW_ICON+'item/'+n+'.png" onerror="vwIconFallback(this,\''+VW_ICON+'block/'+n+'.png\')" alt="">';
}
function vwShort(n){ return (n||'').replace('minecraft:','').replace(/_/g,' '); }
function vwSlot(it){
  if(!it) return '<div class="vw-slot"></div>';
  const n=it.name||''; let extra='';
  if(it.max){ const f=Math.max(0,Math.min(1,it.dur/it.max)); const c=f>0.5?'#3fb950':(f>0.25?'#d29922':'#f85149');
    extra+='<div class="vw-dur"><i style="width:'+(f*100).toFixed(0)+'%;background:'+c+'"></i></div>'; }
  if(it.count>1) extra+='<span class="vw-cnt">'+it.count+'</span>';
  const tip=esc(vwShort(n))+(it.max?(' • '+it.dur+'/'+it.max):'')+(it.ench?' • enchanted':'');
  return '<div class="vw-slot'+(it.ench?' vw-ench':'')+'" title="'+tip+'"><span class="vw-lbl">'+esc(vwShort(n))+'</span>'+vwIconHtml(n)+extra+'</div>';
}
function vwRenderVitals(){
  const d=vwData||{}, iv=vwInvData||{};
  const hp=+((d.health!=null)?d.health:iv.health)||0, food=+((d.food!=null)?d.food:iv.food)||0;
  const bar=(l,v,mx,c)=>'<div class="vw-stat"><span class="vw-i">'+l+'</span><div class="vw-bar"><i style="width:'+(Math.max(0,Math.min(1,v/mx))*100).toFixed(0)+'%;background:'+c+'"></i></div><b>'+Math.round(v)+'</b></div>';
  let h=bar('❤',hp,20,'#f85149')+bar('🍗',food,20,'#d29922');
  if(iv.totems!=null) h+='<div class="vw-chip">⛨ '+iv.totems+' totem'+(iv.totems===1?'':'s')+'</div>';
  if(d.dimension) h+='<div class="vw-chip">'+esc(d.dimension.replace('minecraft:',''))+'</div>';
  if(d.flightPhase&&d.flightPhase!=='IDLE') h+='<div class="vw-chip">✈ '+esc(d.flightPhase)+'</div>';
  $('vwVitals').innerHTML=h;
}
function vwRenderEquip(){
  const iv=vwInvData||{}, a=iv.armor||{};
  const slots=[['Helm',a.helmet],['Chest',a.chestplate],['Legs',a.leggings],['Boots',a.boots],['Main',iv.mainHand],['Off',iv.offHand]];
  $('vwEquip').innerHTML=slots.map(s=>'<div class="vw-eq">'+vwSlot(s[1])+'<span class="vw-eqlab">'+s[0]+'</span></div>').join('');
}
function vwRenderInv(){
  const iv=vwInvData||{}, g=a=>(a||[]).map(vwSlot).join('');
  $('vwInv').innerHTML='<div class="vw-grid">'+g(iv.main)+'</div><div class="vw-grid vw-hot">'+g(iv.hotbar)+'</div>';
}
function vwFindElytra(){
  const iv=vwInvData||{}; let worn=null, spares=0;
  const chest=iv.armor&&iv.armor.chestplate;
  if(chest&&chest.name&&chest.name.indexOf('elytra')>=0) worn=chest;
  for(const arr of [iv.hotbar,iv.main]) for(const it of (arr||[])) if(it&&it.name&&it.name.indexOf('elytra')>=0) spares++;
  return {worn,spares};
}
function vwRenderFlight(){
  const el=$('vwFlightStat'); if(!el) return;
  const d=vwData||{}, e=vwFindElytra();
  const phase=d.flightPhase||'IDLE', band=d.band, tgt=d.target?(d.target[0]+', '+d.target[1]):'—';
  let h='<div class="vw-fl-top"><span class="vw-chip">✈ '+esc(phase)+'</span>';
  if(band&&band!=='CLEAR') h+='<span class="vw-chip" style="color:var(--warn)">⚠ '+esc(band)+'</span>';
  h+='<span class="vw-fl-stat">speed <b>'+(vwSpeed||0).toFixed(0)+'</b> b/s</span>'
    +'<span class="vw-fl-stat">alt <b>'+Math.round(d.y||0)+'</b></span>'
    +'<span class="vw-fl-stat">target <b>'+esc(tgt)+'</b></span></div>';
  if(e.worn&&e.worn.max){ const f=Math.max(0,Math.min(1,e.worn.dur/e.worn.max)), c=f>0.5?'#3fb950':(f>0.25?'#d29922':'#f85149');
    h+='<div class="vw-fl-row"><span>elytra</span><div class="vw-bar" style="width:150px"><i style="width:'+(f*100).toFixed(0)+'%;background:'+c+'"></i></div><b>'+e.worn.dur+'/'+e.worn.max+'</b><span class="vw-chip">×'+e.spares+' spare'+(e.spares===1?'':'s')+'</span></div>'; }
  else { h+='<div class="vw-fl-row"><span style="color:var(--dim)">no elytra worn</span><span class="vw-chip">×'+e.spares+' spare'+(e.spares===1?'':'s')+'</span></div>'; }
  el.innerHTML=h;
}
function vwFlyTo(){ const x=(($('vwFlX')||{}).value||'').trim(), z=(($('vwFlZ')||{}).value||'').trim();
  if(x!==''&&z!=='') vwRunCommand('fly trip nether '+x+' '+z); }
function vwMiniClick(e){
  const cv=$('vwMiniCanvas'); if(!cv||!vwRender.has) return;
  const r=cv.getBoundingClientRect(), W=cv.width, z=W/110;
  const px=(e.clientX-r.left)/r.width*W, py=(e.clientY-r.top)/r.height*cv.height;
  const wx=Math.round(vwRender.x+(px-W/2)/z), wz=Math.round(vwRender.z+(py-cv.height/2)/z);
  if($('vwFlX')) $('vwFlX').value=wx; if($('vwFlZ')) $('vwFlZ').value=wz;
}
// a module's name in the state feed isn't always its command: these switch with a differently named command
const VW_MOD_CMD={CoordObfuscation:'coordObf',HandKeeperModule:'handKeeper',LitematicaBuilder:'litematica',VillagerTrader:'trader'};
function vwModCmd(name){
  const c=VW_MOD_CMD[name]||name.toLowerCase();
  if(!vwCmdData) return c;                                   // command list not loaded yet: let it try
  const lc=c.toLowerCase();
  const hit=vwCmdData.find(x=>String(x.name).toLowerCase()===lc||(x.aliases||[]).some(a=>String(a).toLowerCase()===lc));
  if(!hit) return null;
  const u=Array.isArray(hit.usage)?hit.usage.join(' '):String(hit.usage||'');
  return /\bon\/off\b/i.test(u)?c:null;                      // only commands that actually take on/off
}
function vwRenderModules(){
  const mods=(vwModData&&vwModData.modules)||[];
  const f=(($('vwModFilter')||{}).value||'').toLowerCase();
  $('vwModules').innerHTML=mods.filter(m=>m.name.toLowerCase().includes(f)).map(m=>{
    const c=vwModCmd(m.name);
    return '<label class="vw-mod"><span>'+esc(m.name)+'</span><span class="vw-sw'+(m.enabled?' on':'')+(c?'':' na')+'"'
      +(c?' onclick="vwModToggle(\''+jsq(m.name)+'\','+(!m.enabled)+')" title="'+esc(c)+' '+(m.enabled?'off':'on')+'"'
         :' title="No on/off command for this module (internal, or set up another way). Use the command box."')+'><i></i></span></label>';}).join('')
    || '<div style="color:var(--dim);font-size:.7rem;padding:.3rem">no modules</div>';
}
function vwRenderPalette(){
  const cmds=vwCmdData||[];
  const f=(($('vwCmdSearch')||{}).value||'').toLowerCase();
  const list=cmds.filter(c=>c.name.toLowerCase().includes(f)||((c.description||'').toLowerCase().includes(f))).slice(0,100);
  $('vwPalette').innerHTML=list.map(c=>'<div class="vw-cmd" onclick="vwPickCmd(\''+jsq(c.name)+'\')"><b>'+esc(c.name)+'</b><span>'+esc((c.description||'').replace(/\s+/g,' ').trim().slice(0,90))+'</span></div>').join('');
}
function vwPickCmd(n){ const i=$('vwCmdInput'); if(i){ i.value=n+' '; i.focus(); } }
function vwRunInput(){ const v=(($('vwCmdInput')||{}).value||'').trim(); if(v) vwRunCommand(v); }
function vwRunCommand(cmd,quiet){
  if(!VW) return;
  fetch('/api/instances/'+encodeURIComponent(VW)+'/control/command',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command:cmd})})
   .then(r=>r.json().catch(()=>({error:'HTTP '+r.status}))).then(d=>{
     if(!quiet){ const lines=(d&&d.lines)||[(d&&d.error)||'(no output)'];
       $('vwCmdResult').innerHTML='<div class="vw-rcmd">› '+esc(cmd)+'</div>'+lines.map(l=>'<div>'+esc(l)+'</div>').join(''); }
     setTimeout(vwTickInv,500);
   }).catch(e=>{ if(!quiet&&$('vwCmdResult')) $('vwCmdResult').textContent='error: '+e; });
}
function vwModToggle(name,on){
  const c=vwModCmd(name); if(!c||!VW) return;
  const cmd=c+' '+(on?'on':'off');
  fetch('/api/instances/'+encodeURIComponent(VW)+'/control/command',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command:cmd})})
   .then(r=>r.json().catch(()=>({error:'HTTP '+r.status}))).then(d=>{
     const lines=(d&&d.lines)||[];
     const bad=(d&&d.error)||(d&&d.title&&/invalid|unknown|error/i.test(d.title))||(lines[0]&&/^(invalid|unknown command)/i.test(lines[0]));
     if(bad&&$('vwCmdResult')) $('vwCmdResult').innerHTML='<div class="vw-rcmd">› '+esc(cmd)+'</div><div style="color:var(--crash)">✗ '
       +esc((d&&d.error)||(d&&d.title)||lines[0]||'failed')+(d&&d.error==='forbidden'?' (your role may not switch this module)':'')+'</div>';
   }).catch(e=>{ if($('vwCmdResult')) $('vwCmdResult').textContent='✗ '+cmd+': '+e; });
  setTimeout(vwTickMod,700); setTimeout(vwTickMod,1700);
}
async function vwTickInv(){
  if(!VW||vwTab!=='control') return;
  try{ const d=await(await fetch('/api/instances/'+encodeURIComponent(VW)+'/viewer/inventory')).json();
    if(d&&!d.offline){ vwInvData=d; vwRenderVitals(); vwRenderEquip(); vwRenderInv(); vwRenderFlight(); } }catch(e){}
}
async function vwTickMod(){
  if(!VW||vwTab!=='control') return;
  try{ const d=await(await fetch('/api/instances/'+encodeURIComponent(VW)+'/control/state')).json();
    if(d&&!d.offline){ vwModData=d; vwRenderModules(); vwCtlBanner(d.control); } }catch(e){}
}
function vwCtlBanner(on){ const b=$('vwCtlBanner'); if(b) b.innerHTML = on ? '' :
  '<div class="vw-banner">Control is read-only. Enable <code>server.viewer.control</code> on the bot to run commands &amp; toggles.</div>'; }
async function vwLoadCommands(){
  if(vwCmdLoaded||!VW) return;
  try{ const d=await(await fetch('/api/instances/'+encodeURIComponent(VW)+'/control/commands')).json();
    if(Array.isArray(d)){ vwCmdData=d; vwCmdLoaded=true; vwRenderPalette(); vwRenderModules(); } }catch(e){}
}
function vwControlStart(){
  const q=$('vwQuick'); if(q&&!q.dataset.init){ q.dataset.init='1';
    q.innerHTML=[['Connect','connect'],['Disconnect','disconnect'],['Status','info'],['Reconnect','reconnect']]
      .map(a=>'<button class="vw-qbtn" onclick="vwRunCommand(\''+a[1]+'\')">'+a[0]+'</button>').join(''); }
  vwRenderVitals(); vwRenderFlight(); vwTickInv(); vwTickMod(); vwLoadCommands();
  clearInterval(vwInvT); vwInvT=setInterval(vwTickInv,1500);
  clearInterval(vwModT); vwModT=setInterval(vwTickMod,2800);
}
function vwControlStop(){ clearInterval(vwInvT); vwInvT=null; clearInterval(vwModT); vwModT=null; }
function vwOpenFullControl(){
  const style=localStorage.getItem('abmControlStyle')||'v1';
  window.open('/control?inst='+encodeURIComponent(VW)+'&style='+style, '_blank');
}
function vwDrawMini(){
  const cv=$('vwMiniCanvas'); if(!cv) return;
  const x=cv.getContext('2d'), W=cv.width, H=cv.height, z=W/110;   // ~110 blocks across
  x.fillStyle='#06090c'; x.fillRect(0,0,W,H);
  if(!vwRender.has) return;
  const camx=vwRender.x, camz=vwRender.z, m=vwMap;
  if(m.img){ const x0=(m.cx-m.size/2-camx)*z+W/2, y0=(m.cz-m.size/2-camz)*z+H/2;
    x.imageSmoothingEnabled=false; x.drawImage(m.img, x0, y0, m.size*z, m.size*z); }
  const bx=W/2, by=H/2;
  x.strokeStyle='rgba(255,255,255,.35)'; x.lineWidth=2;
  x.beginPath(); x.moveTo(bx-9,by); x.lineTo(bx+9,by); x.moveTo(bx,by-9); x.lineTo(bx,by+9); x.stroke();
  const yaw=vwRender.yaw*Math.PI/180, dx=-Math.sin(yaw), dz=Math.cos(yaw), L=22, a=Math.atan2(dz,dx);
  const ex=bx+dx*L, ey=by+dz*L;
  x.strokeStyle='#30d158'; x.fillStyle='#30d158'; x.lineWidth=3;
  x.beginPath(); x.moveTo(bx,by); x.lineTo(ex,ey); x.stroke();
  x.beginPath(); x.moveTo(ex,ey); x.lineTo(ex-10*Math.cos(a-0.42),ey-10*Math.sin(a-0.42)); x.lineTo(ex-10*Math.cos(a+0.42),ey-10*Math.sin(a+0.42)); x.closePath(); x.fill();
  x.fillStyle='#fff'; x.beginPath(); x.arc(bx,by,3,0,7); x.fill();
}
function openDrawer(name){
  CUR=name; $('drawerName').textContent=name;
  $('scrim').classList.add('open'); $('drawer').classList.add('open');
  showTab('logs');
}
function closeDrawer(){
  $('scrim').classList.remove('open'); $('drawer').classList.remove('open');
  CUR=null; if(logTimer){clearInterval(logTimer);logTimer=null;}
}
function showTab(t){
  TAB=t;
  $('tabLogsBtn').classList.toggle('active',t==='logs');
  $('tabCfgBtn').classList.toggle('active',t==='cfg');
  $('tabLimBtn').classList.toggle('active',t==='lim');
  $('tabLogs').style.display=t==='logs'?'':'none';
  $('tabCfg').style.display=t==='cfg'?'':'none';
  $('tabLim').style.display=t==='lim'?'':'none';
  $('logRefresh').style.display=t==='logs'?'':'none';
  $('cfgSave').style.display=t==='cfg'?'':'none';
  $('cfgSaveRestart').style.display=t==='cfg'?'':'none';
  if(logTimer){clearInterval(logTimer);logTimer=null;}
  if(t==='logs'){renderPresetBar();logPinned=true;lastLogText=null;loadLogs();logTimer=setInterval(loadLogs,3000);}
  else if(t==='cfg'){loadCfg();}
  else if(t==='lim'){renderLimits();}
}
function renderPresetBar(){
  const bar=$('presetBar'); if(!bar)return;
  const presets=(SETTINGS&&SETTINGS.console_presets)||[];
  const chips=presets.map((p,i)=>`<button class="chip" title="sends: ${esc(p.command)}" onclick="sendPreset(${i})">${esc(p.label)}</button>`).join('');
  const reinstall=`<button class="chip warn owner-only" title="Back up config.json and restart so this bot's first-run setup wizard runs again" onclick="reinstallBot(this)">⟲ Re-run installer</button>`;
  const addPlugin=`<button class="chip owner-only" title="Download a plugin jar onto this bot and restart it" onclick="openAddPlugin()">🧩 Add Plugin</button>`;
  bar.innerHTML=chips+reinstall+addPlugin;
  updateLogStyleHint();
}
function updateLogStyleHint(){
  const h=$('logStyleHint'); if(!h)return;
  if(!(SETTINGS&&SETTINGS.ui&&SETTINGS.ui.theme_family==='client')){ h.style.display='none'; return; }
  const names={threaded:'Threaded Log',feed:'Message Feed',deck:'Status Deck'};
  const style=(SETTINGS.ui.console_style)||'feed';
  h.style.display='';
  h.innerHTML='Rendering as <b>'+esc(names[style]||style)+'</b> — change this in <a onclick="openSettings()">Settings → Appearance</a>';
}
async function sendPreset(i){
  const presets=(SETTINGS&&SETTINGS.console_presets)||[];
  if(!presets[i]||!CUR)return;
  const d=await api(`/api/instances/${encodeURIComponent(CUR)}/command`,'POST',{command:presets[i].command});
  if(d.error){ $('drawerMsg').textContent='✗ '+d.error; return; }
  $('drawerMsg').textContent='✓ sent: '+presets[i].command;
  setTimeout(loadLogs,250); setTimeout(loadLogs,1200);
}
async function reinstallBot(btn){
  if(!CUR)return;
  if(!confirm('Back up '+CUR+'’s config.json and restart it so the first-run setup wizard runs again?\n\nA timestamped backup is kept in the bot’s folder (preinstall-…) — the Minecraft account and jar are untouched.'))return;
  btn.disabled=true;
  const d=await api(`/api/instances/${encodeURIComponent(CUR)}/reinstall`,'POST',{});
  btn.disabled=false;
  const msg=$('drawerMsg');
  if(d.error){ msg.textContent='✗ '+d.error; return; }
  msg.textContent=d.backup?('✓ backed up config → '+d.backup+', restarting…'):'✓ restarting…';
  setTimeout(loadLogs,600); setTimeout(loadLogs,1500); setTimeout(loadLogs,3000);
}
// follow-tail / scroll-pause state for the console
let logPinned=true, lastLogText=null, lastSeenLines=0;
function logLineCount(){ return lastLogText ? lastLogText.split('\n').length : 0; }
function onLogScroll(){
  const box=$('logBox'); if(!box) return;
  // pinned = parked at (or near) the bottom → keep following new lines
  logPinned = box.scrollHeight-box.scrollTop-box.clientHeight < 40;
  if(logPinned){ const p=$('logPill'); if(p) p.style.display='none'; lastSeenLines=logLineCount(); }
}
function jumpLogBottom(){
  const box=$('logBox'); if(!box) return;
  logPinned=true; box.scrollTop=box.scrollHeight;
  const p=$('logPill'); if(p) p.style.display='none'; lastSeenLines=logLineCount();
}
async function loadLogs(){
  if(!CUR)return;
  const d=await api(`/api/instances/${encodeURIComponent(CUR)}/logs?lines=400`);
  const box=$('logBox'); if(!box) return;
  const txt=d.logs||'(empty)';
  if(txt===lastLogText){ if(logPinned) box.scrollTop=box.scrollHeight; return; }
  const prevH=box.scrollHeight, prevTop=box.scrollTop;
  lastLogText=txt;
  if(SETTINGS&&SETTINGS.ui&&SETTINGS.ui.theme_family==='client'){
    const style=SETTINGS.ui.console_style||'feed';
    box.className='log style-'+(style==='threaded'?'thread':style);
    box.innerHTML=consoleRowsHtml(style,txt)||ansiToHtml(txt);
  }else{
    box.className='log';
    box.innerHTML=ansiToHtml(txt);
  }
  if(logPinned){
    box.scrollTop=box.scrollHeight; lastSeenLines=logLineCount();
    const p=$('logPill'); if(p) p.style.display='none';
  }else{
    // user scrolled up: hold their view steady (constant distance from the bottom)
    // as new lines append, and surface a pill instead of yanking them to the tail
    box.scrollTop = box.scrollHeight - prevH + prevTop;
    const unseen = Math.max(0, logLineCount()-lastSeenLines);
    const p=$('logPill'); if(p){ p.style.display='flex';
      p.textContent = unseen>0 ? ('↓ '+unseen+' new line'+(unseen===1?'':'s')) : '↓ Jump to latest'; }
  }
}
let CMDHIST=[], CMDIDX=-1;
async function sendCmd(){
  if(!CUR)return;
  // an empty box + Enter/Send is a bare Enter keypress — same as a real terminal, this is how
  // you accept a bracketed default in an interactive prompt (e.g. a launcher's setup wizard).
  const inp=$('cmdInput'); const cmd=inp.value.trim();
  inp.disabled=true;
  const d=await api(`/api/instances/${encodeURIComponent(CUR)}/command`,'POST',{command:cmd});
  inp.disabled=false; inp.focus();
  if(d.error){ $('drawerMsg').textContent='✗ '+d.error; return; }
  if(cmd){ CMDHIST.push(cmd); CMDIDX=CMDHIST.length; }
  inp.value='';
  $('drawerMsg').textContent='';
  // surface the result quickly (log also auto-polls)
  setTimeout(loadLogs,250); setTimeout(loadLogs,1200);
}
function cmdKey(e){
  if(e.key==='Enter'){ e.preventDefault(); sendCmd(); }
  else if(e.key==='ArrowUp'){ if(CMDHIST.length){ e.preventDefault(); CMDIDX=Math.max(0,CMDIDX-1); $('cmdInput').value=CMDHIST[CMDIDX]||''; } }
  else if(e.key==='ArrowDown'){ if(CMDHIST.length){ e.preventDefault(); CMDIDX=Math.min(CMDHIST.length,CMDIDX+1); $('cmdInput').value=CMDHIST[CMDIDX]||''; } }
}
let CFGOBJ=null, CFGRAW=false, CFGPARSE_OK=true, SCHEMA=null;

async function ensureSchema(){
  if(SCHEMA)return SCHEMA;
  const d=await api('/api/schema'); SCHEMA=d.schema||{}; return SCHEMA;
}
async function loadCfg(){
  if(!CUR)return;
  $('drawerMsg').textContent='loading…';
  await ensureSchema();
  const d=await api(`/api/instances/${encodeURIComponent(CUR)}/config`);
  $('cfgBox').value=d.config||'';
  $('drawerMsg').textContent=d.exists?d.path:'(file will be created on save) '+d.path;
  try{ CFGOBJ = d.config && d.config.trim() ? JSON.parse(d.config) : {}; CFGPARSE_OK=true; }
  catch(e){ CFGOBJ=null; CFGPARSE_OK=false; }
  if(!CFGPARSE_OK || CFGOBJ===null || typeof CFGOBJ!=='object' || Array.isArray(CFGOBJ)){
    CFGRAW=true; applyCfgView();
    if(!CFGPARSE_OK) $('drawerMsg').textContent='(not valid JSON — editing raw) '+(d.path||'');
  }else{ CFGRAW=false; applyCfgView(); renderForm(); }
}
function toggleCfgView(){
  if(!CFGRAW){ if(CFGOBJ!==null) $('cfgBox').value=JSON.stringify(CFGOBJ,null,2); }
  else{ try{ CFGOBJ=JSON.parse($('cfgBox').value||'{}'); CFGPARSE_OK=true; }
        catch(e){ $('drawerMsg').textContent='✗ raw JSON invalid, fix before switching'; return; } }
  CFGRAW=!CFGRAW; applyCfgView(); if(!CFGRAW) renderForm();
}
function applyCfgView(){
  $('cfgForm').style.display=CFGRAW?'none':'';
  $('cfgBox').style.display=CFGRAW?'':'none';
  $('cfgFilter').style.display=CFGRAW?'none':'';
  $('cfgViewBtn').textContent=CFGRAW?'Form view':'Raw JSON';
}
// dotted-path helpers (path is an array of keys)
function dget(obj,path){ let o=obj; for(const k of path){ if(o==null||typeof o!=='object')return undefined; o=o[k]; } return o; }
function dset(obj,path,val){ let o=obj; for(let i=0;i<path.length-1;i++){ if(typeof o[path[i]]!=='object'||o[path[i]]===null)o[path[i]]={}; o=o[path[i]]; } o[path[path.length-1]]=val; }
function dhas(obj,path){ return dget(obj,path)!==undefined; }
const isScalar=v=> v===null||['string','number','boolean'].includes(typeof v);

function renderForm(){
  if(CFGRAW||CFGOBJ===null) return;
  const filt=($('cfgFilter').value||'').trim().toLowerCase();
  const root=$('cfgForm'); root.innerHTML='';
  const usedModulePaths=new Set();
  let shown=0;
  // 1) schema-driven categories
  for(const [cat,mods] of Object.entries(SCHEMA)){
    const modCards=[];
    for(const [modKey,fields] of Object.entries(mods)){
      const modPath=modKey.split('.');
      usedModulePaths.add(modKey);
      const label=fields._label||modKey;
      const fieldEntries=Object.entries(fields).filter(([k])=>!k.startsWith('_'));
      // filter: match category, module label, or any field key
      const fieldMatches=fieldEntries.filter(([fk])=> !filt || cat.toLowerCase().includes(filt) || label.toLowerCase().includes(filt) || fk.toLowerCase().includes(filt));
      if(!fieldMatches.length) continue;
      const card=buildModuleCard(label,modPath,fieldMatches);
      modCards.push(card); shown+=fieldMatches.length;
    }
    if(!modCards.length) continue;
    const grp=document.createElement('div'); grp.className='cfggroup';
    const gh=document.createElement('div'); gh.className='gh'; gh.textContent=cat;
    grp.appendChild(gh);
    modCards.forEach(c=>grp.appendChild(c));
    root.appendChild(grp);
  }
  // 2) leftover keys present in file but not in schema -> "Other (from file)"
  const leftovers=collectLeftovers(CFGOBJ, usedModulePaths, filt);
  if(leftovers.length){
    const grp=document.createElement('div'); grp.className='cfggroup';
    const gh=document.createElement('div'); gh.className='gh'; gh.textContent='Other (from your config)';
    grp.appendChild(gh);
    const card=document.createElement('div'); card.className='modcard open';
    const body=document.createElement('div'); body.className='mbody';
    leftovers.forEach(({label,path,val})=> body.appendChild(buildAutoRow(label,path,val)) );
    card.appendChild(body); grp.appendChild(card); root.appendChild(grp);
    shown+=leftovers.length;
  }
  if(!shown) root.innerHTML='<div class="hint">No settings match "'+esc(filt)+'".</div>';
}

function buildModuleCard(label,modPath,fieldEntries){
  const card=document.createElement('div'); card.className='modcard';
  // is there an 'enabled' field? show its toggle in the header
  const enEntry=fieldEntries.find(([k])=>k==='enabled');
  const head=document.createElement('div'); head.className='mhd';
  const caret=document.createElement('span'); caret.className='caret'; caret.textContent='▶';
  const title=document.createElement('span'); title.className='mtitle'; title.textContent=label;
  head.appendChild(caret); head.appendChild(title);
  if(enEntry){
    const ep=modPath.concat('enabled');
    const on=!!dget(CFGOBJ,ep);
    const t=document.createElement('div'); t.className='tgl'+(on?' on':''); t.title='enabled';
    t.onclick=(e)=>{ e.stopPropagation(); const nv=!t.classList.contains('on'); t.classList.toggle('on',nv); dset(CFGOBJ,ep,nv); card.classList.toggle('active',nv); };
    head.appendChild(t);
    if(on)card.classList.add('active');
  }
  const body=document.createElement('div'); body.className='mbody';
  head.onclick=()=>card.classList.toggle('open');
  for(const [fk,spec] of fieldEntries){
    if(fk==='enabled') continue; // shown in header
    body.appendChild(buildField(modPath.concat(fk.split('.')), fk, spec));
  }
  card.appendChild(head); card.appendChild(body);
  return card;
}

function buildField(path,key,spec){
  const row=document.createElement('div'); row.className='frow';
  const lbl=document.createElement('div'); lbl.className='flabel';
  const nm=key.split('.').pop();
  lbl.innerHTML=esc(nm)+(spec.unit?` <span class="unit">${esc(spec.unit)}</span>`:'');
  row.appendChild(lbl);
  const cur=dget(CFGOBJ,path);
  const ctrl=document.createElement('div'); ctrl.className='fctrl';

  if(spec.type==='bool'){
    const on=cur===true;
    const t=document.createElement('div'); t.className='tgl'+(on?' on':'');
    t.onclick=()=>{ const nv=!t.classList.contains('on'); t.classList.toggle('on',nv); dset(CFGOBJ,path,nv); };
    ctrl.appendChild(t);
  } else if(spec.type==='enum'){
    const sel=document.createElement('select');
    spec.options.forEach(o=>{ const op=document.createElement('option'); op.value=o; op.textContent=o; if(cur===o)op.selected=true; sel.appendChild(op); });
    if(cur===undefined){ const op=document.createElement('option'); op.value=''; op.textContent='(default)'; op.selected=true; sel.insertBefore(op,sel.firstChild); }
    sel.onchange=()=>dset(CFGOBJ,path,sel.value);
    ctrl.appendChild(sel);
  } else if(spec.type==='int'||spec.type==='float'){
    const hasRange = spec.min!==undefined && spec.max!==undefined;
    const def = cur!==undefined?cur:(spec.min!==undefined?spec.min:0);
    if(hasRange){
      const sl=document.createElement('input'); sl.type='range'; sl.min=spec.min; sl.max=spec.max;
      sl.step=spec.step||(spec.type==='float'?0.1:1); sl.value=def; sl.className='slider';
      const num=document.createElement('input'); num.type='number'; num.value=def; num.className='snum';
      num.min=spec.min; num.max=spec.max; num.step=sl.step;
      const commit=v=>{ let n=spec.type==='float'?parseFloat(v):parseInt(v,10); if(Number.isNaN(n))return; n=Math.max(spec.min,Math.min(spec.max,n)); sl.value=n; num.value=n; dset(CFGOBJ,path,n); };
      sl.oninput=()=>commit(sl.value); num.oninput=()=>commit(num.value);
      ctrl.appendChild(sl); ctrl.appendChild(num);
    } else {
      const num=document.createElement('input'); num.type='number'; num.value=def; num.className='snum wide'; num.step=spec.step||(spec.type==='float'?0.1:1);
      num.oninput=()=>{ const n=spec.type==='float'?parseFloat(num.value):parseInt(num.value,10); if(!Number.isNaN(n))dset(CFGOBJ,path,n); };
      ctrl.appendChild(num);
    }
  } else if(spec.type==='list'){
    ctrl.appendChild(buildList(path, Array.isArray(cur)?cur:[]));
  } else { // string
    const inp=document.createElement('input'); inp.type=spec.secret?'password':'text';
    inp.value=cur!==undefined&&cur!==null?cur:''; inp.placeholder=spec.secret?'••••••':'';
    inp.oninput=()=>dset(CFGOBJ,path,inp.value);
    ctrl.appendChild(inp);
  }
  row.appendChild(ctrl);
  return row;
}

// auto-typed row for leftover/file-only values
function buildAutoRow(label,path,val){
  const spec = typeof val==='boolean'?{type:'bool'}
    : typeof val==='number'?{type:(Number.isInteger(val)?'int':'float')}
    : (Array.isArray(val)&&val.every(isScalar))?{type:'list'}
    : {type:'string'};
  if(val&&typeof val==='object'&&!Array.isArray(val)){
    // nested object leftover -> recurse into a mini card
    const card=document.createElement('div'); card.className='modcard';
    const head=document.createElement('div'); head.className='mhd';
    head.innerHTML='<span class="caret">▶</span><span class="mtitle">'+esc(label)+'</span>';
    const body=document.createElement('div'); body.className='mbody';
    head.onclick=()=>card.classList.toggle('open');
    for(const k of Object.keys(val)) body.appendChild(buildAutoRow(k, path.concat(k), val[k]));
    card.appendChild(head); card.appendChild(body); return card;
  }
  return buildField(path, label, spec);
}
function collectLeftovers(obj, usedModulePaths, filt, base){
  base=base||[]; const out=[];
  for(const k of Object.keys(obj)){
    const full=base.concat(k); const dotted=full.join('.');
    // skip if this exact path (or a parent) is covered by schema modules
    let covered=false;
    for(const mp of usedModulePaths){ if(mp===dotted||mp.startsWith(dotted+'.')||dotted.startsWith(mp+'.')||dotted===mp){ covered=true; break; } }
    if(covered) continue;
    if(filt && !dotted.toLowerCase().includes(filt)) continue;
    out.push({label:dotted, path:full, val:obj[k]});
  }
  return out;
}
function buildList(path,arr){
  const wrap=document.createElement('div'); wrap.className='arrlist';
  function draw(){
    wrap.innerHTML='';
    let cur=dget(CFGOBJ,path); if(!Array.isArray(cur)){ cur=[]; dset(CFGOBJ,path,cur); }
    cur.forEach((item,idx)=>{
      const ai=document.createElement('div'); ai.className='ai';
      const inp=document.createElement('input'); inp.type='text'; inp.value=item;
      inp.oninput=()=>{ const c=dget(CFGOBJ,path); const n=Number(inp.value);
        c[idx]=(typeof item==='number'&&inp.value!==''&&!Number.isNaN(n))?n:inp.value; };
      const rm=document.createElement('button'); rm.className='danger'; rm.textContent='✕';
      rm.onclick=()=>{ const c=dget(CFGOBJ,path); c.splice(idx,1); draw(); };
      ai.appendChild(inp); ai.appendChild(rm); wrap.appendChild(ai);
    });
    const add=document.createElement('button'); add.className='add'; add.textContent='+ add';
    add.onclick=()=>{ const c=dget(CFGOBJ,path); c.push(''); draw(); };
    wrap.appendChild(add);
  }
  draw(); return wrap;
}
async function saveCfg(){
  $('drawerMsg').textContent='saving…';
  let payload;
  if(CFGRAW){ payload=$('cfgBox').value; }
  else{ payload=JSON.stringify(CFGOBJ,null,2); }
  const d=await api(`/api/instances/${encodeURIComponent(CUR)}/config`,'POST',{config:payload});
  $('drawerMsg').textContent=d.error?('✗ '+d.error):('✓ saved '+d.path);
  if(!d.error){ $('cfgBox').value=payload; }
  return !d.error;
}
async function saveAndRestart(){
  const ok=await saveCfg();
  if(!ok) return;  // don't restart if the save failed
  $('drawerMsg').textContent='✓ saved — restarting…';
  const r=await api(`/api/instances/${encodeURIComponent(CUR)}/restart`,'POST');
  if(r.error){ $('drawerMsg').textContent='saved, but restart failed: '+r.error; }
  else{ $('drawerMsg').textContent='✓ saved & restarted ('+r.status+')'; }
  refresh();           // update card status in the grid
  setTimeout(loadLogs,600);  // surface fresh boot output if on Console tab
}

function renderLimits(){
  const lim=(INSTMAP[CUR]&&INSTMAP[CUR].limits)||{};
  $('lim_mem').value=lim.memory||'';
  $('lim_cpu').value=lim.cpu||'';
  const supported=!HOST||HOST.cgroup_limits!==false;
  $('limCap').innerHTML=supported
    ? 'Leave a field blank for no cap on that resource.'
    : '⚠ This host can\'t enforce limits yet (needs <code>loginctl enable-linger</code> / systemd user scopes — the installer sets this up). Caps are saved but won\'t apply.';
  $('limMsg').textContent='';
}
async function saveLimits(restart){
  const memory=$('lim_mem').value.trim(), cpu=$('lim_cpu').value.trim();
  $('limMsg').style.color='var(--dim)'; $('limMsg').textContent='saving…';
  const d=await api(`/api/instances/${encodeURIComponent(CUR)}/limits`,'POST',{memory,cpu});
  if(d.error){ $('limMsg').style.color='var(--crash)'; $('limMsg').textContent='✗ '+d.error; return; }
  let extra='';
  if(restart){
    const r=await api(`/api/instances/${encodeURIComponent(CUR)}/restart`,'POST');
    extra=r.error?(' — restart failed: '+r.error):(' — restarted ('+r.status+')');
  }
  $('limMsg').textContent='✓ saved'+extra;
  refresh();
}

async function del(name,status){
  let force=false;
  if(status==='running'||status==='crashed'){
    if(!confirm(`"${name}" is ${status}. Stop it and delete from the manager?\n(Files on disk are NOT removed.)`))return;
    force=true;
  }else{
    if(!confirm(`Delete "${name}" from the manager?\n(Files on disk are NOT removed.)`))return;
  }
  const d=await api(`/api/instances/${encodeURIComponent(name)}/delete`,'POST',{force});
  if(d.error)alert('Delete failed: '+d.error);
  refresh();
}

let SETTINGS=null, sysTimer=null;

function setVar(k,v){document.documentElement.style.setProperty(k,v);}
function applyTheme(s){
  const presets=s.presets||{};
  const p=presets[s.theme.preset]||presets.midnight;
  if(!p)return;
  setVar('--bg',p.bg); setVar('--panel',p.panel);
  // derive a slightly darker panel-2
  setVar('--panel-2',p.panel);
  const acc=(s.theme.accent&&s.theme.accent.trim())?s.theme.accent.trim():p.accent;
  setVar('--acc',acc); setVar('--run',acc);
  // light themes need darker text
  const light=p.bg && parseInt(p.bg.slice(1,3),16)>140;
  setVar('--txt', light?'#1a2026':'#dfe7ee');
  setVar('--dim', light?'#5a6b78':'#7b8a98');
  // custom background image (with a readability overlay tinted to the theme bg)
  const img=((s.theme.bg_image)||'').trim().replace(/["\\]/g,'');
  const b=document.body;
  if(img){
    let dim=(s.theme.bg_dim==null)?0.6:parseFloat(s.theme.bg_dim); if(isNaN(dim))dim=0.6;
    const ov=light?`rgba(244,241,234,${dim})`:`rgba(8,11,14,${dim})`;
    b.style.backgroundImage=`linear-gradient(${ov},${ov}), url("${img}")`;
    b.style.backgroundSize='cover'; b.style.backgroundPosition='center'; b.style.backgroundAttachment='fixed';
  } else { b.style.backgroundImage=''; }
  // density scales rem-based sizing via the root font-size
  document.documentElement.style.fontSize =
    (s.theme.density==='compact')?'14px':((s.theme.density==='spacious')?'17.5px':'');
  // font pairing → --sans / --mono (lazily fetch the Google Fonts stylesheet)
  const fonts=s.fonts||{};
  const fkey=(s.theme.font&&fonts[s.theme.font])?s.theme.font:'aquarius';
  const f=fonts[fkey];
  if(f){
    if(f.q){
      const id='gf-'+fkey;
      if(!document.getElementById(id)){
        const l=document.createElement('link'); l.id=id; l.rel='stylesheet';
        l.href='https://fonts.googleapis.com/css2?'+f.q+'&display=swap';
        document.head.appendChild(l);
      }
    }
    setVar('--sans',f.sans); setVar('--mono',f.mono);
  }
}
async function loadSettings(){
  SETTINGS=await api('/api/settings');
  applyTheme(SETTINGS);
  renderSidebar();
  return SETTINGS;
}

/* ===================== sidebar + page views (v1.5) ===================== */
const ABMVER='__ABM_VERSION__';
let CURVIEW='dashboard', TELBOT=null, telTimer=null, telSeries={};
let SELSIDEBAR='full', SELSIDE='left';

function navModel(){
  const list=Object.values((typeof INSTMAP!=='undefined'&&INSTMAP)||{});
  const cr=list.filter(i=>i.status==='crashed').length;
  return [
    {g:'Manage'},
    {ic:'▦',lbl:'Dashboard',view:'dashboard'},
    {ic:'❖',lbl:'Fleet',view:'fleet'},
    {ic:'⚡',lbl:'Activity',view:'activity',pip:cr||null,pipwarn:true},
    {ic:'⏱',lbl:'Automation',view:'automation'},
    {ic:'🔔',lbl:'Notifications',view:'notifications'},
    {g:'Infrastructure'},
    {ic:'🖥',lbl:'Boxes',act:'openBoxes()'},
    {ic:'🌐',lbl:'Proxies',act:'openProxies()'},
    {ic:'➕',lbl:'Add Bot',act:'openDeploy()'},
    {ic:'📁',lbl:'Files',act:'openFiles()'},
    {ic:'👥',lbl:'Share',act:'openShares()'},
    {ic:'👤',lbl:'Users',act:'openUsers()'},
    {g:'System'},
    {ic:'🔗',lbl:'Connect',act:'openConnection()'},
    {ic:'⟲',lbl:'Scan',act:'openScan()'},
    {ic:'⚙',lbl:'Settings',act:'openSettings()'},
  ];
}
function navHtml(){
  return '<div class="nav">'+navModel().map(n=>{
    if(n.g) return `<div class="navg">${n.g}</div>`;
    const act=n.view?`showView('${n.view}')`:n.act;
    // act-based items all open owner/admin-only management modals (Boxes, Proxies, Users, Settings, …);
    // Client theme already hides these via the #clOverflow wrapper being owner-only — tag them here too so
    // Graphite's flat nav list (which has no such wrapper) hides them from guests/non-admin users as well.
    const cls=[n.view&&n.view===CURVIEW?'active':'',n.act?'owner-only':''].filter(Boolean).join(' ');
    const pip=n.pip?`<span class="pip${n.pipwarn?' warn':''}">${n.pip}</span>`:'';
    return `<a class="${cls}" data-view="${n.view||''}" onclick="${act}"><span class="ic">${n.ic}</span><span class="lbl">${esc(n.lbl)}</span>${pip}</a>`;
  }).join('')+'</div>';
}
function sbBrand(){ return '<div class="sbrand"><span class="dot"></span><span class="txt">Aquarius<small>BOT MANAGER v'+esc(ABMVER)+'</small></span></div>'; }
// Name of the box whose UI you're currently viewing: a proxied node page shows that
// node's label, the controller's own page shows its configured box name ("Controller"
// by default). Both are user-settable in the Boxes modal.
function curBoxLabel(){
  if(typeof window.ABM_CURRENT_NODE!=='undefined'&&window.ABM_CURRENT_NODE)
    return window.ABM_CURRENT_LABEL||window.ABM_CURRENT_NODE;
  return (SETTINGS&&SETTINGS.box_name)||'Controller';
}
function sbBox(){
  return '<div class="boxwrap owner-only" id="sbBoxWrap" style="display:none">'
    +'<div class="boxchip" onclick="toggleSbBox(event)"><span class="bdot"></span><span class="txt">★ '+esc(curBoxLabel())+'</span><span class="car">▾</span></div>'
    +'<div class="boxswitch-menu" id="sbBoxMenu"></div>'
    +'</div>';
}
function sbFoot(){ return '<div class="sfoot"><div class="nav"><a onclick="location.href=\'/logout\'"><span class="ic">⏻</span><span class="lbl">Log out</span></a></div></div>'; }

function renderSidebar(ui){
  ui=ui||(SETTINGS&&SETTINGS.ui)||{sidebar:'full',sidebar_side:'left'};
  document.body.classList.toggle('tf-client', ui.theme_family==='client');
  if(ui.theme_family==='client'){ renderClientChrome(); return; }
  const style=ui.sidebar||'full', side=ui.sidebar_side||'left';
  const app=$('app'), sb=$('sidebar'), hdr=$('classicHeader'), top=$('slimTop');
  if(!app||!sb)return;
  app.classList.toggle('right', side==='right');
  const cl=$('clientHeader'); if(cl) cl.style.display='none';
  if(style==='off'){
    app.classList.remove('has-side');
    sb.style.display='none'; sb.className='side'; sb.innerHTML='';
    if(hdr)hdr.style.display=''; if(top)top.style.display='none';
    return;
  }
  app.classList.add('has-side');
  if(hdr)hdr.style.display='none'; if(top)top.style.display='';
  sb.className='side'+(style==='rail'?' rail':'');
  let h=sbBrand();
  if(style!=='cmd') h+=sbBox();
  if(style==='cmd'){
    h+='<div class="spalette" onclick="openPalette()">🔍 Search bots… <span class="kbd">⌘K</span></div>';
    h+='<div class="salert" id="sbAlert" onclick="showView(\'activity\')">checking…</div>';
  }
  h+=navHtml();
  if(style==='cmd'){ h+='<div class="roster" id="sbRoster"></div>'; }
  else{
    if(style==='rail') h+='<div class="railtoggle" title="Expand" onclick="renderSidebar({sidebar:\'full\',sidebar_side:(SETTINGS.ui&&SETTINGS.ui.sidebar_side)||\'left\'})">»</div>';
    h+='<div class="sgrow"></div>';
    if(style==='full') h+='<div class="svitals" id="sbVitals"></div>';
  }
  h+=sbFoot();
  sb.style.display='flex'; sb.innerHTML=h;
  if(style!=='cmd') loadSbBox();
  renderSlimTop();
  updateSidebarLive();
}
function renderSlimTop(){
  const top=$('slimTop'); if(!top||top.style.display==='none')return;
  const T={dashboard:['Dashboard','your bots on this box'],fleet:['Fleet','multi-box overview'],
    activity:['Activity & alerts','live snapshot'],telemetry:['Telemetry','bot detail'],
    automation:['Automation','scheduled actions & auto-recovery']};
  const t=T[CURVIEW]||['Dashboard',''];
  top.innerHTML=`<div><div class="pt">${esc(t[0])}</div><div class="sub">${esc(t[1])}</div></div><div class="sp"></div>`
    +'<button class="go" onclick="bulk(\'start\')">▶ Start all</button>'
    +'<button class="warn" onclick="bulk(\'restart\')">⟳ Restart all</button>'
    +'<button class="danger" onclick="bulk(\'stop\')">■ Stop all</button>'
    +'<button class="go" onclick="openDeploy()">➕ Add Bot</button>';
}
/* ---- Client theme: top tab-bar chrome, built from the same navModel() as the sidebar ---- */
function renderClientChrome(){
  const app=$('app'), sb=$('sidebar'), hdr=$('classicHeader'), top=$('slimTop'), cl=$('clientHeader');
  if(!app||!cl)return;
  app.classList.remove('has-side','right');
  if(sb){ sb.style.display='none'; sb.innerHTML=''; }
  if(hdr) hdr.style.display='none';
  if(top) top.style.display='none';
  cl.style.display='flex';
  const model=navModel();
  const tabs=model.filter(n=>n.view), overflow=model.filter(n=>n.act);
  cl.innerHTML=
    '<div class="cl-brand"><span class="dot"></span>Aquarius <small>BOT MANAGER v'+esc(ABMVER)+'</small></div>'
    +'<div class="boxswitch owner-only" id="boxswitch"></div>'
    +'<div class="cl-tabs">'+tabs.map(n=>{
        const active=n.view===CURVIEW?' active':'';
        const pip=n.pip?`<span class="pip${n.pipwarn?' warn':''}">${n.pip}</span>`:'';
        return `<span class="viewtab${active}" data-view="${n.view}" onclick="showView('${n.view}')">${esc(n.lbl)}${pip}</span>`;
      }).join('')+'</div>'
    +'<div class="cl-overflow owner-only" id="clOverflow">'
      +'<button class="cl-overflow-btn" onclick="toggleClOverflow(event)" title="More">⋯</button>'
      +'<div class="cl-overflow-menu" id="clOverflowMenu">'
        +overflow.map(n=>`<button onclick="${n.act}">${esc(n.lbl)}</button>`).join('')
        +'<hr>'
        +'<button onclick="bulk(\'start\')">▶ Start all</button>'
        +'<button onclick="bulk(\'restart\')">⟳ Restart all</button>'
        +'<button class="danger" onclick="bulk(\'stop\')">■ Stop all</button>'
      +'</div>'
    +'</div>'
    +'<button onclick="manualRefresh(this)" title="Refresh now">🔄</button>'
    +'<button class="danger" onclick="location.href=\'/logout\'" title="Log out">⎋</button>';
  loadBoxswitch();
  refreshClientTabsActive();
}
function refreshClientTabsActive(){
  document.querySelectorAll('#clientHeader .viewtab').forEach(a=>a.classList.toggle('active',a.getAttribute('data-view')===CURVIEW));
}
function toggleClOverflow(e){ e.stopPropagation(); const m=$('clOverflowMenu'); if(m) m.classList.toggle('open'); }
function toggleBoxswitch(e){ e.stopPropagation(); const m=$('boxswitchMenu'); if(m) m.classList.toggle('open'); }
function toggleSbBox(e){
  e.stopPropagation();
  const w=$('sbBoxWrap'), m=$('sbBoxMenu'); if(!w||!m)return;
  w.classList.toggle('open'); m.classList.toggle('open');
}
document.addEventListener('click',(e)=>{
  const om=$('clOverflowMenu'); if(om&&!e.target.closest('#clOverflow')) om.classList.remove('open');
  const bm=$('boxswitchMenu'); if(bm&&!e.target.closest('#boxswitch')) bm.classList.remove('open');
  if(!e.target.closest('#sbBoxWrap')){
    const sw=$('sbBoxWrap'); if(sw) sw.classList.remove('open');
    const sm=$('sbBoxMenu'); if(sm) sm.classList.remove('open');
  }
});
// Shared box-menu content: current box + each linked node (online/offline dot) + a Fleet… entry.
// Used by both the Client theme's pill switcher (#boxswitch) and Graphite's chip dropdown (#sbBoxWrap).
// Empty string = no linked boxes yet, so the caller can hide its trigger entirely.
async function boxMenuHtml(){
  let d; try{ d=await (await fetch('/api/nodes')).json(); }catch(e){ return ''; }
  const nodes=(d&&d.nodes)||[];
  if(!nodes.length) return '';
  const cur=(typeof window.ABM_CURRENT_NODE!=='undefined'&&window.ABM_CURRENT_NODE)||'';
  let h='<button class="'+(cur===''?'cur':'')+'" onclick="menuSelectBox(\'\')"><span class="bd"></span>★ '+esc((SETTINGS&&SETTINGS.box_name)||'Controller')+'</button>';
  h+=nodes.map(n=>{
    const alive=n.tunnel&&n.tunnel.alive;
    return '<button class="'+(cur===n.name?'cur':'')+'" onclick="menuSelectBox(\''+jsq(n.name)+'\',this)"><span class="bd'+(alive?'':' off')+'"></span>'
      +esc(n.label||n.name)+(alive?'':' <span class="bx-off">(offline)</span>')+'</button>';
  }).join('');
  h+='<hr><button onclick="openBoxes()">🖥 Fleet…</button>';
  return h;
}
// Picking a box from either dropdown: reachable (or the controller itself) switches straight away;
// an offline node reconnects first and only switches on success, instead of dead-ending on an
// unreachable page the way a bare openNode() would.
async function menuSelectBox(name,btn){
  if(!name || (btn && !btn.querySelector('.bd.off'))){ await openNode(name); return; }
  const orig=btn.innerHTML; btn.disabled=true; btn.innerHTML='<span class="bd off"></span> reconnecting…';
  let d; try{ d=await api('/api/nodes/reconnect','POST',{name}); }catch(e){ d={error:String(e)}; }
  if(d&&d.reachable){ await openNode(name); return; }
  btn.disabled=false; btn.innerHTML=orig;
  alert('✗ still offline'+(d&&d.error?(': '+d.error):'.'));
}
// Themed box switcher: same real /api/nodes + /api/node/select the legacy #abmNodeBar uses, just
// styled into the Client nav instead of a separate unthemed strip (which is CSS-hidden under tf-client).
async function loadBoxswitch(){
  const el=$('boxswitch'); if(!el)return;
  const h=await boxMenuHtml();
  if(!h){ el.innerHTML=''; return; }
  el.innerHTML='<button class="boxswitch-btn" onclick="toggleBoxswitch(event)"><span>'+esc(curBoxLabel())+'</span><span class="car">▾</span></button>'
    +'<div class="boxswitch-menu" id="boxswitchMenu">'+h+'</div>';
}
// Graphite's chip dropdown: same boxMenuHtml(), just mounted under the sidebar chip instead of a topbar pill.
async function loadSbBox(){
  const wrap=$('sbBoxWrap'); if(!wrap)return;
  const h=await boxMenuHtml();
  if(!h){ wrap.style.display='none'; return; }
  wrap.style.display='';
  $('sbBoxMenu').innerHTML=h;
}

function refreshNavActive(){
  const sb=$('sidebar'); if(!sb)return;
  sb.querySelectorAll('.nav a[data-view]').forEach(a=>{
    const v=a.getAttribute('data-view'); a.classList.toggle('active', !!v&&v===CURVIEW);
  });
}
function updateSidebarLive(){
  const list=Object.values((typeof INSTMAP!=='undefined'&&INSTMAP)||{});
  const cr=list.filter(i=>i.status==='crashed').length;
  const run=list.filter(i=>i.status==='running').length;
  const v=$('sbVitals');
  if(v&&typeof HOST!=='undefined'&&HOST){
    const t=thr(), cpu=hostCpu(HOST).pct;
    const mem=HOST.mem_total?Math.round(100*HOST.mem_used/HOST.mem_total):0;
    const disk=HOST.disk_total?Math.round(100*HOST.disk_used/HOST.disk_total):0;
    const row=(k,p,lim)=>`<div class="svit ${p>=lim?'warn':''}"><div class="k"><span>${k}</span><span>${p}%</span></div><div class="b"><i style="width:${p}%"></i></div></div>`;
    v.innerHTML=row('CPU',cpu,t.cpu_pct)+row('MEM',mem,t.mem_pct)+row('DISK',disk,t.disk_pct);
  }
  const r=$('sbRoster');
  if(r){
    r.innerHTML=`<div class="rhd"><span>Fleet • ${run}/${list.length} running</span><span>cpu</span></div>`+
      list.map(i=>{
        const cls=i.status==='running'?'run':(i.status==='crashed'?'crash':'');
        const rc=i.status==='running'?(((i.stats&&i.stats.cpu_pct!=null)?i.stats.cpu_pct:'·')+'%'):i.status;
        return `<div class="rrow ${cls}${i.name===TELBOT?' sel':''}" onclick="showView('telemetry','${jsq(i.name)}')"><span class="rd"></span><span class="rn">${esc(i.name)}</span><span class="rc">${esc(String(rc))}</span></div>`;
      }).join('');
  }
  const a=$('sbAlert');
  if(a){
    a.textContent=cr?('⚠ '+cr+' crashed — see Activity'):'✓ all systems normal';
    a.style.color=cr?'var(--warn)':'var(--dim)';
    a.style.borderColor=cr?'#5a3b1f':'var(--line)';
  }
  const av=document.querySelector('#sidebar .nav a[data-view="activity"]');
  if(av){ let pip=av.querySelector('.pip');
    if(cr){ if(!pip){ pip=document.createElement('span'); pip.className='pip warn'; av.appendChild(pip); } pip.textContent=cr; pip.style.display=''; }
    else if(pip){ pip.style.display='none'; } }
}

function showView(name,arg){
  CURVIEW=name;
  ['Dashboard','Fleet','Activity','Telemetry','Automation','Notifications'].forEach(v=>{
    const el=$('view'+v); if(el) el.style.display=(v.toLowerCase()===name)?'':'none';
  });
  if(telTimer&&name!=='telemetry'){clearInterval(telTimer);telTimer=null;}
  if(name==='dashboard'){ refresh(); }
  else if(name==='fleet'){ loadFleetView(); }
  else if(name==='activity'){ loadActivityView(); }
  else if(name==='telemetry'){ openTelemetry(arg); }
  else if(name==='automation'){ renderAutomationView(); }
  else if(name==='notifications'){ loadMyNotificationsView(); }
  renderSlimTop(); refreshNavActive(); refreshClientTabsActive();
  window.scrollTo(0,0);
}

async function loadFleetView(){
  const el=$('viewFleet');
  el.innerHTML='<div class="pagehd"><h1>Fleet</h1><span class="sub">loading…</span></div>';
  let d; try{ d=await api('/api/fleet/status'); }catch(e){ el.innerHTML='<div class="pagehd"><h1>Fleet</h1></div><div class="panel hint">failed to load fleet status</div>'; return; }
  const rows=(d&&d.fleet)||[];
  const boxes=rows.length, bots=rows.reduce((a,r)=>a+(r.bots||0),0), running=rows.reduce((a,r)=>a+(r.running||0),0);
  const offline=rows.filter(r=>!r.reachable).length;
  const g=(k,val,p)=>`<div class="gauge ${p>=85?'warn':''}"><div class="k"><span>${k}</span><span>${p}%</span></div><div class="v">${val}</div><div class="b"><i style="width:${p}%"></i></div></div>`;
  const cards=rows.map(r=>{
    const host=r.host||{};
    const hcpu=hostCpu(host), cpu=hcpu.pct;
    const mem=host.mem_total?Math.round(100*host.mem_used/host.mem_total):0;
    const off=!r.reachable;
    const name=(r.controller?'★ ':'')+esc(r.label||r.name);
    const sub=r.controller?'controller':esc((r.ssh_user||'')+'@'+(r.ssh_host||''));
    const stat=off?('<span style="color:var(--crash)">⚠ offline'+(r.error?(' — '+esc(r.error)):'')+'</span>')
      :`${r.running||0}/${r.bots||0} bots running`;
    const gauges=(!off&&host.mem_total)?(g('CPU',(host.cpu_pct!=null?host.cpu_pct.toFixed(0)+'% of '+(host.cpus||'?')+' threads':(host.load?host.load[0].toFixed(2):'?')+' load'),cpu)+'<div style="height:.5rem"></div>'+g('MEM',mem+'% used',mem)):'';
    const actions=r.controller?'<button class="go" onclick="showView(\'dashboard\')">Open dashboard</button>':
      (off?`<button class="go" onclick="reconnectBox('${jsq(r.name)}',this)">↻ Reconnect</button> <button onclick="openBoxes()">Manage</button>`
          :`<button class="go" onclick="openNode('${jsq(r.name)}')">Open</button> <button onclick="openBoxes()">Manage</button>`);
    return `<div class="panel${off?' boxoff':''}"><h3>${name}</h3><div class="path" style="margin-top:-.5rem">${sub}</div>
      <div style="font-weight:800;font-size:1.1rem;margin:.5rem 0 .7rem">${stat}</div>${gauges}
      <div class="row" style="margin-top:.8rem">${actions}</div></div>`;
  }).join('');
  // every bot on every reachable box, tagged with its host box
  const allbots=[];
  rows.forEach(r=>{
    const blabel=r.controller?(r.label||'Controller'):(r.label||r.name);
    (r.instances||[]).forEach(i=>allbots.push(Object.assign({_box:blabel,_boxname:r.name,_controller:r.controller},i)));
  });
  const trows=allbots.map(b=>{
    const col=b.status==='running'?'var(--run)':(b.status==='crashed'?'var(--crash)':'var(--stop)');
    const cpu=(b.stats&&b.stats.cpu_pct!=null)?b.stats.cpu_pct+'%':'—';
    const mem=(b.stats&&b.stats.rss)?fmtBytes(b.stats.rss):'—';
    const onclk=b._controller?`showView('telemetry','${jsq(b.name)}')`:`openNode('${jsq(b._boxname)}')`;
    return `<tr><td style="font-weight:700;cursor:pointer" onclick="${onclk}">${esc(b.name)}</td>
      <td style="font-family:var(--mono);font-size:.74rem;color:var(--dim)">${b._controller?'★ ':''}${esc(b._box)}</td>
      <td><span style="color:${col};font-family:var(--mono);font-size:.72rem">● ${esc((b.status||'').toUpperCase())}</span></td>
      <td>${cpu}</td><td>${mem}</td></tr>`;
  }).join('');
  const offNote=offline?`<div class="hint" style="margin-top:.6rem">${offline} box${offline===1?'':'es'} offline — their bots can't be listed until you reconnect (see the darkened card${offline===1?'':'s'} above).</div>`:'';
  el.innerHTML=`<div class="pagehd"><h1>Fleet</h1><span class="sub">${boxes} box${boxes===1?'':'es'} · ${bots} bots · ${running} running</span></div>
    <div class="sumstrip">
      <div class="s"><div class="k">Boxes</div><div class="v">${boxes}</div></div>
      <div class="s good"><div class="k">Bots running</div><div class="v">${running}</div></div>
      <div class="s"><div class="k">Total bots</div><div class="v">${bots}</div></div>
      <div class="s ${offline?'bad':''}"><div class="k">Offline boxes</div><div class="v">${offline}</div></div>
    </div>
    <div class="cols3">${cards}</div>
    <div class="panel" style="margin-top:1rem"><h3>All bots<span class="sub">every bot on every box · click a controller bot for telemetry, a node bot to open its box</span></h3>
      <table class="tbl"><thead><tr><th>Bot</th><th>Box</th><th>Status</th><th>CPU</th><th>MEM</th></tr></thead>
      <tbody>${trows||'<tr><td colspan="5" class="hint">no instances</td></tr>'}</tbody></table>${offNote}</div>`;
}
async function reconnectBox(name,btn){
  const o=btn.innerHTML; btn.disabled=true; btn.innerHTML='<span class="spin"></span> reconnecting…';
  let d; try{ d=await api('/api/nodes/reconnect','POST',{name}); }catch(e){ d={error:String(e)}; }
  btn.disabled=false; btn.innerHTML=o;
  if(d&&d.error&&!('reachable' in d)){ alert('✗ '+d.error); return; }
  if(d&&!d.reachable){ alert('Still offline'+(d.error?(': '+d.error):'.')); }
  // refresh whichever view called this — the Boxes modal or the separate Fleet page
  if($('boxScrim')&&$('boxScrim').classList.contains('open')) loadBoxes(); else loadFleetView();
}

async function loadActivityView(){
  const el=$('viewActivity');
  const list=Object.values((typeof INSTMAP!=='undefined'&&INSTMAP)||{});
  const t=thr(); let evs=[];
  list.filter(i=>i.status==='crashed').forEach(i=>evs.push({sev:'crit',bot:i.name,m:'crashed — needs a restart'}));
  list.filter(i=>i.status==='running'&&i.stats).forEach(i=>{
    const cores=(typeof HOST!=='undefined'&&HOST&&HOST.cpus)||1, memTotal=(typeof HOST!=='undefined'&&HOST&&HOST.mem_total)||0;
    if(i.stats.cpu_pct!=null && i.stats.cpu_pct>=t.cpu_pct*cores) evs.push({sev:'warn',bot:i.name,m:'high CPU — '+i.stats.cpu_pct+'%'});
    if(memTotal && i.stats.rss && (100*i.stats.rss/memTotal)>=t.mem_pct) evs.push({sev:'warn',bot:i.name,m:'high memory — '+fmtBytes(i.stats.rss)});
  });
  let ph=null; try{ ph=await api('/api/proxies/health','POST',{}); }catch(e){}
  const phrows=(ph&&(ph.errored||ph.results||ph.instances))||[];
  (Array.isArray(phrows)?phrows:[]).forEach(r=>{
    const nm=r.name||r.instance||r; if(nm) evs.push({sev:'warn',bot:nm,m:'proxy issue detected — '+(r.sample||r.reason||'check the console')});
  });
  const run=list.filter(i=>i.status==='running');
  run.forEach(i=>evs.push({sev:'ok',bot:i.name,m:'running'+((i.stats&&i.stats.cpu_pct!=null)?(' · '+i.stats.cpu_pct+'% cpu'):'')}));
  const crashed=list.filter(i=>i.status==='crashed').length;
  const warns=evs.filter(e=>e.sev==='warn').length;
  const ord={crit:0,warn:1,info:2,ok:3};
  evs.sort((a,b)=>ord[a.sev]-ord[b.sev]);
  const feed=evs.map(e=>`<div class="ev ${e.sev}"><div class="when">now</div><div class="edot"></div><div class="eb"><div class="m"><span class="tag">${esc(e.bot)}</span>${esc(e.m)}</div></div></div>`).join('')||'<div class="hint" style="padding:1rem">No activity.</div>';
  el.innerHTML=`<div class="pagehd"><h1>Activity &amp; alerts</h1><span class="sub">live snapshot of this box</span></div>
    <div class="sumstrip">
      <div class="s ${crashed?'bad':''}"><div class="k">Crashed</div><div class="v">${crashed}</div></div>
      <div class="s ${warns?'warnv':''}"><div class="k">Warnings</div><div class="v">${warns}</div></div>
      <div class="s good"><div class="k">Running</div><div class="v">${run.length}</div></div>
      <div class="s"><div class="k">Total bots</div><div class="v">${list.length}</div></div>
    </div>
    <div class="filters"><span class="hint">Derived live from current status, resource thresholds and proxy-console scan. A persistent event log is coming in v1.6.</span></div>
    <div class="panel"><div class="feed">${feed}</div></div>`;
}

function telTilesHtml(i){
  const st=i.stats||{};
  const memTotal=(typeof HOST!=='undefined'&&HOST&&HOST.mem_total)||0;
  const memPct=(memTotal&&st.rss)?Math.round(100*st.rss/memTotal):0;
  const T=[
    ['STATUS', i.status==='running'?'<span style="color:var(--run)">RUNNING</span>':(i.status==='crashed'?'<span style="color:var(--crash)">CRASHED</span>':'STOPPED')],
    ['CPU', (st.cpu_pct!=null?st.cpu_pct:'—')+' <small>%</small>'],
    ['MEMORY', (st.rss?fmtBytes(st.rss):'—')],
    ['MEM SHARE', memPct+' <small>% host</small>'],
    ['PROCS', (st.procs!=null?st.procs:'—')],
    ['PID', (st.pid!=null?st.pid:'—')],
  ];
  return T.map(t=>`<div class="tile"><div class="k">${t[0]}</div><div class="v">${t[1]}</div></div>`).join('');
}
function telSpark(vals,color){
  const w=560,h=120,n=vals.length;
  if(!n) return '';
  const mn=Math.min.apply(null,vals), mx=Math.max.apply(null,vals), rng=(mx-mn)||1;
  const pts=vals.map((v,idx)=>[n>1?idx/(n-1)*w:w/2, h-10-(v-mn)/rng*(h-22)]);
  const d='M'+pts.map(p=>p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' L');
  const last=pts[pts.length-1];
  return `<svg class="chart" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><path d="${d} L${w} ${h} L0 ${h} Z" fill="${color}" opacity="0.12"/><path d="${d}" fill="none" stroke="${color}" stroke-width="2"/><circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="3.2" fill="${color}"/></svg>`;
}
function telDrawChart(){
  const c=$('telChart'); if(!c)return;
  const s=telSeries[TELBOT]||[];
  const acc=getComputedStyle(document.documentElement).getPropertyValue('--acc').trim()||'#3ddc97';
  c.innerHTML=s.length?telSpark(s,acc):'<div class="hint" style="padding:1.6rem 0">collecting samples…</div>';
}
async function telTailNow(){
  if(!TELBOT)return;
  let d; try{ d=await api(`/api/instances/${encodeURIComponent(TELBOT)}/logs?lines=200`);}catch(e){return;}
  const box=$('telLog'); if(!box)return;
  const txt=d.logs||'(not running)';
  if(txt===box.__last)return;
  const atBottom=box.scrollHeight-box.scrollTop-box.clientHeight<60;
  box.__last=txt; box.innerHTML=ansiToHtml(txt);
  if(atBottom)box.scrollTop=box.scrollHeight;
}
function openTelemetry(name){
  const list=Object.values((typeof INSTMAP!=='undefined'&&INSTMAP)||{});
  if(!name) name=TELBOT||((list.find(i=>i.status==='running')||list[0]||{}).name);
  TELBOT=name;
  const el=$('viewTelemetry'), i=(typeof INSTMAP!=='undefined'&&INSTMAP)?INSTMAP[TELBOT]:null;
  if(!i){ el.innerHTML='<div class="pagehd"><h1>Telemetry</h1></div><div class="panel hint">No instance to show yet.</div>'; return; }
  const opts=list.map(x=>`<option value="${esc(x.name)}"${x.name===TELBOT?' selected':''}>${esc(x.name)}</option>`).join('');
  el.innerHTML=`<div class="pagehd"><h1>${esc(TELBOT)}</h1><span class="sub">${esc(i.dir||'')}</span><span class="sp" style="flex:1"></span>
      <select onchange="showView('telemetry',this.value)" style="font-size:.8rem;padding:.35rem .5rem">${opts}</select></div>
    <div class="tiles" id="telTiles">${telTilesHtml(i)}</div>
    <div class="cols">
      <div class="panel"><h3>CPU<span class="sub">live · since opened</span></h3><div id="telChart"></div></div>
      <div class="panel"><h3>Actions</h3>
        <div class="row"><button class="go" onclick="act('${jsq(TELBOT)}','start',this)">▶ Start</button>
          <button class="warn" onclick="act('${jsq(TELBOT)}','restart',this)">⟳ Restart</button>
          <button class="danger" onclick="act('${jsq(TELBOT)}','stop',this)">■ Stop</button></div>
        <div style="margin-top:.8rem"><button onclick="openDrawer('${jsq(TELBOT)}')">⋯ Full console &amp; config</button></div>
        <div class="hint" style="margin-top:.8rem">Game telemetry (totems / food / flight speed) streams in the bot's console — open the full console for the live tail + scroll-pause.</div>
      </div>
    </div>
    <div class="panel" style="margin-top:1rem"><h3>Console<span class="sub">live tail</span></h3>
      <pre class="log" id="telLog" style="height:240px;overflow:auto">…</pre></div>`;
  telSeries[TELBOT]=telSeries[TELBOT]||[];
  if(i.stats&&i.stats.cpu_pct!=null) telSeries[TELBOT].push(i.stats.cpu_pct);
  telDrawChart(); telTailNow();
  if(telTimer)clearInterval(telTimer);
  telTimer=setInterval(telTick,4000);
}
function telTick(){
  if(CURVIEW!=='telemetry'){ if(telTimer){clearInterval(telTimer);telTimer=null;} return; }
  const i=(typeof INSTMAP!=='undefined'&&INSTMAP)?INSTMAP[TELBOT]:null; if(!i)return;
  if(i.stats&&i.stats.cpu_pct!=null){ (telSeries[TELBOT]=telSeries[TELBOT]||[]).push(i.stats.cpu_pct); if(telSeries[TELBOT].length>40)telSeries[TELBOT].shift(); }
  const tt=$('telTiles'); if(tt)tt.innerHTML=telTilesHtml(i);
  telDrawChart(); telTailNow();
}
let SCHEDJOBS=[], SCHEDHOOK='', SCHEDRT={}, SCHEDBOXES=[], SCHEDBOTS={};
async function renderAutomationView(){
  const el=$('viewAutomation');
  el.innerHTML='<div class="pagehd"><h1>Automation</h1><span class="sub">loading…</span></div>';
  let d; try{ d=await api('/api/schedules'); }catch(e){ el.innerHTML='<div class="pagehd"><h1>Automation</h1></div><div class="panel hint">failed to load</div>'; return; }
  SCHEDJOBS=(d.schedules&&d.schedules.jobs)||[]; SCHEDHOOK=(d.schedules&&d.schedules.notify_webhook)||''; SCHEDRT=d.runtime||{};
  SCHEDBOXES=[{v:'',l:curBoxLabel()}]; SCHEDBOTS={'':[]};
  // this box's bots (running or not) — authoritative local instance list
  try{ const il=await api('/api/instances'); SCHEDBOTS['']=((il&&il.instances)||[]).map(i=>i.name).filter(Boolean).sort(); }catch(e){}
  // connected boxes + their bots (best-effort; one fleet sweep)
  try{
    const fs=await api('/api/fleet/status'); let nodes=0;
    ((fs&&fs.fleet)||[]).forEach(r=>{
      if(r.controller)return; nodes++;
      SCHEDBOXES.push({v:r.name,l:r.name});
      SCHEDBOTS[r.name]=Array.isArray(r.bot_names)?r.bot_names.filter(Boolean).slice().sort():[];
    });
    if(nodes)SCHEDBOXES.push({v:'*',l:'All boxes'});
  }catch(e){}
  schedDraw();
}
// options for the target-bot dropdown given the selected box
function schedBotOpts(box,sel){
  const opts=[`<option value="all"${sel==='all'?' selected':''}>All bots</option>`];
  if(box==='*')return opts.join('');   // across all boxes only "all" is meaningful
  (SCHEDBOTS[box]||[]).forEach(nm=>opts.push(`<option value="${esc(nm)}"${nm===sel?' selected':''}>${esc(nm)}</option>`));
  return opts.join('');
}
// repopulate the target-bot dropdown when the box changes
function schedBoxSync(){
  const box=$('njBox')?$('njBox').value:'', sel=$('njTarget'); if(!sel)return;
  const cur=sel.value;
  sel.innerHTML=schedBotOpts(box,cur);
  if(![...sel.options].some(o=>o.value===cur))sel.value='all';
  sel.disabled=(box==='*');
}
function schedRel(ts){ const ms=ts*1000-Date.now(); if(ms<0)return'due'; const m=Math.round(ms/60000); if(m<60)return'in '+m+'m'; const h=Math.floor(m/60); return 'in '+h+'h '+(m%60)+'m'; }
function schedDraw(){
  const el=$('viewAutomation');
  const rows=SCHEDJOBS.length?SCHEDJOBS.map(j=>{
    const rt=SCHEDRT[j.id]||{};
    const when=j.trigger==='on_crash'?('on crash · up to '+(j.max_tries||3)+'×'):esc(j.when||'');
    const tgt=(j.box==='*'?'all boxes':(j.box?esc(j.box):curBoxLabel()))+' · '+esc(j.target||'all');
    const act=esc(j.action)+(j.action==='command'?(': '+esc(j.command||'')):'');
    const nxt=j.trigger==='on_crash'?'watching':(rt.next_run?schedRel(rt.next_run):'—');
    return `<tr>
      <td><div class="tgl ${j.enabled?'on':''}" onclick="schedToggle('${j.id}')"></div></td>
      <td style="font-weight:600">${esc(j.name||act)}<div class="hint" style="font-family:var(--mono);font-size:.6rem">${when}</div></td>
      <td style="font-family:var(--mono);font-size:.73rem;color:var(--dim)">${tgt}</td>
      <td style="font-family:var(--mono);font-size:.73rem">${act}</td>
      <td style="font-family:var(--mono);font-size:.72rem;color:var(--acc)">${nxt}</td>
      <td style="font-family:var(--mono);font-size:.66rem;color:var(--dim);max-width:230px;overflow:hidden;text-overflow:ellipsis">${rt.last_result?esc(rt.last_result):'—'}</td>
      <td style="white-space:nowrap"><button onclick="schedRun('${j.id}')">Run</button> <button class="danger" onclick="schedDelete('${j.id}')">✕</button></td></tr>`;
  }).join(''):'<tr><td colspan="7" class="hint">No jobs yet — add one below.</td></tr>';
  const boxopts=SCHEDBOXES.map(b=>`<option value="${esc(b.v)}">${esc(b.l)}</option>`).join('');
  el.innerHTML=`<div class="pagehd"><h1>Automation</h1><span class="sub">${SCHEDJOBS.length} job(s) · ${SCHEDJOBS.filter(j=>j.enabled).length} active · runner ticks ~30s</span></div>
    <div class="panel" style="margin-bottom:1rem"><h3>Scheduled jobs<span class="sub">restart / command / watchdog · this box or any connected box</span></h3>
      <table class="tbl"><thead><tr><th>On</th><th>Job</th><th>Target</th><th>Action</th><th>Next</th><th>Last result</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="cols" style="grid-template-columns:1.4fr 1fr">
      <div class="panel"><h3>New job</h3>
        <div class="frow"><div class="flabel">Trigger</div><div class="fctrl"><select id="njTrig" onchange="schedFormSync()"><option value="time">Time schedule</option><option value="on_crash">On crash (watchdog)</option></select></div></div>
        <div class="frow" id="njWhenRow"><div class="flabel">When <span class="unit">cron / every / daily</span></div><div class="fctrl"><input type="text" id="njWhen" placeholder="0 4 * * *   ·   every:2h   ·   daily:04:00"></div></div>
        <div class="frow" id="njTriesRow" style="display:none"><div class="flabel">Max restarts · cooldown s</div><div class="fctrl"><input type="text" id="njTries" value="3" class="snum"> <input type="text" id="njCool" value="60" class="snum"></div></div>
        <div class="frow"><div class="flabel">Box</div><div class="fctrl"><select id="njBox" onchange="schedBoxSync()">${boxopts}</select></div></div>
        <div class="frow"><div class="flabel">Target bot <span class="unit">running or not</span></div><div class="fctrl"><select id="njTarget">${schedBotOpts('','all')}</select></div></div>
        <div class="frow"><div class="flabel">Action</div><div class="fctrl"><select id="njAction" onchange="schedFormSync()"><option value="restart">Restart</option><option value="start">Start</option><option value="stop">Stop</option><option value="command">Send command</option></select></div></div>
        <div class="frow" id="njCmdRow" style="display:none"><div class="flabel">Command</div><div class="fctrl"><input type="text" id="njCmd" placeholder="fly resupplyspares"></div></div>
        <div class="frow"><div class="flabel">Name <span class="unit">optional</span></div><div class="fctrl"><input type="text" id="njName" placeholder="Nightly restart"></div></div>
        <div class="frow"><div class="flabel">Notify</div><div class="fctrl"><div class="tgl" id="njNotify" onclick="this.classList.toggle('on')"></div></div></div>
        <div class="mbar" style="margin-top:.6rem"><span class="msg" id="njMsg" style="color:var(--dim);flex:1"></span><button class="go" onclick="schedAdd()">+ Add job</button></div></div>
      <div class="panel"><h3>Notifications</h3>
        <div class="hint" style="margin-bottom:.5rem">Jobs with <b>Notify</b> on ping ntfy (Apprise/Discord too, if you've also set those up) when they run or the watchdog restarts a bot.</div>
        <div class="row"><button onclick="openSettings();setTab('not')">⚙ Configure in Settings → Notifications</button></div>
        <div class="hint" style="margin-top:.9rem">Schedule examples: <code>every:30m</code>, <code>daily:04:00</code>, cron <code>0 */6 * * *</code> (every 6h). For resupply, use action <b>Send command</b> with <code>fly resupplyspares</code>.</div></div>
    </div>`;
  schedFormSync(); schedBoxSync();
}
function schedFormSync(){
  if(!$('njTrig'))return;
  $('njWhenRow').style.display=($('njTrig').value==='time')?'':'none';
  $('njTriesRow').style.display=($('njTrig').value==='on_crash')?'':'none';
  $('njCmdRow').style.display=($('njAction').value==='command')?'':'none';
}
async function schedPersist(msgEl){
  const d=await api('/api/settings','POST',{schedules:{notify_webhook:SCHEDHOOK, jobs:SCHEDJOBS}});
  if(d.error){ if(msgEl){msgEl.style.color='var(--crash)';msgEl.textContent='✗ '+d.error;} return false; }
  if(d.settings&&d.settings.schedules){ SCHEDJOBS=d.settings.schedules.jobs||SCHEDJOBS; SCHEDHOOK=d.settings.schedules.notify_webhook||''; }
  return true;
}
async function schedAdd(){
  const t=$('njTrig').value, action=$('njAction').value;
  const job={trigger:t, box:$('njBox').value, target:($('njTarget').value.trim()||'all'),
    action:action, command:$('njCmd')?$('njCmd').value.trim():'', name:$('njName').value.trim(),
    notify:$('njNotify').classList.contains('on'), enabled:true};
  if(t==='time'){ job.when=$('njWhen').value.trim(); if(!job.when){ $('njMsg').style.color='var(--crash)'; $('njMsg').textContent='enter a schedule'; return; } }
  else { job.max_tries=parseInt($('njTries').value)||3; job.cooldown=parseInt($('njCool').value)||60; }
  if(action==='command'&&!job.command){ $('njMsg').style.color='var(--crash)'; $('njMsg').textContent='enter a command'; return; }
  SCHEDJOBS.push(job); $('njMsg').style.color='var(--dim)'; $('njMsg').textContent='saving…';
  if(await schedPersist($('njMsg'))) renderAutomationView(); else SCHEDJOBS.pop();
}
async function schedToggle(id){ const j=SCHEDJOBS.find(x=>x.id===id); if(!j)return; j.enabled=!j.enabled; if(await schedPersist())schedDraw(); }
async function schedDelete(id){ if(!confirm('Delete this job?'))return; SCHEDJOBS=SCHEDJOBS.filter(x=>x.id!==id); if(await schedPersist())renderAutomationView(); }
async function schedRun(id){ const d=await api('/api/schedules/run','POST',{id}); if(d.error)alert('Run failed: '+d.error); else setTimeout(renderAutomationView,500); }

/* settings → appearance: sidebar picker */
function pickSidebar(v){ SELSIDEBAR=v; document.querySelectorAll('#sidebarRow .chip').forEach(c=>c.classList.toggle('sel',c.dataset.sb===v)); previewLayout(); }
function pickSide(v){ SELSIDE=v; previewLayout(); }
function previewLayout(){ renderSidebar({sidebar:SELSIDEBAR,sidebar_side:SELSIDE}); }

/* ⌘K command palette — search bots (this box + across connected boxes) + jump to pages */
let PAL=[], PALSEL=0, PALFLEET=null;
function palHasSidebar(){ return !!(SETTINGS&&SETTINGS.ui&&SETTINGS.ui.sidebar&&SETTINGS.ui.sidebar!=='off'); }
async function openPalette(){
  $('palScrim').classList.add('open');
  const i=$('palInput'); i.value=''; PALSEL=0; palRender();
  setTimeout(()=>i.focus(),30);
  try{ const d=await api('/api/fleet/status'); PALFLEET=(d&&d.fleet)||[]; palRender(); }catch(e){}
}
function closePalette(e){ if(e&&e.target!==$('palScrim'))return; $('palScrim').classList.remove('open'); }
function palItems(){
  const items=[], side=palHasSidebar();
  Object.values((typeof INSTMAP!=='undefined'&&INSTMAP)||{}).forEach(b=>{
    items.push({kind:'bot',lbl:b.name,box:curBoxLabel(),dot:b.status,
      go:()=>{ side?showView('telemetry',b.name):openDrawer(b.name); }});
  });
  (PALFLEET||[]).filter(r=>!r.controller&&r.reachable&&Array.isArray(r.bot_names)).forEach(r=>{
    r.bot_names.forEach(nm=>{ if(nm) items.push({kind:'xbot',lbl:nm,box:r.name,go:()=>openNode(r.name)}); });
  });
  const modal=[
    {ic:'🖥',lbl:'Boxes',go:()=>openBoxes()},{ic:'🌐',lbl:'Proxies',go:()=>openProxies()},
    {ic:'➕',lbl:'Add Bot',go:()=>openDeploy()},{ic:'📁',lbl:'Files',go:()=>openFiles()},
    {ic:'👥',lbl:'Share',go:()=>openShares()},{ic:'👤',lbl:'Users',go:()=>openUsers()},
    {ic:'🔗',lbl:'Connect',go:()=>openConnection()},{ic:'⟲',lbl:'Scan existing',go:()=>openScan()},
    {ic:'⚙',lbl:'Settings',go:()=>openSettings()},
  ];
  const views=[
    {ic:'▦',lbl:'Dashboard',go:()=>showView('dashboard')},{ic:'❖',lbl:'Fleet',go:()=>showView('fleet')},
    {ic:'⚡',lbl:'Activity & alerts',go:()=>showView('activity')},{ic:'⏱',lbl:'Automation',go:()=>showView('automation')},
  ];
  (side?views.concat(modal):modal).forEach(p=>items.push(Object.assign({kind:'page'},p)));
  const q=($('palInput').value||'').trim().toLowerCase();
  return q?items.filter(it=>it.lbl.toLowerCase().includes(q)||(it.box&&it.box.toLowerCase().includes(q))):items;
}
function palRender(){
  PAL=palItems(); if(PALSEL>=PAL.length)PALSEL=Math.max(0,PAL.length-1);
  const box=$('palResults');
  if(!PAL.length){ box.innerHTML='<div class="palhint" style="border:none">No matches.</div>'; }
  else box.innerHTML=PAL.map((it,idx)=>{
    let ic, tag;
    if(it.kind==='page'){ ic=it.ic; tag='<span class="pk">page</span>'; }
    else if(it.kind==='bot'){ const c=it.dot==='running'?'var(--run)':(it.dot==='crashed'?'var(--crash)':'var(--dim)');
      ic=`<span style="color:${c}">●</span>`; tag=`<span class="pk">bot · ${esc(curBoxLabel())}</span>`; }
    else { ic='<span style="color:var(--dim)">●</span>'; tag=`<span class="pk">bot · ${esc(it.box)}</span>`; }
    return `<div class="palitem ${idx===PALSEL?'sel':''}" onclick="palPick(${idx})" onmousemove="if(PALSEL!=${idx}){PALSEL=${idx};palHi();}"><span class="pic">${ic}</span><span class="pl">${esc(it.lbl)}</span>${tag}</div>`;
  }).join('');
  const sc=$('palScope'); if(sc) sc.textContent=PALFLEET?(PALFLEET.filter(r=>r.reachable).length+' box(es)'):curBoxLabel();
}
function palHi(){ document.querySelectorAll('#palResults .palitem').forEach((el,idx)=>el.classList.toggle('sel',idx===PALSEL)); const s=document.querySelector('#palResults .palitem.sel'); if(s)s.scrollIntoView({block:'nearest'}); }
function palPick(idx){ const it=PAL[idx]; if(!it)return; closePalette(); try{ it.go(); }catch(e){} }
function palKey(e){
  if(e.key==='Escape'){ closePalette(); }
  else if(e.key==='ArrowDown'){ e.preventDefault(); PALSEL=Math.min(PAL.length-1,PALSEL+1); palHi(); }
  else if(e.key==='ArrowUp'){ e.preventDefault(); PALSEL=Math.max(0,PALSEL-1); palHi(); }
  else if(e.key==='Enter'){ e.preventDefault(); palPick(PALSEL); }
}
document.addEventListener('keydown',function(e){
  if((e.metaKey||e.ctrlKey)&&(e.key==='k'||e.key==='K')){ e.preventDefault(); openPalette(); }
});

let PROXROWS=[], BULKSEL=new Set();
let CONN={port:8765,user:'ubuntu',public_ip:''};
function copyText(t,btn){
  const done=()=>{ if(btn){ const o=btn.textContent; btn.textContent='✓'; setTimeout(()=>btn.textContent=o,1200); } };
  if(navigator.clipboard&&navigator.clipboard.writeText){ navigator.clipboard.writeText(t).then(done,()=>{}); }
  else{ const a=document.createElement('textarea'); a.value=t; document.body.appendChild(a); a.select();
    try{document.execCommand('copy');done();}catch(e){} a.remove(); }
}
async function openConnection(){
  $('connScrim').classList.add('open'); $('connMsg').textContent='';
  if($('connHead')) $('connHead').textContent='Connect / Reconnect';
  if($('connForUser')) $('connForUser').style.display='none';
  $('connUrl').value=location.origin;
  try{ CONN=await api('/api/connection'); }catch(e){}
  const localish=['localhost','127.0.0.1','::1','[::1]'].includes(location.hostname);
  $('connTunnel').style.display=localish?'block':'none';
  $('connDirect').style.display=localish?'none':'block';
  if(localish){ $('connIp').value=CONN.public_ip||''; renderConn(); }
  try{ const nd=await api('/api/nodes'); if($('connMulti'))$('connMulti').style.display=(localish&&nd&&nd.nodes&&nd.nodes.length)?'block':'none'; }catch(e){}
}
function closeConnection(e){ if(e&&e.target!==$('connScrim'))return; $('connScrim').classList.remove('open'); }
/* per-user connect/re-auth info — same modal as the owner's Connect/Reconnect, with a banner naming the user */
async function userConnInfo(name){
  await openConnection();
  if($('connHead')) $('connHead').textContent='Connect info — '+name;
  const b=$('connForUser'); if(b){ b.style.display='block';
    b.innerHTML='Give <b>'+esc(name)+'</b> this so they can reach their dashboard. They sign in with their username <b>'+esc(name)+'</b> and the password you set (or their invite link). Their bots + this dashboard run on the VPS and keep going — they just reopen the bookmark below, logging in only if their session expired.'; }
}

// ---- Boxes (multi-VPS controller) ----
// Rename a box: the controller's name lives in settings.box_name; a node's is a
// display label over its (unchanged) registry key. Refreshes every place the name shows.
async function renameBox(isController, name, current){
  const v=prompt(isController?'Name for the controller box:':'Display name for this box:', current||'');
  if(v===null) return;
  let d;
  if(isController){ d=await api('/api/settings','POST',{box_name:v.trim()}); if(d&&d.settings) SETTINGS=d.settings; }
  else { d=await api('/api/nodes/label','POST',{name:name,label:v.trim()}); }
  if(d&&d.error){ alert('✗ '+d.error); return; }
  loadBoxes();
  try{ renderSidebar(SETTINGS&&SETTINGS.ui); }catch(e){}
  try{ showView(CURVIEW); }catch(e){}
}
async function openBoxes(){
  const sw=$('sbBoxWrap'); if(sw) sw.classList.remove('open');
  const sm=$('sbBoxMenu'); if(sm) sm.classList.remove('open');
  const bm=$('boxswitchMenu'); if(bm) bm.classList.remove('open');
  $('boxScrim').classList.add('open'); $('boxMsg').textContent=''; await loadBoxes();
}
function closeBoxes(e){ if(e&&e.target!==$('boxScrim'))return; $('boxScrim').classList.remove('open'); }
function boxMode(){
  const m=(document.querySelector('input[name=boxmode]:checked')||{}).value||'ssh';
  $('boxSsh').style.display=(m==='ssh')?'flex':'none';
  $('boxSshBar').style.display=(m==='ssh')?'flex':'none';
  $('boxDo').style.display=(m==='do')?'flex':'none';
  if(m==='do')loadDo(false);
}
function hostBit(h){
  if(!h)return '';
  let s='';
  if(h.load&&h.load.length)s+=' · load '+(+h.load[0]).toFixed(2);
  if(h.mem_total)s+=' · mem '+Math.round(100*(h.mem_used||0)/h.mem_total)+'%';
  return s;
}
async function loadBoxes(){
  const el=$('boxList');
  let d; try{ d=await api('/api/fleet/status'); }catch(e){ el.innerHTML='<span class="hint">failed to load</span>'; return; }
  const rows=(d&&d.fleet)||[];
  const nodes=rows.filter(r=>!r.controller);
  $('boxBulk').style.display=nodes.length?'flex':'none';
  if(!nodes.length){ el.innerHTML='<span class="hint">No other boxes connected yet — the controller is your current dashboard. Add another below.</span>'; return; }
  el.innerHTML=rows.map(r=>{
    const up=r.reachable, col=up?'var(--ok,#3a6f5a)':'var(--crash,#c25)';
    const meta=up?((r.running||0)+'/'+(r.bots||0)+' bots running'+hostBit(r.host)):('offline'+(r.error?(' — '+esc(r.error)):''));
    const sub=r.controller?'controller':esc((r.ssh_user||'')+'@'+(r.ssh_host||''));
    const ren=`<button title="Rename this box" onclick="renameBox(${r.controller?'true':'false'},'${jsq(r.name)}','${jsq(r.label||r.name)}')">✎</button>`;
    // every box gets a real way to open it — including the controller, which used to be a dead end if you
    // pulled this window up while already viewing another box's dashboard.
    const openBtn=r.controller?`<button onclick="openNode('')">Open</button>`
      :(up?`<button onclick="openNode('${jsq(r.name)}')">Open</button>`
          :`<button onclick="reconnectBox('${jsq(r.name)}',this)">↻ Reconnect</button>`);
    const right=ren+(r.controller?` <span class="hint">controller</span> ${openBtn}`:
      (` ${openBtn} `+
       (r.do?`<button class="danger" onclick="destroyBox('${jsq(r.name)}',this)">Destroy</button> `:'')+
       `<button class="danger" onclick="removeBox('${jsq(r.name)}',this)">Remove</button>`));
    return `<div style="display:flex;align-items:center;gap:.6rem;padding:.45rem .6rem;border:1px solid var(--line);border-radius:9px">
      <span style="width:9px;height:9px;border-radius:50%;background:${col};flex:none"></span>
      <div style="flex:1;min-width:0">
        <div style="font-weight:600">${esc(r.label||r.name)} <span class="hint" style="font-weight:400;font-family:var(--mono)">${sub}</span></div>
        <div class="hint">${meta}</div>
      </div>${right}</div>`;
  }).join('');
}
async function openNode(name){
  try{ await api('/api/node/select','POST',{name}); }
  catch(e){ alert('✗ failed to switch box: '+e); return; }
  location.href='/';
}
async function fleetAction(action,btn){
  if(action==='stop'&&!confirm('Stop ALL bots on ALL boxes?'))return;
  btn.disabled=true; $('boxBulkMsg').style.color='var(--dim)'; $('boxBulkMsg').textContent=action+'ing all boxes…';
  let d; try{ d=await api('/api/fleet/action','POST',{action,targets:['all']}); }catch(e){ d={error:String(e)}; }
  btn.disabled=false;
  if(!d||d.error){ $('boxBulkMsg').style.color='var(--crash)'; $('boxBulkMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  const ok=(d.results||[]).filter(r=>r.ok).length, n=(d.results||[]).length;
  $('boxBulkMsg').style.color='var(--dim)'; $('boxBulkMsg').textContent='✓ '+action+' sent to '+ok+'/'+n+' boxes';
  loadBoxes();
}
async function fleetUpdate(btn){
  if(!confirm('Run self-update (git pull + restart) on all connected nodes?'))return;
  btn.disabled=true; $('boxBulkMsg').style.color='var(--dim)'; $('boxBulkMsg').textContent='updating all nodes…';
  let d; try{ d=await api('/api/fleet/update','POST',{targets:['all']}); }catch(e){ d={error:String(e)}; }
  btn.disabled=false;
  if(!d||d.error){ $('boxBulkMsg').style.color='var(--crash)'; $('boxBulkMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  const res=d.results||[], ok=res.filter(r=>r.ok).length, upd=res.filter(r=>r.ok&&r.updated).length;
  $('boxBulkMsg').style.color='var(--dim)'; $('boxBulkMsg').textContent='✓ '+ok+'/'+res.length+' ok, '+upd+' updated';
  loadBoxes();
}
async function addBox(btn){
  const mode=(document.querySelector('input[name=boxmode]:checked')||{}).value||'ssh';
  if(mode==='do'){ $('boxMsg').style.color='var(--dim)'; $('boxMsg').textContent='DigitalOcean support is coming in the next step.'; return; }
  const name=$('boxName').value.trim(), target=$('boxTarget').value.trim();
  if(!name||!target){ $('boxMsg').style.color='var(--crash)'; $('boxMsg').textContent='Name and SSH target are required.'; return; }
  const body={name, target,
    ssh_key:$('boxKey').value.trim()||undefined,
    remote_port:($('boxRemotePort').value.trim()||undefined),
    basic_user:$('boxBasicUser').value.trim()||undefined,
    basic_pass:$('boxBasicPass').value||undefined};
  const orig=btn.textContent; btn.disabled=true; btn.innerHTML='<span class="spin"></span> connecting…';
  $('boxMsg').style.color='var(--dim)'; $('boxMsg').textContent='opening SSH tunnel + testing…';
  let d; try{ d=await api('/api/nodes','POST',body); }catch(e){ d={error:String(e)}; }
  btn.disabled=false; btn.textContent=orig;
  if(!d||d.error){ $('boxMsg').style.color='var(--crash)'; $('boxMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  const t=d.test||{};
  if(t.reachable){ $('boxMsg').style.color='var(--dim)'; $('boxMsg').textContent='✓ connected — '+(t.instances||0)+' bot(s) on '+d.node.name; }
  else { $('boxMsg').style.color='var(--warn)'; $('boxMsg').textContent='added, but tunnel/API not reachable yet: '+(t.error||'?')+' (it will keep retrying)'; }
  $('boxName').value=''; $('boxTarget').value=''; $('boxKey').value=''; $('boxRemotePort').value=''; $('boxBasicUser').value=''; $('boxBasicPass').value='';
  loadBoxes();
}
async function removeBox(name,btn){
  if(!confirm('Disconnect box "'+name+'"? (Its bots keep running on that VPS; only the tunnel/registration here is removed.)'))return;
  btn.disabled=true;
  let d; try{ d=await api('/api/nodes/remove','POST',{name}); }catch(e){ d={error:String(e)}; }
  if(!d||d.error){ btn.disabled=false; $('boxMsg').style.color='var(--crash)'; $('boxMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  loadBoxes();
}
async function destroyBox(name,btn){
  if(!confirm('DESTROY the DigitalOcean droplet behind "'+name+'"?\n\nThis permanently deletes the VPS and every bot on it. This cannot be undone.'))return;
  if(prompt('Type the box name to confirm permanent destruction:')!==name){ return; }
  btn.disabled=true;
  let d; try{ d=await api('/api/nodes/do/destroy','POST',{name}); }catch(e){ d={error:String(e)}; }
  if(!d||d.error){ btn.disabled=false; alert('Destroy failed: '+((d&&d.error)||'?')); return; }
  loadBoxes();
}

// ---- DigitalOcean ----
let DO_PROV_TIMER=null;
async function loadDo(force){
  let d; try{ d=await api('/api/nodes/do'+(force?'?_='+Date.now():'')); }catch(e){ d={error:String(e)}; }
  if(!d||!d.token_saved){
    $('doTokenBox').style.display='block'; $('doMain').style.display='none';
    if(d&&d.error)$('doTokenMsg').textContent=d.error;
    return;
  }
  $('doTokenBox').style.display='none'; $('doMain').style.display='flex';
  if(d.error){ $('doConnMsg').style.color='var(--crash)'; $('doConnMsg').textContent=d.error; return; }
  // regions
  const rs=$('doRegion'); if(rs)rs.innerHTML=(d.regions||[]).map(r=>`<option value="${esc(r.slug)}">${esc(r.name)} (${esc(r.slug)})</option>`).join('');
  // sizes (default to 1GB)
  const ss=$('doSize'); if(ss){
    ss.innerHTML=(d.sizes||[]).map(s=>{
      const gb=Math.round((s.memory||0)/1024*10)/10;
      return `<option value="${esc(s.slug)}"${s.slug===d.default_size?' selected':''}>${esc(s.slug)} — ${gb}GB / ${s.vcpus} vCPU — $${s.price}/mo</option>`;
    }).join('');
  }
  // existing droplets
  const dl=$('doDropletList');
  const ds=(d.droplets||[]);
  dl.innerHTML=ds.length? ds.map(x=>
    `<div style="display:flex;align-items:center;gap:.5rem;padding:.35rem .5rem;border:1px solid var(--line);border-radius:8px">
      <div style="flex:1;min-width:0"><b>${esc(x.name)}</b> <span class="hint" style="font-family:var(--mono)">${esc(x.public_ip||'no-ip')} · ${esc(x.region||'')} · ${esc(x.status||'')}</span></div>
      <button onclick="doConnect(${x.id},'${esc(x.name)}',this)">Connect</button>
    </div>`).join('') : '<span class="hint">no droplets in this account</span>';
}
async function saveDoToken(btn){
  const token=$('doToken').value.trim();
  if(!token){ $('doTokenMsg').style.color='var(--crash)'; $('doTokenMsg').textContent='paste a token first'; return; }
  btn.disabled=true; $('doTokenMsg').style.color='var(--dim)'; $('doTokenMsg').textContent='saving…';
  let d; try{ d=await api('/api/nodes/do/token','POST',{token}); }catch(e){ d={error:String(e)}; }
  btn.disabled=false; $('doToken').value='';
  if(!d||d.error||!d.token_saved){ $('doTokenMsg').style.color='var(--crash)'; $('doTokenMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  loadDo(true);
}
async function forgetDoToken(){
  if(!confirm('Forget the saved DigitalOcean token?'))return;
  try{ await api('/api/nodes/do/token','POST',{token:''}); }catch(e){}
  loadDo(true);
}
async function doConnect(id,name,btn){
  btn.disabled=true; $('doConnMsg').style.color='var(--dim)'; $('doConnMsg').textContent='connecting '+name+'…';
  let d; try{ d=await api('/api/nodes/do/connect','POST',{droplet_id:id,name}); }catch(e){ d={error:String(e)}; }
  btn.disabled=false;
  if(!d||d.error){ $('doConnMsg').style.color='var(--crash)'; $('doConnMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  const t=d.test||{};
  $('doConnMsg').style.color=t.reachable?'var(--dim)':'var(--warn)';
  $('doConnMsg').textContent=t.reachable?('✓ connected — '+(t.instances||0)+' bot(s)'):('added, not reachable yet: '+(t.error||'?'));
  loadBoxes();
}
async function doProvision(btn){
  const name=$('doNewName').value.trim(), region=$('doRegion').value, size=$('doSize').value;
  if(!name||!region){ $('doProvMsg').style.color='var(--crash)'; $('doProvMsg').textContent='name and region required'; return; }
  if(!confirm('Create a new DigitalOcean droplet "'+name+'" ('+size+')? This starts billing for the VPS.'))return;
  btn.disabled=true; $('doProvMsg').style.color='var(--dim)'; $('doProvMsg').textContent='starting…';
  let d; try{ d=await api('/api/nodes/do/provision','POST',{name,region,size}); }catch(e){ d={error:String(e)}; }
  btn.disabled=false;
  if(!d||d.error){ $('doProvMsg').style.color='var(--crash)'; $('doProvMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  $('doProvMsg').textContent='provisioning…'; $('doProvLog').style.display='block';
  if(DO_PROV_TIMER)clearInterval(DO_PROV_TIMER);
  DO_PROV_TIMER=setInterval(pollProvision,3000); pollProvision();
}
async function pollProvision(){
  let j; try{ j=await api('/api/nodes/do/job'); }catch(e){ return; }
  if(!j)return;
  $('doProvLog').textContent=j.output||'';
  if(j.status==='done'||j.status==='error'){
    clearInterval(DO_PROV_TIMER); DO_PROV_TIMER=null;
    $('doProvMsg').style.color=(j.status==='done')?'var(--dim)':'var(--crash)';
    $('doProvMsg').textContent=(j.status==='done')?'✓ done':'✗ failed';
    loadBoxes();
  }
}
function renderConn(){
  const ip=($('connIp').value.trim()||'YOUR_VPS_IP'), p=CONN.port||8765, u=CONN.user||'ubuntu';
  $('connSsh').value=`ssh -L ${p}:127.0.0.1:${p} ${u}@${ip}`;
}
function dlReconnect(os){
  const ip=encodeURIComponent($('connIp').value.trim());
  if(!ip){ $('connMsg').style.color='var(--crash)'; $('connMsg').textContent='enter the VPS IP first'; return; }
  $('connMsg').style.color='var(--dim)'; $('connMsg').textContent='downloading shortcut…';
  window.location=`/api/connection/script?os=${os}&ip=${ip}&port=${CONN.port||8765}&user=${encodeURIComponent(CONN.user||'')}`;
}
function dlMulti(os){
  const ip=encodeURIComponent($('connIp').value.trim());
  if(!ip){ $('connMsg').style.color='var(--crash)'; $('connMsg').textContent='enter the controller VPS IP first'; return; }
  $('connMsg').style.color='var(--dim)'; $('connMsg').textContent='downloading all-boxes launcher…';
  window.location=`/api/connection/multiscript?os=${os}&ip=${ip}&port=${CONN.port||8765}&user=${encodeURIComponent(CONN.user||'')}`;
}
function openProxies(){ $('proxScrim').classList.add('open'); loadProxies(); loadWebshareHint(); wsRefreshPlans(); }
function closeProxies(e){ if(e&&e.target!==$('proxScrim'))return; $('proxScrim').classList.remove('open'); }
async function loadProxies(){
  $('proxMsg').textContent='';
  const d=await api('/api/proxies');
  PROXROWS=d.proxies||[];
  if(d.pool && $('bulkList') && !$('bulkList').value.trim()) $('bulkList').value=d.pool;   // prefill the remembered pool
  renderProxyList();
  renderBulkTargets();
  loadFixer();
  loadRank();
}
// --- live proxy fixer ---
function _ago(t){ if(!t) return 'never'; const s=Math.max(0,Math.floor(Date.now()/1000-t)); return s<90?'just now':s<5400?Math.round(s/60)+' min ago':Math.round(s/3600)+' h ago'; }
function renderFixer(d){
  if(!$('fixerOn')) return;
  $('fixerOn').checked=!!d.enabled;
  if($('fixerMix')) $('fixerMix').checked=!!d.mix_plans;
  $('fixerBadge').textContent=d.enabled?(d.running_now?'● checking…':'● on'):'off';
  $('fixerBadge').style.color=d.enabled?'var(--acc)':'var(--dim)';
  const l=d.last||{};
  let info=`${d.mix_plans?('Plans: every active plan as one pool'+(d.plan_id?' (main #'+d.plan_id+')':'')):('Plan: '+(d.plan_id?('#'+d.plan_id+(d.plan_pinned?' (pinned)':' (auto-picked)')):'auto — chosen on the first check'))} · full check every ${d.sweep_min} min · console watch every ${d.scan_min} min · ${d.restart?'restarts a bot after fixing it':'does NOT restart bots'}`;
  if(d.enabled&&d.next_sweep_in_s!=null) info+=`<br>Next scheduled check in ~${Math.max(1,Math.round(d.next_sweep_in_s/60))} min`;
  if(l.t) info+=`<br>Last check ${_ago(l.t)} (${esc(l.reason||'')}): ${l.listed} proxies listed, ${l.valid} valid, ${(l.dead||[]).length} dead, ${l.fixed_count||0} fixed · ${l.api_calls} API call${l.api_calls===1?'':'s'}`;
  if((l.creds_pending||[]).length) info+=`<br><span class="hint">Waiting, so no bot loses its place (it's still connected, or still working): ${l.creds_pending.map(p=>esc(p.name)+(p.kind==='credentials'?' (login update)':' (new proxy, once it disconnects)')).join(', ')}</span>`;
  if((l.problems||[]).length) info+=`<br><span style="color:var(--warn)">Skipped (unreadable): ${l.problems.map(p=>esc(p.name)).join(', ')}</span>`;
  if(d.last_error) info+=`<br><span style="color:var(--crash)">Last error: ${esc(d.last_error)}</span>`;
  if((d.planned||[]).length) info+=`<br>Planned proxies (put on when it costs the bot nothing): ${d.planned.map(p=>'<b>'+esc(p.name)+'</b> → '+esc(p.proxy)+(p.label?' ('+esc(p.label)+')':'')+' <span class="hint">· '+esc(p.why||'')+'</span>').join(', ')}`;
  info+=(d.planned_history||[]).map(e=>`<br><span class="hint">${_ago(e.t)} planned proxy ${e.error?'✗ '+esc(e.name)+': '+esc(e.error):'on: <b>'+esc(e.name)+'</b> '+esc(e.old||'')+' → '+esc(e.proxy||'')+(e.label?' ('+esc(e.label)+')':'')+(e.restarted?' · restarted':'')}</span>`).join('');
  if(d.planned_error) info+=`<br><span style="color:var(--crash)">Planned proxies: ${esc(d.planned_error)}</span>`;
  $('fixerInfo').innerHTML=info;
  renderPrio(d.prio);
  $('fixerHist').innerHTML=(d.history||[]).slice(0,6).flatMap(h=>(h.fixed||[]).map(f=>`<div><span class="hint">${_ago(h.t)}</span> <b>${esc(f.name)}</b> <span class="hint">${f.kind==='credentials'&&f.new?('🔑 login updated on '+esc(f.new)):(esc(f.old||'')+' → '+esc(f.new||f.error||''))}${f.restarted?' · restarted':''}</span></div>`)).join('')||'<span class="hint">No proxies fixed yet.</span>';
}
function renderPrio(p){
  if(!$('prioOn')||!p) return;
  $('prioOn').checked=!!p.enabled;
  const m=Object.keys(p.managed||{});
  let h=p.enabled?'Every 2b2t bot: priority queue = direct (lower ping), otherwise through a proxy (a free Webshare one if it has none, or if its old one is no longer on the account). Checked every minute and before every start; a bot that is connected is switched only once it disconnects, so it never loses its place.':'Off — bots keep whatever proxy setting they have.';
  if(m.length) h+=`<br>Direct now (proxy kept reserved): ${m.map(esc).join(', ')}`;
  if((p.wait||[]).length) h+=`<br>Waiting: ${p.wait.map(w=>esc(w.name)+' ('+esc(w.why)+')').join(', ')}`;
  if((p.pending||[]).length) h+=`<br><span style="color:var(--warn)">Connected now, so it keeps its place — switched at its next disconnect or start: ${p.pending.map(w=>esc(w.name)+(w.to==='direct'?' (→ direct)':' (→ proxy)')).join(', ')}</span>`;
  if((p.problems||[]).length) h+=`<br><span style="color:var(--crash)">Problems: ${p.problems.map(w=>esc(w.name)+': '+esc(w.error)).join(' · ')}</span>`;
  if(p.last_error) h+=`<br><span style="color:var(--crash)">Last error: ${esc(p.last_error)}</span>`;
  h+=(p.history||[]).slice(0,5).map(e=>`<br>${_ago(e.t)} <b>${esc(e.name)}</b> → ${e.to==='direct'?'direct ⭐':'proxy '+esc(e.proxy||'')}${e.why?' <span class="hint">('+esc(e.why)+')</span>':''}${e.restarted?' · restarted':''}${e.error?' <span style="color:var(--crash)">✗ '+esc(e.error)+'</span>':''}`).join('');
  $('prioInfo').innerHTML=h;
}
async function prioToggle(cb){
  const d=await api('/api/proxyfix','POST',{action:'prio_configure',enabled:cb.checked});
  if(d.error){ cb.checked=!cb.checked; $('fixerMsg').style.color='var(--crash)'; $('fixerMsg').textContent='✗ '+d.error; return; }
  renderFixer(d);
}
async function loadFixer(){ try{ const d=await api('/api/proxyfix','POST',{action:'status'}); if(!d.error) renderFixer(d); else if($('fixerInfo')) $('fixerInfo').textContent=d.error; }catch(e){} }
async function fixerSet(cb,key){
  $('fixerMsg').style.color='var(--dim)'; $('fixerMsg').textContent='saving…';
  const d=await api('/api/proxyfix','POST',{action:'configure',[key]:cb.checked});
  if(d.error){ cb.checked=!cb.checked; $('fixerMsg').style.color='var(--crash)'; $('fixerMsg').textContent='✗ '+d.error; return; }
  $('fixerMsg').textContent='✓ saved'; renderFixer(d);
}
async function fixerToggle(cb){
  $('fixerMsg').style.color='var(--dim)'; $('fixerMsg').textContent=cb.checked?'turning on — first check starts now…':'turning off…';
  const d=await api('/api/proxyfix','POST',{action:'configure',enabled:cb.checked});
  if(d.error){ cb.checked=!cb.checked; $('fixerMsg').style.color='var(--crash)'; $('fixerMsg').textContent='✗ '+d.error; return; }
  $('fixerMsg').textContent=cb.checked?'✓ on':'✓ off'; renderFixer(d);
}
async function fixerRun(btn,dry){
  btn.disabled=true; $('fixerMsg').style.color='var(--dim)'; $('fixerMsg').textContent=dry?'checking (nothing will be changed)…':'checking + fixing…';
  const d=await api('/api/proxyfix','POST',{action:dry?'dryrun':'run'});
  btn.disabled=false;
  if(d.error){ $('fixerMsg').style.color='var(--crash)'; $('fixerMsg').textContent='✗ '+d.error; return; }
  const r=d.result||{}, dead=(r.dead||[]).length, fx=(r.fixed||[]).filter(f=>f.new&&f.kind!=='credentials').length,
        cr=(r.fixed||[]).filter(f=>f.new&&f.kind==='credentials').length, crp=(r.creds_pending||[]).length;
  const logins=cr?(dry?' · would update '+cr+' login'+(cr===1?'':'s'):' · '+cr+' login'+(cr===1?'':'s')+' updated'):'';
  const waits=crp?(' · '+crp+' change'+(crp===1?'':'s')+' waiting so no bot loses its place'):'';
  $('fixerMsg').style.color=(dead||cr)?'var(--warn)':'var(--dim)';
  $('fixerMsg').textContent=(!dead?('✓ all '+r.checked+' proxy bots checked, none dead'):(dry?('⚠ '+dead+' dead — would replace '+fx):('✓ '+dead+' dead, '+fx+' replaced'+((r.no_pool||[]).length?(' · '+r.no_pool.length+' had no free proxy'):''))))+logins+waits;
  renderFixer(d); if(!dry&&(fx||cr)){ loadProxies(); refresh(); }
}
// --- route ping to 2b2t (route_rank) ---
let RANK_POLL=null;
function _ms(v){ return v==null?'—':Math.round(v)+' ms'; }
async function loadRank(){ try{ const d=await api('/api/proxyrank','POST',{action:'status'}); if(!d.error) renderRank(d); else if($('rankInfo')) $('rankInfo').textContent=d.error; }catch(e){} }
function renderRank(d){
  if(!$('rankOn')) return;
  const s=d.settings||{}, p=d.pool||{}, dr=d.direct||{}, lr=d.last_round||{};
  $('rankOn').checked=!!d.enabled;
  $('rankMove').checked=!!d.auto_move; $('rankMove').disabled=!d.enabled;
  $('rankMoveHint').textContent=`(dropped ${s.drop_count||2}× through the same proxy within ${Math.round((s.drop_window_min||180)/60)} h: a new one right after the drop, at most once per ${s.drop_cooldown_min||60} min · or its route keeps failing while it can't connect · never while a player is on it${s.speed_swaps?` · also moves a bot whose route stays ${s.bad_ms||150} ms+ while a free one does under half`:''})`;
  $('rankBadge').textContent=d.enabled?(d.running_now?('● measuring…'):'● on'):'off';
  $('rankBadge').style.color=d.enabled?'var(--acc)':'var(--dim)';
  let info='';
  if(!d.enabled) info='Off — proxies are handed out at random, as before.';
  else {
    info=`Your direct line: <b>${_ms(dr.ms)}</b>${dr.jitter?(' ±'+Math.round(dr.jitter)):''}${dr.state==='failing'?' <span style="color:var(--crash)">(failing)</span>':''}`;
    if(p.median_ms!=null) info+=` · proxies: best ${_ms(p.best_ms)}, typical ${_ms(p.median_ms)}, slowest 10% ${_ms(p.p90_ms)}+`;
    const bf=p.best_free||{}, bfs=Object.keys(bf).map(k=>(k==='isp'?'Static Residential ':'Datacenter ')+_ms(bf[k]));
    if(bfs.length) info+=`<br>Best free proxy right now: ${bfs.join(' · ')}`;
    const c=p.states||{};
    info+=`<br>${p.tracked||0} proxies tracked: ${c.good||0} good`+(c.new?`, ${c.new} still being measured`:'')+(c.unknown?`, ${c.unknown} not measured yet`:'')
      +(c.flaky?`, ${c.flaky} failed a recent check`:'')+(c.failing?`, <span style="color:var(--crash)">${c.failing} failing</span>`:'');
    info+=`<br>Last full check ${_ago(d.last_full)} · last bot check ${_ago(d.last_quick)}`
      +(lr.t?` (${lr.probes} probes, ${lr.failed} failed, ${lr.secs} s${lr.discarded?' — thrown away: this host or 2b2t was down':''})`:'')
      +(d.next_quick_in_s!=null&&!d.running_now?` · next in ~${Math.max(1,Math.round(d.next_quick_in_s/60))} min`:'');
  }
  if(d.last_error) info+=`<br><span style="color:var(--warn)">${esc(d.last_error)}</span>`;
  $('rankInfo').innerHTML=info;
  const bots=d.bots||[];
  $('rankBots').innerHTML=(d.enabled&&bots.length)?(`<span class="h">2b2t bot</span><span class="h">route</span><span class="h ms">ping</span><span class="h"></span>`+bots.map(b=>{
      const route=b.via==='direct'?'direct':(b.plan==='Static Residential'?'proxy · res.':'proxy');
      const ms=b.state==='failing'?'<span style="color:var(--crash)">failing</span>':(b.ms==null?'—':`<span class="rping ${rpClass(b.ms,b.state)}" style="margin:0">${b.state==='flaky'?'⚠ ':''}${Math.round(b.ms)}</span>`);
      return `<span>${esc(b.name)}${b.running?'':' <span class="hint">· stopped</span>'}</span><span class="hint">${route}</span><span class="ms">${ms}</span><span class="hint">${esc(b.note||'')}${(b.last_error&&b.state!=='good')?' · last error: '+esc(b.last_error):''}</span>`;
    }).join('')):'';
  $('rankMoves').innerHTML=(d.moves||[]).slice(0,6).map(m=>`<div><span class="hint">${_ago(m.t)}</span> <b>${esc(m.name)}</b> <span class="hint">${esc(m.old||'')} (${_ms(m.old_ms)}) → ${esc(m.new||'')} (${_ms(m.new_ms)}) · ${m.at==='start'?'before its start':(m.at==='drop'?'right after a drop':'while running')}${m.restarted?' · restarted':''} · ${esc(m.why||'')}${m.error?' <span style="color:var(--crash)">✗ '+esc(m.error)+'</span>':''}</span></div>`).join('');
  if(d.running_now&&!RANK_POLL) RANK_POLL=setTimeout(()=>{ RANK_POLL=null; if($('proxScrim').classList.contains('open')) loadRank(); },3000);
}
async function rankToggle(cb,key){
  $('rankMsg').style.color='var(--dim)';
  $('rankMsg').textContent=key==='enabled'?(cb.checked?'turning on — the first full check starts within a minute…':'turning off…'):'saving…';
  const body={action:'configure'}; body[key]=cb.checked;
  const d=await api('/api/proxyrank','POST',body);
  if(d.error){ cb.checked=!cb.checked; $('rankMsg').style.color='var(--crash)'; $('rankMsg').textContent='✗ '+d.error; return; }
  $('rankMsg').textContent='✓ saved'; renderRank(d);
  if(key==='enabled'&&cb.checked) setTimeout(loadRank,35000);
}
async function rankRun(btn,kind){
  btn.disabled=true; $('rankMsg').style.color='var(--dim)';
  $('rankMsg').textContent=kind==='full'?'checking every proxy (about half a minute)…':'checking…';
  const d=await api('/api/proxyrank','POST',{action:'run',kind});
  btn.disabled=false;
  if(d.error){ $('rankMsg').style.color='var(--crash)'; $('rankMsg').textContent='✗ '+d.error; return; }
  $('rankMsg').textContent=d.started?'✓ started — the numbers update here when it finishes':'a check is already running';
  renderRank(d); setTimeout(loadRank,3000);
}
function renderProxyList(){
  const rows=PROXROWS, box=$('proxList');
  const inp='font-family:var(--mono);font-size:.78rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;padding:.35rem .45rem';
  const found=rows.filter(r=>r.found).length;
  const cnt=$('proxCount'); if(cnt) cnt.textContent=found?('· '+found+' bot'+(found===1?'':'s')):'';
  if(!found){ box.innerHTML='<div class="hint">No instances have a proxy field.</div>'; return; }
  box.innerHTML=rows.map((r,idx)=> r.found ? `
    <div class="scand likely" style="gap:.4rem;flex-wrap:wrap;align-items:center">
      <div class="si" style="flex-basis:100%"><div class="sn">${esc(r.name)}${r.has_auth?` <span title="proxy credentials set${r.user?' ('+esc(r.user)+')':''}">🔒</span>`:''}</div></div>
      <input id="ph${idx}" value="${esc(String(r.host))}" placeholder="host" style="flex:2 1 8rem;${inp}">
      <input id="pp${idx}" value="${esc(String(r.port))}" placeholder="port" style="flex:1 1 4rem;${inp}">
      <input id="pu${idx}" value="${esc(String(r.user||''))}" placeholder="user (optional)" autocomplete="off" style="flex:1.4 1 6rem;${inp}">
      <input id="pw${idx}" type="password" placeholder="${r.has_auth?'password (set — blank keeps)':'password (optional)'}" autocomplete="off" style="flex:1.4 1 6rem;${inp}">
      <button class="go" onclick="saveProxy('${jsq(r.name)}',${idx},this,false)">Save</button>
      <button class="warn" title="Save &amp; restart" onclick="saveProxy('${jsq(r.name)}',${idx},this,true)">⟳</button>
    </div>` :
    `<div class="scand" style="opacity:.5"><div class="si"><div class="sn">${esc(r.name)}</div><div class="sr">${esc(r.reason||'no proxy')}</div></div></div>`
  ).join('');
}
async function saveProxy(name,idx,btn,restart){
  const host=$('ph'+idx).value.trim(), port=parseInt($('pp'+idx).value,10);
  const user=$('pu'+idx).value.trim(), pw=$('pw'+idx).value;
  if(!host||!Number.isInteger(port)){ $('proxMsg').style.color='var(--crash)'; $('proxMsg').textContent='✗ host and numeric port required'; return; }
  const body={host,port};
  if(user) body.user=user;                              // set username
  else if((PROXROWS[idx]||{}).has_auth){ body.user=''; body.password=''; }  // cleared user = drop auth
  if(pw) body.password=pw;                              // blank password = keep existing
  const orig=btn.textContent; btn.disabled=true; btn.innerHTML='<span class="spin"></span>';
  const d=await api(`/api/instances/${encodeURIComponent(name)}/proxy`,'POST',body);
  let extra='';
  if(!d.error&&restart){
    const r=await api(`/api/instances/${encodeURIComponent(name)}/restart`,'POST');
    extra=r.error?(' — restart failed: '+r.error):(' — restarted ('+r.status+')'); refresh();
  }
  btn.disabled=false; btn.textContent=orig;
  $('proxMsg').style.color=d.error?'var(--crash)':'var(--dim)';
  $('proxMsg').textContent=d.error?('✗ '+d.error):('✓ '+name+' → '+host+':'+port+extra);
}
function renderBulkTargets(){
  const found=PROXROWS.filter(r=>r.found);
  BULKSEL=new Set(found.map(r=>r.name));   // default: all proxy-capable selected
  const chips=found.length
    ? found.map(r=>`<div class="chip sel" data-n="${esc(r.name)}" onclick="toggleBulk('${jsq(r.name)}')">${esc(r.name)}</div>`).join('')
    : '<span class="hint">No proxy-capable instances.</span>';
  $('bulkTargets').innerHTML=chips;
  $('wsTargets').innerHTML=chips;          // same selection drives both panels
  updateBulkCount();
}
function syncChip(name){
  const on=BULKSEL.has(name);
  document.querySelectorAll('.chip[data-n="'+CSS.escape(name)+'"]').forEach(c=>c.classList.toggle('sel',on));
}
function toggleBulk(name){
  if(BULKSEL.has(name)) BULKSEL.delete(name); else BULKSEL.add(name);
  syncChip(name); updateBulkCount();
}
function bulkSelectAll(on){
  PROXROWS.filter(r=>r.found).forEach(r=>{
    if(on)BULKSEL.add(r.name); else BULKSEL.delete(r.name); syncChip(r.name);
  });
  updateBulkCount();
}
function updateBulkCount(){
  const t='('+BULKSEL.size+' selected)';
  $('bulkCount').textContent=t; if($('wsCount'))$('wsCount').textContent=t;
}
let WSPLANS=[];
function wsPlanTypeChanged(){
  const v=document.querySelector('input[name=wsplantype]:checked').value;
  $('wsPlanCustomWrap').style.display = v==='custom' ? '' : 'none';
  wsRenderPlanList();
}
function wsSelectedPlanSubtype(){
  return document.querySelector('input[name=wsplantype]:checked').value;
}
/** The active plan of a subtype, preferring the largest when more than one qualifies
    (mirrors the proven pick logic: active status first, then proxy count as the tie-break). */
function wsBestPlan(subtype){
  const active=WSPLANS.filter(p=>p.subtype===subtype && p.status==='active');
  if(!active.length) return null;
  return active.reduce((a,b)=> (b.count||0)>(a.count||0) ? b : a);
}
/** Resolve the plan_id to send with Count/Import, from the Plan type card's current selection. */
function wsResolvePlanId(){
  const v=wsSelectedPlanSubtype();
  if(v==='custom') return $('wsPlanCustomId').value.trim()||null;
  const hit=wsBestPlan(v);
  return hit ? String(hit.id) : null;
}
function wsRenderPlanList(){
  const v=wsSelectedPlanSubtype();
  if(!WSPLANS.length){ $('wsPlanList').innerHTML=''; return; }
  const best = v!=='custom' ? wsBestPlan(v) : null;
  $('wsPlanList').innerHTML = WSPLANS.map(p=>{
    const match = best && p.id===best.id;
    return `<div style="padding:.3rem .5rem;border-radius:6px;border:1px solid var(--line);${match?'background:rgba(90,200,120,.08);border-color:var(--ok,#5ac878)':''}">`
      + `${match?'✓ ':''}<b>${p.label}</b> <span class="hint">(${p.subtype})</span> — id ${p.id} — ${p.count} proxies — ${p.status}`
      + `</div>`;
  }).join('');
}
async function wsRefreshPlans(btn){
  const token=$('wsToken').value.trim();
  if(btn){ btn.disabled=true; }
  $('wsPlanMsg').style.color='var(--dim)'; $('wsPlanMsg').textContent='loading plans…';
  const d=await api('/api/proxies/webshare/plans','POST',{token});
  if(btn){ btn.disabled=false; }
  if(d.error){ $('wsPlanMsg').style.color='var(--crash)'; $('wsPlanMsg').textContent='✗ '+d.error; return; }
  WSPLANS=d.plans||[];
  $('wsPlanMsg').style.color='var(--dim)';
  $('wsPlanMsg').textContent = WSPLANS.length ? `✓ ${WSPLANS.length} plan(s) found` : 'no plans found';
  wsRenderPlanList();
}
const WS_PLAN_TYPE_LABELS={isp:'Static Residential', default:'Datacenter'};
async function webshareCount(btn){
  const token=$('wsToken').value.trim();
  const plan_id=wsResolvePlanId();
  if(wsSelectedPlanSubtype()!=='custom' && !plan_id){
    $('wsMsg').style.color='var(--crash)';
    $('wsMsg').textContent='✗ no '+(WS_PLAN_TYPE_LABELS[wsSelectedPlanSubtype()]||wsSelectedPlanSubtype())+' plan found — click "Refresh plans" above';
    return;
  }
  $('wsMsg').style.color='var(--dim)'; $('wsMsg').textContent='checking…'; btn.disabled=true;
  const d=await api('/api/proxies/webshare','POST',{token,count_only:true, plan_id,
    valid_only:$('wsValid').checked, countries:$('wsCountries').value.trim()});
  btn.disabled=false;
  if(d.error){ $('wsMsg').style.color='var(--crash)'; $('wsMsg').textContent='✗ '+d.error; return; }
  $('wsMsg').style.color='var(--dim)';
  $('wsMsg').textContent=`✓ ${d.count} proxies`+(d.countries&&d.countries.length?` (${d.countries.join(', ')})`:'');
}
async function webshareImport(btn){
  const targets=[...BULKSEL];
  if(!targets.length){ $('wsMsg').style.color='var(--crash)'; $('wsMsg').textContent='select at least one target'; return; }
  const plan_id=wsResolvePlanId();
  if(wsSelectedPlanSubtype()!=='custom' && !plan_id){
    $('wsMsg').style.color='var(--crash)';
    $('wsMsg').textContent='✗ no '+(WS_PLAN_TYPE_LABELS[wsSelectedPlanSubtype()]||wsSelectedPlanSubtype())+' plan found — click "Refresh plans" above';
    return;
  }
  const body={ targets, token:$('wsToken').value.trim(), plan_id,
    auth:document.querySelector('input[name=wsauth]:checked').value,
    mode:document.querySelector('input[name=wsmode]:checked').value,
    valid_only:$('wsValid').checked, countries:$('wsCountries').value.trim(),
    save_token:$('wsSave').checked, restart:$('wsRestart').checked };
  btn.disabled=true; $('wsMsg').style.color='var(--dim)';
  $('wsMsg').textContent=body.restart?'importing + restarting…':'importing…';
  const d=await api('/api/proxies/webshare','POST',body);
  btn.disabled=false;
  if(d.error){ $('wsMsg').style.color='var(--crash)'; $('wsMsg').textContent='✗ '+d.error; return; }
  const ok=d.assigned.filter(r=>r.ok).length, fail=d.assigned.length-ok;
  $('wsMsg').style.color=fail?'var(--warn)':'var(--dim)';
  $('wsMsg').textContent=`✓ fetched ${d.fetched}, assigned ${ok}`+(fail?` · ${fail} failed`:'')
    +(d.saved_token?' · token saved':'')+(body.restart?' · restarted':'');
  if(d.saved_token){ $('wsToken').value=''; loadWebshareHint(true); }
  loadProxies(); if(body.restart)refresh();
}
async function loadWebshareHint(saved){
  if(saved===undefined){ try{ const s=await api('/api/settings'); saved=s.webshare_saved; }catch(e){ return; } }
  $('wsTokHint').textContent=saved?'a token is saved — leave blank to reuse it':'';
  if(saved)$('wsToken').placeholder='(saved token — blank to reuse)';
}
async function applyBulkProxies(btn){
  const targets=[...BULKSEL];
  const proxies=$('bulkList').value.split('\n').map(s=>s.trim()).filter(Boolean);
  $('bulkMsg').style.color='var(--crash)';
  if(!targets.length){ $('bulkMsg').textContent='select at least one target'; return; }
  if(!proxies.length){ $('bulkMsg').textContent='paste at least one host:port'; return; }
  const mode=document.querySelector('input[name=bulkmode]:checked').value;
  const restart=$('bulkRestart').checked;
  btn.disabled=true; $('bulkMsg').style.color='var(--dim)'; $('bulkMsg').textContent=restart?'applying + restarting…':'applying…';
  const d=await api('/api/proxies/bulk','POST',{targets,proxies,mode,restart,save_pool:true});
  btn.disabled=false;
  if(d.error){ $('bulkMsg').style.color='var(--crash)'; $('bulkMsg').textContent='✗ '+d.error; return; }
  const ok=d.results.filter(r=>r.ok).length, fail=d.results.length-ok;
  $('bulkMsg').style.color=fail?'var(--warn)':'var(--dim)';
  $('bulkMsg').textContent=`✓ ${ok} updated`+(fail?` · ${fail} failed`:'')+(restart?' · restarted':'');
  loadProxies(); if(restart)refresh();
}
// one-click: give every selected bot a fresh, globally-unique IP from the pool
async function randomizeUnique(btn){
  const targets=[...BULKSEL];
  const proxies=$('bulkList').value.split('\n').map(s=>s.trim()).filter(Boolean);
  $('bulkMsg').style.color='var(--crash)';
  if(!targets.length){ $('bulkMsg').textContent='select at least one target'; return; }
  if(!proxies.length){ $('bulkMsg').textContent='paste a proxy pool (one host:port per line) first'; return; }
  const restart=$('bulkRestart').checked;
  btn.disabled=true; $('bulkMsg').style.color='var(--dim)';
  $('bulkMsg').textContent=restart?'assigning unique IPs + restarting…':'assigning unique IPs…';
  const d=await api('/api/proxies/bulk','POST',{targets,proxies,mode:'random_unique',restart,save_pool:true});
  btn.disabled=false;
  if(d.error){ $('bulkMsg').style.color='var(--crash)'; $('bulkMsg').textContent='✗ '+d.error; return; }
  const ok=d.results.filter(r=>r.ok).length, fail=d.results.length-ok;
  $('bulkMsg').style.color=fail?'var(--warn)':'var(--dim)';
  $('bulkMsg').textContent=`🎲 ${ok} bot${ok===1?'':'s'} got a unique IP`+(fail?` · ${fail} skipped (pool exhausted)`:'')+(restart?' · restarted':'');
  loadProxies(); if(restart)refresh();
}

// --- proxy health / auto-fix ---
let HEALTH=[];
async function scanHealth(btn){
  if(btn)btn.disabled=true;
  $('healthMsg').style.color='var(--dim)'; $('healthMsg').textContent='scanning consoles…';
  const d=await api('/api/proxies/health','POST',{});
  if(btn)btn.disabled=false;
  if(d.error){ $('healthMsg').style.color='var(--crash)'; $('healthMsg').textContent='✗ '+d.error; return null; }
  HEALTH=d.results||[]; renderHealth();
  const n=(d.errored||[]).length;
  $('healthMsg').style.color=n?'var(--warn)':'var(--dim)';
  $('healthMsg').textContent=n?('⚠ '+n+' bot'+(n>1?'s':'')+' with proxy errors'):'✓ no proxy errors detected';
  return d.errored||[];
}
function renderHealth(){
  const box=$('healthList');
  if(!HEALTH.length){ box.innerHTML='<span class="hint">No proxy-using bots, or not scanned yet.</span>'; return; }
  box.innerHTML=HEALTH.map(r=>{
    const tag=r.errored?'<span style="color:var(--crash)">● errored</span>'
      :(r.running?'<span style="color:#57b65a">● ok</span>':'<span class="hint">○ stopped</span>');
    const ev=r.errored?`<div class="hint" style="margin-left:1.1rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(r.evidence)}">${esc(r.evidence)}</div>`:'';
    return `<div><span style="display:inline-block;min-width:10rem">${esc(r.name)}</span> <span class="hint">${esc(String(r.host)+':'+r.port)}</span> ${tag}${r.errored?' <span class="hint">('+r.hits+')</span>':''}${ev}</div>`;
  }).join('');
}
async function autoFix(btn){
  const scope=document.querySelector('input[name=fixscope]:checked').value;
  const mode=document.querySelector('input[name=fixmode]:checked').value;
  let targets;
  if(scope==='errored'){
    const er=await scanHealth(null);
    if(er===null)return;
    if(!er.length){ $('healthMsg').style.color='var(--dim)'; $('healthMsg').textContent='✓ nothing to fix — no errored bots'; return; }
    targets=['errored'];
  } else if(scope==='all'){ targets=['all']; }
  else { targets=[...BULKSEL]; if(!targets.length){ $('healthMsg').style.color='var(--crash)'; $('healthMsg').textContent='select target bots first (chips below)'; return; } }
  btn.disabled=true; $('healthMsg').style.color='var(--dim)';
  $('healthMsg').textContent='re-importing from Webshare + reassigning + restarting…';
  const body={ targets, token:$('wsToken').value.trim(),
    auth:document.querySelector('input[name=wsauth]:checked').value,
    mode, valid_only:true, save_token:$('wsSave').checked, restart:true };
  const d=await api('/api/proxies/webshare','POST',body);
  btn.disabled=false;
  if(d.error){ $('healthMsg').style.color='var(--crash)'; $('healthMsg').textContent='✗ '+d.error; return; }
  const ok=d.assigned.filter(r=>r.ok).length, fail=d.assigned.length-ok;
  $('healthMsg').style.color=fail?'var(--warn)':'var(--dim)';
  $('healthMsg').textContent='✓ fetched '+d.fetched+', reassigned '+ok+(fail?(' · '+fail+' failed'):'')+' · restarted';
  loadProxies(); refresh(); setTimeout(()=>scanHealth(null),2000);
}
async function bulkSelectErrored(btn){
  const er=await scanHealth(null);
  if(er===null)return;
  BULKSEL=new Set(er);
  PROXROWS.filter(r=>r.found).forEach(r=>syncChip(r.name));
  updateBulkCount();
  $('bulkMsg').style.color='var(--dim)';
  $('bulkMsg').textContent=er.length?('selected '+er.length+' errored bot'+(er.length>1?'s':'')):'no errored bots';
}

let depSrc='aquarius', depTimer=null;
// Mirror of the server's sanitize_name(): make a Linux-safe folder/instance name.
function lxSafe(s){ return (s||'').trim().replace(/[^A-Za-z0-9._-]+/g,'-').replace(/-{2,}/g,'-').replace(/^[-._]+|[-._]+$/g,''); }
function openDeploy(){
  depSrc='aquarius';
  document.querySelectorAll('#depSrc .chip').forEach(c=>c.classList.toggle('sel',c.dataset.s==='aquarius'));
  $('depRepoWrap').style.display='none';
  ['dep_name','dep_repo','dep_mem','dep_cpu'].forEach(id=>$(id).value='');
  $('dep_path').textContent='';
  $('depLog').style.display='none'; $('depLog').textContent='';
  $('depMsg').textContent=''; $('depBtn').disabled=false;
  $('deployScrim').classList.add('open'); setTimeout(()=>$('dep_name').focus(),50);
}
function closeDeploy(e){ if(e&&e.target!==$('deployScrim'))return; if(depTimer){clearInterval(depTimer);depTimer=null;} $('deployScrim').classList.remove('open'); }
function pickSrc(s,el){ depSrc=s; document.querySelectorAll('#depSrc .chip').forEach(c=>c.classList.toggle('sel',c.dataset.s===s)); $('depRepoWrap').style.display=s==='custom'?'':'none'; }
function depPreview(){
  const base=((SETTINGS&&SETTINGS.base_dir)||'').replace(/[\/\\]+$/,''), n=lxSafe($('dep_name').value);
  $('dep_path').textContent = n ? ('Installs to: '+(base?base+'/':'')+n) : '';
}
async function startDeploy(){
  const name=lxSafe($('dep_name').value);
  if(!name){ $('depMsg').style.color='var(--crash)'; $('depMsg').textContent='enter a name (letters & digits)'; return; }
  const body={name,source:depSrc,owner_repo:$('dep_repo').value.trim(),
              limits:{memory:$('dep_mem').value.trim(),cpu:$('dep_cpu').value.trim()},
              autostart:$('dep_autostart').checked};
  $('depMsg').style.color='var(--dim)'; $('depMsg').textContent='starting…'; $('depBtn').disabled=true;
  const d=await api('/api/deploy','POST',body);
  if(d.error){ $('depMsg').style.color='var(--crash)'; $('depMsg').textContent='✗ '+d.error; $('depBtn').disabled=false; return; }
  $('depLog').style.display=''; $('depMsg').textContent='adding…';
  if(depTimer)clearInterval(depTimer);
  depTimer=setInterval(pollDeploy,700); pollDeploy();
}
async function pollDeploy(){
  const j=await api('/api/deploy/job');
  $('depLog').textContent=j.output||'…';
  $('depLog').scrollTop=$('depLog').scrollHeight;
  if(j.status==='done'||j.status==='error'){
    clearInterval(depTimer); depTimer=null; $('depBtn').disabled=false;
    $('depMsg').style.color=j.status==='done'?'var(--dim)':'var(--crash)';
    $('depMsg').textContent=j.status==='done'?'✓ bot added — start it from the dashboard':'✗ could not add bot';
    refresh();
  }
}
/* ---- migrate ZenithProxy -> AquariusProxy (owner) ---- */
let migName=null, migTimer=null;
function openMigrate(name){
  migName=name; $('migName').textContent=name;
  $('migLog').style.display='none'; $('migLog').textContent='';
  $('migMsg').textContent=''; $('migBtn').disabled=false; $('migBtn').style.display='';
  $('migRollBtn').style.display='none';
  $('migrateScrim').classList.add('open');
}
function closeMigrate(e){ if(e&&e.target!==$('migrateScrim'))return; if(migTimer){clearInterval(migTimer);migTimer=null;} $('migrateScrim').classList.remove('open'); }
async function startMigrate(){
  if(!migName)return;
  $('migMsg').style.color='var(--dim)'; $('migMsg').textContent='starting…'; $('migBtn').disabled=true; $('migRollBtn').style.display='none';
  const d=await api('/api/instances/'+encodeURIComponent(migName)+'/migrate','POST',{});
  if(d.error){ $('migMsg').style.color='var(--crash)'; $('migMsg').textContent='✗ '+d.error; $('migBtn').disabled=false; return; }
  $('migLog').style.display=''; $('migMsg').textContent='migrating…';
  if(migTimer)clearInterval(migTimer); migTimer=setInterval(pollMigrate,700); pollMigrate();
}
async function rollbackMigrate(){
  if(!migName)return; if(!confirm('Roll back '+migName+' to ZenithProxy from the latest backup?'))return;
  $('migMsg').style.color='var(--dim)'; $('migMsg').textContent='rolling back…'; $('migRollBtn').disabled=true; $('migBtn').disabled=true;
  const d=await api('/api/instances/'+encodeURIComponent(migName)+'/migrate/rollback','POST',{});
  if(d.error){ $('migMsg').style.color='var(--crash)'; $('migMsg').textContent='✗ '+d.error; $('migRollBtn').disabled=false; return; }
  $('migLog').style.display=''; $('migMsg').textContent='rolling back…';
  if(migTimer)clearInterval(migTimer); migTimer=setInterval(pollMigrate,700); pollMigrate();
}
async function pollMigrate(){
  const j=await api('/api/migrate/job');
  $('migLog').textContent=j.output||'…';
  $('migLog').scrollTop=$('migLog').scrollHeight;
  if(j.status==='done'||j.status==='error'){
    clearInterval(migTimer); migTimer=null; $('migBtn').disabled=false; $('migRollBtn').disabled=false;
    $('migMsg').style.color=j.status==='done'?'var(--dim)':'var(--crash)';
    $('migMsg').textContent=j.status==='done'?'✓ done — watch the bot console':'✗ failed — see the log';
    $('migBtn').style.display='none'; $('migRollBtn').style.display='';   // offer rollback after any run
    refresh();
  }
}
/* ---- Add Plugin (owner) ---- */
let pluginTimer=null;
function openAddPlugin(){
  if(!CUR)return;
  $('pluginBotName').textContent=CUR;
  $('pluginUrl').value='';
  $('pluginLog').style.display='none'; $('pluginLog').textContent='';
  $('pluginMsg').textContent=''; $('pluginBtn').disabled=false;
  $('pluginScrim').classList.add('open'); setTimeout(()=>$('pluginUrl').focus(),50);
}
function closeAddPlugin(e){ if(e&&e.target!==$('pluginScrim'))return; if(pluginTimer){clearInterval(pluginTimer);pluginTimer=null;} $('pluginScrim').classList.remove('open'); }
async function startAddPlugin(){
  if(!CUR)return;
  const url=$('pluginUrl').value.trim();
  if(!url){ $('pluginMsg').style.color='var(--crash)'; $('pluginMsg').textContent='paste a link first'; return; }
  $('pluginMsg').style.color='var(--dim)'; $('pluginMsg').textContent='starting…'; $('pluginBtn').disabled=true;
  const d=await api('/api/instances/'+encodeURIComponent(CUR)+'/plugins/install','POST',{url});
  if(d.error){ $('pluginMsg').style.color='var(--crash)'; $('pluginMsg').textContent='✗ '+d.error; $('pluginBtn').disabled=false; return; }
  $('pluginLog').style.display=''; $('pluginMsg').textContent='sending to the bot…';
  if(pluginTimer)clearInterval(pluginTimer); pluginTimer=setInterval(pollAddPlugin,700); pollAddPlugin();
}
async function pollAddPlugin(){
  if(!CUR)return;
  const j=await api('/api/instances/'+encodeURIComponent(CUR)+'/plugins/install/job');
  $('pluginLog').textContent=j.output||'…';
  $('pluginLog').scrollTop=$('pluginLog').scrollHeight;
  if(j.status==='done'||j.status==='error'){
    clearInterval(pluginTimer); pluginTimer=null; $('pluginBtn').disabled=false;
    const restarted=(j.output||'').includes('✓ restarted');
    $('pluginMsg').style.color=(j.status==='error')?'var(--crash)':(restarted?'var(--dim)':'var(--warn)');
    $('pluginMsg').textContent=j.status==='error'?'✗ install failed — see the log above'
      :(restarted?'✓ plugin installed, bot restarted':'⚠ see the log above — may need a manual restart');
    if(restarted){ setTimeout(loadLogs,600); refresh(); }
  }
}
let FBCWD=null, FBPARENT=null, FBEDIT=null;
function openFiles(){ $('filesScrim').classList.add('open'); fbBack(); fbNav(''); }
function closeFiles(e){ if(e&&e.target!==$('filesScrim'))return; $('filesScrim').classList.remove('open'); }
function fbBack(){ $('fbEdit').style.display='none'; $('fbBrowse').style.display=''; }
async function fbNav(path){
  $('fbMsg').style.color='var(--dim)'; $('fbMsg').textContent='';
  const d=await api('/api/files?path='+encodeURIComponent(path||''));
  if(d.error){ $('fbMsg').style.color='var(--crash)'; $('fbMsg').textContent='✗ '+d.error; return; }
  FBCWD=d.path; FBPARENT=d.parent; fbRender(d);
}
function fbReload(){ fbNav(FBCWD||''); }
function fbGotoRoot(){ fbNav($('fbRoot').value); }
function fbUp(){ if(FBPARENT) fbNav(FBPARENT); }
function fbRender(d){
  const sel=$('fbRoot');
  sel.innerHTML=(d.roots||[]).map(r=>`<option value="${esc(r)}">${esc(r)}</option>`).join('');
  const cont=(d.roots||[]).filter(r=>d.path===r||d.path.startsWith(r)).sort((a,b)=>b.length-a.length)[0];
  if(cont) sel.value=cont;
  $('fbPath').textContent=d.path;
  if(!d.entries.length){ $('fbList').innerHTML='<div class="hint">empty folder</div>'; return; }
  // cross-box "send to another box" is only meaningful in controller mode (boxes registered)
  const xbox=typeof window.ABM_CURRENT_NODE!=='undefined';
  $('fbList').innerHTML=d.entries.map(e=>{
    const open=e.type==='dir'?`fbNav('${jsq(e.path)}')`:`fbOpen('${jsq(e.path)}')`;
    return `<div class="frow2">
      <span class="ficon">${e.type==='dir'?'📁':'📄'}</span>
      <span class="fn" onclick="${open}">${esc(e.name)}</span>
      <span class="fmeta">${e.type==='dir'?'':fmtBytes(e.size)}</span>
      <button title="${e.type==='dir'?'download as .zip':'download'}" onclick="fbDownload('${jsq(e.path)}')">⬇</button>
      ${xbox?`<button title="send to another box" onclick="fbSendToBox('${jsq(e.path)}','${jsq(e.name)}')">↗</button>`:''}
      <button title="rename" onclick="fbRename('${jsq(e.path)}','${jsq(e.name)}')">✎</button>
      <button class="danger" title="delete" onclick="fbDelete('${jsq(e.path)}',${e.type==='dir'})">🗑</button>
    </div>`;
  }).join('');
}
async function fbOpen(path){
  $('fbMsg').textContent='opening…';
  const d=await api('/api/files/read?path='+encodeURIComponent(path));
  if(d.error){ $('fbMsg').style.color='var(--crash)'; $('fbMsg').textContent='✗ '+d.error; return; }
  FBEDIT=d.path; $('fbEditPath').textContent=d.path; $('fbContent').value=d.content;
  $('fbEditMsg').style.color='var(--dim)'; $('fbEditMsg').textContent=fmtBytes(d.size);
  $('fbBrowse').style.display='none'; $('fbEdit').style.display='';
}
async function fbSave(){
  $('fbEditMsg').style.color='var(--dim)'; $('fbEditMsg').textContent='saving…';
  const d=await api('/api/files/write','POST',{path:FBEDIT,content:$('fbContent').value});
  $('fbEditMsg').style.color=d.error?'var(--crash)':'var(--dim)';
  $('fbEditMsg').textContent=d.error?('✗ '+d.error):('✓ saved '+fmtBytes(d.size));
}
async function fbMkdir(){
  const name=prompt('New folder name:'); if(!name)return;
  const d=await api('/api/files/mkdir','POST',{dir:FBCWD,name});
  if(d.error){ $('fbMsg').style.color='var(--crash)'; $('fbMsg').textContent='✗ '+d.error; return; }
  fbReload();
}
async function fbNewFile(){
  const name=prompt('New file name:'); if(!name)return;
  const d=await api('/api/files/newfile','POST',{dir:FBCWD,name});
  if(d.error){ $('fbMsg').style.color='var(--crash)'; $('fbMsg').textContent='✗ '+d.error; return; }
  fbOpen(d.path);
}
async function fbRename(path,cur){
  const name=prompt('Rename to:',cur); if(!name||name===cur)return;
  const d=await api('/api/files/rename','POST',{path,name});
  if(d.error){ $('fbMsg').style.color='var(--crash)'; $('fbMsg').textContent='✗ '+d.error; return; }
  fbReload();
}
async function fbDelete(path,isdir){
  if(!confirm('Delete '+(isdir?'folder + contents':'file')+'?\n'+path))return;
  const d=await api('/api/files/delete','POST',{path,recursive:isdir});
  if(d.error){ $('fbMsg').style.color='var(--crash)'; $('fbMsg').textContent='✗ '+d.error; return; }
  fbReload();
}
function fbPickUpload(isDir){ $(isDir?'fbUpDir':'fbUpFiles').click(); }
async function fbUpload(fileList){
  const files=[...(fileList||[])]; if(!files.length)return;
  if(!FBCWD){ $('fbMsg').style.color='var(--crash)'; $('fbMsg').textContent='✗ pick a folder first'; return; }
  let ok=0, fail=0, lastErr='';
  for(let i=0;i<files.length;i++){
    const f=files[i], rel=f.webkitRelativePath||f.name;
    $('fbMsg').style.color='var(--dim)';
    $('fbMsg').textContent=`uploading ${i+1}/${files.length}: ${rel} …`;
    try{
      const r=await fetch('/api/files/upload?dir='+encodeURIComponent(FBCWD)+'&name='+encodeURIComponent(rel),{method:'POST',body:f});
      const d=await r.json().catch(()=>({error:'bad response ('+r.status+')'}));
      if(d&&d.error){ fail++; lastErr=d.error; } else { ok++; }
    }catch(e){ fail++; lastErr=String(e); }
  }
  $('fbMsg').style.color=fail?'var(--crash)':'var(--dim)';
  $('fbMsg').textContent='✓ uploaded '+ok+' file(s)'+(fail?(' · ✗ '+fail+' failed ('+lastErr+')'):'');
  fbReload();
}
function fbDownload(path){
  // GET with the session cookie; Content-Disposition makes the browser save it
  // (a folder comes back as a .zip). Works for remote boxes via the reverse proxy.
  const a=document.createElement('a');
  a.href='/api/files/download?path='+encodeURIComponent(path);
  a.rel='noopener'; document.body.appendChild(a); a.click(); a.remove();
}
async function fbSendToBox(path,name){
  // copy this file/folder to another box via the controller (scp over SSH).
  const cur=(typeof window.ABM_CURRENT_NODE!=='undefined')?(window.ABM_CURRENT_NODE||''):'';
  let boxes=[{id:'',label:'this box (controller)'}];
  try{ const d=await api('/api/nodes'); (d.nodes||[]).forEach(n=>boxes.push({id:n.name,label:n.label||n.name})); }catch(e){}
  const dests=boxes.filter(b=>b.id!==cur);
  if(!dests.length){ alert('No other boxes are registered to send to.'); return; }
  const pick=prompt('Send "'+name+'" to which box?\n\n'+dests.map((b,i)=>(i+1)+') '+b.label).join('\n')+'\n\nEnter a number:');
  if(!pick)return;
  const idx=parseInt(pick,10)-1;
  if(isNaN(idx)||idx<0||idx>=dests.length){ alert('Invalid choice.'); return; }
  const dst=dests[idx];
  let def='';
  try{ const r=await api('/api/box/roots?box='+encodeURIComponent(dst.id)); def=(r.roots&&r.roots[0])||''; }catch(e){}
  const dstdir=prompt('Destination folder on '+dst.label+':',def);
  if(!dstdir)return;
  $('fbMsg').style.color='var(--dim)'; $('fbMsg').textContent='transferring "'+name+'" → '+dst.label+' … (this can take a moment)';
  const res=await api('/api/transfer','POST',{src_box:cur,src_path:path,dst_box:dst.id,dst_dir:dstdir});
  $('fbMsg').style.color=res.error?'var(--crash)':'var(--dim)';
  $('fbMsg').textContent=res.error?('✗ '+res.error):('✓ sent to '+dst.label+(res.via?(' ('+res.via+')'):''));
}
function openSettings(){
  $('settingsScrim').classList.add('open');
  setTab('ap');
  renderPresets();
}
function closeSettings(e){
  if(e&&e.target!==$('settingsScrim'))return;
  $('settingsScrim').classList.remove('open');
  if(sysTimer){clearInterval(sysTimer);sysTimer=null;}
  applyTheme(SETTINGS); renderSidebar(); // revert any unsaved live preview
}
function setTab(t){
  $('stApBtn').classList.toggle('active',t==='ap');
  $('stPreBtn').classList.toggle('active',t==='pre');
  $('stMonBtn').classList.toggle('active',t==='mon');
  $('stNotBtn').classList.toggle('active',t==='not');
  $('stSysBtn').classList.toggle('active',t==='sys');
  $('stAp').style.display=t==='ap'?'':'none';
  $('stPre').style.display=t==='pre'?'':'none';
  $('stMon').style.display=t==='mon'?'':'none';
  $('stNot').style.display=t==='not'?'':'none';
  $('stSys').style.display=t==='sys'?'':'none';
  if(sysTimer){clearInterval(sysTimer);sysTimer=null;}
  if(t==='pre'){renderPresetEditor();}
  if(t==='mon'){renderThresholds();}
  if(t==='not'){renderNotifications();}
  if(t==='sys'){loadSysInfo();loadSysJob();renderSysToggle();sysTimer=setInterval(()=>{loadSysInfo();loadSysJob();},4000);}
}
function presetRow(label,command){
  const row=document.createElement('div'); row.style.cssText='display:flex;gap:.4rem;align-items:center';
  const l=document.createElement('input'); l.className='pl'; l.placeholder='Label'; l.value=label||''; l.style.flex='1';
  const c=document.createElement('input'); c.className='pc'; c.placeholder='command'; c.value=command||''; c.style.cssText='flex:2;font-family:var(--mono)';
  const rm=document.createElement('button'); rm.className='danger'; rm.textContent='✕'; rm.style.width='auto'; rm.onclick=()=>row.remove();
  row.appendChild(l); row.appendChild(c); row.appendChild(rm);
  return row;
}
function renderPresetEditor(){
  const presets=(SETTINGS&&SETTINGS.console_presets)||[];
  const box=$('preList'); box.innerHTML='';
  (presets.length?presets:[{label:'',command:''}]).forEach(p=>box.appendChild(presetRow(p.label,p.command)));
  $('preMsg').textContent='';
}
function addPreset(){ $('preList').appendChild(presetRow('','')); }
async function savePresets(){
  const presets=[...$('preList').children].map(r=>({
    label:r.querySelector('.pl').value.trim(), command:r.querySelector('.pc').value.trim()
  })).filter(p=>p.label&&p.command);
  $('preMsg').style.color='var(--dim)'; $('preMsg').textContent='saving…';
  const d=await api('/api/settings','POST',{console_presets:presets});
  if(d.error){ $('preMsg').style.color='var(--crash)'; $('preMsg').textContent='✗ '+d.error; return; }
  SETTINGS=d.settings; renderPresetBar();
  $('preMsg').style.color='var(--dim)'; $('preMsg').textContent='✓ saved ('+presets.length+')';
}
let SELPRESET=null, SELACCENT='', SELBG='', SELBGDIM=0.6, SELDENSITY='', SELFONT='aquarius';
let SELFAMILY='graphite', SELCSTYLE='feed';
const ACCENT_SWATCHES=['#3ddc97','#5cc8ff','#ff7a45','#b388ff','#ff6f9c','#e8b53a','#39b8d6','#5fd17a','#ff5d5d','#e6e6e6'];
const THEME_FAMILIES=[
  {id:'graphite',name:'Graphite',desc:'The dashboard as it is today — left sidebar, dense cards, existing Control Surface styles.',tabs:false},
  {id:'client',  name:'Client',  desc:'Top tab bar, softer console formatting, a themed box switcher when you manage more than one box.',tabs:true},
];
function renderThemeCards(){
  $('themecards').innerHTML=THEME_FAMILIES.map(f=>`
    <div class="themecard ${f.id===SELFAMILY?'sel':''}" data-f="${f.id}" onclick="pickThemeFamily('${f.id}')">
      <div class="thumb${f.tabs?' tabs-thumb':''}">${f.tabs
        ?'<div class="top"><i></i><i></i><i></i></div><div class="rows"><i style="width:70%"></i><i style="width:55%"></i></div>'
        :'<div class="side"><i></i><i></i><i></i></div><div class="rows"><i></i><i style="width:80%"></i><i style="width:65%"></i></div>'}</div>
      <div class="thc-head"><span class="thc-name">${esc(f.name)}</span><span class="thc-radio"></span></div>
      <div class="thc-desc">${esc(f.desc)}</div>
    </div>`).join('');
}
function pickThemeFamily(id){
  SELFAMILY=id;
  renderThemeCards();
  $('graphitePanel').style.display=id==='graphite'?'':'none';
  $('clientPanel').style.display=id==='client'?'':'none';
}
const CONSOLE_STYLES=[
  {id:'threaded',name:'Threaded Log',desc:'Closest to a terminal — a color rule and a small tag per line.'},
  {id:'feed',    name:'Message Feed',desc:'Discord-like grouping: sender + time once per run of messages.'},
  {id:'deck',    name:'Status Deck', desc:'Severity lanes with aligned columns.'},
];
const CSTYLE_PREVIEW={
  threaded:'<div class="a-row" data-k="sys"><span class="t">09:14</span><span class="tag">sys</span><span class="m">Connected as duskwalker</span></div><div class="a-row" data-k="chat"><span class="t">09:16</span><span class="tag">chat</span><span class="m"><b class="u1">Kestrel_9</b>: anyone got spare pearls</span></div>',
  feed:'<div class="b-group"><div class="b-glyph sys">S</div><div class="b-body"><div class="b-head"><span class="b-name sys">System</span><span class="b-time">09:14</span></div><div class="b-line">Connected as duskwalker</div></div></div><div class="b-group"><div class="b-glyph chat">K</div><div class="b-body"><div class="b-head"><span class="b-name u1">Kestrel_9</span><span class="b-time">09:16</span></div><div class="b-line">anyone got spare pearls</div></div></div>',
  deck:'<div class="c-row" data-k="sys"><span class="sq"></span><span class="t">09:14</span><span class="lbl">sys</span><span class="m">Connected as duskwalker</span></div><div class="c-row" data-k="chat"><span class="sq"></span><span class="t">09:16</span><span class="lbl">chat</span><span class="m"><b class="u1">Kestrel_9</b>: anyone got spare pearls</span></div>',
};
function renderClientStyleCards(){
  const el=$('clientStyleCards'); if(!el)return;
  el.innerHTML=CONSOLE_STYLES.map(s=>`
    <div class="stylecard ${s.id===SELCSTYLE?'sel':''}" data-s="${s.id}" onclick="pickConsoleStyle('${s.id}')">
      <div class="sc-head"><span class="sc-name">${esc(s.name)}</span><span class="sc-radio"></span></div>
      <div style="font-size:.72rem;color:var(--dim)">${esc(s.desc)}</div>
      <div class="sc-preview">${CSTYLE_PREVIEW[s.id]}</div>
    </div>`).join('');
}
function pickConsoleStyle(id){ SELCSTYLE=id; renderClientStyleCards(); }
function renderPresets(){
  const t=SETTINGS.theme;
  SELPRESET=t.preset; SELACCENT=t.accent||''; SELBG=t.bg_image||'';
  SELBGDIM=(t.bg_dim==null?0.6:t.bg_dim); SELDENSITY=t.density||'';
  SELFONT=t.font||'aquarius';
  const fonts=SETTINGS.fonts||{};
  if(!fonts[SELFONT])SELFONT='aquarius';
  if($('fontSel'))$('fontSel').innerHTML=Object.keys(fonts).map(k=>`<option value="${k}"${k===SELFONT?' selected':''}>${esc(fonts[k].label||k)}</option>`).join('');
  const presets=SETTINGS.presets;
  $('presetRow').innerHTML=Object.keys(presets).map(k=>`
    <div class="chip ${k===SELPRESET?'sel':''}" data-k="${k}" onclick="pickPreset('${k}')">
      <span class="sw" style="background:${presets[k].accent}"></span>${k}</div>`).join('');
  $('accentHex').value=SELACCENT;
  $('accentPick').value=SELACCENT||presets[SELPRESET].accent;
  $('accentHex').oninput=()=>{SELACCENT=$('accentHex').value.trim();$('accentPick').value=SELACCENT||presets[SELPRESET].accent;previewTheme();};
  $('accentPick').oninput=()=>{SELACCENT=$('accentPick').value;$('accentHex').value=SELACCENT;previewTheme();};
  $('accentSwatches').innerHTML=ACCENT_SWATCHES.map(c=>`<span title="${c}" onclick="pickAccent('${c}')" style="width:22px;height:22px;border-radius:6px;cursor:pointer;background:${c};border:1px solid var(--line)"></span>`).join('');
  $('bgImage').value=SELBG;
  $('bgDim').value=Math.round(SELBGDIM*100); $('bgDimVal').textContent=Math.round(SELBGDIM*100)+'%';
  document.querySelectorAll('#densityRow input[name=density]').forEach(r=>{r.checked=(r.value===SELDENSITY);});
  const ui=SETTINGS.ui||{sidebar:'full',sidebar_side:'left'};
  SELSIDEBAR=ui.sidebar||'full'; SELSIDE=ui.sidebar_side||'left';
  SELFAMILY=ui.theme_family||'graphite'; SELCSTYLE=ui.console_style||'feed';
  document.querySelectorAll('#sidebarRow .chip').forEach(c=>c.classList.toggle('sel',c.dataset.sb===SELSIDEBAR));
  document.querySelectorAll('#sideOrientRow input[name=sbside]').forEach(r=>{r.checked=(r.value===SELSIDE);});
  renderThemeCards();
  $('graphitePanel').style.display=SELFAMILY==='graphite'?'':'none';
  $('clientPanel').style.display=SELFAMILY==='client'?'':'none';
  renderClientStyleCards();
}
function pickAccent(c){ SELACCENT=c; $('accentHex').value=c; $('accentPick').value=c; previewTheme(); }
function pickPreset(k){
  SELPRESET=k;
  document.querySelectorAll('#presetRow .chip').forEach(c=>c.classList.toggle('sel',c.dataset.k===k));
  previewTheme();
}
function previewTheme(){ applyTheme({presets:SETTINGS.presets,fonts:SETTINGS.fonts,theme:{preset:SELPRESET,accent:SELACCENT,bg_image:SELBG,bg_dim:SELBGDIM,density:SELDENSITY,font:SELFONT}}); }
async function saveAppearance(){
  $('apMsg').textContent='saving…';
  const d=await api('/api/settings','POST',{theme:{preset:SELPRESET,accent:SELACCENT,bg_image:SELBG,bg_dim:SELBGDIM,density:SELDENSITY,font:SELFONT},ui:{sidebar:SELSIDEBAR,sidebar_side:SELSIDE,theme_family:SELFAMILY,console_style:SELCSTYLE}});
  if(d.error){$('apMsg').style.color='var(--crash)';$('apMsg').textContent='✗ '+d.error;return;}
  SETTINGS=d.settings; applyTheme(SETTINGS); renderSidebar();
  $('apMsg').style.color='var(--dim)';$('apMsg').textContent='✓ saved';
}

function fmtGB(n){return n?(n/1e9).toFixed(1)+' GB':'?';}
function fmtUp(s){if(!s)return'?';const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);return `${d}d ${h}h ${m}m`;}
async function loadSysInfo(){
  const i=await api('/api/system/info');
  const memPct=i.mem_total?Math.round(100*i.mem_used/i.mem_total):0;
  const diskPct=i.disk_total?Math.round(100*i.disk_used/i.disk_total):0;
  const load=i.load?i.load.map(x=>x.toFixed(2)).join(' '):'?';
  $('sysInfo').innerHTML=`
    <div class="s"><div class="k">OS</div><div class="v" style="font-size:.8rem">${esc(i.os||'?')}</div></div>
    <div class="s"><div class="k">CPU cores</div><div class="v">${i.cpus??'?'}</div></div>
    <div class="s"><div class="k">${i.cpu_pct!=null?'CPU usage':'Load avg'}</div><div class="v" style="font-size:.82rem">${i.cpu_pct!=null?(i.cpu_pct.toFixed(0)+'%'+(i.cpus_physical?' · '+i.cpus_physical+' physical':'')):load}</div>${i.cpu_pct!=null?'<div class="b"><i style="width:'+Math.round(i.cpu_pct)+'%"></i></div>':''}</div>
    ${i.cpu_per_core?'<div class="s" style="grid-column:1/-1"><div class="k">Per-core usage ('+i.cpu_per_core.length+' threads)</div><div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(38px,1fr));gap:3px;margin-top:.3rem">'+i.cpu_per_core.map((p,n)=>'<div title="thread '+n+': '+p+'%" style="position:relative;height:30px;background:var(--bg3,#0003);border-radius:3px;overflow:hidden"><i style="position:absolute;bottom:0;left:0;right:0;height:'+Math.max(2,p)+'%;background:var(--accent,#4aa)"></i><span style="position:absolute;top:1px;left:0;right:0;text-align:center;font-size:.6rem;opacity:.75">'+Math.round(p)+'</span></div>').join('')+'</div></div>':''}
    <div class="s"><div class="k">Memory</div><div class="v">${fmtGB(i.mem_used)} / ${fmtGB(i.mem_total)}</div><div class="b"><i style="width:${memPct}%"></i></div></div>
    <div class="s"><div class="k">Disk</div><div class="v">${fmtGB(i.disk_used)} / ${fmtGB(i.disk_total)}</div><div class="b"><i style="width:${diskPct}%"></i></div></div>
    <div class="s"><div class="k">Uptime</div><div class="v" style="font-size:.85rem">${fmtUp(i.uptime_sec)}</div></div>`;
}
function renderSysToggle(){
  const on=!!(SETTINGS&&SETTINGS.system_actions_enabled);
  $('sysEnable').checked=on;
  $('sysDanger').style.opacity=on?'1':'.45';
  $('sysDanger').style.pointerEvents=on?'auto':'none';
  const au=SETTINGS&&SETTINGS.autoupdate;
  if($('autoUpd')){ $('autoUpd').checked=!!(au&&au.enabled); $('autoUpd').disabled=!!(au&&au.state==='unavailable'); }
  refreshUpdateBadge();
}
async function refreshUpdateBadge(){
  const el=$('updAvail'); if(!el)return;
  let d; try{ d=await api('/api/update/check'); }catch(e){ return; }
  if(!d||!d.available){ el.style.display='none'; return; }
  el.style.cssText='display:inline-block;background:var(--accent,#3a6f5a);color:#fff;border-radius:8px;padding:.15rem .55rem;font-size:.75rem;font-weight:600';
  el.textContent='⬆ Update available · '+d.behind+' behind'+((d.latest&&d.latest!=='?')?(' ('+d.latest+')'):'');
  el.title='Current '+d.current+' → latest '+d.latest;
}
async function selfUpdate(btn){
  if(!confirm('Update the manager now (git pull + restart the web UI)? The dashboard will blink for a moment.'))return;
  const orig=btn.textContent; btn.disabled=true; btn.innerHTML='<span class="spin"></span> updating…';
  $('updMsg').style.color='var(--dim)'; $('updMsg').textContent='git pull + restart…';
  // Don't use api() here: once the update fires, the box restarts and the request
  // either drops ("Failed to fetch") or returns the proxy's HTML "box unreachable"
  // page (can't .json()). Both are the EXPECTED success path, not an error.
  let d=null;
  try{
    const r=await fetch('/api/selfupdate',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    const t=await r.text(); try{ d=JSON.parse(t); }catch(_){ d=null; }
  }catch(e){ d=null; }
  btn.disabled=false; btn.textContent=orig;
  if(d&&d.error){ $('updMsg').style.color='var(--crash)'; $('updMsg').textContent='✗ '+d.error; return; }
  $('updMsg').style.color='var(--dim)';
  if(!d){ $('updMsg').textContent='✓ update triggered · the box is restarting — reload in a few seconds'; }
  else if(d.updated){ $('updMsg').textContent='✓ '+d.old+' → '+d.new+(d.restarted?' · restarting…':' · restart manually'); }
  else { $('updMsg').textContent='✓ already up to date ('+d.new+')'; }
}
async function toggleAutoupdate(cb){
  const enable=cb.checked; cb.disabled=true;
  $('updMsg').style.color='var(--dim)'; $('updMsg').textContent=enable?'enabling daily auto-update…':'disabling auto-update…';
  let d; try{ d=await api('/api/autoupdate','POST',{enable}); }catch(e){ d={error:String(e)}; }
  cb.disabled=false;
  if(!d||d.error){ cb.checked=!enable; $('updMsg').style.color='var(--crash)'; $('updMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  if(SETTINGS)SETTINGS.autoupdate={enabled:d.enabled,state:d.state};
  cb.checked=!!d.enabled;
  $('updMsg').style.color='var(--dim)';
  $('updMsg').textContent=d.enabled?('✓ auto-update on ('+(d.schedule||'daily')+')'):'✓ auto-update off';
}
function dlBackup(){ window.location='/api/backup'; }
async function doRestore(btn){
  const f=$('restoreFile').files[0];
  if(!f){ $('bkpMsg').style.color='var(--crash)'; $('bkpMsg').textContent='choose a backup file first'; return; }
  if(!confirm('Restore configs from this backup? It overwrites the current instances + connected boxes (a timestamped copy is saved first). You may need to log in again.'))return;
  btn.disabled=true; $('bkpMsg').style.color='var(--dim)'; $('bkpMsg').textContent='restoring…';
  let bundle; try{ bundle=JSON.parse(await f.text()); }catch(e){ btn.disabled=false; $('bkpMsg').style.color='var(--crash)'; $('bkpMsg').textContent='not a valid backup file'; return; }
  let d; try{ d=await api('/api/restore','POST',bundle); }catch(e){ d={error:String(e)}; }
  btn.disabled=false;
  if(!d||d.error){ $('bkpMsg').style.color='var(--crash)'; $('bkpMsg').textContent='✗ '+((d&&d.error)||'failed'); return; }
  $('bkpMsg').style.color='var(--dim)'; $('bkpMsg').textContent='✓ restored '+((d.restored||[]).join(', '))+' — reloading…';
  setTimeout(()=>location.reload(),1200);
}
async function toggleSystem(){
  const on=$('sysEnable').checked;
  const d=await api('/api/settings','POST',{system_actions_enabled:on});
  if(d.settings)SETTINGS=d.settings;
  renderSysToggle();
}
async function loadSysJob(){
  const j=await api('/api/system/job');
  if(j&&j.status&&j.status!=='idle'){
    $('sysJob').textContent=`[${j.name} — ${j.status}]\n`+(j.output||'');
    const box=$('sysJob'); box.scrollTop=box.scrollHeight;
  }
}
async function sysAction(action){
  if(action==='reboot'&&!confirm('Reboot the VPS now? All proxies will drop and the manager will go offline until the host is back.'))return;
  if(action==='update'&&!confirm('Run apt-get update && upgrade now? This can take a few minutes.'))return;
  const d=await api('/api/system/'+action,'POST');
  if(d.error){$('sysJob').textContent='✗ '+d.error;return;}
  $('sysJob').textContent='['+action+'] '+(d.note||'started');
  if(action==='update')setTimeout(loadSysJob,800);
}

function openScan(){
  $('scanScrim').classList.add('open');
  loadScan();
}
function closeScan(e){
  if(e&&e.target!==$('scanScrim'))return;
  $('scanScrim').classList.remove('open');
}
async function loadScan(){
  $('scanMsg').textContent='scanning…';
  $('scanList').innerHTML='';
  let d;
  try{ d=await api('/api/scan'); }catch(err){ $('scanMsg').textContent='scan failed'; return; }
  const rows=d.sessions||[];
  $('scanMsg').textContent='';
  if(!rows.length){ $('scanList').innerHTML='<div class="hint">No unmanaged tmux sessions found.</div>'; return; }
  $('scanList').innerHTML=rows.map((r,idx)=>`
    <div class="scand ${r.likely_proxy?'likely':''}">
      <div class="si">
        <div class="sn">${esc(r.session)} ${r.likely_proxy?'<span class="tag">proxy?</span>':''}</div>
        <div class="sp" title="${esc(r.path)}">${esc(r.path||'(no path)')} <span style="color:#586675">[${esc(r.command)}]</span></div>
        <div class="sr">${esc(r.reason)} · launch: ${esc(r.suggested_launch)}</div>
      </div>
      <button class="go" id="adopt${idx}" onclick='adopt(${JSON.stringify(r.session)},this)'>Adopt</button>
    </div>`).join('');
}
async function adopt(session,btn){
  btn.disabled=true; btn.innerHTML='<span class="spin"></span>';
  const d=await api('/api/adopt','POST',{session});
  if(d.error){ btn.disabled=false; btn.textContent='Adopt'; $('scanMsg').textContent='✗ '+d.error; return; }
  await loadScan();
  refresh();
}

function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
// console rich-text rendering: ANSI SGR color/style -> <span>, plus clickable http(s) links.
// Escapes first so log content (which is untrusted — it includes live 2b2t chat) can never inject
// markup; linkify only ever runs on already-escaped text chunks, never on the tags this builds.
const ANSI_FG={30:'#5c6773',31:'#f07178',32:'#a0d17a',33:'#e0c26e',34:'#7aa2f7',35:'#c58eef',36:'#5fd8cf',37:'#c8ccd4',
               90:'#6b7280',91:'#ff9aa6',92:'#b9e896',93:'#f2d98a',94:'#9cbcfb',95:'#dcabff',96:'#8fe9e0',97:'#f2f4f8'};
const URL_RE=/(https?:\/\/[^\s<>"']+)/g;
function linkify(chunk){
  return chunk.replace(URL_RE,u=>{
    const clean=u.replace(/[.,)\]}>]+$/,'');           // don't swallow trailing prose punctuation
    const trail=u.slice(clean.length);
    return `<a href="${clean}" target="_blank" rel="noopener noreferrer">${clean}</a>${trail}`;
  });
}
function ansiToHtml(raw){
  const text=esc(raw);
  const re=/\x1b\[([0-9;]*)m/g;
  let out='', open=false, bold=false, last=0, m;
  while((m=re.exec(text))){
    out+=linkify(text.slice(last,m.index)); last=re.lastIndex;
    const codes=m[1]===''?[0]:m[1].split(';').map(Number);
    for(const c of codes){
      if(c===0||c===39){ if(open){out+='</span>';open=false;} if(c===0)bold=false; }
      else if(c===1){ bold=true; }
      else if(ANSI_FG[c]!=null){
        if(open) out+='</span>';
        out+=`<span style="color:${ANSI_FG[c]}${bold?';font-weight:700':''}">`; open=true;
      }
    }
  }
  out+=linkify(text.slice(last));
  if(open) out+='</span>';
  return out.replace(/\x1b\[[0-9;]*[A-Za-z]/g,'');      // drop any other leftover escape codes
}
/* ---- Client console styles: best-effort per-line classification layered over the same real,
   already-escaped/linkified text ansiToHtml renders. A misclassified line only changes which
   visual lane it lands in (sys/chat/warn/err) — the text itself is never altered or hidden. ---- */
function ansiLineToHtml(line){
  const text=esc(line);
  const re=/\x1b\[([0-9;]*)m/g;
  let out='', open=false, bold=false, last=0, m, fg=null;
  while((m=re.exec(text))){
    out+=linkify(text.slice(last,m.index)); last=re.lastIndex;
    const codes=m[1]===''?[0]:m[1].split(';').map(Number);
    for(const c of codes){
      if(c===0||c===39){ if(open){out+='</span>';open=false;} if(c===0)bold=false; }
      else if(c===1){ bold=true; }
      else if(ANSI_FG[c]!=null){
        if(fg==null) fg=ANSI_FG[c];   // remember the line's first color as a classification hint,
        if(open) out+='</span>';      // even past a later reset — most real output resets before EOL
        out+=`<span style="color:${ANSI_FG[c]}${bold?';font-weight:700':''}">`; open=true;
      }
    }
  }
  out+=linkify(text.slice(last));
  if(open) out+='</span>';
  return {html:out.replace(/\x1b\[[0-9;]*[A-Za-z]/g,''), fg};
}
const CHAT_LINE_RE=/^(?:\[[^\]]*\]\s*)?<([^>]{1,32})>\s?(.*)$/;
const WARN_COLORS=new Set([ANSI_FG[33],ANSI_FG[93]]), ERR_COLORS=new Set([ANSI_FG[31],ANSI_FG[91]]);
const TIME_RE=/^\[?(\d{1,2}:\d{2}:\d{2})\]?\s*/;
function userColorIdx(name){ let h=0; for(let i=0;i<name.length;i++)h=(h*31+name.charCodeAt(i))>>>0; return (h%3)+1; }
function classifyLogLine(raw){
  // timestamp/chat detection always match against the de-escaped text (never sliced back into
  // raw by offset — an ANSI code ahead of the match would misalign that). The rendered body only
  // drops the timestamp in the common case where raw starts with that same literal text verbatim;
  // otherwise it's left in (shown once in the .t column, once inline) rather than risk a bad slice.
  const plain=raw.replace(/\x1b\[[0-9;]*[A-Za-z]/g,'');
  const tm=plain.match(TIME_RE);
  const t=tm?tm[1]:'';
  const afterTime=tm?plain.slice(tm[0].length):plain;
  const cm=afterTime.match(CHAT_LINE_RE);
  const body=(tm&&raw.startsWith(tm[0]))?raw.slice(tm[0].length):raw;
  const {html,fg}=ansiLineToHtml(body);
  if(cm) return {k:'chat', t, who:cm[1], u:userColorIdx(cm[1]), html:ansiLineToHtml(cm[2]).html};
  if(fg&&ERR_COLORS.has(fg)) return {k:'err', t, html};
  if(fg&&WARN_COLORS.has(fg)) return {k:'warn', t, html};
  return {k:'sys', t, html};
}
function logRows(raw){ return raw.split('\n').filter(l=>l.length).map(classifyLogLine); }
const CK_TAG={sys:'sys',chat:'chat',warn:'warn',err:'err'};
function renderThreadRows(rows){
  return rows.map(r=>{
    let m=r.html; if(r.who) m=`<b class="u${r.u}">${esc(r.who)}</b>: `+m;
    return `<div class="a-row" data-k="${r.k}"><span class="t">${esc(r.t)}</span><span class="tag">${CK_TAG[r.k]}</span><span class="m">${m}</span></div>`;
  }).join('');
}
function bGlyph(r){ if(r.k==='sys')return{cls:'sys',g:'S'}; if(r.k==='warn')return{cls:'warn',g:'!'};
  if(r.k==='err')return{cls:'err',g:'✕'}; return{cls:'chat',g:(r.who||'?')[0].toUpperCase()}; }
function bName(r){ if(r.k==='sys')return{cls:'sys',n:'System'}; if(r.k==='warn')return{cls:'warn',n:'Warning'};
  if(r.k==='err')return{cls:'err',n:'Error'}; return{cls:'u'+r.u,n:r.who}; }
function renderFeedRows(rows){
  let html='', i=0;
  while(i<rows.length){
    const r=rows[i], key=r.who||r.k, start=i;
    while(i<rows.length && (rows[i].who||rows[i].k)===key) i++;
    const run=rows.slice(start,i), glyph=bGlyph(r), name=bName(r);
    const lines=run.map((x,idx)=>{
      const showTime=idx>0?`<span class="b-time-inline">${esc(x.t)}</span>`:'';
      let body=x.html; if(idx>0&&x.who) body=`<b class="u${x.u}">${esc(x.who)}</b>: `+body;
      return `<div class="b-line">${showTime}${body}</div>`;
    }).join('');
    html+=`<div class="b-group"><div class="b-glyph ${glyph.cls}">${glyph.g}</div><div class="b-body"><div class="b-head"><span class="b-name ${name.cls}">${esc(name.n)}</span><span class="b-time">${esc(r.t)}</span></div>${lines}</div></div>`;
  }
  return html;
}
function renderDeckRows(rows){
  return rows.map(r=>{
    let m=r.html; if(r.who) m=`<b class="u${r.u}">${esc(r.who)}</b>: `+m;
    const wash=r.k==='warn'?' wash-warn':r.k==='err'?' wash-err':'';
    return `<div class="c-row${wash}" data-k="${r.k}"><span class="sq"></span><span class="t">${esc(r.t)}</span><span class="lbl">${CK_TAG[r.k]}</span><span class="m">${m}</span></div>`;
  }).join('');
}
function consoleRowsHtml(style, raw){
  const rows=logRows(raw);
  if(!rows.length) return '';
  return style==='threaded'?renderThreadRows(rows):style==='deck'?renderDeckRows(rows):renderFeedRows(rows);
}
function jsq(s){return (s||'').replace(/\\/g,'\\\\').replace(/'/g,"\\'");}
function tick(){$('clock').textContent=new Date().toLocaleTimeString();syncAgo();}
setInterval(tick,1000);tick();

/* ---- share access (owner) ---- */
function openShares(){ $('shareScrim').classList.add('open'); $('shResult').style.display='none'; $('shMsg').textContent=''; shToggleAll(); loadShareBots(); loadShares(); loadAudit(); loadTunnel(); }
let _tunPoll=null, _instPoll=null;
async function tunGet(){ return await (await fetch('/api/share/tunnel')).json(); }
async function tunPost(payload){
  const r=await fetch('/api/share/tunnel',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  const d=await r.json(); d._ok=r.ok; return d;
}
/* full render of the Public-sharing card from a GET payload */
async function loadTunnel(){
  let d; try{ d=await tunGet(); }catch(e){ $('shTunBody').innerHTML='<div class="hint">Could not load sharing state.</div>'; return; }
  renderTunnel(d);
}
/* the card shown below the dropdown for the chosen provider */
function provCard(d){
  const provs=d.providers||[], active=d.provider;
  const ap=provs.find(p=>p.id===active)||{};
  const needsSetup = ap.installable && !ap.installed;
  const canEnable = (!ap.installable) || ap.installed;
  let h='<div class="provcard">';
  h+='<div class="pblurb">'+esc(ap.blurb||'')+'</div>';
  if(ap.installing){
    h+='<div class="setuprow"><span class="msg" id="shSetupMsg" style="flex:1;color:var(--dim)"><span class="spin"></span> setting up '+esc(ap.name)+'… downloading (this can take a minute)</span></div>';
  } else if(needsSetup){
    h+='<div class="setuprow"><span class="msg" id="shSetupMsg" style="flex:1;color:var(--dim)">ABM will install this for you — no extra steps, no root.</span><button id="shSetupBtn" onclick="installProvider(\''+esc(active)+'\',this)">⬇ Set up '+esc(ap.name)+'</button></div>';
  }
  if(ap.needs && ap.needs.length){
    const cur=ap.config||{};
    h+='<div class="provcfg">';
    for(const n of ap.needs){
      if(n.secret){
        const set=cur[n.key+'_set'];
        h+='<label class="pf">'+esc(n.label)+(set?' <span class="hint">(saved — leave blank to keep)</span>':'')+'<input id="pf_'+esc(n.key)+'" type="password" autocomplete="off" placeholder="'+(set?'••••••••':esc(n.placeholder||''))+'"></label>';
      }else{
        h+='<label class="pf">'+esc(n.label)+'<input id="pf_'+esc(n.key)+'" value="'+esc(cur[n.key]||'')+'" placeholder="'+esc(n.placeholder||'')+'"></label>';
      }
      if(n.help) h+='<div class="hint" style="margin:-.2rem 0 .2rem">'+esc(n.help)+'</div>';
    }
    h+='<div class="mbar"><span class="msg" id="shProvMsg" style="flex:1;color:var(--dim)"></span><button onclick="saveProvider(\''+esc(active)+'\',this)">Save settings</button></div></div>';
  }
  h+='<div id="shTunLogin" style="display:none"></div>';
  h+='<div class="mbar" style="align-items:center;margin-top:.5rem"><span class="msg" id="shTunStatus" style="flex:1;color:var(--dim)"></span><button id="shTunBtn" onclick="toggleTunnel(this)"'+(canEnable?'':' style="display:none"')+'></button></div>';
  h+='<div id="shTunUrl" style="display:none"></div>';
  h+='</div>';
  return h;
}
function renderTunnel(d){
  const body=$('shTunBody');
  if(!d.password_set){ if(_tunPoll){clearInterval(_tunPoll);_tunPoll=null;} body.innerHTML='<div class="hint" style="color:var(--warn)">Set a dashboard password first (Settings → Account) — public sharing needs a login in front of it.</div>'; return; }
  const provs=d.providers||[], active=d.provider;
  let h='<label class="pf" style="margin-bottom:.3rem">Method<select id="shProvSel" onchange="selectProvider(this.value)">';
  for(const p of provs) h+='<option value="'+esc(p.id)+'"'+(p.id===active?' selected':'')+'>'+esc(p.name)+'</option>';
  h+='</select></label>';
  h+=provCard(d);
  body.innerHTML=h;
  paintTunStatus(d);
  const ap=provs.find(p=>p.id===active);
  if(ap && ap.installing) watchInstall(active);   // keep polling until the download finishes
}
/* repaint just the status line + login link + enable button (poller-safe — won't wipe config inputs) */
function paintTunStatus(d){
  const st=$('shTunStatus'), btn=$('shTunBtn'), urlb=$('shTunUrl'), login=$('shTunLogin');
  if(!st) return;
  if(btn) btn.disabled=false;
  if(login){
    if(d.needs_login && d.auth_url){
      login.style.display='block';
      login.innerHTML='<div class="shurl" style="margin:.4rem 0"><b>One step left</b> — sign in to Tailscale: <a href="'+esc(d.auth_url)+'" target="_blank" rel="noopener">open the sign-in link</a>. It goes live automatically once you\'re signed in.</div>';
    } else if(d.needs_funnel && d.funnel_url){
      login.style.display='block';
      login.innerHTML='<div class="shurl" style="margin:.4rem 0"><b>One step left</b> — Funnel isn\'t enabled on your tailnet yet. <a href="'+esc(d.funnel_url)+'" target="_blank" rel="noopener">Enable Funnel</a> (one-time, in your Tailscale admin console), then it goes live automatically.</div>';
    } else login.style.display='none';
  }
  if(d.enabled && d.running && d.url){
    st.innerHTML='<span style="color:var(--acc)">● Public</span> — links use this address:';
    if(btn){ btn.style.display=''; btn.textContent='Turn off'; } urlb.style.display='block';
    urlb.innerHTML='<div style="display:flex;gap:.4rem;margin-top:.2rem"><input readonly value="'+esc(d.url)+'" style="flex:1;font-family:var(--mono);font-size:.74rem"><button onclick="navigator.clipboard&&navigator.clipboard.writeText(\''+jsq(d.url)+'\')">Copy</button></div>';
    if(_tunPoll){clearInterval(_tunPoll);_tunPoll=null;}
  } else if(d.enabled && !d.running){
    if(d.installing) st.innerHTML='<span class="spin"></span> setting up… downloading (this can take a minute)';
    else if(d.needs_login) st.innerHTML='<span class="spin"></span> waiting for Tailscale sign-in…';
    else if(d.needs_funnel) st.innerHTML='<span class="spin"></span> waiting for Funnel to be enabled…';
    else st.innerHTML=d.error?('<span style="color:var(--danger)">'+esc(d.error)+'</span>'):'<span class="spin"></span> starting… (a few seconds)';
    if(btn){ btn.style.display=''; btn.textContent='Turn off'; } urlb.style.display='none';
    if((!d.error || d.needs_login || d.needs_funnel || d.installing)){ if(!_tunPoll) _tunPoll=setInterval(pollTunStatus,1800); }
    else if(_tunPoll){ clearInterval(_tunPoll); _tunPoll=null; }
  } else {
    st.textContent='Off — links only work on your own (tunnel/localhost) connection.';
    if(btn) btn.textContent='Enable public sharing'; urlb.style.display='none';
    if(_tunPoll){clearInterval(_tunPoll);_tunPoll=null;}
  }
}
async function pollTunStatus(){ try{ paintTunStatus(await tunGet()); }catch(e){} }
async function installProvider(pid,btn){
  const m=$('shSetupMsg'); if(btn){ btn.disabled=true; btn.textContent='Setting up…'; }
  if(m) m.innerHTML='<span class="spin"></span> starting download…';
  let d; try{ d=await tunPost({action:'install',provider:pid}); }catch(e){ d={_ok:false}; }
  if(!d._ok){ if(m) m.innerHTML='<span style="color:var(--danger)">'+esc(d.error||'setup failed')+'</span>'; if(btn){ btn.disabled=false; btn.textContent='Retry set up'; } return; }
  renderTunnel(d);          // install runs in the background now; poll until it finishes
  watchInstall(pid);
}
/* poll while a provider's background install runs; re-render when it lands (or errors) */
function watchInstall(pid){
  if(_instPoll) clearInterval(_instPoll);
  _instPoll=setInterval(async ()=>{
    let d; try{ d=await tunGet(); }catch(e){ return; }
    const ap=(d.providers||[]).find(p=>p.id===pid);
    if(!ap || !ap.installing){ clearInterval(_instPoll); _instPoll=null; if(d.provider===pid) renderTunnel(d); }
  }, 2000);
}
async function selectProvider(pid){
  const d=await tunPost({action:'select',provider:pid});
  if(!d._ok){ $('shTunStatus')&&($('shTunStatus').innerHTML='<span style="color:var(--danger)">'+esc(d.error||'failed')+'</span>'); return; }
  renderTunnel(d);
  // the user deliberately chose this provider — set it up now if it needs installing
  const ap=(d.providers||[]).find(p=>p.id===pid);
  if(ap && ap.installable && !ap.installed) installProvider(pid, $('shSetupBtn'));
}
async function saveProvider(pid,btn){
  const prov=(await tunGet()).providers.find(p=>p.id===pid);
  const cfg={};
  (prov.needs||[]).forEach(n=>{ const el=$('pf_'+n.key); if(el) cfg[n.key]=el.value; });
  btn.disabled=true; const m=$('shProvMsg'); if(m) m.innerHTML='<span class="spin"></span> saving…';
  const d=await tunPost({action:'config',provider:pid,config:cfg});
  btn.disabled=false;
  if(!d._ok){ if(m) m.innerHTML='<span style="color:var(--danger)">'+esc(d.error||'failed')+'</span>'; return; }
  if(m) m.textContent='Saved.';
  renderTunnel(d);
}
async function toggleTunnel(btn){
  const on=btn.textContent.indexOf('off')>=0;
  btn.disabled=true; $('shTunStatus').innerHTML='<span class="spin"></span> '+(on?'stopping…':'starting…');
  const d=await tunPost({action:'enable',enable:!on});
  if(!d._ok){ $('shTunStatus').innerHTML='<span style="color:var(--danger)">'+esc(d.error||'failed')+'</span>'; btn.disabled=false; return; }
  renderTunnel(d);
}
async function loadAudit(){
  try{ const d=await (await fetch('/api/shares/audit')).json(); const a=d.audit||[];
    $('shAudit').innerHTML=a.length?a.map(e=>'<div>'+new Date(e.ts*1000).toLocaleString()+' · <b>'+esc(e.target||'')+'</b> · '+esc((e.path||'').replace('/api/instances/'+(e.target||''),''))+' <span class="hint">['+esc(e.tier||'')+']</span></div>').join(''):'<span class="hint">No guest actions recorded.</span>';
  }catch(e){ $('shAudit').innerHTML='<span class="hint">Could not load.</span>'; }
}
function closeShares(e){ if(!e||e.target.id==='shareScrim'){ $('shareScrim').classList.remove('open'); if(_tunPoll){clearInterval(_tunPoll);_tunPoll=null;} if(_instPoll){clearInterval(_instPoll);_instPoll=null;} } }
function shToggleAll(){ const on=$('shAll').checked; $('shBotsWrap').style.opacity=on?.4:1; $('shBotsWrap').style.pointerEvents=on?'none':'auto'; }
async function loadShareBots(){
  const w=$('shBots');
  try{ const d=await api('/api/fleet/status');
    w.innerHTML=fleetBots(d).map(i=>'<label class="shbot"><input type="checkbox" value="'+esc(i.name)+'"'+(i.node?' data-node="'+esc(i.node)+'"':'')+' style="width:auto"> '+esc(i.name)+(i.node?' <span class="hint">@'+esc(i.node)+'</span>':'')+'</label>').join('')||'<span class="hint">No bots.</span>';
  }catch(e){ w.innerHTML='<span class="hint">Could not load bots.</span>'; }
}
async function createShare(btn){
  const all=$('shAll').checked;
  const targets=[...$('shBots').querySelectorAll('input:checked')].map(c=>({node:c.dataset.node||null,name:c.value}));
  if(!all && !targets.length){ $('shMsg').textContent='Pick at least one bot, or “All”.'; return; }
  const cap=document.querySelector('input[name=shcap]:checked').value;
  const ttl=$('shTtl').value;
  btn.disabled=true; $('shMsg').textContent='Creating…';
  try{
    const r=await fetch('/api/shares',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({label:$('shLabel').value,all:all,targets:targets,capability:cap,ttl_days:ttl?Number(ttl):null})});
    const d=await r.json();
    if(!r.ok||!d.ok){ $('shMsg').textContent=d.error||'failed'; return; }
    $('shMsg').textContent='';
    $('shResult').style.display='block';
    const priv=/\/\/(localhost|127\.0\.0\.1|0\.0\.0\.0)(:|\/)/.test(d.url||'');
    const warn=priv?'<div class="hint" style="color:var(--warn);margin-top:.3rem">⚠ This link points at your private address, so only you can open it. Enable <b>Public sharing</b> above, then create the link again.</div>':'';
    $('shResult').innerHTML='<div class="shurl"><div style="color:var(--acc);font-size:.78rem;font-weight:600">Link created — copy it now, it won’t be shown again:</div>'+
      '<div style="display:flex;gap:.4rem;margin-top:.35rem"><input id="shUrl" readonly value="'+esc(d.url)+'" style="flex:1;font-family:var(--mono);font-size:.76rem"><button onclick="shCopy()">Copy</button></div>'+warn+'</div>';
    $('shLabel').value=''; loadShares();
  }catch(e){ $('shMsg').textContent='error'; }
  finally{ btn.disabled=false; }
}
function shCopy(){ const i=$('shUrl'); if(!i)return; i.select(); try{ navigator.clipboard.writeText(i.value); }catch(e){ try{document.execCommand('copy');}catch(_){} } }
async function loadShares(){
  try{ const d=await (await fetch('/api/shares')).json(); const list=d.shares||[];
    $('shList').innerHTML=list.length?list.map(s=>{
      const scope=s.all?'all local bots':((s.targets||[]).map(t=>t.name+(t.node?'@'+t.node:'')).join(', ')||'—');
      const exp=s.expires?new Date(s.expires*1000).toLocaleDateString():'never';
      const stc=({active:'var(--acc)',expired:'var(--warn)',revoked:'var(--danger)'})[s.status]||'var(--dim)';
      const muteBtn=(s.status==='active'&&s.has_notify_prefs)?'<button title="Silence their personal notifications for every bot, without revoking the link" onclick="muteShareNotify(\''+esc(s.id)+'\')">🔕 Mute</button>':'';
      return '<div class="shrow"><div style="flex:1;min-width:0"><b>'+esc(s.label)+'</b> <span class="badge" style="border-color:'+stc+';color:'+stc+'">'+s.status+'</span>'+
        '<div class="hint">'+esc(scope)+' · '+esc(s.capability)+' · expires '+exp+'</div></div>'+
        muteBtn+
        (s.status==='active'?'<button class="danger" onclick="revokeShare(\''+esc(s.id)+'\',this)">Revoke</button>':'')+'</div>';
    }).join(''):'<span class="hint">No links yet.</span>';
  }catch(e){ $('shList').innerHTML='<span class="hint">Could not load.</span>'; }
}
async function revokeShare(id,btn){ btn.disabled=true; try{ await fetch('/api/shares/revoke',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}); }catch(e){} loadShares(); }
async function muteShareNotify(id){ if(!confirm('Silence all personal notifications for this link? The link itself keeps working - whoever holds it can turn notifications back on from My Notifications.'))return; try{ await fetch('/api/shares/mute_notify',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})}); }catch(e){} loadShares(); }
async function revokeAllShares(btn){ if(!confirm('Revoke ALL share links? Anyone using one loses access immediately.'))return; btn.disabled=true; try{ await fetch('/api/shares/revoke_all',{method:'POST'}); }catch(e){} btn.disabled=false; loadShares(); }

/* ---- users & access (owner/admin) ---- */
const ROLES=[['view','View'],['operate','Operate'],['config','Config'],['admin','Admin']];
let _usrBots=[];
function roleRadiosHtml(grp){
  return '<div style="display:flex;gap:.8rem;align-items:center;flex-wrap:wrap;font-size:.82rem"><span class="hint">Role</span>'+
    ROLES.map(r=>'<label class="rrow"><input type="radio" name="'+grp+'" value="'+r[0]+'"'+(r[0]==='view'?' checked':'')+' style="width:auto" onchange="syncRole(\''+grp+'\')"> '+r[1]+'</label>').join('')+
    '<span class="hint" style="flex-basis:100%;margin:.1rem 0 0">Admin = full control (a second owner). Otherwise pick bots below — each bot gets its OWN role. This is the default for "All bots" and the starting role for each bot you check.</span></div>';
}
function scopeHtml(idp){
  return '<div id="'+idp+'Wrap"><label class="rrow"><input type="checkbox" id="'+idp+'All" style="width:auto" onchange="syncScope(\''+idp+'\')"> All bots (current + future)</label>'+
    '<div id="'+idp+'BotsWrap"><div style="color:var(--dim);font-size:.8rem;margin:.25rem 0">Bots</div><div id="'+idp+'Bots" class="shbots"><span class="hint">loading…</span></div></div></div>';
}
function getRole(grp){ const el=document.querySelector('input[name='+grp+']:checked'); return el?el.value:'view'; }
function syncRole(grp){
  const idp = grp==='roleA'?'usA':grp==='roleE'?'usE':'usI';
  const admin = getRole(grp)==='admin';
  const all=$(idp+'All'); if(all){ if(admin) all.checked=true; all.disabled=admin; $(idp+'Wrap').style.opacity=admin?.55:1; syncScope(idp); }
}
function syncScope(idp){ const on=$(idp+'All').checked; const w=$(idp+'BotsWrap'); if(w){ w.style.opacity=on?.4:1; w.style.pointerEvents=on?'none':'auto'; } }
function gatherScope(idp){
  return {all:$(idp+'All').checked, targets:[...$(idp+'Bots').querySelectorAll('input[type=checkbox]:checked')].map(c=>({
    node:c.dataset.node||null, name:c.value,
    role:(c.closest('.shbot').querySelector('.botrole')||{}).value||'view' }))};
}
const BOT_ROLE_OPTS=[['view','View'],['operate','Operate'],['config','Config']];
function botRoleSel(){ return '<select class="botrole" disabled style="width:auto;font-size:.74rem;margin-left:auto" onclick="event.preventDefault()">'+
  BOT_ROLE_OPTS.map(r=>'<option value="'+r[0]+'">'+r[1]+'</option>').join('')+'</select>'; }
function onBotCheck(cb){
  const sel=cb.closest('.shbot').querySelector('.botrole'); if(!sel) return;
  sel.disabled=!cb.checked;
  if(cb.checked){ const inv=!!cb.closest('#usIBots'); const dr=getRole(inv?'roleI':'roleA'); if(dr!=='admin') sel.value=dr; }
}
function botCheckboxes(){ return _usrBots.map(i=>'<label class="shbot" style="display:flex;align-items:center;gap:.45rem"><input type="checkbox" value="'+esc(i.name)+'"'+(i.node?' data-node="'+esc(i.node)+'"':'')+' style="width:auto" onchange="onBotCheck(this)"> <span>'+esc(i.name)+(i.node?' <span class="hint">@'+esc(i.node)+'</span>':'')+'</span>'+botRoleSel()+'</label>').join('')||'<span class="hint">No bots.</span>'; }
// fleet-wide bot list for the user/share pickers: the controller's own bots (node=null, matching
// today's local-target shape) plus every reachable node's bots tagged with that node's registry name.
function fleetBots(d){
  const out=[];
  (d.fleet||[]).forEach(r=>(r.instances||[]).forEach(i=>out.push({name:i.name, node:r.controller?null:r.name})));
  return out;
}
async function openUsers(){
  $('usersScrim').classList.add('open'); $('usrMsg').textContent=''; $('invMsg').textContent=''; $('invResult').style.display='none';
  $('usrRole_add').innerHTML=roleRadiosHtml('roleA'); $('usrScope_add').innerHTML=scopeHtml('usA');
  $('usrRole_inv').innerHTML=roleRadiosHtml('roleI'); $('usrScope_inv').innerHTML=scopeHtml('usI');
  await loadUserBots(); syncRole('roleA'); syncRole('roleI'); loadUsers();
}
function closeUsers(e){ if(!e||e.target.id==='usersScrim') $('usersScrim').classList.remove('open'); }
async function loadUserBots(){
  try{ const d=await api('/api/fleet/status'); _usrBots=fleetBots(d); }catch(e){ _usrBots=[]; }
  ['usA','usI'].forEach(idp=>{ const el=$(idp+'Bots'); if(el) el.innerHTML=botCheckboxes(); });
}
async function addUser(btn){
  const username=$('usrName').value.trim(), password=$('usrPass').value, role=getRole('roleA'), sc=gatherScope('usA');
  if(!username){ $('usrMsg').textContent='enter a username'; return; }
  if(!password||password.length<6){ $('usrMsg').textContent='password must be at least 6 characters'; return; }
  if(role!=='admin' && !sc.all && !sc.targets.length){ $('usrMsg').textContent='pick at least one bot, or All'; return; }
  btn.disabled=true; $('usrMsg').textContent='Adding…';
  const d=await api('/api/users','POST',{username,password,role,all:sc.all,targets:sc.targets});
  btn.disabled=false;
  if(d.error){ $('usrMsg').innerHTML='<span style="color:var(--crash)">'+esc(d.error)+'</span>'; return; }
  $('usrMsg').textContent='Added '+username+'.'; $('usrName').value=''; $('usrPass').value=''; loadUsers();
}
async function createInvite(btn){
  const role=getRole('roleI'), sc=gatherScope('usI'), username=$('invName').value.trim(), ttl=$('invTtl').value;
  if(role!=='admin' && !sc.all && !sc.targets.length){ $('invMsg').textContent='pick at least one bot, or All'; return; }
  btn.disabled=true; $('invMsg').textContent='Creating…';
  const d=await api('/api/invites','POST',{role,all:sc.all,targets:sc.targets,username:username||null,ttl_days:ttl?Number(ttl):null});
  btn.disabled=false;
  if(d.error){ $('invMsg').innerHTML='<span style="color:var(--crash)">'+esc(d.error)+'</span>'; return; }
  $('invMsg').textContent='';
  const r=$('invResult'); r.style.display='block';
  const priv=/\/\/(localhost|127\.0\.0\.1|0\.0\.0\.0)(:|\/)/.test(d.url||'');
  const warn=priv?'<div class="hint" style="color:var(--warn);margin-top:.3rem">⚠ This link points at your private address, so the invitee can\'t open it. Turn on <b>Public sharing</b> (the Share panel) first, then create the invite again.</div>':'';
  r.innerHTML='<div class="shurl"><div style="font-size:.74rem;color:var(--dim);margin-bottom:.3rem">One-time invite link — copy it now, it won\'t be shown again:</div><div style="display:flex;gap:.4rem"><input readonly value="'+esc(d.url)+'" style="flex:1;font-family:var(--mono);font-size:.74rem"><button onclick="copyText(\''+jsq(d.url)+'\',this)">Copy</button></div>'+warn+'</div>';
  loadUsers();
}
function scopeSummary(u){ if(u.role==='admin') return 'all bots (admin)';
  if(u.all) return 'all bots ['+(u.role||'view')+']';
  return (u.targets||[]).map(t=>t.name+' ['+(t.role||u.role||'view')+']').join(', ')||'no bots'; }
let _usersData={users:[],modules:[]};
async function loadUsers(){
  let d; try{ d=await (await fetch('/api/users')).json(); }catch(e){ return; }
  _usersData=d;
  const us=d.users||[];
  $('usrList').innerHTML = us.length? us.map(u=>{
    const opts=ROLES.map(r=>'<option value="'+r[0]+'"'+(u.role===r[0]?' selected':'')+'>'+r[1]+'</option>').join('');
    const last=u.last_login?('last in '+new Date(u.last_login*1000).toLocaleDateString()):'never signed in';
    const dis=u.disabled?'<span style="color:var(--crash)">disabled</span> · ':'';
    const restricted=(u.role!=='admin' && u.perms)?' · <span style="color:var(--acc)">custom perms</span>':'';
    const permsBtn=(u.role==='operate'||u.role==='config')?'<button onclick="openPerms(\''+u.id+'\')">Permissions</button>':'';
    const muteBtn=u.has_notify_prefs?'<button title="Silence their personal notifications for every bot, without touching their access" onclick="muteUserNotify(\''+u.id+'\',\''+jsq(u.username)+'\')">🔕 Mute</button>':'';
    return '<div class="shrow" style="flex-wrap:wrap;gap:.4rem"><b style="min-width:6rem">'+esc(u.username)+'</b>'+
      '<select onchange="changeRole(\''+u.id+'\',this.value)" style="width:auto">'+opts+'</select>'+
      '<span class="hint" style="flex:1;min-width:8rem">'+esc(scopeSummary(u))+' · '+dis+last+restricted+'</span>'+
      (u.role!=='admin'?'<button onclick="openEditAccess(\''+u.id+'\')">Edit access</button>':'')+
      permsBtn+
      muteBtn+
      '<button onclick="userConnInfo(\''+jsq(u.username)+'\')">Connect info</button>'+
      '<button onclick="resetPw(\''+u.id+'\',\''+jsq(u.username)+'\')">Reset pw</button>'+
      '<button onclick="toggleDisable(\''+u.id+'\','+(u.disabled?'false':'true')+')">'+(u.disabled?'Enable':'Disable')+'</button>'+
      '<button class="danger" onclick="delUser(\''+u.id+'\',\''+jsq(u.username)+'\')">Delete</button></div>';
  }).join('') : '<span class="hint">No users yet. Add one above, or send an invite link.</span>';
  const invs=d.invites||[];
  $('invList').innerHTML = invs.length? invs.map(i=>{
    const exp=i.expires?('expires '+new Date(i.expires*1000).toLocaleDateString()):'never expires';
    return '<div class="shrow"><span style="flex:1">'+esc(i.role)+' · '+esc(scopeSummary(i))+(i.username?(' · for '+esc(i.username)):'')+' <span class="hint">('+exp+')</span></span><button class="danger" onclick="revokeInvite(\''+i.id+'\')">Revoke</button></div>';
  }).join('') : '<span class="hint">None.</span>';
}
async function changeRole(id,role){ const d=await api('/api/users/'+id,'POST',{role}); if(d&&d.error)alert(d.error); loadUsers(); }
async function toggleDisable(id,dis){ const d=await api('/api/users/'+id,'POST',{disabled:dis}); if(d&&d.error)alert(d.error); loadUsers(); }
async function delUser(id,name){ if(!confirm('Delete user "'+name+'"? They lose access immediately.'))return; const d=await api('/api/users/'+id+'/delete','POST',{}); if(d&&d.error)alert(d.error); loadUsers(); }
async function resetPw(id,name){ const pw=prompt('New password for "'+name+'" (min 6 chars):'); if(!pw)return; const d=await api('/api/users/'+id+'/password','POST',{password:pw}); if(d&&d.error)alert(d.error); else alert('Password reset — their other sessions were signed out.'); }
async function muteUserNotify(id,name){ if(!confirm('Silence all personal notifications for "'+name+'"? Their dashboard access is unaffected — they can turn notifications back on themselves from My Notifications.'))return; const d=await api('/api/users/'+id+'/mute_notify','POST',{}); if(d&&d.error)alert(d.error); loadUsers(); }
async function revokeInvite(id){ const d=await api('/api/invites/'+id+'/revoke','POST',{}); if(d&&d.error)alert(d.error); loadUsers(); }
/* ---- edit an existing user's bots + per-bot roles ---- */
let _editUid=null;
async function openEditAccess(uid){
  const u=(_usersData.users||[]).find(x=>x.id===uid); if(!u) return;
  if(!_usrBots.length) await loadUserBots();
  _editUid=uid; $('eaMsg').textContent='';
  $('eaTitle').textContent='Edit access — '+u.username;
  $('eaRole').innerHTML=roleRadiosHtml('roleE'); $('eaScope').innerHTML=scopeHtml('usE');
  const rr=document.querySelector('input[name=roleE][value="'+(u.role||'view')+'"]'); if(rr) rr.checked=true;
  $('usEBots').innerHTML=botCheckboxes();
  (u.targets||[]).forEach(t=>{
    const cb=[...$('usEBots').querySelectorAll('input[type=checkbox]')].find(c=>c.value===t.name && (c.dataset.node||null)===(t.node||null));
    if(cb){ cb.checked=true; const sel=cb.closest('.shbot').querySelector('.botrole'); if(sel){ sel.disabled=false; sel.value=t.role||u.role||'view'; } }
  });
  if($('usEAll')) $('usEAll').checked=!!u.all;
  syncRole('roleE'); syncScope('usE');
  $('eaScrim').classList.add('open');
}
function closeEditAccess(e){ if(!e||e.target.id==='eaScrim') $('eaScrim').classList.remove('open'); }
async function saveEditAccess(btn){
  const role=getRole('roleE'), sc=gatherScope('usE');
  if(role!=='admin' && !sc.all && !sc.targets.length){ $('eaMsg').textContent='pick at least one bot, or All'; return; }
  btn.disabled=true; $('eaMsg').textContent='Saving…';
  const d=await api('/api/users/'+_editUid,'POST',{role,all:sc.all,targets:sc.targets});
  btn.disabled=false;
  if(d&&d.error){ $('eaMsg').innerHTML='<span style="color:var(--crash)">'+esc(d.error)+'</span>'; return; }
  $('eaScrim').classList.remove('open'); loadUsers();
}

/* ---- per-user permissions editor ---- */
const CAT_LABELS={control:'Control & automation',combat:'Combat',survival:'Survival',connection:'Connection & queue',privacy:'Privacy & safety',automation:'Automation',diagnostics:'Diagnostics'};
let _permsUid=null;
function openPerms(uid){
  const u=(_usersData.users||[]).find(x=>x.id===uid); if(!u) return;
  _permsUid=uid;
  const mods=_usersData.modules||[]; const eff=u.effective||{modules:{}};
  const cfgTier=(u.role==='config');
  $('permsTitle').textContent='Permissions — '+u.username+' ('+u.role+')';
  $('permsNote').innerHTML='Tick exactly what this user can do. Unticked = blocked (enforced on the server, not just hidden). '+
    (cfgTier?'':'<b>Config editing needs the Config role</b> — promote them to grant it.');
  $('permsMsg').textContent='';
  let h='';
  // global grants
  h+='<div class="provcfg" style="gap:.5rem"><div class="lcSub2">Access</div>'+
     pToggle('pConsole','Free-form console (type any command)', eff.console)+
     pToggle('pLifecycle','Start / stop / restart bots', eff.lifecycle)+
     '<label class="rrow" style="margin-top:.2rem"><input type="checkbox" id="pUseAll" style="width:auto" onchange="permMasterSync()"> Use ALL modules (incl. ones added later)</label>'+
     '<label class="rrow"><input type="checkbox" id="pCfgAll"'+(cfgTier?'':' disabled')+' style="width:auto" onchange="permMasterSync()"> Configure ALL modules</label>'+
     '</div>';
  // per-module matrix grouped by category
  const cats={}; mods.forEach(m=>{ (cats[m.cat]=cats[m.cat]||[]).push(m); });
  h+='<div id="pModWrap" style="margin-top:.5rem;max-height:46vh;overflow:auto">';
  Object.keys(cats).forEach(cat=>{
    h+='<div class="lcSub2" style="margin-top:.5rem">'+esc(CAT_LABELS[cat]||cat)+'</div>';
    h+='<div style="display:flex;flex-direction:column;gap:.15rem">';
    h+='<div class="permhdr"><span style="flex:1"></span><span class="permcol">use</span><span class="permcol">config</span></div>';
    cats[cat].forEach(m=>{
      const e=eff.modules[m.id]||{};
      h+='<div class="permrow"><span style="flex:1">'+esc(m.name)+'</span>'+
         '<span class="permcol"><input type="checkbox" class="pUse" data-id="'+m.id+'"'+(e.use?' checked':'')+'></span>'+
         '<span class="permcol"><input type="checkbox" class="pCfg" data-id="'+m.id+'"'+(e.config?' checked':'')+(cfgTier?'':' disabled')+'></span></div>';
    });
    h+='</div>';
  });
  h+='</div>';
  $('permsBody').innerHTML=h;
  // initialise master checkboxes from effective use_all/config_all then sync disabled state
  $('pUseAll').checked=!!eff.use_all; $('pCfgAll').checked=!!eff.config_all;
  permMasterSync();
  $('permsScrim').classList.add('open');
}
function pToggle(id,label,on){ return '<label class="rrow"><input type="checkbox" id="'+id+'"'+(on?' checked':'')+' style="width:auto"> '+esc(label)+'</label>'; }
function permMasterSync(){
  const ua=$('pUseAll').checked, ca=$('pCfgAll').checked;
  [].forEach.call(document.querySelectorAll('.pUse'),function(c){ c.disabled=ua||ca; if(ua||ca)c.checked=true; });
  [].forEach.call(document.querySelectorAll('.pCfg'),function(c){ if(c.dataset.lock)return; c.disabled=ca|| $('pCfgAll').disabled; if(ca)c.checked=true; });
}
function closePerms(e){ if(!e||e.target.id==='permsScrim') $('permsScrim').classList.remove('open'); }
function gatherPerms(){
  const modules={};
  [].forEach.call(document.querySelectorAll('.pUse'),function(c){ modules[c.dataset.id]=modules[c.dataset.id]||{}; modules[c.dataset.id].use=c.checked; });
  [].forEach.call(document.querySelectorAll('.pCfg'),function(c){ modules[c.dataset.id]=modules[c.dataset.id]||{}; modules[c.dataset.id].config=c.checked; });
  return {use_all:$('pUseAll').checked, config_all:$('pCfgAll').checked,
          console:$('pConsole').checked, lifecycle:$('pLifecycle').checked, modules};
}
async function savePerms(){
  if(!_permsUid)return; $('permsMsg').textContent='Saving…';
  const d=await api('/api/users/'+_permsUid,'POST',{perms:gatherPerms()});
  if(d&&d.error){ $('permsMsg').innerHTML='<span style="color:var(--crash)">'+esc(d.error)+'</span>'; return; }
  $('permsScrim').classList.remove('open'); loadUsers();
}
async function resetPerms(){
  if(!_permsUid)return; if(!confirm('Reset to the role default (full access within the role)?'))return;
  const d=await api('/api/users/'+_permsUid,'POST',{perms:null});
  if(d&&d.error){ alert(d.error); return; }
  $('permsScrim').classList.remove('open'); loadUsers();
}

/* ---- principal gating (owner vs scoped guest) ---- */
async function applyPrincipal(){
  let d; try{ d=await (await fetch('/api/authstatus')).json(); }catch(e){ return; }
  const p=d.principal||'owner';
  // a named non-admin user is gated exactly like a guest link (same scope/capability tiers);
  // an admin user is owner-equivalent (full UI). Anonymous guests unchanged.
  const scoped = (p==='guest') || (p==='user' && !d.is_admin);
  const b=$('guestBadge');
  if(scoped){
    const cap=d.capability||'view';
    document.body.classList.add('guest','guest-'+cap);
    if(b){ b.style.display='inline-flex'; b.textContent=(p==='user')?(d.username+' · '+(d.role||cap)):('Guest · '+cap); }
    // belt-and-suspenders: hide any owner-only control the layout built without the class
    document.querySelectorAll('button[onclick]').forEach(el=>{
      if(/open(Settings|Connection|Boxes|Files|Proxies|Scan|Deploy|Shares|Users)\(|bulk\(/.test(el.getAttribute('onclick')||'')) el.classList.add('owner-only');
    });
  } else if(p==='user' && d.is_admin && b){
    b.style.display='inline-flex'; b.textContent=d.username+' · admin';
  }
}

loadSettings();
applyPrincipal();
refresh();
setInterval(refresh,3000);
// refresh the instant the tab becomes visible / regains focus, so you never
// stare at stale cards after switching back to the dashboard
document.addEventListener('visibilitychange',()=>{ if(!document.hidden) refresh(); });
window.addEventListener('focus',()=>refresh());
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
