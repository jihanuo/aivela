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
