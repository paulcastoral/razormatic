"""Unit tests for the zero-dependency Razormatic MCP server."""
from __future__ import annotations

import json

from razormatic import mcp_server


def test_mcp_initialize_and_notifications():
    init = mcp_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert init["id"] == 1
    assert init["result"]["protocolVersion"] == mcp_server.PROTOCOL_VERSION
    assert init["result"]["serverInfo"]["name"] == "razormatic"
    assert mcp_server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert mcp_server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}


def test_mcp_tools_list_excludes_handlers():
    resp = mcp_server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tools = resp["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"list_projects", "get_project", "get_harvest", "copy_drum_pattern", "place_drums", "assign_pad"} <= names
    assert all("handler" not in t for t in tools)


def test_mcp_tool_call_success_and_error(monkeypatch):
    monkeypatch.setitem(mcp_server._TOOL_MAP, "list_projects", lambda _a: [{"id": "p1", "name": "Test"}])
    ok = mcp_server.handle_message({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "list_projects", "arguments": {}},
    })
    assert ok["result"]["isError"] is False
    assert json.loads(ok["result"]["content"][0]["text"]) == [{"id": "p1", "name": "Test"}]

    missing = mcp_server.handle_message({
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {"name": "does_not_exist", "arguments": {}},
    })
    assert missing["error"]["code"] == -32601
