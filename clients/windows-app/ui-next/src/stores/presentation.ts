import { create } from "zustand"
import { adaptSnapshot, normalizePhase } from "@/bridge/adapter"
import type { PresentationState, RawSnapshot, TaskPhase } from "@/bridge/contracts"

export type PendingKind = "pause" | "resume" | "cancel" | "revise"

export interface PendingCommand {
  kind: PendingKind
  taskId: string
  revision: number
  sentAt: number
}

interface PresentationStore {
  raw: RawSnapshot | null
  state: PresentationState
  receivedAt: number
  detailsOpen: boolean
  /** Local revision applied flash (shown only after the host confirms). */
  revisionAppliedAt: number | null
  pending: PendingCommand | null
  applySnapshot(raw: RawSnapshot, opts?: { prefersDark?: boolean; languageOverride?: string }): void
  setDetailsOpen(open: boolean): void
  toggleDetails(): void
  beginPending(cmd: PendingCommand): void
  clearPending(): void
}

const prefersDark = () => {
  try {
    return typeof window !== "undefined" && !!window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
  } catch {
    return false
  }
}

const emptyState = (): PresentationState => adaptSnapshot({}, { prefersDark: prefersDark() })

function phaseAcked(kind: PendingKind, before: TaskPhase | undefined, after: TaskPhase | undefined): boolean {
  if (kind === "pause") return after === "paused" || after === "pausing"
  if (kind === "resume") return after === "running" || after === "queued" || after === "idle"
  if (kind === "cancel") return after === "stopping" || after === "cancelled" || after === "idle" || after == null
  return false
}

export const usePresentationStore = create<PresentationStore>((set, get) => ({
  raw: null,
  state: emptyState(),
  receivedAt: 0,
  detailsOpen: false,
  revisionAppliedAt: null,
  pending: null,
  applySnapshot(raw, opts) {
    const prev = get()
    const next = adaptSnapshot(raw, {
      prefersDark: opts?.prefersDark ?? prefersDark(),
      languageOverride: opts?.languageOverride,
    })
    let detailsOpen = prev.detailsOpen
    if (!next.task?.active) detailsOpen = false
    if (prev.state.task && next.task && prev.state.task.id !== next.task.id) detailsOpen = false

    let pending = prev.pending
    let revisionAppliedAt = prev.revisionAppliedAt
    if (pending) {
      const nextTask = next.task
      const sameTask = !!nextTask && nextTask.id === pending.taskId
      let acked = false
      if (pending.kind === "revise") {
        if (!sameTask) acked = true
        else if (nextTask.revision > pending.revision) {
          acked = true
          revisionAppliedAt = Date.now()
        }
      } else {
        const beforePhase = prev.state.task?.phase
        if (!sameTask) acked = true
        else if (phaseAcked(pending.kind, beforePhase, nextTask.phase)) acked = true
      }
      const newErrorNotice =
        next.notice?.kind === "error" &&
        next.notice.text !== prev.state.notice?.text
      if (acked || newErrorNotice) pending = null
    }
    if (next.connection === "disconnected") pending = null
    if (prev.state.sessionId !== next.sessionId) pending = null

    set({
      raw,
      state: next,
      receivedAt: Date.now(),
      detailsOpen,
      pending,
      revisionAppliedAt,
    })
  },
  setDetailsOpen(open) {
    set({ detailsOpen: open })
  },
  toggleDetails() {
    set((s) => ({ detailsOpen: !s.detailsOpen }))
  },
  beginPending(cmd) {
    set({ pending: cmd })
  },
  clearPending() {
    set({ pending: null })
  },
}))

/** Narrow selector helper used by components. */
export function usePresentation<T>(selector: (s: PresentationState) => T): T {
  return usePresentationStore((store) => selector(store.state))
}
