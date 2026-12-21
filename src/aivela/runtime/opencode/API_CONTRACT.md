# OpenCode Server API contract (verified)

Verified against **OpenCode 1.19.6** (`opencode-windows-x64` 1.19.6, Windows
x64) by running `opencode serve` on loopback and exercising the endpoints
below. Session operations use the v2 `/api` paths; the only unprefixed paths
the client uses are `/global/health` and `/session/status`. If the health
version differs, `OpenCodeClient.check_version` refuses before any request is
made.

Samples are sanitized: no keys, no user data.

## Server process

```
opencode serve --hostname 127.0.0.1 --port <port> --pure
```

| Environment variable | Value |
|---|---|
| `OPENCODE_SERVER_PASSWORD` | instance random password (HTTP Basic password) |
| `OPENCODE_CONFIG_DIR` | isolated config directory (honoured) |
| `OPENCODE_DATA_DIR` | isolated data directory |
| `XDG_CONFIG_HOME` | `<data_dir>/xdg-config` |
| `XDG_DATA_HOME` | `<data_dir>/xdg-data` (1.19.6 put the SQLite DB, logs, locks under here; `OPENCODE_DATA_DIR` alone was not honoured) |
| `XDG_STATE_HOME` | `<data_dir>/xdg-state` |
| `XDG_CACHE_HOME` | `<data_dir>/xdg-cache` |
| everything else | an allowlist only (`PATH`, `SYSTEMROOT`, `TEMP`, ...) plus explicit `ServerConfig.extra_env` credential variables; no proxy, no wholesale parent copy |

Verified live: with these variables the log loaded only the isolated
`config/opencode.json`, and data/state/cache files landed under `data_dir`,
not under the user's global OpenCode directories.

Without `OPENCODE_SERVER_PASSWORD` the server logs `Warning:
OPENCODE_SERVER_PASSWORD is not set; server is unsecured.` and accepts
everyone on the interface; the runtime always sets it.

## Authentication

HTTP Basic, user `opencode`, password = `OPENCODE_SERVER_PASSWORD`.
A missing or wrong password answers `401` with
`WWW-Authenticate: Basic realm="Secure Area"` and body
`{"_tag":"UnauthorizedError","message":"Authentication required"}`.
The password never goes into a URL, an argument or a log line.

## Endpoints used

### `GET /global/health`

```
200 {"healthy": true, "version": "1.19.6"}
```

### `POST /api/session` — create a session

Request `{}` (optional `title`). Response:

```
200 {"data": {"id": "ses_d75fd1c7cffeLwqQYHDzXnQjfm", "projectID": "global",
             "title": "New session - ...", "location": {"directory": "..."},
             "time": {"created": 1797611774867, "updated": ...}, ...}}
```

### `POST /api/session/{sessionID}/prompt` — admit a prompt

Request:

```
{"prompt": {"text": "hello"}, "delivery": "steer", "resume": true,
 "id": "msg_<optional client id>"}
```

`resume` **must be true (or omitted) for the agent loop to run**. With
`resume: false` the server durably admits the message and never calls the
model. `OpenCodeClient.prompt` defaults to `resume=True` and preserves an
explicit caller value; submit/steer/resume always send `resume=True`.

`delivery` is `steer` (into the running turn) or `queue` (after it); the
response carries the delivery the server **actually applied**, which the
backend reads back instead of assuming. Response:

```
200 {"data": {"admittedSeq": 1, "id": "msg_...",
              "sessionID": "ses_...", "prompt": {"text": "hello"},
              "delivery": "steer", "timeCreated": 1797611791229}}
```

A request whose `prompt` is a plain string is refused with
`{"_tag":"InvalidRequestError","message":"Expected PromptInput, got \"hello\"..."}`;
the client always sends `{"text": ...}`.

### `GET /api/session/{sessionID}/history` — durable events

```
200 {"data": [{"id": "evt_...", "type": "session.next.prompt.admitted",
               "durable": {"aggregateID": "ses_...", "seq": 1, "version": 1},
               "data": {"timestamp": ..., "sessionID": "ses_...",
                        "messageID": "msg_...", "prompt": {"text": "hello"},
                        "delivery": "steer"}}],
     "hasMore": false}
```

Paging is supported with `?after=<seq>&limit=<n>` (`after` is exclusive; a
page returns events with `durable.seq > after`; `limit` must be at most 100,
the server answers 400 above that). `OpenCodeClient.history`
fetches every page until `hasMore` is false or the sequence cannot advance,
so no durable event is dropped. `durable.seq` is the per-session sequence the
resync uses.

### `POST /api/session/{sessionID}/interrupt` — stop the running turn

```
204 (no body)
```

### `GET /api/session/{sessionID}/event?after=<seq>` — server-sent events

`Accept: text/event-stream`; body lines are `data: <json>` separated by
blank lines (`:` comments are keep-alives). `after` is the durable replay
cursor: `after=0` replays every durable event from the start and then streams.
Response headers can wait for the first event, so **the prompt is sent first
and the stream is opened afterwards with `after=0`**; the replay guarantees
headers return and no durable event is lost. The stream request uses
`httpx.Timeout(connect=30, read=None, write=30, pool=30)`: a long model turn
must not time out.

Live-only `session.next.text.delta` is not replayed; the durable
`session.next.text.ended` carries the full text.

Durable event types seen: `session.next.prompt.admitted`,
`session.next.prompted`, `session.next.step.started`,
`session.next.step.ended` (`finish`), `session.next.step.failed`,
`session.next.tool.called` / `.success` / `.failed`,
`session.next.text.started` / `.delta` (live only) / `.ended`,
`session.next.reasoning.started` / `.delta` / `.ended`, `session.error`.
There is **no durable `session.idle`** on this stream in 1.19.6.

### `GET /session/status` — busy sessions (no `/api` prefix)

```
200 {}                       (idle: no busy session)
200 {"ses_...": {"type": "busy"}}
```

`GET /api/session/status` answers `400 InvalidRequestError: Invalid session ID`
on 1.19.6; the client uses the unprefixed path.

## Turn completion

A turn is done when `session.next.step.ended` has a `finish` other than
`"tool-calls"` **and** `GET /session/status` no longer lists the session as
busy (empty or stale busy cleared). `session.next.step.failed` or
`session.error` fails the task. Legacy `session.idle` / `session.status`
events are still handled for older servers and scripted tests.

## Provider configuration (`opencode.json`)

Verified with 1.19.6 (see `provider.opencode_provider_config`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "model": "deepseek/deepseek-flash",
  "small_model": "deepseek/deepseek-flash",
  "provider": {
    "deepseek": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "DeepSeek",
      "options": {
        "baseURL": "https://api.deepseek.com/v1",
        "apiKey": "{env:DEEPSEEK_API_KEY}"
      },
      "models": {
        "deepseek-flash": {
          "name": "DeepSeek Flash",
          "tool_call": true,
          "reasoning": false,
          "attachment": true,
          "limit": {"context": 128000, "output": 16384}
        }
      }
    }
  }
}
```

The key is never written to the file; only the OpenCode child environment
receives `DEEPSEEK_API_KEY` (through `ServerConfig.extra_env`). MCP
configuration is merged after the provider/model block and the restriction,
and `assert_restricted` validates provider/model/`$schema` explicitly while
still forbidding shell/write/task/edit, permissive rules, other MCP servers
and provider blocks that try to set tools/permission/mcp or a literal key.

## MCP child environment (verified live on 1.19.6)

OpenCode passes its **whole parent environment** into an MCP child (verified:
the child saw `DEEPSEEK_API_KEY`, `OPENCODE_SERVER_PASSWORD` and unrelated
parent variables), and merges the configured `environment` map on top. An
empty string in the configured map overrides an inherited variable (verified:
`"DEEPSEEK_API_KEY": ""` made the child see an empty value). Therefore:

- `opencode_mcp_config` sets `DEEPSEEK_API_KEY=""` (and
  `OPENCODE_SERVER_PASSWORD=""`), and `assert_restricted` refuses a non-empty
  value;
- `mcp_server.py` scrubs the credential variables and the server password
  from its environment at startup before building any bridge/tool closure;
- no MCP tool exposes environment variables or the model key.

## Tool exposure in 1.19.6 (verified live)

The v2 `POST /api/session/{id}/prompt` route builds its model tool list from
OpenCode's new `ToolRegistry`, which includes builtin tools and plugin/agent
custom tools but **does not include configured MCP server tools** (verified
live with both a fake FastMCP server and the real restricted
`aivela.integration.mcp_server`; `/mcp` reports `connected` and the child's
`tools/list` succeeds, yet the model is not offered `aivela-desktop_*`
tools). The legacy `POST /session/{id}/message` route uses the older tool
preparation, exposes MCP tools (`aivela-desktop_freefall_observe`), and a
real DeepSeek tool call through the restricted MCP server + fake brain
succeeded there. `GET /experimental/tool?provider=...&model=...` also omits
MCP tools.

With the restricted config, builtin tool ids are still named in the v2 model
tool list even when `tools` sets them false, but the `permission` deny rules
block execution (verified live: `bash` -> "Unable to execute command ...",
`read` -> "Unable to read ..."). `opencode_restriction_config` therefore
sets both the `tools` map and `permission: deny` for shell/bash, write/edit/
apply_patch, read/glob/grep/list, webfetch/websearch, todo, task, skill and
question, and `assert_restricted` refuses any of those reopened or any
`allow` rule. Keep both closed on any newer OpenCode build too.

This is an OpenCode 1.19.6 v2 limitation to decide on before production
relies on MCP tools through `/api/session/{id}/prompt` (use a supported v2
tool bridge/plugin, the v1 message route, or re-verify a newer pinned build).

## What this means for `resume`

This version has no lossless "resume a running turn" endpoint. Resume is
therefore a local adapter: read `history`, check whether the last admitted
prompt was followed by a terminal event (`session.idle`, a non-tool-call
`session.next.step.ended`, `session.next.step.failed` or `session.error`),
and if the session is idle and the prompt never finished, send it again as a
new prompt (`delivery: steer`, `resume: true`) in the same session after
opening the event stream with `after=0`. A still-busy session is reported as
running; a finished one as done; a failed one as failed. Nothing is ever
assumed.

## Not used

`/session/{id}/shell`, `/session/{id}/revert`, `/permission/*`, `/auth/*`,
`/vcs/*`, and every other tool or file-writing endpoint: the restricted
tool set is configured separately, server-side, before any model runs.
