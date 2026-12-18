"""OpenCode Server runtime: process lifecycle, HTTP client, events, backend.

The modules are layered so each can be tested offline:

- ``server``: starts and stops one loopback ``opencode serve`` child.
- ``client``: the HTTP calls of the pinned version's ``/api`` surface.
- ``events``: normalizes its SSE stream and reconciles it with history.
- ``backend``: the task interface (submit, status, steer, interrupt,
  resume, events) Aivela's task controller talks to.

The version this was verified against is recorded in ``API_CONTRACT.md``.
"""

from .backend import OpenCodeBackend, TaskState
from .client import OpenCodeClient, OpenCodeError
from .events import NormalizedEvent, SessionEvents
from .server import OpenCodeServer, OpenCodeServerError, ServerConfig

__all__ = [
    "NormalizedEvent",
    "OpenCodeBackend",
    "OpenCodeClient",
    "OpenCodeError",
    "OpenCodeServer",
    "OpenCodeServerError",
    "ServerConfig",
    "SessionEvents",
    "TaskState",
]
