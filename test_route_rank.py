"""Self-check for route ranking (route_rank.py): the probe against local fake servers and proxies, the verdicts,
the picks, the pre-start swap and the running-bot move, and the manager hooks. Fakes only: no real network, no real
bots, nothing outside a temp directory is touched.
  python test_route_rank.py <path-to-manager.py-directory>"""
import base64, importlib, json, os, random, socket, struct, sys, tempfile, threading, time

sys.path.insert(0, sys.argv[1])
M = importlib.import_module("manager")
R = M.route_rank
import bot_api
fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"   [{extra}]" if (extra and not cond) else ""))
    if not cond:
        fails.append(name)


# ---------------------------------------------------------------------------
# 1. verdicts from samples
# ---------------------------------------------------------------------------
T = time.time()


def S(*vals, step=600):
    t0 = T - step * len(vals)
    return [[t0 + i * step, v, None if v is not None else "ping: timed out"] for i, v in enumerate(vals)]


check("no samples: unknown", R.stats([], T)["state"] == "unknown")
s = R.stats(S(50), T)
check("one good sample: new (not trusted yet)", s["state"] == "new" and s["ms"] == 50, s)
s = R.stats(S(50, 60, 55), T)
check("three good samples: good, median", s["state"] == "good" and s["ms"] == 55, s)
check("a failure among the last 4: flaky", R.stats(S(50, 60, None, 55), T)["state"] == "flaky")
check("3 of the last 4 failed incl. the latest: failing", R.stats(S(50, None, None, None), T)["state"] == "failing")
check("...but answering again on the latest: flaky, not failing", R.stats(S(None, None, None, 50), T)["state"] == "flaky")
check("never got through in 2 tries: failing", R.stats(S(None, None), T)["state"] == "failing")
old = [[T - 3 * 86400, 40.0, None]] * 5
s = R.stats(old + S(90, 95, 100), T)
check("samples older than 48 h don't count", s["ms"] == 95 and s["n"] == 3, s)
check("the median shrugs off one spike", R.stats(S(50, 52, 300, 51), T)["ms"] == 51.5)
check("a recent failure costs more than 30 ms of ping", R.stats(S(50, 50, 50, None, 50, 50), T)["score"] > R.stats(S(80, 80, 80, 80), T)["score"])
check("the last error is kept for the dashboard", R.stats(S(50, None, 50), T)["last_error"] == "ping: timed out")
check("garbage samples are ignored", R.stats([None, [1], "x", [T, 50, None]], T)["n"] == 1)

# ---------------------------------------------------------------------------
# 2. the rules
# ---------------------------------------------------------------------------
G = lambda ms, ok=5: {"state": "good", "ms": ms, "ok": ok}
FAILING = {"state": "failing", "ms": None, "ok": 0}
check("start: no good candidate -> keep", R.decide_prestart(G(150), {"state": "new", "ms": 40, "ok": 1}, True, 25) is None)
check("start: proxy fails right now -> swap", bool(R.decide_prestart(G(60), G(50), False, 25)))
check("start: keeps failing -> swap", bool(R.decide_prestart(FAILING, G(50), True, 25)))
check("start: failed a recent check -> swap", bool(R.decide_prestart({"state": "flaky", "ms": 60, "ok": 3}, G(50), True, 25)))
check("start: 25 ms slower, speed swaps off (the default) -> keep: a working IP is never changed for ping",
      R.decide_prestart(G(80), G(55), True, 25) is None and R.decide_prestart(G(300), G(40), True, 25) is None)
check("start: 25 ms slower than the best free, speed swaps on -> swap", bool(R.decide_prestart(G(80), G(55), True, 25, speed=True)))
check("start: 24 ms slower -> keep (noise)", R.decide_prestart(G(79), G(55), True, 25, speed=True) is None)
check("start: barely measured -> keep", R.decide_prestart({"state": "new", "ms": 120, "ok": 1}, G(50), True, 25, speed=True) is None)
check("running: failing but connected through it -> leave it", R.decide_move(FAILING, G(50), True, 5, 150) is None)
check("running: failing, can't connect, first check -> wait", R.decide_move(FAILING, G(50), False, 1, 150) is None)
check("running: failing, can't connect twice -> move", bool(R.decide_move(FAILING, G(50), False, 2, 150)))
check("running: 150 ms vs 70 ms, speed swaps off (the default) -> leave: it would lose its queue place",
      R.decide_move(G(150, 4), G(70), True, 0, 150) is None and R.decide_move(G(500, 9), G(40), True, 0, 150) is None)
check("running: 150 ms vs 70 ms, speed swaps on -> move", bool(R.decide_move(G(150, 4), G(70), True, 0, 150, speed=True)))
check("running: 150 ms vs 80 ms (not under half) -> leave", R.decide_move(G(150, 4), G(80), True, 0, 150, speed=True) is None)
check("running: 149 ms vs 40 ms (under bad_ms) -> leave", R.decide_move(G(149, 4), G(40), True, 0, 150, speed=True) is None)
check("running: slow but only 3 samples -> leave", R.decide_move(G(200, 3), G(50), True, 0, 150, speed=True) is None)
check("running: a merely flaky route is no reason to restart", R.decide_move({"state": "flaky", "ms": 200, "ok": 4}, G(50), False, 5, 150) is None)
check("running: no good replacement -> leave", R.decide_move(FAILING, {"state": "new", "ms": 40, "ok": 1}, False, 9, 150) is None)

# ---------------------------------------------------------------------------
# 3. the probe, against a local fake Minecraft server and fake SOCKS5 / HTTP proxies
# ---------------------------------------------------------------------------


def _accept_loop(srv, handle):
    def run():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(c,), daemon=True).start()
    threading.Thread(target=run, daemon=True).start()


def _listen():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(32)
    return srv


def mc_server(mode="ok", delay=0.0):
    srv = _listen()

    def handle(c):
        try:
            f = c.makefile("rb")

            def rvar():
                n = sh = 0
                while True:
                    b = f.read(1)[0]
                    n |= (b & 0x7F) << sh
                    sh += 7
                    if not b & 0x80:
                        return n
            if mode == "garbage":
                c.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return
            f.read(rvar())                    # handshake
            f.read(rvar())                    # status request
            if mode == "silent":
                time.sleep(3)
                return
            js = json.dumps({"version": {"name": "fake", "protocol": 769}}).encode() + b" " * 12000
            body = R._varint(0) + R._varint(len(js)) + js
            c.sendall(R._varint(len(body)) + body)
            pkt = f.read(rvar())              # ping
            time.sleep(delay)
            c.sendall(R._varint(len(pkt)) + pkt)
        except Exception:
            pass
        finally:
            c.close()
    _accept_loop(srv, handle)
    return srv.getsockname()[1]


def _relay(a, b):
    def pump(x, y):
        try:
            while True:
                d = x.recv(65536)
                if not d:
                    break
                y.sendall(d)
        except OSError:
            pass
        finally:
            for z in (x, y):
                try:
                    z.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
    threading.Thread(target=pump, args=(a, b), daemon=True).start()
    threading.Thread(target=pump, args=(b, a), daemon=True).start()


def _rx(c, n):
    buf = b""
    while len(buf) < n:
        d = c.recv(n - len(buf))
        if not d:
            raise ConnectionError("closed")
        buf += d
    return buf


def socks_proxy(user="u", pw="p", fail_connect=False):
    srv = _listen()

    def handle(c):
        try:
            g = _rx(c, 2)
            _rx(c, g[1])
            if user:
                c.sendall(b"\x05\x02")
                h = _rx(c, 2)
                u = _rx(c, h[1])
                p = _rx(c, _rx(c, 1)[0])
                ok = u.decode() == user and p.decode() == pw
                c.sendall(b"\x01" + (b"\x00" if ok else b"\x01"))
                if not ok:
                    c.close()
                    return
            else:
                c.sendall(b"\x05\x00")
            req = _rx(c, 4)
            host = _rx(c, _rx(c, 1)[0]).decode() if req[3] == 3 else socket.inet_ntoa(_rx(c, 4))
            port = struct.unpack(">H", _rx(c, 2))[0]
            if fail_connect:
                c.sendall(b"\x05\x05\x00\x01" + b"\x00" * 6)
                c.close()
                return
            up = socket.create_connection((host, port), timeout=5)
            c.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)
            _relay(c, up)
        except Exception:
            c.close()
    _accept_loop(srv, handle)
    return srv.getsockname()[1]


def http_proxy(user="u", pw="p", code=None):
    srv = _listen()

    def handle(c):
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                buf += c.recv(4096)
            head = buf.split(b"\r\n\r\n")[0].decode()
            host, port = head.split(" ")[1].rsplit(":", 1)
            if code:
                c.sendall(f"HTTP/1.1 {code} X\r\n\r\n".encode())
                c.close()
                return
            want = "Proxy-Authorization: Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
            if user and want not in head:
                c.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
                c.close()
                return
            up = socket.create_connection((host, int(port)), timeout=5)
            c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            _relay(c, up)
        except Exception:
            c.close()
    _accept_loop(srv, handle)
    return srv.getsockname()[1]


mcp = mc_server()
TGT = ("127.0.0.1", mcp)
r = R.probe(None, None, None, None, None, TGT, timeout=3)
check("direct ping to a Minecraft server works", r["ok"] and r["ms"] is not None and r["stage"] == "done", r)
r = R.probe(None, None, None, None, None, ("127.0.0.1", mc_server(delay=0.25)), timeout=3)
check("the round trip is what's timed (a 250 ms pong reads ~250 ms)", r["ok"] and 230 <= r["ms"] <= 600, r)
sp = socks_proxy()
r = R.probe("127.0.0.1", sp, "SOCKS5", "u", "p", TGT, timeout=3)
check("through a SOCKS5 proxy with a login", r["ok"], r)
r = R.probe("127.0.0.1", sp, "SOCKS5", "u", "WRONG", TGT, timeout=3)
check("SOCKS5 wrong password: failed at the login stage", not r["ok"] and r["stage"] == "login", r)
r = R.probe("127.0.0.1", socks_proxy(user=None), "SOCKS5", "", "", TGT, timeout=3)
check("SOCKS5 without a login (IP-authorised)", r["ok"], r)
r = R.probe("127.0.0.1", socks_proxy(fail_connect=True), "SOCKS5", "u", "p", TGT, timeout=3)
check("SOCKS5 proxy that can't reach the server: tunnel stage", not r["ok"] and r["stage"] == "tunnel", r)
hp = http_proxy()
r = R.probe("127.0.0.1", hp, "HTTP", "u", "p", TGT, timeout=3)
check("through an HTTP CONNECT proxy with a login", r["ok"], r)
r = R.probe("127.0.0.1", hp, "HTTP", "u", "bad", TGT, timeout=3)
check("HTTP 407: failed at the login stage", not r["ok"] and r["stage"] == "login", r)
r = R.probe("127.0.0.1", http_proxy(code=502), "HTTP", "u", "p", TGT, timeout=3)
check("HTTP 502: the proxy couldn't reach the server (tunnel)", not r["ok"] and r["stage"] == "tunnel", r)
r = R.probe(None, None, None, None, None, ("127.0.0.1", mc_server("garbage")), timeout=3)
check("not a Minecraft server: status stage", not r["ok"] and r["stage"] == "status", r)
r = R.probe(None, None, None, None, None, ("127.0.0.1", mc_server("silent")), timeout=1)
check("a server that never answers times out", not r["ok"] and r["error"] == "timed out", r)
dead = _listen(); dport = dead.getsockname()[1]; dead.close()
r = R.probe("127.0.0.1", dport, "SOCKS5", "u", "p", TGT, timeout=2)
check("a closed proxy port fails at the connect stage", not r["ok"] and r["stage"] == "connect", r)
check("the probe never raises on junk input", R.probe("127.0.0.1", "notaport", "SOCKS5", "u", "p", TGT)["ok"] is False)

# ---------------------------------------------------------------------------
# 4. a fake fleet on disk
# ---------------------------------------------------------------------------
tmp = tempfile.mkdtemp()
SECRET = "SECRET-PW-7f3a"


def mkbot(name, host, ptype="HTTP", server="connect.2b2t.org", prio=False, enabled=True, autostart=True,
          user="u", bind=None):
    d = os.path.join(tmp, name)
    os.makedirs(d)
    cfg = {"authentication": {"prio": prio}, "motd": "⭐",
           "client": {"server": {"address": server},
                      "connectionProxy": {"enabled": enabled, "host": host, "port": 6000, "type": ptype,
                                          "user": user, "password": SECRET}}}
    if bind:
        cfg["server"] = {"bind": {"address": "0.0.0.0", "port": bind}}
    with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    return {"name": name, "dir": d, "launch_cmd": "./x", "config_file": "config.json", "autostart": autostart}


BOTS = [mkbot("a", "10.0.0.1", bind=40001), mkbot("b", "10.0.0.2", ptype="SOCKS5", bind=40002), mkbot("c", "10.0.0.3"),
        mkbot("d", "10.0.0.4", autostart=False), mkbot("p", "10.0.0.5", prio=True, enabled=False),
        mkbot("s", "10.0.0.6", server="play.6b6t.org"), mkbot("r", "20.0.0.1", user="acct-staticresidential"),
        mkbot("x", "99.9.9.9"), mkbot("e1", "10.0.0.11"), mkbot("e2", "10.0.0.12"), mkbot("excl", "10.0.0.13")]
cfg_path = os.path.join(tmp, "instances.json")
json.dump({"instances": BOTS, "settings": {"webshare": {"token": M._enc_token("tok")},
                                           "proxy_autofix": {"plan_id": 1},
                                           "route_rank": {"enabled": True, "exclude": ["excl"]}}},
          open(cfg_path, "w", encoding="utf-8"))
RUN = {"a": True, "b": True, "c": False, "d": False, "p": True, "s": True, "r": True, "x": True,
       "e1": False, "e2": False, "excl": False}
EVENTS = []
M.instance_status = lambda inst: "running" if RUN.get(inst["name"]) else "stopped"
M.notify_event = lambda *a, **k: EVENTS.append("notify:" + a[2])
REAL_START, REAL_STOP = M.start, M.stop


def fake_stop(inst):
    RUN[inst["name"]] = False
    EVENTS.append("stop:" + inst["name"])


def fake_start(inst):
    R.prestart(M, inst)                    # what the real start() does before launching
    RUN[inst["name"]] = True
    EVENTS.append("start:" + inst["name"])
    return "started"


M.stop, M.start = fake_stop, fake_start
M.bot_link = lambda inst: True
M.connection_state = lambda inst, s=None: {"state": "in-queue"}
DC = [{"host": f"10.0.0.{i}", "port": 6000, "user": f"wu{i}", "password": SECRET, "country": "US", "valid": True}
      for i in range(1, 25)]
ISP = [{"host": f"20.0.0.{i}", "port": 6000, "user": f"res{i}", "password": SECRET, "country": "US", "valid": True}
       for i in range(1, 4)]
DC[20]["valid"] = False                    # 10.0.0.21 marked invalid by Webshare
M.webshare_list_plans = lambda token: [{"id": 1, "subtype": "default", "status": "active"},
                                       {"id": 2, "subtype": "isp", "status": "active"},
                                       {"id": 3, "subtype": "default", "status": "cancelled"}]
M.webshare_fetch = lambda token, valid_only=False, plan_id=None, **k: [dict(e) for e in (DC if plan_id == 1 else ISP if plan_id == 2 else [])]
LAT = {f"10.0.0.{i}": 80.0 for i in range(1, 25)}
LAT.update({"10.0.0.1": 200.0, "10.0.0.2": 70.0, "10.0.0.7": 40.0, "10.0.0.8": 45.0, "10.0.0.9": 60.0,
            "10.0.0.10": 52.0, "20.0.0.1": 140.0, "20.0.0.2": 70.0, "20.0.0.3": 90.0, "99.9.9.9": 75.0})
DOWN = set()
REFUSE = set()                              # (host, password) logins the proxy refuses
DIRECT = {"ok": True, "ms": 65.0}
JOBS = []


def fake_measure(jobs, st):
    JOBS.append(dict(jobs))
    out = {}
    for k, (h, p, ty, u, pw) in jobs.items():
        if h is None:
            out[k] = {"ok": DIRECT["ok"], "ms": DIRECT["ms"] if DIRECT["ok"] else None, "stage": "done" if DIRECT["ok"] else "connect", "error": None if DIRECT["ok"] else "down"}
        elif (h, pw) in REFUSE:
            out[k] = {"ok": False, "ms": None, "stage": "login", "error": "login refused"}
        elif h in DOWN:
            out[k] = {"ok": False, "ms": None, "stage": "tunnel", "error": "the proxy could not reach the server"}
        else:
            out[k] = {"ok": True, "ms": LAT.get(h, 80.0) + random.uniform(-2, 2), "stage": "done", "error": None}
    return out


PROBED = []


def fake_probe(h, p, ty, u, pw, target, timeout=8.0):
    PROBED.append(h)
    if h is None:
        return {"ok": DIRECT["ok"], "ms": DIRECT["ms"] if DIRECT["ok"] else None, "stage": "done", "error": None}
    if (h, pw) in REFUSE:
        return {"ok": False, "ms": None, "stage": "login", "error": "login refused"}
    if h in DOWN:
        return {"ok": False, "ms": None, "stage": "tunnel", "error": "the proxy could not reach the server"}
    return {"ok": True, "ms": LAT.get(h, 80.0), "stage": "done", "error": None}


R.probe = fake_probe                        # every probe in this process from here on is a fake
s1 = R.run_round(M, cfg_path, "full", measure=fake_measure)
jobs = JOBS[-1]
check("full round probes every listed proxy + the bots' own + direct",
      all(f"10.0.0.{i}:6000" in jobs for i in range(1, 25)) and "20.0.0.3:6000" in jobs and "99.9.9.9:6000" in jobs
      and "direct" in jobs, sorted(jobs)[:5])
check("a bot's own proxy is probed the way the bot uses it (its type and login)",
      jobs["10.0.0.2:6000"][2] == "SOCKS5" and jobs["10.0.0.1:6000"][2] == "HTTP" and jobs["10.0.0.1:6000"][3] == "u")
check("cancelled plans are not probed", s1["probes"] == 24 + 3 + 1 + 1, s1)
for _ in range(2):
    R.run_round(M, cfg_path, "full", measure=fake_measure)
st = R._state(cfg_path)
check("three rounds: the routes are 'good' with sane medians",
      R._route_stats(st, "10.0.0.7:6000")["state"] == "good" and abs(R._route_stats(st, "10.0.0.7:6000")["ms"] - 40) < 3)
R.run_round(M, cfg_path, "quick", measure=fake_measure)
q = JOBS[-1]
check("quick round: proxies of active 2b2t bots (running or autostart)",
      all(k in q for k in ("10.0.0.1:6000", "10.0.0.2:6000", "10.0.0.3:6000", "20.0.0.1:6000", "99.9.9.9:6000")), sorted(q))
check("quick round: NOT the dormant bot's, the 6b6t bot's, or the direct prio bot's reserved proxy",
      not any(k in q for k in ("10.0.0.4:6000", "10.0.0.6:6000", "10.0.0.5:6000")), sorted(q))
check("quick round: the best free ones are re-checked (top_n) + the best of the other plan type + direct",
      "10.0.0.7:6000" in q and "10.0.0.8:6000" in q and "20.0.0.2:6000" in q and "direct" in q, sorted(q))
check("quick round stays small (active bots + top_n + 3 + direct)", len(q) <= 8 + 8 + 3 + 1, len(q))
NEWIP = {"host": "10.0.0.30", "port": 6000, "user": "wu30", "password": SECRET, "country": "US", "valid": True,
         "subtype": "default", "plan": 1}
LAT["10.0.0.30"] = 150.0
R.run_round(M, cfg_path, "quick", measure=fake_measure, listing=R._listing(M, M.load_config(cfg_path)) + [NEWIP])
check("quick round: a never-measured IP (new plan, swapped IP) is measured without waiting for a full round",
      "10.0.0.30:6000" in JOBS[-1], sorted(JOBS[-1]))
R.run_round(M, cfg_path, "quick", measure=fake_measure, listing=R._listing(M, M.load_config(cfg_path)) + [NEWIP])
check("...and once known (and slow) it isn't probed again by that rule", "10.0.0.30:6000" not in JOBS[-1], sorted(JOBS[-1]))
DIRECT["ok"] = False
DOWN.update(e["host"] for e in DC + ISP)
DOWN.add("99.9.9.9")
before = R._route_stats(R._state(cfg_path), "10.0.0.7:6000")
s2 = R.run_round(M, cfg_path, "quick", measure=fake_measure)
after = R._route_stats(R._state(cfg_path), "10.0.0.7:6000")
check("local outage (direct AND most proxies fail): the round is thrown away", s2["discarded"] and before["n"] == after["n"]
      and after["state"] == "good", (s2, after))
check("...and the dashboard is told why", "thrown away" in R._RT["last_error"])
DOWN.clear()
DIRECT["ok"] = True
txt = open(R._state_path(cfg_path), encoding="utf-8").read()
check("no passwords or proxy logins in the stored measurements", SECRET not in txt and "wu7" not in txt)

# ---------------------------------------------------------------------------
# 5. ranking used by every handout path
# ---------------------------------------------------------------------------
cfg = M.load_config(cfg_path)
free = [e for e in DC if e["host"] not in {"10.0.0.1", "10.0.0.2", "10.0.0.3"}]
o = R.order(M, cfg, free)
check("order: best measured route first", [e["host"] for e in o[:3]] == ["10.0.0.7", "10.0.0.8", "10.0.0.10"], [e["host"] for e in o[:4]])
R._handout("10.0.0.7")
check("order: a proxy just handed out is skipped", "10.0.0.7" not in [e["host"] for e in R.order(M, cfg, free)])
R._RT["handout"].clear()
off = json.loads(json.dumps(cfg["raw"]))
off["settings"]["route_rank"]["enabled"] = False
cfg_off = dict(cfg, raw=off)
check("ranking off: order is just a shuffle of the same proxies", sorted(e["host"] for e in R.order(M, cfg_off, free))
      == sorted(e["host"] for e in free))
lst = [dict(e, subtype="default") for e in DC]
p = M.plan_proxy_fixes([{"name": "z", "host": "10.0.0.21", "port": 6000, "enabled": True, "active": True}], lst, {}, set(),
                       {"10.0.0.1", "10.0.0.2", "10.0.0.21"}, order=lambda l: R.order(M, cfg, l))
check("live fixer: the replacement is the best-ranked free proxy", p["assign"] and p["assign"][0]["new"]["host"] == "10.0.0.7", p["assign"])
fr = M._free_webshare_proxies(cfg)
check("2b2t prio policy: free proxies come best first", fr and fr[0]["host"] == "10.0.0.7", [e["host"] for e in fr[:3]])
check("2b2t prio policy, plan types apart (default): only the fixer's plan", {e["host"][:5] for e in fr} == {"10.0."},
      sorted({e["host"] for e in fr})[:4])
mc = M.load_config(cfg_path)
mc["raw"]["settings"]["proxy_autofix"]["mix_plans"] = True
M.save_config(mc)
frm = M._free_webshare_proxies(M.load_config(cfg_path))
check("2b2t prio policy, one pool: free IPs of every active plan, best first",
      {e.get("subtype") for e in frm} == {"default", "isp"} and frm[0]["host"] == "10.0.0.7", [e["host"] for e in frm[:4]])
mc["raw"]["settings"]["proxy_autofix"]["mix_plans"] = False
M.save_config(mc)
ws = {"settings": cfg["raw"]["settings"]}

# ---------------------------------------------------------------------------
# 6. before a start
# ---------------------------------------------------------------------------
M._MGR_CFG_PATH[0] = cfg_path
cp = lambda n: json.load(open(os.path.join(tmp, n, "config.json"), encoding="utf-8"))["client"]["connectionProxy"]
EVENTS.clear()
# c: 80 ms, best free 40 ms. Speed swaps off (the default): its working IP stays, nothing logged
if M.IS_WINDOWS:
    M.platform_win.win_start = lambda inst: "started"
else:
    M.start_linux = lambda inst: "started"
n_moves = len(R._state(cfg_path)["moves"])
RS = REAL_START(M.load_config(cfg_path)["by_name"]["c"])
check("speed swaps off (default): a slower but working proxy is kept at start", cp("c")["host"] == "10.0.0.3"
      and RS == "started" and len(R._state(cfg_path)["moves"]) == n_moves, cp("c"))
R.configure(M, M.load_config(cfg_path), speed_swaps=True)
# speed swaps on: swapped before it launches, by the real start() path
RS = REAL_START(M.load_config(cfg_path)["by_name"]["c"])
check("a slow proxy is swapped for the best free one before the bot starts", cp("c")["host"] == "10.0.0.7", cp("c"))
check("...with that proxy's own login, and the bot's proxy type kept", cp("c")["user"] == "wu7" and cp("c")["password"] == SECRET
      and cp("c")["type"] == "HTTP", cp("c"))
check("...through the real start() path, and it still starts", RS == "started")
check("...and the move is logged and notified", R._state(cfg_path)["moves"][-1]["name"] == "c"
      and R._state(cfg_path)["moves"][-1]["at"] == "start" and any("better route: c" in e for e in EVENTS))
check("non-ASCII config survives the edit", json.load(open(os.path.join(tmp, "c", "config.json"), encoding="utf-8"))["motd"] == "⭐")
R.prestart(M, M.load_config(cfg_path)["by_name"]["d"])
check("the next bot gets the next best (never a duplicate)", cp("d")["host"] == "10.0.0.8", cp("d"))
before = cp("c")["host"]
R.prestart(M, M.load_config(cfg_path)["by_name"]["c"])
check("a bot already on the best route keeps it", cp("c")["host"] == before)
# e1 on 10.0.0.11 (80 ms) while 10.0.0.10 (52) is free: 28 ms faster -> swap.
# e2 on 10.0.0.12 (80 ms): the best left is 10.0.0.9 (60) — only 20 ms faster, under upgrade_ms -> keep.
R.prestart(M, M.load_config(cfg_path)["by_name"]["e1"])
check("28 ms faster is worth a swap", cp("e1")["host"] == "10.0.0.10", cp("e1"))
R.prestart(M, M.load_config(cfg_path)["by_name"]["e2"])
check("20 ms faster is not (noise-level differences never churn)", cp("e2")["host"] == "10.0.0.12", cp("e2"))
# a proxy with no history (its bot sat stopped): the start check measures it on the spot, then decides
R._state(cfg_path)["routes"].pop("10.0.0.12:6000", None)
LAT["10.0.0.12"] = 130.0
PROBED.clear()
R.prestart(M, M.load_config(cfg_path)["by_name"]["e2"])
check("no history of the bot's proxy: 3 samples taken at start, then swapped (130 ms vs 60)",
      cp("e2")["host"] == "10.0.0.9" and PROBED.count("10.0.0.12") == 3, (cp("e2"), PROBED))
LAT["10.0.0.12"] = 80.0
# a proxy that fails right now is left even if its history is fine
DOWN.add(cp("e2")["host"])
R.prestart(M, M.load_config(cfg_path)["by_name"]["e2"])
check("a proxy that can't reach 2b2t right now is swapped at start", cp("e2")["host"] not in DOWN, cp("e2"))
DOWN.clear()
# local outage at start: no verdict
DIRECT["ok"] = False
DOWN.add(cp("e2")["host"])
was = cp("e2")["host"]
n_before = R._route_stats(R._state(cfg_path), f"{was}:6000")["n"]
R.prestart(M, M.load_config(cfg_path)["by_name"]["e2"])
check("start while this host can't reach 2b2t at all: nothing changed, nothing recorded",
      cp("e2")["host"] == was and R._route_stats(R._state(cfg_path), f"{was}:6000")["n"] == n_before)
DIRECT["ok"] = True
DOWN.clear()
check("prio bot (direct): left alone", R.prestart(M, M.load_config(cfg_path)["by_name"]["p"]) is None and cp("p")["enabled"] is False)
RUN["s"] = False
check("6b6t bot: left alone", R.prestart(M, M.load_config(cfg_path)["by_name"]["s"]) is None and cp("s")["host"] == "10.0.0.6")
RUN["s"] = True
check("running bot: never edited by the pre-start check", R.prestart(M, M.load_config(cfg_path)["by_name"]["a"]) is None
      and cp("a")["host"] == "10.0.0.1")
check("excluded bot: left alone", R.prestart(M, M.load_config(cfg_path)["by_name"]["excl"]) is None and cp("excl")["host"] == "10.0.0.13")
RUN["x"] = False
check("proxy that isn't this account's: left alone", R.prestart(M, M.load_config(cfg_path)["by_name"]["x"]) is None
      and cp("x")["host"] == "99.9.9.9")
RUN["x"] = True
RUN["r"] = False
R.prestart(M, M.load_config(cfg_path)["by_name"]["r"])
check("static residential bot only ever gets a static residential proxy", cp("r")["host"] == "20.0.0.2", cp("r"))
RUN["r"] = True
# a stopped bot whose own login is refused (Webshare lists another): keeps its good IP, takes Webshare's login
hd = cp("d")["host"]
c = json.load(open(os.path.join(tmp, "d", "config.json"), encoding="utf-8"))
c["client"]["connectionProxy"]["password"] = "stale-pw"
json.dump(c, open(os.path.join(tmp, "d", "config.json"), "w", encoding="utf-8"))
REFUSE.add((hd, "stale-pw"))
before = R._route_stats(R._state(cfg_path), f"{hd}:6000")
R.prestart(M, M.load_config(cfg_path)["by_name"]["d"])
after = R._route_stats(R._state(cfg_path), f"{hd}:6000")
check("refused own login at start: same good IP kept, Webshare's login written",
      cp("d")["host"] == hd and cp("d")["user"] == "wu" + hd.rsplit(".", 1)[1] and cp("d")["password"] == SECRET, cp("d"))
check("...and the proxy itself isn't blamed for the bot's login", after["state"] == "good" and after["fails4"] == 0, after)
check("...logged with the reason", "login" in R._state(cfg_path)["moves"][-1]["why"], R._state(cfg_path)["moves"][-1])
REFUSE.clear()
# two starts at the same moment never get the same proxy
for n, h in (("e1", "10.0.0.14"), ("e2", "10.0.0.15")):
    c = json.load(open(os.path.join(tmp, n, "config.json"), encoding="utf-8"))
    c["client"]["connectionProxy"].update(host=h)
    json.dump(c, open(os.path.join(tmp, n, "config.json"), "w", encoding="utf-8"))
    LAT[h] = 300.0
    for _ in range(12):                    # a full window: the verdict can't depend on earlier rounds' samples
        R._record(R._state(cfg_path), f"{h}:6000", {"ok": True, "ms": 300.0}, time.time())
LAT["10.0.0.16"] = 41.0
for _ in range(12):
    R._record(R._state(cfg_path), "10.0.0.16:6000", {"ok": True, "ms": 41.0}, time.time())
ths = [threading.Thread(target=R.prestart, args=(M, M.load_config(cfg_path)["by_name"][n])) for n in ("e1", "e2")]
[t.start() for t in ths]
[t.join() for t in ths]
check("two bots starting at once both leave their 300 ms proxies, and never for the same one",
      cp("e1")["host"] != cp("e2")["host"] and not {cp("e1")["host"], cp("e2")["host"]} & {"10.0.0.14", "10.0.0.15"},
      (cp("e1")["host"], cp("e2")["host"]))
off_cfg = M.load_config(cfg_path)
off_cfg["raw"]["settings"]["route_rank"]["enabled"] = False
M.save_config(off_cfg)
check("ranking off: the pre-start check does nothing", R.prestart(M, M.load_config(cfg_path)["by_name"]["e1"]) is None)
on_cfg = M.load_config(cfg_path)
on_cfg["raw"]["settings"]["route_rank"]["enabled"] = True
M.save_config(on_cfg)
M._MGR_CFG_PATH[0] = None
check("no manager config path (CLI use): the pre-start check does nothing", R.prestart(M, BOTS[2]) is None)
M._MGR_CFG_PATH[0] = cfg_path
# one pool across plan types (the fixer's mix_plans): a residential bot may take a faster datacenter IP, and back
cr = json.load(open(os.path.join(tmp, "r", "config.json"), encoding="utf-8"))
cr["client"]["connectionProxy"].update(host="20.0.0.3")      # 90 ms; the other residential IPs: 70 ms, 140 ms
json.dump(cr, open(os.path.join(tmp, "r", "config.json"), "w", encoding="utf-8"))
held6 = {cp(n)["host"] for n in RUN}
fast = next(e["host"] for e in DC if e["valid"] and e["host"] not in held6 and e["host"] not in R._RT["handout"])
LAT[fast] = 30.0
for _ in range(12):
    R._record(R._state(cfg_path), f"{fast}:6000", {"ok": True, "ms": 30.0}, time.time())
RUN["r"] = False
R.prestart(M, M.load_config(cfg_path)["by_name"]["r"])
check("plan types apart (default): the residential bot ignores a much faster datacenter IP", cp("r")["host"] == "20.0.0.3",
      cp("r"))
mc = M.load_config(cfg_path)
mc["raw"]["settings"]["proxy_autofix"]["mix_plans"] = True
M.save_config(mc)
R.prestart(M, M.load_config(cfg_path)["by_name"]["r"])
check("one pool (mix_plans): the residential bot takes the best IP of any plan type", cp("r")["host"] == fast, (fast, cp("r")))
check("...with that IP's own login and the bot's proxy type", cp("r")["user"] == "wu" + fast.rsplit(".", 1)[1]
      and cp("r")["password"] == SECRET and cp("r")["type"] == "HTTP", cp("r"))
mc = M.load_config(cfg_path)
mc["raw"]["settings"]["proxy_autofix"]["mix_plans"] = False
M.save_config(mc)
RUN["r"] = True

# ---------------------------------------------------------------------------
# 7. moving a running bot
# ---------------------------------------------------------------------------
for _ in range(3):
    R.run_round(M, cfg_path, "quick", measure=fake_measure)
EVENTS.clear()
R._RT.update(last_move=0.0, moved={}, not_connected={})
M._PROXYFIX_RT["bot_fixed"].clear()
PLAYER = {"on": False}
CONN = {}
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: PLAYER["on"], connected_fn=lambda m, i: CONN.get(i["name"], True))
check("a running bot on a clearly bad route (200 ms, free ones do 80 or less) is moved", mv and mv["name"] == "a" and cp("a")["host"] != "10.0.0.1", (mv, cp("a")))
check("...stop -> new proxy -> start, through the fixer's safe path", EVENTS[:2] == ["stop:a", "start:a"], EVENTS)
check("...to a good, free proxy no other bot holds", cp("a")["host"] not in {cp(n)["host"] for n in ("b", "c", "d", "e1", "e2", "p")})
check("...notified, and the fixer is free again", any("proxy moved: a" in e for e in EVENTS) and not M._pf_busy())
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: True)
check("at most one move per move_gap_min", mv is None)
# b becomes clearly bad too, but a player is on it
LAT["10.0.0.2"] = 400.0
for _ in range(9):                         # enough rounds for the median (last 12 samples) to move
    R.run_round(M, cfg_path, "quick", measure=fake_measure)
R._RT["last_move"] = 0.0
PLAYER["on"] = True
EVENTS.clear()
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: PLAYER["on"], connected_fn=lambda m, i: True)
check("never moved while a player is connected to it", mv is None and cp("b")["host"] == "10.0.0.2" and not EVENTS, (mv, EVENTS))
PLAYER["on"] = False
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: True)
check("...and moved once the player has left", mv and mv["name"] == "b" and cp("b")["type"] == "SOCKS5", mv)
# a's new proxy starts failing, but a is connected through it: leave it
R._RT["last_move"] = 0.0
DOWN.add(cp("a")["host"])
for _ in range(4):
    R.run_round(M, cfg_path, "quick", measure=fake_measure)
R._RT["moved"].clear()
M._PROXYFIX_RT["bot_fixed"].clear()
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: True)
check("failing probes but the bot is connected through it: left alone", mv is None)
R._RT["last_move"] = 0.0
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: i["name"] != "a")
check("failing and can't connect, first check: wait", mv is None)
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: i["name"] != "a")
check("failing and can't connect on two checks in a row: moved", mv and mv["name"] == "a" and cp("a")["host"] not in DOWN, mv)
DOWN.clear()
R._RT["last_move"] = 0.0
LAT[cp("a")["host"]] = 500.0
for _ in range(4):
    R.run_round(M, cfg_path, "quick", measure=fake_measure)
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: True)
check("the same bot is never moved again within bot_cooldown_h", mv is None or mv["name"] != "a", mv)
c = M.load_config(cfg_path)
R.configure(M, c, auto_move=False)
R._RT.update(last_move=0.0, moved={})
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: True)
check("auto_move off: running bots are never moved", mv is None)
R.configure(M, M.load_config(cfg_path), auto_move=True, speed_swaps=False)
R._RT.update(last_move=0.0, moved={})
M._PROXYFIX_RT["bot_fixed"].clear()
slow_a = cp("a")["host"]
for _ in range(12):
    R._record(R._state(cfg_path), f"{slow_a}:6000", {"ok": True, "ms": 500.0}, time.time())
EVENTS.clear()
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: True)
check("speed swaps off (default): a connected bot on a 500 ms route keeps its IP (no restart, queue place kept)",
      mv is None and cp("a")["host"] == slow_a and not any(e.startswith("stop:") for e in EVENTS), (mv, EVENTS))
R.configure(M, M.load_config(cfg_path), speed_swaps=True)
R._RT.update(last_move=0.0, moved={})
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: True)
check("...and the same bot IS moved with speed swaps on (so the check above means something)",
      mv and mv["name"] == "a" and cp("a")["host"] != slow_a, mv)
tok = M._pf_claim()
mv = R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: True)
check("the fixer or prio policy is changing bots: no move this time", mv is None)
M._pf_release(tok)
check("fixer free after all moves", not M._pf_busy())
# a RUNNING bot whose own login is refused while Webshare lists another one for the same proxy
R.configure(M, M.load_config(cfg_path), exclude=["excl", "a"])      # keep slow 'a' out of this part
R._RT.update(last_move=0.0, moved={}, not_connected={}, login_refused={})
M._PROXYFIX_RT["bot_fixed"].clear()
hb = cp("b")["host"]
c = json.load(open(os.path.join(tmp, "b", "config.json"), encoding="utf-8"))
c["client"]["connectionProxy"]["password"] = "stale-pw"
json.dump(c, open(os.path.join(tmp, "b", "config.json"), "w", encoding="utf-8"))
REFUSE.add((hb, "stale-pw"))
n0 = R._route_stats(R._state(cfg_path), f"{hb}:6000")["n"]
for _ in range(3):
    R.run_round(M, cfg_path, "quick", measure=fake_measure)
rs = R._route_stats(R._state(cfg_path), f"{hb}:6000")
check("refused bot login in a round: the proxy is re-checked with Webshare's login and stays good",
      rs["state"] == "good" and rs["n"] >= min(12, n0 + 3), (n0, rs))
check("...the refusal is counted against the bot instead", R._RT["login_refused"].get("b") == 3, R._RT["login_refused"])
check("...its card shows the route failing", R.bot_route(M, M.load_config(cfg_path), M.load_config(cfg_path)["by_name"]["b"])["state"] == "failing")
stb = next(x for x in R.status(M, M.load_config(cfg_path))["bots"] if x["name"] == "b")
check("...and the status explains it", "refuses this bot's login" in stb["note"], stb["note"])
mv = None
for _ in range(2):
    mv = mv or R.evaluate_moves(M, cfg_path, player_fn=lambda m, i, p: False, connected_fn=lambda m, i: i["name"] != "b")
check("...fixed once it also can't connect on two checks (a working login written)", mv and mv["name"] == "b"
      and cp("b")["password"] == SECRET and (cp("b")["host"], SECRET) not in REFUSE, mv)
check("...and the counter is cleared", not R._RT["login_refused"].get("b"))
REFUSE.clear()
R.configure(M, M.load_config(cfg_path), exclude=["excl"])

# ---------------------------------------------------------------------------
# 8. what the dashboard gets
# ---------------------------------------------------------------------------
cfg = M.load_config(cfg_path)
br = R.bot_route(M, cfg, cfg["by_name"]["c"])
check("bot card: a proxied bot shows its route's median ping", br and br["via"] == "proxy" and abs(br["ms"] - 40) < 3, br)
br = R.bot_route(M, cfg, cfg["by_name"]["p"])
check("bot card: a direct prio bot shows the direct line's ping", br and br["via"] == "direct" and abs(br["ms"] - 65) < 1, br)
check("bot card: a 6b6t bot shows nothing", R.bot_route(M, cfg, cfg["by_name"]["s"]) is None)
stt = R.status(M, cfg)
names = {b["name"] for b in stt["bots"]}
check("status: every 2b2t bot listed, the 6b6t bot not", "s" not in names and {"a", "b", "c", "p", "x"} <= names, names)
check("status: direct line + pool numbers", stt["direct"]["ms"] and stt["pool"]["best_ms"] and stt["pool"]["median_ms"], stt["pool"])
check("status: foreign proxy is measured only", next(b for b in stt["bots"] if b["name"] == "x")["note"].startswith("not a proxy"))
check("status: recent moves listed newest first", stt["moves"] and stt["moves"][0]["t"] >= stt["moves"][-1]["t"])
check("status JSON-serialisable", bool(json.dumps(stt)))
for bad in ({"quick_min": 2}, {"bad_ms": 10}, {"target": "host:notaport"}, {"exclude": "a"}):
    try:
        R.configure(M, M.load_config(cfg_path), **bad)
        check(f"settings validation refuses {bad}", False)
    except ValueError:
        check(f"settings validation refuses {bad}", True)

# ---------------------------------------------------------------------------
# 9. scheduling (no real threads)
# ---------------------------------------------------------------------------
STARTED = []
REAL_SR, REAL_DT = R.start_round, R._drops_tick
R.start_round = lambda mgr, path, kind: STARTED.append(kind) or True
DROPS_TICKED = []
R._drops_tick = lambda mgr, path: DROPS_TICKED.append(1) or False
st = R._state(cfg_path)
st["last_full"] = st["last_quick"] = time.time()
R._RT["due_full"] = False
R.tick(M, cfg_path)
check("nothing due: no round", STARTED == [])
st["last_quick"] = time.time() - 16 * 60
R.tick(M, cfg_path)
check("quick round when quick_min has passed", STARTED == ["quick"], STARTED)
st["last_full"] = time.time() - 7 * 3600
R.tick(M, cfg_path)
check("full round when full_h has passed", STARTED[-1] == "full", STARTED)
st["last_full"] = st["last_quick"] = time.time()
R.configure(M, M.load_config(cfg_path), enabled=True)
R.tick(M, cfg_path)
check("turning it on starts a full round at once", STARTED[-1] == "full", STARTED)
R.configure(M, M.load_config(cfg_path), enabled=False)
STARTED.clear()
st["last_full"] = st["last_quick"] = 0
n_dt = len(DROPS_TICKED)
R.tick(M, cfg_path)
check("off: never measures", STARTED == [])
check("off: no drop watch either", len(DROPS_TICKED) == n_dt)
R.configure(M, M.load_config(cfg_path), enabled=True)
R._RT["running"] = "quick"
R.tick(M, cfg_path)
check("the drop watch runs every tick, even while a round is measuring", len(DROPS_TICKED) == n_dt + 1)
R._RT["running"] = None
R.start_round, R._drops_tick = REAL_SR, REAL_DT
R._RT["due_full"] = False

# ---------------------------------------------------------------------------
# 10. bulk "best" assignment and the ticket-bot deploy path
# ---------------------------------------------------------------------------
cfg = M.load_config(cfg_path)
RK = R._rank_key(R._state(cfg_path), time.time())     # (tier, score): equal scores are equally good picks
by_host = {e["host"]: e for e in DC}
others = {cp(n)["host"] for n in RUN if n != "d"}
exp = R.order(M, cfg, [e for e in DC if e["valid"] and e["host"] not in others])
res = M.set_proxies_bulk(cfg, ["d"], [dict(e) for e in DC if e["valid"]], mode="best")
check("bulk 'best': the bot gets the best free proxy", res[0]["ok"] and RK(by_host[cp("d")["host"]]) == RK(exp[0]),
      (res, cp("d")["host"], RK(by_host[cp("d")["host"]]), exp[0]["host"], RK(exp[0])))
check("bulk 'best': never a proxy another bot holds", cp("d")["host"] not in others)
d = os.path.join(tmp, "t1")
os.makedirs(d)
json.dump({"client": {"server": {"address": "connect.2b2t.org"}}}, open(os.path.join(d, "config.json"), "w"))
c = M.load_config(cfg_path)
c["raw"]["instances"].append({"name": "t1", "dir": d, "launch_cmd": "./x", "config_file": "config.json"})
c["raw"]["settings"].setdefault("bot_api", {})["proxy_plan_id"] = 1
M.save_config(c)
RUN["t1"] = False
c = M.load_config(cfg_path)
held_now = {cp(n)["host"] for n in RUN if n != "t1"}
want = R.order(M, c, [e for e in DC if e["valid"] and e["host"] not in held_now])[0]
got = bot_api.assign_proxy(M, c, "t1", fetch=lambda token, **k: [dict(e) for e in DC], probe=lambda h, p: True)
check("ticket-bot deploys get the best free proxy too", RK(by_host[got["host"]]) == RK(want),
      (got["host"], RK(by_host[got["host"]]), want["host"], RK(want)))
# one pool: a ticket-bot deploy takes the best IP of any active plan (here a static residential one), even with the
# ticket bot's own plan setting pointing elsewhere
NEW_ISP = {"host": "20.0.0.9", "port": 6000, "user": "res9", "password": SECRET, "country": "US", "valid": True}
for _ in range(12):
    R._record(R._state(cfg_path), "20.0.0.9:6000", {"ok": True, "ms": 20.0}, time.time())
d2 = os.path.join(tmp, "t2")
os.makedirs(d2)
json.dump({"client": {"server": {"address": "connect.2b2t.org"}}}, open(os.path.join(d2, "config.json"), "w"))
c = M.load_config(cfg_path)
c["raw"]["instances"].append({"name": "t2", "dir": d2, "launch_cmd": "./x", "config_file": "config.json"})
c["raw"]["settings"]["proxy_autofix"]["mix_plans"] = True
M.save_config(c)
RUN["t2"] = False
f10 = lambda token, valid_only=False, plan_id=None, **k: [dict(e) for e in (DC if plan_id == 1 else ISP + [NEW_ISP]
                                                                             if plan_id == 2 else [])]
got2 = bot_api.assign_proxy(M, M.load_config(cfg_path), "t2", fetch=f10, probe=lambda h, p: True)
check("ticket-bot deploys, one pool: the best IP of any plan type", got2["host"] == "20.0.0.9", got2)
check("...written with that IP's own login", json.load(open(os.path.join(d2, "config.json")))["client"]["connectionProxy"]
      ["user"] == "res9")
c = M.load_config(cfg_path)
c["raw"]["settings"]["proxy_autofix"]["mix_plans"] = False
M.save_config(c)

# ---------------------------------------------------------------------------
# 11. a new proxy right after a bot keeps getting dropped through its proxy (the console drop watch)
# ---------------------------------------------------------------------------


def zl(t, tag, msg):
    return f">   [{time.strftime('%Y/%m/%d %H:%M:%S', time.localtime(t))}] [{tag}] [INFO] {msg}"


def console(*evs, base=None):
    """evs: (seconds ago, 'connect', 'ip:port' | 'host/ip:port') or (seconds ago, 'disc', reason) — the way a
    ZenithProxy console prints them, with colour codes, the banner and a stack trace line around them."""
    base = base or time.time()
    out = [zl(base - 4000, "Proxy", "Starting ZenithProxy-3.8.2"), zl(base - 3990, "Discord", "Session disconnected")]
    for ago, kind, what in evs:
        t = base - ago
        if kind == "connect":
            out.append(zl(t, "Client", "Connected to " + (what if "/" in what else "/" + what) + "!"))
            out.append(zl(t + 1, "Chat", "\x1b[38;2;255;170;0mPosition in queue: 590\x1b[0m"))
        else:
            out.append(zl(t, "Client", "Disconnected: " + what))
            out.append("\x1b[1m\x1b[38;2;233;30;99mDisconnected\x1b[0m\x1b[38;2;233;30;99m")
            out.append("\tat java.base/sun.nio.ch.SocketChannelImpl.throwConnectionReset(SocketChannelImpl.java:399)")
    return "\n".join(out)


ev = R.console_events(console((900, "connect", "99.9.9.9:6000"), (60, "disc", "java.net.SocketException: Connection reset"),
                              (30, "connect", "connect.2b2t.org/40.223.14.133:25565")))
check("console: connects and disconnects read, colour codes, prompt and banners ignored",
      [e[1] for e in ev] == ["connect", "disconnect", "connect"] and ev[1][2] == "java.net.SocketException: Connection reset", ev)
check("console: a proxy shows as '/ip:port', the direct line as 'host/ip:port'",
      ev[1][3] == ("", "99.9.9.9", 6000) and ev[2][3] == ("connect.2b2t.org", "40.223.14.133", 25565), ev)
check("console: a [Discord] 'Session disconnected' is not the server connection", all(e[2] != "Session disconnected" for e in ev))
for r in ("java.net.SocketException: Connection reset", "Connection timed out.", "Read timed out.", "Connection closed.",
          "You have lost connection to the server", "io.netty.channel.StacklessClosedChannelException",
          "java.io.IOException: An established connection was aborted by the software in your host machine"):
    check(f"a drop: {r[:45]}", R.is_drop(r))
for r in ("Manual Disconnect", "You are logging in too fast, try again later.", "java.net.UnknownHostException: 2b2t.org",
          "io.netty.handler.proxy.ProxyConnectException: socks5, password, /1.2.3.4:5 => connect.2b2t.org:25565, authStatus: FAILURE",
          "Server closed.", "You are already connected to this proxy!", "Login failed: Authentication service unavailable.",
          "Server restarting", "You were kicked for spam"):
    check(f"not a drop: {r[:45]}", not R.is_drop(r))
NOW = time.time()
RST = "java.net.SocketException: Connection reset"
check("decide: one drop is not the proxy's fault", R.decide_drop([(NOW - 60, RST)], (NOW - 60, RST), NOW, 2, 300) is None)
check("decide: two drops, the latest a minute ago -> new proxy",
      bool(R.decide_drop([(NOW - 3000, RST), (NOW - 60, RST)], (NOW - 60, RST), NOW, 2, 300)))
check("decide: ...but not once the latest is old news (it may be deep in a new queue session)",
      R.decide_drop([(NOW - 3000, RST), (NOW - 400, RST)], (NOW - 400, RST), NOW, 2, 300) is None)
check("decide: a manual disconnect since: left as it is",
      R.decide_drop([(NOW - 3000, RST), (NOW - 60, RST)], (NOW - 30, "Manual Disconnect"), NOW, 2, 300) is None)
check("decide: a failed retry since ('logging in too fast') changes nothing: it's at the back of the queue anyway",
      bool(R.decide_drop([(NOW - 3000, RST), (NOW - 60, RST)], (NOW - 50, "You are logging in too fast"), NOW, 2, 300)))
check("decide: the reason says what happened", "connection reset" in R.decide_drop([(NOW - 99, RST), (NOW - 60, "Connection timed out.")],
      (NOW - 60, "Connection timed out."), NOW, 2, 300))

CONSOLES = {}
logs_fn = lambda inst: CONSOLES.get(inst["name"], "")
STARTS = {}
started_fn = lambda mgr, inst: STARTS.get(inst["name"])


def drop_reset():
    R._RT["console"].clear()
    R._RT["console_since"].clear()
    R._RT["drop_moved"].clear()
    R._RT["drop_nopick"].clear()
    R._RT["drop_note"].clear()
    M._PROXYFIX_RT["bot_fixed"].clear()
    R._RT["handout"].clear()               # each scenario stands for a separate moment (picks reserve for 10 min)
    CONSOLES.clear()
    STARTS.clear()
    EVENTS.clear()


def ev_drops(**kw):
    return R.evaluate_drops(M, cfg_path, logs_fn=logs_fn, started_fn=started_fn,
                            player_fn=kw.get("player_fn", lambda m, i, p: False))


R.configure(M, M.load_config(cfg_path), auto_move=True, speed_swaps=False, exclude=["excl"])
RUN["x"] = True
check("drop watch fixture: x is on a proxy that isn't this account's (like a stale or foreign one)", cp("x")["host"] == "99.9.9.9")
drop_reset()
CONSOLES["x"] = console((3000, "connect", "99.9.9.9:6000"), (60, "disc", RST), (30, "connect", "99.9.9.9:6000"))
mv = ev_drops()
check("one drop through its proxy: nothing changes", mv is None and cp("x")["host"] == "99.9.9.9" and not EVENTS, (mv, EVENTS))
stx = next(b for b in R.status(M, M.load_config(cfg_path))["bots"] if b["name"] == "x")
check("...but the status says so", stx["drops"] == 1 and "dropped once" in stx["note"], stx)
drop_reset()
CONSOLES["x"] = console((7000, "connect", "99.9.9.9:6000"), (5000, "disc", RST), (4980, "connect", "99.9.9.9:6000"),
                        (60, "disc", RST), (30, "connect", "99.9.9.9:6000"))
mv = ev_drops()
newx = cp("x")["host"]
check("dropped twice through it within 3 h, the latest a minute ago: a new proxy right away",
      mv and mv["name"] == "x" and mv["at"] == "drop" and newx != "99.9.9.9", mv)
check("...a free, good one of this account that no other bot holds",
      newx in {e["host"] for e in DC if e["valid"]} and newx not in {cp(n)["host"] for n in RUN if n != "x"}, newx)
check("...through the fixer's safe path (stop -> write -> start), noted and notified",
      EVENTS[:2] == ["stop:x", "start:x"] and any("new proxy after drops: x" in e for e in EVENTS)
      and R._state(cfg_path)["moves"][-1]["at"] == "drop" and not M._pf_busy(), EVENTS)
check("...the reason names the drops", "2 times" in mv["why"] and "connection reset" in mv["why"], mv["why"])
EVENTS.clear()
mv = ev_drops()
check("the old proxy's drops never count against the new one (same console read again)", mv is None and cp("x")["host"] == newx
      and not EVENTS, (mv, EVENTS))
CONSOLES["x"] = console((600, "connect", f"{newx}:6000"), (300, "disc", RST), (280, "connect", f"{newx}:6000"),
                        (60, "disc", RST), (40, "connect", f"{newx}:6000"))
mv = ev_drops()
check("the new proxy drops twice too, within the cooldown: it waits (no IP churn)", mv is None and cp("x")["host"] == newx, mv)
check("...and says why", "cooldown" in next(b for b in R.status(M, M.load_config(cfg_path))["bots"] if b["name"] == "x")["note"])
R._RT["drop_moved"]["x"] -= 61 * 60
M._PROXYFIX_RT["bot_fixed"].clear()
mv = ev_drops()
check("...after the cooldown it gets another one", mv and mv["name"] == "x" and cp("x")["host"] not in (newx, "99.9.9.9"), mv)
# drops that are part of a wave (2b2t or this host went down for everyone) are not the proxy's fault
drop_reset()
hx = cp("x")["host"]
CONSOLES["x"] = console((5000, "connect", f"{hx}:6000"), (3000, "disc", RST), (2980, "connect", f"{hx}:6000"),
                        (60, "disc", RST), (30, "connect", f"{hx}:6000"))
CONSOLES["a"] = console((9000, "connect", f"{cp('a')['host']}:6000"), (62, "disc", RST))
CONSOLES["p"] = console((9000, "connect", "connect.2b2t.org/40.223.14.133:25565"), (58, "disc", "Connection closed."))
mv = ev_drops()
check("a drop that hit two other bots at the same moment is a wave: no change", mv is None and cp("x")["host"] == hx, mv)
CONSOLES.pop("p")
R._RT["console"].pop("p", None)
mv = ev_drops()
check("...one other bot dropping then too is still the proxy's problem: changed", mv and mv["name"] == "x", mv)
drop_reset()
hx = cp("x")["host"]
CONSOLES["x"] = console((5000, "connect", f"{hx}:6000"), (3000, "disc", RST), (2980, "connect", f"{hx}:6000"),
                        (60, "disc", RST), (20, "disc", "Manual Disconnect"))
check("disconnected by hand after the drops: left alone", ev_drops() is None and cp("x")["host"] == hx)
CONSOLES["x"] = console((5000, "connect", f"{hx}:6000"), (3000, "disc", RST), (2980, "connect", f"{hx}:6000"),
                        (600, "disc", RST), (580, "connect", f"{hx}:6000"))
R._RT["console"].clear()
check("the latest drop 10 min ago (deep in a new queue session): left alone", ev_drops() is None and cp("x")["host"] == hx)
CONSOLES["x"] = console((5000, "connect", "connect.2b2t.org/40.223.14.133:25565"), (3000, "disc", RST),
                        (60, "disc", RST))
R._RT["console"].clear()
check("drops on another route (direct) don't count against its proxy", ev_drops() is None and cp("x")["host"] == hx)
STARTS["x"] = time.time() - 30
CONSOLES["x"] = console((5000, "connect", f"{hx}:6000"), (3000, "disc", RST), (2980, "connect", f"{hx}:6000"),
                        (60, "disc", RST), (25, "connect", f"{hx}:6000"))
R._RT["console"].clear()
check("drops from before the bot's current start don't count", ev_drops() is None and cp("x")["host"] == hx)
STARTS.clear()
R._RT["console"].clear()
R._RT["console_since"].clear()
R.configure(M, M.load_config(cfg_path), auto_move=False)
check("auto_move off: never changed", ev_drops() is None and cp("x")["host"] == hx)
R.configure(M, M.load_config(cfg_path), auto_move=True, exclude=["excl", "x"])
check("excluded bot: never changed", ev_drops() is None and cp("x")["host"] == hx)
R.configure(M, M.load_config(cfg_path), exclude=["excl"])
# a player on the bot: it keeps its proxy for now
drop_reset()
hb = cp("b")["host"]
CONSOLES["b"] = console((5000, "connect", f"{hb}:6000"), (3000, "disc", RST), (2980, "connect", f"{hb}:6000"),
                        (60, "disc", "Read timed out."), (30, "connect", f"{hb}:6000"))
mv = ev_drops(player_fn=lambda m, i, p: True)
check("a player is connected to it: no change, and the status says why", mv is None and cp("b")["host"] == hb
      and "player" in next(x for x in R.status(M, M.load_config(cfg_path))["bots"] if x["name"] == "b")["note"], mv)
mv = ev_drops()
check("...changed once the player has left", mv and mv["name"] == "b" and cp("b")["host"] != hb
      and cp("b")["type"] == "SOCKS5", mv)
# no free proxy answers: nothing changes, and it doesn't probe every minute
drop_reset()
hx = cp("x")["host"]
CONSOLES["x"] = console((5000, "connect", f"{hx}:6000"), (3000, "disc", RST), (2980, "connect", f"{hx}:6000"),
                        (60, "disc", RST), (30, "connect", f"{hx}:6000"))
REAL_FP = R.probe
R.probe = lambda *a, **k: {"ok": False, "ms": None, "stage": "tunnel", "error": "down"}
mv = ev_drops()
check("no free proxy answers a live check: nothing changes", mv is None and cp("x")["host"] == hx and not EVENTS, (mv, EVENTS))
PROBED.clear()
R.probe = fake_probe
mv = ev_drops()
check("...and it doesn't retry every minute (10 min backoff)", mv is None and not PROBED, PROBED)
R._RT["drop_nopick"].clear()
R._RT["handout"].clear()
check("...after which it does", (ev_drops() or {}).get("name") == "x")
R.probe = REAL_FP
# a direct (prio) bot is never touched by this
drop_reset()
CONSOLES["p"] = console((5000, "connect", "connect.2b2t.org/40.223.14.133:25565"), (3000, "disc", RST), (60, "disc", RST))
check("a direct prio bot that gets dropped: nothing to change", ev_drops() is None and cp("p")["enabled"] is False)
# the fixer or prio policy is changing bots: wait
drop_reset()
hx = cp("x")["host"]
CONSOLES["x"] = console((5000, "connect", f"{hx}:6000"), (3000, "disc", RST), (2980, "connect", f"{hx}:6000"),
                        (60, "disc", RST), (30, "connect", f"{hx}:6000"))
tok = M._pf_claim()
check("the fixer is busy: no change this time", ev_drops() is None and cp("x")["host"] == hx)
M._pf_release(tok)
check("...next check it goes ahead", (ev_drops() or {}).get("name") == "x" and not M._pf_busy())
check("no passwords in the stored moves", SECRET not in open(R._state_path(cfg_path), encoding="utf-8").read())
# just_disconnected: what the prio policy uses to know a restart costs nothing
inst_x = M.load_config(cfg_path)["by_name"]["x"]
jd = lambda text: R.just_disconnected(M, inst_x, logs_fn=lambda i: text)
check("just disconnected (a drop a minute ago): a restart costs nothing", jd(console((900, "connect", "1.2.3.4:5"), (60, "disc", RST))))
check("...10 minutes ago: no", not jd(console((900, "connect", "1.2.3.4:5"), (600, "disc", RST))))
check("...by hand: no", not jd(console((900, "connect", "1.2.3.4:5"), (30, "disc", "Manual Disconnect"))))
check("...never disconnected: no", not jd(console((900, "connect", "1.2.3.4:5"))))
# the 60 s schedule: one check at a time, in the background
calls = []
REAL_EV = R.evaluate_drops
R.evaluate_drops = lambda mgr, path: calls.append(path) or time.sleep(0.2)
R._RT["drop_check"] = 0.0
first = R._drops_tick(M, cfg_path)
second = R._drops_tick(M, cfg_path)
time.sleep(0.5)
check("drop watch: started once, not again within a minute", first is True and second is False and calls == [cfg_path], calls)
R._RT["drop_check"] = 0.0
R._DROP_LOCK.acquire()
check("drop watch: never two at once", R._drops_tick(M, cfg_path) is False)
R._DROP_LOCK.release()
R._RT["drop_check"] = time.time() + 7 * 86400
check("drop watch: a clock set back doesn't silence it", R._drops_tick(M, cfg_path) is True)
time.sleep(0.5)
R.evaluate_drops = REAL_EV
# YOUR OWN proxies (own_hosts, e.g. OVH3): never moved off by drops; an alert when a bot can't connect through one
drop_reset()
c = json.load(open(os.path.join(tmp, "x", "config.json"), encoding="utf-8"))
c["client"]["connectionProxy"].update(host="99.9.9.9", port=6000)
json.dump(c, open(os.path.join(tmp, "x", "config.json"), "w", encoding="utf-8"))
R.configure(M, M.load_config(cfg_path), own_hosts=["99.9.9.9"])
check("own_hosts: recognised", R.is_own(M.load_config(cfg_path), "99.9.9.9") and not R.is_own(M.load_config(cfg_path), "10.0.0.1"))
CONSOLES["x"] = console((5000, "connect", "99.9.9.9:6000"), (3000, "disc", RST), (2980, "connect", "99.9.9.9:6000"),
                        (60, "disc", RST), (30, "connect", "99.9.9.9:6000"))
CONN_X = {"x": True}
evd = lambda: R.evaluate_drops(M, cfg_path, logs_fn=logs_fn, started_fn=started_fn, player_fn=lambda m, i, p: False,
                               connected_fn=lambda m, i: CONN_X.get(i["name"], True))
check("own proxy: dropped twice within 3 h, but never moved to another proxy", evd() is None and cp("x")["host"] == "99.9.9.9"
      and not any(e.startswith("stop:") for e in EVENTS), EVENTS)
PCE = "io.netty.handler.proxy.ProxyConnectException: socks5, password, /99.9.9.9:6000 => connect.2b2t.org:25565, status: GENERAL_FAILURE"
CONSOLES["x"] = console((5000, "connect", "99.9.9.9:6000"), (200, "disc", PCE), (150, "disc", PCE), (100, "disc", PCE), (50, "disc", PCE))
CONN_X["x"] = False
EVENTS.clear()
evd()
check("own proxy can't connect (retrying, failing): one alert, still not moved",
      [e for e in EVENTS if "own proxy failing" in e] == ["notify:⚠ own proxy failing: x"] and cp("x")["host"] == "99.9.9.9", EVENTS)
stx = next(b for b in R.status(M, M.load_config(cfg_path))["bots"] if b["name"] == "x")
check("...the card says so", "alerted" in stx["note"], stx["note"])
EVENTS.clear()
evd()
check("...not repeated every minute", not any("own proxy failing" in e for e in EVENTS), EVENTS)
R._RT["own_alert"]["x"]["notified"] -= 3700
evd()
check("...repeated after an hour if it still can't", any("own proxy failing" in e for e in EVENTS), EVENTS)
CONN_X["x"] = True
EVENTS.clear()
evd()
check("...and a 'working again' message once it connects", any("own proxy working again: x" in e for e in EVENTS)
      and "x" not in R._RT["own_alert"], EVENTS)
CONSOLES["x"] = console((5000, "connect", "99.9.9.9:6000"), (10, "disc", "Manual Disconnect"))   # after the failures above
CONN_X["x"] = False
EVENTS.clear()
evd()
check("own proxy, bot disconnected on purpose since its failures: no alert", not any("own proxy" in e for e in EVENTS), len(EVENTS))
stx = next(b for b in R.status(M, M.load_config(cfg_path))["bots"] if b["name"] == "x")
check("own proxy: the card says it's never swapped", "never swapped" in stx["note"], stx["note"])
R._RT["own_alert"].clear()
try:
    R.configure(M, M.load_config(cfg_path), own_hosts="99.9.9.9")
    check("settings validation refuses own_hosts that isn't a list", False)
except ValueError:
    check("settings validation refuses own_hosts that isn't a list", True)
R.configure(M, M.load_config(cfg_path), own_hosts=[])
for bad in ({"drop_count": 0}, {"drop_window_min": 5}, {"drop_cooldown_min": 1}):
    try:
        R.configure(M, M.load_config(cfg_path), **bad)
        check(f"settings validation refuses {bad}", False)
    except ValueError:
        check(f"settings validation refuses {bad}", True)

# ---------------------------------------------------------------------------
# 12. the OWN pool (settings.own_pool): your own proxies, handed out before any Webshare one
# ---------------------------------------------------------------------------
drop_reset()
c = M.load_config(cfg_path)
c["raw"]["settings"]["own_pool"] = [{"host": f"own-{n}", "port": 7000 + n, "user": f"ou{n}", "password": SECRET,
                                     "label": f"OVH 15.0.0.{n}", "type": "SOCKS5"} for n in range(1, 6)]
c["raw"]["settings"]["route_rank"]["own_hosts"] = ["100.99.0.1"]
M.save_config(c)
# a bot already on own proxy 2 under the server's raw address, and a planned proxy pointing at own-3
c = json.load(open(os.path.join(tmp, "e1", "config.json"), encoding="utf-8"))
c["client"]["connectionProxy"].update(host="100.99.0.1", port=7002, type="SOCKS5")
json.dump(c, open(os.path.join(tmp, "e1", "config.json"), "w", encoding="utf-8"))
M.proxy_plan_set(M.load_config(cfg_path), "e2", "own-3", 7003, "ou3", SECRET)
cfg = M.load_config(cfg_path)
own = R.own_entries(M, cfg)
check("own pool: free entries only — not one a bot uses (even under the raw address) or one a plan points at",
      sorted(e["host"] for e in own) == ["own-1", "own-4", "own-5"], [e["host"] for e in own])
check("own pool: entries carry their own login and SOCKS5", all(e["subtype"] == "own" and e["type"] == "SOCKS5"
      and e["user"].startswith("ou") for e in own))
check("own pool: its hosts count as your own (never swapped)", R.is_own(cfg, "own-4") and R.is_own(cfg, "100.99.0.1")
      and not R.is_own(cfg, "10.0.0.7"))
lst = R._listing(M, cfg)
check("listing: Webshare + the free own proxies", {"own-1", "own-4", "own-5"} <= {e["host"] for e in lst}
      and any(e.get("subtype") == "default" for e in lst))
for n, ms in ((1, 90.0), (4, 60.0)):
    for _ in range(12):
        R._record(R._state(cfg_path), f"own-{n}:{7000 + n}", {"ok": True, "ms": ms}, time.time())
for _ in range(12):
    R._record(R._state(cfg_path), "own-5:7005", {"ok": False, "ms": None, "stage": "tunnel", "error": "down"}, time.time())
R._RT["handout"].clear()
o = R.order(M, cfg, [e for e in lst if e["host"] in ("own-1", "own-4", "own-5", "10.0.0.7")])
check("ranking: a working own proxy goes before even a much faster Webshare one (own-4 60 ms, own-1 90 ms, then Webshare 40 ms)",
      [e["host"] for e in o[:3]] == ["own-4", "own-1", "10.0.0.7"], [e["host"] for e in o])
check("ranking: a failing own proxy goes last", o[-1]["host"] == "own-5", [e["host"] for e in o])
fr = M._free_webshare_proxies(cfg)
check("prio policy / pre-start hand-outs: own pool first", fr and fr[0]["host"] == "own-4", [e["host"] for e in fr[:3]])
ch = M._proxy_change_for(fr[0], {"has_type": True, "type": "HTTP"})
check("...written as SOCKS5 with its own login, even over an HTTP bot", ch["ptype"] == "SOCKS5" and ch["user"] == "ou4", ch)
fx = M.load_config(cfg_path)
fx["raw"]["settings"]["proxy_autofix"]["auth"] = "ip"
check("route moves: own proxy keeps its login even in IP-auth mode, and SOCKS5",
      R._change_for(M, fx, fr[0], {"has_type": True})["user"] == "ou4" and R._change_for(M, fx, fr[0], {"has_type": True})["ptype"] == "SOCKS5")
p = M.plan_proxy_fixes([{"name": "z", "host": "10.0.0.21", "port": 6000, "enabled": True, "active": True}],
                       [dict(e, subtype="default") for e in DC] + own, {}, set(), {"10.0.0.21"},
                       order=lambda l: R.order(M, cfg, l), mix_plans=True)
check("live fixer: a dead Webshare proxy is replaced from the own pool first", p["assign"] and p["assign"][0]["new"]["host"] == "own-4",
      p["assign"])
RUN["e1"] = False
before_e1 = cp("e1")["host"]
check("pre-start: a bot on your own proxy is never swapped", R.prestart(M, M.load_config(cfg_path)["by_name"]["e1"]) is None
      and cp("e1")["host"] == before_e1 == "100.99.0.1")
# Webshare down: the own pool still hands out
REAL_WLP2 = M.webshare_list_plans
def ws_down(token):
    raise ValueError("Webshare API rejected the token (401/403)")
M.webshare_list_plans = ws_down
R._RT["listing"], R._RT["listing_t"] = [], 0.0
lst2 = R._listing(M, M.load_config(cfg_path))
check("Webshare unavailable: the listing is the own pool alone (no error)", lst2 and all(e["subtype"] == "own" for e in lst2))
mc = M.load_config(cfg_path)
mc["raw"]["settings"]["proxy_autofix"]["mix_plans"] = True
M.save_config(mc)
fr2 = M._free_webshare_proxies(M.load_config(cfg_path))
check("...and the prio policy still gets an own proxy", fr2 and fr2[0]["subtype"] == "own", fr2[:1])
# ticket-bot deploys: own pool first, SOCKS5 written; a bot already on an own proxy keeps it
d3 = os.path.join(tmp, "t3"); os.makedirs(d3)
json.dump({"client": {"server": {"address": "connect.2b2t.org"}}}, open(os.path.join(d3, "config.json"), "w"))
c = M.load_config(cfg_path)
c["raw"]["instances"].append({"name": "t3", "dir": d3, "launch_cmd": "./x", "config_file": "config.json"})
M.save_config(c)
RUN["t3"] = False
got3 = bot_api.assign_proxy(M, M.load_config(cfg_path), "t3", fetch=lambda token, **k: [], probe=lambda h, p: True)
c3 = json.load(open(os.path.join(d3, "config.json")))["client"]["connectionProxy"]
check("ticket-bot deploy with Webshare down: gets an own proxy, written as SOCKS5 with its login",
      got3["host"].startswith("own-") and c3["type"] == "SOCKS5" and c3["user"].startswith("ou"), (got3, c3))
again = bot_api.assign_proxy(M, M.load_config(cfg_path), "t3", fetch=lambda token, **k: [], probe=lambda h, p: True)
check("...and keeps it next time", again.get("kept") and again["host"] == got3["host"], again)
M.webshare_list_plans = REAL_WLP2
R._RT["listing"], R._RT["listing_t"] = [], 0.0

print()
print("ALL CHECKS PASSED" if not fails else f"{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
