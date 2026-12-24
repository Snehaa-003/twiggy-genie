"""Official MCP Python SDK client bridge for the Gemini agent orchestrator.

Connects to the existing Streamable HTTP ``/mcp`` endpoint using the caller's
Bearer JWT (via in-process ``httpx.ASGITransport`` by default, or external
``MCP_SERVER_URL`` when configured). Also converts MCP tool JSON schemas into
``google.genai.types.FunctionDeclaration`` definitions automatically.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from google.genai import types as genai_types
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

_TYPE_MAP = {
    "string": genai_types.Type.STRING,
    "integer": genai_types.Type.INTEGER,
    "number": genai_types.Type.NUMBER,
    "boolean": genai_types.Type.BOOLEAN,
    "array": genai_types.Type.ARRAY,
    "object": genai_types.Type.OBJECT,
}


def _clean_schema_node(node: dict[str, Any], defs: dict[str, Any]) -> genai_types.Schema:
    """Convert an MCP JSON Schema node to a Gemini ``types.Schema`` recursively."""
    if "$ref" in node:
        ref_name = str(node["$ref"]).split("/")[-1]
        return _clean_schema_node(defs.get(ref_name, {}), defs)

    # Collapse Pydantic Optional[T] anyOf: [T, null]
    nullable = False
    if "anyOf" in node and isinstance(node["anyOf"], list):
        non_null = [sub for sub in node["anyOf"] if sub.get("type") != "null"]
        nullable = len(non_null) < len(node["anyOf"])
        if non_null:
            merged = dict(non_null[0])
            if "description" in node and "description" not in merged:
                merged["description"] = node["description"]
            schema = _clean_schema_node(merged, defs)
            schema.nullable = nullable
            return schema

    raw_type = node.get("type", "object")
    if isinstance(raw_type, list):
        nullable = "null" in raw_type
        raw_type = next((t for t in raw_type if t != "null"), "string")

    g_type = _TYPE_MAP.get(str(raw_type), genai_types.Type.STRING)
    kwargs: dict[str, Any] = {"type": g_type}
    if node.get("description"):
        kwargs["description"] = str(node["description"])
    if nullable:
        kwargs["nullable"] = True
    if "enum" in node and isinstance(node["enum"], list):
        kwargs["enum"] = [str(v) for v in node["enum"]]

    if g_type == genai_types.Type.OBJECT and "properties" in node:
        props: dict[str, genai_types.Schema] = {}
        for pname, pval in node["properties"].items():
            # Never expose internal confirmation_id as a guessable model argument if omitted.
            props[pname] = _clean_schema_node(pval, defs)
        kwargs["properties"] = props
        if node.get("required"):
            kwargs["required"] = [
                r for r in node["required"] if r in props
            ]
    elif g_type == genai_types.Type.ARRAY and "items" in node:
        kwargs["items"] = _clean_schema_node(node["items"], defs)

    return genai_types.Schema(**kwargs)


def mcp_tools_to_gemini_declarations(tools: list[Any]) -> list[genai_types.FunctionDeclaration]:
    """Convert MCP ``list_tools()`` objects into Gemini FunctionDeclarations."""
    declarations: list[genai_types.FunctionDeclaration] = []
    for tool in tools:
        raw_schema = dict(tool.inputSchema or {"type": "object", "properties": {}})
        defs = dict(raw_schema.get("$defs", {}))
        params_schema = _clean_schema_node(raw_schema, defs)
        declarations.append(
            genai_types.FunctionDeclaration(
                name=tool.name,
                description=tool.description or "",
                parameters=params_schema,
            )
        )
    return declarations


def parse_mcp_call_result(result: Any) -> tuple[bool, dict[str, Any]]:
    """Return ``(is_error, parsed_json_dict)`` from an MCP ``CallToolResult``."""
    if getattr(result, "isError", False):
        text = next((c.text for c in result.content if hasattr(c, "text")), "{}")
        if not text.lstrip().startswith("{") and "{" in text:
            text = text[text.index("{") :]
        try:
            return True, json.loads(text)
        except json.JSONDecodeError:
            return True, {"error": {"code": "TOOL_ERROR", "message": text}}

    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        return False, dict(structured)

    text = next((c.text for c in result.content if hasattr(c, "text")), "{}")
    try:
        data = json.loads(text)
        return False, data if isinstance(data, dict) else {"result": data}
    except json.JSONDecodeError:
        return False, {"text": text}


@asynccontextmanager
async def open_mcp_client(
    *,
    bearer_token: str,
    fastapi_app: Any | None = None,
    mcp_server_url: str | None = None,
    timeout_seconds: float = 30.0,
) -> AsyncIterator[ClientSession]:
    """Open an authenticated official MCP ClientSession over Streamable HTTP."""
    headers = {"Authorization": f"Bearer {bearer_token}"}
    if mcp_server_url:
        http_client = httpx.AsyncClient(headers=headers, timeout=timeout_seconds)
        target_url = mcp_server_url
    elif fastapi_app is not None:
        transport = httpx.ASGITransport(app=fastapi_app)
        http_client = httpx.AsyncClient(
            transport=transport,
            base_url="http://twiggy-mcp.local",
            headers=headers,
            timeout=timeout_seconds,
        )
        target_url = "http://twiggy-mcp.local/mcp"
    else:
        raise ValueError("Either mcp_server_url or fastapi_app must be provided.")

    async with http_client:
        async with streamable_http_client(target_url, http_client=http_client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
