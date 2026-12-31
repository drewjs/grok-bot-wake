#!/usr/bin/env python3
"""Integration tests for saved deliveries: retries, restarts, replaced events and giving up. Takes about a minute."""
import os, signal, sys, time

sys.dont_write_bytecode = True
from harness import *

def accepted(tid):
    return [e for e in events if e.get("threadId") == tid]

def tries(tid):
    return [data["eventId"] for _, _, data in requests if data.get("threadId") == tid]

def state(statement, *values):
    return sql(dest / "state.sqlite", statement, *values)

def fail_once(tid, *args, **kw):
    """Report a thread to a webhook that refuses it, and wait until the event is waiting for its next try."""
    refused.add(tid)
    put_thread(tid, *args, **kw)
    wait_for(lambda: "thread=%s " % tid in log() and "HTTP 500" in log().rsplit("post thread=%s " % tid, 1)[-1])

def ask(tid, **kw):
    fail_once(tid, "running", waitingForInput=True, **kw)

try:
    cli("install", "--webhook", url + "/hook", "--project", "Project")
    configure(pollSeconds=0.3, retrySeconds=0.5)
    assert (dest / "state.sqlite").stat().st_mode & 0o777 == 0o600
    assert "Waiting to be sent" not in cli("status")
    put_thread("early")
    wait_for(lambda: "post thread=early status=completed bot=default -> skipped (no secret file yet), will retry" in log())
    assert "Waiting to be sent to default: 1 (last result: skipped (no secret file yet))" in cli("status")
    assert not requests
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    wait_for(lambda: accepted("early"))
    wait_for(lambda: "Waiting to be sent" not in cli("status"))
    assert log().count("post thread=early") == 2
    print("PASS an event from before the key was saved arrived after set-key")

    fail_once("broken")
    put_thread("fine")
    wait_for(lambda: accepted("fine") and len(tries("broken")) > 2)
    assert "Waiting to be sent to default: 1 (last result: HTTP 500)" in cli("status")
    refused.clear()
    wait_for(lambda: accepted("broken"))
    time.sleep(1)
    assert len(accepted("broken")) == len(accepted("fine")) == 1
    assert len(set(tries("broken"))) == 1 and tries("broken")[0] != tries("fine")[0]
    assert log().count("thread=broken status=completed bot=default -> HTTP 500") == 1  # the same failure is logged once
    print("PASS a refused event was retried with one event id, and did not hold up another")

    put_thread("running", "running")
    put_thread("stale", "running")
    fail_once("killed")
    wait_for(lambda: state("SELECT count(*) FROM threads WHERE thread_id IN ('running', 'stale')") == [(2,)])
    os.kill(watchers()[0], signal.SIGKILL)
    cli("stop")  # launchd may have started it again already
    refused.clear()
    state("UPDATE deliveries SET next_attempt = next_attempt + 9999")
    put_thread("running")
    put_thread("stale", updatedAt=stamp(-25 * 3600))
    put_thread("new")
    cli("start")
    watching("p1")
    wait_for(lambda: accepted("killed") and accepted("running") and accepted("new"))
    wait_for(lambda: "skipped thread=stale status=completed project='Project' repo=none: older than 24 hours" in log())
    time.sleep(1)
    assert len(set(tries("killed"))) == 1 and not tries("stale")
    assert all(len(accepted(tid)) == 1 for tid in ("early", "broken", "fine", "killed", "running", "new"))
    assert "baseline project=p1 threads=7 (continuing from saved state)" in log()
    print("PASS kill -9 lost no event, and a restart reported what ended meanwhile")

    fail_once("twice", "failed", "r1")
    put_thread("twice", "completed", "r2")
    wait_for(lambda: "dropped thread=twice status=failed bot=default: replaced by a newer event" in log())
    ask("answered")
    put_thread("answered", "running")
    wait_for(lambda: "dropped thread=answered status=needs_input bot=default: no longer waiting for input" in log())
    fail_once("continued", "completed", "r1")
    put_thread("continued", "running", "r2")
    wait_for(lambda: state("SELECT status FROM threads WHERE thread_id = 'continued'") == [("running",)])
    refused.clear()
    wait_for(lambda: accepted("twice") and accepted("continued"))
    time.sleep(2)
    assert [e["status"] for e in accepted("twice")] == ["completed"] and len(set(tries("twice"))) == 2
    assert len(accepted("continued")) == 1 and not accepted("answered")
    print("PASS a newer event replaced the waiting one, and an answered question was dropped")

    delays["/hook"] = 2
    put_thread("moving", "failed", "r1")
    wait_for(lambda: tries("moving"))
    put_thread("moving", "completed", "r2")
    wait_for(lambda: "dropped thread=moving" in log())
    delays.clear()
    wait_for(lambda: accepted("moving"))
    time.sleep(1)
    assert len(tries("moving")) == 2 and "thread=moving status=failed bot=default -> " not in log()
    assert "Waiting to be sent" not in cli("status")
    print("PASS an event replaced while it was being sent was not sent again")

    sql(database, "ALTER TABLE projection_projects RENAME COLUMN workspace_root TO folder")
    wait_for(lambda: "not in the expected format" in log())
    put_thread("unreadable")
    time.sleep(1)
    assert not tries("unreadable")
    sql(database, "ALTER TABLE projection_projects RENAME COLUMN folder TO workspace_root")
    wait_for(lambda: accepted("unreadable"))
    print("PASS an unreadable T3 database did not erase the saved state")

    fail_once("expired")
    cli("stop")
    refused.clear()
    state("UPDATE deliveries SET created = created - 25 * 3600")
    cli("start")
    wait_for(lambda: "gave up thread=expired status=completed bot=default after 24 hours, last result: HTTP 500" in log())
    assert not accepted("expired") and "Waiting to be sent" not in cli("status")
    print("PASS an event was given up after 24 hours")

    sql(database, "UPDATE projection_projects SET deleted_at = 'now'")
    wait_for(lambda: "project no longer present project=p1" in log())
    assert state("SELECT * FROM threads") == state("SELECT * FROM projects") == []
    put_thread("unseen")
    sql(database, "UPDATE projection_projects SET deleted_at = NULL")
    wait_for(lambda: "(no notifications)" in log().rsplit("project no longer present", 1)[1])
    time.sleep(1)
    assert not tries("unseen")
    print("PASS a project that came back started from a new baseline")

    cli("stop")
    (dest / "state.sqlite").write_text("not a database, but long enough to look like a file that was damaged " * 20)
    assert "Could not read what is waiting" in cli("status")
    (dest / "state.sqlite").chmod(0o644)
    (dest / "state.sqlite-wal").write_text("left over")
    count = len(requests)
    cli("start")
    watching("p1")
    assert log().count("saved state was damaged (file is not a database) and moved to state-damaged-") == 1
    aside = sorted(dest.glob("state-damaged-*"))
    assert {p.name.partition(".")[2] for p in aside} >= {"sqlite", "sqlite-wal"}, aside
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in aside + [dest / "state.sqlite"])
    assert "not a database" in next(p for p in aside if p.suffix == ".sqlite").read_text()
    assert "(no notifications)" in log().rsplit("watcher started", 1)[1]
    put_thread("after-damage")
    wait_for(lambda: accepted("after-damage"))
    time.sleep(1)
    assert len(requests) == count + 1  # nothing about the threads that ended before
    print("PASS damaged state was moved aside, and the watcher started fresh")

    fail_once("damaged-page")
    cli("stop")
    refused.clear()
    page = state("PRAGMA page_size")[0][0] * (state("SELECT rootpage FROM sqlite_master WHERE name = 'threads'")[0][0] - 1)
    with open(dest / "state.sqlite", "r+b") as f:
        f.seek(page)
        f.write(b"\xaa" * 100)
    cli("start")
    watching("p1")
    assert log().count("saved state was damaged") == 2 and "Waiting to be sent" not in cli("status")
    cli("uninstall", "--delete-key")
    assert not dest.exists()
    print("PASS damage inside the file was found at start, and uninstall removed every copy")
finally:
    cleanup()
