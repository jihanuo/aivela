import { useState } from "react"
import { Practice } from "@/components/center/Practice"
import { Activity, ArrowRight, Command, History, Monitor, Settings2, ShieldCheck, Sparkles, Wifi, WifiOff } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { sendCommand } from "@/bridge/ipc"
import { phaseLabelKey } from "@/bridge/adapter"
import { usePresentation, usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"
import { safeLogText, PageHeader, SectionTitle, SettingsCard, StatusDot, stateTone, stateText } from "@/components/center/primitives"
import type { PageId } from "@/components/center/navigation"

export function HomePage({ onNavigate }: { onNavigate: (page: PageId) => void }) {
  const t = useT()
  const [practice, setPractice] = useState(false)
  const [copied, setCopied] = useState("")
  const state = usePresentation((s) => s)
  const raw = usePresentationStore((s) => s.raw)
  const tasks = Array.isArray(raw?.tasks) ? raw.tasks : []
  const recent = [...tasks].reverse().slice(0, 4)
  const hotkey = raw?.hotkey || state.settings.hotkey || "Alt+Shift+Space"
  const connTone =
    state.connection === "connected" ? "success" : state.connection === "reconnecting" ? "warning" : "danger"
  const connLabel =
    state.connection === "connected"
      ? t("status.connected")
      : state.connection === "reconnecting"
        ? t("status.reconnecting")
        : t("status.disconnected")
  const engineLabel = state.brainState === "ready" ? t("status.ready") : state.brainState === "starting" ? t("status.starting") : t("status.brainError")
  const notes = raw?.brain?.notes ?? (Array.isArray(raw?.entries) ? [] : [])

  return (
    <div>
      <PageHeader title={t("home.title")} lead={t("home.lead")} />

      <div className="grid gap-3 md:grid-cols-3">
        <SettingsCard className="p-4">
          <div className="flex items-center gap-2 text-[12px] font-medium text-muted-foreground">
            <Wifi className="size-3.5" aria-hidden="true" />
            {t("home.connection")}
          </div>
          <div className="mt-2 flex items-center gap-2 text-[15px] font-semibold text-foreground">
            <StatusDot tone={connTone} />
            {connLabel}
          </div>
          <div className="mt-1 line-clamp-2 text-[12px] text-muted-foreground">{safeLogText(state.connectionDetail) || t("status.ready")}</div>
        </SettingsCard>
        <SettingsCard className="p-4">
          <div className="flex items-center gap-2 text-[12px] font-medium text-muted-foreground">
            <Activity className="size-3.5" aria-hidden="true" />
            {t("home.engine")}
          </div>
          <div className="mt-2 text-[15px] font-semibold text-foreground">{engineLabel}</div>
          <div className="mt-1 text-[12px] text-muted-foreground">
            {state.settings.backend === "opencode" ? t("models.runtimeSmart") : t("models.runtimeLegacy")}
          </div>
        </SettingsCard>
        <SettingsCard className="p-4">
          <div className="flex items-center gap-2 text-[12px] font-medium text-muted-foreground">
            <ShieldCheck className="size-3.5" aria-hidden="true" />
            {t("home.session")}
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <Badge variant={state.verified ? "default" : "secondary"} className="rounded-md">
              {state.verified ? t("home.verified") : t("status.connecting")}
            </Badge>
            {state.screenActive && (
              <Badge variant="destructive" className="rounded-md">
                {t("home.screenActive")}
              </Badge>
            )}
          </div>
          <div className="mt-1 truncate text-[12px] text-muted-foreground">
            {state.screenActive ? t("home.screenActive") : t("home.sessionIdle")}
          </div>
        </SettingsCard>
      </div>

      {!state.task?.active && <>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {!practice && <Button variant="outline" size="sm" onClick={()=>setPractice(true)}>{t("v33.practice")}</Button>}
          {state.connection === "disconnected" && <>
            <Button size="sm" onClick={()=>sendCommand({cmd:"retry_connection"})}>{t("v34.retry")}</Button>
            <Button variant="ghost" size="sm" onClick={async () => {
              const report = { connection: state.connection, engine: state.brainState === "error" ? "error" : "unavailable",
                verified: state.verified, microphone: state.audio.micAvailable, resync: state.resyncCount }
              try { await navigator.clipboard.writeText(JSON.stringify(report)); setCopied("common.copied") }
              catch { setCopied("common.error") }
            }}>{t("v34.copy")}</Button>
            <span role="status" className="text-xs">{copied && t(copied)}</span>
          </>}
        </div>
        {practice && <Practice onClose={()=>setPractice(false)} />}
      </>}
      {(raw?.queue_paused || !!raw?.queue?.length) && (
        <Button variant="outline" className="mt-3 w-full justify-between" onClick={() => onNavigate("tasks")}>
          {t(raw.queue_paused ? "v33.queuePaused" : "v33.waiting")} · {raw.queue?.length ?? 0}/4
          <ArrowRight className="size-4" />
        </Button>
      )}
      <SectionTitle>{t("home.activeTask")}</SectionTitle>
      <SettingsCard className="p-4">
        {state.task?.active ? (
          <div className="flex flex-wrap items-center gap-3">
            <div className="min-w-0 flex-1">
              <div className="truncate text-[14px] font-semibold text-foreground">{state.task.title}</div>
              <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[12px] text-muted-foreground">
                <span>{t(phaseLabelKey(state.task.phase, state.task.rawPhase))}</span>
                <span aria-hidden="true">·</span>
                <span className="truncate">{state.task.stepText}</span>
                {state.audio.captureActive && <Badge variant="secondary" className="rounded-md">{t("voice.listening")}</Badge>}
              </div>
            </div>
            <Button variant="outline" size="sm" className="rounded-full" onClick={() => onNavigate("tasks")}>
              {t("common.details")}
              <ArrowRight className="size-3.5" />
            </Button>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-3">
            <div className="min-w-0 flex-1">
              <div className="text-[14px] font-medium text-foreground">{t("home.noTask")}</div>
              <div className="mt-0.5 text-[12px] text-muted-foreground">{t("home.noTaskDesc", { hotkey })}</div>
            </div>
            <Button size="sm" className="rounded-full" onClick={() => sendCommand({ cmd: "open_quick" })}>
              <Command className="size-3.5" />
              {t("home.openCommand")}
            </Button>
          </div>
        )}
      </SettingsCard>

      <div className="mt-5 grid gap-5 lg:grid-cols-[1.25fr_1fr]">
        <div>
          <SectionTitle>{t("home.recent")}</SectionTitle>
          <SettingsCard className="p-1.5">
            {recent.length ? (
              <div className="flex flex-col">
                {recent.map((task) => (
                  <button
                    key={task.id}
                    type="button"
                    className="flex items-center gap-3 rounded-xl px-3 py-2.5 text-left transition-colors hover:bg-accent"
                    onClick={() => onNavigate("history")}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[13px] font-medium text-foreground">{task.title || t("task.fallbackTitle")}</div>
                      <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                        <StatusDot tone={stateTone(task.state)} />
                        {stateText(t, task.state)}
                      </div>
                    </div>
                    <ArrowRight className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                  </button>
                ))}
              </div>
            ) : (
              <div className="px-3 py-5 text-[12px] text-muted-foreground">{t("home.noRecent")}</div>
            )}
          </SettingsCard>
        </div>
        <div>
          <SectionTitle>{t("home.quickActions")}</SectionTitle>
          <SettingsCard className="flex flex-col gap-1 p-1.5">
            <QuickAction icon={<Command className="size-4" />} label={t("home.openCommand")} onClick={() => sendCommand({ cmd: "open_quick" })} />
            <QuickAction icon={<History className="size-4" />} label={t("home.openHistory")} onClick={() => onNavigate("history")} />
            <QuickAction icon={<Settings2 className="size-4" />} label={t("home.openSettings")} onClick={() => onNavigate("appearance")} />
          </SettingsCard>
        </div>
      </div>

      <div className="mt-5 grid gap-5 lg:grid-cols-2">
        <div>
          <SectionTitle>{t("home.privacy")}</SectionTitle>
          <SettingsCard className="divide-y divide-border p-0">
            <div className="flex items-center justify-between px-4 py-3">
              <span className="inline-flex items-center gap-2 text-[13px] text-foreground">
                <span className="grid size-7 place-items-center rounded-lg bg-muted text-muted-foreground" aria-hidden="true">
                  {state.audio.micEnabled ? <span className="size-2 animate-pulse rounded-full bg-primary" /> : <span className="size-2 rounded-full bg-muted-foreground/50" />}
                </span>
                {t("home.mic")}
              </span>
              <span className={`text-[12px] font-medium ${state.audio.micEnabled ? "text-primary" : "text-muted-foreground"}`}>
                {state.audio.micEnabled ? t("home.micActive") : t("home.micIdle")}
              </span>
            </div>
            <div className="flex items-center justify-between px-4 py-3">
              <span className="inline-flex items-center gap-2 text-[13px] text-foreground">
                <span className="grid size-7 place-items-center rounded-lg bg-muted text-muted-foreground" aria-hidden="true">
                  <Monitor className="size-3.5" />
                </span>
                {t("home.screen")}
              </span>
              <div className="text-right">
                <div className={`text-[12px] font-medium ${state.screenActive ? "text-danger" : "text-muted-foreground"}`}>
                  {state.screenActive ? t("home.screenActive") : t("home.screenIdle")}
                </div>
                {state.screenActive && <div className="text-[11px] text-muted-foreground">{t("home.screenScope", { scope: state.screenScope })}</div>}
              </div>
            </div>
          </SettingsCard>
        </div>
        <div>
          <SectionTitle>{t("home.brainNotes")}</SectionTitle>
          <SettingsCard className="p-4">
            {notes.length ? (
              <ul className="flex flex-col gap-1.5 text-[12px] text-muted-foreground">
                {notes.slice(0, 4).map((n, i) => (
                  <li key={i} className="flex gap-2">
                    <Sparkles className="mt-0.5 size-3 shrink-0" aria-hidden="true" />
                    <span className="break-words">{safeLogText(n)}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <div className="text-[12px] text-muted-foreground">{t("home.noNotes")}</div>
            )}
          </SettingsCard>
        </div>
      </div>
    </div>
  )
}

function QuickAction({ icon, label, onClick }: { icon: React.ReactNode; label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="flex items-center gap-2.5 rounded-xl px-3 py-2.5 text-left text-[13px] font-medium text-foreground transition-colors hover:bg-accent"
    >
      <span className="text-muted-foreground">{icon}</span>
      {label}
    </button>
  )
}
