import { create } from "zustand"
import { adaptSnapshot } from "@/bridge/adapter"
import type { PresentationState, RawSnapshot, TaskPhase } from "@/bridge/contracts"

export type PendingKind = "pause" | "resume" | "cancel" | "revise"

export interface PendingCommand {
  kind: PendingKind
  taskId: string
  revision: number
  sentAt: number
  commandId?: string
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
    const old = prev.raw
    if (old?.session_generation != null && raw.session_generation != null) {
      if (raw.session_generation < old.session_generation) return
      if (raw.session_generation === old.session_generation && old.snapshot_seq != null &&
          raw.snapshot_seq != null && raw.snapshot_seq < old.snapshot_seq) return
    }
    const next = adaptSnapshot(raw, {
      prefersDark: opts?.prefersDark ?? prefersDark(),
      languageOverride: opts?.languageOverride,
    })
    let detailsOpen = prev.detailsOpen
    if (!next.task?.active) detailsOpen = false
    if (prev.state.task && next.task && prev.state.task.id !== next.task.id) detailsOpen = false

    let pending = prev.pending
    let revisionAppliedAt = prev.revisionAppliedAt
    const changed = prev.state.sessionId !== next.sessionId || prev.state.task?.id !== next.task?.id
    if (changed || !next.task?.active) {
      pending = null
      revisionAppliedAt = null
    }
    if (pending && !pending.commandId) {
      // Pre-v3.3 transport only. A revision number alone never proves adoption.
      if (phaseAcked(pending.kind, prev.state.task?.phase, next.task?.phase) ||
          next.connection === "disconnected" ||
          (next.notice?.kind === "error" && next.notice.text !== prev.state.notice?.text)) pending = null
    }
    const receipts = raw.command_receipts ?? []
    const local = pending?.commandId && receipts.find(r => r.command_id === pending?.commandId)
    if (local && !["sending", "received", "applying", "unknown"].includes(local.outcome)) pending = null
    if (next.task?.active) {
      const controls = receipts.filter(r => r.task_id === next.task?.id &&
        ["pause", "resume", "cancel", "revise"].includes(r.intent))
      const latest = controls.at(-1)
      const previous = old?.command_receipts?.find(r => r.command_id === latest?.command_id)
      if (!changed && latest?.intent === "revise" && latest.outcome === "applied" &&
          latest.revision === next.task.revision && next.task.phase !== "stopping" &&
          (previous?.outcome !== "applied" || prev.state.task?.revision !== latest.revision)) {
        // The receipt may arrive before its matching task snapshot. Flash once
        // when both agree, regardless of which reached this WebView first.
        revisionAppliedAt = Date.now()
      }
      const awaitingRevision = latest?.intent === "revise" && latest.outcome === "applied" &&
        latest.revision != null && latest.revision > next.task.revision
      if (latest && (awaitingRevision || ["sending", "received", "applying", "unknown"].includes(latest.outcome)) &&
          (!pending || latest.intent === "cancel")) {
        pending = { kind: latest.intent as PendingKind, taskId: next.task.id,
          revision: latest.revision ?? next.task.revision, sentAt: Date.now(), commandId: latest.command_id }
      }
      if (pending || next.task.phase === "stopping" || latest?.revision !== next.task.revision || latest.outcome !== "applied" || latest.intent !== "revise") revisionAppliedAt = null
    }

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
