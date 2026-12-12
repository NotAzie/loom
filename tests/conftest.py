import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loom_api.config import Settings
from loom_api.engine import LoomEngine
from loom_api.provider.fake import FakeProvider
from loom_api.server import create_app


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    s = Settings(
        data_dir=tmp_path / "data",
        provider="fake",
        cache_enabled=True,
        cache_ttl_seconds=60,
        max_n=4,
        job_workers=1,
        jobs_enabled=True,
        api_keys=[],
        require_auth=False,
    )
    s.prepare()
    return s


@pytest.fixture()
def engine(settings: Settings) -> LoomEngine:
    return LoomEngine(settings, provider=FakeProvider(delay=0))


@pytest.fixture()
def client(engine: LoomEngine, settings: Settings):
    from fastapi.testclient import TestClient

    app = create_app(settings, engine=engine)
    with TestClient(app) as test_client:
        yield test_client
