/**
 * Voice level bars driven only by the host's real `mic_level` value.
 * When no level is available the bars stay flat (a static indicator), never a
 * fabricated animation loop (V3.1 §5.3).
 */
const WEIGHTS = [0.55, 0.9, 0.7, 1, 0.6]

export function Waveform({ level, active, className = "" }: { level?: number; active: boolean; className?: string }) {
  const hasLevel = active && typeof level === "number" && Number.isFinite(level) && level > 0.01
  return (
    <span
      className={`inline-flex h-4 items-center gap-[2.5px] ${className}`}
      aria-hidden="true"
      data-testid="voice-waveform"
      data-active={active ? "true" : "false"}
      data-real-level={hasLevel ? "true" : "false"}
    >
      {WEIGHTS.map((w, i) => {
        const h = hasLevel ? Math.max(3, Math.min(16, 3 + level! * 13 * w)) : 3
        return (
          <span
            key={i}
            className="w-[2.5px] rounded-full bg-current transition-[height,opacity] duration-100 ease-out"
            style={{ height: `${h}px`, opacity: active ? (hasLevel ? 0.95 : 0.55) : 0.35 }}
          />
        )
      })}
    </span>
  )
}
