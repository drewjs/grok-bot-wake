#!/usr/bin/env python3
"""Install and manage grok-bot-wake for T3 Code. Requires Python 3.9 or newer."""
import sys
if sys.version_info < (3, 9):
    sys.exit("Error: Python 3.9 or newer is required.")
try:
    import sqlite3
except ImportError:
    sys.exit("Error: this Python installation does not include sqlite3.")

import os, re, json, subprocess, time, signal, shutil, socket, ssl
import hashlib, plistlib, getpass, argparse, shlex, warnings
import urllib.request, urllib.error
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlparse

if sys.platform not in ("darwin", "linux"):
    sys.exit("Error: this tool supports macOS.")

sys.dont_write_bytecode = True  # keep __pycache__ out of the installation folder
try:
    import watch
except ImportError:
    sys.exit("Error: setup.py and watch.py must be in the same folder. Nothing was changed.")

SOURCE = Path(__file__).resolve().parent

MAC = sys.platform == "darwin"

parser = argparse.ArgumentParser(
    prog="grok-bot-wake",
    description="Install or manage grok-bot-wake for T3 Code. With no command, install or upgrade.")
parser.add_argument("--version", action="version", version="grok-bot-wake " + watch.VERSION)
parser.add_argument("action", nargs="?", default="install",
    choices=["install", "check", "bots", "add-bot", "update-bot", "remove-bot", "set-fallback", "clear-fallback",
             "routes", "set-key", "test", "status", "stop", "start", "autostart", "uninstall", "plist"])
parser.add_argument("bot", nargs="?", metavar="name", help="bot name, or on, off or status for autostart")
default_install = str(SOURCE) if (SOURCE / "installed.json").exists() else "~/.grok-bot-wake"
parser.add_argument("--dir", default=default_install, help="installation folder (default: ~/.grok-bot-wake)")
parser.add_argument("--t3", help="path to the T3 Code command")
parser.add_argument("--t3-home", help="T3 Code data folder (default: ~/.t3)")
parser.add_argument("--label", help="the bot's name as the Grok Bot app shows it, used only in messages from this tool")
parser.add_argument("--webhook", help="URL of the bot's own webhook-triggered Grok Bot routine")
parser.add_argument("--repo", action="append", default=[], help="repo this bot owns, as owner/name (repeatable)")
parser.add_argument("--project", action="append", default=[],
                    help="T3 project name this bot owns, for a project with no git remote (repeatable)")
parser.add_argument("--remove-repo", action="append", default=[], help="with update-bot: repo to take away (repeatable)")
parser.add_argument("--remove-project", action="append", default=[],
                    help="with update-bot: project name to take away (repeatable)")
parser.add_argument("--machine", help="machine name included in notifications (default: hostname)")
parser.add_argument("--non-interactive", action="store_true", help="never prompt; configure the key separately with set-key")
login = parser.add_mutually_exclusive_group()
login.add_argument("--autostart", dest="autostart", action="store_true", help="start at login on macOS")
login.add_argument("--no-autostart", dest="autostart", action="store_false", help="do not start at login")
parser.set_defaults(autostart=None)
removal = parser.add_mutually_exclusive_group()
removal.add_argument("--delete-key", action="store_true", help="also delete the saved key during uninstall")
removal.add_argument("--keep-key", action="store_true", help="keep the saved key during uninstall")
args = parser.parse_intermixed_args(sys.argv[1:])  # Python 3.9 needs this for "add-bot --dir X name"
# Refuse options that the chosen command would otherwise ignore.
if args.bot and args.action not in ("install", "add-bot", "update-bot", "remove-bot", "set-fallback", "set-key", "test",
                                     "autostart"):
    parser.error("%s does not take a bot name" % args.action)
if not args.bot and args.action in ("add-bot", "update-bot", "remove-bot", "set-fallback"):
    parser.error("%s needs a bot name" % args.action)
if (args.webhook or args.repo or args.project) and args.action not in ("install", "add-bot", "update-bot"):
    parser.error("%s does not take --webhook, --repo or --project" % args.action)
if args.label is not None and args.action not in ("install", "add-bot", "update-bot"):
    parser.error("%s does not take --label" % args.action)
if (args.remove_repo or args.remove_project) and args.action != "update-bot":
    parser.error("%s does not take --remove-repo or --remove-project" % args.action)

def has_terminal():
    try:
        with open("/dev/tty", "r"):
            return True
    except OSError:
        return False

INTERACTIVE = not args.non_interactive and sys.stdin.isatty() and has_terminal()

def expand(p):
    return Path(os.path.abspath(os.path.expanduser(str(p))))

DIR = expand(args.dir)
# Use the canonical path so process checks match on macOS, where /tmp is a symlink.
DIR = DIR.resolve()
WATCH = DIR / "watch.py"
CONFIG = DIR / "config.json"
MANIFEST = DIR / "installed.json"
STATE = DIR / "state.sqlite"
DEFAULT_DIR = (Path.home() / ".grok-bot-wake").resolve()
OLD_DIR = (Path.home() / ".t3-wake").resolve()  # the default folder before the tool was renamed
AGENTS = Path.home() / "Library" / "LaunchAgents"
LABEL = "com.grok-bot-wake.watcher." + hashlib.sha256(str(DIR).encode()).hexdigest()[:12]
PLIST = AGENTS / (LABEL + ".plist")
JOB = DIR / PLIST.name  # used while start at login is off; macOS does not look here at login
DOMAIN = "gui/%d" % os.getuid()

def fail(message):
    print("Error: " + message, file=sys.stderr)
    sys.exit(1)

def load(path, default=None):
    if not path.exists():
        return default
    try:
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError("expected an object")
        return value
    except (OSError, ValueError) as e:
        fail("Could not read %s: %s" % (path, e))

def save(path, data):
    data = data if isinstance(data, bytes) else data.encode()
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(data)
    os.replace(str(tmp), str(path))

def save_json(path, value):
    save(path, json.dumps(value, indent=2) + "\n")

def terminal():
    try:
        return open("/dev/tty", "r"), open("/dev/tty", "w")
    except OSError:
        fail("This step needs an interactive terminal. Run the installer in Terminal.")

def ask(question, default=""):
    r, w = terminal()
    with r, w:
        w.write(question + (" [%s]" % default if default else "") + " ")
        w.flush()
        answer = r.readline()
    if answer == "":
        fail("Input ended.")
    return answer.strip() or default

def yes(question, default=False):
    while True:
        answer = ask(question + (" [Y/n]" if default else " [y/N]")).lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer y or n.")

def valid_key(key):
    return bool(re.fullmatch(r"[A-Za-z0-9._~+/=-]{20,512}", key))

def titled(name, bot):
    return '%s "%s"' % (name, bot["label"]) if bot.get("label") else name

def key_prompt(name, bot):
    if bot.get("label"):
        print('Paste the Webhook key from the t3-wake routine of your Grok Bot "%s" (%s here).' % (bot["label"], name))
    else:
        print("Paste the Webhook key from the t3-wake routine of the Grok Bot that matches %s." % name)
        print("%s is only this tool's short name for it. The Grok Bot app may show another name." % name)
    for attempt in range(3):
        r, w = terminal()
        with r, w:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                try:
                    key = getpass.getpass("Paste the webhook key (typing is hidden): ", stream=w).strip()
                except (getpass.GetPassWarning, EOFError):
                    fail("Could not read a hidden key from the terminal.")
        if valid_key(key):
            return key
        print("That doesn't look like a webhook key. Paste only the key, without spaces, quotes, or a URL.")
    fail("No valid key was entered. Nothing was changed.")

def quiet(cmd, timeout=20):
    try:
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None

def processes(folder=DIR):
    out = subprocess.check_output(["ps", "-ax", "-o", "pid=,stat=,command="], universal_newlines=True)
    found = []
    pattern = re.compile(r"(?:^|\s)" + re.escape(str(folder / "watch.py")) + r"(?:\s|$)")
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit():
            pid = int(parts[0])
            if pid != os.getpid() and not parts[1].startswith("Z") and "python" in parts[2].lower() and pattern.search(parts[2]):
                found.append(pid)
    return found

def login_items(folder=DIR):
    """Return the (label, file) of each login item for a folder, including one from before the rename."""
    digest = hashlib.sha256(str(folder).encode()).hexdigest()[:12]
    old_name = "com.t3-wake.watcher" + ("" if folder == OLD_DIR else "." + digest)
    files = [AGENTS / (name + ".plist") for name in ("com.grok-bot-wake.watcher." + digest, old_name)]
    return [(plistlib.loads(p.read_bytes())["Label"], p) for p in files if MAC and p.exists()]

def launch_loaded(label):
    r = quiet(["launchctl", "print", DOMAIN + "/" + label])
    return r is not None and r.returncode == 0

def set_login_item(on, config):
    """Create or remove the login item. The watcher must be stopped."""
    if on:
        AGENTS.mkdir(parents=True, exist_ok=True)
        save(PLIST, make_plist(config))
    for _, p in login_items():
        if not on or p != PLIST:
            p.unlink()

def stop():
    labels = {LABEL, *(label for label, _ in login_items())}
    for label in labels:
        if launch_loaded(label):
            quiet(["launchctl", "bootout", DOMAIN + "/" + label])
    for pid in processes():
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    for _ in range(50):
        if not processes() and not any(map(launch_loaded, labels)):
            if JOB.exists():
                JOB.unlink()
            return
        time.sleep(0.1)
    fail("The previous watcher did not stop. Check it with: " + command("status"))

def python_path():
    """Return the Python that runs the watcher. A virtual environment can be deleted with its project, so skip it."""
    if sys.prefix != sys.base_prefix:
        base = os.path.join(sys.base_prefix, "bin", "python%d.%d" % sys.version_info[:2])
        if os.access(base, os.X_OK):
            return base
    return os.path.abspath(sys.executable)

def launcher_path(t3):
    dirs = [str(Path(t3).parent), str(Path(t3).resolve().parent), str(Path(python_path()).parent)]
    node = shutil.which("node")
    if node:
        dirs += [str(Path(node).parent), str(Path(node).resolve().parent)]
    home = Path.home()
    dirs += [str(home / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin",
             "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    dirs += [p for p in os.environ.get("PATH", "").split(os.pathsep) if p.startswith("/")]
    return os.pathsep.join(dict.fromkeys(dirs))

def make_plist(config):
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [config["python"], "-B", str(WATCH), str(CONFIG)],
        "EnvironmentVariables": {
            "PATH": config["path"],
            "T3CODE_HOME": str(expand(config["t3Home"])),
        },
        "WorkingDirectory": str(DIR),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # restart after a crash, but not after a normal stop
        "ThrottleInterval": 10,
        "StandardOutPath": str(DIR / "watch.out"),
        "StandardErrorPath": str(DIR / "watch.out"),
        "Umask": 0o077,
    })

def start():
    config = load(CONFIG)
    if not config or not WATCH.exists():
        fail("The watcher is not installed in %s." % DIR)
    current = processes()
    if len(current) == 1:
        print("Watcher is already running (pid %d)." % current[0])
        return
    stop()
    launched = False
    if MAC:
        # Always let launchd run the watcher. When T3 Code closes an agent's session, it kills the processes
        # that the agent started, even one that has its own session and process group.
        if not login_items():
            save(JOB, make_plist(config))
        label, path = (login_items() or [(LABEL, JOB)])[0]
        quiet(["launchctl", "bootstrap", DOMAIN, str(path)])
        launched = launch_loaded(label)
        if not launched:
            print("Warning: launchd could not run the watcher, so it was started directly. "
                  "If an agent ran this command, the watcher may stop when the agent's session ends.")
    child = None
    if not launched:
        with open(str(DIR / "watch.out"), "ab") as out:
            child = subprocess.Popen(
                [config.get("python") or sys.executable, "-B", str(WATCH), str(CONFIG)],
                stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                cwd=str(DIR), start_new_session=True)
    for _ in range(100):
        pids = processes()
        try:
            recorded = int((DIR / "watch.pid").read_text().strip())
        except (OSError, ValueError):
            recorded = None
        if len(pids) == 1 and recorded == pids[0]:
            print("Watcher started (pid %d)." % pids[0])
            return
        if child is not None and child.poll() is not None:
            break
        time.sleep(0.1)
    fail("The watcher did not start correctly. See %s." % (DIR / "watch.out"))

def preflight(old):
    errors = []
    print("OK: Python %s with sqlite3 (%s)" % (sys.version.split()[0], sys.executable))
    t3_home = expand(args.t3_home or old.get("t3Home") or os.environ.get("T3CODE_HOME") or "~/.t3")
    explicit = args.t3
    candidates = []
    if explicit:
        candidates = [explicit]
    else:
        candidates = [old.get("t3Command"), shutil.which("t3"), "~/.local/bin/t3",
                      "/opt/homebrew/bin/t3", "/usr/local/bin/t3"]
    t3 = None
    for candidate in candidates:
        if not candidate:
            continue
        p = str(candidate)
        if "/" not in p and not p.startswith("~"):
            found = shutil.which(p)
            p = found or p
        else:
            found = str(expand(p))
            p = found
        if os.path.isfile(p) and os.access(p, os.X_OK):
            t3 = os.path.abspath(p)
            break
    path = launcher_path(t3) if t3 else os.environ.get("PATH", "")
    if t3:
        try:
            r = subprocess.run([t3, "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=15, env=dict(os.environ, PATH=path))
            if r.returncode != 0:
                errors.append("The T3 command at %s could not run. Try --t3 /path/to/t3." % t3)
            else:
                print("OK: T3 command %s" % t3)
        except (OSError, subprocess.TimeoutExpired):
            errors.append("The T3 command at %s could not run. Try --t3 /path/to/t3." % t3)
    elif explicit:
        errors.append("The T3 command given with --t3 was not found or is not executable: %s" % explicit)
    else:
        errors.append("T3 Code command (t3) was not found. Install the T3 command-line tool, or pass --t3 /path/to/t3.")

    origin = "http://127.0.0.1:3773"
    runtime = t3_home / "userdata" / "server-runtime.json"
    if runtime.exists():
        try:
            origin = json.loads(runtime.read_text()).get("origin") or origin
        except (OSError, ValueError, AttributeError):
            pass
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(origin, timeout=5):
            pass
        print("OK: T3 server is reachable at %s" % origin)
    except urllib.error.HTTPError:
        # An HTTP response still means the server is running.
        print("OK: T3 server is reachable at %s" % origin)
    except (OSError, ValueError, urllib.error.URLError):
        errors.append("T3 Code server is not reachable at %s. Open T3 Code and run this again." % origin)

    userdata = t3_home / "userdata"
    if not (userdata / "statev2.sqlite").is_file() and not (userdata / "state.sqlite").is_file():
        errors.append("T3 Code database was not found in %s. Open T3 Code once, or pass --t3-home /path/to/.t3." % userdata)
    else:
        try:
            print("OK: T3 database (%d projects)" % len(watch.read_projects(t3_home)))
        except watch.FormatError as e:
            errors.append(str(e))
        except sqlite3.Error:
            errors.append("Could not read the project list from the T3 database in %s." % userdata)

    git = quiet(["git", "--version"])
    if git is None or git.returncode != 0:
        print("Warning: git does not work here, so events cannot be routed by repo. Install the Xcode command line tools.")

    if DIR.exists() and not DIR.is_dir():
        errors.append("%s exists and is not a folder." % DIR)
    if DIR == Path("/") or DIR == Path.home().resolve():
        errors.append("Choose a separate installation folder, not %s." % DIR)
    if errors:
        for e in errors:
            print("Error: " + e, file=sys.stderr)
        fail("Required checks failed. Nothing was changed.")
    return t3, t3_home, path

def test_webhook(config, name):
    bot = config["bots"][name]
    print("Testing bot %s." % titled(name, bot))
    payload = {
        "status": "test",
        "title": "Install check",
        "machine": config["machine"],
        "eventTime": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    key = expand(bot["secretFile"]).read_text().strip()
    req = urllib.request.Request(bot["webhookUrl"], data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                 "User-Agent": "grok-bot-wake"})
    try:
        with urllib.request.build_opener(watch.NoRedirect()).open(req, timeout=15) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except (OSError, ValueError, urllib.error.URLError) as e:
        if isinstance(getattr(e, "reason", None), ssl.SSLCertVerificationError):
            print("This Python could not verify the webhook's certificate, so the key was not sent: %s. If this Python is "
                  "from python.org, run Install Certificates.command from its folder in Applications." % sys.executable)
            return False
        print("Webhook unreachable. Check your internet connection. The watcher is still installed.")
        return False
    if 200 <= code < 300:
        print("Webhook accepted the test message. Installation check passed.")
        return True
    if code in (401, 403):
        print("Wrong key: the webhook rejected it. The owner can replace it with the set-key command.")
    else:
        print("Webhook returned an unexpected response (HTTP %d). The watcher is still installed." % code)
    return False

def migrate(config):
    """Turn the single webhook of an older installation into one bot that receives everything."""
    if not config or "bots" in config:
        return config
    config = dict(config)
    config["bots"] = {"default": {
        "webhookUrl": config.pop("webhookUrl", None),
        "secretFile": config.pop("secretFile", str(DIR / "secret")),
        "repos": [],
        "projects": [],
    }}
    config["fallback"] = "default"
    return config

def require_config():
    config = migrate(load(CONFIG))
    if not config:
        if DIR == DEFAULT_DIR and (OLD_DIR / "installed.json").exists():
            fail("grok-bot-wake is still installed in %s. Run install to move it to %s." % (OLD_DIR, DIR))
        fail("grok-bot-wake is not installed in %s." % DIR)
    return config

def command(action):
    link = load(MANIFEST, {}).get("command")
    start = "grok-bot-wake" if link and is_our_link(link) else "python3 " + shlex.quote(str(DIR / "setup.py"))
    return start + " " + action

def is_our_link(link):
    return os.path.islink(link) and os.readlink(link) == str(DIR / "setup.py")

def install_command():
    """Link a grok-bot-wake command from a folder in the owner's home that is already on PATH."""
    manifest = load(MANIFEST, {})
    if manifest.get("command") and is_our_link(manifest["command"]):
        return
    found = shutil.which("grok-bot-wake")
    if found and is_our_link(found):  # left over from this same folder
        manifest["command"] = found
        save_json(MANIFEST, manifest)
        return
    if found:
        print("%s already exists and was left alone, so there is no short command for this installation." % found)
    else:
        on_path = [os.path.realpath(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p]
        for link in (Path.home() / ".local/bin/grok-bot-wake", Path.home() / "bin/grok-bot-wake"):
            if os.path.realpath(link.parent) in on_path and os.access(link.parent, os.W_OK) and not os.path.lexists(link):
                manifest["command"] = str(link)
                save_json(MANIFEST, manifest)
                link.symlink_to(DIR / "setup.py")
                print("Installed the command %s." % link)
                return
        print("Neither ~/.local/bin nor ~/bin is a folder on your PATH where the grok-bot-wake command can be added.")
    print("Use this instead: python3 %s COMMAND" % shlex.quote(str(DIR / "setup.py")))

def routes_of(config):
    try:
        return watch.read_routes(config)
    except (KeyError, TypeError, ValueError) as e:
        fail("%s Nothing was changed." % e)

def is_key(path):
    return path.name.startswith("secret")

def leftover_keys(known):
    """Key files here that no bot uses, such as one kept by an earlier uninstall for a bot that was not added again."""
    known = [p.resolve() for p in known]
    return sorted(p for p in DIR.iterdir() if re.fullmatch(r"secret(-[a-z0-9-]+)?(\.tmp)?", p.name)
                  and p.is_file() and p.resolve() not in known)

def url_note(bot):
    """The file that says which webhook URL a kept key belongs to, as a hash, and its contents."""
    secret = expand(bot["secretFile"])
    return secret.with_name(secret.name + ".url"), hashlib.sha256(bot["webhookUrl"].encode()).hexdigest()

def claim_kept_key(bot):
    """Reuse a key kept by uninstall only if it belongs to this webhook URL."""
    note, digest = url_note(bot)
    if not note.exists() or note.read_text() != digest:
        drop_key(bot["secretFile"])
    if note.exists():
        note.unlink()

def has_key(bot):
    secret = expand(bot["secretFile"])
    return secret.is_file() and bool(secret.read_text().strip())

def choose_bot(config):
    """Return the named bot, or the only one."""
    names = list(config["bots"])
    name = args.bot or (names[0] if len(names) == 1 else None)
    if name is None:
        fail("Name one bot: %s." % (", ".join(names) or "none yet, add one with add-bot"))
    if name not in names:
        fail("There is no bot named %s. Bots: %s." % (name, ", ".join(names) or "none"))
    return name

def set_key():
    config = require_config()
    save_key(config, choose_bot(config))

def save_key(config, name):
    bot = config["bots"][name]
    secret = expand(bot["secretFile"])
    if has_key(bot):
        if yes("Keep the existing webhook key for %s?" % titled(name, bot), True):
            os.chmod(str(secret), 0o600)
            print("Existing key kept.")
            return
    key = key_prompt(name, bot)
    save(secret, key + "\n")
    print("Webhook key for %s saved with permissions 600." % titled(name, bot))

def run_test():
    config = require_config()
    name = choose_bot(config)
    if not has_key(config["bots"][name]):
        fail("No webhook key saved for %s. The owner needs to run: %s" % (name, command("set-key " + name)))
    if not test_webhook(config, name):
        sys.exit(2)

def new_bot(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
        fail("Bot names use 1 to 40 lower-case letters, digits and hyphens. Nothing was changed.")
    secret = DIR / ("secret" if name == "default" else "secret-" + name)
    return {"webhookUrl": "", "secretFile": str(secret), "repos": [], "projects": []}

def apply_routes(bot):
    """Add and remove the repos and projects given on the command line."""
    try:
        for field, add, remove in (
                ("repos", map(watch.parse_repo, args.repo), map(watch.parse_repo, args.remove_repo)),
                ("projects", args.project, args.remove_project)):
            values = set(bot[field]) | set(add)
            for value in remove:
                if value not in values:
                    raise ValueError("The bot does not own %s." % value)
                values.remove(value)
            bot[field] = sorted(values)
    except ValueError as e:
        fail("%s Nothing was changed." % e)

def apply_label(bot):
    if args.label is None:
        return
    label = args.label.strip()
    if len(label) > 100 or not label.isprintable():
        fail("A label is at most 100 characters and has no control characters. Nothing was changed.")
    bot.pop("label", None)
    if label:
        bot["label"] = label

def drop_key(path):
    """Delete a key whose webhook changed, so it is never sent to another URL."""
    if path and expand(path).exists():
        expand(path).unlink()
        print("Deleted the webhook key saved for another webhook.")

def save_bots(config, stale_key=None):
    routes_of(config)
    drop_key(stale_key)
    save_json(CONFIG, config)
    if processes():
        print("The running watcher picks this up within a few seconds.")

def config_to_change():
    if "bots" not in load(CONFIG, {"bots": {}}):
        fail("This installation is from an older version. Run install to upgrade it first.")
    return require_config()

def add_bot():
    config = config_to_change()
    name = args.bot
    if name in config["bots"]:
        fail("There is already a bot named %s. Use update-bot to change it." % name)
    bot = new_bot(name)
    if not args.webhook:
        fail("Provide the bot's own webhook URL with --webhook URL. Nothing was changed.")
    validate_webhook(args.webhook)
    bot["webhookUrl"] = args.webhook
    apply_label(bot)
    apply_routes(bot)
    config["bots"][name] = bot
    routes_of(config)
    claim_kept_key(bot)
    save_bots(config)
    print("Added bot %s." % name)
    if not bot["repos"] and not bot["projects"]:
        print("It owns nothing yet. Add a repo with: " + command("update-bot %s --repo owner/name" % name))
    if has_key(bot):
        print("It uses the key kept for this webhook when grok-bot-wake was uninstalled.")
        return
    print("The owner must now save its webhook key in their own terminal:")
    print("  " + command("set-key " + name))

def update_bot():
    config = config_to_change()
    name = choose_bot(config)
    bot = config["bots"][name]
    if not (args.webhook or args.repo or args.project or args.remove_repo or args.remove_project or args.label is not None):
        fail("Say what to change with --label, --webhook, --repo, --project, --remove-repo or --remove-project.")
    apply_label(bot)
    apply_routes(bot)
    stale_key = None
    if args.webhook and args.webhook != bot["webhookUrl"]:
        validate_webhook(args.webhook)
        bot["webhookUrl"] = args.webhook
        stale_key = bot["secretFile"]
    save_bots(config, stale_key)
    print("Updated bot %s." % name)
    if stale_key:
        print("The owner must now save the key of the new webhook in their own terminal:")
        print("  " + command("set-key " + name))

def remove_bot():
    config = config_to_change()
    name = choose_bot(config)
    bot = config["bots"].pop(name)
    if config.get("fallback") == name:
        config["fallback"] = None
        print("%s was the fallback. Unmatched events are now skipped." % name)
    save_bots(config, stale_key=bot["secretFile"])
    print("Removed bot %s." % name)

def set_fallback():
    config = config_to_change()
    config["fallback"] = choose_bot(config)
    save_bots(config)
    print("Events that match no bot now go to %s." % config["fallback"])

def clear_fallback():
    config = config_to_change()
    config["fallback"] = None
    save_bots(config)
    print("Events that match no bot are now skipped.")

def list_bots(config=None):
    config = config or require_config()
    for name, bot in config["bots"].items():
        print("Bot %s%s" % (titled(name, bot), " (fallback)" if config.get("fallback") == name else ""))
        print("  Webhook: %s" % bot["webhookUrl"])
        print("  Webhook key: %s" % ("saved" if expand(bot["secretFile"]).is_file() else "missing"))
        print("  Repos: %s" % (", ".join(bot["repos"]) or "none"))
        if bot["projects"]:
            print("  Projects without a remote: %s" % ", ".join(bot["projects"]))
    if not config["bots"]:
        print("No bots yet. Add one with add-bot.")
    if not config.get("fallback"):
        print("Fallback: off, so events that match no bot are skipped.")

def show_routes():
    config = require_config()
    routes = routes_of(config)
    try:
        projects = watch.read_projects(expand(args.t3_home or config["t3Home"]))
    except (sqlite3.Error, watch.FormatError) as e:
        fail("Could not read T3's projects: %s" % e)
    print("Dry run. Nothing is sent.")
    unused = {claim for bot in routes[0].values() for claim in bot["repos"] | bot["projects"]}
    for title, folder in sorted(projects.values(), key=lambda p: p[0].lower()):
        try:
            name, repo, reason = watch.route(routes, title, folder)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
            print("  %s -> nobody until this is fixed: %s" % (title, e))
            continue
        unused.discard(repo or title)
        bot = titled(name, config["bots"][name]) if name else "nobody"
        print("  %s [%s] -> %s (%s)" % (title, repo or "no git remote", bot, reason))
    for claim in sorted(unused):
        print("Note: %s matches no T3 project on this Mac. Names only match projects with no git remote." % claim)

def validate_webhook(value):
    try:
        parsed = urlparse(value)
        parsed.port  # raises if it is not a number
    except ValueError:
        parsed = None
    if parsed is None or re.search(r"[^!-~]", value):
        fail("Webhook URL is not valid. Copy it again from the routine panel, without spaces.")
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if not parsed.hostname or (parsed.scheme != "https" and not (parsed.scheme == "http" and local)):
        fail("Webhook URL must be an HTTPS URL (HTTP is allowed only for local testing).")
    if parsed.username or parsed.password:
        fail("Webhook URL must not contain a username or password.")

def move_path(value):
    """Return where a file of the old default folder goes. Files kept elsewhere stay there."""
    path = expand(value)
    return str(DIR / path.name) if path.parent.resolve() == OLD_DIR else value

def begin_move(config):
    """Copy the old default installation here. It stays complete until finish_move, so it can be restored."""
    run_in(OLD_DIR, "stop")
    shutil.rmtree(str(DIR), ignore_errors=True)  # empty, or our own unfinished copy
    DIR.mkdir(mode=0o700)
    save_json(MANIFEST, {"files": [config["logFile"]], "createdDir": True, "movingFrom": str(OLD_DIR)})
    for path in [config["logFile"]] + [bot["secretFile"] for bot in config["bots"].values()]:
        old = OLD_DIR / Path(path).name
        if Path(path).parent == DIR and old.exists():
            save(Path(path), old.read_bytes())

def finish_move(config):
    """Remove what the tool created in the old folder. Safe to repeat."""
    manifest = load(MANIFEST, {})
    manifest.pop("movingFrom", None)
    manifest["cleaningUp"] = True
    save_json(MANIFEST, manifest)
    for bot in config["bots"].values():
        old = OLD_DIR / Path(bot["secretFile"]).name
        if Path(bot["secretFile"]).parent == DIR and old.exists():
            old.unlink()
    if (OLD_DIR / "installed.json").exists():
        run_in(OLD_DIR, "uninstall", "--keep-key")
    del manifest["cleaningUp"]
    save_json(MANIFEST, manifest)
    print("Moved the installation from %s to %s." % (OLD_DIR, DIR))
    if OLD_DIR.exists():
        print("%s still holds other files, so the folder was not removed." % OLD_DIR)

def run_in(folder, *command):
    r = subprocess.run([sys.executable, "-B", str(SOURCE / "setup.py"), *command, "--non-interactive", "--dir", str(folder)],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    if r.returncode != 0:
        fail("Could not %s the installation in %s:\n%s" % (command[0], folder, r.stdout))

def write_install(config, auto, stale_key):
    """Write the files, then start the watcher. It must be stopped."""
    manifest = load(MANIFEST, {})
    created_dir = not DIR.exists() or all(is_key(p) for p in DIR.iterdir())
    DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    legacy = WATCH.exists() and not manifest
    owned = set(manifest.get("files", []))
    if (DIR / "watch.pid").exists():
        (DIR / "watch.pid").unlink()

    installed_setup = DIR / "setup.py"
    for p in [WATCH, CONFIG, installed_setup, DIR / "watch.pid", DIR / "watch.lock", STATE,
              DIR / "state.sqlite-journal", DIR / "watch.out", expand(config["logFile"])]:
        if not p.exists() or legacy or str(p) in owned:
            owned.add(str(p))
        elif p in (WATCH, CONFIG):
            owned.add(str(p))

    manifest["files"] = sorted(owned)
    manifest["createdDir"] = bool(manifest.get("createdDir") or created_dir)
    manifest.pop("launchAgent", None)  # from older versions
    save_json(MANIFEST, manifest)
    if SOURCE != DIR:
        save(WATCH, (SOURCE / "watch.py").read_bytes())
        save(installed_setup, (SOURCE / "setup.py").read_bytes())
    os.chmod(str(installed_setup), 0o700)
    drop_key(stale_key)
    save_json(CONFIG, config)
    for bot in config["bots"].values():
        if expand(bot["secretFile"]).exists():
            os.chmod(bot["secretFile"], 0o600)
    set_login_item(auto, config)
    start()

def install():
    manifest = load(MANIFEST, {})
    moving = DIR == DEFAULT_DIR and (OLD_DIR / "installed.json").exists() and not manifest.get("cleaningUp")
    if moving and DIR.is_dir() and any(DIR.iterdir()) and "movingFrom" not in manifest:
        fail("Both %s and %s hold files of grok-bot-wake. Uninstall the one you do not want, or move its files away, "
             "then run install again. Nothing was changed." % (OLD_DIR, DIR))
    if DIR.is_dir() and any(not is_key(p) for p in DIR.iterdir()) and not WATCH.exists() and not MANIFEST.exists():
        fail("%s is not empty and does not look like a grok-bot-wake installation. Choose another folder." % DIR)
    if moving and SOURCE == DIR:
        fail("Run install from the repository to finish moving %s. Nothing was changed." % OLD_DIR)
    before = load(OLD_DIR / "config.json" if moving else CONFIG, {})
    old = migrate(before)
    if moving:
        if not old:
            fail("%s has no config.json, so it cannot be moved. Nothing was changed." % OLD_DIR)
        old["logFile"] = move_path(old["logFile"])
        for bot in old["bots"].values():
            bot["secretFile"] = move_path(bot["secretFile"])
    config = dict(old)
    stale_key = None
    if old:
        if args.bot or args.repo or args.project or args.label is not None:
            fail("grok-bot-wake is already installed. Use add-bot or update-bot to change bots. Nothing was changed.")
        if args.webhook:
            if len(old["bots"]) != 1:
                fail("There are several bots. Use update-bot NAME --webhook URL. Nothing was changed.")
            bot = old["bots"][choose_bot(old)]
            if args.webhook != bot["webhookUrl"]:
                bot["webhookUrl"] = args.webhook
                stale_key = bot["secretFile"]
    else:
        name = args.bot or "default"
        bot = new_bot(name)
        bot["webhookUrl"] = args.webhook
        if not args.webhook and INTERACTIVE:
            bot["webhookUrl"] = ask("Webhook URL of your t3-wake routine in Grok Bot:")
        if not bot["webhookUrl"]:
            fail("Provide your own webhook URL with --webhook URL. Nothing was changed.")
        apply_label(bot)
        apply_routes(bot)
        config["bots"] = {name: bot}
        config["fallback"] = None
    for bot in config["bots"].values():
        validate_webhook(bot["webhookUrl"] or "")
    routes_of(config)
    t3, t3_home, path = preflight(old)

    config["t3Home"] = str(t3_home)
    config["t3Command"] = t3
    config.setdefault("logFile", str(DIR / "watch.log"))
    config.setdefault("pollSeconds", 2)
    config.setdefault("commandTimeoutSeconds", 15)
    config["python"] = python_path()
    config["path"] = path

    default_machine = old.get("machine") or socket.gethostname()
    if args.machine is not None:
        machine = args.machine.strip()
    elif INTERACTIVE:
        machine = ask("Machine name:", default_machine)
    else:
        machine = default_machine
    if not machine or any(ord(c) < 32 for c in machine) or len(machine) > 100:
        fail("Machine name must be 1 to 100 characters and contain no control characters.")
    config["machine"] = machine

    if args.autostart is not None:
        auto = args.autostart
    elif INTERACTIVE:
        auto = yes("Start automatically at login?", bool(login_items(OLD_DIR if moving else DIR)))
    else:
        auto = bool(login_items(OLD_DIR if moving else DIR))
    if auto and not MAC:
        print("Starting automatically at login is not supported yet on Linux. The watcher will run now, but won't start at login.")
        auto = False

    if not old:
        claim_kept_key(config["bots"][name])
    stop()
    if not moving:
        write_install(config, auto, stale_key)
    else:
        was_running = bool(processes(OLD_DIR))
        try:
            begin_move(config)
            write_install(config, auto, stale_key)
        except BaseException:  # including Ctrl-C
            print("The move failed. Going back to the installation in %s." % OLD_DIR, file=sys.stderr)
            stop()
            set_login_item(False, config)
            shutil.rmtree(str(DIR), ignore_errors=True)
            if was_running:
                run_in(OLD_DIR, "start")
            raise
    if moving or manifest.get("cleaningUp"):
        finish_move(config)
    install_command()
    if before and "bots" not in before:
        print('Your existing webhook is now the bot "default". It is the fallback, so it still receives every event.')
        print("After you add bots, you can turn that off with: " + command("clear-fallback"))
    elif not config["fallback"] and not any(bot["repos"] or bot["projects"] for bot in config["bots"].values()):
        print("No bot owns anything yet, so nothing will be sent. Add a repo with update-bot, or choose a fallback with set-fallback.")
    failed = False
    tested, untested = [], []
    for name, bot in config["bots"].items():
        changed = not old  # an upgrade must not wake a bot whose URL and key are the same as before
        if not has_key(bot) and INTERACTIVE:  # also after a new URL, because that deletes the key
            save_key(config, name)
            changed = True
        (tested if changed and has_key(bot) else untested).append(titled(name, bot))
        if has_key(bot):
            if changed:
                failed = not test_webhook(config, name) or failed
        else:
            print("The owner must now save the webhook key for %s in their own terminal:" % titled(name, bot))
            print("  " + command("set-key " + name))
            print("Then send a test notification:")
            print("  " + command("test " + name))
    print("Tested: %s. Not tested: %s. To send one bot a test message: %s" % (
        ", ".join(tested) or "none", ", ".join(untested) or "none", command("test NAME")))
    if failed:
        sys.exit(2)
    print("Check the watcher anytime with: " + command("status"))

def installed_version():
    """The version in the installation folder, which can differ from this copy."""
    found = re.search(r'^VERSION = "([^"]+)"', WATCH.read_text(), re.M)
    return found.group(1) if found else "older than 0.0.1"

def status():
    pids = processes()
    if not DIR.exists() or not WATCH.exists():
        print("Watcher is not installed in %s." % DIR)
    else:
        print("Version: " + installed_version())
    if pids:
        print("Watcher is running: %s" % ", ".join("pid %d" % p for p in pids))
    else:
        print("Watcher is stopped.")
    config = migrate(load(CONFIG, {}))
    if config:
        print("Machine: %s" % (config.get("machine") or socket.gethostname()))
        list_bots(config)
    show_waiting()
    show_autostart()
    log = expand(config.get("logFile", str(DIR / "watch.log")))
    if log.exists():
        lines = log.read_text(errors="replace").splitlines()[-5:]
        if lines:
            print("Recent log:")
            for line in lines:
                print("  " + line)

def show_waiting():
    if not STATE.exists():
        return
    try:
        conn = sqlite3.connect(STATE.as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            rows = conn.execute(
                "SELECT bot, count(*), (SELECT result FROM deliveries WHERE bot = d.bot AND result IS NOT NULL "
                "ORDER BY created DESC LIMIT 1) FROM deliveries d GROUP BY bot").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        print("Could not read what is waiting to be sent: %s" % e)
        return
    for bot, count, result in rows:
        print("Waiting to be sent to %s: %d (last result: %s)" % (bot, count, result or "not tried yet"))

def show_autostart():
    print("Start at login: " + ("on" if login_items() else "off"))

def autostart():
    config = require_config()
    if args.bot in ("on", "off"):
        if not MAC:
            fail("Start at login is supported only on macOS.")
        on = args.bot == "on"
        restart = on or bool(processes())
        done = PLIST.exists() and launch_loaded(LABEL) and processes() if on else not login_items()
        if not done:
            stop()
            set_login_item(on, config)
            if restart:
                start()
    elif args.bot not in (None, "status"):
        fail("Use autostart on, autostart off or autostart status.")
    show_autostart()

def uninstall():
    manifest = load(MANIFEST)
    if manifest is None:
        print("No grok-bot-wake installation was found in %s." % DIR)
        return
    config = migrate(load(CONFIG, {}))
    bots = list(config["bots"].values()) if config else [new_bot("default")]
    secrets = [p for p in (expand(bot["secretFile"]) for bot in bots) if p.exists()]
    secrets += leftover_keys(secrets)
    delete_keys = False
    if secrets:
        if args.delete_key:
            delete_keys = True
        elif not args.keep_key and INTERACTIVE:
            delete_keys = yes("Also delete the saved webhook key%s?" % ("s" if len(secrets) > 1 else ""), False)

    stop()
    set_login_item(False, config)
    if manifest.get("command") and is_our_link(manifest["command"]):
        os.unlink(manifest["command"])
    if delete_keys:
        for secret in secrets:
            secret.unlink()
            note = secret.with_name(secret.name + ".url")
            if note.parent == DIR and note.exists():
                note.unlink()
    for bot in bots:
        note, digest = url_note(bot)
        if expand(bot["secretFile"]) in secrets and not delete_keys and note.parent == DIR:
            save(note, digest)
    for item in manifest.get("files", []) + list(DIR.glob("state-damaged-*.sqlite*")):
        p = Path(item)
        try:
            resolved = p.resolve()
        except OSError:
            continue
        if resolved not in [secret.resolve() for secret in secrets] and DIR in resolved.parents and (p.is_file() or p.is_symlink()):
            p.unlink()
    MANIFEST.unlink()
    if manifest.get("createdDir"):
        try:
            DIR.rmdir()
        except OSError:
            pass
    print("grok-bot-wake uninstalled.")
    if not delete_keys:
        for secret in secrets:
            print("Saved webhook key kept at %s." % secret)

def stop_command():
    stop()
    print("Watcher stopped.")

actions = {
    "install": install,
    "check": lambda: preflight(load(CONFIG, {})),
    "bots": list_bots,
    "add-bot": add_bot,
    "update-bot": update_bot,
    "remove-bot": remove_bot,
    "set-fallback": set_fallback,
    "clear-fallback": clear_fallback,
    "routes": show_routes,
    "set-key": set_key,
    "test": run_test,
    "start": start,
    "autostart": autostart,
    "stop": stop_command,
    "status": status,
    "uninstall": uninstall,
    "plist": lambda: sys.stdout.write(make_plist(require_config()).decode()),
}
try:
    os.umask(0o077)
    actions[args.action]()
except KeyboardInterrupt:
    print("\nCancelled.", file=sys.stderr)
    sys.exit(130)
