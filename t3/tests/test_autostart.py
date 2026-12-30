#!/usr/bin/env python3
"""The real launchd, under labels made from a temporary folder. Takes about a minute."""
import json, os, plistlib, signal, subprocess, sys, time

sys.dont_write_bytecode = True
import harness
from harness import *

AGENTS = home / "Library" / "LaunchAgents"
OLD_LABEL = "com.t3-wake.test." + tmp.name
harness.labels.add(OLD_LABEL)

if sys.platform != "darwin" or not launchctl("print", DOMAIN):
    print("SKIP launchd: this needs macOS and a signed-in desktop session")
    cleanup()
    sys.exit()

def login_files():
    return [p.name for p in AGENTS.iterdir()] if AGENTS.is_dir() else []

def run_as_agent(*args):
    """Run a command like T3 Code runs an agent, and return every process that T3 could trace back to it.

    When a session closes, T3 kills the descendants it saw while the agent ran, and anything with its marker."""
    marker = "T3CODE_CLAUDE_CLI=" + tmp.name
    agent = subprocess.Popen(command(*args, "--non-interactive"), env=dict(env, T3CODE_CLAUDE_CLI=tmp.name),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    found = {agent.pid}
    while agent.poll() is None:
        rows = subprocess.check_output(["ps", "-A", "-o", "pid=,ppid="], universal_newlines=True).splitlines()
        parents = dict(map(int, row.split()) for row in rows)
        while True:
            more = {pid for pid, parent in parents.items() if parent in found} - found
            if not more:
                break
            found |= more
    assert agent.returncode == 0
    marked = subprocess.check_output(["ps", "-A", "-E", "-ww", "-o", "pid=,command="], errors="replace")
    return found | {int(row.split()[0]) for row in marked.splitlines() if marker in row.split()}

def next_pid(old):
    """Wait for launchd to replace a watcher, and return its pid and the time it took."""
    start = time.time()
    while time.time() - start < 25:
        pids = watchers()
        if pids and pids != old:
            assert len(pids) == 1
            return pids, time.time() - start
        time.sleep(.2)
    raise AssertionError("launchd did not restart the watcher")

try:
    cli("install", "--webhook", url + "/hook", "--project", "Project")
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    assert "Start at login: off" in cli("autostart")
    for action in (["stop"], ["start"], ["install"]):
        traced = run_as_agent(*action)
        assert not traced & set(watchers()), "the watcher would be killed with the agent after " + action[0]
        assert len(watchers()) == len(loaded()) == (0 if action == ["stop"] else 1)
    assert not login_files()  # macOS would start it at login from there
    print("PASS a watcher started by an agent does not belong to it, and is not a login item")

    first = watchers()
    assert "Start at login: on" in cli("autostart", "on")
    pid = watchers()
    assert len(pid) == 1 and pid != first and len(loaded()) == 1
    assert "Start at login: on" in cli("autostart", "on") and watchers() == pid
    assert "Start at login: on" in cli("status") and "Start at login: on" in cli("autostart", "status")
    watching("p1")
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + 2)) + ".000Z"
    threads.write_text(json.dumps([dict(threadId="t1", title="Test", status="completed", latestRunId="r1",
                                        createdAt=now, updatedAt=now)]))
    wait_for(lambda: any(e.get("threadId") == "t1" for e in events))
    print("PASS autostart on handed an existing installation to launchd")

    os.kill(pid[0], signal.SIGKILL)
    pid, _ = next_pid(pid)
    os.kill(pid[0], signal.SIGKILL)
    pid, delay = next_pid(pid)
    assert delay > 5, "restarted after only %.1fs" % delay
    print("PASS launchd restarted a crashed watcher, but not in a tight loop")

    cli("stop")
    assert not watchers() and not loaded()
    time.sleep(12)
    assert not watchers() and "Watcher is stopped" in cli("status") and "Start at login: on" in cli("status")
    cli("start")
    assert len(watchers()) == 1 and len(loaded()) == 1
    cli("stop")
    cli("autostart", "on")
    assert len(watchers()) == 1 and len(loaded()) == 1
    print("PASS stop really stopped it, and start gave it back to launchd")

    good = (dest / "config.json").read_text()
    cli("stop")
    (dest / "config.json").write_text(good.replace('"bots"', '"bats"'))
    assert "did not start correctly" in cli("start", expected=1)
    time.sleep(2)
    assert (dest / "watch.log").read_text().count("watcher not started") == 1
    (dest / "config.json").write_text(good)
    cli("start")
    print("PASS a broken config did not make launchd keep trying")

    assert "Start at login: off" in cli("autostart", "off")
    pid = watchers()
    assert len(pid) == len(loaded()) == 1 and not login_files()
    os.kill(pid[0], signal.SIGKILL)
    next_pid(pid)
    cli("autostart", "maybe", expected=1)
    cli("stop")
    cli("autostart", "off")
    assert not watchers() and not loaded()
    cli("start")
    cli("uninstall", "--keep-key")
    assert not watchers() and not loaded() and sorted(p.name for p in dest.iterdir()) == ["secret", "secret.url"]
    cli("install", "--webhook", url + "/hook", "--project", "Project")
    cli("autostart", "on")
    assert len(watchers()) == 1 and len(loaded()) == 1
    cli("uninstall", "--delete-key")
    assert not watchers() and not loaded() and not login_files() and not dest.exists()
    print("PASS autostart off and uninstall left nothing in launchd")

    no_launchd = tmp / "no launchd"
    no_launchd.mkdir()
    (no_launchd / "launchctl").write_text("#!/bin/sh\nexit 1\n")
    (no_launchd / "launchctl").chmod(0o755)
    path = env["PATH"]
    env["PATH"] = "%s:%s" % (no_launchd, path)
    assert "started directly" in cli("install", "--webhook", url + "/hook")
    assert len(watchers()) == 1 and not loaded()
    env["PATH"] = path
    cli("stop")
    assert "started directly" not in cli("start") and len(watchers()) == len(loaded()) == 1
    cli("uninstall")
    assert not watchers() and not loaded() and not dest.exists()
    print("PASS without launchd the watcher was started directly, with a warning")

    # An old installation with its own login item, under a test label.
    dest = harness.dest = home / ".t3-wake"
    cli("install", "--webhook", url + "/hook")
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    cli("stop")
    item = plistlib.loads(cli("plist").encode())
    item.update(Label=OLD_LABEL, KeepAlive=False)
    (AGENTS / "com.t3-wake.watcher.plist").write_bytes(plistlib.dumps(item))
    assert launchctl("bootstrap", DOMAIN, str(AGENTS / "com.t3-wake.watcher.plist"))
    wait_for(lambda: len(watchers()) == 1)
    subprocess.run([sys.executable, "-B", str(SETUP), "install", "--non-interactive"], env=env, check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=60)
    assert not watchers() and not dest.exists()
    dest = harness.dest = home / ".grok-bot-wake"
    assert len(watchers()) == 1 and len(loaded()) == 1 and OLD_LABEL not in loaded()
    assert login_files() == [loaded()[0] + ".plist"]
    cli("uninstall", "--delete-key")
    assert not watchers() and not loaded() and not login_files()
    print("PASS moving an old installation replaced its login item")
finally:
    cleanup()
