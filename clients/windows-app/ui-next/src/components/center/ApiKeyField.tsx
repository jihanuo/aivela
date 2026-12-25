import { useState } from "react"
import { Check, KeyRound, Loader2, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useT } from "@/hooks/useT"

export function ApiKeyField({
  label,
  description,
  saved,
  placeholder,
  savedPlaceholder,
  onSave,
  onClear,
  pending,
}: {
  label: string
  description?: string
  saved: boolean
  placeholder: string
  savedPlaceholder: string
  onSave: (value: string) => void
  onClear: () => void
  pending: boolean
}) {
  const t = useT()
  const [value, setValue] = useState("")
  const commit = () => {
    const v = value.trim()
    if (!v || pending) return
    onSave(v)
    setValue("")
  }
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-end gap-2">
        <div className="relative w-[260px] max-w-full">
          <Input
            type="password"
            autoComplete="off"
            spellCheck={false}
            aria-label={label}
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault()
                commit()
              }
            }}
            placeholder={saved ? savedPlaceholder : placeholder}
            className="h-9 rounded-[10px] pr-8"
            disabled={pending}
          />
          <KeyRound className="pointer-events-none absolute right-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
        </div>
        {/* The save button only appears while a key is typed; an empty row stays quiet. */}
        {value.trim() && (
          <Button type="button" size="sm" className="h-8 rounded-full" disabled={pending} onClick={commit}>
            {pending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            {pending ? t("common.saving") : t("models.saveKey")}
          </Button>
        )}
        {saved && !value.trim() && (
          <span
            className="inline-flex h-8 items-center gap-1 rounded-full bg-[color-mix(in_srgb,var(--success)_14%,transparent)] px-2.5 text-[11px] font-medium text-success"
            data-testid="key-saved"
          >
            <Check className="size-3" aria-hidden="true" />
            {t("models.keySaved")}
          </span>
        )}
        {saved && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-8 rounded-full text-danger hover:text-danger"
            disabled={pending}
            onClick={onClear}
            aria-label={`${t("models.removeKey")}: ${label}`}
          >
            <Trash2 className="size-3.5" />
            {t("common.remove")}
          </Button>
        )}
      </div>
      {description && <div className="text-right text-[11px] leading-4 text-muted-foreground">{description}</div>}
    </div>
  )
}
