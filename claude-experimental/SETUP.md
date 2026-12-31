# Set up the Claude bridge

You are an agent that can run commands on the owner's Mac. The bridge lets their Grok Bot start Claude threads, message Claude Projects, and hear back. The [README](README.md) explains it to the owner. The rules in [AGENTS.md](../AGENTS.md) apply.

- New setup: follow the steps below in order.
- The owner already uses the bridge on another Mac: [Move to another Mac](#move-to-another-mac).
- `~/.grok-claude/server.py` exists, so it is already installed here: [Change it](#change-it) or [Troubleshooting](#troubleshooting).

## 1. Check the Mac

```sh
git clone https://github.com/drewjs/grok-bot-wake.git
cd grok-bot-wake
python3 -B claude-experimental/setup.py check
python3 -B claude-experimental/setup.py routine
```

Neither of the last two changes anything. `check` lists what is `MISSING`. `routine` prints a message for Grok Bot that you need in step 2.

## 2. Send the owner one message

Put everything that you need from them in it:

- **What is missing,** and only that:
  - Claude Code: https://code.claude.com/docs/en/setup. Then `claude auth login`, with a claude.ai account.
  - Auto mode as the default. The bridge cannot start threads without it. It is `{"permissions": {"defaultMode": "auto"}}` in `~/.claude/settings.json`, merged with what is there. Say that it applies to all their Claude Code sessions on this Mac. The owner decides and makes the change. If they decline, only messages to Projects and open threads work. Then accept that one `MISSING` line, and in step 5 test with a Project from step 6 instead.
  - A cloud environment. They type `/remote-env` in Claude Code in a terminal and pick one. If there is none, they first create one at https://claude.ai/code, in the environment menu under the message box.
- **How should Grok Bot connect?** Recommend the connector. It works from their phone, and Grok Bot can use only the bridge's tools. It needs a free ngrok account. The alternative is a command on this Mac. It needs no ngrok, but the owner has to let Grok Bot run commands on this Mac.
- **For the connector, if `check` has a note about ngrok:** may you install it, with `brew install ngrok` or, without Homebrew, from https://ngrok.com/download? They sign up at https://dashboard.ngrok.com. When ngrok is installed, they run the `ngrok config add-authtoken` command that the site shows, in their own Terminal.
- **Start at login?** Recommend yes.
- **Which Grok Bot?** The bridge reports to one. The owner pastes the message from `routine` into it, and sends you the webhook URL of the new `claude-wake` routine. The key stays with them until step 4.
- **Which GitHub repo may you use for a test?** Nothing in it is changed. It must be connected to Claude at https://claude.ai/code.

Done when you have the answers and the webhook URL, and `check` exits with 0. For the connector, `check` must also say `ngrok has an account`.

## 3. Install

```sh
python3 -B claude-experimental/setup.py install --non-interactive --webhook "https://example.com/claude-hook" --ngrok --autostart
```

- Use the owner's URL.
- Command on this Mac: `--no-ngrok` instead of `--ngrok`.
- No start at login: `--no-autostart`.
- If `check` said that the port is in use: add `--port` with a free one, such as `8788`.
- If you gave `check` a `--claude` path, give it here too.

Done when it says that the bridge is running, and for the connector also shows the connector address. The clone is no longer needed. If it fails, fix what it names and run the same command again.

## 4. The owner connects both sides

```sh
python3 ~/.grok-claude/setup.py steps
```

This prints the owner's steps, with the real address and host. Pass them on in one message. They connect Grok Bot, then add the webhook key to the same cloud environment that they picked in step 2. In a shared environment, only an organization Owner can add it.

For the connector, the steps include a `copy-key` command that the owner runs in their own Terminal when they reach the header. It puts the value on their clipboard and shows it to nobody. Leave it to them, because copying the address first would overwrite it.

Done when Grok Bot has listed its Claude projects. `No projects connected.` is the right answer in a new setup.

## 5. Test the whole loop

The owner pastes this into Grok Bot, with the repo from step 2:

```text
Use the Claude bridge to start a thread in acme/website: "Change nothing. Report one RESULT with the repo name and the word MANGO." Show me the thread link, and tell me when the result is back.
```

Done when Grok Bot reports MANGO, normally within two minutes. Otherwise see [Troubleshooting](#troubleshooting).

## 6. Connect Claude Projects

Ask whether the owner uses Claude Projects. For each one, ask for a short name and the link to its main conversation, which contains a `session_...` ID. Then run:

```sh
~/.grok-claude/grok-claude add_project --name website --session-id session_example
```

It prints a text that the owner pastes into that Project's instructions. Without it, Claude stops and waits for an approval in the Project. Then the owner asks Grok Bot: `Ask the website project to reply with its name.`

Done when Grok Bot has an answer from each Project.

## 7. Finish

Run `python3 ~/.grok-claude/setup.py status`. Tell the owner, using only what you confirmed:

- What works: threads in any GitHub repo that is connected to Claude, and which Projects are connected.
- The Mac must be awake to send work. Threads that already run continue without it.
- `Grok Bot bridge` in their Claude scheduled tasks belongs to the bridge and should stay.
- To change something, they can ask an agent to read AGENTS.md in this repository again.

## Move to another Mac

One Mac runs the bridge, and that is enough: the threads run in the cloud, and Grok Bot reaches the connector from anywhere. Two bridges at once are not supported, because they would share one scheduled task and one ngrok address. If the owner asks for a second one, suggest a move.

1. On the old Mac, run the commands in this step. If you cannot reach it, give them to the owner. Start with `~/.grok-claude/grok-claude list_jobs`. Wait until no open job matters, because the job list does not move. Note the names and IDs in `~/.grok-claude/projects.json` and `threads.json`, and the `webhookUrl` in `~/.grok-claude/config.json`. Then run `python3 ~/.grok-claude/setup.py uninstall`.
2. On the new Mac, follow the steps above. The routine and the webhook key in Claude are already done, so leave them out of steps 2 and 4. The owner picks the same cloud environment and uses the same ngrok account.
3. The connector's key is new. The owner replaces the Authorization header, and the address if `steps` shows another one.
4. Run `add_project` for each noted Project, and `add_thread` for each noted thread, with the same options. The Projects already have their instructions.

## Change it

`install` with only the options that change keeps the other settings, the key, Projects, and jobs. It restarts the bridge, which takes a few seconds. Get a fresh clone first, because installing also upgrades.

- **Upgrade:** `python3 -B claude-experimental/setup.py install --non-interactive`. Then the owner refreshes the connector in Grok Bot, because its tools may have changed.
- **Switch the connection:** add `--ngrok` or `--no-ngrok`, then do step 4 without the webhook key.
- **Another cloud environment:** add `--environment env_...`. After `/remote-env`, the ID is `remote.defaultEnvironmentId` in `~/.claude/settings.json`. That environment needs the webhook key too.
- **Another Grok Bot:** the new bot gets the message from `routine`. Add `--webhook` with its URL, then do step 4.
- **Start at login:** `python3 ~/.grok-claude/setup.py autostart on` or `off`.
- **Remove:** `python3 ~/.grok-claude/setup.py uninstall`. It keeps settings, keys, and jobs in `~/.grok-claude`. The owner then removes the connector and the `claude-wake` routine in Grok Bot, and `Grok Bot bridge` in Claude.

## Troubleshooting

Start with `python3 ~/.grok-claude/setup.py status`, then `tail -n 20 ~/.grok-claude/server.log`. Each job has a `req_...` ID, in the log and in Grok Bot's messages.

| What you see | What to do |
| --- | --- |
| `Bridge: stopped` or `Tunnel: stopped` | Run `python3 ~/.grok-claude/setup.py start`. It names the cause if it fails. |
| Grok Bot cannot reach the connector | Compare its address with the one in `status`. HTTP 401 means the wrong key: run `copy-key`, and the owner pastes it again. |
| Grok Bot does not know a tool or an option | Its tool list is old. The owner refreshes the connector, or turns it off and on, and starts a new chat. |
| `start failed` with a text about approval | Auto mode is not on. Run `check` from step 1. |
| `start failed: HTTP 403` | Claude has no access to that repo, or its name is wrong. The owner connects it at https://claude.ai/code. |
| `start failed: HTTP 429` | Too many starts in the last hour. Wait, or continue in an open thread. |
| `start unconfirmed` or `delivery unconfirmed` | It may have worked. The owner looks in Claude before anything is sent again. |
| `sent` in the log, but Grok Bot never hears back | Open the thread. HTTP 401 or 403 on its report means that the webhook key is missing or wrong in that cloud environment. A thread keeps the settings that it started with, so test with a new one. If Claude waits for an approval in a Project, its instructions are missing, see step 6. |
| `ngrok already runs for this port` | Ask the owner before you stop it. Then run `start`. |
