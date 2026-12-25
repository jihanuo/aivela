//! Copy WebView2Loader.dll next to the built executable.
//!
//! wry links WebView2 dynamically (`WebView2Loader.dll`, shipped inside the
//! `webview2-com-sys` crate). Cargo does not put it beside the binary.
//! Without it the app fails to start with a missing-DLL error. The MSI and
//! portable packaging scripts stage the same file next to `aivela.exe`.
//!
//! Where to find it: the crate in Cargo's registry cache (`x64/`), or the
//! `webview2-com-sys-*/out/x64` build output. The registry copy is preferred
//! because it is there before this build script runs, whatever order Cargo
//! runs dependency build scripts in.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

fn find_dll(profile_dir: &Path, build_dir: &Path) -> Option<PathBuf> {
    // 1. Cargo registry source cache: $CARGO_HOME/registry/src/*/webview2-com-sys-*/x64/WebView2Loader.dll
    let cargo_home = env::var_os("CARGO_HOME")
        .map(PathBuf::from)
        .or_else(|| env::var_os("USERPROFILE").map(|h| PathBuf::from(h).join(".cargo")))?;
    let registry_src = cargo_home.join("registry").join("src");
    if let Ok(registries) = fs::read_dir(&registry_src) {
        for registry in registries.flatten() {
            if let Ok(crates) = fs::read_dir(registry.path()) {
                for krate in crates.flatten() {
                    if krate.file_name().to_string_lossy().starts_with("webview2-com-sys-") {
                        let dll = krate.path().join("x64").join("WebView2Loader.dll");
                        if dll.is_file() {
                            return Some(dll);
                        }
                    }
                }
            }
        }
    }
    // 2. The dependency's build output under target/<profile>/build.
    let entries = fs::read_dir(build_dir).ok()?;
    for entry in entries.flatten() {
        if entry.file_name().to_string_lossy().starts_with("webview2-com-sys-") {
            let dll = entry.path().join("out").join("x64").join("WebView2Loader.dll");
            if dll.is_file() {
                return Some(dll);
            }
        }
    }
    // 3. Beside the binary already (a previous build).
    let beside = profile_dir.join("WebView2Loader.dll");
    beside.is_file().then_some(beside)
}

/// Assemble the single-file Manager HTML from the shell and its CSS/JS
/// modules, so the release binary stays one offline `include_str!` string
/// without needing a Node build chain.
fn build_main_html(out: &Path) {
    let ui = Path::new("ui");
    let shell = match fs::read_to_string(ui.join("index.html")) {
        Ok(s) => s,
        Err(e) => {
            println!("cargo:warning=cannot read ui/index.html: {e}");
            return;
        }
    };
    let mut css = fs::read_to_string(ui.join("app.css")).unwrap_or_default();
    match fs::read_to_string(ui.join("theme.css")) {
        Ok(part) => {
            css.push_str("\n");
            css.push_str(&part);
        }
        Err(e) => println!("cargo:warning=cannot read ui/theme.css: {e}"),
    }
    // Strict Material 3 overrides load last so the google-material style is
    // flat/tonal even where theme.css keeps shared fallbacks.
    match fs::read_to_string(ui.join("material.css")) {
        Ok(part) => {
            css.push_str("\n");
            css.push_str(&part);
        }
        Err(e) => println!("cargo:warning=cannot read ui/material.css: {e}"),
    }
    // Apple Glass option is styled by Puppertino 2.0.0 (MIT, vendored and
    // selector-scoped to html[data-ui-style="apple-glass"]) plus a thin
    // integration sheet that wires Aivela's layout/classes to library tokens.
    for rel in [
        "vendor/puppertino/puppertino-desktop.scoped.css",
        "apple.css",
    ] {
        match fs::read_to_string(ui.join(rel)) {
            Ok(part) => {
                css.push_str("\n");
                css.push_str(&part);
            }
            Err(e) => println!("cargo:warning=cannot read ui/{rel}: {e}"),
        }
    }
    let mut js = String::new();
    for name in [
        "i18n.js", "core.js", "history.js", "settings.js", "onboarding.js", "modals.js", "events.js",
    ] {
        match fs::read_to_string(ui.join("js").join(name)) {
            Ok(part) => {
                js.push_str(&part);
                if !js.ends_with('\n') {
                    js.push('\n');
                }
            }
            Err(e) => println!("cargo:warning=cannot read ui/js/{name}: {e}"),
        }
    }
    let html = shell.replace("/*__APP_CSS__*/", &css).replace("//__APP_JS__", &js);
    if let Err(e) = fs::write(out.join("main.html"), html) {
        println!("cargo:warning=cannot write main.html: {e}");
    }
}

fn main() {
    println!("cargo:rerun-if-changed=ui/index.html");
    println!("cargo:rerun-if-changed=ui/app.css");
    println!("cargo:rerun-if-changed=ui/theme.css");
    println!("cargo:rerun-if-changed=ui/material.css");
    println!("cargo:rerun-if-changed=ui/apple.css");
    println!("cargo:rerun-if-changed=ui/confirm-apple.css");
    println!("cargo:rerun-if-changed=ui/vendor/puppertino/puppertino-desktop.scoped.css");
    println!("cargo:rerun-if-changed=ui/js/i18n.js");
    println!("cargo:rerun-if-changed=ui/js/core.js");
    println!("cargo:rerun-if-changed=ui/js/history.js");
    println!("cargo:rerun-if-changed=ui/js/settings.js");
    println!("cargo:rerun-if-changed=ui/js/onboarding.js");
    println!("cargo:rerun-if-changed=ui/js/modals.js");
    println!("cargo:rerun-if-changed=ui/js/events.js");
    println!("cargo:rerun-if-changed=ui/glass.css");
    println!("cargo:rerun-if-changed=ui-next/dist/floating.html");
    println!("cargo:rerun-if-changed=ui-next/dist/quick.html");
    println!("cargo:rerun-if-changed=ui-next/dist/center.html");
    println!("cargo:rerun-if-changed=ui-next/dist/preview.html");
    println!("cargo:rerun-if-changed=ui/confirm.html");
    println!("cargo:rerun-if-changed=ui/overlay.html");
    println!("cargo:rerun-if-changed=assets/icon-48.rgba");
    println!("cargo:rerun-if-changed=assets/icon-64.png");

    let Ok(out) = env::var("OUT_DIR") else { return };
    let out = PathBuf::from(out);
    build_main_html(&out);
    // target/<profile>/build/<crate>-<hash>/out
    let Some(build_dir) = out.parent().and_then(|p| p.parent()) else {
        return;
    };
    let Some(profile_dir) = build_dir.parent() else {
        return;
    };
    if let Some(dll) = find_dll(profile_dir, build_dir) {
        let dest = profile_dir.join("WebView2Loader.dll");
        if dll != dest {
            let _ = fs::copy(&dll, &dest);
        }
    }
}
