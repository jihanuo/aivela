"""Structured desktop state for one bound target: entities, changes, tools.

The state is in memory only; nothing here reads the screen or the UIA tree
itself. It receives the control tables the client already sends and gives
the task model a stable, bounded view with identity rules and change
tracking.
"""

from .changes import diff_tables, summarize
from .context import summary_for_model
from .entities import (
    AppIdentity,
    ControlRef,
    Resolution,
    WindowIdentity,
    entity_id_for,
    find,
    is_password_like,
    resolve,
    scrub,
)
from .store import EVENT_MERGE_S, FALLBACK_REFRESH_S, DesktopState, Scope
from .subscriber import DesktopStateSubscriber, element_table_payload, scope_from_info
from .tools import desktop_find_element, desktop_get_changes, desktop_get_state, desktop_resolve, desktop_wait_for

__all__ = [
    "AppIdentity",
    "ControlRef",
    "DesktopState",
    "DesktopStateSubscriber",
    "EVENT_MERGE_S",
    "FALLBACK_REFRESH_S",
    "Resolution",
    "Scope",
    "WindowIdentity",
    "desktop_find_element",
    "desktop_get_changes",
    "desktop_get_state",
    "desktop_resolve",
    "desktop_wait_for",
    "diff_tables",
    "element_table_payload",
    "entity_id_for",
    "find",
    "is_password_like",
    "resolve",
    "scope_from_info",
    "scrub",
    "summarize",
    "summary_for_model",
]
