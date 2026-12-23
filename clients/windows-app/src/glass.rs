//! Native glass material adapter (V2-UI U1).
//!
//! Windows provides real behind-window blur through DWM system backdrops
//! (Windows 11 22H2+: `DWMWA_SYSTEMBACKDROP_TYPE` Mica / Acrylic-like
//! transient backdrop) and the Windows 10 acrylic accent policy
//! (`SetWindowCompositionAttribute`). The WebView2 stays transparent and only
//! the controls/layout use CSS; the native material is applied to the HWND
//! once at creation and again when the user changes the material setting or
//! theme — never per frame.
//!
//! Rules (see the V2-UI guide):
//! - the full-screen overlay is always fully transparent: `Overlay` -> `None`;
//! - system transparency off or high contrast on -> readable tint/solid, never
//!   blur (text contrast wins);
//! - settings/history use Mica where available; floating surfaces use
//!   acrylic; both fall back to tint/solid without failing the window;
//! - a failed native call is reported and the CSS fallback stays in effect;
//!   the window is never hidden or made click-through because of material.
//!
//! We implement the small native calls directly through the pinned windows
//! crate instead of adding another dependency; no UI framework is introduced.

use serde::{Deserialize, Serialize};

/// User-selectable material preference (`settings.json` `material`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum GlassMaterial {
    /// Best available for the surface/OS, with a readable fallback.
    #[default]
    Auto,
    /// Native blur (DWM backdrop / acrylic); falls back to tint if unsupported.
    Acrylic,
    /// Mica (Windows 11 22H2+); falls back to tint.
    Mica,
    /// No native blur: CSS translucent tint only (no backdrop sampling).
    Tint,
    /// Fully opaque readable solid.
    Solid,
}

impl GlassMaterial {
    pub fn as_str(self) -> &'static str {
        match self {
            GlassMaterial::Auto => "auto",
            GlassMaterial::Acrylic => "acrylic",
            GlassMaterial::Mica => "mica",
            GlassMaterial::Tint => "tint",
            GlassMaterial::Solid => "solid",
        }
    }

    pub fn parse(value: &str) -> Option<GlassMaterial> {
        match value.trim().to_ascii_lowercase().as_str() {
            "auto" => Some(GlassMaterial::Auto),
            "acrylic" => Some(GlassMaterial::Acrylic),
            "mica" => Some(GlassMaterial::Mica),
            "tint" => Some(GlassMaterial::Tint),
            "solid" => Some(GlassMaterial::Solid),
            _ => None,
        }
    }
}

/// Feedback presentation mode (`settings.json` `feedback_mode`). It only
/// changes how much action feedback is shown; permissions and Stop are never
/// affected by this setting.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum FeedbackMode {
    /// No per-action overlay annotations; only task status/confirm/errors.
    Quiet,
    /// Current key action outline/pointer and short labels (default).
    #[default]
    Collaborative,
    /// Explicit arrows, entity annotations and fuller guidance.
    Guided,
}

impl FeedbackMode {
    pub fn as_str(self) -> &'static str {
        match self {
            FeedbackMode::Quiet => "quiet",
            FeedbackMode::Collaborative => "collaborative",
            FeedbackMode::Guided => "guided",
        }
    }

    pub fn parse(value: &str) -> Option<FeedbackMode> {
        match value.trim().to_ascii_lowercase().as_str() {
            "quiet" => Some(FeedbackMode::Quiet),
            "collaborative" => Some(FeedbackMode::Collaborative),
            "guided" => Some(FeedbackMode::Guided),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SurfaceKind {
    Icon,
    Input,
    Task,
    Card,
    Settings,
    Confirm,
    Overlay,
}

/// What the native window actually got (the CSS `data-material` mirrors the
/// readable part of this: acrylic | mica | tint | solid | none).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GlassKind {
    None,
    Acrylic,
    Mica,
    Tint,
    SolidFallback,
}

impl GlassKind {
    pub fn as_str(self) -> &'static str {
        match self {
            GlassKind::None => "none",
            GlassKind::Acrylic => "acrylic",
            GlassKind::Mica => "mica",
            GlassKind::Tint => "tint",
            GlassKind::SolidFallback => "solid",
        }
    }

    /// The CSS `data-material` value for this window.
    pub fn css(self) -> &'static str {
        match self {
            GlassKind::None | GlassKind::Tint => "tint",
            GlassKind::Acrylic => "acrylic",
            GlassKind::Mica => "mica",
            GlassKind::SolidFallback => "solid",
        }
    }
}

/// First Windows 11 build with `DWMWA_SYSTEMBACKDROP_TYPE` (22H2).
pub const BUILD_SYSTEM_BACKDROP: u32 = 22621;
/// First Windows 10 build with acrylic accent policy (`SetWindowCompositionAttribute`).
pub const BUILD_LEGACY_ACRYLIC: u32 = 10240;

/// Pure material decision (unit-tested without a window).
pub fn choose_material(
    preference: GlassMaterial,
    surface: SurfaceKind,
    os_build: u32,
    system_transparency: bool,
    high_contrast: bool,
) -> GlassKind {
    if surface == SurfaceKind::Overlay {
        return GlassKind::None;
    }
    if high_contrast || !system_transparency {
        return match preference {
            GlassMaterial::Solid => GlassKind::SolidFallback,
            _ => GlassKind::Tint,
        };
    }
    // Real-desktop check (Windows 11 26300, WebView2 159): both DWM system
    // backdrop (DWMWA_SYSTEMBACKDROP_TYPE acrylic/mica) and the legacy accent
    // policy ignore SetWindowRgn and paint the whole HWND rectangle, turning
    // the transparent padding around the floating pill/cards into a fog slab.
    // Per the V2-UI guide, shaped floating surfaces therefore stay on the
    // readable foreground tint/solid fallback; only the opaque Settings/History
    // window uses native Mica/Acrylic.
    if surface != SurfaceKind::Settings {
        return match preference {
            GlassMaterial::Solid => GlassKind::SolidFallback,
            _ => GlassKind::Tint,
        };
    }
    match preference {
        GlassMaterial::Solid => GlassKind::SolidFallback,
        GlassMaterial::Tint => GlassKind::Tint,
        GlassMaterial::Mica => {
            if os_build >= BUILD_SYSTEM_BACKDROP {
                GlassKind::Mica
            } else {
                GlassKind::Tint
            }
        }
        GlassMaterial::Acrylic => {
            if os_build >= BUILD_SYSTEM_BACKDROP {
                GlassKind::Acrylic
            } else if os_build >= BUILD_LEGACY_ACRYLIC {
                GlassKind::Acrylic
            } else {
                GlassKind::Tint
            }
        }
        GlassMaterial::Auto => {
            if os_build >= BUILD_SYSTEM_BACKDROP {
                GlassKind::Mica
            } else {
                GlassKind::Tint
            }
        }
    }
}

/// The CSS material attribute for a surface/preference, without touching a
/// window (used for the snapshot sent to the floating WebView). The native
/// result may downgrade further; the snapshot is refreshed after apply.
pub fn css_material(preference: GlassMaterial, surface: SurfaceKind) -> &'static str {
    let kind = choose_material(
        preference,
        surface,
        os_build(),
        system_transparency_enabled(),
        high_contrast_enabled(),
    );
    kind.css()
}

static APPLIED_KIND: std::sync::OnceLock<std::sync::Mutex<[Option<GlassKind>; 7]>> =
    std::sync::OnceLock::new();

fn surface_idx(surface: SurfaceKind) -> usize {
    match surface {
        SurfaceKind::Icon => 0,
        SurfaceKind::Input => 1,
        SurfaceKind::Task => 2,
        SurfaceKind::Card => 3,
        SurfaceKind::Settings => 4,
        SurfaceKind::Confirm => 5,
        SurfaceKind::Overlay => 6,
    }
}

fn set_applied(surface: SurfaceKind, kind: GlassKind) {
    let slot = APPLIED_KIND.get_or_init(|| std::sync::Mutex::new([None; 7]));
    if let Ok(mut guard) = slot.lock() {
        guard[surface_idx(surface)] = Some(kind);
    }
}

/// The material actually in effect on a surface (as applied by
/// `configure_material`; downgrades included), for the snapshot CSS attribute.
/// Falls back to the pure choice before the first apply.
pub fn effective_css(preference: GlassMaterial, surface: SurfaceKind) -> &'static str {
    let slot = APPLIED_KIND.get_or_init(|| std::sync::Mutex::new([None; 7]));
    if let Ok(guard) = slot.lock()
        && let Some(kind) = guard[surface_idx(surface)]
    {
        return kind.css();
    }
    css_material(preference, surface)
}

// ------------------------------------------------------------------ platform

#[cfg(windows)]
fn os_build() -> u32 {
    // GetVersionExW lies (or fails) without an application manifest on
    // Windows 10/11, which used to make every acrylic/mica decision fall back
    // to Tint. Read the documented CurrentBuildNumber value instead.
    use windows::Win32::Foundation::ERROR_SUCCESS;
    use windows::Win32::System::Registry::{HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ, RegGetValueW};
    let sub = windows::core::w!("SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion");
    let value = windows::core::w!("CurrentBuildNumber");
    let mut buf = [0u16; 32];
    let mut size = (buf.len() * std::mem::size_of::<u16>()) as u32;
    // SAFETY: valid NUL-terminated names and a sized UTF-16 out buffer.
    let status = unsafe {
        RegGetValueW(
            HKEY_LOCAL_MACHINE,
            sub,
            value,
            RRF_RT_REG_SZ,
            None,
            Some(buf.as_mut_ptr() as *mut core::ffi::c_void),
            Some(&mut size),
        )
    };
    if status == ERROR_SUCCESS {
        let len = (size as usize / std::mem::size_of::<u16>()).saturating_sub(1).min(buf.len());
        let text = String::from_utf16_lossy(&buf[..len]);
        if let Ok(build) = text.trim().parse::<u32>() {
            return build;
        }
    }
    0
}

#[cfg(not(windows))]
fn os_build() -> u32 {
    0
}

#[cfg(windows)]
fn system_transparency_enabled() -> bool {
    use windows::Win32::Foundation::ERROR_SUCCESS;
    use windows::Win32::System::Registry::{HKEY_CURRENT_USER, RRF_RT_REG_DWORD, RegGetValueW};
    let sub = windows::core::w!("SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion");
    let value = windows::core::w!("EnableTransparency");
    let mut data: u32 = 1;
    let mut size = std::mem::size_of::<u32>() as u32;
    // SAFETY: valid out pointers; a missing key keeps the Windows default (on).
    let status = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            sub,
            value,
            RRF_RT_REG_DWORD,
            None,
            Some(&mut data as *mut u32 as *mut core::ffi::c_void),
            Some(&mut size),
        )
    };
    if status == ERROR_SUCCESS {
        data != 0
    } else {
        true
    }
}

#[cfg(not(windows))]
fn system_transparency_enabled() -> bool {
    false
}

#[cfg(windows)]
fn high_contrast_enabled() -> bool {
    use windows::Win32::UI::Accessibility::{HCF_HIGHCONTRASTON, HIGHCONTRASTW};
    use windows::Win32::UI::WindowsAndMessaging::{SPI_GETHIGHCONTRAST, SystemParametersInfoW};
    let mut info = HIGHCONTRASTW {
        cbSize: std::mem::size_of::<HIGHCONTRASTW>() as u32,
        ..Default::default()
    };
    // SAFETY: valid HIGHCONTRASTW out-structure with its size set.
    let ok = unsafe {
        SystemParametersInfoW(
            SPI_GETHIGHCONTRAST,
            info.cbSize,
            Some(&mut info as *mut HIGHCONTRASTW as *mut core::ffi::c_void),
            windows::Win32::UI::WindowsAndMessaging::SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS(0),
        )
    };
    ok.is_ok() && info.dwFlags.contains(HCF_HIGHCONTRASTON)
}

#[cfg(not(windows))]
fn high_contrast_enabled() -> bool {
    false
}

#[cfg(windows)]
mod native {
    use super::{GlassKind, SurfaceKind, BUILD_SYSTEM_BACKDROP};
    use tao::platform::windows::WindowExtWindows;
    use windows::Win32::Foundation::HWND;
    use windows::Win32::Graphics::Dwm::{
        DWMWA_SYSTEMBACKDROP_TYPE, DWMWA_WINDOW_CORNER_PREFERENCE, DWM_WINDOW_CORNER_PREFERENCE,
        DwmSetWindowAttribute,
    };

    const DWMSBT_NONE: i32 = 1;
    const DWMSBT_MAINWINDOW: i32 = 2;
    const DWMSBT_TRANSIENTWINDOW: i32 = 3;

    #[repr(C)]
    struct AccentPolicy {
        state: i32,
        flags: i32,
        gradient_color: u32,
        animation_id: i32,
    }

    #[repr(C)]
    struct WindowCompositionAttribData {
        attrib: i32,
        pv_data: *mut core::ffi::c_void,
        cb_data: usize,
    }

    // SetWindowCompositionAttribute is an undocumented export that is not in
    // user32.lib; resolve it dynamically and fall back to Tint if absent.
    fn set_composition_attribute(hwnd: isize, data: *mut WindowCompositionAttribData) -> bool {
        use windows::core::{s, w};
        use windows::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress};
        // SAFETY: user32 is always loaded; the function pointer is called with
        // the exact WINDOWCOMPOSITIONATTRIBDATA layout while `data` is live.
        unsafe {
            let Ok(module) = GetModuleHandleW(w!("user32.dll")) else {
                return false;
            };
            let Some(proc) = GetProcAddress(module, s!("SetWindowCompositionAttribute")) else {
                return false;
            };
            let func: unsafe extern "system" fn(
                isize,
                *mut WindowCompositionAttribData,
            ) -> i32 = std::mem::transmute(proc);
            func(hwnd, data) != 0
        }
    }

    const WCA_ACCENT_POLICY: i32 = 19;
    const ACCENT_DISABLED: i32 = 0;
    const ACCENT_ENABLE_ACRYLICBLURBEHIND: i32 = 4;

    fn raw_hwnd(window: &tao::window::Window) -> Option<HWND> {
        let raw = window.hwnd();
        if raw == 0 {
            None
        } else {
            Some(HWND(raw as *mut core::ffi::c_void))
        }
    }

    fn set_backdrop(hwnd: HWND, kind: i32) -> bool {
        // SAFETY: live HWND on this UI thread; valid scalar out-parameter.
        unsafe {
            DwmSetWindowAttribute(
                hwnd,
                DWMWA_SYSTEMBACKDROP_TYPE,
                &kind as *const i32 as *const core::ffi::c_void,
                std::mem::size_of::<i32>() as u32,
            )
            .is_ok()
        }
    }

    fn set_accent(hwnd: HWND, state: i32, tint: u32) -> bool {
        let mut policy = AccentPolicy {
            state,
            flags: 2, // draw all borders
            gradient_color: tint,
            animation_id: 0,
        };
        let mut data = WindowCompositionAttribData {
            attrib: WCA_ACCENT_POLICY,
            pv_data: &mut policy as *mut AccentPolicy as *mut core::ffi::c_void,
            cb_data: std::mem::size_of::<AccentPolicy>(),
        };
        set_composition_attribute(hwnd.0 as isize, &mut data)
    }

    fn round_corners(hwnd: HWND) {
        let pref = DWM_WINDOW_CORNER_PREFERENCE(2); // DWMWCP_ROUND
        // SAFETY: valid scalar out-parameter.
        let _ = unsafe {
            DwmSetWindowAttribute(
                hwnd,
                DWMWA_WINDOW_CORNER_PREFERENCE,
                &pref as *const _ as *const core::ffi::c_void,
                std::mem::size_of::<DWM_WINDOW_CORNER_PREFERENCE>() as u32,
            )
        };
    }

    /// Apply the chosen material to a native window. Returns the kind that
    /// is actually in effect (downgrades to Tint/Solid on failure; never panics).
    pub fn apply(window: &tao::window::Window, wanted: GlassKind) -> GlassKind {
        let Some(hwnd) = raw_hwnd(window) else {
            return GlassKind::Tint;
        };
        if wanted == GlassKind::None {
            return GlassKind::None;
        }
        round_corners(hwnd);
        // Always clear the previous native material before switching.
        let _ = set_backdrop(hwnd, DWMSBT_NONE);
        let _ = set_accent(hwnd, ACCENT_DISABLED, 0);
        match wanted {
            GlassKind::Acrylic => {
                if super::os_build() >= BUILD_SYSTEM_BACKDROP && set_backdrop(hwnd, DWMSBT_TRANSIENTWINDOW) {
                    GlassKind::Acrylic
                } else if set_accent(hwnd, ACCENT_ENABLE_ACRYLICBLURBEHIND, 0xCC2A241C) {
                    GlassKind::Acrylic
                } else {
                    GlassKind::Tint
                }
            }
            GlassKind::Mica => {
                if set_backdrop(hwnd, DWMSBT_MAINWINDOW) {
                    GlassKind::Mica
                } else {
                    GlassKind::Tint
                }
            }
            GlassKind::Tint | GlassKind::SolidFallback | GlassKind::None => wanted,
        }
    }

    pub fn surface_css(surface: SurfaceKind) -> &'static str {
        match surface {
            SurfaceKind::Overlay => "none",
            _ => "acrylic",
        }
    }
}

/// Configure the native material for a window (main thread only).
/// Safe on non-Windows (returns the chosen kind without applying).
pub fn configure_material(
    window: &tao::window::Window,
    surface: SurfaceKind,
    preference: GlassMaterial,
) -> GlassKind {
    let wanted = choose_material(
        preference,
        surface,
        os_build(),
        system_transparency_enabled(),
        high_contrast_enabled(),
    );
    let applied = {
        #[cfg(windows)]
        {
            native::apply(window, wanted)
        }
        #[cfg(not(windows))]
        {
            let _ = (window, surface);
            wanted
        }
    };
    set_applied(surface, applied);
    applied
}

#[cfg(not(windows))]
#[allow(dead_code)]
fn _surface_css(surface: SurfaceKind) -> &'static str {
    match surface {
        SurfaceKind::Overlay => "none",
        _ => "acrylic",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn overlay_is_never_blurred() {
        for pref in [
            GlassMaterial::Auto,
            GlassMaterial::Acrylic,
            GlassMaterial::Mica,
            GlassMaterial::Tint,
            GlassMaterial::Solid,
        ] {
            assert_eq!(
                choose_material(pref, SurfaceKind::Overlay, 26100, true, false),
                GlassKind::None
            );
        }
    }

    #[test]
    fn accessibility_and_transparency_settings_force_readable_fallback() {
        assert_eq!(
            choose_material(GlassMaterial::Auto, SurfaceKind::Input, 26100, true, true),
            GlassKind::Tint
        );
        assert_eq!(
            choose_material(GlassMaterial::Solid, SurfaceKind::Input, 26100, true, true),
            GlassKind::SolidFallback
        );
        assert_eq!(
            choose_material(GlassMaterial::Auto, SurfaceKind::Input, 26100, false, false),
            GlassKind::Tint
        );
        assert_eq!(
            choose_material(GlassMaterial::Mica, SurfaceKind::Settings, 19045, true, false),
            GlassKind::Tint,
            "Windows 10 has no system backdrop Mica"
        );
    }

    #[test]
    fn floating_surfaces_fall_back_to_tint_and_settings_use_native_backdrop() {
        // Padded floating surfaces must not get whole-window native backdrop.
        assert_eq!(
            choose_material(GlassMaterial::Auto, SurfaceKind::Input, 26100, true, false),
            GlassKind::Tint
        );
        assert_eq!(
            choose_material(GlassMaterial::Acrylic, SurfaceKind::Card, 26100, true, false),
            GlassKind::Tint
        );
        assert_eq!(
            choose_material(GlassMaterial::Mica, SurfaceKind::Icon, 26100, true, false),
            GlassKind::Tint
        );
        assert_eq!(
            choose_material(GlassMaterial::Solid, SurfaceKind::Input, 26100, true, false),
            GlassKind::SolidFallback
        );
        // Settings/History is an opaque window: native Mica/Acrylic is safe.
        assert_eq!(
            choose_material(GlassMaterial::Auto, SurfaceKind::Settings, 26100, true, false),
            GlassKind::Mica
        );
        assert_eq!(
            choose_material(GlassMaterial::Acrylic, SurfaceKind::Settings, 19045, true, false),
            GlassKind::Acrylic
        );
        assert_eq!(
            choose_material(GlassMaterial::Acrylic, SurfaceKind::Settings, 9200, true, false),
            GlassKind::Tint
        );
        assert_eq!(
            choose_material(GlassMaterial::Auto, SurfaceKind::Confirm, 26100, true, false),
            GlassKind::Tint,
            "confirmation stays a readable tint"
        );
        assert_eq!(GlassKind::Acrylic.css(), "acrylic");
        assert_eq!(GlassKind::Mica.css(), "mica");
        assert_eq!(GlassKind::Tint.css(), "tint");
        assert_eq!(GlassKind::SolidFallback.css(), "solid");
    }

    #[test]
    fn material_and_feedback_preferences_parse_strictly() {
        assert_eq!(GlassMaterial::parse("Acrylic"), Some(GlassMaterial::Acrylic));
        assert_eq!(GlassMaterial::parse("neon"), None);
        assert_eq!(FeedbackMode::parse("guided"), Some(FeedbackMode::Guided));
        assert_eq!(FeedbackMode::parse("verbose"), None);
        assert_eq!(FeedbackMode::default(), FeedbackMode::Collaborative);
        assert_eq!(GlassMaterial::default(), GlassMaterial::Auto);
    }

    #[test]
    fn css_material_matches_choice_for_this_machine() {
        let expected = choose_material(
            GlassMaterial::Solid,
            SurfaceKind::Input,
            os_build(),
            system_transparency_enabled(),
            high_contrast_enabled(),
        );
        assert_eq!(css_material(GlassMaterial::Solid, SurfaceKind::Input), expected.css());
    }
}
