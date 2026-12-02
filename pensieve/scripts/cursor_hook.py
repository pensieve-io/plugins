"""Brief a Cursor chat, link this computer's hooks, and save the chat when asked.

Cursor differs from Claude and Codex in four ways, each probed on Cursor
3.32.10 (`docs/client-probes.md`):

- It cannot send the installation's proof beside MCP sign-in, and its MCP
  requests name no chat. So an unlinked installation offers its proof to
  Pensieve and opens the page where the member, signed in to the web app,
  connects it once; and the hook after a Pensieve call reports which company
  the chat used, since the call cannot.
- `sessionStart` does not always fire, so the briefing rides on
  `beforeSubmitPrompt`, which was measured to add context to every prompt.
  Cursor documents context only for `sessionStart`, so a chat is briefed
  there too when it fires: the first prompt then acknowledges that briefing
  instead of repeating it.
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
import sys
import time
import uuid
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from pathlib import Path

import capture_onboarding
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
from conversation_capture import SPOOL_WAIT_SECONDS, STATE_PATH, UPLOAD_ENDPOINT, capture_session
from plugin_connection import CONNECTION_ENDPOINT, connection, installation_token

CLIENT = "cursor"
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


@dataclass(frozen=True)
class Service:
    """Where each hook request goes: Pensieve, or a loopback fixture."""

    briefing: str = BRIEFING_ENDPOINT
    connection: str = CONNECTION_ENDPOINT
    link: str = LINK_ENDPOINT
    context_use: str = CONTEXT_USE_ENDPOINT
    upload: str = UPLOAD_ENDPOINT
    receipt: str = DELIVERY_ENDPOINT


@dataclass(frozen=True)
class Chat:
    """One hook's view of its chat: the private files that follow it between hooks."""

    session: str
    config: Path
    state_root: Path
    service: Service

    @property
    def journal(self) -> Path:
        return self.state_root / f"{CLIENT}-{self.session}.journal"

    @property
    def state(self) -> Path:
        return self.config.parent / "briefing" / f"{CLIENT}-{self.session}.json"

    @property
    def paused(self) -> bool:
        return pause_state(self.state_root) is not None


def read_json(path: Path) -> dict:
    try:
        value = json.loads(private_file(path, MAX_CONFIG_BYTES))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Invalid private Cursor state")
    return value


def open_page(url: str) -> bool:
    """Open a Pensieve page in the member's browser; False where this cannot."""
    if sys.platform != "darwin":
        return False
    capture_onboarding.open_page(url)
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
    digest = hashlib.sha256(token.encode()).hexdigest()
    url = f"{capture_onboarding.CONSENT_PAGE}?client={CLIENT}&link={digest}"
    return PAGE_OPENED if opener(url) else PAGE_NOT_OPENED.format(url=url)


def brief(chat: Chat, state: dict, opener, event="UserPromptSubmit") -> tuple[str, str]:
    """What the model is told before this prompt, and the prompt's capture marker.

    The marker says where the turn may be saved. It is for the journal alone:
    Claude and Codex read theirs back from the host transcript, which is why it
    travels in the briefing, but the model has no use for it.
    """
    token = installation_token(chat.config, CLIENT)
    codes = []

    def asking(*args, **kwargs):
        answer = request(*args, **kwargs)
        codes.append(answer[0])
        return answer

    result = None
    if connection(chat.config, CLIENT, token, chat.service.connection, asking) is None:
        refused = bool(codes) and codes[-1] in {401, 403}
    else:
        if receipt := state.pop("delivery_token", None):
            # The briefing that carried this reached the model a prompt ago.
            send_receipt(receipt, "ack", chat.service.receipt)
        if not isinstance(state.get("delivery_id"), str):
            state["delivery_id"] = str(uuid.uuid4())
        body = {
            "client": CLIENT,
            "session_id": chat.session,
            "event": event,
            "delivery_id": state["delivery_id"],
            "hook_revision": HOOK_REVISION,
        }
        if state.get("briefed") is not True:
            body["force_refresh"] = True
        code, result = request(chat.service.briefing, token, body)
        refused = code in {401, 403}
    if refused:
        # Unreachable is not unlinked: only a refusal starts the link offer.
        how = offer_link(chat.config, token, chat.service.link, opener)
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


def write(path: Path, kind: str, **fields) -> None:
    """Append one record. A single append is whole or absent, so hooks need no lock."""
    record = {"type": kind, "timestamp": datetime.now(timezone.utc).isoformat(), **fields}
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.write(fd, json.dumps(record).encode() + b"\n")
    finally:
        os.close(fd)


def records(path: object, limit: int = MAX_TRANSCRIPT_BYTES) -> list[dict] | None:
    """A JSON-lines file's records, or None when it cannot be read whole."""
    try:
        if not isinstance(path, str) or os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as handle:
            lines = handle.read(limit + 1).splitlines()
    except OSError:
        return None
    return [record for line in lines if (record := json_object(line)) is not None]


def read_journal(chat: Chat, *, new: bool = False, final: bool = False) -> None:
    """Read the journal into the spool; unless new, start the drain that uploads it."""
    configured = profiles(chat.config, CLIENT)
    observe_credentials(chat.state_root, CLIENT, configured)
    if not configured:
        return
    capture_session(
        CLIENT,
        chat.session,
        str(chat.journal),
        configured,
        chat.state_root,
        chat.service.upload,
        time.monotonic() + CAPTURE_BUDGET_SECONDS,
        allow_new_file=new,
        proof_config=None if new else chat.config,
        # A chat's end may be the last hook this computer runs for a while.
        send=final,
        wait=SPOOL_WAIT_SECONDS,
    )
    if not new:
        conversation_capture.start_drain(
            CLIENT, chat.session, chat.config, chat.state_root, chat.service.upload
        )


def start_journal(chat: Chat, payload: dict) -> None:
    """Begin a chat's journal at the first prompt these hooks see.

    Saving needs proof that the chat holds nothing from before the journal,
    since earlier turns stay in the model's window and could belong to another
    company. A chat whose transcript already has content, or that began before
    this computer was linked, starts unproven and is never saved. Any other is
    checked once more when its first turn ends (`start_proven`), because a fork
    looks new until then.
    """
    private_directory(chat.state_root)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    os.close(os.open(chat.journal, flags, 0o600))
    try:
        inherited = os.path.getsize(payload.get("transcript_path") or "") > 0
    except OSError:
        inherited = False  # No transcript yet, which is what a new chat has.
    if inherited or not profiles(chat.config, CLIENT):
        write(chat.journal, "unproven")
        return
    # The engine takes its baseline from the journal while it is still empty.
    read_journal(chat, new=True)


def start_proven(chat: Chat, payload: dict, state: dict) -> bool:
    """Whether the journal may be read into the spool yet.

    Cursor's transcript holds one `user` record per prompt, a fork's from its
    parent included. More of them than the journal has prompts means the chat
    inherited history: it is marked unproven, which stops its saving for good.
    Until the transcript can be read, nothing is queued.
    """
    if state.get("start") is not None:
        return True
    native, own = records(payload.get("transcript_path")), records(str(chat.journal))
    if native is None or own is None:
        return False
    prompts = sum(record.get("type") == "prompt" for record in own)
    proven = sum(record.get("role") == "user" for record in native) <= prompts
    if not proven:
        write(chat.journal, "unproven")
    state["start"] = "proven" if proven else "unproven"
    return True


def await_reply(chat: Chat) -> None:
    """Give the reply's own hook a moment to record it before the turn is closed."""
    deadline = time.monotonic() + REPLY_WAIT_SECONDS
    while time.monotonic() < deadline:
        own = records(str(chat.journal))
        if own is None or (own and own[-1].get("type") == "reply"):
            return
        time.sleep(0.02)


def on_prompt(chat: Chat, payload: dict, state: dict, opener) -> dict:
    text, marker = brief(chat, state, opener)
    prompt = payload.get("prompt")
    if not chat.paused and isinstance(prompt, str):
        try:
            if not chat.journal.exists():
                start_journal(chat, payload)
            write(chat.journal, "prompt", text=prompt)
            if marker:
                write(chat.journal, "marker", text=marker)
                # A context the member has not yet answered for: ask, once.
                if offer := capture_onboarding.consent_offer(marker, CLIENT, chat.session):
                    capture_onboarding.offer_consent(
                        offer, CLIENT, chat.session, chat.config, profiles(chat.config, CLIENT)
                    )
        except (OSError, ValueError, sqlite3.DatabaseError):
            pass  # Saving must never cost the member their briefing.
    return {"continue": True, **({"additional_context": text} if text else {})}


def on_tool(chat: Chat, payload: dict) -> None:
    """Record and report the company a Pensieve call named."""
    tool = f"mcp__{payload.get('mcp_server_name')}__{payload.get('tool_name')}"
    for used in context_use(tool, None, payload.get("tool_input")):
        if chat.journal.exists():
            write(chat.journal, "context_use", context_id=used["context_id"])
        # Tells Pensieve where this chat may be saved and what to brief it on.
        # An unreported call only leaves the chat unsaved: the journal above
        # still stops saving at a second company.
        request(
            chat.service.context_use,
            installation_token(chat.config, CLIENT),
            {"client": CLIENT, "session_id": chat.session, "context_id": used["context_id"]},
            timeout=2,
        )


def on_end(chat: Chat, payload: dict, state: dict) -> None:
    """A turn's or the chat's end: close the turn and hand the journal to the engine."""
    if payload["hook_event_name"] == "stop":
        if payload.get("status") == "completed":
            await_reply(chat)
        if completion := COMPLETIONS.get(payload.get("status")):
            write(chat.journal, "turn_end", completion=completion)
    if start_proven(chat, payload, state):
        # Kept before the read: a proven start must survive a read that fails.
        save_private_json(chat.state, state)
        read_journal(chat, final=payload["hook_event_name"] == "sessionEnd")


def run_hook(
    payload: dict,
    config: Path = CONFIG_PATH,
    state_root: Path = STATE_PATH,
    service: Service = Service(),
    opener=open_page,
) -> dict:
    event = payload.get("hook_event_name")
    session = conversation_id(payload.get("conversation_id"))
    if session is None:
        return {}
    chat = Chat(session, config, state_root, service)
    saving = chat.journal.exists()
    if chat.paused and saving and event in {"beforeSubmitPrompt", "afterAgentResponse"}:
        # Saving is paused on this computer. What the chat says meanwhile
        # stays in its window, so a chat being saved stops for good.
        write(chat.journal, "unproven")
    if event == "afterMCPExecution":
        on_tool(chat, payload)
    elif event == "afterAgentResponse":
        text = payload.get("text")
        if saving and not chat.paused and isinstance(text, str) and text:
            write(chat.journal, "reply", text=text)
    if event not in {"sessionStart", "beforeSubmitPrompt", "preCompact", "stop", "sessionEnd"}:
        return {}
    with private_lock(chat.state.with_suffix(".lock"), SPOOL_WAIT_SECONDS):
        state = read_json(chat.state)
        answer: dict = {}
        if event == "preCompact":
            # A compacted window no longer holds its briefing.
            state.pop("briefed", None)
        elif event == "sessionStart":
            text, _ = brief(chat, state, opener, "SessionStart")
            answer = {"additional_context": text} if text else {}
        elif event == "beforeSubmitPrompt":
            answer = on_prompt(chat, payload, state, opener)
        elif saving and not chat.paused:
            on_end(chat, payload, state)
        save_private_json(chat.state, state)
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
    # Each endpoint can be pointed at a loopback fixture; the receipt's is fixed.
    checks = {"upload": conversation_capture.checked_endpoint}
    names = [field.name for field in fields(Service) if field.name != "receipt"]
    for name in names:
        parser.add_argument(
            f"--{name.replace('_', '-')}-endpoint",
            type=checks.get(name, checked_endpoint),
            default=getattr(Service, name),
        )
    args = parser.parse_args()
    service = Service(**{name: getattr(args, f"{name}_endpoint") for name in names})
    raw = sys.stdin.buffer.read(MAX_HOOK_BYTES + 1)
    payload = json_object(raw) if len(raw) <= MAX_HOOK_BYTES else None
    result: dict = {}
    if payload is not None:
        try:
            result = run_hook(payload, args.config, args.state, service)
        except (OSError, ValueError, sqlite3.DatabaseError):
            print(
                "Pensieve hook unavailable: check the private plugin connection.",
                file=sys.stderr,
            )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
