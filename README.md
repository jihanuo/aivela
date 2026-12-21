<p align="center"><img src="assets/icon-128.png" width="88" height="88" alt="Aivela icon"></p>

# Aivela

**Your computer, with an assistant of its own.** Aivela is an open-source personal AI assistant for Windows. Meet **Aivie**: ask a question, make sense of what&rsquo;s on your screen, or hand over a task &mdash; without leaving the app you&rsquo;re in.

🌐 **Website:** <https://jihanuo.github.io/aivela/> · [简体中文](https://jihanuo.github.io/aivela/zh/) · [中文 README](README.zh-CN.md)

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-177a72" alt="MIT License">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-1e7f94" alt="Windows">
  <img src="https://img.shields.io/badge/status-source%20%26%20development%20preview-2c6eb8" alt="Source and development preview">
</p>

## Aivela and Aivie

**Aivela** is the product you install &mdash; the open-source project, the Windows app, the installer, the repository. **Aivie** is the assistant inside it: the name you talk to and hand tasks to. One app, one assistant; there is nothing else to download.

What Aivie is meant to do:

- **Ask anytime.** Put a question or a second opinion next to the work you&rsquo;re already doing, instead of opening another workspace.
- **Understand the screen.** Within the scope you allow, Aivie reads the current window&rsquo;s content and controls to make sense of what you&rsquo;re asking about.
- **Actually get things done.** With your OK, Aivie opens, types, clicks and saves inside supported apps &mdash; and important steps wait for your confirmation.
- **Keep up with change.** It re-checks the current state instead of working from an old screenshot, and when you adjust the request, the rest of the old plan is dropped while verified work stays done.

## Status

Aivela is at a **source and development preview** stage: there is no signed installer yet. Nothing is called shipped unless a build, a test or a real-device recording proves it; the bounded acceptance record is [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md).

| State | What it means | Items |
|---|---|---|
| Working on real devices | Covered by a real Windows run with the pinned OpenCode 1.19.6 and DeepSeek | OpenCode + DeepSeek runtime, task control (status, pause, resume, revise, cancel), follow/overlay, stop and disconnect handling, push-to-talk interrupting speech while a task runs |
| Partial / in progress | Verified on part of the path, or only at component level | Model-driven follow subscribe, verify-then-resume after manual changes, recovery options in the UI, real-microphone speech input, multi-monitor and cross-screen checks |
| Source preview / direction | Source and build scripts available; not claimed as shipped | Signed installer, richer Office and cross-app scenarios, more providers |

Known limits: you bring your own model key and cloud models may charge for usage; what Aivie can manage depends on what each app exposes through UI Automation and on the model you choose. Exact evidence and the open items are in the report.

## How it works

It keeps relevant windows, controls and objects up to date and uses the latest state for the next step: a target is tied to an object identity rather than a pixel position, observations go stale, and actions are checked against permissions and the live state before they run. Important actions go through a separate confirmation card that never approves itself.

- **Desktop shell (Rust + WebView2)** &mdash; windows, tray, global shortcut, audio, overlay, and the small floating bar.
- **Local brain (Python)** &mdash; the authenticated owner session, speech-to-text, the task controller and the action journal.
- **Task runtime** &mdash; the pinned OpenCode 1.19.6 server (`--runtime-hook`, auto-discovered or set with `AIVELA_OPENCODE_BIN`), with DeepSeek as the default production preset.

```mermaid
flowchart LR
    U["Aivie floating bar + settings<br/>WebView2"] --> S["Desktop shell (Rust)<br/>tray, hooks, audio, overlay, session worker"]
    S <-->|owner WebSocket + media frames| B["Local brain (Python)<br/>runtime hook, planner, safety, speech-to-text"]
    B <--> M["Model provider<br/>DeepSeek by default; others or local"]
    B --> O["OpenCode 1.19.6<br/>task runtime"]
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

A self-contained portable package can be produced with the scripts in `clients/windows-app/packaging/` (`build-portable.py` / `build-portable.ps1`). Keys live in Windows Credential Manager and are passed only to the local brain child process.

## Safety and data

- You choose the scope before a task starts: preview doesn&rsquo;t touch apps, in-app work uses one bound window, and full control asks for separate consent.
- Important steps &mdash; saving, sending, deleting, paying &mdash; wait for an explicit confirmation that never approves itself.
- Pause and stop live on the task bar; Esc twice stops everything. Actions already sent to an app may have taken effect, so Aivie shows the real state.
- Cloud models may receive the text, screen content or audio you allow them to send. See [SECURITY.md](SECURITY.md) and [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md).

## Documentation

- [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md) &mdash; V1.2-R1 development and real-device acceptance report (E01&ndash;E16)
- [docs/aivela-product-redesign-v2.md](docs/aivela-product-redesign-v2.md) &mdash; the v2 ambient input-bar product design
- [docs/integration-contract-r1.md](docs/integration-contract-r1.md) &mdash; runtime hook, control bridge and wire contracts
- [docs/freefall-base.md](docs/freefall-base.md) &mdash; source baseline imported from Freefall for Windows

## Open source and attribution

Aivela is released under the **MIT License** (see [LICENSE](LICENSE)). It grows out of open-source work on the Freefall Windows desktop agent ([`jihanuo/freefall-windows`](https://github.com/jihanuo/freefall-windows), MIT) and its upstream project [`walidboulanouar/freefall`](https://github.com/walidboulanouar/freefall) (MIT). We are grateful to those projects and their contributors.

**Source baseline.** This repository imported the complete Freefall Windows source tree in commit `b04696382cfbc68164f34131794c000589c437a7` from the `main` branch of `jihanuo/freefall-windows`, as a merge that keeps the upstream history. The source SHA, every conflict decision and the remaining product-identity work are recorded in [docs/freefall-base.md](docs/freefall-base.md); third-party notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

**Not an official Freefall product.** Aivela is an independent open-source project maintained by its own contributors. It is not affiliated with, endorsed by, or released by the Freefall project or its upstream author, and it speaks only for itself.
