"""OpenCode Server runtime: process lifecycle, HTTP client, events, backend.

The modules are layered so each can be tested offline:

- ``server``: starts and stops one loopback ``opencode serve`` child.
- ``client``: the HTTP calls of the pinned version's API surface.
- ``events``: normalizes its SSE stream and reconciles it with history.
- ``provider``: the DeepSeek provider catalogue, validation and the
  ``opencode.json`` provider block (endpoint, model, env credential ref).
- ``backend``: the task interface (submit, status, steer, interrupt,
  resume, events) Aivela's task controller talks to.

The version this was verified against is recorded in ``API_CONTRACT.md``.
"""

from .backend import OpenCodeBackend, TaskState
from .client import OpenCodeClient, OpenCodeError
from .events import NormalizedEvent, SessionEvents
from .provider import (
    CONFIG_SCHEMA,
    CREDENTIAL_ENVS,
    DEFAULT_MODEL,
    DEFAULT_MODEL_ID,
    DEFAULT_PROVIDER,
    DEEPSEEK,
    opencode_provider_config,
    provider_credential_env,
    provider_model_id,
    provider_spec,
    validate_model_id,
    validate_provider_entry,
)
from .server import OpenCodeServer, OpenCodeServerError, ServerConfig

__all__ = [
    "CONFIG_SCHEMA",
    "CREDENTIAL_ENVS",
    "DEFAULT_MODEL",
    "DEFAULT_MODEL_ID",
    "DEFAULT_PROVIDER",
    "DEEPSEEK",
    "NormalizedEvent",
    "OpenCodeBackend",
    "OpenCodeClient",
    "OpenCodeError",
    "OpenCodeServer",
    "OpenCodeServerError",
    "ServerConfig",
    "SessionEvents",
    "TaskState",
    "opencode_provider_config",
    "provider_credential_env",
    "provider_model_id",
    "provider_spec",
    "validate_model_id",
    "validate_provider_entry",
]
