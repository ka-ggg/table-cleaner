#!/usr/bin/env python3
"""PR #26 可复现变异检查：按 scripts/mutation_manifest.json 在仓库副本上应用变异并运行指定回归测试。

用法：
  .venv/bin/python scripts/mutation_check.py --list
  .venv/bin/python scripts/mutation_check.py
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = Path(__file__).resolve().parent / "mutation_manifest.json"


def _json_payload() -> list[dict[str, object]]:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _prepare_copy() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="mutation-check-"))
    ignore = shutil.ignore_patterns(
        ".git", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "build", "dist"
    )
    for name in ("cleaning", "api", "dify-plugin", "tests", "scripts", "pyproject.toml", "app.py"):
        src = ROOT / name
        if src.exists():
            dest = tmp / name
            if src.is_dir():
                shutil.copytree(src, dest, ignore=ignore)
            else:
                shutil.copy2(src, dest)
    (tmp / ".venv").symlink_to(ROOT / ".venv")
    return tmp


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--only", default="", help="comma-separated mutation ids")
    args = parser.parse_args()
    manifest = _json_payload()
    if args.list:
        for item in manifest:
            print(f"{item['id']}\t{item['file']}\t{','.join(item['tests'])}")
        return 0
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    if only:
        manifest = [item for item in manifest if item["id"] in only]
    work = _prepare_copy()
    python = str(work / ".venv" / "bin" / "python")
    survivors: list[str] = []
    skipped: list[str] = []
    try:
        for item in manifest:
            mid = str(item["id"])
            path = work / str(item["file"])
            original = path.read_text(encoding="utf-8")
            old = str(item["old"])
            if old not in original:
                print(f"SKIP {mid}: pattern not found", flush=True)
                skipped.append(mid)
                continue
            path.write_text(original.replace(old, str(item["new"])), encoding="utf-8")
            try:
                proc = subprocess.run(
                    [python, "-m", "pytest", "-q", "-x", "--no-header", "--tb=no", *item["tests"]],
                    cwd=work,
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
            finally:
                path.write_text(original, encoding="utf-8")
            if proc.returncode == 0:
                print(f"SURVIVED {mid}", flush=True)
                survivors.append(mid)
            else:
                print(f"KILLED {mid}", flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"SUMMARY total={len(manifest)} survivors={len(survivors)} skipped={len(skipped)}", flush=True)
    if survivors or skipped:
        print(f"survivors={survivors} skipped={skipped}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
