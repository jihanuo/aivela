import { useEffect, useRef } from "react"
import { sendCommand } from "@/bridge/ipc"

export function usePushToTalk(enabled: boolean) {
  const held = useRef<number | "key" | null>(null)
  function end(cancel: boolean) {
    if (held.current == null) return
    held.current = null
    sendCommand({ cmd: cancel ? "ptt_cancel" : "ptt_stop" })
  }
  function start(source: number | "key") {
    if (enabled && held.current == null && sendCommand({ cmd: "ptt_start" })) held.current = source
  }
  useEffect(() => {
    const abort = () => end(true)
    const visibility = () => { if (document.hidden) abort() }
    if (!enabled) abort()
    window.addEventListener("blur", abort)
    document.addEventListener("visibilitychange", visibility)
    return () => {
      window.removeEventListener("blur", abort)
      document.removeEventListener("visibilitychange", visibility)
      abort()
    }
  }, [enabled])
  return {
    disabled: !enabled,
    onPointerDown(e: React.PointerEvent<HTMLButtonElement>) {
      if (!enabled || e.button !== 0 || held.current != null) return
      e.stopPropagation()
      e.preventDefault()
      e.currentTarget.setPointerCapture?.(e.pointerId)
      start(e.pointerId)
    },
    onPointerUp(e: React.PointerEvent) {
      if (held.current === e.pointerId) end(false)
    },
    onPointerCancel() { end(true) },
    onLostPointerCapture() { end(true) },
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
