"""
C4D AI Copilot — Optional Standalone Web Window Launcher
Only invoked if the user explicitly clicks the pop-out window button in the native GeDialog.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import webbrowser


def _find_chromium_app_browser():
    if sys.platform == "win32":
        candidates = [
            os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        ]
        for path in candidates:
            if path and os.path.isfile(path):
                return path
    elif sys.platform == "darwin":
        for path in (
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ):
            if os.path.isfile(path):
                return path
    else:
        for name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
            found = shutil.which(name)
            if found:
                return found
    return ""


def open_copilot_window(ui_url, panel_width=460):
    """Open the optional standalone Web UI window (never auto-launched)."""
    if not ui_url:
        return False

    browser = _find_chromium_app_browser()
    if browser:
        profile_dir = os.path.join(tempfile.gettempdir(), "c4d-ai-copilot-web-profile")
        os.makedirs(profile_dir, exist_ok=True)
        cmd = [
            browser,
            f"--app={ui_url}",
            f"--window-size={panel_width},880",
            f"--user-data-dir={profile_dir}",
            "--guest",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            pass

    webbrowser.open(ui_url)
    return True
