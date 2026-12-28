import { voiceStatus } from "@/bridge/voice"
import { AlertTriangle, AudioLines, Mic, Monitor, Volume2 } from "lucide-react"
import { sendCommand } from "@/bridge/ipc"
import { audioStatusKey } from "@/bridge/adapter"
import { usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"
import { Waveform } from "./Waveform"

/** Compact live-voice capsule (~128×38 DIP) shown above the idle entry. */
export function VoiceCapsule() {
  const t = useT()
  const audio = usePresentationStore((s) => s.state.audio)
  const screenActive = usePresentationStore((s) => s.state.screenActive)
  const voice = usePresentationStore(s=>s.raw?.voice)
  const statusKey = voiceStatus(voice) || audioStatusKey(audio)
  const error = audio.phase === "error" || voice?.phase === "error"
  const speaking = audio.playbackActive && !audio.captureActive
  const status =
    audio.captureActive && audio.liveOn && !audio.pttActive
      ? t("anchor.liveListening")
      : t(statusKey)
  const showWave = audio.captureActive && !error
  return (
    <button
      type="button"
      data-shape="voice"
      data-testid="voice-capsule"
      aria-label={`${status}${audio.micEnabled ? ` · ${t("anchor.privacyMic")}` : ""}`}
      title={error ? t("common.openSettings") : t("anchor.openInput")}
      className={`aivie-glass flex h-[38px] min-w-[128px] max-w-[340px] items-center justify-center gap-2 rounded-full px-3.5 text-[12px] font-medium transition-colors focus-visible:outline-2 focus-visible:outline-primary ${
        error ? "text-danger" : "text-foreground"
      }`}
      onClick={() => sendCommand({ cmd: error ? "open_settings" : "open_quick" })}
    >
      {error ? (
        <AlertTriangle className="size-4 shrink-0" />
      ) : speaking ? (
        <Volume2 className="size-4 shrink-0 text-primary" />
      ) : audio.liveOn && !audio.pttActive ? (
        <AudioLines className="size-4 shrink-0 text-[var(--brand-secondary)]" />
      ) : (
        <Mic className="size-4 shrink-0 text-primary" />
      )}
      <span className="truncate">{status}</span>
      {showWave && <Waveform level={audio.level} active={audio.captureActive} className="text-primary" />}
      {audio.bargeIn && (
        <span className="shrink-0 rounded-md bg-[color-mix(in_srgb,var(--warning)_18%,transparent)] px-1.5 py-0.5 text-[10px] font-semibold text-warning">
          {t("voice.interrupted")}
        </span>
      )}
      {audio.micEnabled && <Mic className="size-3 shrink-0 text-primary" aria-label={t("anchor.privacyMic")} />}
      {screenActive && (
        <Monitor className="size-3.5 shrink-0 text-danger" aria-label={t("anchor.privacyScreen")} data-testid="privacy-screen-indicator" />
      )}
    </button>
  )
}
