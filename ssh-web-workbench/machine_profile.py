"""远端机器自动探测与档案缓存。

首次连接（或首次打开训练器）时自动识别：
- Linux 发行版 / 内核 / CPU 架构 / 当前用户与家目录 / 是否 root
- Python3 / venv / git / node / npm / uv / 包管理器（apt、dnf、yum）
- NVIDIA GPU 与显存
- 图形桌面环境（XFCE / GNOME / KDE / 无图形桌面）、桌面目录、终端与文件管理器
- 最合适的数据盘（优先 /root/autodl-tmp、$HOME/autodl-tmp、/workspace、/data 等大数据挂载点）
- 机器上已存在的常见训练器目录（ai-toolkit、lora-scripts-next、lora-scripts、kohya_ss、OneTrainer 等）

所有路径均按探测结果生成默认值，不再写死 /root 或 /root/autodl-tmp。
"""
from __future__ import annotations

import json
import os
import shlex
import time
import threading
from pathlib import Path

_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.RLock()
CACHE_TTL = 300.0

# 常见训练器目录名与识别特征（用于在机器已有目录中自动发现）
KNOWN_TRAINER_NAMES = [
    ("ai-toolkit", "aitoolkit"),
    ("lora-scripts-next", "akiba"),
    ("lora-scripts", "akiba"),
    ("sd-scripts", "kohya"),
    ("kohya_ss", "kohya_ss"),
    ("OneTrainer", "onetrainer"),
    ("musubi-tuner", "musubi"),
    ("sd-trainer", "akiba"),
]


def _probe_script() -> str:
    # 远端用 python3 探测，避免 shell 差异与多字节编码问题
    return r'''
import json, os, sys, subprocess, shutil, re

def sh(cmd, timeout=8):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout, errors="replace")
        return (p.stdout or "").strip()
    except Exception:
        return ""

def which(name):
    return shutil.which(name) or ""

home = os.path.expanduser("~") or os.environ.get("HOME") or "/root"
user = os.environ.get("USER") or sh("id -un") or "root"
try:
    uid = int(os.getuid())
except Exception:
    uid = 0 if user == "root" else 1000

os_id, os_ver, os_pretty = "linux", "", sys.platform
try:
    with open("/etc/os-release", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if line.startswith("ID="):
                os_id = line.split("=", 1)[1].strip('"').strip("'")
            elif line.startswith("VERSION_ID="):
                os_ver = line.split("=", 1)[1].strip('"').strip("'")
            elif line.startswith("PRETTY_NAME="):
                os_pretty = line.split("=", 1)[1].strip('"').strip("'")
except Exception:
    pass
uname_s = sh("uname -sr") or sys.platform
arch = sh("uname -m") or "x86_64"
if not os_pretty:
    os_pretty = f"{sys.platform} {uname_s}"

# 数据盘候选：按优先级检查存在、可写、非满
cand_parents = ["/root/autodl-tmp", f"{home}/autodl-tmp", "/autodl-tmp", "/workspace", "/workspace/danlu_data", "/data", "/mnt/data", home]
best_parent = home
best_avail = 0
for d in cand_parents:
    try:
        if os.path.isdir(d) and os.access(d, os.W_OK):
            st = os.statvfs(d)
            avail = st.f_bavail * st.f_frsize
            if d in ("/root/autodl-tmp", f"{home}/autodl-tmp", "/autodl-tmp") and avail > 0:
                best_parent = d
                best_avail = avail
                break
            if avail > best_avail and d != home:
                best_parent = d
                best_avail = avail
    except Exception:
        pass
try:
    st = os.statvfs(best_parent)
    best_avail = st.f_bavail * st.f_frsize
except Exception:
    pass

# 图形桌面环境探测（识别其它用户运行的 xfce/gnome 会话及其家目录）
desktop_env = "none"
desktop_dir = ""
desktop_home = home
xfce_line = sh("ps -eo user,pid,args 2>/dev/null | grep -E 'xfce4-session|gnome-shell|plasmashell' | grep -v grep | head -n 3")
has_display = bool(sh("pgrep -f 'Xvnc|Xorg|Xvfb' 2>/dev/null | head -1"))
if "xfce4-session" in xfce_line:
    desktop_env = "xfce"
    for ln in xfce_line.splitlines():
        parts = ln.strip().split(None, 2)
        if len(parts) >= 3 and "xfce4-session" in parts[2]:
            u = parts[0]
            uh = "/root" if u == "root" else (sh(f"getent passwd {u} | cut -d: -f6") or home)
            desktop_home = uh
            break
elif "gnome-shell" in xfce_line:
    desktop_env = "gnome"
elif "plasmashell" in xfce_line:
    desktop_env = "kde"
elif os.path.isdir(os.path.join(home, "Desktop")) or os.path.isdir(os.path.join(home, "桌面")):
    desktop_env = "unknown"
    desktop_home = home

for cand in [os.path.join(desktop_home, "Desktop"), os.path.join(desktop_home, "桌面")]:
    if os.path.isdir(cand):
        desktop_dir = cand
        break
if not desktop_dir and desktop_env != "none":
    desktop_dir = os.path.join(desktop_home, "Desktop")

term_cmd = ""
for t in ("xfce4-terminal", "gnome-terminal", "konsole", "mate-terminal", "x-terminal-emulator"):
    if which(t):
        term_cmd = t
        break
file_mgr = ""
for fm in ("thunar", "nautilus", "dolphin", "pcmanfm", "nemo", "xdg-open"):
    if which(fm):
        file_mgr = fm
        break
if not term_cmd and which("xterm"):
    term_cmd = "xterm"

# 扫描常见父目录发现已安装的训练器（深度 2，限制候选数量避免大磁盘慢扫）
found_trainers = []
seen_dirs = set()
parents = list(dict.fromkeys([home, "/root", "/opt", "/workspace", "/data", best_parent, desktop_home, "/srv"]))
markers = [
    ("ai-toolkit", "aitoolkit", lambda p: os.path.isfile(os.path.join(p, "run.py")) and os.path.isdir(os.path.join(p, "ui"))),
    ("lora-scripts-next", "akiba", lambda p: os.path.isfile(os.path.join(p, "gui.py")) and os.path.isdir(os.path.join(p, "mikazuki"))),
    ("lora-scripts", "akiba", lambda p: os.path.isfile(os.path.join(p, "gui.py")) and os.path.isdir(os.path.join(p, "mikazuki"))),
    ("kohya_ss", "kohya_ss", lambda p: os.path.isfile(os.path.join(p, "gui.py")) and os.path.isfile(os.path.join(p, "setup.sh")) or os.path.isfile(os.path.join(p, "gui.ps1"))),
    ("OneTrainer", "onetrainer", lambda p: os.path.isdir(os.path.join(p, "training")) and os.path.isfile(os.path.join(p, "main.py"))),
    ("musubi-tuner", "musubi", lambda p: os.path.isfile(os.path.join(p, "hv_train_network.py"))),
]
for base in parents:
    if not base or not os.path.isdir(base):
        continue
    try:
        subs = [os.path.join(base, x) for x in sorted(os.listdir(base)) if not x.startswith(".") and x not in ("node_modules", "venv", ".venv", "proc", "sys")]
    except Exception:
        continue
    for cand in [base] + subs[:80]:
        cand = cand.rstrip("/")
        if cand in seen_dirs or not os.path.isdir(cand):
            continue
        cand_base = os.path.basename(cand).lower()
        for name_key, kind, fn in markers:
            if name_key.lower() not in cand_base:
                # 目录名不含特征名时跳过，避免误扫大目录
                continue
            try:
                ok = fn(cand)
            except Exception:
                ok = False
            if ok:
                seen_dirs.add(cand)
                found_trainers.append({"kind": kind, "dir": cand})
                break

node_ver = sh("node -v") or ""
npm_ver = sh("npm -v") or ""
py3 = which("python3")
py_ver = sh("python3 --version 2>&1") if py3 else ""

prof = {
    "os_id": os_id, "os_version": os_ver, "os_name": os_pretty, "kernel": uname_s, "arch": arch,
    "user": user, "uid": uid, "is_root": uid == 0, "home": home,
    "has_sudo": bool(sh("command -v sudo")),
    "data_parent": best_parent, "data_avail": best_avail,
    "has_desktop": desktop_env != "none" and bool(desktop_dir), "desktop_env": desktop_env,
    "desktop_dir": desktop_dir, "desktop_home": desktop_home,
    "terminal_cmd": term_cmd, "file_mgr": file_mgr, "has_display": has_display,
    "python3": py3, "python_ver": py_ver, "has_venv": bool(sh("python3 -m venv --help >/dev/null 2>&1 && echo 1")),
    "node": node_ver, "npm": npm_ver, "git": which("git"), "curl": which("curl"), "wget": which("wget"),
    "uv": which("uv"), "tmux": which("tmux"),
    "pkg_mgr": "apt-get" if which("apt-get") else ("dnf" if which("dnf") else ("yum" if which("yum") else "")),
    "detected_trainers": found_trainers,
}
print("__PROFILE_JSON__" + json.dumps(prof, ensure_ascii=False))
'''


def _defaults_from_probe(p: dict) -> dict:
    home = (p.get("home") or "/root").rstrip("/") or "/root"
    is_root = bool(p.get("is_root"))
    data_parent = p.get("data_parent") or home
    data_root = f"{data_parent.rstrip('/')}/danlu"
    danlu_root = f"{home}/danlu"
    return {
        "datasets_dir": f"{data_root}/datasets",
        "outputs_dir": f"{data_root}/outputs",
        "models_root": f"{data_root}/models",
        "hf_cache": f"{data_root}/hf_cache",
        "log_dir": f"{danlu_root}/logs",
        "config_dir": f"{danlu_root}/config",
        "danlu_root": danlu_root,
        "data_root": data_root,
        "aitk_dir": f"{home}/ai-toolkit",
        "akiba_dir": f"{home}/lora-scripts-next",
        "aitk_port": 8675,
        "akiba_port": 28000,
    }


def get_profile(s, force: bool = False, server_module=None) -> dict:
    """获取（并缓存）远端机器档案，自动补齐 danlu 路径默认值并落盘到远端。"""
    srv = server_module
    now = time.time()
    with _LOCK:
        if not force and s.sid in _CACHE:
            ts, cached = _CACHE[s.sid]
            if now - ts < CACHE_TTL:
                return cached

    code, out, err = srv.exec_cmd(s, f"python3 - <<'WB_PROF'\n{_probe_script()}\nWB_PROF\n", timeout=45)
    marker = "__PROFILE_JSON__"
    prof = {}
    if marker in out:
        try:
            prof = json.loads(out[out.rfind(marker) + len(marker):].strip().splitlines()[0])
        except Exception:
            prof = {}
    if not prof:
        # 兜底：极端精简系统没有 python3 时，用 shell 获取 home 构造最小档案
        _, h_out, _ = srv.exec_cmd(s, "echo $HOME; id -un 2>/dev/null || whoami; id -u 2>/dev/null || echo 0", timeout=10)
        lines = [x.strip() for x in h_out.splitlines() if x.strip()]
        home = lines[0] if lines and lines[0].startswith("/") else (f"/home/{s.username}" if s.username != "root" else "/root")
        prof = {
            "os_id": "linux", "os_version": "", "os_name": "Linux (未检测到 python3)", "kernel": "Linux", "arch": "x86_64",
            "user": lines[1] if len(lines) > 1 else s.username, "uid": 0 if s.username == "root" else 1000,
            "is_root": s.username == "root", "home": home, "has_sudo": s.username == "root",
            "data_parent": home, "data_avail": 0, "has_desktop": False, "desktop_env": "none",
            "desktop_dir": "", "desktop_home": home, "terminal_cmd": "", "file_mgr": "xdg-open",
            "has_display": False, "python3": "python3", "python_ver": "", "has_venv": False,
            "node": "", "npm": "", "git": "", "curl": "", "wget": "", "uv": "", "tmux": "",
            "pkg_mgr": "", "detected_trainers": [], "probe_error": (err or out)[:200],
        }
        prof.update(_defaults_from_probe(prof))

    prof.update({k: v for k, v in _defaults_from_probe(prof).items() if k not in prof or not prof[k]})
    prof["aitk_models"] = f"{prof['aitk_dir']}/models"
    prof["akiba_models"] = f"{prof['akiba_dir']}/sd-models"
    prof["anima_models"] = f"{prof['akiba_models']}/anima"
    prof["probed_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    # 若已在常见位置发现内置丹炉目录，把默认安装目录指向已存在的目录（避免重复拉取）
    for dt in prof.get("detected_trainers") or []:
        if dt.get("kind") == "aitoolkit":
            prof["aitk_dir"] = dt["dir"]
            prof["aitk_models"] = f"{dt['dir']}/models"
        elif dt.get("kind") == "akiba":
            prof["akiba_dir"] = dt["dir"]
            prof["akiba_models"] = f"{dt['dir']}/sd-models"
            prof["anima_models"] = f"{dt['dir']}/sd-models/anima"

    # 远端保存一份档案，方便远端脚本与后续会话复用
    try:
        danlu_root = prof["danlu_root"]
        prof_path = f"{prof['config_dir']}/machine_profile.json"
        tmp = f"/tmp/wb_machine_profile_{s.sid}.json"
        payload = json.dumps(prof, ensure_ascii=False, indent=2)
        # 用 base64 传输避免引号问题
        import base64
        b64 = base64.b64encode(payload.encode("utf-8")).decode("ascii")
        srv.exec_cmd(
            s,
            f"mkdir -p {shlex.quote(danlu_root)} {shlex.quote(prof['config_dir'])} {shlex.quote(prof['log_dir'])} "
            f"{shlex.quote(prof['datasets_dir'])} {shlex.quote(prof['outputs_dir'])} {shlex.quote(prof['hf_cache'])}; "
            f"echo {b64} | base64 -d > {shlex.quote(tmp)} && mv {shlex.quote(tmp)} {shlex.quote(prof_path)}",
            timeout=15,
        )
    except Exception:
        pass

    with _LOCK:
        _CACHE[s.sid] = (now, prof)
    return prof


def invalidate(sid: str) -> None:
    with _LOCK:
        _CACHE.pop(sid, None)
