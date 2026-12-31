# Claude bridge (experimental)

Lets your Grok Bot start Claude threads, message Claude Projects, and get their answers back.

You talk to Grok Bot. It passes your message to Claude unchanged, and tells you when Claude reports a result, a question, or a failure.

> Start a Claude thread in acme/website: fix the signup form and open a draft PR.

> Ask the website project what is still open.

**Experimental** means that it works, but it has been used by one person on one Mac so far. It relies on parts of Claude Code and Grok Bot that can still change.

## Set it up

Paste this to a coding agent that can run commands on your Mac:

> Read AGENTS.md in https://github.com/drewjs/grok-bot-wake and set up the Claude bridge for me.

The agent does the installing and testing. You do these things once, not for each repo:

1. Sign in to Claude Code, make auto mode its default, and pick a cloud environment. The agent tells you which of these are missing.
2. Create a free [ngrok](https://ngrok.com) account, unless you choose the setup without it.
3. Paste one message into your Grok Bot, and give the agent the webhook URL that it creates.
4. Paste the webhook key into Claude's settings. Never paste it into a chat.
5. Add the bridge to Grok Bot as a connector, and paste a test message.

To set it up without an agent, run `python3 -B claude-experimental/setup.py install` in a clone of this repository. It asks the same questions.

## What you need

- A Mac with Python 3.9 or newer, awake while Grok Bot sends work
- Claude Code with a plan that has cloud sessions and scheduled tasks. In a company account, an admin may have to turn these on.
- Your GitHub repos connected to Claude
- A Grok Bot that can have a webhook routine

## Two ways to connect

| | Connector (recommended) | Command on this Mac |
| --- | --- | --- |
| Needs ngrok | Yes | No |
| Works from your phone | Yes | Not tested |
| Grok Bot can use | Only the bridge's tools | Any command that you allow it to run |

A connector needs a tunnel even when Grok Bot is on the same Mac, because Grok Bot's connectors run in the cloud.

## How it works

```mermaid
sequenceDiagram
    participant You
    participant Grok as Grok Bot
    participant Bridge as Bridge on your Mac
    participant Claude as Claude thread or Project
    You->>Grok: "Start a thread in acme/website"
    Grok->>Bridge: through ngrok, or a command on this Mac
    Bridge->>Claude: your message, unchanged
    Claude-->>Grok: question, status, result, or failure
    Grok-->>You: the outcome and a link to the thread
```

- The bridge is a small server on your Mac. It uses your Claude Code sign-in to start a cloud thread, or to message one.
- Claude's answers do not pass through the bridge. They go straight to the webhook of your `claude-wake` routine, which wakes Grok Bot.

The bridge creates one scheduled task in Claude, named `Grok Bot bridge`. It has no schedule. The bridge points it at the right repo before each start, so leave it alone.

## Security

- Messages from Grok Bot count as yours. The bridge does not check or limit them, so Claude can do whatever it could do if you asked it directly.
- Anyone with the bridge's key and address can do the same. The key is in `~/.grok-claude`, readable only by your user account.
- The webhook key is stored only in Grok Bot and in Claude's Network secrets. The bridge never has it.

## Limits

- Claude allows 30 starts an hour. Messages to open threads do not count.
- Starts in different repos take turns, so the second can take about half a minute.
- If a thread stops without a report, nothing warns you. Ask Grok Bot to list open Claude jobs.
- One Mac runs the bridge at a time.
- Only work that goes through Grok Bot reports back to it.
- The bridge cannot archive threads. A Project can archive its own.
- Jobs over 30 minutes and a real restart of the Mac are not tested yet.

## Manage it

Run these with `python3 ~/.grok-claude/setup.py`:

| Action | What it does |
| --- | --- |
| `status` | Shows whether it is running, and the connector address |
| `start`, `stop` | Starts or stops it |
| `autostart on`, `off` | Turns start at login on or off |
| `copy-key` | Copies the connector's key without showing it |
| `uninstall` | Removes it, and keeps your settings and keys |

For upgrades, moving to another Mac, and problems, see [SETUP.md](SETUP.md).

## Development

The code is standard-library Python: [`server.py`](server.py) is the MCP server, [`client.py`](client.py) is the command, and [`setup.py`](setup.py) installs and manages them. The tests use temporary folders and a stand-in for the `claude` command, and can run at the same time. `test_setup.py` and `test_guide.py` briefly add jobs with temporary names to launchd, and remove them.

```sh
for test in claude-experimental/tests/test_*.py; do python3 -B "$test" || break; done
```
