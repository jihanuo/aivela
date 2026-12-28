"""plan-install: an installation plan, its firewall-rule check and its rollback.
Nothing is installed, upgraded, repaired or uninstalled here. Standard library
only.

    python run.py plan-install --stage STAGE --target DISPOSABLE_ROOT --out OUT [--stage-diff D] [--snapshot S]
    python run.py matrix-plan --snapshot snapshot.json --stage STAGE --target-root DISPOSABLE_ROOT --out OUT

Outputs: ``install-plan.json``, ``rollback.md``, P4.1 ``install.checked`` and
``loopback.checked`` events (through the caller's stream); ``matrix-plan`` also
writes ``matrix.csv``. The plan proves it wrote nothing outside ``--out`` by
hashing the target's parent tree before and after (``writes_outside_out``).

Rule policy (E20 / 12.1): an approved fixed-directory repair may own exactly
two inbound rules, Public, TCP, program = the installed brain\\python\\python.exe
and resources\\opencode.exe, local AND remote 127.0.0.1 only, enabled, edge
traversal blocked, firewall left on. Everything else (wildcards, Any, shared
Python, WebView2, LAN ranges, extra or missing rules, other groups) is refused.

The rule evaluation is a pure function over rule records so it is tested with
fixtures: ``evaluate_rules(rules, target)`` and ``evaluate_uninstall(before,
after, target)``.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
from pathlib import Path
from typing import Any

try:
    from . import _p4lab as L
except ImportError:  # run as a script: python packaging/p4_lab/run.py
    import _p4lab as L

SCHEMA = "aivela.p4-install-plan/1"
RULE_PROGRAMS = ("python", "opencode")  # Loopback-Aivela.ps1: "$group-<exe name without extension>"
LOOPBACK_ONLY = ["127.0.0.1"]
SCENARIOS = ("fresh-install", "upgrade-in-place", "reinstall-duplicate", "repair-refused", "repair-approved-fixed-dir", "uninstall-and-conflict")
NETWORKS = ("Public", "Private")
LAYOUTS = ("portable", "fixed")
FORBIDDEN_PROGRAM_HINTS = ("webview", "msedgewebview2", "node.exe", "pythonw", "wscript", "powershell", "cmd.exe", "any")
GIB = 1024 ** 3


def group_id(target: Path | str) -> str:
    return L.dir_hash_id(target)


def expected_rules(target: Path, gid: str) -> dict[str, str]:
    return {f"{gid}-python": str(target / "brain" / "python" / "python.exe"), f"{gid}-opencode": str(target / "resources" / "opencode.exe")}


def _wild(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower() in ("any", "*", "", "all"))


def _list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [str(v).strip() for v in value if str(v).strip()]


def evaluate_rules(rules: list[dict], target: Path, *, firewall_profiles: dict | None = None) -> dict:
    """Judge the firewall rules that concern ``target``.

    ``rules`` are records as exported by the snapshot (name, group, program,
    direction, action, profile, enabled, local, remote, protocol, edge).
    Returns a verdict: ok (exactly the two expected rules, nothing else in the
    group), missing (no rule for the group), conflict (anything else).
    """
    gid = group_id(target)
    expected = expected_rules(target, gid)
    mine = [r for r in rules if (r.get("group") or "") == f"Aivela-Loopback-{gid}"]
    problems: list[dict] = []
    if not mine:
        return {"verdict": "missing", "group": f"Aivela-Loopback-{gid}", "problems": [{"code": "RULE_MISSING", "detail": "no rule in the group"}], "rules": []}
    problems: list[dict] = []
    if firewall_profiles is not None and firewall_profiles.get("Public") is False:
        problems.append({"code": "FIREWALL_DISABLED", "detail": "Public profile is off; the rules would be meaningless and the machine is open"})
    seen: set[str] = set()
    for rule in mine:
        name = rule.get("name") or ""
        seen.add(name.casefold())
        want = expected.get(name)
        program = (rule.get("program") or "").strip()
        if want is None:
            problems.append({"code": "RULE_UNEXPECTED", "rule": name, "detail": "rule in the group is not one of the two allowed"})
            continue
        if _wild(program) or any(ch in program for ch in "*?[%]"):
            problems.append({"code": "RULE_PROGRAM_WILDCARD", "rule": name, "detail": L.scrub(program)})
        elif not L.same_path(program, want):
            problems.append({"code": "RULE_PROGRAM_CONFLICT", "rule": name, "detail": {"expected": L.scrub(want), "found": L.scrub(program)}})
        base = Path(program).name.casefold() if program else ""
        if base not in ("python.exe", "opencode.exe") or any(h in program.casefold() for h in FORBIDDEN_PROGRAM_HINTS):
            problems.append({"code": "RULE_PROGRAM_FORBIDDEN", "rule": name, "detail": L.scrub(program)})
        if str(rule.get("direction", "")).lower() != "inbound":
            problems.append({"code": "RULE_DIRECTION", "rule": name, "detail": rule.get("direction")})
        if str(rule.get("action", "")).lower() != "allow":
            problems.append({"code": "RULE_ACTION", "rule": name, "detail": rule.get("action")})
        profile = _list(rule.get("profile"))
        if not profile or any(p.lower() != "public" for p in profile):
            problems.append({"code": "RULE_PROFILE", "rule": name, "detail": rule.get("profile")})
        enabled = rule.get("enabled")
        if not (enabled is True or str(enabled).lower() == "true"):
            problems.append({"code": "RULE_DISABLED", "rule": name, "detail": enabled})
        if str(rule.get("protocol", "")).upper() != "TCP":
            problems.append({"code": "RULE_PROTOCOL", "rule": name, "detail": rule.get("protocol")})
        local, remote = _list(rule.get("local")), _list(rule.get("remote"))
        if local != LOOPBACK_ONLY or remote != LOOPBACK_ONLY:
            problems.append({"code": "RULE_ADDRESS_SCOPE", "rule": name, "detail": {"local": local, "remote": remote}})
        edge = str(rule.get("edge", rule.get("edge_traversal", ""))).lower()
        if edge != "block":
            problems.append({"code": "RULE_EDGE_TRAVERSAL", "rule": name, "detail": rule.get("edge")})
    for name in expected:
        if name.casefold() not in seen:
            problems.append({"code": "RULE_MISSING", "rule": name, "detail": "one of the two necessary rules is absent"})
    return {"verdict": "conflict" if problems else "ok", "group": f"Aivela-Loopback-{gid}", "problems": problems, "rules": mine}


def other_group_rules(rules: list[dict], target: Path) -> list[dict]:
    gid = f"Aivela-Loopback-{group_id(target)}"
    return [r for r in rules if (r.get("group") or "").startswith("Aivela-Loopback-") and r.get("group") != gid]


def evaluate_uninstall(before: dict, after: dict, target: Path) -> dict:
    """What an uninstall must leave behind: nothing of this install, everything else.

    ``before`` / ``after`` are snapshots (rules, registry, targets, user_data).
    """
    problems: list[dict] = []
    gid = f"Aivela-Loopback-{group_id(target)}"
    left = [r for r in after.get("rules", []) if (r.get("group") or "") == gid]
    if left:
        problems.append({"code": "UNINSTALL_RULE_RESIDUAL", "detail": [r.get("name") for r in left]})
    lost = [r.get("name") for r in other_group_rules(before.get("rules", []), target)
            if r.get("name") not in {x.get("name") for x in after.get("rules", [])}]
    if lost:
        problems.append({"code": "UNINSTALL_TOUCHED_OTHER_GROUP", "detail": lost})
    after_targets = after.get("targets", {})
    target_state = next((v for k, v in after_targets.items() if L.same_path(k, target)), {})
    if target_state.get("exists"):
        problems.append({"code": "UNINSTALL_DIR_REMAINS", "detail": L.scrub(str(target))})
    reg_after = (after.get("registry") or {}).get("install_location")
    if reg_after and L.same_path(reg_after, target):
        problems.append({"code": "UNINSTALL_REGISTRY_REMAINS", "detail": L.scrub(reg_after)})
    if before.get("user_data") is not None and after.get("user_data") is not None and before["user_data"] != after["user_data"]:
        problems.append({"code": "UNINSTALL_USER_DATA_CHANGED", "detail": "manifest of the user data folder differs"})
    return {"verdict": "conflict" if problems else "ok", "problems": problems}


# ----------------------------------------------------------------- snapshot
def collect_snapshot(stage: Path, targets: list[Path]) -> dict:
    """Read-only facts the plan needs (same shape as matrix.ps1 -Mode DryRun)."""
    script = r"""
$ErrorActionPreference = 'Continue'
$rules = @()
foreach ($store in @('PersistentStore','ActiveStore')) {
  Get-NetFirewallRule -PolicyStore $store -ErrorAction SilentlyContinue | Where-Object { $_.Group -like 'Aivela-Loopback-*' } | ForEach-Object {
    $app = $_ | Get-NetFirewallApplicationFilter; $addr = $_ | Get-NetFirewallAddressFilter; $port = $_ | Get-NetFirewallPortFilter
    $rules += [pscustomobject]@{ name=$_.Name; group=$_.Group; program=$app.Program; direction=$_.Direction.ToString(); action=$_.Action.ToString();
      profile=$_.Profile.ToString(); enabled=$_.Enabled.ToString(); local=@($addr.LocalAddress); remote=@($addr.RemoteAddress);
      protocol=$port.Protocol; edge=$_.EdgeTraversalPolicy.ToString(); store=$store }
  }
}
$fw = @{}; Get-NetFirewallProfile | ForEach-Object { $fw[$_.Name] = $_.Enabled }
$np = @(Get-NetConnectionProfile | ForEach-Object { [pscustomobject]@{ alias=$_.InterfaceAlias; category=$_.NetworkCategory.ToString() } })
$procs = @(Get-CimInstance Win32_Process -Filter "Name='Aivela.exe' OR Name='python.exe' OR Name='opencode.exe'" | ForEach-Object { [pscustomobject]@{ pid=$_.ProcessId; parent=$_.ParentProcessId; name=$_.Name; path=$_.ExecutablePath } })
$reg = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Aivela' -ErrorAction SilentlyContinue
$targets = @{}
foreach ($t in $__targets) { $targets[$t] = [pscustomobject]@{ exists=(Test-Path -LiteralPath $t -PathType Container); has_exe=(Test-Path -LiteralPath (Join-Path $t 'Aivela.exe') -PathType Leaf); marker=$(if (Test-Path -LiteralPath (Join-Path $t '.aivela-installed')) { (Get-Content -LiteralPath (Join-Path $t '.aivela-installed') -TotalCount 1) } else { $null }) } }
[pscustomobject]@{ firewall_profiles=$fw; network_profiles=$np; rules=$rules; processes=$procs;
  registry=[pscustomobject]@{ uninstall_key_present=($null -ne $reg); install_location=$reg.InstallLocation; display_version=$reg.DisplayVersion };
  targets=$targets } | ConvertTo-Json -Depth 6 -Compress
"""
    # PowerShell 5.1 has no command-line way to pass an array of paths: embed it as a literal.
    literal = "@(" + ",".join("'" + str(t).replace("'", "''") + "'" for t in targets) + ")"
    script = "$__targets = " + literal + "\n" + script
    done = L.powershell(script, timeout=180)
    if done["status"] != "exited" or done["exit_code"] != 0:
        raise L.LabError(f"snapshot failed: {done['stderr'][-300:]}")
    try:
        return json.loads(done.get("stdout_raw") or "{}")
    except ValueError as exc:
        raise L.LabError(f"snapshot unreadable: {exc}") from exc


# ----------------------------------------------------------------- plan
def tree_manifest(root: Path, *, limit: int = 20_000) -> dict[str, list[int]]:
    """(relative path -> [size, mtime_ns]) of a directory tree, no reparse points."""
    out: dict[str, list[int]] = {}
    if not root.exists():
        return out
    stack = [root]
    while stack and len(out) < limit:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            rel = Path(entry.path).relative_to(root).as_posix()
            if L.is_reparse(info):
                out[rel] = [-1, 0]
            elif entry.is_dir(follow_symlinks=False):
                out[rel + "/"] = [0, info.st_mtime_ns]
                stack.append(Path(entry.path))
            else:
                out[rel] = [info.st_size, info.st_mtime_ns]
    return out


def stage_version(stage: Path) -> str | None:
    version = stage / "VERSION.txt"
    if version.is_file():
        lines = version.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        return lines[0].strip() if lines else None
    return None


def planned_commands(stage: Path, target: Path, scenario: str, *, allow_loopback: bool) -> list[str]:
    ps = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File"
    install = f'{ps} "{stage}\\Install-Aivela.ps1" -Silent -NoShortcuts -NoRegistry -NoLaunch -InstallDir "{target}"'
    if scenario == "fresh-install":
        return [install, f'"{target}\\Check-Loopback.cmd" --quiet']
    if scenario in ("upgrade-in-place", "reinstall-duplicate"):
        return [install, f'"{target}\\Check-Loopback.cmd" --quiet']
    if scenario == "repair-refused":
        return [install, f'"{target}\\Check-Loopback.cmd" --quiet   # expected exit 1 + readable guidance; no rule added']
    if scenario == "repair-approved-fixed-dir":
        return [install + (" -AllowLoopback" if allow_loopback else ""), f'{ps} "{target}\\Loopback-Aivela.ps1" -Action Check', f'"{target}\\Check-Loopback.cmd" --quiet']
    if scenario == "uninstall-and-conflict":
        return [f'{ps} "{target}\\Uninstall-Aivela.ps1" -Silent -NoRegistry -InstallDir "{target}"']
    return []


def preconditions(scenario: str, layout: str, target: Path, stage: Path, snapshot: dict | None, stage_verified: bool) -> tuple[list[dict], list[str]]:
    """(checks, failed codes) before a scenario may start."""
    checks: list[dict] = []
    failed: list[str] = []
    target_text = next((k for k in ((snapshot or {}).get("targets") or {}) if L.same_path(k, target)), None)
    info = ((snapshot or {}).get("targets") or {}).get(target_text) if target_text else None
    if info is None:
        info = {"exists": target.is_dir(), "has_exe": (target / "Aivela.exe").is_file(),
                "marker": (target / ".aivela-installed").read_text(encoding="utf-8").splitlines()[0] if (target / ".aivela-installed").is_file() else None}
    if L.same_path(target, stage):
        # Never install onto (or from) the stage itself, whether or not the folder exists yet.
        checks.append({"check": "target is not the stage", "ok": False})
        failed.append("TARGET_IS_STAGE")
    else:
        checks.append({"check": "target is not the stage", "ok": True})
    real_default = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Aivela"
    if real_default and L.same_path(target, real_default):
        checks.append({"check": "target is not the default user install", "ok": False})
        failed.append("TARGET_DEFAULT_INSTALL")
    else:
        checks.append({"check": "target is not the default user install", "ok": True})
    if scenario == "fresh-install":
        empty_or_absent = (not target.exists()) or (target.is_dir() and not any(target.iterdir()))
        checks.append({"check": "target empty or absent", "ok": empty_or_absent})
        if not empty_or_absent:
            failed.append("TARGET_NOT_EMPTY")
    if scenario in ("upgrade-in-place", "reinstall-duplicate", "repair-refused", "repair-approved-fixed-dir", "uninstall-and-conflict"):
        ok = bool(info.get("has_exe")) and bool(info.get("marker"))
        checks.append({"check": "existing installation at target (Aivela.exe + .aivela-installed)", "ok": ok})
        if not ok:
            failed.append("NO_EXISTING_INSTALL")
    procs = (snapshot or {}).get("processes") or []
    running = [p for p in procs if (p.get("path") and (str(p["path"]).casefold().startswith(str(target).casefold().rstrip("\\") + "\\")
                                                         or str(p["path"]).casefold().startswith(str(stage).casefold().rstrip("\\") + "\\")))]
    checks.append({"check": "no Aivela/python/opencode process from target or stage", "ok": not running, "pids": [p.get("pid") for p in running]})
    if running:
        failed.append("PROCESS_RUNNING")
    checks.append({"check": "stage verified against a frozen manifest", "ok": stage_verified})
    if not stage_verified:
        failed.append("STAGE_UNVERIFIED")
    if layout == "fixed" and scenario == "repair-approved-fixed-dir":
        gid = group_id(target)
        rules = (snapshot or {}).get("rules") or []
        verdict = evaluate_rules(rules, target, firewall_profiles=(snapshot or {}).get("firewall_profiles"))
        checks.append({"check": "no conflicting rule in the target's group", "ok": verdict["verdict"] != "conflict", "verdict": verdict["verdict"]})
        if verdict["verdict"] == "conflict":
            failed.append("RULE_CONFLICT")
    return checks, failed


def rollback_steps(target: Path, scenario: str, layout: str) -> list[str]:
    gid = group_id(target)
    steps = [f"1. Stop only processes whose executable is under {L.scrub(str(target))} (verify path, then stop by PID)."]
    if layout == "fixed":
        steps.append(f"2. If rules in group Aivela-Loopback-{gid} exist: an administrator removes exactly that group "
                     f"(Remove-NetFirewallRule -PolicyStore PersistentStore -Group 'Aivela-Loopback-{gid}'); never touch other groups or the firewall state.")
        steps.append(f"3. Run Uninstall-Aivela.ps1 -Silent -NoRegistry -InstallDir \"{L.scrub(str(target))}\" (or delete the disposable target tree).")
        steps.append("4. Re-run matrix.ps1 -Mode DryRun: the group must be gone, other groups unchanged, %APPDATA%\\Aivela untouched (compare the user-data manifest).")
    else:
        steps.append("2. Portable layout: delete the extracted disposable directory; no rule, registry or shortcut exists.")
        steps.append("3. Verify no Aivela.exe / opencode.exe process remains and no listener on its ports (probe residual).")
    return steps


def plan(stage: Path, target: Path, out: Path, *, stage_diff: Path | None, snapshot: Path | None, events: L.EventStream | None) -> tuple[dict, int]:
    stage = stage.resolve()
    target = Path(os.path.abspath(target))
    before = tree_manifest(target.parent if target.parent.exists() else target)
    reasons: list[str] = []
    result: dict[str, Any] = {"schema": SCHEMA, "generated_at": L.now_iso(), "run_id": events.run_id if events else None,
                              "stage": stage, "target": target, "level": "L1", "authorization": "not_granted", "executed": False}
    stage_verified = False
    if stage_diff is not None:
        try:
            diff = L.read_json(stage_diff)
            stage_verified = diff.get("verdict") == "verified" and L.same_path(diff.get("stage", ""), stage)
        except (OSError, ValueError):
            stage_verified = False
    result["stage"] = {"path": stage, "exists": stage.is_dir(), "version": stage_version(stage), "verified": stage_verified}
    if not stage.is_dir():
        reasons.append("STAGE_MISSING")
    if not stage_verified:
        reasons.append("STAGE_UNVERIFIED")
    snap: dict | None = None
    if snapshot is not None:
        try:
            snap = L.read_json(snapshot)
        except (OSError, ValueError) as exc:
            reasons.append("SNAPSHOT_UNREADABLE")
            result["snapshot_error"] = L.scrub(str(exc))
    if snap is None and stage.is_dir():
        try:
            snap = collect_snapshot(stage, [target])
        except L.LabError as exc:
            reasons.append("SNAPSHOT_FAILED")
            result["snapshot_error"] = L.scrub(str(exc))
    checks, failed = preconditions("fresh-install", "fixed", target, stage, snap, stage_verified)
    result["preconditions"] = checks
    result["preconditions_failed"] = failed
    if out.resolve().is_relative_to(target) or target.resolve().is_relative_to(out.resolve()):
        reasons.append("OUT_OVERLAPS_TARGET")
    gid = group_id(target)
    result["loopback_group"] = f"Aivela-Loopback-{gid}"
    rules_verdict = None
    if snap is not None:
        rules_verdict = evaluate_rules(snap.get("rules") or [], target, firewall_profiles=snap.get("firewall_profiles"))
        result["loopback"] = {"group": f"Aivela-Loopback-{gid}", "verdict": rules_verdict["verdict"], "problems": L.scrub_tree(rules_verdict["problems"]),
                              "firewall_profiles": snap.get("firewall_profiles"),
                              "network_profiles": snap.get("network_profiles"),
                              "other_groups": sorted({r.get("group") for r in other_group_rules(snap.get("rules") or [], target) if r.get("group")})}
    result["authorization_required"] = [
        "one-time disposable test machine or snapshot (user has not authorized install/upgrade/repair/uninstall this round)",
        "install into a disposable root under the matrix target root only",
        "for repair-approved-fixed-dir only: explicit UAC consent for the two program rules (never inherited from a previous round)",
    ]
    result["planned_commands"] = {scenario: planned_commands(stage, target, scenario, allow_loopback=False) for scenario in SCENARIOS}
    result["expected_diff"] = {
        "files": "stage file count/bytes copied into target; .aivela-installed = VERSION.txt first line",
        "registry": "none (-NoRegistry)", "shortcuts": "none (-NoShortcuts)", "launch": "none (-NoLaunch)",
        "firewall": f"none unless repair-approved; then exactly two rules in Aivela-Loopback-{gid}",
        "user_data": "%APPDATA%\\Aivela untouched (compare manifest before/after when a disposable profile is used)",
    }
    result["rollback"] = rollback_steps(target, "fresh-install", "fixed")
    result["status"] = "blocked" if (reasons or failed) else "planned"
    result["reasons"] = sorted(set(reasons + failed))
    after = tree_manifest(target.parent if target.parent.exists() else target)
    result["writes_outside_out"] = [] if before == after else ["target parent tree changed during planning"]
    result = L.scrub_tree(result)
    L.write_json(out / "install-plan.json", result)
    (out / "rollback.md").write_text(
        "# Rollback (plan-install, nothing executed)\n\n"
        f"Target: `{L.scrub(str(target))}`  \nGroup: `Aivela-Loopback-{gid}`  \nStatus: **{result['status']}**\n\n"
        "## Minimal steps\n\n" + "\n".join(result["rollback"]) + "\n\n"
        "## Rule state observed (read-only)\n\n"
        f"```json\n{json.dumps(result.get('loopback', {'note': 'no snapshot'}), ensure_ascii=False, indent=2)[:4000]}\n```\n\n"
        "The lab never removes rules, directories or registry keys by itself; every step above is for the operator.\n",
        encoding="utf-8", newline="\n")
    if events:
        events.emit("install.checked", "blocked" if result["status"] != "planned" else "ok", level="L1", source="process", check="plan-install",
                    stage_verified=stage_verified, reasons=result["reasons"], target_kind="disposable", writes_outside_out=0 if not result["writes_outside_out"] else len(result["writes_outside_out"]))
        if rules_verdict is not None:
            events.emit("loopback.checked", "ok" if rules_verdict["verdict"] == "ok" else ("failed" if rules_verdict["verdict"] == "conflict" else "blocked"),
                        level="L1", source="process", check="rules", group=f"Aivela-Loopback-{gid}", verdict=rules_verdict["verdict"],
                        problems=[p["code"] for p in rules_verdict["problems"]],
                        firewall=snap.get("firewall_profiles"))
    return result, (L.EXIT_OK if result["status"] == "planned" else L.EXIT_BLOCKED)


# ----------------------------------------------------------------- matrix
CSV_COLUMNS = ("cell_id", "network_type", "network_observed", "layout", "scenario", "version", "stage_verified", "authorization",
               "preconditions_failed", "planned_action", "executed", "result", "first_failure", "retest", "rollback_step")


def matrix(snapshot: dict, stage: Path, target_root: Path, out: Path, *, events: L.EventStream | None) -> tuple[dict, int]:
    observed = sorted({p.get("category") for p in snapshot.get("network_profiles") or [] if p.get("category")})
    version = stage_version(stage)
    stage_verified = False
    cells: list[dict] = []
    for network in NETWORKS:
        for layout in LAYOUTS:
            for scenario in SCENARIOS:
                cell_id = f"{network}-{layout}-{scenario}"
                target = (target_root / cell_id / "Aivela") if layout == "fixed" else (target_root / cell_id / "portable" / "Aivela-<top>")
                if layout == "portable" and scenario == "repair-approved-fixed-dir":
                    # The approved repair is defined for a fixed install directory only.
                    cells.append({"cell_id": cell_id, "network_type": network, "network_observed": observed, "layout": layout, "scenario": scenario,
                                  "version": version, "stage_verified": stage_verified, "authorization": "not_applicable",
                                  "preconditions_failed": ["FIXED_DIRECTORY_ONLY"], "planned_action": [], "executed": False,
                                  "result": "not_applicable", "first_failure": None, "retest": None, "rollback_step": "delete the extracted disposable directory"})
                    continue
                checks, failed = preconditions(scenario, layout, target, stage, snapshot, stage_verified)
                archive = snapshot.get("archive")
                if layout == "portable":
                    # No Install script: the zip is extracted into a disposable folder and run from there.
                    if not archive:
                        failed = sorted(set(failed) or []) or []
                        checks.append({"check": "portable archive known (snapshot.archive)", "ok": False})
                        failed.append("ARCHIVE_NOT_GIVEN")
                    if scenario == "upgrade-in-place":
                        checks.append({"check": "a second (newer) archive for the in-place upgrade", "ok": False})
                        failed.append("SECOND_ARCHIVE_NOT_GIVEN")
                    planned = ([f'Expand-Archive -LiteralPath "{L.scrub(str(archive))}" -DestinationPath "{L.scrub(str(target.parent))}"']
                               if archive else ["<archive not given>"])
                    if scenario in ("fresh-install", "reinstall-duplicate", "upgrade-in-place"):
                        planned.append(f'"{L.scrub(str(target))}\\Check-Loopback.cmd" --quiet   # no rule, no launch')
                    elif scenario == "repair-refused":
                        planned = [f'"{L.scrub(str(target))}\\Check-Loopback.cmd" --quiet   # consent refused: expect exit 1 + guidance, no rule']
                    elif scenario == "uninstall-and-conflict":
                        planned = [f'Remove-Item -LiteralPath "{L.scrub(str(target.parent))}" -Recurse   # only this disposable folder; fixed installs untouched']
                else:
                    planned = planned_commands(stage, target, scenario, allow_loopback=False)
                # No cell may act this round: a failed precondition names the first failure, otherwise the missing authorization does.
                result = "blocked_precondition" if failed else "blocked_authorization"
                cell = {"cell_id": cell_id, "network_type": network, "network_observed": observed, "layout": layout, "scenario": scenario,
                        "version": version, "stage_verified": stage_verified, "authorization": "not_granted",
                        "preconditions_failed": failed, "preconditions": checks, "planned_action": planned,
                        "target": target, "executed": False, "result": result, "first_failure": failed[0] if failed else None, "retest": None,
                        "rollback_step": rollback_steps(target, scenario, layout)[-1]}
                if layout == "fixed":
                    verdict = evaluate_rules(snapshot.get("rules") or [], target, firewall_profiles=snapshot.get("firewall_profiles"))
                    cell["loopback"] = {"verdict": verdict["verdict"], "problems": [p["code"] for p in verdict["problems"]]}
                cells.append(cell)
    result = {"schema": "aivela.p4-matrix/1", "generated_at": L.now_iso(), "run_id": events.run_id if events else None,
              "stage": stage, "target_root": target_root, "version": version, "stage_verified": stage_verified,
              "network_observed": observed, "cells": L.scrub_tree(cells), "executed_any": False,
              "authorization": "not_granted (no install/upgrade/repair/uninstall authorized this round)"}
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for cell in result["cells"]:
        writer.writerow({k: (json.dumps(cell.get(k), ensure_ascii=False) if isinstance(cell.get(k), (list, dict, bool)) else cell.get(k)) for k in CSV_COLUMNS})
    (out / "matrix.csv").write_text(buffer.getvalue(), encoding="utf-8", newline="")
    lines = ["# Rollback plan (matrix dry-run; nothing executed)", "",
             f"Target root: `{L.scrub(str(target_root))}`; network observed: {', '.join(observed) or 'unknown'}; stage verified: {stage_verified}", "",
             "Roll back in reverse order of installation, one cell at a time; never touch a group, directory or registry key that is not the cell's own.", ""]
    for cell in result["cells"]:
        if cell["result"] == "not_applicable":
            continue
        lines.append(f"## {cell['cell_id']}")
        lines.append(f"- status: {cell['result']} ({', '.join(cell['preconditions_failed']) or 'preconditions satisfied'})")
        for step in rollback_steps(target_root / cell["cell_id"] / "Aivela", cell["scenario"], cell["layout"]):
            lines.append(f"- {step}")
        if cell.get("loopback"):
            lines.append(f"- rule verdict before any action: {cell['loopback']['verdict']} {cell['loopback']['problems']}")
        lines.append("")
    (out / "rollback.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    L.write_json(out / "matrix.json", result)
    L.write_json(out / "snapshot.json", snapshot)  # scrubbed copy of what matrix.ps1 read
    if events:
        for cell in result["cells"]:
            if cell["result"] == "not_applicable":
                continue
            events.emit("install.checked", "blocked", level="L1", source="process", check="matrix", cell=cell["cell_id"],
                        network=cell["network_type"], authorization=cell["authorization"], first_failure=cell["first_failure"])
            if cell.get("loopback"):
                events.emit("loopback.checked", "ok" if cell["loopback"]["verdict"] == "ok" else "failed" if cell["loopback"]["verdict"] == "conflict" else "blocked",
                            level="L1", source="process", check="rules", cell=cell["cell_id"], verdict=cell["loopback"]["verdict"])
    return result, L.EXIT_BLOCKED
