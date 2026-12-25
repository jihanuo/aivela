# ui-next third-party provenance

All packages are pinned in `package.json` / `package-lock.json` (exact versions
or lockfile resolution) and are installed on 2026-12-25. Production builds
inline everything into `dist/*.html`; no runtime CDN/font/network request is
made. Licenses are also listed in the repository root
`THIRD_PARTY_NOTICES.md`.

| Package / source | Version | License | Source | Use / modification |
|---|---|---|---|---|
| React / React DOM | 19.3.1 | MIT | github.com/react/react | UI runtime |
| Radix UI (`radix-ui`) | 1.9.1 | MIT | github.com/radix-ui/primitives | Primitives behind shadcn components |
| shadcn/ui source components | CLI 4.24.1, style `radix-nova` | MIT | github.com/shadcn-ui/ui | `src/components/ui/*` generated source (`button`, `input`, `textarea`, `tooltip`, `popover`, `dialog`, `switch`, `select`, `tabs`, `scroll-area`, `sidebar`, `separator`, `label`, `sonner`, `badge`, `card`, `checkbox`, `sheet`, `skeleton`, `input`, hooks). `src/styles/vendor/shadcn-tailwind.css` is the unmodified `shadcn@4.24.1` `dist/tailwind.css` (custom variants and `scroll-fade`/`shimmer` utilities), vendored so the build does not depend on a globally installed CLI package. Adaptations: `sonner.tsx` takes `theme` from the Aivie store instead of `next-themes`; `sidebar.tsx` uses `relative`/`absolute` positioning instead of viewport `fixed`/`h-svh` so the same component works in the native WebView window and the embedded preview; no visual tokens replaced beyond the project's `components.json`/global tokens. |
| Tailwind CSS + `@tailwindcss/vite` | 4.3.5 | MIT | github.com/tailwindlabs/tailwindcss | Build-time utility generation; compiled CSS inlined |
| `tw-animate-css` | 1.5.0 | MIT | github.com/Wombosvideo/tw-animate-css | Animation utilities imported in `globals.css` |
| Lucide (`lucide-react`) | 1.96.0 | ISC | github.com/lucide-icons/lucide | Functional icons (brand sail mark remains Aivela's own vector) |
| Motion | 15.0.3 | MIT | github.com/motiondivision/motion | `motion/react` layout/presence transitions (cards, scope menu), zero duration under reduced motion |
| Zustand | 5.1.1 | MIT | github.com/pmndrs/zustand | Presentation projection store (`src/stores/presentation.ts`) |
| Prompt Kit | main @ `5a9496635cc0e1bf7679fe2a9e35d9b36b99c08a` (2026-09-28, fetched 2026-12-25) | MIT | github.com/ibelick/prompt-kit | `src/components/prompt-kit/prompt-input.tsx` vendored from `components/prompt-kit/prompt-input.tsx`. Modification: Enter while an IME composition is active (`isComposing` / keyCode 229) no longer prevents default or submits. Prompt Kit's audio-visualizer/Message components were not present/selected at this commit; the V3.1 audio indicator uses the host's real `mic_level` only, and no chat message component is used. |
| Sonner | 2.0.8 | MIT | github.com/emilkowalski/sonner | Toasts |
| `cn` | 0.5.2 | MIT | github.com/shadcn-ui/cn | `cn` helper imported by generated shadcn components |
| `clsx` | 2.1.1 | MIT | github.com/lukeed/clsx | Class helper |
| `tailwind-merge` | 3.7.3 | MIT | github.com/dcastil/tailwind-merge | Class helper |
| `class-variance-authority` | 0.7.1 | Apache-2.0 | github.com/joe-bell/cva | Variant helper |
| Vite / plugin-react / Vitest / Testing Library / jsdom / TypeScript | Vite 8.4.6, plugin-react 6.4.0, Vitest 5.1.2, TL React 16.3.3, jsdom 31.3.0, TypeScript 7.1.2 | MIT / Apache-2.0 | respective upstream repos | Build/test-only dev dependencies; not needed by the shipped app |

No external fonts or proprietary Apple/Google assets are bundled: the UI uses
the Windows system font stack (Segoe UI Variable / Segoe UI / Microsoft YaHei UI
/ PingFang SC). Aivela's own sail mark and gradient tile are kept from the
existing app assets.
