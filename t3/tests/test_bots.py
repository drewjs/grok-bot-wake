#!/usr/bin/env python3
"""Integration tests for several bots: upgrade, routing, isolation and keys."""
import json, sqlite3, subprocess, sys, time

sys.dont_write_bytecode = True
from harness import *

def git(*args):
    subprocess.run(["git", *map(str, args)], check=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def project(pid, title, remote=None):
    folder = tmp / "code" / pid
    folder.mkdir(parents=True)
    if remote:
        git("init", folder)
        git("-C", folder, "remote", "add", "origin", remote)
    with sqlite3.connect(str(database)) as conn:
        conn.execute("INSERT INTO projection_projects VALUES (?, ?, ?, NULL)", (pid, title, str(folder)))
    conn.close()
    return folder

def finish(tid, pid):
    put_thread(tid, projectId=pid)

try:
    website = project("website", "Marketing", "git@github.com:Acme/Website.git")
    project("api", "Website", "https://github.com/acme/api")  # misleading title
    project("notes", "Notes")
    project("other", "Other", "https://github.com/acme/other.git")
    cli("install", "--webhook", url + "/hook")
    terminal("set-key", answers=[("Paste the webhook key", GOOD)])
    old = config()
    bot = old.pop("bots")["default"]
    old.pop("fallback")
    old["pollSeconds"] = old["retrySeconds"] = 0.5
    old.update(webhookUrl=bot["webhookUrl"], secretFile=bot["secretFile"])
    cli("stop")
    (dest / "config.json").write_text(json.dumps(old))
    assert "Run install" in cli("add-bot", "website", "--webhook", url + "/website", expected=1)
    assert config() == old
    out = cli("install")
    assert "clear-fallback" in out and "Tested: none. Not tested: default." in out and not requests, out
    assert config()["fallback"] == "default" and "webhookUrl" not in config() and "secretFile" not in config()
    assert (dest / "secret").read_text().strip() == GOOD
    watching("other")
    finish("upgraded", "other")
    wait_for(lambda: received("upgraded") == ["/hook"])
    print("PASS old single-webhook config upgraded to a fallback bot without its key")

    pid = watchers()
    cli("add-bot", "website", "--webhook", url + "/website", "--repo", "acme/website")
    cli("add-bot", "api", "--webhook", url + "/api", "--repo", "https://github.com/ACME/api.git", "--project", "Notes")
    for name in ("website", "api"):
        terminal("set-key", name, answers=[("Paste the webhook key", KEYS["/" + name])])
        assert (dest / ("secret-" + name)).stat().st_mode & 0o777 == 0o600
        assert "Webhook accepted" in cli("test", name)
        assert requests[-1][0] == "/" + name
    before = config()
    assert "belongs to both" in cli("add-bot", "copy", "--webhook", url + "/copy", "--repo", "Acme/API", expected=1)
    assert "belongs to both" in cli("update-bot", "website", "--project", "Notes", expected=1)
    assert "Name one bot" in cli("test", expected=1)
    cli("remove-bot", "website", "--repo", "acme/website", expected=2)
    assert config() == before
    count = len(requests)
    out = cli("routes")
    assert "Marketing [acme/website] -> website (repo)" in out, out
    assert "Website [acme/api] -> api (repo)" in out, out
    assert "Notes [no git remote] -> api (project name)" in out, out
    assert "Other [acme/other] -> default (fallback)" in out, out
    assert len(requests) == count
    print("PASS bot commands, duplicate claims and dry run")

    # Labels are optional, only used in messages, and may be added to a bot from before they existed.
    assert not any("label" in bot for bot in config()["bots"].values())
    out = terminal("set-key", "api", answers=[("Keep the existing webhook key for api?", "n"), ("Paste the webhook key", KEYS["/api"])])
    assert "only this tool's short name" in out, out
    out = cli("add-bot", "labeled", "--label", " Labeled Bot ", "--webhook", url + "/hook", "--repo", "acme/labeled")
    assert config()["bots"]["labeled"]["label"] == "Labeled Bot"
    cli("remove-bot", "labeled")
    cli("update-bot", "api", "--label", "The API Bot")
    out = terminal("set-key", "api", answers=[('for api "The API Bot"?', "n"), ("Paste the webhook key", KEYS["/api"])])
    assert 'the t3-wake routine of your Grok Bot "The API Bot" (api here).' in out and "short name" not in out, out
    assert 'Testing bot api "The API Bot".' in cli("test", "api") and "label" not in json.dumps(requests[-1][2]).lower()
    assert 'Website [acme/api] -> api "The API Bot" (repo)' in cli("routes")
    for action in ("status", "bots"):
        assert 'Bot api "The API Bot"\n' in cli(action) and "Bot default (fallback)\n" in cli(action)
    cli("update-bot", "api", "--label", "two\nlines", expected=1)
    cli("test", "api", "--label", "API", expected=2)
    assert "already installed" in cli("install", "--label", "API", expected=1)
    assert config()["bots"]["api"].pop("label") == "The API Bot"
    cli("update-bot", "api", "--label", "")
    assert config() == before and watchers() == pid
    print("PASS labels name the bot as Grok Bot shows it")

    count = len(requests)
    out = cli("install")
    assert "Tested: none. Not tested: default, website, api. To send one bot a test message: " in out and " test NAME" in out, out
    assert "Webhook accepted" not in out and len(requests) == count
    (dest / "secret-api").unlink()
    out = cli("install")
    assert "Tested: none." in out and "set-key api" in out and len(requests) == count, out
    out = terminal("install", answers=[("Machine name:", ""), ("Start automatically at login?", ""),
                                       ("Paste the webhook key", KEYS["/api"])])
    assert "Tested: api. Not tested: default, website." in out, out
    assert [path for path, _, _ in requests[count:]] == ["/api"]
    assert config() == before
    pid = watchers()
    print("PASS an upgrade tested only the bot that got a key")

    wait_for(lambda: "bots loaded: default, website, api; fallback: default" in log())
    for name in ("website", "api", "notes", "other"):
        finish("one-" + name, name)
    wait_for(lambda: all(received("one-" + name) for name in ("website", "api", "notes", "other")))
    cli("clear-fallback")
    wait_for(lambda: "bots loaded: default, website, api; fallback: none" in log())
    finish("two-other", "other")
    wait_for(lambda: "skipped thread=two-other" in log())
    time.sleep(1.5)
    assert received("one-website") == ["/website"] and received("one-api") == ["/api"]
    assert received("one-notes") == ["/api"] and received("one-other") == ["/hook"]
    assert received("two-other") == []
    event = next(data for _, _, data in requests if data.get("threadId") == "one-website")
    assert event["project"] == "Marketing" and event["repo"] == "acme/website"
    assert watchers() == pid
    print("PASS each event went to one bot, and unmatched events followed the fallback setting")

    delays["/api"] = 3
    finish("slow-1", "api")
    finish("slow-2", "api")
    wait_for(lambda: received("slow-1") or received("slow-2"))
    start = time.time()
    finish("quick", "website")
    wait_for(lambda: received("quick"))
    assert time.time() - start < 2.5
    assert "bot=api -> HTTP 500" not in log()
    wait_for(lambda: log().count("bot=api -> HTTP 500") == 2)
    delays.clear()
    wait_for(lambda: all("thread=%s status=completed bot=api -> HTTP 200" % tid in log() for tid in ("slow-1", "slow-2")))
    assert set(received("slow-1") + received("slow-2")) == {"/api"}
    print("PASS a slow, failing webhook did not delay another bot or lose events")

    git_config = website / ".git" / "config"
    good_config = git_config.read_text()
    git_config.write_text("[broken")
    finish("held", "website")
    wait_for(lambda: "could not read the git remote" in log())
    assert received("held") == []
    git_config.write_text(good_config)
    wait_for(lambda: received("held") == ["/website"])
    print("PASS an unreadable repo held the event until it could be routed")

    loads = log().count("bots loaded")
    out = cli("update-bot", "website", "--webhook", url + "/hook")
    assert "Deleted the webhook key" in out and not (dest / "secret-website").exists()
    wait_for(lambda: log().count("bots loaded") > loads)
    finish("no-key", "website")
    wait_for(lambda: "thread=no-key status=completed bot=website -> skipped (no secret file yet), will retry" in log())
    cli("remove-bot", "api")
    assert not (dest / "secret-api").exists() and list(config()["bots"]) == ["default", "website"]
    assert all(key == KEYS[path] for path, key, _ in requests), "A key was sent to another bot's URL"
    assert not any(key in log() + (dest / "watch.out").read_text() for key in KEYS.values())
    cli("remove-bot", "website")
    wait_for(lambda: "thread=no-key status=completed bot=website -> skipped (bot was removed)" in log())
    assert received("no-key") == [] and "Waiting to be sent" not in cli("status")
    print("PASS keys only went to their own bot, and a removed bot's event was dropped")

    count = len(requests)
    cli("set-fallback", "default")
    with sqlite3.connect(str(database)) as conn:
        conn.execute("ALTER TABLE projection_projects RENAME COLUMN workspace_root TO folder")
    conn.close()
    wait_for(lambda: "not in the expected format: projection_projects has no workspace_root" in log())
    finish("unknown-format", "other")
    time.sleep(1.5)
    assert len(requests) == count
    assert "not in the expected format" in cli("routes", expected=1)
    cli("uninstall", "--delete-key")
    assert not dest.exists()
    print("PASS an unexpected T3 database was reported and nothing was sent")
finally:
    cleanup()
