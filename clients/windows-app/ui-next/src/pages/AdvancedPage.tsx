import { useEffect, useState } from "react"
import { AlertTriangle, Loader2, ShieldCheck } from "lucide-react"
import { Switch } from "@/components/ui/switch"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { Badge } from "@/components/ui/badge"
import { useT } from "@/hooks/useT"
import { useSaveSettings } from "@/hooks/useSaveSettings"
import { usePresentation, usePresentationStore } from "@/stores/presentation"
import type { AivelaEvent } from "@/bridge/contracts"
import { PageHeader, SectionTitle, SettingsCard, SettingsRow, safeLogText } from "@/components/center/primitives"

function normalizeDomainsInput(raw: string): { ok: boolean; value: string } {
  const out: string[] = []
  for (const part of String(raw || "").split(",")) {
    const d = part.trim().replace(/\.+$/, "").toLowerCase()
    if (!d) continue
    if (/[*\/:\s]/.test(d) || /[\x00-\x1f\x7f]/.test(d)) return { ok: false, value: "" }
    if (!d.includes(".") && d !== "localhost") return { ok: false, value: "" }
    if (!out.includes(d)) out.push(d)
  }
  return { ok: true, value: out.join(",") }
}

function eventSummary(ev: AivelaEvent): { kind: string; status: string; detail: string } {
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
    kind: safeLogText(ev.kind, 80) || "event",
    status: pick(["outcome", "status", "phase", "result", "reason"], 32),
    detail: pick(["label", "action", "text"], 100),
  }
}

export function AdvancedPage() {
  const t = useT()
  const { save, isPending, raw } = useSaveSettings()
  const state = usePresentation((s) => s)
  const rawStore = usePresentationStore((s) => s.raw)
  const s = raw?.settings ?? {}
  const [bin, setBin] = useState(String(s.opencode_bin || ""))
  const [domains, setDomains] = useState(String(s.browser_authorized_domains || ""))
  const [domainError, setDomainError] = useState("")

  useEffect(() => {
    setBin(String(s.opencode_bin || ""))
  }, [s.opencode_bin])
  useEffect(() => {
    setDomains(String(s.browser_authorized_domains || ""))
  }, [s.browser_authorized_domains])

  const commitBin = () => {
    const next = bin.trim()
    if (next === String(s.opencode_bin || "")) return
    save("opencode_bin", { opencode_bin: next }, (r) => String(r.settings?.opencode_bin || "") === next)
  }

  const commitDomains = () => {
    const parsed = normalizeDomainsInput(domains)
    if (!parsed.ok) {
      setDomainError(t("advanced.domainsInvalid"))
      return
    }
    setDomainError("")
    setDomains(parsed.value)
    if (parsed.value === String(s.browser_authorized_domains || "")) return
    save(
      "browser_domains",
      { browser_authorized_domains: parsed.value },
      (r) => String(r.settings?.browser_authorized_domains || "") === parsed.value,
    )
  }

  const switchRow = (key: string, settingKey: string, title: string, desc: string, checked: boolean) => (
    <SettingsRow key={key} title={title} description={desc}>
      <Switch
        aria-label={title}
        checked={checked}
        disabled={isPending(key)}
        onCheckedChange={(v) => save(key, { [settingKey]: v }, (r) => (r.settings as Record<string, unknown> | undefined)?.[settingKey] === v)}
      />
    </SettingsRow>
  )

  const notes = raw?.brain?.notes ?? []
  const entries = Array.isArray(rawStore?.entries) ? rawStore!.entries!.slice(-12).reverse() : []
  const events = state.events.slice(-12).reverse()
  const disconnected = state.connection === "disconnected"

  return (
    <div>
      <PageHeader title={t("advanced.title")} lead={t("advanced.lead")} />

      {disconnected && (
        <div className="mb-4 flex items-start gap-2 rounded-xl bg-[color-mix(in_srgb,var(--danger)_12%,transparent)] px-3 py-2 text-[12px] text-danger" role="alert">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
          {t("advanced.reconnect")}
        </div>
      )}

      <p className="my-2 text-xs text-muted-foreground">{t("v33.capacity")} {t("v33.visual")}</p>
      <SectionTitle>{t("advanced.executable")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("advanced.executable")} description={t("models.bundledEngine")} htmlFor="adv-bin">
          <div className="relative">
            <Input
              id="adv-bin"
              value={bin}
              onChange={(e) => setBin(e.target.value)}
              onBlur={commitBin}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault()
                  commitBin()
                }
              }}
              placeholder={t("advanced.executablePlaceholder")}
              spellCheck={false}
              autoComplete="off"
              disabled={isPending("opencode_bin")}
              className="h-9 w-[280px] rounded-[10px]"
            />
            {isPending("opencode_bin") && (
              <Loader2 className="absolute right-2.5 top-1/2 size-3.5 -translate-y-1/2 animate-spin text-muted-foreground" aria-hidden="true" />
            )}
          </div>
        </SettingsRow>
        {switchRow("desktop_state", "desktop_state", t("advanced.desktopState"), t("advanced.desktopStateDesc"), s.desktop_state !== false)}
        {switchRow("task_control", "task_control", t("advanced.taskControl"), t("advanced.taskControlDesc"), s.task_control !== false)}
        {switchRow("visual_fallback", "visual_fallback", t("advanced.visualFallback"), t("advanced.visualFallbackDesc"), s.visual_fallback === true)}
        {switchRow("omniparser_v3", "omniparser_v3", t("advanced.omniparser"), t("advanced.omniparserDesc"), s.omniparser_v3 === true)}
        <SettingsRow title={t("advanced.domains")} description={t("advanced.domainsDesc")} htmlFor="adv-domains" stacked>
          <Textarea
            id="adv-domains"
            value={domains}
            onChange={(e) => {
              setDomains(e.target.value)
              setDomainError("")
            }}
            onBlur={commitDomains}
            placeholder={t("advanced.domainsPlaceholder")}
            spellCheck={false}
            autoComplete="off"
            rows={2}
            aria-invalid={domainError ? "true" : undefined}
            aria-label={t("advanced.domains")}
            disabled={isPending("browser_domains")}
            className="min-h-[58px] rounded-xl font-mono text-[12px]"
          />
          {domainError && (
            <div className="text-[11.5px] text-danger" role="alert" id="adv-domains-error">
              {domainError}
            </div>
          )}
          {isPending("browser_domains") && (
            <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <Loader2 className="size-3 animate-spin" aria-hidden="true" />
              {t("common.saving")}
            </span>
          )}
        </SettingsRow>
        {switchRow("parallel_scheduling", "parallel_scheduling", t("advanced.parallel"), t("advanced.parallelDesc"), s.parallel_scheduling === true)}
        {switchRow("show_screen_feedback", "show_screen_feedback", t("advanced.showScreen"), t("advanced.showScreenDesc"), s.show_screen_feedback !== false)}
      </SettingsCard>

      <SectionTitle>{t("advanced.startup")}</SectionTitle>
      <SettingsCard>
        {switchRow("launch_at_login", "launch_at_login", t("advanced.login"), t("advanced.loginDesc"), s.launch_at_login === true)}
        {switchRow("always_on_top", "always_on_top", t("advanced.always"), t("advanced.alwaysDesc"), s.always_on_top === true)}
      </SettingsCard>

      <SectionTitle>{t("advanced.accessibility")}</SectionTitle>
      <SettingsCard>
        <div className="flex items-start gap-2.5 py-3.5 text-[12px] leading-5 text-muted-foreground">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
          {t("advanced.accessibilityNote")}
        </div>
      </SettingsCard>

      <SectionTitle>{t("advanced.diagnostics")}</SectionTitle>
      <SettingsCard>
        <div className="flex flex-wrap items-center gap-2 border-b border-border py-3 text-[12px]">
          <span className="font-medium text-foreground">{t("advanced.brainState")}</span>
          <Badge variant={state.brainState === "ready" ? "secondary" : "destructive"} className="rounded-md">
            {state.brainState}
          </Badge>
          <span className="ml-2 font-medium text-foreground">{t("advanced.sessionState")}</span>
          <Badge variant="secondary" className="rounded-md">
            {state.connection} · {state.verified ? t("home.verified") : t("common.pending")}
          </Badge>
        </div>
        <div className="border-b border-border py-3">
          <div className="text-[12px] font-medium text-foreground">{t("advanced.notes")}</div>
          {notes.length ? (
            <ul className="mt-1.5 flex flex-col gap-1 text-[12px] text-muted-foreground">
              {notes.slice(0, 6).map((n, i) => (
                <li key={i} className="break-words">{safeLogText(n, 200)}</li>
              ))}
            </ul>
          ) : (
            <div className="mt-1 text-[12px] text-muted-foreground">{t("advanced.noNotes")}</div>
          )}
        </div>
        <div className="border-b border-border py-3">
          <div className="text-[12px] font-medium text-foreground">{t("advanced.recentEvents")}</div>
          {events.length ? (
            <div className="mt-1.5 flex flex-col gap-1">
              {events.map((ev, i) => {
                const { kind, status, detail } = eventSummary(ev)
                return (
                  <div key={`${ev.seq}-${i}`} className="rounded-lg bg-muted/50 px-2.5 py-1.5 text-[11.5px]">
                    <span className="font-mono text-foreground">{kind}</span>
                    {status && <span className="ml-2 text-muted-foreground">{status}</span>}
                    {detail && <span className="ml-2 text-muted-foreground">{detail}</span>}
                  </div>
                )
              })}
            </div>
          ) : (
            <div className="mt-1 text-[12px] text-muted-foreground">{t("advanced.noEvents")}</div>
          )}
        </div>
        <div className="py-3">
          <div className="text-[12px] font-medium text-foreground">{t("advanced.recentLogs")}</div>
          {entries.length ? (
            <div className="mt-1.5 flex flex-col gap-1">
              {entries.map((e, i) => (
                <div key={i} className="flex items-start gap-2 rounded-lg bg-muted/50 px-2.5 py-1.5 text-[11.5px]">
                  <span className="shrink-0 font-mono text-muted-foreground">{safeLogText(e.role, 20)}</span>
                  <span className="min-w-0 break-words text-foreground">{safeLogText(e.text, 180)}</span>
                </div>
              ))}
            </div>
          ) : (
            <div className="mt-1 text-[12px] text-muted-foreground">{t("advanced.noLogs")}</div>
          )}
          <div className="mt-2 text-[11px] text-muted-foreground">{t("advanced.redacted")}</div>
        </div>
      </SettingsCard>
    </div>
  )
}
