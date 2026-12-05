import ctypes
from ctypes import wintypes
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agy_computer_use_mcp as cu  # noqa: E402
import agy_computer_use_utils as utils  # noqa: E402
import cu_helpers  # noqa: E402


class TestComputerUseUpgrades(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="cu_upg_"))
        self.macro_file = self.tmp_dir / "test_macro.json"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_macro_to_python_executes_with_booleans_and_chrome(self):
        macro = {
            "name": "chrome_flow",
            "description": "demo",
            "params": ["url"],
            "steps": [
                {"tool": "click_element", "args": {"name": "File", "double": False, "clicks": 1}},
                {"tool": "chrome_browser", "args": {"action": "open", "url": "{{url}}", "new_tab": True}},
            ],
        }
        self.macro_file.write_text(json.dumps(macro), encoding="utf-8")
        code = utils.macro_to_python(str(self.macro_file))
        self.assertIn("False", code)
        self.assertNotIn(": false", code)

        ns: dict = {}
        exec(compile(code, "<macro>", "exec"), ns)
        called = []
        orig_handle = cu.handle_tool_call
        orig_sleep = cu._sleep
        try:
            cu.handle_tool_call = lambda tool, args: called.append((tool, args)) or {"content": [{"type": "text", "text": "ok"}]}
            cu._sleep = lambda s: None
            ns["run_macro"]({"url": "https://example.com"})
        finally:
            cu.handle_tool_call = orig_handle
            cu._sleep = orig_sleep

        self.assertEqual(called, [
            ("click_element", {"name": "File", "double": False, "clicks": 1}),
            ("chrome_browser", {"action": "open", "url": "https://example.com", "new_tab": True}),
        ])

    def test_privilege_check_handles_invalid_denied_and_elevated(self):
        self.assertFalse(utils.check_window_privilege(0))
        self.assertFalse(utils.check_window_privilege(12345))

        class FakeU32:
            def GetWindowThreadProcessId(self, hwnd, ptr):
                ctypes.cast(ptr, ctypes.POINTER(wintypes.DWORD)).contents.value = 4242
                return 1

        class FakeK32Denied:
            def OpenProcess(self, access, inherit, pid):
                ctypes.set_last_error(5)  # ERROR_ACCESS_DENIED
                return 0

            def CloseHandle(self, h):
                return 1

        self.assertTrue(cu_helpers.is_window_elevated(999, u32_mod=FakeU32(), k32_mod=FakeK32Denied()))

        closed = []

        class FakeK32Open:
            def OpenProcess(self, access, inherit, pid):
                return 111

            def CloseHandle(self, h):
                closed.append(h)
                return 1

        class FakeAdvElevated:
            def OpenProcessToken(self, ph, acc, ptr):
                ctypes.cast(ptr, ctypes.POINTER(wintypes.HANDLE)).contents.value = 222
                return 1

            def GetTokenInformation(self, tok, cls, buf, sz, ret_sz):
                ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value = 1
                return 1

        self.assertTrue(cu_helpers.is_window_elevated(999, u32_mod=FakeU32(), k32_mod=FakeK32Open(), adv_mod=FakeAdvElevated()))
        self.assertEqual([getattr(h, "value", h) for h in closed], [222, 111])

        closed.clear()

        class FakeAdvTokFail:
            def OpenProcessToken(self, ph, acc, ptr):
                ctypes.set_last_error(0)
                return 0

            def GetTokenInformation(self, tok, cls, buf, sz, ret_sz):
                raise AssertionError("should not read TokenInformation after OpenProcessToken failure")

        self.assertFalse(cu_helpers.is_window_elevated(999, u32_mod=FakeU32(), k32_mod=FakeK32Open(), adv_mod=FakeAdvTokFail()))
        self.assertEqual(closed, [111])  # never CloseHandle(0)

    def test_region_lookup_and_proportional_scaling(self):
        scaled_calc = utils.get_region_for_app("calc.exe", width=800, height=600)
        self.assertEqual(scaled_calc, [40, 72, 760, 570])
        scaled_zalo = utils.get_region_for_app("zalo.exe", preset="chat_pane", width=1000, height=1000)
        self.assertEqual(scaled_zalo, [280, 80, 990, 920])
        self.assertIsNone(utils.get_region_for_app("unknown_app.exe"))


if __name__ == "__main__":
    unittest.main()
