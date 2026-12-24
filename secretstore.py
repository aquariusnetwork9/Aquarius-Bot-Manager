"""Secrets at rest for Aquarius Bot Manager's own files (instances.json, nodes.json, fleet.json).

Passwords and tokens are encrypted with this machine's Windows DPAPI key when a file is saved and decrypted when it
is loaded, so the rest of the code only ever sees plain values. A copy of the file is useless on any other machine.
An encrypted value is stored as "dpapi:v1:<base64>". Machine scope: the service (SYSTEM) and an administrator's CLI
both read the same file; the file's permissions already keep other accounts out.

Not on Windows there is no DPAPI: values stay as they are, and the callers make the file readable by its owner only.

What counts as a secret: a non-empty string whose key ends in password / pass / pwd / token / secret / api_key
(Webshare API key, Discord board token, proxy passwords, node logins, tunnel tokens, ...). Hashes, salts and
fingerprints don't match. A bot's launch environment ("env") is never touched: the Windows launch helper reads it
straight from the file. Python 3.8+ stdlib only.
"""
import base64
import re
import sys
import threading

PREFIX = "dpapi:v1:"
SECRET_KEY_RE = re.compile(r"(password|passwd|pass|pwd|token|secret|api_?key)$", re.I)
SKIP_KEYS = ("env",)
_ENTROPY = b"Aquarius Bot Manager secrets v1"

_LOCK = threading.Lock()
_PLAIN = {}        # ciphertext -> plaintext (decrypt once per value)
_CIPHER = {}       # plaintext -> ciphertext (so an unchanged secret keeps the same text in the file)
_WARNED = set()


def available():
    return sys.platform == "win32"


def _dpapi(data, protect):
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b):
        buf = ctypes.create_string_buffer(b, len(b))
        return Blob(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    inp, _keep1 = blob(data)
    ent, _keep2 = blob(_ENTROPY)
    out = Blob()
    ui_forbidden, local_machine = 0x1, 0x4
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(inp), None, ctypes.byref(ent), None, None,
                                      ui_forbidden | local_machine, ctypes.byref(out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(inp), None, ctypes.byref(ent), None, None,
                                        ui_forbidden, ctypes.byref(out))
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI " + ("encrypt" if protect else "decrypt") + " failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def encrypt(value):
    """The stored form of a secret (unchanged when empty, already encrypted, or without DPAPI)."""
    if not available() or not isinstance(value, str) or not value or value.startswith(PREFIX):
        return value
    with _LOCK:
        c = _CIPHER.get(value)
    if c is None:
        try:
            c = PREFIX + base64.b64encode(_dpapi(value.encode("utf-8"), True)).decode("ascii")
        except Exception as e:                   # never block a save: keep it as it was and say so
            if "encrypt" not in _WARNED:
                _WARNED.add("encrypt")
                print(f"[secrets] couldn't encrypt a secret ({e}); it is saved unencrypted", file=sys.stderr)
            return value
        with _LOCK:
            if len(_CIPHER) > 4096:
                _CIPHER.clear()
                _PLAIN.clear()
            _CIPHER[value] = c
            _PLAIN[c] = value
    return c


def decrypt(value):
    """The plain form of a stored value. One that can't be decrypted (another machine's file) stays as it is, so
    saving the file again keeps it rather than wiping it."""
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return value
    with _LOCK:
        p = _PLAIN.get(value)
    if p is not None:
        return p
    try:
        if not available():
            raise OSError("DPAPI is only available on Windows")
        p = _dpapi(base64.b64decode(value[len(PREFIX):]), False).decode("utf-8")
    except Exception as e:
        if value not in _WARNED:
            _WARNED.add(value)
            print(f"[secrets] can't decrypt a stored secret ({e}); it was encrypted on another machine or "
                  f"account. Enter it again in the dashboard.", file=sys.stderr)
        return value
    with _LOCK:
        _PLAIN[value] = p
        _CIPHER[p] = value
    return p


def _is_secret(key, value):
    return isinstance(key, str) and isinstance(value, str) and bool(value) and bool(SECRET_KEY_RE.search(key))


def _walk(obj, fn):
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k in SKIP_KEYS:
                continue
            if isinstance(v, (dict, list)):
                _walk(v, fn)
            elif _is_secret(k, v):
                obj[k] = fn(v)
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                _walk(v, fn)


def encrypted_copy(obj):
    """A copy of a parsed config with every secret encrypted (the original is not changed)."""
    import json
    out = json.loads(json.dumps(obj))
    _walk(out, encrypt)
    return out


def decrypt_tree(obj):
    """Decrypt every stored secret in a parsed config, in place, and return it."""
    def walk(o):
        if isinstance(o, dict):
            for k, v in list(o.items()):
                if isinstance(v, (dict, list)):
                    walk(v)
                elif isinstance(v, str) and v.startswith(PREFIX):
                    o[k] = decrypt(v)
        elif isinstance(o, list):
            for i, v in enumerate(o):
                if isinstance(v, (dict, list)):
                    walk(v)
                elif isinstance(v, str) and v.startswith(PREFIX):
                    o[i] = decrypt(v)
    walk(obj)
    return obj


def status(obj):
    """(encrypted, plain, unreadable) counts of the secrets in a parsed config as stored."""
    counts = [0, 0, 0]

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in SKIP_KEYS:
                    continue
                if isinstance(v, (dict, list)):
                    walk(v)
                elif isinstance(v, str) and v.startswith(PREFIX):
                    counts[0 if decrypt(v) != v else 2] += 1
                elif _is_secret(k, v):
                    counts[1] += 1
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)
    return tuple(counts)
