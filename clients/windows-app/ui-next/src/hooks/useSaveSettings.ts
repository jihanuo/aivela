import { useCallback, useEffect, useRef, useState } from "react"
import { toast } from "sonner"
import { sendCommand } from "@/bridge/ipc"
import type { RawSnapshot, SettingsPatch } from "@/bridge/contracts"
import { usePresentationStore } from "@/stores/presentation"
import { translate } from "@/i18n"

interface Pending {
  id: number
  expect: (raw: RawSnapshot) => boolean
  notify?: string
  at: number
}

let seq = 0

/**
 * Save a partial settings patch through the existing `save_settings` IPC and
 * only report success once the host snapshot actually reflects it (§6).
 */
export function useSaveSettings() {
  const raw = usePresentationStore((s) => s.raw)
  const lang = usePresentationStore((s) => s.state.language)
  const [pending, setPending] = useState<Record<string, Pending>>({})
  const pendingRef = useRef(pending)
  pendingRef.current = pending
  const timers = useRef<number[]>([])

  useEffect(() => {
    return () => {
      timers.current.forEach((id) => window.clearTimeout(id))
    }
  }, [])

  useEffect(() => {
    if (!raw) return
    const entries = Object.entries(pendingRef.current)
    if (!entries.length) return
    let changed = false
    const next = { ...pendingRef.current }
    for (const [key, p] of entries) {
      if (p.expect(raw)) {
        delete next[key]
        changed = true
        if (p.notify) toast.success(p.notify)
      }
    }
    if (changed) {
      pendingRef.current = next
      setPending(next)
    }
  }, [raw])

  const track = useCallback(
    (key: string, expect: (raw: RawSnapshot) => boolean, notify?: string) => {
      const next: Pending = { id: ++seq, expect, notify, at: Date.now() }
      const merged = { ...pendingRef.current, [key]: next }
      pendingRef.current = merged
      setPending(merged)
      const id = window.setTimeout(() => {
        if (pendingRef.current[key]?.id === next.id) {
          const copy = { ...pendingRef.current }
          delete copy[key]
          pendingRef.current = copy
          setPending(copy)
          toast.error(translate(lang, "errors.savePending"))
        }
      }, 5000)
      timers.current.push(id)
    },
    [lang],
  )

  const save = useCallback(
    (
      key: string,
      patch: SettingsPatch,
      expect?: (raw: RawSnapshot) => boolean,
      opts?: { notify?: string },
    ) => {
      const expectFn =
        expect ??
        ((r: RawSnapshot) =>
          Object.entries(patch).every(([k, v]) => {
            if (k === "cmd") return true
            const actual = (r.settings as Record<string, unknown> | undefined)?.[k]
            return actual === v
          }))
      sendCommand({ cmd: "save_settings", ...patch } as never)
      track(key, expectFn, opts?.notify)
    },
    [track],
  )

  const clearKey = useCallback(
    (key: string, env: string, expect: (raw: RawSnapshot) => boolean, opts?: { notify?: string }) => {
      sendCommand({ cmd: "clear_key", env })
      track(key, expect, opts?.notify)
    },
    [track],
  )

  const isPending = useCallback((key: string) => key in pending, [pending])
  return { save, clearKey, isPending, raw, pending }
}
