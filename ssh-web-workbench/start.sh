#!/usr/bin/env bash
# SSH Web 工作台 一键启动脚本 (Linux / macOS)
# 与 SSH工作台启动器.exe 共用 launcher.py，参数完全一致（如 --port 9000 / --check / --stop）
set -e
cd "$(dirname "$0")"
PY="python3"
if ! command -v python3 >/dev/null 2>&1; then
    PY="python"
fi
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "[错误] 未找到 python3，请先安装 Python 3.9 及以上版本。" >&2
    exit 1
fi
exec "$PY" launcher.py "$@"
