# Aivela V3.1 — Aivie UI (`ui-next`)

The V3.1 presentation layer: a static React + TypeScript build that replaces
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

## Host integration

- Default engine is V3.1 (`AIVELA_UI_ENGINE` unset or `next`).
- Legacy V3.0 HTML/CSS/JS remains embedded as a fallback:
  `AIVELA_UI_ENGINE=legacy`. Legacy smokes set this explicitly.
- Compatibility bridge: `window.__ff.state(json)` (Control Center) and
  `window.__floating.state/mode/quick_closed/prefill` (floating/quick) are
  installed in `src/bridge/ipc.ts`; the Rust host keeps its existing callbacks.
- `resize_pill` reports coalesced content size + rounded region shapes through
  `ResizeObserver` (`src/components/floating/useFloatingSize.ts`).
- Typed contracts/adapters live in `src/bridge/`; Zustand holds the projected
  presentation state (`src/stores/presentation.ts`). Pending task commands only
  clear on a real snapshot receipt (revision/phase change, error notice or
  disconnect); they are never replayed after reconnect.
- Theme is system/light/dark (plus native material `auto|acrylic|mica|tint|solid`,
  reduced motion, language and other existing settings) via the existing
  `save_settings` IPC/partial patches. The old `ui_style` setting is not shown
  in the new UI; it remains stored for the legacy fallback.
- The trusted confirmation card stays a separate solid, high-readability
  window (`ui/confirm.html` with `data-ui-style="aivie"`).

## Boundaries / honest limitations

- The host snapshot does not expose an utterance id, RMS event stream beyond
  `mic_level`, audio-device selection or a real task queue API; the adapter uses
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
