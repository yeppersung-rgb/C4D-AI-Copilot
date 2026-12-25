# C4D AI Copilot

原生可停靠在 **Cinema 4D（R25 / S26 / 2023 / 2024 / 2025+）** 界面中的多实例 AI 副驾驶与内置 MCP Server 插件，**零第三方 Python 依赖**，开箱即用。

与 **Blender AI Copilot / OpenAE Copilot / Nuke AI Copilot** 同源架构，补齐四大 DCC 软件 AI 副驾驶拼图。

---

## 核心特性

- **100% 原生停靠面板（`GeDialog`）+ 可选暗黑「独立大窗」**：
  - 通过顶部菜单 **`扩展 (Extensions) -> C4D AI Copilot`** 打开，可像对象管理器/属性管理器一样自由停靠到 C4D 任意布局并随布局保存（`RestoreLayout`）。
  - 内置 **对话 / 历史 / 设置** 三标签页：支持实时流式输出、文本自由选中复制、多行指令输入、工具调用状态、`render_preview` 预览图内联缩略图展示、选择参考图与 **一键粘贴剪贴板截图**。
  - 右上角提供可选「独立大窗」按钮，需要富文本 Markdown、代码块高亮或拖拽文件时可随时打开独立暗黑 Web 界面（共享同一会话）。
- **多开 Cinema 4D 彻底不打架**：
  - 每个 Cinema 4D 进程启动时向操作系统申请独立随机空闲端口（`127.0.0.1:<随机端口>`），按 PID 隔离 MCP 实例名（`c4d_copilot_<pid>`），退出时自动注销清理。
  - 按 `.c4d` 工程路径自动隔离保存聊天历史（全部仅存于本地 `~/.c4d-ai-copilot/`）。
- **三大账号免 API 登录（和 Blender / OpenAE / Nuke AI Copilot 一致）**：
  - **Google Gemini 账号**：Antigravity CLI (`agy`)
  - **Claude 账号**：Claude Code CLI (`claude`)
  - **OpenAI / ChatGPT 账号**：OpenAI Codex CLI (`codex`)
  - 设置页内置**一键安装、一键浏览器登录、实时状态检测、退出登录**。
- **五大 API Key 接口全兼容**：
  - **OpenRouter**、**OpenAI**、**Anthropic (Claude)**、**Google Gemini API**、**自定义 OpenAI 兼容接口**（DeepSeek、OneAPI 中转站、本地 Ollama / LM Studio 等），支持一键拉取最新模型列表与连接测试。
- **11 个专业 Cinema 4D 主线程内置工具 + 视觉自检**：
  - `scene_overview`、`get_object_info`、`create_objects`、`modify_objects`、`delete_objects`
  - `manage_materials`：支持 **Standard**、**Octane Universal PBR** 与 **Redshift 节点材质**（自动检测当前渲染器），一键调节 PBR 参数、贴图、自发光与材质赋予。
  - `create_objects` / `modify_objects`：除内置几何体、灯光、相机、生成器与 MoGraph 外，内置 **Octane**（`oct_light`、`oct_camera`、`oct_sky`、`oct_daylight`、`octane_object` 等标签）与 **Redshift** 快捷创建支持。
  - `manage_mograph`：一键创建/配置 **MoGraph Cloner**（网格/线性/放射/蜂窝/对象模式）并自动挂载与配置 **Plain / Random / Step / Shader / Delay / Formula** 效果器。
  - `run_python`：通过 `SpecialEventAdd` + `MessageData` 队列在 Cinema 4D 主线程 + `StartUndo/EndUndo` 撤销步内安全执行，报错自动 `DoUndo()` 回滚；支持在设置中开启「执行前弹窗确认」。
  - `render_preview`：支持 `octane_live`（毫秒级直抓当前进程 **Octane Live Viewer** 实时渲染画面；若 Live Viewer 未打开或处于 `[READY]` 未启动状态，自动非阻塞打开并启动实时渲染）、`viewport`（极速视口硬件预览）和 `render`（当前渲染器渲染）三模式，`auto` 模式在 Octane 工程下自动优先抓取 Live Viewer。
  - `gsg_library`：直接搜索并一键应用本地 **Greyscalegorilla Plus** 材质库（自动识别 BaseColor / Metallic / Roughness / Normal / Bump 五通道并自动连线到 Octane / Redshift / Standard）、HDRI 与 Gobos。
  - `list_plugins`：列出已安装的 Cinema 4D 插件与渲染器（Redshift / Octane / Arnold / Greyscalegorilla 等）。

---

## 隐私与安全说明

- 本插件**完全开源且无任何第三方后台服务器**，仓库中**不包含任何个人账号或密钥**。
- 你的 API Key、配置与聊天记录仅保存在你电脑本地的 `~/.c4d-ai-copilot/` 目录中；CLI 账号登录凭证由官方 CLI（`agy` / `claude` / `codex`）保存在各用户本机系统目录中。

---

## 安装与使用（Windows）

### 方式一：一键自动安装（推荐）
1. 双击根目录下的 **`一键安装.bat`**（会自动检测本机所有 Cinema 4D R25 / S26 / 2023 / 2024 / 2025+ 用户配置目录并安装到 `plugins\c4d_ai_copilot`）。
2. 重启 Cinema 4D，点击顶部菜单 **`扩展 (Extensions) -> C4D AI Copilot`**。
3. 切到面板 **`设置`** 页，登录你的账号或填入 API Key 即可开始对话。
4. 如需卸载，随时双击 **`一键卸载.bat`**。

### 方式二：手动安装
将 `c4d_ai_copilot` 整个文件夹复制到 Cinema 4D 的 `plugins` 目录（例如 `%APPDATA%\Maxon\Maxon Cinema 4D 2024_xxxxxxxx\plugins\c4d_ai_copilot`），重启 Cinema 4D 即可。
