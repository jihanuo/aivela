import { useEffect, useState } from "react"
import { Cpu, KeyRound, Loader2 } from "lucide-react"
import { Input } from "@/components/ui/input"
import { Badge } from "@/components/ui/badge"
import { useT } from "@/hooks/useT"
import { useSaveSettings } from "@/hooks/useSaveSettings"
import { usePresentationStore } from "@/stores/presentation"
import { ApiKeyField } from "@/components/center/ApiKeyField"
import { SelectField } from "@/components/center/SelectField"
import { PageHeader, SectionTitle, SettingsCard, SettingsRow } from "@/components/center/primitives"

export function ModelsPage() {
  const t = useT()
  const { save, clearKey, isPending, raw } = useSaveSettings()
  const providers = raw?.providers ?? []
  const s = raw?.settings ?? {}
  const providerId = String(s.provider || "deepseek")
  const provider = providers.find((p) => p.id === providerId)
  const [model, setModel] = useState(String(s.model || ""))

  useEffect(() => {
    setModel(String(s.model || ""))
  }, [s.model, providerId])

  const commitModel = () => {
    const next = model.trim()
    const fallback = provider?.default_model || ""
    const expected = next || fallback
    if (expected === String(s.model || "")) return
    save(
      "model",
      { model: next },
      (r) => String(r.settings?.model || "") === expected,
    )
  }

  const providerOptions = providers.map((p) => ({
    value: p.id,
    label: p.id === "deepseek" ? p.name : p.name + " · " + t("models.runtimeLegacy"),
  }))
  const runtimeOptions = [
    { value: "opencode", label: t("models.runtimeSmart") },
    { value: "native", label: t("models.runtimeLegacy") },
  ]

  return (
    <div>
      <PageHeader title={t("models.title")} lead={t("models.lead")} />

      <SectionTitle>{t("models.provider")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("models.provider")} htmlFor="model-provider">
          <SelectField
            ariaLabel={t("models.provider")}
            value={providerId}
            disabled={isPending("provider") || !providers.length}
            options={providerOptions}
            onChange={(v) => {
              if (v === providerId) return
              const next = providers.find((p) => p.id === v)
              const nextModel = next?.default_model || ""
              setModel(nextModel)
              save(
                "provider",
                { provider: v, model: nextModel, ...(v === "deepseek" ? {} : { backend: "native" }) },
                (r) => String(r.settings?.provider || "") === v && String(r.settings?.model || "") === nextModel &&
                  (v === "deepseek" || r.settings?.backend === "native"),
              )
            }}
            className="w-[220px]"
          />
        </SettingsRow>
        <SettingsRow title={t("models.model")} description={provider ? `${provider.name} · ${provider.default_model}` : undefined} htmlFor="model-name">
          <div className="relative">
            <Input
              id="model-name"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              onBlur={commitModel}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault()
                  commitModel()
                }
              }}
              autoComplete="off"
              spellCheck={false}
              disabled={isPending("model")}
              placeholder={provider?.default_model || ""}
              className="h-9 w-[260px] rounded-[10px]"
            />
            {isPending("model") && <Loader2 className="absolute right-2.5 top-1/2 size-3.5 -translate-y-1/2 animate-spin text-muted-foreground" aria-hidden="true" />}
          </div>
        </SettingsRow>
        {provider?.key_env ? (
          <SettingsRow
            title={
              <span className="inline-flex items-center gap-2">
                {t("models.apiKey")}
                {s.key_saved === true && (
                  <Badge variant="secondary" className="rounded-md px-1.5 py-0 text-[10px]">
                    {t("models.keySaved")}
                  </Badge>
                )}
              </span>
            }
            description={provider.key_hint || undefined}
          >
            <ApiKeyField
              key={providerId}
              label={`${provider.name} ${t("models.apiKey")}`}
              saved={s.key_saved === true}
              placeholder={provider.name ? t("models.keyPaste", { name: provider.name }) : t("models.keyEnter")}
              savedPlaceholder={t("models.keyPlaceholderSaved")}
              pending={isPending("api_key")}
              onSave={(v) =>
                save("api_key", { api_key: v }, (r) => r.settings?.key_saved === true, { notify: t("common.saved") })
              }
              onClear={() =>
                clearKey("api_key", provider.key_env || "", (r) => r.settings?.key_saved === false, { notify: t("common.saved") })
              }
            />
          </SettingsRow>
        ) : (
          <SettingsRow title={t("models.apiKey")}>
            <span className="inline-flex items-center gap-1.5 text-[12px] text-muted-foreground">
              <KeyRound className="size-3.5" aria-hidden="true" />
              {t("models.noKeyNeeded")}
            </span>
          </SettingsRow>
        )}
      </SettingsCard>

      <SectionTitle>{t("models.runtime")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("models.runtime")} description={t(providerId === "deepseek" ? "models.runtimeHint" : "models.nativeOnly")}>
          <SelectField
            ariaLabel={t("models.runtime")}
            value={String(s.backend || "opencode")}
            disabled={isPending("backend") || isPending("provider") || (providerId !== "deepseek" && s.backend === "native")}
            options={providerId === "deepseek" ? runtimeOptions : runtimeOptions.filter(o => o.value === "native" || s.backend === "opencode")}
            onChange={(v) => {
              if (v === "opencode" && providerId !== "deepseek") return
              save("backend", { backend: v }, (r) => String(r.settings?.backend || "opencode") === v)
            }}
            className="w-[220px]"
          />
        </SettingsRow>
        <SettingsRow title={t("models.executable")} description={t("models.bundledEngine")}>
          <span className="inline-flex items-center gap-1.5 text-[12px] text-muted-foreground">
            <Cpu className="size-3.5" aria-hidden="true" />
            {t("models.saved")}
          </span>
        </SettingsRow>
      </SettingsCard>
    </div>
  )
}
