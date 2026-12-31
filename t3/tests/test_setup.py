#!/usr/bin/env python3
"""Integration tests for installing and managing the watcher."""
import json, re, ssl, sys, time

sys.dont_write_bytecode = True
from harness import *

try:
    version = re.search(r'^VERSION = "([^"]+)"', SETUP.with_name("watch.py").read_text(), re.M).group(1)
    changelog = (SETUP.parents[1] / "CHANGELOG.md").read_text()
    assert re.search(r"^## (\S+)", changelog, re.M).group(1) == version
    for flags in ([], ["status"]):
        out = subprocess.check_output([sys.executable, "-B", str(SETUP), *flags, "--version"], env=env, universal_newlines=True)
        assert out == "grok-bot-wake %s\n" % version, out
    print("PASS one version, also in the changelog")

    hidden = fake.with_name("t3.hidden")
    fake.rename(hidden)
    out = cli("install", "--webhook", url, expected=1)
    assert "was not found" in out, out
    hidden.rename(fake)
    assert "webhook URL" in cli("install", expected=1)
    for bad in ("http://example.com/hook", "https://example.com/a b", "https://example.com:port/hook", "https://[bad/hook",
                "https://example.com/hook\n", "https://user:pass@example.com/hook"):
        out = cli("install", "--webhook", bad, expected=1)
        assert "Webhook URL" in out and "Traceback" not in out, out
    (userdata / "server-runtime.json").write_text(json.dumps({"origin": "http://127.0.0.1:1"}))
    assert "not reachable" in cli("install", "--webhook", url, expected=1)
    (userdata / "server-runtime.json").write_text(json.dumps({"origin": url}))
    database.rename(userdata / "saved.sqlite")
    assert "database was not found" in cli("install", "--webhook", url, expected=1)
    (userdata / "saved.sqlite").rename(database)
    assert not dest.exists()
    print("PASS failed preflight checks changed nothing")

    login = ["--autostart"] if sys.platform.startswith("linux") else []
    out = cli("install", "--webhook", url + "/hook", "--machine", "test-machine", "--project", "Project",
              "--label", "My Bot", *login)
    assert config()["bots"]["default"]["label"] == "My Bot" and 'default "My Bot"' in out
    assert "set-key" in out and len(watchers()) == 1
    assert not (dest / "secret").exists() and not events
    assert config()["machine"] == "test-machine"
    assert config()["t3Command"] == str(fake)
    if login:
        assert "not supported yet on Linux" in out
    assert "No webhook key saved" in cli("test", expected=1)
    assert "Version: %s\n" % version in cli("status")
    out = subprocess.check_output([sys.executable, "-B", str(dest / "setup.py"), "--version"], env=env, universal_newlines=True)
    assert out == "grok-bot-wake %s\n" % version
    exposed = [p.name for p in dest.iterdir() if p.stat().st_mode & 0o077]
    assert not exposed and not dest.stat().st_mode & 0o077, "Other users can read %s" % exposed
    print("PASS non-interactive install without a key")

    terminal("set-key", answers=[("Paste the webhook key", "short"), ("Paste the webhook key", GOOD)])
    assert (dest / "secret").stat().st_mode & 0o777 == 0o600
    assert "Webhook accepted" in cli("test")
    assert events[-1]["status"] == "test" and events[-1]["machine"] == "test-machine"
    print("PASS separate hidden key command and test notification")

    wait_for(lambda: "baseline project=" in (dest / "watch.log").read_text())
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + 2)) + ".000Z"
    threads.write_text(json.dumps([dict(threadId="t1", title="Test", status="completed",
        latestRunId="r1", createdAt=now, updatedAt=now, content="PRIVATE THREAD CONTENT")]))
    wait_for(lambda: any(e.get("threadId") == "t1" for e in events))
    event = next(e for e in events if e.get("threadId") == "t1")
    assert set(event) == {"eventId", "threadId", "title", "status", "eventTime", "machine", "project", "repo",
                          "parentThreadId", "parentTitle"}
    assert event["eventId"] and event["parentThreadId"] is event["parentTitle"] is None
    assert event["project"] == "Project" and event["repo"] is None
    assert event["machine"] == "test-machine"
    print("PASS thread notification contains only allowed metadata")

    old_pid = watchers()[0]
    cfg = config()
    cfg["pollSeconds"] = 1
    (dest / "config.json").write_text(json.dumps(cfg))
    cli("install")
    assert config()["pollSeconds"] == 1 and config()["machine"] == "test-machine"
    assert config()["bots"]["default"]["webhookUrl"] == url + "/hook"
    assert (dest / "secret").read_text().strip() == GOOD
    assert (dest / "watch.log").read_text().count("watcher started") == 2
    assert len(watchers()) == 1 and watchers()[0] != old_pid
    terminal("set-key", answers=[("Keep the existing webhook key for default \"My Bot\"?", "")])
    print("PASS rerun preserved config, key and log with one watcher")

    terminal("set-key", answers=[("Keep the existing webhook key for default \"My Bot\"?", "n"), ("Paste the webhook key", BAD)])
    assert "Wrong key" in cli("test", expected=2)
    terminal("set-key", answers=[("Keep the existing webhook key for default \"My Bot\"?", "n"), ("Paste the webhook key", GOOD)])
    out = cli("install", "--webhook", url + "/website")
    assert "Deleted the webhook key" in out and not (dest / "secret").exists()
    assert not any(path == "/website" for path, _, _ in requests)
    count = len(requests)
    out = terminal("install", "--webhook", url + "/hook", answers=[
        ("Machine name:", ""), ("Start automatically at login?", ""), ("Paste the webhook key", GOOD)])
    assert 'Tested: default "My Bot". Not tested: none.' in out and len(requests) == count + 1, out
    cli("install", "--webhook", "http://127.0.0.1:1")
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    assert "Webhook unreachable" in cli("test", expected=2)
    assert 'Not tested: default "My Bot".' in cli("install")
    cli("install", "--webhook", url + "/hook", "--machine", "renamed-machine", "--t3", str(fake))
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    assert config()["machine"] == "renamed-machine"
    print("PASS wrong key, changed webhook and unreachable webhook")

    cli("stop")
    assert not watchers() and "stopped" in cli("status")
    assert "<key>ProgramArguments</key>" in cli("plist")
    cli("start")
    cli("start")
    assert len(watchers()) == 1 and "Watcher is running" in cli("status")
    print("PASS start, stop, status and plist generation")

    (dest / "unrelated.txt").write_text("keep")
    outside = tmp / "outside.txt"
    outside.write_text("keep-outside")
    manifest = json.loads((dest / "installed.json").read_text())
    manifest["files"].append(str(outside))
    (dest / "installed.json").write_text(json.dumps(manifest))
    terminal("uninstall", answers=[("Also delete the saved webhook key?", "")])
    assert not watchers()
    assert outside.read_text() == "keep-outside"
    assert sorted(p.name for p in dest.iterdir()) == ["secret", "secret.url", "unrelated.txt"]
    (dest / "unrelated.txt").unlink()
    cli("install", "--webhook", url + "/hook", "--machine", "test-machine")
    cli("uninstall", "--delete-key")
    assert not watchers()
    assert not dest.exists()

    cli("install", "--webhook", url + "/hook")
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    cli("uninstall")
    assert sorted(p.name for p in dest.iterdir()) == ["secret", "secret.url"]
    assert GOOD not in (dest / "secret.url").read_text() and url not in (dest / "secret.url").read_text()
    assert "Webhook accepted" in cli("install", "--webhook", url + "/hook")
    assert not (dest / "secret.url").exists()
    terminal("uninstall", answers=[("Also delete the saved webhook key?", "y")])
    assert not dest.exists() and not watchers()
    print("PASS uninstall removed owned files and respected key choices")

    # Kept keys come back only for the webhook they were saved for, also for bots added later.
    count = len(requests)
    for hook, reused in (("/hook", True), ("/website", False)):
        cli("install", "--webhook", url + "/hook")
        terminal("set-key", answers=[("Paste the webhook key", GOOD)])
        cli("add-bot", "api", "--webhook", url + "/api")
        terminal("set-key", "api", answers=[("Paste the webhook key", KEYS["/api"])])
        cli("uninstall", "--keep-key")
        out = cli("install", "--webhook", url + hook)
        assert ("Webhook accepted" in out) == reused and ("Deleted the webhook key" in out) != reused, out
        assert (dest / "secret").exists() == reused
        out = cli("add-bot", "api", "--webhook", url + ("/api" if reused else "/website"))
        assert ("It uses the key kept" in out) == reused and (dest / "secret-api").exists() == reused, out
        cli("uninstall", "--delete-key")
        assert not dest.exists()
    (dest).mkdir()
    (dest / "secret").write_text(GOOD)  # kept by a version that did not record the webhook
    cli("install", "--webhook", url + "/hook")
    assert not (dest / "secret").exists()
    cli("uninstall")
    assert not dest.exists()
    assert not any(path == "/website" for path, _, _ in requests[count:])
    print("PASS kept keys were reused only for the same webhook")

    # A kept key whose bot was not added again is still found by a later uninstall.
    cli("install", "--webhook", url + "/hook")
    cli("add-bot", "api", "--webhook", url + "/api")
    terminal("set-key", "api", answers=[("Paste the webhook key", KEYS["/api"])])
    cli("uninstall", "--keep-key")
    cli("install", "--webhook", url + "/hook")
    assert "secret-api" in cli("uninstall", "--keep-key")
    assert sorted(p.name for p in dest.iterdir()) == ["secret-api", "secret-api.url"]
    cli("install", "--webhook", url + "/hook")
    cli("uninstall", "--delete-key")
    assert not dest.exists()
    print("PASS uninstall also deleted keys of bots that were not added again")

    # A virtual environment can disappear, so the watcher must not depend on the one that ran setup.
    venv = tmp / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    subprocess.run([str(venv / "bin" / "python"), "-B", str(SETUP), "install", "--dir", str(dest), "--non-interactive",
                    "--webhook", url + "/hook"], env=env, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    assert str(venv) not in config()["python"] + config()["path"], config()
    shutil.rmtree(str(venv))
    cli("stop")
    cli("start")
    assert len(watchers()) == 1
    cli("uninstall", "--delete-key")
    print("PASS the watcher did not depend on a virtual environment")

    # A certificate that cannot be verified: the key stays here, and the message says why.
    cert = tmp / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                    "-keyout", str(cert), "-out", str(tmp / "cert.crt")], check=True, stderr=subprocess.DEVNULL)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(tmp / "cert.crt"), str(cert))
    secure = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    secure.handle_error = lambda *args: None
    secure.socket = context.wrap_socket(secure.socket, server_side=True)
    threading.Thread(target=secure.serve_forever, daemon=True).start()
    count = len(requests)
    cli("install", "--webhook", "https://localhost:%d/hook" % secure.server_port)
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    assert "could not verify the webhook's certificate" in cli("test", expected=2)
    assert len(requests) == count
    cli("uninstall", "--delete-key")
    secure.shutdown()
    print("PASS an unverified certificate was reported and got no key")

    terminal("install", "--webhook", url + "/hook", answers=[
        ("Machine name:", "interactive-machine"),
        ("Start automatically at login?", ""),
        ("Paste the webhook key", GOOD),
    ])
    assert config()["machine"] == "interactive-machine" and len(watchers()) == 1
    cli("uninstall", "--delete-key")
    assert not dest.exists()
    print("PASS interactive install and final uninstall")
finally:
    cleanup()
