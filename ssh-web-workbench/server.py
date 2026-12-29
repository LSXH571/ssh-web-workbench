# -*- coding: utf-8 -*-
"""
SSH Web 工作台 —— 浏览器里的远程机器操作台
后端: FastAPI + Paramiko
功能:
  - SSH 密码/私钥登录, 多会话
  - WebSocket 终端 (xterm.js)
  - SFTP 文件管理 / 上传 / 下载 / 在线编辑
  - 右上角硬件配置详情 (CPU/内存/磁盘/GPU/系统)
  - 浏览器远程桌面 (noVNC, 通过 SSH 隧道转发远端 VNC)
  - 全量操作审计日志 + TXT/JSON/CSV 导出
"""
import asyncio
import csv
import datetime as dt
import io
import json
import os
import re
import secrets
import shlex
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import paramiko
from cryptography.fernet import Fernet, InvalidToken
from fastapi import (FastAPI, File, Form, HTTPException, Query, UploadFile,
                     WebSocket, WebSocketDisconnect)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

APP_ID = "ssh-web-workbench"
APP_VERSION = "1.0.1"  # 与 launcher.py 中的 APP_VERSION 保持一致

FROZEN = bool(getattr(sys, "frozen", False))
# 资源目录：前端静态文件所在位置。打包为 exe 后位于 PyInstaller 的 _MEIPASS 临时解包目录
RES_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
# 默认根目录：源码运行=项目目录；exe 运行=exe 所在目录（便携）
DEFAULT_HOME = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent

# 启动器通过环境变量传入可写的数据/日志目录；直接运行 server.py 时缺省落在项目目录
WEB_DIR = Path(os.environ.get("SSHWB_WEB_DIR") or (RES_DIR / "web")).resolve()
DATA_DIR = Path(os.environ.get("SSHWB_DATA_DIR") or (DEFAULT_HOME / "data"))
LOG_DIR = Path(os.environ.get("SSHWB_LOG_DIR") or (DEFAULT_HOME / "logs"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="SSH Web Workbench", version=APP_VERSION)

# 由启动器注册：收到 /api/shutdown 时回调，用于退出内嵌的后端进程
_STOP_CALLBACK = None


def set_stop_callback(cb):
    global _STOP_CALLBACK
    _STOP_CALLBACK = cb

# ----------------------------------------------------------------------------
# 审计日志
# ----------------------------------------------------------------------------
LOGS: list[dict] = []
LOG_LOCK = threading.Lock()
LOG_MAX = 5000


class EventBus:
    def __init__(self):
        self.clients: set[asyncio.Queue] = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.lock = threading.Lock()

    def attach_loop(self):
        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def add(self, q: asyncio.Queue):
        with self.lock:
            self.clients.add(q)

    def remove(self, q: asyncio.Queue):
        with self.lock:
            self.clients.discard(q)

    def publish(self, entry: dict):
        with self.lock:
            loop = self.loop
            clients = list(self.clients)
        if not loop or loop.is_closed():
            return
        for q in clients:
            def _put(queue=q, item=entry):
                try:
                    queue.put_nowait(item)
                except asyncio.QueueFull:
                    # 丢弃最旧的一条, 保证最新日志能送达
                    try:
                        queue.get_nowait()
                        queue.put_nowait(item)
                    except Exception:
                        pass
            try:
                loop.call_soon_threadsafe(_put)
            except Exception:
                pass


BUS = EventBus()
_log_seq = 0


def add_log(category: str, action: str, detail: str = "", sid: str = "",
            host: str = "", level: str = "info", ok: bool = True) -> dict:
    """记录一条操作日志, 落盘并广播给前端。"""
    global _log_seq
    now = dt.datetime.now()
    log_file = LOG_DIR / f"audit-{now.date().isoformat()}.jsonl"
    with LOG_LOCK:
        _log_seq += 1
        entry = {
            "id": _log_seq,
            "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
            "ts_ms": int(now.timestamp() * 1000),
            "category": category,
            "action": action,
            "detail": detail,
            "sid": sid,
            "host": host,
            "level": level,
            "ok": ok,
        }
        LOGS.append(entry)
        if len(LOGS) > LOG_MAX:
            del LOGS[: len(LOGS) - LOG_MAX]
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass
    BUS.publish(entry)
    return entry


# ----------------------------------------------------------------------------
# 已保存账户 (密码/私钥使用本机密钥加密后落盘到 data/accounts.json)
# ----------------------------------------------------------------------------
ACCOUNTS_FILE = DATA_DIR / "accounts.json"
SECRET_KEY_FILE = DATA_DIR / "secret.key"
ACCOUNTS_LOCK = threading.RLock()


def _fernet() -> Fernet:
    with ACCOUNTS_LOCK:
        if not SECRET_KEY_FILE.exists():
            key = Fernet.generate_key()
            SECRET_KEY_FILE.write_bytes(key)
            try:
                os.chmod(SECRET_KEY_FILE, 0o600)
            except Exception:
                pass
        return Fernet(SECRET_KEY_FILE.read_bytes().strip())


def _encrypt(value: str) -> str:
    if not value:
        return ""
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def _decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, Exception):
        return ""


def _load_accounts() -> list[dict]:
    with ACCOUNTS_LOCK:
        if not ACCOUNTS_FILE.exists():
            return []
        try:
            data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def _save_accounts(items: list[dict]):
    with ACCOUNTS_LOCK:
        tmp = ACCOUNTS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, ACCOUNTS_FILE)


def _public_account(a: dict) -> dict:
    return {
        "id": a.get("id", ""),
        "name": a.get("name") or f"{a.get('username', '')}@{a.get('host', '')}",
        "host": a.get("host", ""),
        "port": a.get("port", 22),
        "username": a.get("username", ""),
        "auth": "key" if a.get("key_enc") else ("password" if a.get("password_enc") else "none"),
        "has_password": bool(a.get("password_enc")),
        "has_key": bool(a.get("key_enc")),
        "remember_password": bool(a.get("remember_password", True)),
        "updated_at": a.get("updated_at", ""),
        "last_used": a.get("last_used", ""),
    }


def _find_account(account_id: str) -> Optional[dict]:
    for a in _load_accounts():
        if a.get("id") == account_id:
            return a
    return None


class AccountReq(BaseModel):
    id: Optional[str] = None
    name: Optional[str] = None
    host: str
    port: int = 22
    username: str
    password: Optional[str] = None  # None=保留原值, ""=清除, 非空=更新
    key: Optional[str] = None
    remember_password: bool = True


@app.get("/api/accounts")
def api_accounts_list():
    items = sorted(_load_accounts(), key=lambda a: a.get("last_used") or a.get("updated_at") or "", reverse=True)
    return {"items": [_public_account(a) for a in items]}


@app.post("/api/accounts")
def api_accounts_save(req: AccountReq):
    host = req.host.strip()
    username = req.username.strip()
    if not host or not username:
        raise HTTPException(400, "主机地址和用户名不能为空")
    port = int(req.port or 22)
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with ACCOUNTS_LOCK:
        items = _load_accounts()
        existing = None
        if req.id:
            existing = next((a for a in items if a.get("id") == req.id), None)
        if existing is None:
            existing = next((a for a in items if a.get("host") == host and int(a.get("port", 22)) == port
                             and a.get("username") == username), None)
        if existing is None:
            existing = {
                "id": secrets.token_hex(6),
                "name": req.name or f"{username}@{host}",
                "created_at": now,
                "last_used": "",
                "password_enc": "",
                "key_enc": "",
            }
            items.append(existing)

        existing["host"] = host
        existing["port"] = port
        existing["username"] = username
        if req.name is not None and req.name.strip():
            existing["name"] = req.name.strip()
        elif not existing.get("name"):
            existing["name"] = f"{username}@{host}"

        remember = bool(req.remember_password)
        existing["remember_password"] = remember
        if remember:
            if req.password is not None:
                if req.password == "":
                    existing.pop("password_enc", None)
                else:
                    existing["password_enc"] = _encrypt(req.password)
            if req.key is not None:
                if req.key == "":
                    existing.pop("key_enc", None)
                else:
                    existing["key_enc"] = _encrypt(req.key)
        else:
            existing.pop("password_enc", None)
            existing.pop("key_enc", None)
        existing["updated_at"] = now
        _save_accounts(items)
        pub = _public_account(existing)
    add_log("连接", "保存账户", f"{pub['username']}@{pub['host']}:{pub['port']}"
            + ("（已记住密码）" if pub["remember_password"] and (pub["has_password"] or pub["has_key"]) else ""),
            host=host)
    return {"ok": True, "account": pub}


@app.get("/api/accounts/{account_id}/secret")
def api_account_secret(account_id: str):
    acc = _find_account(account_id)
    if not acc:
        raise HTTPException(404, "账户不存在")
    return {
        "id": acc["id"],
        "password": _decrypt(acc.get("password_enc", "")),
        "key": _decrypt(acc.get("key_enc", "")),
    }


@app.delete("/api/accounts/{account_id}")
def api_account_delete(account_id: str):
    with ACCOUNTS_LOCK:
        items = _load_accounts()
        target = next((a for a in items if a.get("id") == account_id), None)
        if not target:
            raise HTTPException(404, "账户不存在")
        items = [a for a in items if a.get("id") != account_id]
        _save_accounts(items)
    add_log("连接", "删除已保存账户", f"{target.get('username')}@{target.get('host')}:{target.get('port')}",
            host=target.get("host", ""))
    return {"ok": True}


@app.post("/api/accounts/{account_id}/touch")
def api_account_touch(account_id: str):
    with ACCOUNTS_LOCK:
        items = _load_accounts()
        acc = next((a for a in items if a["id"] == account_id), None)
        if acc:
            acc["last_used"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _save_accounts(items)
    return {"ok": True}


# ----------------------------------------------------------------------------
# 运行环境自检（供启动器 --check 与前端「环境自检」共用）
# ----------------------------------------------------------------------------
REQUIRED_WEB_FILES = [
    "index.html",
    "css/style.css",
    "js/app.js",
    "vendor/xterm/xterm.js",
    "vendor/xterm/xterm.css",
    "vendor/xterm/addon-fit.js",
    "vendor/novnc/lib/rfb.js",
    "vendor/novnc/lib/websock.js",
    "vendor/novnc/lib/display.js",
]


def _dir_writable(path: Path) -> tuple[bool, str]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-test-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True, str(path)
    except Exception as e:  # noqa: BLE001
        return False, f"{path}: {e}"


def run_selfcheck() -> dict:
    """检查本机运行环境（不涉及远程机器），返回逐项结果。"""
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = ""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    # 1. 前端静态资源
    missing = [f for f in REQUIRED_WEB_FILES if not (WEB_DIR / f).is_file()]
    add("前端资源", not missing,
        f"目录 {WEB_DIR}，{len(REQUIRED_WEB_FILES)} 个关键文件齐全" if not missing
        else "缺少文件：" + "、".join(missing))

    # 2. 依赖模块
    try:
        import fastapi, uvicorn, paramiko, cryptography, multipart, websockets, yaml  # noqa: F401
        add("后端依赖", True, "fastapi / uvicorn / paramiko / cryptography / multipart / websockets / yaml 均可导入")
    except Exception as e:  # noqa: BLE001
        add("后端依赖", False, str(e))

    # 3. 数据目录可写
    ok, detail = _dir_writable(DATA_DIR)
    add("数据目录可写", ok, detail)

    # 4. 日志目录可写
    ok, detail = _dir_writable(LOG_DIR)
    add("日志目录可写", ok, detail)

    # 5. 账户凭据加解密
    try:
        token = _encrypt("自检口令-selfcheck-123")
        ok = bool(token) and _decrypt(token) == "自检口令-selfcheck-123"
        add("账户加密存储", ok, "Fernet 加解密正常" if ok else "加解密结果不一致")
    except Exception as e:  # noqa: BLE001
        add("账户加密存储", False, str(e))

    # 6. 已保存账户读取
    try:
        items = _load_accounts()
        bad = [a for a in items if not isinstance(a, dict) or not a.get("id")]
        add("已保存账户", not bad, f"共 {len(items)} 个账户" + (f"，其中 {len(bad)} 条损坏" if bad else ""))
    except Exception as e:  # noqa: BLE001
        add("已保存账户", False, str(e))

    # 7. 审计日志写权限
    try:
        log_file = LOG_DIR / f"audit-{dt.date.today().isoformat()}.jsonl"
        with open(log_file, "a", encoding="utf-8") as f:
            f.write("")
        add("审计日志写入", True, str(log_file))
    except Exception as e:  # noqa: BLE001
        add("审计日志写入", False, str(e))

    return {
        "ok": all(c["ok"] for c in checks),
        "app": APP_ID,
        "version": APP_VERSION,
        "frozen": FROZEN,
        "web_dir": str(WEB_DIR),
        "data_dir": str(DATA_DIR),
        "log_dir": str(LOG_DIR),
        "checked_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "checks": checks,
    }


@app.get("/api/selfcheck")
def api_selfcheck(log: int = 0):
    result = run_selfcheck()
    failed = [c["name"] for c in result["checks"] if not c["ok"]]
    if log:
        add_log("系统", "运行环境自检",
                "全部通过" if result["ok"] else "未通过项：" + "、".join(failed),
                level="info" if result["ok"] else "error", ok=result["ok"])
    return result


# ----------------------------------------------------------------------------
# SSH 会话
# ----------------------------------------------------------------------------
def tune_transport(t) -> None:
    """开启 SSH keepalive 并加大通道窗口/单包大小，降低大文件传输与端口转发的往返开销。"""
    if t is None:
        return
    try:
        t.set_keepalive(20)
        t._sshwb_keepalive = 20
    except Exception:
        pass
    try:
        # 4MB 窗口兼顾 SFTP 吞吐与单通道内存占用，避免多通道并发时内存膨胀
        t.default_window_size = 4 * 1024 * 1024
        t.default_max_packet_size = 65536
    except Exception:
        pass


class Session:
    def __init__(self, sid: str, host: str, port: int, username: str,
                 client: paramiko.SSHClient, password: Optional[str] = None, pkey=None):
        self.sid = sid
        self.host = host
        self.port = port
        self.username = username
        self.client = client
        self.password = password  # 仅内存保存, 用于 sudo 部署桌面环境与断线自动重连
        self.pkey = pkey
        # 锁规约（严禁违反）：s.lock 只用于内存字段读写（微秒级），绝不在其中执行网络 I/O、
        # 也不在其中获取 reconnect_lock；reconnect_lock 只在重连函数外层持有，且内部拿 s.lock 只做赋值。
        # 这样从根上杜绝 reconnect_lock -> s.lock 与 s.lock -> reconnect_lock 的 AB-BA 永久死锁。
        self.lock = threading.RLock()
        self.reconnect_lock = threading.Lock()
        # 单连接最多同时跑 4 个 exec 命令，给内嵌 WebUI 隧道 / 终端 / SFTP 留出通道余量（OpenSSH 默认 MaxSessions=10）
        self.cmd_sem = threading.BoundedSemaphore(4)
        self.epoch = 0
        self._sftp: Optional[paramiko.SFTPClient] = None
        self.term_channel: Optional[paramiko.Channel] = None
        self.created = time.time()
        self.desktop_port: Optional[int] = None
        self.last_reconnect = 0.0

    def is_alive(self) -> bool:
        try:
            t = self.client.get_transport()
            return bool(t is not None and t.is_active())
        except Exception:
            return False

    def sftp(self) -> paramiko.SFTPClient:
        """获取共享的轻量 SFTP 客户端（仅用于 stat/listdir 等小请求；大文件请用 open_sftp() 独立通道）。

        无锁读取快照 -> 锁外建通道（通道超时 25s）-> 微秒级加锁安装指针，杜绝锁内网络阻塞和锁顺序死锁。
        """
        cur = self._sftp
        if cur is not None:
            ch = cur.get_channel()
            if ch is not None and not ch.closed:
                try:
                    if ch.gettimeout() is None:
                        ch.settimeout(25.0)
                except Exception:
                    pass
                return cur
        client = self.client
        if not self.is_alive() and (self.password or self.pkey is not None):
            _reconnect_session(self)
        cand = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                client = self.client
                cand = client.open_sftp()
                try:
                    cand.get_channel().settimeout(25.0)
                except Exception:
                    pass
                break
            except Exception as e:  # noqa: BLE001
                last_exc = e
                cand = None
                if attempt == 0 and (self.password or self.pkey is not None):
                    _reconnect_session(self, expected_client=client)
                    continue
                break
        if cand is None:
            raise HTTPException(409, f"SFTP 通道不可用：{last_exc}")
        with self.lock:
            existing = self._sftp
            if existing is None or existing.get_channel() is None or existing.get_channel().closed:
                self._sftp = cand
                chosen = cand
            else:
                chosen = existing
        if chosen is not cand:
            try:
                cand.close()
            except Exception:
                pass
        return chosen

    def open_sftp(self, timeout: float = 30.0) -> paramiko.SFTPClient:
        """返回独立的 SFTP 客户端（调用方必须在 finally 中 close()），自带通道超时防永久阻塞。"""
        last_exc: Exception | None = None
        for attempt in range(2):
            client = self.client
            try:
                if not self.is_alive() and (self.password or self.pkey is not None):
                    _reconnect_session(self)
                    client = self.client
                sftp = client.open_sftp()
                try:
                    sftp.get_channel().settimeout(float(timeout))
                except Exception:
                    pass
                return sftp
            except Exception as e:  # noqa: BLE001
                last_exc = e
                if attempt == 0 and (self.password or self.pkey is not None):
                    try:
                        _reconnect_session(self, expected_client=client)
                        continue
                    except Exception as re_exc:  # noqa: BLE001
                        last_exc = re_exc
                break
        raise HTTPException(409, f"SFTP 连接失败：{last_exc}")

    def close(self):
        old_sftp = None
        with self.lock:
            old_sftp = self._sftp
            self._sftp = None
        try:
            if old_sftp:
                ch = old_sftp.get_channel()
                if ch is not None:
                    ch.settimeout(3.0)
                old_sftp.close()
        except Exception:
            pass
        try:
            if self.term_channel:
                self.term_channel.close()
        except Exception:
            pass
        try:
            self.client.close()
        except Exception:
            pass


def sftp_makedirs(sftp: paramiko.SFTPClient, path: str) -> None:
    """通过 SFTP 逐级创建远端目录（不依赖远端 shell 的 mkdir，目录已存在时安全跳过）。"""
    path = (path or "").replace("\\", "/").rstrip("/")
    if not path or path == "/":
        return
    cur = "/" if path.startswith("/") else ""
    for seg in [p for p in path.split("/") if p]:
        cur = (cur + "/" + seg) if cur else seg
        try:
            sftp.stat(cur)
        except OSError:
            try:
                sftp.mkdir(cur)
            except OSError:
                sftp.stat(cur)


SESSIONS: dict[str, Session] = {}
SESSIONS_LOCK = threading.Lock()


def _reconnect_session(s: Session, force: bool = False, expected_client=None) -> None:
    """单飞重建 SSH Transport：并发请求共享同一次重连，绝不互相关掉对方刚建好的连接。

    expected_client 传入调用失败时使用的 client：若期间已被其它线程换成新 client 且存活，直接复用。
    """
    with s.reconnect_lock:
        if expected_client is not None and s.client is not expected_client and s.is_alive():
            return
        if not force and s.is_alive():
            return
        if not s.password and s.pkey is None:
            raise HTTPException(409, "SSH 连接已断开（未保存密码无法自动重连），请重新登录")
        new_client = paramiko.SSHClient()
        new_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kw = dict(hostname=s.host, port=s.port, username=s.username,
                  timeout=12, banner_timeout=15, auth_timeout=15,
                  look_for_keys=False, allow_agent=False)
        if s.pkey is not None:
            kw["pkey"] = s.pkey
        else:
            kw["password"] = s.password
        try:
            new_client.connect(**kw)
        except Exception as e:
            try:
                new_client.close()
            except Exception:
                pass
            raise HTTPException(409, f"SSH 连接已断开，自动重连失败：{e}。请点击右上角「断开」后重新连接")
        tune_transport(new_client.get_transport())
        with s.lock:
            old_client = s.client
            old_sftp = s._sftp
            s.client = new_client
            s._sftp = None
            s.term_channel = None
            s.epoch += 1
        # 锁外关闭旧连接与旧 SFTP，避免 close 阻塞拖住 s.lock
        try:
            if old_sftp is not None:
                ch = old_sftp.get_channel()
                if ch is not None:
                    ch.settimeout(3.0)
                old_sftp.close()
        except Exception:
            pass
        try:
            old_client.close()
        except Exception:
            pass
        # 注意：端口转发器拥有各自独立的专用 SSH 连接，主控制连接重连不影响正在运行的 WebUI 隧道。
        s.last_reconnect = time.time()
        add_log("连接", "SSH 断线自动重连", f"{s.username}@{s.host}:{s.port}（keepalive 已开启）", sid=s.sid, host=s.host)


EXEC_OUTPUT_MAX = 32 * 1024 * 1024  # 单路输出上限 32MB，防止异常输出撑爆进程内存


def get_session(sid: str) -> Session:
    s = SESSIONS.get(sid)
    if not s:
        raise HTTPException(404, "会话不存在或已断开")
    if not s.is_alive():
        _reconnect_session(s, expected_client=s.client)
    return s


def exec_cmd(s: Session, cmd: str, timeout: int = 15, stdin_data: str = "") -> tuple[int, str, str]:
    """在远端执行命令（硬超时、stdout/stderr 同时排空防死锁、必关通道、并发闸门 + 单飞重连）。"""
    try:
        timeout_f = max(float(timeout), 1.0)
    except Exception:
        timeout_f = 15.0
    # 最多 4 条并发 exec 通道；超额请求最多等 20 秒后快速失败，避免无限堆积占满线程池
    if not s.cmd_sem.acquire(timeout=min(20.0, max(timeout_f, 5.0))):
        return -1, "", "远端命令并发繁忙，请稍后重试"
    try:
        if not s.is_alive():
            if not (s.password or s.pkey is not None):
                return -1, "", "SSH 连接已断开"
            try:
                _reconnect_session(s)
            except Exception as e:  # noqa: BLE001
                return -1, "", str(getattr(e, "detail", e))

        for attempt in range(2):
            client = s.client
            t = client.get_transport()
            if t is None or not t.is_active():
                if attempt == 0 and (s.password or s.pkey is not None):
                    try:
                        _reconnect_session(s, expected_client=client)
                        continue
                    except Exception as re_exc:  # noqa: BLE001
                        return -1, "", str(getattr(re_exc, "detail", re_exc))
                return -1, "", "SSH 传输通道已断开"

            chan = None
            try:
                chan = t.open_session(timeout=min(12.0, max(timeout_f, 3.0)))
                # 单次 recv/send 最多阻塞 1 秒，配合就绪检查与循环截止实现硬墙钟超时
                chan.settimeout(1.0)
                chan.exec_command(cmd)
                if stdin_data:
                    payload = stdin_data.encode("utf-8") if isinstance(stdin_data, str) else bytes(stdin_data)
                    sent = 0
                    stdin_deadline = time.monotonic() + min(timeout_f, 15.0)
                    while sent < len(payload):
                        if time.monotonic() > stdin_deadline or chan.closed:
                            raise socket.timeout("写入 stdin 超时")
                        try:
                            n = chan.send(payload[sent:])
                            sent += n if n else 0
                            if not n:
                                time.sleep(0.01)
                        except socket.timeout:
                            continue
                    try:
                        chan.shutdown_write()
                    except Exception:
                        pass

                out_buf = bytearray()
                err_buf = bytearray()
                start = time.monotonic()
                while True:
                    if time.monotonic() - start > timeout_f:
                        raise socket.timeout(f"远端命令超过 {int(timeout_f)}s 未结束，已关闭该通道")
                    got = False
                    while chan.recv_ready():
                        chunk = chan.recv(32768)
                        if not chunk:
                            break
                        got = True
                        if len(out_buf) < EXEC_OUTPUT_MAX:
                            out_buf.extend(chunk[: EXEC_OUTPUT_MAX - len(out_buf)])
                    while chan.recv_stderr_ready():
                        chunk = chan.recv_stderr(32768)
                        if not chunk:
                            break
                        got = True
                        if len(err_buf) < EXEC_OUTPUT_MAX:
                            err_buf.extend(chunk[: EXEC_OUTPUT_MAX - len(err_buf)])
                    if chan.exit_status_ready():
                        # 退出后把残余缓冲排空，避免丢掉最后几行
                        while chan.recv_ready():
                            c = chan.recv(32768)
                            if not c:
                                break
                            if len(out_buf) < EXEC_OUTPUT_MAX:
                                out_buf.extend(c[: EXEC_OUTPUT_MAX - len(out_buf)])
                        while chan.recv_stderr_ready():
                            c = chan.recv_stderr(32768)
                            if not c:
                                break
                            if len(err_buf) < EXEC_OUTPUT_MAX:
                                err_buf.extend(c[: EXEC_OUTPUT_MAX - len(err_buf)])
                        return int(chan.recv_exit_status()), out_buf.decode("utf-8", "ignore"), err_buf.decode("utf-8", "ignore")
                    if chan.closed:
                        code = int(chan.recv_exit_status()) if chan.exit_status_ready() else -1
                        return code, out_buf.decode("utf-8", "ignore"), err_buf.decode("utf-8", "ignore")
                    if not got:
                        time.sleep(0.01)
            except Exception as e:  # noqa: BLE001
                is_timeout = isinstance(e, socket.timeout) or "超过" in str(e) and "未结束" in str(e)
                # 只有传输确实断开才重连；MaxSessions 受限、命令超时等绝不大动干戈重建整条连接
                if attempt == 0 and not is_timeout and not s.is_alive() and (s.password or s.pkey is not None):
                    try:
                        _reconnect_session(s, expected_client=client)
                        continue
                    except Exception as re_exc:  # noqa: BLE001
                        return -1, "", str(getattr(re_exc, "detail", re_exc))
                return -1, "", str(e)
            finally:
                if chan is not None:
                    try:
                        chan.close()
                    except Exception:
                        pass
        return -1, "", "exec_cmd 重试耗尽"
    finally:
        s.cmd_sem.release()


def exec_sudo(s: Session, cmd: str, timeout: int = 900) -> tuple[int, str, str]:
    """以 root 执行: 已 root 直接跑, 否则用密码走 sudo -S。"""
    code, out, _ = exec_cmd(s, "id -u", timeout=8)
    if code == 0 and out.strip() == "0":
        return exec_cmd(s, cmd, timeout=timeout)
    if not s.password:
        return -1, "", "需要密码才能执行 sudo"
    wrapped = f"sudo -S -p '' bash -lc {shlex.quote(cmd)}"
    return exec_cmd(s, wrapped, timeout=timeout, stdin_data=s.password + "\n")


# ----------------------------------------------------------------------------
# 请求模型
# ----------------------------------------------------------------------------
class ConnectReq(BaseModel):
    host: Optional[str] = None
    port: Optional[int] = None  # 未传时使用已保存账户的端口，再退回 22
    username: Optional[str] = None
    password: Optional[str] = None
    key: Optional[str] = None  # 私钥内容 (可选, 优先于密码)
    account_id: Optional[str] = None  # 使用已保存账户时传入, 未填密码则读取已保存凭据


@app.post("/api/connect")
def api_connect(req: ConnectReq):
    account = _find_account(req.account_id) if req.account_id else None
    host = (req.host or (account or {}).get("host") or "").strip()
    username = (req.username or (account or {}).get("username") or "").strip()
    port = req.port or (account or {}).get("port") or 22
    port = int(port)
    password = req.password
    key = req.key
    if account:
        # 前端未传密码/私钥时, 从已保存的加密凭据中读取
        if not password and not key:
            password = _decrypt(account.get("password_enc", "")) or None
            key = _decrypt(account.get("key_enc", "")) or None
    if not host or not username:
        raise HTTPException(400, "主机地址和用户名不能为空")
    if not password and not key:
        raise HTTPException(400, "请填写密码或粘贴私钥；已保存的账户未记住密码时也需要重新输入")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kwargs = dict(
        hostname=host, port=port, username=username,
        timeout=12, banner_timeout=15, auth_timeout=15,
        look_for_keys=False, allow_agent=False,
    )
    if key:
        try:
            pkey = paramiko.RSAKey.from_private_key(io.StringIO(key))
        except Exception:
            try:
                pkey = paramiko.Ed25519Key.from_private_key(io.StringIO(key))
            except Exception:
                try:
                    pkey = paramiko.ECDSAKey.from_private_key(io.StringIO(key))
                except Exception as e:
                    add_log("连接", "SSH 连接失败", f"{username}@{host}:{port} 私钥无法解析: {e}",
                            host=host, level="error", ok=False)
                    raise HTTPException(400, "私钥格式无法识别")
        connect_kwargs["pkey"] = pkey
    else:
        connect_kwargs["password"] = password

    try:
        client.connect(**connect_kwargs)
        tune_transport(client.get_transport())
    except paramiko.AuthenticationException:
        add_log("连接", "SSH 连接失败", f"{username}@{host}:{port} 认证失败",
                host=host, level="error", ok=False)
        raise HTTPException(401, "认证失败: 用户名、密码或私钥不正确")
    except Exception as e:
        add_log("连接", "SSH 连接失败", f"{username}@{host}:{port} {e}",
                host=host, level="error", ok=False)
        raise HTTPException(502, f"无法连接: {e}")

    sid = secrets.token_hex(8)
    s = Session(sid, host, port, username, client, password, pkey=connect_kwargs.get("pkey"))
    with SESSIONS_LOCK:
        SESSIONS[sid] = s
    add_log("连接", "SSH 连接成功", f"{s.username}@{s.host}:{s.port}", sid=sid, host=s.host)
    # 更新已保存账户的最近使用时间
    try:
        if account:
            api_account_touch(account["id"])
        else:
            matched = next((a for a in _load_accounts() if a.get("host") == host
                            and int(a.get("port", 22)) == port and a.get("username") == username), None)
            if matched:
                api_account_touch(matched["id"])
    except Exception:
        pass
    # 后台自动探测机器系统/发行版/家目录/数据盘/桌面/训练器，并自动同步数据集根目录
    def _bootstrap_machine_profile(sid_inner: str):
        try:
            import time as _t
            import machine_profile as _mp
            _t.sleep(0.5)
            ss = get_session(sid_inner)
            prof = _mp.get_profile(ss, force=True, server_module=sys.modules[__name__])
            add_log("系统", "自动适配远端机器",
                    f"{prof.get('os_name', '')} · 用户 {prof.get('user', '')} · 家目录 {prof.get('home', '')} · 数据目录 {prof.get('datasets_dir', '')}",
                    sid=sid_inner, host=s.host)
            try:
                import danlu_hub as _hub
                _hub.sync_datasets_to_danlus(ss)
            except Exception:
                pass
        except Exception as _e:
            add_log("系统", "机器自动适配失败", str(_e)[:200], sid=sid_inner, host=s.host, level="warn", ok=False)
    threading.Thread(target=_bootstrap_machine_profile, args=(sid,), daemon=True).start()
    return {"sid": sid, "host": s.host, "port": s.port, "username": s.username,
            "account_id": account["id"] if account else None}


@app.post("/api/disconnect/{sid}")
def api_disconnect(sid: str):
    s = SESSIONS.pop(sid, None)
    if s:
        # 关闭该会话的终端通道
        try:
            if s.term_channel:
                s.term_channel.close()
        except Exception:
            pass
        try:
            import trainer as _trainer_mod
            _trainer_mod.cleanup_session(sid)
        except Exception:
            pass
        s.close()
        add_log("连接", "断开 SSH 连接", f"{s.username}@{s.host}:{s.port}", sid=sid, host=s.host)
    return {"ok": True}


@app.get("/api/session/{sid}")
def api_session_info(sid: str):
    s = get_session(sid)
    return {"sid": s.sid, "host": s.host, "port": s.port, "username": s.username,
            "created": int(s.created), "desktop_port": s.desktop_port}


@app.post("/api/shutdown")
def api_shutdown():
    """退出由启动器托管的本地后端（exe 启动器关闭自身）。"""
    cb = _STOP_CALLBACK
    add_log("系统", "退出本地服务", "由用户在页面触发")
    if not cb:
        return {"ok": False, "message": "当前后端不是由启动器托管的，请在启动器窗口或终端中关闭"}
    threading.Timer(0.4, cb).start()
    return {"ok": True, "message": "本地服务正在退出，可关闭本页面"}


# ----------------------------------------------------------------------------
# 硬件配置详情
# ----------------------------------------------------------------------------
def _human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} PB"


@app.get("/api/system/{sid}")
def api_system(sid: str, log: int = 0):
    s = get_session(sid)
    info: dict = {"host": s.host, "collected_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    # 合并为单条远端脚本执行，避免一次打开 16 个 SSH 通道
    batch_script = (
        'echo "=== HOST ==="; hostname 2>/dev/null || uname -n; '
        'echo "=== OS ==="; grep -E "^(PRETTY_NAME|VERSION_ID)=" /etc/os-release 2>/dev/null | head -4; '
        'echo "=== UNAME ==="; uname -srm 2>/dev/null; '
        'echo "=== ARCH ==="; uname -m; '
        'echo "=== CPU ==="; M=$(LANG=C lscpu 2>/dev/null | awk -F: \'/Model name/{gsub(/^ +/,"",$2);print $2;exit}\'); '
        '[ -z "$M" ] && M=$(awk -F: \'/model name/{gsub(/^ +/,"",$2);print $2;exit}\' /proc/cpuinfo 2>/dev/null); echo "$M"; '
        'nproc 2>/dev/null; cat /proc/loadavg 2>/dev/null; '
        'echo "=== MEM ==="; free -b 2>/dev/null | awk \'NR==2{print $2" "$3" "$7}\'; '
        'echo "=== DISK ==="; df -B1 -P -x tmpfs -x devtmpfs -x overlay -x squashfs 2>/dev/null; '
        'echo "=== GPU ==="; nvidia-smi --query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu --format=csv,noheader,nounits 2>/dev/null || true; '
        'echo "=== GPU_LSP ==="; lspci 2>/dev/null | grep -Ei "vga|3d|display" | head -4 || true; '
        'echo "=== IP ==="; (hostname -I 2>/dev/null || ip -4 -o addr show 2>/dev/null | awk \'{print $4}\') | tr "\\n" " "; echo; '
        'echo "=== UPTIME ==="; uptime -p 2>/dev/null || cut -d" " -f1 /proc/uptime 2>/dev/null; '
        'echo "=== WHO ==="; whoami 2>/dev/null || true'
    )
    _, raw, _ = exec_cmd(s, batch_script, timeout=25)
    sections: dict[str, list[str]] = {}
    cur_sec = ""
    for ln in raw.splitlines():
        if ln.startswith("=== ") and ln.endswith("==="):
            cur_sec = ln.strip("= ").strip()
            sections[cur_sec] = []
        elif cur_sec and ln.strip():
            sections[cur_sec].append(ln.strip())

    def first(key: str) -> str:
        vals = sections.get(key) or []
        return vals[0] if vals else ""

    info["hostname"] = first("HOST")
    pretty = ""
    for line in sections.get("OS") or []:
        if line.startswith("PRETTY_NAME="):
            pretty = line.split("=", 1)[1].strip().strip('"')
    uname = first("UNAME")
    info["os"] = pretty or uname or "Unknown"
    info["kernel"] = uname
    info["arch"] = first("ARCH")
    cpu_lines = sections.get("CPU") or []
    info["cpu_model"] = (cpu_lines[0] if cpu_lines else "") or "Unknown"
    info["cpu_cores"] = int(cpu_lines[1]) if len(cpu_lines) > 1 and cpu_lines[1].isdigit() else 0
    parts = cpu_lines[2].split() if len(cpu_lines) > 2 else []
    try:
        info["load"] = [float(x) for x in parts[:3]] if len(parts) >= 3 else []
    except ValueError:
        info["load"] = []

    mp = first("MEM").split()
    if len(mp) >= 2 and mp[0].isdigit() and mp[1].isdigit():
        total = int(mp[0]); used = int(mp[1])
        avail = int(mp[2]) if len(mp) > 2 and mp[2].isdigit() else max(total - used, 0)
        info["memory"] = {"total": total, "used": used, "available": avail,
                          "total_h": _human_bytes(total), "used_h": _human_bytes(used),
                          "available_h": _human_bytes(avail),
                          "percent": round(used / total * 100, 1) if total else 0}

    disks = []
    for line in (sections.get("DISK") or [])[1:]:
        cols = line.split()
        if len(cols) >= 6 and cols[1].isdigit() and cols[2].isdigit():
            total = int(cols[1]); used = int(cols[2]); avail = int(cols[3])
            disks.append({"filesystem": cols[0], "mount": " ".join(cols[5:]),
                          "total": total, "used": used, "available": avail,
                          "total_h": _human_bytes(total), "used_h": _human_bytes(used),
                          "percent": round(used / total * 100, 1) if total else 0})
    info["disks"] = disks

    gpus = []
    for line in sections.get("GPU") or []:
        cols = [c.strip() for c in line.split(",")]
        if len(cols) >= 5 and cols[0]:
            gpus.append({"name": cols[0], "mem_total": cols[1] + " MB", "mem_used": cols[2] + " MB",
                         "util": cols[3] + " %", "temp": cols[4] + " °C"})
    if not gpus:
        gpus = [{"name": x.split(": ", 1)[-1], "mem_total": "-", "mem_used": "-", "util": "-", "temp": "-"}
                for x in (sections.get("GPU_LSP") or []) if x.strip()]
    info["gpus"] = gpus

    ip_txt = " ".join(sections.get("IP") or [])
    info["ips"] = [x.split("/")[0] for x in ip_txt.split() if x.strip()][:6]
    info["uptime"] = first("UPTIME")
    info["login_user"] = first("WHO") or s.username

    if log:
        add_log("系统", "查看配置详情", f"{s.host} 硬件/系统信息", sid=sid, host=s.host)
    return info


# ----------------------------------------------------------------------------
# 终端 WebSocket
# ----------------------------------------------------------------------------
@app.websocket("/ws/term/{sid}")
async def ws_term(ws: WebSocket, sid: str, cols: int = 100, rows: int = 30):
    await ws.accept()
    s = SESSIONS.get(sid)
    if not s:
        await ws.send_json({"type": "error", "message": "会话不存在"})
        await ws.close()
        return
    try:
        if not s.is_alive() and (s.password or s.pkey is not None):
            _reconnect_session(s)
        chan = s.client.get_transport().open_session()
        chan.get_pty(term="xterm-256color", width=cols, height=rows)
        chan.invoke_shell()
    except Exception as e:
        await ws.send_json({"type": "error", "message": f"打开终端失败: {e}"})
        await ws.close()
        return

    s.term_channel = chan
    add_log("终端", "打开终端会话", f"pty {cols}x{rows}", sid=sid, host=s.host)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=2000)

    def push(item):
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def reader():
        try:
            while True:
                data = chan.recv(8192)
                if not data:
                    break
                try:
                    loop.call_soon_threadsafe(push, data)
                except RuntimeError:
                    break
        except Exception:
            pass
        finally:
            try:
                loop.call_soon_threadsafe(push, None)
            except Exception:
                pass

    threading.Thread(target=reader, daemon=True).start()

    line_buf = {"text": ""}

    def feed_line(text: str):
        """把用户输入积累成命令行, 回车时写入审计日志。"""
        for ch in text:
            if ch in ("\r", "\n"):
                cmd = line_buf["text"].strip()
                line_buf["text"] = ""
                if cmd:
                    add_log("终端", "执行命令", cmd[:500], sid=sid, host=s.host)
            elif ch == "\x7f":
                line_buf["text"] = line_buf["text"][:-1]
            elif ch == "\x03":
                line_buf["text"] = ""
            elif ch == "\x15":
                line_buf["text"] = ""
            elif ch.isprintable() or ch == "\t":
                if len(line_buf["text"]) < 1000:
                    line_buf["text"] += ch

    async def pump_output():
        try:
            while True:
                data = await queue.get()
                if data is None:
                    break
                await ws.send_bytes(data)
        except Exception:
            pass
        try:
            await ws.close()
        except Exception:
            pass

    out_task = asyncio.create_task(pump_output())
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("text") is not None:
                try:
                    payload = json.loads(msg["text"])
                except Exception:
                    continue
                if payload.get("type") == "input":
                    data = payload.get("data", "")
                    feed_line(data)
                    chan.sendall(data)
                elif payload.get("type") == "resize":
                    try:
                        chan.resize_pty(width=int(payload.get("cols", 100)), height=int(payload.get("rows", 30)))
                    except Exception:
                        pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        out_task.cancel()
        try:
            chan.close()
        except Exception:
            pass
        if s.term_channel is chan:
            s.term_channel = None
        add_log("终端", "关闭终端会话", "", sid=sid, host=s.host)


# ----------------------------------------------------------------------------
# 文件管理 (SFTP)
# ----------------------------------------------------------------------------
def _entry_dict(path: str, attr) -> dict:
    import stat as st
    is_dir = st.S_ISDIR(attr.st_mode)
    return {
        "name": attr.filename,
        "path": path,
        "is_dir": is_dir,
        "is_link": st.S_ISLNK(attr.st_mode),
        "size": attr.st_size or 0,
        "size_h": "-" if is_dir else _human_bytes(attr.st_size or 0),
        "mtime": dt.datetime.fromtimestamp(attr.st_mtime).strftime("%Y-%m-%d %H:%M:%S") if attr.st_mtime else "",
        "mode": oct(attr.st_mode & 0o777),
    }


@app.get("/api/files/{sid}/list")
def api_files_list(sid: str, path: str = ".", log: int = 0):
    s = get_session(sid)
    try:
        sftp = s.sftp()
        real = sftp.normalize(path or ".")
        attrs = sftp.listdir_attr(real)
        entries = [_entry_dict(f"{real.rstrip('/')}/{a.filename}", a) for a in attrs]
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        parent = real.rsplit("/", 1)[0] or "/"
        if log:
            add_log("文件", "打开目录", f"{real}（{len(entries)} 项）", sid=sid, host=s.host)
        return {"path": real, "parent": parent, "entries": entries}
    except FileNotFoundError:
        raise HTTPException(404, f"目录不存在: {path}")
    except Exception as e:
        raise HTTPException(500, f"读取目录失败: {e}")


class PathReq(BaseModel):
    path: str


class RenameReq(BaseModel):
    old: str
    new: str


class DeleteReq(BaseModel):
    paths: list[str]


@app.post("/api/files/{sid}/mkdir")
def api_files_mkdir(sid: str, req: PathReq):
    s = get_session(sid)
    try:
        s.sftp().mkdir(req.path)
        add_log("文件", "新建文件夹", req.path, sid=sid, host=s.host)
        return {"ok": True}
    except Exception as e:
        add_log("文件", "新建文件夹失败", f"{req.path}: {e}", sid=sid, host=s.host, level="error", ok=False)
        raise HTTPException(500, str(e))


@app.post("/api/files/{sid}/rename")
def api_files_rename(sid: str, req: RenameReq):
    s = get_session(sid)
    try:
        s.sftp().rename(req.old, req.new)
        add_log("文件", "重命名", f"{req.old} -> {req.new}", sid=sid, host=s.host)
        return {"ok": True}
    except Exception as e:
        add_log("文件", "重命名失败", f"{req.old}: {e}", sid=sid, host=s.host, level="error", ok=False)
        raise HTTPException(500, str(e))


def _rm_tree(sftp: paramiko.SFTPClient, path: str):
    import stat as st
    try:
        attr = sftp.lstat(path)
    except IOError:
        return
    if st.S_ISDIR(attr.st_mode):
        for a in sftp.listdir_attr(path):
            _rm_tree(sftp, f"{path.rstrip('/')}/{a.filename}")
        sftp.rmdir(path)
    else:
        sftp.remove(path)


@app.post("/api/files/{sid}/delete")
def api_files_delete(sid: str, req: DeleteReq):
    s = get_session(sid)
    for p in req.paths:
        try:
            _rm_tree(s.sftp(), p)
            add_log("文件", "删除", p, sid=sid, host=s.host)
        except Exception as e:
            add_log("文件", "删除失败", f"{p}: {e}", sid=sid, host=s.host, level="error", ok=False)
            raise HTTPException(500, f"删除 {p} 失败: {e}")
    return {"ok": True}


@app.post("/api/files/{sid}/upload")
def api_files_upload(sid: str, path: str = Form("."), files: list[UploadFile] = File(...)):
    s = get_session(sid)
    saved = []
    # 大文件上传使用独立 SFTP 通道，避免长时间占用控制面共享通道
    sftp = s.open_sftp(timeout=60.0)
    try:
        base = sftp.normalize(path or ".")
        for f in files:
            name = os.path.basename(f.filename or "upload.bin")
            remote = f"{base.rstrip('/')}/{name}"
            f.file.seek(0)
            with sftp.open(remote, "wb") as rf:
                rf.set_pipelined(True)
                while True:
                    chunk = f.file.read(262144)
                    if not chunk:
                        break
                    rf.write(chunk)
            size = f.file.tell() if hasattr(f.file, "tell") else None
            saved.append(remote)
            add_log("文件", "上传文件", f"{remote} ({_human_bytes(size or 0)})", sid=sid, host=s.host)
        return {"ok": True, "saved": saved}
    except Exception as e:
        add_log("文件", "上传失败", f"{path}: {e}", sid=sid, host=s.host, level="error", ok=False)
        raise HTTPException(500, f"上传失败: {e}")
    finally:
        try:
            sftp.close()
        except Exception:
            pass


def download_headers(filename: str, size: Optional[int] = None, disposition: str = "attachment") -> dict:
    """RFC 6266 / RFC 5987 下载响应头：ASCII 兜底名 + UTF-8 filename*，中文文件名不会触发 latin-1 编码崩溃。"""
    import re as _re
    base = (filename or "download.bin").replace("\\", "/").rsplit("/", 1)[-1] or "download.bin"
    ascii_name = _re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "file.bin"
    if len(ascii_name) > 120:
        stem, dot, ext = ascii_name.rpartition(".")
        ascii_name = (stem[:80] if stem else "file") + (dot + ext[:20] if dot else "")
    disp = disposition if disposition in ("attachment", "inline") else "attachment"
    headers = {
        "Content-Disposition": f"{disp}; filename=\"{ascii_name}\"; filename*=UTF-8''{param_quote(base, safe='')}",
        "Cache-Control": "no-store",
    }
    if size is not None and int(size) >= 0:
        headers["Content-Length"] = str(int(size))
    return headers


@app.get("/api/files/{sid}/download")
def api_files_download(sid: str, path: str, log: int = 1, preview: int = 0):
    s = get_session(sid)
    # 独立 SFTP 通道下载：不挤占配置/轮询用的共享通道，且通道超时 30s 防永久阻塞
    sftp = s.open_sftp(timeout=30.0)
    try:
        attr = sftp.stat(path)
        size = int(attr.st_size or 0)
        size_h = _human_bytes(size)
        if preview:
            add_log("文件", "打开预览", f"{path} ({size_h})", sid=sid, host=s.host)
        elif log:
            add_log("文件", "下载文件", f"{path} ({size_h})", sid=sid, host=s.host)
    except Exception as e:
        try:
            sftp.close()
        except Exception:
            pass
        add_log("文件", "下载失败", f"{path}: {e}", sid=sid, host=s.host, level="error", ok=False)
        raise HTTPException(404, f"文件不存在: {e}")

    filename = os.path.basename(path)
    try:
        sftp.close()
    except Exception:
        pass

    def gen():
        yield from iter_remote_file_blocks(s, path, size, chunk_size=1024 * 1024, workers=4)

    import mimetypes
    media = (mimetypes.guess_type(filename)[0] or "application/octet-stream") if preview else "application/octet-stream"
    return StreamingResponse(gen(), media_type=media,
                             headers=download_headers(filename, size=size, disposition="inline" if preview else "attachment"))


def iter_remote_file_blocks(s: Session, path: str, size: int, chunk_size: int = 1024 * 1024, workers: int = 4):
    """按块并行读取远端文件、严格按偏移顺序产出。

    - 独立 SFTP 通道，不占用控制面共享 SFTP；
    - 滑动窗口最多 workers 个块在飞，内存占用最多 ~4MB；
    - 不使用 Paramiko prefetch（其后退线程在关闭后仍会继续发请求）；
    - 通道超时 30s，生成器退出时必关闭所有句柄与通道。
    """
    import concurrent.futures as cf
    if size <= 0:
        return
    nblocks = (size + chunk_size - 1) // chunk_size
    nw = max(1, min(int(workers), nblocks, 4))
    sftps: list = []
    handles: list = []
    locks = [threading.Lock() for _ in range(nw)]
    executor = None

    def read_block(slot: int, idx: int) -> bytes:
        start = idx * chunk_size
        end = min(size, start + chunk_size)
        with locks[slot]:
            h = handles[slot]
            h.seek(start)
            buf = bytearray()
            while len(buf) < (end - start):
                chunk = h.read(end - start - len(buf))
                if not chunk:
                    raise IOError(f"远端文件读取中断（已读 {len(buf)}/{end - start} 字节）")
                buf.extend(chunk)
            return bytes(buf)

    try:
        for _ in range(nw):
            cl = s.open_sftp(timeout=30.0)
            sftps.append(cl)
            handles.append(cl.open(path, "rb"))
        executor = cf.ThreadPoolExecutor(max_workers=nw, thread_name_prefix="dl-chunk")
        pending: dict[int, object] = {}
        next_submit = 0
        next_yield = 0
        for slot in range(nw):
            if next_submit < nblocks:
                pending[next_submit] = executor.submit(read_block, slot, next_submit)
                next_submit += 1
        while next_yield < nblocks:
            fut = pending.pop(next_yield)
            data = fut.result()  # 若超时或断线在此抛出异常，终止流而非静默截断
            # 为刚释放的槽位补交下一个块（按模循环复用句柄，配锁保证互斥）
            slot = next_yield % nw
            if next_submit < nblocks:
                pending[next_submit] = executor.submit(read_block, slot, next_submit)
                next_submit += 1
            next_yield += 1
            yield data
    finally:
        if executor is not None:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        for h in handles:
            try:
                h.close()
            except Exception:
                pass
        for cl in sftps:
            try:
                cl.close()
            except Exception:
                pass


def param_quote(name: str, safe: str = "/") -> str:
    from urllib.parse import quote
    return quote(name, safe=safe)


@app.get("/api/files/{sid}/read")
def api_files_read(sid: str, path: str, log: int = 0):
    s = get_session(sid)
    try:
        sftp = s.sftp()
        attr = sftp.stat(path)
        if (attr.st_size or 0) > 2 * 1024 * 1024:
            raise HTTPException(400, "文件超过 2MB, 不适合在线编辑")
        with sftp.open(path, "rb") as rf:
            data = rf.read()
        if log:
            add_log("文件", "打开编辑", path, sid=sid, host=s.host)
        return {"path": path, "content": data.decode("utf-8", "replace")}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, str(e))


class WriteReq(BaseModel):
    path: str
    content: str


@app.post("/api/files/{sid}/write")
def api_files_write(sid: str, req: WriteReq):
    s = get_session(sid)
    try:
        with s.sftp().open(req.path, "w") as rf:
            rf.write(req.content)
        add_log("文件", "保存文件", req.path, sid=sid, host=s.host)
        return {"ok": True}
    except Exception as e:
        add_log("文件", "保存失败", f"{req.path}: {e}", sid=sid, host=s.host, level="error", ok=False)
        raise HTTPException(500, str(e))


# ----------------------------------------------------------------------------
# 文件桌面：磁盘位置映射
# ----------------------------------------------------------------------------
PLACE_NAMES = {
    "/": "根目录",
    "/tmp": "临时目录",
    "/home": "用户目录",
    "/mnt": "挂载目录",
    "/media": "媒体目录",
    "/opt": "可选软件",
    "/srv": "服务数据",
}
PSEUDO_FS = {"tmpfs", "devtmpfs", "udev", "shm", "none", "proc", "sysfs", "cgroup", "cgroup2", "mqueue", "devpts"}
PSEUDO_MOUNT_PREFIX = ("/proc", "/sys", "/dev", "/run", "/etc", "/snap")


def _parse_places(s: Session) -> dict:
    """一次性采集远端 home、挂载磁盘与常用目录。"""
    script = (
        'echo "HOME|$HOME"; '
        'echo "USER|$(whoami 2>/dev/null || echo unknown)"; '
        "df -B1 -P 2>/dev/null | awk 'NR>1 && NF>=6 {m=$6; for(i=7;i<=NF;i++) m=m \" \" $i; print \"DF|\" $1 \"|\" $2 \"|\" $3 \"|\" $4 \"|\" m}'; "
        'for d in "$HOME" "$HOME/autodl-tmp" "$HOME/autodl-fs" /workspace /data /home /tmp /mnt /media /opt /srv; do '
        'if [ -d "$d" ]; then echo "DIR|$d"; '
        "df -B1 -P \"$d\" 2>/dev/null | awk -v p=\"$d\" 'NR==2 && NF>=4 {print \"DFDIR|\" p \"|\" $1 \"|\" $2 \"|\" $3 \"|\" $4}'; "
        'fi; done; true'
    )
    _, out, _ = exec_cmd(s, script, timeout=15)
    home, user = "/", ""
    df_rows: dict[str, dict] = {}
    df_dirs: dict[str, dict] = {}
    dirs: list[str] = []
    for line in out.splitlines():
        parts = line.strip().split("|")
        if not parts:
            continue
        if parts[0] == "HOME" and len(parts) >= 2:
            home = parts[1] or "/"
        elif parts[0] == "USER" and len(parts) >= 2:
            user = parts[1]
        elif parts[0] in ("DF", "DFDIR"):
            if parts[0] == "DF":
                if len(parts) < 6:
                    continue
                fs, total, used, avail, mount = parts[1], parts[2], parts[3], parts[4], "|".join(parts[5:]).strip()
            else:
                if len(parts) < 6:
                    continue
                mount, fs, total, used, avail = parts[1], parts[2], parts[3], parts[4], parts[5]
            if not (total.isdigit() and used.isdigit() and avail.isdigit()):
                continue
            fs_clean = os.path.basename(fs.rstrip("/")) if fs.startswith("/dev/") else fs
            if fs in PSEUDO_FS or fs_clean in PSEUDO_FS:
                continue
            total_i, used_i, avail_i = int(total), int(used), int(avail)
            meta = {
                "filesystem": fs, "total": total_i, "used": used_i, "avail": avail_i,
                "percent": int(round(used_i * 100 / total_i)) if total_i else 0,
            }
            if parts[0] == "DF":
                if mount.startswith(PSEUDO_MOUNT_PREFIX) or mount == "/init":
                    continue
                df_rows.setdefault(mount, meta)
            else:
                df_dirs[mount] = meta
        elif parts[0] == "DIR" and len(parts) >= 2:
            dirs.append(parts[1])

    places: list[dict] = []
    seen: set[str] = set()

    def add(name: str, path: str, kind: str, meta: dict | None = None):
        path = path.rstrip("/") or "/"
        if path in seen:
            return
        seen.add(path)
        item = {"name": name, "path": path, "kind": kind}
        if meta:
            item.update(meta)
        places.append(item)

    # 1. 主目录（附带所在分区容量）
    add("主目录", home, "home", df_dirs.get(home))

    # 2. 根目录与各磁盘挂载点
    if "/" not in df_rows:
        df_rows["/"] = {"filesystem": "", "total": 0, "used": 0, "avail": 0, "percent": 0}
    add("根目录", "/", "root", df_rows["/"])
    for mount, meta in df_rows.items():
        if mount == "/" or mount == home:
            continue
        base = mount.rstrip("/").rsplit("/", 1)[-1] or mount
        add(base, mount, "disk", dict(meta, mount=mount))

    # 3. 常用目录（独立挂载的目录识别为数据盘并显示容量）
    for d in dirs:
        d = d.rstrip("/") or "/"
        if d in seen:
            continue
        if d == home:
            continue
        name = PLACE_NAMES.get(d) or (d.rstrip("/").rsplit("/", 1)[-1] or d)
        meta = df_dirs.get(d)
        is_disk = bool(meta and (meta["filesystem"].startswith("/dev/") or meta["filesystem"].startswith("/")))
        add(name, d, "disk" if is_disk else "dir", dict(meta, mount=d) if is_disk else None)

    # 主目录排最前，其次根目录，再磁盘，再目录
    order = {"home": 0, "root": 1, "disk": 2, "dir": 3}
    places.sort(key=lambda x: order.get(x["kind"], 9))
    return {"home": home, "user": user, "places": places,
            "collected_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


@app.get("/api/desktop/{sid}/places")
def api_desktop_places(sid: str, log: int = 0):
    """磁盘与位置列表（供前端「文件桌面」以图标映射展示）。"""
    s = get_session(sid)
    try:
        data = _parse_places(s)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"读取磁盘位置失败: {e}")
    if log:
        names = "、".join(p["name"] for p in data["places"][:6])
        more = "" if len(data["places"]) <= 6 else f" 等 {len(data['places'])} 个"
        add_log("文件", "查看磁盘位置", f"{names}{more}", sid=sid, host=s.host)
    return data


# ----------------------------------------------------------------------------
# 远程桌面 (VNC over SSH 隧道)
# ----------------------------------------------------------------------------
VNC_PORT_RE = re.compile(r":(59\d{2})\b")

# 通用 xstartup：自动挑选远端已安装的桌面会话，避免 vncserver 启动后只有灰屏
XSTARTUP_SCRIPT = """#!/bin/sh
unset SESSION_MANAGER
unset DBUS_SESSION_BUS_ADDRESS
if command -v startxfce4 >/dev/null 2>&1; then
  exec startxfce4
elif command -v mate-session >/dev/null 2>&1; then
  exec mate-session
elif command -v gnome-session >/dev/null 2>&1; then
  exec gnome-session
elif command -v startlxde >/dev/null 2>&1; then
  exec startlxde
elif command -v openbox-session >/dev/null 2>&1; then
  exec openbox-session
else
  exec xterm
fi
"""


def _prepare_xstartup(s: Session):
    """写入通用的 ~/.vnc/xstartup（首次会备份原文件）。"""
    script = ("mkdir -p ~/.vnc && "
              "if [ -f ~/.vnc/xstartup ] && [ ! -f ~/.vnc/xstartup.bak ]; then cp ~/.vnc/xstartup ~/.vnc/xstartup.bak; fi; "
              "cat > ~/.vnc/xstartup <<'SSHWB_XSTARTUP'\n" + XSTARTUP_SCRIPT + "SSHWB_XSTARTUP\n"
              "chmod +x ~/.vnc/xstartup")
    exec_cmd(s, script, timeout=10)


def _listening_ports_cmd() -> str:
    """列出监听中的端口：ss / netstat 可能没装，额外直接解析 /proc/net/tcp(6)。"""
    return (
        "{ command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | awk '{print $4}'; "
        "command -v netstat >/dev/null 2>&1 && netstat -ltn 2>/dev/null | awk '{print $4}'; "
        "awk 'NR>1 && $4==\"0A\" {split($2,a,\":\"); print \"PROC:\" a[2]}' "
        "/proc/net/tcp /proc/net/tcp6 2>/dev/null; }"
    )


def _parse_vnc_ports(ports_out: str) -> list[int]:
    """解析 ss/netstat（十进制 addr:port）与 /proc/net/tcp（PROC:HEXPORT）输出的 VNC 端口。"""
    ports: set[int] = set()
    for token in ports_out.split():
        try:
            if token.startswith("PROC:"):
                port = int(token[5:], 16)
            elif ":" in token:
                tail = token.rsplit(":", 1)[1]
                if not tail.isdigit():
                    continue
                port = int(tail)
            else:
                continue
        except ValueError:
            continue
        if 5900 <= port <= 5999:
            ports.add(port)
    return sorted(ports)


def detect_vnc(s: Session) -> dict:
    """检测远端 VNC 服务与可用组件。"""
    _, ports_out, _ = exec_cmd(s, _listening_ports_cmd())
    ports = _parse_vnc_ports(ports_out)
    _, tools_out, _ = exec_cmd(
        s, "for b in vncserver tigervncserver Xvnc x11vnc xfce4-session startxfce4 gnome-session "
           "mate-session startlxde openbox-session xterm; "
           "do command -v $b >/dev/null 2>&1 && echo $b; done")
    tools = tools_out.split()
    _, disp_out, _ = exec_cmd(
        s, "ls /tmp/.X11-unix 2>/dev/null | grep -E '^X[0-9]+$'; echo \"DISPLAY=$DISPLAY\"")
    displays = re.findall(r"X(\d+)", disp_out)
    return {
        "ports": ports,
        "tools": tools,
        "has_vncserver": any(t in tools for t in ("vncserver", "tigervncserver")),
        "has_x11vnc": "x11vnc" in tools,
        "has_desktop": any(t in tools for t in ("xfce4-session", "startxfce4", "gnome-session",
                                                  "mate-session", "startlxde", "openbox-session")),
        "display": f":{displays[0]}" if displays else None,
        "ready": bool(ports) or ("x11vnc" in tools and bool(displays)),
    }


@app.get("/api/desktop/{sid}/status")
def api_desktop_status(sid: str):
    s = get_session(sid)
    st = detect_vnc(s)
    if s.desktop_port and s.desktop_port in st["ports"]:
        st["active_port"] = s.desktop_port
    elif st["ports"]:
        st["active_port"] = st["ports"][0]
    return st


class DesktopReq(BaseModel):
    port: Optional[int] = None


@app.post("/api/desktop/{sid}/provision")
def api_desktop_provision(sid: str, req: DesktopReq):
    """检测并尽量自动拉起可用的 VNC 服务(只监听 127.0.0.1, 通过 SSH 隧道访问)。"""
    s = get_session(sid)
    st = detect_vnc(s)

    if req.port and req.port in st["ports"]:
        s.desktop_port = req.port
        add_log("桌面", "使用已有 VNC 服务", f"端口 {req.port}", sid=sid, host=s.host)
        return {"ok": True, "port": req.port, "message": f"已连接已有 VNC 服务 (端口 {req.port})"}

    # 1) 已有 VNC 端口: 直接复用
    if st["ports"]:
        port = st["ports"][0]
        s.desktop_port = port
        add_log("桌面", "发现已有 VNC 服务", f"端口 {port}", sid=sid, host=s.host)
        return {"ok": True, "port": port, "message": f"发现远端已有 VNC 服务, 端口 {port}"}

    # 2) 有 x11vnc 且有图形显示: 共享现有桌面
    if st["has_x11vnc"] and st["display"]:
        disp = st["display"]
        cmd = (f"nohup x11vnc -display {disp} -localhost -rfbport 5901 -forever -shared -nopw "
               f">/tmp/x11vnc-web.log 2>&1 & sleep 1.5; "
               "if command -v ss >/dev/null 2>&1; then ss -ltn | grep -q ':5901 '; "
               "else netstat -ltn 2>/dev/null | grep -q ':5901 '; fi && echo OK || echo FAIL")
        _, out, _ = exec_cmd(s, cmd, timeout=20)
        if "OK" in out:
            s.desktop_port = 5901
            add_log("桌面", "启动 x11vnc 共享现有桌面", f"display {disp}, 端口 5901", sid=sid, host=s.host)
            return {"ok": True, "port": 5901, "message": f"已启动 x11vnc, 共享现有桌面 {disp}"}
        add_log("桌面", "x11vnc 启动失败", out.strip()[:300], sid=sid, host=s.host, level="error", ok=False)

    # 3) 有 vncserver: 启动独立虚拟桌面（只监听 127.0.0.1，通过 SSH 隧道访问）
    if st["has_vncserver"]:
        _prepare_xstartup(s)
        cmd = ("vncserver :1 -geometry 1440x900 -depth 24 -localhost yes -SecurityTypes None 2>&1 || "
               "vncserver :1 -geometry 1440x900 -depth 24 -localhost yes 2>&1")
        _, out, err = exec_cmd(s, cmd, timeout=40)
        time.sleep(1.5)
        st2 = detect_vnc(s)
        if st2["ports"]:
            port = st2["ports"][0]
            s.desktop_port = port
            add_log("桌面", "启动 VNC 虚拟桌面", f"端口 {port}", sid=sid, host=s.host)
            return {"ok": True, "port": port, "message": f"已启动 VNC 虚拟桌面 (端口 {port})"}
        detail = (out + err).strip()[-300:]
        add_log("桌面", "VNC 启动失败", detail or "未知原因", sid=sid, host=s.host, level="error", ok=False)
        return {"ok": False, "needs_install": True,
                "message": f"VNC 启动失败: {detail or '未知原因'}"}

    # 4) 都没有: 需要安装
    add_log("桌面", "远端未安装 VNC 服务", "需要安装 tigervnc / x11vnc", sid=sid, host=s.host, level="warn", ok=False)
    return {"ok": False, "needs_install": True,
            "message": "远端机器没有安装 VNC 服务 (tigervnc / x11vnc), 可以点击「一键安装桌面环境」"}


@app.post("/api/desktop/{sid}/install")
def api_desktop_install(sid: str):
    """在远端安装轻量桌面环境 (Xfce + TigerVNC)。耗时较长, 需要 sudo 权限。"""
    s = get_session(sid)
    add_log("桌面", "开始安装远程桌面环境", "Xfce + TigerVNC", sid=sid, host=s.host)

    _, pm_out, _ = exec_cmd(s, "command -v apt-get || command -v dnf || command -v yum || echo none")
    pm = pm_out.strip().splitlines()[0] if pm_out.strip() else "none"
    if "apt-get" in pm:
        cmd = ("export DEBIAN_FRONTEND=noninteractive; "
               "apt-get update -qq; "
               "apt-get install -y -qq --no-install-recommends "
               "tigervnc-standalone-server tigervnc-common xfce4-session xfwm4 xfdesktop4 xfce4-panel "
               "xfce4-settings xfce4-appfinder thunar xfce4-terminal x11-xserver-utils "
               "dbus-x11 fonts-dejavu-core xterm")
    elif pm in ("dnf", "yum"):
        cmd = (f"{pm} install -y -q tigervnc-server xfce4-session xfwm4 xfdesktop xfce4-panel "
               f"xfce4-settings thunar xfce4-terminal xorg-x11-xauth dbus-x11 dejavu-sans-fonts xterm")
    else:
        add_log("桌面", "安装失败", "未识别的包管理器", sid=sid, host=s.host, level="error", ok=False)
        raise HTTPException(400, "未识别的包管理器, 请手动安装 tigervnc 与 xfce4")

    code, out, err = exec_sudo(s, cmd, timeout=900)
    if code != 0:
        detail = (err or out).strip()[-400:]
        add_log("桌面", "安装桌面环境失败", detail, sid=sid, host=s.host, level="error", ok=False)
        raise HTTPException(500, f"安装失败 (exit {code}): {detail}")

    # 写入 Xfce 启动脚本, 避免 vncserver 启动后只有灰屏
    _prepare_xstartup(s)
    add_log("桌面", "桌面环境安装完成", "Xfce + TigerVNC 已就绪", sid=sid, host=s.host)

    # 安装后立刻尝试启动
    prov = api_desktop_provision(sid, DesktopReq())
    if isinstance(prov, JSONResponse):
        prov_data = json.loads(prov.body)
    else:
        prov_data = prov
    return {"ok": True, "install": True, "provision": prov_data}


@app.post("/api/desktop/{sid}/stop")
def api_desktop_stop(sid: str):
    s = get_session(sid)
    _, out, _ = exec_cmd(
        s, "for d in :1 :2 :3 :4; do vncserver -kill $d >/dev/null 2>&1; done; "
           "pkill -f 'x11vnc.*5901' 2>/dev/null; echo done")
    add_log("桌面", "停止 VNC 桌面", f"端口 {s.desktop_port or '-'}", sid=sid, host=s.host)
    s.desktop_port = None
    return {"ok": True, "detail": out.strip()[:200]}


@app.websocket("/ws/vnc/{sid}")
async def ws_vnc(ws: WebSocket, sid: str, port: int = 5901):
    """把 WebSocket 的二进制帧通过 SSH direct-tcpip 转发到远端 127.0.0.1:port。"""
    # noVNC 不请求子协议, 仅当客户端主动请求时才回显, 否则浏览器会拒绝握手
    requested = ws.headers.get("sec-websocket-protocol")
    if requested:
        proto = [p.strip() for p in requested.split(",") if p.strip()][:1]
        await ws.accept(subprotocol=proto[0] if proto else None)
    else:
        await ws.accept()
    s = SESSIONS.get(sid)
    if not s:
        await ws.close()
        return
    try:
        transport = s.client.get_transport()
        chan = transport.open_channel("direct-tcpip", ("127.0.0.1", port), ("127.0.0.1", 0), timeout=10)
    except Exception as e:
        add_log("桌面", "建立 VNC 隧道失败", f"端口 {port}: {e}", sid=sid, host=s.host, level="error", ok=False)
        await ws.close(code=1011)
        return

    add_log("桌面", "打开远程桌面画面", f"VNC 隧道 127.0.0.1:{port}", sid=sid, host=s.host)

    async def c2s():
        try:
            while True:
                data = await ws.receive_bytes()
                chan.sendall(data)
        except Exception:
            pass

    async def s2c():
        try:
            while True:
                data = await asyncio.to_thread(chan.recv, 65536)
                if not data:
                    break
                await ws.send_bytes(data)
        except Exception:
            pass

    t1 = asyncio.create_task(c2s())
    t2 = asyncio.create_task(s2c())
    try:
        await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (t1, t2):
            t.cancel()
        try:
            chan.close()
        except Exception:
            pass
        try:
            await ws.close()
        except Exception:
            pass
        add_log("桌面", "关闭远程桌面画面", f"端口 {port}", sid=sid, host=s.host)


# ----------------------------------------------------------------------------
# 日志查询 / 导出
# ----------------------------------------------------------------------------
@app.get("/api/logs")
def api_logs(sid: str = "", limit: int = 500):
    with LOG_LOCK:
        items = [x for x in LOGS if not sid or x["sid"] == sid]
    return {"total": len(items), "items": items[-limit:]}


@app.get("/api/logs/export")
def api_logs_export(fmt: str = "txt", sid: str = ""):
    fmt = (fmt or "txt").lower()
    if fmt not in ("txt", "json", "csv"):
        fmt = "txt"
    # 先记录“导出”动作再取快照，保证导出的文件里也包含本次导出操作
    add_log("系统", "导出日志", f"格式 {fmt.upper()}", sid=sid)
    with LOG_LOCK:
        items = [x for x in LOGS if not sid or x["sid"] == sid]
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")

    if fmt == "json":
        body = json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8")
        media, ext = "application/json", "json"
    elif fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["序号", "时间", "级别", "分类", "主机", "动作", "详情", "结果"])
        for x in items:
            w.writerow([x["id"], x["ts"], x["level"], x["category"], x["host"],
                        x["action"], x["detail"], "成功" if x["ok"] else "失败"])
        body = ("\ufeff" + buf.getvalue()).encode("utf-8")
        media, ext = "text/csv; charset=utf-8", "csv"
    else:
        lines = [f"[{x['ts']}] [{x['category']}] [{('成功' if x['ok'] else '失败')}] "
                 f"{x['host'] or '-'} | {x['action']} | {x['detail']}" for x in items]
        body = ("\n".join(lines) + "\n").encode("utf-8")
        media, ext = "text/plain; charset=utf-8", "txt"

    fname = f"ssh-workbench-log-{stamp}.{ext}"
    return StreamingResponse(io.BytesIO(body), media_type=media,
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.websocket("/ws/events")
async def ws_events(ws: WebSocket):
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=2000)
    BUS.attach_loop()
    BUS.add(q)
    try:
        with LOG_LOCK:
            recent = list(LOGS[-300:])
        await ws.send_json({"type": "init", "logs": recent})
        while True:
            try:
                item = await asyncio.wait_for(q.get(), timeout=20)
            except asyncio.TimeoutError:
                # 心跳: 客户端已关闭时 send 会抛异常, 以便及时清理订阅
                await ws.send_json({"type": "ping"})
                continue
            await ws.send_json({"type": "log", "log": item})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        BUS.remove(q)


@app.get("/api/health")
def health():
    return {"ok": True, "app": APP_ID, "version": APP_VERSION,
            "sessions": len(SESSIONS), "logs": len(LOGS),
            "pid": os.getpid(), "frozen": FROZEN, "home": str(DATA_DIR.parent)}


# 机器档案 + 丹炉中心 + 训练器模块路由
import machine_profile as machine_profile_module
import trainer as trainer_module
import danlu_hub as danlu_hub_module
trainer_module.register(app, sys.modules[__name__])
danlu_hub_module.register(app, sys.modules[__name__], trainer_module)

# 静态前端 (放在最后, 避免覆盖 /api)
app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


if __name__ == "__main__":
    import argparse
    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    print(f"\n  SSH Web 工作台 已启动:  http://{args.host}:{args.port}\n")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")