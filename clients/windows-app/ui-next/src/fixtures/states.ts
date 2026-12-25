import type { RawSnapshot, ExternalTask, TaskStep, ProviderInfo, AppInfo, AivelaEvent } from "@/bridge/contracts"
import type { PageId } from "@/components/center/navigation"
import type { PendingKind } from "@/stores/presentation"

export type PreviewSurface = "floating" | "quick" | "center"

export interface PreviewDef {
  id: string
  labelKey: string
  surface: PreviewSurface
  centerPage?: PageId
  detailsOpen?: boolean
  pending?: { kind: PendingKind; taskId: string; revision: number }
  revisionApplied?: boolean
  quickValue?: string
  build: (opts: { theme: "light" | "dark"; language: "en" | "zh-CN" }) => RawSnapshot
}

const PROVIDERS: ProviderInfo[] = [
  { id: "deepseek", name: "DeepSeek", vendor: "deepseek", default_model: "deepseek-flash", key_env: "DEEPSEEK_API_KEY", key_hint: "Used for chat and tools.", scripted: false, key_saved: true },
  { id: "openai", name: "OpenAI", vendor: "openai", default_model: "gpt-6-luna", key_env: "OPENAI_API_KEY", key_hint: "Used for chat and tools.", scripted: false, key_saved: false },
  { id: "anthropic", name: "Anthropic", vendor: "anthropic", default_model: "claude-sonnet-4-5", key_env: "ANTHROPIC_API_KEY", key_hint: "Used for chat and tools.", scripted: false, key_saved: false },
  { id: "demo", name: "Demo", vendor: "demo", default_model: "demo", key_env: null, key_hint: "A scripted model for a first look: no key, no network.", scripted: true, key_saved: false },
  { id: "ollama", name: "Ollama", vendor: "ollama", default_model: "qwen3:8b", key_env: null, key_hint: "Runs locally on this PC.", scripted: false, key_saved: false },
]

const APPS: AppInfo[] = [
  { exe: "notepad.exe", title: "Untitled - Notepad" },
  { exe: "calc.exe", title: "Calculator" },
  { exe: "explorer.exe", title: "Downloads" },
]

const SAMPLE_TASKS = [
  { id: "task-1", title: "Type hello in Notepad", state: "done", notes: ["Typed hello and verified the text."] },
  { id: "task-2", title: "Fill the October column", state: "done", notes: ["Filled 12 rows and saved."] },
  { id: "task-3", title: "Summarize open windows", state: "queued", notes: [] },
]

const SAMPLE_TRANSCRIPTS = [
  { role: "user", text: "帮我打开记事本并输入 hello", is_final: true },
  { role: "assistant", text: "已经打开记事本，正在输入 hello。", is_final: true },
  { role: "user", text: "顺便帮我检查一下有没有保存", is_final: true },
]

const SAMPLE_EVENTS: AivelaEvent[] = [
  { schema_version: 1, seq: 1, kind: "session.ready", payload: { status: "ready" } },
  { schema_version: 1, seq: 2, kind: "task.created", task_id: "task-1", revision: 0, payload: { label: "Type hello in Notepad" } },
  { schema_version: 1, seq: 3, kind: "action.started", task_id: "task-1", revision: 0, attempt_id: "attempt-abc123def456", payload: { label: "Click Save" } },
  { schema_version: 1, seq: 4, kind: "action.result", task_id: "task-1", revision: 0, attempt_id: "attempt-abc123def456", payload: { outcome: "verified", label: "Clicked Save" } },
  { schema_version: 1, seq: 5, kind: "task.updated", task_id: "task-1", revision: 1, payload: { status: "completed", label: "Typed hello and verified" } },
]

const SAMPLE_ENTRIES = [
  { role: "system", text: "Settings saved." },
  { role: "system", text: "Sharing: full screen" },
  { role: "user", text: "Type hello in Notepad" },
]

function step(id: string, operation: string, status: string, revision: number, updated_at: number): TaskStep {
  return { action_id: id, operation, status, revision, updated_at }
}

function runningRun(overrides: Partial<ExternalTask> = {}): ExternalTask {
  const now = Math.floor(Date.now() / 1000) - 18
  return {
    id: "task-1",
    revision: 1,
    phase: "running",
    title: "Type hello in Notepad",
    verified_count: 2,
    total: 3,
    app: "Notepad",
    mode: "dry-run",
    started_at: now,
    updated_at: now + 18,
    finished_at: null,
    last_error: "",
    result_summary: "",
    steps: [
      step("a1", "observe:count", "succeeded", 0, now + 2),
      step("a2", "act:type", "succeeded", 0, now + 8),
      step("a3", "verify:text", "running", 1, now + 18),
    ],
    ...overrides,
  }
}

function baseSnapshot(): RawSnapshot {
  return {
    schema_version: 1,
    generation: 12,
    seq: 37,
    surface: "capsule",
    mic: "off",
    speech: "silent",
    mic_level: 0,
    mic_available: true,
    screen: { state: "off", scope_label: "Full screen" },
    live_enabled: false,
    live: { on: false, provider: null, error: null },
    transcripts: [],
    ptt: { recording: false, error: null },
    live_available: false,
    task: null,
    tasks: SAMPLE_TASKS,
    target: null,
    capabilities: { pause: true, resume: true, revise: true, cancel: true, target_tracking: true },
    confirmation_pending: false,
    notice: null,
    run: (() => {
      const doneAt = Math.floor(Date.now() / 1000) - 42
      return {
        id: "task-1",
        revision: 1,
        phase: "done",
        title: "Type hello in Notepad",
        verified_count: 1,
        total: 1,
        app: "Notepad",
        mode: "dry-run",
        started_at: doneAt - 20,
        updated_at: doneAt,
        finished_at: doneAt,
        last_error: "",
        result_summary: "Typed hello in Notepad and verified the text.",
        steps: [
          step("h1", "observe:window", "succeeded", 0, doneAt - 17),
          step("h2", "act:type", "succeeded", 0, doneAt - 10),
          step("h3", "verify:text", "succeeded", 0, doneAt),
        ],
      }
    })(),
    settings: {
      provider: "deepseek",
      model: "deepseek-flash",
      stt: "deepseek:asr",
      stt_language: "zh",
      mode: "dry-run",
      private_app: "",
      drive_consent: false,
      draw: true,
      voice_replies: true,
      live_speak: true,
      live_provider: "off",
      live_key_env: null,
      live_available: false,
      gemini_key_saved: false,
      dashscope_key_saved: false,
      launch_at_login: false,
      onboarded: true,
      hotkey: "alt+shift+space",
      always_on_top: false,
      idle_visibility: "icon",
      start_in_background: true,
      show_screen_feedback: true,
      auto_hide_result: true,
      theme: "light",
      language: "en",
      reduced_motion: false,
      material: "tint",
      feedback_mode: "collaborative",
      auto_quiet_fullscreen: true,
      ui_style: "google-material",
      provider_name: "DeepSeek",
      provider_key_env: "DEEPSEEK_API_KEY",
      key_saved: true,
      openai_key_saved: false,
      deepgram_key_saved: false,
      needs_key: false,
      spec: "deepseek:deepseek-flash",
      backend: "opencode",
      opencode_bin: "",
      desktop_state: true,
      task_control: true,
      visual_fallback: false,
      browser_authorized_domains: "",
      parallel_scheduling: false,
      omniparser_v3: false,
    },
    providers: PROVIDERS,
    brain: {
      state: "ready",
      error: null,
      notes: ["Engine ready on this PC.", "OpenCode 1.19.6 · desktop tools restricted"],
      mode: "opencode",
      opencode_bin: "",
      desktop_state: true,
      task_control: true,
      visual_fallback: false,
      browser_authorized_domains: "",
      parallel_scheduling: false,
      omniparser_v3: false,
    },
    session: { phase: "waiting", detail: "Ready", verified: true, task: null },
    brain_error: null,
    live_error: null,
    session_detail: "Ready",
    session_phase: "waiting",
    desktop: null,
    apps: APPS,
    apps_loaded: true,
    private_app: "",
    drive_consent: false,
    mode: "dry-run",
    say: "",
    entries: SAMPLE_ENTRIES,
    events: SAMPLE_EVENTS,
    events_seq: 5,
    events_resync_count: 0,
    current_task: null,
    steps: [],
    hotkey: "Alt+Shift+Space",
    manager_tab: "settings",
    disclosure: "",
    recipients: [],
    consent: null,
    confirm: null,
    entry_style: "icon",
    language: "en",
    theme: "light",
    material: "tint",
    feedback_mode: "collaborative",
    reduced_motion: false,
    live_provider: null,
    ptt_error: null,
  }
}

function withTask(base: RawSnapshot, phase: string, overrides: Partial<ExternalTask> = {}): RawSnapshot {
  const run = runningRun({ phase, ...overrides })
  base.task = { id: run.id, revision: run.revision, phase, title: run.title, verified_count: run.verified_count, total: run.total, source: "aivela" }
  base.run = run
  base.capabilities = { pause: phase !== "paused", resume: true, revise: true, cancel: true, target_tracking: true }
  base.current_task = run.id
  base.surface = "capsule"
  return base
}

export const PREVIEW_STATES: PreviewDef[] = [
  { id: "idle-icon", labelKey: "preview.state.idle-icon", surface: "floating", build: (o) => finish(baseSnapshot(), o, { entry_style: "icon" }) },
  { id: "idle-bar", labelKey: "preview.state.idle-bar", surface: "floating", build: (o) => finish(baseSnapshot(), o, { entry_style: "bar" }) },
  { id: "hidden", labelKey: "preview.state.hidden", surface: "floating", build: (o) => finish(baseSnapshot(), o, { entry_style: "tray" }) },
  { id: "input-empty", labelKey: "preview.state.input-empty", surface: "quick", build: (o) => finish(baseSnapshot(), o, { entry_style: "icon" }) },
  { id: "input-typing", labelKey: "preview.state.input-typing", surface: "quick", quickValue: "Check the latest report and save it", build: (o) => finish(baseSnapshot(), o, {}) },
  { id: "input-ime", labelKey: "preview.state.input-ime", surface: "quick", quickValue: "nǐ hǎo", build: (o) => finish(baseSnapshot(), o, {}) },
  { id: "input-multiline", labelKey: "preview.state.input-multiline", surface: "quick", quickValue: "Open Notepad, type the meeting notes line by line,\nthen save the file as notes.txt on the desktop\nand tell me when it is verified.", build: (o) => finish(baseSnapshot(), o, {}) },
  {
    id: "listening",
    labelKey: "preview.state.listening",
    surface: "floating",
    build: (o) => {
      const b = baseSnapshot()
      b.ptt = { recording: true, error: null }
      b.mic = "listening"
      b.mic_level = 0.48
      b.entry_style = "icon"
      return finish(b, o, {})
    },
  },
  {
    id: "partial",
    labelKey: "preview.state.partial",
    surface: "floating",
    build: (o) => {
      const b = baseSnapshot()
      b.ptt = { recording: true, error: null }
      b.mic = "listening"
      b.mic_level = 0.62
      b.transcripts = [{ role: "user", text: "帮我把记事本里的内容保存", is_final: false }]
      return finish(b, o, {})
    },
  },
  {
    id: "final",
    labelKey: "preview.state.final",
    surface: "floating",
    build: (o) => {
      const b = baseSnapshot()
      b.transcripts = [{ role: "user", text: "帮我把记事本里的内容保存为报告", is_final: true }]
      return finish(b, o, { entry_style: "icon" })
    },
  },
  {
    id: "speaking",
    labelKey: "preview.state.speaking",
    surface: "floating",
    build: (o) => {
      const b = baseSnapshot()
      b.speech = "playing"
      b.transcripts = [{ role: "assistant", text: "已经帮你打开记事本，正在输入内容。", is_final: true }]
      return finish(b, o, {})
    },
  },
  { id: "running", labelKey: "preview.state.running", surface: "floating", build: (o) => finish(withTask(baseSnapshot(), "running"), o, {}) },
  {
    id: "running-listening",
    labelKey: "preview.state.running-listening",
    surface: "floating",
    build: (o) => {
      const b = withTask(baseSnapshot(), "running")
      b.ptt = { recording: true, error: null }
      b.mic = "listening"
      b.mic_level = 0.36
      b.transcripts = [
        { role: "user", text: "用 C 列而不是 B 列", is_final: false },
      ]
      return finish(b, o, {})
    },
  },
  {
    id: "bargein",
    labelKey: "preview.state.bargein",
    surface: "floating",
    build: (o) => {
      const b = withTask(baseSnapshot(), "running")
      b.speech = "interrupting"
      b.ptt = { recording: true, error: null }
      b.mic = "listening"
      b.mic_level = 0.4
      b.transcripts = [
        { role: "assistant", text: "正在为你填写表格…", is_final: true },
        { role: "user", text: "先停一下，改用 C 列", is_final: false },
      ]
      b.events = [...SAMPLE_EVENTS, { schema_version: 1, seq: 6, kind: "speech.interrupted", payload: { outcome: "interrupted", barge_in: true } }]
      b.events_seq = 6
      return finish(b, o, {})
    },
  },
  {
    id: "revise-pending",
    labelKey: "preview.state.revise-pending",
    surface: "floating",
    detailsOpen: true,
    pending: { kind: "revise", taskId: "task-1", revision: 1 },
    build: (o) => {
      const b = withTask(baseSnapshot(), "running", { phase: "revising" })
      b.task!.phase = "revising"
      return finish(b, o, {})
    },
  },
  {
    id: "revise-applied",
    labelKey: "preview.state.revise-applied",
    surface: "floating",
    detailsOpen: true,
    revisionApplied: true,
    build: (o) => finish(withTask(baseSnapshot(), "running", { revision: 2, title: "Type hello in Notepad" }), o, {}),
  },
  {
    id: "paused",
    labelKey: "preview.state.paused",
    surface: "floating",
    build: (o) => finish(withTask(baseSnapshot(), "paused"), o, {}),
  },
  {
    id: "resumed",
    labelKey: "preview.state.resumed",
    surface: "floating",
    build: (o) => finish(withTask(baseSnapshot(), "running"), o, {}),
  },
  {
    id: "stopped",
    labelKey: "preview.state.stopped",
    surface: "floating",
    build: (o) => {
      const b = baseSnapshot()
      b.task = null
      b.run = null
      b.notice = null
      return finish(b, o, {})
    },
  },
  {
    id: "queued",
    labelKey: "preview.state.queued",
    surface: "floating",
    build: (o) => {
      const b = withTask(baseSnapshot(), "queued", { steps: [], verified_count: 0, total: null })
      b.tasks = [
        { id: "task-3", title: "Summarize open windows", state: "queued", notes: [] },
        { id: "task-1", title: "Organize Downloads folder", state: "active", notes: [] },
      ]
      b.task = { id: "task-3", revision: 0, phase: "queued", title: "Summarize open windows" }
      b.run = null
      b.current_task = "task-3"
      b.capabilities = { pause: false, resume: false, revise: false, cancel: true, target_tracking: false }
      return finish(b, o, {})
    },
  },
  {
    id: "awaiting-confirm",
    labelKey: "preview.state.awaiting-confirm",
    surface: "floating",
    build: (o) => {
      const b = withTask(baseSnapshot(), "waiting", { phase: "waiting" })
      b.confirmation_pending = true
      b.confirm = { id: "confirm-1", summary: "Click Save in Notepad and write report.txt", countdown_s: 48 }
      b.task!.phase = "waiting"
      return finish(b, o, {})
    },
  },
  {
    id: "completed",
    labelKey: "preview.state.completed",
    surface: "floating",
    build: (o) => {
      const b = baseSnapshot()
      b.notice = { kind: "result", text: "Typed hello in Notepad and verified the text.", code: null }
      return finish(b, o, {})
    },
  },
  {
    id: "error",
    labelKey: "preview.state.error",
    surface: "floating",
    build: (o) => {
      const b = baseSnapshot()
      b.notice = { kind: "error", text: "Could not find the Save button in the active window.", code: "off_target_window" }
      b.run = runningRun({ phase: "failed", last_error: "Could not find the Save button in the active window." })
      return finish(b, o, {})
    },
  },
  {
    id: "disconnected",
    labelKey: "preview.state.disconnected",
    surface: "floating",
    build: (o) => {
      const b = baseSnapshot()
      b.brain = { ...b.brain, state: "error", error: "Connection to the engine was lost." }
      b.brain_error = "Connection to the engine was lost."
      b.session = { phase: "error", detail: "Connection lost", verified: false }
      b.session_phase = "error"
      b.session_detail = "Connection lost"
      b.notice = { kind: "error", text: "Connection to the engine was lost.", code: "brain" }
      return finish(b, o, {})
    },
  },
  {
    id: "details",
    labelKey: "preview.state.details",
    surface: "floating",
    detailsOpen: true,
    build: (o) => finish(withTask(baseSnapshot(), "running"), o, {}),
  },
  {
    id: "revise-failed",
    labelKey: "preview.state.revise-failed",
    surface: "floating",
    detailsOpen: true,
    build: (o) => {
      const b = withTask(baseSnapshot(), "running", { revision: 2 })
      b.notice = { kind: "error", text: "The task changed before your revision arrived. Try again.", code: "stale" }
      return finish(b, o, {})
    },
  },
  {
    id: "reduced-motion",
    labelKey: "preview.state.reduced-motion",
    surface: "floating",
    build: (o) => {
      const b = withTask(baseSnapshot(), "running")
      b.ptt = { recording: true, error: null }
      b.mic = "listening"
      b.mic_level = 0.3
      b.transcripts = [{ role: "user", text: "把这一列改成日期格式", is_final: false }]
      const snap = finish(b, o, {})
      snap.reduced_motion = true
      snap.settings = { ...snap.settings, reduced_motion: true }
      return snap
    },
  },
  {
    id: "solid-material",
    labelKey: "preview.state.solid-material",
    surface: "floating",
    build: (o) => {
      const snap = finish(withTask(baseSnapshot(), "running"), o, {})
      snap.material = "solid"
      snap.settings = { ...snap.settings, material: "solid" }
      return snap
    },
  },
  {
    id: "appearance",
    labelKey: "preview.state.appearance",
    surface: "center",
    centerPage: "appearance",
    build: (o) => finish(baseSnapshot(), o, {}),
  },
  {
    id: "history",
    labelKey: "preview.state.history",
    surface: "center",
    centerPage: "history",
    build: (o) => {
      const b = baseSnapshot()
      b.transcripts = SAMPLE_TRANSCRIPTS
      return finish(b, o, {})
    },
  },
  {
    id: "models",
    labelKey: "preview.state.models",
    surface: "center",
    centerPage: "models",
    build: (o) => finish(baseSnapshot(), o, {}),
  },
  {
    id: "privacy",
    labelKey: "preview.state.privacy",
    surface: "center",
    centerPage: "privacy",
    build: (o) => {
      const b = baseSnapshot()
      b.screen = { state: "streaming", scope_label: "Notepad" }
      b.private_app = "notepad.exe"
      b.private_app = "notepad.exe"
      return finish(b, o, {})
    },
  },
  {
    id: "onboarding",
    labelKey: "preview.state.onboarding",
    surface: "center",
    build: (o) => {
      const b = baseSnapshot()
      b.settings = { ...b.settings, onboarded: false, provider: "deepseek", model: "deepseek-flash", key_saved: false }
      return finish(b, o, {})
    },
  },
]

function finish(
  base: RawSnapshot,
  opts: { theme: "light" | "dark"; language: "en" | "zh-CN" },
  extra: Partial<RawSnapshot>,
): RawSnapshot {
  const snap: RawSnapshot = { ...base, ...extra }
  snap.theme = opts.theme
  snap.language = opts.language
  snap.entry_style = extra.entry_style ?? base.entry_style ?? "icon"
  snap.settings = { ...(base.settings ?? {}), theme: opts.theme, language: opts.language, idle_visibility: snap.entry_style }
  return snap
}

export function getPreviewDef(id: string): PreviewDef {
  return PREVIEW_STATES.find((s) => s.id === id) ?? PREVIEW_STATES[0]
}
