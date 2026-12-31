# Changelog

Each version has a git tag with the same number, such as `v0.1.0`.

## 0.1.1

- An upgrade no longer sends a test message to every bot. `install` tests only a bot that is new, or that got a new webhook URL or key. To test one bot, use `grok-bot-wake test NAME`.

## 0.1.0

Wake-ups are no longer lost when something goes wrong, and blocked sub-threads are reported.

- Saves each notification before sending it, and tries again for up to 24 hours if the webhook does not accept it.
- Continues after a restart, and reports what happened in the last 24 hours while the watcher was stopped.
- Wakes the bot when a delegated sub-thread waits for an approval, or when its question is still open after 3 minutes.
- Adds `eventId`, `parentThreadId`, and `parentTitle` to notifications. Existing routines keep working. To use the new fields, paste the routine message into each bot again.
- Moves a damaged state file aside and starts fresh, instead of stopping.
- Shows notifications that wait to be sent in `grok-bot-wake status`.

## 0.0.1

First public version, for T3 Code on macOS.

- Wakes a Grok Bot when a thread finishes, fails, or needs an answer.
- Sends each event to the one bot that owns the project's repo, with an optional fallback bot.
- Runs under launchd, with start at login as a choice.
- Shows its version with `grok-bot-wake --version` and in `grok-bot-wake status`.
- Moves installations from `~/.t3-wake` and keeps their keys.
