import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { cn } from "@/lib/utils"

export interface Option {
  value: string
  label: string
  disabled?: boolean
}

export function SelectField({
  value,
  options,
  onChange,
  disabled,
  className,
  ariaLabel,
}: {
  value: string
  options: Option[]
  onChange: (v: string) => void
  disabled?: boolean
  className?: string
  ariaLabel?: string
}) {
  return (
    <Select value={value} onValueChange={onChange} disabled={disabled}>
      <SelectTrigger
        aria-label={ariaLabel}
        className={cn("h-9 w-[200px] max-w-full rounded-[10px] bg-background text-[13px]", className)}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value} disabled={o.disabled}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
