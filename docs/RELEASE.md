# Aivela release process and channel reservation

Status: **v0.2.0-dev-preview** is the current Aivela developer preview (the first was `v0.1.0-dev-preview`). It is a Windows x64 portable build (unsigned, per-user `Install.cmd`) shipping the Aivie Glass UI, local streaming push-to-talk, the new bare gradient Aivie mark and the V3 runtime foundation. It is **not** a stable release, signed installer, or MSI. Stable and multi-platform channels are reserved by the conventions below.

Aivela versions its own product line starting at `0.1.0` (first preview), now at `0.2.0`, independent of the inherited Freefall base version. The version is synced in `pyproject.toml`, `src/freefall/__init__.py`, `clients/Cargo.toml`, `clients/Cargo.lock`, the macOS plist/Swift copies, the Windows packaging defaults and the portable build default; `tests/test_version.py` checks the copies.

## Channels and tags

| Channel | Git tag | GitHub release | Artifact expectation | Allowed now |
|---|---|---|---|---|
| Developer preview | `v<version>-dev-preview` (future: `v<version>-dev.N`) | prerelease | Unsigned or lightly signed evaluation build; portable ZIP or preview installer | **Current: `v0.2.0-dev-preview`** (first: `v0.1.0-dev-preview`) |
| Release candidate | `v<version>-rc` (future: `-rc.N`) | prerelease | Feature-complete build passing the full release checklist with signed artifacts | Reserved |
| Stable | `v<version>` (for example `v0.1.0`) | published, not prerelease | Signed installers for every advertised platform, upgrade path, stable notes | Reserved |

`v0.2.0` (without a suffix) is reserved for a future stable release; preview tags always carry a channel suffix. `v0.1.0-dev-preview` remains available as the first preview.

Promotion flow:

1. Land work on `dev`; run the relevant Rust, Python, UI and site checks.
2. Cut a preview from a tagged commit with `v<version>-dev-preview`; mark it prerelease.
3. For a stable release, freeze features, create the signed installers, pass the stable gates below, then tag `v<version>` from the validated commit.
4. Keep `docs/release-notes/<tag>.md` in the tree for every release; the release body uses the same notes.

## Current artifact contract (v0.2.0-dev-preview)

| Platform | Asset | Notes |
|---|---|---|
| Windows x64 | `Aivela-v0.2.0-dev-preview-win-x64-portable.zip` | Contains `Aivela.exe`, bundled brain (`brain/python`), bundled `resources/opencode.exe`, `Install.cmd` per-user installer, `Uninstall.cmd`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, `VERSION.txt`. Unsigned. |
| All | `aivela-v0.2.0-dev-preview-manifest.json` | Machine-readable channel, platform availability, artifact hashes and limitations. |
| All | `SHA256SUMS.txt` | SHA-256 of every release asset except itself. |

Installation from the ZIP: extract, then run `Install.cmd` (no admin; copies to `%LOCALAPPDATA%\Programs\Aivela`, creates Start Menu/Desktop shortcuts and an HKCU uninstall entry) or double-click `Aivela.exe` directly. Requirements: Windows 10/11 x64 and Microsoft Edge WebView2 Runtime. No API key or provider credential is bundled; the user configures their own key in Settings or the bundled agent engine. Uninstall keeps `%APPDATA%\Aivela` and Windows Credential Manager entries.

The ZIP builder excludes runtime user data such as `Aivela.exe.WebView2/`, caches and logs. API keys and credentials must never be placed in the stage folder.

## Release manifest reservation

`packaging/release/build_release.py` emits the manifest schema (`schema_version: 1`, `manifest_kind: aivela-release-manifest`) with:

- `channel`, `prerelease`, `release_stage`, `tag`, `version`, `source.commit`, `source.release_notes_file`;
- `artifacts[]` with platform, kind, size, SHA-256 and install method;
- `platforms{}` for `windows-x64`, `macos-arm64`, `macos-x64`, `linux-x86_64` — available/preview entries carry artifacts; future platforms are `reserved` with `reserved_kinds`;
- `channels{}` for `dev-preview`, `rc`, `stable`;
- `requirements`, `limitations` and `checksums_file`.

Future artifacts can use the same tool without a schema change:

```bash
# Windows MSI (future, after Aivela-branded WiX build exists)
python packaging/release/build_release.py --version 0.1.0 --channel stable --platform windows-x64 \
  --asset dist/Aivela-Setup-0.1.0-win-x64.msi --kind msi --out dist/release

# macOS DMG (future)
python packaging/release/build_release.py --version 0.1.0 --channel stable --platform macos-arm64 \
  --asset dist/Aivela-0.1.0-macos-arm64.dmg --kind dmg --out dist/release

# Linux AppImage / deb (future)
python packaging/release/build_release.py --version 0.1.0 --channel stable --platform linux-x86_64 \
  --asset dist/Aivela-0.1.0-linux-x86_64.AppImage --kind AppImage --out dist/release
```

Reserved stable artifact names (not built yet):

- Windows x64: `Aivela-Setup-v<version>-win-x64.exe` (signed), `Aivela-v<version>-win-x64.msi` (signed).
- macOS: `Aivela-v<version>-macos-arm64.dmg`, `Aivela-v<version>-macos-x64.dmg` (Developer ID signed + notarized).
- Linux: `Aivela-v<version>-linux-x86_64.AppImage`, `Aivela-v<version>-linux-amd64.deb`.

The inherited `.github/workflows/release.yml` remains disabled (Freefall-branded legacy; gated by `AIVELA_RELEASE_READY`). A future Aivela multi-platform release workflow should be enabled only after artifact names, feeds, signing and provenance are rebranded. The preview release in this round is assembled and uploaded locally with `build_release.py` from the tagged `main` commit.

## Release checklist

Before uploading any preview:

- [ ] `version` is updated in every copy and `pytest tests/test_version.py` passes.
- [ ] Rust release build and targeted Python/UI checks pass on the release commit.
- [ ] `build-portable.py --version <version> --channel <channel>` runs and the bundled brain import check passes.
- [ ] Stage has no `Aivela.exe.WebView2/`, `.env`, API keys, credentials, caches or logs.
- [ ] `README.txt` states preview channel, version, unsigned status and requirements.
- [ ] `docs/release-notes/<tag>.md` is written and matches the scope in `docs/website-claims.md`.
- [ ] `build_release.py` creates ZIP, manifest and `SHA256SUMS.txt`; hashes are verified after upload.
- [ ] GitHub release is created with `prerelease=true` for preview/rc and the tag exists on `origin`.

Additional gates before a **stable** tag:

- [ ] Windows signed installer/MSI (Authenticode), uninstall/upgrade test and SmartScreen reputation path.
- [ ] macOS Developer ID signing + notarization + stapling; Linux packages tested on supported distros.
- [ ] Auto-update feed and rollback policy; SBOM and build provenance; security review; multi-platform CI matrix green.
- [ ] Stable support/known-issues section and removal of "developer preview" warnings from installers and site copy.
