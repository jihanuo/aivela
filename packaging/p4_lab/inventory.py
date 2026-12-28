"""inventory: read-only survey of the build/acceptance host, the pinned tools
and (optionally) a stage directory. Standard library only.

    python run.py inventory --out OUT [--stage STAGE] [--requirements REQ.json]

Nothing here installs, updates or changes anything: tools are only asked for
their version, registry keys and folders are only read, and no file outside
``--out`` is written. Output: ``inventory.json`` with the findings grouped as
``missing`` / ``version_mismatch`` / ``unverified``.
"""
from __future__ import annotations

import importlib.metadata as metadata
import json
import locale
import os
import platform
import re
import shutil
import sys
from pathlib import Path
from typing import Any

try:
    from . import _p4lab as L
except ImportError:  # run as a script: python packaging/p4_lab/run.py
    import _p4lab as L

SCHEMA = "aivela.p4-inventory/1"
WEBVIEW2_KEY = r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
PINNED_OPENCODE_RE = re.compile(r'^OPENCODE_VERSION\s*=\s*"([^"]+)"', re.M)
# Rough sizes used for the budget when a stage or a target directory is not given.
STAGE_ESTIMATE_BYTES = 700 * 1024 * 1024
ZIP_RATIO = 0.4
CARGO_TARGET_ESTIMATE_BYTES = 8 * 1024 ** 3      # full release build of clients/
COMMIT_HEADROOM_BYTES = 2 * 1024 ** 3            # free commit rustc/link need

RECOVERY = [
    {
        "when": "D: (or the drive holding the checkout) runs out of space",
        "symptom": "cargo/rustc fail writing objects, ZIP build stops with a partial file, Windows 1455 may follow",
        "steps": [
            "Stop only the jobs this run started; do not delete other agents' caches or historical artifacts.",
            "Point every new target/temp directory at C: (cargo --target-dir C:/Users/%USER%/p4-target/F-check, TEMP on C:).",
            "Record free space before and after; resume the step that failed only when the drive has at least 10 GB free.",
            "Ask the owner to remove historical deliverables; the lab never removes them by itself.",
        ],
    },
    {
        "when": "Windows error 1455 (ERROR_COMMITMENT_LIMIT: the paging file is too small)",
        "symptom": "link.exe or rustc dies with 1455 while commit charge is near its limit",
        "steps": [
            "Close large processes this run started and retry with fewer jobs (cargo -j 2, then -j 1).",
            "Check commit headroom in inventory.json (budget.memory.commit_available_gib); the lab never changes the page file.",
            "Only the machine owner may raise the page file or set it to system-managed in Windows settings; re-run inventory afterwards.",
            "A failed link leaves no usable artifact: delete only this run's target directory and rebuild from clean.",
        ],
    },
    {
        "when": "a stage fails verification after a repair",
        "symptom": "stage-diff.json lists hash or size mismatches against the frozen manifest",
        "steps": [
            "Do not edit the manifest to match the stage; the manifest is frozen by the mainline.",
            "Rebuild the single component whose digest differs, regenerate its entry and ask the mainline to re-freeze.",
            "Re-run verify-stage on the same run_id series and keep both stage-diff.json files as evidence.",
        ],
    },
]


def _tool(argv: list[str], timeout: float = 30, extra_dirs: tuple[Path, ...] = ()) -> dict:
    """Version of a named tool on PATH (or in one of ``extra_dirs``); nothing else is run."""
    exe = shutil.which(argv[0])
    if not exe:
        for directory in extra_dirs:
            candidate = directory / (argv[0] + ".exe")
            if candidate.is_file():
                exe = str(candidate)
                break
    if not exe:
        return {"status": "missing", "path": None, "version": None, "exit_code": None}
    done = L.run_command([exe, *argv[1:]], timeout=timeout)
    return {"status": "ok" if done["exit_code"] == 0 else "error", "path": exe, "version": done["stdout"].strip()[:120] or None,
            "exit_code": done["exit_code"]}


def _query(key_path: str, root) -> dict:
    try:
        import winreg
        with winreg.OpenKey(root, key_path) as key:
            out = {}
            for name in ("pv", "name", "location"):
                try:
                    out[name] = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    pass
            return out
    except OSError:
        return {}


def webview2() -> dict:
    found: dict[str, Any] = {"status": "missing", "registry": {}, "folders": []}
    if not L.IS_WIN:
        found["status"] = "unsupported"
        return found
    import winreg
    for label, root, path in (("hklm", winreg.HKEY_LOCAL_MACHINE, WEBVIEW2_KEY),
                              ("hklm_wow", winreg.HKEY_LOCAL_MACHINE, "WOW6432Node\\" + WEBVIEW2_KEY),
                              ("hkcu", winreg.HKEY_CURRENT_USER, WEBVIEW2_KEY)):
        value = _query(path, root)
        if value.get("pv"):
            found["registry"][label] = value["pv"]
    base = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "EdgeWebView" / "Application"
    if base.is_dir():
        for entry in sorted(base.iterdir()):
            if entry.is_dir() and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", entry.name):
                found["folders"].append({"version": entry.name, "runtime_present": (entry / "msedgewebview2.exe").is_file()})
    versions = sorted({*found["registry"].values(), *(f["version"] for f in found["folders"] if f["runtime_present"])})
    if versions:
        found["status"] = "present"
        found["version"] = versions[-1]
    return found


def rust_and_msvc(repo_root: Path) -> dict:
    out: dict[str, Any] = {}
    # plain cargo is not on PATH on every host; rustup installs under the user profile.
    cargo_bin = (Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".cargo" / "bin",)
    out["cargo"] = _tool(["cargo", "--version"], extra_dirs=cargo_bin)
    out["rustc"] = _tool(["rustc", "--version"], extra_dirs=cargo_bin)
    out["rustup"] = _tool(["rustup", "show", "active-toolchain"], extra_dirs=cargo_bin)
    # The lock pin: rust-toolchain file(s) and the MSVC toolchain the release used.
    for name in ("rust-toolchain", "rust-toolchain.toml"):
        for base in (repo_root, repo_root / "clients"):
            candidate = base / name
            if candidate.is_file():
                out.setdefault("toolchain_file", {})[str(candidate.relative_to(repo_root))] = candidate.read_text(encoding="utf-8").strip()[:200]
    msvc: dict[str, Any] = {"status": "missing"}
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if vswhere.is_file():
        done = L.run_command([str(vswhere), "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                              "-property", "installationPath"], timeout=60)
        install = done["stdout"].strip().splitlines()[0] if done["stdout"].strip() else ""
        if install and Path(install).is_dir():
            tools = Path(install) / "VC" / "Tools" / "MSVC"
            versions = sorted(p.name for p in tools.iterdir() if p.is_dir()) if tools.is_dir() else []
            cl = next((tools / v / "bin" / "Hostx64" / "x64" / "cl.exe" for v in reversed(versions) if (tools / v / "bin" / "Hostx64" / "x64" / "cl.exe").is_file()), None)
            msvc = {"status": "present" if cl else "missing", "installation": install, "msvc_versions": versions,
                    "cl_x64": str(cl) if cl else None}
        else:
            msvc = {"status": "missing", "vswhere": "no VC Tools x64/x86 installation"}
    else:
        msvc = {"status": "missing", "vswhere": "vswhere.exe not found"}
    out["msvc"] = msvc
    sdk_base = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "Include"
    sdks = []
    if sdk_base.is_dir():
        for entry in sorted(sdk_base.iterdir()):
            if re.fullmatch(r"10\.0\.\d+\.\d+", entry.name):
                sdks.append({"version": entry.name,
                             "um_x64_libs": (sdk_base.parent / "Lib" / entry.name / "um" / "x64" / "kernel32.lib").is_file(),
                             "ucrt_headers": (entry / "ucrt" / "stdio.h").is_file(),
                             "um_headers": (entry / "um" / "Windows.h").is_file()})
    out["windows_sdk"] = {"status": "present" if any(s["um_x64_libs"] for s in sdks) else "missing", "versions": sdks}
    return out


def python_facts() -> dict:
    running = Path(sys.executable)
    out: dict[str, Any] = {
        "project_venv": {"status": "ok", "path": running, "version": sys.version.split()[0], "build": sys.version.split("\n")[0][-20:],
                         "inside_repo": running.is_relative_to(L.REPO_ROOT)},
    }
    system = shutil.which("python")
    if system:
        done = L.run_command([system, "-I", "--version"], timeout=30)
        out["system_python"] = {"status": "ok", "path": system, "version": done["stdout"].strip() or done["stderr"].strip()}
    else:
        out["system_python"] = {"status": "missing"}
    return out


def node_facts() -> dict:
    out = {"node": _tool(["node", "--version"])}
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    out["npm"] = _tool([npm, "--version"]) if npm else {"status": "missing"}
    return out


def git_facts(repo: Path) -> dict:
    if not (repo / ".git").exists():
        return {"status": "missing"}
    head = L.run_command(["git", "-C", str(repo), "rev-parse", "HEAD"], timeout=30)
    branch = L.run_command(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], timeout=30)
    return {"status": "ok", "path": repo, "head": head["stdout"].strip(), "branch": branch["stdout"].strip()}


def stage_facts(stage: Path, signature: bool) -> dict:
    """Key files of a stage with digest, PE facts and (opt-in) signature status."""
    out: dict[str, Any] = {"path": stage, "exists": stage.is_dir(), "key_files": {}, "pinned": {}}
    if not stage.is_dir():
        return out
    count, total = L.tree_size(stage)
    out.update(file_count=count, bytes=total)
    rels = ["Aivela.exe", "WebView2Loader.dll", "VERSION.txt", "check_loopback.py", "Install-Aivela.ps1", "Uninstall-Aivela.ps1",
            "Loopback-Aivela.ps1", "brain/python/python.exe", "brain/python/python312.dll", "brain/python/vcruntime140.dll",
            "brain/python/vcruntime140_1.dll", "resources/opencode.exe"]
    pe_paths: list[Path] = []
    for rel in rels:
        path = stage / rel
        entry: dict[str, Any] = {"present": path.is_file()}
        if path.is_file():
            entry.update(size=path.stat().st_size, sha256=L.sha256_file(path))
            if path.suffix.lower() in (".exe", ".dll"):
                try:
                    pe = L.parse_pe(path)
                    entry["pe"] = {k: pe[k] for k in ("machine", "is_64", "version", "authenticode_bytes")}
                    pe_paths.append(path)
                except (ValueError, OSError) as exc:
                    entry["pe"] = {"error": L.scrub(str(exc))}
        out["key_files"][rel] = entry
    for rel in ("VERSION.txt", ".aivela-installed"):
        path = stage / rel
        if path.is_file():
            out["pinned"][rel] = [line.strip() for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:6]]
    client = L.REPO_ROOT / "src" / "aivela" / "runtime" / "opencode" / "client.py"
    if client.is_file():
        match = PINNED_OPENCODE_RE.search(client.read_text(encoding="utf-8"))
        if match:
            out["pinned"]["opencode_required_by_product"] = match.group(1)
    dll = out["key_files"].get("brain/python/python312.dll", {})
    fixed = (dll.get("pe") or {}).get("version", {}).get("FixedFileVersion", "")
    if fixed:
        # python.org builds encode 3.12.14 as 3.12.14150.<build>: patch = build // 1000.
        parts = fixed.split(".")
        out["pinned"]["python_bundled"] = f"{parts[0]}.{parts[1]}.{int(parts[2]) // 1000}" if len(parts) == 4 else fixed
    # Compare the shipped helper scripts with the working tree (read-only, for diagnosis).
    install_dir = L.REPO_ROOT / "packaging" / "release" / "install"
    for name in ("Install-Aivela.ps1", "Uninstall-Aivela.ps1", "Loopback-Aivela.ps1", "check_loopback.py"):
        shipped, tree = stage / name, install_dir / name
        if shipped.is_file() and tree.is_file():
            out["key_files"][name]["matches_worktree"] = L.sha256_file(shipped) == L.sha256_file(tree)
    if signature and pe_paths:
        out["signatures"] = L.authenticode_statuses(pe_paths)
    return out


def load_requirements(path: Path) -> list[dict]:
    """The A/B dependency list (see README): a JSON array of objects with name/version/kind."""
    data = L.read_json(path)
    if isinstance(data, dict) and "items" in data:
        data = data["items"]
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise L.LabError("requirements must be a JSON array of objects (or {\"items\": [...]})")
    for item in data:
        for key in ("name", "version", "kind"):
            if not isinstance(item.get(key), str) or not item[key]:
                raise L.LabError(f"requirements entry needs string {key}: {item}")
        if item["kind"] not in ("pip", "model", "dll", "exe", "file"):
            raise L.LabError(f"unknown requirements kind {item['kind']!r}")
    return data


def check_requirements(items: list[dict], stage: Path | None) -> list[dict]:
    """Classify every A/B dependency against the stage and the project environment."""
    results = []
    site = (stage / "brain" / "python" / "Lib" / "site-packages") if stage else None
    for item in items:
        name, version, kind = item["name"], item["version"], item["kind"]
        entry = {k: item[k] for k in ("name", "version", "kind", "required_for") if k in item}
        if kind == "pip":
            found = None
            if site and site.is_dir():
                wanted = re.sub(r"[-_.]+", "-", name).lower()
                for dist in site.iterdir():
                    match = re.fullmatch(r"(.+)-(\d.*)\.dist-info", dist.name)
                    if match and re.sub(r"[-_.]+", "-", match.group(1)).lower() == wanted:
                        found = match.group(2)
                        break
            else:
                try:
                    found = metadata.version(name)
                except metadata.PackageNotFoundError:
                    found = None
            entry.update(found=found, status="present" if found == version else ("version_mismatch" if found else "missing"))
        elif kind in ("dll", "exe"):
            rel = item.get("path") or name
            candidates = [stage / rel, Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name] if stage else [Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name]
            hit = next((c for c in candidates if c.is_file()), None)
            found = None
            if hit is not None:
                try:
                    found = L.parse_pe(hit)["version"].get("FileVersion") or L.parse_pe(hit)["version"].get("FixedFileVersion")
                except (ValueError, OSError):
                    found = None
            entry.update(found_path=hit, found=found, status="present" if found == version else ("version_mismatch" if hit else "missing"))
        else:  # model / file: a path with an optional digest
            base = stage or L.REPO_ROOT
            target = Path(item.get("path", name))
            if not target.is_absolute():
                target = base / target
            if not target.is_file():
                entry.update(status="missing", path=target)
            else:
                digest = L.sha256_file(target)
                entry.update(path=target, sha256=digest, size=target.stat().st_size)
                expected = item.get("sha256")
                if expected and expected.lower() != digest:
                    entry["status"] = "version_mismatch"
                else:
                    entry["status"] = "present" if expected else "unverified"
                    if not expected:
                        entry["reason"] = "no sha256 in the list; digest recorded for the mainline to freeze"
        results.append(entry)
    return results


def budget(stage_bytes: int, temp_dir: Path, target_hint: Path | None) -> dict:
    def usage(path: Path) -> dict:
        try:
            usage_ = shutil.disk_usage(path)
        except OSError:
            return {"status": "unavailable"}
        return {"status": "ok", "drive": path.drive, "free_gib": round(usage_.free / 2**30, 2), "total_gib": round(usage_.total / 2**30, 2)}

    need = stage_bytes + int(stage_bytes * ZIP_RATIO) + stage_bytes + CARGO_TARGET_ESTIMATE_BYTES
    memory = L.memory_status()
    target_free = usage(target_hint) if target_hint else {"status": "not_given"}
    checks = {
        "checkout_drive": usage(L.REPO_ROOT),
        "temp_drive": usage(temp_dir),
        "cargo_target_drive": target_free,
        "memory": memory,
    }
    problems = []
    for label, drive in (("checkout_drive", checks["checkout_drive"]), ("temp_drive", checks["temp_drive"]), ("cargo_target_drive", checks["cargo_target_drive"])):
        if drive.get("status") == "ok" and drive["free_gib"] < 10:
            problems.append(f"{label} {drive['drive']} has {drive['free_gib']} GiB free (< 10 GiB)")
    if memory.get("commit_available_gib", 0) < 2:
        problems.append(f"commit headroom {memory.get('commit_available_gib')} GiB (< 2 GiB): Windows 1455 risk")
    if target_free.get("status") == "not_given":
        problems.append("cargo target drive unknown: pass --target-dir C:/Users/%USER%/p4-target/F-check")
    return {
        "estimate": {
            "stage_bytes": stage_bytes, "zip_bytes_estimate": int(stage_bytes * ZIP_RATIO), "install_copy_bytes": stage_bytes,
            "cargo_target_bytes_estimate": CARGO_TARGET_ESTIMATE_BYTES, "total_bytes_estimate": need,
            "commit_headroom_bytes_min": COMMIT_HEADROOM_BYTES,
        },
        "drives": checks,
        "problems": problems,
        "ok": not problems,
        "recovery": RECOVERY,
    }


def collect(out: Path, *, stage: Path | None, requirements: Path | None, signature: bool, events: L.EventStream) -> tuple[dict, int]:
    host: dict[str, Any] = {"windows": L.win_version(), "architecture": os.environ.get("PROCESSOR_ARCHITECTURE"), "machine": platform.machine()}
    ps = L.powershell("$PSVersionTable.PSVersion.ToString()")
    host["powershell"] = ps["stdout"].strip() if ps["status"] == "exited" and ps["stdout"].strip() else "missing"
    admin = L.powershell("([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)")
    host["is_admin"] = admin["stdout"].strip().lower() == "true"
    host["console_encoding"] = locale.getpreferredencoding(False)
    profiles = L.powershell(
        "$ErrorActionPreference='Continue'; $p = Get-NetConnectionProfile; "
        "$o = @($p | ForEach-Object { [pscustomobject]@{ alias=$_.InterfaceAlias; category=$_.NetworkCategory.ToString() } }); "
        "ConvertTo-Json -InputObject $o -Compress")
    try:
        parsed = json.loads(profiles.get("stdout_raw") or "[]")
    except ValueError:
        parsed = []
    host["network_profiles"] = [L.scrub_tree(p) for p in (parsed if isinstance(parsed, list) else [parsed])]

    tools: dict[str, Any] = {"rust": rust_and_msvc(L.REPO_ROOT), "python": python_facts(), "node": node_facts(), "webview2": webview2(), "git": {}}
    for label, repo in (("product", L.REPO_ROOT), ("shared", L.REPO_ROOT.parent / "freefall-windows")):
        tools["git"][label] = git_facts(repo)
    tools["opencode_on_path"] = _tool([shutil.which("opencode"), "--version"]) if shutil.which("opencode") else {"status": "missing"}

    stage_info: dict[str, Any] = {"status": "not_given", "path": stage}
    stage_path = stage.resolve() if stage else None
    if stage_path:
        stage_info = stage_facts(stage_path, signature)
    stage_bytes = stage_info.get("bytes") or STAGE_ESTIMATE_BYTES

    deps: dict[str, Any] = {"submitted": bool(requirements), "source": str(requirements) if requirements else None, "items": []}
    if requirements:
        deps["items"] = check_requirements(load_requirements(requirements), stage_path)

    missing: list[dict] = []
    mismatch: list[dict] = []
    unverified: list[dict] = []

    def group(label: str, status: str | None, detail: Any = None) -> None:
        if status in ("missing", "error"):
            missing.append({"item": label, "detail": detail})
        elif status == "version_mismatch":
            mismatch.append({"item": label, "detail": detail})
        elif status in (None, "unverified", "not_given"):
            unverified.append({"item": label, "detail": detail})

    rust = tools["rust"]
    group("cargo", rust["cargo"]["status"])
    group("rustc", rust["rustc"]["status"])
    group("msvc", rust["msvc"]["status"])
    group("windows_sdk", rust["windows_sdk"]["status"])
    group("node", tools["node"]["node"]["status"])
    group("npm", tools["node"]["npm"]["status"])
    group("webview2_runtime", tools["webview2"]["status"])
    cv = re.search(r"(\d+)\.(\d+)\.(\d+)", rust["cargo"].get("version") or "")
    rv = re.search(r"(\d+)\.(\d+)\.(\d+)", rust["rustc"].get("version") or "")
    if cv and rv and int(rv.group(2)) - int(cv.group(2)) not in (0, 1):
        # cargo 1.N ships with rustc 1.N or 1.N+1; anything else is a mixed toolchain.
        mismatch.append({"item": "rust toolchain", "detail": f"{rust['cargo']['version']} vs {rust['rustc']['version']}"})
    if tools["git"]["shared"]["status"] != "ok":
        missing.append({"item": "shared repo checkout", "detail": tools["git"]["shared"]})
    unverified.append({"item": "code signing", "detail": "no certificate in this phase; stage binaries are unsigned (WebView2Loader.dll is Microsoft-signed)"})
    if not requirements:
        unverified.append({"item": "A/B dependency list", "detail": "not received; see README for the receiving format"})
    if stage_path and not stage_info.get("exists"):
        missing.append({"item": "stage", "detail": str(stage)})
    if stage_info.get("exists"):
        for rel, entry in stage_info["key_files"].items():
            if not entry.get("present"):
                missing.append({"item": f"stage:{rel}", "detail": "file missing"})
            elif entry.get("pe") and entry["pe"].get("machine") not in (None, "x64"):
                mismatch.append({"item": f"stage:{rel}", "detail": f"machine {entry['pe'].get('machine')}"})
        opencode_pe = stage_info["key_files"]["resources/opencode.exe"].get("pe", {}).get("version", {})
        unverified.append({"item": "stage:resources/opencode.exe version", "detail": {
            "pe_file_version": opencode_pe.get("FileVersion") or opencode_pe.get("FixedFileVersion"),
            "required_by_product": stage_info["pinned"].get("opencode_required_by_product"),
            "note": "the PE resource is the Bun compiler version; the OpenCode version is only known at run time (probe)"}})
        for name in ("Install-Aivela.ps1", "Uninstall-Aivela.ps1", "Loopback-Aivela.ps1", "check_loopback.py"):
            if "matches_worktree" in stage_info["key_files"].get(name, {}) and not stage_info["key_files"][name]["matches_worktree"]:
                unverified.append({"item": f"stage:{name} differs from the working tree", "detail": "mainline has uncommitted installer changes; judge against the frozen manifest"})
    for item in deps["items"]:
        group(f"dependency:{item['name']}", item.get("status"), item)

    temp_dir = Path(os.environ.get("TEMP") or os.environ.get("TMP") or ".")
    inventory = {
        "schema": SCHEMA,
        "generated_at": L.now_iso(),
        "run_id": events.run_id,
        "level": "L1",
        "read_only": True,
        "host": host,
        "tools": tools,
        "stage": stage_info,
        "dependencies": deps,
        "groups": {"missing": missing, "version_mismatch": mismatch, "unverified": unverified},
        "budget": budget(stage_bytes, temp_dir, None),
        "not_run": [
            {"item": "signature trust of stage binaries", "reason": "skipped with --no-signature"} if not signature
            else {"item": "OpenCode run-time version", "reason": "static inventory only; run probe for /global/health"},
        ],
    }
    return inventory, (L.EXIT_OK if not missing and not mismatch else L.EXIT_BLOCKED)


def run(stage: Path | None, requirements: Path | None, out: Path, *, signature: bool, events: L.EventStream) -> tuple[dict, int]:
    inventory, code = collect(out, stage=stage, requirements=requirements, signature=signature, events=events)
    inventory = L.scrub_tree(inventory)
    L.write_json(out / "inventory.json", inventory)
    events.emit("install.checked", "ok" if code == L.EXIT_OK else "blocked", level="L1", source="process",
                check="inventory", missing=len(inventory["groups"]["missing"]), version_mismatch=len(inventory["groups"]["version_mismatch"]),
                unverified=len(inventory["groups"]["unverified"]), budget_ok=inventory["budget"]["ok"])
    return inventory, code
