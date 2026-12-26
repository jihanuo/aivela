import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import "@/styles/globals.css"
import { installSnapshotBridge, isHostAvailable, sendCommand } from "@/bridge/ipc"
import { usePresentationStore } from "@/stores/presentation"
import { CommandBar, getQuickController } from "@/components/quick/CommandBar"

document.body.classList.add("ui-quick")
document.title = "Aivela Floating Quick"
document.documentElement.dataset.uiEngine = "next"

installSnapshotBridge("quick", {
  state: (raw) => usePresentationStore.getState().applySnapshot(raw),
  revise: (id, revision) => getQuickController()?.revise(id, revision),
  prefill: (text) => getQuickController()?.prefill(text),
  quick_closed: () => getQuickController()?.closed(),
})

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <CommandBar />
  </StrictMode>,
)

if (isHostAvailable()) sendCommand({ cmd: "floating_ready" })
