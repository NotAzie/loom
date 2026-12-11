#!/usr/bin/env python3
"""Phase 2 measurement harness. Every number written here is measured, not estimated.

Usage:
  python measure.py quotas
  python measure.py burst <model> <n> [--delay 0]
  python measure.py files <model> <txt-path> <pdf-path>
  python measure.py needle <model> <depth-chars> [<depth-chars> ...]

Raw evidence is appended to state/phase2_raw.jsonl (one JSON object per request).
"""
import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import traceback

import loom_client as lc

ROOT = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(ROOT, "state", "phase2_raw.jsonl")


def emit(obj):
    with open(RAW, "a") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **obj}) + "\n")


def snapshot(client):
    return {
        qid: {"remaining": q.get("remaining"), "total": q.get("total"),
              "usage_percentage": q.get("usage_percentage"),
              "label": q.get("label"), "reset_time": q.get("reset_time"),
              "window": q.get("window"), "action_id": q.get("action_id")}
        for qid, q in client.quotas.items()
    }


def diff_quotas(before, after):
    out = {}
    for qid, a in after.items():
        b = before.get(qid)
        if b is None:
            continue
        if b.get("window") != a.get("window") or b.get("total") != a.get("total"):
            out[qid] = {"label": a["label"], "window_switch": True,
                        "before": {"remaining": b["remaining"], "total": b["total"], "window": b.get("window")},
                        "after": {"remaining": a["remaining"], "total": a["total"], "window": a.get("window")}}
            continue
        rem_delta = (b["remaining"] or 0) - (a["remaining"] or 0)
        pct_delta = (a["usage_percentage"] or 0) - (b["usage_percentage"] or 0)
        if rem_delta or pct_delta:
            out[qid] = {"label": a["label"], "credits_spent": rem_delta,
                        "usage_pct_delta": round(pct_delta, 4)}
    return out


async def one(client, prompt, model, label, **kw):
    t0 = time.time()
    timeout = kw.pop("timeout_s", 300)
    rec = {"label": label, "model": model, "prompt_chars": len(prompt)}
    try:
        out = await asyncio.wait_for(
            client.generate_content(prompt, model=model, **kw), timeout
        )
        rec["seconds"] = round(time.time() - t0, 2)
        rec["text"] = (out.text or "")[:600]
        rec["error_card"] = lc.is_error_text(out.text)
        rec["outcome"] = "error_card" if rec["error_card"] else "ok"
        if getattr(out, "thoughts", None):
            rec["thoughts_chars"] = len(out.thoughts)
    except Exception as e:
        rec["seconds"] = round(time.time() - t0, 2)
        rec["outcome"] = "exception"
        rec["error_type"] = type(e).__name__
        rec["error_str"] = (str(e) or type(e).__name__)[:800]
    emit(rec)
    return rec


async def cmd_quotas(_a):
    client = await lc.open_client(auto_refresh=False)
    try:
        snap = snapshot(client)
        print(json.dumps(snap, indent=2))
        emit({"kind": "quota_snapshot", "quotas": snap})
    finally:
        lc.persist(client)
        await client.close()


async def cmd_burst(a):
    client = await lc.open_client(auto_refresh=False)
    results = []
    before = snapshot(client)
    try:
        for i in range(a.n):
            if i and a.delay:
                await asyncio.sleep(a.delay)
            rec = await one(client, f"Reply with exactly BURST_{i}", a.model, f"burst_{i}",
                            timeout_s=a.timeout)
            rec["index"] = i
            results.append(rec)
            print(f"{i}: {rec['outcome']} {rec['seconds']}s {(rec.get('text') or rec.get('error_str') or '')[:70]!r}",
                  flush=True)
            if rec["outcome"] == "exception" and not a.keep_going:
                break
        try:
            await client._fetch_quota()
        except Exception:
            pass
        after = snapshot(client)
    finally:
        lc.persist(client)
        await client.close()
    lat = [r["seconds"] for r in results]
    summary = {
        "kind": "burst", "model": a.model, "requested": a.n, "completed": len(results),
        "quota_before": before, "quota_after": after,
        "quota_delta": diff_quotas(before, after),
        "first_failure_index": next((r["index"] for r in results if r["outcome"] != "ok"), None),
        "latency_s": {"min": min(lat), "median": statistics.median(lat), "max": max(lat),
                      "mean": round(statistics.mean(lat), 2)} if lat else None,
        "outcomes": [r["outcome"] for r in results],
    }
    emit(summary)
    print(json.dumps(summary, indent=2))


async def cmd_files(a):
    client = await lc.open_client(auto_refresh=False)
    try:
        for path in (a.txt, a.pdf):
            rec = await one(client, "In one sentence, what does this file say?",
                            a.model, f"file:{os.path.basename(path)}", files=[path])
            rec["file"] = path
            rec["file_bytes"] = os.path.getsize(path)
            print(json.dumps({k: rec.get(k) for k in
                              ("file", "file_bytes", "outcome", "seconds", "text", "error_str")}, indent=2))
    finally:
        lc.persist(client)
        await client.close()


def filler(n_chars, token):
    words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
    parts, total, i = [], 0, 0
    while total < n_chars:
        w = words[i % len(words)]
        parts.append(w)
        total += len(w) + 1
        i += 1
    body = " ".join(parts)
    if len(body) < 200:
        body = body + " " + token
    else:
        cut = len(body) // 2
        body = body[:cut] + f" {token} " + body[cut:]
    return body


async def cmd_needle(a):
    client = await lc.open_client(auto_refresh=False)
    try:
        chat = client.start_chat(model=a.model)
        token = "ZEPHYR-8842-QUARTZ"
        for depth in a.depths:
            body = filler(depth, token)
            t0 = time.time()
            rec = {"kind": "needle", "depth_chars": depth, "model": a.model}
            try:
                await asyncio.wait_for(chat.send_message(body + "\n\nReply with exactly OK."), a.timeout)
                rec["ingest_seconds"] = round(time.time() - t0, 2)
                t1 = time.time()
                out = await asyncio.wait_for(
                    chat.send_message("What was the planted token in the long message above? "
                                      "Reply with the token only."), a.timeout)
                text = out.text or ""
                rec.update({"recall_seconds": round(time.time() - t1, 2), "reply": text[:400],
                            "token_recalled": token in text,
                            "outcome": "ok" if not lc.is_error_text(text) else "error_card"})
            except Exception as e:
                rec.update({"outcome": "exception", "error_type": type(e).__name__,
                            "error_str": str(e)[:500]})
            emit(rec)
            print(json.dumps(rec, indent=2), flush=True)
            if rec["outcome"] != "ok":
                break
    finally:
        lc.persist(client)
        await client.close()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("quotas").set_defaults(fn=cmd_quotas)
    b = sub.add_parser("burst")
    b.add_argument("model"); b.add_argument("n", type=int); b.add_argument("--delay", type=float, default=0.0)
    b.add_argument("--keep-going", action="store_true", help="continue after a stall/timeout")
    b.add_argument("--timeout", type=float, default=300.0, help="per-call timeout seconds")
    b.set_defaults(fn=cmd_burst)
    f = sub.add_parser("files")
    f.add_argument("model"); f.add_argument("txt"); f.add_argument("pdf")
    f.set_defaults(fn=cmd_files)
    n = sub.add_parser("needle")
    n.add_argument("model"); n.add_argument("depths", type=int, nargs="+")
    n.add_argument("--timeout", type=float, default=300.0)
    n.set_defaults(fn=cmd_needle)
    a = ap.parse_args()
    try:
        asyncio.run(a.fn(a))
    except Exception:
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
