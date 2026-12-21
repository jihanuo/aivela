"""HTTP client for the pinned OpenCode 1.19.6 server API.

Verified against OpenCode 1.19.6 (see ``API_CONTRACT.md``). Session
operations use the v2 ``/api`` surface; the server's status endpoint lives at
``/session/status`` without the ``/api`` prefix (the prefixed path answers
400 ``Invalid session ID``). The one other unprefixed path is
``/global/health``.

The server is protected with HTTP Basic auth: user ``opencode`` and the
instance password. The password is never logged and never put in a URL.
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx

OPENCODE_VERSION = "1.19.6"
API_ROOT = "/api"
AUTH_USER = "opencode"
DEFAULT_TIMEOUT_S = 30.0
HISTORY_PAGE_SIZE = 100  # the server rejects limit > 100
# The event stream is long-lived: response headers can wait for the first
# event, and a model turn can take minutes. Read has no timeout; connect,
# write and pool stay bounded.
STREAM_TIMEOUT = httpx.Timeout(connect=30.0, read=None, write=30.0, pool=30.0)


class OpenCodeError(RuntimeError):
    """A request failed: transport, status or an unexpected payload."""

    def __init__(self, message: str, *, status: int | None = None, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.payload = payload


def _message(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        msg = payload.get("message")
        if isinstance(msg, str) and msg:
            return msg
    return fallback


class OpenCodeClient:
    def __init__(
        self,
        base_url: str,
        password: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ):
        self.base_url = base_url.rstrip("/")
        self._auth = (AUTH_USER, password)
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            auth=self._auth,
            timeout=timeout_s,
            transport=transport,
            # The server is loopback: never route it through a system or
            # environment HTTP proxy (Windows registry proxies otherwise
            # answer 502 for 127.0.0.1).
            trust_env=False,
            headers={"Accept": "application/json"},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "OpenCodeClient":
        return self

    async def __aexit__(self, *exc) -> bool:
        await self.aclose()
        return False

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        rooted: bool = True,
    ) -> Any:
        url_path = (API_ROOT + path) if rooted else path
        try:
            r = await self._http.request(method, url_path, json=json_body, params=params)
        except httpx.HTTPError as exc:
            raise OpenCodeError(f"{method} {path}: {exc.__class__.__name__}") from exc
        if r.status_code == 401:
            raise OpenCodeError("OpenCode rejected the instance password", status=401)
        if r.status_code == 204:
            return None
        if r.status_code >= 400:
            try:
                payload = r.json()
            except ValueError:
                payload = None
            raise OpenCodeError(
                f"{method} {path}: HTTP {r.status_code}: {_message(payload, r.text[:200])}",
                status=r.status_code,
                payload=payload,
            )
        if not r.content:
            return None
        try:
            return r.json()
        except ValueError as exc:
            raise OpenCodeError(f"{method} {path}: not JSON") from exc

    @staticmethod
    def _data(payload: Any, what: str) -> Any:
        if not isinstance(payload, dict) or "data" not in payload:
            raise OpenCodeError(f"{what}: unexpected payload {str(payload)[:200]}")
        return payload["data"]

    # ---------------------------------------------------------------- health
    async def health(self) -> dict:
        """``GET /global/health``: ``{"healthy": true, "version": "1.19.6"}``."""
        try:
            r = await self._http.get("/global/health")
        except httpx.HTTPError as exc:
            raise OpenCodeError(f"health: {exc.__class__.__name__}") from exc
        if r.status_code == 401:
            raise OpenCodeError("OpenCode rejected the instance password", status=401)
        if r.status_code != 200:
            raise OpenCodeError(f"health: HTTP {r.status_code}", status=r.status_code)
        try:
            payload = r.json()
        except ValueError as exc:
            raise OpenCodeError("health: not JSON") from exc
        if not isinstance(payload, dict) or payload.get("healthy") is not True:
            raise OpenCodeError(f"health: {str(payload)[:200]}")
        return payload

    def check_version(self, health: dict) -> None:
        version = health.get("version")
        if version != OPENCODE_VERSION:
            raise OpenCodeError(
                f"OpenCode {version} answered; this runtime is verified for {OPENCODE_VERSION} only"
            )

    # --------------------------------------------------------------- session
    async def create_session(self, title: str | None = None) -> dict:
        """``POST /api/session``: returns the session record with its ``id``."""
        body = {"title": title} if title else {}
        return self._data(await self._request("POST", "/session", json_body=body), "create_session")

    async def get_session(self, session_id: str) -> dict:
        payload = await self._request("GET", f"/session/{session_id}")
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    async def prompt(
        self,
        session_id: str,
        text: str,
        *,
        delivery: str = "steer",
        resume: bool = True,
        message_id: str | None = None,
    ) -> dict:
        """``POST /api/session/{id}/prompt``: admits a prompt, it does not
        wait for the reply. ``delivery`` is ``steer`` or ``queue``; the
        server answers with the delivery it actually applied, which the
        caller must read back rather than assume.

        ``resume`` defaults to true: OpenCode 1.19.6 only schedules the
        agent loop when ``resume`` is true (or omitted); ``resume: false``
        durably admits the message and never runs the model. An explicit
        value from the caller is preserved."""
        if delivery not in ("steer", "queue"):
            raise ValueError("delivery must be steer or queue")
        if not text.strip():
            raise ValueError("prompt needs text")
        body: dict[str, Any] = {"prompt": {"text": text}, "delivery": delivery, "resume": resume}
        if message_id:
            if not message_id.startswith("msg_"):
                raise ValueError("message_id must start with msg_")
            body["id"] = message_id
        return self._data(
            await self._request("POST", f"/session/{session_id}/prompt", json_body=body), "prompt"
        )

    async def interrupt(self, session_id: str) -> None:
        """``POST /api/session/{id}/interrupt``: 204 on success."""
        await self._request("POST", f"/session/{session_id}/interrupt")

    # -------------------------------------------------- v1 tool-capable route
    # The v2 ``/api/session/{id}/prompt`` route in OpenCode 1.19.6 builds the
    # model tool list from the new ToolRegistry, which omits configured MCP
    # tools (verified live: /mcp connected, tools/list works, yet the model
    # never sees them). The v1 session routes use the classic SessionPrompt
    # service and expose MCP tools to the model, so a desktop task that must
    # call the restricted MCP server is sent through ``prompt_async`` here.
    async def prompt_async_v1(
        self,
        session_id: str,
        text: str,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> None:
        """``POST /session/{id}/prompt_async`` (v1, no /api prefix): starts or
        steers the session's agent loop and returns 204 at once. It exposes
        configured MCP tools to the model, unlike the v2 prompt route."""
        if not text.strip():
            raise ValueError("prompt needs text")
        parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
        body: dict[str, Any] = {"parts": parts}
        if provider and model:
            body["model"] = {"providerID": provider, "modelID": model}
        await self._request("POST", f"/session/{session_id}/prompt_async", json_body=body, rooted=False)

    async def messages_v1(self, session_id: str) -> list[dict]:
        """``GET /session/{id}/message``: the full message list with parts
        (user/assistant text, reasoning, tool calls and their state)."""
        payload = await self._request("GET", f"/session/{session_id}/message", rooted=False)
        if isinstance(payload, list):
            return [m for m in payload if isinstance(m, dict)]
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            return [m for m in payload["data"] if isinstance(m, dict)]
        raise OpenCodeError("messages_v1: unexpected payload")

    async def abort_v1(self, session_id: str) -> None:
        """``POST /session/{id}/abort`` (v1): abort the running turn."""
        await self._request("POST", f"/session/{session_id}/abort", rooted=False)

    async def mcp_status(self) -> dict:
        """``GET /mcp``: configured MCP servers and their connection status."""
        payload = await self._request("GET", "/mcp", rooted=False)
        return payload if isinstance(payload, dict) else {}

    async def history(self, session_id: str, *, limit: int | None = None) -> list[dict]:
        """``GET /api/session/{id}/history``: the session's durable events.

        The server answers ``{data: [...], hasMore: bool}`` and pages by
        ``after=<last durable seq>`` and ``limit``. Every page is fetched
        until ``hasMore`` is false (or a page cannot advance the sequence),
        so no durable event is dropped.
        """
        page_size = HISTORY_PAGE_SIZE if limit is None else int(limit)
        if page_size <= 0:
            raise ValueError("history limit must be positive")
        events: list[dict] = []
        cursor: int | None = None
        while True:
            params: dict[str, Any] = {"limit": page_size}
            if cursor is not None:
                params["after"] = cursor
            payload = await self._request("GET", f"/session/{session_id}/history", params=params)
            data = self._data(payload, "history")
            if not isinstance(data, list):
                raise OpenCodeError("history: data is not a list")
            events.extend(data)
            has_more = bool(payload.get("hasMore")) if isinstance(payload, dict) else False
            if not has_more or not data:
                return events
            seqs = []
            for event in data:
                if not isinstance(event, dict):
                    continue
                durable = event.get("durable")
                if isinstance(durable, dict):
                    seq = durable.get("seq")
                    if isinstance(seq, int) and not isinstance(seq, bool):
                        seqs.append(seq)
            if not seqs:
                # hasMore with no durable cursor: cannot page safely.
                return events
            next_cursor = max(seqs)
            if cursor is not None and next_cursor <= cursor:
                return events
            cursor = next_cursor

    async def status(self) -> dict:
        """``GET /session/status`` (no ``/api`` prefix): busy sessions by
        id; empty when the server reports none busy."""
        payload = await self._request("GET", "/session/status", rooted=False)
        return payload if isinstance(payload, dict) else {}

    # ---------------------------------------------------------------- events
    async def open_events(self, session_id: str, *, after: int | None = None) -> httpx.Response:
        """Open ``GET /api/session/{id}/event`` and return once the response
        headers arrived. ``after`` is sent as the durable replay cursor
        (``?after=<seq>``); ``after=0`` replays every durable event from the
        start and then streams, so a subscription opened after the prompt
        loses nothing durable.

        Response headers may wait for the first event, so callers must not
        await this before sending the prompt unless a replay is guaranteed.
        The stream has no read timeout (long model turns); the caller
        iterates ``response.aiter_lines()`` and closes it."""
        params = {"after": after} if after is not None else None
        request = self._http.build_request(
            "GET",
            f"{API_ROOT}/session/{session_id}/event",
            params=params,
            headers={"Accept": "text/event-stream"},
            timeout=STREAM_TIMEOUT,
        )
        try:
            response = await self._http.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise OpenCodeError(f"events: {exc.__class__.__name__}") from exc
        if response.status_code == 401:
            await response.aclose()
            raise OpenCodeError("OpenCode rejected the instance password", status=401)
        if response.status_code != 200:
            body = (await response.aread()).decode("utf-8", "replace")
            await response.aclose()
            raise OpenCodeError(f"events: HTTP {response.status_code}: {body[:200]}", status=response.status_code)
        return response

    async def iter_events(self, response: httpx.Response) -> AsyncIterator[dict]:
        """Server-sent events of an opened ``open_events`` response."""
        data: list[str] = []
        async for line in response.aiter_lines():
            if line == "":
                if data:
                    raw = "\n".join(data)
                    data = []
                    if raw.strip():
                        try:
                            yield json.loads(raw)
                        except ValueError:
                            continue
                continue
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
        if data:
            raw = "\n".join(data)
            if raw.strip():
                try:
                    yield json.loads(raw)
                except ValueError:
                    return

    async def events(self, session_id: str, *, after: int | None = None) -> AsyncIterator[dict]:
        """Server-sent events of one session, as JSON objects."""
        response = await self.open_events(session_id, after=after)
        try:
            async for event in self.iter_events(response):
                yield event
        finally:
            await response.aclose()
