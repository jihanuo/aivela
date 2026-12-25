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

## 10. Local streaming ASR adapter (round 2)

`SherpaOnnxStreamingASR(model_dir=None, num_threads=2, provider="cpu")` discovers the bilingual zh-en int8 model (explicit dir, `AIVELA_SHERPA_MODEL_DIR`, packaged `resources/asr/...`, then `D:\tools\sherpa-onnx\...`), maintains one online stream per utterance, accepts growing prefixes without reset, resets on a new utterance, and exposes `accept(pcm, rate)`/`transcribe(pcm, rate)` returning cleaned text. No raw audio is written to disk. Model is Apache-2.0 with provenance in `D:\tools\sherpa-onnx\PROVENANCE.json`.

`feed_wav_replay(pipeline, pcm, rate, tail_silence_s=0.8, chunk_ms=30, realtime=False)` feeds PCM on the audio timeline for deterministic replay; returns emitted `SpeechEvent`s.

## 11. Local TTS and reply cancellation (`freefall.audio.tts`)

`SapiTts.synthesize(text)` returns `SynthesisResult(pcm, sample_rate, duration_s, voice, engine="sapi")`; text is sanitized/bounded to 500 chars; temporary WAV is deleted. `TtsPlaybackService.speak(response_id, text)` begins a `PlaybackController` generation, synthesizes, and emits PCM only if that response is still current; `barge_in()`/`stop()` cancel. `LiveTurnController` uses this service for spoken replies and cancels old TTS on a new turn or barge-in. A cancelled/in-flight synthesis never plays late audio.

## 12. Live turn loop (`LiveTurnController`)

`handle_speech_event(event, trusted_session, active_tasks=..., annotations=...)` ignores non-final events; for final it evaluates `IncrementalPolicy`, optionally resolves a context reference (`ContextProjection.resolve`), and either speaks a clarification (stale/missing deictic target) or runs `LiveCoordinator.handle_text` and speaks the reply. `barge_in()` cancels TTS and advances the response generation; `capture_context(env, ...)` projects registry state and captures the anchor.

## 13. Browser authorized-domain policy (`BrowserUrlPolicy`)

Default: loopback-only (localhost/127.0.0.1/::1), http/https. Explicit `authorized_domains` (exact hostnames; no wildcards/scheme/port) allow real sites; subdomains only with `include_subdomains=True`. Blocks embedded credentials, private/link-local/metadata IPs, non-http(s), invalid ports; file URLs only with `allow_file_urls`; downloads refused unless `allow_downloads`. `check_navigation` rechecks redirects/popups; `BrowserAdapter.open/observe_window` checks final page URL and closes on out-of-scope; popups closed and downloads cancelled by listeners. Gateway `browser_open` uses `driver.validate_browser_url` when present, otherwise legacy loopback validation.

## 14. Office COM adapters (`freefall.computer_use.drivers.office`)

`ComStaWorker.call(fn, timeout=15.0)` executes all COM calls on one dedicated STA thread and returns plain data (never passes COM objects across threads). `ExcelComAdapter` methods: `summary()`, `read_selection()`, `read_range(sheet, address)`, `write_range(sheet, address, values, formulas=False, expected_revision=None)`, `save(expected_revision=None)`, `save_as(path, expected_revision=None)`, async `a*` wrappers. `WordComAdapter`: `read_document(limit_paragraphs=200, include_tables=True)`, `read_selection()`, `replace_paragraph(index, text, expected_revision=None)`, `insert_table(rows, cols, after_paragraph=None, expected_revision=None)`, `save`, `save_as`, async wrappers.

Results always carry `identity`, `revision`, `saved`/`read_only`; Excel payloads separate `values`, `formulas`, `has_formula` (A1 space); Word paragraphs are 1-based with style/is_heading. Errors: `OfficeUnsupported`, `OfficeStale` (revision mismatch), `OfficeReadOnly`, `OfficeError`. Adapters attach to an active user instance by default and never close/quit it; `owned_app=True` is only for explicitly created isolated instances (hidden test smoke) and quits only that instance.

## 15. Unified event envelope (`freefall.events`)

`EventEnvelope` fields: `schema_version=1`, `event_id` (`evt_<seq>` default), `seq` (contiguous per stream), `session_id`, `task_id`, `revision`, `attempt_id`, `monotonic_ms`, `utc_ms`, `kind`, `payload` (bounded/sanitized JSON). `EventStream.publish(kind, payload=..., task_id=..., revision=..., attempt_id=...)`; `action.started`/`action.result` require non-empty `attempt_id`. `snapshot()` returns `schema_version/session_id/seq/first_seq/events`. `consume(since_seq, limit=256)` returns `{schema_version, session_id, from_seq, seq, events, resync_required}`; on a future cursor or trimmed ring, `resync_required=True` and a fresh `snapshot` is returned instead of silently skipping events. In-memory bounded ring only; durable business facts stay in TaskJournal/PresentationHub.

## 16. AppProfile / adapter bindings (`freefall.computer_use.apps.profile`)

`AppProfile(app_id, display_name, executables, frameworks, coverage, target_coverage, status, adapters, capabilities, evidence, known_limits, fallback_order, verified_on, notes)`. Coverage grades: `A` structured direct verified, `B` dedicated adapter verified, `C` visual fallback/best-effort, `D` human takeover/blocked. `AdapterBinding(adapter_id, kind, status, verified, supports, limits)`; statuses available/planned/disabled/blocked. Validation: grades A/B require an available verified adapter and non-empty evidence; verified/isolated-verified status requires evidence; target grade cannot be worse than current.

## 17. AppAdapter protocol / data (`apps.adapter`)

`AppAdapter` protocol: `app_id`, `adapter_id`, `priority`, `frameworks`, `available()`, `probe(window) -> AppCapabilities`, `observe(ctx, window_id, query=None) -> AdapterObservation`, `act(ctx, ActionSpec) -> AdapterResult`, `verify(ctx, expect) -> AdapterVerification`, `invalidate(window_id=None, document_id=None, reason="")`. `ActionSpec(action, window_id, entity_id, args, expected_revision, verify, source)`. `AdapterResult` statuses: ok/refused/stale/ambiguous/needs_confirmation/timeout/unknown/failed/unsupported; effect none/confirmed/unconfirmed. All plain data; `act` must be invoked through Gateway authorization/journal/confirmation.

## 18. CapabilityProbe (`apps.probe`)

`ProbeSignals`: executable/process_name/window_class/app_id, uia_node_count, msaa_available, com_progid, cdp_available, electron, webview2, custom_drawn_ratio, admin_window, secure_desktop. Read-only `CapabilityProbe.probe(signals, profile=None) -> ProbeResult` with grade/target_grade/status, usable available adapters, fallback_order, blocked/reason, details (planned adapters, admin/UAC note). Secure desktop always D blocked; grades A/B from a profile block if its verified adapter is unavailable in the environment (e.g. Office COM off); unknown apps never get A/B without verified profile/evidence.

## 19. AdapterRegistry (`apps.registry`)

`register(adapter)` (unique adapter_id), `get(id)`, `all()`, `adapters_for(profile, framework="")` (profile fallback order, framework filter, excludes unavailable adapters), `probe(signals|executable/process_name/app_id, cache_key=None)` with cache, `invalidate(cache_key=None, executable=None, window_id=None, reason="")` clearing matching cache keys and calling each adapter's `invalidate`. Planned adapters are never returned as executable.

## 20. EventStream wired event types (round 5)

TaskControlServer event stream ops (authenticated loopback): `events_snapshot()` returns `EventStream.snapshot()`; `events_since(since)` returns `consume(since)` with `resync_required` + snapshot on future/trimmed cursor. Published event kinds include: `task.updated` (payload phase/op), `control.revoked` (pause/update/cancel; payload op/phase/reason), `entity.updated` (desktop_list/observe/read; payload op/target), mirrored presentation kinds `action.started`/`action.result` (require `attempt_id`; events without it are not published), `annotation.upsert`/`annotation.remove`/`annotation.clear`, `needs_confirmation`, `task.phase`, `scope.reset`. Existing `watch` response stays backward compatible.

`PresentationHub.action_started(..., attempt_id=None)` / `action_result(..., attempt_id=None)` include the attempt id in the event (gateway passes `record.attempt_id`); fixtures/existing tests without attempt_id remain valid.

## 21. Closed Office tool contract (`freefall.computer_use.office_tools`)

`OFFICE_APPS=(excel, word)`. Read ops: excel `summary`, `read_selection`, `read_range {sheet, address}`; word `read_document {limit_paragraphs, include_tables}`, `read_selection`. Write ops: excel `write_range {sheet, address, values, formulas}`, `save`, `save_as {path}`; word `replace_paragraph {index, text}`, `insert_table {rows, cols, after_paragraph}`, `save`, `save_as {path}`. Validation bounds: A1 cell/range pattern, values scalar or rectangular grid <=200 cells and <=1000 chars/cell, text <=4000 chars, 1-based indexes, table 1..50 x 1..30, save_as path <=260 chars with `.xlsx/.xlsm/.xls` or `.docx/.docm/.doc`, DDE/macro-sheet formula prefixes refused. `OfficeToolError` is raised for invalid requests; MCP maps it to `PermissionDenied`, Gateway to `InvalidArguments`. `sanitize_office_args` produces journal-safe metadata (`values_cells`, `text_length`, `path_name`, ...); `confirmation_summary` produces the plain-language save card text.

MCP structured tools: `desktop_office_read(app, op, args?)` and `desktop_office_act(app, op, args?, expected_revision?)`; allowed keys are closed by `STRUCTURED_TOOL_KEYS` and validated by `validate_office_request`. TaskControl wire note: the tool name stays in the JSON `op` field; a tool argument named `op` is carried as `desktop_op` by `TaskControlClient.desktop_call`.

## 22. Office gateway flow / results / context

`ComputerUseGateway.office_read(ctx, app=, op=, args=)`: validate -> authorize/started check -> adapter async wrapper (or sync method on worker thread) -> `{"status":"ok", ...adapter payload}`; errors return `status` + `error_kind` (`unsupported/stale/policy_refused/failed`) without `effect`; success is projected via `ContextProjection.sync_office`.

`ComputerUseGateway.office_act(ctx, app=, op=, args=, expected_revision=)`: validate -> `_require(write=True)` -> for `save`/`save_as` one-time confirmation (no callback => `needs_confirmation`, next `ask_user`; declined => `refused`) -> machine lease -> re-authorize -> consume confirmation (if any) -> `on_prepare` journal (failure => refused, no dispatch) -> `action.started` presentation -> final dispatch fence -> adapter call -> `on_action` terminal record -> `action.result` presentation. Result: `{action_id, status, effect, state_revision, verification: {status, source: "office_com", op, revision}, next, error_kind?, office: <adapter read-back>}`; record/journal holds `action=office_<op>`, `office_app`, `office_op`, sanitized args and scalar `office_result` only.

ContextProjection: `sync_office(app=, payload=, op=, window_id=None)` projects `office:<app>:document` (source `focus`) and `office:<app>:selection` (source `selection`) in `document_logical` space (bounds none, explicit TTL); Excel selection semantic names include sheet/address/cell/range and `formula`/`公式` when any `has_formula` cell is true; Word selection includes `text`/`paragraph`/`段落` when non-empty. Document identity change invalidates previous `office:<app>:*` observations; older revisions do not overwrite newer ones.

## 23. Browser policy configuration and post-action navigation fence

`browser_policy_from_config(data_dir=None, env=None) -> BrowserUrlPolicy` in `freefall.computer_use.drivers.browser`: looks at `AIVELA_BROWSER_POLICY_FILE` first, then `<data_dir>/browser-policy.json`, else returns default loopback-only policy. JSON object keys are exactly `authorized_domains`, `allow_loopback`, `include_subdomains`, `allow_downloads`, `allow_file_urls` (unknown keys/wildcards/credentials/private IPs refused by `BrowserUrlPolicy.from_config`; file <= 16 KiB). Bootstrap passes the loaded policy to `BrowserAdapter(url_policy=...)`; invalid config falls back to loopback-only with a runtime note. `ComputerUseGateway.capabilities["browser_policy"]` mirrors `policy.describe()` when the driver exposes it.

Post-action fence: click/invoke/toggle/press_key/hotkey call `BrowserAdapter._settle_navigation()`, which re-runs `policy.check_navigation(last_url, current_url)`; on violation it appends a denied event, calls `_drop_session()` (closes context, deletes temp profile, clears page/key/tokens/last_url; `_closed` stays False) and raises `Refused` ("navigation left the authorized browser scope; the managed browser session was reset"). Open redirect refusals and launch errors drop the session the same way; `observe()` on an out-of-scope page refuses and drops the session. Gateway surfaces the refusal as `status="refused"`, `effect="none"`.

## 24. Visual fallback package (`freefall.computer_use.visual`)

- `coords.py`: `Bounds(x,y,w,h)`, `COORDINATE_SPACES=(global_physical_px, global_dip, window_viewport, document_logical, browser_viewport)`; conversion requires explicit `dpi_scale` (dip), `window_bounds` (viewport) or `transform` (document_logical); `iou`, `point_in_bounds`.
- `capture.py`: `ScreenCapture.capture_region(bounds, authorized=True) -> CaptureResult(image in memory, metadata)`. Non-True authorization raises `CaptureDenied`; bounds must be >= 8px per side and <= 8MP; black/white-uniform frames are rejected as capture-excluded/protected; metadata = bounds, width/height, coordinate_space, dpi_scale, captured_at_ms, sha256. No image persistence API.
- `ocr.py`: `OcrLine(text, bbox global physical px, confidence, sensitive)`; `RapidOcrEngine(min_confidence=0.5)` lazy-loads `rapidocr-onnxruntime`; sensitive regex matches redact text to `[redacted]` in the returned line; `local_ocr_capabilities()` reports engine/version/license/models/cloud_upload=False.
- `detector.py`: `VisualRegion`; `OcrRegionDetector` turns OCR lines into text regions; `omniparser_v3_status()` reports `available=false` until the MIT `icon_detect_v3` + Florence-2 adapter/weights are installed.
- `marks.py`: `VisualMark(mark_id="m1"... )`, `build_marks(regions, revision, max_marks=30)` dedupes IoU>=0.85, sorts y/x, redacts sensitive labels; `render_marks(image, marks, origin)` draws numbered boxes without sensitive text.
- `fusion.py`: `fuse_structured_and_visual(entities, marks, min_iou=0.35)` emits structured candidates first (`source="structured"`, `match="structured|matched"`, `mark_id` attached only when unambiguous), then unmatched marks as `source="visual"`, `match="visual"`; secure entities are skipped; two close marks make the structured candidate `ambiguous=true` with no auto-attached mark.
- `executor.py`: `Win32VisualExecutor.click(point, hwnd, pid, window_bounds)` validates point in bounds, IsWindow/IsWindowVisible, GetWindowRect within 4px of captured bounds, WindowFromPoint same pid and GA_ROOT == hwnd, then SetCursorPos + mouse_event; raises `VisualStaleError`/`VisualPolicyError`.
- `fallback.py`: `VisualFallback.locate(...) -> VisualCaptureSession` (session_id, revision, bounds, marks, fused, capture metadata, omni status; never pixels); `validate_target` enforces revision/TTL; `click` consumes the session and validates window key/bounds; `verify_text(bounds, expected_text, authorized=True, settle_s=0.25)` recaptures and matches non-sensitive OCR text, returning `status=satisfied|unsatisfied`, `source="visual_ocr"`, matched text, line count, capture hash prefix.

## 25. Gateway visual tools + journal evidence

`ComputerUseGateway(..., visual=VisualFallback|None, visual_authorized=False)`; `capabilities["visual_fallback"]` mirrors `VisualFallback.describe()` plus `authorized`. `visual_locate(ctx, window_id=None, query=None)`: requires authorization/availability, authorized fresh on-screen native window (virtual managed-browser window refused), refreshes state, runs `visual.locate` in a worker thread; success `{status:"ok", window_id, state_revision, session_id, capture_revision, coordinate_space:"global_physical_px", window_bounds, marks:[...], fused:[...], structured_count, visual_only_count, capture:{...}, ocr_engine, omniparser_v3}`; refusals use `error_kind` policy_refused/unsupported/capture_failed/stale.

`visual_act(ctx, window_id, mark_id, expected_capture_revision, verify=None)`: `_require(write=True)`; validation of mark id, revision and `verify={"text_contains": <=120 chars}`; sensitive marks → `needs_confirmation` (`next="ask_user"`) with presentation event and no journal/click; otherwise lease → target lock → revalidate target/bounds → `on_prepare` journal → `action.started` → final dispatch fence → `visual.click` in worker → optional `visual.verify_text` → `on_action`/`action.result` → envelope `{status: verified|failed|executed_unverified|stale|refused|unknown, effect, verification, capture_revision, visual:{mark_id, mark_source, mark_kind, confidence, capture_revision, coordinate_space, bbox, window_bounds, sensitive, label_length}, click:{point, backend}}`. Verify satisfied→verified/confirmed; unsatisfied→failed/sent_not_verified; no verify→executed_unverified.

Journal evidence allowlist additions: `visual_mark_id`, `visual_source`, `visual_kind`, `visual_confidence`, `visual_capture_revision`, `visual_coordinate_space`, `visual_bbox` (sanitized as short strings); never raw pixels, OCR text or labels. Bootstrap enables visual fallback only with `AIVELA_VISUAL_FALLBACK=1|true|yes|on`; default is off.

## 26. Gateway resource scheduling (`ComputerUseGateway` + `resources.py`)

Constructor: `ComputerUseGateway(..., scheduler: ResourceScheduler | None = None, parallel_scheduling: bool = False, scheduler_timeout_s: float = 8.0)`; a default `ResourceScheduler()` is created when omitted. `capabilities["resource_scheduler"] = {enabled, parallel_scheduling, timeout_s}`.

`_action_guard(task_id, requests, *, physical)`: awaits `scheduler.acquire(task_id, requests, timeout_s=scheduler_timeout_s)` (deduped/RW-merged, fixed sorted key order, all-or-none); then enters the machine `lease` when `not parallel_scheduling or physical`, else yields without it; releases the scheduler lease in `finally`. `ResourceTimeout` raised from a write action becomes `{status:"refused", error_kind:"resource_busy", next:"observe", reason:"resources busy: ..."}` with no journal prepared row and no dispatch.

Derived resources (trusted target only): `act` → `derive_action_resources(action, window_id=model_id, app=state.app_name, physical=True)` (window read+write, document write if resolved, `physical:input` write for invoke/click/press_key/hotkey/scroll/drag/type_text); `browser_open` → `browser:managed` write; `office_act` → `office:<app>` write plus `document:<normalized path>` write for `save_as`; `visual_act` → `window:<model_id>` write plus `physical:input` write. ResourceScheduler lease ids are assigned before reservation and released by id.

Bootstrap passes `parallel_scheduling` from `AIVELA_PARALLEL_SCHEDULING=1|true|yes|on` (default False); the production queue remains serialized in this preview.

## 27. Desktop settings → brain environment (V3 controls)

Settings JSON / `save_settings` keys: `visual_fallback` (bool, default false), `browser_authorized_domains` (comma-separated exact hostnames; lower-cased/deduplicated; empty = loopback-only; wildcard/scheme/port/whitespace rejected by `normalize_browser_domains`), `parallel_scheduling` (bool, default false). `settings_for_ui` and the `brain` status snapshot include all three. Changing any of them marks the brain configuration changed so the app restarts the brain.

Environment passed by the desktop app to the Python brain: `AIVELA_VISUAL_FALLBACK=1|0`, `AIVELA_BROWSER_AUTHORIZED_DOMAINS=<normalized list, possibly empty>` (always present), `AIVELA_PARALLEL_SCHEDULING=1|0`. Python `browser_policy_from_config` precedence: `AIVELA_BROWSER_POLICY_FILE` → `AIVELA_BROWSER_AUTHORIZED_DOMAINS` (present key, even empty, overrides data-dir file) → `<data_dir>/browser-policy.json` → default loopback policy. Bootstrap reads `AIVELA_VISUAL_FALLBACK` (creates local RapidOCR VisualFallback when enabled) and `AIVELA_PARALLEL_SCHEDULING` (gateway `parallel_scheduling`).

## 28. Visual typing (`desktop_visual_type` / `Gateway.visual_type`)

`visual_type(window_id, mark_id, expected_capture_revision, text, verify?)`: text is 1..200 Unicode characters without control characters; optional `verify={"text_contains": "..."}`. Gateway flow matches `visual_act` (authorization/write gate/lease+lock/journal metadata/presentation/dispatch fence/OCR read-back), with `action="visual_type"`, args `{action, mark_id, label_length, text_length}`, visual metadata `text_length`, and envelope `input:{typed_length, backend}`. Journal allowlist adds `visual_text_length`; raw typed text is never journaled/evidenced. Sensitive marks return `needs_confirmation` before journal/click. Executor `Win32VisualExecutor.type_text` re-validates handle/visibility/bounds and requires the target root window to be foreground, then sends `KEYEVENTF_UNICODE` SendInput events.

## 29. Browser identity / frame / upload / download / popup contract

`WindowObservation.extra` and `WindowInfo.extra`: `tab_id`, `tab_revision`, `document_id`, `document_revision`, `frames`, `blocked_frames`. Tokens include page/tab/document revisions, URL, frame path and frame document id; navigation/redirect/reload/frame navigation/popup bumps document/tab revision and invalidates old tokens (`StaleState`). Same-origin iframe controls carry `frame_path` and `doc_id` and are actioned via frame locators; cross-origin frames are not read, are listed in `blocked_frames`, and make observation complete=`partial`. File inputs have `upload=True`, `actions=[]`, direct invocation is refused, and Playwright `filechooser` is always refused (`set_files([])`). Downloads require `allow_downloads=True` and URL policy pass; files stay in the temp profile dir. All new pages/popups are closed; unauthorized ones are recorded/denied, same-scope ones closed with tab revision bump (no multi-tab adoption).

## 30. Optional OmniParser v3 icon detector

`freefall.computer_use.visual.icon_detector.OmniParserV3Detector`: pinned `microsoft/OmniParser-v2.0/icon_detect_v3/model.pt` (281,182,680 bytes, sha256 `11c6cbb77f22569fab22d86c76407a83ec81ab89dbfe28279854822d6e3fb00c`, MIT license sha256 `646f8936b8ddcd14e13e578ff6857e368780b0d1a4f6066bee89211923a373e2`), resolved from `AIVELA_OMNIPARSER_V3_MODEL`, `AIVELA_OMNIPARSER_V3_DIR/model.pt` or `~/.cache/aivela/omniparser/icon_detect_v3/model.pt`; weights are never bundled and verified by size+SHA-256 before use; lazy CPU torch runtime (not bundled), imgsz 1280 default, generic `icon` label without Florence-2 captioner (1.09 GB, not installed). `detect_regions(image, ocr, icon_detector=...)` keeps OCR-only default; `VisualFallback(icon_detector=...)` adds icon marks/fusion; `omniparser_v3_status()` stays honest when weights/torch are missing. Bootstrap enables it only with both `AIVELA_VISUAL_FALLBACK=1` and `AIVELA_OMNIPARSER_V3=1`.

## 31. Desktop settings validation/error UI

`apply_settings` validates `browser_authorized_domains` (`settings::normalize_browser_domains`) before mutating any field, so rejected saves are atomic. `settings.js normalizeBrowserDomainsInput` mirrors the normalization client-side; invalid domains show persistent inline `#stBrowserDomainsError` + toast, clear `#stSaved` (never "Saved"), and do not send; valid domains are normalized and written to `#stBrowserDomains`. `stBrowserDomains` has `aria-label` matching its visible label. EN/zh key `set.browserDomainsInvalid`.

## 32. Switchable UI styles and V3 desktop settings

Settings keys: `ui_style` (`apple-glass` default or `google-material`), `omniparser_v3` (bool default false), plus existing `visual_fallback`, `browser_authorized_domains`, `parallel_scheduling`. `normalize_ui_style`/`parse_ui_style` validate/normalize on load and `apply_settings` validates atomically before mutating; `ui_style`/`omniparser_v3` changes are in the brain-restart change tuple; `AIVELA_OMNIPARSER_V3=1|0` is passed to the Python brain. UI applies style via `document.documentElement.dataset.uiStyle` / `data-ui-style` on `<html>` early (localStorage `ff-ui-style` + snapshot), floating/confirm WebViews receive `ui_style`/`theme` in payloads. CSS token sets live in `ui/theme.css`/`ui/material.css` (Material 3) and `ui/glass.css` (floating/shared Material rules) plus the vendored, selector-scoped MIT Puppertino 2.0.0 desktop CSS in `ui/vendor/puppertino/` with thin integration sheets `ui/apple.css` and `ui/confirm-apple.css` for Apple Glass; both styles support light/dark, reduced-motion and forced-colors; no external/CDN assets or proprietary fonts.

## 33. Unified EventStream UI + voice subtitle contract

Rust `control_bridge` polls `events_snapshot` once per endpoint generation and `events_since(last_seq)` on each poll; a `resync_required` answer replaces local events from `snapshot` and resets seq; malformed/out-of-order/schema errors fail closed (no partial state), cursor resets on endpoint stop/replacement/failure. Events are sanitized (drop token/key/password/secret/path fields, redact credential/path-like strings) and capped at 60; snapshot exposes `events` (each with schema_version/seq/kind/task_id/revision/attempt_id/payload), `events_seq`, `events_resync_count`. `session.rs` adds `UiCommand::PublishEvents` → `SessionEvent::Events`; `main.rs` merges into `UiState` and adds `transcripts`/live/ptt fields to the floating snapshot. Floating UI renders a subtitle strip (latest final + current partial, role-aware, `aria-live=polite`, auto-hide + final grace, hidden when empty), Running · Listening and Interrupted chips; manager live dock renders transcripts and Activity list with allowlisted payload fields and `esc()`. No raw audio/keys/paths are rendered.

## 34. Browser multi-tab, subresource policy, external practice site

BrowserAdapter tracks per-tab `_TabState` (stable `tab_id`, WindowKey `managed-page-N`, `tab_revision`, document id/revision, snapshot/tree revision, URL) in the same isolated temp profile; legacy single-tab attributes mirror active tab. `open_new_tab(url)`, `focus_tab(ref)`, `close_tab(ref)`; same-scope authorized popups/new tabs are adopted (`popup_events[-1]` scope authorized, outcome adopted, tab_id), unauthorized/unknown closed/denied, both bump existing tab revisions and invalidate tokens; tokens bind tab_id/document and reject cross-tab use as stale. `open()` waits `domcontentloaded`; opt-in `enforce_policy_on_subresources=False` uses context routing to abort unlisted hosts. Uploads remain always refused; downloads policy/temp dir; cross-origin frames refused.

## 35. Cross-process resource mutex (`locking.py` / `resources.py` / Gateway)

`NamedResourceMutex(name)` uses Windows named mutex `Local\AivelaRes_<sha256(canonical_key)>` with non-blocking `try_acquire()` (module-level per-name gate + zero-timeout WaitForSingleObject), idempotent `release()`/CloseHandle. `ResourceScheduler(cross_process=False)` (per-call `process_wide` override) acquires OS mutexes only for WRITE keys in sorted order; same-task reentrant write leases refcount one OS mutex; timeout/cancel releases acquired OS mutexes and in-process reservation. Gateway `cross_process_resources: bool=false`, `_action_guard` passes process-wide writes, `capabilities["resource_scheduler"]["cross_process"]`; bootstrap env `AIVELA_CROSS_PROCESS_RESOURCES=1|true|yes|on`. Reads stay in-process only; non-Windows skips OS layer.

## 36. Scoped per-task origins and parallel queue prerequisites

Origin format `<base>#task:<token>` (token 8..128 `[A-Za-z0-9_-]`): `make_task_origin`, `split_task_origin(origin, expected_session)`. `ActiveWriteBindings.bind(..., task_session=...)` stores one binding per scoped origin; bare origin never resolves a scoped task; freeze/release are per task; `WriteBinding.task_session` recorded. `TaskController(per_task_origins=False)` opt-in mints unguessable task token/origin and preserves it across update/confirm/resume, default still raises OriginBusy. `TaskControlServer(allow_task_origins=False)` opt-in authenticates exact expected session or validated scoped origins; model-supplied task/revision still ignored. Production `AIVELA_PARALLEL_TASKS` default off; queue capacity 1–2 requires trusted `per_task_origin_delivery` + controller per_task_origins + task-control scoped origins; otherwise stays serialized at 1. Probe evidence proves OpenCode 1.19.6 runs one shared MCP child per server without session id in tools/call, so production parallel remains gated/off.

## 37. Optional Florence-2 captioner

`visual/florence_captioner.py`: `Florence2Captioner` verifies `icon_caption/model.safetensors` (1,083,916,964 bytes sha256 `01b934b0fe2d07b181e2d07752f16ae27c9d0ea88ddffe13a9a003aa9680f233`) + config/LICENSE hashes, requires torch/torchvision/transformers/tokenizers/timm/einops/safetensors locally, loads `local_files_only=True` CPU float32, resizes crop to 64×64, runs `<CAPTION>` greedy max_new_tokens=20, sanitizes/redacts sensitive captions to `[redacted]` (max 80 chars). `OmniParserV3Detector` auto-attaches it only on real verified-inference path; absent assets/deps or injected callables keep generic `icon`.

## V3.1 presentation-layer note (2026-12-25)

The V3.1 React UI (`clients/windows-app/ui-next/`) keeps the existing Rust
snapshot/command contract unchanged: it consumes `window.__ff.state`,
`window.__floating.state/mode/quick_closed/prefill` and sends the commands
listed in `docs/v3/V3.1_IPC_MAPPING.md` (including partial `save_settings`
patches and `resize_pill` size/region reports). `AIVELA_UI_ENGINE=legacy`
selects the embedded V3.0 shell. The trusted confirmation window keeps its
`confirm_ready`/`confirm_answer` protocol and only changes its visual tokens
(`data-ui-style="aivie"`); `ui_style` remains stored for the legacy UI but is
not exposed in the V3.1 Control Center.

## V3.2 local streaming push-to-talk note (2026-12-25)

- STT spec: `sherpa` or `sherpa:<model dir>` (`SHERPA_VENDOR`); local, keyless,
  audio never leaves the device. `session.created.stt = "sherpa"` and
  `voice_local = true`; missing runtime/model produces a `LocalSpeechError`
  surfaced as the existing push-to-talk audio error (`speech_fallback=true`).
- Wire reuse (no new event type): while push-to-talk audio arrives, changed
  partial text is sent as `live.transcript` with
  `data = {"role":"user","text":"...","final":false}` (coalesced, ≥80 ms
  between events); on release exactly one `data = {"role":"user",
  "text":"...","final":true}` is sent before any task/stop/error event for
  that utterance. Dropped/cancelled audio emits no stale partial; partials of
  the same speaker are superseded by that final. No utterance ID or separate
  RMS field is added yet.
- Rust snapshot: `transcripts` holds at most 40 entries; `record_transcript`
  replaces/moves a speaker's pending partial to the tail and removes it when
  that speaker's final arrives. V3.1 adapter/SubtitleStrip behavior is
  unchanged (`projectTranscripts` shows latest final + current partial), but
  the subtitle strip uses `w-max max-w-[440px]` so the host's `resize_pill`
  expands the floating window for long captions.
- Verified by `tests/test_ptt_streaming_sherpa.py` (11 tests) and
  `scripts/acceptance/v3_2_ptt_streaming_smoke.py` (12/12; real brain process
  with the public bilingual fixture WAV, and real host/WebView2 replay of the
  captured wire events). Physical microphone/AEC, device selection and local
  streaming for continuous Live voice remain out of scope.
