# Aivela V3.4 — Aivie UI (`ui-next`)

The V3.4 presentation layer uses a static React + TypeScript build that replaces
the layered legacy CSS themes with one unified **Aivie Glass** design system.
The Rust host (`clients/windows-app/src/`) remains the source of truth for
state, windows, focus, DPI and IPC.

## Entries

`scripts/build-entries.mjs` builds four self-contained single-file HTML
documents into `dist/` (inlined JS + CSS; no CDN, remote fonts, dev server or
Node needed at runtime):

| Entry | Host window | Content |
|---|---|---|
| `floating.html` | `Aivela Floating` (non-focusable) | Idle Anchor, Task Capsule + details, result/error cards, Live Voice capsule, subtitles |
| `quick.html` | `Aivela Floating Quick` (focusable) | Command Bar with Prompt Kit input, secondary scope/mode menu, PTT/Live/send |
| `center.html` | `Aivela` main window | Control Center (Home, Tasks, History, Voice, Appearance, Privacy, Models, Advanced) + onboarding |
| `preview.html` | browser only | Deterministic fixtures + mock bridge preview for every state/theme/background/DPI |

The Rust host embeds `dist/{floating,quick,center}.html` at compile time
(`src/floating.rs`, `src/main.rs`). `dist/` is committed so a normal Cargo build
does not need Node; rebuild it after UI changes.

## Build & test

Requires Node.js 22.x (built with v22.24.0; Node is a build-time tool only and
is not bundled in the app). `package-lock.json` pins exact dependency versions.

```bash
cd clients/windows-app/ui-next
npm ci
npm run typecheck
npm test                 # Vitest + Testing Library (adapter/store/component tests)
npm run build            # writes dist/{floating,quick,center,preview}.html
# preview smoke (headless Edge via Playwright in D:\aivela\.venv):
D:\aivela\.venv\Scripts\python.exe ..\..\..\scripts\acceptance\v3_1_ui_preview_smoke.py
```

`npm run dev` serves the multi-page entries for local iteration (`preview.html`
for the preview). `dist/preview.html` also opens directly via `file://`.

## V3.4 voice, takeover and practice

The native host owns recording, authorization and task bindings. The frontend
requires `bound_ptt_v1`, `write_hold_v1`, `command_receipts_v1` and a live
session generation before offering active-task PTT. Quick and Tasks send
`voice_context` with the surface and a draft flag. The draft text remains in
its editor. Pressing the microphone or holding Space sends `ptt_start` with
the intended action. Only release sends `ptt_stop`. Loss of pointer capture,
focus, ownership or an Escape press cancels an outstanding local hold.

The three windows display host-reported `voice.phase`, `voice.hold` and
pause reasons. A pending hold never implies that the next write is blocked.
A partial transcript cannot issue a command. Only the command bar edits a
host-provided draft via explicit append, replace or discard actions. It
dismisses the given utterance ID without submitting merged text. A mismatched
task, revision or intent prevents merging.

Voice settings list host devices and support a five-second local level test
through `voice_test`. The test can be cancelled and never submits a request.
A short locally generated test tone checks playback. Device availability
and capture levels are reported independently. The UI does not request its
own WebView media stream. Stop speaking is separate from stopping the task.

Onboarding and Home share an in-memory monthly report. Selecting the range,
changing the filter, editing C7 and manually resuming recomputes C18. No
credentials, real microphone, filesystem or production history are used.
The sample transcript is predefined. Closing or resetting the practice
clears its data.

Current limitations include missing per-app exclusion policies, optional
document and selection labels and structured save status. The UI only shows
these when supported. Continuous voice steering requires `live_steer_v1`.
An offline test cannot validate physical devices or native focus handling.

## V3.3 command routing and recovery

| User action | Bound data | Acknowledgement |
|---|---|---|
| Adjust an active task | Original task ID and revision, session generation, private app scope, execution mode | Matching `revise` receipt with outcome `applied` **and** matching active revision |
| Queue a separate task | Session generation, private app scope, execution mode, fresh command ID. No active task ID | `queued`, `blocked` or `started` |
| Check progress | Current read-only snapshot | No command sent and no draft consumed |
| Stop or pause | Current task ID and revision | Explicit command receipt when supported. Stop remains available during revision |
| Remove from queue | Queue ID from current snapshot | Queue changes only when reported by the host |
| Open a receipt | Exact task ID from the result card | History selects the requested receipt or displays a missing-record notice |

The shared `useBoundDraft` hook freezes the input context on first edit. Changing
the task, revision, target label or execution mode prevents silent retargeting.
Changing account generation or private app clears the draft. During initial
startup only, an unsent new-task draft can move from generation 0 to the first
live generation. Enter during IME composition never dispatches. Pending writes
lock the text and show a waiting hint after 2 seconds and uncertainty after 10
seconds. No timer resends a command. Rejections preserve editable text.

The host advertises `explicit_enqueue_v1`, `queue_control_v1` and
`command_receipts_v1`. A legacy host can receive an idle `submit`. The client
does not silently convert a bound revision, replay or independent queued task
into a legacy submission during execution. Voice steering is disabled while a
task is active. Queue entries and receipts come from host snapshots, with no
persistent browser-side copy. Saved receipt fields take precedence even when
empty or redacted. Only fully verified, non-redacted history entries can
prefill a new request. Prefill alone never sends it.

### Acceptance from the repository root

Use a Python environment with Playwright and a local Edge installation. The
following tests open offline pages using synthetic snapshots. They never
start the production executor. Choose a new output directory for every run.

```powershell
$out = Join-Path $env:TEMP ("aivela-v33-" + [guid]::NewGuid().ToString("N"))
$env:AIVELA_UI_SMOKE_DIR = $out
python scripts/acceptance/v3_1_ui_preview_smoke.py
python scripts/acceptance/v3_3_command_routing.py --out (Join-Path $out "routing")
python clients/windows-app/ui-next/scripts/v34_voice_smoke.py --out (Join-Path $out "voice")
python clients/windows-app/ui-next/scripts/v34_latency.py --out (Join-Path $out "latency")
```

The latency test measures synthetic DOM events and a simulated recording
snapshot to the first animation frame showing feedback. It excludes native
input, physical capture and runtime dispatch.

For native testing, copy the built release executable into an isolated test
directory and set `AIVELA_APP` to the copy. Run
`python scripts/acceptance/v3_3_window_smoke.py --app $env:AIVELA_APP --out (Join-Path $out "windows")`
to check Win32 launch, visibility, responsiveness and overlay flags in three
launch configurations. This check cannot prove WebView interactions or focus
across applications. `scripts/acceptance/v3_1_ui_host_smoke.py` requires a
reachable WebView2 loopback debugging endpoint for its separate DOM checks.

## Host integration

- Default engine is V3.4 (`AIVELA_UI_ENGINE` unset or `next`).
- Legacy V3.0 HTML/CSS/JS remains embedded as a fallback:
  `AIVELA_UI_ENGINE=legacy`. Legacy smokes set this explicitly.
- Compatibility bridge: `window.__ff.state(json)` (Control Center) and
  `window.__floating.state/mode/quick_closed/prefill/revise` (floating/quick) are
  installed in `src/bridge/ipc.ts`; the Rust host keeps its existing callbacks.
- `resize_pill` reports coalesced content size + rounded region shapes through
  `ResizeObserver` (`src/components/floating/useFloatingSize.ts`).
- Typed contracts/adapters live in `src/bridge/`; Zustand holds the projected
  presentation state (`src/stores/presentation.ts`). Older session generations
  and out-of-order snapshots within the same generation are ignored.
  Command receipts are correlated by ID and never replayed after reconnect.
- Theme is system/light/dark (plus native material `auto|acrylic|mica|tint|solid`,
  reduced motion, language and other existing settings) via the existing
  `save_settings` IPC/partial patches. The old `ui_style` setting is not shown
  in the new UI; it remains stored for the legacy fallback.
- The trusted confirmation card stays a separate solid, high-readability
  window (`ui/confirm.html` with `data-ui-style="aivie"`).

## Boundaries / honest limitations

- The host snapshot does not expose an utterance id, RMS event stream beyond
  `mic_level` or audio-device selection on older versions; the adapter uses
  only the fields the host sends and shows a static indicator when no level is
  available or `mic_level` is 0.
- Local streaming push-to-talk (`stt=sherpa`) is wired through the real brain
  and host: `live.transcript` partial/final events drive `SubtitleStrip`, and
  `SubtitleStrip` uses `w-max` so `resize_pill` widens the floating window for
  long captions. Verified with recorded fixture audio in
  `docs/v3/runs/v3.2-ptt-streaming-2026-12-25/`; physical microphone/AEC,
  device selection and continuous Live streaming remain unverified.
- No model, OpenCode, microphone or paid API is called by the preview or UI
  tests. Real-host smoke uses a dead loopback brain URL to exercise windows/IPC
  without starting the brain; the V3.2 streaming smoke uses an isolated
  loopback brain and recorded fixture audio.
- Native Acrylic/Mica, click-through, focus, DPI and trusted-confirm safety
  remain covered by the Rust/Python tests, not browser screenshots.
- Motion is used only for card presence and the scope menu (layout/opacity);
  reduced motion collapses durations to 0.

See `PROVENANCE.md` for third-party sources/licenses and
`docs/v3/V3.1_UI_REDESIGN_REPORT.md` for the delivery report.
