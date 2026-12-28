"""Local-only Live channel. Capture authority belongs to the host, never the provider."""
import asyncio
from types import SimpleNamespace
from uuid import uuid4


class BoundLive:
    backend = SimpleNamespace(name="aivela-local")

    def __init__(self, turns, capture, generation):
        self.turns, self.capture, self.generation = turns, capture, generation
        self.router = turns.router
        self.session = turns.s
        self.key = capture.identity()
        self.target = self.router.entry.capture_target()
        self.scope = self.router.hook._scope_key(self.router.slot)
        self.allow_idle = getattr(capture, "allow_idle_tasks", False) is True
        self.stop_generation = self.router.slot.stop_generation
        self.task = self.active()
        self.closed = False
        self.revoked = False
        self.clause = None
        self.preview_local = getattr(capture, "preview_local", None)

    def active(self):
        ids = self.router.hook._active_tasks(self.router.controller)
        slot = self.router.slot
        if (not ids and self.allow_idle and not self.router.busy()
                and not slot.queued and not slot.queue_paused):
            return None
        if len(ids) != 1:
            raise ValueError("Live requires one active task")
        return ids[0]

    def authorized(self, agent):
        r = self.router
        return (agent is self and not self.closed and not self.revoked and self.session.live is self
                and r.hook._active is r.slot and r.slot.active and not r.slot.stopping
                and self.stop_generation == r.slot.stop_generation
                and r.entry.matches_target(self.target)
                and not self.session.guard_tripped() and self.key is not None
                and self.scope == r.hook._scope_key(r.slot)
                and self.capture.authorized(self.session) is True
                and self.capture.identity() == self.key)

    def identity(self):
        return self.key if self.authorized(self) else None

    def revoke(self):
        """On the owner loop, withdraw the attempt before waiting on teardown."""
        if self.closed or self.revoked or self.session.live is not self:
            return
        self.revoked = True
        if self.task in self.router.hook._active_tasks(self.router.controller):
            self.router.entry.freeze_input(self.task, "review")
        self.turns.reset_live()

        async def disconnect():
            if self.session.live is self:
                await self.session.live_stop(disconnected=True)
        if callable(getattr(self.session, "live_stop", None)):
            asyncio.create_task(disconnect())

    def reserve(self):
        active = self.active()
        if (active is None and self.task is not None and self.allow_idle
                and getattr(self.router.controller.states.get(self.task), "status", None) == "done"):
            # Return to explicit new-task mode only after normal completion.
            # Never adopt another writer or treat cancellation as consent.
            self.task = None
        if (active != self.task or not self.authorized(self)
                or self.task is not None and self.router.controller.states[self.task].status != "running"):
            raise ValueError("explicit resume or rebind required")
        uid = uuid4().hex
        return dict(utterance_id=uid, command_id="live."+uid, source="live",
                    intent="enqueue" if self.task is None else "revise",
                    task_id=self.task, revision=None if self.task is None else self.router.controller.states[self.task].revision,
                    session_generation=self.generation, draft=False, mode=self.session.mode,
                    scope=self.session.target_app or "", audio_seq_begin=(self.turns.live_seq-1) % 2**32)

    def clean(self, pcm):
        try:
            clean = self.capture.clean(pcm)
            if (not isinstance(clean, bytes) or len(clean) != len(pcm)
                    or not 0 < len(clean) <= 48000 or not self.authorized(self)):
                raise ValueError("invalid local audio")
            return clean
        except Exception:
            self.revoke()
            raise

    async def transcribe_local(self, pcm):
        return await self.capture.transcribe_local(pcm)

    def local_barge_in(self):
        begin = getattr(self.capture, "begin_turn", None)
        if begin:
            begin(self.turns.current.request["utterance_id"])
            port = getattr(getattr(self.capture, "services", None), "blank_test_port", None)
            if (port is not None and self.task is None and self.allow_idle and self.session.mode == "drive"
                    and getattr(self.session, "consent", False) is True):
                from .clause_gate import ClauseGate
                self.clause = ClauseGate(self, self.turns.current, port)

    def end_turn(self, cancelled):
        if self.clause is not None:
            self.clause.cancel()
            self.clause = None
        end = getattr(self.capture, "end_turn", None)
        if end:
            end(cancelled)

    def feed_audio(self, pcm):
        pass  # VAD already consumed the verified samples

    def cancel_tools(self):
        return []

    async def close(self):
        self.closed = True
        if self.turns.live_source is self:
            self.turns.live_source = None
        await self.capture.close()


async def start_bound(turns, generation):
    session = turns.s
    agent = None
    capture = None
    try:
        gen = turns._generation({"session_generation": generation})
        if not session.owner or not turns.router.entry._capabilities()["bound_live_available"]:
            raise ValueError("capture unavailable")
        capture = turns.router.slot.holder["live_capture_factory"](session)
        agent = BoundLive(turns, capture, gen)
        session.live = turns.live_source = agent
        if not turns.live_ready() or not callable(capture.clean) or not callable(capture.transcribe_local):
            raise ValueError("capture unavailable")
        turns.generation = gen
        subscribe = getattr(capture, "on_revoke", None)
        if callable(subscribe):
            loop = asyncio.get_running_loop()
            subscribe(lambda: loop.call_soon_threadsafe(agent.revoke))
    except Exception:
        session.live = turns.live_source = None
        if capture is not None:
            await capture.close()
        await session.emit("live.state", on=False, error="Local capture or task unavailable")
        return
    await session.emit("live.state", on=True, provider=agent.backend.name, fps=0, audio_rate=24000)
