#!/usr/bin/env python3
"""Tests for the questions and next steps of the setup. They use real launchd jobs with temporary names."""
import sys

sys.dont_write_bytecode = True
from launchd import *

try:
    run("install", "--webhook", WEBHOOK, *options)
    copied = tmp / "copied"
    (ngrok.parent / "pbcopy").write_text("#!/bin/sh\ncat > '%s'\n" % copied)
    (ngrok.parent / "pbcopy").chmod(0o700)
    env["PATH"] = "%s:%s" % (ngrok.parent, env["PATH"])
    run("copy-key")
    token = (dest / "token").read_text()
    assert copied.read_text() == "Bearer " + token.strip()
    print("PASS the key was copied without being shown")

    tunnel = subprocess.Popen([str(ngrok), "http", str(port)], stdout=subprocess.DEVNULL)
    run("stop")
    out = talk(answers=[("1 or 2", "3"), ("Please answer 1 or 2", "1"), ("Webhook", "nonsense"), ("starts with https", ""),
                        ("env_... ID", ""), ("log in", "maybe"), ("Please answer y or n", "n"), ("Replace it", "")])
    tunnel.wait(timeout=10)
    assert set(pids()) == {"bridge", "tunnel"} and "Skipped" in out and "Start at login: off" in out, out
    assert "Add a custom connector" in out and "copy-key" in out and "claude-bridge" not in out and token.strip() not in out, out
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps({"remote": {"defaultEnvironmentId": "env_picked1"}}))
    out = talk(answers=[("1 or 2", "2"), ("Webhook", ""), ("env_... ID", ""), ("log in", "n")])
    settings = json.loads((dest / "config.json").read_text())
    assert settings["environmentId"] == "env_picked1" and settings["webhookUrl"] == WEBHOOK and not settings["ngrokCommand"]
    assert set(pids()) == {"bridge"} and "run '%s' and no other" % (dest / "grok-claude") in out and "custom connector" not in out, out
    before = (dest / "config.json").read_bytes()
    assert "Nothing was changed" in talk(answers=[("1 or 2", "\x04")], expected=1)
    assert (dest / "config.json").read_bytes() == before and set(pids()) == {"bridge"}
    print("PASS the guided setup asked, checked the answers and showed the next steps")

    broken = ngrok.with_name("ngrok-broken")
    broken.write_text("#!/bin/sh\necho 'not authenticated ERR_NGROK_4018'\nsleep 600\n")
    broken.chmod(0o700)
    assert "add-authtoken" in run("install", "--ngrok", str(broken), expected=1)
    print("PASS a missing ngrok account was explained")
    run("uninstall")
finally:
    remove_jobs()
    cleanup()
