# Puppertino 2.0.0 (vendored)

- **Library:** Puppertino "Dachshund" 2.0.0 — [codedgar/Puppertino](https://github.com/codedgar/Puppertino) ([docs](https://puppertino.com/))
- **License:** MIT, Copyright (c) 2019 Edgar Pérez (see `LICENSE.txt`)
- **Package:** `@codedgar/puppertino@2.0.0`, file `dist/css/puppertino-desktop.min.css`
- **Upstream SHA-256:** `806c8606b4877c0ccc7eb3f8708fca3e63be70b4c97bcd6848d0300451b02f3f` (387,779 bytes)
- **Vendored file:** `puppertino-desktop.scoped.css`
- **Modification:** selectors are prefixed with `html[data-ui-style="apple-glass"]` so the unmodified library rules and tokens apply only to Aivela's opt-in Apple Glass interface style. `:root` is mapped to `html[data-ui-style="apple-glass"]`; `@keyframes`, `@property`, `@font-face` and other non-selector at-rules are unchanged. No design values were edited.
- **Usage:** loaded after Aivela's base CSS in `build.rs` (main window), `src/floating.rs` (floating shell) and `src/main.rs` (confirmation card); Aivela adds Puppertino component classes (`p-button`, `p-field`, `p-select`, `p-switch`, `p-sidebar`, `p-box`, `p-glass-*`, `p-material-*`, `p-menu`, …) in its HTML/JS. `ui/apple.css` and `ui/confirm-apple.css` only map Aivela layout/legacy classes onto Puppertino tokens and set concrete window/pill/card sizes.
- **Runtime note:** no network/CDN request; the CSS is embedded in the release executable.
