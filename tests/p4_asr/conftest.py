"""Shared fixtures for the P4.1 producer-B tests (L1: synthetic PCM, contract double).

pytest-asyncio is not installed in this venv, so async scenarios run through
``asyncio.run`` inside synchronous tests, like the existing V3 tests do.
Helper modules are imported through pytest's default (prepend) import mode,
the same way ``tests/aivela/opencode_fakes.py`` is imported; sys.path is not
touched here.
"""

from __future__ import annotations

import asyncio

import pytest

from aivela.p4_asr import AsrEngine, ContractDecoder, EventSink

from p4_asr_samples import RATE, Scenario  # noqa: E402 - resolved by pytest's prepend import mode


def run(coro):
    return asyncio.run(coro)


async def until(predicate, *, timeout: float = 3.0):
    """Wait (bounded) for a worker-thread result to reach the loop. Never a bare sleep(0)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met within %.1fs" % timeout)
        await asyncio.sleep(0.005)


async def make_engine(scripts=(), *, by_key=None, sink=None, config=None):
    engine = AsrEngine(ContractDecoder(scripts, by_key=by_key), config=config, sink=sink)
    await engine.warmup()
    return engine


@pytest.fixture
def sink():
    return EventSink("r-test")


@pytest.fixture
def engine_factory():
    """Await inside the test's event loop: ``eng = await engine_factory([...])``.

    Builds warmed engines on the contract double; every engine is closed at teardown.
    """
    made = []

    async def factory(scripts=(), *, by_key=None, sink=None, config=None):
        eng = await make_engine(scripts, by_key=by_key, sink=sink, config=config)
        made.append(eng)
        return eng

    yield factory
    for eng in made:
        run(eng.close())


@pytest.fixture
def speech():
    from p4_asr_samples import speech_like

    return speech_like


@pytest.fixture
def scenario_pcm():
    def make(name: str) -> Scenario:
        from p4_asr_samples import scenario

        return scenario(name)
    return make


__all__ = ["run", "until", "make_engine", "RATE", "Scenario"]
