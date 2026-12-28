#!/usr/bin/env python3
"""Build a self-contained portable Aivela folder for Windows x64.

The folder mirrors the installed layout so the app finds everything inside
its own tree (no external D:\\tools or manual environment variables):

    Aivela-win-x64/
      Aivela.exe           desktop app (GUI subsystem: no console window)
      WebView2Loader.dll, libunwind.dll, libwinpthread-1.dll, aivela.ico
      brain/python/        self-contained CPython + freefall/aivela packages
      resources/opencode.exe  the bundled agent engine
      README.txt

The app looks for `brain\\python\\python.exe` beside itself and for
`resources\\opencode.exe` (settings::discover_opencode), so double-clicking
Aivela.exe needs no launcher script and opens no terminal window.

Usage (from a checkout with a built release binary):
    python clients/windows-app/packaging/build-portable.py \
        --opencode D:\\tools\\opencode-1.19.6\\opencode.exe

Options exist for --python-home (defaults to the base CPython of the running
interpreter, e.g. uv's standalone CPython) and --mingw-bin (for gnullvm
builds). The brain dependencies are installed offline from uv's cache when
available; pass --online to let uv use the network.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
HERE = pathlib.Path(__file__).resolve().parent


def die(msg: str) -> "NoReturn":
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(2)


def copy_file(src: pathlib.Path, dst: pathlib.Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def copy_tree(src: pathlib.Path, dst: pathlib.Path) -> None:
    def ignore(dirpath, names):
        skip = {"__pycache__", ".pytest_cache"}
        return [n for n in names if n in skip]

    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)


def find_mingw_bin(explicit: str | None) -> pathlib.Path | None:
    candidates: list[pathlib.Path] = []
    if explicit:
        candidates.append(pathlib.Path(explicit))
    env = os.environ.get("MINGW_BIN") or os.environ.get("AIVELA_MINGW_BIN")
    if env:
        candidates.append(pathlib.Path(env))
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry:
            candidates.append(pathlib.Path(entry.strip('"')))
    candidates.append(pathlib.Path(r"D:\tools\llvm-mingw\llvm-mingw-20261215-ucrt-x86_64\bin"))
    for c in candidates:
        if (c / "libunwind.dll").is_file() and (c / "libwinpthread-1.dll").is_file():
            return c
    return None


def find_python_home(explicit: str | None) -> pathlib.Path:
    if explicit:
        p = pathlib.Path(explicit)
        if (p / "python.exe").is_file() and (p / "Lib").is_dir():
            return p
        die(f"--python-home is not a CPython directory with python.exe + Lib: {p}")
    base = pathlib.Path(sys.base_prefix)
    if (base / "python.exe").is_file() and (base / "Lib").is_dir():
        return base
    die("cannot find a standalone CPython: pass --python-home <dir with python.exe and Lib>")


def find_opencode(explicit: str | None) -> pathlib.Path:
    candidates: list[pathlib.Path] = []
    if explicit:
        candidates.append(pathlib.Path(explicit))
    env = os.environ.get("AIVELA_OPENCODE_SOURCE")
    if env:
        candidates.append(pathlib.Path(env))
    candidates += [
        ROOT / "resources" / "opencode.exe",
        pathlib.Path(r"D:\tools\opencode-1.19.6\opencode.exe"),
        pathlib.Path(r"C:\Users\wjx\AppData\Local\Programs\opencode\opencode.exe"),
    ]
    for c in candidates:
        if c.is_file() and c.stat().st_size > 0:
            return c
    die("OpenCode executable not found; pass --opencode <path to opencode.exe> or set AIVELA_OPENCODE_SOURCE")


def run(cmd: list[str], *, cwd: pathlib.Path | None = None) -> None:
    print("+", " ".join(str(c) for c in cmd))
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None)
    if r.returncode != 0:
        die(f"command failed ({r.returncode}): {cmd[0]}")


def install_brain(python: pathlib.Path, project: pathlib.Path, offline: bool) -> None:
    uv = shutil.which("uv")
    if uv:
        # The standalone CPython copied into brain/python is marked
        # externally managed by uv; --break-system-packages is the supported
        # switch for installing into that private copy (it is not a system
        # interpreter on the user's PATH). Build isolation uses uv's cache when
        # --offline is set (setuptools is a build requirement).
        cmd = [uv, "pip", "install", "--python", str(python), "--system", "--break-system-packages"]
        if offline:
            cmd.append("--offline")
        # browser: managed Playwright adapter; visual: optional local RapidOCR
        # fallback (default-off in settings; small PP-OCRv4 ONNX models).
        cmd.append(f"{project}[browser,visual]")
        run(cmd, cwd=project)
        return
    # Fallback: pip from the bundled interpreter (needs network or a wheelhouse).
    cmd = [str(python), "-I", "-m", "pip", "install", "--break-system-packages", f"{project}[browser,visual]"]
    run(cmd, cwd=project)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(HERE / "out"))
    ap.add_argument("--product", default="Aivela")
    ap.add_argument("--version", default="0.2.0")
    ap.add_argument("--channel", default="dev-preview", choices=["dev-preview", "rc", "stable"])
    ap.add_argument("--release-dir", default=str(ROOT / "clients" / "target" / "release"))
    ap.add_argument("--opencode", default=None)
    ap.add_argument("--python-home", default=None)
    ap.add_argument("--mingw-bin", default=None)
    ap.add_argument("--online", action="store_true", help="allow uv/pip network access for brain deps")
    ap.add_argument("--skip-brain-install", action="store_true")
    args = ap.parse_args()

    release = pathlib.Path(args.release_dir)
    exe = release / "aivela.exe"
    if not exe.is_file():
        die(f"missing {exe}; build it first: cargo build --release -p freefall-app --bin aivela")
    webview = release / "WebView2Loader.dll"
    if not webview.is_file():
        webview = release / "WebView2Loader.dll"
        if not webview.is_file():
            die(f"missing WebView2Loader.dll in {release}")

    opencode = find_opencode(args.opencode)
    python_home = find_python_home(args.python_home)
    mingw = find_mingw_bin(args.mingw_bin)
    if mingw is None:
        # MSVC builds do not need the gnullvm runtime DLLs, but this checkout
        # is normally built with llvm-mingw; fail loudly rather than ship a
        # binary that cannot start on a clean Windows.
        if "llvm-mingw" in os.environ.get("RUSTUP_TOOLCHAIN", "").lower() or (exe.read_bytes()[:2] == b"MZ"):
            print("warning: libunwind.dll/libwinpthread-1.dll not found; gnullvm builds need them beside aivela.exe")

    out_root = pathlib.Path(args.out)
    stage = out_root / f"{args.product}-win-x64"
    if stage.exists():
        print(f"removing old stage {stage}")
        shutil.rmtree(stage)
    brain_dir = stage / "brain" / "python"
    res_dir = stage / "resources"
    for d in (stage, res_dir, brain_dir.parent):
        d.mkdir(parents=True, exist_ok=True)

    print("1/5 binaries")
    copy_file(exe, stage / "Aivela.exe")
    copy_file(webview, stage / "WebView2Loader.dll")
    if mingw is not None:
        for dll in ("libunwind.dll", "libwinpthread-1.dll"):
            copy_file(mingw / dll, stage / dll)
    icons = ROOT / "clients" / "windows-app" / "assets"
    for ico in ("aivela.ico", "freefall.ico"):
        if (icons / ico).is_file():
            copy_file(icons / ico, stage / ico)

    print("2/5 bundled OpenCode")
    copy_file(opencode, res_dir / "opencode.exe")

    print("3/5 bundled brain (CPython + freefall/aivela)")
    copy_tree(python_home, brain_dir)
    brain_py = brain_dir / "python.exe"
    if not brain_py.is_file():
        die(f"copied python has no python.exe: {brain_py}")
    if not args.skip_brain_install:
        install_brain(brain_py, ROOT, offline=not args.online)
    check = subprocess.run(
        [
            str(brain_py),
            "-I",
            "-B",
            "-c",
            "import freefall, aivela, aivela.integration.production, aivela.integration.mcp_server; "
            "print('brain ok:', freefall.__file__, aivela.__file__)",
        ],
        capture_output=True,
        text=True,
    )
    print(check.stdout.strip() or check.stderr.strip())
    if check.returncode != 0:
        die("the bundled brain cannot import freefall/aivela")

    print("4/5 launcher + README + install scripts")
    channel_tag = args.version if args.channel == "stable" else f"{args.version}-{args.channel}"
    (stage / "VERSION.txt").write_text(
        channel_tag + "\n"
        + f"platform=windows-x64\nchannel={args.channel}\n"
        + "signed=false\nwebview2_runtime_required=true\n",
        encoding="utf-8",
    )
    for extra in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        src = ROOT / extra
        if src.is_file():
            copy_file(src, stage / extra)
    install_src = ROOT / "packaging" / "release" / "install"
    for name in ("Install.cmd", "Install-Aivela.ps1", "Uninstall.cmd", "Uninstall-Aivela.ps1",
                 "Check-Loopback.cmd", "check_loopback.py", "Loopback-Aivela.ps1"):
        if (install_src / name).is_file():
            copy_file(install_src / name, stage / name)
    (stage / "README.txt").write_text(
        f"{args.product} {channel_tag} for Windows x64 - developer preview (unsigned)\n"
        "\n"
        "Two ways to start:\n"
        "  Install.cmd              per-user install to %LOCALAPPDATA%\\Programs\\Aivela\n"
        "                           (copies files, creates Start Menu/Desktop shortcuts,\n"
        "                           registers an HKCU uninstall entry; no admin needed)\n"
        "  Aivela.exe               double-click to run directly from this folder\n"
        "                           (GUI app, no console window)\n"
        "\n"
        "The app is self-contained in this folder:\n"
        "  Aivela.exe               desktop app\n"
        "  brain\\python\\           local Python brain runtime and packages\n"
        "  resources\\opencode.exe  bundled agent engine (detected automatically)\n"
        "  Check-Loopback.cmd      test both local listeners without changing firewall settings\n"
        "\n"
        "Requirements: Windows 10 / 11 x64 and Microsoft Edge WebView2 Runtime.\n"
        "This build is unsigned. Windows SmartScreen may warn on first launch.\n"
        "No app API key or model provider key is bundled. Configure your own key in\n"
        "Settings, or configure the bundled agent engine.\n"
        "\n"
        "Settings and keys are stored per user in %APPDATA%\\Aivela and Windows\n"
        "Credential Manager; they are not part of this folder.\n"
        "Live voice: Settings -> Voice -> Live voice provider (Gemini Live,\n"
        "OpenAI Realtime or Qwen Omni), plus the matching API key.\n"
        "Visual fallback (local OCR): Settings -> Advanced -> Visual fallback,\n"
        "off by default; bundled PP-OCRv4 models run locally, no image upload.\n"
        "Browser domains: Settings -> Advanced -> Authorized browser domains.\n"
        "Uninstall: run Uninstall.cmd in the install folder, or Windows Settings -> Apps.\n"
        "Settings and credentials are kept on uninstall.\n"
        "License: MIT (see LICENSE); third-party notices in THIRD_PARTY_NOTICES.md.\n",
        encoding="utf-8",
    )
    print(f"portable folder: {stage}")
    for child in sorted(stage.iterdir()):
        print(" ", child.name)
    return 0


if __name__ == "__main__":
    # Python 3.11+: NoReturn import only used in annotations; keep the script
    # importable without typing_extensions.
    from typing import NoReturn  # noqa: F401
    sys.exit(main())
