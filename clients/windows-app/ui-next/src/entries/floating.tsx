import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import "@/styles/globals.css"
import { installSnapshotBridge, isHostAvailable, sendCommand } from "@/bridge/ipc"
import { usePresentationStore } from "@/stores/presentation"
import { FloatingApp } from "@/components/floating/FloatingApp"

document.body.classList.add("ui-floating")
document.title = "Aivela Floating"
document.documentElement.dataset.uiEngine = "next"

installSnapshotBridge("floating", {
  state: (raw) => usePresentationStore.getState().applySnapshot(raw),
})

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <FloatingApp />
  </StrictMode>,
)

if (isHostAvailable()) sendCommand({ cmd: "floating_ready" })
