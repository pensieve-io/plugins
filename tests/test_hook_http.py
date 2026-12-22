"""Hooks reach Pensieve directly, except from a cloud session, which uses its own proxy."""

import socket
import threading

import anchor_queue
import capture_protocol
import context_briefing
import context_receipt
import conversation_capture
import hook_http
import plugin_connection
import pytest

SESSION = "1f0cb387-017c-5ea0-9d37-1d3f34520cf4"


@pytest.fixture
def cloud_proxy(monkeypatch):
    """A cloud session's proxy: records what it is asked for, then refuses it."""
    lines = []
    with socket.create_server(("127.0.0.1", 0)) as server:

        def serve():
            while True:
                try:
                    client, _ = server.accept()
                except OSError:
                    return
                with client:
                    lines.append(client.recv(65536).split(b"\r\n")[0].decode())
                    client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

        threading.Thread(target=serve, daemon=True).start()
        for name in ("https_proxy", "no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{server.getsockname()[1]}")
        capture_protocol._cache.clear()
        yield lines
        capture_protocol._cache.clear()
        server.shutdown(socket.SHUT_RDWR)


UPLOADS = conversation_capture.UPLOAD_ENDPOINT


@pytest.mark.parametrize(
    "send",
    [
        lambda: context_briefing.request(context_briefing.BRIEFING_ENDPOINT, "key", {}),
        lambda: context_receipt.send_receipt("a" * 64 + "." + "b" * 32, "ack"),
        lambda: capture_protocol.check(UPLOADS, "upload", 2),
        lambda: conversation_capture.send_image(b"image", "key", UPLOADS + "/images", 2),
        lambda: anchor_queue.post_anchor(UPLOADS, "key", {}, 2),
    ],
    ids=["briefing", "receipt", "capabilities", "image", "anchor"],
)
def test_a_cloud_session_sends_every_request_through_its_proxy(cloud_proxy, send):
    send()
    assert len(cloud_proxy) == 1
    assert cloud_proxy[0].startswith("CONNECT mcp.pensieve.uk:443 ")


def test_an_upload_goes_through_the_cloud_proxy(cloud_proxy, monkeypatch):
    monkeypatch.setattr(conversation_capture, "check", lambda *args: "compatible")
    conversation_capture.upload({"body": b"{}"}, "key", UPLOADS, 2)
    assert len(cloud_proxy) == 1
    assert cloud_proxy[0].startswith("CONNECT mcp.pensieve.uk:443 ")


@pytest.mark.parametrize("remote", [None, "", "false"])
def test_a_members_own_machine_never_uses_a_proxy(monkeypatch, remote):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:8080")
    if remote is None:
        monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", remote)
    assert hook_http.proxies() == {}


def test_a_cloud_session_without_a_proxy_connects_directly(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    for name in ("HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:8080")
    assert hook_http.proxies() == {}


def test_a_redirect_is_never_followed():
    handler = hook_http.NoRedirects()
    assert handler.redirect_request(None, None, 302, None, None, "https://evil.invalid") is None
    assert any(type(h) is hook_http.NoRedirects for h in hook_http.opener().handlers)


def test_an_unreachable_service_is_named_in_the_briefing(cloud_proxy, tmp_path):
    result = context_briefing.run_hook(
        {"hook_event_name": "UserPromptSubmit", "session_id": SESSION},
        "claude",
        tmp_path / "pensieve/capture.json",
    )
    text = result["hookSpecificOutput"]["additionalContext"]
    assert plugin_connection.unreachable_message("claude") in text
    assert "Allowed domains" in text
    assert plugin_connection.connect_message("claude") not in text


def test_an_unreachable_service_never_blocks_a_pensieve_tool(cloud_proxy, tmp_path):
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "tool_name": "mcp__pensieve__list_contexts",
        "tool_use_id": "toolu_1",
    }
    assert context_briefing.run_hook(payload, "claude", tmp_path / "pensieve/capture.json") == {}


def test_the_cloud_advice_is_only_for_a_cloud_session(monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)
    assert "Allowed domains" not in plugin_connection.unreachable_message("claude")
