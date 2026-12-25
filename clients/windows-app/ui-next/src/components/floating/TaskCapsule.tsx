import { useEffect, useState } from "react"
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Hourglass,
  Loader2,
  Mic,
  Monitor,
  Pause,
  Play,
  Square,
} from "lucide-react"
import { sendCommand } from "@/bridge/ipc"
import { phaseLabelKey } from "@/bridge/adapter"
import { usePresentationStore, usePresentation } from "@/stores/presentation"
import { useT } from "@/hooks/useT"

export function TaskCapsule() {
  const t = useT()
  const task = usePresentation((s) => s.task)
  const audio = usePresentation((s) => s.audio)
  const screenActive = usePresentation((s) => s.screenActive)
  const connection = usePresentation((s) => s.connection)
  const detailsOpen = usePresentationStore((s) => s.detailsOpen)
  const toggleDetails = usePresentationStore((s) => s.toggleDetails)
  const pending = usePresentationStore((s) => s.pending)
  const beginPending = usePresentationStore((s) => s.beginPending)
  const revisionAppliedAt = usePresentationStore((s) => s.revisionAppliedAt)
  const [showApplied, setShowApplied] = useState(false)
  useEffect(() => {
    if (!revisionAppliedAt) return
    setShowApplied(true)
    const id = window.setTimeout(() => setShowApplied(false), 3000)
    return () => window.clearTimeout(id)
  }, [revisionAppliedAt])

  if (!task || !task.active) return null
  const disconnected = connection === "disconnected"
  const paused = task.paused
  const phaseKey = pending
    ? pending.kind === "pause"
      ? "task.pausing"
      : pending.kind === "resume"
        ? "task.resuming"
        : pending.kind === "cancel"
          ? "task.stopping"
          : "task.changePending"
    : phaseLabelKey(task.phase, task.rawPhase)
  const pauseDisabled =
    disconnected ||
    !!pending ||
    task.phase === "pausing" ||
    task.phase === "stopping" ||
    !(paused ? task.capabilities.resume === true : task.capabilities.pause === true)
  const stopDisabled =
    disconnected ||
    !task.capabilities.cancel ||
    pending?.kind === "cancel" ||
    task.phase === "stopping"

  const control = (kind: "pause" | "resume" | "cancel") => {
    if (!task || disconnected) return
    if (kind === "cancel" && stopDisabled) return
    if (kind !== "cancel" && pauseDisabled) return
    beginPending({ kind, taskId: task.id, revision: task.revision, sentAt: Date.now() })
    sendCommand({ cmd: kind, task_id: task.id, revision: task.revision })
  }

  const OrbIcon = paused
    ? Pause
    : task.phase === "awaiting_confirmation" || task.phase === "queued"
      ? Hourglass
      : task.phase === "pausing" || task.phase === "stopping"
        ? Loader2
        : Loader2

  return (
    <section
      data-shape="task-capsule"
      data-testid="task-capsule"
      aria-label={task.title}
      className="aivie-glass flex min-h-[54px] w-[348px] items-center gap-2.5 rounded-[19px] py-2 pl-2.5 pr-2"
    >
      <span
        className={`grid size-8 shrink-0 place-items-center rounded-full ${
          task.phase === "awaiting_confirmation"
            ? "animate-pulse-soft bg-[color-mix(in_srgb,var(--warning)_18%,transparent)] text-warning"
            : "bg-[color-mix(in_srgb,var(--primary)_14%,transparent)] text-primary"
        }`}
        aria-hidden="true"
      >
        <OrbIcon className={`size-4 ${task.phase === "pausing" || task.phase === "stopping" ? "animate-spin" : ""}`} />
      </span>
      <button
        type="button"
        className="min-w-0 flex-1 text-left outline-none"
        aria-expanded={detailsOpen}
        aria-label={t("common.details")}
        onClick={toggleDetails}
      >
        <div className="flex items-center gap-1.5">
          <span className="truncate text-[13px] font-semibold leading-5 text-foreground">{task.title}</span>
          {detailsOpen ? (
            <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          ) : (
            <ChevronUp className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          )}
        </div>
        <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[11px] leading-4 text-muted-foreground">
          <span className="truncate">{t(phaseKey)}</span>
          {task.stepText && task.phase !== "awaiting_confirmation" && (
            <>
              <span aria-hidden="true">·</span>
              <span className="truncate">{task.stepText}</span>
            </>
          )}
        </div>
        {(audio.captureActive ||
          audio.playbackActive ||
          audio.bargeIn ||
          screenActive ||
          task.othersCount > 0 ||
          showApplied ||
          pending) && (
          <div className="mt-1.5 flex flex-wrap items-center gap-1">
            {audio.captureActive && (
              <span className="inline-flex items-center gap-1 rounded-md bg-[color-mix(in_srgb,var(--primary)_12%,transparent)] px-1.5 py-0.5 text-[10px] font-medium text-primary">
                <Mic className="size-2.5" aria-hidden="true" />
                {t(audio.phase === "transcribing" ? "voice.transcribing" : "voice.listening")}
              </span>
            )}
            {audio.playbackActive && (
              <span className="rounded-md bg-accent px-1.5 py-0.5 text-[10px] font-medium text-foreground">
                {t("voice.speaking")}
              </span>
            )}
            {audio.bargeIn && (
              <span className="rounded-md bg-[color-mix(in_srgb,var(--warning)_18%,transparent)] px-1.5 py-0.5 text-[10px] font-medium text-warning">
                {t("voice.interrupted")}
              </span>
            )}
            {screenActive && (
              <span
                className="inline-flex items-center gap-1 rounded-md bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] px-1.5 py-0.5 text-[10px] font-medium text-danger"
                data-testid="privacy-screen-indicator"
              >
                <Monitor className="size-2.5" aria-hidden="true" />
                {t("anchor.captureOn")}
              </span>
            )}
            {showApplied && (
              <span className="inline-flex items-center gap-1 rounded-md bg-[color-mix(in_srgb,var(--success)_16%,transparent)] px-1.5 py-0.5 text-[10px] font-medium text-success">
                <Check className="size-2.5" aria-hidden="true" />
                {t("task.appliedChange")}
              </span>
            )}
            {task.othersCount > 0 && (
              <span className="rounded-md bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                {t(task.othersCount === 1 ? "task.otherTasks" : "task.otherTasksPlural", { n: task.othersCount })}
              </span>
            )}
            {task.queuedCount > 0 && (
              <span className="rounded-md bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                {t("task.queuedTasks", { n: task.queuedCount })}
              </span>
            )}
            {disconnected && (
              <span className="inline-flex items-center gap-1 rounded-md bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] px-1.5 py-0.5 text-[10px] font-medium text-danger">
                <AlertTriangle className="size-2.5" aria-hidden="true" />
                {t("status.disconnected")}
              </span>
            )}
          </div>
        )}
      </button>
      <div className="flex shrink-0 items-center gap-1">
        <button
          type="button"
          data-testid="task-pause"
          className="grid size-8 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-35"
          disabled={pauseDisabled}
          aria-label={paused ? t("task.resume") : t("task.pause")}
          title={paused ? t("task.resume") : t("task.pause")}
          onClick={() => control(paused ? "resume" : "pause")}
        >
          {pending?.kind === "pause" || pending?.kind === "resume" ? (
            <Loader2 className="size-3.5 animate-spin" />
          ) : paused ? (
            <Play className="size-3.5" />
          ) : (
            <Pause className="size-3.5" />
          )}
        </button>
        <button
          type="button"
          data-testid="task-stop"
          className="grid size-8 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] hover:text-danger disabled:pointer-events-none disabled:opacity-35"
          disabled={stopDisabled}
          aria-label={t("task.stop")}
          title={t("task.stop")}
          onClick={() => control("cancel")}
        >
          {pending?.kind === "cancel" ? <Loader2 className="size-3.5 animate-spin" /> : <Square className="size-3.5" />}
        </button>
      </div>
    </section>
  )
}
