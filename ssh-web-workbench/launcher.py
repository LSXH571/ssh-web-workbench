#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SSH Web 工作台 —— 启动器 / 后端宿主（可打包为独立 exe）

启动流程（参考 Kano 桌面客户端的启动器思路）：
  1. 单实例检测：已有本服务在某些端口运行时不再重复启动，直接打开前端页面
  2. 自动准备运行环境：源码方式运行时若依赖缺失，会重建 .venv 并安装依赖后重启自身；
     exe 方式运行时所有依赖已内置，无需本机 Python
  3. 在进程内启动 FastAPI + Uvicorn 后端，等待 /api/health 就绪
  4. 自动用默认浏览器打开前端：输入 SSH 账户密码并确认后进入可视化工作台
  5. 日志保留：启动器 logs/launcher.log、后端 logs/server-日期.log、业务审计 logs/audit-日期.jsonl
  6. 前端右上角/连接页可「退出本地服务」，/api/shutdown 会让本启动器优雅退出

命令行：
  SSH工作台启动器.exe                # 启动后端并打开前端（默认）
  SSH工作台启动器.exe --no-browser   # 只启动后端，不打开浏览器
  SSH工作台启动器.exe --port 9000    # 指定起始端口（被占用时自动顺延）
  SSH工作台启动器.exe --check        # 运行环境自检
  SSH工作台启动器.exe --stop         # 停止正在运行的本地服务
  python launcher.py [同上]          # 源码方式运行
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

APP_ID = "ssh-web-workbench"
APP_VERSION = "3.0.3"  # 与 server.py 中的 APP_VERSION 保持一致
FROZEN = bool(getattr(sys, "frozen", False))

# 资源目录（前端 web/ 所在位置）。exe 运行时为 PyInstaller 的 _MEIPASS 解包目录
RES_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
# 程序所在目录：源码运行=项目目录；exe 运行=exe 所在目录（便携，数据跟着 exe 走）
LAUNCHER_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
PORT_SCAN_RANGE = 40
READY_TIMEOUT = 45.0

PYPI_MIRRORS = [
    None,  # 先用本机 pip 默认源
    "https://mirrors.huaweicloud.com/repository/pypi/simple",
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://mirrors.aliyun.com/pypi/simple",
]
REQUIRED_MODULES = ["fastapi", "uvicorn", "paramiko", "websockets", "multipart", "cryptography", "yaml"]

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LauncherError(RuntimeError):
    pass


# ----------------------------------------------------------------------------
# 目录选择：优先程序目录（便携），不可写时回退到 %LOCALAPPDATA%\SSHWebWorkbench
# ----------------------------------------------------------------------------
def _dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".sshwb-write-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


def resolve_home() -> Path:
    env = os.environ.get("SSHWB_HOME")
    if env:
        return Path(env)
    if _dir_writable(LAUNCHER_DIR):
        return LAUNCHER_DIR
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "SSHWebWorkbench"


HOME_DIR = resolve_home()
DATA_DIR = HOME_DIR / "data"
LOG_DIR = HOME_DIR / "logs"
LAUNCHER_LOG = LOG_DIR / "launcher.log"
SELFCHECK_FILE = LOG_DIR / "selfcheck.log"
PID_FILE = LOG_DIR / "server.pid"
WEB_DIR = RES_DIR / "web"

for _d in (DATA_DIR, LOG_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def ensure_stdio():
    """windowed exe 默认无控制台：优先挂载父控制台（让 --version/--check/--stop 在终端可见），失败再写日志文件。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    if FROZEN and os.name == "nt":
        try:
            import ctypes
            if ctypes.windll.kernel32.AttachConsole(0xFFFFFFFF):  # ATTACH_PARENT_PROCESS = (DWORD)-1
                out = open("CONOUT$", "w", encoding="utf-8", buffering=1)
                err = open("CONOUT$", "w", encoding="utf-8", buffering=1)
                if sys.stdout is None:
                    sys.stdout = out
                if sys.stderr is None:
                    sys.stderr = err
                return
        except Exception:
            pass
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stream = open(LOG_DIR / f"console-{datetime.now().date().isoformat()}.log", "a",
                      encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
    except Exception:
        pass


# ----------------------------------------------------------------------------
# 日志
# ----------------------------------------------------------------------------
_LOG_LOCK = threading.Lock()


class Logger:
    def __call__(self, msg: str, level: str = "INFO"):
        line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] [{level}] {msg}"
        with _LOG_LOCK:
            try:
                LOG_DIR.mkdir(parents=True, exist_ok=True)
                with open(LAUNCHER_LOG, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:
                pass
        try:
            print(line, flush=True)
        except Exception:
            pass


def tail_text(path: Path, max_lines: int = 25) -> str:
    try:
        if not path.exists():
            return ""
        data = path.read_bytes()
        if len(data) > 256 * 1024:
            data = data[-256 * 1024:]
        lines = data.decode("utf-8", "replace").splitlines()
        return "\n".join(lines[-max_lines:])
    except Exception:
        return ""


def setup_backend_logging():
    """把后端（uvicorn / fastapi / paramiko）日志写入 logs/server-日期.log 并保留标准输出。"""
    import logging

    log_file = LOG_DIR / f"server-{datetime.now().date().isoformat()}.log"
    fmt = logging.Formatter("[%(asctime)s] [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    has_file = any(isinstance(h, logging.FileHandler) and Path(getattr(h, "baseFilename", "")) == log_file
                   for h in root.handlers)
    if not has_file:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setFormatter(fmt)
            root.addHandler(fh)
        except Exception:
            pass
    if not any(type(h) is logging.StreamHandler for h in root.handlers):
        try:
            sh = logging.StreamHandler(sys.stderr or sys.stdout)
            sh.setFormatter(fmt)
            root.addHandler(sh)
        except Exception:
            pass
    logging.getLogger("uvicorn.access").disabled = True
    # paramiko 的 INFO 日志（每次握手/认证）过于啰嗦，只保留警告与错误
    logging.getLogger("paramiko").setLevel(logging.WARNING)


def show_message(title: str, text: str, error: bool = False) -> bool:
    """Windows 下弹出消息框（用于无控制台的 exe 反馈启动结果）。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10 if error else 0x40)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------
# 源码运行时的依赖准备（exe 模式全部内置，不会走到这里）
# ----------------------------------------------------------------------------
def venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def run_quiet(cmd: list[str], timeout: int = 600, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = os.environ.copy()
    full_env["PYTHONIOENCODING"] = "utf-8"
    full_env["PYTHONUTF8"] = "1"
    if env:
        full_env.update(env)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.run(cmd, cwd=str(HOME_DIR), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          env=full_env, creationflags=creationflags)


def _tail_output(proc: subprocess.CompletedProcess, lines: int = 12) -> str:
    text = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    if not text:
        return f"(无输出, exit={proc.returncode})"
    return "\n".join(text.splitlines()[-lines:])


def missing_modules(py: Path | None = None) -> list[str]:
    code = (
        "import importlib.util as u, json\n"
        f"mods = {REQUIRED_MODULES!r}\n"
        "print(json.dumps([m for m in mods if u.find_spec(m) is None]))\n"
    )
    try:
        if py is None:
            proc = run_quiet([sys.executable, "-c", code], timeout=60)
        else:
            proc = run_quiet([str(py), "-c", code], timeout=60)
    except Exception:
        return list(REQUIRED_MODULES)
    if proc.returncode != 0:
        return list(REQUIRED_MODULES)
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        return list(REQUIRED_MODULES)


def _venv_usable(py: Path) -> bool:
    if not py.exists():
        return False
    try:
        proc = run_quiet([str(py), "-c", "import sys; print(sys.version_info[0])"], timeout=30)
        return proc.returncode == 0 and proc.stdout.strip().startswith("3")
    except Exception:
        return False


def requirements_file() -> Path:
    """requirements.txt 位于源码目录（不能放在可能回退到 %LOCALAPPDATA% 的数据目录 HOME_DIR 下）。"""
    script_dir = Path(__file__).resolve().parent
    for cand in (script_dir / "requirements.txt", RES_DIR / "requirements.txt", HOME_DIR / "requirements.txt"):
        if cand.is_file():
            return cand
    raise LauncherError(f"未找到 requirements.txt（查找目录：{script_dir}）")


def prepare_venv(log: Logger) -> Path:
    """确保 .venv 可用且依赖齐全，返回虚拟环境 Python 路径。"""
    # 优先放在源码目录；若源码目录不可写（如 Program Files），放在可写的 HOME_DIR 下
    venv_dir = LAUNCHER_DIR / ".venv"
    if not _dir_writable(LAUNCHER_DIR):
        venv_dir = HOME_DIR / ".venv"
    py = venv_python(venv_dir)
    if not _venv_usable(py):
        if venv_dir.exists() or py.exists():
            log("检测到 .venv 缺失或已损坏（可能是复制项目后基础解释器路径失效），正在重建…", "WARN")
        else:
            log("首次运行：正在创建虚拟环境 .venv …")
        if venv_dir.exists():
            shutil.rmtree(venv_dir, ignore_errors=True)
        try:
            proc = run_quiet([sys.executable, "-m", "venv", str(venv_dir)], timeout=300)
        except Exception as e:
            raise LauncherError(f"创建虚拟环境失败：{e}")
        if proc.returncode != 0 or not py.exists():
            raise LauncherError(
                "创建虚拟环境失败（exit=%s）。请确认已安装完整的 Python 3.9+（包含 venv 模块）。\n%s"
                % (proc.returncode, _tail_output(proc)))

    missing = missing_modules(py)
    if not missing:
        return py

    req_file = requirements_file()
    log(f"缺少依赖：{', '.join(missing)}，正在安装…", "WARN")
    pip_check = run_quiet([str(py), "-m", "pip", "--version"], timeout=60)
    if pip_check.returncode != 0:
        log("pip 不可用，尝试 ensurepip 修复…", "WARN")
        run_quiet([str(py), "-m", "ensurepip", "--upgrade"], timeout=180)

    errors: list[str] = []
    for index in PYPI_MIRRORS:
        cmd = [str(py), "-m", "pip", "install", "-r", str(req_file),
               "--disable-pip-version-check", "--timeout", "25", "--retries", "1"]
        source = "默认源"
        if index:
            cmd += ["-i", index]
            source = index
        log(f"安装依赖（{source}）…")
        try:
            proc = run_quiet(cmd, timeout=900)
        except subprocess.TimeoutExpired:
            errors.append(f"[{source}] 安装超时")
            log(f"依赖安装超时（{source}），尝试下一个源", "WARN")
            continue
        if proc.returncode == 0 and not missing_modules(py):
            log("依赖安装完成")
            return py
        errors.append(f"[{source}]\n{_tail_output(proc)}")
        log(f"依赖安装失败（{source}），尝试下一个源", "WARN")

    raise LauncherError("依赖安装失败，已尝试本机默认源与国内镜像：\n" + "\n\n".join(errors[-2:]))


def bootstrap_source_mode(log: Logger):
    """源码方式运行且当前解释器缺依赖时：准备 .venv 后用其中的 Python 重新执行本脚本。"""
    if FROZEN:
        return
    if not missing_modules():
        return
    log("当前 Python 缺少运行依赖，准备虚拟环境后重启启动器…", "WARN")
    py = prepare_venv(log)
    args = [str(py), str(Path(__file__).resolve()), *sys.argv[1:]]
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        proc = subprocess.run(args, cwd=str(HOME_DIR), env=env)
    except KeyboardInterrupt:
        raise SystemExit(130)
    raise SystemExit(proc.returncode)


# ----------------------------------------------------------------------------
# 端口探测 / 单实例
# ----------------------------------------------------------------------------
def _target_host(host: str) -> str:
    return "127.0.0.1" if host in ("0.0.0.0", "::", "") else host


def _probe_once(host: str, port: int, timeout: float = 1.0) -> dict | None:
    url = f"http://{_target_host(host)}:{port}/api/health"
    try:
        with _OPENER.open(url, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _port_bindable(host: str, port: int) -> bool:
    """通过尝试 bind 判断端口是否空闲；比 connect 探测快得多（不会被防火墙丢包拖慢）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((_target_host(host), port))
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def probe_port(host: str, port: int) -> str:
    """返回 'ours'（同版本本服务已在运行）/ 'foreign'（被其它程序或其它版本占用）/ 'free'（空闲）。"""
    if _port_bindable(host, port):
        return "free"
    info = _probe_once(host, port, timeout=0.8)
    if (info and info.get("ok") and info.get("app") == APP_ID
            and str(info.get("version", "")) == APP_VERSION):
        return "ours"
    return "foreign"


def pick_target(host: str, start_port: int) -> tuple[str, int]:
    """先找已运行的本服务（单实例复用），再找第一个空闲端口（被占用时顺延）。"""
    for port in range(start_port, start_port + PORT_SCAN_RANGE):
        if probe_port(host, port) == "ours":
            return "existing", port
    for port in range(start_port, start_port + PORT_SCAN_RANGE):
        if probe_port(host, port) == "free":
            return "free", port
    raise LauncherError(f"端口 {start_port}-{start_port + PORT_SCAN_RANGE - 1} 均被占用，请用 --port 指定其它端口")


def read_pid_file() -> dict | None:
    try:
        return json.loads(PID_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_pid_file(data: dict):
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def remove_pid_file():
    try:
        PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            proc = run_quiet(["tasklist", "/FI", f"PID eq {pid}", "/NH"], timeout=15)
            return str(pid) in (proc.stdout or "")
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def kill_pid(pid: int):
    if not pid or pid <= 0:
        return
    if os.name == "nt":
        try:
            run_quiet(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=20)
        except Exception:
            pass
    else:
        try:
            os.kill(pid, 15)
        except Exception:
            pass


# ----------------------------------------------------------------------------
# 内嵌后端（uvicorn 线程）
# ----------------------------------------------------------------------------
def prepare_backend_env():
    os.environ["SSHWB_WEB_DIR"] = str(WEB_DIR)
    os.environ["SSHWB_DATA_DIR"] = str(DATA_DIR)
    os.environ["SSHWB_LOG_DIR"] = str(LOG_DIR)
    os.environ["PYTHONUTF8"] = "1"


class EmbeddedServer:
    def __init__(self, host: str, port: int, log: Logger):
        self.host = host
        self.port = port
        self.log = log
        self.server = None
        self.thread: threading.Thread | None = None
        self.error: BaseException | None = None
        self._err_trace = ""

    def start(self):
        prepare_backend_env()
        setup_backend_logging()
        import logging
        logging.getLogger("sshwb").info(
            "内嵌后端启动：http://%s:%s（%s 模式，PID %s）",
            _target_host(self.host), self.port, "exe" if FROZEN else "python", os.getpid())
        import server as backend  # noqa: WPS433  （打包时作为隐藏导入一并带上）
        import uvicorn
        backend.set_stop_callback(self.request_stop)
        config = uvicorn.Config(
            backend.app,
            host=self.host,
            port=self.port,
            log_config=None,      # 使用上面配置的文件日志
            access_log=False,
            log_level="warning",
            loop="asyncio",
            lifespan="on",
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self._run, name="sshwb-server", daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self.server.run()
        except BaseException as e:  # noqa: BLE001
            self.error = e
            self._err_trace = traceback.format_exc()
            self.log(f"后端线程异常退出：{e}\n{self._err_trace}", "ERROR")

    def request_stop(self):
        if self.server is not None:
            self.server.should_exit = True

    def alive(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def stop(self, timeout: float = 8.0):
        if self.server is not None:
            try:
                self.server.should_exit = True
            except Exception:
                pass
        if self.thread is not None:
            self.thread.join(timeout)
            if self.thread.is_alive():
                self.log("后端线程未在超时时间内退出，强制结束进程", "WARN")
                try:
                    self.server.force_exit = True
                except Exception:
                    pass
        try:
            import logging
            logging.getLogger("sshwb").info("内嵌后端已停止")
        except Exception:
            pass


class LauncherCore:
    def __init__(self, host: str, port: int, log: Logger):
        self.host = host
        self.port = port
        self.log = log
        self.url = ""
        self.embedded: EmbeddedServer | None = None
        self.owns = False

    def start(self) -> str:
        state, port = pick_target(self.host, self.port)
        self.port = port
        self.url = f"http://{_target_host(self.host)}:{port}"
        if state == "existing":
            self.owns = False
            self.log(f"检测到已有实例在端口 {port} 运行，直接复用（单实例）")
            return "existing"

        missing = [f for f in ("index.html", "js/app.js", "css/style.css", "vendor/xterm/xterm.js",
                               "vendor/novnc/lib/rfb.js") if not (WEB_DIR / f).is_file()]
        if missing:
            raise LauncherError("前端资源缺失：" + "、".join(missing) + f"\n请确认 web 目录完整（当前：{WEB_DIR}）")

        with open(LAUNCHER_LOG, "a", encoding="utf-8") as f:
            f.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 启动后端 {self.url} =====\n")
        self.embedded = EmbeddedServer(self.host, self.port, self.log)
        self.embedded.start()
        self.owns = True
        write_pid_file({"pid": os.getpid(), "host": self.host, "port": port, "url": self.url,
                        "frozen": FROZEN, "started": datetime.now().isoformat(timespec="seconds")})
        self._wait_ready()
        self.log(f"后端服务已就绪：{self.url}（v{APP_VERSION}，{'exe' if FROZEN else 'python'} 模式，PID {os.getpid()}）")
        return "started"

    def _wait_ready(self):
        deadline = time.time() + READY_TIMEOUT
        while time.time() < deadline:
            if self.embedded and self.embedded.error is not None:
                tail = self.embedded._err_trace.strip().splitlines()[-6:]
                self.stop()
                raise LauncherError("后端启动异常：" + str(self.embedded.error) + "\n" + "\n".join(tail))
            if self.embedded and not self.embedded.alive():
                self.stop()
                raise LauncherError("后端线程提前退出，未能就绪。\n" + tail_text(LOG_DIR / f"server-{datetime.now().date().isoformat()}.log", 20))
            info = _probe_once(self.host, self.port, timeout=0.8)
            if info and info.get("ok") and info.get("app") == APP_ID:
                return
            time.sleep(0.15)
        self.stop()
        raise LauncherError(f"等待后端就绪超时（{int(READY_TIMEOUT)} 秒）。日志：{LAUNCHER_LOG}")

    def alive(self) -> bool:
        return bool(self.owns and self.embedded and self.embedded.alive())

    def stop(self):
        if self.owns and self.embedded is not None:
            self.log("正在停止后端服务…")
            try:
                self.embedded.stop()
            finally:
                self.embedded = None
                self.owns = False
                remove_pid_file()
                self.log("后端服务已停止")


# ----------------------------------------------------------------------------
# 浏览器
# ----------------------------------------------------------------------------
def open_browser(url: str, log: Logger) -> bool:
    try:
        ok = webbrowser.open(url, new=2)
    except Exception as e:
        log(f"调用浏览器失败：{e}", "ERROR")
        return False
    log(f"已请求默认浏览器打开：{url}" + ("" if ok else "（系统未确认成功，可手动复制地址访问）"),
        "INFO" if ok else "WARN")
    return bool(ok)


# ----------------------------------------------------------------------------
# 环境自检
# ----------------------------------------------------------------------------
def collect_checks(host: str, port: int) -> list[dict]:
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = ""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    # 1. 运行环境
    if FROZEN:
        add("运行方式", True, f"独立 exe 启动器 v{APP_VERSION}（无需本机 Python）")
    else:
        ver = sys.version_info
        add("Python 版本", ver >= (3, 9), f"Python {ver.major}.{ver.minor}.{ver.micro}（{sys.executable}）")

    # 2. 目录（数据 / 日志）
    add("程序目录", True, f"{HOME_DIR}{'' if _dir_writable(LAUNCHER_DIR) else '（程序目录不可写，已回退到用户目录）'}")
    add("资源目录", WEB_DIR.is_dir(), str(WEB_DIR))

    # 3. 后端模块（exe 已内置；源码模式检查当前解释器）
    if FROZEN:
        try:
            prepare_backend_env()
            setup_backend_logging()
            import server as backend  # noqa: WPS433
            result = backend.run_selfcheck()
            for c in result["checks"]:
                add(c["name"], c["ok"], c["detail"])
        except Exception as e:  # noqa: BLE001
            add("内置后端自检", False, f"{e}")
    else:
        miss = missing_modules()
        if miss:
            add("后端依赖", False, "当前解释器缺少：" + ", ".join(miss) + "（启动时会自动创建 .venv 并安装）")
        else:
            try:
                prepare_backend_env()
                import server as backend  # noqa: WPS433
                for c in backend.run_selfcheck()["checks"]:
                    add(c["name"], c["ok"], c["detail"])
            except Exception as e:  # noqa: BLE001
                add("后端自检", False, f"{e}")

    # 4. 端口 / 实例（起始端口被占用但能自动顺延属于正常情况，不判失败）
    state = probe_port(host, port)
    desc = {"ours": f"已有同版本本服务在 {port} 端口运行（启动时直接复用）",
            "foreign": f"{port} 端口被其它程序或旧版本服务占用",
            "free": f"{port} 端口空闲"}
    port_ok = True
    if state == "foreign":
        for p in range(port + 1, port + PORT_SCAN_RANGE):
            if probe_port(host, p) != "foreign":
                desc["foreign"] += f"，启动时自动顺延到 {p} 端口"
                break
        else:
            desc["foreign"] += f"（{port}-{port + PORT_SCAN_RANGE - 1} 均不可用，请用 --port 指定其它端口）"
            port_ok = False
    add("端口状态", port_ok, desc[state])

    return checks


def cmd_check(args) -> int:
    ensure_stdio()
    lines: list[str] = []

    def out(s: str = ""):
        lines.append(s)
        try:
            print(s, flush=True)
        except Exception:
            pass

    out("SSH Web 工作台 · 运行环境自检")
    out("=" * 52)
    out(f"启动器版本 : v{APP_VERSION}    模式 : {'独立 exe' if FROZEN else 'Python 源码'}")
    out(f"数据目录   : {DATA_DIR}")
    out(f"日志目录   : {LOG_DIR}")
    out("-" * 52)
    checks = collect_checks(args.host, args.port)
    for c in checks:
        out(f"[{'通过' if c['ok'] else '失败'}] {c['name']}：{c['detail']}")
    ok = all(c["ok"] for c in checks)
    out("-" * 52)
    out("自检结果：" + ("全部通过，可以正常启动" if ok else "存在未通过项，请根据上方提示处理"))
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        SELFCHECK_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass
    if FROZEN and not args.no_msgbox:
        failed = [c for c in checks if not c["ok"]]
        summary = "全部通过，可以正常启动。" if ok else "以下项目未通过：\n" + "\n".join(
            f"· {c['name']}：{c['detail']}" for c in failed)
        show_message("SSH 工作台 · 环境自检", summary + f"\n\n详细结果已写入：\n{SELFCHECK_FILE}", error=not ok)
    return 0 if ok else 1


# ----------------------------------------------------------------------------
# 停止
# ----------------------------------------------------------------------------
def cmd_stop(args) -> int:
    data = read_pid_file()
    if data and data.get("port"):
        host = data.get("host") or DEFAULT_HOST
        port = int(data["port"])
        if probe_port(host, port) == "ours":
            try:
                req = urllib.request.Request(f"http://{_target_host(host)}:{port}/api/shutdown", method="POST")
                with _OPENER.open(req, timeout=3) as resp:
                    resp.read()
            except Exception:
                pass
            deadline = time.time() + 6
            while time.time() < deadline:
                if probe_port(host, port) != "ours":
                    remove_pid_file()
                    print(f"已停止本地服务（端口 {port}）")
                    return 0
                time.sleep(0.25)
    pid = int(data.get("pid", 0)) if data else 0
    if pid and pid_alive(pid):
        kill_pid(pid)
        remove_pid_file()
        print(f"已结束服务进程 PID {pid}")
        return 0
    if _probe_once(DEFAULT_HOST, DEFAULT_PORT):
        print("检测到 8765 端口上有本服务在运行，但没有找到 PID 记录；可在页面右上角点击「退出服务」，或手动结束对应进程。")
        return 1
    print("没有正在运行的服务")
    return 0


# ----------------------------------------------------------------------------
# 启动主流程
# ----------------------------------------------------------------------------
def run_app(args) -> int:
    ensure_stdio()
    log = Logger()
    mode = "exe" if FROZEN else "python"
    log(f"===== 启动器 v{APP_VERSION} 启动（{mode} 模式，PID {os.getpid()}，目录 {HOME_DIR}）=====")

    try:
        bootstrap_source_mode(log)
    except LauncherError as e:
        log(f"运行环境准备失败：{e}", "ERROR")
        if FROZEN:
            show_message("SSH 工作台启动失败", f"运行环境准备失败：\n{e}\n\n日志：{LAUNCHER_LOG}", error=True)
        return 1

    core = LauncherCore(args.host, args.port, log)
    try:
        state = core.start()
    except Exception as e:  # noqa: BLE001
        log(f"启动失败：{e}", "ERROR")
        if FROZEN:
            show_message("SSH 工作台启动失败", f"{e}\n\n完整日志：{LAUNCHER_LOG}", error=True)
        return 1

    opened = False
    if not args.no_browser:
        opened = open_browser(core.url, log)
        if not opened and FROZEN:
            show_message("SSH 工作台已启动",
                         f"本地后端已启动，但未能自动打开浏览器。\n请手动在浏览器访问：\n{core.url}", error=False)

    if state == "existing":
        log("已复用运行中的实例，启动器退出")
        return 0

    log(f"SSH Web 工作台已启动：{core.url}  （日志目录：{LOG_DIR}）")
    try:
        while core.alive():
            time.sleep(0.4)
    except KeyboardInterrupt:
        log("收到中断信号，正在退出…")
    finally:
        core.stop()
    log("启动器已退出")
    return 0


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="SSH Web 工作台 启动器")
    ap.add_argument("--host", default=DEFAULT_HOST, help="监听地址（默认 127.0.0.1）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="起始端口（默认 8765，被占用时自动顺延）")
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    ap.add_argument("--stop", action="store_true", help="停止正在运行的本地服务")
    ap.add_argument("--check", action="store_true", help="运行环境自检后退出")
    ap.add_argument("--no-msgbox", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--version", action="store_true", help="显示版本号")
    args = ap.parse_args()

    if args.version:
        ensure_stdio()
        print(f"SSH Web Workbench Launcher v{APP_VERSION}")
        return 0
    if args.check:
        return cmd_check(args)
    if args.stop:
        return cmd_stop(args)
    return run_app(args)


if __name__ == "__main__":
    sys.exit(main())
