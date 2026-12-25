import { beforeEach, describe, expect, it } from "vitest"
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { CommandBar } from "@/components/quick/CommandBar"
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
  setMockTransport({
    send: (cmd) => sent.push(cmd),
    subscribe: () => () => {},
  })
  apply("input-empty")
})

describe("CommandBar (quick window)", () => {
  it("submits trimmed text with Enter and via the send button", async () => {
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    const send = screen.getByTestId("send-button") as HTMLButtonElement
    expect(send.disabled).toBe(true)
    fireEvent.change(ta, { target: { value: "  Open Notepad  " } })
    await waitFor(() => expect(send.disabled).toBe(false))
    fireEvent.keyDown(ta, { key: "Enter", code: "Enter" })
    expect(sent.filter((c) => c.cmd === "submit")).toEqual([{ cmd: "submit", text: "Open Notepad" }])
    expect(ta.value).toBe("")
    fireEvent.change(ta, { target: { value: "Second request" } })
    await waitFor(() => expect(send.disabled).toBe(false))
    fireEvent.click(send)
    expect(sent.filter((c) => c.cmd === "submit")).toHaveLength(2)
    expect(sent.filter((c) => c.cmd === "submit")[1]).toEqual({ cmd: "submit", text: "Second request" })
  })

  it("does not submit on Shift+Enter and keeps the newline intent", async () => {
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: "line one" } })
    fireEvent.keyDown(ta, { key: "Enter", code: "Enter", shiftKey: true })
    expect(sent.filter((c) => c.cmd === "submit")).toHaveLength(0)
  })

  it("never submits while a Chinese IME composition is active", async () => {
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: "nihao" } })
    fireEvent.compositionStart(ta)
    // IME commit Enter arrives with keyCode 229 / isComposing.
    fireEvent.keyDown(ta, { key: "Enter", code: "Enter", keyCode: 229 })
    expect(sent.filter((c) => c.cmd === "submit")).toHaveLength(0)
    fireEvent.compositionEnd(ta)
    fireEvent.keyDown(ta, { key: "Enter", code: "Enter" })
    expect(sent.filter((c) => c.cmd === "submit")).toEqual([{ cmd: "submit", text: "nihao" }])
  })

  it("opens the secondary scope/mode menu, lists apps, and closes it before Esc hides the bar", async () => {
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    fireEvent.click(screen.getByTestId("scope-button"))
    expect(screen.getByTestId("scope-panel")).toBeInTheDocument()
    expect(screen.getByText("notepad.exe")).toBeInTheDocument()
    fireEvent.click(screen.getByText("notepad.exe"))
    expect(sent.some((c) => c.cmd === "set_private" && c.app === "notepad.exe")).toBe(true)
    await waitFor(() => expect(screen.queryByTestId("scope-panel")).not.toBeInTheDocument())
    fireEvent.click(screen.getByTestId("scope-button"))
    fireEvent.click(screen.getByText("In-app"))
    expect(sent.some((c) => c.cmd === "set_mode" && c.mode === "background")).toBe(true)
    await waitFor(() => expect(document.querySelector('[data-testid="scope-panel"]')).not.toBeInTheDocument())
    fireEvent.click(screen.getByTestId("scope-button"))
    expect(screen.getByTestId("scope-panel")).toBeInTheDocument()
    fireEvent.keyDown(ta, { key: "Escape" })
    await waitFor(() => expect(document.querySelector('[data-testid="scope-panel"]')).not.toBeInTheDocument())
    expect(sent.some((c) => c.cmd === "hide_quick")).toBe(false)
    fireEvent.keyDown(ta, { key: "Escape" })
    expect(sent.some((c) => c.cmd === "hide_quick")).toBe(true)
  })

  it("disables Control PC mode until consent exists", () => {
    render(<CommandBar />)
    fireEvent.click(screen.getByTestId("scope-button"))
    const drive = screen.getByText("Control PC").closest("button") as HTMLButtonElement
    expect(drive.disabled).toBe(true)
    fireEvent.click(drive)
    expect(sent.some((c) => c.cmd === "set_mode" && c.mode === "drive")).toBe(false)
  })

  it("shows real recording/privacy indicators and disables sending when disconnected", () => {
    apply("running-listening")
    const { unmount } = render(<CommandBar />)
    expect(screen.getByTestId("privacy-mic-indicator")).toBeInTheDocument()
    expect(screen.getByTestId("voice-waveform").getAttribute("data-real-level")).toBe("true")
    unmount()
    apply("disconnected")
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    expect(ta).toBeDisabled()
    expect(ta.placeholder).toBe("Reconnect to send a request")
    expect(screen.getByTestId("send-button")).toBeDisabled()
  })

  it("steers the running task by default and queues a separate task when flipped", async () => {
    apply("running-listening")
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    const send = screen.getByTestId("send-button") as HTMLButtonElement
    const toggle = screen.getByTestId("steer-toggle")
    expect(screen.getByTestId("command-task-chip").textContent).toContain("Type hello in Notepad")
    expect(toggle.getAttribute("aria-pressed")).toBe("true")
    fireEvent.change(ta, { target: { value: "Use English instead" } })
    await waitFor(() => expect(send.disabled).toBe(false))
    fireEvent.keyDown(ta, { key: "Enter", code: "Enter" })
    expect(sent.filter((c) => c.cmd === "submit")).toHaveLength(0)
    expect(sent.filter((c) => c.cmd === "revise")).toEqual([
      { cmd: "revise", task_id: "task-1", revision: expect.any(Number), instruction: "Use English instead" },
    ])
    fireEvent.click(toggle)
    expect(toggle.getAttribute("aria-pressed")).toBe("false")
    fireEvent.change(ta, { target: { value: "Open Calculator" } })
    await waitFor(() => expect(send.disabled).toBe(false))
    fireEvent.keyDown(ta, { key: "Enter", code: "Enter" })
    expect(sent.filter((c) => c.cmd === "submit")).toEqual([{ cmd: "submit", text: "Open Calculator" }])
  })

  it("offers a stop control for the running task and sends cancel for it", () => {
    apply("running-listening")
    render(<CommandBar />)
    fireEvent.click(screen.getByTestId("command-stop"))
    expect(sent.filter((c) => c.cmd === "cancel")).toEqual([
      { cmd: "cancel", task_id: "task-1", revision: expect.any(Number) },
    ])
  })

  it("has no steer toggle or stop control while idle", () => {
    render(<CommandBar />)
    expect(screen.queryByTestId("steer-toggle")).not.toBeInTheDocument()
    expect(screen.queryByTestId("command-stop")).not.toBeInTheDocument()
    expect(screen.queryByTestId("command-task-chip")).not.toBeInTheDocument()
  })
})
