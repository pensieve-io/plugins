"""Opt-in visible-conversation capture. Python 3.9+, standard library only.

The host owns its transcript. This helper reads only that supplied file, uses
non-secret authenticated context markers, and uploads with a separately issued
device key with upload authority from a private local config. It never reads MCP/OAuth credentials.
"""

from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import ipaddress
import json
import os
import sqlite3
import stat
import sys
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from capture_adapters import (
    IMAGE_REFERENCE,
    aware_time,
    claude_call_contexts,
    marker_from_text,
    normalise,
    prompt_images,
)
from capture_config import (
    credential_revocations,
    encoded,
    key_for,
    observe_credentials,
    private_directory,
    private_lock,
    profiles,
)
from capture_health import read_health, record_health
from capture_pause import conversation_command, pause_state
from capture_protocol import HEADER, MAX_BATCH_BYTES, MAX_BATCH_EVENTS, VERSION, check
from capture_state import (
    CONTEXT_BOUNDARY_VERSION,
    HELD_MAX_AGE,
    abandon_unmarked,
    apply_item,
    attribute_late,
    block,
    discard_conversation,
    drop_held,
    migrate_state,
    record_context_use,
    scope_revoked,
)
from context_receipt import conversation_id, json_object

UPLOAD_ENDPOINT = "https://mcp.pensieve.uk/hooks/conversations"
CONFIG_PATH = Path.home() / ".config/pensieve/capture.json"
STATE_PATH = Path.home() / ".local/state/pensieve/capture"
MAX_INPUT_BYTES = 65536
MAX_RECORD_BYTES = 1024 * 1024
MAX_SCAN_BYTES = 4 * 1024 * 1024
# A subagent transcript opens with its own uuids and timestamps, so this many
# bytes tell a replacement from the file already read.
SUBAGENT_IDENTITY_BYTES = 4096
MAX_STATE_PAGES = 4096  # 16 MiB with SQLite's 4096-byte pages; never evict an unacked event.
HOST_EVENTS = {"SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"}
# A turn whose briefing failed asks for the marker it missed at each capture
# hook until Pensieve answers. One attempt takes at most this, and half the
# hook's remaining budget, so its uploads still have time.
MARKER_TIMEOUT_SECONDS = 1.0
# Keep a bounded part of Stop available for an overlapping hook or a late native write.
CLAUDE_STOP_WAIT_SECONDS = 0.75


def connect_state(root: Path, client: str, session: str) -> sqlite3.Connection:
    private_directory(root)
    path = root / f"{client}-{session}.sqlite3"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
        ):
            raise ValueError("capture state file must be owned and private (0600)")
    db = sqlite3.connect(path, timeout=0)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA page_size=4096")
    db.execute(f"PRAGMA max_page_count={MAX_STATE_PAGES}")
    db.execute("PRAGMA secure_delete=ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS segments (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, context INTEGER NOT NULL,
            generation TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '', retired INTEGER NOT NULL DEFAULT 0,
            expires_at TEXT);
        CREATE TABLE IF NOT EXISTS events (
            id TEXT PRIMARY KEY, sequence INTEGER NOT NULL, turn_group TEXT,
            segment TEXT, body TEXT NOT NULL, host_timestamp INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS pending_events ON events(segment, sequence);
        CREATE TABLE IF NOT EXISTS batches (
            id TEXT PRIMARY KEY, segment TEXT UNIQUE NOT NULL, body BLOB NOT NULL,
            sha TEXT NOT NULL, event_ids TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS anchors (
            ordinal INTEGER PRIMARY KEY, event_id TEXT NOT NULL, segment TEXT);
        CREATE TABLE IF NOT EXISTS delivery (
            segment TEXT PRIMARY KEY, status TEXT NOT NULL,
            last_attempt_at TEXT NOT NULL, last_saved_at TEXT);
    """)
    return db


def load_state(db: sqlite3.Connection) -> dict:
    row = db.execute("SELECT body FROM state WHERE id=1").fetchone()
    if row is None:
        return {
            "offset": None,
            "sequence": 0,
            "phase": "ready",
            "adapter": {},
            "context_boundary_version": CONTEXT_BOUNDARY_VERSION,
        }
    state = json.loads(row[0])
    if not isinstance(state, dict):
        raise ValueError("Capture state must be an object")
    migrate_state(db, state)
    return state


def save_state(db: sqlite3.Connection, state: dict) -> None:
    db.execute("INSERT OR REPLACE INTO state(id,body) VALUES (1,?)", (encoded(state).decode(),))


def has_prior_history(handle, size: int, client: str, session: str) -> bool:
    """A bounded initial scan must prove there is no inherited company history.

    This is deliberately independent of transcript ownership: copied Claude
    records can still name the parent session. Unknown or oversized baselines
    cannot prove a fresh conversation and are refused.
    """
    if size > MAX_RECORD_BYTES:
        return True
    handle.seek(0)
    adapter = {}
    for line in handle.read(size).splitlines():
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            return True
        if not isinstance(record, dict):
            return True
        if client == "claude":
            if record.get("type") in {"user", "assistant", "attachment"}:
                return True
        else:
            payload = record.get("payload", {})
            if record.get("type") == "compacted":
                return True
            if record.get("type") == "response_item" and isinstance(payload, dict):
                if (
                    payload.get("type") == "additional_tools"
                    and payload.get("role") == "developer"
                    and isinstance(payload.get("tools"), list)
                ):
                    # Codex injects tool definitions before the first turn.
                    # Like its startup instructions, these are not prior work.
                    continue
                metadata = payload.get("internal_chat_message_metadata_passthrough") or {}
                kinds = metadata.get("content_item_kinds", []) if isinstance(metadata, dict) else []
                if payload.get("type") == "message" and payload.get("role") == "user":
                    # Codex labels startup instructions as user messages.
                    if (
                        isinstance(kinds, list)
                        and kinds
                        and all(
                            kind in ("agents_md.instructions", "environments.environment_context")
                            for kind in kinds
                        )
                    ):
                        continue
                    # Desktop can also announce that no page is open before
                    # SessionStart. A selected page or extra text is prior context.
                    if kinds == ["additional_content.codex_apps_open_page"] and payload.get(
                        "content"
                    ) == [
                        {
                            "type": "input_text",
                            "text": '<external_codex_apps_open_page>{"page_id":null}'
                            "</external_codex_apps_open_page>",
                        }
                    ]:
                        continue
                if payload.get("type") != "message" or payload.get("role") not in {
                    "system",
                    "developer",
                }:
                    return True
        if normalise(record, client, session, adapter):
            return True
    return False


def scan(
    db,
    state,
    path: Path,
    client: str,
    session: str,
    configured: dict,
    deadline: float,
    *,
    allow_new_file: bool = False,
    settle=None,
) -> None:
    # Anchors contain identities only and share the spool's size bounds.
    db.execute(
        "DELETE FROM anchors WHERE segment IS NULL AND event_id NOT IN (SELECT id FROM events)"
    )
    db.execute("DELETE FROM anchors WHERE segment IN (SELECT id FROM segments WHERE retired=1)")
    if not path.is_absolute():
        raise ValueError("host transcript path must be absolute")
    if (
        client == "claude"
        and os.environ.get("CLAUDE_CODE_REMOTE") == "true"
        and allow_new_file
        and not configured
        and state["offset"] is None
    ):
        # Only a new, unpaired Cloud session can witness its first prompt before OAuth.
        state["awaiting_cloud_opening"] = True
    fingerprints = {
        owner: hashlib.sha256(key.encode()).hexdigest() for owner, key in configured.items()
    }
    previous = state.get("profile_keys")
    revocations = credential_revocations(
        root_of(db),
        client,
        legacy_profiles=previous
        if state["offset"] is not None and "observed_revocations" not in state
        else False,
    )
    try:
        fd = os.open(
            path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
    except FileNotFoundError:
        if allow_new_file and state["offset"] is None:
            # Only a proven fresh SessionStart may establish an absent-file
            # baseline. A fork can first appear at UserPromptSubmit with no file,
            # even though its model already holds the parent's conversation.
            state.update(
                offset=0,
                path=str(path),
                awaiting_source_creation=True,
                profile_keys=fingerprints,
                observed_revocations=revocations,
            )
            return
        raise
    with os.fdopen(fd, "rb") as handle:
        details = os.fstat(handle.fileno())
        if not stat.S_ISREG(details.st_mode):
            raise ValueError("host transcript must be a regular file")
        header = handle.readline(MAX_RECORD_BYTES)
        if client == "codex":
            if not header and allow_new_file and state["offset"] is None:
                # Native startup can expose an empty file before session_meta.
                # Validate its identity on the next scan, before retaining bytes.
                state.update(
                    offset=0,
                    file_id=[details.st_dev, details.st_ino],
                    path=str(path),
                    profile_keys=fingerprints,
                    observed_revocations=revocations,
                )
                return
            try:
                metadata = json.loads(header)
            except ValueError:
                raise ValueError("Codex transcript has no valid session header") from None
            if (
                metadata.get("type") != "session_meta"
                or conversation_id(metadata.get("payload", {}).get("id")) != session
            ):
                raise ValueError("Codex transcript belongs to a different conversation")
            if metadata["payload"].get("forked_from_id"):
                discard_conversation(db, state, "inherited_history")
                return
        file_id = [details.st_dev, details.st_ino]
        if state.get("awaiting_source_creation") and state.get("path") == str(path):
            state.pop("awaiting_source_creation")
            state["file_id"] = file_id
        changed = [
            scope
            for scope, epoch in revocations.items()
            if state.get("observed_revocations", {}).get(scope) != epoch
        ]
        if changed and state["offset"] is not None:
            cutover = {
                "offset": details.st_size,
                "scopes": changed,
                # Removing an owner-wide fallback does not revoke an explicit
                # context credential that was unchanged throughout. Its own
                # removal epoch still wins if it was removed and restored.
                "preserved_scopes": [
                    key
                    for key, digest in (previous or {}).items()
                    if ":" in key and fingerprints.get(key) == digest
                ],
            }
            state.setdefault("revocation_cutovers", []).append(cutover)
            # A turn held for the conversation's first company predates this
            # removal or pause; restoring the key must not save it.
            drop_held(db, state)
            scope = state.get("scope") or state.get("candidate_scope")
            if scope and scope_revoked(cutover, scope[0], scope[1]):
                block(db, state, "credential_removed")
        state["observed_revocations"] = revocations
        if state.pop("resume_fence", False) and state["offset"] is not None:
            # The member resumed this conversation. What was written while it was
            # paused is still read, since a company named there counts, but none
            # of it is kept, and the next prompt needs a marker of its own.
            state.setdefault("revocation_cutovers", []).append(
                {"offset": details.st_size, "scopes": ["*"]}
            )
            block(db, state, "conversation_paused")
        # A start proven before any credential (a cloud session not yet paired)
        # holds nothing a first credential could wrongly inherit.
        if state["offset"] is not None and previous not in (None, {}) and previous != fingerprints:
            # Only changed credentials start a new capture interval. Keep scanning
            # unread work for unaffected scopes, including across bounded scans.
            state.setdefault("profile_cutovers", []).append(
                {"offset": details.st_size, "profiles": previous}
            )
            drop_held(db, state)
            scope = state.get("scope") or state.get("candidate_scope")
            if scope and key_for(previous, scope[0], scope[1]) != key_for(
                fingerprints, scope[0], scope[1]
            ):
                block(db, state, "credential_changed")
        state["profile_keys"] = fingerprints
        if state["offset"] is None:
            state.pop("profile_cutovers", None)
            state.pop("revocation_cutovers", None)
            # Skipping prior bytes does not remove them from the model's window.
            # Without an observed history, no company is a safe upload target.
            if has_prior_history(handle, details.st_size, client, session):
                discard_conversation(db, state, "unproven_history")
                return
            handle.seek(max(0, details.st_size - MAX_RECORD_BYTES))
            tail = handle.read(MAX_RECORD_BYTES)
            final_newline = tail.rfind(b"\n")
            baseline = max(0, details.st_size - MAX_RECORD_BYTES) + final_newline + 1
            state.update(
                offset=baseline,
                file_id=file_id,
                path=str(path),
                segment=None,
                tail=None,
                capture_turn_id=None,
            )
            return
        if (
            state.get("file_id") != file_id
            or state.get("path") != str(path)
            or details.st_size < state["offset"]
        ):
            raise ValueError("host transcript replaced or truncated; pending capture retained")
        handle.seek(state["offset"])
        initial_offset = state["offset"]
        scanned = 0
        while scanned < MAX_SCAN_BYTES and time.monotonic() < deadline:
            offset = handle.tell()
            line = handle.readline(min(MAX_RECORD_BYTES + 1, MAX_SCAN_BYTES - scanned))
            if not line:
                break
            scanned += len(line)
            if state.get("discarding_record") or len(line) > MAX_RECORD_BYTES:
                if not state.get("discarding_record"):
                    # The skipped record could contain a prompt or a marker.
                    # Keep accepted/pending work, but trust no later attribution
                    # until a fresh user prompt receives its own marker.
                    block(db, state, "oversized_record")
                    state.update(
                        adapter={}, turn_group=None, turn_occurred_at=None, capture_turn_id=None
                    )
                # Never decode the skipped bytes. Checkpoint partial progress so
                # even a record larger than one scan cannot wedge future turns.
                state["discarding_record"] = not line.endswith(b"\n")
                state["offset"] = handle.tell()
                continue
            if not line.endswith(b"\n"):
                # Retry a bounded partial record when the host finishes it or
                # the next hook has a full scan budget available.
                break
            try:
                record = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                raise ValueError("invalid complete transcript record; capture paused") from None
            if isinstance(record, dict):
                previous_state = copy.deepcopy(state)
                items = normalise(
                    record, client, session, state["adapter"], state.get("capture_turn_id")
                )
                # An answer before its prompt's marker: the turn waits, unsent,
                # for Pensieve to give it one (`settle_marker`).
                unmarked = (
                    state.get("phase") in {"awaiting_attribution", "unmarked"}
                    and any(item["kind"] not in {"attribution", "user"} for item in items)
                    and not any(item["kind"] == "attribution" for item in items)
                )
                if items:
                    # Reserve room for the exact-byte HTTP outbox even when
                    # pending content has filled its budget. Otherwise creating
                    # the batch needed to drain the spool could itself fail.
                    used_pages = (
                        db.execute("PRAGMA page_count").fetchone()[0]
                        - db.execute("PRAGMA freelist_count").fetchone()[0]
                    )
                    limit_pages = db.execute("PRAGMA max_page_count").fetchone()[0]
                    reserve = min(MAX_BATCH_BYTES * 2, limit_pages * 4096 // 3)
                    estimate = sum(len(encoded(item)) + 4096 for item in items)
                    full = used_pages * 4096 + estimate > limit_pages * 4096 - reserve
                    if full and unmarked:
                        # A turn waiting for its marker never takes the room
                        # queued uploads need: it is given up instead.
                        if state.get("phase") == "awaiting_attribution":
                            state.update(phase="unmarked", unmarked_bytes=0)
                        abandon_unmarked(db, state)
                    elif full:
                        state.clear()
                        state.update(previous_state)
                        if state["offset"] > initial_offset:
                            # Commit the prefix that fits, then drain it. A
                            # backlog larger than the spool must make progress
                            # across checkpoints instead of rolling back forever.
                            break
                        raise sqlite3.OperationalError(
                            "capture spool full; outbox reserve retained"
                        )
                if settle and any(item["kind"] == "user" for item in items):
                    # The next prompt gives up a turn still unmarked: it asks
                    # once more while it is the current turn.
                    settle()
                for index, item in enumerate(items):
                    identity = f"{client}:{session}:{offset}:{index}"
                    original_time = aware_time(record.get("timestamp"))
                    if item["kind"] == "user" and state.pop("awaiting_cloud_opening", False):
                        # Both hooks carry prompt_id before Claude flushes the opening record.
                        # Its promptId, not its separate message uuid, identifies that turn.
                        native_prompt = conversation_id(record.get("promptId"))
                        if native_prompt and original_time is not None:
                            item["native_turn_id"] = native_prompt
                    apply_item(
                        db,
                        state,
                        item,
                        identity,
                        (original_time or datetime.now(timezone.utc)).isoformat(),
                        client,
                        session,
                        configured,
                        original_time is not None,
                        source_offset=offset,
                    )
                    ordinal = record.get("ordinal")
                    if client == "codex" and type(ordinal) is int and ordinal >= 0:
                        # Several visible blocks may share a native record;
                        # its last retained event is the exact fork endpoint.
                        row = db.execute(
                            "SELECT segment,body FROM events WHERE id=?", (identity,)
                        ).fetchone()
                        if row and "capture" in json.loads(row["body"]):
                            db.execute(
                                "INSERT OR REPLACE INTO anchors VALUES (?,?,?)",
                                (ordinal, identity, row["segment"]),
                            )
            state["offset"] = handle.tell()
            # The caller commits this scan and cursor atomically while holding
            # its write lock. A full spool rolls back the entire scan, so the
            # next invocation rereads those records without losing them.

        # A bounded scan may have stopped before a second company in the
        # current turn. Confirm its destination only at the next prompt or
        # after every complete record visible in this file has been scanned.
        if settle and state["offset"] == os.fstat(handle.fileno()).st_size:
            settle(at_eof=True)

        for cutovers in ("profile_cutovers", "revocation_cutovers"):
            state[cutovers] = [
                cutover
                for cutover in state.get(cutovers, [])
                if cutover["offset"] > state["offset"]
                or (
                    # A turn still waiting for its marker, in the transcript or
                    # at its Stop, is judged against keys as they were at its start.
                    state.get("phase") in {"awaiting_attribution", "unmarked"}
                    and state.get("turn_source_offset", 0) < cutover["offset"]
                )
            ]


def observe_subagents(db, state, path: Path, session: str, deadline: float) -> bool:
    """Count company calls made inside this Claude conversation's subagents.

    Their transcripts sit beside the conversation's and are never captured, but
    their results return to it. A second company there must stop saving before
    this hook uploads the turn that relayed it, since Claude desktop's relayed
    connector calls never reach the server with this conversation's identity.
    Returns False when the budget or deadline ends the read early, so nothing
    uploads past an unread call.
    """
    offsets = state.setdefault("subagent_offsets", {})
    budget = MAX_SCAN_BYTES
    for transcript in sorted(path.with_suffix("").glob("subagents/agent-*.jsonl")):
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            handle = os.fdopen(os.open(transcript, flags), "rb")
        except OSError:
            return False  # An unreadable transcript cannot establish safety.
        with handle:
            details = os.fstat(handle.fileno())
            if not stat.S_ISREG(details.st_mode):
                return False
            # Identify the file by its opening bytes: an inode can be reused at
            # once. A replaced or truncated file is reread whole, which only adds
            # companies.
            opening = hashlib.sha256(handle.read(SUBAGENT_IDENTITY_BYTES)).hexdigest()
            known = offsets.get(transcript.name)
            fresh = not known or known[0] != opening or known[1] > details.st_size
            handle.seek(0 if fresh else known[1])
            while True:
                line = handle.readline(MAX_RECORD_BYTES + 1)
                if line and (len(line) > budget or time.monotonic() >= deadline):
                    return False  # Left unread for the next hook's fresh budget.
                budget -= len(line)
                if len(line) <= MAX_RECORD_BYTES and not line.endswith(b"\n"):
                    if line:
                        return False  # The host has yet to finish this record.
                    break
                # A record too large to decode is a tool result, since a model's
                # own call is far smaller. Its chunks do not parse as records.
                if record := json_object(line):
                    for context in claude_call_contexts(record, session):
                        record_context_use(db, state, context)
                        if state.get("capture_stopped"):
                            # Subagent exposure is observed out of parent-turn
                            # order. No queued turn or unacknowledged batch can
                            # be proven to precede it; withdraw the whole spool.
                            discard_conversation(db, state, "multiple_contexts")
                            return True
                offsets[transcript.name] = [opening, handle.tell()]
    return True


def next_batch(db, segment, client, session):
    existing = db.execute("SELECT * FROM batches WHERE segment=?", (segment["id"],)).fetchone()
    if existing:
        return dict(existing)
    rows = db.execute(
        "SELECT id,body FROM events WHERE segment=? ORDER BY sequence LIMIT ?",
        (segment["id"], MAX_BATCH_EVENTS),
    ).fetchall()
    if not rows:
        return None
    body = {
        "batch_id": str(uuid.uuid4()),
        "client": client,
        "host_conversation_id": session,
        "segment_id": segment["id"],
        "context_id": segment["context"],
        "events": [],
        "capture_generation": segment["generation"],
        "title": segment["title"],
    }
    selected = []
    for row in rows:
        event = json.loads(row["body"])
        body["events"].append(event)
        if len(encoded(body)) > MAX_BATCH_BYTES:
            body["events"].pop()
            break
        selected.append(row["id"])
    raw = encoded(body)
    checksum = hashlib.sha256(raw).hexdigest()
    db.execute(
        "INSERT INTO batches(id,segment,body,sha,event_ids) VALUES (?,?,?,?,?)",
        (
            body["batch_id"],
            segment["id"],
            raw,
            checksum,
            json.dumps(selected),
        ),
    )
    db.commit()
    return {
        "id": body["batch_id"],
        "segment": segment["id"],
        "body": raw,
        "sha": checksum,
        "event_ids": json.dumps(selected),
    }


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def checked_endpoint(endpoint: str) -> str:
    if endpoint == UPLOAD_ENDPOINT:
        return endpoint
    parsed = urlsplit(endpoint)
    try:
        loopback = (
            parsed.hostname == "localhost"
            or ipaddress.ip_address(parsed.hostname or "").is_loopback
        )
    except ValueError:
        loopback = False
    if (
        not loopback
        or parsed.scheme != "http"
        or parsed.path != "/hooks/conversations"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("only the fixed upload endpoint or an HTTP loopback fixture is supported")
    if parsed.port is not None and parsed.port < 1:
        raise ValueError("invalid loopback port")
    return endpoint


def unavailable(outcome: str) -> dict:
    """A retryable failure; `outcome` names it for the health file only."""
    return {"status": "unavailable", "outcome": outcome}


def upload(batch: dict, key: str, endpoint: str, timeout: float) -> dict | str:
    endpoint = checked_endpoint(endpoint)
    deadline = time.monotonic() + timeout
    compatibility = check(endpoint, "upload", min(0.25, timeout / 2))
    if compatibility == "unavailable":
        return unavailable("network_error")
    if compatibility != "compatible":
        return {"status": compatibility}
    request = Request(
        endpoint,
        data=batch["body"],
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
            "User-Agent": "Pensieve-Plugin-Capture/1.0",
            HEADER: str(VERSION),
        },
        method="POST",
    )
    opener = build_opener(ProxyHandler({}), NoRedirects())
    try:
        with opener.open(request, timeout=max(0.05, deadline - time.monotonic())) as response:
            if response.status != 200:
                return unavailable(f"http_{response.status}")
            result = json.loads(response.read(4097))
    except HTTPError as exc:
        if exc.code == 410:
            try:
                result = json.loads(exc.read(4097))
            except (OSError, ValueError):
                return unavailable("http_410")
            if (
                isinstance(result, dict)
                and result.get("segment_id") == batch["segment"]
                and result.get("reason") in {"capture_disabled", "deleted"}
            ):
                return {
                    "status": result["reason"],
                    "conversation_stopped": result.get("conversation_stopped") is True,
                }
            return unavailable("http_410")
        if exc.code == 403:
            # A paused context refuses incoming data without touching the key
            # or consent, so the same batch is retried once service resumes.
            try:
                result = json.loads(exc.read(4097))
            except (OSError, ValueError):
                result = None
            if isinstance(result, dict) and result.get("reason") == "service_hold":
                return {"status": "service_hold"}
        if exc.code in {401, 403}:
            return "forbidden"
        if exc.code == 426:
            return {"status": "incompatible"}
        return unavailable(f"http_{exc.code}")
    except (OSError, URLError, ValueError):
        return unavailable("network_error")
    accepted = (
        isinstance(result, dict)
        and result.get("batch_id") == batch["id"]
        and result.get("batch_sha256") == batch["sha"]
        and result.get("segment_id") == batch["segment"]
        and result.get("accepted_events") == len(json.loads(batch["event_ids"]))
        and conversation_id(result.get("conversation_id")) is not None
        and "expires_at" in result
        and (result["expires_at"] is None or aware_time(result["expires_at"]) is not None)
    )
    if not accepted:
        return unavailable("invalid_receipt")
    return {"status": "accepted", "expires_at": result["expires_at"]}


def marker_endpoint(upload_endpoint: str) -> str:
    """The marker route beside the upload route, so a loopback fixture serves both."""
    return checked_endpoint(upload_endpoint).rsplit("/", 1)[0] + "/marker"


def fetch_marker(
    endpoint: str, token: str, client: str, session: str, turn_id: str | None, timeout: float
) -> tuple[bool, str | None]:
    """Whether Pensieve answered for this turn, and the marker its briefing would have carried.

    Without a marker, only an answer is final: 204 (none may be given), 401 or
    403 (the proof is refused) and 404 (an older service). A timeout, an
    outage, a server error or a malformed reply leaves the turn to ask again.
    """
    from context_briefing import request

    body = {"client": client, "session_id": session, **({"turn_id": turn_id} if turn_id else {})}
    code, result = request(marker_endpoint(endpoint), token, body, timeout)
    marker = result.get("marker") if code == 200 and isinstance(result, dict) else None
    if isinstance(marker, str):
        return True, marker
    return code in {204, 401, 403, 404}, None


def settle_marker(
    db, state, client, session, configured, endpoint, config, deadline, *, recover
) -> None:
    """Ask Pensieve for a missed receipt or the destination of a held opening turn.

    Claude can finish a one-turn conversation after choosing a company through
    a tool. Its local observation tells us when to ask. Only Pensieve can
    confirm the destination, member and enabled sharing generation.
    """
    phase = state.get("phase")
    if phase not in {"unmarked", "holding"} or state.get("capture_stopped"):
        return
    held = phase == "holding"
    expected_scope = None
    if held or recover:
        at = aware_time(state.get("turn_occurred_at"))
        if client != "claude" or at is None or datetime.now(timezone.utc) - at > HELD_MAX_AGE:
            return
        # A different chat's hook can retry a missed receipt only under a
        # sharing generation this conversation had already confirmed.
        if recover and not held:
            expected_scope = state.get("marker_scope")
            if (
                not expected_scope
                or not expected_scope[2]
                or state.get("contexts_used") != [expected_scope[1]]
            ):
                return
    if held:
        scope = state.get("scope")
        if not scope or scope[1] is not None:
            return
        # The first or second company may appear only in a child transcript.
        # Finish observing its calls before asking where the parent may save.
        if not observe_subagents(db, state, Path(state["path"]), session, deadline):
            return
        if len(state.get("contexts_used", [])) != 1:
            return
    from plugin_connection import installation_proof

    token = installation_proof(config, client)
    if token is None:
        if not held and not recover:
            abandon_unmarked(db, state)
        return
    remaining = deadline - time.monotonic()
    if remaining <= 0.2:
        return
    # The turn's own ID: the transcript may already have reached the next turn.
    turn = conversation_id(state.get("capture_turn_id")) if client == "codex" else None
    answered, text = fetch_marker(
        endpoint, token, client, session, turn, min(MARKER_TIMEOUT_SECONDS, remaining / 2)
    )
    marker = marker_from_text(text, client, session) if text else None
    if marker:
        if expected_scope and expected_scope != [
            marker["user_id"],
            marker["context_id"],
            marker["capture_generation"],
        ]:
            return
        attribute_late(db, state, marker, turn, client, session, configured)
    elif answered and not held and not recover:
        abandon_unmarked(db, state)


def health_outcome(outcome: object) -> str:
    """Name how one upload attempt resolved, for `health-<client>.json`."""
    if outcome == "forbidden":
        return "forbidden"
    if not isinstance(outcome, dict):
        return "network_error"
    if outcome.get("conversation_stopped"):
        return "conversation_stopped"
    status = outcome.get("status")
    if status == "accepted":
        return "uploaded"
    if status == "unavailable":
        return outcome.get("outcome") or "network_error"
    return status if isinstance(status, str) else "network_error"


def root_of(db) -> Path:
    return Path(db.execute("PRAGMA database_list").fetchone()["file"]).parent


def retire_segment(db, segment_id):
    """Erase a terminal segment without replaying any of its queued content."""
    db.execute("BEGIN IMMEDIATE")
    state = load_state(db)
    db.execute("DELETE FROM events WHERE segment=?", (segment_id,))
    db.execute("DELETE FROM anchors WHERE segment=?", (segment_id,))
    db.execute("DELETE FROM batches WHERE segment=?", (segment_id,))
    db.execute("UPDATE segments SET retired=1,title='' WHERE id=?", (segment_id,))
    state["images"] = [i for i in state.get("images", []) if i["segment"] != segment_id]
    if state.get("title_segment") == segment_id:
        state.update(title="", title_segment=None)
    if state.get("segment") == segment_id or state.get("candidate_segment") == segment_id:
        block(db, state, "segment_retired")
    save_state(db, state)
    db.commit()


def flush(db, configured, client, session, endpoint, deadline):
    if client == "claude":
        # Every upload path, including pathless exits and stopped/recovered
        # sessions, must finish observing subagents before sending queued work.
        db.execute("BEGIN IMMEDIATE")
        state = load_state(db)
        path = state.get("path")
        observed = not path or observe_subagents(db, state, Path(path), session, deadline)
        save_state(db, state)
        db.commit()
        if not observed:
            return
    upload_batches(db, configured, client, session, endpoint, deadline)
    replay_anchors(db, configured, client, session, endpoint, deadline)
    upload_images(db, configured, client, session, endpoint, deadline)


def replay_anchors(db, configured, client, session, endpoint, deadline):
    """Send this conversation's pending anchors once its context holds a saved upload."""
    from anchor_queue import pending_path, replay

    root = root_of(db)
    if not pending_path(root, client, session).exists():
        return
    row = db.execute("SELECT body FROM state WHERE id=1").fetchone()
    state = json.loads(row[0]) if row else {}
    saved = {
        (owner, context)
        for owner, context in db.execute(
            """SELECT DISTINCT s.owner,s.context FROM segments s JOIN delivery d
               ON d.segment=s.id WHERE d.last_saved_at IS NOT NULL"""
        )
    }
    replay(
        root,
        client,
        session,
        saved,
        lambda owner, context: key_for(configured, owner, context),
        endpoint,
        deadline,
        stopped=not isinstance(state, dict) or state.get("capture_stopped") is True,
    )


def upload_batches(db, configured, client, session, endpoint, deadline):
    denied = set()
    while time.monotonic() < deadline:
        progressed = False
        segments = db.execute(
            "SELECT * FROM segments WHERE retired=0 AND (id IN (SELECT segment FROM events) OR id IN (SELECT segment FROM batches)) ORDER BY rowid"
        ).fetchall()
        for segment in segments:
            scope = (segment["owner"], segment["context"])
            key = key_for(configured, segment["owner"], segment["context"])
            remaining = deadline - time.monotonic()
            if key is None or scope in denied or remaining < 0.05:
                continue
            batch = next_batch(db, segment, client, session)
            if batch is None:
                continue
            outcome = upload(batch, key, endpoint, remaining)
            status = (
                outcome.get("status", "unavailable")
                if isinstance(outcome, dict)
                else ("forbidden" if outcome == "forbidden" else "unavailable")
            )
            record_health(root_of(db), client, health_outcome(outcome))
            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                """INSERT INTO delivery VALUES (?,?,?,?) ON CONFLICT(segment) DO UPDATE SET
                   status=excluded.status,last_attempt_at=excluded.last_attempt_at,
                   last_saved_at=coalesce(excluded.last_saved_at,delivery.last_saved_at)""",
                (segment["id"], status, now, now if status == "accepted" else None),
            )
            db.commit()
            if isinstance(outcome, dict) and outcome.get("conversation_stopped"):
                # The server stopped this host conversation, for a second
                # company or an account change: nothing queued may follow.
                db.execute("BEGIN IMMEDIATE")
                state = load_state(db)
                discard_conversation(db, state, "conversation_stopped")
                save_state(db, state)
                db.commit()
                return
            if isinstance(outcome, dict) and outcome["status"] in {"capture_disabled", "deleted"}:
                retire_segment(db, segment["id"])
                progressed = True
                continue
            if status in {"forbidden", "service_hold"}:
                if status == "service_hold":
                    print(
                        "Pensieve capture held: this context's service is paused; queued work retained.",
                        file=sys.stderr,
                    )
                denied.add(scope)
                continue
            if not isinstance(outcome, dict) or outcome["status"] != "accepted":
                if status == "incompatible":
                    print(
                        "Pensieve capture waiting for a compatible service; queued work retained.",
                        file=sys.stderr,
                    )
                return
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE segments SET expires_at=? WHERE id=?",
                (outcome["expires_at"], segment["id"]),
            )
            named = []
            for identity in json.loads(batch["event_ids"]):
                # An image follows its prompt: named only once that is saved.
                row = db.execute("SELECT body FROM events WHERE id=?", (identity,)).fetchone()
                event = json.loads(row["body"]) if row else {}
                if event.get("kind") == "user":
                    named += [
                        {"digest": digest, "segment": segment["id"], "event_id": identity}
                        for digest in IMAGE_REFERENCE.findall(event["content"])
                    ]
                db.execute("DELETE FROM events WHERE id=?", (identity,))
            db.execute("DELETE FROM batches WHERE id=?", (batch["id"],))
            if named:
                state = load_state(db)
                state["images"] = state.get("images", []) + named
                save_state(db, state)
            db.commit()
            progressed = True
        if not progressed:
            break


def send_image(image: bytes, key: str, endpoint: str, timeout: float) -> int | None:
    """The service's answer to one image, or None when it could not be reached."""
    request = Request(
        endpoint,
        data=image,
        headers={
            "Content-Type": "application/octet-stream",
            "Authorization": "Bearer " + key,
            "User-Agent": "Pensieve-Plugin-Capture/1.0",
            HEADER: str(VERSION),
        },
        method="POST",
    )
    opener = build_opener(ProxyHandler({}), NoRedirects())
    try:
        with opener.open(request, timeout=max(0.05, timeout)) as response:
            return response.status
    except HTTPError as error:
        return error.code
    except (OSError, URLError):
        return None


def upload_images(db, configured, client, session, endpoint, deadline):
    """Send the images saved prompts name, read again from the host transcript.

    The spool holds only which image a saved prompt named, never its bytes: an
    event's identity is its record's offset in the host transcript, so the
    bytes are read from there when there is time to send them. An image the
    service refuses, or whose record is gone, is forgotten; the saved prompt
    keeps its reference, which reads as an omitted attachment.
    """
    endpoint = checked_endpoint(endpoint)
    row = db.execute("SELECT body FROM state WHERE id=1").fetchone()
    state = json.loads(row[0]) if row else {}
    for named in state.get("images", []):
        segment = db.execute(
            "SELECT owner,context FROM segments WHERE id=? AND retired=0", (named["segment"],)
        ).fetchone()
        key = segment and key_for(configured, segment["owner"], segment["context"])
        remaining = deadline - time.monotonic()
        if remaining < 0.2 or not key:
            return
        image = None
        try:
            with open(state["path"], "rb") as handle:
                handle.seek(int(named["event_id"].rsplit(":", 2)[1]))
                record = json.loads(handle.readline(MAX_RECORD_BYTES + 1))
            image = prompt_images(record, client).get(named["digest"])
        except (KeyError, OSError, TypeError, ValueError):
            pass
        if image is not None:
            status = send_image(
                image,
                key,
                f"{endpoint}/images?client={client}&context_id={segment['context']}",
                remaining,
            )
            if status not in {200, 410, 413, 422}:
                # Unreachable, held or not yet deployed: keep it for a later hook.
                return
        db.execute("BEGIN IMMEDIATE")
        current = load_state(db)
        current["images"] = [i for i in current.get("images", []) if i != named]
        save_state(db, current)
        db.commit()


def capture_session(
    client,
    session,
    path,
    configured,
    state_root,
    endpoint,
    deadline,
    *,
    allow_new_file=False,
    recover=False,
    lock_wait=0,
    proof_config=None,
):
    """Resume one known spool, preserving its original ownership and identities.

    With ``proof_config``, a turn whose briefing failed asks Pensieve for the
    marker it missed with that config's installation proof (`settle_marker`).
    """
    source_error = None
    # A second hook must not append unverified parent events between subagent
    # observation and batch creation. Recovery skips a busy spool immediately.
    # A Claude Stop can wait briefly for SessionEnd to release the same spool.
    with (
        private_lock(state_root / f"{client}-{session}.lock", wait=lock_wait),
        closing(connect_state(state_root, client, session)) as db,
    ):
        db.execute("BEGIN IMMEDIATE")
        state = load_state(db)
        if (
            not state.get("capture_stopped")
            and state["offset"] is None
            and not state.get("path")
            and not allow_new_file
        ):
            if not recover:
                record_health(state_root, client, "unproven_start")
            discard_conversation(db, state, "unproven_start")
        if state.get("capture_stopped") or state.get("conversation_paused"):
            # Stopped, or paused by its member: nothing more is read. Turns
            # queued before a pause were saved with their consent and still
            # upload, because a paused conversation may never be resumed.
            save_state(db, state)
            db.commit()
            flush(db, configured, client, session, endpoint, deadline)
            return None, None
        disabled = any(
            scope is not None and key_for(configured, scope[0], scope[1]) is None
            for scope in (state.get("scope"), state.get("candidate_scope"))
        )
        if disabled:
            # Observe removal even when this hook has no transcript path. A later
            # restoration of the same key must not capture the disabled interval.
            block(db, state, "credential_removed")
        paused = state.pop("capture_paused", False)
        if paused:
            block(db, state, "capture_paused")
            state.update(offset=None, discarding_record=False, adapter={}, capture_turn_id=None)
        if recover:
            path = state.get("path")

        def settle(*, at_eof=False):
            if (
                at_eof
                and client == "claude"
                and (recover or state.get("phase") == "holding")
                and not state.get("turn_closed")
                and not state.get("adapter", {}).get("claude_end_turn")
            ):
                # Another hook can catch a live turn between native writes.
                # Its current end of file does not prove the turn ended.
                return
            if proof_config is not None:
                settle_marker(
                    db,
                    state,
                    client,
                    session,
                    configured,
                    endpoint,
                    proof_config,
                    deadline,
                    recover=recover,
                )

        if isinstance(path, str):
            try:
                scan(
                    db,
                    state,
                    Path(path),
                    client,
                    session,
                    configured,
                    deadline,
                    allow_new_file=allow_new_file,
                    settle=settle,
                )
            except (OSError, ValueError, sqlite3.DatabaseError) as exc:
                # Loss of the source must not strand already-durable uploads.
                # Roll back this scan and flush only the previously committed
                # events, with their original ownership and exact batch bytes.
                db.rollback()
                db.execute("BEGIN IMMEDIATE")
                state = load_state(db)
                # A failed file read cannot undo a consent boundary observed by
                # this hook. Otherwise restoring credentials could save work
                # from the interval in which capture was disabled.
                if disabled:
                    block(db, state, "credential_removed")
                if paused:
                    block(db, state, "capture_paused")
                    state.update(
                        offset=None, discarding_record=False, adapter={}, capture_turn_id=None
                    )
                    state.pop("capture_paused", None)
                source_error = exc
        save_state(db, state)
        db.commit()
        flush(db, configured, client, session, endpoint, deadline)
    # Only an observed, eligible Claude turn can need a last read. The hook's
    # reported text is never a source of transcript events.
    unfinished = (
        client == "claude"
        and isinstance(path, str)
        and source_error is None
        and state.get("phase") in {"capturing", "holding", "unmarked", "awaiting_attribution"}
        and state.get("turn_group")
        and not state.get("adapter", {}).get("claude_end_turn")
    )
    return source_error, state["offset"] if unfinished else None


def recover_sessions(
    client, current, configured, state_root, endpoint, deadline, proof_config=None
):
    """Retry at most eight existing same-client spools within the hook's budget."""
    cursor_path = state_root / f"recovery-{client}.json"
    try:
        fd = os.open(
            cursor_path,
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
            0o600,
        )
        with os.fdopen(fd, "r+") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid()
            ):
                raise ValueError("Recovery cursor must be a private owned file")
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                value = json.loads(handle.read(4096))
                cursor = value.get("after", "") if isinstance(value, dict) else ""
            except ValueError:
                cursor = ""
            if not isinstance(cursor, str):
                cursor = ""
            candidates = []
            with os.scandir(state_root) as entries:
                for entry in entries:
                    if time.monotonic() >= deadline - 0.05:
                        return
                    prefix = client + "-"
                    if not entry.name.startswith(prefix) or not entry.name.endswith(".sqlite3"):
                        continue
                    session = entry.name[len(prefix) : -8]
                    if session != current and conversation_id(session) is not None:
                        candidates.append(session)
            candidates.sort(key=lambda session: (session <= cursor, session))
            for session in candidates[:8]:
                if time.monotonic() >= deadline - 0.05:
                    break
                try:
                    capture_session(
                        client,
                        session,
                        None,
                        configured,
                        state_root,
                        endpoint,
                        deadline,
                        recover=True,
                        proof_config=proof_config,
                    )
                except (OSError, ValueError, sqlite3.DatabaseError):
                    pass  # Busy or damaged spools must not strand other conversations.
                handle.seek(0)
                json.dump({"after": session}, handle)
                handle.truncate()
                handle.flush()
    except (OSError, ValueError, sqlite3.DatabaseError):
        pass  # Recovery is opportunistic; ordinary hooks retain the durable backlog.


def wait_for_append(path: str, size: int, deadline: float) -> int | None:
    """Wait outside the spool lock for Claude to advance the source file."""
    while time.monotonic() < deadline:
        try:
            current = os.stat(path, follow_symlinks=False)
        except OSError:
            break
        if not stat.S_ISREG(current.st_mode):
            break
        if current.st_size > size:
            return current.st_size
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    return None


def run_hook(
    payload: dict,
    client: str,
    config: Path = CONFIG_PATH,
    state_root: Path = STATE_PATH,
    endpoint: str = UPLOAD_ENDPOINT,
) -> dict:
    if client not in {"codex", "claude"}:
        return {}
    command = conversation_command(payload, client)
    if command is None and payload.get("hook_event_name") not in HOST_EVENTS:
        return {}
    session = conversation_id(payload.get("session_id"))
    if session is None:
        return {}
    if command == "status":
        return conversation_status(payload, client, session, config, state_root)
    if command is not None:
        return set_conversation_saving(
            command == "pause", payload, client, session, config, state_root, endpoint
        )
    event = payload["hook_event_name"]
    # Claude's SessionEnd shares a 1.5s total. Codex writes a turn's completion
    # after Stop, so its SessionEnd (a 3s hook) must have room to send it.
    deadline = time.monotonic() + (0.9 if event == "SessionEnd" and client == "claude" else 2.5)
    if pause_state(state_root) is not None:
        return paused_hook(payload, client, session, state_root)
    configured = profiles(config, client)
    # A cloud session is a fresh machine whose installation pairs on its first
    # Pensieve tool call (`context_briefing.py`), after the session has started.
    cloud = client == "claude" and os.environ.get("CLAUDE_CODE_REMOTE") == "true"
    fresh = event == "SessionStart" and payload.get("source") in {None, "startup", "clear"}
    if cloud and not configured:
        if event != "SessionEnd":
            configured = paired_profiles(config, client)
        elif (state_root / f"{client}-{session}.sqlite3").is_file():
            # A one-shot Cloud host can exit before its asynchronous Stop installs the
            # newly paired profile. Leave most of SessionEnd's budget for the upload.
            configured = paired_profiles(config, client, timeout=0.25)
    if cloud and not configured and fresh:
        # Prove the start now, so the turns before pairing can still be saved
        # once their markers arrive. The directory first lets the empty
        # observation below fence before the baseline rather than after it.
        private_directory(state_root)
    observe_credentials(state_root, client, configured)
    if event != "SessionEnd":
        from capture_onboarding import offer_connection

        try:
            offer_connection(payload, client, session, config, configured)
        except (OSError, ValueError, KeyError, TypeError):
            pass  # Setup must never interrupt a conversation or an existing upload.
    if not configured and not (cloud and fresh):
        # The client-wide credential observation fences every spool, including
        # dormant sessions beyond this hook's bounded recovery page.
        return {}
    # SessionEnd is a best-effort flush with no cross-session recovery.
    # Durability comes from earlier checkpoints.
    ordinary = event != "SessionEnd"
    path = payload.get("transcript_path")
    scan_deadline = deadline - (0.6 if ordinary else 0)
    # Claude can report Stop before its final transcript write. Its background
    # hook can await that write without holding the spool lock or delaying the UI.
    wait_until = None
    claude_stop = (
        client == "claude" and event == "Stop" and bool(payload.get("last_assistant_message"))
    )
    observed_size = 0
    while True:
        source_error, unfinished_offset = capture_session(
            client,
            session,
            path,
            configured,
            state_root,
            endpoint,
            scan_deadline,
            lock_wait=max(0, min(CLAUDE_STOP_WAIT_SECONDS, scan_deadline - time.monotonic() - 0.25))
            if claude_stop
            else 0,
            allow_new_file=fresh,
            proof_config=config,
        )
        if not claude_stop or unfinished_offset is None:
            break
        if wait_until is None:
            wait_until = min(time.monotonic() + CLAUDE_STOP_WAIT_SECONDS, scan_deadline - 0.1)
        observed_size = wait_for_append(path, max(observed_size, unfinished_offset), wait_until)
        if observed_size is None:
            break
        if pause_state(state_root) is not None:
            return paused_hook(payload, client, session, state_root)
        configured = profiles(config, client)
        observe_credentials(state_root, client, configured)
        if not configured:
            break
    notice = None
    # A failed scan prints nothing, so its notice waits for a prompt that can show it.
    if event == "UserPromptSubmit" and source_error is None:
        try:
            notice = conversation_notice(payload, client, session, state_root)
        except (OSError, ValueError, sqlite3.DatabaseError):
            pass  # A busy spool shows its notice on a later prompt.
    if ordinary and configured:
        recover_sessions(
            client, session, configured, state_root, endpoint, deadline, proof_config=config
        )
    if source_error is not None:
        raise source_error
    return hook_output(event, notice)


def paired_profiles(config: Path, client: str, *, timeout: float = 1.0) -> dict[str, str]:
    """This installation's profile, if its first Pensieve call has paired it since."""
    from context_briefing import request
    from plugin_connection import CONNECTION_ENDPOINT, connection, installation_proof

    token = installation_proof(config, client)
    if token is None:
        return {}
    try:
        connection(
            config,
            client,
            token,
            CONNECTION_ENDPOINT,
            lambda *a, **_k: request(*a, timeout=timeout),
        )
    except (OSError, ValueError):
        return {}
    return profiles(config, client)


def set_conversation_saving(
    pause: bool,
    payload: dict,
    client: str,
    session: str,
    config: Path,
    state_root: Path,
    endpoint: str,
) -> dict:
    """Pause or resume saving for this one conversation, and answer in the model's place.

    The prompt is blocked, so the reply the member reads comes from the script
    that changed the state, after it changed. Any failure raises instead: the
    prompt then reaches the model as the skill, whose text says saving was not
    changed. A pause first reads what was written before it, so earlier turns
    stay whole. A resume reads at once, which puts the fence at this point.
    """
    deadline = time.monotonic() + 2.0
    held = pause_state(state_root) is not None
    configured = {}
    if not held:
        try:
            configured = profiles(config, client)
            observe_credentials(state_root, client, configured)
        except (OSError, ValueError):
            configured = {}  # An unreadable config saves nothing; the pause still applies.

    def read():
        if not configured:
            return
        try:
            capture_session(
                client,
                session,
                payload.get("transcript_path"),
                configured,
                state_root,
                endpoint,
                deadline - 0.6,
            )
        except (OSError, ValueError, sqlite3.DatabaseError):
            pass  # The change itself must not depend on this read.

    if pause:
        read()
    with (
        private_lock(state_root / f"{client}-{session}.lock", wait=0.5),
        closing(connect_state(state_root, client, session)) as db,
    ):
        db.execute("BEGIN IMMEDIATE")
        state = load_state(db)
        was_paused = state.get("conversation_paused") is True
        if pause:
            state["conversation_paused"] = True
        elif was_paused:
            del state["conversation_paused"]
            state["resume_fence"] = True
        save_state(db, state)
        db.commit()
    if not pause:
        read()
    unsaved = not_saved(payload, client, session, spool_status(state_root, client, session), held)
    resume = ("/" if client == "claude" else "$") + "pensieve:resume"
    if pause and unsaved is None:
        reason = (
            "saving is paused for this conversation. Nothing from here on is saved, even "
            f"after you resume; earlier turns stay saved. {resume} turns saving back on."
        )
    elif pause:
        reason = (
            "saving is paused for this conversation. It was not being saved before this "
            f"either: {unsaved}. {resume} lifts the pause."
        )
    elif not was_paused:
        reason = "saving was not paused for this conversation."
    elif unsaved is None:
        reason = (
            "saving is back on for this conversation, from your next message. Nothing "
            "written while it was paused is saved."
        )
    else:
        reason = f"the pause is lifted, but this conversation is still not saved: {unsaved}."
    return command_answer(payload, client, "Pensieve: " + reason)


def not_saved(payload: dict, client: str, session: str, spool: dict, held: bool) -> str | None:
    """Why this conversation is not saved, its own pause aside; None when it is."""
    from capture_onboarding import sharing_enabled

    if held:
        return "saving is paused on this machine"
    if spool.get("stopped"):
        return NOTICES.get(spool.get("blocked_reason"), "Pensieve stopped saving it earlier")
    if not sharing_enabled(payload.get("transcript_path"), client, session):
        return "transcript sharing is not on for it"
    return None


def command_answer(payload: dict, client: str, reason: str) -> dict:
    """Block the member's command and show them `reason` in the model's place."""
    output = {"decision": "block", "reason": reason}
    if client == "claude":
        # Keep the typed command out of the block message Claude Code shows.
        output["hookSpecificOutput"] = {
            "hookEventName": payload["hook_event_name"],
            "suppressOriginalPrompt": True,
        }
    return output


def conversation_status(
    payload: dict, client: str, session: str, config: Path, state_root: Path
) -> dict:
    """Tell the member whether this conversation is being saved, in the model's place.

    Local state only: the transcript's newest marker and the spool are read,
    nothing is scanned, changed or sent, so the times are those of the last
    capture hook. A failure raises, and the prompt reaches the model as the
    skill, whose text says the status was not read.
    """
    status = saving_status(state_root, client, session)
    unsaved = not_saved(payload, client, session, status, status["paused"])
    segments = status["segments"]
    newest = segments[-1]["status"] if segments else None
    if unsaved is None and newest in REFUSED_STATUSES:
        # The service refused the newest upload: held, key refused, or sharing off since.
        unsaved = NOTICES[newest]
    saved = [s for s in segments if s["last_saved_at"]]
    queued = sum(s["queued_events"] for s in segments)
    failures = (status["health"] or {}).get("consecutive_failures")
    paused = status.get("conversation_paused")
    lines = {"Saving": "paused for this conversation" if paused else "off" if unsaved else "on"}
    if unsaved:
        lines["Reason"] = unsaved
    if paused:
        lines["Resume"] = ("/" if client == "claude" else "$") + "pensieve:resume"
    if segments:
        lines["Context"] = context_label(config, client, session, segments[-1]["context"])
    if saved:
        newest_save = datetime.fromisoformat(max(s["last_saved_at"] for s in saved))
        lines["Last saved"] = newest_save.strftime("%Y-%m-%d %H:%M UTC")
    if queued:
        lines["Queued"] = f"{queued} {'entry' if queued == 1 else 'entries'}"
    if status.get("unsaved_turns"):
        turns = unsaved_turns_text(status["unsaved_turns"])
        lines["Not saved"] = f"{turns}, as Pensieve could not be reached in time"
    # Health counts every conversation's uploads; only this one's failing is news here.
    if (
        not unsaved
        and newest not in {None, "accepted"}
        and type(failures) is int
        and failures >= FAILING_UPLOADS
    ):
        lines["Uploads"] = NOTICES["upload_failing"].format(failures=failures)
    if saved:
        # Whatever the state now, what was saved earlier is still in Pensieve.
        lines["Transcript"] = TRANSCRIPT_URL.format(context=saved[-1]["context"], session=session)
    title = "Pensieve transcript status"
    rows = "\n".join(f"{k}: {v}" for k, v in lines.items())
    return command_answer(payload, client, f"{title}\n{'─' * len(title)}\n{rows}")


def context_label(config: Path, client: str, session: str, context: int) -> str:
    """`Name - id` when the briefing hook stored this context's name, else the id alone."""
    from context_briefing import read_state, state_path

    try:
        named = read_state(state_path(config, client, session)).get("context")
    except (OSError, ValueError):
        named = None
    if isinstance(named, dict) and named.get("id") == context:
        return f"{named.get('name')} - {context}"
    return str(context)


# The application's stable link to one saved conversation (`build_conversation_url`).
TRANSCRIPT_URL = "https://app.pensieve.uk/r/{context}/conversation/{session}"


def hook_output(event: str, notice: str | None) -> dict:
    if notice is None:
        return {}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": notice}}


def paused_hook(payload: dict, client: str, session: str, state_root: Path) -> dict:
    """Save nothing while the member has paused saving on this machine.

    The pause is observed exactly as removing every credential is: the
    client-wide observation fences each spool at the transcript position it
    next reads, so no turn written while paused is ever attributed, spooled or
    uploaded, even after resume, and the first prompt after resume needs its
    own fresh marker. Work spooled before the pause stays queued, unsent while
    paused, and uploads after resume under the consent it was captured with.
    No transcript is scanned, no upload credential is read and no upload is
    attempted; the not-saving notice reads only the newest capture marker.
    """
    observe_credentials(state_root, client, {})
    notice = None
    if payload["hook_event_name"] == "UserPromptSubmit":
        try:
            notice = conversation_notice(payload, client, session, state_root, paused=True)
        except (OSError, ValueError, sqlite3.DatabaseError):
            pass
    return hook_output(payload["hook_event_name"], notice)


# Why a conversation is not being saved, when its member would want to know.
NOTICES = {
    "unproven_start": "the plugin's hooks did not see this conversation start, so its earlier "
    "turns cannot be proven to belong to one company; a new conversation saves again",
    "unproven_history": "the plugin could not verify this conversation's starting history, "
    "so saving stopped; use a new conversation",
    "conversation_stopped": "Pensieve stopped saving it, for example after a second company "
    "or an account change; a new conversation saves again",
    "service_hold": "this context's Pensieve service is paused; queued turns are kept and "
    "upload once it resumes",
    "capture_disabled": "transcript sharing is off for this context; turning it on in "
    "Pensieve under Data → Connectors saves new turns",
    "forbidden": "Pensieve refused this context's upload key, for example after the plugin "
    "connection was revoked; https://github.com/pensieve-io/plugins#reset-a-connection "
    "reconnects it",
    "upload_failing": "the last {failures} uploads failed; queued turns are kept and retried "
    "automatically",
    "paused": "saving is paused on this machine; `pensieve resume` turns it back on",
}
FAILING_UPLOADS = 3
# Delivery statuses where the service answered for this context, each with its own notice.
REFUSED_STATUSES = {"service_hold", "capture_disabled", "forbidden"}


def notice_reason(db, state: dict, health: dict | None) -> str | None:
    if state.get("capture_stopped"):
        reason = state.get("blocked_reason")
        return (
            reason
            if reason in {"unproven_start", "unproven_history", "conversation_stopped"}
            else None
        )
    latest = db.execute(
        "SELECT status FROM delivery ORDER BY last_attempt_at DESC LIMIT 1"
    ).fetchone()
    if latest is None or latest["status"] == "accepted":
        return None
    if latest["status"] in REFUSED_STATUSES:
        return latest["status"]
    failures = (health or {}).get("consecutive_failures")
    if type(failures) is int and failures >= FAILING_UPLOADS:
        return "upload_failing"
    return None


def conversation_notice(
    payload: dict, client: str, session: str, root: Path, *, paused: bool = False
) -> str | None:
    """One short notice per conversation and reason that transcript saving is off."""
    from capture_onboarding import sharing_enabled

    if paused:
        # Only a member who shares transcripts is losing anything. A spool made
        # here holds just the record that this notice was shown.
        if not sharing_enabled(payload.get("transcript_path"), client, session):
            return None
    elif not (root / f"{client}-{session}.sqlite3").exists():
        return None
    try:
        health = read_health(root, client)
    except ValueError:
        health = None
    with (
        private_lock(root / f"{client}-{session}.lock"),
        closing(connect_state(root, client, session)) as db,
    ):
        db.execute("BEGIN IMMEDIATE")
        state = load_state(db)
        reason = "paused" if paused else notice_reason(db, state, health)
        shown = state.get("notices_shown", [])
        if (
            reason is None
            or reason in shown
            # Every conversation a newly installed plugin did not see start is
            # refused; only one whose member shares transcripts needs telling.
            or (
                reason == "unproven_start"
                and not sharing_enabled(payload.get("transcript_path"), client, session)
            )
        ):
            # No reason left to tell, but turns may have been given up since the last notice.
            unsaved = 0 if paused else state.get("unsaved_turns", 0)
            missed = unsaved - state.get("unsaved_noticed", 0)
            if missed <= 0:
                db.rollback()
                return None
            state["unsaved_noticed"] = unsaved
            save_state(db, state)
            db.commit()
            # As for `unproven_start`, only a member who shares transcripts lost anything.
            if not sharing_enabled(payload.get("transcript_path"), client, session):
                return None
            return (
                f"Pensieve could not be reached in time to save {unsaved_turns_text(missed)} of "
                f"this conversation. Tell the user if it matters to them; "
                f"{status_hint(client, session)}."
            )
        state["notices_shown"] = [*shown, reason]
        save_state(db, state)
        db.commit()
    why = NOTICES[reason].format(failures=(health or {}).get("consecutive_failures"))
    return (
        f"Pensieve is not saving this conversation's transcript: {why}. Tell the user if it "
        f"matters to them; {status_hint(client, session)}."
    )


def status_hint(client: str, session: str) -> str:
    script = Path(__file__).resolve()
    return f'`python3 "{script}" --client {client} --status {session}` shows the saving status'


def unsaved_turns_text(count: int) -> str:
    """The turns given up, for the notice and the status command alike."""
    return "1 earlier turn" if count == 1 else f"{count} earlier turns"


def saving_status(root: Path, client: str, session: str) -> dict:
    """Inspect a known private spool and the client's upload health, creating neither."""
    result = spool_status(root, client, session)
    pause = pause_state(root)
    result.update(paused=pause is not None, paused_at=(pause or {}).get("paused_at"))
    try:
        result["health"] = read_health(root, client)
    except (OSError, ValueError):
        result["health"] = None  # An unreadable health file says nothing about this spool.
    return result


def spool_status(root: Path, client: str, session: str) -> dict:
    """Inspect a known private spool without creating it or reading event bodies."""
    path = root / f"{client}-{session}.sqlite3"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {"status": "not_started", "segments": []}
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_uid != os.getuid()
    ):
        raise ValueError("Capture state must be an owned private file")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)
    db.row_factory = sqlite3.Row
    try:
        # A pre-upgrade spool has no delivery evidence yet; do not invent it.
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery'"
        ).fetchone():
            return {"status": "not_observed", "segments": []}
        result = {}
        row = db.execute("SELECT body FROM state WHERE id=1").fetchone()
        state = json.loads(row[0]) if row else {}
        if isinstance(state, dict) and (
            state.get("capture_stopped") or state.get("phase") == "blocked"
        ):
            # Reason names only, such as `unproven_start` or `conversation_stopped`.
            result.update(
                stopped=state.get("capture_stopped") is True,
                blocked_reason=state.get("blocked_reason"),
            )
        if isinstance(state, dict) and state.get("conversation_paused"):
            result["conversation_paused"] = True
        rows = db.execute(
            """SELECT s.context,d.status,d.last_attempt_at,d.last_saved_at,
                      (SELECT count(*) FROM events e WHERE e.segment=s.id) AS queued_events
               FROM segments s LEFT JOIN delivery d ON d.segment=s.id
               WHERE s.retired=0 ORDER BY s.rowid LIMIT 101"""
        ).fetchall()
        result.update(segments=[dict(row) for row in rows[:100]], truncated=len(rows) > 100)
        if isinstance(state, dict) and state.get("held_turns"):
            # Marked turns waiting, unsent, for the conversation's first company.
            result["held_turns"] = len(state["held_turns"])
        if isinstance(state, dict) and state.get("unsaved_turns"):
            # Turns given up because Pensieve could not be reached in time.
            result["unsaved_turns"] = state["unsaved_turns"]
        return result
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", choices=("claude", "codex"), required=True)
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
    parser.add_argument("--endpoint", type=checked_endpoint, default=UPLOAD_ENDPOINT)
    parser.add_argument(
        "--status",
        metavar="SESSION_ID",
        help="Read local saving status for one known conversation; no transcript text or network calls",
    )
    args = parser.parse_args()
    if args.status is not None:
        session = conversation_id(args.status)
        if session is None:
            parser.error("--status requires a native conversation UUID")
        print(json.dumps(saving_status(args.state, args.client, session)))
        return
    raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    result = {}
    try:
        payload = json.loads(raw) if len(raw) <= MAX_INPUT_BYTES else None
        if isinstance(payload, dict):
            result = run_hook(payload, args.client, args.config, args.state, args.endpoint)
    except sqlite3.OperationalError:
        # Concurrent hooks never wait on a lock; the next lifecycle hook retries.
        print(
            "Pensieve capture deferred: local spool busy or full; pending events retained.",
            file=sys.stderr,
        )
    except (OSError, ValueError, sqlite3.DatabaseError):
        print(
            "Pensieve capture paused: check private config and transcript access; pending events retained.",
            file=sys.stderr,
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
