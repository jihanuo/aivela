import { beforeEach, describe, expect, it } from "vitest"
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { CommandBar } from "@/components/quick/CommandBar"
import { setMockTransport } from "@/bridge/ipc"
import type { HostCommand } from "@/bridge/contracts"
import { usePresentationStore } from "@/stores/presentation"
import { PREVIEW_STATES } from "@/fixtures/states"

const build = (id: string) => PREVIEW_STATES.find((s) => s.id === id)!.build({ theme: "light", language: "en" })
let sent: HostCommand[] = []

function modern(id = "task-1", revision = 1) {
  const raw = build("running-listening")
  return { ...raw, session_generation: 1, task: { ...raw.task!, id, revision },
    capabilities: { ...raw.capabilities, explicit_enqueue_v1: true, command_receipts_v1: true }}
}
function push(raw: ReturnType<typeof build>) {
  act(() => usePresentationStore.getState().applySnapshot(raw))
}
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
    push(modern())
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
      expect.objectContaining({ cmd: "revise", task_id: "task-1", revision: 1, instruction: "Use English instead", command_id: expect.any(String) }),
    ])
    const command = sent.find(c => c.cmd === "revise")!
    push({...modern("task-1",2),command_receipts:[{command_id:command.command_id, intent:"revise", task_id:"task-1", revision:2, outcome:"applied"}]})
    fireEvent.click(screen.getByTestId("queue-toggle"))
    expect(toggle.getAttribute("aria-pressed")).toBe("false")
    fireEvent.change(ta, { target: { value: "Open Calculator" } })
    await waitFor(() => expect(send.disabled).toBe(false))
    fireEvent.keyDown(ta, { key: "Enter", code: "Enter" })
    expect(sent.filter(c => c.cmd === "enqueue")).toEqual([expect.objectContaining({cmd:"enqueue", text:"Open Calculator", session_generation:1})])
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

describe("V3.3 explicit destination and command ownership", () => {
  function draft(text = "只保留华东") {
    push(modern())
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: text } })
    return ta
  }
  const enter = (el: HTMLElement) => fireEvent.keyDown(el, {key:"Enter", code:"Enter"})
  const writes = () => sent.filter(c => ["submit","enqueue","revise"].includes(c.cmd))

  it.each([["task-B",1], ["task-1",2]] as const)("blocks changed identity %s revision %i", (id, revision) => {
    const ta = draft()
    push(modern(id, revision))
    enter(ta)
    expect(ta.value).toBe("只保留华东")
    expect(screen.getByTestId("send-button")).toBeDisabled()
    expect(writes()).toHaveLength(0)
    fireEvent.click(screen.getByText("Use current target"))
    expect(writes()).toHaveLength(0)
    enter(ta)
    expect(writes()).toMatchObject([{cmd:"revise",task_id:id,revision}])
  })

  it("keeps a draft blocked when A ends instead of submitting a new task", () => {
    const ta = draft()
    push({...build("idle-icon"), session_generation:1})
    enter(ta)
    expect(writes()).toHaveLength(0)
    expect(ta.value).toBe("只保留华东")
  })

  it("cannot turn pending revisions into submit even if selection was toggled", () => {
    const ta = draft()
    fireEvent.click(screen.getByTestId("queue-toggle"))
    fireEvent.click(screen.getByTestId("steer-toggle"))
    enter(ta)
    enter(ta)
    push(modern("task-1",2))
    enter(ta)
    expect(writes()).toMatchObject([{cmd:"revise"}])
    expect(ta.readOnly).toBe(true)
    const cmd = writes()[0]
    if (cmd.cmd !== "revise") throw Error("wrong operation")
    push({...modern(), command_receipts:[{command_id:cmd.command_id, task_id:"task-1", intent:"revise",outcome:"rejected"}]})
    expect(ta.readOnly).toBe(false)
    expect(ta.value).toBe("只保留华东")
  })

  it("ignores stale snapshot sequences and keeps a read-only query local", () => {
    const ta = draft()
    push({...modern(),snapshot_seq:12})
    push({...modern("other"),snapshot_seq:3})
    fireEvent.click(screen.getByTestId("command-progress"))
    expect(ta.value).toBe("只保留华东")
    expect(writes()).toHaveLength(0)
    enter(ta)
    expect(writes()).toMatchObject([{cmd:"revise",task_id:"task-1"}])
  })

  it("keeps the operation unavailable with legacy capabilities", () => {
    apply("running")
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea")
    fireEvent.change(ta, { target:{value:"请修改"} })
    enter(ta)
    expect(writes()).toHaveLength(0)
    expect(screen.getByTestId("mic-button")).toBeDisabled()
  })

  it("cancels rather than finalizing a keyboard recording on lost focus", () => {
    render(<CommandBar />)
    const mic = screen.getByTestId("mic-button")
    fireEvent.keyDown(mic, {code:"Space"})
    fireEvent.keyDown(mic, {code:"Space",repeat:true})
    fireEvent.blur(mic)
    fireEvent.keyUp(mic, {code:"Space"})
    expect(sent.filter(c => c.cmd.startsWith("ptt"))).toEqual([{cmd:"ptt_start"},{cmd:"ptt_cancel"}])
  })

  it("does not send on repeated Enter and limits text by Unicode characters", () => {
    const ta = draft("😀".repeat(4000))
    fireEvent.keyDown(ta, {key:"Enter",repeat:true})
    expect(screen.getByTestId("send-button")).not.toBeDisabled()
    fireEvent.change(ta,{target:{value:"😀".repeat(4001)}})
    enter(ta)
    expect(writes()).toHaveLength(0)
    expect(screen.getByTestId("send-button")).toBeDisabled()
  })
})

describe("V3.3 reconnect and race checks", () => {
  it("preserves a local draft when the first session becomes available", () => {
    push({...build("idle-icon"), session_generation:0})
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    fireEvent.change(ta,{target:{value:"独立请求"}})
    push(modern())
    expect(ta.value).toBe("独立请求")
    fireEvent.keyDown(ta,{key:"Enter"})
    expect(sent.filter(c => c.cmd === "enqueue")).toMatchObject([{text:"独立请求",session_generation:1}])
  })

  it("keeps unknown deliveries read-only until a matching receipt, without replay", () => {
    push(modern())
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    fireEvent.change(ta,{target:{value:"只保留华东"}})
    fireEvent.keyDown(ta,{key:"Enter"})
    const cmd = sent.find(c=>c.cmd==="revise")!
    const r = {command_id:cmd.command_id, task_id:"task-1", intent:"revise"}
    push({...modern(), command_receipts:[{...r, outcome:"unknown"}]})
    expect(ta.readOnly).toBe(true)
    push({...modern(), command_receipts:[{...r, intent:"pause", outcome:"applied"}]})
    expect(ta.readOnly).toBe(true)
    fireEvent.keyDown(ta,{key:"Enter"})
    expect(sent.filter(c => c.cmd==="revise")).toHaveLength(1)
    push({...modern(),command_receipts:[{...r, outcome:"applied", revision:2}]})
    expect(ta.readOnly).toBe(true)
    expect(ta.value).not.toBe("")
    push({...modern("task-1",2),command_receipts:[{...r, outcome:"applied", revision:2}]})
    expect(ta.value).toBe("")
  })

  it("keeps unsent text when IPC delivery fails synchronously", () => {
    push(modern())
    setMockTransport(null)
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    fireEvent.change(ta,{target:{value:"需要保留"}})
    fireEvent.keyDown(ta,{key:"Enter"})
    expect(ta.value).toBe("需要保留")
    expect(ta.readOnly).toBe(false)
    expect(usePresentationStore.getState().pending).toBeNull()
  })

  it("rejects retargeting under 100 deterministic snapshot interleavings", () => {
    push(modern())
    render(<CommandBar />)
    const ta = screen.getByTestId("command-textarea") as HTMLTextAreaElement
    let seed = 33
    for (let i=1;i<=100;i++) {
      seed = (Math.imul(seed,1664525)+1013904223) >>> 0
      const task = "original-" + i
      push({...modern(task),snapshot_seq:i*4})
      fireEvent.change(ta,{target:{value:"draft-"+i}})
      push({...modern(seed%2 ? "replacement" : task,2),snapshot_seq:i*4+2})
      if (seed%3) push({...modern(task),snapshot_seq:i*4+1})
      fireEvent.keyDown(ta,{key:"Enter"})
      expect(ta.value).toBe("draft-"+i)
      fireEvent.change(ta,{target:{value:""}})
    }
    expect(sent.filter(c=>["revise","submit","enqueue"].includes(c.cmd))).toHaveLength(0)
  }, 30000)
})
