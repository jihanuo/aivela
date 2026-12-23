#!/usr/bin/env python3
"""Assemble a release bundle and a channel/platform-agnostic release manifest.

Current preview (Windows x64):
    python packaging/release/build_release.py \
        --version 0.1.0 --channel dev-preview --platform windows-x64 \
        --stage-dir clients/windows-app/packaging/out/Aivela-win-x64 --out dist/release

The same entry point is reserved for later artifacts (MSI, dmg, AppImage, deb):
pass --asset already-built-file --kind msi|dmg|AppImage|deb instead of
--stage-dir. Platform availability and reserved artifact kinds are recorded in
the manifest so the release channel, stable promotion and multi-platform matrix
can evolve without changing consumers of the manifest schema.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import shutil
import sys
import zipfile

EXCLUDE_DIRS = {"Aivela.exe.WebView2", "__pycache__", ".pytest_cache", ".git"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log"}
DEFAULT_REPO = "https://github.com/jihanuo/aivela"

PLATFORMS = {
    "windows-x64": {
        "label": "Windows 10 / 11 x64",
        "minimum_os": "Windows 10 x64 / Windows 11 x64",
        "status": "reserved",
        "reserved_kinds": ["portable-zip", "signed-exe", "msi"],
        "requirements": ["Microsoft Edge WebView2 Runtime"],
    },
    "macos-arm64": {
        "label": "macOS (Apple silicon)",
        "minimum_os": "macOS 14+",
        "status": "reserved",
        "reserved_kinds": ["dmg"],
        "requirements": [],
    },
    "macos-x64": {
        "label": "macOS (Intel)",
        "minimum_os": "macOS 14+",
        "status": "reserved",
        "reserved_kinds": ["dmg"],
        "requirements": [],
    },
    "linux-x86_64": {
        "label": "Linux x86_64",
        "minimum_os": "Ubuntu 22.04+",
        "status": "reserved",
        "reserved_kinds": ["AppImage", "deb"],
        "requirements": [],
    },
}

CHANNELS = {
    "dev-preview": {
        "label": "Developer Preview",
        "prerelease": True,
        "tag_suffix": "-dev-preview",
        "purpose": "Early unsigned or lightly signed builds for evaluation and feedback.",
    },
    "rc": {
        "label": "Release Candidate",
        "prerelease": True,
        "tag_suffix": "-rc",
        "purpose": "Feature-complete candidates for final validation before stable.",
    },
    "stable": {
        "label": "Stable",
        "prerelease": False,
        "tag_suffix": "",
        "purpose": "Supported production release; signed artifacts and upgrade path required.",
    },
}


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def channel_tag(version: str, channel: str) -> str:
    suffix = CHANNELS[channel]["tag_suffix"]
    return f"v{version}{suffix}"


def build_zip(stage: pathlib.Path, zip_path: pathlib.Path, top_name: str) -> int:
    if not stage.is_dir():
        raise SystemExit(f"stage directory does not exist: {stage}")
    if not (stage / "Aivela.exe").is_file():
        raise SystemExit(f"stage has no Aivela.exe: {stage}")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = zip_path.with_suffix(zip_path.suffix + ".partial")
    count = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(stage.rglob("*")):
            rel = path.relative_to(stage)
            if any(part in EXCLUDE_DIRS for part in rel.parts):
                continue
            if path.is_file():
                if path.suffix.lower() in EXCLUDE_SUFFIXES:
                    continue
                zf.write(path, arcname=str(pathlib.PurePosixPath(top_name, *rel.parts)))
                count += 1
                if count % 1000 == 0:
                    print(f"  zipped {count} files ...", flush=True)
    tmp.replace(zip_path)
    return count


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", required=True, help="release version, e.g. 0.1.0")
    ap.add_argument("--channel", default="dev-preview", choices=sorted(CHANNELS))
    ap.add_argument("--platform", default="windows-x64", choices=sorted(PLATFORMS))
    ap.add_argument("--stage-dir", help="folder to zip for portable-zip artifacts")
    ap.add_argument("--asset", help="already-built artifact file for future MSI/dmg/AppImage/deb")
    ap.add_argument("--kind", default="portable-zip", help="artifact kind: portable-zip, msi, dmg, AppImage, deb")
    ap.add_argument("--asset-name", help="artifact file name for --asset")
    ap.add_argument("--out", default="dist/release", help="output directory")
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--commit", default="", help="git commit SHA the release is built from")
    ap.add_argument("--tag", default="", help="override the computed tag")
    ap.add_argument("--published-at", default="", help="YYYY-MM-DD; defaults to today (UTC)")
    ap.add_argument("--release-notes", default="", help="repo-relative release notes path")
    args = ap.parse_args()

    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tag = args.tag or channel_tag(args.version, args.channel)
    channel_meta = CHANNELS[args.channel]
    published = args.published_at or dt.date.today().isoformat()

    artifacts = []
    short_platform = {"windows-x64": "win-x64"}.get(args.platform, args.platform)
    if args.stage_dir:
        stage = pathlib.Path(args.stage_dir)
        top = args.asset_name or f"Aivela-{tag}-{short_platform}"
        if top.endswith(".zip"):
            top = top[:-4]
        zip_name = f"Aivela-{tag}-{short_platform}-portable.zip"
        zip_path = out / zip_name
        print(f"packaging {stage} -> {zip_path}")
        n = build_zip(stage, zip_path, top)
        print(f"  {n} files -> {zip_path.stat().st_size / (1024*1024):.1f} MiB")
        artifacts.append({
            "name": zip_name,
            "kind": "portable-zip",
            "platform": args.platform,
            "size_bytes": zip_path.stat().st_size,
            "sha256": sha256_file(zip_path),
            "zip_root": top,
            "entrypoint": f"{top}/Aivela.exe",
            "installer_script": f"{top}/Install.cmd",
            "install_method": "Per-user installer script (unsigned) or run Aivela.exe directly",
        })
    else:
        if not args.asset:
            raise SystemExit("provide --stage-dir for portable-zip or --asset for a prebuilt artifact")
        asset = pathlib.Path(args.asset)
        if not asset.is_file():
            raise SystemExit(f"missing asset: {asset}")
        name = args.asset_name or asset.name
        dest = out / name
        if asset.resolve() != dest.resolve():
            shutil.copy2(asset, dest)
        artifacts.append({
            "name": name,
            "kind": args.kind,
            "platform": args.platform,
            "size_bytes": dest.stat().st_size,
            "sha256": sha256_file(dest),
            "install_method": args.kind,
        })

    platforms = {}
    for pid, meta in PLATFORMS.items():
        entry = dict(meta)
        own = [a for a in artifacts if a["platform"] == pid]
        entry["artifacts"] = own
        entry["status"] = "preview" if own and args.channel == "dev-preview" else ("available" if own else "reserved")
        if own:
            entry["signing"] = "unsigned"
            if args.platform == "windows-x64":
                entry["installer"] = "Install.cmd (per-user) + portable Aivela.exe"
        platforms[pid] = entry

    manifest = {
        "schema_version": 1,
        "manifest_kind": "aivela-release-manifest",
        "product": "Aivela",
        "assistant": "Aivie",
        "version": args.version,
        "tag": tag,
        "channel": args.channel,
        "channel_label": channel_meta["label"],
        "prerelease": channel_meta["prerelease"],
        "release_stage": "developer-preview" if args.channel == "dev-preview" else args.channel,
        "release_title": f"Aivela {tag} — {channel_meta['label']}" + (" (Windows x64)" if args.platform == "windows-x64" else ""),
        "published_at": published,
        "source": {
            "repository": args.repo,
            "commit": args.commit,
            "license": "MIT",
            "release_notes_file": args.release_notes or None,
        },
        "artifacts": artifacts,
        "platforms": platforms,
        "channels": CHANNELS,
        "requirements": {
            "runtime": ["Windows 10 / 11 x64", "Microsoft Edge WebView2 Runtime"] if args.platform == "windows-x64" else [],
            "api_keys": "No API or provider key is bundled; bring your own model key or configure the bundled agent engine.",
        },
        "limitations": [
            "Developer preview; unsigned Windows build (SmartScreen may warn).",
            "No MSI/system-wide installer, auto-update or code signing yet.",
            "macOS and Linux builds are reserved for a later release ticket.",
            "Verified real-device scope is documented in docs/website-claims.md.",
        ],
        "checksums_file": "SHA256SUMS.txt",
    }
    manifest_name = f"aivela-{tag}-manifest.json"
    (out / manifest_name).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    sums = []
    for path in sorted(out.iterdir()):
        if path.is_file() and path.name != "SHA256SUMS.txt":
            sums.append(f"{sha256_file(path)}  {path.name}")
    (out / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")

    print("release files:")
    for p in sorted(out.iterdir()):
        print(f"  {p.name}  {p.stat().st_size} bytes")
    print(f"manifest: {manifest_name}")
    print(f"tag: {tag}  prerelease={channel_meta['prerelease']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
