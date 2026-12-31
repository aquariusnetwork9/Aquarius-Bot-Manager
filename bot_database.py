"""Database page (sidebar → Database): a private PostgreSQL database the bots record 2b2t into (chat, joins, deaths,
queue, playtime, ...).

ABM can run its own server: it downloads a portable PostgreSQL, keeps it next to instances.json in database/ and only
listens on 127.0.0.1. Or it uses a database that already exists. Either way the page picks which bots record.

settings.database = {"use": "" | "own" | "external",
                     "own": {on, port, admin_password, user, password, bots},
                     "external": {host, port, user, password, lock, redis_address, redis_username, redis_password}}

An installer leaves {"prepare": true}: the server is then downloaded and set up at the first start, empty and switched
off, so everything that needs permissions is done before anybody opens the page."""
import base64
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.request

IS_WINDOWS = sys.platform == "win32"
PG_VERSION = "18.7.0"
PG_URL = "https://github.com/theseus-rs/postgresql-binaries/releases/download/{v}/postgresql-{v}-{t}"
PG_BUILDS = {
    "x86_64-pc-windows-msvc.zip": "64948bd862b2f9c253067d3476e971b8b31291376fb004c5c7d5d016509401f7",
    "aarch64-pc-windows-msvc.zip": "a48787ec67af74dccc7a8e589006e815668067912ab839aec0b61aa080926079",
    "x86_64-unknown-linux-gnu.tar.gz": "53ca01952cb581145e4fb16b6b3b675da345a82879f350707b9f65863a0642f4",
    "aarch64-unknown-linux-gnu.tar.gz": "6fcf45163aa044fe58597885b0e27c4b1614c53ad088d4d0ebbbfdf5df510eaf",
}
MIN_GLIBC = (2, 35)
CXX_GLIBC = (2, 36)                   # the C++ library inside the download needs this one
MIN_FREE = 1 << 30
FIRST_PORT = 5460
DB = "postgres"                       # the bots' recorder always uses the database with this name
SYSTEM_USER = "aquarius-db"           # Linux, manager running as root: PostgreSQL refuses to run as root
SYSTEM_DIR = "/var/lib/aquarius-bot-manager/database"
VC_DLLS = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")

_USER = re.compile(r"^[a-z_][a-z0-9_]{0,30}$")
_PASSWORD = re.compile(r"^[A-Za-z0-9._~!@%^*+=:,?-]{8,64}$")
_WORD = re.compile(r"^[^\s\"'`\\]+$")

M = None
_CFG_PATH = None
_THREAD = None
_LOCK = threading.RLock()             # one thing at a time touches the server or the settings
JOB = None                            # the running or last setup: {kind, title, steps, running, error, t}
_START = {"tries": 0, "next": 0.0, "error": ""}


# ---------------------------------------------------------------------------
# a small PostgreSQL client (ABM needs nothing installed)
# ---------------------------------------------------------------------------
class PgError(Exception):
    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code


def _scram_keys(password, salt, rounds):
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    client = hmac.new(salted, b"Client Key", "sha256").digest()
    return client, hashlib.sha256(client).digest(), hmac.new(salted, b"Server Key", "sha256").digest()


def scram_verifier(password):
    """What the server stores for a password, made here so the password itself never reaches the server or its log."""
    salt = secrets.token_bytes(16)
    _, stored, server = _scram_keys(password, salt, 4096)
    b = lambda x: base64.b64encode(x).decode()
    return f"SCRAM-SHA-256$4096:{b(salt)}${b(stored)}:{b(server)}"


class Pg:
    """One connection. query(sql) runs plain SQL (several statements allowed), query(sql, a, b) binds $1, $2."""

    _INT, _FLOAT = {20, 21, 23, 26}, {700, 701, 1700}

    def __init__(self, host, port, user, password, database=DB, timeout=8):
        self.sock = socket.create_connection((host, int(port)), timeout)
        self.buf = b""
        try:
            if host not in ("127.0.0.1", "localhost", "::1"):
                self.sock.sendall(struct.pack("!ii", 8, 80877103))
                if self.sock.recv(1) == b"S":             # encrypted when the server can; like psql's default
                    ctx = ssl.create_default_context()
                    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
                    self.sock = ctx.wrap_socket(self.sock)
            args = "".join(f"{k}\0{v}\0" for k, v in (("user", user), ("database", database), ("client_encoding", "UTF8"),
                                                      ("application_name", "Aquarius Bot Manager"))).encode() + b"\0"
            self.sock.sendall(struct.pack("!ii", len(args) + 8, 196608) + args)
            self._login(user, password)
        except BaseException:
            self.sock.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        try:
            self._send(b"X", b"")
        except OSError:
            pass
        self.sock.close()

    def _send(self, kind, data):
        self.sock.sendall(kind + struct.pack("!i", len(data) + 4) + data)

    def _take(self, n):
        while len(self.buf) < n:
            got = self.sock.recv(65536)
            if not got:
                raise PgError("the database closed the connection")
            self.buf += got
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _read(self):
        head = self._take(5)
        return head[:1], self._take(struct.unpack("!i", head[1:])[0] - 4)

    @staticmethod
    def _error(data):
        f = {x[:1]: x[1:].decode("utf-8", "replace") for x in data.split(b"\0") if x}
        return PgError(f.get(b"M", "database error"), f.get(b"C", ""))

    def _login(self, user, password):
        first = nonce = server_sig = None
        while True:
            kind, data = self._read()
            if kind == b"E":
                raise self._error(data)
            if kind == b"Z":
                return
            if kind != b"R":
                continue
            how = struct.unpack("!i", data[:4])[0]
            if how == 5:
                inner = hashlib.md5((password + user).encode()).hexdigest()
                self._send(b"p", b"md5" + hashlib.md5(inner.encode() + data[4:8]).hexdigest().encode() + b"\0")
            elif how == 3 and isinstance(self.sock, ssl.SSLSocket):
                self._send(b"p", password.encode() + b"\0")
            elif how == 10:
                if b"SCRAM-SHA-256\0" not in data:
                    raise PgError("this database asks for a kind of login ABM doesn't know")
                nonce = base64.b64encode(secrets.token_bytes(18)).decode()
                first = f"n=,r={nonce}"
                msg = ("n,," + first).encode()
                self._send(b"p", b"SCRAM-SHA-256\0" + struct.pack("!i", len(msg)) + msg)
            elif how == 11:
                challenge = data[4:].decode()
                f = dict(x.split("=", 1) for x in challenge.split(","))
                if not f["r"].startswith(nonce) or int(f["i"]) > 1_000_000:
                    raise PgError("the database's login answer is not valid")
                client, stored, server = _scram_keys(password, base64.b64decode(f["s"]), int(f["i"]))
                last = "c=biws,r=" + f["r"]
                signed = ",".join((first, challenge, last)).encode()
                proof = bytes(a ^ b for a, b in zip(client, hmac.new(stored, signed, "sha256").digest()))
                server_sig = hmac.new(server, signed, "sha256").digest()
                self._send(b"p", (last + ",p=" + base64.b64encode(proof).decode()).encode())
            elif how == 12:
                if base64.b64decode(data[4:].decode().split("v=", 1)[-1]) != server_sig:
                    raise PgError("the database's login answer is not valid")
            elif how != 0:
                raise PgError("this database asks for a kind of login ABM doesn't know")

    def _value(self, raw, oid):
        if raw is None:
            return None
        text = raw.decode("utf-8", "replace")
        return int(text) if oid in self._INT else float(text) if oid in self._FLOAT else text == "t" if oid == 16 else text

    def query(self, sql, *params):
        if params:
            vals = b""
            for p in params:
                if p is None:
                    vals += struct.pack("!i", -1)
                else:
                    raw = ("true" if p else "false").encode() if isinstance(p, bool) else str(p).encode()
                    vals += struct.pack("!i", len(raw)) + raw
            self._send(b"P", b"\0" + sql.encode() + b"\0" + struct.pack("!h", 0))
            self._send(b"B", b"\0\0" + struct.pack("!hh", 0, len(params)) + vals + struct.pack("!h", 0))
            self._send(b"D", b"P\0")
            self._send(b"E", b"\0" + struct.pack("!i", 0))
            self._send(b"S", b"")
        else:
            self._send(b"Q", sql.encode() + b"\0")
        cols, rows, err = [], [], None
        while True:
            kind, data = self._read()
            if kind == b"T":
                cols, rows, at = [], [], 2
                for _ in range(struct.unpack("!h", data[:2])[0]):
                    end = data.index(b"\0", at)
                    cols.append((data[at:end].decode(), struct.unpack("!i", data[end + 7:end + 11])[0]))
                    at = end + 19
            elif kind == b"D":
                at, row = 2, {}
                for name, oid in cols:
                    n = struct.unpack("!i", data[at:at + 4])[0]
                    at += 4
                    row[name] = self._value(None if n < 0 else data[at:at + n], oid)
                    at += max(n, 0)
                rows.append(row)
            elif kind == b"E":
                err = self._error(data)
            elif kind == b"Z":
                if err:
                    raise err
                return rows

    def one(self, sql, *params):
        rows = self.query(sql, *params)
        return next(iter(rows[0].values())) if rows else None


def say_why(e, user=""):
    """A connection problem in plain words."""
    code = getattr(e, "code", "")
    if code in ("28P01", "28000"):
        return "The database refused this username and password."
    if code == "3D000":
        return f"This server has no database named {DB}. The bots always record into that one."
    if isinstance(e, ConnectionRefusedError):
        return "Nothing answers at this address and port."
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "The address doesn't answer. Is the port open?"
    if isinstance(e, socket.gaierror):
        return "This address couldn't be found."
    return str(e) or type(e).__name__


# ---------------------------------------------------------------------------
# tables (the names and columns the bots write, see AquariusProxy's `database` module)
# ---------------------------------------------------------------------------
TABLES = {   # table: (what the page calls it, its time column)
    "chats": ("Chat messages", "time"), "connections": ("Joins and leaves", "time"), "deaths": ("Deaths", "time"),
    "playtime": ("Play sessions", "end_time"), "queuewait": ("Queue times", "end_queue_time"),
    "queuelength": ("Queue length", "time"), "playercount": ("Player count", "time"), "restarts": ("Server restarts", "time"),
    "worldtime": ("World time", "time"), "tablist": ("Who is online now", ""), "tablist_text": ("Tab list text", "time"),
}
LOCK_TABLE = """
CREATE TABLE IF NOT EXISTS write_locks (key text PRIMARY KEY, holder text NOT NULL, until timestamptz NOT NULL);
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    time timestamptz NOT NULL, chat text NOT NULL, player_name text NOT NULL, player_uuid uuid NOT NULL);
CREATE INDEX IF NOT EXISTS chats_time_idx ON chats (time);
CREATE INDEX IF NOT EXISTS chats_uuid_time_idx ON chats (player_uuid, time);
CREATE INDEX IF NOT EXISTS chats_name_time_idx ON chats (lower(player_name), time);
CREATE TABLE IF NOT EXISTS connections (
    time timestamptz NOT NULL, connection text NOT NULL CHECK (connection IN ('JOIN', 'LEAVE')),
    player_name text NOT NULL, player_uuid uuid NOT NULL);
CREATE INDEX IF NOT EXISTS connections_time_idx ON connections (time);
CREATE INDEX IF NOT EXISTS connections_uuid_time_idx ON connections (player_uuid, time);
CREATE INDEX IF NOT EXISTS connections_name_idx ON connections (lower(player_name), time);
CREATE TABLE IF NOT EXISTS deaths (
    time timestamptz NOT NULL, death_message text NOT NULL, victim_player_name text NOT NULL, victim_player_uuid uuid,
    killer_player_name text, killer_player_uuid uuid, weapon_name text, killer_mob text);
CREATE INDEX IF NOT EXISTS deaths_time_idx ON deaths (time);
CREATE INDEX IF NOT EXISTS deaths_victim_uuid_idx ON deaths (victim_player_uuid, time);
CREATE INDEX IF NOT EXISTS deaths_killer_uuid_idx ON deaths (killer_player_uuid, time);
CREATE INDEX IF NOT EXISTS deaths_victim_name_idx ON deaths (lower(victim_player_name));
CREATE INDEX IF NOT EXISTS deaths_killer_name_idx ON deaths (lower(killer_player_name));
CREATE TABLE IF NOT EXISTS playtime (
    player_uuid uuid NOT NULL, player_name text NOT NULL, playtime_seconds bigint NOT NULL,
    start_time timestamptz NOT NULL, end_time timestamptz NOT NULL);
CREATE INDEX IF NOT EXISTS playtime_uuid_idx ON playtime (player_uuid);
CREATE INDEX IF NOT EXISTS playtime_end_idx ON playtime (end_time);
CREATE INDEX IF NOT EXISTS playtime_name_idx ON playtime (lower(player_name));
CREATE TABLE IF NOT EXISTS queuelength (time timestamptz NOT NULL, regular smallint NOT NULL, prio smallint NOT NULL);
CREATE INDEX IF NOT EXISTS queuelength_time_idx ON queuelength (time);
CREATE TABLE IF NOT EXISTS queuewait (
    player_name text NOT NULL, prio boolean NOT NULL, initial_queue_len integer NOT NULL,
    start_queue_time timestamptz NOT NULL, end_queue_time timestamptz NOT NULL);
CREATE INDEX IF NOT EXISTS queuewait_end_idx ON queuewait (end_queue_time);
CREATE TABLE IF NOT EXISTS playercount (time timestamptz NOT NULL, count smallint NOT NULL);
CREATE INDEX IF NOT EXISTS playercount_time_idx ON playercount (time);
CREATE TABLE IF NOT EXISTS restarts (time timestamptz NOT NULL);
CREATE INDEX IF NOT EXISTS restarts_time_idx ON restarts (time);
CREATE TABLE IF NOT EXISTS tablist (player_name text NOT NULL, player_uuid uuid NOT NULL, time timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS tablist_text (
    time timestamptz NOT NULL, header_text text, header_json text, footer_text text, footer_json text);
CREATE INDEX IF NOT EXISTS tablist_text_time_idx ON tablist_text (time);
CREATE TABLE IF NOT EXISTS worldtime (time timestamptz NOT NULL, worldage bigint NOT NULL, worldtime bigint NOT NULL);
CREATE INDEX IF NOT EXISTS worldtime_time_idx ON worldtime (time);
CREATE TABLE IF NOT EXISTS database_writers (
    time timestamptz NOT NULL, key text NOT NULL, writing boolean NOT NULL, player_name text, version text);
CREATE INDEX IF NOT EXISTS database_writers_time_idx ON database_writers (time);
""" + LOCK_TABLE
SEARCH_INDEX = """
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX IF NOT EXISTS chats_chat_trgm_idx ON chats USING gin (chat gin_trgm_ops);
"""


def make_tables(db):
    db.query(SCHEMA)
    try:
        db.query(SEARCH_INDEX)        # makes searching chat fast; not every server has the extension
    except PgError as e:
        print(f"[database] no chat search index: {e}")


def set_login(db, user, password, old=""):
    """The bots' login: may add rows and read them, never change or delete what was recorded."""
    if old and old != user and db.one("SELECT 1 FROM pg_roles WHERE rolname = $1", old):
        db.query(f'DROP OWNED BY "{old}"; DROP ROLE "{old}"')
    verb = "ALTER" if db.one("SELECT 1 FROM pg_roles WHERE rolname = $1", user) else "CREATE"
    db.query(f"""{verb} ROLE "{user}" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '{scram_verifier(password)}';
        GRANT CONNECT ON DATABASE {DB} TO "{user}"; GRANT USAGE ON SCHEMA public TO "{user}";
        GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO "{user}";
        GRANT DELETE ON tablist TO "{user}"; GRANT UPDATE ON write_locks TO "{user}";""")


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------
def settings_of(cfg):
    s = cfg["raw"].get("settings", {}).get("database")
    return s if isinstance(s, dict) else {}


def _settings():
    return settings_of(M.load_config(_CFG_PATH))


def _change(fn):
    with _LOCK:
        cfg = M.load_config(_CFG_PATH)
        s = cfg["raw"].setdefault("settings", {}).setdefault("database", {})
        fn(s)
        M.save_config(cfg)
        return s


# ---------------------------------------------------------------------------
# ABM's own server
# ---------------------------------------------------------------------------
def _as_root():
    return not IS_WINDOWS and os.geteuid() == 0


def base_dir():
    return SYSTEM_DIR if _as_root() else os.path.join(os.path.dirname(os.path.abspath(_CFG_PATH)), "database")


def _pg_dir():
    return os.path.join(base_dir(), "pg-" + PG_VERSION)


def _data_dir():
    return os.path.join(base_dir(), "data")


def _exe(name):
    return os.path.join(_pg_dir(), "bin", name + (".exe" if IS_WINDOWS else ""))


def has_data():
    return os.path.isfile(os.path.join(_data_dir(), "PG_VERSION"))


def _run(args, timeout=120, stdin=None):
    """Run one of PostgreSQL's programs. Output goes to a file: a server started by pg_ctl keeps the handle, and a pipe
    would never end."""
    out = os.path.join(base_dir(), "last-command.log")
    kw = {}
    if IS_WINDOWS:
        kw["creationflags"] = 0x08000000                                   # no console window
    else:
        kw["start_new_session"] = True
        if _as_root():
            import pwd
            u = pwd.getpwnam(SYSTEM_USER)
            kw.update(user=u.pw_uid, group=u.pw_gid, extra_groups=[])
    env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
    env["LC_MESSAGES"] = "C"
    with open(out, "wb") as f:
        code = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, cwd=base_dir(),
                              timeout=timeout, env=env, **kw).returncode
    with open(out, encoding="utf-8", errors="replace") as f:
        text = f.read().strip()
    return code, text


def _own_folder(path):
    """Only the account ABM runs as, and the machine's administrators, may read the database folder. PostgreSQL drops
    its administrator rights when it starts, so the account itself has to be on the list."""
    if IS_WINDOWS:
        me = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                            creationflags=0x08000000).stdout
        sid = re.search(r"S-1-[\d-]+", me)
        if not sid:
            raise ValueError("couldn't find out which Windows account ABM runs as")
        acl = subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", f"*{sid.group(0)}:(OI)(CI)F",
                              "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F", "/q"], capture_output=True, text=True,
                             creationflags=0x08000000)
        if acl.returncode:
            raise ValueError("couldn't set the permissions of the database folder: " + (acl.stderr or acl.stdout).strip()[:200])
    elif _as_root():
        import pwd
        try:
            pwd.getpwnam(SYSTEM_USER)
        except KeyError:
            made = subprocess.run(["useradd", "--system", "--user-group", "--no-create-home", "--home-dir", path,
                                   "--shell", "/usr/sbin/nologin", SYSTEM_USER], capture_output=True, text=True)
            if made.returncode:
                raise ValueError("couldn't create the system user for the database: " + made.stderr.strip()[:200])
        u = pwd.getpwnam(SYSTEM_USER)
        os.chown(path, u.pw_uid, u.pw_gid)
        os.chmod(path, 0o700)
    else:
        os.chmod(path, 0o700)


def _glibc():
    lib, ver = platform.libc_ver()
    return tuple(int(x) for x in ver.split(".")[:2]) if lib == "glibc" and ver else (0, 0)


def _build():
    """The PostgreSQL build for this machine, or a ValueError that says why there is none."""
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}.get(platform.machine().lower())
    name = f"{arch}-pc-windows-msvc.zip" if IS_WINDOWS else f"{arch}-unknown-linux-gnu.tar.gz"
    if name not in PG_BUILDS or not (IS_WINDOWS or sys.platform.startswith("linux")):
        raise ValueError("ABM can't run a database on this kind of machine. You can still connect to one that runs elsewhere.")
    if not IS_WINDOWS:
        if _glibc() < MIN_GLIBC:
            raise ValueError("This Linux is too old for the database (it needs Ubuntu 22.04, Debian 12 or newer). "
                             "You can still connect to one that runs elsewhere.")
    return name


def _download(step):
    if os.path.isfile(_exe("postgres")) and os.path.isfile(_exe("initdb")):
        return
    name, base = _build(), base_dir()
    archive, tmp = os.path.join(base, "download.tmp"), os.path.join(base, "unpack.tmp")
    try:
        req = urllib.request.Request(PG_URL.format(v=PG_VERSION, t=name), headers={"User-Agent": "aquarius-bot-manager"})
        sha, got = hashlib.sha256(), 0
        with urllib.request.urlopen(req, timeout=60) as r, open(archive, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            while True:
                part = r.read(1 << 18)
                if not part:
                    break
                f.write(part)
                sha.update(part)
                got += len(part)
                step(f"{got >> 20} of {total >> 20} MB" if total else f"{got >> 20} MB")
        if sha.hexdigest() != PG_BUILDS[name]:
            raise ValueError("The download is damaged (wrong checksum). Try again.")
        step("unpacking")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        keep = lambda n: n.split("/", 1)[-1].split("/")[0] in ("bin", "lib", "share")
        if name.endswith(".zip"):
            import zipfile
            with zipfile.ZipFile(archive) as z:
                z.extractall(tmp, [n for n in z.namelist() if keep(n)])
        else:
            import tarfile
            with tarfile.open(archive) as t:
                kw = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
                t.extractall(tmp, [m for m in t.getmembers() if keep(m.name)], **kw)
        inner = os.path.join(tmp, os.listdir(tmp)[0])
        if IS_WINDOWS:
            _vc_runtime(os.path.join(inner, "bin"))
        elif _glibc() < CXX_GLIBC:                    # Ubuntu 22.04: its own copy works
            for d in ("libstdc++.so.6", "libgcc_s.so.1"):
                os.remove(os.path.join(inner, "lib", d))
        shutil.rmtree(_pg_dir(), ignore_errors=True)
        os.replace(inner, _pg_dir())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            os.remove(archive)
        except OSError:
            pass


def _vc_runtime(bin_dir):
    """PostgreSQL needs Microsoft's C++ runtime. Most PCs have it; otherwise it is copied from ABM's own Java."""
    system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    missing = [d for d in VC_DLLS if not os.path.isfile(os.path.join(system, d))]
    if not missing:
        return
    java = shutil.which("java")
    for d in missing:
        src = os.path.join(os.path.dirname(java), d) if java else ""
        if os.path.isfile(src):
            shutil.copy2(src, bin_dir)


def _free_port(first=FIRST_PORT):
    for port in range(first, first + 200):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise ValueError("no free port for the database")


def _write_conf(port):
    """Rewritten at every start, so a newer ABM can change it."""
    path = os.path.join(_data_dir(), "abm.conf")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"""# written by Aquarius Bot Manager at every start; put your own settings at the end of postgresql.conf
listen_addresses = '127.0.0.1'
port = {int(port)}
unix_socket_directories = ''
password_encryption = 'scram-sha-256'
max_connections = 200
wal_level = minimal
max_wal_senders = 0
max_wal_size = '512MB'
synchronous_commit = off
jit = off
logging_collector = on
log_directory = 'log'
log_filename = 'postgres-%a.log'
log_truncate_on_rotation = on
log_rotation_age = '1d'
log_rotation_size = 0
""")
    main = os.path.join(_data_dir(), "postgresql.conf")
    with open(main, encoding="utf-8") as f:
        text = f.read()
    if "include 'abm.conf'" not in text:
        with open(main, "a", encoding="utf-8", newline="\n") as f:
            f.write("\ninclude 'abm.conf'\n")
    if _as_root():
        import pwd
        u = pwd.getpwnam(SYSTEM_USER)
        for p in (path, main):
            os.chown(p, u.pw_uid, u.pw_gid)


def _server_pid():
    """The running server's process id, or 0. A pid file can outlive its server (power cut)."""
    try:
        with open(os.path.join(_data_dir(), "postmaster.pid")) as f:
            pid = int(f.readline())
    except (OSError, ValueError):
        return 0
    try:
        import psutil
        return pid if psutil.pid_exists(pid) and "postgres" in psutil.Process(pid).name().lower() else 0
    except ImportError:
        try:
            with open(f"/proc/{pid}/comm") as f:
                return pid if "postgres" in f.read() else 0
        except OSError:
            return 0
    except Exception:
        return 0


def _port_open(port):
    try:
        socket.create_connection(("127.0.0.1", int(port)), 2).close()
        return True
    except OSError:
        return False


def is_up(own):
    return bool(own.get("port")) and bool(_server_pid()) and _port_open(own["port"])


def start_server(own):
    with _LOCK:
        if is_up(own):
            return
        if not has_data():
            raise ValueError("The database's files are gone.")
        if not _server_pid():
            if _port_open(own["port"]):
                raise ValueError(f"Port {own['port']} is taken by another program.")
            try:
                os.remove(os.path.join(_data_dir(), "postmaster.pid"))
            except OSError:
                pass
        _own_folder(base_dir())
        _write_conf(own["port"])
        code, text = _run([_exe("pg_ctl"), "start", "-D", _data_dir(), "-w", "-t", "90",
                           "-l", os.path.join(base_dir(), "start.log")], 120)
        if code:
            try:
                with open(os.path.join(base_dir(), "start.log"), encoding="utf-8", errors="replace") as f:
                    text = f.read().strip() or text
            except OSError:
                pass
            raise ValueError("The database didn't start: " + (text.splitlines() or ["no reason given"])[-1][:300])


def stop_server():
    with _LOCK:
        if _server_pid():
            code, text = _run([_exe("pg_ctl"), "stop", "-D", _data_dir(), "-m", "fast", "-w", "-t", "60"], 90)
            if code:
                raise ValueError("The database didn't stop: " + (text.splitlines() or [""])[-1][:300])


def _admin(own, timeout=8):
    return Pg("127.0.0.1", own["port"], "postgres", own.get("admin_password") or "", timeout=timeout)


def _create(own):
    """An empty server. It's built aside and moved in place at the end: a half-made one never counts."""
    fresh = os.path.join(base_dir(), "data.tmp")
    shutil.rmtree(fresh, ignore_errors=True)
    pw = os.path.join(base_dir(), "init.tmp")
    with open(pw, "w", encoding="utf-8") as f:
        f.write(own["admin_password"] + "\n")
    try:
        if _as_root():
            import pwd
            u = pwd.getpwnam(SYSTEM_USER)
            os.chown(pw, u.pw_uid, u.pw_gid)
        code, text = _run([_exe("initdb"), "-D", fresh, "-U", "postgres", "-A", "scram-sha-256", "--pwfile", pw,
                           "-E", "UTF8", "--locale=C", "--locale-provider=builtin", "--builtin-locale=C.UTF-8"], 300)
    finally:
        os.remove(pw)
    if code:
        shutil.rmtree(fresh, ignore_errors=True)
        raise ValueError("Creating the database failed: " + (text.splitlines() or ["no reason given"])[-1][:300])
    os.replace(fresh, _data_dir())


# ---------------------------------------------------------------------------
# setup, in the background
# ---------------------------------------------------------------------------
def _job(kind, title, steps, work):
    """Run work(step) in a thread; step(i, note) says where it is. One at a time."""
    global JOB
    with _LOCK:
        if JOB and JOB["running"]:
            raise ValueError("Something is still running here. Wait for it to finish.")
        job = JOB = {"kind": kind, "title": title, "steps": [{"text": s, "state": "", "note": ""} for s in steps],
                     "running": True, "error": "", "t": time.time()}

    def step(i, note=""):
        for n, s in enumerate(job["steps"]):
            s["state"] = "done" if n < i else "now" if n == i else ""
        if i < len(job["steps"]):
            job["steps"][i]["note"] = note

    def run():
        try:
            work(step)
            step(len(job["steps"]))
        except Exception as e:
            job["error"] = str(e) or type(e).__name__
            print(f"[database] {kind}: {type(e).__name__}: {e}")
        finally:
            job["running"] = False
            job["t"] = time.time()

    threading.Thread(target=run, name="database-setup", daemon=True).start()
    return job


def _prepare(step):
    """Steps 0-2: the program, its folder and an empty server with all tables. Leaves it running."""
    base = base_dir()
    _build()
    os.makedirs(base, exist_ok=True)
    free = shutil.disk_usage(base).free
    if free < MIN_FREE:
        raise ValueError(f"Only {free >> 20} MB free on this disk. The database needs at least 1 GB.")
    _own_folder(base)
    step(0)
    _download(lambda note: step(0, note))
    step(1)
    if not has_data():
        new = {"admin_password": secrets.token_urlsafe(24), "port": _free_port()}
        _create(new)
        kept = 0
        while kept < 3:                         # the first login is saved around now too, and must not overwrite this
            if (_settings().get("own") or {}).get("admin_password") != new["admin_password"]:
                kept = 0
                _change(lambda s: s.setdefault("own", {}).update(new))
            kept += 1
            time.sleep(0.5)
    own = _settings().get("own") or {}
    if not own.get("admin_password"):
        raise ValueError(f"There is already a database in {_data_dir()}, but ABM doesn't have its admin password. "
                         "Move that folder somewhere else to start a new one.")
    start_server(own)
    step(2)
    with _admin(own, 60) as db:
        make_tables(db)
    return own


def prepare():
    """At install: everything except the bots' login, then switched off again."""
    def work(step):
        _prepare(step)
        step(3)
        stop_server()
    return _job("prepare", "Preparing an empty database", ["Download PostgreSQL", "Create the database", "Create the tables",
                                                            "Switch it off until you need it"], work)


def _check_login(user, password):
    if not _USER.match(user or "") or user == "postgres" or user.startswith("pg_"):
        raise ValueError("Username: small letters, digits and _, starting with a letter, up to 31. Not \"postgres\".")
    if not _PASSWORD.match(password or ""):
        raise ValueError("Password: 8 to 64 letters, digits or . _ ~ ! @ % ^ * + = : , ? -")


def setup(user, password):
    _check_login(user, password)

    def work(step):
        own = _prepare(step)
        step(3)
        with _admin(own) as db:
            set_login(db, user, password, own.get("user") or "")
        with Pg("127.0.0.1", own["port"], user, password) as db:
            check_rights(db)
        _change(lambda s: (s["own"].update(user=user, password=password, on=True), s.update(use="own")))
    return _job("setup", "Setting up your database", ["Download PostgreSQL", "Create the database", "Create the tables",
                                                       "Create the login"], work)


# ---------------------------------------------------------------------------
# a database that already exists
# ---------------------------------------------------------------------------
def _redis_ping(address, user, password):
    m = re.match(r"^(rediss?)://([^:/\s]+)(?::(\d+))?/?$", address or "")
    if not m:
        raise ValueError("Redis address: redis://address:port")
    s = socket.create_connection((m.group(2), int(m.group(3) or 6379)), 8)
    try:
        if m.group(1) == "rediss":
            ctx = ssl.create_default_context()
            s = ctx.wrap_socket(s, server_hostname=m.group(2))

        def ask(*words):
            s.sendall(b"*%d\r\n" % len(words) + b"".join(b"$%d\r\n%s\r\n" % (len(w.encode()), w.encode()) for w in words))
            return s.recv(4096).decode("utf-8", "replace")
        if password:
            said = ask("AUTH", user, password)
            if not said.startswith("+OK"):
                raise ValueError("Redis refused this username and password.")
        said = ask("PING")
        if not said.startswith("+PONG"):
            raise ValueError("Redis answered: " + said.strip()[:120])
    finally:
        s.close()


def check_rights(db):
    """Raise when this login can't record. Returns whether the bots can agree through the database itself."""
    have = {r["relname"] for r in db.query("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
                                           "AND relkind IN ('r', 'p', 'v')")}
    missing = [t for t in list(TABLES) + ["database_writers"] if t not in have]
    if missing:
        raise PgError("missing: " + ", ".join(missing), "no-tables")
    bad = [t for t in list(TABLES) + ["database_writers"] if not db.one(
        "SELECT has_table_privilege(current_user, $1, 'SELECT') AND has_table_privilege(current_user, $1, 'INSERT')", "public." + t)]
    if not db.one("SELECT has_table_privilege(current_user, 'public.tablist', 'DELETE')"):
        bad.append("tablist (delete)")
    if bad:
        raise ValueError("This login may not write to: " + ", ".join(bad))
    return "write_locks" in have and all(db.one("SELECT has_table_privilege(current_user, 'public.write_locks', $1)", p)
                                         for p in ("SELECT", "INSERT", "UPDATE"))


def _external(p):
    """Check an existing database and return its settings."""
    e = {"host": str(p.get("host") or "").strip(), "port": int(p.get("port") or 5432), "user": str(p.get("user") or "").strip(),
         "password": str(p.get("password") or ""), "lock": "redis" if p.get("lock") == "redis" else "postgres",
         "redis_address": str(p.get("redis_address") or "").strip(), "redis_username": str(p.get("redis_username") or "").strip(),
         "redis_password": str(p.get("redis_password") or "")}
    if not re.match(r"^[A-Za-z0-9.:_-]+$", e["host"]) or not 0 < e["port"] < 65536:
        raise ValueError("Enter the database's address and port.")
    for k in ("user", "password", "redis_address", "redis_username", "redis_password"):
        if e[k] and not _WORD.match(e[k]):
            raise ValueError("Logins with spaces, quotes or \\ can't be typed into a bot. Use a different one.")
    if not e["user"] or not e["password"]:
        raise ValueError("Enter the database's username and password.")
    try:
        db = Pg(e["host"], e["port"], e["user"], e["password"])
    except (OSError, PgError) as x:
        raise ValueError(say_why(x))
    with db:
        try:
            own_locks = check_rights(db)
        except PgError as x:
            if x.code != "no-tables":
                raise
            if not p.get("create"):
                raise PgError("This database doesn't have the tables the bots write to yet.", "no-tables")
            try:
                make_tables(db)
            except PgError as y:
                raise ValueError(f"This login may not create the tables ({y}).")
            own_locks = check_rights(db)
        if e["lock"] == "postgres":
            others = db.one("SELECT count(*) FROM database_writers WHERE time > now() - interval '3 days'")
            if own_locks and others and not db.one("SELECT count(*) FROM write_locks"):
                own_locks = False
            if not own_locks and others:
                raise ValueError("Other bots already record here and take turns through Redis. Enter the same Redis server, "
                                 "or everything is recorded twice.")
            if not own_locks:
                try:
                    db.query(LOCK_TABLE)
                    own_locks = check_rights(db)
                except PgError:
                    pass
                if not own_locks:
                    raise ValueError("This login may not create or change the write_locks table the bots use to take turns.")
    if e["lock"] == "redis":
        if e["redis_password"] and not e["redis_username"]:
            e["redis_username"] = "default"          # the bots always log in with a name; this is Redis' own
        try:
            _redis_ping(e["redis_address"], e["redis_username"], e["redis_password"])
        except OSError as x:
            raise ValueError("Redis: " + say_why(x))
    else:
        e["redis_address"] = e["redis_username"] = e["redis_password"] = ""
    return e


# ---------------------------------------------------------------------------
# the bots
# ---------------------------------------------------------------------------
_BOT_CFG = {}


def _bot_db(inst):
    """(the bot's database settings, its server address), or (None, "") when the config can't be read."""
    path = os.path.join(inst.get("dir") or "", inst.get("config_file") or "config.json")
    try:
        stamp = os.stat(path)
        key = (stamp.st_mtime_ns, stamp.st_size)
        old = _BOT_CFG.get(path)
        if not old or old[0] != key:
            with open(path, encoding="utf-8") as f:
                c = json.load(f)
            old = _BOT_CFG[path] = (key, c.get("database"), str(((c.get("client") or {}).get("server") or {}).get("address") or ""))
        return (old[1] if isinstance(old[1], dict) else None), old[2]
    except (OSError, ValueError, AttributeError):
        return None, ""


def target(s):
    """Where the bots should record: {host, port, user, password, lock, ...}, or None."""
    if s.get("use") == "own" and (s.get("own") or {}).get("user"):
        o = s["own"]
        return {"host": "127.0.0.1", "port": o["port"], "user": o["user"], "password": o["password"], "lock": "postgres"}
    return s.get("external") if s.get("use") == "external" else None


def _host(h):
    return "127.0.0.1" if (h or "").lower() in ("localhost", "::1", "127.0.0.1") else (h or "").lower()


def _same(db, t):
    lock = db.get("lock") or {}
    return bool(t) and _host(db.get("host")) == _host(t["host"]) and db.get("port") == t["port"] \
        and db.get("username") == t["user"] and db.get("password") == t["password"] \
        and str(lock.get("type") or "REDIS").lower() == t["lock"] \
        and (t["lock"] != "redis" or lock.get("redisAddress") == t["redis_address"])


def bot_rows(cfg, t):
    rows = []
    for inst in cfg["instances"]:
        db, address = _bot_db(inst)
        info = M.proxy_info(inst.get("dir") or "") or {}
        row = {"name": inst["name"], "running": M.instance_status(inst) == "running", "on": False, "elsewhere": "", "why": ""}
        if db is None:
            row["why"] = "its settings can't be read"
        else:
            if db.get("enabled"):
                row["on"] = _same(db, t)
                if not row["on"]:
                    same_place = t and _host(db.get("host")) == _host(t["host"]) and db.get("port") == t["port"]
                    row["elsewhere"] = "same database, other login" if same_place else f"{db.get('host')}:{db.get('port')}"
            if (not t or t["lock"] == "postgres") and "type" not in (db.get("lock") or {}):
                row["why"] = ("needs a newer AquariusProxy" if info.get("fork") == "AquariusProxy"
                              else "ZenithProxy can only record with a Redis server")
        if address and not address.lower().endswith("2b2t.org"):
            row["note"] = "only records on 2b2t"
        rows.append(row)
    return rows


def found_in_bots(cfg, t):
    """Databases the bots already record to that the page doesn't use yet, the one with the most bots first."""
    seen = {}
    for inst in cfg["instances"]:
        db, _ = _bot_db(inst)
        if db and db.get("enabled") and db.get("host") and not _same(db, t):
            lock = db.get("lock") or {}
            key = (_host(db["host"]), db.get("port"), db.get("username"), db.get("password"), str(lock.get("type") or "REDIS").lower(),
                   lock.get("redisAddress"), lock.get("redisUsername"), lock.get("redisPassword"))
            seen.setdefault(key, []).append(inst["name"])
    own = (settings_of(cfg).get("own") or {}).get("port")
    return [dict(zip(("host", "port", "user", "password", "lock", "redis_address", "redis_username", "redis_password"), k), bots=v)
            for k, v in sorted(seen.items(), key=lambda x: -len(x[1])) if not (k[0] == "127.0.0.1" and k[1] == own)]


def _values(t):
    v = {"host": t["host"], "port": t["port"], "username": t["user"], "password": t["password"]}
    lock = {"type": t["lock"].upper()}
    if t["lock"] == "redis":
        lock.update(redisAddress=t["redis_address"], redisUsername=t["redis_username"], redisPassword=t["redis_password"])
    return v, lock


def set_bot(inst, t, on):
    """Make one bot record (or stop). A running bot gets it through its console, without a restart."""
    db, _ = _bot_db(inst)
    if db is None:
        raise ValueError("its settings can't be read")
    v, lock = _values(t) if on else ({}, {})
    typed = "type" in (db.get("lock") or {})
    if on and not typed:
        if t["lock"] != "redis":
            raise ValueError("this bot's version can't record without a Redis server")
        lock.pop("type")
    if M.instance_status(inst) == "running":
        send = lambda c: (M.send_command(inst, "database " + c), time.sleep(0.4))
        old = db.get("lock") or {}
        if on:
            blank = [k for k in ("redisUsername", "redisPassword") if k in lock and not lock[k] and old.get(k)]
            if blank:
                raise ValueError("stop it first: its Redis login has to be cleared")
            if db.get("enabled"):
                send("off")
            for k in ("host", "port", "username", "password"):
                send(f"{k} {v[k]}")
            for k, word in (("redisAddress", "address"), ("redisUsername", "username"), ("redisPassword", "password")):
                if lock.get(k):
                    send(f"redis {word} {lock[k]}")
            if typed:
                send("lock " + t["lock"])
        send("on" if on else "off")
        end = time.time() + 45
        while time.time() < end:
            now, _ = _bot_db(inst)
            if now and bool(now.get("enabled")) == on and (not on or _same(now, t)):
                return
            time.sleep(0.5)
        raise ValueError("it didn't take the settings, look at its console")
    text, _ = M.read_instance_config(inst)
    c = json.loads(text)
    c["database"].update(v, enabled=bool(on))
    c["database"].setdefault("lock", {}).update(lock)
    M.write_instance_config(inst, json.dumps(c, indent=2))


def _set_bots(cfg, names, t, on, step=None):
    """Set several bots, a few at a time. Returns {name: error}."""
    from concurrent.futures import ThreadPoolExecutor
    bad, done = {}, []

    def one(n):
        try:
            set_bot(cfg["by_name"][n], t, on)
        except Exception as e:
            bad[n] = str(e) or type(e).__name__
        done.append(n)
        if step:
            step(f"{len(done)} of {len(names)}")
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(one, names))
    return bad


def _say_bad(bad):
    if bad:
        raise ValueError("Not done: " + "; ".join(f"{n} ({e})" for n, e in sorted(bad.items())))


def bots_job(names, off):
    cfg = M.load_config(_CFG_PATH)
    t = target(settings_of(cfg))
    names, off = ([n for n in dict.fromkeys(x) if n in cfg["by_name"]] for x in (names, off))
    if names and not t:
        raise ValueError("Set up the database first.")
    if not names and not off:
        raise ValueError("Pick at least one bot.")
    if names:
        with Pg(t["host"], t["port"], t["user"], t["password"]):
            pass

    def work(step):
        step(0)
        bad = _set_bots(cfg, off, t, False, lambda n: step(0, n)) if off else {}
        if names:
            bad.update(_set_bots(cfg, names, t, True, lambda n: step(0, n)))
        _say_bad(bad)
    return _job("bots", "Setting up the bots", ["Give the bots their settings"], work)


def _recording(cfg, s):
    return [r["name"] for r in bot_rows(cfg, target(s)) if r["on"]]


def switch(on):
    """ABM's own server on or off. The bots that recorded are remembered."""
    cfg = M.load_config(_CFG_PATH)
    s = settings_of(cfg)
    own = s.get("own") or {}
    if s.get("use") != "own" or not own.get("user"):
        raise ValueError("ABM doesn't run a database here.")

    def work(step):
        step(0)
        if on:
            _own_folder(base_dir())
            _download(lambda note: step(0, note))
            start_server(own)
            _START.update(tries=0, next=0.0, error="")
            _change(lambda s: s["own"].update(on=True))
            step(1)
            _say_bad(_set_bots(cfg, [n for n in own.get("bots") or [] if n in cfg["by_name"]], target(s), True, lambda n: step(1, n)))
        else:
            bots = _recording(cfg, s)
            bad = _set_bots(cfg, bots, target(s), False, lambda n: step(0, n))
            step(1)
            _change(lambda s: s["own"].update(on=False, bots=bots))
            stop_server()
            _say_bad(bad)
    return _job("on" if on else "off", "Switching the database " + ("on" if on else "off"),
                ["Start the database", "Let the bots record again"] if on else ["Tell the bots to stop recording", "Stop the database"], work)


def change_login(user, password):
    _check_login(user, password)
    cfg = M.load_config(_CFG_PATH)
    s = settings_of(cfg)
    own = s.get("own") or {}
    if s.get("use") != "own" or not own.get("on"):
        raise ValueError("Switch the database on first.")
    bots = _recording(cfg, s)

    def work(step):
        step(0)
        with _admin(own) as db:
            set_login(db, user, password)
        new = _change(lambda s: s["own"].update(user=user, password=password))
        step(1)
        bad = _set_bots(cfg, bots, target(new), True, lambda n: step(1, n))
        if own["user"] != user and not bad:
            with _admin(own) as db:
                db.query("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = $1", own["user"])
                set_login(db, user, password, own["user"])
        _say_bad(bad)
    return _job("login", "Changing the login", ["Change it in the database", "Give it to the bots"], work)


def remove(word):
    """Delete ABM's own database for good."""
    if (word or "").strip().lower() != "delete":
        raise ValueError("Type delete to confirm.")
    cfg = M.load_config(_CFG_PATH)
    s = settings_of(cfg)

    def work(step):
        step(0)
        if s.get("use") == "own" and s["own"].get("user"):
            bad = _set_bots(cfg, _recording(cfg, s), target(s), False)
            _say_bad(bad)
        step(1)
        _change(lambda s: s.setdefault("own", {}).update(on=False))
        stop_server()
        if has_data():
            shutil.rmtree(_data_dir())
        _change(lambda s: (s.pop("own", None), s.get("use") == "own" and s.update(use="")))
    return _job("remove", "Deleting the database", ["Tell the bots to stop recording", "Delete the data"], work)


# ---------------------------------------------------------------------------
# what the page shows
# ---------------------------------------------------------------------------
_STATS = {"t": 0.0, "key": None, "v": None}


def _stats(t):
    """Rows and newest entry per table, size, and which bot writes what. Big tables are estimated."""
    key = (t["host"], t["port"], t["user"])
    if _STATS["key"] == key and time.time() - _STATS["t"] < 8:
        return _STATS["v"]
    with Pg(t["host"], t["port"], t["user"], t["password"]) as db:
        db.query("SET statement_timeout = '6s'")
        est = {r["relname"]: r["n"] for r in db.query(
            "SELECT relname, reltuples::bigint AS n FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'")}
        rows = []
        for table, (label, col) in TABLES.items():
            if table not in est:
                continue
            r = {"table": table, "label": label, "rows": est[table], "about": True, "last": None}
            try:
                if est[table] < 100_000:
                    r.update(rows=db.one(f"SELECT count(*) FROM {table}"), about=False)
                if col:
                    last = db.one(f"SELECT extract(epoch FROM {col}) FROM {table} ORDER BY {col} DESC LIMIT 1")
                    r["last"] = last and int(last)
            except PgError as e:
                r["error"] = str(e)
            rows.append(r)
        size, version = db.one("SELECT pg_database_size(current_database())"), db.one("SHOW server_version")
        writers = [r for r in db.query("SELECT DISTINCT ON (key) key, player_name, writing, extract(epoch FROM time) AS t "
                                       "FROM database_writers WHERE time > now() - interval '30 days' ORDER BY key, time DESC") if r["writing"]]
    v = {"tables": rows, "size": size, "version": version, "writers": sorted({w["player_name"] for w in writers if w["player_name"]})}
    _STATS.update(t=time.time(), key=key, v=v)
    return v


def status():
    job = json.loads(json.dumps(JOB))         # before the settings: "finished" must never come with old settings
    cfg = M.load_config(_CFG_PATH)
    s = settings_of(cfg)
    own, t = s.get("own") or {}, target(s)
    out = {"use": s.get("use") or "", "prepared": has_data() if own else False, "job": job, "can": True, "why_not": ""}
    if not own:
        try:
            _build()
        except ValueError as e:
            out.update(can=False, why_not=str(e))
    if t:
        out["at"] = {"host": t["host"], "port": t["port"], "user": t["user"], "database": DB, "lock": t["lock"]}
        out["on"] = s["use"] != "own" or bool(own.get("on"))
        if s["use"] == "own":
            out["folder"] = base_dir()
            try:
                out["free"] = shutil.disk_usage(base_dir()).free
            except OSError:
                pass
        if out["on"]:
            try:
                out["stats"] = _stats(t)
            except (OSError, PgError) as e:
                out["error"] = _START["error"] if s["use"] == "own" and _START["error"] else say_why(e)
        out["bots"] = bot_rows(cfg, t)
    out["found"] = [{k: f[k] for k in ("host", "port", "user", "lock", "bots")} for f in found_in_bots(cfg, t)]
    return out


def handle(cfg, path, p):
    """POST /api/database/<what>, admins only (checked by the caller). Returns (answer, http code)."""
    what = path[len("/api/database/"):]
    try:
        if what == "setup":
            if found_in_bots(cfg, None) and not p.get("anyway"):
                raise ValueError("Your bots already record to a database. Use that one.")
            setup(str(p.get("user") or "").strip(), str(p.get("password") or ""))
        elif what == "use":
            if p.get("from_bots"):
                found = found_in_bots(cfg, target(settings_of(cfg)))
                if not found:
                    raise ValueError("None of your bots records to a database.")
                p = found[0]
            try:
                e = _external(p)
            except PgError as x:
                return {"error": str(x), "no_tables": x.code == "no-tables"}, 400
            if settings_of(cfg).get("use") == "own" and (settings_of(cfg).get("own") or {}).get("on"):
                raise ValueError("Switch ABM's own database off first.")
            _change(lambda s: s.update(use="external", external=e))
        elif what == "forget":
            _change(lambda s: (s.pop("external", None), s.get("use") == "external" and s.update(use="")))
        elif what == "bots":
            bots_job(list(p.get("on") or []), list(p.get("off") or []))
        elif what in ("on", "off"):
            switch(what == "on")
        elif what == "login":
            change_login(str(p.get("user") or "").strip(), str(p.get("password") or ""))
        elif what == "remove":
            remove(str(p.get("confirm") or ""))
        elif what == "seen":
            global JOB
            if JOB and not JOB["running"]:
                JOB = None
        else:
            return {"error": "not found"}, 404
    except (ValueError, TypeError) as e:
        return {"error": str(e)}, 400
    except (OSError, PgError) as e:
        return {"error": say_why(e)}, 400
    _STATS["t"] = 0.0
    return {"ok": True, "status": status()}, 200


# ---------------------------------------------------------------------------
# keep it running
# ---------------------------------------------------------------------------
def _keep_running():
    s = _settings()
    own = s.get("own") or {}
    if s.get("use") != "own" or not own.get("on") or (JOB and JOB["running"]):
        return
    if is_up(own):
        _START.update(tries=0, next=0.0, error="")
        return
    now = time.time()
    if now < _START["next"]:
        return
    _START["tries"] += 1
    _START["next"] = now + min(600, 15 * 2 ** _START["tries"])
    try:
        _download(lambda note: None)
        start_server(own)
        print("[database] started")
        _START.update(tries=0, next=0.0, error="")
    except Exception as e:
        _START["error"] = str(e)
        print(f"[database] {e}")


def _loop():
    try:
        if _settings().get("prepare"):
            _change(lambda s: s.pop("prepare", None))
            if not has_data():
                prepare()
    except Exception as e:
        print(f"[database] prepare: {type(e).__name__}: {e}")
    while True:
        try:
            _keep_running()
        except Exception as e:
            print(f"[database] {type(e).__name__}: {e}")
        time.sleep(10)


def start(mgr, cfg_path):
    global M, _CFG_PATH, _THREAD
    M, _CFG_PATH = mgr, cfg_path
    if _THREAD is None:
        _THREAD = threading.Thread(target=_loop, name="database", daemon=True)
        _THREAD.start()
