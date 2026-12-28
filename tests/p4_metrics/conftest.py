"""Loads the E-group modules for tests without touching sys.path or product modules.

The tool lives in ``scripts/acceptance/p4_metrics/`` (not an importable package).
The tests register it as a package object named ``p4metrics`` whose ``__path__``
is that directory; nothing on sys.path changes and no product module is shadowed.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = REPO_ROOT / "scripts" / "acceptance" / "p4_metrics"
PACKAGE = "p4metrics"


def _load_package() -> types.ModuleType:
    module = sys.modules.get(PACKAGE)
    if module is not None:
        return module
    module = types.ModuleType(PACKAGE)
    module.__path__ = [str(SCRIPT_DIR)]
    module.__package__ = PACKAGE
    module.__file__ = str(SCRIPT_DIR / "__init__.py")
    sys.modules[PACKAGE] = module
    for name in ("schema", "timeline", "report", "resources", "run"):
        importlib.import_module("%s.%s" % (PACKAGE, name))
    return module


def _load_fixtures() -> types.ModuleType:
    name = "p4m_fixtures"
    module = sys.modules.get(name)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("fixtures.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def p4m():
    _load_package()
    ns = types.SimpleNamespace()
    for name in ("schema", "timeline", "report", "resources", "run"):
        setattr(ns, name, importlib.import_module("%s.%s" % (PACKAGE, name)))
    return ns


@pytest.fixture(scope="session")
def fx():
    return _load_fixtures()


@pytest.fixture()
def cli():
    def run_cli(args: list[str], cwd: Path | None = None) -> tuple[int, dict, str, str]:
        proc = subprocess.run(
            [sys.executable, "-B", "run.py", *args],
            cwd=str(cwd or SCRIPT_DIR),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        payload = None
        try:
            payload = json.loads(proc.stdout)
        except Exception:
            payload = None
        return proc.returncode, payload, proc.stdout, proc.stderr
    return run_cli