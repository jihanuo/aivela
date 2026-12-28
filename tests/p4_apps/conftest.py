"""P4 D-group pytest configuration (own directory only; no shared parent edits)."""
from __future__ import annotations

import pytest

from p4_apps_testutil import APPS, cli_env, new_run_id, oo, run_cli  # noqa: F401


@pytest.fixture
def cli(tmp_path):
    env = cli_env(tmp_path)
    return lambda *args, timeout=120: run_cli(env, *args, timeout=timeout)


@pytest.fixture
def env_for_cli(tmp_path):
    return cli_env(tmp_path)