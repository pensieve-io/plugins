"""Run with the plugin repository on the import path. Uploads are in memory."""

from contextlib import closing

import context_briefing
import pytest
import test_capture_fork as f
import test_conversation_capture as tc


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("PENSIEVE_CAPTURE_STATE", str(tmp_path / "spool"))
    monkeypatch.setattr("capture_onboarding.open_page", lambda url: None)
    monkeypatch.setattr("plugin_connection.installation_proof", lambda *args: "fixture")
    monkeypatch.setattr(
        context_briefing, "request", lambda *args: (200, {"parent": "company", "context_id": 497})
    )


@pytest.mark.parametrize("pause", ["machine", "conversation"])
def test_rewind_before_first_scan_respects_pause(tmp_path, monkeypatch, pause):
    old = f.turn("First")
    _, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, old)
    fp = tmp_path / "child.jsonl"

    def command(name):
        f.capture.run_hook(
            {
                "hook_event_name": "UserPromptExpansion",
                "command_name": "pensieve:" + name,
                "session_id": f.FORK,
                "transcript_path": str(fp),
            },
            "claude",
            cfg,
            state,
        )

    if pause == "machine":
        (state / "paused.json").write_text("{}")
    else:
        command("pause")
        assert f.spool(state)["conversation_paused"]
    tc.append(fp, f.DERIVED, *f.copied(old), *f.turn("While paused", session=f.FORK))
    f.fork_hook("UserPromptSubmit", cfg, state, fp)
    f.fork_hook("Stop", cfg, state, fp)
    assert not f.saved(calls)
    if pause == "machine":
        (state / "paused.json").unlink()
    else:
        command("resume")
    tc.append(fp, *f.turn("After resume", session=f.FORK))
    f.fork_hook("UserPromptSubmit", cfg, state, fp)
    f.fork_hook("Stop", cfg, state, fp)
    contents = [e["content"] for e in f.saved(calls)]
    assert all("While paused" not in text for text in contents), contents


@pytest.mark.parametrize("delay", [False, True])
def test_codex_retry_keeps_the_original_boundary(tmp_path, monkeypatch, delay):
    _, cfg, state, calls, _ = tc.setup(tmp_path, monkeypatch)
    fp = tmp_path / "child.jsonl"
    responses = [(200, {"parent": "company", "context_id": 497})]
    if delay:
        responses.insert(0, ("unavailable", None))
    monkeypatch.setattr(context_briefing, "request", lambda *args: responses.pop(0))
    tc.append(
        fp,
        {
            "type": "session_meta",
            "payload": {
                "id": f.FORK,
                "forked_from_id": "f6404597-0e7c-41ff-a47f-749cc6875b9e",
                "forked_from_ordinal_exclusive": 4,
            },
        },
    )
    f.fork_hook("SessionStart", cfg, state, fp, "codex")
    for name in ("First", "Second"):
        tc.append(
            fp,
            tc.user(name + " prompt"),
            tc.hook_record(session=f.FORK),
            tc.assistant(name + " answer"),
        )
        f.fork_hook("Stop", cfg, state, fp, "codex")
    assert [e["content"] for e in f.saved(calls)] == [
        "First prompt",
        "First answer",
        "Second prompt",
        "Second answer",
    ]


@pytest.mark.parametrize("anchors", [True, False])
def test_claude_exact_link_requires_an_anchor(tmp_path, monkeypatch, anchors):
    old = f.turn("Original")
    _, cfg, state, calls, _ = f.parent(tmp_path, monkeypatch, old)
    if not anchors:
        # Simulate the older plugin which never wrote Claude anchors.
        with closing(f.capture.connect_state(state, "claude", tc.SESSION)) as db:
            db.execute("DELETE FROM anchors")
            db.commit()
    fp = tmp_path / "child.jsonl"
    tc.append(fp, f.DERIVED, *f.copied(old), *f.turn("Edited", session=f.FORK))
    f.fork_hook("UserPromptSubmit", cfg, state, fp)
    f.fork_hook("Stop", cfg, state, fp)
    branch = f.saved(calls)
    assert [e["content"] for e in branch] == ["Edited", "Edited answered"]
    link = branch[0]["capture"].get("parent")
    if anchors:
        assert link == {
            "host_conversation_id": tc.SESSION,
            "event_id": f.saved(calls, tc.SESSION)[1]["event_id"],
        }
    else:
        assert link is None


def test_a_header_alone_waits_until_the_copied_turn_arrives(tmp_path, monkeypatch):
    old = f.turn("Original")
    _, cfg, root, calls, _ = f.parent(tmp_path, monkeypatch, old)
    child = tmp_path / "fork.jsonl"
    tc.append(child, f.DERIVED)
    f.fork_hook("UserPromptSubmit", cfg, root, child)
    assert f.spool(root)["fork_pending"] and not f.saved(calls)
    tc.append(child, *f.copied(old), *f.turn("Edit", session=f.FORK))
    f.fork_hook("Stop", cfg, root, child)
    assert [e["content"] for e in f.saved(calls)] == ["Edit", "Edit answered"]


def test_rewind_before_a_switch_registers_the_exact_verified_prefix(tmp_path, monkeypatch):
    old = f.turn("Original")
    _, cfg, root, calls, _ = f.parent(tmp_path, monkeypatch, old, f.turn("Other", context=12))
    child = tmp_path / "fork.jsonl"
    sent = []

    def register(endpoint, token, body, timeout):
        sent.append(body)
        assert context_briefing.checked_endpoint(endpoint) == "https://mcp.pensieve.uk/hooks/fork"
        return 200, {"parent": "company", "context_id": 497}

    monkeypatch.setattr(context_briefing, "request", register)
    tc.append(child, f.DERIVED, *f.copied(old), *f.turn("Edit", session=f.FORK))
    f.fork_hook("Stop", cfg, root, child)
    assert sent[0]["prefix_event"] == f.saved(calls, tc.SESSION)[1]["event_id"]
    assert [e["content"] for e in f.saved(calls)] == ["Edit", "Edit answered"]
    assert f.spool(root, tc.SESSION)["capture_stopped"]


def test_subagent_verification_resumes_across_hook_budgets(tmp_path, monkeypatch):
    old = f.turn("Original")
    path, cfg, root, calls, _ = f.parent(tmp_path, monkeypatch, old)
    path = path.rename(tmp_path / (tc.SESSION + ".jsonl"))
    (root / f"claude-{tc.SESSION}.sqlite3").unlink()
    tc.subagent_transcript(path, *[b'{"type":"user","x":"' + b"x" * 4000 + b'"}\n'] * 1100)
    child = tmp_path / "fork.jsonl"
    tc.append(child, f.DERIVED, *f.copied(old), *f.turn("Edit", session=f.FORK))
    f.fork_hook("UserPromptSubmit", cfg, root, child)
    assert f.spool(root)["fork_pending"] and not f.saved(calls)
    f.fork_hook("Stop", cfg, root, child)
    assert [e["content"] for e in f.saved(calls)] == ["Edit", "Edit answered"]


def test_codex_pre_switch_fork_needs_an_exact_ordinal(tmp_path, monkeypatch):
    path, cfg, state, calls, run = tc.setup(tmp_path, monkeypatch)
    tc.append(path, tc.user(), tc.hook_record(), dict(tc.assistant(), ordinal=3))
    run()
    tc.append(path, tc.user("Switch"), dict(tc.hook_record(context=12), ordinal=5))
    run()
    assert f.spool(state, tc.SESSION, "codex")["capture_stopped"]
    fp = tmp_path / "child.jsonl"
    tc.append(
        fp,
        {
            "type": "session_meta",
            "payload": {
                "id": f.FORK,
                "forked_from_id": tc.SESSION,
                "forked_from_ordinal_exclusive": 4,
            },
        },
    )
    f.fork_hook("SessionStart", cfg, state, fp, "codex")
    tc.append(fp, tc.user("Branch"), tc.hook_record(session=f.FORK), tc.assistant("Answer"))
    f.fork_hook("Stop", cfg, state, fp, "codex")
    assert (
        f.saved(calls)[0]["capture"]["parent"]["event_id"]
        == f.saved(calls, tc.SESSION)[1]["event_id"]
    )


@pytest.mark.parametrize("initial", [b"", b'{"type":"session_'])
def test_delayed_codex_file_never_replays_copied_turns(tmp_path, monkeypatch, initial):
    _, cfg, state, calls, _ = tc.setup(tmp_path, monkeypatch)
    child = tmp_path / "child.jsonl"
    child.write_bytes(initial)
    f.fork_hook("SessionStart", cfg, state, child, "codex")
    child.write_bytes(b"")
    tc.append(
        child,
        {"type": "session_meta", "payload": {"id": f.FORK, "forked_from_id": tc.SESSION}},
        tc.user("Copied"),
        tc.hook_record(),
        tc.assistant("Copied answer"),
    )
    f.fork_hook("UserPromptSubmit", cfg, state, child, "codex")
    tc.append(child, tc.user("New"), tc.hook_record(session=f.FORK), tc.assistant("Answer"))
    f.fork_hook("Stop", cfg, state, child, "codex")
    assert [e["content"] for e in f.saved(calls)] == ["New", "Answer"]
