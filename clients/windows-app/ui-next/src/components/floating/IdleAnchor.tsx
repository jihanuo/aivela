import { useRef } from "react"
import { Mic, Monitor } from "lucide-react"
import { BrandMark } from "@/components/brand/BrandMark"
import { sendCommand } from "@/bridge/ipc"
import { usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"

function useDrag() {
  const start = useRef<{ id: number; x: number; y: number } | null>(null)
  const draggedAt = useRef(0)
  return {
    dragProps: {
      onPointerDown(e: React.PointerEvent) {
        if (e.button !== 0) return
        start.current = { id: e.pointerId, x: e.clientX, y: e.clientY }
      },
      onPointerMove(e: React.PointerEvent) {
        if (!start.current || e.pointerId !== start.current.id) return
        if (Math.abs(e.clientX - start.current.x) + Math.abs(e.clientY - start.current.y) >= 6) {
          start.current = null
          draggedAt.current = Date.now()
          sendCommand({ cmd: "drag" })
        }
      },
      onPointerUp() {
        start.current = null
      },
      onPointerCancel() {
        start.current = null
      },
    },
    wasDragged: () => Date.now() - draggedAt.current < 500,
  }
}

export function IdleAnchor() {
  const t = useT()
  const entryStyle = usePresentationStore((s) => s.state.entryStyle)
  const screenActive = usePresentationStore((s) => s.state.screenActive)
  const taskActive = usePresentationStore((s) => Boolean(s.state.task?.active))
  const micOn = usePresentationStore((s) => s.state.audio.micEnabled)
  const { dragProps, wasDragged } = useDrag()

  if (entryStyle === "tray") return null

  if (entryStyle === "bar") {
    return (
      <div
        data-shape="anchor"
        data-testid="idle-bar"
        className="aivie-glass flex h-12 w-[252px] items-center gap-1.5 rounded-full pl-2 pr-1.5 select-none"
        {...dragProps}
      >
        <button
          type="button"
          className="flex min-w-0 flex-1 items-center gap-2.5 rounded-full py-1.5 pr-1 text-left outline-none"
          aria-label={t("anchor.openInput")}
          title={t("anchor.openInput")}
          onClick={() => {
            if (wasDragged()) return
            sendCommand({ cmd: "open_quick" })
          }}
        >
          <BrandMark size="sm" />
          <span className="truncate text-[13px] text-muted-foreground">{t("anchor.ask")}</span>
          {micOn && <Mic className="ml-auto size-3.5 shrink-0 text-primary" aria-label={t("anchor.privacyMic")} />}
          {screenActive && (
            <Monitor
              className="size-3.5 shrink-0 text-danger"
              aria-label={t("anchor.privacyScreen")}
              data-testid="privacy-screen-indicator"
            />
          )}
        </button>
        <button
          type="button"
          className="grid size-8 shrink-0 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary"
          aria-label={t("anchor.holdToTalk")}
          title={t("anchor.holdToTalk")}
          onPointerDown={(e) => {
            e.preventDefault()
            e.stopPropagation()
            sendCommand({ cmd: "ptt_start" })
          }}
          onPointerUp={(e) => {
            e.stopPropagation()
            sendCommand({ cmd: "ptt_stop" })
          }}
          onPointerLeave={(e) => {
            e.stopPropagation()
            sendCommand({ cmd: "ptt_stop" })
          }}
          onPointerCancel={(e) => {
            e.stopPropagation()
            sendCommand({ cmd: "ptt_stop" })
          }}
        >
          <Mic className="size-4" />
        </button>
      </div>
    )
  }

  return (
    <button
      type="button"
      data-shape="anchor"
      data-testid="idle-anchor"
      className="relative grid size-12 place-items-center rounded-full transition-transform duration-150 hover:scale-[1.05] active:scale-95 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
      aria-label={t("anchor.openInput")}
      title={t("anchor.openInput")}
      {...dragProps}
      onClick={() => {
        if (wasDragged()) return
        sendCommand({ cmd: "open_quick" })
      }}
    >
      <BrandMark size="lg" className="drop-shadow-[0_5px_14px_rgba(66,133,244,0.30)]" />
      {(taskActive || micOn) && (
        <span
          className="absolute -right-0.5 -top-0.5 size-2.5 rounded-full border-2 border-background bg-primary"
          aria-hidden="true"
        />
      )}
      {screenActive && (
        <span
          className="absolute -bottom-0.5 -right-0.5 grid size-4 place-items-center rounded-full bg-danger text-white"
          data-testid="privacy-screen-indicator"
          aria-label={t("anchor.privacyScreen")}
        >
          <Monitor className="size-2.5" />
        </span>
      )}
    </button>
  )
}
