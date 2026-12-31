#!/usr/bin/env python3
"""Integration tests for delegated sub-threads that wait for the owner, which T3's thread list leaves out."""
import json, sys, time

sys.dont_write_bytecode = True
from harness import *

GRACE = 5
PRIVATE = "PRIVATE REQUEST CONTENT"

def add_thread(tid, relationship="subagent", parent="parent", project="p1", archived=None, payload=None):
    sql(database, "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, NULL, ?)", tid, project,
        "Title of " + tid, archived,
        payload or json.dumps({"lineage": {"relationshipToParent": relationship, "parentThreadId": parent}}))

def add_request(rid, tid, kind="command", age=0, capability="live", payload=None):
    created = stamp(-age)
    sql(database, "INSERT INTO orchestration_v2_projection_runtime_requests VALUES (?, ?, ?, 'pending', ?, ?)", rid, tid, kind,
        created, payload or json.dumps({"responseCapability": {"type": capability}, "command": PRIVATE}))
    return created

def answer(rid):
    sql(database, "UPDATE orchestration_v2_projection_runtime_requests SET status = 'resolved' WHERE runtime_request_id = ?", rid)

def alerts(tid):
    return [data for _, _, data in requests if data.get("threadId") == tid]

def detected(tid):
    return [line for line in log().splitlines() if "detected thread=%s " % tid in line]

try:
    cli("install", "--webhook", url + "/hook", "--project", "Project")
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    configure(pollSeconds=0.3, retrySeconds=0.5, questionGraceSeconds=GRACE)
    off = "sub-thread alerts are off: no such table: orchestration_v2_projection_runtime_requests"
    wait_for(lambda: off in log())
    put_thread("normal")
    wait_for(lambda: alerts("normal"))
    assert log().rsplit("watcher started", 1)[1].count("sub-thread alerts are off") == 1
    sql(database, "CREATE TABLE orchestration_v2_projection_threads(thread_id TEXT PRIMARY KEY, project_id TEXT, title TEXT, "
                  "archived_at TEXT, deleted_at TEXT, payload_json TEXT)")
    sql(database, "CREATE TABLE orchestration_v2_projection_runtime_requests(runtime_request_id TEXT PRIMARY KEY, "
                  "thread_id TEXT, kind TEXT, status TEXT, created_at TEXT, payload_json TEXT)")
    wait_for(lambda: "recovered sub-thread alerts" in log())
    print("PASS without T3's request tables only this feature was off")

    # Requests from before the watcher first saw the project are not reported, so let its baseline age.
    time.sleep(1)
    add_thread("parent", relationship=None, parent=None)
    add_thread("child")
    created = add_request("approval", "child")
    start = time.time()
    wait_for(lambda: alerts("child"))
    assert time.time() - start < GRACE - 0.5
    event = dict(alerts("child")[0])
    assert event.pop("eventId") and event.pop("machine")
    assert event == dict(threadId="child", title="Title of child", status="needs_input", eventTime=created, project="Project",
                         repo=None, parentThreadId="parent", parentTitle="Title of parent"), event
    assert "detected thread=child status=needs_input parent=parent kind=command title='Title of child'" in log()
    print("PASS a sub-thread's approval was reported at once, with its parent")

    for tid in ("asks", "asks-parent"):
        add_thread(tid)
    add_request("question", "asks", "user_input")
    add_request("answered-by-parent", "asks-parent", "user_input")
    time.sleep(1.5)
    assert not alerts("asks")
    answer("answered-by-parent")
    wait_for(lambda: alerts("asks"))
    print("PASS a question was held, so that the parent agent could answer it first")

    # None of these wait for the owner, and the broken ones must not hide the others.
    for tid, thread, request in (
            ("fork", dict(relationship="fork"), {}),
            ("archived", dict(archived="now"), {}),
            ("unknown-kind", {}, dict(kind="auth_refresh")),
            ("dead", {}, dict(capability="not_resumable")),
            ("other-project", dict(project="p2"), {}),
            ("too-early", {}, dict(age=3600)),
            ("broken-thread", dict(payload="{"), {}),
            ("broken-request", {}, dict(payload="{"))):
        add_thread(tid, **thread)
        add_request("request-" + tid, tid, **request)
    put_thread("listed", relationshipToParent="subagent")
    put_thread("listed-question", "running", waitingForInput=True, relationshipToParent="subagent")
    add_thread("last")
    add_request("last", "last", "permission")
    wait_for(lambda: alerts("last"))
    time.sleep(1)
    quiet = ("fork", "archived", "unknown-kind", "dead", "other-project", "too-early", "broken-thread", "broken-request",
             "listed", "listed-question", "asks-parent")
    assert not any(alerts(tid) or detected(tid) for tid in quiet)
    print("PASS other requests and listed sub-threads were ignored")

    cli("stop")
    add_thread("while-stopped")
    add_request("while-stopped", "while-stopped", "file-change")
    sql(dest / "state.sqlite", "UPDATE projects SET baseline = ?", stamp(-48 * 3600))
    add_thread("yesterday")
    add_request("yesterday", "yesterday", age=25 * 3600)
    cli("start")
    watching("p1")
    wait_for(lambda: alerts("while-stopped"))
    wait_for(lambda: "skipped thread=yesterday status=needs_input project='Project' repo=none: older than 24 hours" in log())
    time.sleep(1)
    assert all(len(alerts(tid)) == len(detected(tid)) == 1 for tid in ("child", "asks", "last", "while-stopped"))
    assert not alerts("yesterday")
    print("PASS each request was reported once, also across a restart")

    answer("approval")
    add_request("second", "child", "file-read")
    wait_for(lambda: len(alerts("child")) == 2)
    assert alerts("child")[0]["eventId"] != alerts("child")[1]["eventId"]
    add_thread("both")
    refused.add("both")
    add_request("both-question", "both", "user_input", age=60)
    wait_for(lambda: len(detected("both")) == 1)
    add_request("both-approval", "both", "mcp-elicitation")
    wait_for(lambda: len(detected("both")) == 2)
    assert "kind=user_input" in detected("both")[0] and "kind=mcp-elicitation" in detected("both")[1]
    answer("both-question")
    answer("both-approval")
    wait_for(lambda: "dropped thread=both status=needs_input bot=default: no longer waiting for input" in log())
    refused.clear()
    time.sleep(1.5)
    assert not any(e.get("threadId") == "both" for e in events)
    print("PASS the next request was reported, approvals came first, and answered requests were dropped")

    assert PRIVATE not in log() + json.dumps(requests)
    cli("uninstall", "--delete-key")
    assert not dest.exists()
finally:
    cleanup()
