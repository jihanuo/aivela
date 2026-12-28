import { boundVoice, voiceBusy, voiceContext } from "@/bridge/voice"
import { useEffect, useLayoutEffect, useRef, useState } from "react"
import { sendCommand } from "@/bridge/ipc"
import { usePresentationStore } from "@/stores/presentation"
import { commandRef, hasReceipts } from "@/stores/commands"

interface Binding {
  session: string
  scope: string
  mode: string
  target: string
  task?: { id: string; revision: number }
  replay?: boolean
}

export function useBoundDraft(surface: "center" | "quick" = "quick") {
  const { state, raw, pending } = usePresentationStore()
  const task = state.task?.active ? state.task : null
  const caps = raw?.capabilities ?? raw?.desktop?.capabilities
  const modern = hasReceipts(raw)
  const canQueue = modern && caps?.explicit_enqueue_v1 === true
  const [choice, setChoice] = useState<boolean | null>(null)
  const [binding, setBinding] = useState<Binding | null>(null)
  const [value, update] = useState("")
  const [error, setError] = useState("")
  const [sending, setSending] = useState<string | null>(null)
  const [wait, setWait] = useState("")
  const lock = useRef(false)
  const receipt = sending ? raw?.command_receipts?.find(r => r.command_id === sending &&
    (binding?.task ? r.intent === "revise" && (r.task_id === binding.task.id ||
      (!r.task_id && ["rejected","failed","superseded"].includes(r.outcome))) : r.intent === "enqueue")) : null
  const steering = binding ? !!binding.task : (choice ?? !!task?.capabilities.revise)
  const bind = (revise: boolean, replay = false): Binding => ({
    session: state.sessionId, scope: state.privateApp, mode: state.mode, target: state.targetLabel, replay,
    task: revise && task ? { id: task.id, revision: task.revision } : undefined,
  })
  const stale = !!binding && (binding.session !== state.sessionId || binding.scope !== state.privateApp ||
    binding.mode !== state.mode || binding.target !== state.targetLabel ||
    (!!binding.task && (task?.id !== binding.task.id || task.revision !== binding.task.revision)))
  const unavailable = steering
    ? !modern || task?.capabilities.revise !== true
    : !canQueue && (!!task || !!binding?.replay || modern)
  const interrupted = state.connection !== "connected"
  const blocked = !!sending || stale || unavailable || interrupted ||
    (steering && (!!pending || /updating|revising|pausing|cancelling|stopping/i.test(task?.rawPhase ?? "")))
  const long = Array.from(value).length > 4000
  const canSend = !!value.trim() && !long && !blocked && !voiceBusy(raw?.voice)
  const voice = voiceContext(raw, state, steering, value.length > 0 || !!sending || stale)
  const supported = boundVoice(raw)
  useLayoutEffect(() => {
    if (supported) sendCommand({cmd:"voice_context", surface, ...voice})
  }, [supported, surface, voice.intent, voice.draft, voice.session_generation, voice.task_id, voice.revision])
  useLayoutEffect(() => () => {
    if (surface === "center" && supported) sendCommand({cmd:"voice_context", surface, intent:"enqueue", draft:false,
      session_generation:voice.session_generation})
  }, [supported, surface, voice.session_generation])

  function clear() {
    setBinding(null)
    update("")
    setChoice(null)
    setSending(null)
    setError("")
    lock.current = false
  }
  useLayoutEffect(() => { setChoice(null); setError("") }, [task?.id])
  useLayoutEffect(() => {
    if (!binding) return
    if (binding.scope !== state.privateApp) { clear(); return }
    if (binding.session !== state.sessionId) {
      // The initial idle window can receive its first live generation while the
      // user is typing. Never discard that unsent local draft or bind it as a revision.
      if (!sending && !binding.task && binding.session === "session-0") {
        setBinding({ ...binding, session: state.sessionId })
      } else clear()
    }
  }, [binding, state.sessionId, state.privateApp])

  useEffect(() => {
    setWait("")
    if (!sending) return
    const a = window.setTimeout(() => setWait("v33.wait"), 2000)
    const b = window.setTimeout(() => setWait("v33.unknown"), 10000)
    return () => { clearTimeout(a); clearTimeout(b) }
  }, [sending])

  const outcome = receipt?.outcome
  useLayoutEffect(() => {
    if (!outcome) return
    if (outcome === "applied" && binding?.task &&
        (task?.id !== binding.task.id || !task.active || task.phase === "stopping" || pending?.kind === "cancel")) {
      clear()
      return
    }
    if (outcome === "applied" && binding?.task && task) {
      if (receipt?.revision == null || task.revision < receipt.revision) return
      if (task.revision !== receipt.revision) { clear(); return }
    }
    if (["queued", "started", "blocked", "applied"].includes(outcome)) {
      clear()
      setError(outcome === "blocked" ? "v33.blocked" : outcome === "queued" ? "task.queued"
        : outcome === "applied" ? "task.appliedChange" : "task.running")
    } else if (["failed", "rejected", "superseded", "removed"].includes(outcome)) {
      lock.current = false
      setSending(null)
      setError("v33.rejected")
    }
  }, [outcome, receipt?.revision, task?.id, task?.revision, task?.phase, pending?.kind])

  function choose(revise: boolean) {
    if (lock.current || (revise && (!task || binding?.replay))) return
    setChoice(revise)
    setBinding(value.length ? bind(revise, binding?.replay) : null)
    setError("")
  }
  function edit(text: string) {
    if (lock.current) return
    setError("")
    if (!text) setBinding(null)
    else if (!binding) setBinding(bind(steering))
    update(text)
  }
  function startRevision(id: string, revision: number) {
    if (lock.current || value.length) { setError("v33.keepDraft"); return }
    setChoice(true)
    setBinding({ ...bind(false), task: { id, revision } })
  }
  function prefill(text: string, replay: boolean) {
    if (lock.current || (replay && value.length)) { setError("v33.keepDraft"); return }
    update(text)
    setChoice(false)
    setBinding(text ? bind(false, replay) : null)
  }
  function submit() {
    const store = usePresentationStore.getState()
    if (lock.current || !canSend || !binding || store.state !== state ||
      (steering && store.pending)) return false
    const text = value.trim()
    lock.current = true
    const ref = modern ? commandRef(raw) : null
    if (!ref) {
      if (!task && !binding.task && !binding.replay && sendCommand({ cmd: "submit", text })) {
        clear()
        return true
      }
      lock.current = false
      setError("v33.notSent")
      return false
    }
    const common = { ...ref, scope: binding.scope, mode: binding.mode }
    const target = binding.task
    setSending(ref.command_id)
    if (target) store.beginPending({ kind: "revise", taskId: target.id, revision: target.revision,
      commandId: ref.command_id, sentAt: Date.now() })
    const sent = target
      ? sendCommand({ ...common, cmd: "revise", task_id: target.id, revision: target.revision, instruction: text })
      : sendCommand({ ...common, cmd: "enqueue", text, ...(binding.replay ? { replay: true as const } : {}) })
    if (!sent) {
      if (target) store.clearPending()
      lock.current = false
      setSending(null)
      setError("v33.notSent")
    }
    return sent
  }
  const message = sending ? (outcome === "unknown" || interrupted
    ? "v33.unknown" : wait || (steering ? "task.changePending" : "v33.sending"))
    : stale ? "v33.stale" : long ? "v33.long" : error || (unavailable ? "v33.upgrade" : "")
  return { value, voice, edit, choose, submit, clear, prefill, startRevision, steering, canSend,
    stale, sending, message, canQueue, modern, replay: binding?.replay, boundId: binding?.task?.id,
    compose() { if (!binding && !lock.current) setBinding(bind(steering)) } }
}
