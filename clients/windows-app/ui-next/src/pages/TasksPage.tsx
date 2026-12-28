import { voiceStatus, voiceBusy } from "@/bridge/voice"
import { control, commandRef } from "@/stores/commands"
import { useBoundDraft } from "@/hooks/useBoundDraft"
import { useEffect, useState } from "react"
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Loader2,
  Pause,
  Pencil,
  Play,
  Square,
} from "lucide-react"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Textarea } from "@/components/ui/textarea"
import { sendCommand } from "@/bridge/ipc"
import { phaseLabelKey } from "@/bridge/adapter"
import { usePresentation, usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"
import { PageHeader, SectionTitle, SettingsCard, formatDuration, safeLogText } from "@/components/center/primitives"

function taskStatusLabel(t: ReturnType<typeof useT>, status: string) {
  const key = `task.status.${status.toLowerCase().replace(/[-\s]+/g, "_")}`
  const v = t(key)
  return v === key ? status : v
}

export function TasksPage() {
  const t = useT()
  const state = usePresentation((s) => s)
  const raw = usePresentationStore((s) => s.raw)
  const pending = usePresentationStore((s) => s.pending)
  const draft = useBoundDraft("center")
  const status = voiceStatus(raw?.voice)
  const revisionAppliedAt = usePresentationStore((s) => s.revisionAppliedAt)
  const [reviseOpen, setReviseOpen] = useState(false)
  const [showTechnical, setShowTechnical] = useState(false)
  const [now, setNow] = useState(() => Date.now() / 1000)

  const task = state.task
  const active = !!task?.active
  const disconnected = state.connection === "disconnected"
  useEffect(() => {
    if (!active) return
    const id = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(id)
  }, [active])

  const appliedFlash = revisionAppliedAt != null && Date.now() - revisionAppliedAt < 3000

  const openRevise = () => {
    if (!task) return
    if (!draft.value) draft.startRevision(task.id, task.revision)
    setReviseOpen(true)
  }

  const queue = raw?.queue ?? []
  const canManage = !disconnected && (raw?.capabilities ?? raw?.desktop?.capabilities)?.queue_control_v1
  const manage = (cmd: "queue_remove" | "queue_resume" | "queue_clear", id?: string) => {
    const ref = commandRef(raw)
    if (!ref || !canManage) return
    if (cmd === "queue_remove") {
      if (id) sendCommand({ cmd, queue_id: id, ...ref })
    } else sendCommand({ cmd, ...ref })
  }
  const tasks = Array.isArray(raw?.tasks) ? [...raw.tasks].reverse() : []

  return (
    <div>
      <PageHeader title={t("tasks.title")} lead={t("tasks.lead")} />
      {(active || !!queue.length || state.audio.captureActive) && (
        <div className="my-3 flex items-center justify-between gap-3">
          <p className="text-xs text-muted-foreground">{t("v33.emergencyHint")}</p>
          <Button variant="outline" className="rounded-full text-danger" size="sm"
            onClick={() => sendCommand({cmd:"stop"})}>{t("v33.emergency")}</Button>
        </div>
      )}

      {(queue.length > 0 || raw?.queue_paused) && <SettingsCard className="mb-4 p-4 text-sm" data-testid="waiting-queue">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="mr-auto font-semibold">{t(raw?.queue_paused ? "v33.queuePaused" : "v33.waiting")} · {queue.length}/4</h2>
          {raw?.queue_paused && <Button size="sm" disabled={!canManage} onClick={() => manage("queue_resume")}>{t("v33.resume")}</Button>}
          <Button variant="outline" size="sm" disabled={!canManage || !queue.length} onClick={() => manage("queue_clear")}>{t("v33.empty")}</Button>
        </div>
        {queue.length > 0 && <p className="mt-2 text-xs text-muted-foreground">{t("v34.nextTarget")} · {queue[0].target_app || t("command.fullScreen")}</p>}
        <ol>{queue.map(item => <li key={item.queue_id} className="mt-2 flex items-center gap-2 border-t pt-2">
          <span className="tabular-nums text-muted-foreground">{item.position}</span>
          <div className="min-w-0 flex-1">
            <div className="truncate">{item.target_app || t("command.fullScreen")} · {item.mode}</div>
            <span className="text-xs text-muted-foreground">{item.queue_id} · {t(item.blocked ? "v33.blocked" : "task.queued")}</span>
          </div>
          <Button variant="outline" size="sm" disabled={!canManage} onClick={() => manage("queue_remove", item.queue_id)}>{t("v33.remove")}</Button>
        </li>)}</ol>
      </SettingsCard>}
      <SectionTitle>{t("tasks.current")}</SectionTitle>
      {active && task ? (
        <SettingsCard className="p-4" data-testid="tasks-active-card">
          <div className="flex flex-wrap items-start gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="truncate font-heading text-[17px] font-semibold text-foreground">{task.title}</h2>
                <Badge variant={task.phase === "paused" ? "secondary" : task.phase === "awaiting_confirmation" ? "outline" : "default"} className="rounded-md">
                  {t(phaseLabelKey(task.phase, task.rawPhase))}
                </Badge>
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-muted-foreground">
                <span role="status">{status ? t(status) : task.stepText}</span>
                {task.startedAt && (
                  <span className="inline-flex items-center gap-1 tabular-nums">
                    <Clock className="size-3" aria-hidden="true" />
                    {formatDuration(task.startedAt, task.finishedAt, now)}
                  </span>
                )}
                {task.app && <span>· {task.app}</span>}
                {task.mode && <span>· {task.mode}</span>}
              </div>
            </div>
            <div className="flex shrink-0 flex-wrap items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                className="rounded-full"
                disabled={
                  disconnected ||
                  !!pending ||
                  task.phase === "pausing" ||
                  task.phase === "stopping" ||
                  !(task.paused ? task.capabilities.resume === true : task.capabilities.pause === true)
                }
                onClick={() => control(task, task.paused ? "resume" : "pause")}
              >
                {task.paused ? <Play className="size-3.5" /> : <Pause className="size-3.5" />}
                {task.paused ? t("task.resume") : t("task.pause")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="rounded-full"
                disabled={disconnected || !!pending || voiceBusy(raw?.voice) || !draft.modern || task.capabilities.revise !== true}
                onClick={openRevise}
              >
                <Pencil className="size-3.5" />
                {t("task.revise")}
              </Button>
              <Button
                variant="destructive"
                size="sm"
                className="rounded-full"
                disabled={disconnected || !task.capabilities.cancel || pending?.kind === "cancel" || task.phase === "stopping"}
                onClick={() => control(task, "cancel")}
              >
                <Square className="size-3.5" />
                {t("task.stop")}
              </Button>
            </div>
          </div>

          {disconnected && (
            <div className="mt-3 flex items-start gap-2 rounded-xl bg-[color-mix(in_srgb,var(--danger)_12%,transparent)] px-3 py-2 text-[12px] text-danger" role="alert">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
              {t("common.disconnectHint")}
            </div>
          )}
          {pending && (
            <div className="mt-3 flex items-center gap-2 rounded-xl bg-accent px-3 py-2 text-[12px] text-foreground" role="status">
              <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
              {t(
                pending.kind === "cancel"
                  ? "task.stopping"
                  : pending.kind === "resume"
                    ? "task.resuming"
                    : pending.kind === "pause"
                      ? "task.pausing"
                      : "task.changePending",
              )}
            </div>
          )}
          {appliedFlash && (
            <div className="mt-3 flex items-center gap-2 rounded-xl bg-[color-mix(in_srgb,var(--success)_14%,transparent)] px-3 py-2 text-[12px] text-success" role="status">
              <Check className="size-3.5" aria-hidden="true" />
              {t("task.appliedChange")}
            </div>
          )}

          <div className="mt-4 flex flex-wrap items-center gap-1.5 text-[11px]">
            {task.verifiedCount != null || task.total != null ? (
              <span className="rounded-md bg-muted px-2 py-0.5 text-muted-foreground">
                {task.total != null
                  ? t("task.verified", { done: task.verifiedCount ?? 0, total: task.total })
                  : t("task.verifiedN", { done: task.verifiedCount ?? 0 })}
              </span>
            ) : null}
            {task.totalSteps > 0 && (
              <span className="rounded-md bg-muted px-2 py-0.5 text-muted-foreground">
                {t("task.inJournal", { n: task.totalSteps })}
              </span>
            )}
            {state.audio.captureActive && (
              <span className="rounded-md bg-accent px-2 py-0.5 text-primary">{t("voice.listening")}</span>
            )}
            {state.audio.bargeIn && (
              <span className="rounded-md bg-[color-mix(in_srgb,var(--warning)_18%,transparent)] px-2 py-0.5 text-warning">
                {t("voice.interrupted")}
              </span>
            )}
            {state.screenActive && (
              <span className="rounded-md bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] px-2 py-0.5 text-danger">
                {t("home.screenActive")}
              </span>
            )}
          </div>

          <div className="mt-3.5 border-t border-border pt-3">
            {task.steps.length === 0 ? (
              <div className="text-[12px] text-muted-foreground">{t("task.noSteps")}</div>
            ) : (
              <ol className="flex flex-col gap-2.5">
                {task.steps.map((s, idx) => (
                  <li key={s.id} className="flex items-start gap-2.5">
                    <span
                      className={`mt-0.5 grid size-5 shrink-0 place-items-center rounded-full border ${
                        s.kind === "ok"
                          ? "border-transparent bg-[color-mix(in_srgb,var(--success)_18%,transparent)] text-success"
                          : s.kind === "error"
                            ? "border-transparent bg-[color-mix(in_srgb,var(--danger)_16%,transparent)] text-danger"
                            : s.kind === "running"
                              ? "border-primary/40 text-primary"
                              : "border-border text-muted-foreground"
                      }`}
                      aria-hidden="true"
                    >
                      {s.kind === "ok" ? (
                        <Check className="size-3" />
                      ) : s.kind === "error" ? (
                        <AlertTriangle className="size-3" />
                      ) : s.kind === "running" ? (
                        <Loader2 className="size-3 animate-spin" />
                      ) : (
                        <span className="size-1.5 rounded-full bg-current" />
                      )}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="text-[13px] leading-5 text-foreground">
                        <span className="mr-2 text-[11px] tabular-nums text-muted-foreground">{idx + 1}</span>
                        {s.label}
                      </div>
                      <div className="text-[11px] text-muted-foreground">{taskStatusLabel(t, s.status)}</div>
                      {showTechnical && (
                        <div className="mt-0.5 font-mono text-[10.5px] text-muted-foreground">{safeLogText(s.technical)}</div>
                      )}
                    </div>
                  </li>
                ))}
              </ol>
            )}
            {task.steps.length > 0 && (
              <button
                type="button"
                className="mt-3 inline-flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground"
                onClick={() => setShowTechnical((v) => !v)}
              >
                {showTechnical ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
                {t("task.technicalDetails")}
              </button>
            )}
          </div>

          {task.lastError && (
            <div className="mt-3 rounded-xl bg-[color-mix(in_srgb,var(--danger)_12%,transparent)] px-3 py-2 text-[12px] text-danger" role="alert">
              {task.lastError}
            </div>
          )}
          {task.resultSummary && !task.lastError && (
            <div className="mt-3 rounded-xl bg-muted px-3 py-2 text-[12px] text-foreground">{task.resultSummary}</div>
          )}
        </SettingsCard>
      ) : (
        <SettingsCard className="p-4 text-[13px] text-muted-foreground">{t("tasks.none")}</SettingsCard>
      )}

      <SectionTitle>{t("tasks.recent")}</SectionTitle>
      <SettingsCard className="p-1.5">
        {tasks.length ? (
          <div className="flex flex-col">
            {tasks.map((item) => (
              <div key={item.id} className="flex items-center gap-3 rounded-xl px-3 py-2.5">
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[13px] font-medium text-foreground">{item.title || t("task.fallbackTitle")}</div>
                  <div className="text-[11px] text-muted-foreground">
                    {item.state || t("common.unknown")}
                    {item.id === task?.id && active ? ` · ${t("task.running")}` : ""}
                  </div>
                </div>
                {item.id === task?.id && active && (
                  <Badge variant="secondary" className="rounded-md">{t("task.running")}</Badge>
                )}
              </div>
            ))}
          </div>
        ) : (
          <div className="px-3 py-5 text-[12px] text-muted-foreground">{t("tasks.empty")}</div>
        )}
      </SettingsCard>

      <Dialog open={reviseOpen} onOpenChange={setReviseOpen}>
        <DialogContent className="sm:max-w-[420px]">
          <DialogHeader>
            <DialogTitle>{t("dialogs.reviseTitle")}</DialogTitle>
            <DialogDescription>{t("dialogs.reviseDesc")}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-2">
            <label htmlFor="task-revise-input" className="text-[12px] font-medium text-foreground">
              {t("dialogs.reviseInstruction")}
            </label>
            <Textarea
              id="task-revise-input"
              value={draft.value}
              readOnly={!!draft.sending}
              onChange={e => draft.edit(e.target.value)}
              placeholder={t("dialogs.revisePlaceholder")}
              rows={3}
              className="min-h-[84px] rounded-xl"
            />
            {draft.message && <div role="status" className="text-xs">{t(draft.message)}</div>}
            {draft.stale && !draft.sending && task?.active &&
              <Button variant="outline" onClick={() => draft.choose(true)}>{t("v33.rebind")} · {task.title}</Button>}
          </div>
          <DialogFooter>
            <Button variant="ghost" className="rounded-full" onClick={() => { if (!draft.sending) draft.clear(); setReviseOpen(false) }}>
              {t("dialogs.reviseCancel")}
            </Button>
            <Button className="rounded-full" onClick={draft.submit} disabled={!draft.canSend || !draft.steering}>
              {t("dialogs.reviseSend")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
