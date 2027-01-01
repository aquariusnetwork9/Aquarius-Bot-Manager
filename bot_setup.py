"""Getting a bot up and running without typing: a ZenithProxy install that asks nothing, the live view plugin for it,
what a bot's console is waiting for (a setup question, a Microsoft sign-in), and saving settings so the bot keeps them.

Nothing here knows about the web server; manager.py passes itself in as `mgr` where a bot has to be reached."""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ZENITH = "rfresh2/ZenithProxy"
BRIDGE = "aquariusnetwork9/zenith-abm-bridge"
DEFAULT_MC = "1.21.4"                         # what 2b2t runs
_TAG_RE = re.compile(r"^\d+\.\d+\.\d+\+(java|linux)\.(\d+\.\d+(?:\.\d+)?)$")
_MC_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?$")
_LOCK = threading.Lock()
_CACHE = {}                                   # url -> (time, releases)


def _releases(api, repo, n):
    """A repo's releases, newest first. Kept for an hour: GitHub only allows 60 calls an hour without a login."""
    url = f"{api}/repos/{repo}/releases?per_page={n}"
    with _LOCK:
        hit = _CACHE.get(url)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": "aquarius-bot-manager", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        rels = json.loads(r.read().decode())
    with _LOCK:
        _CACHE[url] = (time.time(), rels)
    return rels


# ---- a ZenithProxy install that asks nothing ----

def zenith_versions(api):
    """{"java": [...], "linux": [...], "view": [...], "sure"}: the Minecraft versions ZenithProxy is published for, the
    default first, and those the live view plugin covers. Only the default, and sure False, when GitHub doesn't answer."""
    out = {"java": [], "linux": [], "view": [], "sure": True}
    try:
        for rel in _releases(api, ZENITH, 60):
            m = _TAG_RE.match(rel.get("tag_name") or "")      # pre-releases end in .pre and don't match
            if m and m.group(2) not in out[m.group(1)]:
                out[m.group(1)].append(m.group(2))
    except (OSError, ValueError, AttributeError):
        out["sure"] = False
    for k in ("java", "linux"):
        vs = set(out[k]) | {DEFAULT_MC}
        out[k] = [DEFAULT_MC] + sorted(vs - {DEFAULT_MC}, key=lambda v: [int(x) for x in v.split(".")], reverse=True)
    try:
        out["view"] = sorted(_bridge_versions(api))
    except (OSError, ValueError, AttributeError):
        pass
    return out


# what ZenithProxy's launcher asks of a server before it runs the native build; short of that it stops at a question
_NATIVE_FLAGS = ("avx", "avx2", "bmi1", "bmi2", "fma", "sse4_1", "sse4_2", "ssse3")


def native_problem(cpuinfo="/proc/cpuinfo", glibc=None):
    """Why this Linux server can't run ZenithProxy's native build, or ""."""
    try:
        with open(cpuinfo, encoding="utf-8", errors="replace") as f:
            flags = next((l.split(":", 1)[1].split() for l in f if l.startswith("flags")), [])
    except OSError:
        flags = []
    missing = [x for x in _NATIVE_FLAGS if x not in flags]
    if missing:
        return f"this server's processor can't run the native build (it lacks {missing[0].upper()})"
    try:
        have = glibc or os.confstr("CS_GNU_LIBC_VERSION").split()[-1]
        if tuple(int(x) for x in have.split(".")[:2]) < (2, 35):
            return f"this server's Linux is too old for the native build (glibc {have}, it needs 2.35)"
    except (AttributeError, ValueError, OSError, IndexError):
        return "this server's Linux can't run the native build (it needs glibc 2.35)"
    return ""


def seed_zenith_launcher(directory, mc=None, native=False):
    """Write launch_config.json for a new ZenithProxy bot. Its launcher asks its setup questions only when this file is
    missing; version 0.0.0 makes it download the newest build on the first start. Returns the release channel."""
    mc = (mc or DEFAULT_MC).strip()
    if not _MC_RE.match(mc):
        raise ValueError(f"not a Minecraft version: {mc}")
    path = os.path.join(directory, "launch_config.json")
    channel = f"{'linux' if native else 'java'}.{mc}"
    if os.path.isfile(path):                                  # an existing bot folder keeps its own choice
        return None
    _write_json(path, {"auto_update": True, "auto_update_launcher": True, "release_channel": channel, "version": "0.0.0",
                       "local_version": "0.0.0", "repo_owner": "rfresh2", "repo_name": "ZenithProxy"})
    return channel


def seed_no_browser(directory):
    """The dashboard shows the Microsoft sign-in link, so the bot needn't open a browser on the machine it runs on."""
    path = os.path.join(directory, "config.json")
    data = _read_json(path) or {}
    data.setdefault("authentication", {}).setdefault("openBrowserOnLogin", False)
    _write_json(path, data)


# ---- live view for ZenithProxy (the zenith-abm-bridge plugin) ----

def _bridge_versions(api):
    """The Minecraft versions the newest plugin release covers."""
    for rel in _releases(api, BRIDGE, 10):
        vs = [re.match(r"^ZenithABMBridge-.+\+(\d+\.\d+(?:\.\d+)?)\.jar$", a.get("name") or "") for a in rel.get("assets") or []]
        if any(vs) and not rel.get("draft") and not rel.get("prerelease"):
            return [m.group(1) for m in vs if m]
    return []


def bridge_config(directory):
    return _read_json(os.path.join(directory, "plugins", "config", "abm-bridge.json"))


def set_bridge(directory, on, port=None, control=True):
    """Switch the plugin on or off in its own config file. The bot must not be running (it writes the file on exit)."""
    path = os.path.join(directory, "plugins", "config", "abm-bridge.json")
    data = _read_json(path) or {}
    data["enabled"] = bool(on)
    if on:
        data.update(bindHost="127.0.0.1", port=int(port), control=bool(control))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write_json(path, data)


def fetch_bridge(mc):
    """(file name, bytes) of the live view plugin for a Minecraft version. Straight from the release page: the GitHub API
    allows 60 calls an hour per address. ValueError with a plain reason when it can't be had."""
    ua = {"User-Agent": "aquarius-bot-manager"}
    try:
        with urllib.request.urlopen(urllib.request.Request(f"https://github.com/{BRIDGE}/releases/latest", headers=ua), timeout=20) as r:
            tag = r.geturl().rstrip("/").rsplit("/", 1)[1]           # redirects to .../releases/tag/<newest>
        name = f"ZenithABMBridge-{tag}+{mc}.jar"
        url = f"https://github.com/{BRIDGE}/releases/download/{tag}/{urllib.parse.quote(name)}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=ua), timeout=60) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        raise ValueError(f"the live view plugin isn't out for Minecraft {mc} yet" if e.code == 404
                         else f"GitHub didn't hand out the live view plugin ({e.code}), try again later")
    except OSError as e:
        raise ValueError(f"couldn't download the live view plugin: {e}")
    if data[:2] != b"PK":
        raise ValueError("couldn't download the live view plugin: GitHub sent something else")
    return name, data


def place_bridge(directory, name, data):
    """Put the plugin into the bot's plugins folder, replacing an older copy. The bot must not be running."""
    pdir = os.path.join(directory, "plugins")
    os.makedirs(pdir, exist_ok=True)
    for fn in os.listdir(pdir):
        if re.match(r"^ZenithABMBridge-.*\.jar$", fn) and fn != name:
            os.remove(os.path.join(pdir, fn))
    with open(os.path.join(pdir, name + ".part"), "wb") as f:
        f.write(data)
    os.replace(os.path.join(pdir, name + ".part"), os.path.join(pdir, name))


# ---- what the console is waiting for ----

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_STAMP = re.compile(r"^[>\s]*\[\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\] \[")      # every line the bot itself logs
_ASKS = re.compile(r"\((?:y/n|\d(?:/\d)+)\)|press enter to|^(?:Select|Enter) .+|\?$", re.I)


_CHATTER = re.compile(r"ZenithProxy Launcher |Python Version: |Loaded launch_config")


def question(text, by_line=False):
    """The setup question a launcher is waiting on, or None: {"text", "options": [{"label", "send"}], "error"}.
    A launcher prints its questions bare and then "> " without a line end; a running bot stamps every line. by_line: the
    Windows console log only gets whole lines, so there the "> " shows up once the question is answered."""
    lines = [l.rstrip() for l in _ANSI.sub("", text or "").replace("\r", "").split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or (lines[-1].strip() == ">") == by_line:
        return None
    block, error = [], ""
    for l in reversed(lines if by_line else lines[:-1]):
        s = l.strip()
        if s.startswith(">"):                                 # the answer before this one
            error = s[1:].strip() if s[1:].strip().lower().startswith("invalid") else ""
            break
        if not s:
            break
        if _STAMP.match(l):
            return None
        if _CHATTER.match(s):
            break
        block.insert(0, s)
    if any(_STAMP.match(l) for l in lines[-30:]) or not any(_ASKS.search(l) for l in block):
        return None
    opts, words = [], []
    for l in block:
        m = re.match(r"^(\d+)\.\s+(.+)$", l)
        if m:
            opts.append({"label": m.group(2), "send": m.group(1)})
        elif l.lower().startswith("invalid"):
            error = l
        else:
            words.append(re.sub(r"\s*\((?:y/n|\d(?:/\d)+)\)", "", l))
    low = " ".join(block).lower()
    if "(y/n)" in low:
        opts += [{"label": "Yes", "send": "y"}, {"label": "No", "send": "n"}]
    if "press enter" in low:
        opts.append({"label": "Press Enter", "send": ""})
    return {"text": " ".join(words), "options": opts, "error": error}


# Only the bot's own [Auth] line counts. Chat is in the same console, and a player could say "Login Here: ..." with a
# code of their own: signing in with that would hand them the account.
_LOGIN = re.compile(r"^[>\s]*\[\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\] \[Auth\] \[\w+\] Login Here:\s*"
                    r"(https://(?:www\.)?microsoft\.com/link(?:\?otc=([A-Za-z0-9]+))?)(?:\s+with code:\s*([A-Za-z0-9]+))?")
_TS = re.compile(r"\[(\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d)\]")
_SIGNED = re.compile(r"^[>\s]*\[[^\]]+\] \[Auth\] \[\w+\] (?:Logged in as|Failed login attempt)|"
                     r"^[>\s]*\[[^\]]+\] \[Client\] \[\w+\] (?:Connected to|Disconnect)", re.I)
SIGNIN_LIFE = 15 * 60                         # Microsoft's codes work for 15 minutes


def line_time(line):
    """When a console line was printed (epoch seconds), or None."""
    m = _TS.search(line)
    if not m:
        return None
    try:
        return int(time.mktime(tuple(int(x) for x in m.groups()) + (0, 0, -1)))
    except (ValueError, OverflowError):
        return None


def sign_in(text, open_only=True):
    """The newest Microsoft sign-in the bot asked for: {"url", "code", "age", "until"}, or None. With open_only, only one that
    still waits: not signed in since, and the code not expired."""
    for l in reversed(_ANSI.sub("", text or "").replace("\r", "").split("\n")):
        if open_only and _SIGNED.search(l):
            return None
        m = _LOGIN.match(l)
        if m:
            at = line_time(l)
            age = None if at is None else max(0, int(time.time() - at))
            if open_only and (age is None or age > SIGNIN_LIFE):
                return None
            return {"url": m.group(1), "code": m.group(2) or m.group(3) or "", "age": age,
                    "until": None if at is None else at + SIGNIN_LIFE}
    return None


# ---- saving settings ----
# A running bot keeps its settings in memory and writes the whole file again on the next change and when it stops, so a
# value written into the file of a running bot is lost. Only what was changed on the page is applied, to the bot's own
# file as it is once the bot has stopped (or through its control port while it runs).

_GONE = object()


def _same(a, b):
    """Equal as JSON. The page turns 20.0 into 20, which is no change; true and 1 are not the same."""
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(v, b[k]) for k, v in a.items())
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def changes(base, new, path=()):
    """[(path, value)] to get from one parsed config to another; value is _GONE for a removed field. Lists are whole."""
    if not isinstance(base, dict) or not isinstance(new, dict):
        return [] if _same(base, new) else [(path, new)]
    out = []
    for k, v in new.items():
        out += changes(base[k], v, path + (k,)) if k in base else [(path + (k,), v)]
    return out + [(path + (k,), _GONE) for k in base if k not in new]


def apply_changes(obj, chs):
    for path, v in chs:
        if not path:                                          # the file wasn't a settings object before
            obj = v
            continue
        o = obj
        for k in path[:-1]:
            if not isinstance(o.get(k), dict):
                if v is _GONE:
                    o = None
                    break
                o[k] = {}
            o = o[k]
        if o is None:
            continue
        if v is _GONE:
            o.pop(path[-1], None)
        else:
            o[path[-1]] = v
    return obj


_RESTART = ("server.bind", "server.viewer", "server.permissions.api", "discord.enable", "discord.token", "discord.channelId",
            "database", "client.viaversion", "plugins")


def apply_live(port, chs):
    """Hand the changes to a running bot. Returns (names it took, names that need a restart)."""
    took, rest = [], []
    for path, v in chs:
        name = ".".join(str(k) for k in path)
        ok = False
        if v is not _GONE and isinstance(v, (bool, int, float, str)) and not any("." in str(k) for k in path):
            body = json.dumps({"path": name, "value": v}).encode()
            req = urllib.request.Request(f"http://127.0.0.1:{port}/control/config", data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=8) as r:
                    ok = json.loads(r.read() or b"{}").get("ok") is True
            except (OSError, ValueError, AttributeError):     # an HTTP error too: control off, or a protected field
                ok = False
        if ok:
            took.append(name)
        if not ok or name.startswith(_RESTART):
            rest.append(name)
    return took, rest


# ---- back to default settings ----
# What "Reset settings" leaves alone: who it is, how it is reached, and who may use it. The sign-in goes with
# authentication.username: a bot whose config names another account throws its saved login away.
KEEP = ("authentication", "server.bind", "server.proxyIP", "server.viewer", "server.permissions", "server.extra.whitelist",
        "client.server", "client.connectionProxy", "client.autoConnect", "discord", "database")


def defaults_keeping(old):
    """A config with only the kept parts of `old`; the bot fills in its defaults for everything else."""
    new = {}
    for name in KEEP:
        path = name.split(".")
        v = old
        for k in path:
            v = v.get(k, _GONE) if isinstance(v, dict) else _GONE
        if v is not _GONE:
            apply_changes(new, [(tuple(path), v)])
    return new


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
