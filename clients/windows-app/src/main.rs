#![windows_subsystem = "windows"]
// The settings snapshot is one large json! object; give macro expansion room.
#![recursion_limit = "256"]

//! Aivela for Windows: the desktop app.
//!
//! A tray app with a WebView2 popover (onboarding, settings, command box,
//! task steps, history), a floating confirmation card, a global push-to-talk
//! shortcut with microphone capture, agent voice playback, and the shared
//! Rust client core (`freefall-client-core`) with the real Windows backends
//! (capture, UI Automation, SendInput, low-level hooks) from
//! `freefall-windows`. The brain is the Python `serve` process this app
//! starts with a fresh owner token.

mod audio;
mod brain;
mod collaboration;
mod control_bridge;
mod floating;
mod glass;
mod hotkey;
mod interaction;
mod overlay;
mod placement;
mod presentation_settings;
mod session;
mod settings;
mod tray;
mod tts;
mod voice;

use std::path::PathBuf;
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};

use freefall_client_core::protocol::Mode;
use serde::Serialize;
use serde_json::{Value, json};
use tao::dpi::{LogicalSize, PhysicalPosition};
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy};
use tao::platform::windows::WindowBuilderExtWindows;
use tao::window::{Icon, WindowBuilder};
use wry::{WebView, WebViewBuilder};

use audio::Mic;
use brain::BrainHandle;
use hotkey::{Hotkey, HotkeyEvent, HotkeyMonitor};
use interaction::{ControlKind, InteractionEvent, Notice, Surface, TaskPhase, TaskView};
use session::{AppInfo, Capabilities as TaskCaps, Configure, ExternalTask, SessionEvent, TaskOp, UiCommand};
use settings::{
    KEY_ACCOUNTS, PROVIDERS, Settings, consent_path, delete_key, hotkey_clash_with_freefall, normalize_entry_style,
    normalize_language, normalize_live_provider, normalize_ui_style, parse_ui_style, set_launch_at_login,
    settings_for_ui, store_key,
};
use tray::{Tray, TrayEvent};

const MAIN_HTML: &str = include_str!(concat!(env!("OUT_DIR"), "/main.html"));
/// V3.1 React Control Center (single-file build). Legacy main.html remains the
/// fallback when AIVELA_UI_ENGINE=legacy.
const NEXT_CENTER_HTML: &str = include_str!("../ui-next/dist/center.html");
const CONFIRM_HTML: &str = include_str!("../ui/confirm.html");
const PUPPERTINO_CSS: &str = include_str!("../ui/vendor/puppertino/puppertino-desktop.scoped.css");
const CONFIRM_APPLE_CSS: &str = include_str!("../ui/confirm-apple.css");

/// Confirmation card document with the vendored Puppertino (Apple Glass) CSS
/// and its integration sheet spliced into the style block.
fn confirm_html() -> String {
    CONFIRM_HTML
        .replace("/*__PUPPERTINO_CSS__*/", PUPPERTINO_CSS)
        .replace("/*__CONFIRM_APPLE_CSS__*/", CONFIRM_APPLE_CSS)
}
const OVERLAY_HTML: &str = include_str!("../ui/overlay.html");
const ICON_RGBA: &[u8] = include_bytes!("../assets/icon-48.rgba");
const ICON_PNG: &[u8] = include_bytes!("../assets/icon-64.png");

/// The loop's messages. `Clone` exists because tao clones the window target
/// that owns the proxy, not because a message is ever duplicated.
#[derive(Clone)]
enum MainMsg {
    Session(SessionEvent),
    Tray(TrayEvent),
    Hotkey(HotkeyEvent),
    /// The brain handle arrives here by reference-counted slot (`None` when
    /// cloning a message, which never happens).
    Brain(Option<std::sync::Arc<std::sync::Mutex<BrainHandle>>>, Option<String>),
    Watch,
    Ipc(Value),
    IpcConfirm(Value),
    IpcOverlay(Value),
    IpcFloating(Value),
    /// A scheduler wake tagged with the generation it was armed for.
    Tick(u64),
}

#[derive(Clone, Serialize)]
struct ConfirmUi {
    id: String,
    summary: String,
    countdown_s: f64,
}

#[derive(Clone, Serialize)]
struct TaskUi {
    id: String,
    title: String,
    state: String,
    notes: Vec<String>,
}

#[derive(Clone, Serialize)]
struct StepUi {
    cmd_id: String,
    line: String,
    ok: Option<bool>,
    error: Option<String>,
}

#[derive(Clone, Serialize)]
struct EntryUi {
    role: String,
    text: String,
}

#[derive(Clone, Serialize)]
struct TranscriptUi {
    role: String,
    text: String,
    is_final: bool,
}

/// Keep one growing partial line per speaker in the snapshot: streaming ASR
/// sends many partials per utterance, and a final supersedes them. Finals and
/// other speakers' lines stay in order.
fn record_transcript(transcripts: &mut Vec<TranscriptUi>, role: &str, text: String, is_final: bool) {
    if !is_final {
        // Move the speaker's pending partial to the tail so the newest partial
        // is always last, whichever speaker it belongs to.
        if let Some(idx) = transcripts.iter().rposition(|t| t.role == role && !t.is_final) {
            let mut line = transcripts.remove(idx);
            line.text = text;
            transcripts.push(line);
            return;
        }
        transcripts.push(TranscriptUi {
            role: role.to_string(),
            text,
            is_final: false,
        });
        if transcripts.len() > 40 {
            let drain = transcripts.len() - 40;
            transcripts.drain(..drain);
        }
        return;
    }
    transcripts.retain(|t| !(t.role == role && !t.is_final));
    transcripts.push(TranscriptUi {
        role: role.to_string(),
        text,
        is_final: true,
    });
    if transcripts.len() > 40 {
        let drain = transcripts.len() - 40;
        transcripts.drain(..drain);
    }
}

struct UiState {
    collaboration: collaboration::View,
    voice: voice::Voice,
    mic_level: f32,
    settings: Settings,
    brain_state: String,
    /// V3 unified EventStream snapshot tail from the control bridge (already
    /// sanitized and bounded there). Reset when the runtime generation changes.
    events: Vec<Value>,
    events_seq: u64,
    events_resync_count: u64,
    brain_error: Option<String>,
    brain_notes: Vec<String>,
    session_phase: String,
    session_detail: String,
    verified: bool,
    disclosure: String,
    recipients: Vec<String>,
    consent: Option<Vec<String>>,
    confirm: Option<ConfirmUi>,
    live: bool,
    live_provider: Option<String>,
    live_error: Option<String>,
    transcripts: Vec<TranscriptUi>,
    ptt: bool,
    ptt_error: Option<String>,
    tasks: Vec<TaskUi>,
    current_task: Option<String>,
    steps: Vec<StepUi>,
    /// Rich external Task Run View from the Aivela bridge (None for native).
    run: Option<ExternalTask>,
    say: String,
    entries: Vec<EntryUi>,
    apps: Vec<AppInfo>,
    apps_loaded: bool,
    mic_available: bool,
    hotkey_label: String,
    /// Which manager tab the settings window should show when opened:
    /// "settings" (default) or "history" (from a result card's receipt link).
    manager_tab: String,
}

impl UiState {
    fn new(settings: Settings, mic_available: bool, hotkey_label: String) -> UiState {
        UiState {
            collaboration: Default::default(),
            voice: Default::default(),
            mic_level: 0.,
            settings,
            brain_state: "starting".into(),
            events: Vec::new(),
            events_seq: 0,
            events_resync_count: 0,
            brain_error: None,
            brain_notes: Vec::new(),
            session_phase: "waiting".into(),
            session_detail: "Starting the brain…".into(),
            verified: false,
            disclosure: String::new(),
            recipients: Vec::new(),
            consent: None,
            confirm: None,
            live: false,
            live_provider: None,
            live_error: None,
            transcripts: Vec::new(),
            ptt: false,
            ptt_error: None,
            tasks: Vec::new(),
            current_task: None,
            steps: Vec::new(),
            run: None,
            say: String::new(),
            entries: Vec::new(),
            apps: Vec::new(),
            apps_loaded: false,
            mic_available,
            hotkey_label,
            manager_tab: "settings".into(),
        }
    }

    fn entry(&mut self, role: &str, text: impl Into<String>) {
        let text = text.into();
        if text.trim().is_empty() {
            return;
        }
        self.entries.push(EntryUi {
            role: role.into(),
            text,
        });
        if self.entries.len() > 120 {
            let drain = self.entries.len() - 120;
            self.entries.drain(..drain);
        }
    }

    fn snapshot(&self) -> Value {
        let providers: Vec<Value> = PROVIDERS
            .iter()
            .map(|p| {
                json!({
                    "id": p.id,
                    "name": p.name,
                    "vendor": p.vendor,
                    "default_model": p.default_model,
                    "key_env": p.key_env,
                    "key_hint": p.key_hint,
                    "scripted": p.scripted,
                    "key_saved": p.key_env.map(|e| settings::load_key(e).is_some()).unwrap_or(false),
                })
            })
            .collect();
        let mut snapshot = json!({
            "settings": settings_for_ui(&self.settings),
            "providers": providers,
            "brain": {
                "state": self.brain_state,
                "error": self.brain_error,
                "notes": self.brain_notes,
                "mode": self.settings.backend_id(),
                "opencode_bin": self.settings.opencode_bin,
                "desktop_state": self.settings.desktop_state,
                "task_control": self.settings.task_control,
                "visual_fallback": self.settings.visual_fallback,
                "browser_authorized_domains": self.settings.browser_authorized_domains,
                "parallel_scheduling": self.settings.parallel_scheduling,
                "omniparser_v3": self.settings.omniparser_v3,
            },
            "session": {
                "phase": self.session_phase,
                "detail": self.session_detail,
                "verified": self.verified,
            },
            "disclosure": self.disclosure,
            "recipients": self.recipients,
            "consent": self.consent,
            "confirm": self.confirm,
            "live": {
                "on": self.live,
                "provider": self.live_provider,
                "error": self.live_error,
            },
            "transcripts": self.transcripts,
            "events": self.events,
            "events_seq": self.events_seq,
            "events_resync_count": self.events_resync_count,
            "voice": self.voice.raw,
            "mic_level":self.mic_level,
            "ptt": {"recording": self.ptt, "error": self.ptt_error},
            "tasks": self.tasks,
            "current_task": self.current_task,
            "steps": self.steps,
            "run": self.run,
            "say": self.say,
            "entries": self.entries,
            "apps": self.apps,
            "apps_loaded": self.apps_loaded,
            "mic_available": self.mic_available,
            "hotkey": self.hotkey_label,
            "manager_tab": self.manager_tab,
            "icon": icon_data_url(),
            // The Manager reads this slice for the desktop card and the
            // honest capability hints (contract section 8).
            "desktop": DESKTOP_SLICE
                .get()
                .and_then(|m| m.lock().ok().map(|v| v.clone()))
                .unwrap_or(Value::Null),
        });
        self.collaboration
            .project(&mut snapshot, effective_mode(&self.settings).as_str());
        snapshot
    }
}

fn icon_data_url() -> String {
    static URL: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    URL.get_or_init(|| {
        const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        let mut out = String::from("data:image/png;base64,");
        let mut i = 0;
        while i + 2 < ICON_PNG.len() {
            let n = ((ICON_PNG[i] as u32) << 16) | ((ICON_PNG[i + 1] as u32) << 8) | ICON_PNG[i + 2] as u32;
            out.push(TABLE[(n >> 18) as usize & 63] as char);
            out.push(TABLE[(n >> 12) as usize & 63] as char);
            out.push(TABLE[(n >> 6) as usize & 63] as char);
            out.push(TABLE[n as usize & 63] as char);
            i += 3;
        }
        let left = ICON_PNG.len() - i;
        if left == 1 {
            let n = (ICON_PNG[i] as u32) << 16;
            out.push(TABLE[(n >> 18) as usize & 63] as char);
            out.push(TABLE[(n >> 12) as usize & 63] as char);
            out.push('=');
            out.push('=');
        } else if left == 2 {
            let n = ((ICON_PNG[i] as u32) << 16) | ((ICON_PNG[i + 1] as u32) << 8);
            out.push(TABLE[(n >> 18) as usize & 63] as char);
            out.push(TABLE[(n >> 12) as usize & 63] as char);
            out.push(TABLE[(n >> 6) as usize & 63] as char);
            out.push('=');
        }
        out
    })
    .clone()
}

fn push_main(webview: &WebView, state: &UiState, last: &mut String, ready: bool) {
    if !ready {
        return;
    }
    let json = state.snapshot().to_string();
    if *last == json {
        return;
    }
    *last = json.clone();
    let json = collaboration::sequence(&json);
    let script = format!("window.__ff && window.__ff.state({json});");
    let _ = webview.evaluate_script(&script);
}

/// Extra read-only UI data from the manager state (rich run steps, app list,
/// entry style, errors) merged into the floating snapshot. The contract
/// snapshot from `interaction` keeps its exact schema; the floating shell is
/// allowed these additive fields.
static FLOAT_RICH: std::sync::OnceLock<std::sync::Mutex<Value>> = std::sync::OnceLock::new();

/// The current UI style for the floating and confirmation windows. The
/// presentation settings owned by `interaction` cover theme/material/motion
/// only, so the UI-only `ui_style` preference lives here and is merged into
/// `floating_snapshot` and the confirmation payload.
static UI_STYLE: std::sync::OnceLock<std::sync::Mutex<String>> = std::sync::OnceLock::new();

fn set_current_ui_style(style: &str) {
    let normalized = normalize_ui_style(style);
    if let Some(slot) = UI_STYLE.get() {
        if let Ok(mut guard) = slot.lock() {
            *guard = normalized;
        }
    } else {
        let _ = UI_STYLE.set(std::sync::Mutex::new(normalized));
    }
}

fn current_ui_style() -> String {
    UI_STYLE
        .get()
        .and_then(|slot| slot.lock().ok().map(|guard| guard.clone()))
        .unwrap_or_else(|| settings::UI_STYLE_GOOGLE_MATERIAL.to_string())
}

fn refresh_float_rich(state: &UiState) {
    let mut rich = json!({
        "run": state.run,
        "tasks": state.tasks,
        "apps": state.apps,
        "apps_loaded": state.apps_loaded,
        "private_app": state.settings.private_app,
        "drive_consent": state.settings.drive_consent,
        "mode": state.settings.mode,
        "mic_available": state.mic_available,
        "say": state.say,
        "brain_error": state.brain_error,
        "live_error": state.live_error,
        "session_detail": state.session_detail,
        "psn_apps": state.apps,
        // V3 voice captions + unified event tail for the floating shell.
        "transcripts": state.transcripts,
        "live": {"on": state.live, "provider": state.live_provider, "error": state.live_error},
        "voice":state.voice.raw,
        "ptt": {"recording": state.ptt, "error": state.ptt_error},
        "session_phase": state.session_phase,
        "events": state.events,
        "events_seq": state.events_seq,
        "events_resync_count": state.events_resync_count,
    });
    state
        .collaboration
        .project(&mut rich, effective_mode(&state.settings).as_str());
    if let Some(slot) = FLOAT_RICH.get() {
        if let Ok(mut g) = slot.lock() {
            *g = rich;
        }
    } else {
        let _ = FLOAT_RICH.set(std::sync::Mutex::new(rich));
    }
}

/// The floating shell reads theme, language, entry style and reduced-motion
/// from the same snapshot. Those UI preferences are added here instead of in
/// `interaction::snapshot`, which stays the exact contract schema.
fn floating_snapshot(interaction: &interaction::Interaction) -> Value {
    let prefs = interaction.settings();
    let mut snap = interaction::snapshot_stored(interaction, prefs);
    if let Some(obj) = snap.as_object_mut() {
        obj.insert("theme".into(), Value::String(prefs.theme.as_str().into()));
        obj.insert("language".into(), Value::String(prefs.language.clone()));
        obj.insert("live_available".into(), Value::Bool(prefs.live_available));
        obj.insert(
            "entry_style".into(),
            Value::String(prefs.idle_visibility.as_str().into()),
        );
        obj.insert("reduced_motion".into(), Value::Bool(prefs.reduced_motion));
        obj.insert(
            "material".into(),
            Value::String(glass::effective_css(prefs.material, glass::SurfaceKind::Input).to_string()),
        );
        obj.insert(
            "feedback_mode".into(),
            Value::String(prefs.feedback_mode.as_str().to_string()),
        );
        obj.insert("ui_style".into(), Value::String(current_ui_style()));
        if let Some(slot) = FLOAT_RICH.get()
            && let Ok(g) = slot.lock()
            && let Some(extra) = g.as_object()
        {
            for (k, v) in extra {
                if k == "capabilities" {
                    if let (Some(c), Some(extra)) = (obj.get_mut(k).and_then(Value::as_object_mut), v.as_object()) {
                        c.extend(extra.clone());
                    }
                } else {
                    obj.insert(k.clone(), v.clone());
                }
            }
        }
    }
    snap
}

/// The trusted confirmation card uses the solid Aivie Glass tokens when the
/// V3.1 presentation layer is active; the legacy style remains for fallback.
fn confirm_ui_style(stored: &str) -> String {
    if floating::ui_engine_is_next() {
        "aivie".to_string()
    } else {
        normalize_ui_style(stored)
    }
}

fn push_confirm(
    webview: &WebView,
    confirm: Option<&ConfirmUi>,
    ready: bool,
    language: &str,
    ui_style: &str,
    theme: &str,
) {
    if !ready {
        return;
    }
    let payload = match confirm {
        Some(c) => json!({
            "show": true,
            "id": c.id,
            "summary": c.summary,
            "countdown_s": c.countdown_s,
            "language": language,
            "ui_style": ui_style,
            "theme": theme,
        }),
        None => json!({"show": false, "ui_style": ui_style, "theme": theme}),
    };
    let script = format!("window.__ffConfirm && window.__ffConfirm({});", payload);
    let _ = webview.evaluate_script(&script);
}

/// Check the Live voice configuration before touching the microphone.
/// Returns the provider spec to pass with live.start, or an actionable message
/// (shown in the UI) when Live is off or the required key is missing.
fn live_start_gate(settings: &Settings) -> Result<String, String> {
    let Some(provider) = settings.live_provider_spec() else {
        return Err("Live voice is off. Pick a provider in Settings → Voice.".into());
    };
    if structured_runtime() {
        // The session worker checks bound capture capability and attaches the epoch.
        return Ok("aivela-local".to_string());
    }
    if let Some(env) = settings.live_key_env()
        && settings::load_key(env).is_none()
    {
        return Err(format!(
            "Live voice needs an API key for {provider}: add it in Settings → Voice."
        ));
    }
    Ok(provider.to_string())
}

fn effective_mode(settings: &Settings) -> Mode {
    let requested = Mode::parse(&settings.mode).unwrap_or(Mode::DryRun);
    if settings.provider_def().scripted {
        return if requested == Mode::Guide {
            Mode::Guide
        } else {
            Mode::DryRun
        };
    }
    if requested == Mode::Drive && !settings.drive_consent {
        return if settings.private_app.trim().is_empty() {
            Mode::DryRun
        } else {
            Mode::Background
        };
    }
    if requested == Mode::Background && settings.private_app.trim().is_empty() {
        return Mode::DryRun;
    }
    requested
}

fn structured_runtime() -> bool {
    std::env::var("FREEFALL_COMPUTER_USE")
        .map(|v| v.trim().eq_ignore_ascii_case("structured"))
        .unwrap_or(false)
}

fn configure_for(settings: &Settings, brain: &BrainHandle) -> Configure {
    Configure {
        brain_url: brain.url.clone(),
        owner_token: brain.owner_token.clone(),
        mode: effective_mode(settings),
        private_app: settings.private_app.clone(),
        drive_consent: settings.drive_consent,
        structured: structured_runtime(),
    }
}

fn start_brain_async(settings: Settings, proxy: EventLoopProxy<MainMsg>) {
    std::thread::Builder::new()
        .name("freefall-brain-start".into())
        .spawn(move || {
            let exe = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("aivela.exe"));
            let result = match BrainHandle::start(&settings, &exe) {
                Ok(h) => (Some(std::sync::Arc::new(std::sync::Mutex::new(h))), None),
                Err(e) => (None, Some(e)),
            };
            let _ = proxy.send_event(MainMsg::Brain(result.0, result.1));
        })
        .ok();
}

fn icon_path() -> Option<PathBuf> {
    // Aivela's A-mark icon. `freefall.ico` is kept as the internal packaged
    // filename for older installers (its content is the Aivela icon too), so
    // the installed bin folder still resolves after the rebrand.
    let mut candidates = Vec::new();
    if let Ok(exe) = std::env::current_exe()
        && let Some(dir) = exe.parent()
    {
        candidates.push(dir.join("aivela.ico"));
        candidates.push(dir.join("freefall.ico"));
        candidates.push(dir.join("assets").join("aivela.ico"));
        candidates.push(dir.join("assets").join("freefall.ico"));
    }
    let assets = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("assets");
    candidates.push(assets.join("aivela.ico"));
    candidates.push(assets.join("freefall.ico"));
    candidates.into_iter().find(|p| p.is_file())
}

fn round_corners(title: &str) {
    use windows::Win32::Graphics::Dwm::{
        DWM_WINDOW_CORNER_PREFERENCE, DWMWA_WINDOW_CORNER_PREFERENCE, DwmSetWindowAttribute,
    };
    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }
    let w = wide(title);
    // SAFETY: find the top-level window by its unique title and set the DWM
    // corner preference (Windows 11; fails harmlessly on older builds).
    unsafe {
        if let Ok(hwnd) = windows::Win32::UI::WindowsAndMessaging::FindWindowW(
            windows::core::PCWSTR::null(),
            windows::core::PCWSTR(w.as_ptr()),
        ) && !hwnd.0.is_null()
        {
            let pref = DWM_WINDOW_CORNER_PREFERENCE(2); // DWMWCP_ROUND
            let _ = DwmSetWindowAttribute(
                hwnd,
                DWMWA_WINDOW_CORNER_PREFERENCE,
                &pref as *const _ as *const std::ffi::c_void,
                std::mem::size_of::<DWM_WINDOW_CORNER_PREFERENCE>() as u32,
            );
        }
    }
}

/// Move/resize the overlay to the monitor of the drawing's authorized target
/// (or keep it on its current monitor when the target is not reported). The
/// HTML overlay receives the matching origin so its CSS conversion stays in
/// physical pixels on mixed-DPI and negative-coordinate displays.
fn fit_overlay_to_target(
    value: &Value,
    main_window: &tao::window::Window,
    overlay_window: &tao::window::Window,
    overlay_webview: &WebView,
    ov: &mut (i32, i32, i32, i32),
) {
    let Some(target) = overlay::target_rect(value) else {
        return;
    };
    let mons = monitor_infos(main_window);
    let primary = mons.iter().position(|m| m.primary).unwrap_or(0);
    let Some((_, b)) = placement::overlay_bounds(&mons, Some(target), None, primary) else {
        return;
    };
    let next = (b.x, b.y, b.w, b.h);
    if *ov == next {
        return;
    }
    *ov = next;
    overlay_window.set_outer_position(PhysicalPosition::new(b.x, b.y));
    overlay_window.set_inner_size(tao::dpi::PhysicalSize::new(b.w.max(1) as u32, b.h.max(1) as u32));
    let _ = overlay_webview.evaluate_script(&format!(
        "window.__overlay && window.__overlay.setOrigin([{},{}]);",
        b.x, b.y
    ));
}

/// Run the effects a reduction asks for. The windows are touched only here,
/// never from the reducer: a render failure cannot change task or capture
/// state.
/// Shared quick-panel commands for the Manager and floating webviews.
/// Both `MainMsg::Ipc` and `MainMsg::IpcFloating` call this before their own
/// command match so the Manager's "Open quick panel" button and the floating
/// icon use exactly the same state transition and window lifecycle.
fn handle_quick_ipc(
    v: &Value,
    interaction: &mut interaction::Interaction,
    floating: &Option<floating::Floating>,
    main_window: &tao::window::Window,
    session_tx: &Sender<UiCommand>,
    speaker: &Option<tts::Speaker>,
) -> bool {
    match v.get("cmd").and_then(Value::as_str).unwrap_or("") {
        "open_quick" => {
            let reduction = interaction.reduce_at(InteractionEvent::Open(Surface::QuickPanel), Instant::now());
            apply_effects(
                interaction,
                reduction.effects,
                floating,
                main_window,
                session_tx,
                speaker,
            );
            schedule_tick(interaction);
            if let Some(f) = floating {
                position_quick_bottom(f, main_window, None);
                if let (Some(id), Some(rev)) = (v["task_id"].as_str(), v["revision"].as_u64()) {
                    f.evaluate_input(&format!("window.__floating?.revise?.({},{rev});", json!(id)));
                }
            }
            true
        }
        "hide_quick" | "quick_closed" => {
            let reduction = interaction.reduce_at(InteractionEvent::Close(Surface::QuickPanel), Instant::now());
            apply_effects(
                interaction,
                reduction.effects,
                floating,
                main_window,
                session_tx,
                speaker,
            );
            schedule_tick(interaction);
            true
        }
        _ => false,
    }
}

fn apply_effects(
    interaction: &mut interaction::Interaction,
    effects: Vec<interaction::Effect>,
    floating: &Option<floating::Floating>,
    main_window: &tao::window::Window,
    session_tx: &Sender<UiCommand>,
    speaker: &Option<tts::Speaker>,
) {
    use interaction::Effect;
    let idle_icon = interaction.settings().idle_visibility == presentation_settings::IdleVisibility::Icon;
    for effect in effects {
        match effect {
            Effect::ShowCapsule | Effect::HideToIcon | Effect::HideAll => {
                if let Some(f) = floating {
                    let surface = interaction.surface();
                    let _ = f.set_surface(surface, idle_icon);
                    position_floating_shell(f, main_window, surface, idle_icon);
                }
            }
            Effect::ShowQuick => {
                if let Some(f) = floating {
                    if let Err(e) = f.set_surface(Surface::QuickPanel, idle_icon) {
                        eprintln!("{e}");
                    } else {
                        position_floating_shell(f, main_window, Surface::QuickPanel, idle_icon);
                    }
                }
            }
            Effect::ShowManager => {
                main_window.set_visible(true);
                main_window.set_minimized(false);
                main_window.set_focus();
                if let Some(f) = floating {
                    let _ = f.set_surface(Surface::Manager, false);
                }
            }
            Effect::OpenConfirm | Effect::CloseConfirm => {
                // The confirmation card is owned by the existing confirm flow
                // (SessionEvent::Confirm / ConfirmDone); nothing here approves.
            }
            Effect::StopSpeaking => {
                let _ = session_tx.send(UiCommand::StopSpeaking);
                if let Some(sp) = speaker {
                    sp.stop();
                }
            }
            Effect::Send(cmd) => {
                let _ = session_tx.send(cmd);
            }
            Effect::TaskControl {
                task_id,
                revision,
                kind,
                instruction,
            } => {
                let op = match kind {
                    ControlKind::Pause => TaskOp::Pause,
                    ControlKind::Resume => TaskOp::Resume,
                    ControlKind::Cancel => TaskOp::Cancel,
                    ControlKind::Revise => TaskOp::Revise {
                        instruction: instruction.unwrap_or_default(),
                    },
                };
                let _ = session_tx.send(UiCommand::TaskControl { task_id, revision, op });
            }
            Effect::Refresh => {
                if let Some(f) = floating {
                    f.push(&floating_snapshot(interaction));
                }
            }
        }
    }
    if let Some(slot) = DESKTOP_SLICE.get()
        && let Ok(mut slice) = slot.lock()
    {
        // The Manager's copy of the same facts: the reducer's state, not a
        // second one.
        let snap = interaction::snapshot_stored(interaction, interaction.settings());
        *slice = json!({
            "surface": snap.get("surface").cloned().unwrap_or(Value::Null),
            "mic": snap.get("mic").cloned().unwrap_or(Value::Null),
            "speech": snap.get("speech").cloned().unwrap_or(Value::Null),
            // The Manager's desktop card enables Pause/Resume/Revise/Cancel
            // from this task view (id + revision + phase); keep it next to
            // task_phase so the task-control buttons are usable there too.
            "task": snap.get("task").cloned().unwrap_or(Value::Null),
            "task_phase": snap.get("task").and_then(|t| t.get("phase")).cloned().unwrap_or(Value::Null),
            "capabilities": snap.get("capabilities").cloned().unwrap_or(Value::Null),
        });
    }
}

/// The Manager's copy of the desktop slice; `apply_effects` writes it and the
/// snapshot reads it, so both windows show one truth.
static DESKTOP_SLICE: std::sync::OnceLock<std::sync::Mutex<Value>> = std::sync::OnceLock::new();

/// Re-arm the single auto-hide timer when the reducer set one. The reducer
/// One cancellable auto-hide timer for the process (replaces a sleeper thread
/// per refresh). `arm` bumps the generation, so a stale wake that was already
/// in flight is ignored by the loop; `cancel` stops the one scheduler thread.
struct TickState {
    generation: u64,
    deadline: Option<Instant>,
    stop: bool,
}

struct TickScheduler {
    state: std::sync::Mutex<TickState>,
    cv: std::sync::Condvar,
}

impl TickScheduler {
    fn new() -> std::sync::Arc<TickScheduler> {
        std::sync::Arc::new(TickScheduler {
            state: std::sync::Mutex::new(TickState {
                generation: 0,
                deadline: None,
                stop: false,
            }),
            cv: std::sync::Condvar::new(),
        })
    }

    fn arm(&self, left: Option<Duration>) {
        if let Ok(mut st) = self.state.lock() {
            st.generation = st.generation.wrapping_add(1);
            st.deadline = left.map(|d| Instant::now() + d);
            self.cv.notify_all();
        }
    }

    fn cancel(&self) {
        if let Ok(mut st) = self.state.lock() {
            st.generation = st.generation.wrapping_add(1);
            st.deadline = None;
            st.stop = true;
            self.cv.notify_all();
        }
    }

    fn current(&self) -> u64 {
        self.state.lock().map(|s| s.generation).unwrap_or(0)
    }
}

static TICK_SCHEDULER: std::sync::OnceLock<std::sync::Arc<TickScheduler>> = std::sync::OnceLock::new();

/// Re-arm the single auto-hide timer when the reducer set one (or clear it).
fn schedule_tick(interaction: &interaction::Interaction) {
    if let Some(sched) = TICK_SCHEDULER.get() {
        sched.arm(interaction.auto_hide_left(Instant::now()));
    }
}

/// The physical rectangles of every monitor (`rcMonitor` and `rcWork`) plus
/// the effective DPI, read once per placement. tao 0.38 exposes position and
/// size only, so the work area (taskbar, app bars) comes from Win32: the same
/// monitor list judging the geometry is the one the shell is placed on.
fn monitor_infos(window: &tao::window::Window) -> Vec<placement::MonitorInfo> {
    use windows::Win32::Foundation::RECT;
    use windows::Win32::Graphics::Gdi::{
        EnumDisplayMonitors, GetMonitorInfoW, HDC, HMONITOR, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromPoint,
        MonitorFromWindow,
    };
    use windows::Win32::UI::HiDpi::GetDpiForMonitor;
    use windows::Win32::UI::WindowsAndMessaging::MONITORINFOF_PRIMARY;

    fn wide(s: &std::ffi::OsStr) -> Vec<u16> {
        use std::os::windows::ffi::OsStrExt;
        s.encode_wide().chain(std::iter::once(0)).collect()
    }

    fn info_of(mon: HMONITOR, primary_hint: bool) -> Option<placement::MonitorInfo> {
        let mut mi = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        // SAFETY: `mi` is a valid out-parameter with cbSize set.
        if unsafe { GetMonitorInfoW(mon, &mut mi) }.as_bool() == false {
            return None;
        }
        let mut dpi_x = 96u32;
        let mut dpi_y = 96u32;
        // SAFETY: valid handle and out-parameters; MDT_EFFECTIVE_DPI = 0.
        let _ = unsafe {
            GetDpiForMonitor(
                mon,
                windows::Win32::UI::HiDpi::MDT_EFFECTIVE_DPI,
                &mut dpi_x,
                &mut dpi_y,
            )
        };
        let rect = |r: RECT| placement::Rect::new(r.left, r.top, r.right - r.left, r.bottom - r.top);
        Some(placement::MonitorInfo {
            // The bounds are stable for a given display arrangement and need
            // no wide-string conversion of MONITORINFOEXW.
            id: format!(
                "{},{},{}x{}",
                mi.rcMonitor.left,
                mi.rcMonitor.top,
                mi.rcMonitor.right - mi.rcMonitor.left,
                mi.rcMonitor.bottom - mi.rcMonitor.top
            ),
            work: rect(mi.rcWork),
            scale: (dpi_x as f64 / 96.0).clamp(0.5, 4.0),
            primary: primary_hint || (mi.dwFlags & MONITORINFOF_PRIMARY) != 0,
            bounds: rect(mi.rcMonitor),
        })
    }

    let mut out: Vec<placement::MonitorInfo> = Vec::new();
    // SAFETY: the callback only pushes owned data; lparam points at `out`.
    unsafe extern "system" fn cb(
        mon: HMONITOR,
        _dc: HDC,
        _r: *mut RECT,
        data: windows::Win32::Foundation::LPARAM,
    ) -> windows::core::BOOL {
        let out = unsafe { &mut *(data.0 as *mut Vec<placement::MonitorInfo>) };
        if let Some(m) = info_of(mon, false) {
            out.push(m);
        }
        windows::core::BOOL::from(true)
    }
    // SAFETY: `out` outlives the enumeration; the closure type matches.
    unsafe {
        let _ = EnumDisplayMonitors(
            None,
            None,
            Some(cb),
            windows::Win32::Foundation::LPARAM(&mut out as *mut _ as isize),
        );
    }
    if out.is_empty() {
        // Fall back to the window's own monitor, then the primary.
        // SAFETY: valid window handle; MONITOR_DEFAULTTONEAREST returns the
        // nearest monitor even for an off-screen window.
        let hwnd = windows::Win32::Foundation::HWND(
            tao::platform::windows::WindowExtWindows::hwnd(window) as *mut core::ffi::c_void
        );
        let mon = unsafe { MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST) };
        if let Some(m) = info_of(mon, true) {
            out.push(m);
        }
        let _ = MonitorFromPoint;
    }
    out
}

/// After a drag the shell reports where it ended up; this turns that into a
/// persisted anchor (monitor id + normalised position) so the next start puts
/// it back. A save is skipped when the position did not move.
fn save_floating_anchor(
    window: &tao::window::Window,
    settings: &mut Settings,
    rect: placement::Rect,
    last: &mut Option<(i32, i32)>,
) {
    if *last == Some((rect.x, rect.y)) {
        return;
    }
    *last = Some((rect.x, rect.y));
    let mons = monitor_infos(window);
    if mons.is_empty() {
        return;
    }
    // The drag's physical rect already includes DPI; convert it to the real
    // monitor + normalized anchor instead of passing physical size as DIP.
    if let Some(anchor) = placement::anchor_from_rect(&mons, rect) {
        settings.floating_anchor = anchor.clone();
        set_float_anchor(anchor);
        let _ = settings.save();
    }
}

/// The latest floating anchor for the shell placed by `apply_effects`.
static FLOAT_ANCHOR: std::sync::OnceLock<std::sync::Mutex<placement::Anchor>> = std::sync::OnceLock::new();

fn set_float_anchor(anchor: placement::Anchor) {
    if let Some(slot) = FLOAT_ANCHOR.get()
        && let Ok(mut held) = slot.lock()
    {
        *held = anchor;
    }
}

fn current_float_anchor() -> placement::Anchor {
    FLOAT_ANCHOR
        .get()
        .and_then(|slot| slot.lock().ok().map(|a| a.clone()))
        .unwrap_or_default()
}

/// v2 placement: the floating pill sits bottom-centre above the taskbar.
fn position_primary_bottom(f: &floating::Floating, main_window: &tao::window::Window, dip: Option<(u32, u32)>) {
    let mons = monitor_infos(main_window);
    if mons.is_empty() {
        return;
    }
    let primary = mons.iter().position(|m| m.primary).unwrap_or(0);
    let dip = dip.unwrap_or_else(|| f.primary_dip());
    let _ = f.resize_primary_dip(dip.0, dip.1);
    let rect = placement::place_bottom_center(&mons, primary, (dip.0 as f64, dip.1 as f64), V2_PILL_BOTTOM_MARGIN);
    f.position_primary(rect.x, rect.y, rect.w.max(1) as u32, rect.h.max(1) as u32);
}

fn position_quick_bottom(f: &floating::Floating, main_window: &tao::window::Window, dip: Option<(u32, u32)>) {
    let mons = monitor_infos(main_window);
    if mons.is_empty() {
        return;
    }
    let primary = mons.iter().position(|m| m.primary).unwrap_or(0);
    let dip = dip.unwrap_or_else(|| f.quick_dip());
    let rect = placement::place_bottom_center(&mons, primary, (dip.0 as f64, dip.1 as f64), V2_PILL_BOTTOM_MARGIN);
    f.position_quick(rect.x, rect.y, rect.w.max(1) as u32, rect.h.max(1) as u32);
}

const V2_PILL_BOTTOM_MARGIN: f64 = 14.0;
const V2_CONFIRM_DIP: (f64, f64) = (380.0, 210.0);

fn position_confirm_window(confirm_window: &tao::window::Window, main_window: &tao::window::Window) {
    let mons = monitor_infos(main_window);
    let primary = mons.iter().position(|m| m.primary).unwrap_or(0);
    let (x, y) = placement::place_confirm_above(&mons, primary, V2_CONFIRM_DIP);
    confirm_window.set_outer_position(PhysicalPosition::new(x, y));
}

/// Handle the UI's dynamic-size message for the primary pill or the quick
/// input window. Returns true when the message was a resize request.
fn resize_pill_window(v: &Value, floating: &Option<floating::Floating>, main_window: &tao::window::Window) -> bool {
    if v.get("cmd").and_then(Value::as_str) != Some("resize_pill") {
        return false;
    }
    let scope = v.get("scope").and_then(Value::as_str).unwrap_or("primary");
    let w = v.get("w").and_then(Value::as_u64).unwrap_or(0) as u32;
    let h = v.get("h").and_then(Value::as_u64).unwrap_or(0) as u32;
    if w == 0 || h == 0 {
        return true;
    }
    let Some(f) = floating else {
        return true;
    };
    if scope == "input" {
        let (pw, ph) = f.resize_quick_dip(w, h);
        let mons = monitor_infos(main_window);
        if !mons.is_empty() {
            let primary = mons.iter().position(|m| m.primary).unwrap_or(0);
            let scale = placement::scale_at(&mons, primary).max(0.1);
            let rect = placement::place_bottom_center(
                &mons,
                primary,
                (pw as f64 / scale, ph as f64 / scale),
                V2_PILL_BOTTOM_MARGIN,
            );
            f.position_quick(rect.x, rect.y, rect.w.max(1) as u32, rect.h.max(1) as u32);
        }
    } else {
        position_primary_bottom(f, main_window, Some((w, h)));
    }
    if let Some(regions) = v.get("regions").and_then(Value::as_array) {
        f.set_window_regions(scope, regions);
    }
    true
}

fn open_manager_surface(
    interaction: &mut interaction::Interaction,
    floating: &Option<floating::Floating>,
    main_window: &tao::window::Window,
    session_tx: &Sender<UiCommand>,
    speaker: &Option<tts::Speaker>,
) {
    let reduction = interaction.reduce_at(InteractionEvent::Close(Surface::QuickPanel), Instant::now());
    apply_effects(
        interaction,
        reduction.effects,
        floating,
        main_window,
        session_tx,
        speaker,
    );
    schedule_tick(interaction);
    let reduction = interaction.reduce_at(InteractionEvent::Open(Surface::Manager), Instant::now());
    apply_effects(
        interaction,
        reduction.effects,
        floating,
        main_window,
        session_tx,
        speaker,
    );
    schedule_tick(interaction);
}

/// Position the floating shell for the surface the reducer chose.
fn position_floating_shell(
    f: &floating::Floating,
    main_window: &tao::window::Window,
    surface: interaction::Surface,
    icon_allowed: bool,
) {
    match surface {
        interaction::Surface::Icon if icon_allowed => position_primary_bottom(f, main_window, Some(floating::ICON_DIP)),
        interaction::Surface::Capsule => position_primary_bottom(f, main_window, None),
        interaction::Surface::QuickPanel => position_quick_bottom(f, main_window, None),
        _ => {}
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let start_minimized = args.iter().any(|a| a == "--minimized" || a == "--hidden");

    // Single instance: a second launch shows the running window and exits.
    let _instance = match tray::lock_single_instance() {
        Some(lock) => lock,
        None => {
            if !tray::signal_existing() {
                tray::message_box(
                    "Aivela",
                    "Aivela is already running. Look for the leaf icon in the system tray.",
                );
            }
            return;
        }
    };

    // Per-monitor DPI awareness (physical pixels everywhere). COM on this
    // (UI) thread is left to tao, which initializes it as STA for drag and
    // drop; the session worker initializes COM as MTA on its own thread.
    // SAFETY: process-wide DPI setting before any window is created.
    unsafe {
        let _ = windows::Win32::UI::HiDpi::SetProcessDpiAwarenessContext(
            windows::Win32::UI::HiDpi::DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
        );
    }

    let settings = Settings::load();
    set_current_ui_style(&settings.ui_style);
    let force_show = args.iter().any(|a| a == "--settings" || a == "--show");
    // v2: the main window is a settings / history window. It opens itself only
    // for a fresh profile's one-time setup (or an explicit --show/--settings).
    let show_setup = force_show || (!settings.onboarded && !start_minimized);
    let hotkey_label = Hotkey::parse(&settings.hotkey)
        .map(|h| h.label())
        .unwrap_or_else(|_| settings.hotkey.clone());

    let event_loop = EventLoopBuilder::<MainMsg>::with_user_event().build();
    let proxy = event_loop.create_proxy();

    // One cancellable scheduler thread owns the auto-hide deadline; each arm
    // bumps a generation so a stale wake is ignored by the loop.
    let scheduler = TickScheduler::new();
    let _ = TICK_SCHEDULER.set(scheduler.clone());
    {
        let p = proxy.clone();
        let sched = scheduler.clone();
        std::thread::Builder::new()
            .name("aivela-tick".into())
            .spawn(move || {
                let mut st = match sched.state.lock() {
                    Ok(st) => st,
                    Err(_) => return,
                };
                loop {
                    if st.stop {
                        return;
                    }
                    let gen_id = match st.deadline {
                        None => {
                            st = match sched.cv.wait(st) {
                                Ok(g) => g,
                                Err(_) => return,
                            };
                            continue;
                        }
                        Some(deadline) => {
                            let now = Instant::now();
                            if now < deadline {
                                let wait = deadline.saturating_duration_since(now);
                                st = match sched.cv.wait_timeout(st, wait) {
                                    Ok((g, _)) => g,
                                    Err(_) => return,
                                };
                                continue;
                            }
                            st.deadline = None;
                            st.generation
                        }
                    };
                    drop(st);
                    if p.send_event(MainMsg::Tick(gen_id)).is_err() {
                        return;
                    }
                    st = match sched.state.lock() {
                        Ok(st) => st,
                        Err(_) => return,
                    };
                }
            })
            .ok();
    }

    // Tray icon and its menu.
    let mut tray_icon: Option<Tray> = tray::Tray::start(icon_path().as_deref(), {
        let p = proxy.clone();
        move |ev| {
            let _ = p.send_event(MainMsg::Tray(ev));
        }
    })
    .ok();

    // Global push-to-talk shortcut. A chord another product (or another
    // program) already holds is reported in the UI, not just stderr.
    let mut hotkey_error: Option<String> = None;
    let mut hotkey_monitor: Option<HotkeyMonitor> = match start_hotkey(&settings.hotkey, proxy.clone()) {
        Ok(m) => Some(m),
        Err(e) => {
            hotkey_error = Some(e);
            None
        }
    };

    // Session worker and the Aivela control bridge. The bridge owns both
    // receivers: forwarded task-control requests from the worker and the
    // runtime endpoint updates (runtime.ready / runtime.stopped) the owner
    // session validated. Nothing is discovered from environment variables.
    let (control_tx, control_rx) = std::sync::mpsc::channel();
    let (runtime_tx, runtime_rx) = std::sync::mpsc::channel();
    let (session_tx, _session_join) = session::spawn_with_hooks_and_consent(
        Box::new({
            let p = proxy.clone();
            move |ev| {
                let _ = p.send_event(MainMsg::Session(ev));
            }
        }),
        session::SpawnHooks {
            control: Some(control_tx),
            runtime: Some(runtime_tx),
            stop_voice: None,
        },
        Some(consent_path()),
    );

    // Microphone (built paused; PTT and Live play/pause it).
    let mut mic = voice::open_device(&session_tx, "default");
    let mic_available = mic.is_some();

    // The Aivela control bridge: forwards control intents to the endpoint
    // the brain publishes on the owner channel, and polls status/watch once
    // a runtime generation is ready. Until then the UI keeps Stop only.
    let mut control = {
        let tx = session_tx.clone();
        match control_bridge::Bridge::start(tx, control_rx, runtime_rx) {
            Ok(b) => Some(b),
            Err(e) => {
                eprintln!("task control: {e}");
                None
            }
        }
    };

    // Brain (started in the background so the window appears at once).
    start_brain_async(settings.clone(), proxy.clone());

    // Watchdog: brain notes/exits every half second.
    {
        let p = proxy.clone();
        std::thread::Builder::new()
            .name("freefall-watch".into())
            .spawn(move || {
                loop {
                    std::thread::sleep(Duration::from_millis(500));
                    if p.send_event(MainMsg::Watch).is_err() {
                        break;
                    }
                }
            })
            .ok();
    }

    let window_icon = Icon::from_rgba(ICON_RGBA.to_vec(), 48, 48).ok();

    // Main popover window (frameless dark card like the Mac app).
    let main_window = WindowBuilder::new()
        .with_title("Aivela")
        .with_inner_size(LogicalSize::new(940.0, 660.0))
        .with_min_inner_size(LogicalSize::new(820.0, 580.0))
        .with_resizable(true)
        .with_decorations(false)
        .with_visible(show_setup)
        .with_always_on_top(settings.always_on_top)
        .with_window_icon(window_icon.clone())
        .build(&event_loop)
        .expect("main window");
    round_corners("Aivela");

    let main_webview = WebViewBuilder::new()
        .with_html(if floating::ui_engine_is_next() {
            NEXT_CENTER_HTML
        } else {
            MAIN_HTML
        })
        .with_devtools(cfg!(debug_assertions))
        .with_ipc_handler({
            let p = proxy.clone();
            move |req| {
                if let Ok(v) = serde_json::from_str::<Value>(req.body()) {
                    let _ = p.send_event(MainMsg::Ipc(v));
                }
            }
        })
        .build(&main_window)
        .expect("main webview");

    // Floating confirmation card (shown only while a confirmation waits).
    let confirm_window = WindowBuilder::new()
        .with_title("Aivela Confirmation")
        .with_inner_size(LogicalSize::new(V2_CONFIRM_DIP.0, V2_CONFIRM_DIP.1))
        .with_resizable(false)
        .with_decorations(false)
        .with_visible(false)
        .with_always_on_top(true)
        .with_window_icon(window_icon.clone())
        .build(&event_loop)
        .expect("confirm window");
    round_corners("Aivela Confirmation");
    let confirm_webview = WebViewBuilder::new()
        .with_html(confirm_html())
        .with_ipc_handler({
            let p = proxy.clone();
            move |req| {
                if let Ok(v) = serde_json::from_str::<Value>(req.body()) {
                    let _ = p.send_event(MainMsg::IpcConfirm(v));
                }
            }
        })
        .build(&confirm_window)
        .expect("confirm webview");

    // Transparent, click-through overlay covering the authorized target's
    // monitor (or the primary display): the companion pointer and the brain's
    // drawings. Excluded from screen captures and never focusable; when
    // capture exclusion cannot be verified it stays hidden.
    let mons_at_start = monitor_infos(&main_window);
    let primary_at_start = mons_at_start.iter().position(|m| m.primary).unwrap_or(0);
    let mut ov = placement::overlay_bounds(&mons_at_start, None, None, primary_at_start)
        .map(|(_, b)| (b.x, b.y, b.w, b.h))
        .unwrap_or((0, 0, 1920, 1080));
    let overlay_window = WindowBuilder::new()
        .with_title("Aivela Overlay")
        .with_inner_size(tao::dpi::PhysicalSize::new(ov.2.max(1) as u32, ov.3.max(1) as u32))
        .with_position(PhysicalPosition::new(ov.0, ov.1))
        .with_resizable(false)
        .with_decorations(false)
        .with_transparent(true)
        .with_visible(false)
        .with_always_on_top(true)
        .with_focusable(false)
        .with_skip_taskbar(true)
        .build(&event_loop)
        .expect("overlay window");
    let _ = overlay_window.set_ignore_cursor_events(true);
    let overlay_exclude = std::env::var_os("FREEFALL_OVERLAY_CAPTURABLE").is_none();
    let mut overlay_safe = overlay::setup_overlay_window(&overlay_window, overlay_exclude)
        .map_err(|e| eprintln!("overlay: {e}"))
        .is_ok();
    if overlay_safe && overlay_exclude && !overlay::window_is_capture_excluded(&overlay_window) {
        overlay_safe = false;
        eprintln!("overlay: capture exclusion is not active; the overlay stays hidden");
    }
    let overlay_webview = WebViewBuilder::new()
        .with_html(OVERLAY_HTML)
        .with_transparent(true)
        .with_ipc_handler({
            let p = proxy.clone();
            move |req| {
                if let Ok(v) = serde_json::from_str::<Value>(req.body()) {
                    let _ = p.send_event(MainMsg::IpcOverlay(v));
                }
            }
        })
        .build(&overlay_window)
        .expect("overlay webview");

    // The floating shell (icon / capsule / quick panel), built hidden.
    let floating = floating::Floating::build(&event_loop, window_icon.clone(), proxy.clone()).ok();
    if floating.is_none() {
        eprintln!("floating shell unavailable: the Manager and tray stay usable");
    }
    let presentation = presentation_settings::PresentationSettings::from_json(&settings_for_ui(&settings));
    if let Some(f) = &floating {
        f.apply_material(&presentation);
    }
    let mut interaction = interaction::Interaction::with_settings(presentation.clone());
    let _ = FLOAT_ANCHOR.set(std::sync::Mutex::new(settings.floating_anchor.clone()));
    let _ = DESKTOP_SLICE.set(std::sync::Mutex::new(serde_json::Value::Null));
    let _ = FLOAT_RICH.set(std::sync::Mutex::new(serde_json::Value::Null));
    let mut show_feedback = settings.show_screen_feedback;
    let mut last_anchor: Option<(i32, i32)> = None;

    let mut state = UiState::new(settings.clone(), mic_available, hotkey_label);
    let mut feedback_mode = state.settings.feedback_mode.clone();
    if let Some(e) = hotkey_error {
        state.entry("error", e);
    }
    if hotkey_clash_with_freefall(&state.settings.hotkey) {
        state.entry(
            "system",
            format!(
                "Talk shortcut {} is also Freefall's configured chord: both products will hear it. Pick another shortcut in Settings.",
                state.settings.hotkey
            ),
        );
    }
    {
        let backend = state.settings.backend_id();
        let detail = if state.settings.is_opencode() {
            format!("Agent engine: {backend} ({})", state.settings.opencode_bin.trim())
        } else {
            format!("Agent engine: {backend}")
        };
        state.entry("system", detail);
    }
    let mut brain: Option<std::sync::Arc<std::sync::Mutex<BrainHandle>>> = None;
    let mut ui_ready = false;
    let mut confirm_ready = false;
    let mut last_json = String::new();
    state.voice.raw["devices"] = voice::devices();
    let mut ptt_active = false;
    let mut answered_confirmation: Option<String> = None;
    let mut live_on = false;
    let mut speaker: Option<tts::Speaker> = None;
    let mut overlay_ready = false;
    let mut overlay_queue: Vec<Value> = Vec::new();
    let mut overlay_visible = false;

    refresh_float_rich(&state);
    if show_setup {
        let reduction = interaction.reduce_at(InteractionEvent::Open(Surface::Manager), Instant::now());
        apply_effects(
            &mut interaction,
            reduction.effects,
            &floating,
            &main_window,
            &session_tx,
            &speaker,
        );
        schedule_tick(&interaction);
    } else if let Some(f) = &floating {
        let surface = interaction.surface();
        let icon_allowed = interaction.settings().idle_visibility == presentation_settings::IdleVisibility::Icon;
        let _ = f.set_surface(surface, icon_allowed);
        position_floating_shell(f, &main_window, surface, icon_allowed);
    }

    event_loop.run(move |event, _target, control_flow| {
        *control_flow = ControlFlow::Wait;
        match event {
            Event::WindowEvent { window_id, event, .. } => {
                if ptt_active
                    && matches!(event, WindowEvent::Focused(false) | WindowEvent::CloseRequested)
                    && ((state.voice.owner == "center" && window_id == main_window.id())
                        || (state.voice.owner == "quick"
                            && floating.as_ref().and_then(|f| f.quick_window_id()) == Some(window_id)))
                {
                    ptt_active = false;
                    voice::finish(&mut state, &mic, &session_tx, Some("focus_lost"));
                }
                if window_id == confirm_window.id() && matches!(event, WindowEvent::CloseRequested) {
                    if let Some(c) = state.confirm.take() {
                        let _ = session_tx.send(UiCommand::Confirm {
                            confirm_id: c.id,
                            approved: false,
                        });
                    }
                    confirm_window.set_visible(false);
                    return;
                }
                if let Some(f) = &floating
                    && f.handle_window_event(window_id, &event)
                {
                    return;
                }
                if window_id == main_window.id() && matches!(event, WindowEvent::CloseRequested) {
                    // Closing the settings window never exits Aivela: it
                    // returns to the floating entry / tray.
                    main_window.set_visible(false);
                    let reduction = interaction.reduce_at(InteractionEvent::Close(Surface::Manager), Instant::now());
                    apply_effects(
                        &mut interaction,
                        reduction.effects,
                        &floating,
                        &main_window,
                        &session_tx,
                        &speaker,
                    );
                    schedule_tick(&interaction);
                }
            }
            Event::UserEvent(msg) => {
                let hotkey = matches!(&msg, MainMsg::Hotkey(_));
                let msg = match msg {
                    MainMsg::Hotkey(HotkeyEvent::PttDown) => MainMsg::Ipc(json!({"cmd":"ptt_start"})),
                    MainMsg::Hotkey(HotkeyEvent::PttUp) => MainMsg::Ipc(json!({"cmd":"ptt_stop"})),
                    other => other,
                };
                match msg {
                    MainMsg::Brain(Some(slot), _) => {
                        let notes = slot.lock().map(|h| h.notes.clone()).unwrap_or_default();
                        brain = Some(slot);
                        state.brain_state = "ready".into();
                        state.brain_error = None;
                        state.brain_notes = notes;
                        if let Some(slot) = &brain
                            && let Ok(b) = slot.lock()
                        {
                            let cfg = configure_for(&state.settings, &b);
                            let _ = session_tx.send(UiCommand::Configure(cfg));
                        }
                    }
                    MainMsg::Brain(_, Some(e)) => {
                        brain = None;
                        state.brain_state = "error".into();
                        state.brain_error = Some(e.clone());
                        state.session_detail = "Brain not available".into();
                        state.entry("error", format!("Brain did not start: {e}"));
                        let reduction = interaction
                            .reduce_at(InteractionEvent::Notice(Notice::error(e.clone(), None)), Instant::now());
                        apply_effects(
                            &mut interaction,
                            reduction.effects,
                            &floating,
                            &main_window,
                            &session_tx,
                            &speaker,
                        );
                        schedule_tick(&interaction);
                    }
                    MainMsg::Brain(None, None) => {}
                    MainMsg::Tick(gen_id) => {
                        let current = TICK_SCHEDULER.get().map(|s| s.current()).unwrap_or(gen_id);
                        if gen_id == current {
                            let reduction =
                                interaction.reduce_at(InteractionEvent::Tick(Instant::now()), Instant::now());
                            apply_effects(
                                &mut interaction,
                                reduction.effects,
                                &floating,
                                &main_window,
                                &session_tx,
                                &speaker,
                            );
                            schedule_tick(&interaction);
                            push_main(&main_webview, &state, &mut last_json, ui_ready);
                        }
                    }
                    MainMsg::Watch => {
                        let failed = mic.as_ref().is_some_and(Mic::failed);
                        let duration = state.voice.started.elapsed().as_secs();
                        if failed {
                            state.mic_available = false;
                        }
                        if state.voice.raw["testing"] == true && (failed || duration >= 10) {
                            if let Some(m) = &mic {
                                m.stop();
                            }
                            state.voice.raw["testing"] = json!(false);
                            if failed {
                                state.voice.fail("device_failure");
                            }
                            let _ = session_tx.send(UiCommand::MicLevel(0.));
                        }
                        if failed && live_on {
                            live_on = false;
                            if let Some(m) = &mic {
                                m.stop();
                            }
                            let _ = session_tx.send(UiCommand::Live {
                                on: false,
                                provider: None,
                                speak: false,
                            });
                        }
                        if state.voice.active() {
                            let timeout = if state.voice.raw["phase"] == "finalizing" {
                                30
                            } else {
                                120
                            };
                            let lost = state.voice.raw["phase"] == "binding" && duration >= 4;
                            let unconfirmed = state.voice.raw["hold"] == "pending" && duration >= 2;
                            if failed || duration >= timeout || lost || unconfirmed {
                                if unconfirmed {
                                    state.voice.raw["hold"] = json!("unknown");
                                }
                                ptt_active = false;
                                voice::finish(
                                    &mut state,
                                    &mic,
                                    &session_tx,
                                    Some(if failed {
                                        "device_failure"
                                    } else if unconfirmed {
                                        "hold_timeout"
                                    } else {
                                        "recording_timeout"
                                    }),
                                );
                            }
                        }
                        let mut stopped = None;
                        if let Some(slot) = brain.as_ref()
                            && let Ok(mut b) = slot.lock()
                        {
                            let notes = b.refresh_notes();
                            if notes != state.brain_notes {
                                state.brain_notes = notes;
                            }
                            stopped = b.exited();
                        }
                        if let Some(why) = stopped {
                            brain = None;
                            state.brain_state = "error".into();
                            state.brain_error = Some(why);
                            state.session_detail = "The brain stopped".into();
                        }
                    }
                    MainMsg::Session(ev) => match ev {
                        SessionEvent::Voice(epoch, data) => {
                            if epoch == state.collaboration.voice_generation() {
                                if data["takeover"] == true && overlay_ready {
                                    let _ = overlay_webview.evaluate_script("window.__overlay?.interrupt()");
                                }
                                state.voice.update(&data);
                            }
                        }
                        SessionEvent::CollabReset(epoch) => {
                            if state.voice.bound || state.voice.raw["testing"] == true {
                                if let Some(m) = &mic {
                                    m.stop();
                                }
                                ptt_active = false;
                                state.ptt = false;
                            }
                            if state.voice.bound || !ptt_active {
                                state.voice.reset();
                            }
                            state.collaboration.reset(epoch);
                            state.run = None;
                            let reduction = interaction
                                .reduce_at(InteractionEvent::Generation { generation: epoch }, Instant::now());
                            apply_effects(
                                &mut interaction,
                                reduction.effects,
                                &floating,
                                &main_window,
                                &session_tx,
                                &speaker,
                            );
                        }
                        SessionEvent::CollabStatus(epoch, data) => {
                            if epoch == state.collaboration.voice_generation() {
                                state.voice.status(&data);
                            }
                            state.collaboration.sync(epoch, data);
                        }
                        SessionEvent::CollabResult(epoch, row) => state.collaboration.merge(epoch, row),
                        SessionEvent::Status {
                            phase,
                            detail,
                            verified,
                        } => {
                            state.session_phase = phase;
                            state.session_detail = detail;
                            state.verified = verified;
                        }
                        SessionEvent::Disclosure { line, recipients } => {
                            state.disclosure = line;
                            state.recipients = recipients;
                        }
                        SessionEvent::ConsentNeeded { recipients } => {
                            state.consent = Some(recipients);
                            main_window.set_visible(true);
                            main_window.set_focus();
                        }
                        SessionEvent::Task {
                            id,
                            state: tstate,
                            title,
                            notes,
                        } => {
                            if let Some(t) = state.tasks.iter_mut().find(|t| t.id == id) {
                                t.title = title;
                                t.state = tstate.clone();
                                t.notes = notes;
                            } else {
                                state.tasks.push(TaskUi {
                                    id: id.clone(),
                                    title,
                                    state: tstate.clone(),
                                    notes,
                                });
                                if state.tasks.len() > 30 {
                                    let drain = state.tasks.len() - 30;
                                    state.tasks.drain(..drain);
                                }
                            }
                            if tstate == "active" || (tstate == "queued" && state.run.is_none()) {
                                state.current_task = Some(id);
                            }
                        }
                        SessionEvent::TaskRun(task) => {
                            if let Some(t) = &task {
                                state.collaboration.remember(t);
                                if ptt_active
                                    && !interaction::phase_from_str(&t.phase).is_terminal()
                                    && (!state.voice.bound
                                        || state.voice.raw["task_id"] != t.id
                                        || state.voice.raw["revision"] != t.revision)
                                {
                                    ptt_active = false;
                                    voice::finish(&mut state, &mic, &session_tx, Some("binding_changed"));
                                }
                            }
                            state.run = task;
                        }
                        SessionEvent::Events {
                            events,
                            seq,
                            resync_count,
                        } => {
                            // The bridge already validated and sanitized these;
                            // keep only the bounded tail as a second guard.
                            let mut events = events;
                            if events.len() > control_bridge::EVENT_LIST_MAX {
                                let drain = events.len() - control_bridge::EVENT_LIST_MAX;
                                events.drain(..drain);
                            }
                            state.events = events;
                            state.events_seq = seq;
                            state.events_resync_count = resync_count;
                        }
                        SessionEvent::Label { label, detail } => {
                            if let Some(d) = detail {
                                state.session_detail = d;
                            } else if matches!(label.as_str(), "Paused" | "Listening" | "Waiting") {
                                state.session_detail = label;
                            }
                        }
                        SessionEvent::Commands { cmds } => {
                            for (cmd_id, line) in cmds {
                                state.steps.push(StepUi {
                                    cmd_id,
                                    line,
                                    ok: None,
                                    error: None,
                                });
                            }
                        }
                        SessionEvent::Result {
                            cmd_id,
                            line,
                            ok,
                            error,
                        } => {
                            if let Some(step) = state.steps.iter_mut().rev().find(|s| s.cmd_id == cmd_id) {
                                step.ok = Some(ok);
                                step.error = error;
                                if step.line.is_empty()
                                    && let Some(l) = line
                                {
                                    step.line = l;
                                }
                            } else {
                                state.steps.push(StepUi {
                                    cmd_id,
                                    line: line.unwrap_or_default(),
                                    ok: Some(ok),
                                    error,
                                });
                            }
                        }
                        SessionEvent::Say(text) => {
                            state.say = text.clone();
                            state.entry("say", text.clone());
                            if state.settings.voice_replies && !state.live && !state.voice.active() {
                                if speaker.is_none() {
                                    match tts::Speaker::new() {
                                        Ok(sp) => {
                                            let p_tts = proxy.clone();
                                            sp.set_listener(Box::new(move |st| {
                                                let ev = match st {
                                                    tts::TtsState::Playing => SessionEvent::SpeechState {
                                                        playing: true,
                                                        interrupted: false,
                                                    },
                                                    tts::TtsState::Completed => SessionEvent::SpeechState {
                                                        playing: false,
                                                        interrupted: false,
                                                    },
                                                    tts::TtsState::Stopped => SessionEvent::SpeechState {
                                                        playing: false,
                                                        interrupted: true,
                                                    },
                                                    tts::TtsState::Unknown => SessionEvent::SpeechState {
                                                        playing: false,
                                                        interrupted: false,
                                                    },
                                                };
                                                let _ = p_tts.send_event(MainMsg::Session(ev));
                                            }));
                                            speaker = Some(sp);
                                        }
                                        Err(e) => state.entry("log", format!("voice replies: {e}")),
                                    }
                                }
                                if let Some(sp) = &speaker {
                                    sp.speak(&text);
                                }
                            }
                        }
                        SessionEvent::Error { code, message } => {
                            state.entry("error", format!("{message} ({code})"));
                        }
                        SessionEvent::Confirm {
                            confirm_id,
                            summary,
                            countdown_s,
                        } => {
                            answered_confirmation = None;
                            state.confirm = Some(ConfirmUi {
                                id: confirm_id,
                                summary,
                                countdown_s,
                            });
                            position_confirm_window(&confirm_window, &main_window);
                            confirm_window.set_visible(true);
                            confirm_window.set_focus();
                            push_confirm(
                                &confirm_webview,
                                state.confirm.as_ref(),
                                confirm_ready,
                                &state.settings.language,
                                &confirm_ui_style(&state.settings.ui_style),
                                &state.settings.theme,
                            );
                        }
                        SessionEvent::ConfirmDone {
                            confirm_id,
                            approved,
                            timed_out,
                        } => {
                            if state.confirm.as_ref().is_some_and(|c| c.id == confirm_id) {
                                state.confirm = None;
                                confirm_window.set_visible(false);
                                push_confirm(
                                    &confirm_webview,
                                    None,
                                    confirm_ready,
                                    &state.settings.language,
                                    &confirm_ui_style(&state.settings.ui_style),
                                    &state.settings.theme,
                                );
                                if timed_out {
                                    state.entry("system", "Confirmation timed out: denied.");
                                } else if approved {
                                    state.entry("system", "Approved.");
                                } else {
                                    state.entry("system", "Declined.");
                                }
                            }
                        }
                        SessionEvent::Live { on, provider, error } => {
                            state.live = on;
                            state.voice.raw["live"] = json!(on);
                            state.live_provider = provider;
                            state.live_error = error.clone();
                            if let Some(e) = error {
                                state.entry("error", e);
                            }
                            if on && live_on && structured_runtime() {
                                if let Some(m) = &mic {
                                    m.start();
                                }
                            }
                            if !on && live_on {
                                if let Some(m) = &mic {
                                    m.stop();
                                }
                            }
                            live_on = on;
                        }
                        SessionEvent::Transcript { role, text, is_final } => {
                            record_transcript(&mut state.transcripts, &role, text, is_final);
                        }
                        SessionEvent::Apps(apps) => {
                            state.apps = apps;
                            state.apps_loaded = true;
                        }
                        SessionEvent::Stopped { by_user } => {
                            state.voice.reset();
                            state.consent = None;
                            if overlay_ready {
                                let _ =
                                    overlay_webview.evaluate_script("window.__overlay?.interrupt()");
                            }
                            if let Some(sp) = &speaker {
                                sp.stop();
                            }
                            if by_user {
                                state.entry("system", "Stopped.");
                            }
                            state.ptt = false;
                            state.live = false;
                            ptt_active = false;
                            live_on = false;
                            if let Some(m) = &mic {
                                m.stop();
                            }
                        }
                        SessionEvent::Ptt { recording, error } => {
                            let r =
                                interaction.reduce_at(InteractionEvent::Ptt(recording && ptt_active), Instant::now());
                            apply_effects(
                                &mut interaction,
                                r.effects,
                                &floating,
                                &main_window,
                                &session_tx,
                                &speaker,
                            );
                            schedule_tick(&interaction);
                            state.ptt = recording && ptt_active;
                            if state.ptt {
                                state.voice.raw["phase"] = json!("recording");
                            }
                            state.ptt_error = error.clone();
                            if let Some(e) = error {
                                state.voice.fail(&e);
                                state.entry("error", format!("Microphone: {e}"));
                                ptt_active = false;
                                if let Some(m) = &mic {
                                    m.stop();
                                }
                            }
                        }
                        SessionEvent::Draw(mut value) => {
                            let clear = value.get("shape").and_then(Value::as_str) == Some("clear");
                            if !clear {
                                fit_overlay_to_target(&value, &main_window, &overlay_window, &overlay_webview, &mut ov);
                                if let Some(obj) = value.as_object_mut() {
                                    obj.insert("origin".into(), json!([ov.0, ov.1]));
                                }
                            }
                            if overlay_ready && overlay_safe {
                                if !clear && !overlay_visible {
                                    overlay_window.set_visible(true);
                                    // tao can restore APPWINDOW on show. Verify before drawing.
                                    if overlay::setup_overlay_window(&overlay_window, overlay_exclude).is_err() {
                                        overlay_window.set_visible(false);
                                        overlay_safe = false;
                                        return;
                                    }
                                    overlay_visible = true;
                                }
                                let script = if clear {
                                    "window.__overlay && window.__overlay.clear();".to_string()
                                } else {
                                    format!("window.__overlay && window.__overlay.add({value});")
                                };
                                let _ = overlay_webview.evaluate_script(&script);
                            } else if !clear && overlay_safe {
                                overlay_queue.push(value);
                            }
                        }
                        SessionEvent::Log(line) => {
                            state.entry("log", line);
                        }
                        // V1.2 desktop interaction: live facts, each reduced into
                        // the one floating-state snapshot (contract section 4).
                        SessionEvent::MicLevel(level) => {
                            state.mic_level = if ptt_active || live_on || state.voice.raw["testing"] == true {
                                level
                            } else {
                                0.
                            };
                            {
                                let reduction = interaction.reduce_at(InteractionEvent::Level(level), Instant::now());
                                apply_effects(
                                    &mut interaction,
                                    reduction.effects,
                                    &floating,
                                    &main_window,
                                    &session_tx,
                                    &speaker,
                                );
                                schedule_tick(&interaction);
                            }
                        }
                        SessionEvent::SpeechState { playing, interrupted } => {
                            if !playing && let Some(sp) = &speaker {
                                // A worker-side stop_speaking clears the voice too;
                                // Speaker::stop is idempotent when already silent.
                                sp.stop();
                            }
                            let speech = if playing {
                                interaction::Speech::Playing
                            } else if interrupted {
                                interaction::Speech::Interrupting
                            } else {
                                interaction::Speech::Silent
                            };
                            {
                                let reduction = interaction.reduce_at(InteractionEvent::Speech(speech), Instant::now());
                                apply_effects(
                                    &mut interaction,
                                    reduction.effects,
                                    &floating,
                                    &main_window,
                                    &session_tx,
                                    &speaker,
                                );
                                schedule_tick(&interaction);
                            }
                        }
                        SessionEvent::CaptureState { streaming, scope } => {
                            let reduction = interaction.reduce_at(
                                InteractionEvent::Screen {
                                    state: if streaming {
                                        interaction::Screen::Streaming
                                    } else if scope.is_some() {
                                        interaction::Screen::Authorized
                                    } else {
                                        interaction::Screen::Off
                                    },
                                    scope_label: scope.clone(),
                                },
                                Instant::now(),
                            );
                            apply_effects(
                                &mut interaction,
                                reduction.effects,
                                &floating,
                                &main_window,
                                &session_tx,
                                &speaker,
                            );
                            schedule_tick(&interaction);
                        }
                        SessionEvent::TaskState {
                            id,
                            revision,
                            phase,
                            title,
                            verified_count,
                            total,
                            source,
                        } => {
                            let mapped = interaction::phase_from_str(&phase);
                            let terminal_title = title.clone();
                            let run_view = state.run.as_ref().filter(|r| r.id == id).cloned();
                            if mapped == TaskPhase::Idle && matches!(phase.as_str(), "stopped" | "cancelled") {
                                {
                                    let reduction = interaction.reduce_at(
                                        InteractionEvent::TaskClosed {
                                            id: id.clone(),
                                            phase: TaskPhase::Idle,
                                        },
                                        Instant::now(),
                                    );
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    schedule_tick(&interaction);
                                }
                            } else {
                                {
                                    let reduction = interaction.reduce_at(
                                        InteractionEvent::Task(TaskView {
                                            id,
                                            revision: Some(revision),
                                            phase: mapped,
                                            title,
                                            verified_count,
                                            total,
                                            source: interaction::TaskSource::parse(&source),
                                        }),
                                        Instant::now(),
                                    );
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    schedule_tick(&interaction);
                                }
                            }
                            // A completed/failed/unknown task becomes a clear
                            // result or error card in the floating shell. The
                            // rich run view carries the summary/error text;
                            // the title is the fallback for a legacy task.
                            if matches!(mapped, TaskPhase::Completed | TaskPhase::Failed | TaskPhase::Unknown) {
                                let notice = match mapped {
                                    TaskPhase::Completed => {
                                        let summary = run_view
                                            .as_ref()
                                            .map(|r| r.result_summary.trim().to_string())
                                            .unwrap_or_default();
                                        let generic = summary.is_empty() || summary.eq_ignore_ascii_case("completed");
                                        let text = if !generic {
                                            summary
                                        } else if !terminal_title.trim().is_empty() {
                                            format!("Done: {}", terminal_title.trim())
                                        } else {
                                            "Done".to_string()
                                        };
                                        Some(interaction::Notice::result(text))
                                    }
                                    TaskPhase::Failed => {
                                        let detail = run_view
                                            .as_ref()
                                            .map(|r| r.last_error.trim().to_string())
                                            .unwrap_or_default();
                                        let text = if detail.is_empty() {
                                            "The task failed".to_string()
                                        } else {
                                            detail
                                        };
                                        Some(interaction::Notice::error(text, None))
                                    }
                                    TaskPhase::Unknown => {
                                        Some(interaction::Notice::error("Result unknown — check what changed", None))
                                    }
                                    _ => None,
                                };
                                if let Some(notice) = notice {
                                    let reduction =
                                        interaction.reduce_at(InteractionEvent::Notice(notice), Instant::now());
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    schedule_tick(&interaction);
                                }
                            }
                        }
                        SessionEvent::TaskControl {
                            task_id,
                            revision,
                            kind,
                            accepted,
                            error,
                            phase: _,
                        } => {
                            let kind = match kind.as_str() {
                                "pause" => Some(ControlKind::Pause),
                                "resume" => Some(ControlKind::Resume),
                                "revise" => Some(ControlKind::Revise),
                                "cancel" => Some(ControlKind::Cancel),
                                _ => None,
                            };
                            if let Some(kind) = kind {
                                {
                                    let reduction = interaction.reduce_at(
                                        InteractionEvent::ControlAck {
                                            task_id,
                                            revision,
                                            kind,
                                            accepted,
                                            error,
                                        },
                                        Instant::now(),
                                    );
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    schedule_tick(&interaction);
                                }
                            }
                        }
                        SessionEvent::Capabilities {
                            pause,
                            resume,
                            revise,
                            cancel,
                            target_tracking,
                        } => {
                            let caps = interaction::Capabilities {
                                pause,
                                resume,
                                revise,
                                cancel,
                                target_tracking,
                            };
                            let r = interaction::set_capabilities(&mut interaction, caps);
                            apply_effects(
                                &mut interaction,
                                r.effects,
                                &floating,
                                &main_window,
                                &session_tx,
                                &speaker,
                            );
                        }
                        SessionEvent::Overlay(cmd) => {
                            // Path 2: absolute-pixel annotations. Without the
                            // feedback setting on, nothing is drawn (capture is
                            // untouched).
                            if show_feedback {
                                use session::OverlayCommand as Oc;
                                let value = match cmd {
                                    Oc::Upsert(v) => Some(v),
                                    Oc::Remove(id) => Some(json!({"op": "remove", "annotation_id": id})),
                                    Oc::Clear { generation, seq } => {
                                        Some(json!({"op": "clear", "generation": generation, "seq": seq}))
                                    }
                                };
                                if let Some(mut value) = value
                                    && overlay_ready
                                    && overlay_safe
                                {
                                    let is_action = value.get("category").and_then(Value::as_str) == Some("action");
                                    let quiet_action = is_action
                                        && (feedback_mode == "quiet"
                                            || (state.settings.auto_quiet_fullscreen
                                                && (foreground_fullscreen_other() || focus_or_presentation_quiet())));
                                    if !quiet_action {
                                        fit_overlay_to_target(
                                            &value,
                                            &main_window,
                                            &overlay_window,
                                            &overlay_webview,
                                            &mut ov,
                                        );
                                        if let Some(obj) = value.as_object_mut() {
                                            obj.insert("origin".into(), json!([ov.0, ov.1]));
                                        }
                                        let bounds =
                                            overlay::bounds(ov.0, ov.1, ov.2.max(1) as u32, ov.3.max(1) as u32);
                                        if let Some(script) = overlay::script_for_in(&value, bounds) {
                                            overlay_window.set_visible(true);
                                            // tao can restore APPWINDOW on show. Verify before drawing.
                                            if overlay::setup_overlay_window(&overlay_window, overlay_exclude).is_err()
                                            {
                                                overlay_window.set_visible(false);
                                                overlay_safe = false;
                                                return;
                                            }
                                            overlay_visible = true;
                                            let _ = overlay_webview.evaluate_script(&script);
                                        }
                                    }
                                }
                            }
                        }
                    },
                    MainMsg::Tray(ev) => match ev {
                        TrayEvent::Quick => {
                            let reduction =
                                interaction.reduce_at(InteractionEvent::Open(Surface::QuickPanel), Instant::now());
                            apply_effects(
                                &mut interaction,
                                reduction.effects,
                                &floating,
                                &main_window,
                                &session_tx,
                                &speaker,
                            );
                            schedule_tick(&interaction);
                            if let Some(f) = &floating {
                                position_quick_bottom(f, &main_window, None);
                            }
                        }
                        TrayEvent::Settings => {
                            state.manager_tab = "settings".into();
                            open_manager_surface(&mut interaction, &floating, &main_window, &session_tx, &speaker);
                        }
                        TrayEvent::Stop => {
                            {
                                let reduction =
                                    interaction.reduce_at(InteractionEvent::Close(Surface::QuickPanel), Instant::now());
                                apply_effects(
                                    &mut interaction,
                                    reduction.effects,
                                    &floating,
                                    &main_window,
                                    &session_tx,
                                    &speaker,
                                );
                            }
                            stop_now(
                                &session_tx,
                                &mic,
                                &mut ptt_active,
                                &mut live_on,
                                &state,
                                &main_webview,
                                &mut last_json,
                                ui_ready,
                            );
                        }
                        TrayEvent::Quit => {
                            quit_now(
                                &session_tx,
                                &mic,
                                &mut brain,
                                &mut control,
                                &mut tray_icon,
                                &mut hotkey_monitor,
                            );
                        }
                    },
                    MainMsg::Hotkey(_) => unreachable!(),
                    MainMsg::IpcConfirm(v) => match v.get("cmd").and_then(Value::as_str) {
                        Some("confirm_ready") => {
                            confirm_ready = true;
                            push_confirm(
                                &confirm_webview,
                                state.confirm.as_ref(),
                                confirm_ready,
                                &state.settings.language,
                                &confirm_ui_style(&state.settings.ui_style),
                                &state.settings.theme,
                            );
                        }
                        Some("confirm_answer") => {
                            let id = v.get("id").and_then(Value::as_str).unwrap_or("").to_string();
                            let approved = v.get("approved").and_then(Value::as_bool).unwrap_or(false);
                            if state.confirm.as_ref().is_some_and(|c| c.id == id)
                                && answered_confirmation.as_ref() != Some(&id)
                            {
                                answered_confirmation = Some(id.clone());
                                let _ = session_tx.send(UiCommand::Confirm {
                                    confirm_id: id,
                                    approved,
                                });
                            }
                        }
                        _ => {}
                    },
                    MainMsg::IpcFloating(v) | MainMsg::Ipc(v)
                        if matches!(
                            v["cmd"].as_str(),
                            Some("enqueue" | "queue_remove" | "queue_resume" | "queue_clear")
                        ) || (v.get("command_id").is_some()
                            && matches!(v["cmd"].as_str(), Some("pause" | "resume" | "cancel" | "revise"))) =>
                    {
                        if state.collaboration.begin(
                            &v,
                            &interaction,
                            &state.settings.private_app,
                            effective_mode(&state.settings).as_str(),
                        ) && session_tx.send(UiCommand::Bound(v.clone())).is_err()
                        {
                            state.collaboration.merge(
                                v["session_generation"].as_u64().unwrap_or_default(),
                                collaboration::outcome(&v, "rejected", "Session unavailable"),
                            );
                        }
                    }
                    MainMsg::IpcFloating(v) | MainMsg::Ipc(v)
                        if matches!(
                            v["cmd"].as_str(),
                            Some(
                                "ptt_start"
                                    | "ptt_stop"
                                    | "ptt_cancel"
                                    | "voice_context"
                                    | "voice_dismiss"
                                    | "voice_refresh"
                                    | "voice_select"
                                    | "voice_test"
                                    | "voice_permissions"
                                    | "retry_connection"
                                    | "stop_speaking"
                            )
                        ) =>
                    {
                        let owner = if hotkey {
                            "hotkey"
                        } else if v["surface"] == "center" {
                            "center"
                        } else {
                            "quick"
                        };
                        match collaboration::field(&v, "cmd") {
                            "voice_context" if v["session_generation"] == state.collaboration.voice_generation() => {
                                // Never let a draft created during recording be silently overwritten.
                                if v["draft"] == true && state.voice.active() && !state.voice.draft {
                                    ptt_active = false;
                                    voice::finish(&mut state, &mic, &session_tx, Some("draft_changed"));
                                }
                                state.voice.context(v);
                            }
                            "ptt_start" if !live_on && !ptt_active && !state.voice.busy() => {
                                if let Some(sp) = &speaker {
                                    sp.stop();
                                }
                                match voice::begin(&mut state, &interaction, &v, owner, &mic, &session_tx) {
                                    Ok(()) => {
                                        ptt_active = true;
                                        if state.voice.bound {
                                            state.collaboration.track_voice(&state.voice.command_id);
                                        }
                                    }
                                    Err(e) => {
                                        state.ptt_error = Some(e.into());
                                        state.voice.fail(e);
                                    }
                                }
                            }
                            "ptt_stop" | "ptt_cancel"
                                if (ptt_active || state.voice.active() && v["cmd"] == "ptt_cancel")
                                    && state.voice.owner == owner =>
                            {
                                ptt_active = false;
                                let reason = if v["cmd"] == "ptt_cancel" {
                                    Some("cancelled")
                                } else if mic.as_ref().is_some_and(Mic::failed) {
                                    Some("device_failure")
                                } else {
                                    None
                                };
                                voice::finish(&mut state, &mic, &session_tx, reason);
                            }
                            "voice_dismiss"
                                if !state.voice.active()
                                    && v["utterance_id"].is_string()
                                    && v["utterance_id"] == state.voice.raw["utterance_id"] =>
                            {
                                state.voice.clear()
                            }
                            "voice_refresh" | "voice_select" if !live_on && !ptt_active && !state.voice.busy() => {
                                state.voice.raw["devices"] = voice::devices();
                                let id = if v["cmd"] == "voice_refresh" {
                                    collaboration::field(&state.voice.raw, "selected_device")
                                } else {
                                    collaboration::field(&v, "device_id")
                                }
                                .to_string();
                                if state.voice.raw["devices"]
                                    .as_array()
                                    .is_some_and(|items| items.iter().any(|d| d["id"] == id))
                                {
                                    mic.take();
                                    mic = voice::open_device(&session_tx, &id);
                                    state.mic_available = mic.is_some();
                                    state.voice.raw["selected_device"] = json!(id);
                                    state.voice.clear();
                                    if !state.mic_available {
                                        state.voice.fail("microphone_unavailable");
                                    }
                                } else {
                                    state.voice.fail("device_changed");
                                }
                            }
                            "voice_test" if !live_on && !ptt_active && !state.voice.active() => {
                                if v["enabled"] == true && !state.voice.busy() {
                                    if mic.as_ref().is_some_and(|m| m.begin(0)) {
                                        state.voice.raw["testing"] = json!(true);
                                        state.voice.started = Instant::now();
                                    } else {
                                        state.voice.fail("device_failure");
                                    }
                                } else if v["enabled"] == false {
                                    if let Some(m) = &mic {
                                        m.stop();
                                    }
                                    state.voice.raw["testing"] = json!(false);
                                    let _ = session_tx.send(UiCommand::MicLevel(0.));
                                }
                            }
                            "voice_permissions" => {
                                let _ = std::process::Command::new("explorer.exe")
                                    .arg("ms-settings:privacy-microphone")
                                    .spawn();
                            }
                            "stop_speaking" => {
                                if let Some(sp) = &speaker {
                                    sp.stop();
                                }
                                let _ = session_tx.send(UiCommand::StopSpeaking);
                            }
                            "retry_connection" if brain.is_none() && state.brain_state == "error" => {
                                state.brain_state = "starting".into();
                                state.brain_error = None;
                                start_brain_async(state.settings.clone(), proxy.clone());
                            }
                            _ => {}
                        }
                    }
                    MainMsg::IpcFloating(v) | MainMsg::Ipc(v)
                        if v["cmd"] == "live"
                            && v["on"] == true
                            && (live_on || state.voice.busy() || ptt_active
                                || !structured_runtime() && interaction.task().is_some_and(|t| !t.phase.is_terminal())) =>
                    {
                        state.live_error = Some("recording_busy".into());
                    }
                    MainMsg::IpcFloating(v) => {
                        if !handle_quick_ipc(&v, &mut interaction, &floating, &main_window, &session_tx, &speaker) {
                            match v.get("cmd").and_then(Value::as_str).unwrap_or("") {
                                // The contract's command table (section 10): JS sends an
                                // intent, Rust re-checks it against the current state.
                                "floating_ready" => {
                                    if let Some(f) = &floating {
                                        f.push(&floating_snapshot(&interaction));
                                    }
                                }
                                "resize_pill" => {
                                    resize_pill_window(&v, &floating, &main_window);
                                }
                                "open_manager" | "open_settings" | "open_history" => {
                                    let cmd = v.get("cmd").and_then(Value::as_str).unwrap_or("");
                                    let tab = v.get("tab").and_then(Value::as_str).unwrap_or("");
                                    state.collaboration.navigation_seq += 1;
                                    state.collaboration.history = v["task_id"].as_str().map(String::from);
                                    state.manager_tab = if cmd == "open_history" || tab == "history" {
                                        "history".into()
                                    } else if tab == "tasks" {
                                        "tasks".into()
                                    } else {
                                        "settings".into()
                                    };
                                    open_manager_surface(
                                        &mut interaction,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                }
                                "dismiss_notice" => {
                                    let reduction = interaction.reduce_at(InteractionEvent::Idle, Instant::now());
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    schedule_tick(&interaction);
                                }
                                "prefill_input" => {
                                    let text = v.get("text").and_then(Value::as_str).unwrap_or("").to_string();
                                    let reduction = interaction
                                        .reduce_at(InteractionEvent::Open(Surface::QuickPanel), Instant::now());
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    schedule_tick(&interaction);
                                    if let Some(f) = &floating {
                                        position_quick_bottom(f, &main_window, None);
                                        f.prefill_input(&text);
                                    }
                                }
                                "submit" => {
                                    let text = v.get("text").and_then(Value::as_str).unwrap_or("").trim().to_string();
                                    if text.is_empty() || text.chars().count() > 4000 {
                                        let notice = Notice::error("That message is empty or too long.", None);
                                        {
                                            let reduction =
                                                interaction.reduce_at(InteractionEvent::Notice(notice), Instant::now());
                                            apply_effects(
                                                &mut interaction,
                                                reduction.effects,
                                                &floating,
                                                &main_window,
                                                &session_tx,
                                                &speaker,
                                            );
                                            schedule_tick(&interaction);
                                        }
                                    } else {
                                        if let Some(sp) = &speaker {
                                            sp.stop();
                                        }
                                        state.entry("user", "Request received");
                                        state.steps.clear();
                                        state.run = None;
                                        state.say.clear();
                                        state.current_task = None;
                                        let _ = session_tx.send(UiCommand::Submit(text));
                                        {
                                            let reduction = interaction.reduce_at(
                                                InteractionEvent::Close(Surface::QuickPanel),
                                                Instant::now(),
                                            );
                                            apply_effects(
                                                &mut interaction,
                                                reduction.effects,
                                                &floating,
                                                &main_window,
                                                &session_tx,
                                                &speaker,
                                            );
                                            schedule_tick(&interaction);
                                        }
                                    }
                                }
                                "live" => {
                                    let on = v.get("on").and_then(Value::as_bool).unwrap_or(false);
                                    if on {
                                        match live_start_gate(&state.settings) {
                                            Ok(provider) => {
                                                if let Some(m) = &mic {
                                                    if !structured_runtime() {
                                                        m.start();
                                                    }
                                                    live_on = true;
                                                    let speak = state.settings.live_speak;
                                                    let _ = session_tx.send(UiCommand::Live {
                                                        on: true,
                                                        provider: Some(provider),
                                                        speak,
                                                    });
                                                }
                                            }
                                            Err(e) => {
                                                live_on = false;
                                                state.live = false;
                                                state.live_error = Some(e.clone());
                                                state.entry("error", e);
                                            }
                                        }
                                    } else {
                                        live_on = false;
                                        if let Some(m) = &mic {
                                            m.stop();
                                        }
                                        let _ = session_tx.send(UiCommand::Live {
                                            on: false,
                                            provider: None,
                                            speak: false,
                                        });
                                    }
                                    {
                                        let reduction =
                                            interaction.reduce_at(InteractionEvent::Live(on), Instant::now());
                                        apply_effects(
                                            &mut interaction,
                                            reduction.effects,
                                            &floating,
                                            &main_window,
                                            &session_tx,
                                            &speaker,
                                        );
                                        schedule_tick(&interaction);
                                    }
                                }
                                "pause" | "resume" | "cancel" | "revise" => {
                                    let verb = v.get("cmd").and_then(Value::as_str).unwrap_or("");
                                    let task_id = v.get("task_id").and_then(Value::as_str).unwrap_or("");
                                    let revision = v.get("revision").and_then(Value::as_u64).unwrap_or(0);
                                    let kind = match verb {
                                        "pause" => Some(ControlKind::Pause),
                                        "resume" => Some(ControlKind::Resume),
                                        "cancel" => Some(ControlKind::Cancel),
                                        "revise" => Some(ControlKind::Revise),
                                        _ => None,
                                    };
                                    if let Some(kind) = kind {
                                        let instruction =
                                            v.get("instruction").and_then(Value::as_str).map(str::to_string);
                                        // Re-check capability, task id and revision before
                                        // anything reaches the worker (T07).
                                        let verdict = if kind == ControlKind::Revise {
                                            interaction::revise_allowed(
                                                &interaction,
                                                task_id,
                                                revision,
                                                instruction.as_deref().unwrap_or(""),
                                            )
                                        } else {
                                            interaction::control_allowed(&interaction, task_id, revision, kind)
                                        };
                                        match verdict {
                                            Ok(effect) => apply_effects(
                                                &mut interaction,
                                                vec![effect],
                                                &floating,
                                                &main_window,
                                                &session_tx,
                                                &speaker,
                                            ),
                                            Err(why) => {
                                                let reduction = interaction.reduce_at(
                                                    InteractionEvent::Notice(Notice::error(why, None)),
                                                    Instant::now(),
                                                );
                                                apply_effects(
                                                    &mut interaction,
                                                    reduction.effects,
                                                    &floating,
                                                    &main_window,
                                                    &session_tx,
                                                    &speaker,
                                                );
                                                schedule_tick(&interaction);
                                            }
                                        }
                                    }
                                }
                                "stop" => {
                                    if let Some(sp) = &speaker {
                                        sp.stop();
                                    }
                                    stop_now(
                                        &session_tx,
                                        &mic,
                                        &mut ptt_active,
                                        &mut live_on,
                                        &state,
                                        &main_webview,
                                        &mut last_json,
                                        ui_ready,
                                    );
                                }
                                "open_confirmation" => {
                                    // Raises the existing confirm card; it never approves.
                                    if state.confirm.is_some() {
                                        position_confirm_window(&confirm_window, &main_window);
                                        confirm_window.set_visible(true);
                                        confirm_window.set_focus();
                                    }
                                }
                                "drag" => {
                                    if let Some(f) = &floating {
                                        if let Err(e) = f.drag() {
                                            eprintln!("{e}");
                                        }
                                        // `drag()` returns when the user let go: save the
                                        // place the shell ended up in (contract section 5.2).
                                        if let Some(rect) = f.outer_rect() {
                                            save_floating_anchor(
                                                &main_window,
                                                &mut state.settings,
                                                rect,
                                                &mut last_anchor,
                                            );
                                        }
                                    }
                                }
                                _ => {}
                            }
                        }
                    }
                    MainMsg::IpcOverlay(v) => match v.get("cmd").and_then(Value::as_str) {
                        Some("ready") => {
                            overlay_ready = true;
                            let _ = overlay_webview.evaluate_script(&format!(
                                "window.__overlay && window.__overlay.setOrigin([{},{}]);",
                                ov.0, ov.1
                            ));
                            if overlay_safe && !overlay_queue.is_empty() {
                                overlay_window.set_visible(true);
                                // tao can restore APPWINDOW on show. Verify before drawing.
                                if overlay::setup_overlay_window(&overlay_window, overlay_exclude).is_err() {
                                    overlay_window.set_visible(false);
                                    overlay_safe = false;
                                    return;
                                }
                                overlay_visible = true;
                                for item in overlay_queue.drain(..) {
                                    let script = format!("window.__overlay && window.__overlay.add({item});");
                                    let _ = overlay_webview.evaluate_script(&script);
                                }
                            }
                        }
                        Some("empty") => {
                            overlay_window.set_visible(false);
                            overlay_visible = false;
                        }
                        _ => {}
                    },
                    MainMsg::Ipc(v) => {
                        if !handle_quick_ipc(&v, &mut interaction, &floating, &main_window, &session_tx, &speaker) {
                            match v.get("cmd").and_then(Value::as_str).unwrap_or("") {
                                "ready" => {
                                    ui_ready = true;
                                }
                                "resize_pill" => {
                                    resize_pill_window(&v, &floating, &main_window);
                                }
                                "open_manager" | "open_settings" | "open_history" => {
                                    let cmd = v.get("cmd").and_then(Value::as_str).unwrap_or("");
                                    let tab = v.get("tab").and_then(Value::as_str).unwrap_or("");
                                    state.collaboration.navigation_seq += 1;
                                    state.collaboration.history = v["task_id"].as_str().map(String::from);
                                    state.manager_tab = if cmd == "open_history" || tab == "history" {
                                        "history".into()
                                    } else if tab == "tasks" {
                                        "tasks".into()
                                    } else {
                                        "settings".into()
                                    };
                                    open_manager_surface(
                                        &mut interaction,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                }
                                "prefill_input" => {
                                    let text = v.get("text").and_then(Value::as_str).unwrap_or("").to_string();
                                    main_window.set_visible(false);
                                    let reduction = interaction
                                        .reduce_at(InteractionEvent::Close(Surface::Manager), Instant::now());
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    let reduction = interaction
                                        .reduce_at(InteractionEvent::Open(Surface::QuickPanel), Instant::now());
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    schedule_tick(&interaction);
                                    if let Some(f) = &floating {
                                        position_quick_bottom(f, &main_window, None);
                                        f.prefill_input(&text);
                                    }
                                }
                                "jserror" => {
                                    state.entry(
                                        "error",
                                        format!(
                                            "UI script error: {}",
                                            v.get("message").and_then(Value::as_str).unwrap_or("")
                                        ),
                                    );
                                }
                                "submit" => {
                                    let text = v.get("text").and_then(Value::as_str).unwrap_or("").trim().to_string();
                                    if let Some(sp) = &speaker {
                                        sp.stop();
                                    }
                                    if !text.is_empty() {
                                        state.entry("user", "Request received");
                                        state.steps.clear();
                                        state.run = None;
                                        state.say.clear();
                                        state.current_task = None;
                                        let _ = session_tx.send(UiCommand::Submit(text));
                                    }
                                }
                                "stop" => {
                                    stop_now(
                                        &session_tx,
                                        &mic,
                                        &mut ptt_active,
                                        &mut live_on,
                                        &state,
                                        &main_webview,
                                        &mut last_json,
                                        ui_ready,
                                    );
                                }
                                // The Manager's desktop card uses the same validated
                                // task-control path as the floating shell (T07): the
                                // shell re-checks capability, task id, revision and phase.
                                "pause" | "resume" | "cancel" | "revise" => {
                                    let verb = v.get("cmd").and_then(Value::as_str).unwrap_or("");
                                    let task_id = v.get("task_id").and_then(Value::as_str).unwrap_or("");
                                    let revision = v.get("revision").and_then(Value::as_u64).unwrap_or(0);
                                    let kind = match verb {
                                        "pause" => Some(ControlKind::Pause),
                                        "resume" => Some(ControlKind::Resume),
                                        "cancel" => Some(ControlKind::Cancel),
                                        "revise" => Some(ControlKind::Revise),
                                        _ => None,
                                    };
                                    if let Some(kind) = kind {
                                        let instruction =
                                            v.get("instruction").and_then(Value::as_str).map(str::to_string);
                                        let verdict = if kind == ControlKind::Revise {
                                            interaction::revise_allowed(
                                                &interaction,
                                                task_id,
                                                revision,
                                                instruction.as_deref().unwrap_or(""),
                                            )
                                        } else {
                                            interaction::control_allowed(&interaction, task_id, revision, kind)
                                        };
                                        match verdict {
                                            Ok(effect) => apply_effects(
                                                &mut interaction,
                                                vec![effect],
                                                &floating,
                                                &main_window,
                                                &session_tx,
                                                &speaker,
                                            ),
                                            Err(why) => {
                                                state.entry("error", why);
                                            }
                                        }
                                    }
                                }
                                "set_mode" => {
                                    let mode = v.get("mode").and_then(Value::as_str).unwrap_or("dry-run");
                                    if let Some(m) = Mode::parse(mode) {
                                        if m == Mode::Drive && !state.settings.drive_consent {
                                            state.entry(
                                        "system",
                                        "Drive mode needs your consent: enable it in the confirmation dialog first.",
                                    );
                                        } else if m == Mode::Background && state.settings.private_app.trim().is_empty()
                                        {
                                            state
                                                .entry("system", "Background mode needs a target app: pick one first.");
                                        } else {
                                            state.settings.mode = m.as_str().into();
                                        }
                                        let _ = state.settings.save();
                                        send_configure(
                                            &session_tx,
                                            &state.settings,
                                            brain.as_ref().and_then(|b| b.lock().ok()),
                                        );
                                    }
                                }
                                "set_private" => {
                                    let app = v.get("app").and_then(Value::as_str).unwrap_or("").trim().to_string();
                                    state.settings.private_app = app.clone();
                                    if app.is_empty() && state.settings.mode == "background" {
                                        state.settings.mode = "dry-run".into();
                                    }
                                    let _ = state.settings.save();
                                    send_configure(
                                        &session_tx,
                                        &state.settings,
                                        brain.as_ref().and_then(|b| b.lock().ok()),
                                    );
                                    state.entry(
                                        "system",
                                        if app.is_empty() {
                                            "Sharing: full screen".into()
                                        } else {
                                            format!("Sharing only the windows of {app}")
                                        },
                                    );
                                }
                                "list_apps" => {
                                    state.apps_loaded = false;
                                    let _ = session_tx.send(UiCommand::ListApps);
                                }
                                "set_drive_consent" => {
                                    let on = v.get("value").and_then(Value::as_bool).unwrap_or(false);
                                    state.settings.drive_consent = on;
                                    if !on && state.settings.mode == "drive" {
                                        state.settings.mode = "dry-run".into();
                                    }
                                    let _ = state.settings.save();
                                    send_configure(
                                        &session_tx,
                                        &state.settings,
                                        brain.as_ref().and_then(|b| b.lock().ok()),
                                    );
                                }
                                "live" => {
                                    let on = v.get("on").and_then(Value::as_bool).unwrap_or(false);
                                    if on {
                                        if let Some(sp) = &speaker {
                                            sp.stop();
                                        }
                                        match live_start_gate(&state.settings) {
                                            Ok(provider) => {
                                                if let Some(m) = &mic {
                                                    if !structured_runtime() {
                                                        m.start();
                                                    }
                                                    live_on = true;
                                                    let speak = state.settings.live_speak;
                                                    let _ = session_tx.send(UiCommand::Live {
                                                        on: true,
                                                        provider: Some(provider),
                                                        speak,
                                                    });
                                                } else {
                                                    state.entry(
                                                        "error",
                                                        "No microphone found: connect one and restart Aivela.",
                                                    );
                                                }
                                            }
                                            Err(e) => {
                                                live_on = false;
                                                state.live = false;
                                                state.live_error = Some(e.clone());
                                                state.entry("error", e);
                                            }
                                        }
                                    } else {
                                        live_on = false;
                                        if let Some(m) = &mic {
                                            m.stop();
                                        }
                                        let _ = session_tx.send(UiCommand::Live {
                                            on: false,
                                            provider: None,
                                            speak: false,
                                        });
                                    }
                                }
                                // Only MainMsg::IpcConfirm may answer a trusted prompt.
                                "open_confirmation" if state.confirm.is_some() => {
                                    position_confirm_window(&confirm_window, &main_window);
                                    confirm_window.set_visible(true);
                                    confirm_window.set_focus();
                                }
                                "consent_accept" => {
                                    let recipients = state.consent.take().unwrap_or_default();
                                    let _ = session_tx.send(UiCommand::ConsentAccept { recipients });
                                }
                                "consent_decline" => {
                                    state.consent = None;
                                    let _ = session_tx.send(UiCommand::ConsentDecline);
                                }
                                "settings" | "save_settings" => match apply_settings(&mut state.settings, &v) {
                                    Ok(brain_changed) => {
                                        show_feedback = state.settings.show_screen_feedback;
                                        feedback_mode = state.settings.feedback_mode.clone();
                                        set_current_ui_style(&state.settings.ui_style);
                                        let prefs = presentation_settings::PresentationSettings::from_json(
                                            &settings_for_ui(&state.settings),
                                        );
                                        if let Some(f) = &floating {
                                            f.apply_material(&prefs);
                                        }
                                        let reduction = interaction.set_settings(prefs);
                                        apply_effects(
                                            &mut interaction,
                                            reduction.effects,
                                            &floating,
                                            &main_window,
                                            &session_tx,
                                            &speaker,
                                        );
                                        if let Err(e) = set_launch_at_login(state.settings.launch_at_login) {
                                            state.entry("error", e);
                                        }
                                        main_window.set_always_on_top(state.settings.always_on_top);
                                        let _ = state.settings.save();
                                        if let Ok(hk) = Hotkey::parse(&state.settings.hotkey) {
                                            state.hotkey_label = hk.label();
                                        }
                                        hotkey_monitor.take();
                                        match start_hotkey(&state.settings.hotkey, proxy.clone()) {
                                            Ok(m) => hotkey_monitor = Some(m),
                                            Err(e) => {
                                                hotkey_monitor = None;
                                                state.entry("error", e);
                                            }
                                        }
                                        if brain_changed {
                                            brain.take();
                                            state.brain_state = "starting".into();
                                            state.brain_error = None;
                                            state.brain_notes.clear();
                                            state.session_detail = "Starting the brain…".into();
                                            start_brain_async(state.settings.clone(), proxy.clone());
                                        } else {
                                            send_configure(
                                                &session_tx,
                                                &state.settings,
                                                brain.as_ref().and_then(|b| b.lock().ok()),
                                            );
                                        }
                                        state.entry("system", "Settings saved.");
                                        if v.get("finish_onboarding").and_then(Value::as_bool) == Some(true) {
                                            main_window.set_visible(false);
                                            let reduction = interaction
                                                .reduce_at(InteractionEvent::Close(Surface::Manager), Instant::now());
                                            apply_effects(
                                                &mut interaction,
                                                reduction.effects,
                                                &floating,
                                                &main_window,
                                                &session_tx,
                                                &speaker,
                                            );
                                            schedule_tick(&interaction);
                                        }
                                    }
                                    Err(e) => state.entry("error", e),
                                },
                                "clear_key" => {
                                    let env = v.get("env").and_then(Value::as_str).unwrap_or("");
                                    if KEY_ACCOUNTS.contains(&env) {
                                        let _ = delete_key(env);
                                        state.entry("system", format!("Removed the saved {env}."));
                                        brain.take();
                                        state.brain_state = "starting".into();
                                        state.brain_error = None;
                                        state.session_detail = "Starting the brain…".into();
                                        start_brain_async(state.settings.clone(), proxy.clone());
                                    }
                                }
                                "drag" => {
                                    let _ = main_window.drag_window();
                                }
                                "minimize" | "hide" => {
                                    // v2: "minimise" means hide the settings window and
                                    // return to the floating pill; it never exits.
                                    main_window.set_visible(false);
                                    let reduction = interaction
                                        .reduce_at(InteractionEvent::Close(Surface::Manager), Instant::now());
                                    apply_effects(
                                        &mut interaction,
                                        reduction.effects,
                                        &floating,
                                        &main_window,
                                        &session_tx,
                                        &speaker,
                                    );
                                    schedule_tick(&interaction);
                                }
                                "quit" => {
                                    if let Some(sp) = &speaker {
                                        sp.stop();
                                    }
                                    quit_now(
                                        &session_tx,
                                        &mic,
                                        &mut brain,
                                        &mut control,
                                        &mut tray_icon,
                                        &mut hotkey_monitor,
                                    );
                                }
                                _ => {}
                            }
                        }
                    }
                }
                if !ptt_active && !live_on && state.voice.raw["testing"] != true {
                    state.mic_level = 0.;
                }
                refresh_float_rich(&state);
                push_main(&main_webview, &state, &mut last_json, ui_ready);
                if let Some(f) = &floating {
                    f.push(&floating_snapshot(&interaction));
                }
            }
            _ => {}
        }
    });
}

fn send_configure(tx: &Sender<UiCommand>, settings: &Settings, brain: Option<std::sync::MutexGuard<'_, BrainHandle>>) {
    if let Some(b) = brain {
        let cfg = configure_for(settings, &b);
        let _ = tx.send(UiCommand::Configure(cfg));
    }
}

fn start_hotkey(spec: &str, proxy: EventLoopProxy<MainMsg>) -> Result<HotkeyMonitor, String> {
    let hotkey =
        Hotkey::parse(spec).map_err(|e| format!("invalid talk shortcut {spec:?}: {e}. Pick another in Settings."))?;
    HotkeyMonitor::start(hotkey, move |ev| {
        let _ = proxy.send_event(MainMsg::Hotkey(ev));
    })
    .map_err(|e| {
        format!(
            "cannot use talk shortcut {}: {e}. Pick another in Settings.",
            hotkey.label()
        )
    })
}

#[allow(clippy::too_many_arguments)]
fn stop_now(
    session_tx: &Sender<UiCommand>,
    mic: &Option<Mic>,
    ptt_active: &mut bool,
    live_on: &mut bool,
    state: &UiState,
    webview: &WebView,
    last_json: &mut String,
    ready: bool,
) {
    *ptt_active = false;
    *live_on = false;
    if let Some(m) = mic {
        m.stop();
    }
    let _ = session_tx.send(UiCommand::Stop);
    push_main(webview, state, last_json, ready);
}

fn quit_now(
    session_tx: &Sender<UiCommand>,
    mic: &Option<Mic>,
    brain: &mut Option<std::sync::Arc<std::sync::Mutex<BrainHandle>>>,
    control: &mut Option<control_bridge::Bridge>,
    tray_icon: &mut Option<Tray>,
    hotkey_monitor: &mut Option<HotkeyMonitor>,
) -> ! {
    if let Some(m) = mic {
        m.stop();
    }
    // The poll thread reads only; stopping it before the worker keeps a late
    // answer from arriving after shutdown.
    if let Some(b) = control {
        b.stop();
    }
    if let Some(sched) = TICK_SCHEDULER.get() {
        sched.cancel();
    }
    let _ = session_tx.send(UiCommand::StopSpeaking);
    let _ = session_tx.send(UiCommand::Stop);
    let _ = session_tx.send(UiCommand::Shutdown);
    // Dropping these stops the brain child, removes the tray icon and unhooks
    // the shortcut; the session worker releases any held keys on shutdown.
    brain.take();
    tray_icon.take();
    hotkey_monitor.take();
    std::thread::sleep(Duration::from_millis(180));
    std::process::exit(0);
}

/// Apply the settings dialog's fields. Returns whether the brain needs a
/// restart (provider, model, voice settings or a newly stored key changed).
/// Pure geometry for full-screen detection: the window covers the whole
/// monitor (not just the work area), allowing a couple of pixels of border
/// tolerance. Unit-tested without a desktop.
fn covers_monitor(window: (i32, i32, i32, i32), monitor: (i32, i32, i32, i32)) -> bool {
    let (wl, wt, wr, wb) = window;
    let (ml, mt, mr, mb) = monitor;
    if wr <= wl || wb <= wt || mr <= ml || mb <= mt {
        return false;
    }
    wl <= ml + 2 && wt <= mt + 2 && wr >= mr - 2 && wb >= mb - 2
}

/// SHQueryUserNotificationState values that mean "do not interrupt": locked /
/// not present, full-screen busy, D3D exclusive fullscreen, presentation mode
/// or Windows Focus Assist / quiet hours. Pure for unit tests.
fn notification_state_quiets(state: i32) -> bool {
    matches!(state, 1 | 2 | 3 | 4 | 6)
}

#[cfg(windows)]
fn focus_or_presentation_quiet() -> bool {
    use windows::Win32::UI::Shell::SHQueryUserNotificationState;
    // SAFETY: no arguments; the Shell API reports the current session state.
    unsafe {
        SHQueryUserNotificationState()
            .map(|s| notification_state_quiets(s.0))
            .unwrap_or(false)
    }
}

#[cfg(not(windows))]
fn focus_or_presentation_quiet() -> bool {
    false
}

/// Whether the foreground window belongs to another process and covers its
/// monitor completely. Shell/desktop windows never count. Best-effort: if
/// Win32 fails, return false (the user can also disable auto-quiet).
#[cfg(windows)]
fn foreground_fullscreen_other() -> bool {
    use windows::Win32::Foundation::{HWND, RECT};
    use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromWindow};
    use windows::Win32::UI::WindowsAndMessaging::{
        GetClassNameW, GetForegroundWindow, GetWindowRect, GetWindowThreadProcessId, IsIconic, IsWindowVisible,
    };
    // SAFETY: all handles are fetched and queried on this UI thread; every
    // out-parameter is initialized and checked.
    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.0.is_null() {
            return false;
        }
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        if pid == 0 || pid == std::process::id() {
            return false;
        }
        if !IsWindowVisible(hwnd).as_bool() || IsIconic(hwnd).as_bool() {
            return false;
        }
        let mut class_buf = [0u16; 64];
        let n = GetClassNameW(hwnd, &mut class_buf);
        let class = String::from_utf16_lossy(&class_buf[..n.max(0) as usize]);
        if matches!(
            class.as_str(),
            "Progman" | "WorkerW" | "Shell_TrayWnd" | "Shell_SecondaryTrayWnd"
        ) {
            return false;
        }
        let mut wr = RECT::default();
        if GetWindowRect(hwnd, &mut wr).is_err() {
            return false;
        }
        let mon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        if mon.0.is_null() {
            return false;
        }
        let mut info = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if !GetMonitorInfoW(mon, &mut info).as_bool() {
            return false;
        }
        covers_monitor(
            (wr.left, wr.top, wr.right, wr.bottom),
            (
                info.rcMonitor.left,
                info.rcMonitor.top,
                info.rcMonitor.right,
                info.rcMonitor.bottom,
            ),
        )
    }
}

#[cfg(not(windows))]
fn foreground_fullscreen_other() -> bool {
    false
}

fn apply_settings(settings: &mut Settings, v: &Value) -> Result<bool, String> {
    // Validate the V3 browser allowlist before mutating anything, so a
    // rejected save never leaves in-memory settings half-updated.
    let parsed_domains = match v.get("browser_authorized_domains").and_then(Value::as_str) {
        Some(domains) => Some(settings::normalize_browser_domains(domains)?),
        None => None,
    };
    // Validate the UI style before mutating anything too: an unknown style
    // rejects the whole save instead of partially applying other fields.
    let parsed_ui_style = match v.get("ui_style").and_then(Value::as_str) {
        Some(raw) => Some(parse_ui_style(raw)?),
        None => None,
    };
    let before = (
        settings.provider.clone(),
        settings.model.clone(),
        settings.stt.clone(),
        settings.stt_language.clone(),
        settings.backend_id(),
        settings.opencode_bin.clone(),
        settings.desktop_state,
        settings.task_control,
        settings.visual_fallback,
        settings.browser_authorized_domains.clone(),
        settings.parallel_scheduling,
        settings.omniparser_v3,
    );
    let mut key_changed = false;

    if let Some(provider) = v.get("provider").and_then(Value::as_str) {
        let Some(def) = PROVIDERS.iter().find(|p| p.id == provider) else {
            return Err(format!("unknown provider {provider:?}"));
        };
        if settings.provider != def.id {
            settings.provider = def.id.to_string();
            if v.get("model").and_then(Value::as_str).is_none() {
                settings.model = def.default_model.to_string();
            }
        }
    }
    if let Some(model) = v.get("model").and_then(Value::as_str) {
        let m = model.trim();
        settings.model = if m.is_empty() {
            settings.provider_def().default_model.to_string()
        } else {
            m.to_string()
        };
    }
    if let Some(stt) = v.get("stt").and_then(Value::as_str) {
        settings.stt = match stt.trim() {
            "" | "off" => "off".into(),
            "deepseek" => "deepseek:asr".into(),
            "openai" => "openai:gpt-4o-mini-transcribe".into(),
            "deepgram" => "deepgram:nova-3".into(),
            "sherpa" => "sherpa".into(),
            "fake" => "fake:hello from the microphone".into(),
            other => other.to_string(),
        };
    }
    if let Some(lang) = v.get("stt_language").and_then(Value::as_str) {
        settings.stt_language = lang.trim().to_ascii_lowercase();
    }
    if let Some(key) = v.get("api_key").and_then(Value::as_str) {
        let key = key.trim();
        if !key.is_empty()
            && let Some(env) = settings.provider_def().key_env
        {
            store_key(env, key)?;
            key_changed = true;
        }
    }
    if let Some(key) = v.get("openai_key").and_then(Value::as_str) {
        let key = key.trim();
        if !key.is_empty() {
            store_key("OPENAI_API_KEY", key)?;
            key_changed = true;
        }
    }
    if let Some(key) = v.get("deepgram_key").and_then(Value::as_str) {
        let key = key.trim();
        if !key.is_empty() {
            store_key("DEEPGRAM_API_KEY", key)?;
            key_changed = true;
        }
    }
    if let Some(b) = v.get("always_on_top").and_then(Value::as_bool) {
        settings.always_on_top = b;
    }
    if let Some(b) = v.get("launch_at_login").and_then(Value::as_bool) {
        settings.launch_at_login = b;
    }
    if let Some(b) = v.get("draw").and_then(Value::as_bool) {
        settings.draw = b;
    }
    if let Some(b) = v.get("voice_replies").and_then(Value::as_bool) {
        settings.voice_replies = b;
    }
    if let Some(b) = v.get("live_speak").and_then(Value::as_bool) {
        settings.live_speak = b;
    }
    if let Some(provider) = v.get("live_provider").and_then(Value::as_str) {
        settings.live_provider = normalize_live_provider(provider)?.to_string();
    }
    if let Some(key) = v.get("gemini_key").and_then(Value::as_str) {
        let key = key.trim();
        if !key.is_empty() {
            store_key("GEMINI_API_KEY", key)?;
            key_changed = true;
        }
    }
    if let Some(key) = v.get("dashscope_key").and_then(Value::as_str) {
        let key = key.trim();
        if !key.is_empty() {
            store_key("DASHSCOPE_API_KEY", key)?;
            key_changed = true;
        }
    }
    if let Some(b) = v.get("drive_consent").and_then(Value::as_bool) {
        settings.drive_consent = b;
        if !b && settings.mode == "drive" {
            settings.mode = "dry-run".into();
        }
    }
    if let Some(hk) = v.get("hotkey").and_then(Value::as_str) {
        let spec = hk.trim().to_ascii_lowercase();
        Hotkey::parse(&spec)?;
        settings.hotkey = spec;
    }
    if let Some(theme) = v.get("theme").and_then(Value::as_str) {
        let value = theme.trim().to_ascii_lowercase();
        if !matches!(value.as_str(), "system" | "light" | "dark") {
            return Err(format!("unknown theme {theme:?}: expected system, light or dark"));
        }
        // Theme is a UI preference only: it must not restart the brain.
        settings.theme = value;
    }
    if let Some(lang) = v.get("language").and_then(Value::as_str) {
        let Some(value) = normalize_language(lang) else {
            return Err(format!("unknown language {lang:?}: expected system, en or zh-CN"));
        };
        // Language is a UI preference only: it must not restart the brain.
        settings.language = value.to_string();
    }
    // R1 planner and feature switches: stored here, validated before they can
    // reach the brain (an OpenCode path that does not exist is an error).
    if let Some(backend) = v.get("backend").and_then(Value::as_str) {
        settings.backend = backend.trim().to_ascii_lowercase();
    }
    if let Some(bin) = v.get("opencode_bin").and_then(Value::as_str) {
        settings.opencode_bin = bin.trim().to_string();
    }
    if let Some(b) = v.get("desktop_state").and_then(Value::as_bool) {
        settings.desktop_state = b;
    }
    if let Some(b) = v.get("task_control").and_then(Value::as_bool) {
        settings.task_control = b;
    }
    // V3 controls: explicit visual opt-in, browser domain allowlist and the
    // experimental gateway scheduling switch. All reach the brain via env.
    if let Some(b) = v.get("visual_fallback").and_then(Value::as_bool) {
        settings.visual_fallback = b;
    }
    if let Some(domains) = parsed_domains {
        settings.browser_authorized_domains = domains;
    }
    if let Some(b) = v.get("parallel_scheduling").and_then(Value::as_bool) {
        settings.parallel_scheduling = b;
    }
    if let Some(b) = v.get("omniparser_v3").and_then(Value::as_bool) {
        settings.omniparser_v3 = b;
    }
    // V3-UI: interface style is a UI preference only, so it never restarts the
    // brain; an unknown value was rejected above before any mutation.
    if let Some(style) = parsed_ui_style {
        settings.ui_style = style.to_string();
    }
    if let Some(app) = v.get("private_app").and_then(Value::as_str) {
        settings.private_app = app.trim().to_string();
    }
    if let Some(mode) = v.get("mode").and_then(Value::as_str) {
        if let Some(m) = Mode::parse(mode.trim()) {
            let allowed = match m {
                Mode::Drive => settings.drive_consent,
                Mode::Background => !settings.private_app.trim().is_empty(),
                _ => true,
            };
            if allowed {
                settings.mode = m.as_str().into();
            } else if settings.mode == "drive" || settings.mode == "background" {
                settings.mode = "dry-run".into();
            }
        }
    }
    if let Some(b) = v.get("show_screen_feedback").and_then(Value::as_bool) {
        settings.show_screen_feedback = b;
    }
    if let Some(b) = v.get("auto_hide_result").and_then(Value::as_bool) {
        settings.auto_hide_result = b;
    }
    if let Some(b) = v.get("start_in_background").and_then(Value::as_bool) {
        settings.start_in_background = b;
    }
    if let Some(b) = v.get("reduced_motion").and_then(Value::as_bool) {
        settings.reduced_motion = b;
    }
    if let Some(material) = v.get("material").and_then(Value::as_str) {
        let Some(normalized) = glass::GlassMaterial::parse(material) else {
            return Err(format!(
                "unknown material {material:?}: expected auto, acrylic, mica, tint or solid"
            ));
        };
        settings.material = normalized.as_str().into();
    }
    if let Some(mode) = v.get("feedback_mode").and_then(Value::as_str) {
        let Some(normalized) = glass::FeedbackMode::parse(mode) else {
            return Err(format!(
                "unknown feedback_mode {mode:?}: expected quiet, collaborative or guided"
            ));
        };
        settings.feedback_mode = normalized.as_str().into();
    }
    if let Some(b) = v.get("auto_quiet_fullscreen").and_then(Value::as_bool) {
        settings.auto_quiet_fullscreen = b;
    }
    if let Some(style) = v.get("idle_visibility").and_then(Value::as_str) {
        settings.idle_visibility = normalize_entry_style(style).to_string();
    }
    settings.fill_discovered_opencode();
    settings.validate()?;
    if settings.provider_def().scripted && !matches!(settings.mode.as_str(), "dry-run" | "guide") {
        settings.mode = "dry-run".into();
    }
    if v.get("finish_onboarding").and_then(Value::as_bool) == Some(true) {
        settings.onboarded = true;
    }
    if v.get("reset_onboarding").and_then(Value::as_bool) == Some(true) {
        settings.onboarded = false;
    }
    let after = (
        settings.provider.clone(),
        settings.model.clone(),
        settings.stt.clone(),
        settings.stt_language.clone(),
        settings.backend_id(),
        settings.opencode_bin.clone(),
        settings.desktop_state,
        settings.task_control,
        settings.visual_fallback,
        settings.browser_authorized_domains.clone(),
        settings.parallel_scheduling,
        settings.omniparser_v3,
    );
    Ok(key_changed || before != after)
}

#[cfg(test)]
mod tests {

    #[test]
    fn next_center_document_is_self_contained() {
        assert!(NEXT_CENTER_HTML.contains("<div id=\"root\"></div>"));
        assert!(NEXT_CENTER_HTML.contains("center-app"));
        assert!(!NEXT_CENTER_HTML.contains("<script src="));
        assert!(!NEXT_CENTER_HTML.contains("<link rel=\"stylesheet\""));
    }
    use super::*;

    #[test]
    fn apply_settings_detects_backend_and_feature_changes() {
        let mut s = Settings::default();
        // Production default is OpenCode: switching to native restarts the brain.
        assert!(apply_settings(&mut s, &json!({"backend": "native"})).unwrap());
        assert_eq!(s.backend_id(), "native");
        // No change: no brain restart.
        assert!(!apply_settings(&mut s, &json!({"backend": "native"})).unwrap());
        // A broken OpenCode path is refused, so it can never silently run
        // with a missing executable.
        s.backend = "opencode".into();
        s.opencode_bin = "C:\\nope\\oc.exe".into();
        let err = apply_settings(&mut s, &json!({"backend": "opencode"})).unwrap_err();
        assert!(err.contains("OpenCode executable not found"), "{err}");
        // Back to a valid native setup for the toggle checks.
        s.backend = "native".into();
        s.opencode_bin.clear();
        // The toggles are stored and reported as changes (restarting the brain).
        assert!(apply_settings(&mut s, &json!({"desktop_state": false})).unwrap());
        assert!(!s.desktop_state);
        assert!(apply_settings(&mut s, &json!({"desktop_state": true})).unwrap());
        assert!(s.desktop_state);
        assert!(apply_settings(&mut s, &json!({"task_control": false})).unwrap());
        assert!(!s.task_control);
        assert!(apply_settings(&mut s, &json!({"task_control": true})).unwrap());
        assert!(s.task_control);
        // V3 controls are validated, stored and restart the brain when changed.
        assert!(apply_settings(&mut s, &json!({"visual_fallback": true})).unwrap());
        assert!(s.visual_fallback);
        assert!(!apply_settings(&mut s, &json!({"visual_fallback": true})).unwrap());
        assert!(apply_settings(&mut s, &json!({"parallel_scheduling": true})).unwrap());
        assert!(s.parallel_scheduling);
        assert!(
            apply_settings(
                &mut s,
                &json!({"browser_authorized_domains": "Example.com, docs.example.org"})
            )
            .unwrap()
        );
        assert_eq!(s.browser_authorized_domains, "example.com,docs.example.org");
        assert!(
            !apply_settings(
                &mut s,
                &json!({"browser_authorized_domains": "example.com, docs.example.org"})
            )
            .unwrap()
        );
        let err = apply_settings(&mut s, &json!({"browser_authorized_domains": "*.example.com"})).unwrap_err();
        assert!(err.contains("invalid browser domain"), "{err}");
        assert_eq!(s.browser_authorized_domains, "example.com,docs.example.org");
        // A rejected save is atomic: no other field from the same payload lands.
        let err = apply_settings(
            &mut s,
            &json!({"visual_fallback": false, "parallel_scheduling": false,
                    "browser_authorized_domains": "bad domain"}),
        )
        .unwrap_err();
        assert!(err.contains("invalid browser domain"), "{err}");
        assert!(s.visual_fallback && s.parallel_scheduling);
        assert_eq!(s.browser_authorized_domains, "example.com,docs.example.org");
    }

    #[test]
    fn apply_settings_persists_theme_without_brain_restart() {
        let mut s = Settings::default();
        s.backend = "native".into();
        assert!(s.theme == "system");
        assert!(!apply_settings(&mut s, &json!({"theme": "dark"})).unwrap());
        assert_eq!(s.theme, "dark");
        assert!(!apply_settings(&mut s, &json!({"theme": "light"})).unwrap());
        assert_eq!(s.theme, "light");
        assert!(!apply_settings(&mut s, &json!({"theme": "system"})).unwrap());
        let err = apply_settings(&mut s, &json!({"theme": "neon"})).unwrap_err();
        assert!(err.contains("unknown theme"), "{err}");
        assert_eq!(s.theme, "system");
    }

    #[test]
    fn apply_settings_persists_language_without_brain_restart() {
        let mut s = Settings::default();
        s.backend = "native".into();
        assert_eq!(s.language, "system");
        assert!(!apply_settings(&mut s, &json!({"language": "zh-CN"})).unwrap());
        assert_eq!(s.language, "zh-CN");
        assert!(!apply_settings(&mut s, &json!({"language": "EN-us"})).unwrap());
        assert_eq!(s.language, "en");
        assert!(!apply_settings(&mut s, &json!({"language": "system"})).unwrap());
        assert_eq!(s.language, "system");
        let err = apply_settings(&mut s, &json!({"language": "tlh"})).unwrap_err();
        assert!(err.contains("unknown language"), "{err}");
        assert_eq!(s.language, "system");
    }

    #[test]
    fn apply_settings_validates_live_provider() {
        let mut s = Settings::default();
        s.backend = "native".into();
        assert_eq!(s.live_provider, "off");
        assert!(!apply_settings(&mut s, &json!({"live_provider": "openai-realtime:gpt-realtime-2.1"})).unwrap());
        assert_eq!(s.live_provider, "openai-realtime:gpt-realtime-2.1");
        assert!(!apply_settings(&mut s, &json!({"live_provider": "off"})).unwrap());
        assert_eq!(s.live_provider, "off");
        let err = apply_settings(&mut s, &json!({"live_provider": "evil:x"})).unwrap_err();
        assert!(err.contains("unknown live provider"), "{err}");
        assert_eq!(s.live_provider, "off");
    }

    #[test]
    fn fullscreen_geometry_and_auto_quiet_setting() {
        assert!(covers_monitor((0, 0, 1920, 1080), (0, 0, 1920, 1080)));
        assert!(covers_monitor((-1, 0, 1920, 1080), (0, 0, 1920, 1080)));
        assert!(!covers_monitor((0, 0, 1920, 1040), (0, 0, 1920, 1080)));
        assert!(!covers_monitor((0, 0, 1280, 720), (0, 0, 1920, 1080)));
        assert!(notification_state_quiets(1)); // QUNS_NOT_PRESENT / locked
        assert!(notification_state_quiets(2)); // QUNS_BUSY
        assert!(notification_state_quiets(3)); // QUNS_RUNNING_D3D_FULL_SCREEN
        assert!(notification_state_quiets(4)); // QUNS_PRESENTATION_MODE
        assert!(notification_state_quiets(6)); // QUNS_QUIET_TIME (Focus Assist)
        assert!(!notification_state_quiets(5)); // QUNS_ACCEPTS_NOTIFICATIONS
        assert!(!notification_state_quiets(7)); // QUNS_APP
        let mut s = Settings::default();
        s.backend = "native".into();
        assert!(s.auto_quiet_fullscreen);
        assert!(!apply_settings(&mut s, &json!({"auto_quiet_fullscreen": false})).unwrap());
        assert!(!s.auto_quiet_fullscreen);
        assert_eq!(settings_for_ui(&s)["auto_quiet_fullscreen"], false);
    }

    #[test]
    fn apply_settings_persists_material_and_feedback_mode() {
        let mut s = Settings::default();
        s.backend = "native".into();
        assert!(!apply_settings(&mut s, &json!({"material": "acrylic", "feedback_mode": "quiet"})).unwrap());
        assert_eq!(s.material, "acrylic");
        assert_eq!(s.feedback_mode, "quiet");
        let ui = settings_for_ui(&s);
        assert_eq!(ui["material"], "acrylic");
        assert_eq!(ui["feedback_mode"], "quiet");
        assert!(
            apply_settings(&mut s, &json!({"material": "neon"}))
                .unwrap_err()
                .contains("unknown material")
        );
        assert!(
            apply_settings(&mut s, &json!({"feedback_mode": "loud"}))
                .unwrap_err()
                .contains("unknown feedback_mode")
        );
        // Unknown stored values still render normalized in the UI snapshot.
        let mut old = Settings::default();
        old.material = "weird".into();
        old.feedback_mode = "weird".into();
        let ui = settings_for_ui(&old);
        assert_eq!(ui["material"], "auto");
        assert_eq!(ui["feedback_mode"], "collaborative");
    }

    #[test]
    fn apply_settings_validates_ui_style_atomically_and_persists_omniparser() {
        let mut s = Settings::default();
        s.backend = "native".into();
        assert_eq!(s.ui_style, "google-material");
        assert!(!s.omniparser_v3);
        // A valid UI style change is stored without restarting the brain.
        assert!(!apply_settings(&mut s, &json!({"ui_style": " Apple-Glass "})).unwrap());
        assert_eq!(s.ui_style, "apple-glass");
        assert_eq!(settings_for_ui(&s)["ui_style"], "apple-glass");
        assert!(!apply_settings(&mut s, &json!({"ui_style": "google-material"})).unwrap());
        assert_eq!(s.ui_style, "google-material");
        assert_eq!(settings_for_ui(&s)["ui_style"], "google-material");
        assert!(!apply_settings(&mut s, &json!({"ui_style": " Apple-Glass "})).unwrap());
        assert_eq!(s.ui_style, "apple-glass");
        // An unknown style rejects the whole save atomically.
        let err = apply_settings(
            &mut s,
            &json!({"ui_style": "neon", "theme": "dark", "omniparser_v3": true}),
        )
        .unwrap_err();
        assert!(err.contains("unknown ui_style"), "{err}");
        assert_eq!(s.ui_style, "apple-glass");
        assert_eq!(s.theme, "system");
        assert!(!s.omniparser_v3);
        // OmniParser v3 reaches the brain via env, so changing it restarts it.
        assert!(apply_settings(&mut s, &json!({"omniparser_v3": true})).unwrap());
        assert!(s.omniparser_v3);
        assert_eq!(settings_for_ui(&s)["omniparser_v3"], true);
        assert!(!apply_settings(&mut s, &json!({"omniparser_v3": true})).unwrap());
        assert!(apply_settings(&mut s, &json!({"omniparser_v3": false})).unwrap());
        assert!(!s.omniparser_v3);
    }

    #[test]
    fn apply_settings_maps_local_streaming_stt() {
        let mut s = Settings::default();
        s.backend = "native".into();
        let before = s.stt.clone();
        // New speech backend: stored as the local "sherpa" spec and restarts the brain.
        assert!(apply_settings(&mut s, &json!({"stt": "sherpa"})).unwrap());
        assert_eq!(s.stt, "sherpa");
        assert_ne!(before, s.stt);
        assert_eq!(settings_for_ui(&s)["stt"], "sherpa");
        // Unchanged save does not restart anything.
        assert!(!apply_settings(&mut s, &json!({"stt": "sherpa"})).unwrap());
        assert!(apply_settings(&mut s, &json!({"stt": "deepseek"})).unwrap());
        assert_eq!(s.stt, "deepseek:asr");
    }

    #[test]
    fn record_transcript_coalesces_partials_and_supersedes_on_final() {
        let mut list = Vec::new();
        record_transcript(&mut list, "user", "open".into(), false);
        record_transcript(&mut list, "user", "open note".into(), false);
        assert_eq!(list.len(), 1);
        assert_eq!(list[0].text, "open note");
        record_transcript(&mut list, "user", "open notepad".into(), true);
        assert_eq!(list.len(), 1);
        assert!(list[0].is_final);
        assert_eq!(list[0].text, "open notepad");
        // A new utterance partial after the final appends; other speakers do
        // not replace it; a final supersedes only its own speaker's partial.
        record_transcript(&mut list, "user", "type hi".into(), false);
        record_transcript(&mut list, "agent", "ok".into(), false);
        record_transcript(&mut list, "user", "type hello".into(), false);
        assert_eq!(
            list.iter()
                .map(|t| (t.role.as_str(), t.text.as_str(), t.is_final))
                .collect::<Vec<_>>(),
            vec![
                ("user", "open notepad", true),
                ("agent", "ok", false),
                ("user", "type hello", false),
            ]
        );
        record_transcript(&mut list, "user", "type hello".into(), true);
        assert_eq!(list.iter().filter(|t| t.role == "user").count(), 2);
        assert_eq!(list.last().unwrap().text, "type hello");
        assert!(list.last().unwrap().is_final);
        record_transcript(&mut list, "agent", "ok done".into(), true);
        assert_eq!(list.len(), 3);
        assert!(!list.iter().any(|t| t.role == "agent" && !t.is_final));
        // Bounded at 40 entries.
        let mut many = Vec::new();
        for i in 0..60 {
            record_transcript(&mut many, "user", format!("line {i}"), true);
        }
        assert_eq!(many.len(), 40);
        assert_eq!(many.first().unwrap().text, "line 20");
    }
}
