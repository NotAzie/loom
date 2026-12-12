"""Unified request/response schemas.

The wire format is OpenAI-compatible because that is what SDKs, gateways and
client libraries expect. Every object also carries an optional ``loom`` block
with the richer data the web provider exposes (candidates, thoughts, citations,
saved media) so nothing is lost in the translation.

Naming follows OpenAI exactly where an equivalent exists. Where the browser
provider has capabilities OpenAI does not model (deep research, gems), the
fields are additive and ignored by ordinary clients.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Role = Literal["system", "developer", "user", "assistant", "tool"]
FinishReason = Literal["stop", "length", "tool_calls", "content_filter", "error"]


# --------------------------------------------------------------------------- #
# content parts
# --------------------------------------------------------------------------- #
class ImageURL(BaseModel):
    url: str
    detail: Literal["auto", "low", "high"] = "auto"


class InputAudio(BaseModel):
    data: str  # base64
    format: Literal["wav", "mp3", "flac", "ogg", "m4a", "webm"] = "wav"


class FilePart(BaseModel):
    file_id: str | None = None
    filename: str | None = None
    data: str | None = None  # base64
    mime_type: str | None = None


class ContentPart(BaseModel):
    type: Literal["text", "image_url", "input_audio", "file"]
    text: str | None = None
    image_url: ImageURL | None = None
    input_audio: InputAudio | None = None
    file: FilePart | None = None


# --------------------------------------------------------------------------- #
# tools
# --------------------------------------------------------------------------- #
class FunctionDef(BaseModel):
    name: str
    description: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    strict: bool | None = None


class Tool(BaseModel):
    type: Literal["function"] = "function"
    function: FunctionDef


class FunctionCall(BaseModel):
    name: str
    arguments: str = "{}"


class ToolCall(BaseModel):
    id: str = Field(default_factory=lambda: f"call_{uuid.uuid4().hex[:24]}")
    type: Literal["function"] = "function"
    function: FunctionCall


class ToolChoiceFunction(BaseModel):
    name: str


class ToolChoiceObject(BaseModel):
    type: Literal["function"] = "function"
    function: ToolChoiceFunction


# --------------------------------------------------------------------------- #
# messages
# --------------------------------------------------------------------------- #
class Message(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: Role
    content: str | list[ContentPart] | None = None
    name: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    reasoning: str | None = None

    def text(self) -> str:
        if self.content is None:
            return ""
        if isinstance(self.content, str):
            return self.content
        chunks: list[str] = []
        for part in self.content:
            if part.type == "text" and part.text:
                chunks.append(part.text)
        return "\n".join(chunks)


class ResponseFormat(BaseModel):
    type: Literal["text", "json_object", "json_schema"] = "text"
    json_schema: dict[str, Any] | None = None


class StreamOptions(BaseModel):
    include_usage: bool = False


class SessionOptions(BaseModel):
    id: str | None = None
    new: bool = False
    temporary: bool = False
    title: str | None = None
    system: str | None = None
    gem: str | None = None
    persistent: bool = True


# --------------------------------------------------------------------------- #
# chat request
# --------------------------------------------------------------------------- #
class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = "gemini-auto"
    messages: list[Message]
    n: int = 1
    stream: bool = False
    stream_options: StreamOptions | None = None
    stop: str | list[str] | None = None
    max_tokens: int | None = None
    max_completion_tokens: int | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    presence_penalty: float | None = Field(default=None, ge=-2.0, le=2.0)
    frequency_penalty: float | None = Field(default=None, ge=-2.0, le=2.0)
    logit_bias: dict[str, float] | None = None
    logprobs: bool | None = None
    top_logprobs: int | None = Field(default=None, ge=0, le=20)
    seed: int | None = None
    user: str | None = None
    response_format: ResponseFormat | None = None
    tools: list[Tool] | None = None
    tool_choice: Literal["none", "auto", "required"] | ToolChoiceObject | None = None
    parallel_tool_calls: bool | None = True
    metadata: dict[str, str] | None = None
    store: bool = True

    # --- loom extensions ------------------------------------------------- #
    session_id: str | None = None
    session: SessionOptions | None = None
    memory: bool = True
    temporary: bool = False
    gem: str | None = None
    deep_research: bool = False
    extended_thinking: bool = False
    candidates: int | None = None
    files: list[str] | None = None
    cache: bool = True
    retries: int | None = None
    timeout: float | None = None
    tools_auto_execute: bool | None = None
    tool_executor: Literal["builtin", "none"] = "builtin"
    builtin_tools: bool | list[str] = False
    extra_instructions: str | None = None

    @field_validator("n")
    @classmethod
    def _n_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError("n must be >= 1")
        return v

    def prompt_text(self) -> str:
        """The last user message as plain text (used for logging/caching)."""
        for msg in reversed(self.messages):
            if msg.role == "user":
                return msg.text()
        return ""

    def only_text_messages(self) -> list[Message]:
        return [m for m in self.messages if m.role in ("system", "developer", "user", "assistant")]


# --------------------------------------------------------------------------- #
# responses
# --------------------------------------------------------------------------- #
class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    prompt_tokens_details: dict[str, int] | None = None
    completion_tokens_details: dict[str, int] | None = None


class Citation(BaseModel):
    id: int | None = None
    title: str | None = None
    url: str | None = None
    favicon: str | None = None


class MediaRef(BaseModel):
    id: str
    kind: Literal["image", "video", "audio", "file"]
    url: str
    path: str | None = None
    mime_type: str | None = None
    title: str | None = None


class CandidateInfo(BaseModel):
    index: int
    text: str
    rcid: str | None = None


class LoomMeta(BaseModel):
    provider: str = "gemini-web"
    cid: str | None = None
    rid: str | None = None
    rcid: str | None = None
    thoughts: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    media: list[MediaRef] = Field(default_factory=list)
    candidates: list[CandidateInfo] = Field(default_factory=list)
    cached: bool = False
    attempts: int = 1
    tool_rounds: int = 0
    latency_ms: int = 0
    session_id: str | None = None
    gem: str | None = None
    deep_research: dict[str, Any] | None = None


class ChatCompletionMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
    reasoning: str | None = None


class Choice(BaseModel):
    index: int = 0
    message: ChatCompletionMessage
    finish_reason: FinishReason = "stop"
    logprobs: Any | None = None


class ChatCompletion(BaseModel):
    id: str = Field(default_factory=lambda: f"chatcmpl-{uuid.uuid4().hex}")
    object: Literal["chat.completion"] = "chat.completion"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[Choice]
    usage: Usage = Field(default_factory=Usage)
    system_fingerprint: str = "loom-web-1"
    loom: LoomMeta | None = None


class ChunkDelta(BaseModel):
    role: Literal["assistant"] | None = None
    content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    reasoning: str | None = None


class ChunkChoice(BaseModel):
    index: int = 0
    delta: ChunkDelta
    finish_reason: FinishReason | None = None
    logprobs: Any | None = None


class ChatCompletionChunk(BaseModel):
    id: str = Field(default_factory=lambda: f"chatcmpl-{uuid.uuid4().hex}")
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[ChunkChoice]
    usage: Usage | None = None
    system_fingerprint: str = "loom-web-1"
    loom: LoomMeta | None = None


# --------------------------------------------------------------------------- #
# models
# --------------------------------------------------------------------------- #
class ModelCard(BaseModel):
    id: str
    object: Literal["model"] = "model"
    created: int = Field(default_factory=lambda: int(time.time()))
    owned_by: str = "loom"
    display_name: str | None = None
    description: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    context_window: int | None = None
    available: bool = True


class ModelList(BaseModel):
    object: Literal["list"] = "list"
    data: list[ModelCard]


# --------------------------------------------------------------------------- #
# legacy completions
# --------------------------------------------------------------------------- #
class CompletionRequest(BaseModel):
    model: str = "gemini-auto"
    prompt: str | list[str]
    max_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    n: int = 1
    stream: bool = False
    stop: str | list[str] | None = None
    echo: bool = False
    user: str | None = None
    # loom
    session_id: str | None = None
    temporary: bool = True


class CompletionChoice(BaseModel):
    index: int = 0
    text: str
    finish_reason: FinishReason = "stop"
    logprobs: Any | None = None


class Completion(BaseModel):
    id: str = Field(default_factory=lambda: f"cmpl-{uuid.uuid4().hex}")
    object: Literal["text_completion"] = "text_completion"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[CompletionChoice]
    usage: Usage = Field(default_factory=Usage)
    loom: LoomMeta | None = None


# --------------------------------------------------------------------------- #
# files / media
# --------------------------------------------------------------------------- #
class FileObject(BaseModel):
    id: str
    object: Literal["file"] = "file"
    bytes: int = 0
    created_at: int = Field(default_factory=lambda: int(time.time()))
    filename: str = ""
    purpose: str = "assistants"
    mime_type: str | None = None
    url: str | None = None


class FileList(BaseModel):
    object: Literal["list"] = "list"
    data: list[FileObject]


class ImageGenerationRequest(BaseModel):
    model: str = "gemini-auto"
    prompt: str
    n: int = Field(default=1, ge=1, le=4)
    size: str | None = None
    quality: str | None = "standard"
    style: str | None = None
    response_format: Literal["url", "b64_json"] = "url"
    user: str | None = None


class ImageData(BaseModel):
    url: str | None = None
    b64_json: str | None = None
    revised_prompt: str | None = None
    media: MediaRef | None = None


class ImageResponse(BaseModel):
    created: int = Field(default_factory=lambda: int(time.time()))
    data: list[ImageData]
    loom: LoomMeta | None = None


class ImageEditRequest(BaseModel):
    model: str = "gemini-auto"
    prompt: str
    image: str | None = None  # file id or base64
    mask: str | None = None
    n: int = Field(default=1, ge=1, le=4)
    size: str | None = None
    response_format: Literal["url", "b64_json"] = "url"
    user: str | None = None


class AudioGenerationRequest(BaseModel):
    model: str = "gemini-auto"
    prompt: str
    voice: str | None = None
    format: Literal["mp3", "wav", "opus", "flac", "aac"] = "mp3"
    speed: float | None = Field(default=None, ge=0.25, le=4.0)
    response_format: Literal["url", "b64_json"] = "url"
    user: str | None = None


class TranscriptionRequest(BaseModel):
    model: str = "gemini-auto"
    file_id: str | None = None
    audio_b64: str | None = None
    filename: str | None = None
    language: str | None = None
    prompt: str | None = None


class Transcription(BaseModel):
    text: str
    language: str | None = None
    duration: float | None = None
    segments: list[dict[str, Any]] = Field(default_factory=list)
    loom: LoomMeta | None = None


class VideoGenerationRequest(BaseModel):
    model: str = "gemini-auto"
    prompt: str
    n: int = Field(default=1, ge=1, le=4)
    size: str | None = None
    seconds: int | None = None
    response_format: Literal["url", "b64_json"] = "url"
    user: str | None = None


class VideoResponse(BaseModel):
    created: int = Field(default_factory=lambda: int(time.time()))
    data: list[ImageData]
    loom: LoomMeta | None = None


# --------------------------------------------------------------------------- #
# embeddings (local fallback; the web UI exposes no embedding endpoint)
# --------------------------------------------------------------------------- #
class EmbeddingRequest(BaseModel):
    model: str = "loom-embed-hash"
    input: str | list[str]
    encoding_format: Literal["float", "base64"] = "float"
    dimensions: int | None = None
    user: str | None = None


class EmbeddingData(BaseModel):
    object: Literal["embedding"] = "embedding"
    index: int
    embedding: list[float]


class EmbeddingUsage(BaseModel):
    prompt_tokens: int = 0
    total_tokens: int = 0


class EmbeddingResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[EmbeddingData]
    model: str
    usage: EmbeddingUsage


# --------------------------------------------------------------------------- #
# sessions / memory
# --------------------------------------------------------------------------- #
class SessionCreate(BaseModel):
    title: str | None = None
    system: str | None = None
    gem: str | None = None
    model: str | None = None
    temporary: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class MessageRecord(BaseModel):
    id: str
    session_id: str
    role: str
    content: str
    created_at: int
    metadata: dict[str, Any] = Field(default_factory=dict)


class SessionRecord(BaseModel):
    id: str
    title: str | None = None
    system: str | None = None
    gem: str | None = None
    model: str | None = None
    temporary: bool = False
    provider_cid: str | None = None
    provider_rid: str | None = None
    provider_rcid: str | None = None
    created_at: int
    updated_at: int
    message_count: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


class SessionList(BaseModel):
    object: Literal["list"] = "list"
    data: list[SessionRecord]


class SessionDetail(SessionRecord):
    messages: list[MessageRecord] = Field(default_factory=list)


class MemoryEntry(BaseModel):
    key: str
    value: str
    updated_at: int


class MemoryList(BaseModel):
    object: Literal["list"] = "list"
    data: list[MemoryEntry]


class MemorySet(BaseModel):
    value: str


# --------------------------------------------------------------------------- #
# jobs / batches
# --------------------------------------------------------------------------- #
class JobCreate(BaseModel):
    kind: Literal["chat", "completion", "embeddings", "image", "image_edit", "video", "audio", "research", "research_project", "search", "transcription", "translation"]
    request: dict[str, Any]
    metadata: dict[str, Any] = Field(default_factory=dict)
    webhook_url: str | None = None


class JobRecord(BaseModel):
    id: str
    kind: str
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    created_at: int
    started_at: int | None = None
    finished_at: int | None = None
    request: dict[str, Any] = Field(default_factory=dict)
    result: Any | None = None
    error: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class JobList(BaseModel):
    object: Literal["list"] = "list"
    data: list[JobRecord]


class BatchCreate(BaseModel):
    input_file_id: str
    endpoint: str = "/v1/chat/completions"
    completion_window: str = "24h"
    metadata: dict[str, Any] = Field(default_factory=dict)


class BatchRecord(BaseModel):
    id: str
    object: Literal["batch"] = "batch"
    endpoint: str
    input_file_id: str
    completion_window: str = "24h"
    status: Literal[
        "validating", "in_progress", "finalizing", "completed", "failed", "expired", "cancelled"
    ]
    created_at: int
    completed_at: int | None = None
    request_counts: dict[str, int] = Field(default_factory=lambda: {"total": 0, "completed": 0, "failed": 0})
    output_file_id: str | None = None
    error_file_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class BatchList(BaseModel):
    object: Literal["list"] = "list"
    data: list[BatchRecord]


# --------------------------------------------------------------------------- #
# autonomous research operating system
# --------------------------------------------------------------------------- #
class ResearchProjectCreate(BaseModel):
    objective: str
    budget: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, str] = Field(default_factory=dict)


class ResearchMemoryRecord(BaseModel):
    id: str
    project_id: str
    kind: str
    key: str
    value: str
    confidence: float = 0.0
    source_node_id: str | None = None
    created_at: int
    updated_at: int
    metadata: dict[str, Any] = Field(default_factory=dict)


class ResearchNodeRecord(BaseModel):
    id: str
    project_id: str
    parent_id: str | None = None
    kind: str
    objective: str
    status: str
    depth: int = 0
    confidence: float = 0.0
    summary: str = ""
    evidence: list[Any] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: int
    updated_at: int


class ResearchProjectRecord(BaseModel):
    id: str
    objective: str
    status: str
    strategy: dict[str, Any] = Field(default_factory=dict)
    budget: dict[str, Any] = Field(default_factory=dict)
    progress: dict[str, Any] = Field(default_factory=dict)
    created_at: int
    updated_at: int
    finished_at: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ResearchProjectDetail(ResearchProjectRecord):
    nodes: list[ResearchNodeRecord] = Field(default_factory=list)
    memory: list[ResearchMemoryRecord] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# search / research / gems / system
# --------------------------------------------------------------------------- #
class SearchRequest(BaseModel):
    query: str
    model: str = "gemini-auto"
    max_results: int = Field(default=5, ge=1, le=50)
    include_answer: bool = True
    session_id: str | None = None


class SearchResult(BaseModel):
    title: str | None = None
    url: str | None = None
    snippet: str | None = None
    favicon: str | None = None


class SearchResponse(BaseModel):
    query: str
    answer: str | None = None
    results: list[SearchResult] = Field(default_factory=list)
    loom: LoomMeta | None = None


class ResearchRequest(BaseModel):
    prompt: str
    model: str = "gemini-auto"
    poll_interval: float = 10.0
    timeout: float = 600.0
    session_id: str | None = None


class ResearchResponse(BaseModel):
    text: str
    done: bool = False
    plan: dict[str, Any] = Field(default_factory=dict)
    document: str | None = None
    loom: LoomMeta | None = None


class GemCreate(BaseModel):
    name: str
    prompt: str
    description: str = ""


class GemUpdate(BaseModel):
    name: str | None = None
    prompt: str | None = None
    description: str | None = None


class GemObject(BaseModel):
    id: str
    name: str
    description: str | None = None
    prompt: str | None = None
    predefined: bool = False


class GemList(BaseModel):
    object: Literal["list"] = "list"
    data: list[GemObject]


class QuotaInfo(BaseModel):
    quotas: dict[str, Any] = Field(default_factory=dict)
    usage: dict[str, Any] = Field(default_factory=dict)
    abuse_status: dict[str, Any] | None = None
    account_status: str | None = None


class Health(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    version: str
    provider: str
    provider_ready: bool
    uptime_seconds: float
    sessions: int = 0
    jobs_queued: int = 0
    cache_entries: int = 0


class ApiKeyCreate(BaseModel):
    name: str = "default"
    scopes: list[str] = Field(default_factory=lambda: ["*"])
    expires_in: int | None = None


class ApiKeyRecord(BaseModel):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    created_at: int
    expires_at: int | None = None
    revoked: bool = False
    last_used_at: int | None = None


class ApiKeyCreated(ApiKeyRecord):
    key: str
