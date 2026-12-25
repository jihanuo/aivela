import { useEffect, useRef, useState } from "react"
import { usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"

const PARTIAL_TTL_MS = 3000
const FINAL_TTL_MS = 6000

/**
 * Latest final line + current partial line above the floating entry.
 * Partials are shown transiently and never promoted into the conversation
 * history; finals stay for a short idle period (V3.1 §5.3).
 */
export function SubtitleStrip() {
  const t = useT()
  const transcript = usePresentationStore((s) => s.state.transcript)
  const captureActive = usePresentationStore((s) => s.state.audio.captureActive)
  const playbackActive = usePresentationStore((s) => s.state.audio.playbackActive)
  const partial = transcript.partial
  const incomingFinal = transcript.final

  const [finalLine, setFinalLine] = useState<{ text: string; role: string } | null>(null)
  const [visible, setVisible] = useState(false)
  const finalAt = useRef(0)
  const partialAt = useRef(0)
  const finalText = incomingFinal?.text ?? ""
  const partialText = partial?.text ?? ""
  const timer = useRef<number | null>(null)

  useEffect(() => {
    if (incomingFinal) {
      setFinalLine({ text: incomingFinal.text, role: incomingFinal.role })
      finalAt.current = Date.now()
      setVisible(true)
    }
  }, [incomingFinal?.text, incomingFinal?.role])

  useEffect(() => {
    if (partial) {
      partialAt.current = Date.now()
      setVisible(true)
    }
  }, [partialText])

  useEffect(() => {
    if (!finalText && !partialText) {
      // Even without incoming lines, keep the last final briefly while the
      // strip is fading out (same behavior as the V3 captions contract).
      const left = finalLine ? FINAL_TTL_MS - (Date.now() - finalAt.current) : 0
      if (left <= 0) {
        setVisible(false)
        setFinalLine(null)
        return
      }
      timer.current = window.setTimeout(() => {
        setVisible(false)
        setFinalLine(null)
      }, left)
      return () => {
        if (timer.current) window.clearTimeout(timer.current)
      }
    }
    const now = Date.now()
    const untilFinal = finalLine ? Math.max(0, FINAL_TTL_MS - (now - finalAt.current)) : 0
    const untilPartial = partialText ? Math.max(0, PARTIAL_TTL_MS - (now - partialAt.current)) : 0
    const delay = Math.max(untilFinal, untilPartial, 50)
    timer.current = window.setTimeout(() => {
      const tNow = Date.now()
      const finalAlive = !!finalLine && tNow - finalAt.current < FINAL_TTL_MS
      const partialAlive = !!partialText && tNow - partialAt.current < PARTIAL_TTL_MS
      if (!finalAlive && !partialAlive) {
        setVisible(false)
        if (!finalAlive) setFinalLine(null)
      }
    }, delay)
    return () => {
      if (timer.current) window.clearTimeout(timer.current)
    }
  }, [finalText, partialText, finalLine, captureActive, playbackActive])

  const showFinal = incomingFinal ?? (visible ? finalLine : null)
  const showPartial = visible ? partial : null
  if (!visible || (!showFinal && !showPartial)) return null

  const isUser = (role: string) => {
    const r = role.toLowerCase()
    return r.includes("user") || r.includes("you") || r === "me"
  }
  const roleLabel = (role: string) =>
    isUser(role) ? t("voice.you") : role.toLowerCase().includes("assist") || role.toLowerCase().includes("aivie") ? t("voice.aivie") : t("voice.other")

  return (
    <section
      data-shape="subtitle"
      data-testid="subtitle-strip"
      role="region"
      aria-live="polite"
      aria-label={t("voice.captions")}
      className="aivie-glass-strong w-max max-w-[440px] rounded-2xl px-3.5 py-2.5 text-[13px] leading-5"
      data-reduced-motion={usePresentationStore.getState().state.reducedMotion ? "true" : "false"}
    >
      {showFinal && (
        <div
          className="flex min-w-0 items-baseline gap-2"
          data-role={showFinal.role}
          data-testid="subtitle-final"
        >
          <span
            className={`shrink-0 text-[11px] font-semibold ${isUser(showFinal.role) ? "text-primary" : "text-[var(--brand-secondary)]"}`}
          >
            {roleLabel(showFinal.role)}
          </span>
          <span className="line-clamp-1 min-w-0 break-words text-foreground" title={showFinal.text}>
            {showFinal.text}
          </span>
        </div>
      )}
      {showPartial && (
        <div
          className={`flex min-w-0 items-baseline gap-2 ${showFinal ? "mt-1" : ""}`}
          data-role={showPartial.role}
          data-testid="subtitle-partial"
        >
          <span className={`flex shrink-0 items-center gap-1 text-[11px] font-semibold ${isUser(showPartial.role) ? "text-primary" : "text-[var(--brand-secondary)]"}`}>
            <span className="size-1.5 animate-pulse rounded-full bg-current" aria-hidden="true" />
            {roleLabel(showPartial.role)}
          </span>
          <span className="line-clamp-1 min-w-0 break-words text-foreground/80" title={showPartial.text}>
            {showPartial.text}
          </span>
        </div>
      )}
    </section>
  )
}
