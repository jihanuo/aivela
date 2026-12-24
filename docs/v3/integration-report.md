# Aivela V3 — integration report (round 1)

Date: 2026-12-24 · Branch: `dev` (base `bc67e33`) · No paid API calls, no real microphone playback/recording, no real desktop action in this round.

## Delivered (runnable code + tests)

### WP1 — continuous voice pipeline (foundation)
- `src/freefall/audio/streaming.py`:
  - `SpeechEvent` (schema v1), `SpeechEventBus` (coalesces partials, never drops final/stop/error), `BoundedAudioIngress` (bounded capture callback queue, overflow → error + utterance reset).
  - `StreamingVoicePipeline`: reuses existing `EnergyVAD` and WAV/source helpers; emits `speech_started`, `partial`, `stable`, `final`, `speech_ended`, `error`; generation invalidation; explicit enable/mute/close; ASR errors sanitized.
  - `ReplayAsr`, `SttAdapter` (existing `STT` protocol), `local_asr_capabilities()` probe; no new dependency.
  - `IncrementalPolicy`: partial display only; stable read-only prep; correction/negation blocks prep/side effects; final never bypasses Gateway.
  - `PlaybackController` (generation cancel), `EchoGuard` (half-duplex default, full-duplex barge-in configurable), `ContinuousVoiceSession` (enable/mute/close/device_lost/bounded capture).
- Tests: `tests/test_v3_audio_streaming.py` (8 passed).

### WP2 — LiveAgent / OpenCode collaboration
- `src/aivela/integration/live_coordinator.py`:
  - `LiveIntent` + strict `parse_model_intent`; `classify_intent` deterministic EN/zh-CN rules: stop/pause/resume fast path, status questions, natural-language revisions/corrections, negation guards, annotation requests, ambiguous multi-task clarification.
  - `LiveCoordinator`: trusted-session check; status queries read state/journal without pausing; revisions go through `TaskControlServer._control("update")` or controller update; controls respect revision; unknown/stale task ids refused; response generation supersedes late answers; speech partial/stable ignored, final delegates or revises.
- Production integration: `production.py` submitter now routes natural-language query/revise/control/clarify/answer intents while a task is active (after existing fast-path controls), preserving queue behavior for real new tasks.
- Tests: `tests/aivela/test_v3_live_coordinator.py` (10 passed) including production routing; existing queue/runtime tests pass (14).

### WP3 — context, reference resolution, annotations
- `src/freefall/computer_use/context.py`: `Observation`, `ContextProjection`, `ContextAnchor`, `ResolvedReference`, `project_bounds`. Selection > hover for deictic references; recent annotation > pointer; pointer/focus fallback; duplicate names → clarify; hidden/expired/invalidated/revision-changed/other-window → stale/reobserve; coordinate spaces never mixed.
- `PresentationHub`: optional `response_id` on annotations + `invalidate_response()` removing only that answer's overlays; gateway/task_control/MCP allow-list pass `response_id`.
- Tests: `tests/test_v3_context_fence.py` (8 passed), including existing presentation/gateway tests unchanged (38 passed).

### Security fencing (integration prerequisite)
- `ComputerUseGateway.act` now performs a final `_require(ctx, write=True)` after journal preparation and `action.started` presentation, immediately before `driver.invoke`; on refusal it records `refused/effect=none` through the existing action sink and never calls the driver. Counters `_dispatch_fence_checks` / `_dispatch_fence_refusals` expose the check. Test injects a cancellation during the presentation await and verifies no native call.
- Existing immutable attempt bindings, write gate, one-time confirmation token and write-ahead journal are preserved; the journal's terminal sink records the fenced refusal.

### WP4 — capability probe
- `scripts/acceptance/v3_capability_probe.py` → `docs/v3/reuse-probe.json`: Windows 11 x64, Python 3.12.16, Cua Driver 0.82.1 available (`D:\tools\cua-driver-0.82.1\cua-driver.exe`), OpenCode 1.19.6, Playwright 1.56.0, pywin32 312, Excel/Word ProgIDs present, WebView2 159.0.4402.78; sherpa-onnx/Silero/Pipecat/PaddleOCR not installed. No Office app launched, no secrets read.
- Reuse manifest: `docs/v3/reuse-manifest.md`. No new third-party dependency.

### WP5 — resource-aware scheduling foundation
- `src/freefall/computer_use/resources.py`: `ResourceScheduler`, `ResourceLease`, `ResourceRequest`, `resource_key`, `canonical_key`, `derive_action_resources`; read sharing, write exclusion, physical input exclusive, unknown resources conservatively serialized, fixed sorted acquisition (all-or-none), cancellable waits with no reservation leak, idempotent release.
- Tests: `tests/test_v3_resources.py` (6 passed). **Not yet wired into production parallel task execution** (queue remains serialized; Stage C).

### WP6 / WP7
- WP6: existing V2.2 running+listening UI remains; no new V3 live transcript/voice UI wiring in this round.
- WP7: no new website/README claims for V3; see `docs/v3/website-claims.md`.

## Verification

- 92 targeted tests pass (new V3 32 + existing V2/version regression 60), 2026-12-24.
- Probe output committed: `docs/v3/reuse-probe.json`.
- No model/API keys were read; no paid API was called; no user desktop/window contents were inspected or captured.

## Gaps and next steps (honest)

1. Real microphone/VAD/ASR integration: adopt a local streaming ASR (sherpa-onnx) only after version/license/model-weight review; wire real TTS/AEC or keep half-duplex explicit.
2. Real OpenCode/DeepSeek end-to-end runs for V301–V305, V309, V313, V315; preserve failing runs; add recorded audio fixture and result files under `docs/v3/runs/`.
3. Feed `ContextProjection` from live WinEvent/selection/pointer/annotation streams; add Office COM STA adapter (Excel/Word) and authorized-domain browser policy; wire `response_id` annotations into the live overlay path.
4. Wire `ResourceScheduler` into gateway dispatch and a bounded (2) independent-task scheduler; enable only after V306/V311/V312 real evidence.
5. Sync shared V3 modules/tests to Freefall Windows: done for shared modules/tests in Freefall dev @ a3ac02d (60 tests passed; see Freefall `docs/v3/shared-sync.md`). Aivela-only live coordinator/production routing remains Aivela-side; full dual-repo parity still needs review.
6. Do not add V3 marketing claims until the corresponding acceptance rows move to pass with real evidence.

## Round 2 addendum — 2026-12-24

New runnable pieces added after the first V3 commit (`9711931`):

- **Local streaming ASR wired (recorded-audio replay)**: `SherpaOnnxStreamingASR` + `discover_sherpa_model` + `feed_wav_replay` in `freefall/audio/streaming.py`; model `sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20` (int8, Apache-2.0 model card + Apache-2.0 upstream torchscript; sherpa-onnx 2.0.4 Apache-2.0). Public fixture WAV replay through the real VAD+adapter+pipeline produced partial/stable/final events; evidence `docs/v3/runs/v3-sherpa-replay-2026-12-24.json` (e.g. `test_wavs/1.wav` 5.10s → wall 0.25s on this CPU, final `这是第一种第第二种叫叫呃与 ALWAYS ALWAYS什么意思啊`; test_wavs/0 split into 3 utterances across pauses). Replay wall times are not real-time/microphone latency.
- **Local TTS synthesis + cancellable playback**: `freefall/audio/tts.py` (`SapiTts` via built-in Windows SAPI/pywin32, temp WAV removed; `TtsPlaybackService` with generation cancel/barge-in). SAPI smoke 4.82s text → 22 kHz PCM, 0.09s synthesis; tests cover cancellation, superseded replies and errors without leaking text.
- **Live turn controller**: `LiveTurnController` in `live_coordinator.py` wires context resolution → `LiveCoordinator` → spoken reply via TTS, cancels old TTS on barge-in/new turn, asks clarification for stale/missing deictic context, ignores partial/stable for actions. Fixed response generation capture so a barge-in during synthesis cannot play a late duplicate reply.
- **Context registry bridge**: `ContextProjection.sync_registry()` projects fresh `DesktopRegistry` windows/entities into versioned observations (selection/pointer/focus/recent annotation, bounds/revision, secure-element exclusion, closed-window invalidation) without a second registry.
- **Authorized-domain browser policy**: `BrowserUrlPolicy` in `drivers/browser.py` (default loopback-only; exact authorized domains with opt-in subdomains; blocks credentials/private IPs/file/bad schemes; rechecks redirects/popups/downloads; gateway uses adapter validator). No real external website was opened in this round.
- **Tests**: 117 passed on 2026-12-24 across new V3 tests and V2 regression (`tests/test_v3_sherpa_asr.py`, `test_v3_tts.py`, `test_v3_browser_policy.py`, `test_v3_context_registry.py`, updated streaming/context/resources/live coordinator/live turn + existing suites).

Still open after round 2: real microphone/real-time latency + hardware echo/AEC; real DeepSeek/OpenCode runs for V301–V306/V313; Office COM STA executors and real Excel/Word tests; real authorized-domain browser E2E and frame/tab binding; wiring ContextProjection/LiveTurnController/TTS/volume/settings into the Rust/WebView UI and overlay; production ResourceScheduler parallel tasks; unified event bus/seq gap resync; performance metrics (mostly not_measured); Shared round-2 modules (streaming/TTS/context/browser/gateway) synced to Freefall dev with 80 tests passing there; Aivela live coordinator/turn loop stays Aivela-side; V3 site copy/demos; signed MSI/macOS/Linux/stable release.

## Round 3 addendum — 2026-12-24

- **Office COM STA adapters (WP4)**: `src/freefall/computer_use/drivers/office.py` adds `ComStaWorker` (dedicated STA thread, COM never crosses threads), `ExcelComAdapter` (selection/range values+formulas distinct, write values/formulas with expected_revision, read-back, save/save_as, read-only refusal, never closes user's app), `WordComAdapter` (paragraphs/headings/selection/tables read, replace paragraph, insert table, save/save_as with read-back and revision fence, never closes user's app), `office_com_available()` probe.
  - Real isolated smoke: `scripts/acceptance/v3_office_smoke.py` uses hidden `DispatchEx` instances + temp files only, synthetic data, quits only its new instances; evidence `docs/v3/runs/v3-office-com-2026-12-24.json`: Excel formula value 27000 → 45000 / saved xlsx; Word paragraph replace verified, 2×2 table inserted, saved docx; no new Office PIDs left.
  - 7 fake-COM tests (`tests/test_v3_office.py`) cover revision/read-only fences, worker threading/timeouts, async wrappers, never quitting user apps.
- **Unified event envelope/stream (guide §11)**: `src/freefall/events.py` (`EventEnvelope`, `EventStream`, `envelope_from_dict`) adds schema_version/event_id/seq/session_id/task_id/revision/attempt_id/monotonic_ms/utc_ms/payload, contiguous seq, snapshot + delta consume, resync on future/trimmed cursor, execution event attempt_id requirement, bounded sanitized payloads; 5 tests (`tests/test_v3_events.py`). Not yet wired into TaskControlServer watch/PresentationHub producers.
- **Total tests**: 129 passed on 2026-12-24 (new V3 + V2 regression).
- **Still open after round 3**: Office adapters not yet exposed through Gateway/MCP/Journal/confirmation tool surface or UI; EventStream not wired to TaskControl watch/UI producers; real browser external-site E2E; real OpenCode/DeepSeek V3 task runs; UI wiring; production parallel ResourceScheduler; remaining performance metrics; V3 website/demo; packaging of ASR/TTS/model assets; Freefall parity for Aivela-only modules.

## Round 4 addendum — Phase 0 app coverage foundation (2026-12-24)

Implemented the Phase 0 foundation from `universal-app-coverage-development-plan.md`:

- **`freefall.computer_use.apps` package** (`profile.py`, `adapter.py`, `builtin.py`, `probe.py`, `registry.py`, `__init__.py`):
  - `AppProfile` / `AdapterBinding` / `AppProfileStore` with strict invariants: grade A/B requires an available verified adapter + evidence paths; `target_coverage` cannot be worse than current grade; planned/disabled adapters cannot be marked verified.
  - `AppAdapter` protocol + plain-data `ActionSpec` / `AdapterObservation` / `AdapterResult` / `AdapterVerification` / `AppCapabilities`; structured error kinds (`unsupported/stale/disabled/ambiguous/timeout/policy_refused/unknown/failed`).
  - `CapabilityProbe`: read-only signals (UIA nodes, MSAA, COM ProgID, CDP/Electron/WebView2, custom-drawn ratio, admin/UAC, secure desktop) → grade, usable adapters, fallback order, explicit block reason; no screenshot/user window enumeration.
  - `AdapterRegistry`: registers adapters, selects by profile fallback order/framework, excludes unavailable/planned adapters, caches capability probes and invalidates cache + adapters on window/app invalidation.
- **Builtin profiles (12)**: notepad/calculator/explorer A; managed-browser/excel/word B; edge-chrome-real/vscode/windows-settings/vlc/paint C planned; custom-drawn-test D→C planned. `managed-browser` no longer claims `msedge.exe`/`chrome.exe` so normal browsers resolve to the planned real-browser profile.
- **Read-only probe script**: `scripts/acceptance/v3_app_probe.py` → `docs/v3/app-profiles.json`, `docs/v3/app-coverage.json`. Current machine: Cua=True, Office COM=True, Playwright=True, sherpa=True; 12 profiles (A3/B3/C5/D1), 5 profiles with installed executables; no user windows/screenshots/documents touched.
- **Tests**: `tests/test_v3_apps.py` (6 passed) + full V3/V2 regression **135 passed** on 2026-12-24. Evidence `docs/v3/runs/v3-unit-2026-12-24-r4/result.json`.
- **Freefall sync**: shared `computer_use/apps`, tests and probe script synced; Office smoke evidence copied; Freefall shared suite now **98 passed**; `docs/v3/app-profiles.json`/`app-coverage.json` generated there too.

Next Phase 1 work (not done in this round): wire Office adapters into Gateway/MCP/Journal/confirmation/UI tool surface; integrate EventStream into TaskControl watch/PresentationHub; build visual fallback (OmniParser v3 + OCR + Set-of-Marks + fusion/coords); real authorized-site browser E2E; V3 UI integration.

## Round 5 addendum — EventStream wired into TaskControl + presentation attempt identity (2026-12-24)

- `PresentationHub.action_started/action_result` now carry an optional `attempt_id`; `ComputerUseGateway` passes `record["attempt_id"]` into both events so execution events have immutable attempt identity.
- `TaskControlServer` now owns an `EventStream` and publishes:
  - `control.revoked` on pause/update/cancel with task_id, revision, payload {op, phase, reason}; `task.updated` on every control op;
  - `entity.updated` after successful structured reads (`desktop_list/observe/read`);
  - mirrors presentation events during watch sync: `action.started/action.result` (only when `attempt_id` is present), `annotation.upsert/remove/clear`, `needs_confirmation`, `task.phase`, `scope.reset`.
- New authenticated loopback ops + client methods: `events_snapshot` → snapshot, `events_since(since)` → delta or `resync_required` + fresh snapshot; existing `watch` remains unchanged.
- Tests: `tests/test_v3_event_wiring.py` (3 passed) covering gateway attempt_id propagation, TaskControl snapshot/delta/resync/control events, presentation mirroring with missing-attempt rejection and entity read events. Full regression after change: **138 passed**.
- Freefall sync: shared `presentation.py`/`gateway.py` attempt_id propagation synced; existing presentation/gateway suites pass there (shared total 98).

Next: Office adapter tool surface through Gateway/MCP/Journal/confirmation; visual fallback pipeline (OmniParser v3 + OCR); browser real-site E2E; V3 UI consumption of events_snapshot/events_since; ResourceScheduler production wiring.

## Round 6 addendum — Office tool surface wired through Gateway/MCP/Journal/confirmation (2026-12-24)

Implemented Phase 1 WB-1 (Office Adapter 接入) from `universal-app-coverage-development-plan.md`:

- **Closed tool contract** (`freefall.computer_use.office_tools`): fixed enum tables `OFFICE_APPS=(excel, word)`, read ops (excel: summary/read_selection/read_range; word: read_document/read_selection), write ops (excel: write_range/save/save_as; word: replace_paragraph/insert_table/save/save_as), per-op arg validation (A1 ranges, <=200 cells, <=4000 text chars, extension-checked save_as paths, DDE/macro-sheet formula patterns refused). No shell, no arbitrary COM ProgID/method name, no free-form kwargs.
- **Gateway** `office_read` / `office_act`: task/attempt/scope authorization, write gate, machine lease, write-ahead journal with sanitized args (values shape/cell count, `text_length`, `path_name`; raw text/values never journaled), one-time confirmation for `save`/`save_as` bound to the exact request (task, attempt, scope, app/op, args, expected_revision), final dispatch fence, read-back verification (`source=office_com`), unified error kinds `unsupported/stale/policy_refused/needs_confirmation/unknown`. Adapters are created lazily and never start or quit a user's Office app; async wrappers are preferred and sync adapter methods run on a worker thread.
- **ContextProjection** `sync_office`: a successful Office read projects the document (focus) and selection (selection) in explicit `document_logical` space with bounded TTL; Excel formula selection resolves "这个公式" → `office:excel:selection`; document identity switch invalidates the previous office observations; older revisions are ignored. Bootstrap creates a projection and attaches it to the gateway.
- **Adapter revision fix**: Excel/Word `save_as` now keeps the document revision monotonic and updates the tracked identity after `SaveAs`/`SaveAs2`; previously a path change reset revision to 0 and a stale pre-save `expected_revision=0` could pass. Found by the real Gateway smoke.
- **MCP**: `desktop_office_read` / `desktop_office_act` registered in the structured tool policy with the closed validator; `DESKTOP_PROMPT_V2` documents both tools and directs Excel/Word content tasks to them (re-read after edits/saves, never claim a save without verified status).
- **TaskControl**: `DESKTOP_OPS` includes both office tools; `desktop_office_act` is refused for frozen attempts; `desktop_office_read` publishes `entity.updated`; gateway presentation action events carry `attempt_id` and mirror into EventStream during watch. Fixed the loopback wire collision where a tool argument named `op` collided with the tool-name field: `TaskControlClient.desktop_call` now carries the tool verb as `desktop_op` (also fixes explicit `desktop_annotate` op through the loopback).
- **Tests**: `tests/test_v3_office_gateway.py` (5 shared: contract, context projection/deictic, gateway journal/confirmation/read-back, declined/stale/read-only/journal-failure/dispatch-fence, invalid requests) and `tests/test_v3_office_wiring.py` (2 Aivela-only: MCP policy, TaskControl binding/frozen/events). Aivela V3/V2 regression **158 passed**; Freefall shared suite **101 passed**.
- **Real isolated smoke** (`scripts/acceptance/v3_office_gateway_smoke.py` → `docs/v3/runs/v3-office-gateway-2026-12-24.json`): hidden DispatchEx Excel/Word instances, synthetic data only. Excel: 4 writes verified, B5 formula `=SUM(B2:B3)` → 27000, "这个公式" resolved to `office:excel:selection`, write `=SUM(B2:B4)` → 45000, save_as xlsx (9250 bytes) with confirmation, stale revision refused with value unchanged, declined save refused, journal 7 prepared / 7 terminal, no raw values/text in journal. Word: paragraph 2 replaced and read back (`New verified summary`), 2×2 table, save_as docx (10485 bytes) with confirmation, journal 3/3, no raw text in journal. No leftover Excel/Word PIDs; user Office processes untouched.

Honest limits: not run on a user-open document, not yet driven by the live OpenCode/DeepSeek model loop, Office UI/settings surface and dedicated EventStream office document events not built, and the old direct-adapter smoke evidence remains for the adapter-level baseline.

## Round 7 addendum — Authorized-domain browser policy config, post-action navigation guard, real example.com E2E (2026-12-24)

Implemented the first part of Phase 1 WB-2 (浏览器真实站点策略):

- **User policy config** (`browser_policy_from_config` in `drivers/browser.py`): default stays loopback-only; explicit local user config loads from `AIVELA_BROWSER_POLICY_FILE` (path to a JSON object) or `<data_dir>/browser-policy.json` using the closed `BrowserUrlPolicy.from_config` keys (`authorized_domains`, `allow_loopback`, `include_subdomains`, `allow_downloads`, `allow_file_urls`). Missing/malformed/oversized/unknown-key files raise `InvalidArguments`; bootstrap catches an invalid file, logs a note and falls back to loopback-only (never to implicit authorization). `ComputerUseGateway.capabilities` now reports `browser_policy.describe()` for diagnostics/UI.
- **Post-action navigation guard**: `_settle_navigation` re-checks the page URL after click/invoke/toggle/press_key/hotkey; if navigation/redirect/form-submit left the authorized scope the browser temp session is dropped (`_drop_session`, closes context and removes temp profile) and a `Refused` reason is returned. `open()` redirects and generic launch failures also drop the session while leaving the adapter reusable for a fresh temp profile. `observe()` refuses and drops out-of-scope pages; download cancels and popup closing remain enforced.
- **Tests**: `tests/test_v3_browser_policy.py` adds config-loading tests (data_dir file, env override, malformed/unknown/oversized/missing, loopback default) and navigation guard tests (out-of-scope click drops session/records denied event; same-scope click updates last URL). Aivela V3/V2 regression **160 passed**; Freefall shared suite **103 passed**.
- **Real authorized-site smoke** (`scripts/acceptance/v3_browser_authorized_smoke.py` → `docs/v3/runs/v3-browser-authorized-2026-12-24.json`): public harmless `https://example.com` only, `authorized_domains=["example.com"]`, temporary isolated Edge/Playwright profile, through the Gateway path: unlisted `https://iana.org` refused before launch; authorized open verified with journal prepared; DOM observe returned Link "Learn more" with stable state revision on repeat; clicking it navigated to `https://www.iana.org/help/example-domains`, which was refused after the action, the temporary session was dropped (managed window closed, `session_dropped=true`) and denied events recorded; reopening `https://example.com` with a fresh profile verified. No account, form submission, payment or user browser data touched.

Honest limits: no authenticated test account or multi-step form on a real site, no real download/upload E2E (policy unit tests only), no cross-origin frame/tab revision binding, and the real-site smoke depends on outbound network availability.

## Round 8 addendum — Visual fallback MVP (local OCR + Set-of-Marks + Gateway click/read-back) (2026-12-24)

Implemented the first real WP-C visual fallback loop for text-bearing custom-drawn controls:

- **New package** `freefall.computer_use.visual`: `coords.py` (five explicit coordinate spaces, `Bounds`, `to_global_physical`/`to_window_viewport`, `iou`, containment), `capture.py` (explicit-authorization region capture only; max pixel budget/black-or-protected-frame rejection; metadata with bounds/DPI scale/content hash, no image persisted), `ocr.py` (`RapidOcrEngine` wrapping `rapidocr-onnxruntime` 1.4.4, Apache-2.0, local PP-OCRv4 ONNX models, no cloud; sensitive labels—password/passcode/OTP/验证码/密码/支付/银行卡等—redacted at the OCR boundary to `[redacted]`), `detector.py` (OCR text regions; honest `omniparser_v3_status()` unavailable—weights/adapter not installed; only MIT `icon_detect_v3` allowed later), `marks.py` (bounded deterministic Set-of-Marks numbering/dedupe, sensitive label redaction, in-memory overlay rendering), `fusion.py` (structured entities win; matching marks attached as evidence; visual-only candidates; ambiguity flagged; secure entities excluded), `executor.py` (`Win32VisualExecutor`: physical-pixel click after IsWindow/visibility/rect-stability/same-pid/WindowFromPoint/GA_ROOT hit-test checks), `fallback.py` (`VisualFallback`: locate → marks/fusion → revision/TTL-bound target validation → click → fresh capture + OCR read-back verification; capture consumed by one click).
- **Gateway**: `visual_locate(ctx, window_id?, query?)` and `visual_act(ctx, window_id, mark_id, expected_capture_revision, verify={"text_contains"})`, gated by trusted `visual_authorized` (default **False**; bootstrap enables only when `AIVELA_VISUAL_FALLBACK=1/true/yes/on` and local OCR is available). Actions flow through authorization/write gate/machine lease/target lock/write-ahead journal/presentation/final dispatch fence; journal/record carries only mark id/source/kind/confidence/capture revision/coordinate space/bbox/window bounds (no label text, no raw pixels); sensitive marks return `needs_confirmation` (`next=ask_user`) without journal/click; out-of-scope/virtual-browser windows refused; no verify → `executed_unverified`. `capabilities["visual_fallback"]` exposes authorization/OCR/executor/OmniParser status.
- **Journal**: added visual metadata keys (`visual_mark_id`, `visual_source`, `visual_kind`, `visual_confidence`, `visual_capture_revision`, `visual_coordinate_space`, `visual_bbox`) to the allowlist; bootstrap `_journal_prepare` flattens sanitized record metadata; terminal verified records use the actual verification source (`visual_ocr`).
- **MCP/TaskControl/prompt**: `desktop_visual_locate` / `desktop_visual_act` registered with closed validation; `DESKTOP_OPS` extended; frozen attempts refuse `desktop_visual_act`; `desktop_visual_locate` publishes `entity.updated`; prompt instructs these are fallback-only and never for password/payment/verification fields.
- **Tests**: shared `tests/test_v3_visual_fallback.py` (8: coords, capture auth/blank/size, OCR redaction/coords, marks dedupe/redaction, fusion structured-first/ambiguous/secure exclusion, fallback click/verify/stale/TTL, gateway locate/act/journal/sensitive/dispatch-fence, default-off) + Aivela `tests/test_v3_visual_wiring.py` (3: MCP policy, TaskControl/frozen, journal flatten/sanitize/source). Aivela V3/V2 regression **171 passed**; Freefall shared suite **111 passed**. `rapidocr-onnxruntime==1.4.4` (+ onnxruntime/numpy/opencv-python) installed in both dev venvs; not yet bundled into the portable installer.
- **Real isolated smoke** (`scripts/acceptance/v3_visual_fallback_smoke.py` → `docs/v3/runs/v3-visual-fallback-2026-12-24.json`): synthetic borderless Tk Canvas window (pure custom-drawn background + text items, zero UIA controls; only its own 700×380 region captured). Real RapidOCR (confidence 0.992, label `Start Calc`, global physical bbox 500,408,222,41; dpi_scale 1.25) → Gateway locate/act with `verify={"text_contains":"Done 42"}` → real Win32 click at (611,428) → canvas handler changed drawn text to `Status: Done 42` → fresh capture + OCR matched `Status: Done 42` (`visual_ocr`, satisfied) → `verified`/`confirmed`; journal 1 prepared / 1 terminal `desktop:visual_click` with metadata only (`prepared_has_label_or_image=false`); presentation attempt id `att-visual`. No other window captured/clicked; no raw image saved; no cloud upload.
- **Coverage**: `custom-drawn-test` profile updated to C → C `isolated-verified` with `visual-ocr` adapter + evidence (probe: 12 profiles, A3/B3/C6/D0); `docs/v3/reuse-manifest.md` records RapidOCR/PP-OCRv4 provenance and `v3_app_probe.py` now probes local OCR/OmniParser.

Honest limits: only text-bearing custom-drawn controls are covered; icon-only/no-text controls require the MIT OmniParser v3 detector + Florence-2 captioner, whose weights/adapter are not installed (HuggingFace unreachable/too large this round). No visual typing/scroll/hotkey, no local VLM grounding, no third-party real custom app run, and visual authorization UI/settings is not built yet (environment flag only). No new website/marketing claims.

## Round 9 addendum — ResourceScheduler wired into Gateway (WP-D partial) (2026-12-24)

- **Gateway resource leases** (`ComputerUseGateway(..., scheduler=None, parallel_scheduling=False, scheduler_timeout_s=8.0)`): a `ResourceScheduler` is created by default (or injected); every write action acquires derived resource leases around dispatch via `_action_guard`, then the existing machine write lease:
  - `act`: `derive_action_resources(action, window_id=resolved model_id, app=state.app_name, physical=True)` — window read/write, document write when applicable, global `physical:input` write for invoke/click/press_key/hotkey/scroll/drag/type_text;
  - `browser_open`: `browser:managed` write; `office_act`: `office:<app>` write + `document:<canonical path>` write for `save_as`; `visual_act`: `window:<model_id>` write + `physical:input` write.
  - `_action_guard` acquires scheduler lease(s) first (all-or-none, fixed sorted order, timeout) then the machine input lease; `finally` releases scheduler lease. `ResourceTimeout` maps to `refused` with `error_kind="resource_busy"`, `next="observe"` and no journal/dispatch. Existing `DesktopBusy` behavior unchanged.
  - Default `parallel_scheduling=False` keeps the global machine write lease around every write (no behavior change) while recording/enforcing resource write exclusion and physical-input ownership. The opt-in `parallel_scheduling=True` (bootstrap env `AIVELA_PARALLEL_SCHEDULING=1|true|yes|on`) limits the machine lease to physical-input actions so independent non-physical actions on distinct resources can overlap; same-resource writes still conflict and physical actions still hold the global input lease. The production task queue remains serialized; enabling the queue for up to 2 simultaneous tasks is not done yet.
  - `capabilities["resource_scheduler"]` reports `{enabled, parallel_scheduling, timeout_s}`.
- **Scheduler fix**: `ResourceScheduler.acquire` now assigns the lease id before reservation and `_release` matches holders by lease id, so releasing one re-entrant lease can never drop another lease's holder entry.
- **Tests**: shared `tests/test_v3_scheduler_wiring.py` (5: re-entrant lease id/fixed-order all-or-none, Gateway derived holders during dispatch and cleanup, resource conflict → refusal without dispatch + success after release, default-off parity vs opt-in parallel overlap + same-window conflict + physical-input machine lease, derived-resource matrix). Aivela V3/V2 regression **176 passed**; Freefall shared suite **116 passed**.

Honest limits: no two simultaneous production tasks/OpenCode sessions yet (the queue and single active-task binding remain unchanged); cross-process resource coordination is still only the machine input mutex, not per-resource named mutexes; real two-app/file/Office/browser conflict evidence is still pending (V311/V312 partial).

## Round 10 addendum — Desktop settings for visual fallback, browser domains and scheduling (WP-E partial) (2026-12-24)

- **Rust settings** (`clients/windows-app/src/settings.rs`): added `visual_fallback: bool` (default **false**), `browser_authorized_domains: String` (default empty = loopback-only), `parallel_scheduling: bool` (default **false**), all with serde defaults so existing settings files keep loading. `normalize_browser_domains` accepts comma-separated exact hostnames, lower-cases/deduplicates, rejects wildcards/schemes/ports/whitespace and single-label non-localhost hosts; invalid input is an error that leaves `apply_settings` unchanged. `settings_for_ui` and the brain status snapshot expose the three fields.
- **Brain env wiring** (`brain.rs`): `AIVELA_VISUAL_FALLBACK`, `AIVELA_BROWSER_AUTHORIZED_DOMAINS`, `AIVELA_PARALLEL_SCHEDULING` are passed to the Python brain process; changing any of them is detected by `apply_settings` so the brain restarts with the new value.
- **Settings UI** (`ui/js/settings.js`, `ui/js/i18n.js` EN + zh): Advanced pane adds a Visual fallback (local OCR) switch with explicit privacy/redaction description, an Authorized browser domains text field (placeholder `example.com, docs.example.org`), and an experimental Parallel resource scheduling switch (notes task queue remains serialized). `collectSettings`/`wirePane` send/save the new fields.
- **Python browser config** (`drivers/browser.py`): `browser_policy_from_config` now accepts `AIVELA_BROWSER_AUTHORIZED_DOMAINS` (comma separated) between `AIVELA_BROWSER_POLICY_FILE` and `<data_dir>/browser-policy.json`; a present-but-empty env value means loopback-only and overrides a data-dir file so the settings UI can revoke domains. Validation stays the closed `BrowserUrlPolicy` rules; Python tests cover env list, empty override and invalid wildcard.
- **Verification**: Rust `cargo test --locked --offline -p freefall-app --bin aivela` → **133 passed, 0 failed, 1 ignored**; release binary rebuilt (`clients/target/release/aivela.exe`); Python browser tests 10 passed; Aivela V3/V2 regression unchanged at 176 passed (same test count, extra assertions); Freefall shared suite 116 passed. No desktop UI screenshot E2E of the new settings was run this round.

Honest limits: the portable bundle (`packaging/out/...`) was not rebuilt; the new settings take effect on the next brain start (restart prompt follows existing behavior); Office/visual/browser end-to-end flows still need the human/model loop; parallel scheduling remains gateway-level only (queue serialized).

## Round 11 addendum — Parallel subagent round: visual typing, browser real-site, settings UI E2E, real model E2E, OmniParser v3, packaging (2026-12-24)

### 1. Visual typing (`visual_type`)

- `Win32VisualExecutor.type_text` sends Unicode via `SendInput` (`KEYEVENTF_UNICODE`), after re-validating the target window handle/rect and requiring it to be the foreground root window; control chars/newlines refused, max 200 chars.
- `VisualFallback.type_text` clicks the mark to focus, waits 80 ms, types, consumes the capture; sensitive marks are refused (`VisualPolicyError`) in addition to Gateway refusal.
- `ComputerUseGateway.visual_type` has the same write path as `visual_act` (authorization, write gate, lease/target lock, journal metadata only, presentation, dispatch fence, OCR read-back verify). `desktop_visual_type` added to MCP closed tools (validation: text 1-200 chars, no control chars, optional `verify={"text_contains"}`), TaskControl (frozen guard), and model prompt; journal allowlist adds `visual_text_length`.
- Real smoke `scripts/acceptance/v3_visual_typing_smoke.py` → `docs/v3/runs/v3-visual-typing-2026-12-24.json`: synthetic borderless Tk Canvas with custom-drawn `Type Here` field and redrawn `Typed:` line (zero UIA controls). RapidOCR located mark m1 (0.999); Gateway `visual_type` clicked at `(351,103)` canvas coords, typed `hello42`, canvas key handler redrew `Typed: hello42`, fresh OCR read-back matched (`verified/confirmed`); journal 1 prepared / 1 terminal `desktop:visual_type`, `raw_text_in_journal=false`; no raw text/image saved.

### 2. Browser real-site completion (WP-B2)

- `drivers/browser.py`: observations now expose `tab_id`, `tab_revision`, `document_id`, `document_revision`, `frames`, `blocked_frames` (and `WindowInfo.extra`); element tokens bind page/tab/document/revision/URL/frame path/frame doc id and go stale on navigation, redirect, reload, frame navigation or popup/tab events, requiring re-observe. Same-origin iframe controls are collected with frame-path identity and actioned through frame locators; cross-origin frames are refused (marked `blocked_frames`, observation `partial`), never flattened. File inputs are flagged `upload=True` with no actions; direct upload invocation is refused and a Playwright `filechooser` handler refuses every chooser via `set_files([])` without reading user files/hanging. Downloads are denied by default, allowed only when `allow_downloads=True` and the URL passes `check_url`, and confined to the temp profile. New tabs/popups are closed; unauthorized ones recorded/denied, same-scope ones closed safely with tab revision bump (single managed page; no multi-tab adoption).
- Tests: `tests/test_v3_browser_policy.py` + `tests/test_browser_adapter_v2.py` → 13 passed.
- Real local fixture smoke (`scripts/acceptance/v3_browser_realsite_smoke.py` → `docs/v3/runs/v3-browser-realsite-2026-12-24.json`): real Edge headless temp profile; login form fill + submit readback with password value redacted (`None`); same-origin iframe interaction; cross-origin iframe refused; upload direct/chooser refused (~125 ms, no hang); download denied default and allowed into temp profile when enabled; unauthorized popup closed/denied, same-scope popup closed; same-URL reload and same-scope navigation changed document id/revision and invalidated old tokens; Gateway open/set_value/submit verified with confirmation. Precision notes recorded (default loopback allows any loopback port, so second local port is cross-origin for iframe rule only; `*.localhost` popup may make a brief local request before closure, never observed/acted on).

### 3. Settings UI screenshot E2E + bug fixes (WP-E)

- New harness `scripts/acceptance/v3_settings_ui_smoke.py` launches the rebuilt release `aivela.exe` with isolated `APPDATA`/`LOCALAPPDATA`/`WEBVIEW2_USER_DATA_FOLDER`, unique `AIVELA_INSTANCE_MUTEX`, CDP port, dead loopback brain URL and demo/native provider with credential env stripped (no paid calls). Verified 11/11 required + 2/2 optional checks: controls/defaults in Advanced pane, EN labels/placeholder, toggles + normalized domains persist to isolated `settings.json`, UI reflects saved values, zh-CN labels, invalid domain rejected with previous settings kept, restore defaults, clean quit via IPC. Screenshots (CDP page only, EN/zh/default/saved/invalid) + `evidence.json`: `docs/v3/runs/v3-settings-ui-2026-12-24/`.
- Bugs found by the first run and fixed in this round:
  - `main.rs apply_settings` now validates/normalizes `browser_authorized_domains` before mutating any field, so a rejected save is atomic (test asserts visual/parallel/domains unchanged).
  - `settings.js` now validates/normalizes domains client-side before saving, shows a persistent inline error (`#stBrowserDomainsError`) + toast and never shows a false "Saved"; input has `aria-label`; EN/zh `set.browserDomainsInvalid` added.
  - Rebuilt release and reran the harness: status pass, bugs_found 0. Rust tests 133 passed.

### 4. Real DeepSeek/OpenCode Office E2E

- New script `scripts/acceptance/v3_real_model_e2e.py` → `docs/v3/runs/v3-real-model-2026-12-24.json` (status pass). Real provider/model DeepSeek `deepseek-flash` through OpenCode 1.19.6 with restricted `aivela-desktop` MCP and the production runtime hook; synthetic isolated hidden Excel-compatible workbook (`Sheet1!B2=100`), no save.
- Model made exactly 3 tool calls: `desktop_office_read` (B2 100, revision 0) → `desktop_office_act` write_range (4242, `verified`, revision 1, `source=office_com`) → `desktop_office_read` (B2 4242, revision 1); final reply stated the verified value; independent post-task COM read-back also returned 4242. Duration task 7.085 s / total 23.91 s; OpenCode usage input 6060, output 339, cost 0.00119501. Journal `desktop:office_write_range` verified. No new processes left; temp dirs removed.
- Key handling: read in-process from `C:\Users\wjx\Desktop\api-key.txt`, injected only into child env; never printed/logged/stored in evidence/argv; evidence checked for key-like strings (none). Honest note: on this machine `Excel.Application` COM is serviced by WPS Office (`et.exe`, COM reports Excel 12.0), not Microsoft Excel; hidden adapter passed via existing gateway `office_adapters` injection because `GetActiveObject` is unreliable for hidden `DispatchEx`. This is one minimal task, not the full V3 matrix.

### 5. OmniParser v3 `icon_detect_v3` (MIT, opt-in)

- Verified upstream model card + folder LICENSE (MIT, Copyright Microsoft) from `microsoft/OmniParser-v2.0/icon_detect_v3` via ModelScope mirror; license sha256 `646f8936...`, weights `model.pt` 281,182,680 bytes sha256 `11c6cbb7...`; old AGPL `icon_detect` never downloaded/used. Florence-2 `icon_caption` (MIT, ~1.09 GB + transformers) not downloaded (over size budget); regions use generic `icon` labels.
- New `visual/icon_detector.py` (`OmniParserV3Detector`: pinned provenance, size+SHA-256 check, letterbox, YOLO decode+NMS, optional captioner hook with sensitive redaction, lazy torch CPU runtime, checks `torch` in aivela venv only; weights cached at `~/.cache/aivela/omniparser/icon_detect_v3/model.pt`, not bundled). `detector.py` `detect_regions(..., icon_detector=None)` stays OCR-only by default; `omniparser_v3_status()` reports honest weights/runtime state; `VisualFallback(icon_detector=...)` optionally merges icon regions into marks/fusion; bootstrap enables it only when `AIVELA_VISUAL_FALLBACK` and `AIVELA_OMNIPARSER_V3=1` (default off; no UI toggle yet).
- Real probe (`scripts/acceptance/v3_omniparser_probe.py` → `docs/v3/runs/v3-omniparser-probe-2026-12-24.json`): synthetic 640×360 image, CPU imgsz 1280 conf 0.05, cold 7,777.6 ms / warm 4,259.2 ms, 5 icon regions with `global_physical_px` origin shift `(100,200)` verified, confidences 0.099–0.668. Tests: `tests/test_v3_visual_omniparser.py` 8 mocked unit tests + fallback icon test 1 (total visual tests 18). Honest limits: no Florence-2 captions, CPU latency, synthetic image only; not yet an icon-only end-to-end click smoke on a custom-drawn app or third-party app.

### 6. Packaging

- `pyproject.toml` adds optional extra `visual = ["rapidocr-onnxruntime==1.4.4"]`; `clients/windows-app/packaging/build-portable.py` installs `[browser,visual]` and README.txt mentions visual fallback/browser domains; `THIRD_PARTY_NOTICES.md` now documents RapidOCR/PP-OCRv4 + transitive packages and OmniParser v3 icon_detect_v3 provenance/license (external, optional, not bundled).
- Portable bundle rebuilt at `clients/windows-app/packaging/out/Aivela-win-x64` (668 MB; Aivela.exe sha256 `dc88430a82ef856cac9b97793301ae5d1e76a7c215bef0bf09f7524ea5eb9c10`, same as release exe). Bundle brain verifies `freefall`/`aivela` imports and local OCR available; OmniParser unavailable in bundle (torch/weights intentionally not bundled).

### 7. Verification summary

- Aivela Python V3/V2 regression: **189 passed**; Freefall shared suite: **129 passed**; Rust freefall-app tests: **133 passed, 0 failed, 1 ignored**; release exe rebuilt.
- Evidence files: `v3-visual-typing-2026-12-24.json`, `v3-browser-realsite-2026-12-24.json`, `v3-settings-ui-2026-12-24/` (evidence + 4 PNGs), `v3-real-model-2026-12-24.json`, `v3-omniparser-probe-2026-12-24.json`.

Honest remaining gaps: task queue remains serialized (no two simultaneous OpenCode tasks), no cross-process per-resource mutex beyond the machine input mutex, OmniParser icon-only end-to-end click/Florence-2 captions not verified, no UI toggle for OmniParser, no real external-site authenticated account, same-scope popups closed rather than multi-tab, portable release asset on GitHub not re-uploaded (local bundle rebuilt only), and V3 live voice/subtitle/event-stream UI still pending.
