"""History page (sidebar → History): what happened to the bots, kept on disk for KEEP_DAYS.

Two sources. The bots' own log files (log/latest.log, and the rolled proxy-*.log.zip next to it) give disconnects with
their reason, how long the bot was gone, queue times, deaths, failed logins and who took control. The manager itself
adds crashes, restarts, jobs, proxy changes and what people did in the dashboard.

A disconnect and all its failed retries are ONE entry: it opens at the first disconnect, counts the tries and closes
when the bot reaches the queue or the world again. Everything sits in one SQLite file next to instances.json."""
import glob
import json
import os
import re
import sqlite3
import sys
import threading
import time
import zipfile

KEEP_DAYS = 30
INTERVAL = 10
SAME_OUTAGE = 60          # a bot that drops again this soon after coming back never really came back
MIN_QUEUE = 60            # a shorter wait isn't worth an entry
TOGETHER = 20             # other bots that dropped this close to one: it wasn't only that bot
OWN = ("hand", "stop", "safety", "login", "retry")      # disconnects that say nothing about the other bots
MERGE_USE = 600           # console commands / setting changes by one person on one bot: one entry per 10 minutes
TYPES = ("connection", "trouble", "jobs", "proxies", "people")

_ANSI = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]")
_STAMP = re.compile(rb"^\[(\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d)(?:\.\d+)?\] \[([^\]]+)\] \[([A-Z]+)\] ?(.*)$", re.S)
_TAGS = (b"Client", b"Terminal", b"Auth", b"Proxy")
_EMOJI = re.compile(r"^[^\w\[(]+")

H = None


def _to_epoch(m, _cache={}):
    """Local time of the machine -> epoch. mktime is slow, so the hour is looked up once."""
    key = m.group(1, 2, 3, 4)
    base = _cache.get(key)
    if base is None:
        if len(_cache) > 2000:
            _cache.clear()
        base = _cache[key] = time.mktime((int(key[0]), int(key[1]), int(key[2]), int(key[3]), 0, 0, 0, 0, -1))
    return base + int(m.group(5)) * 60 + int(m.group(6))


# ---- a disconnect reason in plain words ----
_REASONS = [
    (r"proxyconnectexception.*status: 402", "its proxy plan ran out", "proxy"),
    (r"proxyconnectexception.*(auth|407)", "its proxy refused the login", "proxy"),
    (r"proxyconnectexception.*time", "its proxy didn't answer", "proxy"),
    (r"proxyconnectexception|proxy.*(refused|unreachable)", "its proxy couldn't reach the server", "proxy"),
    (r"connection verified", "2b2t checked the connection", "retry"),
    (r"unknownhost", "the server's address couldn't be looked up", "net"),
    (r"manual disconnect", "disconnected by hand", "hand"),
    (r"proxy shutting down|server closed|server restart|server is restarting", "the server restarted", "server"),
    (r"connection reset|closedchannel|broken pipe|forcibly closed|connection was aborted", "the connection was cut", "net"),
    (r"timed? ?out|timeout", "the connection timed out", "net"),
    (r"^connection closed", "the server closed the connection", "net"),
    (r"lost connection to the server", "the server dropped the bot", "net"),
    (r"logging in too fast", "logging in too fast", "retry"),
    (r"already connected to this proxy", "the server still had the bot logged in", "retry"),
    (r"authentication serv|service unavailable", "the login servers were down", "login"),
    (r"login failed|not logged into your minecraft|invalid_grant|sign in again", "the login failed", "login"),
    (r"\[autodisconnect\].*health|^health:", "AutoDisconnect: low health", "safety"),
    (r"\[autodisconnect\].*totem", "AutoDisconnect: totem used", "safety"),
    (r"auto client disconnect", "AutoDisconnect: a player left the bot", "safety"),
]
_REASONS = [(re.compile(p, re.I), t, k) for p, t, k in _REASONS]


def plain_reason(raw):
    """(text, kind) for a raw disconnect message. Unknown ones stay as they are: first line with words, shortened."""
    for rx, text, kind in _REASONS:
        if rx.search(raw or ""):
            return text, kind
    line = next((x.strip() for x in (raw or "").splitlines() if re.search(r"[A-Za-z]{2}", x)), "no reason given")
    return (line[:157] + "…") if len(line) > 158 else line, "other"


def _open_log(path):
    """Read a log without standing in the way: on Windows a file opened the normal way can't be renamed by the bot when
    its log rolls over."""
    if sys.platform != "win32":
        return open(path, "rb")
    import ctypes
    import msvcrt
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    h = k.CreateFileW(path, 0x80000000, 7, None, 3, 0x80, None)       # read; share read, write and delete; must exist
    if h in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY), "rb")


class History:
    def __init__(self, M, cfg_path, path=None):
        self.M, self.cfg_path = M, cfg_path
        self.path = path or cfg_path + ".history.db"
        self.lock = threading.RLock()
        self.filling = False
        self._bots = {}                   # bot -> its state (see _state)
        self._pruned = 0
        self.renamed = {}                 # old name -> new name
        self._open()

    # ---- storage ----
    def _open(self):
        try:
            self._connect()
        except sqlite3.DatabaseError as e:            # a damaged file never stops the manager: set it aside
            print(f"[history] {self.path} can't be read ({e}), starting a new one")
            try:
                self.db.close()
                os.replace(self.path, self.path + ".damaged")
            except (OSError, AttributeError):
                pass
            self._connect()

    def _connect(self):
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, until REAL,
                bot TEXT NOT NULL DEFAULT '', type TEXT NOT NULL, kind TEXT NOT NULL, sev TEXT NOT NULL,
                text TEXT NOT NULL, who TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 0,
                extra TEXT NOT NULL DEFAULT '{}');
            CREATE INDEX IF NOT EXISTS events_t ON events(t);
            CREATE INDEX IF NOT EXISTS events_bot ON events(bot, t);
            CREATE TABLE IF NOT EXISTS bots(bot TEXT PRIMARY KEY, state TEXT NOT NULL);""")
        self.db.commit()

    def add(self, type_, kind, sev, text, bot="", who="", t=None, until=None, n=0, extra=None):
        with self.lock:
            cur = self.db.execute("INSERT INTO events(t,until,bot,type,kind,sev,text,who,n,extra) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                  (t if t is not None else time.time(), until, bot or "", type_, kind, sev, str(text)[:400],
                                   who or "", n, json.dumps(extra or {})))
            self.db.commit()
            return cur.lastrowid

    def _set(self, eid, **kv):
        self.db.execute("UPDATE events SET " + ",".join(f"{k}=?" for k in kv) + " WHERE id=?", (*kv.values(), eid))

    def rename(self, old, new):
        with self.lock:
            self.db.execute("UPDATE events SET bot=? WHERE bot=?", (new, old))
            self.db.execute("DELETE FROM bots WHERE bot=?", (new,))
            self.db.execute("UPDATE bots SET bot=? WHERE bot=?", (new, old))
            self.renamed[old] = new
            if old in self._bots:
                self._bots[new] = self._bots.pop(old)
            self.db.commit()

    def query(self, bot="", types=(), start=None, end=None, offset=0, limit=100):
        where, args = [], []
        if bot:
            where.append("bot=?"); args.append(bot)
        if types:
            where.append("type IN (" + ",".join("?" * len(types)) + ")"); args += list(types)
        if start is not None:
            where.append("t>=?"); args.append(start)
        if end is not None:
            where.append("t<?"); args.append(end)
        sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY t DESC, id DESC LIMIT ? OFFSET ?"
        with self.lock:
            rows = [dict(r) for r in self.db.execute(sql, (*args, limit + 1, offset))]
            fleet = self.db.execute("SELECT COUNT(*) FROM bots").fetchone()[0] > 1
            first = self.db.execute("SELECT MIN(t) FROM events").fetchone()[0]
            for r in rows:
                r["extra"] = json.loads(r["extra"] or "{}")
                if fleet and r["kind"] == "outage" and r["extra"].get("why") not in OWN:
                    near = self.db.execute("SELECT bot,extra FROM events WHERE kind='outage' AND t BETWEEN ? AND ? AND bot<>?",
                                           (r["t"] - TOGETHER, r["t"] + TOGETHER, r["bot"]))
                    r["others"] = len({x[0] for x in near if json.loads(x[1] or "{}").get("why") not in OWN})
        return {"events": rows[:limit], "more": len(rows) > limit, "first": first}

    # ---- following the log files ----
    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="abm-history").start()

    def _loop(self):
        with self.lock:
            self.filling = self.db.execute("SELECT 1 FROM bots LIMIT 1").fetchone() is None
        while True:
            try:
                self.tick()
            except Exception as e:
                print(f"[history] {type(e).__name__}: {e}")
            self.filling = False
            time.sleep(INTERVAL)

    def tick(self):
        cfg = self.M.load_config(self.cfg_path)
        for inst in cfg["instances"]:
            try:
                self.follow(inst["name"], os.path.join(inst["dir"], "log"))
            except Exception as e:                             # one unreadable log never stops the others
                print(f"[history] {inst.get('name')}: {type(e).__name__}: {e}")
        self._forget(cfg)
        if time.time() - self._pruned > 3600:
            self._pruned = time.time()
            with self.lock:
                self.db.execute("DELETE FROM events WHERE COALESCE(until,t)<? AND NOT (kind='outage' AND until IS NULL AND t>?)",
                                (time.time() - KEEP_DAYS * 86400, time.time() - 2 * KEEP_DAYS * 86400))
                self.db.commit()

    def _forget(self, cfg):
        with self.lock:
            for bot in [r[0] for r in self.db.execute("SELECT bot FROM bots")]:
                if bot not in cfg["by_name"]:
                    self.db.execute("DELETE FROM bots WHERE bot=?", (bot,))
                    self.db.execute("UPDATE events SET until=? WHERE bot=? AND kind='outage' AND until IS NULL", (time.time(), bot))
                    self._bots.pop(bot, None)
            self.db.commit()

    def _state(self, bot):
        """What is known about a bot between two looks:
        ts/pos/ino = how far its log was read; up = None | 'queue' | 'game'; out = the open outage's entry id;
        last/lastEnd = the outage that just closed; q = when it joined the queue; login = its failed login."""
        s = self._bots.get(bot)
        if s is None:
            row = self.db.execute("SELECT state FROM bots WHERE bot=?", (bot,)).fetchone()
            s = json.loads(row[0]) if row else {"ts": 0, "pos": 0, "ino": 0, "up": "?"}
            self._bots[bot] = s
        return s

    def follow(self, bot, logdir):
        latest = os.path.join(logdir, "latest.log")
        try:
            st = os.stat(latest)
        except OSError:
            return
        with self.lock:
            s = self._state(bot)
            if st.st_ino == s["ino"] and st.st_size == s["pos"]:
                return
            if st.st_ino != s["ino"] or st.st_size < s["pos"]:         # new file: finish the old ones by their time stamps
                since = s["ts"] or time.time() - KEEP_DAYS * 86400
                rolled = []
                for p in glob.glob(os.path.join(glob.escape(logdir), "proxy-*.log*")):
                    try:
                        if os.path.getmtime(p) >= since - 5:
                            rolled.append((os.path.getmtime(p), p))
                    except OSError:
                        pass
                for _, p in sorted(rolled):
                    try:
                        if p.endswith(".zip"):
                            with zipfile.ZipFile(p) as z:
                                for name in z.namelist():
                                    with z.open(name) as f:
                                        self._read(bot, s, f, since)
                        elif p.endswith(".log"):
                            with _open_log(p) as f:
                                self._read(bot, s, f, since)
                    except (OSError, zipfile.BadZipFile, EOFError):
                        continue
                s["pos"], s["ino"] = 0, st.st_ino
                with _open_log(latest) as f:
                    s["pos"] = self._read(bot, s, f, since)
            else:
                with _open_log(latest) as f:
                    f.seek(s["pos"])
                    s["pos"] += self._read(bot, s, f, None)
            self.db.execute("INSERT OR REPLACE INTO bots(bot,state) VALUES(?,?)", (bot, json.dumps(s)))
            self.db.commit()                                   # entries and read position together: never twice, never lost

    def _read(self, bot, s, f, after):
        """Feed a log to _line(), one record = a stamped line plus the unstamped ones below it. `after`: skip records up to
        that time. Returns the bytes read; a half-written last line is left for the next look."""
        done, rec = 0, None
        for raw in f:
            if not raw.endswith(b"\n"):
                break
            done += len(raw)
            if raw[:1] == b"[":
                m = _STAMP.match(raw)
                if m:
                    if rec:
                        self._line(bot, s, *rec)
                    rec = None
                    if m.group(7) in _TAGS and m.group(8) != b"DEBUG":
                        ts = _to_epoch(m)
                        if after is None or ts > after:
                            rec = (ts, m.group(7), [m.group(9)])
                    continue
            if rec and len(rec[2]) < 25:
                rec[2].append(raw)
        if rec:
            self._line(bot, s, *rec)
        return done

    def _line(self, bot, s, ts, tag, parts):
        text = _ANSI.sub(b"", b"\n".join(p.rstrip(b"\r\n") for p in parts)).decode("utf-8", "replace").strip()
        if tag == b"Client":
            if text.startswith("Disconnected:"):
                self._down(bot, s, ts, text[13:].strip())
            elif text.startswith("Probably:"):
                self._probably(s, text[9:].strip())
            elif "Connected to" not in text:
                return
        elif tag == b"Terminal":
            lines = [x.strip() for x in text.splitlines()]
            title = lines[0] if lines else ""

            def field(name):
                i = lines.index(name) if name in lines else -1
                return lines[i + 1] if 0 <= i < len(lines) - 1 else ""
            if title == "Started Queuing":
                self._up(bot, s, ts, "queue")
            elif title == "Online":
                self._up(bot, s, ts, "game")
            elif title == "Player Death":
                dim = field("Dimension").replace("the_", "").replace("minecraft:", "")
                self._ev(bot, ts, "trouble", "death", "warn", "Died" + (f" in the {dim}" if dim else ""))
            elif title == "Login Failed":
                raw = " ".join(lines[1:])
                why = ("the saved login ran out, it has to sign in again" if re.search(r"invalid_grant|sign in again|expired", raw, re.I)
                       else "the sign-in was cancelled" if "Login Cancelled" in raw else "the login failed")
                s["login"] = {"t": (s.get("login") or {}).get("t") or ts, "why": why}
                if ts - s.get("loginSaid", 0) > 3600:
                    s["loginSaid"] = ts
                    self._ev(bot, ts, "trouble", "login", "crit", "Can't log in: " + why)
            elif title == "Server Restarting":
                s["srv"] = ts
            elif title == "Client Connected":
                self._ev(bot, ts, "people", "control", "info", "Took control of the bot", who=field("Username") or "Somebody")
            elif title in ("Prio Queue Status Detected", "Prio Queue Status Lost"):
                got = title.endswith("Detected")
                self._ev(bot, ts, "connection", "prio", "info" if got else "warn", "Has priority queue now" if got else "Lost priority queue")
        elif tag == b"Auth":
            if text.startswith("Login Here"):
                s["login"] = {"t": (s.get("login") or {}).get("t") or ts, "why": "it waits for somebody to sign in"}
            elif text.startswith("Logged in as"):
                s["login"] = None
        elif tag == b"Proxy":
            if text.startswith("Shutting Down"):
                s["shut"] = ts
            elif re.match(r"Starting (Aquarius|Zenith)Proxy", text):
                if s.get("up") in ("queue", "game") and not s.get("out"):     # died without saying goodbye
                    self._open_outage(bot, s, s["ts"] or ts, "its program stopped", "stop")
                s["up"], s["q"] = None, None
        s["ts"] = max(s["ts"], ts)

    def _ev(self, bot, ts, type_, kind, sev, text, who=""):
        if ts >= time.time() - KEEP_DAYS * 86400:
            self.db.execute("INSERT INTO events(t,bot,type,kind,sev,text,who) VALUES(?,?,?,?,?,?,?)",
                            (ts, bot, type_, kind, sev, text[:400], who))

    # ---- outages ----
    def _open_outage(self, bot, s, ts, text, kind):
        quiet = kind in ("hand", "stop", "server")
        cur = self.db.execute("INSERT INTO events(t,bot,type,kind,sev,text,extra) VALUES(?,?,?,?,?,?,?)",
                              (ts, bot, "connection", "outage", "info" if quiet else "warn", text,
                               json.dumps({"why": kind, "was": s.get("up") if s.get("up") in ("queue", "game") else ""})))
        s["out"], s["outT"], s["tries"], s["lastTry"], s["lastWhy"] = cur.lastrowid, ts, 0, ts, [text, kind]

    def _probably(self, s, text):
        """The bot's own guess at why it dropped (AquariusProxy), printed right below the reason. An entry shows the one
        for its first disconnect; the one for the newest failed try says what keeps the bot out."""
        if not s.get("out"):
            return
        if s.get("tries"):
            s["lastProb"] = text[:300]
        else:
            self._guess(s, text)

    def _guess(self, s, text):
        row = self.db.execute("SELECT extra FROM events WHERE id=?", (s["out"],)).fetchone()
        if row:
            self._set(s["out"], extra=json.dumps({**json.loads(row[0] or "{}"), "probably": text[:300]}))

    def _down(self, bot, s, ts, raw):
        text, kind = plain_reason(raw)
        if ts - s.get("shut", 0) <= 30 and kind in ("hand", "server", "other", "net"):
            text, kind = "the bot was stopped or restarted", "stop"
        elif ts - s.get("srv", 0) <= 900 and kind in ("net", "server", "other"):
            text, kind = "the server restarted", "server"
        if s.get("out"):
            s["tries"] += 1
            s["lastTry"], s["lastWhy"] = ts, [text, kind]
            self._set(s["out"], n=s["tries"])
        elif s.get("last") and s.get("up") != "?" and ts - s.get("lastEnd", 0) <= SAME_OUTAGE and kind not in ("hand", "stop"):
            s["out"], s["last"] = s["last"], None
            s["tries"] = s.get("tries", 0) + 1
            s["lastTry"], s["lastWhy"] = ts, [text, kind]
            self._set(s["out"], until=None, n=s["tries"])
        else:
            self._open_outage(bot, s, ts, text, kind)
            # bots that don't print a guess of their own: 2b2t's kick for doing nothing comes 20 minutes after they got in
            if "lost connection to the server" in raw and s.get("up") == "game" and 1170 <= ts - s.get("inT", 0) <= 1290:
                self._guess(s, "did nothing for 20 minutes, and 2b2t kicks for that. Turn on AntiAFK.")
        s["up"], s["q"], s["lastProb"] = None, None, None

    def _up(self, bot, s, ts, how):
        if s.get("out"):
            self._set(s["out"], until=ts, n=s.get("tries", 0))
            s["last"], s["lastEnd"], s["out"] = s["out"], ts, None
        if how == "queue":
            s["q"] = s.get("q") or ts
        elif s.get("q"):
            if ts - s["q"] >= MIN_QUEUE:
                self.db.execute("INSERT INTO events(t,until,bot,type,kind,sev,text) VALUES(?,?,?,?,?,?,?)",
                                (ts, ts, bot, "connection", "queue", "ok", f"In game after {span(ts - s['q'])} in the queue"))
            s["q"] = None
        if how == "game" and s.get("up") != "game":
            s["inT"] = ts
        s["up"], s["login"] = how, None

    # ---- what needs somebody right now ----
    def problems(self, cfg):
        """Bots that keep failing to get in, can't log in, or whose proxy fails. Crashed bots and stopped jobs are already
        on the dashboard's rows, the page adds those itself."""
        out, now = {}, time.time()
        with self.lock:
            states = {i["name"]: dict(self._state(i["name"])) for i in cfg["instances"]}
        for inst in cfg["instances"]:
            name, s = inst["name"], states[inst["name"]]
            if self.M.instance_status(inst) != "running":
                continue
            if s.get("login"):
                out[name] = {"bot": name, "kind": "login", "since": s["login"]["t"], "text": "Can't log in: " + s["login"]["why"]}
            elif s.get("out") and s.get("tries", 0) >= 5 and now - s.get("lastTry", 0) < 900:
                text, kind = s.get("lastWhy") or ["", ""]
                out[name] = {"bot": name, "kind": "proxy" if kind == "proxy" else "stuck", "since": s["outT"],
                             "tries": s["tries"], "text": f"Can't get back in: {text}", "probably": s.get("lastProb") or ""}
        try:
            for r in self.M.detect_proxy_issues(cfg):
                if r["errored"] and r["name"] not in out:
                    out[r["name"]] = {"bot": r["name"], "kind": "proxy", "since": None,
                                      "text": "Proxy problem: " + _proxy_line(r["evidence"])}
        except ValueError as e:                                # a broken pattern in the settings
            print(f"[history] proxy check skipped: {e}")
        return sorted(out.values(), key=lambda p: p["bot"])

    # ---- what the manager does and what people do in it ----
    def event(self, key, title, message, bot, hist=None):
        """One of the manager's own alerts (see notify_event). hist = (type, text) or (type, text, bot) in the words of
        this page; without it the alert's own title, minus the emoji."""
        title = _EMOJI.sub("", title or "").strip()
        t, kind, sev = {"offline": ("trouble", "crash", "crit"), "online": ("trouble", "back", "ok"),
                        "job": ("trouble", "restart", "info"), "job_done": ("jobs", "done", "ok"),
                        "job_stopped": ("jobs", "stopped", "warn")}.get(key, ("trouble", "restart", "warn"))
        if hist:
            bot = hist[2] if len(hist) > 2 else bot
            if kind == "restart" and "rash" in hist[1]:        # says more than the plain "Crashed" from a moment ago
                with self.lock:
                    self.db.execute("DELETE FROM events WHERE bot=? AND kind='crash' AND t>?", (bot, time.time() - 120))
            self.add(hist[0], hist[0] if hist[0] != t else kind, sev if hist[0] == t else "info", hist[1], bot=bot or "")
        else:
            self.add(t, kind, sev, title + (f" ({message})" if message else ""), bot=bot or "")

    def person(self, who, bot, what, merge=False, sev="info", kind="did"):
        if merge:
            with self.lock:
                row = self.db.execute("SELECT id,n FROM events WHERE bot=? AND type='people' AND who=? AND text=? AND COALESCE(until,t)>? "
                                      "ORDER BY id DESC LIMIT 1", (bot, who, what, time.time() - MERGE_USE)).fetchone()
                if row:
                    self._set(row["id"], until=time.time(), n=row["n"] + 1)
                    self.db.commit()
                    return
        self.add("people", kind, sev, what, bot=bot, who=who, until=time.time() if merge else None, n=1 if merge else 0)


def span(sec):
    m = int(sec // 60)
    if m < 1:
        return f"{int(sec)} s"
    if m < 60:
        return f"{m} min"
    if m < 1440:
        return f"{m // 60} h {m % 60} min" if m % 60 else f"{m // 60} h"
    return f"{m // 1440} d {m % 1440 // 60} h"


def _proxy_line(line):
    line = re.sub(r"^\W*(\[[^\]]*\]\s*)*", "", re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line or "")).strip()
    text, kind = plain_reason(line)
    return text if kind == "proxy" else line[:160]


# ---- dashboard actions: POST path -> what the person did. Anything not listed isn't recorded. ----
_DID = {"start": "Started the bot", "stop": "Stopped the bot", "restart": "Restarted the bot", "delete": "Removed the bot from the manager",
        "rename": "Renamed the bot", "config": "Changed settings", "control/config": "Changed settings", "proxy": "Changed the proxy",
        "limits": "Changed the limits", "autostart": "Changed autostart", "crash_restart": "Changed the crash restart",
        "restart_timer": "Changed the restart timer", "viewer": "Switched the live viewer", "plugins/install": "Added a plugin"}
_CMD = {"connect": "Connected the bot", "disconnect": "Disconnected the bot", "shutdown": "Shut the bot down",
        "restart": "Restarted the bot", "update": "Updated the bot", "reconnect": "Reconnected the bot"}
_BOX = {"/api/start_all": "Started all bots", "/api/stop_all": "Stopped all bots", "/api/restart_all": "Restarted all bots",
        "/api/deploy": "Added a bot", "/api/instances/add": "Added a bot", "/api/adopt": "Added a running bot",
        "/api/proxies/bulk": "Changed proxies", "/api/proxies/webshare": "Changed proxies", "/api/settings": "Changed the manager's settings",
        "/api/selfupdate": "Updated the manager", "/api/restore": "Restored a backup", "/api/users": "Changed users",
        "/api/shares": "Changed share links", "/api/shares/revoke": "Removed a share link", "/api/shares/revoke_all": "Removed all share links",
        "/api/database/setup": "Set up the database", "/api/database/use": "Connected a database", "/api/database/forget": "Disconnected the database",
        "/api/database/on": "Switched the database on", "/api/database/off": "Switched the database off",
        "/api/database/login": "Changed the database login", "/api/database/bots": "Changed which bots record to the database",
        "/api/database/remove": "Deleted the database"}


def did(who, path, body):
    """Record a dashboard action that worked. Never keeps what was typed: a command or a setting can hold a password."""
    if H is None:
        return
    try:
        m = re.match(r"^/api/instances/([^/]+)/(.+)$", path)
        if not m:
            if path in _BOX:
                H.person(who, "", _BOX[path], merge=path in ("/api/settings", "/api/users"))
            return
        from urllib.parse import unquote
        bot, what = unquote(m.group(1)), m.group(2)
        if what in ("command", "control/command"):
            try:
                words = str(json.loads(body or b"{}").get("command") or "").split()
            except (ValueError, AttributeError):
                words = []
            if words:
                known = _CMD.get(words[0].lower().lstrip("./")) if len(words) == 1 else None
                H.person(who, bot, known or "Sent commands", merge=not known)
        elif what in _DID:
            if what == "rename":
                H.person(who, H.renamed.get(bot, bot), f"Renamed the bot, it was {bot}")
                return
            H.person(who, bot, _DID[what], merge="config" in what or what == "limits")
    except Exception as e:                                     # the record never breaks the action
        print(f"[history] {type(e).__name__}: {e}")


def start(M, cfg_path):
    global H
    H = History(M, cfg_path)
    H.start()
    return H


def handle(cfg, q):
    """GET /api/history: bot, type (comma list), from, to (epoch), offset, limit, now=1 for the problems too."""
    def one(k, d=""):
        return (q.get(k, [d])[0] or d).strip()

    def num(k):
        try:
            return float(one(k)) if one(k) else None
        except ValueError:
            return None
    r = H.query(bot=one("bot"), types=[t for t in one("type").split(",") if t in TYPES], start=num("from"), end=num("to"),
                offset=max(0, int(num("offset") or 0)), limit=min(500, max(1, int(num("limit") or 100))))
    r.update(now=time.time(), days=KEEP_DAYS, filling=H.filling)
    if one("now"):
        r["problems"] = H.problems(cfg)
    return r
