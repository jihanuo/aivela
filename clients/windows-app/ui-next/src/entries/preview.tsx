import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import "@/styles/globals.css"
import { PreviewApp } from "@/preview/PreviewApp"

document.body.classList.add("ui-preview")
document.title = "Aivela UI Preview"
document.documentElement.dataset.uiEngine = "next"
document.documentElement.dataset.preview = "true"

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <PreviewApp />
  </StrictMode>,
)
