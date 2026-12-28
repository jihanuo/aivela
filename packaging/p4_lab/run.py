"""P4 F lab entry point: read-only checkers, isolated probe driver, install plan
and matrix. Default: nothing is installed, upgraded, repaired or uninstalled.

    python -B packaging/p4_lab/run.py inventory --out OUT [--stage STAGE] [--requirements REQ.json] [--no-signature]
    python -B packaging/p4_lab/run.py verify-stage --stage STAGE [--manifest MANIFEST] --out OUT
                                      [--archive ZIP] [--requirements REQ.json] [--ui-source DIR] [--strict]
    python -B packaging/p4_lab/run.py probe --stage STAGE --case local-only --out OUT
                                      [--stage-diff stage-diff.json | --allow-unverified] [--work-root DIR] [--timeout 20] [--keep-work]
    python -B packaging/p4_lab/run.py plan-install --stage STAGE --target DISPOSABLE_ROOT --out OUT [--stage-diff stage-diff.json]
    python -B packaging/p4_lab/run.py matrix-plan --snapshot snapshot.json --stage STAGE --target-root DISPOSABLE_ROOT --out OUT
    python -B packaging/p4_lab/run.py validate-events FILE.jsonl
    python -B packaging/p4_lab/run.py new-run

``--out`` defaults to a fresh ``build/v35/p4/F/rNNN`` (allocated, never reused);
every run writes ``evidence.json`` (command, exit code, counts, level) and appends
P4.1 events to ``events.jsonl`` in that directory. Exit codes: 0 ok, 1 failed,
2 blocked / not verified / not authorized, 3 usage, 4 internal error.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import traceback
from pathlib import Path

try:
    from . import _p4lab as L
    from . import inventory as INVENTORY
    from . import verify_stage as VERIFY
    from . import probe as PROBE
    from . import plan_install as PLAN
except ImportError:  # run as a script: python packaging/p4_lab/run.py
    import _p4lab as L
    import inventory as INVENTORY
    import verify_stage as VERIFY
    import probe as PROBE
    import plan_install as PLAN


def _stage(path: str) -> Path:
    return Path(path).expanduser().resolve()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="run.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-id", help="P4.1 run_id (default: fresh f-<timestamp>-<hex>; a restart always gets a new one)")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_out(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", help="output / evidence directory (default: a new build/v35/p4/F/rNNN)")

    inv = sub.add_parser("inventory", help="read-only host / tool / stage survey")
    add_out(inv)
    inv.add_argument("--stage", help="stage directory to fingerprint (optional)")
    inv.add_argument("--requirements", help="A/B dependency list (JSON, see README)")
    inv.add_argument("--no-signature", action="store_true", help="skip Get-AuthenticodeSignature on stage binaries")

    ver = sub.add_parser("verify-stage", help="static verification against the frozen manifest")
    add_out(ver)
    ver.add_argument("--stage", required=True)
    ver.add_argument("--manifest", help="frozen manifest (aivela.p4-stage-manifest/1); omit to write a candidate manifest only")
    ver.add_argument("--archive", help="portable zip to re-verify (CRC, digests vs stage, .sha256 sidecar)")
    ver.add_argument("--requirements", help="A/B dependency list to check inside the stage")
    ver.add_argument("--ui-source", help="directory holding this round's center/floating/quick/confirm pages (default: repo build dirs)")
    ver.add_argument("--strict", action="store_true", help="warnings (non-app-local MSVC runtime, site-packages arch, pdb) fail the stage")

    prob = sub.add_parser("probe", help="start the stage's programs, isolated, on 127.0.0.1")
    add_out(prob)
    prob.add_argument("--stage", required=True)
    prob.add_argument("--case", default="local-only", choices=PROBE.CASES)
    prob.add_argument("--stage-diff", help="stage-diff.json with verdict=verified for this stage")
    prob.add_argument("--allow-unverified", action="store_true", help="diagnostic run of an unverified stage (recorded; never a candidate pass)")
    prob.add_argument("--work-root", help="existing directory for the private root (put it on C:; default %%TEMP%%)")
    prob.add_argument("--timeout", type=float, default=20.0, help="per-layer timeout in seconds (default 20)")
    prob.add_argument("--keep-work", action="store_true", help="keep the private root for inspection (default: removed)")

    plan = sub.add_parser("plan-install", help="installation plan only; never installs")
    add_out(plan)
    plan.add_argument("--stage", required=True)
    plan.add_argument("--target", required=True, help="disposable root (never the default %%LOCALAPPDATA%%\\Programs\\Aivela)")
    plan.add_argument("--stage-diff", help="stage-diff.json proving the stage is verified")
    plan.add_argument("--snapshot", help="read-only snapshot.json from matrix.ps1 (rules, profile, processes)")

    mat = sub.add_parser("matrix-plan", help="E19/E20 matrix from a read-only snapshot; dry-run by design")
    add_out(mat)
    mat.add_argument("--snapshot", required=True, help="snapshot.json written by matrix.ps1 -Mode DryRun")
    mat.add_argument("--stage", required=True)
    mat.add_argument("--target-root", required=True, help="disposable root under which every fixed-dir cell would install")

    val = sub.add_parser("validate-events", help="validate a P4.1 JSONL file; exit 1 on any invalid line")
    val.add_argument("file")
    val.add_argument("--allow-skips", action="store_true", help="seq numbers may have gaps between runs (append mode)")

    sub.add_parser("new-run", help="allocate build/v35/p4/F/rNNN and print its path")
    return parser


def _evidence(out: Path, command: str, argv: list[str], code: int, started: float, events: L.EventStream | None, **extra) -> None:
    record = {
        "schema": "aivela.p4-evidence/1",
        "command": command,
        "argv": [L.scrub(a) for a in argv],
        "cwd": os.getcwd(),
        "exit_code": code,
        "started_at": dt.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
        "elapsed_s": round(time.time() - started, 3),
        "python": sys.version.split()[0],
        "event_counts": dict(events.counts) if events else {},
        **extra,
    }
    path = out / f"evidence-{command}-{dt.datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
    L.write_json(path, L.scrub_tree(record))
    index = out / "evidence.json"
    try:
        previous = L.read_json(index)
        if not isinstance(previous, list):
            previous = [previous]
    except (OSError, ValueError):
        previous = []
    previous.append(L.scrub_tree({"file": path.name, **{k: v for k, v in record.items()
                                                        if k in ("command", "exit_code", "started_at", "level", "verdict", "event_counts", "run_id", "elapsed_s")}}))
    L.write_json(index, previous)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command
    if command == "new-run":
        print(L.alloc_run_dir())
        return L.EXIT_OK
    if command == "validate-events":
        return validate_events(Path(args.file), allow_skips=args.allow_skips)
    out = Path(args.out).resolve() if args.out else L.alloc_run_dir()
    out.mkdir(parents=True, exist_ok=True)
    run_id = args.run_id or L.new_run_id()
    events = L.EventStream(out / "events.jsonl", run_id)
    started = time.time()
    code = L.EXIT_INTERNAL
    try:
        level, verdict = "L1", None
        if command == "inventory":
            result, code = INVENTORY.run(_stage(args.stage) if args.stage else None, Path(args.requirements) if args.requirements else None,
                                         out, signature=not args.no_signature, events=events)
            verdict = {"missing": len(result["groups"]["missing"]), "version_mismatch": len(result["groups"]["version_mismatch"]),
                       "unverified": len(result["groups"]["unverified"])}
        elif command == "verify-stage":
            result, code = VERIFY.verify(_stage(args.stage), manifest_path=Path(args.manifest) if args.manifest else None, out=out,
                                         archive=Path(args.archive) if args.archive else None,
                                         requirements=Path(args.requirements) if args.requirements else None,
                                         ui_source=Path(args.ui_source) if args.ui_source else None, strict=args.strict, events=events)
            verdict = result["verdict"]
            print(json.dumps({"verdict": verdict, "problems": len(result["problems"]), "warnings": len(result["warnings"]),
                              "codes": sorted({p["code"] for p in result["problems"]}), "out": L.scrub(str(out))}, ensure_ascii=False))
        elif command == "probe":
            result, code = PROBE.run(_stage(args.stage), args.case, out, stage_diff=Path(args.stage_diff) if args.stage_diff else None,
                                     allow_unverified=args.allow_unverified, work_root=Path(args.work_root) if args.work_root else None,
                                     timeout=args.timeout, keep_work=args.keep_work, events=events)
            level = result.get("level", "L1")
            verdict = result.get("verdict")
            print(json.dumps({"verdict": verdict, "failed_steps": result.get("failed_steps"), "not_run": [n["step"] for n in result.get("not_run", [])],
                              "steps": {s["step"]: [s["connect"], s["handshake"], s["result"]] for s in result.get("steps", [])},
                              "residual_clean": (result.get("residual") or {}).get("clean"), "out": L.scrub(str(out))}, ensure_ascii=False))
        elif command == "plan-install":
            result, code = PLAN.plan(_stage(args.stage), Path(args.target).resolve(), out,
                                     stage_diff=Path(args.stage_diff) if args.stage_diff else None,
                                     snapshot=Path(args.snapshot) if args.snapshot else None, events=events)
            level = result.get("level", "L1")
            verdict = result.get("status")
            print(json.dumps({"status": verdict, "reasons": result.get("reasons", [])[:6], "writes_outside_out": result.get("writes_outside_out"),
                              "out": L.scrub(str(out))}, ensure_ascii=False))
        elif command == "matrix-plan":
            result, code = PLAN.matrix(L.read_json(Path(args.snapshot)), _stage(args.stage), Path(args.target_root).resolve(), out, events=events)
            verdict = {"cells": len(result["cells"]), "blocked": sum(1 for c in result["cells"] if c["authorization"] != "granted"),
                       "executed": sum(1 for c in result["cells"] if c["executed"])}
            print(json.dumps({**verdict, "out": L.scrub(str(out))}, ensure_ascii=False))
        else:  # pragma: no cover - argparse enforces the choices
            parser.error(f"unknown command {command}")
    except L.LabError as exc:
        print(f"error: {L.scrub(str(exc))}", file=sys.stderr)
        code = L.EXIT_USAGE
    except (OSError, ValueError, KeyError) as exc:
        traceback.print_exc()
        print(f"error: {L.scrub(str(exc))}", file=sys.stderr)
        code = L.EXIT_INTERNAL
    finally:
        events.close()
        _evidence(out, command, argv, code, started, events, level=level, verdict=verdict, run_id=run_id)
    return code


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key}")
        out[key] = value
    return out


def validate_events(path: Path, *, allow_skips: bool = False) -> int:
    """Check every line of a P4.1 JSONL file.

    Per line: valid P4.1 object (18 required fields, F event namespace),
    unambiguous JSON (no duplicate key), no credential in any field. Per
    stream (run_id, producer): seq strictly increasing, t_ns never backwards,
    no repeated seq.
    """
    reasons: list[str] = []
    invalid: set[int] = set()
    seen: set[tuple[str, str, int]] = set()
    last_seq: dict[tuple[str, str], int] = {}
    last_t: dict[tuple[str, str], int] = {}
    lines = 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        lines += 1
        try:
            obj = json.loads(line, object_pairs_hook=_unique_keys)
        except ValueError as exc:
            reasons.append(f"line {number}: not unambiguous JSON ({exc})")
            invalid.add(number)
            continue
        if L.has_secret(line):
            reasons.append(f"line {number}: credential in an optional field")
            invalid.add(number)
        problems = L.validate_event(obj, producer=obj.get("producer") if isinstance(obj, dict) else L.PRODUCER)
        key = (obj.get("run_id"), obj.get("producer"), obj.get("seq")) if isinstance(obj, dict) else None
        if key is not None and all(part is not None for part in key) and L._is_int(key[2]):
            stream = key[:2]
            if key in seen:
                problems.append("duplicate (run_id, producer, seq)")
            seen.add(key)
            if key[2] <= last_seq.get(stream, 0) and not allow_skips:
                problems.append("seq must increase within a stream")
            last_seq[stream] = max(key[2], last_seq.get(stream, 0))
            t_ns = obj.get("t_ns")
            if L._is_int(t_ns):
                if t_ns < last_t.get(stream, 0):
                    problems.append("t_ns went backwards within a stream")
                last_t[stream] = max(t_ns, last_t.get(stream, 0))
        if problems:
            invalid.add(number)
        reasons.extend(f"line {number}: {p}" for p in problems)
    print(json.dumps({"file": path.name, "lines": lines, "valid": lines - len(invalid), "reasons": reasons[:60]}, ensure_ascii=False))
    return L.EXIT_OK if not reasons else L.EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
