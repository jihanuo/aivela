# Third-party notices

## Freefall Windows baseline (first import, A0)

- Source: <https://github.com/jihanuo/freefall-windows>
- Fixed source SHA: `b04696382cfbc68164f34131794c000589c437a7` (branch `main`)
- Upstream project: <https://github.com/walidboulanouar/freefall> (MIT)
- License: MIT. The original Freefall copyright notice
  (`Copyright (c) 2026 Freefall contributors`) is preserved in [LICENSE](LICENSE)
  alongside the Aivela copyright notice.
- Imported paths (first baseline import, full unrelated-history merge): `src/`,
  `clients/`, `app/`, `protocol/`, `tests/`, `benchmarks/`, `scripts/`, `docs/`,
  `packaging/`, `pyproject.toml`, `Makefile`, `.github/`, `README.upstream.md`,
  `BENCHMARKS.md`, `CONTRIBUTING.md`, `SECURITY.md`, `.env.example`, `.gitignore`,
  `assets/windows/`, `assets/freefall-*.png`, `assets/freefall-*.gif`, `assets/sponsors/`.
- Aivela-branded files kept from Aivela history: `README.md`, `README.zh-CN.md`,
  `index.html`, `style.css`, `app.js`, `zh/`, `assets/aivela.ico`,
  `assets/favicon.svg`, `assets/icon-*.png`, `assets/logo.svg`, `.nojekyll`.
- Modifications made to imported content during this import: see
  [docs/freefall-base.md](docs/freefall-base.md). In short: the release and
  installer identity (MSI UpgradeCode, product/folder/shortcut names) is being
  parameterized to Aivela so the two products can coexist; internal Python
  package name `freefall` and Rust crate names stay unchanged by design.
- Attribution and non-official relationship statement: Aivela is an independent
  open-source product built on the public Freefall Windows baseline. It is not
  affiliated with or endorsed by the official upstream Freefall project
  (`walidboulanouar/freefall`) or OpenAI. Both projects remain publicly
  available under their respective licenses.

## Cua Driver 0.82.1 (external structured driver, V2)

- Project: <https://github.com/trycua/cua/tree/main/libs/cua-driver>
- Release tag: `cua-driver-rs-v0.82.1` (Windows x86_64 binary asset
  `cua-driver-rs-0.82.1-windows-x86_64-binary.zip`, SHA-256
  `3ce6a9f4efb1c27e9dedda8d80755b294a1d8bcad2e854b58eda574f8c176b82`)
- License: MIT for the core driver, as stated upstream and in the V2 guide.
  Optional visual/perception extensions and the Cua cloud/sandbox are not
  used, not included, and not covered by this notice.
- Status: external runtime dependency only. No Cua binary or source is
  redistributed in this repository or in the current release package. The
  runtime locates `cua-driver.exe` from `FREEFALL_CUA_DRIVER_BIN` /
  `AIVELA_CUA_DRIVER_BIN`, `PATH` or the documented local folders; V2 is
  opt-in (`FREEFALL_COMPUTER_USE=structured`) and the default remains the
  legacy path.
- Machine-readable record (artifact hashes, runtime verification, update
  policy): `third_party/manifest.json`. Acceptance evidence:
  `docs/v2/v2-driver-contract.json`, `docs/v2/v2-wp0-results.json`.

## RapidOCR / PP-OCRv4 (local OCR visual fallback, V3)

- Package: `rapidocr-onnxruntime` 1.4.4, Apache-2.0
  (<https://github.com/RapidAI/RapidOCR>). Optional Python extra `visual`;
  bundled in the V3 portable developer preview, default-off in Settings
  ("Visual fallback (local OCR)") and only used after explicit user
  authorization. No image is uploaded to any cloud service.
- Bundled ONNX models (inside the wheel): `ch_PP-OCRv4_det_infer.onnx`,
  `ch_PP-OCRv4_rec_infer.onnx`, `ch_ppocr_mobile_v2.0_cls_infer.onnx`, derived
  from PaddleOCR (Apache-2.0, <https://github.com/PaddlePaddle/PaddleOCR>).
  Verify upstream model notices before any redistribution beyond this
  developer preview.
- Transitive runtime packages installed with the `visual` extra:
  `onnxruntime` 1.32.0 (MIT), `numpy` 2.5.5 (BSD-3-Clause and bundled
  permissive licenses), `opencv-python` 5.1.0.95 (Apache-2.0), `PyYAML` 6.0.5
  (MIT), `pyclipper` 1.4.0 (MIT), `shapely` 2.2.0 (BSD-3-Clause), `six` 1.17.0
  (MIT), `tqdm` 4.70.2 (MPL-2.0 AND MIT), `packaging` 26.4
  (Apache-2.0 OR BSD-2-Clause), `Pillow` 13.0.0 (MIT-CMU).
- The planned OmniParser v3 icon detector is NOT included: only the
  MIT-licensed `icon_detect_v3` + Florence-2 captioner may be adopted later;
  the older AGPL `icon_detect` must never be bundled or used.

## OmniParser v3 `icon_detect_v3` (optional external visual detector, V3)

- Source: `microsoft/OmniParser-v2.0`, folder `icon_detect_v3`
  (<https://huggingface.co/microsoft/OmniParser-v2.0>), YOLOv9-E icon detector.
- License: MIT (Copyright Microsoft Corporation); upstream folder `LICENSE`
  size 1073 bytes, SHA-256
  `646f8936b8ddcd14e13e578ff6857e368780b0d1a4f6066bee89211923a373e2`.
  The model card lists the older `icon_detect` (YOLOv8) as AGPL-3.0; that
  detector is never used, downloaded or bundled by Aivela.
- Weights: `icon_detect_v3/model.pt`, 281,182,680 bytes, SHA-256
  `11c6cbb77f22569fab22d86c76407a83ec81ab89dbfe28279854822d6e3fb00c`
  (verified size + SHA-256 at load time). NOT bundled in the repository or
  portable package; only read from an explicit path or
  `~/.cache/aivela/omniparser/icon_detect_v3/model.pt` when the user opts in
  with `AIVELA_OMNIPARSER_V3=1` for the local visual fallback. Inference runs
  locally on CPU via optional PyTorch (installed in development venvs only,
  not bundled in the portable package); no cloud upload.
- Florence-2 `icon_caption` captioner: `microsoft/OmniParser-v2.0/icon_caption`,
  MIT (LICENSE 1140 bytes, SHA-256
  `d9a1b1e30d633d5732ea18e3cba9538d293ebc53e1a9e4e96ab739e0c5c4f1cb`);
  `model.safetensors` 1,083,916,964 bytes, SHA-256
  `01b934b0fe2d07b181e2d07752f16ae27c9d0ea88ddffe13a9a003aa9680f233`
  (verified size + SHA-256). Tokenizer/processor/modeling code comes from
  `microsoft/Florence-2-base-ft` revision `f6c1a258...` (MIT repo LICENSE;
  source headers also carry Apache-2.0 notices). NOT bundled in the repository
  or portable package; only read from
  `~/.cache/aivela/omniparser/icon_caption` (or an explicit env path) when the
  user enables OmniParser v3 and optional `torch`/`torchvision` (BSD-3-Clause),
  `transformers` (Apache-2.0), `tokenizers` (Apache-2.0), `timm`
  (Apache-2.0), `einops` (MIT), `safetensors` (Apache-2.0) are installed in
  the local Python environment. Without captioner assets/deps, icon regions
  carry the generic label `icon`; no cloud upload.

## Puppertino 2.0.0 (Apple Glass interface style, V3)

- Project: Puppertino "Dachshund" 2.0.0 — <https://github.com/codedgar/Puppertino>
  (docs: <https://puppertino.com/>), npm package `@codedgar/puppertino@2.0.0`.
- License: MIT, Copyright (c) 2019 Edgar Pérez.
- Vendored file: `clients/windows-app/ui/vendor/puppertino/puppertino-desktop.scoped.css`,
  generated from `dist/css/puppertino-desktop.min.css` (387,779 bytes, SHA-256
  `806c8606b4877c0ccc7eb3f8708fca3e63be70b4c97bcd6848d0300451b02f3f`) by
  scoping every selector under `html[data-ui-style="apple-glass"]`; library
  rules and tokens are otherwise unmodified. Provenance and license copy:
  `clients/windows-app/ui/vendor/puppertino/`.
- Use: the opt-in Apple Glass interface style (default is the strict Google
  Material 3 style). Embedded locally in the executable; no CDN/network request
  at runtime. Aivela's own app icon/sail mark and system fonts are used; no
  Puppertino images/fonts or Apple proprietary assets are bundled.
- MIT license text:

  Permission is hereby granted, free of charge, to any person obtaining a copy
  of this software and associated documentation files (the "Software"), to
  deal in the Software without restriction, including without limitation the
  rights to use, copy, modify, merge, publish, distribute, sublicense, and/or
  sell copies of the Software, and to permit persons to whom the Software is
  furnished to do so, subject to the following conditions:

  The above copyright notice and this permission notice shall be included in
  all copies or substantial portions of the Software.

  THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
  IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
  FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
  AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
  LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
  FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
  IN THE SOFTWARE.
