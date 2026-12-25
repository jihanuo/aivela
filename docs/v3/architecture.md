# Aivela V3 — Real-time Desktop Collaboration architecture (implementation record)

Baseline: Aivela v0.1.0-dev-preview (`dev` @ `bc67e33`) + this V3 development round (2026-12-24).
This file maps the V3 guide onto the existing runtime. It is an implementation record, not a claim that every V3 scenario has passed real-device acceptance.

## Mapping to the existing runtime

| V3 layer | Implemented / reused | Status |
|---|---|---|
| Audio capture / VAD / STT protocol | Existing `freefall.audio.sources`, `EnergyVAD`, `STT` protocol, `clean_transcript`, `is_stop`; new `freefall.audio.streaming` wraps them for continuous sessions | Implemented |
| Streaming voice events | `StreamingVoicePipeline` → `SpeechEvent` (versioned/sequenced) → `SpeechEventBus`; `BoundedAudioIngress`, `ReplayAsr`, `SttAdapter`, `PlaybackController`, `EchoGuard`, `ContinuousVoiceSession` | Implemented (WAV replay/unit; real mic + local streaming ASR not enabled) |
| LiveAgent / OpenCode collaboration | Existing `TaskController`, `TaskControlServer`, production submitter, OpenCode backend; new `aivela.integration.live_coordinator` (`LiveIntent`, `parse_model_intent`, `classify_intent`, `LiveCoordinator`) | Implemented (deterministic + schema path; no model classifier/real DeepSeek run in this round) |
| Task control / trust | Existing `ActiveWriteBindings`, `TaskControlServer` revisions, `TaskJournal`; new final dispatch fence in `ComputerUseGateway.act` and response-generation invalidation | Implemented + unit tested |
| Context / Registry | Existing `DesktopRegistry`, `RefreshCoordinator`, `EntityFollow`, `PresentationHub`; new `freefall.computer_use.context.ContextProjection` + `Observation` + `project_bounds` | Implemented as a projection/resolver module (not yet fed from the live WinEvent/Office adapters) |
| In-place feedback | Existing `desktop_annotate`, `PresentationHub`, overlay; new `response_id` on annotations and `PresentationHub.invalidate_response()` | Implemented (backend + presentation tests) |
| Drivers | Existing Cua Driver adapter (external `cua-driver` 0.82.1), managed Playwright BrowserAdapter, `HybridDriver` | Reused; WP4 probe recorded in `docs/v3/reuse-probe.json`; real-domain browser policy and Office COM executors not implemented in this round |
| Resource scheduling | New `freefall.computer_use.resources.ResourceScheduler` + `derive_action_resources` | Implemented as scheduler foundation + tests; production queue remains serialized (parallel multi-task execution not enabled) |
| Client UI | Existing Rust/Wry floating UI with running+listening state (V2.2); no new live transcript/voice UI wiring in this round | Unchanged |
| Website / marketing | No new V3 capability claims published | Unchanged |

## Data flow (implemented core)

```text
WAV replay / capture callback
  -> BoundedAudioIngress (bounded; overflow resets utterance + emits error)
  -> StreamingVoicePipeline (EnergyVAD + ASR adapter)
       -> SpeechEvent(speech_started / partial / stable / final / speech_ended / error)
       -> SpeechEventBus (partial coalescing; final/ended never dropped)
       -> IncrementalPolicy (partial=display only; stable=read-only prep; final=task, still gated)
       -> LiveCoordinator.handle_speech_event
            -> classify_intent (deterministic fast path, EN/zh-CN)
            -> LiveCoordinator.handle_intent
                 -> TaskControlServer._control("update"/"pause"/"resume"/"cancel") [trusted revision]
                 -> submit callback -> existing production task queue / OpenCode
       -> PlaybackController (cancel generation; EchoGuard half-duplex by default)
```

## Trust and safety boundaries retained

- A `final` transcript is **not** authorization. Pause/resume/revise/cancel go through the existing `TaskControlServer` revision checks; writes still go through `authorize_write`, one-time confirmations and the machine lease.
- The model-facing intent JSON is schema-validated (`parse_model_intent`); `task_id`/`expected_revision` only select among trusted active tasks. Unknown tasks, stale revisions and untrusted sessions are refused, never silently retargeted.
- Multi-task references without an explicit target ask for clarification; they never default to the most recent task.
- `ComputerUseGateway.act` now performs a **final dispatch fence** after journal preparation and presentation awaits, immediately before `driver.invoke`. If authorization/attempt/scope/stop state changed during those awaits, the action is refused and no native call is made; the journal records the refusal.
- `ContextProjection` keeps source/version/validity per observation and refuses to resolve stale, invalidated, hidden or revision-mismatched targets; coordinate spaces are explicit and never mixed without a transform.
- Half-duplex echo guard is the default because no real AEC is wired: microphone chunks during TTS playback are dropped instead of risking self-trigger. Full-duplex barge-in is supported when a capable audio path/AEC is provided.

## Not done in this round (explicit gaps)

- Real microphone capture, real local streaming ASR model (sherpa-onnx not installed), TTS synthesis/playback with AEC (SAPI existing push-to-talk path is separate).
- Real OpenCode/DeepSeek end-to-end runs for V301–V305, V307–V313, V315; no paid API usage was forced.
- Real authorized-domain browser policy, tab/document binding, download/upload gating; Office COM executors (probe shows Excel/Word ProgIDs exist, but no COM STA worker was added).
- Wiring `ContextProjection` from live WinEvents/Office/browser adapters and live Agent annotations with `response_id` into the overlay UI.
- Wiring `ResourceScheduler` into parallel independent OpenCode sessions (P1 Stage C); unknown resources remain conservatively serialized in the module's policy.
- Freefall Windows sync: shared modules/tests synced in Freefall dev (V3 round 2: streaming/sherpa, TTS, context projection, browser policy, gateway validator, tests; 80 passed there); Aivela-only live coordinator/turn loop/production routing are not in Freefall (no `aivela` package); full parity review remains.
- New website claims for V3 features (intentionally withheld until real acceptance evidence exists; see `docs/v3/website-claims.md`).

## Round 2 update (2026-12-24)

- `freefall.audio.streaming` now includes `SherpaOnnxStreamingASR` (sherpa-onnx 2.0.4, Apache-2.0 bilingual zh-en Zipformer int8) and `feed_wav_replay`; recorded-audio replay evidence in `docs/v3/runs/v3-sherpa-replay-2026-12-24.json`.
- `freefall.audio.tts` adds local Windows SAPI synthesis (`SapiTts`) and cancellable `TtsPlaybackService`.
- `aivela.integration.live_coordinator.LiveTurnController` wires context resolution → coordinator → TTS with barge-in generation cancelling.
- `freefall.computer_use.context.ContextProjection.sync_registry()` projects DesktopRegistry state; `freefall.computer_use.drivers.browser.BrowserUrlPolicy` implements explicit authorized-domain policy with loopback default; `ComputerUseGateway.browser_open` asks the driver adapter validator first.
- Remaining gaps are unchanged in kind: real microphone/TTS hardware/AEC, real OpenCode/DeepSeek E2E, real Office COM and external-site browser tests, UI wiring, production parallel scheduler, untested real-device acceptance, and release/packaging of ASR/TTS/model assets.

## Round 3 update (2026-12-24)

- `freefall.computer_use.drivers.office`: COM STA worker + Excel/Word content adapters + capability probe; isolated real Office smoke passed (Excel formulas/value/save; Word paragraph replace/table/save) using hidden `DispatchEx` instances only. Not yet wired to Gateway/MCP/journal/UI.
- `freefall.events`: unified event envelope + bounded sequenced stream with snapshot/consume/seq-gap resync and attempt_id enforcement for action events; not yet wired into TaskControl watch/PresentationHub producers.
- All user Office apps are never attached to/closed by the adapters unless an isolated instance is explicitly created and owned by the caller.

## Round 4 update (Phase 0 — app coverage foundation)

- Added `freefall.computer_use.apps`: AppProfile/AdapterBinding invariants, AppAdapter protocol and plain data models, CapabilityProbe, AdapterRegistry (fallback selection, probe cache, invalidation).
- Generated read-only `docs/v3/app-profiles.json` and `docs/v3/app-coverage.json` via `scripts/acceptance/v3_app_probe.py`: 12 profiles (A3/B3/C5/D1) on this machine; grades A/B require verified adapter + evidence; C/D are planned/best-effort/blocked.
- Adapter wiring into Gateway/MCP/Journal/confirmation and visual fallback/UI remain Phase 1 work.

## Round 5 update (EventStream integration)

- Presentation action events carry optional `attempt_id` from Gateway records.
- TaskControlServer publishes control/task/entity events and mirrors presentation events into its `EventStream`; trusted clients can call `events_snapshot`/`events_since` for snapshot+delta/resync. Existing `watch` contract unchanged.
- UI client consumption of the new event ops, Office tool surface, visual fallback, real-site browser E2E and production ResourceScheduler remain next.

## Round 6 update (Office tool surface)

- Added `office_tools.py` (closed app/op/arg contract), Gateway `office_read`/`office_act`, ContextProjection `sync_office`, TaskControl office ops, MCP `desktop_office_read`/`desktop_office_act`, and updated model prompt.
- Office writes go through authorization/write gate/lease/journal/one-time save confirmation/dispatch fence/read-back verification; journal stores shapes/lengths only.
- Real isolated hidden Office smoke through the Gateway path passes (`docs/v3/runs/v3-office-gateway-2026-12-24.json`); Aivela regression 158 passed, Freefall shared suite 101 passed.
- Next: live model loop on a real Office document, visual fallback pipeline, real authorized-site browser E2E, V3 UI event consumption/settings.

## Round 7 update (authorized-domain browser)

- Browser policy now loads from explicit local user config (`AIVELA_BROWSER_POLICY_FILE` or `<data_dir>/browser-policy.json`) with loopback-only default and closed keys; gateway capabilities expose policy diagnostics.
- Navigation after click/key actions is rechecked; out-of-scope navigation drops the temporary browser session and returns a refusal. Real example.com smoke via Gateway passed (`docs/v3/runs/v3-browser-authorized-2026-12-24.json`).
- Aivela regression 160 passed; Freefall shared suite 103 passed.
- Next: authenticated real-site form flows, real download/upload guards, frame/tab revision binding; then visual fallback, ResourceScheduler production wiring, V3 UI.

## Round 8 update (visual fallback MVP)

- Added `freefall.computer_use.visual` (coords, authorized region capture, local RapidOCR + sensitive redaction, OCR regions/OmniParser status, Set-of-Marks, structured fusion, Win32 hit-test executor, session/TTL fallback) and Gateway `visual_locate`/`visual_act` behind a trusted default-off authorization flag.
- Visual clicks use the same authorization/write gate/lease/journal/dispatch fence; journal stores only visual metadata keys; OCR text and raw pixels never enter the model context, journal or repo.
- Real synthetic custom-drawn Tk Canvas smoke passed (`docs/v3/runs/v3-visual-fallback-2026-12-24.json`); coverage profile `custom-drawn-test` now C→C isolated-verified; Aivela regression 171 passed, Freefall shared suite 111 passed.
- Honest gap: icon-only/no-text controls need MIT OmniParser v3 + Florence-2 (not installed), plus visual typing/scroll, real third-party app test and visual authorization UI.

## Round 9 update (ResourceScheduler in Gateway)

- Gateway write actions derive resource leases from the actual target and acquire them before the machine input lease; conflicts return a clean `resource_busy` refusal without journal/dispatch.
- Default scheduling keeps prior global machine-lease behavior; opt-in `AIVELA_PARALLEL_SCHEDULING` limits the machine lease to physical-input actions (`parallel:input` still exclusive) for future independent tasks; production queue stays serialized.
- Fixed re-entrant lease release matching; Aivela regression 176 passed, Freefall shared suite 116 passed. V311/V312 remain partial (no two real simultaneous tasks or cross-process per-resource mutex yet).

## Round 10 update (desktop settings for V3 controls)

- Desktop Settings (Rust + WebView UI, EN/zh) now exposes visual fallback opt-in, managed-browser authorized domains and the experimental parallel scheduling switch; values are validated in Rust, passed to the brain via `AIVELA_VISUAL_FALLBACK` / `AIVELA_BROWSER_AUTHORIZED_DOMAINS` / `AIVELA_PARALLEL_SCHEDULING`, and trigger a brain restart when changed.
- Python browser policy consumes the env domain list with present-empty override semantics.
- Rust app tests 133 passed; release exe rebuilt; Python regression 176/116. Portable bundle rebuild and UI screenshot E2E remain pending.

## Round 11 update (parallel subagent round)

- Visual fallback gained `visual_type` (Unicode SendInput, OCR read-back, metadata-only journal) and optional MIT OmniParser v3 `icon_detect_v3` (verified external weights, lazy torch, generic icon labels, default-off env opt-in); real Tk Canvas typing smoke and synthetic OmniParser probe passed.
- Browser adapter now binds tokens to tab/document/frame revisions, supports same-origin iframes, refuses cross-origin frames/uploads, confines/denies downloads by policy, closes popups/new tabs; real local fixture smoke passed.
- Desktop settings UI screenshot E2E passed 11/11 required + 2/2 optional; two bugs found and fixed (atomic Rust validation; client-side domain validation with persistent inline error/aria-label); release rebuilt.
- Real DeepSeek `deepseek-flash` via OpenCode 1.19.6 completed a hidden synthetic Excel read→write→read-back task via restricted MCP/Gateway/Office tools (3 calls, verified + independent COM readback).
- Portable bundle rebuilt with `[browser,visual]` extras and updated notices; Aivela 189 / Freefall 129 / Rust 133 tests passed. Remaining: task queue parallel/cross-process resource mutex, icon-only end-to-end click/Florence-2 captions, V3 voice/event UI, release asset re-upload.

## Round 12 update (UI styles + voice/event UI + browser multi-tab + cross-process mutex + origin refactor)

- Switchable Google-Material / Apple-Glass styles (default strict Google Material 3: flat tonal surfaces, no background gradients or blur in Material; Apple Glass opt-in now rendered directly by vendored MIT Puppertino 2.0.0 desktop CSS — p-button/p-field/p-select/p-switch/p-sidebar/p-box/p-glass/p-menu/p-traffic-light + p-light/dark-mode — with ui/apple.css as thin integration glue only) and OmniParser v3 settings switch implemented in Rust/UI; screenshot E2E for settings/styles/voice-event UI passed; event stream polling/resync/sanitization in Rust control_bridge with unit tests; floating subtitle strip/status chips and manager transcript/activity dock added (UI fixtures + fake loopback TCP; real local ASR backend-to-UI remains open).
- Browser supports per-tab state, same-scope tab adoption, open/focus/close tab, cross-tab token rejection and opt-in subresource policy; real local multi-tab fixture and public practice-site demo login passed.
- Cross-process write-resource named mutexes added (opt-in env, real two-process tests); parallel task origin scaffolding added default-off but production queue stays serialized because OpenCode 1.19.6 shares one MCP child without session identity (probe evidence).
- Optional Florence-2 captioner integrated at detector level with verified external weights/CPU; icon-only real detector located synthetic icon but click delivery blocked by suppressed desktop input; Aivela 288 / Freefall 162 / Rust 138 tests passed; portable bundle + release notes rebuilt.

## Round 13 update (V3.1 Aivie Glass React UI, 2026-12-25)

- Presentation layer rebuilt in `clients/windows-app/ui-next/` (React 19 + TypeScript + Vite, shadcn/ui + Radix + Tailwind, Prompt Kit PromptInput with IME guard, Motion, Lucide, Zustand) and embedded as offline single-file HTML (`dist/{floating,quick,center}.html`) in the existing Rust host; `AIVELA_UI_ENGINE=legacy` keeps the V3.0 shell as fallback. Typed contracts/adapter project existing snapshots only; pending task commands acknowledge on real snapshot receipts and never replay on reconnect. Trusted confirmation card and native overlay remain separate/trusted; confirm card got solid `aivie` tokens; overlay palette/shapes unified. Legacy V3.0 HTML/CSS is retained only for rollback. Details/evidence: `docs/v3/V3.1_UI_REDESIGN_REPORT.md`, `docs/v3/V3.1_IPC_MAPPING.md`.

## Round 14 update (V3.2 local streaming push-to-talk, 2026-12-25)

- `stt` spec `sherpa[:<model dir>]` (`SHERPA_VENDOR`) added to `freefall.audio.stt`: `SherpaTranscription` runs the cached sherpa-onnx bilingual zh-en Zipformer model off the event loop, raises a user-facing `LocalSpeechError` if runtime/model is missing, and counts as local in `voice_stays_local`, `serve_notes`, `voice_check` and `egress.stt_is_local` (no key/network); `sherpa` added to the keyless vendor list so `serve_notes` never turns it off.
- `SherpaOnnxStreamingASR` shares one cached `OnlineRecognizer` per model/config (`_recognizer_for`) and adds chunk-incremental `feed()`/`finish()`/`transcribe_fresh()`; `SherpaPttTranscriber` mirrors the early-transcriber surface (`feed`/`take`/`cancel`/`stats`) with throttled `on_partial` callbacks.
- `Session`: with `stt=sherpa`, `feed_early` feeds each 20 ms chunk to `SherpaPttTranscriber`; changed text is emitted as `live.transcript {role:"user", text, final:false}` through one coalescing task (≥80 ms gap); on release exactly one `final:true` is emitted before task/stop/error, and one speaker's partial is superseded by its final. `drop_audio`/close advance the partial epoch so dropped/closed audio cannot emit stale partials; the recognizer warms in the background after `session.create`.
- Rust `UiState` (`record_transcript`) keeps one growing partial line per speaker at the snapshot tail and removes it when that speaker's final arrives (still capped at 40). V3.1 Voice page and legacy settings expose “Local streaming — sherpa-onnx”. `SubtitleStrip` now uses `w-max max-w-[440px]` so `resize_pill` widens the floating window for long captions instead of clamping at the idle width (66–102 px → full text).
- Evidence: `tests/test_ptt_streaming_sherpa.py` (11 tests incl. real-model Session path), Rust 142 passed/1 ignored, V3.1 preview 55/55, host 14/14, legacy settings 11/11+2/2, legacy voice/events 16/16; new `scripts/acceptance/v3_2_ptt_streaming_smoke.py` 12/12 (`docs/v3/runs/v3.2-ptt-streaming-2026-12-25/evidence.json`, 3 screenshots): real `serve --stt sherpa` brain process + 5.1 s recorded bilingual fixture over WebSocket → 9 partials + 1 final, replayed into real release app/WebView2 subtitles. Limits: recorded fixture audio, no physical mic/AEC/device selection; Stage B replays real wire events; Live voice and portable bundling of sherpa remain open. Full pytest still has 10 pre-existing/environment failures (8 MSI PowerShell-policy tests, stale `test_first_model` mock signature, existing `computer_use` `wait_for` lint).
- Brand mark refresh (2026-12-25): the A/sail mark is now shown bare (no rounded tile/circle frame) in V3.1 UI surfaces and icon assets, filled with a Google-inspired blue→violet→red→yellow gradient (`#4285F4→#5E8BF7→#9B72CB→#EA4335→#FBBC05`), tight viewBox (~80% fill). `scripts/build_brand_icons.py` regenerates transparent `assets/logo.svg`/favicons/PNGs/ICO and `icon-48.rgba`; legacy V3.0 shell keeps its CSS tiles. Preview 55/55, host 14/14, V3.2 PTT 12/12 refreshed; release exe `902b4ec4…` and the local portable bundle refreshed.
