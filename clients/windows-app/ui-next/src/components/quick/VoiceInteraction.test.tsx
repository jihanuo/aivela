import { beforeEach, describe, expect, it, vi } from "vitest"
import { act, fireEvent, render, screen } from "@testing-library/react"
import { CommandBar } from "./CommandBar"
import { Practice } from "@/components/center/Practice"
import { VoiceDiagnostics } from "@/components/center/VoiceDiagnostics"
import { FloatingApp } from "@/components/floating/FloatingApp"
import { usePresentationStore } from "@/stores/presentation"
import { setMockTransport } from "@/bridge/ipc"
import type { HostCommand, RawSnapshot, VoiceTurn } from "@/bridge/contracts"

let sent:HostCommand[] = []
const base:RawSnapshot = {
  language:"zh-CN", session_generation:4, effective_mode:"dry-run", mic_available:true,
  task:{id:"A",title:"整理月报",revision:0,phase:"running"},
  capabilities:{bound_ptt_v1:true,write_hold_v1:true,explicit_enqueue_v1:true,
    command_receipts_v1:true,revise:true,cancel:true,pause:true},
  voice:{phase:"idle",devices:[]}
}
function push(raw:RawSnapshot) {
  act(()=>usePresentationStore.getState().applySnapshot(raw))
}
function turn(voice:Partial<VoiceTurn>, rest:Partial<RawSnapshot>={}) {
  push({...base,voice:{phase:"recording",utterance_id:"one",task_id:"A",revision:0,...voice},...rest})
}
function writes() {return sent.filter(c=>["revise","enqueue","submit","ptt_stop"].includes(c.cmd))}
beforeEach(()=>{
  sent=[]
  setMockTransport({send:cmd=>sent.push(cmd),subscribe:()=>()=>{}})
  usePresentationStore.setState({raw:null,pending:null})
  push(base)
})

describe("V3.4 bound push to talk",()=>{
  it("binds exactly once at Space down, waits for actual hold and cancels on Escape",()=>{
    render(<CommandBar />)
    const mic=screen.getByTestId("mic-button")
    fireEvent.keyDown(mic,{code:"Space"})
    fireEvent.keyDown(mic,{code:"Space",repeat:true})
    expect(sent.filter(c=>c.cmd==="ptt_start")).toEqual([{cmd:"ptt_start",surface:"quick",session_generation:4,
      intent:"revise",draft:false,task_id:"A",revision:0}])
    expect(screen.queryByTestId("privacy-mic-indicator")).toBeNull()
    turn({phase:"binding",hold:"pending"})
    expect(screen.getByText("正在暂停下一步…")).toBeVisible()
    expect(screen.queryByText("在听，下一步已暂停")).toBeNull()
    turn({hold:"blocked"})
    expect(screen.getByText("在听，下一步已暂停")).toBeVisible()
    fireEvent.keyDown(window,{key:"Escape"})
    fireEvent.keyUp(mic,{code:"Space"})
    expect(sent.filter(c=>c.cmd==="ptt_cancel")).toEqual([{cmd:"ptt_cancel",surface:"quick"}])
    expect(writes()).toEqual([])
  })
  it("does not send an original draft or partial, lets the user append a final once",()=>{
    render(<CommandBar />)
    const field=screen.getByTestId("command-textarea")
    fireEvent.change(field,{target:{value:"调整金额"}})
    expect(sent.at(-1)).toMatchObject({cmd:"voice_context",draft:true,task_id:"A"})
    turn({partial:"两百",anchor_label:"月报 · 华东 · C7",app_label:"Excel"})
    fireEvent.keyDown(field,{key:"Enter"})
    expect(field).toHaveValue("调整金额")
    const final={phase:"draft" as const,final:"改成三百",anchor_label:"月报 · 华东 · C7"}
    turn(final)
    fireEvent.click(screen.getByText("追加到草稿"))
    turn(final)
    expect(screen.queryByTestId("voice-review")).toBeNull()
    expect(field).toHaveValue("调整金额\n改成三百")
    expect(sent.filter(c=>c.cmd==="voice_dismiss")).toEqual([{cmd:"voice_dismiss",utterance_id:"one"}])
    expect(writes()).toEqual([])
    expect(JSON.stringify(sent)).not.toContain("调整金额")
  })
  it("prevents a late final from targeting B, stale snapshots cannot revive the draft",()=>{
    render(<CommandBar />)
    const field=screen.getByTestId("command-textarea")
    fireEvent.change(field,{target:{value:"甲"}})
    turn({phase:"draft",final:"甲的转写"},{snapshot_seq:7,task:{id:"B",revision:0,phase:"running"}})
    turn({phase:"draft",final:"迟到"},{snapshot_seq:6})
    expect(screen.queryByText("替换")).toBeNull()
    expect(screen.queryByText("迟到")).toBeNull()
    expect(field).toHaveValue("甲")
    expect(writes()).toEqual([])
  })
  it("selects a new task without carrying the revision and accepts the host-bound transcript",()=>{
    render(<CommandBar />)
    fireEvent.click(screen.getByTestId("queue-toggle"))
    const mic=screen.getByTestId("mic-button")
    fireEvent.keyDown(mic,{code:"Space"})
    fireEvent.keyUp(mic,{code:"Space"})
    expect(sent.find(c=>c.cmd==="ptt_start")).toEqual({cmd:"ptt_start",surface:"quick",session_generation:4,intent:"enqueue",draft:false})
    expect(sent.filter(c=>c.cmd==="ptt_stop")).toHaveLength(1)
    turn({phase:"draft",intent:"enqueue",final:"另一份合同"})
    fireEvent.click(screen.getByText("替换"))
    expect(screen.getByTestId("command-textarea")).toHaveValue("另一份合同")
  })
  it("falls back to text when any required capability is missing",()=>{
    push({...base,capabilities:{...base.capabilities,write_hold_v1:false}})
    render(<CommandBar />)
    expect(screen.getByTestId("mic-button")).toBeDisabled()
    expect(sent.some(c=>c.cmd==="voice_context")).toBe(false)
  })
  it("reports an in-flight write before any ordinary step and stops speech independently",()=>{
    turn({hold:"in_flight",partial:"改为三百"},{speech:"playing"})
    render(<FloatingApp />)
    expect(screen.getByTestId("task-capsule")).toHaveTextContent("正在核对上一笔")
    fireEvent.click(screen.getByText("停止播报"))
    expect(sent.at(-1)).toEqual({cmd:"stop_speaking"})
    expect(screen.getByTestId("task-stop")).toBeEnabled()
  })
  it("preserves selection, focus and text while looking up progress",()=>{
    render(<CommandBar />)
    const field=screen.getByTestId("command-textarea") as HTMLTextAreaElement
    fireEvent.change(field,{target:{value:"查询并整理"}})
    field.focus()
    field.setSelectionRange(1,3)
    fireEvent.click(screen.getByTestId("command-progress"))
    expect(field).toHaveFocus()
    expect([field.selectionStart,field.selectionEnd]).toEqual([1,3])
    expect(writes()).toEqual([])
  })
})

describe("V3.4 private device checks and practice",()=>{
  it("cancels the native test on blur without creating or finalizing a voice task",()=>{
    push({...base,task:null})
    render(<VoiceDiagnostics />)
    fireEvent.click(screen.getByText("测试输入 · 5 秒"))
    fireEvent.blur(window)
    expect(sent).toEqual([{cmd:"voice_test",enabled:true},{cmd:"voice_test",enabled:false}])
  })
  it("runs, pauses, resumes and resets the sample without IPC",()=>{
    const exit=vi.fn()
    render(<Practice onClose={exit}/>)
    fireEvent.click(screen.getByText("C2:C17"))
    fireEvent.click(screen.getByText("填入示例转写"))
    fireEvent.click(screen.getByRole("button",{name:/应用/}))
    fireEvent.change(screen.getByLabelText("C7"),{target:{value:"7000"}})
    expect(screen.getByTestId("practice-total")).toHaveTextContent("12,000")
    fireEvent.click(screen.getByRole("button",{name:/继续/}))
    expect(screen.getByTestId("practice-total")).toHaveTextContent("13,000")
    fireEvent.click(screen.getByText("重置"))
    expect(screen.getByTestId("practice-total")).toHaveTextContent("—")
    fireEvent.click(screen.getByText("退出练习"))
    expect(exit).toHaveBeenCalledTimes(1)
    expect(sent).toEqual([])
  })
})
