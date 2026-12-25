// Build each window entry into a single self-contained HTML document.
// The Rust host embeds dist/{floating,quick,center,preview}.html; production
// needs no Node, dev server, CDN or separate asset protocol (V3.1 §7).
import fs from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { build } from "vite"
import react from "@vitejs/plugin-react"
import tailwindcss from "@tailwindcss/vite"
import { viteSingleFile } from "vite-plugin-singlefile"

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, "..")
const dist = path.resolve(root, "dist")
const entries = ["floating", "quick", "center", "preview"]

fs.rmSync(dist, { recursive: true, force: true })
fs.mkdirSync(dist, { recursive: true })

for (const entry of entries) {
  const started = Date.now()
  await build({
    configFile: false,
    root,
    base: "./",
    logLevel: "warn",
    plugins: [
      react(),
      tailwindcss(),
      viteSingleFile({ removeViteModuleLoader: true, useRecommendedBuildConfig: true }),
    ],
    resolve: {
      alias: { "@": path.resolve(root, "src") },
    },
    build: {
      outDir: dist,
      emptyOutDir: false,
      target: "chrome120",
      cssCodeSplit: false,
      assetsInlineLimit: 100_000_000,
      reportCompressedSize: false,
      rollupOptions: {
        input: path.resolve(root, `${entry}.html`),
      },
    },
  })
  const out = path.join(dist, `${entry}.html`)
  if (!fs.existsSync(out)) throw new Error(`missing build output: ${out}`)
  const size = fs.statSync(out).size
  console.log(`${entry}.html ${(size / 1024).toFixed(1)} KiB in ${Date.now() - started} ms`)
}
