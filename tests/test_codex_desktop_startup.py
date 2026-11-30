"""Codex Desktop reports its open page before the capture hook starts."""

import conversation_capture as capture
import pytest
from test_conversation_capture import SESSION, append, assistant, events, hook_record, setup, user

PAGE_KIND = "additional_content.codex_apps_open_page"
EMPTY_PAGE = {
    "type": "input_text",
    "text": '<external_codex_apps_open_page>{"page_id":null}</external_codex_apps_open_page>',
}
SELECTED_PAGE = {**EMPTY_PAGE, "text": EMPTY_PAGE["text"].replace("null", '"page-1"')}


def page_record(kinds, content):
    return {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": "user",
            "content": content,
            "internal_chat_message_metadata_passthrough": {"content_item_kinds": kinds},
        },
    }


DESKTOP_PROMPT = {
    "type": "event_msg",
    "payload": {
        "type": "item_completed",
        "thread_id": SESSION,
        "turn_id": "desktop-turn",
        "item": {"type": "UserMessage", "content": [{"type": "text", "text": "First question"}]},
    },
}


@pytest.mark.parametrize(
    "content",
    [
        pytest.param([EMPTY_PAGE], id="no-page"),
        pytest.param([SELECTED_PAGE], id="selected-page"),
        pytest.param([EMPTY_PAGE, SELECTED_PAGE], id="several-items"),
        pytest.param([{"type": "input_text", "text": "unknown"}], id="unrecognised-text"),
    ],
)
@pytest.mark.parametrize("before_start", [True, False])
def test_injected_page_context_permits_first_desktop_turn(
    tmp_path, monkeypatch, content, before_start
):
    # Codex's label, not the page text, says who wrote it. A page opened later
    # never stopped saving either.
    record = page_record([PAGE_KIND], content)
    path, _, _, calls, run = setup(tmp_path, monkeypatch, prior=[record] if before_start else [])
    if not before_start:
        append(path, record)
    append(path, DESKTOP_PROMPT, hook_record(turn="desktop-turn"), assistant("First answer"))
    run("Stop")
    assert [(event["kind"], event["content"]) for event in events(calls)] == [
        ("user", "First question"),
        ("assistant", "First answer"),
    ]


@pytest.mark.parametrize(
    "prior",
    [
        pytest.param([page_record(["user.text"], [EMPTY_PAGE])], id="typed-text"),
        pytest.param([page_record([PAGE_KIND, "user.text"], [EMPTY_PAGE])], id="partly-typed"),
        pytest.param([page_record([], [EMPTY_PAGE])], id="unlabelled"),
        pytest.param([page_record([PAGE_KIND], [EMPTY_PAGE]), user("Prior work")], id="prior-turn"),
    ],
)
def test_typed_or_unlabelled_content_before_start_is_prior_history(tmp_path, monkeypatch, prior):
    path, _, state, calls, run = setup(tmp_path, monkeypatch, prior=prior)
    append(path, user(), hook_record(), assistant())
    run("Stop")
    assert not events(calls)
    assert capture.spool_status(state, "codex", SESSION)["blocked_reason"] == "unproven_history"
