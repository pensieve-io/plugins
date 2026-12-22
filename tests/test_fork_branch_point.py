"""A fork follows the last turn that was saved, whichever ancestor saved it."""

from __future__ import annotations

import uuid
from contextlib import closing

import capture_state
import context_briefing
import pytest
import test_capture_fork as f
import test_conversation_capture as tc

GRANDCHILD = "1a4c2a51-7c1e-4b0e-9a55-5d1f0f3c7b11"


@pytest.fixture(autouse=True)
def service(monkeypatch, tmp_path):
    monkeypatch.setenv("PENSIEVE_CAPTURE_STATE", str(tmp_path / "spool"))
    monkeypatch.setattr("capture_onboarding.open_page", lambda url: None)
    monkeypatch.setattr("plugin_connection.installation_proof", lambda *args: "fixture")
    monkeypatch.setattr(
        context_briefing, "request", lambda *args: (200, {"parent": "company", "context_id": 497})
    )


def hook(event, cfg, state, path, session, client="claude"):
    return f.capture.run_hook(
        {"session_id": session, "hook_event_name": event, "transcript_path": str(path)},
        client,
        cfg,
        state,
    )


def rewind(tmp_path, cfg, state, source, session, shared, *new):
    path = tmp_path / f"{session}.jsonl"
    derived = {
        "type": "derived-from",
        "sessionId": session,
        "sessions": [{"type": "claude_code_session", "id": source, "via": "fork"}],
    }
    tc.append(path, derived, *[dict(record, sessionId=session) for record in shared], *new)
    hook("UserPromptSubmit", cfg, state, path, session)
    hook("Stop", cfg, state, path, session)
    return path


def follows(calls, session):
    return f.saved(calls, session)[0]["capture"].get("parent")


def answer(calls, session, index=1):
    return {
        "host_conversation_id": session,
        "event_id": f.saved(calls, session)[index]["event_id"],
    }


@pytest.mark.parametrize("keeps_the_first_fork", [False, True])
def test_a_second_rewind_follows_whichever_ancestor_saved_its_last_turn(
    tmp_path, monkeypatch, keeps_the_first_fork
):
    first, second = f.turn("First"), f.turn("Second")
    _, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, first, second)
    edit = f.turn("Edit", session=f.FORK)
    rewind(tmp_path, cfg, state, tc.SESSION, f.FORK, first + second, *edit)
    shared = first + second + edit if keeps_the_first_fork else first
    again = f.turn("Edit again", session=GRANDCHILD)
    rewind(tmp_path, cfg, state, f.FORK, GRANDCHILD, shared, *again)
    assert [e["content"] for e in f.saved(calls, GRANDCHILD)] == [
        "Edit again",
        "Edit again answered",
    ]
    assert follows(calls, GRANDCHILD) == answer(
        calls, f.FORK if keeps_the_first_fork else tc.SESSION
    )


@pytest.mark.parametrize("reason", ["unproven_start", "capture_upgrade"])
def test_a_fork_of_a_stopped_conversation_follows_what_it_had_saved(tmp_path, monkeypatch, reason):
    first = f.turn("First")
    path, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, first)
    path.rename(tmp_path / f"{tc.SESSION}.jsonl")
    with closing(f.capture.connect_state(state, "claude", tc.SESSION)) as db:
        spool = f.capture.load_state(db)
        capture_state.discard_conversation(db, spool, reason)
        f.capture.save_state(db, spool)
        db.commit()
    rewind(tmp_path, cfg, state, tc.SESSION, f.FORK, first, *f.turn("Edit", session=f.FORK))
    assert follows(calls, f.FORK) == answer(calls, tc.SESSION)


def test_events_a_stop_never_sent_are_not_followed(tmp_path, monkeypatch):
    first, unsent = f.turn("First"), f.turn("Unsent")
    path, cfg, state, calls, run = f.parent(tmp_path, monkeypatch, first)
    upload = f.capture.upload
    monkeypatch.setattr(f.capture, "upload", lambda *args: False)
    tc.append(path, *unsent)
    hook("Stop", cfg, state, path, tc.SESSION)
    monkeypatch.setattr(f.capture, "upload", upload)
    path.rename(tmp_path / f"{tc.SESSION}.jsonl")
    with closing(f.capture.connect_state(state, "claude", tc.SESSION)) as db:
        spool = f.capture.load_state(db)
        capture_state.discard_conversation(db, spool, "capture_upgrade")
        f.capture.save_state(db, spool)
        db.commit()
    edit = f.turn("Edit", session=f.FORK)
    rewind(tmp_path, cfg, state, tc.SESSION, f.FORK, first + unsent, *edit)
    assert follows(calls, f.FORK) == answer(calls, tc.SESSION)


def test_an_unsaved_first_turn_does_not_cost_the_branch_its_history(tmp_path, monkeypatch):
    first = f.turn("First")
    _, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, first)
    unmarked = [r for r in f.turn("Unmarked", session=f.FORK) if r["type"] != "attachment"]
    monkeypatch.setattr(f.capture, "fetch_marker", lambda *args: (True, None))
    path = rewind(tmp_path, cfg, state, tc.SESSION, f.FORK, first, *unmarked)
    assert f.saved(calls) == []
    tc.append(path, *f.turn("Saved", session=f.FORK))
    hook("Stop", cfg, state, path, f.FORK)
    assert [e["content"] for e in f.saved(calls)] == ["Saved", "Saved answered"]
    assert follows(calls, f.FORK) == answer(calls, tc.SESSION)


@pytest.mark.parametrize("compacted", [False, True])
def test_an_unknown_parent_is_proven_only_by_a_complete_copy(tmp_path, monkeypatch, compacted):
    first = f.turn("First", context=None, generation=None)
    if compacted:
        first.insert(0, dict(tc.user("Summary", client="claude"), isCompactSummary=True))
    path, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, first)
    (state / f"claude-{tc.SESSION}.sqlite3").unlink()
    path.rename(tmp_path / f"{tc.SESSION}.jsonl")
    monkeypatch.setattr(context_briefing, "request", lambda *args: (200, {"parent": "unknown"}))
    rewind(tmp_path, cfg, state, tc.SESSION, f.FORK, first, *f.turn("Edit", session=f.FORK))
    assert [e["content"] for e in f.saved(calls)] == (
        [] if compacted else ["Edit", "Edit answered"]
    )


def test_an_unknown_parents_second_company_still_stops_the_fork(tmp_path, monkeypatch):
    first = f.turn("First", context=12)
    path, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, first)
    (state / f"claude-{tc.SESSION}.sqlite3").unlink()
    path.rename(tmp_path / f"{tc.SESSION}.jsonl")
    monkeypatch.setattr(context_briefing, "request", lambda *args: (200, {"parent": "unknown"}))
    rewind(tmp_path, cfg, state, tc.SESSION, f.FORK, first, *f.turn("Edit", session=f.FORK))
    assert f.saved(calls) == []
    assert f.spool(state)["blocked_reason"] == "multiple_contexts"


def command(name, cfg, state, path, session):
    return f.capture.run_hook(
        {
            "hook_event_name": "UserPromptExpansion",
            "command_name": "pensieve:" + name,
            "session_id": session,
            "transcript_path": str(path),
        },
        "claude",
        cfg,
        state,
    )


def test_a_fork_of_a_paused_conversation_stays_paused_until_resumed(tmp_path, monkeypatch):
    first = f.turn("First")
    path, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, first)
    command("pause", cfg, state, path, tc.SESSION)
    private = f.turn("Private")
    tc.append(path, *private)
    notices = []
    monkeypatch.setattr(
        f.capture, "hook_output", lambda event, notice: notices.append(notice) or {}
    )
    fork = rewind(
        tmp_path, cfg, state, tc.SESSION, f.FORK, first + private, *f.turn("Edit", session=f.FORK)
    )
    assert f.saved(calls) == []
    assert context_briefing.not_saving("claude", f.FORK, False, None) == "paused"
    assert "started paused" in notices[0]  # Told on the first prompt.

    # The parent is still paused; the member's resume of the fork is what counts.
    command("resume", cfg, state, fork, f.FORK)
    tc.append(fork, *f.turn("After resume", session=f.FORK))
    hook("UserPromptSubmit", cfg, state, fork, f.FORK)
    hook("Stop", cfg, state, fork, f.FORK)
    assert [e["content"] for e in f.saved(calls)] == ["After resume", "After resume answered"]
    assert follows(calls, f.FORK) == answer(calls, tc.SESSION)
    assert f.spool(state, tc.SESSION)["conversation_paused"]


def codex_fork(tmp_path, cfg, state, source, end):
    session = str(uuid.uuid4())
    path = tmp_path / f"{session}.jsonl"
    meta = {"id": session, "forked_from_id": source, "forked_from_ordinal_exclusive": end}
    tc.append(path, {"type": "session_meta", "payload": meta})
    hook("SessionStart", cfg, state, path, session, "codex")
    tc.append(path, tc.user("Branch"), tc.hook_record(session=session))
    tc.append(path, dict(tc.assistant("Answer"), ordinal=end + 2))
    hook("Stop", cfg, state, path, session, "codex")
    return session


@pytest.mark.parametrize("readable", [True, False])
def test_a_codex_fork_never_follows_a_turn_that_was_rolled_back(tmp_path, monkeypatch, readable):
    path, cfg, state, calls, run = tc.setup(tmp_path, monkeypatch)
    tc.append(path, tc.user(), tc.hook_record(), dict(tc.assistant(), ordinal=3))
    run()
    rolled_back = {"type": "thread_rolled_back", "num_turns": 1}
    tc.append(path, {"type": "event_msg", "ordinal": 6, "payload": rolled_back})
    run()
    if not readable:
        path.rename(tmp_path / "moved.jsonl")
    # At the saved turn itself nothing had been discarded; past the rollback it had.
    exact = codex_fork(tmp_path, cfg, state, tc.SESSION, 4)
    assert follows(calls, exact) == answer(calls, tc.SESSION)
    later = codex_fork(tmp_path, cfg, state, tc.SESSION, 9)
    assert follows(calls, later) is None


def test_a_codex_fork_of_a_fork_finds_the_original(tmp_path, monkeypatch):
    path, cfg, state, calls, run = tc.setup(tmp_path, monkeypatch)
    tc.append(path, tc.user(), tc.hook_record(), dict(tc.assistant(), ordinal=3))
    run()
    child = codex_fork(tmp_path, cfg, state, tc.SESSION, 6)
    assert follows(calls, child) == answer(calls, tc.SESSION)
    before_its_turn = codex_fork(tmp_path, cfg, state, child, 5)
    assert follows(calls, before_its_turn) == answer(calls, tc.SESSION)
    after_its_turn = codex_fork(tmp_path, cfg, state, child, 9)
    assert follows(calls, after_its_turn) == answer(calls, child)


def test_a_reverified_fork_never_skips_the_turns_it_saved_itself(tmp_path, monkeypatch):
    first = f.turn("First")
    _, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, first)
    edit = f.turn("Edit", session=f.FORK)
    path = rewind(tmp_path, cfg, state, tc.SESSION, f.FORK, first, *edit)
    with closing(f.capture.connect_state(state, "claude", f.FORK)) as db:
        spool = f.capture.load_state(db)
        capture_state.discard_conversation(db, spool, "capture_upgrade")
        spool.pop("history_checked", None)
        f.capture.save_state(db, spool)
        db.commit()
    hook("Stop", cfg, state, path, f.FORK)
    tc.append(path, *f.turn("Later", session=f.FORK))
    hook("UserPromptSubmit", cfg, state, path, f.FORK)
    hook("Stop", cfg, state, path, f.FORK)
    later = [e for e in f.saved(calls) if e["content"].startswith("Later")]
    assert [e["content"] for e in later] == ["Later", "Later answered"]
    assert follows(calls, f.FORK) == answer(calls, tc.SESSION)
    assert later[0]["capture"].get("parent") is None
