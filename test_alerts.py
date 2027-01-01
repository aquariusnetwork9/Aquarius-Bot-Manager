"""Checks for the bots' own alerts: who gets what, and what a running bot is told. No bot and no internet needed.
  python test_alerts.py"""
import json
import os
import tempfile

import manager as M

bad = 0


def ck(name, ok, got=None):
    global bad
    bad += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  -> {got!r}"))


URL = "http://127.0.0.1:8765/api/notify/relay/b/T"
on = {"enabled": True, "token": "T"}
R, S = ("notifications", "ntfy", "relay"), ("notifications", "ntfy", "server")
ck("a fresh bot gets the address", M.relay_changes(on, {"server": "https://x", "relay": ""}, URL) == [(R, URL)])
ck("nothing to do once it has it", M.relay_changes(on, {"server": "https://x", "relay": URL}, URL) == [])
ck("switched off: taken back", M.relay_changes({"enabled": False}, {"server": "https://x", "relay": URL}, URL) == [(R, "")])
ck("an old version can't", M.relay_changes(on, {"server": "https://x"}, URL) is None)
old = {"server": "http://127.0.0.1:8765/api/notify/relay/b/T", "relay": ""}
ck("a redirected bot gets its own server back", M.relay_changes(dict(on, orig_server="https://mine"), old, URL) == [(R, URL), (S, "https://mine")])

with tempfile.TemporaryDirectory() as d:
    every = {k: True for k, *_ in M.NOTIFY_EVENT_CATALOG["proxy"]}
    cfg = {"instances": [{"name": "b", "dir": d, "launch_cmd": "x"}], "settings": {
        "owner_notification_prefs": {"personal_topic": "me", "bots": {"b": {"proxy": every}}},
        "notifications": {"ntfy": {"server": "https://n", "topic": "fleet"}}}}
    path = os.path.join(d, "instances.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    sent = []
    M._ntfy_send_raw = lambda *a: sent.append(a)

    def fan(body, relay=on):
        sent.clear()
        M._relay_notify_fanout(path, "b", relay, body)
        return list(sent)
    for k in every:
        got = fan({"event": k, "title": "t", "message": "m", "priority": 4, "tags": ["a", "b"]})
        ck(f"{k} arrives", got == [("https://n", "me", "[b] t", "m", 4, "a,b")], got)
    ck("jobs aren't sent twice", fan({"event": "jobFinished", "title": "t"}) == [])
    got = fan({"topic": "own", "title": "Disconnected", "message": "m"}, dict(on, orig_server="https://mine"))
    ck("an old bot's disconnect, by its title", [g[:2] for g in got] == [("https://mine", "own"), ("https://n", "me")], got)
    ck("odd input is survived", fan({"event": 5, "priority": "x", "tags": "y"}) == [])

ck("players on a share can't change or read the address", M.control_post_touches_secret(b'{"path":"notifications.ntfy.relay"}')
   and M.redact_secrets({"notifications": {"ntfy": {"relay": URL}}})["notifications"]["ntfy"]["relay"] == "")
print("FAILED" if bad else "all good")
raise SystemExit(bool(bad))
