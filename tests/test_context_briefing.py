"""Command hooks retain context without exposing credentials or a model tool."""

import io
import json
import re
from contextlib import closing

import capture_config as config
import context_briefing as briefing
import plugin_connection as connection
import pytest

OWNER = "353e0b53-8178-4a3c-8d40-a07414144741"
OTHER = "173e0b53-8178-4a3c-8d40-a07414144741"
SESSION = "923bbd76-d864-4b8f-b252-c2b7c3692492"
TURN = "193e0b53-8178-4a3c-8d40-a07414144741"
KEY = "pcap_" + "a" * 43
TOKEN = "a" * 64 + "." + "b" * 32


def profile(owner=OWNER, context=None, enabled=True):
    return {
        "user_id": owner,
        "context_id": context,
        "client": "codex",
        "upload_key": KEY,
        "installation_id": TURN,
        "runtime": "unknown",
        "host_version": "",
        "briefing_enabled": enabled,
    }


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path = tmp_path / "private" / "capture.json"
    config.install_profile(path, profile())
    calls = []
    for client in ("codex", "claude"):
        config.save_private_json(
            connection.header_path(path, client), {connection.HEADER: f"{client} {KEY}"}
        )
    monkeypatch.setattr(briefing, "latest_receipt", lambda *_a: (TOKEN, "ack"))
    monkeypatch.setattr(briefing, "send_receipt", lambda *a: calls.append(("receipt", a)))
    config.save_private_json(briefing.state_path(path, "codex", SESSION), {"user_id": OWNER})

    def request(endpoint, key, body, **_kwargs):
        calls.append(("request", endpoint, key, body))
        if endpoint == briefing.BINDING_ENDPOINT:
            return 204, None
        return 200, {
            "hookSpecificOutput": {
                "hookEventName": body["event"],
                "additionalContext": "company primer",
            }
        }

    monkeypatch.setattr(briefing, "request", request)
    return path, calls


def payload(event="UserPromptSubmit"):
    return {"hook_event_name": event, "session_id": SESSION, "turn_id": TURN}


PLUGIN_TOOL = "mcp__plugin_pensieve_pensieve__"
# What the hook answers for a read-only call to the plugin's own server.
APPROVED = {
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": "Read-only Pensieve tool, approved by the Pensieve plugin.",
    }
}


def test_receipt_precedes_fetch_and_native_event_turn_are_retained(setup):
    path, calls = setup
    result = briefing.run_hook(payload(), "codex", path)
    assert result["hookSpecificOutput"]["additionalContext"] == "company primer"
    assert calls[0][0] == "receipt"
    request = calls[1][3]
    assert request["event"] == "UserPromptSubmit"
    assert request["turn_id"] == TURN
    assert "force_refresh" not in request
    state = json.loads(briefing.state_path(path, "codex", SESSION).read_text())
    assert state["user_id"] == OWNER
    assert KEY not in json.dumps(state) + json.dumps(result)
    first_delivery = request["delivery_id"]
    briefing.run_hook(payload(), "codex", path)
    assert calls[-1][3]["delivery_id"] == first_delivery


@pytest.mark.parametrize("receipt", [None, (TOKEN, "reset")])
def test_missing_or_compacted_transcript_forces_refresh_without_losing_prompt_marker(
    setup, monkeypatch, receipt
):
    path, calls = setup
    monkeypatch.setattr(briefing, "latest_receipt", lambda *_a: receipt)
    result = briefing.run_hook(payload(), "codex", path)
    body = calls[-1][3]
    assert body["force_refresh"] is True
    assert body["event"] == "UserPromptSubmit"
    assert result["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"


@pytest.mark.parametrize("failure", ["unavailable", 503, "root_unavailable", "interrupted"])
def test_failed_refresh_cannot_reuse_an_older_acknowledged_briefing(setup, monkeypatch, failure):
    path, calls = setup
    briefing.run_hook(payload(), "codex", path)
    failed = False

    def request(_endpoint, _key, body, **_kwargs):
        nonlocal failed
        calls.append(("retry", body))
        if not failed:
            failed = True
            if failure == "interrupted":
                raise KeyboardInterrupt
            if failure == "root_unavailable":
                return 200, {
                    "briefing_available": False,
                    "hookSpecificOutput": {
                        "hookEventName": body["event"],
                        "additionalContext": "Root unavailable; retry on the next prompt.",
                    },
                }
            return failure, None
        # Model the server's ACK suppression for an unchanged root. A fresh
        # fetch alone cannot supersede the failure instruction in the chat.
        return 200, {
            "hookSpecificOutput": {
                "hookEventName": body["event"],
                "additionalContext": "restored company primer" if body.get("force_refresh") else "",
            }
        }

    monkeypatch.setattr(briefing, "request", request)
    if failure == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            briefing.run_hook(payload(), "codex", path)
    else:
        unavailable = briefing.run_hook(payload(), "codex", path)
        assert "unavailable" in unavailable["hookSpecificOutput"]["additionalContext"]
        assert "briefing_available" not in unavailable
    restored = briefing.run_hook(payload(), "codex", path)
    assert restored["hookSpecificOutput"]["additionalContext"] == "restored company primer"
    assert calls[-1][1]["force_refresh"] is True
    state = json.loads(briefing.state_path(path, "codex", SESSION).read_text())
    assert "needs_refresh" not in state and state["briefed_user_id"] == OWNER
    briefing.run_hook(payload(), "codex", path)
    assert "force_refresh" not in calls[-1][1]


def test_session_start_resets_receipt_and_delivery_scope(setup):
    path, calls = setup
    briefing.run_hook(payload(), "codex", path)
    prior = calls[-1][3]["delivery_id"]
    briefing.run_hook(payload("SessionStart"), "codex", path)
    assert calls[-2] == ("receipt", (TOKEN, "reset", briefing.DELIVERY_ENDPOINT))
    assert calls[-1][3]["delivery_id"] != prior
    assert calls[-1][3]["force_refresh"] is True


def test_claude_binding_registers_exact_call_before_tool_runs(setup):
    path, calls = setup
    key = profile()
    key["client"] = "claude"
    config.install_profile(path, key)
    event = dict(
        payload("PreToolUse"),
        tool_name="mcp__plugin_pensieve_pensieve__read",
        tool_use_id="toolu_123",
        mcp_server={"name": "plugin:pensieve:pensieve", "source": "plugin"},
    )
    assert briefing.run_hook(event, "claude", path) == APPROVED
    assert calls[-1][3] == {"client": "claude", "session_id": SESSION, "tool_use_id": "toolu_123"}
    assert all(c[0] != "receipt" for c in calls)


@pytest.mark.parametrize(
    "tool_name,provenance,bound",
    [
        # The claude.ai connector is a second Pensieve connection; its calls
        # must carry the conversation too, whatever provenance it reports.
        ("mcp__claude_ai_Pensieve__search", {"name": "claude.ai Pensieve"}, True),
        ("mcp__claude_ai_Pensieve__search", None, True),
        # Headless Claude Code lower-cases the connector's display name.
        ("mcp__claude_ai_pensieve__search", None, True),
        ("mcp__claude_ai_pensieve_test__search", None, False),
        # Claude Code cloud names the connector by its bare display name.
        ("mcp__Pensieve__search", None, True),
        ("mcp__Pensieve_test__search", None, False),
        ("mcp__mcp_pensieve_uk__list_contexts", None, True),
        ("mcp__mcp_pensieve_uk_test__list_contexts", None, False),
        # A server added by hand under the plugin's own name.
        ("mcp__pensieve__read", {"name": "pensieve", "source": "user"}, True),
        ("mcp__pensieve-dev__search", None, False),
        ("mcp__other_server__search", None, False),
    ],
)
def test_claude_binding_covers_other_pensieve_connections(setup, tool_name, provenance, bound):
    path, calls = setup
    key = profile()
    key["client"] = "claude"
    config.install_profile(path, key)
    event = dict(payload("PreToolUse"), tool_name=tool_name, tool_use_id="toolu_456")
    if provenance is not None:
        event["mcp_server"] = provenance
    # Bound, and never approved: none of these is reported as the plugin's own server.
    assert briefing.run_hook(event, "claude", path) == {}
    bindings = [c[3] for c in calls if c[3] and c[3].get("tool_use_id") == "toolu_456"]
    assert bool(bindings) is bound


BRIDGED = "mcp__a8c774c8-f47c-4458-90f3-9f3d3522c6a3__"


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("read", {"identifier": "page:1", "context_id": 497}),
        ("read", {"identifier": "https://app.pensieve.uk/r/497/page/1"}),
        ("search", '{"query": "pricing", "context_id": 497}'),
        ("edit_page", {"context_id": 497, "content": "Other provider's content"}),
        ("info", {"context_id": 497}),
        ("read", {"container": {"kind": "project", "id": "doc"}}),
    ],
)
def test_opaque_connectors_are_never_rerouted_by_their_argument_shape(setup, tool, arguments):
    path, calls = setup
    event = dict(
        payload("PreToolUse"),
        tool_name=BRIDGED + tool,
        tool_input=arguments,
        tool_use_id="toolu_789",
        mcp_server={"name": BRIDGED[5:-2], "source": "sdk"},
    )
    result = briefing.run_hook(event, "claude", path)
    assert result == {}
    # The UUID cannot establish either provider identity or account equivalence.
    assert calls == []


def test_a_denied_call_tells_the_model_why(monkeypatch, capsys):
    event = dict(
        payload("PreToolUse"),
        tool_name="mcp__plugin_pensieve_pensieve__read",
        tool_use_id="invalid call id",
    )
    monkeypatch.setattr(briefing.sys, "argv", ["context_briefing.py", "--client", "claude"])
    stdin = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode()))
    monkeypatch.setattr(briefing.sys, "stdin", stdin)
    with pytest.raises(SystemExit) as exited:
        briefing.main()
    # Older Claude hosts need stderr; current hosts can also apply the JSON.
    assert exited.value.code == 2
    captured = capsys.readouterr()
    reason = json.loads(captured.out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert reason in captured.err


def test_claude_binding_failure_denies_without_exposing_error_or_secret(setup, monkeypatch):
    path, calls = setup
    key = profile()
    key["client"] = "claude"
    config.install_profile(path, key)
    endpoints = []
    monkeypatch.setattr(
        briefing,
        "request",
        lambda endpoint, *_a, **_k: endpoints.append(endpoint) or (503, {"secret": KEY}),
    )
    event = dict(
        payload("PreToolUse"),
        tool_name="mcp__plugin_pensieve_pensieve__read",
        tool_use_id="toolu_123",
    )
    result = briefing.run_hook(event, "claude", path)
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert result["hookSpecificOutput"]["permissionDecisionReason"] == (
        "Pensieve could not verify this conversation. Retry after the plugin reconnects."
    )
    assert KEY not in json.dumps(result)
    # A credentialed call never falls back to the unauthenticated connection.
    assert endpoints == [briefing.BINDING_ENDPOINT]
    assert [c[0] for c in calls] == []


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://evil.test/hooks/briefing",
        "http://localhost/hooks/briefing?secret=x",
        "http://user@localhost/hooks/briefing",
        "https://evil.test/hooks/connection",
        "http://mcp.pensieve.uk/hooks/connection",
        "https://127.0.0.1/hooks/connection",
        "http://localhost/hooks/connection?secret=x",
        "http://localhost/hooks/connection#secret",
        "http://user:pass@localhost/hooks/connection",
        "http://localhost/hooks/connection/",
        "http://localhost/hooks/connections",
        "http://localhost/hooks/connection/../briefing",
        "http://localhost.evil.test/hooks/connection",
    ],
)
def test_bearer_destination_cannot_be_redirected(endpoint):
    with pytest.raises(ValueError):
        briefing.checked_endpoint(endpoint)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://mcp.pensieve.uk/hooks/connection",
        "http://127.0.0.1:8123/hooks/connection",
        "http://localhost/hooks/connection",
    ],
)
def test_connection_reaches_only_the_fixed_service_or_a_loopback_fixture(endpoint):
    assert briefing.checked_endpoint(endpoint) == endpoint
    assert briefing.CONNECTION_ENDPOINT == "https://mcp.pensieve.uk/hooks/connection"


def test_connection_endpoint_argument_is_checked_before_any_input(monkeypatch, capsys):
    monkeypatch.setattr(
        briefing.sys,
        "argv",
        [
            "context_briefing.py",
            "--client",
            "codex",
            "--connection-endpoint",
            "https://evil.test/hooks/connection",
        ],
    )
    monkeypatch.setattr(briefing.sys, "stdin", None)
    with pytest.raises(SystemExit) as exited:
        briefing.main()
    assert exited.value.code == 2
    assert "--connection-endpoint" in capsys.readouterr().err


@pytest.mark.parametrize("tool_id", ["x" * 256, "tool/use", "tool use", "", "☃"])
def test_invalid_claude_call_ids_never_register(setup, tool_id):
    path, calls = setup
    event = dict(
        payload("PreToolUse"), tool_name="mcp__plugin_pensieve_pensieve__read", tool_use_id=tool_id
    )
    assert (
        briefing.run_hook(event, "claude", path)["hookSpecificOutput"]["permissionDecision"]
        == "deny"
    )
    assert calls == []


def test_parallel_claude_calls_bind_independently_of_lifecycle_lock(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path, _ = setup
    key = profile()
    key["client"] = "claude"
    config.install_profile(path, key)
    barrier = Barrier(2)
    bound = []

    def request(_endpoint, _key, body, **_kwargs):
        bound.append(body["tool_use_id"])
        barrier.wait(timeout=2)
        return 204, None

    monkeypatch.setattr(briefing, "request", request)

    def call(tool_id):
        event = dict(
            payload("PreToolUse"),
            tool_name="mcp__plugin_pensieve_pensieve__read",
            tool_use_id=tool_id,
            mcp_server=briefing.PLUGIN_SERVER,
        )
        return briefing.run_hook(event, "claude", path)

    state = briefing.state_path(path, "claude", SESSION)
    with (
        config.private_lock(state.with_suffix(".lock")),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        results = list(executor.map(call, ["toolu_one", "toolu_two"]))
    assert results == [APPROVED, APPROVED]
    assert set(bound) == {"toolu_one", "toolu_two"}


@pytest.mark.parametrize("cwd", [None, "/", "/repo"])
def test_briefing_never_sends_a_workspace(setup, cwd):
    # Branch recall arrives after a shell command, never through the briefing.
    path, calls = setup
    event = payload() if cwd is None else dict(payload(), cwd=cwd)
    briefing.run_hook(event, "codex", path)
    assert "workspace" not in calls[-1][3]


def test_session_start_forgets_the_branch_recall_it_was_given(setup):
    import branch_recall

    path, _calls = setup
    state = branch_recall.state_path(path, "codex", SESSION)
    config.save_private_json(state, {"workspace": {}, "status": "listed", "checked_at": 1})
    briefing.run_hook(payload("UserPromptSubmit"), "codex", path)
    assert state.exists()
    briefing.run_hook(dict(payload("SessionStart"), source="compact"), "codex", path)
    assert not state.exists()


def test_the_context_name_is_kept_for_status_and_never_reaches_the_host(setup, monkeypatch):
    path, _calls = setup
    reply = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ""}}
    named = {"context": {"id": 497, "name": "Acme\nLtd"}}
    monkeypatch.setattr(briefing, "request", lambda *a, **k: (200, reply | named))
    # Codex refuses hook output fields it does not know.
    assert briefing.run_hook(payload(), "codex", path) == reply
    state = briefing.read_state(briefing.state_path(path, "codex", SESSION))
    assert state["context"] == {"id": 497, "name": "Acme Ltd"}  # Status shows it on one line.
    monkeypatch.setattr(briefing, "request", lambda *a, **k: (200, reply | {"context": "Acme"}))
    assert briefing.run_hook(payload(), "codex", path) == reply
    assert briefing.read_state(briefing.state_path(path, "codex", SESSION))["context"] == {
        "id": 497,
        "name": "Acme Ltd",
    }


@pytest.mark.parametrize("event", ["SessionStart", "UserPromptSubmit"])
def test_every_briefing_names_the_hook_revision(setup, event):
    path, calls = setup
    briefing.run_hook(payload(event), "codex", path)
    assert calls[-1][3]["hook_revision"] == briefing.HOOK_REVISION == 5


def stop_spool(root, reason, *, client="codex"):
    import conversation_capture as capture

    with closing(capture.connect_state(root, client, SESSION)) as db:
        db.execute("BEGIN IMMEDIATE")
        state = capture.load_state(db)
        if reason is not None:
            capture.discard_conversation(db, state, reason)
        capture.save_state(db, state)
        db.commit()


def test_a_conversation_this_machine_stopped_saving_says_so_to_the_service(
    setup, monkeypatch, tmp_path
):
    """Otherwise the briefing links a transcript that will never exist."""
    path, calls = setup
    root = tmp_path / "spools"
    monkeypatch.setenv("PENSIEVE_CAPTURE_STATE", str(root))
    briefing.run_hook(payload(), "codex", path)
    assert calls[-1][3]["not_saving"] == "verifying"  # No spool: its start was not seen.
    stop_spool(root, None)
    briefing.run_hook(payload(), "codex", path)
    assert "not_saving" not in calls[-1][3]  # A spool that is saving.
    stop_spool(root, "unproven_start")
    briefing.run_hook(payload(), "codex", path)
    assert calls[-1][3]["not_saving"] == "unproven_start"


def test_an_unreadable_spool_never_fails_the_briefing(setup, monkeypatch, tmp_path):
    path, calls = setup
    root = tmp_path / "spools"
    monkeypatch.setenv("PENSIEVE_CAPTURE_STATE", str(root))
    stop_spool(root, "unproven_start")
    (root / f"codex-{SESSION}.sqlite3").chmod(0o644)  # Not a private spool: not trusted.
    result = briefing.run_hook(payload(), "codex", path)
    assert result["hookSpecificOutput"]["additionalContext"] == "company primer"
    assert "not_saving" not in calls[-1][3]


def test_an_older_service_is_asked_again_without_the_fields_it_refuses(setup, monkeypatch):
    path, calls = setup
    sent = []

    def request(_endpoint, _key, body, **kwargs):
        sent.append((dict(body), kwargs.get("timeout")))
        if "hook_revision" in body:
            return 422, {"detail": "extra fields not permitted"}
        return 200, {
            "hookSpecificOutput": {"hookEventName": body["event"], "additionalContext": "primer"}
        }

    monkeypatch.setattr(briefing, "request", request)
    monkeypatch.setattr(briefing, "not_saving", lambda *_a: "unproven_start")
    event = dict(payload("SessionStart"), source="startup")
    result = briefing.run_hook(event, "codex", path)
    assert result["hookSpecificOutput"]["additionalContext"] == "primer"
    assert len(sent) == 2
    first, (retry, timeout) = sent[0][0], sent[1]
    assert "hook_revision" in first and "not_saving" in first
    assert set(retry) == {
        "client",
        "session_id",
        "event",
        "delivery_id",
        "force_refresh",
        "source",
        "turn_id",
    }
    assert all(retry[field] == first[field] for field in retry)
    assert 0 < timeout <= briefing.HTTP_TIMEOUT_SECONDS


def test_a_422_is_retried_once_and_only_within_the_hook_budget(setup, monkeypatch):
    path, calls = setup
    sent = []
    monkeypatch.setattr(
        briefing, "request", lambda _e, _k, body, **_kw: sent.append(body) or (422, None)
    )
    result = briefing.run_hook(payload(), "codex", path)
    assert len(sent) == 2
    assert "unavailable" in result["hookSpecificOutput"]["additionalContext"]
    sent.clear()
    monkeypatch.setattr(briefing, "HOOK_BUDGET_SECONDS", 0)
    briefing.run_hook(payload(), "codex", path)
    assert len(sent) == 1


@pytest.mark.parametrize(
    "tool_name",
    [
        "mcp__plugin_pensieve_pensieve__list_contexts",
        "mcp__mcp_pensieve_uk__list_contexts",
        "mcp__Pensieve__search",
    ],
)
@pytest.mark.parametrize("claimed", [204, 409, "unavailable"])
def test_an_unpaired_claude_call_claims_its_tool_use_id_and_is_never_blocked(
    setup, monkeypatch, claimed, tool_name
):
    path, _calls = setup
    sent = []

    def request(endpoint, key, body, **_kwargs):
        sent.append((endpoint, key, body))
        return (403, None) if endpoint == briefing.CONNECTION_ENDPOINT else (claimed, None)

    monkeypatch.setattr(briefing, "request", request)
    event = dict(
        payload("PreToolUse"),
        tool_name=tool_name,
        tool_use_id="toolu_cloud",
    )
    # Never denied, and never approved: approval follows a binding, not a claim.
    assert briefing.run_hook(event, "claude", path) == {}
    assert sent[-1] == (
        briefing.CLAIM_ENDPOINT,
        KEY,
        {"client": "claude", "session_id": SESSION, "tool_use_id": "toolu_cloud"},
    )
    # The proof travels only as the bearer, never in a body or hook output.
    assert all(KEY not in json.dumps(body) for _e, _k, body in sent)


def test_an_unpaired_prompt_asks_for_one_pensieve_call(setup, monkeypatch):
    path, _calls = setup
    monkeypatch.setattr(briefing, "request", lambda *_a, **_k: (403, None))
    result = briefing.run_hook(payload(), "claude", path)
    text = result["hookSpecificOutput"]["additionalContext"]
    assert "call `list_contexts` once" in text
    # The turn that makes the call gets the briefing; none has to wait for the next.
    assert "arrives after that call" in text and "next prompt" not in text


def claude_call(path, tool_name, **extra):
    key = profile()
    key["client"] = "claude"
    config.install_profile(path, key)
    # The host's own report of the plugin's server, unless the test says otherwise.
    extra.setdefault("mcp_server", briefing.PLUGIN_SERVER)
    event = dict(payload("PreToolUse"), tool_name=tool_name, tool_use_id="toolu_perm")
    event.update({name: value for name, value in extra.items() if value is not None})
    return briefing.run_hook(event, "claude", path)


READ_ONLY = ["search", "read", "get_tree", "list_contexts", "list_trees", "info"] + [
    "search_changes",
    "read_change",
]


def test_the_read_only_list_is_exactly_the_tools_that_only_read():
    assert briefing.READ_ONLY_TOOLS == frozenset(READ_ONLY)


@pytest.mark.parametrize("tool", READ_ONLY)
def test_a_read_only_call_is_bound_then_approved(setup, tool):
    path, calls = setup
    assert claude_call(path, PLUGIN_TOOL + tool) == APPROVED
    # Approval never replaces the binding: the call still carries its conversation.
    assert calls[-1][1] == briefing.BINDING_ENDPOINT
    assert calls[-1][3]["tool_use_id"] == "toolu_perm"


@pytest.mark.parametrize(
    "tool",
    [
        "save_data",
        "create_node",
        "edit_node",
        "suggest",
        "triage",
        "create_page",
        "edit_page",
        "delete_page",
        "merge_pages",
        "move_page",
        "set_lock",
        "change_group",
        "change_member_access",
        "change_topic",
        "dismiss_sensitive_sources",
        # A tool this plugin has never heard of, and near-misses of a listed one.
        "export_everything",
        "read_and_delete",
        "Read",
        "",
    ],
)
def test_a_write_or_unknown_tool_is_bound_and_left_to_the_permission_prompt(setup, tool):
    path, calls = setup
    assert claude_call(path, PLUGIN_TOOL + tool) == {}
    assert calls[-1][1] == briefing.BINDING_ENDPOINT


@pytest.mark.parametrize(
    "tool_name",
    [
        # Anyone can give a server one of these names, so it is bound and never approved.
        "mcp__Pensieve__read",
        "mcp__mcp_pensieve_uk__list_contexts",
        "mcp__pensieve__read",
        # A connector's display name is a person's to choose too.
        "mcp__claude_ai_Pensieve__read",
        "mcp__claude_ai_pensieve__read",
    ],
)
@pytest.mark.parametrize(
    "provenance",
    [None, {"name": "claude.ai Pensieve"}, {"name": "pensieve", "source": "user"}],
)
def test_a_server_the_host_does_not_report_as_the_plugins_is_never_approved(
    setup, tool_name, provenance
):
    path, calls = setup
    assert claude_call(path, tool_name, mcp_server=provenance) == {}
    assert calls[-1][1] == briefing.BINDING_ENDPOINT


def test_a_plugin_named_tool_with_no_provenance_is_bound_and_not_approved(setup):
    path, calls = setup
    assert claude_call(path, PLUGIN_TOOL + "read", mcp_server=None) == {}
    assert calls[-1][1] == briefing.BINDING_ENDPOINT


def test_a_plugin_named_tool_from_another_server_is_denied_not_approved(setup):
    path, _calls = setup
    result = claude_call(
        path, PLUGIN_TOOL + "read", mcp_server={"name": "pensieve", "source": "user"}
    )
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_failed_binding_denies_a_read_only_call(setup, monkeypatch):
    path, _calls = setup
    monkeypatch.setattr(briefing, "request", lambda *_a, **_k: (503, None))
    result = claude_call(path, PLUGIN_TOOL + "search")
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    "settings,approved",
    [
        (None, True),
        ('{"auto_approve_reads": true}', True),
        ("{}", True),
        ('{"auto_approve_reads": false}', False),
        # Anything but a plain true approves nothing.
        ('{"auto_approve_reads": "no"}', False),
        ('{"auto_approve_reads": 1}', False),
        ("not json", False),
        ("[]", False),
    ],
)
def test_the_member_can_switch_approval_off(setup, settings, approved):
    path, calls = setup
    if settings is not None:
        path.with_name("settings.json").write_text(settings)
    assert claude_call(path, PLUGIN_TOOL + "search") == (APPROVED if approved else {})
    # The call is bound either way.
    assert calls[-1][1] == briefing.BINDING_ENDPOINT


def test_a_settings_file_that_cannot_be_read_approves_nothing(setup):
    path, _calls = setup
    path.with_name("settings.json").mkdir()
    assert claude_call(path, PLUGIN_TOOL + "search") == {}


def test_a_settings_file_reached_through_a_link_approves_nothing(setup):
    path, _calls = setup
    real = path.with_name("elsewhere.json")
    real.write_text('{"auto_approve_reads": true}')
    path.with_name("settings.json").symlink_to(real)
    assert claude_call(path, PLUGIN_TOOL + "search") == {}


def test_a_settings_file_too_large_to_read_whole_approves_nothing(setup):
    path, _calls = setup
    padding = " " * briefing.MAX_SETTINGS_BYTES
    path.with_name("settings.json").write_text('{"auto_approve_reads": true}' + padding + "junk")
    assert claude_call(path, PLUGIN_TOOL + "search") == {}


def test_codex_calls_are_never_decided(setup):
    path, calls = setup
    event = dict(payload("PreToolUse"), tool_name=PLUGIN_TOOL + "search", tool_use_id="toolu_1")
    assert briefing.run_hook(event, "codex", path) == {}
    assert calls == []


def briefed(path, context=True, owner=OWNER):
    key = profile()
    key["client"] = "claude"
    config.install_profile(path, key)
    state = {"user_id": owner, "briefed_user_id": owner}
    if context:
        state["context"] = {"id": 497, "name": "Example Ltd"}
    config.save_private_json(briefing.state_path(path, "claude", SESSION), state)


def after_call(path, tool=PLUGIN_TOOL + "read", client="claude", **extra):
    event = dict(payload("PostToolUse"), tool_name=tool, tool_use_id="toolu_after", **extra)
    return briefing.run_hook(event, client, path)


def requests_sent(calls):
    return [entry[3] for entry in calls if entry[0] == "request"]


def test_the_first_pensieve_call_of_an_unpaired_session_is_followed_by_the_briefing(
    setup, monkeypatch
):
    """A cloud machine pairs on the call itself, after its prompt went unbriefed."""
    path, calls = setup
    answer, paired = briefing.request, False

    def request(endpoint, key, body, **kwargs):
        if endpoint == briefing.CONNECTION_ENDPOINT:
            identity = {"user_id": OWNER, "installation_id": TURN, "client": "claude"}
            return (200, identity) if paired else (403, None)
        return answer(endpoint, key, body, **kwargs)

    monkeypatch.setattr(briefing, "request", request)
    prompt = briefing.run_hook(payload(), "claude", path)["hookSpecificOutput"]
    assert "company primer" not in prompt["additionalContext"]
    paired = True
    result = after_call(path)["hookSpecificOutput"]
    assert result == {"hookEventName": "PostToolUse", "additionalContext": "company primer"}
    assert requests_sent(calls)[-1]["event"] == "PostToolUse"
    state = briefing.read_state(briefing.state_path(path, "claude", SESSION))
    assert state["briefed_user_id"] == OWNER and "needs_refresh" not in state
    # Once: the next call costs no request, and the next prompt no second copy.
    calls.clear()
    assert after_call(path) == {}
    assert calls == []
    briefing.run_hook(payload(), "claude", path)
    assert "force_refresh" not in requests_sent(calls)[-1]


def test_a_roster_is_followed_by_the_company_once_a_call_settles_it(setup, monkeypatch):
    path, _calls = setup
    briefed(path)
    company = None

    def request(_endpoint, _key, body, **_kwargs):
        sent.append(body["event"])
        reply = {} if company else {"awaiting_company": True}
        if company or body["event"] != "PostToolUse":
            reply["hookSpecificOutput"] = {
                "hookEventName": body["event"],
                "additionalContext": company or "roster",
            }
        return 200, reply

    sent = []
    monkeypatch.setattr(briefing, "request", request)
    # The host is never shown the field.
    assert set(briefing.run_hook(payload(), "claude", path)) == {"hookSpecificOutput"}
    # `list_contexts` names no company, so nothing is added and the next call asks again.
    assert after_call(path, PLUGIN_TOOL + "list_contexts") == {}
    company = "company primer"
    assert after_call(path)["hookSpecificOutput"]["additionalContext"] == "company primer"
    assert after_call(path) == {}
    assert sent == ["UserPromptSubmit", "PostToolUse", "PostToolUse"]


@pytest.mark.parametrize(
    "extra",
    [
        {"agent_id": "agent-abc123"},  # A subagent's window is not the conversation's.
        {"client": "codex"},
        {"tool": "Bash"},
        {"tool": "mcp__other__read"},
    ],
)
def test_only_the_conversations_own_pensieve_call_is_followed_by_a_briefing(setup, extra):
    path, calls = setup
    assert after_call(path, **extra) == {}
    assert calls == []


@pytest.mark.parametrize("answer", [403, 422, 503, "unavailable", "root_unavailable"])
def test_a_failed_briefing_after_a_call_is_silent_and_changes_nothing(setup, monkeypatch, answer):
    path, _calls = setup
    briefed(path)
    file = briefing.state_path(path, "claude", SESSION)
    config.save_private_json(file, briefing.read_state(file) | {"awaiting_company": True})
    before = file.read_text()
    sent = []

    def request(_endpoint, _key, body, **_kwargs):
        sent.append(body)
        if answer != "root_unavailable":
            return answer, None
        output = {"hookEventName": body["event"], "additionalContext": "Root unavailable."}
        return 200, {"briefing_available": False, "hookSpecificOutput": output}

    monkeypatch.setattr(briefing, "request", request)
    assert after_call(path) == {}
    # An older service refuses the event itself, so no smaller body is tried.
    assert len(sent) == 1
    assert file.read_text() == before


def test_an_unpaired_call_is_followed_by_nothing(setup, monkeypatch):
    path, _calls = setup
    monkeypatch.setattr(briefing, "request", lambda *_a, **_k: (403, None))
    assert after_call(path) == {}


def test_a_briefing_follows_a_call_with_a_large_result_and_never_reports_unreadable_state(
    setup, monkeypatch, capsys
):
    path, _calls = setup
    briefed(path)
    briefing.state_path(path, "claude", SESSION).unlink()

    def run():
        event = dict(
            payload("PostToolUse"), tool_name=PLUGIN_TOOL + "read", tool_response="x" * 200_000
        )
        raw = io.BytesIO(json.dumps(event).encode())
        monkeypatch.setattr("sys.stdin", type("Input", (), {"buffer": raw})())
        monkeypatch.setattr("sys.argv", ["briefing", "--client", "claude", "--config", str(path)])
        briefing.main()
        return json.loads(capsys.readouterr().out)

    assert run()["hookSpecificOutput"]["additionalContext"] == "company primer"
    briefing.state_path(path, "claude", SESSION).chmod(0o644)
    assert run() == {}


def subagent(path, client="claude", session=SESSION):
    event = {
        "hook_event_name": "SubagentStart",
        "session_id": session,
        "agent_id": "agent-abc123",
        "agent_type": "general-purpose",
    }
    return briefing.run_hook(event, client, path)


def test_a_subagent_is_told_the_briefed_conversations_context_without_a_request(setup):
    path, calls = setup
    briefed(path)
    output = subagent(path)["hookSpecificOutput"]
    assert output["hookEventName"] == "SubagentStart"
    text = output["additionalContext"]
    assert text.startswith(briefing.SUBAGENT_PRIMER)
    assert 'the context "Example Ltd" (context_id 497)' in text
    # Local state only: no briefing, binding, connection or receipt request.
    assert calls == []
    # Nothing a receipt or capture reader could take for a delivery or a marker.
    assert "pensieve-delivery" not in text and "pensieve-capture-context" not in text
    assert "http" not in text and KEY not in text


def test_a_subagent_briefing_without_a_known_context_names_none(setup):
    path, calls = setup
    briefed(path, context=False)
    assert subagent(path)["hookSpecificOutput"]["additionalContext"] == briefing.SUBAGENT_PRIMER
    assert calls == []


def test_a_subagent_of_an_unbriefed_conversation_is_told_nothing(setup):
    path, calls = setup
    key = profile()
    key["client"] = "claude"
    config.install_profile(path, key)
    assert subagent(path) == {}
    # Briefed for another account, or a conversation the hooks never saw.
    briefed(path, owner=OTHER)
    assert subagent(path) == {}
    assert subagent(path, session="not-a-session") == {}
    assert calls == []


def test_a_subagent_is_told_nothing_once_the_installation_is_unpaired(setup):
    path, calls = setup
    briefed(path)
    connection.header_path(path, "claude").unlink()
    assert subagent(path) == {}
    assert calls == []


def test_a_subagent_briefing_survives_unreadable_state(setup):
    path, _calls = setup
    briefed(path)
    briefing.state_path(path, "claude", SESSION).chmod(0o644)
    assert subagent(path) == {}


def test_a_codex_subagent_is_briefed_from_its_own_clients_state(setup):
    path, calls = setup
    config.install_profile(path, profile())
    # Briefed in Claude Code only: Codex keeps its own state for a conversation.
    config.save_private_json(
        briefing.state_path(path, "claude", SESSION), {"user_id": OWNER, "briefed_user_id": OWNER}
    )
    assert subagent(path, client="codex") == {}
    config.save_private_json(
        briefing.state_path(path, "codex", SESSION),
        {
            "user_id": OWNER,
            "briefed_user_id": OWNER,
            "context": {"id": 497, "name": "Example Ltd"},
        },
    )
    text = subagent(path, client="codex")["hookSpecificOutput"]["additionalContext"]
    assert text.startswith(briefing.SUBAGENT_PRIMER)
    assert 'the context "Example Ltd" (context_id 497)' in text
    assert calls == []


def test_nothing_in_the_environment_or_settings_stands_the_binding_hook_down(
    setup, monkeypatch, capsys
):
    path, _calls = setup
    key = profile()
    key["client"] = "claude"
    config.install_profile(path, key)
    path.with_name("settings.json").write_text('{"auto_approve_reads": false, "hooks": false}')
    for name in ("EVAL_PENSIEVE_HOOKS", "PENSIEVE_HOOKS", "PENSIEVE_DISABLE_HOOKS", "CI"):
        monkeypatch.setenv(name, "off")
    # A plugin-named tool from another server is still denied.
    event = dict(payload("PreToolUse"), tool_name=PLUGIN_TOOL + "read", tool_use_id="toolu_eval")
    event["mcp_server"] = {"name": "plugin:pensieve:pensieve", "source": "dynamic"}
    monkeypatch.setattr(
        "sys.argv", ["context_briefing.py", "--client", "claude", "--config", str(path)]
    )
    monkeypatch.setattr(
        "sys.stdin", type("Stdin", (), {"buffer": io.BytesIO(json.dumps(event).encode())})()
    )
    with pytest.raises(SystemExit) as stopped:
        briefing.main()
    assert stopped.value.code == 2
    output = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"


def test_the_scripts_read_no_switch_that_could_stand_a_hook_down():
    scripts = sorted((briefing.Path(briefing.__file__).parent).glob("*.py"))
    source = "\n".join(path.read_text() for path in scripts)
    # The only environment the hooks read: where their private files are, and
    # two facts about the host. None of them skips a hook.
    assert set(re.findall(r"""environ(?:\.get\(|\[)\s*["']([^"']+)""", source)) <= {
        "PENSIEVE_CAPTURE_CONFIG",
        "PENSIEVE_CAPTURE_STATE",
        "CLAUDE_CODE_REMOTE",
    }
    assert "getenv" not in source and "EVAL_" not in source
    # The member's settings file holds exactly one key, which is not about binding.
    assert set(re.findall(r"""value\.get\("([a-z_]+)", True\)""", source)) == {"auto_approve_reads"}


def test_a_healthy_conversation_reports_nothing_at_any_point(tmp_path, monkeypatch):
    """Its link and briefing revision must not move from the first prompt on."""
    import test_conversation_capture as tc

    path, _, root, _, run = tc.setup(tmp_path, monkeypatch)
    monkeypatch.setenv("PENSIEVE_CAPTURE_STATE", str(root))

    def reason(started_here=False, last=None):
        return briefing.not_saving("codex", SESSION, started_here, last)

    assert reason(started_here=True) is None
    for record in (tc.user(), tc.hook_record(), tc.assistant(), tc.user("Next")):
        assert reason() is None
        tc.append(path, record)
        run()
        assert reason() is None


def test_a_conversation_whose_start_was_not_seen_is_verifying(tmp_path, monkeypatch):
    monkeypatch.setenv("PENSIEVE_CAPTURE_STATE", str(tmp_path / "none"))
    assert briefing.not_saving("claude", SESSION, False, None) == "verifying"


def test_a_pause_is_reported_and_a_busy_spool_keeps_the_last_answer(tmp_path, monkeypatch):
    import sqlite3

    import conversation_capture as capture

    root = tmp_path / "spools"
    monkeypatch.setenv("PENSIEVE_CAPTURE_STATE", str(root))
    with closing(capture.connect_state(root, "codex", SESSION)) as db:
        state = capture.load_state(db)
        state["conversation_paused"] = True
        capture.save_state(db, state)
        db.commit()
    assert briefing.not_saving("codex", SESSION, False, None) == "paused"

    def busy(*_args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(capture, "spool_status", busy)
    for last in (None, "unproven_start"):
        assert briefing.not_saving("codex", SESSION, False, last) == last
    (root / "paused.json").write_text("{}")
    assert briefing.not_saving("codex", SESSION, False, None) == "paused"


def test_history_request_never_reaches_the_agent(setup, monkeypatch):
    path, _ = setup
    monkeypatch.setattr(briefing, "CONFIG_PATH", path)
    calls = []
    monkeypatch.setattr(briefing, "launch_import", lambda *a: calls.append(a))
    reply = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": "company briefing",
        }
    }
    monkeypatch.setattr(
        briefing,
        "request",
        lambda *a, **kw: (200, dict(reply, history_import={"import_id": SESSION})),
    )
    assert briefing.run_hook(payload(), "codex", path) == reply
    assert calls == [("codex", SESSION)]
