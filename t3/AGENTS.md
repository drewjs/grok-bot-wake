# Setting up T3 Code

Follow these steps on the computer where the owner's T3 Code runs. Don't change T3 Code settings or register projects in T3.

Create the Grok Bot routine first, as described in [grokbot.md](../grokbot.md). The routine is named `grok-bot-wake`.

Run the commands below from the repository folder unless a command uses `~/.t3-wake`.

## 1. Check the computer

```sh
python3 -B t3/setup.py check
```

This checks for Python 3.9+ with sqlite3, the T3 Code `t3` command, the running T3 server, and T3's local database. It changes nothing.

- If `t3` isn't found, tell the owner to open T3 Code and install its command-line tool, or pass `--t3 /path/to/t3`.
- If T3's data isn't in `~/.t3`, pass `--t3-home /path/to/.t3`.
- Ask before installing missing software.

## 2. Get the webhook URL

The owner can get the webhook **URL** from the `grok-bot-wake` routine's panel in Grok Bot. Each owner uses their own URL. The same URL can be used on several of that owner's computers, with a different machine name for each.

## 3. Install

Ask the owner whether the watcher should start automatically at login. The default is no. On Linux, automatic start is not supported yet. Also ask for a machine name if they want something other than the computer's hostname.

```sh
python3 -B t3/setup.py install --non-interactive --webhook "https://example.com/your-webhook" --machine "my-computer" --no-autostart
```

Replace the example URL and machine name with the owner's values. Use `--autostart` only if the owner said yes. You may omit `--machine` to use the hostname.

This installs into `~/.t3-wake` and starts one background watcher. Running it again upgrades the installation and keeps the existing settings, key, and logs. Add `--dir /path` to use another folder, and pass that same option to all later commands.

## 4. Have the owner enter the key

Give the owner this command and ask them to run it **themselves in Terminal**:

```sh
python3 ~/.t3-wake/setup.py set-key
```

Tell them to copy the **Webhook key** from their `grok-bot-wake` routine's panel and paste it into the hidden prompt. Never ask for the key in chat, read the key file, copy the key, or print it. Wait until the owner says they have finished. No restart is needed.

## 5. Send a test notification

```sh
python3 ~/.t3-wake/setup.py test
```

The command says whether the webhook accepted it, rejected the key, or couldn't be reached. Confirm with the owner or the routine's activity that Grok Bot received the test.

## 6. Run a real T3 test

Ask the owner before starting a test thread, since it uses their coding provider. In T3 Code, start a Scratch thread titled `t3-wake test` with the message: `Reply with the word done. Do not use tools or change any files.`

When it finishes, check:

```sh
python3 ~/.t3-wake/setup.py status
```

The recent log should show that thread as `completed` and its notification as `HTTP 200`. Confirm that Grok Bot received it. Tell the owner which checks passed and which you couldn't confirm.

## Manage

```sh
python3 ~/.t3-wake/setup.py status
python3 ~/.t3-wake/setup.py stop
python3 ~/.t3-wake/setup.py start
```

Ask the owner before stopping or uninstalling an existing watcher, except when upgrading it as part of a requested setup.

## Uninstall

Ask whether to delete the saved webhook key. Then run one of:

```sh
python3 ~/.t3-wake/setup.py uninstall --non-interactive --keep-key
python3 ~/.t3-wake/setup.py uninstall --non-interactive --delete-key
```

Uninstall stops the watcher and removes the files and login item it created. Leave the `grok-bot-wake` routine in Grok Bot unless the owner asks to delete it, because other computers or sources may still use it.
