"""Shared setup for the integration tests: a fake T3 command, database and webhook."""
import json, os, plistlib, pty, select, shutil, sqlite3, subprocess, sys, tempfile, threading, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SETUP = Path(__file__).resolve().parents[1] / "setup.py"
GOOD = "dummy_good_key_1234567890abcdef"
BAD = "dummy_bad_key_1234567890abcdef"
KEYS = {"/hook": GOOD, "/website": "dummy_website_key_1234567890", "/api": "dummy_api_key_1234567890abc"}
events = []
requests = []  # every (path, key, payload), accepted or not
delays = {}  # path -> seconds to wait before failing with HTTP 500
refused = set()  # ids of threads whose events fail with HTTP 500

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        key = self.headers.get("Authorization", "")[len("Bearer "):]
        requests.append((self.path, key, data))
        if self.path in delays or data.get("threadId") in refused:
            time.sleep(delays.get(self.path, 0))
            self.send_response(500)
            self.end_headers()
            return
        ok = key == KEYS.get(self.path, GOOD)
        if ok:
            events.append(data)
        self.send_response(200 if ok else 401)
        self.end_headers()

server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = "http://127.0.0.1:%d" % server.server_port
tmp = Path(tempfile.mkdtemp(prefix="grok-bot-wake-test-")).resolve()
home = tmp / "home"
userdata = home / ".t3" / "userdata"
database = userdata / "statev2.sqlite"
userdata.mkdir(parents=True)
db = sqlite3.connect(str(database))
db.execute("CREATE TABLE projection_projects(project_id TEXT, title TEXT, workspace_root TEXT, deleted_at TEXT)")
db.execute("INSERT INTO projection_projects VALUES ('p1', 'Project', ?, NULL)", (str(tmp),))
db.commit()
db.close()
(userdata / "server-runtime.json").write_text(json.dumps({"origin": url}))
fake = home / ".local" / "bin" / "t3"
fake.parent.mkdir(parents=True)
threads = tmp / "threads.json"
threads.write_text("[]")
fake.write_text("#!%s\nimport sys\nif '--version' in sys.argv:\n print('t3 fake')\nelse:\n import json\n"
                " project = sys.argv[sys.argv.index('--project') + 1]\n"
                " print(json.dumps([t for t in json.load(open(%r)) if t.get('projectId', 'p1') == project]))\n"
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
    assert not any(key in text for key in [BAD, *KEYS.values()]), "Key appeared in output"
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

DOMAIN = "gui/%d" % os.getuid()
labels = set()

def launchctl(*args):
    try:
        return subprocess.run(["launchctl", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except FileNotFoundError:
        return False

def loaded():
    """Return the labels from this test's temporary folder that launchd knows."""
    labels.update(plistlib.loads(p.read_bytes())["Label"] for p in tmp.rglob("*.plist"))
    return [label for label in labels if launchctl("print", DOMAIN + "/" + label)]

def wait_for(fn):
    end = time.time() + 8
    while time.time() < end:
        if fn():
            return
        time.sleep(.1)
    raise AssertionError("Condition timed out")

def watching(project):
    """Wait until the current watcher, not an earlier one, has seen a project."""
    wait_for(lambda: "baseline project=" + project in (dest / "watch.log").read_text().rsplit("watcher started", 1)[1])

def log():
    return (dest / "watch.log").read_text()

def received(tid):
    return [path for path, _, data in requests if data.get("threadId") == tid]

def stamp(seconds=0):
    """A time in T3's format, this many seconds from now."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + seconds)) + ".000Z"

def put_thread(tid, status="completed", run="r1", **more):
    """Add a thread to the fake T3's list, or change it."""
    current = {t["threadId"]: t for t in json.loads(threads.read_text())}
    current[tid] = dict(dict(projectId="p1", title=tid, createdAt=stamp(2)), **current.get(tid, {}))
    current[tid].update(dict(threadId=tid, status=status, latestRunId=run, updatedAt=stamp(2), waitingForInput=False), **more)
    temporary = threads.with_suffix(".tmp")
    temporary.write_text(json.dumps(list(current.values())))
    temporary.replace(threads)

def config():
    return json.loads((dest / "config.json").read_text())

def configure(**values):
    """Change settings that the watcher reads when it starts."""
    cli("stop")
    (dest / "config.json").write_text(json.dumps(dict(config(), **values)))
    cli("start")
    watching("p1")

def sql(path, statement, *values):
    conn = sqlite3.connect(str(path), timeout=5)
    try:
        with conn:
            return conn.execute(statement, values).fetchall()
    finally:
        conn.close()

def cleanup():
    for label in loaded():
        launchctl("bootout", DOMAIN + "/" + label)
    for pid in watchers():
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            pass
    server.shutdown()
    shutil.rmtree(str(tmp), ignore_errors=True)
