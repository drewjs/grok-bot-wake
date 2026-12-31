#!/usr/bin/env python3
"""grok-bot-wake: watch every T3 project and POST run-ended / needs-input events to the bot that owns it."""
import fcntl, json, os, re, signal, socket, sqlite3, subprocess, sys, threading, time, uuid
import urllib.request, urllib.error
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

VERSION = "0.1.0"  # the only place to change it; CHANGELOG.md and the git tag follow it
HERE = Path(__file__).resolve().parent
ENDED = {"completed", "failed", "interrupted", "cancelled", "rolled_back"}
ACTIVE = {"preparing", "queued", "starting", "running", "waiting"}
APPROVALS = {"command", "file-read", "file-change", "mcp-elicitation", "permission"}
DAY = 24 * 3600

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

def open_t3(t3_home):
    db = t3_home / "userdata" / "statev2.sqlite"
    if not db.exists():
        db = t3_home / "userdata" / "state.sqlite"
    return sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)

def read_projects(t3_home):
    """Return {project id: (title, folder)}. T3 has no project-list command, so read its database."""
    conn = open_t3(t3_home)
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

def json_field(table, path):
    # Without the guard, one row with broken JSON fails the whole query.
    return "CASE WHEN json_valid(%s.payload_json) THEN json_extract(%s.payload_json, '%s') END" % (table, table, path)

Request = namedtuple("Request", "id kind created live thread project title parent parent_title")

def read_requests(t3_home):
    """Return what delegated sub-threads are waiting for. T3 leaves these threads out of its thread list."""
    conn = open_t3(t3_home)
    try:
        return [Request(*row) for row in conn.execute(
            "SELECT r.runtime_request_id, r.kind, r.created_at, %s = 'live', t.thread_id, t.project_id, t.title, %s, p.title "
            "FROM orchestration_v2_projection_runtime_requests r "
            "JOIN orchestration_v2_projection_threads t ON t.thread_id = r.thread_id "
            "LEFT JOIN orchestration_v2_projection_threads p ON p.thread_id = %s "
            "WHERE r.status = 'pending' AND t.archived_at IS NULL AND t.deleted_at IS NULL AND %s = 'subagent' "
            "ORDER BY r.kind = 'user_input', r.created_at" % (
                json_field("r", "$.responseCapability.type"), json_field("t", "$.lineage.parentThreadId"),
                json_field("t", "$.lineage.parentThreadId"), json_field("t", "$.lineage.relationshipToParent")))]
    finally:
        conn.close()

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

class State:
    """What must survive a restart. Every change is one transaction."""
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS projects(project_id TEXT PRIMARY KEY, baseline TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS threads(thread_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
                status TEXT NOT NULL, run_id TEXT, ended TEXT);
            CREATE TABLE IF NOT EXISTS deliveries(thread_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, bot TEXT NOT NULL,
                payload TEXT NOT NULL, created REAL NOT NULL, attempts INTEGER NOT NULL, next_attempt REAL NOT NULL,
                result TEXT);
        """)
        problem = self.run("PRAGMA integrity_check(1)")[0][0]  # damage does not always stop SQLite from opening a file
        if problem != "ok":
            raise sqlite3.DatabaseError(problem)
        self.run("UPDATE deliveries SET next_attempt = min(created, ?)", time.time())  # all due now, oldest first

    def run(self, sql, *values):
        """Run one statement. Return its rows, or the number of rows it changed."""
        with self.lock, self.db:
            cursor = self.db.execute(sql, values)
            return cursor.fetchall() if cursor.description else cursor.rowcount

    def projects(self):
        return {row[0] for row in self.run("SELECT project_id FROM projects")}

    def baseline(self, project):
        rows = self.run("SELECT baseline FROM projects WHERE project_id = ?", project)
        return parse_time(rows[0][0]) if rows else None

    def begin(self, project, baseline, threads):
        with self.lock, self.db:
            self.db.executemany("REPLACE INTO threads VALUES (?, ?, ?, ?, NULL)", threads)
            self.db.execute("REPLACE INTO projects VALUES (?, ?)", (project, baseline))

    def forget(self, project):
        with self.lock, self.db:
            self.db.execute("DELETE FROM threads WHERE project_id = ?", (project,))
            self.db.execute("DELETE FROM projects WHERE project_id = ?", (project,))

    def thread(self, tid):
        """Return (status, run id, last reported end), or None if the thread was never seen."""
        rows = self.run("SELECT status, run_id, ended FROM threads WHERE thread_id = ?", tid)
        return rows[0] if rows else None

    def record(self, thread, bot=None, event=None):
        """Save a thread (id, project, status, run id, ended) as seen, together with its event if it has one.

        Return the (bot, payload) that no longer waits because of this, or None."""
        with self.lock, self.db:
            self.db.execute("REPLACE INTO threads VALUES (?, ?, ?, ?, ?)", thread)
            old = self.db.execute("SELECT bot, payload FROM deliveries WHERE thread_id = ?", thread[:1]).fetchone()
            if event:
                now = time.time()
                self.db.execute("REPLACE INTO deliveries VALUES (?, ?, ?, ?, ?, 0, ?, NULL)",
                                (thread[0], event["eventId"], bot, json.dumps(event), now, now))
            elif old and thread[2] != "needs_input" and json.loads(old[1])["status"] == "needs_input":
                self.db.execute("DELETE FROM deliveries WHERE thread_id = ?", thread[:1])
            else:
                old = None
        return old

    def alerts(self):
        """Return (event id, bot, payload, request id) of each waiting sub-thread alert."""
        rows = self.run("SELECT event_id, bot, payload, run_id FROM deliveries JOIN threads USING (thread_id)")
        return [row for row in rows if json.loads(row[2])["parentThreadId"]]

    def due(self):
        return self.run("SELECT event_id, bot, payload, created, attempts, result, min(next_attempt) FROM deliveries "
                        "WHERE next_attempt <= ? GROUP BY bot", time.time())

    # An event can be replaced or dropped while it is being sent. These two then change nothing and return 0.
    def schedule(self, event_id, attempts, next_attempt, result):
        return self.run("UPDATE deliveries SET attempts = ?, next_attempt = ?, result = ? WHERE event_id = ?",
                        attempts, next_attempt, result, event_id)

    def finish(self, event_id):
        return self.run("DELETE FROM deliveries WHERE event_id = ?", event_id)

def open_state(path, log):
    """Open the saved state. Move a damaged file aside and start fresh, because launchd would not try again."""
    try:
        return State(path)
    except sqlite3.DatabaseError as e:
        if type(e) is not sqlite3.DatabaseError:  # a subclass is another problem, such as a full disk
            raise
        problem = " ".join(str(e).split())
    aside = "state-damaged-%s.sqlite" % time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    # The database goes last. A journal that stayed behind could be applied to the new one.
    for suffix in ("-journal", "-wal", "-shm", ""):
        old = path.with_name(path.name + suffix)
        if old.exists():
            os.chmod(old, 0o600)
            os.replace(old, path.with_name(aside + suffix))
    log("saved state was damaged (%s) and moved to %s. Starting fresh: notifications that were waiting are lost" % (
        problem, aside))
    return State(path)

def about(bot, payload):
    return "thread=%s status=%s bot=%s" % (payload["threadId"], payload["status"], bot)

class Watcher:
    def __init__(self, config, config_file):
        self.config = config
        self.config_file = config_file
        self.config_stamp = None
        self.interval = float(config.get("pollSeconds", 2))
        self.retry = float(config.get("retrySeconds", 5))
        self.question_grace = float(config.get("questionGraceSeconds", 180))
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
        self.projects = {}  # project id -> whether this process has read its threads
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
                self.projects[project] = False
                self.log("discovered project=%s title=%r" % (project, title))
        for project in (self.state.projects() | set(self.projects)) - set(discovered):
            self.state.forget(project)
            self.projects.pop(project, None)
            self.errors.pop("project=" + project, None)
            self.log("project no longer present project=" + project)

    def poll(self, project, info, started_read):
        self.process(project, info, self.list_threads(project), started_read)

    def process(self, project, info, threads, started_read):
        if project not in self.projects:
            return
        # Older T3 versions list delegated sub-threads too.
        threads = [t for t in threads if t.get("relationshipToParent") != "subagent"]
        baseline = self.state.baseline(project)
        if baseline is None:
            self.state.begin(project, iso(started_read),
                             [(t["threadId"], project, state_of(t), t.get("latestRunId")) for t in threads])
        if not self.projects[project]:
            self.projects[project] = True
            self.log("baseline project=%s threads=%d (%s)" % (
                project, len(threads), "continuing from saved state" if baseline else "no notifications"))
        if baseline is None:
            return
        changed = [t for t in threads
                   if (self.state.thread(t["threadId"]) or ())[:2] != (state_of(t), t.get("latestRunId"))]
        if not changed:
            return
        # If this raises, the threads stay unseen and the next poll tries again.
        target = route(self.routes, *info)
        failed = None
        for t in changed:
            try:
                self.process_thread(t, project, baseline, info[0], target)
            except Exception as e:
                failed = e
        if failed:
            raise failed

    def process_thread(self, t, project, baseline, project_title, target):
        tid, status, run = t["threadId"], state_of(t), t.get("latestRunId")
        prev_status, prev_run, ended = self.state.thread(tid) or (None, None, None)
        fire = False
        if prev_status is None:
            created = parse_time(t.get("createdAt"))
            is_new = created is not None and created >= baseline
            fire = is_new and (status == "needs_input" or status in ENDED)
        elif status == "needs_input":
            fire = True
        elif status in ENDED:
            fire = prev_status in ACTIVE or prev_status == "needs_input" or prev_run != run
        if fire and status in ENDED:
            fire = ended != "%s %s" % (run, status)
            ended = "%s %s" % (run, status)
        thread = (tid, project, status, run, ended)
        if fire:
            self.report(thread, t.get("title"), t.get("updatedAt"), project_title, target,
                        "prev=%s t3UpdatedAt=%s" % (prev_status, t.get("updatedAt")))
        else:
            self.log_dropped(self.state.record(thread), "no longer waiting for input")

    def report(self, thread, title, event_time, project_title, target, detail, parent=(None, None)):
        tid, _, status, _, _ = thread
        bot, repo, reason = target
        when = parse_time(event_time)
        if when and time.time() - when.timestamp() > DAY:
            bot, reason = None, "older than 24 hours"
        title = (title or "")[:200]
        event = {"eventId": uuid.uuid4().hex, "threadId": tid, "title": title, "status": status, "eventTime": event_time,
                 "machine": self.machine, "project": project_title, "repo": repo,
                 "parentThreadId": parent[0], "parentTitle": parent[1] and parent[1][:200]}
        replaced = self.state.record(thread, bot, event if bot else None)
        self.log("detected thread=%s status=%s %s title=%r" % (tid, status, detail, title))
        self.log_dropped(replaced, "replaced by a newer event")
        where = "project=%r repo=%s" % (project_title, repo or "none")
        if bot is None:
            self.log("skipped thread=%s status=%s %s: %s" % (tid, status, where, reason))
            return
        self.log("routed thread=%s status=%s %s bot=%s (%s)" % (tid, status, where, bot, reason))

    def log_dropped(self, dropped, reason):
        if dropped:
            self.log("dropped %s: %s" % (about(dropped[0], json.loads(dropped[1])), reason))

    def poll_subthreads(self):
        """Report delegated sub-threads that wait for the owner. Neither they nor their parents show it in T3's list."""
        try:
            requests = read_requests(self.t3_home)
        except sqlite3.Error as e:
            self.error("sub-thread alerts", "sub-thread alerts are off: %s" % e)
            return
        self.recovered("sub-thread alerts")
        pending = {r.id for r in requests}
        for event_id, bot, payload, request in self.state.alerts():
            if request not in pending and self.state.finish(event_id):
                self.log_dropped((bot, payload), "no longer waiting for input")
        info = self.info
        now = datetime.now(timezone.utc)
        chosen, old = {}, {}
        for r in requests:
            baseline, created = self.state.baseline(r.project), parse_time(r.created)
            if not r.live or r.project not in info or baseline is None or created < baseline:
                continue
            age = (now - created).total_seconds()
            # T3 wakes the parent agent to answer a question, so give it time to do that.
            if r.kind in APPROVALS or (r.kind == "user_input" and age >= self.question_grace):
                (old if age > DAY else chosen).setdefault(r.thread, r)
        failed = None
        for r in {**old, **chosen}.values():
            status, run, ended = self.state.thread(r.thread) or (None, None, None)
            if (status, run) == ("needs_input", r.id):
                continue
            try:
                self.report((r.thread, r.project, "needs_input", r.id, ended), r.title, r.created, info[r.project][0],
                            route(self.routes, *info[r.project]), "parent=%s kind=%s" % (r.parent, r.kind),
                            (r.parent, r.parent_title))
            except Exception as e:
                failed = e
        if failed:
            raise failed

    def deliver(self, event_id, name, payload, created, attempts, last):
        payload = json.loads(payload)
        event = about(name, payload)
        # Look the bot up now, so its current key only goes to its current URL.
        bot = self.routes[0].get(name)
        if bot is None:
            if self.state.finish(event_id):
                self.log("post %s -> skipped (bot was removed)" % event)
            return
        if time.time() >= created + DAY:
            if self.state.finish(event_id):
                self.log("gave up %s after 24 hours, last result: %s" % (event, last or "not tried"))
            return
        delay = min(self.retry * 2 ** min(attempts, 20), 300)
        # Saved before sending, so an event whose result cannot be saved waits too, instead of going out in a loop.
        if not self.state.schedule(event_id, attempts + 1, time.time() + delay, last):
            return
        try:
            accepted, result, took = self.post(bot, payload)
        except Exception as e:
            accepted, result, took = False, "error " + type(e).__name__, ""
        if accepted:
            self.state.finish(event_id)
            self.log("post %s -> %s%s" % (event, result, took))
        elif self.state.schedule(event_id, attempts + 1, min(time.time() + delay, created + DAY), result) and result != last:
            self.log("post %s -> %s%s, will retry" % (event, result, took))

    def post(self, bot, payload):
        """Return (whether the webhook accepted it, the result, how long it took)."""
        try:
            secret = bot["secretFile"].read_text().strip()
        except FileNotFoundError:
            return False, "skipped (no secret file yet)", ""
        if not secret:
            return False, "skipped (secret file is empty)", ""
        mode = bot["secretFile"].stat().st_mode & 0o777
        if mode & 0o077:
            return False, "skipped (secret file must be chmod 600)", ""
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
            return False, "error " + kind, " after %.2fs" % (time.monotonic() - t0)
        return 200 <= code < 300, "HTTP %s" % code, " in %.2fs" % (time.monotonic() - t0)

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
        try:
            self.state = open_state(lock_dir / "state.sqlite", self.log)
        except Exception as e:
            self.log("watcher not started, state error: %s: %s" % (type(e).__name__, e))
            sys.exit(0)
        (lock_dir / "watch.pid").write_text(str(os.getpid()) + "\n")
        self.log("watcher started pid %d, all projects, poll every %.1fs" % (os.getpid(), self.interval))
        pool = ThreadPoolExecutor(max_workers=8)
        jobs = {}  # future -> (key, what failed if it raises)
        busy = set()
        due = {}
        def start(pool, key, problem, fn, *args):
            busy.add(key)
            jobs[pool.submit(fn, *args)] = key, problem
        def poll(key, fn, *args):
            if key not in busy and now >= due.get(key, 0):
                due[key] = now + self.interval
                start(pool, key, "poll error", fn, *args)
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
                    self.info = {}  # stop polling, but keep the saved state for when T3 can be read again
                    self.error("discovery", str(e))
                except Exception as e:
                    self.error("discovery", "discovery error: %s: %s" % (type(e).__name__, e))
                next_discovery = now + self.interval
            for project, info in self.info.items():
                poll("project=" + project, self.poll, project, info, datetime.now(timezone.utc))
            poll("sub-threads", self.poll_subthreads)
            try:
                for event_id, bot, *rest, _ in self.state.due():
                    if "bot=" + bot not in busy:
                        queue = self.queues.setdefault(bot, ThreadPoolExecutor(max_workers=1))
                        start(queue, "bot=" + bot, "send error", self.deliver, event_id, bot, *rest)
                self.recovered("state")
            except Exception as e:
                self.error("state", "state error: %s: %s" % (type(e).__name__, e))
            if jobs:
                done, _ = wait(list(jobs), timeout=0.2, return_when=FIRST_COMPLETED)
            else:
                time.sleep(0.2)
                done = []
            for future in done:
                key, problem = jobs.pop(future)
                busy.discard(key)
                try:
                    future.result()
                    self.recovered(key)
                except Exception as e:
                    self.error(key, "%s %s: %s: %s" % (problem, key, type(e).__name__, e))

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
