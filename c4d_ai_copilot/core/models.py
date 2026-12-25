"""
C4D AI Copilot — Unified Model Catalog & Live Model Fetcher
"""

import json
import os
import re
import ssl
import urllib.request

from .settings import CONFIG_DIR, detect_cli_binary, ensure_config_dir, run_cli_sync

CACHE_FILE = os.path.join(CONFIG_DIR, "models-cache.json")

PRESET_MODELS = {
    "gemini-cli": [
        {"id": "", "label": "默认模型（自动匹配账号额度）"},
        {"id": "gemini-4-neon-high", "label": "Gemini Neon (High)"},
        {"id": "gemini-4-neon-xhigh", "label": "Gemini Neon (XHigh)"},
        {"id": "gemini-4-neon-medium", "label": "Gemini Neon (Medium)"},
        {"id": "gemini-4-neon-low", "label": "Gemini Neon (Low)"},
        {"id": "gemini-4-carbon-medium", "label": "Gemini Carbon (Medium)"},
        {"id": "gemini-4-carbon-high", "label": "Gemini Carbon (High)"},
        {"id": "gemini-4-carbon-low", "label": "Gemini Carbon (Low)"},
        {"id": "gemini-helium-high", "label": "Gemini Helium (High)"},
        {"id": "gemini-helium-xhigh", "label": "Gemini Helium (XHigh)"},
        {"id": "gemini-helium-medium", "label": "Gemini Helium (Medium)"},
        {"id": "gemini-helium-low", "label": "Gemini Helium (Low)"},
        {"id": "gemini-4-hydrogen-high", "label": "Gemini Hydrogen (High)"},
        {"id": "gemini-4-hydrogen-xhigh", "label": "Gemini Hydrogen (XHigh)"},
        {"id": "gemini-4-hydrogen-medium", "label": "Gemini Hydrogen (Medium)"},
        {"id": "gemini-4-hydrogen-low", "label": "Gemini Hydrogen (Low)"},
        {"id": "gemini-pro-orchestrator-neon", "label": "Orchestrator (Neon)"},
        {"id": "gemini-pro-orchestrator", "label": "Orchestrator (Carbon)"},
        {"id": "claude-opus-5-5-medium", "label": "Claude Opus 5.5 (Medium)"},
        {"id": "claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)"},
        {"id": "claude-sonnet-5-5-medium", "label": "Claude Sonnet 5.5 (Medium)"},
        {"id": "claude-sonnet-5-5-high", "label": "Claude Sonnet 5.5 (High)"},
    ],
    "claude-cli": [
        {"id": "", "label": "默认模型（CLI 自动选择）"},
        {"id": "sonnet", "label": "Claude Sonnet（推荐 · 自动最新）"},
        {"id": "opus", "label": "Claude Opus（最强推理 · 自动最新）"},
        {"id": "haiku", "label": "Claude Haiku（极速响应 · 自动最新）"},
        {"id": "claude-opus-5-5", "label": "Claude Opus 5.5"},
        {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5"},
        {"id": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6"},
    ],
    "codex-cli": [
        {"id": "", "label": "默认模型（CLI 自动选择最新）"},
        {"id": "gpt-6.2-sol", "label": "GPT-6.2 Sol（推荐主力）"},
        {"id": "gpt-6.2-astra", "label": "GPT-6.2 Astra（最强旗舰）"},
        {"id": "gpt-6.3-astra", "label": "GPT-6.3 Astra（前沿旗舰）"},
        {"id": "gpt-6.1-terra", "label": "GPT-6.1 Terra（视觉/均衡）"},
        {"id": "gpt-6-luna", "label": "GPT-6 Luna（极速省额度）"},
        {"id": "gpt-5.6-luna", "label": "GPT-5.6 Luna（轻量省额度）"},
    ],
    "openrouter": [
        {"id": "anthropic/claude-sonnet-4", "label": "Claude Sonnet 4 (Anthropic)"},
        {"id": "anthropic/claude-opus-4", "label": "Claude Opus 4 (Anthropic)"},
        {"id": "google/gemini-2.5-pro", "label": "Gemini 2.5 Pro (Google)"},
        {"id": "google/gemini-2.5-flash", "label": "Gemini 2.5 Flash (Google)"},
        {"id": "openai/gpt-5", "label": "GPT-5 (OpenAI)"},
        {"id": "openai/gpt-5-mini", "label": "GPT-5 Mini (OpenAI)"},
        {"id": "deepseek/deepseek-chat", "label": "DeepSeek V3 / Chat"},
        {"id": "deepseek/deepseek-r1", "label": "DeepSeek R1"},
        {"id": "qwen/qwen-2.5-coder-32b-instruct", "label": "Qwen 2.5 Coder 32B"},
    ],
    "openai": [
        {"id": "gpt-5", "label": "GPT-5（主力旗舰）"},
        {"id": "gpt-5-mini", "label": "GPT-5 Mini（高性价比）"},
        {"id": "gpt-4.1", "label": "GPT-4.1"},
        {"id": "gpt-4.1-mini", "label": "GPT-4.1 Mini"},
        {"id": "o4-mini", "label": "o4-mini（推理）"},
        {"id": "gpt-4o", "label": "GPT-4o"},
    ],
    "anthropic": [
        {"id": "claude-sonnet-4-20250514", "label": "Claude Sonnet 4"},
        {"id": "claude-opus-4-20250514", "label": "Claude Opus 4"},
        {"id": "claude-3-7-sonnet-latest", "label": "Claude 3.7 Sonnet"},
        {"id": "claude-3-5-haiku-latest", "label": "Claude 3.5 Haiku"},
    ],
    "gemini": [
        {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro"},
        {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"},
        {"id": "gemini-2.5-flash-lite", "label": "Gemini 2.5 Flash Lite"},
    ],
    "custom": [
        {"id": "deepseek-chat", "label": "DeepSeek Chat (V3)"},
        {"id": "deepseek-reasoner", "label": "DeepSeek Reasoner (R1)"},
        {"id": "qwen2.5-coder:14b", "label": "Ollama · Qwen 2.5 Coder 14B"},
        {"id": "qwen2.5-coder:32b", "label": "Ollama · Qwen 2.5 Coder 32B"},
        {"id": "gpt-5", "label": "中转 · GPT-5"},
        {"id": "claude-sonnet-4-20250514", "label": "中转 · Claude Sonnet 4"},
    ],
}


def _load_cache():
    try:
        if os.path.isfile(CACHE_FILE):
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f) or {}
    except Exception:
        pass
    return {}


def _save_cache(provider_id, models):
    try:
        ensure_config_dir()
        cache = _load_cache()
        cache[provider_id] = models
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def _read_codex_local_models():
    """Read the user's live ChatGPT-account accessible model catalog cached by Codex CLI."""
    codex_home = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    candidates = [
        os.path.join(codex_home, "models_cache.json"),
        os.path.join(codex_home, "models.json"),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            raw_list = data.get("models", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            sortable = []
            for idx, item in enumerate(raw_list):
                if not isinstance(item, dict):
                    continue
                vis = str(item.get("visibility") or "list").lower()
                if vis in ("hide", "none", "hidden"):
                    continue
                mid = (item.get("slug") or item.get("id") or item.get("model") or "").strip()
                if not mid:
                    continue
                prio = item.get("priority")
                prio_num = int(prio) if isinstance(prio, (int, float)) else (1000 + idx)
                label = (item.get("display_name") or item.get("name") or mid).strip()
                sortable.append((prio_num, idx, {"id": mid, "label": f"{label}（账号已开通）"}))
            if sortable:
                sortable.sort(key=lambda x: (x[0], x[1]))
                return [x[2] for x in sortable]
        except Exception:
            pass
    return []


def get_models_for_provider(provider_id):
    cache = _load_cache()
    cached = cache.get(provider_id) if isinstance(cache.get(provider_id), list) else []
    presets = PRESET_MODELS.get(provider_id, [])

    if provider_id == "gemini-cli" and cached:
        out = [{"id": "", "label": "默认模型（自动匹配账号额度）"}]
        seen_ids = {""}
        for item in cached:
            mid = item.get("id", "")
            if mid and mid not in seen_ids:
                seen_ids.add(mid)
                out.append(item)
        return out

    if provider_id == "codex-cli":
        local_codex = _read_codex_local_models()
        if local_codex:
            cached = local_codex + cached

    seen = set()
    merged = []
    for item in presets:
        if item["id"] == "":
            seen.add("")
            merged.append(item)
    for item in cached:
        mid = item.get("id", "")
        if mid not in seen:
            seen.add(mid)
            merged.append(item)
    for item in presets:
        mid = item.get("id", "")
        if mid not in seen:
            seen.add(mid)
            merged.append(item)
    return merged


def _http_get_json(url, headers=None, timeout=10.0):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def fetch_live_models(provider_id, provider_cfg):
    """Fetch live model list from CLI or REST endpoint and cache locally."""
    provider_cfg = provider_cfg or {}
    if provider_id == "gemini-cli":
        det = detect_cli_binary(provider_cfg.get("binaryPath") or "agy")
        if not det["installed"]:
            return {"ok": False, "error": "尚未安装 agy CLI"}
        res = run_cli_sync(det["path"], ["models"], timeout_sec=8.0)
        if res["returncode"] != 0:
            return {"ok": False, "error": res["stderr"].strip() or "获取 agy 模型失败"}
        parsed = []
        for line in res["stdout"].splitlines():
            line = line.strip()
            if not line or line.startswith(("-", "=", "ID", "Model", "Fetching")):
                continue
            parts = re.split(r"\t|\s{2,}", line, maxsplit=1)
            mid = parts[0].strip()
            if mid and re.match(r"^[a-zA-Z0-9._:/-]+$", mid):
                label = parts[1].strip() if len(parts) > 1 and parts[1].strip() else mid
                parsed.append({"id": mid, "label": label})
        if parsed:
            _save_cache(provider_id, parsed)
        return {"ok": True, "models": get_models_for_provider(provider_id)}

    if provider_id in ("claude-cli", "codex-cli"):
        return {"ok": True, "models": get_models_for_provider(provider_id)}

    base_url = (provider_cfg.get("baseUrl") or "").rstrip("/")
    api_key = provider_cfg.get("apiKey") or ""
    if not base_url:
        return {"ok": False, "error": "请先填写 Base URL"}

    try:
        models = []
        if provider_id == "gemini":
            if not api_key:
                return {"ok": False, "error": "请先填写 Gemini API Key"}
            data = _http_get_json(f"{base_url}/models?key={api_key}")
            for item in data.get("models", []):
                name = item.get("name", "")
                mid = name.split("/")[-1] if "/" in name else name
                if mid and "gemini" in mid.lower():
                    models.append({"id": mid, "label": item.get("displayName") or mid})
        elif provider_id == "anthropic":
            if not api_key:
                return {"ok": False, "error": "请先填写 Anthropic API Key"}
            data = _http_get_json(
                f"{base_url}/models",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            )
            for item in data.get("data", []):
                mid = item.get("id", "")
                if mid:
                    models.append({"id": mid, "label": item.get("display_name") or mid})
        else:
            headers = {}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            data = _http_get_json(f"{base_url}/models", headers=headers)
            for item in data.get("data", []):
                mid = item.get("id", "")
                if mid:
                    models.append({"id": mid, "label": item.get("name") or mid})
        if models:
            _save_cache(provider_id, models[:150])
        return {"ok": True, "models": get_models_for_provider(provider_id)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
