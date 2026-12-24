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
| V310 | Real browser authorized domains | partial | `BrowserUrlPolicy` + explicit user config (`AIVELA_BROWSER_POLICY_FILE` / `<data_dir>/browser-policy.json`, loopback default, closed keys) + post-action navigation guard (out-of-scope navigation drops temp session); real public `https://example.com` via Gateway (`docs/v3/runs/v3-browser-authorized-2026-12-24.json`): authorized open verified, DOM link observe with stable revision, link click to iana.org refused + session dropped, reopen verified; existing localhost form-flow V2 tests pass | No authenticated test account / multi-step real form, no real download/upload E2E (policy unit tests only), no cross-origin frame/tab revision binding |
| V311 | Independent tasks in parallel | partial | `ResourceScheduler` overlap test; Gateway now derives/acquires resource leases around every write with default-off `parallel_scheduling` guard (opt-in mode lets distinct-window non-physical guards overlap, tested in `tests/test_v3_scheduler_wiring.py`); physical-input actions keep the global machine lease | Production task queue and single active-task binding are still serialized: no two simultaneous OpenCode sessions or real concurrent background tasks yet |
| V312 | Same-resource conflict | partial | `tests/test_v3_resources.py` + `tests/test_v3_scheduler_wiring.py`: read sharing, write exclusion, canonical document paths, cancel/timeout cleanup, fixed-order acquisition, re-entrant lease-id release; Gateway holds derived window/document/office/browser/physical leases during dispatch, returns `resource_busy` refusal without dispatch, and physical-input exclusivity is preserved under the opt-in parallel switch | Cross-process per-resource mutex not implemented (only machine input mutex); real two-app/two-Office-document/two-browser conflict E2E still pending |
| V313 | Restart recovery | partial | Existing V2 journal/recovery tests; dispatch fence records refused terminal; existing unknown-not-replayed behavior unaffected | New V3 live/voice state recovery E2E |
| V314 | UI state & privacy | partial | Existing V2.2 running+listening UI unchanged; voice lifecycle tests; `TtsPlaybackService` + `LiveTurnController` tests; `EventStream` envelope/snapshot/seq-gap tests; Settings Advanced pane now exposes visual fallback opt-in (privacy/redaction description), browser authorized domains and experimental parallel scheduling (EN/zh), validated in Rust and passed to the brain via env (Rust tests 133 passed, release rebuilt) | New V3 live transcript/voice UI in Rust/WebView, UI event-stream consumption, real mic mute capture check, UI screenshot E2E for the new settings, device/DPI UI checks |
| V315 | Clean-environment install | partial | Existing v0.1.0-dev-preview release bundle; model default remains unchanged in this round | Structured-mode default switch after safety regression; fresh Windows install E2E for V3 |
| V316 | Dual-repo consistency | partial | Freefall dev syncs shared round-1/2/3 modules, round-4 app coverage, round-5 event attempt identity, round-6 Office tool contract/Gateway/office adapter fix, round-7 browser policy config/navigation guard, round-8 visual fallback and round-9 ResourceScheduler/Gateway wiring, plus round-10 browser env domain-list config + tests; shared suite passes there (116 tests) | Aivela-only MCP policy/TaskControl/bootstrap wiring/journal allowlist/desktop Settings UI/Rust env wiring/live coordinator/turn loop/production routing not in Freefall; full parity review not done |
| V317 | Website claims consistency | pass (no new claims) | `docs/v3/website-claims.md`: no V3 marketing copy published; existing site/claims unchanged | Only add WP7 copy after real acceptance evidence |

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
| V318 | Visual fallback (custom-drawn) | partial (OCR text-bearing closed loop) | `freefall.computer_use.visual` (authorized region capture, local RapidOCR 1.4.4 PP-OCRv4 ONNX Apache-2.0, sensitive redaction, Set-of-Marks, structured fusion, Win32 hit-test click) + Gateway `visual_locate`/`visual_act` (default-off authorization, journal metadata keys, dispatch fence, OCR read-back); real synthetic borderless Tk Canvas window with zero UIA controls (`docs/v3/runs/v3-visual-fallback-2026-12-24.json`): OCR mark `Start Calc` (0.992) → click (611,428) → canvas text `Status: Done 42` → OCR read-back verified; journal 1/1 metadata only; 171 Aivela / 111 Freefall tests | Icon-only/no-text controls need MIT OmniParser v3 + Florence-2 (weights/adapter not installed); visual typing/scroll, local VLM grounding, real third-party custom app and visual authorization UI/settings not done |
