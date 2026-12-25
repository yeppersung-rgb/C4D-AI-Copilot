"""
Unit & Integration Tests for C4D AI Copilot
Runs standalone with standard Python 3 (no Cinema 4D installation required).
"""

import json
import os
import py_compile
import sys
import tempfile
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_ROOT = os.path.join(ROOT, "c4d_ai_copilot")
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from core import c4d_tools, chat_store, mcp_server, models, native_bridge, providers, settings


class TestSyntaxCompilation(unittest.TestCase):
    def test_all_python_and_pyp_files_compile(self):
        checked = 0
        for dirpath, _dirnames, filenames in os.walk(PLUGIN_ROOT):
            for fname in filenames:
                if fname.endswith((".py", ".pyp")):
                    fpath = os.path.join(dirpath, fname)
                    py_compile.compile(fpath, doraise=True)
                    checked += 1
        self.assertGreaterEqual(checked, 10)


class TestSettingsAndModels(unittest.TestCase):
    def test_deep_merge_preserves_defaults(self):
        merged = settings.deep_merge(
            settings.DEFAULT_SETTINGS,
            {"activeProvider": "openai", "general": {"language": "en"}},
        )
        self.assertEqual(merged["activeProvider"], "openai")
        self.assertEqual(merged["general"]["language"], "en")
        self.assertEqual(merged["general"]["securityMode"], "auto")
        self.assertIn("openrouter", merged["providers"])

    def test_all_providers_have_models(self):
        for pid in (
            "gemini-cli", "claude-cli", "codex-cli",
            "openrouter", "openai", "anthropic", "gemini", "custom",
        ):
            mlist = models.get_models_for_provider(pid)
            self.assertIsInstance(mlist, list)
            self.assertGreater(len(mlist), 0, f"Empty model list for {pid}")


class TestChatStore(unittest.TestCase):
    def setUp(self):
        self._orig_dir = chat_store.CHATS_DIR
        self._tmp = tempfile.TemporaryDirectory()
        chat_store.CHATS_DIR = os.path.join(self._tmp.name, "chats")

    def tearDown(self):
        chat_store.CHATS_DIR = self._orig_dir
        self._tmp.cleanup()

    def test_multi_session_isolation_by_c4d_project(self):
        store = chat_store.ChatStore(r"D:\Projects\Shot01.c4d")
        store.append_message("user", "创建一个 MoGraph 克隆阵列")
        store.append_message("assistant", "已完成 3x3x3 克隆阵列。")
        sid1 = store.session_id

        store.new_session(r"D:\Projects\Shot02.c4d")
        store.append_message("user", "帮我打三点光")
        sid2 = store.session_id
        self.assertNotEqual(sid1, sid2)

        all_sessions = store.list_sessions(only_current_project=False)
        self.assertEqual(len(all_sessions), 2)

        cur_only = store.list_sessions(only_current_project=True)
        self.assertEqual(len(cur_only), 1)
        self.assertEqual(cur_only[0]["docName"], "Shot02.c4d")

        self.assertTrue(store.load_session(sid1))
        self.assertEqual(len(store.messages), 2)

        store.delete_session(sid1)
        self.assertEqual(len(store.list_sessions(only_current_project=False)), 1)


class TestMCPServerAndHTTPAPI(unittest.TestCase):
    def setUp(self):
        def _fake_exec(name, args):
            if name == "render_preview":
                return {
                    "ok": True,
                    "width": 640,
                    "height": 360,
                    "previewFile": "fake.jpg",
                    "_image": {"base64": "ZmFrZQ==", "mimeType": "image/jpeg"},
                }
            return {"ok": True, "tool": name, "args": args}

        self.srv = mcp_server.LocalMCPServer(tool_executor=_fake_exec)
        self.port = self.srv.start()

    def tearDown(self):
        self.srv.stop()

    def _get_json(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def _post_json(self, path, payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def test_health_and_ui_served(self):
        h = self._get_json("/health")
        self.assertTrue(h["ok"])
        self.assertTrue(h["instance"].startswith("c4d_copilot_"))
        self.assertEqual(h["port"], self.port)

        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/ui", timeout=5) as r:
            html = r.read().decode("utf-8")
            self.assertIn("C4D AI Copilot", html)

    def test_mcp_jsonrpc_initialize_list_and_call(self):
        init_res = self._post_json("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init_res["result"]["serverInfo"]["name"], self.srv.instance_name)

        list_res = self._post_json("/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = [t["name"] for t in list_res["result"]["tools"]]
        self.assertEqual(len(tool_names), 11)
        for expected in (
            "scene_overview", "get_object_info", "create_objects",
            "modify_objects", "delete_objects", "manage_materials",
            "manage_mograph", "run_python", "render_preview", "list_plugins", "gsg_library",
        ):
            self.assertIn(expected, tool_names)

        call_res = self._post_json("/mcp", {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "render_preview", "arguments": {"mode": "viewport"}},
        })
        content = call_res["result"]["content"]
        self.assertEqual(len(content), 2)
        self.assertEqual(content[1]["type"], "image")
        self.assertEqual(content[1]["mimeType"], "image/jpeg")

    def test_script_confirmation_decline(self):
        self.srv.set_tool_observer({"confirm_script": lambda _code: False})
        call_res = self._post_json("/mcp", {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "run_python", "arguments": {"code": "print(1)"}},
        })
        self.assertTrue(call_res["result"]["isError"])


class TestC4DToolsAndBridge(unittest.TestCase):
    def test_gsg_pbr_scanner(self):
        with tempfile.TemporaryDirectory() as tmp:
            for fn in ("Mat_basecolor.jpg", "Mat_metallic.jpg", "Mat_roughness.jpg", "Mat_normal.tif", "Mat_height.exr"):
                with open(os.path.join(tmp, fn), "wb") as f:
                    f.write(b"0")
            maps = c4d_tools._scan_pbr_folder(tmp)
            self.assertEqual(set(maps.keys()), {"basecolor", "metallic", "roughness", "normal", "bump"})

    def test_tool_definitions_match_handlers(self):
        def_names = {t["name"] for t in c4d_tools.TOOL_DEFINITIONS}
        handler_names = set(c4d_tools._TOOL_HANDLERS.keys())
        self.assertEqual(def_names, handler_names)

    def test_prettify_markdown(self):
        txt = native_bridge.prettify_markdown("## 标题\n- **粗体** `code`\n```python\nx = 1\n```")
        self.assertIn("▪ 标题", txt)
        self.assertIn("• 粗体 code", txt)

    def test_system_prompt_contains_c4d_conventions(self):
        prompt = providers.build_system_prompt(
            settings.DEFAULT_SETTINGS,
            is_cli=True,
            mcp_instance_name="c4d_copilot_9999",
        )
        self.assertIn("Cinema 4D", prompt)
        self.assertIn("c4d_copilot_9999", prompt)
        self.assertIn("manage_mograph", prompt)
        self.assertIn("octane", prompt.lower())

    def test_octane_schema_and_ids_present(self):
        mat_tool = next(t for t in c4d_tools.TOOL_DEFINITIONS if t["name"] == "manage_materials")
        self.assertIn("octane", mat_tool["inputSchema"]["properties"]["type"]["enum"])
        ren_tool = next(t for t in c4d_tools.TOOL_DEFINITIONS if t["name"] == "render_preview")
        self.assertIn("octane_live", ren_tool["inputSchema"]["properties"]["mode"]["enum"])
        self.assertIn("auto_start", ren_tool["inputSchema"]["properties"])
        self.assertEqual(c4d_tools.ID_OCTANE_LIVE_VIEWER_WIN, 1029499)
        self.assertEqual(c4d_tools.ID_OCTANE_START_RENDER, 1033873)
        self.assertIn("oct_light", c4d_tools._OBJECT_TYPE_IDS)
        self.assertIn("oct_sky", c4d_tools._OBJECT_TYPE_IDS)
        self.assertIn("octane_object", c4d_tools._TAG_TYPE_IDS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
