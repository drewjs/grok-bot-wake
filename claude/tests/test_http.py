#!/usr/bin/env python3
"""Tests for the HTTP and JSON-RPC side of the Claude server."""
import json, sys

sys.dont_write_bytecode = True
from harness import *

PING = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
NOT_OBJECTS = [[], [1], "", "text", 0, 5, False, True]

try:
    bridge = Bridge(projects=ONE)
    for auth in [None, "", "Bearer", "Bearer ", "Bearer wrong", bridge.token, "Basic " + bridge.token,
                 "Bearer " + bridge.token + "x", "Bearer " + bridge.token[:-1], "Bearer \xe9"]:
        assert bridge.http(PING, auth=auth) == (401, ""), auth
    assert bridge.http(PING)[0] == 200
    print("PASS only the exact token was accepted")

    for path in ["/", "/mcp/", "/token", "/config.json"]:
        assert bridge.http(PING, path=path) == (404, ""), path
    assert bridge.http(method="GET") == (405, "")
    assert bridge.http(length=65537) == (413, "")
    assert bridge.http(PING.ljust(65536))[0] == 200
    for body in [b"{", b"text", b"\xff", b"null", b'"text"', b"5", b"[" + PING + b"]", b"[" * 60000]:
        assert bridge.http(body) == (400, ""), body[:20]
    print("PASS wrong path, method, size and body")

    lsof = shutil.which("lsof", path="/usr/sbin:/usr/bin")
    if lsof:
        out = subprocess.check_output([lsof, "-nP", "-a", "-p", str(bridge.process.pid), "-iTCP", "-sTCP:LISTEN", "-Fn"],
                                      universal_newlines=True)
        assert [line for line in out.splitlines() if line[0] == "n"] == ["n127.0.0.1:%d" % bridge.port], out
        print("PASS only this computer can connect")

    result = bridge.rpc("initialize", params={"protocolVersion": "2025-06-18", "capabilities": {}})
    assert result["protocolVersion"] == "2025-06-18" and "tools" in result["capabilities"], result
    assert bridge.rpc("ping") == {}
    tools = {tool["name"]: tool["inputSchema"] for tool in bridge.rpc("tools/list")["tools"]}
    assert {name: (set(schema["properties"]), schema.get("required", [])) for name, schema in tools.items()} == {
        "message_claude_project": ({"message", "project", "request_id", "time_limit_minutes"}, ["message"]),
        "start_thread": ({"task", "repo", "time_limit_minutes"}, ["task"]),
        "list_jobs": (set(), []),
        "close_job": ({"request_id"}, ["request_id"]),
        "add_project": ({"name", "session_id"}, ["name", "session_id"]),
        "add_thread": ({"name", "session_id"}, ["name", "session_id"]),
        "list_projects": (set(), []),
        "rename_project": ({"name", "new_name"}, ["name", "new_name"]),
        "remove_project": ({"name"}, ["name"]),
    }
    for request_id in ["text", 0, None]:
        body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": "ping"}).encode()
        assert json.loads(bridge.http(body)[1]) == {"jsonrpc": "2.0", "id": request_id, "result": {}}
    print("PASS initialize, ping and tool list")

    add = {"name": "add_project", "arguments": {"name": "beta", "session_id": "session_example2"}}
    assert bridge.http(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()) == (202, "")
    assert bridge.http(json.dumps({"jsonrpc": "2.0", "method": "tools/call", "params": add}).encode()) == (202, "")
    assert "beta" not in bridge.tool("list_projects")
    print("PASS notifications got no answer and changed nothing")

    for value in NOT_OBJECTS:
        for method in ["initialize", "tools/list", "tools/call"]:
            assert bridge.rpc(method, params=value) == -32602, (method, value)
        assert bridge.rpc("tools/call", params={"name": "list_projects", "arguments": value}) == -32602, value
    for params in [{"name": "list_projects"}, {"name": "list_projects", "arguments": None}]:
        assert "alpha" in bridge.rpc("tools/call", params=params)["content"][0]["text"]
    for method in ["unknown", "", None, 5, [], {}]:
        assert bridge.rpc(method, params=None) == -32601, method
    for name in ["unknown", "", None, 5, [], {}]:
        assert bridge.rpc("tools/call", params={"name": name}) == -32601, name
    print("PASS odd JSON-RPC requests got a JSON-RPC error")

    valid = {
        "message_claude_project": {"message": "Hello", "project": "alpha"},
        "close_job": {"request_id": "req_00000000"},
        "add_project": {"name": "beta", "session_id": "session_example2"},
        "add_thread": {"name": "beta", "session_id": "session_example2"},
        "rename_project": {"name": "alpha", "new_name": "beta"},
        "remove_project": {"name": "alpha"},
    }
    for name, arguments in valid.items():
        for key in set(tools[name]["properties"]) - {"time_limit_minutes"}:
            for value in [[], {}, 5, 1.5, True, "", "\0", "\ud800"]:
                bridge.error(name, **{**arguments, key: value})
        bridge.error(name)
    assert bridge.tool("list_projects") == "alpha: 0 open jobs" and not calls()
    print("PASS odd tool arguments were refused")

    bridge.folder.chmod(0o500)
    assert bridge.rpc("tools/call", params=add) == -32603
    bridge.folder.chmod(0o700)
    assert bridge.rpc("ping") == {}
    print("PASS a failed save got a JSON-RPC error")
    finish()
finally:
    cleanup()
