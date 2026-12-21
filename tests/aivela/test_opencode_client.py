"""The HTTP client against the pinned API surface, offline (MockTransport)."""

import asyncio
import base64
import json

import httpx
import pytest

from aivela.runtime.opencode.client import API_ROOT, AUTH_USER, OPENCODE_VERSION, OpenCodeClient, OpenCodeError

PASSWORD = "test-password-0123456789abcdef0123456789"


def auth_header(password=PASSWORD) -> str:
    return "Basic " + base64.b64encode(f"{AUTH_USER}:{password}".encode()).decode()


def test_health_and_the_version_gate():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"healthy": True, "version": OPENCODE_VERSION})

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            health = await c.health()
            c.check_version(health)
            c.check_version({"version": OPENCODE_VERSION})
            with pytest.raises(OpenCodeError, match="verified for 1.19.6"):
                c.check_version({"version": "1.20.0"})
            return health

    health = asyncio.run(run())
    assert health["healthy"] is True
    assert seen["auth"] == auth_header()


def test_a_rejected_password_is_an_error_that_does_not_echo_the_password():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"_tag": "UnauthorizedError", "message": "Authentication required"})

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            with pytest.raises(OpenCodeError) as e:
                await c.health()
            with pytest.raises(OpenCodeError) as e2:
                await c.prompt("ses_1", "hello")
            with pytest.raises(OpenCodeError) as e3:
                await c.open_events("ses_1")
            return e.value, e2.value, e3.value

    errors = asyncio.run(run())
    for err in errors:
        assert err.status == 401
        assert PASSWORD not in str(err)


def test_session_prompt_and_history_use_the_v2_api_surface():
    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        calls.append((request.method, request.url.path, body))
        if request.method == "POST" and request.url.path == f"{API_ROOT}/session":
            return httpx.Response(200, json={"data": {"id": "ses_abc", "title": "t"}})
        if request.url.path == f"{API_ROOT}/session/ses_abc/prompt":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": body.get("id", "msg_1"),
                        "sessionID": "ses_abc",
                        "prompt": body["prompt"],
                        "delivery": body["delivery"],
                        "admittedSeq": 1,
                        "timeCreated": 1,
                    }
                },
            )
        if request.url.path == f"{API_ROOT}/session/ses_abc/history":
            return httpx.Response(200, json={"data": [{"id": "evt_1", "type": "session.idle"}], "hasMore": False})
        if request.url.path == f"{API_ROOT}/session/ses_abc/interrupt":
            return httpx.Response(204)
        if request.url.path == "/session/status":
            return httpx.Response(200, json={"ses_abc": {"type": "busy"}})
        return httpx.Response(404, json={"message": "not found"})

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            session = await c.create_session("a title")
            admitted = await c.prompt("ses_abc", "write", delivery="steer", message_id="msg_7")
            queued = await c.prompt("ses_abc", "later", delivery="queue")
            not_resumed = await c.prompt("ses_abc", "later still", resume=False)
            history = await c.history("ses_abc")
            await c.interrupt("ses_abc")
            status = await c.status()
            with pytest.raises(OpenCodeError, match="HTTP 404"):
                await c._request("GET", "/nope")
            return session, admitted, queued, history, status

    session, admitted, queued, history, status = asyncio.run(run())
    assert session["id"] == "ses_abc"
    assert admitted["id"] == "msg_7" and admitted["admittedSeq"] == 1
    assert queued["delivery"] == "queue"
    assert history[0]["type"] == "session.idle"
    assert status == {"ses_abc": {"type": "busy"}}
    prompt_calls = [c for c in calls if c[1].endswith("/prompt")]
    assert prompt_calls[0][2] == {"prompt": {"text": "write"}, "delivery": "steer", "resume": True, "id": "msg_7"}
    assert prompt_calls[1][2]["delivery"] == "queue"
    assert prompt_calls[1][2]["resume"] is True
    assert prompt_calls[2][2]["resume"] is False  # an explicit value is preserved
    # Session paths are under /api; status and health are the only unprefixed
    # endpoints (the /api/session/status path answers 400 on 1.19.6).
    assert all(
        path.startswith(API_ROOT) or path in ("/global/health", "/session/status") for _, path, _ in calls
    )
    assert any(path == "/session/status" for _, path, _ in calls)


def test_invalid_delivery_and_message_id_are_refused_before_the_network():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not be called
        raise AssertionError("no request expected")

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            with pytest.raises(ValueError):
                await c.prompt("ses_abc", "x", delivery="now")
            with pytest.raises(ValueError):
                await c.prompt("ses_abc", "x", message_id="bad")
            with pytest.raises(ValueError):
                await c.prompt("ses_abc", "   ")

    asyncio.run(run())


def test_server_sent_events_are_parsed_into_objects():
    body = (
        b": ping\n\n"
        b'data: {"type": "session.next.prompt.admitted", "id": "evt_1", "data": {"sessionID": "ses_abc"}}\n\n'
        b"data: {\n"
        b'data: "type": "session.idle", "id": "evt_2", "data": {"sessionID": "ses_abc"}}\n\n'
        b"data: not json\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept"] == "text/event-stream"
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            response = await c.open_events("ses_abc")
            out = [e async for e in c.iter_events(response)]
            await response.aclose()
            # And through the convenience generator, which closes by itself.
            out2 = [e async for e in c.events("ses_abc")]
            return out, out2

    out, out2 = asyncio.run(run())
    assert [e["id"] for e in out] == ["evt_1", "evt_2"]
    assert out2 == out


def test_an_event_stream_error_is_reported_not_swallowed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            with pytest.raises(OpenCodeError, match="HTTP 500"):
                await c.open_events("ses_abc")

    asyncio.run(run())


def test_history_pages_with_after_and_limit_without_dropping_events():
    pages: list[dict] = []
    events = [
        {"id": f"evt_{i}", "type": "session.next.step.started", "durable": {"aggregateID": "ses_abc", "seq": i}}
        for i in range(1, 6)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"{API_ROOT}/session/ses_abc/history"
        params = dict(request.url.params)
        pages.append(params)
        after = int(params.get("after", "0"))
        limit = int(params.get("limit", "200"))
        remaining = [e for e in events if e["durable"]["seq"] > after]
        page = remaining[:limit]
        return httpx.Response(200, json={"data": page, "hasMore": len(remaining) > len(page)})

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            return await c.history("ses_abc", limit=2)

    got = asyncio.run(run())
    assert [e["durable"]["seq"] for e in got] == [1, 2, 3, 4, 5]
    assert pages == [
        {"limit": "2"},
        {"limit": "2", "after": "2"},
        {"limit": "2", "after": "4"},
    ]


def test_open_events_sends_after_and_has_no_read_timeout():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["after"] = request.url.params.get("after")
        seen["timeout"] = request.extensions.get("timeout")
        return httpx.Response(200, text="", headers={"content-type": "text/event-stream"})

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            response = await c.open_events("ses_abc", after=0)
            await response.aclose()

    asyncio.run(run())
    assert seen["after"] == "0"
    timeout = seen["timeout"] or {}
    assert timeout.get("read") is None
    assert timeout.get("connect") == 30.0


def test_history_default_page_size_is_within_the_server_limit():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"data": [], "hasMore": False})

    async def run():
        async with OpenCodeClient("http://127.0.0.1:1", PASSWORD, transport=httpx.MockTransport(handler)) as c:
            await c.history("ses_abc")

    asyncio.run(run())
    assert int(seen[0]["limit"]) == 100  # 1.19.6 rejects limit > 100
    assert "after" not in seen[0]
