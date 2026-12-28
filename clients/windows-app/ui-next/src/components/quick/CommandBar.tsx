import { boundVoice, voiceMatches, voiceStatus } from "@/bridge/voice"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  AlertTriangle,
  Check,
  ChevronDown,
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
import { useBoundDraft } from "@/hooks/useBoundDraft"
import { usePushToTalk } from "@/hooks/usePushToTalk"
import { control } from "@/stores/commands"
import { Button } from "@/components/ui/button"

export interface QuickController {
  prefill(text: string, replay?: boolean): void
  revise(id: string, revision: number): void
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
  const draft = useBoundDraft()
  const { value, steering, canSend } = draft
  const [progress, setProgress] = useState(false)
  const [scopeOpen, setScopeOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const scopeButtonRef = useRef<HTMLButtonElement>(null)
  const scopePanelRef = useRef<HTMLDivElement>(null)

  const disconnected = state.connection === "disconnected"
  const taskActive = !!state.task?.active
  const task = state.task
  const pending = usePresentationStore((s) => s.pending)
  const canStop = !!task?.active && task.capabilities.cancel && !disconnected && pending?.kind !== "cancel" && task.phase !== "stopping"
  useEffect(() => setProgress(false), [task?.id])
  const audio = state.audio
  const voice = raw?.voice
  const supportsVoice = boundVoice(raw)
  const caps = raw?.capabilities ?? raw?.desktop?.capabilities
  const eligible = supportsVoice ? (steering ? !!task?.capabilities.revise : !taskActive || draft.canQueue)
    : !taskActive && !value
  const ptt = usePushToTalk(eligible && !draft.stale && !draft.sending && !pending && !voice?.testing &&
    !["draft", "finalizing"].includes(voice?.phase ?? "") && !disconnected && audio.micAvailable &&
    !audio.liveOn, supportsVoice ? draft.voice : undefined)
  const status = voiceMatches(voice,state) ? voiceStatus(voice) : ""
  const [dismissed, setDismissed] = useState("")
  const key = JSON.stringify([state.sessionId, voice?.utterance_id])
  const review = voice?.phase === "draft" && !!voice.utterance_id && dismissed !== key
  const canMerge = voiceMatches(voice, state) && !!voice?.final?.trim() && !draft.sending && !draft.stale
    && (!voice.intent || voice.intent === draft.voice.intent) && (!!voice.task_id === taskActive)
  const resolve = (action: "append" | "replace" | "discard") => {
    if (!review || !voice?.utterance_id || usePresentationStore.getState().raw !== raw) return
    if (action !== "discard" && !canMerge) return
    if (!sendCommand({ cmd:"voice_dismiss", utterance_id:voice.utterance_id })) return
    if (action !== "discard") {
      draft.edit(action === "append" && value ? value + "\n" + voice.final : voice.final!)
    }
    setDismissed(key)
    focusTextarea()
  }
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
      revise: draft.startRevision,
      prefill(text: string, replay = true) {
        draft.prefill(text, replay)
        setScopeOpen(false)
        window.setTimeout(focusTextarea, 0)
      },
      closed() {
        setScopeOpen(false)
        try {
          document.activeElement instanceof HTMLElement && document.activeElement.blur()
        } catch {
          // ignore
        }
      },
    })
    return () => setQuickController(null)
  }, [draft])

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
    draft.message, progress, review, status, voice?.final?.length,
    canStop,

    pending?.kind,
    task?.title,
    task?.phase,
    apps.length,
    scopeLabel,
  ].join("|")
  useFloatingSize("input", rootRef, depKey)

  const contextText = useMemo(() => {
    if (voice?.anchor_label && voiceMatches(voice,state))
      return [voice.app_label,voice.anchor_label].filter(Boolean).join(" · ")
    if (state.targetLabel) return `${t("command.context")}: ${state.targetLabel}`
    return ""
  }, [state, voice, t])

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
        onValueChange={draft.edit}
        onSubmit={draft.submit}
        maxHeight={72}
        disabled={disconnected}
        className="aivie-glass-strong command-bar w-[480px] max-w-[calc(100vw-16px)] rounded-[28px] border-0 bg-transparent p-0 shadow-none"
        data-shape="command-bar"
        data-testid="command-bar"
      >
        <div className="flex flex-col gap-1 p-2.5">
          {taskActive && task && (
            <div className="flex min-w-0 items-center gap-1 px-1 text-xs">
              <BrandMark size="sm" />
              <span data-testid="command-task-chip" className="min-w-0 flex-1 truncate font-semibold" title={task.title}>{task.title}</span>
              <button type="button" data-testid="command-progress" aria-expanded={progress} onMouseDown={e=>e.preventDefault()} className="h-8 rounded-full px-2 text-primary hover:bg-accent" onClick={() => setProgress(!progress)}>{t("v33.progress")}</button>
              {disconnected && <button type="button" className="rounded-full px-2 py-1 text-danger" onClick={()=>sendCommand({cmd:"stop"})}>{t("v33.emergency")}</button>}
              {canStop && <button type="button" data-testid="command-stop" className="inline-flex h-8 items-center gap-1 rounded-full px-2 text-danger hover:bg-muted" onClick={() => control(task, "cancel")}>
                <Square className="size-3" />{t("v33.stop")}
              </button>}
            </div>
          )}
          {progress && taskActive && task && <div role="status" className="rounded-xl bg-muted px-3 py-2 text-xs">
            {task.stepText}
            {task.verifiedCount != null && " · " + t("task.verifiedN", {done: task.verifiedCount})}
          </div>}
          <div className="flex min-w-0 flex-col">
            <PromptInputTextarea
              data-testid="command-textarea"
              aria-label={t("anchor.openInput")}
              placeholder={placeholder}
              readOnly={!!draft.sending}
              onCompositionStart={draft.compose}
              autoFocus
              className="min-h-[36px] max-h-[72px] overflow-y-auto py-1.5 text-[14px] leading-[20px] text-foreground placeholder:text-muted-foreground"
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  e.preventDefault()
                  e.stopPropagation()
                  if (["binding","recording","finalizing"].includes(voice?.phase ?? "")) {
                    sendCommand({cmd:"ptt_cancel",surface:"quick"})
                  } else if (review) resolve("discard")
                  else if (scopeOpen) {
                    setScopeOpen(false)
                    focusTextarea()
                  } else close()
                }
              }}
            />
            {(contextText || audio.captureActive || state.screenActive || disconnected || audio.error) && (
              <div className="flex flex-wrap items-center gap-1.5 pb-1 pt-0.5 text-[11px] text-muted-foreground">
                {contextText && <span className="min-w-0 break-words" title={contextText}>{contextText}</span>}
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
          {status && !review && voice?.phase !== "draft" && (
            <p role="status" className="flex items-center gap-2 rounded-xl bg-accent px-3 py-1.5 text-xs">
              <span className="min-w-0 flex-1 truncate">{t(status)}{voiceMatches(voice,state) && voice?.phase === "recording" && voice.partial ? " · " + voice.partial : ""}</span>
              {["binding","recording","finalizing"].includes(voice?.phase ?? "") && <button type="button"
                className="font-medium text-danger" onClick={()=>sendCommand({cmd:"ptt_cancel",surface:"quick"})}>{t("v34.stopNow")}</button>}
            </p>
          )}
          {review && <div data-testid="voice-review" className="rounded-xl bg-muted px-3 py-2 text-xs">
            <p role="status" className="max-h-24 overflow-y-auto break-words">{canMerge ? voice?.final : t("v34.targetLost")}</p>
            <div className="mt-1 flex gap-2">
              {canMerge && <>
                <button type="button" className="h-8 font-semibold text-primary" onClick={()=>resolve("append")}>{t("v34.append")}</button>
                <button type="button" className="h-8 text-primary" onClick={()=>resolve("replace")}>{t("v34.replace")}</button>
              </>}
              <button type="button" className="ml-auto h-8 text-danger" onClick={()=>resolve("discard")}>{t("v33.discard")}</button>
            </div>
          </div>}
          {!!draft.message && <div role="status" className="flex flex-wrap items-center gap-2 rounded-xl bg-muted px-3 py-1.5 text-xs">
            <span className="flex-1">{t(draft.message)}</span>
            {!draft.sending && draft.stale && task?.capabilities.revise && !draft.replay &&
              <button type="button" className="h-8 text-primary" onClick={() => draft.choose(true)}>{t("v33.rebind")}</button>}
            {!draft.sending && draft.stale && draft.canQueue &&
              <button type="button" className="h-8 text-primary" onClick={() => draft.choose(false)}>{t("command.queue")}</button>}
            {!draft.sending && value && <button type="button" className="h-8 text-danger" onClick={draft.clear}>{t("v33.discard")}</button>}
          </div>}
          <div className="flex min-w-0 flex-wrap items-center gap-1 text-[11px] font-medium">
            {taskActive && task ? <div className="inline-flex rounded-full bg-muted p-0.5">
              <button type="button" data-testid="steer-toggle" aria-pressed={steering}
                disabled={!!draft.sending || review || draft.stale || !draft.modern || !task.capabilities.revise || draft.replay}
                className="h-8 rounded-full px-2 aria-pressed:bg-primary aria-pressed:text-primary-foreground disabled:opacity-60"
                onClick={() => draft.choose(true)}>{t("v33.adjust")}</button>
              <button type="button" data-testid="queue-toggle" aria-pressed={!steering}
                disabled={!!draft.sending || review || draft.stale || !draft.canQueue}
                className="h-8 rounded-full px-2 aria-pressed:bg-primary aria-pressed:text-primary-foreground disabled:opacity-60"
                onClick={() => draft.choose(false)}>{t("command.queue")}</button>
            </div> : <BrandMark size="sm" />}
            <button
              ref={scopeButtonRef}
              type="button"
              data-testid="scope-button"
              disabled={!!draft.sending || taskActive}
              className="inline-flex h-8 max-w-[110px] items-center gap-1 rounded-full bg-muted px-2.5 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              aria-haspopup="dialog"
              aria-expanded={scopeOpen}
              aria-label={t("command.scope")}
              title={t("command.scope")}
              onClick={openScope}
            >
              <span className="truncate">{scopeLabel}</span>
              <ChevronDown className="size-3 shrink-0" aria-hidden="true" />
            </button>
            <span className="flex-1" />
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
                disabled={!audio.liveOn && (disconnected || !!voice?.testing || audio.captureActive ||
                  ((taskActive || supportsVoice) && !caps?.bound_live_available))}
                onClick={() => sendCommand({ cmd: "live", on: !audio.liveOn })}
              >
                <Radio className="size-4" />
              </button>
            )}
            <button
              type="button"
              data-testid="mic-button"
              className={`inline-flex h-8 min-w-8 items-center justify-center gap-1 rounded-full transition-colors ${
                audio.pttActive || audio.captureActive
                  ? "bg-[color-mix(in_srgb,var(--primary)_18%,transparent)] text-primary"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground"
              } disabled:pointer-events-none disabled:opacity-35`}
              aria-label={t("anchor.holdToTalk")}
              title={taskActive && !supportsVoice ? t("v33.pttBlocked") : t("v34.holdKey")}
              {...ptt}
            >
              <Mic className="size-4" />
              {supportsVoice && <span className="voice-hold-label">{t("anchor.holdToTalk")}</span>}
            </button>
            <Button
              type="button"
              data-testid="send-button"
              size="sm"
              className="h-8 rounded-full px-2.5 text-xs"
              disabled={!canSend}
              onClick={draft.submit}
            >
              <Send className="size-3.5" />
              {t(steering ? "command.apply" : taskActive ? "v33.enqueue" : "command.send")}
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
