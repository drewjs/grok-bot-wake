#!/usr/bin/env python3
"""Tests for the settings and state that the Claude server keeps in its folder."""
import json, socket, sys, time
from concurrent.futures import ThreadPoolExecutor

sys.dont_write_bytecode = True
from harness import *

def refuse_all(cases):
    """Check that no server starts with these files, and that each error has the expected word but no secret."""
    def check(case):
        word, files = case
        text = refused(make_folder({"config.json": config(), **files}))
        assert word in text and "SECRET" not in text, (files, text)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(check, cases))

try:
    bridge = Bridge(projects=ONE)
    bridge.folder.chmod(0o755)
    bridge = bridge.restart()
    bridge.tool("add_project", name="beta", session_id="session_example2")
    open_job = bridge.send("Keep  this\nopen", project="beta")
    closed_job = bridge.send("Close", project="alpha")
    bridge.tool("close_job", request_id=closed_job)
    modes = {p.name: p.stat().st_mode & 0o777 for p in bridge.folder.iterdir() if p.name != "config.json"}
    assert modes == dict.fromkeys(["token", "projects.json", "threads.json", "jobs.json"], 0o600), modes
    assert bridge.folder.stat().st_mode & 0o777 == 0o700
    assert len(bridge.token) >= 32
    print("PASS the folder and its files are private")

    jobs = bridge.stored("jobs.json")
    assert abs(jobs[open_job].pop("created") - time.time()) < 60 and abs(jobs[open_job].pop("last_sent") - time.time()) < 60
    assert jobs[open_job] == {"project": "beta", "closed": False, "summary": "Keep this open"}
    listed = bridge.tool("list_jobs"), bridge.tool("list_projects")
    again = bridge.restart()
    assert again.token == bridge.token
    assert (again.tool("list_jobs"), again.tool("list_projects")) == listed
    assert open_job in listed[0] and closed_job not in listed[0], listed
    assert again.send("Reopen", request_id=closed_job) == closed_job and calls()[-1][-1] == "session_example1"
    assert Bridge(projects=ONE).token != bridge.token
    print("PASS a restart kept the token, projects and jobs")

    now = time.time()
    def job(minutes, **changes):
        return {"project": "alpha", "created": now - minutes * 60, "closed": False, "summary": "Old work",
                "last_sent": now - minutes * 60, **changes}
    bridge = Bridge(projects=ONE, jobs={
        "req_00000001": job(20), "req_00000002": job(120), "req_00000003": job(120, limit=30),  # written by an older version
        "req_00000004": job(120, closed=True, project="removed"), "req_00000005": job(120, last_sent=int(now))})
    lines = bridge.tool("list_jobs").splitlines()
    assert {line[:12]: int(re.search(r"last message (\d+) min ago", line).group(1)) for line in lines} == {
        "req_00000001": 20, "req_00000002": 120, "req_00000003": 120, "req_00000005": 0}, lines
    assert all("[alpha]" in line and "Old work" in line for line in lines), lines
    bridge.send("Any news?", request_id="req_00000002")
    assert "req_00000002 [alpha] last message 0 min ago" in bridge.tool("list_jobs")
    print("PASS existing files were read and showed the age of each job")

    # Without claudeCommand this server must never be asked to send anything.
    default = Bridge(use_default=True)
    (home / ".grok-claude" / "config.json").write_text(json.dumps({"webhookUrl": WEBHOOK, "port": 0}))
    assert default.restart().rpc("ping") == {}
    print("PASS the default folder and settings")

    refuse_all((name, {name: text}) for name in ["config.json", "projects.json", "jobs.json"]
               for text in ["", "{", "[]", "null", "[" * 60000])
    folder = make_folder({"config.json": config()})
    (folder / "jobs.json").write_bytes(b"\xff")
    assert "jobs.json" in refused(folder)
    assert "config.json" in refused(make_folder({})) and "config.json" in refused(tmp / "no-such-folder")
    print("PASS missing and malformed files")

    bad = {
        "webhookUrl": [None, 5, "", "example.com/hook", "http://example.com/hook", "https://example.com/hook?key=SECRET",
                       "https://example.com/a b", WEBHOOK + "\n"],
        "port": [None, "0", -1, 65536, 1.5, True],
        "claudeCommand": [None, 5, "", " ", [str(stand_in)], "stand\0in"],
        "sendTimeoutSeconds": [None, "45", 0, -1, 1.5, True, 1e999],
    }
    refuse_all((key, {"config.json": config(**{key: value})}) for key, values in bad.items() for value in values)
    refuse_all([("webhookUrl", {"config.json": {"port": 0}})])
    refuse_all(("projects.json", {"projects.json": projects}) for projects in [
        {"Alpha": "session_example1"}, {"alpha": "example1"}, {"alpha": None}, {"alpha": ["session_example1"]}])
    broken = [{"req_1": job(1)}, {"req_00000001": None}, {"req_00000001": {}}]
    broken += [{"req_00000001": job(1, **{key: value})} for key, value in [
        ("project", 5), ("created", "now"), ("closed", 0), ("summary", None), ("last_sent", None)]]
    refuse_all(("jobs.json", {"jobs.json": jobs}) for jobs in broken)
    print("PASS wrong values were named in a one-line error")

    refuse_all(("token", {"token": token}) for token in
               ["", "\n", "short-SECRET", "SECRET with spaces and enough characters"])
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        assert str(port) in refused(make_folder({"config.json": config(port=port)}))
    print("PASS an unusable token file and a busy port")
    finish()
finally:
    cleanup()
