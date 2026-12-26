import { sendCommand } from "@/bridge/ipc"
import type { ProjectedTask, RawSnapshot } from "@/bridge/contracts"
import { usePresentationStore } from "./presentation"

export function commandRef(raw: RawSnapshot | null) {
  if (raw?.session_generation == null) return null
  const command_id = crypto.randomUUID?.() ??
    Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("")
  return { command_id, session_generation: raw.session_generation }
}

export function hasReceipts(raw: RawSnapshot | null) {
  return raw?.session_generation != null && raw.session_generation > 0 &&
    (raw.capabilities ?? raw.desktop?.capabilities)?.command_receipts_v1 === true
}

export function control(task: ProjectedTask, kind: "pause" | "resume" | "cancel") {
  const store = usePresentationStore.getState()
  if (store.state.connection === "disconnected" || !task.active || !task.capabilities[kind] ||
      task.id !== store.state.task?.id || task.revision !== store.state.task.revision ||
      (store.pending && (kind !== "cancel" || store.pending.kind === "cancel"))) return false
  const ref = hasReceipts(store.raw) ? commandRef(store.raw) : null
  store.beginPending({ kind, taskId: task.id, revision: task.revision,
    sentAt: Date.now(), commandId: ref?.command_id })
  if (!sendCommand({ cmd: kind, task_id: task.id, revision: task.revision, ...ref })) {
    usePresentationStore.setState({ pending: store.pending })
    return false
  }
  return true
}
