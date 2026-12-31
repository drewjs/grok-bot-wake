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
                        ("type skip", "skip"), ("log in", "maybe"), ("Please answer y or n", "n"), ("Replace it", "")])
    tunnel.wait(timeout=10)
    assert set(pids()) == {"bridge", "tunnel"} and "Skipped" in out and "Start at login: off" in out, out
    assert "Add a custom connector" in out and "copy-key" in out and "claude-bridge" not in out and token.strip() not in out, out
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").write_text(json.dumps({"remote": {"defaultEnvironmentId": "env_picked1"}}))
    out = talk(answers=[("1 or 2", "2"), ("Webhook", ""), ("type skip", ""), ("log in", "n")])
    settings = json.loads((dest / "config.json").read_text())
    assert settings["environmentId"] == "env_picked1" and settings["webhookUrl"] == WEBHOOK and not settings["ngrokCommand"]
    assert set(pids()) == {"bridge"} and "run '%s' and no other" % (dest / "grok-claude") in out and "custom connector" not in out, out
    assert WEBHOOK not in out and "claude-wake with" not in out, out
    out = talk(answers=[("1 or 2", ""), ("Webhook", ""), ("new threads:", ""), ("log in", "n")])
    assert json.loads((dest / "config.json").read_text()) == settings and "/remote-env" not in out, out
    before = (dest / "config.json").read_bytes()
    assert "Nothing was changed" in talk(answers=[("1 or 2", "\x04")], expected=1)
    assert (dest / "config.json").read_bytes() == before and set(pids()) == {"bridge"}
    print("PASS the guided setup asked, checked the answers and showed the next steps")

    (dest / "config.json").unlink()
    out = talk(*options[:2], *options[4:], answers=[("1 or 2", "2"), ("Webhook URL from", WEBHOOK), ("type skip", ""), ("log in", "n")])
    assert out.index("claude-wake with a webhook") < out.index("Webhook URL from") < out.index("host: example.com") < out.index("/remote-env"), out
    assert "not a scheduled task in Claude" in out and "Always include the request_id" in out
    print("PASS a new owner was guided through the routine, the key and the environment")

    assert "claude-wake with a webhook" in run("routine")
    (dest / "config.json").unlink()
    out = run("install", "--webhook", WEBHOOK, *options)
    assert json.loads((dest / "config.json").read_text())["environmentId"] == "env_picked1"
    assert "no Claude cloud environment" not in out, out
    out = run("steps")
    assert out.index("Add a custom connector") < out.index("host: example.com") and "bridge-example.test/mcp" in out, out
    (home / ".claude" / "settings.json").unlink()
    (dest / "config.json").unlink()
    assert "no Claude cloud environment" in run("install", "--webhook", WEBHOOK, *options)
    print("PASS an agent installed without questions and got the owner's steps")

    run("stop")
    (dest / "tunnel.log").unlink()
    assert "no address yet" in run("steps", expected=1)
    run("start")
    signed_in = tmp / "bin" / "claude"
    signed_in.write_text("#!/bin/sh\necho '{\"loggedIn\": true, \"authMethod\": \"claude.ai\"}'\n")
    signed_in.chmod(0o700)
    before = (dest / "config.json").read_bytes()
    out = run("check", "--claude", str(tmp / "none"), expected=1)
    assert out.count("MISSING") == 4 and "NOTE    ngrok has no account" in out and "answers" in out, out
    (home / ".claude" / "settings.json").write_text(json.dumps(
        {"permissions": {"defaultMode": "auto"}, "remote": {"defaultEnvironmentId": "env_picked1"}}))
    out = run("check", "--claude", str(signed_in))
    assert "MISSING" not in out and (dest / "config.json").read_bytes() == before, out
    print("PASS check named what was missing and changed nothing")

    broken = ngrok.with_name("ngrok-broken")
    broken.write_text("#!/bin/sh\necho 'not authenticated ERR_NGROK_4018'\nsleep 600\n")
    broken.chmod(0o700)
    assert "add-authtoken" in run("install", "--ngrok", str(broken), expected=1)
    print("PASS a missing ngrok account was explained")
    run("uninstall")
finally:
    remove_jobs()
    cleanup()
