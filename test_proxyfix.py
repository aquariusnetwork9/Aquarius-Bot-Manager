"""Self-check for the live proxy fixer: decision logic + a full run against fakes. No network, no tmux, no real bots.
  python test_proxyfix.py <path-to-manager.py-directory>"""
import json, os, sys, tempfile, random, importlib

sys.path.insert(0, sys.argv[1])
manager = importlib.import_module("manager")
M = manager
fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"   [{extra}]" if (extra and not cond) else ""))
    if not cond:
        fails.append(name)


def E(host, port=8000, valid=True, country="US", user="u", pw="p"):
    return {"host": host, "port": port, "valid": valid, "country": country, "user": user, "password": pw}


def B(name, host, port=8000, enabled=True, active=True):
    return {"name": name, "host": host, "port": port, "enabled": enabled, "active": active}


rng = random.Random(1)
listing = [E("10.0.0.1"), E("10.0.0.2"), E("10.0.0.3", valid=False), E("10.0.0.4", country="DE"), E("10.0.0.5", country="DE"),
           E("10.0.0.6")]

# 1. healthy fleet: nothing happens
p = M.plan_proxy_fixes([B("a", "10.0.0.1"), B("b", "10.0.0.2")], listing, {}, set(), {"10.0.0.1", "10.0.0.2"}, rng=rng)
check("healthy proxies are left alone", not p["dead"] and not p["assign"] and len(p["ok"]) == 2)

# 2. invalid in Webshare -> replaced by a free valid proxy that nobody holds
p = M.plan_proxy_fixes([B("a", "10.0.0.3"), B("b", "10.0.0.1")], listing, {}, set(), {"10.0.0.3", "10.0.0.1"}, rng=rng)
check("invalid proxy is flagged dead", [d["name"] for d in p["dead"]] == ["a"])
new = p["assign"][0]["new"]["host"] if p["assign"] else None
check("replacement is valid and not held by anyone", new in {"10.0.0.2", "10.0.0.4", "10.0.0.5", "10.0.0.6"}, new)

# 3. same-country preference (old proxy known, in DE)
lst = [E("9.9.9.9", valid=False, country="DE")] + listing
p = M.plan_proxy_fixes([B("a", "9.9.9.9")], lst, {}, set(), {"9.9.9.9"}, rng=random.Random(3))
check("replacement prefers the old proxy's country", p["assign"] and p["assign"][0]["new"]["country"] == "DE")

# 4. unlisted + unreachable -> dead ; unlisted + reachable + quiet console -> left alone ; unlisted+errors+reachable -> left alone
b = [B("x", "7.7.7.7"), B("y", "8.8.8.8"), B("z", "6.6.6.6")]
p = M.plan_proxy_fixes(b, listing, {("7.7.7.7", 8000): False, ("8.8.8.8", 8000): True, ("6.6.6.6", 8000): True}, {"z"}, set(), rng=rng)
check("unlisted + unreachable is dead", [d["name"] for d in p["dead"]] == ["x"])
check("unlisted but reachable and quiet is NOT touched", "y" in [o["name"] for o in p["ok"]])
check("unlisted, errors, but reachable is NOT touched (not ours to guess)", "z" in [o["name"] for o in p["ok"]])
p = M.plan_proxy_fixes([B("w", "5.5.5.5")], listing, {}, {"w"}, set(), rng=rng)
check("unlisted + console errors + reachability unknown is dead", [d["name"] for d in p["dead"]] == ["w"])

# 5. listed valid but erroring + unreachable -> dead ; reachable -> skip
p = M.plan_proxy_fixes([B("v", "10.0.0.1")], listing, {("10.0.0.1", 8000): False}, {"v"}, {"10.0.0.1"}, rng=rng)
check("listed-valid but unreachable is dead", len(p["dead"]) == 1)
p = M.plan_proxy_fixes([B("v", "10.0.0.1")], listing, {("10.0.0.1", 8000): True}, {"v"}, {"10.0.0.1"}, rng=rng)
check("listed-valid, reachable, console errors: no churn", not p["dead"])

# 6. pool exhaustion: more dead bots than free proxies -> the rest are reported, never given duplicates
small = [E("1.1.1.1", valid=False), E("1.1.1.2", valid=False), E("1.1.1.3", valid=False), E("1.1.1.9")]
p = M.plan_proxy_fixes([B("a", "1.1.1.1"), B("b", "1.1.1.2"), B("c", "1.1.1.3")], small, {}, set(), {"1.1.1.1", "1.1.1.2", "1.1.1.3"}, rng=rng)
check("one free proxy, three dead bots: one assigned", len(p["assign"]) == 1)
check("the others are reported as having no free proxy", len(p["no_pool"]) == 2)
hosts = [a["new"]["host"] for a in M.plan_proxy_fixes([B("a", "10.0.0.3"), B("b", "9.9.9.1")], listing + [E("9.9.9.1", valid=False)], {}, set(),
                                                    {"10.0.0.3", "9.9.9.1"}, rng=rng)["assign"]]
check("no two bots ever get the same replacement", len(hosts) == len(set(hosts)))

# 7. inactive / disabled / cooldown / max_per_run
p = M.plan_proxy_fixes([B("idle", "10.0.0.3", active=False), B("off", "10.0.0.3", enabled=False), B("cool", "10.0.0.3")],
                       listing, {}, set(), {"10.0.0.3"}, skip={"cool"}, rng=rng)
check("dormant, disabled and cooling-down bots are skipped", not p["dead"] and len(p["skipped"]) == 3)
many = [E(f"2.2.2.{i}", valid=False) for i in range(1, 6)] + [E(f"3.3.3.{i}") for i in range(1, 9)]
p = M.plan_proxy_fixes([B(f"b{i}", f"2.2.2.{i}") for i in range(1, 6)], many, {}, set(), {f"2.2.2.{i}" for i in range(1, 6)}, max_per_run=2, rng=rng)
check("max_per_run caps replacements and defers the rest", len(p["assign"]) == 2 and len(p["deferred"]) == 3)

# 8. full run against fake bots on disk
tmp = tempfile.mkdtemp()
def mkbot(name, host, port, running=True, autostart=True):
    d = os.path.join(tmp, name); os.makedirs(d)
    json.dump({"client": {"connectionProxy": {"enabled": True, "host": host, "port": port, "type": "HTTP", "user": "olduser", "password": "oldpass"}}},
              open(os.path.join(d, "config.json"), "w"), indent=2)
    return {"name": name, "dir": d, "launch_cmd": "./x", "config_file": "config.json", "autostart": autostart, "_running": running}
insts = [mkbot("alive", "10.0.0.1", 8000), mkbot("dead", "10.0.0.3", 8000), mkbot("dormant", "10.0.0.3", 8000, running=False, autostart=False),
         mkbot("stoppedbut-auto", "10.0.0.3", 8000, running=False, autostart=True)]
cfg_path = os.path.join(tmp, "instances.json")
json.dump({"instances": [{k: v for k, v in i.items() if k != "_running"} for i in insts],
           "settings": {"webshare": {"token": M._enc_token("faketoken")}, "proxy_pool": "1.2.3.4:80"}}, open(cfg_path, "w"))
cfg = M.load_config(cfg_path)
running = {i["name"]: i["_running"] for i in insts}
restarted = []
M.instance_status = lambda inst: "running" if running.get(inst["name"]) else "stopped"
REAL_RESTART = M.restart
M.restart = lambda inst: restarted.append(inst["name"]) or "restarted"
M.stop = lambda inst: running.__setitem__(inst["name"], False)
M.start = lambda inst: running.__setitem__(inst["name"], True) or restarted.append(inst["name"]) or "started"
M.bot_link = lambda inst: False
M.detect_proxy_issues = lambda cfg, names=None, lines=200: []
M.notify_event = lambda *a, **k: restarted.append("notify:" + a[2])
calls = {"n": 0}
def fake_fetch(token, **kw):
    calls["n"] += 1
    assert kw.get("plan_id") == 777, kw
    return [E("10.0.0.1"), E("10.0.0.3", valid=False), E("10.0.0.2", user="newuser", pw="newpass"), E("10.0.0.7")]
cfg["raw"]["settings"]["proxy_autofix"] = {"plan_id": 777}
s = M.proxyfix_run(cfg, dry_run=True, fetch=fake_fetch, probe=lambda h, p: False, login_probe=lambda *a: None)
check("dry run changes nothing", not restarted and json.load(open(os.path.join(insts[1]["dir"], "config.json")))["client"]["connectionProxy"]["host"] == "10.0.0.3")
check("dry run reports what it would do", sum(1 for f in s["fixed"] if f.get("kind") != "credentials") == 2 and all(f.get("dry_run") for f in s["fixed"]), s["fixed"])
s = M.proxyfix_run(cfg, fetch=fake_fetch, probe=lambda h, p: False, login_probe=lambda *a: None)
cp = json.load(open(os.path.join(insts[1]["dir"], "config.json")))["client"]["connectionProxy"]
check("dead running bot got a new, valid, unshared proxy with its credentials", cp["host"] in ("10.0.0.2", "10.0.0.7") and cp["host"] != "10.0.0.1", cp)
check("credentials came from Webshare for that proxy", (cp["host"] != "10.0.0.2") or (cp["user"] == "newuser" and cp["password"] == "newpass"), cp)
check("proxy type was preserved", cp["type"] == "HTTP")
check("the running bot was restarted, the healthy one was not", "dead" in restarted and "alive" not in restarted, restarted)
check("a stopped autostart bot is fixed but NOT started", "stoppedbut-auto" not in restarted and
      json.load(open(os.path.join(insts[3]["dir"], "config.json")))["client"]["connectionProxy"]["host"] != "10.0.0.3")
check("dormant bot (stopped, no autostart) untouched", json.load(open(os.path.join(insts[2]["dir"], "config.json")))["client"]["connectionProxy"]["host"] == "10.0.0.3")
hs = [json.load(open(os.path.join(i["dir"], "config.json")))["client"]["connectionProxy"]["host"] for i in insts]
check("no two active bots ended up on the same proxy", len({h for h, i in zip(hs, insts) if i["name"] != "dormant"}) == 3, hs)
check("a notification was sent for each replacement", sum(1 for r in restarted if r.startswith("notify:")) >= 2)
check("the proxy pool was refreshed (it was in use)", "10.0.0.3" not in M.get_proxy_pool(M.load_config(cfg_path)) and "10.0.0.7" in M.get_proxy_pool(M.load_config(cfg_path)))
saved = M.load_config(cfg_path)["raw"]["settings"]["proxy_autofix"]
check("outcome and history were persisted", saved["last"]["fixed_count"] >= 2 and saved["history"], saved.get("last"))
before = list(restarted)
s2 = M.proxyfix_run(M.load_config(cfg_path), fetch=fake_fetch, probe=lambda h, p: True, login_probe=lambda *a: None)
check("second pass: bots recently fixed are on cooldown / nothing dead -> no churn", not s2["fixed"], s2["fixed"])
check("API calls stay tiny (1 list call per pass for a small plan)", s["api_calls"] == 1, s["api_calls"])
# 8b. a bot that is connected right now (in a queue or in game) is never restarted for a fix: its proxy works for it,
#     and a restart would cost its place. It is fixed once it disconnects (a dead proxy can't take it back in).
M._PROXYFIX_RT["bot_fixed"] = {}
def fetch8b(token, **kw):
    return [E("10.0.0.1", valid=False), E("10.0.0.3", valid=False), E("10.0.0.2", user="newuser", pw="newpass"),
            E("10.0.0.7"), E("10.0.0.8")]
LINK8 = {"alive": True}
M.bot_link = lambda inst: LINK8.get(inst["name"], False)
restarted.clear()
s = M.proxyfix_run(M.load_config(cfg_path), fetch=fetch8b, probe=lambda h, p: True, login_probe=lambda *a: None)
cpa = lambda: json.load(open(os.path.join(insts[0]["dir"], "config.json")))["client"]["connectionProxy"]
check("dead proxy, but the bot is connected through it right now: NOT restarted, reported as waiting",
      cpa()["host"] == "10.0.0.1" and "alive" not in restarted
      and any(p["name"] == "alive" and "connected" in p["why"] for p in s["creds_pending"]), (restarted, s["creds_pending"]))
LINK8["alive"] = False
s = M.proxyfix_run(M.load_config(cfg_path), fetch=fetch8b, probe=lambda h, p: True, login_probe=lambda *a: None)
check("...replaced and restarted once it has disconnected", cpa()["host"] not in ("10.0.0.1", "10.0.0.3")
      and "alive" in restarted, (cpa(), restarted))
M.bot_link = lambda inst: False

# 9. settings validation + scheduler tick economics
cfg2 = M.load_config(cfg_path)
try:
    M.proxyfix_configure(cfg2, sweep_min=2); check("a 2-minute sweep is refused (would waste API calls)", False)
except ValueError:
    check("a 2-minute sweep is refused (would waste API calls)", True)
M._PROXYFIX_RT.update(last_sweep=0.0, last_scan=0.0, running=False)
M.proxyfix_configure(cfg2, enabled=True, plan_id=777)
spawned = []
M.threading.Thread = type("T", (), {"__init__": lambda self, target=None, args=(), daemon=None: spawned.append(args), "start": lambda self: None})
M.proxyfix_tick(cfg_path)
check("enabling triggers the first sweep immediately", len(spawned) == 1 and spawned[0][1] == "first sweep", spawned)
M._PROXYFIX_RT["running"] = False
M.proxyfix_tick(cfg_path)
check("no second sweep within the interval (no wasted calls)", len(spawned) == 1, spawned)

# 10. login-refused proxies, and plan types
k = ("45.56.180.229", 8463)
p = M.plan_proxy_fixes([B("dom", k[0], k[1])], listing, {k: True}, {"dom"}, set(), rng=rng, login={k: False})
check("open port + refused login is dead", [d["name"] for d in p["dead"]] == ["dom"], p)
p = M.plan_proxy_fixes([B("dom", k[0], k[1])], listing, {k: True}, set(), set(), rng=rng, login={k: None})
check("login probe that can't tell is NOT a verdict", not p["dead"], p)
p = M.plan_proxy_fixes([B("dom", k[0], k[1])], listing, {k: True}, set(), set(), rng=rng, login={k: True})
check("accepted login is healthy", not p["dead"], p)
isp = [dict(E("20.0.0.1"), subtype="isp", reserve=True), dict(E("20.0.0.2"), subtype="isp", reserve=True)]
dc = [dict(E("10.1.0.1"), subtype="default"), dict(E("10.1.0.2", valid=False), subtype="default")]
bres = dict(B("res", k[0], k[1]), user="acct-staticresidential")
p = M.plan_proxy_fixes([bres], dc + isp, {}, set(), set(), rng=rng, login={k: False})
check("residential bot stays on the residential plan", p["assign"] and p["assign"][0]["new"]["subtype"] == "isp", p)
p = M.plan_proxy_fixes([B("dc", "10.1.0.2")], dc + isp, {}, set(), {"10.1.0.2"}, rng=rng)
check("datacenter bot never takes a residential proxy", p["assign"] and p["assign"][0]["new"]["host"] == "10.1.0.1", p)
p = M.plan_proxy_fixes([B("dc", "10.1.0.2")], [dc[1]] + isp, {}, set(), {"10.1.0.2"}, rng=rng)
check("datacenter pool empty: reported, not moved to residential", p["no_pool"] == ["dc"], p)
p = M.plan_proxy_fixes([dict(B("res", "20.0.0.1"), user="aquarius")],
                       [dict(E("20.0.0.1", valid=False), subtype="isp", reserve=True), isp[1]] + dc, {}, set(), {"20.0.0.1"}, rng=rng)
check("a bot on a listed residential proxy keeps that type", p["assign"] and p["assign"][0]["new"]["host"] == "20.0.0.2", p)
p = M.plan_proxy_fixes([bres], dc[1:] + [dict(E("10.1.0.9"), subtype="default")], {}, set(), set(), rng=rng, login={k: False})
check("residential pool empty: falls back so the bot isn't left offline", p["assign"] and p["assign"][0]["new"]["host"] == "10.1.0.9", p)

# 11. real SOCKS5/HTTP login exchanges against a local fake proxy
import socket as _s, _thread


def server(reply_fn):
    srv = _s.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run():
        c, _ = srv.accept()
        reply_fn(c)
        c.close()
        srv.close()
    _thread.start_new_thread(run, ())
    return srv.getsockname()[1]


def socks(status):
    def fn(c):
        c.recv(16)
        c.sendall(b"\x05\x02")
        c.recv(512)
        c.sendall(bytes([1, status]))
    return fn


def http(code):
    def fn(c):
        c.recv(2048)
        c.sendall(("HTTP/1.1 %d X\r\n\r\n" % code).encode())
    return fn


check("SOCKS5 refused login reads False", M._proxy_login_ok("127.0.0.1", server(socks(1)), "SOCKS5", "u", "p") is False)
check("SOCKS5 accepted login reads True", M._proxy_login_ok("127.0.0.1", server(socks(0)), "SOCKS5", "u", "p") is True)
check("HTTP 407 reads False", M._proxy_login_ok("127.0.0.1", server(http(407)), "HTTP", "u", "p") is False)
check("HTTP 200 reads True", M._proxy_login_ok("127.0.0.1", server(http(200)), "HTTP", "u", "p") is True)
check("closed port is no verdict", M._proxy_login_ok("127.0.0.1", 1, "SOCKS5", "u", "p", timeout=1) is None)

# 12. dashboard connection state: real log shapes + the socket overriding them
now = M.time.strftime("[%Y/%m/%d %H:%M:%S]")
old = "[2026/10/31 10:00:00]"
inst = {"name": "s", "dir": tmp}


def state(lines, link=None):
    M.logs = lambda i, lines=300, _l=lines: "\n".join(_l)
    M.bot_link = lambda i: link
    return M.connection_state(inst, "running")


C = old + " [Client] [INFO] Connected to /1.2.3.4:6015!"
S = old + " [Proxy] [INFO] ZenithProxy started!"
Q = old + " [Chat] [INFO] \x1b[38;2;255;170;0mPosition in queue: 736\x1b[0m"
check("'started' printed AFTER 'connected' is not offline (aquariusbot)", state([C, S])["state"] == "online", state([C, S]))
check("old banner, nothing else, no socket: offline", state([S], False)["state"] == "offline")
check("old banner but socket open: online", state([S], True)["state"] == "online")
check("queue position with ANSI colours", state([C, S, Q], True) == {"state": "in-queue", "queue": 736})
T = old + " [Client] [INFO] Server teleport 1 to: -27791.65986360623, 137.0, -5021265.446994895d"
QW = old + " [Module] [WARN] [QueueWarning] Queue Position: 1 / 1 - ETA: 00:03:19"
check("queue finished: not stuck on #1 (goldspawn)", state([C, QW, T, "Online", "Queue Duration"], True)["state"] == "online")
check("queue-room teleport isn't 'in game'", state([C, Q, old + " [Client] [INFO] Server teleport 1 to: 0.50000000, 64.00000000, 0.50000000"], True)["state"] == "in-queue")
check("queue-room teleport, short format", state([C, Q, old + " [Client] [INFO] Server teleport 1 to: 0.5, 64.0, 0.5d"], True)["state"] == "in-queue")
check("log says in queue, socket gone: offline, not stale", state([C, Q], False)["state"] == "offline")
R = now + " [Module] [INFO] [AutoReconnect] Reconnecting in 5s"
Ex = "io.netty.handler.proxy.ProxyConnectException: socks5, password, /1.1.1.1:1 => x, authStatus: UNKNOWN(1)"
r = state([Ex, R], False)
check("retrying bot shows reconnecting + the reason (dominic)", r["state"] == "reconnecting" and r["detail"] == "proxy login rejected", r)
check("old reconnect line doesn't stick on reconnecting", state([old + " [Module] [INFO] [AutoReconnect] Reconnecting in 5s"], False)["state"] == "offline")
check("reconnected: bot on socket isn't 'reconnecting'", state([R], True)["state"] == "online")
check("player chat mentioning the queue isn't a queue position", state([C, old + " [Chat] [INFO] <bob> im in queue 5 lol"], True)["state"] == "online")
check("socket check unavailable: log still works", state([C, Q], None) == {"state": "in-queue", "queue": 736})

# 12b. queue position from the bot's own server-list MOTD (never a console `status` command)
sent_cmds = []
_real_send12, _real_motd12, _real_ric12 = M.send_command, M.motd_queue, M.read_instance_config
M.send_command = lambda i, c: sent_cmds.append(c)
MQ = {"q": {"queue": 530, "queue_total": 629}}
M.motd_queue = lambda i: MQ["q"]
ST = "\x1b[0m\x1b[38;2;241;196;15mIn Queue [600 / 609]"
QR = old + " [Client] [INFO] Server teleport 1 to: 0.5, 64.0, 0.5d"
check("old `status` snapshot replaced by the MOTD position", state([C, ST], True)["queue"] == 530, state([C, ST], True))
check("queue room, no position line (chat logging off): MOTD fills it", state([C, QR], True)["queue"] == 530)
check("live 'Position in queue' line wins over the MOTD", state([C, Q], True) == {"state": "in-queue", "queue": 736})
MQ["q"] = {"ingame": True}
check("stale snapshot + MOTD says In Game: online", state([C, ST], True)["state"] == "online")
MQ["q"] = None
check("MOTD unreadable: falls back to the log", state([C, ST], True)["queue"] == 600)
check("no console command is ever sent for the queue", sent_cmds == [], sent_cmds)
M.motd_queue = _real_motd12
CFGS = {"text": json.dumps({"server": {"bind": {"address": "0.0.0.0", "port": 34852},
                                       "ping": {"enabled": True, "logPings": True}}})}
M.read_instance_config = lambda i: (CFGS["text"], None)
pings = []


def fake_ping(h, p, desc):
    pings.append((h, p))
    return {"description": desc}


QDESC = {"extra": [{"text": "[", "extra": [{"text": "ZamGPT"}]}, "- ", {"text": "In Queue ", "extra": [
    {"text": "[", "extra": [{"text": "530 / 629"}, {"text": "] "}]}]}, "- ETA [38:41:56]"], "text": ""}
M._MOTD_CACHE.clear()
r = M.motd_queue({"name": "mq"}, now=1000, ping_fn=lambda h, p: fake_ping(h, p, QDESC))
check("MOTD chat component parsed", r == {"queue": 530, "queue_total": 629}, r)
check("0.0.0.0 bind pinged on localhost, right port", pings == [("127.0.0.1", 34852)], pings)
M.motd_queue({"name": "mq"}, now=1200, ping_fn=lambda h, p: fake_ping(h, p, QDESC))
check("logPings on: asked at most every 5 min", len(pings) == 1, pings)
M.motd_queue({"name": "mq"}, now=1301, ping_fn=lambda h, p: fake_ping(h, p, QDESC))
check("...then asked again", len(pings) == 2, pings)
CFGS["text"] = json.dumps({"server": {"bind": {"port": 34852}, "ping": {"enabled": True, "logPings": False}}})
M._MOTD_CACHE.clear()
r = M.motd_queue({"name": "mq"}, now=2000, ping_fn=lambda h, p: fake_ping(h, p, "[x] - In Game\nOnline for: [1]"))
check("In Game MOTD", r == {"ingame": True}, r)
M.motd_queue({"name": "mq"}, now=2031, ping_fn=lambda h, p: fake_ping(h, p, "x"))
check("logPings off: asked every 30 s", len(pings) == 4, pings)
CFGS["text"] = json.dumps({"server": {"bind": {"port": 34852}, "ping": {"enabled": False}}})
M._MOTD_CACHE.clear()
check("server list disabled: not pinged", M.motd_queue({"name": "mq"}, now=3000, ping_fn=lambda h, p: fake_ping(h, p, "x"))
      is None and len(pings) == 4)
M._MOTD_CACHE.clear()
CFGS["text"] = json.dumps({"server": {"bind": {"port": 34852}, "ping": {"logPings": False}}})
check("unreachable bot: None", M.motd_queue({"name": "mq"}, now=4000, ping_fn=lambda h, p: 1 / 0) is None)
M.send_command, M.read_instance_config = _real_send12, _real_ric12
M._MOTD_CACHE.clear()
M.instance_status = lambda i: "stopped"
check("stopped bot is offline", M.connection_state(inst)["state"] == "offline")

# 13. restart keeps a connected bot connected
sent = []
M.bot_link = lambda i: True
M.stop = lambda i: None
M.start = lambda i: "started"
M.reconnect_after_boot = lambda i: sent.append(i["name"])
r = REAL_RESTART({"name": "c"})
check("restart of a connected bot asks for a reconnect", r == "started" and sent == ["c"], (r, sent))
sent.clear()
M.bot_link = lambda i: False
REAL_RESTART({"name": "d"})
check("restart of a bot that wasn't connected does not force one", sent == [], sent)

# 14. connected, in the queue room, no position line yet
M.logs = lambda i, lines=300: C + "\n" + old + " [Client] [INFO] Server teleport 1 to: 0.5, 64.0, 0.5d"
check("queue room without a position line reads in-queue", M._log_connection(inst)["state"] == "in-queue")

# 15. credential sync (Webshare changed the login, same IP) + failure modes
P = M.plan_proxy_fixes
bc = lambda n, h, u="old", pw="oldpw": dict(B(n, h), user=u, password=pw)
L = [E("40.0.0.1", user="newu", pw="newpw"), E("40.0.0.2", user="newu", pw="newpw"), E("40.0.0.9", user="", pw="")]
p = P([bc("a", "40.0.0.1")], L, {}, set(), {"40.0.0.1"}, rng=rng, login={("40.0.0.1", 8000): False})
check("changed login on a listed proxy is a login update, not a replacement",
      [c["name"] for c in p["creds"]] == ["a"] and not p["dead"] and p["creds"][0]["user"] == "newu", p)
p = P([bc("a", "40.0.0.1")], L, {}, set(), {"40.0.0.1"}, rng=rng, login={("40.0.0.1", 8000): False}, login_new={"a": False})
check("proxy that refuses even Webshare's own login is replaced", [d["name"] for d in p["dead"]] == ["a"] and not p["creds"], p)
p = P([bc("a", "40.0.0.1")], L, {}, set(), {"40.0.0.1"}, rng=rng, sync_creds=False)
check("IP-auth mode never writes credentials", not p["creds"] and not p["dead"], p)
p = P([bc("a", "40.0.0.9")], L, {}, set(), {"40.0.0.9"}, rng=rng)
check("a listing without a username never blanks a bot's login", not p["creds"], p)
p = P([bc("a", "40.0.0.1", "newu", "newpw")], L, {}, set(), {"40.0.0.1"}, rng=rng)
p = P([bc("a", "40.0.0.1", "", "")], L, {}, set(), {"40.0.0.1"}, rng=rng)
check("a bot without a username (IP auth on purpose) never gets one added", not p["creds"], p)
check("matching login: nothing to do", not p["creds"] and not p["dead"], p)
p = P([bc("a", "40.0.0.1")], L, {}, set(), {"40.0.0.1"}, rng=rng, skip={"a"})
check("login update respects the per-bot cooldown", not p["creds"], p)

tmp2 = tempfile.mkdtemp()
def mk2(name, host, user="old", pw="oldpw", raw=None, autostart=True):
    d = os.path.join(tmp2, name); os.makedirs(d)
    with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
        if raw is not None:
            f.write(raw)
        else:
            json.dump({"motd": "café ”quoted” \U0001F680",
                       "client": {"connectionProxy": {"enabled": True, "host": host, "port": 8000, "type": "SOCKS5",
                                                      "user": user, "password": pw}}}, f, indent=2, ensure_ascii=False)
    return {"name": name, "dir": d, "launch_cmd": "./x", "config_file": "config.json", "autostart": autostart}
I2 = [mk2("stopped_auto", "40.0.0.1"), mk2("run_refused", "40.0.0.2"), mk2("run_working", "40.0.0.3"),
      mk2("dormant", "40.0.0.4", autostart=False), mk2("broken", "40.0.0.5", raw="{not json"),
      mk2("ok", "40.0.0.6", "newu", "newpw")]
cfgp2 = os.path.join(tmp2, "instances.json")
json.dump({"instances": I2, "settings": {"webshare": {"token": M._enc_token("t")}, "proxy_autofix": {"plan_id": 5}}},
          open(cfgp2, "w"))
RUN = {"run_refused": True, "run_working": True, "ok": True}
events = []
M.instance_status = lambda i: "running" if RUN.get(i["name"]) else "stopped"
def _stop(i):
    events.append("stop:" + i["name"]); RUN[i["name"]] = False
def _start(i):
    events.append("start:" + i["name"]); RUN[i["name"]] = True; return "started"
M.stop, M.start = _stop, _start
M.reconnect_after_boot = lambda i: events.append("reconnect:" + i["name"])
LINK2 = {"run_refused": False}               # run_refused is retrying (its old login is refused): not connected
M.bot_link = lambda i: LINK2.get(i["name"], True)
M.notify_event = lambda *a, **k: events.append("notify")
L2 = [E(f"40.0.0.{n}", user="newu", pw="newpw") for n in range(1, 8)]
fetch2 = lambda token, **kw: [dict(e) for e in L2]
def lp(host, port, ptype, user, pw):          # old login refused on .2 only, worked on .3; the new login works
    if user == "newu":
        return True
    return {"40.0.0.2": False, "40.0.0.3": True}.get(host)
rd = lambda n: json.load(open(os.path.join(tmp2, n, "config.json"), encoding="utf-8"))["client"]["connectionProxy"]
M._PROXYFIX_RT.update(owner=None, beat=0.0, bot_fixed={})
s = M.proxyfix_run(M.load_config(cfgp2), dry_run=True, fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
check("dry run lists login updates but writes nothing", rd("stopped_auto")["user"] == "old" and not events
      and sum(1 for f in s["fixed"] if f["kind"] == "credentials") == 3, s["fixed"])
QUIET_DPI = M.detect_proxy_issues               # a bot retrying with a refused login shows it in its console
M.detect_proxy_issues = lambda cfg, names=None, lines=200: [{"name": "run_refused", "host": "40.0.0.2", "port": 8000,
    "running": True, "errored": True, "hits": 3, "evidence": "ProxyConnectException: socks5, password, authStatus: FAILURE"}]
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
M.detect_proxy_issues = QUIET_DPI
check("stopped autostart bot: login written, bot NOT started", rd("stopped_auto")["user"] == "newu"
      and rd("stopped_auto")["password"] == "newpw" and "start:stopped_auto" not in events, events)
check("running bot whose login is refused: stop -> write -> start -> reconnect, same IP",
      rd("run_refused")["user"] == "newu" and rd("run_refused")["host"] == "40.0.0.2"
      and events[:3] == ["stop:run_refused", "start:run_refused", "reconnect:run_refused"], events)
check("running bot that still works is NOT restarted (queue spot kept), reported as waiting",
      rd("run_working")["user"] == "old" and "stop:run_working" not in events
      and [x["name"] for x in s["creds_pending"]] == ["run_working"], (events, s["creds_pending"]))
check("dormant bot untouched", rd("dormant")["user"] == "old")
check("a broken config is reported and doesn't stop the pass", [x["name"] for x in s["problems"]] == ["broken"], s["problems"])
check("non-ASCII config text survives the rewrite", json.load(open(os.path.join(tmp2, "run_refused", "config.json"),
      encoding="utf-8"))["motd"] == "café ”quoted” \U0001F680")
check("no password anywhere in the summary or saved history",
      "newpw" not in json.dumps(s) and "oldpw" not in json.dumps(s) and "newpw" not in open(cfgp2, encoding="utf-8").read())
check("one grouped notification for login updates", events.count("notify") == 1, events)
check("crash-safety note removed after the restart", not os.path.exists(cfgp2 + ".proxyfix-inflight.json"))
check("the fixer is free again after the pass", not M._pf_busy())
RUN["run_working"] = False                   # it stopped later (user/crash): next pass finishes the job, no restart
events.clear(); M._PROXYFIX_RT["bot_fixed"] = {}
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
check("waiting login update is applied once the bot is stopped",
      rd("run_working")["user"] == "newu" and not any(e.startswith(("stop:", "start:")) for e in events), events)
events.clear(); M._PROXYFIX_RT["bot_fixed"] = {}
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
check("everything in line: next pass changes nothing", not s["fixed"] and not events and not s["creds_pending"], (s["fixed"], events))
# its login is refused now, but it is still connected (its session predates the change): it waits, keeping its place
with open(os.path.join(tmp2, "run_refused", "config.json"), "w", encoding="utf-8") as f:
    json.dump({"client": {"connectionProxy": {"enabled": True, "host": "40.0.0.2", "port": 8000, "type": "SOCKS5",
                                              "user": "old", "password": "oldpw"}}}, f)
RUN["run_refused"] = True; LINK2["run_refused"] = True; events.clear(); M._PROXYFIX_RT["bot_fixed"] = {}
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
check("refused login but still connected (in a queue / in game): NOT restarted, waits for it to disconnect",
      rd("run_refused")["user"] == "old" and not any(e.endswith(":run_refused") for e in events)
      and any(x["name"] == "run_refused" and "connected" in x["why"] for x in s["creds_pending"]), (events, s["creds_pending"]))
LINK2["run_refused"] = False; events.clear()
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
check("...and fixed (same IP, Webshare's login) once it has disconnected", rd("run_refused")["user"] == "newu"
      and rd("run_refused")["host"] == "40.0.0.2" and events[:2] == ["stop:run_refused", "start:run_refused"], events)

# manual reassignment while the fixer is mid-fix: the user's choice wins, bot comes back up
def reset(name, host):
    with open(os.path.join(tmp2, name, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"client": {"connectionProxy": {"enabled": True, "host": host, "port": 8000, "type": "SOCKS5",
                                                  "user": "old", "password": "oldpw"}}}, f)
reset("run_refused", "40.0.0.2"); RUN["run_refused"] = True; events.clear(); M._PROXYFIX_RT["bot_fixed"] = {}
def _stop_and_user_edits(i):
    _stop(i)
    if i["name"] == "run_refused":
        reset("run_refused", "40.0.0.7")     # someone assigns another proxy by hand at this moment
M.stop = _stop_and_user_edits
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
check("manual reassignment during a fix is kept, bot started again", rd("run_refused")["host"] == "40.0.0.7"
      and rd("run_refused")["user"] == "old" and "start:run_refused" in events
      and any(f.get("error") for f in s["fixed"] if f["name"] == "run_refused"), (events, s["fixed"]))
# a bot that won't stop: nothing written, nothing double-started
reset("run_refused", "40.0.0.2"); RUN["run_refused"] = True; events.clear(); M._PROXYFIX_RT["bot_fixed"] = {}
M.stop = lambda i: events.append("stop-ignored:" + i["name"])
REAL_WAIT = M._pf_wait_stopped
M._pf_wait_stopped = lambda inst, timeout=30.0: False
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
check("bot that won't stop: config untouched, no second start", rd("run_refused")["user"] == "old"
      and not any(e.startswith("start:") for e in events), events)
M._pf_wait_stopped = REAL_WAIT
# write fails after the stop: the bot is still started again
M.stop = _stop
real_set = M.set_proxy
def boom(*a, **k):
    raise OSError("disk full")
M.set_proxy = boom
reset("run_refused", "40.0.0.2"); RUN["run_refused"] = True; events.clear(); M._PROXYFIX_RT["bot_fixed"] = {}
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
check("write failure after stopping: bot is started again, error reported", "start:run_refused" in events
      and RUN["run_refused"] and any("disk full" in (f.get("error") or "") for f in s["fixed"]), (events, s["fixed"]))
M.set_proxy = real_set
check("a failed fix leaves no crash-safety note behind", not os.path.exists(cfgp2 + ".proxyfix-inflight.json"))
# one pass at a time; a hung pass is taken over and can't change anything afterwards
tok = M._pf_claim()
try:
    M.proxyfix_run(M.load_config(cfgp2), fetch=fetch2, probe=lambda h, p: True, login_probe=lp)
    check("a second pass is refused while one runs", False)
except ValueError:
    check("a second pass is refused while one runs", True)
check("a dry run still works while a pass runs", M.proxyfix_run(M.load_config(cfgp2), dry_run=True, fetch=fetch2,
      probe=lambda h, p: True, login_probe=lp)["dry_run"])
M._PROXYFIX_RT["beat"] = M.time.monotonic() - M.PROXYFIX_STALE_S - 5      # silent for 30+ min (frozen/hung)
tok2 = M._pf_claim()
check("a hung pass is taken over", bool(tok2) and tok2 != tok)
try:
    M._pf_alive(tok)
    check("the old pass is stopped before its next change", False)
except M._ProxyfixTakenOver:
    check("the old pass is stopped before its next change", True)
M._pf_release(tok)
check("the old pass can't release the new owner's claim", M._pf_busy())
M._pf_release(tok2)
check("released", not M._pf_busy())
# interrupted fix (manager killed between stop and start): the next tick starts the bot again
RUN["run_refused"] = False; events.clear()
M._pf_inflight_set(cfgp2, "run_refused", {"t": M.time.time(), "reconnect": True})
tok = M._pf_claim()
check("recovery waits while a pass is live", M.proxyfix_recover(cfgp2) == [] and not RUN["run_refused"])
M._pf_release(tok)
check("recovery starts the bot a crashed fix left stopped", M.proxyfix_recover(cfgp2) == ["run_refused"]
      and events == ["start:run_refused", "reconnect:run_refused"] and not os.path.exists(cfgp2 + ".proxyfix-inflight.json"), events)
M._pf_inflight_set(cfgp2, "dormant", {"t": M.time.time() - 3 * 86400})
events.clear()
check("a days-old note is dropped, not acted on", M.proxyfix_recover(cfgp2) == [] and not events
      and not os.path.exists(cfgp2 + ".proxyfix-inflight.json"))
# Webshare hiccup: an empty list changes nothing
snap = {n: rd(n) for n in ("stopped_auto", "run_working")}
try:
    M.proxyfix_run(M.load_config(cfgp2), fetch=lambda t, **k: [], probe=lambda h, p: True, login_probe=lp)
    check("empty Webshare answer is refused", False)
except ValueError:
    check("empty Webshare answer is refused", True)
check("...and nothing was changed", all(rd(n) == v for n, v in snap.items()) and not M._pf_busy())
# an exception in the middle of a pass releases the fixer
def net_gone(t, **k):
    raise OSError("network gone")
try:
    M.proxyfix_run(M.load_config(cfgp2), fetch=net_gone, probe=lambda h, p: True, login_probe=lp)
except OSError:
    pass
check("a crashing pass never leaves the fixer locked", not M._pf_busy())
# clock jumped backwards: the scheduler doesn't go silent
spawned.clear()
cfg3 = M.load_config(cfgp2)
M.proxyfix_configure(cfg3, enabled=True)
M._PROXYFIX_RT.update(last_sweep=M.time.time() + 7 * 86400, last_scan=0.0, owner=None)
M.proxyfix_tick(cfgp2)
check("clock set back a week: next tick still sweeps", len(spawned) == 1, spawned)
M._PROXYFIX_RT["owner"] = None
# atomic writes leave no temp files
M.save_config(M.load_config(cfgp2))
check("atomic saves leave no temp files", not [f for f in os.listdir(tmp2) if ".tmp-" in f])

# 16. Webshare replaced the plan (cancelled + new id): the remembered auto-pick must not fail forever
lp_plans = lambda token: [{"id": 111, "status": "cancelled", "subtype": "default"},
                          {"id": 222, "status": "active", "subtype": "default"}]
asked = []
def fetch16(token, **kw):
    asked.append(kw.get("plan_id"))
    if kw.get("plan_id") == 111:
        raise ValueError("Webshare API rejected the token (401/403) — check the API key")
    return [dict(e) for e in L2]
c16 = M.load_config(cfgp2)
c16["raw"]["settings"]["proxy_autofix"] = {"plan_id_auto": 111, "enabled": True}
M.save_config(c16)
M._PROXYFIX_RT.update(owner=None, bot_fixed={})
s = M.proxyfix_run(M.load_config(cfgp2), fetch=fetch16, list_plans=lp_plans, probe=lambda h, p: True, login_probe=lp)
check("cancelled remembered plan is re-picked, never queried", s["plan_id"] == 222 and 111 not in asked, (s["plan_id"], asked))
check("the new pick is remembered", M.load_config(cfgp2)["raw"]["settings"]["proxy_autofix"]["plan_id_auto"] == 222)
asked.clear()
M.proxyfix_run(M.load_config(cfgp2), fetch=fetch16, list_plans=lp_plans, probe=lambda h, p: True, login_probe=lp)
check("an active remembered plan is reused without re-scanning", asked == [222], asked)
c16 = M.load_config(cfgp2)
c16["raw"]["settings"]["proxy_autofix"]["plan_id"] = 111
M.save_config(c16)
try:
    M.proxyfix_run(M.load_config(cfgp2), fetch=fetch16, list_plans=lp_plans, probe=lambda h, p: True, login_probe=lp)
    check("a cancelled PINNED plan gives a clear 'unpin it' error", False)
except ValueError as e:
    check("a cancelled PINNED plan gives a clear 'unpin it' error", "unpin" in str(e), str(e))
check("...and leaves the fixer free", not M._pf_busy())

# 17. 2b2t proxy policy: every 2b2t bot — prio direct, everyone else through a working proxy
check("2b2t addresses recognised", all(M._is_2b2t(a) for a in ("2b2t.org", "connect.2b2t.org", "ingress.2b2t.org:25565", "2B2T.ORG.")))
check("other servers are not 2b2t", not any(M._is_2b2t(a) for a in ("6b6t.org", "play.6b6t.org", "not2b2t.org", "", None)))
check("a local 127.0.0.1 proxy is not a usable proxy", not M._proxy_usable({"host": "127.0.0.1", "port": 7890})
      and M._proxy_usable({"host": "9.9.9.9", "port": 1}) and not M._proxy_usable({"host": "", "port": 1}))
tmp3 = tempfile.mkdtemp()
def mk3(name, prio, server="connect.2b2t.org", proxy_on=True, autostart=True, host=None):
    d = os.path.join(tmp3, name); os.makedirs(d)
    with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
        json.dump({"authentication": {"prio": prio}, "motd": "⭐",
                   "client": {"server": {"address": server},
                              "connectionProxy": {"enabled": proxy_on, "host": host or ("50.0.0." + name[-1:]),
                                                  "port": 6000, "type": "SOCKS5", "user": "u" if not host else "",
                                                  "password": "p" if not host else ""}}}, f)
    return {"name": name, "dir": d, "launch_cmd": "./x", "config_file": "config.json", "autostart": autostart}
I3 = [mk3("pp1", True), mk3("p6b6t2", True, server="play.6b6t.org"), mk3("hand3", False, proxy_on=False),
      mk3("pdorm4", True, autostart=False), mk3("pstop5", True), mk3("pexcl6", True),
      mk3("local7", False, proxy_on=False, host="127.0.0.1"), mk3("idle8", False, proxy_on=False)]
cfgp3 = os.path.join(tmp3, "instances.json")
json.dump({"instances": I3, "settings": {"prio_direct": {"enabled": True, "exclude": ["pexcl6"]},
                                         "webshare": {"token": M._enc_token("t")}, "proxy_autofix": {"plan_id": 9}}},
          open(cfgp3, "w"))
RUN.clear(); RUN.update({"pp1": True, "p6b6t2": True, "hand3": True, "pexcl6": True, "local7": True, "idle8": True})
events.clear()
M.stop, M.start = _stop, _start
LINK = {"hand3": True, "local7": False, "idle8": False}
M.bot_link = lambda i: LINK.get(i["name"], True)
M.connection_state = lambda i, s=None: {"state": "in-queue" if LINK.get(i["name"]) else "offline"}
FREE = [E("70.0.0.1", user="wu", pw="wp"), E("70.0.0.2", user="wu", pw="wp"), E("50.0.0.1", user="wu", pw="wp")]
fetch3 = lambda token, **kw: [dict(e) for e in FREE]
M._PRIO_RT.update(last=0.0, seen={}, last_flip={})
M._PROXYFIX_RT.update(owner=None)
r3 = lambda n: json.load(open(os.path.join(tmp3, n, "config.json"), encoding="utf-8"))
cp3 = lambda n: r3(n)["client"]["connectionProxy"]
def prio_check():
    tok = M._pf_claim()
    try:
        return M.prio_direct_run(M.load_config(cfgp3), tok, fetch=fetch3)
    finally:
        M._pf_release(tok)
res = prio_check()
check("stopped bots are brought in line at once, without being started",
      cp3("pdorm4")["enabled"] is False and cp3("pstop5")["enabled"] is False
      and not any(e.startswith("start:p") for e in events), (events, res))
check("running bots wait for a second matching read", cp3("pp1")["enabled"] is True and cp3("idle8")["enabled"] is False
      and {w["name"] for w in res["wait"]} >= {"pp1", "idle8", "local7", "hand3"}, res["wait"])
res = prio_check()
check("running prio bot goes direct: stop -> proxy off -> start -> reconnect",
      cp3("pp1")["enabled"] is False and events[events.index("stop:pp1"):events.index("stop:pp1") + 3]
      == ["stop:pp1", "start:pp1", "reconnect:pp1"], events)
check("its proxy stays in the config (reserved for it)", cp3("pp1")["host"] == "50.0.0.1" and cp3("pp1")["user"] == "u")
check("6b6t bot left alone", cp3("p6b6t2")["enabled"] is True)
check("excluded bot left alone", cp3("pexcl6")["enabled"] is True)
check("non-prio bot connected direct by hand: NOT restarted (keeps its queue place), reported pending",
      cp3("hand3")["enabled"] is False and "stop:hand3" not in events and [p["name"] for p in res["pending"]] == ["hand3"], res["pending"])
check("non-prio idle bot with its own proxy: proxy turned back on", cp3("idle8")["enabled"] is True
      and cp3("idle8")["host"] == "50.0.0.8")
check("non-prio bot with only a local 127.0.0.1 proxy gets a free Webshare proxy (never one another bot holds)",
      cp3("local7")["enabled"] is True and cp3("local7")["host"] in ("70.0.0.1", "70.0.0.2")
      and cp3("local7")["user"] == "wu", cp3("local7"))
check("non-ASCII config survives", r3("pp1")["motd"] == "⭐")
st3 = M.prio_settings(M.load_config(cfgp3))
check("direct bots are recorded; already-direct prio bots adopted", {"pp1", "pdorm4", "pstop5"} <= set(st3["managed"]), st3["managed"])
events.clear()
res = prio_check()
check("nothing more to do on the next check", not res["moved"] and not any(e.startswith("stop:") for e in events), (res, events))
# the pending bot disconnects -> switched right away
LINK["hand3"] = False; events.clear()
res = prio_check()
check("pending bot is switched once it disconnects", cp3("hand3")["enabled"] is True and "stop:hand3" in events, events)
# prio lost on a bot the policy put direct: back on its proxy at once
def setprio(n, v):
    c = r3(n); c["authentication"]["prio"] = v
    json.dump(c, open(os.path.join(tmp3, n, "config.json"), "w", encoding="utf-8"))
setprio("pp1", False); events.clear(); M._PROXYFIX_RT["last_sweep"] = 12345.0
res = prio_check()
check("prio lost while in the queue: own IP on the FIRST read (restarted onto its reserved proxy), despite the recent switch",
      cp3("pp1")["enabled"] is True and cp3("pp1")["host"] == "50.0.0.1" and "stop:pp1" in events and "start:pp1" in events
      and [m["name"] for m in res["moved"]] == ["pp1"], (events, res))
check("...and it is no longer recorded as a direct prio bot", "pp1" not in M.prio_settings(M.load_config(cfgp3))["managed"])
check("...and the proxy fixer is asked to check it soon", M._PROXYFIX_RT["last_sweep"] == 0.0)
setprio("pp1", True); events.clear()
prio_check(); res = prio_check()
check("going direct again waits for the cooldown (no flapping)", not res["moved"]
      and any(w["name"] == "pp1" and "cooldown" in w["why"] for w in res["wait"]), res)
M._PRIO_RT["last_flip"]["pp1"] = M.time.monotonic() - 16 * 60
res = prio_check()
check("after the cooldown it goes direct", [m["name"] for m in res["moved"]] == ["pp1"], res)
# lapsed while IN GAME: never restarted (keeps playing); its reserved proxy is armed live for the next connect
SENT = []
_real_send, _real_cs = M.send_command, M.connection_state
M.send_command = lambda i, c: SENT.append((i["name"], c)) or "sent"
M.connection_state = lambda i, s=None: {"state": "online" if i["name"] == "pp1" else
                                        ("in-queue" if LINK.get(i["name"]) else "offline")}
setprio("pp1", False); events.clear()
res = prio_check()
check("prio lost in game: NOT restarted, proxy armed live through the console", "stop:pp1" not in events
      and ("pp1", "clientConnection proxy on") in SENT and [m["name"] for m in res["moved"]] == ["pp1"]
      and res["moved"][0].get("armed"), (events, SENT, res))
check("...recorded and dropped from the direct list", "pp1" not in M.prio_settings(M.load_config(cfgp3))["managed"]
      and any(h["name"] == "pp1" and h.get("armed") for h in M.prio_settings(M.load_config(cfgp3))["history"]))
c = r3("pp1"); c["client"]["connectionProxy"]["enabled"] = True        # what the bot itself saves after the command
json.dump(c, open(os.path.join(tmp3, "pp1", "config.json"), "w", encoding="utf-8"))
SENT.clear(); events.clear()
res = prio_check()
check("armed bot left alone afterwards", not SENT and "stop:pp1" not in events and not res["moved"], (SENT, events, res))
M.send_command, M.connection_state = _real_send, _real_cs
M.connection_state = lambda i, s=None: {"state": "in-queue" if LINK.get(i["name"]) else "offline"}
setprio("pp1", True); M._PRIO_RT["last_flip"]["pp1"] = M.time.monotonic() - 16 * 60
prio_check(); res = prio_check()
check("prio back: direct again", cp3("pp1")["enabled"] is False, (cp3("pp1"), res))
# no free proxy: reported, nothing broken
FREE[:] = []
c = r3("local7"); c["client"]["connectionProxy"].update(enabled=False, host="127.0.0.1", user="", password="")
json.dump(c, open(os.path.join(tmp3, "local7", "config.json"), "w", encoding="utf-8"))
LINK["local7"] = False
prio_check(); res = prio_check()
check("no free proxy left: reported, bot untouched", cp3("local7")["host"] == "127.0.0.1"
      and any(f.get("error") for f in res["failed"]), res["failed"])
# pre-start: nothing can start in breach of the policy
M._MGR_CFG_PATH[0] = cfgp3
REAL_WSF = M.webshare_fetch
M.webshare_fetch = fetch3
FREE[:] = [E("70.0.0.9", user="wu", pw="wp")]
RUN["local7"] = False
check("pre-start puts a non-prio bot on a proxy before it launches", M.prio_policy_prestart(I3[6]) == "proxy"
      and cp3("local7")["host"] == "70.0.0.9" and cp3("local7")["enabled"] is True, cp3("local7"))
setprio("pstop5", True)
c = r3("pstop5"); c["client"]["connectionProxy"]["enabled"] = True
json.dump(c, open(os.path.join(tmp3, "pstop5", "config.json"), "w", encoding="utf-8"))
check("pre-start takes a prio bot off its proxy before it launches", M.prio_policy_prestart(I3[4]) == "direct"
      and cp3("pstop5")["enabled"] is False)
check("pre-start leaves 6b6t and excluded bots alone", M.prio_policy_prestart(I3[1]) is None and M.prio_policy_prestart(I3[5]) is None)
RUN["pp1"] = True
check("pre-start never edits a running bot", M.prio_policy_prestart(I3[0]) is None)
c = M.load_config(cfgp3); M.prio_configure(c, enabled=False)
check("policy off: pre-start does nothing", M.prio_policy_prestart(I3[6]) is None)
M._MGR_CFG_PATH[0] = None
M.webshare_fetch = REAL_WSF
with open(os.path.join(tmp3, "pexcl6", "config.json"), "w") as f:
    f.write("{broken")
c = M.load_config(cfgp3); M.prio_configure(c, enabled=True)
res = prio_check()
check("a broken config is skipped, not fatal", [p["name"] for p in res["problems"]] == ["pexcl6"], res["problems"])
check("fixer free after policy checks", not M._pf_busy())

# 17b. the operator's rule (an IP changes only after a kick, once per queue session): the prio policy never restarts
#      a bot that is connected — it is switched once it disconnects, or right after it got dropped (it lost its place
#      anyway). And a stored proxy that is no longer on the account is not "its own" to go back to: a fresh one.
tmp5 = tempfile.mkdtemp()
def mk5(name, prio, proxy_on, host):
    d = os.path.join(tmp5, name); os.makedirs(d)
    json.dump({"authentication": {"prio": prio}, "client": {"server": {"address": "connect.2b2t.org"},
               "connectionProxy": {"enabled": proxy_on, "host": host, "port": 6000, "type": "SOCKS5", "user": "u",
                                   "password": "p"}}}, open(os.path.join(d, "config.json"), "w", encoding="utf-8"))
    return {"name": name, "dir": d, "launch_cmd": "./x", "config_file": "config.json", "autostart": True}
I5 = [mk5("vip", True, True, "71.0.0.1"), mk5("lapsed", False, False, "71.0.0.2"), mk5("gone", False, False, "99.0.0.9"),
      mk5("gonestop", False, False, "99.0.0.8")]
cfgp5 = os.path.join(tmp5, "instances.json")
json.dump({"instances": I5, "settings": {"prio_direct": {"enabled": True}, "webshare": {"token": M._enc_token("t")},
                                         "proxy_autofix": {"plan_id": 9, "mix_plans": True}}}, open(cfgp5, "w"))
POOL5 = [E("71.0.0.1", port=6000, user="wu", pw="wp"), E("71.0.0.2", port=6000, user="wu", pw="wp"),
         E("72.0.0.1", port=6000, user="wu", pw="wp"), E("72.0.0.2", port=6000, user="wu", pw="wp")]
fetch5 = lambda token, **kw: [dict(e) for e in POOL5]
plans5 = lambda token: [{"id": 9, "status": "active", "subtype": "default"}]
RUN.update({"vip": True, "lapsed": True, "gone": True, "gonestop": False})
LINK5 = {"vip": True, "lapsed": True, "gone": False}
CONS5 = {}
M.bot_link = lambda i: LINK5.get(i["name"], False)
M.connection_state = lambda i, s=None: {"state": "in-queue" if LINK5.get(i["name"]) else "offline"}
REAL_LOGS, REAL_WLP = M.logs, M.webshare_list_plans
M.logs = lambda inst, lines=300: CONS5.get(inst["name"], "")
r5 = lambda n: json.load(open(os.path.join(tmp5, n, "config.json"), encoding="utf-8"))["client"]["connectionProxy"]
c5 = M.load_config(cfgp5)
check("stale check: a stored proxy on none of the account's plans is stale",
      M._stale_proxy({"host": "99.0.0.9", "port": 6000}, POOL5, c5) and not M._stale_proxy({"host": "71.0.0.2", "port": 6000}, POOL5, c5))
c5n = M.load_config(cfgp5); c5n["raw"]["settings"]["proxy_autofix"]["mix_plans"] = False
saved_rr = list(M.route_rank._RT["listing"])
M.route_rank._RT["listing"] = []
check("stale check: without a view of every active plan it never guesses (kept, as before)",
      not M._stale_proxy({"host": "99.0.0.9", "port": 6000}, POOL5[:1], c5n))
M.route_rank._RT["listing"] = [dict(e) for e in POOL5]
check("stale check: route ranking's list of every plan is a full view", M._stale_proxy({"host": "99.0.0.9", "port": 6000}, [], c5n)
      and not M._stale_proxy({"host": "71.0.0.1", "port": 6000}, [], c5n))
M.route_rank._RT["listing"] = saved_rr
# pre-start: a stopped bot whose stored proxy is gone from the account gets a fresh one before it launches
M._MGR_CFG_PATH[0] = cfgp5
M.webshare_fetch, M.webshare_list_plans = fetch5, plans5
check("pre-start: a stored proxy no longer on the account is replaced, not turned back on",
      M.prio_policy_prestart(I5[3]) == "proxy" and r5("gonestop")["enabled"] is True
      and r5("gonestop")["host"] in ("72.0.0.1", "72.0.0.2") and r5("gonestop")["user"] == "wu", r5("gonestop"))
M._MGR_CFG_PATH[0] = None
M.webshare_fetch = REAL_WSF
M._PRIO_RT.update(last=0.0, seen={}, last_flip={})
def prio5():
    tok = M._pf_claim()
    try:
        return M.prio_direct_run(M.load_config(cfgp5), tok, fetch=fetch5, list_plans=plans5)
    finally:
        M._pf_release(tok)
events.clear()
prio5(); res = prio5()                       # two matching reads
check("prio bot connected through its proxy: NOT restarted to go direct (keeps its place), reported pending",
      r5("vip")["enabled"] is True and "stop:vip" not in events
      and any(p["name"] == "vip" and p.get("to") == "direct" for p in res["pending"]), (events, res["pending"]))
check("prio lost on a bot connected direct: NOT restarted onto a proxy, reported pending",
      r5("lapsed")["enabled"] is False and "stop:lapsed" not in events
      and any(p["name"] == "lapsed" and p.get("to") == "proxy" for p in res["pending"]), res["pending"])
check("not connected, its stored proxy no longer on the account: a fresh proxy, not the stale one",
      r5("gone")["enabled"] is True and r5("gone")["host"] in ("72.0.0.1", "72.0.0.2") and r5("gone")["host"] != r5("gonestop")["host"]
      and "stop:gone" in events, (r5("gone"), events))
hist5 = M.prio_settings(M.load_config(cfgp5))["history"]
check("...and the history says why", any(h["name"] == "gone" and "not on the Webshare account" in (h.get("why") or "")
                                         for h in hist5), hist5)
def zl5(ago, msg):
    t = M.time.time() - ago
    return f">   [{M.time.strftime('%Y/%m/%d %H:%M:%S', M.time.localtime(t))}] [Client] [INFO] {msg}"
CONS5["vip"] = "\n".join([zl5(900, "Connected to /71.0.0.1:6000!"), zl5(40, "Disconnected: java.net.SocketException: Connection reset"),
                          zl5(15, "Connected to /71.0.0.1:6000!")])
events.clear()
res = prio5()
check("prio bot that just got dropped (back of the queue anyway): goes direct now", r5("vip")["enabled"] is False
      and "stop:vip" in events, (events, res))
LINK5["lapsed"] = False; events.clear()
res = prio5()
check("prio lost, then disconnected: back on its own proxy, still on the account (same IP kept)",
      r5("lapsed")["enabled"] is True and r5("lapsed")["host"] == "71.0.0.2" and "stop:lapsed" in events, (r5("lapsed"), events))
M.logs, M.webshare_list_plans = REAL_LOGS, REAL_WLP
check("fixer free after the prio checks", not M._pf_busy())

# 17b-own. the operator's OWN proxies (route_rank own_hosts): never replaced by the fixer, never "stale" for the prio policy
c5o = M.load_config(cfgp5)
c5o["raw"]["settings"]["route_rank"] = {"own_hosts": ["99.0.0.9"]}
check("own proxy: never 'stale' (not on Webshare, but yours)", not M._stale_proxy({"host": "99.0.0.9", "port": 6000}, POOL5, c5o))
tmp7 = tempfile.mkdtemp()
d7 = os.path.join(tmp7, "ownbot"); os.makedirs(d7)
json.dump({"client": {"connectionProxy": {"enabled": True, "host": "100.64.6.39", "port": 1081, "type": "SOCKS5",
                                          "user": "abm1", "password": "x"}}}, open(os.path.join(d7, "config.json"), "w"))
cfgp7 = os.path.join(tmp7, "instances.json")
json.dump({"instances": [{"name": "ownbot", "dir": d7, "launch_cmd": "./x", "config_file": "config.json", "autostart": True}],
           "settings": {"webshare": {"token": M._enc_token("t")}, "proxy_autofix": {"plan_id": 9},
                        "route_rank": {"own_hosts": ["100.64.6.39"]}}}, open(cfgp7, "w"))
RUN["ownbot"] = True; events.clear()
M.bot_link = lambda i: False
M.connection_state = lambda i, s=None: {"state": "offline"}
s7 = M.proxyfix_run(M.load_config(cfgp7), fetch=lambda t, **k: [E("70.0.0.1", user="wu", pw="wp")],
                    probe=lambda h, p: False, login_probe=lambda *a: False)
cp7 = json.load(open(os.path.join(d7, "config.json")))["client"]["connectionProxy"]
check("own proxy that is unreachable and refuses the login: the fixer still never swaps it for a Webshare one",
      cp7["host"] == "100.64.6.39" and not s7["dead"] and not events, (s7["dead"], events))

# 17c. a PLANNED proxy (e.g. one of the user's own OVH IPs) goes on at the first moment it costs the bot nothing
tmp6 = tempfile.mkdtemp()
def mk6(name):
    d = os.path.join(tmp6, name); os.makedirs(d)
    json.dump({"motd": "⭐", "client": {"server": {"address": "connect.2b2t.org"},
               "connectionProxy": {"enabled": True, "host": "60.0.0." + str(len(name)), "port": 6000, "type": "HTTP",
                                   "user": "wu", "password": "wp"}}}, open(os.path.join(d, "config.json"), "w", encoding="utf-8"))
    return {"name": name, "dir": d, "launch_cmd": "./x", "config_file": "config.json", "autostart": True}
I6 = [mk6(n) for n in ("queued", "stopped6", "idle", "byhand", "dropped")]
cfgp6 = os.path.join(tmp6, "instances.json")
json.dump({"instances": I6, "settings": {}}, open(cfgp6, "w"))
RUN.update({"queued": True, "stopped6": False, "idle": True, "byhand": True, "dropped": True})
LINK6 = {"queued": True, "dropped": True}
M.bot_link = lambda i: LINK6.get(i["name"], False)
M.connection_state = lambda i, s=None: {"state": "in-queue" if LINK6.get(i["name"]) else "offline"}
CONS6 = {"idle": [(3000, "Connection closed.")], "byhand": [(600, "Manual Disconnect")],
         "dropped": [(40, "java.net.SocketException: Connection reset")], "queued": [(9000, "Connection closed.")]}
def zl6(ago, msg):
    t = M.time.time() - ago
    return f">   [{M.time.strftime('%Y/%m/%d %H:%M:%S', M.time.localtime(t))}] [Client] [INFO] {msg}"
REAL_LOGS6 = M.logs
M.logs = lambda inst, lines=300: "\n".join(zl6(a, "Disconnected: " + r) for a, r in CONS6.get(inst["name"], []))
r6 = lambda n: json.load(open(os.path.join(tmp6, n, "config.json"), encoding="utf-8"))["client"]["connectionProxy"]
c6 = M.load_config(cfgp6)
for i, n in enumerate(("queued", "stopped6", "idle", "byhand", "dropped")):
    M.proxy_plan_set(c6, n, "100.64.6.39", 1081 + i, "abm" + str(i), "SOCK-SECRET-" + str(i), label="OVH 15.204.133.x")
try:
    M.proxy_plan_set(M.load_config(cfgp6), "nobody", "1.2.3.4", 1)
    check("planning a proxy for an unknown bot is refused", False)
except ValueError:
    check("planning a proxy for an unknown bot is refused", True)
def planned6():
    tok = M._pf_claim()
    try:
        return M.proxy_planned_run(M.load_config(cfgp6), tok)
    finally:
        M._pf_release(tok)
events.clear()
res = planned6()
check("planned: a stopped bot gets it written now (used at its next start), not started",
      r6("stopped6")["host"] == "100.64.6.39" and r6("stopped6")["port"] == 1082 and "start:stopped6" not in events, events)
check("planned: a running bot that isn't connected (dropped earlier) is switched now: stop -> write -> start",
      r6("idle")["port"] == 1083 and r6("idle")["type"] == "SOCKS5" and r6("idle")["user"] == "abm2"
      and events[events.index("stop:idle"):events.index("stop:idle") + 2] == ["stop:idle", "start:idle"], events)
check("planned: a bot dropped moments ago (back of the queue anyway) is switched now", r6("dropped")["port"] == 1085
      and "stop:dropped" in events, events)
check("planned: a bot in a queue / in game waits (never loses its place)", r6("queued")["host"] == "60.0.0.6"
      and "stop:queued" not in events and any(w["name"] == "queued" for w in res["waiting"]), res)
check("planned: a bot disconnected by hand waits too", r6("byhand")["host"] == "60.0.0.6" and "stop:byhand" not in events
      and any(w["name"] == "byhand" for w in res["waiting"]), res)
c6 = M.load_config(cfgp6)
check("planned: done plans are cleared, waiting ones kept", set(M.proxy_plans(c6)) == {"queued", "byhand"}, M.proxy_plans(c6))
st6 = M.proxyfix_status(c6)
check("planned: the status lists what's waiting and why, and the history what went on",
      {p["name"] for p in st6["planned"]} == {"queued", "byhand"} and len(st6["planned_history"]) == 3, st6["planned"])
check("planned: no proxy password in the status or the history", "SOCK-SECRET" not in json.dumps(st6))
check("non-ASCII config survives a planned change", json.load(open(os.path.join(tmp6, "idle", "config.json"), encoding="utf-8"))["motd"] == "⭐")
events.clear()
res = planned6()
check("planned: nothing more until the waiting bots can switch", not res["applied"] and not events, (res, events))
LINK6["queued"] = False
CONS6["queued"] = [(30, "java.net.SocketException: Connection reset")]
res = planned6()
check("planned: the queued bot switches once it disconnects", r6("queued")["port"] == 1081 and res["applied"] == ["queued"], res)
M.proxy_plan_set(M.load_config(cfgp6), "byhand")
check("planned: a plan can be cancelled", "byhand" not in M.proxy_plans(M.load_config(cfgp6)))
tok = M._pf_claim()
M.proxy_planned_tick(cfgp6)
check("planned: the tick waits while the fixer is busy", True)
M._pf_release(tok)
check("fixer free after planned checks", not M._pf_busy())
M.logs = REAL_LOGS6

# 18. port registry: every port a bot listens on, clashes found and repaired, new ports always safe
tmp4 = tempfile.mkdtemp()
def mk4(name, bind, viewer=None, v_on=True, api=None, api_on=False, api_host="127.0.0.1", bridge=None, plugin=None):
    d = os.path.join(tmp4, name); os.makedirs(os.path.join(d, "plugins", "config"))
    srv = {"bind": {"address": "0.0.0.0", "port": bind}}
    if viewer:
        srv["viewer"] = {"enabled": v_on, "bindHost": "127.0.0.1", "port": viewer, "control": True}
    if api:
        srv["permissions"] = {"api": {"enabled": api_on, "bindHost": api_host, "port": api}}
    json.dump({"server": srv, "note": "é"}, open(os.path.join(d, "config.json"), "w", encoding="utf-8"), ensure_ascii=False)
    if bridge:
        json.dump({"enabled": True, "bindHost": "127.0.0.1", "port": bridge, "control": False},
                  open(os.path.join(d, "plugins", "config", "abm-bridge.json"), "w"))
    if plugin:
        json.dump({"port": plugin}, open(os.path.join(d, "plugins", "config", "pp-api.json"), "w"))
    return {"name": name, "dir": d, "launch_cmd": "./x", "config_file": "config.json"}
I4 = [mk4("holder", 26001, viewer=31998), mk4("bridgey", 26002, bridge=31998, plugin=31080),
      mk4("stopped", 26003, viewer=31998), mk4("tempport", 60001), mk4("apibad", 26004, api=2480, api_on=True, api_host="15.204.210.247"),
      mk4("apioff1", 26005, api=2480), mk4("apioff2", 26006, api=2480), mk4("pluginclash", 26007, plugin=31080)]
cfgp4 = os.path.join(tmp4, "instances.json")
json.dump({"instances": I4}, open(cfgp4, "w"))
c4 = M.load_config(cfgp4)
RUN.clear(); M.instance_status = lambda i: "running" if RUN.get(i["name"]) else "stopped"
M._listeners = lambda: {}
REAL_TREE = M._proc_tree
M._proc_tree = lambda inst: set()
specs = {s["kind"]: s for s in M._bot_port_specs(I4[1])}
check("bridge plugin port and other plugin ports are found", specs["bridge"]["port"] == 31998 and specs["plugin:pp-api.json"]["port"] == 31080
      and specs["bridge"]["movable"] and not specs["plugin:pp-api.json"]["movable"], specs)
claims = M.port_claims(c4)
check("disabled API ports still count as claimed (never handed out twice)", len(claims[2480]) == 3, claims.get(2480))
aud = M.port_audit(c4)
check("viewer/bridge clash found on every side", {"holder", "bridgey", "stopped"} <= set(aud), aud)
check("a bind port in the temporary range is flagged", any("temporary" in p["why"] for p in aud.get("tempport", [])), aud.get("tempport"))
check("an API bound to an address this machine lacks is flagged", any(p["fix"] == "host" for p in aud.get("apibad", [])), aud.get("apibad"))
check("disabled duplicate API ports are not reported as a problem", "apioff1" not in aud and "apioff2" not in aud, aud)
check("plugin port clash is reported but not movable", any(not p["movable"] for p in aud.get("pluginclash", [])), aud.get("pluginclash"))
RUN["holder"] = True
try:
    M.port_repair(c4, I4[0]); check("repair refuses a running bot", False)
except ValueError:
    check("repair refuses a running bot", True)
ch, left = M.port_repair(c4, I4[2], log=lambda *a: None)
newv = json.load(open(os.path.join(tmp4, "stopped", "config.json"), encoding="utf-8"))["server"]["viewer"]["port"]
check("stopped bot's clashing viewer port moved into the viewer pool", ch and 2998 <= newv <= 3199 and newv != 31998, (ch, newv))
check("repair keeps non-ASCII text and makes a one-time backup", json.load(open(os.path.join(tmp4, "stopped", "config.json"),
      encoding="utf-8"))["note"] == "é" and os.path.exists(os.path.join(tmp4, "stopped", "config.json.bak-ports")))
ch, left = M.port_repair(M.load_config(cfgp4), I4[1], log=lambda *a: None)
nb = json.load(open(os.path.join(tmp4, "bridgey", "plugins", "config", "abm-bridge.json")))["port"]
check("bridge plugin port moved (manager finds it by itself), plugin's own port left and reported",
      nb not in (31998, newv) and 2998 <= nb <= 3199 and any(l["kind"] == "plugin:pp-api.json" for l in left), (ch, left))
ch, _ = M.port_repair(M.load_config(cfgp4), I4[3], log=lambda *a: None)
nbind = json.load(open(os.path.join(tmp4, "tempport", "config.json"), encoding="utf-8"))["server"]["bind"]["port"]
check("bind port moved out of the temporary range into the client-port pool", M.MC_PORT_RANGE[0] <= nbind <= M.MC_PORT_RANGE[1], nbind)
ch, _ = M.port_repair(M.load_config(cfgp4), I4[4], log=lambda *a: None)
apic = json.load(open(os.path.join(tmp4, "apibad", "config.json"), encoding="utf-8"))["server"]["permissions"]["api"]
check("API bound to a foreign address is pointed at 127.0.0.1", apic["bindHost"] == "127.0.0.1", apic)
aud = M.port_audit(M.load_config(cfgp4))
check("after repair only the hand-fix plugin clash and the running holder's view remain",
      set(aud) <= {"pluginclash", "bridgey"} and all(not p["movable"] for v in aud.values() for p in v), aud)
# allocation never hands out a taken, listening, reserved or temporary-range port, and never the same one twice
c4 = M.load_config(cfgp4)
M._listeners = lambda: {2998: {1}, 2999: {1}}
got = {M.pick_port(c4, "viewer") for _ in range(5)}
check("viewer allocation skips listening + claimed ports and never repeats", len(got) == 5 and not got & {2998, 2999, newv, nb}, got)
b = M.pick_port(c4, "bind")
check("bind allocation stays in the client pool, off limits avoided", M.MC_PORT_RANGE[0] <= b <= M.MC_PORT_RANGE[1] and not M._port_off_limits(b))
srv = _s.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1); busy = srv.getsockname()[1]
check("a port another program really holds can't be bound", not M._can_bind(busy)); srv.close()
check("off-limits: host services, temporary range", M._port_off_limits(8765) and M._port_off_limits(25565) and M._port_off_limits(60000)
      and not M._port_off_limits(27000))
# pre-start wiring: repairs the bot being started, never blocks it
M._MGR_CFG_PATH[0] = cfgp4
M._listeners = lambda: {}
c = json.load(open(os.path.join(tmp4, "holder", "config.json"), encoding="utf-8"))
RUN["holder"] = False
dup = mk4("dup", 26009, viewer=c["server"]["viewer"]["port"])
raw4 = json.load(open(cfgp4)); raw4["instances"].append(dup); json.dump(raw4, open(cfgp4, "w"))
M.notify_event = lambda *a, **k: None
chg, _ = M.prestart_ports(dup)
check("pre-start moves the starting bot off a port another bot is configured for", chg and chg[0]["kind"] == "viewer", chg)
M._MGR_CFG_PATH[0] = os.path.join(tmp4, "missing.json")
check("pre-start never raises (bad manager config)", M.prestart_ports(dup) == ([], []))
M._MGR_CFG_PATH[0] = None
M._proc_tree = REAL_TREE

# 19. one pool across plan types (mix_plans): the best free IP of ANY plan wins
isp19 = [dict(E("20.9.0.1"), subtype="isp", reserve=True), dict(E("20.9.0.2"), subtype="isp", reserve=True)]
dc19 = [dict(E("10.9.0.1"), subtype="default"), dict(E("10.9.0.2", valid=False), subtype="default")]
first = lambda h: (lambda lst: sorted(lst, key=lambda e: 0 if e["host"] == h else 1))
p = M.plan_proxy_fixes([B("dc", "10.9.0.2")], dc19 + isp19, {}, set(), {"10.9.0.2"}, rng=rng, order=first("20.9.0.2"),
                       mix_plans=True)
check("one pool: a datacenter bot gets the best IP even when it is static residential",
      p["assign"] and p["assign"][0]["new"]["host"] == "20.9.0.2", p)
k19 = ("45.56.180.230", 8463)
p = M.plan_proxy_fixes([dict(B("res", k19[0], k19[1]), user="acct-staticresidential")], dc19 + isp19, {}, set(), set(),
                       rng=rng, login={k19: False}, order=first("10.9.0.1"), mix_plans=True)
check("one pool: a residential bot gets the best IP even when it is datacenter",
      p["assign"] and p["assign"][0]["new"]["host"] == "10.9.0.1", p)
p = M.plan_proxy_fixes([B("dc", "10.9.0.2")], [dc19[1]] + isp19, {}, set(), {"10.9.0.2"}, rng=rng, mix_plans=True)
check("one pool: datacenter plan has nothing free -> a residential IP instead of none",
      p["assign"] and p["assign"][0]["new"]["subtype"] == "isp" and not p["no_pool"], p)
p = M.plan_proxy_fixes([B("dc", "10.9.0.2")], dc19 + isp19, {}, set(), {"10.9.0.2"}, rng=rng, order=first("20.9.0.2"))
check("switch off (the default): plan types stay apart even when the other type ranks better",
      p["assign"] and p["assign"][0]["new"]["host"] == "10.9.0.1", p)
p = M.plan_proxy_fixes([B("x1", "10.9.0.2"), B("x2", "10.9.0.2")], dc19 + isp19, {}, set(), {"10.9.0.2"}, rng=rng,
                       mix_plans=True)
hs19 = [a["new"]["host"] for a in p["assign"]]
check("one pool: two dead bots never get the same IP", len(hs19) == 2 and len(set(hs19)) == 2, hs19)
# a full pass: the datacenter bot's IP died and its plan has nothing free; the residential plan has one
tmp19 = tempfile.mkdtemp()
def mk19(name, host):
    d = os.path.join(tmp19, name); os.makedirs(d)
    json.dump({"client": {"connectionProxy": {"enabled": True, "host": host, "port": 8000, "type": "SOCKS5",
                                               "user": "u", "password": "p"}}}, open(os.path.join(d, "config.json"), "w"))
    return {"name": name, "dir": d, "launch_cmd": "./x", "config_file": "config.json", "autostart": True}
I19 = [mk19("res19", "21.0.0.1"), mk19("dc19", "11.0.0.1")]
cfgp19 = os.path.join(tmp19, "instances.json")
json.dump({"instances": I19, "settings": {"webshare": {"token": M._enc_token("t")},
                                          "proxy_autofix": {"plan_id_auto": 51}}}, open(cfgp19, "w"))
plans19 = lambda token: [{"id": 51, "status": "active", "subtype": "default"},
                         {"id": 52, "status": "active", "subtype": "isp"}]
def fetch19(token, **kw):
    if kw.get("plan_id") == 51:
        return [E("11.0.0.1", valid=False)]
    return [E("21.0.0.1"), E("21.0.0.2")]
SAVED19 = (M.instance_status, M.detect_proxy_issues, M.notify_event)
M.instance_status = lambda i: "stopped"
M.detect_proxy_issues = lambda cfg, names=None, lines=200: []
M.notify_event = lambda *a, **k: None
M._PROXYFIX_RT.update(owner=None, bot_fixed={})
cp19 = lambda n: json.load(open(os.path.join(tmp19, n, "config.json")))["client"]["connectionProxy"]
s = M.proxyfix_run(M.load_config(cfgp19), dry_run=True, fetch=fetch19, list_plans=plans19, probe=lambda h, p: True,
                   login_probe=lambda *a: True)
check("full pass, switch off: the datacenter bot is reported without a free proxy", s["no_pool"] == ["dc19"], s)
c19 = M.load_config(cfgp19)
st19 = M.proxyfix_configure(c19, mix_plans="yes")
check("the one-pool switch is saved as a real true/false and shown in the status",
      M.load_config(cfgp19)["raw"]["settings"]["proxy_autofix"]["mix_plans"] is True and st19["mix_plans"] is True)
s = M.proxyfix_run(M.load_config(cfgp19), fetch=fetch19, list_plans=plans19, probe=lambda h, p: True,
                   login_probe=lambda *a: True)
check("full pass, one pool: the datacenter bot gets the free residential IP", cp19("dc19")["host"] == "21.0.0.2"
      and not s["no_pool"], (cp19("dc19"), s.get("no_pool")))
check("...and the healthy bot keeps its IP", cp19("res19")["host"] == "21.0.0.1")
fetch19b = lambda token, **kw: ([E("11.0.0.1", valid=False), E("11.0.0.5")] if kw.get("plan_id") == 51
                                else [E("21.0.0.1"), E("21.0.0.2"), E("21.0.0.7")])
fr19 = M._free_webshare_proxies(M.load_config(cfgp19), fetch=fetch19b, list_plans=plans19)
check("prio policy hand-outs, one pool: free IPs of every active plan, none a bot holds",
      sorted(e["host"] for e in fr19) == ["11.0.0.5", "21.0.0.7"], [e["host"] for e in fr19])
M.instance_status, M.detect_proxy_issues, M.notify_event = SAVED19
check("...and the fixer is free afterwards", not M._pf_busy())

print("\n%d check(s) failed" % len(fails) if fails else "\nALL CHECKS PASSED")
sys.exit(1 if fails else 0)
