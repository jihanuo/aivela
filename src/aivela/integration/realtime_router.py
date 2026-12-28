"""Session scoped read-ahead and single-use dispatch through a bound action callback."""
import asyncio
from dataclasses import dataclass


@dataclass(frozen=True)
class Observation:
    identity: tuple
    rows: tuple


class RealtimeRouter:
    """One instance per trusted session. Only the owner can supply final/control events."""

    def __init__(self, observe, classify, dispatch, authorized):
        self.observe, self.classify = observe, classify
        self.dispatch, self.authorized = dispatch, authorized
        self.epoch = 0
        self.held = False
        self.closed = False
        self.pending = None
        self.target = None
        self.last = None
        self.writer = asyncio.Lock()
        self.uncertain = False
        self.seen = set()

    def invalidate(self):
        self.epoch += 1
        if self.pending:
            self.pending.cancel()
            self.pending = None

    def takeover(self):
        self.invalidate()
        self.held = True

    def stop(self):
        self.takeover()
        self.closed = True

    def partial(self, text):
        if self.closed or self.held or not text.strip():
            return
        self.invalidate()
        self.pending = asyncio.create_task(self.observe())

    async def final(self, uid, text, *, resume=False):
        if self.closed or self.uncertain or self.held != resume or not uid or uid in self.seen:
            return "blocked"
        if len(self.seen) >= 8192:
            self.stop()
            return "blocked"
        self.seen.add(uid)
        read = self.pending
        self.pending = None
        self.invalidate()
        epoch = self.epoch
        if resume and (text.strip() != "继续" or self.last is None):
            return "blocked"
        snapshot = await read if read else await self.observe()
        if epoch != self.epoch:
            return "superseded"
        if self.target is None:
            self.target = snapshot.identity
        if snapshot.identity != self.target:
            self.takeover()
            return "target_changed"
        instruction = self.last if resume else text
        region = await self.classify(instruction, snapshot)
        async with self.writer:
            if epoch != self.epoch:
                return "superseded"
            current = await self.observe()
            if epoch != self.epoch:
                return "superseded"
            if current != snapshot or not self.authorized():
                self.takeover()
                return "review"
            names = {row[0] for row in current.rows}
            if region not in names or [key for key in names if key in instruction] != [region]:
                return "clarify"
            self.held = False
            self.uncertain = True
            result = await self.dispatch(current, region)
            if result != "verified":
                self.takeover()
                return "unknown"
            self.uncertain = False
            if epoch != self.epoch:
                return "interrupted"
            self.last = instruction
            return "verified"
