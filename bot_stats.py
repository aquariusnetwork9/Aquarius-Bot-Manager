"""2b2t stats page (sidebar → 2b2t Stats): player lookup, chat search, deaths, queue and player counts, read from the
database the bots record into (bot_database.py). Read-only."""
import re
import threading
import time

import bot_database as D

SPANS = {   # what the page can ask for: (how far back, average over, the same in seconds)
    "6h": ("6 hours", "5 minutes", 300), "24h": ("24 hours", "15 minutes", 900), "7d": ("7 days", "2 hours", 7200),
    "30d": ("30 days", "6 hours", 21600), "1y": ("365 days", "1 day", 86400), "all": ("100 years", "7 days", 604800),
}
NAME = re.compile(r"^[A-Za-z0-9_]{1,16}$")
FRESH = 900                 # the list of who is online is only true while a bot keeps it up to date

_IDLE, _LOCK = [], threading.Lock()
_CACHE = {}


class _Db:
    """A connection from the small pool. One that failed is closed, not reused."""

    def __init__(self, t):
        self.key = (t["host"], t["port"], t["user"], t["password"])

    def __enter__(self):
        with _LOCK:
            now = time.time()
            for c in [c for c in _IDLE if c[0] != self.key or now - c[2] > 60]:
                _IDLE.remove(c)
                c[1].close()
            self.db = _IDLE.pop()[1] if _IDLE else None
        try:
            if self.db:
                self.db.query("SELECT 1")
        except (OSError, D.PgError):            # the database was restarted meanwhile
            self.db.close()
            self.db = None
        if self.db is None:
            self.db = D.Pg(*self.key, timeout=25)
            self.db.query("SET default_transaction_read_only = on; SET statement_timeout = '20s'")
        return self.db

    def __exit__(self, kind, e, tb):
        with _LOCK:
            if (kind is None or isinstance(e, ValueError)) and len(_IDLE) < 3:
                _IDLE.append((self.key, self.db, time.time()))
                return
        self.db.close()


def _t(col, name="t"):
    return f"extract(epoch FROM {col}) AS {name}"


def _like(text):
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _resolve(db, name):
    """A player name in any case -> (uuid, name) of the account that used it last."""
    if not NAME.match(name or ""):
        raise ValueError("A Minecraft name has up to 16 letters, digits or _.")
    for table, who, when in (("connections", "player", "time"), ("playtime", "player", "end_time"), ("chats", "player", "time"),
                             ("deaths", "victim_player", "time"), ("deaths", "killer_player", "time")):
        # MATERIALIZED: find the name first. Otherwise a name that does not exist is looked for through all of time.
        r = db.query(f"WITH m AS MATERIALIZED (SELECT {who}_uuid AS uuid, {who}_name AS name, {when} AS t FROM {table} "
                     f"WHERE lower({who}_name) = lower($1) AND {who}_uuid IS NOT NULL) SELECT uuid, name FROM m ORDER BY t DESC LIMIT 1", name)
        if r:
            return r[0]["uuid"], r[0]["name"]
    return None, None


def suggest(db, q):
    if not re.match(r"^[A-Za-z0-9_]{3,16}$", q or ""):
        return {"names": []}
    rows = db.query("SELECT player_name AS name, max(time) AS t FROM connections WHERE lower(player_name) LIKE lower($1) "
                    "GROUP BY 1 ORDER BY 2 DESC LIMIT 8", q.replace("_", "\\_") + "%")
    return {"names": [r["name"] for r in rows]}


def player(db, name):
    u, name = _resolve(db, name)
    if not u:
        return {"found": False}
    one = lambda sql: db.query(sql, u)[0]
    seen = one(f"SELECT {_t('min(time)', 'first')}, {_t('max(time)', 'last')}, count(*) FILTER (WHERE connection = 'JOIN') AS n "
               "FROM connections WHERE player_uuid = $1")
    play = one(f"SELECT coalesce(sum(playtime_seconds), 0)::bigint AS seconds, {_t('min(start_time)', 'first')}, "
               f"{_t('max(end_time)', 'last')} FROM playtime WHERE player_uuid = $1")
    on = db.query(f"SELECT {_t('time')} FROM tablist WHERE player_uuid = $1 AND time > now() - interval '{FRESH} seconds' LIMIT 1", u)
    last = db.query(f"SELECT connection, {_t('time')} FROM connections WHERE player_uuid = $1 ORDER BY time DESC LIMIT 1", u)
    chats = db.query(f"SELECT {_t('time')}, chat FROM chats WHERE player_uuid = $1 ORDER BY time DESC LIMIT 15", u)
    firsts = [x["first"] for x in (seen, play) if x["first"]]
    lasts = [x["last"] for x in (seen, play) if x["last"]] + [c["t"] for c in chats[:1]]
    return {
        "found": True, "name": name, "uuid": u, "online": bool(on),
        "since": last[0]["t"] if on and last and last[0]["connection"] == "JOIN" else None,
        "first": min(firsts) if firsts else None, "last": max(lasts) if lasts else None,
        "playtime": play["seconds"], "visits": seen["n"],
        "kills": one("SELECT count(*) AS n FROM deaths WHERE killer_player_uuid = $1")["n"],
        "deaths": one("SELECT count(*) AS n FROM deaths WHERE victim_player_uuid = $1")["n"],
        "chats": one("SELECT count(*) AS n FROM chats WHERE player_uuid = $1")["n"],
        "names": db.query(f"SELECT player_name AS name, {_t('min(time)', 'first')}, {_t('max(time)', 'last')} FROM connections "
                          "WHERE player_uuid = $1 GROUP BY 1 ORDER BY max(time) DESC LIMIT 10", u),
        "weapons": db.query("SELECT weapon_name AS name, count(*) AS n FROM deaths WHERE killer_player_uuid = $1 AND weapon_name <> '' "
                            "GROUP BY 1 ORDER BY 2 DESC LIMIT 3", u),
        "recent_chats": chats,
        "recent_deaths": deaths(db, uuid=u, limit=15)["rows"],
    }


def _page(rows, limit):
    return {"rows": rows[:limit], "more": len(rows) > limit}


def deaths(db, before=None, name="", uuid=None, limit=50):
    if name:
        uuid, _ = _resolve(db, name)
        if not uuid:
            return {"rows": [], "more": False}
    sql = (f"SELECT {_t('time')}, death_message AS text, victim_player_name AS victim, killer_player_name AS killer FROM deaths "
           "WHERE time < coalesce(to_timestamp($1::float8), 'infinity') AND {} ORDER BY time DESC LIMIT " + str(limit + 1))
    if not uuid:
        return _page(db.query(sql.format("true"), before), limit)
    rows = db.query(sql.format("victim_player_uuid = $2"), before, uuid) + db.query(
        sql.format("killer_player_uuid = $2 AND victim_player_uuid IS DISTINCT FROM $2"), before, uuid)
    return _page(sorted(rows, key=lambda r: -r["t"]), limit)


def chat(db, text="", name="", before=None, limit=100):
    where, args = ["time < coalesce(to_timestamp($1::float8), 'infinity')"], [before]
    text = (text or "").strip()
    if text:
        if len(text) < 3:
            raise ValueError("Search for at least 3 characters.")
        args.append(_like(text[:100]))
        where.append(f"chat ILIKE ${len(args)}")
    if name:
        u, _ = _resolve(db, name)
        if not u:
            return {"rows": [], "more": False}
        args.append(u)
        where.append(f"player_uuid = ${len(args)}")
    return _page(db.query(f"SELECT {_t('time')}, player_name AS name, chat FROM chats WHERE {' AND '.join(where)} "
                          f"ORDER BY time DESC LIMIT {limit + 1}", *args), limit)


def online(db):
    s = db.one(f"SELECT {_t('max(time)')} FROM tablist")
    rows = db.query("SELECT DISTINCT player_name AS name FROM tablist ORDER BY 1") if s and time.time() - s < FRESH else []
    return {"t": s, "names": sorted((r["name"] for r in rows), key=str.lower)}


def _top(db, table, who, when, what, since):
    return db.query(f"WITH x AS MATERIALIZED (SELECT {who}_uuid AS u, {what} AS n FROM {table} WHERE {who}_uuid IS NOT NULL AND {since} "
                    f"GROUP BY 1 ORDER BY 2 DESC LIMIT 10) SELECT (SELECT {who}_name FROM {table} WHERE {who}_uuid = x.u "
                    f"ORDER BY {when} DESC LIMIT 1) AS name, n FROM x ORDER BY n DESC")


def overview(db, span):
    back, step, secs = SPANS[span]
    binned = f"extract(epoch FROM date_bin(interval '{step}', time, timestamptz '2000-01-01'))::bigint AS t"
    since = f"time > now() - interval '{back}'"
    last = lambda cols, table: (db.query(f"SELECT {_t('time')}, {cols} FROM {table} WHERE {cols.split(',')[0]} IS NOT NULL ORDER BY time DESC LIMIT 1") or [None])[0]
    return {
        "step": secs, "queue": last("regular, prio", "queuelength"), "players": last("count", "playercount"),
        "queue_points": [[r["t"], r["a"], r["b"]] for r in db.query(
            f"SELECT {binned}, round(avg(regular))::int AS a, round(avg(prio))::int AS b FROM queuelength "
            f"WHERE {since} AND regular IS NOT NULL AND prio IS NOT NULL GROUP BY 1 ORDER BY 1")],
        "player_points": [[r["t"], r["a"]] for r in db.query(
            f"SELECT {binned}, round(avg(count))::int AS a FROM playercount WHERE {since} AND count IS NOT NULL GROUP BY 1 ORDER BY 1")],
        "killers": _top(db, "deaths", "killer_player", "time", "count(*)", since),
        "playtime": _top(db, "playtime", "player", "end_time", "sum(playtime_seconds)::bigint", "end_" + since),
        "waits": db.query(f"SELECT player_name AS name, prio, initial_queue_len AS pos, {_t('start_queue_time', 'a')}, {_t('end_queue_time', 'b')} "
                          "FROM queuewait WHERE player_name IS NOT NULL ORDER BY end_queue_time DESC LIMIT 10"),
        "restarts": [r["t"] for r in db.query(f"SELECT {_t('time')} FROM restarts ORDER BY time DESC LIMIT 5")],
    }


def handle(cfg, what, q):
    """GET /api/stats/<what>, admins only (checked by the caller). Returns (answer, http code)."""
    s = D.settings_of(cfg)
    t = D.target(s)
    if not t or (s["use"] == "own" and not s["own"].get("on")):
        return {"off": True, "found": bool(D.found_in_bots(cfg, None))}, 200
    arg = lambda k: (q.get(k) or [""])[0].strip()
    try:
        before = float(arg("before")) if arg("before") else None
        if what == "overview":
            span = arg("span") if arg("span") in SPANS else "24h"
            key = (t["host"], t["port"], span)
            old = _CACHE.get(key)
            if old and time.time() - old[0] < (60 if SPANS[span][2] < 86400 else 600):
                return old[1], 200
            with _Db(t) as db:
                v = overview(db, span)
            _CACHE[key] = (time.time(), v)
            return v, 200
        with _Db(t) as db:
            if what == "player":
                return player(db, arg("name")), 200
            if what == "suggest":
                return suggest(db, arg("q")), 200
            if what == "chat":
                return chat(db, arg("q"), arg("name"), before), 200
            if what == "deaths":
                return deaths(db, before, arg("name")), 200
            if what == "online":
                return online(db), 200
    except ValueError as e:
        return {"error": str(e)}, 400
    except (OSError, D.PgError) as e:
        slow = getattr(e, "code", "") == "57014"
        return {"error": "That took too long. Try a longer word or a shorter time." if slow else D.say_why(e)}, 400
    return {"error": "not found"}, 404
