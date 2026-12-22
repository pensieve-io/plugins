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
from capture_fork import ForkPending, ForkRefused, fork_source, parent_paused, prove_fork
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
from context_receipt import conversation_id, json_object, transcript_tail
from hook_proxy import proxies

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
# Claude can run Stop before its final reply reaches the transcript, then write
# it while the hook runs: about 0.1 s later on Claude Code 2.1.332.
CLAUDE_STOP_WAIT_SECONDS = 0.75
# The compatibility check opens its own connection. From a Claude Code cloud
# sandbox that exchange took about 0.2 s, and at a 0.25 s limit every check
# timed out, so no upload was ever sent (1 December 2026). It takes at most
# this, and half the upload's remaining time, so the upload still has room.
CAPABILITY_TIMEOUT_SECONDS = 1.0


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


def codex_injected(payload: dict) -> bool:
    """A user-role message Codex wrote itself, not one a person typed.

    Codex labels what it adds before a turn (AGENTS.md, the environment, an
    open page) by source, and typed text as `user.*`. A message with any typed
    or unlabelled content is a conversation's own history.
    """
    metadata = payload.get("internal_chat_message_metadata_passthrough")
    kinds = metadata.get("content_item_kinds") if isinstance(metadata, dict) else None
    return (
        payload.get("type") == "message"
        and payload.get("role") == "user"
        and isinstance(kinds, list)
        and bool(kinds)
        and all(isinstance(kind, str) and not kind.startswith("user.") for kind in kinds)
    )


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
            # Codex's own setup (system and developer items, context it labels
            # as injected) is not history, though markers in it still are.
            if (
                record.get("type") == "response_item"
                and isinstance(payload, dict)
                and payload.get("role") not in {"system", "developer"}
                and not codex_injected(payload)
            ):
                return True
        if normalise(record, client, session, adapter):
            return True
    return False


def verify_history(handle, state, client, session, size, deadline, *, startup):
    """Re-read a complete native history for exposure only. Never queue old text.

    A transcript that starts mid-answer, changes account, or substitutes a
    compacted window cannot establish a safe starting point. Save progress in
    the same private transaction as the rest of the scan.
    """
    handle.seek(state.get("review_offset", 0))
    if handle.tell() > size:
        raise ForkRefused("unproven_start")
    review = state.setdefault("review", {"adapter": {}, "started": False})
    contexts = state.setdefault("contexts_used", [])
    limit = handle.tell() + MAX_SCAN_BYTES
    while handle.tell() < size:
        if time.monotonic() >= deadline or handle.tell() >= limit:
            raise ForkPending
        line = handle.readline(MAX_RECORD_BYTES + 1)
        if len(line) > MAX_RECORD_BYTES:
            raise ForkRefused("unproven_history")
        if not line.endswith(b"\n"):
            raise ForkPending
        record = json_object(line)
        if (
            not record
            or record.get("type") in {"compacted", "derived-from"}
            or record.get("isCompactSummary")
            or record.get("subtype") == "compact_boundary"
            or record.get("sessionId") not in (None, session)
            or record.get("requestSessionId") not in (None, session)
        ):
            raise ForkRefused("unproven_history")
        for item in normalise(record, client, session, review["adapter"]):
            kind = item["kind"]
            if kind == "user":
                review["started"] = True
            elif not review["started"] or kind == "unknown_boundary":
                raise ForkRefused("unproven_history" if startup else "unproven_start")
            elif kind == "assistant":
                review["answered"] = True
            context = item.get("context_id")
            if kind == "attribution":
                marker = item["marker"]
                if review.setdefault("owner", marker["user_id"]) != marker["user_id"]:
                    raise ForkRefused("conversation_stopped")
                context = marker["context_id"]
            if context is not None and context not in contexts:
                contexts.append(context)
            if len(contexts) > 1:
                raise ForkRefused("multiple_contexts")
        state["review_offset"] = handle.tell()
    # On a purportedly fresh start, an isolated user-role item could
    # just be injected setup. Require evidence of an actual exchange.
    if not review["started"] or (startup and not review.get("answered")):
        raise ForkRefused("unproven_history")
    if review.get("owner"):
        state["review_owner"] = review["owner"]
    state["adapter"] = review["adapter"]
    state.pop("review")
    return handle.tell()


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
    endpoint: str | None = None,
    proof_config: Path | None = None,
) -> None:
    # Anchors contain identities only and share the spool's size bounds.
    db.execute(
        "DELETE FROM anchors WHERE segment IS NULL AND event_id NOT IN (SELECT id FROM events)"
    )
    if not path.is_absolute():
        raise ValueError("host transcript path must be absolute")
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
        if state.get("awaiting_source_creation"):
            return
        if state["offset"] is not None:
            raise
        if not allow_new_file:
            state["fork_pending"] = True
        else:
            state.update(
                offset=0,
                awaiting_source_creation=True,
                path=str(path),
                profile_keys=fingerprints,
                observed_revocations=revocations,
            )
        return
    with os.fdopen(fd, "rb") as handle:
        details = os.fstat(handle.fileno())
        if not stat.S_ISREG(details.st_mode):
            raise ValueError("host transcript must be a regular file")
        header = handle.readline(MAX_RECORD_BYTES)
        if not header and (state["offset"] is None or state.get("awaiting_source_creation")):
            if allow_new_file or state.get("awaiting_source_creation"):
                state.update(
                    offset=0,
                    awaiting_source_creation=True,
                    path=str(path),
                    file_id=[details.st_dev, details.st_ino],
                    profile_keys=fingerprints,
                    observed_revocations=revocations,
                )
            else:
                state["fork_pending"] = True
            return
        if state["offset"] is None or state.get("awaiting_source_creation"):
            if header and len(header) < MAX_RECORD_BYTES and not header.endswith(b"\n"):
                state["fork_pending"] = True
                return
        if client == "codex":
            try:
                metadata = json.loads(header)
            except ValueError:
                raise ValueError("Codex transcript has no valid session header") from None
            if (
                metadata.get("type") != "session_meta"
                or conversation_id(metadata.get("payload", {}).get("id")) != session
            ):
                raise ValueError("Codex transcript belongs to a different conversation")
        file_id = [details.st_dev, details.st_ino]
        fresh_file = state.get("awaiting_source_creation") and state.get("path") == str(path)
        if fresh_file:
            state["offset"] = None
        if state["offset"] is None and (state.get("fork_pending") or state.get("recheck")):
            if state.get("file_id") and (
                state["file_id"][1] != file_id[1] or state.get("path") != str(path)
            ):
                raise ValueError("transcript changed during verification")
        changed = [
            scope
            for scope, epoch in revocations.items()
            if state.get("observed_revocations", {}).get(scope) != epoch
        ]
        if changed and (state["offset"] is not None or previous is not None):
            state["history_excluded"] = True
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
        if state.pop("resume_fence", False):
            state["history_excluded"] = True
            # The member resumed this conversation. What was written while it was
            # paused is still read, since a company named there counts, but none
            # of it is kept, and the next prompt needs a marker of its own.
            state.setdefault("revocation_cutovers", []).append(
                {"offset": details.st_size, "scopes": ["*"]}
            )
            block(db, state, "conversation_paused")
        # A start proven before any credential (a cloud session not yet paired)
        # holds nothing a first credential could wrongly inherit.
        if previous not in (None, {}) and previous != fingerprints:
            state["history_excluded"] = True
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
            state.update(file_id=file_id, path=str(path), history_checked=True)
            try:
                parent = fork_source(handle, client, session, deadline)
                if parent:
                    # A retry may see the entire first turn. Freeze what was
                    # inherited at the first observation, before any lookup.
                    state.setdefault("fork_boundary", details.st_size)
                    if not state.get("pause_checked"):
                        # A rewind never undoes a pause. Asked once: what the
                        # member does to either conversation later is its own.
                        paused = parent_paused(root_of(db), client, parent)
                        state["pause_checked"] = True
                        if paused:
                            state.update(conversation_paused=True, pause_inherited=True)
                            return
                    baseline = adopt_fork(
                        db,
                        state,
                        handle,
                        path,
                        client,
                        session,
                        parent,
                        endpoint,
                        proof_config,
                        deadline,
                    )
                    if state.get("recheck"):
                        # Revalidating an old fork never authorises a backfill.
                        state.setdefault("revocation_cutovers", []).append(
                            {"offset": details.st_size, "scopes": ["*"]}
                        )
                        if db.execute("SELECT 1 FROM anchors LIMIT 1").fetchone():
                            # Its next turn follows its own saved ones, not the parent's.
                            state["fork_parent"] = None
                elif fresh_file and not state.get("recheck"):
                    baseline = 0
                elif not has_prior_history(handle, details.st_size, client, session):
                    baseline = details.st_size
                else:
                    baseline = verify_history(
                        handle,
                        state,
                        client,
                        session,
                        details.st_size,
                        deadline,
                        startup=allow_new_file and not state.get("recheck"),
                    )
            except ForkPending:
                state["fork_pending"] = True
                return
            except ForkRefused as refused:
                state.pop("fork_pending", None)
                state.pop("recheck", None)
                if refused.reason == "unproven_start":
                    record_health(root_of(db), client, "unproven_start")
                discard_conversation(db, state, refused.reason)
                return
            for key in (
                "fork_pending",
                "fork_boundary",
                "awaiting_source_creation",
                "recheck",
                "review_offset",
            ):
                state.pop(key, None)
            state.update(
                offset=baseline,
                file_id=file_id,
                path=str(path),
                segment=None,
                tail=None,
                capture_turn_id=None,
            )
            if parent is None and not fresh_file:
                return
        # The inode on this path is the file's identity. A volume's device number
        # changes when the machine restarts, which replaces nothing.
        if (
            (state.get("file_id") or [None, None])[1] != file_id[1]
            or state.get("path") != str(path)
            or details.st_size < state["offset"]
        ):
            raise ValueError("host transcript replaced or truncated; pending capture retained")
        state["file_id"] = file_id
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
                    # Where a fork of this conversation can branch from: Codex
                    # names the record by ordinal, Claude copies it, so its place
                    # in this file identifies it.
                    ordinal = record.get("ordinal") if client == "codex" else offset
                    if type(ordinal) is int and ordinal >= 0:
                        if (
                            not previous_state.get("capture_stopped")
                            and state.get("blocked_reason") == "multiple_contexts"
                        ):
                            state.setdefault("second_company_ordinal", ordinal)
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


def adopt_fork(
    db, state, handle, path, client, session, parent, endpoint, proof_config, deadline
) -> int:
    """Take on a proven fork's inheritance and return where its own turns begin."""
    from plugin_connection import installation_proof

    token = installation_proof(proof_config, client) if proof_config and endpoint else None
    proof = prove_fork(
        handle,
        path,
        root_of(db),
        client,
        session,
        parent,
        endpoint=endpoint or "",
        token=token,
        deadline=deadline,
        boundary=state["fork_boundary"],
    )
    for context in proof["contexts"]:
        record_context_use(db, state, context)
    if state.get("capture_stopped"):
        raise ForkRefused("multiple_contexts")
    if proof["fork_parent"]:
        state["review_owner"] = proof["fork_parent"]["scope"][0]
    if client == "claude":
        # The parent's subagents returned their results to the window too. Its
        # spool read them up to its last hook; without one, all are read here.
        offsets = state.setdefault("parent_offsets", dict(proof["subagent_offsets"]))
        observed = observe_subagents(
            db, state, Path(proof["parent_path"]), parent, deadline, offsets=offsets
        )
        if state.get("capture_stopped"):
            raise ForkRefused("multiple_contexts")
        if not observed:
            raise ForkPending
        state.pop("parent_offsets", None)
    state["inherited_contexts"] = list(state.get("contexts_used", []))
    state["fork_parent"] = proof["fork_parent"]
    # Made here, not with the rest: a full spool must still open and drain.
    db.execute(
        "CREATE TABLE IF NOT EXISTS inherited (ordinal INTEGER PRIMARY KEY, host TEXT NOT NULL,"
        " event_id TEXT NOT NULL, owner TEXT NOT NULL, context INTEGER NOT NULL,"
        " generation TEXT NOT NULL)"
    )
    db.executemany(
        "INSERT OR REPLACE INTO inherited VALUES (?,?,?,?,?,?)",
        [(at, *point) for at, point in proof["inherited"].items()],
    )
    return proof["offset"]


def observe_subagents(
    db, state, path: Path, session: str, deadline: float, *, offsets=None
) -> bool:
    """Count company calls made inside this Claude conversation's subagents.

    Their transcripts sit beside the conversation's and are never captured, but
    their results return to it. A second company there must stop saving before
    this hook uploads the turn that relayed it, since Claude desktop's relayed
    connector calls never reach the server with this conversation's identity.
    Returns False when the budget or deadline ends the read early, so nothing
    uploads past an unread call.
    """
    if offsets is None:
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
    compatibility = check(endpoint, "upload", min(CAPABILITY_TIMEOUT_SECONDS, timeout / 2))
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
    opener = build_opener(ProxyHandler(proxies()), NoRedirects())
    try:
        with opener.open(request, timeout=max(0.05, deadline - time.monotonic())) as response:
            if response.status != 200:
                return unavailable(f"http_{response.status}")
            result = json.loads(response.read(4097))
    except HTTPError as exc:
        if exc.code == 409 and batch.get("historical"):
            return "conflict"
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


def settle_marker(db, state, client, session, configured, endpoint, config, deadline) -> None:
    """Ask Pensieve for the marker a turn is waiting on.

    A turn whose briefing failed (`unmarked`) asks for the marker it missed. A
    turn held for its first company asks once it has ended having used
    exactly one, so a one-prompt chat saves without another prompt. Only
    Pensieve confirms the destination, member and enabled sharing generation;
    without an answer the turn waits, unsent, for the conversation's next hook.
    """
    phase = state.get("phase")
    if phase not in {"unmarked", "holding"} or state.get("capture_stopped"):
        return
    held = phase == "holding"
    if held:
        at = aware_time(state.get("turn_occurred_at"))
        if at is None or datetime.now(timezone.utc) - at > HELD_MAX_AGE:
            return
        scope = state.get("scope")
        if not scope or scope[1] is not None:
            return
        # The first or second company may appear only in a child transcript.
        # Finish observing its calls before asking where the parent may save.
        if client == "claude" and not observe_subagents(
            db, state, Path(state["path"]), session, deadline
        ):
            return
        if len(state.get("contexts_used", [])) != 1:
            return
    from plugin_connection import installation_proof

    token = installation_proof(config, client)
    if token is None:
        if not held:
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
        attribute_late(db, state, marker, turn, client, session, configured)
    elif answered and not held:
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
    opener = build_opener(ProxyHandler(proxies()), NoRedirects())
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
    proof_config=None,
    turn_ended=False,
):
    """Resume one known spool, preserving its original ownership and identities.

    With ``proof_config``, a turn waiting on a marker (its briefing failed, or
    it is held for the first company) asks Pensieve for it with that config's
    installation proof (`settle_marker`).
    """
    source_error = None
    # A second hook must not append unverified parent events between subagent
    # observation and batch creation. Recovery uses this same nonblocking lock.
    with (
        private_lock(state_root / f"{client}-{session}.lock"),
        closing(connect_state(state_root, client, session)) as db,
    ):
        db.execute("BEGIN IMMEDIATE")
        state = load_state(db)
        if (
            not recover
            and isinstance(path, str)
            and state.get("capture_stopped")
            and state.get("blocked_reason")
            in {"capture_upgrade", "unproven_start", "unproven_history", "inherited_history"}
            and not state.get("history_checked")
        ):
            # A prior release may have refused the whole conversation. No
            # previously skipped turn can be uploaded during recovery.
            state.update(
                capture_stopped=False, offset=None, recheck=True, adapter={}, subagent_offsets={}
            )
        if recover and state.get("fork_pending"):
            return None  # Only this conversation's own hook has the installation proof.
        if not isinstance(path, str) and state["offset"] is None and not recover:
            state["fork_pending"] = True
        # A pause may precede even the creation of this fork's file. Preserve
        # the boundary until a scan can read it, including across retries.
        pause_mark = state_root / f"{client}-{session}.paused"
        if pause_mark.exists():
            state["resume_fence"] = True
        if state.get("capture_stopped") or state.get("conversation_paused"):
            # Stopped, or paused by its member: nothing more is read. Turns
            # queued before a pause were saved with their consent and still
            # upload, because a paused conversation may never be resumed.
            save_state(db, state)
            db.commit()
            flush(db, configured, client, session, endpoint, deadline)
            return None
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
                and state.get("phase") == "holding"
                and not state.get("turn_closed")
                and not (client == "claude" and state.get("adapter", {}).get("claude_end_turn"))
                and not (client == "codex" and turn_ended)
            ):
                # Another hook can catch a live turn between native writes.
                # Its current end of file does not prove the turn ended.
                return
            if proof_config is not None:
                settle_marker(
                    db, state, client, session, configured, endpoint, proof_config, deadline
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
                    endpoint=endpoint,
                    proof_config=proof_config,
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
        if not state.get("resume_fence") and source_error is None:
            pause_mark.unlink(missing_ok=True)
        flush(db, configured, client, session, endpoint, deadline)
    return source_error


def recover_sessions(client, current, configured, state_root, endpoint, deadline):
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
                    )
                except (OSError, ValueError, sqlite3.DatabaseError):
                    pass  # Busy or damaged spools must not strand other conversations.
                handle.seek(0)
                json.dump({"after": session}, handle)
                handle.truncate()
                handle.flush()
    except (OSError, ValueError, sqlite3.DatabaseError):
        pass  # Recovery is opportunistic; ordinary hooks retain the durable backlog.


def final_reply_written(path: object) -> bool:
    """Whether the transcript's newest assistant record ended its turn.

    Unknown counts as written: an unreadable tail, or one with no assistant
    record, leaves nothing to wait for.
    """
    tail = transcript_tail(path)
    for line in reversed(tail[0] if tail else []):
        record = json_object(line)
        if record and record.get("type") == "assistant":
            message = record.get("message")
            return isinstance(message, dict) and message.get("stop_reason") == "end_turn"
    return True


def await_final_reply(path: object) -> None:
    """Give Claude a moment to write the final reply its Stop reports."""
    deadline = time.monotonic() + CLAUDE_STOP_WAIT_SECONDS
    while not final_reply_written(path) and time.monotonic() < deadline:
        time.sleep(0.05)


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
    if cloud and not configured and event != "SessionEnd":
        configured = paired_profiles(config, client)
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
    if client == "claude" and event == "Stop" and payload.get("last_assistant_message"):
        await_final_reply(payload.get("transcript_path"))
    source_error = capture_session(
        client,
        session,
        payload.get("transcript_path"),
        configured,
        state_root,
        endpoint,
        deadline - (0.6 if ordinary else 0),
        allow_new_file=fresh,
        proof_config=config,
        turn_ended=event in {"Stop", "SessionEnd"},
    )
    notice = None
    # A failed scan prints nothing, so its notice waits for a prompt that can show it.
    if event == "UserPromptSubmit" and source_error is None:
        try:
            notice = conversation_notice(payload, client, session, state_root)
        except (OSError, ValueError, sqlite3.DatabaseError):
            pass  # A busy spool shows its notice on a later prompt.
    if ordinary and configured:
        recover_sessions(client, session, configured, state_root, endpoint, deadline)
    if source_error is not None:
        raise source_error
    return hook_output(event, notice)


def paired_profiles(config: Path, client: str) -> dict[str, str]:
    """This installation's profile, if its first Pensieve call has paired it since."""
    from context_briefing import request
    from plugin_connection import CONNECTION_ENDPOINT, connection, installation_proof

    token = installation_proof(config, client)
    if token is None:
        return {}
    try:
        connection(
            config, client, token, CONNECTION_ENDPOINT, lambda *a, **_k: request(*a, timeout=1)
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
                proof_config=config,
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
            state["history_excluded"] = True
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
    from capture_onboarding import latest_attribution

    if held:
        return "saving is paused on this machine"
    if spool.get("pending_verification"):
        return "the plugin is verifying this conversation’s history"
    if spool.get("stopped"):
        return NOTICES.get(spool.get("blocked_reason"), "Pensieve stopped saving it earlier")
    found = latest_attribution(payload.get("transcript_path"), client, session)
    marker = found[0] if found is not None else None
    if (marker is None or marker["context_id"] is None) and spool.get("segments"):
        # Pensieve named the destination after the transcript's newest marker
        # (`settle_marker`): the spool, not the transcript, knows it.
        return None
    if marker is not None and marker["context_id"] is None:
        # A member of several contexts: its turns are held until it uses one.
        return AWAITING_COMPANY
    if marker is None or marker["capture_generation"] is None:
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
    """Tell the member whether the plugin is set up and this conversation saved.

    Answered in the model's place, from local state only: the installation's
    profile, the briefing state, the transcript's newest marker and the spool are read,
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
    if paused:
        saving = "paused for this conversation"
    elif unsaved == AWAITING_COMPANY:
        saving = "not yet"
    else:
        saving = "off" if unsaved else "on"
    from context_briefing import read_state, state_path

    try:
        briefing = read_state(state_path(config, client, session))
    except (OSError, ValueError):
        briefing = {}
    lines = {**setup_lines(config, client, briefing), "Saving": saving}
    if unsaved:
        lines["Reason"] = unsaved
    if paused:
        lines["Resume"] = ("/" if client == "claude" else "$") + "pensieve:resume"
    if segments:
        lines["Context"] = context_label(briefing, segments[-1]["context"])
    if saved:
        newest_save = datetime.fromisoformat(max(s["last_saved_at"] for s in saved))
        lines["Last saved"] = newest_save.strftime("%Y-%m-%d %H:%M UTC")
    if queued:
        lines["Queued"] = f"{queued} {'entry' if queued == 1 else 'entries'}"
    if status.get("held_turns"):
        count = status["held_turns"]
        noun = "turn" if count == 1 else "turns"
        lines["Held"] = f"{count} {noun}, kept on this machine until they can be saved"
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
    title = "Pensieve status"
    rows = "\n".join(f"{k}: {v}" for k, v in lines.items())
    return command_answer(payload, client, f"{title}\n{'─' * len(title)}\n{rows}")


def setup_lines(config: Path, client: str, briefing: dict) -> dict:
    """Whether the plugin is set up here: its hooks, its sign-in and the briefing.

    The three things a member cannot otherwise see, and the last step of setup.
    The hooks line is constant: this reply is the hook's own, so a member
    reading it has hooks that run. The sign-in is known only once a hook has
    connected with it, so its absence is "not confirmed", never "no".
    """
    from plugin_connection import SIGN_IN, paired_profile

    profile = paired_profile(config, client)
    if profile is None:
        signed_in = (
            "not confirmed yet; ask your AI something about your company, then check again. "
            f"If this stays, {SIGN_IN[client]}"
        )
        context = "not loaded; it loads once signed in"
    elif briefing.get("briefed_user_id") == profile["user_id"]:
        signed_in, context = "yes", "loaded in this conversation"
    else:
        signed_in, context = "yes", "not loaded yet; send a message, then check again"
    return {"Hooks": "running", "Signed in": signed_in, "Company context": context}


def context_label(briefing: dict, context: int) -> str:
    """`Name - id` when the briefing hook stored this context's name, else the id alone."""
    named = briefing.get("context")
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
    # No spool or transcript access is needed while paused.
    (state_root / f"{client}-{session}.paused").touch(mode=0o600)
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
    "inherited_history": "it continues another conversation (a fork or a rewind) whose "
    "company this machine and Pensieve cannot establish; a new conversation saves again",
    "capture_upgrade": "the plugin was updated while it was open and can no longer vouch for "
    "which companies its earlier turns used; anything saved before that stays saved, and a "
    "new conversation saves again",
    "multiple_contexts": "it used a second company, so saving stopped to keep the two apart; "
    "anything saved before that stays saved, and a new conversation saves again",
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
    "pause_inherited": "the conversation it was forked or rewound from is paused, so it "
    "started paused; the plugin's resume command turns saving on for this one",
}
# The stops for good that only this machine knows of, each told once.
STOP_NOTICES = {
    "unproven_start",
    "unproven_history",
    "inherited_history",
    "capture_upgrade",
    "conversation_stopped",
}
AWAITING_COMPANY = (
    "it has not used a company yet; once it does, it saves from its first turn if that "
    "company has transcript sharing on"
)
FAILING_UPLOADS = 3
# Delivery statuses where the service answered for this context, each with its own notice.
REFUSED_STATUSES = {"service_hold", "capture_disabled", "forbidden"}


def notice_reason(db, state: dict, health: dict | None) -> str | None:
    if state.get("conversation_paused") and state.get("pause_inherited"):
        return "pause_inherited"
    if state.get("capture_stopped"):
        reason = state.get("blocked_reason")
        # A second company is left out: the service's briefing says that one.
        return reason if reason in STOP_NOTICES else None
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
        if state.get("fork_pending") or state.get("recheck"):
            result["pending_verification"] = True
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
