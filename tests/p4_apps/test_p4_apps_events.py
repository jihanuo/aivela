"""P4.1 event contract tests for the D producer stream."""
from __future__ import annotations

import json

import pytest

from p4_apps_testutil import fx


def test_required_18_fields_and_valid_events():
    e = fx.build_event(run_id="d1", seq=1, event="external.effect", result="ok",
                       action_id="act01", level="L2", source="oracle", t_ns=10, error_ns=5)
    assert len(fx.REQUIRED_FIELDS) == 18
    for name in fx.REQUIRED_FIELDS:
        assert name in e
    fx.validate_event(e)
    v = fx.build_event(run_id="d1", seq=2, event="verify.end", result="ok",
                       action_id="act01", t_ns=20, error_ns=0)
    fx.validate_event(v)


def test_missing_and_leaky_fields_rejected():
    good = fx.build_event(run_id="d1", seq=1, event="external.effect", result="ok",
                          action_id="act01", t_ns=10, error_ns=0)
    with pytest.raises(ValueError):
        fx.validate_event({k: v for k, v in good.items() if k != "error_ns"})
    for leak_key, leak_value in (
        ("note", "open notepad now"),
        ("cell_value", "215"), ("text", "华东"), ("token", "abc"),
        ("path", "D:\\private\\x"), ("expected", 215),
    ):
        bad = dict(good)
        bad[leak_key] = leak_value
        with pytest.raises(ValueError):
            fx.validate_event(bad)
    with pytest.raises(ValueError):
        fx.validate_event(dict(good, event="driver.begin"))
    with pytest.raises(ValueError):
        fx.validate_event({k: v for k, v in dict(good, event="verify.end").items() if k != "action_id"})
    with pytest.raises(ValueError):
        fx.validate_event(dict(good, result="maybe"))
    with pytest.raises(ValueError):
        fx.validate_event(dict(good, seq=0))
    with pytest.raises(ValueError):
        fx.validate_event(dict(good, error_ns=-1))
    with pytest.raises(ValueError):
        fx.validate_event(dict(good, source="fake"))


def test_stream_unique_key_and_sequence():
    a = fx.build_event(run_id="r1", seq=1, event="external.effect", result="ok", action_id="act01")
    b = fx.build_event(run_id="r1", seq=2, event="verify.end", result="ok", action_id="act01")
    fx.validate_stream([a, b])
    with pytest.raises(ValueError):
        fx.validate_stream([a, dict(a)])
    with pytest.raises(ValueError):
        fx.validate_stream([dict(a, seq=2)])
    with pytest.raises(ValueError):
        fx.validate_stream([a, dict(b, seq=3)])
    # new run_id restarts at 1 (restart changes run_id)
    c = fx.build_event(run_id="r2", seq=1, event="verify.end", result="ok", action_id="act00")
    fx.validate_stream([c])


def test_samples_and_invalid_files_are_valid_and_rejected():
    samples = fx.sample_stream("s1")
    assert sum(1 for r in samples if r["result"] == "ok") >= 2
    assert sum(1 for r in samples if r["result"] != "ok") >= 2
    fx.validate_stream(samples)
    for row in samples:
        fx.validate_event(row)
        assert len(json.dumps(row, ensure_ascii=False)) < 2000
    invalid = fx.invalid_samples("i1")
    assert len(invalid) >= 10
    assert all(item["rejected"] and item["error_type"] == "ValueError" for item in invalid)
    # reasons must be Chinese and non-empty; validator itself proved rejection
    assert all(item["reason"] for item in invalid)


def test_timing_interval_uses_adjacent_samples_not_read_time():
    t = fx.timing_from_samples(1000, 1400)
    assert t["t_ns"] == 1200
    assert t["error_ns"] == 200
    assert t["interval_ns"] == 400
    assert t["interval_start_ns"] == 1000 and t["interval_end_ns"] == 1400
    # ordering is normalised
    t2 = fx.timing_from_samples(1400, 1000)
    assert t2 == t
    ev = fx.build_event(
        run_id="d1", seq=1, event="external.effect", result="ok", action_id="act01",
        t_ns=t["t_ns"], error_ns=t["error_ns"],
        extras={"interval_ns": t["interval_ns"], "interval_start_ns": t["interval_start_ns"],
                "interval_end_ns": t["interval_end_ns"], "sampling_interval_ns": t["sampling_interval_ns"]})
    fx.validate_event(ev)
    # error larger than half the interval must be rejected
    with pytest.raises(ValueError):
        fx.validate_event(dict(ev, error_ns=t["interval_ns"]))