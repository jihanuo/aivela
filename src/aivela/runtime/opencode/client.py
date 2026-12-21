"""HTTP client for the pinned OpenCode server's ``/api`` surface.

Verified against OpenCode 1.19.6 (see ``API_CONTRACT.md``). Only this
surface is used; the older ``/session/...`` paths are not mixed in, so a
version change shows up as one place to review.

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

    async def _request(self, method: str, path: str, *, json_body: Any = None) -> Any:
        try:
            r = await self._http.request(method, API_ROOT + path, json=json_body)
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
        resume: bool = False,
        message_id: str | None = None,
    ) -> dict:
        """``POST /api/session/{id}/prompt``: admits a prompt, it does not
        wait for the reply. ``delivery`` is ``steer`` or ``queue``; the
        server answers with the delivery it actually applied, which the
        caller must read back rather than assume."""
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

    async def history(self, session_id: str) -> list[dict]:
        """``GET /api/session/{id}/history``: the session's durable events."""
        payload = await self._request("GET", f"/session/{session_id}/history")
        data = self._data(payload, "history")
        if not isinstance(data, list):
            raise OpenCodeError("history: data is not a list")
        return data

    async def status(self) -> dict:
        """``GET /session/status``: busy sessions by id (empty when idle)."""
        payload = await self._request("GET", "/session/status")
        return payload if isinstance(payload, dict) else {}

    # ---------------------------------------------------------------- events
    async def open_events(self, session_id: str) -> httpx.Response:
        """Open ``GET /api/session/{id}/event`` and return once the response
        headers arrived, so the caller is subscribed before it submits. The
        caller iterates ``response.aiter_lines()`` and closes it."""
        request = self._http.build_request(
            "GET", f"{API_ROOT}/session/{session_id}/event", headers={"Accept": "text/event-stream"}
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

    async def events(self, session_id: str) -> AsyncIterator[dict]:
        """Server-sent events of one session, as JSON objects."""
        response = await self.open_events(session_id)
        try:
            async for event in self.iter_events(response):
                yield event
        finally:
            await response.aclose()
