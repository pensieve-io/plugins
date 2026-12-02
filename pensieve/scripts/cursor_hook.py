"""Brief a Cursor chat, link this computer's hooks, and save the chat when asked.

Cursor differs from Claude and Codex in four ways, each probed on Cursor
3.32.10 (`docs/client-probes.md`):

- It cannot send the installation's proof beside MCP sign-in, and its MCP
  requests name no chat. So an unlinked installation offers its proof to
  Pensieve and opens the page where the member, signed in to the web app,
  connects it once; and the hook after a Pensieve call reports which company
  the chat used, since the call cannot.
- `sessionStart` does not always fire, so the briefing rides on
  `beforeSubmitPrompt`, which can add context to every prompt.
- Its transcript file is written late and a fork's opens with a copy of its
  parent's. Saving therefore reads a private journal these hooks write, one
  record per prompt, reply and turn end, through the same capture engine as
  Claude and Codex (`conversation_capture.py`).
- Hook output is `{"additional_context": ...}`, not `hookSpecificOutput`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import conversation_capture
from capture_adapters import CONSENT_MARKER, CONTEXT_MARKER, context_use
from capture_config import (
    CONFIG_PATH,
    MAX_CONFIG_BYTES,
    observe_credentials,
    private_directory,
    private_file,
    private_lock,
    profiles,
    save_private_json,
)
from capture_pause import pause_state
from context_briefing import (
    BRIEFING_ENDPOINT,
    CONTEXT_USE_ENDPOINT,
    HOOK_REVISION,
    LINK_ENDPOINT,
    checked_endpoint,
    request,
)
from context_receipt import DELIVERY_ENDPOINT, MARKER, conversation_id, json_object, send_receipt
from conversation_capture import (
    SPOOL_WAIT_SECONDS,
    STATE_PATH,
    UPLOAD_ENDPOINT,
    capture_session,
)
from conversation_capture import checked_endpoint as checked_upload_endpoint
from plugin_connection import CONNECTION_ENDPOINT, connection, installation_token

CLIENT = "cursor"
LINK_PAGE = "https://app.pensieve.uk/oauth/conversation-capture"
# The page reopens at most this often while the installation stays unlinked:
# a member who closed it is asked again later, never on every prompt.
LINK_OFFER_INTERVAL_SECONDS = 600
# A reply arrives whole in one hook payload, so the bound is a long reply's.
MAX_HOOK_BYTES = 900 * 1024
# Cursor's own transcript is read only to count its prompts (`start_proven`).
MAX_TRANSCRIPT_BYTES = 4 * 1024 * 1024
# `afterAgentResponse` fires about 30 ms before `stop`, as a separate process.
REPLY_WAIT_SECONDS = 0.4
CAPTURE_BUDGET_SECONDS = 2.5
COMPLETIONS = {"completed": "completed", "aborted": "interrupted", "error": "failed"}

UNLINKED = (
    "Pensieve's plugin is installed in Cursor, but its hooks are not connected to the "
    "user's Pensieve account on this computer yet, so company context was not loaded "
    "automatically. {how} Pensieve's tools work in the meantime: use them for company "
    "questions as usual."
)
PAGE_OPENED = (
    "A Pensieve page has opened in their browser: tell them to answer it there, which "
    "connects Cursor whichever answer they give."
)
PAGE_NOT_OPENED = (
    "Tell them to open this page while signed in to Pensieve and answer it, which "
    "connects Cursor whichever answer they give: {url}"
)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(private_file(path, MAX_CONFIG_BYTES))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Invalid private Cursor state")
    return value


def open_page(url: str) -> bool:
    """Open the link page in the member's browser; False where this cannot."""
    if sys.platform != "darwin":
        return False
    subprocess.Popen(
        ["/usr/bin/open", url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return True


def offer_link(config: Path, token: str, link_endpoint: str, opener=open_page) -> str | None:
    """Offer this installation to be linked, and say how the member accepts it.

    The page is given the proof's digest, never the proof: the digest names the
    offer and is useless as a credential.
    """
    path = config.with_name("cursor-link.json")
    with private_lock(path.with_suffix(".lock")):
        if read_json(path).get("retry_at", 0) > time.time():
            return None
        code, _ = request(link_endpoint, token, {"client": CLIENT})
        if code != 204:
            return None
        save_private_json(path, {"retry_at": time.time() + LINK_OFFER_INTERVAL_SECONDS})
    url = f"{LINK_PAGE}?client={CLIENT}&link={hashlib.sha256(token.encode()).hexdigest()}"
    return PAGE_OPENED if opener(url) else PAGE_NOT_OPENED.format(url=url)


def brief(
    session: str,
    state: dict,
    config: Path,
    endpoint: str,
    connection_endpoint: str,
    link_endpoint: str,
    receipt_endpoint: str,
    opener,
) -> tuple[str, str]:
    """What the model is told before this prompt, and the prompt's capture marker.

    The marker says where the turn may be saved. It is for the journal alone:
    Claude and Codex read theirs back from the host transcript, which is why it
    travels in the briefing, but the model has no use for it.
    """
    token = installation_token(config, CLIENT)
    codes = []

    def asking(*args, **kwargs):
        answer = request(*args, **kwargs)
        codes.append(answer[0])
        return answer

    refused = False
    result = None
    if connection(config, CLIENT, token, connection_endpoint, asking) is None:
        refused = bool(codes) and codes[-1] in {401, 403}
    else:
        if receipt := state.pop("delivery_token", None):
            # The briefing that carried this reached the model a prompt ago.
            send_receipt(receipt, "ack", receipt_endpoint)
        if not isinstance(state.get("delivery_id"), str):
            state["delivery_id"] = str(uuid.uuid4())
        body = {
            "client": CLIENT,
            "session_id": session,
            "event": "UserPromptSubmit",
            "delivery_id": state["delivery_id"],
            "hook_revision": HOOK_REVISION,
        }
        if state.get("briefed") is not True:
            body["force_refresh"] = True
        code, result = request(endpoint, token, body)
        refused = code in {401, 403}
    if refused:
        # Unreachable is not unlinked: only a refusal starts the link offer.
        how = offer_link(config, token, link_endpoint, opener)
        return (UNLINKED.format(how=how) if how else ""), ""
    output = result.get("hookSpecificOutput") if isinstance(result, dict) else None
    text = output.get("additionalContext") if isinstance(output, dict) else None
    if not isinstance(text, str):
        return "", ""
    marker = "\n".join(
        match.group(0)
        for pattern in (CONSENT_MARKER, CONTEXT_MARKER)
        for match in pattern.finditer(text)
    )
    if delivery := MARKER.search(text):
        state.update(briefed=True, delivery_token=delivery.group(1))
    for pattern in (CONSENT_MARKER, CONTEXT_MARKER, MARKER):
        text = pattern.sub("", text)
    return text.strip(), marker


def journal_path(state_root: Path, session: str) -> Path:
    return state_root / f"{CLIENT}-{session}.journal"


def write(path: Path, kind: str, **fields) -> None:
    """Append one record. A single append is whole or absent, so hooks need no lock."""
    record = {"type": kind, "timestamp": datetime.now(timezone.utc).isoformat(), **fields}
    flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        os.write(fd, json.dumps(record).encode() + b"\n")
    finally:
        os.close(fd)


def has_content(path: object) -> bool:
    try:
        return isinstance(path, str) and os.path.getsize(path) > 0
    except OSError:
        return False


def records(path: object, limit: int) -> list[dict] | None:
    """A JSON-lines file's records, or None when it cannot be read whole."""
    try:
        if not isinstance(path, str) or os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as handle:
            lines = handle.read(limit + 1).splitlines()
    except OSError:
        return None
    return [record for line in lines if (record := json_object(line)) is not None]


def start_journal(
    path: Path, payload: dict, session: str, configured: dict, state_root: Path, endpoint: str
) -> None:
    """Begin a chat's journal at the first prompt these hooks see.

    Saving needs proof that the chat holds nothing from before the journal,
    since earlier turns stay in the model's window and could belong to another
    company. A chat whose transcript already has content, or that began before
    this computer was linked, starts unproven and is never saved. Any other is
    checked once more when its first turn ends (`start_proven`), because a fork
    looks new until then.
    """
    private_directory(state_root)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(fd)
    if not configured or has_content(payload.get("transcript_path")):
        write(path, "unproven")
        return
    # The engine takes its baseline from the journal while it is still empty.
    capture_session(
        CLIENT,
        session,
        str(path),
        configured,
        state_root,
        endpoint,
        time.monotonic() + CAPTURE_BUDGET_SECONDS,
        allow_new_file=True,
        send=False,
        wait=SPOOL_WAIT_SECONDS,
    )


def start_proven(path: Path, payload: dict, state: dict) -> bool:
    """Whether the journal may be read into the spool yet.

    Cursor's transcript holds one `user` record per prompt, a fork's from its
    parent included. More of them than the journal has prompts means the chat
    inherited history: it is marked unproven, which stops its saving for good.
    Until the transcript can be read, nothing is queued.
    """
    if state.get("start") is not None:
        return True
    native = records(payload.get("transcript_path"), MAX_TRANSCRIPT_BYTES)
    own = records(str(path), MAX_TRANSCRIPT_BYTES)
    if native is None or own is None:
        return False
    prompts = sum(record.get("type") == "prompt" for record in own)
    proven = sum(record.get("role") == "user" for record in native) <= prompts
    if not proven:
        write(path, "unproven")
    state["start"] = "proven" if proven else "unproven"
    return True


def await_reply(path: Path) -> None:
    """Give the reply's own hook a moment to record it before the turn is closed."""
    deadline = time.monotonic() + REPLY_WAIT_SECONDS
    while time.monotonic() < deadline:
        own = records(str(path), MAX_TRANSCRIPT_BYTES)
        if own is None or (own and own[-1].get("type") == "reply"):
            return
        time.sleep(0.02)


def save(path: Path, session: str, config: Path, state_root: Path, endpoint: str, final: bool):
    """Read the journal into the spool and start the drain that uploads it."""
    configured = profiles(config, CLIENT)
    observe_credentials(state_root, CLIENT, configured)
    if not configured:
        return
    capture_session(
        CLIENT,
        session,
        str(path),
        configured,
        state_root,
        endpoint,
        time.monotonic() + CAPTURE_BUDGET_SECONDS,
        proof_config=config,
        # A chat's end may be the last hook this computer runs for a while.
        send=final,
        wait=SPOOL_WAIT_SECONDS,
    )
    conversation_capture.start_drain(CLIENT, session, config, state_root, endpoint)


def run_hook(
    payload: dict,
    config: Path = CONFIG_PATH,
    state_root: Path = STATE_PATH,
    endpoint: str = BRIEFING_ENDPOINT,
    connection_endpoint: str = CONNECTION_ENDPOINT,
    link_endpoint: str = LINK_ENDPOINT,
    context_use_endpoint: str = CONTEXT_USE_ENDPOINT,
    upload_endpoint: str = UPLOAD_ENDPOINT,
    receipt_endpoint: str = DELIVERY_ENDPOINT,
    opener=open_page,
) -> dict:
    event = payload.get("hook_event_name")
    session = conversation_id(payload.get("conversation_id"))
    if session is None:
        return {}
    path = journal_path(state_root, session)
    # Saving is paused on this computer: nothing is written, and a chat already
    # being saved stops, since what it says meanwhile stays in its window.
    paused = pause_state(state_root) is not None
    if paused and path.exists() and event in {"beforeSubmitPrompt", "afterAgentResponse"}:
        write(path, "unproven")
    if event == "afterMCPExecution":
        tool = f"mcp__{payload.get('mcp_server_name')}__{payload.get('tool_name')}"
        for used in context_use(tool, None, payload.get("tool_input")):
            if path.exists():
                write(path, "context_use", context_id=used["context_id"])
            # Tells Pensieve where this chat may be saved and what to brief it
            # on. An unreported call only leaves the chat unsaved: the journal
            # above still stops saving at a second company.
            request(
                context_use_endpoint,
                installation_token(config, CLIENT),
                {"client": CLIENT, "session_id": session, "context_id": used["context_id"]},
                timeout=2,
            )
        return {}
    if event == "afterAgentResponse":
        text = payload.get("text")
        if path.exists() and not paused and isinstance(text, str) and text:
            write(path, "reply", text=text)
        return {}
    state_path = config.parent / "briefing" / f"{CLIENT}-{session}.json"
    if event not in {"beforeSubmitPrompt", "preCompact", "stop", "sessionEnd"}:
        return {}
    with private_lock(state_path.with_suffix(".lock"), SPOOL_WAIT_SECONDS):
        state = read_json(state_path)
        answer: dict = {}
        if event == "preCompact":
            # A compacted window no longer holds its briefing.
            state.pop("briefed", None)
        elif event == "beforeSubmitPrompt":
            text, marker = brief(
                session,
                state,
                config,
                endpoint,
                connection_endpoint,
                link_endpoint,
                receipt_endpoint,
                opener,
            )
            answer = {"continue": True, **({"additional_context": text} if text else {})}
            prompt = payload.get("prompt")
            if not paused and isinstance(prompt, str):
                try:
                    if not path.exists():
                        start_journal(
                            path,
                            payload,
                            session,
                            profiles(config, CLIENT),
                            state_root,
                            upload_endpoint,
                        )
                    write(path, "prompt", text=prompt)
                    if marker:
                        write(path, "marker", text=marker)
                except (OSError, ValueError, sqlite3.DatabaseError):
                    pass  # Saving must never cost the member their briefing.
        elif path.exists() and not paused:
            if event == "stop":
                if payload.get("status") == "completed":
                    await_reply(path)
                completion = COMPLETIONS.get(payload.get("status"))
                if completion:
                    write(path, "turn_end", completion=completion)
            if start_proven(path, payload, state):
                save_private_json(state_path, state)
                save(path, session, config, state_root, upload_endpoint, event == "sessionEnd")
        save_private_json(state_path, state)
        return answer


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("PENSIEVE_CAPTURE_CONFIG", str(CONFIG_PATH))),
    )
    parser.add_argument(
        "--state",
        type=Path,
        default=Path(os.environ.get("PENSIEVE_CAPTURE_STATE", str(STATE_PATH))),
    )
    parser.add_argument("--endpoint", type=checked_endpoint, default=BRIEFING_ENDPOINT)
    parser.add_argument("--connection-endpoint", type=checked_endpoint, default=CONNECTION_ENDPOINT)
    parser.add_argument("--link-endpoint", type=checked_endpoint, default=LINK_ENDPOINT)
    parser.add_argument(
        "--context-use-endpoint", type=checked_endpoint, default=CONTEXT_USE_ENDPOINT
    )
    parser.add_argument("--upload-endpoint", type=checked_upload_endpoint, default=UPLOAD_ENDPOINT)
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(MAX_HOOK_BYTES + 1)
    payload = json_object(raw) if len(raw) <= MAX_HOOK_BYTES else None
    result: dict = {}
    if payload is not None:
        try:
            result = run_hook(
                payload,
                args.config,
                args.state,
                args.endpoint,
                args.connection_endpoint,
                args.link_endpoint,
                args.context_use_endpoint,
                args.upload_endpoint,
            )
        except (OSError, ValueError, sqlite3.DatabaseError):
            print(
                "Pensieve hook unavailable: check the private plugin connection.",
                file=sys.stderr,
            )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
