"""Forward the backend's real events to the task controller (R1).

The controller is the only place a task's state changes. Tests may feed it
directly, but the production path is the backend's ``events`` iterator: this
bridge follows every task the backend runs, delivers each event once, and
keeps following after an SSE disconnect and ``resume``.

A pump does not end when the iterator returns at a completion. ``resume``
clears the completion and opens a fresh subscription, so the pump waits one
poll interval and subscribes again; events are deduplicated by their server
id, so replaying from the start cannot deliver a completion twice. This also
closes the race where the bridge notices the end a moment too late and would
otherwise miss everything the resumed turn produced.

The bridge never raises into the backend listener, and a task the controller
does not know is left alone: a late event for a forgotten task cannot invent
state.
"""

from __future__ import annotations

import asyncio
import logging

log = logging.getLogger("aivela.integration.event_bridge")

DEFAULT_POLL_S = 0.05


class BackendEventBridge:
    def __init__(self, backend, controller, *, poll_s: float = DEFAULT_POLL_S):
        self.backend = backend
        self.controller = controller
        self.poll_s = poll_s
        self._pumps: dict[str, asyncio.Task] = {}
        self._seen: dict[str, set] = {}
        self._stop: asyncio.Event | None = None
        self._supervisor: asyncio.Task | None = None
        # What was handed to the controller: (task_id, kind), for tests and
        # diagnostics. It says nothing about the payload.
        self.delivered: list[tuple[str, str]] = []

    # ------------------------------------------------------------------- start
    def start(self) -> None:
        """Start following. Safe to call once per runtime; the OpenCode
        server itself is started once by bootstrap and never per reconnect."""
        if self._supervisor is not None:
            return
        self._stop = asyncio.Event()
        self._supervisor = asyncio.create_task(self._run(), name="aivela-event-bridge")

    async def stop(self) -> None:
        stop, self._stop = self._stop, None
        supervisor, self._supervisor = self._supervisor, None
        if stop is not None:
            stop.set()
        pumps = list(self._pumps.values())
        for pump in pumps:
            pump.cancel()
        if supervisor is not None:
            await asyncio.gather(supervisor, *pumps, return_exceptions=True)
        elif pumps:
            await asyncio.gather(*pumps, return_exceptions=True)
        self._pumps.clear()

    @property
    def running(self) -> bool:
        return self._supervisor is not None and not self._supervisor.done()

    # --------------------------------------------------------------- supervise
    async def _run(self) -> None:
        assert self._stop is not None
        while not self._stop.is_set():
            try:
                for task_id in list(self.backend.task_ids()):
                    pump = self._pumps.get(task_id)
                    if pump is not None and not pump.done():
                        continue
                    # A finished task keeps its pump resident (it waits for a
                    # possible resume); only a missing pump needs starting.
                    if task_id in self.controller.states:
                        self._pumps[task_id] = asyncio.create_task(self._pump(task_id), name=f"aivela-events-{task_id}")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - supervision must outlive one bad task
                log.exception("event bridge supervision failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.poll_s)
            except TimeoutError:
                pass

    # ------------------------------------------------------------------- pump
    async def _pump(self, task_id: str) -> None:
        seen = self._seen.setdefault(task_id, set())
        assert self._stop is not None
        while not self._stop.is_set():
            try:
                async for event in self.backend.events(task_id):
                    key = event.event_id or f"{event.kind}@{event.seq}"
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        await self.controller.on_event(task_id, event)
                    except KeyError:
                        # The controller dropped the task while the pump ran.
                        return
                    self.delivered.append((task_id, event.kind))
            except asyncio.CancelledError:
                raise
            except KeyError:
                return  # unknown task: the backend dropped it too
            except Exception:  # noqa: BLE001 - one bad event must not end the bridge
                log.exception("event pump for %s failed", task_id)
            if self._stop.is_set() or task_id not in self.controller.states:
                return
            # The iterator ends when the backend marks the task finished. If
            # the backend ended in an unknown state (stream lost, server
            # unreachable), tell the controller so it never keeps pretending
            # the task is still running. Real durable events already mark
            # done/failed; this only fills the unknown gap.
            try:
                backend_state = getattr(self.backend, "_tasks", {}).get(task_id)
                status = getattr(backend_state, "status", None) if backend_state is not None else None
                if (
                    backend_state is not None
                    and getattr(backend_state, "completion_notified", False)
                    and status in ("unknown", "failed")
                ):
                    controller_state = self.controller.states.get(task_id)
                    if controller_state is not None and controller_state.status not in (
                        "done",
                        "failed",
                        "cancelled",
                        "stopped",
                        "unknown",
                    ):
                        kind = "session.next.step.failed" if status == "failed" else "session.unknown"
                        # NormalizedEvent shape without importing the runtime
                        # module here (keeps the bridge generic).
                        from ..runtime.opencode.events import NormalizedEvent

                        synthetic = NormalizedEvent(
                            kind=kind,
                            session_id=controller_state.task_id,
                            event_id=f"bridge:terminal:{task_id}:{status}",
                            seq=None,
                            timestamp=None,
                            data={},
                        )
                        key = synthetic.event_id
                        if key not in seen:
                            seen.add(key)
                            await self.controller.on_event(task_id, synthetic)
                            self.delivered.append((task_id, synthetic.kind))
            except KeyError:
                return
            except Exception:  # noqa: BLE001 - terminal notification must not kill the pump
                log.exception("event bridge terminal check for %s failed", task_id)
            if task_id not in self.controller.states:
                return
            if getattr(self.backend, "_tasks", {}).get(task_id) is None:
                return
            # The iterator ended at a completion. Stay resident: a resume
            # reopens the stream, and events already seen are deduplicated.
            await asyncio.sleep(self.poll_s)


__all__ = ["BackendEventBridge"]
