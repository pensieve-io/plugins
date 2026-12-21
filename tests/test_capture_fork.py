"""A fork saves as a branch of a parent whose company is proven, and never otherwise."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import capture_fork
import conversation_capture as capture
import pytest
from test_conversation_capture import (
    GENERATION,
    SESSION,
    append,
    assistant,
    hook_record,
    marker,
    setup,
    user,
)

FORK = "0f4c2a51-7c1e-4b0e-9a55-5d1f0f3c7b10"
DERIVED = {
    "type": "derived-from",
    "v": 1,
    "sessionId": FORK,
    "sessions": [{"type": "claude_code_session", "id": SESSION, "via": "fork"}],
}


def turn(text, *, session=SESSION, context=497, generation=GENERATION):
    """One Claude turn: its prompt, the briefing that marked it and its answer."""
    records = [
        user(text, client="claude"),
        hook_record(client="claude", session=session, context=context, generation=generation),
        assistant(text + " answered", client="claude"),
    ]
    return [dict(record, sessionId=session) for record in records]


def copied(records):
    """What the host writes into a fork: the parent's records under the fork's id."""
    return [dict(record, sessionId=FORK) for record in records]


def parent(tmp_path, monkeypatch, *turns):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    for records in turns:
        append(path, *records)
        run()
    return path, cfg, state, calls, run


def fork_hook(event, cfg, state, path, client="claude"):
    return capture.run_hook(
        {"session_id": FORK, "hook_event_name": event, "transcript_path": str(path)},
        client,
        cfg,
        state,
    )


def saved(calls, session=FORK):
    return [
        event
        for batch, _key in calls
        if json.loads(batch["body"])["host_conversation_id"] == session
        for event in json.loads(batch["body"])["events"]
    ]


def spool(state, session=FORK, client="claude"):
    with closing(capture.connect_state(state, client, session)) as db:
        return capture.load_state(db)


@pytest.mark.parametrize("written_before_first_hook", [True, False])
def test_a_rewind_saves_only_its_new_turns_under_the_parents_last_shared_one(
    tmp_path, monkeypatch, written_before_first_hook
):
    first, abandoned = turn("First"), turn("Abandoned")
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first, abandoned)
    shared_tail = saved(calls, SESSION)[1]
    assert shared_tail["content"] == "First answered"
    fork_path = tmp_path / "fork.jsonl"
    history = [DERIVED, *copied(first)]
    new = turn("Edited", session=FORK)
    if written_before_first_hook:
        append(fork_path, *history, new[0], new[1])
    # A rewind has no SessionStart: its first hook is the edited prompt.
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    if not written_before_first_hook:
        assert spool(state).get("capture_stopped") is None
        append(fork_path, *history, new[0], new[1])
    append(fork_path, new[2])
    fork_hook("Stop", cfg, state, fork_path)

    branch = saved(calls)
    assert [event["content"] for event in branch] == ["Edited", "Edited answered"]
    assert branch[0]["capture"]["parent"] == {
        "host_conversation_id": SESSION,
        "event_id": shared_tail["event_id"],
    }
    assert branch[1]["capture"]["parent"]["host_conversation_id"] == FORK
    assert spool(state)["contexts_used"] == [497]


def test_a_fork_of_a_parent_that_used_another_company_stops(tmp_path, monkeypatch):
    first = turn("First")
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *turn("Edited", session=FORK, context=12))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    fork_hook("Stop", cfg, state, fork_path)
    assert saved(calls) == []
    assert spool(state)["blocked_reason"] == "multiple_contexts"


def test_a_fork_awaits_evidence_without_uploading(tmp_path, monkeypatch):
    first = turn("First")
    path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    next(state.glob(f"claude-{SESSION}.sqlite3")).unlink()
    path.rename(tmp_path / f"{SESSION}.jsonl")
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *turn("Edited", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    assert saved(calls) == []
    assert spool(state)["fork_pending"]


@pytest.mark.parametrize(
    "answer,reason",
    [
        (("company", 497), None),
        (("stopped", None), "multiple_contexts"),
        (("unknown", None), "pending"),
    ],
)
def test_without_a_parent_spool_pensieves_record_of_the_parent_decides(
    tmp_path, monkeypatch, answer, reason
):
    first = turn("First")
    path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    next(state.glob(f"claude-{SESSION}.sqlite3")).unlink()
    path.rename(tmp_path / f"{SESSION}.jsonl")
    asked = []
    monkeypatch.setattr("plugin_connection.installation_proof", lambda config, client: "proof")
    monkeypatch.setattr(
        capture_fork, "inherit_company", lambda *args, **kwargs: asked.append(args[2:5]) or answer
    )
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *turn("Edited", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    fork_hook("Stop", cfg, state, fork_path)
    assert asked[0] == ("claude", FORK, SESSION)
    if reason == "pending":
        assert saved(calls) == [] and spool(state)["fork_pending"]
    elif reason:
        assert saved(calls) == []
        assert spool(state)["blocked_reason"] == reason
    else:
        branch = saved(calls)
        assert [event["content"] for event in branch] == ["Edited", "Edited answered"]
        # No spool means no known branch point: unknown ancestry is never guessed.
        assert "parent" not in branch[0]["capture"]


def test_an_unanswered_lookup_leaves_the_fork_to_ask_again(tmp_path, monkeypatch):
    first = turn("First")
    path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    next(state.glob(f"claude-{SESSION}.sqlite3")).unlink()
    path.rename(tmp_path / f"{SESSION}.jsonl")
    answers = [capture_fork.ForkPending(), ("company", 497)]

    def lookup(*args, **kwargs):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr("plugin_connection.installation_proof", lambda config, client: "proof")
    monkeypatch.setattr(capture_fork, "inherit_company", lookup)
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *turn("Edited", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    assert spool(state).get("capture_stopped") is None and saved(calls) == []
    fork_hook("Stop", cfg, state, fork_path)
    assert [event["content"] for event in saved(calls)] == ["Edited", "Edited answered"]


def test_a_parent_with_no_company_gives_the_fork_a_fresh_start(tmp_path, monkeypatch):
    unplaced = turn("Unplaced", context=None, generation=None)
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, unplaced)
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(unplaced), *turn("Edited", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    fork_hook("Stop", cfg, state, fork_path)
    branch = saved(calls)
    # The parent's held turn stays the parent's: the fork never uploads it.
    assert [event["content"] for event in branch] == ["Edited", "Edited answered"]
    assert "parent" not in branch[0]["capture"]


def test_a_fork_turn_briefed_before_pensieve_knew_its_company_waits_for_it(tmp_path, monkeypatch):
    first = turn("First")
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    fork_path = tmp_path / "fork.jsonl"
    early = turn("Edited", session=FORK, context=None, generation=None)
    early[2]["message"]["stop_reason"] = "end_turn"
    # A held turn waits only days for its company, so it is written now.
    early[0]["timestamp"] = datetime.now(timezone.utc).isoformat()
    append(fork_path, DERIVED, *copied(first), *early)
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    assert spool(state)["phase"] == "holding"
    monkeypatch.setattr("plugin_connection.installation_proof", lambda config, client: "proof")
    monkeypatch.setattr(capture_fork, "inherit_company", lambda *args, **kwargs: ("company", 497))
    monkeypatch.setattr(
        capture, "fetch_marker", lambda *args: (True, marker(client="claude", session=FORK))
    )
    append(
        fork_path,
        {
            "type": "system",
            "subtype": "stop_hook_summary",
            "sessionId": FORK,
            "isSidechain": False,
            "stopReason": "",
            "preventedContinuation": False,
            "hookErrors": [],
        },
    )
    fork_hook("Stop", cfg, state, fork_path)
    branch = saved(calls)
    assert [event["content"] for event in branch][:2] == ["Edited", "Edited answered"]
    assert branch[0]["capture"]["parent"]["host_conversation_id"] == SESSION


def test_a_company_the_parent_used_after_its_last_hook_still_counts(tmp_path, monkeypatch):
    first = turn("First")
    path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    unread = turn("Unread", context=12)
    append(path, *unread)
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *turn("Edited", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    assert saved(calls) == []
    assert spool(state)["blocked_reason"] == "multiple_contexts"


def test_a_copied_record_after_the_forks_own_turns_refuses_the_fork(tmp_path, monkeypatch):
    first, second = turn("First"), turn("Second")
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first, second)
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *turn("Edited", session=FORK), *copied(second))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    assert saved(calls) == []
    assert spool(state)["blocked_reason"] == "inherited_history"


def test_a_parent_read_by_an_older_plugin_cannot_vouch(tmp_path, monkeypatch):
    first = turn("First")
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    with closing(sqlite3.connect(next(state.glob(f"claude-{SESSION}.sqlite3")))) as db:
        body = json.loads(db.execute("SELECT body FROM state").fetchone()[0])
        body["context_boundary_version"] -= 1
        db.execute("UPDATE state SET body=?", (json.dumps(body),))
        db.commit()
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *turn("Edited", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    assert saved(calls) == []
    assert spool(state)["fork_pending"]


def test_a_complete_history_is_verified_without_backfill(tmp_path, monkeypatch):
    first = turn("First", session=FORK)
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch)
    resumed = tmp_path / "resumed.jsonl"
    append(resumed, *first)
    fork_hook("UserPromptSubmit", cfg, state, resumed)
    assert saved(calls) == []
    assert spool(state)["contexts_used"] == [497]
    append(resumed, *turn("After verification", session=FORK))
    fork_hook("Stop", cfg, state, resumed)
    assert [e["content"] for e in saved(calls)] == [
        "After verification",
        "After verification answered",
    ]


def test_a_parent_keeps_its_own_head_after_it_is_forked(tmp_path, monkeypatch):
    first = turn("First")
    path, cfg, state, calls, run = parent(tmp_path, monkeypatch, first)
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *turn("Edited", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    fork_hook("Stop", cfg, state, fork_path)
    append(path, *turn("Original continues"))
    run()
    continued = saved(calls, SESSION)[2]
    assert continued["content"] == "Original continues"
    assert continued["capture"]["parent"] == {
        "host_conversation_id": SESSION,
        "event_id": saved(calls, SESSION)[1]["event_id"],
    }
    assert spool(state, SESSION)["contexts_used"] == [497]
    assert spool(state)["contexts_used"] == [497]


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (200, {"parent": "company", "context_id": 497}, ("company", 497)),
        (200, {"parent": "stopped"}, ("stopped", None)),
        (200, {"parent": "unknown"}, ("unknown", None)),
        (404, None, None),
        (401, None, None),
        (403, None, None),
        (204, None, ("unanswered", None)),
        (503, None, None),
        (200, {"parent": "company", "context_id": "497"}, None),
    ],
)
def test_the_lookup_reads_pensieves_answer_over_http(status, body, expected):
    """The real request, so the route stays one the plugin is allowed to call."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers["Authorization"], sent))
            raw = json.dumps(body).encode() if body is not None else b""
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.handle_request, daemon=True).start()
    endpoint = f"http://127.0.0.1:{server.server_port}/hooks/conversations"
    try:
        if expected is None:
            with pytest.raises(capture_fork.ForkPending):
                capture_fork.inherit_company(endpoint, "proof", "claude", FORK, SESSION, 2)
        else:
            assert (
                capture_fork.inherit_company(endpoint, "proof", "claude", FORK, SESSION, 2)
                == expected
            )
    finally:
        server.server_close()
    assert seen == [
        (
            "/hooks/fork",
            "Bearer proof",
            {"client": "claude", "session_id": FORK, "parent_id": SESSION},
        )
    ]


def cli_copied(records, source=SESSION):
    """Claude Code's `--fork-session`: no source record, each copied answer stamped."""
    return [
        dict(record, requestSessionId=source) if record.get("type") == "assistant" else record
        for record in copied(records)
    ]


def test_a_cli_fork_is_known_by_the_conversation_its_copied_answers_name(tmp_path, monkeypatch):
    """Seen on Claude Code 2.1.353: `--fork-session` writes no `derived-from`."""
    first = turn("First")
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    shared_tail = saved(calls, SESSION)[1]
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, {"type": "mode", "sessionId": FORK}, *cli_copied(first))
    append(fork_path, *turn("Forked", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    fork_hook("Stop", cfg, state, fork_path)
    branch = saved(calls)
    assert [event["content"] for event in branch] == ["Forked", "Forked answered"]
    assert branch[0]["capture"]["parent"] == {
        "host_conversation_id": SESSION,
        "event_id": shared_tail["event_id"],
    }


def test_an_answer_another_conversation_requested_is_never_a_forks_own(tmp_path, monkeypatch):
    """A fork of a fork can hold turns its named source never wrote: they are still copies."""
    first = turn("First")
    _path, cfg, state, calls, _run = parent(tmp_path, monkeypatch, first)
    other = "7d0a4b9e-2f61-4c1a-8e0b-3a5c9d2e1f40"
    between = [dict(record, uuid=f"between-{n}") for n, record in enumerate(turn("Between"))]
    fork_path = tmp_path / "fork.jsonl"
    append(fork_path, DERIVED, *copied(first), *cli_copied(between, source=other))
    append(fork_path, *turn("Forked", session=FORK))
    fork_hook("UserPromptSubmit", cfg, state, fork_path)
    fork_hook("Stop", cfg, state, fork_path)
    assert saved(calls) == []
    assert spool(state)["blocked_reason"] == "inherited_history"
