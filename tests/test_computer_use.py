#!/usr/bin/env python3
"""Comprehensive test suite for upgraded agy-computer-use (Tier 1 + Tier 2)."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import functools
import http.server
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "src"
BRIDGE_DIR = REPO_ROOT / "chrome-bridge"
_mcp_env = os.environ.get("AGY_MCP_SCHEMA_DIR", "").strip()
MCP_DIR = Path(_mcp_env) if _mcp_env else None

sys.path.insert(0, str(SCRIPTS_DIR))
import agy_computer_use_mcp as cu  # noqa: E402
import cu_helpers  # noqa: E402


cases: list[tuple[str, object, object]] = []


def check(name: str, val, pred):
    cases.append((name, val, pred))


def _check_schema_node(node, path="root") -> list[str]:
    errs = []
    if isinstance(node, dict):
        t = node.get("type")
        if isinstance(t, list):
            errs.append(f"{path}: union type list {t!r} rejected by strict model schemas")
        if t == "array" and "items" not in node:
            errs.append(f"{path}: array missing items schema")
        for k, v in node.items():
            errs.extend(_check_schema_node(v, f"{path}.{k}"))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            errs.extend(_check_schema_node(v, f"{path}[{i}]"))
    return errs


def run_static_and_mcp_stdio(tmp: Path, ci_mode: bool = False):
    # 1. Compile / JS syntax checks
    js = BRIDGE_DIR / "extension" / "background.js"
    if shutil.which("node"):
        node_chk = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
        check("node --check chrome-bridge background.js", (node_chk.returncode, node_chk.stderr.strip()), lambda r: r[0] == 0)
    else:
        print("SKIP node --check (node not found in PATH)")

    py_files = [
        SCRIPTS_DIR / "agy_computer_use_mcp.py",
        SCRIPTS_DIR / "agy_computer_use_utils.py",
        SCRIPTS_DIR / "cu_helpers.py",
        SCRIPTS_DIR / "cu_batch_runner.py",
        SCRIPTS_DIR / "agy_screen_overlay.py",
        BRIDGE_DIR / "install.py",
        BRIDGE_DIR / "host" / "agy_chrome_host.py",
    ]
    comp = subprocess.run([sys.executable, "-m", "py_compile", *[str(p) for p in py_files]], capture_output=True, text=True)
    check("py_compile all computer-use Python modules", comp.returncode, lambda c: c == 0)

    # 2. MCP JSON-RPC stdio test (initialize + tools/list)
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPTS_DIR / "agy_computer_use_mcp.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env={**os.environ, "AGY_CU_SESSION_ID": "test_mcp_rpc", "TEMP": str(tmp)},
    )
    try:
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_foreground_window", "arguments": {}}},
        ]
        out_raw, err_raw = proc.communicate("\n".join(json.dumps(r) for r in reqs) + "\n", timeout=15)
    except Exception:
        proc.kill()
        raise
    lines = [json.loads(ln) for ln in out_raw.splitlines() if ln.strip()]
    init_res = next((m["result"] for m in lines if m.get("id") == 1), {})
    list_res = next((m["result"] for m in lines if m.get("id") == 2), {})
    call_res = next((m["result"] for m in lines if m.get("id") == 3), {})
    call_txt = ((call_res.get("content") or [{}])[0]).get("text", "")
    tools = list_res.get("tools") or []
    schema_errs = [e for t in tools for e in _check_schema_node(t.get("inputSchema"), t["name"])]
    ann_errs = []
    for t in tools:
        ann = t.get("annotations")
        if not isinstance(ann, dict):
            ann_errs.append(f"{t.get('name')}:missing_annotations")
            continue
        for hk in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            if type(ann.get(hk)) is not bool:
                ann_errs.append(f"{t.get('name')}:{hk}={ann.get(hk)!r}")
    check(
        "MCP stdio initialize, tools/list (32 tools v6.5.0) & tools/call (get_foreground_window)",
        (proc.returncode, init_res.get("serverInfo", {}).get("version"), len(tools), schema_errs,
         bool(not call_res.get("isError") and '"hwnd"' in call_txt)),
        lambda r: r == (0, "6.5.0", 32, [], True),
    )
    check(
        "MCP stdio tools/list (32 tools v6.5.0) annotations have all 4 literal booleans",
        (len(tools), ann_errs),
        lambda r: r == (32, []),
    )

    # 3. Optional parity check between TOOLS / SERVER_INSTRUCTIONS and external MCP schema directory
    if MCP_DIR and MCP_DIR.is_dir():
        disk_jsons = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in MCP_DIR.glob("*.json")}
        disk_inst = (MCP_DIR / "instructions.md").read_text(encoding="utf-8")
        mismatches = []
        for t in cu.TOOLS:
            dj = disk_jsons.get(t["name"])
            if not dj:
                mismatches.append(f"missing:{t['name']}")
                continue
            if dj.get("description") != t["description"]:
                mismatches.append(f"desc:{t['name']}")
            if sorted(dj.get("parameters", {}).get("properties", {}).keys()) != sorted(t["inputSchema"].get("properties", {}).keys()):
                mismatches.append(f"props:{t['name']}")
        check(
            "Disk MCP JSONs & instructions.md 100% match agy_computer_use_mcp.py",
            (len(disk_jsons), disk_inst == cu.SERVER_INSTRUCTIONS, mismatches),
            lambda r: r == (32, True, []),
        )
    else:
        print("SKIP disk MCP JSON parity check (AGY_MCP_SCHEMA_DIR not set)")

    # 4. Overlay process smoke run (skipped in --ci headless sessions)
    if ci_mode:
        print("SKIP agy_screen_overlay.py smoke run (--ci mode)")
    else:
        ov = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "agy_screen_overlay.py"), "--timeout", "1.2", "--session", "test_cu"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        check("agy_screen_overlay.py --timeout 1.2 --session test_cu exits 0", ov.returncode, lambda c: c == 0)


def run_unit_and_mock_tests(tmp: Path):
    # 1. crop_region_pil & draw_som_pil
    src = Image.new("RGB", (2000, 1000), (240, 240, 240))
    crop_full, small, org, sc = cu_helpers.crop_region_pil(src, [200, 100, 600, 300], (0, 0), 0.5, 1280)
    som_img = cu_helpers.draw_som_pil(small, [(1, (450, 240, 520, 280))], org, sc)
    check(
        "crop_region_pil 1:1 crop & draw_som_pil preserves origin and renders pills",
        (crop_full.size, small.size, org, sc, som_img.size, som_img.getpixel((0, 0)) != (0, 0, 0)),
        lambda r: r[0] == (800, 400) and r[1] == (800, 400) and r[2] == (400, 200) and r[3] == 1.0 and r[4] == (800, 400),
    )

    # 2. _ab_screenshot region zoom & DPR coordinate round-trip + _AB_CTX isolation
    orig_cdp = cu._ab_cdp
    orig_eval = cu._ab_eval
    orig_pick = cu._ab_pick
    orig_prep = cu._ab_prep
    orig_shown = cu._ab_shown
    orig_targets = cu._ab_targets
    orig_sleep = cu._sleep

    buf_png = io.BytesIO()
    Image.new("RGB", (1920, 1200), (20, 90, 160)).save(buf_png, format="PNG")
    b64_png = base64.b64encode(buf_png.getvalue()).decode("ascii")
    clicks_seen = []

    def fake_pick(ctx, mode, tab, force=False):
        return {"id": "tab-101", "kind": "cdp" if mode == "app" else "chrome", "tabId": 101, "url": "http://127.0.0.1/", "title": "Test"}

    def fake_cdp(ctx, t, method, timeout=20.0, **params):
        if method == "Page.captureScreenshot":
            return {"data": b64_png}
        if method == "Page.getLayoutMetrics":
            return {"cssVisualViewport": {"clientWidth": 1280}}
        if method == "Input.dispatchMouseEvent":
            clicks_seen.append(params)
            return {}
        return {}

    try:
        cu._ab_pick = fake_pick
        cu._ab_prep = lambda ctx, t, mode: None
        cu._ab_shown = lambda ctx, t: True
        cu._ab_targets = lambda mode: [{"id": "tab-101", "tabId": 101, "url": "http://127.0.0.1/", "title": "Test", "focused": False}]
        cu._ab_cdp = fake_cdp
        cu._ab_eval = lambda ctx, t, expr, timeout=20.0: 1280
        cu._sleep = lambda s: None

        cu.app_browser("screenshot", max_dim=1280, mode="app")
        cu.app_browser("screenshot", region=[300, 200, 700, 500], max_dim=1280, mode="app")
        cu.app_browser("click", x=300, y=225, mode="app")
        pressed = [c for c in clicks_seen if c.get("type") == "mousePressed"]
        ctx_app = cu._AB_CTX["app"]
        ctx_chrome = cu._AB_CTX["chrome"]
        check(
            "_ab_screenshot region zoom DPR=1.5 -> click CSS coords exact & _AB_CTX isolated",
            (
                round(ctx_app["origin"]["tab-101"][0], 2),
                round(ctx_app["origin"]["tab-101"][1], 2),
                round(pressed[-1]["x"], 2) if pressed else None,
                round(pressed[-1]["y"], 2) if pressed else None,
                "tab-101" not in ctx_chrome["origin"],
            ),
            lambda r: r[0] == 300.0 and r[1] == 200.0 and abs(r[2] - 500.0) < 1.0 and abs(r[3] - 350.0) < 1.0 and r[4],
        )
    finally:
        cu._ab_cdp = orig_cdp
        cu._ab_eval = orig_eval
        cu._ab_pick = orig_pick
        cu._ab_prep = orig_prep
        cu._ab_shown = orig_shown
        cu._ab_targets = orig_targets
        cu._sleep = orig_sleep
        cu._AB_CTX["app"] = cu._new_browser_ctx()
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()

    # 3. _verify_typed pre-existing text trap & password clipboard guard
    class FakeField:
        ControlTypeName = "EditControl"
        IsPassword = False

    reads = iter(["book", "book", "book"])
    orig_read = cu._read_focused_text
    try:
        cu._read_focused_text = lambda c, n: next(reads, "book")
        r_dup = cu._verify_typed("ok", focused=FakeField(), pre_text="book")
        cu._read_focused_text = lambda c, n: "book ok"
        r_ok = cu._verify_typed("ok", focused=FakeField(), pre_text="book")
        check(
            "_verify_typed rejects unchanged 'book' for 'ok' and accepts 'book ok'",
            ("WARNING" in r_dup, "verified" in r_ok),
            lambda r: r == (True, True),
        )
    finally:
        cu._read_focused_text = orig_read

    class FakePw:
        ControlTypeName = "EditControl"
        IsPassword = True

    orig_focus = cu._focused_ctrl_safe
    orig_paste = cu.paste_text
    orig_send_txt = cu.send_unicode_text
    orig_ime = cu._vn_ime_running
    orig_fg = cu._class_name
    paste_calls, send_calls = [], []
    try:
        cu._focused_ctrl_safe = lambda: FakePw()
        cu._vn_ime_running = lambda: "UniKey"
        cu._class_name = lambda h: "Notepad"
        cu.paste_text = lambda t: paste_calls.append(t)
        cu.send_unicode_text = lambda t: send_calls.append(t)
        res_pw = cu.type_text("MySecret!123")
        check(
            "type_text never puts password on clipboard even when UniKey is active",
            (paste_calls, send_calls, "(password field)" in res_pw),
            lambda r: r == ([], ["MySecret!123"], True),
        )
    finally:
        cu._focused_ctrl_safe = orig_focus
        cu.paste_text = orig_paste
        cu.send_unicode_text = orig_send_txt
        cu._vn_ime_running = orig_ime
        cu._class_name = orig_fg

    # 4. Mock chrome-bridge TCP host: done (0 tabs / attached user tab / owned tab), logs, dialog, downloads, activate, upload, browser macro
    cb_ops = []
    bridge_tabs = [
        {"tabId": 10, "url": "https://mail.example.com", "title": "Inbox", "focused": True, "attached": True, "dialog": {"type": "alert", "message": "Confirm?"}},
    ]
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    token = "test-bridge-tok"
    stop_srv = threading.Event()

    def serve_bridge():
        srv.settimeout(0.2)
        while not stop_srv.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                f = conn.makefile("rwb")
                auth = json.loads(f.readline() or b"{}")
                if auth.get("token") != token:
                    f.write(b'{"ok":false}\n')
                    f.flush()
                    continue
                f.write(b'{"ok":true}\n')
                f.flush()
                while not stop_srv.is_set():
                    raw = f.readline()
                    if not raw:
                        break
                    req = json.loads(raw)
                    op = req.get("op")
                    cb_ops.append((op, req))
                    res = None
                    if op == "tabs":
                        res = list(bridge_tabs)
                    elif op == "create":
                        new_tid = 200 + len(bridge_tabs)
                        res = {"tabId": new_tid, "windowId": 99 if req.get("isolate") else 1, "newWindow": bool(req.get("newWindow"))}
                        bridge_tabs.append({
                            "tabId": new_tid, "windowId": res["windowId"], "isAgentWindow": bool(req.get("isolate")),
                            "url": "https://thuedientu.gdt.gov.vn/", "title": "Tax Portal", "focused": False, "attached": True,
                        })
                    elif op == "attach":
                        res = {"ok": True}
                    elif op == "detach":
                        for row in bridge_tabs:
                            if row["tabId"] == req.get("tabId"):
                                row["attached"] = False
                        res = {"ok": True}
                    elif op == "logs":
                        res = {"console": ["log: init"], "network": ["200 fetch /api/tax"], "console_total": 1, "network_total": 1}
                    elif op == "dialog":
                        res = {"handled": {"type": "alert"}, "accept": req.get("accept")}
                    elif op == "downloads":
                        res = {"items": [{"filename": "report.pdf", "state": "complete"}]}
                    elif op == "activate":
                        res = {"ok": True}
                    elif op == "upload":
                        res = {"uploaded": req.get("files"), "via": "fileChooser"}
                    elif op == "cdp":
                        method = req.get("method")
                        expr = (req.get("params") or {}).get("expression", "")
                        if method == "Runtime.evaluate":
                            if "window.__agyRefs" in expr and "CSS.escape" in expr:
                                res = {"result": {"value": {"type": "password", "sel": "#pw-box", "label": "Password"}}}
                            elif "stale_or_unknown_ref" in expr or "__agyWalk" in expr:
                                res = {"result": {"value": {"x": 100, "y": 50, "tag": "input", "type": "password", "label": "Password", "occludedBy": "", "disabled": False}}}
                            elif "rootFrame" in expr or "nextRef" in expr:
                                res = {"result": {"value": {"nextRef": 3, "count": 1, "frame": "top", "items": [{"ref": 2, "tag": "input", "type": "password", "role": "textbox", "label": "Password", "x": 100, "y": 50, "w": 120, "h": 30}]}}}
                            elif "HTMLInputElement" in expr or "dispatchEvent" in expr:
                                res = {"result": {"value": True}}
                            elif "[document.title, location.href]" in expr:
                                res = {"result": {"value": ["Mock Tab", "https://chat.zalo.me/"]}}
                            elif "readyState" in expr:
                                res = {"result": {"value": "complete"}}
                            else:
                                res = {"result": {"value": "ok"}}
                        else:
                            res = {}
                    f.write((json.dumps({"id": req["id"], "result": res}) + "\n").encode())
                    f.flush()

    t_srv = threading.Thread(target=serve_bridge, daemon=True)
    t_srv.start()

    cb_dir = tmp / "cb_cache"
    cb_dir.mkdir()
    info_pid_file = cb_dir / "chrome_bridge_99999.json"
    info_pid_file.write_text(json.dumps({"pid": 99999, "port": port, "token": token}), encoding="utf-8")

    orig_cb_dir, orig_cb_info, orig_cb_own, orig_macro_dir = cu.CB_CACHE_DIR, cu.CB_INFO, cu.CB_OWN, cu.MACRO_DIR
    orig_cb_state = dict(cu._CB)
    try:
        cu.CB_CACHE_DIR = cb_dir
        cu.CB_INFO = cb_dir / "chrome_bridge.json"
        cu.CB_OWN = cb_dir / "chrome_own_tabs.json"
        cu._CB.update(sock=None, file=None)
        cu.MACRO_DIR = tmp / "macros"

        r_logs = cu.app_browser("logs", mode="chrome", tab=0)
        r_dl = cu.app_browser("downloads", mode="chrome")
        r_act = cu.app_browser("activate", mode="chrome", tab=0)
        r_dlg = cu.app_browser("dialog", mode="chrome", tab=0, accept=True)
        (tmp / "doc.pdf").write_bytes(b"%PDF-1.4\n")
        r_upl = cu.app_browser("upload", mode="chrome", tab=0, selector="input[type=file]", files=[str(tmp / "doc.pdf")])

        # Macro recording on chrome_browser with ref + password redaction + replay
        cu.handle_tool_call("macro", {"action": "start", "name": "cb_login"})
        cu.handle_tool_call("chrome_browser", {"action": "type", "tab": 0, "ref": 2, "text": "mySecretPass99"})
        saved_msg = cu.handle_tool_call("macro", {"action": "stop"})["content"][0]["text"]
        macro_json = json.loads((cu.MACRO_DIR / "cb_login.json").read_text(encoding="utf-8"))

        # done with user attached tab, then done with 0 attached/0 tabs
        r_done_user = cu.app_browser("done", mode="chrome")
        bridge_tabs.clear()
        r_done_zero = cu.app_browser("done", mode="chrome")

        # Diagnostic split when bridge connection fails: Chrome running vs no browser running
        orig_find_chrome = cu.find_chrome_window
        orig_proc_name = cu._process_name
        try:
            cu.find_chrome_window = lambda: 12345
            cu._process_name = lambda h: "chrome.exe"
            diag_open = cu._cb_diagnose_error()

            import psutil as _psutil
            orig_iter = _psutil.process_iter
            cu.find_chrome_window = lambda: None
            _psutil.process_iter = lambda attrs=None: []
            diag_closed = cu._cb_diagnose_error()
            _psutil.process_iter = orig_iter
        finally:
            cu.find_chrome_window = orig_find_chrome
            cu._process_name = orig_proc_name

        check(
            "Mock chrome-bridge & _cb_diagnose_error: logs/downloads/activate/dialog/upload/done/macro/diag",
            (
                r_logs.get("console") == ["log: init"],
                r_dl.get("items", [{}])[0].get("filename") == "report.pdf",
                any(op == "activate" for op, _ in cb_ops),
                "Handled JS dialog" in r_dlg,
                "Uploaded" in r_upl,
                "Released Chrome debugger (1 tab(s)" in r_done_user,
                "Released Chrome debugger (0 tab(s)" in r_done_zero,
                macro_json["steps"][0]["tool"] == "chrome_browser",
                macro_json["steps"][0]["args"].get("selector") == "#pw-box",
                macro_json["steps"][0]["args"].get("text") == "{{password}}",
                "ref" not in macro_json["steps"][0]["args"],
                "Chrome/Edge is running (chrome.exe)" in diag_open,
                "No Chrome/Edge browser is running" in diag_closed,
            ),
            lambda flags: all(flags),
        )

        # 5. Privacy classifiers, Win32 LASTINPUTINFO self-input filter, Chrome calling/chat/minimized isolation & _guard
        bridge_tabs[:] = [
            {"tabId": 31, "windowId": 1, "url": "https://www.messenger.com/t/999", "title": "Messenger | Cuộc gọi", "focused": True, "audible": True, "muted": False, "windowType": "normal", "windowState": "normal", "attached": False},
            {"tabId": 32, "windowId": 1, "url": "https://chat.zalo.me/", "title": "Zalo Web", "focused": False, "audible": False, "muted": False, "windowType": "normal", "windowState": "normal", "attached": False},
            {"tabId": 33, "windowId": 2, "url": "https://thuedientu.gdt.gov.vn/", "title": "Thuế điện tử", "focused": False, "audible": False, "muted": False, "windowType": "normal", "windowState": "minimized", "attached": False},
        ]
        cb_ops.clear()
        tabs_txt = cu.app_browser("tabs", mode="chrome")
        err_call_block = ""
        try:
            cu.app_browser("click", tab=0, selector="#x", mode="chrome")
        except PermissionError as exc:
            err_call_block = str(exc)
        err_chat_write = ""
        try:
            cu.app_browser("type", tab=1, selector="#x", text="hi", mode="chrome")
        except PermissionError as exc:
            err_chat_write = str(exc)
        zalo_read = cu.app_browser("read", tab=1, selector="#x", mode="chrome")
        orig_sleep_cb = cu._sleep
        cu._sleep = lambda s: None
        try:
            open_iso = cu.app_browser("open", url="https://thuedientu.gdt.gov.vn/", mode="chrome")
        finally:
            cu._sleep = orig_sleep_cb
        create_ops = [req for op, req in cb_ops if op == "create"]
        err_min_shot = ""
        try:
            cu.app_browser("screenshot", tab=2, mode="chrome")
        except RuntimeError as exc:
            err_min_shot = str(exc)
        forced_call = cu.app_browser("eval", tab=0, script="1+1", force=True, mode="chrome")

        # Pure classifier anti-false-positive checks + LASTINPUTINFO wraparound & self-input filter
        orig_span = dict(cu._SELF_INPUT_SPAN)
        orig_get_lii = cu.u32.GetLastInputInfo
        orig_tc64 = cu.k32.GetTickCount64
        try:
            cu._SELF_INPUT_SPAN.update(t0=0xFFFFFFE0, t1=0x00000010, valid=True)
            cu.k32.GetTickCount64 = lambda: 0x00000030
            def fake_lii_self(ptr):
                ctypes.cast(ptr, ctypes.POINTER(cu.LASTINPUTINFO)).contents.dwTime = 0x00000005
                return 1
            cu.u32.GetLastInputInfo = fake_lii_self
            idle_self = cu._user_idle_ms()
            cu._SELF_INPUT_SPAN["valid"] = False
            cu.k32.GetTickCount64 = lambda: 0x00000100
            def fake_lii_human(ptr):
                ctypes.cast(ptr, ctypes.POINTER(cu.LASTINPUTINFO)).contents.dwTime = 0xFFFFFFFC
                return 1
            cu.u32.GetLastInputInfo = fake_lii_human
            idle_wrap = cu._user_idle_ms()
        finally:
            cu._SELF_INPUT_SPAN.update(orig_span)
            cu.u32.GetLastInputInfo = orig_get_lii
            cu.k32.GetTickCount64 = orig_tc64

        # Desktop _guard check while user is active in Zalo
        orig_pres = cu._user_presence
        orig_isw = cu.u32.IsWindow
        orig_pname = cu._process_name
        orig_wtxt = cu._window_text
        err_desk_chat = ""
        try:
            cu._user_presence = lambda: {"idle_ms": 200, "fg": 777, "fg_proc": "zalo.exe", "fg_title": "Zalo", "fg_cat": "PRIVATE_CHAT", "user_busy": True}
            cu.u32.IsWindow = lambda h: True
            cu._process_name = lambda h: "notepad.exe"
            cu._window_text = lambda h: "Untitled - Notepad"
            try:
                cu._guard("click_element", {"hwnd": 888, "name": "Save"})
            except PermissionError as exc:
                err_desk_chat = str(exc)
        finally:
            cu._user_presence = orig_pres
            cu.u32.IsWindow = orig_isw
            cu._process_name = orig_pname
            cu._window_text = orig_wtxt

        # Elevated Admin window UIPI guard + macro export_python action
        orig_isw2 = cu.u32.IsWindow
        orig_elev = cu_helpers.is_window_elevated
        orig_self_elev = cu._SELF_ELEVATED
        orig_pname2 = cu._process_name
        orig_wtxt2 = cu._window_text
        err_admin = ""
        try:
            cu._SELF_ELEVATED = False
            cu.u32.IsWindow = lambda h: True
            cu._process_name = lambda h: "regedit.exe"
            cu._window_text = lambda h: "Registry Editor"
            cu_helpers.is_window_elevated = lambda h, u=None, k=None: True
            try:
                cu._guard("click_element", {"hwnd": 999, "name": "File"})
            except PermissionError as exc:
                err_admin = str(exc)
        finally:
            cu._SELF_ELEVATED = orig_self_elev
            cu.u32.IsWindow = orig_isw2
            cu._process_name = orig_pname2
            cu._window_text = orig_wtxt2
            cu_helpers.is_window_elevated = orig_elev

        (cu.MACRO_DIR).mkdir(parents=True, exist_ok=True)
        (cu.MACRO_DIR / "sample_exp.json").write_text(json.dumps({
            "name": "sample_exp", "params": ["url"],
            "steps": [{"tool": "chrome_browser", "args": {"action": "open", "url": "{{url}}", "new_tab": True}}],
        }), encoding="utf-8")
        exported_py = cu.macro("export_python", name="sample_exp")
        compile(exported_py, "<exported_macro>", "exec")

        check(
            "Privacy/Presence classifiers, ADMIN UIPI guard, macro export_python, LASTINPUTINFO wrap/self filter & _guard",
            (
                "[CALLING]" in tabs_txt and "[PRIVATE_CHAT]" in tabs_txt,
                "[CALLING:BLOCKED]" in err_call_block,
                "[PRIVATE_CHAT:PAUSE]" in err_chat_write and "http" in zalo_read,
                "[ADMIN:BLOCKED]" in err_admin,
                "def run_macro(" in exported_py and "'new_tab': True" in exported_py,
                bool(create_ops and create_ops[-1].get("isolate") is True) and "isolated Chrome window" in open_iso,
                "minimized" in err_min_shot.lower(),
                forced_call is not None,
                cu_helpers.classify_browser_tab("https://www.facebook.com/groups/475713519661207", "Onmyoji") is None,
                cu_helpers.classify_browser_tab("https://www.youtube.com/watch?v=1", "Video call tutorial", audible=True) is None,
                cu_helpers.classify_browser_tab("https://rophim10.ink/xem-phim/1", "Phim Tap 21", audible=True) is None,
                cu_helpers.classify_browser_tab("https://vcbdigibank.vietcombank.com.vn/", "VCB") == "BANKING",
                cu_helpers.classify_browser_tab("https://messenger.com/t/1", "Chat", audible=True) == "CALLING",
                cu_helpers.classify_desktop_window("antigravity.exe", "bank_test.py") is None,
                ctypes.sizeof(cu.LASTINPUTINFO) == 8 and idle_self is None and idle_wrap == 0x104,
                "[PRIVATE_CHAT:PAUSE]" in err_desk_chat,
            ),
            lambda flags: all(flags),
        )
    finally:
        stop_srv.set()
        if cu._CB.get("sock"):
            try:
                cu._CB["sock"].close()
            except Exception:
                pass
        srv.close()
        t_srv.join(timeout=2)
        cu.CB_CACHE_DIR, cu.CB_INFO, cu.CB_OWN, cu.MACRO_DIR = orig_cb_dir, orig_cb_info, orig_cb_own, orig_macro_dir
        cu._CB.update(orig_cb_state)
        cu._MACRO.update(rec=None, playing=False)
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()

    # 5. v6.1.0 upgrades: draw_grid_pil, PrintWindow DPI-pad fix, auto-grid on 0 UIA elements, capture_after, desktop_batch + guard
    base_game = Image.new("RGB", (1280, 756), (30, 35, 50))
    gridded = cu_helpers.draw_grid_pil(base_game, step=0)
    zoom_crop = Image.new("RGB", (500, 360), (40, 45, 60))
    gridded_zoom = cu_helpers.draw_grid_pil(zoom_crop, step=0)

    # 5.0) PrintWindow 125% DPI-pad detector & unpadder (positive + 3 anti-false-positive checks)
    dpi_padded = Image.new("RGBA", (1422, 840), (0, 0, 0, 255))
    dpi_padded.paste((90, 110, 140, 255), (0, 0, 1138, 672))
    det_pad = cu_helpers.detect_printwindow_dpi_pad(dpi_padded)
    unpadded = cu_helpers.fix_printwindow_dpi_pad(dpi_padded, det_pad)
    full_normal = Image.new("RGB", (1422, 840), (40, 50, 60))
    bot_bar_only = Image.new("RGB", (1422, 840), (0, 0, 0))
    bot_bar_only.paste((40, 50, 60), (0, 0, 1422, 672))
    letterboxed = Image.new("RGB", (1422, 840), (0, 0, 0))
    letterboxed.paste((40, 50, 60), (200, 150, 1222, 690))
    dpi_pad_ok = (
        det_pad == (1138, 672)
        and unpadded.size == (1422, 840)
        and unpadded.convert("RGB").getpixel((1400, 820)) != (0, 0, 0)
        and cu_helpers.detect_printwindow_dpi_pad(full_normal) is None
        and cu_helpers.detect_printwindow_dpi_pad(bot_bar_only) is None
        and cu_helpers.detect_printwindow_dpi_pad(letterboxed) is None
    )

    orig_cap_pil = cu._capture_window_pil
    orig_som_boxes = cu._interactive_som_boxes
    orig_is_fg = cu._is_foreground
    orig_click_at = cu.click_at
    orig_type_text = cu.type_text
    orig_ensure_fg = cu.ensure_foreground
    orig_sleep2 = cu._sleep
    orig_resolve_cap = cu._resolve_capture_hwnd
    orig_is_win = cu.u32.IsWindow
    orig_win_snap = cu._window_snapshot
    orig_desc_chg = cu._describe_change
    events_log = []
    try:
        cu._capture_window_pil = lambda hwnd: (Image.new("RGB", (1422, 840), (24, 30, 45)), (930, 290))
        cu._interactive_som_boxes = lambda hwnd: []  # simulate DirectX/canvas game with 0 UIA elements
        cu._is_foreground = lambda hwnd: True
        cu.ensure_foreground = lambda hwnd: None
        cu._sleep = lambda s: None
        cu._window_snapshot = lambda: {}
        cu._describe_change = lambda b: ""
        cu._resolve_capture_hwnd = lambda n, a: 52234308
        cu.u32.IsWindow = lambda h: True
        cu.click_at = lambda x, y, btn="left", dbl=False, clicks=1: (events_log.append(("click", x, y)), f"Clicked ({x}, {y}) [left, clicks={clicks}] on HWND 52234308 'Game'")[1]
        cu.type_text = lambda text, enter=False, method="auto": (events_log.append(("type", text, enter)), f"Typed {text!r}")[1]

        # 5a) capture_window(include_som=True) on 0-UIA canvas auto-enables coordinate grid & returns compact JPEG
        cap_auto = cu.capture_window(52234308, max_dim=1280, include_som=True)
        auto_note = cap_auto[1]["text"]
        import re as _re_sid
        sid_m = _re_sid.search(r"shot_id=(s\d+)", auto_note)
        sid = sid_m.group(1) if sid_m else ""

        # 5b) click_screen(..., capture_after=True) clicks + returns fresh gridded JPEG + new shot_id in ONE call
        ca_res = cu.handle_tool_call("click_screen", {
            "x": 500, "y": 150, "shot_id": sid, "force": True,
            "capture_after": True, "delay_ms": 100, "include_grid": True,
        })
        ca_content = ca_res.get("content") or []
        ca_text = "\n".join(b.get("text", "") for b in ca_content if b.get("type") == "text")
        ca_img = next((b for b in ca_content if b.get("type") == "image"), {})

        # 5c) desktop_batch runs click -> wait -> type -> capture_after in ONE call
        events_log.clear()
        db_res = cu.handle_tool_call("desktop_batch", {
            "hwnd": 52234308, "shot_id": sid, "force": True, "step_delay_ms": 50,
            "steps": [
                {"action": "click", "x": 500, "y": 150},
                {"action": "wait", "ms": 20},
                {"action": "type", "text": "naga", "enter": True, "method": "keys"},
            ],
            "capture_after": True, "include_grid": True,
        })
        db_content = db_res.get("content") or []
        db_text = "\n".join(b.get("text", "") for b in db_content if b.get("type") == "text")
        db_img = next((b for b in db_content if b.get("type") == "image"), {})

        # 5d) desktop_batch still enforces _guard on dangerous hotkeys without confirm=True
        db_guard = cu.handle_tool_call("desktop_batch", {
            "hwnd": 52234308, "force": True,
            "steps": [
                {"action": "wait", "ms": 10},
                {"action": "hotkey", "combo": "win+r"},
                {"action": "wait", "ms": 10},
            ],
        })
        db_guard_txt = ((db_guard.get("content") or [{}])[0]).get("text", "")

        check(
            "v6.1.0 draw_grid_pil, PrintWindow DPI-pad fix, auto-grid on 0-UIA canvas, capture_after JPEG & desktop_batch with _guard",
            (
                dpi_pad_ok,
                gridded.size == (1280, 756) and gridded.getpixel((100, 100)) != (30, 35, 50),
                cu_helpers.resolve_grid_step(1280, 756, 0) == 100 and cu_helpers.resolve_grid_step(500, 360, 0) == 50,
                gridded_zoom.size == (500, 360),
                cap_auto[0].get("mimeType") == "image/jpeg" and "grid 100px (auto: 0 UIA elements)" in auto_note and bool(sid),
                not ca_res.get("isError") and ca_img.get("mimeType") == "image/jpeg" and "Clicked" in ca_text and "shot_id=" in ca_text and "grid 100px" in ca_text,
                not db_res.get("isError") and db_img.get("mimeType") == "image/jpeg" and "3/3 steps ok" in db_text and len(events_log) == 2 and events_log[1] == ("type", "naga", True),
                bool(db_guard.get("isError")) and "Step 2/3 (hotkey) failed" in db_guard_txt and "dangerous hotkey" in db_guard_txt,
            ),
            lambda flags: all(flags),
        )
    finally:
        cu._capture_window_pil = orig_cap_pil
        cu._interactive_som_boxes = orig_som_boxes
        cu._is_foreground = orig_is_fg
        cu.click_at = orig_click_at
        cu.type_text = orig_type_text
        cu.ensure_foreground = orig_ensure_fg
        cu._sleep = orig_sleep2
        cu._resolve_capture_hwnd = orig_resolve_cap
        cu.u32.IsWindow = orig_is_win
        cu._window_snapshot = orig_win_snap
        cu._describe_change = orig_desc_chg

    # 6. v6.2.0 upgrades & adversarial side-effect guards:
    #    live HWND shot_id bounds (+ region zoom offset), local WinRT OCR (ocr_region),
    #    method="unicode" + clear_backspaces + focus_delay_ms, actions=[] alias,
    #    scoped SESSION_ALLOWED_HWND (allow_while_calling), 3-tier grid, and cu_batch_runner ESC/focus lock.
    from PIL import ImageDraw, ImageFont
    import re
    import cu_batch_runner as cbr

    ocr_canvas = Image.new("RGB", (873, 531), (28, 32, 44))
    ocr_draw = ImageDraw.Draw(ocr_canvas)
    try:
        ocr_font = ImageFont.truetype("segoeui.ttf", 14)
    except Exception:
        ocr_font = ImageFont.load_default()
    for lbl, ry in (("Damage", 148), ("Effect HIT", 178), ("Speed", 250), ("Healing Amount", 282), ("Save Settings", 468)):
        ocr_draw.text((720, ry - 7), lbl, fill=(240, 236, 224), font=ocr_font)

    grid_3tier = cu_helpers.draw_grid_pil(Image.new("RGB", (400, 300), (30, 35, 50)), step=100)
    # 25px subdivision, 50px dashed cyan, and 100px solid cyan are all visually distinct from background
    tier_px_25 = grid_3tier.getpixel((25, 10))
    tier_px_50_dash = grid_3tier.getpixel((50, 2))
    tier_px_50_gap = grid_3tier.getpixel((50, 8))
    tier_px_100 = grid_3tier.getpixel((100, 50))

    orig_cap62 = cu._capture_window_pil
    orig_live_b = cu._live_window_bounds
    orig_click62 = cu.click_at
    orig_send62 = cu._send
    orig_sleep62 = cu._sleep
    orig_ens_fg62 = cu.ensure_foreground
    orig_isw62 = cu.u32.IsWindow
    orig_pres62 = cu._user_presence
    orig_pname62 = cu._process_name
    orig_wtxt62 = cu._window_text
    orig_fg62 = cu.u32.GetForegroundWindow
    orig_snap62 = cu._window_snapshot
    orig_desc62 = cu._describe_change
    orig_grant62 = dict(cu._SESSION_GRANT)
    sent_inputs = []
    clicked_pts = []
    live_box = [1553, 474, 873, 531]
    fg_holder = [2032986]
    try:
        cu._capture_window_pil = lambda hwnd: (ocr_canvas.copy(), (live_box[0], live_box[1]))
        cu._live_window_bounds = lambda hwnd: tuple(live_box) if int(hwnd) == 2032986 else None
        cu.click_at = lambda x, y, btn="left", dbl=False, clicks=1: (clicked_pts.append((x, y)), f"Clicked ({x}, {y})")[1]
        cu._send = lambda arr: sent_inputs.extend(arr)
        cu._sleep = lambda s: None
        cu.ensure_foreground = lambda hwnd: None
        cu.u32.IsWindow = lambda h: int(h) in (2032986, 329164, 888888)
        cu._window_snapshot = lambda: {}
        cu._describe_change = lambda b: ""
        cu._process_name = lambda h: "chrome.exe" if int(h) == 329164 else ("client.exe" if int(h) == 2032986 else "notepad.exe")
        cu._window_text = lambda h: "Cuộc gọi qua Messenger - Google Chrome" if int(h) == 329164 else ("陰陽師Onmyoji" if int(h) == 2032986 else "Notepad")
        cu.u32.GetForegroundWindow = lambda: fg_holder[0]

        # 6a) Capture while unfocused at (1553, 474), then window shifts +96px X / +5px Y to (1649, 479) on focus!
        cap_s4 = cu.capture_window(2032986, max_dim=1280, include_grid=True, ocr_region=[705, 135, 845, 310])
        s4_note = cap_s4[1]["text"]
        s4_id = re.search(r"shot_id=(s\d+)", s4_note).group(1)
        # Also test zoomed crop off s4 so rel_offset is verified when window moves!
        cap_zoom_s5 = cu.capture_window(2032986, max_dim=1280, shot_id=s4_id, region=[700, 130, 850, 320])
        s5_id = re.search(r"shot_id=(s\d+)", cap_zoom_s5[1]["text"]).group(1)

        live_box[:] = [1649, 479, 873, 531]  # Simulate post-focus position shift
        sx_full, sy_full = cu._to_screen(240, 265, s4_id)
        sx_crop, sy_crop = cu._to_screen(40, 120, s5_id)  # (700+40, 130+120) = (740, 250) inside moved window

        # 6b) Scoped SESSION_ALLOWED_HWND: blocks scoping onto [CALLING] window 329164 itself, allows 2032986 while 329164 is foreground, still blocks 888888!
        cu._user_presence = lambda: {"idle_ms": 5000, "fg": 329164, "fg_proc": "chrome.exe", "fg_title": "Cuộc gọi qua Messenger - Google Chrome", "fg_cat": "CALLING", "user_busy": False}
        err_scope_call_self = ""
        try:
            cu.start_overlay("bad", hwnd=329164, allow_while_calling=True)
        except PermissionError as exc:
            err_scope_call_self = str(exc)
        cu._SESSION_GRANT.update(hwnd_root=2032986, allow_while_calling=True)
        # Calling desktop_batch with `actions=[...]` alias (WITHOUT force=True!) on approved HWND 2032986 succeeds + OCRs region
        clicked_pts.clear()
        sent_inputs.clear()
        db_v62 = cu.handle_tool_call("desktop_batch", {
            "hwnd": 2032986,
            "shot_id": s4_id,
            "actions": [
                {"action": "click", "x": 240, "y": 265},
                {"action": "type", "text": "Wisp", "method": "unicode", "clear_backspaces": 3, "focus_delay_ms": 100},
            ],
            "ocr_region": [705, 135, 845, 310],
        })
        db_v62_txt = "\n".join(b.get("text", "") for b in (db_v62.get("content") or []) if b.get("type") == "text")
        unicode_flags = [inp.ki.dwFlags for inp in sent_inputs if inp.type == 1 and (inp.ki.dwFlags & cu.KEYEVENTF_UNICODE) and not (inp.ki.dwFlags & cu.KEYEVENTF_KEYUP)]
        back_downs = [inp.ki.wVk for inp in sent_inputs if inp.type == 1 and inp.ki.wVk == 0x08 and not (inp.ki.dwFlags & cu.KEYEVENTF_KEYUP)]

        # Unapproved HWND 888888 STILL hits [CALLING:PAUSE]!
        err_other_hwnd = ""
        try:
            cu._guard("click_screen", {"hwnd": 888888, "x": 10, "y": 10})
        except PermissionError as exc:
            err_other_hwnd = str(exc)

        # 6c) cu_batch_runner: scroll_until_ocr + click_ocr, stops immediately if foreground switches away or ESC flag set
        fg_holder[0] = 2032986
        bs = cbr.BatchSession(hwnd=2032986, ref_size=(873, 531), allow_while_calling=True, start_overlay=False)
        bs.attach()
        hit_spd = bs.scroll_until_ocr("Speed", region=[705, 135, 845, 310], max_scrolls=2, click_match=True, wait_ms=0)
        fg_holder[0] = 329164  # User clicked over to Chrome mid-batch!
        err_fg_drift = ""
        try:
            bs.click(100, 100, wait_ms=0)
        except RuntimeError as exc:
            err_fg_drift = str(exc)
        fg_holder[0] = 2032986
        Path(cu.ABORT_FLAG_FILE).write_text("esc", encoding="utf-8")
        err_esc_fast = ""
        try:
            bs.click(100, 100, wait_ms=0)
        except cu.AbortedError as exc:
            err_esc_fast = str(exc)
        finally:
            cu._clear_abort()

        check(
            "v6.2.0 live HWND shot_id (+zoom), WinRT ocr_region, method='unicode'+clear_backspaces, actions alias, scoped allow_while_calling, 3-tier grid & cu_batch_runner guards",
            (
                tier_px_25 != (30, 35, 50) and tier_px_50_dash != tier_px_50_gap and tier_px_100 != tier_px_25,
                (sx_full, sy_full) == (1649 + 240, 479 + 265),
                (sx_crop, sy_crop) == (1649 + 740, 479 + 250),
                "ocr_boxes" in s4_note and "Speed" in s4_note and "Healing Amount" in s4_note,
                "[CALLING:BLOCKED]" in err_scope_call_self,
                not db_v62.get("isError") and clicked_pts[0] == (1649 + 240, 479 + 265) and "ocr_boxes" in db_v62_txt,
                len(unicode_flags) == 4 and len(back_downs) == 3,
                "[CALLING:PAUSE]" in err_other_hwnd,
                hit_spd is not None and 235 <= hit_spd["cy"] <= 265,
                "Foreground changed" in err_fg_drift,
                "Aborted by user" in err_esc_fast,
            ),
            lambda flags: all(flags),
        )
    finally:
        cu._capture_window_pil = orig_cap62
        cu._live_window_bounds = orig_live_b
        cu.click_at = orig_click62
        cu._send = orig_send62
        cu._sleep = orig_sleep62
        cu.ensure_foreground = orig_ens_fg62
        cu.u32.IsWindow = orig_isw62
        cu._user_presence = orig_pres62
        cu._process_name = orig_pname62
        cu._window_text = orig_wtxt62
        cu.u32.GetForegroundWindow = orig_fg62
        cu._window_snapshot = orig_snap62
        cu._describe_change = orig_desc62
        cu._SESSION_GRANT.update(orig_grant62)


def run_live_win32_tests(tmp: Path):
    res_launch = cu.launch_app("calc", wait=10)
    import re
    m = re.search(r"HWND (\d+)", res_launch)
    if not m:
        check("Live Win32 launch Calculator -> observe/SoM/region/multi-HWND", res_launch, lambda _: False)
        return
    hwnd_calc = int(m.group(1))
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        for _ in range(10):
            obs1 = cu.observe(hwnd_calc, interactive_only=True, max_lines=30)
            if len(obs1[0]["text"].splitlines()) > 8:
                break
            time.sleep(0.3)
        obs_page = cu.observe(hwnd_calc, offset=1, max_lines=5)
        shot1 = cu.capture_window(hwnd_calc, max_dim=800, include_som=True)
        shot_txt = next((p["text"] for p in shot1 if p.get("type") == "text"), "")
        sm = re.search(r"shot_id=(\w+)", shot_txt)
        sid = sm.group(1) if sm else None
        shot_zoom = cu.capture_window(hwnd_calc, max_dim=800, shot_id=sid, region=[20, 20, 240, 140]) if sid else []
        shot_preset = cu.capture_window(hwnd_calc, max_dim=800, preset="default")
        live_ref = next(iter(cu._REFS["windows"][hwnd_calc]["items"]))
        shot_ref = cu.capture_window(hwnd_calc, max_dim=800, ref=live_ref)

        wins = cu.enum_open_windows(False)
        other_h = next((w["hwnd"] for w in wins if w["hwnd"] != hwnd_calc), 0)
        if other_h:
            cu.observe(other_h, max_lines=10)
        both_kept = hwnd_calc in cu._REFS["windows"] and (not other_h or other_h in cu._REFS["windows"])

        check(
            "Live Win32 Calculator: observe(interactive_only, offset), capture_window SoM + region/preset/ref, 4-HWND LRU _REFS",
            (
                isinstance(obs1, list) and len(obs1) >= 1,
                isinstance(obs_page, list) and "offset=" in str(obs_page[-1]),
                len(shot1) >= 2 and sid is not None,
                len(shot_zoom) >= 2 and "px" in str(shot_zoom[-1]),
                len(shot_preset) >= 2 and "shot_id=" in str(shot_preset[-1]),
                len(shot_ref) >= 2 and "shot_id=" in str(shot_ref[-1]),
                both_kept,
            ),
            lambda flags: all(flags),
        )
    finally:
        u32.PostMessageW(hwnd_calc, 0x0010, 0, 0)  # WM_CLOSE
        time.sleep(0.3)
        if u32.IsWindow(hwnd_calc):
            pid = wintypes.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd_calc, ctypes.byref(pid))
            if pid.value:
                subprocess.run(["taskkill", "/PID", str(pid.value), "/F"], capture_output=True)


def _launch_test_chromium(p):
    try:
        return p.chromium.launch(headless=True)
    except Exception:
        import re
        ms_pw = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
        if ms_pw.is_dir():
            def _rev_key(path: Path) -> int:
                m = re.search(r"-(\d+)$", path.parent.parent.name)
                return int(m.group(1)) if m else 0

            cands = (
                list(ms_pw.glob("chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"))
                + list(ms_pw.glob("chromium-*/chrome-win64/chrome.exe"))
            )
            cands.sort(key=_rev_key, reverse=True)
            for exe in cands:
                if exe.is_file():
                    try:
                        return p.chromium.launch(headless=True, executable_path=str(exe))
                    except Exception:
                        continue
        for ch in ("msedge", "chrome"):
            try:
                return p.chromium.launch(headless=True, channel=ch)
            except Exception:
                continue
        raise


def run_live_playwright_dom_tests(tmp: Path):
    require_pw = "--require-playwright" in sys.argv
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        if require_pw:
            raise
        print(f"SKIP live Playwright DOM tests ({str(exc).splitlines()[0]})")
        return

    site_dir = tmp / "site"
    site_dir.mkdir()
    (site_dir / "frame.html").write_text(
        """<!doctype html><html><body style="margin:8px">
        <button id="frame-btn" onclick="window.__frameClicked = true">Inner Frame Action</button>
        <input id="frame-inp" placeholder="Frame Input" />
        </body></html>""",
        encoding="utf-8",
    )
    (site_dir / "index.html").write_text(
        """<!doctype html><html><body style="margin:16px;font-family:sans-serif">
        <button id="main-btn">Primary Button</button>
        <input id="react-inp" placeholder="React Controlled" />
        <input id="pw-inp" type="password" placeholder="Secret" />
        <select id="role-sel">
          <option value="viewer">Viewer</option>
          <option value="admin">Admin</option>
        </select>
        <div id="shadow-host" style="margin:8px 0"></div>
        <iframe id="sub-frame" src="/frame.html" style="width:280px;height:80px;border:1px solid #999;display:block"></iframe>
        <label for="cb-agree" style="position:relative;display:inline-flex;align-items:center;width:140px;height:28px;margin-top:6px">
          <input id="cb-agree" type="checkbox" style="width:24px;height:24px;margin:0" />
          <span id="cb-lbl" style="position:absolute;inset:0;display:flex;align-items:center;padding-left:28px">Agree Terms</span>
        </label>
        <button id="covered-btn" style="margin-top:10px;padding:8px 16px">Covered Button</button>
        <div id="blocker-modal" style="position:fixed;inset:0;background:rgba(0,0,0,0.45);z-index:999">Modal Overlay</div>
        <script>
          const host = document.getElementById('shadow-host');
          const root = host.attachShadow({ mode: 'open' });
          root.innerHTML = '<button id="shadow-btn">Shadow Click</button>';
          window.__reactChanges = 0;
          const ri = document.getElementById('react-inp');
          ri.addEventListener('input', () => { window.__reactChanges++; });
        </script>
        </body></html>""",
        encoding="utf-8",
    )

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site_dir))

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(site_dir), **kwargs)

        def log_message(self, fmt, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    port = httpd.server_address[1]
    t_http = threading.Thread(target=httpd.serve_forever, daemon=True)
    t_http.start()

    try:
        with sync_playwright() as p:
            try:
                browser = _launch_test_chromium(p)
            except Exception as exc:
                if require_pw:
                    raise
                print(f"SKIP live Playwright DOM tests ({str(exc).splitlines()[0]})")
                return
            page = browser.new_page(viewport={"width": 1000, "height": 700})
            page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load")

            snap = page.evaluate(f"{cu_helpers.DOM_SNAPSHOT_JS}({{ startRef: 1, maxElements: 100 }})")
            items = snap.get("items") or []
            labels = {it.get("name"): it for it in items}
            frame_it = labels.get("Inner Frame Action")
            shadow_it = labels.get("Shadow Click")
            cov_it = labels.get("Covered Button")

            res_frame = page.evaluate(f"{cu_helpers.AB_RESOLVE_REF_JS}({json.dumps({'ref': frame_it['ref']})})") if frame_it else {}
            res_shadow = page.evaluate(f"{cu_helpers.AB_RESOLVE_REF_JS}({json.dumps({'ref': shadow_it['ref']})})") if shadow_it else {}
            res_cov_blocked = page.evaluate(f"{cu_helpers.AB_RESOLVE_REF_JS}({json.dumps({'ref': cov_it['ref']})})") if cov_it else {}

            page.evaluate("document.getElementById('blocker-modal').style.display = 'none'")
            res_cov_clear = page.evaluate(f"{cu_helpers.AB_RESOLVE_REF_JS}({json.dumps({'ref': cov_it['ref']})})") if cov_it else {}

            # M2: <label>-covered checkbox must NOT report occludedBy
            res_lbl_cb = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'selector': '#cb-agree', 'index': 0})})")
            # M2: AB_FIND_TEXT_WALK_JS & AB_WAIT_WALK_JS pierce same-origin iframe + open #shadow-root
            walk_read_all = page.evaluate(f"{cu_helpers.AB_FIND_TEXT_WALK_JS}({{}})")
            walk_wait_frame = page.evaluate(f"{cu_helpers.AB_WAIT_WALK_JS}({json.dumps({'selector': '#frame-btn'})})")
            walk_wait_shadow = page.evaluate(f"{cu_helpers.AB_WAIT_WALK_JS}({json.dumps({'text': 'Shadow Click'})})")
            walk_wait_missing = page.evaluate(f"{cu_helpers.AB_WAIT_WALK_JS}({json.dumps({'selector': '#does-not-exist'})})")

            # SoM overlay mount + clear
            page.evaluate(f"{cu_helpers.SOM_OVERLAY_JS}({json.dumps(items)})")
            som_count = page.evaluate("document.querySelectorAll('#__agy_som_layer > div').length")
            page.evaluate(cu_helpers.SOM_CLEAR_JS)
            som_after = page.evaluate("document.querySelectorAll('#__agy_som_layer > div').length")

            # React input & select option JS
            ok_react = page.evaluate(f"{cu_helpers.REACT_SET_VALUE_JS}({json.dumps({'selector': '#react-inp', 'value': 'Xin chào 2026'})})")
            react_state = page.evaluate("[document.getElementById('react-inp').value, window.__reactChanges]")
            ok_sel = page.evaluate(f"{cu_helpers.SELECT_OPTION_JS}({json.dumps({'selector': '#role-sel', 'value': 'Admin'})})")
            sel_val = page.evaluate("document.getElementById('role-sel').value")

            # Find across shadow/iframe via AB_FIND_JS_V2
            found_frame = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'selector': '#frame-btn', 'index': 0})})")
            found_shadow = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'text': 'Shadow Click', 'index': 0})})")

            # v6.5.0: Material Web Component <md-icon-button> with sibling <button> + slotted <md-icon> must NOT report occludedBy
            page.evaluate("""() => {
              const host = document.createElement('md-icon-button');
              host.id = 'colab-del-host';
              host.style.cssText = 'position:relative;display:inline-block;width:36px;height:36px;';
              const sr = host.attachShadow({ mode: 'open' });
              sr.innerHTML = '<button aria-label="Xóa ô Ctrl+M D" style="position:absolute;inset:0;width:36px;height:36px;"></button>' +
                             '<span class="icon" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;"><slot></slot></span>';
              const ico = document.createElement('md-icon');
              ico.textContent = 'delete';
              ico.style.cssText = 'display:inline-block;width:24px;height:24px;';
              host.appendChild(ico);
              document.body.appendChild(host);
            }""")
            res_md_btn = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'text': 'Xóa ô Ctrl+M D', 'index': 0})})")

            browser.close()
            check(
                "Live Playwright DOM: iframe + shadow DOM snapshot/ref/find, modal occlusion, SoM, React input & select",
                (
                    frame_it is not None and res_frame.get("x", 0) > 0 and res_frame.get("y", 0) > 0,
                    shadow_it is not None and res_shadow.get("x", 0) > 0,
                    bool(res_cov_blocked.get("occludedBy")) and "blocker-modal" in res_cov_blocked.get("occludedBy", ""),
                    not res_cov_clear.get("occludedBy"),
                    som_count > 0 and som_after == 0,
                    isinstance(ok_react, dict) and ok_react.get("ok") is True and react_state == ["Xin chào 2026", 1],
                    isinstance(ok_sel, dict) and ok_sel.get("ok") is True and sel_val == "admin",
                    found_frame.get("x", 0) > 0 and found_shadow.get("x", 0) > 0,
                ),
                lambda flags: all(flags),
            )
            check(
                "M2 Live Playwright DOM: <label> & Material <md-icon-button> Shadow DOM non-occlusion + AB_FIND_TEXT_WALK_JS & AB_WAIT_WALK_JS",
                (
                    isinstance(res_lbl_cb, dict) and not res_lbl_cb.get("occludedBy"),
                    isinstance(res_md_btn, dict) and res_md_btn.get("tag") == "button" and not res_md_btn.get("occludedBy"),
                    isinstance(walk_read_all, str) and "Inner Frame Action" in walk_read_all and "Shadow Click" in walk_read_all,
                    walk_wait_frame is True,
                    walk_wait_shadow is True,
                    walk_wait_missing is False,
                ),
                lambda flags: all(flags),
            )
    finally:
        httpd.shutdown()
        httpd.server_close()


def run_m2_desktop_core_tests(tmp: Path):
    from PIL import ImageDraw, ImageFont
    import cu_batch_runner as cbr
    import agy_screen_overlay as ov_mod

    # M2.1: filter_ocr_items, format_ocr_lines, ocr_image_pil(query=...), and timeout_s watchdog recovery
    items = [
        {"text": "Hiệu Ứng", "cx": 120, "cy": 40, "box": [90, 30, 150, 50]},
        {"text": "Speed", "cx": 300, "cy": 90, "box": [270, 80, 330, 100]},
        {"text": "Damage", "cx": 420, "cy": 90, "box": [390, 80, 450, 100]},
    ]
    sub_hits = cu_helpers.filter_ocr_items(items, "hieu", exact=False)
    exact_miss = cu_helpers.filter_ocr_items(items, "hieu", exact=True)
    exact_hit = cu_helpers.filter_ocr_items(items, "Hiệu Ứng", exact=True)
    fmt_hit = cu_helpers.format_ocr_lines(items, query="Speed")
    fmt_miss = cu_helpers.format_ocr_lines(items, query="MissingWord")

    ocr_img = Image.new("RGB", (500, 200), (24, 28, 38))
    od = ImageDraw.Draw(ocr_img)
    try:
        fnt = ImageFont.truetype("segoeui.ttf", 16)
    except Exception:
        fnt = ImageFont.load_default()
    od.text((40, 40), "Speed", fill=(240, 240, 240), font=fnt)
    od.text((250, 40), "Damage", fill=(240, 240, 240), font=fnt)
    live_ocr_hits = cu_helpers.ocr_image_pil(ocr_img, query="Speed")

    class _SlowStdout:
        def readline(self):
            time.sleep(0.35)
            return ""
        def close(self):
            pass

    class _NullStdin:
        def write(self, _):
            pass
        def flush(self):
            pass
        def close(self):
            pass

    class _FakeStallProc:
        def __init__(self):
            self.stdin = _NullStdin()
            self.stdout = _SlowStdout()
            self.killed = False
        def poll(self):
            return None
        def terminate(self):
            self.killed = True
        def wait(self, timeout=1.0):
            return 0
        def kill(self):
            self.killed = True

    cu_helpers._stop_ocr_worker()
    fake_proc = _FakeStallProc()
    cu_helpers._OCR_STATE["proc"] = fake_proc
    timed_out = False
    try:
        cu_helpers.ocr_image_pil(ocr_img, timeout_s=0.05)
    except TimeoutError:
        timed_out = True
    finally:
        if cu_helpers._OCR_STATE.get("proc") is fake_proc:
            cu_helpers._OCR_STATE["proc"] = None

    check(
        "M2.1 OCR helpers: filter_ocr_items, format_ocr_lines, ocr_image_pil(query=...), and timeout_s watchdog recovery",
        (
            len(sub_hits) == 1 and sub_hits[0]["text"] == "Hiệu Ứng",
            exact_miss == [] and len(exact_hit) == 1,
            "'Speed' @(300,90)" in fmt_hit and "Damage" not in fmt_hit and "(no match)" in fmt_miss,
            len(live_ocr_hits) >= 1 and all("speed" in h["norm"] for h in live_ocr_hits),
            timed_out and fake_proc.killed and cu_helpers._OCR_STATE.get("proc") is None,
        ),
        lambda flags: all(flags),
    )

    # M2.2: set_window_rect_or_state & agy_screen_overlay._monitor_rect_and_dpi offscreen/minimized fallback
    sw_calls = []
    pos_calls = []
    fake_state = {"iconic": True, "zoomed": False, "rect": [-32000, -32000, -31840, -31972]}

    class _FakeU32Rect:
        def IsWindow(self, h):
            return 1 if h == 4242 else 0
        def GetAncestor(self, h, flag):
            return h
        def IsIconic(self, h):
            return 1 if fake_state["iconic"] else 0
        def IsZoomed(self, h):
            return 1 if fake_state["zoomed"] else 0
        def ShowWindow(self, h, cmd):
            sw_calls.append((h, cmd))
            if cmd == 9:
                fake_state["iconic"] = False
                fake_state["zoomed"] = False
            elif cmd == 3:
                fake_state["iconic"] = False
                fake_state["zoomed"] = True
            elif cmd == 6:
                fake_state["iconic"] = True
                fake_state["zoomed"] = False
            return 1
        def SetWindowPos(self, h, ins, x, y, w, ht, flags):
            pos_calls.append((h, x, y, w, ht))
            fake_state["rect"] = [x, y, x + w, y + ht]
            return 1
        def GetWindowRect(self, h, ptr):
            rc = ctypes.cast(ptr, ctypes.POINTER(wintypes.RECT)).contents
            rc.left, rc.top, rc.right, rc.bottom = fake_state["rect"]
            return 1

    orig_dwm_bounds = cu_helpers.dwm_window_bounds
    try:
        cu_helpers.dwm_window_bounds = lambda u, h: tuple(fake_state["rect"])
        g_norm = cu_helpers.set_window_rect_or_state(_FakeU32Rect(), 4242, state="normal", rect=[10, 20, 800, 600])
        g_max = cu_helpers.set_window_rect_or_state(_FakeU32Rect(), 4242, state="maximized")
        g_min = cu_helpers.set_window_rect_or_state(_FakeU32Rect(), 4242, state="minimized")
    finally:
        cu_helpers.dwm_window_bounds = orig_dwm_bounds

    # Overlay _monitor_rect_and_dpi fallback when target_hwnd is minimized (-32000,-32000)
    orig_ov_isw = ov_mod.u32.IsWindow
    orig_ov_iconic = ov_mod.u32.IsIconic
    orig_ov_getrect = ov_mod.u32.GetWindowRect
    orig_ov_mfw = ov_mod.u32.MonitorFromWindow
    orig_ov_fg = ov_mod.u32.GetForegroundWindow
    try:
        ov_mod.u32.IsWindow = lambda h: 1 if h in (1111, 2222) else 0
        ov_mod.u32.IsIconic = lambda h: 1 if h == 1111 else 0
        ov_mod.u32.GetForegroundWindow = lambda: 2222
        def _ov_rect(h, ptr):
            rc = ctypes.cast(ptr, ctypes.POINTER(wintypes.RECT)).contents
            if h == 1111:
                rc.left, rc.top, rc.right, rc.bottom = -32000, -32000, -31840, -31972
            else:
                rc.left, rc.top, rc.right, rc.bottom = 0, 0, 1920, 1080
            return 1
        ov_mod.u32.GetWindowRect = _ov_rect
        mx, my, mw, mh, mdpi = ov_mod._monitor_rect_and_dpi(1111)
    finally:
        ov_mod.u32.IsWindow = orig_ov_isw
        ov_mod.u32.IsIconic = orig_ov_iconic
        ov_mod.u32.GetWindowRect = orig_ov_getrect
        ov_mod.u32.MonitorFromWindow = orig_ov_mfw
        ov_mod.u32.GetForegroundWindow = orig_ov_fg

    check(
        "M2.2 set_window_rect_or_state & agy_screen_overlay minimized/offscreen fallback",
        (
            g_norm["state"] == "normal" and g_norm["rect"] == [10, 20, 800, 600] and (4242, 10, 20, 800, 600) in pos_calls,
            g_max["state"] == "maximized" and (4242, 3) in sw_calls,
            g_min["state"] == "minimized" and (4242, 6) in sw_calls,
            mw > 0 and mh > 0 and mdpi >= 96,
        ),
        lambda flags: all(flags),
    )

    # M2.3: cu_batch_runner.BatchSession new v6.3.0 methods
    orig_bs = {
        "isw": cu.u32.IsWindow, "root": cu._root, "pname": cu._process_name,
        "wtxt": cu._window_text, "fg": cu.u32.GetForegroundWindow, "guard": cu._guard,
        "ens": cu.ensure_foreground, "live": cu._live_window_bounds, "cap": cu._capture_window_pil,
        "drag": cu.drag, "mm": cu.mouse_move, "ke": cu.key_event,
        "ce": cu.click_element, "sv": cu.set_value, "sleep": cu._sleep, "rel": cu._release_held_keys,
    }
    bs_calls = []
    frame_cnt = [0]
    try:
        cu.u32.IsWindow = lambda h: int(h) == 5555
        cu._root = lambda h: int(h)
        cu._process_name = lambda h: "game.exe"
        cu._window_text = lambda h: "Game"
        cu.u32.GetForegroundWindow = lambda: 5555
        cu._guard = lambda n, a: None
        cu.ensure_foreground = lambda h: None
        cu._live_window_bounds = lambda h: (100, 200, 800, 600)
        cu._sleep = lambda s: None
        cu._release_held_keys = lambda: None
        def _bs_cap(h):
            frame_cnt[0] += 1
            return (Image.new("RGB", (800, 600), (15, 25, 35)), (100, 200))
        cu._capture_window_pil = _bs_cap
        cu.drag = lambda x1, y1, x2, y2, button="left", duration=0.4: (bs_calls.append(("drag", x1, y1, x2, y2, button, round(duration, 2))), "dragged")[1]
        cu.mouse_move = lambda x, y: (bs_calls.append(("mouse_move", x, y)), "moved")[1]
        cu.key_event = lambda k, act, duration=0.0: (bs_calls.append(("key_event", k, act)), "key")[1]
        cu.click_element = lambda **kw: (bs_calls.append(("click_element", kw.get("name"), kw.get("invoke_only"))), "clicked_el")[1]
        cu.set_value = lambda val, **kw: (bs_calls.append(("set_value", val, kw.get("name"))), "set_val")[1]

        with cbr.BatchSession(hwnd=5555, ref_size=(800, 600), start_overlay=False) as bs:
            bs.drag(10, 20, 110, 220, duration_ms=120, wait_ms=0)
            bs.mouse_move(50, 60, wait_ms=0)
            bs.key_event("a", action="press", duration=0, wait_ms=0)
            bs.key_event("shift", action="down", wait_ms=0)
            bs.click_element(name="Confirm", invoke_only=True, wait_ms=0)
            bs.set_value("Abc", name="InputBox", wait_ms=0)
            orig_find_ocr = bs.find_ocr
            ocr_polls = [0]
            def _fake_find_ocr(q, region=None, exact=False):
                ocr_polls[0] += 1
                return {"text": q, "cx": 10, "cy": 10} if ocr_polls[0] == 1 else None
            bs.find_ocr = _fake_find_ocr
            gone_ok = bs.wait_ocr_gone("Loading", timeout=1.0)
            bs.find_ocr = orig_find_ocr
            stable_ok = bs.wait_stable(region=[0, 0, 100, 100], timeout=1.0, interval_ms=10)

        check(
            "M2.3 BatchSession new methods: drag, mouse_move, key_event, click_element, set_value, wait_ocr_gone, wait_stable",
            (
                ("drag", 110, 220, 210, 420, "left", 0.12) in bs_calls,
                ("mouse_move", 150, 260) in bs_calls,
                ("key_event", "a", "down") in bs_calls and ("key_event", "a", "up") in bs_calls and ("key_event", "shift", "down") in bs_calls,
                ("click_element", "Confirm", True) in bs_calls,
                ("set_value", "Abc", "InputBox") in bs_calls,
                gone_ok is True and ocr_polls[0] == 2,
                stable_ok is True and frame_cnt[0] >= 2,
            ),
            lambda flags: all(flags),
        )
    finally:
        cu.u32.IsWindow = orig_bs["isw"]
        cu._root = orig_bs["root"]
        cu._process_name = orig_bs["pname"]
        cu._window_text = orig_bs["wtxt"]
        cu.u32.GetForegroundWindow = orig_bs["fg"]
        cu._guard = orig_bs["guard"]
        cu.ensure_foreground = orig_bs["ens"]
        cu._live_window_bounds = orig_bs["live"]
        cu._capture_window_pil = orig_bs["cap"]
        cu.drag = orig_bs["drag"]
        cu.mouse_move = orig_bs["mm"]
        cu.key_event = orig_bs["ke"]
        cu.click_element = orig_bs["ce"]
        cu.set_value = orig_bs["sv"]
        cu._sleep = orig_bs["sleep"]
        cu._release_held_keys = orig_bs["rel"]


def run_m3_bridge_and_mcp_tests(tmp: Path):
    from PIL import ImageDraw, ImageFont
    import re

    # M3.1: background.js (via Node vm mock) & agy_chrome_host._parent_browser_name
    bg_js_path = BRIDGE_DIR / "extension" / "background.js"
    node_harness = tmp / "test_bg_vm.js"
    node_harness.write_text(
        f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({json.dumps(str(bg_js_path))}, 'utf8');

const sessStore = {{ attachedTabs: [101] }};
const targetsList = [
  {{ tabId: 101, attached: true, extensionId: 'my-ext-id' }},
  {{ tabId: 102, attached: true, extensionId: 'devtools-other' }},
  {{ tabId: 103, attached: true }}
];
let attachErrFor = new Set([102]);
const portMessages = [];
const fakePort = {{
  onMessage: {{ addListener: () => {{}} }},
  onDisconnect: {{ addListener: () => {{}} }},
  postMessage: (m) => portMessages.push(m),
}};
const sandbox = {{
  console,
  Set, Map, Array, Object, Promise, Error, Number, Boolean, String, Math, JSON, Date, RegExp,
  setTimeout, clearTimeout,
  chrome: {{
    runtime: {{
      id: 'my-ext-id',
      getManifest: () => ({{ version: '2.0.0' }}),
      connectNative: () => fakePort,
      onStartup: {{ addListener: () => {{}} }},
      onInstalled: {{ addListener: () => {{}} }},
    }},
    alarms: {{ create: () => {{}}, onAlarm: {{ addListener: () => {{}} }} }},
    storage: {{
      session: {{
        get: async (keys) => {{
          const out = {{}};
          for (const k of keys) if (k in sessStore) out[k] = sessStore[k];
          return out;
        }},
        set: (obj) => Object.assign(sessStore, obj),
        remove: (k) => delete sessStore[k],
      }},
    }},
    debugger: {{
      getTargets: async () => targetsList,
      attach: async ({{ tabId }}) => {{
        if (attachErrFor.has(tabId)) throw new Error('Another debugger is already attached');
      }},
      detach: async () => {{}},
      sendCommand: async (target, method, params) => {{
        if (method === 'Runtime.evaluate' && params?.expression === 'HANG') return new Promise(() => {{}});
        return {{ ok: true, method }};
      }},
      onDetach: {{ addListener: () => {{}} }},
      onEvent: {{ addListener: (fn) => {{ sandbox.__onDbgEvent = fn; }} }},
    }},
    tabs: {{
      onRemoved: {{ addListener: () => {{}} }},
      query: async () => [],
    }},
    windows: {{ onRemoved: {{ addListener: () => {{}} }} }},
    downloads: {{ onCreated: {{ addListener: () => {{}} }}, onChanged: {{ addListener: () => {{}} }} }},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

(async () => {{
  await sandbox.syncAttachedFromTargets(true);
  const ping1 = await sandbox.handle({{ op: 'ping' }});

  let devToolsMsg = '';
  try {{
    await sandbox.attach(102);
  }} catch (e) {{
    devToolsMsg = e.message;
  }}

  // Populate console & network events on tab 101 and test errorsOnly
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Runtime.consoleAPICalled', {{ type: 'log', args: [{{ value: 'info msg' }}] }});
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Runtime.consoleAPICalled', {{ type: 'error', args: [{{ value: 'boom err' }}] }});
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Runtime.exceptionThrown', {{ exceptionDetails: {{ text: 'Uncaught' }} }});
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Network.requestWillBeSent', {{ requestId: 'r1', request: {{ method: 'GET', url: 'https://a.test/ok' }}, type: 'XHR' }});
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Network.responseReceived', {{ requestId: 'r1', response: {{ status: 200, url: 'https://a.test/ok' }}, type: 'XHR' }});
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Network.requestWillBeSent', {{ requestId: 'r2', request: {{ method: 'GET', url: 'https://a.test/fail' }}, type: 'XHR' }});
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Network.responseReceived', {{ requestId: 'r2', response: {{ status: 500, url: 'https://a.test/fail' }}, type: 'XHR' }});
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Network.requestWillBeSent', {{ requestId: 'r3', request: {{ method: 'POST', url: 'https://a.test/neterr' }}, type: 'Fetch' }});
  sandbox.__onDbgEvent({{ tabId: 101 }}, 'Network.loadingFailed', {{ requestId: 'r3', errorText: 'net::ERR_FAILED', type: 'Fetch' }});

  const logsErr = await sandbox.handle({{ op: 'logs', tabId: 101, errorsOnly: true }});

  // Verify timeoutMs clamping (min 1000ms on HANG)
  let cdpErr = '';
  try {{
    await sandbox.handle({{ op: 'cdp', tabId: 101, method: 'Runtime.evaluate', params: {{ expression: 'HANG' }}, timeoutMs: 10 }});
  }} catch (e) {{
    cdpErr = e.message;
  }}

  console.log(JSON.stringify({{
    attachedTabs: ping1.attachedTabs,
    devToolsMsg,
    logsConsole: logsErr.console,
    logsNetwork: logsErr.network,
    cdpErr,
  }}));
  process.exit(0);
}})();
""",
        encoding="utf-8",
    )
    bg_proc = subprocess.run(["node", str(node_harness)], capture_output=True, text=True, timeout=15)
    bg_res = json.loads(bg_proc.stdout.strip()) if bg_proc.returncode == 0 and bg_proc.stdout.strip() else {}

    # Check agy_chrome_host._parent_browser_name via subprocess (avoids msvcrt stdin side effects in-process)
    host_py = BRIDGE_DIR / "host" / "agy_chrome_host.py"
    host_chk = subprocess.run(
        [sys.executable, "-c", (
            f"import importlib.util, os; "
            f"s = importlib.util.spec_from_file_location('h', {str(host_py)!r}); "
            f"m = importlib.util.module_from_spec(s); s.loader.exec_module(m); "
            f"print(m._parent_browser_name(0) == '' and m._parent_browser_name(os.getpid()).endswith('.exe'))"
        )],
        capture_output=True, text=True, timeout=10,
    )
    check(
        "M3.1 Bridge & Host: MV3 syncAttachedFromTargets, F12 DevTools non-hijack, timeoutMs clamp, errorsOnly logs & _parent_browser_name",
        (
            bg_proc.returncode == 0,
            bg_res.get("attachedTabs") == [101],
            "F12 DevTools" in bg_res.get("devToolsMsg", ""),
            len(bg_res.get("logsConsole") or []) == 2 and all("info msg" not in x for x in bg_res.get("logsConsole", [])),
            len(bg_res.get("logsNetwork") or []) == 2 and all("200 GET" not in x for x in bg_res.get("logsNetwork", [])),
            "timed out after 1000ms" in bg_res.get("cdpErr", ""),
            host_chk.returncode == 0 and host_chk.stdout.strip() == "True",
        ),
        lambda flags: all(flags),
    )

    # M3.2: MCP Desktop upgrades (focus_window _root/state/rect, mouse_move round(), set_value password,
    #       click_element invoke_only + _guard, observe multi-control_type + dpi, capture_window ocr_query,
    #       desktop_batch click_ocr/wait_ocr/set_value/ref_size, _log_action 512KB rotation)
    orig_m3d = {
        "ensure_att": cu.ensure_desktop_attached, "root": cu._root, "iconic": cu.u32.IsIconic,
        "show": cu.u32.ShowWindow, "sfg": cu.u32.SetForegroundWindow, "bwt": cu.u32.BringWindowToTop,
        "fg": cu.u32.GetForegroundWindow, "send": cu._send, "sleep": cu._sleep, "note": cu._note_target,
        "isw": cu.u32.IsWindow, "vscr": cu._virtual_screen, "set_rect": cu_helpers.set_window_rect_or_state,
        "ref_get": cu._ref_get, "cls": cu._class_name, "click_at": cu.click_at, "send_u": cu.send_unicode_text,
        "ens_fg": cu.ensure_foreground, "pres": cu._user_presence, "pname": cu._process_name, "wtxt": cu._window_text,
        "elev": cu_helpers.is_window_elevated, "walk": cu._walk_ui, "ui_root": cu._ui_root,
        "cap_pil": cu._capture_window_pil, "live_b": cu._live_window_bounds, "dpi": cu._window_dpi,
        "find_el": cu._find_element,
    }
    try:
        cu.ensure_desktop_attached = lambda: None
        cu._sleep = lambda s: None
        cu._note_target = lambda h: None
        cu.u32.IsWindow = lambda h: int(h) in (9001, 9002, 7001, 8001)
        cu._root = lambda h: 9001 if int(h) in (9001, 9002) else int(h)

        # focus_window_by_hwnd _root normalization + focus_window_action(state, rect)
        f_calls = []
        cu.u32.IsIconic = lambda h: (f_calls.append(("IsIconic", h)), 0)[1]
        cu.u32.ShowWindow = lambda h, c: (f_calls.append(("ShowWindow", h, c)), 1)[1]
        cu.u32.SetForegroundWindow = lambda h: (f_calls.append(("SetFG", h)), 1)[1]
        cu.u32.BringWindowToTop = lambda h: (f_calls.append(("BringTop", h)), 1)[1]
        cu.u32.GetForegroundWindow = lambda: 9001
        cu._send = lambda arr: None
        f_child = cu.focus_window_by_hwnd(9002)
        rect_calls = []
        cu_helpers.set_window_rect_or_state = lambda u, h, state=None, rect=None: (rect_calls.append((h, state, rect)), {"hwnd": h, "state": state or "normal", "rect": rect or [0, 0, 800, 600]})[1]
        f_geom = cu.focus_window_action(hwnd=9002, state="maximized", rect=[10, 20, 800, 600])

        # mouse_move round() vs int() truncation
        mm_sent = []
        cu._virtual_screen = lambda: (0, 0, 1000, 1000)
        cu._send = lambda arr: mm_sent.extend(arr)
        cu.mouse_move(1, 1)  # round(65535/999) == 66 (int would be 65)

        # set_value password field does not retype when ValuePattern returns masked ""
        class _FakePwVP:
            IsReadOnly = False
            Value = ""
            def SetValue(self, v):
                self.set_val = v
        class _FakePwCtrl:
            Name = "Password"
            ControlTypeName = "EditControl"
            IsPassword = True
            def __init__(self):
                self._vp = _FakePwVP()
            def GetValuePattern(self):
                return self._vp
        pw_clicks = []
        cu._ref_get = lambda ref, hwnd=None: (9001, _FakePwCtrl())
        cu._class_name = lambda h: "Window"
        cu.click_at = lambda *a, **kw: pw_clicks.append(a)
        sv_pw = cu.set_value("Secret#99", ref=1)

        # click_element(invoke_only=True) + _guard exemption + 4-pattern fallback + error without focus steal
        cu._user_presence = lambda: {"idle_ms": 100, "fg": 7001, "fg_proc": "chrome.exe", "fg_title": "Messenger Call", "fg_cat": "CALLING", "user_busy": True}
        cu._process_name = lambda h: "chrome.exe" if int(h) == 7001 else "app.exe"
        cu._window_text = lambda h: "Messenger Call" if int(h) == 7001 else "Target App"
        cu_helpers.is_window_elevated = lambda h, u=None, k=None: False
        guard_exempt_ok = False
        try:
            cu._guard("click_element", {"hwnd": 9001, "ref": 1, "invoke_only": True})
            guard_exempt_ok = True
        except Exception:
            guard_exempt_ok = False

        class _TogglePat:
            def Toggle(self):
                self.toggled = True
        class _FakeToggleCtrl:
            Name = "AutoSave"
            ControlTypeName = "CheckBoxControl"
            def GetInvokePattern(self):
                raise RuntimeError("no invoke")
            def GetTogglePattern(self):
                return _TogglePat()
        class _FakeNoPatCtrl:
            Name = "StaticLabel"
            ControlTypeName = "TextControl"
            def GetInvokePattern(self): raise RuntimeError("no")
            def GetTogglePattern(self): raise RuntimeError("no")
            def GetSelectionItemPattern(self): raise RuntimeError("no")
            def GetExpandCollapsePattern(self): raise RuntimeError("no")

        fg_stole = []
        cu.ensure_foreground = lambda h: fg_stole.append(h)
        cu._ref_get = lambda ref, hwnd=None: (9001, _FakeToggleCtrl())
        inv_res = cu.click_element(ref=1, invoke_only=True)
        cu._ref_get = lambda ref, hwnd=None: (9001, _FakeNoPatCtrl())
        inv_err = ""
        try:
            cu.click_element(ref=1, invoke_only=True)
        except RuntimeError as exc:
            inv_err = str(exc)
        fg_stole_invoke = list(fg_stole)

        # observe comma-separated control_type + dpi header
        class _FakeObsCtrl:
            def __init__(self, nm, ct):
                self.Name = nm
                self.ControlTypeName = ct
                self.AutomationId = ""
                self.IsEnabled = True
                self.IsOffscreen = False
                self.IsPassword = False
            def GetRuntimeId(self):
                return (id(self),)
        cu._ui_root = lambda h, s: (_FakeObsCtrl("Root", "WindowControl"), "Root")
        cu._walk_ui = lambda root, md, mn, b: [
            (0, _FakeObsCtrl("Save", "ButtonControl"), (10, 10, 80, 40)),
            (0, _FakeObsCtrl("User", "EditControl"), (10, 50, 180, 80)),
            (0, _FakeObsCtrl("Info", "TextControl"), (10, 90, 120, 110)),
        ]
        cu._window_dpi = lambda h: 144
        obs_multi = cu.observe(hwnd=9001, control_type="Button,Edit")
        obs_txt = obs_multi[0]["text"]

        # capture_window(..., ocr_query=...) + desktop_batch (wait_ocr, click_ocr, set_value, ref_size)
        ocr_img2 = Image.new("RGB", (600, 300), (24, 28, 38))
        od2 = ImageDraw.Draw(ocr_img2)
        try:
            fnt2 = ImageFont.truetype("segoeui.ttf", 16)
        except Exception:
            fnt2 = ImageFont.load_default()
        od2.text((60, 60), "Speed", fill=(240, 240, 240), font=fnt2)
        od2.text((300, 60), "Damage", fill=(240, 240, 240), font=fnt2)
        cu._capture_window_pil = lambda h: (ocr_img2.copy(), (100, 200))
        cu._live_window_bounds = lambda h: (100, 200, 600, 300)
        cap_q = cu.capture_window(9001, ocr_query="Speed")
        cap_q_txt = cap_q[1]["text"]
        cap_q_sid = re.search(r"shot_id=(s\d+)", cap_q_txt).group(1)

        db_clicks = []
        db_sets = []
        cu.click_at = lambda x, y, btn="left", dbl=False, clicks=1: (db_clicks.append((x, y)), f"Clicked ({x}, {y})")[1]
        cu._find_element = lambda h, name, aid, ct, idx: _FakePwCtrl()
        orig_sv_fn = cu.set_value
        cu.set_value = lambda val, ref=None, name=None, automation_id=None, control_type=None, hwnd=None, index=0, method="auto": (
            db_sets.append((val, automation_id)), f"Set {val}"
        )[1]
        try:
            # ref_size=[300, 150] vs live [600, 300] => 2x scaling when shot_id is None!
            db_m3 = cu.desktop_batch(
                steps=[
                    {"action": "wait_ocr", "query": "Speed", "timeout": 2.0},
                    {"action": "click_ocr", "query": "Speed"},
                    {"action": "click", "x": 50, "y": 40},
                    {"action": "set_value", "auto_id": "txtBox", "value": "v1"},
                ],
                hwnd=9001, ref_size=[300, 150], force=True, capture_after=False, step_delay_ms=0,
            )
            # With shot_id set, ref_size must NOT rescale click(50, 40)
            cu.desktop_batch(
                steps=[{"action": "click", "x": 50, "y": 40}],
                hwnd=9001, shot_id=cap_q_sid, ref_size=[300, 150], force=True, capture_after=False, step_delay_ms=0,
            )
        finally:
            cu.set_value = orig_sv_fn

        # _log_action 512 KB rotation
        rot_file = Path(cu.LOG_FILE)
        rot_file.write_bytes((b'{"tool":"old","ok":true}\n') * 24000)  # > 512 KB
        cu._log_action("test_rot", {"text": "secret"}, True, "ok")
        rot_size = rot_file.stat().st_size
        rot_lines = rot_file.read_text(encoding="utf-8").splitlines()

        check(
            "M3.2 MCP Desktop: focus_window _root/state/rect, mouse_move round(), set_value pw, invoke_only, observe multi-type+dpi, ocr_query, desktop_batch, log rotate",
            (
                all(h == 9001 for _, h, *_ in f_calls) and "HWND 9001" in f_child,
                rect_calls == [(9001, "maximized", [10, 20, 800, 600])] and "state=maximized" in f_geom,
                mm_sent[0].mi.dx == 66 and mm_sent[0].mi.dy == 66,
                "via UIA" in sv_pw and "password field" in sv_pw and pw_clicks == [],
                guard_exempt_ok and "TogglePattern" in inv_res and "supports none" in inv_err and fg_stole_invoke == [],
                "dpi=144" in obs_txt and "Button" in obs_txt and "Edit" in obs_txt and "Info" not in obs_txt,
                "query='Speed'" in cap_q_txt and "Speed" in cap_q_txt and "Damage" not in cap_q_txt,
                "4/4 steps ok" in db_m3 and len(db_clicks) == 3 and db_clicks[1] == (200, 280) and db_clicks[2] == (150, 240) and db_sets == [("v1", "txtBox")],
                rot_size < 300 * 1024 and rot_lines[0].startswith("{") and '"test_rot"' in rot_lines[-1],
            ),
            lambda flags: all(flags),
        )
    finally:
        cu.ensure_desktop_attached = orig_m3d["ensure_att"]
        cu._root = orig_m3d["root"]
        cu.u32.IsIconic = orig_m3d["iconic"]
        cu.u32.ShowWindow = orig_m3d["show"]
        cu.u32.SetForegroundWindow = orig_m3d["sfg"]
        cu.u32.BringWindowToTop = orig_m3d["bwt"]
        cu.u32.GetForegroundWindow = orig_m3d["fg"]
        cu._send = orig_m3d["send"]
        cu._sleep = orig_m3d["sleep"]
        cu._note_target = orig_m3d["note"]
        cu.u32.IsWindow = orig_m3d["isw"]
        cu._virtual_screen = orig_m3d["vscr"]
        cu_helpers.set_window_rect_or_state = orig_m3d["set_rect"]
        cu._ref_get = orig_m3d["ref_get"]
        cu._class_name = orig_m3d["cls"]
        cu.click_at = orig_m3d["click_at"]
        cu.send_unicode_text = orig_m3d["send_u"]
        cu.ensure_foreground = orig_m3d["ens_fg"]
        cu._user_presence = orig_m3d["pres"]
        cu._process_name = orig_m3d["pname"]
        cu._window_text = orig_m3d["wtxt"]
        cu_helpers.is_window_elevated = orig_m3d["elev"]
        cu._walk_ui = orig_m3d["walk"]
        cu._ui_root = orig_m3d["ui_root"]
        cu._capture_window_pil = orig_m3d["cap_pil"]
        cu._live_window_bounds = orig_m3d["live_b"]
        cu._window_dpi = orig_m3d["dpi"]
        cu._find_element = orig_m3d["find_el"]

    # M3.3: MCP Browser fixes (_ab_cdp timeoutMs, _cb_call RO retry vs mutation non-retry, wait/read/snapshot/eval/batch/logs/full_page/viewport)
    orig_m3b = {
        "cb_call": cu._cb_call, "ab_cdp": cu._ab_cdp, "ab_eval": cu._ab_eval, "ab_pick": cu._ab_pick,
        "ab_prep": cu._ab_prep, "ab_shown": cu._ab_shown, "ab_targets": cu._ab_targets, "sleep": cu._sleep,
        "cb_conn": cu._cb_connect, "cb_reset": cu._cb_reset_socket, "cb_ping": cu._cb_ping_probe,
        "cb_state": dict(cu._CB),
    }
    try:
        # 1) _cb_call read-only TimeoutError reconnect vs mutation non-retry
        ro_attempts = [0]
        mut_attempts = [0]
        class _FakeTimeoutSock:
            def settimeout(self, t):
                pass
        class _FakeFileRO:
            def __init__(self):
                self.last_id = 1
            def write(self, b):
                self.last_id = json.loads(b.decode())["id"]
            def flush(self):
                pass
            def readline(self):
                ro_attempts[0] += 1
                if ro_attempts[0] == 1:
                    raise TimeoutError("first read timed out")
                return json.dumps({"id": self.last_id, "result": [{"tabId": 1}]}).encode() + b"\n"
        class _FakeFileMut:
            def write(self, b):
                pass
            def flush(self):
                pass
            def readline(self):
                mut_attempts[0] += 1
                raise TimeoutError("mutation timed out")

        cu._cb_reset_socket = lambda: cu._CB.update(sock=None, file=None)
        cu._cb_ping_probe = lambda t=2.0: True
        cu._cb_connect = lambda: cu._CB.update(sock=_FakeTimeoutSock(), file=_FakeFileRO())
        ro_res = cu._cb_call("tabs", timeout=5.0)
        cu._cb_connect = lambda: cu._CB.update(sock=_FakeTimeoutSock(), file=_FakeFileMut())
        mut_err = ""
        try:
            cu._cb_call("cdp", timeout=5.0, tabId=1, method="Input.dispatchMouseEvent", params={"type": "mousePressed"})
        except RuntimeError as exc:
            mut_err = str(exc)

        # 2) _ab_cdp timeoutMs forwarding to _cb_call
        cu._cb_call = orig_m3b["cb_call"]
        cb_forwards = []
        cu._cb_call = lambda op, timeout=20.0, **kw: (cb_forwards.append((op, timeout, kw)), {"ok": True})[1]
        cu._ab_cdp(cu._AB_CTX["chrome"], {"kind": "chrome", "tabId": 77}, "Runtime.evaluate", timeout=35.0, expression="1")

        # 3) app_browser / chrome_browser action checks
        cu._cb_call = lambda op, timeout=20.0, **kw: (
            ["oopif-sid-1"] if op == "cdp_sessions"
            else ({"console": ["[error] bad"], "network": ["500 GET /x"]} if op == "logs" else {"handled": {"type": "alert"}})
        )
        sleep_args = []
        cdp_calls = []
        buf_b = io.BytesIO()
        Image.new("RGB", (1200, 2400), (30, 40, 50)).save(buf_b, format="PNG")
        b64_big = base64.b64encode(buf_b.getvalue()).decode("ascii")
        user_tab = {"id": "chrome:55", "kind": "chrome", "tabId": 55, "url": "https://example.com", "title": "User Tab", "isAgentWindow": False}
        agent_tab = {"id": "chrome:56", "kind": "chrome", "tabId": 56, "url": "https://example.com", "title": "Agent Tab", "isAgentWindow": True}
        cur_tab = [user_tab]
        cu._ab_pick = lambda ctx, mode, tab, force=False: cur_tab[0]
        cu._ab_prep = lambda ctx, t, mode: None
        cu._ab_shown = lambda ctx, t: True
        cu._ab_targets = lambda mode: [cur_tab[0]]
        cu._sleep = lambda s: sleep_args.append(s)

        def _fake_ab_cdp(ctx, t, method, timeout=20.0, **params):
            cdp_calls.append((method, params))
            if method == "Page.captureScreenshot":
                return {"data": b64_big}
            if method == "Page.getLayoutMetrics":
                return {"cssVisualViewport": {"clientWidth": 1200}}
            return {}

        net_polls = [0]
        def _fake_ab_eval(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if "performance.getEntriesByType" in expr:
                net_polls[0] += 1
                return ["complete", 3, 100]
            if "scrollHeight" in expr and "4096" in expr:
                return [1200, 4096]
            if "AB_FIND_TEXT_WALK_JS" in expr or "chunks.join" in expr:
                return "OOPIF text" if session_id == "oopif-sid-1" else None
            if "AB_WAIT_WALK_JS" in expr or "needle" in expr:
                return session_id == "oopif-sid-1"
            if "DOM_SNAPSHOT_JS" in expr or "nextRef" in expr:
                return {"items": [], "nextRef": 2, "count": 0}
            if "querySelectorAll('iframe')" in expr:
                return 1
            if expr == "1+1":
                return 2
            return "ok"

        cu._ab_cdp = _fake_ab_cdp
        cu._ab_eval = _fake_ab_eval

        r_wait_sleep = cu.app_browser("wait", timeout=0.25, mode="chrome")
        # Trigger network_idle settle (mock time progression via 2 polls)
        orig_time_fn = cu.time.time
        fake_clock = [1000.0]
        cu.time.time = lambda: (fake_clock.__setitem__(0, fake_clock[0] + 0.35) or fake_clock[0])
        try:
            r_wait_net = cu.app_browser("wait", network_idle=True, timeout=5.0, mode="chrome")
        finally:
            cu.time.time = orig_time_fn
        r_wait_oopif = cu.app_browser("wait", selector="#in-oopif", timeout=2.0, mode="chrome")
        r_read_oopif = cu.app_browser("read", selector="#in-oopif", mode="chrome")
        r_snap_oopif = cu.app_browser("snapshot", mode="chrome")
        r_eval_code = cu.app_browser("eval", code="1+1", mode="chrome")
        r_batch = cu.app_browser("batch", steps=json.dumps([
            {"action": "wait", "ms": 50},
            {"action": "dialog", "accept": True},
            {"action": "screenshot", "full_page": True},
        ]), mode="chrome")
        cu._AB_CTX["app"]["logs"]["tab-app"] = {
            "console": ["[log] ok", "[error] err1", "[warning:net] warn1"],
            "network": [("xhr", "200 GET xhr /ok"), ("xhr", "500 POST xhr /bad"), ("fetch", "FAILED(err) GET fetch /x")],
        }
        cur_tab[0] = {"id": "tab-app", "kind": "cdp", "url": "http://127.0.0.1/", "title": "App"}
        r_app_logs = cu.app_browser("logs", errors_only=True, mode="app")
        cur_tab[0] = user_tab
        err_vp_user = ""
        try:
            cu.app_browser("viewport", device="mobile", mode="chrome")
        except PermissionError as exc:
            err_vp_user = str(exc)
        r_vp_force = cu.app_browser("viewport", device="mobile", force=True, mode="chrome")
        cur_tab[0] = agent_tab
        r_vp_reset = cu.app_browser("viewport", device="reset", mode="chrome")

        shot_params = [p for m, p in cdp_calls if m == "Page.captureScreenshot"]
        emu_calls = [(m, p) for m, p in cdp_calls if m.startswith("Emulation.")]

        check(
            "M3.3 MCP Browser: _ab_cdp timeoutMs, _cb_call RO retry vs mutation, wait/read/snapshot/eval/batch/logs/full_page/viewport",
            (
                ro_attempts[0] == 2 and ro_res == [{"tabId": 1}] and mut_attempts[0] == 1 and "TimeoutError" in mut_err,
                cb_forwards[0][0] == "cdp" and cb_forwards[0][2].get("timeoutMs") == 35000,
                "Waited 0.25s" in r_wait_sleep and 0.25 in sleep_args,
                "network idle" in r_wait_net and "OOPIF frame" in r_wait_oopif,
                "OOPIF text" in r_read_oopif and "cross-origin OOPIF iframe(s) detected" in r_snap_oopif,
                r_eval_code == "2",
                isinstance(r_batch, list) and r_batch[0].get("type") == "image" and "3. screenshot:" in r_batch[1]["text"],
                r_app_logs["console"] == ["[error] err1", "[warning:net] warn1"] and len(r_app_logs["network"]) == 2,
                bool(shot_params and shot_params[-1].get("captureBeyondViewport") and shot_params[-1].get("clip", {}).get("height") == 4096),
                "[USER_TAB:BLOCKED]" in err_vp_user and "390x844" in r_vp_force and "Emulation.clearDeviceMetricsOverride" == emu_calls[-1][0] and "reset" in r_vp_reset,
            ),
            lambda flags: all(flags),
        )
    finally:
        cu._cb_call = orig_m3b["cb_call"]
        cu._ab_cdp = orig_m3b["ab_cdp"]
        cu._ab_eval = orig_m3b["ab_eval"]
        cu._ab_pick = orig_m3b["ab_pick"]
        cu._ab_prep = orig_m3b["ab_prep"]
        cu._ab_shown = orig_m3b["ab_shown"]
        cu._ab_targets = orig_m3b["ab_targets"]
        cu._sleep = orig_m3b["sleep"]
        cu._cb_connect = orig_m3b["cb_conn"]
        cu._cb_reset_socket = orig_m3b["cb_reset"]
        cu._cb_ping_probe = orig_m3b["cb_ping"]
        cu._CB.update(orig_m3b["cb_state"])
        cu._AB_CTX["app"] = cu._new_browser_ctx()
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()

    # Gate 2 fixes: _is_cb_readonly location.href mutation exclusion & _resolve_hwnd invalid HWND guard
    bad_href_assign = cu._is_cb_readonly("cdp", {"method": "Runtime.evaluate", "params": {"expression": "location.href = 'https://evil.example'"}})
    bad_href_post = cu._is_cb_readonly("cdp", {"method": "Runtime.evaluate", "params": {"expression": "fetch('/api/submit', {method: 'POST', body: location.href})"}})
    ok_href_state = cu._is_cb_readonly("cdp", {"method": "Runtime.evaluate", "params": {"expression": "[document.title, location.href]"}})
    ok_explicit = cu._is_cb_readonly("cdp", {"method": "Runtime.evaluate", "params": {"expression": "1+1"}}, explicit=True)
    bad_hwnd_err = ""
    try:
        cu.click_element(hwnd=999999999, name="OK", invoke_only=True)
    except RuntimeError as exc:
        bad_hwnd_err = str(exc)
    check(
        "Gate 2: _is_cb_readonly mutation exclusion & _resolve_hwnd invalid HWND RuntimeError",
        (
            bad_href_assign is False,
            bad_href_post is False,
            ok_href_state is True,
            ok_explicit is True,
            "does not exist or is invalid" in bad_hwnd_err,
        ),
        lambda flags: all(flags),
    )

    # v6.5.0: Multi-profile Chrome Bridge pool, CDP timeout buffer, launch_app quoted args, hotkey keys alias, type_text note
    mp_dir = tmp / "cb_multi"
    mp_dir.mkdir()
    p1_ops, p2_ops = [], []

    def _start_mock_profile(tok: str, tabs_rows: list, dl_items: list, ops_log: list):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port_n = srv.getsockname()[1]
        stop_ev = threading.Event()

        def _serve_one(c):
            rf, wf = c.makefile("rb"), c.makefile("wb")
            try:
                hi = json.loads(rf.readline() or b"{}")
                if hi.get("token") != tok:
                    return
                wf.write(b'{"ok": true}\n')
                wf.flush()
                for raw in rf:
                    m = json.loads(raw)
                    op = m.get("op")
                    ops_log.append((op, m.get("tabId"), m.get("method")))
                    if op == "ping":
                        res = {"version": "1.2.0", "attachedTabs": [r["tabId"] for r in tabs_rows if r.get("attached")]}
                    elif op == "tabs":
                        res = list(tabs_rows)
                    elif op == "logs":
                        res = {"console": [f"from:{tok}:tab={m.get('tabId')}"], "network": []}
                    elif op == "downloads":
                        res = {"items": list(dl_items), "recentEvents": []}
                    elif op == "detach":
                        for r in tabs_rows:
                            if r["tabId"] == m.get("tabId"):
                                r["attached"] = False
                        res = True
                    elif op == "cdp":
                        res = {"result": {"value": f"eval:{tok}:{m.get('tabId')}"}}
                    else:
                        res = True
                    wf.write((json.dumps({"id": m["id"], "result": res}) + "\n").encode())
                    wf.flush()
            except Exception:
                pass
            finally:
                c.close()

        def _accept_loop():
            srv.settimeout(0.2)
            while not stop_ev.is_set():
                try:
                    c, _ = srv.accept()
                    threading.Thread(target=_serve_one, args=(c,), daemon=True).start()
                except socket.timeout:
                    continue
                except OSError:
                    break

        t = threading.Thread(target=_accept_loop, daemon=True)
        t.start()
        return srv, port_n, stop_ev

    p1_tabs = [{"tabId": 1001, "windowId": 11, "title": "Colab M4 Profile 10", "url": "https://colab.research.google.com/drive/m4", "focused": False, "attached": True}]
    p2_tabs = [{"tabId": 2002, "windowId": 22, "title": "Telegram Default", "url": "https://web.telegram.org/a/#1", "focused": True, "attached": True}]
    s1, pt1, ev1 = _start_mock_profile("tok_p1", p1_tabs, [{"id": 1, "filename": "a.pt", "url": "https://a"}], p1_ops)
    s2, pt2, ev2 = _start_mock_profile("tok_p2", p2_tabs, [{"id": 2, "filename": "b.onnx", "url": "https://b"}], p2_ops)
    (mp_dir / "chrome_bridge_77001.json").write_text(json.dumps({"pid": 77001, "port": pt1, "token": "tok_p1"}), encoding="utf-8")
    (mp_dir / "chrome_bridge_77002.json").write_text(json.dumps({"pid": 77002, "port": pt2, "token": "tok_p2"}), encoding="utf-8")
    # Default chrome_bridge.json only points to Profile 2 (reproducing the exact multi-profile overwrite bug!)
    (mp_dir / "chrome_bridge.json").write_text(json.dumps({"pid": 77002, "port": pt2, "token": "tok_p2"}), encoding="utf-8")

    orig_mp = (cu.CB_CACHE_DIR, cu.CB_INFO, cu.CB_OWN, dict(cu._CB), cu._cb_call, cu._ab_cdp, cu.trigger_hotkey)
    try:
        cu._cb_reset_socket()
        cu.CB_CACHE_DIR = mp_dir
        cu.CB_INFO = mp_dir / "chrome_bridge.json"
        cu.CB_OWN = mp_dir / "chrome_own_tabs.json"
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()

        mp_tabs_txt = cu.app_browser("tabs", mode="chrome")
        mp_logs_p1 = cu.app_browser("logs", mode="chrome", tab_id=1001)
        mp_eval_p1 = cu.app_browser("eval", mode="chrome", tab_id=1001, script="1+1")
        mp_logs_p2 = cu.app_browser("logs", mode="chrome", tab_id=2002, force=True)
        mp_dl = cu.app_browser("downloads", mode="chrome")
        mp_done = cu.app_browser("done", mode="chrome")

        # CDP socket timeout buffer check (+6.0s above timeoutMs)
        buf_calls = []
        cu._cb_call = lambda op, timeout=20.0, **kw: (buf_calls.append((op, timeout, kw)), {"ok": True})[1]
        cu._ab_cdp(cu._AB_CTX["chrome"], {"kind": "chrome", "tabId": 1001, "bridgeKey": "77001:1"}, "Runtime.evaluate", timeout=12.0, expression="1")

        # launch_app native Win32 arg splitting + safety check
        parsed_chrome_args = cu._split_win_args('--profile-directory="Profile 10" "https://colab.research.google.com/drive/abc?x=1&y=2"')
        bad_app_err = ""
        try:
            cu.launch_app("chrome.exe & calc.exe")
        except ValueError as exc:
            bad_app_err = str(exc)

        # hotkey keys alias (dangerous blocked + safe dispatched)
        hk_sent = []
        cu.trigger_hotkey = lambda combo: (hk_sent.append(combo), f"Triggered hotkey: {combo}")[1]
        hk_danger = cu.handle_tool_call("hotkey", {"keys": "alt+f4"})
        hk_ok = cu.handle_tool_call("hotkey", {"keys": "ctrl+a", "force": True})

        # type_text non-text clipboard fallback no longer emits false UniKey corruption alarm
        orig_tt = (cu._clipboard_text_only, cu._vn_ime_running, cu.send_unicode_text, cu._focused_ctrl_safe, cu._verify_typed)
        try:
            cu._clipboard_text_only = lambda: False
            cu._vn_ime_running = lambda: "UniKeyNT.exe"
            cu.send_unicode_text = lambda s: None
            cu._focused_ctrl_safe = lambda: None
            cu._verify_typed = lambda text, focused=None, pre_text=None: ""
            tt_msg = cu.type_text("hello_world_12345")
        finally:
            cu._clipboard_text_only, cu._vn_ime_running, cu.send_unicode_text, cu._focused_ctrl_safe, cu._verify_typed = orig_tt

        check(
            "v6.5.0: Multi-profile Chrome Bridge pool, CDP +6s timeout buffer, launch_app quoted args, hotkey keys alias, type_text note",
            (
                "[P1]" in mp_tabs_txt and "[P2]" in mp_tabs_txt and "1001" in mp_tabs_txt and "2002" in mp_tabs_txt,
                mp_logs_p1.get("console") == ["from:tok_p1:tab=1001"],
                "eval:tok_p1:1001" in str(mp_eval_p1),
                mp_logs_p2.get("console") == ["from:tok_p2:tab=2002"],
                len(mp_dl.get("items") or []) == 2,
                "Released Chrome debugger (2 tab(s)" in mp_done,
                bool(buf_calls and buf_calls[0][1] == 18.0 and buf_calls[0][2].get("timeoutMs") == 12000 and buf_calls[0][2].get("_bridge") == "77001:1"),
                parsed_chrome_args == ["--profile-directory=Profile 10", "https://colab.research.google.com/drive/abc?x=1&y=2"],
                "shell metacharacters" in bad_app_err,
                bool(hk_danger.get("isError") and "dangerous hotkey" in hk_danger["content"][0]["text"]),
                bool(not hk_ok.get("isError") and hk_sent == ["ctrl+a"]),
                "typed via Unicode" in tt_msg and "UniKeyNT.exe" not in tt_msg,
            ),
            lambda flags: all(flags),
        )
    finally:
        ev1.set()
        ev2.set()
        s1.close()
        s2.close()
        cu._cb_reset_socket()
        cu.CB_CACHE_DIR, cu.CB_INFO, cu.CB_OWN = orig_mp[0], orig_mp[1], orig_mp[2]
        cu._CB.update(orig_mp[3])
        cu._cb_call, cu._ab_cdp, cu.trigger_hotkey = orig_mp[4], orig_mp[5], orig_mp[6]
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="cu_test_"))
    orig_abort = cu.ABORT_FLAG_FILE
    orig_log = cu.LOG_FILE
    try:
        cu.ABORT_FLAG_FILE = str(tmp / "abort.flag")
        cu.LOG_FILE = str(tmp / "agy_computer_use.log")
        ci_mode = "--ci" in sys.argv
        run_static_and_mcp_stdio(tmp, ci_mode=ci_mode)
        run_unit_and_mock_tests(tmp)
        if ci_mode:
            print("SKIP live Win32 / Playwright / desktop suites (--ci mode)")
        else:
            run_live_win32_tests(tmp)
            run_live_playwright_dom_tests(tmp)
            run_m2_desktop_core_tests(tmp)
            run_m3_bridge_and_mcp_tests(tmp)
    finally:
        cu.ABORT_FLAG_FILE = orig_abort
        cu.LOG_FILE = orig_log
        shutil.rmtree(tmp, ignore_errors=True)

    bad = 0
    for name, val, pred in cases:
        ok = False
        try:
            ok = bool(pred(val))
        except Exception:
            ok = False
        bad += not ok
        print("PASS" if ok else "FAIL", name, "" if ok else json.dumps(val, ensure_ascii=False, default=str)[:300])
    print(f"{len(cases) - bad}/{len(cases)} ok")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
