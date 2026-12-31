# grok-bot-wake

Wakes the right Grok Bot when a T3 Code thread on your Mac finishes, fails, or needs an answer.

For example, a thread in your `acme/website` project stops to ask a question. The Grok Bot that owns `acme/website` is woken and tells you something like:

> "Fix the signup form" in acme/website needs your input on studio-mac.

Your other bots are not woken.

[T3 Code](https://github.com/pingdotgg/t3code) on macOS is the only supported client for now. Others, such as Claude, are planned. Claude threads inside T3 Code already work.

## Quick start

Paste this to a coding agent that can run commands on the Mac where T3 Code runs:

> Read AGENTS.md in https://github.com/drewjs/grok-bot-wake and set it up for me.

The agent asks a few questions, such as which bot owns which repo, and does the rest. You only do these three things:

1. Paste a message from the agent into each Grok Bot, so the bot creates its `t3-wake` webhook routine.
2. Copy each routine's webhook URL and give it to the agent.
3. Type each bot's key into a hidden prompt in Terminal. Never paste a key into a chat.

At the end, each bot gets a test message, and the agent tells you which repo wakes which bot.

## How it works

```mermaid
flowchart LR
    subgraph t3["T3 Code on your Mac"]
        website["acme/website"]
        api["acme/api"]
        other["Unmatched project"]
    end
    website --> watcher["grok-bot-wake watcher"]
    api --> watcher
    other --> watcher
    watcher -->|"acme/website"| websitebot["Website bot"]
    watcher -->|"acme/api"| apibot["API bot"]
    watcher -.->|"no match"| nobody["Nobody: skipped and logged"]
```

A small background watcher checks the status of your T3 Code threads. When a thread ends or needs input, it sends a short notification to the webhook of the one bot that owns that project's repo.

## Several bots

One bot can own everything, or each bot can own its own repos:

| T3 project's repo | Bot that is woken |
| --- | --- |
| `acme/website` | `website` |
| `acme/api`, `acme/billing` | `api` |
| Anything else | Nobody, unless you choose a fallback bot |

An event goes to at most one bot. The first rule that fits wins:

1. The bot that owns the project's repo.
2. If the project has no git remote, the bot that lists its exact T3 project name.
3. The fallback bot, if you chose one. It also gets scratch threads.
4. Nobody. The event is skipped and logged.

To add another bot later, paste this to your agent:

> Read AGENTS.md in https://github.com/drewjs/grok-bot-wake and add another Grok Bot to my setup. It owns acme/api.

## Requirements

- macOS, with Git and Python 3.9 or newer
- T3 Code on the same Mac, with a provider signed in and the `t3` command installed
- One or more Grok Bots of your own that can have a webhook routine. The Grok Bot app can be on another device.

## Privacy and security

This is everything a notification contains:

```json
{
  "threadId": "example-thread-id",
  "title": "Fix the signup form",
  "status": "needs_input",
  "eventTime": "2026-01-01T12:00:00.000Z",
  "machine": "studio-mac",
  "project": "Website",
  "repo": "acme/website"
}
```

- Messages, prompts, code, and file contents are never sent. Titles and names can still show what you are working on.
- The machine name is your Mac's hostname unless you choose another. Choose one if the hostname contains your name.
- Each bot has its own webhook URL and key. A key is only sent to its own bot's URL.
- Keys are stored in `~/.grok-bot-wake`, readable only by your user account. They are never printed or logged.
- T3's local database is opened read-only, to read project IDs, names, and folders.

## Limits

- The Mac must be awake and online, with T3 Code and the watcher running. Events that happen while the watcher is stopped are missed, and failed deliveries are not retried.
- Start at login is off unless you turn it on. Both settings are tested with macOS's launchd, but not yet through a real log-out or restart.
- launchd runs the watcher, so macOS may ask before it can read projects in Desktop, Documents, or Downloads. This is not tested yet.
- Needs-input is confirmed with one real provider: Claude asking a question on macOS, using the earlier single-bot version. Approval requests are not confirmed.
- Routing to several bots is tested with three real Grok Bots on one Mac. A finished Claude thread in each of three repos woke only its own bot, within about 2 seconds. Other providers and several Macs are not tested this way yet.
- A T3 Code update could change its database. The watcher then logs the problem and sends nothing until it is updated.

## Commands

Your agent can run all of these for you.

| Command | What it does |
| --- | --- |
| `grok-bot-wake status` | Shows the version, whether the watcher is running, your bots, and the latest log lines |
| `grok-bot-wake routes` | Dry run: shows which bot each T3 project would wake, and sends nothing |
| `grok-bot-wake test NAME` | Sends a test notification to one bot |
| `grok-bot-wake set-key NAME` | Saves or replaces a bot's key |
| `grok-bot-wake start`, `stop` | Starts or stops the watcher |
| `grok-bot-wake autostart on`, `off` | Turns start at login on or off |
| `grok-bot-wake --version` | Shows the installed version |

If the command is not found, see [step 4 of the setup](AGENTS.md#4-install-with-the-first-bot). For changing bots, a second Mac, upgrades, and troubleshooting, see [AGENTS.md](AGENTS.md#choose-a-task).

## Versions

Each release has a git tag, such as `v0.0.1`, and an entry in [CHANGELOG.md](CHANGELOG.md). Nothing updates by itself. To check for a newer one, ask your agent to follow [Upgrade](AGENTS.md#upgrade).

## Uninstall

```sh
grok-bot-wake uninstall
```

This stops the watcher, removes its files, and asks whether to delete the saved keys. The routines in your Grok Bots stay until you delete them there.

## Development

The code is standard-library Python: [`t3/watch.py`](t3/watch.py) is the watcher and [`t3/setup.py`](t3/setup.py) installs and manages it. The tests use temporary folders, a fake T3 installation, and local webhooks. They can run at the same time. The version is `VERSION` in `t3/watch.py`:

```sh
python3 -B t3/tests/test_routes.py
python3 -B t3/tests/test_setup.py
python3 -B t3/tests/test_bots.py
python3 -B t3/tests/test_move.py
python3 -B t3/tests/test_autostart.py
```

On macOS, all but `test_routes.py` briefly add jobs with temporary names to launchd, and remove them.

[`claude/server.py`](claude/server.py) is the start of Claude support: a local MCP server that lets a Grok Bot send messages to Claude Projects and threads, and start new threads in any GitHub repo. Grok Bot's connectors run in the cloud, so a connector needs a tunnel such as ngrok, even on the same Mac. Without a tunnel, a Grok Bot that may run commands on the Mac uses [`claude/client.py`](claude/client.py). [`claude/setup.py`](claude/setup.py) asks how to connect Grok Bot, and keeps the server and the optional tunnel running under launchd. It is not ready for use yet, and `t3/setup.py` does not install it. New threads need Claude Code's auto mode, because Claude Code asks for approval otherwise. Its tests use temporary folders and a stand-in for the `claude` command. They can also run at the same time. `test_setup.py` and `test_guide.py` briefly add jobs with temporary names to launchd, and remove them:

```sh
python3 -B claude/tests/test_client.py
python3 -B claude/tests/test_guide.py
python3 -B claude/tests/test_http.py
python3 -B claude/tests/test_messages.py
python3 -B claude/tests/test_projects.py
python3 -B claude/tests/test_setup.py
python3 -B claude/tests/test_state.py
python3 -B claude/tests/test_threads.py
```

## License

[MIT](LICENSE)
