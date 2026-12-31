# grok-bot-wake

Wakes the right Grok Bot when a T3 Code thread on your Mac finishes, fails, or needs an answer.

For example, a thread in your `acme/website` project stops to ask a question. The Grok Bot that owns `acme/website` is woken and tells you something like:

> "Fix the signup form" in acme/website needs your input on studio-mac.

Your other bots are not woken.

## Why use it

- **One setup covers every thread.** You do not add anything to your prompts, your repos, or your coding agents. Threads that you start yourself are covered too.
- **The right bot is woken.** Each repo has one owner, so a bot only hears about its own work.
- **Wake-ups survive failures.** If a webhook is down or a key is wrong, the notification is saved and sent again for up to 24 hours. A restart of the watcher does not lose it.
- **Blocked sub-threads are reported.** When a thread delegates work and that sub-thread waits for an approval, T3 does not show the parent as waiting. The watcher finds the sub-thread and tells you.
- **Your conversations stay on your Mac.** A notification has titles, names, IDs, and a status. It never has messages, prompts, or code.
- **It is small.** It is two Python files with no packages to install, and it only reads T3's data.

[T3 Code](https://github.com/pingdotgg/t3code) on macOS is the only supported client for now. Claude threads inside T3 Code already work.

There is also an experimental [Claude bridge](claude-experimental/README.md). It works the other way too: your Grok Bot starts Claude threads, messages Claude Projects, and hears back. It is a separate tool with its own setup. The rest of this page is about T3 Code.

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

A small background watcher checks the status of your T3 Code threads every 2 seconds. When a thread ends or needs input, it sends a short notification to the webhook of the one bot that owns that project's repo.

### When a notification cannot be sent

The watcher saves each notification on your Mac before it sends it. If the webhook does not accept it, the watcher tries again after 5 seconds, then waits longer each time, up to 5 minutes.

- It stops trying after 24 hours, and logs that it gave up.
- Only the newest notification of each thread waits. A question that was answered in the meantime is not sent.
- A bot with a broken webhook does not delay your other bots.
- If the watcher was stopped, it reports what happened in the last 24 hours when it starts again.
- A retry can arrive twice if the first try got through but its reply was lost. Both have the same `eventId`, so the bot can ignore the second one.

### When a sub-thread is blocked

An agent in T3 Code can delegate work to a sub-thread. A finished sub-thread reports to its parent, so it does not wake a bot. A blocked one is different:

| The sub-thread waits for | Your bot is woken |
| --- | --- |
| An approval | At once, because only you can give it |
| An answer to a question | After 3 minutes, because T3 first asks the parent thread to answer it |

The notification names the sub-thread and its parent. Each new request wakes the bot again.

### Compared with other ways to do this

| | grok-bot-wake | Hooks in each coding agent | The bot checks T3 itself |
| --- | --- | --- | --- |
| Setup | Once for each Mac | For each agent, and often in each prompt | None |
| Works with | Any provider in T3 Code, see [Limits](#limits) | Agents that support hooks | Any provider in T3 Code |
| When the bot runs | When something happened | When something happened | On a schedule, also when nothing happened |
| If the agent crashes | Reported when T3 marks the thread as failed | No hook runs | Found at the next check |
| Agents outside T3 Code | Not covered | Covered | Not covered |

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
  "eventId": "example-event-id",
  "threadId": "example-thread-id",
  "title": "Fix the signup form",
  "status": "needs_input",
  "eventTime": "2026-01-01T12:00:00.000Z",
  "machine": "studio-mac",
  "project": "Website",
  "repo": "acme/website",
  "parentThreadId": null,
  "parentTitle": null
}
```

The two `parent` fields are filled in only for a blocked sub-thread.

- Messages, prompts, code, and file contents are never sent. Titles and names can still show what you are working on.
- The machine name is your Mac's hostname unless you choose another. Choose one if the hostname contains your name.
- Each bot has its own webhook URL and key. A key is only sent to its own bot's URL.
- Keys are stored in `~/.grok-bot-wake`, readable only by your user account. They are never printed or logged.
- T3's local database is opened read-only. The watcher reads project IDs, names, and folders, and which sub-threads are waiting for you. It does not read what they ask.
- Notifications that wait to be sent, and the last status of each thread, are saved in `~/.grok-bot-wake/state.sqlite`. Only your user account can read it.

## Limits

- The Mac must be awake, with T3 Code and the watcher running. Events are reported late if the watcher was stopped, and not at all if they are more than 24 hours old.
- A thread that keeps running without any progress is not reported.
- Start at login is off unless you turn it on. Both settings are tested with macOS's launchd, but not yet through a real log-out or restart.
- launchd runs the watcher, so macOS may ask before it can read projects in Desktop, Documents, or Downloads. This is not tested yet.
- Needs-input wake-ups have been tested with only one real provider: a Claude question on macOS, with the earlier single-bot version. Approval requests are not confirmed.
- Alerts for sub-threads were checked against one real T3 Code sub-thread that asked a question. Approvals in sub-threads are tested only with a simulated T3.
- If T3 Code restarts while a sub-thread's question is open, that question may not be reported.
- Routing to several bots is tested with three real Grok Bots on one Mac. A finished Claude thread in each of three repos woke only its own bot, within about 2 seconds. Other providers and several Macs are not tested this way yet.
- A T3 Code update could change its database. If the watcher can no longer read the projects, it logs the problem and sends nothing until it is updated. If only the sub-thread data changed, only those alerts stop.

## Commands

Your agent can run all of these for you.

| Command | What it does |
| --- | --- |
| `grok-bot-wake status` | Shows the version, whether the watcher is running, your bots, notifications that wait to be sent, and the latest log lines |
| `grok-bot-wake routes` | Dry run: shows which bot each T3 project would wake, and sends nothing |
| `grok-bot-wake test NAME` | Sends a test notification to one bot |
| `grok-bot-wake set-key NAME` | Saves or replaces a bot's key |
| `grok-bot-wake start`, `stop` | Starts or stops the watcher |
| `grok-bot-wake autostart on`, `off` | Turns start at login on or off |
| `grok-bot-wake --version` | Shows the installed version |

If the command is not found, see [step 4 of the setup](t3/SETUP.md#4-install-with-the-first-bot). For changing bots, a second Mac, upgrades, and troubleshooting, see the [setup guide](t3/SETUP.md#choose-a-task).

## Versions

Each release has a git tag, such as `v0.1.0`, and an entry in [CHANGELOG.md](CHANGELOG.md). Nothing updates by itself. To check for a newer one, ask your agent to follow [Upgrade](t3/SETUP.md#upgrade). An upgrade does not send test messages to your bots.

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
python3 -B t3/tests/test_delivery.py
python3 -B t3/tests/test_subthreads.py
```

On macOS, all but `test_routes.py` briefly add jobs with temporary names to launchd, and remove them.

The [Claude bridge](claude-experimental/README.md#development) has its own code and tests. It is not part of a release yet.

## License

[MIT](LICENSE)
