"""
C4D AI Copilot — Native Dockable Cinema 4D GeDialog UI
Zero third-party dependencies. Compatible with Cinema 4D R25 / S26 / 2023 / 2024 / 2025+.

Features:
  - Dockable anywhere inside Cinema 4D's workspace (persists via RestoreLayout)
  - 3 native tabs: 对话 (Chat) / 历史 (History) / 设置 (Settings)
  - Real-time streaming transcript (selectable & copyable), inline render_preview thumbnail,
    multi-line prompt box, file picker, Windows clipboard screenshot paste,
    script confirmation banner, CLI account login manager, and 5 API Key providers
  - One-click「独立大窗」button to pop out the dark Web UI sharing the exact same session
"""

import mimetypes
import os
import threading

try:
    import c4d
    from c4d import gui
except ImportError:
    c4d = None
    gui = None

from core import (
    c4d_tools,
    mcp_server,
    models,
    native_bridge,
    providers,
    settings as settings_mod,
    window_helper,
)

# ---------------------------------------------------------------------------
# Widget IDs
# ---------------------------------------------------------------------------
ID_MAIN_TABS = 10000
ID_TAB_CHAT = 10001
ID_TAB_HISTORY = 10002
ID_TAB_SETTINGS = 10003

# Top bar
ID_PROVIDER_COMBO = 10101
ID_MODEL_COMBO = 10102
ID_BTN_REFRESH_MODELS = 10103
ID_BTN_NEW_CHAT = 10104
ID_BTN_COPY_REPLY = 10105
ID_BTN_COPY_MCP = 10106
ID_BTN_OPEN_WEB = 10107
ID_STATUS_LABEL = 10108

# Chat tab
ID_CONFIRM_GROUP = 10200
ID_CONFIRM_CODE = 10201
ID_BTN_CONFIRM_OK = 10202
ID_BTN_CONFIRM_NO = 10203

ID_CHIP_BASE = 10210  # 10210..10213
ID_CHAT_DISPLAY = 10220
ID_PREVIEW_AREA = 10221
ID_ATTACH_LABEL = 10222
ID_BTN_CLEAR_ATTACH = 10223
ID_PROMPT_INPUT = 10224
ID_BTN_ATTACH_FILE = 10225
ID_BTN_PASTE_IMG = 10226
ID_BTN_SEND = 10227
ID_BTN_STOP = 10228

# History tab
ID_HIST_ONLY_CURRENT = 10301
ID_BTN_HIST_REFRESH = 10302
ID_BTN_HIST_NEW = 10303
ID_HIST_LIST_GROUP = 10310
ID_HIST_LOAD_BASE = 11000  # 11000..11099
ID_HIST_DEL_BASE = 11100   # 11100..11199

# Settings tab — CLI accounts
ID_BTN_CLI_REFRESH = 10400
ID_CLI_STATUS_BASE = 10410   # +0, +1, +2
ID_CLI_INSTALL_BASE = 10420  # +0, +1, +2
ID_CLI_LOGIN_BASE = 10430    # +0, +1, +2
ID_CLI_LOGOUT_BASE = 10440   # +0, +1, +2
ID_CLI_USE_BASE = 10450      # +0, +1, +2

# Settings tab — API Keys
ID_API_PROVIDER_COMBO = 10501
ID_API_BASE_URL = 10502
ID_API_KEY = 10503
ID_API_MODEL = 10504
ID_BTN_API_FETCH = 10505
ID_BTN_API_TEST = 10506
ID_BTN_API_SAVE = 10507
ID_API_FEEDBACK = 10508

# Settings tab — General
ID_GEN_SECURITY = 10601
ID_GEN_LANGUAGE = 10602
ID_GEN_INSTRUCTIONS = 10603
ID_BTN_GEN_SAVE = 10604

PROVIDER_LIST = [
    ("gemini-cli", "Google 账号 (免 API · agy)"),
    ("claude-cli", "Claude 账号 (免 API · claude)"),
    ("codex-cli", "OpenAI 账号 (免 API · codex)"),
    ("openrouter", "OpenRouter API"),
    ("openai", "OpenAI API"),
    ("anthropic", "Anthropic (Claude) API"),
    ("gemini", "Google Gemini API"),
    ("custom", "自定义兼容接口 (DeepSeek/Ollama)"),
]

API_PROVIDER_LIST = [
    ("openrouter", "OpenRouter API"),
    ("openai", "OpenAI API"),
    ("anthropic", "Anthropic (Claude) API"),
    ("gemini", "Google Gemini API"),
    ("custom", "自定义 OpenAI 兼容接口"),
]

CLI_IDS = ["gemini-cli", "claude-cli", "codex-cli"]
CLI_TITLES = [
    "Google Gemini 账号 (agy)",
    "Claude 账号 (claude)",
    "OpenAI 账号 (codex)",
]

QUICK_CHIPS = [
    ("🔍 分析场景", "请先调用 scene_overview 分析我当前打开的 Cinema 4D 场景结构、物体、材质和渲染设置。"),
    ("🖼 视口诊断", "请调用 render_preview 截取当前视口预览图，帮我分析构图、打光和材质可以优化的地方。"),
    ("💡 三点布光", "请帮我搭建一套专业影棚三点布光（主光、辅光、轮廓光），最后渲染预览确认效果。"),
    ("🧊 MoGraph 阵列", "请创建一个圆角立方体并放进 MoGraph 克隆器（3x3x3 网格），添加随机效果器并渲染预览。"),
]


if gui is not None:

    class PreviewImageArea(gui.GeUserArea):
        """Renders the latest `render_preview` JPEG thumbnail inline inside GeDialog."""

        def __init__(self):
            super().__init__()
            self._bmp = None
            self._path = ""

        def set_image_path(self, path):
            path = path or ""
            if path == self._path:
                return
            self._path = path
            self._bmp = None
            if path and os.path.isfile(path):
                bmp = c4d.bitmaps.BaseBitmap()
                res, _is_movie = bmp.InitWith(path)
                if res == c4d.IMAGERESULT_OK:
                    self._bmp = bmp
            self.Redraw()

        def GetMinSize(self):
            return (260, 140 if self._bmp is not None else 24)

        def DrawMsg(self, x1, y1, x2, y2, msg):
            self.OffScreenOn()
            w = max(1, x2 - x1)
            h = max(1, y2 - y1)
            self.DrawSetPen(c4d.Vector(0.14, 0.15, 0.17))
            self.DrawRectangle(x1, y1, x2, y2)

            if self._bmp is None:
                self.DrawSetTextCol(c4d.Vector(0.55, 0.58, 0.64), c4d.COLOR_TRANS)
                self.DrawText("预览图区（调用 render_preview 后将在此内联显示）", x1 + 8, y1 + 4)
                return

            bw = max(1, self._bmp.GetBw())
            bh = max(1, self._bmp.GetBh())
            scale = min(float(w - 8) / float(bw), float(h - 8) / float(bh))
            dw = max(1, int(bw * scale))
            dh = max(1, int(bh * scale))
            dx = x1 + (w - dw) // 2
            dy = y1 + (h - dh) // 2
            self.DrawBitmap(self._bmp, dx, dy, dw, dh, 0, 0, bw, bh, c4d.BMP_NORMAL)


    class CopilotDialog(gui.GeDialog):
        """Native dockable Cinema 4D AI Copilot panel."""

        def __init__(self):
            super().__init__()
            self._preview_area = PreviewImageArea()
            self._model_ids = []
            self._history_session_ids = []
            self._last_version = -1
            self._last_confirm_id = ""
            self._last_doc_path = ""
            self._last_transcript = ""

        def _ensure_server(self):
            srv = mcp_server.get_mcp_server()
            if not srv.running:
                srv.start()
                threading.Thread(
                    target=lambda: providers.prewarm_cli_provider(srv._settings),
                    daemon=True,
                ).start()
            return srv

        def CreateLayout(self):
            self.SetTitle("C4D AI Copilot")

            # 1. Top controls row
            if self.GroupBegin(0, c4d.BFH_SCALEFIT, 5, 1, ""):
                self.GroupBorderSpace(6, 6, 6, 2)
                self.AddComboBox(ID_PROVIDER_COMBO, c4d.BFH_SCALEFIT, initw=170)
                for idx, (_pid, label) in enumerate(PROVIDER_LIST):
                    self.AddChild(ID_PROVIDER_COMBO, idx, label)
                self.AddButton(ID_BTN_NEW_CHAT, c4d.BFH_FIT, name="＋新对话")
                self.AddButton(ID_BTN_COPY_REPLY, c4d.BFH_FIT, name="复制回复")
                self.AddButton(ID_BTN_COPY_MCP, c4d.BFH_FIT, name="复制MCP")
                self.AddButton(ID_BTN_OPEN_WEB, c4d.BFH_FIT, name="独立大窗")
            self.GroupEnd()

            # 2. Model row
            if self.GroupBegin(0, c4d.BFH_SCALEFIT, 2, 1, ""):
                self.GroupBorderSpace(6, 0, 6, 2)
                self.AddComboBox(ID_MODEL_COMBO, c4d.BFH_SCALEFIT, initw=220)
                self.AddButton(ID_BTN_REFRESH_MODELS, c4d.BFH_FIT, name="刷新模型")
            self.GroupEnd()

            # 3. Status bar
            if self.GroupBegin(0, c4d.BFH_SCALEFIT, 1, 1, ""):
                self.GroupBorderSpace(6, 0, 6, 4)
                self.AddStaticText(ID_STATUS_LABEL, c4d.BFH_SCALEFIT, name="Cinema 4D · 连接中…")
            self.GroupEnd()

            # 4. Main Tabs
            if self.TabGroupBegin(ID_MAIN_TABS, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT):
                # --- TAB 1: CHAT ---
                if self.GroupBegin(ID_TAB_CHAT, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, 1, 0, "对话"):
                    self.GroupBorderSpace(6, 6, 6, 6)

                    # Quick chips row
                    if self.GroupBegin(0, c4d.BFH_SCALEFIT, 4, 1, ""):
                        for idx, (label, _prompt) in enumerate(QUICK_CHIPS):
                            self.AddButton(ID_CHIP_BASE + idx, c4d.BFH_SCALEFIT, name=label)
                    self.GroupEnd()

                    # Script confirmation group (hidden by default)
                    if self.GroupBegin(ID_CONFIRM_GROUP, c4d.BFH_SCALEFIT, 1, 0, ""):
                        self.AddStaticText(0, c4d.BFH_SCALEFIT, name="⚠ AI 请求执行 Python 脚本，请确认：")
                        self.AddMultiLineEditText(
                            ID_CONFIRM_CODE, c4d.BFH_SCALEFIT, inith=90,
                            style=c4d.DR_MULTILINE_READONLY | c4d.DR_MULTILINE_MONOSPACED,
                        )
                        if self.GroupBegin(0, c4d.BFH_SCALEFIT, 2, 1, ""):
                            self.AddButton(ID_BTN_CONFIRM_OK, c4d.BFH_SCALEFIT, name="✓ 允许执行")
                            self.AddButton(ID_BTN_CONFIRM_NO, c4d.BFH_SCALEFIT, name="✕ 拒绝")
                        self.GroupEnd()
                    self.GroupEnd()

                    # Chat transcript (read-only scrollable multiline)
                    self.AddMultiLineEditText(
                        ID_CHAT_DISPLAY,
                        c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT,
                        initw=380,
                        inith=300,
                        style=c4d.DR_MULTILINE_READONLY | c4d.DR_MULTILINE_WORDWRAP,
                    )

                    # Inline preview image thumbnail
                    self.AddUserArea(ID_PREVIEW_AREA, c4d.BFH_SCALEFIT, initw=360, inith=130)
                    self.AttachUserArea(self._preview_area, ID_PREVIEW_AREA)

                    # Attachments status row
                    if self.GroupBegin(0, c4d.BFH_SCALEFIT, 2, 1, ""):
                        self.AddStaticText(ID_ATTACH_LABEL, c4d.BFH_SCALEFIT, name="")
                        self.AddButton(ID_BTN_CLEAR_ATTACH, c4d.BFH_FIT, name="清空附件")
                    self.GroupEnd()

                    # Prompt input
                    self.AddMultiLineEditText(
                        ID_PROMPT_INPUT,
                        c4d.BFH_SCALEFIT,
                        initw=380,
                        inith=68,
                        style=c4d.DR_MULTILINE_WORDWRAP,
                    )

                    # Action buttons row
                    if self.GroupBegin(0, c4d.BFH_SCALEFIT, 4, 1, ""):
                        self.AddButton(ID_BTN_ATTACH_FILE, c4d.BFH_FIT, name="📎 选图")
                        self.AddButton(ID_BTN_PASTE_IMG, c4d.BFH_FIT, name="📋 贴截图")
                        self.AddButton(ID_BTN_STOP, c4d.BFH_FIT, name="⏹ 停止")
                        self.AddButton(ID_BTN_SEND, c4d.BFH_SCALEFIT, name="▶ 发送指令")
                    self.GroupEnd()
                self.GroupEnd()

                # --- TAB 2: HISTORY ---
                if self.GroupBegin(ID_TAB_HISTORY, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, 1, 0, "历史"):
                    self.GroupBorderSpace(6, 6, 6, 6)
                    if self.GroupBegin(0, c4d.BFH_SCALEFIT, 3, 1, ""):
                        self.AddCheckbox(ID_HIST_ONLY_CURRENT, c4d.BFH_LEFT, 120, 16, name="仅当前工程")
                        self.AddButton(ID_BTN_HIST_REFRESH, c4d.BFH_FIT, name="刷新")
                        self.AddButton(ID_BTN_HIST_NEW, c4d.BFH_FIT, name="＋新建对话")
                    self.GroupEnd()
                    if self.ScrollGroupBegin(0, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, c4d.SCROLLGROUP_VERT):
                        if self.GroupBegin(ID_HIST_LIST_GROUP, c4d.BFH_SCALEFIT | c4d.BFV_TOP, 1, 0, ""):
                            pass
                        self.GroupEnd()
                    self.GroupEnd()
                self.GroupEnd()

                # --- TAB 3: SETTINGS ---
                if self.GroupBegin(ID_TAB_SETTINGS, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, 1, 0, "设置"):
                    self.GroupBorderSpace(6, 6, 6, 6)
                    if self.ScrollGroupBegin(0, c4d.BFH_SCALEFIT | c4d.BFV_SCALEFIT, c4d.SCROLLGROUP_VERT):
                        if self.GroupBegin(0, c4d.BFH_SCALEFIT | c4d.BFV_TOP, 1, 0, ""):
                            # CLI Accounts
                            if self.GroupBegin(0, c4d.BFH_SCALEFIT, 2, 1, ""):
                                self.AddStaticText(0, c4d.BFH_SCALEFIT, name="【三大账号免 API 登录】")
                                self.AddButton(ID_BTN_CLI_REFRESH, c4d.BFH_FIT, name="刷新状态")
                            self.GroupEnd()

                            for idx, title in enumerate(CLI_TITLES):
                                if self.GroupBegin(0, c4d.BFH_SCALEFIT, 1, 0, title):
                                    self.GroupBorder(c4d.BORDER_GROUP_IN)
                                    self.GroupBorderSpace(6, 4, 6, 4)
                                    self.AddStaticText(ID_CLI_STATUS_BASE + idx, c4d.BFH_SCALEFIT, name="检测中…")
                                    if self.GroupBegin(0, c4d.BFH_SCALEFIT, 4, 1, ""):
                                        self.AddButton(ID_CLI_INSTALL_BASE + idx, c4d.BFH_FIT, name="一键安装")
                                        self.AddButton(ID_CLI_LOGIN_BASE + idx, c4d.BFH_FIT, name="浏览器登录")
                                        self.AddButton(ID_CLI_LOGOUT_BASE + idx, c4d.BFH_FIT, name="退出")
                                        self.AddButton(ID_CLI_USE_BASE + idx, c4d.BFH_SCALEFIT, name="设为默认")
                                    self.GroupEnd()
                                self.GroupEnd()

                            self.AddSeparatorH(0)

                            # API Key Providers
                            self.AddStaticText(0, c4d.BFH_SCALEFIT, name="【五大 API Key 接口】")
                            if self.GroupBegin(0, c4d.BFH_SCALEFIT, 2, 0, ""):
                                self.AddStaticText(0, c4d.BFH_LEFT, name="接口:")
                                self.AddComboBox(ID_API_PROVIDER_COMBO, c4d.BFH_SCALEFIT)
                                for idx, (_pid, label) in enumerate(API_PROVIDER_LIST):
                                    self.AddChild(ID_API_PROVIDER_COMBO, idx, label)

                                self.AddStaticText(0, c4d.BFH_LEFT, name="Base URL:")
                                self.AddEditText(ID_API_BASE_URL, c4d.BFH_SCALEFIT)

                                self.AddStaticText(0, c4d.BFH_LEFT, name="API Key:")
                                self.AddEditText(ID_API_KEY, c4d.BFH_SCALEFIT, editflags=c4d.EDITTEXT_PASSWORD)

                                self.AddStaticText(0, c4d.BFH_LEFT, name="模型 ID:")
                                self.AddEditText(ID_API_MODEL, c4d.BFH_SCALEFIT)
                            self.GroupEnd()

                            if self.GroupBegin(0, c4d.BFH_SCALEFIT, 3, 1, ""):
                                self.AddButton(ID_BTN_API_FETCH, c4d.BFH_FIT, name="拉取模型")
                                self.AddButton(ID_BTN_API_TEST, c4d.BFH_FIT, name="测试连接")
                                self.AddButton(ID_BTN_API_SAVE, c4d.BFH_SCALEFIT, name="保存并设为默认")
                            self.GroupEnd()
                            self.AddStaticText(ID_API_FEEDBACK, c4d.BFH_SCALEFIT, name="")

                            self.AddSeparatorH(0)

                            # General Settings
                            self.AddStaticText(0, c4d.BFH_SCALEFIT, name="【通用与安全设置】")
                            if self.GroupBegin(0, c4d.BFH_SCALEFIT, 2, 0, ""):
                                self.AddStaticText(0, c4d.BFH_LEFT, name="脚本安全:")
                                self.AddComboBox(ID_GEN_SECURITY, c4d.BFH_SCALEFIT)
                                self.AddChild(ID_GEN_SECURITY, 0, "自动执行（报错自动回滚）")
                                self.AddChild(ID_GEN_SECURITY, 1, "执行 Python 前弹窗确认")

                                self.AddStaticText(0, c4d.BFH_LEFT, name="回复语言:")
                                self.AddComboBox(ID_GEN_LANGUAGE, c4d.BFH_SCALEFIT)
                                self.AddChild(ID_GEN_LANGUAGE, 0, "简体中文")
                                self.AddChild(ID_GEN_LANGUAGE, 1, "English")

                                self.AddStaticText(0, c4d.BFH_LEFT, name="自定义指令:")
                                self.AddEditText(ID_GEN_INSTRUCTIONS, c4d.BFH_SCALEFIT)
                            self.GroupEnd()
                            self.AddButton(ID_BTN_GEN_SAVE, c4d.BFH_SCALEFIT, name="保存通用设置")
                        self.GroupEnd()
                    self.GroupEnd()
                self.GroupEnd()
            self.GroupEnd()
            return True

        def InitValues(self):
            srv = self._ensure_server()
            st = native_bridge.get_native_state()

            # Sync provider & model dropdowns
            active_pid = srv._settings.get("activeProvider", "gemini-cli")
            p_idx = 0
            for idx, (pid, _lbl) in enumerate(PROVIDER_LIST):
                if pid == active_pid:
                    p_idx = idx
                    break
            self.SetInt32(ID_PROVIDER_COMBO, p_idx)
            self._populate_models(active_pid)

            # Sync API settings fields
            self.SetInt32(ID_API_PROVIDER_COMBO, 0)
            self._load_api_fields(API_PROVIDER_LIST[0][0])

            # Sync General settings
            gen = srv._settings.get("general") or {}
            self.SetInt32(ID_GEN_SECURITY, 1 if gen.get("securityMode") == "confirm_scripts" else 0)
            self.SetInt32(ID_GEN_LANGUAGE, 1 if gen.get("language") == "en" else 0)
            self.SetString(ID_GEN_INSTRUCTIONS, gen.get("customInstructions", ""))

            self.HideElement(ID_CONFIRM_GROUP, True)
            self.Enable(ID_BTN_STOP, False)

            st.refresh_cli_statuses_async()
            self._refresh_history_list()
            self._refresh_ui(force=True)
            self.SetTimer(150)
            return True

        def _populate_models(self, provider_id):
            srv = self._ensure_server()
            self.FreeChildren(ID_MODEL_COMBO)
            mlist = models.get_models_for_provider(provider_id)
            cur_m = (srv._settings.get("providers") or {}).get(provider_id, {}).get("model", "")
            self._model_ids = []
            selected_idx = 0
            for idx, m in enumerate(mlist):
                mid = m.get("id", "")
                self._model_ids.append(mid)
                self.AddChild(ID_MODEL_COMBO, idx, m.get("label") or mid or "默认模型")
                if mid == cur_m:
                    selected_idx = idx
            if cur_m and cur_m not in self._model_ids:
                selected_idx = len(self._model_ids)
                self._model_ids.append(cur_m)
                self.AddChild(ID_MODEL_COMBO, selected_idx, cur_m)
            self.SetInt32(ID_MODEL_COMBO, selected_idx)

        def _load_api_fields(self, pid):
            srv = self._ensure_server()
            cfg = (srv._settings.get("providers") or {}).get(pid, {})
            self.SetString(ID_API_BASE_URL, cfg.get("baseUrl", ""))
            self.SetString(ID_API_KEY, cfg.get("apiKey", ""))
            self.SetString(ID_API_MODEL, cfg.get("model", ""))

        def _format_transcript(self, srv, st):
            msgs = srv._chat_store.messages
            with st.lock:
                is_running = st.running
                live_tools = list(st.live_tools)
                last_err = st.last_error
            live_text = st.get_live_text()

            if not msgs and not is_running:
                return (
                    "欢迎使用 C4D AI Copilot（原生停靠面板）！\n\n"
                    "• 在下方输入你的需求并点击「▶ 发送指令」，或直接点击上方快捷任务按钮。\n"
                    "• 切到「设置」页可一键登录 Google / Claude / OpenAI 账号，或配置五大 API Key。\n"
                    "• 点击右上角「独立大窗」可打开暗黑 Web 界面（支持 Markdown / 拖拽文件 / Ctrl+V 截图）。"
                )

            blocks = []
            for m in msgs[-30:]:
                role = m.get("role", "user")
                header = "【你】" if role == "user" else "【AI Copilot】"
                parts = [header]
                for a in m.get("attachments") or []:
                    parts.append(f"  📎 {a.get('name', '文件')}")
                for tc in m.get("toolCalls") or []:
                    mark = "✓" if tc.get("ok", True) else "✕"
                    parts.append(f"  [{mark} 工具: {tc.get('name', '')}]")
                body = native_bridge.prettify_markdown(m.get("content", ""))
                if body:
                    parts.append(body)
                blocks.append("\n".join(parts))

            if is_running:
                parts = ["【AI Copilot · 执行中…】"]
                for tc in live_tools:
                    st_str = "⏳" if tc.get("status") == "running" else ("✓" if tc.get("ok", True) else "✕")
                    parts.append(f"  [{st_str} 工具: {tc.get('name', '')}]")
                if live_text:
                    parts.append(native_bridge.prettify_markdown(live_text))
                else:
                    parts.append("正在思考并调用 Cinema 4D 工具…")
                blocks.append("\n".join(parts))

            if last_err:
                blocks.append(f"【错误】\n{last_err}")

            return "\n\n────────────────────────\n\n".join(blocks)

        def _refresh_history_list(self):
            srv = self._ensure_server()
            only_cur = self.GetBool(ID_HIST_ONLY_CURRENT)
            sessions = srv._chat_store.list_sessions(only_current_project=only_cur)[:30]
            self._history_session_ids = [s["id"] for s in sessions]

            self.LayoutFlushGroup(ID_HIST_LIST_GROUP)
            if not sessions:
                self.AddStaticText(0, c4d.BFH_SCALEFIT, name="暂无历史对话记录")
            else:
                for idx, s in enumerate(sessions):
                    is_cur = s["id"] == srv._chat_store.session_id
                    prefix = "● " if is_cur else "○ "
                    title = f"{prefix}{s.get('title', '对话')} ({s.get('docName', '未保存')} · {s.get('messageCount', 0)}条)"
                    if self.GroupBegin(0, c4d.BFH_SCALEFIT, 2, 1, ""):
                        self.AddButton(ID_HIST_LOAD_BASE + idx, c4d.BFH_SCALEFIT, name=title)
                        self.AddButton(ID_HIST_DEL_BASE + idx, c4d.BFH_FIT, name="删除")
                    self.GroupEnd()
            self.LayoutChanged(ID_HIST_LIST_GROUP)

        def _refresh_ui(self, force=False):
            srv = self._ensure_server()
            st = native_bridge.get_native_state()

            # Sync active document info
            info = c4d_tools.get_current_doc_info()
            doc_path = info.get("docPath", "")
            if doc_path != self._last_doc_path:
                self._last_doc_path = doc_path
                srv.sync_project_path(doc_path)
                force = True

            status_txt = f"{info.get('docName', 'Untitled.c4d')} · {info.get('renderer', 'Standard')} · PID {os.getpid()} · :{srv.port}"
            self.SetString(ID_STATUS_LABEL, status_txt)

            with st.lock:
                ver = st.version
                is_running = st.running
                pending_cfm = st.pending_confirm
                atts = list(st.pending_attachments)
                cli_statuses = dict(st.cli_statuses)
                cli_busy = st.cli_busy
                api_msg = st.api_test_msg

            if not force and ver == self._last_version:
                return
            self._last_version = ver

            # Transcript
            transcript = self._format_transcript(srv, st)
            if transcript != self._last_transcript:
                self._last_transcript = transcript
                self.SetString(ID_CHAT_DISPLAY, transcript)

            # Preview thumbnail
            self._preview_area.set_image_path(st.get_latest_preview_path())

            # Buttons state
            self.Enable(ID_BTN_SEND, not is_running)
            self.Enable(ID_BTN_STOP, is_running)

            # Attachments label
            if atts:
                names = ", ".join(a.get("name", "文件") for a in atts)
                self.SetString(ID_ATTACH_LABEL, f"📎 已附加 ({len(atts)}): {names}")
                self.Enable(ID_BTN_CLEAR_ATTACH, True)
            else:
                self.SetString(ID_ATTACH_LABEL, "")
                self.Enable(ID_BTN_CLEAR_ATTACH, False)

            # Script confirmation banner
            cfm_id = pending_cfm.get("confirmId", "") if pending_cfm else ""
            if cfm_id != self._last_confirm_id:
                self._last_confirm_id = cfm_id
                if pending_cfm:
                    self.SetString(ID_CONFIRM_CODE, pending_cfm.get("code", ""))
                    self.HideElement(ID_CONFIRM_GROUP, False)
                else:
                    self.HideElement(ID_CONFIRM_GROUP, True)
                self.LayoutChanged(ID_TAB_CHAT)

            # CLI statuses in Settings tab
            for idx, cid in enumerate(CLI_IDS):
                s = cli_statuses.get(cid)
                if cli_busy.startswith(f"{cid}:"):
                    txt = "正在执行中，请稍候（或留意浏览器授权窗口）…"
                elif not s:
                    txt = "点击「刷新状态」检测安装与登录状态"
                elif not s.get("installed"):
                    txt = "状态: 未安装（点击「一键安装」）"
                elif s.get("loggedIn"):
                    acct = s.get("account") or "已登录"
                    txt = f"状态: ✓ 已登录 ({acct})"
                else:
                    txt = "状态: 已安装但未登录（点击「浏览器登录」）"
                self.SetString(ID_CLI_STATUS_BASE + idx, txt)

            if api_msg:
                self.SetString(ID_API_FEEDBACK, api_msg)

        def Timer(self, msg):
            # Also pump main-thread queue as an extra safeguard
            c4d_tools.pump_main_thread_queue()
            self._refresh_ui(force=False)

        def Command(self, cid, msg):
            srv = self._ensure_server()
            st = native_bridge.get_native_state()

            if cid == ID_PROVIDER_COMBO:
                idx = self.GetInt32(ID_PROVIDER_COMBO)
                if 0 <= idx < len(PROVIDER_LIST):
                    pid = PROVIDER_LIST[idx][0]
                    srv._settings["activeProvider"] = pid
                    srv._settings = settings_mod.save_settings(srv._settings)
                    self._populate_models(pid)
                return True

            if cid == ID_MODEL_COMBO:
                idx = self.GetInt32(ID_MODEL_COMBO)
                pid = srv._settings.get("activeProvider", "gemini-cli")
                if 0 <= idx < len(self._model_ids):
                    srv._settings.setdefault("providers", {}).setdefault(pid, {})["model"] = self._model_ids[idx]
                    srv._settings = settings_mod.save_settings(srv._settings)
                return True

            if cid == ID_BTN_REFRESH_MODELS:
                pid = srv._settings.get("activeProvider", "gemini-cli")
                cfg = (srv._settings.get("providers") or {}).get(pid) or {}

                def _fetch_job():
                    r = models.fetch_live_models(pid, cfg)
                    st.api_test_msg = f"已同步 {len(r.get('models', []))} 个模型" if r.get("ok") else f"刷新失败: {r.get('error', '')}"
                    st.bump()

                threading.Thread(target=_fetch_job, daemon=True).start()
                self._populate_models(pid)
                return True

            if cid == ID_BTN_NEW_CHAT or cid == ID_BTN_HIST_NEW:
                info = c4d_tools.get_current_doc_info()
                srv._chat_store.new_session(info.get("docPath", ""))
                st.last_error = ""
                st.bump()
                self._refresh_history_list()
                self._refresh_ui(force=True)
                return True

            if cid == ID_BTN_COPY_REPLY:
                for m in reversed(srv._chat_store.messages):
                    if m.get("role") == "assistant" and m.get("content"):
                        c4d.CopyStringToClipboard(m["content"])
                        gui.MessageDialog("已复制最后一条 AI 回复到剪贴板。")
                        return True
                gui.MessageDialog("暂无可复制的 AI 回复。")
                return True

            if cid == ID_BTN_COPY_MCP:
                c4d.CopyStringToClipboard(srv.url)
                gui.MessageDialog(f"已复制当前 Cinema 4D 实例的 MCP 地址：\n{srv.url}")
                return True

            if cid == ID_BTN_OPEN_WEB:
                window_helper.open_copilot_window(srv.ui_url)
                return True

            if ID_CHIP_BASE <= cid < ID_CHIP_BASE + len(QUICK_CHIPS):
                prompt = QUICK_CHIPS[cid - ID_CHIP_BASE][1]
                st.start_chat_turn(prompt)
                self._refresh_ui(force=True)
                return True

            if cid == ID_BTN_SEND:
                text = (self.GetString(ID_PROMPT_INPUT) or "").strip()
                res = st.start_chat_turn(text)
                if res.get("ok"):
                    self.SetString(ID_PROMPT_INPUT, "")
                    self._refresh_ui(force=True)
                else:
                    gui.MessageDialog(res.get("error", "无法发送"))
                return True

            if cid == ID_BTN_STOP:
                st.stop_chat()
                self._refresh_ui(force=True)
                return True

            if cid == ID_BTN_ATTACH_FILE:
                fpath = c4d.storage.LoadDialog(title="选择参考图片或文件")
                if fpath and os.path.isfile(fpath):
                    mime = mimetypes.guess_type(fpath)[0] or "application/octet-stream"
                    with st.lock:
                        st.pending_attachments.append({
                            "name": os.path.basename(fpath),
                            "path": os.path.abspath(fpath),
                            "mimeType": mime,
                        })
                    st.bump()
                    self._refresh_ui(force=True)
                return True

            if cid == ID_BTN_PASTE_IMG:
                res = native_bridge.grab_clipboard_image()
                if res.get("ok") and res.get("attachment"):
                    with st.lock:
                        st.pending_attachments.append(res["attachment"])
                    st.bump()
                    self._refresh_ui(force=True)
                else:
                    gui.MessageDialog(res.get("error", "剪贴板无图片"))
                return True

            if cid == ID_BTN_CLEAR_ATTACH:
                with st.lock:
                    st.pending_attachments.clear()
                st.bump()
                self._refresh_ui(force=True)
                return True

            if cid == ID_BTN_CONFIRM_OK:
                st.resolve_confirm(True)
                self._refresh_ui(force=True)
                return True

            if cid == ID_BTN_CONFIRM_NO:
                st.resolve_confirm(False)
                self._refresh_ui(force=True)
                return True

            # History controls
            if cid in (ID_HIST_ONLY_CURRENT, ID_BTN_HIST_REFRESH):
                self._refresh_history_list()
                return True

            if ID_HIST_LOAD_BASE <= cid < ID_HIST_LOAD_BASE + len(self._history_session_ids):
                sid = self._history_session_ids[cid - ID_HIST_LOAD_BASE]
                if srv._chat_store.load_session(sid):
                    st.bump()
                    self._refresh_history_list()
                    self._refresh_ui(force=True)
                return True

            if ID_HIST_DEL_BASE <= cid < ID_HIST_DEL_BASE + len(self._history_session_ids):
                sid = self._history_session_ids[cid - ID_HIST_DEL_BASE]
                srv._chat_store.delete_session(sid)
                st.bump()
                self._refresh_history_list()
                self._refresh_ui(force=True)
                return True

            # CLI account controls
            if cid == ID_BTN_CLI_REFRESH:
                st.refresh_cli_statuses_async()
                return True

            for idx, cli_id in enumerate(CLI_IDS):
                if cid == ID_CLI_USE_BASE + idx:
                    srv._settings["activeProvider"] = cli_id
                    srv._settings = settings_mod.save_settings(srv._settings)
                    self.SetInt32(ID_PROVIDER_COMBO, idx)
                    self._populate_models(cli_id)
                    st.api_test_msg = f"已切换默认引擎为 {settings_mod.PROVIDER_LABELS.get(cli_id, cli_id)}"
                    st.bump()
                    return True

                action = None
                if cid == ID_CLI_INSTALL_BASE + idx:
                    action = "install"
                elif cid == ID_CLI_LOGIN_BASE + idx:
                    action = "login"
                elif cid == ID_CLI_LOGOUT_BASE + idx:
                    action = "logout"

                if action:
                    def _cli_worker(target_cid=cli_id, act=action):
                        with st.lock:
                            st.cli_busy = f"{target_cid}:{act}"
                        st.bump()
                        try:
                            cbin = (srv._settings.get("providers") or {}).get(target_cid, {}).get("binaryPath")
                            if act == "install":
                                r = settings_mod.install_cli_package(target_cid)
                                st.api_test_msg = "安装成功！" if r.get("ok") else f"安装失败: {r.get('error', '')}"
                            elif act == "login":
                                r = settings_mod.run_cli_login(target_cid, cbin)
                                st.api_test_msg = "登录成功！" if r.get("ok") else f"登录未完成: {r.get('error', '')}"
                            elif act == "logout":
                                settings_mod.logout_cli(target_cid, cbin)
                                st.api_test_msg = "已退出登录"
                        finally:
                            with st.lock:
                                st.cli_busy = ""
                            st.refresh_cli_statuses_async()
                            st.bump()

                    threading.Thread(target=_cli_worker, daemon=True).start()
                    return True

            # API settings controls
            if cid == ID_API_PROVIDER_COMBO:
                idx = self.GetInt32(ID_API_PROVIDER_COMBO)
                if 0 <= idx < len(API_PROVIDER_LIST):
                    self._load_api_fields(API_PROVIDER_LIST[idx][0])
                return True

            if cid in (ID_BTN_API_SAVE, ID_BTN_API_TEST, ID_BTN_API_FETCH):
                idx = self.GetInt32(ID_API_PROVIDER_COMBO)
                pid = API_PROVIDER_LIST[idx][0] if 0 <= idx < len(API_PROVIDER_LIST) else "openrouter"
                cfg = {
                    "baseUrl": (self.GetString(ID_API_BASE_URL) or "").strip(),
                    "apiKey": (self.GetString(ID_API_KEY) or "").strip(),
                    "model": (self.GetString(ID_API_MODEL) or "").strip(),
                }
                if cid == ID_BTN_API_SAVE:
                    srv._settings.setdefault("providers", {})[pid] = cfg
                    srv._settings["activeProvider"] = pid
                    srv._settings = settings_mod.save_settings(srv._settings)
                    for p_i, (p_k, _lbl) in enumerate(PROVIDER_LIST):
                        if p_k == pid:
                            self.SetInt32(ID_PROVIDER_COMBO, p_i)
                            break
                    self._populate_models(pid)
                    st.api_test_msg = f"已保存并设为默认: {settings_mod.PROVIDER_LABELS.get(pid, pid)}"
                    st.bump()
                    return True

                def _api_bg(action_id=cid, target_pid=pid, target_cfg=cfg):
                    st.api_test_msg = "正在测试连接…" if action_id == ID_BTN_API_TEST else "正在拉取模型列表…"
                    st.bump()
                    if action_id == ID_BTN_API_TEST:
                        r = providers.test_provider_connection(target_pid, target_cfg)
                        st.api_test_msg = r.get("message", "完成")
                    else:
                        r = models.fetch_live_models(target_pid, target_cfg)
                        st.api_test_msg = f"已拉取 {len(r.get('models', []))} 个模型" if r.get("ok") else f"拉取失败: {r.get('error', '')}"
                    st.bump()

                threading.Thread(target=_api_bg, daemon=True).start()
                return True

            if cid == ID_BTN_GEN_SAVE:
                srv._settings.setdefault("general", {}).update({
                    "securityMode": "confirm_scripts" if self.GetInt32(ID_GEN_SECURITY) == 1 else "auto",
                    "language": "en" if self.GetInt32(ID_GEN_LANGUAGE) == 1 else "zh",
                    "customInstructions": (self.GetString(ID_GEN_INSTRUCTIONS) or "").strip(),
                })
                srv._settings = settings_mod.save_settings(srv._settings)
                st.api_test_msg = "通用设置已保存！"
                st.bump()
                return True

            return True
