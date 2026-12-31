"""Shared setup for the tests that install the bridge as real launchd jobs with temporary names."""
import json, plistlib, pty, sys, time

from harness import *

if sys.platform != "darwin":
    sys.exit("SKIP this needs launchd")

SETUP = SERVER.with_name("setup.py")
DOMAIN = "gui/%d" % os.getuid()
dest = tmp / "installed bridge"
agents = home / "Library" / "LaunchAgents"
labels = set()
ngrok = tmp / "bin" / "ngrok"
ngrok.parent.mkdir()
ngrok.write_text("#!%s\nimport sys, time\nprint('{\"url\":\"https://bridge-example.test\"}', flush=True)\ntime.sleep(600)\n"
                 % sys.executable)
ngrok.chmod(0o700)
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]

def launchctl(*arguments):
    return subprocess.run(["launchctl", *arguments], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)

def run(action, *arguments, expected=0):
    target = SETUP if action == "install" or not (dest / "setup.py").exists() else dest / "setup.py"
    r = subprocess.run([sys.executable, "-B", str(target), action, "--dir", str(dest), *arguments], env=env,
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       universal_newlines=True, timeout=60)
    for p in list(dest.glob("*.plist")) + list(agents.glob("*.plist")):
        labels.add(plistlib.loads(p.read_bytes())["Label"])
    token = (dest / "token").read_text().strip() if (dest / "token").exists() else None
    assert "Traceback" not in r.stdout and not (token and token in r.stdout), r.stdout
    assert r.returncode == expected, r.stdout
    return r.stdout

def pids():
    """Return the process of each job, as launchd reports it."""
    found = {}
    for label in labels:
        match = re.search(r"^\s*pid = (\d+)", launchctl("print", DOMAIN + "/" + label).stdout, re.M)
        if match:
            found[label.split("claude-")[1].split(".")[0]] = int(match.group(1))
    return found

def status_of(method="GET"):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(b"GET /mcp HTTP/1.0\r\n\r\n")
            return s.recv(64).split()[1].decode()
    except OSError:
        return None

def wait_for(condition):
    end = time.time() + 20
    while time.time() < end:
        if condition():
            return
        time.sleep(.1)
    raise AssertionError("Timed out: %s %s" % (pids(), status_of()))

def talk(*arguments, answers, expected=0):
    """Run install in a real terminal. Give each answer after the text that asks for it."""
    pid, fd = pty.fork()
    if not pid:
        os.execve(sys.executable, [sys.executable, "-B", str(SETUP), "install", "--dir", str(dest), *arguments], env)
    out, start = b"", 0
    while True:
        try:
            data = os.read(fd, 4096)
        except OSError:
            break
        if not data:
            break
        out += data
        if answers and answers[0][0].encode() in out[start:]:
            start = len(out)
            os.write(fd, answers.pop(0)[1].encode() + b"\n")
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    os.close(fd)
    for p in list(dest.glob("*.plist")) + list(agents.glob("*.plist")):
        labels.add(plistlib.loads(p.read_bytes())["Label"])
    text = out.decode().replace("\r", "")
    assert code == expected and not answers and "Traceback" not in text, (code, answers, text)
    return text

options = ["--claude", str(stand_in), "--ngrok", str(ngrok), "--port", str(port)]

def remove_jobs():
    for label in labels:
        launchctl("bootout", DOMAIN + "/" + label)
