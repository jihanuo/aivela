import { sendCommand } from "@/bridge/ipc"
import { useT } from "@/hooks/useT"
import { useEffect, useRef } from "react"
import { AnimatePresence, motion } from "motion/react"
import { usePresentationStore } from "@/stores/presentation"
import { useHostThemeSync } from "@/hooks/useT"
import { IdleAnchor } from "./IdleAnchor"
import { TaskCapsule } from "./TaskCapsule"
import { TaskDetails } from "./TaskDetails"
import { ResultCard } from "./ResultCard"
import { ErrorCard } from "./ErrorCard"
import { VoiceCapsule } from "./VoiceCapsule"
import { SubtitleStrip } from "./SubtitleStrip"
import { useFloatingSize } from "./useFloatingSize"

/**
 * Primary, non-focusable floating surface: Idle Anchor / Task Capsule / Live
 * Voice capsule / result & error cards / subtitles. Focusable text input lives
 * in the separate quick window (Command Bar).
 */
export function FloatingApp() {
  useHostThemeSync()
  const t = useT()
  const voice = usePresentationStore(s=>s.raw?.voice)
  const state = usePresentationStore((s) => s.state)
  const detailsOpen = usePresentationStore((s) => s.detailsOpen)
  const setDetailsOpen = usePresentationStore((s) => s.setDetailsOpen)
  const rootRef = useRef<HTMLDivElement>(null)

  const taskActive = !!state.task?.active
  const showTask = taskActive
  const notice = state.notice
  const showResult = !taskActive && notice?.kind === "result"
  const showError = notice?.kind === "error"
  const voiceActive =
    !taskActive &&
    !showResult &&
    !showError &&
    (voice?.phase === "binding" || voice?.phase === "finalizing" || voice?.phase === "draft" || state.audio.captureActive ||
      state.audio.playbackActive ||
      state.audio.bargeIn ||
      state.audio.phase === "error")
  const showIdle = !taskActive && !showResult && !showError && !voiceActive
  const anchorShown = state.entryStyle !== "tray" && (showIdle || showResult || (state.entryStyle === "bar" && voiceActive && !state.audio.liveOn) || (!taskActive && showError))
  const showCaption = !!state.transcript.final || !!state.transcript.partial

  const depKey = [
    taskActive,
    detailsOpen,
    showResult,
    showError,
    voiceActive,
    showIdle,
    state.entryStyle,
    state.audio.phase,
    state.audio.captureActive,
    state.audio.playbackActive,
    state.audio.bargeIn,
    state.audio.micEnabled,
    state.screenActive,
    state.task?.id,
    state.task?.phase,
    state.task?.stepText,
    state.task?.othersCount,
    state.task?.verifiedCount,
    state.task?.total,
    state.notice?.kind,
    state.notice?.text,
    state.transcript.final?.text,
    state.transcript.partial?.text,
    showCaption,
  ].join("|")
  useFloatingSize("primary", rootRef, depKey)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && detailsOpen) setDetailsOpen(false)
    }
    document.addEventListener("keydown", onKey)
    return () => document.removeEventListener("keydown", onKey)
  }, [detailsOpen, setDetailsOpen])

  // Motion only drives the necessary expand/collapse and presence transitions;
  // reduced motion collapses every duration to zero (V3.1 §4).
  const dur = state.reducedMotion ? 0 : 0.18
  const enter = { initial: { opacity: 0, y: 6 }, animate: { opacity: 1, y: 0 }, exit: { opacity: 0, y: 4 } }
  const transition = { duration: dur, ease: [0.2, 0, 0, 1] as const }

  return (
    <div
      ref={rootRef}
      className="floating-stage flex w-fit flex-col items-center gap-2 p-2"
      data-testid="floating-stage"
      data-reduced-motion={state.reducedMotion ? "true" : "false"}
    >
      <AnimatePresence initial={false}>
        {showTask && detailsOpen && (
          <motion.div key={`details-${state.task?.id ?? ""}`} layout {...enter} exit={enter.exit} transition={transition}>
            <TaskDetails />
          </motion.div>
        )}
      </AnimatePresence>
      <AnimatePresence initial={false}>
        {showResult && (
          <motion.div key="result" layout {...enter} transition={transition}>
            <ResultCard />
          </motion.div>
        )}
        {showError && (
          <motion.div key="error" layout {...enter} transition={transition}>
            <ErrorCard />
          </motion.div>
        )}
      </AnimatePresence>
      {state.audio.playbackActive && <button data-shape="stop-speech" className="aivie-glass rounded-full px-3 py-2 text-xs" onClick={()=>sendCommand({cmd:"stop_speaking"})}>{t("v34.stopSpeech")}</button>}
      {(showCaption || state.audio.captureActive) && voice?.phase !== "cancelled" && <SubtitleStrip />}
      <AnimatePresence initial={false}>
        {taskActive && (
          <motion.div key={`task-${state.task?.id ?? ""}`} layout {...enter} transition={transition}>
            <TaskCapsule />
          </motion.div>
        )}
        {voiceActive && (
          <motion.div key={`voice-${state.audio.phase}`} layout {...enter} transition={transition}>
            <VoiceCapsule />
          </motion.div>
        )}
        {anchorShown && (
          <motion.div key="anchor" layout {...enter} transition={transition}>
            <IdleAnchor />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
