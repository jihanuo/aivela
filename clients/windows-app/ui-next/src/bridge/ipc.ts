import type { HostCommand, RawSnapshot } from "./contracts"

declare global {
  interface Window {
    ipc?: { postMessage(message: string): void }
    __ff?: { state(value: unknown): void }
    __floating?: {
      state(value: unknown): void
      mode?(view: string): void
      quick_closed?(): void
      prefill?(text: string): void
  revise?(id: string, revision: number): void
    }
    __floating_initial?: string
    __aivelaPreview?: boolean
  }
}

export interface SnapshotHandlers {
  state(raw: RawSnapshot): void
  mode?(view: string): void
  quick_closed?(): void
  prefill?(text: string): void
  revise?(id: string, revision: number): void
}

export interface MockTransport {
  send(command: HostCommand): void
  subscribe(listener: (raw: RawSnapshot) => void): () => void
}

let mockTransport: MockTransport | null = null

/** Preview/tests: replace `window.ipc` with a deterministic in-memory bridge. */
export function setMockTransport(transport: MockTransport | null) {
  mockTransport = transport
}

export function isHostAvailable(): boolean {
  if (mockTransport) return false
  return typeof window !== "undefined" && !!window.ipc && typeof window.ipc.postMessage === "function"
}

export function sendCommand(command: HostCommand): boolean {
  if (mockTransport) {
    mockTransport.send(command)
    return true
  }
  if (!isHostAvailable()) return false
  try {
    window.ipc!.postMessage(JSON.stringify(command))
    return true
  } catch {
    return false
  }
}

export function reportUiError(error: unknown) {
  const message = error instanceof Error ? `${error.message} @ ${error.stack ?? ""}` : String(error)
  if (mockTransport || !isHostAvailable()) return
  try {
    window.ipc!.postMessage(JSON.stringify({ cmd: "jserror", message }))
  } catch {
    // Nothing else to do; the window still logs to the WebView console.
  }
}

/**
 * Install the legacy-compatible global entry points the Rust host calls
 * (`window.__ff.state(...)` in the Control Center and
 * `window.__floating.state/mode/quick_closed/prefill` in the floating/quick
 * documents). This is the compatibility bridge required by §6: the typed
 * stores sit on top, while the host keeps its existing callback names.
 */
export function installSnapshotBridge(kind: "center" | "floating" | "quick", handlers: SnapshotHandlers) {
  if (typeof window === "undefined") return
  const state = (value: unknown) => {
    if (value && typeof value === "object") handlers.state(value as RawSnapshot)
  }
  if (kind === "center") {
    window.__ff = { state }
    return
  }
  const api = window.__floating ?? { state }
  api.state = state
  if (kind === "floating") api.mode = (view: string) => handlers.mode?.(view)
  api.quick_closed = () => handlers.quick_closed?.()
  api.revise = (id: string, revision: number) => handlers.revise?.(id, revision)
  api.prefill = (text: string) => handlers.prefill?.(text)
  window.__floating = api
  window.__floating_initial = kind === "quick" ? "quick" : "primary"
}

/** Preview only: attach the mock snapshot source to the installed bridge. */
export function subscribeMockSnapshot(listener: (raw: RawSnapshot) => void): () => void {
  if (!mockTransport) return () => {}
  return mockTransport.subscribe(listener)
}
