"""A Stop callback may run before Claude appends its final reply to the transcript."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import conversation_capture as capture
import pytest
from test_conversation_capture import SESSION, append, assistant, events, hook_record, setup, user


def stop(path, cfg, state, text):
    return capture.run_hook(
        {
            "session_id": SESSION,
            "transcript_path": str(path),
            "hook_event_name": "Stop",
            "last_assistant_message": text,
        },
        "claude",
        cfg,
        state,
    )


def test_final_reply_written_during_stop_is_saved_once(tmp_path, monkeypatch):
    path, cfg, state, calls, _ = setup(tmp_path, monkeypatch, "claude")
    append(path, user(client="claude"), hook_record("claude"))
    checked = threading.Event()
    wait = capture.wait_for_append

    def signal_first_read(*args):
        checked.set()
        return wait(*args)

    monkeypatch.setattr(capture, "wait_for_append", signal_first_read)
    reply = assistant("Late reply", "claude")
    reply["message"]["stop_reason"] = "end_turn"

    def finish_turn():
        if checked.wait(2):
            append(path, reply)

    writer = threading.Thread(target=finish_turn)
    writer.start()
    try:
        stop(path, cfg, state, "Late reply")
    finally:
        writer.join()
    assert [event["content"] for event in events(calls)] == ["Visible question", "Late reply"]
    stop(path, cfg, state, "Late reply")
    assert len(events(calls)) == 2


def test_hook_payload_alone_cannot_supply_missing_transcript_text(tmp_path, monkeypatch):
    path, cfg, state, calls, _ = setup(tmp_path, monkeypatch, "claude")
    append(path, user(client="claude"), hook_record("claude"))
    stop(path, cfg, state, "Text present only in hook input")
    assert [event["content"] for event in events(calls)] == ["Visible question"]


def test_only_capture_runs_asynchronously_at_claude_stop():
    hooks = Path(__file__).resolve().parents[1] / "pensieve/hooks/hooks.json"
    commands = json.loads(hooks.read_text())["hooks"]["Stop"][0]["hooks"]
    assert [
        "conversation_capture.py" in cmd["command"] for cmd in commands if cmd.get("async")
    ] == [True]


def test_concurrent_session_end_does_not_strand_the_final_reply(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, "claude")
    append(path, user(client="claude"), hook_record("claude"))
    uploading = threading.Event()
    stop_entered = threading.Event()
    send = capture.upload
    lock = capture.private_lock

    def slow_upload(*args):
        if not uploading.is_set():
            uploading.set()
            assert stop_entered.wait(2)
            # SessionEnd can legitimately use its 0.9 second delivery budget.
            time.sleep(0.83)
        return send(*args)

    def watch_lock(path, wait=0):
        if uploading.is_set() and wait > 0:
            stop_entered.set()
        return lock(path, wait=wait)

    monkeypatch.setattr(capture, "upload", slow_upload)
    monkeypatch.setattr(capture, "private_lock", watch_lock)
    with ThreadPoolExecutor(max_workers=1) as executor:
        ending = executor.submit(run, "SessionEnd")
        assert uploading.wait(2)
        reply = assistant("Concurrent final reply", "claude")
        reply["message"]["stop_reason"] = "end_turn"
        append(path, reply)
        stop(path, cfg, state, "Concurrent final reply")
        ending.result()
    assert [event["content"] for event in events(calls)] == [
        "Visible question",
        "Concurrent final reply",
    ]


def test_slow_first_upload_cannot_hide_a_reply_already_written(tmp_path, monkeypatch):
    path, cfg, state, calls, _ = setup(tmp_path, monkeypatch, "claude")
    append(path, user(client="claude"), hook_record("claude"))
    send = capture.upload

    def send_with_late_write(*args):
        if not calls:
            reply = assistant("Already on disk", "claude")
            reply["message"]["stop_reason"] = "end_turn"
            append(path, reply)
            time.sleep(0.8)
        return send(*args)

    monkeypatch.setattr(capture, "upload", send_with_late_write)
    stop(path, cfg, state, "Already on disk")
    assert [event["content"] for event in events(calls)] == ["Visible question", "Already on disk"]


@pytest.mark.parametrize("mode", ["unconfigured", "machine_paused", "conversation_paused"])
def test_stop_skips_late_write_wait_when_capture_is_inactive(tmp_path, monkeypatch, mode):
    path, cfg, state, calls, _ = setup(tmp_path, monkeypatch, "claude")
    if mode == "unconfigured":
        cfg.unlink()
    elif mode == "machine_paused":
        (state / "paused.json").write_text("{}")
    else:
        with capture.connect_state(state, "claude", SESSION) as db:
            value = capture.load_state(db)
            value["conversation_paused"] = True
            capture.save_state(db, value)
    monkeypatch.setattr(
        capture, "wait_for_append", lambda *_: pytest.fail("inactive capture waited")
    )
    append(path, user(client="claude"), hook_record("claude"))
    stop(path, cfg, state, "Unwritten final reply")
    assert calls == []
