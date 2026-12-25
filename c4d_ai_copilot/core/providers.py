"""
C4D AI Copilot — Multi-Provider AI Agent Engine

Supports:
  Account Login (Zero API Key, Real-time NDJSON Streaming + Isolated Per-PID MCP):
    1. Google Gemini Account -> Antigravity CLI (`agy`)
    2. Claude Account        -> Claude Code CLI (`claude`)
    3. OpenAI Account        -> OpenAI Codex CLI (`codex`)
  API Key Providers (Direct In-Process Tool Calling — Zero Port Conflict):
    4. OpenRouter API
    5. OpenAI API
    6. Anthropic Claude API
    7. Google Gemini API
    8. Custom OpenAI-Compatible API (DeepSeek, OneAPI, Ollama, LM Studio, etc.)
"""

import atexit
import base64
import json
import mimetypes
import os
import re
import shutil
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import c4d_tools
from . import mcp_server as mcp_mod
from . import models as models_mod
from .settings import check_cli_auth_status, detect_cli_binary, run_cli_sync, save_settings, spawn_cli

MAX_AGENT_STEPS = 16

_REGISTERED_CLI_SERVERS = []
_REG_LOCK = threading.Lock()
_CLI_BIN_CACHE = {}
_CODEX_EXEC_FLAGS_CACHE = {}
_DIRECT_CALL_SEQ = 0

C4D_MCP_CHEATSHEET = "\n".join([
    "FAST CINEMA 4D MCP TOOL CHEAT-SHEET (call directly WITHOUT reading schema files first!):",
    "- scene_overview({ include_all_objects?: true, limit?: 150 }) -> .c4d path, version, renderer (Standard/Physical/Redshift/Octane/Arnold), res, fps, frameRange, activeCamera, selectedObjects, objects[], materials[], takes[]",
    "- get_object_info({ names?: [str] }) -> position, rotation_deg (HPB), scale, type, bbox, poly/point counts, tags, materials, children, animation tracks",
    "- create_objects({ objects: [{ type, name?, position?, rotation_deg?, scale?, parent?, size?, radius?, segments?, light_type?, color?, intensity?, temperature?, focal_length?, text?, count? }], undo_name? }) -> supports primitives, lights, cameras, MoGraph, Redshift (rs_light/rs_camera), and Octane (oct_light/oct_camera/oct_sky/oct_daylight)",
    "- modify_objects({ updates: [{ name, new_name?, position?, rotation_deg?, scale?, editor_visible?, render_visible?, parent?, add_tag?, params? }], undo_name? }) -> add_tag supports phong/target/compositing/redshift_object/octane_object/octane_camera/octane_light/octane_env",
    "- delete_objects({ names: [str] })",
    "- manage_materials({ name, type?: 'auto'|'standard'|'octane'|'redshift', assign_to?: [str], base_color?, metallic?, roughness?, ior?, transparency?, emission_color?, emission_strength?, image_path? })",
    "- manage_mograph({ cloner_name, mode?: 'grid'|'linear'|'radial'|'object'|'honeycomb', count?, size?, radius?, effectors?: [{ type, name?, position?, rotation_deg?, scale?, strength? }] })",
    "- run_python({ code: str, undo_name?: str, rollback_on_error?: true }) -> execute c4d Python on main thread inside doc.StartUndo()/EndUndo() with auto-rollback on error; set `result = ...`",
    "- render_preview({ mode?: 'auto'|'octane_live'|'viewport'|'render', max_width?: 1024, frame?: int, auto_start?: true, wait_sec?: 3.5 }) -> capture JPEG preview (auto grabs Octane Live Viewer & auto-opens/starts Live Viewer if closed or in [READY] state!) and return imagePath + image",
    "- list_plugins({ query?: str, limit?: 80 }) -> list installed Cinema 4D plugins & render engines (supports '|' OR)",
    "- gsg_library({ action: 'info'|'search_materials'|'apply_material'|'search_hdris'|'apply_hdri'|'search_gobos', query?, material_dir?, hdri_path?, assign_to?, type? }) -> browse & auto-wire local Greyscalegorilla Plus PBR materials (BaseColor/Metallic/Roughness/Normal/Bump) and HDRIs into Octane/Redshift/Standard!",
])


def _cleanup_registered_mcp_servers():
    """Remove this Cinema 4D process's ephemeral MCP registration from agy/codex on exit."""
    with _REG_LOCK:
        items = list(_REGISTERED_CLI_SERVERS)
        _REGISTERED_CLI_SERVERS.clear()
    for _cli_type, bin_path, inst_name in items:
        try:
            run_cli_sync(bin_path, ["mcp", "remove", inst_name], timeout_sec=3.0)
        except Exception:
            pass


atexit.register(_cleanup_registered_mcp_servers)


def cleanup_cli_registrations():
    _cleanup_registered_mcp_servers()


def build_system_prompt(settings, is_cli=False, mcp_instance_name=""):
    lang = (settings.get("general") or {}).get("language", "zh")
    lang_hint = (
        "请使用简体中文回复，除非用户使用其他语言提问。"
        if lang == "zh"
        else "Respond in English unless the user writes in another language."
    )
    extra = (settings.get("general") or {}).get("customInstructions", "").strip()
    doc_info = c4d_tools.get_current_doc_info()

    lines = [
        "You are C4D AI Copilot, a senior Cinema 4D 3D generalist, MoGraph artist, Redshift/Octane lookdev TD, and Python TD running live inside this Cinema 4D instance.",
        (
            f"Current bound Cinema 4D instance: PID={os.getpid()}, "
            f"version='{doc_info.get('c4dVersion', '')}', "
            f"renderer='{doc_info.get('renderer', 'Standard')}', "
            f"doc='{doc_info.get('docName', 'Untitled.c4d')}', "
            f"path='{doc_info.get('docPath', '')}'."
        ),
        "",
        "CINEMA 4D CONVENTIONS & WORKFLOW STANDARDS:",
        "1. UNITS & COORDINATES: Cinema 4D uses Y-up, left-handed coordinates, default unit is centimeters (cm; default Cube is 200x200x200 cm), and rotations are HPB Euler (Heading=Y, Pitch=X, Bank=Z).",
        "2. SKIP REDUNDANT INSPECTION: If a live scene snapshot is already attached below, DO NOT call `scene_overview` again on turn 1 — act immediately!",
        "3. BATCH OPERATIONS: Combine multi-step modeling, MoGraph, lighting, and material setups into ONE `run_python` call when complex, and always call `c4d.EventAdd()` after modifying the document.",
        "4. FAST VISUAL VERIFICATION: When Octane is active, call `render_preview(mode='octane_live', max_width=1024, auto_start=True)` (or `mode='auto'`): if Octane Live Viewer is closed or idle in [READY] state, it automatically opens Live Viewer (Command 1029499) and starts GPU rendering (Command 1033873), waits briefly for samples, and captures the live render! Otherwise prefer `mode='viewport'` for quick checks.",
        "5. RENDERER & ASSET LIBRARY AWARENESS (OCTANE / REDSHIFT / GREYSCALEGORILLA): Always check `renderer` in scene_overview. When Octane is active, prefer Octane objects (`oct_light`, `oct_camera`, `oct_sky`, `oct_daylight`), `octane_object` tags, and `manage_materials(type='octane')` (Universal PBR). When the user asks for realistic studio materials/HDRIs or mentions Greyscalegorilla (GSG), use `gsg_library` to search & auto-apply their local GSG PBR material packs and HDRIs!",
        "6. CLEAN SCENE HYGIENE: Use descriptive object/material names, group related items under Null objects, and respect Cinema 4D R25/2023/2024/2025 Python 3 API compatibility.",
    ]

    if is_cli and mcp_instance_name:
        lines.extend([
            "",
            f"IMPORTANT MULTI-INSTANCE MCP RULE: Your ONLY Cinema 4D MCP server for THIS Cinema 4D window is `{mcp_instance_name}`.",
            f"Always call tools on server `{mcp_instance_name}` directly without reading schema files first, and NEVER call tools from any other Cinema 4D instance.",
            C4D_MCP_CHEATSHEET,
        ])

    lines.append(lang_hint)
    if extra:
        lines.append(f"\nUser Custom Instructions:\n{extra}")
    return "\n".join(lines)


def _http_post_json(url, payload, headers=None, timeout=120.0):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:600]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {exc.code}: {err_body or exc.reason}")


def _run_tool_with_guard(name, args, settings, callbacks):
    global _DIRECT_CALL_SEQ
    sec_mode = (settings.get("general") or {}).get("securityMode", "auto")
    if name == "run_python" and sec_mode == "confirm_scripts" and callbacks.get("confirm_script"):
        if not callbacks["confirm_script"](args.get("code", "")):
            return {"ok": False, "error": "用户取消了该 Python 脚本的执行。"}

    _DIRECT_CALL_SEQ += 1
    call_id = f"direct_{_DIRECT_CALL_SEQ}"
    if callbacks.get("on_tool_start"):
        callbacks["on_tool_start"](call_id, name, args)
    res = c4d_tools.execute_tool(name, args)
    if callbacks.get("on_tool_end"):
        callbacks["on_tool_end"](call_id, name, args, res)
    return res


def _load_attachment_base64(att):
    if att.get("base64"):
        return att["base64"], att.get("mimeType", "image/png")
    path = att.get("path", "")
    if path and os.path.isfile(path):
        mime = mimetypes.guess_type(path)[0] or "image/png"
        if mime.startswith("image/"):
            with open(path, "rb") as f:
                return base64.b64encode(f.read()).decode("ascii"), mime
    return "", ""


def _build_attachment_note(attachments):
    if not attachments:
        return ""
    lines = ["\n[用户附加参考文件]:"]
    for a in attachments:
        lines.append(f"- {a.get('name', os.path.basename(a.get('path', '')))} ({a.get('path', '')})")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 1. OpenAI / OpenRouter / Custom OpenAI-Compatible Adapter
# ---------------------------------------------------------------------------
def _run_openai_compatible(provider_id, provider_cfg, settings, history, callbacks, cancel_event):
    base_url = (provider_cfg.get("baseUrl") or "").rstrip("/")
    api_key = provider_cfg.get("apiKey") or ""
    model = provider_cfg.get("model") or ""

    if not base_url:
        raise RuntimeError(f"请先在设置中配置 {provider_id} 的 Base URL。")
    if not api_key and provider_id != "custom":
        raise RuntimeError(f"请先在「设置 -> API Key 接口」中填写 {provider_id.upper()} 的 API Key。")
    if not model:
        raise RuntimeError("请先选择一个模型。")

    tools = [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["inputSchema"],
            },
        }
        for t in c4d_tools.TOOL_DEFINITIONS
    ]

    messages = [{"role": "system", "content": build_system_prompt(settings, is_cli=False)}]
    for m in history:
        role = m.get("role", "user")
        if role not in ("user", "assistant"):
            continue
        text = m.get("content") or ""
        atts = m.get("attachments") or []
        if role == "user" and atts:
            full_text = text + _build_attachment_note(atts)
            parts = [{"type": "text", "text": full_text}]
            for a in atts:
                b64, mime = _load_attachment_base64(a)
                if b64:
                    parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
            messages.append({"role": "user", "content": parts if len(parts) > 1 else full_text})
        else:
            messages.append({"role": role, "content": text})

    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if provider_id == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/c4d-ai-copilot"
        headers["X-Title"] = "C4D AI Copilot"

    final_text = ""
    for step in range(MAX_AGENT_STEPS):
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("已取消生成。")

        data = _http_post_json(
            f"{base_url}/chat/completions",
            {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto"},
            headers=headers,
        )
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"模型未返回有效响应: {json.dumps(data, ensure_ascii=False)[:300]}")
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        tool_calls = msg.get("tool_calls") or []

        if content:
            final_text = content
            if callbacks.get("on_text_block"):
                callbacks["on_text_block"](f"openai_step_{step}", content)

        if not tool_calls:
            return {"text": final_text, "sessionId": ""}

        messages.append(
            {
                "role": "assistant",
                "content": content or None,
                "tool_calls": tool_calls,
            }
        )

        pending_images = []
        for tc in tool_calls:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("已取消生成。")
            fn = tc.get("function") or {}
            tname = fn.get("name", "")
            raw_args = fn.get("arguments") or "{}"
            try:
                targs = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except Exception:
                targs = {}
            res = _run_tool_with_guard(tname, targs, settings, callbacks)
            if isinstance(res, dict) and "_image" in res:
                img = res["_image"]
                pending_images.append((tname, img))
                res_for_json = {k: v for k, v in res.items() if k != "_image"}
            else:
                res_for_json = res
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", f"call_{step}"),
                    "content": json.dumps(res_for_json, ensure_ascii=False),
                }
            )

        if pending_images:
            img_parts = [{"type": "text", "text": "以下是刚渲染的 Cinema 4D 预览画面，请结合画面继续检查与调整："}]
            for _, img in pending_images:
                img_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.get('mimeType', 'image/jpeg')};base64,{img['base64']}"},
                    }
                )
            messages.append({"role": "user", "content": img_parts})

    return {"text": final_text or "已达到最大工具执行步数。", "sessionId": ""}


# ---------------------------------------------------------------------------
# 2. Anthropic Claude API Adapter
# ---------------------------------------------------------------------------
def _run_anthropic(provider_cfg, settings, history, callbacks, cancel_event):
    base_url = (provider_cfg.get("baseUrl") or "https://api.anthropic.com/v1").rstrip("/")
    api_key = provider_cfg.get("apiKey") or ""
    model = provider_cfg.get("model") or "claude-sonnet-4-20250514"
    if not api_key:
        raise RuntimeError("请先配置 Anthropic API Key。")

    tools = [
        {
            "name": t["name"],
            "description": t["description"],
            "input_schema": t["inputSchema"],
        }
        for t in c4d_tools.TOOL_DEFINITIONS
    ]

    messages = []
    for m in history:
        role = m.get("role", "user")
        if role not in ("user", "assistant"):
            continue
        text = m.get("content") or ""
        atts = m.get("attachments") or []
        if role == "user" and atts:
            blocks = [{"type": "text", "text": text + _build_attachment_note(atts)}]
            for a in atts:
                b64, mime = _load_attachment_base64(a)
                if b64:
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}})
            messages.append({"role": "user", "content": blocks})
        else:
            messages.append({"role": role, "content": text})

    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }

    final_text = ""
    for step in range(MAX_AGENT_STEPS):
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("已取消生成。")

        data = _http_post_json(
            f"{base_url}/messages",
            {
                "model": model,
                "max_tokens": 4096,
                "system": build_system_prompt(settings, is_cli=False),
                "messages": messages,
                "tools": tools,
            },
            headers=headers,
        )

        blocks = data.get("content") or []
        text_parts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
        tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
        joined = "\n".join(p for p in text_parts if p).strip()
        if joined:
            final_text = joined
            if callbacks.get("on_text_block"):
                callbacks["on_text_block"](f"anthropic_step_{step}", joined)

        if not tool_uses:
            return {"text": final_text, "sessionId": ""}

        messages.append({"role": "assistant", "content": blocks})

        tool_results = []
        for tu in tool_uses:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("已取消生成。")
            res = _run_tool_with_guard(tu["name"], tu.get("input") or {}, settings, callbacks)
            if isinstance(res, dict) and "_image" in res:
                img = res["_image"]
                rest = {k: v for k, v in res.items() if k != "_image"}
                result_content = [
                    {"type": "text", "text": json.dumps(rest, ensure_ascii=False)},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": img.get("mimeType", "image/jpeg"),
                            "data": img["base64"],
                        },
                    },
                ]
            else:
                result_content = json.dumps(res, ensure_ascii=False)
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tu["id"],
                    "content": result_content,
                }
            )
        messages.append({"role": "user", "content": tool_results})

    return {"text": final_text or "已达到最大工具执行步数。", "sessionId": ""}


# ---------------------------------------------------------------------------
# 3. Google Gemini REST API Adapter
# ---------------------------------------------------------------------------
def _run_gemini_api(provider_cfg, settings, history, callbacks, cancel_event):
    base_url = (provider_cfg.get("baseUrl") or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    api_key = provider_cfg.get("apiKey") or ""
    model = provider_cfg.get("model") or "gemini-2.5-pro"
    if not api_key:
        raise RuntimeError("请先配置 Google Gemini API Key。")

    func_decls = [
        {
            "name": t["name"],
            "description": t["description"],
            "parameters": t["inputSchema"],
        }
        for t in c4d_tools.TOOL_DEFINITIONS
    ]

    contents = []
    for m in history:
        role = "model" if m.get("role") == "assistant" else "user"
        text = m.get("content") or ""
        atts = m.get("attachments") or []
        parts = [{"text": text + (_build_attachment_note(atts) if role == "user" else "")}]
        if role == "user":
            for a in atts:
                b64, mime = _load_attachment_base64(a)
                if b64:
                    parts.append({"inlineData": {"mimeType": mime, "data": b64}})
        contents.append({"role": role, "parts": parts})

    final_text = ""
    for step in range(MAX_AGENT_STEPS):
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("已取消生成。")

        data = _http_post_json(
            f"{base_url}/models/{model}:generateContent?key={api_key}",
            {
                "systemInstruction": {"parts": [{"text": build_system_prompt(settings, is_cli=False)}]},
                "contents": contents,
                "tools": [{"functionDeclarations": func_decls}],
            },
        )
        cands = data.get("candidates") or []
        if not cands:
            raise RuntimeError(f"Gemini 未返回有效内容: {json.dumps(data, ensure_ascii=False)[:300]}")
        parts = (cands[0].get("content") or {}).get("parts") or []
        text_out = "\n".join(p["text"] for p in parts if "text" in p).strip()
        func_calls = [p["functionCall"] for p in parts if "functionCall" in p]

        if text_out:
            final_text = text_out
            if callbacks.get("on_text_block"):
                callbacks["on_text_block"](f"gemini_step_{step}", text_out)

        if not func_calls:
            return {"text": final_text, "sessionId": ""}

        contents.append({"role": "model", "parts": parts})

        resp_parts = []
        extra_images = []
        for fc in func_calls:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("已取消生成。")
            res = _run_tool_with_guard(fc["name"], fc.get("args") or {}, settings, callbacks)
            if isinstance(res, dict) and "_image" in res:
                extra_images.append(res["_image"])
                res_clean = {k: v for k, v in res.items() if k != "_image"}
            else:
                res_clean = res
            resp_parts.append(
                {
                    "functionResponse": {
                        "name": fc["name"],
                        "response": {"result": res_clean},
                    }
                }
            )
        contents.append({"role": "user", "parts": resp_parts})

        if extra_images:
            img_parts = [{"text": "以下是刚渲染的 Cinema 4D 预览画面，请检查并根据需要继续调整："}]
            for img in extra_images:
                img_parts.append(
                    {"inlineData": {"mimeType": img.get("mimeType", "image/jpeg"), "data": img["base64"]}}
                )
            contents.append({"role": "user", "parts": img_parts})

    return {"text": final_text or "已达到最大工具执行步数。", "sessionId": ""}


# ---------------------------------------------------------------------------
# 4. CLI Account Login Engines (agy / claude / codex) with Per-PID MCP Isolation
# ---------------------------------------------------------------------------
def _is_pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        if pid == os.getpid():
            return True
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            h = kernel32.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            try:
                code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(h)
        else:
            os.kill(pid, 0)
            return True
    except PermissionError:
        return True
    except Exception:
        return False


def _prune_stale_copilot_mcp_entries(cli_type, bin_path, prefix="c4d_copilot_"):
    """Remove dead `<prefix><old_pid>` entries left behind if a previous app window exited abruptly."""
    try:
        if cli_type == "codex-cli":
            codex_home = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
            cfg_file = os.path.join(codex_home, "config.toml")
            if os.path.isfile(cfg_file):
                with open(cfg_file, "r", encoding="utf-8", errors="replace") as f:
                    txt = f.read()
                stale_names = set()
                for m in re.finditer(rf"\b({re.escape(prefix)}(\d+))\b", txt):
                    inst, pid_str = m.group(1), m.group(2)
                    if int(pid_str) != os.getpid() and not _is_pid_alive(int(pid_str)):
                        stale_names.add(inst)
                for inst in stale_names:
                    run_cli_sync(bin_path, ["mcp", "remove", inst], timeout_sec=3.0)
        elif cli_type == "gemini-cli":
            r = run_cli_sync(bin_path, ["mcp", "list"], timeout_sec=4.0)
            combined = f"{r.get('stdout', '')}\n{r.get('stderr', '')}"
            for m in re.finditer(rf"\b({re.escape(prefix)}(\d+))\b", combined):
                inst, pid_str = m.group(1), m.group(2)
                if int(pid_str) != os.getpid() and not _is_pid_alive(int(pid_str)):
                    run_cli_sync(bin_path, ["mcp", "remove", inst], timeout_sec=3.0)
    except Exception:
        pass


def _ensure_cli_mcp_registered(cli_type, bin_path, instance_name, mcp_url):
    key = (cli_type, bin_path, instance_name)
    with _REG_LOCK:
        if key in _REGISTERED_CLI_SERVERS:
            return
    _prune_stale_copilot_mcp_entries(cli_type, bin_path, prefix="c4d_copilot_")
    if cli_type == "codex-cli":
        run_cli_sync(bin_path, ["mcp", "remove", instance_name], timeout_sec=4.0)
        run_cli_sync(bin_path, ["mcp", "add", instance_name, "--url", mcp_url], timeout_sec=5.0)
    elif cli_type == "gemini-cli":
        run_cli_sync(bin_path, ["mcp", "add", instance_name, mcp_url], timeout_sec=5.0)
    with _REG_LOCK:
        if key not in _REGISTERED_CLI_SERVERS:
            _REGISTERED_CLI_SERVERS.append(key)


def _resolve_cli_bin_fast(cli_type, custom_bin=None):
    key = (cli_type, custom_bin or "")
    now = time.time()
    cached = _CLI_BIN_CACHE.get(key)
    if cached and (now - cached[0]) < 600 and os.path.isfile(cached[1]):
        return cached[1]
    det = detect_cli_binary(custom_bin or {"gemini-cli": "agy", "claude-cli": "claude", "codex-cli": "codex"}[cli_type])
    if not det["installed"]:
        raise RuntimeError(f"尚未安装 {cli_type}，请先点击右上角「⚙ 设置」一键安装。")
    _CLI_BIN_CACHE[key] = (now, det["path"])
    return det["path"]


def prewarm_cli_provider(settings):
    """Background prewarm: auto-sync live `agy models` catalog + start ephemeral MCP server."""
    # Always refresh live `agy models` in background if agy is installed so new models (e.g. Helium) appear automatically!
    try:
        g_cfg = ((settings or {}).get("providers") or {}).get("gemini-cli") or {}
        models_mod.fetch_live_models("gemini-cli", g_cfg)
    except Exception:
        pass

    pid = (settings or {}).get("activeProvider", "")
    if pid not in ("gemini-cli", "claude-cli", "codex-cli"):
        return
    try:
        cfg = (settings.get("providers") or {}).get(pid) or {}
        bin_path = _resolve_cli_bin_fast(pid, cfg.get("binaryPath"))
        server = mcp_mod.get_mcp_server()
        server.start()
        if pid in ("gemini-cli", "codex-cli"):
            _ensure_cli_mcp_registered(pid, bin_path, server.instance_name, server.url)
    except Exception:
        pass


def _detect_codex_exec_approval_flags(bin_path):
    """Detect which auto-approval flag the installed `codex exec` version supports."""
    if bin_path in _CODEX_EXEC_FLAGS_CACHE:
        return list(_CODEX_EXEC_FLAGS_CACHE[bin_path])
    res = run_cli_sync(bin_path, ["exec", "--help"], timeout_sec=5.0)
    help_txt = f"{res.get('stdout', '')}\n{res.get('stderr', '')}"
    if "--dangerously-bypass-approvals-and-sandbox" in help_txt:
        flags = ["--dangerously-bypass-approvals-and-sandbox"]
    elif "--approve-for-me" in help_txt:
        flags = ["-s", "workspace-write", "--approve-for-me"]
    elif "--full-auto" in help_txt:
        flags = ["--full-auto"]
    else:
        flags = ["-s", "workspace-write"]
    _CODEX_EXEC_FLAGS_CACHE[bin_path] = flags
    return list(flags)


def _run_cli_provider(cli_type, provider_cfg, settings, history, callbacks, cancel_event, resume_id=""):
    bin_path = _resolve_cli_bin_fast(cli_type, provider_cfg.get("binaryPath"))
    server = mcp_mod.get_mcp_server()
    server.start()
    mcp_url = server.url
    instance_name = server.instance_name

    last_user = ""
    attach_images = []
    attach_dirs = set()
    for m in reversed(history):
        if m.get("role") == "user":
            last_user = (m.get("content") or "") + _build_attachment_note(m.get("attachments") or [])
            for a in m.get("attachments") or []:
                p = a.get("path", "")
                if p and os.path.isfile(p):
                    attach_dirs.add(os.path.dirname(os.path.abspath(p)))
                    mime = mimetypes.guess_type(p)[0] or ""
                    if mime.startswith("image/"):
                        attach_images.append(os.path.abspath(p))
            break

    if resume_id:
        full_prompt = last_user
    else:
        sys_prompt = build_system_prompt(settings, is_cli=True, mcp_instance_name=instance_name)
        scene_hint = ""
        if c4d_tools.is_c4d_available():
            try:
                ov = c4d_tools.execute_tool("scene_overview", {"include_all_objects": True, "limit": 40})
                if isinstance(ov, dict) and ov.get("ok"):
                    scene_hint = "\n[当前 Cinema 4D 场景实时快照]:\n" + json.dumps(ov, ensure_ascii=False)
            except Exception:
                pass
        # Include recent prior turns if starting fresh on a multi-turn conversation (e.g. after resume fallback)
        prior_ctx = ""
        prior_msgs = [m for m in history[:-1] if m.get("role") in ("user", "assistant") and m.get("content")]
        if prior_msgs:
            lines_ctx = ["\n[近期对话上下文]:"]
            for pm in prior_msgs[-6:]:
                who = "用户" if pm.get("role") == "user" else "助手"
                lines_ctx.append(f"{who}: {str(pm.get('content'))[:600]}")
            prior_ctx = "\n".join(lines_ctx)
        full_prompt = f"{sys_prompt}{scene_hint}{prior_ctx}\n\n---\n用户请求：\n{last_user}"

    run_tmp_dir = tempfile.mkdtemp(prefix=f"c4d-copilot-cli-{os.getpid()}-")
    mcp_config_path = os.path.join(run_tmp_dir, "mcp.json")
    codex_last_msg_path = os.path.join(run_tmp_dir, "codex-reply.txt")
    model = (provider_cfg.get("model") or "").strip()

    args = []
    pipe_stdin = False

    if cli_type == "claude-cli":
        with open(mcp_config_path, "w", encoding="utf-8") as f:
            json.dump(
                {"mcpServers": {instance_name: {"type": "http", "url": mcp_url}}},
                f,
                indent=2,
            )
        args = [
            "-p",
            "--verbose",
            "--include-partial-messages",
            "--output-format", "stream-json",
            "--mcp-config", mcp_config_path,
            "--allowedTools", f"mcp__{instance_name}__*,Read",
        ]
        if resume_id:
            args.extend(["--resume", resume_id])
        for d in attach_dirs:
            args.extend(["--add-dir", d])
        if model:
            args.extend(["--model", model])
        pipe_stdin = True

    elif cli_type == "codex-cli":
        _ensure_cli_mcp_registered(cli_type, bin_path, instance_name, mcp_url)
        codex_flags = _detect_codex_exec_approval_flags(bin_path)
        # IMPORTANT: In `codex exec`, global exec flags (--skip-git-repo-check, approval flags, -o, -i, -m)
        # MUST come BEFORE the `resume` subcommand! Putting them after `resume` causes a CLI parse error!
        args = ["exec", "--skip-git-repo-check"]
        args.extend(codex_flags)
        args.extend(["-o", codex_last_msg_path])
        if not resume_id:
            for d in attach_dirs:
                args.extend(["--add-dir", d])
        for img in attach_images:
            args.extend(["-i", img])
        if model:
            args.extend(["-m", model])
        if resume_id:
            args.extend(["resume", resume_id, "--json", "-"])
        else:
            args.extend(["--json", "-"])
        pipe_stdin = True

    elif cli_type == "gemini-cli":
        _ensure_cli_mcp_registered(cli_type, bin_path, instance_name, mcp_url)
        args = ["--dangerously-skip-permissions", "--output-format", "stream-json"]
        if resume_id:
            args.extend(["--conversation", resume_id])
        for d in attach_dirs:
            args.extend(["--add-dir", d])
        if model:
            args.extend(["--model", model])
        args.extend(["-p", full_prompt])

    sec_mode = (settings.get("general") or {}).get("securityMode", "auto")
    server.set_tool_observer(
        {
            "on_tool_start": callbacks.get("on_tool_start"),
            "on_tool_end": callbacks.get("on_tool_end"),
            "confirm_script": callbacks.get("confirm_script") if sec_mode == "confirm_scripts" else None,
        }
    )

    new_session_id = resume_id
    accumulated_reply = ""
    final_result_text = ""
    claude_turn_idx = 0
    codex_msg_idx = 0
    stderr_chunks = []

    def _handle_event(evt):
        nonlocal new_session_id, accumulated_reply, final_result_text, claude_turn_idx, codex_msg_idx
        if not isinstance(evt, dict):
            return

        if cli_type == "gemini-cli":
            if evt.get("conversation_id"):
                new_session_id = evt["conversation_id"]
            if isinstance(evt.get("result"), dict) and evt["result"].get("conversation_id"):
                new_session_id = evt["result"]["conversation_id"]
            if evt.get("event") == "step_update" and isinstance(evt.get("step_update"), dict):
                su = evt["step_update"]
                if su.get("step_type") == "agent_response" and su.get("text_delta"):
                    delta = su["text_delta"]
                    accumulated_reply += delta
                    if callbacks.get("on_text_delta"):
                        callbacks["on_text_delta"](f"agy_step_{su.get('step_index', 0)}", delta)
            elif evt.get("event") == "result" and isinstance(evt.get("result"), dict):
                if evt["result"].get("response"):
                    final_result_text = evt["result"]["response"]
            return

        if cli_type == "claude-cli":
            if evt.get("session_id"):
                new_session_id = evt["session_id"]
            if evt.get("type") == "stream_event" and isinstance(evt.get("event"), dict):
                se = evt["event"]
                if se.get("type") == "message_start":
                    claude_turn_idx += 1
                delta = se.get("delta") or {}
                if se.get("type") == "content_block_delta" and delta.get("type") == "text_delta" and delta.get("text"):
                    accumulated_reply += delta["text"]
                    if callbacks.get("on_text_delta"):
                        callbacks["on_text_delta"](f"claude_turn_{claude_turn_idx}", delta["text"])
            elif evt.get("type") == "result" and isinstance(evt.get("result"), str):
                final_result_text = evt["result"]
            return

        if cli_type == "codex-cli":
            if evt.get("type") == "thread.started" and evt.get("thread_id"):
                new_session_id = evt["thread_id"]
            if evt.get("type") == "error" and evt.get("message"):
                stderr_chunks.append(str(evt["message"]) + "\n")
            if evt.get("type") == "turn.failed" and isinstance(evt.get("error"), dict):
                if evt["error"].get("message"):
                    stderr_chunks.append(str(evt["error"]["message"]) + "\n")
            if evt.get("type") == "item.completed" and isinstance(evt.get("item"), dict):
                item = evt["item"]
                if item.get("type") == "agent_message" and item.get("text"):
                    codex_msg_idx += 1
                    accumulated_reply = item["text"]
                    if callbacks.get("on_text_block"):
                        callbacks["on_text_block"](f"codex_msg_{codex_msg_idx}", item["text"])

    proc = None
    try:
        proc = spawn_cli(bin_path, args, cwd=run_tmp_dir, stdin_pipe=pipe_stdin)
        if pipe_stdin and proc.stdin:
            try:
                proc.stdin.write(full_prompt.encode("utf-8"))
                proc.stdin.flush()
            except (BrokenPipeError, OSError):
                # Subprocess exited early; fall through to read real stderr error message
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        def _read_stderr():
            if not proc.stderr:
                return
            for line in iter(proc.stderr.readline, b""):
                stderr_chunks.append(line.decode("utf-8", errors="replace"))

        err_thread = threading.Thread(target=_read_stderr, daemon=True)
        err_thread.start()

        def _watch_cancel():
            while proc.poll() is None:
                if cancel_event and cancel_event.is_set():
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    return
                time.sleep(0.15)

        if cancel_event is not None:
            threading.Thread(target=_watch_cancel, daemon=True).start()

        if proc.stdout:
            for raw_line in iter(proc.stdout.readline, b""):
                if cancel_event and cancel_event.is_set():
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    _handle_event(json.loads(line))
                except Exception:
                    pass

        code = proc.wait()
        err_thread.join(timeout=1.0)

        if cancel_event and cancel_event.is_set():
            raise RuntimeError("已取消生成。")

        if cli_type == "codex-cli" and os.path.isfile(codex_last_msg_path):
            try:
                with open(codex_last_msg_path, "r", encoding="utf-8") as f:
                    txt = f.read().strip()
                if txt:
                    final_result_text = txt
            except Exception:
                pass

        reply = (final_result_text or accumulated_reply).strip()
        if code != 0 and not reply:
            # If resuming an existing CLI session failed (e.g. expired session or CLI flag change),
            # transparently retry once as a fresh session with prior conversation history!
            if resume_id and not (cancel_event and cancel_event.is_set()):
                return _run_cli_provider(
                    cli_type, provider_cfg, settings, history, callbacks, cancel_event, resume_id=""
                )
            # Filter noisy non-fatal rmcp background warnings so the real error line is never buried
            raw_err_lines = "".join(stderr_chunks).strip().splitlines()
            filtered_lines = [ln for ln in raw_err_lines if "rmcp::transport::worker" not in ln and "Transport channel closed" not in ln]
            clean_err = "\n".join(filtered_lines).strip() or "\n".join(raw_err_lines).strip()
            raise RuntimeError(f"CLI 执行失败 (退出码 {code}): {clean_err[-450:] or '无错误输出'}")
        return {"text": reply or "操作已完成。", "sessionId": new_session_id}
    finally:
        server.set_tool_observer(None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        shutil.rmtree(run_tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Public Entry Points
# ---------------------------------------------------------------------------
def _get_codex_fallback_models(failed_model=""):
    """Return ONLY modern GPT-6 / Luna Codex models (prioritizing the user's live models_cache.json)."""
    seen = {failed_model} if failed_model else set()
    cands = []
    try:
        for m in models_mod._read_codex_local_models():
            mid = m.get("id", "")
            if mid and mid not in seen:
                seen.add(mid)
                cands.append(mid)
    except Exception:
        pass
    for mid in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna", "gpt-5.6-luna", "gpt-6.1-sol"):
        if mid not in seen:
            seen.add(mid)
            cands.append(mid)
    return cands[:6]


def run_agent_turn(settings, history, callbacks=None, cancel_event=None, resume_session_id=""):
    callbacks = callbacks or {}
    provider_id = settings.get("activeProvider", "gemini-cli")
    provider_cfg = (settings.get("providers") or {}).get(provider_id) or {}

    if provider_id in ("gemini-cli", "claude-cli", "codex-cli"):
        try:
            return _run_cli_provider(
                provider_id, provider_cfg, settings, history, callbacks, cancel_event, resume_id=resume_session_id
            )
        except Exception as exc:
            err_str = str(exc)
            # Auto-fallback for Codex when default/config model is not in the user's ChatGPT account catalog
            if provider_id == "codex-cli" and (
                "model_not_in_accessible_catalog" in err_str or "model_not_found" in err_str
            ):
                failed_m = (provider_cfg.get("model") or "").strip()
                # Also extract rejected model slug from error message if default config model was rejected
                import re as _re
                m_match = _re.search(r"The '([^']+)' model is not supported", err_str)
                rejected_slug = m_match.group(1) if m_match else failed_m
                last_exc = exc
                for cand in _get_codex_fallback_models(rejected_slug):
                    if cancel_event and cancel_event.is_set():
                        raise
                    retry_cfg = dict(provider_cfg)
                    retry_cfg["model"] = cand
                    try:
                        res = _run_cli_provider(
                            provider_id, retry_cfg, settings, history, callbacks, cancel_event, resume_id=""
                        )
                        # Persist working model so future turns succeed immediately!
                        try:
                            srv = mcp_mod.get_mcp_server()
                            srv._settings.setdefault("providers", {}).setdefault("codex-cli", {})["model"] = cand
                            srv._settings = save_settings(srv._settings)
                        except Exception:
                            pass
                        return res
                    except Exception as retry_exc:
                        last_exc = retry_exc
                        if (
                            "model_not_in_accessible_catalog" not in str(retry_exc)
                            and "model_not_found" not in str(retry_exc)
                        ):
                            raise
                raise last_exc
            raise
    if provider_id == "anthropic":
        return _run_anthropic(provider_cfg, settings, history, callbacks, cancel_event)
    if provider_id == "gemini":
        return _run_gemini_api(provider_cfg, settings, history, callbacks, cancel_event)
    if provider_id in ("openrouter", "openai", "custom"):
        return _run_openai_compatible(provider_id, provider_cfg, settings, history, callbacks, cancel_event)
    raise RuntimeError(f"不支持的 AI 引擎: {provider_id}")


def test_provider_connection(provider_id, provider_cfg):
    provider_cfg = provider_cfg or {}
    if provider_id in ("gemini-cli", "claude-cli", "codex-cli"):
        st = check_cli_auth_status(provider_id, provider_cfg.get("binaryPath"))
        if not st["installed"]:
            return {"ok": False, "message": "未检测到 CLI 可执行文件"}
        if not st["loggedIn"]:
            return {"ok": False, "message": "CLI 已安装，但尚未登录账号"}
        return {"ok": True, "message": f"已登录：{st['account'] or '账号就绪'}"}

    base_url = (provider_cfg.get("baseUrl") or "").rstrip("/")
    api_key = provider_cfg.get("apiKey") or ""
    model = provider_cfg.get("model") or ""
    if not base_url:
        return {"ok": False, "message": "请填写 Base URL"}
    if not api_key and provider_id != "custom":
        return {"ok": False, "message": "请填写 API Key"}

    try:
        if provider_id == "anthropic":
            _http_post_json(
                f"{base_url}/messages",
                {
                    "model": model or "claude-3-5-haiku-latest",
                    "max_tokens": 16,
                    "messages": [{"role": "user", "content": "ping"}],
                },
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                timeout=15.0,
            )
            return {"ok": True, "message": "Anthropic API 连接成功！"}
        if provider_id == "gemini":
            _http_post_json(
                f"{base_url}/models/{model or 'gemini-2.5-flash'}:generateContent?key={api_key}",
                {"contents": [{"role": "user", "parts": [{"text": "ping"}]}]},
                timeout=15.0,
            )
            return {"ok": True, "message": "Google Gemini API 连接成功！"}

        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        _http_post_json(
            f"{base_url}/chat/completions",
            {
                "model": model or "gpt-5-mini",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "ping"}],
            },
            headers=headers,
            timeout=15.0,
        )
        return {"ok": True, "message": f"{provider_id.upper()} 连接成功！"}
    except Exception as exc:
        return {"ok": False, "message": str(exc)}
