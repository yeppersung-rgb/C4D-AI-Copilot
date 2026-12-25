"""
C4D AI Copilot — Native GeDialog State Bridge
Bridges the native `c4d.gui.GeDialog` directly to the shared `LocalMCPServer`
(same settings, ChatStore, active agent run, tool events, and preview images).
"""

import os
import re
import subprocess
import sys
import threading
import time
import uuid

from . import c4d_tools, mcp_server, models, providers, settings as settings_mod


def prettify_markdown(text):
    """Strip raw Markdown syntax so text renders cleanly in native GeDialog labels/text boxes."""
    if not text:
        return ""
    lines = []
    for raw in str(text).replace("\r\n", "\n").split("\n"):
        s = raw
        if s.strip().startswith("```"):
            lines.append("────────────────────────")
            continue
        s = re.sub(r"^\s*#{1,6}\s+", "▪ ", s)
        s = re.sub(r"^\s*[-*]\s+", "• ", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
        s = re.sub(r"`([^`]+)`", r"\1", s)
        lines.append(s)
    return "\n".join(lines)


def grab_clipboard_image():
    """On Windows, save the current clipboard image to a temp PNG and return attachment dict."""
    if sys.platform != "win32":
        return {"ok": False, "error": "剪贴板截图粘贴目前仅支持 Windows，请使用「选图」添加图片。"}
    os.makedirs(mcp_server.UPLOAD_DIR, exist_ok=True)
    fname = f"clipboard_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.png"
    out_path = os.path.join(mcp_server.UPLOAD_DIR, fname)
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "Add-Type -AssemblyName System.Drawing; "
        "$img = [System.Windows.Forms.Clipboard]::GetImage(); "
        "if ($null -eq $img) { exit 2 }; "
        f"$img.Save('{out_path.replace(chr(39), chr(39)*2)}', [System.Drawing.Imaging.ImageFormat]::Png); "
        "exit 0"
    )
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        startupinfo=startupinfo,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        timeout=6.0,
    )
    if proc.returncode == 0 and os.path.isfile(out_path):
        return {
            "ok": True,
            "attachment": {
                "name": "剪贴板截图.png",
                "path": out_path,
                "mimeType": "image/png",
                "size": os.path.getsize(out_path),
            },
        }
    return {"ok": False, "error": "剪贴板中没有检测到图片（请先截图再点击贴截图）。"}


class NativeUIState:
    """Thread-safe state container rendered by Cinema 4D's native GeDialog."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.live_blocks = []  # list of [block_id, text]
        self.live_tools = []   # list of tool call dicts
        self.last_error = ""
        self.status_notice = ""
        self.pending_attachments = []
        self.pending_confirm = None  # {"confirmId": str, "code": str, "event": Event, "approved": bool}
        self.cli_statuses = {}
        self.cli_busy = ""
        self.api_test_msg = ""
        self.cancel_event = None
        self.version = 0  # Monotonic counter bumped on every UI-visible change

    def bump(self):
        with self.lock:
            self.version += 1

    def get_live_text(self):
        with self.lock:
            return "\n\n".join(txt for _bid, txt in self.live_blocks if txt).strip()

    def get_latest_preview_path(self):
        """Return the most recent render_preview imagePath from live or saved messages."""
        with self.lock:
            for tc in reversed(self.live_tools):
                p = tc.get("imagePath") or ""
                if p and os.path.isfile(p):
                    return p
        srv = mcp_server.get_mcp_server()
        for m in reversed(srv._chat_store.messages):
            for tc in reversed(m.get("toolCalls") or []):
                p = tc.get("imagePath") or (tc.get("result") or {}).get("imagePath", "")
                if p and os.path.isfile(p):
                    return p
        return ""

    def start_chat_turn(self, prompt_text):
        srv = mcp_server.get_mcp_server()
        text = (prompt_text or "").strip()
        with self.lock:
            if self.running:
                return {"ok": False, "error": "当前正在生成中，请先停止或等待完成。"}
            atts = list(self.pending_attachments)
            if not text and not atts:
                return {"ok": False, "error": "请输入指令或附加参考图。"}
            self.pending_attachments.clear()
            self.running = True
            self.live_blocks = []
            self.live_tools = []
            self.last_error = ""
            self.status_notice = ""
            self.cancel_event = threading.Event()
            self.version += 1

        info = c4d_tools.get_current_doc_info()
        srv.sync_project_path(info.get("docPath", ""))
        srv._chat_store.append_message("user", text or "(附带参考文件)", attachments=atts)

        settings_snapshot = settings_mod.deep_merge(settings_mod.DEFAULT_SETTINGS, srv._settings)
        history_snapshot = list(srv._chat_store.messages)
        provider_id = settings_snapshot.get("activeProvider", "gemini-cli")
        resume_id = srv._chat_store.get_cli_session(provider_id)
        cancel_evt = self.cancel_event

        def _worker():
            try:
                def _on_text_delta(block_id, delta):
                    with self.lock:
                        for pair in self.live_blocks:
                            if pair[0] == block_id:
                                pair[1] += delta
                                break
                        else:
                            self.live_blocks.append([block_id, delta])
                        self.version += 1

                def _on_text_block(block_id, content):
                    with self.lock:
                        for pair in self.live_blocks:
                            if pair[0] == block_id:
                                pair[1] = content
                                break
                        else:
                            self.live_blocks.append([block_id, content])
                        self.version += 1

                def _on_tool_start(call_id, name, args):
                    with self.lock:
                        self.live_tools.append({
                            "id": call_id,
                            "name": name,
                            "args": args,
                            "status": "running",
                            "imagePath": "",
                        })
                        self.version += 1

                def _on_tool_end(call_id, name, args, result):
                    ok = not (isinstance(result, dict) and result.get("ok") is False)
                    img_path = result.get("imagePath", "") if isinstance(result, dict) else ""
                    clean = {k: v for k, v in result.items() if k != "_image"} if isinstance(result, dict) else result
                    with self.lock:
                        for tc in self.live_tools:
                            if tc["id"] == call_id:
                                tc["status"] = "done" if ok else "error"
                                tc["ok"] = ok
                                tc["imagePath"] = img_path
                                tc["result"] = clean
                                break
                        self.version += 1

                def _confirm_script(code):
                    evt = threading.Event()
                    holder = {"confirmId": f"cfm_{uuid.uuid4().hex[:8]}", "code": code, "event": evt, "approved": False}
                    with self.lock:
                        self.pending_confirm = holder
                        self.version += 1
                    evt.wait(timeout=300.0)
                    with self.lock:
                        approved = bool(holder.get("approved", False))
                        self.pending_confirm = None
                        self.version += 1
                    return approved

                res = providers.run_agent_turn(
                    settings_snapshot,
                    history_snapshot,
                    callbacks={
                        "on_text_delta": _on_text_delta,
                        "on_text_block": _on_text_block,
                        "on_tool_start": _on_tool_start,
                        "on_tool_end": _on_tool_end,
                        "confirm_script": _confirm_script,
                    },
                    cancel_event=cancel_evt,
                    resume_session_id=resume_id,
                )
                reply_text = (res or {}).get("text", "")
                new_sid = (res or {}).get("sessionId", "")
                if new_sid:
                    srv._chat_store.set_cli_session(provider_id, new_sid)
                with self.lock:
                    tools_done = list(self.live_tools)
                srv._chat_store.append_message("assistant", reply_text, tool_calls=tools_done or None)
            except Exception as exc:
                with self.lock:
                    self.last_error = str(exc)
            finally:
                with self.lock:
                    self.running = False
                    self.live_blocks = []
                    self.live_tools = []
                    self.cancel_event = None
                    self.version += 1

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True}

    def stop_chat(self):
        with self.lock:
            if self.cancel_event is not None:
                self.cancel_event.set()
            if self.pending_confirm is not None:
                self.pending_confirm["approved"] = False
                self.pending_confirm["event"].set()
            self.version += 1

    def resolve_confirm(self, approved):
        with self.lock:
            if self.pending_confirm is not None:
                self.pending_confirm["approved"] = bool(approved)
                self.pending_confirm["event"].set()
                self.version += 1

    def refresh_cli_statuses_async(self):
        srv = mcp_server.get_mcp_server()

        def _job():
            out = {}
            for cid in ("gemini-cli", "claude-cli", "codex-cli"):
                cbin = (srv._settings.get("providers") or {}).get(cid, {}).get("binaryPath")
                out[cid] = settings_mod.check_cli_auth_status(cid, cbin)
            with self.lock:
                self.cli_statuses = out
                self.version += 1

        threading.Thread(target=_job, daemon=True).start()


_NATIVE_STATE = None


def get_native_state():
    global _NATIVE_STATE
    if _NATIVE_STATE is None:
        _NATIVE_STATE = NativeUIState()
    return _NATIVE_STATE
