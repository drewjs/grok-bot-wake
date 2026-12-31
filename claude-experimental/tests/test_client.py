#!/usr/bin/env python3
"""Tests for the command that a Grok Bot on the same Mac runs."""
import shlex, sys

sys.dont_write_bytecode = True
from harness import *

CLIENT = SERVER.with_name("client.py")

def shell(script, folder, expected=0):
    """Run a script as another program's shell would, with an empty environment."""
    command = shlex.join([sys.executable, "-B", str(CLIENT), "--dir", str(folder), "--command", "bridge"])
    r = subprocess.run(["/bin/sh", "-c", script.replace("BRIDGE", command)], env={}, cwd="/", stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    out = r.stdout.decode()
    token = folder / "token"
    assert "Traceback" not in out and not (token.exists() and token.read_text().strip() in out), out
    assert r.returncode == expected, out
    return out

try:
    bridge = Bridge(ONE, environmentId="env_example1")
    (bridge.folder / "config.json").write_text(json.dumps(config(port=bridge.port)))
    out = shell("BRIDGE", bridge.folder)
    names = [t["name"] for t in bridge.rpc("tools/list")["tools"]]
    assert len(names) == 9 and all("\n%s: " % name in out for name in names) and "--repo (required)" in out, out
    assert out == shell("BRIDGE tools", bridge.folder) and "--request-id" in shell("BRIDGE close_job --help", bridge.folder)
    print("PASS the command explained every tool")

    task = '  \\n  Say "it\'s" $(touch /tmp/no) `id` $HOME \\n %s {rid} \u6f22\n\n  --project beta\nlast  '
    out = shell("BRIDGE start_thread --repo acme/website <<'END_OF_TASK'\n%s\nEND_OF_TASK" % task, bridge.folder)
    rid = re.search("req_[0-9a-f]{8}", out).group()
    assert "New request:\n%s\n\n---\n" % task in calls()[-1][2], calls()[-1][2]
    shell("BRIDGE message_claude_project --request-id %s <<'E'\n%s\nE" % (rid, task), bridge.folder)
    assert "Follow-up:\n%s\n\n---\n" % task in calls()[-1][2] and calls()[-1][-1] == "session_example9"
    shell("echo Hello | BRIDGE message_claude_project --project alpha", bridge.folder)
    assert calls()[-1][-1] == "session_example1"
    print("PASS text reached Claude exactly as written")

    assert rid in shell("BRIDGE list_jobs", bridge.folder)
    shell("BRIDGE close_job --request-id " + rid, bridge.folder)
    assert rid not in shell("BRIDGE list_jobs", bridge.folder)
    shell("BRIDGE add_project --name beta --session-id session_example2", bridge.folder)
    shell("BRIDGE rename_project --name beta --new-name gamma", bridge.folder)
    assert "gamma" in shell("BRIDGE list_projects", bridge.folder)
    print("PASS the other tools worked")

    sent = len(calls())
    for script, status, said in [("BRIDGE nonsense", 1, "Unknown tool"), ("BRIDGE close_job", 2, "--request-id"),
                                 ("BRIDGE message_claude_project --project none <<'E'\nx\nE", 1, "must be one of"),
                                 ("BRIDGE message_claude_project --project alpha", 1, "non-empty"),
                                 ("BRIDGE list_jobs --wrong x", 2, "--wrong")]:
        assert said in shell(script, bridge.folder, status), script
    assert len(calls()) == sent
    folder = make_folder({"config.json": config(port=bridge.port), "token": "x" * 30})
    assert "401" in shell("BRIDGE list_jobs", folder, 1)
    bridge.stop()
    assert "not running" in shell("BRIDGE list_jobs", bridge.folder, 1)
    assert "settings" in shell("BRIDGE list_jobs", tmp / "none", 1)
    print("PASS mistakes and a stopped bridge gave a clear error")
    finish()
finally:
    cleanup()
