"""Startup injection (R0/R1): what the app wires together when it starts.

Three independent switches (guide 8.3) decide what exists, so a failure or
a rollback in one leaves the others alone:

- ``planner_backend``: ``native`` (default) or ``opencode``.
- ``desktop_state_enabled``: the structured desktop view and its tools.
- ``task_control_enabled``: the background task table and the action journal.

The journal migration runs first. If it fails, the new features stay off
and the old database is kept; the native planner keeps working. The OpenCode
child is started once, only for the ``opencode`` backend, and only when an
explicit executable path is configured.

R1 adds the real desktop pieces around those parts, all optional so the
previous defaults are unchanged when nothing is injected: an authenticated
Session, the element-table subscriber, the act/authorize callbacks, the
bound scope, and the local input hook. The runtime then owns one DesktopState,
one TaskRuntime, one TaskController, one Recovery and one LiveAgent whose
delegate shares the same backend, journal and task mapping. Events reach the
controller from the backend's iterator through ``BackendEventBridge``, never
through a test-only side door.
"""

from __future__ import annotations

import time
import inspect
import logging
import os
import sys
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from pathlib import Path

from ..desktop_state import DesktopState, DesktopStateSubscriber, scope_from_info
from ..runtime.opencode.backend import OpenCodeBackend
from ..runtime.opencode.client import OpenCodeClient
from ..runtime.opencode.server import OpenCodeServer, ServerConfig
from ..tasks.actions import ActiveWriteBindings
from ..tasks.controller import FAILED, PAUSED, PAUSING, RUNNING, UPDATING, TaskController
from ..tasks.journal import JournalMigrationError, TaskJournal, open_journal
from ..tasks.recovery import EXECUTE, NEEDS_HUMAN, OBSERVE, SKIP, Recovery
from .event_bridge import BackendEventBridge
from .live import make_live_agent
from .mcp import ToolPolicy, opencode_mcp_config, restricted_bridge, write_opencode_config  # noqa: F401 - re-exported
from .selflock import TaskRuntime, session_act
from .task_control import TaskControlServer

log = logging.getLogger("aivela.integration.bootstrap")

PLANNER_BACKENDS = ("native", "opencode")
RECOVERY_OPTIONS = (SKIP, EXECUTE, OBSERVE, NEEDS_HUMAN)


@dataclass
class Settings:
    planner_backend: str = "native"
    desktop_state_enabled: bool = False
    task_control_enabled: bool = False
    opencode_bin: str | None = None
    # R2: which provider/model the OpenCode child is configured for. The key
    # itself is never a setting: it reaches only the child's environment.
    provider: str = "deepseek"
    model: str = "deepseek-flash"
    # V2: "legacy" keeps the V1.2 observe/act line tools; "structured" turns
    # on the structured computer-use gateway and its MCP tools (opt-in until
    # the real-device gate passes).
    computer_use: str = "legacy"
    cua_driver_bin: str | None = None

    @classmethod
    def from_config(cls, cfg: dict) -> "Settings":
        backend = cfg.get("planner_backend", "native")
        if backend not in PLANNER_BACKENDS:
            raise ValueError(f"planner_backend must be one of {PLANNER_BACKENDS}, not {backend!r}")
        unknown = set(cfg) - {
            "planner_backend",
            "desktop_state_enabled",
            "task_control_enabled",
            "opencode_bin",
            "provider",
            "model",
            "computer_use",
            "cua_driver_bin",
        }
        if unknown:
            raise ValueError(f"unknown settings: {sorted(unknown)}")
        provider = cfg.get("provider", "deepseek")
        model = cfg.get("model", "deepseek-flash")
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("provider must be a non-empty string")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string")
        computer_use = cfg.get("computer_use", "legacy")
        if computer_use not in ("legacy", "structured"):
            raise ValueError("computer_use must be 'legacy' or 'structured'")
        cua_driver_bin = cfg.get("cua_driver_bin")
        if cua_driver_bin is not None and (not isinstance(cua_driver_bin, str) or not cua_driver_bin.strip()):
            raise ValueError("cua_driver_bin must be a non-empty path or null")
        return cls(
            planner_backend=backend,
            desktop_state_enabled=bool(cfg.get("desktop_state_enabled", False)),
            task_control_enabled=bool(cfg.get("task_control_enabled", False)),
            opencode_bin=cfg.get("opencode_bin"),
            provider=provider.strip(),
            model=model.strip(),
            computer_use=computer_use,
            cua_driver_bin=cua_driver_bin.strip() if isinstance(cua_driver_bin, str) else None,
        )


@dataclass
class Runtime:
    settings: Settings
    journal: TaskJournal | None = None
    server: OpenCodeServer | None = None
    client: OpenCodeClient | None = None
    backend: OpenCodeBackend | None = None
    tasks: TaskRuntime | None = None
    mcp_config: Path | None = None
    expected_session: str | None = None
    notes: list[str] = field(default_factory=list)
    # R1: the desktop runtime. Every field is None unless it was assembled.
    session: object | None = None
    desktop_state: DesktopState | None = None
    table_subscriber: object | None = None
    controller: TaskController | None = None
    recovery: Recovery | None = None
    live_agent: object | None = None
    event_bridge: BackendEventBridge | None = None
    local_input_stop: object | None = None
    task_control: TaskControlServer | None = None
    active_bindings: ActiveWriteBindings | None = None
    interrupted_actions: list[str] = field(default_factory=list)
    recovery_options: list[dict] = field(default_factory=list)
    # V2 structured computer use: the gateway and its driver, when enabled.
    computer_use: object | None = None
    cua_driver: object | None = None

    def note(self, text: str) -> None:
        self.notes.append(text)
        log.info("%s", text)

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        """What the UI may show: the actual switch values, why one is off,
        and the live task states. Plain data, safe to hand to Rust."""
        snapshots: dict[str, dict] = {}
        if self.controller is not None:
            snapshots = {tid: state.snapshot() for tid, state in self.controller.states.items()}
        pausing = sorted(tid for tid, s in snapshots.items() if s["status"] == PAUSING)
        paused = sorted(tid for tid, s in snapshots.items() if s["status"] in (PAUSED, UPDATING))
        failed = sorted(tid for tid, s in snapshots.items() if s["status"] == FAILED)
        current = next(
            (tid for tid, s in snapshots.items() if s["status"] == RUNNING),
            next((tid for tid in (pausing + paused) if tid), None),
        )
        pending_verification = [
            {
                "task_id": option["task_id"],
                "action_id": option["action_id"],
                "decision": option["decision"],
                "reason": option["reason"],
            }
            for option in self.recovery_options
            if option["decision"] in (OBSERVE, NEEDS_HUMAN)
        ]
        state = self.desktop_state
        desktop = {
            "enabled": state is not None,
            "authorized": bool(state.authorized) if state is not None else False,
            "reason": None if state is not None else "desktop_state_enabled is false",
        }
        if state is not None:
            desktop.update(state.current())
        task_control = {
            "enabled": self.controller is not None,
            "journal": self.journal is not None,
            "dispatch_entry": self.task_control is not None,
            "tasks": len(snapshots),
            "reason": None
            if self.controller is not None
            else "off: it needs task_control_enabled, a journal, an act path and the OpenCode backend",
        }
        computer_use: dict = {"enabled": self.computer_use is not None, "mode": self.settings.computer_use}
        if self.computer_use is not None:
            try:
                computer_use.update(self.computer_use.capabilities)
            except Exception:  # noqa: BLE001 - status must not fail on a capability read
                pass
        return {
            "backend": self.settings.planner_backend,
            "opencode_bin": self.settings.opencode_bin,
            "connected": self.client is not None and self.server is not None,
            "server_running": getattr(self.server, "proc", None) is not None,
            "desktop_state": desktop,
            "task_control": task_control,
            "computer_use": computer_use,
            "current_task": current,
            "pausing": pausing,
            "paused": paused,
            "pending_verification": pending_verification,
            "failed": failed,
            "features": {
                "planner_backend": {"value": self.settings.planner_backend, "enabled": True},
                "desktop_state": desktop,
                "task_control": task_control,
                "computer_use": computer_use,
                "recovery": {"enabled": self.recovery is not None, "options": len(self.recovery_options)},
            },
            "notes": list(self.notes),
        }

    # ----------------------------------------------------------------- close
    async def close(self) -> None:
        """Shutdown in the order the guide requires: local input first, then
        the external sessions, then the journal, then this process's own
        children. The OpenCode server was started once by ``bootstrap`` and
        is stopped once here, never per voice turn or reconnect."""
        # 1. Local input: release held keys, deny pending confirmations and
        #    stop new dispatch before anything external is touched.
        if self.local_input_stop is not None:
            try:
                # Same hook as TaskController.stop: it takes the task id,
                # and ``None`` means "not one task, the whole app".
                result = self.local_input_stop(None)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 - shutdown continues
                self.note(f"local input stop failed: {exc}"[:200])
        # 2. Stop following events, then interrupt the external sessions once.
        if self.event_bridge is not None:
            try:
                await self.event_bridge.stop()
            except Exception as exc:  # noqa: BLE001
                self.note(f"event bridge stop failed: {exc}"[:200])
        if self.controller is not None:
            try:
                await self.controller.shutdown()
            except Exception as exc:  # noqa: BLE001
                self.note(f"task shutdown failed: {exc}"[:200])
        elif self.tasks is not None and self.backend is not None:
            for task_id, task in list(self.tasks.tasks.items()):
                if task.status in (RUNNING, PAUSING, UPDATING):
                    try:
                        await self.backend.interrupt(task_id)
                    except Exception as exc:  # noqa: BLE001
                        self.note(f"interrupting {task_id} failed: {exc}"[:200])
        # 2b. The loopback entry stops accepting new dispatches once the tasks
        # are frozen; in-flight calls were waited for above.
        if self.task_control is not None:
            try:
                await self.task_control.stop()
            except Exception as exc:  # noqa: BLE001
                self.note(f"task control stop failed: {exc}"[:200])
        # 2c. The V2 computer-use driver child: closing it stops the Cua Driver
        # MCP session (stdin EOF ends its runtime). No action is replayed.
        if self.computer_use is not None:
            try:
                if hasattr(self.computer_use, "emergency_stop"):
                    self.computer_use.emergency_stop("runtime closing")
            except Exception:  # noqa: BLE001
                pass
            try:
                await self.computer_use.close()
            except Exception as exc:  # noqa: BLE001
                self.note(f"computer use close failed: {exc}"[:200])
            self.computer_use = None
        # 3. The record is committed before our own children disappear.
        if self.journal is not None:
            try:
                self.journal.flush()
            except Exception as exc:  # noqa: BLE001
                self.note(f"journal flush failed: {exc}"[:200])
        # 4. Own children and the token-bearing config, in that order.
        if self.backend is not None:
            await self.backend.close()
        if self.client is not None:
            await self.client.aclose()
        if self.server is not None:
            await self.server.stop()
        # The config carries the brain token; remove it once its child is gone.
        if self.mcp_config is not None:
            self.mcp_config.unlink(missing_ok=True)
            self.mcp_config = None


def build_recovery_plan(recovery: Recovery, evidence: dict | None = None) -> list[dict]:
    """Classify every unfinished task from the journal, without running it.

    ``verify_last`` decides skip / execute / observe / needs_human. The
    caller gets the options; nothing is resumed or re-executed here.
    """
    options: list[dict] = []
    evidence = evidence or {}
    for entry in recovery.unfinished():
        task_id = entry["task_id"]
        decision = recovery.verify_last(task_id, evidence.get(task_id))
        options.append(
            {
                "task_id": task_id,
                "session": entry["session"],
                "actions": entry["actions"],
                "action_id": decision.action_id,
                "decision": decision.action,
                "reason": decision.reason,
                "options": list(RECOVERY_OPTIONS),
                "auto": False,
            }
        )
    return options


def _opencode_provider():
    """R2's provider module, when present. Kept lazy so this file keeps
    working against a base tree without the provider module."""
    try:
        from ..runtime.opencode import provider as provider_mod
    except ImportError:
        return None
    return provider_mod


def _provider_extra_env(provider: str) -> dict[str, str]:
    """Only the selected provider's credential env var, when it is set.

    Never a copy of this process's environment: the OpenCode child receives
    exactly the key for the provider the runtime was configured with."""
    provider_mod = _opencode_provider()
    lookup = getattr(provider_mod, "provider_credential_env", None) if provider_mod is not None else None
    if not callable(lookup):
        return {}
    name = lookup(provider)
    if not isinstance(name, str) or not name:
        return {}
    value = os.environ.get(name)
    return {name: value} if value else {}


async def _cleanup_partial(rt: Runtime) -> None:
    """Release every resource a failed/cancelled bootstrap already created,
    in the same order as Runtime.close, without raising into the caller."""
    for step in (
        rt.event_bridge.stop if rt.event_bridge is not None else None,
        rt.controller.shutdown if rt.controller is not None else None,
        rt.task_control.stop if rt.task_control is not None else None,
        rt.computer_use.close if rt.computer_use is not None else None,
    ):
        if step is not None:
            try:
                await step()
            except Exception:  # noqa: BLE001 - cleanup continues
                pass
    if rt.task_control is not None:
        rt.task_control = None
    if rt.computer_use is not None:
        rt.computer_use = None
    if rt.journal is not None:
        try:
            rt.journal.flush()
        except Exception:  # noqa: BLE001
            pass
    if rt.backend is not None:
        try:
            await rt.backend.close()
        except Exception:  # noqa: BLE001
            pass
        rt.backend = None
    if rt.client is not None:
        try:
            await rt.client.aclose()
        except Exception:  # noqa: BLE001
            pass
        rt.client = None
    if rt.server is not None:
        try:
            await rt.server.stop()
        except Exception:  # noqa: BLE001
            pass
        rt.server = None
    if rt.mcp_config is not None:
        try:
            rt.mcp_config.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        rt.mcp_config = None


def _journal_prepare(journal):
    """Write-ahead journal boundary for structured actions (R1 P0).

    Called inside the gateway's machine lease and target lock immediately
    before ``driver.invoke``. The prepared and executing records must be
    durably committed first; any journal error propagates to the gateway,
    which refuses the action without dispatching it (journal failure = no
    write)."""

    def prepare(record: dict) -> None:
        if journal is None or not isinstance(record, dict):
            return
        action_id = str(record.get("action_id") or "")[:64]
        task_id = str(record.get("task_id") or "")[:64]
        if not action_id or not task_id:
            raise RuntimeError("an action needs an action_id and task_id for the journal")
        journal.require_migrated()
        revision = int(record.get("task_revision") or 0)
        # Duplicate delivery of the same action id must not insert twice.
        if journal.action(action_id) is None:
            evidence: dict = {"count": 1}
            visual = record.get("visual")
            if isinstance(visual, dict):
                for src, dst in (
                    ("mark_id", "visual_mark_id"),
                    ("mark_source", "visual_source"),
                    ("mark_kind", "visual_kind"),
                    ("confidence", "visual_confidence"),
                    ("capture_revision", "visual_capture_revision"),
                    ("coordinate_space", "visual_coordinate_space"),
                    ("text_length", "visual_text_length"),
                ):
                    value = visual.get(src)
                    if isinstance(value, (str, int, float, bool)):
                        evidence[dst] = value
                bbox = visual.get("bbox")
                if isinstance(bbox, dict):
                    evidence["visual_bbox"] = [bbox.get(k) for k in ("x", "y", "w", "h") if isinstance(bbox.get(k), int)]
            journal.record_prepared(
                action_id,
                task_id,
                revision,
                f"desktop:{record.get('action')}",
                record.get("entity_id"),
                evidence,
            )
        journal.mark_executing(action_id)

    return prepare


def _journal_action_sink(journal):
    """Terminal outcome of one structured gateway action in the same
    TaskJournal the legacy path uses. Never raises: the durable pre-dispatch
    boundary above is what protects the write."""

    def sink(record: dict) -> None:
        if journal is None or not isinstance(record, dict):
            return
        action_id = str(record.get("action_id") or "")[:64]
        task_id = str(record.get("task_id") or "")[:64]
        if not action_id or not task_id:
            return
        try:
            revision = int(record.get("task_revision") or 0)
            status = record.get("status")
            reason = str(record.get("reason") or "")[:200]
            if journal.action(action_id) is None:
                # Defensive: a terminal record without a prepared row (e.g.
                # a call that was refused before dispatch) is still recorded
                # honestly as failed, never as verified.
                journal.record_prepared(
                    action_id, task_id, revision, f"desktop:{record.get('action')}",
                    record.get("entity_id"), {"count": 1},
                )
            if status == "verified":
                journal.mark_succeeded(action_id, {"result_count": 1})
                verification = record.get("verification")
                source = (str(verification.get("source") or "native_readback")
                          if isinstance(verification, dict) else "native_readback")[:40]
                journal.mark_verified(action_id, {"done": True, "source": source})
            elif status == "failed":
                journal.mark_failed(action_id, {"error": reason or "verification unsatisfied"})
            elif status in ("refused", "stale", "ambiguous", "needs_confirmation"):
                journal.mark_failed(action_id, {"error": reason or status, "status": status})
            else:
                journal.mark_unknown(action_id, reason or "sent, result unverified")
        except Exception:  # noqa: BLE001 - an audit write must not break the action result
            pass

    return sink

async def bootstrap(
    settings: Settings,
    *,
    task_store=None,
    act=None,
    config_dir: str | Path | None = None,
    workdir: str | Path | None = None,
    data_dir: str | Path | None = None,
    mcp_port: int | None = None,
    mcp_token: str | None = None,
    tool_policy: ToolPolicy | None = None,
    mcp_python: str | None = None,
    expected_session: str | None = None,
    session=None,
    table_subscriber=None,
    scope=None,
    authorize=None,
    local_stop=None,
    live_backend=None,
    resolver=None,
    decider=None,
    agent_kwargs: dict | None = None,
    pause_grace_s: float = 2.0,
    recovery_evidence: dict | None = None,
    computer_use_driver=None,
    computer_use_window_allowed=None,
    authorize_write=None,
    request_confirmation=None,
) -> Runtime:
    """Wire the runtime. Every step is optional and independent; the native
    planner needs nothing but a Session and still works when all else fails.

    R1 injections: ``session`` (authenticated app Session), ``table_subscriber``
    (defaults to the desktop-state adapter over ``session.elements``),
    ``scope`` (the bound target), ``act``/``authorize`` (the real desktop
    write path and ``authorize(task_id, revision)`` permission check),
    ``local_stop`` (the input hook, called as ``local_stop(task_id)`` and with
    ``None`` on app exit) and the live agent collaborators. With none of them
    the previous assembly is unchanged.
    """
    rt = Runtime(settings)
    rt.session = session
    rt.local_input_stop = local_stop
    # 1. The journal: migrate first; on failure the new features stay off.
    if task_store is not None:
        try:
            rt.journal = open_journal(task_store)
        except JournalMigrationError as exc:
            rt.note(f"task journal disabled: {exc}")
            if settings.task_control_enabled:
                rt.note("task control is off because the journal is not available")
                settings.task_control_enabled = False
    elif settings.task_control_enabled:
        rt.note("task control is off: no task store was given")
        settings.task_control_enabled = False
    # 1b. The structured desktop view and its one element-table adapter. The
    # conversion lives in desktop_state; bootstrap only attaches the sink.
    if settings.desktop_state_enabled:
        rt.desktop_state = DesktopState()
        sink = (
            table_subscriber
            if table_subscriber is not None
            else DesktopStateSubscriber(rt.desktop_state, scope=scope)
        )
        rt.table_subscriber = sink
        if session is not None:
            elements = getattr(session, "elements", None)
            if elements is not None and hasattr(elements, "subscriber"):
                try:
                    # The injection point the public store offers. An
                    # explicitly passed subscriber wins over whatever the
                    # Session happened to carry.
                    elements.subscriber = sink
                except Exception as exc:  # noqa: BLE001 - the capture path continues
                    rt.note(f"desktop state tables are off: cannot attach the subscriber: {exc}"[:200])
        bound = scope_from_info(scope) if scope is not None else getattr(sink, "scope", None)
        if bound is not None and authorize is not None and bound.task_id is not None:
            try:
                allowed = authorize(bound.task_id, bound.task_revision)
            except Exception as exc:  # noqa: BLE001
                rt.note(f"desktop state authorization failed: {exc}"[:200])
                allowed = False
            if not allowed:
                rt.note("desktop state is off: the scope is not authorized for this task")
                rt.desktop_state.revoke()
    elif table_subscriber is not None or scope is not None:
        rt.note("desktop state is off: desktop_state_enabled is false")
    # 2. The task table exists before the OpenCode child starts: the config
    # names the loopback control entry, and the child may connect as soon as
    # it is spawned. The act path comes from the caller, or from the real
    # Session when one was injected.
    act_path = act if act is not None else (session_act(session) if session is not None else None)
    if settings.task_control_enabled and rt.journal is not None and act_path is not None:
        rt.tasks = TaskRuntime(act=act_path, journal=rt.journal, authorize=authorize)
        rt.active_bindings = ActiveWriteBindings()
    elif settings.task_control_enabled:
        rt.note("task control is off: it needs a journal and an act path")
        settings.task_control_enabled = False
    try:
        # 2b. One loopback task-control entry in this process, bound to the one
        # Brain session. The MCP child talks to it; it never builds a task table
        # or a desktop lock of its own.
        if (
            rt.tasks is not None
            and settings.planner_backend == "opencode"
            and expected_session
            and session is not None
        ):
            rt.task_control = TaskControlServer(
                rt.tasks,
                session=session,
                bindings=rt.active_bindings,
                expected_session=expected_session,
            )
            await rt.task_control.start()
            rt.note("task dispatch entry listening on 127.0.0.1")
        # 2c. V2 structured computer use: one gateway over the Cua Driver when
        # the feature flag asks for it. A missing or incompatible driver is a
        # clear startup failure, never a silent switch back to the legacy path.
        if settings.computer_use == "structured":
            from freefall.computer_use import ComputerUseGateway, ScopePolicy
            from freefall.computer_use.drivers import BrowserAdapter, CuaDriver, HybridDriver
            from freefall.computer_use.presentation import PresentationHub

            # A unique session generation per runtime start: the overlay clears
            # and resets its sequence gate when a newer generation arrives, so a
            # restarted runtime's feedback is never blocked by an old clear and
            # old-generation upserts can never revive.
            presentation_hub = PresentationHub(session_generation=int(time.time() * 1000))
            from freefall.computer_use.context import ContextProjection

            context_projection = ContextProjection()
            visual_authorized = os.environ.get("AIVELA_VISUAL_FALLBACK", "").strip().lower() in (
                "1", "true", "yes", "on",
            )
            visual_fallback = None
            if visual_authorized:
                from freefall.computer_use.visual import (
                    RapidOcrEngine, ScreenCapture, VisualFallback, Win32VisualExecutor,
                )

                omni_detector = None
                if os.environ.get("AIVELA_OMNIPARSER_V3", "").strip().lower() in ("1", "true", "yes", "on"):
                    try:
                        from freefall.computer_use.visual.icon_detector import OmniParserV3Detector

                        omni_detector = OmniParserV3Detector()
                        if not omni_detector.available():
                            rt.note("OmniParser v3 requested but unavailable (weights/runtime missing)")
                            omni_detector = None
                    except Exception as exc:  # noqa: BLE001 - optional detector
                        rt.note(f"OmniParser v3 unavailable: {str(exc)[:120]}")
                        omni_detector = None
                visual_fallback = VisualFallback(
                    capture=ScreenCapture(),
                    ocr=RapidOcrEngine(),
                    executor=Win32VisualExecutor(),
                    icon_detector=omni_detector,
                )
                if not visual_fallback.available():
                    rt.note("visual fallback requested but local OCR/capture is unavailable")
                else:
                    rt.note("visual fallback enabled (explicit local authorization)"
                            + (" + OmniParser v3 icon detector" if omni_detector is not None else ""))

            policy = ScopePolicy(authorize=authorize, window_allowed=computer_use_window_allowed)
            driver = computer_use_driver
            if driver is None:
                primary = CuaDriver(
                    command=settings.cua_driver_bin or None,
                    session_label=expected_session or "aivela",
                )
                profile_root = (Path(data_dir) / "browser-profiles") if data_dir else None
                from freefall.computer_use.drivers.browser import (
                    BrowserUrlPolicy, browser_policy_from_config,
                )

                try:
                    browser_policy = browser_policy_from_config(data_dir)
                except Exception as exc:  # noqa: BLE001 - invalid user config falls back to loopback-only
                    browser_policy = BrowserUrlPolicy()
                    rt.note(f"browser policy config ignored: {str(exc)[:120]}")
                driver = HybridDriver(primary, BrowserAdapter(profile_root=profile_root, url_policy=browser_policy))
            gateway = ComputerUseGateway(
                driver,
                authorize=policy.authorize,
                authorize_write=authorize_write,
                window_allowed=policy.window_allowed,
                on_prepare=_journal_prepare(rt.journal),
                on_action=_journal_action_sink(rt.journal),
                presentation=presentation_hub,
                session_label=expected_session or "aivela",
                allow_batch=True,
                request_confirmation=request_confirmation,
                context=context_projection,
                visual=visual_fallback,
                visual_authorized=visual_authorized,
                parallel_scheduling=os.environ.get("AIVELA_PARALLEL_SCHEDULING", "").strip().lower()
                in ("1", "true", "yes", "on"),
                cross_process_resources=os.environ.get("AIVELA_CROSS_PROCESS_RESOURCES", "").strip().lower()
                in ("1", "true", "yes", "on"),
            )
            await gateway.start()
            gateway.start_refresh()
            rt.computer_use = gateway
            rt.cua_driver = driver
            rt.note(f"computer use: structured driver {getattr(driver, 'generation', '')}")
        # 3. The backend: only an explicit executable starts an OpenCode child.
        if settings.planner_backend == "opencode":
            if not settings.opencode_bin:
                raise ValueError("planner_backend 'opencode' needs opencode_bin (the pinned executable path)")
            if not Path(settings.opencode_bin).is_file():
                raise ValueError(f"OpenCode executable not found: {settings.opencode_bin}")
            config_kwargs = dict(
                executable=settings.opencode_bin,
                workdir=Path(workdir or ".") / "opencode-work",
                config_dir=Path(config_dir or ".") / "opencode-config",
                data_dir=Path(data_dir or ".") / "opencode-data",
            )
            if "extra_env" in {f.name for f in dataclass_fields(ServerConfig)}:
                extra_env = _provider_extra_env(settings.provider)
                if extra_env:
                    config_kwargs["extra_env"] = extra_env
            config = ServerConfig(**config_kwargs)
            rt.server = OpenCodeServer(config)
            rt.expected_session = expected_session
            # Prepare the restricted config before the child starts: OpenCode
            # reads it once at boot and does not reload it. This also replaces (or
            # removes) whatever an earlier crashed run left behind. The config
            # carries the loopback entry's port and per-run token.
            control = rt.task_control.info() if rt.task_control is not None else None
            prepared = prepare_opencode_config(
                config.config_dir,
                mcp_port=mcp_port,
                mcp_token=mcp_token,
                mcp_python=mcp_python,
                expected_session=expected_session,
                task_control=(control.port, control.token) if control is not None else None,
                provider=settings.provider,
                model=settings.model,
                computer_use=settings.computer_use,
            )
            rt.mcp_config = prepared
            try:
                await rt.server.start()
            except BaseException:
                # A failed startup must not leave a token-bearing config behind.
                if rt.task_control is not None:
                    await rt.task_control.stop()
                    rt.task_control = None
                if prepared is not None:
                    prepared.unlink(missing_ok=True)
                    rt.mcp_config = None
                raise
            rt.client = OpenCodeClient(rt.server.base_url, rt.server.password)
            rt.client.check_version(await rt.client.health())
            # provider+model selects the v1 tool-capable route (OpenCode
            # 1.19.6's v2 prompt omits MCP tools; the v1 message route
            # exposes the restricted desktop MCP tools to the model).
            rt.backend = OpenCodeBackend(
                rt.client,
                provider=settings.provider,
                model=settings.model,
            )
        elif settings.opencode_bin:
            rt.note("opencode_bin is set but planner_backend is native: nothing is started")
        # 3b. Controller: one backend, one runtime, one journal, one binding
        # table. Native mode has no delegated backend, so it stays off rather
        # than pretending.
        if rt.backend is not None and rt.tasks is not None:
            rt.controller = TaskController(
                rt.backend,
                rt.tasks,
                rt.journal,
                local_stop=local_stop,
                pause_grace_s=pause_grace_s,
                bindings=rt.active_bindings,
                origin=expected_session,
            )
        elif rt.tasks is not None:
            rt.note("task control is limited to direct writes: no OpenCode backend for delegated tasks")
        if rt.controller is not None and rt.computer_use is not None:
            # Task end/cancel/stop drops structured subscriptions and annotations
            # and wakes the refresh coordinator; nothing keeps polling after it.
            rt.controller.on_terminal = lambda task_id: rt.computer_use.clear_task(task_id)
        # 3c. Recovery: classify what the restart found. Options only; nothing is
        # re-run without the user confirming one.
        if rt.journal is not None:
            rt.recovery = Recovery(rt.journal, rt.backend)
            rt.interrupted_actions = rt.recovery.mark_interrupted()
            rt.recovery_options = build_recovery_plan(rt.recovery, recovery_evidence)
        # 3d. The UI v1.2 read/control surface: the entry was started before the
        # controller existed (the child may connect at once), so it is handed the
        # real objects here. Until then its capabilities report them as absent.
        if rt.task_control is not None:
            rt.task_control.attach(
                controller=rt.controller,
                desktop_state=rt.desktop_state,
                recovery=rt.recovery,
                computer_use=rt.computer_use,
            )
        # 4. The live agent, when the app gave us its backend. Delegation goes
        # through the same controller and task mapping.
        if session is not None and live_backend is not None:
            try:
                rt.live_agent = make_live_agent(
                    session,
                    live_backend,
                    resolver,
                    decider,
                    planner_backend=settings.planner_backend,
                    opencode_backend=rt.backend,
                    journal=rt.journal,
                    runtime=rt.tasks,
                    controller=rt.controller,
                    **(agent_kwargs or {}),
                )
            except Exception as exc:  # noqa: BLE001 - the native planner still works
                rt.note(f"live agent is off: {exc}"[:200])
                rt.live_agent = None
        elif session is not None and settings.planner_backend == "opencode":
            rt.note("live agent is off: no live backend was given")
        # 5. Real backend events drive the controller; the server is not
        # restarted for a reconnect (the backend re-subscribes itself).
        if rt.backend is not None and rt.controller is not None:
            rt.event_bridge = BackendEventBridge(rt.backend, rt.controller)
            rt.event_bridge.start()
        return rt
    except BaseException:
        await _cleanup_partial(rt)
        raise


def prepare_opencode_config(
    config_dir: str | Path,
    *,
    mcp_port: int | None = None,
    mcp_token: str | None = None,
    mcp_python: str | None = None,
    expected_session: str | None = None,
    task_control: tuple[int, str] | None = None,
    provider: str = "deepseek",
    model: str = "deepseek-flash",
    computer_use: str | None = None,
) -> Path | None:
    """Write this instance's restricted config before OpenCode starts.

    Returns the written path, or None when no MCP server is configured and a
    stale ``opencode.json`` was removed instead. ``write_opencode_config``
    runs ``assert_restricted`` before anything reaches disk. The interpreter is
    the Brain process's own absolute executable unless the caller pinned one.

    ``provider``/``model`` select the DeepSeek entry when R2's provider module
    is present; on a base tree without it the previous MCP-only config is
    written unchanged. The key value is never written here."""
    path = Path(config_dir) / "opencode.json"
    if mcp_port is None or mcp_token is None:
        path.unlink(missing_ok=True)
        return None
    python = str(Path(sys.executable).resolve()) if mcp_python is None else mcp_python
    mcp = opencode_mcp_config(
        mcp_port,
        mcp_token,
        python=python,
        expected_session=expected_session,
        task_control=task_control,
        computer_use=computer_use,
    )
    provider_mod = _opencode_provider()
    provider_cfg = None
    lookup = getattr(provider_mod, "opencode_provider_config", None) if provider_mod is not None else None
    if callable(lookup):
        provider_cfg = lookup(provider, model)
    params = inspect.signature(write_opencode_config).parameters
    kwargs = {}
    if "provider" in params:
        kwargs["provider"] = provider
    if "model" in params:
        kwargs["model"] = model
    if kwargs:
        return write_opencode_config(config_dir, mcp, **kwargs)
    if isinstance(provider_cfg, dict):
        # A provider module without the matching writer: still persist its
        # selection ahead of the MCP entry (the MCP keys win on conflict).
        return write_opencode_config(config_dir, {**provider_cfg, **mcp})
    return write_opencode_config(config_dir, mcp)


__all__ = [
    "PLANNER_BACKENDS",
    "RECOVERY_OPTIONS",
    "Runtime",
    "Settings",
    "bootstrap",
    "build_recovery_plan",
    "prepare_opencode_config",
]
