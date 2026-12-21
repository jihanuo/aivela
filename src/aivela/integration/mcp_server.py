"""The OpenCode MCP child's stdio entry (R0).

OpenCode starts this module for the ``aivela-desktop`` MCP server. It rebuilds
the restricted Freefall server from the environment the bootstrap prepared and
runs it over stdio: protocol on stdout, diagnostics on stderr. It creates no
desktop Session of its own: the strict bridge reaches the Brain's app session
through the brain control endpoint, or refuses the call.

The environment is the contract with ``opencode_mcp_config``:

- ``FREEFALL_MCP_STRICT``: must be on; a non-strict child is refused.
- ``FREEFALL_MCP_TOKEN``: must match the brain endpoint's per-run token.
- ``FREEFALL_PORT``: the brain control port, i.e. the endpoint file
  ``control-<port>.json`` under the user profile.
- ``FREEFALL_MCP_EXPECTED_SESSION``: optional, the app session id the brain's
  answer must name. An expected session implies strict binding.
- ``AIVELA_TASK_CONTROL_PORT`` / ``AIVELA_TASK_CONTROL_TOKEN``: the loopback
  task-control entry in the Aivela main process. When both are present every
  desktop-touching tool goes through it (TaskRuntime.run_action); the child
  holds no task table of its own. If the entry cannot be reached at startup
  the child exits instead of falling back to the brain's act endpoint.
- ``AIVELA_COMPUTER_USE=structured``: expose only the V2 structured desktop
  tools (desktop_list/observe/read/find/act/verify/wait/subscribe/batch) plus
  the safety stop; requires the task-control entry. Absent or ``legacy``
  keeps the V1.2 observe/act line tools.

A missing, malformed or stale endpoint, a token that does not match, or an
unknown port refuses startup: there is no local fallback session.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import sys

from freefall.mcp import Bridge
from freefall.server import socket_path

from ..runtime.opencode.provider import CREDENTIAL_ENVS
from .mcp import PermissionDenied, ToolPolicy, build, restricted_bridge
from .task_control import TaskControlClient, TaskControlError

STRICT_ENV = "FREEFALL_MCP_STRICT"
TOKEN_ENV = "FREEFALL_MCP_TOKEN"
PORT_ENV = "FREEFALL_PORT"
SESSION_ENV = "FREEFALL_MCP_EXPECTED_SESSION"
CONTROL_HOST = "127.0.0.1"
CONTROL_PORT_ENV = "AIVELA_TASK_CONTROL_PORT"
CONTROL_TOKEN_ENV = "AIVELA_TASK_CONTROL_TOKEN"

_TRUE = frozenset({"1", "true", "yes", "on"})


_SCRUBBED_ENV = frozenset(CREDENTIAL_ENVS) | {"OPENCODE_SERVER_PASSWORD"}


def scrub_model_credentials(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Remove model-provider credentials (and the OpenCode server password)
    from the MCP child's environment.

    Verified on 1.19.6: OpenCode passes its full environment to an MCP child.
    Even if a variable is inherited or the configuration clears it to an
    empty value, the entry drops it before building the bridge, so no tool
    or bridge path can read the model's API key. ``environ`` is mutated and
    returned.
    """
    env = os.environ if environ is None else environ
    for name in _SCRUBBED_ENV:
        env.pop(name, None)
    return env


def _verify_endpoint(port: int, token: str) -> None:
    """Refuse unless the brain endpoint for `port` exists and carries `token`.

    ``FREEFALL_PORT`` names the endpoint *file* (``control-<port>.json``, the
    port the Brain serves on); the file itself names the random loopback port
    its control listener bound. That asymmetry is why the port is not compared
    here: reading this exact file and matching its per-run token is the bind.
    """
    path = socket_path(port)
    try:
        _, endpoint_token = Bridge._endpoint(path)
    except OSError as exc:
        raise ValueError(f"no brain endpoint at {path.name}: the app is not running") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{path.name} is not a brain endpoint") from exc
    if not isinstance(endpoint_token, str) or not hmac.compare_digest(endpoint_token.encode(), token.encode()):
        raise ValueError(f"{path.name} belongs to another brain run: its token does not match")


def dispatch_from_env(env: dict[str, str]) -> TaskControlClient | None:
    """The loopback task-control client the environment names, or None.

    Both variables must come together, the token must be well formed, and a
    dispatch requires the expected Brain session: without it a call could not
    be attributed to one active write task, so it is refused rather than
    guessed.
    """
    raw_port = env.get(CONTROL_PORT_ENV)
    token = env.get(CONTROL_TOKEN_ENV)
    if raw_port is None and token is None:
        return None
    if raw_port is None or token is None:
        raise ValueError(f"the task-control entry needs both {CONTROL_PORT_ENV} and {CONTROL_TOKEN_ENV}")
    raw_port = raw_port.strip()
    if not raw_port.isdigit() or not 1 <= int(raw_port) <= 65535:
        raise ValueError(f"{CONTROL_PORT_ENV} must be the loopback task-control port")
    if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError(f"{CONTROL_TOKEN_ENV} must be 32+ printable ASCII characters without spaces")
    origin = env.get(SESSION_ENV)
    if origin is None or not origin.strip():
        raise ValueError(f"task-control dispatch requires {SESSION_ENV} to bind writes to their Brain session")
    return TaskControlClient(CONTROL_HOST, int(raw_port), token, origin.strip())


def bridge_from_env(environ: dict[str, str] | None = None):
    """The restricted bridge the environment describes, or ValueError.

    Testable without spawning a server: this is the whole configuration path
    of the entry, including the endpoint/token handshake check and the
    task-control wiring.
    """
    env = scrub_model_credentials(dict(os.environ if environ is None else environ))
    strict = env.get(STRICT_ENV, "").strip().lower()
    if strict not in _TRUE:
        raise ValueError(f"{STRICT_ENV} must be enabled: this server never runs without strict mode")
    token = env.get(TOKEN_ENV, "")
    if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError(f"{TOKEN_ENV} must be 32+ printable ASCII characters without spaces")
    raw_port = env.get(PORT_ENV, "").strip()
    if not raw_port.isdigit() or not 1 <= int(raw_port) <= 65535:
        raise ValueError(f"{PORT_ENV} must be the brain control port")
    port = int(raw_port)
    expected_session = None
    if SESSION_ENV in env:
        raw_session = env[SESSION_ENV]
        if not isinstance(raw_session, str) or not raw_session.strip() or not raw_session.isascii():
            raise ValueError(f"{SESSION_ENV} must be a non-empty ASCII app session id")
        expected_session = raw_session.strip()
    _verify_endpoint(port, token)
    dispatch = dispatch_from_env(env)
    mode = env.get("AIVELA_COMPUTER_USE", "").strip().lower()
    if mode in ("", "legacy", "off", "0", "false"):
        structured = False
    elif mode in ("structured", "1", "true", "on"):
        structured = True
    else:
        raise ValueError("AIVELA_COMPUTER_USE must be 'structured' or 'legacy'")
    if structured and dispatch is None:
        raise ValueError("structured computer use requires the task-control entry (AIVELA_TASK_CONTROL_PORT/TOKEN)")
    return restricted_bridge(
        ToolPolicy(structured=structured), expected_session=expected_session, dispatch=dispatch
    )


def main() -> int:
    # Never let the model credential reach any MCP tool closure.
    scrub_model_credentials()
    try:
        bridge = bridge_from_env()
    except ValueError as exc:
        print(f"aivela.integration.mcp_server: {exc}", file=sys.stderr)
        return 2
    dispatch = bridge.dispatch
    if dispatch is not None:
        # Prove the entry is alive before serving any tool. An unreachable
        # entry means the child must stop: falling back to the brain's act
        # endpoint would put real writes outside TaskRuntime and the journal.
        try:
            asyncio.run(dispatch.health())
        except (TaskControlError, PermissionDenied, OSError) as exc:
            print(f"aivela.integration.mcp_server: {exc}", file=sys.stderr)
            return 2
    # Only the MCP protocol may reach stdout; every diagnostic goes to stderr.
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("FREEFALL_MCP_LOG_LEVEL", "WARNING").upper(),
    )
    build(bridge).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
