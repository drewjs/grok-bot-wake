#!/usr/bin/env python3
"""Tests for connecting, renaming and removing Claude Projects."""
import sys

sys.dont_write_bytecode = True
from harness import *

try:
    bridge = Bridge()
    bridge.tool("add_project", name="alpha", session_id="session_example1")
    text = bridge.tool("add_project", name="beta-2", session_id="session_example2")
    assert "alpha" in text and "beta-2" in text, text
    assert bridge.stored("projects.json") == {"alpha": "session_example1", "beta-2": "session_example2"}
    job = bridge.send("Hello", project="beta-2")
    assert calls()[-1][-1] == "session_example2"
    assert bridge.tool("list_projects") == "alpha: 0 open jobs\nbeta-2: 1 open jobs"
    print("PASS an added project worked right away")

    before = bridge.stored("projects.json")
    assert "alpha" in bridge.error("add_project", name="alpha", session_id="session_example3")
    assert "already connected" in bridge.error("add_project", name="gamma", session_id="session_example1")
    for name in ["Gamma", "gam ma", "-gamma", "gamma\n", "", "g" * 51]:
        bridge.error("add_project", name=name, session_id="session_example3")
        bridge.error("rename_project", name="alpha", new_name=name)
    for session in ["example3", "session_", "session_a-b", "session_example3\n", "https://claude.ai/code/session_example3",
                    "session_" + "x" * 65]:
        bridge.error("add_project", name="gamma", session_id=session)
    assert "beta-2" in bridge.error("rename_project", name="alpha", new_name="beta-2")
    bridge.error("rename_project", name="gamma", new_name="delta")
    bridge.error("remove_project", name="gamma")
    assert bridge.stored("projects.json") == before
    print("PASS bad and duplicate names and IDs were refused")

    bridge.tool("rename_project", name="beta-2", new_name="b" * 50)
    assert bridge.stored("projects.json") == {"alpha": "session_example1", "b" * 50: "session_example2"}
    bridge = bridge.restart()
    assert "%s [%s] " % (job, "b" * 50) in bridge.tool("list_jobs")
    bridge.send("Hello again", request_id=job)
    assert calls()[-1][-1] == "session_example2"
    bridge.error("message_claude_project", message="Hello", project="beta-2")
    bridge.tool("rename_project", name="b" * 50, new_name="beta")
    print("PASS a renamed project kept its session and its jobs")

    assert job in bridge.error("remove_project", name="beta")
    assert "beta: 1 open jobs" in bridge.tool("list_projects")
    bridge.error("close_job", request_id="req_00000000")
    bridge.tool("close_job", request_id=job)
    count = len(calls())
    bridge.tool("remove_project", name="beta")
    bridge = bridge.restart()
    assert bridge.tool("list_projects") == "alpha: 0 open jobs"
    bridge.error("message_claude_project", message="Hello", project="beta")
    bridge.error("message_claude_project", message="Hello", request_id=job)
    assert len(calls()) == count and bridge.tool("list_jobs") == "No open jobs."
    bridge.tool("add_project", name="gamma", session_id="session_example2")
    print("PASS a project was removed only after its jobs were closed")
    finish()
finally:
    cleanup()
