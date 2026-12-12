from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from loom_api.config import Settings
from loom_api.engine import LoomEngine
from loom_api.provider.fake import FakeProvider
from loom_api.server import create_app


def _app(tmp_path: Path, **overrides):
    settings = Settings(
        data_dir=tmp_path / "data",
        provider="fake",
        jobs_enabled=False,
        **overrides,
    )
    settings.prepare()
    engine = LoomEngine(settings, provider=FakeProvider())
    return create_app(settings, engine=engine)


def test_auth_required(tmp_path):
    app = _app(tmp_path, require_auth=True, api_keys=["secret-key"])
    with TestClient(app) as client:
        assert client.get("/v1/models").status_code == 401
        ok = client.get("/v1/models", headers={"Authorization": "Bearer secret-key"})
        assert ok.status_code == 200
        xkey = client.get("/v1/models", headers={"x-api-key": "secret-key"})
        assert xkey.status_code == 200


def test_api_key_lifecycle(tmp_path):
    app = _app(tmp_path, require_auth=False)
    with TestClient(app) as client:
        created = client.post("/v1/keys", json={"name": "test", "scopes": ["*"]}).json()
        assert created["key"].startswith("loom_sk_")
        keys = client.get("/v1/keys").json()["data"]
        assert any(k["id"] == created["id"] for k in keys)
        revoked = client.delete(f"/v1/keys/{created['id']}").json()
        assert revoked["revoked"] is True


def test_scope_enforcement(tmp_path):
    import asyncio

    from loom_api.auth import AuthManager

    settings = Settings(
        data_dir=tmp_path / "data",
        provider="fake",
        jobs_enabled=False,
        require_auth=True,
        api_keys=[],
    )
    settings.prepare()
    engine = LoomEngine(settings, provider=FakeProvider())
    created = asyncio.run(
        AuthManager(settings, engine.store).create_key("limited", ["read"])
    )
    app = create_app(settings, engine=engine)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {created['key']}"}
        # read-scope key works on ordinary routes but not admin routes
        assert client.get("/v1/models", headers=headers).status_code == 200
        denied = client.get("/v1/keys", headers=headers)
        assert denied.status_code == 403
