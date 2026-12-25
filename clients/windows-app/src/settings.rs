//! App settings, the provider catalog and API keys.
//!
//! Non-secret settings live in `%APPDATA%\Aivela\settings.json` (Aivela's own
//! folder, separate from Freefall's); API keys live in the Windows Credential
//! Manager under Aivela's own target prefix (never in a file) and are handed
//! only to the brain child process this app starts, as environment variables.
//!
//! Production defaults: OpenCode 1.19.6 planner, DeepSeek `deepseek-flash`
//! text/vision, DeepSeek ASR, structured desktop state and task control on.
//! `backend`, `opencode_bin`, `desktop_state` and `task_control` are read here
//! and passed to the brain through its existing environment channel; the brain
//! alone decides whether an external OpenCode child is started. When
//! `opencode_bin` is empty, [`discover_opencode`] checks environment overrides,
//! next to the executable, PATH and common install folders before startup.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

pub struct ProviderDef {
    /// Stable id stored in settings.json.
    pub id: &'static str,
    /// Shown in the UI.
    pub name: &'static str,
    /// Brain spec prefix (`vendor:model`).
    pub vendor: &'static str,
    /// Environment variable the brain reads the key from, if the provider needs one.
    pub key_env: Option<&'static str>,
    pub default_model: &'static str,
    pub key_hint: &'static str,
    /// A scripted, offline model: dry-run / guide only.
    pub scripted: bool,
}

/// Mirrors the macOS app's provider list (`app/Sources/FreefallCore/BrainLaunch.swift`).
pub const PROVIDERS: &[ProviderDef] = &[
    ProviderDef {
        id: "openrouter",
        name: "OpenRouter",
        vendor: "openrouter",
        key_env: Some("OPENROUTER_API_KEY"),
        default_model: "anthropic/claude-haiku-5.5",
        key_hint: "One key for many models: openrouter.ai/keys",
        scripted: false,
    },
    ProviderDef {
        id: "openai",
        name: "OpenAI",
        vendor: "openai",
        key_env: Some("OPENAI_API_KEY"),
        default_model: "gpt-6-luna",
        key_hint: "platform.openai.com/api-keys",
        scripted: false,
    },
    ProviderDef {
        id: "anthropic",
        name: "Anthropic",
        vendor: "anthropic",
        key_env: Some("ANTHROPIC_API_KEY"),
        default_model: "claude-haiku-5-5",
        key_hint: "console.anthropic.com/settings/keys",
        scripted: false,
    },
    ProviderDef {
        id: "gemini",
        name: "Gemini",
        vendor: "gemini",
        key_env: Some("GEMINI_API_KEY"),
        default_model: "gemini-3.1-flash-lite",
        key_hint: "aistudio.google.com/apikey",
        scripted: false,
    },
    ProviderDef {
        id: "deepseek",
        name: "DeepSeek",
        vendor: "deepseek",
        key_env: Some("DEEPSEEK_API_KEY"),
        default_model: "deepseek-flash",
        key_hint: "platform.deepseek.com/api_keys",
        scripted: false,
    },
    ProviderDef {
        id: "ollama",
        name: "Local (Ollama)",
        vendor: "ollama",
        key_env: None,
        default_model: "qwen3-vl:4b-instruct",
        key_hint: "Runs on this PC with Ollama, no key needed",
        scripted: false,
    },
    ProviderDef {
        id: "demo",
        name: "Demo",
        vendor: "fake",
        key_env: None,
        default_model: "demo",
        key_hint: "A scripted model for a first look: no key, no network",
        scripted: true,
    },
];

/// API-key environment variables the app can keep in the Credential Manager.
pub const KEY_ACCOUNTS: [&str; 7] = [
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "DEEPSEEK_API_KEY",
    "DEEPGRAM_API_KEY",
    "DASHSCOPE_API_KEY",
];

/// Live voice providers the Settings page offers. "off" disables the Live
/// button; every other value is a live backend spec the brain understands.
pub const LIVE_PROVIDERS: [(&str, &str); 5] = [
    ("off", "Off"),
    ("gemini-live:gemini-live-1", "Gemini Live (gemini-live-1)"),
    ("gemini-live:gemini-4-live", "Gemini Live (gemini-4-live)"),
    ("openai-realtime:gpt-realtime-2.1", "OpenAI Realtime (gpt-realtime-2.1)"),
    ("qwen:qwen3.8-omni-flash-realtime", "Qwen Omni Realtime"),
];

/// Normalize a Live provider choice: "off"/empty disables Live; otherwise
/// the spec must be one of [`LIVE_PROVIDERS`]. Never echoes a key.
pub fn normalize_live_provider(raw: &str) -> Result<&'static str, String> {
    let value = raw.trim();
    if value.is_empty() || value.eq_ignore_ascii_case("off") || value.eq_ignore_ascii_case("none") {
        return Ok("off");
    }
    let lower = value.to_ascii_lowercase();
    for (spec, _) in LIVE_PROVIDERS {
        if spec == lower {
            return Ok(spec);
        }
    }
    Err(format!(
        "unknown live provider {raw:?}: pick off, gemini-live, openai-realtime or qwen"
    ))
}

/// The planner backend ids [`Settings::validate`] accepts.
pub const BACKEND_NATIVE: &str = "native";
pub const BACKEND_OPENCODE: &str = "opencode";

/// Normalize the comma-separated managed-browser domain allowlist.
///
/// Exact hostnames only: no wildcard, scheme, path, port or whitespace;
/// lower-cased, deduplicated, joined with commas. Empty input means the
/// loopback-only default. Python applies the same closed validation.
pub fn normalize_browser_domains(raw: &str) -> Result<String, String> {
    let mut out: Vec<String> = Vec::new();
    for part in raw.split(',') {
        let d = part.trim().trim_end_matches('.').to_ascii_lowercase();
        if d.is_empty() {
            continue;
        }
        if d.contains('*') || d.contains('/') || d.contains(':') || d.chars().any(|c| c.is_whitespace() || c.is_control()) {
            return Err(format!(
                "invalid browser domain {part:?}: use exact hostnames separated by commas (no wildcard, scheme or port)"
            ));
        }
        if !d.contains('.') && d != "localhost" {
            return Err(format!("invalid browser domain {part:?}: expected a dotted hostname such as example.com"));
        }
        if !out.contains(&d) {
            out.push(d);
        }
    }
    Ok(out.join(","))
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    /// Planner backend: [`BACKEND_NATIVE`] (default) or [`BACKEND_OPENCODE`].
    pub backend: String,
    /// Absolute path of the OpenCode executable. Required when `backend` is
    /// `opencode`; never used in native mode.
    pub opencode_bin: String,
    /// Expose the structured desktop state and its tools to the planner.
    pub desktop_state: bool,
    /// Enable the background task table and its action journal.
    pub task_control: bool,
    /// V3: explicit opt-in for the local OCR visual fallback (default off).
    pub visual_fallback: bool,
    /// V3: exact domains the managed browser may open (comma separated;
    /// empty = localhost/loopback test pages only; no wildcards).
    pub browser_authorized_domains: String,
    /// V3: limit the gateway global machine write lease to physical-input
    /// actions (experimental; default off; task queue remains serialized).
    pub parallel_scheduling: bool,
    /// V3: explicit opt-in for the OmniParser v3 icon detector used by the
    /// local visual fallback (default off).
    pub omniparser_v3: bool,
    /// Provider id from [`PROVIDERS`].
    pub provider: String,
    /// Model name for the provider (without the `vendor:` prefix).
    pub model: String,
    /// Speech-to-text spec for push to talk: "off", "openai:gpt-4o-mini-transcribe", ...
    pub stt: String,
    /// ISO 639-1 code, "" detects automatically.
    pub stt_language: String,
    /// "dry-run", "background", "drive" or "guide".
    pub mode: String,
    /// "" = full screen; otherwise an executable stem such as "notepad".
    pub private_app: String,
    /// The user enabled Drive mode (moves the real pointer and keyboard).
    pub drive_consent: bool,
    /// Let the planner draw on screen (overlay).
    pub draw: bool,
    /// Speak `say` lines / Live replies (TTS).
    pub voice_replies: bool,
    /// Let the model speak during Live.
    pub live_speak: bool,
    /// Live voice backend spec, or "off". The app passes this provider to the
    /// brain when the Live button is pressed; keys are only injected for the
    /// matching vendor.
    pub live_provider: String,
    /// Start Aivela when you sign in to Windows.
    pub launch_at_login: bool,
    /// The first-run setup was completed.
    pub onboarded: bool,
    /// Push-to-talk shortcut: "ctrl+alt+space", "ctrl+shift+space", "alt+shift+space", "f9"...
    /// Aivela defaults to Alt+Shift+Space so a Freefall install on the same PC
    /// keeps its own Ctrl+Alt+Space chord; both can run side by side.
    pub hotkey: String,
    /// Keep the main window on top of other windows.
    pub always_on_top: bool,
    /// V1.2 desktop interaction (contract section 8); `#[serde(default)]`
    /// above keeps an older settings file loadable.
    /// v2 floating entry style: "bar" (IME-style input bar), "icon" (44px
    /// mark) or "tray" (only the tray icon). Legacy "hidden" migrates to "bar".
    pub idle_visibility: String,
    /// Hide the Manager on start once onboarding is done.
    pub start_in_background: bool,
    /// Saved floating-shell placement (edge, monitor, normalised position).
    pub floating_anchor: crate::placement::Anchor,
    /// Draw the on-screen highlights. Never changes capture permission.
    pub show_screen_feedback: bool,
    /// Retract the capsule three seconds after a successful result.
    pub auto_hide_result: bool,
    /// "system", "light" or "dark", handed to the WebViews.
    pub theme: String,
    /// UI language: "system" (follow Windows), "en" or "zh-CN".
    pub language: String,
    /// Skip the non-essential pulses and fades.
    pub reduced_motion: bool,
    /// V2-UI: native glass material preference ("auto", "acrylic", "mica", "tint", "solid").
    pub material: String,
    /// V2-UI: action feedback density ("quiet", "collaborative", "guided").
    pub feedback_mode: String,
    /// V3-UI: visual style ("google-material" default/strict Material 3, or "apple-glass" opt-in).
    pub ui_style: String,
    /// V2-UI: automatically reduce per-action overlay feedback while another
    /// app is fullscreen (presentation/presentation/video). Risk confirmations
    /// and Stop are never reduced. Can be turned off when detection is wrong.
    pub auto_quiet_fullscreen: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            backend: BACKEND_OPENCODE.into(),
            opencode_bin: String::new(),
            desktop_state: true,
            task_control: true,
            visual_fallback: false,
            browser_authorized_domains: String::new(),
            parallel_scheduling: false,
            omniparser_v3: false,
            provider: "deepseek".into(),
            model: "deepseek-flash".into(),
            stt: "deepseek:asr".into(),
            stt_language: String::new(),
            mode: "dry-run".into(),
            private_app: String::new(),
            drive_consent: false,
            draw: true,
            voice_replies: true,
            live_speak: true,
            live_provider: "off".into(),
            launch_at_login: false,
            onboarded: false,
            hotkey: "alt+shift+space".into(),
            always_on_top: false,
            idle_visibility: "icon".into(),
            start_in_background: true,
            floating_anchor: crate::placement::Anchor::default(),
            show_screen_feedback: true,
            auto_hide_result: true,
            theme: "system".into(),
            language: "system".into(),
            reduced_motion: false,
            material: "auto".into(),
            feedback_mode: "collaborative".into(),
            auto_quiet_fullscreen: true,
            ui_style: UI_STYLE_GOOGLE_MATERIAL.into(),
        }
    }
}

impl Settings {
    pub fn provider_def(&self) -> &'static ProviderDef {
        PROVIDERS
            .iter()
            .find(|p| p.id == self.provider)
            .unwrap_or(&PROVIDERS[PROVIDERS.len() - 1])
    }

    /// The backend id as the brain expects it: trimmed, lower-case.
    pub fn backend_id(&self) -> String {
        self.backend.trim().to_ascii_lowercase()
    }

    /// Whether the user asked for the external OpenCode planner.
    pub fn is_opencode(&self) -> bool {
        self.backend_id() == BACKEND_OPENCODE
    }

    /// Refuse a configuration that would start the wrong planner or silently
    /// fall back to it (guide 3.2): an unknown backend, or `opencode` without
    /// an executable that exists, is an actionable error, not a silent retry.
    pub fn validate(&self) -> Result<(), String> {
        let backend = self.backend_id();
        if backend != BACKEND_NATIVE && backend != BACKEND_OPENCODE {
            return Err(format!(
                "unknown backend {:?}: expected \"{}\" or \"{}\" (Settings)",
                self.backend, BACKEND_NATIVE, BACKEND_OPENCODE
            ));
        }
        if backend == BACKEND_OPENCODE {
            let bin = self.opencode_bin.trim();
            if bin.is_empty() {
                return Err(format!(
                    "backend \"{BACKEND_OPENCODE}\" needs the OpenCode executable path: set it in Settings under Backend (for example OpenCode 1.19.6's absolute path).",
                ));
            }
            let path = PathBuf::from(bin);
            if !path.is_file() {
                return Err(format!(
                    "OpenCode executable not found: {bin}. Install OpenCode (the pinned version is 1.19.6) or pick its absolute path in Settings; Aivela will not fall back to the native planner.",
                ));
            }
        }
        Ok(())
    }

    /// `vendor:model` as `serve --app-provider` wants it.
    pub fn provider_spec(&self) -> String {
        let p = self.provider_def();
        let model = if self.model.trim().is_empty() && !p.scripted {
            p.default_model
        } else {
            self.model.trim()
        };
        if model.is_empty() {
            p.vendor.to_string()
        } else {
            format!("{}:{}", p.vendor, model)
        }
    }

    pub fn stt_spec(&self) -> String {
        let s = self.stt.trim();
        if s.is_empty() { "off".into() } else { s.to_string() }
    }

    /// Key environment variables the brain needs for the current settings.
    pub fn key_envs(&self) -> Vec<&'static str> {
        let mut out = Vec::new();
        if let Some(k) = self.provider_def().key_env {
            out.push(k);
        }
        let stt = self.stt.trim();
        if stt.starts_with("openai") && !out.contains(&"OPENAI_API_KEY") {
            out.push("OPENAI_API_KEY");
        }
        if stt.starts_with("deepgram") && !out.contains(&"DEEPGRAM_API_KEY") {
            out.push("DEEPGRAM_API_KEY");
        }
        if let Some(env) = self.live_key_env()
            && !out.contains(&env)
        {
            out.push(env);
        }
        out
    }

    /// The configured Live backend spec, or None when Live is off.
    pub fn live_provider_spec(&self) -> Option<&str> {
        let value = self.live_provider.trim();
        if value.is_empty() || value.eq_ignore_ascii_case("off") || value.eq_ignore_ascii_case("none") {
            None
        } else {
            Some(value)
        }
    }

    /// The API key environment variable the selected Live provider reads.
    pub fn live_key_env(&self) -> Option<&'static str> {
        let spec = self.live_provider_spec()?;
        let vendor = spec.split(':').next().unwrap_or("").to_ascii_lowercase();
        match vendor.as_str() {
            "gemini-live" | "gemini" | "gemini-duplex" => Some("GEMINI_API_KEY"),
            "openai-realtime" | "realtime" | "openai" => Some("OPENAI_API_KEY"),
            "qwen" | "qwen-omni" | "dashscope" => Some("DASHSCOPE_API_KEY"),
            _ => None,
        }
    }

    /// True when Live is enabled and its provider key is saved.
    pub fn live_available(&self) -> bool {
        match (self.live_provider_spec(), self.live_key_env()) {
            (Some(_), Some(env)) => load_key(env).is_some(),
            (Some(_), None) => true,
            _ => false,
        }
    }

    /// Extra `serve` arguments: the planner model and voice settings.
    pub fn brain_args(&self) -> Vec<String> {
        let mut args = vec![
            "--app-provider".to_string(),
            self.provider_spec(),
            "--stt".to_string(),
            self.stt_spec(),
        ];
        let language = self.stt_language.trim();
        if !language.is_empty() && language.chars().all(|c| c.is_ascii_lowercase()) && language.len() <= 8 {
            args.push("--stt-language".into());
            args.push(language.to_string());
        }
        args
    }

    pub fn needs_key(&self) -> bool {
        match self.provider_def().key_env {
            Some(env) => load_key(env).is_none(),
            None => false,
        }
    }

    /// Fill an empty OpenCode path from the environment or common install
    /// locations. An explicit non-empty path is never replaced, so a typo
    /// stays an actionable `validate` error instead of silently using another
    /// copy.
    pub fn fill_discovered_opencode(&mut self) {
        if self.is_opencode() && self.opencode_bin.trim().is_empty()
            && let Some(path) = discover_opencode()
        {
            self.opencode_bin = path.to_string_lossy().into_owned();
        }
    }

    pub fn load() -> Settings {
        let path = settings_path();
        let mut settings = std::fs::read_to_string(&path)
            .ok()
            .and_then(|t| serde_json::from_str::<Settings>(&t).ok())
            .unwrap_or_default();
        // v2: the floating entry is the input bar by default. Older builds
        // stored "hidden" for the idle default; migrate it to "bar" while the
        // explicit tray-only choice uses "tray".
        settings.idle_visibility = normalize_entry_style(&settings.idle_visibility).to_string();
        settings.material = match settings.material.trim().to_ascii_lowercase().as_str() {
            "acrylic" | "mica" | "tint" | "solid" => settings.material.trim().to_ascii_lowercase(),
            _ => "auto".to_string(),
        };
        settings.feedback_mode = match settings.feedback_mode.trim().to_ascii_lowercase().as_str() {
            "quiet" | "guided" => settings.feedback_mode.trim().to_ascii_lowercase(),
            _ => "collaborative".to_string(),
        };
        settings.ui_style = normalize_ui_style(&settings.ui_style);
        settings.fill_discovered_opencode();
        settings
    }

    pub fn save(&self) -> Result<(), String> {
        let path = settings_path();
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
        }
        let text = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        std::fs::write(&path, text).map_err(|e| format!("cannot write {}: {e}", path.display()))
    }
}

fn first_existing(candidates: impl IntoIterator<Item = PathBuf>) -> Option<PathBuf> {
    candidates.into_iter().find(|p| p.is_file())
}

/// Locate an OpenCode executable without requiring the user to type a path:
/// explicit environment overrides (`AIVELA_OPENCODE_BIN`, then
/// `FREEFALL_OPENCODE_BIN`), beside the app, PATH, and the usual Windows
/// install locations. Returns None when nothing is installed; startup then
/// reports the actionable missing-path error instead of falling back.
pub fn discover_opencode() -> Option<PathBuf> {
    for name in ["AIVELA_OPENCODE_BIN", "FREEFALL_OPENCODE_BIN"] {
        if let Some(v) = std::env::var_os(name)
            && !v.is_empty()
        {
            // An explicit override is returned as-is even when it is missing:
            // validate() then names that exact path, instead of silently
            // picking another installed copy.
            return Some(PathBuf::from(v));
        }
    }
    let mut candidates = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        let mut dir = exe.parent().map(Path::to_path_buf);
        for _ in 0..3 {
            let Some(d) = dir else { break };
            for rel in [
                "opencode.exe",
                "opencode/opencode.exe",
                "bin/opencode.exe",
                "resources/opencode.exe",
            ] {
                candidates.push(d.join(rel));
            }
            dir = d.parent().map(Path::to_path_buf);
        }
    }
    if let Some(path) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&path) {
            for name in ["opencode.exe", "opencode.cmd", "opencode.bat"] {
                candidates.push(dir.join(name));
            }
        }
    }
    if let Some(local) = std::env::var_os("LOCALAPPDATA").filter(|v| !v.is_empty()) {
        let local = PathBuf::from(local);
        candidates.push(local.join("Programs").join("opencode").join("opencode.exe"));
        candidates.push(local.join("opencode").join("opencode.exe"));
        candidates.push(local.join("Microsoft").join("WinGet").join("Links").join("opencode.exe"));
    }
    if let Some(home) = std::env::var_os("USERPROFILE").filter(|v| !v.is_empty()) {
        let home = PathBuf::from(home);
        candidates.push(home.join(".opencode").join("bin").join("opencode.exe"));
        candidates.push(home.join(".bun").join("bin").join("opencode.exe"));
        candidates.push(home.join("scoop").join("shims").join("opencode.exe"));
        candidates.push(home.join("AppData").join("Roaming").join("npm").join("opencode.exe"));
    }
    if let Some(appdata) = std::env::var_os("APPDATA").filter(|v| !v.is_empty()) {
        candidates.push(PathBuf::from(appdata).join("npm").join("opencode.exe"));
    }
    for var in ["ProgramFiles", "ProgramFiles(x86)"] {
        if let Some(root) = std::env::var_os(var).filter(|v| !v.is_empty()) {
            candidates.push(PathBuf::from(root).join("OpenCode").join("opencode.exe"));
        }
    }
    first_existing(candidates)
}

/// Aivela's own per-user folder (`%APPDATA%\Aivela`), so its settings never
/// mix with Freefall's `%APPDATA%\Freefall`.
pub fn appdata_dir() -> PathBuf {
    let base = std::env::var_os("APPDATA")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .or_else(|| {
            std::env::var_os("USERPROFILE")
                .filter(|v| !v.is_empty())
                .map(PathBuf::from)
        })
        .unwrap_or_else(|| PathBuf::from("."));
    base.join("Aivela")
}

/// The brain's data folder under Aivela's own tree. Passed as
/// `FREEFALL_DATA_DIR` so the brain keeps its SQLite store and per-app notes
/// out of `~/.freefall`, which stays Freefall's.
pub fn brain_data_dir() -> PathBuf {
    appdata_dir().join("data")
}

/// Aivela's consent record (`%APPDATA%\Aivela\client-consent.json`). The
/// session worker writes Drive/live consent here instead of the shared
/// `~/.freefall/client-consent.json`, so accepting a recipient in one product
/// never pre-accepts it in the other.
pub fn consent_path() -> PathBuf {
    appdata_dir().join("client-consent.json")
}

/// Freefall's settings file, read only to warn when both products are
/// configured with the same talk chord. Missing or unreadable: no warning.
fn freefall_settings_path() -> Option<PathBuf> {
    let base = std::env::var_os("APPDATA")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)?;
    Some(base.join("Freefall").join("settings.json"))
}

/// True when the other product (Freefall) is configured with our exact talk
/// chord. Both use a low-level keyboard hook, so Windows does not report a
/// registration conflict; this is the check that makes the clash visible.
pub fn hotkey_clash_with_freefall(our_hotkey: &str) -> bool {
    #[derive(Deserialize)]
    struct Other {
        #[serde(default)]
        hotkey: String,
    }
    let ours = our_hotkey.trim();
    if ours.is_empty() {
        return false;
    }
    let Some(path) = freefall_settings_path() else {
        return false;
    };
    let Ok(text) = std::fs::read_to_string(path) else {
        return false;
    };
    let Ok(other) = serde_json::from_str::<Other>(&text) else {
        return false;
    };
    !other.hotkey.trim().is_empty() && other.hotkey.trim().eq_ignore_ascii_case(ours)
}

pub fn settings_path() -> PathBuf {
    appdata_dir().join("settings.json")
}

// ---------------------------------------------------------------- Credential Manager

#[cfg(windows)]
mod creds {
    use windows::Win32::Security::Credentials::{
        CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC, CREDENTIALW, CredDeleteW, CredFree, CredReadW, CredWriteW,
    };
    use windows::core::PWSTR;

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    /// Aivela's own Credential Manager target prefix. Freefall keeps
    /// `Freefall:{env}`; the two products never read each other's keys.
    pub fn cred_target(env: &str) -> String {
        format!("Aivela:{env}")
    }

    pub fn store(env: &str, secret: &str) -> Result<(), String> {
        let mut target = wide(&cred_target(env));
        let mut blob = secret.as_bytes().to_vec();
        let cred = CREDENTIALW {
            Type: CRED_TYPE_GENERIC,
            TargetName: PWSTR(target.as_mut_ptr()),
            CredentialBlobSize: blob.len() as u32,
            CredentialBlob: blob.as_mut_ptr(),
            Persist: CRED_PERSIST_LOCAL_MACHINE,
            ..Default::default()
        };
        // SAFETY: every pointer in `cred` is valid for the call.
        unsafe { CredWriteW(&cred, 0) }.map_err(|e| format!("Credential Manager: {e}"))
    }

    pub fn load(env: &str) -> Option<String> {
        let target = wide(&cred_target(env));
        let mut ptr: *mut CREDENTIALW = std::ptr::null_mut();
        // SAFETY: the target is NUL-terminated; ptr is freed with CredFree below.
        if unsafe {
            CredReadW(
                windows::core::PCWSTR(target.as_ptr()),
                CRED_TYPE_GENERIC,
                None,
                &mut ptr,
            )
        }
        .is_err()
            || ptr.is_null()
        {
            return None;
        }
        // SAFETY: CredReadW returned a valid CREDENTIALW with a blob of CredentialBlobSize bytes.
        let value = unsafe {
            let c = &*ptr;
            let bytes = if c.CredentialBlob.is_null() || c.CredentialBlobSize == 0 {
                Vec::new()
            } else {
                std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize).to_vec()
            };
            CredFree(ptr as *const core::ffi::c_void);
            bytes
        };
        String::from_utf8(value)
            .ok()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
    }

    pub fn delete(env: &str) -> Result<(), String> {
        let target = wide(&cred_target(env));
        // SAFETY: NUL-terminated target.
        match unsafe { CredDeleteW(windows::core::PCWSTR(target.as_ptr()), CRED_TYPE_GENERIC, None) } {
            Ok(()) => Ok(()),
            // Not found is fine: the key is gone either way.
            Err(_) => Ok(()),
        }
    }
}

#[cfg(windows)]
pub fn store_key(env: &str, secret: &str) -> Result<(), String> {
    if !KEY_ACCOUNTS.contains(&env) {
        return Err(format!("unknown key account {env}"));
    }
    let secret = secret.trim();
    if secret.is_empty() {
        return creds::delete(env);
    }
    creds::store(env, secret)
}

#[cfg(windows)]
pub fn load_key(env: &str) -> Option<String> {
    if !KEY_ACCOUNTS.contains(&env) {
        return None;
    }
    creds::load(env)
}

#[cfg(windows)]
pub fn delete_key(env: &str) -> Result<(), String> {
    if !KEY_ACCOUNTS.contains(&env) {
        return Err(format!("unknown key account {env}"));
    }
    creds::delete(env)
}

#[cfg(not(windows))]
pub fn store_key(_env: &str, _secret: &str) -> Result<(), String> {
    Err("Credential Manager is Windows only".into())
}

#[cfg(not(windows))]
pub fn load_key(_env: &str) -> Option<String> {
    None
}

#[cfg(not(windows))]
pub fn delete_key(_env: &str) -> Result<(), String> {
    Ok(())
}

// ---------------------------------------------------------------- Launch at login

/// The name of Aivela's `HKCU\...\Run` value. Freefall owns the separate
/// `Freefall` value; each product starts (or does not start) itself.
pub const RUN_VALUE_NAME: &str = "Aivela";

/// Add or remove the `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
/// value so Aivela starts when the user signs in.
#[cfg(windows)]
pub fn set_launch_at_login(enabled: bool) -> Result<(), String> {
    use windows::Win32::Foundation::ERROR_SUCCESS;
    use windows::Win32::System::Registry::{
        HKEY_CURRENT_USER, KEY_SET_VALUE, REG_SZ, RegCloseKey, RegDeleteValueW, RegOpenKeyExW, RegSetValueExW,
    };
    use windows::core::PCWSTR;

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    let subkey = wide(r"Software\Microsoft\Windows\CurrentVersion\Run");
    let name = wide(RUN_VALUE_NAME);
    let mut key = windows::Win32::System::Registry::HKEY::default();
    // SAFETY: valid NUL-terminated strings and out pointer.
    let rc = unsafe {
        RegOpenKeyExW(
            HKEY_CURRENT_USER,
            PCWSTR(subkey.as_ptr()),
            Some(0),
            KEY_SET_VALUE,
            &mut key,
        )
    };
    if rc != ERROR_SUCCESS {
        return Err(format!("cannot open the Run registry key: {rc:?}"));
    }
    let result = if enabled {
        let exe = std::env::current_exe().map_err(|e| format!("cannot find this program: {e}"))?;
        let value = wide(&format!("\"{}\" --minimized", exe.display()));
        // SAFETY: the value is NUL-terminated; its byte length includes the terminator.
        let rc = unsafe {
            RegSetValueExW(
                key,
                PCWSTR(name.as_ptr()),
                Some(0),
                REG_SZ,
                Some(std::slice::from_raw_parts(value.as_ptr() as *const u8, value.len() * 2)),
            )
        };
        if rc == ERROR_SUCCESS {
            Ok(())
        } else {
            Err(format!("cannot set launch at login: {rc:?}"))
        }
    } else {
        // SAFETY: valid key and NUL-terminated name; missing value is fine.
        let _ = unsafe { RegDeleteValueW(key, PCWSTR(name.as_ptr())) };
        Ok(())
    };
    // SAFETY: key was opened above and is closed once.
    unsafe {
        let _ = RegCloseKey(key);
    }
    result
}

#[cfg(not(windows))]
pub fn set_launch_at_login(_enabled: bool) -> Result<(), String> {
    Ok(())
}

/// Normalize the floating entry style. v2 values: "bar", "icon", "tray".
/// Legacy "hidden" (the old idle default) migrates to "bar"; unknown values
/// fall back to "bar" so an old or hand-edited file always shows an entry.
pub fn normalize_material(value: &str) -> String {
    match value.trim().to_ascii_lowercase().as_str() {
        "acrylic" | "mica" | "tint" | "solid" => value.trim().to_ascii_lowercase(),
        _ => "auto".to_string(),
    }
}

pub fn normalize_feedback_mode(value: &str) -> String {
    match value.trim().to_ascii_lowercase().as_str() {
        "quiet" | "guided" => value.trim().to_ascii_lowercase(),
        _ => "collaborative".to_string(),
    }
}

/// The two runtime-switchable interface styles.
pub const UI_STYLE_APPLE_GLASS: &str = "apple-glass";
pub const UI_STYLE_GOOGLE_MATERIAL: &str = "google-material";

/// Normalize a UI style id. Unknown stored values fall back to the default
/// "google-material" (strict Material 3) so an older or hand-edited settings
/// file always renders.
pub fn normalize_ui_style(value: &str) -> String {
    match value.trim().to_ascii_lowercase().as_str() {
        "apple-glass" => UI_STYLE_APPLE_GLASS.to_string(),
        _ => UI_STYLE_GOOGLE_MATERIAL.to_string(),
    }
}

/// Parse a UI style id for save validation. Unknown values are an error so a
/// rejected save never silently changes the interface style.
pub fn parse_ui_style(raw: &str) -> Result<&'static str, String> {
    match raw.trim().to_ascii_lowercase().as_str() {
        "apple-glass" => Ok(UI_STYLE_APPLE_GLASS),
        "google-material" => Ok(UI_STYLE_GOOGLE_MATERIAL),
        _ => Err(format!(
            "unknown ui_style {raw:?}: expected apple-glass or google-material"
        )),
    }
}

pub fn normalize_entry_style(raw: &str) -> &'static str {
    match raw.trim().to_ascii_lowercase().as_str() {
        "icon" => "icon",
        "tray" => "tray",
        // The pre-v2 "hidden" default migrates to the input bar, the v2
        // default; explicit tray-only uses the new "tray" value.
        _ => "bar",
    }
}

/// Normalize a UI language value to the stored vocabulary:
/// "system" (follow Windows), "en" or "zh-CN". Unknown values return None.
pub fn normalize_language(raw: &str) -> Option<&'static str> {
    let v = raw.trim().to_ascii_lowercase();
    match v.as_str() {
        "" | "system" | "auto" => Some("system"),
        "en" | "en-us" | "en-gb" => Some("en"),
        "zh" | "zh-cn" | "zh-hans" | "zh-sg" => Some("zh-CN"),
        _ => None,
    }
}

/// What the UI sees about the model and keys (never the key values).
pub fn settings_for_ui(s: &Settings) -> serde_json::Value {
    let p = s.provider_def();
    serde_json::json!({
        "provider": s.provider,
        "model": s.model,
        "stt": s.stt,
        "stt_language": s.stt_language,
        "mode": s.mode,
        "private_app": s.private_app,
        "drive_consent": s.drive_consent,
        "draw": s.draw,
        "voice_replies": s.voice_replies,
        "live_speak": s.live_speak,
        "live_provider": s.live_provider,
        "live_key_env": s.live_key_env(),
        "live_available": s.live_available(),
        "gemini_key_saved": load_key("GEMINI_API_KEY").is_some(),
        "dashscope_key_saved": load_key("DASHSCOPE_API_KEY").is_some(),
        "launch_at_login": s.launch_at_login,
        "onboarded": s.onboarded,
        "hotkey": s.hotkey,
        "always_on_top": s.always_on_top,
        "idle_visibility": normalize_entry_style(&s.idle_visibility),
        "start_in_background": s.start_in_background,
        "show_screen_feedback": s.show_screen_feedback,
        "auto_hide_result": s.auto_hide_result,
        "theme": s.theme,
        "language": s.language,
        "reduced_motion": s.reduced_motion,
        "material": normalize_material(&s.material),
        "feedback_mode": normalize_feedback_mode(&s.feedback_mode),
        "auto_quiet_fullscreen": s.auto_quiet_fullscreen,
        "ui_style": normalize_ui_style(&s.ui_style),
        "provider_name": p.name,
        "provider_key_env": p.key_env,
        "key_saved": p.key_env.map(|e| load_key(e).is_some()).unwrap_or(false),
        "openai_key_saved": load_key("OPENAI_API_KEY").is_some(),
        "deepgram_key_saved": load_key("DEEPGRAM_API_KEY").is_some(),
        "needs_key": s.needs_key(),
        "spec": s.provider_spec(),
        "backend": s.backend_id(),
        "opencode_bin": s.opencode_bin,
        "desktop_state": s.desktop_state,
        "task_control": s.task_control,
        "visual_fallback": s.visual_fallback,
        "browser_authorized_domains": s.browser_authorized_domains,
        "parallel_scheduling": s.parallel_scheduling,
        "omniparser_v3": s.omniparser_v3,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn provider_spec_and_brain_args() {
        let mut s = Settings::default();
        assert_eq!(s.provider_spec(), "deepseek:deepseek-flash");
        assert_eq!(s.stt_spec(), "deepseek:asr");
        s.provider = "openai".into();
        s.model = "gpt-6-luna".into();
        assert_eq!(s.provider_spec(), "openai:gpt-6-luna");
        s.stt = "openai:gpt-4o-mini-transcribe".into();
        s.stt_language = "zh".into();
        assert_eq!(
            s.brain_args(),
            [
                "--app-provider",
                "openai:gpt-6-luna",
                "--stt",
                "openai:gpt-4o-mini-transcribe",
                "--stt-language",
                "zh"
            ]
        );
        assert_eq!(s.key_envs(), ["OPENAI_API_KEY"]);
    }

    #[test]
    fn live_provider_controls_the_key_injected_into_the_brain() {
        let mut s = Settings::default();
        assert_eq!(s.live_provider, "off");
        assert_eq!(s.live_provider_spec(), None);
        assert_eq!(s.live_key_env(), None);
        s.live_provider = normalize_live_provider("gemini-live:gemini-live-1").unwrap().into();
        assert_eq!(s.live_key_env(), Some("GEMINI_API_KEY"));
        assert!(s.key_envs().contains(&"GEMINI_API_KEY"));
        s.live_provider = normalize_live_provider("openai-realtime:gpt-realtime-2.1").unwrap().into();
        assert_eq!(s.live_key_env(), Some("OPENAI_API_KEY"));
        s.live_provider = normalize_live_provider("qwen:qwen3.8-omni-flash-realtime").unwrap().into();
        assert_eq!(s.live_key_env(), Some("DASHSCOPE_API_KEY"));
        assert!(s.key_envs().contains(&"DASHSCOPE_API_KEY"));
        assert_eq!(normalize_live_provider("off").unwrap(), "off");
        assert!(normalize_live_provider("evil-live:x").is_err());
    }

    #[test]
    fn entry_style_migrates_legacy_hidden_to_the_input_bar() {
        assert_eq!(normalize_entry_style("hidden"), "bar");
        assert_eq!(normalize_entry_style("bar"), "bar");
        assert_eq!(normalize_entry_style("icon"), "icon");
        assert_eq!(normalize_entry_style("tray"), "tray");
        assert_eq!(Settings::default().idle_visibility, "icon");
    }

    #[test]
    fn default_provider_is_deepseek_flash_with_deepseek_asr() {
        let s = Settings::default();
        assert_eq!(s.provider, "deepseek");
        assert_eq!(s.model, "deepseek-flash");
        assert!(!s.provider_def().scripted);
        assert_eq!(s.provider_def().key_env, Some("DEEPSEEK_API_KEY"));
        assert_eq!(s.stt, "deepseek:asr");
        assert_eq!(s.stt_spec(), "deepseek:asr");
        assert_eq!(s.key_envs(), ["DEEPSEEK_API_KEY"]);
    }

    #[test]
    fn defaults_are_production_opencode_with_desktop_features_on() {
        let s = Settings::default();
        assert_eq!(s.backend, "opencode");
        assert_eq!(s.backend_id(), "opencode");
        assert!(s.is_opencode());
        assert!(s.opencode_bin.is_empty());
        assert!(s.desktop_state);
        assert!(s.task_control);
        // V3 additions stay opt-in/off by default.
        assert!(!s.visual_fallback);
        assert!(s.browser_authorized_domains.is_empty());
        assert!(!s.parallel_scheduling);
        assert!(!s.omniparser_v3);
        // V3-UI: strict Google Material 3 is the default; Apple Glass is opt-in.
        assert_eq!(s.ui_style, "google-material");
        assert_eq!(s.hotkey, "alt+shift+space");
        // Discovery happens in load(); until a path exists, validation names
        // the missing executable instead of falling back.
        let err = s.validate().unwrap_err();
        assert!(err.contains("needs the OpenCode executable path"), "{err}");
    }

    #[test]
    fn parses_the_backend_fields_and_keeps_missing_ones_default() {
        let s: Settings = serde_json::from_str(
            r#"{"backend":"opencode","opencode_bin":"C:\\OC\\opencode.exe","desktop_state":true,"task_control":true}"#,
        )
        .unwrap();
        assert_eq!(s.backend_id(), "opencode");
        assert!(s.is_opencode());
        assert!(s.desktop_state);
        assert!(s.task_control);
        // Fields the file does not name keep their production defaults.
        assert_eq!(s.provider, "deepseek");
        assert_eq!(s.model, "deepseek-flash");
        assert_eq!(s.stt, "deepseek:asr");
        assert_eq!(s.hotkey, "alt+shift+space");
        assert_eq!(s.ui_style, "google-material");
        assert!(!s.omniparser_v3);
        // A path that does not exist is an error, not a fallback.
        let err = s.validate().unwrap_err();
        assert!(err.contains("OpenCode executable not found"), "{err}");
    }

    #[test]
    fn old_settings_files_keep_their_explicit_values() {
        let s: Settings = serde_json::from_str(
            r#"{"backend":"native","provider":"demo","model":"demo","stt":"off","desktop_state":false,"task_control":false}"#,
        )
        .unwrap();
        assert_eq!(s.backend_id(), "native");
        assert_eq!(s.provider, "demo");
        assert_eq!(s.stt, "off");
        assert!(!s.desktop_state && !s.task_control);
        assert!(s.validate().is_ok());
    }

    #[test]
    fn first_existing_skips_missing_entries_and_returns_a_file() {
        let dir = std::env::temp_dir().join(format!("aivela-discover-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("opencode.exe");
        std::fs::write(&file, b"MZ").unwrap();
        let found = first_existing(vec![dir.join("missing.exe"), file.clone()]);
        assert_eq!(found, Some(file));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn opencode_without_a_path_is_an_actionable_error() {
        let mut s = Settings::default();
        s.backend = "OpenCode".into();
        let err = s.validate().unwrap_err();
        assert!(err.contains("needs the OpenCode executable path"), "{err}");
        assert!(s.is_opencode(), "backend id is case-insensitive");
    }

    #[test]
    fn unknown_backend_is_refused() {
        let mut s = Settings::default();
        s.backend = "codex".into();
        let err = s.validate().unwrap_err();
        assert!(err.contains("unknown backend"), "{err}");
    }

    #[test]
    fn native_mode_ignores_a_stale_opencode_path() {
        let mut s = Settings::default();
        s.backend = "native".into();
        s.opencode_bin = "C:\\does-not-exist\\opencode.exe".into();
        assert!(s.validate().is_ok());
    }

    #[test]
    fn settings_round_trip_through_json() {
        let mut s = Settings::default();
        s.backend = "opencode".into();
        s.opencode_bin = "C:\\OC\\opencode.exe".into();
        s.desktop_state = true;
        s.task_control = true;
        s.visual_fallback = true;
        s.browser_authorized_domains = "example.com,docs.example.org".into();
        s.parallel_scheduling = true;
        s.omniparser_v3 = true;
        s.ui_style = "google-material".into();
        let text = serde_json::to_string(&s).unwrap();
        let back: Settings = serde_json::from_str(&text).unwrap();
        assert_eq!(back.backend_id(), "opencode");
        assert_eq!(back.opencode_bin, s.opencode_bin);
        assert!(back.desktop_state && back.task_control);
        assert!(back.visual_fallback && back.parallel_scheduling);
        assert!(back.omniparser_v3);
        assert_eq!(back.ui_style, "google-material");
        assert_eq!(back.browser_authorized_domains, "example.com,docs.example.org");
    }

    #[test]
    fn browser_domain_allowlist_is_normalized_and_validated() {
        assert_eq!(
            normalize_browser_domains(" Example.COM, docs.example.org, example.com , ").unwrap(),
            "example.com,docs.example.org"
        );
        assert_eq!(normalize_browser_domains("").unwrap(), "");
        assert_eq!(normalize_browser_domains(" localhost ").unwrap(), "localhost");
        for bad in ["*.example.com", "https://example.com", "example.com:443", "exa mple.com", "intranet"] {
            assert!(normalize_browser_domains(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn settings_snapshot_exposes_the_v3_controls() {
        let mut s = Settings::default();
        s.visual_fallback = true;
        s.browser_authorized_domains = "example.com".into();
        s.parallel_scheduling = true;
        s.omniparser_v3 = true;
        s.ui_style = "google-material".into();
        let snap = settings_for_ui(&s);
        assert_eq!(snap["visual_fallback"], true);
        assert_eq!(snap["browser_authorized_domains"], "example.com");
        assert_eq!(snap["parallel_scheduling"], true);
        assert_eq!(snap["omniparser_v3"], true);
        assert_eq!(snap["ui_style"], "google-material");
        // Unknown stored values normalize to the default style in the snapshot.
        let mut old = Settings::default();
        old.ui_style = "neon".into();
        assert_eq!(settings_for_ui(&old)["ui_style"], "google-material");
        assert_eq!(settings_for_ui(&old)["omniparser_v3"], false);
    }

    #[test]
    fn ui_style_parses_and_normalizes() {
        assert_eq!(parse_ui_style("apple-glass").unwrap(), "apple-glass");
        assert_eq!(parse_ui_style(" Google-Material ").unwrap(), "google-material");
        assert!(parse_ui_style("neon").is_err());
        assert_eq!(normalize_ui_style("GOOGLE-MATERIAL"), "google-material");
        assert_eq!(normalize_ui_style("neon"), "google-material");
        assert_eq!(normalize_ui_style(""), "google-material");
        assert_eq!(normalize_ui_style("Apple-Glass"), "apple-glass");
    }

    #[test]
    fn appdata_dir_is_aivela_not_freefall() {
        let dir = appdata_dir();
        assert!(dir.ends_with("Aivela"), "{}", dir.display());
        assert!(!dir.to_string_lossy().contains("Freefall"));
        assert_eq!(
            settings_path().file_name().and_then(|n| n.to_str()),
            Some("settings.json")
        );
        assert!(brain_data_dir().ends_with("data"));
        assert!(consent_path().ends_with("client-consent.json"));
        assert!(consent_path().to_string_lossy().contains("Aivela"));
    }

    #[cfg(windows)]
    #[test]
    fn credential_targets_use_the_aivela_prefix() {
        assert_eq!(creds::cred_target("OPENAI_API_KEY"), "Aivela:OPENAI_API_KEY");
    }

    #[test]
    fn run_value_name_is_aivela() {
        assert_eq!(RUN_VALUE_NAME, "Aivela");
    }
}
