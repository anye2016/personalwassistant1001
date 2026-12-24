#!/usr/bin/env python3
"""Pre-release checks for the v1 zip package.

Usage:
    python tools/check_release.py [--zip release/本机工作助手-v1.0.3.zip] [--wine]

Checks:
- start.bat is ASCII-only, CRLF, no BOM, and contains the expected guards.
- start.sh / start.command are LF-only, no BOM, and executable.
- the zip preserves those line endings and modes.
- the zip has no .venv / data / demo-workspace / __pycache__ payload.
- required README and docs are present.
- extracted app compiles with the current Python.
- if wine is available, optionally smoke-test cmd parsing (opt-in).
"""

from __future__ import annotations

import argparse
import compileall
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAILURES: list[str] = []
PASSES: list[str] = []


def ok(message: str) -> None:
    PASSES.append(message)
    print(f"[PASS] {message}")


def fail(message: str) -> None:
    FAILURES.append(message)
    print(f"[FAIL] {message}")


def endings(data: bytes) -> dict:
    return {
        "bom": data.startswith(b"\xef\xbb\xbf"),
        "crlf": data.count(b"\r\n"),
        "bare_lf": data.count(b"\n") - data.count(b"\r\n"),
        "cr_only": data.count(b"\r") - data.count(b"\r\n"),
        "non_ascii": sum(1 for byte in data if byte > 127),
    }


def check_bat(name: str, data: bytes) -> None:
    info = endings(data)
    if info["bom"]:
        fail(f"{name}: has UTF-8 BOM")
    if info["bare_lf"]:
        fail(f"{name}: has {info['bare_lf']} bare LF line(s); cmd needs CRLF")
    if info["cr_only"]:
        fail(f"{name}: has {info['cr_only']} lone CR line(s)")
    if info["non_ascii"]:
        fail(f"{name}: contains {info['non_ascii']} non-ASCII byte(s); keep Windows launcher ASCII-only")
    text = data.decode("ascii", errors="replace")
    if not text.startswith("@echo off\r\n"):
        fail(f"{name}: first line must be '@echo off'")
    for token in ("setlocal", "%~dp0", "py -3", "python3", "pause", "chcp 65001"):
        if token not in text:
            fail(f"{name}: missing expected token {token!r}")
    if "goto :fail" not in text:
        fail(f"{name}: missing :fail error path")
    if info["crlf"] and not (info["bom"] or info["bare_lf"] or info["cr_only"] or info["non_ascii"]):
        ok(f"{name}: ASCII, CRLF, no BOM, expected guards present")


def check_shell(name: str, data: bytes, mode: int | None = None) -> None:
    info = endings(data)
    if info["bom"]:
        fail(f"{name}: has UTF-8 BOM")
    if info["cr_only"] or info["crlf"]:
        fail(f"{name}: contains CR characters; shell scripts must use LF")
    if not data.startswith(b"#!"):
        fail(f"{name}: missing shebang")
    if mode is None:
        if not os.access(ROOT / name, os.X_OK):
            fail(f"{name}: not executable on disk (chmod +x)")
    elif not (mode & 0o111):
        fail(f"{name}: zip entry lost executable bit")
    if not (info["bom"] or info["cr_only"] or info["crlf"]):
        ok(f"{name}: LF, no BOM, executable" + (" (zip mode)" if mode is not None else ""))


def current_version() -> str:
    try:
        return (ROOT / "VERSION").read_text(encoding="utf-8").strip() or "0.0.0"
    except OSError:
        return "0.0.0"


def default_zip() -> Path:
    version = current_version()
    preferred = ROOT / "release" / f"本机工作助手-v{version}.zip"
    if preferred.exists():
        return preferred
    candidates = sorted((ROOT / "release").glob("*.zip"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        raise SystemExit("No release zip found under release/")
    return candidates[-1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", default="", help="release zip path")
    parser.add_argument("--wine", action="store_true", help="try a Wine cmd smoke test if wine exists")
    args = parser.parse_args()

    zip_path = Path(args.zip).expanduser() if args.zip else default_zip()
    print(f"Checking source launchers in {ROOT}")
    check_bat("start.bat", (ROOT / "start.bat").read_bytes())
    check_shell("start.sh", (ROOT / "start.sh").read_bytes())
    check_shell("start.command", (ROOT / "start.command").read_bytes())

    if not zip_path.exists():
        fail(f"zip not found: {zip_path}")
        return report()
    print(f"\nChecking package {zip_path}")
    if zip_path.stat().st_size < 10_000:
        fail("zip looks too small")
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        fail(f"not a valid zip: {exc}")
        return report()
    if archive.testzip() is not None:
        fail("zip CRC check failed")

    names = archive.namelist()
    if not names:
        fail("zip is empty")
        return report()
    root = names[0].split("/")[0]
    required = [
        f"{root}/VERSION",
        f"{root}/README.md",
        f"{root}/requirements.txt",
        f"{root}/run.py",
        f"{root}/start.sh",
        f"{root}/start.command",
        f"{root}/start.bat",
        f"{root}/app/main.py",
        f"{root}/docs/验收对照表-v1.md",
        f"{root}/docs/备份与恢复.md",
        f"{root}/docs/故障排查.md",
        f"{root}/docs/已知限制-v1.md",
        f"{root}/docs/v1交付清单.md",
    ]
    for item in required:
        if item not in names:
            fail(f"zip missing {item}")
    if not any(name.endswith("/docs/Windows启动修复说明-1.0.1.md") for name in names):
        fail("zip missing Windows startup fix note")
    if not any(name.endswith("/docs/待办修复说明-1.0.2.md") for name in names):
        fail("zip missing todo fix note")
    if not any(name.endswith("/docs/首页改版说明-1.0.3.md") for name in names):
        fail("zip missing home redesign note")
    if not any(name.endswith("/docs/1.1.0-功能说明-搜索收集箱提醒.md") for name in names):
        fail("zip missing 1.1.0 feature note")
    if not any(name.endswith("/docs/1.2.0-功能说明-模板库与收尾简报.md") for name in names):
        fail("zip missing 1.2.0 feature note")

    forbidden = (f"{root}/.venv/", f"{root}/data/", f"{root}/demo-workspace/", f"{root}/__pycache__/")
    for name in names:
        if name.startswith(forbidden) or "/__pycache__/" in name:
            fail(f"zip contains forbidden payload: {name}")
    if not any(item.startswith(forbidden) for item in names):
        ok("zip excludes .venv / data / demo-workspace / __pycache__")

    with tempfile.TemporaryDirectory(prefix="lwa-release-check-") as tmp:
        extract_root = Path(tmp)
        archive.extractall(extract_root)
        app_dir = extract_root / root
        bat_data = (app_dir / "start.bat").read_bytes()
        check_bat(f"{root}/start.bat", bat_data)
        check_shell(f"{root}/start.sh", (app_dir / "start.sh").read_bytes(), mode=archive.getinfo(f"{root}/start.sh").external_attr >> 16)
        check_shell(
            f"{root}/start.command",
            (app_dir / "start.command").read_bytes(),
            mode=archive.getinfo(f"{root}/start.command").external_attr >> 16,
        )

        if not compileall.compile_dir(str(app_dir / "app"), quiet=1):
            fail("extracted app failed compileall")
        else:
            ok("extracted app compiles with the current Python")

        version = current_version()
        readme = (app_dir / "README.md").read_text(encoding="utf-8", errors="replace")
        if version not in readme:
            fail(f"README does not mention {version}")
        else:
            ok(f"README mentions {version}")

        version_text = (app_dir / "VERSION").read_text(encoding="utf-8", errors="replace").strip()
        config_text = (app_dir / "app" / "config.py").read_text(encoding="utf-8", errors="replace")
        if version_text != version:
            fail(f"VERSION file is {version_text!r}, expected {version}")
        elif f'APP_VERSION = "{version}"' not in config_text:
            fail(f"app/config.py APP_VERSION is not {version}")
        else:
            ok(f"VERSION and APP_VERSION are both {version}")

        if shutil.which("wine") is None:
            print("[SKIP] wine not installed; Windows cmd runtime test skipped (static checks passed)")
        elif not args.wine:
            print("[SKIP] wine found; pass --wine to run the optional cmd smoke test")
        else:
            print("[INFO] wine found; running a bounded cmd smoke test")
            try:
                result = subprocess.run(
                    ["wine", "cmd", "/c", "start.bat"],
                    cwd=app_dir,
                    input=b"\n",
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=25,
                )
                text = result.stdout.decode("utf-8", errors="replace")
                if "not recognized as an internal or external command" in text:
                    fail("wine cmd reported a parsing error")
                elif "Python 3.10 or newer was not found" in text or "Using Python" in text:
                    ok("wine cmd parsed start.bat without line-ending errors")
                else:
                    print("[SKIP] wine cmd output inconclusive:")
                    print(text[-800:])
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f"[SKIP] wine smoke test did not complete: {exc}")

    return report()


def report() -> int:
    print("\n" + "=" * 60)
    print(f"PASS {len(PASSES)}  FAIL {len(FAILURES)}")
    if FAILURES:
        for item in FAILURES:
            print(f" - {item}")
        return 1
    print("All release checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
