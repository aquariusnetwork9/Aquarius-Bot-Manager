"""Build a 3D texture bundle (mcassets/<version>/) on this box with no command line: download that version's official
client + server jars from Mojang, find (or download) a Java new enough to run the server's data generator for the
block-state report, then bake with mcassets_build. Runs in a background thread; progress via status()."""
import glob
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
import zipfile

import mcassets_build

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "mcassets")
JAVA_DIR = os.path.join(ASSETS, "_java")
MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
UA = {"User-Agent": "AquariusBotManager"}
_LOCK = threading.Lock()
_STATE = {}


def status(version=None):
    with _LOCK:
        if version:
            return dict(_STATE.get(version) or {})
        return {k: dict(v) for k, v in _STATE.items()}


def _set(version, **kw):
    with _LOCK:
        _STATE.setdefault(version, {}).update(kw, at=time.time())


def built(version):
    d = os.path.join(ASSETS, version)
    return all(os.path.isfile(os.path.join(d, f)) for f in ("models.json", "textures.json", "blocks.json"))


def _get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return json.load(r)


def _download(url, path, version, label):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r, open(path, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
            got += len(b)
            if total:
                _set(version, step="Downloading %s… %d%%" % (label, got * 100 // total))


def _java_major(exe):
    try:
        out = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=30)
        m = re.search(r'version "(\d+)(?:\.(\d+))?', out.stderr + out.stdout)
        if not m:
            return 0
        major = int(m.group(1))
        return int(m.group(2) or 0) if major == 1 else major
    except (OSError, subprocess.SubprocessError):
        return 0


def _java_candidates():
    exe = "java.exe" if os.name == "nt" else "java"
    seen = []
    for p in [shutil.which("java"), os.path.join(os.environ.get("JAVA_HOME", ""), "bin", exe)]:
        if p and os.path.isfile(p):
            seen.append(p)
    pats = [os.path.join(JAVA_DIR, "*", "bin", exe), os.path.join(HERE, "runtime", "java", "*", "bin", exe)]
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
            if base:
                pats += [os.path.join(base, v, "*", "bin", exe) for v in ("Eclipse Adoptium", "Java", "Microsoft", "Zulu", "Amazon Corretto")]
    else:
        pats += ["/usr/lib/jvm/*/bin/java", "/opt/*/bin/java"]
    for pat in pats:
        seen += glob.glob(pat)
    out = []
    for p in seen:
        rp = os.path.realpath(p)
        if rp not in out:
            out.append(rp)
    return out


def _find_java(need, version):
    best = None
    for exe in _java_candidates():
        m = _java_major(exe)
        if m >= need and (best is None or m < best[1]):
            best = (exe, m)
    if best:
        return best[0]
    _set(version, step="Downloading Java %d (one time)…" % need)
    osn = "windows" if os.name == "nt" else ("mac" if sys.platform == "darwin" else "linux")
    mach = platform.machine().lower()
    arch = "aarch64" if mach in ("arm64", "aarch64") else "x64"
    url = "https://api.adoptium.net/v3/binary/latest/%d/ga/%s/%s/jre/hotspot/normal/eclipse" % (need, osn, arch)
    os.makedirs(JAVA_DIR, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        arc = os.path.join(tmp, "jre.zip" if osn == "windows" else "jre.tar.gz")
        _download(url, arc, version, "Java %d" % need)
        if arc.endswith(".zip"):
            with zipfile.ZipFile(arc) as z:
                z.extractall(JAVA_DIR)
        else:
            with tarfile.open(arc) as t:
                t.extractall(JAVA_DIR)
    for exe in _java_candidates():
        if exe.startswith(os.path.realpath(JAVA_DIR)) and _java_major(exe) >= need:
            if os.name != "nt":
                os.chmod(exe, 0o755)
            return exe
    raise RuntimeError("downloaded Java %d but couldn't run it" % need)


def _build(version):
    try:
        _set(version, state="running", step="Looking up %s…" % version, error="")
        man = _get_json(MANIFEST)
        ent = next((v for v in man["versions"] if v["id"] == version), None)
        if not ent:
            raise RuntimeError("Mojang has no version %s" % version)
        meta = _get_json(ent["url"])
        need = int((meta.get("javaVersion") or {}).get("majorVersion") or 21)
        with tempfile.TemporaryDirectory(dir=ASSETS) as tmp:
            client, server = os.path.join(tmp, "client.jar"), os.path.join(tmp, "server.jar")
            _download(meta["downloads"]["client"]["url"], client, version, "the %s client" % version)
            _download(meta["downloads"]["server"]["url"], server, version, "the %s server" % version)
            java = _find_java(need, version)
            _set(version, step="Listing every block state (Mojang's data generator)…")
            gen = os.path.join(tmp, "gen")
            r = subprocess.run([java, "-DbundlerMainClass=net.minecraft.data.Main", "-jar", server, "--reports", "--output", gen],
                               cwd=tmp, capture_output=True, text=True, timeout=900)
            report = os.path.join(gen, "reports", "blocks.json")
            if not os.path.isfile(report):
                raise RuntimeError("data generator failed: " + (r.stderr or r.stdout)[-300:])
            _set(version, step="Baking block models and textures…")
            out = os.path.join(tmp, "out")
            mcassets_build.main(client, report, out, version)
            import gzip
            for f in ("models.json", "textures.json"):
                with open(os.path.join(out, f), "rb") as a, gzip.open(os.path.join(out, f + ".gz"), "wb", 9) as b:
                    shutil.copyfileobj(a, b)
            dest = os.path.join(ASSETS, version)
            if os.path.isdir(dest):
                shutil.rmtree(dest + ".old", ignore_errors=True)
                os.replace(dest, dest + ".old")
            shutil.move(out, dest)
            shutil.rmtree(dest + ".old", ignore_errors=True)
        _set(version, state="done", step="Ready")
    except Exception as e:
        _set(version, state="error", step="", error=str(e)[:400])


def start(version):
    if not re.match(r"^\d+\.\d+(\.\d+)?$", version or ""):
        raise ValueError("bad version")
    with _LOCK:
        if (_STATE.get(version) or {}).get("state") == "running":
            return False
        _STATE[version] = {"state": "running", "step": "Starting…", "at": time.time()}
    os.makedirs(ASSETS, exist_ok=True)
    threading.Thread(target=_build, args=(version,), daemon=True, name="mcassets-" + version).start()
    return True
