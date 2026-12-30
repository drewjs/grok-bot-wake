#!/usr/bin/env python3
"""Integration tests using a fake T3 command, database and webhook."""
import json, os, pty, select, shutil, sqlite3, subprocess, sys, tempfile, threading, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SETUP = Path(__file__).resolve().parents[1] / "setup.py"
GOOD = "dummy_good_key_1234567890abcdef"
BAD = "dummy_bad_key_1234567890abcdef"
events = []

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ok = self.headers.get("Authorization") == "Bearer " + GOOD
        if ok:
            events.append(data)
        self.send_response(200 if ok else 401)
        self.end_headers()

server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = "http://127.0.0.1:%d" % server.server_port
tmp = Path(tempfile.mkdtemp(prefix="t3-wake-test-")).resolve()
home = tmp / "home"
userdata = home / ".t3" / "userdata"
userdata.mkdir(parents=True)
db = sqlite3.connect(str(userdata / "statev2.sqlite"))
db.execute("CREATE TABLE projection_projects(project_id TEXT, title TEXT, deleted_at TEXT)")
db.execute("INSERT INTO projection_projects VALUES ('p1', 'Project', NULL)")
db.commit()
db.close()
(userdata / "server-runtime.json").write_text(json.dumps({"origin": url}))
fake = home / ".local" / "bin" / "t3"
fake.parent.mkdir(parents=True)
threads = tmp / "threads.json"
threads.write_text("[]")
fake.write_text("#!%s\nimport sys\nif '--version' in sys.argv:\n print('t3 fake')\nelse:\n print(open(%r).read())\n"
                % (sys.executable, str(threads)))
fake.chmod(0o755)
dest = tmp / "installed watcher"
env = dict(os.environ, HOME=str(home), PATH="/usr/bin:/bin")
env.pop("T3CODE_HOME", None)

def command(action="install", *args):
    target = dest / "setup.py" if (dest / "setup.py").exists() else SETUP
    if action == "install":
        target = SETUP
    return [sys.executable, "-B", str(target), action, "--dir", str(dest)] + list(args)

def check(text, code, expected):
    assert GOOD not in text and BAD not in text, "Key appeared in output"
    assert code == expected, "Exit %s, expected %s:\n%s" % (code, expected, text)
    return text

def cli(action="install", *args, expected=0):
    extra = ["--non-interactive"] if action != "set-key" else []
    r = subprocess.run(command(action, *(list(args) + extra)), env=env, stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       universal_newlines=True, timeout=30)
    return check(r.stdout, r.returncode, expected)

def terminal(action, *args, answers=(), expected=0):
    pid, fd = pty.fork()
    if pid == 0:
        cmd = command(action, *args)
        os.execvpe(cmd[0], cmd, env)
    out = b""
    pending = list(answers)
    offset = 0
    deadline = time.time() + 30
    code = None
    try:
        while time.time() < deadline:
            if select.select([fd], [], [], .1)[0]:
                try:
                    out += os.read(fd, 65536)
                except OSError:
                    pass
            if pending:
                text = out.decode(errors="replace")
                idx = text.find(pending[0][0], offset)
                if idx >= 0:
                    time.sleep(.1)
                    os.write(fd, (pending[0][1] + "\n").encode())
                    offset = idx + len(pending[0][0])
                    pending.pop(0)
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else -1
                while select.select([fd], [], [], .1)[0]:
                    try:
                        chunk = os.read(fd, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    out += chunk
                break
        if code is None:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            raise AssertionError("Timed out:\n" + out.decode(errors="replace"))
    finally:
        os.close(fd)
    assert not pending, pending
    return check(out.decode(errors="replace"), code, expected)

def watchers():
    out = subprocess.check_output(["ps", "-ax", "-o", "pid=,stat=,command="], universal_newlines=True)
    result = []
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and not parts[1].startswith("Z") and str(dest / "watch.py") in parts[2]:
            result.append(int(parts[0]))
    return result

def wait_for(fn):
    end = time.time() + 8
    while time.time() < end:
        if fn():
            return
        time.sleep(.1)
    raise AssertionError("Condition timed out")

def config():
    return json.loads((dest / "config.json").read_text())

try:
    hidden = fake.with_name("t3.hidden")
    fake.rename(hidden)
    out = cli("install", "--webhook", url, expected=1)
    assert "was not found" in out, out
    hidden.rename(fake)
    assert "webhook URL" in cli("install", expected=1)
    (userdata / "server-runtime.json").write_text(json.dumps({"origin": "http://127.0.0.1:1"}))
    assert "not reachable" in cli("install", "--webhook", url, expected=1)
    (userdata / "server-runtime.json").write_text(json.dumps({"origin": url}))
    database = userdata / "statev2.sqlite"
    database.rename(userdata / "saved.sqlite")
    assert "database was not found" in cli("install", "--webhook", url, expected=1)
    (userdata / "saved.sqlite").rename(database)
    assert not dest.exists()
    print("PASS failed preflight checks changed nothing")

    login = ["--autostart"] if sys.platform.startswith("linux") else []
    out = cli("install", "--webhook", url + "/hook", "--machine", "test-machine", *login)
    assert "set-key" in out and len(watchers()) == 1
    assert not (dest / "secret").exists() and not events
    assert config()["machine"] == "test-machine"
    assert config()["t3Command"] == str(fake)
    if login:
        assert "not supported yet on Linux" in out
    assert "No webhook key saved" in cli("test", expected=1)
    print("PASS non-interactive install without a key")

    terminal("set-key", answers=[("Paste the webhook key", "short"), ("Paste the webhook key", GOOD)])
    assert (dest / "secret").stat().st_mode & 0o777 == 0o600
    assert "Webhook accepted" in cli("test")
    assert events[-1]["status"] == "test" and events[-1]["machine"] == "test-machine"
    print("PASS separate hidden key command and test notification")

    wait_for(lambda: "baseline project=" in (dest / "watch.log").read_text())
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + 2)) + ".000Z"
    threads.write_text(json.dumps([dict(threadId="t1", title="Test", status="completed",
        latestRunId="r1", createdAt=now, updatedAt=now, content="PRIVATE THREAD CONTENT")]))
    wait_for(lambda: any(e.get("threadId") == "t1" for e in events))
    event = next(e for e in events if e.get("threadId") == "t1")
    assert set(event) == {"threadId", "title", "status", "eventTime", "machine"}
    assert event["machine"] == "test-machine"
    print("PASS thread notification contains only allowed metadata")

    old_pid = watchers()[0]
    cfg = config()
    cfg["pollSeconds"] = 1
    (dest / "config.json").write_text(json.dumps(cfg))
    cli("install")
    assert config()["pollSeconds"] == 1 and config()["machine"] == "test-machine"
    assert config()["webhookUrl"] == url + "/hook"
    assert (dest / "secret").read_text().strip() == GOOD
    assert (dest / "watch.log").read_text().count("watcher started") == 2
    assert len(watchers()) == 1 and watchers()[0] != old_pid
    terminal("set-key", answers=[("Keep the existing webhook key?", "")])
    print("PASS rerun preserved config, key and log with one watcher")

    terminal("set-key", answers=[("Keep the existing webhook key?", "n"), ("Paste the webhook key", BAD)])
    assert "Wrong key" in cli("test", expected=2)
    terminal("set-key", answers=[("Keep the existing webhook key?", "n"), ("Paste the webhook key", GOOD)])
    cli("install", "--webhook", "http://127.0.0.1:1", expected=2)
    assert "Webhook unreachable" in cli("test", expected=2)
    cli("install", "--webhook", url + "/hook", "--machine", "renamed-machine", "--t3", str(fake))
    assert config()["machine"] == "renamed-machine"
    print("PASS wrong key and unreachable webhook")

    cli("stop")
    assert not watchers() and "stopped" in cli("status")
    assert "<key>ProgramArguments</key>" in cli("plist")
    cli("start")
    cli("start")
    assert len(watchers()) == 1 and "Watcher is running" in cli("status")
    print("PASS start, stop, status and plist generation")

    (dest / "unrelated.txt").write_text("keep")
    outside = tmp / "outside.txt"
    outside.write_text("keep-outside")
    manifest = json.loads((dest / "installed.json").read_text())
    manifest["files"].append(str(outside))
    (dest / "installed.json").write_text(json.dumps(manifest))
    terminal("uninstall", answers=[("Also delete the saved webhook key?", "")])
    assert not watchers()
    assert outside.read_text() == "keep-outside"
    assert sorted(p.name for p in dest.iterdir()) == ["secret", "unrelated.txt"]
    (dest / "unrelated.txt").unlink()
    cli("install", "--webhook", url + "/hook", "--machine", "test-machine")
    cli("uninstall", "--delete-key")
    assert not watchers()
    assert not dest.exists()

    cli("install", "--webhook", url + "/hook")
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    cli("uninstall")
    assert [p.name for p in dest.iterdir()] == ["secret"]
    cli("install", "--webhook", url + "/hook")
    terminal("uninstall", answers=[("Also delete the saved webhook key?", "y")])
    assert not dest.exists() and not watchers()
    print("PASS uninstall removed owned files and respected key choices")

    terminal("install", "--webhook", url + "/hook", answers=[
        ("Machine name:", "interactive-machine"),
        ("Start automatically at login?", ""),
        ("Paste the webhook key", GOOD),
    ])
    assert config()["machine"] == "interactive-machine" and len(watchers()) == 1
    cli("uninstall", "--delete-key")
    assert not dest.exists()
    print("PASS interactive install and final uninstall")
finally:
    for pid in watchers():
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            pass
    server.shutdown()
    shutil.rmtree(str(tmp), ignore_errors=True)
