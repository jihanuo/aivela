import { beforeEach, describe, expect, it } from "vitest"
import { fireEvent, render, screen } from "@testing-library/react"
import { FloatingApp } from "@/components/floating/FloatingApp"
import { setMockTransport } from "@/bridge/ipc"
import type { HostCommand } from "@/bridge/contracts"
import { usePresentationStore } from "@/stores/presentation"
import { PREVIEW_STATES } from "@/fixtures/states"

const build = (id: string) => PREVIEW_STATES.find((s) => s.id === id)!.build({ theme: "light", language: "en" })
let sent: HostCommand[] = []

function apply(id: string) {
  usePresentationStore.getState().applySnapshot(build(id), { prefersDark: false, languageOverride: "en" })
}

beforeEach(() => {
  sent = []
  setMockTransport({ send: (cmd) => sent.push(cmd), subscribe: () => () => {} })
  apply("idle-icon")
})

describe("Real-time task surface", () => {
  it("starts only with a bound source and can end Live without cancelling the task", () => {
    const raw = build("running")
    const store = usePresentationStore.getState()
    store.applySnapshot({...raw, live_available:true, mic_available:true})
    render(<FloatingApp />)
    expect(screen.queryByTestId("task-live")).toBeNull()
    apply("running")
    const caps = {...raw.capabilities, bound_live_available:true}
    store.applySnapshot({...raw, capabilities:caps, live_available:true, mic_available:true})
    return screen.findByTestId("task-live").then(button => {
      fireEvent.click(button)
      expect(sent).toContainEqual({cmd:"live", on:true})
    })
  })

  it("keeps the action and stop control while the microphone is live", () => {
    const raw = build("running")
    usePresentationStore.getState().applySnapshot({...raw, mic_level:0.5, live:{on:true, provider:"demo", error:null}})
    render(<FloatingApp />)
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("Checking the result")
    expect(screen.getByTestId("voice-waveform")).toHaveAttribute("data-real-level", "true")
    fireEvent.click(screen.getByTestId("task-live"))
    expect(sent).toContainEqual({cmd:"live", on:false})
    expect(sent.some(cmd => cmd.cmd === "cancel")).toBe(false)
    expect(screen.getByTestId("task-stop")).toBeEnabled()
  })

  it("keeps an unresolved writer blocked after takeover", () => {
    const raw = build("paused")
    usePresentationStore.getState().applySnapshot({...raw, voice:{phase:"idle", hold:"in_flight", pause_reasons:["user_takeover"]}})
    render(<FloatingApp />)
    expect(screen.getByTestId("task-capsule")).toHaveAttribute("data-mode","review")
    expect(screen.getByTestId("task-pause")).toBeDisabled()
    expect(screen.getByTestId("task-stop")).toBeEnabled()
  })
})

describe("FloatingApp — Idle Anchor and entry variants", () => {
  it("renders the sail Idle Anchor by default and opens the command bar on click", () => {
    render(<FloatingApp />)
    const anchor = screen.getByTestId("idle-anchor")
    expect(anchor).toHaveAttribute("aria-label", "Open command bar")
    fireEvent.click(anchor)
    expect(sent.some((c) => c.cmd === "open_quick")).toBe(true)
  })

  it("renders the compact bar variant with push-to-talk and hides completely for tray-only", () => {
    apply("idle-bar")
    const { unmount } = render(<FloatingApp />)
    expect(screen.getByTestId("idle-bar")).toBeInTheDocument()
    const mic = screen.getByLabelText("Hold to talk")
    Object.defineProperty(mic, "setPointerCapture", { value: () => {} })
    fireEvent.pointerDown(mic)
    fireEvent.pointerUp(mic)
    expect(sent.some((c) => c.cmd === "ptt_start")).toBe(true)
    expect(sent.some((c) => c.cmd === "ptt_stop")).toBe(true)
    unmount()
    apply("hidden")
    const { container } = render(<FloatingApp />)
    expect(container.querySelector('[data-testid="floating-stage"]')?.children.length).toBe(0)
  })
})

describe("FloatingApp — Task Capsule, details and controls", () => {
  it("shows the task title, natural step and sends pause with id/revision", () => {
    apply("running")
    render(<FloatingApp />)
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("Type hello in Notepad")
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("Checking the result")
    fireEvent.click(screen.getByTestId("task-pause"))
    expect(sent.find((c) => c.cmd === "pause")).toEqual({ cmd: "pause", task_id: "task-1", revision: 1 })
    expect(usePresentationStore.getState().pending?.kind).toBe("pause")
    expect((screen.getByTestId("task-pause") as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByTestId("task-stop") as HTMLButtonElement).disabled).toBe(false)
  })

  it("shows Resume when paused and Stop sends cancel", () => {
    apply("paused")
    render(<FloatingApp />)
    expect(screen.getByTestId("task-pause")).toHaveAttribute("aria-label", "Resume")
    fireEvent.click(screen.getByTestId("task-stop"))
    expect(sent.find((c) => c.cmd === "cancel")).toEqual({ cmd: "cancel", task_id: "task-1", revision: 1 })
  })

  it("expands details with natural steps, hides raw operations, and offers Revise via the command bar", () => {
    const raw = build("details")
    usePresentationStore.getState().applySnapshot({...raw, session_generation: 1, capabilities:{...raw.capabilities, command_receipts_v1:true}})
    usePresentationStore.getState().setDetailsOpen(true)
    render(<FloatingApp />)
    const details = screen.getByTestId("task-details")
    expect(details).toHaveTextContent("Looking at the screen")
    expect(details).toHaveTextContent("Doing the step")
    expect(details).toHaveTextContent("Checking the result")
    expect(details).not.toHaveTextContent("observe:count")
    expect(details).not.toHaveTextContent("act:type")
    fireEvent.click(screen.getByRole("button", { name: /Revise/ }))
    expect(sent.some((c) => c.cmd === "open_quick")).toBe(true)
    expect((screen.getByTestId("task-capsule"))).toBeInTheDocument()
  })

  it("shows queued and awaiting-confirmation states without claiming progress", () => {
    apply("queued")
    const { unmount } = render(<FloatingApp />)
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("Queued")
    unmount()
    apply("awaiting-confirm")
    render(<FloatingApp />)
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("Waiting for your approval")
  })

  it("keeps listening/transcribing and Interrupted visible alongside the task without changing task state", () => {
    apply("bargein")
    render(<FloatingApp />)
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("Interrupted")
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("Type hello in Notepad")
    expect(screen.getByTestId("subtitle-partial")).toHaveTextContent("先停一下，改用 C 列")
    expect(screen.getByTestId("subtitle-final")).toHaveTextContent("正在为你填写表格…")
  })

  it("disables controls while disconnected", () => {
    apply("running")
    usePresentationStore.getState().applySnapshot(
      { ...build("running"), brain: { ...build("running").brain, state: "error" }, brain_error: "lost", session: { phase: "error", detail: "lost" }, session_phase: "error" },
      { prefersDark: false, languageOverride: "en" },
    )
    render(<FloatingApp />)
    expect(screen.getByTestId("task-pause")).toBeDisabled()
    expect(screen.getByTestId("task-stop")).toBeDisabled()
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("Disconnected")
  })
})

describe("FloatingApp — results, errors, subtitles and voice", () => {
  it("shows the result card with receipt, use-again and close actions", () => {
    apply("completed")
    render(<FloatingApp />)
    expect(screen.getByTestId("result-card")).toHaveTextContent("Typed hello in Notepad and verified the text.")
    fireEvent.click(screen.getByRole("button", { name: /View receipt/ }))
    expect(sent.some((c) => c.cmd === "open_history")).toBe(true)
    fireEvent.click(screen.getByRole("button", { name: /Use again/ }))
    expect(sent.find((c) => c.cmd === "prefill_input")).toEqual({ cmd: "prefill_input", text: "Type hello in Notepad" })
    fireEvent.click(screen.getByRole("button", { name: /^Close$/ }))
    expect(sent.some((c) => c.cmd === "dismiss_notice")).toBe(true)
  })

  it("shows an error card with recovery actions and keeps it alongside an active task", () => {
    apply("error")
    const { unmount } = render(<FloatingApp />)
    expect(screen.getByTestId("error-card")).toHaveTextContent("Could not find the Save button")
    fireEvent.click(screen.getByRole("button", { name: /Open settings/ }))
    expect(sent.some((c) => c.cmd === "open_settings")).toBe(true)
    unmount()
    apply("revise-failed")
    render(<FloatingApp />)
    expect(screen.getByTestId("error-card")).toHaveTextContent("The task changed before your revision arrived")
    expect(screen.getByTestId("task-capsule")).toBeInTheDocument()
  })

  it("renders partial and final captions separately and hides the strip when transcripts are empty", () => {
    apply("partial")
    const { unmount } = render(<FloatingApp />)
    expect(screen.getByTestId("subtitle-partial")).toHaveTextContent("帮我把记事本里的内容保存")
    expect(screen.queryByTestId("subtitle-final")).not.toBeInTheDocument()
    unmount()
    apply("final")
    render(<FloatingApp />)
    expect(screen.getByTestId("subtitle-final")).toHaveTextContent("帮我把记事本里的内容保存为报告")
    expect(screen.getByTestId("idle-anchor")).toBeInTheDocument()
  })

  it("uses a static waveform when no real level is available and real levels otherwise", () => {
    apply("listening")
    const { unmount } = render(<FloatingApp />)
    expect(screen.getByTestId("voice-capsule")).toHaveTextContent("Listening…")
    expect(screen.getByTestId("voice-waveform").getAttribute("data-real-level")).toBe("true")
    unmount()
    const raw = build("listening")
    raw.mic_level = 0
    usePresentationStore.getState().applySnapshot(raw, { prefersDark: false, languageOverride: "en" })
    render(<FloatingApp />)
    expect(screen.getByTestId("voice-waveform").getAttribute("data-real-level")).toBe("false")
  })
})
