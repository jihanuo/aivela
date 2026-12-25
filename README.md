<p align="center"><img src="assets/icon-128.png" width="88" height="88" alt="Aivela icon"></p>

# Aivela

**Your computer, working with you.** Aivela is an advanced Computer Use Agent for Windows, open source under MIT. **Aivie** is the assistant inside Aivela: it understands your workspace, reads content, and takes action across supported apps.

🌐 **Website:** <https://jihanuo.github.io/aivela/> · [简体中文](https://jihanuo.github.io/aivela/zh/) · [Product film](https://jihanuo.github.io/aivela/#film) · [中文 README](README.zh-CN.md) · [Website claims &amp; evidence](docs/website-claims.md)

📦 **Developer preview (v0.2.0, Windows x64, unsigned):** <https://github.com/jihanuo/aivela/releases/tag/v0.2.0-dev-preview> · [Release notes](docs/release-notes/v0.2.0-dev-preview.md) · [Release process and reserved channels](docs/RELEASE.md)

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-177a72" alt="MIT License">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-1e7f94" alt="Windows">
  <img src="https://img.shields.io/badge/status-source%20%26%20development%20preview-2c6eb8" alt="Source and development preview">
</p>

## Aivela and Aivie

**Aivela** is the product and the open-source project: the Windows app, repository and build. **Aivie** is the assistant inside it, the entry point you talk to and hand tasks to. One product, one assistant.

Aivie is built around four ideas:

- **Structured understanding first.** Aivie works with text, controls, and page information exposed by supported applications. When structured information is sufficient, it can understand and act without repeatedly taking screenshots. It does not claim that every app or task works without screenshots: custom-drawn controls, image-only content and unsupported apps are outside this path.
- **Stay in your flow.** A floating bar and an overlay let you ask in the app you are already using, have controls highlighted in place, and keep guidance, review and action as separate modes.
- **Async work with an honest queue.** You can hand over a task and keep working. Tasks run one at a time in a bounded serialized queue; progress shows verified steps, and queued work is never presented as applied.
- **Change direction and stay in control.** You choose the scope, confirm important steps, and can stop at any time. A new instruction raises the task revision and keeps already-verified work; a queued change is shown as queued, not applied.

Aivela is an independent project. It is not affiliated with, endorsed by, or released by OpenAI or the Freefall project, and it does not imply any such relationship.

## Status

Aivela's current release is the **v0.2.0 developer preview** (`v0.2.0-dev-preview`): an unsigned Windows 10/11 x64 portable ZIP with a per-user `Install.cmd` (no admin), bundled brain and agent engine. It ships the rebuilt **Aivie Glass interface** (React/TypeScript presentation layer), optional **local streaming push-to-talk** (`stt=sherpa`, on-device bilingual sherpa-onnx model, partial/final captions; runtime/model not bundled), the new bare gradient Aivie mark, and the V3 runtime foundation (Office COM adapters, managed-browser multi-tab policy, local OCR visual fallback, EventStream activity view, cross-process write locks). The first preview was `v0.1.0-dev-preview`; there is still no signed installer or MSI, and macOS/Linux builds are reserved for later releases (`docs/RELEASE.md`). Nothing is called shipped unless a build, a test or a real-device run proves it. Structured computer use remains **opt-in** (`FREEFALL_COMPUTER_USE=structured`).

### Verified on real Windows devices (v0.1–v0.2, 2026-12-23 → 2026-12-25)

These are real-device, real-model runs on Windows 11 (OpenCode 1.19.6 + DeepSeek + Cua Driver 0.82.1 structured; managed browser via Playwright 1.56.0 and system Edge, temporary profile, loopback only).

| Scope | Result | Evidence |
|---|---|---|
| Structured Notepad replace + read-back | Verified | [docs/v2/real-e2e-2026-12-23.json](docs/v2/real-e2e-2026-12-23.json) |
| Structured Notepad replace + File &gt; Save, exact file bytes, repeated &times;3 | Verified (3/3) | [docs/v2/real-e2e-save3-2026-12-23.json](docs/v2/real-e2e-save3-2026-12-23.json) |
| Windows Calculator button clicks + display read-back (137 + 286 = 423) | Verified | [docs/v2/real-e2e-calc-2026-12-23.json](docs/v2/real-e2e-calc-2026-12-23.json) |
| File Explorer creates a test folder | Verified | [docs/v2/real-e2e-explorer-2026-12-23.json](docs/v2/real-e2e-explorer-2026-12-23.json) |
| Managed browser: localhost fixture form, one-time confirmation, then Notepad report saved and exact file verified | Verified (localhost only) | [docs/v2/real-e2e-browser-2026-12-23.json](docs/v2/real-e2e-browser-2026-12-23.json) |
| Two-task serialized queue: second task starts only after the first reaches a terminal state | Verified | [docs/v2/real-e2e-queue-2026-12-23.json](docs/v2/real-e2e-queue-2026-12-23.json) |
| Floating task-pill Stop button and Esc &times;2 during a real task | Verified | [docs/v2/real-e2e-stopbutton-2026-12-23.json](docs/v2/real-e2e-stopbutton-2026-12-23.json), [docs/v2/real-e2e-escape-2026-12-23.json](docs/v2/real-e2e-escape-2026-12-23.json) |
| Aivie Glass UI (V3.1) in the real Windows host + WebView2: settings, floating anchor, quick Command Bar, onboarding, legacy fallback | Verified (host smoke 14/14; preview 55/55; Vitest 32/32) | [docs/v3/V3.1_UI_REDESIGN_REPORT.md](docs/v3/V3.1_UI_REDESIGN_REPORT.md), [host evidence](docs/v3/runs/v3.1-ui-2026-12-25/host/evidence.json), [preview evidence](docs/v3/runs/v3.1-ui-2026-12-25/preview/evidence.json) |
| Local streaming push-to-talk (`stt=sherpa`, bilingual sherpa-onnx): partial → final subtitles | Verified on recorded public fixture audio through a real brain process and real host/WebView2 replay (12/12); **physical microphone/AEC not yet run** | [docs/v3/runs/v3.2-ptt-streaming-2026-12-25/evidence.json](docs/v3/runs/v3.2-ptt-streaming-2026-12-25/evidence.json) |

V3.1 shipped on 2026-12-25 with a strict Material-3 pass followed by the unified Aivie Glass React UI (legacy V3.0 shell kept behind `AIVELA_UI_ENGINE=legacy`). V3.2 added local streaming PTT: `live.transcript` partial/final events from the on-device model drive the floating subtitle strip; see [docs/v3/V3.1_UI_REDESIGN_REPORT.md](docs/v3/V3.1_UI_REDESIGN_REPORT.md) and [docs/v3/acceptance-matrix.md](docs/v3/acceptance-matrix.md).

Supporting component evidence: structured gateway probe D01&ndash;D11 (including text-only observations with zero image payloads, entity follow, stale-token refusal, password redaction) is recorded in [docs/v2/v2-acceptance-matrix.md](docs/v2/v2-acceptance-matrix.md), and the V2-R1 runtime/UI reports are in [docs/v2/r1-development-report.md](docs/v2/r1-development-report.md) and [docs/v2/ui-development-report.md](docs/v2/ui-development-report.md).

### Not yet verified / not claimed

- **Multi-monitor and mixed-DPI** real-device flows.
- **External screen readers** (for example NVDA or Narrator) with the desktop UI.
- **MSI packaging, code signing or a signed installer**; no download button is offered until a real build exists.
- **Parallel resource-tag scheduling**; tasks are serialized and Aivie does not perform parallel writes to apps.
- **Arbitrary websites or Office apps** (Word, Excel, PowerPoint). The managed browser adapter was verified against a localhost test page only; the website's business-table case is a structured fixture, not an Excel capability.
- **Real voice collaboration / full-duplex audio** and physical-microphone acceptance (deferred); local streaming push-to-talk (`sherpa-onnx`) partial/final captions are verified on recorded fixture audio through the real brain/host ([V3.2 evidence](docs/v3/runs/v3.2-ptt-streaming-2026-12-25/evidence.json)), while the legacy push-to-talk path is recorded in [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md).
- **End-to-end mid-task plan change and recovery on real apps**; change handling, revision fencing and resume are component-tested. Stop and Esc &times;2 were verified in real runs.
- **Long cross-app document-to-brief tasks**; the verified narrow cross-app path is managed browser (localhost) &rarr; Notepad report.

Additional V3 evidence (honest scope): Office COM adapters verified only on isolated hidden synthetic documents; managed-browser multi-tab/demo-login flows on local fixtures/public demo pages with temporary profile; local OCR visual fallback on synthetic custom-drawn controls; OmniParser v3/Florence-2 weights are external and optional (not bundled); cross-process write locks verified with two real processes; parallel task execution remains off (serialized queue). See [docs/website-claims.md](docs/website-claims.md) and [docs/v3/acceptance-matrix.md](docs/v3/acceptance-matrix.md).

Exact claim-by-claim scope, allowed wording and evidence links live in [docs/website-claims.md](docs/website-claims.md). The bounded V1.2 real-device record remains in [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md).

## How it works

Aivie keeps relevant windows, controls and objects up to date and uses the latest state for the next step: targets are tied to object identity rather than a pixel position, observations go stale, and actions are checked against permissions and live state before they run. A write-ahead journal records prepare/executing/terminal state, and important actions go through a separate confirmation card that never approves itself.

- **Desktop shell (Rust + WebView2)** &mdash; floating bar, settings, tray, global shortcut, audio, overlay, and the trusted confirmation surface.
- **Local brain (Python)** &mdash; authenticated owner session, scope policy, task controller, queue, action journal, speech-to-text and the structured computer-use gateway.
- **Task runtime** &mdash; pinned OpenCode 1.19.6 server (`--runtime-hook`, auto-discovered or set with `AIVELA_OPENCODE_BIN`), with DeepSeek as the default production preset.
- **Computer use** &mdash; Cua Driver 0.82.1 in structured mode, plus a managed Playwright/Edge browser adapter (temporary profile, loopback URLs only, never the user's browser profile).

```mermaid
flowchart LR
    U["Aivie floating bar + settings<br/>WebView2"] --> S["Desktop shell (Rust)<br/>tray, hooks, audio, overlay, session worker"]
    S <-->|owner WebSocket + media frames| B["Local brain (Python)<br/>task controller, queue, policy, structured gateway"]
    B <--> M["Model provider<br/>DeepSeek by default; others or local"]
    B --> O["OpenCode 1.19.6<br/>task runtime"]
    B --> C["Structured computer use<br/>Cua Driver / managed browser"]
```

## Start from source

Requirements: Windows 10 or 11 (x64), WebView2 Runtime, Rust, Python 3.12, and a model key (DeepSeek by default). The default shortcut is `Alt+Shift+Space` (changeable in Settings).

```powershell
# Python brain tests and Rust client tests
python -m pytest -q tests/aivela
cargo test --locked --manifest-path clients/Cargo.toml -p freefall-app

# Build the Windows client (produces clients/target/debug/aivela.exe)
cargo build --locked --manifest-path clients/Cargo.toml -p freefall-app
```

Structured computer use is opt-in:

```powershell
$env:FREEFALL_COMPUTER_USE = "structured"
```

A self-contained portable package can be produced with the scripts in `clients/windows-app/packaging/` (`build-portable.py` / `build-portable.ps1`). Keys live in Windows Credential Manager and are passed only to the local brain child process.

## Safety and data

- You choose the scope before a task starts: preview does not touch apps, in-app work uses one bound window, and full control asks for separate consent.
- Important steps &mdash; saving, sending, deleting, paying &mdash; wait for an explicit confirmation that never approves itself and is bound to the action.
- Pause and stop live on the task bar; Esc twice stops everything while the shortcut is available. Actions already sent to an app may have taken effect, so Aivie shows the real state rather than promising an undo.
- Password-like controls are not read or acted on. Cloud models may receive the text, screen content or audio you allow them to send. See [SECURITY.md](SECURITY.md) and [docs/website-claims.md](docs/website-claims.md).

## Documentation

- [docs/website-claims.md](docs/website-claims.md) &mdash; claim-by-claim website and README scope with evidence paths and status
- [docs/v3/V3.1_UI_REDESIGN_REPORT.md](docs/v3/V3.1_UI_REDESIGN_REPORT.md) &mdash; V3.1 Aivie Glass React presentation layer: delivery report, real Windows host screenshots, preview/overlay/confirm smoke, perf vs V3.0, known gaps
- [docs/v3/V3.1_IPC_MAPPING.md](docs/v3/V3.1_IPC_MAPPING.md) &mdash; V3.1 UI IPC/snapshot/window mapping (legacy V3.0 runtime kept behind `AIVELA_UI_ENGINE=legacy`)
- [docs/v2/r1-development-report.md](docs/v2/r1-development-report.md) &mdash; V2-R1 production runtime: write safety, queue, browser adapter, presentation bridge (real E2E results)
- [docs/v2/ui-development-report.md](docs/v2/ui-development-report.md) &mdash; V2-UI glass, floating states and annotations
- [docs/v2/v2-test-report.md](docs/v2/v2-test-report.md) &mdash; structured computer use implementation and probe report
- [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md) &mdash; V1.2-R1 development and real-device acceptance report (E01&ndash;E16)
- [docs/aivela-product-redesign-v2.md](docs/aivela-product-redesign-v2.md) &mdash; the v2 ambient input-bar product design
- [docs/integration-contract-r1.md](docs/integration-contract-r1.md) &mdash; runtime hook, control bridge and wire contracts
- [docs/freefall-base.md](docs/freefall-base.md) &mdash; source baseline imported from Freefall for Windows

## Open source and attribution

Aivela is released under the **MIT License** (see [LICENSE](LICENSE)). It grows out of open-source work on the Freefall Windows desktop agent ([`jihanuo/freefall-windows`](https://github.com/jihanuo/freefall-windows), MIT) and its upstream project [`walidboulanouar/freefall`](https://github.com/walidboulanouar/freefall) (MIT). We are grateful to those projects and their contributors.

**Source baseline.** This repository imported the complete Freefall Windows source tree in commit `b04696382cfbc68164f34131794c000589c437a7` from the `main` branch of `jihanuo/freefall-windows`, as a merge that keeps the upstream history. The source SHA, every conflict decision and the remaining product-identity work are recorded in [docs/freefall-base.md](docs/freefall-base.md); third-party notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

**Not an official Freefall product.** Aivela is an independent open-source project maintained by its own contributors. It is not affiliated with, endorsed by, or released by the Freefall project or its upstream author, and it speaks only for itself. Aivie is an Aivela assistant name and does not imply endorsement by OpenAI or any other provider whose models you choose to connect.
