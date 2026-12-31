#!/usr/bin/env python3
"""Tests for sending messages to Claude Projects."""
import json, sys, time
from concurrent.futures import ThreadPoolExecutor

sys.dont_write_bytecode = True
from harness import *

def prompt_of(rid, kind, message, session):
    """Check the newest run of the stand-in and return the rules that followed the message."""
    program, flag, prompt, cloud, target = calls()[-1]
    assert [program, flag, cloud, target] == [str(stand_in), "-p", "--cloud", session], calls()[-1]
    start = "[Message from Grok Bot, request_id=%s]\n%s:\n%s\n" % (rid, kind, message)
    assert prompt.startswith(start), prompt
    return prompt[len(start):]

try:
    bridge = Bridge(projects=ONE)
    message = ('Say "hi" to $(whoami), `id` and ${HOME}; it\'s 100% {rid} {url} \\n\n'
               '\nsecond line\t| > /dev/null & # caf\u00e9 \u6f22 --cloud session_other\n  ')
    text = bridge.tool("message_claude_project", message=message)
    [rid] = json.loads((bridge.folder / "jobs.json").read_text())
    assert re.fullmatch("req_[0-9a-f]{8}", rid)
    assert text == "Queued for Claude. project=alpha request_id=%s project_url=https://claude.ai/code/session_example1" % rid
    assert len(calls()) == 1
    rules = prompt_of(rid, "New request", message, "session_example1")
    assert "one POST to %s with" % WEBHOOK in rules and '"request_id" set to "%s"' % rid in rules, rules
    assert "Time limit: 30 minutes" in rules and "https://claude.ai/code/session_example1" in rules, rules
    assert "{" not in rules, rules
    print("PASS a new request reached Claude exactly as written")

    rid = bridge.send("Start", time_limit_minutes=90)
    assert "Time limit: 90 minutes" in prompt_of(rid, "New request", "Start", "session_example1")
    assert bridge.send("Yes", request_id=rid) == rid
    rules = prompt_of(rid, "Follow-up", "Yes", "session_example1")
    assert "Time limit: 90 minutes" in rules and '"request_id" set to "%s"' % rid in rules, rules
    assert bridge.send("Go on", request_id=rid, project="alpha", time_limit_minutes=5) == rid
    assert "Time limit: 90 minutes" in prompt_of(rid, "Follow-up", "Go on", "session_example1")
    bridge.tool("close_job", request_id=rid)
    assert rid not in bridge.tool("list_jobs")
    bridge.send("One more thing", request_id=rid)
    assert rid in bridge.tool("list_jobs")
    print("PASS follow-ups kept the job's ID, project and limit, and reopened it")

    bridge.tool("add_project", name="beta", session_id="session_example2")
    count, jobs = len(calls()), bridge.tool("list_jobs")
    for other in ["req_00000000", "req_1", "", rid + "0"]:
        bridge.error("message_claude_project", message="Hello", request_id=other)
    assert "alpha" in bridge.error("message_claude_project", message="Hello", request_id=rid, project="beta")
    text = bridge.error("message_claude_project", message="Hello")
    assert "alpha" in text and "beta" in text, text
    bridge.error("message_claude_project", message="Hello", project="gamma")
    for bad in ["", " \n\t", "x" * 4001, "a\0b", "\ud800", "\udcff"]:
        bridge.error("message_claude_project", message=bad, project="alpha")
    for bad in [0, -1, 241, "30", 1.5, True]:
        bridge.error("message_claude_project", message="Hello", project="alpha", time_limit_minutes=bad)
    assert len(calls()) == count and bridge.tool("list_jobs") == jobs
    print("PASS refused messages were not sent and left no job")

    for name, session in TWO.items():
        prompt_of(bridge.send("For " + name, project=name), "New request", "For " + name, session)
    for limit in [1, 240]:
        rid = bridge.send("Limit", project="beta", time_limit_minutes=limit)
        assert "Time limit: %d minutes" % limit in prompt_of(rid, "New request", "Limit", "session_example2")
    prompt_of(bridge.send("x" * 4000, project="beta"), "New request", "x" * 4000, "session_example2")
    print("PASS the named project got the message, up to the largest limits")

    empty, count = Bridge(), len(calls())
    assert empty.tool("list_projects") == "No projects connected."
    empty.error("message_claude_project", message="Hello")
    empty.error("message_claude_project", message="Hello", project="alpha")
    assert len(calls()) == count and empty.tool("list_jobs") == "No open jobs."
    print("PASS nothing was sent without a project")

    bridge = Bridge(projects=ONE)
    rid = bridge.send("Start")
    for mode in ["refuse", "silent"]:
        behave(mode)
        count = len(calls())
        text = bridge.error("message_claude_project", message="Hello")
        assert "unconfirmed" not in text and len(calls()) == count + 1, text
        failed = re.search("req_[0-9a-f]{8}", text).group()
        assert failed != rid and bridge.stored("jobs.json")[failed]["closed"] is True
        assert rid in bridge.error("message_claude_project", message="Hello", request_id=rid)
        assert [line[:12] for line in bridge.tool("list_jobs").splitlines()] == [rid]
    behave("garbled")
    bridge.send("Hello", request_id=rid)
    behave("ok")
    missing = Bridge(projects=ONE, claudeCommand=str(tmp / "missing"))
    assert "unconfirmed" not in missing.error("message_claude_project", message="Hello")
    assert missing.tool("list_jobs") == "No open jobs."
    print("PASS a failed send closed a new job but not a follow-up's")

    behave("hang")
    slow, start = Bridge(projects=ONE, sendTimeoutSeconds=1), time.time()
    text = slow.error("message_claude_project", message="Hello")
    assert 1 <= time.time() - start < 10
    rid = re.search("req_[0-9a-f]{8}", text).group()
    assert "unconfirmed" in text and "do not resend" in text and rid in slow.tool("list_jobs"), text
    behave("ok")
    print("PASS a timeout was unconfirmed and left the job open")

    bridge, count = Bridge(projects=ONE), len(calls())
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(lambda n: bridge.call("message_claude_project", {"message": "Message %d" % n}), range(25)))
    refusals = [text for text, failed in results if failed]
    assert len(refusals) == 5 and all("hourly limit" in text for text in refusals), refusals
    assert len(calls()) == count + 20 and len(bridge.stored("jobs.json")) == 20
    rid = next(iter(bridge.stored("jobs.json")))
    assert "hourly limit" in bridge.error("message_claude_project", message="Hello", request_id=rid)
    assert len(calls()) == count + 20
    print("PASS only 20 messages were sent in an hour, also when sent at once")
    finish()
finally:
    cleanup()
