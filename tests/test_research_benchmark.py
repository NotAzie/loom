import asyncio
import time

import pytest

from loom_api.engine import LoomEngine
from loom_api.research import ResearchOperatingSystem


class BenchmarkEngine:
    def __init__(self, delay: float = 0.0, workers: int = 4):
        self.delay = delay
        self.calls = 0
        self.workers = workers

    async def chat(self, req):
        self.calls += 1
        prompt = req.messages[-1].content
        await asyncio.sleep(self.delay)
        if "create an adaptive research strategy" in prompt:
            return _reply({
                "complexity": "medium",
                "strategy": "benchmark",
                "initial_workers": [
                    {"objective": f"Investigate axis {i}", "specialization": "researcher"}
                    for i in range(self.workers)
                ],
                "termination": "bounded",
                "merge_rules": [],
                "verification": [],
            })
        if "Independently critique the proposed synthesis" in prompt:
            return _reply({"verdict": "pass", "confidence": 0.95, "flaws": [], "limitations": []})
        if "Synthesize all verified findings" in prompt:
            return _reply({
                "answer": "Benchmark synthesis",
                "confidence": 0.9,
                "evidence": ["e1"],
                "limitations": [],
                "next_actions": [],
            })
        if "deciding the next adaptive research operation" in prompt:
            return _reply({"action": "continue", "reason": "benchmark", "confidence": 0.9})
        return _reply({
            "summary": "Benchmark finding",
            "evidence": ["source"],
            "confidence": 0.9,
            "uncertainties": [],
            "next_actions": [],
            "memory_updates": [{"kind": "finding", "key": "benchmark", "value": "verified", "confidence": 0.9}],
        })


class _Message:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Message(content)


class _Completion:
    def __init__(self, content):
        self.choices = [_Choice(content)]


def _reply(payload):
    import json
    return _Completion(json.dumps(payload))


@pytest.mark.asyncio
async def test_project_memory_fts_retrieval(tmp_path):
    from loom_api.config import Settings
    from loom_api.store import Store

    settings = Settings(data_dir=tmp_path / "data", provider="fake")
    settings.prepare()
    store = Store(settings.data_dir / "loom.sqlite3")
    project = await store.create_research_project(objective="Memory benchmark")
    await store.set_research_memory(
        project_id=project["id"], kind="finding", key="orbital_decay",
        value="Satellite drag is dominated by thermospheric density.", confidence=0.9,
    )
    await store.set_research_memory(
        project_id=project["id"], kind="finding", key="bread_recipe",
        value="Sourdough hydration and fermentation timing.", confidence=0.99,
    )
    matches = await store.search_research_memory(project["id"], "satellite thermosphere drag", limit=5)
    assert matches
    assert matches[0]["key"] == "orbital_decay"
    store.close()


@pytest.mark.asyncio
async def test_permission_duplicate_and_double_resolution(tmp_path):
    from loom_api.config import Settings
    from loom_api.store import Store

    settings = Settings(data_dir=tmp_path / "data", provider="fake")
    settings.prepare()
    store = Store(settings.data_dir / "loom.sqlite3")
    project = await store.create_research_project(objective="Atomic permissions")
    node = await store.create_research_node(
        project_id=project["id"], objective="Parent", kind="executive", status="completed",
    )
    first = await store.request_research_expansion(
        project_id=project["id"], requesting_node_id=node["id"], parent_node_id=None,
        objective="Verify one claim",
    )
    duplicate = await store.request_research_expansion(
        project_id=project["id"], requesting_node_id=node["id"], parent_node_id=None,
        objective="Verify one claim",
    )
    assert duplicate["id"] == first["id"]

    await store.resolve_research_permission(first["id"], "approved", "node-child")
    await store.resolve_research_permission(first["id"], "rejected")
    permissions = await store.list_research_permissions(project["id"])
    assert permissions[0]["status"] == "approved"
    assert permissions[0]["approved_node_id"] == "node-child"
    store.close()


@pytest.mark.asyncio
async def test_cross_project_limit_is_configured(tmp_path):
    from loom_api.config import Settings

    settings = Settings(data_dir=tmp_path / "data", provider="fake", max_research_projects=2)
    assert settings.max_research_projects == 2


@pytest.mark.asyncio
async def test_permission_evidence_dag(tmp_path):
    from loom_api.config import Settings
    from loom_api.store import Store

    settings = Settings(data_dir=tmp_path / "data", provider="fake")
    settings.prepare()
    store = Store(settings.data_dir / "loom.sqlite3")
    project = await store.create_research_project(objective="DAG benchmark")
    executive = await store.create_research_node(
        project_id=project["id"], objective=project["objective"], kind="executive", status="completed", depth=0,
    )
    parent = await store.create_research_node(
        project_id=project["id"], parent_id=executive["id"], objective="Investigate axis", kind="researcher", depth=1,
    )
    permission = await store.request_research_expansion(
        project_id=project["id"], requesting_node_id=parent["id"], parent_node_id=executive["id"],
        objective="Verify adversarial assumptions", rationale="The claim needs specialist review",
    )
    assert permission["status"] == "pending"

    evidence = await store.add_research_evidence(
        project_id=project["id"], claim="Untrusted claim", source="bench", support="candidate", confidence=0.7,
        source_node_id=parent["id"],
    )
    await store.update_research_evidence(
        evidence["id"], status="verified", confidence=0.95, support="independent source", verifier_node_id="verifier-1",
    )

    pending = await store.list_research_permissions(project["id"], status="pending")
    assert len(pending) == 1
    verified = await store.list_research_evidence(project["id"], status="verified")
    assert verified[0]["claim"] == "Untrusted claim"
    store.close()


@pytest.mark.asyncio
async def test_running_nodes_recover_as_queued(tmp_path):
    from loom_api.config import Settings
    from loom_api.store import Store

    settings = Settings(data_dir=tmp_path / "data", provider="fake")
    settings.prepare()
    store = Store(settings.data_dir / "loom.sqlite3")
    project = await store.create_research_project(objective="Crash recovery")
    node = await store.create_research_node(
        project_id=project["id"], objective="A crashed worker", kind="researcher", status="running",
    )
    await store.update_research_node(node["id"], status="running", attempts=1, lease_until=0)

    recovered = await store.recover_research_nodes()
    recovered_node = await store.get_research_node(node["id"])
    assert recovered == 1
    assert recovered_node["status"] == "queued"
    assert recovered_node["attempts"] == 1
    store.close()


@pytest.mark.asyncio
async def test_expired_running_lease_is_requeued(tmp_path):
    from loom_api.config import Settings
    from loom_api.store import Store

    settings = Settings(data_dir=tmp_path / "data", provider="fake")
    settings.prepare()
    store = Store(settings.data_dir / "loom.sqlite3")
    project = await store.create_research_project(objective="Lease recovery")
    node = await store.create_research_node(
        project_id=project["id"], objective="Expired worker", kind="researcher", status="running",
    )
    await store.update_research_node(node["id"], status="running", lease_until=1)

    recovered = await store.recover_expired_research_leases()
    recovered_node = await store.get_research_node(node["id"])
    assert recovered == 1
    assert recovered_node["status"] == "queued"
    store.close()


@pytest.mark.asyncio
async def test_cancelled_project_stops_synthesis(tmp_path):
    from loom_api.config import Settings
    from loom_api.store import Store

    settings = Settings(data_dir=tmp_path / "data", provider="fake")
    settings.prepare()
    store = Store(settings.data_dir / "loom.sqlite3")
    engine = BenchmarkEngine(delay=0.001)
    ros = ResearchOperatingSystem(engine, store)
    project = await ros.create_project("Cancellation benchmark")
    await ros.cancel_project(project["id"])
    result = await ros.run_project(project["id"])

    assert result["status"] == "cancelled"
    assert engine.calls == 0
    store.close()


@pytest.mark.asyncio
async def test_research_baseline_benchmark(tmp_path):
    from loom_api.config import Settings
    from loom_api.store import Store

    settings = Settings(data_dir=tmp_path / "data", provider="fake")
    settings.prepare()
    store = Store(settings.data_dir / "loom.sqlite3")
    engine = BenchmarkEngine(delay=0.01)
    ros = ResearchOperatingSystem(engine, store)
    project = await ros.create_project(
        "Benchmark objective",
        budget={"max_cycles": 1, "max_nodes": 4, "min_confidence": 0.85},
    )
    started = time.perf_counter()
    result = await ros.run_project(project["id"])
    elapsed = time.perf_counter() - started

    assert len(result["nodes"]) == 5
    assert engine.calls == 6
    assert elapsed < 0.12


@pytest.mark.asyncio
async def test_research_stress_and_verification_benchmark(tmp_path):
    from loom_api.config import Settings
    from loom_api.store import Store

    settings = Settings(data_dir=tmp_path / "data", provider="fake")
    settings.prepare()
    store = Store(settings.data_dir / "loom.sqlite3")
    engine = BenchmarkEngine(delay=0.01, workers=8)
    ros = ResearchOperatingSystem(engine, store)
    project = await ros.create_project(
        "Stress benchmark",
        budget={"max_cycles": 1, "max_nodes": 8, "max_parallel": 4, "strict_verification": True},
    )
    started = time.perf_counter()
    result = await ros.run_project(project["id"])
    elapsed = time.perf_counter() - started

    assert len(result["nodes"]) == 9
    assert engine.calls == 11
    assert elapsed < 0.20
    store.close()
