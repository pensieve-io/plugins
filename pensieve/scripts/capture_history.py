"""One approved local-history import. No transcript text is saved to the checkpoint."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import sys
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid5

from capture_adapters import aware_time, capture_id, claude_call_contexts, normalise
from capture_config import CONFIG_PATH, encoded, private_file, private_lock, save_private_json
from capture_fork import (
    ForkPending,
    ForkRefused,
    claude_prefix,
    fork_source,
    open_private,
    parent_offsets,
    parent_spool,
)
from capture_pause import is_paused
from capture_protocol import MAX_BATCH_BYTES, MAX_BATCH_EVENTS
from capture_state import clean_content
from context_receipt import conversation_id, json_object
from conversation_capture import MAX_RECORD_BYTES, STATE_PATH, UPLOAD_ENDPOINT, upload
from plugin_connection import paired_profile

PROGRESS_ENDPOINT = "https://mcp.pensieve.uk/hooks/history"
# Keep the live spool's counter independent of imports, even when the user
# subsequently widens the time range. The native offset orders historical events.
HISTORY_BASE = 1 << 52  # Leave room below Number.MAX_SAFE_INTEGER on web.


class Skip(ValueError):
    """The file is ineligible or its provenance cannot be established."""


class Retry(Exception):
    """Keep the current file at the head of the queue for the next hook."""


def discover(home: Path, client: str) -> dict[str, Path]:
    roots = (
        [home / ".claude" / "projects"]
        if client == "claude"
        else [home / ".codex" / name for name in ("sessions", "archived_sessions")]
    )
    paths = {}
    for root in roots:
        if root.is_symlink() or root.parent.is_symlink():
            continue
        for folder, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [name for name in dirs if name != "subagents"]
            for name in files:
                path = Path(folder) / name
                if path.suffix != ".jsonl" or path.is_symlink():
                    continue
                session = conversation_id(path.stem if client == "claude" else path.stem[-36:])
                if session:
                    # An ambiguous duplicate is not a reason to choose one copy.
                    paths[session] = path if session not in paths else None
    return {session: path for session, path in sorted(paths.items()) if path}


def records(handle):
    while True:
        offset = handle.tell()
        line = handle.readline(MAX_RECORD_BYTES + 1)
        if not line:
            return
        if len(line) > MAX_RECORD_BYTES or not line.endswith(b"\n"):
            raise Skip
        record = json_object(line)
        if not record:
            raise Skip
        yield offset, record


def check_local(root, client, session, grant, owner):
    if is_paused(root):
        raise Retry
    if (root / f"{client}-{session}.paused").exists():
        raise Skip
    path = root / f"{client}-{session}.sqlite3"
    if not path.exists():
        return None
    db = parent_spool(root, client, session)
    if db is None:
        raise Skip
    with closing(db):
        row = db.execute("SELECT body FROM state WHERE id=1").fetchone()
        if not row:
            raise Skip
        state = json.loads(row[0])
        if (
            any(
                state.get(k)
                for k in (
                    "conversation_paused",
                    "capture_paused",
                    "resume_fence",
                    "history_excluded",
                    "revocation_cutovers",
                    "profile_cutovers",
                )
            )
            or state.get("blocked_reason")
            in {
                "conversation_stopped",
                "multiple_contexts",
                "credential_removed",
                "credential_changed",
                "conversation_paused",
            }
            or set(state.get("contexts_used", [])) - {grant["context_id"]}
            or state.get("review_owner", owner) != owner
            or db.execute("SELECT 1 FROM events LIMIT 1").fetchone()
            or db.execute(
                "SELECT 1 FROM segments WHERE retired=1 OR owner<>? OR context<>? OR generation<>? LIMIT 1",
                (owner, grant["context_id"], grant["generation"]),
            ).fetchone()
        ):
            raise Skip

        return state


def check_subagents(path, session, context):
    directory = path.with_suffix("") / "subagents"
    if directory.is_symlink() or directory.parent.is_symlink():
        raise Skip
    for child in directory.glob("agent-*.jsonl"):
        with open_private(child) as handle:
            for _, record in records(handle):
                if set(claude_call_contexts(record, session)) - {context}:
                    raise Skip


def read_session(paths, session, client, root, grant, owner, key, visited=()):
    """Verify the complete window before making even its first batch available."""
    if session in visited or len(visited) >= 32 or session not in paths:
        raise Skip
    spool = check_local(root, client, session, grant, owner)
    path = paths[session]
    since = aware_time(grant["since"])
    until = aware_time(grant["until"])
    if not until or (grant["since"] and not since):
        raise Skip
    context = grant["context_id"]
    events = []
    anchors = {}
    parent_ref = None
    assigned = False
    boundary = 0
    with open_private(path) as handle:
        info = os.fstat(handle.fileno())
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
            raise Skip
        if spool and not spool.get("capture_stopped"):
            # Live capture owns unread bytes, including its in-flight turn.
            if (
                spool.get("offset") != info.st_size
                or spool.get("path") != str(path)
                or not spool.get("file_id")
                or spool["file_id"][1] != info.st_ino
            ):
                raise Skip
        header = next(records(handle), (0, {}))[1]
        meta = header.get("payload") or {}
        if client == "codex":
            if (
                header.get("type") != "session_meta"
                or meta.get("id") != session
                or isinstance(meta.get("source"), dict)
            ):
                raise Skip
        else:
            check_subagents(path, session, context)
        deadline = time.monotonic() + 60
        parent = fork_source(handle, client, session, deadline)
        if parent:
            _, known, assigned = read_session(
                paths, parent, client, root, grant, owner, key, visited + (session,)
            )
            if client == "claude":
                offsets = parent_offsets(paths[parent], deadline)
                boundary, shared, used = claude_prefix(handle, offsets, session, parent, deadline)
                if used - {context}:
                    raise Skip
                last = max((index for index in shared if index in known), default=None)
            else:
                end = meta.get("forked_from_ordinal_exclusive")
                # A history import has no live hook boundary. Only accept
                # records written since this particular fork was created.
                created = aware_time(meta.get("timestamp")) or aware_time(header.get("timestamp"))
                if type(end) is not int or end <= 0 or not created:
                    raise Skip
                last = end - 1
            if last in known:
                parent_ref = {"host_conversation_id": parent, "event_id": known[last]}
        elif meta.get("forked_from_id") or header.get("type") == "derived-from":
            raise Skip
        handle.seek(boundary)
        adapter = {}
        turn = None
        eligible = False
        for offset, record in records(handle):
            if (
                record.get("sessionId") not in (None, session)
                or record.get("requestSessionId") not in (None, session)
                or record.get("type") in {"compacted", "derived-from"}
                or record.get("isCompactSummary")
                or record.get("subtype") == "compact_boundary"
            ):
                raise Skip
            ordinal = offset if client == "claude" else record.get("ordinal")
            for index, item in enumerate(normalise(record, client, session, adapter, turn)):
                kind = item["kind"]
                if kind == "unknown_boundary":
                    raise Skip
                if kind == "context_use":
                    if item["context_id"] != context:
                        raise Skip
                    continue
                if kind == "attribution":
                    marker = item["marker"]
                    if (
                        marker["user_id"] != owner
                        or marker["context_id"] not in (None, context)
                        or marker.get("consent") == "declined"
                        or marker["capture_generation"] not in (None, grant["generation"])
                    ):
                        raise Skip
                    if marker["context_id"] == context:
                        if not marker["capture_generation"] and marker.get("consent") != "unknown":
                            raise Skip
                        assigned = True
                    continue
                if kind not in {"user", "assistant"}:
                    continue
                stamp = aware_time(record.get("timestamp"))
                if parent and client == "codex" and (not stamp or stamp < created):
                    raise Skip
                identity = f"{client}:{session}:{offset}:{index}"
                if kind == "user":
                    turn = capture_id(item.get("native_turn_id")) or identity
                    eligible = bool(stamp and stamp < until and (not since or stamp >= since))
                if not eligible or not stamp or stamp >= until or (since and stamp < since):
                    continue
                text, truncated = clean_content(item["content"], [key])
                if not text:
                    continue
                if index >= 4096 or offset >= 1 << 40:
                    raise Skip
                capture = {"turn_id": turn}
                if parent_ref:
                    capture["parent"] = parent_ref
                events.append(
                    {
                        "event_id": identity,
                        "sequence": HISTORY_BASE + (offset << 12) + index,
                        "kind": kind,
                        "content": text,
                        "occurred_at": stamp.isoformat(),
                        "truncated": truncated or item.get("truncated", False),
                        "capture": capture,
                    }
                )
                parent_ref = {"host_conversation_id": session, "event_id": identity}
                if type(ordinal) is int:
                    anchors[ordinal] = identity
        if os.fstat(handle.fileno()).st_mtime_ns != info.st_mtime_ns:
            raise Skip
    return events, anchors, assigned


def batches(client, session, grant, events):
    segment = uuid5(UUID(grant["import_id"]), session)
    base = {
        "client": client,
        "context_id": grant["context_id"],
        "segment_id": str(segment),
        "host_conversation_id": session,
        "capture_generation": grant["generation"],
        "import_id": grant["import_id"],
    }
    start = 0
    while start < len(events):
        end = min(len(events), start + MAX_BATCH_EVENTS)
        while True:
            group = events[start:end]
            batch_id = str(uuid5(segment, group[0]["event_id"]))
            body = encoded(dict(base, batch_id=batch_id, events=group))
            if len(body) <= MAX_BATCH_BYTES:
                break
            if end == start + 1:
                raise Skip
            end = start + (end - start) // 2
        yield {
            "historical": True,
            "id": batch_id,
            "segment": str(segment),
            "body": body,
            "sha": hashlib.sha256(body).hexdigest(),
            "event_ids": json.dumps([e["event_id"] for e in group]),
        }
        start = end


def run(client, import_id, profile, home, root):
    from context_briefing import request

    owner, key = profile["user_id"], profile["upload_key"]
    checkpoint = root / f"history-{client}.json"
    progress = {
        "client": client,
        "import_id": import_id,
        "status": "running",
        "scanned": 0,
        "skipped": 0,
        "total": 0,
    }
    try:
        previous = json.loads(private_file(checkpoint, 65536))
        if previous["import_id"] == import_id:
            progress.update({name: previous[name] for name in ("scanned", "total", "skipped")})
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        previous = {}

    def report():
        code, result = request(PROGRESS_ENDPOINT, key, progress, timeout=8)
        if code != 200 or not result or result.get("import_id") != import_id:
            raise Retry
        return result

    if is_paused(root):
        return
    grant = report()
    paths = discover(home, client)
    fingerprint = hashlib.sha256(encoded(list(paths))).hexdigest()
    if previous.get("fingerprint") != fingerprint:
        progress.update(scanned=0, skipped=0)
    progress["total"] = len(paths)
    report()
    for session in list(paths)[progress["scanned"] :]:
        try:
            events, _, assigned = read_session(paths, session, client, root, grant, owner, key)
            if not events or not (assigned or grant["include_unassigned"]):
                raise Skip
            for batch in batches(client, session, grant, events):
                check_local(root, client, session, grant, owner)
                result = upload(batch, key, UPLOAD_ENDPOINT, 15)
                status = result.get("status") if isinstance(result, dict) else result
                if status in {"deleted", "capture_disabled", "conflict"}:
                    raise Skip
                if status != "accepted":
                    raise Retry
        except (
            ForkPending,
            ForkRefused,
            OSError,
            sqlite3.Error,
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
        ):
            progress["skipped"] += 1
        progress["scanned"] += 1
        save_private_json(checkpoint, dict(progress, fingerprint=fingerprint))
        if progress["scanned"] % 10 == 0:
            report()
    progress["status"] = "completed"
    report()
    checkpoint.unlink(missing_ok=True)


def main():
    client, import_id = sys.argv[1:]
    if client not in {"codex", "claude"} or not conversation_id(import_id):
        return
    profile = paired_profile(CONFIG_PATH, client)
    if profile:
        try:
            with private_lock(STATE_PATH / f"history-{client}.lock"):
                run(client, import_id, profile, Path.home(), STATE_PATH)
        except (Retry, BlockingIOError):
            pass


if __name__ == "__main__":
    main()
