#!/usr/bin/env python3
"""Tests for matching T3 projects to bots, using real git repositories in a temporary folder."""
import os, sqlite3, subprocess, sys, tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import watch

def raises(kind, fn, *args):
    try:
        fn(*args)
    except kind as e:
        return str(e)
    raise AssertionError("%s was not raised" % kind.__name__)

for remote in ["https://github.com/acme/website", "https://github.com/Acme/Website.git",
               "https://user:token@github.com/acme/website.git/", "git@github.com:acme/website.git",
               "git@github.com:/acme/website", "ssh://git@github.com:22/ACME/website.git", "work-alias:acme/website.git"]:
    assert watch.repo_from_remote(remote) == "acme/website", remote
for remote in ["/srv/git/website.git", "../acme/website", "file:///srv/acme/website.git", ".", ""]:
    assert watch.repo_from_remote(remote) is None, remote
for value in ["acme/website", "Acme/Website.git", "github.com/acme/website", "git@github.com:acme/website.git"]:
    assert watch.parse_repo(value) == "acme/website", value
for value in ["website", "", "acme/", "acme/my website"]:
    raises(ValueError, watch.parse_repo, value)
print("PASS remote normalization")

def config(fallback=None, **bots):
    return {"fallback": fallback, "bots": {
        name: {"webhookUrl": "https://example.com/" + name, "secretFile": "/nowhere/secret-" + name, **owns}
        for name, owns in bots.items()}}

assert "belongs to both a and b" in raises(ValueError, watch.read_routes,
    config(a={"repos": ["acme/website"]}, b={"repos": ["git@github.com:ACME/website.git"]}))
assert "belongs to both a and b" in raises(ValueError, watch.read_routes,
    config(a={"projects": ["Notes"]}, b={"projects": ["Notes"]}))
assert "belongs to both a and b" in raises(ValueError, watch.read_routes,
    config(a={"secretFile": "/nowhere/secret"}, b={"secretFile": "/nowhere/secret"}))
assert "does not exist" in raises(ValueError, watch.read_routes, config(fallback="gone", a={}))
assert "install" in raises(ValueError, watch.read_routes, {"webhookUrl": "https://example.com"})
print("PASS unclear setups are rejected")

with tempfile.TemporaryDirectory(prefix="grok-bot-wake-test-") as tmp:
    tmp = Path(tmp).resolve()
    os.environ.update(HOME=str(tmp), GIT_CONFIG_NOSYSTEM="1", GIT_DIR=str(tmp / "misleading"))
    clean = {k: v for k, v in os.environ.items() if k != "GIT_DIR"}

    def git(*args):
        subprocess.run(["git", *map(str, args)], check=True, env=clean, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    repo, worktree, plain = tmp / "repo", tmp / "elsewhere" / "worktree", tmp / "plain"
    plain.mkdir()
    git("init", repo)
    assert watch.read_repo(str(repo)) is None
    git("-C", repo, "remote", "add", "fork", "git@github.com:someone/website.git")
    git("-C", repo, "remote", "add", "origin", "https://github.com/acme/website.git")
    git("-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--allow-empty", "-m", "t")
    git("-C", repo, "worktree", "add", worktree)
    assert watch.read_repo(str(repo)) == watch.read_repo(str(worktree)) == "acme/website"
    assert watch.read_repo(str(plain)) is None
    raises(RuntimeError, watch.read_repo, str(tmp / "missing"))
    git("-C", repo, "remote", "add", "upstream", "https://github.com/upstream/website.git")
    assert watch.read_repo(str(repo)) == "upstream/website"
    git("-C", repo, "remote", "remove", "upstream")
    print("PASS repo lookup for clones, worktrees, forks and plain folders")

    routes = watch.read_routes(config(web={"repos": ["acme/website"]}, notes={"projects": ["Notes", "Site"]}))
    with_fallback = (routes[0], "web")
    assert watch.route(routes, "Any title", str(repo))[:2] == ("web", "acme/website")
    assert watch.route(routes, "Site", str(repo))[0] == "web"  # a remote beats a project name
    assert watch.route(routes, "Notes", str(plain))[:2] == ("notes", None)
    assert watch.route(routes, "acme/website", str(plain))[0] is None
    assert watch.route(with_fallback, "Unknown", str(plain)) == ("web", None, "fallback")
    raises(RuntimeError, watch.route, with_fallback, "Notes", str(tmp / "missing"))
    only_fallback = watch.read_routes(config(fallback="all", all={}))
    assert watch.route(only_fallback, "Gone", str(tmp / "missing"))[0] == "all"
    print("PASS routing, no match and fallback")

    # The scratch project has no repo even when the home folder is one.
    git("init", tmp)
    git("-C", tmp, "remote", "add", "origin", "https://github.com/acme/website")
    userdata = tmp / ".t3" / "userdata"
    userdata.mkdir(parents=True)
    (tmp / ".t3" / "scratch").mkdir()
    db = sqlite3.connect(str(userdata / "statev2.sqlite"))
    db.execute("CREATE TABLE projection_projects(project_id TEXT, title TEXT, workspace_root TEXT, deleted_at TEXT)")
    db.execute("INSERT INTO projection_projects VALUES ('s', 'No project', ?, NULL)", (str(tmp / ".t3" / "scratch"),))
    db.commit()
    title, folder = watch.read_projects(tmp / ".t3")["s"]
    assert watch.route(routes, title, folder)[:2] == (None, None)
    db.execute("INSERT INTO projection_projects VALUES ('x', 'Odd', '{}', NULL)")
    db.commit()
    assert "unexpected id, title or folder" in raises(watch.FormatError, watch.read_projects, tmp / ".t3")
    db.execute("ALTER TABLE projection_projects RENAME TO projects")
    db.commit()
    db.close()
    assert "has no" in raises(watch.FormatError, watch.read_projects, tmp / ".t3")
    print("PASS scratch threads and unexpected T3 databases")
