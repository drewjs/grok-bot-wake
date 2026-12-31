#!/usr/bin/env python3
"""Tests for starting, connecting and messaging standalone Claude threads."""
import json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.dont_write_bytecode = True
from harness import *

TOKEN = "dummy_thread_token_1234567890"
PATH = "/v1/claude_code/routines/trig_example1/fire"
fired = []  # every (path, headers, body) that the stand-in API received
answer = {}

def api(status=200, body=None, delay=0, location=None):
    """Choose how the stand-in API answers."""
    answer.update(status=status, delay=delay, location=location, body=json.dumps(
        {"claude_code_session_id": "cse_example9"} if body is None else body).encode())

class Api(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.do_POST()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        fired.append((self.path, dict(self.headers), body))
        now = dict(answer)
        time.sleep(now["delay"])
        try:
            self.send_response(now["status"])
            if now["location"]:
                self.send_header("Location", now["location"])
            self.send_header("Content-Length", str(len(now["body"])))
            self.end_headers()
            self.wfile.write(now["body"])
        except OSError:  # the server gave up waiting
            pass

def make(tasks=("website",), token=TOKEN, port=None, **options):
    """Start a server that can start threads for these repos."""
    url = "http://127.0.0.1:%d%s" % (port or server.server_port, PATH)
    bridge = Bridge(threadTasks={name: {"fireUrl": url, "tokenFile": "thread-token-" + name} for name in tasks}, **options)
    for name in tasks:
        if token is not None:
            (bridge.folder / ("thread-token-" + name)).write_text(token + "\n")
    return bridge

def started(bridge, task, **arguments):
    text = bridge.tool("start_thread", task=task, **arguments)
    return re.search(r"request_id=(req_[0-9a-f]{8}) ", text).group(1), text

def job_of(text):
    return re.search("req_[0-9a-f]{8}", text).group()

server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
threading.Thread(target=server.serve_forever, daemon=True).start()
api()
try:
    bridge = make(projects=ONE)
    task = 'Fix "it" in $(pwd) {rid}\n\u6f22 `x`'
    rid, text = started(bridge, task, time_limit_minutes=90)
    assert text == ("Started a Claude thread. repo=website request_id=%s "
                    "thread_url=https://claude.ai/code/session_example9" % rid), text
    [(path, headers, body)] = fired
    assert path == PATH and headers["Authorization"] == "Bearer " + TOKEN and "anthropic-beta" in map(str.lower, headers), headers
    sent = json.loads(body)
    assert list(sent) == ["text"]
    start = "[Message from Grok Bot, request_id=%s]\nNew request:\n%s\n" % (rid, task)
    assert sent["text"].startswith(start), sent
    rules = sent["text"][len(start):]
    assert "from this thread to %s with" % WEBHOOK in rules and '"request_id" set to "%s"' % rid in rules, rules
    assert "Time limit: 90 minutes" in rules and "{" not in rules and "coordinator" not in rules, rules
    assert not calls()
    print("PASS a new thread got the task exactly as written")

    bridge = bridge.restart()
    assert "%s [website] " % rid in bridge.tool("list_jobs") and "/session_example9" in bridge.tool("list_jobs")
    assert bridge.send("Yes", request_id=rid) == rid
    program, flag, prompt, cloud, target = calls()[-1]
    assert target == "session_example9" and "Follow-up:\nYes\n" in prompt, calls()[-1]
    assert "from this thread" in prompt and "https://claude.ai/code/session_example9" in prompt
    assert "Time limit: 90 minutes" in prompt and "coordinator" not in prompt, prompt
    assert "alpha" in bridge.tool("list_projects") and "website" not in bridge.tool("list_projects")
    bridge.tool("close_job", request_id=rid)
    assert bridge.tool("list_jobs") == "No open jobs." and len(fired) == 1
    print("PASS follow-ups reached the started thread, also after a restart")

    # A Project with the same name as a repo is a separate thing.
    bridge.tool("rename_project", name="alpha", new_name="website")
    rid, _ = started(bridge, "Again")
    bridge.tool("rename_project", name="website", new_name="alpha")
    assert "%s [website] " % rid in bridge.tool("list_jobs") and bridge.tool("list_projects") == "alpha: 0 open jobs"
    bridge.tool("remove_project", name="alpha")
    bridge.send("Still there?", request_id=rid)
    assert calls()[-1][-1] == "session_example9"
    print("PASS a started thread was not mixed up with a Project")

    several, count = make(["website", "api"]), len(fired)
    text = several.error("start_thread", task="Hello")
    assert "website" in text and "api" in text, text
    for repo in ["other", "", 5, ["api"]]:
        several.error("start_thread", task="Hello", repo=repo)
    for bad in [None, 5, "", " \n", "x" * 4001, "a\0b", "\ud800"]:
        several.error("start_thread", task=bad, repo="api")
    for bad in [0, 241, "30", 1.5, True]:
        several.error("start_thread", task="Hello", repo="api", time_limit_minutes=bad)
    assert "owner" in Bridge().error("start_thread", task="Hello")
    for token in [None, "", "short", "with spaces in the middle of it"]:
        assert "thread-token-website" in make(token=token).error("start_thread", task="Hello")
    assert len(fired) == count and several.tool("list_jobs") == "No open jobs."
    started(several, "x" * 4000, repo="api")
    print("PASS bad requests and missing tokens started nothing")

    for status in [400, 401, 404, 429]:
        api(status, {"error": "SECRET detail"})
        count, text = len(fired), bridge.error("start_thread", task="Hello")
        assert str(status) in text and "unconfirmed" not in text and "SECRET" not in text, text
        assert len(fired) == count + 1 and job_of(text) not in bridge.tool("list_jobs")
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    text = make(port=port).error("start_thread", task="Hello")
    assert "start failed" in text, text
    print("PASS a refused start closed the job")

    api(302, location="http://127.0.0.1:%d/stolen" % server.server_port)
    bridge.error("start_thread", task="Hello")
    assert fired[-1][0] == PATH
    print("PASS the token did not follow a redirect")

    for options in [{"status": 500}, {"status": 503}, {"body": {}}, {"body": []}, {"body": {"claude_code_session_id": 5}},
                    {"body": {"claude_code_session_id": "cse_a/../b"}}, {"delay": 3}]:
        api(**options)
        slow = make(sendTimeoutSeconds=1)
        count, text = len(fired), slow.error("start_thread", task="Hello")
        assert "unconfirmed" in text and "do not retry" in text and len(fired) == count + 1, (options, text)
        assert job_of(text) in slow.restart().tool("list_jobs")
    slow = bridges[-1]
    runs = len(calls())
    slow.error("message_claude_project", message="Hello", request_id=job_of(text))
    assert len(calls()) == runs
    slow.tool("close_job", request_id=job_of(text))
    print("PASS an unclear start was not repeated and left the job open")

    api()
    bridge = make(projects=ONE)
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
    assert rid in bridge.error("remove_project", name="delta")
    bridge.tool("close_job", request_id=rid)
    bridge.tool("remove_project", name="delta")
    assert "delta" not in bridge.restart().tool("list_projects")
    print("PASS an existing thread was connected, messaged, renamed and removed")

    bridge = make(projects=ONE)
    for n in range(10):
        started(bridge, "Task")
        bridge.send("Message", project="alpha")
    count = len(fired), len(calls())
    assert "hourly limit" in bridge.error("start_thread", task="Task")
    assert "hourly limit" in bridge.error("message_claude_project", message="Message", project="alpha")
    assert (len(fired), len(calls())) == count
    print("PASS new threads and messages share the hourly limit")

    good = {"fireUrl": "https://api.anthropic.com" + PATH, "tokenFile": "thread-token"}
    for tasks in [[], None, {"Website": good}, {"website": None}, {"website": {}}] + [{"website": {**good, **bad}} for bad in [
            {"fireUrl": "https://example.com" + PATH}, {"fireUrl": "http://api.anthropic.com" + PATH},
            {"fireUrl": good["fireUrl"] + "?x=1"}, {"fireUrl": "https://api.anthropic.com.example.com" + PATH},
            {"tokenFile": "token"}, {"tokenFile": "../thread-token"}, {"tokenFile": None}]]:
        assert "threadTasks" in refused(make_folder({"config.json": config(threadTasks=tasks)})), tasks
    assert "threads.json" in refused(make_folder({"config.json": config(), "projects.json": ONE, "threads.json": ONE}))
    print("PASS wrong thread settings were refused")
    finish()
    assert not any(TOKEN in b.log.read_text() for b in bridges), "The thread token appeared in the output"
    assert not any(TOKEN in " ".join(call) for call in calls())
finally:
    cleanup()
    server.shutdown()
