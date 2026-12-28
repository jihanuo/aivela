"""One explicitly armed, empty-window launch. No model-visible launch capability."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from uuid import uuid4

from freefall.computer_use.gateway import TaskContext


class BlankTestPort:
    """Construct only from locally verified QA configuration, never from IPC text.

    The host attests an immutable, no-restore fixture and independently observes
    its new first frame. A permit cannot be reused, including after a failure.
    """
    def __init__(self, executable, digest, *, decode_again, consent, absent, first_frame):
        path = Path(executable).resolve(strict=True)
        if path.suffix.lower() != ".exe" or not path.is_file():
            raise ValueError("expected a pinned test executable")
        with path.open("rb") as reader:
            if hashlib.file_digest(reader, "sha256").hexdigest() != digest:
                raise ValueError("test executable changed")
        self.path = str(path)
        self.signature = self.stat()
        self.decode_again = decode_again
        self.consent = consent
        self.absent = absent
        self.first_frame = first_frame
        self.used = False

    def stat(self):
        s = Path(self.path).stat()
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns

    def reserve(self, live, turn):
        router = live.router
        c, slot = router.controller, router.slot
        if (self.used or live.task is not None or live.turns.current is not turn
                or not live.allow_idle or not live.authorized(live)
                or live.session.mode != "drive" or live.session.consent is not True
                or self.consent(live.generation) is not True or self.absent() is not True
                or self.stat() != self.signature or c.per_task_origins or c.runtime.active_writer
                or router.busy() or slot.queue_paused or slot.queued or c.bindings.busy(c.origin)
                or getattr(c, "blank_lease", None) is not None):
            raise ValueError("blank launch unavailable")
        self.used = True
        lease = BlankLease(self, live, turn)
        c.blank_lease = lease
        slot.starting += 1
        return lease


class BlankLease:
    def __init__(self, port, live, turn):
        self.port, self.live, self.turn = port, live, turn
        self.router = live.router
        self.controller = self.router.controller
        self.blank_app_path = port.path
        self.deadline = time.monotonic() + 30
        self.context = TaskContext("blank_" + uuid4().hex, 0, origin=self.controller.origin,
                                   attempt_id=uuid4().hex)
        self.phase = "reserved"

    def valid(self):
        return (self.controller.blank_lease is self and self.phase not in ("closed", "frozen")
                and self.live.turns.current is self.turn and self.live.authorized(self.live)
                and time.monotonic() < self.deadline and self.live.session.mode == "drive"
                and self.live.session.consent is True and self.port.consent(self.live.generation) is True
                and self.port.stat() == self.port.signature and not self.router.slot.queue_paused)

    def permits(self, ctx):
        return (ctx is self.context and self.phase == "reserved" and self.valid()
                and self.turn.phase == "recording" and self.port.absent() is True)

    async def window_ready(self):
        self.phase = "observing"
        if await self.port.first_frame() is not True or not self.valid():
            return False
        self.phase = "waiting"
        return True

    def release(self):
        if self.controller.blank_lease is self:
            self.controller.blank_lease = None
            self.router.slot.starting -= 1
            if self.router.slot.queued:
                self.router.slot.queue_paused = True

    def freeze(self):
        if self.phase == "closed":
            return
        self.phase = "frozen"
        self.release()

    async def continue_same_task(self, tail):
        from .production import desktop_prompt
        if self.phase != "waiting" or not self.valid() or self.turn.phase != "submitting":
            return False
        self.phase = "submitting"
        tid = self.context.task_id
        scope = self.live.scope
        prompt = desktop_prompt(
            "The authorized blank test window is already open. Do not launch it again. "
            "Observe it first. Remaining request: " + tail, mode="drive", target=scope[0], structured=True)
        try:
            hook, slot = self.router.hook, self.router.slot
            if hook._scope_problem(slot, scope):
                return False
            started = await hook._start_task(slot, slot.runtime, self.controller, prompt,
                                             task_id=tid, title=tail)
            if started.get("task_id") != tid or not self.valid():
                if started.get("task_id"):
                    await self.controller.cancel(started["task_id"])
                return False
            slot.task_scopes[tid] = scope
            state = self.controller.states.get(tid)
            if state is not None and hasattr(state, "input_origin"):
                state.input_origin, state.input_mode, state.input_app = "user", "drive", scope[0]
            cid = self.turn.request["command_id"]
            slot.receipts.set(cid, "started", task_id=tid, revision=0)
            self.phase = "closed"
            return True
        finally:
            self.release()
