import { describe, expect, it } from "vitest"
import {
  adaptSnapshot,
  normalizeEntryStyle,
  normalizePhase,
  projectTranscripts,
  taskControlAllowed,
} from "@/bridge/adapter"
import { PREVIEW_STATES } from "@/fixtures/states"

const fixture = (id: string) => PREVIEW_STATES.find((s) => s.id === id)!.build({ theme: "light", language: "en" })

describe("adapter: phases, tasks and natural language", () => {
  it("maps backend phases to the V3.1 TaskPhase vocabulary", () => {
    expect(normalizePhase("running", false)).toBe("running")
    expect(normalizePhase("planning", false)).toBe("running")
    expect(normalizePhase("paused", false)).toBe("paused")
    expect(normalizePhase("waiting", true)).toBe("awaiting_confirmation")
    expect(normalizePhase("needs_approval", false)).toBe("awaiting_confirmation")
    expect(normalizePhase("queued", false)).toBe("queued")
    expect(normalizePhase("cancelling", false)).toBe("stopping")
    expect(normalizePhase("done", false)).toBe("completed")
    expect(normalizePhase("failed", false)).toBe("failed")
    expect(normalizePhase("stopped", false)).toBe("cancelled")
  })

  it("projects an active task with natural step text and real verified counts", () => {
    const state = adaptSnapshot(fixture("running"))
    expect(state.task?.active).toBe(true)
    expect(state.task?.title).toBe("Type hello in Notepad")
    expect(state.task?.phase).toBe("running")
    expect(state.task?.stepText).toBe("Checking the result")
    expect(state.task?.steps.map((s) => s.label)).toEqual([
      "Looking at the screen",
      "Doing the step",
      "Checking the result",
    ])
    expect(state.task?.verifiedCount).toBe(2)
    expect(state.task?.total).toBe(3)
    expect(state.task?.stepText).not.toMatch(/verify|act|observe/i)
    expect(state.connection).toBe("connected")
  })

  it("does not treat a finished run as active and keeps confirmation pending visible", () => {
    const done = adaptSnapshot(fixture("completed"))
    expect(done.task?.active ?? false).toBe(false)
    expect(done.notice?.kind).toBe("result")
    const waiting = adaptSnapshot(fixture("awaiting-confirm"))
    expect(waiting.task?.active).toBe(true)
    expect(waiting.task?.phase).toBe("awaiting_confirmation")
    expect(waiting.task?.awaitingConfirmation).toBe(true)
  })

  it("accepts B revision zero from the center desktop slice without carrying A revision one steps", () => {
    const old = fixture("running")
    const updated = adaptSnapshot({ ...old, task: undefined, desktop: {
      task: { id:"B", revision:0, title:"New task", phase:"running" }
    }})
    expect(updated.task).toMatchObject({id:"B", revision:0, title:"New task", steps:[], resultSummary:""})
    expect(updated.task?.verifiedCount).toBeUndefined()
  })

  it("gates controls by phase, capability and pause state", () => {
    const running = adaptSnapshot(fixture("running")).task!
    expect(taskControlAllowed(running, "pause")).toBe(true)
    expect(taskControlAllowed(running, "resume")).toBe(false)
    expect(taskControlAllowed(running, "cancel")).toBe(true)
    expect(taskControlAllowed(running, "revise")).toBe(true)
    const paused = adaptSnapshot(fixture("paused")).task!
    expect(taskControlAllowed(paused, "pause")).toBe(false)
    expect(taskControlAllowed(paused, "resume")).toBe(true)
    const queued = adaptSnapshot(fixture("queued")).task!
    expect(taskControlAllowed(queued, "pause")).toBe(false)
    expect(taskControlAllowed(queued, "cancel")).toBe(true)
  })

  it("counts other tasks and queued tasks without claiming parallel execution", () => {
    const state = adaptSnapshot(fixture("running"))
    expect(state.task?.othersCount).toBe(2)
    expect(state.task?.queuedCount).toBe(1)
    expect(state.task?.stepText).not.toMatch(/parallel/i)
  })
})

describe("adapter: transcripts, audio and privacy", () => {
  it("merges finals and partials by role/order; partials never enter history", () => {
    const merged = projectTranscripts([
      { role: "user", text: "open notepad", is_final: true },
      { role: "user", text: "type hel", is_final: false },
      { role: "user", text: "type hello", is_final: true },
      { role: "assistant", text: "working", is_final: false },
    ])
    expect(merged.history.map((x) => x.text)).toEqual(["open notepad", "type hello"])
    expect(merged.final?.text).toBe("type hello")
    expect(merged.partial?.text).toBe("working")
  })

  it("keeps capture and playback independent and reports real mic level only", () => {
    const barge = adaptSnapshot(fixture("bargein"))
    expect(barge.audio.captureActive).toBe(true)
    expect(barge.audio.playbackActive).toBe(true)
    expect(barge.audio.bargeIn).toBe(true)
    expect(barge.audio.level).toBeCloseTo(0.4)
    const idle = adaptSnapshot(fixture("idle-icon"))
    expect(idle.audio.captureActive).toBe(false)
    expect(idle.audio.playbackActive).toBe(false)
    expect(idle.audio.level).toBe(0)
    expect(idle.audio.phase).toBe("ready")
  })

  it("maps disconnected engine state and screen-share privacy", () => {
    const disc = adaptSnapshot(fixture("disconnected"))
    expect(disc.connection).toBe("disconnected")
    expect(disc.connectionDetail).toContain("Connection")
    const privacy = adaptSnapshot(fixture("privacy"))
    expect(privacy.screenActive).toBe(true)
    expect(privacy.screenScope).toBe("Notepad")
  })

  it("normalizes entry styles and resolves light/dark themes", () => {
    expect(normalizeEntryStyle("hidden")).toBe("bar")
    expect(normalizeEntryStyle("icon")).toBe("icon")
    expect(normalizeEntryStyle("tray")).toBe("tray")
    expect(normalizeEntryStyle(undefined)).toBe("icon")
    const dark = adaptSnapshot(fixture("appearance"), { prefersDark: true })
    expect(dark.theme).toBe("light")
    expect(dark.resolvedDark).toBe(false)
    const raw = fixture("appearance")
    raw.theme = "system"
    expect(adaptSnapshot(raw, { prefersDark: true }).resolvedDark).toBe(true)
    expect(adaptSnapshot(raw, { prefersDark: false }).resolvedDark).toBe(false)
  })
})
