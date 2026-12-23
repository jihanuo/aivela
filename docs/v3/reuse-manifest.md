# Aivela V3 — reuse manifest

Probe date: 2026-12-24. Machine-readable probe: `docs/v3/reuse-probe.json` (`scripts/acceptance/v3_capability_probe.py`, read-only; no user apps launched, no secrets read).

| Upstream / component | Version / fixed commit | License | Used how | Modified / added | Verification |
|---|---|---|---|---|---|
| Aivela/Freefall existing structured gateway & registry | tree `bc67e33` | MIT | Direct reuse: `ComputerUseGateway`, `DesktopRegistry`, `RefreshCoordinator`, `PresentationHub`, `TaskControlServer`, `TaskController`, `TaskJournal` | Additive: dispatch fence, annotation `response_id`, live routing in production submitter | Existing V2 tests + new V3 tests pass |
| Existing audio modules (`sources.py`, `vad.py`, `utterance.py`, `stt.py`, `early.py`) | tree `bc67e33` | MIT | Reused `EnergyVAD`, WAV sources, `clean_transcript`, `is_stop`, `STT` protocol via adapter | New `freefall/audio/streaming.py`; no change to existing VAD/STT behavior | 8 new streaming tests; existing audio tests unaffected |
| Cua Driver (`trycua/cua`) | 0.82.1 (`cua-driver-rs-v0.82.1`, Windows x86_64) | MIT (core driver, per THIRD_PARTY_NOTICES) | External runtime dependency discovered at `D:\tools\cua-driver-0.82.1\cua-driver.exe`; already wrapped by existing `CuaDriver` | None in this round; no binary/source copied | Probe: available; V2 adapter tests unaffected |
| OpenCode | 1.19.6 | not re-verified this round; existing bundle notices apply | Existing agent engine / backend; V3 routes live intents to existing TaskControl → OpenCode | None in this round | Probe: `1.19.6` at `D:\tools\opencode-1.19.6\opencode.exe`; real DeepSeek/OpenCode V3 run not performed |
| Playwright | 1.56.0 (installed) | Apache-2.0 | Existing managed browser adapter; probe only this round | No new real-domain policy implemented | Probe: installed 1.56.0 |
| pywin32 | 312 (installed) | PSF | Probe for COM availability; future Office COM STA worker not implemented | None | Probe: installed; Excel/Word ProgIDs present (no Office app launched) |
| Microsoft Edge WebView2 Runtime | 159.0.4402.78 | Microsoft runtime | Existing Tauri/WebView2 client | None | Probe: installed |
| sherpa-onnx | not installed | check upstream + model weights before adding | Not added; `local_asr_capabilities()` probes availability and reports false | None | Probe: `sherpa_onnx_installed: false` |
| Silero VAD | not installed | check upstream before adding | Not added; existing `EnergyVAD` reused | None | Probe: false |
| Pipecat | not installed | check upstream | Not added; existing audio sources/VAD/STT sufficient for the implemented pipeline | None | Probe: false |
| PaddleOCR | not installed | check upstream | Not added (P1 visual supplement) | None | Probe: false |
| OpenClicky / Open-Skydive / ClickyX / openSkydive | not cloned or copied | not reviewed | Architecture reference only from the guide; no code copied | None | Not used |
| Microsoft UFO | not cloned or copied | not reviewed | Office COM executor reference only; not implemented | None | Probe: Office ProgIDs present on the machine |
| pywinauto | not installed | — | Not added; avoid dual-driver competition | None | Not used |

No new third-party Python or Rust dependency was added in this round. Optional runtime/license/model-weight checks remain required before any future adoption of sherpa-onnx, Silero, Pipecat, PaddleOCR or UFO code.
