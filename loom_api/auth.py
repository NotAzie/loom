"""API key generation, hashing and scope checks.

Keys are shown once at creation and stored only as SHA-256 hashes. Static keys
from ``LOOM_API_KEYS`` are accepted as well, which keeps local development and
single-tenant deployments frictionless.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

from .errors import AuthenticationError, PermissionDenied

KEY_PREFIX = "loom_sk_"


def generate_key() -> tuple[str, str, str]:
    """Return (plaintext, prefix, sha256 hash)."""
    raw = secrets.token_urlsafe(32)
    key = KEY_PREFIX + raw
    prefix = key[:16]
    return key, prefix, hash_key(key)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def constant_time_match(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def bearer_from_headers(headers: Any) -> str | None:
    auth = headers.get("authorization") or headers.get("Authorization")
    if auth:
        parts = auth.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        if len(parts) == 1:
            return parts[0].strip()
    api_key = headers.get("x-api-key") or headers.get("X-API-Key")
    if api_key:
        return api_key.strip()
    return None


class AuthManager:
    def __init__(self, settings: Any, store: Any):
        self.settings = settings
        self.store = store
        self.static_keys = set(settings.api_keys or [])

    @property
    def enabled(self) -> bool:
        return bool(self.settings.require_auth or self.static_keys)

    async def authenticate(self, key: str | None) -> dict[str, Any] | None:
        """Resolve a key to an identity. ``None`` means anonymous."""
        if not key:
            if self.settings.require_auth:
                raise AuthenticationError("missing API key")
            return None

        if key in self.static_keys:
            return {"id": "static", "name": "static", "scopes": ["*"]}

        record = await self.store.find_api_key(hash_key(key))
        if record is None:
            if self.settings.require_auth:
                raise AuthenticationError("invalid API key")
            return None
        if record["revoked"]:
            raise AuthenticationError("API key revoked")
        expires_at = record.get("expires_at")
        if expires_at and expires_at < int(time.time()):
            raise AuthenticationError("API key expired")
        await self.store.touch_api_key(record["id"])
        return record

    def require_scope(self, identity: dict[str, Any] | None, scope: str) -> None:
        if identity is None:
            if self.settings.require_auth:
                raise AuthenticationError("missing API key")
            return
        if scope == "*":
            return
        scopes = identity.get("scopes") or []
        if "*" in scopes or scope in scopes:
            return
        raise PermissionDenied(f"API key lacks scope {scope!r}")

    async def create_key(
        self, name: str, scopes: list[str], expires_in: int | None = None
    ) -> dict[str, Any]:
        key, prefix, key_hash = generate_key()
        expires_at = int(time.time()) + expires_in if expires_in else None
        record = await self.store.create_api_key(
            name=name, prefix=prefix, key_hash=key_hash, scopes=scopes, expires_at=expires_at
        )
        record["key"] = key
        return record
