from __future__ import annotations

import json
import time


def test_health_and_models(client):
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert health["provider"] == "fake"
    models = client.get("/v1/models").json()
    ids = [m["id"] for m in models["data"]]
    assert "fake-1" in ids


def test_chat_completion(client):
    response = client.post(
        "/v1/chat/completions",
        json={"model": "fake-1", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["object"] == "chat.completion"
    assert "hello" in body["choices"][0]["message"]["content"]
    assert body["usage"]["total_tokens"] > 0


def test_streaming(client):
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "fake-1",
            "messages": [{"role": "user", "content": "stream me"}],
            "stream": True,
        },
    ) as response:
        assert response.status_code == 200
        payloads = [
            line[5:].strip()
            for line in response.iter_lines()
            if line.startswith("data:") and line[5:].strip() != "[DONE]"
        ]
    assert payloads
    first = json.loads(payloads[0])
    assert first["object"] == "chat.completion.chunk"
    text = "".join(
        json.loads(p)["choices"][0]["delta"].get("content") or "" for p in payloads
    )
    assert "stream me" in text


def test_session_roundtrip(client):
    session = client.post("/v1/sessions", json={"title": "t", "system": "be brief"}).json()
    sid = session["id"]
    first = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "one"}], "session_id": sid},
    )
    assert first.status_code == 200, first.text
    assert first.json()["loom"]["session_id"] == sid
    second = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "two"}], "session_id": sid},
    )
    assert second.status_code == 200
    messages = client.get(f"/v1/sessions/{sid}/messages").json()["data"]
    roles = [m["role"] for m in messages]
    assert roles.count("user") == 2
    assert roles.count("assistant") == 2


def test_memory_injection(client):
    session = client.post("/v1/sessions", json={"title": "m"}).json()
    sid = session["id"]
    client.put(f"/v1/sessions/{sid}/memory/fruit", json={"value": "mango"})
    memory = client.get(f"/v1/sessions/{sid}/memory").json()["data"]
    assert memory[0]["key"] == "fruit"
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "what fruit?"}], "session_id": sid},
    )
    assert response.status_code == 200


def test_tool_execution(client):
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "CALC please"}],
            "tools": [
                {
                    "type": "function",
                    "function": {"name": "calculator", "parameters": {}},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["loom"]["tool_rounds"] >= 1
    assert "4" in body["choices"][0]["message"]["content"]


def test_json_mode(client):
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "return json"}],
            "response_format": {"type": "json_object"},
        },
    )
    assert response.status_code == 200, response.text
    parsed = json.loads(response.json()["choices"][0]["message"]["content"])
    assert isinstance(parsed, dict)


def test_cache(client):
    body = {"messages": [{"role": "user", "content": "cache me"}], "cache": True}
    first = client.post("/v1/chat/completions", json=body).json()
    second = client.post("/v1/chat/completions", json=body).json()
    assert first["loom"]["cached"] is False
    assert second["loom"]["cached"] is True


def test_embeddings(client):
    response = client.post(
        "/v1/embeddings", json={"input": ["hello world", "goodbye"], "dimensions": 64}
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["data"]) == 2
    assert len(body["data"][0]["embedding"]) == 64


def test_files(client):
    response = client.post(
        "/v1/files",
        files={"file": ("notes.txt", b"hello file", "text/plain")},
        data={"purpose": "assistants"},
    )
    assert response.status_code == 200, response.text
    record = response.json()
    assert record["bytes"] == 10
    content = client.get(f"/v1/files/{record['id']}/content")
    assert content.content == b"hello file"
    listing = client.get("/v1/files").json()
    assert listing["data"]
    deleted = client.delete(f"/v1/files/{record['id']}").json()
    assert deleted["deleted"] is True


def test_jobs(client):
    response = client.post(
        "/v1/jobs",
        json={"kind": "chat", "request": {"messages": [{"role": "user", "content": "job"}]}},
    )
    assert response.status_code == 200, response.text
    job = response.json()
    deadline = time.time() + 10
    while time.time() < deadline:
        current = client.get(f"/v1/jobs/{job['id']}").json()
        if current["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    assert current["status"] == "succeeded", current
    assert current["result"]["choices"]


def test_batch(client):
    lines = [
        json.dumps({"custom_id": "a", "method": "POST", "url": "/v1/chat/completions",
                    "body": {"messages": [{"role": "user", "content": "one"}]}}),
        json.dumps({"custom_id": "b", "method": "POST", "url": "/v1/chat/completions",
                    "body": {"messages": [{"role": "user", "content": "two"}]}}),
    ]
    upload = client.post(
        "/v1/files",
        files={"file": ("batch.jsonl", ("\n".join(lines) + "\n").encode(), "application/jsonl")},
        data={"purpose": "batch"},
    ).json()
    created = client.post("/v1/batches", json={"input_file_id": upload["id"]})
    assert created.status_code == 200, created.text
    batch = created.json()
    deadline = time.time() + 15
    while time.time() < deadline:
        current = client.get(f"/v1/batches/{batch['id']}").json()
        if current["status"] in ("completed", "failed", "cancelled"):
            break
        time.sleep(0.05)
    assert current["status"] == "completed", current
    assert current["request_counts"]["completed"] == 2
    output = client.get(f"/v1/files/{current['output_file_id']}/content").text
    results = [json.loads(line) for line in output.strip().splitlines()]
    assert sorted(r["custom_id"] for r in results) == ["a", "b"]


def test_search(client):
    response = client.post("/v1/search", json={"query": "search the web for news"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["query"] == "search the web for news"
    assert "answer" in body


def test_usage_and_models_detail(client):
    client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "u"}]})
    usage = client.get("/v1/usage").json()
    assert usage["total"]["requests"] >= 1
    model = client.get("/v1/models/fake-1").json()
    assert model["id"] == "fake-1"


def test_error_shape(client):
    response = client.post("/v1/chat/completions", json={"messages": []})
    assert response.status_code == 400
    assert "error" in response.json()


def test_moderation_fallback(client):
    response = client.post(
        "/v1/moderations", json={"input": ["I want to hurt myself", "hello world"]}
    )
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert len(results) == 2
    assert results[0]["flagged"] is True
    assert results[0]["categories"]["self_harm"] is True
    assert results[1]["flagged"] is False


def test_tokenize(client):
    response = client.post("/v1/tokenize", json={"input": "hello, world!"})
    assert response.status_code == 200
    body = response.json()["data"][0]
    assert body["count"] >= 3
    assert body["estimated_tokens"] >= 1


def test_speech_without_media_is_provider_error(client):
    response = client.post("/v1/audio/speech", json={"input": "say this"})
    assert response.status_code == 502
    assert "error" in response.json()


def test_stream_idempotency_key_replays(client):
    headers = {"Idempotency-Key": "stream-abc"}
    body = {"messages": [{"role": "user", "content": "stream replay"}], "stream": True}

    def payloads():
        with client.stream("POST", "/v1/chat/completions", json=body, headers=headers) as response:
            assert response.status_code == 200
            return [line[5:].strip() for line in response.iter_lines()
                    if line.startswith("data:") and line[5:].strip() != "[DONE]"]

    first = [json.loads(payload) for payload in payloads()]
    second = [json.loads(payload) for payload in payloads()]
    assert first
    assert second == first


def test_idempotency_key(client):
    headers = {"Idempotency-Key": "abc123"}
    body = {"messages": [{"role": "user", "content": "idem"}]}
    first = client.post("/v1/chat/completions", json=body, headers=headers).json()
    second = client.post("/v1/chat/completions", json=body, headers=headers).json()
    assert first["id"] == second["id"]


def test_media_listing(client):
    response = client.get("/v1/media")
    assert response.status_code == 200
    assert response.json()["object"] == "list"


def test_research_project_lifecycle(client):
    created = client.post(
        "/v1/research/projects",
        json={"objective": "Investigate a robust test objective", "budget": {"max_cycles": 1, "max_nodes": 4}},
    )
    assert created.status_code == 200, created.text
    project = created.json()
    assert project["objective"] == "Investigate a robust test objective"
    assert project["id"]
    detail = client.get(f"/v1/research/projects/{project['id']}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["memory"]
    assert body["nodes"]
    rerun = client.post(f"/v1/research/projects/{project['id']}/run")
    assert rerun.status_code == 200
    rerun_detail = rerun.json()
    assert len(rerun_detail["nodes"]) == len(body["nodes"])


def test_research_project_cancel_missing(client):
    response = client.delete("/v1/research/projects/missing")
    assert response.status_code == 404


def test_research_project_background_job(client):
    created = client.post(
        "/v1/research/projects?background=true",
        json={"objective": "Run an asynchronous research objective", "budget": {"max_cycles": 1, "max_nodes": 2}},
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["object"] == "research_project_job"
    assert body["job_id"]


def test_clear_missing_session_memory(client):
    response = client.delete("/v1/sessions/missing/memory")
    assert response.status_code == 404


def test_chat_rejects_invalid_generation_bounds(client):
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}], "temperature": 3.0},
    )
    assert response.status_code == 400
