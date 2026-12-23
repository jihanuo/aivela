# Aivela V3 — interface contracts (implemented subset)

Schema version 1. All new objects are additive; existing V2 presentation/watch contracts remain valid.

## 1. SpeechEvent (`freefall.audio.streaming`)

Required fields (guide §4.2 + observability fields):

| Field | Type | Notes |
|---|---|---|
| `schema_version` | int | `1` |
| `event_id` | str | deterministic fallback `speech_<utterance>_<seq>` |
| `session_id` | str | authenticated voice session |
| `utterance_id` | str | `u0001`, ... |
| `seq` | int | monotonic within an utterance; starts at 1 |
| `kind` | enum | `speech_started`, `partial`, `stable`, `final`, `speech_ended`, `error` |
| `text` | str | cleaned transcript (max 4000 chars) |
| `start_ms`, `end_ms` | int | stream-relative milliseconds |
| `generation` | int | audio/playback generation; events from old generations dropped |
| `monotonic_ms` | float | local clock timestamp |
| `payload` | object | sanitized error reason or metrics only; never raw secrets |

Ordering/dedup rules: one `speech_started` and one `speech_ended` per utterance; `partial` may repeat/overwrite; `stable` is a settled hypothesis, not a command; `final` is emitted once per utterance; ASR failures emit `error` with `asr_failed:<ExceptionType>` and do not crash the pipeline. `SpeechEventBus` coalesces partial/stable entries when bounded, but never drops `speech_started`, `final`, `speech_ended` or `error`.

## 2. Incremental policy (`IncrementalPolicy.decide(kind, text)`)

Returns `{allow_display, allow_prepare, allow_task, allow_side_effects, correction, negated, reason}`.

- `partial`: display/prewarm only; no task, no preparation.
- `stable`: read-only preparation only when the text contains an explicit read intent and no high-risk word; corrections/negations forbid preparation.
- `final`: may delegate a task unless negated/corrected; side-effect permission is still never granted by transcript alone (high-risk words or negation require existing Gateway authorization/confirmation). Corrections in a final transcript can feed `revise_task`, never a new write.

## 3. Playback / echo guard

- `PlaybackController.begin(response_id)` returns a generation; `emit_audio` checks `is_current(response_id, generation)`; `cancel`/`cancel_async` increments generation so late audio cannot play.
- `EchoGuard(mode="half-duplex")` drops microphone chunks while playback is active (default without AEC); `mode="full-duplex"` allows barge-in and cancels old playback on VAD `speech_started`.
- Session lifecycle: continuous listening requires explicit `enable()`; `mute()` closes ingress and cancels playback; `disable()` closes pipeline/ingress permanently; `device_lost(reason)` stops capture and emits a sanitized error event.

## 4. LiveIntent (`aivela.integration.live_coordinator`)

Kinds: `answer`, `inspect`, `annotate`, `submit_task`, `query_status`, `revise_task`, `pause`, `resume`, `cancel`, `clarify`.

Fields: `kind`, `task_id` (nullable), `expected_revision` (nullable non-negative int), `instruction`, `references` (bounded list of small objects), `needs_clarification` (bool), optional `reply`, optional `confidence`. Unknown JSON keys are rejected by `parse_model_intent`; schema errors are refused with `intent: invalid_schema`.

Trust rules:
- Explicit stop/pause/resume/cancel words use the deterministic fast path without waiting for a model; negated forms (`don't stop`, `不要停止`) return an `answer` and never control/write.
- `task_id`/`expected_revision` from a model only select among trusted active tasks; unknown task or stale revision is refused.
- Multiple active tasks + ambiguous reference ("it", "它", "这个任务") → `clarify` with the candidates; never default to the latest task.
- `revise_task` goes through `TaskControlServer._control("update", {task_id, revision, instruction, reason, constraints}, None)` when attached, or the controller update + plan confirmation path.
- `query_status` reads controller/journal facts and never pauses the task.
- Response generations (`response_generation`, `cancelled_responses`) make late/cancelled answers return `status: "superseded"` instead of overwriting newer output.

## 5. Context projection and reference resolver (`freefall.computer_use.context`)

`Observation(entity_id, window_id, source, revision, observed_at_ms, valid_until_ms, bounds, coordinate_space, app, document_id, navigation_id, semantic_names, sensitivity, visible, invalidated)`.

Sources: `selection`, `pointer`, `focus`, `recent_annotation`, `recent_entity`, `explicit`.
Coordinate spaces: `global_physical_px`, `global_dip`, `window_viewport`, `document_logical`, `browser_viewport`; `project_bounds()` requires an explicit transform to cross spaces.

`ContextProjection.resolve(reference, ...)` returns `ResolvedReference(status, candidates, chosen, reason)` with statuses:
- `resolved`: selection beats pointer for deictic references; recent annotation wins for annotation references; pointer/focus fallback; semantic match; explicit entity id.
- `clarify`: equal-scoring/duplicate names or no anchor for a deictic reference.
- `stale` / `reobserve`: expired TTL, invalidated window/document/navigation, hidden target, different active window, or changed entity revision.
- `not_found`: no observation matched.

Invalidation entry points: `update(invalidated=True)`, `remove`, `invalidate_window`, `invalidate_document`, `note_navigation`; invalidations are recorded in `projection.invalidations`.

## 6. Annotation response binding (`freefall.computer_use.presentation`)

`annotation_upsert(..., response_id=None)` stores an optional `response_id` in the annotation and event. `invalidate_response(response_id, reason)` removes all annotations for that response and emits `annotation.remove` events. Existing limits remain: 16 global annotations, 8 per task, label ≤120 chars, TTL 500–8000 ms.

`desktop_annotate` accepts optional `response_id`; the MCP `STRUCTURED_TOOL_KEYS` allow-list and `TaskControlServer._desktop_op` pass it through to `ComputerUseGateway.annotate`.

## 7. Resource scheduler (`freefall.computer_use.resources`)

`ResourceRequest(key, mode)` with modes `read`/`write`; normalized keys: `window:<id>`, `app:<name>`, `document:<canonical path>`, `tab:<id>`, `office:<instance>`, `physical:input`, `unknown:serial`.

`ResourceScheduler.acquire(task_id, requests, timeout_s=None)`:
- reads share unless a writer holds the key; writes exclusive across tasks; physical input globally exclusive; unknown resources use one conservative serial key;
- keys acquired in sorted order, all-or-none; cancellation/timeout reserves nothing and does not leak waiters;
- release is idempotent and wakes waiters. A lease is not a permission grant.

## 8. Gateway dispatch fence

`ComputerUseGateway.act` increments `_dispatch_fence_checks` and calls `_require(ctx, write=True)` again after journal preparation and `action.started` presentation, immediately before `driver.invoke`. On failure it increments `_dispatch_fence_refusals`, records `status=refused/effect=none`, emits the presentation result, and never calls the driver. Journal rows created by `on_prepare` are closed with the refused terminal record by the existing action sink.

## 9. Events/timeline fields implemented

- Speech: `schema_version`, `event_id`, `session_id`, `utterance_id`, `seq`, `kind`, `text`, `start_ms`, `end_ms`, `generation`, `monotonic_ms`, `payload`.
- Live coordinator: per-call `timeline` contains `intent_ready` and (where applicable) `replied`, `control_sent`, `revise_sent`, `task_submitted`, using `time.monotonic`; no estimated latency is reported as measured.
- Existing task/presentation events (`task.phase`, `action.started`, `action.result`, `annotation.*`, `scope.reset`) are unchanged except the optional `response_id`.
