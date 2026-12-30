# grok-bot-wake

Wakes the right Grok Bot when a T3 Code thread on your Mac finishes, fails, or needs an answer.

For example, a T3 Code thread in your `acme/website` project stops to ask a question. The Grok Bot that owns `acme/website` is woken and tells you something like:

> "Fix the signup form" in acme/website needs your input on studio-mac.

Your other bots are not woken.

macOS only. It is not tested on other systems.

## Quick start

Paste this to a coding agent that can run commands on the Mac where T3 Code runs:

> Read AGENTS.md in https://github.com/drewjs/grok-bot-wake and set it up for me.

The agent does the installing. It will ask you to do these parts yourself:

1. Say which repos each Grok Bot owns.
2. Paste a message into each Grok Bot, so the bot creates its webhook routine.
3. Copy each routine's webhook URL and give it to the agent.
4. Run one command in Terminal for each bot, and paste that bot's key into a hidden prompt. Never paste a key into a chat.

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

A small background watcher checks the status of your T3 Code threads. When a thread ends or needs input, the watcher finds the repo of its T3 project. It then sends a short notification to the webhook of the one bot that owns that repo. It works from T3's own thread status, so it is not tied to one coding provider.

Claude, on desktop or in the cloud, is not available as a direct source yet. Claude threads inside T3 Code work.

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
3. The fallback bot, if you chose one. New setups have none. It also gets scratch threads.
4. Nobody. The event is skipped and logged.

To add another bot later, paste this to your agent:

> Read AGENTS.md in https://github.com/drewjs/grok-bot-wake and add another Grok Bot to my setup. It owns acme/api.

See [how repos are matched](AGENTS.md#how-repos-are-matched) for forks, worktrees, and folders with several repos.

## Requirements

- macOS, with Git and Python 3.9 or newer
- [T3 Code](https://github.com/pingdotgg/t3code) running on the same Mac, with a provider signed in and the `t3` command installed
- One or more Grok Bots of your own that can have a webhook routine. The Grok Bot app does not need to be on the same Mac.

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
- Keys are typed into a hidden prompt and stored in `~/.t3-wake`, one file per bot, readable only by your user account. They are never printed or logged.
- T3's local database is opened read-only, to read project IDs, names, and folders.

## Limits

- The Mac must be awake and online, with T3 Code and the watcher running.
- The watcher does not start again after a restart unless you turn on start at login. Start at login has not been verified yet.
- Events that happen while the watcher is stopped are missed. Failed deliveries are not retried.
- Needs-input is confirmed with one real provider: Claude asking a question on macOS, using the earlier single-bot version. Approval requests are not confirmed.
- Routing to several bots is tested with local fake webhooks, but not yet with real Grok Bots.
- A T3 Code update could change its database. The watcher then logs the problem and sends nothing until it is updated.

## Commands

Run these as `python3 ~/.t3-wake/setup.py COMMAND`:

| Command | What it does |
| --- | --- |
| `status` | Shows whether the watcher is running, your bots, and the latest log lines |
| `routes` | Dry run: shows which bot each T3 project would wake, and sends nothing |
| `bots` | Lists bots, repos, webhook URLs, and whether a key is saved |
| `add-bot NAME --webhook URL --repo OWNER/NAME` | Adds a bot |
| `update-bot NAME` | Changes a bot, with `--repo`, `--remove-repo`, `--project`, `--remove-project`, or `--webhook` |
| `remove-bot NAME` | Removes a bot and its key |
| `set-key NAME` | Saves or replaces a bot's key |
| `test NAME` | Sends a test notification to one bot |
| `set-fallback NAME`, `clear-fallback` | Chooses or clears the bot for unmatched events |
| `start`, `stop` | Starts or stops the watcher |

[AGENTS.md](AGENTS.md) has the full steps, including [a second Mac](AGENTS.md#set-up-another-mac), [upgrades](AGENTS.md#upgrade), and [troubleshooting](AGENTS.md#troubleshooting).

## Uninstall

```sh
python3 ~/.t3-wake/setup.py uninstall
```

This stops the watcher, removes its files, and asks whether to delete the saved keys. The routines in your Grok Bots stay until you delete them there.

## Development

The code is standard-library Python: [`t3/watch.py`](t3/watch.py) is the watcher and [`t3/setup.py`](t3/setup.py) installs and manages it. The tests use temporary folders, a fake T3 installation, and local webhooks:

```sh
python3 -B t3/tests/test_routes.py
python3 -B t3/tests/test_setup.py
python3 -B t3/tests/test_bots.py
```

## License

[MIT](LICENSE)
