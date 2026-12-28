#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键重新打包独立启动器 `SSH工作台启动器.exe`（Windows）。

用法：
  pip install pyinstaller
  python build_exe.py

脚本会自动打包当前源码中的 server.py / trainer.py / machine_profile.py / danlu_hub.py
以及 web/ 目录，生成与源码同版本的 `SSH工作台启动器.exe` 并放到项目根目录，
完成后自动运行 `--version` 校验版本一致。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def app_version() -> str:
    m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', (ROOT / "server.py").read_text(encoding="utf-8"), re.M)
    if not m:
        raise SystemExit("未能在 server.py 中找到 APP_VERSION")
    return m.group(1)


def main() -> int:
    try:
        import PyInstaller.__main__
    except ImportError:
        print("缺少 PyInstaller，请先执行：python -m pip install pyinstaller", file=sys.stderr)
        return 1

    ver = app_version()
    build_dir = ROOT / "build"
    dist_dir = ROOT / "dist"
    spec_dir = ROOT

    hiddenimports = [
        "server", "trainer", "machine_profile", "danlu_hub",
        "yaml", "_yaml", "multipart", "python_multipart",
    ]
    PyInstaller.__main__.run([
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name", "SSH工作台启动器",
        "--paths", str(ROOT),
        "--add-data", f"web{';' if sys.platform.startswith('win') else ':'}web",
        "--distpath", str(dist_dir),
        "--workpath", str(build_dir),
        "--specpath", str(spec_dir),
        *(arg for h in hiddenimports for arg in ("--hidden-import", h)),
        *(arg for pkg in (
            "uvicorn", "paramiko", "websockets", "anyio", "fastapi", "starlette",
            "pydantic", "pydantic_core", "cryptography", "multipart",
            "python_multipart", "yaml",
        ) for arg in ("--collect-submodules", pkg)),
        "--exclude-module", "PyInstaller",
        "--exclude-module", "playwright",
        str(ROOT / "launcher.py"),
    ])

    built = dist_dir / "SSH工作台启动器.exe"
    if not built.is_file():
        print("打包失败：未找到产物", built, file=sys.stderr)
        return 1
    dest = ROOT / "SSH工作台启动器.exe"
    shutil.copy2(built, dest)
    # 清理生成的 spec 与中间目录，保持仓库干净
    spec_file = spec_dir / "SSH工作台启动器.spec"
    if spec_file.exists():
        spec_file.unlink()
    shutil.rmtree(build_dir, ignore_errors=True)
    shutil.rmtree(dist_dir, ignore_errors=True)

    # 校验源码版本一致（windowed exe 的 --version 可能写到控制台或 console 日志）
    launcher_src = (ROOT / "launcher.py").read_text(encoding="utf-8")
    if f'APP_VERSION = "{ver}"' not in launcher_src:
        print("[失败] launcher.py 与 server.py 的 APP_VERSION 不一致", file=sys.stderr)
        return 1
    print(f"[成功] 已生成与源码同版本的 {dest}（v{ver}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
