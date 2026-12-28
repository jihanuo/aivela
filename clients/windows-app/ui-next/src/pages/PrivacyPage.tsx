import { useEffect, useState } from "react"
import { CheckCircle2, Eye, Mic, Monitor, RefreshCw, ShieldAlert, Target, UserX } from "lucide-react"
import { Switch } from "@/components/ui/switch"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { toast } from "sonner"
import { sendCommand } from "@/bridge/ipc"
import { usePresentation, usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"
import { useSaveSettings } from "@/hooks/useSaveSettings"
import { SelectField } from "@/components/center/SelectField"
import { PageHeader, SectionTitle, SettingsCard, SettingsRow } from "@/components/center/primitives"

const MODES = [
  { value: "dry-run", key: "command.modeDryRun" },
  { value: "background", key: "command.modeBackground" },
  { value: "drive", key: "command.modeDrive" },
  { value: "guide", key: "command.modeGuide" },
] as const

export function PrivacyPage() {
  const t = useT()
  const { save, isPending, raw } = useSaveSettings()
  const state = usePresentation((s) => s)
  const driveConsent = raw?.settings?.drive_consent === true
  const mode = String(raw?.settings?.mode || "dry-run")
  const privateApp = String(raw?.settings?.private_app || "")
  const apps = Array.isArray(raw?.apps) ? raw.apps : []
  const appsLoaded = raw?.apps_loaded === true
  const [driveOpen, setDriveOpen] = useState(false)
  const [driveIntent, setDriveIntent] = useState<"consent" | "mode" | null>(null)
  const [inAppOpen, setInAppOpen] = useState(false)

  useEffect(() => {
    if (!appsLoaded) sendCommand({ cmd: "list_apps" })
  }, [appsLoaded])

  const chooseMode = (next: string) => {
    if (next === mode) return
    if (next === "drive" && !driveConsent) {
      setDriveIntent("mode")
      setDriveOpen(true)
      return
    }
    if (next === "background" && !privateApp) {
      setInAppOpen(true)
      return
    }
    save(
      "mode",
      { mode: next },
      (r) => String(r.settings?.mode || "dry-run") === next,
    )
  }

  const enableDrive = () => {
    const intent = driveIntent
    setDriveOpen(false)
    const patch: Record<string, string | boolean> = { drive_consent: true }
    if (intent === "mode") patch.mode = "drive"
    save(
      "drive_consent",
      patch,
      (r) => r.settings?.drive_consent === true && (intent !== "mode" || r.settings?.mode === "drive"),
    )
    setDriveIntent(null)
  }

  const appOptions = [
    { value: "__full__", label: t("privacy.fullScreen") },
    ...apps.map((a) => ({ value: a.exe, label: `${a.exe} — ${a.title}` })),
    ...(privateApp && !apps.some((a) => a.exe.toLowerCase() === privateApp.toLowerCase())
      ? [{ value: privateApp, label: privateApp }]
      : []),
  ]

  const resetSetup = () => {
    save("reset_onboarding", { reset_onboarding: true }, (r) => r.settings?.onboarded === false)
    toast.success(t("privacy.resetDone"))
  }

  return (
    <div>
      <PageHeader title={t("privacy.title")} lead={t("privacy.lead")} />

      <SectionTitle>{t("privacy.mode")}</SectionTitle>
      <p className="-mt-1 mb-2.5 text-[12px] leading-5 text-muted-foreground">{t("privacy.modeHint")}</p>
      <div className="grid gap-3 md:grid-cols-2" id="mode-cards">
        {MODES.map((m) => {
          const on = mode === m.value
          const unavailable = m.value === "drive" && !driveConsent
          return (
            <button
              key={m.value}
              type="button"
              data-mode={m.value}
              aria-pressed={on}
              disabled={isPending("mode")}
              onClick={() => chooseMode(m.value)}
              className={`rounded-2xl border px-4 py-3 text-left transition-colors disabled:opacity-60 ${
                on
                  ? "border-primary bg-accent shadow-[inset_0_0_0_1px_var(--primary)]"
                  : "border-border bg-card hover:bg-accent/50"
              }`}
            >
              <span className="flex items-center gap-2 text-[13px] font-medium text-foreground">
                {m.value === "drive" ? (
                  unavailable ? <ShieldAlert className="size-4 text-warning" /> : <CheckCircle2 className="size-4 text-primary" />
                ) : m.value === "background" ? (
                  <Eye className="size-4 text-muted-foreground" />
                ) : m.value === "guide" ? (
                  <Target className="size-4 text-muted-foreground" />
                ) : (
                  <CheckCircle2 className="size-4 text-muted-foreground" />
                )}
                {t(m.key)}
              </span>
              <span className="mt-1 block text-[11.5px] leading-4 text-muted-foreground">
                {m.value === "dry-run"
                  ? t("privacy.modeDryDesc")
                  : m.value === "background"
                    ? t("privacy.modeInAppDesc")
                    : m.value === "drive"
                      ? t("privacy.modeDriveDesc")
                      : t("privacy.modeGuideDesc")}
              </span>
            </button>
          )
        })}
      </div>

      <SectionTitle>{t("privacy.grants")}</SectionTitle>
      <SettingsCard>
        <SettingsRow title={t("privacy.privateApp")} description={t("privacy.privateAppDesc")}>
          <SelectField
            ariaLabel={t("privacy.privateApp")}
            value={privateApp || "__full__"}
            disabled={isPending("private_app")}
            options={appOptions}
            onChange={(v) => {
              const app = v === "__full__" ? "" : v
              const patch: Record<string, string> = { private_app: app }
              if (!app && mode === "background") patch.mode = "dry-run"
              save(
                "private_app",
                patch,
                (r) => String(r.settings?.private_app || "") === app && (!patch.mode || String(r.settings?.mode || "") === "dry-run"),
              )
            }}
            className="w-[240px]"
          />
        </SettingsRow>
        <SettingsRow title={t("privacy.drive")} description={t("privacy.driveDesc")}>
          <Switch
            aria-label={t("privacy.drive")}
            checked={driveConsent}
            disabled={isPending("drive_consent")}
            onCheckedChange={(v) => {
              if (v) {
                setDriveIntent("consent")
                setDriveOpen(true)
              } else {
                save(
                  "drive_consent",
                  { drive_consent: false },
                  (r) => r.settings?.drive_consent === false,
                )
              }
            }}
          />
        </SettingsRow>
        <SettingsRow title={t("privacy.draw")} description={t("privacy.drawDesc")}>
          <Switch
            aria-label={t("privacy.draw")}
            checked={raw?.settings?.draw !== false}
            disabled={isPending("draw")}
            onCheckedChange={(v) => save("draw", { draw: v }, (r) => (r.settings?.draw !== false) === v)}
          />
        </SettingsRow>
      </SettingsCard>

      <SectionTitle>{t("v34.access")}</SectionTitle>
      <SettingsCard className="p-4">
        <p className="text-xs leading-5 text-muted-foreground">{t("v34.accessNote")}</p>
        <ul className="mt-2 max-h-48 divide-y overflow-auto">
          {apps.map(app => {
            const scoped = !privateApp || app.exe.toLowerCase() === privateApp.toLowerCase()
            const writable = state.mode === "background" ? !!privateApp : state.mode === "drive" && driveConsent
            return <li key={app.exe} className="flex items-center justify-between gap-3 py-2 text-xs">
              <span className="min-w-0 truncate font-medium">{app.exe}</span>
              <span>{t(!scoped ? "v34.outside" : writable ? "v34.allowed" : "v34.read")}</span>
            </li>
          })}
        </ul>
      </SettingsCard>
      <SectionTitle>{t("privacy.status")}</SectionTitle>
      <SettingsCard className="p-0">
        <div className="grid md:grid-cols-3">
          <StatusCell
            icon={<Mic className="size-4" />}
            label={t("privacy.micStatus")}
            value={state.audio.micEnabled ? t("home.micActive") : t("home.micIdle")}
            tone={state.audio.micEnabled ? "primary" : "muted"}
          />
          <StatusCell
            icon={<Monitor className="size-4" />}
            label={t("privacy.screenStatus")}
            value={state.screenActive ? `${t("home.screenActive")} · ${state.screenScope}` : t("home.screenIdle")}
            tone={state.screenActive ? "danger" : "muted"}
          />
          <StatusCell
            icon={<UserX className="size-4" />}
            label={t("privacy.targetStatus")}
            value={state.targetLabel || t("privacy.noTarget")}
            tone={state.targetLabel ? "primary" : "muted"}
          />
        </div>
      </SettingsCard>

      <SectionTitle>{t("privacy.dataTitle")}</SectionTitle>
      <SettingsCard>
        <div className="py-3.5 text-[12px] leading-5 text-muted-foreground">{t("privacy.dataNote")}</div>
        <SettingsRow title={t("privacy.resetOnboarding")} description={t("privacy.resetOnboardingDesc")}>
          <Button variant="outline" size="sm" className="rounded-full" disabled={isPending("reset_onboarding")} onClick={resetSetup}>
            <RefreshCw className="size-3.5" />
            {t("privacy.resetOnboarding")}
          </Button>
        </SettingsRow>
      </SettingsCard>

      <Dialog
        open={driveOpen}
        onOpenChange={(open) => {
          setDriveOpen(open)
          if (!open) setDriveIntent(null)
        }}
      >
        <DialogContent className="sm:max-w-[420px]" showCloseButton={false}>
          <DialogHeader>
            <div className="mb-1 grid size-10 place-items-center rounded-full bg-[color-mix(in_srgb,var(--warning)_18%,transparent)] text-warning">
              <ShieldAlert className="size-5" />
            </div>
            <DialogTitle>{t("dialogs.driveTitle")}</DialogTitle>
            <DialogDescription>{t("dialogs.driveDesc")}</DialogDescription>
          </DialogHeader>
          <p className="text-[12px] text-muted-foreground">{t("dialogs.driveNote")}</p>
          <DialogFooter>
            <Button
              variant="ghost"
              className="rounded-full"
              onClick={() => {
                setDriveOpen(false)
                setDriveIntent(null)
              }}
            >
              {t("dialogs.driveCancel")}
            </Button>
            <Button className="rounded-full" onClick={enableDrive}>
              {t("dialogs.driveEnable")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={inAppOpen} onOpenChange={setInAppOpen}>
        <DialogContent className="sm:max-w-[400px]">
          <DialogHeader>
            <DialogTitle>{t("dialogs.inappTitle")}</DialogTitle>
            <DialogDescription>{t("dialogs.inappDesc")}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button className="rounded-full" onClick={() => setInAppOpen(false)}>
              {t("common.done")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

function StatusCell({
  icon,
  label,
  value,
  tone,
}: {
  icon: React.ReactNode
  label: string
  value: string
  tone: "primary" | "danger" | "muted"
}) {
  return (
    <div className="flex items-start gap-3 border-b border-border p-4 last:border-b-0 md:border-b-0 md:border-r md:last:border-r-0">
      <span className={`grid size-8 shrink-0 place-items-center rounded-xl ${tone === "danger" ? "bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] text-danger" : tone === "primary" ? "bg-accent text-primary" : "bg-muted text-muted-foreground"}`}>
        {icon}
      </span>
      <div className="min-w-0">
        <div className="text-[11px] font-medium text-muted-foreground">{label}</div>
        <div className="mt-0.5 break-words text-[12.5px] font-medium text-foreground">{value}</div>
      </div>
    </div>
  )
}
