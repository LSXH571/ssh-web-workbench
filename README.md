# SSH Web 工作台（SSH Web Workbench）

[![Version](https://img.shields.io/badge/version-V1.0.1-blue)](https://github.com/LSXH571/ssh-web-workbench)
[![License](https://img.shields.io/badge/license-MIT-green)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9%2B-yellow)](https://www.python.org/)

- 仓库地址：https://github.com/LSXH571/ssh-web-workbench
- 开源协议：MIT（见 [LICENSE](./LICENSE)）
- 第三方组件：见 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)

---

这个项目是我在日常模型训练时产生的想法。

很多刚上手的朋友并不会用 Jupyter 做训练，而又因为本地硬件条件的限制，只能去云平台租卡。常规的路子要么自己在 Jupyter 里一点点配环境、调参数，要么直接用平台预装好的训练镜像——但自带训练镜像的平台或实例，费用往往比没有现成镜像的要贵上不少。

于是就有了这个项目：**只需要 SSH 的主机地址、账号和密码（或私钥）**，就能快速在租来的机器上跑起训练。工具里已经内置了两个常用的训练器（丹炉）和三种常见的训练底模（联网拉取即可使用），并且布置好了对应训练器的网页 UI 操作界面，让你可以像在本地电脑或预装镜像里一样直接使用训练器，省去折腾 Jupyter 和环境配置的步骤。

当然，这个项目难免还会存在一些不足和 bug。我自己日常使用并排查过一段时间，目前我能看见的错误和漏洞已经补上了。如果您在使用过程中发现什么问题，欢迎在 [Issues](https://github.com/LSXH571/ssh-web-workbench/issues) 留言告诉我，我会进行修复；也欢迎您自己尝试修改、提交 PR 一起完善它。

以下是使用说明。

---

## 功能特性

- **机器自动适配**：自动探测远端 Linux 发行版、CPU 架构、登录用户与家目录（支持 root 与普通用户）、可写数据盘（如 `autodl-tmp`、`/workspace`）、Python / Node / git 环境、NVIDIA GPU 与图形桌面（XFCE / GNOME / KDE / 纯终端）。
- **内置训练器一键部署**：支持 AI Toolkit（MOSS-Image、Krea2 预设）与秋叶训练器 lora-scripts-next（Anima 预设），自动处理 Git 加速镜像、pip 镜像回退、便携 Node 构建与独立 Kohya 环境配置。
- **自定义训练器接入**：支持 Git 仓库拉取、上传 `.zip` / `.tar.gz` / `.tgz` / `.tar` 压缩包（防目录穿越安全解压）或登记远端已有目录，自动解析入口、端口、虚拟环境与模型/数据集目录，生成训练卡片与操作图标。
- **底模多源下载**：内置 Anima、MOSS-Image、Krea2-Raw 模型及配套组件，支持自动换源（ModelScope / hf-mirror / HuggingFace）、多线程分段下载、断点重试、受限仓库 HF Token，以及失败手动上传兜底。
- **路径与数据集自动同步**：底模下载后自动落位并写入预设路径；训练集上传后自动同步到训练器内部数据集目录。
- **完整远程工作台**：Web SSH 终端（断线自动重连）、文件管理（上传 / 断点续传 / 下载 / 在线编辑 / 图片预览）、训练参数预设开炉、训练日志与产物下载、内嵌 WebUI（本地端口映射）、noVNC 远程图形桌面（SSH 隧道）、链路测速、日志导出、明亮/暗色主题与统一细线 SVG 图标。

---

## 快速开始

### 方式一：Windows 独立启动器（推荐，无需安装 Python）

1. 下载 `ssh-web-workbench.zip`（仓库根目录或 Releases 中均可获取）并完整解压（exe 已内嵌 Python 运行时、依赖与前端资源，单文件也可独立运行，无需安装 Python）。
2. 双击 **`SSH工作台启动器.exe`**，自动启动本地服务并打开浏览器。
3. 默认起始地址为 `http://127.0.0.1:8765`（端口被占用时自动顺延）。

> 也可直接双击 `start.bat`：优先调用同目录 exe，缺失时自动回退到 Python 源码运行（自动创建 `.venv` 并安装依赖）。

### 方式二：源码运行（Windows / Linux / macOS，需 Python 3.9+）

```bash
git clone https://github.com/LSXH571/ssh-web-workbench.git
cd ssh-web-workbench

# 一键启动（自动检查并安装依赖到 .venv）
# Windows:
start.bat
# Linux / macOS:
bash start.sh

# 或手动安装后运行
python -m pip install -r requirements.txt
python launcher.py
```

### 启动器常用参数

exe 与 `python launcher.py` 参数完全一致（Windows 下将 `python launcher.py` 换成 `SSH工作台启动器.exe` 即可）：

```bash
python launcher.py                 # 启动服务并打开浏览器（默认起始端口 8765）
python launcher.py --port 9000     # 指定起始端口
python launcher.py --no-browser    # 只启动服务，不自动打开浏览器
python launcher.py --check         # 环境与依赖自检（写入 logs/selfcheck.log）
python launcher.py --stop          # 停止正在运行的本地服务
python launcher.py --version       # 查看版本号
```

- **单实例规则**：同版本服务已运行时直接复用并打开页面；端口上是其它版本或其它程序时自动顺延端口，避免误开旧页面。
- **数据与日志**：首次运行生成 `data/`（加密账户与本机密钥）和 `logs/`。若程序目录不可写，自动回退到 `%LOCALAPPDATA%\SSHWebWorkbench`（也可用环境变量 `SSHWB_HOME` 指定）。

---

## 使用流程（四步开炉）

1. **连接 SSH**：在「连接远程机器」中输入主机、端口、用户名与密码（或私钥），后台自动完成机器探测与路径初始化。
2. **准备训练器**：进入「训练器」标签页，点「内置丹炉拉取」一键部署；或点「其他训练器」通过 Git / 压缩包 / 远端目录添加自己的训练器。
3. **准备底模与数据集**：点「底模拉取」下载底模（受限仓库可填 HF Token；失败可换源重试或手动上传）；上传训练集后自动映射目录。
4. **开始训练**：选择预设（底模与数据集路径已自动填入）→ 开始训练。训练在远端后台运行，关闭浏览器不中断；日志与模型产物在对应页面查看和下载。

---

## 注意事项

1. **远端仅支持 Linux**：远端 shell、`.desktop` 与虚拟环境均按 Linux 设计；本机客户端支持 Windows、Linux、macOS。单个底模常达 6～26 GB，请预留足够远端磁盘空间。
2. **自定义训练器为启发式解析**：特殊仓库若未自动识别入口或端口，请手动填写「启动命令」和「端口」，或用「解析详情」重新解析、补装依赖。
3. **首次部署耗时**：安装 PyTorch / CUDA 依赖与构建 Node 前端通常需 5～20 分钟。无 root 且无免密 sudo 的普通用户若缺 `git`、`python3-venv` 等基础包，需先请管理员安装。
4. **安全提示**：本工具默认只监听 `127.0.0.1`，请勿改为 `0.0.0.0` 直接暴露到公网（页面可直接执行远端命令并读取已保存凭据）。HF Token 只发往 `huggingface.com` 与 `hf-mirror.com`（用于受限仓库鉴权）域名，不会发往 ModelScope 等其它站点，下载任务结束后自动清理临时配置。
5. **第三方模型与代码许可**：通过本工具拉取的 AI Toolkit、lora-scripts-next 及各类模型权重（Anima / MOSS / Krea2 等）版权归各自作者所有，商用或二次分发前请自行查阅并遵守其各自许可证与使用条款。
6. **远端桌面图标**：纯终端服务器不生成 `.desktop`（网页内功能不受影响）；GNOME / KDE 桌面首次双击图标可能需在右键菜单选择「允许启动」；noVNC 画面依赖远端 VNC 服务。

---

## 项目结构

```text
ssh-web-workbench/
├── SSH工作台启动器.exe   # Windows 独立启动器（PyInstaller 打包，与源码同版本）
├── launcher.py           # 启动器：依赖自检、建 .venv、端口顺延、内嵌服务与优雅退出
├── server.py             # FastAPI 后端：SSH/SFTP/终端/端口转发/账户加密/日志/自检
├── trainer.py            # 训练路由：预设开炉、底模/数据集上传、产物下载、链路测速
├── machine_profile.py    # 机器自动探测（系统/磁盘/GPU/桌面/环境/已有训练器）
├── danlu_hub.py          # 丹炉中心：训练器拉取与解析、底模多源下载、桌面快捷方式生成
├── build_exe.py          # 一键重新打包独立 exe 的脚本
├── requirements.txt      # Python 依赖清单
├── start.bat / start.sh  # 一键启动脚本
├── LICENSE               # MIT 许可证（Copyright (c) 2026 LSXH571）
└── THIRD_PARTY_NOTICES.md # 第三方组件与开源许可证说明
```

## 开发与重新打包

修改代码后可一键重新打包独立 exe（Windows）：

```bash
python -m pip install pyinstaller
python build_exe.py
```

脚本会校验 `launcher.py` 与 `server.py` 版本一致、运行 `--version` 校验产物，并自动清理 `build/`、`dist/` 与 `.spec` 中间文件。

## 开源许可

本项目基于 [MIT License](./LICENSE) 开源，Copyright (c) 2026 **LSXH571**。

本项目使用了多个优秀的开源组件（FastAPI、Paramiko、Uvicorn、PyYAML、xterm.js、noVNC、Lucide Icons 等），各自许可证与版权声明详见 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)。

---

## 修改日志

### V1.0.1（2026-12-29）

对比仓库上一上传版本（v1.0.0），本次新增功能与修复如下：

**新增功能**
- **每十秒自动刷新（防卡死）**：训练器页面每 10 秒只原地更新当前组件数据，不刷新整页、不退出、不离开当前页、不断开 SSH、不打断输入；附「立即刷新当前组件」「防卡死自愈」按钮，内嵌 WebUI 切走时自动挂起省流。
- **产物批量下载与自选保存位置**：训练产物支持勾选后打包 ZIP 下载、中文文件名下载，并可在浏览器里选择保存到哪个本地文件夹。
- **训练器界面宽距自由调节**：拖动上方自动刷新栏下沿、左侧图标栏右沿的细条，可上下、左右调整训练器界面宽高；拖到边缘可收起面板，双击细条或点「默认布局」恢复原样，刷新后自动记忆位置。
- **Krea2 403 一键修复（本地优先 + 自动换源）**：点「修复 Krea2 403（本地优先+自动换源）」（启动 AI Toolkit 时也会自动执行）。训练加载权重时**先查本地**，有本地权重直接读本地文件；本地没有时**自动换源**，按 ModelScope（免授权）→ hf-mirror（带 HF Token）→ HuggingFace（带 HF Token）顺序下载到本地，落盘一次后后续直接用本地文件。

**问题修复与仓库补全**
- 修复 Krea2 改绑本地后仍反复报 `403 Cannot access gated repo`：原因是 AI Toolkit 网页表单里仍是旧仓库 ID `krea/Krea-2-Raw`，点保存/运行时会回写覆盖数据库。现已在训练加载代码（`krea2.py`，自动备份原文件）拦截并优先用本地权重，同时同步改绑数据库和已落盘的 `.job_config.json`（不动 Krea-2-Turbo 任务）。
- 修复内置丹炉拉取、启动脚本模板变量未替换、执行时输出字面量 `{_q(...)}` 导致脚本出错的问题。
- 修复训练器页面卡顿与并发操作偶发死锁的问题。
- 补回仓库上一上传版漏传的 `ssh-web-workbench/trainer.py`（缺失会导致源码运行报 `ModuleNotFoundError: No module named 'trainer'`），并补充 `.gitignore`（忽略 `data/` 账号凭据、`logs/` 日志等）与 `.gitattributes`。
- 版本号统一更新为 `V1.0.1`（`server.py`、`launcher.py`、`start.bat` 及重新打包的 `SSH工作台启动器.exe`），包内不含任何账号、密码或运行日志。
