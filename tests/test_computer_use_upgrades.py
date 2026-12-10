import base64
import ctypes
from ctypes import wintypes
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "src"
BRIDGE_JS = REPO_ROOT / "chrome-bridge" / "extension" / "background.js"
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

    def _make_png_b64(self, w: int = 320, h: int = 240, color: tuple[int, int, int] = (24, 36, 48)) -> str:
        buf = io.BytesIO()
        Image.new("RGB", (w, h), color).save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def test_v640_wait_ms_and_dispatch(self):
        orig = {
            "ab_pick": cu._ab_pick,
            "ab_prep": cu._ab_prep,
            "ab_eval": cu._ab_eval,
            "sleep": cu._sleep,
            "cb_call": cu._cb_call,
        }
        sleeps = []
        agent_tab = {
            "id": "chrome:200", "kind": "chrome", "tabId": 200, "url": "http://127.0.0.1/",
            "title": "Agent", "isAgentWindow": True, "windowId": 10, "windowState": "normal",
        }
        try:
            cu._ab_pick = lambda ctx, mode, tab, force=False: agent_tab
            cu._ab_prep = lambda ctx, t, mode: None
            cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: ["Agent", "http://127.0.0.1/"]
            cu._cb_call = lambda op, timeout=20.0, **kw: []
            cu._sleep = lambda s: sleeps.append(s)

            res = cu.app_browser("wait", ms=25, mode="chrome")
            self.assertIn("Waited 0.03s", res)
            self.assertIn("tab_id=200", res)
            self.assertEqual(sleeps, [0.025])

            sleeps.clear()
            res0 = cu._dispatch("chrome_browser", {"action": "wait", "ms": 0})
            self.assertIn("Waited 0.00s", res0)
            self.assertEqual(sleeps, [])

            sleeps.clear()
            res_cap = cu.app_browser("wait", ms=5000, timeout=0.2, mode="chrome")
            self.assertIn("Waited 0.20s", res_cap)
            self.assertEqual(sleeps, [0.2])
        finally:
            cu._ab_pick = orig["ab_pick"]
            cu._ab_prep = orig["ab_prep"]
            cu._ab_eval = orig["ab_eval"]
            cu._sleep = orig["sleep"]
            cu._cb_call = orig["cb_call"]
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()

    def test_v640_tab_id_stable_across_shifted_indices_and_4arg_mock_compat(self):
        orig = {
            "ab_targets": cu._ab_targets,
            "ab_prep": cu._ab_prep,
            "ab_eval": cu._ab_eval,
            "ab_pick": cu._ab_pick,
        }
        tab_a = {"id": "chrome:10", "kind": "chrome", "tabId": 10, "url": "http://127.0.0.1/a", "title": "A", "isAgentWindow": True}
        tab_b = {"id": "chrome:20", "kind": "chrome", "tabId": 20, "url": "http://127.0.0.1/b", "title": "B", "isAgentWindow": True}
        tab_x = {"id": "chrome:30", "kind": "chrome", "tabId": 30, "url": "http://127.0.0.1/x", "title": "X", "isAgentWindow": True}
        current_tabs = [[tab_a, tab_b]]
        eval_tabs = []
        try:
            cu._ab_targets = lambda mode: list(current_tabs[0])
            cu._ab_prep = lambda ctx, t, mode: None

            def _fake_eval(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
                eval_tabs.append(t["tabId"])
                if expr == "1+1":
                    return t["tabId"]
                return [t["title"], t["url"]]

            cu._ab_eval = _fake_eval

            tabs_txt = cu.app_browser("tabs", mode="chrome")
            self.assertIn("[tab_id=10]", tabs_txt)
            self.assertIn("[tab_id=20]", tabs_txt)

            self.assertEqual(cu.app_browser("eval", code="1+1", tab_id=20, mode="chrome"), "20")
            # Shift indices by replacing tab_a with tab_x at index 0 and moving tab_b
            current_tabs[0] = [tab_x, tab_a, tab_b]
            self.assertEqual(cu.app_browser("eval", code="1+1", tab_id="chrome:20", mode="chrome"), "20")
            self.assertEqual(eval_tabs[-2:], [20, 20])

            with self.assertRaises(RuntimeError) as cm:
                cu.app_browser("eval", code="1+1", tab_id=999, mode="chrome")
            self.assertIn("not found", str(cm.exception))

            # Critical seam: 4-arg _ab_pick mock (test_computer_use.py:1692) works cleanly when tab_id is None
            cu._ab_pick = lambda ctx, mode, tab, force=False: tab_a
            self.assertEqual(cu.app_browser("eval", code="1+1", mode="chrome"), "10")
        finally:
            cu._ab_targets = orig["ab_targets"]
            cu._ab_prep = orig["ab_prep"]
            cu._ab_eval = orig["ab_eval"]
            cu._ab_pick = orig["ab_pick"]
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()

    def test_v640_batch_expanded_ipc_counts_and_guard(self):
        orig = {
            "cb_call": cu._cb_call,
            "user_presence": cu._user_presence,
            "sleep": cu._sleep,
        }
        b64_img = self._make_png_b64()
        agent_tab = {
            "tabId": 56, "windowId": 10, "windowType": "normal", "windowState": "normal",
            "windowFocused": False, "url": "http://127.0.0.1/app", "title": "Agent App",
            "focused": False, "audible": False, "muted": False, "pinned": False,
            "incognito": False, "isAgentWindow": True, "attached": True,
        }
        auth_tab = {
            "tabId": 57, "windowId": 10, "windowType": "normal", "windowState": "normal",
            "windowFocused": False, "url": "https://accounts.google.com/signin", "title": "Sign in",
            "focused": False, "audible": False, "muted": False, "pinned": False,
            "incognito": False, "isAgentWindow": True, "attached": True,
        }
        email_tab = {
            "tabId": 58, "windowId": 10, "windowType": "normal", "windowState": "normal",
            "windowFocused": False, "url": "https://mail.google.com/mail/u/0/", "title": "Inbox",
            "focused": False, "audible": False, "muted": False, "pinned": False,
            "incognito": False, "isAgentWindow": True, "attached": True,
        }
        chat_tab = {
            "tabId": 59, "windowId": 10, "windowType": "normal", "windowState": "normal",
            "windowFocused": False, "url": "https://chat.zalo.me/", "title": "Zalo",
            "focused": False, "audible": False, "muted": False, "pinned": False,
            "incognito": False, "isAgentWindow": True, "attached": True,
        }
        tab_list = [[agent_tab, auth_tab, email_tab, chat_tab]]
        counts = {"tabs": 0, "user_presence": 0, "ab_state": 0, "activate": 0, "dialog": 0}
        sleeps = []

        def _fake_cb(op, timeout=20.0, **kw):
            if op == "tabs":
                counts["tabs"] += 1
                return list(tab_list[0])
            if op == "cdp_sessions":
                return []
            if op == "activate":
                counts["activate"] += 1
                return True
            if op == "dialog":
                counts["dialog"] += 1
                return {"handled": {"type": "alert"}, "accept": bool(kw.get("accept", True))}
            if op == "cdp":
                m = kw.get("method")
                p = kw.get("params") or {}
                if m == "Page.captureScreenshot":
                    return {"data": b64_img}
                if m == "Page.getLayoutMetrics":
                    return {"cssVisualViewport": {"clientWidth": 320}}
                if m == "Runtime.evaluate":
                    expr = str(p.get("expression") or "")
                    if "[document.title, location.href]" in expr:
                        counts["ab_state"] += 1
                        return {"result": {"value": ["Agent App", "http://127.0.0.1/app"]}}
                    if "DOM_SNAPSHOT_JS" in expr or "nextRef" in expr:
                        return {"result": {"value": {"items": [{"ref": 1, "tag": "button", "name": "OK"}], "nextRef": 2, "count": 1}}}
                    if "AB_FIND_JS_V2" in expr or "AB_RESOLVE_REF_JS" in expr or "occludedBy" in expr or "scrollIntoViewIfNeeded" in expr:
                        return {"result": {"value": {"x": 10, "y": 10, "tag": "button", "label": "OK"}}}
                    if "document.readyState" in expr:
                        return {"result": {"value": "complete"}}
                    if "querySelectorAll('iframe')" in expr:
                        return {"result": {"value": 0}}
                    if expr == "2+2":
                        return {"result": {"value": 4}}
                    return {"result": {"value": "ok"}}
                return {}
            return {"ok": True}

        try:
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._cb_call = _fake_cb
            cu._user_presence = lambda: counts.__setitem__("user_presence", counts["user_presence"] + 1) or {"fg_proc": "", "idle_ms": 9999}
            cu._sleep = lambda s: sleeps.append(s)

            res = cu.app_browser("batch", tab_id=56, steps=json.dumps([
                {"action": "snapshot"},
                {"action": "eval", "code": "2+2"},
                {"action": "activate"},
                {"action": "dialog", "accept": True},
                {"action": "screenshot"},
                {"action": "click", "selector": "#ok"},
                {"action": "wait", "ms": 10},
                {"action": "screenshot"},
            ]), mode="chrome")

            self.assertIsInstance(res, list)
            imgs = [b for b in res if b.get("type") == "image"]
            self.assertEqual(len(imgs), 2)
            txt = res[-1]["text"]
            self.assertIn("2. eval: 4", txt)
            self.assertIn("3. activate: Activated tab.", txt)
            self.assertIn("4. dialog: Handled JS dialog", txt)
            self.assertEqual(counts["activate"], 1)
            self.assertEqual(counts["dialog"], 1)
            self.assertEqual(counts["tabs"], 2)  # 1x _ab_pick_by_id + 1x quick click popup check
            self.assertEqual(counts["user_presence"], 0)
            self.assertEqual(counts["ab_state"], 1)
            # Inside batch, click uses quick=True (0.02s) + _ab_wait_load (0.05s) + wait(ms=10) (0.01s)
            self.assertLessEqual(sum(sleeps), 0.15)

            # Per-step _cb_guard_tab must still block write actions on AUTH, EMAIL, and PRIVATE_CHAT tabs inside batch
            for sensitive_id, tag in ((57, "[AUTH:BLOCKED]"), (58, "[EMAIL:CONFIRM]"), (59, "[PRIVATE_CHAT:PAUSE]")):
                with self.assertRaises(PermissionError) as cm:
                    cu.app_browser("batch", tab_id=sensitive_id, steps=json.dumps([
                        {"action": "snapshot"},
                        {"action": "click", "selector": "#submit"},
                    ]), mode="chrome")
                self.assertIn(tag, str(cm.exception))
        finally:
            cu._cb_call = orig["cb_call"]
            cu._user_presence = orig["user_presence"]
            cu._sleep = orig["sleep"]
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()

    def test_v640_click_latency_minimized_restore_and_cdp_batch_readonly(self):
        orig = {
            "cb_call": cu._cb_call,
            "user_presence": cu._user_presence,
            "sleep": cu._sleep,
        }
        b64_img = self._make_png_b64()
        cb_calls = []
        sleeps = []
        cur = [{
            "tabId": 70, "windowId": 700, "windowType": "normal", "windowState": "minimized",
            "windowFocused": False, "url": "http://127.0.0.1/", "title": "Min Agent",
            "focused": False, "audible": False, "muted": False, "pinned": False,
            "incognito": False, "isAgentWindow": True, "attached": True,
        }]
        unknown_restore = [False]

        def _fake_cb(op, timeout=20.0, **kw):
            cb_calls.append((op, kw))
            if op == "tabs":
                return list(cur)
            if op == "restore_window":
                if unknown_restore[0]:
                    raise RuntimeError("Chrome: unknown op restore_window")
                cur[0]["windowState"] = "normal"
                return {"windowId": kw.get("windowId"), "state": "normal"}
            if op == "activate":
                cur[0]["windowState"] = "normal"
                return True
            if op == "cdp":
                m = kw.get("method")
                p = kw.get("params") or {}
                if m == "Page.captureScreenshot":
                    return {"data": b64_img}
                if m == "Page.getLayoutMetrics":
                    return {"cssVisualViewport": {"clientWidth": 320}}
                if m == "Runtime.evaluate":
                    expr = str(p.get("expression") or "")
                    if "[document.title, location.href]" in expr:
                        return {"result": {"value": ["Min Agent", "http://127.0.0.1/"]}}
                    if "document.readyState" in expr:
                        return {"result": {"value": "complete"}}
                    if "AB_FIND_JS_V2" in expr or "occludedBy" in expr or "scrollIntoViewIfNeeded" in expr:
                        return {"result": {"value": {"x": 20, "y": 20, "tag": "button", "label": "Go"}}}
                    return {"result": {"value": "ok"}}
                return {}
            return {"ok": True}

        try:
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._cb_call = _fake_cb
            cu._user_presence = lambda: {"fg_proc": "", "idle_ms": 9999}
            fake_t = [1000.0]
            orig_time = cu.time.time
            cu.time.time = lambda: fake_t[0]
            cu._sleep = lambda s: (sleeps.append(s), fake_t.__setitem__(0, fake_t[0] + float(s)))[0]

            # 1) Standalone click wait latency <= 0.30s (vs 1.45s in v6.3.0)
            sleeps.clear()
            r_clk = cu.app_browser("click", tab_id=70, selector="#go", mode="chrome")
            self.assertIn("Clicked", r_clk)
            self.assertLessEqual(sum(sleeps), 0.30)

            # 2) Minimized [AGENT_WIN] auto-restores via restore_window on screenshot
            sleeps.clear()
            cb_calls.clear()
            r_shot = cu.app_browser("screenshot", tab_id=70, mode="chrome")
            self.assertEqual(r_shot[0]["type"], "image")
            self.assertIn(("restore_window", {"windowId": 700}), cb_calls)
            self.assertIn(0.08, sleeps)

            # 3) Fallback to activate when extension returns unknown op restore_window
            cur[0]["windowState"] = "minimized"
            unknown_restore[0] = True
            cb_calls.clear()
            r_shot_fb = cu.app_browser("screenshot", tab_id=70, mode="chrome")
            self.assertEqual(r_shot_fb[0]["type"], "image")
            self.assertTrue(any(op == "activate" for op, _ in cb_calls))

            # 4) Non-[AGENT_WIN] minimized tab still raises unless force=true
            cur[0]["isAgentWindow"] = False
            cur[0]["windowState"] = "minimized"
            with self.assertRaises(RuntimeError) as cm:
                cu.app_browser("screenshot", tab_id=70, mode="chrome")
            self.assertIn("minimized", str(cm.exception).lower())

            # 5) _is_cb_readonly("cdp_batch", ...)
            self.assertFalse(cu._is_cb_readonly("cdp_batch", {}))
            self.assertFalse(cu._is_cb_readonly("cdp_batch", {"commands": []}))
            self.assertFalse(cu._is_cb_readonly("cdp_batch", {
                "commands": [
                    {"method": "Page.getLayoutMetrics"},
                    {"method": "Input.dispatchMouseEvent", "params": {"type": "mousePressed"}},
                ]
            }))
            self.assertFalse(cu._is_cb_readonly("cdp_batch", {
                "commands": [{"method": "Runtime.evaluate", "params": {"expression": "1+1"}}]
            }))
            self.assertTrue(cu._is_cb_readonly("cdp_batch", {
                "commands": [
                    {"method": "Page.getLayoutMetrics"},
                    {"method": "Runtime.evaluate", "params": {"expression": "[document.title, location.href]"}},
                ]
            }))
            self.assertTrue(cu._is_cb_readonly("cdp_batch", {
                "_read_only": True,
                "commands": [{"method": "Runtime.evaluate", "params": {"expression": "1+1"}}],
            }))
        finally:
            cu.time.time = orig_time
            cu._cb_call = orig["cb_call"]
            cu._user_presence = orig["user_presence"]
            cu._sleep = orig["sleep"]
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()

    def test_v640_fast_png_and_winrt_ocr_warm_and_recovery(self):
        src = Image.new("RGB", (640, 360), (240, 245, 250))
        draw = ImageDraw.Draw(src)
        draw.rectangle([20, 20, 300, 120], fill=(30, 64, 175))
        png_path = self.tmp_dir / "fast.png"
        cu_helpers.save_png_fast(src, png_path)
        with Image.open(png_path) as decoded:
            self.assertEqual(decoded.size, src.size)
            self.assertEqual(decoded.tobytes(), src.tobytes())

        ocr_img = Image.new("RGB", (800, 200), (255, 255, 255))
        odraw = ImageDraw.Draw(ocr_img)
        try:
            font = ImageFont.truetype(r"C:\Windows\Fonts\segoeui.ttf", 44)
        except Exception:
            font = ImageFont.load_default()
        odraw.text((40, 70), "Save Button 98765", fill=(15, 15, 15), font=font)

        cu_helpers._stop_ocr_worker()
        try:
            self.assertTrue(cu_helpers.warm_ocr_worker(blocking=True, timeout_s=15.0))
            items = cu_helpers.ocr_image_pil(ocr_img)
            self.assertIsInstance(items, list)
            self.assertTrue(items and all({"text", "norm", "cx", "cy", "box"} <= set(it) for it in items))
            joined = " ".join(it["text"] for it in items)
            self.assertIn("Save", joined)
            self.assertIn("98765", joined)

            # Kill worker mid-session and verify clean recovery on next call
            cu_helpers._stop_ocr_worker()
            self.assertIsNone(cu_helpers._OCR_STATE.get("proc"))
            items2 = cu_helpers.ocr_image_pil(ocr_img, query="98765")
            self.assertTrue(len(items2) >= 1)
        finally:
            cu_helpers._stop_ocr_worker()

    def test_v640_background_js_restore_window_and_cdp_batch(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node executable not available")
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');
const calls = [];
let attachedSet = new Set();

const chrome = {
  runtime: {
    id: 'ext-1',
    getManifest: () => ({ version: '1.1.0' }),
    connectNative: () => ({ onMessage: { addListener() {} }, onDisconnect: { addListener() {} }, postMessage() {} }),
    onStartup: { addListener() {} },
    onInstalled: { addListener() {} },
  },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  storage: { session: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
  tabs: {
    onRemoved: { addListener() {} },
    query: async () => [],
    get: async (id) => ({ id, windowId: 1 }),
    update: async () => ({}),
  },
  windows: {
    onRemoved: { addListener() {} },
    getAll: async () => [],
    update: async (id, opts) => {
      calls.push({ fn: 'windows.update', id, opts });
      return { id, state: opts.state };
    },
  },
  downloads: { onCreated: { addListener() {} }, onChanged: { addListener() {} } },
  debugger: {
    onDetach: { addListener() {} },
    onEvent: { addListener() {} },
    getTargets: async () => [],
    attach: async (target) => { attachedSet.add(target.tabId); calls.push({ fn: 'debugger.attach', tabId: target.tabId }); },
    detach: async (target) => { attachedSet.delete(target.tabId); },
    sendCommand: async (target, method, params) => {
      calls.push({ fn: 'sendCommand', target, method, params });
      if (method === 'Runtime.evaluate') return { result: { value: params.expression } };
      return { ok: true, method };
    },
  },
};

const sandbox = {
  chrome,
  console,
  Map, Set, Array, Object, Promise, Error, Number, String, Boolean, JSON, Date, Math,
  setTimeout: (fn, ms, ...args) => { const h = globalThis.setTimeout(fn, ms, ...args); if (h && h.unref) h.unref(); return h; },
  clearTimeout: (h) => globalThis.clearTimeout(h),
};
vm.runInNewContext(code, sandbox);

(async () => {
  const rw = await sandbox.handle({ op: 'restore_window', windowId: 42 });
  assert.deepStrictEqual(JSON.parse(JSON.stringify(rw)), { windowId: 42, state: 'normal' });
  const winCall = calls.find((c) => c.fn === 'windows.update');
  assert.deepStrictEqual(JSON.parse(JSON.stringify(winCall)), { fn: 'windows.update', id: 42, opts: { state: 'normal', focused: false } });

  const batchRes = await sandbox.handle({
    op: 'cdp_batch',
    tabId: 9,
    commands: [
      { method: 'Page.getLayoutMetrics', params: {} },
      { method: 'Runtime.evaluate', params: { expression: 'hello' } },
    ],
  });
  assert.strictEqual(batchRes.length, 2);
  assert.strictEqual(batchRes[0].method, 'Page.getLayoutMetrics');
  assert.strictEqual(batchRes[1].result.value, 'hello');

  let badErr = '';
  try {
    await sandbox.handle({ op: 'cdp_batch', tabId: 9, commands: [{}] });
  } catch (e) {
    badErr = e.message;
  }
  assert.ok(badErr.includes('missing method'));
  console.log('BG_JS_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run([node_bin, "-e", harness, str(BRIDGE_JS)], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("BG_JS_OK", proc.stdout)

    def test_v640_gate2_guard_before_prep_and_last_on_tab_switch_and_click_new_tab(self):
        orig = {
            "cb_call": cu._cb_call,
            "ab_cdp": cu._ab_cdp,
            "ab_wait_load": cu._ab_wait_load,
            "user_presence": cu._user_presence,
            "sleep": cu._sleep,
            "time_fn": cu.time.time,
        }
        agent_tab = {
            "tabId": 10, "windowId": 1, "windowType": "normal", "windowState": "normal",
            "windowFocused": False, "url": "http://127.0.0.1/app", "title": "Agent App",
            "focused": False, "audible": False, "muted": False, "pinned": False,
            "incognito": False, "isAgentWindow": True, "attached": True,
        }
        banking_tab = {
            "tabId": 40, "windowId": 2, "windowType": "normal", "windowState": "normal",
            "windowFocused": False, "url": "https://vietcombank.com.vn/ibanking", "title": "VCB Digibank",
            "focused": False, "audible": False, "muted": False, "pinned": False,
            "incognito": False, "isAgentWindow": False, "attached": False,
        }
        calling_tab = {
            "tabId": 50, "windowId": 2, "windowType": "normal", "windowState": "normal",
            "windowFocused": False, "url": "https://meet.google.com/abc-defg-hij", "title": "Meet - abc-defg-hij",
            "focused": False, "audible": True, "muted": False, "pinned": False,
            "incognito": False, "isAgentWindow": False, "attached": False,
        }

        tabs_state = [[agent_tab, banking_tab]]
        cdp_calls = []
        wait_load_tabs = []
        fake_t = [1000.0]

        def _fake_cb(op, timeout=20.0, **kw):
            if op == "tabs":
                return list(tabs_state[0])
            if op == "activate":
                raise AssertionError("activate should not run on blocked tab")
            return {"ok": True}

        def _fake_ab_cdp(ctx, t, method, timeout=20.0, **params):
            cdp_calls.append((t.get("tabId"), method, params))
            if method == "Runtime.evaluate":
                expr = str(params.get("expression") or "")
                if "occludedBy" in expr or "scrollIntoViewIfNeeded" in expr:
                    return {"result": {"value": {"x": 25, "y": 25, "tag": "a", "label": "Open"}}}
                if "[document.title, location.href]" in expr:
                    return {"result": {"value": ["Agent App", "http://127.0.0.1/app"]}}
            return {}

        def _fake_wait_load(ctx, t, timeout=15.0):
            wait_load_tabs.append(t.get("tabId"))

        try:
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._cb_call = _fake_cb
            cu._ab_cdp = _fake_ab_cdp
            cu._ab_wait_load = _fake_wait_load
            cu._user_presence = lambda: {"fg_proc": "", "idle_ms": 9999}
            cu.time.time = lambda: fake_t[0]
            cu._sleep = lambda s: fake_t.__setitem__(0, fake_t[0] + float(s))

            # 1) batch switching from [AGENT_WIN] tab_id=10 to [BANKING] tab_id=40 must block BEFORE _ab_prep / ctx["last"]
            cu._AB_CTX["chrome"]["emu"].add("chrome:10")
            cu._AB_CTX["chrome"]["last"] = "chrome:10"
            cdp_calls.clear()
            with self.assertRaises(PermissionError) as cm1:
                cu.app_browser("batch", mode="chrome", tab_id=10, steps=[{"action": "activate", "tab_id": 40}])
            self.assertIn("[BANKING:BLOCKED]", str(cm1.exception))
            self.assertEqual(cdp_calls, [])
            self.assertEqual(cu._AB_CTX["chrome"]["last"], "chrome:10")
            self.assertNotIn("chrome:40", cu._AB_CTX["chrome"]["emu"])

            # 2) click opening a new [BANKING] or [CALLING] tab must block BEFORE mutating ctx["last"] or _ab_wait_load
            for new_tab, tag in ((banking_tab, "[BANKING:BLOCKED]"), (calling_tab, "[CALLING:BLOCKED]")):
                cu._AB_CTX["chrome"]["emu"] = {"chrome:10"}
                cu._AB_CTX["chrome"]["last"] = "chrome:10"
                tabs_state[0] = [agent_tab]
                wait_load_tabs.clear()

                def _cb_spawn_on_click(op, timeout=20.0, _nt=new_tab, **kw):
                    if op == "tabs":
                        return list(tabs_state[0])
                    return {"ok": True}

                def _cdp_spawn_on_click(ctx, t, method, timeout=20.0, _nt=new_tab, **params):
                    res = _fake_ab_cdp(ctx, t, method, timeout=timeout, **params)
                    if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
                        tabs_state[0] = [agent_tab, _nt]
                    return res

                cu._cb_call = _cb_spawn_on_click
                cu._ab_cdp = _cdp_spawn_on_click
                with self.assertRaises(PermissionError) as cm2:
                    cu.app_browser("click", mode="chrome", tab_id=10, selector="#open-sensitive")
                self.assertIn(tag, str(cm2.exception))
                self.assertEqual(cu._AB_CTX["chrome"]["last"], "chrome:10")
                self.assertEqual(wait_load_tabs, [])
        finally:
            cu.time.time = orig["time_fn"]
            cu._cb_call = orig["cb_call"]
            cu._ab_cdp = orig["ab_cdp"]
            cu._ab_wait_load = orig["ab_wait_load"]
            cu._user_presence = orig["user_presence"]
            cu._sleep = orig["sleep"]
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()


    def test_ui_regions_prefix_fallback_and_pyproject_packaging(self):
        import tomllib
        repo_root = Path(__file__).resolve().parent.parent
        pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
        st = pyproject.get("tool", {}).get("setuptools", {})
        self.assertEqual(pyproject.get("project", {}).get("version"), "6.5.0")
        self.assertEqual(st.get("package-dir"), {"": "src"})
        self.assertIn("agy_computer_use_mcp", st.get("py-modules", []))
        self.assertIn("cu_helpers", st.get("py-modules", []))
        self.assertIn("src/ui_regions.json", st.get("data-files", {}).get("share/agy-cpt-use-mcp", []))

        # Verify _default_ui_regions_path falls back to <sys.prefix>/share/agy-cpt-use-mcp/ui_regions.json
        fake_scripts = self.tmp_dir / "site-packages"
        fake_scripts.mkdir()
        fake_prefix = self.tmp_dir / "venv"
        shared_cfg = fake_prefix / "share" / "agy-cpt-use-mcp" / "ui_regions.json"
        shared_cfg.parent.mkdir(parents=True)
        shared_cfg.write_text('{"calc.exe": {"default": [0.1, 0.1, 0.9, 0.9]}}', encoding="utf-8")

        orig_scripts = cu_helpers._SCRIPTS_DIR
        orig_prefix = sys.prefix
        try:
            cu_helpers._SCRIPTS_DIR = fake_scripts
            sys.prefix = str(fake_prefix)
            resolved = cu_helpers._default_ui_regions_path()
            self.assertEqual(resolved, shared_cfg)
            self.assertIn("calc.exe", cu_helpers.load_ui_regions(resolved))
        finally:
            cu_helpers._SCRIPTS_DIR = orig_scripts
            sys.prefix = orig_prefix

    def test_sou_brand_identity_and_bridge_version_preserved(self):
        self.assertEqual(cu.SERVER_VERSION, "6.5.0")

        # 1) CLI --version/--about banner and MCP initialize serverInfo preserve .sou identity
        ver_proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "agy_computer_use_mcp.py"), "--version"],
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(ver_proc.returncode, 0)
        self.assertIn("agy-cpt-use-mcp.sou v6.5.0", ver_proc.stdout)
        self.assertIn("https://sou.io.vn", ver_proc.stdout)
        self.assertIn("@athsou", ver_proc.stdout)

        replies = []
        orig_write = cu._write
        try:
            cu._write = lambda obj: replies.append(obj)
            cu._handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        finally:
            cu._write = orig_write
        self.assertEqual(replies[0]["result"]["serverInfo"], {"name": "agy-cpt-use-mcp.sou", "version": "6.5.0"})

        # 2) Overlay capsule keeps "· .sou" brand mark
        ov_src = (SCRIPTS_DIR / "agy_screen_overlay.py").read_text(encoding="utf-8")
        self.assertIn('brand_txt = "· .sou"', ov_src)
        self.assertIn("_draw_centered(pad + brand_x, brand_txt", ov_src)

        # 3) macro_to_python keeps .sou signature
        macro_code = utils.macro_to_python({"name": "demo", "steps": []})
        self.assertIn("Exported by agy-cpt-use-mcp.sou (by Sou · https://sou.io.vn)", macro_code)

        # 4) Chrome Bridge v1.1.0 + .sou icons (no hardcoded manifest key)
        ext_dir = REPO_ROOT / "chrome-bridge" / "extension"
        manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("version"), "1.2.0")
        self.assertNotIn("key", manifest)
        self.assertEqual(
            manifest.get("icons"),
            {"16": "icons/icon16.png", "48": "icons/icon48.png", "128": "icons/icon128.png"},
        )
        for rel in manifest["icons"].values():
            self.assertTrue((ext_dir / rel).is_file(), f"Missing icon: {rel}")

        inst_src = (REPO_ROOT / "chrome-bridge" / "install.py").read_text(encoding="utf-8")
        self.assertIn('"version": "1.2.0"', inst_src)
        self.assertIn('"icons": {"16": "icons/icon16.png", "48": "icons/icon48.png", "128": "icons/icon128.png"}', inst_src)

if __name__ == "__main__":
    unittest.main()
