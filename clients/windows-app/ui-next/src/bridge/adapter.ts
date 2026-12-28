import { resolveLanguage, translate, type Lang } from "@/i18n"
import type {
  AivelaEvent,
  AudioState,
  Capabilities,
  ConnectionPhase,
  ExternalTask,
  Notice,
  PresentationState,
  ProjectedTask,
  RawSnapshot,
  RawTranscript,
  SettingsSnapshot,
  TaskPhase,
  TaskStep,
  TaskView,
} from "./contracts"

const ACTIVE_PHASES: TaskPhase[] = [
  "queued",
  "running",
  "pausing",
  "paused",
  "awaiting_confirmation",
  "stopping",
]

function str(v: unknown): string {
  return typeof v === "string" ? v : v == null ? "" : String(v)
}

function finite(v: unknown): number | undefined {
  return typeof v === "number" && Number.isFinite(v) ? v : undefined
}

export function normalizeTheme(raw: unknown): "system" | "light" | "dark" {
  const v = str(raw).trim().toLowerCase()
  return v === "light" || v === "dark" ? v : "system"
}

export function normalizeEntryStyle(raw: unknown): "icon" | "bar" | "tray" {
  const v = str(raw).trim().toLowerCase()
  if (v === "bar" || v === "tray") return v
  if (v === "hidden") return "bar" // legacy migration used by Rust too
  return "icon"
}

export function normalizePhase(rawPhase: string, confirmationPending: boolean): TaskPhase {
  const p = str(rawPhase).trim().toLowerCase().replace(/[-\s]+/g, "_")
  if (p === "planning" || p === "plan") return "running"
  if (p === "running" || p === "active" || p === "executing" || p === "recovering" || p === "revising" || p === "updating") {
    return "running"
  }
  if (p === "waiting" || p === "awaiting" || p === "queued") {
    return confirmationPending ? "awaiting_confirmation" : "queued"
  }
  if (p === "needs_approval" || p === "approval" || p === "awaiting_approval" || p === "awaiting_confirmation") {
    return "awaiting_confirmation"
  }
  if (p === "pausing") return "pausing"
  if (p === "paused") return "paused"
  if (p === "cancelling" || p === "canceling" || p === "stopping") return "stopping"
  if (p === "done" || p === "completed" || p === "complete") return "completed"
  if (p === "failed" || p === "error") return "failed"
  if (p === "stopped" || p === "cancelled" || p === "canceled" || p === "aborted") return "cancelled"
  return "idle"
}

export function phaseLabelKey(phase: TaskPhase, rawPhase: string): string {
  if (phase === "awaiting_confirmation") return "task.awaitingConfirmation"
  if (phase === "running") {
    const p = str(rawPhase).toLowerCase()
    if (p === "planning" || p === "plan") return "task.running"
    if (p === "revising" || p === "updating") return "task.revising"
    if (p === "recovering") return "task.running"
  }
  return `task.${phase}`
}

export function stepKind(status: string): "ok" | "error" | "running" | "idle" {
  const s = str(status).toLowerCase()
  if (["succeeded", "success", "ok", "done", "completed", "verified"].includes(s)) return "ok"
  if (["failed", "error", "denied", "rejected", "timeout"].includes(s)) return "error"
  if (["pending", "running", "in_progress", "queued", "awaiting_confirm", "needs_approval", "waiting"].includes(s)) {
    return "running"
  }
  return "idle"
}

export function stepLabelKey(operation: string, status = ""): string {
  const op = str(operation).split(/[:/]/)[0].trim().toLowerCase()
  const st = str(status).toLowerCase()
  if (st === "awaiting_confirm" || st === "needs_approval") return "task.step.confirm"
  if (op === "observe") return "task.step.observe"
  if (op === "plan") return "task.step.plan"
  if (op === "act") return "task.step.act"
  if (op === "verify") return "task.step.verify"
  if (op === "confirm") return "task.step.confirm"
  if (op === "recover") return "task.step.recover"
  return "task.step.generic"
}

function projectSteps(steps: TaskStep[] | undefined, lang: Lang) {
  const list = Array.isArray(steps) ? steps.slice(-20) : []
  return list.map((s) => {
    const kind = stepKind(s.status)
    const label = translate(lang, stepLabelKey(s.operation, s.status))
    const op = str(s.operation).split(/[:/]/)[0].trim().toLowerCase()
    const technical = [op || "step", str(s.status) || "unknown", `rev ${s.revision ?? 0}`].join(" · ")
    return {
      id: str(s.action_id) || `${s.revision}-${s.updated_at}`,
      label,
      status: str(s.status) || "unknown",
      kind,
      technical,
    }
  })
}

function pickTask(raw: RawSnapshot, confirmationPending: boolean, lang: Lang): ProjectedTask | null {
  const base: TaskView | null =
    raw.task ?? raw.desktop?.task ?? raw.session?.task ?? null
  const run: ExternalTask | null = raw.run && typeof raw.run === "object" && (!base || (base.id === raw.run.id && (base.revision == null || base.revision === raw.run.revision))) ? raw.run : null
  const id = str(base?.id ?? run?.id)
  if (!id) return null
  const rawPhase = str(base?.phase ?? run?.phase ?? "idle")
  const phase = normalizePhase(rawPhase, confirmationPending)
  const active = ACTIVE_PHASES.includes(phase)
  const steps = projectSteps(run?.steps, lang)
  const currentStep =
    [...steps].reverse().find((s) => s.kind === "running") ?? steps[steps.length - 1] ?? null
  let stepText = currentStep?.label ?? ""
  if (!stepText) {
    if (phase === "awaiting_confirmation") stepText = translate(lang, "task.step.confirm")
    else if (phase === "paused") stepText = translate(lang, "task.paused")
    else if (phase === "queued") stepText = translate(lang, "task.queued")
    else if (phase === "pausing") stepText = translate(lang, "task.pausing")
    else if (phase === "stopping") stepText = translate(lang, "task.stopping")
    else if (phase === "failed") stepText = translate(lang, "task.failed")
    else if (phase === "completed") stepText = translate(lang, "task.completed")
    else if (phase === "cancelled") stepText = translate(lang, "task.cancelled")
    else stepText = translate(lang, "task.step.generic")
  }
  const tasks = Array.isArray(raw.tasks) ? raw.tasks : []
  const otherTasks = tasks.filter((x) => x && str(x.id) !== id)
  const queuedCount = raw.queue?.length ?? otherTasks.filter((x) => {
    const s = str(x.state).toLowerCase()
    return s === "queued" || s === "waiting"
  }).length
  const listing = tasks.find((x) => x && str(x.id) === id)
  const title =
    str(base?.title) || str(run?.title) || str(listing?.title) || str(raw.current_task) || translate(lang, "task.fallbackTitle")
  const caps: Capabilities = raw.capabilities ?? raw.desktop?.capabilities ?? {}
  const verifiedCount = finite(base?.verified_count) ?? finite(run?.verified_count)
  const total = finite(base?.total) ?? finite(run?.total)
  return {
    id,
    revision: finite(base?.revision) ?? finite(run?.revision) ?? 0,
    phase,
    rawPhase,
    title,
    active,
    paused: phase === "paused",
    awaitingConfirmation: phase === "awaiting_confirmation",
    stepText,
    steps,
    completedCount: steps.filter((s) => s.kind === "ok").length,
    totalSteps: steps.length,
    verifiedCount,
    total,
    app: str(run?.app) || str(raw.private_app),
    mode: str(run?.mode) || str(raw.mode),
    startedAt: finite(run?.started_at),
    finishedAt: finite(run?.finished_at),
    resultSummary: str(run?.result_summary),
    lastError: str(run?.last_error),
    capabilities: caps,
    othersCount: otherTasks.length,
    queuedCount,
  }
}

/** Merge snapshot transcript lines: finals replace earlier partials; partials never enter history. */
export function projectTranscripts(items: RawTranscript[] | undefined) {
  const history: RawTranscript[] = []
  let partial: RawTranscript | null = null
  let final: RawTranscript | null = null
  const list = Array.isArray(items) ? items : []
  for (const item of list) {
    if (!item || typeof item !== "object") continue
    const text = str(item.text)
    if (!text.trim()) continue
    const line: RawTranscript = { role: str(item.role) || "other", text, is_final: item.is_final === true }
    if (line.is_final) {
      // A final replaces the current partial of the same role/utterance order;
      // the backend snapshot carries no utterance id, so role + sequence order
      // is the only trustworthy key available.
      if (partial && partial.role === line.role) partial = null
      final = line
      history.push(line)
      if (history.length > 40) history.splice(0, history.length - 40)
    } else {
      partial = line
    }
  }
  return { final, partial, history }
}

function lastSpeechEventInterrupted(events: AivelaEvent[] | undefined): boolean {
  const list = Array.isArray(events) ? events : []
  for (let i = list.length - 1; i >= 0; i--) {
    const e = list[i]
    if (!e || typeof e !== "object") continue
    const kind = str(e.kind)
    if (!kind.startsWith("speech.")) continue
    const p = e.payload && typeof e.payload === "object" ? e.payload : {}
    return (
      p.interrupted === true ||
      p.barge_in === true ||
      p.bargeIn === true ||
      str(p.outcome).toLowerCase() === "interrupted"
    )
  }
  return false
}

function adaptAudio(raw: RawSnapshot, settings: SettingsSnapshot, bargeInEvent: boolean): AudioState {
  const mic = str(raw.mic ?? raw.desktop?.mic).toLowerCase()
  const speech = str(raw.speech ?? raw.desktop?.speech).toLowerCase()
  const liveOn = raw.voice?.live === true || raw.live_enabled === true || raw.live?.on === true
  const liveSupported =
    raw.live_available === true || settings.live_available === true || liveOn
  const liveError = str(raw.live_error ?? raw.live?.error).trim()
  const pttError = str(raw.ptt_error ?? raw.ptt?.error).trim()
  const micAvailable = raw.mic_available !== false && mic !== "unavailable"
  const pttActive = raw.voice ? raw.voice.phase === "recording" : raw.ptt?.recording === true
  const captureActive = pttActive || raw.voice?.testing === true || mic === "listening" || liveOn
  const playbackActive = speech === "playing" || speech === "interrupting"
  const transcript = projectTranscripts(raw.transcripts)
  const hasPartial = !!transcript.partial
  let error: string | null = null
  if (mic === "unavailable") error = "micUnavailable"
  else if (mic === "error") error = "micError"
  else if (liveError) error = "liveError"
  else if (pttError) error = "micError"
  const bargeIn = playbackActive && speech === "interrupting" ? true : bargeInEvent
  let phase: AudioState["phase"]
  if (error && !captureActive && !playbackActive) phase = "error"
  else if (captureActive) phase = hasPartial ? "transcribing" : "listening"
  else if (playbackActive) phase = "speaking"
  else if (liveSupported || micAvailable) phase = "ready"
  else phase = "off"
  const level = finite(raw.mic_level)
  return {
    phase,
    micEnabled: captureActive,
    micAvailable,
    captureActive,
    playbackActive,
    liveSupported,
    liveOn,
    pttActive,
    bargeIn,
    level: level != null ? Math.max(0, Math.min(1, level)) : undefined,
    error,
  }
}

function adaptConnection(raw: RawSnapshot): { connection: ConnectionPhase; detail: string; brainState: string; verified: boolean } {
  const brainState = str(raw.brain?.state)
  const brainError = str(raw.brain_error ?? raw.brain?.error)
  const sessionPhase = str(raw.session?.phase ?? raw.session_phase)
  const detail = str(raw.session_detail ?? raw.session?.detail)
  const verified = raw.session?.verified === true
  if (brainState === "error" || brainError || sessionPhase === "error") {
    return {
      connection: "disconnected",
      detail: brainError || detail || "disconnected",
      brainState: brainState || "error",
      verified,
    }
  }
  const lowDetail = detail.toLowerCase()
  if (
    brainState === "starting" ||
    (!brainState && (lowDetail.includes("start") || lowDetail.includes("connect") || lowDetail.includes("reconnect")))
  ) {
    return { connection: "reconnecting", detail, brainState: brainState || "starting", verified }
  }
  return { connection: "connected", detail, brainState: brainState || "ready", verified }
}

export interface AdaptOptions {
  prefersDark?: boolean
  languageOverride?: string
}

export function adaptSnapshot(rawInput: RawSnapshot, opts: AdaptOptions = {}): PresentationState {
  const raw: RawSnapshot = rawInput && typeof rawInput === "object" ? rawInput : {}
  const settings: SettingsSnapshot = raw.settings && typeof raw.settings === "object" ? raw.settings : {}
  const theme = normalizeTheme(raw.theme ?? settings.theme)
  const prefersDark = opts.prefersDark ?? false
  const resolvedDark = theme === "dark" || (theme === "system" && prefersDark)
  const language: Lang = opts.languageOverride
    ? resolveLanguage(opts.languageOverride)
    : resolveLanguage(raw.language ?? settings.language)
  const confirmationPending = raw.confirmation_pending === true || !!raw.confirm
  const task = pickTask(raw, confirmationPending, language)
  const events = Array.isArray(raw.events) ? raw.events.filter((e) => e && typeof e === "object") : []
  const bargeInEvent = lastSpeechEventInterrupted(events)
  const audio = adaptAudio(raw, settings, bargeInEvent)
  const conn = adaptConnection(raw)
  const transcript = projectTranscripts(raw.transcripts)
  const turn = raw.voice
  if (turn?.utterance_id) {
    const same = !turn.task_id || (task?.id === turn.task_id && task.revision === turn.revision)
    transcript.partial = same && (turn.phase === "recording" || turn.phase === "finalizing") && turn.partial
      ? {role:"user", text:turn.partial, is_final:false} : null
  }
  const notice: Notice | null =
    raw.notice && typeof raw.notice === "object" && (raw.notice.kind === "result" || raw.notice.kind === "error" || raw.notice.kind === "info")
      ? raw.notice
      : null
  const screenActive = raw.screen?.state === "streaming"
  const targetLabel = (raw.target && raw.target.valid ? str(raw.target.label) : "")
  const entryStyle = normalizeEntryStyle(raw.entry_style ?? settings.idle_visibility)
  const material = str(raw.material ?? settings.material ?? "auto") || "auto"
  const privateApp = str(raw.private_app ?? settings.private_app)
  const mode = str(raw.effective_mode ?? raw.mode ?? settings.mode ?? "dry-run") || "dry-run"
  return {
    sessionId: raw.session_generation != null ? `session-${raw.session_generation}` : raw.generation != null ? `gen-${raw.generation}` : "current",
    sequence: finite(raw.events_seq) ?? finite(raw.seq) ?? 0,
    connection: conn.connection,
    connectionDetail: conn.detail,
    brainState: conn.brainState,
    verified: conn.verified,
    task,
    audio,
    transcript,
    notice,
    screenActive,
    screenScope: str(raw.screen?.scope_label) || privateApp || translate(language, "command.fullScreen"),
    targetLabel,
    entryStyle,
    theme,
    resolvedDark,
    material,
    reducedMotion: raw.reduced_motion === true || settings.reduced_motion === true,
    language,
    settings,
    privateApp,
    mode,
    surface: str(raw.surface),
    events: events.slice(-60),
    eventsSeq: finite(raw.events_seq) ?? 0,
    resyncCount: finite(raw.events_resync_count) ?? 0,
  }
}

export function taskIsActive(state: PresentationState): boolean {
  return !!state.task?.active
}

export function taskControlAllowed(
  task: ProjectedTask | null,
  action: "pause" | "resume" | "cancel" | "revise",
): boolean {
  if (!task || !task.active) return false
  const caps = task.capabilities ?? {}
  if (action === "cancel") return caps.cancel === true
  if (action === "revise") return caps.revise === true
  if (action === "resume") return task.paused && caps.resume === true
  return !task.paused && caps.pause === true
}

export function audioStatusKey(audio: AudioState): string {
  if (audio.phase === "error") return audio.error ? `voice.${audio.error}` : "voice.micError"
  if (audio.phase === "transcribing") return "voice.transcribing"
  if (audio.phase === "listening") return "voice.listening"
  if (audio.phase === "speaking") return "voice.speaking"
  if (audio.phase === "ready") return "voice.ready"
  return "voice.off"
}
