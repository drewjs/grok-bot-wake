# grok-bot-wake

Tools that wake your own Grok Bot when an AI coding app needs attention.

T3 Code is the first source. A watcher on your computer notices when a T3 thread finishes, fails, or needs input, then sends a short notification to a webhook routine in Grok Bot. It works with any T3 Code provider because it watches T3's thread status.

Claude (desktop or cloud) is planned as a later source.

To set it up, paste this to your agent:

> Read https://github.com/drewjs/grok-bot-wake and set this up for me

## What it sends

Each notification contains the thread ID, thread title, status, event time, and machine name. It does not send messages, prompts, code, file contents, or other thread content. Thread titles can still show what you are working on.

Notifications go only to the webhook URL you provide, authenticated with that routine's key. For T3 Code, the key is stored locally in `~/.t3-wake/secret`, readable only by you.

## Limits

- The computer must be awake and T3 Code must be running. The watcher checks for changes every two seconds.
- T3 Code has no command to list projects, so the watcher reads only project IDs and titles from T3's local database, opened read-only. A T3 update that changes this database could break it.
- Completion and failure notifications have been tested with real threads. Needs-input notifications have only been tested with simulated data.
- This version passed a macOS trial on Python 3.9.6 with real T3 Code for the check step and a local fake webhook: install, hidden key prompt, test, status, stop, start, uninstall, and all eight test groups. The login plist passes `plutil`. Starting at login through launchd has not been tested.
- Start at login is supported on macOS only. On Linux, start the watcher manually after rebooting.
- Events missed while the watcher is stopped and failed webhook deliveries are not retried.

See [AGENTS.md](AGENTS.md) for setup.

## Development

Run `python3 -B t3/tests/test_setup.py`. The tests use a fake T3 installation and a local webhook.
