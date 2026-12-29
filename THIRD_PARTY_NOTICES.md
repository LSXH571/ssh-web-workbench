# Third-Party Notices / 第三方组件与开源许可证说明

SSH Web Workbench 由 **LSXH571** 以 MIT License 发布（见根目录 [LICENSE](./LICENSE)，`Copyright (c) 2026 LSXH571`）。

本项目包含或运行时调用了以下第三方开源组件与外部服务。各组件版权归其原作者所有，遵循其各自的许可证条款。

---

## 一、Python 后端与运行时依赖

通过 `requirements.txt` 安装，或由 `SSH工作台启动器.exe` 使用 PyInstaller 打包内置：

| 组件 | 项目地址 | 许可证 |
| --- | --- | --- |
| FastAPI | https://github.com/fastapi/fastapi | MIT |
| Starlette | https://github.com/encode/starlette | BSD-3-Clause |
| Pydantic | https://github.com/pydantic/pydantic | MIT |
| Uvicorn | https://github.com/encode/uvicorn | BSD-3-Clause |
| Paramiko | https://github.com/paramiko/paramiko | LGPL-2.1 |
| websockets | https://github.com/python-websockets/websockets | BSD-3-Clause |
| python-multipart | https://github.com/Kludex/python-multipart | Apache-2.0 |
| cryptography | https://github.com/pyca/cryptography | Apache-2.0 OR BSD-3-Clause |
| PyYAML | https://github.com/yaml/pyyaml | MIT |
| Python 解释器（内嵌于 exe） | https://www.python.org/ | PSF-2.0 |

`uvicorn[standard]` 等间接依赖（如 `anyio`、`httptools`、`uvloop`、`watchfiles` 等）同样遵循其各自开源许可证。PyInstaller 运行时遵循 GPL-2.0-or-later **并附带 Bootloader 特殊例外条款**（允许与闭源/独立许可程序打包分发），项目地址：https://pyinstaller.org/ 。

---

## 二、随项目分发的前端与图标组件

### 1. xterm.js（含 `@xterm/addon-fit`）
- 位置：`web/vendor/xterm/`
- 项目地址：https://github.com/xtermjs/xterm.js
- 许可证：MIT License

```text
Copyright (c) 2017-2019 The xterm.js authors. All rights reserved.
Copyright (c) 2014-2016 SourceLair Private Company (https://www.sourcelair.com)
Copyright (c) 2012-2013 Christopher Jeffrey (https://github.com/chjj/)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

### 2. noVNC
- 位置：`web/vendor/novnc/`
- 项目地址：https://github.com/novnc/noVNC
- 许可证：Mozilla Public License 2.0（MPL-2.0），许可证文件见 `web/vendor/novnc/LICENSE.txt` 及 https://mozilla.org/MPL/2.0/
- 说明：本项目的 noVNC 核心库文件（`web/vendor/novnc/lib/`）保持上游原始源码形式、未做修改。MPL-2.0 覆盖文件的对应源码可通过上述上游仓库及本仓库直接获取。

### 3. pako（noVNC 内置压缩库）
- 位置：`web/vendor/novnc/vendor/pako/`
- 项目地址：https://github.com/nodeca/pako
- 许可证：MIT License（`Copyright (c) 2014-2017 by Vitaly Puzrin and Andrei Tuputcyn`，许可全文同上方 MIT 文本）。

### 4. Lucide Icons
- 位置：`web/js/app.js`（`ICON_SVGS` 内联路径）与 `web/index.html`（内联 SVG 图标）
- 项目地址：https://lucide.dev/ （https://github.com/lucide-icons/lucide）
- 许可证：ISC License

```text
Copyright (c) 2022-2026 Lucide Icons and Contributors

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
```

> 部分 Lucide 图标源自 Feather Icons（MIT License, `Copyright (c) 2013-2017 Cole Bemis`），其许可同样满足要求。
> 远端 `.desktop` 桌面图标 PNG 由 `trainer.py` 内置代码按几何线条程序化绘制，不包含第三方图标位图素材，遵循本项目 MIT 许可证。

---

## 三、按需拉取的第三方训练器与模型（不随本仓库分发）

本工具仅在用户主动点击下载/拉取时，从公网拉取以下第三方项目与模型权重。**它们不包含在本仓库或压缩包内**，其使用、修改与分发受各自许可证约束：

- **AI Toolkit**：https://github.com/ostris/ai-toolkit （遵循该仓库许可证）
- **lora-scripts-next（秋叶训练器）**：https://github.com/wochenlong/lora-scripts-next 及其安装的 Kohya 相关组件（遵循各仓库许可证）。本工具中的「秋叶训练器」从该 GitHub 上游仓库拉取代码。
- **模型权重**（Anima、MOSS-Image、Krea2 等）：托管于 HuggingFace / ModelScope，各模型遵循其模型卡片标注的许可证（如 Apache-2.0、Community License 等），**商用前请务必自行核对模型授权范围**。
- **用户自定义添加的 Git 仓库或压缩包训练器**：由用户自行提供来源与用途，须遵守对应作者许可。

## 四、第三方网络加速与镜像服务

本工具在默认配置下可能访问以下公共服务以提升下载成功率（均非本项目运营，可用性与安全性由各自服务方负责）：

- GitHub 加速代理：`ghfast.top`
- HuggingFace 镜像：`hf-mirror.com`、ModelScope（`modelscope.cn`）、HuggingFace 官方（`huggingface.co`）
- PyPI 镜像：清华大学开源软件镜像站（`pypi.tuna.tsinghua.edu.cn`），失败回退官方 PyPI

其中 HuggingFace Token 仅随请求发往 `huggingface.co` 及 HuggingFace 反向代理镜像 `hf-mirror.com`（用于受限仓库鉴权，hf-mirror 会将鉴权头转发给 HuggingFace），不会发送给 ModelScope 等其它第三方站点。
