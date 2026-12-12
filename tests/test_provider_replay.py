import pytest

from loom_api.provider.replay import ReplayProvider


@pytest.mark.asyncio
async def test_replay_provider_contract():
    provider = ReplayProvider("tests/fixtures/provider")
    await provider.start()
    reply = await provider.generate("hello", model="default")
    assert reply.text == "Recorded provider reply"
    assert reply.cid == "cid-recorded"
    assert reply.citations[0]["title"] == "Recorded source"


@pytest.mark.asyncio
async def test_replay_provider_stream_contract():
    provider = ReplayProvider("tests/fixtures/provider")
    chunks = []
    async for delta in provider.stream("hello", model="default"):
        chunks.append(delta.text)
    assert "".join(chunks) == "Recorded provider reply"
