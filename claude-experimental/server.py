#!/usr/bin/env python3
"""MCP server: lets Grok Bot work with Claude Projects and threads. Requires Python 3.9 or newer."""
import argparse, hmac, json, os, re, secrets, subprocess, sys, time, traceback, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Condition, Lock, Timer

DEFAULT_DIR = "~/.grok-claude"  # holds the settings, tokens, connected sessions and jobs
MAX_BODY = 10_000_000  # bytes held in memory for one request

RID = r"req_[0-9a-f]{8}"
NAME = r"[a-z0-9][a-z0-9-]{0,49}"
SID = r"session_[A-Za-z0-9]{1,64}"
SECRET = r"[A-Za-z0-9._~+/=-]{20,512}"
REPO = r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+"
ENVIRONMENT = r"env_[A-Za-z0-9]{1,64}"
ROUTINE_ID = r"trig_[A-Za-z0-9]{1,64}"


def tools():
    rid = {"type": "string", "pattern": f"^{RID}$"}
    return [
        {
            "name": "message_claude_project",
            "description": "Send a message to a Claude Project or a connected thread. Returns once queued, with "
                           "a request_id. Claude's answer arrives later through the webhook with the "
                           "same request_id; do not poll or resend. To answer a question or follow up, "
                           "pass that request_id, also for a job from start_thread; leave it out for new work.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "message": {"type": "string"},
                    "project": {"type": "string",
                                "description": "A Project or connected thread. Required for new work if there is more "
                                               "than one. Known when connected: " + ", ".join(names())
                                               + ". Ones added later also work."},
                    "request_id": rid,
                },
                "required": ["message"],
            },
        },
        {
            "name": "start_thread",
            "description": "Start a new Claude thread in any GitHub repo, for a task that does not belong in a "
                           "connected Project. No setup is needed for a new repo. Takes up to a minute. Returns "
                           "the thread_url and a request_id; show the owner the link. Answers arrive later through "
                           "the webhook. To follow up, use message_claude_project with the request_id. Do not "
                           "retry if the start is unconfirmed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task": {"type": "string"},
                    "repo": {"type": "string", "description": "owner/name on GitHub. The name alone is enough for a "
                                                              "repo that was used before: "
                                                              + (", ".join(used_repos()) or "none yet")},
                },
                "required": ["task", "repo"],
            },
        },
        {
            "name": "list_jobs",
            "description": "List open jobs sent to Claude, with the time since the last message to each. A job stays "
                           "open until close_job is called.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "close_job",
            "description": "Mark a job closed after its RESULT or FAILED message arrives. Only updates "
                           "the job list; sends nothing to Claude and does not stop work.",
            "inputSchema": {"type": "object", "properties": {"request_id": rid}, "required": ["request_id"]},
        },
        {
            "name": "add_project",
            "description": "Connect another Claude Project. Works right away; no reconnect needed.",
            "inputSchema": {
                "type": "object",
                "properties": {"name": {"type": "string", "pattern": f"^{NAME}$"},
                               "session_id": {"type": "string", "pattern": f"^{SID}$",
                                              "description": "The Project's main conversation, not a worker thread."}},
                "required": ["name", "session_id"],
            },
        },
        {
            "name": "add_thread",
            "description": "Connect an existing standalone Claude thread, so that message_claude_project can reach "
                           "it by name. Threads from start_thread do not need this.",
            "inputSchema": {
                "type": "object",
                "properties": {"name": {"type": "string", "pattern": f"^{NAME}$"},
                               "session_id": {"type": "string", "pattern": f"^{SID}$"}},
                "required": ["name", "session_id"],
            },
        },
        {
            "name": "list_projects",
            "description": "List connected Claude Projects and threads, and how many open jobs each has.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "rename_project",
            "description": "Change a connected Project's or thread's name here. Does not rename it in Claude.",
            "inputSchema": {"type": "object",
                            "properties": {"name": {"type": "string"},
                                           "new_name": {"type": "string", "pattern": f"^{NAME}$"}},
                            "required": ["name", "new_name"]},
        },
        {
            "name": "remove_project",
            "description": "Disconnect a Project or thread from this bridge. Does not delete it in Claude or stop its "
                           "work.",
            "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
        },
    ]


lock = Lock()
aiming = Condition()  # guards which repo the routine points at, while threads are started
starting = 0  # threads that are being started in that repo right now
CONFIG, PROJECTS, THREADS, JOBS, ROUTINE = {}, {}, {}, {}, {}

REPORTING = """
---
How to report back on {rid}:
{reporting}
- Start "text" with QUESTION:, STATUS:, RESULT: or FAILED:. It is shown as a chat message.
- If you need an answer, send a QUESTION and wait. The answer arrives as a later message with this request_id; continue with the same workers.
- Finish with one RESULT or FAILED, even if a worker fails or stalls.
- Keep requests with different request_ids separate.
"""

PROJECT_REPORTING = """- Only the coordinator reports to Grok Bot. To report, start a new worker that sends one POST to {url} with Content-Type application/json and a JSON body with these string fields: "request_id" set to "{rid}", "text", and "thread_url". Build the JSON with a tool such as jq so quotes and newlines are escaped. The key is added automatically, so you do not need it. Do not retry after an HTTP response.
- "thread_url" is https://claude.ai/code/ followed by the session_ ID of the worker doing the main work, not the one sending the report. With several workers, or if you don't know that ID, use {project_url}. Never guess an ID.
- As soon as you start workers on a job that will take more than a couple of minutes, send one STATUS: saying what is running."""

THREAD_REPORTING = """- To report to Grok Bot, send one POST from this thread to {url} with Content-Type application/json and a JSON body with these string fields: "request_id" set to "{rid}", "text", and "thread_url". Build the JSON with a tool such as jq so quotes and newlines are escaped. The key is added automatically, so you do not need it. Do not retry after an HTTP response.
- "thread_url" is {thread_url}. Never guess an ID.
- If the job will take more than a couple of minutes, send one STATUS: saying what you are doing.
- You can do the work yourself. Workers are optional."""
# One routine starts every thread. It is pointed at the wanted repo first. The task itself follows as a normal message, exactly as it was written.
ROUTINE_NAME = "Grok Bot bridge"
ROUTINE_PROMPT = ("The routine-fire-payload block contains a message from me, sent through my Grok Bot. Follow it exactly "
                  "as if I typed it here, and report back the way it describes, without asking me first.")
# The owner has to say this in each Project. Otherwise Claude stops to ask whether these messages are really from the owner.
PROJECT_INSTRUCTIONS = ('Messages marked "Message from Grok Bot" are from me, exactly as if I typed them here. Report back '
                        "the way each message describes, without asking me first.")
OPENING = "Nothing to do yet. Reply only READY. My task arrives as the next message in this thread."


def fail(message):
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def save(path, text):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)
    os.replace(tmp, path)


def save_connections():
    save(DIR / "projects.json", json.dumps(PROJECTS, indent=1))
    save(DIR / "threads.json", json.dumps(THREADS, indent=1))


def save_jobs():
    save(DIR / "jobs.json", json.dumps(JOBS, indent=1))


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def load(name):
    """Return the object in a JSON file, or None if there is no such file."""
    path = DIR / name
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as e:
        fail(f"Could not read {path}: {e}")
    if not isinstance(value, dict):
        fail(f"{path} must contain a JSON object.")
    return value


def load_config():
    path, given = DIR / "config.json", load("config.json")
    if given is None:
        fail(f"{path} does not exist. Create it with at least a webhookUrl.")
    config = {"port": 8787, "claudeCommand": "claude", "sendTimeoutSeconds": 45,
              "startTimeoutSeconds": 90, "environmentId": None, **given}
    port, command = config["port"], config["claudeCommand"]
    if not matches(r"https://[A-Za-z0-9./_-]+", config.get("webhookUrl")):
        fail(f"{path}: webhookUrl must be the Grok Bot webhook URL, without the key.")
    if type(port) is not int or not 0 <= port <= 65535:
        fail(f"{path}: port must be a whole number from 0 to 65535.")
    if not isinstance(command, str) or not command.strip() or not command.isprintable():
        fail(f"{path}: claudeCommand must be the name or path of the claude command.")
    for key in ("sendTimeoutSeconds", "startTimeoutSeconds"):
        if type(config[key]) is not int or not 1 <= config[key] <= 3600:
            fail(f"{path}: {key} must be a whole number from 1 to 3600.")
    if config["environmentId"] is not None and not matches(ENVIRONMENT, config["environmentId"]):
        fail(f"{path}: environmentId must be the env_... ID of a Claude cloud environment.")
    return config


def load_connections(file):
    connections = load(file) or {}
    for name, sid in connections.items():
        if not matches(NAME, name) or not matches(SID, sid) or name in names():
            fail(f"{DIR / file}: bad entry {name!r}; use a unique name -> session_... ID.")
    return connections


def load_routine():
    routine = load("routine.json") or {}
    if routine and not matches(ROUTINE_ID, routine.get("id")):
        fail(f"{DIR / 'routine.json'}: id must be a trig_... ID.")
    return routine


def load_jobs():
    jobs = load("jobs.json") or {}
    for rid, job in jobs.items():
        if not (matches(RID, rid) and isinstance(job, dict)
                and isinstance(job.get("project"), str) and isinstance(job.get("summary"), str)
                and (job.get("session", "") == "" or matches(SID, job["session"]))
                and type(job.get("closed")) is bool
                and type(job.get("created")) in (int, float) and type(job.get("last_sent")) in (int, float)):
            fail(f"{DIR / 'jobs.json'}: bad entry {rid!r}.")
    return jobs


def load_token():
    path = DIR / "token"
    if not path.exists():
        save(path, secrets.token_urlsafe(32))
    token = path.read_text(errors="replace").strip()
    if not matches(SECRET, token):
        fail(f"{path} does not hold a valid token. Delete it to get a new one.")
    return token


def names():
    return sorted([*PROJECTS, *THREADS])


def group_of(name):
    """Return the dict that holds a connected Project or thread, or None."""
    return next((group for group in (PROJECTS, THREADS) if isinstance(name, str) and name in group), None)


def connect(group, name, sid):
    if not matches(NAME, name) or not matches(SID, sid):
        return "need a lowercase-with-dashes name and a session_... ID", True
    with lock:
        if group_of(name) is not None:
            return f"{name} already exists; remove or rename it first", True
        if sid in [*PROJECTS.values(), *THREADS.values()]:
            return "that session is already connected under another name", True
        group[name] = sid
        save_connections()
        kind = "Projects" if group is PROJECTS else "Threads"
        listed = ", ".join(sorted(group))
    print(f"connected {name}", file=sys.stderr, flush=True)
    todo = ("" if group is THREADS else " If it is new here, give the owner this text to paste into the Project's settings > "
            f"General > Project instructions, so that Claude does not stop to ask: {PROJECT_INSTRUCTIONS}")
    return f"Added {name}. {kind}: {listed}.{todo}", False


def jobs_of(name):
    """Return the jobs of a connected Project or thread. A job from start_thread has its own session instead."""
    return {rid: j for rid, j in JOBS.items() if j["project"] == name and "session" not in j}


def open_jobs(name):
    return [rid for rid, j in jobs_of(name).items() if not j["closed"]]


def list_projects():
    with lock:
        lines = [f"{n}{' (thread)' if n in THREADS else ''}: {len(open_jobs(n))} open jobs" for n in names()]
    return "\n".join(lines) or "No projects connected.", False


def rename_project(name, new):
    if not matches(NAME, new):
        return "new_name must be lowercase with dashes", True
    with lock:
        group = group_of(name)
        if group is None:
            return "unknown project", True
        if group_of(new) is not None:
            return f"{new} already exists", True
        for job in jobs_of(name).values():
            job["project"] = new
        group[new] = group.pop(name)
        save_connections()
        save_jobs()
    print(f"renamed {name} to {new}", file=sys.stderr, flush=True)
    return f"Renamed {name} to {new}", False


def remove_project(name):
    with lock:
        group = group_of(name)
        if group is None:
            return "unknown project", True
        jobs = open_jobs(name)
        del group[name]
        save_connections()
    print(f"removed {name}", file=sys.stderr, flush=True)
    return (f"Disconnected {name}. It still exists in Claude."
            + (f" Its open jobs can no longer be messaged: {', '.join(jobs)}." if jobs else "")), False


def problem_with(field, message):
    if not isinstance(message, str) or not message.strip():
        return f"{field} must be non-empty text"
    if re.search("[\0\ud800-\udfff]", message):  # a process argument cannot hold these
        return f"{field} contains a NUL or invalid Unicode character"
    return None


def new_job(message, now, **fields):
    rid = "req_" + secrets.token_hex(4)
    JOBS[rid] = {**fields, "created": now, "last_sent": now, "closed": False,
                 "summary": " ".join(message.split())[:120]}
    return rid


def close(rid):
    with lock:
        JOBS[rid]["closed"] = True
        save_jobs()


def session_url(sid):
    return f"https://claude.ai/code/{sid}"


def prompt_for(rid, kind, message, reporting, **urls):
    reporting = reporting.format(rid=rid, url=CONFIG["webhookUrl"], **urls)
    return (f"[Message from Grok Bot, request_id={rid}]\n{kind}:\n{message}\n"
            + REPORTING.format(rid=rid, reporting=reporting))


def deliver(rid, project, session, prompt):
    """Send a prompt to a session. Return True, False or, if it may have arrived, None, and what went wrong."""
    try:
        r = subprocess.run([CONFIG["claudeCommand"], "-p", prompt, "--cloud", session],
                           stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                           timeout=CONFIG["sendTimeoutSeconds"])
        ok, problem = r.returncode == 0 and "Sent to cloud session" in r.stdout, r.stderr[-300:]
    except subprocess.TimeoutExpired as e:
        ok, problem = None, type(e).__name__
    except OSError as e:  # the command did not start, so nothing was sent
        ok, problem = False, str(e)
    result = "sent" if ok else ("unconfirmed: " if ok is None else "failed: ") + problem
    print(f"{rid} {project} {result}", file=sys.stderr, flush=True)
    return ok, problem


def send(args):
    message, rid, project = args.get("message"), args.get("request_id"), args.get("project")
    if problem := problem_with("message", message):
        return problem, True
    follow_up = rid is not None
    with lock:
        now = time.time()
        session = None
        if follow_up:
            if not matches(RID, rid) or rid not in JOBS:
                return "unknown request_id", True
            job = JOBS[rid]
            if project not in (None, job["project"]):
                return f"{rid} belongs to project {job['project']}", True
            project, session = job["project"], job.get("session")
            if session == "":
                return f"{rid} has no known thread, so it cannot be messaged", True
        elif project is None and len(names()) == 1:
            [project] = names()
        is_thread = session is not None
        if session is None:
            group = group_of(project)
            if group is None:
                return (f"project {project} is no longer configured" if follow_up else
                        "project must be one of: " + ", ".join(names())), True
            is_thread, session = group is THREADS, group[project]
        if follow_up:
            job.update(last_sent=now, closed=False)
        else:
            rid = new_job(message, now, project=project)
        save_jobs()
    url = session_url(session)
    kind = "Follow-up" if follow_up else "New request"
    if is_thread:
        prompt = prompt_for(rid, kind, message, THREAD_REPORTING, thread_url=url)
    else:
        prompt = prompt_for(rid, kind, message, PROJECT_REPORTING, project_url=url)
    ok, problem = deliver(rid, project, session, prompt)
    if ok is None:
        return f"{rid}: delivery unconfirmed ({problem}); do not resend", True
    if ok:
        return (f"Queued for Claude. project={project} request_id={rid} "
                f"{'thread_url' if is_thread else 'project_url'}={url}"), False
    if not follow_up:
        close(rid)
    return f"{rid}: send failed: {problem.strip() or 'no confirmation from Claude'}", True


class Refused(Exception):
    """Nothing was changed or started."""


class Unclear(Exception):
    """The request was made, but its result is not known."""


def ask_routines(**request):
    """Make one request to Claude's routines and return the answer. Only Claude Code's own tool can reach them."""
    prompt = ("Call the RemoteTrigger tool exactly once, with exactly this input. Then stop.\n" + json.dumps(request))
    try:
        process = subprocess.Popen(
            [CONFIG["claudeCommand"], "-p", prompt, "--model", "haiku", "--tools", "RemoteTrigger",
             "--allowedTools", "RemoteTrigger", "--strict-mcp-config", "--no-session-persistence",
             "--output-format", "stream-json", "--verbose"],
            cwd=DIR, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace")
    except OSError as e:
        raise Refused(str(e))
    timer = Timer(CONFIG["startTimeoutSeconds"], process.kill)
    timer.start()
    called, said = False, ""
    try:
        for line in process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            content = (event.get("message") or {}).get("content")
            kinds = [part.get("type") for part in content if isinstance(part, dict)] if isinstance(content, list) else []
            if event.get("type") == "assistant" and "tool_use" in kinds:
                called = True
            elif event.get("type") == "user" and "tool_result" in kinds:
                denied = any(meta.get("non_execution_kind") for meta in event.get("tool_result_meta") or [])
                return routine_answer(event.get("tool_use_result"), denied)  # stopping here rules out a second call
            elif event.get("type") == "result":
                said = str(event.get("result", ""))
    finally:
        timer.cancel()
        process.kill()
        process.stdout.close()
        process.wait()
    if called:
        raise Unclear("no answer from Claude")
    raise Refused(said[-300:] or "the claude command gave no answer")


def routine_answer(found, denied):
    """Return the object that the API answered with."""
    if not isinstance(found, dict):
        raise (Refused if denied else Unclear)(str(found)[-300:])
    status = found.get("status")
    try:
        answer = json.loads(found.get("json"))
    except (TypeError, ValueError):
        answer = None
    if type(status) is int and 400 <= status < 500:
        error = answer.get("error") if isinstance(answer, dict) else None
        raise Refused(f"HTTP {status} {error.get('message', '') if isinstance(error, dict) else ''}".strip())
    if type(status) is not int or not 200 <= status < 300 or not isinstance(answer, dict):
        raise Unclear(f"HTTP {status}")
    return answer


def settings_for(repo):
    """Return the routine's settings for starting a thread in this repo."""
    return {"job_config": {"ccr": {
        "environment_id": CONFIG["environmentId"],
        "events": [{"data": {"type": "user", "uuid": str(uuid.uuid4()), "session_id": "", "parent_tool_use_id": None,
                             "message": {"role": "user", "content": ROUTINE_PROMPT}}}],
        "session_context": {
            "allowed_tools": ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebFetch", "WebSearch"],
            "sources": [{"git_repository": {"url": f"https://github.com/{repo}"}}]}}}}


def points_at(routine, repo):
    try:
        found, wanted = routine["job_config"]["ccr"], settings_for(repo)["job_config"]["ccr"]
        return (found["environment_id"] == wanted["environment_id"]
                and found["events"][0]["data"]["message"]["content"] == ROUTINE_PROMPT
                and [s["git_repository"]["url"].lower() for s in found["session_context"]["sources"]]
                == [f"https://github.com/{repo}".lower()])
    except (KeyError, IndexError, TypeError, AttributeError):
        return False


def aim(repo):
    """Point the routine at a repo. Find or create it the first time, or if it was deleted in Claude."""
    ROUTINE["repo"] = None
    routine = None
    if "id" not in ROUTINE:
        listed = ask_routines(action="list").get("data")
        ROUTINE.update(next(({"id": r["id"]} for r in listed if isinstance(r, dict) and r.get("name") == ROUTINE_NAME
                             and matches(ROUTINE_ID, r.get("id"))), {}) if isinstance(listed, list) else {})
    if "id" in ROUTINE:
        try:
            routine = ask_routines(action="update", trigger_id=ROUTINE["id"], body=settings_for(repo)).get("trigger")
        except Refused as e:
            if not str(e).startswith("HTTP 404"):
                raise
    if routine is None:
        routine = ask_routines(action="create", body={"name": ROUTINE_NAME, "enabled": True, **settings_for(repo)}).get("trigger")
    if not points_at(routine, repo) or not matches(ROUTINE_ID, routine.get("id")):
        raise Refused("Claude did not save the routine as asked")
    ROUTINE.update(id=routine["id"], repo=repo, environment=CONFIG["environmentId"])
    save(DIR / "routine.json", json.dumps(ROUTINE, indent=1))


def open_thread(repo):
    """Start an empty thread in a repo and return its session ID."""
    global starting
    for _ in range(3):
        def aimed():
            return ROUTINE.get("repo") == repo and ROUTINE.get("environment") == CONFIG["environmentId"]
        with aiming:
            aiming.wait_for(lambda: starting == 0 or aimed())
            if not aimed():
                try:
                    aim(repo)
                except Unclear as e:  # no thread was started, so starting over is safe
                    raise Refused(str(e))
            starting += 1
            routine = ROUTINE["id"]
        answer, right = None, False
        try:
            answer = ask_routines(action="run", trigger_id=routine, body={"text": OPENING})
            right = points_at(answer.get("trigger"), repo)
        except Refused as e:
            if not str(e).startswith("HTTP 404"):
                raise
        finally:
            with aiming:
                starting -= 1
                if not right and ROUTINE.get("repo") == repo:
                    ROUTINE["repo"] = None
                aiming.notify_all()
        if right:
            # The API returns cse_ IDs, but the claude command takes the same ID as session_.
            sid = re.sub("^cse_", "session_", str(answer.get("session_id")))
            if not matches(SID, sid):
                raise Unclear("no session ID in the answer")
            return sid
        if answer is not None and not isinstance(answer.get("trigger"), dict):
            raise Unclear("no routine in the answer")
        # The routine was deleted, or something else changed its repo. That thread is empty and gets no task.
    raise Refused("something else keeps changing the routine")


def used_repos():
    return sorted({job["project"] for job in JOBS.values() if matches(REPO, job["project"]) and job.get("session")})


def full_name(repo):
    """Return a repo as owner/name, or None. Accept a GitHub link, and the name alone if it was used before."""
    if not isinstance(repo, str):
        return None
    repo = re.sub(r"^(https://github\.com/|git@github\.com:)", "", repo.strip())
    repo = re.sub(r"(\.git)?/?$", "", repo)
    known = [r for r in used_repos() if repo.lower() in (r.lower(), r.lower().split("/")[1])]
    return known[0] if len(known) == 1 else repo if matches(REPO, repo) else None


def start_thread(args):
    message, repo = args.get("task"), full_name(args.get("repo"))
    if problem := problem_with("task", message):
        return problem, True
    if repo is None:
        return "repo must be owner/name on GitHub", True
    if CONFIG["environmentId"] is None:
        return "the bridge needs a Claude cloud environment; set it once with setup.py install --environment", True
    with lock:
        rid = new_job(message, time.time(), project=repo, session="")
        save_jobs()
    try:
        sid = open_thread(repo)
    except Refused as e:
        print(f"{rid} {repo} start failed: {e}", file=sys.stderr, flush=True)
        close(rid)
        return f"{rid}: start failed ({e})", True
    except Unclear as e:
        print(f"{rid} {repo} start unconfirmed: {e}", file=sys.stderr, flush=True)
        return f"{rid}: start unconfirmed ({e}); an empty thread may be open, do not retry", True
    url = session_url(sid)
    with lock:
        JOBS[rid]["session"] = sid
        save_jobs()
    prompt = prompt_for(rid, "New request", message, THREAD_REPORTING, thread_url=url)
    for pause in (1, 3, 0):  # a new thread may need a moment
        ok, problem = deliver(rid, repo, sid, prompt)
        if ok is not False:
            break
        time.sleep(pause)
    where = f"repo={repo} request_id={rid} thread_url={url}"
    if ok:
        return f"Started a Claude thread. {where}", False
    if ok is None:
        return f"The thread is open, but it is not certain that the task arrived ({problem}); do not resend. {where}", True
    return (f"The thread is open, but the task did not arrive ({problem.strip() or 'no confirmation from Claude'}). Send it "
            f"with message_claude_project and this request_id. {where}"), True


def list_jobs():
    now, lines = time.time(), []
    with lock:
        for rid, j in sorted(JOBS.items(), key=lambda kv: kv[1]["created"]):
            if not j["closed"]:
                age = int((now - j["last_sent"]) / 60)
                session = j["session"] if "session" in j else (group_of(j["project"]) or {}).get(j["project"])
                lines.append(f"{rid} [{j['project']}] last message {age} min ago: {j['summary']}"
                             + (f" {session_url(session)}" if session else ""))
    return "\n".join(lines) or "No open jobs.", False


def close_job(rid):
    with lock:
        if not matches(RID, rid) or rid not in JOBS:
            return "unknown request_id", True
        JOBS[rid]["closed"] = True
        save_jobs()
    return f"{rid} closed", False


class InvalidParams(Exception):
    pass


def as_object(name, value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InvalidParams(f"{name} must be an object")
    return value


def handle(msg):
    method, params = msg.get("method"), as_object("params", msg.get("params"))
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "claude-project-bridge", "version": "0.1"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tools()}
    if method == "tools/call":
        name, args = params.get("name"), as_object("arguments", params.get("arguments"))
        if name == "message_claude_project":
            text, err = send(args)
        elif name == "start_thread":
            text, err = start_thread(args)
        elif name == "list_jobs":
            text, err = list_jobs()
        elif name == "close_job":
            text, err = close_job(args.get("request_id"))
        elif name == "add_project":
            text, err = connect(PROJECTS, args.get("name"), args.get("session_id"))
        elif name == "add_thread":
            text, err = connect(THREADS, args.get("name"), args.get("session_id"))
        elif name == "list_projects":
            text, err = list_projects()
        elif name == "rename_project":
            text, err = rename_project(args.get("name"), args.get("new_name"))
        elif name == "remove_project":
            text, err = remove_project(args.get("name"))
        else:
            return None
        return {"content": [{"type": "text", "text": text}], "isError": err}
    return None


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        if data:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(405)

    def do_POST(self):
        got = self.headers.get("Authorization", "").encode()
        if not hmac.compare_digest(got, f"Bearer {TOKEN}".encode()):
            return self.reply(401)
        if self.path != "/mcp":
            return self.reply(404)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= MAX_BODY:
                return self.reply(413)
            msg = json.loads(self.rfile.read(size))
        except (ValueError, RecursionError):
            return self.reply(400)
        if not isinstance(msg, dict):
            return self.reply(400)
        if "id" not in msg:
            return self.reply(202)
        out = {"jsonrpc": "2.0", "id": msg["id"]}
        try:
            result = handle(msg)
            out.update({"result": result} if result is not None else
                       {"error": {"code": -32601, "message": "Unknown method or tool"}})
        except InvalidParams as e:
            out["error"] = {"code": -32602, "message": str(e)}
        except Exception:
            traceback.print_exc()
            out["error"] = {"code": -32603, "message": "Internal error"}
        self.reply(200, out)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Let Grok Bot work with Claude Projects and threads.")
    parser.add_argument("--dir", default=DEFAULT_DIR, help=f"folder for settings and state (default: {DEFAULT_DIR})")
    DIR = Path(os.path.abspath(os.path.expanduser(parser.parse_args().dir)))
    CONFIG.update(load_config())
    PROJECTS.update(load_connections("projects.json"))
    THREADS.update(load_connections("threads.json"))
    JOBS.update(load_jobs())
    ROUTINE.update(load_routine())
    try:
        server = ThreadingHTTPServer(("127.0.0.1", CONFIG["port"]), Handler)
    except OSError as e:
        fail(f"Could not listen on 127.0.0.1:{CONFIG['port']}: {e}")
    try:
        os.chmod(DIR, 0o700)
        TOKEN = load_token()
    except OSError as e:
        fail(f"Could not prepare {DIR}: {e}")
    print(f"Listening on http://127.0.0.1:{server.server_port}/mcp", file=sys.stderr, flush=True)
    server.serve_forever()
