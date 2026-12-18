# Freefall Windows baseline import (A0)

This is the **first and only** import of an unrelated history into Aivela. Do not repeat
this as a normal sync: later updates use `sync/freefall-<date>` branches with normal
merges or `cherry-pick -x` (see the project guide, sections 3.1–3.3).

## Relationship statement (from the project guide)

Aivela is an **independent open-source product**. It receives the public Windows
baseline and independently decides its branding, feature combination, roadmap and
release cadence. It is **not affiliated with, endorsed by, or released by** the
official Freefall upstream (`walidboulanouar/freefall`) or OpenAI. Both projects
remain public; Freefall's original copyright, license and source attribution are
preserved. Aivela's independently maintained source remains reusable under its
license. This document is a development record, not a promise of future upstream
features.

## Source state and verification

| Item | Value |
|---|---|
| Aivela repository | <https://github.com/jihanuo/aivela> |
| Aivela `main`/`dev`/integration HEAD before merge | `b34a93058cf1d8ab6448fbc80340af45a032ae64` |
| Freefall Windows repository | <https://github.com/jihanuo/freefall-windows> |
| Freefall Windows `main`/`dev` HEAD before merge | `b04696382cfbc68164f34131794c000589c437a7` |
| `freefall` remote URL | `https://github.com/jihanuo/freefall-windows.git` |
| Fetched `freefall/main` | `b04696382cfbc68164f34131794c000589c437a7` (matches expected) |
| `git merge-base HEAD freefall/main` | **no merge base** (exit 1) — histories are independent |
| Merge command | `git merge --no-commit --no-ff --allow-unrelated-histories freefall/main` on `integration/freefall-base` |
| Merge history | preserved (no squash, no reset, no force-push; no push at all) |

The guide's 404 observation was not treated as an empty repository: `git log --all`,
`git ls-files` and the remote refs were checked first. Aivela had exactly two
commits (brand/landing page and icon set) and no `src/`, `pyproject.toml` or Rust
clients. The Freefall `session.py` blob hash `ea9ca390…` is a file hash, not a
repository baseline; the full commit SHA above was used instead.

## Conflict decisions (resolved file by file)

Three add/add conflicts: `LICENSE`, `README.md`, `README.zh-CN.md`.

| File | Decision |
|---|---|
| `LICENSE` | Kept Aivela's MIT text and `Copyright (c) 2026 Aivela contributors`; **preserved** `Copyright (c) 2026 Freefall contributors` and added a note that both notices apply to their respective parts, naming the source SHA and `THIRD_PARTY_NOTICES.md`. |
| `README.md` | Kept the Aivela-branded README, icons, website and status table from Aivela history. Extended the existing "Open source and attribution" section with the exact source SHA `b046963…`, links to this document and `THIRD_PARTY_NOTICES.md`, a pointer to the imported original as `README.upstream.md`, and the non-official relationship statement. Freefall's full README was not discarded: it was imported as `README.upstream.md`. |
| `README.zh-CN.md` | Same policy in Chinese: Aivela brand kept, source SHA, docs links and the non-official statement added. |
| `assets/` | No conflict: Aivela's `aivela.ico`, `favicon.svg`, `logo.svg`, `icon-*.png` were kept; Freefall's screenshots, `windows/`, `sponsors/` and `freefall-*.png/gif` imported alongside them under distinct names. |
| `index.html`, `style.css`, `app.js`, `zh/` | No conflict: Aivela site files (from Aivela history) kept as-is and remain the site entry points. The freefall site documentation imported under `docs/` is upstream reference material, not the Aivela website. |
| `.github/`, `src/`, `clients/`, `app/`, `tests/`, `protocol/`, `scripts/`, `docs/`, `packaging/`, `benchmarks/`, `Makefile`, `pyproject.toml`, `SECURITY.md`, `CONTRIBUTING.md`, `BENCHMARKS.md`, `.env.example`, `.gitignore`, `README.upstream.md` | Imported from the Freefall baseline. |

`THIRD_PARTY_NOTICES.md` was added to record the source URL, fixed SHA, original and
target paths, license, modification summary and the attribution/non-official
statement required by guide section 4.

## Workflow and publishing review

- `.github/workflows/release.yml`: as imported, a `v*` tag built `Freefall-macOS.dmg`, `Freefall-linux-x86_64.AppImage`, `Freefall-windows-x64.msi`, a `freefall.rb` Homebrew cask pointing at upstream Freefall releases, and a draft release titled `Freefall <tag>`. Running it from Aivela would publish Freefall-named products into Aivela's release channel. **Disabled**: the `push.tags` trigger was removed (only `workflow_dispatch` remains) and every job, including the draft release, is gated on the repository variable `AIVELA_RELEASE_READY == 'true'`, which Aivela does not set. It must not be enabled before all artifact names, bundle id/feed, cask, SBOM filename, signing identity and draft title are rebranded to Aivela.
- `.github/workflows/ci.yml`, `codeql.yml`, `scorecard.yml`: read-only test/security gates; no publishing or deployment. Kept as imported. `ci.yml` runs on `main`, PRs and manual dispatch only.
- **No GitHub Pages / deployment workflow exists in the imported tree** (`.github/workflows/` contains only the four files above). The Aivela site is served from the repository root and `zh/` as before; nothing in this import publishes Aivela assets to `jihanuo.github.io/freefall-windows`.
- `.github/CODEOWNERS` was changed from upstream's maintainer to `@jihanuo` so review ownership matches this repository.

## Installer and product identity changes (before first preview build)

Changed in `clients/windows/packaging/Freefall.wxs` (file name retained because the
build scripts and tests open that exact name; everything user-visible or Windows
uses for install identity is Aivela's):

- `Name`/`Manufacturer`: `Freefall` → `Aivela` (Apps and features, WiX package).
- `UpgradeCode`: `8CE23E8A-4ACA-422D-93C7-FC73103F1D20` → `F906FC41-F96F-5A93-91CB-0F78B2097E9E`. This is the critical isolation value: the two products can be installed, upgraded and uninstalled independently. It was generated deterministically as `uuid5(NAMESPACE_URL, "https://github.com/jihanuo/aivela/windows-msi/upgrade-code")` and must never change again. `tests/test_windows_msi_installer.py::test_the_package_does_not_collide_with_a_freefall_install` pins that it differs from Freefall's code, component GUIDs, install folder, product/manufacturer and shortcut.
- Both component GUIDs (`PathEntry`, `StartMenuEntry`) were replaced with Aivela-owned GUIDs so reference counting cannot couple the two products.
- Install folder: `Program Files\Freefall` → `Program Files\Aivela`; PATH environment id, Start menu registry key (`Software\Aivela`), feature title, last-page text and upstream help links were namespaced to Aivela.
- Start menu shortcut: named `Aivela`, description `Aivela: talk, it clicks`, now targets `bin\aivela.exe`.
- The desktop app's binary was renamed `freefall.exe` → `aivela.exe`: `clients/windows-app/Cargo.toml` `[[bin]] name = "aivela"`, `build-msi.ps1` builds/stages/import-checks `aivela.exe`, `check-msi.ps1`, `scripts/ci/check_msi.py` and the MSI tests were updated together. The Rust crate (`freefall-app`) and Python package (`freefall`) names stay unchanged by design (guide 3.3).

## Tests run and results

Environment: `C:/Users/Administrator/Desktop/skydive/freefall-windows/.venv/Scripts/python.exe`
(Python 3.12.13). The worktree `src` was explicitly prepended to `sys.path` in an
isolated interpreter (`-I`) so the imported brain was the merged tree's copy:
`C:\Users\Administrator\Desktop\skydive\worktrees\aivela-a0\src\freefall\__init__.py`.
No package install into the venv was performed.

- `[tool.setuptools.packages.find] where = ["src"]` in `pyproject.toml` was verified; it discovers `src/freefall` and any future `src/aivela` modules.
- MSI/identity regression subset (`tests/test_check_msi.py`, `tests/test_windows_msi_installer.py`, `tests/test_version.py`, `tests/test_msi_paths.py`, `tests/test_msi_rustflags.py`, `tests/test_windows_msi_python.py`, `tests/test_release_files.py`) → **72 passed**, exit 0.
- Combined requested set, adding brain regressions `tests/test_server.py`, `tests/test_elements.py`, `tests/test_task_queries.py` and `tests/test_task_updates.py` (there is no `tests/test_tasks.py` in this tree; these are the task tests) → **134 tests, 0 failures, 0 errors, 8 skipped**, exit 0 (JUnit count). Non-fatal warnings from a cmd.exe launcher test come from Windows' GBK decoding of captured output on this machine; the test itself passed. When the same tests were run with a non-isolated interpreter they failed only in that cmd.exe decode path (`out is None`), so verification uses the isolated interpreter with the worktree `src` prepended, as recorded above.
- A full `python -m pytest -q tests` run was started but stopped before completion in favour of the targeted sets above; no result is claimed for the whole suite.
- Rust `cargo test` / WiX MSI build were **NOT RUN**: this Windows machine has no verified Rust/WiX toolchain setup for the worktree, and the MSI build downloads pinned Python and WiX from the network. The MSI identity changes are covered by the Python MSI checks above; a real install/upgrade/uninstall check remains a preview-gate item.

## Remaining identity isolation TODOs (MUST be done before any preview build)

These names deliberately remain Freefall's in this baseline; the guide 3.3 requires
isolating them before release. They are internal or release-artifact names and do not
affect whether the two products can coexist at install time. The exact identifiers
below were verified in the imported source at `b04696382cfbc68164f34131794c000589c437a7`.

1. **Launchers / commands / portable artifact**: `freefall.cmd`, `freefall-brain.cmd`, `bin/freefall-brain.cmd`, the terminal client `freefall-windows.exe`, `freefall.ico`, the portable folder `Freefall-win-x64` plus `Run-Freefall.cmd`, and the MSI output name `Freefall-<version>-x64.msi` (plus `scripts/ci/release_files.py` and the test fixtures that pin them). Rename via a small parameterization, then update PATH/shortcut checks and docs. `build-portable.ps1` was fixed in this import to build/stage the renamed desktop app `aivela.exe`, but its launcher and folder names are still Freefall's.
2. **Brain endpoint and ownership handshake**: loopback WebSocket `ws://127.0.0.1:8765/v1/session` (protocol `lib.rs:16`, `cli.py:1550`, `mcp/__init__.py:81`, `freefall.cmd`), owner-token environment variables `FREEFALL_OWNER_TOKEN` / `FREEFALL_OWNER_BRAIN`, and `FREEFALL_BRAIN_URL`. Notably `owner.rs::place()` attaches **unverified** to whatever answers on port 8765, so two products could connect to each other's Brain. Give Aivela its own port/endpoint and verify ownership before use (guide F3 strict connection mode).
3. **MCP tokens and tool names**: `FREEFALL_MCP_TOKEN` and registered tools `freefall_observe` / `freefall_act`. Namespace the token and tools so an Aivela agent cannot authenticate against a Freefall Brain or vice versa.
4. **Config/state, SQLite and credential namespace**: settings directory `%APPDATA%\Freefall` (`settings.rs:242-253`), data dir `~/.freefall` (`FREEFALL_DATA_DIR`), consent file `~/.freefall/client-consent.json`, Windows Credential Manager keys `Freefall:{env}` (`settings.rs:273,288,322`), and the SQLite task store path. Choose Aivela-specific directories and credential keys before persisting any user data.
5. **Process/window identity**: single-instance mutex `Local\FreefallAppWindows` (`tray.rs:32`), autostart Run value `Freefall` (`settings.rs:391`), window titles `Freefall` / `Freefall Confirmation` / `Freefall Overlay` (`main.rs:479,507,545`), and the default `Ctrl+Alt+Space` push-to-talk shortcut (configurable, but may collide with Freefall). Namespace the mutex/startup item and make the hotkey product-specific.
6. **Update channel / signing / feed**: `FEED_REPO = walidboulanouar/freefall`, `freefall-update.json`, `update_keys.json` and the macOS bundle id/update feed in `app/`. Aivela needs its own feed, keys, channel and signing identity.
7. **Release channel**: rebrand every artifact, title, cask, SBOM file name and signing identity, then (and only then) re-enable the release workflow trigger and `AIVELA_RELEASE_READY` variable.
8. **Pages note**: no Pages workflow is imported, but `docs/` is the freefall site and would be served by Aivela Pages if deploying from the repository root; do not publish it as the Aivela website without review.
9. **Windows real-machine regression**: install Aivela beside Freefall, upgrade each independently, confirm Start menu/PATH entries, Brains, shortcuts and uninstall don't cross, and run the two-product coexistence checks (guide F5 / T11).

## Commit

This record is part of the merge commit that has two parents: Aivela
`b34a93058cf1d8ab6448fbc80340af45a032ae64` and Freefall Windows
`b04696382cfbc68164f34131794c000589c437a7`.
