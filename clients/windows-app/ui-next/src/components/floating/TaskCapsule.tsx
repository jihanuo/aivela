import { voiceStatus, voiceMatches, voiceBusy, resumeNeedsReview } from "@/bridge/voice"
import { control } from "@/stores/commands"
import { useEffect, useState } from "react"
import {
  Hand,
  ScanLine,
  Volume2,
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
import { Waveform } from "./Waveform"
import { useT } from "@/hooks/useT"

export function TaskCapsule() {
  const t = useT()
  const task = usePresentation((s) => s.task)
  const voice = usePresentationStore(s=>voiceMatches(s.raw?.voice,s.state) ? s.raw?.voice : undefined)
  const status = voiceStatus(voice)
  const audio = usePresentation((s) => s.audio)
  const canListen = usePresentationStore(s =>
    (s.raw?.capabilities ?? s.raw?.desktop?.capabilities)?.bound_live_available === true)
  const screenActive = usePresentation((s) => s.screenActive)
  const connection = usePresentation((s) => s.connection)
  const detailsOpen = usePresentationStore((s) => s.detailsOpen)
  const toggleDetails = usePresentationStore((s) => s.toggleDetails)
  const pending = usePresentationStore((s) => s.pending)
  const revisionAppliedAt = usePresentationStore((s) => s.revisionAppliedAt)
  const [showApplied, setShowApplied] = useState(false)
  useEffect(() => {
    if (!revisionAppliedAt) { setShowApplied(false); return }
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
    disconnected || voiceBusy(voice) || (paused && resumeNeedsReview(voice)) ||
    !!pending ||
    task.phase === "pausing" ||
    task.phase === "stopping" ||
    !(paused ? task.capabilities.resume === true : task.capabilities.pause === true)
  const stopDisabled =
    disconnected ||
    !task.capabilities.cancel ||
    pending?.kind === "cancel" ||
    task.phase === "stopping"


  const taken = voice?.pause_reasons?.includes("user_takeover")
  const checking = resumeNeedsReview(voice)
  const changing = audio.liveOn && voice?.pause_reasons?.includes("voice")
  const summary = task.phase === "stopping" || pending?.kind === "cancel" ? t("task.stopping")
    : disconnected ? t("status.disconnected")
    : pending?.kind === "resume" && taken && !checking ? t("v35.recheck")
    : changing && !checking && !taken ? t("v35.onHold")
    : status === "v34.manual" && voice?.pause_reasons?.includes("user_takeover") ? t("v35.taken")
    : status === "v34.blocked" && audio.captureActive ? t("v35.readyForChange")
    : status ? t(status)
    : pending || task.phase !== "running" || /revising|updating/i.test(task.rawPhase)
      ? t(phaseKey) : task.stepText || t(phaseKey)
  const waiting = checking || task.phase === "awaiting_confirmation" || task.phase === "queued"
  const mode = disconnected ? "offline" : checking ? "review" : taken ? "human" : waiting ? "review" : changing ? "changing"
    : paused ? "paused" : audio.captureActive ? "listening" : "working"
  const Icon = checking ? Hourglass : taken ? Hand : waiting ? Hourglass : paused ? Pause : audio.playbackActive ? Volume2 : ScanLine
  const title = voice?.anchor_label || task.title
  const feedback = audio.bargeIn ? t("voice.interrupted") : audio.playbackActive ? t("voice.speaking")
    : showApplied && !status ? t("task.appliedChange") : null
  return (
    <section data-shape="task-capsule" data-testid="task-capsule" data-mode={mode}
      aria-label={task.title} className="aivie-glass rt-rail">
      <span className="rt-signal" key={mode}>
        {audio.captureActive && !checking && !taken && !disconnected
          ? <Waveform active level={audio.level} /> : <Icon size={17} aria-hidden="true" />}
      </span>
      <button type="button" className="min-w-0 flex-1 text-left" aria-expanded={detailsOpen}
        aria-label={t("common.details")} onClick={toggleDetails}>
        <span className="flex items-center gap-1 text-[11px] leading-4 text-muted-foreground">
          {audio.captureActive && !audio.liveOn && <span className="rt-mic" title={t("anchor.privacyMic")}>
            <Mic size={11} aria-hidden="true" />{t(audio.phase === "transcribing" ? "voice.transcribing" : "voice.listening")}
          </span>}
          {audio.liveOn && <span className="rt-mic" title={t("anchor.privacyMic")}>
            <span className="size-1.5 rounded-full bg-current" aria-hidden="true" />Live
          </span>}
          {screenActive && <Monitor className="shrink-0 text-danger" size={13}
            data-testid="privacy-screen-indicator" aria-label={t("anchor.captureOn")} />}
          {feedback && <span className="shrink-0 text-foreground">{feedback}</span>}
          <span className="truncate" title={title}>{title}</span>
          {task.othersCount > 0 && <span className="shrink-0">+{task.othersCount}</span>}
          {detailsOpen ? <ChevronDown size={12} className="shrink-0" /> : <ChevronUp size={12} className="shrink-0" />}
        </span>
        <span className="block truncate text-[13px] font-semibold leading-5" title={summary} role="status">
          {summary}
        </span>
      </button>
      {disconnected && <button className="text-xs text-danger" onClick={()=>sendCommand({cmd:"stop"})}>{t("v33.emergency")}</button>}
      {task.queuedCount > 0 && !disconnected && <button type="button" className="size-7 shrink-0 rounded-full bg-muted text-xs"
        aria-label={t("task.queuedTasks", {n:task.queuedCount})}
        onClick={() => sendCommand({cmd:"open_manager", tab:"tasks"})}>{task.queuedCount}</button>}
      {(audio.liveOn || (canListen && audio.liveSupported && audio.micAvailable && !paused && !disconnected)) &&
        <button type="button" data-testid="task-live" className="rt-live"
          aria-pressed={audio.liveOn}
          aria-label={t(audio.liveOn ? "v35.liveStop" : "v35.liveStart")}
          title={t(audio.liveOn ? "v35.liveStop" : "v35.liveStart")}
          disabled={!audio.liveOn && (!!pending || voiceBusy(voice) || audio.captureActive)}
          onClick={() => sendCommand({cmd:"live", on:!audio.liveOn})}>
          <Mic size={15} aria-hidden="true" />
        </button>}
      {!detailsOpen && <div className="rt-controls flex shrink-0 items-center gap-1">
        <button
          type="button"
          data-testid="task-pause"
          className="grid size-8 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-35"
          disabled={pauseDisabled}
          aria-label={paused ? t("task.resume") : t("task.pause")}
          title={paused ? t("task.resume") : t("task.pause")}
          onClick={() => control(task, paused ? "resume" : "pause")}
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
          onClick={() => control(task, "cancel")}
        >
          {pending?.kind === "cancel" ? <Loader2 className="size-3.5 animate-spin" /> : <Square className="size-3" fill="currentColor" />}
        </button>
      </div>}
    </section>
  )
}
