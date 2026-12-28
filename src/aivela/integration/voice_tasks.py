"""Trusted task binding and resolution for locally transcribed owner PTT."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field

from ..tasks.actions import ActionRefused
from ..tasks.controller import TERMINAL
from .intent_stream import IntentStream
from .live_coordinator import _DEICTIC_RE, bound_voice_intent


@dataclass
class Ticket:
    request: dict
    generation: int
    scope: tuple
    epoch: int | None
    attempt: str | None
    was_running: bool
    consumed: bool = False
    reference: object = None
    stream: IntentStream = field(default_factory=IntentStream)
    observer: asyncio.Task | None = None
    last_observation_ns: int | None = None
    pending_hint: str = field(default="", repr=False)
    preview_closed: bool = False


class VoiceTasks:
    def __init__(self, hook, slot, entry):
        self.hook = hook
        self.slot = slot
        self.entry = entry
        self.session = slot.session
        self.controller = slot.runtime.controller

    def busy(self):
        return bool(self.slot.starting or self.hook._active_tasks(self.controller))

    def _reference(self, tid, pointer):
        """Capture one trusted selected control or unambiguous pointer hit.

        Never pass a title, frame, element value or client-supplied ID as a
        target. An overlapping protected control invalidates the pointer.
        """
        gateway = self.entry.computer_use
        anchor = self.entry._held_targets.get(tid)
        context = getattr(gateway, "context", None)
        if not anchor or context is None:
            return None
        try:
            window = gateway.env.windows[anchor[0]]
            if not 0 <= time.monotonic_ns() - window.observed_at_ns <= 2_500_000_000:
                return None
            selected, hits = [], []
            for eid, rec in window.entities.items():
                if rec.selected:
                    selected.append(eid)
                if pointer and rec.frame:
                    x, y, w, h = rec.frame
                    if x <= pointer[0] < x + w and y <= pointer[1] < y + h:
                        if rec.secure or rec.ambiguous:
                            return None
                        if rec.actions:
                            hits.append(eid)
            choices = selected or hits
            if len(choices) != 1 or not re.fullmatch(r"el_\d+", choices[0]):
                return None
            eid = choices[0]
            rec = window.entities[eid]
            if rec.secure or rec.ambiguous or rec.enabled is False:
                return None
            context.sync_registry(gateway.env, active_window=anchor[0],
                                  selection_entity_id=eid if selected else None,
                                  pointer_entity_id=eid if not selected else None)
            return context.capture_anchor(window_id=anchor[0]), eid, rec.fingerprint
        except Exception:
            return None

    def _resolve(self, ticket):
        if ticket.reference is None:
            return None
        saved, eid, fingerprint = ticket.reference
        gateway = self.entry.computer_use
        try:
            window = gateway.env.windows[saved.window_id]
            rec = window.entities[eid]
            if rec.secure or rec.ambiguous or rec.fingerprint != fingerprint or rec.enabled is False:
                return None
            if saved.selection and not rec.selected:
                return None
            gateway.context.sync_registry(gateway.env, active_window=saved.window_id)
            match = gateway.context.resolve("这个", anchor=saved, active_window=saved.window_id)
            if match.status == "resolved" and match.chosen and match.chosen["entity_id"] == eid:
                return eid
        except Exception:
            pass
        return None

    def current(self, d, *, takeover=False):
        tid, revision = d.get("task_id"), d.get("revision")
        if tid is None and revision is None and d.get("intent") == "enqueue" and not self.busy():
            return None
        state = self.controller.states.get(tid) if isinstance(tid, str) else None
        if (not state or state.status in TERMINAL or type(revision) is not int or revision < 0
                or (revision != state.revision and not (takeover and revision < state.revision))):
            raise ActionRefused("voice target changed")
        return state

    def takeover(self, data):
        if self.hook._active is not self.slot or not self.slot.active:
            raise ValueError("session changed")
        try:
            state = self.current(data, takeover=True)
        except ActionRefused as exc:
            # A physical event may reach the owner after the task's terminal
            # snapshot. Reject just this event, not the entire WebSocket.
            raise ValueError("takeover target changed") from exc
        self.entry.freeze_input(state.task_id, "user_takeover")

    def begin(self, data):
        scope = self.hook._scope_key(self.slot)
        if self.hook._scope_problem(self.slot, scope) or not self.entry._capabilities()["bound_ptt_v1"]:
            raise ActionRefused("voice unavailable")
        state = self.current(data)
        tid = data.get("task_id")
        running = state is not None and state.status == "running"
        epoch = attempt = None
        if state is not None:
            binding = self.controller.bindings.binding_for_task(tid)
            if not binding or self.slot.task_scopes.get(tid) != scope:
                raise ActionRefused("task attempt unavailable")
            attempt = binding.attempt_id
            epoch = self.entry.freeze_input(tid, "voice")
        ticket = Ticket(dict(data), self.slot.stop_generation, scope, epoch, attempt, running)
        ticket.reference = self._reference(tid, data.get("pointer_xy"))
        # Start a scoped read at speech onset, even without a partial ASR model.
        gateway = self.entry.computer_use
        if (data.get("source") == "live" and self.entry._held_targets.get(tid)
                and callable(getattr(gateway, "observe", None))):
            ticket.observer = asyncio.create_task(self._observe_while_held(ticket, gateway))
        return ticket, {
            "dispatch_blocked": True,
            "writer_in_flight": bool(state and self.entry.writer_in_flight(tid)),
            "pause_reasons": sorted(state.pause_reasons) if state else [],
        }

    def _preview_allowed(self, ticket):
        d = ticket.request
        tid = d.get("task_id")
        state = self.controller.states.get(tid)
        return bool(
            not ticket.preview_closed and ticket.was_running and not d.get("draft") and d["intent"] == "revise"
            and self.hook._active is self.slot and self.slot.active and not self.slot.stopping
            and state and state.status not in TERMINAL and state.revision == d["revision"]
            and set(state.pause_reasons) == {"voice"} and self._valid(ticket, state)
            and not self.entry.writer_in_flight(tid)
        )

    async def _observe_while_held(self, ticket, gateway):
        """One read at a time, anchored to the original window. Never retarget."""
        try:
            while self._preview_allowed(ticket) and self.entry.computer_use is gateway:
                tid = ticket.request["task_id"]
                async with asyncio.timeout(0.8):
                    if not await self.entry.refresh_held_target(tid):
                        break
                if not self._preview_allowed(ticket) or self.entry.computer_use is not gateway:
                    break
                ticket.last_observation_ns = time.monotonic_ns()
                if ticket.pending_hint:
                    hint, ticket.pending_hint = ticket.pending_hint, ""
                    self.preview(ticket, hint)
                elif ticket.stream.corroborated:
                    # A fast second partial can arrive before the stability
                    # interval ends. Recheck it against a fresh observation.
                    self.preview(ticket, ticket.stream.previous)
                await asyncio.sleep(0.18 if not ticket.stream.visible else 0.45)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Loss of read capability must not disarm voice cancellation.
            pass
        ticket.last_observation_ns = None
        ticket.pending_hint = ""
        if getattr(gateway, "presentation", None):
            ticket.stream.clear(gateway.presentation)

    def preview(self, ticket, text):
        if not text:
            ticket.preview_closed = True
            ticket.pending_hint = ""
            if ticket.observer:
                ticket.observer.cancel()
        gateway = self.entry.computer_use
        if not getattr(gateway, "presentation", None):
            return
        d = ticket.request
        tid = d.get("task_id")
        anchor = self.entry._held_targets.get(tid)
        if not text or not anchor or not self._preview_allowed(ticket):
            if text and ticket.observer:
                ticket.observer.cancel()
            ticket.stream.clear(gateway.presentation)
            return
        if callable(getattr(gateway, "observe", None)):
            if ticket.observer is None:
                ticket.observer = asyncio.create_task(self._observe_while_held(ticket, gateway))
            if ticket.observer.done():
                ticket.stream.clear(gateway.presentation)
                return
            if (ticket.last_observation_ns is None
                    or time.monotonic_ns() - ticket.last_observation_ns > 900_000_000):
                ticket.pending_hint = text
                ticket.stream.clear(gateway.presentation)
                return
        ticket.stream.update(gateway, d, anchor[0], text, self._resolve(ticket))

    def abort(self, ticket):
        tid = ticket.request.get("task_id")
        state = self.controller.states.get(tid)
        if state and state.status not in TERMINAL and "voice" in state.pause_reasons:
            self.controller.release_voice(tid, ticket.epoch)
            if not state.pause_reasons:
                self.controller.hold(tid, "review")

    def _valid(self, ticket, state):
        if ticket.request.get("source") == "live":
            turns = self.entry.voice_turns
            turn = turns.current
            if (not turn or turn.ticket is not ticket or turn.live_agent is not self.session.live
                    or not turns.live_ready() or turns.live_source.identity() != turn.live_identity):
                return False
        if (ticket.generation != self.slot.stop_generation or self.hook._scope_problem(self.slot, ticket.scope)):
            return False
        if state is None:
            return not self.busy()
        tid = state.task_id
        binding = self.controller.bindings.binding_for_task(tid)
        return (state.execution_epoch == ticket.epoch and binding and binding.frozen
                and binding.attempt_id == ticket.attempt and "voice" in state.pause_reasons
                and self.entry.target_revalidated(tid))

    async def final(self, ticket, text):
        d = ticket.request
        tid = d.get("task_id")
        cid = d["command_id"]
        if d.get("source") == "live":
            clause = getattr(self.session.live, "clause", None)
            if clause is not None and clause.claimed:
                if clause.turn.ticket is not ticket:
                    return "draft"
                # The isolated task owns any effect. Never fall back to
                # ordinary enqueue, even on a conflict, timeout or refusal.
                if bound_voice_intent(text, "revise", anchored=False) == "stop_all":
                    clause.cancel()
                    await self.session.stop()
                    return "status"
                return await clause.finish(text)
        if d.get("draft"):
            self.abort(ticket)
            return "draft"
        action = bound_voice_intent(text, d["intent"], anchored=ticket.reference is not None)
        try:
            state = self.current(d)
        except ActionRefused:
            self.abort(ticket)
            return "draft"
        if action == "stop_all" and self.hook._active is self.slot and ticket.generation == self.slot.stop_generation:
            ticket.consumed = True
            await self.session.stop()
            return "status"
        if action == "takeover" and state:
            self.takeover(d)
            self.abort(ticket)
            return "status"
        idle_live = state is None and d.get("source") == "live"
        if idle_live:
            # Require an explicit new-task prefix. Ambient conversation must
            # never become a queued job just because no task is running.
            match = re.fullmatch(r"(?:新任务|new task\b)[，,:：\s]*(.+)", text.strip(), re.I)
            if not match or not match[1].strip() or self.slot.queued or self.slot.queue_paused:
                self.abort(ticket)
                return "draft"
            text = match[1].strip()
            if (bound_voice_intent(text, "enqueue", anchored=False) != "enqueue"
                    or bound_voice_intent(text, "revise", anchored=False) != "draft"
                    or _DEICTIC_RE.search(text) or len(text.strip("，,:：。 ")) < 2):
                self.abort(ticket)
                return "draft"
            action = "enqueue"
        if action == "cancel" and state:
            if d.get("source") == "live" and not self._valid(ticket, state):
                self.abort(ticket)
                return "draft"
            ticket.consumed = True
            await self.entry._control("cancel", {"task_id": tid, "revision": state.revision, "command_id": cid}, None)
            return "submitted"
        if d.get("number_conflict"):
            self.abort(ticket)
            return "draft"
        if state and action != "draft" and not await self.entry.refresh_held_target(tid):
            if state.status not in TERMINAL:
                state.pause_reasons.add("target_changed")
            self.abort(ticket)
            return "draft"
        if not self._valid(ticket, state):
            self.abort(ticket)
            return "draft"
        if action in ("revise", "enqueue") and _DEICTIC_RE.search(text):
            target = self._resolve(ticket)
            if not target or action == "enqueue":
                self.abort(ticket)
                return "draft"
            text = f"{text}\n[Control at speech onset: {target}. Recheck this exact control before acting.]"
            if len(text) > 4000:
                self.abort(ticket)
                return "draft"
        if action == "draft" or (state is None and action not in ("enqueue", "silence")):
            self.abort(ticket)
            return "draft"
        if action in ("query", "silence", "enqueue"):
            ticket.consumed = True
            if state:
                restore = ticket.was_running and not self.entry.writer_in_flight(tid)
                if self.controller.journal is not None and not self.entry._last_action_ok(tid):
                    restore = False
                    state.pause_reasons.add("unverified_write")
                self.controller.release_voice(tid, ticket.epoch, restore=restore)
                if state.status == "running":
                    self.entry._held_targets.pop(tid, None)
            if action == "query":
                progress = self.controller.progress(tid)
                await self.session.emit("say", text=f"{state.status} · {progress.get('verified', 0)} verified")
                return "status"
            if action == "silence":
                return "status"
            result = await self.session.task_submitter(
                self.session, text, user=True, intent="enqueue", command_id=cid, mode=d["mode"], scope=d["scope"]
            )
            if idle_live and result.get("outcome") == "started":
                live = self.session.live
                started = result["task_id"]
                if (live is None or not self.entry.voice_turns.live_ready()
                        or self.entry.voice_turns.current is None
                        or self.entry.voice_turns.current.ticket is not ticket):
                    self.entry.freeze_input(started, "review")
                    return "draft"
                live.task = started
            return "submitted" if result.get("outcome") in ("started", "queued") else "draft"
        if action != "revise" or not state or state.status != "paused" or tid in self.entry._pending_control:
            self.abort(ticket)
            return "draft"
        ticket.consumed = True
        self.controller.release_voice(tid, ticket.epoch)
        result = await self.entry._control("update", {
            "task_id": tid, "revision": d["revision"], "instruction": text, "command_id": cid
        }, None)
        if state.status == "running":
            self.entry._held_targets.pop(tid, None)
        return "submitted" if result["outcome"] in ("applied", "applying") else "draft"
