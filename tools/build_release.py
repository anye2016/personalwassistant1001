#!/usr/bin/env python3
"""Build the release zip with UTF-8 filenames and preserved file modes.

Usage:
    python tools/build_release.py [--version 1.0.3]

Why not `zip -r`: Info-ZIP on Linux may leave the UTF-8 filename flag unset for
non-ASCII entries, so Windows/macOS unzip tools show garbled names such as
"µ£¼µ£║...". Python's zipfile sets the flag itself and copies st_mode into
external_attr, which keeps start.sh / start.command executable after extraction.
"""

from __future__ import annotations

import argparse
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Paths copied as-is, relative to the repository root.
FILES = [
    "run.py",
    "requirements.txt",
    "README.md",
    "start.bat",
    "start.sh",
    "start.command",
    ".gitattributes",
]
TREES = ["app", "docs", "tools"]
# Files inside TREES that are build output, not deliverables.
SKIP_SUFFIXES = (".pyc", ".png")
SKIP_NAMES = {"__pycache__", ".DS_Store"}


def collect(version: str) -> list[Path]:
    items: list[Path] = []
    for name in FILES:
        path = ROOT / name
        if not path.is_file():
            raise SystemExit(f"missing required file: {name}")
        items.append(path)
    for tree in TREES:
        base = ROOT / tree
        if not base.is_dir():
            raise SystemExit(f"missing required directory: {tree}")
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix in SKIP_SUFFIXES or SKIP_NAMES & set(path.parts):
                continue
            if path.name == "build_release.py":
                continue
            items.append(path)
    return items


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="")
    args = parser.parse_args()

    version = args.version or (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    root_name = f"本机工作助手-v{version}"
    out_path = ROOT / "release" / f"{root_name}.zip"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    files = collect(version)
    if out_path.exists():
        out_path.unlink()

    stamp = time.localtime()[:6]
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            arcname = f"{root_name}/{path.relative_to(ROOT).as_posix()}"
            info = zipfile.ZipInfo(arcname, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (path.stat().st_mode & 0xFFFF) << 16
            archive.writestr(info, path.read_bytes())
        info = zipfile.ZipInfo(f"{root_name}/VERSION", date_time=stamp)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (0o100644 & 0xFFFF) << 16
        archive.writestr(info, f"{version}\n".encode("utf-8"))

    print(f"built {out_path} ({out_path.stat().st_size} bytes, {len(files) + 1} entries)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
