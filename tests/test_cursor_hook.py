"""Cursor is briefed on each prompt, links through the browser, and saves from its own journal."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import conversation_capture as capture
import cursor_hook
import pytest

SESSION = "f1ae93ce-0da8-4d72-be7b-078f0eb02e7a"
USER = "00000000-0000-4000-8000-000000000001"
INSTALLATION = "00000000-0000-4000-8000-000000000002"
GENERATION = "217e0b53-8178-4a3c-8d40-a07414144741"
DELIVERY = "a" * 64 + "." + "b" * 32
ACCEPTED = {"status": "accepted", "expires_at": None}


@pytest.fixture
def config(tmp_path):
    directory = tmp_path / "pensieve"
    directory.mkdir(mode=0o700)
    return directory / "capture.json"


def marker(context=497, generation=GENERATION):
    value = {
        "v": 2,
        "capture_generation": generation,
        "kind": "prompt",
        "user_id": USER,
        "client": "cursor",
        "conversation_id": SESSION,
        "context_id": context,
        "turn_id": None,
    }
    return "<!-- pensieve-capture-context " + json.dumps(value) + " -->"


def consent(status, context):
    value = {
        "user_id": USER,
        "client": "cursor",
        "context_id": context,
        "conversation_id": SESSION,
        "status": status,
    }
    return "<!-- pensieve-capture-consent " + json.dumps(value) + " -->\n"


def service(monkeypatch, *, linked=True, briefing="Company briefing", context=497, sharing=None):
    """A Pensieve that answers the hook endpoints, recording each call."""
    calls = []
    world = {"context": context}

    def request(endpoint, key, body, timeout=3):
        name = endpoint.rsplit("/", 1)[1]
        calls.append((name, key, body))
        if name == "connection":
            identity = {"user_id": USER, "client": "cursor", "installation_id": INSTALLATION}
            return (200, identity) if linked else (403, None)
        if name in {"link", "context-use"}:
            return 204, None
        asked = consent(sharing, world["context"]) if sharing else ""
        text = f"{briefing}\n<!-- pensieve-delivery token={DELIVERY} -->\n{asked}"
        text += marker(world["context"])
        return 200, {
            "hookSpecificOutput": {"hookEventName": body["event"], "additionalContext": text}
        }

    monkeypatch.setattr(cursor_hook, "request", request)
    monkeypatch.setattr(cursor_hook, "send_receipt", lambda *args: calls.append(("ack", *args)))
    return calls, world


def uploads(monkeypatch):
    sent = []

    def send(batch, key, endpoint, timeout):
        sent.extend(json.loads(batch["body"])["events"])
        return ACCEPTED

    monkeypatch.setattr(capture, "upload", send)
    monkeypatch.setattr(capture, "fetch_marker", lambda *args: (True, None))
    return sent


def hook(config, event="beforeSubmitPrompt", opener=lambda url: True, **payload):
    return cursor_hook.run_hook(
        {"hook_event_name": event, "conversation_id": SESSION, **payload},
        config,
        config.parent / "spool",
        opener=opener,
    )


def turn(config, prompt="Question", reply="Answer", status="completed", **payload):
    hook(config, prompt=prompt, **payload)
    if reply:
        hook(config, "afterAgentResponse", text=reply, **payload)
    hook(config, "stop", status=status, **payload)


def transcript(tmp_path, prompts):
    path = tmp_path / "native.jsonl"
    lines = []
    for _ in range(prompts):
        lines += [{"role": "user", "message": {}}, {"role": "assistant", "message": {}}]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return str(path)


def stopped(config):
    db = sqlite3.connect(config.parent / "spool" / f"cursor-{SESSION}.sqlite3")
    try:
        return json.loads(db.execute("SELECT body FROM state").fetchone()[0]).get("capture_stopped")
    finally:
        db.close()


def test_every_prompt_is_briefed_in_cursors_output_shape(config, monkeypatch):
    calls, _ = service(monkeypatch)
    # The capture marker and the delivery receipt are the plugin's, never the model's.
    assert hook(config, prompt="Hi") == {"continue": True, "additional_context": "Company briefing"}
    name, token, body = calls[-1]
    assert name == "briefing" and token.startswith("pcap_")
    assert body["client"] == "cursor" and body["session_id"] == SESSION
    assert body["event"] == "UserPromptSubmit" and body["force_refresh"] is True
    # The next prompt acknowledges what the model was given, then asks without forcing.
    hook(config, prompt="Again")
    assert ("ack", DELIVERY, "ack", cursor_hook.DELIVERY_ENDPOINT) in calls
    assert "force_refresh" not in calls[-1][2]
    # A compacted window has lost its briefing.
    hook(config, "preCompact")
    hook(config, prompt="After compaction")
    assert calls[-1][2]["force_refresh"] is True


def test_a_chat_briefed_at_its_start_is_not_briefed_again_by_its_first_prompt(config, monkeypatch):
    """Session start is the documented place for context, when Cursor fires it."""
    calls, _ = service(monkeypatch)
    assert hook(config, "sessionStart") == {"additional_context": "Company briefing"}
    assert calls[-1][2]["event"] == "SessionStart" and calls[-1][2]["force_refresh"] is True
    hook(config, prompt="Hi")
    # The prompt acknowledges the start's briefing and lets Pensieve decide what is new.
    assert ("ack", DELIVERY, "ack", cursor_hook.DELIVERY_ENDPOINT) in calls
    assert calls[-1][2]["event"] == "UserPromptSubmit" and "force_refresh" not in calls[-1][2]


def test_an_unlinked_installation_offers_its_digest_and_opens_the_page_once(config, monkeypatch):
    calls, _ = service(monkeypatch, linked=False)
    opened = []
    first = hook(config, opener=lambda url: opened.append(url) or True)
    assert first["continue"] is True and "connects Cursor" in first["additional_context"]
    token = calls[0][1]
    digest = hashlib.sha256(token.encode()).hexdigest()
    assert opened == [
        f"https://app.pensieve.uk/oauth/conversation-capture?client=cursor&link={digest}"
    ]
    # The page carries the digest, never the proof, and neither reaches the model.
    assert token not in opened[0] and token not in first["additional_context"]
    assert [name for name, _, _ in calls] == ["connection", "link"]
    # A second prompt within the interval neither reopens the page nor nags.
    assert hook(config, opener=lambda url: opened.append(url) or True) == {"continue": True}
    assert len(opened) == 1


def test_where_no_page_can_be_opened_the_agent_is_given_the_link(config, monkeypatch):
    service(monkeypatch, linked=False)
    text = hook(config, opener=lambda url: False)["additional_context"]
    assert "https://app.pensieve.uk/oauth/conversation-capture?client=cursor&link=" in text


def test_an_unreachable_service_is_not_treated_as_unlinked(config, monkeypatch):
    monkeypatch.setattr(cursor_hook, "request", lambda *a, **k: ("unavailable", None))
    opened = []
    assert hook(config, opener=lambda url: opened.append(url) or True) == {"continue": True}
    assert opened == []


def test_a_new_chat_is_saved_from_the_hooks_own_journal(config, monkeypatch, tmp_path):
    service(monkeypatch)
    sent = uploads(monkeypatch)
    turn(config, "First question", "First answer", transcript_path=None)
    # Cursor's transcript appears during the first turn; by its end it holds one prompt.
    native = transcript(tmp_path, 1)
    assert sent == []  # Nothing is queued until that transcript proves the start.
    hook(config, "stop", status="completed", transcript_path=native)
    assert [(event["kind"], event["content"]) for event in sent] == [
        ("user", "First question"),
        ("assistant", "First answer"),
        ("turn_end", ""),
    ]
    assert sent[-1]["capture"]["completion"] == "completed"
    sent.clear()
    turn(config, "Second question", None, status="aborted", transcript_path=native)
    assert [event["kind"] for event in sent] == ["user", "turn_end"]
    assert sent[-1]["capture"]["completion"] == "interrupted"


def test_a_fork_is_never_saved(config, monkeypatch, tmp_path):
    """A fork looks new at its first prompt; its transcript then shows its parent's turns."""
    service(monkeypatch)
    sent = uploads(monkeypatch)
    turn(config, transcript_path=transcript(tmp_path, 3))
    turn(config, "Later", "Later answer", transcript_path=transcript(tmp_path, 4))
    assert sent == [] and stopped(config) is True


def test_a_chat_older_than_its_journal_is_never_saved(config, monkeypatch, tmp_path):
    service(monkeypatch)
    sent = uploads(monkeypatch)
    native = transcript(tmp_path, 2)
    hook(config, prompt="Late to the chat", transcript_path=native)
    hook(config, "afterAgentResponse", text="Answer", transcript_path=native)
    hook(config, "stop", status="completed", transcript_path=native)
    assert sent == [] and stopped(config) is True


def test_a_chat_begun_before_linking_is_never_saved(config, monkeypatch, tmp_path):
    service(monkeypatch, linked=False)
    sent = uploads(monkeypatch)
    hook(config, prompt="Before linking")
    service(monkeypatch)
    native = transcript(tmp_path, 2)
    turn(config, "After linking", "Answer", transcript_path=native)
    assert sent == [] and stopped(config) is True


def test_the_hook_reports_the_company_a_chat_uses_and_a_second_stops_saving(
    config, monkeypatch, tmp_path
):
    calls, world = service(monkeypatch, context=None)
    sent = uploads(monkeypatch)
    hook(config, prompt="Which company?")
    hook(
        config,
        "afterMCPExecution",
        mcp_server_name="pensieve",
        tool_name="search",
        tool_input={"query": "pricing", "context_id": 497},
    )
    assert calls[-1][0] == "context-use"
    assert calls[-1][2] == {"client": "cursor", "session_id": SESSION, "context_id": 497}
    hook(config, "afterAgentResponse", text="Answer")
    native = transcript(tmp_path, 1)
    hook(config, "stop", status="completed", transcript_path=native)
    # The first turn's marker named no company, so it waits for one that does.
    assert sent == []
    world["context"] = 497
    turn(config, "Second", "Second answer", transcript_path=native)
    assert [event["content"] for event in sent if event["kind"] == "user"] == [
        "Which company?",
        "Second",
    ]
    sent.clear()
    # Another server's tool that names no Pensieve context is not company use.
    calls.clear()
    hook(config, "afterMCPExecution", mcp_server_name="github", tool_name="get_me", tool_input={})
    assert calls == []
    hook(config, prompt="Other company")
    hook(
        config,
        "afterMCPExecution",
        mcp_server_name="pensieve",
        tool_name="read",
        tool_input='{"identifier": "page:1", "context_id": 529}',
    )
    hook(config, "afterAgentResponse", text="Answer")
    hook(config, "stop", status="completed", transcript_path=native)
    assert sent == [] and stopped(config) is True


def test_a_paused_computer_writes_nothing_and_stops_a_chat_being_saved(
    config, monkeypatch, tmp_path
):
    service(monkeypatch)
    sent = uploads(monkeypatch)
    spool = config.parent / "spool"
    spool.mkdir(mode=0o700)
    (spool / "paused.json").write_text("{}")
    assert hook(config, prompt="Private")["additional_context"] == "Company briefing"
    assert not list(spool.glob("*.journal"))
    (spool / "paused.json").unlink()
    native = transcript(tmp_path, 1)
    turn(config, "Saved", "Answer", transcript_path=None)
    hook(config, "stop", status="completed", transcript_path=native)
    assert [event["content"] for event in sent if event["kind"] == "user"] == ["Saved"]
    sent.clear()
    (spool / "paused.json").write_text("{}")
    hook(config, prompt="Private again")
    (spool / "paused.json").unlink()
    turn(config, "After the pause", "Answer", transcript_path=native)
    assert sent == [] and stopped(config) is True


def test_a_context_not_yet_answered_for_opens_the_sharing_question_once(config, monkeypatch):
    """The link page asks about one context; a chat in another asks about that one."""
    opened = []
    monkeypatch.setattr(cursor_hook.capture_onboarding, "open_page", opened.append)
    monkeypatch.setattr(sys, "platform", "darwin")
    service(monkeypatch, sharing="unknown")
    assert hook(config, prompt="Hi") == {"continue": True, "additional_context": "Company briefing"}
    hook(config, prompt="Again")
    page = "https://app.pensieve.uk/oauth/conversation-capture"
    assert opened == [f"{page}?client=cursor&context_id=497&user_id={USER}"]
    service(monkeypatch, sharing="declined", context=529)
    hook(config, prompt="Declined elsewhere")
    assert len(opened) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"hook_event_name": "postToolUse", "conversation_id": SESSION},
        {"hook_event_name": "beforeSubmitPrompt", "conversation_id": "not-a-uuid"},
    ],
)
def test_other_events_and_unidentified_chats_do_nothing(config, monkeypatch, payload):
    calls, _ = service(monkeypatch)
    assert cursor_hook.run_hook(payload, config, config.parent / "spool") == {} and calls == []


def test_the_packaged_hook_runs_from_cursors_plugin_root_and_always_prints_json(tmp_path):
    root = Path(__file__).resolve().parents[1] / "pensieve"
    hooks = json.loads((root / "hooks/cursor.json").read_text())["hooks"]
    assert set(hooks) == {
        "sessionStart",
        "beforeSubmitPrompt",
        "afterMCPExecution",
        "afterAgentResponse",
        "stop",
        "preCompact",
        "sessionEnd",
    }
    assert all(
        "scripts/cursor_hook.py" in hook["command"] for event in hooks.values() for hook in event
    )
    manifest = json.loads((root / ".cursor-plugin/plugin.json").read_text())
    assert (root / manifest["hooks"]).is_file() and (root / manifest["mcpServers"]).is_file()
    assert all((root / skill / "SKILL.md").is_file() for skill in manifest["skills"])
    # An unparseable payload still answers with an empty object, never an error.
    done = subprocess.run(
        [sys.executable, str(root / "scripts/cursor_hook.py"), "--config", str(tmp_path / "c")],
        input=b"not json",
        capture_output=True,
        env={**os.environ, "CURSOR_PLUGIN_ROOT": str(root)},
    )
    assert done.returncode == 0 and json.loads(done.stdout) == {}
