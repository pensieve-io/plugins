"""Brief a Cursor conversation, and link this computer's hooks on first use.

Cursor differs from Claude and Codex in three ways, each probed on Cursor
3.32.10 (`docs/client-probes.md`):

- It cannot send the installation's proof beside MCP sign-in, and its MCP
  requests carry no identifier a hook also sees. So an unlinked installation
  offers its proof to Pensieve and opens the page where the member, signed in
  to the web app, connects it once.
- Only `sessionStart` and `postToolUse` can add context. A briefing loads when
  a chat starts; a chat that started before the member connected gets it after
  its next tool call instead.
- Hook output is `{"additional_context": ...}`, not `hookSpecificOutput`.

Conversation saving is not handled here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from capture_config import (
    CONFIG_PATH,
    MAX_CONFIG_BYTES,
    private_file,
    private_lock,
    save_private_json,
)
from context_briefing import (
    BRIEFING_ENDPOINT,
    HOOK_REVISION,
    LINK_ENDPOINT,
    checked_endpoint,
    request,
)
from context_receipt import MAX_INPUT_BYTES, conversation_id, json_object
from plugin_connection import CONNECTION_ENDPOINT, installation_token

CLIENT = "cursor"
LINK_PAGE = "https://app.pensieve.uk/oauth/conversation-capture"
# The page reopens at most this often while the installation stays unlinked:
# a member who closed it is asked again later, never on every chat.
LINK_OFFER_INTERVAL_SECONDS = 600

UNLINKED = (
    "Pensieve's plugin is installed in Cursor, but its hooks are not connected to the "
    "user's Pensieve account on this computer yet, so company context was not loaded "
    "automatically. {how} Pensieve's tools work in the meantime: use them for company "
    "questions as usual."
)
PAGE_OPENED = (
    "A Pensieve page has opened in their browser: tell them to choose Connect Cursor "
    "there, then start a new chat."
)
PAGE_NOT_OPENED = (
    "Tell them to open this page while signed in to Pensieve and choose Connect Cursor, "
    "then start a new chat: {url}"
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


def run_hook(
    payload: dict,
    config: Path = CONFIG_PATH,
    endpoint: str = BRIEFING_ENDPOINT,
    connection_endpoint: str = CONNECTION_ENDPOINT,
    link_endpoint: str = LINK_ENDPOINT,
    opener=open_page,
) -> dict:
    event = payload.get("hook_event_name")
    session = conversation_id(payload.get("conversation_id"))
    if event not in {"sessionStart", "postToolUse"} or session is None:
        return {}
    path = config.parent / "briefing" / f"{CLIENT}-{session}.json"
    with private_lock(path.with_suffix(".lock")):
        state = read_json(path)
        # After a tool call, only a chat that has not been briefed asks again.
        if event == "postToolUse" and state.get("briefed") is True:
            return {}
        token = installation_token(config, CLIENT)
        code, identity = request(connection_endpoint, token, {"client": CLIENT}, timeout=2)
        if code != 200 or not isinstance(identity, dict):
            # Unreachable is not unlinked: only a refusal starts the link offer,
            # and only a new chat announces it.
            if code not in {401, 403} or event != "sessionStart":
                return {}
            how = offer_link(config, token, link_endpoint, opener)
            return {"additional_context": UNLINKED.format(how=how)} if how else {}
        if not isinstance(state.get("delivery_id"), str):
            state["delivery_id"] = str(uuid.uuid4())
        code, result = request(
            endpoint,
            token,
            {
                "client": CLIENT,
                "session_id": session,
                # Cursor refreshes nothing per prompt, so every briefing it
                # asks for is the conversation's opening one.
                "event": "SessionStart",
                "delivery_id": state["delivery_id"],
                "force_refresh": True,
                "hook_revision": HOOK_REVISION,
            },
        )
        output = result.get("hookSpecificOutput") if isinstance(result, dict) else None
        text = output.get("additionalContext") if isinstance(output, dict) else None
        if code != 200 or not isinstance(text, str) or not text:
            return {}
        state["briefed"] = True
        save_private_json(path, state)
        return {"additional_context": text}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("PENSIEVE_CAPTURE_CONFIG", str(CONFIG_PATH))),
    )
    parser.add_argument("--endpoint", type=checked_endpoint, default=BRIEFING_ENDPOINT)
    parser.add_argument("--connection-endpoint", type=checked_endpoint, default=CONNECTION_ENDPOINT)
    parser.add_argument("--link-endpoint", type=checked_endpoint, default=LINK_ENDPOINT)
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    payload = json_object(raw) if len(raw) <= MAX_INPUT_BYTES else None
    result: dict = {}
    if payload is not None:
        try:
            result = run_hook(
                payload, args.config, args.endpoint, args.connection_endpoint, args.link_endpoint
            )
        except (OSError, ValueError):
            print(
                "Pensieve hook unavailable: check the private plugin connection.",
                file=sys.stderr,
            )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
