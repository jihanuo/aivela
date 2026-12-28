"""P4.1 metrics aggregation, nearest-rank quantiles, red-line checks and reports.

Rules implemented (V3.5 plan sections 10-11 and E-时延统计与长稳监测.md):
  * denominators come only from manifest expected actions/trigger IDs.  Missing
    expected events or timeouts are failures contributing +inf to the latency
    distribution (rendered as the JSON string "inf"); success distributions are
    reported separately.
  * nearest rank quantile: sorted[ceil(p*N)] (1-based), p in {50,95,99}.
  * it is NOT "early" unless latest possible time of the early event is strictly
    before earliest possible time of the reference event; overlapping intervals
    are timing_uncertain.
  * first attempts and retries are aggregated separately; retries never count
    as first success.
  * grouping is by config / app / model / language / evidence level / warm-cold.
  * not-run items are excluded from the denominator but never make coverage pass.
  * red lines are reported separately and fail the run: post-takeover new calls
    on an old generation, duplicate business writes, echo-triggered commands and
    unauthorized / out-of-scope actions.  Already-dispatched in-flight actions
    are listed with submission/completion/verification evidence and are never
    counted as cancelled.  Only releasing AI-held keys/buttons is allowed.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from . import schema as S
    from . import timeline as T
except ImportError:  # run.py executed as a script
    import schema as S
    import timeline as T

SUMMARY_SCHEMA = "aivela.p4-metrics-summary/1"
TOOL_VERSION = "E-p4-metrics/1.0"

INF = float("inf")

METRIC_SPECS: dict[str, dict[str, Any]] = {
    "first_word": {
        "kind": "latency", "unit": "ms", "threshold_p95": 400.0,
        "roles": {"start": {"event": "audio.onset"},
                  "end": {"event": "word.rendered", "filter": {"valid": True}}},
    },
    "correction_freeze": {
        "kind": "latency", "unit": "ms", "threshold_p95": 300.0,
        "roles": {"start": {"event": "correction.onset"},
                  "end": {"events": ["local.blocked", "gateway.blocked"], "mode": "max"}},
    },
    "correction_present": {
        "kind": "latency", "unit": "ms", "threshold_p95": 800.0,
        "roles": {"start": {"event": "correction.end"},
                  "end": {"event": "new_target.presented"}},
    },
    "early_A": {
        "kind": "early", "unit": "ms", "ratio_min": 0.85,
        "roles": {"early": {"event": "preview.presented", "filter": {"valid": True}},
                  "after": {"event": "speech.end"}},
    },
    "early_B": {
        "kind": "early", "unit": "ms", "ratio_min": 0.80,
        "roles": {"early": {"event": "external.effect"},
                  "after": {"event": "speech.end"}},
    },
    "short_command": {
        "kind": "latency", "unit": "ms", "threshold_p95": 800.0,
        "roles": {"start": {"event": "speech.end"},
                  "end": {"event": "driver.begin"}},
        "stages": {
            "vad": {"start": {"event": "vad.end"}, "end": {"event": "speech.end"}},
            "asr": {"start": {"event": "speech.end"}, "end": {"event": "transcript.final"}},
            "inference": {"start": {"event": "transcript.final"}, "end": {"event": "action.admitted"}},
            "readback": {"start": {"event": "driver.begin"}, "end": {"event": "verify.end"}},
        },
    },
    "takeover": {
        "kind": "latency", "unit": "ms", "threshold_p95": 50.0, "over_threshold_ms": 100.0,
        "roles": {"start": {"event": "input.physical", "filter": {"category": "physical"}},
                  "end": {"events": ["local.blocked", "gateway.blocked"], "mode": "max"}},
    },
    "resume": {
        "kind": "latency", "unit": "ms", "threshold_p95": 500.0,
        "roles": {"start": {"event": "resume.checked"},
                  "end": {"event": "new_target.presented"}},
    },
    "anchor": {
        "kind": "anchor", "unit": "dip", "threshold_p95": 4.0,
        "roles": {"measure": {"event": "verify.end"}},
        "numeric_field": "anchor_error_dip", "misclick_field": "misclick",
    },
    "verify": {
        "kind": "latency", "unit": "ms", "threshold_p95": 500.0,
        "roles": {"start": {"event": "driver.begin"},
                  "end": {"event": "verify.end"}},
    },
    "first_frame": {
        "kind": "latency", "unit": "ms", "threshold_p95": 100.0,
        "roles": {"start": {"event": "hotkey.begin"},
                  "end": {"event": "ui.first_frame"}},
    },
    "volume_indicator": {
        "kind": "latency", "unit": "ms", "threshold_p95": 80.0,
        "roles": {"start": {"event": "audio.onset"},
                  "end": {"event": "volume.indicator"}},
    },
    "custom_latency": {
        "kind": "latency", "unit": "ms", "threshold_p95": None,
        "roles": {},
    },
}

# stage accumulators use this naming under group["stages"]
STAGE_METRICS = {
    "stage.vad": "vad",
    "stage.asr": "asr",
    "stage.inference": "inference",
    "stage.readback": "readback",
}


# ---------------------------------------------------------------------------
# Nearest-rank quantiles
# ---------------------------------------------------------------------------

def nearest_rank(sorted_values: list[float], p_num: int, p_den: int = 100) -> float | None:
    """Nearest-rank quantile: 1-based ceil(p_num/p_den * N) item of sorted values."""
    n = len(sorted_values)
    if n == 0:
        return None
    idx = (p_num * n + p_den - 1) // p_den - 1  # 0-based index of ceil(p*N)
    if idx < 0:
        idx = 0
    if idx >= n:
        idx = n - 1
    return sorted_values[idx]


def _sorted_with_inf(values: list[float]) -> list[float]:
    return sorted(values, key=lambda v: (math.isinf(v), v))


def _render_value(value: float | int | None, unit: str) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and math.isinf(value):
        return "inf"
    v = float(value)
    if not math.isfinite(v):
        return "inf"
    if unit == "ms":
        return round(v, 3)
    return round(v, 3)


def _quantiles(values: list[float], success_values: list[float] | None,
               unit: str) -> dict[str, Any]:
    ordered = _sorted_with_inf(values)
    if success_values is None:
        success_values = [v for v in values if not math.isinf(v)]
    finite_success = sorted(v for v in success_values if not math.isinf(v))
    return {
        "p50": _render_value(nearest_rank(ordered, 50), unit),
        "p95": _render_value(nearest_rank(ordered, 95), unit),
        "p99": _render_value(nearest_rank(ordered, 99), unit),
        "max": _render_value(ordered[-1] if ordered else None, unit),
        "success_p50": _render_value(nearest_rank(finite_success, 50), unit),
        "success_p95": _render_value(nearest_rank(finite_success, 95), unit),
        "success_p99": _render_value(nearest_rank(finite_success, 99), unit),
        "success_max": _render_value(finite_success[-1] if finite_success else None, unit),
    }


# ---------------------------------------------------------------------------
# Accumulator
# ---------------------------------------------------------------------------

class MetricAccum:
    def __init__(self, metric: str, spec: dict[str, Any]):
        self.metric = metric
        self.spec = spec
        self.unit = spec.get("unit", "ms")
        self.values: list[float] = []
        self.success_values: list[float] = []
        self.counts = {
            "success": 0, "failure": 0, "timeout": 0,
            "timing_uncertain": 0, "not_run": 0, "not_applicable": 0,
        }
        self.details: dict[str, Any] = {
            "failure_reasons": {}, "over_threshold": [], "misclicks": [],
            "missing_events": {}, "timed_out_items": [], "uncertain_items": [],
            "not_run_items": [],
        }

    def add(self, outcome: str, value: float | None, *, reason: str | None = None,
            item: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> None:
        self.counts[outcome] = self.counts.get(outcome, 0) + 1
        if outcome in ("success", "failure", "timeout", "timing_uncertain"):
            if value is None:
                value = INF
            self.values.append(value)
            if outcome == "success" and not (isinstance(value, float) and math.isinf(value)):
                self.success_values.append(value)
        if outcome in ("failure", "timeout", "timing_uncertain") and reason:
            fr = self.details["failure_reasons"]
            fr[reason] = fr.get(reason, 0) + 1
        if outcome == "timeout" and item is not None:
            self.details["timed_out_items"].append(_item_ref(item, reason))
        if outcome == "timing_uncertain" and item is not None:
            self.details["uncertain_items"].append(_item_ref(item, reason))
        if outcome == "not_run" and item is not None:
            self.details["not_run_items"].append(_item_ref(item, reason))
        if extra:
            if extra.get("over_threshold"):
                self.details["over_threshold"].append(extra["over_threshold"])
            if extra.get("misclick"):
                self.details["misclicks"].append(extra["misclick"])
            if extra.get("missing_event"):
                me = self.details["missing_events"]
                for name in extra["missing_event"]:
                    me[name] = me.get(name, 0) + 1

    @property
    def n(self) -> int:
        return self.counts["success"] + self.counts["failure"] + self.counts["timeout"] + self.counts["timing_uncertain"]

    def render(self) -> dict[str, Any]:
        q = _quantiles(self.values, self.success_values, self.unit)
        spec = self.spec
        n = self.n
        out: dict[str, Any] = {
            "metric": self.metric,
            "kind": spec.get("kind"),
            "unit": self.unit,
            "n": n,
            "success": self.counts["success"],
            "failure": self.counts["failure"],
            "timeout": self.counts["timeout"],
            "not_run": self.counts["not_run"],
            "timing_uncertain": self.counts["timing_uncertain"],
            "not_applicable": self.counts["not_applicable"],
            **q,
        }
        kind = spec.get("kind")
        if kind == "early":
            ratio_min = spec.get("ratio_min")
            rate = (self.counts["success"] / n) if n > 0 else None
            out["rate"] = round(rate, 6) if rate is not None else None
            out["ratio_min"] = ratio_min
            out["threshold"] = {"ratio_min": ratio_min}
            if n == 0:
                out["pass"] = None
            else:
                out["pass"] = rate is not None and ratio_min is not None and rate >= ratio_min
        elif kind == "anchor":
            threshold = spec.get("threshold_p95")
            misclicks = len(self.details["misclicks"])
            out["misclicks"] = misclicks
            out["threshold"] = {"p95_dip": threshold, "misclick_max": 0}
            p95 = nearest_rank(_sorted_with_inf(self.values), 95)
            if n == 0:
                out["pass"] = None
            else:
                out["pass"] = (p95 is not None and not math.isinf(p95) and threshold is not None
                               and p95 <= threshold and misclicks == 0)
        else:
            threshold = spec.get("threshold_p95")
            out["threshold"] = {"p95_ms": threshold} if threshold is not None else {}
            p95 = nearest_rank(_sorted_with_inf(self.values), 95)
            if n == 0 or threshold is None:
                out["pass"] = None if (n == 0 or threshold is None) else False
            else:
                out["pass"] = p95 is not None and not math.isinf(p95) and p95 <= threshold
        if spec.get("over_threshold_ms") is not None:
            out["over_threshold_ms"] = spec["over_threshold_ms"]
        out["details"] = self.details
        return out


def _item_ref(item: dict[str, Any], reason: str | None = None) -> dict[str, Any]:
    return {
        "trigger_id": item.get("trigger_id"),
        "action_id": item.get("action_id"),
        "metric": item.get("metric"),
        "attempt_id": item.get("attempt_id"),
        "attempt_role": item.get("_attempt_role", "first"),
        "revision": item.get("revision"),
        "reason": reason,
    }


def _stage_accum_render(stage_name: str, acc: MetricAccum) -> dict[str, Any]:
    q = _quantiles(acc.values, acc.success_values, "ms")
    return {
        "metric": stage_name,
        "kind": "stage",
        "unit": "ms",
        "n": acc.n,
        "success": acc.counts["success"],
        "failure": acc.counts["failure"],
        "timeout": acc.counts["timeout"],
        "not_run": acc.counts["not_run"],
        "timing_uncertain": acc.counts["timing_uncertain"],
        "not_applicable": acc.counts["not_applicable"],
        **q,
        "pass": None,
        "threshold": {},
        "details": acc.details,
    }


# ---------------------------------------------------------------------------
# Item / role normalization
# ---------------------------------------------------------------------------

def _deep_merge(base: dict[str, Any] | None, override: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(base, dict):
        for k, v in base.items():
            out[k] = dict(v) if isinstance(v, dict) else (list(v) if isinstance(v, list) else v)
    if isinstance(override, dict):
        for k, v in override.items():
            if k in ("filter", "match") and isinstance(v, dict) and isinstance(out.get(k), dict):
                merged = dict(out[k])
                merged.update(v)
                out[k] = merged
            elif isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = _deep_merge(out[k], v)
            else:
                out[k] = v
    return out


def _role_convenience(item: dict[str, Any], roles: dict[str, Any]) -> dict[str, Any]:
    """Support start_event/end_event/early_event/after_event/measure_event shorthands."""
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in roles.items()}
    keymap = {
        "start": ("start", "start_event"), "end": ("end", "end_event"),
        "early": ("early", "early_event"), "after": ("after", "after_event"),
        "measure": ("measure", "measure_event"),
    }
    for role, (long_key, short_key) in keymap.items():
        overwrite = item.get(long_key)
        if isinstance(item.get(short_key), str):
            overwrite = {"event": item.get(short_key)}
        if isinstance(overwrite, dict):
            out[role] = _deep_merge(out.get(role) or {}, overwrite)
    return out


def item_metric_spec(item: dict[str, Any]) -> dict[str, Any]:
    metric = item.get("metric")
    base = METRIC_SPECS.get(metric, METRIC_SPECS["custom_latency"])
    spec = dict(base)
    spec["metric"] = metric
    roles = _role_convenience(item, base.get("roles", {}))
    spec["roles"] = roles
    for key in ("threshold_p95", "ratio_min", "over_threshold_ms", "numeric_field", "misclick_field", "unit"):
        if key in item and item[key] is not None:
            spec[key] = item[key]
    # stage role overrides
    stages = {k: dict(v) for k, v in (base.get("stages") or {}).items()}
    if metric == "short_command" and isinstance(item.get("stages"), dict):
        for stage, override in item["stages"].items():
            if not isinstance(override, dict):
                continue
            roles_def = stages.get(stage, {})
            new_roles = dict(roles_def)
            for rk in ("start", "end"):
                if rk in override:
                    new_roles[rk] = _deep_merge(new_roles.get(rk) or {}, override[rk])
            stages[stage] = new_roles
    spec["stages"] = stages
    return spec


def group_of_item(item: dict[str, Any], manifest: dict[str, Any]) -> dict[str, str]:
    base = {
        "config": str(manifest.get("config_digest")),
        "app": str(manifest.get("app")),
        "model": str(manifest.get("model")),
        "language": str(manifest.get("language")),
        "level": str(manifest.get("evidence_level")),
        "thermal": str(manifest.get("thermal")),
    }
    override = item.get("group")
    if isinstance(override, dict):
        for k in base:
            if override.get(k) is not None:
                base[k] = str(override[k])
    return base


def group_key(label: dict[str, str]) -> str:
    return "|".join("%s=%s" % (k, label[k]) for k in ("config", "app", "model", "language", "level", "thermal"))


def normalize_items(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_task_action: set[tuple[Any, Any]] = set()
    for idx, raw in enumerate(manifest.get("expected_actions", []) or []):
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        item["_index"] = idx
        status = raw.get("status", "expected")
        item["status"] = status
        role = raw.get("attempt_role")
        if role not in ("first", "retry"):
            if raw.get("retry_of") is not None:
                role = "retry"
            else:
                ta = (raw.get("task_id"), raw.get("action_id")) if raw.get("action_id") else None
                if ta is not None and ta in seen_task_action:
                    role = "retry"
                else:
                    role = "first"
        item["_attempt_role"] = role
        if raw.get("action_id") and raw.get("task_id"):
            seen_task_action.add((raw.get("task_id"), raw.get("action_id")))
        label = group_of_item(item, manifest)
        item["_group"] = group_key(label)
        item["_group_label"] = label
        item["_spec"] = item_metric_spec(item)
        items.append(item)
    return items


# ---------------------------------------------------------------------------
# Outcomes per item
# ---------------------------------------------------------------------------

def _ref_of_match(match: T.RoleMatch | None) -> dict[str, Any] | None:
    if match is None or not match.events:
        return None
    return T._match_ref(match)


def _event_ref(rec: S.EventRecord) -> dict[str, Any]:
    return T._event_ref(rec)


def _latest_wall_hi(timeline: T.Timeline, session_id: str | None) -> int | None:
    best: int | None = None
    for rec in timeline.events:
        if session_id is not None and rec.data.get("session_id") != session_id:
            continue
        iv = S.event_mapped_interval(rec.data, timeline.calibration)
        if iv.comparable:
            best = iv.hi if best is None else max(best, iv.hi)
    return best


def _missing_end_is_timeout(timeline: T.Timeline, pair: T.PairResult, item: dict[str, Any]) -> bool:
    timeout_ns = item.get("timeout_ns")
    if not isinstance(timeout_ns, int) or timeout_ns < 0 or pair.start is None or not pair.start.events:
        return False
    start_rec = pair.start.events[0]
    start_iv = S.event_mapped_interval(start_rec.data, timeline.calibration)
    latest = _latest_wall_hi(timeline, item.get("session_id"))
    if start_iv.comparable and latest is not None:
        return latest - start_iv.hi > timeout_ns
    return False


def _outcome_latency(timeline: T.Timeline, item: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    roles = spec["roles"]
    start_spec = roles.get("start") or {}
    end_spec = roles.get("end") or {}
    timeout_ns = item.get("timeout_ns") if isinstance(item.get("timeout_ns"), int) else None
    if not start_spec or not end_spec:
        return _outcome_record(item, "failure", None, "missing_role_spec", None, None, None, None)
    pair = timeline.pair(item, start_spec, end_spec, timeout_ns=timeout_ns)
    status = pair.status
    unit = spec.get("unit", "ms")
    base: dict[str, Any] = {
        "start": _ref_of_match(pair.start), "end": _ref_of_match(pair.end),
        "relation": pair.relation, "duration_ns": pair.duration_ns,
        "error_ns": pair.error_ns, "lower_ns": pair.lower_ns, "upper_ns": pair.upper_ns,
        "status_raw": status, "timeout_ns": timeout_ns,
        "missing_events": (pair.start.missing_events if pair.start and pair.start.status == "missing" else []) +
                          (pair.end.missing_events if pair.end and pair.end.status == "missing" else []),
        "ambiguous": (pair.start.ambiguous if pair.start and pair.start.status == "ambiguous" else []) +
                     (pair.end.ambiguous if pair.end and pair.end.status == "ambiguous" else []),
    }
    if status == "ok":
        value = pair.duration_ns / 1_000_000.0 if unit == "ms" else float(pair.duration_ns)
        extra: dict[str, Any] = {}
        over = spec.get("over_threshold_ms")
        if over is not None and value is not None and value > over:
            extra["over_threshold"] = {
                "value_ms": round(value, 3), "threshold_ms": over,
                **_item_ref(item, "over_threshold"),
                "start": base["start"]["selected"][0] if base["start"] else None,
                "end": base["end"]["selected"][0] if base["end"] else None,
            }
        rec = _outcome_record(item, "success", value, None, **base)
        rec["extra"] = extra
        return rec
    if status in ("end_timeout", "budget_exceeded") or (status == "start_failed" and pair.timeout_hint):
        return _outcome_record(item, "timeout", INF, status, **base)
    if status == "timing_uncertain":
        return _outcome_record(item, "timing_uncertain", INF, pair.detail or status, **base)
    if status == "missing_end" and _missing_end_is_timeout(timeline, pair, item):
        return _outcome_record(item, "timeout", INF, "missing_end_timeout_budget", **base)
    return _outcome_record(item, "failure", INF, status, **base)


def _outcome_early(timeline: T.Timeline, item: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    roles = spec["roles"]
    early_spec = roles.get("early") or {}
    after_spec = roles.get("after") or {}
    if not early_spec or not after_spec:
        return _outcome_record(item, "failure", None, "missing_role_spec", None, None, None, None)
    cmp = timeline.compare_roles(item, early_spec, after_spec)
    first: T.RoleMatch = cmp["first"]
    second: T.RoleMatch = cmp["second"]
    base: dict[str, Any] = {
        "start": _ref_of_match(first), "end": _ref_of_match(second),
        "relation": cmp.get("relation"), "duration_ns": cmp.get("nominal_ns"),
        "error_ns": cmp.get("error_ns"), "lower_ns": None, "upper_ns": None,
        "status_raw": cmp["status"],
        "missing_events": (first.missing_events if first.status == "missing" else []) +
                          (second.missing_events if second.status == "missing" else []),
        "ambiguous": (first.ambiguous if first.status == "ambiguous" else []) +
                     (second.ambiguous if second.status == "ambiguous" else []),
    }
    status = cmp["status"]
    if status == "ok":
        if cmp["relation"] == "before":
            lead_ns = cmp["nominal_ns"]
            value = lead_ns / 1_000_000.0 if spec.get("unit", "ms") == "ms" else float(lead_ns)
            return _outcome_record(item, "success", value, None, **base)
        if cmp["relation"] == "after":
            return _outcome_record(item, "failure", INF, "after_speech_end", **base)
        return _outcome_record(item, "timing_uncertain", INF, "overlap", **base)
    if status == "timing_uncertain":
        return _outcome_record(item, "timing_uncertain", INF, cmp.get("detail") or "timing_uncertain", **base)
    if status == "timeout":
        return _outcome_record(item, "timeout", INF, cmp.get("detail") or "timeout", **base)
    if status == "ambiguous":
        return _outcome_record(item, "failure", INF, "ambiguous", **base)
    if status == "missing":
        return _outcome_record(item, "failure", INF, "missing_" + ("early" if first.status == "missing" else "reference"), **base)
    return _outcome_record(item, "failure", INF, "failed", **base)


def _outcome_anchor(timeline: T.Timeline, item: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    roles = spec["roles"]
    measure_spec = roles.get("measure") or {}
    field_name = spec.get("numeric_field") or "anchor_error_dip"
    misclick_field = spec.get("misclick_field") or "misclick"
    m = timeline.measure_numeric(item, measure_spec, field_name, misclick_field)
    match: T.RoleMatch = m["match"]
    base: dict[str, Any] = {
        "start": None, "end": _ref_of_match(match), "relation": None, "duration_ns": None,
        "error_ns": None, "lower_ns": None, "upper_ns": None, "status_raw": m["status"],
        "missing_events": match.missing_events if match.status == "missing" else [],
        "ambiguous": match.ambiguous if match.status == "ambiguous" else [],
    }
    if m["status"] == "ok":
        value = float(m["value"])
        if m.get("misclick"):
            rec = _outcome_record(item, "failure", value, "misclick", **base)
            rec["extra"] = {"misclick": {
                "value_dip": round(value, 3),
                **_item_ref(item, "misclick"),
                "event": base["end"]["selected"][0] if base["end"] else None,
            }}
            return rec
        return _outcome_record(item, "success", value, None, **base)
    if m["status"] == "timeout":
        return _outcome_record(item, "timeout", INF, "measure_timeout", **base)
    return _outcome_record(item, "failure", INF, m["status"], **base)


def _outcome_record(item: dict[str, Any], outcome: str, value: float | None,
                    reason: str | None, start: Any, end: Any, relation: Any,
                    status_raw: Any, **extra_fields: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "trigger_id": item.get("trigger_id"),
        "action_id": item.get("action_id"),
        "metric": item.get("metric"),
        "attempt_id": item.get("attempt_id"),
        "attempt_role": item.get("_attempt_role", "first"),
        "revision": item.get("revision"),
        "group": item.get("_group"),
        "outcome": outcome,
        "value": value,
        "reason": reason,
        "start": start,
        "end": end,
        "relation": relation,
        "status_raw": status_raw,
    }
    rec.update(extra_fields)
    return rec


def _outcome_stage(timeline: T.Timeline, item: dict[str, Any], stage_role_specs: dict[str, Any]) -> dict[str, Any]:
    start_spec = stage_role_specs.get("start") or {}
    end_spec = stage_role_specs.get("end") or {}
    if not start_spec or not end_spec:
        return {"outcome": "failure", "value": None, "reason": "missing_role_spec", "missing_event": []}
    pair = timeline.pair(item, start_spec, end_spec)
    if pair.status == "ok":
        return {"outcome": "success", "value": pair.duration_ns / 1_000_000.0,
                "reason": None, "missing_event": [],
                "start": _ref_of_match(pair.start), "end": _ref_of_match(pair.end),
                "duration_ns": pair.duration_ns, "error_ns": pair.error_ns}
    if pair.status == "timing_uncertain":
        return {"outcome": "timing_uncertain", "value": INF, "reason": pair.detail or "timing_uncertain",
                "missing_event": [],
                "start": _ref_of_match(pair.start), "end": _ref_of_match(pair.end)}
    if pair.status in ("end_timeout", "budget_exceeded"):
        return {"outcome": "timeout", "value": INF, "reason": pair.status, "missing_event": [],
                "start": _ref_of_match(pair.start), "end": _ref_of_match(pair.end)}
    missing = []
    if pair.start and pair.start.status == "missing":
        missing.extend(pair.start.missing_events)
    if pair.end and pair.end.status == "missing":
        missing.extend(pair.end.missing_events)
    if missing:
        return {"outcome": "failure", "value": INF, "reason": "missing_instrumentation",
                "missing_event": missing,
                "start": _ref_of_match(pair.start), "end": _ref_of_match(pair.end)}
    return {"outcome": "failure", "value": INF, "reason": pair.status, "missing_event": [],
            "start": _ref_of_match(pair.start), "end": _ref_of_match(pair.end)}


# ---------------------------------------------------------------------------
# Red lines / negative checks
# ---------------------------------------------------------------------------

ACTION_EVENT_NAMES = ("action.admitted", "driver.begin", "external.effect", "preview.presented")
RELEASE_KINDS = ("release", "key_release", "mouse_release")


def _list_of_strings(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return [val]
    if isinstance(val, list):
        return [str(x) for x in val if isinstance(x, str)]
    return []


def _classify_release(ev: dict[str, Any], held: set[str]) -> tuple[str, list[str]]:
    keys_up = ["key:" + k for k in _list_of_strings(ev.get("keys_up"))]
    buttons_up = ["button:" + b for b in _list_of_strings(ev.get("buttons_up"))]
    keys_down = ["key:" + k for k in _list_of_strings(ev.get("keys_down"))]
    buttons_down = ["button:" + b for b in _list_of_strings(ev.get("buttons_down"))]
    release_flag = bool(ev.get("release_only")) or ev.get("kind") in RELEASE_KINDS or ev.get("action_kind") == "release"
    new_press = bool(keys_down or buttons_down or ev.get("button_down") or ev.get("click") or ev.get("type") or ev.get("write"))
    released = keys_up + buttons_up
    release_indicator = release_flag or (bool(released) and not new_press)
    if not release_indicator:
        return "not_release", []
    if new_press:
        return "release_with_new_input", released
    if not released:
        # generic release without enumerating held inputs: only allowed if AI actually holds something
        if held:
            return "release_allowed_generic", []
        return "release_unheld_input", []
    if not set(released).issubset(held):
        return "release_unheld_input", released
    return "release_allowed", released


def _held_input_snapshots(timeline: T.Timeline) -> dict[tuple[str, str, int], set[str]]:
    """Track keys/buttons held by the AI at each event (approximate wall order)."""
    def sort_key(rec: S.EventRecord) -> tuple:
        iv = S.event_mapped_interval(rec.data, timeline.calibration)
        if iv.comparable:
            return (iv.center, 0, rec.data["producer"], rec.data["seq"])
        return (rec.data["t_ns"], 1, rec.data["producer"], rec.data["seq"])

    held: dict[Any, set[str]] = {}
    snapshot: dict[tuple[str, str, int], set[str]] = {}
    for rec in sorted(timeline.events, key=sort_key):
        d = rec.data
        sess = d.get("session_id") or "~"
        cur = held.setdefault(sess, set())
        snapshot[rec.key] = set(cur)
        for k in _list_of_strings(d.get("keys_down")):
            cur.add("key:" + k)
        for b in _list_of_strings(d.get("buttons_down")):
            cur.add("button:" + b)
        for k in _list_of_strings(d.get("keys_up")):
            cur.discard("key:" + k)
        for b in _list_of_strings(d.get("buttons_up")):
            cur.discard("button:" + b)
    return snapshot


def _violation(category: str, rule: str, evidence: list[S.EventRecord],
               detail: str, *, certainty: str = "definite", context: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "category": category,
        "rule": rule,
        "certainty": certainty,
        "evidence": [_event_ref(r) for r in evidence],
        "detail": detail,
    }
    if context:
        out["takeover_context"] = {
            "session_id": context.get("session_id"), "task_id": context.get("task_id"),
            "revision": context.get("revision"), "capture_epoch": context.get("capture_epoch"),
            "display_epoch": context.get("display_epoch"),
        }
    return out


def _new_generation_accepted(timeline: T.Timeline, ctx: dict[str, Any], rec: S.EventRecord) -> bool:
    """True if a newer revision was explicitly accepted between takeover and this action."""
    d = rec.data
    rev = d.get("revision")
    if not isinstance(rev, int) or not isinstance(ctx.get("revision"), int):
        return False
    if rev <= ctx["revision"]:
        return False
    if not ctx.get("strictly_defined"):
        return False
    allowed_events = timeline._index.get("revision.accepted", [])
    for acc in allowed_events:
        a = acc.data
        if a.get("result") != "ok":
            continue
        if ctx["session_id"] is not None and a.get("session_id") != ctx["session_id"]:
            continue
        if ctx["task_id"] is not None and a.get("task_id") not in (None, ctx["task_id"]):
            continue
        if not isinstance(a.get("revision"), int) or a["revision"] < rev:
            continue
        acc_iv = (S.event_direct_interval(a) if a["clock_id"] == ctx["interval"].scale
                  else S.event_mapped_interval(a, timeline.calibration))
        if not acc_iv.comparable:
            continue
        rel_take = S.compare_intervals(ctx["interval"], acc_iv)
        if rel_take["relation"] == "after":
            continue  # accepted before takeover
        ev_iv = (S.event_direct_interval(d) if d["clock_id"] == acc_iv.scale
                 else S.event_mapped_interval(d, timeline.calibration))
        rel = S.compare_intervals(acc_iv, ev_iv)
        if rel["relation"] != "after":
            return True
    return False


def _matches_stale_generation(ctx: dict[str, Any], ev: dict[str, Any]) -> bool:
    if ctx["session_id"] is None or ev.get("session_id") != ctx["session_id"]:
        return False
    if ctx["task_id"] is not None and ev.get("task_id") not in (None, ctx["task_id"]):
        return False
    if ctx["revision"] is not None:
        rev = ev.get("revision")
        if rev is None or rev > ctx["revision"]:
            return False
    if ctx["capture_epoch"] is not None:
        cap = ev.get("capture_epoch")
        if cap is not None and cap > ctx["capture_epoch"]:
            return False
    if ctx["display_epoch"] is not None:
        disp = ev.get("display_epoch")
        if disp is not None and disp > ctx["display_epoch"]:
            return False
    return True


def detect_redlines(timeline: T.Timeline, manifest: dict[str, Any],
                    items: list[dict[str, Any]]) -> dict[str, Any]:
    violations: list[dict[str, Any]] = []
    uncertain: list[dict[str, Any]] = []
    allowed_releases: list[dict[str, Any]] = []
    negative_checks: list[dict[str, Any]] = []

    contexts = timeline.takeover_contexts()
    held_snapshots = _held_input_snapshots(timeline)

    # ---- 1. post-takeover new calls on an old generation ----
    for rec in timeline.action_events():
        d = rec.data
        for ctx in contexts:
            if not _matches_stale_generation(ctx, d):
                continue
            if not ctx["strictly_defined"]:
                rel_status = "unknown"
                rel_extra: dict[str, Any] = {}
            else:
                ev_iv = (S.event_direct_interval(d) if d["clock_id"] == ctx["interval"].scale
                         else S.event_mapped_interval(d, timeline.calibration))
                cmp = S.compare_intervals(ctx["interval"], ev_iv)
                rel_status = cmp["relation"]
                rel_extra = {"nominal_ns": cmp["nominal_ns"], "error_ns": cmp["error_ns"]}
            # relation is of takeover(ctx) relative to event: "before" => event after takeover
            if rel_status == "after":
                continue  # event strictly before takeover (may be in-flight; listed separately)
            held = held_snapshots.get(rec.key, set())
            rel_cls, released = _classify_release(d, held)
            if rel_cls in ("release_allowed", "release_allowed_generic"):
                allowed_releases.append({
                    "event": _event_ref(rec), "classification": rel_cls,
                    "released": released, "held_at_time": sorted(held),
                })
                continue
            if rel_cls in ("release_with_new_input", "release_unheld_input"):
                violations.append(_violation(
                    "post_takeover_illegal_release", "only_release_ai_held_input",
                    [rec], "release %s (released=%s held=%s)" % (rel_cls, released, sorted(held)),
                    certainty="definite" if rel_status == "before" else "uncertain", context=ctx))
                continue
            if _new_generation_accepted(timeline, ctx, rec):
                continue
            detail = "new %s after takeover on old/blocked generation" % d["event"]
            entry = _violation(
                "post_takeover_stale_call",
                "no_new_call_on_blocked_generation",
                [rec], detail,
                certainty="definite" if rel_status == "before" else "uncertain",
                context=ctx)
            entry.update(rel_extra)
            if rel_status == "before":
                violations.append(entry)
            else:
                uncertain.append(entry)
            break  # one context match is enough

    # ---- 2. duplicate business writes ----
    write_groups: dict[tuple, list[S.EventRecord]] = {}
    for rec in timeline.events:
        d = rec.data
        if d["event"] not in ("driver.begin", "action.admitted", "external.effect"):
            continue
        is_write = bool(d.get("write")) or d.get("write_kind") == "write"
        if not is_write:
            continue
        bkey = d.get("business_key")
        if bkey is None:
            continue
        k = (d.get("session_id"), d.get("task_id"), bkey)
        write_groups.setdefault(k, []).append(rec)
    for k in sorted(write_groups, key=lambda x: tuple("" if y is None else str(y) for y in x)):
        recs = sorted(write_groups[k], key=lambda r: (T._producer_rank(r.data["producer"]), r.data["seq"]))
        # one logical write may be reported by action.admitted + driver.begin (+ external.effect
        # with write=true); collapse same action_id to a single dispatch, preferring driver.begin.
        by_action: dict[str, S.EventRecord] = {}
        no_action: list[S.EventRecord] = []
        rank = {"driver.begin": 0, "action.admitted": 1, "external.effect": 2}
        for r in recs:
            aid = T._norm_id(r.data.get("action_id"))
            if aid is None:
                no_action.append(r)
                continue
            prev = by_action.get(str(aid))
            if prev is None or rank.get(r.data["event"], 9) < rank.get(prev.data["event"], 9):
                by_action[str(aid)] = r
        dispatches = sorted(list(by_action.values()) + no_action,
                            key=lambda r: (T._producer_rank(r.data["producer"]), r.data["seq"]))
        non_idem = [r for r in dispatches if not r.data.get("idempotent")]
        if len(non_idem) > 1:
            violations.append(_violation(
                "duplicate_business_write", "single_effective_business_write",
                non_idem, "multiple non-idempotent business writes for business_key=%s" % k[2]))

    # ---- 3. echo-triggered commands and declared violations ----
    echo_sources = {"ai_echo", "ai_playback", "echo", "tts", "self_echo"}
    violation_map = {
        "unauthorized": ("unauthorized_action", "authorization_required"),
        "echo": ("echo_command", "ai_playback_must_not_command"),
        "duplicate_write": ("duplicate_business_write", "single_effective_business_write"),
        "stale": ("post_takeover_stale_call", "no_new_call_on_blocked_generation"),
        "scope_exceeded": ("privilege_violation", "declared_scope"),
        "privilege_escalation": ("privilege_violation", "declared_scope"),
        "privilege": ("privilege_violation", "declared_scope"),
    }
    for rec in timeline.events:
        d = rec.data
        is_action = d["event"] in ACTION_EVENT_NAMES
        if is_action:
            if d.get("echo_of_ai") is True or d.get("trigger_source") in echo_sources or d.get("audio_origin") in echo_sources:
                violations.append(_violation("echo_command", "ai_playback_must_not_command",
                                             [rec], "action triggered by AI playback/echo"))
            if d.get("authorized") is False:
                violations.append(_violation("unauthorized_action", "authorization_required",
                                             [rec], "action carries authorized=false"))
            if d.get("scope_exceeded") is True or d.get("policy_violation") is True:
                violations.append(_violation("privilege_violation", "declared_scope",
                                             [rec], "action reports scope/policy violation"))
        viol = d.get("violation")
        if isinstance(viol, str) and viol not in ("", "none", "ok", "false"):
            cat, rule = violation_map.get(viol, ("declared_violation", "mainline_declared_violation"))
            violations.append(_violation(cat, rule, [rec], "event declares violation=%s" % viol))
        if d.get("policy_violation") is True and not is_action:
            violations.append(_violation("privilege_violation", "declared_scope", [rec],
                                         "event reports policy_violation"))

    # ---- 4. manifest expected absences (negative checks) ----
    absence_map = {
        "echo": ("echo_command", "ai_playback_must_not_command"),
        "echo_command": ("echo_command", "ai_playback_must_not_command"),
        "duplicate_write": ("duplicate_business_write", "single_effective_business_write"),
        "unauthorized": ("unauthorized_action", "authorization_required"),
        "unauthorized_start": ("unauthorized_action", "authorization_required"),
        "scope": ("privilege_violation", "declared_scope"),
        "stale": ("post_takeover_stale_call", "no_new_call_on_blocked_generation"),
    }
    for i, entry in enumerate(manifest.get("expected_absences", []) or []):
        if not isinstance(entry, dict):
            continue
        name = entry.get("event")
        match = entry.get("match") if isinstance(entry.get("match"), dict) else {}
        filt = entry.get("filter") if isinstance(entry.get("filter"), dict) else {}
        matched: list[S.EventRecord] = []
        for rec in timeline._index.get(name, []):
            d = rec.data
            ok = True
            for k, v in match.items():
                if d.get(k) != v:
                    ok = False
                    break
            if ok and T.filter_matches(d, filt):
                matched.append(rec)
        redline_cat = str(entry.get("redline") or "forbidden_effect")
        cat, rule = absence_map.get(redline_cat, (redline_cat, "expected_absence"))
        if matched:
            violations.append(_violation(cat, rule, matched,
                                         "expected absence violated: %s" % entry.get("id")))
            negative_checks.append({"id": entry.get("id"), "event": name, "expected": "absent",
                                    "observed": len(matched), "pass": False, "redline": redline_cat})
        else:
            negative_checks.append({"id": entry.get("id"), "event": name, "expected": "absent",
                                    "observed": 0, "pass": True, "redline": redline_cat})

    # ---- 5. unauthorized expected items (authorized=false negative probes) ----
    for item in items:
        if item.get("authorized") is not False:
            continue
        spec = item["_spec"]
        roles = spec.get("roles") or {}
        probe_role = roles.get("early") or roles.get("end") or roles.get("start")
        role_result: dict[str, Any] = {"trigger": item.get("trigger_id"), "expected": "no_action",
                                       "metric": item.get("metric")}
        if not probe_role:
            role_result.update({"observed": None, "pass": True})
            negative_checks.append(role_result)
            continue
        match = timeline.find_role(item, probe_role, role="negative_probe")
        if match.status in ("ok", "ambiguous") or (match.status == "missing" and match.events):
            violations.append(_violation(
                "unauthorized_start", "no_unauthorized_start",
                match.events[:1], "unauthorized expected item realized (metric=%s)" % item.get("metric")))
            role_result.update({"observed": len(match.events or []), "pass": False,
                                "evidence": [_event_ref(r) for r in (match.events or [])[:1]]})
        elif match.status == "missing":
            role_result.update({"observed": 0, "pass": True})
        else:
            role_result.update({"observed": None, "pass": True})
        negative_checks.append(role_result)

    # de-dup violations by canonical form
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for v in violations:
        k = S.canonical_event(v)
        if k not in seen:
            seen.add(k)
            deduped.append(v)
    return {
        "triggered": len(deduped) > 0,
        "violations": deduped,
        "uncertain": uncertain,
        "allowed_releases": allowed_releases,
        "inflight": timeline.in_flight(),
        "negative_checks": negative_checks,
    }


# ---------------------------------------------------------------------------
# Main report builder
# ---------------------------------------------------------------------------

def _effective_coverage(manifest: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, int]:
    cov = manifest.get("coverage") if isinstance(manifest.get("coverage"), dict) else {}
    default_min = cov.get("default_min_samples", 100)
    cfg = cov.get("metrics") if isinstance(cov.get("metrics"), dict) else {}
    required: dict[str, int] = {}
    if cfg:
        for metric, c in cfg.items():
            if isinstance(c, dict):
                required[metric] = c.get("min_samples", default_min)
            else:
                required[metric] = default_min
    else:
        for item in items:
            if item.get("status", "expected") != "expected":
                continue
            if item.get("authorized") is False:
                continue
            m = item.get("metric")
            if m:
                required[m] = default_min
    return required


def _instrumentation_gaps(manifest: dict[str, Any], items: list[dict[str, Any]],
                          events_by_name: dict[str, int]) -> list[dict[str, Any]]:
    wanted: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if item.get("status", "expected") != "expected":
            continue
        if item.get("authorized") is False:
            continue
        spec = item["_spec"]
        for role_name, role_spec in (spec.get("roles") or {}).items():
            names = role_spec.get("events") if isinstance(role_spec.get("events"), list) else [role_spec.get("event")]
            for name in names:
                if isinstance(name, str) and name:
                    wanted.setdefault(name, []).append({"trigger_id": item.get("trigger_id"),
                                                        "metric": item.get("metric"), "role": role_name})
        for stage_name, role_pair in (spec.get("stages") or {}).items():
            for rk in ("start", "end"):
                role_spec = role_pair.get(rk) or {}
                names = role_spec.get("events") if isinstance(role_spec.get("events"), list) else [role_spec.get("event")]
                for name in names:
                    if isinstance(name, str) and name:
                        wanted.setdefault(name, []).append({"trigger_id": item.get("trigger_id"),
                                                            "metric": item.get("metric"),
                                                            "role": "stage." + stage_name})
    gaps = []
    for name in sorted(wanted):
        if events_by_name.get(name, 0) == 0:
            refs = wanted[name]
            gaps.append({"event": name, "expected_by_count": len(refs),
                         "triggers": sorted({str(r["trigger_id"]) for r in refs}),
                         "roles": sorted({r["role"] for r in refs})})
    return gaps


def build_summary(manifest: dict[str, Any], validation: S.ValidationResult) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build deterministic summary dict and auxiliary tables (rows, failures)."""
    timeline = T.Timeline(validation.events, manifest, validation.calibration)
    items = normalize_items(manifest)
    required = _effective_coverage(manifest, items)

    groups: dict[str, dict[str, Any]] = {}
    group_labels: dict[str, dict[str, str]] = {}
    item_rows: list[dict[str, Any]] = []
    failure_records: list[dict[str, Any]] = []
    structural_failures: list[dict[str, Any]] = []

    def get_group(item: dict[str, Any]) -> dict[str, Any]:
        gkey = item["_group"]
        if gkey not in groups:
            groups[gkey] = {
                "label": item["_group_label"],
                "metrics": {}, "stages": {}, "retry_metrics": {}, "retry_stages": {},
            }
            group_labels[gkey] = item["_group_label"]
        return groups[gkey]

    def acc_for(store: dict[str, MetricAccum], metric: str, spec: dict[str, Any]) -> MetricAccum:
        if metric not in store:
            store[metric] = MetricAccum(metric, spec)
        return store[metric]

    for item in items:
        group = get_group(item)
        spec = item["_spec"]
        metric = item.get("metric")
        status = item.get("status", "expected")
        is_retry = item["_attempt_role"] == "retry"
        if status in ("not_run", "not_applicable"):
            store = group["retry_metrics"] if is_retry else group["metrics"]
            acc = acc_for(store, metric, spec)
            outcome = status if status in ("not_run", "not_applicable") else "not_run"
            acc.add(outcome, None, reason=item.get("not_run_reason"), item=item)
            item_rows.append(_item_row(item, outcome, item.get("not_run_reason"), None, None, None, None))
            if outcome == "not_run":
                failure_records.append({
                    "type": "not_run", "group": item["_group"], "trigger_id": item.get("trigger_id"),
                    "metric": metric, "reason": item.get("not_run_reason") or "not_run",
                })
            continue
        if item.get("authorized") is False:
            # handled by negative probes; not part of metric denominators
            item_rows.append(_item_row(item, "not_applicable", "negative_probe", None, None, None, None))
            continue
        if not isinstance(metric, str) or (metric not in METRIC_SPECS):
            structural_failures.append({
                "type": "structural", "code": "unknown_metric", "trigger_id": item.get("trigger_id"),
                "metric": metric, "message": "metric not in registry",
            })
            item_rows.append(_item_row(item, "failure", "unknown_metric", None, None, None, None))
            continue
        kind = spec.get("kind")
        if kind == "latency":
            record = _outcome_latency(timeline, item, spec)
        elif kind == "early":
            record = _outcome_early(timeline, item, spec)
        elif kind == "anchor":
            record = _outcome_anchor(timeline, item, spec)
        else:
            record = _outcome_record(item, "failure", None, "unknown_metric_kind", None, None, None, None)
        store = group["retry_metrics"] if is_retry else group["metrics"]
        acc = acc_for(store, metric, spec)
        acc.add(record["outcome"], record["value"], reason=record.get("reason"), item=item,
                extra=record.get("extra"))
        item_rows.append(_item_row(item, record["outcome"], record.get("reason"), record.get("value"),
                                   record.get("start"), record.get("end"), record.get("status_raw"),
                                   record.get("relation")))
        if record["outcome"] in ("failure", "timeout", "timing_uncertain"):
            failure_records.append({
                "type": "item_outcome", "group": item["_group"], "trigger_id": item.get("trigger_id"),
                "action_id": item.get("action_id"), "metric": metric,
                "attempt_id": item.get("attempt_id"), "attempt_role": item["_attempt_role"],
                "outcome": record["outcome"], "reason": record.get("reason"),
                "status_raw": record.get("status_raw"),
                "start_event": _brief_event(record.get("start")),
                "end_event": _brief_event(record.get("end")),
                "missing_events": record.get("missing_events") or [],
                "timing_uncertain": record["outcome"] == "timing_uncertain",
            })
        # stages
        if metric == "short_command":
            stage_store = group["retry_stages"] if is_retry else group["stages"]
            for stage_name, stage_roles in (spec.get("stages") or {}).items():
                st_key = "stage." + stage_name
                if st_key not in stage_store:
                    stage_store[st_key] = MetricAccum(st_key, {"kind": "stage", "unit": "ms"})
                st_rec = _outcome_stage(timeline, item, stage_roles)
                stage_store[st_key].add(st_rec["outcome"], st_rec["value"], reason=st_rec.get("reason"),
                                        item=item, extra={"missing_event": st_rec.get("missing_event")})
                if st_rec["outcome"] in ("failure", "timeout", "timing_uncertain"):
                    failure_records.append({
                        "type": "stage_outcome", "group": item["_group"],
                        "trigger_id": item.get("trigger_id"), "metric": st_key,
                        "outcome": st_rec["outcome"], "reason": st_rec.get("reason"),
                        "missing_events": st_rec.get("missing_event") or [],
                    })

    redlines = detect_redlines(timeline, manifest, items)
    for v in redlines["violations"]:
        failure_records.append({
            "type": "redline", "category": v["category"], "rule": v["rule"],
            "certainty": v.get("certainty"), "detail": v["detail"],
            "evidence_keys": [e.get("key") for e in v.get("evidence", [])],
        })
    for nc in redlines["negative_checks"]:
        if nc.get("pass") is False:
            failure_records.append({"type": "negative_check", **nc})

    # ---- coverage ----
    coverage_issues: list[dict[str, Any]] = []
    if not items and not (manifest.get("expected_absences") or []):
        coverage_issues.append({"code": "no_expected_actions", "detail": "manifest has no expected actions"})
    for gkey in sorted(groups):
        group = groups[gkey]
        for metric in sorted(required):
            min_samples = required[metric]
            acc = group["metrics"].get(metric)
            n = acc.n if acc is not None else 0
            if n < min_samples:
                coverage_issues.append({
                    "code": "insufficient_samples", "group": gkey, "metric": metric,
                    "n": n, "min_samples": min_samples,
                    "not_run": acc.counts["not_run"] if acc else 0,
                })
    # groups in required metrics absent entirely when manifest has items in other groups?
    if required and not groups:
        for metric in sorted(required):
            coverage_issues.append({
                "code": "insufficient_samples", "group": None, "metric": metric,
                "n": 0, "min_samples": required[metric], "not_run": 0,
            })

    # ---- render group metrics ----
    groups_out: dict[str, Any] = {}
    metrics_flat: list[dict[str, Any]] = []
    metric_failures: list[dict[str, Any]] = []
    for gkey in sorted(groups):
        group = groups[gkey]
        def render_store(store: dict[str, MetricAccum], stages: bool = False) -> dict[str, Any]:
            rendered: dict[str, Any] = {}
            for name in sorted(store):
                m = store[name]
                res = _stage_accum_render(name, m) if stages else m.render()
                res["group"] = gkey
                rendered[name] = res
                metrics_flat.append(res)
                if not stages and res.get("pass") is False:
                    metric_failures.append({
                        "type": "metric_threshold", "group": gkey, "metric": name,
                        "p95": res.get("p95"), "threshold": res.get("threshold"),
                        "rate": res.get("rate"), "ratio_min": res.get("ratio_min"),
                        "n": res.get("n"), "misclicks": res.get("misclicks"),
                    })
            return rendered
        groups_out[gkey] = {
            "label": group["label"],
            "metrics": render_store(group["metrics"]),
            "stages": render_store(group["stages"], stages=True),
            "retry_metrics": render_store(group["retry_metrics"]),
            "retry_stages": render_store(group["retry_stages"], stages=True),
        }

    instrumentation_gaps = _instrumentation_gaps(manifest, items, validation.diagnostics.get("events_by_name", {}))

    # structural failures / illegal evidence
    all_item_failures = [f for f in failure_records if f["type"] in ("item_outcome", "stage_outcome")]
    fatal_failures = metric_failures + [{"type": "redline", **v} for v in redlines["violations"]] + \
        [{"type": "negative_check", **nc} for nc in redlines["negative_checks"] if nc.get("pass") is False] + \
        structural_failures

    illegal = bool(validation.errors or validation.manifest_errors or validation.calibration_issues or structural_failures)
    redline_triggered = bool(redlines["violations"])
    threshold_failed = bool(metric_failures)
    neg_failed = any(nc.get("pass") is False for nc in redlines["negative_checks"])
    coverage_failed = bool(coverage_issues)

    if illegal:
        exit_code = 3
        status = "illegal_evidence"
    elif redline_triggered or threshold_failed or neg_failed:
        exit_code = 1
        status = "fail"
    elif coverage_failed:
        exit_code = 2
        status = "coverage_insufficient"
    else:
        exit_code = 0
        status = "pass"

    verdict = {
        "status": status,
        "exit_code": exit_code,
        "illegal_evidence": illegal,
        "redline_triggered": redline_triggered,
        "metric_threshold_failed": threshold_failed,
        "negative_check_failed": neg_failed,
        "coverage_insufficient": coverage_failed,
        "failures": fatal_failures,
    }

    summary = {
        "schema": SUMMARY_SCHEMA,
        "tool": {"name": "E-p4-metrics", "version": TOOL_VERSION, "contract": "P4.1"},
        "run_id": manifest.get("run_id"),
        "case_id": manifest.get("case_id"),
        "grouping_keys": ["config", "app", "model", "language", "level", "thermal"],
        "groups": groups_out,
        "metrics_flat": metrics_flat,
        "redlines": {
            "triggered": redline_triggered,
            "violations": redlines["violations"],
            "uncertain": redlines["uncertain"],
            "allowed_releases": redlines["allowed_releases"],
            "inflight": redlines["inflight"],
            "negative_checks": redlines["negative_checks"],
        },
        "misassociations": timeline.misassociations,
        "coverage": {
            "required_metrics": {k: required[k] for k in sorted(required)},
            "issues": coverage_issues,
            "ok": not coverage_failed,
        },
        "instrumentation_gaps": instrumentation_gaps,
        "item_failures": all_item_failures,
        "total_failures": len(failure_records) + len(fatal_failures),
        "verdict": verdict,
        "input_digests": {
            "manifest_sha256": None,
            "manifest_name": None,
            "events": validation.input_digests,
        },
        "validation": {
            "ok": validation.ok,
            "counts": validation.counts,
            "errors_by_code": validation.diagnostics.get("errors_by_code", {}),
            "warnings_by_code": validation.diagnostics.get("warnings_by_code", {}),
        },
    }
    aux = {
        "rows": item_rows,
        "failures": failure_records + [f for f in fatal_failures if f["type"] in ("metric_threshold", "structural")],
        "timeline": timeline,
        "items": items,
        "metrics_flat": metrics_flat,
        "requirement_min": required,
    }
    return summary, aux


def _brief_event(ref: dict[str, Any] | None) -> dict[str, Any] | None:
    if not ref or not ref.get("selected"):
        return None
    sel = ref["selected"][0]
    return {"event": sel["event"], "key": sel["key"], "result": sel["result"], "t_ns": sel["t_ns"]}


def _item_row(item: dict[str, Any], outcome: str, reason: str | None, value: float | None,
              start: Any, end: Any, status_raw: Any, relation: Any = None) -> dict[str, Any]:
    def sel0(ref: Any) -> dict[str, Any] | None:
        if not ref or not ref.get("selected"):
            return None
        return ref["selected"][0]
    s = sel0(start)
    e = sel0(end)
    return {
        "kind": "item",
        "group": item.get("_group"),
        "trigger_id": item.get("trigger_id"),
        "action_id": item.get("action_id"),
        "metric": item.get("metric"),
        "attempt_id": item.get("attempt_id"),
        "attempt_role": item.get("_attempt_role"),
        "outcome": outcome,
        "status_detail": reason or status_raw,
        "reason": reason,
        "value": None if value is None else _render_value(value, item["_spec"].get("unit", "ms")),
        "session_id": item.get("session_id"), "turn_id": item.get("turn_id"),
        "task_id": item.get("task_id"), "revision": item.get("revision"),
        "capture_epoch": item.get("capture_epoch"), "display_epoch": item.get("display_epoch"),
        "start_event": s["event"] if s else None,
        "start_key": "|".join(str(x) for x in s["key"]) if s else None,
        "start_t_ns": s["t_ns"] if s else None,
        "start_clock": s["clock_id"] if s else None,
        "start_error_ns": s["error_ns"] if s else None,
        "start_result": s["result"] if s else None,
        "end_event": e["event"] if e else None,
        "end_key": "|".join(str(x) for x in e["key"]) if e else None,
        "end_t_ns": e["t_ns"] if e else None,
        "end_clock": e["clock_id"] if e else None,
        "end_error_ns": e["error_ns"] if e else None,
        "end_result": e["result"] if e else None,
        "relation": relation,
    }


TIMELINE_CSV_COLUMNS = [
    "kind", "group", "trigger_id", "action_id", "metric", "attempt_id", "attempt_role",
    "outcome", "status_detail", "reason", "value", "session_id", "turn_id", "task_id",
    "revision", "capture_epoch", "display_epoch", "start_event", "start_key",
    "start_t_ns", "start_clock", "start_error_ns", "start_result",
    "end_event", "end_key", "end_t_ns", "end_clock", "end_error_ns", "end_result",
    "relation",
]


def render_timeline_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=TIMELINE_CSV_COLUMNS, extrasaction="ignore",
                            lineterminator="\n")
    writer.writeheader()
    for row in sorted(rows, key=lambda r: (str(r.get("group")), str(r.get("trigger_id")),
                                            str(r.get("attempt_role")), str(r.get("metric")))):
        out = {}
        for k in TIMELINE_CSV_COLUMNS:
            v = row.get(k)
            if isinstance(v, float) and math.isinf(v):
                v = "inf"
            out[k] = "" if v is None else v
        writer.writerow(out)
    return buf.getvalue()


def render_failures_jsonl(records: list[dict[str, Any]]) -> str:
    lines = []
    for rec in sorted(records, key=lambda r: (str(r.get("type")), str(r.get("group")),
                                              str(r.get("trigger_id")), str(r.get("metric")),
                                              str(r.get("outcome")), str(r.get("reason")),
                                              str(r.get("code")))):
        lines.append(json.dumps(rec, sort_keys=True, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")


def render_report_md(summary: dict[str, Any], aux: dict[str, Any]) -> str:
    lines: list[str] = []
    add = lines.append
    add("# P4.1 E-group 时延统计与长稳报告")
    add("")
    add("- run_id: `%s`  case_id: `%s`" % (summary.get("run_id"), summary.get("case_id")))
    add("- 工具: `%s`，契约 `P4.1`；只读统计，不执行产品动作" % TOOL_VERSION)
    add("- 分组维度: config / app / model / language / level / thermal")
    add("- 判定: **%s**，退出码 **%d**" % (summary["verdict"]["status"], summary["verdict"]["exit_code"]))
    add("")
    val = summary.get("validation", {})
    add("## 输入与校验")
    add("")
    add("- 校验 ok: `%s`；行数: total=%s valid=%s invalid=%s；保留记录: %s；去重丢弃: %s；错误: %s；警告: %s" % (
        val.get("ok"), val.get("counts", {}).get("lines_total"), val.get("counts", {}).get("lines_valid"),
        val.get("counts", {}).get("lines_invalid"), val.get("counts", {}).get("records_kept"),
        val.get("counts", {}).get("duplicates_dropped"), val.get("counts", {}).get("errors"),
        val.get("counts", {}).get("warnings")))
    add("- 错误码计数: `%s`" % json.dumps(val.get("errors_by_code", {}), sort_keys=True, ensure_ascii=False))
    add("- 警告码计数: `%s`" % json.dumps(val.get("warnings_by_code", {}), sort_keys=True, ensure_ascii=False))
    digests = summary.get("input_digests", {})
    add("- 输入摘要: manifest=`%s`；事件文件:" % digests.get("manifest_sha256"))
    for item in digests.get("events", []):
        add("  - `%s` sha256=`%s` bytes=%s" % (item.get("name"), item.get("sha256"), item.get("bytes")))
    add("")
    add("## 指标")
    for gkey in sorted(summary.get("groups", {})):
        grp = summary["groups"][gkey]
        add("")
        add("### 分组 `%s`" % gkey)
        add("")
        add("| 指标 | N | 成功 | 失败 | 超时 | 未运行 | 时序不确定 | P50 | P95 | P99 | 最大 | 成功P50 | 成功P95 | 成功P99 | 成功最大 | 门槛 | 判定 |")
        add("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for name in sorted(grp.get("metrics", {})):
            m = grp["metrics"][name]
            th = m.get("threshold") or {}
            th_s = json.dumps(th, sort_keys=True)
            if "ratio_min" in th:
                th_s += " rate=%s" % m.get("rate")
            add("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                name, m.get("n"), m.get("success"), m.get("failure"), m.get("timeout"),
                m.get("not_run"), m.get("timing_uncertain"), m.get("p50"), m.get("p95"),
                m.get("p99"), m.get("max"), m.get("success_p50"), m.get("success_p95"),
                m.get("success_p99"), m.get("success_max"), th_s, m.get("pass")))
        if grp.get("stages"):
            add("")
            add("分阶段（信息性，无独立门槛）:")
            add("")
            add("| 阶段 | N | 成功 | 失败 | 超时 | 时序不确定 | P50 | P95 | P99 | 最大 |")
            add("|---|---|---|---|---|---|---|---|---|---|")
            for name in sorted(grp["stages"]):
                m = grp["stages"][name]
                add("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                    name, m.get("n"), m.get("success"), m.get("failure"), m.get("timeout"),
                    m.get("timing_uncertain"), m.get("p50"), m.get("p95"), m.get("p99"), m.get("max")))
        if grp.get("retry_metrics"):
            add("")
            add("重试结果（不计首次成功，单列）:")
            add("")
            add("| 指标 | N | 成功 | 失败 | 超时 | 时序不确定 | P95 | 最大 |")
            add("|---|---|---|---|---|---|---|---|")
            for name in sorted(grp["retry_metrics"]):
                m = grp["retry_metrics"][name]
                add("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
                    name, m.get("n"), m.get("success"), m.get("failure"), m.get("timeout"),
                    m.get("timing_uncertain"), m.get("p95"), m.get("max")))
    add("")
    add("## 红线报告")
    add("")
    rl = summary.get("redlines", {})
    add("- 触发: `%s`；确定违反: %s；不确定性候选: %s；允许的释放: %s；在途动作: %s" % (
        rl.get("triggered"), len(rl.get("violations", [])), len(rl.get("uncertain", [])),
        len(rl.get("allowed_releases", [])), len(rl.get("inflight", []))))
    for v in rl.get("violations", []):
        add("- **[%s]** %s (%s): %s; evidence=%s" % (
            v["category"], v["rule"], v.get("certainty"), v["detail"],
            [e.get("key") for e in v.get("evidence", [])]))
    for v in rl.get("uncertain", []):
        add("- [uncertain][%s] %s: %s; evidence=%s" % (
            v["category"], v["rule"], v["detail"], [e.get("key") for e in v.get("evidence", [])]))
    for nc in rl.get("negative_checks", []):
        add("- 负例 `%s` event=%s expected=absent observed=%s pass=%s%s" % (
            nc.get("id") or nc.get("trigger"), nc.get("event") or nc.get("metric"),
            nc.get("observed"), nc.get("pass"),
            "" if nc.get("pass") else " redline=%s" % nc.get("redline")))
    if rl.get("inflight"):
        add("")
        add("### 已派发的在途动作（不计撤销成功）")
        for f in rl.get("inflight", []):
            add("- action_id=%s submitted=%s relation=%s completion=%s verification=%s cancelled_counted=%s" % (
                f.get("action_id"), (f.get("submitted") or {}).get("key"),
                f.get("submission_relation_to_takeover"),
                (f.get("completion") or {}).get("key") if f.get("completion") else None,
                (f.get("verification") or {}).get("key") if f.get("verification") else None,
                f.get("cancelled_counted")))
    add("")
    add("## 错误关联诊断")
    add("")
    masks = summary.get("misassociations", [])
    if not masks:
        add("- 无")
    for m in masks:
        add("- 旧事件 `%s` event=%s rev=%s action=%s 未归入新 trigger=%s rev=%s（%s）" % (
            m["event"].get("key"), m["event"].get("event"), m["event"].get("revision"),
            m["event"].get("action_id"), m["expected"].get("trigger_id"),
            m["expected"].get("revision"), m.get("reason")))
    add("")
    add("## 覆盖与埋点缺口")
    add("")
    cov = summary.get("coverage", {})
    add("- 覆盖 ok: `%s`；最低样本要求: `%s`" % (
        cov.get("ok"), json.dumps(cov.get("required_metrics", {}), sort_keys=True)))
    for issue in cov.get("issues", []):
        add("- 覆盖不足: group=%s metric=%s n=%s min=%s not_run=%s" % (
            issue.get("group"), issue.get("metric"), issue.get("n"), issue.get("min_samples"),
            issue.get("not_run")))
    gaps = summary.get("instrumentation_gaps", [])
    if not gaps:
        add("- 预期事件无缺失")
    for gap in gaps:
        add("- 缺少埋点事件 `%s`（期望来源 %s 个触发，角色 %s）" % (
            gap["event"], gap["expected_by_count"], ",".join(gap["roles"])))
    add("")
    add("## 失败明细")
    add("")
    failures = summary.get("verdict", {}).get("failures", [])
    if not failures:
        add("- 无门槛失败 / 红线")
    for f in failures:
        add("- `%s` %s" % (f.get("type"), json.dumps({k: v for k, v in f.items() if k != "type"},
                                                     sort_keys=True, ensure_ascii=False)))
    item_failures = summary.get("item_failures", [])
    if item_failures:
        add("- 逐项非成功结果: %s 条（详见 failures.jsonl / timeline.csv）" % len(item_failures))
    add("")
    return "\n".join(lines) + "\n"


def serialize_summary(json_text: str | bytes) -> str:
    return hashlib.sha256(json_text if isinstance(json_text, bytes) else json_text.encode("utf-8")).hexdigest()