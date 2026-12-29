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
    codex_points,
    fork_source,
    open_private,
    parent_offsets,
    parent_spool,
)
from capture_pause import is_paused
from capture_protocol import MAX_BATCH_BYTES, MAX_BATCH_EVENTS
from capture_state import clean_content
from context_receipt import conversation_id, json_object
from conversation_capture import STATE_PATH, UPLOAD_ENDPOINT, upload
from plugin_connection import paired_profile

PROGRESS_ENDPOINT = "https://mcp.pensieve.uk/hooks/history"
# Keep the live spool's counter independent of imports, even when the user
# subsequently widens the time range. The native offset orders historical events.
HISTORY_BASE = 1 << 52  # Leave room below Number.MAX_SAFE_INTEGER on web.
# No hook deadline applies here, so a record holding a pasted image is read
# rather than costing the member the whole conversation.
MAX_RECORD_BYTES = 64 * 1024 * 1024
MAX_CHECKPOINT_BYTES = 8 * 1024 * 1024  # About a hundred thousand chats.
MAX_ITEMS = 4095  # Item places in one record; the last is a completed turn's end.


class Skip(ValueError):
    """The file is ineligible or its provenance cannot be established."""


class Open(Exception):
    """The chat is still being written or saved, so a later session looks again."""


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
        if len(line) > MAX_RECORD_BYTES:
            raise Skip
        if not line.endswith(b"\n"):
            raise Open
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
            or db.execute(
                "SELECT 1 FROM segments WHERE retired=1 OR owner<>? OR context<>? OR generation<>? LIMIT 1",
                (owner, grant["context_id"], grant["generation"]),
            ).fetchone()
        ):
            raise Skip
        if db.execute("SELECT 1 FROM events LIMIT 1").fetchone():
            raise Open
        return state


def live_lost(spool) -> bool:
    """Whether live saving gave up turns here, other than at the member's word.

    `check_local` has already refused every chat they paused or stopped.
    """
    return bool(spool.get("capture_stopped") or spool.get("unsaved_turns"))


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
    # What follows approval is live saving's, unless it lost some of it.
    recovering = bool(spool and live_lost(spool))
    shared_here = False
    context = grant["context_id"]
    events = []
    anchors = {}
    parent_ref = None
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
                or spool.get("phase") in {"unmarked", "holding"}
            ):
                raise Open
        header = next(records(handle), (0, {}))[1]
        meta = header.get("payload") or {}
        if client == "codex":
            if header.get("type") != "session_meta" or meta.get("id") != session:
                raise Skip
            if isinstance(meta.get("source"), dict):
                return [], {}  # A subagent's own thread, not a conversation.
        else:
            check_subagents(path, session, context)
        deadline = time.monotonic() + 60
        parent = fork_source(handle, client, session, deadline)
        if parent:
            _, known = read_session(
                paths, parent, client, root, grant, owner, key, visited + (session,)
            )
            if client == "claude":
                offsets = parent_offsets(paths[parent], deadline)
                boundary, shared, used, complete = claude_prefix(
                    handle, offsets, session, parent, deadline
                )
                if used - {context} or not complete:
                    raise Skip
                last = max((at for _, at in shared if at in known), default=None)
            else:
                end = meta.get("forked_from_ordinal_exclusive")
                # A history import has no live hook boundary. Only accept
                # records written since this particular fork was created.
                created = aware_time(meta.get("timestamp")) or aware_time(header.get("timestamp"))
                if type(end) is not int or end <= 0 or not created:
                    raise Skip
                last = max(codex_points(known, {}, paths[parent], end, deadline), default=None)
            if last in known:
                parent_ref = {"host_conversation_id": parent, "event_id": known[last]}
        elif meta.get("forked_from_id") or header.get("type") == "derived-from":
            raise Skip
        handle.seek(boundary)
        adapter = {}
        turn = None
        eligible = False
        started = parent is not None
        answer = None  # The unfinished turn's latest saved reply: (place, time).
        closed = False

        def add(
            place, kind, stamp, *, content="", truncated=False, completion=None, scheduled=False
        ):
            nonlocal parent_ref
            at, index = place
            identity = f"{client}:{session}:{at}:{index}"
            capture = {"turn_id": turn}
            if parent_ref:
                capture["parent"] = parent_ref
            if completion:
                capture["completion"] = completion
            if scheduled:
                capture["scheduled"] = True
            events.append(
                {
                    "event_id": identity,
                    "sequence": HISTORY_BASE + (at << 12) + index,
                    "kind": kind,
                    "content": content,
                    "occurred_at": stamp.isoformat(),
                    "truncated": truncated,
                    "capture": capture,
                }
            )
            parent_ref = {"host_conversation_id": session, "event_id": identity}
            return identity

        def finish(ended):
            # Claude marks a finished turn only where a Stop hook ran, which it
            # did not before the plugin. The reply's own end says the same.
            nonlocal answer
            if ended and answer:
                add((answer[0], MAX_ITEMS), "turn_end", answer[1], completion="completed")
            answer = None

        for offset, record in records(handle):
            if (
                record.get("sessionId") not in (None, session)
                or record.get("requestSessionId") not in (None, session)
                or record.get("type") == "derived-from"
            ):
                raise Skip
            # Compaction keeps the original records, so a file that opened with
            # a prompt still shows everything the window was given.
            if not started and (
                record.get("type") == "compacted"
                or record.get("isCompactSummary")
                or record.get("subtype") == "compact_boundary"
            ):
                raise Skip
            ordinal = offset if client == "claude" else record.get("ordinal")
            ended = adapter.get("claude_end_turn")
            for index, item in enumerate(normalise(record, client, session, adapter, turn)):
                kind = item["kind"]
                if kind == "unknown_boundary":
                    parent_ref = None  # A rewind: new work no longer follows it.
                    continue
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
                        shared_here = shared_here or bool(marker["capture_generation"])
                    continue
                if kind not in {"user", "mid_run", "assistant", "turn_end"}:
                    continue
                stamp = aware_time(record.get("timestamp"))
                if parent and client == "codex" and (not stamp or stamp < created):
                    raise Skip
                if index >= MAX_ITEMS or offset >= 1 << 40:
                    raise Skip
                if kind == "user":
                    finish(ended)
                    started, closed = True, False
                    turn = capture_id(item.get("native_turn_id")) or (
                        f"{client}:{session}:{offset}:{index}"
                    )
                    eligible = bool(
                        stamp and (recovering or stamp < until) and (not since or stamp >= since)
                    )
                if (
                    not eligible
                    or not stamp
                    or (stamp >= until and not recovering)
                    or (since and stamp < since)
                ):
                    continue
                if kind == "turn_end":
                    add((offset, index), kind, stamp, completion=item["completion"])
                    answer, closed = None, True
                    continue
                text, truncated = clean_content(item["content"], [key])
                if not text:
                    continue
                identity = add(
                    (offset, index),
                    "user" if kind == "mid_run" else kind,
                    stamp,
                    content=text,
                    truncated=truncated or item.get("truncated", False),
                    scheduled=item.get("scheduled", False),
                )
                if not closed:
                    # A message the member sent after a reply is not finished by it.
                    answer = (offset, stamp) if kind == "assistant" else None
                if type(ordinal) is int:
                    anchors[ordinal] = identity
        finish(adapter.get("claude_end_turn"))
        if os.fstat(handle.fileno()).st_mtime_ns != info.st_mtime_ns:
            raise Open
    if recovering and not shared_here:
        # Never shared, so nothing after approval was live saving's to lose.
        events = [e for e in events if aware_time(e["occurred_at"]) < until]
        kept = {e["event_id"] for e in events}
        anchors = {place: identity for place, identity in anchors.items() if identity in kept}
    return events, anchors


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
            # The same events make the same batch; a chat that grew makes a new one.
            batch_id = str(uuid5(segment, hashlib.sha256(encoded(group)).hexdigest()))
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


def modified(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


def run(client, import_id, profile, home, root):
    """Import what this computer still owes. Every session asks again.

    The checkpoint names each chat already dealt with and when it last changed.
    One left out on purpose stays out; one that was open, or that live saving
    then lost turns of, is looked at again.
    """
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
    done = {}  # Chat: [when it last changed, whether it was left out].
    try:
        previous = json.loads(private_file(checkpoint, MAX_CHECKPOINT_BYTES))
        if previous["progress"]["import_id"] == import_id:
            progress, done = previous["progress"], previous["done"]
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass

    def report():
        code, result = request(PROGRESS_ENDPOINT, key, progress, timeout=8)
        if code != 200 or not result or result.get("import_id") != import_id:
            raise Retry
        return result

    if is_paused(root):
        return
    grant = report()
    since, until = aware_time(grant["since"]), aware_time(grant["until"])
    paths = discover(home, client)
    owed = [s for s in paths if s not in done or done[s][0] != modified(paths[s])]
    settled = set(paths) - set(owed)
    progress.update(
        total=len(paths),
        scanned=len(settled),
        skipped=sum(done[session][1] for session in settled),
    )

    def send(session, changed):
        # Untouched since before the range: nothing in it can be imported.
        if since and changed < since.timestamp() * 1e9:
            return
        sent = session in done and not done[session][1]
        if sent:
            spool = check_local(root, client, session, grant, owner)
            if (
                spool
                and not live_lost(spool)
                and spool.get("offset") == paths[session].stat().st_size
            ):
                return
        events, _ = read_session(paths, session, client, root, grant, owner, key)
        if sent:  # Everything up to the approval went the first time.
            events = [e for e in events if aware_time(e["occurred_at"]) >= until]
        for batch in batches(client, session, grant, events):
            check_local(root, client, session, grant, owner)
            if progress["status"] != "running":
                # A later look shows as an import only once it finds something.
                progress["status"] = "running"
                report()
            result = upload(batch, key, UPLOAD_ENDPOINT, 15)
            status = result.get("status") if isinstance(result, dict) else result
            if status in {"deleted", "capture_disabled", "conflict"}:
                raise Skip
            if status != "accepted":
                raise Retry

    def save():
        kept = {session: done[session] for session in paths if session in done}
        save_private_json(checkpoint, {"progress": progress, "done": kept})

    if progress["status"] == "running":
        report()
    try:
        for session in owed:
            changed = modified(paths[session])
            try:
                send(session, changed)
                done[session] = [changed, False]
            except (Open, ForkPending, OSError, sqlite3.Error):
                pass  # Not left out: the next session looks again.
            except (ForkRefused, ValueError, TypeError, AttributeError, KeyError):
                done[session] = [changed, True]
                progress["skipped"] += 1
            progress["scanned"] += 1
            if progress["scanned"] % 10 == 0:
                save()
                if progress["status"] == "running":
                    report()
        progress["status"] = "completed"
        report()
    finally:
        save()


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
