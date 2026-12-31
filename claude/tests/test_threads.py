#!/usr/bin/env python3
"""Tests for starting, connecting and messaging standalone Claude threads."""
import sys, threading

sys.dont_write_bytecode = True
from harness import *

ENVIRONMENT = "env_example1"

def make(projects=None, **options):
    return Bridge(projects, environmentId=ENVIRONMENT, **options)

def started(bridge, task, repo="acme/website"):
    text = bridge.tool("start_thread", task=task, repo=repo)
    return re.search(r"request_id=(req_[0-9a-f]{8}) ", text).group(1), text

def job_of(text):
    return re.search("req_[0-9a-f]{8}", text).group()

def actions(since=0):
    return [request["action"] for request, _ in asked()[since:]]

def routines():
    path = tmp / "routines"
    return json.loads(path.read_text()) if path.exists() else []

try:
    bridge = make(ONE)
    task = 'Fix "it" in $(pwd) {rid}\n\u6f22 `x`'
    begin = time.time()
    rid, text = started(bridge, task)
    assert time.time() - begin < 10, "The server waited for the claude command to end"
    url = "https://claude.ai/code/session_example9"
    assert text == "Started a Claude thread. repo=acme/website request_id=%s thread_url=%s" % (rid, url), text
    assert actions() == ["list", "create", "run"]
    assert not any("Fix" in " ".join(argv) for _, argv in asked()), "The task went through a model"
    assert not any("permission" in a or "dangerously" in a for _, argv in asked() for a in argv)
    [made] = routines()
    where = made["job_config"]["ccr"]
    assert where["environment_id"] == ENVIRONMENT, made
    assert where["session_context"]["sources"] == [{"git_repository": {"url": "https://github.com/acme/website"}}]
    [(_, _, prompt, _, target)] = calls()
    begin = "[Message from Grok Bot, request_id=%s]\nNew request:\n%s\n" % (rid, task)
    assert target == "session_example9" and prompt.startswith(begin), prompt
    rules = prompt[len(begin):]
    assert "from this thread to %s with" % WEBHOOK in rules and '"request_id" set to "%s"' % rid in rules and url in rules, rules
    assert "{" not in rules and "coordinator" not in rules, rules
    print("PASS a new repo needed no setup, and the thread got the task exactly as written")

    bridge = bridge.restart()
    assert "%s [acme/website] " % rid in bridge.tool("list_jobs") and url in bridge.tool("list_jobs")
    assert bridge.send("Yes", request_id=rid) == rid
    assert calls()[-1][-1] == "session_example9" and "Follow-up:\nYes\n" in calls()[-1][2], calls()[-1]
    assert "from this thread" in calls()[-1][2] and "coordinator" not in calls()[-1][2]
    assert "website" not in bridge.tool("list_projects")
    bridge.tool("close_job", request_id=rid)
    assert bridge.tool("list_jobs") == "No open jobs."
    print("PASS follow-ups reached the started thread, also after a restart")

    for name in ["acme/website", "website", "ACME/Website", "https://github.com/acme/website", "git@github.com:acme/website.git",
                 "https://github.com/acme/website.git", "https://github.com/acme/website/"]:
        count = len(asked())
        assert "repo=acme/website " in started(bridge, "Hello", name)[1] and actions(count) == ["run"], name
    (bridge.folder / "routine.json").unlink()
    bridge, count = bridge.restart(), len(asked())
    started(bridge, "Hello")
    assert actions(count) == ["list", "update", "run"] and len(routines()) == 1
    bridge, count = bridge.restart(), len(asked())
    started(bridge, "Hello")
    assert actions(count) == ["run"] and (bridge.folder / "routine.json").stat().st_mode & 0o777 == 0o600
    count = len(asked())
    started(bridge, "Hello", "acme/api")
    started(bridge, "Hello", "acme/website")
    assert actions(count) == ["update", "run"] * 2 and len(routines()) == 1
    print("PASS one routine served every repo, under any form of its name")

    def repo_of(routine):
        return routine["job_config"]["ccr"]["session_context"]["sources"][0]["git_repository"]["url"].split("github.com/")[1]
    count, texts = len(asked()), []
    repos = ["acme/api", "acme/website", "acme/shop"] * 2
    threads = [threading.Thread(target=lambda r=r: texts.append((r, started(bridge, "Hello", r)[1]))) for r in repos]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(texts) == 6 and all("repo=%s " % r in text for r, text in texts), texts
    aimed, ran = None, []
    for request, _ in asked()[count:]:
        if request["action"] == "update":
            aimed = repo_of(request["body"])
        else:
            ran.append(aimed or "acme/website")
    assert sorted(ran) == sorted(repos) and len(routines()) == 1, ran
    print("PASS starting threads in several repos at once put each one in its own repo")

    started(bridge, "Hello")
    (tmp / "move after run").write_text(json.dumps({"ccr": {**where, "session_context": {"sources": []}}}))
    count, sent = len(asked()), len(calls())
    started(bridge, "Hello")
    assert actions(count) == ["run", "update", "run"] and [c[-1] for c in calls()[sent:]] == ["session_example9"]
    print("PASS a thread in the wrong repo never got the task")

    (tmp / "routines").write_text("[]")
    count = len(asked())
    started(bridge, "Hello")
    assert actions(count) == ["run", "update", "create", "run"] and len(routines()) == 1, actions(count)
    other = Bridge(environmentId="env_example2")
    started(other, "Hello")
    assert len(routines()) == 1 and routines()[0]["job_config"]["ccr"]["environment_id"] == "env_example2"
    folder = other.folder
    other.stop()
    (folder / "config.json").write_text(json.dumps(config(environmentId="env_example3")))
    started(Bridge(folder=folder), "Hello")
    assert routines()[0]["job_config"]["ccr"]["environment_id"] == "env_example3"
    print("PASS a deleted routine was replaced, and a new environment was used")

    count, sent = len(asked()), len(calls())
    for repo in [None, "", 5, ["acme/website"], "other", "acme/", "a/b/c", "acme/we bsite", "https://example.com/acme/website"]:
        assert "owner/name" in bridge.error("start_thread", task="Hello", repo=repo), repo
    for bad in [None, 5, "", " \n", "a\0b", "\ud800"]:
        bridge.error("start_thread", task=bad, repo="acme/website")
    assert "--environment" in Bridge().error("start_thread", task="Hello", repo="acme/website")
    assert len(asked()) == count and len(calls()) == sent
    started(bridge, "x" * 200_000)
    print("PASS bad requests started nothing")

    def error(status, message="Some detail"):
        return {"status": status, "json": json.dumps({"error": {"message": message}})}
    refusals = {"no call": "Not logged in", "denied": "needs your approval"}
    for action in ["list", "create", "update", "run"]:
        for how, said in [*refusals.items(), (error(400), "HTTP 400 Some detail"), (error(429), "HTTP 429")]:
            fault(**{action: how})
            (tmp / "routines").write_text("[]" if action != "update" else json.dumps([{**made, "id": "trig_example1"}]))
            sent, fresh = len(calls()), make()
            text = fresh.error("start_thread", task="Hello", repo="acme/website")
            assert "start failed" in text and said in text and "unconfirmed" not in text, (action, how, text)
            assert fresh.tool("list_jobs") == "No open jobs." and len(calls()) == sent
    for how in ["die", "broken", error(500), {"status": 200, "json": "?"}]:
        fault(create=how)
        (tmp / "routines").write_text("[]")
        assert "start failed" in make().error("start_thread", task="Hello", repo="acme/website"), how
    print("PASS a refused start said why and closed the job")

    for how in ["die", "broken", "hang", error(500), {"status": 200, "json": "?"}, {"status": 200, "json": "{}"},
                {"status": 200, "json": '{"session_id": "cse_a/../b"}'}, {"status": 200, "json": '{"session_id": 5}'}]:
        fault(run=how)
        slow = make(startTimeoutSeconds=3)
        count = len(asked())
        text = slow.error("start_thread", task="Hello", repo="acme/website")
        assert "unconfirmed" in text and "do not retry" in text and actions(count).count("run") == 1, (how, text)
        slow = slow.restart()
        assert job_of(text) in slow.tool("list_jobs")
    sent = len(calls())
    slow.error("message_claude_project", message="Hello", request_id=job_of(text))
    assert len(calls()) == sent
    fault()
    print("PASS an unclear start was not repeated and left the job open")

    behave("refuse")
    sent, text = len(calls()), bridge.error("start_thread", task="Hello", repo="acme/website")
    assert "did not arrive" in text and "The stand-in refused" in text and url in text and len(calls()) == sent + 3, text
    behave("ok")
    bridge.send("Hello again", request_id=job_of(text))
    behave("hang")
    slow = make(sendTimeoutSeconds=1)
    sent, text = len(calls()), slow.error("start_thread", task="Hello", repo="acme/website")
    assert "do not resend" in text and url in text and len(calls()) == sent + 1, text
    behave("ok")
    print("PASS a task that did not arrive was sent again only if that was safe")

    bridge = Bridge(ONE)
    assert "gamma" in bridge.tool("add_thread", name="gamma", session_id="session_example3")
    bridge.error("add_thread", name="alpha", session_id="session_example4")
    bridge.error("add_project", name="gamma", session_id="session_example4")
    bridge.error("add_project", name="delta", session_id="session_example3")
    bridge.error("add_thread", name="delta", session_id="session_example1")
    bridge.error("rename_project", name="gamma", new_name="alpha")
    rid = bridge.send("Hello", project="gamma")
    assert calls()[-1][-1] == "session_example3" and "from this thread" in calls()[-1][2]
    bridge.send("Hello", project="alpha")
    assert calls()[-1][-1] == "session_example1" and "Only the coordinator reports" in calls()[-1][2]
    bridge.tool("rename_project", name="gamma", new_name="delta")
    bridge = bridge.restart()
    assert bridge.tool("list_projects") == "alpha: 1 open jobs\ndelta (thread): 1 open jobs"
    assert (bridge.folder / "threads.json").stat().st_mode & 0o777 == 0o600
    bridge.send("More", request_id=rid)
    assert calls()[-1][-1] == "session_example3" and "from this thread" in calls()[-1][2]
    assert rid in bridge.tool("remove_project", name="delta")
    assert "delta" not in bridge.restart().tool("list_projects")
    print("PASS an existing thread was connected, messaged, renamed and removed")

    bridge = make()
    for n in range(12):
        started(bridge, "Delete branch %d" % n)
    added = calls()[-1][2].split("\n---\n", 1)[1].lower()
    assert not re.search("draft|merge|deploy|delet|approv|limit|permission|protect", added), added
    print("PASS any number of threads was started, with no rules about the work")

    for bad in ["", "example1", 5, ["env_example1"]]:
        assert "environmentId" in refused(make_folder({"config.json": config(environmentId=bad)})), bad
    for bad in [0, "90", None]:
        assert "startTimeoutSeconds" in refused(make_folder({"config.json": config(startTimeoutSeconds=bad)})), bad
    for bad in [[], {"id": "example1"}, {"repo": "acme/website"}]:
        assert "routine.json" in refused(make_folder({"config.json": config(), "routine.json": bad})), bad
    assert "threads.json" in refused(make_folder({"config.json": config(), "projects.json": ONE, "threads.json": ONE}))
    Bridge(threadTasks={"website": {}})  # a setting from an older version
    print("PASS wrong thread settings were refused")
    finish()
finally:
    cleanup()
