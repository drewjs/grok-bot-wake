#!/usr/bin/env python3
"""t3-wake: watch every T3 project and POST run-ended / needs-input events."""
import fcntl, json, os, signal, socket, sqlite3, subprocess, sys, time
import urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_FILE = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else HERE / "config.json"
ENDED = {"completed", "failed", "interrupted", "cancelled", "rolled_back"}
ACTIVE = {"preparing", "queued", "starting", "running", "waiting"}

def expand(value):
    return Path(os.path.expandvars(os.path.expanduser(value)))

def parse_time(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None

def iso(t=None):
    return (t or datetime.now(timezone.utc)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None

def state_of(t):
    return "needs_input" if t.get("waitingForInput") is True else (t.get("status") or "idle")

class Watcher:
    def __init__(self, config):
        self.config = config
        self.interval = float(config.get("pollSeconds", 2))
        self.t3_home = expand(config["t3Home"])
        self.secret_file = expand(config["secretFile"])
        self.log_file = expand(config["logFile"])
        command = os.path.expandvars(os.path.expanduser(config.get("t3Command", "t3")))
        self.command = command
        self.machine = config.get("machine") or socket.gethostname()
        if config.get("path"):
            os.environ["PATH"] = config["path"]
        self.projects = {}  # project id -> baseline time, or None until first successful read
        self.seen = {}
        self.sent = set()
        self.errors = {}

    def log(self, msg):
        line = iso() + " " + msg
        with open(self.log_file, "a") as f:
            f.write(line + "\n")
        print(line, flush=True)

    def error(self, key, msg):
        if self.errors.get(key) != msg:
            self.log(msg)
        self.errors[key] = msg

    def recovered(self, key):
        if key in self.errors:
            del self.errors[key]
            self.log("recovered " + key)

    def discover(self):
        # The T3 CLI has no project-list command. Read only project ids and titles.
        db = self.t3_home / "userdata" / "statev2.sqlite"
        if not db.exists():
            db = self.t3_home / "userdata" / "state.sqlite"
        conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            rows = conn.execute(
                "SELECT project_id, title FROM projection_projects WHERE deleted_at IS NULL"
            ).fetchall()
        finally:
            conn.close()
        return {row[0]: row[1] for row in rows}

    def list_threads(self, project):
        out = subprocess.run(
            [self.command, "thread", "list", "--base-dir", str(self.t3_home),
             "--project", project, "--json"],
            capture_output=True, text=True, timeout=float(self.config.get("commandTimeoutSeconds", 15)),
            cwd=str(Path.home()),
        )
        if out.returncode != 0:
            raise RuntimeError("t3 thread list exited %d: %s" % (out.returncode, out.stderr.strip()[:200]))
        data = json.loads(out.stdout)
        if not isinstance(data, list):
            data = data["threads"]
        if not isinstance(data, list):
            raise RuntimeError("unexpected thread list")
        return data

    def sync(self, discovered):
        for project, title in discovered.items():
            if project not in self.projects:
                self.projects[project] = None
                self.log("discovered project=%s title=%r" % (project, title))
        for project in list(self.projects):
            if project not in discovered:
                del self.projects[project]
                self.errors.pop("project=" + project, None)
                self.log("project no longer present project=" + project)

    def process(self, project, threads, started_read=None):
        if project not in self.projects:
            return
        baseline = self.projects[project]
        if baseline is None:
            for t in threads:
                self.seen[t["threadId"]] = (state_of(t), t.get("latestRunId"))
            self.projects[project] = started_read or datetime.now(timezone.utc)
            self.log("baseline project=%s threads=%d (no notifications)" % (project, len(threads)))
            return
        for t in threads:
            try:
                self.process_thread(t, baseline)
            except Exception as e:
                self.log("thread processing error project=%s: %s" % (project, type(e).__name__))

    def process_thread(self, t, baseline):
        tid = t["threadId"]
        cur = (state_of(t), t.get("latestRunId"))
        prev = self.seen.get(tid)
        self.seen[tid] = cur
        if prev == cur:
            return
        status, run = cur
        prev_status = prev[0] if prev else None
        fire = None
        if prev is None:
            created = parse_time(t.get("createdAt"))
            is_new = created is not None and created >= baseline
            if is_new and (status == "needs_input" or status in ENDED):
                fire = status
        elif status == "needs_input":
            fire = "needs_input"
        elif status in ENDED and (prev_status in ACTIVE or prev_status == "needs_input" or prev[1] != run):
            fire = status
        if not fire:
            return
        if fire != "needs_input":
            key = (tid, run, fire)
            if key in self.sent:
                return
            self.sent.add(key)
        title = (t.get("title") or "")[:200]
        payload = {"threadId": tid, "title": title, "status": fire, "eventTime": t.get("updatedAt"), "machine": self.machine}
        self.log("detected thread=%s status=%s prev=%s t3UpdatedAt=%s title=%r" %
                 (tid, fire, prev_status, t.get("updatedAt"), title))
        result = self.post(payload)
        self.log("post thread=%s status=%s -> %s" % (tid, fire, result))

    def post(self, payload):
        try:
            secret = self.secret_file.read_text().strip()
        except FileNotFoundError:
            return "skipped (no secret file yet)"
        if not secret:
            return "skipped (secret file is empty)"
        mode = self.secret_file.stat().st_mode & 0o777
        if mode & 0o077:
            return "skipped (secret file must be chmod 600)"
        req = urllib.request.Request(self.config["webhookUrl"], data=json.dumps(payload).encode(),
            method="POST", headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + secret,
                "User-Agent": "t3-wake",
            })
        t0 = time.monotonic()
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=15) as r:
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception as e:
            return "error %s after %.2fs" % (type(e).__name__, time.monotonic() - t0)
        return "HTTP %s in %.2fs" % (code, time.monotonic() - t0)

    def run(self, lock_dir):
        lock = open(lock_dir / "watch.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("Another watcher is already running.", file=sys.stderr)
            sys.exit(1)
        (lock_dir / "watch.pid").write_text(str(os.getpid()) + "\n")
        self.log("watcher started pid %d, all projects, poll every %.1fs" % (os.getpid(), self.interval))
        pool = ThreadPoolExecutor(max_workers=8)
        pending = {}  # future -> (project, start time)
        busy = set()
        due = {}
        next_discovery = 0.0
        while True:
            now = time.monotonic()
            if now >= next_discovery:
                try:
                    self.sync(self.discover())
                    self.recovered("discovery")
                except Exception as e:
                    self.error("discovery", "discovery error: %s: %s" % (type(e).__name__, e))
                next_discovery = now + self.interval
            for project in self.projects:
                if project not in busy and now >= due.get(project, 0):
                    busy.add(project)
                    due[project] = now + self.interval
                    pending[pool.submit(self.list_threads, project)] = (project, datetime.now(timezone.utc))
            if pending:
                done, _ = wait(list(pending), timeout=0.2, return_when=FIRST_COMPLETED)
            else:
                time.sleep(0.2)
                done = []
            for future in done:
                project, started_read = pending.pop(future)
                busy.discard(project)
                try:
                    threads = future.result()
                    self.process(project, threads, started_read)
                    self.recovered("project=" + project)
                except Exception as e:
                    self.error("project=" + project,
                               "poll error project=%s: %s: %s" % (project, type(e).__name__, e))

def main():
    os.umask(0o077)
    config = json.loads(CONFIG_FILE.read_text())
    def stop(*_):
        try:
            sys.stdout.flush()
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, stop)
    Watcher(config).run(HERE)

if __name__ == "__main__":
    main()
