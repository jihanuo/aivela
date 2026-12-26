import { useEffect, useMemo, useState } from "react"
import { Check, ChevronLeft, ChevronRight, Loader2, ShieldCheck } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Checkbox } from "@/components/ui/checkbox"
import { BrandMark } from "@/components/brand/BrandMark"
import { sendCommand } from "@/bridge/ipc"
import { usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"

const SCENES = [
  { id: "act", titleKey: "onb.scene.act", descKey: "onb.scene.actDesc" },
  { id: "look", titleKey: "onb.scene.look", descKey: "onb.scene.lookDesc" },
  { id: "multi", titleKey: "onb.scene.multi", descKey: "onb.scene.multiDesc" },
  { id: "try", titleKey: "onb.scene.try", descKey: "onb.scene.tryDesc" },
] as const

export function Onboarding() {
  const t = useT()
  const raw = usePresentationStore((s) => s.raw)
  const providers = raw?.providers ?? []
  const settings = raw?.settings ?? {}
  const [step, setStep] = useState(1)
  const [practice, setPractice] = useState<number | null>(null)
  const [scene, setScene] = useState<string>("act")
  const [providerId, setProviderId] = useState<string>(() => settings.provider || "deepseek")
  const [model, setModel] = useState("")
  const [key, setKey] = useState("")
  const [agree, setAgree] = useState(false)
  const [err, setErr] = useState("")
  const [submitting, setSubmitting] = useState(false)

  const provider = useMemo(
    () => providers.find((p) => p.id === providerId) ?? providers.find((p) => p.id === "deepseek") ?? providers[0],
    [providers, providerId],
  )

  useEffect(() => {
    if (!provider) return
    if (!model) setModel(provider.scripted ? "demo" : provider.default_model)
  }, [provider, model])

  useEffect(() => {
    if (settings.onboarded === true) setSubmitting(false)
  }, [settings.onboarded])

  useEffect(() => {
    if (!submitting) return
    const id = window.setTimeout(() => {
      setSubmitting(false)
      setErr(t("errors.savePending"))
    }, 5000)
    return () => window.clearTimeout(id)
  }, [submitting, t])

  const disclosure = useMemo(() => {
    if (!provider) return ""
    if (provider.scripted) return t("onb.usage.demo")
    if (provider.vendor === "ollama") return t("onb.usage.ollama")
    const sep = raw?.settings?.language === "zh-CN" ? "" : " "
    const stt = provider.id === "openai" || provider.id === "deepseek" ? sep + t("onb.usage.sttSuffix") : ""
    return t("onb.usage.cloud", { name: provider.name, stt })
  }, [provider, raw?.settings?.language, t])

  const nextFromModel = () => {
    const p = provider
    if (!p) return
    const m = model.trim()
    if (!m) {
      setErr(t("onb.errModel"))
      return
    }
    if (p.key_env && p.key_saved !== true && !key.trim()) {
      setErr(t("onb.errKey"))
      return
    }
    setErr("")
    setStep(3)
  }

  const finish = () => {
    if (!agree) {
      setErr(t("onb.errAgree"))
      return
    }
    if (!provider) return
    setErr("")
    setSubmitting(true)
    const stt = provider.id === "openai" ? "openai" : provider.id === "deepseek" ? "deepseek" : "off"
    sendCommand({
      cmd: "save_settings",
      provider: provider.id,
      model: model.trim(),
      api_key: key.trim(),
      stt,
      finish_onboarding: true,
    })
    setKey("")
  }

  return (
    <div className="flex h-full min-h-0 bg-background" data-testid="onboarding">
      <aside className="flex w-[300px] shrink-0 flex-col border-r border-border bg-sidebar px-6 py-7 text-sidebar-foreground">
        <div className="flex items-center gap-2.5">
          <BrandMark size="md" />
          <span className="font-heading text-[17px] font-semibold">Aivela</span>
        </div>
        <h1 className="mt-9 font-heading text-[28px] font-semibold leading-[34px] tracking-[-0.01em]">{t("onb.tagline")}</h1>
        <p className="mt-3 text-[12.5px] leading-5 text-muted-foreground">{t("onb.hero")}</p>
        <div className="mt-auto flex flex-col gap-2 pt-6">
          {["onb.point1", "onb.point2", "onb.point3", "onb.point4"].map((k) => (
            <div key={k} className="flex items-start gap-2 rounded-xl border border-border bg-background/60 px-3 py-2.5 text-[11.5px] leading-4 text-muted-foreground">
              <Check className="mt-0.5 size-3.5 shrink-0 text-primary" aria-hidden="true" />
              <span>{t(k)}</span>
            </div>
          ))}
        </div>
      </aside>

      <main className="flex min-w-0 flex-1 flex-col overflow-y-auto px-8 py-7">
        <div className="mb-5 flex items-center gap-2 text-[12px] text-muted-foreground">
          {[1, 2, 3].map((n) => (
            <span
              key={n}
              className={`h-1.5 w-6 rounded-full ${n <= step ? "bg-primary" : "bg-border"}`}
              aria-hidden="true"
            />
          ))}
          <span className="ml-1">{t("onb.step", { n: step })}</span>
        </div>

        {step === 1 && (
          <section>
            <h2 className="font-heading text-[22px] font-semibold leading-7 text-foreground">{t("onb.sceneTitle")}</h2>
            <p className="mt-1.5 text-[13px] leading-5 text-muted-foreground">{t("onb.sceneLead")}</p>
            <div className="mt-4 grid grid-cols-2 gap-3">
              {SCENES.map((s) => {
                const on = scene === s.id
                return (
                  <button
                    key={s.id}
                    type="button"
                    data-scene={s.id}
                    aria-pressed={on}
                    onClick={() => setScene(s.id)}
                    className={`rounded-2xl border px-4 py-3.5 text-left transition-colors ${
                      on ? "border-primary bg-accent shadow-[inset_0_0_0_1px_var(--primary)]" : "border-border bg-card hover:bg-accent/50"
                    }`}
                  >
                    <span className="block text-[13px] font-medium text-foreground">{t(s.titleKey)}</span>
                    <span className="mt-1 block text-[11.5px] leading-4 text-muted-foreground">{t(s.descKey)}</span>
                  </button>
                )
              })}
            </div>
            <div className="mt-4 flex items-start gap-2 rounded-xl border border-border bg-card px-3.5 py-3 text-[12px] leading-5 text-muted-foreground">
              <ShieldCheck className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
              {t("onb.previewNote")}
            </div>
            {practice !== null && (
              <div className="mt-3 rounded-xl bg-muted p-3 text-sm" data-testid="onboarding-practice">
                <p className="text-xs text-muted-foreground">{t("v33.localOnly")}</p>
                <p className="my-2 font-medium" role="status">{t(["v33.sample", "v33.inspected", "v33.adjusted", "v33.stopped"][practice])}</p>
                {practice < 3 && <Button size="sm" variant="outline" onClick={() => setPractice(practice + 1)}>
                  {t(["v33.progress", "v33.limit", "v33.stop"][practice])}
                </Button>}
              </div>
            )}
            <div className="mt-6 flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setPractice(practice == null ? 0 : null)}>
                {t(practice == null ? "v33.practice" : "common.close")}
              </Button>
              <Button className="rounded-full" onClick={() => setStep(2)}>
                {t("onb.getStarted")}
                <ChevronRight className="size-4" />
              </Button>
            </div>
          </section>
        )}

        {step === 2 && (
          <section>
            <h2 className="font-heading text-[22px] font-semibold leading-7 text-foreground">{t("onb.pickModel")}</h2>
            <p className="mt-1.5 text-[13px] leading-5 text-muted-foreground">{t("onb.modelLead")}</p>
            <div className="mt-4 flex flex-wrap gap-2" id="onb-providers">
              {providers.map((p) => {
                const on = p.id === provider?.id
                return (
                  <button
                    key={p.id}
                    type="button"
                    data-provider={p.id}
                    aria-pressed={on}
                    onClick={() => {
                      setProviderId(p.id)
                      setModel(p.scripted ? "demo" : p.default_model)
                      setKey("")
                      setErr("")
                    }}
                    className={`rounded-full border px-3.5 py-1.5 text-[12px] font-medium transition-colors ${
                      on ? "border-primary bg-accent text-primary" : "border-border bg-card text-foreground hover:bg-accent/50"
                    }`}
                  >
                    {p.name}
                  </button>
                )
              })}
            </div>
            <div className="mt-4 flex flex-col gap-1.5">
              <label htmlFor="onb-model" className="text-[12px] font-medium text-foreground">
                {t("onb.model")}
              </label>
              <Input
                id="onb-model"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder={provider?.default_model || ""}
                autoComplete="off"
                spellCheck={false}
                className="h-9 rounded-[10px]"
              />
            </div>
            {provider?.key_env && (
              <div className="mt-3 flex flex-col gap-1.5">
                <label htmlFor="onb-key" className="flex items-center gap-2 text-[12px] font-medium text-foreground">
                  {t("onb.apiKey")}
                  {provider.key_saved && (
                    <span className="rounded-md bg-accent px-1.5 py-0.5 text-[10px] font-medium text-primary">
                      {t("onb.keySaved")}
                    </span>
                  )}
                </label>
                <Input
                  id="onb-key"
                  type="password"
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                  placeholder={
                    provider.key_saved
                      ? t("models.keyPlaceholderSaved")
                      : t("onb.keyPaste", { name: provider.name })
                  }
                  autoComplete="off"
                  spellCheck={false}
                  className="h-9 rounded-[10px]"
                />
                {provider.key_hint && <span className="text-[11px] text-muted-foreground">{provider.key_hint}</span>}
              </div>
            )}
            <div className="mt-4 rounded-xl border border-border bg-card px-3.5 py-3 text-[12px] leading-5 text-muted-foreground">
              {t("onb.engineNote")}
            </div>
            {err && <div className="mt-3 text-[12px] text-danger" role="alert">{err}</div>}
            <div className="mt-6 flex items-center justify-between">
              <Button variant="ghost" className="rounded-full" onClick={() => { setErr(""); setStep(1) }}>
                <ChevronLeft className="size-4" />
                {t("onb.back")}
              </Button>
              <Button className="rounded-full" onClick={nextFromModel}>
                {t("onb.continue")}
                <ChevronRight className="size-4" />
              </Button>
            </div>
          </section>
        )}

        {step === 3 && (
          <section>
            <h2 className="font-heading text-[22px] font-semibold leading-7 text-foreground">{t("onb.whatLeaves")}</h2>
            <p className="mt-1.5 text-[13px] leading-5 text-muted-foreground">{disclosure}</p>
            <div className="mt-4 rounded-2xl border border-border bg-card px-4 py-3.5">
              <div className="text-[12.5px] font-semibold text-foreground">{t("onb.whileRun")}</div>
              <ul className="mt-2.5 flex flex-col gap-2">
                {["onb.tick1", "onb.tick2", "onb.tick3"].map((k) => (
                  <li key={k} className="flex items-start gap-2 text-[12.5px] leading-5 text-foreground">
                    <span className="mt-0.5 grid size-4.5 shrink-0 place-items-center rounded-full bg-accent text-primary">
                      <Check className="size-2.5" aria-hidden="true" />
                    </span>
                    <span>{t(k)}</span>
                  </li>
                ))}
              </ul>
              <p className="mt-3 text-[11.5px] leading-4 text-muted-foreground">{t("onb.disclosureNote")}</p>
            </div>
            <label className="mt-4 flex cursor-pointer items-start gap-2.5 text-[12.5px] leading-5 text-foreground">
              <Checkbox checked={agree} onCheckedChange={(v) => { setAgree(v === true); setErr("") }} className="mt-0.5" />
              <span>{t("onb.agree")}</span>
            </label>
            {err && <div className="mt-3 text-[12px] text-danger" role="alert">{err}</div>}
            <div className="mt-6 flex items-center justify-between">
              <Button variant="ghost" className="rounded-full" onClick={() => { setErr(""); setStep(2) }}>
                <ChevronLeft className="size-4" />
                {t("onb.back")}
              </Button>
              <Button className="rounded-full" onClick={finish} disabled={submitting}>
                {submitting ? <Loader2 className="size-4 animate-spin" /> : null}
                {submitting ? t("common.saving") : t("onb.start")}
              </Button>
            </div>
          </section>
        )}
      </main>
    </div>
  )
}
