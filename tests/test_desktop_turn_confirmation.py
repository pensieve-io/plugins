"""Claude sessions may finish after choosing their first company, or during a briefing outage."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from test_conversation_capture import (
    GENERATION,
    OTHER_OWNER,
    SESSION,
    append,
    assistant,
    at,
    consent_record,
    contents,
    events,
    hook_record,
    marker,
    pending,
    pensieve_call,
    run_other_session,
    setup,
    subagent_call,
    subagent_transcript,
    user,
)
from test_late_marker import NO_ANSWER, answering, given, proof

CLIENT = "claude"


def final_answer(text):
    record = assistant(text, CLIENT)
    record["message"]["stop_reason"] = "end_turn"
    return record


def only_turn(path, *, days_ago=0, contexts=(497,), finished=True):
    stamp = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    records = [
        user("First question", CLIENT),
        hook_record(CLIENT, context=None, generation=None),
        *(pensieve_call(CLIENT, f"call-{i}", context) for i, context in enumerate(contexts)),
        final_answer("Only reply") if finished else assistant("Still working", CLIENT),
    ]
    append(path, *(at(record, stamp) for record in records))


@pytest.mark.parametrize("retry_elsewhere", [False, True])
def test_a_one_turn_chat_can_confirm_its_first_company_without_another_prompt(
    tmp_path, monkeypatch, retry_elsewhere
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    asked = answering(monkeypatch, *([NO_ANSWER] if retry_elsewhere else []), given(marker(CLIENT)))
    only_turn(path)
    run()
    if retry_elsewhere:
        assert calls == []
        run_other_session(path, cfg, state, CLIENT)
    run()
    saved = events(calls)
    assert [e["kind"] for e in saved] == ["user", "tool_call", "assistant"]
    assert saved[0]["content"] == "First question" and saved[-1]["content"] == "Only reply"
    assert len({e["event_id"] for e in saved}) == 3
    assert saved[-1]["capture"]["parent"]["event_id"] == saved[-2]["event_id"]
    assert [request["session"] for request in asked] == [SESSION] * (1 + retry_elsewhere)


@pytest.mark.parametrize(
    "reply",
    [
        marker(CLIENT, context=None, generation=None),
        marker(CLIENT, context=529),
        marker(CLIENT, owner=OTHER_OWNER),
        marker(CLIENT, generation=None),
        marker(CLIENT, turn="00000000-0000-4000-8000-000000000099"),
    ],
)
def test_an_unconfirmed_company_cannot_release_the_held_prompt(tmp_path, monkeypatch, reply):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    answering(monkeypatch, given(reply))
    only_turn(path)
    run()
    assert calls == []


@pytest.mark.parametrize("contexts,days", [((), 0), ((497, 529), 0), ((497,), 8)])
def test_unselected_mixed_or_expired_held_turns_never_request_confirmation(
    tmp_path, monkeypatch, contexts, days
):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    asked = answering(monkeypatch, given(marker(CLIENT)))
    only_turn(path, days_ago=days, contexts=contexts)
    run()
    assert calls == [] and asked == []


@pytest.mark.parametrize(
    "retry_marker,kept",
    [
        (marker(CLIENT), True),
        (marker(CLIENT, owner=OTHER_OWNER), False),
        (marker(CLIENT, generation=None), False),
        (marker(CLIENT, generation="317e0b53-8178-4a3c-8d40-a07414144741"), False),
    ],
)
def test_other_chat_can_retry_a_missed_followup_under_its_original_sharing_generation(
    tmp_path, monkeypatch, retry_marker, kept
):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    asked = answering(monkeypatch, NO_ANSWER, given(retry_marker))
    now = datetime.now(timezone.utc).isoformat()
    append(
        path,
        *(
            at(record, now)
            for record in [
                user("First", CLIENT),
                hook_record(CLIENT, generation=GENERATION),
                assistant("First reply", CLIENT),
                user("Follow-up", CLIENT),
                final_answer("Second reply"),
            ]
        ),
    )
    run()
    assert contents(calls) == ["First", "First reply"]
    run_other_session(path, cfg, state, CLIENT)
    assert contents(calls) == ["First", "First reply"] + (
        ["Follow-up", "Second reply"] if kept else []
    )
    assert [q["session"] for q in asked] == [SESSION, SESSION]


def test_a_partly_scanned_turn_cannot_confirm_before_its_second_company(tmp_path, monkeypatch):
    import conversation_capture as capture

    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    asked = answering(monkeypatch, given(marker(CLIENT)))
    only_turn(path)
    # The first scan fits every record naming the first company but cannot
    # consume the next record, which names a second company in the same turn.
    monkeypatch.setattr(capture, "MAX_SCAN_BYTES", path.stat().st_size + 1)
    append(path, pensieve_call(CLIENT, "other", 529))
    run()
    run()
    assert asked == [] and calls == []


def test_an_unfinished_opening_turn_does_not_confirm_between_tool_calls(tmp_path, monkeypatch):
    path, cfg, state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    asked = answering(monkeypatch, given(marker(CLIENT)))
    only_turn(path, finished=False)
    run_other_session(path, cfg, state, CLIENT)
    assert not asked and not calls
    append(path, pensieve_call(CLIENT, "other", 529), final_answer("Done"))
    run()
    assert not asked and not calls


def test_declined_sharing_erases_a_held_turn_before_any_later_approval(tmp_path, monkeypatch):
    path, _cfg, state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    declined = consent_record(CLIENT, "declined")["attachment"]["content"][0]
    answering(monkeypatch, given(declined), given(marker(CLIENT)))
    only_turn(path)
    run()
    assert not calls and pending(state) == 0
    append(path, user("Shared later", CLIENT), hook_record(CLIENT), final_answer("Shared reply"))
    run()
    assert contents(calls) == ["Shared later", "Shared reply"]


def test_first_company_used_only_by_a_subagent_can_save_at_the_first_stop(tmp_path, monkeypatch):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    asked = answering(monkeypatch, given(marker(CLIENT)))
    only_turn(path, contexts=())
    subagent_transcript(path, subagent_call("child", 497))
    run()
    assert [request["session"] for request in asked] == [SESSION]
    assert contents(calls) == ["First question", "Only reply"]


@pytest.mark.parametrize("second_company", [497, 529])
def test_held_turn_waits_for_the_subagents_last_complete_record(
    tmp_path, monkeypatch, second_company
):
    path, _cfg, _state, calls, run = setup(tmp_path, monkeypatch, CLIENT)
    proof(tmp_path, CLIENT)
    asked = answering(monkeypatch, given(marker(CLIENT)))
    only_turn(path, contexts=())
    subagent_transcript(
        path,
        subagent_call("first", 497),
        json.dumps(subagent_call("second", second_company)).encode(),
    )
    run()
    assert not asked and not calls
    subagent_transcript(path, b"\n")
    run()
    assert len(asked) == (1 if second_company == 497 else 0)
    assert contents(calls) == (["First question", "Only reply"] if second_company == 497 else [])
