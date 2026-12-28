"""Deterministic speech-time anchors and in-flight control checks."""

import asyncio
import random

import pytest

from freefall.computer_use.context import ContextProjection
from test_computer_use_v2 import ctx, gateway, run
from test_v3_context_fence import _obs


@pytest.mark.parametrize("seed", range(100))
def test_dynamic_anchor(seed):
    rng = random.Random(seed)
    p = ContextProjection()
    source = rng.choice(["focus", "selection", "pointer"])
    p.update(_obs("target", source=source))
    anchor = p.capture_anchor(now_ms=1100, window_id="win_001")
    kind = rng.choice(["revision", "doc", "nav", "missing", "visible", "unchanged"])
    if kind == "missing":
        p.remove("target", "gone")
    else:
        delta = {"revision": {"rev": 2}, "doc": {"doc": "another"},
                 "nav": {"nav": "refresh"}, "visible": {"visible": False}}.get(kind, {})
        p.update(_obs("target", at=1200, source=source, **delta))
    p.update(_obs("distractor", source="pointer", at=1300))
    answer = p.resolve("这个", anchor=anchor, now_ms=rng.randint(1400, 2500))
    if kind == "unchanged":
        assert answer.chosen["entity_id"] == "target"
    else:
        assert answer.chosen is None, (source, kind, answer)


def test_cleared_annotation_is_not_replaced_by_an_old_anchor_or_pointer():
    p = ContextProjection()
    p.update(_obs("field", source="pointer"))
    anchor = p.capture_anchor(now_ms=1100, window_id="win_001",
                              annotations=[{"entity_id": "field", "seq": 1}])
    assert not p.resolve("刚才标出的那个", now_ms=1200, anchor=anchor, annotations=[]).chosen


def test_window_and_writer_lifetime():
    async def go():
        gw, driver = gateway()
        await gw.observe(ctx(), window_id="win_001")
        stamp = gw.capture_target("win_001")
        assert stamp and gw.target_matches(stamp)
        gw.env.windows["win_001"].state_revision += 1
        assert not gw.target_matches(stamp)
        assert not gw.writer_in_flight("A")
        with pytest.raises(asyncio.CancelledError):
            async with gw._action_guard("A", [], physical=True):
                assert gw.writer_in_flight("A") and not gw.writer_in_flight("B")
                raise asyncio.CancelledError()
        assert not gw.writer_in_flight("A")
        await gw.close()
    run(go())
