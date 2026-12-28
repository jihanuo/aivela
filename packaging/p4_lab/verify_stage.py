"""verify_stage: static verification of a stage directory against the frozen
manifest of the mainline. Nothing in the stage is executed. Standard library only.

    python run.py verify-stage --stage STAGE --manifest MANIFEST --out OUT
                               [--archive ZIP] [--requirements REQ.json] [--strict]

Checks, in order:
  1. manifest shape: frozen by the mainline, every entry has path / size /
     sha256 / source; no path traversal, no duplicate (case-folded) paths.
  2. stage scan: no reparse point (junction / symlink escape), nothing
     unreadable, every PE file is x64.
  3. diff: missing / extra / size / hash / version per file; extra files are
     "unknown origin" and rejected.
  4. DLL closure of every PE file against the directories its loader searches.
  5. embedded UI: the four pages are this round's build (bytes found in
     Aivela.exe or (start, length, sha256) from the manifest), the preview page
     is not embedded, no debug port, secret or personal path in the UI.
  6. stage contents: no test artifacts, personal config or model keys.
  7. optional archive: CRC of every entry, duplicate / traversal entries,
     extracted digests equal to the stage, sidecar .sha256 matches.
  8. optional A/B requirements: every dependency present at the exact version.

Without ``--manifest`` only a *candidate* manifest is written; it is marked
``candidate_only_self_attested`` and can never be used as the frozen manifest
(the tool refuses it): a stage cannot certify itself.

Output: ``stage-diff.json`` (always), ``candidate-manifest.json`` (no frozen
manifest). Exit: 0 verified, 1 rejected, 2 candidate-only / refused manifest.
"""
from __future__ import annotations

import hashlib
import mmap
import os
import re
import stat
import zipfile
from pathlib import Path
from typing import Any

try:
    from . import _p4lab as L
    from . import inventory as INV
except ImportError:  # run as a script: python packaging/p4_lab/run.py
    import _p4lab as L
    import inventory as INV

MANIFEST_SCHEMA = "aivela.p4-stage-manifest/1"
CANDIDATE_TRUST = "candidate_only_self_attested"

# Same exclusions as packaging/release/build_release.py: these never enter the zip.
EXCLUDED_DIR_NAMES = {"Aivela.exe.WebView2", "__pycache__", ".pytest_cache", ".git"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".log"}

REQUIRED_FILES = (
    "Aivela.exe", "WebView2Loader.dll", "brain/python/python.exe", "brain/python/python312.dll",
    "brain/python/vcruntime140.dll", "brain/python/vcruntime140_1.dll", "resources/opencode.exe",
    "check_loopback.py", "Install-Aivela.ps1", "Uninstall-Aivela.ps1", "Loopback-Aivela.ps1",
    "Install.cmd", "Uninstall.cmd", "Check-Loopback.cmd",
)
UI_PAGES = {
    "center.html": "clients/windows-app/ui-next/dist/center.html",
    "floating.html": "clients/windows-app/ui-next/dist/floating.html",
    "quick.html": "clients/windows-app/ui-next/dist/quick.html",
    "confirm.html": "clients/windows-app/ui/confirm.html",
}
UI_TEST_PAGES = ("preview.html",)
VC_RUNTIME = {"vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll", "msvcp140.dll", "msvcp140_1.dll",
              "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll", "concrt140.dll"}
API_SET = re.compile(r"^(api|ext)-ms-win-.*\.dll$", re.I)
SECRET_PATTERNS = (
    ("openai_style_key", re.compile(rb"\bsk-(?!ant-)[A-Za-z0-9]{20,}")),
    ("anthropic_key", re.compile(rb"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("aws_access_key", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(rb"\bAIza[0-9A-Za-z_\-]{30,}")),
    ("github_token", re.compile(rb"\bghp_[A-Za-z0-9]{30,}")),
    ("slack_token", re.compile(rb"\bxox[abp]-[0-9A-Za-z\-]{10,}")),
    ("private_key_block", re.compile(rb"-----BEGIN (RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY( BLOCK)?-----")),
    ("literal_credential_assignment", re.compile(
        rb"(?i)\b[A-Z0-9_]*(API_KEY|SECRET|TOKEN|PASSWORD)\b['\"]?\s*[:=]\s*['\"][A-Za-z0-9_\-+/]{20,}['\"]")),
)
DEBUG_PORT_PATTERNS = (
    "remote-debugging-port", "--inspect=", "--inspect-brk=", "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
    "localhost:5173", "/@vite/client", "react-refresh",
)
PERSONAL_PATH_PATTERNS = (
    re.compile(rb"(?i)c:\\\\users\\\\(?!public|default|all users)[a-z0-9_. -]+", re.I),
    re.compile(rb"(?i)(?<![a-z])/home/[a-z0-9_.-]+/"),
    re.compile(rb"(?i)(?<![a-z])/users/[a-z0-9_.-]+/(?!public)"),
)
TEXT_SUFFIXES = {".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".env", ".txt", ".md", ".xml", ".ps1", ".cmd",
                 ".bat", ".js", ".html", ".css", ".ts", ".tsx", ".py", ".pth", ".spec"}
DATA_SUFFIXES = {".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".env", ".txt", ".xml"}
TEST_NAME = re.compile(r"^(conftest\.py|test_[^/]*\.py|[^/]*_test\.py|pytest\.ini|\.pytest_cache|tox\.ini|fixtures?)$", re.I)
PERSONAL_CONFIG_NAME = re.compile(r"^(auth\.json|opencode\.json|config\.toml|settings\.json|\.env|credentials.*|.*\.sqlite3?|.*\.db)$", re.I)
HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class ManifestError(ValueError):
    """The manifest cannot serve as a trust anchor."""


# ----------------------------------------------------------------- paths
def normalize_rel(raw: Any, *, what: str = "path") -> str:
    """A relative POSIX path inside the stage, or ManifestError."""
    if not isinstance(raw, str) or not raw.strip():
        raise ManifestError(f"{what}: empty")
    text = raw.strip().replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or text.startswith("//"):
        raise ManifestError(f"{what}: absolute path {raw!r}")
    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ManifestError(f"{what}: path traversal {raw!r}")
        if re.search(r'[<>:"|?*\x00]', part):
            raise ManifestError(f"{what}: invalid character in {raw!r}")
        parts.append(part)
    if not parts:
        raise ManifestError(f"{what}: empty after normalization {raw!r}")
    return "/".join(parts)


def fold(path: str) -> str:
    """Windows case-folded key."""
    return path.rstrip("/").casefold()


# ----------------------------------------------------------------- scan
def scan_stage(stage: Path, *, max_files: int = 60_000) -> dict:
    """Every regular file under ``stage``: relative path, size, sha256. Reparse
    points are recorded and never followed."""
    files: dict[str, dict] = {}
    excluded: list[str] = []
    problems: list[dict] = []
    count = 0
    stack = [stage]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError as exc:
            problems.append({"code": "UNREADABLE_DIR", "path": str(current.relative_to(stage)), "detail": L.scrub(str(exc))})
            continue
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                problems.append({"code": "UNREADABLE", "path": L.scrub(entry.path), "detail": L.scrub(str(exc))})
                continue
            rel = Path(entry.path).relative_to(stage).as_posix()
            if L.is_reparse(info):
                problems.append({"code": "REPARSE_POINT", "path": rel, "detail": "junction/symlink in stage; not followed"})
                continue
            if stat.S_ISDIR(info.st_mode):
                if entry.name in EXCLUDED_DIR_NAMES:
                    excluded.append(rel + "/")
                    continue
                stack.append(Path(entry.path))
                continue
            if not stat.S_ISREG(info.st_mode):
                problems.append({"code": "SPECIAL_FILE", "path": rel, "detail": "not a regular file"})
                continue
            if entry.name.lower().endswith(tuple(EXCLUDED_SUFFIXES)):
                excluded.append(rel)
                continue
            count += 1
            if count > max_files:
                problems.append({"code": "TOO_MANY_FILES", "path": rel, "detail": f"more than {max_files} files; scan stopped"})
                stack.clear()
                break
            try:
                digest = L.sha256_file(Path(entry.path))
            except OSError as exc:
                problems.append({"code": "UNREADABLE", "path": rel, "detail": L.scrub(str(exc))})
                continue
            files[rel] = {"size": info.st_size, "sha256": digest, "mtime_ns": info.st_mtime_ns}
    return {"files": files, "excluded": excluded, "problems": problems, "count": len(files),
            "bytes": sum(f["size"] for f in files.values())}


def stage_index(files: dict[str, dict]) -> dict[str, list[str]]:
    """lower-cased file name -> relative paths (for DLL lookups)."""
    index: dict[str, list[str]] = {}
    for rel in files:
        index.setdefault(rel.rsplit("/", 1)[-1].casefold(), []).append(rel)
    return index


# ----------------------------------------------------------------- manifest
def load_manifest(path: Path) -> dict:
    """Load and validate a frozen manifest; raise ManifestError when it cannot
    be a trust anchor (candidate, not frozen, malformed, traversal, duplicates)."""
    try:
        data = L.read_json(path)
    except (OSError, ValueError) as exc:
        raise ManifestError(f"manifest unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError("manifest must be an object")
    if data.get("trust") == CANDIDATE_TRUST or data.get("candidate_only") is True:
        raise ManifestError("CANDIDATE_SELF_ATTEST: a candidate manifest cannot certify a stage; the mainline must freeze it")
    if data.get("frozen") is not True or data.get("frozen_by") != "mainline":
        raise ManifestError("NOT_FROZEN: manifest needs frozen=true and frozen_by=mainline")
    if data.get("schema") != MANIFEST_SCHEMA:
        raise ManifestError(f"schema must be {MANIFEST_SCHEMA}")
    entries = data.get("files")
    if not isinstance(entries, list) or not entries:
        raise ManifestError("files must be a non-empty list")
    seen: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ManifestError("every files[] entry must be an object")
        rel = normalize_rel(entry.get("path"), what="files[].path")
        for key in ("size", "sha256", "source"):
            if key not in entry:
                raise ManifestError(f"{rel}: missing '{key}' (unknown origin is not accepted)")
        if not L._is_int(entry["size"]) or entry["size"] < 0:
            raise ManifestError(f"{rel}: size must be a non-negative integer")
        if not isinstance(entry["sha256"], str) or not HASH_RE.match(entry["sha256"]):
            raise ManifestError(f"{rel}: sha256 must be 64 lower-case hex digits")
        if not isinstance(entry["source"], str) or not entry["source"].strip():
            raise ManifestError(f"{rel}: empty source")
        if fold(rel) in seen:
            raise ManifestError(f"DUPLICATE_PATH: {rel} and {seen[fold(rel)]} name the same file")
        seen[fold(rel)] = rel
        entry["path"] = rel
    data["_index"] = seen
    return data


def check_required(scan: dict) -> list[dict]:
    problems = []
    for rel in REQUIRED_FILES:
        if rel not in scan["files"]:
            problems.append({"code": "REQUIRED_FILE_MISSING", "path": rel})
    return problems


# ----------------------------------------------------------------- diff
def version_of_pe(path: Path) -> dict:
    try:
        return L.parse_pe(path)["version"]
    except (ValueError, OSError):
        return {}


def _versions_equal(claimed: str, found: str | None) -> bool:
    if not found:
        return False
    norm = lambda v: ".".join(part.lstrip("0") or "0" for part in v.strip().split(".")[:4])
    return norm(claimed) == norm(found)


def diff_stage(manifest: dict | None, scan: dict, stage: Path) -> list[dict]:
    problems: list[dict] = []
    problems.extend(scan["problems"])
    problems.extend(check_required(scan))
    if manifest is None:
        return problems
    index = manifest["_index"]
    declared = {fold(entry["path"]): entry for entry in manifest["files"]}
    for key, entry in declared.items():
        rel = entry["path"]
        found = next((f for r, f in scan["files"].items() if fold(r) == key), None)
        actual_rel = next((r for r in scan["files"] if fold(r) == key), rel)
        if found is None:
            problems.append({"code": "MISSING_FILE", "path": rel, "detail": "in manifest, not in stage"})
            continue
        if found["size"] != entry["size"]:
            problems.append({"code": "SIZE_MISMATCH", "path": rel, "detail": {"manifest": entry["size"], "stage": found["size"]}})
        elif found["sha256"] != entry["sha256"].lower():
            problems.append({"code": "HASH_MISMATCH", "path": rel, "detail": {"manifest": entry["sha256"], "stage": found["sha256"]}})
        claimed = entry.get("version")
        if isinstance(claimed, str) and claimed:
            path = stage / actual_rel
            if path.suffix.lower() in (".exe", ".dll", ".pyd"):
                pe = version_of_pe(path)
                ok = _versions_equal(claimed, pe.get("FileVersion")) or _versions_equal(claimed, pe.get("FixedFileVersion")) \
                    or _versions_equal(claimed, pe.get("ProductVersion"))
                if not ok:
                    problems.append({"code": "VERSION_MISMATCH", "path": rel,
                                     "detail": {"manifest": claimed, "stage": pe.get("FileVersion") or pe.get("FixedFileVersion")}})
            elif ".dist-info/" in actual_rel:
                m = re.search(r"-([0-9][^/]*)\.dist-info/", actual_rel)
                if m and m.group(1) != claimed:
                    problems.append({"code": "VERSION_MISMATCH", "path": rel, "detail": {"manifest": claimed, "stage": m.group(1)}})
            elif not entry.get("version_check"):
                problems.append({"code": "VERSION_UNVERIFIABLE", "path": rel, "detail": "claimed version cannot be read statically; set version_check to explain how it is verified"})
    for rel in scan["files"]:
        if fold(rel) not in declared:
            problems.append({"code": "EXTRA_FILE", "path": rel, "detail": "in stage, not in manifest (unknown origin)"})
    return problems


# ----------------------------------------------------------------- DLLs
def loader_dirs(rel: str, files: dict[str, dict] | None = None) -> list[str]:
    """Directories the Windows loader of ``rel`` searches inside the stage.

    Python's own DLL directories (DLLs, pywin32_system32, win32/lib) and the
    ``*.libs`` folders that audit-wheeled packages add with
    ``os.add_dll_directory`` count as loader directories for ``.pyd`` files.
    """
    dirs = {rel.rsplit("/", 1)[0] if "/" in rel else ""}
    if rel.startswith("brain/python/") and not rel.startswith("brain/python/Lib/"):
        dirs.add("brain/python")
        dirs.add("brain/python/DLLs")
    if rel.startswith("brain/python/DLLs/"):
        dirs.update({"brain/python", "brain/python/DLLs", "brain/python/Lib/site-packages/pywin32_system32", "brain/python/Lib/site-packages/win32/lib"})
    if rel.startswith("brain/python/Lib/site-packages/"):
        dirs.update({"brain/python", "brain/python/DLLs", "brain/python/Lib/site-packages/pywin32_system32", "brain/python/Lib/site-packages/win32/lib"})
        if files:
            dirs.update(d.rsplit("/", 1)[0] for d in files if d.rsplit("/", 1)[-1].endswith((".dll", ".pyd")) and ".libs/" in d.casefold())
    return sorted(dirs)


def check_dlls(scan: dict, stage: Path, system32: Path | None = None) -> dict:
    """Closure of every PE file's imports (normal and delay-load).

    ``system32`` is the folder that counts as "Windows provides this"; tests
    point it at an empty directory to make a runtime DLL genuinely missing.
    """
    system32 = system32 or Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    index = stage_index(scan["files"])
    by_dir: dict[str, set[str]] = {}
    for rel in scan["files"]:
        by_dir.setdefault(rel.rsplit("/", 1)[0] if "/" in rel else "", set()).add(rel.rsplit("/", 1)[-1].casefold())
    problems: list[dict] = []
    soft: list[dict] = []
    pe_count = 0
    arch: dict[str, int] = {}
    for rel, info in scan["files"].items():
        if Path(rel).suffix.lower() not in (".exe", ".dll", ".pyd"):
            continue
        try:
            pe = L.parse_pe(stage / rel)
        except (ValueError, OSError) as exc:
            problems.append({"code": "PE_UNREADABLE", "path": rel, "detail": L.scrub(str(exc))})
            continue
        pe_count += 1
        arch[pe["machine"]] = arch.get(pe["machine"], 0) + 1
        in_site = "brain/python/lib/site-packages/" in rel.casefold()
        if pe["machine"] != "x64":
            entry = {"code": "ARCH_MISMATCH", "path": rel, "detail": f"{pe['machine']} in an x64 stage"}
            (soft if in_site else problems).append(entry)
        for name in [*pe["imports"], *pe["delay_imports"]]:
            low = name.casefold()
            if any(low in by_dir.get(d, set()) for d in loader_dirs(rel, scan["files"])):
                continue
            if low in index:
                entry = {"code": "DLL_WRONG_LOCATION", "path": rel, "detail": {"dll": name, "found_in": index[low][:3],
                        "note": "present in stage but outside the loader's search path"}}
                # A .pyd importing another .pyd somewhere in site-packages is
                # resolved by Python's own machinery; a DLL the loader cannot see is not.
                (soft if low.endswith(".pyd") else problems).append(entry)
                continue
            if API_SET.match(name):
                continue
            if (system32 / name).is_file():
                if low in VC_RUNTIME:
                    soft.append({"code": "DLL_NOT_APPLOCAL_MSVC", "path": rel, "detail": {
                        "dll": name, "note": "resolved only from System32: needs the VC++ Redistributable on a clean machine"}})
                continue
            problems.append({"code": "DLL_MISSING", "path": rel, "detail": {"dll": name, "note": "neither in stage nor a Windows system DLL"}})
    return {"pe_files": pe_count, "machines": arch, "problems": problems, "soft": soft}


# ----------------------------------------------------------------- embedded UI
def extract_html_slices(data: mmap.mmap) -> list[tuple[int, int]]:
    """(start, end) of every HTML document embedded in the image."""
    slices = []
    closer = re.compile(rb"(?i)</html>")
    for match in re.finditer(rb"(?i)<!doctype html", data):
        start = match.start()
        end = closer.search(data, start, start + 4_000_000)
        if end:
            slices.append((start, end.end()))
    return slices


def check_ui(exe: Path, ui_source: Path | None, manifest: dict | None) -> dict:
    """The four embedded pages are this round's product and carry no debug port,
    test page, secret or personal path."""
    out: dict[str, Any] = {"pages": {}, "problems": [], "warnings": [], "embedded_html_slices": 0}
    if not exe.is_file():
        out["problems"].append({"code": "UI_EXE_MISSING", "path": exe.name})
        return out
    with exe.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        slices = extract_html_slices(data)
        out["embedded_html_slices"] = len(slices)
        declared = (manifest or {}).get("ui_pages") or {}
        for page, default in UI_PAGES.items():
            entry: dict[str, Any] = {"status": "unverified"}
            source = (ui_source / page) if ui_source else L.REPO_ROOT / default
            if page in declared:
                spec = declared[page]
                start_marker = spec.get("start", "").encode("utf-8")
                at = data.find(start_marker) if start_marker else -1
                if at < 0:
                    entry.update(status="failed", code="UI_PAGE_NOT_EMBEDDED")
                else:
                    length = int(spec.get("length", 0))
                    digest = hashlib.sha256(data[at:at + length]).hexdigest()
                    if digest != spec.get("sha256"):
                        entry.update(status="failed", code="UI_PAGE_HASH_MISMATCH", sha256=digest)
                    else:
                        entry.update(status="ok", sha256=digest, length=length)
            elif source.is_file():
                content = source.read_bytes()
                at = data.find(content)
                if at < 0:
                    # Not this round's build: look for the page by its doctype and title to describe what is embedded.
                    entry.update(status="failed", code="UI_PAGE_NOT_EMBEDDED",
                                 detail="the page built in this round is not in the executable (older build or not embedded)")
                else:
                    entry.update(status="ok", sha256=hashlib.sha256(content).hexdigest(), length=len(content),
                                 start=content[:48].decode("utf-8", "replace"), source=str(source.relative_to(L.REPO_ROOT)) if source.is_relative_to(L.REPO_ROOT) else str(source))
            else:
                entry.update(status="unverified", detail="no ui source and no manifest entry")
            if entry["status"] == "failed":
                out["problems"].append({"code": entry["code"], "path": page, "detail": entry.get("detail", entry.get("sha256"))})
            elif entry["status"] == "unverified":
                out["problems"].append({"code": "UI_SOURCE_UNAVAILABLE", "path": page, "detail": entry["detail"]})
            out["pages"][page] = entry
        for page in UI_TEST_PAGES:
            source = (ui_source / page) if ui_source else L.REPO_ROOT / "clients/windows-app/ui-next/dist" / page
            if source.is_file() and data.find(source.read_bytes()) >= 0:  # mmap has no "in" for bytes
                out["problems"].append({"code": "UI_TEST_ARTIFACT_EMBEDDED", "path": page})
        # Scan the embedded documents and the whole image for what must never ship.
        for start, end in slices:
            doc = data[start:end]
            hits = [p for p in DEBUG_PORT_PATTERNS if p.encode() in doc]
            if hits:
                out["problems"].append({"code": "DEBUG_PORT_IN_UI", "path": f"slice@{start}", "detail": hits})
            for label, pattern in SECRET_PATTERNS[:7]:
                if pattern.search(doc):
                    out["problems"].append({"code": "SECRET_IN_UI", "path": f"slice@{start}", "detail": label})
            for pattern in PERSONAL_PATH_PATTERNS:
                hit = pattern.search(doc)
                if hit:
                    out["problems"].append({"code": "PERSONAL_PATH_IN_UI", "path": f"slice@{start}", "detail": L.scrub(hit.group(0).decode("utf-8", "replace"))})
        hits = [p for p in DEBUG_PORT_PATTERNS if data.find(p.encode()) >= 0]
        if hits:
            out["problems"].append({"code": "DEBUG_PORT_IN_BINARY", "path": exe.name, "detail": hits})
        for label, pattern in SECRET_PATTERNS[:6]:
            if pattern.search(data):
                out["problems"].append({"code": "SECRET_IN_BINARY", "path": exe.name, "detail": label})
        for pattern in PERSONAL_PATH_PATTERNS:
            hit = pattern.search(data)
            if hit:
                out["warnings"].append({"code": "PERSONAL_PATH_IN_BINARY", "path": exe.name, "detail": L.scrub(hit.group(0).decode("utf-8", "replace"))})
        try:
            pe = L.parse_pe(exe)
            out["authenticode_bytes"] = pe["authenticode_bytes"]
        except (ValueError, OSError):
            out["authenticode_bytes"] = None
            out["warnings"].append({"code": "UI_EXE_NOT_PE", "path": exe.name, "detail": "Aivela.exe is not a readable PE file"})
    return out


# ----------------------------------------------------------------- contents
def scan_contents(scan: dict, stage: Path, *, strict: bool) -> tuple[list[dict], list[dict]]:
    problems: list[dict] = []
    warnings: list[dict] = []
    for rel, info in scan["files"].items():
        low = rel.casefold()
        name = rel.rsplit("/", 1)[-1]
        in_site = "brain/python/lib/site-packages/" in low
        parts = [p for p in low.split("/") if p]
        if not in_site and any(TEST_NAME.match(p) for p in parts):
            problems.append({"code": "TEST_ARTIFACT_IN_STAGE", "path": rel})
        if low.endswith(".pdb"):
            (problems if strict else warnings).append({"code": "DEBUG_SYMBOL_IN_STAGE", "path": rel})
        if not in_site and PERSONAL_CONFIG_NAME.match(name):
            problems.append({"code": "PERSONAL_CONFIG_IN_STAGE", "path": rel})
        if info["size"] > 1_000_000:
            continue
        suffix = Path(name).suffix.casefold()
        scan_it = (suffix in DATA_SUFFIXES) or (not in_site and suffix in TEXT_SUFFIXES) or name in (".env",)
        if not scan_it:
            continue
        try:
            blob = (stage / rel).read_bytes()
        except OSError:
            continue
        for label, pattern in SECRET_PATTERNS:
            hit = pattern.search(blob)
            if hit:
                problems.append({"code": "SECRET_IN_STAGE", "path": rel, "detail": label})
                break
    return problems, warnings


# ----------------------------------------------------------------- archive
def check_archive(archive: Path, scan: dict) -> dict:
    """CRC of every entry, duplicate/traversal/link entries, digests vs the stage."""
    out: dict[str, Any] = {"path": archive, "entries": 0, "problems": [], "crc_errors": [], "duplicates": [], "traversal": [],
                           "hash_mismatch": [], "missing_in_stage": [], "top": None, "sidecar": None}
    sidecar = archive.with_name(archive.name + ".sha256")
    if sidecar.is_file():
        claimed = sidecar.read_text(encoding="utf-8").split()[0].lower()
        actual = L.sha256_file(archive)
        out["sidecar"] = {"sha256": actual, "matches": claimed == actual}
        if claimed != actual:
            out["problems"].append({"code": "ARCHIVE_DIGEST_MISMATCH", "path": archive.name, "detail": {"sidecar": claimed, "actual": actual}})
    else:
        out["sidecar"] = {"sha256": L.sha256_file(archive), "matches": None, "note": "no .sha256 sidecar"}
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        seen: dict[str, int] = {}
        tops: dict[str, int] = {}
        for info in infos:
            out["entries"] += 1
            name = info.filename
            try:
                rel = normalize_rel(name, what="zip entry")
            except ManifestError as exc:
                out["traversal"].append({"name": name, "detail": str(exc)})
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                out["traversal"].append({"name": name, "detail": "symlink entry"})
                continue
            if info.is_dir():
                continue
            if rel.casefold() in seen:
                out["duplicates"].append({"name": name, "first": seen[rel.casefold()]})
                continue
            seen[rel.casefold()] = 1
            top = rel.split("/", 1)[0] if "/" in rel else ""
            tops[top] = tops.get(top, 0) + 1
            inner = rel[len(top) + 1:] if top and "/" in rel else rel
            hasher = hashlib.sha256()
            try:
                with zf.open(info) as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        hasher.update(block)
            except (zipfile.BadZipFile, OSError, EOFError) as exc:
                out["crc_errors"].append({"name": name, "detail": str(exc)[:200]})
                continue
            digest = hasher.hexdigest()
            found = scan["files"].get(inner)
            if found is None:
                out["missing_in_stage"].append(inner)
            elif found["sha256"] != digest:
                out["hash_mismatch"].append({"name": inner, "archive": digest, "stage": found["sha256"]})
        out["top"] = max(tops, key=tops.get) if tops else None
    if out["traversal"]:
        out["problems"].append({"code": "ARCHIVE_TRAVERSAL", "path": archive.name, "detail": out["traversal"][:5]})
    if out["duplicates"]:
        out["problems"].append({"code": "ARCHIVE_DUPLICATE_ENTRY", "path": archive.name, "detail": out["duplicates"][:5]})
    if out["crc_errors"]:
        out["problems"].append({"code": "ARCHIVE_CRC", "path": archive.name, "detail": out["crc_errors"][:5]})
    if out["hash_mismatch"]:
        out["problems"].append({"code": "ARCHIVE_HASH_MISMATCH", "path": archive.name, "detail": out["hash_mismatch"][:5]})
    if out["missing_in_stage"]:
        out["problems"].append({"code": "ARCHIVE_FILE_NOT_IN_STAGE", "path": archive.name, "detail": out["missing_in_stage"][:5]})
    out["crc_ok"] = not out["crc_errors"]
    return out


# ----------------------------------------------------------------- candidate
def classify(rel: str) -> str:
    low = rel.casefold()
    if low.endswith((".exe", ".dll", ".pyd")):
        return "pe-binary"
    if ".dist-info/" in low:
        return "python-dist"
    if low.startswith("brain/python/"):
        return "python-runtime"
    if low.startswith("resources/"):
        return "engine"
    return "package-file"


def candidate_manifest(stage: Path, scan: dict, ui: dict) -> dict:
    """What the mainline reviews and freezes. Never a trust anchor by itself."""
    pinned: dict[str, Any] = {}
    version_file = stage / "VERSION.txt"
    if version_file.is_file():
        pinned["VERSION.txt"] = [line.strip() for line in version_file.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:6]]
    python_dll = stage / "brain/python/python312.dll"
    if python_dll.is_file():
        fixed = version_of_pe(python_dll).get("FixedFileVersion", "")
        parts = fixed.split(".")
        pinned["python"] = f"{parts[0]}.{parts[1]}.{int(parts[2]) // 1000}" if len(parts) == 4 else None
    client = L.REPO_ROOT / "src/aivela/runtime/opencode/client.py"
    if client.is_file():
        m = INV.PINNED_OPENCODE_RE.search(client.read_text(encoding="utf-8"))
        if m:
            pinned["opencode_required_by_product"] = m.group(1)
    files = []
    for rel in sorted(scan["files"]):
        info = scan["files"][rel]
        entry: dict[str, Any] = {"path": rel, "size": info["size"], "sha256": info["sha256"], "source": "UNCLASSIFIED: fill in before freezing"}
        entry["kind"] = classify(rel)
        if entry["kind"] == "pe-binary":
            pe = version_of_pe(stage / rel)
            try:
                pe_facts = L.parse_pe(stage / rel)
            except (ValueError, OSError):
                pe_facts = {}
            entry["machine"] = pe_facts.get("machine")
            entry["signed"] = bool(pe_facts.get("authenticode_bytes"))
            ver = pe.get("FileVersion") or pe.get("FixedFileVersion")
            if ver:
                entry["pe_version"] = ver
        if entry["kind"] == "python-dist":
            m = re.search(r"-([0-9][^/]*)\.dist-info/", rel)
            if m and rel.endswith("METADATA"):
                entry["version"] = m.group(1)
        files.append(entry)
    return {
        "schema": MANIFEST_SCHEMA,
        "trust": CANDIDATE_TRUST,
        "candidate_only": True,
        "frozen": False,
        "frozen_by": None,
        "note": "Generated by verify-stage from the stage itself. NOT A TRUST ANCHOR: the mainline must review every source and version, "
                "set frozen=true and frozen_by=mainline, and store the result outside the stage. verify-stage refuses this file as a manifest.",
        "generated_at": L.now_iso(),
        "stage": stage,
        "file_count": len(files),
        "bytes": scan["bytes"],
        "excluded_from_package": scan["excluded"][:200],
        "pinned": pinned,
        "ui_pages": {page: {"start": e["start"], "length": e["length"], "sha256": e["sha256"]}
                     for page, e in ui["pages"].items() if e.get("status") == "ok"},
        "files": files,
    }


# ----------------------------------------------------------------- run
def verify(stage: Path, *, manifest_path: Path | None, out: Path, archive: Path | None, requirements: Path | None,
           ui_source: Path | None, strict: bool, events: L.EventStream | None) -> tuple[dict, int]:
    report: dict[str, Any] = {"schema": "aivela.p4-stage-diff/1", "generated_at": L.now_iso(), "run_id": events.run_id if events else None,
                              "stage": stage, "level": "L1", "static_only": True, "problems": [], "warnings": []}
    if not stage.is_dir():
        report["verdict"] = "rejected"
        report["problems"].append({"code": "STAGE_MISSING", "path": str(stage)})
        L.write_json(out / "stage-diff.json", report)
        return report, L.EXIT_BLOCKED
    stage = stage.resolve()
    scan = scan_stage(stage)
    report["scan"] = {"count": scan["count"], "bytes": scan["bytes"], "excluded": scan["excluded"][:200],
                      "excluded_count": len(scan["excluded"]), "problems": len(scan["problems"])}
    manifest: dict | None = None
    manifest_error: str | None = None
    if manifest_path is not None:
        try:
            manifest = load_manifest(manifest_path)
        except ManifestError as exc:
            manifest_error = str(exc)
    problems: list[dict] = []
    warnings: list[dict] = []
    problems.extend(diff_stage(manifest, scan, stage))
    dll = check_dlls(scan, stage)
    problems.extend(dll["problems"])
    (problems if strict else warnings).extend(dll["soft"])
    report["dll"] = {"pe_files": dll["pe_files"], "machines": dll["machines"], "fatal": len(dll["problems"]), "warnings": len(dll["soft"])}
    ui = check_ui(stage / "Aivela.exe", ui_source, manifest)
    problems.extend(ui["problems"])
    warnings.extend(ui["warnings"])
    report["ui"] = ui
    content_problems, content_warnings = scan_contents(scan, stage, strict=strict)
    problems.extend(content_problems)
    warnings.extend(content_warnings)
    if archive:
        arch = check_archive(archive, scan)
        problems.extend(arch["problems"])
        report["archive"] = {k: v for k, v in arch.items() if k != "problems"}
    if requirements:
        try:
            items = INV.check_requirements(INV.load_requirements(requirements), stage)
        except L.LabError as exc:
            items = []
            problems.append({"code": "REQUIREMENTS_UNREADABLE", "detail": str(exc)})
        report["requirements"] = items
        for item in items:
            if item["status"] != "present":
                problems.append({"code": "DEPENDENCY_" + item["status"].upper(), "path": item["name"], "detail": {"required": item["version"], "found": item.get("found")}})
    else:
        warnings.append({"code": "REQUIREMENTS_NOT_GIVEN", "detail": "no A/B dependency list; dependencies unverified"})
    report["problems"] = problems
    report["warnings"] = warnings
    if manifest is None:
        candidate = candidate_manifest(stage, scan, ui)
        L.write_json(out / "candidate-manifest.json", candidate)
        report["verdict"] = "candidate_only"
        report["trust"] = CANDIDATE_TRUST
        report["note"] = ("No frozen manifest: only a candidate manifest was generated. A stage cannot certify itself; "
                          "the mainline freezes it and re-runs verify-stage with --manifest.") if manifest_error is None else f"manifest refused: {manifest_error}"
        if manifest_error:
            report["verdict"] = "rejected"
            report["problems"].insert(0, {"code": "MANIFEST_REFUSED", "detail": manifest_error})
        code = L.EXIT_BLOCKED
    elif problems:
        report["verdict"] = "rejected"
        code = L.EXIT_FAIL
    else:
        report["verdict"] = "verified"
        code = L.EXIT_OK
    if strict and warnings and code == L.EXIT_OK:
        code = L.EXIT_FAIL
    report = L.scrub_tree(report)
    L.write_json(out / "stage-diff.json", report)
    if events:
        events.emit("install.checked", "ok" if report["verdict"] == "verified" else ("failed" if report["verdict"] == "rejected" else "blocked"),
                    level="L1", source="oracle" if manifest else "process", check="verify-stage", verdict=report["verdict"],
                    problems=len(problems), warnings=len(warnings), files=scan["count"], manifest="frozen" if manifest else "none",
                    archive="checked" if archive else "none")
    return report, code
