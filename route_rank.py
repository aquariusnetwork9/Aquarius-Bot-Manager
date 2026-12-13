"""Route ranking: how good is each proxy's real route to the game server, and which free proxy should a bot get?

Why: every Webshare proxy "works", but they are not equal. Measured from this host to 2b2t, the median round trip
differs a lot between proxies (about 45 ms for the best, 80 ms typical, 130 ms for the worst, the occasional one
far worse), and a proxy can fail in a way that only shows end to end (it accepts the login, then can't reach the
server). Handing proxies out at random throws that difference away; this module measures it and hands out the best.

How it measures: a real Minecraft server-list ping THROUGH the proxy (SOCKS5 or HTTP CONNECT, with the proxy's own
login) to the server, timing the ping/pong exchange: one full round trip host -> proxy -> server and back, the same
path the bot's packets take. The direct line (what prio bots use) is measured the same way. One sample is noisy
(about 20 ms either way, and this host's own line wobbles too), so a route is judged on the median of its recent
samples. A probe moves about 13 KB (the server's status reply), so:
  * a full round (every proxy on the account's active Webshare plans, plus direct) runs every `full_h` hours;
  * a quick round (proxies in use by active 2b2t bots, the best few free ones, a few never-measured ones until all
    are known, plus direct) every `quick_min`.
A round in which the direct probe fails too AND most proxies fail is thrown away: that's this host's internet or
the server being down, not the proxies.

How the numbers are used (only bots whose server is 2b2t, never a bot listed in `exclude`):
  * whenever ABM hands out a proxy (live fixer, 2b2t prio policy, Webshare import "best", ticket-bot deploys), the
    best-ranked free one of the right plan type goes first (of any plan type when the live fixer pools every plan:
    its mix_plans setting);
  * a bot's IP is only ever CHANGED when the bot has nothing to lose and the IP is the problem (the operator's rule:
    "the IP shouldn't be changed unless the bot gets kicked for something unavoidable, and then only once every
    queue session"):
      - right before a start, if its proxy can't reach 2b2t right now, keeps failing, or failed a recent check;
      - right after it got DROPPED through its proxy (connection reset / timed out / closed, read from its console)
        `drop_count` times within `drop_window_min`, while the bot is at the back of the queue anyway (the latest
        drop at most `drop_fresh_min` ago); never for a drop that hit other bots at the same moment (that's 2b2t or
        this host, not the proxy), never sooner than `drop_cooldown_min` after the last such change (`auto_move`);
      - a running bot whose route keeps failing while it can't connect at all (`auto_move`);
    never while a player is connected to the bot, and never just for a better ping, unless `speed_swaps` is on
    (then also: at a start when the proxy is `upgrade_ms` slower than the best free one, and a running bot whose
    route stays at `bad_ms`+ while a free proxy does under half that). At most one running-bot move every
    `move_gap_min` minutes, never the same bot again within `bot_cooldown_h` for those.
Measurements live in <instances.json>.routerank.json (no credentials in it). Python 3.8+ stdlib only, like
manager.py; `mgr` is the manager module, passed in to avoid a circular import.
"""
import base64
import json
import os
import random
import re
import socket
import statistics
import struct
import threading
import time

DEFAULTS = {
    "enabled": False,
    "target": "connect.2b2t.org:25565",   # where the probes go (2b2t.org's SRV record points here)
    "full_h": 6,                          # every proxy on the account
    "quick_min": 15,                      # proxies in use + the best free ones + direct
    "top_n": 8,                           # best free proxies re-checked in every quick round
    "workers": 8,                         # probes at once
    "upgrade_ms": 25,                     # speed_swaps: at a start, swap when this much slower than the best free
    "auto_move": True,                    # give a RUNNING bot a new proxy when it keeps getting dropped / can't connect
    "bad_ms": 150,                        # speed_swaps: far too slow = median at least this AND twice the replacement's
    "move_gap_min": 15,                   # at most one running-bot move per this many minutes
    "bot_cooldown_h": 6,                  # never move the same running bot again sooner than this
    "speed_swaps": False,                 # also change a bot's IP just to get a FASTER route (off: only when it fails)
    "drop_count": 2,                      # this many drops through the same proxy...
    "drop_window_min": 180,               # ...within this long means the proxy is the problem
    "drop_fresh_min": 5,                  # change it only this soon after the latest drop (its queue place is gone)
    "drop_cooldown_min": 60,              # never give the same bot a new proxy this way sooner than this
    "exclude": [],                        # bot names this never touches
    "own_hosts": [],                      # YOUR OWN proxy hosts (e.g. OVH3's tailnet IP): a bot on one is never moved
                                          # off it by ABM; if it can't connect through it, you get an alert instead
}
OWN_FAIL_WINDOW_S = 600                   # own proxy: this many seconds of...
OWN_FAIL_COUNT = 3                        # ...this many failed (re)connects while not connected = alert
OWN_ALERT_REPEAT_S = 3600                 # repeat the alert at most this often while it lasts
SAMPLES_MAX = 12                          # per route
WINDOW_S = 48 * 3600                      # samples older than this don't count
PRUNE_S = 7 * 86400                       # forget a proxy not listed or used for this long
MOVES_MAX = 40
LISTING_TTL_S = 3 * 3600                  # Webshare list cache (a full round always refreshes it; ~5 API calls)
HANDOUT_S = 600                           # a proxy just handed out is off limits to other picks for this long
STATUS_MAX = 1 << 20
PROTOCOL = 769                            # any modern protocol number is fine for a status ping
PROBE_TIMEOUT = 8.0
PRESTART_TIMEOUT = 5.0
TIER = {"good": 0, "new": 1, "unknown": 2, "flaky": 3, "failing": 4}
PLAN_LABELS = {"isp": "Static Residential", "default": "Datacenter", "own": "your own"}

_LOCK = threading.RLock()                 # measurements, handouts (held only briefly, never across network I/O)
_PICK = threading.RLock()                 # pick + verify + write of a proxy: two starts never get the same one
_ROUND = threading.Lock()                 # one measuring round at a time
_RT = {"path": None, "state": None, "listing": [], "listing_t": 0.0, "last_error": "", "handout": {},
       "not_connected": {}, "last_move": 0.0, "moved": {}, "running": None, "due_full": False,
       "login_refused": {},               # bot name -> rounds in a row its own proxy login was refused
       "console": {},                     # bot name -> {(t, kind, detail): via} seen in its console (drop watch)
       "console_since": {},               # bot name -> start time of the run those events belong to
       "drop_check": 0.0, "drop_moved": {}, "drop_nopick": {}, "drop_note": {},
       "own_alert": {}}                   # bot name -> {since, notified, proxy}: can't connect through its own proxy
_DROP_LOCK = threading.Lock()             # one drop check at a time
DROP_CHECK_S = 60                         # how often the consoles are read for drops (local, no network)
GLOBAL_S = 180                            # a drop within this of other bots' disconnects is part of a wave
GLOBAL_BOTS = 2                           # ...when at least this many OTHER bots disconnected then too
CONSOLE_KEEP_S = 6 * 3600                 # console events remembered this long


# ---------------------------------------------------------------------------
# settings + stored measurements
# ---------------------------------------------------------------------------

def settings(cfg):
    """settings.route_rank merged over the defaults (never mutates the config)."""
    raw = (cfg["raw"].get("settings", {}) or {}).get("route_rank", {}) or {}
    st = dict(DEFAULTS)
    st.update({k: raw[k] for k in DEFAULTS if k in raw})
    if not isinstance(st.get("exclude"), list):
        st["exclude"] = []
    if not isinstance(st.get("own_hosts"), list):
        st["own_hosts"] = []
    return st


_RESOLVE_CACHE = {}           # pool host name -> (ip or None, looked up at)
_RESOLVE_TTL_S = 600


def _resolve(host):
    """The IP a pool host name points at (hosts file / DNS), cached 10 min; None if it doesn't resolve."""
    now = time.time()
    hit = _RESOLVE_CACHE.get(host)
    if hit and now - hit[1] < _RESOLVE_TTL_S:
        return hit[0]
    try:
        ip = socket.gethostbyname(host).lower()
    except (OSError, UnicodeError):
        ip = None
    _RESOLVE_CACHE[host] = (ip, now)
    return ip


def own_host_set(cfg):
    """Every host string that means one of the operator's own proxy servers: settings.route_rank.own_hosts, the own
    pool's host names, AND the addresses those names resolve to, so a bot configured with the raw address
    (e.g. ovh4's tailnet IP instead of ovh4-1097) is still recognised as on an own proxy."""
    hosts = {str(x).strip().lower() for x in settings(cfg)["own_hosts"]}
    names = {str(p.get("host") or "").strip().lower() for p in own_pool(cfg)}
    names.discard("")
    hosts |= names
    for n in names:
        ip = _resolve(n)
        if ip and ip != n:
            hosts.add(ip)
    hosts.discard("")
    return hosts


def is_own(cfg, host):
    """Is this proxy host one of the operator's own (settings.route_rank.own_hosts, a host of the own pool, or the
    address one of those resolves to)? A bot on one is never swapped."""
    h = str(host or "").strip().lower()
    return bool(h) and h in own_host_set(cfg)


# ---------------------------------------------------------------------------
# the OWN pool: the operator's own proxies (settings.own_pool), handed out before any Webshare proxy
# ---------------------------------------------------------------------------
# settings.own_pool = [{host, port, user, password, label, type}]. Several proxies may live on one server and port
# range (OVH3: one SOCKS5 per IP, all on its tailnet address), but ABM treats a HOST as one IP everywhere (held,
# handouts, the fixer), so each one gets its own host name (the hosts file maps ovh3-1081 ... to the server).
# A proxy a bot already uses — under its own name, or as <own_hosts address>:<port> — or one a planned proxy points
# at, is never offered again.

def own_pool(cfg):
    raw = (cfg["raw"].get("settings", {}) or {}).get("own_pool")
    return [p for p in raw if isinstance(p, dict) and p.get("host") and p.get("port")] if isinstance(raw, list) else []


def own_entries(mgr, cfg):
    """The own-pool proxies no bot uses (or is planned to use), as listing entries (subtype 'own')."""
    pool = own_pool(cfg)
    if not pool:
        return []
    own_hosts = own_host_set(cfg)
    used_hosts, used_ports = set(), set()

    def note(host, port):
        h = str(host or "").strip().lower()
        used_hosts.add(h)
        if h in own_hosts:
            try:
                used_ports.add(int(port))
            except (TypeError, ValueError):
                pass
    for inst in cfg["instances"]:
        try:
            snap = mgr._proxy_snapshot(inst)
        except Exception:
            snap = None
        if snap and snap.get("host"):
            note(snap["host"], snap.get("port"))
    try:
        for p in mgr.proxy_plans(cfg).values():
            note(p.get("host"), p.get("port"))
    except AttributeError:
        pass
    out = []
    for p in pool:
        try:
            port = int(p["port"])
        except (TypeError, ValueError):
            continue
        if str(p["host"]).lower() in used_hosts or port in used_ports:
            continue
        out.append({"host": str(p["host"]), "port": port, "user": str(p.get("user") or ""),
                    "password": str(p.get("password") or ""), "country": p.get("country") or "US", "valid": True,
                    "subtype": "own", "plan": "own", "type": str(p.get("type") or "SOCKS5"),
                    "label": str(p.get("label") or "")})
    return out


def configure(mgr, cfg, **kw):
    """Persist settings (only known keys, validated). Turning it on starts a full round right away."""
    rr = cfg["raw"].setdefault("settings", {}).setdefault("route_rank", {})
    for k, v in kw.items():
        if k not in DEFAULTS or v is None:
            continue
        if k in ("enabled", "auto_move", "speed_swaps"):
            v = bool(v)
        elif k in ("exclude", "own_hosts"):
            if not isinstance(v, list):
                raise ValueError(f"{k} must be a list")
            v = [str(x).strip() for x in v if str(x).strip()]
        elif k == "target":
            v = str(v).strip()
            _target({"target": v})
        else:
            try:
                v = float(v) if k == "full_h" else int(v)
            except (TypeError, ValueError):
                raise ValueError(f"{k} must be a number")
            lo = {"full_h": 1, "quick_min": 5, "top_n": 0, "workers": 1, "upgrade_ms": 5, "bad_ms": 60,
                  "move_gap_min": 5, "bot_cooldown_h": 1, "drop_count": 1, "drop_window_min": 10,
                  "drop_fresh_min": 1, "drop_cooldown_min": 10}[k]
            if v < lo:
                raise ValueError(f"{k} must be at least {lo}")
        rr[k] = v
    mgr.save_config(cfg)
    if kw.get("enabled"):
        _RT["due_full"] = True
    return status(mgr, cfg)


def _target(st):
    t = str(st.get("target") or DEFAULTS["target"]).strip()
    host, sep, port = t.rpartition(":")
    if not sep:
        host, port = t, "25565"
    try:
        p = int(port)
    except ValueError:
        raise ValueError("target must be host:port")
    if not host or not 1 <= p <= 65535:
        raise ValueError("target must be host:port")
    return host, p


def _state_path(cfg_path):
    return cfg_path + ".routerank.json"


def _state(cfg_path):
    """The measurements, loaded once per config path and kept in memory."""
    with _LOCK:
        if _RT["path"] != cfg_path or _RT["state"] is None:
            data = None
            try:
                with open(_state_path(cfg_path), encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                data = None
            if not isinstance(data, dict) or not isinstance(data.get("routes"), dict):
                data = {"v": 1, "routes": {}, "moves": []}
            data.setdefault("moves", [])
            _RT["path"], _RT["state"] = cfg_path, data
        return _RT["state"]


def _save(mgr, cfg_path):
    with _LOCK:
        text = json.dumps(_state(cfg_path), separators=(",", ":"))
        mgr._atomic_write_text(_state_path(cfg_path), text)


def _key(host, port):
    try:
        return f"{str(host).strip()}:{int(port)}"
    except (TypeError, ValueError):
        return f"{host}:{port}"


def _record(state, key, res, now, meta=None):
    """Add one probe result to a route: [t, ms or None, 'stage: error' or None]. 'p' = last probed."""
    with _LOCK:
        r = state["routes"].setdefault(key, {"s": []})
        r["s"].append([int(now), res.get("ms") if res.get("ok") else None,
                       None if res.get("ok") else (res.get("stage") or "?") + ": " + (res.get("error") or "")[:80]])
        del r["s"][:-SAMPLES_MAX]
        r["p"] = int(now)
        if meta:
            r.update(meta)


# ---------------------------------------------------------------------------
# the probe: one Minecraft server-list ping through a proxy (or direct)
# ---------------------------------------------------------------------------

class _Refused(Exception):
    pass


class _Conn:
    """Tiny buffered reader over a socket."""

    def __init__(self, sock):
        self.s, self.buf = sock, b""

    def _fill(self):
        chunk = self.s.recv(65536)
        if not chunk:
            raise ConnectionError("connection closed")
        self.buf += chunk

    def read(self, n):
        while len(self.buf) < n:
            self._fill()
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def read_until(self, marker, limit=8192):
        while marker not in self.buf:
            if len(self.buf) > limit:
                raise ConnectionError("reply too long")
            self._fill()
        i = self.buf.index(marker) + len(marker)
        out, self.buf = self.buf[:i], self.buf[i:]
        return out

    def varint(self):
        n = shift = 0
        for _ in range(5):
            b = self.read(1)[0]
            n |= (b & 0x7F) << shift
            if not b & 0x80:
                return n
            shift += 7
        raise ValueError("bad varint")


def _varint(n):
    n &= 0xFFFFFFFF
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _packet(pid, payload=b""):
    body = _varint(pid) + payload
    return _varint(len(body)) + body


def _socks5(c, user, password, th, tp, res):
    s = c.s
    s.sendall(b"\x05\x02\x00\x02" if user else b"\x05\x01\x00")
    ver, method = c.read(2)
    if ver != 5:
        raise ConnectionError("not a SOCKS5 proxy")
    if method == 2:
        if not user:
            raise _Refused("the proxy wants a login and the bot has none")
        u, p = str(user).encode()[:255], str(password or "").encode()[:255]
        s.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
        if c.read(2)[1] != 0:
            raise _Refused("login refused")
    elif method != 0:
        raise _Refused("no login method the proxy accepts")
    res["stage"] = "tunnel"
    hb = th.encode()[:255]
    s.sendall(b"\x05\x01\x00\x03" + bytes([len(hb)]) + hb + struct.pack(">H", tp))
    rep = c.read(4)
    if rep[1] != 0:
        raise ConnectionError(f"the proxy could not reach the server (SOCKS5 code {rep[1]})")
    atyp = rep[3]
    c.read(4 + 2 if atyp == 1 else 16 + 2 if atyp == 4 else c.read(1)[0] + 2)


def _http_connect(c, user, password, th, tp, res):
    req = f"CONNECT {th}:{tp} HTTP/1.1\r\nHost: {th}:{tp}\r\n"
    if user:
        tok = base64.b64encode(f"{user}:{password or ''}".encode()).decode()
        req += f"Proxy-Authorization: Basic {tok}\r\n"
    c.s.sendall((req + "\r\n").encode())
    head = c.read_until(b"\r\n\r\n")
    parts = head.split(b" ", 2)
    code = parts[1] if len(parts) > 1 else b"?"
    if code in (b"401", b"403", b"407"):
        raise _Refused(f"login refused (HTTP {code.decode(errors='replace')})")
    res["stage"] = "tunnel"
    if code != b"200":
        raise ConnectionError(f"the proxy could not reach the server (HTTP {code.decode(errors='replace')})")


def probe(proxy_host, proxy_port, ptype, user, password, target, timeout=PROBE_TIMEOUT):
    """One server-list ping to `target` (host, port) through the proxy; proxy_host None = direct.
    -> {ok, ms, stage, error}; ms is the ping/pong round trip. Never raises."""
    th, tp = target
    res = {"ok": False, "ms": None, "stage": "connect", "error": None}
    s = None
    try:
        if proxy_host:
            s = socket.create_connection((str(proxy_host), int(proxy_port)), timeout=timeout)
        else:
            s = socket.create_connection((th, int(tp)), timeout=timeout)
        s.settimeout(timeout)
        c = _Conn(s)
        if proxy_host:
            res["stage"] = "login"
            if str(ptype or "SOCKS5").upper().startswith("SOCKS"):
                _socks5(c, user, password, th, int(tp), res)
            else:
                _http_connect(c, user, password, th, int(tp), res)
        res["stage"] = "status"
        hb = th.encode()
        hs = _varint(PROTOCOL) + _varint(len(hb)) + hb + struct.pack(">H", int(tp)) + _varint(1)
        s.sendall(_packet(0, hs) + _packet(0))
        n = c.varint()
        if n <= 0 or n > STATUS_MAX:
            raise ValueError("not a Minecraft server reply")
        if c.read(n)[:1] != b"\x00":
            raise ValueError("not a Minecraft status reply")
        res["stage"] = "ping"
        tok = random.getrandbits(62)
        t0 = time.perf_counter()
        s.sendall(_packet(1, struct.pack(">q", tok)))
        n = c.varint()
        pong = c.read(n) if 0 < n < 64 else b""
        t1 = time.perf_counter()
        if pong[:1] != b"\x01" or len(pong) < 9 or struct.unpack(">q", pong[1:9])[0] != tok:
            raise ValueError("bad pong")
        res.update(ok=True, ms=round((t1 - t0) * 1000.0, 1), stage="done")
    except socket.timeout:
        res["error"] = "timed out"
    except _Refused as e:
        res["stage"], res["error"] = "login", str(e)
    except (OSError, ValueError, ConnectionError, IndexError, struct.error) as e:
        res["error"] = (str(e) or type(e).__name__)[:120]
    finally:
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
    return res


# ---------------------------------------------------------------------------
# judging a route from its samples
# ---------------------------------------------------------------------------

def stats(samples, now=None):
    """Verdict from a route's samples [[t, ms|None, error|None], ...]:
    {n, ok, fails4, ms (median), jitter (median absolute deviation), score, state, last_ok, last_error}.
    state: unknown (no samples) | new (1-2 good samples) | good (3+ good, no failure in the last 4) |
           flaky (a failure in the last 4) | failing (3 of the last 4 failed incl. the latest, or nothing ever got
           through in 2+ tries). score = median + half the jitter + a heavy penalty per recent failure (lower = better)."""
    now = now or time.time()
    rec = [s for s in (samples or []) if isinstance(s, (list, tuple)) and len(s) >= 2 and now - s[0] <= WINDOW_S]
    rec = rec[-SAMPLES_MAX:]
    oks = [float(s[1]) for s in rec if s[1] is not None]
    last4, last8 = rec[-4:], rec[-8:]
    f4 = sum(1 for s in last4 if s[1] is None)
    f8 = sum(1 for s in last8 if s[1] is None)
    out = {"n": len(rec), "ok": len(oks), "fails4": f4, "ms": None, "jitter": None, "score": None,
           "state": "unknown", "last_ok": (rec[-1][1] is not None) if rec else None,
           "last_error": next((s[2] for s in reversed(rec) if s[1] is None and len(s) > 2), None)}
    if oks:
        med = statistics.median(oks)
        jit = statistics.median([abs(x - med) for x in oks]) if len(oks) >= 2 else 0.0
        out["ms"], out["jitter"] = round(med, 1), round(jit, 1)
        out["score"] = round(med + 0.5 * jit + 400.0 * f8 / max(1, len(last8)), 1)
    if not rec:
        out["state"] = "unknown"
    elif (len(last4) >= 3 and f4 >= 3 and not out["last_ok"]) or (not oks and len(rec) >= 2):
        out["state"] = "failing"
    elif f4:
        out["state"] = "flaky"
    elif len(oks) >= 3:
        out["state"] = "good"
    else:
        out["state"] = "new"
    return out


def _route_stats(state, key, now=None):
    return stats((state["routes"].get(key) or {}).get("s", []), now)


def _rank_key(state, now):
    def k(e):
        s = _route_stats(state, _key(e.get("host"), e.get("port")), now)
        bad = s["state"] in ("flaky", "failing")
        return (bad, 0 if e.get("subtype") == "own" else 1, TIER[s["state"]], s["score"] if s["score"] is not None else 1e9)
    return k


def order(mgr, cfg, entries, keep=()):
    """Best route first: the given proxy entries (dicts with host/port) ranked by measured route quality — good
    (confident) ones by score, then barely measured ones, then never measured (random among themselves), then
    flaky, then failing. A proxy this module handed out in the last few minutes is dropped (another bot is about
    to own it) unless it is in `keep` (the asking bot's own). Ranking off: just shuffled, the old behaviour.
    Never raises."""
    lst = list(entries or [])
    random.shuffle(lst)
    try:
        if not settings(cfg)["enabled"]:
            lst.sort(key=lambda e: 0 if e.get("subtype") == "own" else 1)    # own pool first, even unranked
            return lst
        now = time.time()
        with _LOCK:
            state = _state(cfg["path"])
            recent = {h for h, t in _RT["handout"].items() if now - t < HANDOUT_S} - {str(h) for h in keep}
            lst = [e for e in lst if str(e.get("host")) not in recent]
            lst.sort(key=_rank_key(state, now))
    except Exception as e:
        print(f"[route-rank] ranking skipped: {type(e).__name__}: {e}")
    return lst


def _handout(host):
    with _LOCK:
        now = time.time()
        for h, t in list(_RT["handout"].items()):
            if now - t > HANDOUT_S:
                _RT["handout"].pop(h, None)
        _RT["handout"][str(host)] = now


# ---------------------------------------------------------------------------
# what exists: the account's proxies (with logins, memory only) and the bots
# ---------------------------------------------------------------------------

def _listing(mgr, cfg, force=False):
    """Every proxy ABM can hand out: the account's ACTIVE Webshare plans (cached for LISTING_TTL_S) plus the own
    pool's free proxies (fresh every call) -> [{host, port, user, password, country, valid, subtype, plan}].
    Logins are never written anywhere by this module."""
    try:
        own = own_entries(mgr, cfg)
    except Exception as e:
        print(f"[route-rank] own pool skipped: {type(e).__name__}: {e}")
        own = []
    try:
        return _webshare_listing(mgr, cfg, force) + own
    except Exception:
        if own:
            return own                           # Webshare down or empty: the own pool still works
        raise


def _webshare_listing(mgr, cfg, force=False):
    """Every proxy on the account's ACTIVE Webshare plans, cached in memory for LISTING_TTL_S."""
    now = time.time()
    with _LOCK:
        if not force and _RT["listing"] and now - _RT["listing_t"] < LISTING_TTL_S:
            return list(_RT["listing"])
    token = mgr._webshare_token(cfg)
    if not token:
        raise ValueError("no Webshare API token saved")
    out, seen = [], set()
    for p in mgr.webshare_list_plans(token):
        if p.get("status") != "active":
            continue
        for e in mgr.webshare_fetch(token, valid_only=False, plan_id=p["id"]):
            k = _key(e.get("host"), e.get("port"))
            if k in seen:
                continue
            seen.add(k)
            out.append(dict(e, subtype=p.get("subtype"), plan=p.get("id")))
    if not out:
        raise ValueError("Webshare listed no proxies")
    with _LOCK:
        _RT["listing"], _RT["listing_t"] = out, now
    return list(out)


def _bot_view(mgr, inst):
    """{server, prio, proxy: snapshot} from the bot's config in one read, or None without a proxy field."""
    text, _ = mgr.read_instance_config(inst)
    if not text:
        return None
    data = json.loads(text)
    paths = mgr._find_proxy_paths(data)
    if not paths:
        return None
    snap = {k: (mgr._dig(data, paths[k]) if k in paths else None)
            for k in ("host", "port", "user", "password", "type", "enabled")}
    snap["host"] = str(snap["host"]) if snap["host"] else None
    try:
        snap["port"] = int(snap["port"])
    except (TypeError, ValueError):
        pass
    snap["user"] = str(snap["user"] or "")
    snap["password"] = str(snap["password"] or "")
    snap["has_type"] = "type" in paths
    auth = data.get("authentication") if isinstance(data.get("authentication"), dict) else {}
    client = data.get("client") if isinstance(data.get("client"), dict) else {}
    srv = client.get("server") if isinstance(client.get("server"), dict) else {}
    srv_bind = (data.get("server") or {}).get("bind") if isinstance(data.get("server"), dict) else None
    return {"server": srv.get("address"), "prio": auth.get("prio") is True, "proxy": snap,
            "bind_port": (srv_bind or {}).get("port") if isinstance(srv_bind, dict) else None}


def _on_proxy(mgr, view):
    p = (view or {}).get("proxy") or {}
    return p.get("enabled") is not False and mgr._proxy_usable(p)


def _held(mgr, cfg, except_name=None):
    """Hosts any instance's config holds (enabled or not: a direct prio bot keeps its proxy reserved)."""
    held = set()
    for inst in cfg["instances"]:
        if except_name and inst.get("name") == except_name:
            continue
        try:
            s = mgr._proxy_snapshot(inst)
        except Exception:
            s = None
        if s and s.get("host"):
            held.add(str(s["host"]))
    return held


def _candidates(mgr, cfg, listing, subtype, except_name=None, own_host=None):
    """Free, valid proxies of `subtype`, best route first (see order). The asking bot's own proxy counts as free
    (keeping it is always an option)."""
    held = _held(mgr, cfg, except_name)
    free = [e for e in listing if e.get("valid") is not False and str(e.get("host")) not in held
            and (subtype is None or e.get("subtype") == subtype)]
    return order(mgr, cfg, free, keep=(own_host,) if own_host else ())


def _subtype_of(entry, snap):
    if entry and entry.get("subtype"):
        return entry["subtype"]
    return "isp" if "residential" in str((snap or {}).get("user") or "").lower() else "default"


def _want_sub(mgr, cfg, entry, snap):
    """The plan type a bot's replacement must have: None (any) when the live fixer pools every plan (its mix_plans
    setting: the operator doesn't care which plan is used), otherwise the bot's own plan type."""
    try:
        if mgr.proxyfix_settings(cfg).get("mix_plans"):
            return None
    except Exception:
        pass
    return _subtype_of(entry, snap)


def _player_connected(mgr, inst, bind_port):
    """True when something holds an established connection INTO the bot's Minecraft port (a player is on it)."""
    try:
        import psutil
        p = int(bind_port)
        for c in psutil.net_connections("tcp"):
            if c.status == psutil.CONN_ESTABLISHED and c.laddr and c.laddr.port == p and c.raddr:
                return True
    except Exception:
        return False
    return False


def _connected(mgr, inst):
    try:
        if mgr.bot_link(inst) is True:
            return True
        return mgr.connection_state(inst, "running").get("state") in ("online", "in-queue")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# measuring rounds
# ---------------------------------------------------------------------------

def _measure(jobs, st):
    """jobs: {key: (host|None, port, type, user, password)} -> {key: result}"""
    from concurrent.futures import ThreadPoolExecutor
    target = _target(st)

    def one(item):
        k, (h, p, ty, u, pw) = item
        return k, probe(h, p, ty, u, pw, target)

    workers = max(1, min(int(st.get("workers") or 8), 16))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return dict(ex.map(one, list(jobs.items())))


def run_round(mgr, cfg_path, kind="quick", measure=None, listing=None, now=None):
    """One measuring round ('full' or 'quick'). Records the samples and returns a summary. Never changes a bot."""
    measure = measure or _measure
    cfg = mgr.load_config(cfg_path)
    st = settings(cfg)
    now = now or time.time()
    t0 = time.time()
    jobs, meta, err = {}, {}, ""
    try:
        listing = listing if listing is not None else _listing(mgr, cfg, force=(kind == "full"))
    except Exception as e:
        listing, err = [], f"Webshare list unavailable ({e}) — measured only the bots' own proxies"
    by_key = {_key(e["host"], e["port"]): e for e in listing if e.get("host")}
    # the proxies active 2b2t bots use, probed exactly the way the bot uses them (its own type and login)
    bots_on, own_login = {}, {}
    for inst in cfg["instances"]:
        try:
            v = _bot_view(mgr, inst)
            if v is None or not mgr._is_2b2t(v["server"]) or not _on_proxy(mgr, v):
                continue
            if not (inst.get("autostart") or mgr.instance_status(inst) == "running"):
                continue
        except Exception:
            continue
        p = v["proxy"]
        k = _key(p["host"], p["port"])
        jobs[k] = (p["host"], p["port"], p.get("type") or "SOCKS5", p["user"], p["password"])
        bots_on.setdefault(k, []).append(inst["name"])
        e = by_key.get(k)
        own_login[k] = bool(e) and (p["user"], p["password"]) != (e.get("user") or "", e.get("password") or "")
    if kind == "full":
        for k, e in by_key.items():
            if k not in jobs:
                jobs[k] = (e["host"], e["port"], "SOCKS5", e.get("user") or "", e.get("password") or "")
    else:
        with _LOCK:
            state = _state(cfg_path)
        free = [e for e in listing if e.get("valid") is not False and str(e.get("host")) not in _held(mgr, cfg)]
        # the best few by score alone, confident or not: a lucky first sample is confirmed (or not) within a few
        # rounds, and a proxy that has settled to mediocre makes room for the next promising one
        scored = []
        for e in free:
            s = _route_stats(state, _key(e["host"], e["port"]), now)
            if s["state"] in ("good", "new") and s["score"] is not None:
                scored.append((s["score"], e))
        scored.sort(key=lambda x: x[0])
        picked = 0
        for _, e in scored:
            if picked >= int(st["top_n"]):
                break
            k = _key(e["host"], e["port"])
            if k in jobs:
                continue
            jobs[k] = (e["host"], e["port"], "SOCKS5", e.get("user") or "", e.get("password") or "")
            picked += 1
        # IPs never measured yet (a new plan, IPs Webshare just swapped): up to top_n more per round until every one
        # is known, so the best IP can be a new one long before the next full round
        fresh = 0
        for e in free:
            if fresh >= int(st["top_n"]):
                break
            k = _key(e["host"], e["port"])
            if k in jobs or _route_stats(state, k, now)["state"] != "unknown":
                continue
            jobs[k] = (e["host"], e["port"], "SOCKS5", e.get("user") or "", e.get("password") or "")
            fresh += 1
        # the best few of every other plan type too (a static residential bot is only ever given one of those)
        for sub in {e.get("subtype") for e in listing} - {"default", None}:
            for e in [x for x in free if x.get("subtype") == sub][:3]:
                k = _key(e["host"], e["port"])
                jobs.setdefault(k, (e["host"], e["port"], "SOCKS5", e.get("user") or "", e.get("password") or ""))
    for k, e in by_key.items():
        meta[k] = {"c": e.get("country"), "sub": e.get("subtype"), "plan": e.get("plan"), "seen": int(now)}
    jobs["direct"] = (None, None, None, None, None)
    results = measure(jobs, st)
    # a bot whose OWN login is refused while Webshare lists another one for that proxy: that's the bot's problem, not
    # the proxy's. Check the proxy with the listed login and record THAT; the refusal is counted against the bot.
    recheck = {k: (by_key[k]["host"], by_key[k]["port"], "SOCKS5", by_key[k].get("user") or "",
                   by_key[k].get("password") or "")
               for k, r in results.items() if own_login.get(k) and not r.get("ok") and r.get("stage") == "login"}
    if recheck:
        results.update(measure(recheck, st))
    with _LOCK:
        for k, names in bots_on.items():
            for n in names:
                _RT["login_refused"][n] = (_RT["login_refused"].get(n, 0) + 1) if k in recheck else 0
    proxy_res = [r for k, r in results.items() if k != "direct"]
    failed = sum(1 for r in proxy_res if not r.get("ok"))
    direct_ok = bool((results.get("direct") or {}).get("ok"))
    discarded = bool((not direct_ok) and proxy_res and failed >= max(1, len(proxy_res) // 2))
    summary = {"t": int(now), "kind": kind, "probes": len(results), "failed": failed + (0 if direct_ok else 1),
               "direct_ok": direct_ok, "discarded": bool(discarded), "secs": round(time.time() - t0, 1)}
    with _LOCK:
        state = _state(cfg_path)
        if discarded:
            err = (f"round thrown away: the direct line failed too and {failed} of {len(proxy_res)} proxies "
                   f"failed — this host's internet or the server was down, not the proxies")
        else:
            for k, r in results.items():
                _record(state, k, r, now, meta.get(k))
        for k, m in meta.items():
            state["routes"].setdefault(k, {"s": []}).update(m)
        for k in [k for k, r in state["routes"].items() if k != "direct"
                  and now - max(r.get("seen", 0), r.get("p", 0)) > PRUNE_S]:
            state["routes"].pop(k, None)
        state["last_quick"] = int(now)
        if kind == "full":
            state["last_full"] = int(now)
        state["last_round"] = summary
        _RT["last_error"] = err
    _save(mgr, cfg_path)
    return summary


# ---------------------------------------------------------------------------
# picking a proxy, and swapping before a start
# ---------------------------------------------------------------------------

def _verified_pick(mgr, cfg, cands, st, tries=4, timeout=PRESTART_TIMEOUT, probe_fn=None, now=None):
    """The first of the best (good) candidates that gets through to the server right now. Each try is also a
    sample. -> (entry, probe result) or (None, None)."""
    probe_fn = probe_fn or probe
    target = _target(st)
    now = now or time.time()
    state = _state(cfg["path"])
    good = [e for e in cands if _route_stats(state, _key(e["host"], e["port"]), now)["state"] == "good"]
    for e in good[:tries]:
        r = probe_fn(e["host"], e["port"], "SOCKS5", e.get("user") or "", e.get("password") or "", target, timeout)
        _record(state, _key(e["host"], e["port"]), r, time.time())
        if r.get("ok"):
            return e, r
        if r.get("stage") == "login":
            _RT["listing_t"] = 0.0              # the cached logins may be out of date: list again next time
    return None, None


def _change_for(mgr, cfg, entry, snap):
    fx = mgr.proxyfix_settings(cfg)
    if entry.get("subtype") == "own":            # own pool: always its own login and type (OVH3: SOCKS5 only)
        return {"host": entry["host"], "port": int(entry["port"]), "user": entry.get("user") or "",
                "password": entry.get("password") or "", "enabled": True, "ptype": entry.get("type") or "SOCKS5"}
    clear = fx.get("auth") == "ip"
    return {"host": entry["host"], "port": int(entry["port"]),
            "user": "" if clear else (entry.get("user") or ""), "password": "" if clear else (entry.get("password") or ""),
            "enabled": True, "ptype": None if (snap or {}).get("has_type") else (fx.get("ptype") or "HTTP")}


def _log_move(mgr, cfg_path, row):
    with _LOCK:
        state = _state(cfg_path)
        state["moves"].append(row)
        del state["moves"][:-MOVES_MAX]
    _save(mgr, cfg_path)


def decide_prestart(cur, cand, live_ok, upgrade_ms, speed=False):
    """Pure: should a bot that is about to start leave its current proxy? -> reason string or None.
    cur/cand: stats() of the current proxy and the best free candidate (cand may be None); live_ok: the fresh probe
    of the current proxy just now (None = not probed). Only a proxy that fails is left, unless `speed` (the
    speed_swaps setting) also allows leaving a working one for a clearly faster one."""
    if cand is None or cand["state"] != "good":
        return None
    if live_ok is False:
        return "its proxy can't reach 2b2t right now"
    if cur["state"] == "failing":
        return "its proxy keeps failing to reach 2b2t"
    if cur["state"] == "flaky":
        return "its proxy failed recent checks"
    if speed and cur["state"] == "good" and cur["ms"] is not None and cand["ms"] is not None \
            and cur["ms"] - cand["ms"] >= upgrade_ms:
        return f"a free proxy is faster ({cand['ms']:.0f} ms vs {cur['ms']:.0f} ms)"
    return None


def prestart(mgr, inst, probe_fn=None):
    """Before a start (the bot is stopped, so a plain config edit is safe): don't launch a 2b2t bot on a bad route
    when a better free proxy is there. Never blocks the start: any problem -> it starts as configured."""
    path = mgr._MGR_CFG_PATH[0]
    if not path:
        return None
    try:
        cfg = mgr.load_config(path)
        st = settings(cfg)
        name = inst.get("name")
        me = cfg["by_name"].get(name)
        if not st["enabled"] or not me or name in st["exclude"] or mgr.instance_status(me) == "running":
            return None
        v = _bot_view(mgr, me)
        if v is None or not mgr._is_2b2t(v["server"]) or not _on_proxy(mgr, v):
            return None
        snap = v["proxy"]
        if is_own(cfg, snap.get("host")):
            return None                         # your own proxy: never swapped
        listing = _listing(mgr, cfg)
        by_key = {_key(e["host"], e["port"]): e for e in listing if e.get("host")}
        key = _key(snap["host"], snap["port"])
        entry = by_key.get(key)
        if entry is None:
            return None                         # not one of this account's Webshare proxies: hands off
        probe_fn = probe_fn or probe
        target = _target(st)
        now = time.time()
        live = probe_fn(snap["host"], snap["port"], snap.get("type") or "SOCKS5", snap["user"], snap["password"],
                        target, PRESTART_TIMEOUT)
        if not live.get("ok"):
            d = probe_fn(None, None, None, None, None, target, PRESTART_TIMEOUT)
            if not d.get("ok"):
                return None                     # this host can't reach 2b2t at all: no verdict on the proxy
        state = _state(path)
        own_login = (snap["user"], snap["password"]) != (entry.get("user") or "", entry.get("password") or "")
        if live.get("ok") or live.get("stage") != "login" or not own_login:
            _record(state, key, live, now)      # (a refused login that isn't Webshare's isn't the proxy's fault)
        cur = _route_stats(state, key, now)
        # a bot that sat stopped has few samples of its proxy (only full rounds measure it): take the few more a
        # verdict needs right now, a fraction of a second each
        extra = 0
        while live.get("ok") and cur["ok"] < 3 and extra < 2:
            extra += 1
            r = probe_fn(snap["host"], snap["port"], snap.get("type") or "SOCKS5", snap["user"], snap["password"],
                         target, PRESTART_TIMEOUT)
            _record(state, key, r, time.time())
            cur = _route_stats(state, key, time.time())
            if not r.get("ok"):
                break
        with _PICK:                             # pick + verify + write: two starts never get the same proxy
            cands = _candidates(mgr, cfg, listing, _want_sub(mgr, cfg, entry, snap), except_name=name,
                                own_host=snap["host"])
            cand_stats = _route_stats(state, _key(cands[0]["host"], cands[0]["port"]), now) if cands else None
            why = decide_prestart(cur, cand_stats, live.get("ok"), float(st["upgrade_ms"]), speed=st["speed_swaps"])
            refused = not live.get("ok") and live.get("stage") == "login" and own_login
            if why and refused:
                why = "the proxy refused the bot's login"
            pick = None
            if why:
                pick, _ = _verified_pick(mgr, cfg, cands, st, probe_fn=probe_fn, now=now)
            new = _route_stats(state, _key(pick["host"], pick["port"]), now) if pick else None
            if pick and why.startswith("a free proxy is faster") and \
                    (new["ms"] is None or cur["ms"] - new["ms"] < float(st["upgrade_ms"])):
                pick = None                     # the pick that answered just now isn't actually the big upgrade
            same = pick is not None and _key(pick["host"], pick["port"]) == key
            if same and refused:
                why = "the proxy refused the bot's login — switched to the login Webshare lists (same IP)"
            if pick is None or (same and not refused):
                _save(mgr, path)
                return None
            mgr.set_proxy(me, **_change_for(mgr, cfg, pick, snap))
            _handout(pick["host"])
        row = {"t": int(now), "name": name, "old": key, "new": _key(pick["host"], pick["port"]), "at": "start",
               "why": why, "old_ms": cur["ms"], "new_ms": new["ms"]}
        _log_move(mgr, path, row)
        print(f"[route-rank] {name}: {row['old']} -> {row['new']} before start ({why})")
        try:
            mgr.notify_event(cfg, "watchdog", f"📶 better route: {name}",
                             f"{name}: proxy {row['old']} → {row['new']} before starting ({why})", bot=name)
        except Exception:
            pass
        return why
    except Exception as e:
        print(f"[route-rank] {inst.get('name')}: pre-start check skipped ({type(e).__name__}: {e})")
        return None


# ---------------------------------------------------------------------------
# moving a running bot off a clearly bad proxy
# ---------------------------------------------------------------------------

def decide_move(cur, cand, connected, not_connected_count, bad_ms, speed=False):
    """Pure: should a RUNNING bot be moved off its proxy? -> reason string or None.
    Failing route: only once the bot has also been unable to connect on two checks in a row (a bot that is connected
    through the proxy is working, whatever the probe says). Slow (only with `speed`, the speed_swaps setting: moving
    a working bot restarts it and costs its queue place): a confident median of `bad_ms`+ while a good free proxy
    does under half of it."""
    if cand is None or cand["state"] != "good":
        return None
    if cur["state"] == "failing" and connected is False and not_connected_count >= 2:
        return "its route to 2b2t keeps failing and the bot can't connect"
    if speed and cur["state"] == "good" and cur["ok"] >= 4 and cur["ms"] is not None and cand["ms"] is not None \
            and cur["ms"] >= bad_ms and cur["ms"] >= 2 * cand["ms"]:
        return f"its route is far too slow ({cur['ms']:.0f} ms; a free proxy does {cand['ms']:.0f} ms)"
    return None


def evaluate_moves(mgr, cfg_path, probe_fn=None, now=None, player_fn=None, connected_fn=None):
    """After a measuring round: move at most ONE running 2b2t bot off a clearly bad proxy. Holds the proxy fixer's
    ownership for the change, so the fixer, the prio policy and this never change bots at the same time."""
    cfg = mgr.load_config(cfg_path)
    st = settings(cfg)
    now = now or time.time()
    player_fn = player_fn or _player_connected
    connected_fn = connected_fn or _connected
    if not st["enabled"]:
        return None
    try:
        listing = _listing(mgr, cfg)
    except Exception:
        return None
    by_key = {_key(e["host"], e["port"]): e for e in listing if e.get("host")}
    rows = []
    for inst in cfg["instances"]:
        name = inst["name"]
        try:
            if name in st["exclude"] or mgr.instance_status(inst) != "running":
                _RT["not_connected"].pop(name, None)
                continue
            v = _bot_view(mgr, inst)
            if v is None or not mgr._is_2b2t(v["server"]) or not _on_proxy(mgr, v):
                continue
        except Exception:
            continue
        key = _key(v["proxy"]["host"], v["proxy"]["port"])
        if key not in by_key or is_own(cfg, v["proxy"]["host"]):
            continue                            # not one of this account's Webshare proxies / your own: hands off
        conn = connected_fn(mgr, inst)
        _RT["not_connected"][name] = (_RT["not_connected"].get(name, 0) + 1) if conn is False else 0
        with _LOCK:
            cur = _route_stats(_state(cfg_path), key, now)
        rows.append((cur.get("score") if cur.get("score") is not None else 1e9, name, inst, v, key, conn))
    if not st["auto_move"] or now - _RT["last_move"] < float(st["move_gap_min"]) * 60:
        return None
    owner = mgr._pf_claim()
    if owner is None:
        return None                             # the fixer or prio policy is changing bots right now
    try:
        for _, name, inst, v, key, conn in sorted(rows, key=lambda r: -r[0]):
            if now - _RT["moved"].get(name, -1e12) < float(st["bot_cooldown_h"]) * 3600:
                continue
            if now - mgr._PROXYFIX_RT["bot_fixed"].get(name, -1e12) < float(st["bot_cooldown_h"]) * 3600:
                continue
            entry = by_key[key]
            state = _state(cfg_path)
            cur = _route_stats(state, key, now)
            if _RT["login_refused"].get(name, 0) >= 3:
                cur = dict(cur, state="failing")    # the proxy works, but not with this bot's login
            cands = _candidates(mgr, cfg, listing, _want_sub(mgr, cfg, entry, v["proxy"]), except_name=name,
                                own_host=v["proxy"]["host"])
            cand = _route_stats(state, _key(cands[0]["host"], cands[0]["port"]), now) if cands else None
            why = decide_move(cur, cand, conn, _RT["not_connected"].get(name, 0), float(st["bad_ms"]),
                              speed=st["speed_swaps"])
            if not why:
                continue
            if v.get("bind_port") and player_fn(mgr, inst, v["bind_port"]):
                print(f"[route-rank] {name}: would move ({why}) but a player is connected — next check")
                continue
            with _PICK:                         # the pick is reserved (handout) before the slow stop/start below
                pick, _ = _verified_pick(mgr, cfg, cands, st, probe_fn=probe_fn, now=now)
                if pick is None:
                    continue
                if _key(pick["host"], pick["port"]) == key:
                    if not _RT["login_refused"].get(name):
                        continue
                    # its own proxy is still the best: only its login is wrong — keep the IP, take Webshare's login
                    why = "the proxy refused the bot's login — switched to the login Webshare lists (same IP)"
                new = _route_stats(state, _key(pick["host"], pick["port"]), now)
                if why.startswith("its route is far too slow") and (new["ms"] is None or cur["ms"] < 2 * new["ms"]):
                    continue
                snap = mgr._proxy_snapshot(inst)
                if not snap or _key(snap.get("host"), snap.get("port")) != key:
                    continue                    # changed under us
                if str(pick["host"]) in _held(mgr, mgr.load_config(cfg_path), except_name=name):
                    continue                    # someone took it meanwhile
                _handout(pick["host"])
            outcome, restarted, note = mgr._pf_apply(cfg, inst, snap, _change_for(mgr, cfg, pick, snap), True, owner)
            row = {"t": int(now), "name": name, "old": key, "new": _key(pick["host"], pick["port"]), "at": "running",
                   "why": why, "old_ms": cur["ms"], "new_ms": new["ms"], "restarted": restarted}
            if outcome != "changed":
                row["error"] = note or outcome
                _log_move(mgr, cfg_path, row)
                return row
            _RT["moved"][name] = now
            _RT["last_move"] = now
            mgr._PROXYFIX_RT["bot_fixed"][name] = now
            _RT["not_connected"].pop(name, None)
            _RT["login_refused"].pop(name, None)
            _log_move(mgr, cfg_path, row)
            print(f"[route-rank] moved {name}: {row['old']} -> {row['new']} ({why})")
            try:
                mgr.notify_event(cfg, "watchdog", f"📶 proxy moved: {name}",
                                 f"{name}: {row['old']} → {row['new']} ({why})" + (" — restarted" if restarted else ""),
                                 bot=name)
            except Exception:
                pass
            return row
    finally:
        mgr._pf_release(owner)
    return None


# ---------------------------------------------------------------------------
# a new proxy right after a bot keeps getting DROPPED through its proxy
# ---------------------------------------------------------------------------
# A proxy can pass every probe (it logs in, it reaches the server, its ping is fine) and still cut the bot's long-lived
# connection every few tens of minutes. Only the bot's own console shows that: "Disconnected: Connection reset" over
# and over, through the same proxy, while every other bot stays connected. Each drop costs the bot its queue place,
# so right after one (it's at the back of the queue anyway) is the one moment a new IP costs nothing.
# The operator's rule: "the IP shouldn't be changed unless the bot gets kicked for something unavoidable, and then
# only once every queue session". So: only drops (the route failed under it), only `drop_count` of them through the
# same proxy within `drop_window_min` (one random reset is not the proxy's fault), only within `drop_fresh_min` of the
# latest one, never for a drop that hit other bots at the same moment (2b2t or this host, not the proxy), and at
# most once per `drop_cooldown_min` per bot. A new IP starts its own count (its console starts fresh).
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_LOGLINE = re.compile(r"^[>\s]*\[(\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d)\] \[([^\]]+)\] \[[^\]]+\] ?(.*)$")
_VIA = re.compile(r"^Connected to (?:([^/\s]*)/)?(\S+?):(\d+)!?\s*$")
# the bot's connection failed under it: the kind of kick a different IP can cure
_DROP = re.compile(r"connection reset|reset by peer|timed out|connection closed|closedchannel|closed channel|"
                   r"broken pipe|connection refused|connection abort|was aborted|forcibly closed|no route to host|"
                   r"network is unreachable|lost connection|end of stream", re.I)
# never a drop: a proxy refusing the login (the live fixer's job), this host's DNS, login rate limits, sign-in
# trouble, "already connected", 2b2t restarts and kicks, our own stops, a disconnect someone asked for
_NOT_DROP = re.compile(r"proxyconnect|unknownhost|too fast|already connected|manual|server closed|shutting down|"
                       r"restart|authenticat|login failed|banned|whitelist|kick", re.I)
_BY_HAND = re.compile(r"manual|server closed|shutting down", re.I)


def console_events(text):
    """The connection history in a ZenithProxy console, oldest first: [(t, kind, detail, via)] with kind 'connect'
    (detail: the line) or 'disconnect' (detail: the reason). via = (name, ip, port) of the route the latest
    'Connected to' line named ('/ip:port' through a proxy, 'host/ip:port' direct), or None before any."""
    out, via = [], None
    for raw in str(text or "").splitlines():
        m = _LOGLINE.match(_ANSI.sub("", raw).rstrip())
        if not m or m.group(7) != "Client":
            continue
        try:
            t = time.mktime(tuple(int(m.group(i)) for i in range(1, 7)) + (0, 0, -1))
        except (ValueError, OverflowError):
            continue
        msg = m.group(8).strip()
        v = _VIA.match(msg)
        if v:
            via = (v.group(1) or "", v.group(2), int(v.group(3)))
            out.append((t, "connect", msg[:160], via))
        elif msg.startswith("Disconnected:"):
            out.append((t, "disconnect", msg[len("Disconnected:"):].strip()[:160], via))
    return out


def is_drop(reason):
    """Did the bot's route fail under it (reset, stalled, closed, timed out)? Not a kick, a restart or a refusal."""
    r = str(reason or "")
    return bool(_DROP.search(r)) and not _NOT_DROP.search(r)


def _short(reason):
    r = str(reason or "").strip()
    head = r.split(": ", 1)[0]
    if ": " in r and ("exception" in head.lower() or "." in head):
        r = r.split(": ", 1)[1]
    elif " " not in r and "." in r:
        r = r.rsplit(".", 1)[-1]                 # a bare exception class name
    return r.rstrip(".").lower()[:40] or "dropped"


def _via_proxy(via, snap):
    """Was that connection made through this proxy? No 'Connected to' line seen: yes (a console starts fresh with
    each start, and ABM never changes a running bot's proxy without restarting it)."""
    if via is None:
        return True
    name, ip, port = via
    host = str((snap or {}).get("host") or "").strip().lower()
    try:
        return int(port) == int((snap or {}).get("port")) and host in (str(ip).lower(), str(name).lower())
    except (TypeError, ValueError):
        return False


def _remember(name, events, now, since=None):
    """Merge one console read into what we remember of that bot: a chatty console scrolls past its drops fast."""
    with _LOCK:
        if since is not None and _RT["console_since"].get(name) != since:
            _RT["console"].pop(name, None)       # a new run of the bot: its old events were another session
            _RT["console_since"][name] = since
        mem = _RT["console"].setdefault(name, {})
        for t, kind, detail, via in events:
            if since is None or t >= since - 2:
                mem[(t, kind, detail)] = via
        for k in [k for k in mem if now - k[0] > CONSOLE_KEEP_S]:
            mem.pop(k, None)


def _wave(t, name):
    """How many OTHER bots got disconnected (not by hand) within GLOBAL_S of t."""
    n = 0
    with _LOCK:
        for other, mem in _RT["console"].items():
            if other != name and any(k[1] == "disconnect" and abs(k[0] - t) <= GLOBAL_S and not _BY_HAND.search(k[2])
                                     for k in mem):
                n += 1
    return n


def _own_drops(name, snap, now, window):
    """The bot's drops through THIS proxy within the window that were its own (not part of a wave), oldest first,
    and its latest disconnect of any kind: ([(t, reason)], (t, reason) | None)."""
    with _LOCK:
        mem = sorted(((k[0], k[2], via) for k, via in _RT["console"].get(name, {}).items() if k[1] == "disconnect"),
                     key=lambda e: e[0])
    last = (mem[-1][0], mem[-1][1]) if mem else None
    drops = [(t, r) for t, r, via in mem if now - t <= window and is_drop(r) and _via_proxy(via, snap)
             and _wave(t, name) < GLOBAL_BOTS]
    return drops, last


def _started_at(mgr, inst):
    """When the bot's current run started (its process's creation time), or None."""
    try:
        import psutil
        if getattr(mgr, "IS_WINDOWS", False):
            pid = mgr.platform_win.win_pid_for(inst)
        else:
            s = mgr.session_name(inst)
            pid = mgr._pane_pid(s) if mgr.session_exists(s) else None
        return float(psutil.Process(pid).create_time()) if pid else None
    except Exception:
        return None


def decide_drop(drops, last, now, count, fresh_s):
    """Pure: give the bot a new proxy now? drops: its own drops through its proxy in the window (see _own_drops);
    last: its latest disconnect of any kind. -> reason string or None.
    Retries that fail for other reasons right after a drop ("logging in too fast", "already connected") don't
    matter: the bot is at the back of the queue either way. A disconnect someone asked for does: it stays put."""
    if not drops or last is None or len(drops) < count:
        return None
    if _BY_HAND.search(str(last[1] or "")):
        return None                              # disconnected by hand (or stopped) since: leave it as it is
    if now - drops[-1][0] > fresh_s:
        return None                              # old news: it may be well into a new queue session by now
    reasons = sorted({_short(r) for _, r in drops})
    return f"dropped {len(drops)} times through this proxy ({', '.join(reasons)})"


def _own_proxy_watch(mgr, cfg, views, now, connected_fn=None):
    """Bots on one of YOUR OWN proxies are never moved off it, so if one can't get through, a person has to know:
    not connected + at least OWN_FAIL_COUNT failed (re)connects in the last OWN_FAIL_WINDOW_S (it is retrying and
    failing; a bot that sits disconnected on purpose doesn't retry) -> one alert for all of them, repeated at most
    hourly, and one 'back' message once they connect again."""
    connected_fn = connected_fn or _connected
    failing, back = [], []
    for inst, v in views:
        name = inst["name"]
        p = v.get("proxy") or {}
        if not _on_proxy(mgr, v) or not is_own(cfg, p.get("host")):
            _RT["own_alert"].pop(name, None)
            continue
        with _LOCK:
            alld = sorted(k for k in _RT["console"].get(name, {}) if k[1] == "disconnect")
        discs = [k for k in alld if now - k[0] <= OWN_FAIL_WINDOW_S and not _BY_HAND.search(k[2])]
        by_hand = bool(alld) and bool(_BY_HAND.search(alld[-1][2]))      # disconnected on purpose since: no alarm
        conn = connected_fn(mgr, inst)
        cur = _RT["own_alert"].get(name)
        if conn is False and not by_hand and len(discs) >= OWN_FAIL_COUNT:
            reason = _short(max(discs)[2])
            if cur is None:
                cur = _RT["own_alert"][name] = {"since": now, "notified": 0.0, "proxy": _key(p["host"], p["port"]),
                                                "reason": reason}
            cur["reason"] = reason
            if now - cur["notified"] >= OWN_ALERT_REPEAT_S:
                failing.append(name)
        elif conn is True and cur is not None:
            back.append((name, cur))
            _RT["own_alert"].pop(name, None)
    if failing:
        rows = [f"{n} ({_RT['own_alert'][n]['proxy']}: {_RT['own_alert'][n]['reason']})" for n in failing]
        try:
            mgr.notify_event(cfg, "watchdog", f"⚠ own proxy failing: {', '.join(failing)}",
                             "Can't connect through your own proxy, retrying: " + "; ".join(rows)
                             + ". ABM never moves these bots to another proxy, so check the proxy server "
                               "(e.g. OVH3 and Tailscale).", bot=failing[0] if len(failing) == 1 else None)
        except Exception:
            pass
        for n in failing:
            _RT["own_alert"][n]["notified"] = now
        print(f"[route-rank] own proxy failing: {'; '.join(rows)}")
    for name, cur in back:
        if cur.get("notified"):
            try:
                mgr.notify_event(cfg, "watchdog", f"✅ own proxy working again: {name}",
                                 f"{name} is connected through {cur['proxy']} again "
                                 f"(it couldn't for {int((now - cur['since']) // 60)} min).", bot=name)
            except Exception:
                pass
    return failing


def evaluate_drops(mgr, cfg_path, now=None, logs_fn=None, probe_fn=None, player_fn=None, started_fn=None,
                   connected_fn=None):
    """Read each running 2b2t bot's console (local, no network) and remember its connects/disconnects. A bot on a
    proxy that was just dropped through it for the `drop_count`th time within `drop_window_min` gets the best free
    proxy now, while it is at the back of the queue anyway. At most one bot per check. -> the move row or None."""
    cfg = mgr.load_config(cfg_path)
    st = settings(cfg)
    now = now or time.time()
    logs_fn = logs_fn or (lambda inst: mgr.logs(inst, lines=600))
    player_fn = player_fn or _player_connected
    started_fn = started_fn or _started_at
    if not st["enabled"]:
        return None
    views = []
    for inst in cfg["instances"]:
        try:
            if mgr.instance_status(inst) != "running":
                continue
            v = _bot_view(mgr, inst)
            if v is None or not mgr._is_2b2t(v["server"]):
                continue
            _remember(inst["name"], console_events(logs_fn(inst)), now, started_fn(mgr, inst))
        except Exception:
            continue
        views.append((inst, v))
    try:
        _own_proxy_watch(mgr, cfg, views, now, connected_fn=connected_fn)
    except Exception as e:
        print(f"[route-rank] own-proxy watch failed: {type(e).__name__}: {e}")
    if not st["auto_move"]:
        return None
    window, fresh = float(st["drop_window_min"]) * 60, float(st["drop_fresh_min"]) * 60
    for inst, v in views:
        name = inst["name"]
        if name in st["exclude"] or not _on_proxy(mgr, v):
            continue
        if is_own(cfg, v["proxy"]["host"]):
            continue                             # your own proxy: never moved (see _own_proxy_watch for alerts)
        try:
            if name in mgr.proxy_plans(cfg):
                continue                         # a proxy is planned for it: that one goes on at this very moment
        except AttributeError:
            pass
        drops, last = _own_drops(name, v["proxy"], now, window)
        why = decide_drop(drops, last, now, int(st["drop_count"]), fresh)
        if not why:
            continue
        if now - _RT["drop_moved"].get(name, -1e12) < float(st["drop_cooldown_min"]) * 60:
            _RT["drop_note"][name] = "keeps getting dropped — changed recently, so it waits for the cooldown"
            continue
        if now - mgr._PROXYFIX_RT["bot_fixed"].get(name, -1e12) < 15 * 60:
            continue                             # the live fixer just changed it
        if now - _RT["drop_nopick"].get(name, -1e12) < 600:
            continue
        if v.get("bind_port") and player_fn(mgr, inst, v["bind_port"]):
            _RT["drop_note"][name] = "keeps getting dropped — a player is on it, so it keeps its proxy for now"
            continue
        return _drop_move(mgr, cfg, cfg_path, st, inst, v, why, now, probe_fn)
    return None


def _drop_move(mgr, cfg, cfg_path, st, inst, v, why, now, probe_fn):
    name, snap = inst["name"], v["proxy"]
    key = _key(snap["host"], snap["port"])
    owner = mgr._pf_claim()
    if owner is None:
        return None                              # the fixer, the prio policy or a route move is busy: next check
    try:
        try:
            listing = _listing(mgr, cfg)
        except Exception as e:
            _RT["drop_note"][name] = f"keeps getting dropped, but the Webshare list is unavailable ({e})"
            return None
        by_key = {_key(e["host"], e["port"]): e for e in listing if e.get("host")}
        with _PICK:                              # pick + verify + reserve: two changes never get the same proxy
            cands = [c for c in _candidates(mgr, cfg, listing, _want_sub(mgr, cfg, by_key.get(key), snap),
                                            except_name=name) if str(c.get("host")) != str(snap["host"])]
            pick, _ = _verified_pick(mgr, cfg, cands, st, probe_fn=probe_fn, now=now)
            if pick is None:
                _RT["drop_nopick"][name] = now
                _RT["drop_note"][name] = "keeps getting dropped, but no free proxy answered a check — tries again soon"
                return None
            live = mgr._proxy_snapshot(inst)
            if not live or _key(live.get("host"), live.get("port")) != key:
                return None                      # changed under us
            if str(pick["host"]) in _held(mgr, mgr.load_config(cfg_path), except_name=name):
                return None                      # someone took it meanwhile
            _handout(pick["host"])
        state = _state(cfg_path)
        old_ms = _route_stats(state, key, now)["ms"]
        new_ms = _route_stats(state, _key(pick["host"], pick["port"]), now)["ms"]
        why = (f"{why} in the last {int(float(st['drop_window_min']))} min — new proxy right after the drop, while it "
               f"was at the back of the queue anyway")
        outcome, restarted, note = mgr._pf_apply(cfg, inst, live, _change_for(mgr, cfg, pick, live), True, owner, True)
        row = {"t": int(now), "name": name, "old": key, "new": _key(pick["host"], pick["port"]), "at": "drop",
               "why": why, "old_ms": old_ms, "new_ms": new_ms, "restarted": restarted}
        if outcome != "changed":
            row["error"] = note or outcome
            _log_move(mgr, cfg_path, row)
            return row
        _RT["drop_moved"][name] = now
        mgr._PROXYFIX_RT["bot_fixed"][name] = now
        with _LOCK:
            _RT["console"].pop(name, None)
        _RT["drop_note"].pop(name, None)
        _log_move(mgr, cfg_path, row)
        print(f"[route-rank] {name}: {row['old']} -> {row['new']} ({why})")
        try:
            mgr.notify_event(cfg, "watchdog", f"📶 new proxy after drops: {name}",
                             f"{name}: {row['old']} → {row['new']} ({why})" + (" — restarted" if restarted else ""),
                             bot=name)
        except Exception:
            pass
        return row
    finally:
        mgr._pf_release(owner)


def _drops_tick(mgr, cfg_path):
    """Every DROP_CHECK_S: one drop check in the background (never two at once). -> True if one started."""
    now = time.time()
    if _RT["drop_check"] > now + 60:
        _RT["drop_check"] = 0.0                  # the clock went backwards
    if now - _RT["drop_check"] < DROP_CHECK_S or not _DROP_LOCK.acquire(False):
        return False
    _RT["drop_check"] = now

    def run():
        try:
            evaluate_drops(mgr, cfg_path)
        except Exception as e:
            print(f"[route-rank] drop check failed: {type(e).__name__}: {e}")
        finally:
            _DROP_LOCK.release()
    try:
        threading.Thread(target=run, daemon=True).start()
    except Exception:
        _DROP_LOCK.release()
        raise
    return True


def last_disconnect(mgr, inst, logs_fn=None):
    """(t, reason, by_hand) of the bot's latest disconnect in its console, or None (none seen / can't read)."""
    try:
        text = logs_fn(inst) if logs_fn else mgr.logs(inst, lines=300)
        discs = [e for e in console_events(text) if e[1] == "disconnect"]
        if not discs:
            return None
        t, _, reason, _ = discs[-1]
        return t, reason, bool(_BY_HAND.search(reason))
    except Exception:
        return None


def just_disconnected(mgr, inst, within_s=300, logs_fn=None):
    """True when the bot's latest disconnect (other than one asked for: a manual disconnect, our own stop) happened
    within `within_s`: it lost its place and is at the back of the queue, so a restart now costs it nothing."""
    last = last_disconnect(mgr, inst, logs_fn=logs_fn)
    return bool(last) and time.time() - last[0] <= within_s and not last[2]


# ---------------------------------------------------------------------------
# scheduling (called from the manager's Scheduler every ~30 s)
# ---------------------------------------------------------------------------

def _worker(mgr, cfg_path, kind):
    try:
        s = run_round(mgr, cfg_path, kind)
        print(f"[route-rank] {kind} round: {s['probes']} probes, {s['failed']} failed, {s['secs']} s"
              + (" (thrown away: local outage)" if s["discarded"] else ""))
        if not s["discarded"]:
            evaluate_moves(mgr, cfg_path)
    except Exception as e:
        _RT["last_error"] = f"{type(e).__name__}: {e}"
        print(f"[route-rank] {kind} round failed: {_RT['last_error']}")
    finally:
        _RT["running"] = None
        _ROUND.release()


def start_round(mgr, cfg_path, kind):
    """Start a round in the background unless one is running. -> True if started."""
    if not _ROUND.acquire(False):
        return False
    _RT["running"] = kind
    try:
        threading.Thread(target=_worker, args=(mgr, cfg_path, kind), daemon=True).start()
    except Exception:
        _RT["running"] = None
        _ROUND.release()
        raise
    return True


def tick(mgr, cfg_path):
    cfg = mgr.load_config(cfg_path)
    st = settings(cfg)
    if not st["enabled"]:
        return
    try:
        _drops_tick(mgr, cfg_path)               # local console reads; runs even while a round is measuring
    except Exception as e:
        print(f"[route-rank] drop check not started: {e}")
    if _RT["running"]:
        return
    with _LOCK:
        state = _state(cfg_path)
        last_full, last_quick = state.get("last_full", 0), state.get("last_quick", 0)
    now = time.time()
    if last_full > now + 60:
        last_full = 0                            # the clock went backwards
    if last_quick > now + 60:
        last_quick = 0
    if _RT["due_full"] or now - last_full >= float(st["full_h"]) * 3600:
        _RT["due_full"] = False
        start_round(mgr, cfg_path, "full")
    elif now - last_quick >= float(st["quick_min"]) * 60:
        start_round(mgr, cfg_path, "quick")


# ---------------------------------------------------------------------------
# what the dashboard shows
# ---------------------------------------------------------------------------

def bot_route(mgr, cfg, inst):
    """{via, ms, jitter, state} of a 2b2t bot's current route for its card, from stored measurements. None if the
    ranking is off, the bot isn't a 2b2t bot, or nothing is measured yet."""
    try:
        if not settings(cfg)["enabled"]:
            return None
        v = _bot_view(mgr, inst)
        if v is None or not mgr._is_2b2t(v["server"]):
            return None
        on = _on_proxy(mgr, v)
        key = _key(v["proxy"]["host"], v["proxy"]["port"]) if on else "direct"
        with _LOCK:
            s = _route_stats(_state(cfg["path"]), key)
        if s["state"] == "unknown":
            return None
        state = "failing" if on and _RT["login_refused"].get(inst.get("name"), 0) else s["state"]
        return {"via": "proxy" if on else "direct", "ms": s["ms"], "jitter": s["jitter"], "state": state}
    except Exception:
        return None


def _pct(vals, q):
    if not vals:
        return None
    vals = sorted(vals)
    i = min(len(vals) - 1, max(0, int(round(q * (len(vals) - 1)))))
    return round(vals[i], 1)


def status(mgr, cfg):
    st = settings(cfg)
    now = time.time()
    with _LOCK:
        state = _state(cfg["path"])
        routes = dict(state["routes"])
        moves = list(state.get("moves", []))[-10:][::-1]
        last_full, last_quick = state.get("last_full", 0), state.get("last_quick", 0)
        last_round = state.get("last_round") or {}
        listing = list(_RT["listing"])
    per = {k: stats(r.get("s", []), now) for k, r in routes.items()}
    pool_keys = [k for k, r in routes.items() if k != "direct" and now - r.get("seen", 0) < 2 * 86400]
    pool_ms = [per[k]["ms"] for k in pool_keys if per[k]["state"] in ("good", "new") and per[k]["ms"] is not None]
    counts = {}
    for k in pool_keys:
        counts[per[k]["state"]] = counts.get(per[k]["state"], 0) + 1
    held = set()
    bots = []
    by_sub_free = {}
    for inst in cfg["instances"]:
        try:
            v = _bot_view(mgr, inst)
        except Exception:
            v = None
        if v and v["proxy"].get("host"):
            held.add(str(v["proxy"]["host"]))
        if v is None or not mgr._is_2b2t(v["server"]):
            continue
        try:
            running = mgr.instance_status(inst) == "running"
        except Exception:
            running = False
        on = _on_proxy(mgr, v)
        key = _key(v["proxy"]["host"], v["proxy"]["port"]) if on else "direct"
        s = per.get(key) or stats([], now)
        sub = (routes.get(key) or {}).get("sub") if on else None
        bots.append({"name": inst["name"], "running": running, "autostart": bool(inst.get("autostart")),
                     "prio": v["prio"], "via": "proxy" if on else "direct", "proxy": key if on else None,
                     "plan": PLAN_LABELS.get(sub, sub) if on else None, "sub": sub, "ms": s["ms"],
                     "jitter": s["jitter"], "state": s["state"], "n": s["n"], "ok": s["ok"],
                     "last_error": s["last_error"], "excluded": inst["name"] in st["exclude"],
                     "login_refused": _RT["login_refused"].get(inst["name"], 0) if on else 0,
                     "listed": (now - (routes.get(key) or {}).get("seen", 0) < 2 * 86400) if on else None})
    # best free route per plan type (what a bot would get next)
    for k in pool_keys:
        host = k.rsplit(":", 1)[0]
        if host in held or per[k]["state"] != "good":
            continue
        sub = routes[k].get("sub")
        b = by_sub_free.get(sub)
        if b is None or per[k]["score"] < b["score"]:
            by_sub_free[sub] = {"key": k, "ms": per[k]["ms"], "score": per[k]["score"]}
    window = float(st["drop_window_min"]) * 60
    for b in bots:
        alt = by_sub_free.get(b["sub"] or "default") if b["via"] == "proxy" else by_sub_free.get("default")
        b["best_free_ms"] = alt["ms"] if alt else None
        if b["via"] == "proxy" and b["running"]:
            host, _, port = (b["proxy"] or "").rpartition(":")
            b["drops"] = len(_own_drops(b["name"], {"host": host, "port": port}, now, window)[0])
        else:
            b["drops"] = 0
        note = ""
        if b["excluded"]:
            note = "excluded — never touched"
        elif b["via"] == "direct":
            note = "direct (prio)" if b["prio"] else "direct"
        elif b["name"] in _RT["own_alert"]:
            a = _RT["own_alert"][b["name"]]
            note = f"can't connect through your own proxy ({a.get('reason')}) — you were alerted; it is never moved"
        elif b["via"] == "proxy" and is_own(cfg, (b["proxy"] or "").rpartition(":")[0]):
            note = "your own proxy — never swapped (you get an alert if it can't connect)"
        elif _RT["drop_note"].get(b["name"]) and b["drops"]:
            note = _RT["drop_note"][b["name"]]
        elif b["drops"]:
            times = "once" if b["drops"] == 1 else f"{b['drops']} times"
            note = (f"dropped {times} through this proxy in the last {int(window // 3600)} h"
                    + (" — gets a new proxy right after its next drop" if st["auto_move"]
                       and b["drops"] + 1 >= int(st["drop_count"]) else ""))
        elif not pool_keys:
            note = "measuring…"                  # the account's proxy list hasn't been seen yet
        elif b["login_refused"]:
            note = ("the proxy refuses this bot's login (Webshare lists a different one) — the live fixer updates it, "
                    "or it gets another proxy if it can't connect / at its next start")
        elif not b["listed"]:
            note = "not a proxy of this Webshare account — measured only (a new one if it keeps getting dropped)"
        elif b["state"] == "failing":
            note = "route failing — gets another proxy if it can't connect, or at its next start"
        elif b["state"] == "flaky":
            note = "failed a recent check — gets a better proxy at its next start"
        elif st["speed_swaps"] and b["state"] == "good" and alt and b["ms"] is not None \
                and b["ms"] - alt["ms"] >= float(st["upgrade_ms"]):
            note = f"a free proxy is faster ({alt['ms']:.0f} ms) — swapped at its next start"
            if st["auto_move"] and b["ms"] >= float(st["bad_ms"]) and b["ms"] >= 2 * alt["ms"]:
                note = f"clearly bad — will be moved to a {alt['ms']:.0f} ms proxy"
        elif b["state"] in ("new", "unknown"):
            note = "measuring…"
        b["note"] = note
    nxt_full = max(0, int(last_full + float(st["full_h"]) * 3600 - now)) if last_full else 0
    nxt_quick = max(0, int(last_quick + float(st["quick_min"]) * 60 - now)) if last_quick else 0
    return {"enabled": st["enabled"], "auto_move": st["auto_move"], "settings": st, "target": st["target"],
            "running_now": _RT["running"], "last_error": _RT["last_error"], "last_round": last_round,
            "last_full": last_full, "last_quick": last_quick, "next_full_in_s": nxt_full if st["enabled"] else None,
            "next_quick_in_s": nxt_quick if st["enabled"] else None,
            "direct": per.get("direct") or stats([], now),
            "pool": {"tracked": len(pool_keys), "states": counts, "best_ms": _pct(pool_ms, 0.0),
                     "p10_ms": _pct(pool_ms, 0.1), "median_ms": _pct(pool_ms, 0.5), "p90_ms": _pct(pool_ms, 0.9),
                     "best_free": {k: v["ms"] for k, v in by_sub_free.items()}, "listed_now": len(listing)},
            "bots": sorted(bots, key=lambda b: (b["via"] != "proxy", b["name"].lower())), "moves": moves}
