# Claude bridge

Lets your Grok Bot start Claude threads, message Claude Projects, and get their answers back. Not part of a release yet.

You talk to Grok Bot. It passes your message to Claude unchanged, and tells you when Claude reports a result, a question, or a failure.

## What you need

- A Mac with Python 3.9 or newer, awake while you use the bridge
- [Claude Code](https://code.claude.com/docs), signed in, with access to Claude Code on the web and to your GitHub repos
- Claude Code's auto mode as your default. Without it, Claude Code asks for approval and new threads cannot start.
- A Grok Bot that can have a webhook routine
- For the connector: a free [ngrok](https://ngrok.com) account

## Set it up

In a clone of this repository, run this in Terminal:

```sh
python3 -B claude/setup.py install
```

It asks a few questions and walks you through the steps in Grok Bot and Claude. You do this once, not for each repo.

There are two ways to connect Grok Bot:

| | Connector (recommended) | Command on this Mac |
| --- | --- | --- |
| Needs ngrok | Yes | No |
| Grok Bot can use | Only the bridge's tools | Any command that you allow it to run |

A connector needs a tunnel even when Grok Bot is on the same Mac, because Grok Bot's connectors run in the cloud.

## Use it

Ask your Grok Bot in your own words:

> Start a Claude thread in acme/website: fix the signup form and open a draft PR.

> Ask the website project what is still open.

Any GitHub repo that Claude can access works, without extra setup. To connect a Claude Project, give Grok Bot a name for it and the link to its main conversation.

## How it works

1. Grok Bot calls the bridge, a small server on your Mac.
2. The bridge uses your Claude Code sign-in to start a cloud thread, or to message one.
3. The thread sends its report to the webhook of your `claude-wake` routine, which wakes Grok Bot.

The bridge keeps one scheduled task in Claude, named `Grok Bot bridge`. It has no schedule. The bridge creates it and points it at the right repo before each start, so leave it alone.

## Limits

- Claude allows 30 starts an hour for that task. Messages to open threads do not count.
- Starts in different repos take turns, so the second can take about half a minute.
- The bridge cannot archive threads. A Project can archive its own.
- Jobs over 30 minutes and a real restart of the Mac are not tested yet.

## Manage it

| Command | What it does |
| --- | --- |
| `python3 ~/.grok-claude/setup.py status` | Shows whether it is running, and the connector address |
| `python3 ~/.grok-claude/setup.py start`, `stop` | Starts or stops it |
| `python3 ~/.grok-claude/setup.py autostart on`, `off` | Turns start at login on or off |
| `python3 ~/.grok-claude/setup.py copy-key` | Copies the connector's key without showing it |
| `python3 ~/.grok-claude/setup.py uninstall` | Removes it, and keeps your settings and keys |

## Tests

They use temporary folders and a stand-in for the `claude` command, and can run at the same time. `test_setup.py` and `test_guide.py` briefly add jobs with temporary names to launchd, and remove them.

```sh
for test in claude/tests/test_*.py; do python3 -B "$test" || break; done
```
