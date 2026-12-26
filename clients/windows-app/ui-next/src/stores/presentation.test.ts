import { beforeEach, describe, expect, it } from "vitest"
import { usePresentationStore } from "@/stores/presentation"
import { PREVIEW_STATES } from "@/fixtures/states"

const build = (id: string) => PREVIEW_STATES.find((s) => s.id === id)!.build({ theme: "light", language: "en" })
const snap = (id: string, mutate?: (raw: ReturnType<typeof build>) => void) => {
  const raw = build(id)
  mutate?.(raw)
  return raw
}

beforeEach(() => {
  usePresentationStore.setState({
    raw: null,
    receivedAt: 0,
    detailsOpen: false,
    pending: null,
    revisionAppliedAt: null,
  })
  usePresentationStore.getState().applySnapshot(build("idle-icon"), { prefersDark: false })
})

describe("presentation store: pending commands only clear on real receipts", () => {
  it("keeps a pending pause until the snapshot shows pausing/paused", () => {
    const store = usePresentationStore.getState()
    store.applySnapshot(snap("running"), { prefersDark: false })
    store.beginPending({ kind: "pause", taskId: "task-1", revision: 1, sentAt: Date.now() })
    expect(usePresentationStore.getState().pending?.kind).toBe("pause")
    // Unchanged snapshot (e.g. unrelated event) must not fake an acknowledgement.
    usePresentationStore.getState().applySnapshot(snap("running"), { prefersDark: false })
    expect(usePresentationStore.getState().pending?.kind).toBe("pause")
    usePresentationStore.getState().applySnapshot(snap("paused"), { prefersDark: false })
    expect(usePresentationStore.getState().pending).toBeNull()
  })

  it("shows revise applied only after the explicit receipt for the new version", () => {
    usePresentationStore.getState().applySnapshot(snap("running"), { prefersDark: false })
    usePresentationStore.getState().beginPending({ kind: "revise", taskId: "task-1", revision: 1, sentAt: Date.now(), commandId: "r1" })
    usePresentationStore.getState().applySnapshot(snap("running"), { prefersDark: false })
    expect(usePresentationStore.getState().pending?.kind).toBe("revise")
    expect(usePresentationStore.getState().revisionAppliedAt).toBeNull()

    usePresentationStore.getState().applySnapshot(
      snap("running", (raw) => {
        raw.task = { ...raw.task!, revision: 2 }
        if (raw.run) raw.run = { ...raw.run, revision: 2 }
      }),
      { prefersDark: false },
    )
    expect(usePresentationStore.getState().revisionAppliedAt).toBeNull()
    expect(usePresentationStore.getState().pending?.kind).toBe("revise")
    const last = usePresentationStore.getState().raw!
    usePresentationStore.getState().applySnapshot({...last, command_receipts: [
      {command_id:"r1", intent:"revise", task_id:"task-1", outcome:"applied", revision:2}
    ]})
    expect(usePresentationStore.getState().pending).toBeNull()
    expect(usePresentationStore.getState().revisionAppliedAt).not.toBeNull()
  })

  it("clears pending commands on disconnect and never replays them on reconnect", () => {
    usePresentationStore.getState().applySnapshot(snap("running"), { prefersDark: false })
    usePresentationStore.getState().beginPending({ kind: "cancel", taskId: "task-1", revision: 1, sentAt: Date.now() })
    usePresentationStore.getState().applySnapshot(snap("disconnected"), { prefersDark: false })
    expect(usePresentationStore.getState().pending).toBeNull()
    usePresentationStore.getState().applySnapshot(snap("running"), { prefersDark: false })
    expect(usePresentationStore.getState().pending).toBeNull()
  })

  it("closes task details when the task ends or is replaced", () => {
    usePresentationStore.getState().applySnapshot(snap("running"), { prefersDark: false })
    usePresentationStore.getState().setDetailsOpen(true)
    expect(usePresentationStore.getState().detailsOpen).toBe(true)
    usePresentationStore.getState().applySnapshot(snap("completed"), { prefersDark: false })
    expect(usePresentationStore.getState().detailsOpen).toBe(false)
    usePresentationStore.getState().applySnapshot(snap("running"), { prefersDark: false })
    usePresentationStore.getState().setDetailsOpen(true)
    usePresentationStore.getState().applySnapshot(snap("queued"), { prefersDark: false })
    expect(usePresentationStore.getState().detailsOpen).toBe(false)
  })

  it("clears pending when the host reports an error for the command", () => {
    usePresentationStore.getState().applySnapshot(snap("running"), { prefersDark: false })
    usePresentationStore.getState().beginPending({ kind: "revise", taskId: "task-1", revision: 1, sentAt: Date.now() })
    usePresentationStore.getState().applySnapshot(
      snap("running", (raw) => {
        raw.notice = { kind: "error", text: "Revision refused: stale revision", code: "stale" }
      }),
      { prefersDark: false },
    )
    expect(usePresentationStore.getState().pending).toBeNull()
  })

  it("waits for the matching task revision if applied arrives first, then flashes just once", () => {
    const { applySnapshot } = usePresentationStore.getState()
    const first = snap("running")
    applySnapshot(first)
    first.command_receipts = [{command_id:"early", intent:"revise", task_id:"task-1", revision:2, outcome:"applied"}]
    applySnapshot({ ...first })
    expect(usePresentationStore.getState().revisionAppliedAt).toBeNull()
    const merged = {...first, task:{...first.task!, revision:2}}
    applySnapshot(merged)
    expect(usePresentationStore.getState().revisionAppliedAt).not.toBeNull()
    usePresentationStore.setState({ revisionAppliedAt: 1 })
    applySnapshot({...merged})
    expect(usePresentationStore.getState().revisionAppliedAt).toBe(1)
    applySnapshot({...merged, task:{...merged.task, id:"B", revision:0}})
    expect(usePresentationStore.getState().revisionAppliedAt).toBeNull()
  })
})
