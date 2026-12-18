# OpenCode Server API contract (verified)

Verified against **OpenCode 1.19.6** (`opencode-windows-x64` 1.19.6, Windows
x64) by running `opencode serve` on loopback and exercising the endpoints
below. The runtime uses only this surface, through the `/api` (v2) paths;
nothing mixes in the older `/session/...` paths. If the health version ever
differs, `OpenCodeClient.check_version` refuses before any request is made.

Samples are sanitized: no keys, no user data.

## Server process

```
opencode serve --hostname 127.0.0.1 --port <port> --pure
```

| Environment variable | Value |
|---|---|
| `OPENCODE_SERVER_PASSWORD` | instance random password (HTTP Basic password) |
| `OPENCODE_CONFIG_DIR` | isolated config directory |
| `OPENCODE_DATA_DIR` | isolated data directory |
| everything else | an allowlist only (`PATH`, `SYSTEMROOT`, `TEMP`, ...); no keys, no proxies |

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
{"prompt": {"text": "hello"}, "delivery": "steer", "resume": false,
 "id": "msg_<optional client id>"}
```

`delivery` is `steer` (into the running turn) or `queue` (after it); the
response carries the delivery the server **actually applied**, which the
backend reads back instead of assuming. Response:

```
200 {"data": {"admittedSeq": 1, "id": "msg_28a03237d001jwMC86RqC2QtoX",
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

`durable.seq` is the per-session sequence the resync uses.

### `POST /api/session/{sessionID}/interrupt` — stop the running turn

```
204 (no body)
```

### `GET /api/session/{sessionID}/event` — server-sent events

`Accept: text/event-stream`; body lines are `data: <json>` separated by
blank lines (`:` comments are keep-alives). Event types seen in the schema:
`session.next.prompt.admitted`, `session.status`, `session.idle`,
`session.next.step.started`, `session.next.tool.called`,
`session.next.tool.success`, `session.next.tool.failed`,
`session.next.text.delta`, `session.error`, and others. Each event has
`id` (`evt_...`), `type`, and when durable `durable.seq`.

### `GET /session/status` — busy sessions

```
200 {}                       (idle: no busy session)
200 {"ses_...": {"type": "busy"}}
```

## What this means for `resume`

This version has no lossless "resume a running turn" endpoint. Resume is
therefore a local adapter: read `history`, check whether the last admitted
prompt was followed by `session.idle`, and if the session is idle and the
prompt never finished, send it again as a **new** prompt
(`delivery: steer`, `resume: true`) in the same session. A still-busy session
is reported as running; a finished one as done. Nothing is ever assumed.

## Not used

`/session/{id}/shell`, `/session/{id}/revert`, `/permission/*`, `/auth/*`,
`/vcs/*`, and every other tool or file-writing endpoint: the restricted
tool set is configured separately, server-side, before any model runs.
