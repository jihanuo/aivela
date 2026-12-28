"""Opt-in E03 test capability. No launch path or application name from speech."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Segment:
    uid: str
    start: int
    end: int
    stable: bool
    boundary: bool


PREFIX = "打开空白测试应用"
FOLLOW = re.compile(r"^新任务[，,：: ]*打开空白测试应用[，, ]*然后(.+)$")
RETRACT = re.compile(r"别|不|取消|等等|等一下|停|改成|算了|重新|打开|启动|关闭")


class ClauseGate:
    """One gate per utterance, with an independently decoded sample span.

    The trusted test host must reserve a restricted controller task synchronously.
    Its lease supplies the immutable context and a verified installation path,
    holds subsequent actions, and rechecks consent at the dispatch fence.
    """
    def __init__(self, live, turn, port):
        self.live, self.turn, self.port = live, turn, port
        self.uid = turn.request["utterance_id"]
        self.lease = None
        self.claimed = self.verified = self.closed = False

    def valid(self):
        return (not self.closed and self.live.turns.current is self.turn
                and self.live.turns.live_ready() and self.live.authorized(self.live)
                and self.turn.live_identity == self.live.identity()
                and not self.turn.invalid and not self.live.router.slot.stopping)

    def dispatchable(self):
        return (self.valid() and self.turn.phase == "recording"
                and self.lease is not None and self.lease.valid() is True)

    def cancel(self):
        if not self.closed:
            self.closed = True
            if self.lease is not None:
                self.lease.freeze()

    async def consider(self, text, pcm):
        if self.closed or not self.valid():
            return
        body = text.removeprefix("新任务").lstrip("，,：: ")
        if PREFIX.startswith(body) and not self.claimed:
            return
        if RETRACT.search(body.removeprefix(PREFIX)) or self.claimed and not FOLLOW.fullmatch(text.strip()):
            self.cancel()
            return
        if self.claimed or not FOLLOW.fullmatch(text.strip()):
            return
        stream = self.live.capture.stream
        if not callable(getattr(stream, "confirmed_segment", None)):
            return
        part = stream.confirmed_segment()
        if (not isinstance(part, Segment) or part.uid != self.uid
                or part.stable is not True or part.boundary is not True
                or type(part.start) is not int or type(part.end) is not int
                or not 0 <= part.start < part.end < len(pcm)//2):
            return
        decoded = await self.port.decode_again(pcm[2*part.start:2*part.end])
        router = self.live.router
        if (decoded != PREFIX or not self.valid() or self.turn.phase != "recording"
                or router.busy() or router.slot.queued or router.slot.queue_paused
                or self.live.task is not None or self.claimed):
            return
        self.claimed = True
        try:
            from .blank_lease import BlankTestPort
            if isinstance(self.port, BlankTestPort):
                self.lease = self.port.reserve(self.live, self.turn)
            else:
                self.lease = self.port.claim(router.controller, self.live.generation, self.uid, 0)
            if not self.dispatchable():
                self.cancel()
                return
            gw = router.entry.computer_use
            result = await gw.act(self.lease.context, action="launch",
                                  args={"path": self.lease.blank_app_path},
                                  _dispatch_guard=self.dispatchable)
            # A launch has no pre-existing window to verify. Require a
            # separate, lease-bound readback even after driver acceptance.
            self.verified = (result.get("status") in ("executed_unverified", "verified") and self.valid()
                             and await self.lease.window_ready() is True)
            if not self.verified:
                self.cancel()
        except BaseException:
            self.cancel()
            raise

    async def finish(self, text):
        match = FOLLOW.fullmatch(text.strip())
        if (not self.verified or not match or not self.valid() or not self.lease.valid()
                or self.turn.ticket.request.get("number_conflict")
                or not match[1].strip("，, 。") or RETRACT.search(match[1])):
            self.cancel()
            return "draft"
        try:
            async with asyncio.timeout(5):
                if await self.lease.continue_same_task(match[1].strip()) is True and self.valid():
                    self.live.task = self.lease.context.task_id
                    self.closed = True
                    return "submitted"
        finally:
            self.cancel()
        return "draft"
