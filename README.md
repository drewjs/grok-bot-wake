# grok-bot-wake

Wake the right Grok Bot when T3 Code needs attention.

A watcher on your Mac notices when a T3 Code thread finishes, fails, or needs input. It sends a short notification to a webhook routine in the Grok Bot that owns that repo. One bot can own everything, or each bot can own its own repos. Any T3 Code provider works, because the watcher reads T3 thread status.

This tool is for macOS. It is not tested or supported on Windows or other systems.

Claude, on desktop or in the cloud, may be added later.

To set it up, paste this to your agent:

> Read https://github.com/drewjs/grok-bot-wake and set this up for me

## Requirements

- macOS
- Python 3.9 or newer, with sqlite3
- T3 Code running, with at least one provider signed in and the `t3` command installed
- Git, to match events to repos
- One or more Grok Bots of your own

## Before you test

Confirm this list with the owner before the wake-up test. No T3 settings are needed for the wake-up itself. The MCP connection uses T3 Connect.

1. T3 Code is installed and running on this Mac, with at least one [provider](https://github.com/pingdotgg/t3code/blob/main/docs/user/install.md#providers) installed and signed in.
2. The Mac is on and awake, online, and T3 stays open, or its [background service](https://github.com/pingdotgg/t3code/blob/main/docs/user/background-service.md) is running. [Closing the desktop app's last window stops its local server](https://github.com/pingdotgg/t3code/blob/main/docs/user/remote-access.md).
3. The `t3` command works. If it does not, install it with the [documented macOS install](https://github.com/pingdotgg/t3code/blob/main/docs/user/install.md#command-line): `curl -fsSL https://t3.codes/install.sh | sh`. The desktop app can also add `t3` on first launch. Intel Macs have no standalone `t3` binary, so this may not work there.
4. The owner has a Grok Bot account and a bot with the webhook routine this repo describes. The Grok Bot app does not have to be on the same Mac. The watcher sends a webhook to Grok Bot online. Only T3 and the watcher must share the machine.
5. T3 Code is connected to Grok Bot over MCP, so the bot can read and reply to threads after it wakes. The wake-up ping works without this connection. In T3, open the command palette with Cmd+K and run **Use T3 Code in another app (MCP)**. The same flow is under **Settings → Sharing & access**. If T3 asks, sign in to T3 Connect and turn it on. Choose **Grok Bot**. Choose the access level, unless the sign-in page asks for it later. Send the message T3 prepares to a Grok Bot. Approve the sign-in. **Read only** is enough to read threads. Replying needs **Supervised** or higher. Sign-ins last 30 days. See [Outside agents](https://github.com/pingdotgg/t3code/blob/main/docs/user/outside-agents.md).
6. Then run the wake-up test, and afterwards a real T3 thread. A thread asks for approval only when its [permission mode](https://github.com/pingdotgg/t3code/blob/main/docs/user/permission-modes.md) asks and the provider supports that.

## Several bots

Each bot has a name, its own webhook URL and key, and a list of repos it owns. An event goes to exactly one bot:

1. The bot that owns the repo of the thread's T3 project.
2. If the project has no git remote, the bot that lists that exact T3 project name.
3. Otherwise the fallback bot, if you chose one. Fallback is off for new setups.
4. Otherwise nobody. The event is skipped and the log says so. This includes scratch threads.

```sh
python3 ~/.t3-wake/setup.py add-bot website --webhook "https://example.com/website-hook" --repo acme/website
python3 ~/.t3-wake/setup.py set-key website
python3 ~/.t3-wake/setup.py routes
python3 ~/.t3-wake/setup.py test website
```

`routes` is a dry run. It lists each current T3 project and the bot it would wake, and sends nothing. Setup rejects a repo or project name that two bots claim. See [AGENTS.md](AGENTS.md#add-another-bot) for the full steps and the other commands.

How repos are matched:

- T3 does not store a project's repo. The watcher reads the git remote of the project's folder when an event happens, preferring `upstream`, then `origin`, then the first other remote by name. T3 uses the same order, except that it also honors `gh repo set-default`.
- SSH and HTTPS remotes, a trailing `.git`, and letter case are treated as equal. The host is ignored, so `acme/website` on two different hosts counts as the same repo.
- A thread in a worktree belongs to its T3 project, so it follows that project's repo.
- A T3 project that is a plain folder holding several repos has no remote of its own. Match it by project name.
- If git cannot read a project's remote, the event is held and tried again, and the log says why. It is not sent to a guessed bot.

## What it sends

Each notification contains the thread ID, thread title, status, event time, machine name, T3 project name, and repo as lower-case `owner/name` (`null` if there is none). It does not send messages, prompts, code, file contents, or other thread content. Thread titles can still show what you are working on.

Each notification goes only to the webhook URL of its one bot, authenticated with that bot's own key. Keys are stored in `~/.t3-wake`, one file per bot (`secret-website`, or `secret` for the bot named `default`), readable only by you.

## Limits

- The Mac must be awake and T3 Code must be running. The watcher checks for changes every two seconds.
- T3 Code has no command to list projects, so the watcher reads only project IDs, titles, and folders from T3's local database, opened read-only. If a T3 update changes this database, the watcher logs that the format is not what it expects and sends nothing.
- Needs-input notifications have not been confirmed with a real provider.
- Start at login writes a launchd item. Starting through launchd has not been verified.
- Events missed while the watcher is stopped, and failed webhook deliveries, are not retried. A slow or failing webhook does not delay other bots.

See [Before you test](#before-you-test) and [AGENTS.md](AGENTS.md) for setup.

## Development

Run `test_routes.py`, `test_setup.py`, and `test_bots.py` in `t3/tests`, each with `python3 -B`. They can run at the same time. The tests use a fake T3 installation and local webhooks.
