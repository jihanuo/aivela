# Aivela V3 — reuse manifest

Probe date: 2026-12-24. Machine-readable probe: `docs/v3/reuse-probe.json` (`scripts/acceptance/v3_capability_probe.py`, read-only; no user apps launched, no secrets read).

| Upstream / component | Version / fixed commit | License | Used how | Modified / added | Verification |
|---|---|---|---|---|---|
| Aivela/Freefall existing structured gateway & registry | tree `bc67e33` | MIT | Direct reuse: `ComputerUseGateway`, `DesktopRegistry`, `RefreshCoordinator`, `PresentationHub`, `TaskControlServer`, `TaskController`, `TaskJournal` | Additive: dispatch fence, annotation `response_id`, live routing in production submitter | Existing V2 tests + new V3 tests pass |
| Existing audio modules (`sources.py`, `vad.py`, `utterance.py`, `stt.py`, `early.py`) | tree `bc67e33` | MIT | Reused `EnergyVAD`, WAV sources, `clean_transcript`, `is_stop`, `STT` protocol via adapter | New `freefall/audio/streaming.py`; no change to existing VAD/STT behavior | 8 new streaming tests; existing audio tests unaffected |
| Cua Driver (`trycua/cua`) | 0.82.1 (`cua-driver-rs-v0.82.1`, Windows x86_64) | MIT (core driver, per THIRD_PARTY_NOTICES) | External runtime dependency discovered at `D:\tools\cua-driver-0.82.1\cua-driver.exe`; already wrapped by existing `CuaDriver` | None in this round; no binary/source copied | Probe: available; V2 adapter tests unaffected |
| OpenCode | 1.19.6 | not re-verified this round; existing bundle notices apply | Existing agent engine / backend; V3 routes live intents to existing TaskControl → OpenCode | None in this round | Probe: `1.19.6` at `D:\tools\opencode-1.19.6\opencode.exe`; real DeepSeek/OpenCode V3 run not performed |
| Playwright | 1.56.0 (installed) | Apache-2.0 | Existing managed browser adapter; probe only this round | No new real-domain policy implemented | Probe: installed 1.56.0 |
| pywin32 | 312 (installed) | PSF | Local Windows SAPI TTS synthesis (`SapiTts`); Excel/Word COM via `ComStaWorker` + `ExcelComAdapter`/`WordComAdapter`; Office apps are external Microsoft products not redistributed | New `freefall/audio/tts.py`, `freefall/computer_use/drivers/office.py`; isolated hidden-instance Office smoke passed | Probe: installed; Excel/Word ProgIDs present; 5 TTS tests + 7 Office adapter tests + real isolated Excel/Word smoke (`docs/v3/runs/v3-office-com-2026-12-24.json`) |
| Microsoft Edge WebView2 Runtime | 159.0.4402.78 | Microsoft runtime | Existing Tauri/WebView2 client | None | Probe: installed |
| sherpa-onnx | 2.0.4 (PyPI, 2026-12-09; core 2.0.4) | Apache-2.0 (LICENSE v2.0.4 + wheel licenses/LICENSE) | Local CPU streaming ASR adapter `SherpaOnnxStreamingASR`; model `csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20` (Apache-2.0 model card; upstream torchscript `pfluo/k2fsa-zipformer-chinese-english-mixed` Apache-2.0), int8 encoder/decoder/joiner + tokens; downloaded to `D:\tools\sherpa-onnx\` with SHA-256 provenance | New adapter/replay helper in `freefall/audio/streaming.py`; installed in both dev venvs; model not yet bundled in portable package | 4 new tests; fixture replay final transcripts + timings (`docs/v3/runs/v3-sherpa-replay-2026-12-24.json`) |
| Silero VAD | not installed | check upstream before adding | Not added; existing `EnergyVAD` reused | None | Probe: false |
| Pipecat | not installed | check upstream | Not added; existing audio sources/VAD/STT sufficient for the implemented pipeline | None | Probe: false |
| PaddleOCR | not installed | check upstream | Not added (P1 visual supplement) | None | Probe: false |
| OpenClicky / Open-Skydive / ClickyX / openSkydive | not cloned or copied | not reviewed | Architecture reference only from the guide; no code copied | None | Not used |
| Microsoft UFO | not cloned or copied | not reviewed | Office COM executor reference only; not implemented | None | Probe: Office ProgIDs present on the machine |
| pywinauto | not installed | — | Not added; avoid dual-driver competition | None | Not used |

No new third-party Python or Rust dependency was added in this round. Optional runtime/license/model-weight checks remain required before any future adoption of sherpa-onnx, Silero, Pipecat, PaddleOCR or UFO code.
