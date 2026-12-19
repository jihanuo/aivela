"""Live two-way communication (P3): the OpenCode backend behind the live
agent's delegate hook.

The public LiveAgent (F4) keeps its native planner path and stays the
default. With a delegate injected, `task delegate` submits to the OpenCode
backend, and the completion note waits on the backend's completion event by
task id instead of on ``Session.job``. Each completion is announced once.

Progress notes carry verified facts only (counts from the action journal),
never the model's say-so. A tool start only updates the interface; nothing
is spoken per item. When the backend's state cannot be verified (the
stream ended, the server is gone), the note says the state is to be verified
instead of claiming a result.
"""

from __future__ import annotations

import logging
from typing import Any

from ..runtime.opencode.backend import OpenCodeBackend
from ..tasks.controller import TERMINAL
from ..tasks.journal import TaskJournal

log = logging.getLogger("aivela.integration.live")

UNKNOWN_STATES = {"unknown", "unreachable", "failed"}


def progress_note(journal: TaskJournal | None, task_id: str) -> str:
    """Verified progress from the journal: counts only, no model claims."""
    if journal is None:
        return ""
    rows = journal.actions(task_id)
    verified = [r for r in rows if r["status"] == "verified"]
    writes = [r for r in verified if r["operation"].startswith("act:")]
    if not writes:
        return ""
    return f"verified actions: {len(writes)}"


class OpenCodeDelegate:
    """The F4 ``Delegate`` protocol over the OpenCode backend."""

    def __init__(
        self,
        backend: OpenCodeBackend,
        journal: TaskJournal | None = None,
        *,
        runtime=None,
        controller=None,
    ):
        self.backend = backend
        self.journal = journal
        # The same task table and controller the app uses: a delegated job
        # and a user-started job share one mapping, and there is one creator.
        self.runtime = runtime
        self.controller = controller
        self.notes_sent: list[str] = []

    async def submit(self, text: str) -> dict:
        """The one submission path. With a controller, ``start`` owns the
        session, the control state and the journal binding; without one the
        delegate still adopts the task into the shared runtime."""
        if self.controller is not None:
            started = await self.controller.start(text)
            return {"task_id": started["task_id"], "state": started["status"]}
        result = await self.backend.submit(text)
        task_id = result["task_id"]
        if self.runtime is not None:
            self.runtime.adopt(task_id, result["session_id"], revision=0)
        return {"task_id": task_id, "state": result["status"]}

    async def status(self) -> list[dict]:
        out = []
        for task_id in self.backend.task_ids():
            snapshot = await self.backend.status(task_id)
            snapshot["progress"] = progress_note(self.journal, task_id)
            out.append(snapshot)
        return out

    async def cancel(self) -> None:
        for task_id in self.backend.task_ids():
            state = self.controller.states.get(task_id) if self.controller is not None else None
            if state is not None and state.status not in TERMINAL:
                await self.controller.cancel(task_id)
                continue
            backend_state = self.backend._state(task_id)
            if not backend_state.completion.is_set():
                await self.backend.interrupt(task_id)

    async def wait(self, task_id) -> dict:
        """One completion per task: the backend's event, then the note."""
        snapshot = await self.backend.wait(task_id)
        state = snapshot.get("status", "unknown")
        note = progress_note(self.journal, str(task_id))
        if state in UNKNOWN_STATES:
            note = (note + "; " if note else "") + "state to verify"
        elif note:
            note = f"{note}"
        self.notes_sent.append(str(task_id))
        return {"state": state, "notes": [note] if note else []}


def make_live_agent(
    session,
    live_backend,
    resolver,
    decider,
    *,
    planner_backend: str = "native",
    opencode_backend: OpenCodeBackend | None = None,
    journal: TaskJournal | None = None,
    runtime=None,
    controller=None,
    **agent_kwargs,
):
    """The live agent with the chosen planner path. ``native`` is the
    default and injects nothing; ``opencode`` injects the delegate."""
    from freefall.live.agent import LiveAgent

    delegate = None
    if planner_backend == "opencode":
        if opencode_backend is None:
            raise ValueError("planner_backend 'opencode' needs opencode_backend")
        delegate = OpenCodeDelegate(opencode_backend, journal, runtime=runtime, controller=controller)
    elif planner_backend != "native":
        raise ValueError(f"planner_backend must be native or opencode, not {planner_backend!r}")
    return LiveAgent(session, live_backend, resolver, decider, delegate=delegate, **agent_kwargs)


def note_text(task_id, result: dict) -> str:
    """The one note the live model gets when a delegated task ends."""
    notes = result.get("notes") or [""]
    return f"[Freefall note] Delegated task #{task_id} ended ({result['state']}): {notes[-1]}"[:500]


__all__ = ["OpenCodeDelegate", "make_live_agent", "note_text", "progress_note"]
