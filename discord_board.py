"""Discord status board for Aquarius Bot Manager.

The owner pastes a Discord bot token on the dashboard's Discord page, picks a server and a channel, and the manager
keeps ONE embed there that lists every bot: in game, in queue (by position), not connected, crashed, stopped. The
embed is edited in place every `interval` seconds (default 60; one edit a minute is far inside Discord's limits) and
re-posted if somebody deletes it. Several boards are allowed (e.g. one per Discord server, or one per group of bots).

Built from the Melon Men "Bot Herder" board (same groups, same look), but stdlib only: the board needs nothing but
Discord's REST API, so there is no gateway connection, no discord.py and nothing to pip-install. Because there is no
gateway connection Discord lists the bot as offline in the member list; that is expected.

Settings live in settings.discord_bot of instances.json (the token never leaves the manager: the page only sees
whether one is saved). Runtime state (message ids, last result per board, the bot's name) lives next to the config in
<instances.json>.discord.json. Python 3.8+ stdlib only.
"""
import datetime
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = (os.environ.get("ABM_DISCORD_API") or "https://discord.com/api/v10").rstrip("/")
# View Channel + Send Messages + Embed Links + Read Message History: all a board needs
INVITE_PERMS = 1024 | 2048 | 16384 | 65536
INTERVALS = (30, 60, 120, 300, 600)
MAX_BOARDS = 10
SCOPES = ("all", "linked", "pick")
GREEN, AMBER, RED, GREY = 0x3EC47F, 0xF0B04A, 0xEF6B6B, 0x80868F
_ID_RE = re.compile(r"^\d{15,22}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{20,}$")

_MGR = None              # the manager module (sys.modules of manager.py), set by start()
_CFG_PATH = None
_LOCK = threading.RLock()
_RUN = threading.Lock()  # one board run (or board move/removal) at a time: two at once would post twice
_WAKE = threading.Event()
_FORCE = set()           # board ids to update at once ("*" = all), set by the page's "Post now"
_THREAD = None
_FLEET_CACHE = {"t": 0.0, "data": None}
_CHAN_CACHE = {}         # guild id -> (time, [channels])


class DiscordError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---------------------------------------------------------------- Discord REST
def _ua():
    ver = getattr(_MGR, "__version__", "4") if _MGR else "4"
    return "DiscordBot (https://github.com/aquariusnetwork9/Aquarius-Bot-Manager, %s)" % ver


def _req(token, method, path, body=None, timeout=15):
    """One Discord API call. Waits out a 429 (twice at most, 10 s cap), raises DiscordError otherwise."""
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(3):
        req = urllib.request.Request(API + path, data=data, method=method, headers={
            "Authorization": "Bot " + token, "User-Agent": _ua(),
            "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read() or b"{}")
            except ValueError:
                err = {}
            if e.code == 429 and attempt < 2:
                time.sleep(min(10.0, float(err.get("retry_after") or 1.0)) + 0.25)
                continue
            raise DiscordError(e.code, int(err.get("code") or 0), err.get("message") or ("HTTP %d" % e.code))
        except (urllib.error.URLError, OSError) as e:
            raise DiscordError(0, 0, "cannot reach Discord: %s" % getattr(e, "reason", e))
    raise DiscordError(429, 0, "Discord rate limit")


def explain(e):
    """A DiscordError in words the owner can act on."""
    if e.status == 401:
        return "Discord rejected the token. Copy a fresh one from the Developer Portal (Bot → Reset Token)."
    if e.code == 10003:
        return "That channel no longer exists. Pick another channel."
    if e.code == 10004:
        return "The bot is not in that server any more. Invite it again."
    if e.code == 50001:
        return "The bot can't see that channel. Give it View Channel there (or invite it again)."
    if e.code == 50013:
        return "The bot is missing permissions in that channel: it needs View Channel, Send Messages and Embed Links."
    if e.status == 0:
        return e.message
    return "Discord said: %s (HTTP %d)" % (e.message, e.status)


def _avatar_url(me):
    if me.get("avatar"):
        return "https://cdn.discordapp.com/avatars/%s/%s.png?size=64" % (me["id"], me["avatar"])
    try:
        return "https://cdn.discordapp.com/embed/avatars/%d.png" % ((int(me["id"]) >> 22) % 6)
    except (KeyError, ValueError):
        return ""


def _guild_icon(g):
    return ("https://cdn.discordapp.com/icons/%s/%s.png?size=64" % (g["id"], g["icon"])) if g.get("icon") else ""


# ---------------------------------------------------------------- settings + state
def _fp(token):
    return hashlib.sha256(token.encode()).hexdigest()[:16] if token else ""


def settings_of(cfg):
    s = cfg["raw"].get("settings", {}).get("discord_bot")
    s = s if isinstance(s, dict) else {}
    boards = [b for b in (s.get("boards") or []) if isinstance(b, dict) and b.get("id")]
    return {"enabled": bool(s.get("enabled")), "token": s.get("token") or "",
            "interval": s.get("interval") if s.get("interval") in INTERVALS else 60, "boards": boards}


def _state_path():
    return (_CFG_PATH or "instances.json") + ".discord.json"


def load_state():
    try:
        with open(_state_path(), encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            st.setdefault("boards", {})
            return st
    except (OSError, ValueError):
        pass
    return {"boards": {}}


def save_state(st):
    text = json.dumps(st, indent=2)
    if _MGR is not None and hasattr(_MGR, "_atomic_write_text"):
        _MGR._atomic_write_text(_state_path(), text)
    else:
        with open(_state_path(), "w", encoding="utf-8") as f:
            f.write(text)


def clean_board(b):
    """Validate one board from the page. Raises ValueError with a message for the owner."""
    if not isinstance(b, dict):
        raise ValueError("bad board")
    bid = str(b.get("id") or "")
    if not re.match(r"^[a-z0-9]{4,16}$", bid):
        bid = secrets.token_hex(4)
    gid, cid = str(b.get("guild_id") or ""), str(b.get("channel_id") or "")
    if not _ID_RE.match(gid):
        raise ValueError("pick a Discord server for every board")
    if not _ID_RE.match(cid):
        raise ValueError("pick a channel for every board")
    scope = b.get("scope") if b.get("scope") in SCOPES else "all"
    picked = [str(n)[:64] for n in (b.get("picked") or []) if isinstance(n, str) and n.strip()][:500]
    if scope == "pick" and not picked:
        raise ValueError("tick at least one bot, or choose 'All bots'")
    title = (str(b.get("title") or "").strip() or "Bot status")[:200]
    return {"id": bid, "guild_id": gid, "channel_id": cid, "scope": scope, "picked": picked, "title": title,
            "guild_name": str(b.get("guild_name") or "")[:100], "channel_name": str(b.get("channel_name") or "")[:100],
            "show_account": b.get("show_account", True) is not False,
            "show_stopped": b.get("show_stopped", True) is not False}


# ---------------------------------------------------------------- fleet data
def collect(cfg, max_age=10.0):
    """Every bot of this ABM: this box (bot_api.fleet_status, the data Bot Herder's board uses) plus every connected
    box (its /api/instances). Returns (bots, unreachable box labels). Cached for max_age seconds."""
    now = time.time()
    with _LOCK:
        if _FLEET_CACHE["data"] is not None and now - _FLEET_CACHE["t"] < max_age:
            return _FLEET_CACHE["data"]
    import bot_api
    bots = []
    for r in bot_api.fleet_status(_MGR, cfg):
        r = dict(r)
        r["box"] = None
        bots.append(r)
    down = []
    try:
        nodes = _MGR.load_nodes()["nodes"]
    except Exception:
        nodes = []
    for n in nodes:
        label = n.get("label") or n.get("name") or "box"
        try:
            inst = _MGR.node_request(n, "GET", "/api/instances", timeout=8).get("instances", [])
        except Exception:
            down.append(label)
            continue
        for i in inst:
            c = i.get("conn") if isinstance(i.get("conn"), dict) else {}
            bots.append({"name": i.get("name") or "?", "status": i.get("status") or "unknown",
                         "state": c.get("state") or "offline", "queue": c.get("queue"),
                         "prio": bool(i.get("mc_prio")), "account": i.get("mc_user"), "box": label,
                         "discord_channel": ""})
    data = (bots, down)
    with _LOCK:
        _FLEET_CACHE.update(t=time.time(), data=data)
    return data


def guild_channels(token, gid, max_age=600):
    """Text + announcement channels of a server, sorted like Discord shows them, with their category name."""
    now = time.time()
    hit = _CHAN_CACHE.get(gid)
    if hit and now - hit[0] < max_age:
        return hit[1]
    raw = _req(token, "GET", "/guilds/%s/channels" % gid)
    cats = {c["id"]: c for c in raw if c.get("type") == 4}
    out = []
    for c in raw:
        if c.get("type") not in (0, 5):
            continue
        cat = cats.get(c.get("parent_id") or "")
        out.append({"id": c["id"], "name": c.get("name") or "?", "category": cat.get("name") if cat else "",
                    "_sort": ((cat or {}).get("position", -1), c.get("position", 0))})
    out.sort(key=lambda c: c.pop("_sort"))
    _CHAN_CACHE[gid] = (now, out)
    return out


def pick_bots(bots, board, chan_ids):
    if board["scope"] == "pick":
        want = set(board["picked"])
        return [b for b in bots if b["name"] in want]
    if board["scope"] == "linked":
        return [b for b in bots if b.get("discord_channel") and b["discord_channel"] in chan_ids]
    return list(bots)


# ---------------------------------------------------------------- rendering
def render(bots, board, now, chan_ids=(), down=()):
    """The board embed (a dict for Discord's API): in game, in queue by position, not connected, crashed, stopped."""
    multi = any(b.get("box") for b in bots)

    def key(b):
        return ((b.get("account") if board.get("show_account", True) else None) or b["name"]).lower()

    def who(b):
        ch = b.get("discord_channel")
        if ch:                                        # like Bot Herder: always link the bot's own channel.
            head = "<#%s>" % ch                       # Discord shows it as a clickable name (other servers: only to members)
        else:
            head = "`%s`" % b["name"]
        acct = (" · **%s**" % b["account"]) if (board.get("show_account", True) and b.get("account")) else ""
        box = (" · %s" % b["box"]) if (multi and b.get("box")) else ""
        return "%s%s%s%s" % (head, acct, " ⭐" if b.get("prio") else "", box)

    running = [b for b in bots if b.get("status") == "running"]
    ingame = sorted([b for b in running if b.get("state") == "online"], key=key)
    queue = sorted([b for b in running if b.get("state") == "in-queue"],
                   key=lambda b: (b.get("queue") is None, b.get("queue") or 0, key(b)))
    off = sorted([b for b in running if b.get("state") not in ("online", "in-queue")], key=key)
    crashed = sorted([b for b in bots if b.get("status") == "crashed"], key=key)
    stopped = sorted([b for b in bots if b.get("status") not in ("running", "crashed")], key=key)

    counts = []
    for icon, n, word in (("🟢", ingame, "in game"), ("🟡", queue, "in queue"), ("🔴", off, "not connected"),
                          ("💥", crashed, "crashed"), ("⚫", stopped, "stopped")):
        if n and (word != "stopped" or board.get("show_stopped", True)):
            counts.append("%s %d %s" % (icon, len(n), word))
    sections = []
    if ingame:
        sections.append(("**🟢 In game (%d)**" % len(ingame), [who(b) for b in ingame]))
    if queue:
        sections.append(("**🟡 In queue (%d)**" % len(queue),
                         [("`#%d` " % b["queue"] if b.get("queue") else "") + who(b) for b in queue]))
    if off:
        sections.append(("**🔴 Not connected (%d)**" % len(off),
                         [who(b) + (" · _%s_" % b["state"] if b.get("state") not in (None, "offline") else "")
                          for b in off]))
    if crashed:
        sections.append(("**💥 Crashed (%d)**" % len(crashed), [who(b) for b in crashed]))
    if stopped and board.get("show_stopped", True):
        sections.append(("**⚫ Stopped (%d)**" % len(stopped), [who(b) for b in stopped]))

    tail = []
    if down:
        tail.append("⚠ Can't reach: %s" % ", ".join(down))
    tail.append("Updated <t:%d:R>" % int(now))
    head = (" · ".join(counts) + "\n") if counts else ""
    if not bots:
        head = "No bots on this board yet.\n" if board["scope"] != "linked" else \
            "No bots here yet. A bot shows up once its own Discord channel is in this server.\n"
    # fit Discord's 4096-char description: drop lines from the end and say how many were left out
    budget = 4000 - len(head) - sum(len(t) + 1 for t in tail)
    out, left = [], 0
    for title, lines in sections:
        block = ("\n" if out else "") + title
        if len("\n".join(out)) + len(block) + 1 > budget:
            left += len(lines)
            continue
        out.append(block)
        for ln in lines:
            if len("\n".join(out)) + len(ln) + 1 > budget - 30:
                left += 1
                continue
            out.append(ln)
    if left:
        out.append("…and %d more" % left)
    desc = head + ("\n" if head and out else "") + "\n".join(out) + "\n\n" + "\n".join(tail)
    if not running:
        color = GREY
    elif off or crashed:
        color = AMBER if (ingame or queue) else RED
    else:
        color = GREEN
    return {"title": board.get("title") or "Bot status", "description": desc[:4096], "color": color,
            "footer": {"text": "Aquarius Bot Manager"},
            "timestamp": datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat()}


# ---------------------------------------------------------------- posting
def put_board(token, board, embed, bst):
    """Edit the board's message, or post it if there is none (or it was deleted / the channel changed)."""
    body = {"content": "", "embeds": [embed], "allowed_mentions": {"parse": []}}
    mid = bst.get("message_id") if bst.get("channel_id") == board["channel_id"] else None
    if mid:
        try:
            _req(token, "PATCH", "/channels/%s/messages/%s" % (board["channel_id"], mid), body)
            return mid
        except DiscordError as e:
            if e.code != 10008 and e.status != 404:     # anything but "message deleted" is a real failure
                raise
    msg = _req(token, "POST", "/channels/%s/messages" % board["channel_id"], body)
    bst["message_id"], bst["channel_id"] = msg["id"], board["channel_id"]
    return msg["id"]


def delete_message(token, channel_id, message_id):
    try:
        _req(token, "DELETE", "/channels/%s/messages/%s" % (channel_id, message_id), timeout=10)
        return True
    except DiscordError:
        return False


def run_boards(cfg, only=None):
    """Update every board (or the ids in `only`) once. Records the result per board in the state file."""
    with _RUN:
        return _run_boards(cfg, only)


def _run_boards(cfg, only):
    s = settings_of(cfg)
    st = load_state()
    token = s["token"]
    if not token:
        return st
    if st.get("token_error") and st.get("token_fp") == _fp(token):
        return st                                     # don't hammer Discord with a token it already refused
    boards = [b for b in s["boards"] if only is None or b["id"] in only]
    if not boards:
        return st
    bots, down = collect(cfg)
    now = time.time()
    for b in boards:
        bst = st["boards"].setdefault(b["id"], {})
        bst["last_try"] = now
        try:
            chan_ids = set()
            if b["scope"] == "linked" or any(x.get("discord_channel") for x in bots):
                try:
                    chan_ids = {c["id"] for c in guild_channels(token, b["guild_id"])}
                except DiscordError as e:
                    if b["scope"] == "linked":
                        raise
            shown = pick_bots(bots, b, chan_ids)
            mid = put_board(token, b, render(shown, b, now, chan_ids, down), bst)
            bst.update(message_id=mid, channel_id=b["channel_id"], guild_id=b["guild_id"], last_ok=now,
                       last_error="", bots=len(shown))
        except DiscordError as e:
            bst["last_error"] = explain(e)
            if e.status == 401:
                st["token_error"], st["token_fp"] = explain(e), _fp(token)
                break
        except Exception as e:                          # never let one board kill the loop
            bst["last_error"] = "%s: %s" % (type(e).__name__, e)
    st["last_run"] = now
    with _LOCK:
        cur = load_state()                              # keep fields the page wrote meanwhile (me, token_fp)
        cur["boards"] = st["boards"]
        for k in ("last_run", "token_error", "token_fp"):
            if k in st:
                cur[k] = st[k]
        save_state(cur)
    return cur


# ---------------------------------------------------------------- background loop
def _loop():
    next_due = time.time() + 15                          # let the manager finish starting first
    while True:
        _WAKE.wait(timeout=max(1.0, min(30.0, next_due - time.time())))
        _WAKE.clear()
        with _LOCK:
            forced = set(_FORCE)
            _FORCE.clear()
        due = time.time() >= next_due
        if not forced and not due:
            continue
        try:
            cfg = _MGR.load_config(_CFG_PATH)
            s = settings_of(cfg)
            if due:
                next_due = time.time() + s["interval"]
            if s["enabled"] and s["token"] and s["boards"]:
                run_boards(cfg, None if (due or "*" in forced) else forced)
        except Exception as e:
            print("[discord] board loop error: %s: %s" % (type(e).__name__, e))
            next_due = time.time() + 60


def start(mgr, cfg_path):
    """Called once by `manager.py serve`. The thread idles (one config read per interval) while the board is off."""
    global _MGR, _CFG_PATH, _THREAD
    _MGR, _CFG_PATH = mgr, cfg_path
    if _THREAD is None:
        _THREAD = threading.Thread(target=_loop, name="discord-board", daemon=True)
        _THREAD.start()


def bind(mgr, cfg_path):
    """Point the module at a manager + config without starting the loop (API calls from other commands, tests)."""
    global _MGR, _CFG_PATH
    _MGR, _CFG_PATH = mgr, cfg_path


def poke(ids=None):
    with _LOCK:
        _FORCE.update(ids or ["*"])
    _WAKE.set()


# ---------------------------------------------------------------- dashboard API (owner only; manager.py gates it)
def view(cfg):
    s = settings_of(cfg)
    st = load_state()
    me = st.get("me") if st.get("token_fp") == _fp(s["token"]) else None
    boards = []
    for b in s["boards"]:
        bst = st["boards"].get(b["id"], {})
        url = ""
        if bst.get("message_id") and bst.get("channel_id") == b["channel_id"]:
            url = "https://discord.com/channels/%s/%s/%s" % (b["guild_id"], b["channel_id"], bst["message_id"])
        boards.append(dict(b, state={"last_ok": bst.get("last_ok"), "last_try": bst.get("last_try"),
                                     "last_error": bst.get("last_error") or "", "bots": bst.get("bots"),
                                     "message_url": url}))
    app_id = (me or {}).get("app_id") or (me or {}).get("id")
    return {"enabled": s["enabled"], "interval": s["interval"], "intervals": list(INTERVALS),
            "token_set": bool(s["token"]), "token_error": st.get("token_error") if st.get("token_fp") == _fp(s["token"]) else "",
            "me": me, "boards": boards, "last_run": st.get("last_run"), "max_boards": MAX_BOARDS,
            "running": _THREAD is not None and _THREAD.is_alive(),
            "invite_url": ("https://discord.com/oauth2/authorize?client_id=%s&scope=bot&permissions=%d"
                           % (app_id, INVITE_PERMS)) if app_id else ""}


def _whoami(token):
    me = _req(token, "GET", "/users/@me")
    if not me.get("bot"):
        raise DiscordError(400, 0, "that token belongs to a user account, not a bot")
    out = {"id": me["id"], "username": me.get("username") or "?",
           "name": me.get("global_name") or me.get("username") or "?", "avatar_url": _avatar_url(me)}
    try:
        app = _req(token, "GET", "/oauth2/applications/@me")
        out["app_id"] = app.get("id") or me["id"]
        out["app_name"] = app.get("name") or ""
        out["public"] = bool(app.get("bot_public"))
    except DiscordError:
        out["app_id"] = me["id"]
    return out


def set_token(cfg, token):
    token = (token or "").strip()
    if token.lower().startswith("bot "):
        token = token[4:].strip()
    if not _TOKEN_RE.match(token):
        raise ValueError("that doesn't look like a bot token (three parts separated by dots)")
    try:
        me = _whoami(token)
    except DiscordError as e:
        raise ValueError(explain(e))
    s = cfg["raw"].setdefault("settings", {})
    cur = s.get("discord_bot") if isinstance(s.get("discord_bot"), dict) else {}
    cur["token"] = token
    s["discord_bot"] = cur
    _MGR.save_config(cfg)
    with _LOCK:
        st = load_state()
        st.update(me=me, token_fp=_fp(token), token_error="")
        save_state(st)
    _CHAN_CACHE.clear()
    return me


def clear_token(cfg):
    s = cfg["raw"].setdefault("settings", {})
    cur = s.get("discord_bot") if isinstance(s.get("discord_bot"), dict) else {}
    cur["token"] = ""
    cur["enabled"] = False
    s["discord_bot"] = cur
    _MGR.save_config(cfg)
    with _LOCK:
        st = load_state()
        st.update(me=None, token_fp="", token_error="")
        save_state(st)
    _CHAN_CACHE.clear()


def save(cfg, body):
    s = cfg["raw"].setdefault("settings", {})
    cur = s.get("discord_bot") if isinstance(s.get("discord_bot"), dict) else {}
    if "boards" in body:
        raw = body.get("boards")
        if not isinstance(raw, list):
            raise ValueError("bad boards")
        if len(raw) > MAX_BOARDS:
            raise ValueError("at most %d boards" % MAX_BOARDS)
        cur["boards"] = [clean_board(b) for b in raw]
    if "interval" in body:
        try:
            iv = int(body.get("interval"))
        except (TypeError, ValueError):
            iv = 0
        if iv not in INTERVALS:
            raise ValueError("interval must be one of %s seconds" % ", ".join(str(i) for i in INTERVALS))
        cur["interval"] = iv
    if "enabled" in body:
        if body.get("enabled") and not cur.get("token"):
            raise ValueError("save a bot token first")
        cur["enabled"] = bool(body.get("enabled"))
    s["discord_bot"] = cur
    _MGR.save_config(cfg)
    # a board that moved to another channel (or was removed): take its old message down
    token = cur.get("token") or ""
    newb = {b["id"]: b for b in cur.get("boards") or []}
    with _RUN, _LOCK:
        st = load_state()
        for bid, bst in list(st["boards"].items()):
            nb = newb.get(bid)
            if nb and bst.get("channel_id") in (None, nb["channel_id"]):
                continue
            if token and bst.get("message_id") and bst.get("channel_id"):
                delete_message(token, bst["channel_id"], bst["message_id"])
            if nb:
                bst.pop("message_id", None)
                bst.pop("channel_id", None)
            else:
                st["boards"].pop(bid, None)
        save_state(st)
    if cur.get("enabled"):
        poke()
    return view(cfg)


def guilds(cfg):
    token = settings_of(cfg)["token"]
    if not token:
        raise ValueError("save a bot token first")
    try:
        gs = _req(token, "GET", "/users/@me/guilds")
    except DiscordError as e:
        raise ValueError(explain(e))
    return [{"id": g["id"], "name": g.get("name") or "?", "icon_url": _guild_icon(g)} for g in gs]


def channels(cfg, gid):
    token = settings_of(cfg)["token"]
    if not token:
        raise ValueError("save a bot token first")
    if not _ID_RE.match(gid or ""):
        raise ValueError("bad server id")
    try:
        return guild_channels(token, gid, max_age=20)
    except DiscordError as e:
        raise ValueError(explain(e))


def preview(cfg, board):
    """The embed a board would show right now (unsaved edits included) + the channel names for <#id> mentions."""
    b = clean_board(board)
    token = settings_of(cfg)["token"]
    bots, down = collect(cfg)
    chans = []
    if token:
        try:
            chans = guild_channels(token, b["guild_id"])
        except DiscordError:
            chans = []
    chan_ids = {c["id"] for c in chans}
    shown = pick_bots(bots, b, chan_ids)
    return {"embed": render(shown, b, time.time(), chan_ids, down),
            "channel_names": {c["id"]: c["name"] for c in chans}, "bots": len(shown),
            "all_bots": sorted({x["name"] for x in bots})}


def all_bot_names(cfg):
    bots, _ = collect(cfg)
    return [{"name": b["name"], "account": b.get("account"), "box": b.get("box"),
             "linked": bool(b.get("discord_channel"))} for b in sorted(bots, key=lambda b: b["name"].lower())]


def handle(handler, cfg, method, path, q, body):
    """Serve /api/discord*. Returns (payload, http status)."""
    try:
        if method == "GET" and path == "/api/discord":
            return view(cfg), 200
        if method == "GET" and path == "/api/discord/guilds":
            return {"guilds": guilds(cfg)}, 200
        if method == "GET" and path == "/api/discord/channels":
            return {"channels": channels(cfg, (q.get("guild") or [""])[0])}, 200
        if method == "GET" and path == "/api/discord/bots":
            return {"bots": all_bot_names(cfg)}, 200
        if method == "POST" and path == "/api/discord/token":
            me = set_token(cfg, body.get("token"))
            return dict(view(cfg), ok=True, me=me), 200
        if method == "POST" and path == "/api/discord/token/clear":
            clear_token(cfg)
            return dict(view(cfg), ok=True), 200
        if method == "POST" and path == "/api/discord/save":
            return dict(save(cfg, body), ok=True), 200
        if method == "POST" and path == "/api/discord/preview":
            return preview(cfg, body.get("board") or {}), 200
        if method == "POST" and path == "/api/discord/refresh":
            s = settings_of(cfg)
            if not s["token"]:
                raise ValueError("save a bot token first")
            ids = [body["board"]] if body.get("board") else None
            # run it now (in this request) so the page can show the result straight away
            with _LOCK:
                _FLEET_CACHE["t"] = 0.0
            st = run_boards(cfg, set(ids) if ids else None)
            return dict(view(cfg), ok=True, last_run=st.get("last_run")), 200
        return {"error": "not found"}, 404
    except ValueError as e:
        return {"error": str(e)}, 400
