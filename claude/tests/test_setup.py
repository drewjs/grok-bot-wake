#!/usr/bin/env python3
"""Tests for keeping the bridge and its tunnel running. They use real launchd jobs with temporary names."""
import sys

sys.dont_write_bytecode = True
from launchd import *

try:
    assert "--webhook" in run("install", *options, expected=1)
    assert "not found" in run("install", "--webhook", WEBHOOK, "--claude", str(tmp / "none"), "--ngrok", str(ngrok), expected=1)
    assert not dest.exists() and "Not installed" in run("status", expected=1)
    print("PASS a refused install changed nothing")

    out = run("install", "--webhook", WEBHOOK, *options)
    assert "Server URL: https://bridge-example.test/mcp" in out and "does not answer yet" in out, out
    first = pids()
    assert set(first) == {"bridge", "tunnel"} and status_of() == "405", (first, out)
    assert "https://bridge-example.test/mcp" in out and "Start at login: off" in out, out
    assert not list(agents.glob("*")) if agents.exists() else True
    exposed = [p.name for p in dest.iterdir() if p.stat().st_mode & 0o077]
    assert not exposed and not dest.stat().st_mode & 0o077, exposed
    print("PASS install started a private bridge and tunnel")

    token = (dest / "token").read_text()
    for name in ["bridge", "tunnel"]:
        os.kill(first[name], signal.SIGKILL)
    wait_for(lambda: set(pids()) == {"bridge", "tunnel"} and not set(pids().values()) & set(first.values())
             and status_of() == "405")
    assert (dest / "token").read_text() == token
    print("PASS both came back after a crash")

    assert "Stopped." in run("stop")
    time.sleep(6)  # longer than launchd waits before it restarts a job
    assert not pids() and status_of() is None
    assert "stopped" in run("status", expected=1)
    run("start")
    assert len(pids()) == 2 and status_of() == "405"
    print("PASS stop stayed stopped until start")

    assert "Start at login: on" in run("autostart", "on")
    found = [plistlib.loads(p.read_bytes()) for p in agents.iterdir()]
    assert len(found) == 2 and all(p["RunAtLoad"] and p["KeepAlive"] for p in found) and not list(dest.glob("*.plist"))
    assert "next login" in run("stop")
    assert "Start at login: on" in run("start")
    projects = {"alpha": "session_example1"}
    (dest / "projects.json").write_text(json.dumps(projects))
    out = run("install")
    assert "Start at login: on" in out and str(port) in (dest / "config.json").read_text(), out
    assert json.loads((dest / "projects.json").read_text()) == projects and (dest / "token").read_text() == token
    assert "Start at login: off" in run("autostart", "off")
    assert not list(agents.iterdir()) and len(pids()) == 2
    print("PASS start at login and an upgrade kept the settings")

    run("stop")
    by_hand = subprocess.Popen([sys.executable, "-B", str(dest / "server.py"), "--dir", str(dest)], env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_for(lambda: status_of() == "405")
    tunnel = subprocess.Popen([str(ngrok), "http", str(port)], stdout=subprocess.DEVNULL)
    time.sleep(.5)
    assert "ngrok already runs" in run("start", expected=1) and by_hand.poll() is None
    assert "ngrok already runs" in run("install", expected=1) and by_hand.poll() is None and tunnel.poll() is None
    tunnel.kill()
    tunnel.wait()
    run("start")
    by_hand.wait(timeout=10)
    assert len(pids()) == 2 and status_of() == "405"
    print("PASS a bridge started by hand was replaced, and another ngrok was left alone")

    config = (dest / "config.json").read_text()
    (dest / "config.json").write_text(config.replace(WEBHOOK, "http://bad.example"))
    assert "webhookUrl" in run("start", expected=1) and not pids()
    (dest / "config.json").write_text(config)
    run("stop")
    with socket.socket() as busy:
        busy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        busy.bind(("127.0.0.1", port))
        busy.listen()
        assert str(port) in run("start", expected=1) and not pids()
    print("PASS a bridge that cannot start says why and is not retried forever")

    (dest / "routines.json").write_text(json.dumps({"acme/website": "trig_example1"}))
    out = run("install", "--no-ngrok")
    assert set(pids()) == {"bridge"} and "address" not in out and (dest / "routines.json").exists(), out
    out = run("install", "--environment", "env_example1")
    assert set(pids()) == {"bridge"} and "address" not in out and not (dest / "routines.json").exists(), out
    listed = subprocess.run([str(dest / "grok-claude"), "list_projects"], env={}, cwd="/", stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    assert str(dest / "grok-claude") in out and listed.stdout == "alpha: 0 open jobs\n", listed.stdout
    print("PASS the bridge works without ngrok, through its own command")

    run("install", "--ngrok", str(ngrok), "--autostart")
    assert "still in" in run("uninstall") and not pids() and status_of() is None
    assert not list(agents.iterdir()) and not [p for p in dest.iterdir() if p.suffix == ".py" or p.name == "grok-claude"]
    assert (dest / "token").read_text() == token and json.loads((dest / "projects.json").read_text()) == projects
    print("PASS uninstall removed the programs and kept the settings")
finally:
    remove_jobs()
    cleanup()
