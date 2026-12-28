"""P4.1 E-group metrics CLI (read-only observation tool; never an executor).

Run from this directory:

    python run.py validate  --manifest manifest.json --events events/
    python run.py summarize --manifest manifest.json --events events/ --out OUT
    python run.py monitor   --manifest manifest.json --interval 60 --minutes 120 --out OUT

Exit codes:
    0  all requirements satisfied (or validation ok)
    1  failure (red line, metric threshold, negative check)
    2  coverage insufficient / missing configuration (not-run does not fill denominators)
    3  illegal evidence (schema, anonymity, conflict, invalid manifest)

`--out` must be given explicitly for summarize/monitor and should point to this
group's own run directory (build/v35/p4/E/<run_id>/).  Protected product paths
are refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

try:
    from . import schema as S
    from . import report as R
    from . import resources as RES
except ImportError:  # executed as a script from its own directory
    import schema as S  # type: ignore
    import report as R  # type: ignore
    import resources as RES  # type: ignore

TOOL_VERSION = "E-p4-metrics/1.0"
REPO_ROOT = Path(__file__).resolve().parents[3]
SHARED_REPO = Path("D:/aivela/freefall-windows")
PROTECTED_DIRS = ("src", "extensions", "packaging", "tests", "scripts", "docs", ".git",
                  "clients", "app", "build/v35/p4/main")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_manifest(path: str | Path) -> tuple[dict[str, Any] | None, str | None, str | None, int]:
    """Return (manifest, digest, error_code, exit_hint)."""
    p = Path(path)
    if not p.is_file():
        return None, None, "manifest_file_missing", 2
    try:
        raw = p.read_bytes()
    except OSError:
        return None, None, "manifest_unreadable", 2
    digest = _sha256_bytes(raw)
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
        obj = S.parse_json_text(text)
    except S._DuplicateKey:
        return None, digest, "manifest_duplicate_key", 3
    except UnicodeDecodeError:
        return None, digest, "manifest_invalid_utf8", 3
    except Exception:
        return None, digest, "manifest_invalid_json", 3
    if not isinstance(obj, dict):
        return None, digest, "manifest_not_object", 3
    return obj, digest, None, 0


def guard_out_dir(out: str | Path, event_paths: list[str] | None = None) -> Path:
    p = Path(out).expanduser().resolve()
    protected = [REPO_ROOT.resolve()] + [(REPO_ROOT / d).resolve() for d in PROTECTED_DIRS]
    if SHARED_REPO.exists():
        protected.append(SHARED_REPO.resolve())
    for prot in protected:
        try:
            if p == prot or p.is_relative_to(prot):
                # build/v35/p4/main is protected but build/v35/p4/E is not; check explicit allow
                if prot == (REPO_ROOT / "build/v35/p4/main").resolve():
                    raise ValueError("output directory is protected: %s" % out)
                if p == REPO_ROOT.resolve():
                    raise ValueError("output directory must not be the repository root")
                if prot != REPO_ROOT.resolve():
                    raise ValueError("output directory is protected: %s" % out)
        except AttributeError:  # py<3.9 fallback (we require 3.12)
            pass
    # build/ outside main is allowed; the loop above only rejects protected subdirs and root.
    for ep in event_paths or []:
        e = Path(ep).expanduser().resolve()
        base = e if e.is_dir() else e.parent
        try:
            if p == base or p.is_relative_to(base) and e.is_dir():
                raise ValueError("output directory must not be inside the events input directory")
        except AttributeError:
            pass
    if p.exists() and not p.is_dir():
        raise ValueError("output path exists and is not a directory: %s" % out)
    return p


def _write_validation_outputs(out: Path, manifest: dict[str, Any] | None, manifest_digest: str | None,
                              validation: S.ValidationResult, compat: bool, *,
                              exit_code: int = 3, status: str = "illegal_evidence") -> int:
    """Write outputs for illegal evidence / manifest errors.  Returns exit code."""
    out.mkdir(parents=True, exist_ok=True)
    fatal = []
    for e in validation.errors:
        fatal.append({"type": "validation", **e})
    for e in validation.manifest_errors:
        fatal.append({"type": "manifest", **e})
    for e in validation.calibration_issues:
        fatal.append({"type": "calibration", **e})
    summary = {
        "schema": R.SUMMARY_SCHEMA,
        "tool": {"name": "E-p4-metrics", "version": TOOL_VERSION, "contract": "P4.1"},
        "run_id": manifest.get("run_id") if isinstance(manifest, dict) else None,
        "case_id": manifest.get("case_id") if isinstance(manifest, dict) else None,
        "grouping_keys": ["config", "app", "model", "language", "level", "thermal"],
        "groups": {},
        "metrics_flat": [],
        "redlines": {"triggered": False, "violations": [], "uncertain": [], "allowed_releases": [],
                     "inflight": [], "negative_checks": []},
        "misassociations": [],
        "coverage": {"required_metrics": {}, "issues": [], "ok": False},
        "instrumentation_gaps": [],
        "item_failures": [],
        "total_failures": len(fatal),
        "verdict": {
            "status": status, "exit_code": exit_code, "illegal_evidence": (exit_code == 3),
            "redline_triggered": False, "metric_threshold_failed": False,
            "negative_check_failed": False, "coverage_insufficient": (exit_code == 2),
            "failures": fatal,
        },
        "input_digests": {
            "manifest_sha256": manifest_digest,
            "manifest_name": None,
            "events": validation.input_digests,
        },
        "validation": validation.to_dict(),
        "compat_null_revision": compat,
    }
    summary["validation"]["errors"] = validation.errors
    summary["validation"]["warnings"] = validation.warnings
    summary["validation"]["info"] = validation.info
    summary["validation"]["diagnostics"] = validation.diagnostics
    summary["validation"]["manifest_errors"] = validation.manifest_errors
    (out / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                                      encoding="utf-8")
    (out / "timeline.csv").write_text(R.render_timeline_csv([]), encoding="utf-8")
    (out / "failures.jsonl").write_text(R.render_failures_jsonl(fatal), encoding="utf-8")
    aux = {"rows": [], "failures": fatal, "timeline": None, "items": []}
    (out / "report.md").write_text(R.render_report_md(summary, aux), encoding="utf-8")
    (out / "inputs.sha256.json").write_text(
        json.dumps({"manifest": {"sha256": manifest_digest},
                    "events": validation.input_digests}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return 3


def run_validate(manifest_path: str, event_paths: list[str], *, compat: bool = False,
                 out_dir: str | Path | None = None) -> tuple[int, dict[str, Any]]:
    manifest, digest, err, hint = _load_manifest(manifest_path)
    if err:
        payload = {"ok": False, "exit_code": hint, "error": err, "tool": TOOL_VERSION}
        return hint, payload
    validation = S.validate_events(manifest, event_paths, compat_null_revision=compat)
    input_errors = [e for e in validation.errors if e.get("code") in ("no_event_files", "unreadable_file")]
    other_errors = [e for e in validation.errors if e.get("code") not in ("no_event_files", "unreadable_file")]
    exit_code = 3 if (other_errors or validation.manifest_errors or validation.calibration_issues) else (
        2 if input_errors else 0)
    payload = validation.to_dict()
    payload.update({
        "tool": TOOL_VERSION, "exit_code": exit_code, "compat_null_revision": compat,
        "manifest_name": Path(manifest_path).name, "manifest_sha256": digest,
    })
    if out_dir is not None and (exit_code == 0 or other_errors or validation.manifest_errors):
        try:
            out = guard_out_dir(out_dir, event_paths)
        except ValueError as exc:
            payload["out_error"] = str(exc)
            return 2, payload
        out.mkdir(parents=True, exist_ok=True)
        (out / "validate.json").write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                                           encoding="utf-8")
    return exit_code, payload


def run_summarize(manifest_path: str, event_paths: list[str], out_dir: str,
                  *, compat: bool = False) -> tuple[int, dict[str, Any]]:
    try:
        out = guard_out_dir(out_dir, event_paths)
    except ValueError as exc:
        return 2, {"ok": False, "exit_code": 2, "error": "invalid_out", "detail": str(exc)}
    manifest, digest, err, hint = _load_manifest(manifest_path)
    if err:
        return hint, {"ok": False, "exit_code": hint, "error": err, "tool": TOOL_VERSION}
    validation = S.validate_events(manifest, event_paths, compat_null_revision=compat)
    input_errors = [e for e in validation.errors if e.get("code") in ("no_event_files", "unreadable_file")]
    other_errors = [e for e in validation.errors if e.get("code") not in ("no_event_files", "unreadable_file")]
    if other_errors or validation.manifest_errors or validation.calibration_issues:
        code = _write_validation_outputs(out, manifest, digest, validation, compat)
        return code, {"ok": False, "exit_code": code, "status": "illegal_evidence",
                      "errors": len(other_errors), "manifest_errors": len(validation.manifest_errors),
                      "out": str(out)}
    if input_errors:
        code = _write_validation_outputs(out, manifest, digest, validation, compat,
                                         exit_code=2, status="missing_input")
        payload = {"ok": False, "exit_code": code, "status": "missing_input",
                   "errors": [e for e in input_errors], "out": str(out)}
        return code, payload
    summary, aux = R.build_summary(manifest, validation)
    summary["input_digests"] = {
        "manifest_sha256": digest,
        "manifest_name": Path(manifest_path).name,
        "events": validation.input_digests,
    }
    summary["validation_full"] = {
        "errors": validation.errors, "warnings": validation.warnings, "info": validation.info,
        "diagnostics": validation.diagnostics,
    }
    summary["compat_null_revision"] = compat
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                                      encoding="utf-8")
    (out / "timeline.csv").write_text(R.render_timeline_csv(aux["rows"]), encoding="utf-8")
    failures = aux["failures"]
    (out / "failures.jsonl").write_text(R.render_failures_jsonl(failures), encoding="utf-8")
    (out / "report.md").write_text(R.render_report_md(summary, aux), encoding="utf-8")
    (out / "inputs.sha256.json").write_text(
        json.dumps({"manifest": {"name": Path(manifest_path).name, "sha256": digest},
                    "events": validation.input_digests}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    code = summary["verdict"]["exit_code"]
    return code, {"ok": code == 0, "exit_code": code, "status": summary["verdict"]["status"],
                  "metrics": len(summary["metrics_flat"]),
                  "redline_triggered": summary["verdict"]["redline_triggered"],
                  "coverage_insufficient": summary["verdict"]["coverage_insufficient"],
                  "out": str(out)}


def run_monitor(manifest_path: str, out_dir: str, *, interval: float = 60.0,
                minutes: float = 120.0, events_dir: str | None = None,
                self_test: bool = False, max_samples: int | None = None) -> tuple[int, dict[str, Any]]:
    try:
        out = guard_out_dir(out_dir, [events_dir] if events_dir else None)
    except ValueError as exc:
        return 2, {"ok": False, "exit_code": 2, "error": "invalid_out", "detail": str(exc)}
    manifest, digest, err, hint = _load_manifest(manifest_path)
    if err:
        return hint, {"ok": False, "exit_code": hint, "error": err, "tool": TOOL_VERSION}
    m_errors, _m_warnings = S.validate_manifest(manifest)
    if m_errors:
        return 3, {"ok": False, "exit_code": 3, "error": "invalid_manifest", "errors": m_errors}
    outputs = RES.run_monitor(manifest, out, interval=interval, minutes=minutes,
                              events_dir=events_dir, self_test=self_test,
                              max_samples=max_samples, manifest_digest=digest)
    return outputs["verdict"]["exit_code"], {
        "ok": outputs["verdict"]["exit_code"] == 0,
        "exit_code": outputs["verdict"]["exit_code"],
        "status": outputs["verdict"]["status"],
        "samples": len(outputs["samples"]),
        "gaps": len(outputs["gaps"]),
        "anomalies": outputs["verdict"]["anomalies_count"],
        "out": str(out),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="run.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="validate P4.1 events and manifest")
    v.add_argument("--manifest", required=True)
    v.add_argument("--events", action="append", required=True, help="event file or directory (repeatable)")
    v.add_argument("--compat-null-revision", action="store_true",
                   help="accept revision=null (compatibility warning, not silent)")
    v.add_argument("--out", help="optional directory for validate.json")

    s = sub.add_parser("summarize", help="compute timeline, metrics and red lines")
    s.add_argument("--manifest", required=True)
    s.add_argument("--events", action="append", required=True, help="event file or directory (repeatable)")
    s.add_argument("--out", required=True, help="explicit output directory (e.g. build/v35/p4/E/rNNN)")
    s.add_argument("--compat-null-revision", action="store_true")

    m = sub.add_parser("monitor", help="read-only resource monitor (long-run E21)")
    m.add_argument("--manifest", required=True)
    m.add_argument("--interval", type=float, default=60.0, help="seconds between samples")
    m.add_argument("--minutes", type=float, default=120.0, help="total duration in minutes")
    m.add_argument("--out", required=True, help="explicit output directory (e.g. build/v35/p4/E/rNNN)")
    m.add_argument("--events", help="optional P4.1 events directory for frame age/backlog/incidents")
    m.add_argument("--self-test", action="store_true",
                   help="sampling integrity self-test: long-run growth verdict is not assessed")
    m.add_argument("--max-samples", type=int, help="bound sample count (self-test helper)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "validate":
        code, payload = run_validate(args.manifest, args.events,
                                     compat=args.compat_null_revision, out_dir=args.out)
    elif args.command == "summarize":
        code, payload = run_summarize(args.manifest, args.events, args.out,
                                      compat=args.compat_null_revision)
    elif args.command == "monitor":
        code, payload = run_monitor(args.manifest, args.out, interval=args.interval,
                                    minutes=args.minutes, events_dir=args.events,
                                    self_test=args.self_test, max_samples=args.max_samples)
    else:  # pragma: no cover
        return 2
    print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())