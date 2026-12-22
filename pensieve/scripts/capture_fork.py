"""Prove what a forked conversation inherited, so it can be saved as a branch.

A fork (Claude's `--fork-session`, a desktop rewind or an edited earlier
message, Codex's `fork`) is a new host conversation whose window already holds
its parent's turns. It may be saved only when this machine can prove which
company those turns used; it then saves its own new turns, linked to the
parent's last shared one, and never uploads an inherited turn again.

The proof is the parent's own record: its spool here, read with the current
exposure parser, or else Pensieve's record of the parent's one company. The
fork's copied history and the parent's unread tail are read again as well, so
nothing the window holds is taken on trust. Without either record, a complete
copied history (Claude's) is its own proof. Any doubt refuses the fork.

The branch point is the last *saved* event the fork still holds, whichever
ancestor saved it. Each fork keeps the saved events it inherited (`inherited`),
so a fork of a fork finds them without walking back through its ancestors.
"""

from __future__ import annotations

import copy
import os
import sqlite3
import stat
import time
from contextlib import closing, nullcontext
from pathlib import Path

from capture_adapters import normalise, parse_marker
from capture_state import CONTEXT_BOUNDARY_VERSION
from context_receipt import accepted_contexts, conversation_id, json_object

# A fork's source is named among its first records, before any turn.
HEADER_RECORDS = 64
MAX_HEADER_RECORD_BYTES = 1024 * 1024
# The parent's turns written since its last hook: read again, or not vouched for.
MAX_TAIL_BYTES = 4 * 1024 * 1024
LOOKUP_TIMEOUT_SECONDS = 1.0


class ForkPending(Exception):
    """This hook could not decide; the conversation's next hook asks again."""


class ForkRefused(Exception):
    """The inherited history cannot be saved; the reason names the stop."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def copied_from(handle, session: str, deadline: float) -> str | None:
    """The conversation whose model requests a Claude transcript was copied from.

    Claude Code's `--fork-session` names no source. It copies the parent's
    records under the new id and stamps each copied model answer with the
    conversation that requested it (`requestSessionId`); a conversation's own
    answers carry none. The last such stamp names the nearest ancestor that
    answered anything, which `claude_prefix` then checks record by record.
    """
    handle.seek(0)
    source = None
    for _offset, line in complete_lines(handle, deadline):
        if b'"requestSessionId"' not in line:
            continue
        record = json_object(line) or {}
        named = conversation_id(record.get("requestSessionId"))
        if named is not None and named != session:
            source = named
    return source


def fork_source(handle, client: str, session: str, deadline: float) -> str | None:
    """The conversation this one was forked from, if its transcript says.

    Raises `ForkPending` when the transcript could not be read in time.
    """
    handle.seek(0)
    for index in range(HEADER_RECORDS):
        line = handle.readline(MAX_HEADER_RECORD_BYTES + 1)
        record = json_object(line) if line.endswith(b"\n") else None
        if record is None:
            return None
        if client == "codex":
            payload = record.get("payload")
            source = payload.get("forked_from_id") if isinstance(payload, dict) else None
            parent = conversation_id(source) if index == 0 else None
            return parent if parent != session else None
        if record.get("type") == "derived-from":
            sessions = record.get("sessions")
            if (
                isinstance(sessions, list)
                and len(sessions) == 1
                and isinstance(sessions[0], dict)
                and sessions[0].get("type") == "claude_code_session"
                and sessions[0].get("via") == "fork"
            ):
                parent = conversation_id(sessions[0].get("id"))
                return parent if parent != session else None
            return None
        if "uuid" in record:
            break  # Its turns have begun; no source was named before them.
    return copied_from(handle, session, deadline) if client == "claude" else None


def record_contexts(record: dict, client: str, session: str, parent: str, adapter: dict) -> set:
    """Every company one transcript record shows the window was given."""
    used = {
        item["context_id"]
        for item in normalise(record, client, session, adapter)
        if item["kind"] == "context_use"
    }
    # A copied briefing still names the conversation it was first delivered to.
    for text in accepted_contexts(record, session, session, client):
        for owner in (session, parent):
            marker = parse_marker(text, client, owner)
            if marker and marker["context_id"] is not None:
                used.add(marker["context_id"])
    return used


def complete_lines(handle, deadline: float):
    """Each finished record with its offset; a partial last line is left for later."""
    while True:
        offset = handle.tell()
        line = handle.readline()
        if not line.endswith(b"\n"):
            if line:
                raise ForkPending
            return
        if time.monotonic() >= deadline:
            raise ForkPending
        yield offset, line


def open_private(path: Path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    handle = os.fdopen(os.open(path, flags), "rb")
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        raise OSError("not a regular file")
    return handle


def parent_offsets(path: Path, deadline: float) -> dict[str, int]:
    """Where each of the parent's records sits in its own transcript, by record id."""
    known = {}
    with open_private(path) as handle:
        for offset, line in complete_lines(handle, deadline):
            record = json_object(line)
            if record and isinstance(record.get("uuid"), str):
                known[record["uuid"]] = offset
    return known


def claude_prefix(handle, known: dict, session: str, parent: str, deadline: float):
    """Where the copied history ends, what it covers, its companies and its completeness.

    `shared` pairs each copied record's place here with its place in the
    parent. A complete history opens with a prompt and was never compacted, so
    it shows everything the window was given.

    A copied record keeps its parent's record id, so the fork's own turns begin
    at the first id the parent never wrote. None may be copied after that: a
    later one would be an inherited turn uploaded as new.
    """
    handle.seek(0)
    shared, used, adapter, boundary = [], set(), {}, None
    opened, compacted = None, False
    for offset, line in complete_lines(handle, deadline):
        record = json_object(line)
        if record is None:
            raise ForkRefused("inherited_history")
        inherited = record.get("uuid") in known
        if boundary is None and "uuid" in record and not inherited:
            boundary = offset
        if boundary is not None:
            # A record the parent wrote, or an answer another conversation
            # requested, is a copy: after the fork's own turns began it would
            # be an inherited turn uploaded as new.
            if inherited or conversation_id(record.get("requestSessionId")) not in (None, session):
                raise ForkRefused("inherited_history")
            continue
        if inherited:
            shared.append((offset, known[record["uuid"]]))
        if opened is None and record.get("type") in {"user", "assistant"}:
            opened = record["type"]
        compacted |= bool(record.get("isCompactSummary")) or (
            record.get("subtype") == "compact_boundary"
        )
        used |= record_contexts(record, "claude", session, parent, adapter)
    if not shared:
        # Claude may have written only the derived-from header so far.
        if boundary is None:
            raise ForkPending
        raise ForkRefused("inherited_history")
    end = handle.tell() if boundary is None else boundary
    return end, shared, used, opened == "user" and not compacted


def codex_prefix(handle, session: str, parent: str, deadline: float, boundary: int):
    """Everything written before this fork's first hook is inherited, never uploaded."""
    handle.seek(0)
    used, adapter = set(), {}
    while handle.tell() < boundary:
        line = handle.readline()
        if not line.endswith(b"\n") or time.monotonic() >= deadline:
            raise ForkPending
        record = json_object(line)
        if record is None:
            raise ForkRefused("inherited_history")
        used |= record_contexts(record, "codex", session, parent, adapter)
    return handle.tell(), used


def parent_spool(root: Path, client: str, parent: str):
    """The parent's spool on this machine, opened read-only, or None without one."""
    path = root / f"{client}-{parent}.sqlite3"
    try:
        info = path.lstat()
    except OSError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_uid != os.getuid()
    ):
        return None
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)
    db.row_factory = sqlite3.Row
    return db


def spool_state(db) -> dict:
    row = db.execute("SELECT body FROM state WHERE id=1").fetchone()
    return (json_object(row[0]) if row else None) or {}


def parent_paused(root: Path, client: str, parent: str) -> bool:
    """Whether the member has paused saving on the conversation this one continues."""
    try:
        spool = parent_spool(root, client, parent)
        if spool is None:
            return False
        with closing(spool) as db:
            return bool(spool_state(db).get("conversation_paused"))
    except sqlite3.OperationalError:
        raise ForkPending from None  # The parent's own hook holds its spool.
    except sqlite3.DatabaseError:
        return False


def vouched(db, client: str, parent: str, deadline: float) -> tuple[dict, set] | None:
    """The parent's state and companies, when its spool observed its whole history.

    A spool read by an older parser, stopped, or reset cannot vouch. What the
    parent wrote after its last hook is read here, since the fork may hold it.
    """
    state = spool_state(db)
    if (
        state.get("context_boundary_version") != CONTEXT_BOUNDARY_VERSION
        or type(state.get("offset")) is not int
        or not isinstance(state.get("path"), str)
    ):
        return None
    used = set(state.get("contexts_used") or [])
    if state.get("capture_stopped"):
        if state.get("blocked_reason") != "multiple_contexts":
            return None
        if "second_company_ordinal" not in state or len(used) != 2:
            raise ForkRefused("multiple_contexts")
    try:
        handle = open_private(Path(state["path"]))
    except OSError:
        return None
    with handle:
        details = os.fstat(handle.fileno())
        unread = details.st_size - state["offset"]
        if (state.get("file_id") or [None, None])[
            1
        ] != details.st_ino or not 0 <= unread <= MAX_TAIL_BYTES:
            return None
        handle.seek(state["offset"])
        adapter = copy.deepcopy(state.get("adapter") or {})
        for _offset, line in complete_lines(handle, deadline):
            record = json_object(line)
            if record is None:
                return None
            used |= record_contexts(record, client, parent, parent, adapter)
    return state, used


def saved_points(db, parent: str, *, trusted: bool) -> tuple[dict, dict]:
    """The saved events the parent wrote, and those it inherited, by place in its record.

    Queued events count only while the parent is `trusted` to upload them.
    """
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    own, inherited = {}, {}
    if {"anchors", "segments", "events"} <= tables:
        for row in db.execute(
            "SELECT a.ordinal,a.event_id,s.owner,s.context,s.generation "
            "FROM anchors a JOIN segments s ON s.id=a.segment"
            + ("" if trusted else " WHERE a.event_id NOT IN (SELECT id FROM events)")
        ):
            own[row["ordinal"]] = [parent, *tuple(row)[1:]]
    if "inherited" in tables:
        for row in db.execute(
            "SELECT ordinal,host,event_id,owner,context,generation FROM inherited"
        ):
            inherited[row["ordinal"]] = list(row)[1:]
    return own, inherited


def last_rollback(path: Path, end: int, deadline: float) -> int | None:
    """The last ordinal before `end` at which Codex discarded turns, -1 for none.

    None when the parent's transcript cannot say in time.
    """
    last = -1
    try:
        with open_private(path) as handle:
            for _offset, line in complete_lines(handle, deadline):
                if b"thread_rolled_back" not in line:
                    continue
                record = json_object(line) or {}
                payload = record.get("payload")
                if not isinstance(payload, dict) or payload.get("type") != "thread_rolled_back":
                    continue
                if type(record.get("ordinal")) is not int:
                    return None
                if record["ordinal"] < end:
                    last = record["ordinal"]
    except (OSError, ForkPending):
        return None
    return last


def codex_points(own: dict, inherited: dict, path: Path | None, end, deadline: float) -> dict:
    """The saved events still in the window of a Codex fork taken at `end`.

    Codex copies no history, only the ordinal it forked at. Turns it had rolled
    back by then are not in the window, and nothing says how many went, so only
    events after the last rollback count. Where that cannot be read, only an
    event at the exact fork point does.
    """
    if type(end) is not int or end <= 0:
        return {}
    rollback = last_rollback(path, end, deadline) if path else None
    if rollback is None:
        return {end - 1: own[end - 1]} if end - 1 in own else {}
    kept = {at: point for at, point in own.items() if rollback < at < end}
    if rollback < 0:
        kept = {at: point for at, point in inherited.items() if at < end} | kept
    return kept


def branch_link(point: list) -> dict:
    """What a branch's first saved event names, and the scope it must be saved under."""
    host, event, *scope = point
    return {"reference": {"host_conversation_id": host, "event_id": event}, "scope": scope}


def parent_record(db) -> Path | None:
    """The transcript the parent's spool was reading."""
    path = spool_state(db).get("path") if db else None
    return Path(path) if isinstance(path, str) else None


def fork_endpoint(upload_endpoint: str) -> str:
    return upload_endpoint.rsplit("/", 1)[0] + "/fork"


def inherit_company(
    endpoint: str,
    token: str,
    client: str,
    session: str,
    parent: str,
    timeout: float,
    *,
    prefix_event: str | None = None,
) -> tuple[str, int | None]:
    """Have Pensieve give this fork its parent's one company, and say which it is.

    `company` names it, `stopped` means the parent may not be saved anywhere,
    `unknown` that Pensieve holds no record of the parent, and `unanswered` that
    a scoped installation cannot confirm it. A missing route, expired proof,
    timeout or outage raises `ForkPending`.
    """
    from context_briefing import request

    body = {"client": client, "session_id": session, "parent_id": parent}
    if prefix_event:
        body["prefix_event"] = prefix_event
    code, result = request(fork_endpoint(endpoint), token, body, timeout)
    if code == 200 and isinstance(result, dict):
        answer, context = result.get("parent"), result.get("context_id")
        if answer == "company" and type(context) is int and context > 0:
            return "company", context
        if answer in {"stopped", "unknown"}:
            return answer, None
        raise ForkPending
    if code == 204:
        return "unanswered", None
    raise ForkPending


def prove_fork(
    handle,
    path: Path,
    root: Path,
    client: str,
    session: str,
    parent: str,
    *,
    endpoint: str,
    token: str | None,
    deadline: float,
    boundary: int,
) -> dict:
    """What the fork inherits: where its own turns begin, its company and its branch point.

    Raises `ForkRefused` when the history cannot be saved and `ForkPending`
    when this hook ran out of time, the parent is busy, or Pensieve did not answer.
    """
    handle.seek(0)
    header = (json_object(handle.readline(MAX_HEADER_RECORD_BYTES)) or {}).get("payload")
    header = header if isinstance(header, dict) else {}
    try:
        spool = parent_spool(root, client, parent)
    except sqlite3.DatabaseError:
        raise ForkPending from None
    with closing(spool) if spool is not None else nullcontext() as db:
        try:
            local = vouched(db, client, parent, deadline) if spool is not None else None
        except sqlite3.OperationalError:
            raise ForkPending from None  # The parent's own hook holds its spool.
        except sqlite3.DatabaseError:
            local = None
        if client == "claude":
            sibling = path.with_name(parent + ".jsonl")
            sources = [sibling] + ([Path(local[0]["path"])] if local else [])
            for source in sources:
                try:
                    known = parent_offsets(source, deadline)
                    break
                except OSError:
                    continue
            else:
                raise ForkPending
            offset, shared, used, complete = claude_prefix(handle, known, session, parent, deadline)
        else:
            shared, complete = [], False
            offset, used = codex_prefix(handle, session, parent, deadline, boundary)
        try:
            own, inherited = saved_points(db, parent, trusted=bool(local)) if db else ({}, {})
        except sqlite3.OperationalError:
            raise ForkPending from None
        if client == "claude":
            points = inherited | own
            kept = {here: points[there] for here, there in shared if there in points}
            newest = max(kept, default=None)
        else:
            end = header.get("forked_from_ordinal_exclusive")
            kept = codex_points(own, inherited, parent_record(db), end, deadline)
            # Its own turns come after everything the parent inherited.
            newest = max(own.keys() & kept.keys() or kept, default=None)
        link = branch_link(kept[newest]) if newest is not None else None
        prefix_event = None
        if local:
            state, companies = local
            if state.get("capture_stopped"):
                # Only a recorded switch strictly after all the copied records
                # can be excluded. A subagent switch has no such ordering.
                first = state["contexts_used"][0]
                if not link or link["scope"][1] != first or used - {first}:
                    raise ForkRefused("multiple_contexts")
                last = max(there for _here, there in shared) if client == "claude" else end - 1
                if last >= state["second_company_ordinal"]:
                    raise ForkRefused("multiple_contexts")
                used.add(first)
                prefix_event = link["reference"]["event_id"]
            else:
                used |= companies
        if len(used) > 1:
            raise ForkRefused("multiple_contexts")
        # The local proof establishes exposure. The service still has to
        # register the child, even if it never makes a company tool call.
        if token and (used or not local):
            remaining = deadline - time.monotonic()
            if remaining <= 0.2:
                raise ForkPending
            answer, company = inherit_company(
                endpoint,
                token,
                client,
                session,
                parent,
                min(LOOKUP_TIMEOUT_SECONDS, remaining / 2),
                prefix_event=prefix_event,
            )
            if answer == "stopped":
                raise ForkRefused("multiple_contexts")
            if answer == "unanswered":
                raise ForkPending
            if company is not None:
                used.add(company)
            elif prefix_event or not (local or complete):
                raise ForkPending
        elif not local or prefix_event:
            raise ForkPending
        if len(used) > 1:
            raise ForkRefused("multiple_contexts")
    return {
        "offset": offset,
        "contexts": sorted(used),
        "fork_parent": link,
        "inherited": kept,
        "parent_path": local[0]["path"] if local else str(path.with_name(parent + ".jsonl")),
        "subagent_offsets": (local[0].get("subagent_offsets") or {}) if local else {},
    }
