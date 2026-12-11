"""Mid-run cookie-expiry recovery.

Auth can fail partway through a long run: __Secure-1PSIDTS rotates, and an in-memory
jar that was fine an hour ago gets rejected. A 50-cycle run must not die for that.

Recovery ladder:
  1. rebuild the client from state/cookies.json — another process (ask.sh, the
     monitor, or a human) may already have refreshed it;
  2. if the jar on disk has not changed, wait for it to change, polling up to
     `max_wait_s`, and rebuild again the moment it does;
  3. if nothing changes in time, mark state/AUTH_REQUIRED and raise AuthExpired so
     the supervisor can save a checkpoint and exit cleanly instead of crashing
     mid-cycle with a traceback.

Every attempt and outcome is appended to state/auth_recovery.jsonl.
"""
import asyncio
import json
import os
import time

from gemini_webapi.exceptions import APIError, AuthError

import loom_client as lc

AUTH_REQUIRED = os.path.join(lc.ROOT, "state", "AUTH_REQUIRED")
AUTH_LOG = os.path.join(lc.ROOT, "state", "auth_recovery.jsonl")

_MSG_MARKERS = ("unauthorized", "authentication", "auth error", "not logged in",
                "invalid cookie", "cookie", "403", "401", "sign in")


class AuthExpired(Exception):
    """Cookies are dead and no fresh jar appeared in time."""


def is_auth_error(exc):
    """True when the failure is about credentials rather than content or transport."""
    if isinstance(exc, AuthError):
        return True
    code = getattr(exc, "status_code", None)
    if code in (401, 403):
        return True
    if isinstance(exc, APIError) and "401" in str(exc):
        return True
    msg = str(exc).lower()
    return any(m in msg for m in _MSG_MARKERS)


def jar_state(path=lc.COOKIE_PATH):
    """(mtime, size) of the stored jar: changes when someone refreshes it."""
    try:
        st = os.stat(path)
        return (st.st_mtime, st.st_size)
    except OSError:
        return (0, 0)


def note(event):
    os.makedirs(os.path.dirname(AUTH_LOG), exist_ok=True)
    event = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}
    with open(AUTH_LOG, "a") as f:
        f.write(json.dumps(event) + "\n")
    return event


def _mark_required(reason):
    with open(AUTH_REQUIRED, "w") as f:
        f.write(f"cookies unusable at {time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n{reason}\n"
                "Refresh state/cookies.json, then re-run the supervisor with --resume.\n")


def _clear_required():
    try:
        os.remove(AUTH_REQUIRED)
    except OSError:
        pass


def _default_wait():
    """How long to wait for a refreshed cookies.json. Override with LOOM_AUTH_MAX_WAIT."""
    try:
        return float(os.environ.get("LOOM_AUTH_MAX_WAIT", "900"))
    except ValueError:
        return 900.0


async def recover(max_wait_s=None, poll_s=20, cookie_path=lc.COOKIE_PATH, log=print):
    """Return a freshly authenticated client, or raise AuthExpired."""
    max_wait_s = _default_wait() if max_wait_s is None else max_wait_s
    t0 = time.time()
    seen = jar_state(cookie_path)

    # 1. cheap attempt first: maybe the jar on disk already works
    try:
        client = await lc.open_client(auto_refresh=True)
        note({"event": "recovered", "attempt": 1, "secs": round(time.time() - t0, 1),
              "jar": seen})
        _clear_required()
        return client
    except Exception as e:
        note({"event": "first_attempt_failed", "error": str(e)[:300],
              "is_auth": is_auth_error(e)})

    # 2. wait for the jar on disk to actually change, then rebuild
    log(f"auth: waiting up to {max_wait_s}s for a refreshed cookies.json")
    while time.time() - t0 < max_wait_s:
        remaining = max_wait_s - (time.time() - t0)
        await asyncio.sleep(min(poll_s, max(remaining, 0.05)))
        now = jar_state(cookie_path)
        if now == seen:
            continue
        note({"event": "jar_changed", "old": seen, "new": now})
        try:
            client = await lc.open_client(auto_refresh=True)
            note({"event": "recovered", "after_jar_change": True,
                  "secs": round(time.time() - t0, 1)})
            _clear_required()
            return client
        except Exception as e:
            seen = now
            note({"event": "recovered_client_failed", "error": str(e)[:300]})

    reason = f"no usable cookie jar after {round(time.time() - t0)}s"
    note({"event": "auth_expired", "reason": reason})
    _mark_required(reason)
    raise AuthExpired(reason)


async def with_recovery(fn, *args, **kwargs):
    """Run fn() and, if it fails for auth reasons, recover once and retry."""
    try:
        return await fn(*args, **kwargs)
    except Exception as e:
        if not is_auth_error(e):
            raise
        note({"event": "call_failed_auth", "error": str(e)[:300]})
        await recover()
        return await fn(*args, **kwargs)
