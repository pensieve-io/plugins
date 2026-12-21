"""Synthetic folders only. All progress and upload calls terminate in memory."""

import json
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
        "include_unassigned": False,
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
    grant["include_unassigned"] = True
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


def test_projectless_requires_additional_approval(job, tmp_path):
    _, grant, _, _, run = job
    codex(tmp_path, tc.user(), tc.assistant())
    assert not run()
    grant["include_unassigned"] = True
    assert len(run()) == 2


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
    assert not checkpoint.exists() and progress[-1]["status"] == "completed"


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
    grant["include_unassigned"] = True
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
