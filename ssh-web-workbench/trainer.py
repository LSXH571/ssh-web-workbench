"""训练器后端模块：丹炉管理（AI Toolkit / 秋叶 lora-scripts-next）、数据集、底模、
训练任务、产物输出、丹炉 WebUI 启动器与本地端口转发、远端桌面图标。
通过 register(app, srv) 挂载到 server.py。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import socket
import socketserver
import threading
import time
import datetime as dt
from pathlib import Path
from typing import Optional

import paramiko
import machine_profile as mp
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

# 远端路径常量
DANLU_ROOT = "/root/danlu"
DATA_ROOT = "/root/autodl-tmp/danlu"
DATASETS_DIR = f"{DATA_ROOT}/datasets"
OUTPUTS_DIR = f"{DATA_ROOT}/outputs"
HF_CACHE = f"{DATA_ROOT}/hf_cache"
AITK_DIR = "/root/ai-toolkit"
AITK_MODELS = f"{AITK_DIR}/models"
AKIBA_DIR = "/root/lora-scripts-next"
AKIBA_MODELS = f"{AKIBA_DIR}/sd-models"
ANIMA_MODEL_DIR = f"{AKIBA_MODELS}/anima"
KOHYA_VENV_PY = f"{AKIBA_DIR}/extensions/kohya/.venv/bin/python"
AKIBA_GUI_PY = f"{AKIBA_DIR}/venv/bin/python"
AITK_VENV_PY = f"{AITK_DIR}/.venv/bin/python"
CONFIG_DIR = f"{DANLU_ROOT}/config"
JOBS_FILE = f"{CONFIG_DIR}/jobs.json"
PATHS_FILE = f"{CONFIG_DIR}/paths.json"
PATHS_TOML = f"{CONFIG_DIR}/路径配置.toml"
LOG_DIR = f"{DANLU_ROOT}/logs"

_OUTPUTS_SCAN_PY = r'''
import os, sys, json, re, base64, glob
spec = json.loads(base64.b64decode("B64HERE").decode("utf-8"))
seeds = list(spec.get("seeds") or [])
config_dir = spec.get("config_dir") or ""
aitk_dir = spec.get("aitk_dir") or "/root/ai-toolkit"
jobs_file = spec.get("jobs_file") or ""

def norm(d):
    return os.path.normpath(d).rstrip("/") or "/"

cands = []
for item in seeds:
    d = (item.get("dir") or "").strip()
    label = item.get("label") or "丹炉输出"
    if d.startswith("/"):
        cands.append((norm(d), label))

pat = re.compile(r"^\s*(?:output_dir|training_folder)\s*[:=]\s*[\"']?([^\"'\s#,}]+)", re.M)

def add_cfg_dir(val, base):
    val = val.strip()
    if not val:
        return
    if not val.startswith("/"):
        for b in (base, aitk_dir):
            if b and os.path.isdir(b):
                cands.append((norm(os.path.join(b, val)), "自定义配置目录"))
        return
    cands.append((norm(val), "自定义配置目录"))

def walk_json(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("output_dir", "training_folder") and isinstance(v, str):
                add_cfg_dir(v, aitk_dir)
            else:
                walk_json(v)
    elif isinstance(obj, list):
        for v in obj:
            walk_json(v)

if jobs_file and os.path.isfile(jobs_file):
    try:
        with open(jobs_file, "r", encoding="utf-8") as f:
            walk_json(json.load(f))
    except Exception:
        pass

cfg_globs = []
if config_dir and os.path.isdir(config_dir):
    cfg_globs += glob.glob(os.path.join(config_dir, "user_configs", "*"))[:80]
    cfg_globs += glob.glob(os.path.join(config_dir, "jobs", "*", "config.*"))[:80]
    cfg_globs += glob.glob(os.path.join(config_dir, "*.toml"))[:40]
aitk_cfg = os.path.join(aitk_dir, "config")
if os.path.isdir(aitk_cfg):
    for root, dirs, files in os.walk(aitk_cfg):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "venv", ".venv")]
        if root[len(aitk_cfg):].count(os.sep) >= 3:
            dirs[:] = []
        for fn in files:
            if fn.endswith((".yaml", ".yml", ".toml")):
                cfg_globs.append(os.path.join(root, fn))

for fp in cfg_globs[:200]:
    try:
        if not os.path.isfile(fp) or os.path.getsize(fp) > 2 * 1024 * 1024:
            continue
        with open(fp, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        for m in pat.finditer(txt):
            add_cfg_dir(m.group(1), os.path.dirname(fp))
    except Exception:
        pass

priority = {"AI Toolkit 丹炉": 0, "秋叶训练器": 1}
roots_map = {}
for d, label in cands:
    if not d or d in ("/", "/root", "/root/autodl-tmp", spec.get("datasets_dir") or "\0"):
        continue
    key = os.path.realpath(d) if os.path.exists(d) else d
    if key not in roots_map or priority.get(label, 2) < priority.get(roots_map[key][1], 2):
        roots_map[key] = (d, label)

root_items = list(roots_map.values())[:48]
default_root = spec.get("default_root") or ""
if default_root:
    try:
        os.makedirs(default_root, exist_ok=True)
    except Exception:
        pass

EXCLUDE_DIRS = {"_t_e_cache", "_latent_cache", "samples", "logs", "cache", "latents",
                "models", "sd-models", "venv", ".venv", "node_modules", ".git",
                "checkpoints", "unet", "transformer", "vae", "text_encoder", "keymaps"}
BAD_PREFIX = ("optimizer", "scheduler", "scaler", "rng_state", "training_state")

scanned = []
file_map = {}

for rdir, rlabel in root_items:
    if not os.path.isdir(rdir):
        continue
    scanned.append({"dir": rdir, "label": rlabel})
    base_depth = rdir.rstrip("/").count("/")
    for dirpath, dirs, files in os.walk(rdir):
        rel_depth = dirpath.rstrip("/").count("/") - base_depth
        if rel_depth >= 4:
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith(".")]
        for fn in files:
            low = fn.lower()
            if not low.endswith((".safetensors", ".ckpt", ".pt")):
                continue
            if low.startswith(BAD_PREFIX) or low.endswith((".part", ".tmp", ".crdownload")):
                continue
            fp = os.path.join(dirpath, fn)
            if fp in file_map:
                continue
            try:
                st = os.stat(fp)
            except Exception:
                continue
            file_map[fp] = (fp, st.st_size, int(st.st_mtime), dirpath, rlabel)

all_files = sorted(file_map.values(), key=lambda x: (-x[2], x[0]))[:200]
out = {
    "roots": [x["dir"] for x in scanned],
    "root_details": scanned,
    "items": [{"path": p, "name": os.path.basename(p), "size": sz, "mtime": mt, "dir": d, "source": lab}
              for p, sz, mt, d, lab in all_files],
}
print("__OUTPUTS_JSON__" + json.dumps(out, ensure_ascii=False))
'''

DANLUS = {
    "aitoolkit": {"label": "AIToolkit 丹炉", "dir": AITK_DIR, "port": 8675, "local_port": 18675},
    "akiba": {"label": "秋叶训练器 (lora-scripts-next)", "dir": AKIBA_DIR, "port": 28000, "local_port": 12800},
}

class BatchOutputDownloadReq(BaseModel):
    paths: list[str]


srv = None  # server 模块引用
# 本地 TCP 转发器 {(sid, remote_port): _Forwarder}
_FORWARDERS: dict[tuple[str, int], "_Forwarder"] = {}
_FWD_LOCK = threading.Lock()


# ----------------------------------------------------------------------------
# 本地端口转发（通过 SSH direct-tcpip 把远端 WebUI 暴露到本机回环地址）
# ----------------------------------------------------------------------------
class _ForwardServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _connect_forward_client(s) -> paramiko.SSHClient:
    """为端口转发单独建立一条独立 SSH TCP 连接（与控制命令/终端/SFTP 完全隔离）。"""
    cl = paramiko.SSHClient()
    cl.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kw = dict(hostname=s.host, port=s.port, username=s.username,
              timeout=10, banner_timeout=12, auth_timeout=12,
              look_for_keys=False, allow_agent=False)
    if getattr(s, "pkey", None) is not None:
        if isinstance(s.pkey, str):
            kw["key_filename"] = s.pkey
        else:
            kw["pkey"] = s.pkey
    else:
        kw["password"] = getattr(s, "password", None)
    try:
        cl.connect(**kw)
        if srv is not None:
            srv.tune_transport(cl.get_transport())
        return cl
    except Exception:
        try:
            cl.close()
        except Exception:
            pass
        raise


class _Forwarder:
    """每个 WebUI 端口拥有独立 SSH Transport 与连接，WebUI 大流量/长连接绝不拖垮工作台控制通道。"""

    def __init__(self, s, remote_port: int, local_port: int):
        self.sid = s.sid
        self._client = _connect_forward_client(s)
        self.transport = self._client.get_transport()
        self.remote_port = remote_port
        self.local_port = local_port
        # 每个转发端口最多 24 条并发隧道连接（独立通道，24 已足够浏览器并发连接+SSE 使用）
        self.slots = threading.BoundedSemaphore(24)
        self.server = None
        fwd = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                if not fwd.slots.acquire(blocking=False):
                    try:
                        self.request.close()
                    except Exception:
                        pass
                    return
                chan = None
                try:
                    transport = fwd.transport
                    if transport is None or not transport.is_active():
                        return
                    try:
                        chan = transport.open_channel(
                            "direct-tcpip", ("127.0.0.1", fwd.remote_port),
                            self.request.getsockname(), timeout=8)
                    except Exception:
                        return
                    if chan is None:
                        return
                    self.request.settimeout(20)
                    chan.settimeout(15)
                    import select
                    while True:
                        if transport is None or not transport.is_active() or chan.closed:
                            break
                        try:
                            r, _, _ = select.select([self.request, chan], [], [], 10)
                        except Exception:
                            break
                        if not r:
                            continue  # 10s 空闲心跳检查一次连接活性，不空转也不断连
                        try:
                            if self.request in r:
                                data = self.request.recv(32768)
                                if not data:
                                    break
                                chan.sendall(data)
                        except Exception:
                            break  # 发送超时/出错立即断开，绝不丢字节续传导致 HTTP 流损坏
                        try:
                            if chan in r:
                                data = chan.recv(32768)
                                if not data:
                                    break
                                self.request.sendall(data)
                        except Exception:
                            break
                except Exception:
                    pass
                finally:
                    if chan is not None:
                        try:
                            chan.close()
                        except Exception:
                            pass
                    try:
                        self.request.close()
                    except Exception:
                        pass
                    try:
                        fwd.slots.release()
                    except Exception:
                        pass

        self.server = _ForwardServer(("127.0.0.1", local_port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, name=f"fwd-{local_port}", daemon=True)
        self.thread.start()

    def close(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
        try:
            self._client.close()
        except Exception:
            pass


def ensure_forward(s, remote_port: int, preferred_local: int) -> str:
    # 若底层 SSH 掉线则先触发自动重连（get_session 内完成）
    if srv is not None:
        s = srv.get_session(s.sid)
    key = (s.sid, remote_port)
    with _FWD_LOCK:
        existing = _FORWARDERS.get(key)
        if existing and existing.transport is not None and existing.transport.is_active():
            return f"http://127.0.0.1:{existing.local_port}"
        if existing:
            try:
                existing.close()
            except Exception:
                pass
            _FORWARDERS.pop(key, None)
    # 在 _FWD_LOCK 之外建独立 SSH 连接（最长 10s），避免占住全局转发锁导致其他请求连环等待
    port = preferred_local
    for cand in [preferred_local] + list(range(preferred_local + 1, preferred_local + 30)):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("127.0.0.1", cand))
            probe.close()
            port = cand
            break
        except OSError:
            probe.close()
            continue
    fwd = _Forwarder(s, remote_port, port)
    loser = None
    with _FWD_LOCK:
        existing = _FORWARDERS.get(key)
        if existing and existing.transport is not None and existing.transport.is_active():
            loser = fwd
            port = existing.local_port
        else:
            _FORWARDERS[key] = fwd
            port = fwd.local_port
    if loser is not None:
        loser.close()
        return f"http://127.0.0.1:{port}"
    return f"http://127.0.0.1:{port}"


def _safe_unlink(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def cleanup_session(sid: str):
    with _FWD_LOCK:
        keys = [k for k in _FORWARDERS if k[0] == sid]
        for k in keys:
            try:
                _FORWARDERS.pop(k).close()
            except Exception:
                pass
    mp.invalidate(sid)
    invalidate_caches(sid)
    hub = _hub()
    if hub is not None:
        hub.clear_session_cache(sid)


# ----------------------------------------------------------------------------
# 基础辅助
# ----------------------------------------------------------------------------
def _run(s, cmd: str, timeout: int = 30) -> tuple[int, str, str]:
    return srv.exec_cmd(s, cmd, timeout=timeout)


def _sh(cmd: str) -> str:
    return shlex.quote(cmd)


_IMG_EXTS = ("png", "jpg", "jpeg", "webp", "bmp", "gif", "tif", "tiff")


def _hub():
    """延迟获取 danlu_hub 模块，避免循环导入。"""
    import sys as _sys
    return _sys.modules.get("danlu_hub")


def _prof(s) -> dict:
    return mp.get_profile(s, server_module=srv)


def _internal_paths(s, pc: Optional[dict] = None) -> dict:
    prof = _prof(s)
    cfg = pc if pc is not None else _paths_config(s)
    droot = prof["danlu_root"]
    cdir = prof["config_dir"]
    aitk_dir = cfg.get("aitk_dir") or prof["aitk_dir"]
    akiba_dir = cfg.get("akiba_dir") or prof["akiba_dir"]
    try:
        hub = _hub()
        if hub is not None:
            reg = hub.load_registry(s)
            for e in reg:
                if e.get("id") == "aitoolkit":
                    aitk_dir = e.get("dir") or aitk_dir
                elif e.get("id") == "akiba":
                    akiba_dir = e.get("dir") or akiba_dir
    except Exception:
        pass
    return {
        "danlu_root": droot, "config_dir": cdir, "log_dir": cfg["log_dir"],
        "jobs_file": f"{cdir}/jobs.json", "paths_file": f"{cdir}/paths.json",
        "toml_path": f"{cdir}/路径配置.toml", "bindings_file": f"{cdir}/model_bindings.json",
        "hf_cache": prof["hf_cache"], "aitk_dir": aitk_dir, "akiba_dir": akiba_dir,
        "aitk_models": cfg["aitk_models"], "akiba_models": cfg["akiba_models"],
        "kohya_venv_py": f"{akiba_dir}/extensions/kohya/.venv/bin/python",
        "akiba_gui_py": f"{akiba_dir}/venv/bin/python",
        "aitk_venv_py": f"{aitk_dir}/.venv/bin/python",
    }


def _path_allowed(s, path: str) -> bool:
    prof = _prof(s)
    norm = path.replace("\\", "/").rstrip("/")
    roots = [prof["home"], prof["data_root"], prof["danlu_root"], prof["desktop_dir"], "/tmp"]
    for r in roots:
        if r and r != "/" and (norm == r.rstrip("/") or norm.startswith(r.rstrip("/") + "/")):
            return True
    return False


def _safe_relpath(raw: str) -> str:
    """清洗相对路径：统一分隔符、剔除盘符/../非法字符，保留子目录层级与中文名。"""
    s = (raw or "").replace("\\", "/").replace("\x00", "").strip()
    parts = []
    for seg in s.split("/"):
        seg = re.sub(r"[\x00-\x1f]", "", seg).strip().rstrip(". ")
        if re.match(r"^[A-Za-z]:$", seg):
            continue
        if seg and seg not in (".", ".."):
            parts.append(seg[:160])
    if not parts:
        parts = ["file.bin"]
    return "/".join(parts[-12:])


def _dataset_target(s, dataset: str) -> tuple[str, dict]:
    p = _paths_config(s)
    dataset = (dataset or "").strip()
    if dataset.startswith("/"):
        target = dataset.rstrip("/") or p["datasets_dir"]
    else:
        name = _safe_relpath(dataset).replace("/", "_")
        if not name:
            raise HTTPException(400, "请填写训练集名称")
        target = f"{p['datasets_dir'].rstrip('/')}/{name}"
    return target, p


def _ensure_danlu_dataset_roots(s, root: str, force: bool = False) -> dict:
    hub = _hub()
    if hub is not None:
        return hub.sync_datasets_to_danlus(s, root, force=force)
    return {"root": root, "aitoolkit": {"ok": False}, "akiba": {"ok": False}}


def _read_json_remote(s, path: str, default):
    code, out, _ = _run(s, f"cat {_sh(path)} 2>/dev/null", timeout=15)
    if code != 0 or not out.strip():
        return default
    try:
        return json.loads(out)
    except Exception:
        return default


def _write_text_remote(s, path: str, content: str):
    sftp = s.sftp()
    parent = str(Path(path).parent).replace("\\", "/")
    srv.sftp_makedirs(sftp, parent)
    with sftp.open(path, "w") as f:
        f.write(content)


_PATHS_CACHE: dict[str, tuple[float, dict]] = {}
_PATHS_CACHE_LOCK = threading.Lock()
_PATHS_CACHE_TTL = 10.0


def invalidate_caches(sid: Optional[str] = None) -> None:
    """写入配置或会话结束时清理缓存，保证下次读取最新值。"""
    with _PATHS_CACHE_LOCK:
        if sid is None:
            _PATHS_CACHE.clear()
        else:
            _PATHS_CACHE.pop(sid, None)
    with _JOBS_CACHE_LOCK:
        if sid is None:
            _JOBS_CACHE.clear()
        else:
            _JOBS_CACHE.pop(sid, None)
    with _OVERVIEW_CACHE_LOCK:
        if sid is None:
            _OVERVIEW_CACHE.clear()
        else:
            _OVERVIEW_CACHE.pop(sid, None)


def _paths_config(s, force: bool = False) -> dict:
    now = time.time()
    if not force:
        with _PATHS_CACHE_LOCK:
            hit = _PATHS_CACHE.get(s.sid)
            if hit and now - hit[0] < _PATHS_CACHE_TTL:
                return dict(hit[1])
    prof = _prof(s)
    defaults = {
        "datasets_dir": prof["datasets_dir"],
        "outputs_dir": prof["outputs_dir"],
        "log_dir": prof["log_dir"],
        "aitk_models": prof["aitk_models"],
        "akiba_models": prof["akiba_models"],
        "anima_models": prof["anima_models"],
        "aitk_port": prof["aitk_port"],
        "akiba_port": prof["akiba_port"],
        "aitk_dir": prof["aitk_dir"],
        "akiba_dir": prof["akiba_dir"],
    }
    saved = _read_json_remote(s, f"{prof['config_dir']}/paths.json", {})
    if isinstance(saved, dict):
        defaults.update({k: v for k, v in saved.items() if v not in (None, "")})
    hub = _hub()
    if hub is not None:
        # 若已安装目录位于其它路径（自动发现或自定义拉取位置），模型/安装目录自动对齐
        try:
            for ent in hub.load_registry(s):
                if ent.get("id") == "aitoolkit" and ent.get("dir"):
                    defaults["aitk_dir"] = ent["dir"]
                elif ent.get("id") == "akiba" and ent.get("dir"):
                    defaults["akiba_dir"] = ent["dir"]
        except Exception:
            pass
    with _PATHS_CACHE_LOCK:
        _PATHS_CACHE[s.sid] = (time.time(), dict(defaults))
    return defaults


def _paths_to_toml(cfg: dict) -> str:
    lines = ["# 丹炉路径与端口配置（由 SSH 工作台生成，可编辑后导入）", "[paths]"]
    for k, v in cfg.items():
        if isinstance(v, int):
            lines.append(f"{k} = {v}")
        else:
            lines.append(f'{k} = "{str(v).replace(chr(92), "/").replace(chr(34), "")}"')
    return "\n".join(lines) + "\n"


def _known_models(s, pc: Optional[dict] = None) -> list[dict]:
    pc = pc if pc is not None else _paths_config(s)
    presets = _presets(s, pc=pc)
    am_dir = f"{pc['akiba_models'].rstrip('/')}/anima"
    # 若 model_bindings 指定了自定义路径，优先使用绑定路径
    abm = presets["anima"]["base_model"]
    mm_dir = presets["moss"]["base_model"]
    kbm = presets["krea2"]["base_model"]
    avae, ate = presets["anima"]["vae_path"], presets["anima"]["te_path"]
    mvae, mte = presets["moss"]["vae_path"], presets["moss"]["te_path"]
    kvae, kte = presets["krea2"]["vae_path"], presets["krea2"]["te_path"]

    py = (
        "import os, sys, json\n"
        "paths = json.loads(sys.argv[1])\n"
        "def sz(p):\n"
        "    try: return os.path.getsize(p) if os.path.isfile(p) else 0\n"
        "    except Exception: return 0\n"
        "def dsz(d):\n"
        "    tot = 0\n"
        "    if os.path.isdir(d):\n"
        "        for r, dn, fn in os.walk(d):\n"
        "            for f in fn: tot += sz(os.path.join(r, f))\n"
        "    return tot\n"
        "res = [sz(paths['abm']), sz(paths['ate']), sz(paths['avae']), sz(paths['mm_main']), dsz(paths['mte']), sz(paths['kbm']),\n"
        "       os.path.isdir(paths['mm_dir']), os.path.isdir(paths['kvae']), os.path.isdir(paths['kte'])]\n"
        "print('KMJSON' + json.dumps(res))\n"
    )
    info = {"abm": abm, "ate": ate, "avae": avae, "mm_main": f"{mm_dir}/moss_image_base_bf16.safetensors" if not mm_dir.endswith(".safetensors") else mm_dir,
            "mte": mte, "kbm": kbm, "mm_dir": mm_dir, "kvae": kvae, "kte": kte}
    _, out, _ = _run(s, f"python3 -c {_sh(py)} {_sh(json.dumps(info, ensure_ascii=False))}", timeout=25)
    nums = [0] * 9
    if "KMJSON" in out:
        try:
            nums = json.loads(out[out.rfind("KMJSON") + 6:].strip().splitlines()[0])
        except Exception:
            pass
    return [
        {
            "id": "anima", "name": "anima-base-V1.0", "danlu": "akiba",
            "kind": "anima", "arch": "anima", "role": "秋叶训练器 · Anima LoRA",
            "path": abm, "size": nums[0],
            "extra": f"Qwen3: {nums[1]/2**30:.2f} GB · VAE: {nums[2]/2**20:.0f} MB",
            "exists": nums[0] > 0 and nums[1] > 0 and nums[2] > 0,
        },
        {
            "id": "moss", "name": "moss-base-bf16", "danlu": "aitoolkit",
            "kind": "moss", "arch": "moss_image", "role": "AI Toolkit · MOSS-Image LoRA",
            "path": mm_dir, "size": nums[3],
            "extra": f"含文本编码器 {nums[4]/2**30:.1f} GB + VAE（目录{'存在' if nums[6] else '不存在'}）",
            "exists": nums[3] > 0 and nums[4] > 0 and bool(nums[6]),
        },
        {
            "id": "krea2", "name": "krea2_raw_bf16", "danlu": "aitoolkit",
            "kind": "krea2", "arch": "krea2", "role": "AI Toolkit · Krea2 LoRA",
            "path": kbm, "size": nums[5],
            "extra": "含 Qwen3-VL 文本编码器 + Qwen-Image VAE（本地路径，不访问 HF 受限仓库）",
            "exists": nums[5] > 0 and bool(nums[7]) and bool(nums[8]),
        },
    ]


def _presets(s=None, pc: Optional[dict] = None) -> dict:
    if s is not None:
        pc = pc if pc is not None else _paths_config(s)
        prof = _prof(s)
        ds_root, out_root = pc["datasets_dir"], pc["outputs_dir"]
        aitk_models, akiba_models = pc["aitk_models"], pc["akiba_models"]
        anima_dir = f"{akiba_models.rstrip('/')}/anima"
        krea_dir = f"{aitk_models.rstrip('/')}/krea2_raw_bf16"
        moss_dir = f"{aitk_models.rstrip('/')}/moss-base-bf16"
    else:
        ds_root, out_root = DATASETS_DIR, OUTPUTS_DIR
        aitk_models, akiba_models = AITK_MODELS, AKIBA_MODELS
        anima_dir, krea_dir, moss_dir = ANIMA_MODEL_DIR, f"{AITK_MODELS}/krea2_raw_bf16", f"{AITK_MODELS}/moss-base-bf16"

    base = {
        "anima": {
            "kind": "anima", "label": "秋叶训练器 · Anima LoRA", "danlu": "akiba",
            "base_model": f"{anima_dir}/anima-base-v1.0.safetensors",
            "vae_path": f"{anima_dir}/qwen_image_vae.safetensors",
            "te_path": f"{anima_dir}/qwen_3_06b_base.safetensors",
            "dataset_dir": f"{ds_root}/anima_dataset", "output_dir": f"{out_root}/anima_lora",
            "output_name": "anima_lora", "trigger_word": "",
            "steps": 1500, "save_every": 500, "lr": 0.0001, "batch_size": 1, "resolution": 1024,
            "network_dim": 16, "network_alpha": 16, "num_repeats": 1, "seed": 42, "optimizer": "AdamW8bit",
        },
        "moss": {
            "kind": "moss", "arch": "moss_image", "label": "AI Toolkit · MOSS-Image LoRA", "danlu": "aitoolkit",
            "base_model": moss_dir, "vae_path": f"{moss_dir}/vae/diffusion_pytorch_model.safetensors",
            "te_path": f"{moss_dir}/text_encoder",
            "dataset_dir": f"{ds_root}/moss_dataset", "output_dir": f"{out_root}/moss_lora",
            "output_name": "moss_lora", "trigger_word": "",
            "steps": 1500, "save_every": 250, "lr": 0.0001, "batch_size": 1, "resolution": 1024,
            "network_dim": 16, "network_alpha": 16, "num_repeats": 1, "seed": 42, "low_vram": True, "quantize": False,
        },
        "krea2": {
            "kind": "krea2", "arch": "krea2", "label": "AI Toolkit · Krea2 LoRA", "danlu": "aitoolkit",
            "base_model": f"{krea_dir}/krea2_raw_bf16.safetensors",
            "vae_path": f"{krea_dir}/qwen_image/vae", "te_path": f"{krea_dir}/qwen3vl",
            "dataset_dir": f"{ds_root}/krea2_dataset", "output_dir": f"{out_root}/krea2_lora",
            "output_name": "krea2_lora", "trigger_word": "",
            "steps": 1500, "save_every": 250, "lr": 0.0001, "batch_size": 1, "resolution": 1024,
            "network_dim": 32, "network_alpha": 32, "num_repeats": 1, "seed": 42, "low_vram": True, "quantize": False,
        },
    }
    if s is not None:
        b = _read_json_remote(s, f"{_prof(s)['config_dir']}/model_bindings.json", {})
        if isinstance(b, dict):
            for k, patch in b.items():
                if k in base and isinstance(patch, dict):
                    for pk, pv in patch.items():
                        if pv and pk in base[k]:
                            base[k][pk] = pv
    return base


# ----------------------------------------------------------------------------
# 请求体模型
# ----------------------------------------------------------------------------
class DanluReq(BaseModel):
    danlu: str


class InstallReq(BaseModel):
    target: str = "all"       # aitoolkit | akiba | all | desktop
    repair: bool = False


class PathsReq(BaseModel):
    config: dict


class DatasetMkdirReq(BaseModel):
    name: str
    caption: str = ""


class CaptionReq(BaseModel):
    path: str
    caption: str = ""
    overwrite: bool = False


class PathDeleteReq(BaseModel):
    paths: list[str]


class TrainStartReq(BaseModel):
    kind: str = "anima"             # anima | moss | krea2
    name: str = ""                  # 任务名称（可选）
    base_model: str
    vae_path: str = ""
    te_path: str = ""
    dataset_dir: str
    output_dir: str
    output_name: str = "lora_output"
    trigger_word: str = ""
    steps: int = 1500
    save_every: int = 250
    lr: float = 0.0001
    batch_size: int = 1
    resolution: int = 1024
    network_dim: int = 16
    network_alpha: int = 16
    num_repeats: int = 1
    seed: int = 42
    optimizer: str = "AdamW8bit"
    low_vram: bool = True
    quantize: bool = False
    gpu: str = "0"
    extra_config: str = ""          # 可选 JSON，用户高级覆盖


class Krea2FixReq(BaseModel):
    hf_token: str = ""
    base_model: str = ""
    te_path: str = ""
    vae_path: str = ""


class JobIdReq(BaseModel):
    job_id: str


class SaveConfigReq(BaseModel):
    filename: str
    content: str
    kind: str = "toml"


# ----------------------------------------------------------------------------
# 注册路由
# ----------------------------------------------------------------------------
def register(app: FastAPI, server_module):
    global srv
    srv = server_module
    add_log = srv.add_log
    get_session = srv.get_session

    def _compute_overview(sid: str, log: int) -> dict:
        s = get_session(sid)
        pc = _paths_config(s)
        prof = _prof(s)
        hub = _hub()
        danlus = hub.list_danlus_live(s) if hub is not None else []

        script = f"""
echo "=== GPU ==="
nvidia-smi --query-gpu=index,name,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits 2>/dev/null || true
echo "=== DISK ==="
df -B1 -P {_sh(pc['datasets_dir'])} {_sh(prof['data_parent'])} 2>/dev/null | tail -n +2 | awk '{{print $2, $3, $4, $6}}' | sort -u
echo "=== DESKTOP ==="
ls {_sh(prof['desktop_dir']) + '/*.desktop' if prof.get('desktop_dir') else '/nonexistent/*.desktop'} 2>/dev/null | wc -l
"""
        _, out, _ = _run(s, script, timeout=20)

        def section(name: str) -> list[str]:
            m = re.search(rf"=== {name} ===\n(.*?)(?:\n=== |\Z)", out, re.S)
            return [x.strip() for x in m.group(1).strip().splitlines() if x.strip()] if m else []

        gpus = []
        for line in section("GPU"):
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 5:
                gpus.append({"index": parts[0], "name": parts[1], "mem_used": int(float(parts[2])),
                             "mem_total": int(float(parts[3])), "util": int(float(parts[4]))})

        def legacy_dl(did: str, port_key: str) -> dict:
            ent = next((d for d in danlus if d.get("id") == did), None)
            port = int(pc.get(port_key) or (ent or {}).get("port") or 0)
            if not ent:
                return {"installed": False, "running": False, "remote_port": port, "local_url": ""}
            return {
                "installed": ent.get("installed", False), "running": ent.get("running", False),
                "remote_port": port, "local_url": ent.get("local_url") or "",
                "venv_ok": bool((ent.get("analysis") or {}).get("venv_python")),
                "gui_venv_ok": bool((ent.get("analysis") or {}).get("venv_python")),
                "engine_ready": ent.get("engine_ready", False), "ui_built": True,
            }

        aitk = legacy_dl("aitoolkit", "aitk_port")
        akiba = legacy_dl("akiba", "akiba_port")

        disk = []
        for line in section("DISK"):
            ps = line.split()
            if len(ps) == 4 and ps[0].isdigit():
                disk.append({"total": int(ps[0]), "used": int(ps[1]), "avail": int(ps[2]), "mount": ps[3]})

        models = _known_models(s, pc=pc)
        jobs = _collect_jobs(s, update=False, pc=pc)
        running_jobs = sum(1 for j in jobs if j.get("status") == "running")
        if log:
            add_log("训练", "查看训练器面板", f"已注册训练器 {len(danlus)} 个，运行中 UI {sum(1 for x in danlus if x.get('running'))} 个，进行中任务 {running_jobs}", sid=sid, host=s.host)
        result = {
            "gpus": gpus, "danlus": danlus, "aitoolkit": aitk, "akiba": akiba, "disk": disk,
            "models": models, "paths": pc, "running_jobs": running_jobs,
            "machine": {"os_name": prof.get("os_name"), "user": prof.get("user"), "home": prof.get("home"),
                        "has_desktop": prof.get("has_desktop"), "desktop_env": prof.get("desktop_env"),
                        "desktop_dir": prof.get("desktop_dir")},
            "desktop_icons": int(section("DESKTOP")[0]) if section("DESKTOP") and section("DESKTOP")[0].isdigit() else 0,
        }
        with _OVERVIEW_CACHE_LOCK:
            _OVERVIEW_CACHE[sid] = (time.time(), result)
        return result

    @app.get("/api/trainer/{sid}/overview")
    def trainer_overview(sid: str, log: int = 0, fresh: int = 0):
        now = time.time()
        if not fresh:
            with _OVERVIEW_CACHE_LOCK:
                hit = _OVERVIEW_CACHE.get(sid)
                if hit and not log and now - hit[0] < _OVERVIEW_CACHE_TTL:
                    return hit[1]
        # 串行化重活 overview 计算：并发轮询不再叠加，晚到的请求直接吃到刚算好的缓存
        with _OVERVIEW_RUN_LOCK:
            now = time.time()
            if not fresh:
                with _OVERVIEW_CACHE_LOCK:
                    hit = _OVERVIEW_CACHE.get(sid)
                    if hit and not log and now - hit[0] < _OVERVIEW_CACHE_TTL:
                        return hit[1]
            return _compute_overview(sid, log)

    # ---------------- 路径配置 ----------------
    @app.get("/api/trainer/{sid}/paths")
    def trainer_paths_get(sid: str):
        s = get_session(sid)
        cfg = _paths_config(s)
        ip = _internal_paths(s)
        _, out, _ = _run(s, f"cat {_sh(ip['toml_path'])} 2>/dev/null || true", timeout=10)
        return {"config": cfg, "toml": out or _paths_to_toml(cfg)}

    @app.post("/api/trainer/{sid}/paths")
    def trainer_paths_save(sid: str, req: PathsReq):
        s = get_session(sid)
        cfg = _paths_config(s)
        for k, v in req.config.items():
            if v not in (None, ""):
                cfg[k] = v
        ip = _internal_paths(s)
        _write_text_remote(s, ip["paths_file"], json.dumps(cfg, ensure_ascii=False, indent=2))
        toml = _paths_to_toml(cfg)
        _write_text_remote(s, ip["toml_path"], toml)
        # 端口或目录改动同步回注册表
        hub = _hub()
        if hub is not None:
            items = hub.load_registry(s)
            for ent in items:
                if ent.get("id") == "aitoolkit":
                    if "aitk_port" in req.config and req.config["aitk_port"]:
                        ent["port"] = int(req.config["aitk_port"])
                    if req.config.get("aitk_dir"):
                        ent["dir"] = req.config["aitk_dir"]
                    if req.config.get("aitk_models"):
                        ent["models_dir"] = req.config["aitk_models"]
                elif ent.get("id") == "akiba":
                    if "akiba_port" in req.config and req.config["akiba_port"]:
                        ent["port"] = int(req.config["akiba_port"])
                    if req.config.get("akiba_dir"):
                        ent["dir"] = req.config["akiba_dir"]
                    if req.config.get("akiba_models"):
                        ent["models_dir"] = req.config["akiba_models"]
            hub.save_registry(s, items)
            hub.sync_datasets_to_danlus(s, cfg["datasets_dir"], force=True)
        invalidate_caches(sid)
        add_log("训练", "保存路径配置", f"数据集={cfg.get('datasets_dir')} 输出={cfg.get('outputs_dir')}", sid=sid, host=s.host)
        return {"ok": True, "config": cfg, "toml": toml}

    # ---------------- 桌面图标 ----------------
    @app.post("/api/trainer/{sid}/desktop-icons")
    def trainer_create_desktop_icons(sid: str):
        s = get_session(sid)
        hub = _hub()
        if hub is not None:
            r = hub.create_desktop_icons(s)
            add_log("训练", "生成远端桌面图标", r.get("message", ""), sid=sid, host=s.host, ok=bool(r.get("ok")))
            return {"ok": True, "count": r.get("count", 0), "message": r.get("message", ""), "no_desktop": bool(r.get("no_desktop"))}
        return {"ok": False, "count": 0, "message": "hub 模块未加载"}

    # ---------------- 安装 / 拉取 ----------------
    @app.post("/api/trainer/{sid}/install")
    def trainer_install(sid: str, req: InstallReq):
        s = get_session(sid)
        hub = _hub()
        if hub is None:
            raise HTTPException(500, "hub 模块未加载")
        target = req.target
        if target in ("aitoolkit", "akiba", "all"):
            r = hub.start_builtin_pull(s, target=target, install_deps=True, start_ui=True, repair=req.repair)
        else:
            # 已注册的自定义训练器
            r = hub.start_custom_install(s, target, install_deps=True)
        return {"ok": True, "log_path": r["log_path"], "task_id": r.get("task_id"), "message": r.get("message") or "安装/拉取任务已在远端后台启动，可在「训练日志」里实时查看进度"}

    @app.get("/api/trainer/{sid}/install-log")
    def trainer_install_log(sid: str, path: str, lines: int = 120):
        s = get_session(sid)
        log_dir = _paths_config(s)["log_dir"]
        if not (path.startswith(log_dir + "/") and path.endswith(".log")):
            raise HTTPException(400, "非法日志路径")
        code, out, _ = _run(s, f"tail -n {int(min(max(lines, 10), 500))} {_sh(path)} 2>/dev/null || echo '(暂无日志)'", timeout=15)
        clean = re.sub(r"\x1b\[[0-9;]*m", "", out)
        running = "__WB_TASK_EXIT=" not in clean and "EXIT_CODE=" not in clean and "INSTALL_SCRIPT_DONE" not in clean
        return {"text": clean, "finished": not running}

    # ---------------- 丹炉 UI 启动器 ----------------
    @app.post("/api/trainer/{sid}/ui/start")
    def trainer_ui_start(sid: str, req: DanluReq):
        s = get_session(sid)
        hub = _hub()
        if hub is None:
            raise HTTPException(500, "hub 模块未加载")
        r = hub.start_danlu_ui(s, req.danlu, wait_s=22)
        invalidate_caches(sid)
        return r

    @app.post("/api/trainer/{sid}/ui/stop")
    def trainer_ui_stop(sid: str, req: DanluReq):
        s = get_session(sid)
        hub = _hub()
        r = hub.stop_danlu_ui(s, req.danlu) if hub is not None else {"ok": True}
        invalidate_caches(sid)
        return r

    # ---------------- 训练集管理 ----------------
    @app.get("/api/trainer/{sid}/datasets")
    def trainer_datasets(sid: str, log: int = 0, sync: int = 0):
        s = get_session(sid)
        p = _paths_config(s)
        root = p["datasets_dir"]
        list_script = (
            "import os, sys, json\n"
            "root = sys.argv[1]\n"
            "exts = ('.png', '.jpg', '.jpeg', '.webp', '.bmp')\n"
            "os.makedirs(root, exist_ok=True)\n"
            "rows = []\n"
            "for name in sorted(os.listdir(root)):\n"
            "    p = os.path.join(root, name)\n"
            "    if not os.path.isdir(p) or name.startswith('.'): continue\n"
            "    imgs = caps = size = 0\n"
            "    for dp, dn, fn in os.walk(p):\n"
            "        for f in fn:\n"
            "            fp = os.path.join(dp, f)\n"
            "            fl = f.lower()\n"
            "            if fl.endswith('.uploading'): continue\n"
            "            try: sz = os.path.getsize(fp)\n"
            "            except OSError: sz = 0\n"
            "            if fl.endswith(exts): imgs += 1; size += sz\n"
            "            elif fl.endswith('.txt'): caps += 1; size += sz\n"
            "    rows.append({'name': name, 'path': p, 'images': imgs, 'captions': caps, 'size': size, 'root': root})\n"
            "print('DSJSON' + json.dumps(rows, ensure_ascii=False))\n"
        )
        _, out, _ = _run(s, f"python3 -c {_sh(list_script)} {_sh(root)}", timeout=25)
        items = []
        idx = out.rfind("DSJSON")
        if idx >= 0:
            try:
                items = json.loads(out[idx + 6:].strip().splitlines()[0])
            except Exception:
                items = []
        if log:
            add_log("训练", "查看训练集列表", f"{root} 共 {len(items)} 个数据集", sid=sid, host=s.host)
        danlu_vis = _ensure_danlu_dataset_roots(s, root, force=bool(sync))
        return {"root": root, "items": items, "danlu": danlu_vis}

    @app.post("/api/trainer/{sid}/datasets/mkdir")
    def trainer_dataset_mkdir(sid: str, req: DatasetMkdirReq):
        s = get_session(sid)
        p = _paths_config(s)
        name = re.sub(r"[\\/]+", "_", req.name.strip())
        if not name:
            raise HTTPException(400, "数据集名称不能为空")
        path = f"{p['datasets_dir'].rstrip('/')}/{name}"
        _run(s, f"mkdir -p {_sh(path)}", timeout=10)
        add_log("训练", "新建训练集目录", path, sid=sid, host=s.host)
        return {"ok": True, "path": path}

    @app.post("/api/trainer/{sid}/datasets/sync-danlu")
    def trainer_dataset_sync_danlu(sid: str):
        s = get_session(sid)
        p = _paths_config(s)
        res = _ensure_danlu_dataset_roots(s, p["datasets_dir"], force=True)
        a_ok = bool((res.get("aitoolkit") or {}).get("ok"))
        k_ok = bool((res.get("akiba") or {}).get("ok"))
        insts = res.get("instances") or []
        all_ok = all(bool(i.get("ok")) for i in insts) if insts else (a_ok or k_ok)
        detail_parts = [f"{i.get('name')}:{'成功' if i.get('ok') else '未同步'}" for i in insts]
        add_log("训练", "同步丹炉训练集目录映射", f"{p['datasets_dir']} → {' / '.join(detail_parts)}", sid=sid, host=s.host, ok=all_ok)
        return {"ok": all_ok, "danlu": res}

    @app.post("/api/trainer/{sid}/datasets/upload",
              form_limits={"max_files": 5000, "max_fields": 5000})
    def trainer_dataset_upload(sid: str, dataset: str = Form(...), trigger: str = Form(""),
                               overwrite: int = Form(1), sync: int = Form(0),
                               paths: list[str] = Form(default=[]),
                               files: list[UploadFile] = File(...), log: int = Form(1)):
        """同步接口（运行在线程池，不阻塞 asyncio 事件循环）+ 独立 SFTP 通道流水线写入 + 原子改名。"""
        s = get_session(sid)
        target, p = _dataset_target(s, dataset)
        trigger = (trigger or "").strip()
        items = []
        parent_dirs = set()
        for i, uf in enumerate(files):
            raw_rel = paths[i] if i < len(paths) and paths[i] else (uf.filename or f"file_{i}.bin")
            rel = _safe_relpath(raw_rel)
            remote = f"{target}/{rel}"
            parent_dirs.add(remote.rsplit("/", 1)[0])
            items.append((uf, rel, remote))
        saved, skipped, total_bytes = 0, 0, 0
        errors = []
        sftp = None
        try:
            sftp = s.open_sftp()
            # 直接用 SFTP 逐级创建目录（不依赖远端 shell mkdir，兼容受限 shell 环境）
            srv.sftp_makedirs(sftp, target)
            for d in sorted(parent_dirs):
                srv.sftp_makedirs(sftp, d)
            for uf, rel, remote in items:
                # 断点续传：跳过同名且大小一致的远端文件
                local_size = uf.size
                if local_size is None:
                    pos = uf.file.tell()
                    uf.file.seek(0, 2)
                    local_size = uf.file.tell()
                    uf.file.seek(pos)
                if not overwrite:
                    try:
                        st = sftp.stat(remote)
                        if st.st_size == local_size:
                            skipped += 1
                            uf.file.close()
                            continue
                    except Exception:
                        pass
                tmp_remote = remote + ".uploading"
                try:
                    with sftp.open(tmp_remote, "wb") as rf:
                        rf.set_pipelined(True)
                        while True:
                            chunk = uf.file.read(262144)
                            if not chunk:
                                break
                            rf.write(chunk)
                    try:
                        sftp.posix_rename(tmp_remote, remote)
                    except Exception:
                        sftp.rename(tmp_remote, remote)
                    saved += 1
                    total_bytes += local_size or 0
                except Exception as fe:
                    try:
                        sftp.remove(tmp_remote)
                    except Exception:
                        pass
                    errors.append({"file": rel, "error": str(fe)})
                    # 若底层连接已断则立即返回 409，让前端自动重连并重试本批次
                    if not s.is_alive():
                        raise HTTPException(409, f"SSH 传输中断（本批已完成 {saved} 个）：{fe}")
                finally:
                    uf.file.close()
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(502, f"打开远端写入通道失败：{e}")
        finally:
            if sftp is not None:
                try:
                    sftp.close()
                except Exception:
                    pass

        # 批量触发词打标：一条远端 Python 脚本处理目录内全部图片，不再逐张开关 SSH 命令
        captions_written = 0
        if trigger:
            cap_script = (
                "import os, sys\n"
                "root, trig = sys.argv[1], sys.argv[2]\n"
                f"exts = {tuple('.' + e for e in _IMG_EXTS)!r}\n"
                "n = 0\n"
                "for dp, dn, fn in os.walk(root):\n"
                "    for f in fn:\n"
                "        if not f.lower().endswith(exts): continue\n"
                "        p = os.path.join(dp, f)\n"
                "        tp = os.path.splitext(p)[0] + '.txt'\n"
                "        old = ''\n"
                "        if os.path.exists(tp):\n"
                "            try: old = open(tp, encoding='utf-8', errors='ignore').read().strip()\n"
                "            except Exception: old = ''\n"
                "        if trig.lower() not in old.lower():\n"
                "            merged = (trig + ', ' + old) if old else trig\n"
                "            open(tp, 'w', encoding='utf-8').write(merged + '\\n')\n"
                "            n += 1\n"
                "print('CAPS', n)\n"
            )
            _, cap_out, _ = _run(s, f"python3 -c {_sh(cap_script)} {_sh(target)} {_sh(trigger)}", timeout=30)
            m = re.search(r"CAPS\s+(\d+)", cap_out or "")
            captions_written = int(m.group(1)) if m else 0

        danlu = None
        if sync:
            danlu = _ensure_danlu_dataset_roots(s, p["datasets_dir"], force=True)
        if log:
            ok_all = not errors
            detail = (f"{target}：写入 {saved} 个、跳过 {skipped} 个（{srv._human_bytes(total_bytes)}），"
                      f"补充标注 {captions_written} 个" + (f"，失败 {len(errors)} 个" if errors else ""))
            add_log("训练", "上传训练集" if ok_all else "上传训练集（部分失败）", detail,
                    sid=sid, host=s.host, ok=ok_all)
        return {"ok": not errors, "path": target, "dataset_name": target.rsplit("/", 1)[-1],
                "saved": saved, "skipped": skipped, "captions": captions_written,
                "bytes": total_bytes, "errors": errors, "danlu": danlu}

    @app.post("/api/trainer/{sid}/diag/upload-echo")
    async def trainer_diag_upload_echo(sid: str, request: Request):
        get_session(sid)
        t0 = time.time()
        body = await request.body()
        return {"ok": True, "bytes": len(body), "server_ms": round((time.time() - t0) * 1000, 1)}

    @app.post("/api/trainer/{sid}/datasets/diag")
    def trainer_dataset_diag(sid: str):
        s = get_session(sid)
        root = _paths_config(s)["datasets_dir"]
        checks = []
        t = s.client.get_transport()
        ka = getattr(t, "_sshwb_keepalive", 20) if t else 0
        checks.append({
            "key": "ssh_transport", "label": "SSH 长连接与保活",
            "ok": bool(t and t.is_active()), "level": "ok" if (t and t.is_active()) else "err",
            "detail": f"会话活跃={bool(t and t.is_active())}，keepalive={ka} 秒"
                      + (f"，已自动重连过（{time.strftime('%H:%M:%S', time.localtime(s.last_reconnect))}）" if s.last_reconnect else ""),
        })
        rtts = []
        for _ in range(3):
            t0 = time.time()
            ch = t.open_session(timeout=8)
            ch.exec_command("echo ok")
            ch.recv(64)
            ch.close()
            rtts.append(round((time.time() - t0) * 1000, 1))
        avg_rtt = sum(rtts) / len(rtts)
        checks.append({
            "key": "ssh_rtt", "label": "SSH 指令往返延迟 (RTT)",
            "ok": avg_rtt < 150, "level": "ok" if avg_rtt < 150 else ("warn" if avg_rtt < 300 else "err"),
            "detail": f"平均 {avg_rtt:.0f} ms（3 次：{', '.join(str(int(x)) for x in rtts)} ms）",
        })

        sftp = None
        w_mbs = r_mbs = 0.0
        try:
            sftp = s.open_sftp()
            test_path = f"{root.rstrip('/')}/.speedtest_{os.getpid()}_{int(time.time())}.tmp"
            payload = b"0" * (256 * 1024)
            t0 = time.time()
            with sftp.open(test_path, "wb") as rf:
                rf.set_pipelined(True)
                for _ in range(64):
                    rf.write(payload)
            w_dt = time.time() - t0
            w_mbs = 16.0 / w_dt if w_dt > 0 else 0
            t0 = time.time()
            with sftp.open(test_path, "rb") as rf:
                while rf.read(262144):
                    pass
            r_dt = time.time() - t0
            r_mbs = 16.0 / r_dt if r_dt > 0 else 0
            sftp.remove(test_path)
            checks.append({
                "key": "sftp_speed", "label": "远端 SFTP 传输实测速度",
                "ok": w_mbs >= 0.5, "level": "ok" if w_mbs >= 5 else ("warn" if w_mbs >= 0.5 else "err"),
                "detail": f"写入 {w_mbs:.2f} MB/s，读取 {r_mbs:.2f} MB/s（流水线 16MB 实测）",
                "write_mbs": round(w_mbs, 2), "read_mbs": round(r_mbs, 2),
                "suggestion": "" if w_mbs >= 5 else "公网链路带宽较窄，上传大训练集时请保持页面打开（已支持自动重试与断点续传）",
            })
        except Exception as e:
            checks.append({"key": "sftp_speed", "label": "远端 SFTP 传输实测速度", "ok": False,
                           "level": "err", "detail": f"测速失败：{e}", "write_mbs": 0, "read_mbs": 0})
        finally:
            if sftp is not None:
                try:
                    sftp.close()
                except Exception:
                    pass

        sync_res = _ensure_danlu_dataset_roots(s, root, force=True)
        insts = sync_res.get("instances") or []
        ok_inst = sum(1 for i in insts if i.get("ok"))
        checks.append({
            "key": "danlu_visibility", "label": "训练集目录与丹炉内可见性",
            "ok": ok_inst > 0 or len(insts) == 0, "level": "ok" if (ok_inst == len(insts) and insts) else "warn",
            "detail": f"共享目录 {root}：已安装丹炉 {len(insts)} 个，其中 {ok_inst} 个已确认指向共享目录（离线写入配置的丹炉在启动 WebUI 后自动生效）",
            "suggestion": "若刚修改映射，请刷新丹炉 WebUI 页面后在下拉框中选择训练集",
        })
        overall_ok = all(c["ok"] for c in checks)
        add_log("训练", "网络与上传链路诊断", f"SFTP 写 {w_mbs:.1f} MB/s / 读 {r_mbs:.1f} MB/s，SSH RTT {avg_rtt:.0f} ms，总体 {'正常' if overall_ok else '存在告警'}",
                sid=sid, host=s.host, ok=overall_ok)
        return {"ok": overall_ok, "checks": checks, "root": root,
                "speed": {"sftp_write_mbs": round(w_mbs, 2), "sftp_read_mbs": round(r_mbs, 2), "ssh_rtt_ms": round(avg_rtt, 1)}}

    @app.get("/api/trainer/{sid}/datasets/files")
    def trainer_dataset_files(sid: str, path: str, log: int = 0):
        s = get_session(sid)
        script = (
            f"find {_sh(path)} -maxdepth 2 -type f 2>/dev/null | sort | head -300 | while read f; do "
            "sz=$(stat -c %s \"$f\"); echo \"$f|$sz\"; done"
        )
        _, out, _ = _run(s, script, timeout=25)
        items = []
        for line in out.splitlines():
            if "|" in line:
                fp, sz = line.rsplit("|", 1)
                items.append({"name": fp[len(path.rstrip("/")) + 1:] if fp.startswith(path.rstrip("/") + "/") else fp,
                              "path": fp, "size": int(sz) if sz.isdigit() else 0})
        if log:
            add_log("训练", "查看训练集内容", f"{path}（{len(items)} 个文件）", sid=sid, host=s.host)
        return {"path": path, "items": items}

    @app.post("/api/trainer/{sid}/datasets/caption")
    def trainer_dataset_caption(sid: str, req: CaptionReq):
        s = get_session(sid)
        code, out, _ = _run(s, (
            f"find {_sh(req.path)} -maxdepth 3 -type f \\( -iname '*.png' -o -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.webp' \\)"
        ), timeout=25)
        n = 0
        for img in out.splitlines():
            img = img.strip()
            if not img:
                continue
            txt = img.rsplit(".", 1)[0] + ".txt"
            _, old, _ = _run(s, f"cat {_sh(txt)} 2>/dev/null || true", timeout=10)
            if old.strip() and not req.overwrite:
                continue
            _write_text_remote(s, txt, (req.caption.strip() or "high quality, masterpiece") + "\n")
            n += 1
        add_log("训练", "批量写入训练集标注", f"{req.path}：写入 {n} 个 .txt，标签「{req.caption[:40]}」", sid=sid, host=s.host)
        return {"ok": True, "count": n}

    @app.post("/api/trainer/{sid}/files/delete")
    def trainer_files_delete(sid: str, req: PathDeleteReq):
        s = get_session(sid)
        for path in req.paths:
            if not _path_allowed(s, path):
                raise HTTPException(400, f"仅允许删除当前用户家目录/数据盘下的文件：{path}")
        cmd = " ; ".join(f"rm -rf {_sh(p)}" for p in req.paths)
        _run(s, cmd, timeout=30)
        add_log("训练", "删除文件/目录", "、".join(req.paths)[:200], sid=sid, host=s.host)
        return {"ok": True}

    # ---------------- 底模管理 / 上传 ----------------
    @app.get("/api/trainer/{sid}/models")
    def trainer_models(sid: str, log: int = 0):
        s = get_session(sid)
        known = _known_models(s)
        hub = _hub()
        known_paths = {m["path"] for m in known}
        scan_dirs = []  # (danlu_id, name, dir)
        if hub is not None:
            reg = hub.load_registry(s)
            for d in reg:
                # AIToolkit 使用其真实 MODELS_PATH
                real_mdir = hub.actual_models_dir(s, d)
                scan_dirs.append((d["id"], d.get("name") or d["id"], real_mdir))
                d["models_dir"] = real_mdir
            hub.save_registry(s, reg)
        else:
            pc = _paths_config(s)
            scan_dirs = [("aitoolkit", "AI Toolkit", pc["aitk_models"]), ("akiba", "秋叶训练器", pc["akiba_models"])]

        py_scan = (
            "import os, sys, json\nseen = set()\n"
            "dirs = json.loads(sys.argv[1])\n"
            "rows = []\n"
            "for did, dname, mdir in dirs:\n"
            "    if not mdir or not os.path.isdir(mdir): continue\n"
            "    for r, dn, fn in os.walk(mdir):\n"
            "        rel = os.path.relpath(r, mdir)\n"
            "        if rel != '.' and rel.count(os.sep) >= 2: dn[:] = []; continue\n"
            "        dn[:] = [x for x in dn if not x.startswith('.')]\n"
            "        for f in fn:\n"
            "            if not f.lower().endswith('.safetensors'): continue\n"
            "            fp = os.path.join(r, f)\n"
            "            if os.path.realpath(fp) in seen: continue\n"
            "            seen.add(os.path.realpath(fp))\n"
            "            try: st = os.stat(fp)\n"
            "            except Exception: continue\n"
            "            rows.append({'name': f, 'path': fp, 'size': st.st_size, 'danlu': did, 'danlu_name': dname, 'kind': 'custom'})\n"
            "print('MODJSON' + json.dumps(rows, ensure_ascii=False))\n"
        )
        _, out, _ = _run(s, f"python3 -c {_sh(py_scan)} {_sh(json.dumps(scan_dirs, ensure_ascii=False))}", timeout=30)
        extra = []
        raw_rows = []
        if "MODJSON" in out:
            try:
                raw_rows = json.loads(out[out.rfind("MODJSON") + 7:].strip().splitlines()[0])
            except Exception:
                raw_rows = []
        for r in raw_rows:
            # 跳过已知组件（VAE/Qwen 编码器分片等）由前端按需显示；保留主模型与全部权重供“用作底模”
            pth = r["path"]
            if pth in known_paths:
                continue
            if "/anima/" in pth and any(k in pth for k in ("vae", "qwen_image_vae")):
                continue
            extra.append(r)
        if log:
            add_log("训练", "查看底模列表", f"内置预设 3 项，目录中其它权重 {len(extra)} 个", sid=sid, host=s.host)
        danlu_dirs = [{"id": d, "name": n, "models_dir": md} for d, n, md in scan_dirs]
        return {"models": known, "others": extra[:120], "danlu_models": danlu_dirs,
                "aitk_dir": _paths_config(s)["aitk_models"], "akiba_dir": _paths_config(s)["akiba_models"]}

    @app.post("/api/trainer/{sid}/models/upload",
              form_limits={"max_files": 500, "max_fields": 500})
    def trainer_models_upload(sid: str, danlu: str = Form("aitoolkit"), subdir: str = Form(""),
                              files: list[UploadFile] = File(...)):
        s = get_session(sid)
        hub = _hub()
        entry = None
        if hub is not None:
            try:
                entry = hub.get_danlu(s, danlu)
            except Exception:
                entry = None
        if entry is not None:
            base_dir = hub.actual_models_dir(s, entry)
            dname = entry.get("name") or danlu
        else:
            base_dir = _paths_config(s)["aitk_models"] if danlu == "aitoolkit" else _paths_config(s)["akiba_models"]
            dname = "AI Toolkit 丹炉" if danlu == "aitoolkit" else "秋叶训练器"

        clean_sub = re.sub(r"[^0-9A-Za-z_\-一-龥]+", "_", (subdir or "").strip().strip("/")).strip()
        target = f"{base_dir.rstrip('/')}/{clean_sub}" if clean_sub else base_dir.rstrip("/")
        saved = []
        sftp = s.open_sftp()
        srv.sftp_makedirs(sftp, target)
        try:
            for uf in files:
                fname = Path(_safe_relpath(uf.filename or "model.safetensors")).name
                remote = f"{target}/{fname}"
                tmp_remote = remote + ".uploading"
                n = 0
                with sftp.open(tmp_remote, "wb") as f:
                    f.set_pipelined(True)
                    while True:
                        chunk = uf.file.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        n += len(chunk)
                try:
                    sftp.posix_rename(tmp_remote, remote)
                except Exception:
                    sftp.rename(tmp_remote, remote)
                saved.append({"name": fname, "path": remote, "size": n})
                uf.file.close()
        finally:
            try:
                sftp.close()
            except Exception:
                pass

        # 自动同步：若上传到秋叶且文件名含 anima 则更新 Anima 预设底模绑定
        auto_bound = ""
        if saved and entry is not None:
            first_p = saved[0]["path"]
            fname_l = saved[0]["name"].lower()
            if entry.get("kind") == "akiba" and "anima" in fname_l and fname_l.endswith(".safetensors"):
                ip = _internal_paths(s)
                b = _read_json_remote(s, ip["bindings_file"], {})
                if not isinstance(b, dict):
                    b = {}
                anima_b = b.get("anima") or {}
                anima_b.update({"base_model": first_p, "output_dir": f"{_paths_config(s)['outputs_dir']}/anima_lora"})
                b["anima"] = anima_b
                _write_text_remote(s, ip["bindings_file"], json.dumps(b, ensure_ascii=False, indent=2))
                auto_bound = "anima"

        add_log("训练", "上传底模并同步丹炉路径", f"已写入 {dname} 模型目录 {target}：" + "、".join(x["name"] for x in saved)[:150], sid=sid, host=s.host)
        return {"ok": True, "path": target, "files": saved, "synced": True, "danlu_name": dname,
                "models_dir": base_dir, "auto_bound": auto_bound}

    # ---------------- 训练配置生成与启动 ----------------
    @app.get("/api/trainer/{sid}/presets")
    def trainer_presets(sid: str):
        s = get_session(sid)
        return {"presets": _presets(s)}

    @app.post("/api/trainer/{sid}/krea2/fix")
    def trainer_krea2_fix(sid: str, req: Krea2FixReq):
        s = get_session(sid)
        hub = _hub()
        if hub is None:
            raise HTTPException(500, "hub 模块未加载")
        try:
            entry = hub.get_danlu(s, "aitoolkit")
        except Exception:
            raise HTTPException(404, "未找到 AI Toolkit 丹炉注册信息")
        res = hub.fix_krea2_jobs(
            s, entry=entry, hf_token=req.hf_token,
            base_model=req.base_model, te_path=req.te_path, vae_path=req.vae_path,
        )
        invalidate_caches(sid)
        add_log(
            "训练", "修复 Krea2 403 / 绑定本地底模",
            res.get("message", "")[:300], sid=sid, host=s.host, ok=bool(res.get("ok")),
        )
        return res

    @app.post("/api/trainer/{sid}/train/save-config")
    def trainer_save_config(sid: str, req: SaveConfigReq):
        s = get_session(sid)
        ip = _internal_paths(s)
        safe = re.sub(r"[^0-9A-Za-z_\-\.一-龥]+", "_", req.filename or "config")
        target = f"{ip['config_dir']}/user_configs/{dt.datetime.now().strftime('%Y%m%d')}_{safe}"
        _write_text_remote(s, target, req.content)
        add_log("训练", "保存训练配置", target, sid=sid, host=s.host)
        return {"ok": True, "path": target}

    @app.get("/api/trainer/{sid}/train/config-files")
    def trainer_config_files(sid: str):
        s = get_session(sid)
        ip = _internal_paths(s)
        _, out, _ = _run(s, f"ls -t {shlex.quote(ip['config_dir'])}/user_configs/* {shlex.quote(ip['config_dir'])}/jobs/*/config.* 2>/dev/null | head -40", timeout=15)
        items = [x.strip() for x in out.splitlines() if x.strip()]
        return {"items": items}

    @app.get("/api/trainer/{sid}/train/read-config")
    def trainer_read_config(sid: str, path: str):
        s = get_session(sid)
        if not _path_allowed(s, path):
            raise HTTPException(400, "非法路径")
        code, out, _ = _run(s, f"cat {_sh(path)} 2>/dev/null", timeout=15)
        if code != 0:
            raise HTTPException(404, "配置文件不存在")
        return {"path": path, "content": out}

    @app.post("/api/trainer/{sid}/train/start")
    def trainer_train_start(sid: str, req: TrainStartReq):
        s = get_session(sid)
        p = _paths_config(s)
        presets = _presets(s)
        ip = _internal_paths(s)
        kind = req.kind if req.kind in presets else "anima"
        preset = presets[kind]
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        job_id = f"job_{stamp}_{kind}"
        job_dir = f"{ip['config_dir']}/jobs/{job_id}"
        output_dir = req.output_dir.strip() or f"{p['outputs_dir'].rstrip('/')}/{req.output_name}"
        dataset_dir = req.dataset_dir.strip()

        # 校验模型和数据集目录存在（避免开跑后才发现路径打错）
        _, chk_out, _ = _run(s, f"[ -e {_sh(req.base_model)} ] && echo MODEL_OK || echo MODEL_NO; [ -d {_sh(dataset_dir)} ] && echo DS_OK || echo DS_NO", timeout=15)
        defer_bm_chk = kind == "krea2" and (not req.base_model.strip().startswith("/"))
        if ("MODEL_NO" in chk_out or "MODEL_OK" not in chk_out) and not defer_bm_chk:
            add_log("训练", "启动训练失败", f"底模路径不存在：{req.base_model}", sid=sid, host=s.host, level="error", ok=False)
            raise HTTPException(400, f"底模路径不存在：{req.base_model}")
        if "DS_OK" not in chk_out:
            _run(s, f"mkdir -p {_sh(dataset_dir)}", timeout=10)
            add_log("训练", "自动创建训练集目录", dataset_dir, sid=sid, host=s.host)

        is_anima_kind = kind == "anima"
        t8_repo_dir = ip.get("akiba_dir") or ""
        kpy = ip.get("kohya_venv_py") or ""
        if is_anima_kind:
            pairs = [(ip.get("kohya_venv_py") or "", ip.get("akiba_dir") or "")]
            pair_json = json.dumps(pairs, ensure_ascii=False)
            pair_py = (
                "import json,os,sys\n"
                "pairs=json.loads(sys.argv[1]); found=''\n"
                "for py,repo in pairs:\n"
                "    if py and repo and os.path.isfile(py) and os.access(py, os.X_OK) and os.path.isfile(os.path.join(repo,'scripts/dev/anima_train_network.py')):\n"
                "        found=py+'|'+repo; break\n"
                "print('KOHYA_PAIR=' + found)\n"
            )
            _, ko, _ = _run(s, f"python3 -c {_sh(pair_py)} {_sh(pair_json)}", timeout=15)
            chosen_pair = ""
            for ln in (ko or "").splitlines():
                if ln.startswith("KOHYA_PAIR="):
                    chosen_pair = ln.split("=", 1)[1].strip()
            if "|" not in chosen_pair:
                label = "秋叶训练器"
                raise HTTPException(400, f"{label} 的 Kohya 训练环境未安装（未找到可用的 extensions/kohya/.venv 解释器），请先点击该丹炉卡片的「拉取」按钮安装环境")
            kpy, t8_repo_dir = chosen_pair.split("|", 1)
        elif kind == "krea2":
            # Krea-2-Raw 是 HF 受限仓库：若误填仓库 ID/URL，自动尝试改绑本地已下载的 Krea2 权重
            bm_l = (req.base_model or "").strip().lower()
            is_local_bm = req.base_model.strip().startswith("/")
            if not is_local_bm or "krea-2-raw" in bm_l or "krea/krea-2" in bm_l:
                hub = _hub()
                if hub is not None:
                    try:
                        fx = hub.fix_krea2_jobs(s, base_model=req.base_model if is_local_bm else "")
                    except Exception:
                        fx = {}
                    if fx.get("has_local_weight") and fx.get("base_model"):
                        add_log("训练", "自动绑定本地 Krea2 底模", f"{req.base_model} -> {fx['base_model']}", sid=sid, host=s.host)
                        req.base_model = fx["base_model"]
                        if fx.get("te_path") and (not req.te_path or not req.te_path.startswith("/")):
                            req.te_path = fx["te_path"]
                        if fx.get("vae_path") and (not req.vae_path or not req.vae_path.startswith("/")):
                            req.vae_path = fx["vae_path"]
            if not req.base_model.strip().startswith("/"):
                raise HTTPException(
                    400,
                    "Krea-2-Raw 是 HuggingFace 受限（gated）仓库，直接填 krea/Krea-2-Raw 会因未授权返回 403。"
                    "请在「底模管理 → 在线拉取底模」中选择 krea2_raw_bf16（默认 ModelScope 免授权源）下载，"
                    "或到 huggingface.co/krea/Krea-2-Raw 申请权限后配置 HF Token；下载完成后点击「修复 Krea2 403」绑定本地路径。"
                )
        if kind == "krea2":
            _, bchk, _ = _run(s, f"[ -f {_sh(req.base_model)} ] && echo B_OK || echo B_NO", timeout=10)
            if "B_OK" not in bchk:
                raise HTTPException(400, f"本地 Krea2 底模文件不存在：{req.base_model}，请先通过「在线拉取底模」下载 krea2_raw_bf16 或点击「修复 Krea2 403」自动查找")
        if not is_anima_kind and not _run(s, f"[ -x {_sh(ip['aitk_venv_py'])} ] && echo Y", timeout=8)[1].strip() == "Y":
            raise HTTPException(400, f"AI Toolkit Python 环境未安装（{ip['aitk_venv_py']} 不存在），请先拉取并安装 AI Toolkit 丹炉")
        _run(s, f"mkdir -p {_sh(job_dir)} {_sh(output_dir)}", timeout=10)
        out_name = re.sub(r"[^0-9A-Za-z_\-]+", "_", req.output_name or preset["output_name"]) or "lora_output"

        if is_anima_kind:
            dataset_toml = (
                f"[[datasets]]\nresolution = {int(req.resolution)}\nbatch_size = {int(req.batch_size)}\n"
                f"enable_bucket = true\nmin_bucket_reso = 256\nmax_bucket_reso = {max(int(req.resolution), 1024)}\n"
                f"bucket_reso_steps = 64\n\n  [[datasets.subsets]]\n  image_dir = {json.dumps(dataset_dir, ensure_ascii=False)}\n"
                f"  num_repeats = {int(req.num_repeats)}\n  caption_extension = \".txt\"\n"
            )
            vae = req.vae_path or preset["vae_path"]
            qwen3 = req.te_path or preset["te_path"]
            toml_text = (
                f"# 由 SSH 工作台「训练器」自动生成（{preset['label']}）\n"
                f"pretrained_model_name_or_path = {json.dumps(req.base_model)}\n"
                f"vae = {json.dumps(vae)}\n"
                f"qwen3 = {json.dumps(qwen3)}\n"
                f"dataset_config = {json.dumps(f'{job_dir}/dataset.toml')}\n"
                f"output_dir = {json.dumps(output_dir)}\n"
                f"output_name = {json.dumps(out_name)}\n"
                f"logging_dir = {json.dumps(f'{job_dir}/tb_logs')}\n"
                f"network_module = \"networks.lora_anima\"\n"
                f"network_dim = {int(req.network_dim)}\nnetwork_alpha = {int(req.network_alpha)}\n"
                f"network_train_unet_only = true\n"
                f"max_train_steps = {int(req.steps)}\n"
                f"train_batch_size = {int(req.batch_size)}\n"
                f"resolution = \"{int(req.resolution)},{int(req.resolution)}\"\n"
                f"enable_bucket = true\nmin_bucket_reso = 256\nmax_bucket_reso = {max(int(req.resolution), 1024)}\nbucket_reso_steps = 64\n"
                f"learning_rate = {float(req.lr)}\noptimizer_type = \"{req.optimizer or 'AdamW8bit'}\"\nlr_scheduler = \"constant\"\n"
                f"mixed_precision = \"bf16\"\ngradient_checkpointing = true\nseed = {int(req.seed)}\n"
                f"caption_extension = \".txt\"\ncache_latents = false\nattn_mode = \"sdpa\"\n"
                f"save_model_as = \"safetensors\"\nsave_every_n_steps = {int(req.save_every)}\n"
            )
            if req.extra_config.strip():
                try:
                    extra = json.loads(req.extra_config)
                    for k, v in extra.items():
                        toml_text += f"{k} = {json.dumps(v)}\n"
                except Exception:
                    raise HTTPException(400, "高级覆盖参数不是合法 JSON")
            _write_text_remote(s, f"{job_dir}/dataset.toml", dataset_toml)
            _write_text_remote(s, f"{job_dir}/config.toml", toml_text)
            script_py = f"{t8_repo_dir}/scripts/dev/anima_train_network.py"
            cmd_str = (
                f"cd {shlex.quote(t8_repo_dir)} && "
                f"HF_HOME={shlex.quote(ip['hf_cache'])} HF_ENDPOINT=https://hf-mirror.com PYTHONUTF8=1 PYTHONUNBUFFERED=1 "
                f"{shlex.quote(kpy)} {shlex.quote(script_py)} --config_file {shlex.quote(job_dir + '/config.toml')}"
            )
            config_file = f"{job_dir}/config.toml"
        else:
            arch = preset.get("arch") or ("moss_image" if kind == "moss" else "krea2")
            vae_path = req.vae_path or preset["vae_path"]
            te_path = req.te_path or preset["te_path"]
            model_kwargs = {"text_encoder_path": te_path, "vae_path": vae_path}
            if kind == "moss":
                model_kwargs["use_comfy_weights"] = False
                model_kwargs["uncond_skip_layers"] = [22]  # MOSS-Image Base 官方推荐配置
            cfg_obj = {
                "job": "extension",
                "config": {
                    "name": out_name,
                    "process": [{
                        "type": "sd_trainer",
                        "training_folder": output_dir,
                        "device": f"cuda:{req.gpu}",
                        "trigger_word": req.trigger_word or "",
                        "network": {"type": "lora", "linear": int(req.network_dim), "linear_alpha": int(req.network_alpha)},
                        "save": {"dtype": "bf16", "save_every": int(req.save_every), "max_step_saves_to_keep": 20,
                                 "save_format": "safetensors", "push_to_hub": False},
                        "datasets": [{
                            "folder_path": dataset_dir,
                            "default_caption": req.trigger_word or "",
                            "caption_ext": "txt", "caption_dropout_rate": 0.05,
                            "cache_latents_to_disk": True, "is_reg": False,
                            "network_weight": 10, "num_repeats": int(req.num_repeats),
                            "batch_size": int(req.batch_size), "resolution": [int(req.resolution)],
                            "flip_x": False, "flip_y": False,
                        }],
                        "train": {
                            "batch_size": int(req.batch_size), "gradient_accumulation": 1,
                            "steps": int(req.steps), "train_unet": True, "train_text_encoder": False,
                            "gradient_checkpointing": True, "noise_scheduler": "flowmatch",
                            "optimizer": "adamw8bit", "lr": float(req.lr),
                            "timestep_type": "linear", "content_or_style": "balanced", "loss_type": "mse",
                            "dtype": "bf16", "cache_text_embeddings": True, "unload_text_encoder": True,
                            "ema_config": {"use_ema": False},
                            "diff_output_preservation": False, "blank_prompt_preservation": False,
                            "skip_first_sample": True, "force_first_sample": False,
                            "disable_sampling": True, "sdp": True, "xformers": False,
                        },
                        "model": {
                            "arch": arch, "name_or_path": req.base_model,
                            "vae_path": vae_path, "te_name_or_path": te_path,
                            "quantize": bool(req.quantize), "qtype": "qfloat8", "quantize_te": bool(req.quantize),
                            "qtype_te": "qfloat8", "low_vram": bool(req.low_vram),
                            "layer_offloading": False, "compile": False,
                            "model_kwargs": model_kwargs,
                        },
                        "sample": {
                            "sampler": "flowmatch", "neg": "", "sample_every": 0, "sample_start_step": 0,
                            "sample_steps": 28, "guidance_scale": 1.0 if kind == "krea2" else 3.0, "width": int(req.resolution), "height": int(req.resolution),
                            "seed": int(req.seed), "walk_seed": True,
                            "samples": [{"prompt": req.trigger_word or "a photo", "width": int(req.resolution),
                                         "height": int(req.resolution), "seed": int(req.seed), "network_multiplier": 1.0}],
                        },
                    }],
                },
                "meta": {"name": "[name]", "version": "1.0"},
            }
            if req.extra_config.strip():
                try:
                    extra = json.loads(req.extra_config)
                    if isinstance(extra, dict):
                        cfg_obj["config"]["process"][0].update(extra)
                except Exception:
                    raise HTTPException(400, "高级覆盖参数不是合法 JSON")
            try:
                import yaml as _yaml_mod
                yaml_text = _yaml_mod.safe_dump(cfg_obj, allow_unicode=True, sort_keys=False)
            except ImportError:
                yaml_text = json.dumps(cfg_obj, ensure_ascii=False, indent=2)  # yaml 是 json 超集，Python yaml 可解析 JSON
            _write_text_remote(s, f"{job_dir}/config.yaml", yaml_text)
            hf_tok = ""
            _, hto, _ = _run(
                s,
                f"python3 -c \"import sqlite3,sys;c=sqlite3.connect(sys.argv[1]);r=c.execute('select value from Settings where key=?',('HF_TOKEN',)).fetchone();print((r[0] if r else '').strip())\" {shlex.quote(ip['aitk_dir'] + '/aitk_db.db')} 2>/dev/null || true",
                timeout=8,
            )
            ht_lines = [ln.strip() for ln in (hto or "").splitlines() if ln.strip().startswith("hf_")]
            if ht_lines:
                hf_tok = ht_lines[0]
            hf_tok_env = f"HF_TOKEN={shlex.quote(hf_tok)} " if hf_tok else ""
            cmd_str = (
                f"cd {shlex.quote(ip['aitk_dir'])} && "
                f"MODELS_PATH={shlex.quote(ip['aitk_models'])} HF_HOME={shlex.quote(ip['hf_cache'])} HF_ENDPOINT=https://hf-mirror.com "
                f"{hf_tok_env}PYTHONUNBUFFERED=1 "
                f"{shlex.quote(ip['aitk_venv_py'])} run.py {shlex.quote(job_dir + '/config.yaml')}"
            )
            config_file = f"{job_dir}/config.yaml"

        log_path = f"{ip['log_dir']}/train-{job_id}.log"
        run_sh = f"{job_dir}/run.sh"
        pid_file = f"{job_dir}/run.pid"
        run_sh_text = (
            "#!/bin/bash\n"
            f"echo $$ > {_sh(pid_file)}\n"
            f"{cmd_str}\n"
            "rc=$?\n"
            f"echo \"__TRAIN_EXIT_CODE=$rc\" >> {_sh(log_path)}\n"
        )
        _write_text_remote(s, run_sh, run_sh_text)
        _run(s, f"chmod +x {_sh(run_sh)}", timeout=10)
        _, out, _ = _run(s, f"setsid nohup bash {_sh(run_sh)} >> {_sh(log_path)} 2>&1 < /dev/null & echo $!", timeout=10)
        pid_str = out.strip().splitlines()[-1].strip() if out.strip() else ""
        pid = int(pid_str) if pid_str.isdigit() else 0

        jobs = _read_json_remote(s, ip["jobs_file"], [])
        if not isinstance(jobs, list):
            jobs = []
        job = {
            "job_id": job_id, "name": req.name.strip() or f"{preset['label'].split('·')[-1].strip()} {out_name}",
            "kind": kind, "danlu": preset["danlu"], "label": preset["label"],
            "pid": pid, "pid_file": pid_file, "started_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "config_path": config_file, "log_path": log_path, "output_dir": output_dir,
            "output_name": out_name, "base_model": req.base_model, "dataset_dir": dataset_dir,
            "steps": int(req.steps), "status": "running", "progress": "0%",
        }
        jobs.insert(0, job)
        _write_text_remote(s, ip["jobs_file"], json.dumps(jobs[:100], ensure_ascii=False, indent=2))
        add_log("训练", "启动训练任务", f"{job['name']} · 底模={req.base_model} · 数据集={dataset_dir} · 步数={req.steps} · 输出={output_dir} (PID {pid})", sid=sid, host=s.host)
        return {"ok": True, "job": job}

    @app.get("/api/trainer/{sid}/train/jobs")
    def trainer_train_jobs(sid: str):
        s = get_session(sid)
        return {"items": _collect_jobs(s, update=True)}

    @app.post("/api/trainer/{sid}/train/stop")
    def trainer_train_stop(sid: str, req: JobIdReq):
        s = get_session(sid)
        ip = _internal_paths(s)
        jobs = _read_json_remote(s, ip["jobs_file"], [])
        target = next((j for j in jobs if j.get("job_id") == req.job_id), None)
        if not target:
            raise HTTPException(404, "任务不存在")
        pid = int(target.get("pid") or 0)
        jid = target["job_id"]
        # 任务以 setsid 启动，PID 即进程组 PGID；按进程组停止可连同训练子进程一起结束，且不会误杀当前 SSH 命令
        stop_cmd = (
            f"if [ -f {_sh(target.get('pid_file') or '')} ]; then pid=$(cat {_sh(target['pid_file'])} 2>/dev/null); else pid={pid}; fi; "
            "case \"$pid\" in ''|*[!0-9]*) pid=" + str(pid) + ";; esac; "
            "kill -TERM -- -\"$pid\" 2>/dev/null; kill -TERM \"$pid\" 2>/dev/null; sleep 2; "
            "kill -KILL -- -\"$pid\" 2>/dev/null; kill -KILL \"$pid\" 2>/dev/null; true"
        )
        _run(s, stop_cmd, timeout=15)
        target["status"] = "stopped"
        _write_text_remote(s, ip["jobs_file"], json.dumps(jobs, ensure_ascii=False, indent=2))
        add_log("训练", "停止训练任务", f"{target.get('name', jid)} ({jid})", sid=sid, host=s.host)
        return {"ok": True}

    @app.get("/api/trainer/{sid}/train/log")
    def trainer_train_log(sid: str, path: str, lines: int = 160):
        s = get_session(sid)
        log_dir = _paths_config(s)["log_dir"]
        cfg_dir = _prof(s)["config_dir"]
        ok_pref = (path.startswith(log_dir + "/") or path.startswith(cfg_dir + "/")) and path.endswith((".log", ".txt"))
        if not ok_pref:
            raise HTTPException(400, "非法日志路径")
        _, out, _ = _run(s, f"tail -n {int(min(max(lines, 20), 600))} {_sh(path)} 2>/dev/null", timeout=15)
        clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", out).replace("\r", "\n")
        clean = re.sub(r"\n{3,}", "\n\n", clean)
        progress = _parse_progress(clean)
        return {"text": clean, "progress": progress}

    @app.get("/api/trainer/{sid}/logs/list")
    def trainer_logs_list(sid: str):
        s = get_session(sid)
        log_dir = _paths_config(s)["log_dir"]
        _, out, _ = _run(s, f"ls -t {_sh(log_dir)}/*.log 2>/dev/null | head -60", timeout=10)
        items = [{"path": x.strip(), "name": x.strip().rsplit("/", 1)[-1]} for x in out.splitlines() if x.strip()]
        return {"items": items}

    # ---------------- 训练产物输出 ----------------
    _outputs_cache: dict = {}
    _outputs_cache_lock = threading.Lock()
    _outputs_run_locks: dict = {}

    @app.get("/api/trainer/{sid}/outputs")
    def trainer_outputs(sid: str, log: int = 0, danlu: str = "", fresh: int = 0):
        cache_key = (sid, danlu or "")
        now = time.time()
        if not fresh:
            with _outputs_cache_lock:
                hit = _outputs_cache.get(cache_key)
                if hit and now - hit[0] < 8.0:
                    return hit[1]
        # 同一面板扫描串行化，避免重复点击/自动刷新叠加远端目录遍历
        with _outputs_cache_lock:
            rlock = _outputs_run_locks.setdefault(sid, threading.Lock())
        with rlock:
            if not fresh:
                with _outputs_cache_lock:
                    hit = _outputs_cache.get(cache_key)
                    if hit and time.time() - hit[0] < 8.0:
                        return hit[1]
            result = _compute_outputs(sid, log=log, danlu=danlu)
            with _outputs_cache_lock:
                _outputs_cache[cache_key] = (time.time(), result)
            return result

    def _compute_outputs(sid: str, log: int = 0, danlu: str = ""):
        s = get_session(sid)
        p = _paths_config(s)
        root = p["outputs_dir"]
        ip = _internal_paths(s)
        aitk_dir = ip["aitk_dir"]
        akiba_dir = ip["akiba_dir"]

        seeds = [{"dir": root, "label": "默认输出目录"}]
        danlu_dirs = []
        hub = _hub()
        reg = []
        if hub is not None:
            try:
                reg = hub.load_registry(s) or []
            except Exception:
                reg = []
        if danlu:
            target = next((e for e in reg if e.get("id") == danlu), None)
            if target is None and hub is not None:
                try:
                    target = hub.get_danlu(s, danlu)
                except Exception:
                    target = None
            if target:
                d0 = (target.get("dir") or "").rstrip("/")
                cand_dirs = [target.get("outputs_dir"), f"{d0}/output", f"{d0}/outputs"]
                danlu_dirs = [d for d in cand_dirs if d]
                for d in cand_dirs:
                    if d:
                        seeds.append({"dir": d, "label": target.get("name") or "丹炉输出"})
                root = target.get("outputs_dir") or root
            else:
                for d in (root, f"{aitk_dir}/output", f"{akiba_dir}/output"):
                    seeds.append({"dir": d, "label": "丹炉输出"})
        else:
            seeds.append({"dir": f"{aitk_dir}/output", "label": "AI Toolkit 丹炉"})
            seeds.append({"dir": f"{akiba_dir}/output", "label": "秋叶训练器"})
            for ent in reg:
                d0 = (ent.get("dir") or "").rstrip("/")
                lbl = ent.get("name") or "丹炉输出"
                kind = ent.get("kind") or ""
                if kind == "aitoolkit" and ent.get("id") == "aitoolkit":
                    lbl = "AI Toolkit 丹炉"
                elif kind == "akiba" and ent.get("id") == "akiba":
                    lbl = "秋叶训练器"
                for cand in (ent.get("outputs_dir"), f"{d0}/output", f"{d0}/outputs"):
                    if cand:
                        seeds.append({"dir": cand, "label": lbl})

        spec = {
            "default_root": root,
            "datasets_dir": p.get("datasets_dir") or "",
            "config_dir": ip["config_dir"],
            "aitk_dir": aitk_dir,
            "jobs_file": ip["jobs_file"],
            "seeds": seeds,
        }
        import base64
        b64 = base64.b64encode(json.dumps(spec, ensure_ascii=False).encode("utf-8")).decode("ascii")
        py = _OUTPUTS_SCAN_PY.replace("B64HERE", b64)
        script = "python3 - <<'PYEOF'\n" + py + "\nPYEOF\n"
        _, out, _ = _run(s, script, timeout=25)
        data = {}
        if "__OUTPUTS_JSON__" in out:
            try:
                data = json.loads(out.split("__OUTPUTS_JSON__", 1)[1].strip())
            except Exception:
                data = {}
        roots_detail = data.get("root_details") or []
        items = []
        for it in data.get("items") or []:
            try:
                sz, mt = int(it["size"]), int(it["mtime"])
                mtime = dt.datetime.fromtimestamp(mt).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                continue
            items.append({"name": it["name"], "path": it["path"], "size": sz,
                          "size_h": srv._human_bytes(sz), "mtime": mtime,
                          "dir": it["dir"], "source": it.get("source") or ""})
        if danlu and danlu_dirs:
            prefixes = tuple(d.rstrip("/") + "/" for d in danlu_dirs)
            items = [it for it in items if it["dir"].startswith(prefixes) or it["path"].startswith(prefixes)]
        roots_list = [x["dir"] for x in roots_detail]
        if log:
            add_log("训练", "查看训练结果", f"扫描 {len(roots_list)} 个输出目录（含各丹炉产物目录）找到 {len(items)} 个权重文件", sid=sid, host=s.host)
        return {"root": root, "roots": roots_list, "root_details": roots_detail, "items": items}

    _ALLOWED_MODEL_EXT = (".safetensors", ".pt", ".ckpt")

    @app.get("/api/trainer/{sid}/outputs/download")
    def trainer_output_download(sid: str, path: str):
        s = get_session(sid)
        if not path.lower().endswith(_ALLOWED_MODEL_EXT):
            raise HTTPException(400, "只允许下载模型权重文件（.safetensors/.pt/.ckpt）")
        sftp = s.open_sftp(timeout=30.0)
        try:
            attr = sftp.stat(path)
            size = int(attr.st_size or 0)
        except Exception as e:
            raise HTTPException(404, f"文件不存在或无法读取: {e}")
        finally:
            try:
                sftp.close()
            except Exception:
                pass
        add_log("训练", "下载训练产物", f"{path} ({srv._human_bytes(size)})", sid=sid, host=s.host)

        def gen():
            yield from srv.iter_remote_file_blocks(s, path, size, chunk_size=1024 * 1024, workers=4)

        fname = Path(path).name
        return StreamingResponse(gen(), media_type="application/octet-stream",
                                 headers=srv.download_headers(fname, size=size, disposition="attachment"))

    @app.post("/api/trainer/{sid}/outputs/download-zip")
    def trainer_outputs_download_zip(sid: str, req: BatchOutputDownloadReq):
        """把勾选的权重打包为 ZIP（存储模式不压缩，省 CPU）下载到浏览器，完成后自动删除本地临时文件。"""
        import tempfile
        import zipfile
        from fastapi.responses import FileResponse
        from starlette.background import BackgroundTask

        s = get_session(sid)
        paths = []
        seen = set()
        for p in req.paths[:30]:
            if not isinstance(p, str) or not p.lower().endswith(_ALLOWED_MODEL_EXT):
                raise HTTPException(400, f"不支持的文件类型：{p}")
            if p not in seen:
                seen.add(p)
                paths.append(p)
        if not paths:
            raise HTTPException(400, "请先勾选要下载的权重文件")

        fd, tmp_path = tempfile.mkstemp(prefix="sshwb_models_", suffix=".zip")
        os.close(fd)
        total_bytes = 0
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
                used_names = set()
                for p in paths:
                    sftp = s.open_sftp(timeout=30.0)
                    try:
                        attr = sftp.stat(p)
                        sz = int(attr.st_size or 0)
                    finally:
                        try:
                            sftp.close()
                        except Exception:
                            pass
                    if sz <= 0:
                        raise HTTPException(404, f"远端文件为空或不存在：{p}")
                    base_name = Path(p).name
                    arc = base_name
                    k = 2
                    while arc in used_names:
                        arc = f"{Path(base_name).stem}({k}){Path(base_name).suffix}"
                        k += 1
                    used_names.add(arc)
                    written = 0
                    with zf.open(arc, "w", force_zip64=True) as dst:
                        for block in srv.iter_remote_file_blocks(s, p, sz, chunk_size=1024 * 1024, workers=4):
                            dst.write(block)
                            written += len(block)
                    if written != sz:
                        raise IOError(f"文件读取不完整：{base_name}（{written}/{sz}）")
                    total_bytes += sz
            add_log("训练", "批量打包下载产物", f"{len(paths)} 个权重，共 {srv._human_bytes(total_bytes)}", sid=sid, host=s.host)
        except HTTPException:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        except Exception as e:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            add_log("训练", "批量打包下载失败", str(e), sid=sid, host=s.host, level="error", ok=False)
            raise HTTPException(500, f"打包下载失败：{e}")

        fname = f"weights_batch_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        return FileResponse(tmp_path, media_type="application/zip", filename=fname,
                            background=BackgroundTask(_safe_unlink, tmp_path))


# ----------------------------------------------------------------------------
# 任务进度与状态收集
# ----------------------------------------------------------------------------
def _parse_progress(text: str, total_steps: int = 0) -> dict:
    info = {"percent": "", "step": "", "loss": ""}
    # kohya / AI Toolkit 进度条可能因宽字符折行，先把连续空白压成空格再匹配
    flat = re.sub(r"\s+", " ", text)
    matches = list(re.finditer(r"(\d{1,3})%\|[^|]{0,90}\|\s*(\d+)\s*/\s*(\d+)", flat))
    if matches and total_steps > 0:
        pref = [m for m in matches if int(m.group(3)) == int(total_steps)]
        if pref:
            matches = pref
    if matches:
        m = matches[-1]
        info["percent"] = f"{m.group(1)}%"
        info["step"] = f"{m.group(2)}/{m.group(3)}"
    losses = re.findall(r"loss[=:]\s*([0-9]+\.?[0-9]*)", text)
    if losses:
        info["loss"] = losses[-1]
    if "__TRAIN_EXIT_CODE=" in text:
        m = re.findall(r"__TRAIN_EXIT_CODE=(\d+)", text)
        info["exit_code"] = m[-1] if m else "?"
    return info


_JOBS_CACHE: dict[str, tuple[float, list[dict]]] = {}
_JOBS_CACHE_LOCK = threading.Lock()
_JOBS_CACHE_TTL = 4.0
_OVERVIEW_CACHE: dict[str, tuple[float, dict]] = {}
_OVERVIEW_CACHE_LOCK = threading.Lock()
_OVERVIEW_CACHE_TTL = 5.0
_OVERVIEW_RUN_LOCK = threading.Lock()


def _collect_jobs(s, update: bool = True, pc: Optional[dict] = None) -> list[dict]:
    now = time.time()
    with _JOBS_CACHE_LOCK:
        hit = _JOBS_CACHE.get(s.sid)
        if hit and now - hit[0] < _JOBS_CACHE_TTL:
            return [dict(j) for j in hit[1]]
    jobs_file = f"{_prof(s)['config_dir']}/jobs.json"
    jobs = _read_json_remote(s, jobs_file, [])
    if not isinstance(jobs, list) or not jobs:
        with _JOBS_CACHE_LOCK:
            _JOBS_CACHE[s.sid] = (time.time(), [])
        return []
    active = [j for j in jobs[:30] if isinstance(j, dict)]
    # 一次 SSH 调用获取所有 pid 存活状态与日志尾部进度（仅活跃任务读取日志尾部，已结束任务只看进程/退出码）
    cmds = []
    for j in active[:15]:
        pid = int(j.get("pid") or 0)
        logp = shlex.quote(j.get("log_path", ""))
        raw_jid = str(j.get("job_id", ""))
        pf = j.get("pid_file") or ""
        if pf:
            pid_expr = f"$(cat {shlex.quote(pf)} 2>/dev/null || echo {pid})"
        else:
            pid_expr = str(pid)
        if j.get("status") not in ("done", "failed", "stopped"):
            cmds.append(
                f"echo 'JOB|{raw_jid}|'$(ps -p {pid_expr} -o stat= 2>/dev/null | head -1 | tr -d ' ')'|'; "
                f"tail -c 4000 {logp} 2>/dev/null | tail -n 40 | base64 -w 0; echo"
            )
        else:
            # 已结束任务只确认进程是否存活，不再每次轮询都拉取 60 行日志
            cmds.append(f"echo 'JOB|{raw_jid}|'$(ps -p {pid_expr} -o stat= 2>/dev/null | head -1 | tr -d ' ')'|'; echo")
    _, out, _ = _run(s, "\n".join(cmds), timeout=20)
    blocks = out.split("JOB|")
    changed = False
    state_map = {}
    for b in blocks[1:]:
        lines = b.splitlines()
        head = lines[0].split("|") if lines else []
        jid = head[0].strip() if head else ""
        import base64
        raw_tail = ""
        if len(lines) > 1:
            try:
                raw_tail = base64.b64decode(lines[1].strip()).decode("utf-8", "ignore")
            except Exception:
                pass
        clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw_tail).replace("\r", "\n")
        exp_steps = next((int(x.get("steps") or 0) for x in active if x.get("job_id") == jid), 0)
        prog = _parse_progress(clean, exp_steps)
        alive = bool(len(head) > 1 and head[1].strip() and not head[1].strip().startswith("Z"))
        # 退出码标记由 run.sh 在训练命令结束后最后写入，一旦出现即代表训练已结束
        if "exit_code" in prog:
            alive = False
        state_map[jid] = (alive, prog, clean)

    for j in active:
        jid = j.get("job_id")
        if jid not in state_map:
            continue
        alive, prog, clean = state_map[jid]
        old_status = j.get("status")
        if alive:
            j["status"] = "running"
            j["progress"] = prog.get("percent") or j.get("progress", "")
        else:
            if "exit_code" in prog:
                j["status"] = "done" if prog["exit_code"] == "0" else "failed"
            elif old_status in ("done", "failed", "stopped"):
                pass
            else:
                # 没有显式退出码但进程不在了：若日志有 traceback/error 视为失败，否则按完成处理
                j["status"] = "failed" if ("Traceback (most recent call last)" in clean or "CUDA out of memory" in clean) else "done"
            j["progress"] = "100%" if j["status"] == "done" else j.get("progress", "")
        if prog.get("loss"):
            j["loss"] = prog["loss"]
        if prog.get("step"):
            j["step"] = prog["step"]
        if j["status"] != old_status:
            changed = True

    # 重新按原始顺序保留其它历史任务
    merged = []
    by_id = {j["job_id"]: j for j in active if "job_id" in j}
    for j in jobs:
        if isinstance(j, dict) and j.get("job_id") in by_id:
            merged.append(by_id[j.get("job_id")])
    with _JOBS_CACHE_LOCK:
        _JOBS_CACHE[s.sid] = (time.time(), [dict(j) for j in merged])
    if update and (changed or merged != jobs[:len(merged)]):
        _write_text_remote(s, jobs_file, json.dumps(merged[:100], ensure_ascii=False, indent=2))
    return merged


# ----------------------------------------------------------------------------
# 远端脚本模板
# ----------------------------------------------------------------------------
_ICON_PNG_B64_CACHE: dict[str, str] | None = None


def _desktop_icon_pngs_b64() -> dict[str, str]:
    """纯 Python 绘制 128x128 透明底单色细线桌面图标（与网页 SVG 细线风格一致，免外部 PIL）。"""
    global _ICON_PNG_B64_CACHE
    if _ICON_PNG_B64_CACHE is not None:
        return _ICON_PNG_B64_CACHE
    import base64
    import math
    import struct
    import zlib

    kinds = ("aitk", "akiba", "custom", "train", "upload", "output", "logs",
             "model", "paths", "import", "hardware", "terminal")

    def build_one(kind: str) -> str:
        # 256x256 超采样掩码 -> 2x2 抗锯齿降到 128x128
        S = 256
        fg = (30, 41, 59)  # #1e293b 单色深灰蓝
        mask = bytearray(S * S)

        def dot(cx: float, cy: float, r: float):
            x0, x1 = max(0, int(cx - r) - 1), min(S, int(cx + r) + 2)
            y0, y1 = max(0, int(cy - r) - 1), min(S, int(cy + r) + 2)
            rr = r * r
            for yy in range(y0, y1):
                row = yy * S
                for xx in range(x0, x1):
                    if (xx + 0.5 - cx) ** 2 + (yy + 0.5 - cy) ** 2 <= rr:
                        mask[row + xx] = 255

        def line(x0, y0, x1, y1, w=15):
            dx, dy = x1 - x0, y1 - y0
            steps = max(1, int(math.hypot(dx, dy)))
            r = w / 2.0
            for i in range(steps + 1):
                t = i / steps
                dot(x0 + dx * t, y0 + dy * t, r)

        def poly(pts, w=15, closed=False):
            n = len(pts)
            lim = n if closed else n - 1
            for i in range(lim):
                x0, y0 = pts[i]
                x1, y1 = pts[(i + 1) % n]
                line(x0, y0, x1, y1, w)

        def ring(cx, cy, r, w=14):
            pts = [(cx + r * math.cos(2 * math.pi * i / 72), cy + r * math.sin(2 * math.pi * i / 72)) for i in range(72)]
            poly(pts, w, closed=True)

        if kind == "aitk":  # 烧瓶轮廓
            line(92, 38, 164, 38, 16)
            poly([(110, 38), (110, 90), (48, 196), (48, 206), (62, 218), (194, 218), (208, 206), (208, 196), (146, 90), (146, 38)], 15)
            line(80, 158, 176, 158, 13)
        elif kind == "akiba":  # 四角星芒轮廓
            poly([(128, 34), (156, 100), (222, 128), (156, 156), (128, 222), (100, 156), (34, 128), (100, 100)], 14, closed=True)
        elif kind == "train":  # 圆圈内播放三角
            ring(128, 128, 92, 14)
            poly([(108, 84), (108, 172), (176, 128)], 13, closed=True)
        elif kind == "upload":  # 上传箭头入托盘
            poly([(42, 148), (42, 208), (214, 208), (214, 148)], 15)
            line(128, 38, 128, 158, 15)
            poly([(78, 90), (128, 40), (178, 90)], 15)
        elif kind == "output":  # 下载箭头入托盘
            poly([(42, 148), (42, 208), (214, 208), (214, 148)], 15)
            line(128, 40, 128, 160, 15)
            poly([(78, 114), (128, 164), (178, 114)], 15)
        elif kind == "logs":  # 折角文档
            poly([(64, 32), (152, 32), (204, 84), (204, 224), (64, 224)], 14, closed=True)
            poly([(152, 32), (152, 84), (204, 84)], 14)
            line(92, 126, 172, 126, 12)
            line(92, 162, 172, 162, 12)
            line(92, 196, 148, 196, 12)
        elif kind == "model":  # 三层堆叠图层
            poly([(128, 38), (218, 84), (128, 130), (38, 84)], 13, closed=True)
            poly([(38, 132), (128, 178), (218, 132)], 13)
            poly([(38, 176), (128, 222), (218, 176)], 13)
        elif kind == "paths":  # 文件夹轮廓
            poly([(32, 62), (96, 62), (118, 86), (224, 86), (224, 210), (32, 210)], 14, closed=True)
        elif kind == "import":  # 导入箭头入竖线
            line(40, 124, 156, 124, 15)
            poly([(112, 82), (156, 124), (112, 166)], 15)
            line(196, 52, 196, 196, 16)
        elif kind == "hardware":  # 芯片
            poly([(64, 64), (192, 64), (192, 192), (64, 192)], 13, closed=True)
            poly([(102, 102), (154, 102), (154, 154), (102, 154)], 11, closed=True)
            for p in (86, 128, 170):
                line(p, 32, p, 64, 11)
                line(p, 192, p, 224, 11)
                line(32, p, 64, p, 11)
                line(192, p, 224, p, 11)
        elif kind == "terminal":  # 终端窗口 + 提示符
            poly([(28, 44), (228, 44), (228, 212), (28, 212)], 14, closed=True)
            poly([(66, 92), (106, 126), (66, 160)], 13)
            line(124, 162, 170, 162, 13)
        else:  # custom 显示器
            poly([(34, 44), (222, 44), (222, 174), (34, 174)], 14, closed=True)
            line(128, 174, 128, 214, 14)
            line(88, 214, 168, 214, 14)

        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

        raw = bytearray()
        for y in range(0, S, 2):
            raw.append(0)
            for x in range(0, S, 2):
                a = (mask[y * S + x] + mask[y * S + x + 1] + mask[(y + 1) * S + x] + mask[(y + 1) * S + x + 1]) // 4
                raw.extend((fg[0], fg[1], fg[2], a))
        ihdr = struct.pack(">IIBBBBB", 128, 128, 8, 6, 0, 0, 0)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"\xaeB\x60\x82")
        return base64.b64encode(png).decode()

    _ICON_PNG_B64_CACHE = {k: build_one(k) for k in kinds}
    return _ICON_PNG_B64_CACHE
