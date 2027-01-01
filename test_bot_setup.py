"""Checks for bot_setup.py: questions, sign-in links, saving settings. No bot and no internet needed.
  python test_bot_setup.py"""
import datetime
import json
import os
import tempfile

import bot_setup as B
from schema import SCHEMA

bad = 0


def ck(name, ok, got=None):
    global bad
    bad += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  -> {got!r}"))


def at(secs, tag, msg, pre=""):
    return pre + (datetime.datetime.now() - datetime.timedelta(seconds=secs)).strftime("[%Y/%m/%d %H:%M:%S]") + f" [{tag}] [INFO] {msg}"


# ---- what a launcher asks ----
q = B.question("launch_config.json not found\nRunning setup...\n\nconfig.json already exists, overwrite and continue anyway? (y/n)\n> ")
ck("yes/no question", q and q["text"].endswith("continue anyway?") and [o["send"] for o in q["options"]] == ["y", "n"], q)
q = B.question("\nSelect a ZenithProxy platform: (1/2)\nMore info: https://wiki.2b2t.vc/Setup/#release-channels\n1. java\n2. linux (Recommended)\n> ")
ck("numbered question", q and [(o["label"], o["send"]) for o in q["options"]] == [("java", "1"), ("linux (Recommended)", "2")], q)
q = B.question("> Invalid port number. Must be between 1 and 65535\nSelect the port ZenithProxy will be hosted on.\n"
               "If you are unsure, press enter to select a random port.\n> ")
ck("press Enter, after a wrong answer", q and q["options"] == [{"label": "Press Enter", "send": ""}] and q["error"].startswith("Invalid port"), q)
q = B.question("\nEnter Discord bot token:\n> ")
ck("typed answer", q and q["options"] == [] and q["text"] == "Enter Discord bot token:", q)
ck("a running bot's own prompt is no question", B.question(at(5, "Proxy", "ZenithProxy started!", ">   ") + "\n\nUse what? (y/n)\n> ") is None)
ck("downloading is no question", B.question("Installing dependencies...\nDownloading version 3.8.4") is None)
W = "launch_config.json written successfully!\r\n\r\nconfig.json already exists, overwrite and continue anyway? (y/n)\r\n"
ck("Windows: waiting, answered, next one", B.question(W, True) and not B.question(W + "> \r\n", True)
   and B.question(W + "> \r\nEnable Discord bot? (y/n)\r\n", True)["text"] == "Enable Discord bot?")
q = B.question("> Invalid port number. Must be between 1 and 65535\nSelect the port ZenithProxy will be hosted on.\nIf you are unsure, press enter to select a random port.\n", True)
ck("Windows: after a wrong answer", q and q["error"].startswith("Invalid port") and q["options"][0]["send"] == "", q)
ck("Windows: downloading is no question", B.question("Loaded launch_config.json successfully\nDownloading version 3.8.4\n", True) is None)
q = B.question("ZenithProxy Launcher Initializing...\nPython Version: 3.15.2\nLoaded launch_config.json successfully\nCRITICAL: Invalid system for release channel: linux.1.21.4\nRun setup? (y/n)\n> ")
ck("start-up lines are not part of the question", q and q["text"] == "CRITICAL: Invalid system for release channel: linux.1.21.4 Run setup?" and len(q["options"]) == 2, q)
ck("empty console", B.question("") is None and B.question(None) is None)

# ---- sign-in links ----
L = "Login Here: https://www.microsoft.com/link?otc=ABCD1234 with code: ABCD1234"
s = B.sign_in(at(60, "Auth", L, ">   ") + "\n> ")
ck("open sign-in", s and s["code"] == "ABCD1234" and s["url"].endswith("otc=ABCD1234") and 58 <= s["age"] <= 62, s)
ck("a code said in chat is ignored", B.sign_in(at(3, "Chat", "<Someone> " + L)) is None and B.sign_in("<Someone> [Auth] " + L) is None
   and B.sign_in(at(3, "Chat", "<x> " + at(1, "Auth", L))) is None)
ck("another site is ignored", B.sign_in(at(3, "Auth", "Login Here: https://microsoft.com.evil.example/link with code: AB")) is None)
ck("run out after 15 minutes", B.sign_in(at(901, "Auth", L)) is None and B.sign_in(at(901, "Auth", L), open_only=False)["age"] >= 900)
ck("gone once signed in", B.sign_in(at(60, "Auth", L) + "\n" + at(5, "Auth", "Logged in as Steve [x].")) is None)
ck("the newest one wins", B.sign_in(at(60, "Auth", L) + "\n" + at(5, "Auth", L.replace("ABCD1234", "NEW99")))["code"] == "NEW99")

# ---- saving ----
base = {"a": {"on": False, "n": 20.0, "l": [1.0, 2]}, "b": "x", "gone": 1}
new = json.loads('{"a":{"on":true,"n":20,"l":[1,2],"more":{"k":5}},"b":"x"}')
chs = B.changes(base, new)
ck("only real changes", [(".".join(p), v if v is not B._GONE else "GONE") for p, v in chs] == [("a.on", True), ("a.more", {"k": 5}), ("gone", "GONE")], chs)
file_now = {"a": {"on": False, "n": 7, "l": [1]}, "b": "changed by the bot", "gone": 1, "new": 3}
ck("what the bot changed meanwhile stays", B.apply_changes(file_now, chs) ==
   {"a": {"on": True, "n": 7, "l": [1], "more": {"k": 5}}, "b": "changed by the bot", "new": 3}, file_now)
ck("true is not 1", len(B.changes({"a": 1}, {"a": True})) == 1)
ck("nothing changed", B.changes(base, json.loads(json.dumps(base))) == [])

# ---- reset ----
old = {"authentication": {"username": "Steve"}, "client": {"server": {"address": "x"}, "extra": {"autoEat": {"enabled": False}}},
       "server": {"bind": {"port": 1}, "ping": {"enabled": False}, "extra": {"whitelist": {"enable": True}, "timeout": {}}}}
ck("reset keeps login, server, port, whitelist only", B.defaults_keeping(old) == {
    "authentication": {"username": "Steve"}, "client": {"server": {"address": "x"}},
    "server": {"bind": {"port": 1}, "extra": {"whitelist": {"enable": True}}}}, B.defaults_keeping(old))

# ---- a new ZenithProxy bot ----
with tempfile.TemporaryDirectory() as d:
    cpu, full = os.path.join(d, "cpuinfo"), "popcnt sse4_1 sse4_2 ssse3 avx avx2 bmi1 bmi2 fma"
    for flags, libc, want in ((full, "2.39", ""), (full, "2.31", "glibc 2.31"), (full.replace(" avx ", " "), "2.39", "AVX"), ("", "2.39", "AVX")):
        with open(cpu, "w") as f:
            f.write("processor\t: 0\nflags\t\t: " + flags + "\n")
        got = B.native_problem(cpu, libc); ck("native build: " + (want or "fine"), (want in got) if want else got == "", got)
    os.remove(cpu)
    ck("launcher file", B.seed_zenith_launcher(d, "26.4.1") == "java.26.4.1" and B._read_json(os.path.join(d, "launch_config.json"))["repo_owner"] == "rfresh2")
    ck("an existing one is left alone", B.seed_zenith_launcher(d, "1.21.4") is None and B._read_json(os.path.join(d, "launch_config.json"))["release_channel"] == "java.26.4.1")
    try:
        B.seed_zenith_launcher(d, "1.21.4; rm"); ck("odd version refused", False)
    except ValueError:
        ck("odd version refused", True)
    B._write_json(os.path.join(d, "config.json"), {"server": {"bind": {"port": 5}}}); B.seed_no_browser(d)
    ck("no browser, port kept", B._read_json(os.path.join(d, "config.json")) == {"server": {"bind": {"port": 5}}, "authentication": {"openBrowserOnLogin": False}})
    B.set_bridge(d, True, 3001); B.set_bridge(d, False)
    ck("plugin settings", B.bridge_config(d) == {"enabled": False, "bindHost": "127.0.0.1", "port": 3001, "control": True}, B.bridge_config(d))

ck("settings list: modules sit under client.extra", all(p.split(".")[0] in ("client", "server", "discord", "notifications") for g in SCHEMA.values() for p in g))
print("all good" if not bad else f"{bad} failed")
raise SystemExit(bool(bad))
