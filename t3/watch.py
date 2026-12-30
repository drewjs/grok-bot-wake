#!/usr/bin/env python3
"""grok-bot-wake: watch every T3 project and POST run-ended / needs-input events to the bot that owns it."""
import fcntl, json, os, re, signal, socket, sqlite3, subprocess, sys, time
import urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

VERSION = "0.0.1"  # the only place to change it; CHANGELOG.md and the git tag follow it
HERE = Path(__file__).resolve().parent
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

class FormatError(RuntimeError):
    def __init__(self, problem):
        super().__init__("T3's database is not in the expected format: %s. Nothing can be routed "
                         "until grok-bot-wake supports this T3 version." % problem)

def read_projects(t3_home):
    """Return {project id: (title, folder)}. T3 has no project-list command, so read its database."""
    db = t3_home / "userdata" / "statev2.sqlite"
    if not db.exists():
        db = t3_home / "userdata" / "state.sqlite"
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        found = {row[1] for row in conn.execute("PRAGMA table_info(projection_projects)")}
        missing = {"project_id", "title", "workspace_root", "deleted_at"} - found
        if missing:
            raise FormatError("projection_projects has no " + ", ".join(sorted(missing)))
        rows = conn.execute("SELECT project_id, title, workspace_root FROM projection_projects "
                            "WHERE deleted_at IS NULL").fetchall()
    finally:
        conn.close()
    if any(not isinstance(value, str) for row in rows for value in row) or \
            any(not os.path.isabs(row[2]) for row in rows):
        raise FormatError("a project has an unexpected id, title or folder")
    # Scratch threads have no repo, even if a parent of T3's data folder is one.
    scratch = os.path.realpath(t3_home / "scratch")
    return {pid: (title, None if os.path.realpath(root) == scratch else root) for pid, title, root in rows}

def repo_from_remote(url):
    """Reduce an SSH or HTTPS remote to lower-case owner/name, or None for a local path."""
    if "://" in url:
        parts = urlsplit(url)
        path = "" if parts.scheme == "file" else parts.path
    else:
        host, _, path = url.partition(":")
        if "/" in host:
            path = ""
    path = path.strip().strip("/").lower()
    path = path[:-4] if path.endswith(".git") else path
    return path if re.fullmatch(r"[^/\s]+(/[^/\s]+)+", path) else None

def parse_repo(value):
    """Accept owner/name, host/owner/name or a remote URL, as typed by the owner."""
    if re.match(r"[^/:]+\.[^/:]+/[^/]+/", value):
        value = "https://" + value
    repo = repo_from_remote(value if ":" in value else "repo:" + value)
    if not repo:
        raise ValueError("%r is not a repo. Use owner/name, such as acme/website." % value)
    return repo

def read_repo(folder):
    """Return owner/name for a project folder, or None if it has no remote. Raise if git cannot tell."""
    if folder is None:
        return None
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = subprocess.run(["git", "-C", folder, "config", "-z", "--get-regexp", r"^remote\..*\.url$"],
                         capture_output=True, text=True, timeout=10, env=env)
    if out.returncode not in (0, 1):  # 1 means no remote is set
        raise RuntimeError("could not read the git remote of %s (git exited %d)" % (folder, out.returncode))
    remotes = {}
    for entry in out.stdout.split("\0"):
        key, _, url = entry.partition("\n")
        repo = repo_from_remote(url)
        if repo:
            remotes.setdefault(key[len("remote."):-len(".url")], repo)
    # T3 prefers the same remotes in the same order.
    for name in ["upstream", "origin"] + sorted(remotes):
        if name in remotes:
            return remotes[name]
    return None

def read_routes(config):
    """Return (bots, fallback) from the config. Raise ValueError if it is unclear who gets an event."""
    if not isinstance(config.get("bots"), dict):
        raise ValueError("The config has no bots. Run setup.py install to upgrade it.")
    bots, owners = {}, {}
    for name, bot in config["bots"].items():
        bots[name] = {
            "webhookUrl": bot["webhookUrl"],
            "secretFile": expand(bot["secretFile"]),
            "repos": {parse_repo(repo) for repo in bot.get("repos", [])},
            "projects": set(bot.get("projects", [])),
        }
        claims = [("Repo", repo) for repo in bots[name]["repos"]]
        claims += [("Project", title) for title in bots[name]["projects"]]
        claims.append(("Key file", str(bots[name]["secretFile"])))
        for claim in claims:
            if claim in owners:
                raise ValueError("%s %s belongs to both %s and %s." % (*claim, owners[claim], name))
            owners[claim] = name
    fallback = config.get("fallback")
    if fallback is not None and fallback not in bots:
        raise ValueError("The fallback bot %s does not exist." % fallback)
    return bots, fallback

def route(routes, title, folder):
    """Return (bot name or None, repo or None, reason). Raise if the repo is unknown, rather than guess."""
    bots, fallback = routes
    try:
        repo = read_repo(folder)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        if any(bot["repos"] or bot["projects"] for bot in bots.values()):
            raise
        repo = None  # No bot owns anything, so the repo cannot change the answer.
    for name, bot in bots.items():
        if repo in bot["repos"]:
            return name, repo, "repo"
        if repo is None and title in bot["projects"]:
            return name, repo, "project name"
    return fallback, repo, "fallback" if fallback else "no bot owns it and there is no fallback"

class Watcher:
    def __init__(self, config, config_file):
        self.config = config
        self.config_file = config_file
        self.config_stamp = None
        self.interval = float(config.get("pollSeconds", 2))
        self.t3_home = expand(config["t3Home"])
        self.log_file = expand(config["logFile"])
        command = os.path.expandvars(os.path.expanduser(config.get("t3Command", "t3")))
        self.command = command
        self.machine = config.get("machine") or socket.gethostname()
        if config.get("path"):
            os.environ["PATH"] = config["path"]
        self.routes = ({}, None)  # bots by name, fallback name
        self.queues = {}  # bot name -> single worker, so a slow webhook only delays its own bot
        self.info = {}  # project id -> (title, folder)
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

    def load_routes(self):
        stat = self.config_file.stat()
        stamp = (stat.st_mtime_ns, stat.st_ino)
        if stamp != self.config_stamp:
            self.routes = read_routes(json.loads(self.config_file.read_text()))
            self.config_stamp = stamp
            self.log("bots loaded: %s; fallback: %s" % (", ".join(self.routes[0]) or "none", self.routes[1] or "none"))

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
        self.info = discovered
        for project, (title, _) in discovered.items():
            if project not in self.projects:
                self.projects[project] = None
                self.log("discovered project=%s title=%r" % (project, title))
        for project in list(self.projects):
            if project not in discovered:
                del self.projects[project]
                self.errors.pop("project=" + project, None)
                self.log("project no longer present project=" + project)

    def poll(self, project, info, started_read):
        self.process(project, info, self.list_threads(project), started_read)

    def process(self, project, info, threads, started_read):
        if project not in self.projects:
            return
        baseline = self.projects[project]
        if baseline is None:
            for t in threads:
                self.seen[t["threadId"]] = (state_of(t), t.get("latestRunId"))
            self.projects[project] = started_read
            self.log("baseline project=%s threads=%d (no notifications)" % (project, len(threads)))
            return
        changed = [t for t in threads if self.seen.get(t["threadId"]) != (state_of(t), t.get("latestRunId"))]
        if not changed:
            return
        # If this raises, the threads stay unseen and the next poll tries again.
        target = route(self.routes, *info)
        for t in changed:
            try:
                self.process_thread(t, baseline, info[0], target)
            except Exception as e:
                self.log("thread processing error project=%s: %s" % (project, type(e).__name__))

    def process_thread(self, t, baseline, project_title, target):
        tid = t["threadId"]
        cur = (state_of(t), t.get("latestRunId"))
        prev = self.seen.get(tid)
        self.seen[tid] = cur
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
        bot, repo, reason = target
        title = (t.get("title") or "")[:200]
        payload = {"threadId": tid, "title": title, "status": fire, "eventTime": t.get("updatedAt"), "machine": self.machine,
                   "project": project_title, "repo": repo}
        self.log("detected thread=%s status=%s prev=%s t3UpdatedAt=%s title=%r" %
                 (tid, fire, prev_status, t.get("updatedAt"), title))
        where = "project=%r repo=%s" % (project_title, repo or "none")
        if bot is None:
            self.log("skipped thread=%s status=%s %s: %s" % (tid, fire, where, reason))
            return
        self.log("routed thread=%s status=%s %s bot=%s (%s)" % (tid, fire, where, bot, reason))
        queue = self.queues.setdefault(bot, ThreadPoolExecutor(max_workers=1))
        queue.submit(self.deliver, bot, payload)

    def deliver(self, name, payload):
        try:
            result = self.post(name, payload)
        except Exception as e:
            result = "error " + type(e).__name__
        self.log("post thread=%s status=%s bot=%s -> %s" % (payload["threadId"], payload["status"], name, result))

    def post(self, name, payload):
        # Look the bot up now, so its current key only goes to its current URL.
        bot = self.routes[0].get(name)
        if bot is None:
            return "skipped (bot was removed)"
        try:
            secret = bot["secretFile"].read_text().strip()
        except FileNotFoundError:
            return "skipped (no secret file yet)"
        if not secret:
            return "skipped (secret file is empty)"
        mode = bot["secretFile"].stat().st_mode & 0o777
        if mode & 0o077:
            return "skipped (secret file must be chmod 600)"
        req = urllib.request.Request(bot["webhookUrl"], data=json.dumps(payload).encode(),
            method="POST", headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + secret,
                "User-Agent": "grok-bot-wake",
            })
        t0 = time.monotonic()
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=15) as r:
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception as e:
            reason = getattr(e, "reason", None)  # what a URLError is really about, such as a certificate
            kind = type(reason if isinstance(reason, Exception) else e).__name__
            return "error %s after %.2fs" % (kind, time.monotonic() - t0)
        return "HTTP %s in %.2fs" % (code, time.monotonic() - t0)

    def run(self, lock_dir):
        lock = open(lock_dir / "watch.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("Another watcher is already running.", file=sys.stderr)
            sys.exit(0)  # launchd restarts failures, and trying again would not help here or below
        try:
            self.load_routes()
        except Exception as e:
            self.log("watcher not started, config error: %s: %s" % (type(e).__name__, e))
            sys.exit(0)
        (lock_dir / "watch.pid").write_text(str(os.getpid()) + "\n")
        self.log("watcher started pid %d, all projects, poll every %.1fs" % (os.getpid(), self.interval))
        pool = ThreadPoolExecutor(max_workers=8)
        pending = {}  # future -> project
        busy = set()
        due = {}
        next_discovery = 0.0
        while True:
            now = time.monotonic()
            if now >= next_discovery:
                try:
                    self.load_routes()
                    self.recovered("config")
                except Exception as e:
                    self.error("config", "config error, keeping the bots already loaded: %s: %s" % (type(e).__name__, e))
                try:
                    self.sync(read_projects(self.t3_home))
                    self.recovered("discovery")
                except FormatError as e:
                    self.sync({})
                    self.error("discovery", str(e))
                except Exception as e:
                    self.error("discovery", "discovery error: %s: %s" % (type(e).__name__, e))
                next_discovery = now + self.interval
            for project, info in self.info.items():
                if project not in busy and now >= due.get(project, 0):
                    busy.add(project)
                    due[project] = now + self.interval
                    pending[pool.submit(self.poll, project, info, datetime.now(timezone.utc))] = project
            if pending:
                done, _ = wait(list(pending), timeout=0.2, return_when=FIRST_COMPLETED)
            else:
                time.sleep(0.2)
                done = []
            for future in done:
                project = pending.pop(future)
                busy.discard(project)
                try:
                    future.result()
                    self.recovered("project=" + project)
                except Exception as e:
                    self.error("project=" + project,
                               "poll error project=%s: %s: %s" % (project, type(e).__name__, e))

def main():
    os.umask(0o077)
    config_file = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else HERE / "config.json"
    config = json.loads(config_file.read_text())
    def stop(*_):
        try:
            sys.stdout.flush()
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, stop)
    Watcher(config, config_file).run(HERE)

if __name__ == "__main__":
    main()
