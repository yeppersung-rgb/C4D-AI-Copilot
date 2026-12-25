"""
C4D AI Copilot — Official Cinema 4D Python Plugin Entry Point (.pyp)
Compatible with Cinema 4D R25 / S26 / 2023 / 2024 / 2025+ (Python 3).

Registers:
  1. CommandData (ID 1063847): Dockable native `C4D AI Copilot` GeDialog under Extensions menu
  2. MessageData (ID 1063848): Main-thread queue pump for MCP Server & AI tool calls
"""

import atexit
import os
import sys
import threading

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)

import c4d
from c4d import plugins

from core import c4d_tools, mcp_server, providers
from ui.dialog import CopilotDialog

_DIALOG_INSTANCE = None
_SERVER_STARTED = False


def _ensure_server_running():
    global _SERVER_STARTED
    srv = mcp_server.get_mcp_server()
    if not srv.running:
        srv.start()
        if not _SERVER_STARTED:
            _SERVER_STARTED = True
            threading.Thread(
                target=lambda: providers.prewarm_cli_provider(srv._settings),
                daemon=True,
            ).start()
    return srv


def _cleanup_on_exit():
    try:
        providers.cleanup_cli_registrations()
        srv = mcp_server.get_mcp_server()
        if srv.running:
            srv.stop()
    except Exception:
        pass


atexit.register(_cleanup_on_exit)


class C4DAICopilotCommand(plugins.CommandData):
    """Dockable CommandData that opens or focuses the C4D AI Copilot panel."""

    def _get_dialog(self):
        global _DIALOG_INSTANCE
        if _DIALOG_INSTANCE is None:
            _DIALOG_INSTANCE = CopilotDialog()
        return _DIALOG_INSTANCE

    def Execute(self, doc):
        _ensure_server_running()
        dlg = self._get_dialog()
        return dlg.Open(
            dlgtype=c4d.DLG_TYPE_ASYNC,
            pluginid=c4d_tools.PLUGIN_ID_COMMAND,
            defaultw=440,
            defaulth=740,
        )

    def RestoreLayout(self, sec_ref):
        _ensure_server_running()
        dlg = self._get_dialog()
        return dlg.Restore(pluginid=c4d_tools.PLUGIN_ID_COMMAND, secret=sec_ref)


class C4DAICopilotMessage(plugins.MessageData):
    """Pumps the main-thread tool queue safely whenever background MCP/AI calls arrive."""

    def GetTimer(self):
        return 50  # 50ms fallback poll on main thread

    def CoreMessage(self, mid, bc):
        if mid in (c4d_tools.PLUGIN_ID_MESSAGE, c4d.MSG_TIMER, c4d.EVMSG_CHANGE):
            c4d_tools.pump_main_thread_queue()
        return True


def PluginMessage(mid, data):
    if mid == c4d.C4DPL_STARTACTIVITY:
        _ensure_server_running()
        return True
    if mid == c4d.C4DPL_ENDACTIVITY:
        _cleanup_on_exit()
        return True
    return False


if __name__ == "__main__":
    plugins.RegisterCommandPlugin(
        id=c4d_tools.PLUGIN_ID_COMMAND,
        str="C4D AI Copilot",
        info=0,
        icon=None,
        help="打开原生停靠式 C4D AI Copilot 副驾驶面板（内置多开隔离 MCP Server）",
        dat=C4DAICopilotCommand(),
    )
    plugins.RegisterMessagePlugin(
        id=c4d_tools.PLUGIN_ID_MESSAGE,
        str="C4D AI Copilot Main-Thread Bridge",
        info=0,
        dat=C4DAICopilotMessage(),
    )
