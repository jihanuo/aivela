import { VoiceDiagnostics } from "@/components/center/VoiceDiagnostics"
import { useEffect, useState } from "react"
import { Mic, Volume2 } from "lucide-react"
import { Switch } from "@/components/ui/switch"
import { Input } from "@/components/ui/input"
import { Badge } from "@/components/ui/badge"
import { languageOptions, liveProviderOptions } from "@/i18n"
import { useLang, useT } from "@/hooks/useT"
import { useSaveSettings } from "@/hooks/useSaveSettings"
import { usePresentation } from "@/stores/presentation"
import { ApiKeyField } from "@/components/center/ApiKeyField"
import { SelectField } from "@/components/center/SelectField"
import { PageHeader, SectionTitle, SettingsCard, SettingsRow } from "@/components/center/primitives"

function sttKey(spec?: string): string {
  const s = String(spec || "")
  if (s.startsWith("deepseek")) return "deepseek"
  if (s.startsWith("openai")) return "openai"
  if (s.startsWith("deepgram")) return "deepgram"
  if (s.startsWith("sherpa")) return "sherpa"
  if (s.startsWith("fake")) return "fake"
  return "off"
}

function sttSpecFor(key: string): string {
  if (key === "deepseek") return "deepseek"
  if (key === "openai") return "openai"
  if (key === "deepgram") return "deepgram"
  if (key === "sherpa") return "sherpa"
  if (key === "fake") return "fake"
  return "off"
}

export function VoicePage() {
  const t = useT()
  const lang = useLang()
  const { save, clearKey, isPending, raw } = useSaveSettings()
  const audio = usePresentation((s) => s.audio)
  const state = usePresentation((s) => s)
  const s = raw?.settings ?? {}
  const curStt = sttKey(s.stt)
  const liveProvider = String(s.live_provider || "off")
  const [hotkey, setHotkey] = useState(String(s.hotkey || "alt+shift+space"))
  const [hotkeyError, setHotkeyError] = useState("")

  useEffect(() => {
    setHotkey(String(s.hotkey || "alt+shift+space"))
  }, [s.hotkey])

  const sttOptions = [
    { value: "off", label: t("voicePage.sttOff") },
    { value: "deepseek", label: t("voicePage.sttDeepseek") },
    { value: "openai", label: t("voicePage.sttOpenai") },
    { value: "deepgram", label: t("voicePage.sttDeepgram") },
    { value: "sherpa", label: t("voicePage.sttSherpa") },
    { value: "fake", label: t("voicePage.sttFake") },
  ]

  const commitHotkey = () => {
    const next = hotkey.trim().toLowerCase()
    if (!next) {
      setHotkeyError(t("errors.invalidHotkey"))
      return
    }
    if (next === String(s.hotkey || "").toLowerCase()) return
    setHotkeyError("")
    save("hotkey", { hotkey: next }, (r) => String(r.settings?.hotkey || "").toLowerCase() === next)
  }

  const micState = String(raw?.mic || raw?.desktop?.mic || (audio.micAvailable ? "off" : "unavailable"))

  return (
    <div>
      <PageHeader title={t("voicePage.title")} lead={t("voicePage.lead")} />

      <VoiceDiagnostics />
      {!audio.micAvailable && <p role="status" className="my-2 text-xs text-warning">{t("v33.micOff")}</p>}
      {curStt === "sherpa" && <p className="my-2 text-xs text-muted-foreground">{t("v33.sherpa")}</p>}
      <SectionTitle>{t("voicePage.stt")}</SectionTitle>
      <SettingsCard>
        <SettingsRow
          title={t("voicePage.stt")}
          description={curStt === "sherpa" ? t("voicePage.sttSherpaNote") : t("voicePage.pttOnlyNote")}
        >
          <SelectField
            ariaLabel={t("voicePage.stt")}
            value={curStt}
            disabled={isPending("stt")}
            options={sttOptions}
            onChange={(v) =>
              save(
                "stt",
                { stt: sttSpecFor(v) },
                (r) => {
                  const actual = sttKey(r.settings?.stt)
                  return actual === v
                },
              )
            }
            className="w-[220px]"
          />
        </SettingsRow>
        <SettingsRow title={t("voicePage.lang")} htmlFor="voice-lang">
          <SelectField
            ariaLabel={t("voicePage.lang")}
            // Radix Select treats "" as "no selection"; "auto" stands in for the empty value.
            value={String(s.stt_language || "auto")}
            disabled={isPending("stt_language")}
            options={languageOptions(lang).map((o) => ({ ...o, value: o.value || "auto" }))}
            onChange={(v) =>
              save("stt_language", { stt_language: v === "auto" ? "" : v }, (r) => String(r.settings?.stt_language || "auto") === v)
            }
            className="w-[200px]"
          />
        </SettingsRow>
        <SettingsRow title={t("voicePage.openaiKey")}>
          <ApiKeyField
            label={t("voicePage.openaiKey")}
            saved={s.openai_key_saved === true}
            placeholder={t("voicePage.openaiPlaceholder")}
            savedPlaceholder={t("models.keyPlaceholderSaved")}
            pending={isPending("openai_key")}
            onSave={(v) =>
              save("openai_key", { openai_key: v }, (r) => r.settings?.openai_key_saved === true, { notify: t("common.saved") })
            }
            onClear={() =>
              clearKey("openai_key", "OPENAI_API_KEY", (r) => r.settings?.openai_key_saved === false, { notify: t("common.saved") })
            }
          />
        </SettingsRow>
        <SettingsRow title={t("voicePage.deepgramKey")}>
          <ApiKeyField
            label={t("voicePage.deepgramKey")}
            saved={s.deepgram_key_saved === true}
            placeholder={t("voicePage.deepgramPlaceholder")}
            savedPlaceholder={t("models.keyPlaceholderSaved")}
            pending={isPending("deepgram_key")}
            onSave={(v) =>
              save("deepgram_key", { deepgram_key: v }, (r) => r.settings?.deepgram_key_saved === true, { notify: t("common.saved") })
            }
            onClear={() =>
              clearKey("deepgram_key", "DEEPGRAM_API_KEY", (r) => r.settings?.deepgram_key_saved === false, { notify: t("common.saved") })
            }
          />
        </SettingsRow>
        <SettingsRow title={t("voicePage.voiceReplies")} description={t("voicePage.voiceRepliesDesc")}>
          <Switch
            aria-label={t("voicePage.voiceReplies")}
            checked={s.voice_replies !== false}
            disabled={isPending("voice_replies")}
            onCheckedChange={(v) =>
              save("voice_replies", { voice_replies: v }, (r) => (r.settings?.voice_replies !== false) === v)
            }
          />
        </SettingsRow>
      </SettingsCard>

      <SectionTitle>{t("voicePage.liveSection")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("voicePage.liveProvider")} description={t("voicePage.liveProviderDesc")}>
          <SelectField
            ariaLabel={t("voicePage.liveProvider")}
            value={liveProvider}
            disabled={isPending("live_provider")}
            options={liveProviderOptions(lang)}
            onChange={(v) =>
              save("live_provider", { live_provider: v }, (r) => String(r.settings?.live_provider || "off") === v)
            }
            className="w-[280px]"
          />
        </SettingsRow>
        <SettingsRow title={t("voicePage.geminiKey")} description={t("voicePage.geminiKeyHint")}>
          <ApiKeyField
            label={t("voicePage.geminiKey")}
            saved={s.gemini_key_saved === true}
            placeholder={t("voicePage.geminiPlaceholder")}
            savedPlaceholder={t("models.keyPlaceholderSaved")}
            pending={isPending("gemini_key")}
            onSave={(v) =>
              save("gemini_key", { gemini_key: v }, (r) => r.settings?.gemini_key_saved === true, { notify: t("common.saved") })
            }
            onClear={() =>
              clearKey("gemini_key", "GEMINI_API_KEY", (r) => r.settings?.gemini_key_saved === false, { notify: t("common.saved") })
            }
          />
        </SettingsRow>
        <SettingsRow title={t("voicePage.dashKey")} description={t("voicePage.dashKeyHint")}>
          <ApiKeyField
            label={t("voicePage.dashKey")}
            saved={s.dashscope_key_saved === true}
            placeholder={t("voicePage.dashPlaceholder")}
            savedPlaceholder={t("models.keyPlaceholderSaved")}
            pending={isPending("dash_key")}
            onSave={(v) =>
              save("dash_key", { dashscope_key: v }, (r) => r.settings?.dashscope_key_saved === true, { notify: t("common.saved") })
            }
            onClear={() =>
              clearKey("dash_key", "DASHSCOPE_API_KEY", (r) => r.settings?.dashscope_key_saved === false, { notify: t("common.saved") })
            }
          />
        </SettingsRow>
        <SettingsRow title={t("voicePage.liveSpeak")} description={t("voicePage.liveSpeakDesc")}>
          <Switch
            aria-label={t("voicePage.liveSpeak")}
            checked={s.live_speak !== false}
            disabled={isPending("live_speak")}
            onCheckedChange={(v) =>
              save("live_speak", { live_speak: v }, (r) => (r.settings?.live_speak !== false) === v)
            }
          />
        </SettingsRow>
      </SettingsCard>

      <SectionTitle>{t("voicePage.shortcut")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("voicePage.shortcut")} description={t("voicePage.shortcutHint")} htmlFor="voice-hotkey">
          <div className="flex flex-col items-end gap-1">
            <Input
              id="voice-hotkey"
              value={hotkey}
              onChange={(e) => {
                setHotkey(e.target.value)
                setHotkeyError("")
              }}
              onBlur={commitHotkey}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault()
                  commitHotkey()
                }
              }}
              spellCheck={false}
              autoComplete="off"
              disabled={isPending("hotkey")}
              className="h-9 w-[220px] rounded-[10px] font-mono text-[12px]"
            />
            {hotkeyError && <span className="text-[11px] text-danger">{hotkeyError}</span>}
          </div>
        </SettingsRow>
      </SettingsCard>

      <SectionTitle>{t("voicePage.deviceTitle")}</SectionTitle>
      <SettingsCard>
        <div className="flex flex-wrap items-center gap-3 py-3.5">
          <span className="grid size-9 place-items-center rounded-full bg-accent text-primary" aria-hidden="true">
            <Mic className="size-4" />
          </span>
          <div className="min-w-0 flex-1">
            <div className="text-[13px] font-medium text-foreground">
              {state.audio.micAvailable ? t("voicePage.deviceAvailable") : t("voicePage.deviceUnavailable")}
            </div>
            <div className="mt-0.5 text-[12px] text-muted-foreground">
              {t("voicePage.deviceStatus", { state: micState })} · {raw?.voice?.devices ? raw.voice.devices.find(d=>d.id===raw.voice?.selected_device)?.label || t("v34.system") : t("voicePage.deviceNote")}
            </div>
          </div>
          <Badge variant={state.audio.micAvailable ? "secondary" : "destructive"} className="rounded-md">
            <Volume2 className="size-3" aria-hidden="true" />
            {state.audio.micAvailable ? t("voice.ready") : t("voice.micUnavailable")}
          </Badge>
        </div>
      </SettingsCard>

      <SectionTitle>{t("voicePage.captionsTitle")}</SectionTitle>
      <SettingsCard>
        <p className="py-3.5 text-[12px] leading-5 text-muted-foreground">{t("voicePage.captionsNote")}</p>
      </SettingsCard>
    </div>
  )
}
