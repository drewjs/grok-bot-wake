#!/usr/bin/env python3
"""Start at login with the real launchd, under labels made from a temporary folder. Takes about a minute."""
import json, os, plistlib, signal, subprocess, sys, time

sys.dont_write_bytecode = True
import harness
from harness import *

DOMAIN = "gui/%d" % os.getuid()
AGENTS = home / "Library" / "LaunchAgents"
OLD_LABEL = "com.t3-wake.test." + tmp.name

def launchctl(*args):
    return subprocess.run(["launchctl", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

if sys.platform != "darwin" or not launchctl("print", DOMAIN):
    print("SKIP start at login: this needs macOS and a signed-in desktop session")
    cleanup()
    sys.exit()

labels = {OLD_LABEL}

def loaded():
    """Return the labels of this test's login items that launchd knows."""
    if AGENTS.is_dir():
        labels.update(plistlib.loads(p.read_bytes())["Label"] for p in AGENTS.glob("*.plist"))
    return [label for label in labels if launchctl("print", DOMAIN + "/" + label)]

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
    assert "Start at login: off" in cli("autostart") and not loaded()
    first = watchers()
    assert "Start at login: on" in cli("autostart", "on")
    pid = watchers()
    assert len(pid) == 1 and pid != first and len(loaded()) == 1
    assert "Start at login: on" in cli("autostart", "on") and watchers() == pid
    assert "Start at login: on" in cli("status") and "Start at login: on" in cli("autostart", "status")
    wait_for(lambda: (dest / "watch.log").read_text().count("baseline project=") == 2)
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
    assert len(watchers()) == 1 and not loaded() and not list(AGENTS.iterdir())
    cli("autostart", "maybe", expected=1)
    cli("stop")
    cli("autostart", "off")
    assert not watchers()
    cli("autostart", "on")
    assert len(watchers()) == 1 and len(loaded()) == 1
    cli("uninstall", "--delete-key")
    assert not watchers() and not loaded() and not list(AGENTS.iterdir()) and not dest.exists()
    print("PASS autostart off and uninstall left nothing in launchd")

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
    assert [p.name for p in AGENTS.iterdir()] == [loaded()[0] + ".plist"]
    cli("uninstall", "--delete-key")
    assert not watchers() and not loaded() and not list(AGENTS.iterdir())
    print("PASS moving an old installation replaced its login item")
finally:
    for label in loaded():
        launchctl("bootout", DOMAIN + "/" + label)
    cleanup()
