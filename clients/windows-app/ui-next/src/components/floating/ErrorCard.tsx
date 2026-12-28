import { AlertTriangle, RotateCcw, Settings2, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { sendCommand } from "@/bridge/ipc"
import { usePresentationStore, usePresentation } from "@/stores/presentation"
import { useT } from "@/hooks/useT"

export function ErrorCard() {
  const t = useT()
  const notice = usePresentation((s) => s.notice)
  const connection = usePresentation((s) => s.connection)
  const task = usePresentation((s) => s.task)
  const raw = usePresentationStore((s) => s.raw)
  if (!notice || notice.kind !== "error") return null
  const engineDown = connection === "disconnected" || !!(raw?.brain_error && !raw?.session_phase)
  const title = engineDown ? t("task.engineNotReady") : t("task.errorTitle")
  const detail =
    notice.text ||
    raw?.brain_error ||
    raw?.run?.last_error ||
    task?.lastError ||
    raw?.live_error ||
    t("task.recoverHint")
  const unknown = /unknown|unverified/i.test(notice.code ?? "") ||
    task?.steps.some(s => /unknown|unverified/i.test(s.status)) ||
    raw?.command_receipts?.some(r => r.task_id === task?.id && r.outcome === "unknown")
  const retry = () => {
    if (unknown) return sendCommand({cmd:"open_history", task_id: task?.id})
    const titleText = task?.title || raw?.run?.title || raw?.current_task || ""
    if (titleText) sendCommand({ cmd: "prefill_input", text: titleText })
    else sendCommand({ cmd: "open_quick" })
  }
  return (
    <section
      data-shape="error"
      data-testid="error-card"
      role="alert"
      className="aivie-glass-strong w-[400px] rounded-[20px] border-danger/30 p-4 text-[13px]"
    >
      <div className="flex items-start gap-3">
        <span className="grid size-8 shrink-0 place-items-center rounded-full bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] text-danger" aria-hidden="true">
          <AlertTriangle className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[11px] font-medium text-danger">{t("task.errorEyebrow")}</div>
          <h2 className="mt-0.5 font-heading text-[15px] font-semibold leading-6 text-foreground">{title}</h2>
        </div>
      </div>
      <p className="mt-2.5 line-clamp-4 break-words text-[13px] leading-5 text-foreground">{detail}</p>
      <p className="mt-1.5 text-[11px] text-muted-foreground">{t("task.recoverHint")}</p>
      <div className="mt-3.5 flex flex-wrap items-center gap-2">
        {!unknown && <Button size="sm" className="rounded-full" onClick={() => sendCommand({ cmd: "open_settings" })}>
          <Settings2 className="size-3.5" />
          {t("common.openSettings")}
        </Button>}
        <Button variant="outline" size="sm" className="rounded-full" onClick={retry}>
          <RotateCcw className="size-3.5" />
          {t(unknown ? "v33.verify" : "v33.retry")}
        </Button>
        <span className="flex-1" />
        <Button variant="ghost" size="sm" className="rounded-full" onClick={() => sendCommand({ cmd: "dismiss_notice" })}>
          <X className="size-3.5" />
          {t("common.close")}
        </Button>
      </div>
    </section>
  )
}
