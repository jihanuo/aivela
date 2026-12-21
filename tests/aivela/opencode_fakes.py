"""Offline stand-ins for the OpenCode client and its SSE response.

Nothing here opens a socket: a test scripts what the server would answer,
including a stream that ends early and a history that has more than the
stream delivered.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from typing import Any


class FakeResponse:
    """What ``OpenCodeClient.open_events`` returns: lines of an SSE body."""

    def __init__(self):
        self.q: asyncio.Queue[str | None] = asyncio.Queue()
        self.closed = False
        self.ended = False

    def push(self, event: dict) -> None:
        self.q.put_nowait("data: " + json.dumps(event) + "\n")

    def end(self) -> None:
        self.ended = True
        self.q.put_nowait(None)

    async def aiter_lines(self):
        while True:
            item = await self.q.get()
            if item is None:
                return
            yield item

    async def aclose(self) -> None:
        self.closed = True
        self.end()


def _seq():
    return itertools.count(1)


class FakeClient:
    """The client surface the backend uses, backed by scripted data."""

    def __init__(self, *, steer_delivery: str = "steer"):
        self.steer_delivery = steer_delivery
        self.calls: list[tuple[str, str]] = []
        self.sessions: dict[str, dict] = {}
        self.responses: dict[str, FakeResponse] = {}
        self.histories: dict[str, list[dict]] = {}
        self.prompts: list[dict] = []
        self.interrupts: list[str] = []
        self.status_map: dict[str, dict] = {}
        self.health_payload = {"healthy": True, "version": "1.19.6"}
        # Durable sequence numbers are per session (the server's aggregate).
        self._seq: dict[str, itertools.count] = {}
        # (session_id, after) for every stream subscription.
        self.open_events_calls: list[tuple[str, int | None]] = []

    # ------------------------------------------------------------- server side
    def _event(self, kind: str, sid: str, data: dict | None = None, *, durable: bool = True) -> dict:
        counter = self._seq.setdefault(sid, itertools.count(1))
        seq = next(counter) if durable else None
        ev = {
            "id": f"evt_{seq}" if durable else f"evt_live_{next(counter)}",
            "type": kind,
            "data": {"sessionID": sid, "timestamp": 1797611791229, **(data or {})},
        }
        if durable:
            ev["durable"] = {"aggregateID": sid, "seq": seq, "version": 1}
        return ev

    def emit(self, sid: str, kind: str, data: dict | None = None, *, durable: bool = True) -> dict:
        """The server sends an event: on the stream and, when durable, in
        history too."""
        ev = self._event(kind, sid, data, durable=durable)
        self.responses[sid].push(ev)
        if durable:
            self.histories[sid].append(ev)
        return ev

    def history_only(self, sid: str, kind: str, data: dict | None = None) -> dict:
        """An event the stream missed; only history has it."""
        ev = self._event(kind, sid, data)
        self.histories[sid].append(ev)
        return ev

    def end_stream(self, sid: str) -> None:
        self.responses[sid].end()

    # ------------------------------------------------------------- client side
    async def create_session(self, title: str | None = None) -> dict:
        self.calls.append(("create_session", ""))
        sid = f"ses_{len(self.sessions) + 1}"
        self.sessions[sid] = {"id": sid, "title": title or ""}
        self.responses[sid] = FakeResponse()
        self.histories[sid] = []
        return dict(self.sessions[sid])

    async def prompt(
        self,
        session_id: str,
        text: str,
        *,
        delivery: str = "steer",
        resume: bool = True,
        message_id: str | None = None,
    ) -> dict:
        self.calls.append(("prompt", session_id))
        mid = message_id or f"msg_{len(self.prompts) + 1}"
        applied = delivery
        if delivery == "steer" and self.steer_delivery != "steer":
            applied = self.steer_delivery
        ev = self.emit(
            session_id,
            "session.next.prompt.admitted",
            {"messageID": mid, "prompt": {"text": text}, "delivery": applied},
        )
        result = {
            "id": mid,
            "sessionID": session_id,
            "prompt": {"text": text},
            "delivery": applied,
            "timeCreated": 1797611791229,
            "admittedSeq": ev["durable"]["seq"],
        }
        self.prompts.append({"session_id": session_id, "text": text, "delivery": delivery, "resume": resume, "id": mid})
        return result

    async def interrupt(self, session_id: str) -> None:
        self.calls.append(("interrupt", session_id))
        self.interrupts.append(session_id)

    async def history(self, session_id: str, *, after: int | None = None, limit: int | None = None) -> list[dict]:
        self.calls.append(("history", session_id))
        events = list(self.histories[session_id])
        if after is not None:
            events = [
                e
                for e in events
                if ((e.get("durable") or {}).get("seq") is None)
                or (e.get("durable") or {}).get("seq") > after
            ]
        if limit is not None:
            events = events[:limit]
        return events

    async def status(self) -> dict[str, Any]:
        self.calls.append(("status", ""))
        return dict(self.status_map)

    async def open_events(self, session_id: str, *, after: int | None = None):
        self.calls.append(("open_events", session_id))
        self.open_events_calls.append((session_id, after))
        # A new GET is a new subscription. Like the server, replay durable
        # history after the cursor (``after=0`` means from the start) and
        # then continue with live events pushed to this response.
        response = FakeResponse()
        self.responses[session_id] = response
        cursor = 0 if after is None else after
        for ev in self.histories[session_id]:
            seq = (ev.get("durable") or {}).get("seq")
            if isinstance(seq, int) and not isinstance(seq, bool) and seq <= cursor:
                continue
            response.push(ev)
        return response

    async def iter_events(self, response):
        async for line in response.aiter_lines():
            raw = line[5:].strip() if line.startswith("data:") else ""
            if raw:
                yield json.loads(raw)

    async def health(self) -> dict:
        return dict(self.health_payload)

    async def aclose(self) -> None:
        self.calls.append(("aclose", ""))


async def collect(agen, timeout: float = 2.0) -> list:
    """Drain an async generator to its end, with a bound."""
    out = []

    async def drain():
        async for item in agen:
            out.append(item)

    await asyncio.wait_for(drain(), timeout)
    return out
