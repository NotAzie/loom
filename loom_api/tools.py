"""Tool / function calling for a provider that has no native tool API.

The protocol is prompt-based and deliberately boring:

* the available tools are rendered into the prompt as JSON Schema,
* the model is asked to answer either with a final answer or with a single
  ``{"tool_calls": [...]}`` document,
* the engine executes the calls and feeds the results back as observations.

This is the closest achievable equivalent of native function calling on a web
UI. The wire format exposed to clients is still the OpenAI ``tool_calls`` shape,
so SDKs and agent frameworks work unchanged.
"""
from __future__ import annotations

import ast
import asyncio
import ipaddress
import json
import math
import operator
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from .errors import BadRequest, PermissionDenied
from .utils import extract_json, safe_filename

# --------------------------------------------------------------------------- #
# protocol helpers
# --------------------------------------------------------------------------- #
TOOL_PROTOCOL = """You have access to tools. Each tool is described by a JSON Schema.

To call one or more tools, reply with ONLY a JSON object in this exact shape:
{{"tool_calls": [{{"name": "<tool name>", "arguments": {{<arguments>}}}}]}}

Rules:
- Call only tools from the list. Never invent a tool.
- Argument values must satisfy the tool's schema.
- After tool results are provided, either call more tools or give the final answer.
- When you are not calling a tool, answer normally and do NOT emit a tool_calls object.
- Do not explain the tool call in prose; the JSON object must be the whole reply.
"""


def render_tools(tools: list[dict[str, Any]]) -> str:
    if not tools:
        return ""
    rendered = json.dumps(tools, indent=2, ensure_ascii=False)
    return TOOL_PROTOCOL + "\nAvailable tools:\n```json\n" + rendered + "\n```\n"


def normalize_tool_call(raw: Any) -> dict[str, Any] | None:
    """Normalise every plausible tool-call shape to {name, arguments(dict)}."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    args = raw.get("arguments", raw.get("parameters", raw.get("args")))
    if name is None and isinstance(raw.get("function"), dict):
        fn = raw["function"]
        name = fn.get("name")
        args = fn.get("arguments", args)
    if name is None:
        return None
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except Exception:
            args = {"input": args}
    if args is None:
        args = {}
    if not isinstance(args, dict):
        args = {"value": args}
    return {"name": str(name), "arguments": args}


def parse_tool_calls(text: str) -> list[dict[str, Any]]:
    """Extract tool calls from a model reply, tolerating fences and prose."""
    if not text:
        return []
    candidates: list[Any] = []
    try:
        candidates.append(extract_json(text))
    except Exception:
        pass
    # A JSON array of calls, or an object with a single call, outside a fence.
    for match in re.finditer(r"\{[^{}]*\"(?:tool_calls|name)\"[^{}]*\}", text, flags=re.DOTALL):
        try:
            candidates.append(json.loads(match.group(0)))
        except Exception:
            continue
    calls: list[dict[str, Any]] = []
    for value in candidates:
        if isinstance(value, list):
            for item in value:
                call = normalize_tool_call(item)
                if call:
                    calls.append(call)
        elif isinstance(value, dict):
            if isinstance(value.get("tool_calls"), list):
                for item in value["tool_calls"]:
                    call = normalize_tool_call(item)
                    if call:
                        calls.append(call)
            elif value.get("name") and ("arguments" in value or "parameters" in value):
                call = normalize_tool_call(value)
                if call:
                    calls.append(call)
            elif isinstance(value.get("function"), dict):
                call = normalize_tool_call(value)
                if call:
                    calls.append(call)
    # Deduplicate identical calls while keeping order.
    seen, unique = set(), []
    for call in calls:
        marker = json.dumps(call, sort_keys=True, default=str)
        if marker not in seen:
            seen.add(marker)
            unique.append(call)
    return unique


def tool_result_message(call: dict[str, Any], result: Any) -> str:
    payload = {
        "tool": call["name"],
        "arguments": call.get("arguments", {}),
        "result": result,
    }
    return "Tool result:\n" + json.dumps(payload, ensure_ascii=False, default=str)


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #
@dataclass
class ToolContext:
    session_id: str | None = None
    settings: Any = None
    store: Any = None
    engine: Any = None
    sandbox_dir: Path | None = None
    allow_private_network: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


ToolHandler = Callable[[dict[str, Any], ToolContext], Awaitable[Any]]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    dangerous: bool = False

    def to_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any] | None = None,
        *,
        dangerous: bool = False,
    ) -> Callable[[ToolHandler], ToolHandler]:
        def decorator(fn: ToolHandler) -> ToolHandler:
            self._tools[name] = ToolSpec(
                name=name,
                description=description,
                parameters=parameters or {"type": "object", "properties": {}},
                handler=fn,
                dangerous=dangerous,
            )
            return fn

        return decorator

    def add(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[dict[str, Any]]:
        return [spec.to_openai() for spec in self._tools.values()]

    async def execute(self, call: dict[str, Any], ctx: ToolContext) -> Any:
        spec = self.get(call["name"])
        if spec is None:
            return {"error": f"unknown tool {call['name']!r}", "available": self.names()}
        args = call.get("arguments", {})
        try:
            rendered = json.dumps(args, ensure_ascii=False, default=str)
            limit = getattr(ctx.settings, "max_tool_arguments_chars", 64_000)
            if len(rendered) > limit:
                return {"error": "tool arguments exceed size limit", "limit": limit}
            if spec.name == "http_fetch" and not getattr(ctx.settings, "allow_fetch_tool", True):
                return {"error": "http_fetch tool is disabled"}
            if spec.name in {"file_read", "file_write"} and not getattr(ctx.settings, "allow_file_tools", False):
                return {"error": f"{spec.name} tool is disabled"}
            from .structured import validate

            errors = validate(args, spec.parameters)
            if errors:
                return {"error": "invalid tool arguments", "details": errors}
            timeout = getattr(ctx.settings, "tool_timeout_seconds", 30.0)
            return await asyncio.wait_for(spec.handler(args, ctx), timeout=max(0.1, float(timeout)))
        except Exception as exc:  # tool errors are observations, not crashes
            return {"error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------------- #
# built-in tools
# --------------------------------------------------------------------------- #
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_ALLOWED_FUNCS = {
    n: getattr(math, n)
    for n in dir(math)
    if not n.startswith("_") and callable(getattr(math, n))
}
_ALLOWED_FUNCS.update({"abs": abs, "round": round, "min": min, "max": max, "sum": sum})


def safe_eval(expression: str) -> Any:
    def ev(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            return _BIN_OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = _ALLOWED_FUNCS.get(node.func.id)
            if fn is None:
                raise ValueError(f"function {node.func.id!r} is not allowed")
            return fn(*(ev(a) for a in node.args))
        if isinstance(node, ast.Tuple):
            return tuple(ev(e) for e in node.elts)
        raise ValueError(f"unsupported expression: {ast.dump(node)[:80]}")

    if len(expression) > 1000:
        raise ValueError("expression too long")
    return ev(ast.parse(expression, mode="eval"))


def _is_public_host(host: str) -> bool:
    if host in ("localhost",):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def build_default_registry() -> ToolRegistry:
    reg = ToolRegistry()

    @reg.register(
        "get_time",
        "Return the current date and time in ISO 8601.",
        {
            "type": "object",
            "properties": {"timezone": {"type": "string", "description": "IANA timezone name"}},
        },
    )
    async def _get_time(args: dict[str, Any], ctx: ToolContext) -> Any:
        tz = args.get("timezone")
        if tz:
            try:
                from zoneinfo import ZoneInfo

                return datetime.now(ZoneInfo(tz)).isoformat()
            except Exception as exc:
                return {"error": f"invalid timezone: {exc}"}
        return datetime.now(timezone.utc).isoformat()

    @reg.register(
        "calculator",
        "Evaluate an arithmetic expression safely. Supports + - * / // % ** and math functions.",
        {
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
        },
    )
    async def _calc(args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"result": safe_eval(str(args.get("expression", "0")))}

    @reg.register(
        "http_fetch",
        "Fetch a public http(s) URL and return up to 20k characters of the response body.",
        {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "DELETE"]},
                "headers": {"type": "object"},
                "body": {"type": "string"},
            },
            "required": ["url"],
        },
        dangerous=True,
    )
    async def _fetch(args: dict[str, Any], ctx: ToolContext) -> Any:
        from curl_cffi.requests import AsyncSession

        url = str(args.get("url", ""))
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise BadRequest("only http(s) URLs may be fetched")
        if not ctx.allow_private_network and not _is_public_host(parsed.hostname or ""):
            raise PermissionDenied("private, loopback and reserved hosts are blocked")
        method = str(args.get("method", "GET")).upper()
        async with AsyncSession() as session:
            response = await session.request(
                method,
                url,
                headers=args.get("headers") or {},
                allow_redirects=False,
                data=(args.get("body") or "").encode() if args.get("body") else None,
                timeout=30,
            )
        body = response.text[:20000]
        return {"status": response.status_code, "content": body}

    @reg.register(
        "file_read",
        "Read a UTF-8 text file from the sandbox directory.",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        dangerous=True,
    )
    async def _file_read(args: dict[str, Any], ctx: ToolContext) -> Any:
        root = (ctx.sandbox_dir or Path.cwd()).resolve()
        target = (root / safe_filename(str(args.get("path", "")))).resolve()
        if root not in target.parents and target != root:
            raise PermissionDenied("path escapes the sandbox")
        if not target.exists():
            return {"error": "file not found"}
        return {"path": str(target), "content": target.read_text(errors="replace")[:50000]}

    @reg.register(
        "file_write",
        "Write a UTF-8 text file into the sandbox directory.",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
        dangerous=True,
    )
    async def _file_write(args: dict[str, Any], ctx: ToolContext) -> Any:
        root = (ctx.sandbox_dir or Path.cwd()).resolve()
        root.mkdir(parents=True, exist_ok=True)
        target = (root / safe_filename(str(args.get("path", "")))).resolve()
        if root not in target.parents and target != root:
            raise PermissionDenied("path escapes the sandbox")
        target.write_text(str(args.get("content", "")))
        return {"path": str(target), "bytes": target.stat().st_size}

    @reg.register(
        "memory_set",
        "Persist a key/value fact in this conversation's long-term memory.",
        {
            "type": "object",
            "properties": {"key": {"type": "string"}, "value": {"type": "string"}},
            "required": ["key", "value"],
        },
    )
    async def _memory_set(args: dict[str, Any], ctx: ToolContext) -> Any:
        if not ctx.session_id or ctx.store is None:
            return {"error": "no active session to store memory in"}
        entry = await ctx.store.memory_set(ctx.session_id, str(args["key"]), str(args["value"]))
        return {"stored": entry}

    @reg.register(
        "memory_get",
        "Read a fact from this conversation's long-term memory.",
        {
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
        },
    )
    async def _memory_get(args: dict[str, Any], ctx: ToolContext) -> Any:
        if not ctx.session_id or ctx.store is None:
            return {"error": "no active session"}
        entry = await ctx.store.memory_get(ctx.session_id, str(args["key"]))
        return entry or {"error": "not found"}

    @reg.register(
        "web_search",
        "Search the web through the model's grounded-search capability and return a short answer with sources.",
        {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    )
    async def _web_search(args: dict[str, Any], ctx: ToolContext) -> Any:
        if ctx.engine is None:
            return {"error": "search is not available in this context"}
        return await ctx.engine.grounded_search(str(args.get("query", "")), max_results=5)

    return reg


DEFAULT_REGISTRY = build_default_registry()
