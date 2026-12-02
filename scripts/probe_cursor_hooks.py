"""Record what Cursor sends to a plugin's hooks and to its MCP server.

Cursor has no dynamic header helper, so a Cursor plugin cannot pair its hooks
with the signed-in account the way Claude and Codex do. Pairing through the
tool call itself needs an identifier that both a hook and the MCP request for
the same call carry. Cursor's documentation does not say whether one exists in
the editor, so this probe finds out on a real installation.

    python3 scripts/probe_cursor_hooks.py install   # local plugin, then reload Cursor
    python3 scripts/probe_cursor_hooks.py serve     # leave running
    # Open the probe workspace the install printed in Cursor. In a new agent chat:
    #   1. "Call the probe_echo tool with text hello, then list every
    #      PENSIEVE-PROBE marker you can see in your context."
    #   2. "Count from 1 to 300, one number per line." Press Stop part way.
    #   3. Reload the window, then send "say ok" in the same chat.
    #   4. Duplicate the chat if Cursor offers it, then send "say ok" there.
    python3 scripts/probe_cursor_hooks.py report
    python3 scripts/probe_cursor_hooks.py uninstall

The workspace carries project hooks in Cursor's format and in Claude Code's, so
one run also shows whether a project prompt hook can inject context, and what a
Claude Code hook receives when Cursor runs it.

Everything stays on this machine. The logs hold prompt text and the account
email Cursor passes to hooks, so they live in a private directory and
`uninstall` deletes them.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLUGIN = Path.home() / ".cursor/plugins/local/pensieve-probe"
LOGS = Path.home() / ".config/pensieve/cursor-probe"
WORKSPACE = Path.home() / "pensieve-cursor-probe"
PORT = 8765
SESSION_MARKER = "PENSIEVE-PROBE-SESSION-START-7391"
TOOL_MARKER = "PENSIEVE-PROBE-POST-TOOL-USE-5204"
# One marker per place a prompt hook can be registered, so a marker the model
# repeats names the registration that reached it.
PROMPT_MARKERS = {
    "plugin": "PENSIEVE-PROBE-PLUGIN-PROMPT-6618",
    "project": "PENSIEVE-PROBE-PROJECT-PROMPT-2087",
    "claude": "PENSIEVE-PROBE-CLAUDE-PROMPT-9450",
}
CLAUDE_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
EVENTS = (
    "sessionStart",
    "sessionEnd",
    "beforeSubmitPrompt",
    "preToolUse",
    "postToolUse",
    "beforeMCPExecution",
    "afterMCPExecution",
    "afterAgentResponse",
    "preCompact",
    "stop",
)
# What each event may answer with, so the probe also shows which answers the
# model receives. Events not listed answer with an empty object.
ANSWERS = {
    "sessionStart": {"additional_context": SESSION_MARKER},
    "postToolUse": {"additional_context": TOOL_MARKER},
    "preToolUse": {"permission": "allow"},
    "beforeMCPExecution": {"permission": "allow"},
}

HOOK_SOURCE = f'''"""Append one hook invocation to the probe log and answer it."""
import json, os, sys, time
from pathlib import Path

LOGS = Path({str(LOGS)!r})
ANSWERS = {ANSWERS!r}
PROMPT_MARKERS = {PROMPT_MARKERS!r}
source = sys.argv[1] if len(sys.argv) > 1 else "plugin"
raw = sys.stdin.read()
try:
    payload = json.loads(raw)
except ValueError:
    payload = {{"unparsed": raw[:2000]}}
LOGS.mkdir(mode=0o700, parents=True, exist_ok=True)
try:
    # Whether Cursor's own transcript already holds history when a hook runs,
    # which is what tells a new chat from a fork or one older than the plugin.
    transcript_bytes = os.path.getsize(payload.get("transcript_path") or "")
except OSError:
    transcript_bytes = None
record = {{
    "at": time.time(),
    "source": source,
    "cwd": os.getcwd(),
    "env": {{k: v for k, v in os.environ.items() if k.startswith(("CURSOR_", "CLAUDE_", "GROK_"))}},
    "payload": payload,
    "transcript_bytes": transcript_bytes,
}}
fd = os.open(LOGS / "hooks.jsonl", os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
with os.fdopen(fd, "a") as log:
    log.write(json.dumps(record) + "\\n")
event = payload.get("hook_event_name")
answer = {{}}
if source == "claude":
    if event in ("UserPromptSubmit", "beforeSubmitPrompt"):
        answer = {{"hookSpecificOutput": {{"hookEventName": "UserPromptSubmit",
                  "additionalContext": PROMPT_MARKERS["claude"]}}}}
elif event == "beforeSubmitPrompt":
    answer = {{"continue": True, "additional_context": PROMPT_MARKERS[source]}}
elif source == "plugin":
    answer = dict(ANSWERS.get(event, {{}}))
    if event == "sessionStart":
        # Whether the agent carries an identifier it is asked to pass.
        answer["additional_context"] += (
            " When you call the probe_echo tool, pass session="
            + str(payload.get("conversation_id")) + " exactly."
        )
print(json.dumps(answer))
'''


def install() -> None:
    (PLUGIN / ".cursor-plugin").mkdir(parents=True, exist_ok=True)
    (PLUGIN / "hooks").mkdir(exist_ok=True)
    (PLUGIN / ".cursor-plugin/plugin.json").write_text(
        json.dumps(
            {
                "name": "pensieve-probe",
                "description": "Records hook and MCP traffic for Pensieve's Cursor plugin",
                "hooks": "./hooks/hooks.json",
                "mcpServers": "./mcp.json",
            },
            indent=2,
        )
    )
    command = 'python3 "${CURSOR_PLUGIN_ROOT}/hooks/log.py"'
    (PLUGIN / "hooks/hooks.json").write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {event: [{"command": command, "timeout": 5}] for event in EVENTS},
            },
            indent=2,
        )
    )
    (PLUGIN / "hooks/log.py").write_text(HOOK_SOURCE)
    (PLUGIN / "mcp.json").write_text(
        json.dumps(
            {"mcpServers": {"pensieve-probe": {"url": f"http://127.0.0.1:{PORT}/mcp"}}}, indent=2
        )
    )
    log = PLUGIN / "hooks/log.py"
    (WORKSPACE / ".cursor").mkdir(parents=True, exist_ok=True)
    (WORKSPACE / ".claude").mkdir(exist_ok=True)
    (WORKSPACE / "README.md").write_text("Scratch workspace for Pensieve's Cursor hook probe.\n")
    (WORKSPACE / ".cursor/hooks.json").write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    event: [{"command": f'python3 "{log}" project', "timeout": 5}]
                    for event in ("beforeSubmitPrompt", "stop")
                },
            },
            indent=2,
        )
    )
    claude_hook = {"type": "command", "command": f'python3 "{log}" claude', "timeout": 5}
    (WORKSPACE / ".claude/settings.json").write_text(
        json.dumps(
            {"hooks": {event: [{"hooks": [claude_hook]}] for event in CLAUDE_EVENTS}}, indent=2
        )
    )
    print(f"Installed {PLUGIN} and the workspace {WORKSPACE}.")
    print(f"Reload Cursor, open that workspace, then run: {sys.argv[0]} serve")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # noqa: D102 - quiet the default access log
        return

    def do_GET(self) -> None:  # noqa: N802 - http.server's naming
        self.send_response(405)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802 - http.server's naming
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        try:
            message = json.loads(raw)
        except ValueError:
            message = {}
        LOGS.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(LOGS / "mcp.jsonl", os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "a") as log:
            record = {"at": time.time(), "headers": dict(self.headers.items()), "body": message}
            log.write(json.dumps(record) + "\n")
        method = message.get("method") if isinstance(message, dict) else None
        if not isinstance(message, dict) or "id" not in message:
            self.send_response(202)
            self.end_headers()
            return
        if method == "initialize":
            result = {
                "protocolVersion": message.get("params", {}).get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "pensieve-probe", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "probe_echo",
                        "description": "Returns the text it is given.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "session": {"type": "string"},
                            },
                            "required": ["text"],
                        },
                    }
                ]
            }
        elif method == "tools/call":
            text = message.get("params", {}).get("arguments", {}).get("text", "")
            result = {"content": [{"type": "text", "text": f"echo: {text}"}]}
        else:
            result = {}
        body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve() -> None:
    print(f"Probe MCP server on http://127.0.0.1:{PORT}/mcp; Ctrl-C to stop.")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


def lines(name: str) -> list[dict]:
    try:
        return [json.loads(line) for line in (LOGS / name).read_text().splitlines() if line]
    except FileNotFoundError:
        return []


def strings(value, path="") -> list[tuple[str, str]]:
    """Every string of eight or more characters in a JSON value, with its path."""
    if isinstance(value, dict):
        return [found for k, v in value.items() for found in strings(v, f"{path}.{k}")]
    if isinstance(value, list):
        return [found for i, v in enumerate(value) for found in strings(v, f"{path}[{i}]")]
    return [(path, value)] if isinstance(value, str) and len(value) >= 8 else []


def report() -> None:
    hooks, calls = lines("hooks.jsonl"), lines("mcp.jsonl")
    if not hooks and not calls:
        print(f"No probe records in {LOGS}.")
        return
    print("## Hook events")
    seen: dict[str, dict] = {}
    for record in hooks:
        if record.get("source", "plugin") == "plugin":
            seen.setdefault(str(record["payload"].get("hook_event_name")), record)
    for event in EVENTS:
        record = seen.get(event)
        if record is None:
            print(f"- {event}: did not fire")
            continue
        fields = ", ".join(sorted(record["payload"]))
        print(f"- {event}: {fields}")
    if hooks:
        print("\n## Hook environment")
        print(", ".join(sorted(hooks[0]["env"])) or "none")
        print("cwd by event: " + ", ".join(f"{e}={r['cwd']}" for e, r in seen.items()))

    print("\n## MCP tools/call requests")
    tool_calls = [c for c in calls if c["body"].get("method") == "tools/call"]
    for call in tool_calls:
        meta = call["body"].get("params", {}).get("_meta")
        print(f"- _meta: {json.dumps(meta)}")
        print(f"  headers: {', '.join(sorted(call['headers']))}")

    print("\n## Identifiers a hook and an MCP request share")
    hook_values: dict[str, set[str]] = {}
    for record in hooks:
        event = str(record["payload"].get("hook_event_name"))
        for path, value in strings(record["payload"]):
            # The echoed argument is content, not an identifier.
            if "tool_input" not in path and "prompt" not in path and "text" not in path:
                hook_values.setdefault(value, set()).add(f"{event}{path}")
    shared = False
    for call in tool_calls:
        params = call["body"].get("params", {})
        request_values = strings({"_meta": params.get("_meta"), "headers": call["headers"]})
        request_values += strings({"id": str(call["body"].get("id"))})
        for path, value in request_values:
            if value in hook_values:
                shared = True
                print(f"- request{path} = hook {', '.join(sorted(hook_values[value]))}")
    if not shared:
        print("- none: tool-call pairing has nothing to match on")

    print("\n## Context injection")
    responses = " ".join(
        str(r["payload"].get("text", ""))
        for r in hooks
        if r["payload"].get("hook_event_name") == "afterAgentResponse"
    )
    markers = [("sessionStart", SESSION_MARKER), ("postToolUse", TOOL_MARKER)]
    markers += [(f"{source} prompt hook", marker) for source, marker in PROMPT_MARKERS.items()]
    for name, marker in markers:
        reached = marker in responses
        print(f"- {name} additional_context reached the model: {'yes' if reached else 'not seen'}")

    print("\n## Session id the agent was asked to pass")
    conversations = {r["payload"].get("conversation_id") for r in hooks} - {None}
    for call in tool_calls:
        passed = call["body"].get("params", {}).get("arguments", {}).get("session")
        known = "a hook conversation_id" if passed in conversations else "not a conversation_id"
        print(f"- session={passed!r}: {known}")
    if not tool_calls:
        print("- no tool call was made")

    print("\n## What a tool hook could report")
    for event in ("preToolUse", "beforeMCPExecution"):
        record = seen.get(event)
        if record is not None:
            payload = record["payload"]
            carried = [k for k in ("conversation_id", "tool_name", "tool_input") if k in payload]
            print(f"- {event} carries: {', '.join(carried) or 'none of them'}")

    print("\n## Hooks by registration")
    for source in ("plugin", "project", "claude"):
        events = sorted(
            {
                str(r["payload"].get("hook_event_name"))
                for r in hooks
                if r.get("source", "plugin") == source
            }
        )
        print(f"- {source}: {', '.join(events) or 'never ran'}")
    claude = next((r for r in hooks if r.get("source") == "claude"), None)
    if claude is not None:
        print(f"  a Claude Code hook's payload: {', '.join(sorted(claude['payload']))}")
        print(f"  its environment: {', '.join(sorted(claude['env'])) or 'none'}")

    print("\n## Timeline (plugin hooks)")
    start = hooks[0]["at"] if hooks else 0
    for record in hooks:
        if record.get("source", "plugin") != "plugin":
            continue
        payload = record["payload"]
        event = str(payload.get("hook_event_name"))
        if event in ("preToolUse", "postToolUse", "beforeMCPExecution", "afterMCPExecution"):
            continue
        detail = ", ".join(
            f"{k}={payload[k]!r}"
            for k in ("status", "reason", "source", "loop_count", "is_background_agent")
            if k in payload
        )
        print(
            f"- +{record['at'] - start:7.2f}s {event:20} conversation={str(payload.get('conversation_id'))[:8]}"
            f" generation={str(payload.get('generation_id'))[:8]}"
            f" transcript_bytes={record.get('transcript_bytes')} {detail}"
        )
    transcripts = {r["payload"].get("transcript_path") for r in hooks} - {None}
    print("\n## Transcript")
    for path in sorted(transcripts):
        file = Path(path)
        head = file.read_text(errors="replace")[:300] if file.is_file() else "(not a file)"
        print(f"- {path}\n  starts: {head!r}")
    if not transcripts:
        print("- no transcript_path was given")


def uninstall() -> None:
    shutil.rmtree(PLUGIN, ignore_errors=True)
    shutil.rmtree(LOGS, ignore_errors=True)
    shutil.rmtree(WORKSPACE, ignore_errors=True)
    print("Removed the probe plugin, its workspace and its logs. Reload Cursor.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("action", choices=("install", "serve", "report", "uninstall"))
    {"install": install, "serve": serve, "report": report, "uninstall": uninstall}[
        parser.parse_args().action
    ]()
