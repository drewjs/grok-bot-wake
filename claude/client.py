#!/usr/bin/env python3
"""Use the Claude bridge from a command line on the same Mac. Requires Python 3.9 or newer."""
import argparse, json, os, sys, urllib.error, urllib.request
from pathlib import Path

FROM_INPUT = ("message", "task")  # read from standard input, so that a shell cannot change the text
USAGE = """Usage: {command} TOOL [--option value ...]

Text for message and task is read from standard input. Quote the end marker, so that the shell leaves the text alone:

{command} start_thread --repo owner/name <<'END_OF_TASK'
Any text, with "quotes", $signs and several lines.
END_OF_TASK

Tools:"""


def fail(message):
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def rpc(method, **params):
    folder = Path(os.path.expanduser(args.dir))
    try:
        port = json.loads((folder / "config.json").read_text()).get("port", 8787)
        token = (folder / "token").read_text().strip()
    except (OSError, ValueError) as e:
        fail(f"Could not read the bridge's settings: {e}")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", body, {
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        # A proxy from the environment would get the token.
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request) as response:
            answer = json.loads(response.read())
    except urllib.error.HTTPError as e:
        fail(f"The bridge answered HTTP {e.code}.")
    except urllib.error.URLError as e:
        fail(f"The bridge is not running ({e.reason}). Start it with: python3 {folder / 'setup.py'} start")
    except (OSError, ValueError) as e:
        fail(f"The bridge gave no clear answer ({type(e).__name__}). Check list_jobs before you try again.")
    if "error" in answer:
        fail(answer["error"]["message"])
    return answer["result"]


def options(tool):
    schema = tool["inputSchema"]
    return [(name, field, name in schema.get("required", [])) for name, field in schema["properties"].items()]


def describe(tool):
    lines = [f"\n{tool['name']}: {tool['description']}"]
    for name, field, required in options(tool):
        where = "standard input" if name in FROM_INPUT else "--" + name.replace("_", "-")
        lines.append(f"  {where}{' (required)' if required else ''} {field.get('description', '')}".rstrip())
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--dir", default="~/.grok-claude")
    parser.add_argument("--command", default=sys.argv[0])
    parser.add_argument("tool", nargs="?")
    args, rest = parser.parse_known_args()
    tools = {tool["name"]: tool for tool in rpc("tools/list")["tools"]}
    if args.tool in (None, "help", "tools"):
        print(USAGE.format(command=args.command))
        print("\n".join(describe(tool) for tool in tools.values()))
        sys.exit(0)
    if args.tool not in tools:
        fail(f"Unknown tool {args.tool}. Use one of: {', '.join(tools)}")
    own = argparse.ArgumentParser(prog=f"{args.command} {args.tool}", usage="%(prog)s [options]" + describe(tools[args.tool]).replace("%", "%%"),
                                  allow_abbrev=False)
    found = options(tools[args.tool])
    for name, _, required in found:
        if name not in FROM_INPUT:
            own.add_argument("--" + name.replace("_", "-"), dest=name, required=required)
    given = {name: value for name, value in vars(own.parse_args(rest)).items() if value is not None}
    for name, _, _ in found:
        if name in FROM_INPUT:
            if sys.stdin.isatty():
                fail(f"Give the {name} on standard input.")
            given[name] = sys.stdin.buffer.read().decode("utf-8", "replace").rstrip("\n")
    result = rpc("tools/call", name=args.tool, arguments=given)
    print("\n".join(part["text"] for part in result["content"]))
    sys.exit(1 if result["isError"] else 0)
