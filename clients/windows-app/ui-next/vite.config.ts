import path from "node:path"
import { defineConfig } from "vite"
import react from "@vitejs/plugin-react"
import tailwindcss from "@tailwindcss/vite"

const root = path.resolve(__dirname)

export default defineConfig({
  base: "./",
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(root, "src"),
    },
  },
  build: {
    target: "chrome120",
    cssCodeSplit: false,
    rollupOptions: {
      input: {
        floating: path.resolve(root, "floating.html"),
        quick: path.resolve(root, "quick.html"),
        center: path.resolve(root, "center.html"),
        preview: path.resolve(root, "preview.html"),
      },
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5174,
  },
})
