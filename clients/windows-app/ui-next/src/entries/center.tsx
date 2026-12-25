import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import "@/styles/globals.css"
import { installSnapshotBridge, isHostAvailable, sendCommand } from "@/bridge/ipc"
import { usePresentationStore } from "@/stores/presentation"
import { CenterApp } from "@/components/center/CenterApp"

document.body.classList.add("ui-center")
document.title = "Aivela"
document.documentElement.dataset.uiEngine = "next"

installSnapshotBridge("center", {
  state: (raw) => usePresentationStore.getState().applySnapshot(raw),
})

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <CenterApp />
  </StrictMode>,
)

if (isHostAvailable()) sendCommand({ cmd: "ready" })
