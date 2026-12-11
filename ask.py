#!/usr/bin/env python3
"""ask.py "<prompt>" [--model M] [--timeout S] [--retries N]

Exit codes: 0 = clean reply, 2 = error-card after retries, 3 = auth/transport failure.
"""
import argparse
import asyncio
import json
import sys

import loom_client as lc


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt")
    ap.add_argument("--model", default="gemini-auto")
    ap.add_argument("--timeout", type=float, default=90.0)
    ap.add_argument("--retries", type=int, default=2)
    a = ap.parse_args()

    try:
        text, meta = await lc.ask(a.prompt, model=a.model, retries=a.retries,
                                  call_timeout=a.timeout)
    except Exception as e:
        print(f"ASK_FAILED {type(e).__name__}: {e}", file=sys.stderr)
        return 3

    print(f"cookies_rewritten changed={meta['changed']}", file=sys.stderr)
    print(f"meta {json.dumps(meta['attempts'])}", file=sys.stderr)
    print(text)
    return 0 if text and not lc.is_error_text(text) else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
