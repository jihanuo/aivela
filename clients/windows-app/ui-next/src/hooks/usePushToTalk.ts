import { useEffect, useRef } from "react"
import { usePresentationStore } from "@/stores/presentation"
import type { VoiceContext } from "@/bridge/contracts"
import { sendCommand } from "@/bridge/ipc"

export function usePushToTalk(enabled: boolean, context?: VoiceContext) {
  const modern = usePresentationStore(s=>!!s.raw?.voice)
  const origin = modern ? {surface:"quick" as const} : {}
  const held = useRef<number | "key" | null>(null)
  function end(cancel: boolean) {
    if (held.current == null) return
    held.current = null
    sendCommand({ cmd: cancel ? "ptt_cancel" : "ptt_stop", ...origin })
  }
  function start(source: number | "key") {
    if (enabled && held.current == null && sendCommand({ cmd: "ptt_start", ...origin, ...context })) held.current = source
  }
  useEffect(() => {
    const abort = () => end(true)
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape" && held.current != null) {
        e.preventDefault()
        e.stopPropagation()
        abort()
      }
    }
    const visibility = () => { if (document.hidden) abort() }
    if (!enabled) abort()
    window.addEventListener("blur", abort)
    window.addEventListener("keydown", escape, true)
    document.addEventListener("visibilitychange", visibility)
    return () => {
      window.removeEventListener("blur", abort)
      window.removeEventListener("keydown", escape, true)
      document.removeEventListener("visibilitychange", visibility)
      abort()
    }
  }, [enabled, context?.session_generation, context?.task_id, context?.revision, context?.intent])
  return {
    disabled: !enabled,
    onPointerDown(e: React.PointerEvent<HTMLButtonElement>) {
      if (!enabled || e.button !== 0 || held.current != null) return
      e.stopPropagation()
      e.preventDefault()
      try { e.currentTarget.setPointerCapture?.(e.pointerId) } catch { return }
      start(e.pointerId)
    },
    onPointerUp(e: React.PointerEvent) {
      if (held.current === e.pointerId) end(false)
    },
    onPointerCancel(e: React.PointerEvent) { if (held.current === e.pointerId) end(true) },
    onLostPointerCapture(e: React.PointerEvent) { if (held.current === e.pointerId) end(true) },
    onKeyDown(e: React.KeyboardEvent) {
      if (e.code === "Space") {
        e.preventDefault()
        if (!e.repeat) start("key")
      } else if (e.key === "Escape") end(true)
    },
    onKeyUp(e: React.KeyboardEvent) {
      if (e.code === "Space" && held.current === "key") end(false)
    },
    onBlur() { end(true) },
  }
}
