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
COMMAND = "grok-claude"  # what a Grok Bot on this Mac runs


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


def answers(config):
    """Say whether a bridge answers on this port. It refuses GET, so HTTP 405 is the healthy answer."""
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{config.get('port', 8787)}/mcp", timeout=3)
    except urllib.error.HTTPError as e:
        return e.code == 405
    except OSError:
        pass
    return False


def port_in_use(config):
    with socket.socket() as s:
        s.settimeout(3)
        return s.connect_ex(("127.0.0.1", config.get("port", 8787))) == 0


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


def install():
    given = {"webhookUrl": args.webhook, "port": args.port}
    config = {**load_config(), **{key: value for key, value in given.items() if value is not None}}
    if not config.get("webhookUrl"):
        fail("Give the Grok Bot webhook URL with --webhook. Nothing was changed.")
    if args.environment:
        config["environmentId"] = args.environment
    ngrok = None if args.no_ngrok else args.ngrok or config.get("ngrokCommand")
    for key, command in [("claudeCommand", args.claude or config.get("claudeCommand") or "claude"), ("ngrokCommand", ngrok)]:
        path = shutil.which(os.path.expanduser(command)) if command else None
        if command and not path:
            fail(f"The {command} command was not found. Nothing was changed.")
        config[key] = os.path.abspath(path) if path else None
    if ngrok and (pids := other_tunnels(config)):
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
    if config.get("environmentId") != load_config().get("environmentId") and (DIR / "routines.json").exists():
        (DIR / "routines.json").unlink()  # those routines start threads in the old environment
    save(DIR / "config.json", (json.dumps(config, indent=2) + "\n").encode())
    start(autostart)
    status()


def status():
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
    print(f"Command for a Grok Bot on this Mac: {DIR / COMMAND}")
    if config.get("ngrokCommand"):
        for _ in range(50 if healthy and args.action != "status" else 1):
            if public_address():
                break
            time.sleep(.1)
        print("Address for a Grok Bot elsewhere: " + (public_address() or f"unknown, see {DIR / 'tunnel.log'}"))
    print("Start at login: " + ("on" if autostart_on() else "off"))
    if not healthy:
        sys.exit(1)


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
    parser.add_argument("action", choices=["install", "status", "start", "stop", "autostart", "uninstall"])
    parser.add_argument("value", nargs="?", choices=["on", "off"], help="for autostart")
    parser.add_argument("--dir", default=str(SOURCE) if (SOURCE / "config.json").exists() else "~/.grok-claude",
                        help="installation folder (default: ~/.grok-claude)")
    parser.add_argument("--webhook", help="webhook URL of the Grok Bot routine, without the key")
    parser.add_argument("--port", type=int, help="local port (default: 8787)")
    parser.add_argument("--claude", help="path to the claude command")
    parser.add_argument("--environment", help="env_... ID of the Claude cloud environment that new threads use")
    tunnel = parser.add_mutually_exclusive_group()
    tunnel.add_argument("--ngrok", nargs="?", const="ngrok", metavar="PATH",
                        help="also run ngrok, for a Grok Bot that is not on this Mac")
    tunnel.add_argument("--no-ngrok", action="store_true", help="stop using ngrok")
    login = parser.add_mutually_exclusive_group()
    login.add_argument("--autostart", dest="autostart", action="store_true", default=None, help="start at login")
    login.add_argument("--no-autostart", dest="autostart", action="store_false", help="do not start at login")
    args = parser.parse_intermixed_args()  # Python 3.9 needs this for "autostart --dir X on"
    if (args.action == "autostart") != (args.value is not None):
        parser.error("use on or off with autostart, and only there")
    DIR = Path(os.path.expanduser(args.dir)).resolve()
    if args.action == "install":
        install()
    elif args.action == "status":
        status()
    elif args.action == "start":
        start(autostart_on())
        status()
    elif args.action == "stop":
        stop()
        print("Stopped." + (" It starts again at the next login." if autostart_on() else ""))
    elif args.action == "autostart":
        set_autostart(args.value == "on")
    else:
        uninstall()
