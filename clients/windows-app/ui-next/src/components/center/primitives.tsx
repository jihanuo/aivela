import type { ReactNode } from "react"
import { Loader2 } from "lucide-react"
import { cn } from "@/lib/utils"

export function PageHeader({
  title,
  lead,
  actions,
}: {
  title: string
  lead?: string
  actions?: ReactNode
}) {
  return (
    <div className="mb-5 flex items-start justify-between gap-4">
      <div className="min-w-0">
        <h1 className="font-heading text-[24px] font-semibold leading-8 tracking-[-0.01em] text-foreground">{title}</h1>
        {lead && <p className="mt-1 max-w-[640px] text-[13px] leading-5 text-muted-foreground">{lead}</p>}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  )
}

export function SectionTitle({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cn("mb-2 mt-6 text-[12px] font-semibold text-muted-foreground first:mt-0", className)}>
      {children}
    </div>
  )
}

export function SettingsCard({ children, className, ...rest }: React.ComponentProps<"div">) {
  return (
    <div {...rest} className={cn("aivie-panel rounded-2xl px-4 py-1", className)}>{children}</div>
  )
}

export function SettingsRow({
  title,
  description,
  children,
  stacked = false,
  htmlFor,
}: {
  title: ReactNode
  description?: ReactNode
  children?: ReactNode
  stacked?: boolean
  htmlFor?: string
}) {
  return (
    <div
      className={cn(
        "border-b border-border py-3.5 last:border-b-0",
        stacked ? "flex flex-col gap-2.5" : "flex items-center justify-between gap-5",
      )}
    >
      <div className="min-w-0 flex-1">
        {htmlFor ? (
          <label htmlFor={htmlFor} className="block text-[13px] font-medium text-foreground">
            {title}
          </label>
        ) : (
          <div className="text-[13px] font-medium text-foreground">{title}</div>
        )}
        {description && <div className="mt-0.5 text-[12px] leading-[18px] text-muted-foreground">{description}</div>}
      </div>
      {children && <div className={cn("shrink-0", stacked && "w-full shrink")}>{children}</div>}
    </div>
  )
}

export function InlineSpinner({ label }: { label?: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
      <Loader2 className="size-3 animate-spin" aria-hidden="true" />
      {label}
    </span>
  )
}

export function StatusDot({ tone = "muted" }: { tone?: Tone }) {
  const colors = {
    muted: "bg-muted-foreground",
    success: "bg-success",
    warning: "bg-warning",
    danger: "bg-danger",
    primary: "bg-primary",
  }
  return <span className={`inline-block size-2 rounded-full ${colors[tone]}`} aria-hidden="true" />
}

type Tone = "muted" | "success" | "warning" | "danger" | "primary"

/** i18n key for a task/step state string ("in-progress" → "task.status.in_progress"). */
export function stateKey(s: string | undefined | null): string {
  return `task.status.${String(s || "").toLowerCase().replace(/[-\s]+/g, "_")}`
}

/** Translated state label; falls back to the host string when no translation exists. */
export function stateText(t: (key: string) => string, s: string | undefined | null, fallback = ""): string {
  const key = stateKey(s)
  const v = t(key)
  return v === key ? String(s || fallback) : v
}

/** Semantic tone for a task/step state string, for status dots in lists. */
export function stateTone(s: string | undefined | null): Tone {
  const v = String(s || "").toLowerCase()
  if (["succeeded", "success", "ok", "done", "completed", "verified"].includes(v)) return "success"
  if (["failed", "error", "timeout"].includes(v)) return "danger"
  if (["denied", "rejected"].includes(v)) return "warning"
  if (["running", "in_progress", "awaiting_confirm", "needs_approval", "waiting"].includes(v)) return "primary"
  return "muted"
}

/** Host/log text shown in diagnostics: redact credential-like values and user paths. */
export function safeLogText(v: unknown, max = 180): string {
  const s = String(v ?? "")
    .replace(/[\u0000-\u001f\u007f]/g, " ")
    .trim()
  if (!s) return ""
  if (
    /(^|[\s:="'(])sk-[A-Za-z0-9_-]/i.test(s) ||
    /\bbearer\s/i.test(s) ||
    /\bapi[_-]?key\s*[:=]/i.test(s) ||
    /\btoken\s*[:=]/i.test(s) ||
    /\bsecret\s*[:=]/i.test(s) ||
    /\bpassword\s*[:=]/i.test(s) ||
    /[A-Za-z]:[\\/]/.test(s) ||
    s.includes("\\") ||
    s.includes("/home/") ||
    s.includes("/Users/")
  ) {
    return "[redacted]"
  }
  return s.slice(0, max)
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // fall through to the legacy selection fallback
  }
  try {
    const ta = document.createElement("textarea")
    ta.value = text
    ta.style.position = "fixed"
    ta.style.opacity = "0"
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand("copy")
    document.body.removeChild(ta)
    return ok
  } catch {
    return false
  }
}

export function formatDuration(startedAt?: number | null, finishedAt?: number | null, now = Date.now() / 1000): string {
  if (!startedAt) return ""
  const end = finishedAt || now
  const sec = Math.max(0, Math.floor(end - startedAt))
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`
}
