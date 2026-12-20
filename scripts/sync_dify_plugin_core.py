#!/usr/bin/env python3
"""把根目录 ``cleaning/`` 的运行时文件同步进 ``dify-plugin/cleaning/``。

- 唯一事实源是根目录 ``cleaning/``；插件包内的副本是构建期生成物（不入库）。
- 只复制运行时文件：``*.py`` 与 ``schema/*.json``；不复制 ``__pycache__``、测试、
  样例、文档或插件代码。``engine/polars_engine.py`` 是仅显式请求 Polars 引擎才加载的
  可选内部预览，插件不暴露引擎开关也不依赖 Polars，因此不同步进插件包。
- ``--check`` 只比较不写入：目标缺失、多文件、少文件或内容不同都返回非零退出码。
- 默认路径以仓库根为基准；M3 打包前先运行本脚本（默认同步），再执行
  ``dify plugin package ./dify-plugin``。
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# 可选内部预览模块：顶层 import polars，插件不使用，避免把未声明依赖带进插件包。
EXCLUDED_RUNTIME = frozenset({"engine/polars_engine.py"})


def _runtime_files(source: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        if path.suffix == ".py":
            if relative.as_posix() in EXCLUDED_RUNTIME:
                continue
            files[relative.as_posix()] = path
        elif path.suffix == ".json" and relative.parts and relative.parts[0] == "schema":
            files[relative.as_posix()] = path
    return files


def _safe_destination(source: Path, dest: Path) -> Path:
    resolved_source = source.resolve()
    for part in (dest, *dest.parents):
        if part.is_symlink():
            raise SystemExit(f"Refusing to use a destination path containing a symlink: {part}")
    if dest.is_symlink():
        raise SystemExit(f"Refusing to use a symlink destination: {dest}")
    resolved_dest = dest.resolve()
    if resolved_dest == resolved_source or resolved_dest in resolved_source.parents:
        raise SystemExit(f"Refusing to sync into a source/ancestor path: {resolved_dest}")
    if resolved_source in resolved_dest.parents:
        raise SystemExit(f"Refusing to sync into a path inside the source directory: {resolved_dest}")
    if resolved_dest == REPO_ROOT.resolve() or resolved_dest == Path("/"):
        raise SystemExit(f"Refusing to sync into unsafe directory: {resolved_dest}")
    return resolved_dest


def _validate_existing_destination(dest: Path) -> None:
    """只允许清理专用生成目录：无符号链接、无非运行时文件、目录名必须是 cleaning。"""
    if not dest.is_dir():
        raise SystemExit(f"Refusing to overwrite non-directory path: {dest}")
    if dest.name != "cleaning":
        raise SystemExit(f"Refusing to delete existing directory not named 'cleaning': {dest}")
    for path in dest.rglob("*"):
        if path.is_symlink():
            raise SystemExit(f"Refusing to delete a directory containing symlinks: {path}")
        if path.is_dir():
            continue
        if path.suffix not in {".py", ".json"}:
            raise SystemExit(f"Refusing to delete unexpected file in plugin core directory: {path}")


def sync(source: Path, dest: Path) -> list[str]:
    resolved_dest = _safe_destination(source, dest)
    expected = _runtime_files(source)
    if resolved_dest.exists():
        _validate_existing_destination(resolved_dest)
        shutil.rmtree(resolved_dest)
    for relative, path in expected.items():
        target = resolved_dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return sorted(expected)


def check(source: Path, dest: Path) -> list[str]:
    resolved_dest = _safe_destination(source, dest)
    expected = _runtime_files(source)
    if not resolved_dest.is_dir():
        return [f"missing destination directory: {resolved_dest}"]
    actual = {path.relative_to(resolved_dest).as_posix(): path for path in resolved_dest.rglob("*") if path.is_file()}
    problems: list[str] = []
    for relative, source_path in expected.items():
        if relative not in actual:
            problems.append(f"missing: {relative}")
        elif actual[relative].read_bytes() != source_path.read_bytes():
            problems.append(f"out of date: {relative}")
    for relative in sorted(set(actual) - set(expected)):
        problems.append(f"unexpected file: {relative}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=REPO_ROOT / "cleaning")
    parser.add_argument("--dest", type=Path, default=REPO_ROOT / "dify-plugin" / "cleaning")
    parser.add_argument("--check", action="store_true", help="only verify that dest matches source")
    args = parser.parse_args(argv)
    for part in (args.source, *args.source.parents):
        if part.is_symlink():
            print(f"Refusing to use a source path containing a symlink: {part}", file=sys.stderr)
            return 2
    source = args.source.resolve()
    if not source.is_dir():
        print(f"Source directory not found: {source}", file=sys.stderr)
        return 2
    if args.check:
        problems = check(source, args.dest)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            print("dify-plugin/cleaning is out of sync; run scripts/sync_dify_plugin_core.py", file=sys.stderr)
            return 1
        print(f"OK: {args.dest} matches {source}")
        return 0
    copied = sync(source, args.dest)
    print(f"Synced {len(copied)} runtime files from {source} to {args.dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
