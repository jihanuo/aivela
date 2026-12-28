"""P4.1 host-only adapter. No discovery from environment or client messages."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class LiveServices:
    # A validates provenance and playback reference. B owns warmed weights.
    open_audio: Callable
    asr: object
    allow_idle_tasks: bool = False
    blank_test_port: object | None = None

    def __call__(self, session):
        return Capture(session, self)


class Capture:
    def __init__(self, session, services):
        self.session, self.services = session, services
        self.audio = services.open_audio(session)
        self.stream = None
        self.closed = False
        self.pending = set()
        self.allow_idle_tasks = services.allow_idle_tasks

    def identity(self):
        return self.audio.identity()

    def authorized(self, session):
        return not self.closed and session is self.session and self.audio.authorized(session) is True

    def clean(self, pcm):
        # The audio bridge must validate the actual frame, not just its length.
        return self.audio.clean(pcm)

    def on_revoke(self, callback):
        register = getattr(self.audio, "on_revoke", None)
        if callable(register):
            register(callback)

    def begin_turn(self, uid):
        if self.stream is not None or not self.authorized(self.session):
            raise ValueError("unavailable capture")
        self.stream = self.services.asr.open(self.session.id, uid, self.audio.capture_epoch)

    async def preview_local(self, pcm):
        return await self.stream.preview_local(pcm)

    async def transcribe_local(self, pcm):
        async with asyncio.timeout(12):
            return await self.stream.transcribe_local(pcm)

    def end_turn(self, cancelled):
        stream, self.stream = self.stream, None
        if stream is None:
            return

        async def release():
            try:
                if cancelled:
                    await stream.cancel("revoked")
            finally:
                await stream.close()

        task = asyncio.create_task(release())
        self.pending.add(task)
        def settled(done):
            self.pending.discard(done)
            if done.cancelled() or done.exception() is not None:
                self.closed = True
        task.add_done_callback(settled)

    async def close(self):
        self.closed = True
        self.end_turn(True)
        try:
            await self.audio.close()
        finally:
            await asyncio.gather(*self.pending, return_exceptions=True)
