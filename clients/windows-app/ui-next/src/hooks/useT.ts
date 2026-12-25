import { useCallback, useEffect } from "react"
import { translate, type Lang } from "@/i18n"
import { usePresentationStore } from "@/stores/presentation"

export function useT() {
  const lang = usePresentationStore((s) => s.state.language)
  return useCallback(
    (key: string, vars?: Record<string, string | number>) => translate(lang, key, vars),
    [lang],
  )
}

export function useLang(): Lang {
  return usePresentationStore((s) => s.state.language)
}

/** Keep the document palette / material / motion attributes in sync with the host snapshot. */
export function useHostThemeSync() {
  const resolvedDark = usePresentationStore((s) => s.state.resolvedDark)
  const material = usePresentationStore((s) => s.state.material)
  const reducedMotion = usePresentationStore((s) => s.state.reducedMotion)
  const language = usePresentationStore((s) => s.state.language)

  useEffect(() => {
    const root = document.documentElement
    root.classList.toggle("dark", resolvedDark)
    root.dataset.theme = resolvedDark ? "dark" : "light"
    root.dataset.material = material
    root.dataset.reducedMotion = reducedMotion ? "true" : "false"
    root.lang = language
  }, [resolvedDark, material, reducedMotion, language])

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return
    const mq = window.matchMedia("(prefers-color-scheme: dark)")
    const onChange = () => {
      const store = usePresentationStore.getState()
      if (store.raw && store.state.theme === "system") store.applySnapshot(store.raw)
    }
    mq.addEventListener?.("change", onChange)
    return () => mq.removeEventListener?.("change", onChange)
  }, [])
}
