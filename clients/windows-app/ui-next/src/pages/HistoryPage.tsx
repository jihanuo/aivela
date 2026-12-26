import { useEffect, useMemo, useState } from "react"
import { Check, ChevronDown, ChevronRight, Clock, Copy, ListChecks, MessageSquare, RotateCcw, ScrollText, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { toast } from "sonner"
import { sendCommand } from "@/bridge/ipc"
import { phaseLabelKey } from "@/bridge/adapter"
import type { AivelaEvent } from "@/bridge/contracts"
import { usePresentation, usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"
import { PageHeader, SettingsCard, StatusDot, copyText, formatDuration, safeLogText, stateTone, stateText } from "@/components/center/primitives"

function allowedEventFields(ev: AivelaEvent) {
  const p = ev.payload && typeof ev.payload === "object" ? ev.payload : {}
  const pick = (keys: string[], max: number) => {
    for (const k of keys) {
      if (!Object.prototype.hasOwnProperty.call(p, k)) continue
      const v = p[k]
      if (typeof v === "string" || typeof v === "number") {
        const s = safeLogText(v, max)
        if (s) return s
      }
    }
    return ""
  }
  return {
    status: pick(["outcome", "status", "phase", "result", "reason"], 32),
    detail: pick(["label", "action", "text"], 100),
  }
}

export function HistoryPage() {
  const t = useT()
  const state = usePresentation((s) => s)
  const raw = usePresentationStore((s) => s.raw)
  const tasks = useMemo(() => {
    const list = new Map((raw?.tasks ?? []).map(item => [item.id, item]))
    for (const r of raw?.receipts ?? []) {
      list.set(r.task_id, {id: r.task_id, state: r.phase, title: safeLogText(r.title, 120), notes: []})
    }
    return Array.from(list.values()).reverse()
  }, [raw?.tasks, raw?.receipts])
  const link = raw?.history_task_id
  const [tab, setTab] = useState("tasks")
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [showTechnical, setShowTechnical] = useState(false)

  useEffect(() => {
    if (link) { setSelectedId(link); setTab("tasks"); setShowTechnical(false) }
  }, [link, raw?.navigation_seq])

  useEffect(() => {
    if (link) return
    if (!tasks.length) {
      setSelectedId(null)
      return
    }
    if (!selectedId || !tasks.some((x) => x.id === selectedId)) {
      setSelectedId(state.task?.id && tasks.some((x) => x.id === state.task?.id) ? state.task!.id : tasks[0].id)
    }
  }, [link, tasks, selectedId, state.task?.id])

  const selected = tasks.find((x) => x.id === selectedId) || null
  const saved = raw?.receipts?.find(r => r.task_id === selectedId)
  const run = raw?.run && selected && raw.run.id === selected.id && (!saved || saved.revision === raw.run.revision) ? raw.run : null
  const isCurrent = selected && state.task && selected.id === state.task.id && (!saved || saved.revision === state.task.revision) ? state.task : null
  const steps = isCurrent?.steps?.length ? isCurrent.steps : []
  const runSteps = Array.isArray(run?.steps) ? run!.steps : []
  const stateLabel = (s: string) => stateText(t, s, t("common.unknown"))
  const duration = isCurrent?.startedAt
    ? formatDuration(isCurrent.startedAt, isCurrent.finishedAt)
    : run?.started_at
      ? formatDuration(run.started_at, run.finished_at)
      : ""
  // A stored receipt is authoritative. In particular, never refill a redacted
  // or deliberately empty field from unfiltered task listings or a live run.
  const summary = safeLogText(saved ? saved.summary : isCurrent?.resultSummary || run?.result_summary || isCurrent?.lastError || run?.last_error || selected?.notes?.slice(-1)[0], 500)
  const verified = saved?.verified_count ?? isCurrent?.verifiedCount
  const total = saved?.total ?? isCurrent?.total
  const title = safeLogText(saved ? saved.title : selected?.title || isCurrent?.title || run?.title, 120) || t("task.fallbackTitle")
  const complete = total != null && total > 0 && verified === total && /^(done|completed|verified|succeeded)$/.test(selected?.state ?? "")

  const copyResult = async () => {
    const ok = await copyText(summary || title)
    if (ok) toast.success(t("common.copied"))
    else toast.error(t("common.error"))
  }

  const finishedTranscripts = state.transcript.history
  const events = state.events.filter(e => !selectedId || e.task_id === selectedId)

  return (
    <div>
      <PageHeader title={t("history.title")} lead={t("history.lead")} />

      {link && !tasks.some(item => item.id === link) && <p role="status" className="mb-3 text-xs text-warning">{t("v33.missing")}</p>}
      <Tabs value={tab} onValueChange={setTab} className="gap-4">
        <TabsList className="h-9 rounded-full bg-muted p-1">
          <TabsTrigger value="conversation" className="gap-1.5 rounded-full px-3 text-[12px]">
            <MessageSquare className="size-3.5" />
            {t("history.transcripts")}
          </TabsTrigger>
          <TabsTrigger value="tasks" className="gap-1.5 rounded-full px-3 text-[12px]">
            <ListChecks className="size-3.5" />
            {t("history.tasksTab")}
          </TabsTrigger>
          <TabsTrigger value="activity" className="gap-1.5 rounded-full px-3 text-[12px]">
            <ScrollText className="size-3.5" />
            {t("history.activity")}
          </TabsTrigger>
        </TabsList>

        <TabsContent value="conversation">
          <SettingsCard className="p-4">
            {finishedTranscripts.length === 0 ? (
              <div className="py-6 text-center text-[12px] text-muted-foreground">{t("history.transcriptsEmpty")}</div>
            ) : (
              <ScrollArea className="max-h-[430px] pr-2">
                <div className="flex flex-col gap-3">
                  {finishedTranscripts.map((line, i) => {
                    const r = line.role.toLowerCase()
                    const who = r.includes("user") || r.includes("you") ? t("voice.you") : r.includes("aivie") || r.includes("assist") || r.includes("agent") || r.includes("model") ? t("voice.aivie") : t("voice.other")
                    const isUser = who === t("voice.you")
                    return (
                      <div key={i} className="flex items-start gap-2.5">
                        <span className={`mt-0.5 shrink-0 rounded-md px-1.5 py-0.5 text-[10px] font-semibold ${isUser ? "bg-accent text-primary" : "bg-muted text-muted-foreground"}`}>
                          {who}
                        </span>
                        <p className="min-w-0 flex-1 whitespace-pre-wrap break-words text-[13px] leading-5 text-foreground">{line.text}</p>
                      </div>
                    )
                  })}
                </div>
              </ScrollArea>
            )}
            <p className="mt-3 text-[11px] text-muted-foreground">{t("voicePage.captionsNote")}</p>
          </SettingsCard>
        </TabsContent>

        <TabsContent value="tasks">
          {tasks.length === 0 ? (
            <SettingsCard className="flex flex-col items-center gap-1.5 px-4 py-10 text-center">
              <div className="grid size-11 place-items-center rounded-2xl bg-muted text-primary">
                <Clock className="size-5" aria-hidden="true" />
              </div>
              <div className="text-[14px] font-medium text-foreground">{t("history.emptyTitle")}</div>
              <div className="text-[12px] text-muted-foreground">{t("history.emptyP")}</div>
            </SettingsCard>
          ) : (
            <div className="grid gap-3 md:grid-cols-[220px_1fr]">
              <SettingsCard className="p-1.5">
                <ScrollArea className="max-h-[452px]">
                  <div className="flex flex-col gap-0.5">
                    {tasks.map((item) => {
                      const on = item.id === selectedId
                      return (
                        <button
                          key={item.id}
                          type="button"
                          onClick={() => {
                            setSelectedId(item.id)
                            setShowTechnical(false)
                          }}
                          className={`rounded-xl px-3 py-2 text-left transition-colors ${on ? "bg-accent" : "hover:bg-accent/60"}`}
                          aria-current={on ? "true" : undefined}
                        >
                          <div className="truncate text-[12.5px] font-medium text-foreground">{safeLogText(item.title, 120) || t("task.fallbackTitle")}</div>
                          <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                            <StatusDot tone={stateTone(item.state)} />
                            {stateLabel(item.state)}
                          </div>
                        </button>
                      )
                    })}
                  </div>
                </ScrollArea>
              </SettingsCard>

              <SettingsCard className="min-w-0 p-4" data-testid="history-detail">
                {selected ? (
                  <>
                    <div className="flex items-start gap-3">
                      <div className="min-w-0 flex-1">
                        <h2 className="truncate font-heading text-[16px] font-semibold text-foreground">{title}</h2>
                        <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
                          {(isCurrent?.app || run?.app) && <Badge variant="secondary" className="rounded-md">{(isCurrent?.app || run?.app) || ""}</Badge>}
                          {(isCurrent?.mode || run?.mode) && <Badge variant="outline" className="rounded-md">{(isCurrent?.mode || run?.mode) || ""}</Badge>}
                          <Badge variant="secondary" className="rounded-md">{stateLabel(selected.state)}</Badge>
                          {duration && (
                            <Badge variant="secondary" className="rounded-md tabular-nums">
                              {t("history.duration", { v: duration })}
                            </Badge>
                          )}
                        </div>
                      </div>
                    </div>

                    <div className="mt-4 text-[12px] font-medium text-muted-foreground">{t("history.steps")}</div>
                    <div className="mt-1.5 rounded-xl bg-muted/50 p-3">
                      {steps.length > 0 ? (
                        <ul className="flex flex-col gap-2">
                          {steps.map((s, idx) => (
                            <li key={s.id} className="flex items-start gap-2.5 text-[12.5px]">
                              <span
                                className={`mt-0.5 grid size-4.5 shrink-0 place-items-center rounded-full ${
                                  s.kind === "ok"
                                    ? "bg-[color-mix(in_srgb,var(--success)_18%,transparent)] text-success"
                                    : s.kind === "error"
                                      ? "bg-[color-mix(in_srgb,var(--danger)_16%,transparent)] text-danger"
                                      : "bg-muted text-muted-foreground"
                                }`}
                                aria-hidden="true"
                              >
                                {s.kind === "ok" ? <Check className="size-2.5" /> : s.kind === "error" ? <X className="size-2.5" /> : <span className="size-1.5 rounded-full bg-current" />}
                              </span>
                              <span className="min-w-0 flex-1">
                                <span className="mr-1.5 text-[11px] tabular-nums text-muted-foreground">{idx + 1}</span>
                                {s.label}
                                <span className="ml-1.5 text-[11px] text-muted-foreground">· {stateLabel(s.status)}</span>
                                {showTechnical && <span className="mt-0.5 block font-mono text-[10.5px] text-muted-foreground">{safeLogText(s.technical)}</span>}
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : runSteps.length > 0 ? (
                        <ul className="flex flex-col gap-2">
                          {runSteps.slice(-20).map((s, idx) => (
                            <li key={`${s.action_id}-${idx}`} className="flex items-start gap-2.5 text-[12.5px]">
                              <span className="mt-0.5 grid size-4.5 shrink-0 place-items-center rounded-full bg-muted text-muted-foreground">
                                <span className="size-1.5 rounded-full bg-current" />
                              </span>
                              <span className="min-w-0 flex-1">
                                {t("task.step.generic")}
                                <span className="ml-1.5 text-[11px] text-muted-foreground">· {stateLabel(s.status)}</span>
                                {showTechnical && <span className="mt-0.5 block font-mono text-[10.5px] text-muted-foreground">{safeLogText(`${String(s.operation).split(/[:/]/)[0]} · ${s.status} · rev ${s.revision}`)}</span>}
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : Array.isArray(selected.notes) && selected.notes.length ? (
                        <ul className="flex flex-col gap-1.5">
                          {selected.notes.map((n, i) => (
                            <li key={i} className="flex items-start gap-2 text-[12.5px] text-foreground">
                              {complete ? <Check className="mt-0.5 size-3.5 shrink-0 text-success" aria-hidden="true" /> : null}
                              <span className="break-words">{safeLogText(n)}</span>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <div className="text-[12px] text-muted-foreground">{t("history.noSteps")}</div>
                      )}
                      {(steps.length > 0 || runSteps.length > 0) && (
                        <button
                          type="button"
                          className="mt-2.5 inline-flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground"
                          onClick={() => setShowTechnical((v) => !v)}
                        >
                          {showTechnical ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
                          {t("history.showDetails")}
                        </button>
                      )}
                    </div>

                    {(summary || verified != null || steps.length > 0) && (
                      <>
                        <div className="mt-4 text-[12px] font-medium text-muted-foreground">{t("history.result")}</div>
                        <div className="mt-1.5 flex flex-col gap-1.5 rounded-xl bg-muted/50 p-3 text-[12.5px]">
                          {summary && (
                            <div className="flex items-start gap-2">
                              {complete && <Check className="mt-0.5 size-3.5 shrink-0 text-success" aria-hidden="true" />}
                              <span className="break-words text-foreground">{summary}</span>
                            </div>
                          )}
                          {verified != null && (
                            <div className="text-muted-foreground">
                              {total != null
                                ? t("history.verified", { done: verified, total: total })
                                : t("task.verifiedN", { done: verified })}
                            </div>
                          )}
                          {steps.length > 0 && <div className="text-muted-foreground">{t("history.inJournal", { n: steps.length })}</div>}
                          <div className="text-muted-foreground">{t("history.localChecks")}</div>
                        </div>
                      </>
                    )}

                    <div className="mt-4 flex flex-wrap items-center gap-2">
                      <Button size="sm" disabled={!complete || !selected.title || title === "[redacted]"} className="rounded-full" onClick={() => sendCommand({ cmd: "prefill_input", text: title })}>
                        <RotateCcw className="size-3.5" />
                        {t("common.useAgain")}
                      </Button>
                      <Button variant="outline" size="sm" className="rounded-full" onClick={copyResult}>
                        <Copy className="size-3.5" />
                        {t("history.copyResult")}
                      </Button>
                    </div>
                  </>
                ) : (
                  <div className="py-8 text-center text-[12px] text-muted-foreground">{t(link ? "v33.missing" : "history.selectTask")}</div>
                )}
              </SettingsCard>
            </div>
          )}
        </TabsContent>

        <TabsContent value="activity">
          <SettingsCard className="p-4">
            <div className="flex items-center justify-between gap-3">
              <div className="text-[12px] font-medium text-muted-foreground">
                {events.length
                  ? t("history.eventsCount", { n: events.length }) + (state.resyncCount > 0 ? ` · ${t("history.resyncCount", { n: state.resyncCount })}` : "")
                  : ""}
              </div>
              <span className="text-[11px] text-muted-foreground">{t("history.noSecret")}</span>
            </div>
            {events.length === 0 ? (
              <div className="py-6 text-center text-[12px] text-muted-foreground">{t("history.activityEmpty")}</div>
            ) : (
              <ScrollArea className="mt-2 max-h-[420px] pr-2">
                <div className="flex flex-col gap-1.5">
                  {[...events].reverse().map((ev, idx) => {
                    const { status, detail } = allowedEventFields(ev)
                    const kind = safeLogText(ev.kind, 80) || "event"
                    const taskId = ev.task_id ? t("history.taskRef", { id: safeLogText(ev.task_id, 24) }) : ""
                    const attempt = ev.attempt_id ? t("history.attempt", { id: String(ev.attempt_id).slice(-6) }) : ""
                    return (
                      <div key={`${ev.seq}-${idx}`} className="rounded-xl bg-muted/50 px-3 py-2 text-[12px]">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-[11px] font-medium text-foreground">{kind}</span>
                          {status && <Badge variant="secondary" className="h-5 rounded-md px-1.5 text-[10px]">{status}</Badge>}
                          {attempt && <span className="text-[11px] text-muted-foreground">{attempt}</span>}
                          {taskId && <span className="text-[11px] text-muted-foreground">{taskId}</span>}
                        </div>
                        {detail && <div className="mt-0.5 break-words text-muted-foreground">{detail}</div>}
                      </div>
                    )
                  })}
                </div>
              </ScrollArea>
            )}
          </SettingsCard>
        </TabsContent>
      </Tabs>
    </div>
  )
}
