"""Normalized events for one session, with a resync from history.

The subscription is opened with ``after=0`` after the prompt is admitted:
OpenCode 1.19.6 replays every durable event from the start and then streams
live events, so nothing durable is missed even though the response headers
can wait for the first event (opening before the prompt can deadlock). Each
event keeps the durable sequence number the server gave it (``durable.seq``),
which lets history paging and resync continue after the last event seen.
Raw payloads stay in memory only; logs get the event type and sequence,
never the payload.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from .client import OpenCodeClient, OpenCodeError

DEFAULT_MAX_EVENTS = 256


@dataclass(frozen=True)
class NormalizedEvent:
    kind: str
    session_id: str
    event_id: str
    seq: int | None
    timestamp: float | None
    data: dict

    @property
    def durable(self) -> bool:
        return self.seq is not None

    def summary(self) -> dict:
        """What may be logged: type, ids and sequence, never the payload."""
        return {"type": self.kind, "id": self.event_id, "seq": self.seq}


def normalize(raw: Any, session_id: str) -> NormalizedEvent | None:
    """One server event (stream or history) as a NormalizedEvent, or None
    when it is not an event or belongs to another session."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("type")
    if not isinstance(kind, str) or not kind:
        return None
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    sid = data.get("sessionID") or raw.get("sessionID") or session_id
    durable = raw.get("durable") if isinstance(raw.get("durable"), dict) else {}
    seq = durable.get("seq")
    aggregate = durable.get("aggregateID")
    if isinstance(aggregate, str) and aggregate != session_id:
        return None
    event_id = raw.get("id")
    ts = data.get("timestamp")
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        ts = None
    return NormalizedEvent(
        kind=kind,
        session_id=str(sid) if sid else session_id,
        event_id=str(event_id) if event_id else "",
        seq=seq if isinstance(seq, int) and not isinstance(seq, bool) else None,
        timestamp=float(ts) if ts is not None else None,
        data=data,
    )


@dataclass
class _Seen:
    ids: deque = field(default_factory=lambda: deque(maxlen=1024))


class SessionEvents:
    """The event stream of one session plus its bounded in-memory history."""

    def __init__(
        self,
        client: OpenCodeClient,
        session_id: str,
        *,
        max_events: int = DEFAULT_MAX_EVENTS,
        after: int | None = None,
    ):
        self.client = client
        self.session_id = session_id
        self.events: deque[NormalizedEvent] = deque(maxlen=max_events)
        self.last_seq: int | None = None
        self.closed = False
        self.errors: list[str] = []
        self._after = after
        self._response: httpx.Response | None = None
        self._seen = _Seen()

    async def open(self, after: int | None = None) -> None:
        """Subscribe to the session's event stream.

        ``after`` is the durable replay cursor (``0`` replays from the start).
        When omitted, the cursor given to the constructor is used. Callers
        open after the prompt is admitted (or with ``after=0`` so a replay
        exists) so waiting for headers cannot deadlock the prompt.
        """
        if self._response is not None:
            return
        cursor = self._after if after is None else after
        if cursor is None:
            self._response = await self.client.open_events(self.session_id)
        else:
            self._response = await self.client.open_events(self.session_id, after=cursor)

    async def aclose(self) -> None:
        response, self._response = self._response, None
        if response is not None:
            await response.aclose()

    def _record(self, event: NormalizedEvent) -> bool:
        """Keep the event once. False for a repeat of one already kept."""
        if event.event_id and event.event_id in self._seen.ids:
            return False
        if event.event_id:
            self._seen.ids.append(event.event_id)
        if event.seq is not None:
            self.last_seq = event.seq if self.last_seq is None else max(self.last_seq, event.seq)
        self.events.append(event)
        return True

    async def stream(self) -> AsyncIterator[NormalizedEvent]:
        """Yield the session's events as they arrive. On a disconnect the
        generator ends and ``closed`` is set; ``resync`` then fills the gap."""
        if self._response is None:
            await self.open()
        try:
            async for raw in self.client.iter_events(self._response):
                event = normalize(raw, self.session_id)
                if event is None:
                    continue
                if self._record(event):
                    yield event
        except OpenCodeError as exc:
            self.errors.append(str(exc))
        finally:
            self.closed = True

    async def resync(self) -> list[NormalizedEvent]:
        """Events history has after the last one seen on the stream. Also
        used before the first event: then it returns everything so far."""
        history = await self.client.history(self.session_id)
        added: list[NormalizedEvent] = []
        for raw in history:
            event = normalize(raw, self.session_id)
            if event is None:
                continue
            if event.seq is not None and self.last_seq is not None and event.seq <= self.last_seq:
                # Already seen (or older than what was seen): not a gap.
                if not event.event_id or event.event_id not in self._seen.ids:
                    self._seen.ids.append(event.event_id)
                continue
            if self._record(event):
                added.append(event)
        return added
