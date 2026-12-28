"""Loads the P4 F lab modules for the tests without touching sys.path.

The lab lives in ``packaging/p4_lab/`` (not an importable package). The tests
register it as a package object named ``p4lab`` whose ``__path__`` is that
directory; nothing on ``sys.path`` changes and no product module is shadowed
(``tests/p4_lab`` itself is imported by pytest as the package ``p4_lab``).
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LAB_DIR = REPO_ROOT / "packaging" / "p4_lab"
LAB_PACKAGE = "p4lab"
HISTORICAL_STAGE = Path.home() / "AppData" / "Local" / "Programs" / "Aivela-R1-Qualification"


def _load_lab_package() -> types.ModuleType:
    module = sys.modules.get(LAB_PACKAGE)
    if module is not None:
        return module
    # A bare package whose __path__ is the lab directory: submodule imports
    # resolve there, relative imports inside the lab work, sys.path is untouched.
    module = types.ModuleType(LAB_PACKAGE)
    module.__path__ = [str(LAB_DIR)]  # type: ignore[attr-defined]
    module.__package__ = LAB_PACKAGE
    module.__file__ = str(LAB_DIR / "run.py")
    sys.modules[LAB_PACKAGE] = module
    return module


def lab(name: str):
    """import packaging/p4_lab/<name>.py as p4lab.<name>."""
    _load_lab_package()
    return importlib.import_module(f"{LAB_PACKAGE}.{name}")


def run_cli(args: list[str], tmp_path: Path) -> tuple[int, dict, str, str]:
    """Run packaging/p4_lab/run.py in a child with the project interpreter."""
    out = tmp_path / "cli-out"
    done = subprocess.run([sys.executable, "-B", str(LAB_DIR / "run.py"), *args, "--out", str(out)],
                          capture_output=True, text=True, timeout=600, cwd=str(REPO_ROOT))
    evidence = {}
    index = out / "evidence.json"
    if index.is_file():
        entries = json.loads(index.read_text(encoding="utf-8"))
        evidence = entries[-1] if entries else {}
    return done.returncode, evidence, done.stdout, done.stderr


@pytest.fixture(scope="session")
def lab_modules():
    return {name: lab(name) for name in ("_p4lab", "inventory", "verify_stage", "probe", "plan_install")}


@pytest.fixture(scope="session")
def system_pe_sources():
    """Small real PE files from this Windows install, used to build fixture stages."""
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    base = Path(sys.base_prefix)
    sources = {"small_dll": system32 / "version.dll", "small_exe": system32 / "whoami.exe",
               "venv_launcher": Path(sys.executable), "python_dll": base / "python312.dll", "python_vcruntime": base / "vcruntime140.dll"}
    missing = [str(p) for p in sources.values() if not p.is_file()]
    if missing:
        pytest.skip(f"fixture PE sources missing: {missing}")
    return sources


PAGES = {
    "center.html": b"<!doctype html>\n<html><head><title>center</title></head><body data-page=\"center\">CENTER-PAGE</body></html>\n",
    "floating.html": b"<!doctype html>\n<html><head><title>floating</title></head><body>FLOATING-PAGE</body></html>\n",
    "quick.html": b"<!doctype html>\n<html><head><title>quick</title></head><body>QUICK-PAGE</body></html>\n",
    "confirm.html": b"<!doctype html>\n<html><head><title>confirm</title></head><body>CONFIRM-PAGE</body></html>\n",
}
PREVIEW_PAGE = b"<!doctype html>\n<html><head><title>preview</title></head><body>PREVIEW-TEST-PAGE</body></html>\n"


def build_fixture_stage(root: Path, sources: dict, *, exe_extra: bytes = b"") -> Path:
    """A small but structurally valid stage: real PE files, the official helper
    scripts, the four pages embedded in Aivela.exe (appended to a PE image).

    ``brain`` is a working venv layout (launcher copy + pyvenv.cfg + a .pth to
    the project's site-packages and ``src``) so the probe's Python layers run
    for real; ``resources/opencode.exe`` is a stand-in that exits at once.
    """
    install = REPO_ROOT / "packaging" / "release" / "install"
    stage = root / "stage"
    (stage / "brain" / "python").mkdir(parents=True)
    (stage / "brain" / "Lib" / "site-packages").mkdir(parents=True)
    (stage / "resources").mkdir()
    exe = sources["small_dll"].read_bytes() + b"".join(PAGES.values()) + exe_extra
    (stage / "Aivela.exe").write_bytes(exe)
    shutil.copy2(sources["small_dll"], stage / "WebView2Loader.dll")
    shutil.copy2(sources["small_exe"], stage / "resources" / "opencode.exe")
    shutil.copy2(sources["venv_launcher"], stage / "brain" / "python" / "python.exe")
    shutil.copy2(sources["python_dll"], stage / "brain" / "python" / "python312.dll")
    shutil.copy2(sources["python_vcruntime"], stage / "brain" / "python" / "vcruntime140.dll")
    shutil.copy2(sources["python_vcruntime"], stage / "brain" / "python" / "vcruntime140_1.dll")
    (stage / "brain" / "pyvenv.cfg").write_text(
        f"home = {Path(sys.base_prefix)}\ninclude-system-site-packages = false\nversion = 3.12.10\n", encoding="utf-8")
    # One .pth "import" line (path lines of a .pth are appended only after its import lines run):
    # the project's site-packages and src, then pywin32's directories, as its own .pth would add them.
    site = Path(sys.prefix) / "Lib" / "site-packages"
    (stage / "brain" / "Lib" / "site-packages" / "_fixture.pth").write_text(
        "import sys; sys.path[:0] = [" + ", ".join(repr(str(p)) for p in (site, REPO_ROOT / "src", site / "win32", site / "win32" / "lib", site / "pythonwin")) + "]\n"
        "import pywin32_bootstrap\n", encoding="utf-8")
    for name in ("check_loopback.py", "Install-Aivela.ps1", "Uninstall-Aivela.ps1", "Loopback-Aivela.ps1",
                 "Install.cmd", "Uninstall.cmd", "Check-Loopback.cmd"):
        shutil.copy2(install / name, stage / name)
    (stage / "VERSION.txt").write_text("0.2.0-dev-preview\nplatform=windows-x64\n", encoding="utf-8")
    return stage


def write_ui_source(root: Path, *, with_preview: bool = True) -> Path:
    """A flat directory with this round's four pages (and the preview test page)."""
    ui = root / "ui-source"
    ui.mkdir(parents=True)
    for name, content in PAGES.items():
        (ui / name).write_bytes(content)
    if with_preview:
        (ui / "preview.html").write_bytes(PREVIEW_PAGE)
    return ui
