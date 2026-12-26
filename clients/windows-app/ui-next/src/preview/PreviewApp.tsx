import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { RotateCcw } from "lucide-react"
import { FloatingApp } from "@/components/floating/FloatingApp"
import { CommandBar, getQuickController } from "@/components/quick/CommandBar"
import { CenterApp } from "@/components/center/CenterApp"
import type { PageId } from "@/components/center/navigation"
import { setMockTransport } from "@/bridge/ipc"
import type { HostCommand, RawSnapshot, TaskPhase } from "@/bridge/contracts"
import { usePresentationStore } from "@/stores/presentation"
import { useT } from "@/hooks/useT"
import { PREVIEW_STATES, getPreviewDef, type PreviewSurface } from "@/fixtures/states"

type ThemeChoice = "light" | "dark"
type LangChoice = "en" | "zh-CN"
type BgChoice = "light" | "dark" | "busy" | "solid-light" | "solid-dark"

const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v)) as T

const PHASE_TO_SNAPSHOT: Record<TaskPhase, string> = {
  idle: "idle",
  queued: "queued",
  running: "running",
  pausing: "pausing",
  paused: "paused",
  awaiting_confirmation: "waiting",
  stopping: "cancelling",
  completed: "done",
  failed: "failed",
  cancelled: "stopped",
}

export function PreviewApp() {
  const t = useT()
  const initial = PREVIEW_STATES[0]
  const [defId, setDefId] = useState(initial.id)
  const [surface, setSurface] = useState<PreviewSurface>(initial.surface)
  const [theme, setTheme] = useState<ThemeChoice>("light")
  const [bg, setBg] = useState<BgChoice>("light")
  const [dpi, setDpi] = useState(100)
  const [lang, setLang] = useState<LangChoice>("en")
  const [centerPage, setCenterPage] = useState<PageId>("appearance")
  const [snapshot, setSnapshot] = useState<RawSnapshot>(() => initial.build({ theme: "light", language: "en" }))
  const [nonce, setNonce] = useState(0)
  const snapshotRef = useRef(snapshot)
  snapshotRef.current = snapshot
  const surfaceRef = useRef(surface)
  surfaceRef.current = surface
  const historyRef = useRef<HostCommand[]>([])

  const applyState = useCallback(
    (id: string, opts?: { keepSurface?: boolean }) => {
      const def = getPreviewDef(id)
      const next = def.build({ theme, language: lang })
      setDefId(def.id)
      if (!opts?.keepSurface) setSurface(def.surface)
      setCenterPage(def.centerPage ?? "appearance")
      snapshotRef.current = next
      setSnapshot(next)
      setNonce((n) => n + 1)
    },
    [theme, lang],
  )

  const update = useCallback((mutator: (snap: RawSnapshot) => void) => {
    const next = clone(snapshotRef.current)
    mutator(next)
    snapshotRef.current = next
    setSnapshot(next)
  }, [])

  const handleCommand = useCallback(
    (cmd: HostCommand) => {
      historyRef.current = [...historyRef.current.slice(-30), cmd]
      switch (cmd.cmd) {
        case "ready":
        case "floating_ready":
        case "resize_pill":
        case "drag":
        case "minimize":
        case "hide":
        case "quit":
        case "quick_closed":
          return
        case "open_quick":
          setSurface("quick")
          setDefId("input-empty")
          setNonce((n) => n + 1)
          return
        case "hide_quick":
          setSurface("floating")
          return
        case "open_settings":
          setSurface("center")
          setCenterPage("appearance")
          setDefId("appearance")
          setNonce((n) => n + 1)
          return
        case "open_history":
          setSurface("center")
          setCenterPage("history")
          setDefId("history")
          setNonce((n) => n + 1)
          return
        case "open_manager":
          setSurface("center")
          setCenterPage((cmd.tab as PageId) || "home")
          setNonce((n) => n + 1)
          return
        case "prefill_input": {
          setSurface("quick")
          setDefId("input-typing")
          setNonce((n) => n + 1)
          const text = cmd.text
          window.setTimeout(() => getQuickController()?.prefill(text), 120)
          return
        }
        case "enqueue":
        case "submit": {
          const text = String(cmd.text || "").trim()
          if (!text) return
          update((s) => {
            s.notice = null
            s.task = { id: "task-preview", revision: 0, phase: "running", title: text.slice(0, 80) }
            s.current_task = "task-preview"
            s.run = {
              id: "task-preview",
              revision: 0,
              phase: "running",
              title: text.slice(0, 80),
              verified_count: 0,
              total: null,
              app: s.private_app || "",
              mode: s.mode || "dry-run",
              started_at: Date.now() / 1000,
              updated_at: Date.now() / 1000,
              last_error: "",
              result_summary: "",
              steps: [],
            }
            s.events = [...(s.events || []), { schema_version: 1, seq: (s.events_seq || 0) + 1, kind: "task.created", task_id: "task-preview", revision: 0, payload: { label: text.slice(0, 80) } }]
            s.events_seq = (s.events_seq || 0) + 1
          })
          setSurface("floating")
          setDefId("running")
          return
        }
        case "ptt_start":
          update((s) => {
            s.ptt = { recording: true, error: null }
            s.mic = "listening"
            s.mic_level = 0.42
          })
          return
        case "ptt_cancel":
        case "ptt_stop":
          update((s) => {
            s.ptt = { recording: false, error: null }
            s.mic = "off"
            s.mic_level = 0
          })
          return
        case "live":
          update((s) => {
            s.live_enabled = cmd.on
            s.live = { on: cmd.on, provider: cmd.on ? "gemini-live:gemini-live-1" : null, error: null }
            s.live_available = true
            s.mic = cmd.on ? "listening" : "off"
            s.mic_level = cmd.on ? 0.35 : 0
          })
          return
        case "pause":
        case "resume":
        case "cancel": {
          update((s) => {
            if (!s.task) return
            if (cmd.cmd === "cancel") {
              s.task = null
              s.run = null
              s.notice = null
              s.current_task = null
              return
            }
            const phase = cmd.cmd === "pause" ? "paused" : "running"
            const revision = (s.task.revision || 0) + 1
            s.task = { ...s.task, phase, revision }
            if (s.run) s.run = { ...s.run, phase, revision }
            s.capabilities = { ...s.capabilities, pause: phase !== "paused", resume: true }
          })
          return
        }
        case "revise":
          update((s) => {
            if (!s.task) return
            const revision = (s.task.revision || 0) + 1
            s.command_receipts = [{ command_id: cmd.command_id, task_id: s.task.id, revision, intent: "revise", outcome: "applied" }]
            s.task = { ...s.task, revision, phase: "running" }
            if (s.run) s.run = { ...s.run, revision, phase: "running" }
          })
          return
        case "set_private":
          update((s) => {
            s.private_app = cmd.app
            if (s.settings) s.settings.private_app = cmd.app
            if (!cmd.app && s.mode === "background") {
              s.mode = "dry-run"
              if (s.settings) s.settings.mode = "dry-run"
            }
          })
          return
        case "set_mode":
          update((s) => {
            s.mode = cmd.mode
            if (s.settings) s.settings.mode = cmd.mode
          })
          return
        case "set_drive_consent":
          update((s) => {
            s.drive_consent = cmd.value
            if (s.settings) s.settings.drive_consent = cmd.value
            if (!cmd.value && s.mode === "drive") {
              s.mode = "dry-run"
              if (s.settings) s.settings.mode = "dry-run"
            }
          })
          return
        case "dismiss_notice":
          update((s) => {
            s.notice = null
          })
          return
        case "consent_accept":
        case "consent_decline":
          update((s) => {
            s.consent = null
          })
          return
        case "clear_key":
          update((s) => {
            if (!s.settings) return
            if (cmd.env === "OPENAI_API_KEY") s.settings.openai_key_saved = false
            else if (cmd.env === "DEEPGRAM_API_KEY") s.settings.deepgram_key_saved = false
            else if (cmd.env === "GEMINI_API_KEY") s.settings.gemini_key_saved = false
            else if (cmd.env === "DASHSCOPE_API_KEY") s.settings.dashscope_key_saved = false
            else s.settings.key_saved = false
          })
          return
        case "save_settings": {
          const patch = { ...(cmd as Record<string, unknown>) }
          delete patch.cmd
          update((s) => {
            if (!s.settings) s.settings = {}
            const st = s.settings as Record<string, unknown>
            for (const [k, v] of Object.entries(patch)) {
              if (k === "api_key") {
                if (typeof v === "string" && v.trim()) st.key_saved = true
              } else if (k === "openai_key") {
                if (typeof v === "string" && v.trim()) st.openai_key_saved = true
              } else if (k === "deepgram_key") {
                if (typeof v === "string" && v.trim()) st.deepgram_key_saved = true
              } else if (k === "gemini_key") {
                if (typeof v === "string" && v.trim()) st.gemini_key_saved = true
              } else if (k === "dashscope_key") {
                if (typeof v === "string" && v.trim()) st.dashscope_key_saved = true
              } else if (k === "finish_onboarding") {
                if (v === true) {
                  st.onboarded = true
                  s.settings = { ...s.settings, onboarded: true }
                }
              } else if (k === "reset_onboarding") {
                if (v === true) st.onboarded = false
              } else {
                st[k] = v
              }
            }
            // mirror the fields the floating snapshot exposes at the top level
            if (typeof patch.mode === "string") s.mode = patch.mode
            if (typeof patch.private_app === "string") s.private_app = patch.private_app
            if (typeof patch.drive_consent === "boolean") s.drive_consent = patch.drive_consent
            if (typeof patch.theme === "string") s.theme = patch.theme
            if (typeof patch.language === "string") s.language = patch.language
            if (typeof patch.reduced_motion === "boolean") s.reduced_motion = patch.reduced_motion
            if (typeof patch.material === "string") s.material = patch.material
            if (typeof patch.idle_visibility === "string") s.entry_style = patch.idle_visibility
            if (typeof patch.live_provider === "string") {
              st.live_available = patch.live_provider !== "off"
              s.live_available = patch.live_provider !== "off"
            }
            if (typeof patch.voice_replies === "boolean") st.voice_replies = patch.voice_replies
            if (typeof patch.hotkey === "string") {
              s.hotkey = String(patch.hotkey)
                .split("+")
                .map((x) => x.charAt(0).toUpperCase() + x.slice(1))
                .join("+")
            }
            if (typeof patch.backend === "string") {
              s.brain = { ...s.brain, mode: patch.backend }
            }
          })
          return
        }
        default:
          return
      }
    },
    [update],
  )

  const commandRef = useRef(handleCommand)
  commandRef.current = handleCommand

  useEffect(() => {
    setMockTransport({
      send: (cmd) => commandRef.current(cmd),
      subscribe: () => () => {},
    })
    return () => setMockTransport(null)
  }, [])

  const def = useMemo(() => getPreviewDef(defId), [defId])

  useEffect(() => {
    const store = usePresentationStore.getState()
    store.applySnapshot({ ...snapshot, session_generation: 1, capabilities: { ...snapshot.capabilities, explicit_enqueue_v1: true, command_receipts_v1: true, queue_control_v1: true } }, { prefersDark: false, languageOverride: lang })
    if (def.detailsOpen) store.setDetailsOpen(true)
    else if (def.id !== "details") store.setDetailsOpen(false)
    if (def.pending) store.beginPending({ ...def.pending, sentAt: Date.now() })
    else store.clearPending()
    usePresentationStore.setState({ revisionAppliedAt: def.revisionApplied ? Date.now() : null })
  }, [snapshot, def, lang])

  useEffect(() => {
    if (surface !== "quick") return
    const id = window.setTimeout(() => {
      const ctrl = getQuickController()
      if (!ctrl) return
      ctrl.prefill(def.quickValue ?? "", false)
    }, 160)
    return () => window.clearTimeout(id)
    // Only when selecting a quick state/surface or restarting the preview.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [defId, surface, nonce])

  const statesForSurface = useMemo(() => PREVIEW_STATES.filter((s) => s.surface === surface), [surface])
  const previewDark = theme === "dark"

  return (
    <div className={`flex h-full min-h-0 flex-col ${previewDark ? "dark" : ""}`} data-testid="preview-app">
      <header
        className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b border-border bg-background px-4 py-2.5 text-foreground"
        data-testid="preview-toolbar"
      >
        <div className="mr-1 flex items-center gap-2">
          <span className="font-heading text-[13px] font-semibold">{t("preview.title")}</span>
          <span className="hidden text-[11px] text-muted-foreground xl:inline">{t("preview.subtitle")}</span>
        </div>
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          {t("preview.surface")}
          <select
            data-testid="preview-surface"
            value={surface}
            onChange={(e) => {
              const next = e.target.value as PreviewSurface
              const first = PREVIEW_STATES.find((s) => s.surface === next)
              if (first) applyState(first.id)
            }}
            className="h-7 rounded-md border border-border bg-background px-2 text-[12px] text-foreground"
          >
            <option value="floating">{t("preview.surfaceFloating")}</option>
            <option value="quick">{t("preview.surfaceQuick")}</option>
            <option value="center">{t("preview.surfaceCenter")}</option>
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          {t("preview.state")}
          <select
            data-testid="preview-state"
            value={defId}
            onChange={(e) => applyState(e.target.value)}
            className="h-7 max-w-[230px] rounded-md border border-border bg-background px-2 text-[12px] text-foreground"
          >
            {statesForSurface.map((s) => (
              <option key={s.id} value={s.id}>
                {t(s.labelKey)}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          {t("preview.theme")}
          <select
            data-testid="preview-theme"
            value={theme}
            onChange={(e) => {
              const next = e.target.value as ThemeChoice
              setTheme(next)
              const built = getPreviewDef(defId).build({ theme: next, language: lang })
              snapshotRef.current = built
              setSnapshot(built)
            }}
            className="h-7 rounded-md border border-border bg-background px-2 text-[12px] text-foreground"
          >
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          {t("preview.background")}
          <select
            data-testid="preview-bg"
            value={bg}
            onChange={(e) => setBg(e.target.value as BgChoice)}
            className="h-7 rounded-md border border-border bg-background px-2 text-[12px] text-foreground"
          >
            <option value="light">{t("preview.bgLight")}</option>
            <option value="dark">{t("preview.bgDark")}</option>
            <option value="busy">{t("preview.bgBusy")}</option>
            <option value="solid-light">{t("preview.bgSolidLight")}</option>
            <option value="solid-dark">{t("preview.bgSolidDark")}</option>
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          {t("preview.dpi")}
          <select
            data-testid="preview-dpi"
            value={dpi}
            onChange={(e) => setDpi(Number(e.target.value))}
            className="h-7 rounded-md border border-border bg-background px-2 text-[12px] text-foreground"
          >
            <option value={100}>100%</option>
            <option value={125}>125%</option>
            <option value={150}>150%</option>
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          {t("preview.language")}
          <select
            data-testid="preview-lang"
            value={lang}
            onChange={(e) => {
              const next = e.target.value as LangChoice
              setLang(next)
              const built = getPreviewDef(defId).build({ theme, language: next })
              snapshotRef.current = built
              setSnapshot(built)
            }}
            className="h-7 rounded-md border border-border bg-background px-2 text-[12px] text-foreground"
          >
            <option value="en">English</option>
            <option value="zh-CN">简体中文</option>
          </select>
        </label>
        <button
          type="button"
          className="ml-auto inline-flex h-7 items-center gap-1.5 rounded-md border border-border px-2 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground"
          onClick={() => applyState(defId)}
        >
          <RotateCcw className="size-3" />
          {t("preview.reset")}
        </button>
      </header>

      <div
        className="preview-wallpaper relative min-h-0 flex-1 overflow-hidden"
        data-bg={bg}
        data-testid="preview-stage"
      >
        <div className="flex h-full w-full items-center justify-center overflow-auto p-5">
          <div
            data-testid="preview-canvas"
            className="flex w-full items-center justify-center"
            style={{ zoom: dpi / 100 }}
          >
            {surface === "floating" && (
              <div className="flex min-h-[420px] w-full flex-col items-center justify-end pb-8">
                <div className="relative" data-testid="preview-floating-wrap">
                  <FloatingApp />
                  {def.id === "hidden" && (
                    <div className="rounded-2xl border border-dashed border-foreground/30 px-4 py-2 text-[12px] text-foreground/80">
                      {t("preview.state.hidden")}
                    </div>
                  )}
                </div>
              </div>
            )}
            {surface === "quick" && (
              <div className="flex min-h-[420px] w-full flex-col items-center justify-end pb-8">
                <div className="relative" data-testid="preview-quick-wrap">
                  <CommandBar />
                </div>
              </div>
            )}
            {surface === "center" && (
              <div
                className="preview-center-window h-[660px] w-[940px] max-h-full max-w-full overflow-hidden rounded-[14px] border border-black/10 bg-background shadow-2xl"
                data-testid="preview-center-window"
              >
                <CenterApp key={`${defId}-${centerPage}-${theme}-${lang}-${nonce}`} initialPage={centerPage} />
              </div>
            )}
          </div>
        </div>
        <div className="pointer-events-none absolute bottom-2 left-3 rounded-md bg-black/45 px-2 py-1 text-[10.5px] text-white/90">
          {t("preview.note")}
        </div>
      </div>
    </div>
  )
}
