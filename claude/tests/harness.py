"""Shared setup for the Claude tests: real servers that can only reach a stand-in for the claude command."""
import http.client, itertools, json, os, re, shutil, signal, socket, subprocess, sys, tempfile, time
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server.py"
WEBHOOK = "https://example.com/hook"
ONE = {"alpha": "session_example1"}
TWO = {"alpha": "session_example1", "beta": "session_example2"}
tmp = Path(tempfile.mkdtemp(prefix="grok-claude-test-")).resolve()
home = tmp / "home"
home.mkdir()
env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONUNBUFFERED": "1"}  # so that no output is lost at the end
numbers = itertools.count(1)
bridges = []

stand_in = tmp / "stand-in"
stand_in.write_text("#!%s\n" % sys.executable + r'''
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
mode = (here / "mode").read_text()
if "RemoteTrigger" in sys.argv:
    import routines
    sys.exit(routines.answer(here, sys.argv))
sys.dont_write_bytecode = True
with open(here / "calls", "a") as f:
    f.write(json.dumps(sys.argv) + "\n")
if mode == "hang":
    time.sleep(20)
if mode == "refuse":
    sys.exit("The stand-in refused")
if mode == "garbled":
    sys.stdout.buffer.write(b"\xff\xfe\n")
if mode != "silent":
    print("Sent to cloud session", sys.argv[-1])
''')
stand_in.chmod(0o700)
(tmp / "routines.py").write_text(r'''
"""A stand-in for Claude's routines, reached through the claude command's RemoteTrigger tool."""
import fcntl, json, time

def answer(here, argv):
    request = json.loads(argv[argv.index("-p") + 1].split("\n", 1)[1])
    with open(here / "routines.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(here / "asked", "a") as f:
            f.write(json.dumps([request, argv]) + "\n")
        path = here / "routines"
        known = json.loads(path.read_text()) if path.exists() else []
        faults = json.loads((here / "faults").read_text()) if (here / "faults").exists() else {}
        fault = faults.get(request["action"])
        def emit(**event):
            print(json.dumps(event), flush=True)
        print("not json")
        emit(type="system", subtype="init")
        if fault == "no call":
            return emit(type="result", result="Not logged in")
        emit(type="assistant", message={"content": [{"type": "tool_use", "name": "RemoteTrigger", "input": request}]})
        if fault == "hang":
            time.sleep(20)
        if fault == "die":
            return 1
        def result(found, **more):
            emit(type="user", message={"content": [{"type": "tool_result", "content": "shortened"}]},
                 tool_use_result=found, **more)
        if fault == "denied":
            result("Error: needs your approval", tool_result_meta=[{"non_execution_kind": "user-rejected"}])
        elif fault == "broken":
            result("Error: connection reset")
        elif fault:
            result(fault)
        elif request["action"] == "list":
            result({"status": 200, "json": json.dumps({"data": known, "has_more": False})})
        elif request["action"] == "create":
            made = {**request["body"], "id": "trig_example%d" % (len(known) + 1)}
            path.write_text(json.dumps(known + [made]))
            result({"status": 200, "json": json.dumps({"trigger": made})})
        elif request["trigger_id"] in [r["id"] for r in known]:
            [mine] = [r for r in known if r["id"] == request["trigger_id"]]
            if request["action"] == "update":
                mine.update(request["body"])
                path.write_text(json.dumps(known))
            moved = here / "move after run"
            answer = {"session_id": "cse_example9", "trigger": mine}
            if request["action"] == "run" and moved.exists():  # another bridge changed the repo just before
                answer = {"session_id": "cse_wrong", "trigger": {**mine, "job_config": json.loads(moved.read_text())}}
                moved.unlink()
            result({"status": 200, "json": json.dumps(answer)})
        else:
            result({"status": 404, "json": json.dumps({"error": {"message": "Trigger not found"}})})
    time.sleep(20)  # the server must not wait for the end
''')

def behave(mode):
    """Choose what the stand-in does: ok, garbled, silent, refuse or hang."""
    (tmp / "mode").write_text(mode)

behave("ok")

def fault(**faults):
    """Choose which routine requests go wrong, and how."""
    (tmp / "faults").write_text(json.dumps(faults))

def asked():
    """Return every routine request with the arguments of the claude command, oldest first."""
    path = tmp / "asked"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

def calls():
    """Return the arguments of every run of the stand-in, oldest first."""
    path = tmp / "calls"
    text = path.read_text() if path.exists() else ""
    assert not any(b.token in text for b in bridges), "The token was passed to the claude command"
    return [json.loads(line) for line in text.splitlines()]

def command(folder):
    return [sys.executable, "-B", str(SERVER)] + (["--dir", str(folder)] if folder else [])

def make_folder(files, folder=None):
    """Create a state folder. Text is written as it is, and anything else as JSON."""
    folder = folder or tmp / ("state-%d" % next(numbers))
    folder.mkdir()
    for name, value in files.items():
        (folder / name).write_text(value if isinstance(value, str) else json.dumps(value))
    return folder

def config(**changes):
    return {"webhookUrl": WEBHOOK, "port": 0, "claudeCommand": str(stand_in), **changes}

def refused(folder):
    """Start a server that must stop with a one-line error and change nothing. Return the error."""
    def contents():
        return {p.name: p.read_bytes() for p in folder.iterdir()} if folder.exists() else None
    before = contents()
    r = subprocess.run(command(folder), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, universal_newlines=True, timeout=15)
    assert r.returncode == 1 and re.fullmatch(r"Error: [^\n]+\n", r.stdout), (r.returncode, r.stdout)
    assert contents() == before, "A failed start changed the folder"
    return r.stdout

class Bridge:
    """A running server with its own state folder."""

    def __init__(self, projects=None, jobs=None, folder=None, use_default=False, **changes):
        if folder is None:
            files = {"config.json": config(**changes)}
            if projects is not None:
                files["projects.json"] = projects
            if jobs is not None:
                files["jobs.json"] = jobs
            folder = make_folder(files, home / ".grok-claude" if use_default else None)
        self.folder = folder
        self.log = tmp / ("log-%d" % next(numbers))
        with open(self.log, "wb") as log:
            # Without a umask, only modes that the server sets itself keep its files private.
            self.process = subprocess.Popen(command(None if use_default else folder), env=env, cwd=str(tmp), umask=0,
                                            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        try:
            deadline = time.time() + 15
            while not (found := re.search(r"^Listening on http://127\.0\.0\.1:(\d+)/mcp$", self.log.read_text(), re.M)):
                assert self.process.poll() is None and time.time() < deadline, "No start:\n" + self.log.read_text()
                time.sleep(.02)
            self.port = int(found.group(1))
            self.token = (folder / "token").read_text().strip()
        except BaseException:
            self.kill()
            raise
        bridges.append(self)

    def http(self, body=b"", method="POST", path="/mcp", auth="valid", length=None):
        """Return the status and body. A dropped connection raises an exception."""
        head = "%s %s HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: %d\r\n" % (
            method, path, len(body) if length is None else length)
        if auth is not None:
            head += "Authorization: %s\r\n" % ("Bearer " + self.token if auth == "valid" else auth)
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
            s.sendall(head.encode("latin-1") + b"\r\n" + body)
            response = http.client.HTTPResponse(s)
            response.begin()
            text = response.read().decode()
        assert self.token not in text, "The token appeared in a response"
        return response.status, text

    def rpc(self, method, **fields):
        """Return the result or the error code of a JSON-RPC request."""
        status, text = self.http(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, **fields}).encode())
        response = json.loads(text)
        assert status == 200 and response["jsonrpc"] == "2.0" and response["id"] == 1, text
        assert ("result" in response) != ("error" in response), text
        if "error" in response:
            assert isinstance(response["error"]["message"], str), text
            return response["error"]["code"]
        return response["result"]

    def tool(self, tool, /, **arguments):
        """Return the text of a tool call that must succeed."""
        text, failed = self.call(tool, arguments)
        assert not failed, text
        return text

    def error(self, tool, /, **arguments):
        """Return the text of a tool call that must fail."""
        text, failed = self.call(tool, arguments)
        assert failed, text
        return text

    def call(self, tool, arguments):
        result = self.rpc("tools/call", params={"name": tool, "arguments": arguments})
        [content] = result["content"]
        assert content["type"] == "text"
        return content["text"], result["isError"]

    def send(self, message, **arguments):
        """Send a message that must be queued. Return its request_id."""
        text = self.tool("message_claude_project", message=message, **arguments)
        return re.search(r"request_id=(req_[0-9a-f]{8}) ", text).group(1)

    def stored(self, name):
        return json.loads((self.folder / name).read_text())

    def kill(self):
        try:
            os.killpg(self.process.pid, signal.SIGKILL)  # includes a stand-in that still runs
        except (ProcessLookupError, PermissionError):  # macOS reports a dead group as not permitted
            pass
        self.process.wait()

    def stop(self):
        assert self.process.poll() is None, "The server stopped:\n" + self.log.read_text()
        self.kill()
        assert self.token not in self.log.read_text(), "The token appeared in the server's output"

    def restart(self):
        self.stop()
        return Bridge(folder=self.folder)

def finish():
    """Check the output of every server that still runs."""
    for bridge in bridges:
        if bridge.process.returncode is None:
            bridge.stop()

def cleanup():
    for bridge in bridges:
        bridge.kill()
    shutil.rmtree(str(tmp), ignore_errors=True)
