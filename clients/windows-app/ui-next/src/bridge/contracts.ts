/**
 * Typed view of the existing Aivela Rust host IPC contract.
 *
 * These types describe what the current host actually sends (`UiState::snapshot`
 * / `floating_snapshot` / `interaction::snapshot`) and accepts; they do not add
 * fields the backend does not provide. Fields are optional where older snapshots
 * or reduced floating snapshots omit them.
 */

import type { Lang } from "@/i18n"

export type UiEngine = "next" | "legacy"

export type TaskPhase =
  | "idle"
  | "queued"
  | "running"
  | "pausing"
  | "paused"
  | "awaiting_confirmation"
  | "stopping"
  | "completed"
  | "failed"
  | "cancelled"

export type AudioPhase = "off" | "ready" | "listening" | "transcribing" | "speaking" | "error"

export type ConnectionPhase = "connected" | "disconnected" | "reconnecting"

export interface TaskStep {
  action_id: string
  operation: string
  status: string
  revision: number
  evidence?: Record<string, unknown> | null
  updated_at: number
}

export interface ExternalTask {
  id: string
  revision: number
  phase: string
  title: string
  verified_count?: number | null
  total?: number | null
  app?: string | null
  mode?: string | null
  started_at?: number | null
  updated_at?: number | null
  finished_at?: number | null
  last_error?: string
  result_summary?: string
  steps?: TaskStep[]
}

export interface TaskView {
  id: string
  revision: number | null
  phase: string
  title?: string
  verified_count?: number | null
  total?: number | null
  source?: string
}

export interface TaskSummary {
  id: string
  title: string
  state: string
  notes?: string[]
}

export interface RawTranscript {
  role: string
  text: string
  is_final: boolean
}

export interface AivelaEvent {
  schema_version?: number
  seq: number
  kind: string
  task_id?: string
  revision?: number
  attempt_id?: string
  payload?: Record<string, unknown>
}

export interface Notice {
  kind: "result" | "error" | "info"
  text: string
  code?: string | null
}

export interface ProviderInfo {
  id: string
  name: string
  vendor: string
  default_model: string
  key_env?: string | null
  key_hint?: string | null
  scripted?: boolean
  key_saved?: boolean
}

export interface SettingsSnapshot {
  provider?: string
  model?: string
  stt?: string
  stt_language?: string
  mode?: string
  private_app?: string
  drive_consent?: boolean
  draw?: boolean
  voice_replies?: boolean
  live_speak?: boolean
  live_provider?: string
  live_key_env?: string | null
  live_available?: boolean
  gemini_key_saved?: boolean
  dashscope_key_saved?: boolean
  launch_at_login?: boolean
  onboarded?: boolean
  hotkey?: string
  always_on_top?: boolean
  idle_visibility?: string
  start_in_background?: boolean
  show_screen_feedback?: boolean
  auto_hide_result?: boolean
  theme?: string
  language?: string
  reduced_motion?: boolean
  material?: string
  feedback_mode?: string
  auto_quiet_fullscreen?: boolean
  ui_style?: string
  provider_name?: string
  provider_key_env?: string | null
  key_saved?: boolean
  openai_key_saved?: boolean
  deepgram_key_saved?: boolean
  needs_key?: boolean
  spec?: string
  backend?: string
  opencode_bin?: string
  desktop_state?: boolean
  task_control?: boolean
  visual_fallback?: boolean
  browser_authorized_domains?: string
  parallel_scheduling?: boolean
  omniparser_v3?: boolean
}

export interface BrainSnapshot {
  state?: string
  error?: string | null
  notes?: string[]
  mode?: string
  opencode_bin?: string
  desktop_state?: boolean
  task_control?: boolean
  visual_fallback?: boolean
  browser_authorized_domains?: string
  parallel_scheduling?: boolean
  omniparser_v3?: boolean
}

export interface SessionSnapshot {
  phase?: string
  detail?: string
  verified?: boolean
  task?: TaskView | null
}

export interface DesktopSlice {
  surface?: string
  mic?: string
  speech?: string
  task?: TaskView | null
  task_phase?: string | null
  capabilities?: Capabilities
}

export interface CommandReceipt {
  command_id: string
  intent: string
  task_id?: string | null
  revision?: number | null
  outcome: "sending" | "received" | "applying" | "applied" | "rejected" | "unknown" | "queued" | "started" | "removed" | "blocked" | "failed" | "superseded"
  error?: string
  queue_id?: string
}
export interface Receipt {
  task_id: string
  revision: number
  title: string
  phase: string
  summary: string
  verified_count?: number
  total?: number
}
export interface VoiceContext {
  intent: "revise" | "enqueue"
  draft: boolean
  task_id?: string
  revision?: number
  session_generation?: number
}
export interface VoiceTurn {
  intent?: "revise" | "enqueue"
  utterance_id?: string
  phase: "idle" | "binding" | "recording" | "finalizing" | "draft" | "submitted" | "cancelled" | "error"
  hold?: "none" | "pending" | "blocked" | "in_flight" | "unknown"
  partial?: string
  final?: string
  task_id?: string
  revision?: number
  app_label?: string
  anchor_label?: string
  pause_reasons?: string[]
  error?: string
  devices?: {id: string; label: string}[]
  selected_device?: string
  testing?: boolean
  live?: boolean
}

export interface Capabilities {
  bound_ptt_v1?: boolean
  write_hold_v1?: boolean
  context_anchor_v1?: boolean
  live_steer_v1?: boolean
  bound_live_available?: boolean
  explicit_enqueue_v1?: boolean
  command_receipts_v1?: boolean
  queue_control_v1?: boolean
  pause?: boolean
  resume?: boolean
  revise?: boolean
  cancel?: boolean
  target_tracking?: boolean
}

export interface ScreenState {
  state?: string
  scope_label?: string
}

export interface EntryUi {
  role: string
  text: string
}

export interface AppInfo {
  exe: string
  title: string
}

export interface ConfirmUi {
  id: string
  summary: string
  countdown_s: number
}

/** Union of the manager snapshot and the floating snapshot additive fields. */
export interface RawSnapshot {
  voice?: VoiceTurn
  session_generation?: number
  snapshot_seq?: number
  navigation_seq?: number
  effective_mode?: string
  queue?: { queue_id: string; position: number; mode: string; target_app: string; blocked: boolean }[]
  queue_paused?: boolean
  command_receipts?: CommandReceipt[]
  history_task_id?: string | null
  receipts?: Receipt[]
  schema_version?: number
  generation?: number
  seq?: number
  surface?: string
  mic?: string
  speech?: string
  mic_level?: number | null
  mic_available?: boolean
  screen?: ScreenState
  live_enabled?: boolean
  live?: { on?: boolean; provider?: string | null; error?: string | null }
  transcripts?: RawTranscript[]
  ptt?: { recording?: boolean; error?: string | null }
  task?: TaskView | null
  tasks?: TaskSummary[]
  target?: { label?: string; valid?: boolean } | null
  capabilities?: Capabilities
  confirmation_pending?: boolean
  notice?: Notice | null
  run?: ExternalTask | null
  settings?: SettingsSnapshot
  providers?: ProviderInfo[]
  brain?: BrainSnapshot
  session?: SessionSnapshot
  brain_error?: string | null
  live_error?: string | null
  session_detail?: string
  session_phase?: string
  desktop?: DesktopSlice | null
  apps?: AppInfo[]
  apps_loaded?: boolean
  private_app?: string
  drive_consent?: boolean
  mode?: string
  say?: string
  entries?: EntryUi[]
  events?: AivelaEvent[]
  events_seq?: number
  events_resync_count?: number
  current_task?: string | null
  steps?: Array<{ cmd_id: string; line: string; ok?: boolean | null; error?: string | null }>
  hotkey?: string
  manager_tab?: string
  icon?: string
  disclosure?: string
  recipients?: string[]
  consent?: string[] | null
  confirm?: ConfirmUi | null
  entry_style?: string
  language?: string
  theme?: string
  material?: string
  feedback_mode?: string
  reduced_motion?: boolean
  live_available?: boolean
  ui_style?: string
  ui_engine?: string
  // Floating additive fields from main.rs FLOAT_RICH:
  live_provider?: string | null
  ptt_error?: string | null
}

export interface RegionShape {
  x: number
  y: number
  w: number
  h: number
  r: number
}

export type SettingsPatch = Record<string, string | boolean | number | null>

interface BoundCommand {
  command_id: string
  session_generation: number
}
export type HostCommand =
  | (BoundCommand & { cmd: "enqueue"; text: string; scope: string; mode: string; replay?: true })
  | (BoundCommand & { cmd: "queue_remove"; queue_id: string })
  | (BoundCommand & { cmd: "queue_resume" | "queue_clear" })
  | { cmd: "ptt_cancel"; surface?: "quick" | "center" }
  | { cmd: "ready" }
  | { cmd: "floating_ready" }
  | { cmd: "resize_pill"; scope: "primary" | "input"; w: number; h: number; regions: RegionShape[] }
  | { cmd: "open_quick"; task_id?: string; revision?: number }
  | { cmd: "hide_quick" }
  | { cmd: "quick_closed" }
  | { cmd: "submit"; text: string }
  | ({ cmd: "ptt_start"; surface?: "quick" | "center" } & Partial<VoiceContext>)
  | ({ cmd: "voice_context"; surface: "quick" | "center" } & VoiceContext)
  | { cmd: "voice_dismiss"; utterance_id: string }
  | { cmd: "voice_refresh" | "voice_permissions" | "stop_speaking" | "retry_connection" }
  | { cmd: "voice_select"; device_id: string }
  | { cmd: "voice_test"; enabled: boolean }
  | { cmd: "ptt_stop"; surface?: "quick" | "center" }
  | { cmd: "live"; on: boolean }
  | (Partial<BoundCommand> & { cmd: "pause"; task_id: string; revision: number })
  | (Partial<BoundCommand> & { cmd: "resume"; task_id: string; revision: number })
  | (Partial<BoundCommand> & { cmd: "cancel"; task_id: string; revision: number })
  | (BoundCommand & { cmd: "revise"; task_id: string; revision: number; instruction: string; scope: string; mode: string })
  | { cmd: "set_mode"; mode: string }
  | { cmd: "set_private"; app: string }
  | { cmd: "list_apps" }
  | { cmd: "open_manager"; tab?: string }
  | { cmd: "open_settings"; tab?: string }
  | { cmd: "open_history"; tab?: string; task_id?: string }
  | { cmd: "prefill_input"; text: string }
  | { cmd: "dismiss_notice" }
  | { cmd: "drag" }
  | { cmd: "minimize" }
  | { cmd: "hide" }
  | { cmd: "quit" }
  | { cmd: "stop" }
  | { cmd: "save_settings"; [key: string]: unknown }
  | { cmd: "clear_key"; env: string }
  | { cmd: "set_drive_consent"; value: boolean }
  | { cmd: "consent_accept" }
  | { cmd: "consent_decline" }
  | { cmd: "jserror"; message: string }

/** Front-end projection suggested by the V3.1 guide (§6). */
export interface AudioState {
  /** Single headline phase; capture and playback booleans remain separate. */
  phase: AudioPhase
  micEnabled: boolean
  micAvailable: boolean
  captureActive: boolean
  playbackActive: boolean
  liveSupported: boolean
  liveOn: boolean
  pttActive: boolean
  bargeIn: boolean
  level?: number
  error?: string | null
}

export interface ProjectedTask {
  id: string
  revision: number
  phase: TaskPhase
  rawPhase: string
  title: string
  active: boolean
  paused: boolean
  awaitingConfirmation: boolean
  stepText: string
  steps: Array<{
    id: string
    label: string
    status: string
    kind: "ok" | "error" | "running" | "idle"
    technical: string
  }>
  completedCount: number
  totalSteps: number
  verifiedCount?: number
  total?: number
  app?: string
  mode?: string
  startedAt?: number
  finishedAt?: number
  resultSummary: string
  lastError: string
  capabilities: Capabilities
  othersCount: number
  queuedCount: number
}

export interface PresentationState {
  sessionId: string
  sequence: number
  connection: ConnectionPhase
  connectionDetail: string
  brainState: string
  verified: boolean
  task: ProjectedTask | null
  audio: AudioState
  transcript: {
    final: RawTranscript | null
    partial: RawTranscript | null
    history: RawTranscript[]
  }
  notice: Notice | null
  screenActive: boolean
  screenScope: string
  targetLabel: string
  entryStyle: "icon" | "bar" | "tray"
  theme: "system" | "light" | "dark"
  resolvedDark: boolean
  material: string
  reducedMotion: boolean
  language: Lang
  settings: SettingsSnapshot
  privateApp: string
  mode: string
  surface: string
  events: AivelaEvent[]
  eventsSeq: number
  resyncCount: number
}

export interface PresentationEnvelope {
  raw: RawSnapshot
  state: PresentationState
  receivedAt: number
}
