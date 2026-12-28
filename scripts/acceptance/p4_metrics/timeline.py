"""P4.1 event correlation and timing intervals for the E-group metrics tool.

Read-only logic:
  * correlate events by session / turn / task / attempt / revision / action_id;
  * explicit revision maps for change-of-command (改令): old previews/actions
    are never attributed to the new task; near-miss associations are reported;
  * first attempt and retry are separated by the caller (see report.py);
  * cross-clock comparisons use manifest calibration intervals with summed
    errors; overlapping error intervals are "timing_uncertain", never "early";
  * "strictly earlier" requires latest possible time of A < earliest possible
    time of B.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

try:
    from . import schema as S
except ImportError:  # run.py executed as a script from its own directory
    import schema as S

CORRELATION_FIELDS = ("session_id", "turn_id", "task_id", "attempt_id",
                      "revision", "capture_epoch", "display_epoch")


@dataclass
class RoleMatch:
    role: str
    names: list[str]
    status: str  # "ok" | "missing" | "ambiguous" | "unsupported"
    events: list[S.EventRecord] = field(default_factory=list)
    missing_events: list[str] = field(default_factory=list)
    ambiguous: list[dict[str, Any]] = field(default_factory=list)
    detail: str | None = None

    @property
    def event_datas(self) -> list[dict[str, Any]]:
        return [r.data for r in self.events]


@dataclass
class PairResult:
    status: str
    start: RoleMatch | None
    end: RoleMatch | None
    relation: str | None = None
    duration_ns: int | None = None
    error_ns: int | None = None
    lower_ns: int | None = None
    upper_ns: int | None = None
    scale: str | None = None
    detail: str | None = None
    timeout_hint: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "relation": self.relation,
            "duration_ns": self.duration_ns,
            "error_ns": self.error_ns,
            "lower_ns": self.lower_ns,
            "upper_ns": self.upper_ns,
            "scale": self.scale,
            "detail": self.detail,
            "timeout_hint": self.timeout_hint,
            "start_events": _match_ref(self.start),
            "end_events": _match_ref(self.end),
        }


def _match_ref(match: RoleMatch | None) -> dict[str, Any] | None:
    if match is None:
        return None
    return {
        "role": match.role,
        "status": match.status,
        "names": match.names,
        "selected": [{"key": list(r.key), "event": r.data["event"], "result": r.data["result"],
                      "t_ns": r.data["t_ns"], "clock_id": r.data["clock_id"],
                      "error_ns": r.data["error_ns"], "producer": r.data["producer"]}
                     for r in match.events],
        "missing_events": match.missing_events,
        "ambiguous": match.ambiguous,
        "detail": match.detail,
    }


def _norm_id(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value


def _filter_value_ok(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        for op, operand in expected.items():
            if op == "in":
                if actual not in operand:
                    return False
            elif op == "not_in":
                if actual in operand:
                    return False
            elif op == "ne":
                if actual == operand:
                    return False
            elif op == "gte":
                if actual is None or not isinstance(actual, (int, float)) or isinstance(actual, bool) or actual < operand:
                    return False
            elif op == "lte":
                if actual is None or not isinstance(actual, (int, float)) or isinstance(actual, bool) or actual > operand:
                    return False
            elif op == "gt":
                if actual is None or not isinstance(actual, (int, float)) or isinstance(actual, bool) or actual <= operand:
                    return False
            elif op == "lt":
                if actual is None or not isinstance(actual, (int, float)) or isinstance(actual, bool) or actual >= operand:
                    return False
            elif op == "truthy":
                if bool(actual) != bool(operand):
                    return False
            elif op == "present":
                if (actual is not None) != bool(operand):
                    return False
            else:
                return False
        return True
    return actual == expected


def filter_matches(event: dict[str, Any], filt: dict[str, Any] | None) -> bool:
    if not filt:
        return True
    for key, expected in filt.items():
        actual = event.get(key)
        if not _filter_value_ok(expected, actual):
            return False
    return True


class Timeline:
    def __init__(self, events: list[S.EventRecord], manifest: dict[str, Any],
                 calibration: dict[str, list[S.CalibrationInterval]] | None = None):
        self.events = sorted(events, key=lambda r: (r.data["run_id"], _producer_rank(r.data["producer"]),
                                                    r.data["seq"]))
        self.manifest = manifest
        self.calibration = calibration if calibration is not None else S.build_calibration(manifest)[0]
        self._index: dict[str, list[S.EventRecord]] = {}
        for rec in self.events:
            self._index.setdefault(rec.data["event"], []).append(rec)
        for name in self._index:
            self._index[name].sort(key=lambda r: (_producer_rank(r.data["producer"]), r.data["seq"]))
        self._revmap = self._parse_revision_map(manifest)
        self.misassociations: list[dict[str, Any]] = []
        self._misassoc_seen: set[str] = set()

    # ------------------------------------------------------------------
    # Revision maps (explicit old -> new version mapping for 改令)
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_revision_map(manifest: dict[str, Any]) -> dict[str, Any]:
        old_by_new: dict[tuple[str, int], set[int]] = {}
        superseded_by_new: dict[tuple[str, int], set[str]] = {}
        all_superseded: set[str] = set()
        old_to_new: dict[tuple[str, int], int] = {}
        for entry in manifest.get("revision_map", []) or []:
            if not isinstance(entry, dict):
                continue
            task = entry.get("task_id")
            old_r = entry.get("from_revision")
            new_r = entry.get("to_revision")
            if not isinstance(task, str) or not isinstance(old_r, int) or not isinstance(new_r, int):
                continue
            old_by_new.setdefault((task, new_r), set()).add(old_r)
            old_to_new[(task, old_r)] = new_r
            ids = entry.get("superseded_action_ids") or []
            superseded_by_new.setdefault((task, new_r), set()).update(str(x) for x in ids if isinstance(x, str))
            all_superseded.update(str(x) for x in ids if isinstance(x, str))
        return {"old_by_new": old_by_new, "superseded_by_new": superseded_by_new,
                "all_superseded": all_superseded, "old_to_new": old_to_new}

    def superseded_for_item(self, item: dict[str, Any]) -> tuple[set[int], set[str]]:
        task = item.get("task_id")
        rev = item.get("revision")
        if not isinstance(task, str) or not isinstance(rev, int):
            return set(), set()
        old = self._revmap["old_by_new"].get((task, rev), set())
        sup = self._revmap["superseded_by_new"].get((task, rev), set())
        return set(old), set(sup)

    # ------------------------------------------------------------------
    # Role lookup
    # ------------------------------------------------------------------
    @staticmethod
    def _default_match(item: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for f in CORRELATION_FIELDS:
            v = item.get(f)
            if v is not None:
                out[f] = v
        return out

    def _role_spec_normalized(self, spec: dict[str, Any]) -> dict[str, Any]:
        if "events" in spec:
            names = list(spec["events"])
            mode = spec.get("mode", "max")
        else:
            names = [spec["event"]]
            mode = "single"
        return {
            "names": names,
            "mode": mode,
            "match": spec.get("match") if isinstance(spec.get("match"), dict) else None,
            "filter": spec.get("filter") if isinstance(spec.get("filter"), dict) else None,
            "numeric_field": spec.get("numeric_field"),
        }

    def _event_matches_role(self, rec: S.EventRecord, item: dict[str, Any], norm: dict[str, Any],
                            expected_action_id: str | None, expected_trigger_id: str | None) -> tuple[bool, int]:
        """Return (is_candidate, priority_rank).  Lower rank is preferred."""
        ev = rec.data
        match = norm["match"] if norm["match"] is not None else self._default_match(item)
        for key, expected in match.items():
            if ev.get(key) != expected:
                return False, 0
        # action_id rule: an event carrying a different non-null action_id is never
        # a candidate; null action_id is a lower-priority candidate.
        ev_action = _norm_id(ev.get("action_id"))
        exp_action = _norm_id(expected_action_id)
        if exp_action is not None:
            if ev_action is not None and ev_action != exp_action:
                return False, 0
        # trigger_id rule
        ev_trigger = ev.get("trigger_id")
        if expected_trigger_id is not None:
            if ev_trigger is not None and ev_trigger != expected_trigger_id:
                return False, 0
        if not filter_matches(ev, norm["filter"]):
            return False, 0
        # never attribute a superseded action to a newer revision
        _, superseded = self.superseded_for_item(item)
        if ev_action is not None and ev_action in superseded:
            if exp_action is None or ev_action != exp_action:
                return False, 0
        prio = 0
        if exp_action is not None and ev_action == exp_action:
            prio += 2
        elif exp_action is not None and ev_action is None:
            prio += 0
        if expected_trigger_id is not None and ev_trigger == expected_trigger_id:
            prio += 1
        return True, prio

    def _near_miss(self, item: dict[str, Any], norm: dict[str, Any], excluded: list[tuple[S.EventRecord, str]]) -> None:
        """Record old-revision / superseded-action events that nearly match a new item."""
        old_revs, superseded = self.superseded_for_item(item)
        if not old_revs and not superseded:
            return
        expected_action = _norm_id(item.get("action_id"))
        for rec, why in excluded:
            d = rec.data
            action = _norm_id(d.get("action_id"))
            rev = d.get("revision")
            is_old_rev = isinstance(rev, int) and rev in old_revs
            is_superseded = isinstance(action, str) and action in superseded
            same_action_wrong_rev = expected_action is not None and action == expected_action and is_old_rev
            if not (is_old_rev or is_superseded or same_action_wrong_rev):
                continue
            if d.get("session_id") is None or item.get("session_id") is None:
                continue
            if d["session_id"] != item["session_id"]:
                continue
            same_task = d.get("task_id") is not None and d.get("task_id") == item.get("task_id")
            same_turn = d.get("turn_id") is not None and d.get("turn_id") == item.get("turn_id")
            if not (same_task or same_turn):
                continue
            entry = {
                "expected": {
                    "trigger_id": item.get("trigger_id"),
                    "action_id": expected_action,
                    "revision": item.get("revision"),
                    "metric": item.get("metric"),
                    "role": norm["names"],
                },
                "event": {
                    "key": list(rec.key),
                    "event": d.get("event"),
                    "revision": rev,
                    "action_id": action,
                    "turn_id": d.get("turn_id"),
                    "task_id": d.get("task_id"),
                    "t_ns": d.get("t_ns"),
                    "clock_id": d.get("clock_id"),
                },
                "reason": why,
            }
            k = S.canonical_event(entry)
            if k not in self._misassoc_seen:
                self._misassoc_seen.add(k)
                self.misassociations.append(entry)

    def find_role(self, item: dict[str, Any], spec: dict[str, Any], role: str = "role") -> RoleMatch:
        norm = self._role_spec_normalized(spec)
        names = norm["names"]
        expected_action = _norm_id(item.get("action_id"))
        expected_trigger = item.get("trigger_id")
        per_name: dict[str, list[S.EventRecord]] = {}
        missing_events: list[str] = []
        ambiguous: list[dict[str, Any]] = []
        excluded_near: list[tuple[S.EventRecord, str]] = []
        for name in names:
            recs = self._index.get(name, [])
            cands: list[tuple[int, S.EventRecord]] = []
            for rec in recs:
                ok, prio = self._event_matches_role(rec, item, norm, expected_action, expected_trigger)
                if ok:
                    cands.append((prio, rec))
                else:
                    # determine likely near-miss reason for diagnostics
                    d = rec.data
                    if d.get("session_id") == item.get("session_id"):
                        old_revs, sup = self.superseded_for_item(item)
                        if isinstance(d.get("revision"), int) and d["revision"] in old_revs:
                            excluded_near.append((rec, "old_revision_not_attributed"))
                        elif isinstance(d.get("action_id"), str) and d["action_id"] in sup:
                            excluded_near.append((rec, "superseded_action_not_attributed"))
                        elif expected_action is not None and d.get("action_id") == expected_action and d.get("revision") != item.get("revision"):
                            excluded_near.append((rec, "conflicting_provenance"))
            if not cands:
                missing_events.append(name)
                per_name[name] = []
                continue
            max_prio = max(p for p, _ in cands)
            top = [rec for p, rec in cands if p == max_prio]
            # dedupe by key (already unique) and sort deterministic
            top.sort(key=lambda r: (_producer_rank(r.data["producer"]), r.data["seq"]))
            if len(top) > 1:
                ambiguous.append({"event": name, "candidates": [
                    {"key": list(r.key), "producer": r.data["producer"], "seq": r.data["seq"],
                     "action_id": r.data.get("action_id"), "trigger_id": r.data.get("trigger_id")}
                    for r in top]})
            per_name[name] = top
        if excluded_near:
            self._near_miss(item, norm, excluded_near)
        if missing_events:
            return RoleMatch(role=role, names=names, status="missing",
                             missing_events=missing_events,
                             detail="missing event(s): " + ",".join(missing_events))
        if ambiguous:
            return RoleMatch(role=role, names=names, status="ambiguous", ambiguous=ambiguous,
                             events=[r for n in names for r in per_name[n][:1]],
                             detail="ambiguous multiple matching events")
        selected = [per_name[n][0] for n in names]
        if len(names) > 1:
            mode = norm["mode"]
            if mode not in ("max", "min"):
                return RoleMatch(role=role, names=names, status="unsupported",
                                 events=selected, detail="unknown mode %s" % mode)
        return RoleMatch(role=role, names=names, status="ok", events=selected)

    # ------------------------------------------------------------------
    # Timing helpers
    # ------------------------------------------------------------------
    def role_interval(self, match: RoleMatch, mode: str = "single") -> S.TimeInterval:
        datas = match.event_datas
        if not datas:
            return S.TimeInterval(0, 0, "wall", False, "no_events")
        ivs = S.comparable_intervals(datas, self.calibration)
        if mode == "max":
            return S.combine_max_interval(ivs)
        if mode == "min":
            return S.combine_min_interval(ivs)
        if len(ivs) == 1:
            return ivs[0]
        return S.combine_max_interval(ivs)

    def pair(self, item: dict[str, Any], start_spec: dict[str, Any], end_spec: dict[str, Any],
             *, timeout_ns: int | None = None, role_prefix: str = "") -> PairResult:
        start = self.find_role(item, start_spec, role=role_prefix + "start")
        end = self.find_role(item, end_spec, role=role_prefix + "end")
        if start.status == "missing":
            return PairResult("missing_start", start, end, detail=start.detail)
        if start.status == "ambiguous":
            return PairResult("ambiguous_start", start, end, detail=start.detail)
        if start.status != "ok":
            return PairResult("unsupported_role", start, end, detail=start.detail)
        if end.status == "missing":
            return PairResult("missing_end", start, end, detail=end.detail)
        if end.status == "ambiguous":
            return PairResult("ambiguous_end", start, end, detail=end.detail)
        if end.status != "ok":
            return PairResult("unsupported_role", start, end, detail=end.detail)
        # result semantics
        sres = start.events[0].data["result"] if start.events else "unknown"
        if sres == "timeout":
            return PairResult("start_failed", start, end, detail="start event result=timeout",
                              timeout_hint=True)
        if sres != "ok":
            return PairResult("start_failed", start, end, detail="start event result=%s" % sres)
        eres = [r.data["result"] for r in end.events]
        if any(r == "timeout" for r in eres):
            return PairResult("end_timeout", start, end, detail="end event result=timeout",
                              timeout_hint=True)
        if any(r != "ok" for r in eres):
            return PairResult("end_failed", start, end, detail="end event result not ok")
        s_norm = self._role_spec_normalized(start_spec)
        e_norm = self._role_spec_normalized(end_spec)
        s_iv = self.role_interval(start, "single")
        e_iv = self.role_interval(end, e_norm["mode"])
        cmp = S.compare_intervals(s_iv, e_iv)
        if cmp["relation"] == "unknown":
            return PairResult("timing_uncertain", start, end, relation="unknown",
                              detail=cmp.get("reason"))
        if cmp["relation"] == "overlap":
            return PairResult("timing_uncertain", start, end, relation="overlap",
                              detail="clock error intervals overlap",
                              error_ns=cmp["error_ns"])
        if cmp["relation"] == "after":
            # end strictly earlier than start
            return PairResult("before", start, end, relation="after",
                              duration_ns=cmp["nominal_ns"], error_ns=cmp["error_ns"],
                              lower_ns=cmp["lower_ns"], upper_ns=cmp["upper_ns"],
                              scale=s_iv.scale, detail="end precedes start")
        duration = cmp["nominal_ns"]
        if timeout_ns is not None and duration > timeout_ns:
            return PairResult("budget_exceeded", start, end, relation="before",
                              duration_ns=duration, error_ns=cmp["error_ns"],
                              lower_ns=cmp["lower_ns"], upper_ns=cmp["upper_ns"],
                              scale=s_iv.scale, detail="duration exceeds timeout budget",
                              timeout_hint=True)
        return PairResult("ok", start, end, relation="before", duration_ns=duration,
                          error_ns=cmp["error_ns"], lower_ns=cmp["lower_ns"],
                          upper_ns=cmp["upper_ns"], scale=s_iv.scale)

    def compare_roles(self, item: dict[str, Any], first_spec: dict[str, Any],
                      second_spec: dict[str, Any]) -> dict[str, Any]:
        """Compare two roles; relation 'before' => first strictly earlier than second."""
        first = self.find_role(item, first_spec, role="first")
        second = self.find_role(item, second_spec, role="second")
        out: dict[str, Any] = {"first": first, "second": second, "status": "ok",
                               "relation": "unknown", "nominal_ns": None, "error_ns": None,
                               "lead_ns": None, "detail": None}
        if first.status != "ok" or second.status != "ok":
            out["status"] = "missing" if (first.status == "missing" or second.status == "missing") else "ambiguous"
            out["detail"] = first.detail or second.detail
            return out
        fres = first.events[0].data["result"]
        sres = second.events[0].data["result"]
        if fres == "timeout" or sres == "timeout":
            out["status"] = "timeout"
            out["detail"] = "reference event timed out"
            return out
        if fres != "ok":
            out["status"] = "failed"
            out["detail"] = "first event result=%s" % fres
            return out
        if sres != "ok":
            out["status"] = "failed"
            out["detail"] = "second event result=%s" % sres
            return out
        iv1 = self.role_interval(first, "single")
        iv2 = self.role_interval(second, "single")
        cmp = S.compare_intervals(iv1, iv2)
        out["relation"] = cmp["relation"]
        if cmp["relation"] == "unknown":
            out["status"] = "timing_uncertain"
            out["detail"] = cmp.get("reason")
        elif cmp["relation"] == "overlap":
            out["status"] = "timing_uncertain"
            out["detail"] = "clock error intervals overlap"
            out["error_ns"] = cmp["error_ns"]
        else:
            out["status"] = "ok"
            out["nominal_ns"] = cmp["nominal_ns"]
            out["error_ns"] = cmp["error_ns"]
            out["lead_ns"] = cmp["nominal_ns"]
        return out

    def measure_numeric(self, item: dict[str, Any], role_spec: dict[str, Any],
                        numeric_field: str, misclick_field: str = "misclick") -> dict[str, Any]:
        match = self.find_role(item, role_spec, role="measure")
        out: dict[str, Any] = {"status": "ok", "match": match, "value": None, "misclick": None,
                               "detail": None}
        if match.status == "missing":
            out["status"] = "missing"
            out["detail"] = match.detail
            return out
        if match.status == "ambiguous":
            out["status"] = "ambiguous"
            out["detail"] = match.detail
            return out
        rec = match.events[0]
        if rec.data["result"] == "timeout":
            out["status"] = "timeout"
            out["detail"] = "measure event result=timeout"
            return out
        if rec.data["result"] != "ok":
            out["status"] = "failed"
            out["detail"] = "measure event result=%s" % rec.data["result"]
            return out
        val = rec.data.get(numeric_field)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not (val == val) or val in (float("inf"), float("-inf")):
            # non-finite
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val != val or abs(float(val)) == float("inf"):
                out["status"] = "missing_measurement"
                out["detail"] = "numeric field %s unavailable" % numeric_field
                return out
        out["value"] = val
        mis = rec.data.get(misclick_field)
        out["misclick"] = bool(mis) if isinstance(mis, bool) else False
        return out

    # ------------------------------------------------------------------
    # Takeover contexts, in-flight actions, stale-generation redline facts
    # ------------------------------------------------------------------
    def _takeover_events(self) -> list[S.EventRecord]:
        out: list[S.EventRecord] = []
        for rec in self.events:
            d = rec.data
            name = d["event"]
            if name == "input.physical" and d["result"] == "ok":
                cat = d.get("category")
                if cat in (None, "physical"):
                    out.append(rec)
            elif name in ("local.blocked", "gateway.blocked") and d["result"] in ("ok", "blocked"):
                out.append(rec)
            elif name == "input.takeover" and d["result"] in ("ok", "blocked"):
                out.append(rec)
        return out

    @staticmethod
    def _context_key(d: dict[str, Any]) -> tuple:
        return (d.get("session_id"), d.get("task_id"), d.get("revision"),
                d.get("capture_epoch"), d.get("display_epoch"))

    def takeover_contexts(self) -> list[dict[str, Any]]:
        groups: dict[tuple, list[S.EventRecord]] = {}
        for rec in self._takeover_events():
            groups.setdefault(self._context_key(rec.data), []).append(rec)
        contexts: list[dict[str, Any]] = []
        for key in sorted(groups, key=lambda k: tuple("" if x is None else str(x) for x in k)):
            recs = groups[key]
            ivs = S.comparable_intervals([r.data for r in recs], self.calibration)
            iv = S.combine_min_interval(ivs)
            contexts.append({
                "session_id": key[0], "task_id": key[1], "revision": key[2],
                "capture_epoch": key[3], "display_epoch": key[4],
                "events": recs,
                "interval": iv,
                "strictly_defined": iv.comparable,
            })
        return contexts

    @staticmethod
    def _context_matches_action(ctx: dict[str, Any], ev: dict[str, Any]) -> bool:
        if ctx["session_id"] is not None:
            if ev.get("session_id") is None or ev.get("session_id") != ctx["session_id"]:
                return False
        else:
            return False
        if ctx["task_id"] is not None and ev.get("task_id") != ctx["task_id"]:
            return False
        if ctx["revision"] is not None and ev.get("revision") != ctx["revision"]:
            return False
        if ctx["capture_epoch"] is not None and ev.get("capture_epoch") != ctx["capture_epoch"]:
            return False
        if ctx["display_epoch"] is not None and ev.get("display_epoch") != ctx["display_epoch"]:
            return False
        return True

    def action_events(self) -> list[S.EventRecord]:
        names = {"action.admitted", "driver.begin", "external.effect", "preview.presented"}
        return [r for r in self.events if r.data["event"] in names]

    def submission_events(self) -> list[S.EventRecord]:
        names = {"action.admitted", "driver.begin"}
        return [r for r in self.events if r.data["event"] in names]

    def action_relation_to_takeover(self, rec: S.EventRecord) -> dict[str, Any] | None:
        """Find first matching takeover context and compare event to takeover start."""
        best = None
        for ctx in self.takeover_contexts():
            if not self._context_matches_action(ctx, rec.data):
                continue
            if not ctx["strictly_defined"]:
                rel = {"relation": "unknown", "status": "timing_uncertain", "context": ctx}
            else:
                ev_iv = S.event_direct_interval(rec.data) if rec.data["clock_id"] == ctx["interval"].scale else S.event_mapped_interval(rec.data, self.calibration)
                cmp = S.compare_intervals(ctx["interval"], ev_iv)
                rel = {"relation": cmp["relation"], "status": cmp["relation"],
                       "nominal_ns": cmp["nominal_ns"], "error_ns": cmp["error_ns"],
                       "context": ctx, "context_interval": ctx["interval"], "event_interval": ev_iv}
            if best is None:
                best = rel
            elif rel["status"] != "after":
                # prefer definite "before" (event after takeover) or uncertain over after
                if best["status"] == "after":
                    best = rel
                elif rel["status"] == "before" and best["status"] != "before":
                    best = rel
        return best

    def in_flight(self) -> list[dict[str, Any]]:
        """List already-dispatched actions that complete/verify after takeover.

        In-flight actions are evidence, never counted as successfully cancelled.
        Grouping key: action_id when present, else (session, task, revision, turn, attempt).
        """
        groups: dict[tuple, list[S.EventRecord]] = {}
        for rec in self.submission_events():
            d = rec.data
            if d.get("action_id"):
                key = ("action", d["action_id"])
            else:
                key = ("ctx", d.get("session_id"), d.get("task_id"), d.get("revision"),
                       d.get("turn_id"), d.get("attempt_id"))
            groups.setdefault(key, []).append(rec)
        out: list[dict[str, Any]] = []
        for key in sorted(groups, key=lambda k: tuple("" if x is None else str(x) for x in k)):
            subs = sorted(groups[key], key=lambda r: (_producer_rank(r.data["producer"]), r.data["seq"]))
            # prefer driver.begin as actual dispatch evidence when both exist
            sub = next((r for r in subs if r.data["event"] == "driver.begin"), subs[0])
            rels = self.action_relation_to_takeover(sub)
            if rels is None:
                continue
            if rels["status"] == "after":
                # submitted strictly before takeover => possibly in-flight
                pass
            elif rels["status"] == "before":
                # submitted strictly after takeover => new call, not in-flight
                continue
            else:
                # uncertain ordering: keep in evidence as uncertain in-flight
                pass
            # collect completion/verification evidence in same action/correlation scope
            scope = key
            comps = self._find_action_followup(sub, "external.effect", scope)
            verifies = self._find_action_followup(sub, "verify.end", scope)
            comp_after = None
            ver_after = None
            if rels.get("context_interval") is not None:
                if comps:
                    comp_after = self._is_after_context(rels["context"], comps[0])
                if verifies:
                    ver_after = self._is_after_context(rels["context"], verifies[0])
            out.append({
                "action_id": sub.data.get("action_id"),
                "group_key": [str(x) for x in key],
                "submitted": _event_ref(sub),
                "submission_relation_to_takeover": rels["status"],
                "submission_relation_certainty": "definite" if rels["status"] in ("before", "after") else "uncertain",
                "completion": _event_ref(comps[0]) if comps else None,
                "completion_after_takeover": comp_after if comps else None,
                "verification": _event_ref(verifies[0]) if verifies else None,
                "verification_after_takeover": ver_after if verifies else None,
                "cancelled_counted": False,
                "note": "already-dispatched in-flight action; listed as evidence, not counted as cancelled",
            })
        return out

    def _is_after_context(self, ctx: dict[str, Any], rec: S.EventRecord) -> bool:
        if not ctx["strictly_defined"]:
            return False
        ev_iv = (S.event_direct_interval(rec.data)
                 if rec.data["clock_id"] == ctx["interval"].scale
                 else S.event_mapped_interval(rec.data, self.calibration))
        cmp = S.compare_intervals(ctx["interval"], ev_iv)
        return cmp["relation"] == "before"  # takeover strictly before event

    def _find_action_followup(self, sub: S.EventRecord, event_name: str, scope: tuple) -> list[S.EventRecord]:
        d = sub.data
        out: list[S.EventRecord] = []
        for rec in self._index.get(event_name, []):
            e = rec.data
            if d.get("action_id") is not None:
                if e.get("action_id") != d.get("action_id"):
                    continue
            else:
                if e.get("session_id") != d.get("session_id") or e.get("task_id") != d.get("task_id"):
                    continue
                if e.get("revision") != d.get("revision") or e.get("turn_id") != d.get("turn_id"):
                    continue
            if e.get("attempt_id") != d.get("attempt_id"):
                continue
            out.append(rec)
        out.sort(key=lambda r: (_producer_rank(r.data["producer"]), r.data["seq"]))
        return out


def _event_ref(rec: S.EventRecord) -> dict[str, Any]:
    d = rec.data
    return {
        "key": list(rec.key),
        "event": d["event"],
        "producer": d["producer"],
        "seq": d["seq"],
        "t_ns": d["t_ns"],
        "clock_id": d["clock_id"],
        "error_ns": d["error_ns"],
        "result": d["result"],
        "revision": d.get("revision"),
        "action_id": d.get("action_id"),
        "trigger_id": d.get("trigger_id"),
        "task_id": d.get("task_id"),
        "turn_id": d.get("turn_id"),
        "attempt_id": d.get("attempt_id"),
        "capture_epoch": d.get("capture_epoch"),
        "display_epoch": d.get("display_epoch"),
    }


_PRODUCER_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4, "F": 5, "MAIN": 6}


def _producer_rank(p: str) -> int:
    return _PRODUCER_ORDER.get(p, 99)