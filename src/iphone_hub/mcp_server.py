"""Optional official MCP SDK transports for the fixed local phone tools."""

from __future__ import annotations

import base64
import hmac
import json
import re
import sys

import anyio
import uvicorn
from mcp import stdio_server, types
from mcp.server import Server
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import Config
from .daemon_client import MCPDaemon
from .mcp_tools import TOOLS, invoke


def create_mcp(cfg: Config) -> Server:
    daemon = MCPDaemon(cfg)
    stop_limiter = anyio.CapacityLimiter(1)
    tools = {name: types.Tool(name=name, description=doc, input_schema=model.model_json_schema())
             for name, (model, doc) in TOOLS.items()}

    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=list(tools.values()))

    async def call_tool(ctx, params):
        # Do not block the event loop (notably phone_stop) waiting on daemon I/O.
        result, images = await anyio.to_thread.run_sync(
            invoke, cfg, daemon, params.name, params.arguments or {},
            limiter=stop_limiter if params.name == "phone_stop" else None,
        )
        content = [types.TextContent(text=json.dumps(result, ensure_ascii=False))]
        if isinstance(images, bytes):
            images = [images]
        for jpeg in images or ():
            content.append(types.ImageContent(data=base64.b64encode(jpeg).decode("ascii"), mime_type="image/jpeg"))
        return types.CallToolResult(content=content, structured_content=result, is_error=not result["ok"])

    return Server("apple-hid-agent", on_list_tools=list_tools, on_call_tool=call_tool,
                  get_tool_input_schema=lambda name: tools[name].input_schema if name in tools else None)


def http_app(server: Server, cfg: Config) -> ASGIApp:
    """Authenticate *all* HTTP methods, before SDK discovery, body parsing or routing."""
    token = cfg.mcp_bearer_token
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token) or token in (cfg.web_api_token, cfg.openai_api_key):
        raise ValueError("Set an independent random MCP_BEARER_TOKEN (32-256 URL-safe characters)")
    if not 1 <= cfg.mcp_port <= 65535 or cfg.mcp_port == cfg.web_port:
        raise ValueError("MCP_PORT must be a valid port different from WEB_PORT")
    host = f"127.0.0.1:{cfg.mcp_port}"
    origin = "http://" + host
    app = server.streamable_http_app(
        stateless_http=True, json_response=True, max_request_body_size=64 * 1024,
        transport_security=TransportSecuritySettings(allowed_hosts=[host], allowed_origins=[origin]),
    )

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await app(scope, receive, send)

        async def no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["cache-control"] = "no-store, no-transform"
            await send(message)

        headers = Headers(scope=scope)
        auth = headers.getlist("authorization")
        scheme, _, value = auth[0].partition(" ") if len(auth) == 1 else ("", "", "")
        if headers.getlist("host") != [host] or headers.getlist("origin") not in ([], [origin]):
            response = Response(status_code=403)
        elif scheme.lower() != "bearer" or not hmac.compare_digest(value.encode(), token.encode()):
            response = Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        elif scope["query_string"] or "cookie" in headers:
            response = Response(status_code=400)
        elif scope["path"] != "/mcp":
            response = Response(status_code=404)
        else:
            return await app(scope, receive, no_store)
        await response(scope, receive, no_store)

    return guarded


async def _stdio(server: Server) -> None:
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def serve_mcp(cfg: Config, transport: str) -> int:
    try:
        server = create_mcp(cfg)
        if transport == "stdio":
            anyio.run(_stdio, server)
        elif transport == "streamable-http":
            uvicorn.run(http_app(server, cfg), host="127.0.0.1", port=cfg.mcp_port, ws="none",
                        proxy_headers=False, access_log=False, log_level="warning")
        else:
            raise ValueError("Unknown MCP transport")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0
