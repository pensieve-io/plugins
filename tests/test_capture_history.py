"""Synthetic folders only. All progress and upload calls terminate in memory."""

import json
import os
from uuid import uuid4

import capture_history as history
import context_briefing
import pytest
import test_capture_fork as fork
import test_conversation_capture as tc


@pytest.fixture
def job(tmp_path, monkeypatch):
    root = tmp_path / "spool"
    root.mkdir(mode=0o700)
    grant = {
        "import_id": str(uuid4()),
        "generation": tc.GENERATION,
        "context_id": 497,
        "since": "2026-09-01T00:00:00Z",
        "until": "2026-10-01T00:00:00Z",
    }
    sent = []
    progress = []

    def post(endpoint, key, body, timeout):
        assert context_briefing.checked_endpoint(endpoint) == history.PROGRESS_ENDPOINT
        assert key == tc.KEY
        progress.append(dict(body))
        return 200, dict(grant)

    def upload(batch, key, endpoint, timeout):
        assert key == tc.KEY
        sent.append(json.loads(batch["body"]))
        return tc.ACCEPTED

    monkeypatch.setattr(history, "upload", upload)
    monkeypatch.setattr(context_briefing, "request", post)

    def run(client="codex"):
        history.run(
            client, grant["import_id"], {"user_id": tc.OWNER, "upload_key": tc.KEY}, tmp_path, root
        )
        return [e for b in sent for e in b["events"]]

    return root, grant, sent, progress, run


def codex(home, *records, archived=False, session=tc.SESSION):
    directory = home / ".codex" / ("archived_sessions" if archived else "sessions/2026/09/15")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"rollout-2026-09-15-{session}.jsonl"
    tc.append(path, {"type": "session_meta", "payload": {"id": session}}, *records)
    return path


@pytest.mark.parametrize("archived", [True, False])
def test_visible_text_only_masked_and_in_range(job, tmp_path, archived):
    root, grant, sent, progress, run = job
    codex(
        tmp_path,
        dict(tc.user("Older"), timestamp="2026-08-01T00:00:00Z"),
        tc.assistant("orphan"),
        tc.user("Visible " + tc.KEY),
        tc.hook_record(),
        {"type": "response_item", "payload": {"type": "reasoning", "text": "private"}},
        tc.assistant("Answer"),
        dict(tc.user("Later"), timestamp=grant["until"]),
        archived=archived,
    )
    first, second = run()
    assert first["content"].startswith("Visible ") and tc.KEY not in first["content"]
    assert second["content"] == "Answer"
    assert second["capture"]["parent"]["event_id"] == first["event_id"]
    assert progress[-1]["status"] == "completed" and progress[-1]["scanned"] == 1
    assert not list(root.glob("*.sqlite3"))
    assert sent[0]["import_id"] == grant["import_id"]
    # Losing the checkpoint repeats the exact batch, which the service knows.
    (root / "history-codex.json").unlink()
    run()
    assert sent[0] == sent[1]


@pytest.mark.parametrize(
    "reason",
    [
        "mixed",
        "foreign",
        "old",
        "declined",
        "pause",
        "paused_file",
        "symlink",
        "truncated",
        "subagent",
    ],
)
def test_whole_file_is_verified_before_upload(job, tmp_path, reason):
    root, grant, sent, progress, run = job
    path = codex(tmp_path, tc.user(), tc.hook_record(), tc.assistant())
    if reason == "mixed":
        tc.append(path, tc.hook_record(context=12))
    elif reason == "foreign":
        tc.append(path, tc.hook_record(owner=tc.OTHER_OWNER))
    elif reason == "old":
        tc.append(path, tc.hook_record(generation=str(uuid4())))
    elif reason == "declined":
        tc.append(path, tc.hook_record(generation=None))
    elif reason == "pause":
        (root / "paused.json").touch()
    elif reason == "paused_file":
        (root / f"codex-{tc.SESSION}.paused").touch()
    elif reason == "symlink":
        path.symlink_to(path.rename(tmp_path / "external"))
    elif reason == "truncated":
        with path.open("ab") as handle:
            handle.write(b'{"type":"')
    elif reason == "subagent":
        path.write_text(path.read_text().replace('"id":', '"source":{"subagent":{}}, "id":'))
    assert not run()


def claude(home, *records, session=tc.SESSION):
    project = home / ".claude/projects/test"
    project.mkdir(parents=True, exist_ok=True)
    path = project / f"{session}.jsonl"
    tc.append(path, *records)
    return path


def ended(record):
    return record | {"message": record["message"] | {"stop_reason": "end_turn"}}


def test_a_chat_from_before_the_member_connected_is_imported_whole(job, tmp_path):
    """No marker, no Stop hook: exactly what a new member's computer holds."""
    _, _, _, progress, run = job
    claude(
        tmp_path,
        tc.user("First", "claude"),
        ended(tc.assistant("Done", "claude")),
        tc.user("Second", "claude"),
        tc.assistant("Still working", "claude"),
        tc.user("Third", "claude"),
        ended(tc.assistant("Finished", "claude")),
    )
    events = run("claude")
    assert [e["kind"] for e in events] == [
        *("user", "assistant", "turn_end"),
        *("user", "assistant"),  # Cut off, so never reported as finished.
        *("user", "assistant", "turn_end"),
    ]
    assert events[2]["capture"]["completion"] == "completed"
    assert events[2]["capture"]["turn_id"] == events[0]["capture"]["turn_id"]
    for before, after in zip(events, events[1:]):
        assert after["capture"]["parent"]["event_id"] == before["event_id"]
        assert after["sequence"] > before["sequence"]
    assert progress[-1]["skipped"] == 0


def test_a_turn_a_stop_hook_closed_is_reported_finished_once(job, tmp_path):
    *_, run = job
    claude(
        tmp_path,
        tc.user("Ask", "claude"),
        ended(tc.assistant("Answer", "claude")),
        tc.claude_stop(),
        ended(tc.assistant("Background task done", "claude")),
    )
    assert [e["kind"] for e in run("claude")] == ["user", "assistant", "turn_end", "assistant"]


def test_a_codex_turn_keeps_its_native_completion(job, tmp_path):
    *_, run = job
    codex(
        tmp_path,
        tc.codex_lifecycle("task_started"),
        tc.user(),
        tc.assistant(),
        tc.codex_lifecycle("task_complete"),
    )
    assert [e["kind"] for e in run()] == ["user", "assistant", "turn_end"]


@pytest.mark.parametrize("opened", [True, False])
def test_compaction_only_excludes_a_chat_whose_opening_is_missing(job, tmp_path, opened):
    *_, run = job
    codex(
        tmp_path,
        *([tc.user("Opening")] if opened else []),
        {"type": "compacted", "payload": {"message": "private summary"}},
        tc.user("Later"),
        tc.assistant(),
    )
    contents = [e["content"] for e in run()]
    assert contents == (["Opening", "Later", "Visible answer"] if opened else [])


def test_a_codex_rewind_and_a_large_record_do_not_lose_the_chat(job, tmp_path):
    *_, run = job
    codex(
        tmp_path,
        tc.user("Before"),
        tc.assistant(),
        {"type": "event_msg", "payload": {"type": "thread_rolled_back", "num_turns": 1}},
        {"type": "response_item", "payload": {"type": "reasoning", "text": "x" * (2 << 20)}},
        tc.user("After"),
    )
    events = run()
    assert [e["content"] for e in events] == ["Before", "Visible answer", "After"]
    assert "parent" not in events[-1]["capture"]


def test_a_chat_outside_the_dates_is_not_counted_as_left_out(job, tmp_path):
    root, grant, _, progress, run = job
    path = codex(tmp_path, tc.user(), tc.hook_record(context=12))
    os.utime(path, (0, 0))
    assert not run()
    assert progress[-1]["scanned"] == 1 and progress[-1]["skipped"] == 0


def test_claude_fork_keeps_shared_events_once(job, tmp_path):
    _, _, sent, _, run = job
    project = tmp_path / ".claude/projects/test"
    project.mkdir(parents=True)
    opening = fork.turn("Original")
    tc.append(project / f"{tc.SESSION}.jsonl", *opening)
    tc.append(
        project / f"{fork.FORK}.jsonl",
        fork.DERIVED,
        *fork.copied(opening),
        *fork.turn("Edit", session=fork.FORK),
    )
    events = run("claude")
    assert len(events) == 4
    branches = {b["host_conversation_id"]: b["events"] for b in sent}
    child = branches[fork.FORK]
    assert child[0]["content"] == "Edit"
    assert child[0]["capture"]["parent"] == {
        "host_conversation_id": tc.SESSION,
        "event_id": branches[tc.SESSION][1]["event_id"],
    }


def test_restart_retries_the_same_batch_without_replaying_other_files(job, tmp_path, monkeypatch):
    root, _, sent, progress, run = job
    codex(tmp_path, tc.user(), tc.hook_record(), tc.assistant())
    codex(tmp_path, tc.user(), tc.hook_record(session=fork.FORK), tc.assistant(), session=fork.FORK)
    good = history.upload

    def fail(*args):
        good(*args)
        return {"status": "unavailable"} if len(sent) == 2 else tc.ACCEPTED

    monkeypatch.setattr(history, "upload", fail)
    with pytest.raises(history.Retry):
        run()
    checkpoint = root / "history-codex.json"
    assert "Visible" not in checkpoint.read_text()
    run()
    assert len(sent) == 3 and sent[1] == sent[2]
    assert progress[-1]["status"] == "completed"


def test_cancelled_before_discovery(job, monkeypatch):
    *_, run = job
    monkeypatch.setattr(context_briefing, "request", lambda *a, **kw: (410, None))
    monkeypatch.setattr(history, "discover", lambda *a: pytest.fail("read despite cancellation"))
    with pytest.raises(history.Retry):
        run()


@pytest.mark.parametrize("scope", ["machine", "conversation"])
def test_paused_messages_cannot_be_reimported_after_resuming(job, tmp_path, monkeypatch, scope):
    import test_capture_pause as pause

    root, grant, _, _, run = job
    cfg = tc.config(tmp_path)
    path = codex(tmp_path)
    monkeypatch.setattr(tc.capture, "upload", lambda *a: tc.ACCEPTED)
    monkeypatch.setattr(tc.capture, "fetch_marker", lambda *a: (True, None))

    def hook(event):
        tc.capture.run_hook(
            {"session_id": tc.SESSION, "hook_event_name": event, "transcript_path": str(path)},
            "codex",
            cfg,
            root,
        )

    hook("SessionStart")
    if scope == "machine":
        (root / "paused.json").touch()
    else:
        pause.command("pause", "codex", path, cfg, root)
    tc.append(path, tc.user("Private"), tc.hook_record(), tc.assistant("Private answer"))
    hook("Stop")
    if scope == "machine":
        (root / "paused.json").unlink()
    else:
        pause.command("resume", "codex", path, cfg, root)
    hook("Stop")
    tc.append(path, tc.user("New"), tc.hook_record(), tc.assistant("Answer"))
    hook("Stop")
    assert run() == []


def test_codex_fork_requires_a_verified_boundary(job, tmp_path):
    _, _, sent, _, run = job
    source = codex(tmp_path, tc.user(), tc.hook_record(), dict(tc.assistant(), ordinal=3))
    child = source.parent / f"rollout-{fork.FORK}.jsonl"
    tc.append(
        child,
        {
            "type": "session_meta",
            "payload": {
                "id": fork.FORK,
                "forked_from_id": tc.SESSION,
                "timestamp": "2026-09-15T09:55:00Z",
                "forked_from_ordinal_exclusive": 4,
            },
        },
        tc.user("Edit"),
        tc.hook_record(session=fork.FORK),
        tc.assistant("Edited answer"),
    )
    run()
    branches = {b["host_conversation_id"]: b["events"] for b in sent}
    assert (
        branches[fork.FORK][0]["capture"]["parent"]["event_id"]
        == branches[tc.SESSION][1]["event_id"]
    )


def live(root, path, cfg, monkeypatch, marker=(True, None)):
    monkeypatch.setattr(tc.capture, "upload", lambda *a: tc.ACCEPTED)
    monkeypatch.setattr(tc.capture, "fetch_marker", lambda *a: marker)

    def hook(event):
        tc.capture.run_hook(
            {"session_id": tc.SESSION, "hook_event_name": event, "transcript_path": str(path)},
            "codex",
            cfg,
            root,
        )

    return hook


def spool_state(root, **changes):
    with tc.capture.connect_state(root, "codex", tc.SESSION) as db:
        state = tc.capture.load_state(db)
        state.update(changes)
        tc.capture.save_state(db, state)
        db.commit()


LATER = "2026-10-05T00:00:00Z"  # After the approval in `job`.


def test_a_finished_import_looks_again_without_repeating_itself(job, tmp_path):
    root, _, sent, progress, run = job
    codex(tmp_path, tc.user(), tc.hook_record(), tc.assistant())
    run()
    assert len(sent) == 1
    progress.clear()
    run()
    # Nothing owed: no upload, and the member never sees it as importing.
    assert len(sent) == 1 and {p["status"] for p in progress} == {"completed"}


def test_a_chat_being_written_is_imported_by_a_later_session(job, tmp_path):
    _, _, sent, progress, run = job
    path = codex(tmp_path, tc.user(), tc.hook_record(), tc.assistant())
    whole = path.read_bytes()
    path.write_bytes(whole[:-1])
    assert not run()
    assert progress[-1]["status"] == "completed" and progress[-1]["skipped"] == 0
    path.write_bytes(whole)
    progress.clear()
    assert run()
    assert [p["status"] for p in progress] == ["completed", "running", "completed"]


@pytest.mark.parametrize(
    "lost, expected",
    [
        ({"unsaved_turns": 1}, True),
        ({"capture_stopped": True, "blocked_reason": "unproven_start"}, True),
        ({}, False),  # Live saving has it.
        ({"unsaved_turns": 1, "history_excluded": True}, False),  # Paused at some point.
        ({"unsaved_turns": 1, "conversation_paused": True}, False),
        ({"capture_stopped": True, "blocked_reason": "conversation_stopped"}, False),
        ({"capture_stopped": True, "blocked_reason": "multiple_contexts"}, False),
    ],
)
def test_only_what_live_saving_lost_is_recovered(job, tmp_path, monkeypatch, lost, expected):
    root, _, _, _, run = job
    path = codex(tmp_path)
    hook = live(root, path, tc.config(tmp_path), monkeypatch)
    hook("SessionStart")
    tc.append(
        path,
        *(dict(r, timestamp=LATER) for r in (tc.user("Lost"), tc.hook_record(), tc.assistant())),
    )
    hook("Stop")
    spool_state(root, **lost)
    assert bool(run()) is expected


def test_later_work_never_shared_here_is_not_recovered(job, tmp_path, monkeypatch):
    root, _, _, _, run = job
    path = codex(tmp_path)
    hook = live(root, path, tc.config(tmp_path), monkeypatch)
    hook("SessionStart")
    tc.append(path, tc.user("Before"), tc.assistant())
    tc.append(path, *(dict(r, timestamp=LATER) for r in (tc.user("Personal"), tc.assistant())))
    hook("Stop")
    spool_state(root, capture_stopped=True, blocked_reason="unproven_start")
    assert "Personal" not in [e["content"] for e in run()]


def test_a_chat_kept_inside_a_machine_pause_stays_out(job, tmp_path, monkeypatch):
    root, _, _, _, run = job
    path = codex(tmp_path)
    hook = live(root, path, tc.config(tmp_path), monkeypatch)
    (root / "paused.json").touch()
    hook("SessionStart")
    tc.append(path, tc.user("Private"), tc.hook_record(), tc.assistant())
    hook("Stop")
    (root / "paused.json").unlink()
    assert not run() and not run()


def test_a_message_sent_mid_run_is_imported_inside_its_turn(job, tmp_path):
    _, _, _, _, run = job
    claude(
        tmp_path,
        tc.user("First", "claude"),
        ended(tc.assistant("Working", "claude")),
        tc.mid_run(),
        ended(tc.assistant("Both done", "claude")),
    )
    events = run("claude")
    assert [(e["kind"], e["content"]) for e in events] == [
        ("user", "First"),
        ("assistant", "Working"),
        ("user", "Also check the invoice"),
        ("assistant", "Both done"),
        ("turn_end", ""),
    ]
    assert len({e["capture"]["turn_id"] for e in events}) == 1


def test_a_reply_does_not_finish_a_mid_run_message_sent_after_it(job, tmp_path):
    _, _, _, _, run = job
    claude(
        tmp_path,
        tc.user("First", "claude"),
        ended(tc.assistant("Working", "claude")),
        tc.mid_run(),
    )
    events = run("claude")
    assert [e["kind"] for e in events] == ["user", "assistant", "user"]


def test_a_scheduled_runs_instruction_is_imported_and_a_notice_is_not(job, tmp_path):
    _, _, _, _, run = job
    claude(
        tmp_path,
        tc.claude_scheduled_opening(),
        ended(tc.assistant("Twelve orders", "claude")),
        tc.claude_task_notification(),
        ended(tc.assistant("Noted", "claude")),
    )
    events = run("claude")
    assert [(e["kind"], e["content"]) for e in events] == [
        ("user", "Summarise yesterday's orders"),
        ("assistant", "Twelve orders"),
        ("turn_end", ""),
        ("assistant", "Noted"),
        ("turn_end", ""),
    ]
    assert [e["capture"].get("scheduled") for e in events] == [True, None, None, None, None]
