# grok-bot-wake

Wake your own Grok Bot when T3 Code needs attention.

A watcher on your Mac notices when a T3 Code thread finishes, fails, or needs input. It sends a short notification to a webhook routine in Grok Bot. Any T3 Code provider works, because the watcher reads T3 thread status.

This tool is for macOS. It is not tested or supported on Windows or other systems.

Claude, on desktop or in the cloud, may be added later.

To set it up, paste this to your agent:

> Read https://github.com/drewjs/grok-bot-wake and set this up for me

## Requirements

- macOS
- Python 3.9 or newer, with sqlite3
- T3 Code running, with at least one provider signed in and the `t3` command installed. See [T3 Code setup](AGENTS.md#t3-code-setup).
- Your own Grok Bot

## What it sends

Each notification contains the thread ID, thread title, status, event time, and machine name. It does not send messages, prompts, code, file contents, or other thread content. Thread titles can still show what you are working on.

Notifications go only to the webhook URL you provide, authenticated with that routine's key. The key is stored in `~/.t3-wake/secret`, readable only by you.

## Limits

- The Mac must be awake and T3 Code must be running. The watcher checks for changes every two seconds.
- T3 Code has no command to list projects, so the watcher reads only project IDs and titles from T3's local database, opened read-only. A T3 update that changes this database could break the watcher.
- Needs-input notifications have not been confirmed with a real provider.
- Start at login writes a launchd item. Starting through launchd has not been verified.
- Events missed while the watcher is stopped, and failed webhook deliveries, are not retried.

See [AGENTS.md](AGENTS.md) for setup.

## Development

Run `python3 -B t3/tests/test_setup.py`. The tests use a fake T3 installation and a local webhook.
