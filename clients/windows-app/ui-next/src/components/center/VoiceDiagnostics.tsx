import { useEffect, useRef, useState } from "react"
import { Mic, RefreshCw, Square, Volume2 } from "lucide-react"
import { sendCommand } from "@/bridge/ipc"
import { voiceBusy, voiceStatus } from "@/bridge/voice"
import { usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"
import { Button } from "@/components/ui/button"
import { Waveform } from "@/components/floating/Waveform"
import { SettingsCard } from "./primitives"

/** The device is owned by the native recorder. Never start a second web stream. */
export function VoiceDiagnostics() {
  const t = useT()
  const voice = usePresentationStore(s=>s.raw?.voice)
  const audio = usePresentationStore(s=>s.state.audio)
  const active = usePresentationStore(s=>s.state.task?.active)
  const audioContext = useRef<AudioContext | null>(null)
  const started = useRef(false)
  const timer = useRef<number | undefined>(undefined)
  const [feedback, setFeedback] = useState("")
  const [requested, setRequested] = useState(false)
  const available = Array.isArray(voice?.devices)
  const testing = !!voice?.testing
  const busy = !!active || !!voiceBusy(voice) || audio.captureActive || audio.playbackActive || requested
  const status = voiceStatus(voice)

  function stop() {
    if (!started.current) return
    started.current = false
    clearTimeout(timer.current)
    sendCommand({cmd:"voice_test", enabled:false})
    setRequested(false)
    setFeedback("v34.testCancelled")
  }
  function test() {
    if (busy || !available || started.current) return
    if (!sendCommand({cmd:"voice_test", enabled:true})) return setFeedback("common.error")
    started.current = true
    setRequested(true)
    setFeedback("v34.binding")
    timer.current = window.setTimeout(stop, 5000)
  }
  useEffect(()=>{
    function hidden() { if (document.hidden) stop() }
    function escape(e:KeyboardEvent) { if (e.key === "Escape") stop() }
    window.addEventListener("blur", stop)
    window.addEventListener("keydown", escape)
    document.addEventListener("visibilitychange", hidden)
    return ()=>{
      stop()
      void audioContext.current?.close()
      audioContext.current = null
      window.removeEventListener("blur",stop)
      window.removeEventListener("keydown",escape)
      document.removeEventListener("visibilitychange",hidden)
    }
  }, [])
  useEffect(()=>{
    if (active || voice?.phase === "error" || audio.liveOn) stop()
  }, [active, voice?.phase, audio.liveOn])
  async function play() {
    if (busy) return
    setFeedback("")
    try {
      const ctx = audioContext.current ??= new AudioContext()
      await ctx.resume()
      if (audioContext.current !== ctx || ctx.state !== "running") return
      const wave = ctx.createOscillator()
      const gain = ctx.createGain()
      const now = ctx.currentTime
      wave.frequency.value = 440
      gain.gain.setValueAtTime(0, now)
      gain.gain.linearRampToValueAtTime(0.075, now + 0.02)
      gain.gain.linearRampToValueAtTime(0, now + 0.42)
      wave.connect(gain).connect(ctx.destination)
      wave.start()
      wave.stop(now + 0.43)
    } catch { setFeedback("v34.toneFail") }
  }
  return <SettingsCard className="my-3 p-4 text-xs" data-testid="voice-diagnostics">
    <div className="flex flex-wrap items-center gap-2">
      <label className="mr-auto font-semibold" htmlFor="mic-device">{t("v34.select")}</label>
      <select id="mic-device" className="h-8 max-w-[260px] rounded-lg border bg-background px-2"
        value={voice?.selected_device || "default"} disabled={!available || busy}
        onChange={e=>sendCommand({cmd:"voice_select",device_id:e.target.value})}>
        <option value="default">{t("v34.system")}</option>
        {voice?.devices?.filter(d=>d.id && d.id !== "default").map(d=><option key={d.id} value={d.id}>{d.label}</option>)}
      </select>
      <Button variant="ghost" size="sm" disabled={!available || busy} onClick={()=>sendCommand({cmd:"voice_refresh"})}>
        <RefreshCw className="size-3.5" />{t("v34.refresh")}
      </Button>
    </div>
    <div className="my-3 flex items-center gap-3">
      <Waveform active={testing} level={testing ? audio.level : undefined} />
      <meter min={0} max={1} aria-label={t("v34.test")} className="w-full" value={testing ? audio.level ?? 0 : 0}/>
      <span className="w-10 text-right tabular-nums">{testing && audio.level != null ? Math.round(audio.level * 100) + "%" : "—"}</span>
    </div>
    <p role="status" className="mb-3 text-muted-foreground">{t(status || feedback || (available ? "v34.testHint" : "v34.unavailable"))}</p>
    <div className="flex flex-wrap items-center gap-2">
      {requested ? <Button size="sm" variant="outline" onClick={stop}><Square className="size-3" />{t("v34.stopNow")}</Button> :
      <Button size="sm" disabled={!available || busy} onClick={test}><Mic className="size-3.5" />{t("v34.test")}</Button>}
      <Button variant="outline" size="sm" disabled={busy} onClick={play}><Volume2 className="size-3.5" />{t("v34.tone")}</Button>
      {available && <Button variant="ghost" size="sm" disabled={busy} onClick={()=>sendCommand({cmd:"voice_permissions"})}>{t("v34.permissions")}</Button>}
    </div>
  </SettingsCard>
}
