#!/usr/bin/env python3
"""Tests for keeping the bridge and its tunnel running. They use real launchd jobs with temporary names."""
import json, plistlib, sys, time

sys.dont_write_bytecode = True
from harness import *

if sys.platform != "darwin":
    sys.exit("SKIP this needs launchd")

SETUP = SERVER.with_name("setup.py")
DOMAIN = "gui/%d" % os.getuid()
dest = tmp / "installed bridge"
agents = home / "Library" / "LaunchAgents"
labels = set()
ngrok = tmp / "bin" / "ngrok"
ngrok.parent.mkdir()
ngrok.write_text("#!%s\nimport sys, time\nprint('{\"url\":\"https://bridge-example.test\"}', flush=True)\ntime.sleep(600)\n"
                 % sys.executable)
ngrok.chmod(0o700)
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]

def launchctl(*arguments):
    return subprocess.run(["launchctl", *arguments], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)

def run(action, *arguments, expected=0):
    target = SETUP if action == "install" or not (dest / "setup.py").exists() else dest / "setup.py"
    r = subprocess.run([sys.executable, "-B", str(target), action, "--dir", str(dest), *arguments], env=env,
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       universal_newlines=True, timeout=60)
    for p in list(dest.glob("*.plist")) + list(agents.glob("*.plist")):
        labels.add(plistlib.loads(p.read_bytes())["Label"])
    token = (dest / "token").read_text().strip() if (dest / "token").exists() else None
    assert "Traceback" not in r.stdout and not (token and token in r.stdout), r.stdout
    assert r.returncode == expected, r.stdout
    return r.stdout

def pids():
    """Return the process of each job, as launchd reports it."""
    found = {}
    for label in labels:
        match = re.search(r"^\s*pid = (\d+)", launchctl("print", DOMAIN + "/" + label).stdout, re.M)
        if match:
            found[label.split("claude-")[1].split(".")[0]] = int(match.group(1))
    return found

def status_of(method="GET"):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(b"GET /mcp HTTP/1.0\r\n\r\n")
            return s.recv(64).split()[1].decode()
    except OSError:
        return None

def wait_for(condition):
    end = time.time() + 20
    while time.time() < end:
        if condition():
            return
        time.sleep(.1)
    raise AssertionError("Timed out: %s %s" % (pids(), status_of()))

options = ["--claude", str(stand_in), "--ngrok", str(ngrok), "--port", str(port)]
try:
    assert "--webhook" in run("install", *options, expected=1)
    assert "not found" in run("install", "--webhook", WEBHOOK, "--claude", str(tmp / "none"), "--ngrok", str(ngrok), expected=1)
    assert not dest.exists() and "Not installed" in run("status", expected=1)
    print("PASS a refused install changed nothing")

    out = run("install", "--webhook", WEBHOOK, *options)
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
    assert set(pids()) == {"bridge"} and "Address" not in out and (dest / "routines.json").exists(), out
    out = run("install", "--environment", "env_example1")
    assert set(pids()) == {"bridge"} and "Address" not in out and not (dest / "routines.json").exists(), out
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
    for label in labels:
        launchctl("bootout", DOMAIN + "/" + label)
    cleanup()
