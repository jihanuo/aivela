import { Check, History, RotateCcw, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { sendCommand } from "@/bridge/ipc"
import { usePresentationStore, usePresentation } from "@/stores/presentation"
import { useT } from "@/hooks/useT"

export function ResultCard() {
  const t = useT()
  const notice = usePresentation((s) => s.notice)
  const task = usePresentation((s) => s.task)
  const raw = usePresentationStore((s) => s.raw)
  if (!notice || notice.kind !== "result") return null
  const title = task?.title || raw?.run?.title || raw?.current_task || t("task.fallbackTitle")
  const summary = notice.text || raw?.run?.result_summary || t("task.completed")
  return (
    <section
      data-shape="result"
      data-testid="result-card"
      role="status"
      aria-live="polite"
      className="aivie-glass-strong w-[400px] rounded-[20px] p-4 text-[13px]"
    >
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="text-[11px] font-medium text-muted-foreground">{t("task.resultEyebrow")}</div>
          <h2 className="mt-0.5 truncate font-heading text-[15px] font-semibold leading-6 text-foreground">{title}</h2>
        </div>
        <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-[color-mix(in_srgb,var(--success)_16%,transparent)] px-2 py-0.5 text-[11px] font-medium text-success">
          <Check className="size-3" aria-hidden="true" />
          {t("task.completed")}
        </span>
      </div>
      <p className="mt-2 line-clamp-3 break-words text-[13px] leading-5 text-foreground">{summary}</p>
      <div className="mt-3.5 flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" className="rounded-full" onClick={() => sendCommand({ cmd: "open_history" })}>
          <History className="size-3.5" />
          {t("common.viewReceipt")}
        </Button>
        <Button
          variant="outline"
          size="sm"
          className="rounded-full"
          onClick={() => sendCommand({ cmd: "prefill_input", text: title })}
        >
          <RotateCcw className="size-3.5" />
          {t("common.useAgain")}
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
