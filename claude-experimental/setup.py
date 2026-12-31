#!/usr/bin/env python3
"""Keep the Claude bridge, and ngrok if wanted, running under macOS's launchd. Requires Python 3.9 or newer."""
import argparse, hashlib, json, os, plistlib, re, shlex, shutil, signal, socket, subprocess, sys, time
import urllib.error, urllib.request
from pathlib import Path

sys.dont_write_bytecode = True  # keep __pycache__ out of the installation folder
SOURCE = Path(__file__).resolve().parent
DOMAIN = f"gui/{os.getuid()}"
AGENTS = Path.home() / "Library" / "LaunchAgents"
FILES = ("server.py", "client.py", "setup.py")
COMMAND = "grok-claude"  # what a Grok Bot on this Mac runs without a tunnel
WEBHOOK = r"https://[A-Za-z0-9./_-]+"
ENVIRONMENT = r"env_[A-Za-z0-9]{1,64}"

ROUTINE_STEPS = """
Claude's answers come back to Grok Bot through a routine in Grok Bot. This is not a scheduled task in Claude.
Paste this to your Grok Bot:

Create a routine named claude-wake with a webhook trigger. If you already have it, keep its webhook and only
update its prompt. Use exactly this prompt:
---
Call WakeParent to wake the main conversation with this update from Claude. It belongs to the job with the same request_id.

- STATUS: update the job's status line.
- QUESTION: if you can answer it from what I've already told you, reply with message_claude_project and the same request_id, and tell me what you answered. Otherwise ask me.
- RESULT or FAILED: tell me the outcome, call close_job, and continue with any next step I already asked for.

Always include the request_id and thread_url.
---
Do not post its key in the chat.

Then open the claude-wake routine in Grok Bot. It shows a webhook URL and a webhook key.
"""
SECRET_STEPS = """
Give the webhook key to Claude, so that its threads can report back. Do not paste it here.
  1. Open https://claude.ai/code and edit the cloud environment that your threads should use.
  2. Open Network secrets and choose Add secret.
  3. Website or host: {host}. Type: Bearer or Token. Paste the webhook key, and save.
"""
ENVIRONMENT_STEPS = """
Which cloud environment is that? In Claude Code in a terminal, type /remote-env and pick it."""
CONNECTOR_STEPS = """
Connect Grok Bot:
  1. In the Grok Bot desktop app, open Connect apps and choose Add a custom connector.
  2. Name: Claude. Type: Remote HTTPS. Server URL: {address}
  3. Add an HTTP header named Authorization. This copies its value to the clipboard without showing it:
       python3 {setup} copy-key
  4. Ask your Grok Bot to list its Claude projects."""
COMMAND_STEPS = """
Connect Grok Bot:
  1. In the Grok Bot desktop app, open Settings > Computer > Your computer > Execution on this computer.
     "Ask every time" asks you before each command. "Always allow" lets every Bot run any command on this Mac.
  2. Paste this to your Grok Bot:

Create a skill named claude-bridge, for working with Claude Projects and Claude threads:
On my local computer, not your cloud computer, run {command} and no other command.
Run it with "tools" first to see what it can do. Pass text on standard input, as it shows.
Claude's answers arrive later through the webhook, so do not poll.
Then run it with list_projects and tell me what you see."""


def fail(message):
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def save(path, data):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(data)
    os.replace(tmp, path)


def load_config():
    try:
        config = json.loads((DIR / "config.json").read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        fail(f"Could not read {DIR / 'config.json'}: {e}")
    if not isinstance(config, dict):
        fail(f"{DIR / 'config.json'} must contain a JSON object.")
    return config


def launchctl(*args):
    return subprocess.run(["launchctl", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)


def processes():
    """Return (pid, command) of everything that runs, without this process."""
    out = subprocess.check_output(["ps", "-axww", "-o", "pid=,stat=,command="], universal_newlines=True)
    rows = [line.split(None, 2) for line in out.splitlines()]
    return [(int(r[0]), r[2]) for r in rows if len(r) == 3 and not r[1].startswith("Z") and int(r[0]) != os.getpid()]


class Job:
    """One program that launchd keeps running."""

    def __init__(self, name, arguments, log):
        self.name, self.arguments, self.log = name, arguments, DIR / log
        self.label = f"com.grok-bot-wake.claude-{name}." + hashlib.sha256(str(DIR).encode()).hexdigest()[:12]
        # launchd reads LaunchAgents at login. A file in the installation folder is only used until log-out.
        self.at_login, self.until_logout = AGENTS / f"{self.label}.plist", DIR / f"{self.label}.plist"

    def pid(self):
        found = re.search(r"^\s*pid = (\d+)", launchctl("print", f"{DOMAIN}/{self.label}").stdout, re.M)
        return int(found.group(1)) if found else None

    def loaded(self):
        return launchctl("print", f"{DOMAIN}/{self.label}").returncode == 0

    def place(self, autostart):
        """Write the launchd file where it belongs and remove the other one."""
        path, other = (self.at_login, self.until_logout) if autostart else (self.until_logout, self.at_login)
        path.parent.mkdir(parents=True, exist_ok=True)
        dirs = [str(Path(a).parent) for a in self.arguments[:1]] + os.environ.get("PATH", "").split(":")
        dirs += ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        save(path, plistlib.dumps({
            "Label": self.label, "ProgramArguments": self.arguments, "WorkingDirectory": str(DIR),
            "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 5, "ProcessType": "Interactive",
            "EnvironmentVariables": {"PATH": ":".join(dict.fromkeys(d for d in dirs if d.startswith("/")))},
            "StandardOutPath": str(self.log), "StandardErrorPath": str(self.log)}))
        if other.exists():
            other.unlink()
        return path

    def start(self, autostart):
        path = self.place(autostart)
        if self.log.exists() and self.log.stat().st_size > 1_000_000:
            self.log.unlink()
        os.close(os.open(self.log, os.O_WRONLY | os.O_CREAT, 0o600))  # launchd would let other users read it
        launchctl("enable", f"{DOMAIN}/{self.label}")
        r = launchctl("bootstrap", DOMAIN, str(path))
        if r.returncode:
            fail(f"launchd could not start the {self.name}: {r.stdout.strip()}")

    def stop(self):
        if self.loaded():
            launchctl("bootout", f"{DOMAIN}/{self.label}")
        for _ in range(100):
            if not self.loaded():
                return
            time.sleep(.1)
        fail(f"The {self.name} did not stop.")


def python_path():
    """Return the Python that runs the bridge. A virtual environment can be deleted with its project, so skip it."""
    base = Path(sys.base_prefix) / "bin" / "python{}.{}".format(*sys.version_info)
    return str(base) if sys.prefix != sys.base_prefix and os.access(base, os.X_OK) else os.path.abspath(sys.executable)


def jobs(config):
    found = [Job("bridge", [python_path(), "-B", str(DIR / "server.py"), "--dir", str(DIR)], "server.log")]
    if config.get("ngrokCommand"):
        found.append(Job("tunnel", [config["ngrokCommand"], "http", str(config.get("port", 8787)),
                                    "--log", "stdout", "--log-format", "json"], "tunnel.log"))
    return found


def all_jobs():
    """Return both jobs, so that a tunnel that is no longer wanted is also stopped and removed."""
    return jobs({**load_config(), "ngrokCommand": load_config().get("ngrokCommand") or "ngrok"})


def autostart_on():
    return any(job.at_login.exists() for job in all_jobs())


def strays():
    """Return bridges from this folder that launchd does not manage, such as one started by hand."""
    managed = {job.pid() for job in all_jobs()}
    pattern = re.compile(r"(^|\s)" + re.escape(str(DIR / "server.py")) + r"(\s|$)")
    return [pid for pid, command in processes() if pid not in managed and pattern.search(command)
            and "python" in command.lower()]


def other_tunnels(config):
    managed = {job.pid() for job in all_jobs()}
    pattern = re.compile(r"(^|/)ngrok http (\S+ )*%s(\s|$)" % config.get("port", 8787))
    return [pid for pid, command in processes() if pid not in managed and pattern.search(command)]


def answers(config, address=None):
    """Say whether a bridge answers. It refuses GET, so HTTP 405 is the healthy answer."""
    try:
        urllib.request.urlopen(address or f"http://127.0.0.1:{config.get('port', 8787)}/mcp", timeout=3)
    except urllib.error.HTTPError as e:
        return e.code == 405
    except OSError:
        pass
    return False


def port_in_use(config):
    with socket.socket() as s:
        s.settimeout(3)
        return s.connect_ex(("127.0.0.1", config.get("port", 8787))) == 0


def tunnel_error():
    """Return why ngrok could not connect, or None."""
    log = DIR / "tunnel.log"
    found = re.findall(r"ERR_NGROK_\d+", log.read_text(errors="replace")) if log.exists() else []
    if found and found[-1] in ("ERR_NGROK_4018", "ERR_NGROK_105", "ERR_NGROK_107"):
        return ("ngrok needs an account. Sign up at https://dashboard.ngrok.com, run the "
                f'"ngrok config add-authtoken" command it shows, then: python3 {DIR / "setup.py"} start')
    return f"ngrok reported {found[-1]}. See {DIR / 'tunnel.log'}." if found else None


def public_address():
    """Return the newest address in ngrok's log, or None."""
    log = DIR / "tunnel.log"
    found = re.findall(r'"url":"(https://[^"]+)"', log.read_text(errors="replace")) if log.exists() else []
    return found[-1] + "/mcp" if found else None


def stop():
    for job in all_jobs():
        job.stop()
    for pid in strays():
        os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if not strays():
            return
        time.sleep(.1)
    fail("A bridge that was started by hand did not stop.")


def start(autostart):
    config = load_config()
    if not (DIR / "server.py").exists():
        fail("The bridge is not installed. Run install first.")
    if config.get("ngrokCommand") and (pids := other_tunnels(config)):
        fail(f"ngrok already runs for this port (process {pids[0]}). Stop it first. Nothing was changed.")
    stop()
    if port_in_use(config):
        fail(f"Another program uses port {config.get('port', 8787)}.")
    offset = (DIR / "server.log").stat().st_size if (DIR / "server.log").exists() else 0
    [bridge, *rest] = jobs(config)
    bridge.start(autostart)
    deadline = time.time() + 15
    while not answers(config) and time.time() < deadline:
        time.sleep(.1)
    if not answers(config):
        bridge.stop()
        lines = (DIR / "server.log").read_text(errors="replace")[offset:].strip().splitlines()
        fail("The bridge did not start. " + (lines[-1] if lines else f"See {DIR / 'server.log'}."))
    for job in rest:
        if job.log.exists():
            job.log.unlink()  # its old address may no longer be right
        job.start(autostart)


def ask(question, default=None, pattern=None, hint="", shown=None):
    """Ask at the terminal. Return keeps the default."""
    while True:
        try:
            answer = input(f"{question}{f' [{shown or default}]' if default else ''} ").strip() or default or ""
        except (EOFError, KeyboardInterrupt):
            print()
            fail("Stopped. Nothing was changed.")
        if pattern is None or re.fullmatch(pattern, answer):
            return answer
        print(hint)


def yes(question, default):
    answer = ask(question, "Y/n" if default else "y/N", "Y/n|y/N|(?i:y|yes|n|no)", "Please answer y or n.")
    return default if "/" in answer else answer.lower().startswith("y")


def claude_setting(group, key):
    """Return one of the owner's Claude Code settings, or None."""
    try:
        return json.loads((Path.home() / ".claude" / "settings.json").read_text())[group][key]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def default_environment():
    """Return the environment picked with /remote-env in Claude Code, or None."""
    found = claude_setting("remote", "defaultEnvironmentId")
    return found if isinstance(found, str) and re.fullmatch(ENVIRONMENT, found) else None


def guide(config):
    """Fill in the options that were not given, with the current settings as defaults."""
    if args.ngrok is None and not args.no_ngrok:
        print("How should Grok Bot connect?\n"
              "  1. As a connector, through an ngrok tunnel. Also works from your phone. Grok Bot can use only the\n"
              "     bridge's tools. Needs a free ngrok account.\n"
              "  2. With a command on this Mac. No tunnel. Grok Bot needs permission to run commands on this Mac.")
        current = "2" if config and not config.get("ngrokCommand") else "1"
        if ask("Choose 1 or 2.", current, "[12]", "Please answer 1 or 2.") == "1":
            args.ngrok = config.get("ngrokCommand") or "ngrok"
        else:
            args.no_ngrok = True
    if args.webhook is None:
        current = config.get("webhookUrl")
        if not current:
            print(ROUTINE_STEPS)
        args.webhook = ask("Webhook URL from Grok Bot's claude-wake routine:", current, WEBHOOK,
                           "It starts with https:// and has no key in it.", shown=current and "keep the saved one")
        if not current:
            print(SECRET_STEPS.format(host=args.webhook.split("/")[2]))
    if args.environment is None:
        current = config.get("environmentId")
        if not current:
            print(ENVIRONMENT_STEPS)
        args.environment = ask("Press Return when it is picked, paste its env_... ID, or type skip:" if not current else
                               "Claude cloud environment for new threads:", current, f"({ENVIRONMENT}|skip)?",
                               "It starts with env_.", shown=current and "keep the saved one")
        if not args.environment:
            args.environment = default_environment()
            print(f"Using {args.environment}." if args.environment else "No picked environment was found.")
        if args.environment in (None, "skip"):
            args.environment = None
            print("Skipped. Projects work, but new threads need it. Run install again to add it.")
    if args.autostart is None:
        args.autostart = yes("Start the bridge when you log in?", True)


def replace_tunnels(config, pids):
    for pid in pids:
        os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if not other_tunnels(config):
            return
        time.sleep(.1)
    fail("The other ngrok did not stop.")


def steps():
    """Show what the owner does after an install, for an agent to pass on."""
    config = load_config()
    if not config.get("webhookUrl"):
        fail("The bridge is not installed. Run install first.")
    if config.get("ngrokCommand") and not public_address():
        fail(tunnel_error() or "The tunnel has no address yet. Run start first.")
    next_steps(config)
    print(SECRET_STEPS.format(host=config["webhookUrl"].split("/")[2]))


def next_steps(config):
    if not config.get("ngrokCommand"):
        print(COMMAND_STEPS.format(command=shlex.quote(str(DIR / COMMAND))))
    elif address := public_address():
        print(CONNECTOR_STEPS.format(address=address, setup=shlex.quote(str(DIR / "setup.py"))))


def check():
    """Say what is ready for an install and what is missing. Changes nothing."""
    config, missing = load_config(), 0

    def line(ok, good, bad, needed=True):
        nonlocal missing
        missing += needed and not ok
        print(f"{'OK     ' if ok else 'MISSING' if needed else 'NOTE   '} {good if ok else bad}")

    claude = shutil.which(os.path.expanduser(args.claude or config.get("claudeCommand") or "claude"))
    line(claude, "Claude Code is installed", "The claude command was not found. Install Claude Code, or pass --claude PATH")
    account = {}
    if claude:
        try:
            r = subprocess.run([claude, "auth", "status"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, universal_newlines=True, timeout=30)
            account = json.loads(r.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    line(isinstance(account, dict) and account.get("loggedIn") is True and account.get("authMethod") == "claude.ai",
         "Claude Code is signed in with a claude.ai account",
         "Claude Code is not signed in with a claude.ai account. The owner runs: claude auth login")
    line(claude_setting("permissions", "defaultMode") == "auto", "Auto mode is the default in Claude Code",
         "Auto mode is not the default in ~/.claude/settings.json, so new threads cannot start")
    line(config.get("environmentId") or default_environment(), "A Claude cloud environment is picked",
         "No Claude cloud environment is picked. The owner types /remote-env in Claude Code")
    ngrok = shutil.which(os.path.expanduser(args.ngrok or config.get("ngrokCommand") or "ngrok"))
    line(ngrok, "ngrok is installed", "ngrok is not installed. Only the connector needs it: brew install ngrok", False)
    if ngrok:
        folder = Path.home() / "Library" / "Application Support" / "ngrok" / "ngrok.yml"
        line(folder.exists() and re.search(r"^\s*authtoken:\s*\S", folder.read_text(errors="replace"), re.M),
             "ngrok has an account", "ngrok has no account yet. Only the connector needs it: ngrok config add-authtoken", False)
    if (DIR / "server.py").exists():
        line(answers(config), "The bridge is already installed here, and answers",
             "The bridge is already installed here, but does not answer. Run status", False)
    else:
        line(not port_in_use(config), f"Port {config.get('port', 8787)} is free",
             f"Another program uses port {config.get('port', 8787)}. Pass a free one to install with --port", False)
    sys.exit(1 if missing else 0)


def copy_key():
    try:
        token = (DIR / "token").read_text().strip()
    except OSError:
        fail("There is no key yet. Run install first.")
    subprocess.run(["pbcopy"], input=f"Bearer {token}".encode(), check=True)
    print("Copied. Paste it as the value of the Authorization header.")


def install():
    guided = sys.stdin.isatty() and not args.non_interactive
    if guided:
        guide(load_config())
    given = {"webhookUrl": args.webhook, "port": args.port}
    config = {**load_config(), **{key: value for key, value in given.items() if value is not None}}
    if not config.get("webhookUrl"):
        fail("Give the Grok Bot webhook URL with --webhook. Nothing was changed.")
    if args.environment or not guided and not config.get("environmentId"):
        config["environmentId"] = args.environment or default_environment()
    ngrok = None if args.no_ngrok else args.ngrok or config.get("ngrokCommand")
    for key, command in [("claudeCommand", args.claude or config.get("claudeCommand") or "claude"), ("ngrokCommand", ngrok)]:
        path = shutil.which(os.path.expanduser(command)) if command else None
        if command and not path:
            fail(f"The {command} command was not found. "
                 + ("Install it with: brew install ngrok. " if key == "ngrokCommand" else "") + "Nothing was changed.")
        config[key] = os.path.abspath(path) if path else None
    if ngrok and (pids := other_tunnels(config)):
        if guided and yes(f"ngrok already runs for this port (process {pids[0]}). Replace it?", True):
            replace_tunnels(config, pids)
        else:
            fail(f"ngrok already runs for this port (process {pids[0]}). Stop it first. Nothing was changed.")
    autostart = autostart_on() if args.autostart is None else args.autostart
    DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(DIR, 0o700)
    if SOURCE != DIR:
        for name in FILES:
            save(DIR / name, (SOURCE / name).read_bytes())
    command = [python_path(), "-B", str(DIR / "client.py"), "--dir", str(DIR), "--command", str(DIR / COMMAND)]
    save(DIR / COMMAND, f'#!/bin/sh\nexec {shlex.join(command)} "$@"\n'.encode())
    os.chmod(DIR / COMMAND, 0o700)
    stop()  # before the settings change, because the port or the tunnel may differ
    save(DIR / "config.json", (json.dumps(config, indent=2) + "\n").encode())
    start(autostart)
    status(steps=guided)


def status(steps=False):
    config, wanted = load_config(), jobs(load_config())
    if not (DIR / "server.py").exists():
        print("Not installed.")
        sys.exit(1)
    healthy = True
    for job in wanted:
        pid = job.pid()
        healthy = healthy and pid is not None
        print(f"{job.name.capitalize()}: " + (f"running (process {pid})" if pid else "stopped"))
    if healthy and not answers(config):
        healthy = False
        print(f"The bridge does not answer. See {DIR / 'server.log'}.")
    if pids := strays():
        print(f"A bridge started by hand is running (process {pids[0]}). start replaces it.")
    if config.get("ngrokCommand"):
        for _ in range(50 if healthy and args.action != "status" else 1):
            if public_address() or tunnel_error():
                break
            time.sleep(.1)
        address = public_address()
        print("Connector address: " + (address or "unknown"))
        if not address:
            healthy = False
            print(tunnel_error() or f"See {DIR / 'tunnel.log'}.")
        elif not answers(config, address):
            print("The address does not answer yet. Run status again in a minute.")
    else:
        print(f"Command for Grok Bot: {DIR / COMMAND}")
    print("Start at login: " + ("on" if autostart_on() else "off"))
    if not config.get("environmentId"):
        print("New threads cannot start yet: no Claude cloud environment is set. The owner types /remote-env in Claude Code. "
              "Then run install again.")
    if not healthy:
        sys.exit(1)
    if steps:
        next_steps(config)


def set_autostart(on):
    running = any(job.loaded() for job in jobs(load_config()))
    if on or running:
        start(on)
    else:
        for job in all_jobs():
            if job.at_login.exists():
                job.at_login.unlink()
    status()


def uninstall():
    if not (DIR / "server.py").exists():
        fail(f"Nothing is installed in {DIR}.")
    found = all_jobs()
    stop()
    for job in found:
        for path in (job.at_login, job.until_logout, job.log):
            if path.exists():
                path.unlink()
    for name in (*FILES, COMMAND):
        if (DIR / name).exists():
            (DIR / name).unlink()
    print(f"Removed the bridge. Your settings, tokens, projects and jobs are still in {DIR}.")


if __name__ == "__main__":
    if sys.platform != "darwin":
        fail("This tool supports only macOS.")
    parser = argparse.ArgumentParser(description="Install and manage the Claude bridge.")
    parser.add_argument("action", choices=["check", "routine", "install", "steps", "status", "start", "stop", "autostart", "copy-key", "uninstall"])
    parser.add_argument("value", nargs="?", choices=["on", "off"], help="for autostart")
    parser.add_argument("--dir", default=str(SOURCE) if (SOURCE / "config.json").exists() else "~/.grok-claude",
                        help="installation folder (default: ~/.grok-claude)")
    parser.add_argument("--webhook", help="webhook URL of the Grok Bot routine, without the key")
    parser.add_argument("--port", type=int, help="local port (default: 8787)")
    parser.add_argument("--claude", help="path to the claude command")
    parser.add_argument("--environment", help="env_... ID of the Claude cloud environment that new threads use")
    tunnel = parser.add_mutually_exclusive_group()
    tunnel.add_argument("--ngrok", nargs="?", const="ngrok", metavar="PATH",
                        help="connect Grok Bot through an ngrok tunnel")
    tunnel.add_argument("--no-ngrok", action="store_true", help="connect Grok Bot with a command on this Mac")
    parser.add_argument("--non-interactive", action="store_true", help="never ask; use the options and current settings")
    login = parser.add_mutually_exclusive_group()
    login.add_argument("--autostart", dest="autostart", action="store_true", default=None, help="start at login")
    login.add_argument("--no-autostart", dest="autostart", action="store_false", help="do not start at login")
    args = parser.parse_intermixed_args()  # Python 3.9 needs this for "autostart --dir X on"
    if (args.action == "autostart") != (args.value is not None):
        parser.error("use on or off with autostart, and only there")
    DIR = Path(os.path.expanduser(args.dir)).resolve()
    if args.action == "check":
        check()
    elif args.action == "routine":
        print(ROUTINE_STEPS)
    elif args.action == "steps":
        steps()
    elif args.action == "install":
        install()
    elif args.action == "status":
        status()
    elif args.action == "start":
        start(autostart_on())
        status()
    elif args.action == "stop":
        stop()
        print("Stopped." + (" It starts again at the next login." if autostart_on() else ""))
    elif args.action == "copy-key":
        copy_key()
    elif args.action == "autostart":
        set_autostart(args.value == "on")
    else:
        uninstall()
