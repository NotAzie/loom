#!/usr/bin/env python3
"""One-time cookie extraction over CDP from the dedicated Chromium profile.

Connects to the running Chromium (--remote-debugging-port=9222), reads cookies
for google.com from the gemini.google.com tab, and writes state/cookies.json.
Never prints cookie values.
"""
import asyncio
import json
import os
import stat
import urllib.request

import websockets
from websockets.sync.client import connect

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "state", "cookies.json")
WANT = ("__Secure-1PSID", "__Secure-1PSIDTS")


def page_ws():
    with urllib.request.urlopen("http://127.0.0.1:9222/json/list", timeout=5) as r:
        tabs = json.load(r)
    for t in tabs:
        if t.get("type") == "page" and "gemini.google.com" in t.get("url", ""):
            return t["webSocketDebuggerUrl"]
    return None


def main():
    ws_url = page_ws()
    if not ws_url:
        raise SystemExit("no gemini.google.com tab found")

    with connect(ws_url, max_size=None, open_timeout=10) as ws:
        ws.send(json.dumps({"id": 1, "method": "Network.enable", "params": {}}))
        while True:
            msg = json.loads(ws.recv(timeout=10))
            if msg.get("id") == 1:
                break
        ws.send(json.dumps({"id": 2, "method": "Network.getAllCookies", "params": {}}))
        while True:
            msg = json.loads(ws.recv(timeout=10))
            if msg.get("id") == 2:
                break

    cookies = msg["result"]["cookies"]
    found = {c["name"]: c["value"] for c in cookies if "google.com" in c.get("domain", "")}

    missing = [n for n in WANT if n not in found]
    if missing:
        print(f"NOT_LOGGED_IN missing={missing} (cookies seen on google.com: "
              f"{sorted(found)}) ")
        raise SystemExit(2)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    fd = os.open(OUT, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(found, f, indent=2)
    os.chmod(OUT, stat.S_IRUSR | stat.S_IWUSR)
    print(f"OK wrote state/cookies.json; {len(found)} cookies, " +
          ", ".join(f"{k}=len({len(found[k])})" for k in WANT))


if __name__ == "__main__":
    main()
