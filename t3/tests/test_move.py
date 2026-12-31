#!/usr/bin/env python3
"""Integration tests for the default folder: moving an old installation, and the short command."""
import json, os, shutil, subprocess, sys, time

sys.dont_write_bytecode = True
import harness
from harness import *

OLD_VERSION = "1d84049"  # the last commit with a single webhook in ~/.t3-wake
old, new = home / ".t3-wake", home / ".grok-bot-wake"
link = home / ".local" / "bin" / "grok-bot-wake"
env["PATH"] = "%s:/usr/bin:/bin" % link.parent

def run(script, *args, expected=0):
    r = subprocess.run([sys.executable, "-B", str(script), *args, "--non-interactive"], env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
    return check(r.stdout, r.returncode, expected)

def running(folder):
    harness.dest = folder
    return watchers()

def snapshot(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.name in ("config.json", "secret", "secret-api", "setup.py", "watch.py")}

def install_old():
    """Install two bots in the old folder. A named --dir stays where it is told to."""
    run(SETUP, "install", "--webhook", url + "/hook", "--repo", "acme/website", "--machine", "test-machine", "--dir", str(old))
    run(SETUP, "add-bot", "api", "--webhook", url + "/api", "--repo", "acme/api", "--dir", str(old))
    for name, key in (("secret", GOOD), ("secret-api", KEYS["/api"])):
        (old / name).write_text(key)
        (old / name).chmod(0o600)

def moved(names):
    assert not running(old) and len(running(new)) == 1
    text = (new / "config.json").read_text() + (new / "installed.json").read_text()
    assert str(old) not in text and "movingFrom" not in text and "cleaningUp" not in text, text
    for name in names:
        assert (new / name).stat().st_mode & 0o777 == 0o600

def failed_move():
    """Try to install a version whose watcher cannot start, and check that nothing was lost."""
    before = snapshot(old)
    out = run(broken / "setup.py", "install", expected=1)
    assert "Going back to the installation" in out, out
    assert not new.exists() and snapshot(old) == before and len(running(old)) == 1

try:
    broken = tmp / "broken source"
    shutil.copytree(str(SETUP.parent), str(broken))
    (broken / "watch.py").write_text(SETUP.with_name("watch.py").read_text().replace("def main():\n", "def main():\n    sys.exit(1)\n"))
    source = tmp / "old source"
    source.mkdir()
    try:
        for name in ("setup.py", "watch.py"):
            (source / name).write_bytes(subprocess.check_output(
                ["git", "-C", str(SETUP.parent), "show", "%s:t3/%s" % (OLD_VERSION, name)], stderr=subprocess.DEVNULL))
    except subprocess.CalledProcessError:
        print("SKIP moving the first version: this clone does not have commit " + OLD_VERSION)
    else:
        run(source / "setup.py", "install", "--webhook", url + "/hook", "--machine", "test-machine")
        harness.command = lambda *args: [sys.executable, "-B", str(old / "setup.py"), *args]
        terminal("set-key", answers=[("Paste the webhook key", GOOD)])
        (old / "mine.txt").write_text("keep")
        wait_for(lambda: "baseline" in (old / "watch.log").read_text())
        assert "Run install to move it" in run(SETUP, "bots", expected=1)
        failed_move()
        out = run(SETUP, "install")
        assert "Moved the installation" in out and "Not tested: default." in out and not requests, out
        moved(["secret"])
        assert (new / "secret").read_text().strip() == GOOD
        assert (new / "watch.log").read_text().count("watcher started") == 3
        assert [p.name for p in old.iterdir()] == ["mine.txt"]
        config = json.loads((new / "config.json").read_text())
        assert config["machine"] == "test-machine" and config["fallback"] == "default"
        (old / "mine.txt").unlink()
        old.rmdir()
        run(link, "uninstall", "--delete-key")
        print("PASS moved an installation of the first version with its key, settings and log")

    install_old()
    assert link.is_symlink() and os.readlink(str(link)) == str(old / "setup.py")
    run(SETUP, "install")
    moved(["secret", "secret-api"])
    assert not old.exists() and os.readlink(str(link)) == str(new / "setup.py")
    assert "Webhook accepted" in run(link, "test", "api") and requests[-1][1] == KEYS["/api"]
    assert "Bot api" in run(link, "status")
    assert run(link, "--version").startswith("grok-bot-wake ")
    pid = running(new)
    run(SETUP, "install")
    assert not old.exists() and len(running(new)) == 1 and running(new) != pid
    print("PASS moved an installation with two bots, and installing again was safe")

    # Crashed after the new watcher started, before the old folder was removed.
    manifest = json.loads((new / "installed.json").read_text())
    (new / "installed.json").write_text(json.dumps(dict(manifest, cleaningUp=True)))
    old.mkdir()
    (old / "secret").write_text("stale")
    (old / "config.json").write_text(json.dumps({"bots": {}}))
    (old / "installed.json").write_text(json.dumps({"files": [str(old / "config.json")], "createdDir": True}))
    run(SETUP, "install")
    moved(["secret", "secret-api"])
    assert not old.exists() and (new / "secret").read_text() == GOOD
    manifest = json.loads((new / "installed.json").read_text())
    del manifest["command"]
    (new / "installed.json").write_text(json.dumps(manifest))
    run(SETUP, "install")  # finds its own command again
    run(link, "uninstall", "--delete-key")
    assert not new.exists() and not os.path.lexists(str(link))
    print("PASS an interrupted clean-up was finished, and uninstall removed the command")

    install_old()
    failed_move()
    assert "Webhook accepted" in run(old / "setup.py", "test", "api")
    # Killed halfway: the unfinished copy is thrown away and made again.
    new.mkdir()
    (new / "installed.json").write_text(json.dumps({"files": [], "createdDir": True, "movingFrom": str(old)}))
    (new / "secret").write_text("unfinished")
    run(SETUP, "install")
    moved(["secret", "secret-api"])
    assert not old.exists() and (new / "secret").read_text() == GOOD
    print("PASS a failed move restored the old installation, and trying again worked")

    install_old()
    before = snapshot(old), snapshot(new)
    pids = running(old), running(new)
    assert "Both " in run(SETUP, "install", expected=1)
    assert (snapshot(old), snapshot(new)) == before and (running(old), running(new)) == pids
    print("PASS two installations were left alone")

    run(old / "setup.py", "uninstall", "--delete-key")
    assert os.readlink(str(link)) == str(new / "setup.py")  # belongs to the other installation
    run(link, "uninstall", "--delete-key")
    link.write_text("someone else's command")
    link.chmod(0o755)
    out = run(SETUP, "install", "--webhook", url + "/hook", "--no-autostart")
    assert "already exists and was left alone" in out and "python3 %s COMMAND" % (new / "setup.py") in out, out
    run(new / "setup.py", "uninstall")
    assert link.read_text() == "someone else's command"
    link.unlink()
    env["PATH"] = "/usr/bin:/bin"
    out = run(SETUP, "install", "--webhook", url + "/hook")
    assert "Neither ~/.local/bin nor ~/bin" in out and not os.path.lexists(str(link)), out
    run(new / "setup.py", "uninstall")
    assert not new.exists()
    print("PASS the command never replaced another file and needs a folder on PATH")
finally:
    for folder in (old, new):
        for pid in running(folder):
            os.kill(pid, 15)
    cleanup()
