"""Cursor briefs at session start and links its hooks through the browser."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import cursor_briefing
import pytest

SESSION = "f1ae93ce-0da8-4d72-be7b-078f0eb02e7a"
USER = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def config(tmp_path):
    directory = tmp_path / "pensieve"
    directory.mkdir(mode=0o700)
    return directory / "capture.json"


def service(monkeypatch, *, linked, briefing="Company briefing"):
    """A Pensieve that answers the three hook endpoints, recording each call."""
    calls = []

    def request(endpoint, key, body, timeout=3):
        calls.append((endpoint.rsplit("/", 1)[1], key, body))
        if endpoint.endswith("/connection"):
            return (200, {"user_id": USER, "client": "cursor"}) if linked else (403, None)
        if endpoint.endswith("/link"):
            return 204, None
        output = {"hookEventName": body["event"], "additionalContext": briefing}
        return 200, {"hookSpecificOutput": output}

    monkeypatch.setattr(cursor_briefing, "request", request)
    return calls


def hook(config, event="sessionStart", opener=lambda url: True, **payload):
    return cursor_briefing.run_hook(
        {"hook_event_name": event, "conversation_id": SESSION, **payload}, config, opener=opener
    )


def test_a_linked_installation_briefs_a_new_chat_in_cursors_output_shape(config, monkeypatch):
    calls = service(monkeypatch, linked=True)
    assert hook(config) == {"additional_context": "Company briefing"}
    name, token, body = calls[-1]
    assert name == "briefing" and token.startswith("pcap_")
    assert body["client"] == "cursor" and body["session_id"] == SESSION
    assert body["event"] == "SessionStart" and body["force_refresh"] is True


def test_an_unlinked_installation_offers_its_digest_and_opens_the_page_once(config, monkeypatch):
    calls = service(monkeypatch, linked=False)
    opened = []
    first = hook(config, opener=lambda url: opened.append(url) or True)
    assert "Connect Cursor" in first["additional_context"]
    token = calls[0][1]
    digest = hashlib.sha256(token.encode()).hexdigest()
    assert opened == [
        f"https://app.pensieve.uk/oauth/conversation-capture?client=cursor&link={digest}"
    ]
    # The page carries the digest, never the proof, and neither reaches the model.
    assert token not in opened[0] and token not in first["additional_context"]
    assert [name for name, _, _ in calls] == ["connection", "link"]
    # A second chat within the interval neither reopens the page nor nags.
    assert hook(config, opener=lambda url: opened.append(url) or True) == {}
    assert len(opened) == 1


def test_where_no_page_can_be_opened_the_agent_is_given_the_link(config, monkeypatch):
    service(monkeypatch, linked=False)
    text = hook(config, opener=lambda url: False)["additional_context"]
    assert "https://app.pensieve.uk/oauth/conversation-capture?client=cursor&link=" in text


def test_a_chat_started_before_linking_is_briefed_after_its_next_tool_call(config, monkeypatch):
    service(monkeypatch, linked=False)
    hook(config)
    calls = service(monkeypatch, linked=True)
    assert hook(config, "postToolUse") == {"additional_context": "Company briefing"}
    # Once briefed, later tool calls ask Pensieve nothing.
    calls.clear()
    assert hook(config, "postToolUse") == {} and calls == []


def test_an_unreachable_service_is_not_treated_as_unlinked(config, monkeypatch):
    monkeypatch.setattr(cursor_briefing, "request", lambda *a, **k: ("unavailable", None))
    opened = []
    assert hook(config, opener=lambda url: opened.append(url) or True) == {}
    assert opened == []


@pytest.mark.parametrize(
    "payload",
    [
        {"hook_event_name": "beforeSubmitPrompt", "conversation_id": SESSION},
        {"hook_event_name": "sessionStart", "conversation_id": "not-a-uuid"},
    ],
)
def test_other_events_and_unidentified_chats_do_nothing(config, monkeypatch, payload):
    calls = service(monkeypatch, linked=True)
    assert cursor_briefing.run_hook(payload, config) == {} and calls == []


def test_the_packaged_hook_runs_from_cursors_plugin_root_and_always_prints_json(tmp_path):
    root = Path(__file__).resolve().parents[1] / "pensieve"
    hooks = json.loads((root / "hooks/cursor.json").read_text())["hooks"]
    assert set(hooks) == {"sessionStart", "postToolUse"}
    manifest = json.loads((root / ".cursor-plugin/plugin.json").read_text())
    assert (root / manifest["hooks"]).is_file() and (root / manifest["mcpServers"]).is_file()
    assert all((root / skill / "SKILL.md").is_file() for skill in manifest["skills"])
    # An unparseable payload still answers with an empty object, never an error.
    done = subprocess.run(
        [sys.executable, str(root / "scripts/cursor_briefing.py"), "--config", str(tmp_path / "c")],
        input=b"not json",
        capture_output=True,
        env={**os.environ, "CURSOR_PLUGIN_ROOT": str(root)},
    )
    assert done.returncode == 0 and json.loads(done.stdout) == {}
