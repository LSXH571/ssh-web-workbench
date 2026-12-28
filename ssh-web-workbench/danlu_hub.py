"""丹炉中心（Trainer Hub）—— 发布版新增核心模块。

特性：
1. 机器档案自动适配（基于 machine_profile），内置 AI Toolkit、秋叶 lora-scripts-next 两个丹炉仓库拉取链接。
2. 动态丹炉注册表：自定义 Git 拉取、上传 zip/tar.gz 训练器包、登记远端已有目录；全部出现在顶部卡片选择栏。
3. 训练器内部文件自动解析：识别 WebUI 入口、端口、Python 虚拟环境、模型目录、数据集目录、输出目录、训练脚本、
   打标工具与配置样例，自动生成可视化操作图标与远端 XFCE/桌面 .desktop 快捷方式。
4. 底模内置拉取目录（Anima / MOSS-Image / Krea2-Raw），支持国内 ModelScope、hf-mirror 与国外 HuggingFace
   自动探测切换，8 线程 HTTP Range 并行下载与实时进度日志；失败明确返回失败详情并引导手动上传。
5. 底模与训练集路径全自动同步：底模放入目标丹炉实际模型目录（含 AIToolkit MODELS_PATH 探测），上传后更新绑定；
   训练集写入共享目录并离线/在线同步到所有已安装丹炉的数据集根目录配置。
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import os
import re
import secrets
import shlex
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

import machine_profile as mp

srv = None
tr = None  # trainer 模块引用（复用端口转发、SFTP 写入、远端辅助函数）

# ---------------------------------------------------------------------------
# 内置丹炉目录
# ---------------------------------------------------------------------------
BUILTIN_DANLUS = {
    "aitoolkit": {
        "id": "aitoolkit",
        "name": "AI Toolkit 丹炉",
        "kind": "aitoolkit",
        "repo_url": "https://github.com/ostris/ai-toolkit",
        "clone_url": "https://github.com/ostris/ai-toolkit.git",
        "branch": "main",
        "submodules": False,
        "port": 8675,
        "local_port": 18675,
        "color": "#3b82f6",
        "emoji": "▣",
        "icon_key": "aitk",
        "desc": "Ostris AI Toolkit · 支持 Krea2 / MOSS-Image / Flux 等模型 LoRA 训练",
        "recommended_models": ["moss", "krea2"],
        "presets": ["moss", "krea2"],
    },
    "akiba": {
        "id": "akiba",
        "name": "秋叶训练器",
        "kind": "akiba",
        "repo_url": "https://github.com/wochenlong/lora-scripts-next",
        "clone_url": "https://github.com/wochenlong/lora-scripts-next.git",
        "branch": "main",
        "submodules": True,
        "port": 28000,
        "local_port": 12800,
        "color": "#f97316",
        "emoji": "◇",
        "icon_key": "akiba",
        "desc": "wochenlong/lora-scripts-next (SD-Trainer Next) · 支持 Anima / SDXL / Flux LoRA",
        "recommended_models": ["anima"],
        "presets": ["anima"],
    },
}


def _ms(repo: str, path: str) -> str:
    return f"https://www.modelscope.cn/models/{repo}/resolve/master/{path}"


def _hf(repo: str, path: str, mirror: bool = False) -> str:
    host = "https://hf-mirror.com" if mirror else "https://huggingface.co"
    return f"{host}/{repo}/resolve/main/{path}"


def _mk_file(rel: str, size: int, ms_repo: str = "", ms_path: str = "", hf_repo: str = "", hf_path: str = "") -> dict:
    urls = {}
    if ms_repo:
        urls["ms"] = _ms(ms_repo, ms_path or rel)
    if hf_repo:
        urls["hf"] = _hf(hf_repo, hf_path or ms_path or rel, mirror=False)
        urls["hfm"] = _hf(hf_repo, hf_path or ms_path or rel, mirror=True)
    return {"rel": rel, "size": size, "urls": urls}


# 内置底模拉取目录（大小均来自真实仓库 API 返回值，下载器也会动态校验 Content-Length）
MODEL_CATALOG = [
    {
        "id": "anima", "name": "anima-base-V1.0", "preset_kind": "anima", "arch": "anima",
        "default_danlu": "akiba", "label": "秋叶训练器 · Anima LoRA",
        "size_gb": 6.7, "size_text": "约 6.7 GB（底模 + Qwen3 + VAE）",
        "desc": "circlestone-labs Anima 底模，配套 Qwen3-0.6B 文本编码器与 Qwen-Image VAE",
        "dest_rel": "anima",
        "files": [
            _mk_file("anima/anima-base-v1.0.safetensors", 0, "circlestone-labs/Anima",
                     "split_files/diffusion_models/anima-base-v1.0.safetensors", "circlestone-labs/Anima",
                     "split_files/diffusion_models/anima-base-v1.0.safetensors"),
            _mk_file("anima/qwen_3_06b_base.safetensors", 0, "circlestone-labs/Anima",
                     "split_files/text_encoders/qwen_3_06b_base.safetensors", "circlestone-labs/Anima",
                     "split_files/text_encoders/qwen_3_06b_base.safetensors"),
            _mk_file("anima/qwen_image_vae.safetensors", 0, "circlestone-labs/Anima",
                     "split_files/vae/qwen_image_vae.safetensors", "circlestone-labs/Anima",
                     "split_files/vae/qwen_image_vae.safetensors"),
        ],
    },
    {
        "id": "moss", "name": "moss-base-bf16", "preset_kind": "moss", "arch": "moss_image",
        "default_danlu": "aitoolkit", "label": "AI Toolkit · MOSS-Image LoRA",
        "size_gb": 28.7, "size_text": "约 28.7 GB（DiT bf16 + Qwen3.5 文本编码器 + VAE）",
        "desc": "Comfy-Org MOSS-Image bf16 主模型 + OpenMOSS 文本编码器与 VAE",
        "dest_rel": "moss-base-bf16",
        "files": [
            _mk_file("moss-base-bf16/moss_image_base_bf16.safetensors", 10164655808,
                     "Comfy-Org/MOSS-Image", "diffusion_models/moss_image_base_bf16.safetensors",
                     "Comfy-Org/MOSS-Image", "diffusion_models/moss_image_base_bf16.safetensors"),
            _mk_file("moss-base-bf16/vae/config.json", 838, "OpenMOSS/MOSS-Image-Base", "vae/config.json"),
            _mk_file("moss-base-bf16/vae/diffusion_pytorch_model.safetensors", 249521372,
                     "OpenMOSS/MOSS-Image-Base", "vae/diffusion_pytorch_model.safetensors"),
            *[_mk_file(f"moss-base-bf16/text_encoder/model-0000{i}-of-00004.safetensors", 0,
                       "OpenMOSS/MOSS-Image-Base", f"text_encoder/model-0000{i}-of-00004.safetensors")
              for i in range(1, 5)],
            _mk_file("moss-base-bf16/text_encoder/config.json", 0, "OpenMOSS/MOSS-Image-Base", "text_encoder/config.json"),
            _mk_file("moss-base-bf16/text_encoder/model.safetensors.index.json", 0, "OpenMOSS/MOSS-Image-Base",
                     "text_encoder/model.safetensors.index.json"),
            _mk_file("moss-base-bf16/tokenizer/tokenizer.json", 19989325, "OpenMOSS/MOSS-Image-Base", "tokenizer/tokenizer.json"),
            _mk_file("moss-base-bf16/tokenizer/tokenizer_config.json", 0, "OpenMOSS/MOSS-Image-Base", "tokenizer/tokenizer_config.json"),
            _mk_file("moss-base-bf16/tokenizer/chat_template.jinja", 0, "OpenMOSS/MOSS-Image-Base", "tokenizer/chat_template.jinja"),
            _mk_file("moss-base-bf16/model_index.json", 0, "OpenMOSS/MOSS-Image-Base", "model_index.json"),
        ],
    },
    {
        "id": "krea2", "name": "krea2_raw_bf16", "preset_kind": "krea2", "arch": "krea2",
        "default_danlu": "aitoolkit", "label": "AI Toolkit · Krea2-Raw LoRA",
        "size_gb": 34.5, "size_text": "约 34.5 GB（Raw 26.3GB + Qwen3-VL 4B + VAE）",
        "desc": "Krea-2-Raw 主权重（国内 ModelScope 免授权直拉，国外 HF 受限仓库）+ Qwen3-VL 文本编码器 + VAE",
        "dest_rel": "krea2_raw_bf16",
        "files": [
            _mk_file("krea2_raw_bf16/krea2_raw_bf16.safetensors", 26283332608,
                     "krea/Krea-2-Raw", "raw.safetensors", "krea/Krea-2-Raw", "raw.safetensors"),
            *[_mk_file(f"krea2_raw_bf16/qwen3vl/{n}", 0, "Qwen/Qwen3-VL-4B-Instruct", n, "Qwen/Qwen3-VL-4B-Instruct", n)
              for n in ("chat_template.json", "config.json", "generation_config.json", "merges.txt",
                        "model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors",
                        "model.safetensors.index.json", "preprocessor_config.json", "tokenizer.json",
                        "tokenizer_config.json", "video_preprocessor_config.json", "vocab.json")],
            _mk_file("krea2_raw_bf16/qwen_image/vae/config.json", 730, "Qwen/Qwen-Image", "vae/config.json",
                     "Qwen/Qwen-Image", "vae/config.json"),
            _mk_file("krea2_raw_bf16/qwen_image/vae/diffusion_pytorch_model.safetensors", 253806966,
                     "Qwen/Qwen-Image", "vae/diffusion_pytorch_model.safetensors",
                     "Qwen/Qwen-Image", "vae/diffusion_pytorch_model.safetensors"),
        ],
    },
]

# ---------------------------------------------------------------------------
# 远端自动解析脚本：分析任意训练器目录结构，返回入口、端口、目录与脚本能力
# ---------------------------------------------------------------------------
_ANALYZE_SCRIPT = r'''
import json, os, sys, re

target = os.path.abspath(sys.argv[1])
res = {
    "dir": target, "exists": os.path.isdir(target), "is_git": os.path.isdir(os.path.join(target, ".git")),
    "top_entries": [], "readme_title": "", "kind_guess": "generic", "venv_python": "",
    "python_bin": "python3", "start_candidates": [], "default_port": 7860, "ui_type": "web",
    "models_dir": "", "own_datasets_dir": "", "outputs_dir": "",
    "train_scripts": [], "tool_scripts": [], "config_samples": [], "has_tag_gui": False,
    "node_ui_dir": "", "capabilities": [], "error": "",
}

def read_head(p, n=6000):
    try:
        with open(p, encoding="utf-8", errors="ignore") as f:
            return f.read(n)
    except Exception:
        return ""

if not res["exists"]:
    res["error"] = "目录不存在"
    print("__ANALYZE_JSON__" + json.dumps(res, ensure_ascii=False))
    sys.exit(0)

try:
    res["top_entries"] = sorted(os.listdir(target))[:60]
except Exception as e:
    res["error"] = str(e)

for rm in ("README.md", "README_zh.md", "README-zh.md", "README-zh-CN.md"):
    txt = read_head(os.path.join(target, rm), 8000)
    if txt:
        m = re.search(r"^#\s+(.+)$", txt, re.M)
        if m:
            res["readme_title"] = m.group(1).strip()[:80]
        pm = re.search(r"(?:port|--port|端口|localhost:|127\.0\.0\.1:)(\s*[=:]?\s*)(\d{4,5})", txt, re.I)
        if pm:
            pnum = int(pm.group(2))
            if 1024 <= pnum <= 65535:
                res["default_port"] = pnum
        break

# 虚拟环境探测
for vp in (".venv/bin/python", "venv/bin/python", "env/bin/python", "venv/bin/python3", ".venv/bin/python3"):
    cand = os.path.join(target, vp)
    if os.path.isfile(cand) and os.access(cand, os.X_OK):
        res["venv_python"] = cand
        res["python_bin"] = cand
        break
if not res["venv_python"]:
    for gpy in ("/usr/bin/python3", "python3"):
        res["python_bin"] = gpy
        break

# 类型判断
has = lambda p: os.path.exists(os.path.join(target, p))
if has("run.py") and has("ui/package.json"):
    res["kind_guess"] = "aitoolkit"
    res["default_port"] = 8675
    res["ui_type"] = "web"
    res["node_ui_dir"] = os.path.join(target, "ui")
elif has("mikazuki") and has("gui.py"):
    res["kind_guess"] = "akiba"
    res["default_port"] = 28000
elif has("gui.py") and (has("sd-scripts") or has("setup.sh") or has("setup.bat")):
    res["kind_guess"] = "kohya_ss"
    res["default_port"] = 7860
elif has("hv_train_network.py") or (has("scripts") and any("train_network" in x for x in os.listdir(os.path.join(target, "scripts")))):
    res["kind_guess"] = "musubi"
elif has("scripts/train_ui_qt.py"):
    res["kind_guess"] = "onetrainer"
    res["ui_type"] = "qt"

# 深度受限遍历，收集脚本与配置文件（跳过依赖与大目录）
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", ".next", "site-packages",
             "sd-models", "models", "output", "outputs", ".cache", "hf_cache", "datasets", "data"}
train_scripts, tool_scripts, config_samples = [], [], []
all_py_root = []
for dp, dn, fn in os.walk(target):
    rel_d = os.path.relpath(dp, target)
    depth = 0 if rel_d == "." else len(rel_d.split(os.sep))
    dn[:] = [d for d in sorted(dn) if d not in SKIP_DIRS and not d.startswith(".")]
    if depth >= 4:
        dn[:] = []
    for f in sorted(fn):
        rel = os.path.join(rel_d, f).replace("\\", "/") if rel_d != "." else f
        fl = f.lower()
        if rel_d == "." and fl.endswith(".py"):
            all_py_root.append(rel)
        if fl.endswith(".py") and depth <= 4:
            if re.search(r"(^|_)(train|finetune|pretrain)[a-z0-9_]*\.py$", fl) or fl.startswith("train"):
                train_scripts.append(rel)
            if any(k in fl for k in ("tag", "caption", "interrogate", "merge_lora", "convert")) and "train" not in fl:
                tool_scripts.append(rel)
        if fl.endswith((".toml", ".yaml", ".yml")) and depth <= 3:
            if any(k in rel_d.lower() for k in ("config", "example", "preset")) or rel_d == ".":
                if "node_modules" not in rel and len(config_samples) < 12:
                    config_samples.append(rel)
res["train_scripts"] = train_scripts[:12]
res["tool_scripts"] = tool_scripts[:8]
res["config_samples"] = config_samples[:12]

# WebUI 启动候选
cands = []
def py_cand(script, args=""):
    cmd = f"{res['python_bin']} {script}" + (f" {args}" if args else "")
    return {"label": script, "cmd": cmd, "script": script}

if res["kind_guess"] in ("akiba", "kohya_ss") or has("gui.py"):
    # gradio gui.py 优先用环境变量控制监听地址端口，避免 argparse 不识别参数
    cands.append({"label": "gui.py (Gradio)", "script": "gui.py", "cmd": f"{res['python_bin']} gui.py", "use_gradio_env": True})
for s in ("app.py", "webui.py", "launch.py", "main.py", "server.py"):
    if has(s) and not any(c.get("script") == s for c in cands):
        txt = read_head(os.path.join(target, s), 8000)
        if s in ("app.py", "webui.py") or any(k in txt for k in ("gradio", "Gradio", "FastAPI", "uvicorn", "flask", "Flask")):
            cands.append({"label": s, "script": s, "cmd": f"{res['python_bin']} {s}", "use_gradio_env": ("gradio" in txt)})
if not cands and all_py_root:
    for s in all_py_root[:3]:
        if not s.startswith(("install", "setup")):
            cands.append({"label": s, "script": s, "cmd": f"{res['python_bin']} {s}", "use_gradio_env": False})

for sh in ("run_gui.sh", "start.sh", "run_webui.sh"):
    if has(sh):
        cands.append({"label": sh, "script": sh, "cmd": f"bash {sh}", "use_gradio_env": False})

if os.path.isfile(os.path.join(target, "ui", "package.json")):
    res["node_ui_dir"] = os.path.join(target, "ui")
elif os.path.isfile(os.path.join(target, "package.json")) and not res["node_ui_dir"]:
    res["node_ui_dir"] = target
if res["node_ui_dir"] and res["kind_guess"] != "aitoolkit":
    cands.insert(0, {"label": "Node UI (npm run dev/start)", "cmd": "npm run dev -- --port {port} || npm run start -- --port {port}", "is_node": True})

# 尝试从 gui.py 等读取默认端口
for c in cands:
    if c.get("script") and c["script"].endswith(".py"):
        txt = read_head(os.path.join(target, c["script"]), 12000)
        m = re.search(r"server_port\s*=\s*(\d{4,5})", txt)
        if m:
            pnum = int(m.group(1))
            if 1024 <= pnum <= 65535:
                res["default_port"] = pnum
                break
res["start_candidates"] = cands[:8]

# 模型 / 数据集 / 输出目录识别
if res["kind_guess"] == "aitoolkit":
    mdirs = ["models"]
elif res["kind_guess"] in ("akiba", "kohya_ss"):
    mdirs = ["sd-models", "models"]
else:
    mdirs = ["models", "sd-models", "model", "checkpoints", "base_models", "weights"]
models_dir = ""
for d in mdirs:
    if os.path.isdir(os.path.join(target, d)):
        models_dir = os.path.join(target, d)
        break
if not models_dir:
    models_dir = os.path.join(target, "models")
    try:
        os.makedirs(models_dir, exist_ok=True)
    except Exception:
        pass
res["models_dir"] = models_dir

for d in ("train", "datasets", "dataset", "data"):
    if os.path.isdir(os.path.join(target, d)):
        res["own_datasets_dir"] = os.path.join(target, d)
        break

out_dir = ""
for d in ("output", "outputs", "lora_output"):
    if os.path.isdir(os.path.join(target, d)):
        out_dir = os.path.join(target, d)
        break
if not out_dir:
    out_dir = os.path.join(target, "output")
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception:
        pass
res["outputs_dir"] = out_dir
res["has_tag_gui"] = any("tag" in x.lower() or "caption" in x.lower() for x in ("tagger", "interrogate")) or bool(tool_scripts)

caps = []
if cands or res["node_ui_dir"]:
    caps.append("WebUI")
if res["train_scripts"] or res["kind_guess"] in ("akiba", "aitoolkit", "kohya_ss"):
    caps.append("训练脚本")
if tool_scripts:
    caps.append("打标/工具脚本")
if config_samples:
    caps.append("配置样例")
res["capabilities"] = caps

print("__ANALYZE_JSON__" + json.dumps(res, ensure_ascii=False))
'''


# ---------------------------------------------------------------------------
# 远端纯 Python 多源并行下载器（国内 ModelScope / hf-mirror / 国外 HuggingFace 自动切换）
# ---------------------------------------------------------------------------
_MODEL_PULL_SCRIPT = r'''
import json, os, sys, time, urllib.request, urllib.error, threading

cfg_path = sys.argv[1]
with open(cfg_path, encoding="utf-8") as f:
    CFG = json.load(f)

DEST_ROOT = CFG["dest_root"]
MODE = CFG.get("mode", "auto")
HF_TOKEN = CFG.get("hf_token") or ""
UA = "Mozilla/5.0 (X11; Linux x86_64) SSH-Web-Workbench/3.0"
os.makedirs(DEST_ROOT, exist_ok=True)

def log(msg):
    print(msg, flush=True)

def hdrs(extra=None):
    h = {"User-Agent": UA}
    if HF_TOKEN and ("huggingface" in (extra.get("_url", "") if extra else "")):
        h["Authorization"] = f"Bearer {HF_TOKEN}"
    if extra:
        h.update({k: v for k, v in extra.items() if not k.startswith("_")})
    return h

# 1. 探测三个源站的网络连通性
SOURCES = [
    ("ms", "ModelScope(国内)", "https://www.modelscope.cn/"),
    ("hfm", "hf-mirror(国内镜像)", "https://hf-mirror.com/"),
    ("hf", "HuggingFace(国外)", "https://huggingface.co/"),
]
probe = {}
for key, label, base in SOURCES:
    t0 = time.time()
    try:
        req = urllib.request.Request(base, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=7) as r:
            r.read(64)
        ms = int((time.time() - t0) * 1000)
        probe[key] = (True, ms)
        log(f"[源探测] {label}: 可达 ({ms} ms)")
    except Exception as e:
        probe[key] = (False, 99999)
        log(f"[源探测] {label}: 不可达 ({str(e)[:60]})")

def ordered_urls(urls_map):
    u_ms, u_hfm, u_hf = urls_map.get("ms") or "", urls_map.get("hfm") or "", urls_map.get("hf") or ""
    if MODE == "cn":
        order = [u_ms, u_hfm, u_hf]
        reason = "用户指定国内源优先"
    elif MODE == "global":
        order = [u_hf, u_hfm, u_ms]
        reason = "用户指定国外源优先"
    else:
        # auto：根据实际探测结果排序，优先可达的 ModelScope，其次 hf-mirror，最后 HuggingFace
        groups = [
            (0 if probe["ms"][0] else 3, 1, u_ms),
            (0 if probe["hfm"][0] else 3, 2, u_hfm),
            (0 if probe["hf"][0] else 3, 3, u_hf),
        ]
        groups.sort(key=lambda x: (x[0], x[1]))
        order = [g[2] for g in groups]
        reason = "自动模式：按源站实测连通性与延迟选择"
    out = []
    for u in order:
        if u and u not in out:
            out.append(u)
    return out, reason

# 2. 下载工具函数
def probe_file(url):
    """返回 (total_size, supports_range, err_msg)。通过 Range: bytes=0-0 探测，兼容不返回 HEAD Content-Length 的 CDN。"""
    h = {"User-Agent": UA, "Range": "bytes=0-0"}
    if HF_TOKEN and "huggingface" in url:
        h["Authorization"] = f"Bearer {HF_TOKEN}"
    try:
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=20) as r:
            cr = r.headers.get("Content-Range") or ""
            if r.status == 206 and "/" in cr:
                try:
                    return int(cr.split("/")[-1]), True, ""
                except Exception:
                    pass
            cl = r.headers.get("Content-Length")
            # 200 且 Content-Length 较小可能是错误页，但仍返回让后续校验处理
            return (int(cl) if cl and cl.isdigit() else 0), False, ""
    except urllib.error.HTTPError as e:
        msg = f"HTTP {e.code} {e.reason}"
        if e.code in (401, 403):
            msg += "（仓库受限或无访问权限，需要 HF Token 或手动上传）"
        return 0, False, msg
    except Exception as e:
        return 0, False, str(e)[:120]

def download_single_stream(url, part, total, on_bytes):
    h = {"User-Agent": UA}
    if HF_TOKEN and "huggingface" in url:
        h["Authorization"] = f"Bearer {HF_TOKEN}"
    existing = os.path.getsize(part) if os.path.exists(part) else 0
    if total and existing >= total:
        return True
    if existing > 0:
        h["Range"] = f"bytes={existing}-"
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r, open(part, "ab" if (existing and r.status == 206) else "wb") as f:
        mode_b = existing if (existing and r.status == 206) else 0
        on_bytes(mode_b, reset=True)
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            on_bytes(len(chunk), reset=False)
    return True

def download_parallel(url, part, total, nthreads, on_bytes):
    fd = os.open(part, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        os.ftruncate(fd, total)
        chunks = []
        step = (total + nthreads - 1) // nthreads
        for i in range(nthreads):
            s = i * step
            e = min(total, (i + 1) * step) - 1
            if s <= e:
                chunks.append((s, e))
        errs = []
        lock = threading.Lock()
        on_bytes(0, reset=True)

        def worker(s0, e0):
            for attempt in range(4):
                try:
                    pos = s0
                    h = {"User-Agent": UA, "Range": f"bytes={pos}-{e0}"}
                    if HF_TOKEN and "huggingface" in url:
                        h["Authorization"] = f"Bearer {HF_TOKEN}"
                    req = urllib.request.Request(url, headers=h)
                    with urllib.request.urlopen(req, timeout=40) as r:
                        while pos <= e0:
                            data = r.read(min(1024 * 1024, e0 - pos + 1))
                            if not data:
                                raise IOError("unexpected EOF")
                            os.pwrite(fd, data, pos)
                            pos += len(data)
                            on_bytes(len(data), reset=False)
                    return
                except Exception as ex:
                    with lock:
                        # 简单起见失败重试该分片；计数器回滚复杂，仅在重试时按已写量不重复计由最终文件大小校验兜底
                        pass
                    if attempt == 3:
                        errs.append(str(ex)[:100])
            # 失败
        threads = [threading.Thread(target=worker, args=(s, e), daemon=True) for s, e in chunks]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errs:
            raise IOError("分片下载失败: " + errs[0])
        if os.path.getsize(part) != total:
            raise IOError(f"文件大小不匹配 {os.path.getsize(part)} != {total}")
    finally:
        os.close(fd)

files = CFG["files"]
results_ok, results_fail = [], []
overall_start = time.time()

for idx, item in enumerate(files):
    rel = item["rel"]
    root_abs = os.path.abspath(DEST_ROOT)
    dest = os.path.abspath(os.path.normpath(os.path.join(root_abs, rel)))
    if not (dest == root_abs or dest.startswith(root_abs + os.sep)):
        results_fail.append({"rel": rel, "error": "非法路径"})
        continue
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    exp_size = int(item.get("size") or 0)
    if os.path.isfile(dest) and (exp_size == 0 or os.path.getsize(dest) == exp_size):
        log(f"[跳过] 已存在: {rel}")
        results_ok.append(rel)
        print("__HUB_PROGRESS__" + json.dumps({"stage": "model_pull", "index": idx + 1, "count": len(files), "rel": rel, "file_percent": 100, "overall_percent": round((idx + 1) * 100.0 / max(len(files), 1), 1), "status": "skip"}, ensure_ascii=False), flush=True)
        continue

    urls, reason = ordered_urls(item.get("urls") or {})
    part = dest + ".part"
    file_ok = False
    last_err = "没有可用下载链接"

    if not urls:
        log(f"[失败] {rel}: 未提供有效下载链接")

    for u_i, url in enumerate(urls):
        tag = "ModelScope" if "modelscope.cn" in url else ("hf-mirror" if "hf-mirror.com" in url else "HuggingFace")
        log(f"[下载] ({idx + 1}/{len(files)}) {rel} -> 尝试 {tag}（{reason}）")
        log(f"        URL: {url}")
        t_start = time.time()
        stop_flag = threading.Event()
        state = {"done": 0, "speed": 0.0}

        def on_bytes(n, reset=False):
            now = time.time()
            dt_s = max(now - t_start, 1e-3)
            if reset:
                state["done"] = n
            else:
                state["done"] += n
            state["speed"] = state["done"] / dt_s

        def reporter():
            while not stop_flag.wait(2.0):
                spd = state["speed"] / (1024 * 1024)
                mb = state["done"] / (1024 * 1024)
                fp = (state["done"] * 100.0 / total_size) if total_size else 0
                log(f"        {rel}: {mb:.1f} MB / {(total_size or 0)/(1024*1024):.1f} MB ({fp:.1f}%) · {spd:.2f} MB/s · {tag}")
                prog = {"stage": "model_pull", "index": idx + 1, "count": len(files), "rel": rel,
                        "file_percent": round(fp, 1), "done_bytes": state["done"], "total_bytes": total_size,
                        "speed_mbs": round(spd, 2), "source": tag,
                        "overall_percent": round(((idx + min(max(fp, 0), 100) / 100.0) / max(len(files), 1)) * 100, 1),
                        "status": "downloading"}
                print("__HUB_PROGRESS__" + json.dumps(prog, ensure_ascii=False), flush=True)

        try:
            # 先探测文件大小与分段支持（url 在循环内闭包，用局部变量固定）
            cur_url = url
            total_size, can_range, err = probe_file(cur_url)
            if err:
                raise IOError(err)
            exp = exp_size or total_size
            if exp_size and total_size and exp_size != total_size:
                log(f"        提示：远端返回大小 {total_size} 与目录记录 {exp_size} 不同，以远端实际大小为准")
            if exp_size and exp_size < 4096 and total_size > 65536:
                pass
            # 简单内容检查：小 json 若返回 HTML 错误页会在后续大小校验或 JSON 解析中暴露
            if not can_range or not total_size:
                log("        服务端不支持 Range 分段，使用单流下载")
            else:
                log(f"        文件大小 {total_size/(1024*1024):.1f} MB，启用 8 线程分段并行下载")
            th = threading.Thread(target=reporter, daemon=True)
            th.start()
            try:
                if can_range and total_size > 32 * 1024 * 1024:
                    download_parallel(cur_url, part, total_size, 8, on_bytes)
                else:
                    if os.path.exists(part):
                        os.remove(part)
                    download_single_stream(cur_url, part, total_size, on_bytes)
            finally:
                stop_flag.set()
                th.join(timeout=3)

            real_sz = os.path.getsize(part)
            if exp and real_sz != exp:
                raise IOError(f"下载后大小 {real_sz} 与期望 {exp} 不一致（可能是权限错误页）")
            # 小文本配置额外防 HTML 假文件
            if real_sz < 1024 * 1024 and not part.endswith(".safetensors"):
                head = open(part, "rb").read(200).lstrip().lower()
                if head.startswith(b"<html") or head.startswith(b"<!doctype html"):
                    raise IOError("返回内容为 HTML 页面而非文件（可能是 404 或权限拦截）")
            os.replace(part, dest)
            dt_s = max(time.time() - t_start, 0.1)
            log(f"[完成] {rel} ({real_sz/(1024*1024):.1f} MB，平均 {real_sz/1048576/dt_s:.2f} MB/s，源: {tag})")
            print("__HUB_PROGRESS__" + json.dumps({"stage": "model_pull", "index": idx + 1, "count": len(files), "rel": rel, "file_percent": 100, "overall_percent": round((idx + 1) * 100.0 / max(len(files), 1), 1), "status": "ok", "source": tag}, ensure_ascii=False), flush=True)
            results_ok.append(rel)
            file_ok = True
            break
        except Exception as e:
            stop_flag.set()
            last_err = str(e)[:200]
            log(f"        [失败] 该源下载失败：{last_err}")
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass

    if not file_ok:
        log(f"[放弃] {rel} 所有候选源均下载失败，最后错误：{last_err}")
        results_fail.append({"rel": rel, "error": last_err})

summary = {"ok": len(results_fail) == 0 and len(results_ok) > 0, "dest_root": DEST_ROOT,
           "ok_files": results_ok, "failed": results_fail, "elapsed_s": round(time.time() - overall_start, 1)}
print("__MODEL_PULL_RESULT__" + json.dumps(summary, ensure_ascii=False), flush=True)
log("=" * 60)
if summary["ok"]:
    log(f"全部模型文件拉取成功！保存目录：{DEST_ROOT}")
else:
    log(f"底模拉取失败（成功 {len(results_ok)} 个，失败 {len(results_fail)} 个）。失败文件：")
    for f_ in results_fail:
        log(f"  - {f_['rel']}: {f_['error']}")
    log("请改用「切换国内/国外源重试」或在下方使用「手动上传底模」，上传后同样会自动同步到丹炉目录。")
sys.exit(0 if summary["ok"] else 2)
'''


# ---------------------------------------------------------------------------
# 缓存与注册表读写
# ---------------------------------------------------------------------------
_REG_CACHE: dict[str, list[dict]] = {}
_DS_SYNC_CACHE: dict[str, tuple[float, dict]] = {}
_TASKS: dict[str, dict] = {}
_TASKS_LOCK = threading.RLock()


def _profile(s, force=False) -> dict:
    return mp.get_profile(s, force=force, server_module=srv)


def _run(s, cmd: str, timeout: int = 30):
    return srv.exec_cmd(s, cmd, timeout=timeout)


def _q(v) -> str:
    return shlex.quote(str(v))


def _read_remote_json(s, path: str, default):
    _, out, _ = _run(s, f"cat {_q(path)} 2>/dev/null || true", timeout=15)
    if not out.strip():
        return default
    try:
        return json.loads(out)
    except Exception:
        return default


def _write_remote_text(s, path: str, content: str, mode: str = "644"):
    sftp = s.sftp()
    parent = path.rsplit("/", 1)[0]
    srv.sftp_makedirs(sftp, parent)
    tmp = f"{path}.tmp.{secrets.token_hex(3)}"
    with s.lock:
        with sftp.open(tmp, "w") as f:
            f.write(content)
        sftp.chmod(tmp, int(mode, 8))
        try:
            sftp.posix_rename(tmp, path)
        except Exception:
            sftp.rename(tmp, path)


def _registry_file(s) -> str:
    return f"{_profile(s)['config_dir']}/danlu_registry.json"


def _used_local_ports(danlus: list[dict]) -> set[int]:
    used = {d.get("local_port") for d in danlus if d.get("local_port")}
    return {int(x) for x in used}


def _alloc_local_port(danlus: list[dict], preferred: int = 0) -> int:
    used = _used_local_ports(danlus)
    if preferred and preferred not in used:
        return preferred
    base = 19200
    for p in range(base, base + 500):
        if p not in used:
            return p
    return base


def _builtin_entry(bid: str, profile: dict, port: Optional[int] = None, dir_override: str = "") -> dict:
    b = BUILTIN_DANLUS[bid]
    dir_path = dir_override or (profile["aitk_dir"] if bid == "aitoolkit" else profile["akiba_dir"])
    return {
        "id": bid, "name": b["name"], "kind": b["kind"],
        "repo_url": b["repo_url"], "clone_url": b["clone_url"], "branch": b["branch"],
        "submodules": b["submodules"],
        "dir": dir_path, "port": int(port or b["port"]), "local_port": b["local_port"],
        "models_dir": profile["aitk_models"] if bid == "aitoolkit" else profile["akiba_models"],
        "outputs_dir": profile["outputs_dir"], "own_datasets_dir": "",
        "venv_python": "", "start_cmd": "", "install_cmd": "",
        "source": "builtin", "color": b["color"], "emoji": b["emoji"], "icon_key": b["icon_key"],
        "presets": list(b["presets"]), "recommended_models": list(b["recommended_models"]),
        "desc": b["desc"], "ui_type": "web", "analysis": None, "shortcuts": [],
    }


def load_registry(s, refresh_from_disk: bool = False) -> list[dict]:
    sid = s.sid
    if not refresh_from_disk and sid in _REG_CACHE:
        return _REG_CACHE[sid]
    p = _profile(s)
    saved = _read_remote_json(s, _registry_file(s), None)
    items: list[dict] = []
    if isinstance(saved, list):
        items = [x for x in saved if isinstance(x, dict) and x.get("id")]

    by_id = {x["id"]: x for x in items}
    # 确保内置两个丹炉始终存在于选择列表中（未安装也显示为可拉取卡片）
    paths_saved = _read_remote_json(s, f"{p['config_dir']}/paths.json", {})
    for bid in ("aitoolkit", "akiba"):
        port_key = "aitk_port" if bid == "aitoolkit" else "akiba_port"
        s_port = int(paths_saved.get(port_key) or BUILTIN_DANLUS[bid]["port"]) if isinstance(paths_saved, dict) else BUILTIN_DANLUS[bid]["port"]
        if bid not in by_id:
            ent = _builtin_entry(bid, p, port=s_port)
            items.append(ent)
            by_id[bid] = ent
        else:
            ent = by_id[bid]
            # 修正旧路径到当前机器 profile 默认值（若目录已不存在且 profile 有自动发现的已安装目录）
            if not ent.get("port"):
                ent["port"] = s_port

    # 把自动发现的其它常见训练器加入注册表
    for det in p.get("detected_trainers") or []:
        dk, ddir = det.get("kind"), det.get("dir")
        if dk in ("aitoolkit", "akiba"):
            # 内置项默认目录已在 profile 中自动对齐到探测到的真实目录，这里跳过
            continue
        if any(e.get("dir") == ddir for e in items):
            continue
        did = f"disc_{dk}_{secrets.token_hex(2)}"
        items.append({
            "id": did, "name": f"{dk} (自动发现)", "kind": "generic",
            "repo_url": "", "clone_url": "", "branch": "", "submodules": False,
            "dir": ddir, "port": 7860, "local_port": _alloc_local_port(items),
            "models_dir": f"{ddir}/models", "outputs_dir": f"{ddir}/output", "own_datasets_dir": "",
            "venv_python": "", "start_cmd": "", "install_cmd": "",
            "source": "discovered", "color": "#8b5cf6", "emoji": "▣", "icon_key": "custom",
            "presets": [], "recommended_models": [], "desc": f"自动发现于 {ddir}",
            "ui_type": "web", "analysis": None, "shortcuts": [],
        })

    _REG_CACHE[sid] = items
    return items


def save_registry(s, items: list[dict]):
    _REG_CACHE[s.sid] = items
    p = _profile(s)
    _write_remote_text(s, _registry_file(s), json.dumps(items, ensure_ascii=False, indent=2))


def get_danlu(s, danlu_id: str) -> dict:
    for d in load_registry(s):
        if d.get("id") == danlu_id:
            return d
    raise HTTPException(404, f"未找到训练器/丹炉：{danlu_id}")


def _analyze_remote(s, target_dir: str) -> dict:
    _, out, err = _run(s, f"python3 -c {_q(_ANALYZE_SCRIPT)} {_q(target_dir)}", timeout=40)
    marker = "__ANALYZE_JSON__"
    if marker in out:
        try:
            return json.loads(out[out.rfind(marker) + len(marker):].strip().splitlines()[0])
        except Exception as e:
            return {"exists": False, "error": f"解析结果异常: {e}"}
    return {"exists": False, "error": (err or out)[:200] or "解析失败（远端需要 python3）"}


_PRESET_BG = {
    "aitk": "linear-gradient(135deg,#3b82f6,#1d4ed8)",
    "akiba": "linear-gradient(135deg,#fb923c,#c2410c)",
    "train": "linear-gradient(135deg,#f43f5e,#be123c)",
    "dataset": "linear-gradient(135deg,#f59e0b,#b45309)",
    "outputs": "linear-gradient(135deg,#22c55e,#15803d)",
    "logs": "linear-gradient(135deg,#10b981,#047857)",
    "models": "linear-gradient(135deg,#6366f1,#4338ca)",
    "paths": "linear-gradient(135deg,#0ea5e9,#0369a1)",
    "tool": "linear-gradient(135deg,#14b8a6,#0f766e)",
    "info": "linear-gradient(135deg,#8b5cf6,#5b21b6)",
    "term": "linear-gradient(135deg,#475569,#0f172a)",
    "hub": "linear-gradient(135deg,#ec4899,#be185d)",
}


def build_shortcuts(entry: dict, p: dict) -> list[dict]:
    """根据训练器解析结果生成可视化操作图标列表（对应前端图标网格与远端桌面图标）。"""
    did = entry["id"]
    icons: list[dict] = []
    title_short = re.sub(r"\s*\(.*?\)\s*", "", entry.get("name") or "训练器").strip()[:12]
    if len(title_short) > 10:
        title_short = title_short[:10]
    icon_main = entry.get("emoji") or "▣"

    icons.append({"key": f"{did}_ui", "icon_id": "monitor", "name": f"{title_short} WebUI" if not title_short.lower().endswith("ui") else title_short,
                  "sub": f"WebUI 界面 · 端口 {entry['port']}", "icon": icon_main, "bg": "",
                  "act": "webui", "danlu": did})
    preset = (entry.get("presets") or [""])[0]
    icons.append({"key": f"{did}_train", "icon_id": "flame", "name": "训练任务", "sub": "参数配置开炉", "icon": "▶", "bg": "",
                  "act": "train", "danlu": did, "preset": preset})
    icons.append({"key": f"{did}_ds", "icon_id": "upload", "name": "上传训练集", "sub": "自动同步到丹炉", "icon": "↑", "bg": "",
                  "act": "dataset", "danlu": did})
    icons.append({"key": f"{did}_out", "icon_id": "download", "name": "训练完成输出", "sub": "下载训练权重", "icon": "↓", "bg": "",
                  "act": "outputs", "danlu": did})
    icons.append({"key": f"{did}_log", "icon_id": "fileText", "name": "训练日志", "sub": "实时进度跟踪", "icon": "▤", "bg": "",
                  "act": "logs", "danlu": did})
    icons.append({"key": f"{did}_model", "icon_id": "layers", "name": "底模拉取/上传", "sub": "自动同步底模路径", "icon": "◆", "bg": "",
                  "act": "models", "danlu": did})
    icons.append({"key": f"{did}_mdir", "icon_id": "folder", "name": "底模目录", "sub": "打开丹炉模型目录", "icon": "□", "bg": "",
                  "act": "folder", "path": entry.get("models_dir") or ""})

    analysis = entry.get("analysis") or {}
    # 根据内部文件解析结果追加专属能力图标
    tscripts = analysis.get("tool_scripts") or []
    if tscripts and entry.get("kind") not in ("akiba",):
        ts = tscripts[0]
        icons.append({"key": f"{did}_tagger", "icon_id": "tag", "name": "打标/工具脚本", "sub": ts[:18], "icon": "✎\ufe0e", "bg": "",
                      "act": "tool", "script": f"{entry['dir']}/{ts}", "cwd": entry["dir"], "python": analysis.get("python_bin") or "python3"})
    if analysis.get("train_scripts") and entry.get("kind") not in ("akiba", "aitoolkit"):
        icons.append({"key": f"{did}_cli", "icon_id": "terminal", "name": "命令行训练", "sub": f"{len(analysis['train_scripts'])} 个训练脚本", "icon": "▸", "bg": "",
                      "act": "trainCmd", "danlu": did})
    if analysis.get("config_samples"):
        icons.append({"key": f"{did}_cfg", "icon_id": "sliders", "name": "配置样例", "sub": f"解析到 {len(analysis['config_samples'])} 份", "icon": "≡", "bg": "",
                      "act": "configs", "danlu": did})

    icons.append({"key": f"{did}_paths", "icon_id": "settings", "name": "路径配置", "sub": "目录/端口 TOML", "icon": "⚙\ufe0e", "bg": "",
                  "act": "paths"})
    icons.append({"key": f"{did}_info", "icon_id": "search", "name": "解析详情", "sub": "训练器结构解析报告", "icon": "◎", "bg": "",
                  "act": "danluInfo", "danlu": did})
    icons.append({"key": f"{did}_desk", "icon_id": "monitor", "name": "生成桌面图标", "sub": "远端图形桌面" if p.get("has_desktop") else "当前无图形桌面", "icon": "▦", "bg": "",
                  "act": "desktopIcons"})
    icons.append({"key": f"{did}_term", "icon_id": "terminal", "name": "终端", "sub": "命令行环境", "icon": ">_", "bg": "",
                  "act": "terminal"})
    return icons


def _apply_analysis_to_entry(entry: dict, analysis: dict, p: dict):
    entry["analysis"] = analysis
    if not entry.get("kind") or entry["kind"] == "generic":
        kg = analysis.get("kind_guess") or "generic"
        entry["kind"] = kg if kg in ("aitoolkit", "akiba") else "generic"
    if analysis.get("models_dir"):
        entry["models_dir"] = analysis["models_dir"]
    if analysis.get("outputs_dir"):
        entry["outputs_dir"] = analysis["outputs_dir"]
    entry["own_datasets_dir"] = analysis.get("own_datasets_dir") or ""
    entry["venv_python"] = analysis.get("venv_python") or ""
    if analysis.get("ui_type"):
        entry["ui_type"] = analysis["ui_type"]
    # 若非内置固定端口，且当前端口被占用则采用解析出的默认端口（由启动/状态检查决定）
    if entry.get("kind") not in ("aitoolkit", "akiba") and not entry.get("port_fixed"):
        dp = int(analysis.get("default_port") or entry.get("port") or 7860)
        entry["port"] = dp
    if entry.get("kind") == "aitoolkit" and not entry.get("presets"):
        entry["presets"] = ["moss", "krea2"]
        entry["recommended_models"] = ["moss", "krea2"]
    if entry.get("kind") == "akiba" and not entry.get("presets"):
        entry["presets"] = ["anima"]
        entry["recommended_models"] = ["anima"]
    entry["shortcuts"] = build_shortcuts(entry, p)


def analyze_and_save(s, danlu_id: str) -> dict:
    items = load_registry(s)
    entry = next((d for d in items if d["id"] == danlu_id), None)
    if not entry:
        raise HTTPException(404, "丹炉不存在")
    p = _profile(s)
    analysis = _analyze_remote(s, entry["dir"])
    # 若解析前 models_dir 为空（新建空目录），写回
    _apply_analysis_to_entry(entry, analysis, p)
    if entry.get("kind") == "akiba" and not entry.get("anima_models"):
        entry["anima_models"] = f"{entry['models_dir'].rstrip('/')}/anima"
    save_registry(s, items)
    return entry


# ---------------------------------------------------------------------------
# 丹炉 UI 启停、数据集与模型目录同步
# ---------------------------------------------------------------------------
def start_script_for(entry: dict, p: dict) -> str:
    did = entry["id"]
    d = entry["dir"]
    port = int(entry.get("port") or 7860)
    hf = p["hf_cache"]
    models_dir = entry.get("models_dir") or f"{d}/models"
    node_dir = entry.get("node_bin_dir") or ""

    if entry.get("start_cmd"):
        cmd = (entry["start_cmd"].replace("{dir}", d).replace("{port}", str(port))
               .replace("{python}", entry.get("venv_python") or "python3")
               .replace("{hf_cache}", hf).replace("{home}", p["home"]))
    elif entry.get("kind") == "aitoolkit":
        py = entry.get("venv_python") or f"{d}/.venv/bin/python"
        cmd = (f"cd {_q(d)}/ui && export MODELS_PATH={_q(models_dir)} HF_HOME={_q(hf)} "
               "HF_ENDPOINT=https://hf-mirror.com NO_ALBUMENTATIONS_UPDATE=1 && "
               f"exec npm run start -- --port {port}")
    elif entry.get("kind") == "akiba":
        py = f"{d}/venv/bin/python"
        cmd = (f"cd {_q(d)} && export HF_HOME={_q(hf)} HF_ENDPOINT=https://hf-mirror.com PYTHONUTF8=1 && "
               f"exec {py} gui.py --host 127.0.0.1 --port {port} --no-open-browser "
               "--skip-prepare-environment --skip-prepare-onnxruntime")
    else:
        cands = ((entry.get("analysis") or {}).get("start_candidates")) or []
        chosen = None
        for c in cands:
            if c.get("script") and not c.get("is_node"):
                chosen = c
                break
        if chosen is None and cands:
            chosen = cands[0]
        if chosen is None:
            cmd = f"echo '未找到可自动启动的 WebUI 入口，请在自定义设置中填写启动命令' >&2; exit 1"
        elif chosen.get("is_node"):
            nd = entry["dir"]
            if entry.get("analysis", {}).get("node_ui_dir"):
                nd = entry["analysis"]["node_ui_dir"]
            cmd = (f"cd {_q(nd)} && export PORT={port} && "
                   f"(exec npm run dev -- --port {port} || exec npm run start -- --port {port})")
        elif chosen.get("use_gradio_env"):
            cmd = (f"cd {_q(d)} && export GRADIO_SERVER_NAME=127.0.0.1 GRADIO_SERVER_PORT={port} PORT={port} && "
                   f"exec {chosen['cmd']}")
        else:
            cmd = f"cd {_q(d)} && export PORT={port} GRADIO_SERVER_PORT={port} GRADIO_SERVER_NAME=127.0.0.1 && exec {chosen['cmd']}"

    return """#!/bin/bash
export PATH={node_dir + ':/usr/local/bin:' if node_dir else '/usr/local/bin:'}$PATH
export HF_HOME={_q(hf)}
export HF_ENDPOINT=${{HF_ENDPOINT:-https://hf-mirror.com}}
export PYTHONUNBUFFERED=1
export PYTHONUTF8=1
cd {_q(d)}
echo $$ > {p['danlu_root']}/run/{did}.pid
{cmd}
"""


def start_danlu_ui(s, danlu_id: str, wait_s: int = 22) -> dict:
    p = _profile(s)
    entry = get_danlu(s, danlu_id)
    # 若内置丹炉未在注册表目录但在 profile 发现目录存在，更新路径
    d = entry["dir"]
    remote_port = int(entry.get("port") or 7860)
    port_key = "aitk_port" if danlu_id == "aitoolkit" else ("akiba_port" if danlu_id == "akiba" else "")
    if port_key:
        _, po, _ = _run(s, "python3 -c \"import json;print(json.load(open({_q(p['config_dir'] + '/paths.json')})).get('{port_key}',''))\" 2>/dev/null || true", timeout=10)
        if po.strip().isdigit():
            remote_port = int(po.strip())

    start_sh = f"{p['danlu_root']}/bin/start_{danlu_id}.sh"
    script = start_script_for(entry, p)
    # 先写 pid 目录
    _run(s, f"mkdir -p {_q(p['danlu_root'] + '/bin')} {_q(p['danlu_root'] + '/run')} {_q(p['log_dir'])}", timeout=10)
    _write_remote_text(s, start_sh, script, mode="755")
    log_file = f"{p['log_dir']}/{danlu_id}_ui.log"
    code, out, _ = _run(s, (
        f"if curl -s -o /dev/null -m 2 http://127.0.0.1:{remote_port}/; then echo ALREADY_UP; "
        f"else setsid nohup bash {_q(start_sh)} >> {_q(log_file)} 2>&1 < /dev/null & echo STARTED; fi"
    ), timeout=15)

    ready = False
    for _ in range(int(wait_s / 1.5)):
        _, o, _ = _run(s, f"curl -s -o /dev/null -m 2 -w '%{{http_code}}' http://127.0.0.1:{remote_port}/ 2>/dev/null || true", timeout=6)
        if o.strip() in ("200", "301", "302", "307"):
            ready = True
            break
        time.sleep(1.5)
    local_url = ""
    if ready or "ALREADY_UP" in out:
        ready = True
        local_url = tr.ensure_forward(s, remote_port, int(entry.get("local_port") or 19200))
    entry["port"] = remote_port
    srv.add_log("训练", f"启动训练器 UI ({entry['name']})", f"端口 {remote_port}，{'已就绪' if ready else '仍在启动中'}",
                sid=s.sid, host=s.host, ok=ready)
    if not ready:
        _, tail, _ = _run(s, f"tail -n 12 {_q(log_file)} 2>/dev/null | tr '\\n' ' '", timeout=10)
        return {"ok": False, "local_url": "", "remote_port": remote_port, "log_tail": tail[:400],
                "message": f"{entry['name']} 正在启动或启动失败（{tail[-200:] or '请查看训练日志'}），可稍后重试打开界面"}
    return {"ok": True, "local_url": local_url, "remote_port": remote_port, "message": f"{entry['name']} 已启动"}


def stop_danlu_ui(s, danlu_id: str) -> dict:
    p = _profile(s)
    entry = get_danlu(s, danlu_id)
    d = entry["dir"]
    pid_file = f"{p['danlu_root']}/run/{danlu_id}.pid"
    cmd = (
        f"if [ -f {_q(pid_file)} ]; then pid=$(cat {_q(pid_file)} 2>/dev/null); "
        "case \"$pid\" in ''|*[!0-9]*) ;; *) kill -TERM -- -\"$pid\" 2>/dev/null; kill -TERM \"$pid\" 2>/dev/null; sleep 1; kill -KILL -- -\"$pid\" 2>/dev/null ;; esac; fi; "
    )
    if danlu_id == "aitoolkit" or entry.get("kind") == "aitoolkit":
        cmd += f"pkill -f {_q(d + '/ui')} 2>/dev/null; true"
    else:
        # 仅杀匹配该目录的 gui.py 进程，避免误伤其它实例
        cmd += f"pkill -f {_q(d + '.*gui.py')} 2>/dev/null; true"
    _run(s, cmd, timeout=15)
    with tr._FWD_LOCK:
        for k in [k for k in list(tr._FORWARDERS.keys()) if k[0] == s.sid and k[1] == int(entry.get("port") or 0)]:
            fwd = tr._FORWARDERS.pop(k, None)
            if fwd:
                fwd.close()
    srv.add_log("训练", f"停止训练器 UI ({entry['name']})", "", sid=s.sid, host=s.host)
    return {"ok": True}


_DATASET_SYNC_SCRIPT = r'''
import json, os, sys, sqlite3, urllib.request

root = sys.argv[1]
items = json.loads(sys.argv[2])
os.makedirs(root, exist_ok=True)
subdirs = sorted(d for d in os.listdir(root)
                 if os.path.isdir(os.path.join(root, d)) and not d.startswith("."))
res = {"root": root, "subdirs": subdirs, "instances": [], "aitoolkit": None, "akiba": None}

def http_json(url, method="GET", body=None, timeout=10):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

for it in items:
    did, kind, d, port = it["id"], it.get("kind"), it["dir"], int(it.get("port") or 0)
    if not os.path.isdir(d):
        continue
    row = {"id": did, "name": it.get("name") or did, "kind": kind, "port": port}
    if kind == "aitoolkit":
        offline_ok = False
        db_path = os.path.join(d, "aitk_db.db")
        if os.path.isfile(db_path):
            try:
                con = sqlite3.connect(db_path, timeout=5)
                cur = con.execute("UPDATE Settings SET value=? WHERE key='DATASETS_FOLDER'", (root,))
                if cur.rowcount == 0:
                    con.execute("INSERT INTO Settings (key, value) VALUES ('DATASETS_FOLDER', ?)", (root,))
                con.commit()
                con.close()
                offline_ok = True
            except Exception as e:
                row["db_err"] = str(e)[:80]
        folder_cfg = {"ok": False, "visible": [], "matched": False, "folder": root}
        try:
            st = http_json(f"http://127.0.0.1:{port}/api/settings", timeout=8)
            body = {"HF_TOKEN": st.get("HF_TOKEN") or "",
                    "TRAINING_FOLDER": st.get("TRAINING_FOLDER") or os.path.join(d, "output"),
                    "DATASETS_FOLDER": root,
                    "MODELS_PATH": st.get("MODELS_PATH") or os.path.join(d, "models")}
            http_json(f"http://127.0.0.1:{port}/api/settings", method="POST", body=body, timeout=10)
            vis = http_json(f"http://127.0.0.1:{port}/api/datasets/list", timeout=8)
            vis = vis if isinstance(vis, list) else []
            folder_cfg = {"ok": True, "folder": root, "visible": sorted(vis),
                          "matched": all(x in vis for x in subdirs), "offline_saved": offline_ok}
        except Exception as e:
            folder_cfg = {"ok": offline_ok, "folder": root, "visible": subdirs if offline_ok else [],
                          "matched": True if offline_ok else False, "offline_saved": offline_ok,
                          "note": "已离线写入配置，WebUI 未运行时启动后自动生效" if offline_ok else str(e)[:100]}
        row.update(folder_cfg)
        row["label"] = row["name"] + " · Target Dataset"
        row["where"] = "内嵌界面 → New Job → Dataset → Target Dataset 下拉框（或顶部 Datasets 页）"
        if did == "aitoolkit" or not res["aitoolkit"] or folder_cfg["ok"]:
            if did == "aitoolkit" or res["aitoolkit"] is None:
                res["aitoolkit"] = folder_cfg
        res["instances"].append(row)
    elif kind == "akiba" or os.path.isdir(os.path.join(d, "mikazuki")):
        offline_ok = False
        cfg_p = os.path.join(d, "assets", "config.json")
        try:
            data = {}
            if os.path.isfile(cfg_p):
                try:
                    data = json.load(open(cfg_p, encoding="utf-8")) or {}
                except Exception:
                    data = {}
            data["datasets_root"] = root
            os.makedirs(os.path.dirname(cfg_p), exist_ok=True)
            json.dump(data, open(cfg_p, "w", encoding="utf-8"), ensure_ascii=False, indent=4)
            offline_ok = True
        except Exception as e:
            row["cfg_err"] = str(e)[:80]
        folder_cfg = {"ok": False, "root": root, "visible": []}
        try:
            http_json(f"http://127.0.0.1:{port}/api/datasets/root", method="PUT", body={"path": root}, timeout=10)
            lst = http_json(f"http://127.0.0.1:{port}/api/datasets", timeout=20)
            ds = (lst.get("data") or {}).get("datasets") or []
            vis = sorted(x.get("name") for x in ds if x.get("name"))
            folder_cfg = {"ok": True, "root": root, "visible": vis, "matched": all(x in vis for x in subdirs)}
        except Exception as e:
            folder_cfg = {"ok": offline_ok, "root": root, "visible": subdirs if offline_ok else [],
                          "offline_saved": offline_ok,
                          "note": "已离线写入配置，WebUI 启动后自动生效" if offline_ok else str(e)[:100]}
        row.update(folder_cfg)
        row["label"] = row["name"] + " · 选择训练集弹窗"
        row["where"] = "内嵌界面 → 训练页面 train_data_dir 右侧「选择训练集/选择数据集」按钮"
        if did == "akiba" or res["akiba"] is None:
            res["akiba"] = folder_cfg
        res["instances"].append(row)

print("__DANLU_SYNC_JSON__" + json.dumps(res, ensure_ascii=False))
'''


def sync_datasets_to_danlus(s, root: str = "", force: bool = False) -> dict:
    p = _profile(s)
    root = root or p["datasets_dir"]
    now = time.time()
    ck = f"{s.sid}:{root}"
    cached = _DS_SYNC_CACHE.get(ck)
    if not force and cached and now - cached[0] < 45:
        return cached[1]
    items = []
    for d in load_registry(s):
        kind = d.get("kind")
        items.append({"id": d["id"], "name": d.get("name"), "kind": kind, "dir": d["dir"], "port": int(d.get("port") or 0)})
    script_p = f"{p['danlu_root']}/bin/sync_dataset_roots.py"
    _write_remote_text(s, script_p, _DATASET_SYNC_SCRIPT)
    _, out, err = _run(s, f"python3 {_q(script_p)} {_q(root)} {_q(json.dumps(items, ensure_ascii=False))}", timeout=60)
    res = {"root": root, "aitoolkit": {"ok": False}, "akiba": {"ok": False}, "instances": []}
    marker = "__DANLU_SYNC_JSON__"
    if marker in out:
        try:
            res = json.loads(out[out.rfind(marker) + len(marker):].strip().splitlines()[0])
        except Exception as e:
            res["error"] = str(e)
    else:
        res["error"] = (err or out)[:200]
    # 确保至少有默认键供旧前端显示
    res.setdefault("aitoolkit", {"ok": False})
    res.setdefault("akiba", {"ok": False})
    _DS_SYNC_CACHE[ck] = (now, res)
    return res


def actual_models_dir(s, entry: dict) -> str:
    """公开的模型目录解析（含 AIToolkit MODELS_PATH 自动探测）。"""
    return _actual_models_dir(s, entry)


def _actual_models_dir(s, entry: dict) -> str:
    """探测目标丹炉真实模型目录：AIToolkit 读取其数据库/接口的 MODELS_PATH，其余用 models_dir。"""
    kind = entry.get("kind")
    d = entry.get("models_dir") or f"{entry['dir']}/models"
    if kind == "aitoolkit":
        # 优先从数据库 Settings 表读取（丹炉未启动也准确）
        py = (
            "import sqlite3,sys,os\n"
            "db=os.path.join(sys.argv[1],'aitk_db.db')\n"
            "v=''\n"
            "if os.path.isfile(db):\n"
            "  try:\n"
            "    c=sqlite3.connect(db,timeout=3); r=c.execute(\"SELECT value FROM Settings WHERE key='MODELS_PATH'\").fetchone(); v=r[0] if r else ''\n"
            "  except Exception: pass\n"
            "print('MPATH=' + (v or ''))\n"
        )
        _, out, _ = _run(s, f"python3 -c {_q(py)} {_q(entry['dir'])}", timeout=10)
        for line in (out or "").splitlines():
            if line.startswith("MPATH="):
                val = line[6:].strip()
                if val.startswith("/"):
                    return val.rstrip("/")
    return d.rstrip("/")


# ---------------------------------------------------------------------------
# 后台任务（拉取丹炉 / 自定义安装 / 模型拉取）
# ---------------------------------------------------------------------------
def _launch_task(s, kind: str, title: str, script_body: str, meta: dict) -> dict:
    p = _profile(s)
    task_id = f"{kind}_{dt.datetime.now().strftime('%H%M%S')}_{secrets.token_hex(3)}"
    log_path = f"{p['log_dir']}/hub-{task_id}.log"
    script_path = f"{p['danlu_root']}/bin/task_{task_id}.sh"
    pid_path = f"{p['danlu_root']}/run/{task_id}.pid"
    full = (
        "#!/bin/bash\n"
        f"echo $$ > {_q(pid_path)}\n"
        "export PATH=/usr/local/bin:$PATH\n"
        "export PYTHONUNBUFFERED=1 PYTHONUTF8=1\n"
        f"{script_body}\n"
        "rc=$?\n"
        "echo \"__WB_TASK_EXIT=$rc\" >> {_q(log_path)}\n"
        "echo \"__WB_TASK_EXIT=$rc\"\n"
    )
    _write_remote_text(s, script_path, full, mode="755")
    _run(s, f"mkdir -p {_q(p['log_dir'])} {_q(p['danlu_root'] + '/run')}; "
            f"setsid nohup bash {_q(script_path)} >> {_q(log_path)} 2>&1 < /dev/null & echo $!", timeout=10)
    with _TASKS_LOCK:
        _TASKS[task_id] = {
            "task_id": task_id, "sid": s.sid, "kind": kind, "title": title, "status": "running",
            "log_path": log_path, "script_path": script_path, "pid_path": pid_path,
            "created_at": time.time(), "progress": {}, "result": None, "meta": meta, "handled": False,
        }
    return {"task_id": task_id, "log_path": log_path, "status": "running"}


def _task_exit_and_tail(s, task: dict, max_bytes: int = 22000) -> tuple[Optional[int], str]:
    cmd = (
        "python3 -c " + _q(
            "import os,sys\n"
            "lp=sys.argv[1]; pf=sys.argv[2]\n"
            "txt=''\n"
            "if os.path.isfile(lp):\n"
            "    with open(lp,'rb') as f:\n"
            "        f.seek(0,2); sz=f.tell(); f.seek(max(0,sz-" + str(max_bytes) + ")); txt=f.read().decode('utf-8','replace')\n"
            "print('__TAIL_LEN__' + str(len(txt)))\n"
            "print(txt)\n"
        ) + f" {_q(task['log_path'])} {_q(task['pid_path'])}"
    )
    _, out, _ = _run(s, cmd, timeout=20)
    body = out.split("\n", 1)[1] if out.startswith("__TAIL_LEN__") and "\n" in out else out
    code = None
    for line in body.splitlines()[::-1]:
        m = re.search(r"__WB_TASK_EXIT=(\d+)", line)
        if m:
            code = int(m.group(1))
            break
    return code, body


def _parse_progress_lines(text: str) -> dict:
    last = {}
    for m in re.finditer(r"__HUB_PROGRESS__(\{.*?\})(?:\n|$)", text):
        try:
            last = json.loads(m.group(1))
        except Exception:
            pass
    return last


def _post_task_finish(s, task: dict, log_text: str, exit_code: int):
    """任务结束后自动执行：解析训练器生成图标、同步数据集根目录、创建桌面图标、登记模型绑定等。"""
    meta = task["meta"]
    kind = task["kind"]
    res = None
    for line in log_text.splitlines()[::-1]:
        if line.startswith("__MODEL_PULL_RESULT__"):
            try:
                res = json.loads(line[len("__MODEL_PULL_RESULT__"):])
            except Exception:
                pass
            break
        if line.startswith("__HUB_RESULT__"):
            try:
                res = json.loads(line[len("__HUB_RESULT__"):])
            except Exception:
                pass
            break

    p = _profile(s)
    try:
        if kind in ("pull_builtin", "custom_git", "install_custom"):
            ids = meta.get("danlu_ids") or ([meta["danlu_id"]] if meta.get("danlu_id") else [])
            items = load_registry(s, refresh_from_disk=True)
            changed = False
            for did in ids:
                ent = next((x for x in items if x["id"] == did), None)
                if not ent:
                    continue
                analysis = _analyze_remote(s, ent["dir"])
                _apply_analysis_to_entry(ent, analysis, p)
                changed = True
            if changed:
                save_registry(s, items)
            sync_datasets_to_danlus(s, p["datasets_dir"], force=True)
            desktop_info = create_desktop_icons(s)
            if meta.get("start_ui") and exit_code == 0:
                start_results = {}
                for did in ids:
                    try:
                        start_results[did] = start_danlu_ui(s, did, wait_s=16)
                    except Exception as e:
                        start_results[did] = {"ok": False, "message": str(e)}
                meta["start_results"] = start_results
            meta["desktop_info"] = desktop_info

        elif kind == "model_pull":
            # 删除含 HF Token 的临时配置，避免残留敏感信息
            cfg_path = meta.get("cfg_path")
            if cfg_path:
                _run(s, f"rm -f {_q(cfg_path)}", timeout=5)
            if res and res.get("ok") and meta.get("catalog_id"):
                _apply_model_binding(s, meta["danlu_id"], meta["catalog_id"], meta.get("models_root") or res["dest_root"])
    except Exception as e:
        meta["post_error"] = str(e)[:300]
    task["result"] = res
    task["handled"] = True


def _apply_model_binding(s, danlu_id: str, catalog_id: str, models_root: str):
    """模型拉取成功后，更新训练预设的默认路径绑定（vae/te/base_model），训练表单自动填入新模型路径。"""
    p = _profile(s)
    bfile = f"{p['config_dir']}/model_bindings.json"
    b = _read_remote_json(s, bfile, {})
    if not isinstance(b, dict):
        b = {}
    root = models_root.rstrip("/")

    if catalog_id == "anima":
        mdir = f"{root}/anima"
        b["anima"] = {
            "base_model": f"{mdir}/anima-base-v1.0.safetensors",
            "vae_path": f"{mdir}/qwen_image_vae.safetensors",
            "te_path": f"{mdir}/qwen_3_06b_base.safetensors",
            "output_dir": f"{p['outputs_dir']}/anima_lora",
        }
    elif catalog_id == "moss":
        mdir = f"{root}/moss-base-bf16"
        b["moss"] = {
            "base_model": mdir,
            "vae_path": f"{mdir}/vae/diffusion_pytorch_model.safetensors",
            "te_path": f"{mdir}/text_encoder",
            "output_dir": f"{p['outputs_dir']}/moss_lora",
        }
    elif catalog_id == "krea2":
        mdir = f"{root}/krea2_raw_bf16"
        b["krea2"] = {
            "base_model": f"{mdir}/krea2_raw_bf16.safetensors",
            "vae_path": f"{mdir}/qwen_image/vae",
            "te_path": f"{mdir}/qwen3vl",
            "output_dir": f"{p['outputs_dir']}/krea2_lora",
        }
    _write_remote_text(s, bfile, json.dumps(b, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# 内置丹炉拉取脚本（不依赖 /root 固定路径，全部按 profile 生成）
# ---------------------------------------------------------------------------
def clear_session_cache(sid: str):
    """会话断开时清理内存缓存（注册表下次从远端文件重新加载，转发器由 trainer 模块关闭）。"""
    _REG_CACHE.pop(sid, None)
    for k in [k for k in list(_DS_SYNC_CACHE.keys()) if k.startswith(sid + ":")]:
        _DS_SYNC_CACHE.pop(k, None)


def start_builtin_pull(s, target: str = "aitoolkit", install_deps: bool = True, start_ui: bool = True,
                       repair: bool = False, dir_override: str = "") -> dict:
    """启动内置丹炉拉取后台任务（供 hub 路由与 trainer 安装接口共同调用）。"""
    targets = ["aitoolkit", "akiba"] if target == "all" else [target]
    for t in targets:
        if t not in BUILTIN_DANLUS:
            raise HTTPException(400, f"不支持的内置丹炉：{t}")
    p = _profile(s, force=True)
    items = load_registry(s, refresh_from_disk=True)
    scripts_parts, ids = [], []
    for bid in targets:
        b = BUILTIN_DANLUS[bid]
        ent = next((d for d in items if d["id"] == bid), None)
        dover = dir_override.strip() if len(targets) == 1 and dir_override.strip() else ""
        if ent is None:
            ent = _builtin_entry(bid, p, dir_override=dover)
            items.append(ent)
        else:
            if dover:
                ent["dir"] = dover.rstrip("/")
                ent["models_dir"] = (f"{ent['dir']}/models" if bid == "aitoolkit" else f"{ent['dir']}/sd-models")
            ent["port"] = int(ent.get("port") or b["port"])
            if ent.get("kind") == "aitoolkit":
                ent["models_dir"] = ent.get("models_dir") or f"{ent['dir']}/models"
            elif ent.get("kind") == "akiba":
                ent["models_dir"] = ent.get("models_dir") or f"{ent['dir']}/sd-models"
        ent["shortcuts"] = build_shortcuts(ent, p)
        body, node_dir = _builtin_pull_script(bid, ent, p, {"install_deps": install_deps, "repair": repair})
        if node_dir:
            ent["node_bin_dir"] = node_dir
        scripts_parts.append(f"\necho '\\n########## 拉取 {b['name']} ##########'\n" + body + "\n")
        ids.append(bid)

    save_registry(s, items)
    script_all = "\n".join(scripts_parts) + "\n"
    launched = _launch_task(s, "pull_builtin", f"拉取内置丹炉 ({', '.join(targets)})", script_all,
                            {"danlu_ids": ids, "start_ui": start_ui})
    srv.add_log("训练", "启动内置丹炉拉取", f"{targets} 日志={launched['log_path']}", sid=s.sid, host=s.host)
    return {"ok": True, **launched, "danlu_ids": ids,
            "message": "内置丹炉拉取任务已在远端后台启动，日志将实时更新；拉取完成后自动生成界面、图标与路径映射"}


def start_custom_install(s, danlu_id: str, install_deps: bool = True) -> dict:
    """对已注册（自定义/其他）训练器执行安装命令并刷新解析与图标。"""
    entry = get_danlu(s, danlu_id)
    lines = [f"cd {_q(entry['dir'])}", "export PATH=/usr/local/bin:$PATH"]
    ic = (entry.get("install_cmd") or "").strip()
    if ic:
        lines.append(f"bash -c {_q(ic)}")
    elif install_deps:
        lines += [
            "if [ -f requirements.txt ]; then",
            "  python3 -m venv --system-site-packages .venv 2>/dev/null || python3 -m venv .venv",
            "  .venv/bin/python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple || .venv/bin/python -m pip install -r requirements.txt",
            "fi",
        ]
    return _launch_task(s, "install_custom", f"安装/初始化 {entry['name']}",
                        "\n".join(lines) + "\nexit 0\n",
                        {"danlu_id": entry["id"], "danlu_ids": [entry["id"]], "start_ui": False})


def _builtin_pull_script(bid: str, entry: dict, p: dict, opts: dict) -> str:
    d = entry["dir"]
    port = int(entry.get("port") or BUILTIN_DANLUS[bid]["port"])
    repo = BUILTIN_DANLUS[bid]["clone_url"]
    sub = "--recurse-submodules --shallow-submodules" if BUILTIN_DANLUS[bid].get("submodules") else ""
    install_deps = bool(opts.get("install_deps", True))
    repair = bool(opts.get("repair", False))
    arch_suffix = "arm64" if p.get("arch") == "aarch64" else "x64"
    node_dir = f"{p['danlu_root']}/node20"

    common = """
echo "================ 拉取环境检查 ================"
echo "目标目录: {d}   端口: {port}"
export PATH={node_dir}/bin:/usr/local/bin:$PATH
export HF_HOME={_q(p['hf_cache'])} HF_ENDPOINT=https://hf-mirror.com NO_ALBUMENTATIONS_UPDATE=1
mkdir -p {_q(p['danlu_root'] + '/bin')} {_q(p['datasets_dir'])} {_q(p['outputs_dir'])} {_q(p['hf_cache'])}

SUDO=""
if [ "$(id -u)" != "0" ] && command -v sudo >/dev/null 2>&1; then SUDO="sudo -n"; fi
if ! command -v git >/dev/null 2>&1; then
  echo "安装 git ..."
  if [ -n "$SUDO" ] || [ "$(id -u)" = "0" ]; then $SUDO apt-get update -qq || true; $SUDO apt-get install -y -qq git curl ca-certificates python3-venv || true; fi
fi

# 拉取仓库（GitHub 直连失败自动切换 ghfast 加速镜像）
if [ -d {_q(d + '/.git')} ]; then
  echo "目录已存在 git 仓库，执行 git pull 更新 ..."
  cd {_q(d)}
  git -c http.version=HTTP/1.1 pull --ff-only || echo "[提示] git pull 跳过（保留本地现有代码）"
else
  if [ -d {_q(d)} ] && [ "$(ls -A {_q(d)} 2>/dev/null | head -1)" ]; then
    echo "[错误] 目标目录非空且不是 git 仓库：{d}，请更换目标目录或先备份清空"
    exit 10
  fi
  rm -rf {_q(d)}
  echo "开始拉取: {repo}"
  git -c http.version=HTTP/1.1 clone --depth 1 {sub} {_q(repo)} {_q(d)} && CLONE_OK=1 || CLONE_OK=0
  if [ "$CLONE_OK" = "0" ]; then
    echo "GitHub 直连失败，自动切换加速镜像 ghfast.top 重试 ..."
    git -c http.version=HTTP/1.1 clone --depth 1 {sub} {_q('https://ghfast.top/' + repo)} {_q(d)}
  fi
  cd {_q(d)}
  git -c url."https://ghfast.top/https://github.com/".insteadOf="https://github.com/" submodule update --init --depth 1 --recursive 2>/dev/null || true
fi
mkdir -p {_q(d + '/logs')}
"""
    if bid == "aitoolkit":
        body = common + """
if [ "{install_deps}" = "True" ]; then
  echo "==== [1/3] Python 虚拟环境与依赖（优先复用系统已有 torch） ===="
  if [ ! -x {_q(d + '/.venv/bin/python')} ] || [ "{repair}" = "True" ]; then
    python3 -m venv --system-site-packages {_q(d + '/.venv')} 2>/dev/null || python3 -m venv {_q(d + '/.venv')}
  fi
  VPY={_q(d + '/.venv/bin/python')}
  $VPY -m pip install --upgrade pip -q -i https://pypi.tuna.tsinghua.edu.cn/simple || true
  if ! $VPY -m pip install -r {_q(d + '/requirements.txt')} -i https://pypi.tuna.tsinghua.edu.cn/simple; then
    echo "清华 PyPI 镜像安装部分包失败，自动回退官方 PyPI 重试 ..."
    $VPY -m pip install -r {_q(d + '/requirements.txt')}
  fi
  $VPY -m pip install pytorch-optimizer -q -i https://pypi.tuna.tsinghua.edu.cn/simple || $VPY -m pip install pytorch-optimizer -q || true
  $VPY -c "import torch; print('Python OK, torch=', torch.__version__, 'cuda=', torch.cuda.is_available())"

  echo "==== [2/3] Node.js 与 WebUI 构建 ===="
  NEED_NODE=0
  if ! command -v node >/dev/null 2>&1; then NEED_NODE=1; else
    NMAJ=$(node -v | sed 's/v//' | cut -d. -f1)
    [ "$NMAJ" -lt 18 ] 2>/dev/null && NEED_NODE=1
  fi
  if [ "$NEED_NODE" = "1" ]; then
    echo "安装便携 Node.js v20 到 {node_dir} ..."
    mkdir -p {_q(node_dir)}
    curl -fsSL -m 300 -o /tmp/wb_node20.tar.xz https://registry.npmmirror.com/-/binary/node/v20.19.0/node-v20.19.0-linux-{arch_suffix}.tar.xz || \\
      curl -fsSL -m 300 -o /tmp/wb_node20.tar.xz https://nodejs.org/dist/v20.19.0/node-v20.19.0-linux-{arch_suffix}.tar.xz
    tar -xJf /tmp/wb_node20.tar.xz -C {_q(node_dir)} --strip-components=1
    export PATH={_q(node_dir)}/bin:$PATH
  fi
  export npm_config_dist_url=https://registry.npmmirror.com/-/binary/node
  cd {_q(d + '/ui')}
  if [ ! -d node_modules ] || [ "{repair}" = "True" ]; then
    npm install --registry=https://registry.npmmirror.com --no-audit --no-fund || npm install --no-audit --no-fund
  fi
  npm rebuild sqlite3 --build-from-source || true
  npx prisma generate
  npx prisma db push --skip-generate || npx prisma db push
  if [ ! -f .next/BUILD_ID ] || [ "{repair}" = "True" ]; then npm run build; fi
  echo "==== [3/3] AI Toolkit 安装/拉取完成 ===="
else
  echo "已按设置跳过依赖安装（仅拉取代码）"
fi
echo '__HUB_RESULT__{"ok": true, "danlu_id": "aitoolkit"}'
"""
        return body, node_dir

    # akiba (lora-scripts-next)
    kvenv = f"{d}/extensions/kohya/.venv"
    py310 = "/usr/bin/python3.10"
    body = common + """
if [ "{install_deps}" = "True" ]; then
  echo "==== [1/3] GUI 环境与 uv ===="
  if [ ! -x {_q(d + '/venv/bin/python')} ] || [ "{repair}" = "True" ]; then
    python3 -m venv --system-site-packages {_q(d + '/venv')} 2>/dev/null || python3 -m venv {_q(d + '/venv')}
  fi
  GPY={_q(d + '/venv/bin/python')}
  $GPY -m pip install --upgrade pip uv -q -i https://pypi.tuna.tsinghua.edu.cn/simple || $GPY -m pip install --upgrade pip uv -q
  if ! $GPY -m pip install -r {_q(d + '/requirements.txt')} -i https://pypi.tuna.tsinghua.edu.cn/simple; then
    echo "镜像源部分包失败，回退官方 PyPI ..."
    $GPY -m pip install -r {_q(d + '/requirements.txt')}
  fi
  UV={_q(d + '/venv/bin/uv')}

  echo "==== [2/3] Kohya / Anima 独立训练环境（首次安装约需数分钟下载 CUDA 包） ===="
  KPY={_q(kvenv + '/bin/python')}
  if [ -x {py310} ]; then PYBASE={py310}; else PYBASE=$(command -v python3.10 || command -v python3); fi
  echo "使用解释器 $PYBASE 创建训练环境"
  if [ ! -x "$KPY" ] || [ "{repair}" = "True" ]; then
    mkdir -p {_q(d + '/extensions/kohya')}
    $UV venv --python "$PYBASE" {_q(kvenv)} --clear
    $UV pip install --python "$KPY" --index-url https://download.pytorch.org/whl/cu128 torch==2.7.0+cu128 torchvision==0.22.0+cu128 || \\
      $UV pip install --python "$KPY" --index-url https://download.pytorch.org/whl/cu121 torch torchvision
    $GPY -c "from mikazuki.engines.kohya.environment import TRAINING_DEPS; open('/tmp/wb_kohya_deps.txt','w').write('\\n'.join(TRAINING_DEPS))" && \\
      $UV pip install --python "$KPY" --index-url https://pypi.tuna.tsinghua.edu.cn/simple -r /tmp/wb_kohya_deps.txt
  fi
  cd {_q(d)}
  $GPY - <<'PYEOF'
import sys
sys.path.insert(0, {json.dumps(d)})
from pathlib import Path
from mikazuki.engines.kohya.settings import Runtime
from mikazuki.engines.kohya.environment import audit_environment
from mikazuki.engines.kohya.extension_state import write_state, fingerprint_facts
rt = Runtime(Path({json.dumps(d)}))
a = audit_environment(rt)
print("Kohya 环境审计:", a.get("ok"), a.get("errors", [])[:2])
if a.get("ok"):
    write_state(rt, "ready", {{"audit": a, **fingerprint_facts(rt)}})
    print("秋叶训练引擎状态已标记为 ready")
PYEOF
  echo "==== [3/3] 秋叶训练器拉取/安装完成 ===="
else
  echo "已按设置跳过依赖安装（仅拉取代码）"
fi
echo '__HUB_RESULT__{"ok": true, "danlu_id": "akiba"}'
"""
    return body, ""


def create_desktop_icons(s) -> dict:
    """按当前注册的所有丹炉与解析出的快捷方式，生成远端桌面图标（自动适配桌面环境/家目录/文件管理器）。"""
    p = _profile(s)
    if not p.get("has_desktop") or not p.get("desktop_dir"):
        return {"ok": False, "no_desktop": True, "count": 0,
                "message": "未检测到远端图形桌面环境（如无 XFCE/VNC 纯终端服务器），已生成网页图标卡片，跳过 .desktop 写入"}
    desk_dir = p["desktop_dir"]
    app_dir = f"{p['desktop_home']}/.local/share/applications"
    droot = p["danlu_root"]
    icon_dir = f"{droot}/icons"
    items = [d for d in load_registry(s) if d.get("dir")]
    pngs = tr._desktop_icon_pngs_b64()

    lines = ["#!/bin/bash",
             f"mkdir -p {_q(desk_dir)} {_q(app_dir)} {_q(icon_dir)} {_q(droot + '/bin')} {_q(droot + '/run')}"]
    for k, b64 in pngs.items():
        lines.append(f"echo {b64} | base64 -d > {_q(icon_dir + '/' + k + '.png')}")

    # 通用终端运行器：打开 URL 或目录或执行命令
    opener = """#!/bin/bash
MODE=$1; shift
TARGET=$1; shift
if [ "$MODE" = "url" ]; then
  xdg-open "$TARGET" >/dev/null 2>&1 &
elif [ "$MODE" = "dir" ]; then
  if command -v xdg-open >/dev/null 2>&1; then xdg-open "$TARGET" >/dev/null 2>&1 &
  else ls -la "$TARGET"; fi
elif [ "$MODE" = "cmd" ]; then
  bash -lc "$TARGET"
fi
"""
    lines.append(f"cat > {_q(droot + '/bin/open_target.sh')} <<'WB_OP_EOF'\n{opener}\nWB_OP_EOF")
    lines.append(f"chmod +x {_q(droot + '/bin/open_target.sh')}")

    term = p.get("terminal_cmd") or ""
    file_mgr = p.get("file_mgr") or "xdg-open"

    def run_in_term(title: str, bash_cmd: str) -> str:
        inner = f"{bash_cmd}; echo ''; read -p '按回车关闭窗口...'"
        if term == "xfce4-terminal":
            return f"xfce4-terminal -T {_q(title)} -x bash -lc {_q(inner)}"
        if term in ("gnome-terminal", "konsole", "mate-terminal"):
            return f"{term} -- bash -lc {_q(inner)}"
        if term:
            return f"{term} -e {_q('bash -lc ' + shlex.quote(inner))}"
        return f"bash -lc {_q(bash_cmd + ' > /dev/null 2>&1 &')}"

    # 确保每个丹炉有启动包装脚本（远端桌面双击可直接启动并打开）
    entries_count = 0
    desktop_files = []
    for ent in items:
        did = ent["id"]
        start_sh = f"{droot}/bin/start_{did}.sh"
        _write_remote_text(s, start_sh, start_script_for(ent, p), mode="755")
        port = int(ent.get("port") or 7860)
        launch_sh = (
            "#!/bin/bash\n"
            f"if ! curl -s -o /dev/null -m 2 http://127.0.0.1:{port}/; then\n"
            f"  setsid nohup bash {_q(start_sh)} >> {_q(p['log_dir'] + '/' + did + '_ui.log')} 2>&1 < /dev/null &\n"
            f"  for i in $(seq 1 30); do curl -s -o /dev/null -m 2 http://127.0.0.1:{port}/ && break; sleep 1; done\n"
            "fi\n"
            f"xdg-open http://127.0.0.1:{port}/ >/dev/null 2>&1 &\n"
        )
        _write_remote_text(s, f"{droot}/bin/launch_ui_{did}.sh", launch_sh, mode="755")
        icon_key = ent.get("icon_key") if ent.get("icon_key") in pngs else ("aitk" if ent.get("kind") == "aitoolkit" else ("akiba" if ent.get("kind") == "akiba" else "import"))
        desktop_files.append((f"丹炉-{ent['name'][:20]}.desktop", ent["name"], "启动并打开 WebUI",
                              icon_key, f"bash {_q(droot + '/bin/launch_ui_' + did + '.sh')}"))

        # 每个丹炉生成对应的快捷方式 .desktop（上传训练集目录、输出目录、模型目录、日志）
        label_prefix = re.sub(r"\s*\(.*?\)\s*", "", ent["name"]).strip()[:8]
        desktop_files.append((f"{label_prefix}-训练集目录.desktop", f"{label_prefix}-训练集", "打开训练集共享目录", "upload",
                              f"bash {_q(droot + '/bin/open_target.sh')} dir {_q(p['datasets_dir'])}"))
        desktop_files.append((f"{label_prefix}-训练输出.desktop", f"{label_prefix}-训练输出", "打开训练输出目录", "output",
                              f"bash {_q(droot + '/bin/open_target.sh')} dir {_q(ent.get('outputs_dir') or p['outputs_dir'])}"))
        desktop_files.append((f"{label_prefix}-底模目录.desktop", f"{label_prefix}-底模目录", "打开底模存放目录", "model",
                              f"bash {_q(droot + '/bin/open_target.sh')} dir {_q(ent.get('models_dir') or '')}"))

    desktop_files.append(("训练日志.desktop", "训练日志", "实时查看最新日志", "logs",
                          run_in_term("训练日志", f"tail -n 60 -f {_q(p['log_dir'])}/*.log")))
    desktop_files.append(("终端.desktop", "终端", "打开终端", "terminal", term or "bash"))
    desktop_files.append(("路径配置.toml", "路径配置", "配置文件", "paths", ""))

    for fname, label, comment, icon, exec_cmd in desktop_files:
        if fname.endswith(".toml"):
            continue
        safe_exec = exec_cmd.replace("%", "%%")
        desk = ("[Desktop Entry]\nType=Application\nVersion=1.0\n"
                f"Name={label}\nName[zh_CN]={label}\nComment={comment}\n"
                f"Exec={safe_exec}\nIcon={icon_dir}/{icon}.png\nTerminal=false\nStartupNotify=true\n")
        p1 = f"{desk_dir}/{fname}"
        lines.append(f"cat > {_q(p1)} <<'WB_D_EOF'\n{desk}\nWB_D_EOF\nchmod +x {_q(p1)}")
        lines.append(f"cp -f {_q(p1)} {_q(app_dir + '/' + fname)} 2>/dev/null || true")
        lines.append(f"gio set {_q(p1)} metadata::trusted true 2>/dev/null || true")
        entries_count += 1

    toml_text = tr._paths_to_toml(tr._paths_config(s))
    lines.append(f"cat > {_q(desk_dir + '/路径配置.toml')} <<'WB_T_EOF'\n{toml_text}\nWB_T_EOF")
    duser = p["user"]
    lines.append(f"chown -R {_q(duser)}:{_q(duser)} {_q(desk_dir)} {_q(app_dir)} 2>/dev/null || true")

    # 若 XFCE 正在运行则重启桌面刷新图标与中文显示（注意非 root 家目录兼容）
    ses = "xfce4-session"
    if p.get("desktop_env") == "xfce":
        lines.append(
            f"SESPID=$(pgrep -u {duser} -x {ses} 2>/dev/null | head -1); "
            "if [ -n \"$SESPID\" ] && [ -r /proc/$SESPID/environ ]; then "
            "export DISPLAY=$(tr '\\0' '\\n' < /proc/$SESPID/environ | grep '^DISPLAY=' | cut -d= -f2); "
            "export DBUS_SESSION_BUS_ADDRESS=$(tr '\\0' '\\n' < /proc/$SESPID/environ | grep '^DBUS_SESSION_BUS_ADDRESS=' | cut -d= -f2-); "
            "fi; (pkill -u " + duser + " -x xfdesktop 2>/dev/null; sleep 1; setsid nohup xfdesktop >/dev/null 2>&1 &)"
        )
    lines.append(f"ls {_q(desk_dir)}/*.desktop 2>/dev/null | wc -l")
    code, out, err = _run(s, "\n".join(lines), timeout=40)
    if code != 0:
        return {"ok": False, "count": entries_count, "message": f"桌面图标部分生成失败：{(err or out)[:150]}"}
    cnt_line = out.strip().splitlines()[-1] if out.strip() else ""
    return {"ok": True, "count": int(cnt_line) if cnt_line.isdigit() else entries_count,
            "message": f"已在远端桌面 {desk_dir} 生成图标"}


# ---------------------------------------------------------------------------
# 自定义 Git 拉取与压缩包安全解压脚本
# ---------------------------------------------------------------------------
def _custom_git_script(entry: dict, opts: dict) -> str:
    d = entry["dir"]
    repo = entry.get("clone_url") or entry.get("repo_url") or ""
    branch = (entry.get("branch") or "").strip()
    br_arg = f"--branch {_q(branch)}" if branch else ""
    sub_arg = "--recurse-submodules --shallow-submodules" if entry.get("submodules") else ""
    install_cmd = (entry.get("install_cmd") or "").strip()
    auto_venv = bool(opts.get("auto_venv", True))

    mirror_url = ""
    if repo.startswith("https://github.com/") or repo.startswith("http://github.com/"):
        mirror_url = "https://ghfast.top/" + repo

    lines = [
        f"echo '================ 自定义训练器拉取 ================'",
        f"echo '仓库: {repo}'",
        f"echo '目录: {d}'   分支: {branch or '默认分支'}",
        "export PATH=/usr/local/bin:$PATH",
        f"mkdir -p {_q(d.rsplit('/', 1)[0])}",
        f"if [ -d {_q(d + '/.git')} ]; then",
        f"  echo '目录已存在 git 仓库，尝试更新 ...'",
        f"  cd {_q(d)} && (git pull --ff-only || echo '[提示] git pull 未完成，沿用当前代码')",
        "else",
        f"  if [ -d {_q(d)} ] && [ \"$(ls -A {_q(d)} 2>/dev/null | head -1)\" ]; then",
        f"    echo '[错误] 目标目录已存在且非空：{d}（若目录内已是训练器，请用「登记远端已有目录」）'",
        "    exit 11",
        "  fi",
        f"  rm -rf {_q(d)}",
        f"  git -c http.version=HTTP/1.1 clone --depth 1 {sub_arg} {br_arg} {_q(repo)} {_q(d)} && CLONE_OK=1 || CLONE_OK=0",
    ]
    if mirror_url:
        lines += [
            "  if [ \"$CLONE_OK\" = \"0\" ]; then",
            f"    echo 'GitHub 直连失败，自动切换 ghfast 加速镜像重试 ...'",
            f"    git -c http.version=HTTP/1.1 clone --depth 1 {sub_arg} {br_arg} {_q(mirror_url)} {_q(d)} || exit 12",
            "  fi",
        ]
    else:
        lines += [
            "  if [ \"$CLONE_OK\" != \"1\" ]; then echo '[错误] git clone 失败，请检查仓库地址与网络'; exit 12; fi",
        ]
    lines += [
        "fi",
        f"cd {_q(d)}",
        "git -c url.\"https://ghfast.top/https://github.com/\".insteadOf=\"https://github.com/\" submodule update --init --recursive 2>/dev/null || true",
        f"echo '__HUB_RESULT__'{{\"stage\":\"cloned\"}}",
    ]

    if install_cmd:
        cmd_rendered = (install_cmd.replace("{dir}", d)
                        .replace("{port}", str(entry.get("port") or 7860))
                        .replace("{python}", entry.get("venv_python") or "python3"))
        lines += [
            "echo '==== 执行自定义安装命令 ===='",
            f"bash -c {_q(cmd_rendered)}",
            'rc=$?; if [ $rc -ne 0 ]; then echo "[错误] 安装命令退出码 $rc"; exit $rc; fi',
        ]
    elif auto_venv:
        lines += [
            "if [ -f requirements.txt ]; then",
            "  echo '==== 自动创建虚拟环境并安装 requirements.txt ===='",
            "  if [ ! -x .venv/bin/python ]; then python3 -m venv --system-site-packages .venv 2>/dev/null || python3 -m venv .venv; fi",
            "  VPY=$PWD/.venv/bin/python",
            "  $VPY -m pip install -U pip -q -i https://pypi.tuna.tsinghua.edu.cn/simple || true",
            "  $VPY -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple || $VPY -m pip install -r requirements.txt",
            "else",
            "  echo '[提示] 未发现 requirements.txt 且未填安装命令，跳过依赖安装（如依赖未装请在启动命令中确认）'",
            "fi",
        ]
    lines.append("echo '__HUB_RESULT__{\"ok\": true}'")
    return "\n".join(lines)


_EXTRACT_SCRIPT = r'''
import os, sys, tarfile, zipfile, shutil, json

archive, dest_root = sys.argv[1], sys.argv[2]
os.makedirs(dest_root, exist_ok=True)
dest_abs = os.path.abspath(dest_root)

def safe_target(name):
    name = name.replace("\\", "/")
    parts = []
    for seg in name.split("/"):
        if seg in ("", "."): continue
        if seg == "..": raise ValueError("压缩包含非法路径 ..: " + name)
        parts.append(seg)
    full = os.path.abspath(os.path.join(dest_abs, *parts))
    if not full.startswith(dest_abs + os.sep) and full != dest_abs:
        raise ValueError("压缩包含越界路径: " + name)
    return full

count = 0
if archive.lower().endswith(".zip"):
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            if info.is_dir():
                os.makedirs(safe_target(info.filename), exist_ok=True)
                continue
            t = safe_target(info.filename)
            os.makedirs(os.path.dirname(t), exist_ok=True)
            with z.open(info) as src, open(t, "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            count += 1
else:
    with tarfile.open(archive, "r:*") as tf:
        for m in tf.getmembers():
            # 跳过符号链接与硬链接防止越界写入
            if m.issym() or m.islnk() or m.ischr() or m.isblk() or m.isfifo():
                continue
            t = safe_target(m.name)
            if m.isdir():
                os.makedirs(t, exist_ok=True)
            elif m.isfile():
                os.makedirs(os.path.dirname(t), exist_ok=True)
                src = tf.extractfile(m)
                if src:
                    with open(t, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                count += 1
            try:
                if os.path.isfile(t):
                    os.chmod(t, m.mode & 0o777 or 0o644)
            except Exception:
                pass

# 若解压结果只有单一顶层目录，则把该子目录作为训练器根目录
root = dest_abs
try:
    entries = [e for e in os.listdir(root) if not e.startswith("__MACOSX")]
    if len(entries) == 1 and os.path.isdir(os.path.join(root, entries[0])):
        root = os.path.join(root, entries[0])
except Exception:
    pass

print("__EXTRACT_JSON__" + json.dumps({"ok": True, "root": root, "files": count, "dest": dest_abs}, ensure_ascii=False))
'''


def _custom_id(name_hint: str = "") -> str:
    return "c_" + re.sub(r"[^a-z0-9]+", "", (name_hint or "").lower())[:10] + "_" + secrets.token_hex(3)


def list_danlus_live(s, forward: bool = True) -> list[dict]:
    """一次 SSH 批量获取所有注册丹炉的安装/运行/端口/模型数状态，并附带本地转发 URL。"""
    items = load_registry(s)
    if not items:
        return []
    ports = [int(d.get("port") or 0) for d in items]
    # 远端批量脚本：检查目录非空、HTTP 状态、模型文件数、kohya 引擎状态
    check_py = r'''
import os, sys, json, urllib.request
ports = json.loads(sys.argv[1])
dirs = json.loads(sys.argv[2])
models = json.loads(sys.argv[3])
out = {}
codes = {}
for pt in ports:
    if not pt or pt in codes: continue
    try:
        r = urllib.request.urlopen(f"http://127.0.0.1:{pt}/", timeout=2)
        codes[str(pt)] = r.status
    except Exception as e:
        code = getattr(e, "code", 0) or 0
        codes[str(pt)] = code
for d in dirs:
    d = d.rstrip("/")
    non_empty = False
    try:
        non_empty = os.path.isdir(d) and len(os.listdir(d)) > 0
    except Exception:
        non_empty = False
    keng = os.path.isfile(os.path.join(d, "extensions/kohya/install_state.json")) and ("ready" in open(os.path.join(d, "extensions/kohya/install_state.json"), errors="ignore").read(300))
    out[d] = {"dir_ok": non_empty, "engine_ready": keng}
mc = {}
for mp in models:
    cnt = 0
    if mp and os.path.isdir(mp):
        for root, dn, fn in os.walk(mp):
            rel = os.path.relpath(root, mp)
            if rel.count(os.sep) >= 2:
                dn[:] = []
            for f in fn:
                if f.lower().endswith(".safetensors") and not f.endswith(".part"):
                    cnt += 1
    mc[mp] = cnt
print("__LIVE_JSON__" + json.dumps({"codes": codes, "dirs": out, "models": mc}, ensure_ascii=False))
'''
    dirs = [d["dir"] for d in items]
    # 实际模型目录可能因 AIToolkit MODELS_PATH 不同而不同，先用注册值（接口 /models 再精确）
    mdirs = [d.get("models_dir") or f"{d['dir']}/models" for d in items]
    _, out, _ = _run(s, f"python3 -c {_q(check_py)} {_q(json.dumps(ports))} {_q(json.dumps(dirs))} {_q(json.dumps(mdirs))}", timeout=30)
    live = {"codes": {}, "dirs": {}, "models": {}}
    if "__LIVE_JSON__" in out:
        try:
            live = json.loads(out[out.rfind("__LIVE_JSON__") + len("__LIVE_JSON__"):].strip().splitlines()[0])
        except Exception:
            pass

    res = []
    for d in items:
        item = dict(d)
        port = int(d.get("port") or 0)
        http_code = live["codes"].get(str(port), 0)
        running = http_code in (200, 301, 302, 307, 308)
        info = live["dirs"].get(d["dir"], {})
        installed = bool(info.get("dir_ok", False))
        item["installed"] = installed
        item["running"] = running
        item["http_code"] = http_code
        item["engine_ready"] = info.get("engine_ready", False)
        item["model_files"] = live["models"].get(d.get("models_dir"), 0)
        item["local_url"] = ""
        if running and forward:
            try:
                item["local_url"] = tr.ensure_forward(s, port, int(d.get("local_port") or 19200))
            except Exception:
                item["local_url"] = ""
        # 训练预设是否可用（对应内置预设）
        presets = []
        if installed:
            if d.get("kind") == "aitoolkit":
                presets = ["moss", "krea2"]
            elif d.get("kind") == "akiba":
                presets = ["anima"]
        item["presets"] = presets
        item["recommended_models"] = d.get("recommended_models") or (["moss", "krea2"] if d.get("kind") == "aitoolkit" else (["anima"] if d.get("kind") == "akiba" else []))
        # 确保有快捷方式（未拉取但已注册的丹炉也有基础图标）
        if not item.get("shortcuts"):
            p = _profile(s)
            item["shortcuts"] = build_shortcuts(item, p)
        res.append(item)
    return res


def _pick_free_port(s, exclude: set[int], preferred: int = 7860) -> int:
    code, out, _ = _run(s, "python3 -c " + _q(
        "import socket\n"
        f"excl = {set(exclude)!r}\n"
        f"start = {int(preferred)}\n"
        "for p in [start] + list(range(start, start + 200)):\n"
        "    if p in excl: continue\n"
        "    s = socket.socket()\n"
        "    try:\n"
        "        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "        s.bind(('127.0.0.1', p)); s.close(); print(p); break\n"
        "    except Exception:\n"
        "        s.close()\n"
    ), timeout=15)
    if out.strip().isdigit():
        return int(out.strip().splitlines()[-1])
    return preferred


# ---------------------------------------------------------------------------
# 请求模型与路由注册
# ---------------------------------------------------------------------------
class BuiltinPullReq(BaseModel):
    target: str = "aitoolkit"          # aitoolkit | akiba | all
    install_deps: bool = True
    start_ui: bool = True
    repair: bool = False
    dir: str = ""                     # 可选自定义目标目录（留空用 profile 自动默认）


class CustomGitReq(BaseModel):
    name: str = ""
    repo_url: str
    branch: str = ""
    dir: str = ""
    port: int = 0
    install_cmd: str = ""
    start_cmd: str = ""
    submodules: bool = False
    auto_venv: bool = True
    start_after: bool = False
    create_icons: bool = True


class RegisterDirReq(BaseModel):
    dir: str
    name: str = ""
    port: int = 0
    start_cmd: str = ""
    install_cmd: str = ""


class DanluIdReq(BaseModel):
    danlu: str


class _RemoveReq(BaseModel):
    danlu_id: str
    remove_files: bool = False


class ModelPullReq(BaseModel):
    catalog_id: str = ""              # anima | moss | krea2 或空（自定义 URL）
    danlu_id: str = ""                # 目标丹炉 id（留空自动用推荐丹炉）
    mode: str = "auto"                # auto | cn | global
    hf_token: str = ""
    custom_urls: str = ""             # 自定义下载链接，一行一个
    custom_subdir: str = "user_models"


class RunCmdReq(BaseModel):
    danlu_id: str = ""
    command: str
    name: str = "自定义命令"


def register(app: FastAPI, server_module, trainer_module):
    global srv, tr
    srv = server_module
    tr = trainer_module

    @app.get("/api/hub/{sid}/profile")
    def hub_profile(sid: str, force: int = 0):
        s = srv.get_session(sid)
        p = _profile(s, force=bool(force))
        safe = {k: v for k, v in p.items()}
        return {"profile": safe}

    # ---------------- 丹炉列表与内置拉取 ----------------
    @app.get("/api/hub/{sid}/danlus")
    def hub_list_danlus(sid: str, log: int = 0):
        s = srv.get_session(sid)
        items = list_danlus_live(s)
        p = _profile(s)
        if log:
            srv.add_log("训练", "刷新训练器列表", f"共 {len(items)} 个训练器卡片，已安装 {sum(1 for x in items if x['installed'])} 个",
                        sid=sid, host=s.host)
        return {"danlus": items, "profile": {
            "os_name": p.get("os_name"), "home": p.get("home"), "user": p.get("user"),
            "has_desktop": p.get("has_desktop"), "desktop_dir": p.get("desktop_dir"),
            "desktop_env": p.get("desktop_env"), "datasets_dir": p.get("datasets_dir"),
            "outputs_dir": p.get("outputs_dir"), "data_root": p.get("data_root"),
            "python_ver": p.get("python_ver"), "node": p.get("node"), "gpu_count_hint": p.get("arch"),
        }}

    @app.post("/api/hub/{sid}/danlus/pull-builtin")
    def hub_pull_builtin(sid: str, req: BuiltinPullReq):
        s = srv.get_session(sid)
        return start_builtin_pull(s, target=req.target, install_deps=req.install_deps, start_ui=req.start_ui,
                                  repair=req.repair, dir_override=req.dir)

    @app.post("/api/hub/{sid}/danlus/custom-git")
    def hub_custom_git(sid: str, req: CustomGitReq):
        s = srv.get_session(sid)
        repo = req.repo_url.strip()
        if not repo or not re.match(r"^(https?://|git@|ssh://)", repo):
            raise HTTPException(400, "请填写合法的 Git 仓库地址（如 https://github.com/xxx/yyy）")
        p = _profile(s)
        repo_slug = re.sub(r"\.git$", "", repo.rstrip("/").split("/")[-1]) or "trainer"
        repo_slug_safe = re.sub(r"[^0-9A-Za-z_.-]+", "_", repo_slug)[:48] or "trainer"
        d = (req.dir.strip() or f"{p['home']}/{repo_slug_safe}").rstrip("/")
        if not d.startswith("/"):
            raise HTTPException(400, "目标目录请填写远端绝对路径（以 / 开头）")

        items = load_registry(s)
        existing = next((x for x in items if x["dir"].rstrip("/") == d), None)
        used_ports = {int(x.get("port") or 0) for x in items}
        port = int(req.port or 0)
        if not port:
            port = _pick_free_port(s, used_ports, 7860)

        if existing:
            ent = existing
            ent["repo_url"] = repo
            ent["clone_url"] = repo
            ent["branch"] = req.branch.strip()
            ent["install_cmd"] = req.install_cmd
            ent["start_cmd"] = req.start_cmd
            ent["submodules"] = req.submodules
        else:
            ent = {
                "id": _custom_id(repo_slug_safe), "name": req.name.strip() or repo_slug_safe,
                "kind": "generic", "repo_url": repo, "clone_url": repo, "branch": req.branch.strip(),
                "submodules": bool(req.submodules), "dir": d, "port": port,
                "local_port": _alloc_local_port(items), "models_dir": f"{d}/models",
                "outputs_dir": f"{d}/output", "own_datasets_dir": "", "venv_python": "",
                "start_cmd": req.start_cmd, "install_cmd": req.install_cmd,
                "source": "custom_git", "color": "#6366f1", "emoji": "▣", "icon_key": "custom",
                "presets": [], "recommended_models": [], "desc": f"自定义仓库 · {repo}",
                "ui_type": "web", "analysis": None, "shortcuts": [], "port_fixed": bool(req.port),
            }
            items.append(ent)
        save_registry(s, items)

        # 若目录已存在内容，立即先解析一次，让用户马上看到生成的图标
        analysis = _analyze_remote(s, ent["dir"])
        if analysis.get("exists"):
            _apply_analysis_to_entry(ent, analysis, p)
            save_registry(s, items)

        script = _custom_git_script(ent, {"auto_venv": req.auto_venv})
        launched = _launch_task(s, "custom_git", f"拉取自定义训练器 {ent['name']}", script,
                                {"danlu_id": ent["id"], "start_ui": req.start_after})
        # 拉完自动创建远端桌面图标由 post_task_finish 负责
        srv.add_log("训练", "添加自定义 Git 训练器", f"{ent['name']} → {ent['dir']}", sid=sid, host=s.host)
        fresh = list_danlus_live(s)
        cur = next((x for x in fresh if x["id"] == ent["id"]), ent)
        return {"ok": True, **launched, "danlu": cur,
                "message": f"已开始拉取「{ent['name']}」，正在后台执行；解析与图标生成会自动更新"}

    @app.post("/api/hub/{sid}/danlus/register-dir")
    def hub_register_dir(sid: str, req: RegisterDirReq):
        s = srv.get_session(sid)
        d = req.dir.strip().rstrip("/")
        if not d.startswith("/"):
            raise HTTPException(400, "请填写以 / 开头的远端绝对路径")
        code, out, _ = _run(s, f"[ -d {_q(d)} ] && echo YES", timeout=10)
        if code != 0 or "YES" not in out:
            raise HTTPException(404, f"远端目录不存在：{d}")

        p = _profile(s)
        items = load_registry(s)
        existing = next((x for x in items if x["dir"].rstrip("/") == d), None)
        if existing:
            ent = existing
            if req.name.strip():
                ent["name"] = req.name.strip()
            if req.start_cmd:
                ent["start_cmd"] = req.start_cmd
        else:
            used_ports = {int(x.get("port") or 0) for x in items}
            port = int(req.port or 0)
            if not port:
                port = _pick_free_port(s, used_ports, 7860)
            ent = {
                "id": _custom_id("dir"), "name": req.name.strip() or d.rsplit("/", 1)[-1],
                "kind": "generic", "repo_url": "", "clone_url": "", "branch": "", "submodules": False,
                "dir": d, "port": port, "local_port": _alloc_local_port(items),
                "models_dir": f"{d}/models", "outputs_dir": f"{d}/output", "own_datasets_dir": "",
                "venv_python": "", "start_cmd": req.start_cmd, "install_cmd": req.install_cmd,
                "source": "register_dir", "color": "#0ea5e9", "emoji": "▣", "icon_key": "custom",
                "presets": [], "recommended_models": [], "desc": f"已登记远端目录 · {d}",
                "ui_type": "web", "analysis": None, "shortcuts": [], "port_fixed": bool(req.port),
            }
            items.append(ent)

        analysis = _analyze_remote(s, ent["dir"])
        if not analysis.get("exists"):
            raise HTTPException(400, analysis.get("error") or "无法读取目录内容")
        _apply_analysis_to_entry(ent, analysis, p)
        save_registry(s, items)
        sync_datasets_to_danlus(s, p["datasets_dir"], force=True)
        desk = create_desktop_icons(s)
        srv.add_log("训练", "登记训练器并生成界面", f"{ent['name']} ({ent['dir']}) 能力={analysis.get('capabilities')}",
                    sid=sid, host=s.host)
        fresh = list_danlus_live(s)
        cur = next((x for x in fresh if x["id"] == ent["id"]), ent)
        return {"ok": True, "danlu": cur, "desktop": desk,
                "message": f"已解析「{ent['name']}」并生成 {len(cur.get('shortcuts') or [])} 个可视化操作图标"}

    @app.post("/api/hub/{sid}/danlus/upload")
    def hub_upload_trainer(
        sid: str,
        name: str = Form(""),
        start_cmd: str = Form(""),
        install_cmd: str = Form(""),
        port: int = Form(0),
        auto_install: int = Form(0),
        auto_start: int = Form(1),
        create_icons: int = Form(1),
        file: UploadFile = File(...),
    ):
        """上传本地训练器压缩包（zip / tar.gz / tgz），流式 SFTP 写入远端后安全解压、解析并生成界面图标。"""
        s = srv.get_session(sid)
        fname = Path(file.filename or "trainer.zip").name
        fl = fname.lower()
        if not (fl.endswith(".zip") or fl.endswith(".tar.gz") or fl.endswith(".tgz") or fl.endswith(".tar")):
            raise HTTPException(400, "仅支持 .zip / .tar.gz / .tgz / .tar 格式的训练器压缩包")

        p = _profile(s)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        safe_fn = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", fname)
        archive_remote = f"{p['danlu_root']}/uploads/{stamp}_{safe_fn}"
        slug = re.sub(r"\.(zip|tar\.gz|tgz|tar)$", "", fl)
        slug_safe = re.sub(r"[^0-9a-z_-]+", "_", slug)[:30] or "trainer"
        extract_dest = f"{p['danlu_root']}/trainers/{slug_safe}_{stamp[-6:]}"

        # 1. SFTP 流式上传（流水线写入）
        sftp = s.open_sftp()
        srv.sftp_makedirs(sftp, p['danlu_root'] + '/uploads')
        srv.sftp_makedirs(sftp, extract_dest)
        uploaded_bytes = 0
        tmp_remote = archive_remote + ".part"
        try:
            with sftp.open(tmp_remote, "wb") as rf:
                rf.set_pipelined(True)
                while True:
                    chunk = file.file.read(256 * 1024)
                    if not chunk:
                        break
                    rf.write(chunk)
                    uploaded_bytes += len(chunk)
            try:
                sftp.posix_rename(tmp_remote, archive_remote)
            except Exception:
                sftp.rename(tmp_remote, archive_remote)
        except Exception as e:
            try:
                sftp.remove(tmp_remote)
            except Exception:
                pass
            raise HTTPException(502, f"压缩包上传中断：{e}")
        finally:
            sftp.close()
            file.file.close()

        # 2. 远端安全解压
        code, out, err = _run(s, f"python3 -c {_q(_EXTRACT_SCRIPT)} {_q(archive_remote)} {_q(extract_dest)}", timeout=120)
        info = {}
        if "__EXTRACT_JSON__" in out:
            try:
                info = json.loads(out[out.rfind("__EXTRACT_JSON__") + len("__EXTRACT_JSON__"):].strip().splitlines()[0])
            except Exception:
                pass
        if not info.get("ok"):
            raise HTTPException(400, f"压缩包解压失败：{(err or out)[:240]}")
        root_dir = info["root"]

        # 3. 解析并注册
        items = load_registry(s)
        used_ports = {int(x.get("port") or 0) for x in items}
        rport = int(port or 0) or _pick_free_port(s, used_ports, 7860)
        ent = {
            "id": _custom_id(slug_safe), "name": name.strip() or slug,
            "kind": "generic", "repo_url": "", "clone_url": "", "branch": "", "submodules": False,
            "dir": root_dir, "port": rport, "local_port": _alloc_local_port(items),
            "models_dir": f"{root_dir}/models", "outputs_dir": f"{root_dir}/output", "own_datasets_dir": "",
            "venv_python": "", "start_cmd": start_cmd, "install_cmd": install_cmd,
            "source": "custom_upload", "color": "#ec4899", "emoji": "▣", "icon_key": "custom",
            "presets": [], "recommended_models": [], "desc": f"本地上传的压缩包 · {fname} ({srv._human_bytes(uploaded_bytes)})",
            "ui_type": "web", "analysis": None, "shortcuts": [], "port_fixed": bool(port),
        }
        items.append(ent)
        analysis = _analyze_remote(s, root_dir)
        _apply_analysis_to_entry(ent, analysis, p)
        save_registry(s, items)
        sync_datasets_to_danlus(s, p["datasets_dir"], force=True)
        desk = create_desktop_icons(s) if create_icons else {"ok": False}

        # 4. 如用户要求安装依赖或自动启动，后台继续执行
        task_info = {}
        if auto_install or auto_start:
            install_lines = [f"cd {_q(root_dir)}", "export PATH=/usr/local/bin:$PATH"]
            if auto_install:
                if install_cmd.strip():
                    install_lines.append(f"bash -c {_q(install_cmd)}")
                else:
                    install_lines += [
                        "if [ -f requirements.txt ]; then",
                        "  python3 -m venv --system-site-packages .venv 2>/dev/null || python3 -m venv .venv",
                        "  .venv/bin/python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple || .venv/bin/python -m pip install -r requirements.txt",
                        "fi",
                    ]
            task_info = _launch_task(s, "install_custom", f"初始化上传训练器 {ent['name']}",
                                     "\n".join(install_lines) + "\nexit 0\n",
                                     {"danlu_id": ent["id"], "danlu_ids": [ent["id"]],
                                      "start_ui": bool(auto_start)})

        fresh = list_danlus_live(s)
        cur = next((x for x in fresh if x["id"] == ent["id"]), ent)
        srv.add_log("训练", "上传自定义训练器", f"{ent['name']} → {root_dir}，解析出 {len(cur.get('shortcuts') or [])} 个图标",
                    sid=sid, host=s.host)
        return {"ok": True, "danlu": cur, "desktop": desk, **task_info,
                "message": f"已上传并解析「{ent['name']}」：自动识别 {analysis.get('capabilities') or ['基础目录']}，生成 {len(cur.get('shortcuts') or [])} 个操作图标"}

    # ---------------- 单丹炉操作 ----------------
    @app.post("/api/hub/{sid}/danlus/start")
    def hub_danlu_start(sid: str, req: DanluIdReq):
        s = srv.get_session(sid)
        res = start_danlu_ui(s, req.danlu, wait_s=22)
        return res

    @app.post("/api/hub/{sid}/danlus/stop")
    def hub_danlu_stop(sid: str, req: DanluIdReq):
        s = srv.get_session(sid)
        return stop_danlu_ui(s, req.danlu)

    @app.post("/api/hub/{sid}/danlus/analyze")
    def hub_danlu_analyze(sid: str, req: DanluIdReq):
        s = srv.get_session(sid)
        ent = analyze_and_save(s, req.danlu)
        fresh = list_danlus_live(s)
        cur = next((x for x in fresh if x["id"] == ent["id"]), ent)
        return {"ok": True, "danlu": cur, "message": f"重新解析完成，当前生成 {len(cur.get('shortcuts') or [])} 个图标"}

    @app.post("/api/hub/{sid}/danlus/remove")
    def hub_danlu_remove(sid: str, req: _RemoveReq):
        s = srv.get_session(sid)
        items = load_registry(s)
        ent = next((x for x in items if x["id"] == req.danlu_id), None)
        if not ent:
            raise HTTPException(404, "训练器不存在")
        stop_danlu_ui(s, req.danlu_id)
        new_items = [x for x in items if x["id"] != req.danlu_id]
        save_registry(s, new_items)
        removed_files = False
        # 只有工作台自己管理的 trainers 目录下的自定义上传目录才允许物理删除，防止误删用户仓库
        p = _profile(s)
        safe_prefix = f"{p['danlu_root']}/trainers/"
        if req.remove_files and ent["dir"].startswith(safe_prefix):
            _run(s, f"rm -rf {_q(ent['dir'])}", timeout=30)
            removed_files = True
        create_desktop_icons(s)
        return {"ok": True, "removed_files": removed_files, "message": f"已从列表移除「{ent['name']}」" + ("并删除工作台托管的文件" if removed_files else "（远端文件已保留）")}

    @app.post("/api/hub/{sid}/desktop-icons")
    def hub_desktop_icons(sid: str):
        s = srv.get_session(sid)
        return create_desktop_icons(s)

    # ---------------- 通用命令执行（用于解析出的工具脚本/训练脚本图标） ----------------
    @app.post("/api/hub/{sid}/run-cmd")
    def hub_run_cmd(sid: str, req: RunCmdReq):
        s = srv.get_session(sid)
        cmd = (req.command or "").strip()
        if not cmd:
            raise HTTPException(400, "执行命令不能为空")
        cwd = _profile(s)["home"]
        pybin = "python3"
        if req.danlu_id:
            ent = get_danlu(s, req.danlu_id)
            cwd = ent["dir"]
            if ent.get("venv_python"):
                pybin = ent["venv_python"]
        body = (
            f"cd {_q(cwd)}\n"
            f"export PATH={_q(cwd + '/.venv/bin')}:{_q(cwd + '/venv/bin')}:/usr/local/bin:$PATH\n"
            f"export HF_HOME={_q(_profile(s)['hf_cache'])} HF_ENDPOINT=https://hf-mirror.com\n"
            + cmd.replace("{python}", _q(pybin)) + "\n"
        )
        task_info = _launch_task(s, "custom_run", req.name[:80] or "自定义命令", body, {"danlu_id": req.danlu_id})
        srv.add_log("训练", "执行训练器工具命令", f"{req.name}: {cmd[:120]}", sid=sid, host=s.host)
        return {"ok": True, **task_info}

    # ---------------- 后台任务进度与日志 ----------------
    @app.get("/api/hub/{sid}/tasks")
    def hub_tasks(sid: str):
        with _TASKS_LOCK:
            arr = [dict(t) for t in _TASKS.values() if t["sid"] == sid]
        arr.sort(key=lambda x: x["created_at"], reverse=True)
        return {"items": arr[:20]}

    @app.get("/api/hub/{sid}/tasks/{task_id}")
    def hub_task_detail(sid: str, task_id: str, offset_log: int = 0):
        s = srv.get_session(sid)
        with _TASKS_LOCK:
            task = _TASKS.get(task_id)
            if not task or task["sid"] != sid:
                raise HTTPException(404, "任务不存在")
            snapshot = dict(task)
        code, body = _task_exit_and_tail(s, task)
        clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", body)
        prog = _parse_progress_lines(clean)
        clean = "\n".join(ln for ln in clean.splitlines() if not ln.startswith(("__HUB_PROGRESS__", "__MODEL_PULL_RESULT__", "__HUB_RESULT__")) and not re.match(r"^__WB_TASK_EXIT=", ln))

        if snapshot["status"] == "running" and code is not None:
            if code == 0:
                status = "done"
            else:
                status = "failed"
            with _TASKS_LOCK:
                task["status"] = status
            # 获取完整日志尾部用于提取 result marker
            _, full_tail, _ = _run(s, f"tail -c 120000 {_q(task['log_path'])} 2>/dev/null || true", timeout=15)
            full_clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", full_tail)
            if not task.get("handled"):
                _post_task_finish(s, task, full_clean, code)
            snapshot["status"] = status

        # 若失败且没有结构化 result，补充失败原因摘要
        result = task.get("result")
        if task["status"] == "failed" and not result:
            tail_lines = [ln for ln in clean.splitlines() if ln.strip()][-8:]
            result = {"ok": False, "summary": " / ".join(tail_lines)[-500:]}
        # 拉取内置/自定义任务日志尾部进度条归一化（给前端简单展示阶段）
        stage_pct = prog.get("overall_percent") if task["kind"] == "model_pull" else None
        return {
            "task_id": task_id, "kind": task["kind"], "title": task["title"],
            "status": task["status"], "running": task["status"] == "running",
            "log_path": task["log_path"], "text": clean[-18000:], "progress": prog,
            "overall_percent": stage_pct, "result": result, "meta_info": {
                k: v for k, v in (task.get("meta") or {}).items() if k not in ("start_results",)
            },
            "start_results": (task.get("meta") or {}).get("start_results") or {},
            "post_error": (task.get("meta") or {}).get("post_error") or "",
        }

    # ---------------- 底模拉取（内置目录 + 自定义 URL + 自动镜像切换） ----------------
    @app.get("/api/hub/{sid}/model-catalog")
    def hub_model_catalog(sid: str, danlu_id: str = ""):
        s = srv.get_session(sid)
        items = list_danlus_live(s, forward=False)
        target = None
        if danlu_id:
            target = next((x for x in items if x["id"] == danlu_id), None)
        root_dir = _actual_models_dir(s, target) if target else ""
        cat_out = []
        for c in MODEL_CATALOG:
            ent = dict(c)
            ent["files_count"] = len(c["files"])
            ent["files"] = c["files"]  # 包含完整多源 URL，便于展示来源
            d_id = target["id"] if target else c["default_danlu"]
            d_entry = next((x for x in items if x["id"] == d_id), None)
            mroot = _actual_models_dir(s, d_entry) if d_entry else (root_dir or f"{c['default_danlu']}/models")
            ent["resolved_models_root"] = mroot
            # 检查目标丹炉目录里该模型是否已经存在
            if c["id"] == "anima":
                check_p = f"{mroot}/anima/anima-base-v1.0.safetensors"
            elif c["id"] == "moss":
                check_p = f"{mroot}/moss-base-bf16/moss_image_base_bf16.safetensors"
            else:
                check_p = f"{mroot}/krea2_raw_bf16/krea2_raw_bf16.safetensors"
            ent["main_file_path"] = check_p
            cat_out.append(ent)
        return {"catalog": cat_out, "target_models_root": root_dir}

    @app.post("/api/hub/{sid}/models/pull")
    def hub_model_pull(sid: str, req: ModelPullReq):
        s = srv.get_session(sid)
        p = _profile(s)
        mode = req.mode if req.mode in ("auto", "cn", "global") else "auto"
        catalog_id = req.catalog_id.strip()
        entry = None

        # 确定目标丹炉
        if req.danlu_id.strip():
            try:
                entry = get_danlu(s, req.danlu_id.strip())
            except HTTPException:
                raise HTTPException(400, f"目标丹炉不存在：{req.danlu_id}")
        elif catalog_id:
            c0 = next((c for c in MODEL_CATALOG if c["id"] == catalog_id), None)
            def_dl = c0["default_danlu"] if c0 else "aitoolkit"
            entry = get_danlu(s, def_dl)
        else:
            entry = get_danlu(s, "aitoolkit")

        models_root = _actual_models_dir(s, entry)
        files = []
        if catalog_id:
            c = next((c for c in MODEL_CATALOG if c["id"] == catalog_id), None)
            if not c:
                raise HTTPException(400, f"未知的内置模型编号：{catalog_id}")
            files = c["files"]
            title = f"拉取底模 {c['name']} → {entry['name']}"
        else:
            urls = [u.strip() for u in (req.custom_urls or "").replace("\r", "").split("\n") if u.strip()]
            if not urls:
                raise HTTPException(400, "请选择内置底模，或填写至少一个自定义模型下载 URL")
            sub = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", req.custom_subdir or "user_models").strip("/") or "user_models"
            for u in urls:
                base = u.split("?")[0].rstrip("/").split("/")[-1] or f"model_{len(files)}.safetensors"
                base = re.sub(r"[^0-9A-Za-z._\-]+", "_", base)[:120]
                urls_map = {}
                m_hf = re.search(r"(?:https?://)?(?:huggingface\.co|hf-mirror\.com)/([^/]+/[^/]+)/resolve/([^/]+)/(.+)$", u)
                if m_hf:
                    repo_id, rev, fp = m_hf.group(1), m_hf.group(2), m_hf.group(3)
                    urls_map["hf"] = f"https://huggingface.co/{repo_id}/resolve/{rev}/{fp}"
                    urls_map["hfm"] = f"https://hf-mirror.com/{repo_id}/resolve/{rev}/{fp}"
                    urls_map["ms"] = f"https://www.modelscope.cn/models/{repo_id}/resolve/master/{fp}"
                elif "modelscope.cn" in u:
                    urls_map["ms"] = u
                    m_ms = re.search(r"modelscope\.cn/models/([^/]+/[^/]+)/resolve/[^/]+/(.+)$", u)
                    if m_ms:
                        repo_id, fp = m_ms.group(1), m_ms.group(2)
                        urls_map["hfm"] = f"https://hf-mirror.com/{repo_id}/resolve/main/{fp}"
                        urls_map["hf"] = f"https://huggingface.co/{repo_id}/resolve/main/{fp}"
                else:
                    urls_map["hf"] = u  # 通用直链作为主源，仅此一个
                files.append({"rel": f"{sub}/{base}", "size": 0, "urls": urls_map})
            title = f"自定义链接拉取底模 → {entry['name']}（{len(files)} 个文件）"

        # 写入下载器脚本与配置 JSON
        downloader_path = f"{p['danlu_root']}/bin/model_puller.py"
        _write_remote_text(s, downloader_path, _MODEL_PULL_SCRIPT, mode="644")

        cfg = {"mode": mode, "hf_token": req.hf_token.strip(), "dest_root": models_root, "files": files}
        cfg_path = f"{p['config_dir']}/model_pull_{int(time.time())}_{secrets.token_hex(3)}.json"
        _write_remote_text(s, cfg_path, json.dumps(cfg, ensure_ascii=False), mode="600")

        body = (f"echo '目标丹炉: {entry['name']}   自动同步模型目录: {models_root}'\n"
                f"python3 {_q(downloader_path)} {_q(cfg_path)}\n")
        task_info = _launch_task(s, "model_pull", title, body,
                                 {"catalog_id": catalog_id, "danlu_id": entry["id"], "models_root": models_root,
                                  "cfg_path": cfg_path, "mode": mode})
        srv.add_log("训练", "开始拉取底模", f"{title} · 源模式={mode} · 目录={models_root}", sid=sid, host=s.host)
        return {"ok": True, **task_info, "target_models_root": models_root, "danlu_name": entry["name"],
                "message": f"底模拉取已在远端启动，文件将直接写入 {entry['name']} 的模型目录：{models_root}"}

