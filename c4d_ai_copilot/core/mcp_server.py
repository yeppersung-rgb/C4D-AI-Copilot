"""
C4D AI Copilot — Unified Per-Instance HTTP Server
Binds to `127.0.0.1:0` (ephemeral port per Cinema 4D PID) and serves:
  - `/mcp`          JSON-RPC 2.0 MCP Server (strictly isolated per Cinema 4D process)
  - `/health`       Instance metadata
  - `/ui` & `/ui/*` Built-in dark-mode Web UI panel
  - `/api/*`        Local REST + SSE API for the Web UI panel
"""

import base64
import json
import mimetypes
import os
import queue
import tempfile
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import c4d_tools, chat_store, models, settings as settings_mod

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "c4d-ai-copilot-uploads")


class _AgentRun:
    def __init__(self, run_id):
        self.run_id = run_id
        self.queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.finished = False
        self.tool_calls = []

    def emit(self, event_type, payload):
        self.queue.put((event_type, payload))


class LocalMCPServer:
    """Ephemeral-port HTTP server hosting both MCP (/mcp) and the embedded Web UI (/ui, /api/*)."""

    def __init__(self, tool_executor=None):
        self._server = None
        self._thread = None
        self._port = 0
        self._running = False
        self._observer = None
        self._call_seq = 0
        self._seq_lock = threading.Lock()
        self._tool_executor = tool_executor or c4d_tools.execute_tool
        self.instance_name = f"c4d_copilot_{os.getpid()}"

        self._settings = settings_mod.load_settings(auto_detect=False)
        doc_info = c4d_tools.get_current_doc_info()
        self._chat_store = chat_store.ChatStore(doc_info.get("docPath", ""))
        self._runs = {}
        self._active_run_id = None
        self._pending_confirms = {}  # confirmId -> (threading.Event, dict)
        self._state_lock = threading.Lock()

    @property
    def port(self):
        return self._port

    @property
    def running(self):
        return self._running

    @property
    def url(self):
        return f"http://127.0.0.1:{self._port}/mcp" if self._port else ""

    @property
    def ui_url(self):
        return f"http://127.0.0.1:{self._port}/ui" if self._port else ""

    def set_tool_observer(self, observer):
        self._observer = observer

    def sync_project_path(self, doc_path=""):
        with self._state_lock:
            if (doc_path or "") != (self._chat_store.doc_path or ""):
                self._chat_store.load_for_project(doc_path or "")

    def start(self):
        if self._running and self._server is not None:
            return self._port

        parent = self

        class UnifiedHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def _send_bytes(self, status_code, body, content_type="application/octet-stream"):
                self.send_response(status_code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status_code, payload):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status_code, body, "application/json; charset=utf-8")

            def _read_json_body(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                return json.loads(raw.decode("utf-8"))

            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)

                if path.rstrip("/") in ("", "/health"):
                    info = c4d_tools.get_current_doc_info()
                    self._send_json(200, {
                        "ok": True,
                        "instance": parent.instance_name,
                        "pid": os.getpid(),
                        "port": parent.port,
                        "docName": info.get("docName", ""),
                        "docPath": info.get("docPath", ""),
                        "c4dVersion": info.get("c4dVersion", ""),
                        "renderer": info.get("renderer", ""),
                    })
                    return

                if path == "/ui" or path == "/ui/":
                    self._serve_web_file("index.html")
                    return
                if path.startswith("/ui/"):
                    rel = path[len("/ui/"):]
                    self._serve_web_file(rel)
                    return

                if path.startswith("/api/preview/"):
                    fname = os.path.basename(urllib.parse.unquote(path[len("/api/preview/"):]))
                    for base_dir in (c4d_tools.PREVIEW_DIR, UPLOAD_DIR):
                        fpath = os.path.join(base_dir, fname)
                        if os.path.isfile(fpath):
                            mime = mimetypes.guess_type(fpath)[0] or "application/octet-stream"
                            with open(fpath, "rb") as f:
                                self._send_bytes(200, f.read(), mime)
                            return
                    self._send_json(404, {"ok": False, "error": "File not found"})
                    return

                if path == "/api/state":
                    self._send_json(200, parent._api_get_state())
                    return

                if path == "/api/settings":
                    self._send_json(200, {"ok": True, "settings": parent._settings})
                    return

                if path == "/api/models":
                    pid = (qs.get("provider") or [parent._settings.get("activeProvider", "gemini-cli")])[0]
                    self._send_json(200, {"ok": True, "provider": pid, "models": models.get_models_for_provider(pid)})
                    return

                if path == "/api/sessions":
                    only_cur = (qs.get("onlyCurrent") or ["0"])[0] in ("1", "true", "yes")
                    self._send_json(200, {
                        "ok": True,
                        "activeSessionId": parent._chat_store.session_id,
                        "sessions": parent._chat_store.list_sessions(only_current_project=only_cur),
                    })
                    return

                if path == "/api/cli/status":
                    out = {}
                    for cid in ("gemini-cli", "claude-cli", "codex-cli"):
                        custom_bin = (parent._settings.get("providers") or {}).get(cid, {}).get("binaryPath")
                        out[cid] = settings_mod.check_cli_auth_status(cid, custom_bin)
                    self._send_json(200, {"ok": True, "statuses": out})
                    return

                if path == "/api/chat/stream":
                    run_id = (qs.get("runId") or [""])[0]
                    run = parent._runs.get(run_id)
                    if not run:
                        self._send_json(404, {"ok": False, "error": "Run not found"})
                        return
                    self._handle_sse_stream(run)
                    return

                self._send_json(404, {"ok": False, "error": "Not found"})

            def _serve_web_file(self, rel_path):
                safe_rel = os.path.normpath(rel_path).lstrip("\\/")
                if ".." in safe_rel.split(os.sep):
                    self._send_json(403, {"ok": False, "error": "Forbidden"})
                    return
                full = os.path.join(WEB_DIR, safe_rel)
                if not os.path.isfile(full):
                    self._send_json(404, {"ok": False, "error": f"UI asset not found: {safe_rel}"})
                    return
                mime = mimetypes.guess_type(full)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in ("application/javascript", "application/json"):
                    mime = f"{mime}; charset=utf-8"
                with open(full, "rb") as f:
                    self._send_bytes(200, f.read(), mime)

            def _handle_sse_stream(self, run):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                try:
                    while True:
                        try:
                            evt_type, payload = run.queue.get(timeout=15.0)
                        except queue.Empty:
                            if run.finished:
                                break
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                            continue
                        chunk = f"event: {evt_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        self.wfile.write(chunk.encode("utf-8"))
                        self.wfile.flush()
                        if evt_type in ("done", "error"):
                            break
                except Exception:
                    pass

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path

                if path == "/mcp":
                    try:
                        msg = self._read_json_body()
                    except Exception as exc:
                        self._send_json(400, {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": f"Parse error: {exc}"},
                        })
                        return
                    resp = parent._handle_jsonrpc(msg)
                    if resp is None:
                        self.send_response(202)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self._send_json(200, resp)
                    return

                try:
                    body = self._read_json_body()
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                    return

                if path == "/api/settings":
                    parent._settings = settings_mod.save_settings(body)
                    self._send_json(200, {"ok": True, "settings": parent._settings})
                    return

                if path == "/api/models/fetch":
                    pid = body.get("provider") or parent._settings.get("activeProvider", "gemini-cli")
                    cfg = body.get("config") or (parent._settings.get("providers") or {}).get(pid) or {}
                    self._send_json(200, models.fetch_live_models(pid, cfg))
                    return

                if path == "/api/provider/test":
                    from . import providers
                    pid = body.get("provider") or parent._settings.get("activeProvider", "gemini-cli")
                    cfg = body.get("config") or (parent._settings.get("providers") or {}).get(pid) or {}
                    self._send_json(200, providers.test_provider_connection(pid, cfg))
                    return

                if path == "/api/cli/install":
                    cid = body.get("cliType") or ""
                    self._send_json(200, settings_mod.install_cli_package(cid))
                    return

                if path == "/api/cli/login":
                    cid = body.get("cliType") or ""
                    custom_bin = body.get("binaryPath") or (parent._settings.get("providers") or {}).get(cid, {}).get("binaryPath")
                    self._send_json(200, settings_mod.run_cli_login(cid, custom_bin))
                    return

                if path == "/api/cli/logout":
                    cid = body.get("cliType") or ""
                    custom_bin = body.get("binaryPath") or (parent._settings.get("providers") or {}).get(cid, {}).get("binaryPath")
                    self._send_json(200, settings_mod.logout_cli(cid, custom_bin))
                    return

                if path == "/api/upload":
                    self._send_json(200, parent._api_upload_file(body))
                    return

                if path == "/api/chat/send":
                    self._send_json(200, parent._api_chat_send(body))
                    return

                if path == "/api/chat/stop":
                    self._send_json(200, parent._api_chat_stop())
                    return

                if path == "/api/chat/confirm":
                    cid = body.get("confirmId", "")
                    approved = bool(body.get("approved", False))
                    pair = parent._pending_confirms.get(cid)
                    if pair:
                        evt, holder = pair
                        holder["approved"] = approved
                        evt.set()
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/sessions/new":
                    info = c4d_tools.get_current_doc_info()
                    sid = parent._chat_store.new_session(info.get("docPath", ""))
                    self._send_json(200, {"ok": True, "sessionId": sid, "messages": []})
                    return

                if path == "/api/sessions/load":
                    sid = body.get("sessionId") or ""
                    ok = parent._chat_store.load_session(sid)
                    self._send_json(200, {
                        "ok": ok,
                        "sessionId": parent._chat_store.session_id,
                        "messages": parent._chat_store.messages,
                    })
                    return

                if path == "/api/sessions/delete":
                    sid = body.get("sessionId") or ""
                    parent._chat_store.delete_session(sid)
                    self._send_json(200, {
                        "ok": True,
                        "sessionId": parent._chat_store.session_id,
                        "messages": parent._chat_store.messages,
                    })
                    return

                self._send_json(404, {"ok": False, "error": "Not found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), UnifiedHandler)
        self._server.daemon_threads = True
        self._port = int(self._server.server_address[1])
        self._running = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self._port

    def stop(self):
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        self._running = False
        self._port = 0

    def _api_get_state(self):
        info = c4d_tools.get_current_doc_info()
        self.sync_project_path(info.get("docPath", ""))
        pid = self._settings.get("activeProvider", "gemini-cli")
        return {
            "ok": True,
            "pid": os.getpid(),
            "port": self._port,
            "instance": self.instance_name,
            "mcpUrl": self.url,
            "doc": info,
            "settings": self._settings,
            "activeProvider": pid,
            "models": models.get_models_for_provider(pid),
            "sessionId": self._chat_store.session_id,
            "messages": self._chat_store.messages,
            "running": self._active_run_id is not None and not self._runs.get(self._active_run_id, _AgentRun("")).finished,
        }

    def _api_upload_file(self, body):
        name = os.path.basename(str(body.get("name") or "attachment.png"))
        b64 = str(body.get("base64") or "")
        mime = str(body.get("mimeType") or mimetypes.guess_type(name)[0] or "application/octet-stream")
        if "," in b64 and b64.startswith("data:"):
            b64 = b64.split(",", 1)[1]
        if not b64:
            return {"ok": False, "error": "缺少文件内容"}
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        safe_name = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}_{name}"
        out_path = os.path.join(UPLOAD_DIR, safe_name)
        raw = base64.b64decode(b64)
        with open(out_path, "wb") as f:
            f.write(raw)
        return {
            "ok": True,
            "attachment": {
                "name": name,
                "path": out_path,
                "mimeType": mime,
                "size": len(raw),
                "previewUrl": f"/api/preview/{urllib.parse.quote(safe_name)}" if mime.startswith("image/") else "",
            },
        }

    def _api_chat_stop(self):
        if self._active_run_id and self._active_run_id in self._runs:
            self._runs[self._active_run_id].cancel_event.set()
        for _cid, (evt, holder) in list(self._pending_confirms.items()):
            holder["approved"] = False
            evt.set()
        return {"ok": True}

    def _api_chat_send(self, body):
        from . import providers

        text = str(body.get("text") or "").strip()
        attachments = body.get("attachments") or []
        if not text and not attachments:
            return {"ok": False, "error": "消息不能为空"}

        if self._active_run_id and self._active_run_id in self._runs:
            prev = self._runs[self._active_run_id]
            if not prev.finished:
                return {"ok": False, "error": "当前已有正在执行的任务，请先停止或等待完成。"}

        info = c4d_tools.get_current_doc_info()
        self.sync_project_path(info.get("docPath", ""))
        self._chat_store.append_message("user", text or "(附带参考文件)", attachments=attachments)

        run_id = f"run_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        run = _AgentRun(run_id)
        self._runs[run_id] = run
        self._active_run_id = run_id

        settings_snapshot = json.loads(json.dumps(self._settings))
        history_snapshot = list(self._chat_store.messages)
        provider_id = settings_snapshot.get("activeProvider", "gemini-cli")
        resume_id = self._chat_store.get_cli_session(provider_id)

        def _worker():
            try:
                def _on_text_delta(block_id, delta):
                    run.emit("text_delta", {"blockId": block_id, "delta": delta})

                def _on_text_block(block_id, content):
                    run.emit("text_block", {"blockId": block_id, "content": content})

                def _on_tool_start(call_id, name, args):
                    entry = {"id": call_id, "name": name, "args": args, "status": "running"}
                    run.tool_calls.append(entry)
                    run.emit("tool_start", entry)

                def _on_tool_end(call_id, name, args, result):
                    clean = result
                    preview_url = ""
                    if isinstance(result, dict):
                        clean = {k: v for k, v in result.items() if k != "_image"}
                        if result.get("previewFile"):
                            preview_url = f"/api/preview/{urllib.parse.quote(result['previewFile'])}"
                    payload = {
                        "id": call_id,
                        "name": name,
                        "ok": not (isinstance(result, dict) and result.get("ok") is False),
                        "result": clean,
                        "previewUrl": preview_url,
                    }
                    for tc in run.tool_calls:
                        if tc["id"] == call_id:
                            tc.update(payload)
                            tc["status"] = "done" if payload["ok"] else "error"
                            break
                    run.emit("tool_end", payload)

                def _confirm_script(code):
                    cid = f"cfm_{uuid.uuid4().hex[:8]}"
                    evt = threading.Event()
                    holder = {"approved": False}
                    self._pending_confirms[cid] = (evt, holder)
                    run.emit("confirm_script", {"confirmId": cid, "code": code})
                    evt.wait(timeout=300.0)
                    self._pending_confirms.pop(cid, None)
                    return bool(holder.get("approved", False))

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
                    cancel_event=run.cancel_event,
                    resume_session_id=resume_id,
                )
                reply_text = (res or {}).get("text", "")
                new_sid = (res or {}).get("sessionId", "")
                if new_sid:
                    self._chat_store.set_cli_session(provider_id, new_sid)
                self._chat_store.append_message("assistant", reply_text, tool_calls=run.tool_calls or None)
                run.emit("done", {"text": reply_text, "sessionId": self._chat_store.session_id})
            except Exception as exc:
                err_msg = str(exc)
                run.emit("error", {"error": err_msg})
            finally:
                run.finished = True
                if self._active_run_id == run_id:
                    self._active_run_id = None

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "runId": run_id}

    def _next_call_id(self):
        with self._seq_lock:
            self._call_seq += 1
            return f"mcp_{self._call_seq}"

    def _handle_jsonrpc(self, msg):
        if not isinstance(msg, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }

        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self.instance_name, "version": "1.1.0"},
                },
            }

        if method in ("notifications/initialized", "ping"):
            return {"jsonrpc": "2.0", "id": req_id, "result": {}} if req_id is not None else None

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": [
                        {
                            "name": t["name"],
                            "description": t["description"],
                            "inputSchema": t["inputSchema"],
                        }
                        for t in c4d_tools.TOOL_DEFINITIONS
                    ]
                },
            }

        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments") or {}
            call_id = self._next_call_id()
            obs = self._observer

            if obs and obs.get("confirm_script") and tool_name == "run_python":
                approved = obs["confirm_script"](tool_args.get("code", ""))
                if not approved:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        {"ok": False, "error": "User declined to execute this Python script."},
                                        ensure_ascii=False,
                                    ),
                                }
                            ],
                            "isError": True,
                        },
                    }

            if obs and obs.get("on_tool_start"):
                try:
                    obs["on_tool_start"](call_id, tool_name, tool_args)
                except Exception:
                    pass

            res = self._tool_executor(tool_name, tool_args)

            if obs and obs.get("on_tool_end"):
                try:
                    obs["on_tool_end"](call_id, tool_name, tool_args, res)
                except Exception:
                    pass

            content = []
            if isinstance(res, dict) and "_image" in res:
                img = res["_image"]
                rest = {k: v for k, v in res.items() if k != "_image"}
                content.append({"type": "text", "text": json.dumps(rest, ensure_ascii=False, indent=2)})
                content.append(
                    {"type": "image", "data": img["base64"], "mimeType": img.get("mimeType", "image/jpeg")}
                )
            else:
                content.append({"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)})

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": content, "isError": isinstance(res, dict) and res.get("ok") is False},
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


_GLOBAL_MCP_SERVER = None


def get_mcp_server():
    global _GLOBAL_MCP_SERVER
    if _GLOBAL_MCP_SERVER is None:
        _GLOBAL_MCP_SERVER = LocalMCPServer()
    return _GLOBAL_MCP_SERVER
