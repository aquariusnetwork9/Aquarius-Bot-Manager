"""Narrow, token-authenticated API for the Melon Men Discord ticket bot.

Why a separate surface: the bot needs to create invites, deploy bots and run them, but must never
hold the owner login. A request is accepted only when ALL of these hold:
  - it carries `Authorization: Bearer <token>` matching settings.bot_api.token_hash (sha256 only is stored)
  - it comes from loopback with no proxy/CDN forwarding headers (so a request relayed through the
    Cloudflare tunnel, which also arrives from 127.0.0.1, is refused)
Every /api/bot/* path is handled here and nowhere else; the token is not a session, so it cannot reach
any other endpoint. The bot may only touch instances it deployed itself (settings.bot_api.managed).

Python 3.8+ stdlib only, like manager.py. `mgr` is the manager module, passed in to avoid a circular import.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time

_LOCK = threading.RLock()
_FWD_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", "cf-connecting-ip", "cf-ray", "cf-visitor")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
_COMMANDS = ("connect", "disconnect", "status")   # console commands the bot may send
_TYPES = ("aquarius", "zenith")
_INSTANCE_RE = re.compile(r"^/api/bot/instance/([a-z0-9-]+)(?:/(start|stop|restart|command|proxy|login))?$")
_LOGIN_RE = re.compile(r"Login Here:\s*(https://www\.microsoft\.com/link\?otc=([A-Za-z0-9]+))")
_TS_RE = re.compile(r"\[(\d{4})/(\d{2})/(\d{2}) (\d{2}):(\d{2}):(\d{2})\]")


def _conf(cfg):
    return cfg["raw"].setdefault("settings", {}).setdefault("bot_api", {})


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(cfg):
    """Create (or rotate) the bot token. The plaintext is returned once and never stored."""
    token = "abmbot_" + secrets.token_urlsafe(32)
    with _LOCK:
        _conf(cfg)["token_hash"] = token_hash(token)
        mgr_save(cfg)
    return token


def mgr_save(cfg):
    """Save instances.json through the manager's save_config (atomic, secrets encrypted at rest)."""
    for modname in ("__main__", "manager"):
        m = sys.modules.get(modname)
        if m is not None and hasattr(m, "save_config") and hasattr(m, "load_config"):
            return m.save_config(cfg)
    import secretstore
    with open(cfg["path"], "w", encoding="utf-8") as f:
        json.dump(secretstore.encrypted_copy(cfg["raw"]), f, indent=2)


def authorized(handler, cfg):
    th = _conf(cfg).get("token_hash")
    if not th:
        return False
    ip = handler.client_address[0] if handler.client_address else ""
    if ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        return False
    for h in _FWD_HEADERS:
        if handler.headers.get(h):
            return False
    auth = handler.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return False
    return hmac.compare_digest(token_hash(auth[7:].strip()), th)


def _managed(cfg):
    return _conf(cfg).setdefault("managed", [])


def _hostname(cfg, name):
    dom = _conf(cfg).get("domain") or ""
    return "%s.%s" % (name.lower(), dom) if dom else None


def _bot_port(inst):
    try:
        with open(os.path.join(inst["dir"], inst.get("config_file", "config.json")), encoding="utf-8") as f:
            return int(json.load(f)["server"]["bind"]["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def sync_route(cfg, name):
    """Add/replace this bot's mc-router mapping. Written in place (not rename) so mc-router's file
    watch keeps following it. Returns a short status string."""
    rf = _conf(cfg).get("routes_file")
    host = _hostname(cfg, name)
    inst = cfg["by_name"].get(name)
    if not rf or not host or not inst:
        return "routing not configured"
    port = _bot_port(inst)
    if not port:
        return "bot has no client port yet"
    with _LOCK:
        try:
            with open(rf, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {"default-server": "", "mappings": {}}
        data.setdefault("mappings", {})[host] = "127.0.0.1:%d" % port
        with open(rf, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
    return "routed %s -> 127.0.0.1:%d" % (host, port)


# ---- public address for EVERY local bot (not just the ones this API deployed) ----
# Players join <name>.<domain>; mc-router maps that hostname to the bot's server.bind.port, and the bot's own
# server.proxyIP (shown to players in status/Discord) should say the same. Kept in sync from the Scheduler
# tick and right before each start, so new, imported, renamed or re-ported bots fix themselves.
# Opt out per bot with settings.bot_api.public_exclude: ["name", ...]; disable with public_auto: false.
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_PUBLIC_RT = {"last": 0.0, "sent": {}, "conf": None}
_PUBLIC_EVERY = 60          # seconds between full passes
_PUBLIC_RESEND = 600        # seconds before re-sending the console command to a running bot


def _public_conf(cfg):
    c = _conf(cfg)
    if not c.get("domain") or c.get("public_auto") is False:
        return None
    return {"domain": c["domain"], "routes_file": c.get("routes_file"),
            "exclude": {str(n).lower() for n in (c.get("public_exclude") or [])}}


def _public_host(pc, name):
    label = (name or "").lower()
    if not _LABEL_RE.match(label) or label in pc["exclude"]:
        return None
    return "%s.%s" % (label, pc["domain"])


def _read_bot_config(inst):
    try:
        with open(_cfg_path(inst), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_proxy_ip(inst, host):
    """Set server.proxyIP in a STOPPED bot's config.json (a running bot rewrites its config on shutdown)."""
    path = _cfg_path(inst)
    data = _read_bot_config(inst)
    if data is None:
        return False
    data.setdefault("server", {})["proxyIP"] = host
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return True


def _bind_port(data):
    try:
        return int(data["server"]["bind"]["port"])
    except (KeyError, TypeError, ValueError):
        return None


def _apply_routes(rf, want):
    """Merge hostname -> 127.0.0.1:port into routes.json; writes (in place) only when something changed."""
    if not rf or not want:
        return []
    with _LOCK:
        try:
            with open(rf, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {"default-server": "", "mappings": {}}
        maps = data.setdefault("mappings", {})
        changed = []
        for host, port in want.items():
            target = "127.0.0.1:%d" % port
            if maps.get(host) != target:
                maps[host] = target
                changed.append("%s -> %s" % (host, target))
        if changed:
            with open(rf, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)
    return changed


def prestart_public(inst):
    """Called by manager.start() before launching: make sure a stopped bot comes up with its public
    hostname as proxyIP and a current route. Uses the settings seen by the last Scheduler pass."""
    pc = _PUBLIC_RT["conf"]
    if not pc or inst.get("node"):
        return
    host = _public_host(pc, inst.get("name"))
    data = _read_bot_config(inst) if host else None
    port = _bind_port(data) if data else None
    if not port:
        return
    if (data.get("server") or {}).get("proxyIP") != host:
        _write_proxy_ip(inst, host)
    _apply_routes(pc["routes_file"], {host: port})


def public_sync(mgr, cfg, force=False):
    """One pass over all local bots: route every <name>.<domain> to its current bind port and set each bot's
    proxyIP to that hostname (console command when running, config edit when stopped). Returns change notes."""
    pc = _public_conf(cfg)
    _PUBLIC_RT["conf"] = pc
    if not pc:
        return []
    notes, want, now = [], {}, time.time()
    for inst in cfg["instances"]:
        if inst.get("node"):
            continue
        host = _public_host(pc, inst["name"])
        data = _read_bot_config(inst) if host else None
        port = _bind_port(data) if data else None
        if not port:
            continue                     # not a Zenith/AquariusProxy bot, or no config yet
        want[host] = port
        if (data.get("server") or {}).get("proxyIP") == host:
            _PUBLIC_RT["sent"].pop(inst["name"], None)
            continue
        if mgr.instance_status(inst) == "running":
            if not force and now - _PUBLIC_RT["sent"].get(inst["name"], 0) < _PUBLIC_RESEND:
                continue
            _PUBLIC_RT["sent"][inst["name"]] = now
            try:
                mgr.send_command(inst, "serverConnection proxyIP %s" % host)
                notes.append("%s: proxyIP -> %s (console)" % (inst["name"], host))
            except ValueError as e:
                notes.append("%s: proxyIP not set yet, fixed on next start (%s)" % (inst["name"], e))
        elif _write_proxy_ip(inst, host):
            notes.append("%s: proxyIP -> %s (config)" % (inst["name"], host))
    notes += ["route " + c for c in _apply_routes(pc["routes_file"], want)]
    return notes


def public_tick(mgr, cfg_path):
    """Scheduler hook (~30 s): a full pass at most once a minute. Cheap: reads each bot's config.json."""
    now = time.time()
    if now - _PUBLIC_RT["last"] < _PUBLIC_EVERY:
        return
    _PUBLIC_RT["last"] = now
    for n in public_sync(mgr, mgr.load_config(cfg_path)):
        print("[public-address] " + n)


def _upsert_targets(existing, bots):
    out = {}
    for t in existing or []:
        out[(t.get("node"), t.get("name"))] = dict(t)
    for b in bots:
        out[(None, b)] = {"node": None, "name": b, "role": "config"}
    return list(out.values())


def grant_access(mgr, cfg, username, bots, reissue=False):
    """Give `username` config-tier access to `bots`, creating an invite when the account doesn't exist
    yet. Idempotent: an existing user or pending invite just gains the targets."""
    un = (username or "").strip()
    with _LOCK:
        u = mgr.find_user_by_name(cfg, un)
        if u:
            if u.get("role") == "admin":
                raise ValueError("refusing to change an admin account")
            u["targets"] = mgr.sanitize_targets(_upsert_targets(u.get("targets"), bots), "view")
            u["all"] = False
            mgr.save_config(cfg)
            return {"state": "user_updated", "username": u["username"]}
        pending = None
        for inv in mgr._invites(cfg):
            if (inv.get("username") or "").lower() == un.lower() and mgr._invite_active(inv):
                pending = inv
        if pending and not reissue:
            pending["targets"] = mgr.sanitize_targets(_upsert_targets(pending.get("targets"), bots), "view")
            mgr.save_config(cfg)
            return {"state": "invite_updated", "username": un}
        targets = _upsert_targets(pending.get("targets") if pending else [], bots)
        if pending:
            pending["revoked"] = True
        inv, token = mgr.new_invite(cfg, "discord:%s" % un, "view", False, targets, un, 7)
        base = (_conf(cfg).get("public_url") or "").rstrip("/")
        if not base:
            raise ValueError("settings.bot_api.public_url is not set")
        return {"state": "invite_created", "username": un, "url": "%s/i/%s" % (base, token)}


def _deploy(mgr, cfg, name, kind):
    if kind not in _TYPES:
        raise ValueError("type must be aquarius or zenith")
    if not _NAME_RE.match(name or ""):
        raise ValueError("name must be 2-24 chars: lowercase letters, digits, hyphens")
    with _LOCK:
        if name in cfg["by_name"]:
            raise ValueError("a bot named '%s' already exists" % name)
        mg = _managed(cfg)
        mg.append(name)
        mgr_save(cfg)
    try:
        mgr.deploy_proxy(cfg["path"], name, None, kind, autostart=False)
    except ValueError:
        with _LOCK:
            fresh = mgr.load_config(cfg["path"])
            m = _managed(fresh)
            if name in m:
                m.remove(name)
            mgr_save(fresh)
        raise

    def watch():
        while mgr.DEPLOY_JOB.snapshot(1)["status"] == "running":
            time.sleep(1)
        snap = mgr.DEPLOY_JOB.snapshot(1)
        if snap["name"] == name and snap["status"] == "done":
            try:
                sync_route(mgr.load_config(cfg["path"]), name)
            except Exception:
                pass
    threading.Thread(target=watch, daemon=True).start()
    return {"state": "deploying", "name": name}


def _cfg_path(inst):
    return os.path.join(inst["dir"], inst.get("config_file", "config.json"))


def _read_conn_proxy(inst):
    try:
        with open(_cfg_path(inst), encoding="utf-8") as f:
            return (json.load(f).get("client") or {}).get("connectionProxy") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def _write_conn_proxy(inst, entry, ptype, clear_auth, force_type=False):
    """Create/overwrite client.connectionProxy in the bot's config.json, keeping every other key. Only safe
    while the bot is stopped (a running bot rewrites its own config on shutdown)."""
    path = _cfg_path(inst)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    cp = data.setdefault("client", {}).setdefault("connectionProxy", {})
    cp.update({"enabled": True, "type": ptype if force_type else (cp.get("type") or ptype),
               "host": entry["host"], "port": int(entry["port"]),
               "user": "" if clear_auth else (entry.get("user") or ""),
               "password": "" if clear_auth else (entry.get("password") or "")})
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def assign_proxy(mgr, cfg, name, fetch=None, probe=None, list_plans=None):
    """Give a managed bot a working proxy from the regular pool (settings.bot_api.proxy_plan_id's plan, or every
    active plan when the live fixer pools them: its mix_plans setting): valid per Webshare, not held by any other
    bot, and answering on TCP right now. Idempotent: a proxy it already has that still passes is kept."""
    import random
    inst = cfg["by_name"][name]
    st = mgr.proxyfix_settings(cfg)
    plan_id = _conf(cfg).get("proxy_plan_id")
    rr = getattr(mgr, "route_rank", None)
    own = rr.own_entries(mgr, cfg) if rr is not None else []       # the operator's own proxies: handed out first
    if mgr.instance_status(inst) == "running":
        raise ValueError("stop the bot before changing its proxy")
    fetch = fetch or mgr.webshare_fetch
    probe = probe or mgr._tcp_reachable
    token = mgr._webshare_token(cfg)
    try:
        if not plan_id and not st.get("mix_plans"):
            raise ValueError("settings.bot_api.proxy_plan_id is not set")
        if not token:
            raise ValueError("no Webshare API token saved")
        if st.get("mix_plans"):
            listing, _ = mgr.webshare_active_listing(token, fetch=fetch, list_plans=list_plans)
        else:
            listing = fetch(token, valid_only=False, plan_id=int(plan_id))
    except Exception:
        if not own:
            raise
        listing = []                                               # Webshare unavailable: the own pool still works
    listing = list(listing) + own
    by_key = {}
    for e in listing:
        try:
            by_key[(e["host"], int(e["port"]))] = e
        except (KeyError, TypeError, ValueError):
            pass
    with _LOCK:
        cur = _read_conn_proxy(inst)
        if cur.get("enabled") and cur.get("host"):
            try:
                e = by_key.get((cur["host"], int(cur["port"])))
            except (TypeError, ValueError):
                e = None
            if e and e.get("valid") is not False and probe(cur["host"], cur["port"]):
                return {"host": cur["host"], "port": cur["port"], "country": e.get("country"), "kept": True}
            if rr is not None and rr.is_own(cfg, cur["host"]) and probe(cur["host"], cur["port"]):
                return {"host": cur["host"], "port": cur["port"], "country": "US", "kept": True}   # your own: kept
        held = set()
        for other in cfg["instances"]:
            if other["name"] == name:
                continue
            h = _read_conn_proxy(other).get("host")
            if h:
                held.add(str(h))
        free = [e for e in listing if e.get("valid") is not False and str(e["host"]) not in held]
        if rr is not None:
            free = rr.order(mgr, cfg, free)          # best measured route to 2b2t first (shuffled when ranking is off)
        else:
            random.shuffle(free)
        checked = 0
        for e in free:
            if checked >= 25:
                break
            checked += 1
            if probe(e["host"], e["port"]):
                own_e = e.get("subtype") == "own"
                _write_conn_proxy(inst, e, (e.get("type") or "SOCKS5") if own_e else (st.get("ptype") or "HTTP"),
                                  st.get("auth") == "ip" and not own_e, force_type=own_e)
                return {"host": e["host"], "port": e["port"], "country": e.get("country"), "kept": False,
                        "checked": checked}
    raise ValueError("no working proxy available in the pool (%d free, %d probed)" % (len(free), checked))


def sign_in_info(mgr, inst):
    """The newest Microsoft device-login link a bot printed in its console, with its age."""
    text = mgr.logs(inst, 400) or ""
    last = None
    for line in text.splitlines():
        m = _LOGIN_RE.search(line)
        if m:
            last = (m.group(1), m.group(2), _TS_RE.search(line))
    if not last:
        return {"found": False}
    age = None
    if last[2]:
        try:
            y, mo, d, h, mi, s = (int(x) for x in last[2].groups())
            age = max(0, int(time.time() - time.mktime((y, mo, d, h, mi, s, 0, 0, -1))))
        except (ValueError, OverflowError):
            age = None
    return {"found": True, "url": last[0], "code": last[1], "age_seconds": age}


def _instance_info(cfg, name):
    inst = cfg["by_name"].get(name)
    if not inst:
        return None
    return {"name": name, "dir": inst.get("dir"), "port": _bot_port(inst),
            "hostname": _hostname(cfg, name)}


def fleet_status(mgr, cfg):
    """Read-only status of EVERY instance for the Discord status board: process state, server connection (in game /
    in queue + position / offline), prio, the Minecraft account, the server and the bot's own Discord channel (so a
    board can show only the bots of its Discord server). No proxies, logins, tokens or paths."""
    out = []
    for inst in cfg["instances"]:
        row = {"name": inst["name"], "status": "unknown", "state": "offline", "queue": None, "prio": None,
               "account": None, "server": None, "autostart": bool(inst.get("autostart"))}
        try:
            st = mgr.instance_status(inst)
            row["status"] = st
            cs = mgr.connection_state(inst, st) if st == "running" else {"state": "offline", "queue": None}
            row["state"], row["queue"] = cs.get("state"), cs.get("queue")
            row["account"] = mgr.mc_username(inst)
            text, _ = mgr.read_instance_config(inst)
            data = json.loads(text) if text else {}
            auth = data.get("authentication") if isinstance(data.get("authentication"), dict) else {}
            row["prio"] = auth.get("prio") is True
            srv = ((data.get("client") or {}).get("server") or {}) if isinstance(data.get("client"), dict) else {}
            row["server"] = srv.get("address") if isinstance(srv, dict) else None
            disc = data.get("discord") if isinstance(data.get("discord"), dict) else {}
            row["discord_channel"] = str(disc.get("channelId") or "") if disc.get("enable") else ""   # which server it lives in
        except Exception as e:
            row["error"] = type(e).__name__
        out.append(row)
    return out


def handle(mgr, handler, cfg, method, path):
    """Serve one /api/bot/* request. Always responds; returns None."""
    ip = handler.client_address[0] if handler.client_address else "?"
    if mgr._rate_limited(ip):
        return handler._json({"error": "too many attempts"}, 429)
    if not authorized(handler, cfg):
        mgr._record_fail(ip)
        return handler._json({"error": "unauthorized"}, 401)
    body = {}
    if method == "POST":
        try:
            body = json.loads(handler._read_body() or b"{}")
        except ValueError:
            return handler._json({"error": "bad request"}, 400)
        if not isinstance(body, dict):
            return handler._json({"error": "bad request"}, 400)
    try:
        if path == "/api/bot/ping" and method == "GET":
            return handler._json({"ok": True, "java": bool(_which_java())})
        if path == "/api/bot/access" and method == "POST":
            bots = [b for b in (body.get("bots") or []) if b in _managed(cfg)]
            if not bots:
                return handler._json({"error": "no managed bots in request"}, 400)
            return handler._json(dict(ok=True, **grant_access(
                mgr, cfg, body.get("username", ""), bots, bool(body.get("reissue")))))
        if path == "/api/bot/user/disable" and method == "POST":
            u = mgr.find_user_by_name(cfg, body.get("username", ""))
            if not u or u.get("role") == "admin":
                return handler._json({"error": "no such member"}, 404)
            u["disabled"] = bool(body.get("disabled", True))
            mgr.save_config(cfg)
            return handler._json({"ok": True})
        if path == "/api/bot/deploy" and method == "POST":
            return handler._json(dict(ok=True, **_deploy(mgr, cfg, body.get("name", ""), body.get("type", ""))))
        if path == "/api/bot/deploy" and method == "GET":
            return handler._json(mgr.DEPLOY_JOB.snapshot(60))
        if path == "/api/bot/fleet" and method == "GET":
            return handler._json({"ok": True, "t": int(time.time()), "bots": fleet_status(mgr, cfg)})
        if path == "/api/bot/route/sync" and method == "POST":
            name = body.get("name", "")
            if name not in _managed(cfg):
                return handler._json({"error": "unknown bot"}, 404)
            return handler._json({"ok": True, "result": sync_route(cfg, name)})
        m = _INSTANCE_RE.match(path)
        if m:
            name, action = m.group(1), m.group(2)
            inst = cfg["by_name"].get(name)
            if name not in _managed(cfg) or not inst:
                return handler._json({"error": "unknown bot"}, 404)
            if action is None and method == "GET":
                info = _instance_info(cfg, name)
                info["status"] = mgr.instance_status(inst)
                return handler._json(info)
            if action == "login" and method == "GET":
                return handler._json(sign_in_info(mgr, inst))
            if action == "proxy" and method == "POST":
                return handler._json(dict(ok=True, **assign_proxy(mgr, cfg, name)))
            if method != "POST" or action is None:
                return handler._json({"error": "not found"}, 404)
            if action == "command":
                cmd = (body.get("command") or "").strip()
                if cmd not in _COMMANDS:
                    return handler._json({"error": "command not allowed"}, 403)
                return handler._json({"ok": True, "result": mgr.send_command(inst, cmd)})
            fn = {"start": mgr.start, "stop": mgr.stop, "restart": mgr.restart}[action]
            return handler._json({"ok": True, "result": fn(inst), "status": mgr.instance_status(inst)})
        return handler._json({"error": "not found"}, 404)
    except ValueError as e:
        return handler._json({"error": str(e)}, 409)


def _which_java():
    import shutil
    return shutil.which("java")
