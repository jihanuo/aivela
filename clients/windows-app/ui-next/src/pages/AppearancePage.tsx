import { EyeOff, PanelTop } from "lucide-react"
import { Switch } from "@/components/ui/switch"
import { SailMark } from "@/components/brand/BrandMark"
import { useT } from "@/hooks/useT"
import { useSaveSettings } from "@/hooks/useSaveSettings"
import { SelectField, type Option } from "@/components/center/SelectField"
import { PageHeader, SectionTitle, SettingsCard, SettingsRow } from "@/components/center/primitives"

export function AppearancePage() {
  const t = useT()
  const { save, isPending, raw } = useSaveSettings()
  const s = raw?.settings ?? {}
  const entry = s.idle_visibility === "tray" ? "tray" : s.idle_visibility === "bar" ? "bar" : "icon"

  const themeOptions: Option[] = [
    { value: "system", label: t("appearance.themeSystem") },
    { value: "light", label: t("appearance.themeLight") },
    { value: "dark", label: t("appearance.themeDark") },
  ]
  const materialOptions: Option[] = [
    { value: "auto", label: t("appearance.materialAuto") },
    { value: "acrylic", label: t("appearance.materialAcrylic") },
    { value: "mica", label: t("appearance.materialMica") },
    { value: "tint", label: t("appearance.materialTint") },
    { value: "solid", label: t("appearance.materialSolid") },
  ]
  const languageOptions2: Option[] = [
    { value: "system", label: t("appearance.langSystem") },
    { value: "en", label: t("appearance.langEn") },
    { value: "zh-CN", label: t("appearance.langZh") },
  ]
  const feedbackOptions: Option[] = [
    { value: "quiet", label: t("appearance.feedbackQuiet") },
    { value: "collaborative", label: t("appearance.feedbackCollab") },
    { value: "guided", label: t("appearance.feedbackGuided") },
  ]
  const entryOptions = [
    { value: "icon", title: t("appearance.entryIcon"), desc: t("appearance.entryIconDesc"), icon: <SailMark className="size-4" /> },
    { value: "bar", title: t("appearance.entryBar"), desc: t("appearance.entryBarDesc"), icon: <PanelTop className="size-4" /> },
    { value: "tray", title: t("appearance.entryTray"), desc: t("appearance.entryTrayDesc"), icon: <EyeOff className="size-4" /> },
  ] as const

  return (
    <div>
      <PageHeader title={t("appearance.title")} lead={t("appearance.lead")} />

      <SectionTitle>{t("appearance.theme")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("appearance.theme")} description={t("appearance.themeHint")}>
          <SelectField
            ariaLabel={t("appearance.theme")}
            value={String(s.theme || "system")}
            disabled={isPending("theme")}
            options={themeOptions}
            onChange={(v) => save("theme", { theme: v }, (r) => String(r.settings?.theme || "system") === v)}
            className="w-[180px]"
          />
        </SettingsRow>
        <SettingsRow title={t("appearance.material")} description={t("appearance.materialHint")}>
          <SelectField
            ariaLabel={t("appearance.material")}
            value={String(s.material || "auto")}
            disabled={isPending("material")}
            options={materialOptions}
            onChange={(v) => save("material", { material: v }, (r) => String(r.settings?.material || "auto") === v)}
            className="w-[200px]"
          />
        </SettingsRow>
        <div className="py-3 text-[12px] leading-5 text-muted-foreground">{t("appearance.transparencyNote")}</div>
      </SettingsCard>

      <SectionTitle>{t("appearance.entry")}</SectionTitle>
      <div className="grid gap-3 md:grid-cols-3" id="entry-choice">
        {entryOptions.map((opt) => {
          const on = entry === opt.value
          return (
            <button
              key={opt.value}
              type="button"
              data-entry={opt.value}
              aria-pressed={on}
              disabled={isPending("idle_visibility")}
              onClick={() => {
                if (on) return
                save("idle_visibility", { idle_visibility: opt.value }, (r) => String(r.settings?.idle_visibility || "") === opt.value)
              }}
              className={`rounded-2xl border px-4 py-3 text-left transition-colors disabled:opacity-60 ${
                on
                  ? "border-primary bg-accent shadow-[inset_0_0_0_1px_var(--primary)]"
                  : "border-border bg-card hover:bg-accent/50"
              }`}
            >
              <span className={`inline-grid size-8 place-items-center rounded-xl ${on ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground"}`}>
                {opt.icon}
              </span>
              <span className="mt-2.5 block text-[13px] font-medium text-foreground">{opt.title}</span>
              <span className="mt-0.5 block text-[11.5px] leading-4 text-muted-foreground">{opt.desc}</span>
            </button>
          )
        })}
      </div>
      <p className="mt-2 text-[11.5px] text-muted-foreground">{t("appearance.entryHint")} · {t("appearance.anchorHint")}</p>

      <SectionTitle>{t("appearance.language")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("appearance.language")} description={t("appearance.languageHint")}>
          <SelectField
            ariaLabel={t("appearance.language")}
            value={String(s.language || "system")}
            disabled={isPending("language")}
            options={languageOptions2}
            onChange={(v) => save("language", { language: v }, (r) => String(r.settings?.language || "system") === v)}
            className="w-[180px]"
          />
        </SettingsRow>
        <SettingsRow title={t("appearance.feedback")} description={t("appearance.feedbackHint")}>
          <SelectField
            ariaLabel={t("appearance.feedback")}
            value={String(s.feedback_mode || "collaborative")}
            disabled={isPending("feedback_mode")}
            options={feedbackOptions}
            onChange={(v) =>
              save("feedback_mode", { feedback_mode: v }, (r) => String(r.settings?.feedback_mode || "collaborative") === v)
            }
            className="w-[180px]"
          />
        </SettingsRow>
      </SettingsCard>

      <SectionTitle>{t("appearance.reduced")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("appearance.reduced")} description={t("appearance.reducedDesc")}>
          <Switch
            aria-label={t("appearance.reduced")}
            checked={s.reduced_motion === true}
            disabled={isPending("reduced_motion")}
            onCheckedChange={(v) => save("reduced_motion", { reduced_motion: v }, (r) => (r.settings?.reduced_motion === true) === v)}
          />
        </SettingsRow>
        <SettingsRow title={t("appearance.hideResult")} description={t("appearance.hideResultDesc")}>
          <Switch
            aria-label={t("appearance.hideResult")}
            checked={s.auto_hide_result !== false}
            disabled={isPending("auto_hide_result")}
            onCheckedChange={(v) => save("auto_hide_result", { auto_hide_result: v }, (r) => (r.settings?.auto_hide_result !== false) === v)}
          />
        </SettingsRow>
        <SettingsRow title={t("appearance.autoQuiet")} description={t("appearance.autoQuietDesc")}>
          <Switch
            aria-label={t("appearance.autoQuiet")}
            checked={s.auto_quiet_fullscreen !== false}
            disabled={isPending("auto_quiet_fullscreen")}
            onCheckedChange={(v) =>
              save("auto_quiet_fullscreen", { auto_quiet_fullscreen: v }, (r) => (r.settings?.auto_quiet_fullscreen !== false) === v)
            }
          />
        </SettingsRow>
      </SettingsCard>
      <p className="mt-3 text-[11.5px] text-muted-foreground">{t("appearance.unifiedNote")}</p>
    </div>
  )
}
