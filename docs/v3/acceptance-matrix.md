# Aivela V3 — acceptance matrix (this round)

Date: 2026-12-24 · Environment: Windows 11 x64 · Python 3.12.16 · Aivela tree on `dev` after this round · no paid API calls, no real microphone, no real user desktop actions.

Status values: `pass`, `partial`, `fail`, `blocked`, `not_run`. "pass (component)" means deterministic unit/integration evidence only; it is not a real-device end-to-end pass.

| ID | Scenario | Status | Evidence (this round) | What is still missing |
|---|---|---|---|---|
| V301 | Recording replay → task | partial | `tests/test_v3_audio_streaming.py` (WAV-style PCM replay → final event) and `tests/aivela/test_v3_live_coordinator.py` (final → submit callback) | Real recording file, real ASR model, real OpenCode task + file read-back |
| V302 | Safe preparation before final | partial | `IncrementalPolicy` tests: partial never prepares/delegates; stable read-only allow/deny; correction/negation blocks prep | Timeline capture with real recorded audio + live read-only preparation in real app |
| V303 | Progress question while task runs | partial | Coordinator test: status query reads state/journal, never calls control, task stays running; production router routes "进度怎么样了？" | Real DeepSeek/OpenCode session continuing while a spoken/text question is answered |
| V304 | Natural-language correction | partial | `classify_intent` + coordinator + production router: `第二份资料不要使用`, correction phrase, explicit/ambiguous task target; revision bump; stale expected_revision refused; old attempt rejection covered by existing V2 tests | Real OpenCode steer + old attempt rejection with a live model/app |
| V305 | Barge-in / echo | partial | `PlaybackController` generation cancel rejects late audio; `EchoGuard` half-duplex drops chunks while speaking; full-duplex VAD start cancels old playback; device error test | Real audio device/AEC and captured playback echo |
| V306 | Stop race / dispatch fence | pass (component) | New `test_gateway_final_dispatch_fence_blocks_cancel_during_presentation_await` (frozen during presentation await → `refused`, no driver invoke, fence counters + journal terminal record); existing attempt/lease tests | Real injected latency against Cua driver + real Windows app |
| V307 | Excel contextual reference | partial | `ContextProjection` selection-beats-pointer, duplicate-name clarify, revision reobserve, stale invalidation tests | Real Excel COM read of selection/formula/values, integration of projection with live gateway/overlay, zero-screenshot check |
| V308 | Window move / occlusion | partial | Context invalidation on window destroy/document/navigation, hidden candidate exclusion, stale/reobserve tests; existing `PresentationHub`/EntityFollow V2 tests | Real window move/occlusion with overlay follow/hide |
| V309 | Word modification | not_run | Office COM probe only (Word ProgID present) | COM STA worker, paragraph read/write/save verification |
| V310 | Real browser authorized domains | not_run | Probe: Playwright 1.56.0 installed; existing V2 localhost managed-browser tests unaffected | Domain/tab authorization policy, navigation/download/upload gating, DOM revision binding, real test account |
| V311 | Independent tasks in parallel | not_run | `ResourceScheduler` overlap test proves two independent leases can be held concurrently in the module | Wiring scheduler into production + two OpenCode sessions + real background actions |
| V312 | Same-resource conflict | partial | `tests/test_v3_resources.py`: read sharing, write exclusion, canonical document paths, cancel waiter cleanup, timeout no leak, unknown resources serialized, fixed-order acquisition | Real app/file/Office/browser resources + gateway integration |
| V313 | Restart recovery | partial | Existing V2 journal/recovery tests; dispatch fence records refused terminal; existing unknown-not-replayed behavior unaffected | New V3 live/voice state recovery E2E |
| V314 | UI state & privacy | partial | Existing V2.2 UI snapshot (running+listening) unchanged; new voice lifecycle tests: explicit enable, mute stops ingress, close/drop old generation, device error event, no recording persisted | New V3 live transcript/voice UI wiring, real mic mute verification, reduced-motion/DPI UI pass |
| V315 | Clean-environment install | partial | Existing v0.1.0-dev-preview release bundle; model default remains unchanged in this round | Structured-mode default switch after safety regression; fresh Windows install E2E for V3 |
| V316 | Dual-repo consistency | partial | Freefall Windows dev @ a3ac02d syncs shared V3 modules (audio/streaming, context, resources, gateway/presentation fence), tests and probe; 60 tests passed in Freefall | Aivela-only live coordinator/production routing not present in Freefall; full scenario parity not yet reviewed |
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
