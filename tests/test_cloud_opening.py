"""Claude's native prompt identity links the opening prompt, exact OAuth call and transcript."""

from uuid import uuid4

import context_briefing as briefing
import conversation_capture as capture
import pytest
from test_conversation_capture import (
    SESSION,
    append,
    assistant,
    config,
    events,
    marker,
    setup,
    user,
)
from test_late_marker import answering, given, proof


def test_unpaired_cloud_hooks_report_native_identity_before_the_transcript_exists(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    monkeypatch.setattr(briefing, "connection", lambda *_a: None)
    monkeypatch.setattr(briefing, "installation_token", lambda *_a: "synthetic")
    requests = []

    def post(endpoint, _proof, body, **_kwargs):
        requests.append((endpoint, body))
        return 204, None

    monkeypatch.setattr(briefing, "request", post)
    cfg = tmp_path / "capture.json"
    identity = {"client": "claude", "session_id": SESSION}

    def run(event, **values):
        briefing.run_hook(
            dict(values, hook_event_name=event, session_id=SESSION), "claude", config=cfg
        )

    first, second = str(uuid4()), str(uuid4())
    run("SessionStart", source="startup")
    for native_id in (first, second):
        run("UserPromptSubmit", prompt_id=native_id, prompt="private synthetic prompt")
        run(
            "PreToolUse",
            prompt_id=native_id,
            tool_use_id="call-" + native_id,
            tool_name="mcp__mcp_pensieve_uk__read",
        )
    assert requests == [
        (briefing.CLOUD_START_ENDPOINT, identity),
        (briefing.CLOUD_START_ENDPOINT, dict(identity, prompt_id=first)),
        (
            briefing.CLAIM_ENDPOINT,
            dict(identity, tool_use_id="call-" + first, opening_turn_id=first),
        ),
        (briefing.CLOUD_START_ENDPOINT, dict(identity, prompt_id=second)),
        (
            briefing.CLAIM_ENDPOINT,
            dict(identity, tool_use_id="call-" + second, opening_turn_id=second),
        ),
    ]
    requests.clear()
    for source in ("resume", "clear", "compact"):
        run("SessionStart", source=source)
    assert requests == []


@pytest.mark.parametrize("legacy_service", [False, True])
def test_ordinary_pairing_survives_older_service_and_missing_native_prompt_id(
    tmp_path, monkeypatch, legacy_service
):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    monkeypatch.setattr(briefing, "connection", lambda *_a: None)
    monkeypatch.setattr(briefing, "installation_token", lambda *_a: "synthetic")
    calls = []

    def post(_endpoint, _key, body):
        calls.append(body)
        return (422 if "opening_turn_id" in body else 204), None

    monkeypatch.setattr(briefing, "request", post)
    native_id = str(uuid4()) if legacy_service else None
    briefing.run_hook(
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "mcp__mcp_pensieve_uk__read",
            "tool_use_id": "call",
            "session_id": SESSION,
            "prompt_id": native_id,
        },
        "claude",
        config=tmp_path / "capture.json",
    )
    assert calls[-1] == {"client": "claude", "session_id": SESSION, "tool_use_id": "call"}
    assert len(calls) == (2 if legacy_service else 1)


def test_only_first_real_prompt_in_new_unpaired_cloud_uses_its_hook_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    monkeypatch.setattr(
        capture, "paired_profiles", lambda cfg, client: capture.profiles(cfg, client)
    )
    path, _, _, calls, run = setup(tmp_path, monkeypatch, "claude", profiles=[])
    proof(tmp_path, "claude")
    answering(monkeypatch, given(marker("claude")))
    first = dict(user("first", "claude"), promptId=str(uuid4()))
    second = dict(user("pairs", "claude"), promptId=str(uuid4()))
    append(path, first, assistant("one", "claude"), second, assistant("two", "claude"))
    config(tmp_path)
    run()
    captured = events(calls)
    assert [event["capture"]["turn_id"] for event in captured] == [
        first["promptId"],
        first["promptId"],
        second["uuid"],
        second["uuid"],
    ]


def test_cloud_session_end_can_resolve_first_pairing_before_async_stop_installs_it(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    looked_up = []

    def paired(cfg, client, *, timeout=1):
        looked_up.append(timeout)
        if timeout < 1:
            config(tmp_path)
        return capture.profiles(cfg, client)

    monkeypatch.setattr(capture, "paired_profiles", paired)
    path, _, _, calls, run = setup(tmp_path, monkeypatch, "claude", profiles=[])
    proof(tmp_path, "claude")
    answering(monkeypatch, given(marker("claude")))
    first = dict(user("opening", "claude"), promptId=str(uuid4()))
    append(path, first, assistant("paired answer", "claude"))
    run("SessionEnd")
    assert looked_up == [1, 0.25]
    assert [e["content"] for e in events(calls)] == ["opening", "paired answer"]
