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
