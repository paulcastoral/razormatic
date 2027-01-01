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
    v1_expected = {"list_projects", "get_project", "get_harvest", "copy_drum_pattern", "place_drums", "assign_pad"}
    v2_expected = {
        "add_source_track",
        "reanalyze_source_beats",
        "split_source_stems",
        "detect_sections",
        "upsert_lane",
        "place_clips",
        "set_automation",
        "export_ableton_als",
    }
    assert v1_expected <= names
    assert v2_expected <= names
    assert len(tools) == 20
    assert all("handler" not in t for t in tools)


def test_mcp_v2_tool_schema_and_validation(tmp_path, monkeypatch):
    from razormatic.project import Project

    proj_dir = tmp_path / "demo-v2"
    proj_dir.mkdir()
    (proj_dir / "project.json").write_text(json.dumps({"id": "demo-v2", "name": "Demo v2"}))
    proj = Project(proj_dir)
    monkeypatch.setattr(mcp_server, "_project", lambda pid: proj)

    r_lane = mcp_server.handle_message({
        "jsonrpc": "2.0",
        "id": 10,
        "method": "tools/call",
        "params": {
            "name": "upsert_lane",
            "arguments": {"pid": "demo-v2", "lane_id": "l1", "name": "Drums", "ableton_bus": "DRUMS"},
        },
    })
    assert r_lane["result"]["isError"] is False
    assert proj.schema_version == 2

    bad_bus = mcp_server.handle_message({
        "jsonrpc": "2.0",
        "id": 11,
        "method": "tools/call",
        "params": {
            "name": "upsert_lane",
            "arguments": {"pid": "demo-v2", "lane_id": "l2", "name": "Bad", "ableton_bus": "INVALID"},
        },
    })
    assert bad_bus["result"]["isError"] is True

    r_clips = mcp_server.handle_message({
        "jsonrpc": "2.0",
        "id": 12,
        "method": "tools/call",
        "params": {
            "name": "place_clips",
            "arguments": {
                "pid": "demo-v2",
                "lane_id": "l1",
                "mode": "replace",
                "clips": [{
                    "source_id": "src_a",
                    "stem": "drums",
                    "src_start_bar": 1,
                    "src_length_bars": 8,
                    "dest_start_bar": 1,
                    "dest_length_bars": 8,
                }],
            },
        },
    })
    assert r_clips["result"]["isError"] is False
    assert len(proj.meta["arrangement"]["lanes"][0]["clips"]) == 1

    r_auto = mcp_server.handle_message({
        "jsonrpc": "2.0",
        "id": 13,
        "method": "tools/call",
        "params": {
            "name": "set_automation",
            "arguments": {
                "pid": "demo-v2",
                "lane_id": "l1",
                "param": "volume_db",
                "points": [{"bar": 1, "value": -6.0}, {"bar": 5, "value": 0.0}],
            },
        },
    })
    assert r_auto["result"]["isError"] is False
    assert len(proj.meta["arrangement"]["lanes"][0]["automation"]) == 1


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
