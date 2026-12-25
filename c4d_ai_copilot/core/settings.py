"""
C4D AI Copilot — Local Settings & CLI Account Login Manager
Supports:
  Account Login (Zero API Key):
    1. Google Gemini Account -> Antigravity CLI (`agy`)
    2. Claude Account        -> Claude Code CLI (`claude`)
    3. OpenAI Account        -> OpenAI Codex CLI (`codex`)
  API Key Providers:
    4. OpenRouter
    5. OpenAI
    6. Anthropic (Claude)
    7. Google Gemini API
    8. Custom OpenAI-Compatible API (DeepSeek, OneAPI, Ollama, LM Studio, etc.)
"""

import copy
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".c4d-ai-copilot")
SETTINGS_FILE = os.path.join(CONFIG_DIR, "settings.json")

CLI_PACKAGES = {
    "gemini-cli": {
        "pkg": "antigravity-cli",
        "defaultBin": "agy",
        "label": "Google Gemini 账号 (Antigravity agy)",
    },
    "claude-cli": {
        "pkg": "@anthropic-ai/claude-code",
        "defaultBin": "claude",
        "label": "Claude 账号 (Claude Code)",
    },
    "codex-cli": {
        "pkg": "@openai/codex",
        "defaultBin": "codex",
        "label": "OpenAI 账号 (Codex)",
    },
}

PROVIDER_LABELS = {
    "gemini-cli": "Google 账号 (agy)",
    "claude-cli": "Claude 账号 (claude)",
    "codex-cli": "OpenAI 账号 (codex)",
    "openrouter": "OpenRouter API",
    "openai": "OpenAI API",
    "anthropic": "Anthropic API",
    "gemini": "Google Gemini API",
    "custom": "自定义兼容接口",
}

DEFAULT_SETTINGS = {
    "activeProvider": "gemini-cli",
    "providers": {
        "gemini-cli": {"binaryPath": "agy", "model": ""},
        "claude-cli": {"binaryPath": "claude", "model": ""},
        "codex-cli": {"binaryPath": "codex", "model": ""},
        "openrouter": {
            "apiKey": "",
            "baseUrl": "https://openrouter.ai/api/v1",
            "model": "anthropic/claude-sonnet-4",
        },
        "openai": {
            "apiKey": "",
            "baseUrl": "https://api.openai.com/v1",
            "model": "gpt-5",
        },
        "anthropic": {
            "apiKey": "",
            "baseUrl": "https://api.anthropic.com/v1",
            "model": "claude-sonnet-4-20250514",
        },
        "gemini": {
            "apiKey": "",
            "baseUrl": "https://generativelanguage.googleapis.com/v1beta",
            "model": "gemini-2.5-pro",
        },
        "custom": {
            "apiKey": "",
            "baseUrl": "http://127.0.0.1:11434/v1",
            "model": "qwen2.5-coder:14b",
        },
    },
    "general": {
        "securityMode": "auto",  # "auto" | "confirm_scripts"
        "customInstructions": "",
        "language": "zh",
    },
}


def ensure_config_dir():
    os.makedirs(CONFIG_DIR, exist_ok=True)


def deep_merge(target, source):
    out = copy.deepcopy(target)
    if not isinstance(source, dict):
        return out
    for key, val in source.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        elif val is not None:
            out[key] = copy.deepcopy(val)
    return out


def read_json_safe(file_path):
    try:
        if os.path.exists(file_path):
            with open(file_path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return None


def _win_no_window_kwargs():
    kwargs = {}
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kwargs["startupinfo"] = startupinfo
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return kwargs


def _build_cli_cmd(bin_path, args):
    args = [str(a) for a in (args or [])]
    if sys.platform == "win32" and re.search(r"\.(cmd|bat)$", bin_path, re.IGNORECASE):
        def _quote(s):
            if not s or re.search(r'[\s"&|<>^]', s):
                return '"' + s.replace('"', '""') + '"'
            return s
        joined = " ".join(_quote(a) for a in args)
        if joined:
            return f'cmd.exe /d /s /c ""{bin_path}" {joined}"'
        return f'cmd.exe /d /s /c ""{bin_path}""'
    return [bin_path] + args


def run_cli_sync(bin_path, args=None, timeout_sec=6.0):
    """Run a CLI command synchronously with hidden window on Windows."""
    cmd = _build_cli_cmd(bin_path, args or [])
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            **_win_no_window_kwargs(),
        )
        return {
            "returncode": proc.returncode,
            "stdout": proc.stdout or "",
            "stderr": proc.stderr or "",
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": -1,
            "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
            "stderr": "Command timed out",
        }
    except Exception as exc:
        return {"returncode": -1, "stdout": "", "stderr": str(exc)}


def spawn_cli(bin_path, args=None, cwd=None, stdin_pipe=False):
    """Spawn a CLI subprocess asynchronously with UTF-8 pipes."""
    cmd = _build_cli_cmd(bin_path, args or [])
    return subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.PIPE if stdin_pipe else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **_win_no_window_kwargs(),
    )


def detect_cli_binary(cmd_name):
    """Resolve a CLI executable path, preferring native .exe on Windows."""
    raw = str(cmd_name or "").strip()
    if not raw:
        return {"installed": False, "path": ""}

    if ("\\" in raw or "/" in raw) and os.path.isfile(raw):
        return {"installed": True, "path": raw}

    home = os.path.expanduser("~")
    base_lower = re.sub(r"\.(exe|cmd|bat)$", "", os.path.basename(raw).lower())

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", os.path.join(home, "AppData", "Roaming"))
        local_appdata = os.environ.get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
        npm_modules = os.path.join(appdata, "npm", "node_modules")
        machine = platform.machine().lower()
        is_arm = "arm" in machine or "aarch64" in machine
        arch_pkg = "win32-arm64" if is_arm else "win32-x64"
        arch_triple = "aarch64-pc-windows-msvc" if is_arm else "x86_64-pc-windows-msvc"

        candidates = []
        if base_lower == "agy":
            candidates.extend([
                os.path.join(local_appdata, "agy", "bin", "agy.exe"),
                os.path.join(home, ".local", "bin", "agy.exe"),
            ])
        elif base_lower == "claude":
            candidates.extend([
                os.path.join(home, ".local", "bin", "claude.exe"),
                os.path.join(local_appdata, "Programs", "claude", "claude.exe"),
                os.path.join(npm_modules, "@anthropic-ai", "claude-code", "bin", "claude.exe"),
                os.path.join(npm_modules, "@anthropic-ai", f"claude-code-{arch_pkg}", "claude.exe"),
                os.path.join(appdata, "npm", "claude.cmd"),
            ])
        elif base_lower == "codex":
            candidates.extend([
                os.path.join(npm_modules, "@openai", f"codex-{arch_pkg}", "vendor", arch_triple, "bin", "codex.exe"),
                os.path.join(
                    npm_modules, "@openai", "codex", "node_modules", "@openai",
                    f"codex-{arch_pkg}", "vendor", arch_triple, "bin", "codex.exe"
                ),
                os.path.join(npm_modules, "@openai", "codex", "vendor", arch_triple, "bin", "codex.exe"),
                os.path.join(appdata, "npm", "codex.cmd"),
            ])

        for cand in candidates:
            if os.path.isfile(cand):
                return {"installed": True, "path": cand}

        res = run_cli_sync("where.exe", [raw], timeout_sec=3.0)
        if res["returncode"] == 0 and res["stdout"]:
            lines = [ln.strip() for ln in res["stdout"].splitlines() if ln.strip()]
            for ln in lines:
                if ln.lower().endswith(".exe") and os.path.isfile(ln):
                    return {"installed": True, "path": ln}
            for ln in lines:
                if ln.lower().endswith((".cmd", ".bat")) and os.path.isfile(ln):
                    return {"installed": True, "path": ln}
        return {"installed": False, "path": ""}

    # macOS / Linux
    posix_candidates = [
        os.path.join(home, ".local", "bin", base_lower),
        f"/opt/homebrew/bin/{base_lower}",
        f"/usr/local/bin/{base_lower}",
    ]
    for cand in posix_candidates:
        if os.path.isfile(cand):
            return {"installed": True, "path": cand}
    found = shutil.which(raw)
    if found and os.path.isfile(found):
        return {"installed": True, "path": found}
    return {"installed": False, "path": ""}


def check_cli_auth_status(cli_type, custom_bin=None):
    """Check installation & OAuth sign-in status for agy / claude / codex."""
    meta = CLI_PACKAGES.get(cli_type)
    if not meta:
        return {"installed": False, "loggedIn": False, "account": "", "path": ""}
    det = detect_cli_binary(custom_bin or meta["defaultBin"])
    if not det["installed"]:
        return {"installed": False, "loggedIn": False, "account": "", "path": ""}

    home = os.path.expanduser("~")
    logged_in = False
    account = ""

    if cli_type == "gemini-cli":
        r = run_cli_sync(det["path"], ["login", "--status"], timeout_sec=6.0)
        combined = f"{r['stdout']}\n{r['stderr']}".strip()
        if r["returncode"] == 0:
            logged_in = True
            m = re.search(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", combined)
            if m:
                account = m.group(0)
    elif cli_type == "claude-cli":
        r = run_cli_sync(det["path"], ["auth", "status"], timeout_sec=6.0)
        out = r["stdout"].strip()
        parsed = None
        try:
            parsed = json.loads(out)
        except Exception:
            pass
        if isinstance(parsed, dict) and isinstance(parsed.get("loggedIn"), bool):
            logged_in = parsed["loggedIn"]
            account = parsed.get("email") or parsed.get("subscriptionType") or ""
        else:
            creds = read_json_safe(os.path.join(home, ".claude", ".credentials.json"))
            if creds and isinstance(creds.get("claudeAiOauth"), dict) and creds["claudeAiOauth"].get("accessToken"):
                logged_in = True
                cfg = read_json_safe(os.path.join(home, ".claude.json"))
                if cfg and isinstance(cfg.get("oauthAccount"), dict):
                    account = cfg["oauthAccount"].get("emailAddress") or cfg["oauthAccount"].get("displayName") or ""
    elif cli_type == "codex-cli":
        r = run_cli_sync(det["path"], ["login", "status"], timeout_sec=6.0)
        combined = f"{r['stdout']}\n{r['stderr']}".strip()
        if r["returncode"] == 0 and not re.search(r"not\s+logged\s+in|logged\s+out|unauthenticated", combined, re.I):
            logged_in = True
            m = re.search(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", combined)
            if m:
                account = m.group(0)
        if not logged_in:
            auth = read_json_safe(os.path.join(home, ".codex", "auth.json"))
            if isinstance(auth, dict):
                tokens = auth.get("tokens") or {}
                if tokens.get("access_token") or tokens.get("id_token") or auth.get("OPENAI_API_KEY"):
                    logged_in = True
                    account = auth.get("email") or "ChatGPT 账号"

    return {
        "installed": True,
        "loggedIn": logged_in,
        "account": account,
        "path": det["path"],
    }


def auto_select_logged_in_provider(settings_obj):
    for cli_id in ("gemini-cli", "claude-cli", "codex-cli"):
        bin_path = settings_obj.get("providers", {}).get(cli_id, {}).get("binaryPath")
        st = check_cli_auth_status(cli_id, bin_path)
        if st["installed"] and st["loggedIn"]:
            settings_obj["activeProvider"] = cli_id
            return True
    return False


def load_settings(auto_detect=False):
    ensure_config_dir()
    if not os.path.isfile(SETTINGS_FILE):
        initial = deep_merge(DEFAULT_SETTINGS, {})
        if auto_detect:
            auto_select_logged_in_provider(initial)
        return initial
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        merged = deep_merge(DEFAULT_SETTINGS, raw)
        if merged["providers"]["gemini-cli"].get("binaryPath") == "gemini":
            merged["providers"]["gemini-cli"]["binaryPath"] = "agy"
        retired_codex = {
            "gpt-5", "gpt-5-codex", "gpt-5.2", "gpt-5.2-codex",
            "gpt-5.3-codex", "gpt-5.4", "gpt-5.1-codex-mini", "o4-mini",
        }
        if merged["providers"]["codex-cli"].get("model") in retired_codex:
            merged["providers"]["codex-cli"]["model"] = ""
        return merged
    except Exception:
        return deep_merge(DEFAULT_SETTINGS, {})


def save_settings(next_settings):
    ensure_config_dir()
    merged = deep_merge(DEFAULT_SETTINGS, next_settings)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)
    return merged


def install_cli_package(cli_type, on_output=None):
    """Install agy / claude / codex CLI synchronously (call from worker thread)."""
    meta = CLI_PACKAGES.get(cli_type)
    if not meta:
        return {"ok": False, "error": f"未知 CLI 类型: {cli_type}"}

    if cli_type == "gemini-cli":
        if sys.platform == "win32":
            cmd = [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-Command", "irm https://antigravity.google/cli/install.ps1 | iex",
            ]
        else:
            cmd = ["bash", "-c", "curl -fsSL https://antigravity.google/cli/install.sh | bash"]
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                **_win_no_window_kwargs(),
            )
        except Exception as exc:
            return {"ok": False, "error": f"无法启动安装器: {exc}"}
    else:
        npm_bin = "npm.cmd" if sys.platform == "win32" else "npm"
        cmd = _build_cli_cmd(npm_bin, ["install", "-g", f"{meta['pkg']}@latest"])
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                **_win_no_window_kwargs(),
            )
        except Exception as exc:
            return {"ok": False, "error": f"无法运行 npm: {exc}（请先安装 Node.js）"}

    logs = []
    if proc.stdout:
        for line in proc.stdout:
            logs.append(line)
            if on_output:
                on_output(line)
    code = proc.wait()
    joined = "".join(logs)
    if code == 0:
        return {"ok": True, "pkg": meta["pkg"], "logs": joined}
    return {"ok": False, "error": f"安装失败 (退出码 {code}): {joined[-300:]}"}


def run_cli_login(cli_type, custom_bin=None, on_url=None, cancel_event=None):
    """Run interactive OAuth browser login for a CLI (call from worker thread)."""
    meta = CLI_PACKAGES.get(cli_type)
    if not meta:
        return {"ok": False, "error": f"未知 CLI 类型: {cli_type}"}
    det = detect_cli_binary(custom_bin or meta["defaultBin"])
    if not det["installed"]:
        return {"ok": False, "error": f"尚未安装 {meta['label']}，请先点击「一键安装」。"}

    args = ["auth", "login"] if cli_type == "claude-cli" else ["login"]

    try:
        proc = spawn_cli(det["path"], args, stdin_pipe=False)
    except Exception as exc:
        return {"ok": False, "error": f"启动登录失败: {exc}"}

    output_lines = []

    def _reader(stream):
        if not stream:
            return
        for raw_line in iter(stream.readline, b""):
            text = raw_line.decode("utf-8", errors="replace")
            output_lines.append(text)
            m = re.search(r"https?://[^\s\"'<>]+", text)
            if m and on_url:
                on_url(m.group(0))

    t1 = threading.Thread(target=_reader, args=(proc.stdout,), daemon=True)
    t2 = threading.Thread(target=_reader, args=(proc.stderr,), daemon=True)
    t1.start()
    t2.start()

    while proc.poll() is None:
        if cancel_event and cancel_event.is_set():
            try:
                proc.terminate()
            except Exception:
                pass
            return {"ok": False, "error": "已取消登录"}
        threading.Event().wait(0.2)

    t1.join(timeout=1.0)
    t2.join(timeout=1.0)

    status = check_cli_auth_status(cli_type, custom_bin)
    if status["loggedIn"] or proc.returncode == 0:
        return {"ok": True, "status": status}
    tail = "".join(output_lines).strip()[-240:]
    return {"ok": False, "error": tail or f"登录未完成 (退出码 {proc.returncode})"}


def logout_cli(cli_type, custom_bin=None):
    meta = CLI_PACKAGES.get(cli_type)
    if not meta:
        return {"ok": False, "error": "Unknown CLI type"}
    det = detect_cli_binary(custom_bin or meta["defaultBin"])
    if not det["installed"]:
        return {"ok": False, "error": "CLI 未安装"}
    args = ["auth", "logout"] if cli_type == "claude-cli" else ["logout"]
    res = run_cli_sync(det["path"], args, timeout_sec=6.0)
    return {"ok": res["returncode"] == 0, "error": res["stderr"].strip()}
