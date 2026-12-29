"""Capture requires fresh, correctly scoped provenance and durable acknowledgement."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import stat
import threading
import time
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError

import capture_adapters
import capture_state
import conversation_capture as capture
import pytest

SESSION = "923bbd76-d864-4b8f-b252-c2b7c3692492"
OWNER = "353e0b53-8178-4a3c-8d40-a07414144741"
OTHER_OWNER = "173e0b53-8178-4a3c-8d40-a07414144741"
KEY = "synthetic-upload-key-owner-one"
OTHER_KEY = "synthetic-upload-key-owner-two"
NOW = "2026-09-15T10:00:00+00:00"
GENERATION = "217e0b53-8178-4a3c-8d40-a07414144741"
EXPIRY = "2026-12-14T10:00:00+00:00"
ACCEPTED = {"status": "accepted", "expires_at": None}
DELETED = {"status": "deleted"}


def marker(
    client="codex",
    owner=OWNER,
    context=497,
    turn=None,
    session=SESSION,
    generation=GENERATION,
):
    value = {
        "v": 2,
        "capture_generation": generation,
        "kind": "prompt",
        "user_id": owner,
        "context_id": context,
        "client": client,
        "conversation_id": session,
        "turn_id": turn,
    }
    return "<!-- pensieve-capture-context " + json.dumps(value) + " -->"


def hook_record(client="codex", **kwargs):
    content = marker(client=client, **kwargs)
    if client == "claude":
        return {
            "type": "attachment",
            "sessionId": SESSION,
            "isSidechain": False,
            "attachment": {
                "type": "hook_additional_context",
                "hookName": "UserPromptSubmit",
                "hookEvent": "UserPromptSubmit",
                "content": [content],
            },
        }
    return {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": "developer",
            "content": [{"type": "input_text", "text": content}],
            "internal_chat_message_metadata_passthrough": {
                "content_item_kinds": ["hooks.additional_context"]
            },
        },
    }


def user(text="Visible question", client="codex"):
    if client == "claude":
        return {
            "type": "user",
            "sessionId": SESSION,
            "isSidechain": False,
            "uuid": str(uuid.uuid4()),
            "timestamp": NOW,
            "message": {"role": "user", "content": text},
        }
    return {
        "type": "event_msg",
        "timestamp": NOW,
        "payload": {"type": "user_message", "message": text},
    }


def assistant(text="Visible answer", client="codex"):
    payload = {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text" if client == "codex" else "text", "text": text}],
    }
    if client == "claude":
        return {
            "type": "assistant",
            "sessionId": SESSION,
            "isSidechain": False,
            "uuid": str(uuid.uuid4()),
            "timestamp": NOW,
            "message": payload,
        }
    return {"type": "response_item", "timestamp": NOW, "payload": payload}


def append(path, *records):
    with path.open("ab") as handle:
        for record in records:
            handle.write(json.dumps(record).encode() + b"\n")


def config(tmp_path, profiles=None):
    path = tmp_path / "capture.json"
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "profiles": profiles
                if profiles is not None
                else [{"user_id": OWNER, "upload_key": KEY}],
            }
        )
    )
    path.chmod(0o600)
    return path


def setup(tmp_path, monkeypatch, client="codex", prior=(), profiles=None):
    path = tmp_path / "transcript.jsonl"
    path.touch()
    if client == "codex":
        append(path, {"type": "session_meta", "payload": {"id": SESSION}})
    append(path, *prior)
    cfg = config(tmp_path, profiles)
    state = tmp_path / "spool"
    calls = []

    def send(batch, key, endpoint, timeout):
        calls.append((dict(batch), key))
        return ACCEPTED

    monkeypatch.setattr(capture, "upload", send)
    # An unmarked turn asks for the marker it missed; by default Pensieve has none to give.
    monkeypatch.setattr(capture, "fetch_marker", lambda *args: (True, None))

    def run(event="Stop"):
        return capture.run_hook(
            {"session_id": SESSION, "hook_event_name": event, "transcript_path": str(path)},
            client,
            cfg,
            state,
        )

    run("SessionStart")
    return path, cfg, state, calls, run


def events(calls):
    return [event for batch, _key in calls for event in json.loads(batch["body"])["events"]]


def pending(state):
    db = sqlite3.connect(next(state.glob("*.sqlite3")))
    try:
        return db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        db.close()


def codex_lifecycle(kind, turn="native-turn", ordinal=None):
    return {
        "type": "event_msg",
        "timestamp": NOW,
        "ordinal": ordinal,
        "payload": {"type": kind, "turn_id": turn},
    }


def claude_stop(**changes):
    return {
        "type": "system",
        "subtype": "stop_hook_summary",
        "sessionId": SESSION,
        "isSidechain": False,
        "timestamp": NOW,
        "stopReason": "",
        "preventedContinuation": False,
        "hookErrors": [],
        **changes,
    }


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_native_turns_link_after_ack_and_resume(tmp_path, monkeypatch, client):
    path, _, _, calls, run = setup(tmp_path, monkeypatch, client)
    prompt = user(client=client)
    if client == "codex":
        append(path, codex_lifecycle("task_started"))
    append(path, prompt, hook_record(client), assistant(client=client))
    run()
    first = events(calls)
    turn = "native-turn" if client == "codex" else prompt["uuid"]
    assert first[0]["capture"] == {"turn_id": turn}
    assert first[1]["capture"] == {
        "turn_id": turn,
        "parent": {"host_conversation_id": SESSION, "event_id": first[0]["event_id"]},
    }
    run("SessionEnd")
    run("SessionStart")
    if client == "codex":
        append(path, codex_lifecycle("task_started", "second-turn"))
    append(path, user("Second", client), hook_record(client), assistant("Second answer", client))
    run()
    saved = events(calls)
    assert len(saved) == 4
    assert saved[2]["capture"]["turn_id"] != turn
    assert saved[2]["capture"]["parent"]["event_id"] == first[-1]["event_id"]
    assert saved[3]["capture"]["turn_id"] == saved[2]["capture"]["turn_id"]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_tool_identity_and_terminal_event_are_retry_stable(tmp_path, monkeypatch, client):
    path, _, _, calls, run = setup(tmp_path, monkeypatch, client)
    if client == "codex":
        append(path, codex_lifecycle("task_started"))
        call = {
            "type": "response_item",
            "payload": {"type": "function_call", "name": "read", "call_id": "native-call"},
        }
        result = {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "native-call",
                "output": "Result",
            },
        }
        end = codex_lifecycle("task_complete")
    else:
        call = assistant(client=client)
        call["message"]["content"] = [{"type": "tool_use", "id": "native-call", "name": "read"}]
        result = user(client=client)
        result["message"]["content"] = [
            {"type": "tool_result", "tool_use_id": "native-call", "content": "Result"}
        ]
        end = claude_stop()
    answer = assistant(client=client)
    if client == "claude":
        answer["message"]["stop_reason"] = "end_turn"
    append(path, user(client=client), hook_record(client), call, result, answer)
    run()
    # A Stop invocation alone does not certify completion, even at EOF.
    assert "turn_end" not in {event["kind"] for event in events(calls)}
    append(path, end)
    run("SessionEnd")
    saved = events(calls)
    assert [event["kind"] for event in saved] == [
        "user",
        "tool_call",
        "tool_result",
        "assistant",
        "turn_end",
    ]
    assert {event["capture"]["tool_call_id"] for event in saved[1:3]} == {"native-call"}
    assert saved[-1]["content"] == ""
    assert saved[-1]["capture"]["completion"] == "completed"
    assert saved[-1]["capture"]["parent"]["event_id"] == saved[-2]["event_id"]
    assert len({event["capture"]["turn_id"] for event in saved}) == 1
    append(path, end)
    run()
    assert events(calls) == saved


@pytest.mark.parametrize("client,freeform", [("codex", False), ("codex", True), ("claude", False)])
@pytest.mark.parametrize("large", [False, True])
def test_tool_inputs_are_captured_redacted_bounded_and_retry_stable(
    tmp_path, monkeypatch, client, freeform, large
):
    path, _, _, calls, run = setup(tmp_path, monkeypatch, client)
    arguments = {
        "query": "Find onboarding evidence 👋",
        "password": "synthetic-password",
        "configured_credential": KEY,
        "notes": "x" * (40000 if large else 3),
    }
    if client == "codex":
        call = {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call" if freeform else "function_call",
                "name": "search",
                "call_id": "native-input-call",
                "input" if freeform else "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        }
    else:
        call = assistant(client=client)
        call["message"]["content"] = [
            {
                "type": "tool_use",
                "id": "native-input-call",
                "name": "search",
                "input": arguments,
            }
        ]
    append(path, user(client=client), hook_record(client), call)
    run()
    captured = [e for e in events(calls) if e["kind"] == "tool_call"]
    assert len(captured) == 1
    saved = captured[0]
    assert saved["capture"]["tool_name"] == "search"
    assert saved["capture"]["tool_call_id"] == "native-input-call"
    assert "Find onboarding evidence 👋" in saved["content"]
    assert "synthetic-password" not in saved["content"] and KEY not in saved["content"]
    assert "[REDACTED_SECRET]" in saved["content"]
    assert len(saved["content"]) <= capture_state.MAX_EVENT_CHARS
    assert saved["truncated"] is large
    assert "query" not in saved["capture"]
    before = json.dumps(events(calls), sort_keys=True)
    run()
    assert json.dumps(events(calls), sort_keys=True) == before


@pytest.mark.parametrize(
    "value", ["", {}, [], 0, False, None, "*** Begin Patch\nhello\n*** End Patch"]
)
def test_tool_input_preserves_empty_scalar_and_freeform_values(value):
    call = capture_adapters.tool_call("apply_patch", "c", {"input": value}, "input")
    assert call["tool_name"] == "apply_patch"
    assert call["content"] == (value if isinstance(value, str) else json.dumps(value, indent=2))
    assert "tool_name" not in capture_adapters.tool_call("read", "c", {}, "input")


@pytest.mark.parametrize(
    "native_kind,expected", [("turn_aborted", "interrupted"), ("task_complete", "completed")]
)
def test_codex_completion_requires_current_native_turn(
    tmp_path, monkeypatch, native_kind, expected
):
    path, _, _, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        codex_lifecycle("task_started"),
        user(),
        hook_record(),
        codex_lifecycle(native_kind, "different-turn"),
    )
    run()
    assert len(events(calls)) == 1
    append(path, codex_lifecycle(native_kind))
    run()
    assert events(calls)[-1]["capture"]["completion"] == expected


@pytest.mark.parametrize(
    "changes",
    [
        {"stopReason": "continue"},
        {"preventedContinuation": True},
        {"hookErrors": ["failed"]},
        {"isSidechain": True},
    ],
)
def test_claude_unsettled_stop_never_marks_complete(tmp_path, monkeypatch, changes):
    path, _, _, calls, run = setup(tmp_path, monkeypatch, "claude")
    answer = assistant(client="claude")
    answer["message"]["stop_reason"] = "end_turn"
    append(path, user(client="claude"), hook_record("claude"), answer, claude_stop(**changes))
    run("SessionEnd")
    assert [event["kind"] for event in events(calls)] == ["user", "assistant"]


def test_legacy_turn_ids_are_distinct_and_malformed_native_ids_are_omitted(tmp_path, monkeypatch):
    path, _, _, calls, run = setup(tmp_path, monkeypatch)
    for turn in ("bad id", "x" * 256, None):
        append(path, codex_lifecycle("task_started", turn), user(), hook_record(), assistant())
        run()
    saved = events(calls)
    assert len({event["capture"]["turn_id"] for event in saved}) == 3
    assert all(
        event["capture"]["turn_id"] == saved[i // 2 * 2]["event_id"]
        for i, event in enumerate(saved)
    )


@pytest.mark.parametrize("boundary", ["account", "generation", "unmarked", "rollback"])
def test_lineage_stops_at_unproven_or_changed_scope(tmp_path, monkeypatch, boundary):
    profiles = [
        {"user_id": OWNER, "upload_key": KEY},
        {"user_id": OTHER_OWNER, "upload_key": OTHER_KEY},
    ]
    path, _, _, calls, run = setup(tmp_path, monkeypatch, profiles=profiles)
    append(path, user(), hook_record(), assistant())
    run()
    args = {}
    if boundary == "account":
        # A second context stops capture instead; see the one-context tests.
        args["owner"] = OTHER_OWNER
    elif boundary == "generation":
        args["generation"] = OTHER_OWNER
    elif boundary == "unmarked":
        append(path, user("Unmarked"), assistant("Unattributed"))
    else:
        append(path, codex_lifecycle("thread_rolled_back"))
    append(path, user("New"), hook_record(**args), assistant("New answer"))
    run()
    saved = events(calls)
    assert [event["content"] for event in saved[-2:]] == ["New", "New answer"]
    assert "parent" not in saved[-2]["capture"]
    assert saved[-1]["capture"]["parent"]["event_id"] == saved[-2]["event_id"]


def test_upgrade_keeps_legacy_outbox_exact_and_does_not_enrich_old_turn(tmp_path, monkeypatch):
    path, _, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user(), hook_record(), assistant())
    run()
    db = capture.connect_state(state, "codex", SESSION)
    with db:
        for row in db.execute("SELECT id,body FROM events").fetchall():
            event = json.loads(row["body"])
            event.pop("capture")
            db.execute(
                "UPDATE events SET body=? WHERE id=?", (capture.encoded(event).decode(), row["id"])
            )
        db.execute("DELETE FROM batches")
        st = capture.load_state(db)
        for key in ("capture_turn_id", "tail", "turn_closed", "claude_end_turn"):
            st.pop(key, None)
        capture.save_state(db, st)
    old_batch = capture.next_batch(
        db, db.execute("SELECT * FROM segments").fetchone(), "codex", SESSION
    )
    db.execute("DROP TABLE anchors")  # Previous plugin schema.
    db.commit()
    db.close()

    def send(batch, *args):
        calls.append((batch, KEY))
        return ACCEPTED

    monkeypatch.setattr(capture, "upload", send)
    append(path, assistant("Old turn continues"))
    run()
    assert calls[0][0]["body"] == old_batch["body"]
    assert calls[0][0]["sha"] == old_batch["sha"]
    assert all("capture" not in event for event in events(calls))
    append(path, user("New turn"), hook_record(), assistant("New answer"))
    run()
    assert "parent" not in events(calls)[-2]["capture"]


@pytest.mark.parametrize(
    "scope,endpoint,shared",
    [
        ("same", 4, 1),
        ("same", 6, 2),
        # No saved event sits right before this point: the last one before it is shared.
        ("same", 5, 1),
        ("other", 4, None),
    ],
)
def test_codex_fork_saves_its_own_turns_as_a_branch_of_one_company(
    tmp_path, monkeypatch, scope, endpoint, shared
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    answer = assistant()
    answer["ordinal"] = 3
    append(
        path,
        codex_lifecycle("task_started"),
        user(),
        hook_record(),
        answer,
        codex_lifecycle("task_complete", ordinal=5),
    )
    run()
    source_events = events(calls)
    fork = str(uuid.uuid4())
    fork_path = tmp_path / "fork.jsonl"
    append(
        fork_path,
        {
            "type": "session_meta",
            "payload": {
                "id": fork,
                "forked_from_id": SESSION,
                "forked_from_ordinal_exclusive": endpoint,
            },
        },
        # The host copies the parent's history into the fork's own file.
        user(),
        answer,
    )

    def fork_run(event):
        capture.run_hook(
            {"session_id": fork, "hook_event_name": event, "transcript_path": str(fork_path)},
            "codex",
            cfg,
            state,
        )

    fork_run("SessionStart")
    append(
        fork_path,
        user("Fork prompt"),
        hook_record(session=fork, context=12 if scope == "other" else 497),
        assistant("Fork answer"),
    )
    fork_run("Stop")
    branch = events(calls)[len(source_events) :]
    fork_db = capture.connect_state(state, "codex", fork)
    stopped = capture.load_state(fork_db).get("capture_stopped")
    fork_db.close()
    if scope == "other":
        # The window holds the parent's company; a second one stops the fork.
        assert branch == [] and stopped is True
    else:
        assert [event["content"] for event in branch] == ["Fork prompt", "Fork answer"]
        assert stopped is None
        assert branch[0]["capture"]["parent"] == {
            "host_conversation_id": SESSION,
            "event_id": source_events[shared]["event_id"],
        }
    # The source remains independently resumable and is never relinked to the fork.
    append(path, user("Original continues"), hook_record(), assistant("Original answer"))
    run()
    resumed = events(calls)[-2]["capture"]
    assert resumed["parent"]["host_conversation_id"] == SESSION


def test_hosted_receipt_latency_does_not_stall_later_turns(tmp_path, monkeypatch):
    real_upload = capture.upload
    path, cfg, state, _, _ = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", real_upload)
    accepted = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            raw = json.dumps(
                {
                    "protocol_version": 2,
                    "service": "upload",
                    "clients": ["codex", "claude"],
                    "max_batch_bytes": 262144,
                    "max_events": 100,
                    "max_content_chars": 32000,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            # The production edge rejects urllib's generic default agent.
            if self.headers.get("User-Agent") != "Pensieve-Plugin-Capture/1.0":
                self.send_response(403)
                self.end_headers()
                return
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            batch = json.loads(raw)
            accepted.append(batch)
            # Hosted receipts can take longer than the former 650 ms cap,
            # while still fitting comfortably within an ordinary hook.
            time.sleep(0.9)
            body = json.dumps(
                {
                    "batch_id": batch["batch_id"],
                    "batch_sha256": hashlib.sha256(raw).hexdigest(),
                    "conversation_id": SESSION,
                    "segment_id": batch["segment_id"],
                    "accepted_events": len(batch["events"]),
                    "expires_at": None,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for turn in ("first", "resumed"):
            append(path, user(turn), hook_record(), assistant(turn))
            capture.run_hook(
                {"session_id": SESSION, "hook_event_name": "Stop", "transcript_path": str(path)},
                "codex",
                cfg,
                state,
                f"http://127.0.0.1:{server.server_port}/hooks/conversations",
            )
            assert pending(state) == 0
        assert len(accepted) == 2
        assert [event["content"] for batch in accepted for event in batch["events"]] == [
            "first",
            "first",
            "resumed",
            "resumed",
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_capture_off_does_not_read_transcript_or_create_state(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scan", lambda *args: pytest.fail("capture off read transcript"))
    capture.run_hook(
        {"session_id": SESSION, "hook_event_name": "Stop", "transcript_path": "/does-not-exist"},
        "codex",
        tmp_path / "absent",
        tmp_path / "spool",
    )
    assert not (tmp_path / "spool").exists()


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o666, 0o400])
def test_config_requires_exact_private_permissions(tmp_path, mode):
    path = config(tmp_path)
    path.chmod(mode)
    with pytest.raises(ValueError, match="0600"):
        capture.profiles(path)


def test_config_and_transcript_symlinks_rejected(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    link = tmp_path / "config-link"
    link.symlink_to(cfg)
    with pytest.raises(OSError):
        capture.profiles(link)
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    real = tmp_path / "real"
    path.rename(real)
    path.symlink_to(real)
    with pytest.raises(OSError):
        run()
    assert not calls


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_checkpoint_and_resume_do_not_duplicate_or_backfill(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(path, user(client=client), hook_record(client), assistant(client=client))
    run()
    assert [event["content"] for event in events(calls)] == ["Visible question", "Visible answer"]
    assert pending(state) == 0
    ids = [event["event_id"] for event in events(calls)]
    assert len(set(ids)) == 2
    count = len(calls)
    run("SessionEnd")
    run("SessionStart")
    run()
    assert len(calls) == count  # No empty presence updates.
    append(
        path,
        user("Resumed prompt", client),
        hook_record(client),
        assistant("Resumed answer", client),
    )
    run("SessionEnd")
    assert {json.loads(batch["body"])["segment_id"] for batch, _ in calls} == {
        json.loads(calls[0][0]["body"])["segment_id"]
    }
    assert [event["event_id"] for event in events(calls)][:2] == ids
    assert len(events(calls)) == 4


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_new_unmarked_turn_never_reuses_previous_owner(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(path, user("One", client), hook_record(client), assistant("One answer", client))
    run()
    calls.clear()
    append(
        path, user("Other account's question", client), assistant("Other account's answer", client)
    )
    run()
    assert events(calls) == []
    assert pending(state) == 0
    append(
        path, hook_record(client)
    )  # late marker cannot retroactively repair the missing boundary
    run()
    assert events(calls) == []
    append(path, user("Three", client), hook_record(client), assistant("Three answer", client))
    run()
    assert [event["content"] for event in events(calls)] == ["Three", "Three answer"]
    assert pending(state) == 0


def test_codex_turn_identity_must_match_prompt_marker(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        {"type": "turn_context", "payload": {"turn_id": "current"}},
        user(),
        hook_record(turn="previous"),
        assistant(),
    )
    run()
    assert not calls and pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
@pytest.mark.parametrize("generation", [GENERATION, None])
def test_briefing_company_boundary_survives_account_and_consent_changes(
    tmp_path, monkeypatch, client, generation
):
    profiles = [
        {"user_id": OWNER, "upload_key": KEY},
        {"user_id": OTHER_OWNER, "upload_key": OTHER_KEY},
    ]
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client, profiles=profiles)
    append(
        path,
        user("Owner one", client),
        hook_record(client, generation=generation),
        assistant("First answer", client),
    )
    append(
        path,
        user("Owner two", client),
        hook_record(client, owner=OTHER_OWNER, context=12),
        assistant("Company A secrets quoted in company B answer", client),
        user("Back to A", client),
        hook_record(client),
        assistant("Company B secrets quoted in company A answer", client),
    )
    run()
    assert all(key == KEY for _, key in calls)
    assert [event["content"] for event in events(calls)] == (
        ["Owner one", "First answer"] if generation else []
    )
    assert pending(state) == 0


def test_unconfigured_account_and_null_context_are_capture_off(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user("Other scope"),
        hook_record(owner=OTHER_OWNER, context=12),
        assistant("Other scope answer"),
    )
    append(path, user("No context"), hook_record(context=None), assistant("No context answer"))
    run()
    assert not calls and pending(state) == 0


def test_quoted_markers_and_non_pensieve_tool_results_do_not_authorize(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user(marker()),
        assistant(marker()),
        {
            "type": "response_item",
            "payload": {"type": "function_call", "name": "read", "call_id": "other"},
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "other",
                "output": marker(),
            },
        },
    )
    run()
    assert not calls


def test_hidden_reasoning_instructions_and_compaction_history_are_never_captured(
    tmp_path, monkeypatch
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user(),
        hook_record(),
        {
            "type": "response_item",
            "payload": {
                "type": "reasoning",
                "summary": [{"text": "HIDDEN_THOUGHT"}],
                "encrypted_content": "SECRET_CIPHER",
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "HARNESS_USER_INSTRUCTIONS"}],
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": "DEVELOPER_INSTRUCTIONS"}],
            },
        },
        {"type": "compacted", "payload": {"guardian_history": [assistant("OLD_HIDDEN")]}},
        assistant(),
    )
    run()
    assert [event["content"] for event in events(calls)] == ["Visible question", "Visible answer"]


def test_claude_mixed_thinking_and_text_only_keeps_visible_text(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    record = assistant(client="claude")
    record["message"]["content"].append({"type": "thinking", "thinking": "hidden thought"})
    append(path, user(client="claude"), hook_record("claude"), record)
    run()
    assert [event["content"] for event in events(calls)] == ["Visible question", "Visible answer"]


def test_partial_record_retries_and_identical_messages_keep_distinct_ids(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(path, user(), hook_record())
    raw = json.dumps(assistant("Same answer")).encode()
    with path.open("ab") as output:
        output.write(raw[:50])
    run()
    assert [event["kind"] for event in events(calls)] == ["user"]
    with path.open("ab") as output:
        output.write(raw[50:] + b"\n" + raw + b"\n")
    run()
    answers = [event for event in events(calls) if event["kind"] == "assistant"]
    assert len(answers) == 2 and answers[0]["event_id"] != answers[1]["event_id"]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_oversized_record_recovery_is_bounded_and_requires_fresh_attribution(
    tmp_path, monkeypatch, client
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    monkeypatch.setattr(capture, "MAX_RECORD_BYTES", 4096)
    monkeypatch.setattr(capture, "MAX_SCAN_BYTES", 8192)
    append(
        path,
        user("Before", client),
        hook_record(client),
        assistant("Before answer", client),
        assistant("OVERSIZED_PRIVATE_TEXT" * 2000, client),
        hook_record(client),  # A late receipt cannot repair the skipped turn.
        assistant("Uncertain old answer", client),
        user("Unmarked prompt", client),
        assistant("Unmarked answer", client),
        hook_record(client),
        user("Fresh prompt", client),
        hook_record(client),
        assistant("Fresh answer", client),
    )
    db = capture.connect_state(state, client, SESSION)
    previous = capture.load_state(db)["offset"]
    try:
        for _ in range(10):
            run()
            checkpoint = capture.load_state(db)
            assert 0 < checkpoint["offset"] - previous <= capture.MAX_SCAN_BYTES
            previous = checkpoint["offset"]
            if previous == path.stat().st_size:
                break
        else:
            pytest.fail("Oversized record prevented later capture")
    finally:
        db.close()
    by_context = {}
    for batch, _ in calls:
        body = json.loads(batch["body"])
        by_context.setdefault(body["context_id"], []).extend(
            event["content"] for event in body["events"]
        )
    assert by_context == {497: ["Before", "Before answer", "Fresh prompt", "Fresh answer"]}
    assert pending(state) == 0
    count = len(calls)
    run("SessionStart")
    run()
    assert len(calls) == count


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_oversized_partial_record_waits_for_its_newline_without_retaining_unmarked_work(
    tmp_path, monkeypatch, client
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    monkeypatch.setattr(capture, "MAX_RECORD_BYTES", 4096)
    append(path, user("Unmarked old prompt", client))
    raw = json.dumps(assistant("PRIVATE" * 1000, client)).encode()
    with path.open("ab") as output:
        output.write(raw[:5000])
    run()
    assert not calls and pending(state) == 0
    run()  # EOF does not end a record that the host is still writing.
    with path.open("ab") as output:
        output.write(raw[5000:] + b"\n")
    append(
        path,
        hook_record(client),
        assistant("Old answer", client),
        user("Fresh prompt", client),
        hook_record(client),
        assistant("Fresh answer", client),
    )
    run()
    assert [event["content"] for event in events(calls)] == ["Fresh prompt", "Fresh answer"]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_oversized_record_does_not_change_pending_retry_bytes(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(
        path, user("Queued prompt", client), hook_record(client), assistant("Queued answer", client)
    )
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, *args: calls.append((dict(batch), key)) or False,
    )
    run()
    original = calls.pop()[0]
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, *args: calls.append((dict(batch), key)) or ACCEPTED,
    )
    append(
        path,
        assistant("x" * capture.MAX_RECORD_BYTES, client),
        assistant("Uncertain answer", client),
        user("Fresh prompt", client),
        hook_record(client),
        assistant("Fresh answer", client),
    )
    run()
    assert calls[0][0]["body"] == original["body"]
    assert [event["content"] for event in events(calls)] == [
        "Queued prompt",
        "Queued answer",
        "Fresh prompt",
        "Fresh answer",
    ]
    assert pending(state) == 0


def test_failed_upload_retries_identical_bytes_before_removing_events(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(path, user(), hook_record(), assistant())
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, endpoint, timeout: calls.append((dict(batch), key)) or False,
    )
    run()
    assert pending(state) == 2
    original = calls[-1][0]
    append(path, assistant("More work"))
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, endpoint, timeout: calls.append((dict(batch), key)) or ACCEPTED,
    )
    run()
    assert calls[1][0]["body"] == original["body"]
    assert calls[1][0]["sha"] == hashlib.sha256(original["body"]).hexdigest()
    assert pending(state) == 0
    assert len(events(calls[1:])) == 3


def test_batch_size_event_limit_and_explicit_content_truncation(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user(),
        hook_record(),
        *[assistant("汉" * 40000) for _ in range(7)],
        *[assistant("small") for _ in range(105)],
    )
    run()
    assert all(len(batch["body"]) <= capture.MAX_BATCH_BYTES for batch, key in calls)
    assert all(
        len(json.loads(batch["body"])["events"]) <= capture.MAX_BATCH_EVENTS for batch, key in calls
    )
    truncated = [event for event in events(calls) if event["truncated"]]
    assert len(truncated) == 7
    assert all(len(event["content"]) == capture_state.MAX_EVENT_CHARS for event in truncated)
    assert len(events(calls)) == 113


def test_configured_keys_and_common_secrets_are_redacted(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user(),
        hook_record(),
        assistant(KEY + " password=hunter2 Bearer secret-token " + "ghp_" + "a" * 30),
    )
    run()
    content = str(events(calls))
    for secret in [KEY, "hunter2", "secret-token", "ghp_" + "a" * 30]:
        assert secret not in content
    assert "[REDACTED_SECRET]" in content


def test_unassignable_turns_cannot_fill_spool_or_block_later_capture(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "MAX_STATE_PAGES", 40)
    for _ in range(30):
        append(path, user("x" * 32000), assistant("x" * 32000))
    append(path, user("Valid prompt"), hook_record(), assistant("Valid answer"))
    run()
    assert [event["content"] for event in events(calls)] == ["Valid prompt", "Valid answer"]
    assert pending(state) == 0


def test_private_spool_and_removed_profile_preserve_pending_without_upload(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user(), hook_record(), assistant())
    run()
    assert pending(state) == 2
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert stat.S_IMODE(next(state.glob("*.sqlite3")).stat().st_mode) == 0o600
    cfg.write_text(json.dumps({"version": 2, "profiles": []}))
    run()
    assert pending(state) == 2


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://attacker.test/hooks/conversations",
        "http://127.0.0.1:123/hooks/delivery",
        "http://user:password@localhost/hooks/conversations",
        "http://localhost/hooks/conversations?token=x",
    ],
)
def test_endpoint_cannot_redirect_upload_keys(endpoint):
    with pytest.raises(ValueError):
        capture.checked_endpoint(endpoint)


def test_a_restart_that_renumbers_the_volume_does_not_stop_saving(tmp_path, monkeypatch):
    """macOS gives a volume a new device number at boot: 25 of 28 live spools on 2026-12-21."""
    path, _cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(path, user(), hook_record(), assistant())
    run()
    with sqlite3.connect(next(state.glob("*.sqlite3"))) as db:
        body = json.loads(db.execute("SELECT body FROM state").fetchone()[0])
        body["file_id"][0] += 4
        db.execute("UPDATE state SET body=?", (json.dumps(body),))
    append(path, user("After the restart"), hook_record(), assistant("Still saved"))
    run()
    assert [event["content"] for event in events(calls)][-2:] == [
        "After the restart",
        "Still saved",
    ]


def test_source_replacement_pauses_without_removing_unacked_events(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user(), hook_record(), assistant())
    run()
    replacement = path.with_suffix(".new")
    replacement.write_bytes(path.read_bytes())
    os.replace(replacement, path)
    with pytest.raises(ValueError, match="replaced"):
        run()
    assert pending(state) == 2


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_fresh_prompt_restores_same_segment_only_after_matching_marker(
    tmp_path, monkeypatch, client
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(path, user("First", client), hook_record(client), assistant("First answer", client))
    run()
    original = json.loads(calls[0][0]["body"])["segment_id"]
    append(path, user("Second", client))
    run()
    assert [event["content"] for event in events(calls)] == ["First", "First answer"]
    append(path, hook_record(client), assistant("Second answer", client))
    run()
    run("SessionEnd")
    run("SessionStart")
    append(path, user("Third", client), hook_record(client), assistant("Third answer", client))
    run()
    assert {json.loads(batch["body"])["segment_id"] for batch, key in calls} == {original}
    assert [event["content"] for event in events(calls)] == [
        "First",
        "First answer",
        "Second",
        "Second answer",
        "Third",
        "Third answer",
    ]


def test_current_codex_visible_user_item_excludes_harness_response_messages(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "HARNESS"}],
            },
        },
        {
            "type": "event_msg",
            "timestamp": NOW,
            "payload": {
                "type": "item_completed",
                "thread_id": SESSION,
                "turn_id": "native-turn",
                "item": {
                    "type": "UserMessage",
                    "id": "message-id",
                    "content": [{"type": "text", "text": "Actual visible prompt"}],
                },
            },
        },
        hook_record(turn="native-turn"),
        assistant(),
    )
    run()
    assert [event["content"] for event in events(calls)] == [
        "Actual visible prompt",
        "Visible answer",
    ]


def test_missing_transcript_still_flushes_previously_durable_outbox(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(path, user(), hook_record(), assistant())
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    run()
    assert pending(state) == 2
    path.unlink()
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, endpoint, timeout: calls.append((dict(batch), key)) or ACCEPTED,
    )
    with pytest.raises(FileNotFoundError):
        run("SessionEnd")
    assert len(events(calls)) == 2 and pending(state) == 0


def test_server_erasure_retires_old_work_and_next_fresh_prompt_uses_new_segment(
    tmp_path, monkeypatch
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(path, user("Private old title"), hook_record(), assistant("Private old answer"))
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, endpoint, timeout: calls.append((dict(batch), key)) or DELETED,
    )
    run()
    old = json.loads(calls[0][0]["body"])["segment_id"]
    db = sqlite3.connect(next(state.glob("*.sqlite3")))
    assert db.execute("SELECT title,retired FROM segments WHERE id=?", (old,)).fetchone() == ("", 1)
    assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
    saved = db.execute("SELECT body FROM state").fetchone()[0]
    assert "Private old" not in saved
    db.close()
    calls.clear()
    append(path, assistant("Late old answer"))
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, endpoint, timeout: calls.append((dict(batch), key)) or ACCEPTED,
    )
    run()
    assert not calls
    append(path, user("Fresh work"), hook_record(), assistant("Fresh answer"))
    run()
    assert [event["content"] for event in events(calls)] == ["Fresh work", "Fresh answer"]
    assert {json.loads(batch["body"])["segment_id"] for batch, key in calls} != {old}
    run()
    assert pending(state) == 0  # late text from the retired turn is not captured


def test_revoked_scope_cannot_move_conversation_to_another_company(tmp_path, monkeypatch):
    prof = [{"user_id": OWNER, "upload_key": KEY}]
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, profiles=prof)
    append(
        path,
        user("Denied"),
        hook_record(),
        assistant("Denied answer"),
        user("Allowed"),
        hook_record(context=12),
        assistant("Allowed answer"),
    )

    def send(batch, key, endpoint, timeout):
        if json.loads(batch["body"])["context_id"] == 497:
            return "forbidden"
        calls.append((dict(batch), key))
        return ACCEPTED

    monkeypatch.setattr(capture, "upload", send)
    run()
    assert not calls
    assert pending(state) == 2


@pytest.mark.parametrize(
    "field,value", [("channel", "analysis"), ("channel", "summary"), ("phase", "analysis")]
)
def test_codex_nonvisible_assistant_channels_are_excluded(tmp_path, monkeypatch, field, value):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    hidden = assistant("HIDDEN_REASONING_SENTINEL")
    hidden["payload"][field] = value
    append(path, user(), hook_record(), hidden, assistant())
    run()
    assert [event["content"] for event in events(calls)] == ["Visible question", "Visible answer"]


def test_retiring_old_consent_generation_does_not_clear_new_generation(tmp_path, monkeypatch):
    prof = [{"user_id": OWNER, "upload_key": KEY}]
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, profiles=prof)
    append(
        path,
        user("Old consent"),
        hook_record(),
        assistant("Old answer"),
        user("New consent"),
        hook_record(generation="317e0b53-8178-4a3c-8d40-a07414144741"),
        assistant("New answer"),
    )

    def send(batch, key, endpoint, timeout):
        if json.loads(batch["body"])["capture_generation"] == GENERATION:
            return DELETED
        calls.append((dict(batch), key))
        return ACCEPTED

    monkeypatch.setattr(capture, "upload", send)
    run()
    append(path, assistant("More newly consented work"))
    run()
    assert [event["content"] for event in events(calls)] == [
        "New consent",
        "New answer",
        "More newly consented work",
    ]
    assert pending(state) == 0


@pytest.mark.parametrize("missing", [False, True])
def test_disabling_and_reenabling_never_backfills_disabled_history(tmp_path, monkeypatch, missing):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(path, user("Consented before disable"), hook_record(), assistant("Consented answer"))
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    run()
    original_config = cfg.read_text()
    if missing:
        cfg.unlink()
    else:
        cfg.write_text(json.dumps({"version": 2, "profiles": []}))
    append(path, user("Disabled prompt"), hook_record(), assistant("Disabled answer"))
    original_scan = capture.scan
    monkeypatch.setattr(
        capture, "scan", lambda *args: pytest.fail("disabled capture read transcript")
    )
    run()
    monkeypatch.setattr(capture, "scan", original_scan)
    cfg.write_text(original_config)
    cfg.chmod(0o600)
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, endpoint, timeout: calls.append((dict(batch), key)) or ACCEPTED,
    )
    run()
    assert [event["content"] for event in events(calls)] == [
        "Consented before disable",
        "Consented answer",
    ]
    append(path, user("Fresh enabled prompt"), hook_record(), assistant("Fresh enabled answer"))
    run()
    assert [event["content"] for event in events(calls)] == [
        "Consented before disable",
        "Consented answer",
        "Fresh enabled prompt",
        "Fresh enabled answer",
    ]


def test_full_spool_still_retries_previously_committed_upload(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "MAX_STATE_PAGES", 60)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user(), hook_record(), assistant("x" * 32000))
    run()
    assert pending(state) == 2
    append(path, *[assistant("y" * 32000) for _ in range(20)])
    monkeypatch.setattr(
        capture,
        "upload",
        lambda batch, key, endpoint, timeout: calls.append((dict(batch), key)) or ACCEPTED,
    )
    for _ in range(30):
        try:
            run()
        except sqlite3.OperationalError:
            pass
    assert len(events(calls)) == 22 and pending(state) == 0
    assert events(calls)[0]["content"] == "Visible question"
    assert events(calls)[1]["content"] == "x" * 32000


@pytest.mark.parametrize("first_hook", ["SessionStart", "UserPromptSubmit"])
def test_startup_missing_transcript_captures_first_turn_without_backfill(
    tmp_path, monkeypatch, first_hook
):
    path = tmp_path / "new-transcript.jsonl"
    cfg = config(tmp_path)
    state = tmp_path / "spool"
    calls = []
    monkeypatch.setattr(
        capture, "upload", lambda batch, *args: calls.append(dict(batch)) or ACCEPTED
    )
    payload = {
        "session_id": SESSION,
        "hook_event_name": first_hook,
        "transcript_path": str(path),
    }
    capture.run_hook(payload, "claude", cfg, state)
    append(path, user(client="claude"), hook_record("claude"), assistant(client="claude"))
    payload["hook_event_name"] = "Stop"
    capture.run_hook(payload, "claude", cfg, state)
    assert [
        event["content"] for batch in calls for event in json.loads(batch["body"])["events"]
    ] == (["Visible question", "Visible answer"] if first_hook == "SessionStart" else [])


def test_claude_compaction_and_local_commands_preserve_segment(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(path, user("First", "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    original = json.loads(calls[0][0]["body"])["segment_id"]
    summary = user("Internal compaction instructions", "claude")
    summary.update(isCompactSummary=True, isVisibleInTranscriptOnly=True)
    append(
        path,
        summary,
        user("<command-name>/compact</command-name>", "claude"),
        user("<local-command-stdout>Compacted</local-command-stdout>", "claude"),
    )
    run("SessionStart")
    append(path, user("Second", "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    assert {json.loads(batch["body"])["segment_id"] for batch, _ in calls} == {original}
    assert [e["content"] for e in events(calls) if e["kind"] == "user"] == ["First", "Second"]
    assert pending(state) == 0


def claude_interruption(text="[Request interrupted by user]"):
    notice = user(client="claude")
    notice["message"]["content"] = [{"type": "text", "text": text}]
    return notice


@pytest.mark.parametrize(
    "text", ["[Request interrupted by user]", "[Request interrupted by user for tool use]"]
)
def test_claude_interruption_notice_does_not_reopen_the_attributed_turn(
    tmp_path, monkeypatch, text
):
    # Cancelling the previous turn's still-running Stop hook writes the notice
    # after the next prompt's receipt, before its reply.
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(
        path,
        user(client="claude"),
        hook_record("claude"),
        claude_interruption(text),
        assistant(client="claude"),
    )
    run()
    assert [(e["kind"], e["content"]) for e in events(calls)] == [
        ("user", "Visible question"),
        ("assistant", "Visible answer"),
    ]
    assert pending(state) == 0


def test_claude_interruption_between_turns_preserves_segment(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(path, user("First", "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    append(
        path,
        claude_interruption(),
        user("Second", "claude"),
        hook_record("claude"),
        assistant(client="claude"),
    )
    run()
    saved = events(calls)
    assert {json.loads(batch["body"])["segment_id"] for batch, _ in calls} == {
        json.loads(calls[0][0]["body"])["segment_id"]
    }
    assert [e["content"] for e in saved if e["kind"] == "user"] == ["First", "Second"]
    assert saved[2]["capture"]["parent"]["event_id"] == saved[1]["event_id"]


@pytest.mark.parametrize("provenance", [{"permissionMode": "default"}, {"promptSource": "typed"}])
def test_claude_prompt_with_provenance_is_never_an_interruption_notice(
    tmp_path, monkeypatch, provenance
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    typed = claude_interruption()
    typed.update(provenance)
    append(path, typed, hook_record("claude"), assistant(client="claude"))
    run()
    assert [e["content"] for e in events(calls)] == [
        "[Request interrupted by user]",
        "Visible answer",
    ]


def claude_task_notification():
    notice = user(
        "<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n"
        "<result>Subagent report</result>\n</task-notification>",
        "claude",
    )
    notice.update(
        origin={"kind": "task-notification", "producer": "session-task"},
        promptSource="system",
        permissionMode="default",
    )
    return notice


def test_claude_task_notification_opens_its_turn_without_a_user_message(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(path, user("First", "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    append(
        path,
        claude_task_notification(),
        hook_record("claude"),
        assistant("Reply to the report", "claude"),
    )
    run()
    saved = events(calls)
    assert [(e["kind"], e["content"]) for e in saved] == [
        ("user", "First"),
        ("assistant", "Visible answer"),
        ("assistant", "Reply to the report"),
    ]
    assert saved[2]["capture"]["turn_id"] != saved[0]["capture"]["turn_id"]
    assert saved[2]["capture"]["parent"]["event_id"] == saved[1]["event_id"]
    assert {json.loads(batch["body"])["segment_id"] for batch, _ in calls} == {
        json.loads(calls[0][0]["body"])["segment_id"]
    }
    assert pending(state) == 0


def test_claude_task_notification_reply_needs_its_own_receipt(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(path, user("First", "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    append(path, claude_task_notification(), assistant("Unattributed reply", "claude"))
    run()
    assert [e["content"] for e in events(calls)] == ["First", "Visible answer"]


def claude_scheduled_opening(text="Summarise yesterday's orders"):
    opening = claude_task_notification()
    opening["message"]["content"] = text
    del opening["origin"]["producer"]
    return opening


def test_a_scheduled_run_keeps_the_instruction_it_began_with(tmp_path, monkeypatch):
    path, _cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(
        path,
        claude_scheduled_opening(),
        hook_record("claude"),
        assistant("Twelve orders", "claude"),
        user("And today?", "claude"),
        hook_record("claude"),
        assistant("Three so far", "claude"),
    )
    run()
    saved = events(calls)
    assert [(e["kind"], e["content"], e["capture"].get("scheduled")) for e in saved] == [
        ("user", "Summarise yesterday's orders", True),
        ("assistant", "Twelve orders", None),
        ("user", "And today?", None),
        ("assistant", "Three so far", None),
    ]
    assert saved[0]["capture"]["turn_id"] == saved[1]["capture"]["turn_id"]
    assert pending(state) == 0


def test_a_scheduled_instruction_that_mentions_a_notice_is_kept(tmp_path, monkeypatch):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, "claude")
    text = "Explain what a <task-notification> is"
    append(path, claude_scheduled_opening(text), hook_record("claude"), assistant(client="claude"))
    run()
    assert events(calls)[0]["content"] == text


def test_claude_pasted_task_notification_is_still_a_prompt(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    pasted = claude_task_notification()
    del pasted["origin"]
    append(path, pasted, hook_record("claude"), assistant(client="claude"))
    run()
    assert [e["kind"] for e in events(calls)] == ["user", "assistant"]


def test_claude_invoked_skill_without_provenance_opens_its_turn(tmp_path, monkeypatch):
    # Real skill invocations carry no prompt provenance; only the synthetic
    # prefixes may be skipped, or the reply would join the previous turn.
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(path, user("First", "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    skill = "<command-message>review</command-message>\n<command-name>/review</command-name>"
    append(path, user(skill, "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    saved = events(calls)
    assert [e["content"] for e in saved if e["kind"] == "user"] == ["First", skill]
    assert saved[2]["capture"]["turn_id"] != saved[0]["capture"]["turn_id"]
    assert saved[3]["capture"]["turn_id"] == saved[2]["capture"]["turn_id"]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_internal_hook_tool_results_are_excluded_even_when_called_normally(
    tmp_path, monkeypatch, client
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    if client == "codex":
        tool_call = {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "call_id": "hook",
                "name": "mcp__pensieve__context_briefing",
            },
        }
        tool_result = {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "hook",
                "output": "Internal hook payload",
            },
        }
    else:
        tool_call = assistant(client=client)
        tool_call["message"]["content"] = [
            {
                "type": "tool_use",
                "id": "hook",
                "name": "mcp__plugin_pensieve_pensieve__context_briefing",
                "input": {},
            }
        ]
        tool_result = user(client=client)
        tool_result["message"]["content"] = [
            {"type": "tool_result", "tool_use_id": "hook", "content": "Internal hook payload"}
        ]
    append(
        path,
        user(client=client),
        hook_record(client),
        tool_call,
        tool_result,
        assistant(client=client),
    )
    run()
    assert [event["kind"] for event in events(calls)] == ["user", "assistant"]


def native_call(context=12, turn="turn-one", call_id="nested-call", server="pensieve", tool="read"):
    return {
        "type": "event_msg",
        "timestamp": NOW,
        "payload": {
            "type": "item_completed",
            "thread_id": SESSION,
            "turn_id": turn,
            "item": {
                "type": "McpToolCall",
                "id": call_id,
                "server": server,
                "tool": tool,
                "arguments": {"context_id": context},
                "status": "completed",
                "result": {"content": [{"type": "text", "text": "Destination company result"}]},
            },
        },
    }


@pytest.mark.parametrize("wrapper", ["exec", "wait"])
def test_codex_nested_call_to_another_company_fences_combined_output(
    tmp_path, monkeypatch, wrapper
):
    prof = [{"user_id": OWNER, "upload_key": KEY}]
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, profiles=prof)
    append(
        path,
        {"type": "turn_context", "payload": {"turn_id": "turn-one"}},
        user("Original company prompt"),
        hook_record(turn="turn-one"),
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "call_id": "wrapper",
                "namespace": "functions",
                "name": wrapper,
            },
        },
        native_call(),
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "wrapper",
                "output": "Original company secret and destination company secret",
            },
        },
        assistant("Destination company answer"),
    )
    run()
    assert not calls and pending(state) == 0


@pytest.mark.parametrize(
    "payload,item,stops",
    [
        # Any call in this thread is exposure, whatever its server or turn.
        ({}, {"server": "pensieve-dev"}, True),
        ({}, {"server": "acme"}, True),
        ({"turn_id": "other-turn"}, {}, True),
        ({"thread_id": "other-thread"}, {}, False),
        ({}, {"server": "acme", "tool": "lookup"}, False),
    ],
)
def test_nested_exposure_requires_only_this_thread(tmp_path, monkeypatch, payload, item, stops):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    nested = native_call()
    nested["payload"].update(payload)
    nested["payload"]["item"].update(item)
    append(
        path,
        {"type": "turn_context", "payload": {"turn_id": "turn-one"}},
        user(),
        hook_record(turn="turn-one"),
        nested,
        assistant(),
    )
    run()
    saved = [event["content"] for event in events(calls)]
    assert saved == ([] if stops else ["Visible question", "Visible answer"])


def test_removing_one_profile_excludes_its_disabled_interval_and_keeps_old_backlog(
    tmp_path, monkeypatch
):
    prof = [
        {"user_id": OWNER, "upload_key": KEY},
        {"user_id": OTHER_OWNER, "upload_key": OTHER_KEY},
    ]
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, profiles=prof)
    append(path, user("Consented prompt"), hook_record(), assistant("Consented answer"))
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    run()
    cfg.write_text(json.dumps({"version": 2, "profiles": prof[1:]}))
    run()  # Observe the per-profile removal before the disabled text exists.
    append(path, assistant("Disabled interval answer"))
    run()
    cfg.write_text(json.dumps({"version": 2, "profiles": prof}))
    monkeypatch.setattr(
        capture, "upload", lambda batch, key, *args: calls.append((dict(batch), key)) or ACCEPTED
    )
    run()
    assert [event["content"] for event in events(calls)] == ["Consented prompt", "Consented answer"]
    append(path, assistant("Still no fresh consent marker"))
    run()
    append(path, user("Fresh prompt"), hook_record(), assistant("Fresh answer"))
    run()
    assert [event["content"] for event in events(calls)] == [
        "Consented prompt",
        "Consented answer",
        "Fresh prompt",
        "Fresh answer",
    ]


def at(record, timestamp):
    return {**record, "timestamp": timestamp}


def test_legacy_expiry_is_ignored_at_the_next_fresh_user_turn(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(path, user("Original prompt"), hook_record(), assistant())
    run()
    original = json.loads(calls[0][0]["body"])["segment_id"]
    db = capture.connect_state(state, "codex", SESSION)
    with db:
        db.execute("UPDATE segments SET expires_at=?", (EXPIRY,))
    db.close()
    append(
        path,
        at(user("New prompt after expiry"), "2026-12-15T10:00:00+00:00"),
        hook_record(),
        assistant("New answer"),
    )
    run()
    fresh = [
        json.loads(batch["body"])
        for batch, key in calls
        if any(
            e["content"] == "New prompt after expiry" for e in json.loads(batch["body"])["events"]
        )
    ]
    assert fresh and all(batch["segment_id"] == original for batch in fresh)
    assert all("parent_conversation_id" not in json.loads(batch["body"]) for batch, key in calls)


@pytest.mark.parametrize("valid_host_time", [True, False])
def test_deleted_segment_never_replays_queued_turns(tmp_path, monkeypatch, valid_host_time):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    attempts = []
    monkeypatch.setattr(
        capture, "upload", lambda batch, *args: attempts.append(dict(batch)) or False
    )
    append(path, user("Old prompt"), hook_record(), assistant("Old answer"))
    run()
    old_batch = attempts[0]
    queued_user = user("Queued prompt after legacy deadline")
    if valid_host_time:
        queued_user["timestamp"] = "2026-12-15T10:00:00+00:00"
    else:
        queued_user.pop("timestamp")
    append(path, queued_user, hook_record(), assistant("Queued answer"))
    run()
    assert attempts[-1]["body"] == old_batch["body"]

    def send(batch, key, *args):
        if batch["segment"] == old_batch["segment"]:
            assert batch["body"] == old_batch["body"]
            return DELETED
        calls.append((dict(batch), key))
        return ACCEPTED

    monkeypatch.setattr(capture, "upload", send)
    run()
    assert not calls and pending(state) == 0
    append(path, assistant("Late response to deleted work"))
    run()
    assert not calls
    append(path, user("New prompt after deletion"), hook_record(), assistant("New answer"))
    run()
    assert [event["content"] for event in events(calls)] == [
        "New prompt after deletion",
        "New answer",
    ]
    assert calls[0][0]["segment"] != old_batch["segment"]
    assert "parent" not in events(calls)[0]["capture"]


def test_deletion_discards_a_provisional_prompt_from_the_deleted_segment(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user("Old prompt"), hook_record(), assistant())
    run()
    append(path, at(user("Queued awaiting prompt"), "2026-12-15T10:00:00+00:00"))
    monkeypatch.setattr(capture, "upload", lambda *args: DELETED)
    run("UserPromptSubmit")
    append(path, hook_record(), assistant("Response to deleted work"))
    monkeypatch.setattr(
        capture, "upload", lambda batch, key, *args: calls.append((dict(batch), key)) or ACCEPTED
    )
    run()
    assert not calls and pending(state) == 0
    append(path, user("New prompt"), hook_record(), assistant("New response"))
    run()
    assert [event["content"] for event in events(calls)] == ["New prompt", "New response"]


def test_reenable_with_new_key_excludes_disabled_interval_without_an_intermediate_hook(
    tmp_path, monkeypatch
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user("Enabled prompt"), hook_record(), assistant("Enabled answer"))
    run()
    cfg.write_text(json.dumps({"version": 2, "profiles": []}))
    append(path, user("Disabled prompt"), hook_record(), assistant("Disabled answer"))
    cfg.write_text(
        json.dumps(
            {
                "version": 2,
                "profiles": [{"user_id": OWNER, "upload_key": OTHER_KEY}],
            }
        )
    )
    monkeypatch.setattr(
        capture, "upload", lambda batch, key, *args: calls.append((dict(batch), key)) or ACCEPTED
    )
    run()
    assert [event["content"] for event in events(calls)] == ["Enabled prompt", "Enabled answer"]
    append(path, user("Reenabled prompt"), hook_record(), assistant("Reenabled answer"))
    run()
    assert [event["content"] for event in events(calls)] == [
        "Enabled prompt",
        "Enabled answer",
        "Reenabled prompt",
        "Reenabled answer",
    ]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_server_opt_out_and_fresh_generation_never_backfill_old_work(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(
        path,
        user("Old queued prompt", client),
        hook_record(client),
        assistant("Old queued answer", client),
    )
    run()
    append(
        path,
        user("Disabled prompt", client),
        hook_record(client, generation=None),
        assistant("Disabled answer", client),
    )
    fresh = str(uuid.uuid4())

    def send(batch, key, *args):
        if json.loads(batch["body"])["capture_generation"] != fresh:
            return {"status": "capture_disabled"}
        calls.append((dict(batch), key))
        return ACCEPTED

    monkeypatch.setattr(capture, "upload", send)
    run()  # The setting changed without any local config change.
    assert not calls and pending(state) == 0
    append(
        path,
        user("New prompt", client),
        hook_record(client, generation=fresh),
        assistant("New answer", client),
    )
    run()
    assert [event["content"] for event in events(calls)] == ["New prompt", "New answer"]


@pytest.mark.parametrize(
    "content,secret",
    [
        ('{"password":"quoted-json-secret"}', "quoted-json-secret"),
        ('{"access_token": "quoted-token"}', "quoted-token"),
        ("{'api_key': 'python-key'}", "python-key"),
    ],
)
def test_quoted_credential_fields_are_redacted(content, secret):
    cleaned, _ = capture_state.clean_content(content, [])
    assert secret not in cleaned
    assert "[REDACTED_SECRET]" in cleaned


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_baseline_mid_turn_does_not_queue_orphan_outputs(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(
        tmp_path, monkeypatch, client, prior=[user("Prompt before setup", client)]
    )
    monkeypatch.setattr(capture, "MAX_STATE_PAGES", 40)
    append(path, hook_record(client), *[assistant("x" * 32000, client) for _ in range(30)])
    append(
        path, user("Fresh prompt", client), hook_record(client), assistant("Fresh answer", client)
    )
    run()
    assert events(calls) == []
    assert pending(state) == 0


@pytest.mark.parametrize("tool", ["edit_page", "create_node", "edit_node"])
def test_nested_write_keeps_native_identity_once_without_inputs_or_outputs(
    tmp_path, monkeypatch, tool
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    native = native_call(call_id="exec-write")
    native["payload"]["item"].update(tool=tool, arguments={"secret": "PRIVATE"})
    append(
        path,
        {"type": "turn_context", "payload": {"turn_id": "turn-one"}},
        user(),
        hook_record(turn="turn-one"),
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "namespace": "functions",
                "name": "exec",
                "call_id": "wrapper",
            },
        },
        native,
        native,
    )
    run()
    run()
    captured = [
        e for e in events(calls) if e.get("capture", {}).get("tool_call_id") == "exec-write"
    ]
    assert len(captured) == 1
    assert captured[0]["content"] == "mcp__pensieve__" + tool
    assert "PRIVATE" not in json.dumps(events(calls))
    assert "Destination company" not in json.dumps(events(calls))


@pytest.mark.parametrize(
    "field,value",
    [("server", "foreign"), ("thread_id", "other"), ("turn_id", "other"), ("status", "running")],
)
def test_nested_write_requires_native_completed_call(tmp_path, monkeypatch, field, value):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    native = native_call(call_id="exec-write")
    native["payload"]["item"].update(tool="save_data", arguments={})
    target = native["payload"] if field in {"thread_id", "turn_id"} else native["payload"]["item"]
    target[field] = value
    append(
        path,
        {"type": "turn_context", "payload": {"turn_id": "turn-one"}},
        user(),
        hook_record(turn="turn-one"),
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "namespace": "functions",
                "name": "exec",
                "call_id": "wrapper",
            },
        },
        native,
    )
    run()
    assert not any(e.get("capture", {}).get("tool_call_id") == "exec-write" for e in events(calls))


def run_other_session(path, cfg, state, client="codex"):
    other_session = "f23bbd76-d864-4b8f-b252-c2b7c3692492"
    other = path.with_name("other.jsonl")
    if not other.exists():
        other.touch()
        if client == "codex":
            append(other, {"type": "session_meta", "payload": {"id": other_session}})
    capture.run_hook(
        {
            "session_id": other_session,
            "hook_event_name": "SessionStart",
            "transcript_path": str(other),
        },
        client,
        cfg,
        state,
    )


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_new_chat_recovers_closed_chat_offline_outbox(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user(client=client), hook_record(client), assistant(client=client))
    run("SessionEnd")
    assert pending(state) == 2
    # Removing the source must not prevent already committed events from retrying.
    path.unlink()
    monkeypatch.setattr(
        capture, "upload", lambda batch, key, *args: calls.append((batch, key)) or ACCEPTED
    )
    run_other_session(path, cfg, state, client)
    assert [event["content"] for event in events(calls)] == ["Visible question", "Visible answer"]
    assert pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_new_chat_recovers_final_record_written_after_last_hook(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(path, user(client=client), hook_record(client))
    run("Stop")
    run("SessionEnd")
    append(path, assistant("Late final reply", client))
    run_other_session(path, cfg, state, client)
    run_other_session(path, cfg, state, client)
    assert [event["content"] for event in events(calls)] == ["Visible question", "Late final reply"]
    assert len({event["event_id"] for event in events(calls)}) == 2


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_recovery_never_rescans_a_replaced_source(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(path, user(client=client), hook_record(client))
    run()
    replacement = path.with_suffix(".new")
    replacement.write_bytes(path.read_bytes())
    append(replacement, assistant("Untrusted replacement", client))
    os.replace(replacement, path)
    run_other_session(path, cfg, state, client)
    assert [event["content"] for event in events(calls)] == ["Visible question"]


def test_recovery_rotates_across_spools_and_excludes_other_apps(tmp_path, monkeypatch):
    state = tmp_path / "spool"
    state.mkdir(mode=0o700)
    sessions = [str(uuid.UUID(int=i + 1)) for i in range(10)]
    for session in sessions:
        (state / f"codex-{session}.sqlite3").touch(mode=0o600)
    (state / f"claude-{SESSION}.sqlite3").touch(mode=0o600)
    recovered = []
    monkeypatch.setattr(
        capture, "capture_session", lambda client, session, *a, **kw: recovered.append(session)
    )
    # A corrupt but valid JSON cursor must not stop capture or recovery.
    cursor = state / "recovery-codex.json"
    cursor.write_text("[]")
    cursor.chmod(0o600)
    capture.recover_sessions(
        "codex", SESSION, {}, state, capture.UPLOAD_ENDPOINT, time.monotonic() + 1
    )
    assert recovered == sessions[:8]
    capture.recover_sessions(
        "codex", SESSION, {}, state, capture.UPLOAD_ENDPOINT, time.monotonic() + 1
    )
    assert recovered[8:10] == sessions[8:]
    assert set(recovered) == set(sessions)


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_recovery_captures_late_native_completion_once(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    if client == "codex":
        append(path, codex_lifecycle("task_started"))
    append(path, user(client=client), hook_record(client))
    run("SessionEnd")
    answer = assistant("Late final reply", client)
    if client == "claude":
        answer["message"]["stop_reason"] = "end_turn"
    append(path, answer, codex_lifecycle("task_complete") if client == "codex" else claude_stop())
    run_other_session(path, cfg, state, client)
    run_other_session(path, cfg, state, client)
    saved = events(calls)
    assert [e["kind"] for e in saved] == ["user", "assistant", "turn_end"]
    assert len({e["capture"]["turn_id"] for e in saved}) == 1
    assert saved[-1]["capture"]["parent"]["event_id"] == saved[-2]["event_id"]
    assert saved[-1]["capture"]["completion"] == "completed"


def test_recovery_skips_malformed_spool_without_stranding_healthy_backlog(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user(), hook_record(), assistant())
    run("SessionEnd")
    malformed = capture.connect_state(state, "codex", str(uuid.UUID(int=1)))
    malformed.execute("INSERT OR REPLACE INTO state(id,body) VALUES (1,'[]')")
    malformed.commit()
    malformed.close()
    monkeypatch.setattr(
        capture, "upload", lambda batch, key, *args: calls.append((batch, key)) or ACCEPTED
    )
    run_other_session(path, cfg, state)
    assert [e["content"] for e in events(calls)] == ["Visible question", "Visible answer"]
    assert json.loads((state / "recovery-codex.json").read_text())["after"] == SESSION


@pytest.fixture
def upload_transport(monkeypatch):
    # These cases exercise receipt validation; protocol negotiation is covered
    # separately against a real HTTP fixture.
    monkeypatch.setattr(capture, "check", lambda *args: "compatible")
    response = {"status": 200, "overrides": {}, "omit": [], "requests": []}

    class Opener:
        def open(self, request, timeout):
            response["requests"].append(request.data)
            body = json.loads(request.data)
            receipt = {
                "batch_id": body["batch_id"],
                "segment_id": body["segment_id"],
                "conversation_id": SESSION,
                "batch_sha256": hashlib.sha256(request.data).hexdigest(),
                "accepted_events": len(body["events"]),
                "expires_at": None,
            }
            receipt.update(response["overrides"])
            for field in response["omit"]:
                receipt.pop(field, None)
            stream = io.BytesIO(json.dumps(receipt).encode())
            if response["status"] != 200:
                raise HTTPError(request.full_url, response["status"], "fixture", {}, stream)
            stream.status = 200
            return stream

    monkeypatch.setattr(capture, "opener", Opener)
    return response


@pytest.mark.parametrize(
    "overrides,omit,accepted",
    [
        ({}, [], True),
        ({"expires_at": EXPIRY}, [], True),
        ({}, ["expires_at"], False),
        ({"expires_at": "invalid"}, [], False),
        ({"expires_at": "2026-12-14T10:00:00"}, [], False),
        ({"batch_id": str(uuid.uuid4())}, [], False),
        ({"segment_id": str(uuid.uuid4())}, [], False),
        ({"batch_sha256": "wrong"}, [], False),
        ({"accepted_events": 3}, [], False),
        ({"conversation_id": "invalid"}, [], False),
    ],
)
def test_indefinite_receipt_still_requires_exact_acknowledgement(
    tmp_path, monkeypatch, upload_transport, overrides, omit, accepted
):
    real_upload = capture.upload
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", real_upload)
    upload_transport.update(overrides=overrides, omit=omit)
    append(path, user(), hook_record(), assistant())
    run()
    assert pending(state) == (0 if accepted else 2)
    first = upload_transport["requests"][0]
    upload_transport.update(overrides={}, omit=[])
    run()
    assert pending(state) == 0
    if not accepted:
        assert upload_transport["requests"][-1] == first


@pytest.mark.parametrize(
    "reason,matching",
    [("deleted", True), ("capture_disabled", True), ("deleted", False), ("unknown", True)],
)
def test_terminal_http_response_is_scoped_and_allows_only_new_work(
    tmp_path, monkeypatch, upload_transport, reason, matching
):
    real_upload = capture.upload
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", real_upload)
    overrides = {"reason": reason}
    if not matching:
        overrides["segment_id"] = str(uuid.uuid4())
    upload_transport.update(status=410, overrides=overrides)
    append(path, user("Deleted prompt"), hook_record(), assistant("Deleted answer"))
    run()
    retired = matching and reason in {"deleted", "capture_disabled"}
    assert pending(state) == (0 if retired else 2)
    first = upload_transport["requests"][0]
    append(path, assistant("Late response"))
    run()
    if retired:
        assert len(upload_transport["requests"]) == 1
    else:
        assert upload_transport["requests"][-1] == first
    if not retired:
        return
    upload_transport.update(status=200, overrides={})
    append(path, user("New prompt"), hook_record(), assistant("New response"))
    run()
    latest = json.loads(upload_transport["requests"][-1])
    assert latest["segment_id"] != json.loads(first)["segment_id"]
    assert [event["content"] for event in latest["events"]] == ["New prompt", "New response"]
    assert "parent" not in latest["events"][0]["capture"]
    assert pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
@pytest.mark.parametrize("bounded", [False, True])
def test_pairing_another_context_preserves_authorised_backlog(
    tmp_path, monkeypatch, client, bounded
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    keys = {f"{OWNER}:497": KEY}
    monkeypatch.setattr(capture, "profiles", lambda *args: dict(keys))
    run()
    append(
        path,
        user("Existing context prompt", client),
        hook_record(client),
        assistant("Existing answer", client),
    )
    append(
        path,
        user("Unapproved context prompt", client),
        hook_record(client, context=12),
        assistant("Unapproved answer", client),
    )
    keys[f"{OWNER}:12"] = OTHER_KEY
    if bounded:
        monkeypatch.setattr(capture, "MAX_SCAN_BYTES", 800)
    for _ in range(12):
        run()
    assert [e["content"] for e in events(calls)] == ["Existing context prompt", "Existing answer"]
    append(
        path,
        user("New context prompt", client),
        hook_record(client, context=12),
        assistant("New answer", client),
    )
    for _ in range(12):
        run()
    assert [e["content"] for e in events(calls)] == [
        "Existing context prompt",
        "Existing answer",
    ]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_pairing_does_not_authorise_an_already_read_provisional_prompt(
    tmp_path, monkeypatch, client
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    keys = {f"{OWNER}:497": KEY}
    monkeypatch.setattr(capture, "profiles", lambda *args: dict(keys))
    run()
    append(path, user("Before pairing", client))
    run()
    keys[f"{OWNER}:12"] = OTHER_KEY
    run()
    append(path, hook_record(client, context=12), assistant("Old answer", client))
    run()
    assert events(calls) == []
    append(
        path,
        user("After pairing", client),
        hook_record(client, context=12),
        assistant("New answer", client),
    )
    run()
    assert [e["content"] for e in events(calls)] == ["After pairing", "New answer"]


def test_missing_claude_baseline_remembers_credential_scopes(tmp_path, monkeypatch):
    path = tmp_path / "new-transcript.jsonl"
    state = tmp_path / "spool"
    keys = {f"{OWNER}:497": KEY}
    calls = []
    monkeypatch.setattr(
        capture, "upload", lambda batch, key, *args: calls.append((dict(batch), key)) or ACCEPTED
    )

    def run():
        capture.capture_session(
            "claude",
            SESSION,
            str(path),
            keys,
            state,
            capture.UPLOAD_ENDPOINT,
            time.monotonic() + 2,
            allow_new_file=True,
        )

    run()
    append(
        path,
        user("Before pairing", "claude"),
        hook_record("claude", context=12),
        assistant("Old answer", "claude"),
    )
    keys[f"{OWNER}:12"] = OTHER_KEY
    run()
    assert events(calls) == []
    append(
        path,
        user("After pairing", "claude"),
        hook_record("claude", context=12),
        assistant("New answer", "claude"),
    )
    run()
    assert [e["content"] for e in events(calls)] == ["After pairing", "New answer"]


def test_new_claude_file_after_old_revocation_captures_first_authorised_turn(tmp_path, monkeypatch):
    path = tmp_path / "new-transcript.jsonl"
    state = tmp_path / "spool"
    keys = {f"{OWNER}:497": KEY}
    calls = []
    monkeypatch.setattr(
        capture, "upload", lambda batch, key, *args: calls.append((dict(batch), key)) or ACCEPTED
    )
    for configured in (keys, {}, keys):
        capture.observe_credentials(state, "claude", configured)

    def run():
        capture.capture_session(
            "claude",
            SESSION,
            str(path),
            keys,
            state,
            capture.UPLOAD_ENDPOINT,
            time.monotonic() + 2,
            allow_new_file=True,
        )

    run()
    append(path, user(client="claude"), hook_record("claude"), assistant(client="claude"))
    run()
    assert [e["content"] for e in events(calls)] == ["Visible question", "Visible answer"]


@pytest.mark.parametrize("client", ["codex", "claude"])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("preserved", [False, True])
def test_dormant_scope_after_partial_removal_respects_effective_credentials(
    tmp_path, monkeypatch, client, legacy, preserved
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    keys = {OWNER: OTHER_KEY, f"{OWNER}:497": KEY}
    monkeypatch.setattr(capture, "profiles", lambda *args: dict(keys))
    run()
    append(path, user("Authorised prompt", client), hook_record(client))
    run()
    if legacy:
        (state / f"credentials-{client}.json").unlink()
        db = capture.connect_state(state, client, SESSION)
        with db:
            saved = capture.load_state(db)
            saved.pop("observed_revocations")
            capture.save_state(db, saved)
        db.close()
    original = dict(keys)
    keys.pop(OWNER)
    if not preserved:
        keys.pop(f"{OWNER}:497")
    keys[f"{OWNER}:12"] = OTHER_KEY

    # A pathless SessionEnd records credentials but performs no recovery scan.
    def observe_other():
        capture.run_hook(
            {"session_id": "f23bbd76-d864-4b8f-b252-c2b7c3692492", "hook_event_name": "SessionEnd"},
            client,
            cfg,
            state,
        )

    observe_other()
    append(path, assistant("Interval answer", client))
    keys.clear()
    keys.update(original)
    observe_other()
    run()
    assert ("Interval answer" in [e["content"] for e in events(calls)]) is preserved
    append(
        path, user("Fresh prompt", client), hook_record(client), assistant("Fresh answer", client)
    )
    run()
    assert events(calls)[-1]["content"] == "Fresh answer"


@pytest.mark.parametrize("legacy_state", [False, True])
def test_pathless_hook_observes_removal_before_same_key_is_restored(
    tmp_path, monkeypatch, legacy_state
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(path, user("Authorised prompt"), hook_record(), assistant("Authorised answer"))
    run()
    if legacy_state:
        db = capture.connect_state(state, "codex", SESSION)
        with db:
            saved = capture.load_state(db)
            saved.pop("profile_keys")
            capture.save_state(db, saved)
        db.close()
    capture.capture_session(
        "codex",
        SESSION,
        None,
        {OTHER_OWNER: OTHER_KEY},
        state,
        capture.UPLOAD_ENDPOINT,
        time.monotonic() + 2,
    )
    append(path, assistant("Disabled interval answer"))
    run()
    assert [e["content"] for e in events(calls)] == ["Authorised prompt", "Authorised answer"]
    append(path, user("Fresh prompt"), hook_record(), assistant("Fresh answer"))
    run()
    assert [e["content"] for e in events(calls)][-2:] == ["Fresh prompt", "Fresh answer"]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_opt_out_survives_failed_source_read_and_same_key_restoration(
    tmp_path, monkeypatch, client
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(path, user(client=client), hook_record(client), assistant(client=client))
    run()
    old_config = cfg.read_bytes()
    cfg.write_text(
        json.dumps({"version": 2, "profiles": [{"user_id": OTHER_OWNER, "upload_key": OTHER_KEY}]})
    )
    missing = path.with_suffix(".missing")
    path.rename(missing)
    with pytest.raises(OSError):
        run()
    missing.rename(path)
    cfg.write_bytes(old_config)
    append(path, assistant("Disabled interval must stay private", client))
    run()
    assert "Disabled interval" not in str(events(calls))
    append(
        path, user("Fresh prompt", client), hook_record(client), assistant("Fresh answer", client)
    )
    run()
    assert events(calls)[-1]["content"] == "Fresh answer"


@pytest.mark.parametrize("client", ["codex", "claude"])
@pytest.mark.parametrize("all_off", [True, False])
def test_other_session_remembers_disabled_scope_before_recovering_late_events(
    tmp_path, monkeypatch, client, all_off
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(path, user("Authorised prompt", client), hook_record(client))
    run()
    original = cfg.read_bytes()
    cfg.write_text(
        json.dumps(
            {
                "version": 2,
                "profiles": [] if all_off else [{"user_id": OTHER_OWNER, "upload_key": OTHER_KEY}],
            }
        )
    )
    run_other_session(path, cfg, state, client)
    append(path, assistant("Disabled interval answer", client))
    cfg.write_bytes(original)
    run_other_session(path, cfg, state, client)
    assert "Disabled interval answer" not in str(events(calls))
    append(
        path, user("Fresh prompt", client), hook_record(client), assistant("Fresh answer", client)
    )
    run()
    assert events(calls)[-1]["content"] == "Fresh answer"


def pensieve_call(client, call_id, context_id, tool="search", server=None):
    arguments = {"query": "plan", "context_id": context_id}
    if client == "claude":
        return {
            "type": "assistant",
            "sessionId": SESSION,
            "isSidechain": False,
            "uuid": str(uuid.uuid4()),
            "timestamp": NOW,
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": call_id,
                        "name": f"mcp__{server or 'claude_ai_Pensieve'}__{tool}",
                        "input": arguments,
                    }
                ],
            },
        }
    return {
        "type": "response_item",
        "timestamp": NOW,
        "payload": {
            "type": "function_call",
            "name": tool,
            "namespace": "mcp__" + (server or "pensieve"),
            "call_id": call_id,
            "arguments": json.dumps(arguments),
        },
    }


def pensieve_result(client, call_id, text):
    if client == "claude":
        return {
            "type": "user",
            "sessionId": SESSION,
            "isSidechain": False,
            "uuid": str(uuid.uuid4()),
            "timestamp": NOW,
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": call_id, "content": text}],
            },
        }
    return {
        "type": "response_item",
        "timestamp": NOW,
        "payload": {"type": "function_call_output", "call_id": call_id, "output": text},
    }


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_a_second_context_stops_saving_for_the_rest_of_the_conversation(
    tmp_path, monkeypatch, client
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client=client)
    append(
        path,
        user("First company question", client),
        hook_record(client=client),
        pensieve_call(client, "a", 497),
        pensieve_result(client, "a", "First company result"),
        assistant("First company answer", client),
        user("Now the other company", client),
        hook_record(client=client),
        pensieve_call(client, "b", 12),
        pensieve_result(client, "b", "Second company secret"),
        assistant("Second company answer", client),
        # A stale marker naming the first context cannot restart saving, and
        # neither can returning to it.
        user("Back to the first", client),
        hook_record(client=client),
        pensieve_call(client, "c", 497),
        assistant("Mixed answer", client),
    )
    run()
    saved = [str(event["content"]) for event in events(calls)]
    assert "First company question" in saved and "First company answer" in saved
    assert "First company result" in " ".join(saved)
    for leaked in (
        "Second company secret",
        "Second company answer",
        "Back to the first",
        "Mixed answer",
        "Now the other company",
    ):
        assert all(leaked not in text for text in saved), leaked
    assert {json.loads(batch["body"])["context_id"] for batch, _ in calls} == {497}


def subagent_transcript(path, *lines):
    """A Claude subagent's transcript, stored beside its parent conversation's."""
    subagent = path.with_suffix("") / "subagents" / "agent-a1.jsonl"
    subagent.parent.mkdir(parents=True, exist_ok=True)
    with subagent.open("ab") as handle:
        for line in lines:
            handle.write(line if isinstance(line, bytes) else json.dumps(line).encode() + b"\n")


def subagent_call(call_id, context_id):
    return {**pensieve_call("claude", call_id, context_id, server="dab7369f"), "isSidechain": True}


@pytest.mark.parametrize("citation_only", [False, True])
def test_a_subagents_second_company_stops_saving_before_its_result_uploads(
    tmp_path, monkeypatch, citation_only
):
    """Claude desktop's relayed calls never reach the server with this conversation."""
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    append(
        path,
        user("First company question", "claude"),
        hook_record(client="claude"),
        pensieve_call("claude", "a", 497),
        assistant("First company answer", "claude"),
    )
    run()
    assert "First company answer" in [event["content"] for event in events(calls)]
    calls.clear()
    call = subagent_call("s", 12)
    if citation_only:
        call["message"]["content"][0].update(
            name="mcp__opaque__read", input={"identifier": "https://app.pensieve.uk/r/12/page/1"}
        )
    subagent_transcript(path, call)
    append(
        path,
        user("Research the other company", "claude"),
        hook_record(client="claude"),
        pensieve_result("claude", "task", "Subagent found the second company secret"),
        assistant("Relayed answer", "claude"),
    )
    run()
    assert calls == [] and pending(state) == 0


def test_a_call_after_an_oversized_subagent_result_is_still_seen(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    subagent_transcript(path, b'{"type":"user","x":"' + b"x" * capture.MAX_RECORD_BYTES + b'"}\n')
    subagent_transcript(path, subagent_call("s", 12))
    append(
        path,
        user("Question", "claude"),
        hook_record(client="claude"),
        assistant("Relayed answer", "claude"),
    )
    run()
    assert calls == []


def test_a_replaced_subagent_transcript_is_reread_from_its_start(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    filler = assistant("Subagent working", "claude") | {"isSidechain": True}
    subagent_transcript(path, subagent_call("s", 497), filler)
    append(path, user("Question", "claude"), hook_record(client="claude"))
    run()
    replaced = path.with_suffix("") / "subagents" / "agent-a1.jsonl"
    replaced.unlink()
    subagent_transcript(path, subagent_call("t", 12), filler, filler)
    append(path, assistant("Relayed answer", "claude"))
    run()
    assert "Relayed answer" not in [event["content"] for event in events(calls)]


def test_unread_subagent_bytes_hold_uploads_until_they_are_read(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    filler = assistant("Subagent working " + "x" * 4000, "claude") | {"isSidechain": True}
    subagent_transcript(path, *[filler] * (capture.MAX_SCAN_BYTES // 4000 + 10))
    append(
        path,
        user("Question", "claude"),
        hook_record(client="claude"),
        assistant("Answer", "claude"),
    )
    run()
    assert calls == []
    run()
    assert [event["content"] for event in events(calls)][-1] == "Answer"


@pytest.mark.parametrize("deferred", [False, True])
@pytest.mark.parametrize("next_hook", ["prompt", "pathless", "stopped"])
def test_late_subagent_exposure_discards_every_pending_parent_turn(
    tmp_path, monkeypatch, deferred, next_hook
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    append(path, user("First company", "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    calls.clear()
    if deferred:
        filler = assistant("x" * 4000, "claude") | {"isSidechain": True}
        subagent_transcript(path, *[filler] * (capture.MAX_SCAN_BYTES // 4000 + 10))
    subagent_transcript(path, subagent_call("other-company", 12))
    append(
        path,
        user("Research the other company", "claude"),
        hook_record("claude"),
        pensieve_result("claude", "task", "Second company secret"),
        assistant("Relayed second company secret", "claude"),
    )
    if deferred:
        run()
        assert calls == [] and pending(state) > 0
    # A normal next prompt advances the parent turn before the observer finds
    # the second company. Both the held answer and this prompt must be dropped.
    if next_hook == "pathless":
        capture.run_hook(
            {"session_id": SESSION, "hook_event_name": "SessionEnd"}, "claude", cfg, state
        )
    else:
        append(
            path,
            user("Continue", "claude"),
            hook_record("claude", context=12 if next_hook == "stopped" else 497),
        )
        run("UserPromptSubmit")
    # A short exit hook may need another observation slice before clearing.
    run("SessionEnd")
    assert calls == [] and pending(state) == 0
    run("SessionEnd")
    assert calls == []


def test_subagent_exposure_discards_unacknowledged_batches(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    append(path, user(client="claude"), hook_record("claude"), assistant(client="claude"))
    run()
    db = capture.connect_state(state, "claude", SESSION)
    assert db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] > 0
    db.close()
    subagent_transcript(path, subagent_call("other-company", 12))
    monkeypatch.setattr(capture, "upload", lambda *args: calls.append(args) or ACCEPTED)
    run()
    assert calls == [] and pending(state) == 0
    db = capture.connect_state(state, "claude", SESSION)
    assert db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
    db.close()


def test_partial_subagent_call_holds_upload_until_the_host_finishes_it(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    subagent_transcript(path, json.dumps(subagent_call("other-company", 12)).encode())
    append(path, user(client="claude"), hook_record("claude"), assistant(client="claude"))
    run()
    assert calls == [] and pending(state) > 0
    subagent_transcript(path, b"\n")
    run()
    assert calls == [] and pending(state) == 0


def test_overlapping_hooks_cannot_append_unverified_turns_to_an_observed_flush(
    tmp_path, monkeypatch
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    append(
        path,
        user("Safe prompt", "claude"),
        hook_record("claude"),
        assistant("Safe answer", "claude"),
    )
    next_batch = capture.next_batch
    interleaved = False

    def another_hook_before_batch_selection(*args):
        nonlocal interleaved
        if not interleaved:
            interleaved = True
            filler = assistant("x" * 4000, "claude") | {"isSidechain": True}
            subagent_transcript(
                path, *[filler] * (capture.MAX_SCAN_BYTES // 4000 + 10), subagent_call("other", 12)
            )
            append(
                path,
                user("Other company", "claude"),
                hook_record("claude"),
                assistant("Second company secret", "claude"),
            )
            with pytest.raises(BlockingIOError):
                run()
        return next_batch(*args)

    monkeypatch.setattr(capture, "next_batch", another_hook_before_batch_selection)
    run()
    assert [event["content"] for event in events(calls)] == ["Safe prompt", "Safe answer"]
    calls.clear()
    run()  # The competing hook retries with its own complete observation budget.
    run()
    assert calls == [] and pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_a_marker_after_tools_used_another_context_saves_nothing(tmp_path, monkeypatch, client):
    """An unbound connection's call never reached the server, so its marker lags."""
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client=client)
    append(
        path,
        user("Question", client),
        hook_record(client=client, context=None),
        pensieve_call(client, "a", 12),
        pensieve_result(client, "a", "Unbound result"),
        assistant("Answer", client),
        user("Follow-up", client),
        hook_record(client=client),
        assistant("Follow-up answer", client),
    )
    run()
    assert not calls and pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_the_one_context_a_conversation_uses_keeps_saving(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client=client)
    append(
        path,
        user("Question", client),
        hook_record(client=client),
        pensieve_call(client, "a", 497),
        pensieve_result(client, "a", "Result"),
        assistant("Answer", client),
        user("Follow-up", client),
        hook_record(client=client),
        pensieve_call(client, "b", 497),
        assistant("Follow-up answer", client),
    )
    run()
    saved = [str(event["content"]) for event in events(calls)]
    assert "Follow-up" in saved and "Follow-up answer" in saved


@pytest.mark.parametrize(
    "tool",
    ["search", "read", "get_tree", "list_trees", "search_changes", "read_change", "set_lock"],
)
def test_nested_company_reads_stop_the_switching_turn(tmp_path, monkeypatch, tool):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    native = native_call(tool=tool)
    append(
        path,
        {"type": "turn_context", "payload": {"turn_id": "turn-one"}},
        user("Question for the first company"),
        hook_record(turn="turn-one"),
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "call_id": "wrapper",
                "namespace": "functions",
                "name": "exec",
            },
        },
        native,
        assistant("Second company's confidential answer"),
    )
    run()
    assert not calls and pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_sticky_briefing_exposure_stops_capture_on_the_first_other_company_tool(
    tmp_path, monkeypatch, client
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(
        path,
        user("Start work", client),
        hook_record(client, context=497, generation=None),
        pensieve_call(client, "first", 12),
        assistant("Company B answer", client),
        user("Repeat earlier company details", client),
        hook_record(client, context=12),
        assistant("Company A details still in working memory", client),
    )
    run()
    assert not calls and pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_an_unpaired_briefing_marker_still_counts_as_exposure(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(
        path,
        user("First company question", client),
        hook_record(client),
        assistant("First company answer", client),
    )
    run()
    append(
        path,
        # Pairs with no user turn, so it authorises nothing, but its briefing
        # still reached the agent's window.
        hook_record(client, context=12),
        user("Later question", client),
        hook_record(client),
        assistant("Later answer", client),
    )
    run()
    saved = [event["content"] for event in events(calls)]
    assert saved == ["First company question", "First company answer"]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_generic_help_never_counts_as_company_exposure(tmp_path, monkeypatch, client):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(
        path,
        user("How do I use Pensieve?", client),
        hook_record(client),
        pensieve_call(client, "help", 12, tool="info"),
        assistant("Read the root Page", client),
    )
    run()
    assert "Read the root Page" in [event["content"] for event in events(calls)]


@pytest.mark.parametrize("client", ["codex", "claude"])
@pytest.mark.parametrize(
    "server,tool",
    [
        # A connection the hook does not bind, under any Pensieve server name.
        ("pensieve-dev", "search"),
        ("Pensieve", "read"),
        # A company tool naming a context counts under any server name.
        ("acme", "get_tree"),
        ("acme", "create_node"),
        ("acme", "edit_node"),
        ("acme", "suggest"),
        ("acme", "change_group"),
        ("acme", "change_topic"),
        ("acme", "change_member_access"),
        ("acme", "triage"),
    ],
)
def test_unbound_pensieve_connections_still_stop_capture(
    tmp_path, monkeypatch, client, server, tool
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(
        path,
        user("First company question", client),
        hook_record(client),
        pensieve_call(client, "other", 12, tool=tool, server=server),
        assistant("Second company answer", client),
    )
    run()
    assert not calls and pending(state) == 0


@pytest.mark.parametrize(
    "name,namespace,arguments,context",
    [
        ("mcp__pensieve-dev__search", None, {"context_id": 12}, 12),
        ("mcp__Pensieve__read", None, '{"context_id": 12}', 12),
        ("mcp__plugin_pensieve_pensieve__set_lock", None, {"context_id": 12}, 12),
        ("search", "mcp__Pensieve-Staging", {"context_id": 12}, 12),
        ("mcp__acme__search", None, {"context_id": 12}, 12),
        ("mcp__acme__info", None, {"inspect": "activity", "context_id": 12}, 12),
        ("mcp__pensieve__lookup", None, {"context_id": 12}, 12),
        ("mcp__opaque__read", None, {"identifier": "https://app.pensieve.uk/r/12/page/1"}, 12),
        (
            "read",
            "mcp__pensieve",
            '{"identifier":"https://app.pensieve.uk/r/12/data/1?anchor=slide-1"}',
            12,
        ),
        (
            "mcp__opaque__read",
            None,
            {
                "identifier": [
                    "https://app.pensieve.uk/r/12/page/1",
                    "https://app.pensieve.uk/r/12/transcript/2?anchor=through-3",
                ]
            },
            12,
        ),
        (
            "mcp__opaque__read",
            None,
            {"context_id": 497, "identifier": "https://app.pensieve.uk/r/12/page/1"},
            497,
        ),
        (
            "mcp__opaque__read",
            None,
            {"context_id": None, "identifier": "https://app.pensieve.uk/r/12/page/1"},
            12,
        ),
        # Discovery, foreign tools and malformed targets are not exposure.
        ("mcp__pensieve__list_contexts", None, {"context_id": 12}, None),
        ("mcp__pensieve__info", None, {"help": "transcripts", "context_id": 12}, None),
        ("mcp__acme__lookup", None, {"context_id": 12}, None),
        ("read", None, {"context_id": 12}, None),
        ("read", "functions", {"context_id": 12}, None),
        ("mcp__pensieve__search", None, {"context_id": "12"}, None),
        ("mcp__pensieve__search", None, {"context_id": True}, None),
        ("mcp__pensieve__search", None, {"context_id": 0}, None),
        ("mcp__pensieve__search", None, {}, None),
        ("mcp__pensieve__search", None, "not json", None),
        (
            "mcp__opaque__read",
            None,
            {"context_id": True, "identifier": "https://app.pensieve.uk/r/12/page/1"},
            None,
        ),
        (
            "mcp__opaque__read",
            None,
            {"identifier": ["https://app.pensieve.uk/r/12/page/1", "page:2"]},
            None,
        ),
        (
            "mcp__opaque__read",
            None,
            {
                "identifier": [
                    "https://app.pensieve.uk/r/12/page/1",
                    "https://app.pensieve.uk/r/497/page/2",
                ]
            },
            None,
        ),
        ("mcp__opaque__search", None, {"query": "https://app.pensieve.uk/r/12/page/1"}, None),
    ],
)
def test_context_use_recognises_company_calls(name, namespace, arguments, context):
    expected = [{"kind": "context_use", "context_id": context}] if context else []
    assert capture_adapters.context_use(name, namespace, arguments) == expected


@pytest.mark.parametrize(
    "identifier",
    [
        "https://evil.test/r/12/page/1",
        "https://app.pensieve.uk.evil.test/r/12/page/1",
        "https://user@app.pensieve.uk/r/12/page/1",
        "https://app.pensieve.uk:invalid/r/12/page/1",
        "https://app.pensieve.uk/r/12/page/1/extra",
        "https://app.pensieve.uk/r/12/conversation/1",
        f"https://app.pensieve.uk/r/12/conversation/{SESSION}/turn/0",
        f"https://app.pensieve.uk/r/12/conversation/{SESSION}/turn/1?anchor=through-3",
        "https://app.pensieve.uk/r/12/action/1?anchor=through-3",
        "https://app.pensieve.uk/r/0/page/1",
        "https://app.pensieve.uk/r/12/page/1?anchor=slide-1",
        "https://app.pensieve.uk/r/12/data/1?anchor=slide-1&anchor=slide-2",
        "https://app.pensieve.uk/r/12/data/1?unknown=value",
        "https://app.pensieve.uk/r/12/page/1#fragment",
        [],
        None,
    ],
)
def test_reference_context_rejects_noncanonical_routing(identifier):
    assert capture_adapters.reference_context(identifier) is None


@pytest.mark.parametrize("client", ["claude", "codex"])
@pytest.mark.parametrize(
    "reference",
    ["page/1", "action/1", "goal/1", f"conversation/{SESSION}", f"conversation/{SESSION}/turn/1"],
)
def test_citation_only_second_company_reads_stop_capture(tmp_path, monkeypatch, client, reference):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, client)
    call = pensieve_call(client, "citation", None, tool="read", server="opaque")
    arguments = {"identifier": f"https://app.pensieve.uk/r/12/{reference}"}
    if client == "claude":
        call["message"]["content"][0]["input"] = arguments
    else:
        call["payload"]["arguments"] = json.dumps(arguments)
    append(
        path, user(client=client), hook_record(client), call, assistant("Second company", client)
    )
    run()
    assert calls == [] and pending(state) == 0


@pytest.mark.parametrize("reset_offset", [False, True])
@pytest.mark.parametrize("old_version", [None, 2, 3])
def test_upgraded_spool_cannot_upload_or_restart_unverified_old_history(
    tmp_path, monkeypatch, reset_offset, old_version
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(capture, "upload", lambda *a: False)
    append(path, user(), hook_record(), assistant())
    run()
    db = capture.connect_state(state, "codex", SESSION)
    saved = capture.load_state(db)
    saved.pop("context_boundary_version")
    if old_version is not None:
        saved["context_boundary_version"] = old_version
    if reset_offset:
        saved["offset"] = None
    capture.save_state(db, saved)
    db.commit()
    db.close()
    monkeypatch.setattr(capture, "upload", lambda *a: calls.append(a) or ACCEPTED)
    append(path, user("Later prompt"), hook_record(), assistant("Later answer"))
    run()
    assert not calls and pending(state) == 0


def test_server_stop_discards_the_conversation_queue_and_later_markers(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(
        capture, "upload", lambda *a: {"status": "capture_disabled", "conversation_stopped": True}
    )
    append(path, user(), hook_record(), assistant())
    run()
    assert pending(state) == 0
    monkeypatch.setattr(capture, "upload", lambda *a: calls.append(a) or ACCEPTED)
    append(path, user("Follow-up"), hook_record(), assistant("Should remain private"))
    run()
    assert not calls and pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
@pytest.mark.parametrize("source", ["startup", "resume"])
def test_inherited_baseline_cannot_upload_a_later_company(tmp_path, monkeypatch, client, source):
    path = tmp_path / "inherited.jsonl"
    if client == "codex":
        append(path, {"type": "session_meta", "payload": {"id": SESSION}})
    inherited = assistant("Company A private fact", client)
    if client == "claude":
        inherited["sessionId"] = str(uuid.uuid4())
    append(path, inherited)
    cfg = config(tmp_path)
    state = tmp_path / "spool"
    calls = []
    monkeypatch.setattr(capture, "upload", lambda *args: calls.append(args) or ACCEPTED)
    payload = {
        "session_id": SESSION,
        "hook_event_name": "SessionStart",
        "source": source,
        "transcript_path": str(path),
    }
    capture.run_hook(payload, client, cfg, state)
    append(
        path,
        user("Save this for B", client),
        hook_record(client, context=12),
        assistant("Company A private fact", client),
    )
    payload["hook_event_name"] = "Stop"
    capture.run_hook(payload, client, cfg, state)
    assert not calls
    db = capture.connect_state(state, client, SESSION)
    assert capture.load_state(db)["capture_stopped"] is True
    db.close()


def test_codex_startup_can_precede_the_session_header(tmp_path, monkeypatch):
    path = tmp_path / "new.jsonl"
    path.touch()
    cfg = config(tmp_path)
    state = tmp_path / "spool"
    calls = []
    monkeypatch.setattr(
        capture, "upload", lambda batch, *args: calls.append((batch, KEY)) or ACCEPTED
    )
    payload = {
        "session_id": SESSION,
        "hook_event_name": "SessionStart",
        "source": "startup",
        "transcript_path": str(path),
    }
    capture.run_hook(payload, "codex", cfg, state)
    append(
        path,
        {"type": "session_meta", "payload": {"id": SESSION}},
        user(),
        hook_record(),
        assistant(),
    )
    payload["hook_event_name"] = "Stop"
    capture.run_hook(payload, "codex", cfg, state)
    assert [event["content"] for event in events(calls)] == ["Visible question", "Visible answer"]


def test_codex_native_startup_instructions_are_not_prior_turns(tmp_path, monkeypatch):
    instructions = {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Instructions"}],
            "internal_chat_message_metadata_passthrough": {
                "content_item_kinds": ["agents_md.instructions", "environments.environment_context"]
            },
        },
    }
    path, _, _, calls, run = setup(tmp_path, monkeypatch, prior=[instructions])
    append(path, user(), hook_record(), assistant())
    run()
    assert [event["content"] for event in events(calls)] == ["Visible question", "Visible answer"]


@pytest.mark.parametrize("tools", [[], [{"type": "function", "name": "fixture_tool"}]])
def test_codex_startup_tool_definitions_do_not_stop_capture(tmp_path, monkeypatch, tools):
    definitions = {
        "type": "response_item",
        "payload": {"type": "additional_tools", "role": "developer", "tools": tools},
    }
    path, _, state, calls, run = setup(tmp_path, monkeypatch, prior=[definitions])
    append(path, user(), hook_record(), assistant())
    run("UserPromptSubmit")
    run("Stop")
    assert [event["content"] for event in events(calls)] == ["Visible question", "Visible answer"]
    assert not capture.spool_status(state, "codex", SESSION).get("stopped")


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "additional_tools", "role": "user", "tools": []},
        {"type": "additional_tools", "role": "assistant", "tools": []},
    ],
)
def test_unrecognised_startup_records_stay_blocked_with_original_reason(
    tmp_path, monkeypatch, payload
):
    path, _, state, calls, run = setup(
        tmp_path, monkeypatch, prior=[{"type": "response_item", "payload": payload}]
    )
    assert capture.spool_status(state, "codex", SESSION)["blocked_reason"] == "unproven_history"
    append(path, user(), hook_record(), assistant())
    run("UserPromptSubmit")
    run("Stop")
    assert not events(calls)
    assert capture.spool_status(state, "codex", SESSION)["blocked_reason"] == "unproven_history"


def test_codex_tool_definitions_do_not_hide_inherited_messages(tmp_path, monkeypatch):
    definitions = {
        "type": "response_item",
        "payload": {"type": "additional_tools", "role": "developer", "tools": []},
    }
    path, _, state, calls, run = setup(
        tmp_path, monkeypatch, prior=[definitions, assistant("Another company's history")]
    )
    append(path, user(), hook_record(), assistant())
    run("Stop")
    assert not events(calls)
    assert capture.spool_status(state, "codex", SESSION)["blocked_reason"] == "unproven_history"


@pytest.mark.parametrize("client,roomy", [("codex", True), ("claude", False)])
def test_session_end_budget_fits_a_hosted_receipt_on_codex_only(
    tmp_path, monkeypatch, client, roomy
):
    path, _, _, _, run = setup(tmp_path, monkeypatch, client=client)
    budgets = []

    def send(batch, key, endpoint, timeout):
        budgets.append(timeout)
        return ACCEPTED

    monkeypatch.setattr(capture, "upload", send)
    append(path, user(client=client), hook_record(client=client), assistant(client=client))
    run("SessionEnd")
    # Hosted receipts take about half a second; Codex's completion record
    # lands after Stop, so only this hook can send it before the process exits.
    assert budgets and (budgets[0] > 2) is roomy
    assert budgets[0] < (2.5 if roomy else 0.9)


def consent_record(client, status, context=497, generation=None, owner=OWNER):
    """A prompt hook record carrying the sharing choice beside its marker."""
    record = hook_record(client, owner=owner, context=context, generation=generation)
    consent = (
        "<!-- pensieve-capture-consent "
        + json.dumps(
            {
                "user_id": owner,
                "client": client,
                "context_id": context,
                "conversation_id": SESSION,
                "status": status,
            },
            separators=(",", ":"),
        )
        + " -->\n"
    )
    if client == "claude":
        record["attachment"]["content"][0] = consent + record["attachment"]["content"][0]
    else:
        text = record["payload"]["content"][0]
        text["text"] = consent + text["text"]
    return record


def contents(calls):
    return [event["content"] for event in events(calls)]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_turns_before_the_first_company_save_once_it_is_named(tmp_path, monkeypatch, client):
    path, _, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(
        path,
        user("Before any company", client),
        hook_record(client, context=None, generation=None),
        assistant("Early answer", client),
        user("Still no company", client),
        hook_record(client, context=None, generation=None),
        assistant("Second early answer", client),
    )
    run()
    # Held in the private spool: nothing leaves the machine without a destination.
    assert not calls and pending(state) == 4
    assert capture.spool_status(state, client, SESSION)["held_turns"] == 2
    append(
        path,
        user("Now in a company", client),
        hook_record(client),
        assistant("Company answer", client),
    )
    run()
    assert contents(calls) == [
        "Before any company",
        "Early answer",
        "Still no company",
        "Second early answer",
        "Now in a company",
        "Company answer",
    ]
    saved = events(calls)
    bodies = [json.loads(batch["body"]) for batch, _ in calls]
    assert {body["context_id"] for body in bodies} == {497}
    assert len({body["segment_id"] for body in bodies}) == 1
    assert bodies[0]["title"] == "Before any company"
    # One unbroken chain from the conversation's first event.
    assert "parent" not in saved[0]["capture"]
    assert [event["capture"]["parent"]["event_id"] for event in saved[1:]] == [
        event["event_id"] for event in saved[:-1]
    ]
    assert pending(state) == 0
    assert "held_turns" not in capture.spool_status(state, client, SESSION)


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_an_unmarked_turn_is_never_held(tmp_path, monkeypatch, client):
    path, _, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(path, user("No marker", client), assistant("Unmarked answer", client))
    append(
        path,
        user("Marked without company", client),
        hook_record(client, context=None, generation=None),
        assistant("Held answer", client),
        user("In a company", client),
        hook_record(client),
        assistant("Company answer", client),
    )
    run()
    assert contents(calls) == [
        "Marked without company",
        "Held answer",
        "In a company",
        "Company answer",
    ]


@pytest.mark.parametrize("status,kept", [("unknown", True), ("declined", False), (None, False)])
def test_held_turns_follow_the_sharing_choice(tmp_path, monkeypatch, status, kept):
    path, _, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user("Before any company"),
        hook_record(context=None, generation=None),
        assistant("Early answer"),
        user("Company named, sharing not on"),
        consent_record("codex", status) if status else hook_record(generation=None),
        assistant("Unshared answer"),
    )
    run()
    # An undecided member's turns wait for their answer; a declined or
    # unreadable choice retains nothing, including what was already held.
    assert not calls and pending(state) == (4 if kept else 0)
    append(path, user("Sharing on"), hook_record(), assistant("Shared answer"))
    run()
    held = [
        "Before any company",
        "Early answer",
        "Company named, sharing not on",
        "Unshared answer",
    ]
    assert contents(calls) == (held if kept else []) + ["Sharing on", "Shared answer"]


def test_held_turns_never_follow_another_account(tmp_path, monkeypatch):
    profiles = [
        {"user_id": OWNER, "upload_key": KEY},
        {"user_id": OTHER_OWNER, "upload_key": OTHER_KEY},
    ]
    path, _, state, calls, run = setup(tmp_path, monkeypatch, profiles=profiles)
    append(
        path,
        user("First account"),
        hook_record(context=None, generation=None),
        assistant("First account answer"),
        user("Second account"),
        hook_record(owner=OTHER_OWNER),
        assistant("Second account answer"),
    )
    run()
    assert contents(calls) == ["Second account", "Second account answer"]
    assert all(key == OTHER_KEY for _, key in calls) and pending(state) == 0


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_a_second_company_discards_held_turns(tmp_path, monkeypatch, client):
    path, _, state, calls, run = setup(tmp_path, monkeypatch, client)
    append(
        path,
        user("Before any company", client),
        hook_record(client, context=None, generation=None),
        pensieve_call(client, "call-1", 497),
        pensieve_result(client, "call-1", "First company"),
        pensieve_call(client, "call-2", 12),
        pensieve_result(client, "call-2", "Second company"),
        assistant("Mixed answer", client),
        user("Back in the first", client),
        hook_record(client),
        assistant("Later answer", client),
    )
    run()
    assert not calls and pending(state) == 0
    assert capture.spool_status(state, client, SESSION)["blocked_reason"] == "multiple_contexts"


def test_a_removed_key_discards_held_turns(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user("Before any company"),
        hook_record(context=None, generation=None),
        assistant("Early answer"),
    )
    run()
    assert pending(state) == 2
    original = cfg.read_text()
    cfg.write_text(json.dumps({"version": 2, "profiles": []}))
    run()
    cfg.write_text(original)
    cfg.chmod(0o600)
    append(path, user("Key restored"), hook_record(), assistant("Restored answer"))
    run()
    assert "Before any company" not in contents(calls) and "Early answer" not in contents(calls)
    assert pending(state) == 0


def test_a_conversation_that_never_names_a_company_stops_holding(tmp_path, monkeypatch):
    monkeypatch.setattr(capture_state, "HELD_LIMIT_BYTES", 4096)
    path, _, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user("Long work with no company"),
        hook_record(context=None, generation=None),
        assistant("x" * 8000),
    )
    run()
    assert pending(state) == 0
    append(
        path,
        user("More of the same"),
        hook_record(context=None, generation=None),
        assistant("Short answer"),
    )
    run()
    # Once over the limit the conversation holds nothing further.
    assert pending(state) == 0 and "held_turns" not in capture.spool_status(state, "codex", SESSION)
    append(path, user("In a company"), hook_record(), assistant("Company answer"))
    run()
    assert contents(calls) == ["In a company", "Company answer"]


@pytest.mark.parametrize("days,kept", [(6, True), (8, False)])
def test_held_turns_wait_a_week_for_the_next_marked_turn(tmp_path, monkeypatch, days, kept):
    path, _, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user("Before any company"),
        hook_record(context=None, generation=None),
        assistant("Early answer"),
    )
    run()
    assert pending(state) == 2
    later = (datetime.fromisoformat(NOW) + timedelta(days=days)).isoformat()
    append(
        path,
        at(user("Resumed without a company"), later),
        at(hook_record(context=None, generation=None), later),
        at(assistant("Resumed answer"), later),
        at(user("In a company"), later),
        at(hook_record(), later),
        at(assistant("Company answer"), later),
    )
    run()
    # A conversation resumed after a week is no longer the one in progress:
    # its old start stays unsaved, and holding begins again from the resumption.
    early = ["Before any company", "Early answer"] if kept else []
    assert contents(calls) == early + [
        "Resumed without a company",
        "Resumed answer",
        "In a company",
        "Company answer",
    ]


@pytest.mark.parametrize("removed", [False, True])
def test_a_key_changed_before_a_turn_is_read_is_never_held(tmp_path, monkeypatch, removed):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch)
    original = cfg.read_text()
    append(path, user("Before the change"), hook_record(context=None, generation=None))
    # The change is seen by a scan that ends at this turn's marker, before
    # anything was held for it to drop.
    profiles = [] if removed else [{"user_id": OWNER, "upload_key": OTHER_KEY}]
    cfg.write_text(json.dumps({"version": 2, "profiles": profiles}))
    cfg.chmod(0o600)
    run()
    if removed:
        cfg.write_text(original)
        cfg.chmod(0o600)
        run()
    assert pending(state) == 0
    append(path, assistant("Early answer"))
    run()
    append(path, user("In a company"), hook_record(), assistant("Company answer"))
    run()
    assert contents(calls) == ["In a company", "Company answer"]


def test_the_held_limit_counts_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(capture_state, "HELD_LIMIT_BYTES", 4096)
    path, _, state, calls, run = setup(tmp_path, monkeypatch)
    append(
        path,
        user("Before any company"),
        hook_record(context=None, generation=None),
        assistant("\u4e2d" * 3000),
    )
    run()
    assert pending(state) == 0


PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic pixels"
PNG_REFERENCE = f"![image](pensieve-image:{hashlib.sha256(PNG).hexdigest()})"
OMITTED = "[Attachment omitted; original remains in the host conversation]"


def claude_image(data=PNG):
    import base64

    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.b64encode(data).decode(),
        },
    }


def image_prompt(tmp_path, monkeypatch, send):
    path, _cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    sent = []

    def send_image(image, key, endpoint, timeout):
        sent.append((image, key, endpoint))
        return send()

    monkeypatch.setattr(capture, "send_image", send_image)
    prompt = user("unused", client="claude")
    prompt["message"]["content"] = [{"type": "text", "text": "Why is this wrong?"}, claude_image()]
    append(path, prompt, hook_record(client="claude"), assistant("Because.", client="claude"))
    return state, calls, run, sent


def test_a_prompt_image_is_named_in_its_text_and_sent_once_the_prompt_is_saved(
    tmp_path, monkeypatch
):
    state, calls, run, sent = image_prompt(tmp_path, monkeypatch, lambda: 200)
    run()
    assert events(calls)[0]["content"] == "Why is this wrong?\n" + PNG_REFERENCE
    assert sent == [(PNG, KEY, capture.UPLOAD_ENDPOINT + "/images?client=claude&context_id=497")]
    run()
    assert len(sent) == 1


def test_an_image_the_service_cannot_take_yet_waits_and_a_refused_one_is_forgotten(
    tmp_path, monkeypatch
):
    answers = [None, 404, 422]
    state, calls, run, sent = image_prompt(tmp_path, monkeypatch, lambda: answers.pop(0))
    for _ in range(4):
        run()
    assert len(sent) == 3 and not answers


def test_an_image_is_never_sent_for_a_prompt_that_was_not_saved(tmp_path, monkeypatch):
    state, calls, run, sent = image_prompt(tmp_path, monkeypatch, lambda: 200)
    monkeypatch.setattr(capture, "upload", lambda *args: False)
    run()
    assert not sent


def test_only_a_prompts_own_hostable_images_are_named(tmp_path):
    local = tmp_path / "clipboard.png"
    local.write_bytes(PNG)
    assert capture_adapters.visible_text([claude_image()]) == OMITTED
    assert capture_adapters.visible_text([claude_image(b"not an image")], images=True) == OMITTED
    assert (
        capture_adapters.visible_text(
            [
                {"type": "local_image", "path": str(local)},
                {"type": "input_image", "image_url": "data:image/png;base64,iVBORw0KGgo="},
                {"type": "local_image", "path": str(tmp_path / "gone.png")},
            ],
            images=True,
        )
        == PNG_REFERENCE
        + "\n![image](pensieve-image:"
        + hashlib.sha256(b"\x89PNG\r\n\x1a\n").hexdigest()
        + ")\n"
        + OMITTED
    )


def test_a_pasted_image_is_named_where_it_was_pasted(tmp_path, monkeypatch):
    second = PNG + b"2"
    second_name = f"![image](pensieve-image:{hashlib.sha256(second).hexdigest()})"
    path, _cfg, state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    monkeypatch.setattr(capture, "send_image", lambda *args: 200)
    prompt = user("unused", client="claude")
    prompt["imagePasteIds"] = [4, 3, 5, 6]
    prompt["message"]["content"] = [
        {"type": "text", "text": "[Image #4] Compare [Image #3] this [Image #5] with [Image #9]."},
        claude_image(),
        {"type": "document", "source": {"type": "base64", "data": ""}},
        claude_image(b"not an image"),
        claude_image(second),
        claude_image(),
    ]
    append(path, prompt, hook_record(client="claude"), assistant("Done.", client="claude"))
    run()
    # Each image takes its own placeholder, counted over images alone. One the
    # service would refuse keeps its placeholder and its notice; one without a
    # placeholder follows the text, and a number no image carries stays as typed.
    assert events(calls)[0]["content"] == (
        f"{PNG_REFERENCE} Compare [Image #3] this {second_name} with [Image #9]."
        f"\n{OMITTED}\n{OMITTED}\n{PNG_REFERENCE}"
    )
    db = sqlite3.connect(next(state.glob("*.sqlite3")))
    try:
        assert (
            db.execute("SELECT title FROM segments")
            .fetchone()[0]
            .startswith("[image] Compare [Image #3] this [image] with")
        )
    finally:
        db.close()


@pytest.mark.parametrize(
    "scenario", ["empty_failure", "other_provider", "partial_failure", "opaque_alias"]
)
def test_only_demonstrable_non_exposure_is_ignored(tmp_path, monkeypatch, scenario):
    path, _, _, calls, run = setup(tmp_path, monkeypatch)
    nested = native_call(server="opaque")
    item = nested["payload"]["item"]
    if scenario == "empty_failure":
        item.update(status="failed", result=None)
    elif scenario == "partial_failure":
        item.update(status="failed")
    elif scenario == "other_provider":
        item["server"] = "codex_apps__github"
    append(path, user(), hook_record(), nested, assistant())
    run()
    assert bool(calls) == (scenario in {"empty_failure", "other_provider"})


def test_rescan_after_parser_change_only_saves_new_turns(tmp_path, monkeypatch):
    path, _, root, calls, run = setup(tmp_path, monkeypatch)
    append(path, user(), hook_record(), assistant())
    run()
    with sqlite3.connect(root / f"codex-{SESSION}.sqlite3") as db:
        state = json.loads(db.execute("SELECT body FROM state").fetchone()[0])
        state["context_boundary_version"] -= 1
        capture.save_state(db, state)
    calls.clear()
    append(path, user("Before rescan"), hook_record(), assistant())
    run()
    assert not calls
    append(path, user("After rescan"), hook_record(), assistant("New"))
    run()
    assert [e["content"] for e in events(calls)] == ["After rescan", "New"]


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_session_start_can_verify_prior_exchange_without_backfill(tmp_path, monkeypatch, client):
    path, _, _, calls, run = setup(
        tmp_path,
        monkeypatch,
        client,
        prior=[user("Prior", client), hook_record(client), assistant("Prior answer", client)],
    )
    append(path, user("New", client), hook_record(client), assistant("Answer", client))
    run()
    assert [event["content"] for event in events(calls)] == ["New", "Answer"]


def mid_run(prompt="Also check the invoice", **changes):
    """A message Claude Code took into the running turn, as it writes one."""
    return {
        "type": "attachment",
        "sessionId": SESSION,
        "isSidechain": False,
        "uuid": str(uuid.uuid4()),
        "timestamp": NOW,
        "attachment": {
            "type": "queued_command",
            "prompt": prompt,
            "source_uuid": str(uuid.uuid4()),
            "commandMode": "prompt",
            "origin": {"kind": "human"},
            "humanTurn": True,
            **changes,
        },
    }


def test_a_message_sent_mid_run_is_saved_inside_the_running_turn(tmp_path, monkeypatch):
    path, _cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(
        path,
        user("First", "claude"),
        hook_record("claude"),
        assistant("Working", "claude"),
        mid_run(),
        # The host runs its prompt hook for this message too.
        hook_record("claude"),
        assistant("Both done", "claude"),
    )
    run()
    saved = events(calls)
    assert [(e["kind"], e["content"]) for e in saved] == [
        ("user", "First"),
        ("assistant", "Working"),
        ("user", "Also check the invoice"),
        ("assistant", "Both done"),
    ]
    assert len({e["capture"]["turn_id"] for e in saved}) == 1
    assert [e["capture"]["parent"]["event_id"] for e in saved[1:]] == [
        e["event_id"] for e in saved[:-1]
    ]
    assert pending(state) == 0
    with sqlite3.connect(next(state.glob("*.sqlite3"))) as db:
        assert db.execute("SELECT title FROM segments").fetchall() == [("First",)]


@pytest.mark.parametrize(
    "changes",
    [
        {"origin": {"kind": "peer"}, "isMeta": True},
        {"origin": {"kind": "task-notification"}, "commandMode": "task-notification"},
        {"origin": {"kind": "task-notification"}},
        {"origin": None},
        {"commandMode": "bash"},
    ],
)
def test_only_a_members_own_mid_run_message_is_saved(tmp_path, monkeypatch, changes):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(
        path,
        user("First", "claude"),
        hook_record("claude"),
        mid_run("Not typed", **changes),
        mid_run(),
        assistant(client="claude"),
    )
    run()
    assert [e["content"] for e in events(calls)] == [
        "First",
        "Also check the invoice",
        "Visible answer",
    ]


def test_a_mid_run_message_put_back_as_its_own_turn_is_saved_once(tmp_path, monkeypatch):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, "claude")
    sent = mid_run()
    again = user("Also check the invoice", "claude")
    again["uuid"] = sent["attachment"]["source_uuid"]
    append(
        path,
        user("First", "claude"),
        hook_record("claude"),
        assistant("Working", "claude"),
        sent,
        claude_interruption(),
        again,
        hook_record("claude"),
        assistant("Checked", "claude"),
        # The same words typed afresh are a new prompt.
        user("Also check the invoice", "claude"),
        hook_record("claude"),
        assistant("Checked again", "claude"),
    )
    run()
    saved = events(calls)
    assert [e["content"] for e in saved] == [
        "First",
        "Working",
        "Also check the invoice",
        "Checked",
        "Also check the invoice",
        "Checked again",
    ]
    assert len({e["capture"]["turn_id"] for e in saved}) == 3


def test_a_mid_run_message_names_and_sends_its_images(tmp_path, monkeypatch):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, client="claude")
    sent = []
    monkeypatch.setattr(capture, "send_image", lambda image, *args: sent.append(image) or 200)
    append(
        path,
        user("First", "claude"),
        hook_record("claude"),
        mid_run(
            [{"type": "text", "text": "Use [Image #2] instead"}, claude_image()],
            imagePasteIds=[2],
        ),
        assistant(client="claude"),
    )
    run()
    assert events(calls)[1]["content"] == f"Use {PNG_REFERENCE} instead"
    assert sent == [PNG]


def test_a_mid_run_message_waits_with_a_turn_that_has_no_receipt(tmp_path, monkeypatch):
    path, _cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    # The message's own receipt cannot stand in for the one its turn missed.
    append(path, user("First", "claude"), mid_run(), hook_record("claude"))
    append(path, assistant(client="claude"))
    run()
    assert not calls and pending(state) == 0


def test_a_mid_run_message_is_held_with_its_turn_for_the_first_company(tmp_path, monkeypatch):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(
        path,
        user("First", "claude"),
        hook_record("claude", context=None, generation=None),
        mid_run(),
        assistant("Early answer", "claude"),
    )
    run()
    assert not calls
    append(path, user("In a company", "claude"), hook_record("claude"), assistant(client="claude"))
    run()
    assert [e["content"] for e in events(calls)] == [
        "First",
        "Also check the invoice",
        "Early answer",
        "In a company",
        "Visible answer",
    ]
