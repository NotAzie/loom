#!/usr/bin/env python3
"""Phase 2 item 5: cookie lifetime probe.

Runs one cheap authenticated request every --interval seconds and records
whether auth still works, the exact failure signature when it breaks, and how
long from start to first auth failure. Appends to state/cookie_lifetime.jsonl.

This is a long-running observation, not a one-shot test:
    nohup .venv/bin/python monitor_auth.py --interval 1800 > logs/auth_monitor.out 2>&1 &
"""
import argparse
import asyncio
import json
import os
import time
import traceback

import loom_client as lc

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "state", "cookie_lifetime.jsonl")
START = time.time()


def emit(obj):
    with open(OUT, "a") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                            "elapsed_s": round(time.time() - START, 1), **obj}) + "\n")


async def probe(n):
    rec = {"event": "probe", "n": n}
    try:
        client = await lc.open_client(auto_refresh=True)
        try:
            out = await asyncio.wait_for(
                client.generate_content("Reply with exactly PING", model="gemini-auto"), 300
            )
            text = out.text or ""
            rec["outcome"] = "auth_ok" if not lc.is_error_text(text) else "error_card"
            rec["reply"] = text[:120]
            rec["status"] = client.account_status.name if hasattr(client, "account_status") else None
            lc.persist(client)
        finally:
            await client.close()
    except Exception as e:
        rec["outcome"] = "auth_failure"
        rec["error_type"] = type(e).__name__
        rec["error_str"] = (str(e) or type(e).__name__)[:600]
        rec["traceback_tail"] = traceback.format_exc().splitlines()[-1]
    emit(rec)
    print(json.dumps(rec), flush=True)
    return rec


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=1800.0, help="seconds between probes")
    ap.add_argument("--max", type=int, default=0, help="stop after N probes (0 = forever)")
    ap.add_argument("--stop-on-failure", action="store_true")
    a = ap.parse_args()

    n = 0
    while True:
        n += 1
        rec = await probe(n)
        if rec["outcome"] == "auth_failure" and a.stop_on_failure:
            emit({"event": "stopped", "reason": "auth_failure", "probes": n})
            return
        if a.max and n >= a.max:
            emit({"event": "stopped", "reason": "max_probes", "probes": n})
            return
        await asyncio.sleep(a.interval)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        emit({"event": "stopped", "reason": "interrupt"})
