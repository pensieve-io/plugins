"""Command hooks retain context without exposing credentials or a model tool."""

import io
import json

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
    assert briefing.run_hook(event, "claude", path) == {}
    assert calls[-1][3] == {"client": "claude", "session_id": SESSION, "tool_use_id": "toolu_123"}
    assert all(c[0] != "receipt" for c in calls)


@pytest.mark.parametrize(
    "tool_name,provenance,bound",
    [
        # The claude.ai connector is a second Pensieve connection; its calls
        # must carry the conversation too, whatever provenance it reports.
        ("mcp__claude_ai_Pensieve__search", {"name": "claude.ai Pensieve"}, True),
        ("mcp__claude_ai_Pensieve__search", None, True),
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
        )
        return briefing.run_hook(event, "claude", path)

    state = briefing.state_path(path, "claude", SESSION)
    with (
        config.private_lock(state.with_suffix(".lock")),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        results = list(executor.map(call, ["toolu_one", "toolu_two"]))
    assert results == [{}, {}]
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
    assert calls[-1][3]["hook_revision"] == briefing.HOOK_REVISION == 2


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
    event = dict(payload("SessionStart"), source="startup")
    result = briefing.run_hook(event, "codex", path)
    assert result["hookSpecificOutput"]["additionalContext"] == "primer"
    assert len(sent) == 2
    first, (retry, timeout) = sent[0][0], sent[1]
    assert "hook_revision" in first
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
    assert "call `list_contexts` once" in result["hookSpecificOutput"]["additionalContext"]
