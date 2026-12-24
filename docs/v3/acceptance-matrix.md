# Aivela V3 — acceptance matrix (this round)

Date: 2026-12-24 · Environment: Windows 11 x64 · Python 3.12.16 · Aivela tree on `dev` after this round · no paid API calls, no real microphone, no real user desktop actions.

Status values: `pass`, `partial`, `fail`, `blocked`, `not_run`. "pass (component)" means deterministic unit/integration evidence only; it is not a real-device end-to-end pass.

| ID | Scenario | Status | Evidence (this round) | What is still missing |
|---|---|---|---|---|
| V301 | Recording replay → task | partial | Real public fixture WAV replay through `EnergyVAD` + `SherpaOnnxStreamingASR` (2.0.4, Apache-2.0 bilingual zh-en int8) + `StreamingVoicePipeline`: partial/stable/final events and transcripts (`docs/v3/runs/v3-sherpa-replay-2026-12-24.json`); final → coordinator submit callback unit test | Real OpenCode/DeepSeek task from a recorded request + real file read-back; real microphone capture not run |
| V302 | Safe preparation before final | partial | `IncrementalPolicy` tests (partial never prepares/delegates, stable read-only allow/deny, correction/negation blocks prep); replay shows real partial/stable events before final | Timeline with live read-only preparation in a real app; no side-effect before final with real desktop evidence |
| V303 | Progress question while task runs | partial | Coordinator test: status query reads state/journal, never calls control, task stays running; production router routes "进度怎么样了？" | Real DeepSeek/OpenCode session continuing while a spoken/text question is answered |
| V304 | Natural-language correction | partial | `classify_intent` + coordinator + production router: `第二份资料不要使用`, correction phrase, explicit/ambiguous task target; revision bump; stale expected_revision refused; old attempt rejection covered by existing V2 tests | Real OpenCode steer + old attempt rejection with a live model/app |
| V305 | Barge-in / echo | partial | PlaybackController generation cancel + EchoGuard half-duplex/full-duplex tests; local Windows SAPI synthesis smoke (22 kHz PCM, 0.09s for 4.82s phrase, temp WAV deleted) + `TtsPlaybackService` cancellation tests + `LiveTurnController.barge_in` test | Real speaker playback/AEC and captured-echo hardware test; no audio device playback in this round |
| V306 | Stop race / dispatch fence | pass (component) | New `test_gateway_final_dispatch_fence_blocks_cancel_during_presentation_await` (frozen during presentation await → `refused`, no driver invoke, fence counters + journal terminal record); existing attempt/lease tests | Real injected latency against Cua driver + real Windows app |
| V307 | Excel contextual reference | partial | `ContextProjection` selection>hover/duplicate clarify/revision/stale + `sync_registry` tests; real isolated Excel COM smoke (`docs/v3/runs/v3-office-com-2026-12-24.json`) and Gateway smoke (`docs/v3/runs/v3-office-gateway-2026-12-24.json`): read B5 formula `=SUM(B2:B3)` → 27000, "这个公式" resolved to `office:excel:selection`, write formula `=SUM(B2:B4)` → 45000, save_as xlsx (9250 bytes), stale revision refused | Still missing live Excel selection watcher → ContextProjection → LiveTurnController explanation/annotation, zero-image model loop and real user-workbook test |
| V308 | Window move / occlusion | partial | Context invalidation on window destroy/document/navigation, hidden candidate exclusion, stale/reobserve tests; registry sync drops closed/stale windows; existing overlay follow tests | Real window move/occlusion with overlay follow/hide in a real app |
| V309 | Word modification | pass (isolated real COM smoke via Gateway; synthetic doc) | Isolated hidden Word instance through `desktop_office_act` Gateway path (`docs/v3/runs/v3-office-gateway-2026-12-24.json`): replace paragraph 2 → readback `New verified summary` (verified true), insert 2×2 table, save_as docx (10485 bytes) with one-time confirmation, journal 3/3 without raw text; adapter-level smoke remains in `v3-office-com-2026-12-24.json`; revision/read-only/fence/decline tests in `test_v3_office_gateway.py` | Not run on a user-open document or driven by the live model/OpenCode loop yet |
| V310 | Real browser authorized domains | partial | `BrowserUrlPolicy` + user config/env allowlist, tab/document/frame-bound tokens, same-origin iframe support, cross-origin refusal, upload refusal, download policy/temp profile, multi-tab same-scope adoption (`open_new_tab`/`focus_tab`/`close_tab`), opt-in subresource blocking; real local fixture + `https://example.com` + public `https://practicetestautomation.com/practice-test-login/` demo login (exact-host, password redacted, logged-in URL/title/DOM verified, second tab adopted, cross-tab tokens stale, unauthorized popup closed); `docs/v3/runs/v3-browser-multitab-2026-12-24.json`; 15 browser tests | No personal external account; unauthorized popup classified on page event (may issue brief request before closure); cross-origin frames refused; uploads always refused |
| V311 | Independent tasks in parallel | partial (origin refactor done; production blocked) | `make_task_origin` scoped origins + ActiveWriteBindings/TaskController/TaskControl opt-in + production `AIVELA_PARALLEL_TASKS` default-off prerequisite-gated capacity 2; 12 new fake tests; real OpenCode 1.19.6 probe shows one shared MCP child and tools/call without session id (`v3-parallel-tasks-2026-12-24-probe.json`) | Production remains serialized: per-task MCP origin delivery requires OpenCode server/runtime changes (or separate servers) + selflock single-writer follow-up |
| V312 | Same-resource conflict | partial (in-process + real cross-process write mutex) | ResourceScheduler + Gateway derived resource leases; new `NamedResourceMutex` `Local\AivelaRes_<sha256>` for WRITE keys sorted order with reentrancy refcount/timeout cleanup; Gateway `cross_process_resources` opt-in via `AIVELA_CROSS_PROCESS_RESOURCES`; real two-process scheduler + Gateway conflict evidence 0.36s/0.312s timeout, disjoint key concurrent, post-release success (`v3-cross-process-resources-2026-12-24.json`); 41 tests | Reads not cross-process coordinated; per-session Local namespace only; non-Windows skips OS layer; real two-app/Office conflict E2E pending |
| V313 | Restart recovery | partial | Existing V2 journal/recovery tests; dispatch fence records refused terminal; existing unknown-not-replayed behavior unaffected | New V3 live/voice state recovery E2E |
| V314 | UI state & privacy | partial | Switchable Apple Glass / Google Material styles (Settings selector, EN/zh, light/dark, floating/confirm/onboarding; screenshots `v3-ui-styles-2026-12-24/`, smoke 18/18 required), Settings screenshot E2E 11/11+2/2, V3 voice/subtitle/event UI: Rust EventStream polling/resync/fail-closed/sanitize/bounded 60 (7 control_bridge tests), floating subtitle strip + Running·Listening/Interrupted chips, manager transcript/activity dock, UI smoke 16/16 (`v3-voice-events-ui-2026-12-24/`), Rust 138 tests | Real microphone/AEC and local sherpa continuous ASR backend-to-UI wiring not done; EventStream live polling tested with fake loopback TCP; UI verified with fixtures; confirmation-card style screenshot optional check skipped (hidden until real confirm event) |
| V315 | Clean-environment install | partial | Portable bundle rebuilt locally with `[browser,visual]` extras and final UI/V3 code; release notes updated for rebuilt dev-preview asset; unsigned | Fresh Windows install E2E not run; signed MSI/auto-update/macOS/Linux reserved; GitHub release asset replacement recorded separately after commit |
| V316 | Dual-repo consistency | partial | Freefall dev syncs shared modules/tests through round 12: visual fallback + OmniParser icon detector + optional Florence captioner, browser multi-tab/subresource policy, ResourceScheduler + cross-process mutex + Gateway, scripts/evidence; shared suite **162 passed** | Aivela-only desktop UI (styles/voice/event UI), Rust settings/env wiring, MCP/TaskControl/journal/task queue origin refactor/selflock, production routing, packaging extras not in Freefall |
| V317 | Website claims consistency | pass (no new claims) | `docs/v3/website-claims.md`: no V3 marketing copy published; existing site/claims unchanged | Only add WP7 copy after real acceptance evidence |
| V319 | Real model → restricted Office tools | pass (single minimal hidden synthetic task) | `docs/v3/runs/v3-real-model-2026-12-24.json`: DeepSeek `deepseek-flash` via OpenCode 1.19.6 → restricted MCP → TaskControl → Gateway → Office adapter: read B2 100 → write 4242 (`verified`, source `office_com`, rev 1) → read B2 4242; independent COM read-back matched; 3 tool calls, task 7.085s, cost 0.00119501; key never logged/stored; no processes left | One minimal synthetic hidden workbook (no save); this machine uses WPS Office COM surface reporting Excel 12.0; not the full V3 model/voice matrix |
| V320 | Settings UI screenshot E2E | pass (isolated APPDATA/CDP) | `docs/v3/runs/v3-settings-ui-2026-12-24/` evidence + 4 EN/zh screenshots: 11/11 required + 2/2 optional checks; defaults, toggles/domain normalization persistence, zh labels, invalid-domain rejection with previous settings kept and visible inline error, atomic save, clean quit; first run found 2 bugs, both fixed and rerun clean (bugs_found 0) | Browser child env wiring asserted by Rust tests, not observed live in this UI run (dead brain URL used to avoid paid calls) |

## Negative cases covered by deterministic tests

- ASR partial reversal / repeated partial: stable resets on text change; partial never delegates.
- Negated commands: `don't stop`, `不要停止` → answer, no cancel; `不要删除这个文件` on an active task → revise constraint, no delete action.
- Correction phrase: `先打开设置……不对，换一个` → revise (not submit), policy refuses side effects.
- Repeated final: pipeline emits `final` once per utterance; bus never drops final/ended.
- Old response arrives late: superseded by response generation.
- Task modification vs dispatch race: final dispatch fence blocks driver invoke; stale revision refused.
- Multi-task ambiguous reference: clarifies with candidates, no mutation.
- Invalid model schema / unknown task / untrusted session: refused, no mutation.
- Hidden/expired/invalidated/revision-changed context entity: clarify/stale/reobserve, never resolved.
- Cancel while waiting for resource: waiter removed, no lock leak; timeout reserves nothing.

## Evidence commands

```bash
PYTHONPATH=src python -m pytest \
  tests/test_version.py tests/test_v3_audio_streaming.py \
  tests/aivela/test_v3_live_coordinator.py tests/test_v3_context_fence.py \
  tests/test_v3_resources.py tests/aivela/test_task_queue_v2.py \
  tests/aivela/test_r1_runtime_v2.py tests/test_computer_use_r1_v2.py \
  tests/test_presentation_contract_v2.py tests/test_computer_use_v2.py -q
# 92 passed (2026-12-24)
python scripts/acceptance/v3_capability_probe.py
```

## Phase 0 app coverage baseline (2026-12-24)

Read-only probe output: `docs/v3/app-coverage.json` / `docs/v3/app-profiles.json` (12 profiles: A3/B3/C6/D0; no user windows, screenshots or documents inspected). Office evidence includes the round-6 Gateway smoke (`docs/v3/runs/v3-office-gateway-2026-12-24.json`); custom-drawn test evidence is the round-8 visual smoke (`docs/v3/runs/v3-visual-fallback-2026-12-24.json`).

| Profile | Grade → Target | Status | Usable adapters | Evidence / limits |
|---|---|---|---|---|
| notepad | A → A | verified | cua-uia | V2 real E2E replace/save×3/read-back |
| calculator | A → A | verified | cua-uia | V2 real E2E 137+286=423 (UWP dedupe) |
| explorer | A → A | verified | cua-uia | V2 real E2E folder create |
| managed-browser | B → B | verified | browser-playwright | localhost form flow + authorized example.com read/navigation guard via Gateway; temp profile; no login/download/upload yet |
| excel | B → B | isolated-verified | office-excel | wired through Gateway/MCP + journal/confirmation; real isolated Gateway smoke (formula/deictic/save/stale); no user-open doc yet |
| word | B → B | isolated-verified | office-word | wired through Gateway/MCP + journal/confirmation; real isolated Gateway smoke (paragraph/table/save); no user-open doc yet |
| edge-chrome-real | C → B | planned | — (browser-cdp planned) | no real external-site E2E |
| vscode | C → B | planned | — | electron-cdp/cua-uia/visual planned |
| windows-settings | C → B | planned | — | not verified |
| vlc / paint | C → C | planned | — | not verified; canvas needs visual fallback |
| custom-drawn-test | C → C | isolated-verified | visual-ocr | real synthetic Tk Canvas (zero UIA): RapidOCR mark → Gateway click → OCR read-back verified; icon-only/no-text controls need OmniParser v3 (not installed); default off / explicit authorization |

Invariant enforced by `AppProfile`: A/B must have at least one available+verified adapter and evidence; planned/disabled adapters cannot be marked verified; target grade cannot be worse than current grade.
| V318 | Visual fallback (custom-drawn) | partial | `freefall.computer_use.visual` text fallback (RapidOCR, Set-of-Marks, Win32 click/Unicode typing, OCR readback, metadata-only journal), optional MIT OmniParser v3 `icon_detect_v3` (external verified weights, env + UI switch) and optional MIT Florence-2 `icon_caption` captioner (external ~1.09GB weights, CPU, py deps in Aivela venv only, redacted captions); real smokes: OCR click/typing verified; icon-only synthetic target detected (icon mark m2 conf 0.349, center 1.1px) but click delivery blocked by suppressed desktop input (`v3-visual-icon-2026-12-24.json` blocked); Florence real synthetic captions/redaction pass (`v3-florence-captioner-2026-12-24.json`); 43 visual tests | Icon-only end-to-end click on normal-input desktop/third-party app not verified; Florence toy-shape mislabels possible; no third-party custom app benchmark; weights/torch/transformers not bundled |
| V321 | Switchable UI styles (Apple Glass / Google Material) | pass (UI screenshot E2E) | 18/18 required checks, 19 CDP screenshots EN/zh light/dark, settings snapshots, restart persistence, invalid style rejected atomically, floating/onboarding both styles (`v3-ui-styles-2026-12-24/evidence.json`); research references with licenses recorded | Optional confirmation-card screenshot skipped (hidden WebView only appears on real confirmation event); pixel baselines not regenerated |
| V322 | V3 voice/subtitle/EventStream UI | partial | Rust EventStream polling/resync/sanitization with 7 tests; floating subtitle strip + Running·Listening/Interrupted chips; manager transcript/activity dock; UI smoke 16/16 with 9 screenshots (`v3-voice-events-ui-2026-12-24/`) | No real microphone/audio or local sherpa continuous ASR backend-to-UI wiring; live polling tested with fake loopback TCP and UI with synthetic fixtures |
| V323 | Cross-process per-resource mutex | pass (component + real two-process) | Named Windows mutex for WRITE resources, sorted acquisition, reentrancy refcount, timeout/cancel cleanup; real subprocess scheduler and Gateway conflict evidence (`v3-cross-process-resources-2026-12-24.json`); 41 tests | Per-session namespace; reads in-process only; non-Windows skips OS layer |