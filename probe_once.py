#!/usr/bin/env python3
"""Phase 1 probe: one authenticated library call with auto_refresh enabled."""
import asyncio
import time

import loom_client as lc


async def main():
    t0 = time.time()
    client = await lc.open_client(auto_refresh=True)
    try:
        out = await client.generate_content("Reply with exactly: PROBE_OK", model="gemini-auto")
        print(f"model=gemini-auto elapsed={time.time() - t0:.1f}s")
        print(out.text)
    finally:
        lc.persist(client)
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
