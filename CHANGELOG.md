# Changelog

Each version has a git tag with the same number, such as `v0.0.1`.

## 0.0.1

First public version, for T3 Code on macOS.

- Wakes a Grok Bot when a thread finishes, fails, or needs an answer.
- Sends each event to the one bot that owns the project's repo, with an optional fallback bot.
- Runs under launchd, with start at login as a choice.
- Shows its version with `grok-bot-wake --version` and in `grok-bot-wake status`.
- Moves installations from `~/.t3-wake` and keeps their keys.
