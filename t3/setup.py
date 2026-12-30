#!/usr/bin/env python3
"""Install and manage grok-bot-wake for T3 Code. Requires Python 3.9 or newer."""
import sys
if sys.version_info < (3, 9):
    sys.exit("Error: Python 3.9 or newer is required.")
try:
    import sqlite3
except ImportError:
    sys.exit("Error: this Python installation does not include sqlite3.")

import os, re, json, subprocess, time, signal, shutil, socket
import hashlib, plistlib, getpass, argparse, shlex, warnings
import urllib.request, urllib.error
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlparse

if sys.platform not in ("darwin", "linux"):
    sys.exit("Error: this tool supports macOS.")

SOURCE = Path(__file__).resolve().parent

MAC = sys.platform == "darwin"

parser = argparse.ArgumentParser(
    prog="python3 setup.py",
    description="Install or manage grok-bot-wake for T3 Code. With no command, install or upgrade.")
parser.add_argument("action", nargs="?", default="install",
    choices=["install", "check", "set-key", "test", "status", "stop", "start", "uninstall", "plist"])
default_install = str(SOURCE) if (SOURCE / "installed.json").exists() else "~/.t3-wake"
parser.add_argument("--dir", default=default_install, help="installation folder (default: ~/.t3-wake)")
parser.add_argument("--t3", help="path to the T3 Code command")
parser.add_argument("--t3-home", help="T3 Code data folder (default: ~/.t3)")
parser.add_argument("--webhook", help="URL of your own webhook-triggered Grok Bot routine")
parser.add_argument("--machine", help="machine name included in notifications (default: hostname)")
parser.add_argument("--non-interactive", action="store_true", help="never prompt; configure the key separately with set-key")
login = parser.add_mutually_exclusive_group()
login.add_argument("--autostart", dest="autostart", action="store_true", help="start at login on macOS")
login.add_argument("--no-autostart", dest="autostart", action="store_false", help="do not start at login")
parser.set_defaults(autostart=None)
removal = parser.add_mutually_exclusive_group()
removal.add_argument("--delete-key", action="store_true", help="also delete the saved key during uninstall")
removal.add_argument("--keep-key", action="store_true", help="keep the saved key during uninstall")
args = parser.parse_args(sys.argv[1:])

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
default_dir = (Path.home() / ".t3-wake").resolve()
LABEL = "com.t3-wake.watcher"
if DIR != default_dir:
    LABEL += "." + hashlib.sha256(str(DIR).encode()).hexdigest()[:12]
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")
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

def key_prompt():
    print('Open your "grok-bot-wake" routine in Grok Bot and copy its Webhook key.')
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

def processes():
    out = subprocess.check_output(["ps", "-ax", "-o", "pid=,stat=,command="], universal_newlines=True)
    found = []
    pattern = re.compile(r"(?:^|\s)" + re.escape(str(WATCH)) + r"(?:\s|$)")
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit():
            pid = int(parts[0])
            if pid != os.getpid() and not parts[1].startswith("Z") and "python" in parts[2].lower() and pattern.search(parts[2]):
                found.append(pid)
    return found

def launch_loaded():
    if not MAC:
        return False
    r = quiet(["launchctl", "print", DOMAIN + "/" + LABEL])
    return r is not None and r.returncode == 0

def stop():
    manifest = load(MANIFEST, {})
    if manifest.get("launchAgent") and launch_loaded():
        quiet(["launchctl", "bootout", DOMAIN + "/" + LABEL])
    pids = processes()
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    for _ in range(50):
        if not processes():
            return
        time.sleep(0.1)
    fail("The previous watcher did not stop. Check it with: python3 %s status --dir %s" % (
        shlex.quote(str(DIR / "setup.py")), shlex.quote(str(DIR))))

def launcher_path(t3):
    dirs = [str(Path(t3).parent), str(Path(t3).resolve().parent), str(Path(sys.executable).parent)]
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
        "KeepAlive": False,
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
    if len(current) > 1:
        stop()
    manifest = load(MANIFEST, {})
    launched = False
    if MAC and manifest.get("launchAgent") and PLIST.exists():
        r = quiet(["launchctl", "bootstrap", DOMAIN, str(PLIST)])
        launched = r is not None and r.returncode == 0
        if not launched:
            print("Warning: macOS could not start the login item; starting the watcher directly.")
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

    db = t3_home / "userdata" / "statev2.sqlite"
    if not db.exists():
        db = t3_home / "userdata" / "state.sqlite"
    if not db.is_file():
        errors.append("T3 Code database was not found in %s. Open T3 Code once, or pass --t3-home /path/to/.t3." % (t3_home / "userdata"))
    else:
        try:
            conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
            try:
                count = conn.execute("SELECT count(*) FROM projection_projects WHERE deleted_at IS NULL").fetchone()[0]
            finally:
                conn.close()
            print("OK: T3 database %s (%d projects)" % (db, count))
        except sqlite3.Error:
            errors.append("Could not read the project list from T3 database %s." % db)

    if DIR.exists() and not DIR.is_dir():
        errors.append("%s exists and is not a folder." % DIR)
    if DIR == Path("/") or DIR == Path.home().resolve():
        errors.append("Choose a separate installation folder, not %s." % DIR)
    if errors:
        for e in errors:
            print("Error: " + e, file=sys.stderr)
        fail("Required checks failed. Nothing was changed.")
    return t3, t3_home, path

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None

def test_webhook(config):
    payload = {
        "status": "test",
        "title": "Install check",
        "machine": config["machine"],
        "eventTime": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    key = expand(config["secretFile"]).read_text().strip()
    req = urllib.request.Request(config["webhookUrl"], data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                 "User-Agent": "t3-wake"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=15) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except (OSError, ValueError, urllib.error.URLError):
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

def require_config():
    config = load(CONFIG)
    if not config:
        fail("grok-bot-wake is not installed in %s." % DIR)
    return config

def command(action):
    return "python3 %s %s --dir %s" % (
        shlex.quote(str(DIR / "setup.py")), action, shlex.quote(str(DIR)))

def set_key():
    config = require_config()
    # This command must be run by the owner in a terminal.
    secret = expand(config["secretFile"])
    if secret.is_file() and secret.read_text().strip():
        if yes("Keep the existing webhook key?", True):
            os.chmod(str(secret), 0o600)
            print("Existing key kept.")
            return
    key = key_prompt()
    save(secret, key + "\n")
    print("Webhook key saved with permissions 600.")

def run_test():
    config = require_config()
    secret = expand(config["secretFile"])
    if not secret.is_file() or not secret.read_text().strip():
        fail("No webhook key saved. The owner needs to run: " + command("set-key"))
    if not test_webhook(config):
        sys.exit(2)

def validate_webhook(value):
    parsed = urlparse(value)
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if not parsed.hostname or (parsed.scheme != "https" and not (parsed.scheme == "http" and local)):
        fail("Webhook URL must be an HTTPS URL (HTTP is allowed only for local testing).")
    if parsed.username or parsed.password:
        fail("Webhook URL must not contain a username or password.")

def install():
    if DIR.is_dir() and any(p.name != "secret" for p in DIR.iterdir()) and not WATCH.exists() and not MANIFEST.exists():
        fail("%s is not empty and does not look like a grok-bot-wake installation. Choose another folder." % DIR)
    old = load(CONFIG, {})
    manifest = load(MANIFEST, {})
    webhook = args.webhook or old.get("webhookUrl")
    if not webhook and INTERACTIVE:
        webhook = ask("Webhook URL of your grok-bot-wake routine in Grok Bot:")
    if not webhook:
        fail("Provide your own webhook URL with --webhook URL. Nothing was changed.")
    validate_webhook(webhook)
    t3, t3_home, path = preflight(old)
    source_watch = SOURCE / "watch.py"
    source_setup = SOURCE / "setup.py"
    if not source_watch.is_file() or not source_setup.is_file():
        fail("setup.py and watch.py must be in the same folder. Nothing was changed.")

    config = dict(old)
    config["webhookUrl"] = webhook
    config["t3Home"] = str(t3_home)
    config["t3Command"] = t3
    config.setdefault("secretFile", str(DIR / "secret"))
    config.setdefault("logFile", str(DIR / "watch.log"))
    config.setdefault("pollSeconds", 2)
    config.setdefault("commandTimeoutSeconds", 15)
    config["python"] = os.path.abspath(sys.executable)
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
        auto = yes("Start automatically at login?", False)
    else:
        auto = bool(manifest.get("launchAgent", False))
    if auto and not MAC:
        print("Starting automatically at login is not supported yet on Linux. The watcher will run now, but won't start at login.")
        auto = False
    if auto and PLIST.exists() and not manifest.get("launchAgent"):
        fail("%s already exists and wasn't created by this setup script. Nothing was changed." % PLIST)

    stop()
    created_dir = not DIR.exists() or all(p.name == "secret" for p in DIR.iterdir())
    DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    legacy = WATCH.exists() and not manifest
    owned = set(manifest.get("files", []))
    if (DIR / "watch.pid").exists():
        (DIR / "watch.pid").unlink()

    installed_setup = DIR / "setup.py"
    for p in [WATCH, CONFIG, installed_setup, DIR / "watch.pid", DIR / "watch.lock",
              DIR / "watch.out", expand(config["logFile"])]:
        if not p.exists() or legacy or str(p) in owned:
            owned.add(str(p))
        elif p in (WATCH, CONFIG):
            owned.add(str(p))

    manifest = {
        "files": sorted(owned),
        "createdDir": bool(manifest.get("createdDir") or created_dir),
        "launchAgent": bool(manifest.get("launchAgent", False)),
    }
    save_json(MANIFEST, manifest)
    if source_watch.resolve() != WATCH.resolve():
        save(WATCH, source_watch.read_bytes())
    if source_setup.resolve() != installed_setup.resolve():
        save(installed_setup, source_setup.read_bytes())
    save_json(CONFIG, config)
    secret = expand(config["secretFile"])
    if secret.exists():
        os.chmod(str(secret), 0o600)

    if auto:
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        save(PLIST, make_plist(config))
        manifest["launchAgent"] = True
    elif manifest.get("launchAgent"):
        if PLIST.exists():
            PLIST.unlink()
        manifest["launchAgent"] = False
    save_json(MANIFEST, manifest)

    start()
    if not secret.is_file() or not secret.read_text().strip():
        if INTERACTIVE:
            set_key()
        else:
            print("grok-bot-wake is installed. The owner must now save the webhook key in their own terminal:")
            print("  " + command("set-key"))
            print("Then send a test notification:")
            print("  " + command("test"))
            return
    run_test()
    print("Check the watcher anytime with: " + command("status"))

def status():
    pids = processes()
    if not DIR.exists() or not WATCH.exists():
        print("Watcher is not installed in %s." % DIR)
    if pids:
        print("Watcher is running: %s" % ", ".join("pid %d" % p for p in pids))
    else:
        print("Watcher is stopped.")
    config = load(CONFIG, {})
    if config:
        print("Machine: %s" % (config.get("machine") or socket.gethostname()))
        print("Webhook key: %s" % ("saved" if expand(config.get("secretFile", str(DIR / "secret"))).is_file() else "missing"))
    print("Start at login: %s" % ("enabled" if load(MANIFEST, {}).get("launchAgent") and PLIST.exists() else "disabled"))
    log = expand(config.get("logFile", str(DIR / "watch.log")))
    if log.exists():
        lines = log.read_text(errors="replace").splitlines()[-5:]
        if lines:
            print("Recent log:")
            for line in lines:
                print("  " + line)

def uninstall():
    manifest = load(MANIFEST)
    if manifest is None:
        print("No grok-bot-wake installation was found in %s." % DIR)
        return
    config = load(CONFIG, {})
    secret = expand(config.get("secretFile", str(DIR / "secret")))
    delete_key = False
    if secret.exists():
        if args.delete_key:
            delete_key = True
        elif not args.keep_key and INTERACTIVE:
            delete_key = yes("Also delete the saved webhook key?", False)

    stop()
    if manifest.get("launchAgent") and PLIST.exists():
        PLIST.unlink()
    if delete_key:
        secret.unlink()
    for item in manifest.get("files", []):
        p = Path(item)
        try:
            resolved = p.resolve()
        except OSError:
            continue
        secret_path = secret.resolve() if secret.exists() else secret
        if resolved != secret_path and DIR in resolved.parents and (p.is_file() or p.is_symlink()):
            p.unlink()
    MANIFEST.unlink()
    if manifest.get("createdDir"):
        try:
            DIR.rmdir()
        except OSError:
            pass
    print("grok-bot-wake uninstalled.")
    if secret.exists():
        print("Saved webhook key kept at %s." % secret)

def stop_command():
    stop()
    print("Watcher stopped.")

actions = {
    "install": install,
    "check": lambda: preflight(load(CONFIG, {})),
    "set-key": set_key,
    "test": run_test,
    "start": start,
    "stop": stop_command,
    "status": status,
    "uninstall": uninstall,
    "plist": lambda: sys.stdout.write(make_plist(require_config()).decode()),
}
try:
    if args.action in ("install", "set-key", "start"):
        os.umask(0o077)
    actions[args.action]()
except KeyboardInterrupt:
    print("\nCancelled.", file=sys.stderr)
    sys.exit(130)
