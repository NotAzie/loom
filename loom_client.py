"""Shared client plumbing for loom.

Why this exists: the vendored CLI only forwards __Secure-1PSID/__Secure-1PSIDTS
and GeminiClient ignores its `cookies=` kwarg, so the full .google.com session
jar must be applied via the `client.cookies` setter. Verified 2026-12-11:
2-cookie auth is redirected to accounts.google.com; full jar reaches the app.
"""
import asyncio
import json
import os

from gemini_webapi import GeminiClient
from gemini_webapi.constants import AccountStatus

ROOT = os.path.dirname(os.path.abspath(__file__))
COOKIE_PATH = os.path.join(ROOT, "state", "cookies.json")
ERR_MARKERS = (
    "I encountered an error doing what you asked",
    "I'm having a hard time fulfilling your request",
    "من فقط مدل زبان هستم",
)


def load_jar(path=COOKIE_PATH):
    data = json.load(open(path))
    return data.get("cookies", data)


def save_jar(jar, path=COOKIE_PATH):
    tmp = path + ".tmp"
    payload = {"updated_at": __import__("datetime").datetime.now().astimezone().isoformat(),
               "cookies": dict(sorted(jar.items()))}
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


async def open_client(auto_refresh=True, timeout=120.0, refresh_interval=600.0):
    jar = load_jar()
    client = GeminiClient(jar["__Secure-1PSID"], jar["__Secure-1PSIDTS"])
    client.cookies = jar  # full jar: required since the 2026-12 build
    await asyncio.wait_for(
        client.init(auto_refresh=auto_refresh, timeout=timeout,
                    refresh_interval=refresh_interval),
        timeout,
    )
    # init() succeeds even when the session is dead: it logs UNAUTHENTICATED and
    # carries on in guest mode. Verified 2026-12-12 with a garbage jar. Without this
    # check the failure only surfaces much later as an error card, so recovery would
    # never trigger.
    status = getattr(client, "account_status", None)
    if status is not None and status != AccountStatus.AVAILABLE:
        try:
            await client.close()
        except Exception:
            pass
        if status == AccountStatus.UNAUTHENTICATED:
            from gemini_webapi.exceptions import AuthError
            raise AuthError("session unauthenticated after init (cookies expired or revoked)")
        raise RuntimeError(f"account status {status.name}: not a cookie problem")
    return client


def jar_dict(client):
    out = {}
    for c in client.cookies.jar:
        name, value = getattr(c, "name", None), getattr(c, "value", None)
        if isinstance(name, str) and isinstance(value, str) and value:
            out[name] = value
    return out


def persist(client, path=COOKIE_PATH):
    """Merge the session jar over the stored jar. Never drops auth cookies:
    after a guest fallback the live jar only holds 5 anonymous cookies."""
    old = load_jar(path)
    merged = dict(old)
    merged.update(jar_dict(client))
    save_jar(merged, path)
    return sorted(k for k in merged if merged[k] != old.get(k))


def is_error_text(text):
    return any(m in (text or "") for m in ERR_MARKERS)


async def ask(prompt, model="gemini-auto", retries=2, call_timeout=90.0):
    """One prompt -> (text, meta). Retries transient error cards (issue #364)."""
    client = await open_client(auto_refresh=True)
    attempts = []
    changed = []
    try:
        text = None
        for i in range(retries + 1):
            try:
                out = await asyncio.wait_for(
                    client.generate_content(prompt, model=model), call_timeout
                )
                text = out.text or ""
            except asyncio.TimeoutError:
                attempts.append({"attempt": i + 1, "outcome": "timeout"})
                continue
            except Exception as e:
                import auth_recovery as ar
                if ar.is_auth_error(e):
                    # cookies rotated or expired: recover, then retry this attempt slot
                    attempts.append({"attempt": i + 1, "outcome": "auth",
                                     "error": str(e)[:200]})
                    try:
                        await client.close()
                    except Exception:
                        pass
                    client = await ar.recover()  # raises AuthExpired if hopeless
                    continue
                attempts.append({"attempt": i + 1, "outcome": "transport_error",
                                 "error": str(e)[:200]})
                continue
            attempts.append({"attempt": i + 1, "outcome": "error_card" if is_error_text(text) else "ok"})
            if not is_error_text(text):
                break
        changed = persist(client)
        return text, {"attempts": attempts, "changed": changed}
    finally:
        await client.close()
