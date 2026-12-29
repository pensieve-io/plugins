"""Native host decoding into one visible-event and attribution contract.

Adapter state contains native call/turn bookkeeping only. It never chooses a
capture scope, file cursor, consent interval or upload batch.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Literal, TypedDict
from urllib.parse import parse_qs, urlsplit

from context_receipt import accepted_contexts, conversation_id


class EventFields(TypedDict, total=False):
    content: str
    native_turn_id: str | None
    tool_call_id: str | None
    tool_name: str
    completion: Literal["completed", "interrupted", "failed"]
    marker: dict
    context_id: int
    truncated: bool
    scheduled: bool


class CaptureEvent(EventFields):
    kind: Literal[
        "user",
        "mid_run",  # Saved as `user`: a member's words that open no turn.
        "assistant",
        "tool_call",
        "tool_result",
        "turn_end",
        "attribution",
        "unknown_boundary",
        "context_use",
    ]


CONTEXT_MARKER = re.compile(r"<!-- pensieve-capture-context (\{[^\r\n]*?\}) -->")
CONSENT_MARKER = re.compile(r"<!-- pensieve-capture-consent (\{[^\r\n]*?\}) -->")
# The retired briefing tool, still excluded if an old server exposes it.
HOOK_TOOL_NAMES = {
    "mcp__pensieve__context_briefing",
    "mcp__plugin_pensieve_pensieve__context_briefing",
    "mcp__plugin:pensieve:pensieve__context_briefing",
}
# Pensieve's company tools. Under any server name they count as exposure when
# they name a context: a false match only stops capture, the safe direction.
COMPANY_TOOLS = {
    "search",
    "read",
    "get_tree",
    "list_trees",
    "info",
    "search_changes",
    "read_change",
    "save_data",
    "create_node",
    "edit_node",
    "suggest",
    "change_topic",
    "change_group",
    "change_member_access",
    "triage",
    "create_page",
    "edit_page",
    "delete_page",
    "move_page",
    "merge_pages",
    "set_lock",
}


def sharing_choice(text: str, marker: dict) -> str | None:
    """The member's sharing choice for the marker's company, if the same hook stated it."""
    matches = CONSENT_MARKER.findall(text)
    if len(matches) != 1:
        return None
    try:
        consent = json.loads(matches[0])
    except ValueError:
        return None
    if not isinstance(consent, dict) or any(
        consent.get(field) != marker[field]
        for field in ("user_id", "client", "context_id", "conversation_id")
    ):
        return None
    status = consent.get("status")
    return status if status in {"approved", "declined", "unknown"} else None


def parse_marker(text: str, client: str, session: str) -> dict | None:
    matches = CONTEXT_MARKER.findall(text)
    if len(matches) != 1:
        return None
    try:
        marker = json.loads(matches[0])
    except ValueError:
        return None
    if not isinstance(marker, dict) or set(marker) != {
        "v",
        "capture_generation",
        "kind",
        "user_id",
        "client",
        "conversation_id",
        "context_id",
        "turn_id",
    }:
        return None
    context, turn = marker["context_id"], marker["turn_id"]
    if (
        marker["v"] != 2
        or (
            marker["capture_generation"] is not None
            and conversation_id(marker["capture_generation"]) is None
        )
        or marker["kind"] != "prompt"
        or marker["client"] != client
        or conversation_id(marker["conversation_id"]) != session
        or conversation_id(marker["user_id"]) is None
        or (context is not None and (type(context) is not int or context <= 0))
        or (turn is not None and (not isinstance(turn, str) or not 0 < len(turn) <= 255))
    ):
        return None
    return marker


def marker_from_text(text: str, client: str, session: str) -> dict | None:
    """A turn's marker, with the sharing choice stated beside it, from one hook's text."""
    marker = parse_marker(text, client, session)
    # The choice only decides whether an unshared turn may wait; it is never an
    # upload scope, which stays the marker's own generation.
    return dict(marker, consent=sharing_choice(text, marker)) if marker else None


# The service hosts PNG, JPEG, GIF and WebP up to this size; anything else
# keeps the omission notice rather than naming bytes it would refuse.
IMAGE_MAX_BYTES = 8 * 1024 * 1024
IMAGE_REFERENCE = re.compile(r"!\[image\]\(pensieve-image:([0-9a-f]{64})\)")


def image_bytes(item: dict) -> bytes | None:
    """The bytes of one image a member put in a prompt, in either host's shape."""
    kind, data = item.get("type"), None
    try:
        if kind == "image" and isinstance(item.get("source"), dict):
            if item["source"].get("type") == "base64":
                data = base64.b64decode(item["source"].get("data") or "", validate=True)
        elif kind == "input_image" and isinstance(item.get("image_url"), str):
            header, _, encoded_image = item["image_url"].partition(";base64,")
            if header.startswith("data:image/"):
                data = base64.b64decode(encoded_image, validate=True)
        elif kind == "local_image" and isinstance(item.get("path"), str):
            path = Path(item["path"])
            if path.is_file() and path.stat().st_size <= IMAGE_MAX_BYTES:
                data = path.read_bytes()
    except (OSError, ValueError, binascii.Error):
        return None
    if (
        data
        and len(data) <= IMAGE_MAX_BYTES
        and (
            data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
            or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        )
    ):
        return data
    return None


def mid_run_message(record: dict) -> dict | None:
    """The message a member sent while Claude worked and the running turn took in.

    Claude writes it as an attachment, not a user record. A subagent's report
    and a background task's notice take the same shape, so only a prompt whose
    origin is a person counts.
    """
    queued = record.get("attachment") if record.get("type") == "attachment" else None
    if (
        isinstance(queued, dict)
        and queued.get("type") == "queued_command"
        and queued.get("commandMode") == "prompt"
        and isinstance(queued.get("origin"), dict)
        and queued["origin"].get("kind") == "human"
    ):
        return queued
    return None


def prompt_images(record: dict, client: str) -> dict[str, bytes]:
    """Each image in a prompt record by the digest its saved text names it by."""
    holder = record.get("message") if client == "claude" else record.get("payload")
    if client == "codex" and isinstance(holder, dict):
        holder = holder.get("item")
    content = holder.get("content") if isinstance(holder, dict) else None
    if client == "claude" and (queued := mid_run_message(record)):
        content = queued.get("prompt")
    images = {}
    for item in content if isinstance(content, list) else []:
        data = image_bytes(item) if isinstance(item, dict) else None
        if data is not None:
            images[hashlib.sha256(data).hexdigest()] = data
    return images


def visible_text(content: object, *, images: bool = False, paste_ids: object = None) -> str:
    """Visible text; `images` names a prompt's images where they sat.

    A named image is uploaded once its prompt is saved. Images anywhere else,
    and every other attachment, keep the omission notice.

    Claude Code leaves `[Image #N]` in the text where an image was pasted and
    puts the image itself after the text, its number in the record's
    `imagePasteIds` (`paste_ids`). A named image takes its placeholder's place;
    one with no placeholder stays where its block sat.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    numbers = iter(paste_ids if isinstance(paste_ids, list) else ())
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") in {"text", "input_text", "output_text"} and isinstance(
            item.get("text"), str
        ):
            parts.append(item["text"])
        elif item.get("type") in {
            "image",
            "input_image",
            "local_image",
            "image_url",
            "document",
            "audio",
        }:
            # Every pasted image has a number, whether or not it can be named.
            number = next(numbers, None) if item.get("type") == "image" else None
            data = image_bytes(item) if images else None
            if data is None:
                parts.append("[Attachment omitted; original remains in the host conversation]")
                continue
            name = f"![image](pensieve-image:{hashlib.sha256(data).hexdigest()})"
            placeholder = f"[Image #{number}]"
            at = next((i for i, part in enumerate(parts) if placeholder in part), None)
            if at is None:
                parts.append(name)
            else:
                parts[at] = parts[at].replace(placeholder, name, 1)
    return "\n".join(parts)


def tool_call(name: str, call_id: object, source: dict, input_field: str) -> dict:
    """Keep input in the bounded/redacted body, and only its name in metadata.

    A missing input remains a legacy name-only call; an explicitly empty input
    is still captured. Never derive inputs from results or completion-only events.
    """
    event = {"kind": "tool_call", "content": name[:255], "tool_call_id": call_id}
    if input_field in source and capture_id(name[:255]):
        value = source[input_field]
        if input_field == "arguments" and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        event["content"] = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
        )
        event["tool_name"] = name[:255]
    return event


def aware_time(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                return parsed
        except ValueError:
            pass
    return None


def is_code_mode_tool(name: object, namespace: object) -> bool:
    return isinstance(name, str) and name in {"exec", "wait"} and namespace in {None, "functions"}


def is_hook_tool(name: object, namespace: object = None) -> bool:
    return isinstance(name, str) and (
        name in HOOK_TOOL_NAMES or (name == "context_briefing" and namespace == "mcp__pensieve")
    )


def mcp_tool(name: object, namespace: object) -> tuple[str, str] | None:
    """Split `mcp__<server>__<tool>`, or a Codex `mcp__<server>` namespace and its tool."""
    if not isinstance(name, str):
        return None
    if isinstance(namespace, str) and namespace.startswith("mcp__"):
        return namespace.removeprefix("mcp__"), name.removeprefix(namespace + "__")
    server, _, tool = name.removeprefix("mcp__").rpartition("__")
    return (server, tool) if name.startswith("mcp__") and server else None


# Mirror shared/graph_references.py for reads that omit context_id.
REFERENCE_PATH = re.compile(
    r"/r/([1-9]\d*)/(?:"
    r"(page|data|decision|action|goal|correction|transcript)/[1-9]\d*"
    r"|(?i:conversation/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?:/turn/[1-9]\d*)?))"
)


def reference_context(identifier: object) -> int | None:
    """The company named by a read's canonical production Pensieve links.

    Mirrors the server's implicit read routing: every reference must be a
    canonical link to the same context. This observes exposure only; it never
    establishes the identity or authority of an MCP connection.
    """
    references = identifier if isinstance(identifier, list) else [identifier]
    contexts = set()
    for reference in references:
        if not isinstance(reference, str):
            return None
        try:
            url = urlsplit(reference.strip())
            if (
                url.scheme != "https"
                or url.hostname != "app.pensieve.uk"
                or url.port not in {None, 443}
                or url.username is not None
                or url.password is not None
                or url.fragment
            ):
                return None
            match = REFERENCE_PATH.fullmatch(url.path)
            if match is None:
                return None
            query = (
                parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
                if url.query
                else {}
            )
            if query and (
                set(query) != {"anchor"}
                or len(query["anchor"]) != 1
                or match[2] not in {"data", "transcript"}
                or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", query["anchor"][0])
            ):
                return None
            contexts.add(int(match[1]))
        except ValueError:
            return None
    return contexts.pop() if len(contexts) == 1 else None


def context_use(name: object, namespace: object, arguments: object) -> list[CaptureEvent]:
    """A Pensieve call that names its context, wherever the call was routed.

    Tools route by an explicit context_id or a read's canonical links. The
    server records only calls it can tie to
    this conversation; this also catches the rest: a hook that failed open, a
    connection the hook does not bind, or Pensieve under another server name.
    Capture state stops on a second context; nothing else is inferred.
    """
    call = mcp_tool(name, namespace)
    if call is None:
        return []
    server, tool = call
    # A managed connector's provider is explicit. An arbitrary MCP alias
    # isn't proof of a different provider (desktop connectors can be opaque).
    if server.startswith("codex_apps__") and "pensieve" not in server.casefold():
        return []
    if "pensieve" not in server.casefold() and tool not in COMPANY_TOOLS:
        return []
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return []
    if tool == "list_contexts" or (
        tool == "info" and not (isinstance(arguments, dict) and arguments.get("inspect"))
    ):
        return []
    context = arguments.get("context_id") if isinstance(arguments, dict) else None
    if context is None and tool == "read" and isinstance(arguments, dict):
        context = reference_context(arguments.get("identifier"))
    if type(context) is not int or context <= 0:
        return []
    return [{"kind": "context_use", "context_id": context}]


def claude_call_contexts(record: dict, session: str) -> list[int]:
    """Companies one Claude record's Pensieve calls name, a subagent's included.

    Subagent records carry their parent conversation's session id. They are never
    captured, but their results return to it, so their company use counts too.
    """
    message = record.get("message")
    if (
        record.get("sessionId") != session
        or record.get("type") != "assistant"
        or not isinstance(message, dict)
        or not isinstance(message.get("content"), list)
    ):
        return []
    return [
        event["context_id"]
        for item in message["content"]
        if isinstance(item, dict) and item.get("type") == "tool_use"
        if not is_hook_tool(item.get("name"))
        for event in context_use(item.get("name"), None, item.get("input"))
    ]


def capture_id(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 255 and not re.search(r"[\s\x00]", value):
        return value
    return None


def prompt(state: dict, content: str, native_turn_id: str | None) -> CaptureEvent:
    state.pop("pending_turn_id", None)
    state["claude_end_turn"] = False
    return {"kind": "user", "content": content, "native_turn_id": native_turn_id}


def normalise(
    record: dict, client: str, session: str, state: dict, capture_turn_id: str | None = None
) -> list[CaptureEvent]:
    """Return only allowed visible events and provenance-checked boundaries.

    Source IDs are created by the caller from committed file position, so two
    identical visible messages remain distinct. We never recurse through JSON
    looking for text; reasoning and embedded instruction records stay local.
    """
    result = []
    if client == "claude" and (
        record.get("sessionId") != session or record.get("isSidechain") is not False
    ):
        return result
    if client == "codex" and record.get("type") == "turn_context":
        payload = record.get("payload", {})
        if isinstance(payload, dict) and isinstance(payload.get("turn_id"), str):
            if state.get("turn_id") != payload["turn_id"]:
                state["nested_calls"] = {}
            state["turn_id"] = payload["turn_id"]
            state["pending_turn_id"] = payload["turn_id"]
        return result
    # Context receipts require accepted hook provenance, never text quoted by
    # a user, assistant, tool, hook error, or nested compaction history.
    for text in accepted_contexts(record, session, session, client):
        if marker := marker_from_text(text, client, session):
            result.append({"kind": "attribution", "marker": marker})
    if result:
        return result
    payload = record.get("payload") if client == "codex" else record.get("message")
    if client == "codex":
        if not isinstance(payload, dict):
            return []
        if record.get("type") == "event_msg":
            if payload.get("type") == "task_started":
                if state.get("turn_id") != payload.get("turn_id"):
                    state["nested_calls"] = {}
                state["turn_id"] = capture_id(payload.get("turn_id"))
                state["pending_turn_id"] = state["turn_id"]
            if payload.get("type") == "thread_rolled_back":
                # The discarded suffix remains captured, but is no longer the
                # ancestor of new work. Do not link to its former head.
                return [{"kind": "unknown_boundary"}]
            completion = {"task_complete": "completed", "turn_aborted": "interrupted"}.get(
                payload.get("type")
            )
            if completion and payload.get("turn_id") == capture_turn_id:
                return [{"kind": "turn_end", "content": "", "completion": completion}]
        if record.get("type") == "event_msg" and payload.get("type") == "user_message":
            text = payload.get("message")
            if isinstance(text, str):
                return [prompt(state, text, state.get("pending_turn_id"))]
        if record.get("type") == "event_msg" and payload.get("type") == "item_completed":
            item = payload.get("item")
            if (
                payload.get("thread_id") == session
                and isinstance(item, dict)
                and item.get("type") == "McpToolCall"
                and isinstance(item.get("server"), str)
                and isinstance(item.get("tool"), str)
                and (
                    item.get("status") == "completed"
                    or (
                        item.get("status") == "failed"
                        and (item.get("result") is not None or item.get("error") is not None)
                    )
                )
            ):
                # An empty native failure delivered no company content. Never
                # infer this from a string or ignore a partial result.
                # Context exposure applies to reads as well as writes, even
                # when a code-mode wrapper hid the ordinary invocation record.
                # It needs no turn match: any call in this thread is exposure.
                result.extend(
                    context_use(item["tool"], "mcp__" + item["server"], item.get("arguments"))
                )
            if (
                payload.get("thread_id") == session
                and payload.get("turn_id") == state.get("turn_id")
                and isinstance(item, dict)
                and item.get("type") == "McpToolCall"
                and item.get("server") == "pensieve"
                and item.get("tool")
                in {
                    "create_node",
                    "edit_node",
                    "create_page",
                    "edit_page",
                    "move_page",
                    "merge_pages",
                    "delete_page",
                    "save_data",
                }
                and item.get("status") in {"completed", "failed"}
                and capture_id(item.get("id"))
                and any(call.get("aggregate") for call in state.get("calls", {}).values())
                and item["id"] not in state.get("calls", {})
            ):
                # Native nested calls are emitted at completion, not invocation.
                # Retain identity only: concurrent context switches can make the
                # result belong elsewhere. The server's receipt matching decides
                # whether this call belongs to this captured context.
                seen = state.setdefault("nested_calls", {})
                if seen.get(item["id"]) == state.get("turn_id"):
                    return []
                seen[item["id"]] = state.get("turn_id")
                return [
                    *result,
                    {
                        "kind": "tool_call",
                        "content": "mcp__pensieve__" + item["tool"],
                        "tool_call_id": item["id"],
                    },
                ]
            if (
                payload.get("thread_id") == session
                and isinstance(item, dict)
                and item.get("type") == "UserMessage"
                and isinstance(payload.get("turn_id"), str)
            ):
                state["turn_id"] = payload["turn_id"]
                text = visible_text(item.get("content"), images=True)
                return [prompt(state, text, payload["turn_id"])] if text else []
        if record.get("type") != "response_item":
            return result
        kind = payload.get("type")
        if kind == "message" and payload.get("role") == "assistant":
            if payload.get("channel") not in {None, "commentary", "final"} or payload.get(
                "phase"
            ) not in {None, "commentary", "final_answer", "final"}:
                return []
            text = visible_text(payload.get("content"))
            return [{"kind": "assistant", "content": text}] if text else []
        if kind in {"function_call", "custom_tool_call"}:
            call = payload.get("call_id")
            internal = is_hook_tool(payload.get("name"), payload.get("namespace"))
            if isinstance(call, str):
                state.setdefault("calls", {})[call] = {
                    "internal": internal,
                    "aggregate": is_code_mode_tool(payload.get("name"), payload.get("namespace")),
                }
            if internal:
                return []
            name = payload.get("name")
            field = "arguments" if kind == "function_call" else "input"
            return (
                [
                    *context_use(name, payload.get("namespace"), payload.get(field)),
                    tool_call(name, call, payload, field),
                ]
                if isinstance(name, str)
                else []
            )
        if kind in {"function_call_output", "custom_tool_call_output"}:
            output = payload.get("output")
            text = visible_text(output)
            call = state.setdefault("calls", {}).pop(payload.get("call_id"), {})
            if call.get("internal"):
                return []
            if call.get("aggregate"):
                # One exec/wait result can combine calls to several companies,
                # including concurrent or yielded work. Its text has no single
                # proven company; retain only an omission notice.
                return [
                    {
                        "kind": "tool_result",
                        "tool_call_id": payload.get("call_id"),
                        "content": "[Combined code-mode tool output omitted; original remains in the host conversation]",
                    }
                ]
            if text:
                result.append(
                    {"kind": "tool_result", "content": text, "tool_call_id": payload.get("call_id")}
                )
            return result
        return []
    if (
        record.get("type") == "system"
        and record.get("subtype") == "stop_hook_summary"
        and record.get("stopReason") == ""
        and record.get("preventedContinuation") is False
        and record.get("hookErrors") == []
        and state.get("claude_end_turn")
    ):
        return [{"kind": "turn_end", "content": "", "completion": "completed"}]
    if queued := mid_run_message(record):
        text = visible_text(
            queued.get("prompt"), images=True, paste_ids=queued.get("imagePasteIds")
        )
        if not text:
            return []
        state["mid_run_uuid"] = queued.get("source_uuid")
        return [{"kind": "mid_run", "content": text}]
    if (
        record.get("isMeta") is True
        or record.get("isCompactSummary") is True
        or record.get("isVisibleInTranscriptOnly") is True
        or not isinstance(payload, dict)
    ):
        return []
    kind = record.get("type")
    content = payload.get("content")
    if kind == "assistant" and payload.get("role") == "assistant":
        state["claude_end_turn"] = payload.get("stop_reason") == "end_turn"
        text = visible_text(content)
        if text:
            result.append({"kind": "assistant", "content": text})
        for item in content if isinstance(content, list) else []:
            if isinstance(item, dict) and item.get("type") == "tool_use":
                call, name = item.get("id"), item.get("name")
                if isinstance(call, str) and isinstance(name, str):
                    internal = is_hook_tool(name)
                    state.setdefault("calls", {})[call] = {"internal": internal}
                    if not internal:
                        result.extend(context_use(name, None, item.get("input")))
                        result.append(tool_call(name, call, item, "input"))
        return result
    if kind != "user" or payload.get("role") != "user":
        return []
    blocks = content if isinstance(content, list) else []
    tool_results = [
        item for item in blocks if isinstance(item, dict) and item.get("type") == "tool_result"
    ]
    if not tool_results:
        text = visible_text(content, images=True, paste_ids=record.get("imagePasteIds"))
        if record.get("uuid") and record["uuid"] == state.get("mid_run_uuid"):
            # An interruption can put the last message back to run as a turn of
            # its own, under the same ID. Its words are already saved.
            return [prompt(state, "", record["uuid"])]
        origin = record.get("origin")
        if isinstance(origin, dict) and origin.get("kind") == "task-notification":
            # Nobody typed this, but it starts a model turn with its own hook
            # receipt, so it opens one. A background task's notice stays local;
            # anything else is the instruction a scheduled run began with.
            if text.lstrip().startswith("<task-notification>"):
                return [prompt(state, "", record.get("uuid"))]
            return [{**prompt(state, text, record.get("uuid")), "scheduled": True}]
        if (
            "permissionMode" not in record
            and "promptSource" not in record
            and text.startswith(
                (
                    "<command-name>",
                    "<local-command-stdout>",
                    "<local-command-stderr>",
                    "[Request interrupted by user",
                )
            )
        ):
            # Claude's local /compact and /clear records and its interruption
            # notice are synthetic user messages, not fresh model turns. Match
            # the prefix, not missing provenance alone: an invoked skill
            # (<command-message>) also lacks provenance and opens its turn.
            # Cancelling a still-running Stop hook writes the notice after the
            # next prompt's receipt; reopening the turn there would discard
            # the attributed reply that follows.
            return []
        return [prompt(state, text, record.get("uuid"))] if text else []
    for item in tool_results:
        text = visible_text(item.get("content"))
        call = state.setdefault("calls", {}).pop(item.get("tool_use_id"), {})
        if call.get("internal"):
            continue
        if text:
            result.append(
                {"kind": "tool_result", "content": text, "tool_call_id": item.get("tool_use_id")}
            )
    return result
