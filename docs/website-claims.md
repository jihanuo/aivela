# Website & README claims — Aivela V2.2

Scope: the Aivela public website (`/index.html`, `/zh/index.html`, `style.css`, `app.js`) and the English/Chinese READMEs (`README.md`, `README.zh-CN.md`). This file records every product claim used there, its evidence path and status, and the wording that is allowed or forbidden.

Status keys:

- **verified** — exercised on a real Windows device with the pinned runtime/model and a recorded result; the exact scope and limits are stated.
- **component** — implemented and covered by unit, fixture or controlled component tests, but not proven as a full real-device end-to-end flow.
- **concept** — an illustrative preview on the website, clearly labelled as such; it is not presented as a shipped capability.
- **deferred** — not implemented or not verified; mentioned only as a limit or future direction.

## 1. Brand and positioning

| # | Claim | Brand | Website / README location | Evidence | Status | Allowed wording | Not allowed |
|---|---|---|---|---|---|---|---|
| B1 | Aivela is an **advanced Computer Use Agent** for Windows; Aivela is the product, Aivie is the assistant inside it | Aivela | Hero eyebrow, title/meta, `README.md`, `README.zh-CN.md` | This file and `docs/v2/v2-test-report.md` for the structured computer-use surface; verified scope rows below | verified (positioning only) | “Aivela is an advanced Computer Use Agent for Windows”; “Aivie is the assistant inside Aivela”; “一个产品，一个助手” | “Aivie is a separate app”; “fully autonomous employee”; “works on every app” |
| B2 | Independent project; no OpenAI / Freefall / Skydive endorsement or affiliation | Aivela | Hero/footer disclaimer, final sections of both READMEs | This file; `docs/freefall-base.md`; `LICENSE` | verified (brand policy) | “Not affiliated with or endorsed by OpenAI or the Freefall project”; “built on Freefall for Windows” (source baseline) | Any implication of OpenAI/Freefall/Skydive official endorsement, partnership or authorization |
| B3 | Brand assets: Aivela sailboat A-mark and sea-glass palette are preserved | Aivela | `assets/logo.svg`, `assets/favicon.svg`, `assets/icon-*.png`, `style.css` tokens | Existing brand assets in repository (not replaced) | verified (existing assets) | “Aivela sailboat A-mark”; sea-glass palette | Skydive trademarks, page assets, screenshots or copied page text; any other brand mark |

## 2. Core capability claims

| # | Claim | Brand | Website / README location | Evidence | Status | Allowed wording | Not allowed |
|---|---|---|---|---|---|---|---|
| C1 | Aivie works with text, controls and page information exposed by supported apps; when structured information is sufficient it can understand and act without repeatedly taking screenshots | Aivela | Structured understanding section; hero stage; both READMEs | `docs/v2/v2-test-report.md`; `docs/v2/v2-acceptance-matrix.md` D02/D03 (structured `observe_window` with `include_screenshot=False`, 0 image blocks); `docs/v2/real-e2e-2026-12-23.json` (structured Notepad loop) | verified (structured Notepad path) + component (general structured surface) | “Aivie works with text, controls, and page information exposed by supported applications. When structured information is sufficient, it can understand and act without repeatedly taking screenshots.” | “All apps work without screenshots”; “never takes screenshots”; “zero screenshots”; “works on custom-drawn UIs” |
| C2 | Limitations: custom-drawn controls, image-only content and unsupported apps are outside this path; capabilities vary by app | Aivela | Structured notes, FAQ, both READMEs | `docs/v2/v2-test-report.md` (visual fallback unavailable; capabilities vary); `docs/v2/v2-acceptance-matrix.md` | verified (documented limit) | “Custom-drawn controls, image-only content and unsupported apps are outside this path”; “capabilities vary by app” | Presenting structured mode as universal |
| C3 | Screen collaboration: floating bar and overlay; annotations highlight controls in place; guidance, review and action are separate modes | Aivela | “Stay in your flow” section; flow visual; both READMEs | `docs/v2/ui-development-report.md`; `docs/v2/ui-acceptance-matrix.md`; `docs/v2/fixtures/presentation/annotation_*.json`; `docs/v2/screenshots/overlay-kinds-*.png` | component (overlay/annotation fixtures and headless screenshots); concept (real multi-app guidance) | “A floating bar and an overlay let you ask in the app you are already using”; “guidance, review and action are separate modes” | “Follows any moving window in any app”; “real-time coaching verified on all apps” |
| C4 | Entity-bound annotations follow the same control when a window moves; ambiguity/departure clears the annotation | Aivela | Software guidance case (labelled concept); re-check demo note; flow fine note | `docs/v2/r1-development-report.md` (RefreshCoordinator, annotation follow/remove); `docs/v2/ui-development-report.md`; `docs/v2/fixtures/presentation/annotation_*.json`; `tests/test_presentation_contract_v2.py` | component (fixture/unit tests); concept on website | “Entity-bound annotations and follow are component-tested with fixtures”; “re-binds to the same control” inside a labelled concept preview | Claiming real end-to-end multi-app follow verification |
| C5 | Re-check after change: target is bound to object identity, not a pixel position; ambiguous targets stop and ask | Aivela | “Change direction as you go” reorder demo; both READMEs | `docs/v2/v2-acceptance-matrix.md` D04 (move/refresh keeps entity, stale token refusal); `docs/v2/real-e2e-2026-12-23.json` | verified (component probe D04) + concept (website sample fixture) | “Target: 02 Plum… same record”; “Two items share a name and have no stable ID, so Aivie stopped and asked you to choose.” | “Works from a screenshot”; “guesses the target” |

## 3. Async, queue and dynamic modification

| # | Claim | Brand | Website / README location | Evidence | Status | Allowed wording | Not allowed |
|---|---|---|---|---|---|---|---|
| A1 | Tasks run one at a time in a bounded serialized FIFO queue; a second request waits for the first task's terminal state | Aivela | “Keep working while Aivie handles the task” section, queue visual, FAQ, both READMEs | `docs/v2/real-e2e-queue-2026-12-23.json` (two Notepad tasks, `serialized_ordered: true`); `tests/aivela/test_task_queue_v2.py`; `src/aivela/integration/production.py` bounded queue (max 4) | verified (two-task Notepad run) | “Tasks run one at a time in a bounded queue”; “Queued &middot; not started” | “Runs tasks in parallel”; “unlimited background agents” |
| A2 | Parallel resource-tag scheduling and parallel writes to apps are not supported yet | Aivela | Async fine note; proof strip note; FAQ; both READMEs | `docs/v2/r1-development-report.md` (“parallel resource-tagged background classes remain future work”); queue implementation serializes writes | deferred (explicit limit) | “Parallel resource-tag scheduling is not implemented yet”; “Aivie does not write to your apps in parallel” | Any parallel-write or parallel-scheduling claim |
| A3 | Mid-task change keeps verified work, updates unrun steps, raises revision; queued is not shown as applied | Aivela | “Change direction as you go” copy and reorder demo; change-while-working case (labelled concept); FAQ; both READMEs | `docs/v2/r1-development-report.md` (attempt freeze, revision bump, lease-inner revalidation); `tests/test_computer_use_r1_v2.py`; `docs/v2/real-e2e-queue-2026-12-23.json` (note: change unsaved, not claimed) | component (revision/fencing tests); concept (website walkthrough); deferred (real-app V209 flow) | “Change handling and revision fencing are component-tested; queued is never shown as applied”; “Mid-task plan changes are component-tested; the full real-app flow is a concept preview” | “Verified mid-task plan changes on real apps”; “seamless steering”; showing “applied” for a queued change |
| A4 | Progress shows verified steps, not invented percentages | Aivela | Async ticks; hero task pill; both READMEs | `docs/v2/real-e2e-save3-2026-12-23.json`, `docs/v2/real-e2e-queue-2026-12-23.json`, `docs/v2/real-e2e-2026-12-23.json` (result cards report verified values) | verified (result cards) + component (task pill verified_count) | “Progress uses verified steps, not invented percentages” | Fabricated progress percentages, timings or counts |

## 4. Control, confirmation and data

| # | Claim | Brand | Website / README location | Evidence | Status | Allowed wording | Not allowed |
|---|---|---|---|---|---|---|---|
| T1 | Scope: preview does not touch apps, in-app work uses one bound window, full control requires separate consent | Aivela | Control grid; FAQ; both READMEs | `docs/v2/real-e2e-2026-12-23.json` (scope chip “notepad”); `docs/v2/real-e2e-browser-2026-12-23.json` (Drive scope with explicit consent); `docs/v1.2-r1-report.md` scope sections | verified (listed runs) + component (scope policy tests) | “You choose the scope before a task starts”; “preview does not touch apps…” | “Sees everything on your screen by default” |
| T2 | Important steps wait for explicit, still-valid confirmation; decline/timeout runs nothing; confirmation is bound to the action | Aivela | Control grid; FAQ; both READMEs | `docs/v2/real-e2e-browser-2026-12-23.json` (Submit requested one-time confirmation; real card approve click answered True); `tests/test_computer_use_r1_v2.py`; `docs/v2/fixtures/presentation/needs_confirmation.json` | verified (managed browser Submit confirmation) + component | “Only an explicit, still-valid approval lets a guarded action through” | “Auto-approves safe actions”; “all actions confirmed” |
| T3 | Stop button and Esc ×2 stop a running task; already-committed actions may have taken effect | Aivela | Control grid; FAQ; hero; both READMEs | `docs/v2/real-e2e-stopbutton-2026-12-23.json`; `docs/v2/real-e2e-escape-2026-12-23.json` (task cleared ~0.25 s, no further journal actions) | verified | “Pause and stop live on the task bar, and Esc twice stops everything while the shortcut is available”; “Actions already sent may have taken effect” | “Always instant undo”; “cancels all effects” |
| T4 | Password-like controls are not read or acted on | Aivela | README safety section | `docs/v2/v2-acceptance-matrix.md` D08 (ES_PASSWORD fixture omitted/refused) | verified (probe) | “Password-like controls are not read or acted on” | Any claim of universal secret protection beyond listed scope |
| T5 | Cloud models may receive allowed text/screen content/audio; providers may bill; keys stay in Windows Credential Manager and go only to the local brain process | Aivela | Control grid; FAQ; both READMEs | Existing product implementation and `SECURITY.md`; `docs/v1.2-r1-report.md` data-boundary sections | verified (documented product behaviour) | “Cloud models may receive the text, screen content or audio you allow them to send… Keys live in Windows Credential Manager” | “Nothing leaves your computer”; “free cloud usage” |
| T6 | Model provider chips are supported choices, not endorsements | Aivela | Models strip + note; both READMEs | This file; provider selection in settings/runtime | verified (brand policy) | “Provider names only show supported choices; they are not endorsements or partnerships” | Any implication of partnership or endorsement by a provider |

## 5. Verified real-device scope (website proof strip and README table)

| # | Claim | Brand | Evidence | Status | Allowed wording | Not allowed |
|---|---|---|---|---|---|---|
| V1 | Structured Notepad replace + read-back | Aivela | `docs/v2/real-e2e-2026-12-23.json`; `docs/v2/real-e2e-save3-2026-12-23.json` | verified | “Structured Notepad replace, read-back” | Extending to Word/arbitrary editors |
| V2 | Structured Notepad replace + File > Save, exact file bytes, ×3 | Aivela | `docs/v2/real-e2e-save3-2026-12-23.json` (`save_file_verified: 3`, `all_ok: true`) | verified | “save ×3”, “three runs” | “Works with any save dialog” |
| V3 | Windows Calculator compute + display read-back (137+286=423) | Aivela | `docs/v2/real-e2e-calc-2026-12-23.json`; failed earlier attempt retained in `docs/v2/real-e2e-calc-attempt-2026-12-23.json` | verified (after frame-host duplicate fix) | “Calculator” | Generalizing to any UWP app |
| V4 | File Explorer creates a test folder | Aivela | `docs/v2/real-e2e-explorer-2026-12-23.json` | verified | “Explorer folder” | Generalizing to arbitrary file operations |
| V5 | Managed browser localhost form + one-time confirmation → Notepad report saved and verified | Aivela | `docs/v2/real-e2e-browser-2026-12-23.json` (`all_ok: true`) | verified (localhost only) | “Managed browser localhost → Notepad report” | “Any website”, “browser automation on real sites”, reading user cookies/history |
| V6 | Serialized two-task queue | Aivela | `docs/v2/real-e2e-queue-2026-12-23.json` | verified | “Serialized task queue” | “Parallel tasks” |
| V7 | Stop button and Esc ×2 during a real task | Aivela | `docs/v2/real-e2e-stopbutton-2026-12-23.json`; `docs/v2/real-e2e-escape-2026-12-23.json` | verified | “Stop & Esc ×2” | “Pause/resume verified” (not the same claim) |
| V8 | Structured observation is text-only (zero image payload) for Notepad | Aivela | `docs/v2/v2-acceptance-matrix.md` D02; `docs/v2/v2-test-report.md` text-only contract | verified (probe) | “Structured view · sample content… no screenshot input” | “Screenshot-free for every task” |

## 6. Website case walkthroughs

| # | Case | Brand | Website label | Evidence | Status | Allowed wording | Not allowed |
|---|---|---|---|---|---|---|---|
| K1 | Document to brief (4 frames) | Aivela | **Concept preview** — “The verified cross-app path today is a managed browser page → Notepad report. Turning several documents into a brief is not verified end-to-end.” | Concept label; narrow verified path V5; `docs/v2/real-e2e-browser-2026-12-23.json` | concept | “Concept preview”; illustrative frames with sample data | Claiming multi-document summarization or Word integration |
| K2 | Business table check (4 frames) | Aivela | **Structured fixture** — “Interactive concept on a structured table fixture. This is not an Excel capability.” | Fixture `docs/v2/fixtures/`; no Office E2E; `docs/v2/v2-acceptance-matrix.md` V208 blocked | concept (structured fixture) | “Structured fixture”; “not an Excel capability”; sample table with 2×190=380 vs 400 | Calling it Excel, real spreadsheet support, or an Office capability |
| K3 | Change while working (4 frames) | Aivela | **Concept preview** — “Change handling and revision fencing are component-tested; queued is never shown as applied.” | `docs/v2/r1-development-report.md`; tests; `tests/aivela/test_task_queue_v2.py`; V209 not run end-to-end | concept + component | “Queued — not applied yet”; “Applied and verified” only after applied | Showing a queued change as applied; claiming real E2E steering |
| K4 | Not interrupting work (4 frames) | Aivela | **Queue verified · visual concept** — “Serialized queue verified in a real Notepad run. Tasks run one at a time; parallel writes are not supported.” | `docs/v2/real-e2e-queue-2026-12-23.json`; `docs/v2/r1-development-report.md` | verified (queue) + concept (visual) + deferred (parallel) | “Queued — not started”; “one at a time”; “parallel writes are not supported” | “Runs alongside your apps in parallel”; “zero interruption guaranteed” |
| K5 | Software guidance with followed entity/annotation (4 frames) | Aivela | **Concept preview** — “Entity-bound annotations and follow are component-tested with fixtures; real multi-app guidance is not verified end-to-end.” | `docs/v2/ui-development-report.md`; `docs/v2/fixtures/presentation/annotation_*.json`; `docs/v2/screenshots/overlay-kinds-*.png` | component + concept | “Entity-bound annotations and follow are component-tested with fixtures”; “annotation re-binds to the same control” inside concept | Claiming real multi-app guidance/follow verified |

## 7. Explicitly deferred or not claimed

| Item | Status | Where stated | Note |
|---|---|---|---|
| Multi-monitor / mixed-DPI real-device flow | deferred | Proof strip note; READMEs | No real multi-monitor evidence |
| External screen reader (NVDA/Narrator) support | deferred | Proof strip note; READMEs | Desktop UI is tested with headless fixtures/keyboard checks only |
| MSI packaging, code signing, signed installer | deferred | Hero note, Get started, FAQ, READMEs | No download button; “Get started” points to source/build |
| Parallel resource-tag scheduling / parallel writes | deferred | Async fine note, FAQ, READMEs | Serialized queue only |
| Arbitrary websites / Office (Word, Excel, PowerPoint) | deferred | Proof strip note, FAQ, READMEs | Managed browser verified on localhost only; table case is a fixture |
| Real voice collaboration, full-duplex audio, real-microphone acceptance | deferred | READMEs | V1.2 push-to-talk path is separate legacy evidence in `docs/v1.2-r1-report.md` |
| Real-app mid-task change and recovery E2E | deferred | Change fine note, FAQ, READMEs | Component-level revision/fencing tests only |
| Performance comparisons (faster than others, zero latency, zero errors) | not claimed | Nowhere on the site | Forbidden wording; no benchmark comparison is presented |
| Skydive comparison / trademark / copied assets or text | not claimed | Nowhere on the site | Forbidden; Aivela uses its own brand, copy and assets |
| Fake installer/download buttons | not claimed | Hero, Get started, footer | Current version is source and development preview |

## 8. Freefall note

This claims register covers **Aivela only**. The Freefall for Windows repository is a separate brand with its own site and README; it must not inherit Aivela's verified labels or this file's statuses without re-running the specific real-device evidence in that repository. Aivela shares base code and upstream history with Freefall for Windows, but the shared lineage does not imply that Aivela and Freefall have identical capability states, nor that either project is officially endorsed by OpenAI, the other project, or Skydive. Freefall comparison/legacy pages under `docs/` are outside the scope of this change.

## 9. Website verification record (U10 / U11)

Checked 2026-12-23 with headless Microsoft Edge (system Edge executable) via Playwright 1.56.0 in `D:\aivela\.venv`, serving the repository over a local ephemeral HTTP port:

- 9 viewport/theme combinations passed: EN light 360/768/1440, EN dark 360/1440, ZH light 360/768/1440, ZH dark 360/1440.
- Results: 0 horizontal overflows and 0 elements extending past the viewport, 0 broken images, 0 missing in-page anchors, 0 hidden `.reveal` elements after scrolling, 0 console errors/warnings and 0 page errors.
- Interaction assertions passed for both languages: hero stage tabs, structured 3-step tabs + synced info panel + collapse/expand + replay, reorder demo re-sort and duplicate-name ambiguity note, case tabs + frame selection + play/pause, FAQ toggle, theme toggle and mobile navigation open/Escape close. Auto-cycling verified for the structured demo and case frames; with `prefers-reduced-motion: reduce`, auto-cycling controls are hidden, animations are disabled and all content stays visible.
- U11: every core claim above maps to an evidence path or an explicit concept/structured-fixture label; the website labels all five cases, the queue/parallel distinction, and the not-yet-verified list.
- Screenshots were written to a temporary directory outside the repository (`D:\tools\aivela-v22-site-shots`) and inspected visually; raw screenshots are not committed.
