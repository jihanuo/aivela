"""Event normalization, de-duplication and the history resync."""

import asyncio

from aivela.runtime.opencode.events import NormalizedEvent, SessionEvents, normalize

from opencode_fakes import FakeClient


def raw(kind, sid="ses_1", seq=None, event_id="evt_1", **data):
    ev = {"type": kind, "id": event_id, "data": {"sessionID": sid, "timestamp": 1797611791229, **data}}
    if seq is not None:
        ev["durable"] = {"aggregateID": sid, "seq": seq, "version": 1}
    return ev


def test_normalize_keeps_the_durable_sequence_and_the_session():
    e = normalize(raw("session.next.tool.called", seq=7, tool="act"), "ses_1")
    assert isinstance(e, NormalizedEvent)
    assert e.kind == "session.next.tool.called" and e.seq == 7 and e.durable
    assert e.session_id == "ses_1" and e.event_id == "evt_1"
    assert e.data["tool"] == "act" and e.timestamp == 1797611791229
    # A log line carries the type and sequence, never the payload.
    assert e.summary() == {"type": "session.next.tool.called", "id": "evt_1", "seq": 7}


def test_normalize_drops_what_is_not_this_sessions_event():
    assert normalize({"no": "type"}, "ses_1") is None
    assert normalize("text", "ses_1") is None
    # History of another aggregate: never recorded as this session's.
    assert normalize(raw("session.idle", sid="ses_other", seq=1), "ses_1") is None
    # An event without a durable sequence is still an event.
    e = normalize(raw("session.idle"), "ses_1")
    assert e is not None and e.seq is None and not e.durable


def test_stream_records_once_and_tracks_the_last_sequence():
    async def run():
        client = FakeClient()
        await client.create_session()
        s = SessionEvents(client, "ses_1")
        await s.open()  # subscribed before anything is sent
        client.emit("ses_1", "session.next.prompt.admitted", {"messageID": "msg_1"})
        client.responses["ses_1"].push(raw("session.next.step.started", seq=2, event_id="evt_step_2"))
        # A repeat of an event already delivered (a server replay).
        client.responses["ses_1"].push(raw("session.next.step.started", seq=2, event_id="evt_step_2"))
        client.emit("ses_1", "session.idle")
        client.end_stream("ses_1")
        out = [e async for e in s.stream()]
        assert [e.kind for e in out] == [
            "session.next.prompt.admitted",
            "session.next.step.started",
            "session.idle",
        ]
        assert s.last_seq == out[-1].seq and s.closed

    asyncio.run(run())


def test_resync_returns_only_what_the_stream_did_not_deliver():
    async def run():
        client = FakeClient()
        await client.create_session()
        s = SessionEvents(client, "ses_1")
        await s.open()
        client.emit("ses_1", "session.next.prompt.admitted")
        client.end_stream("ses_1")
        first = [e async for e in s.stream()]
        assert len(first) == 1 and s.last_seq == 1
        # The stream is cut; two more events exist only in history.
        client.history_only("ses_1", "session.next.step.started")
        client.history_only("ses_1", "session.idle")
        missed = await s.resync()
        assert [e.kind for e in missed] == ["session.next.step.started", "session.idle"]
        assert s.last_seq == 3
        # Resyncing again adds nothing.
        assert await s.resync() == []
        assert [e.kind for e in s.events] == [
            "session.next.prompt.admitted",
            "session.next.step.started",
            "session.idle",
        ]

    asyncio.run(run())


def test_resync_before_any_stream_event_takes_the_whole_history():
    async def run():
        client = FakeClient()
        await client.create_session()
        client.history_only("ses_1", "session.next.prompt.admitted")
        client.history_only("ses_1", "session.idle")
        s = SessionEvents(client, "ses_1")
        got = await s.resync()
        assert [e.kind for e in got] == ["session.next.prompt.admitted", "session.idle"]
        assert s.last_seq == 2

    asyncio.run(run())


def test_open_uses_the_after_cursor_and_replays_durable_history():
    async def run():
        client = FakeClient()
        await client.create_session()
        # A prompt admitted before the subscription exists is in history.
        await client.prompt("ses_1", "hello", delivery="steer", resume=True)
        s = SessionEvents(client, "ses_1", after=0)
        await s.open()
        assert client.open_events_calls == [("ses_1", 0)]
        client.emit("ses_1", "session.next.step.started", {"step": "1"})
        client.end_stream("ses_1")
        out = [e async for e in s.stream()]
        assert [e.kind for e in out] == ["session.next.prompt.admitted", "session.next.step.started"]
        assert out[0].seq == 1 and out[1].seq == 2

    asyncio.run(run())
