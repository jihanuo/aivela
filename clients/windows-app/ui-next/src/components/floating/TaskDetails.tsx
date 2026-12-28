import { voiceStatus, voiceMatches, voiceBusy, resumeNeedsReview } from "@/bridge/voice"
import { control } from "@/stores/commands"
import { useEffect, useState } from "react"
import {
  AlertTriangle,
  Check,
  Clock,
  Loader2,
  Mic,
  Monitor,
  Pencil,
  Pause,
  Play,
  ShieldAlert,
  Square,
  X,
} from "lucide-react"
import { Button } from "@/components/ui/button"
import { sendCommand } from "@/bridge/ipc"
import { phaseLabelKey } from "@/bridge/adapter"
import { usePresentationStore, usePresentation } from "@/stores/presentation"
import { useT } from "@/hooks/useT"

function useElapsed(startedAt: number | undefined, active: boolean): string {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!startedAt || !active) return
    setNow(Date.now() / 1000)
    const id = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(id)
  }, [startedAt, active])
  if (!startedAt) return ""
  const sec = Math.max(0, Math.floor(now - startedAt))
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`
}

function statusText(t: ReturnType<typeof useT>, status: string): string {
  const key = `task.status.${status.toLowerCase().replace(/[-\s]+/g, "_")}`
  const v = t(key)
  return v === key ? status : v
}

export function TaskDetails() {
  const t = useT()
  const task = usePresentation((s) => s.task)
  const voice = usePresentationStore(s=>voiceMatches(s.raw?.voice,s.state) ? s.raw?.voice : undefined)
  const status = voiceStatus(voice)
  const audio = usePresentation((s) => s.audio)
  const screenActive = usePresentation((s) => s.screenActive)
  const connection = usePresentation((s) => s.connection)
  const pending = usePresentationStore((s) => s.pending)
  const setDetailsOpen = usePresentationStore((s) => s.setDetailsOpen)
  const revisionAppliedAt = usePresentationStore((s) => s.revisionAppliedAt)
  const [showApplied, setShowApplied] = useState(false)

  useEffect(() => {
    if (!revisionAppliedAt) { setShowApplied(false); return }
    setShowApplied(true)
    const id = window.setTimeout(() => setShowApplied(false), 3000)
    return () => window.clearTimeout(id)
  }, [revisionAppliedAt])

  const elapsed = useElapsed(task?.startedAt, !!task?.active)

  if (!task || !task.active) return null
  const disconnected = connection === "disconnected"
  const paused = task.paused
  const pauseDisabled =
    disconnected || voiceBusy(voice) || (paused && resumeNeedsReview(voice)) ||
    !!pending ||
    task.phase === "pausing" ||
    task.phase === "stopping" ||
    !(paused ? task.capabilities.resume === true : task.capabilities.pause === true)
  const stopDisabled =
    disconnected || !task.capabilities.cancel || pending?.kind === "cancel" || task.phase === "stopping"


  const revising = pending?.kind === "revise" || /revising|updating/i.test(task.rawPhase)
  const currentStepIndex = (() => {
    for (let i = task.steps.length - 1; i >= 0; i--) if (task.steps[i].kind === "running") return i
    return task.steps.length ? task.steps.length - 1 : -1
  })()

  return (
    <section
      data-shape="task-details"
      data-testid="task-details"
      aria-label={t("task.currentRun")}
      className="aivie-glass-strong w-[400px] rounded-[20px] p-4 text-[13px]"
    >
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 text-[11px] font-medium text-muted-foreground">
            <span>{t("task.currentRun")}</span>
            {elapsed && (
              <span className="inline-flex items-center gap-1 tabular-nums">
                <Clock className="size-3" aria-hidden="true" />
                {elapsed}
              </span>
            )}
          </div>
          <h2 className="mt-0.5 truncate font-heading text-[16px] font-semibold leading-6 text-foreground">{task.title}</h2>
        </div>
        <button
          type="button"
          className="grid size-7 shrink-0 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          aria-label={t("common.close")}
          title={t("common.close")}
          onClick={() => setDetailsOpen(false)}
        >
          <X className="size-4" />
        </button>
      </div>

      {status && <p role="status" className="mt-2 rounded-xl bg-muted px-3 py-2 text-xs">{t(status)}</p>}
      {voice?.anchor_label && <p className="mt-1 break-words text-xs">{voice.anchor_label}</p>}
      {task.queuedCount > 0 && <button className="mt-2 text-xs text-primary" onClick={()=>sendCommand({cmd:"open_manager",tab:"tasks"})}>{t("v33.waiting")} · {task.queuedCount}/4</button>}
      <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="rounded-md bg-muted px-2 py-0.5 text-muted-foreground">
          {task.app || t("command.fullScreen")}
        </span>
        {task.mode && (
          <span className="rounded-md bg-accent px-2 py-0.5 font-medium text-foreground">{task.mode}</span>
        )}
        <span
          className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 font-medium ${
            task.awaitingConfirmation
              ? "bg-[color-mix(in_srgb,var(--warning)_18%,transparent)] text-warning"
              : task.phase === "paused"
                ? "bg-muted text-muted-foreground"
                : "bg-accent text-primary"
          }`}
        >
          <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />
          {t(pending ? (pending.kind === "cancel" ? "task.stopping" : pending.kind === "resume" ? "task.resuming" : pending.kind === "pause" ? "task.pausing" : "task.changePending") : phaseLabelKey(task.phase, task.rawPhase))}
        </span>
        {task.verifiedCount != null || task.total != null ? (
          <span className="rounded-md bg-muted px-2 py-0.5 text-muted-foreground">
            {task.total != null
              ? t("task.verified", { done: task.verifiedCount ?? 0, total: task.total })
              : t("task.verifiedN", { done: task.verifiedCount ?? 0 })}
          </span>
        ) : null}
        {audio.captureActive && (
          <span className="inline-flex items-center gap-1 rounded-md bg-accent px-2 py-0.5 font-medium text-primary">
            <Mic className="size-3" aria-hidden="true" />
            {t(audio.phase === "transcribing" ? "voice.transcribing" : "voice.listening")}
          </span>
        )}
        {audio.bargeIn && (
          <span className="rounded-md bg-[color-mix(in_srgb,var(--warning)_18%,transparent)] px-2 py-0.5 font-medium text-warning">
            {t("voice.interrupted")}
          </span>
        )}
        {screenActive && (
          <span
            className="inline-flex items-center gap-1 rounded-md bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] px-2 py-0.5 font-medium text-danger"
            data-testid="privacy-screen-indicator"
          >
            <Monitor className="size-3" aria-hidden="true" />
            {t("anchor.captureOn")}
          </span>
        )}
      </div>

      {(revising || showApplied) && (
        <div
          className={`mt-3 flex items-center gap-2 rounded-xl px-3 py-2 text-[12px] ${
            showApplied && !revising
              ? "bg-[color-mix(in_srgb,var(--success)_14%,transparent)] text-success"
              : "bg-accent text-foreground"
          }`}
          role="status"
          data-testid="revise-status"
        >
          {showApplied && !revising ? <Check className="size-3.5" aria-hidden="true" /> : <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />}
          {showApplied && !revising ? t("task.appliedChange") : t("task.revising")}
        </div>
      )}

      {task.awaitingConfirmation && (
        <div className="mt-3 flex items-start gap-2 rounded-xl bg-[color-mix(in_srgb,var(--warning)_14%,transparent)] px-3 py-2 text-[12px] text-warning" role="status">
          <ShieldAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
          <span>{t("task.awaitingConfirmation")}</span>
        </div>
      )}

      <div className="mt-3 border-t border-border pt-3">
        {task.steps.length === 0 ? (
          <div className="flex items-center gap-2 text-[12px] text-muted-foreground">
            <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
            <span>{t("task.noSteps")}</span>
          </div>
        ) : (
          <ol className="flex max-h-[230px] flex-col gap-2 overflow-y-auto pr-1" data-testid="task-steps">
            {task.steps.slice(-5).map((step, idx) => {
              const current = idx + Math.max(0, task.steps.length - 5) === currentStepIndex && task.active
              return (
                <li key={step.id} className="flex items-start gap-2.5 text-[12px]">
                  <span
                    className={`mt-0.5 grid size-5 shrink-0 place-items-center rounded-full border ${
                      step.kind === "ok"
                        ? "border-transparent bg-[color-mix(in_srgb,var(--success)_18%,transparent)] text-success"
                        : step.kind === "error"
                          ? "border-transparent bg-[color-mix(in_srgb,var(--danger)_16%,transparent)] text-danger"
                          : step.kind === "running"
                            ? "border-primary/40 text-primary"
                            : "border-border text-muted-foreground"
                    }`}
                    aria-hidden="true"
                  >
                    {step.kind === "ok" ? (
                      <Check className="size-3" />
                    ) : step.kind === "error" ? (
                      <AlertTriangle className="size-3" />
                    ) : step.kind === "running" ? (
                      <Loader2 className="size-3 animate-spin" />
                    ) : (
                      <span className="size-1.5 rounded-full bg-current" />
                    )}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className={`leading-[18px] ${current ? "font-semibold text-foreground" : "text-foreground"}`}>
                      {step.label}
                    </div>
                    <div className="text-[11px] leading-4 text-muted-foreground">{statusText(t, step.status)}</div>
                  </div>
                </li>
              )
            })}
          </ol>
        )}
      </div>

      {task.lastError && (
        <div className="mt-3 flex items-start gap-2 rounded-xl bg-[color-mix(in_srgb,var(--danger)_12%,transparent)] px-3 py-2 text-[12px] text-danger" role="alert">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
          <span className="break-words">{task.lastError}</span>
        </div>
      )}
      {task.resultSummary && !task.lastError && (
        <div className="mt-3 rounded-xl bg-muted px-3 py-2 text-[12px] text-foreground">{task.resultSummary}</div>
      )}
      {disconnected && (
        <div className="mt-3 rounded-xl bg-[color-mix(in_srgb,var(--danger)_12%,transparent)] px-3 py-2 text-[12px] text-danger" role="alert">
          {t("common.disconnectHint")}
        </div>
      )}

      <div className="mt-3.5 flex flex-wrap items-center gap-2 border-t border-border pt-3">
        <Button
          variant="outline"
          size="sm"
          className="rounded-full"
          disabled={pauseDisabled}
          onClick={() => control(task, paused ? "resume" : "pause")}
        >
          {paused ? <Play className="size-3.5" /> : <Pause className="size-3.5" />}
          {paused ? t("task.resume") : t("task.pause")}
        </Button>
        <Button
          variant="outline"
          size="sm"
          className="rounded-full"
          disabled={disconnected || voiceBusy(voice) || !!pending || !task.capabilities.command_receipts_v1 || task.capabilities.revise !== true || !task.active}
          onClick={() => {
            sendCommand({ cmd: "open_quick", task_id: task.id, revision: task.revision })
          }}
        >
          <Pencil className="size-3.5" />
          {t("task.revise")}
        </Button>
        <span className="flex-1" />
        <Button
          variant="destructive"
          size="sm"
          className="rounded-full"
          disabled={stopDisabled}
          onClick={() => control(task, "cancel")}
        >
          {pending?.kind === "cancel" ? <Loader2 className="size-3.5 animate-spin" /> : <Square className="size-3.5" />}
          {t("task.stop")}
        </Button>
      </div>
    </section>
  )
}
