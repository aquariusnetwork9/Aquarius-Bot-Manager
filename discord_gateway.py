"""Keeps the status-board bot "online" in Discord: a minimal Discord gateway client, stdlib only.

The board itself only needs Discord's REST API, but a bot shows as offline in the member list unless it holds a
gateway (websocket) connection. This opens one, identifies with no intents (it receives nothing but its own
session events), heartbeats, resumes after drops, and sets a "Watching ..." activity with the fleet counts.

One Gateway per token; discord_board.py starts, retargets and stops it from its loop.
"""
import base64
import hashlib
import json
import os
import random
import socket
import ssl
import struct
import threading
import time
import urllib.parse

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
DEFAULT_URL = "wss://gateway.discord.gg"
FATAL_CLOSE = {4004: "Discord refused the token (gateway close 4004)", 4010: "invalid shard (4010)",
               4011: "sharding required (4011)", 4012: "invalid gateway version (4012)",
               4013: "invalid intents (4013)", 4014: "disallowed intents (4014)"}


class _Closed(Exception):
    def __init__(self, code=None, reason=""):
        super().__init__("closed %s %s" % (code, reason))
        self.code, self.reason = code, reason


class _WS:
    """Just enough RFC 6455 for Discord: client text frames (masked), ping/pong, close, fragmented messages."""

    def __init__(self, url, ua, stop, timeout=15):
        u = urllib.parse.urlsplit(url)
        secure = u.scheme == "wss"
        host, port = u.hostname, u.port or (443 if secure else 80)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        raw = socket.create_connection((host, port), timeout=timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if secure else raw
        self.stop, self._send_lock, self._buf = stop, threading.Lock(), b""
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nUser-Agent: %s\r\n\r\n" % (path, host, key, ua))
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise _Closed(None, "no handshake reply")
            head += chunk
            if len(head) > 65536:
                raise _Closed(None, "handshake reply too long")
        head, self._buf = head.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            raise _Closed(None, "handshake refused: " + lines[0])
        want = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
        hdrs = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
        if hdrs.get("sec-websocket-accept") != want:
            raise _Closed(None, "bad handshake accept")
        self.sock.settimeout(2.0)

    def _exact(self, n):
        while len(self._buf) < n:
            try:
                chunk = self.sock.recv(max(4096, n - len(self._buf)))
            except socket.timeout:
                if self.stop.is_set():
                    raise _Closed(None, "stopping")
                continue
            if not chunk:
                raise _Closed(None, "connection dropped")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _frame(self, op, data):
        n = len(data)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", n)
        mask = os.urandom(4)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        with self._send_lock:
            self.sock.sendall(head + mask + body)

    def send_json(self, obj):
        self._frame(0x1, json.dumps(obj, separators=(",", ":")).encode())

    def recv_json(self):
        parts, first = [], None
        while True:
            b0, b1 = self._exact(2)
            fin, op, n = b0 & 0x80, b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._exact(8))[0]
            mask = self._exact(4) if b1 & 0x80 else None
            data = self._exact(n) if n else b""
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 0x9:                                  # ping
                self._frame(0xA, data)
                continue
            if op == 0xA:                                  # pong
                continue
            if op == 0x8:                                  # close
                code = struct.unpack("!H", data[:2])[0] if len(data) >= 2 else None
                raise _Closed(code, data[2:].decode("utf-8", "replace"))
            if op in (0x1, 0x2):
                first, parts = op, [data]
            elif op == 0x0:
                parts.append(data)
            if fin and first is not None:
                return json.loads(b"".join(parts).decode("utf-8"))

    def close(self, code=1000):
        try:
            self._frame(0x8, struct.pack("!H", code))
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


class Gateway:
    """state: "connecting" | "online" | "stopped" | "error"; error: owner-readable text when it gave up."""

    def __init__(self, token, url_fn, ua, log=print):
        self.token, self._url_fn, self._ua, self._log = token, url_fn, ua, log
        self.state, self.error, self.since = "connecting", "", None
        self._stop = threading.Event()
        self._ws = None
        self._seq = None
        self._session = None
        self._resume_url = None
        self._activity = None
        self._acked = True
        self._was_ready = False
        self._thread = threading.Thread(target=self._run, name="discord-gateway", daemon=True)
        self._thread.start()

    # ---- control
    def stop(self):
        self._stop.set()
        ws = self._ws
        if ws:
            ws.close(1000)
        self.state = "stopped"

    def alive(self):
        return self._thread.is_alive()

    def set_activity(self, text):
        """'Watching <text>' under the bot's name. Sent only when it changes (Discord allows 5 updates / 20 s)."""
        text = (text or "")[:120]
        if text == self._activity:
            return
        self._activity = text
        ws = self._ws
        if ws and self.state == "online":
            try:
                ws.send_json({"op": 3, "d": self._presence()})
            except Exception:
                pass

    def _presence(self):
        acts = [{"name": self._activity, "type": 3}] if self._activity else []
        return {"since": None, "activities": acts, "status": "online", "afk": False}

    # ---- connection loop
    def _run(self):
        delay = 1.0
        while not self._stop.is_set():
            self._was_ready = False
            try:
                self._session_once()
            except _Closed as e:
                if self._stop.is_set():
                    break
                if e.code in FATAL_CLOSE:
                    self.state, self.error = "error", FATAL_CLOSE[e.code]
                    self._log("[discord] gateway: %s - not reconnecting" % self.error)
                    return
                if e.code in (4007, 4009) or e.code == 1000:   # bad seq / session timed out: start fresh
                    self._session = self._seq = self._resume_url = None
            except Exception as e:
                if self._stop.is_set():
                    break
                self._log("[discord] gateway: %s: %s" % (type(e).__name__, e))
            finally:
                ws, self._ws = self._ws, None
                if ws:
                    ws.close(4000 if self._session else 1000)    # non-1000 keeps the session resumable
            if self._stop.is_set():
                break
            self.state = "connecting"
            delay = 1.0 if self._was_ready else min(60.0, delay * 2)
            self._stop.wait(delay + random.random())
        self.state = "stopped"

    def _session_once(self):
        """One websocket connection. Returns True if it got to READY/RESUMED before dropping."""
        base = self._resume_url or self._url_fn() or DEFAULT_URL
        url = base.rstrip("/") + "/?v=10&encoding=json"
        ws = self._ws = _WS(url, self._ua, self._stop)
        hello = ws.recv_json()
        if hello.get("op") != 10:
            raise _Closed(None, "expected HELLO")
        interval = hello["d"]["heartbeat_interval"] / 1000.0
        self._acked = True
        hb = threading.Thread(target=self._beat, args=(ws, interval), name="discord-heartbeat", daemon=True)
        hb.start()
        if self._session and self._seq is not None:
            ws.send_json({"op": 6, "d": {"token": self.token, "session_id": self._session, "seq": self._seq}})
        else:
            ws.send_json({"op": 2, "d": {"token": self.token, "intents": 0,
                                         "properties": {"os": "windows" if os.name == "nt" else "linux",
                                                        "browser": "aquarius-bot-manager",
                                                        "device": "aquarius-bot-manager"},
                                         "presence": self._presence()}})
        got_ready = False
        while not self._stop.is_set():
            msg = ws.recv_json()
            op = msg.get("op")
            if msg.get("s") is not None:
                self._seq = msg["s"]
            if op == 0:
                t = msg.get("t")
                if t == "READY":
                    d = msg.get("d") or {}
                    self._session = d.get("session_id")
                    self._resume_url = d.get("resume_gateway_url")
                if t in ("READY", "RESUMED"):
                    got_ready = self._was_ready = True
                    self.state, self.error, self.since = "online", "", time.time()
                    if t == "RESUMED" and self._activity:
                        ws.send_json({"op": 3, "d": self._presence()})
            elif op == 11:
                self._acked = True
            elif op == 1:
                ws.send_json({"op": 1, "d": self._seq})
            elif op == 7:                                   # Discord asks us to reconnect + resume
                raise _Closed(4000, "reconnect requested")
            elif op == 9:                                   # invalid session
                if not (msg.get("d") is True):
                    self._session = self._seq = self._resume_url = None
                self._stop.wait(1 + random.random() * 4)
                raise _Closed(4000, "invalid session")
        return got_ready

    def _beat(self, ws, interval):
        wait = interval * random.random()
        while not self._stop.wait(wait):
            if ws is not self._ws:
                return
            if not self._acked:                            # zombie connection: drop it and resume
                self._log("[discord] gateway: no heartbeat ack, reconnecting")
                try:
                    ws.sock.close()
                except Exception:
                    pass
                return
            self._acked = False
            try:
                ws.send_json({"op": 1, "d": self._seq})
            except Exception:
                return
            wait = interval
