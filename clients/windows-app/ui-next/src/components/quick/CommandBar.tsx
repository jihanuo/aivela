import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  AlertTriangle,
  Check,
  ChevronDown,
  CornerUpLeft,
  ListPlus,
  Loader2,
  Lock,
  Mic,
  Monitor,
  Radio,
  Send,
  Square,
  WifiOff,
  X,
} from "lucide-react"
import { AnimatePresence, motion } from "motion/react"
import { PromptInput, PromptInputTextarea } from "@/components/prompt-kit/prompt-input"
import { BrandMark } from "@/components/brand/BrandMark"
import { sendCommand } from "@/bridge/ipc"
import { usePresentationStore } from "@/stores/presentation"
import { useHostThemeSync, useT } from "@/hooks/useT"
import { Waveform } from "@/components/floating/Waveform"
import { useFloatingSize } from "@/components/floating/useFloatingSize"
import { Button } from "@/components/ui/button"

export interface QuickController {
  prefill(text: string): void
  closed(): void
}

let quickController: QuickController | null = null
export function setQuickController(c: QuickController | null) {
  quickController = c
}
export function getQuickController() {
  return quickController
}

const MODES = [
  { value: "dry-run", key: "command.modeDryRun" },
  { value: "background", key: "command.modeBackground" },
  { value: "drive", key: "command.modeDrive" },
  { value: "guide", key: "command.modeGuide" },
]

function focusTextarea() {
  const el = document.querySelector<HTMLTextAreaElement>("[data-testid='command-textarea']")
  if (el) {
    try {
      el.focus({ preventScroll: true })
      el.setSelectionRange(el.value.length, el.value.length)
    } catch {
      // ignore
    }
  }
}

/**
 * Focusable Command Bar (quick window): brand, input, secondary scope/mode
 * menu, push-to-talk / Live, and send. Enter submits; Shift+Enter adds a line;
 * Esc closes; IME composition never submits (Prompt Kit textarea adaptation).
 * While a task runs the bar defaults to steering that task (the `revise`
 * contract) and can be flipped to queueing a separate task instead.
 */
export function CommandBar() {
  const t = useT()
  useHostThemeSync()
  const state = usePresentationStore((s) => s.state)
  const raw = usePresentationStore((s) => s.raw)
  const [value, setValue] = useState("")
  const [scopeOpen, setScopeOpen] = useState(false)
  // null = follow the default for the current task; the choice resets per task.
  const [steerChoice, setSteerChoice] = useState<boolean | null>(null)
  const rootRef = useRef<HTMLDivElement>(null)
  const scopeButtonRef = useRef<HTMLButtonElement>(null)
  const scopePanelRef = useRef<HTMLDivElement>(null)

  const disconnected = state.connection === "disconnected"
  const taskActive = !!state.task?.active
  const task = state.task
  const pending = usePresentationStore((s) => s.pending)
  const beginPending = usePresentationStore((s) => s.beginPending)
  const revisePending = pending?.kind === "revise"
  const canSteer = taskActive && task?.capabilities.revise === true && !revisePending
  const steering = taskActive && !!task && (steerChoice ?? canSteer)
  const canStop =
    taskActive && !!task && task.capabilities.cancel && !disconnected && pending?.kind !== "cancel" && task.phase !== "stopping"
  const taskId = task?.id ?? ""
  const taskRevision = task?.revision ?? 0
  const taskTitle = task?.title ?? ""
  useEffect(() => {
    if (!taskActive) setSteerChoice(null)
  }, [taskActive])
  const audio = state.audio
  const apps = Array.isArray(raw?.apps) ? raw.apps : []
  const privateApp = state.privateApp
  const driveConsent = raw?.drive_consent === true || state.settings.drive_consent === true
  const scopeLabel = privateApp || t("command.fullScreen")

  const placeholder = disconnected
    ? t("command.placeholderDisconnected")
    : steering
      ? t("command.placeholderTask")
      : taskActive
        ? t("command.placeholderQueue")
        : t("command.placeholder")
  const canSend = value.trim().length > 0 && !disconnected

  const submit = useCallback(() => {
    const text = value.trim()
    if (!text || disconnected) return
    setValue("")
    if (steering && canSteer && taskId) {
      beginPending({ kind: "revise", taskId, revision: taskRevision, sentAt: Date.now() })
      sendCommand({ cmd: "revise", task_id: taskId, revision: taskRevision, instruction: text })
      return
    }
    sendCommand({ cmd: "submit", text })
  }, [value, disconnected, steering, canSteer, taskId, taskRevision, beginPending])

  const stopTask = () => {
    if (!canStop || !taskId) return
    beginPending({ kind: "cancel", taskId, revision: taskRevision, sentAt: Date.now() })
    sendCommand({ cmd: "cancel", task_id: taskId, revision: taskRevision })
  }

  const close = useCallback(() => {
    setScopeOpen(false)
    sendCommand({ cmd: "hide_quick" })
  }, [])

  const openScope = useCallback(() => {
    setScopeOpen((open) => {
      const next = !open
      if (next && raw && raw.apps_loaded !== true) sendCommand({ cmd: "list_apps" })
      return next
    })
  }, [raw])

  useEffect(() => {
    const id = window.setTimeout(() => {
      if (document.hasFocus()) focusTextarea()
    }, 40)
    const onFocus = () => {
      window.setTimeout(() => {
        if (!scopeOpen) focusTextarea()
      }, 0)
    }
    window.addEventListener("focus", onFocus)
    return () => {
      window.clearTimeout(id)
      window.removeEventListener("focus", onFocus)
    }
  }, [scopeOpen])

  useEffect(() => {
    setQuickController({
      prefill(text: string) {
        setValue(text)
        setScopeOpen(false)
        window.setTimeout(focusTextarea, 0)
      },
      closed() {
        setValue("")
        setScopeOpen(false)
        try {
          document.activeElement instanceof HTMLElement && document.activeElement.blur()
        } catch {
          // ignore
        }
      },
    })
    return () => setQuickController(null)
  }, [])

  useEffect(() => {
    if (!scopeOpen) return
    const onDown = (e: PointerEvent) => {
      const target = e.target as Node | null
      if (!target) return
      if (scopeButtonRef.current?.contains(target)) return
      if (scopePanelRef.current?.contains(target)) return
      setScopeOpen(false)
    }
    document.addEventListener("pointerdown", onDown)
    return () => document.removeEventListener("pointerdown", onDown)
  }, [scopeOpen])

  const depKey = [
    scopeOpen,
    value.length,
    audio.pttActive,
    audio.liveOn,
    audio.captureActive,
    audio.playbackActive,
    audio.bargeIn,
    state.screenActive,
    disconnected,
    state.language,
    state.resolvedDark,
    taskActive,
    state.targetLabel,
    privateApp,
    steering,
    canSteer,
    canStop,
    revisePending,
    pending?.kind,
    taskTitle,
    task?.phase,
    apps.length,
    scopeLabel,
  ].join("|")
  useFloatingSize("input", rootRef, depKey)

  const contextText = useMemo(() => {
    if (state.targetLabel) return `${t("command.context")}: ${state.targetLabel}`
    return ""
  }, [state.targetLabel, t])

  return (
    <div
      ref={rootRef}
      className="quick-stage flex w-fit flex-col items-center gap-1.5 p-2"
      data-testid="quick-stage"
      data-reduced-motion={state.reducedMotion ? "true" : "false"}
    >
      <AnimatePresence initial={false}>
      {scopeOpen && (
        <motion.div
          key="scope"
          initial={{ opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: 4 }}
          transition={{ duration: state.reducedMotion ? 0 : 0.18, ease: [0.2, 0, 0, 1] }}
        >
        <div
          ref={scopePanelRef}
          data-shape="scope-menu"
          data-testid="scope-panel"
          role="dialog"
          aria-label={t("command.scope")}
          className="aivie-glass-strong max-h-[360px] w-[480px] max-w-[calc(100vw-16px)] overflow-y-auto rounded-[20px] p-2 text-[13px]"
        >
          <MenuTitle>{t("command.app")}</MenuTitle>
          <MenuRow
            selected={privateApp === ""}
            onClick={() => {
              sendCommand({ cmd: "set_private", app: "" })
              setScopeOpen(false)
              focusTextarea()
            }}
          >
            <span className="truncate">{t("command.fullScreen")}</span>
          </MenuRow>
          {apps.slice(0, 6).map((a) => (
            <MenuRow
              key={a.exe}
              selected={privateApp.toLowerCase() === a.exe.toLowerCase()}
              onClick={() => {
                sendCommand({ cmd: "set_private", app: a.exe })
                setScopeOpen(false)
                focusTextarea()
              }}
            >
              <span className="truncate">{a.exe}</span>
              {a.title && a.title.toLowerCase() !== a.exe.toLowerCase() && (
                <span className="ml-auto max-w-[160px] truncate text-[11px] text-muted-foreground">{a.title}</span>
              )}
            </MenuRow>
          ))}
          {!apps.length && (
            <div className="px-2 py-1.5 text-[11px] text-muted-foreground">{t("command.fullScreen")}</div>
          )}
          <div className="my-1.5 h-px bg-border" role="separator" />
          <MenuTitle>{t("command.modes")}</MenuTitle>
          {MODES.map((m) => {
            const enabled = m.value !== "drive" || driveConsent
            return (
              <MenuRow
                key={m.value}
                selected={state.mode === m.value}
                disabled={!enabled}
                onClick={() => {
                  if (!enabled) return
                  sendCommand({ cmd: "set_mode", mode: m.value })
                  setScopeOpen(false)
                  focusTextarea()
                }}
              >
                <span className="truncate">{t(m.key)}</span>
                {!enabled && (
                  <span className="ml-auto inline-flex items-center gap-1 text-[11px] text-muted-foreground">
                    <Lock className="size-3" aria-hidden="true" />
                    {t("command.modeDriveLocked")}
                  </span>
                )}
              </MenuRow>
            )
          })}
        </div>
        </motion.div>
      )}
      </AnimatePresence>

      <PromptInput
        value={value}
        onValueChange={setValue}
        onSubmit={submit}
        maxHeight={168}
        disabled={disconnected}
        className="aivie-glass-strong command-bar w-[480px] max-w-[calc(100vw-16px)] rounded-[28px] border-0 bg-transparent p-0 shadow-none"
        data-shape="command-bar"
        data-testid="command-bar"
      >
        <div className="flex items-end gap-2 p-2 pl-2.5">
          <BrandMark size="sm" className="mb-1" />
          <div className="flex min-w-0 flex-1 flex-col">
            <PromptInputTextarea
              data-testid="command-textarea"
              aria-label={t("anchor.openInput")}
              placeholder={placeholder}
              maxLength={4000}
              autoFocus
              className="min-h-[36px] max-h-[168px] py-1.5 text-[14px] leading-[20px] text-foreground placeholder:text-muted-foreground"
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  e.preventDefault()
                  e.stopPropagation()
                  if (scopeOpen) {
                    setScopeOpen(false)
                    focusTextarea()
                  } else close()
                }
              }}
            />
            {(taskActive || contextText || audio.captureActive || state.screenActive || disconnected || audio.error) && (
              <div className="flex flex-wrap items-center gap-1.5 pb-1 pt-0.5 text-[11px] text-muted-foreground">
                {taskActive && (
                  <span
                    className="inline-flex max-w-full items-center gap-1 rounded-md bg-accent px-1.5 py-0.5 font-medium text-primary"
                    data-testid="command-task-chip"
                  >
                    {revisePending ? (
                      <span className="truncate">{t("task.changePending")}</span>
                    ) : (
                      <>
                        {task?.phase === "awaiting_confirmation" ? (
                          <span className="size-1.5 shrink-0 animate-pulse rounded-full bg-warning" aria-hidden="true" />
                        ) : (
                          <Loader2 className="size-3 shrink-0 animate-spin" aria-hidden="true" />
                        )}
                        <span className="truncate">{taskTitle}</span>
                      </>
                    )}
                  </span>
                )}
                {contextText && <span className="truncate">{contextText}</span>}
                {audio.captureActive && (
                  <span
                    className="inline-flex items-center gap-1 rounded-md bg-accent px-1.5 py-0.5 font-medium text-primary"
                    data-testid="privacy-mic-indicator"
                  >
                    <Mic className="size-3" aria-hidden="true" />
                    {t("command.recording")}
                    <Waveform level={audio.level} active={audio.captureActive} className="ml-0.5" />
                  </span>
                )}
                {state.screenActive && (
                  <span
                    className="inline-flex items-center gap-1 rounded-md bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] px-1.5 py-0.5 font-medium text-danger"
                    data-testid="privacy-screen-indicator"
                  >
                    <Monitor className="size-3" aria-hidden="true" />
                    {t("anchor.captureOn")}
                  </span>
                )}
                {disconnected && (
                  <span className="inline-flex items-center gap-1 text-danger">
                    <WifiOff className="size-3" aria-hidden="true" />
                    {t("common.disconnectHint")}
                  </span>
                )}
                {audio.error && !audio.captureActive && (
                  <span className="inline-flex items-center gap-1 text-danger">
                    <AlertTriangle className="size-3" aria-hidden="true" />
                    {t(`voice.${audio.error}`)}
                  </span>
                )}
              </div>
            )}
          </div>
          <div className="mb-0.5 flex shrink-0 items-center gap-1">
            {canStop && (
              <button
                type="button"
                data-testid="command-stop"
                className="grid size-8 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-[color-mix(in_srgb,var(--danger)_14%,transparent)] hover:text-danger disabled:pointer-events-none disabled:opacity-35"
                aria-label={t("task.stop")}
                title={t("task.stop")}
                onClick={stopTask}
              >
                {pending?.kind === "cancel" ? <Loader2 className="size-3.5 animate-spin" /> : <Square className="size-3.5" />}
              </button>
            )}
            <button
              ref={scopeButtonRef}
              type="button"
              data-testid="scope-button"
              className="inline-flex h-7 max-w-[128px] items-center gap-1 rounded-full bg-muted px-2.5 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              aria-haspopup="dialog"
              aria-expanded={scopeOpen}
              aria-label={t("command.scope")}
              title={t("command.scope")}
              onClick={openScope}
            >
              <span className="truncate">{scopeLabel}</span>
              <ChevronDown className="size-3 shrink-0" aria-hidden="true" />
            </button>
            {taskActive && (
              <button
                type="button"
                data-testid="steer-toggle"
                aria-pressed={steering}
                disabled={!canSteer && !steering}
                className={`inline-flex h-7 max-w-[168px] items-center gap-1 rounded-full px-2.5 text-[11px] font-medium transition-colors disabled:pointer-events-none disabled:opacity-45 ${
                  steering ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground hover:bg-accent hover:text-foreground"
                }`}
                title={steering ? t("command.steerHint") : t("command.queueHint")}
                onClick={() => setSteerChoice(!steering)}
              >
                {steering ? (
                  <CornerUpLeft className="size-3 shrink-0" aria-hidden="true" />
                ) : (
                  <ListPlus className="size-3 shrink-0" aria-hidden="true" />
                )}
                <span className="truncate">{steering ? t("command.steer") : t("command.queue")}</span>
              </button>
            )}
            {audio.liveSupported && (
              <button
                type="button"
                data-testid="live-button"
                className={`grid size-8 place-items-center rounded-full transition-colors ${
                  audio.liveOn
                    ? "bg-accent text-primary"
                    : "text-muted-foreground hover:bg-accent hover:text-foreground"
                } disabled:pointer-events-none disabled:opacity-35`}
                aria-label={t("voice.live")}
                aria-pressed={audio.liveOn}
                title={audio.liveOn ? t("anchor.liveListening") : t("voice.live")}
                disabled={disconnected}
                onClick={() => sendCommand({ cmd: "live", on: !audio.liveOn })}
              >
                <Radio className="size-4" />
              </button>
            )}
            <button
              type="button"
              data-testid="mic-button"
              className={`grid size-8 place-items-center rounded-full transition-colors ${
                audio.pttActive || audio.captureActive
                  ? "bg-[color-mix(in_srgb,var(--primary)_18%,transparent)] text-primary"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground"
              } disabled:pointer-events-none disabled:opacity-35`}
              aria-label={t("anchor.holdToTalk")}
              title={t("voice.ptt")}
              disabled={disconnected || !audio.micAvailable}
              onPointerDown={(e) => {
                e.preventDefault()
                if (disconnected || !audio.micAvailable) return
                sendCommand({ cmd: "ptt_start" })
              }}
              onPointerUp={(e) => {
                e.preventDefault()
                sendCommand({ cmd: "ptt_stop" })
              }}
              onPointerLeave={() => sendCommand({ cmd: "ptt_stop" })}
              onPointerCancel={() => sendCommand({ cmd: "ptt_stop" })}
            >
              <Mic className="size-4" />
            </button>
            <Button
              type="button"
              data-testid="send-button"
              size="icon"
              className="size-8 rounded-full"
              disabled={!canSend || (steering && !canSteer)}
              aria-label={steering ? t("command.apply") : t("command.send")}
              title={steering ? t("command.apply") : t("command.send")}
              onClick={submit}
            >
              <Send className="size-3.5" />
            </Button>
          </div>
        </div>
      </PromptInput>
    </div>
  )
}

function MenuTitle({ children }: { children: React.ReactNode }) {
  return (
    <div className="px-2 pb-1 pt-1.5 text-[11px] font-semibold text-muted-foreground" role="presentation">
      {children}
    </div>
  )
}

function MenuRow({
  children,
  selected,
  disabled,
  onClick,
}: {
  children: React.ReactNode
  selected?: boolean
  disabled?: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      role="menuitemradio"
      aria-checked={selected ? "true" : "false"}
      disabled={disabled}
      onClick={onClick}
      className={`flex w-full items-center gap-2 rounded-[10px] px-2 py-1.5 text-left text-[12px] transition-colors ${
        selected ? "bg-accent font-medium text-primary" : "text-foreground hover:bg-accent"
      } disabled:pointer-events-none disabled:opacity-45`}
    >
      {children}
      {selected && <Check className="ml-auto size-3.5 shrink-0 text-primary" aria-hidden="true" />}
    </button>
  )
}
