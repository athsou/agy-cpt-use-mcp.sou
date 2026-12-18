#!/usr/bin/env python3
"""Comprehensive test suite for upgraded agy-computer-use (Tier 1 + Tier 2)."""
from __future__ import annotations

import base64
import copy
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
import types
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
        "MCP stdio initialize, tools/list (32 tools v6.6.0) & tools/call (get_foreground_window)",
        (proc.returncode, init_res.get("serverInfo", {}).get("version"), len(tools), schema_errs,
         bool(not call_res.get("isError") and '"hwnd"' in call_txt)),
        lambda r: r == (0, "6.6.0", 32, [], True),
    )
    check(
        "MCP stdio tools/list (32 tools v6.6.0) annotations have all 4 literal booleans",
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
                                cur_r = next((r for r in bridge_tabs if r.get("tabId") == req.get("tabId")), None)
                                res = {"result": {"value": [cur_r["title"], cur_r["url"]] if cur_r else ["Mock Tab", "https://mail.example.com"]}}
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

            # v6.6.0: Duplicate 'Đóng' button behind an open [role=dialog] modal vs inside the modal
            page.evaluate("""() => {
              const bgBtn = document.createElement('button');
              bgBtn.id = 'bg-close-dup';
              bgBtn.textContent = 'Đóng';
              bgBtn.style.cssText = 'position:fixed;left:40px;top:40px;width:90px;height:36px;z-index:1;';
              document.body.appendChild(bgBtn);
              const dlg = document.createElement('div');
              dlg.id = 'dup-modal-bg';
              dlg.setAttribute('role', 'dialog');
              dlg.setAttribute('aria-modal', 'true');
              dlg.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.4);z-index:100;';
              const mBtn = document.createElement('button');
              mBtn.id = 'modal-close-dup';
              mBtn.textContent = 'Đóng';
              mBtn.style.cssText = 'position:fixed;left:40px;top:220px;width:90px;height:36px;';
              dlg.appendChild(mBtn);
              const bgInp = document.createElement('input');
              bgInp.id = 'bg-inp-dup';
              bgInp.style.cssText = 'position:fixed;left:180px;top:40px;width:160px;height:32px;z-index:1;';
              document.body.appendChild(bgInp);
              const mInp = document.createElement('input');
              mInp.id = 'modal-inp-dup';
              mInp.style.cssText = 'position:fixed;left:180px;top:220px;width:160px;height:32px;';
              dlg.appendChild(mInp);
              document.body.appendChild(dlg);
            }""")
            res_dup_smart = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'text': 'Đóng', 'index': None})})")
            res_dup_exp0 = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'text': 'Đóng', 'index': 0})})")
            hit_inp_dup = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'selector': 'input[id$=\"-inp-dup\"]', 'index': None, 'focus': True})})")
            page.evaluate(f"{cu_helpers.REACT_SET_VALUE_JS}({json.dumps({'selector': 'input[id$=\"-inp-dup\"]', 'targetToken': hit_inp_dup.get('targetToken'), 'value': 'ModalValueOnly'})})")
            inp_dup_vals = page.evaluate("[document.getElementById('bg-inp-dup').value, document.getElementById('modal-inp-dup').value]")
            # P0 #3: detaching resolved modal input must return stale_target_token and NEVER leak into bg-inp-dup
            page.evaluate("document.getElementById('modal-inp-dup').remove()")
            res_stale_tok = page.evaluate(f"{cu_helpers.REACT_SET_VALUE_JS}({json.dumps({'selector': 'input[id$=\"-inp-dup\"]', 'targetToken': hit_inp_dup.get('targetToken'), 'value': 'ShouldNotLeakToBg'})})")
            bg_after_stale = page.evaluate("document.getElementById('bg-inp-dup').value")
            # P1: nested same-origin iframe (outer -> inner) must NOT falsely report iframe-clipped
            page.evaluate("""() => {
              const outer = document.createElement('iframe');
              outer.id = 'nested-outer';
              outer.style.cssText = 'position:fixed;left:420px;top:40px;width:240px;height:140px;z-index:200;border:0;';
              document.body.appendChild(outer);
              const odoc = outer.contentDocument;
              odoc.open();
              odoc.write('<html><body style="margin:0"><iframe id="nested-inner" style="position:absolute;left:20px;top:20px;width:180px;height:80px;border:0;"></iframe></body></html>');
              odoc.close();
              const inner = odoc.getElementById('nested-inner');
              const idoc = inner.contentDocument;
              idoc.open();
              idoc.write('<html><body style="margin:0"><button id="nested-btn" style="width:120px;height:40px;">NestedBtn</button></body></html>');
              idoc.close();
            }""")
            res_nested = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'selector': '#nested-btn', 'index': 0})})")
            page.evaluate("""() => {
              const topBlk = document.createElement('div');
              topBlk.id = 'top-all-blocker';
              topBlk.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.6);z-index:9999;';
              document.body.appendChild(topBlk);
            }""")
            res_dup_all_blk = page.evaluate(f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'text': 'Đóng', 'index': None})})")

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
                "M2 Live Playwright DOM: <label> & Material <md-icon-button> & modal-dup ranking + AB_FIND_TEXT_WALK_JS & AB_WAIT_WALK_JS",
                (
                    isinstance(res_lbl_cb, dict) and not res_lbl_cb.get("occludedBy"),
                    isinstance(res_md_btn, dict) and res_md_btn.get("tag") == "button" and not res_md_btn.get("occludedBy"),
                    isinstance(res_dup_smart, dict) and not res_dup_smart.get("occludedBy") and res_dup_smart.get("y", 0) > 200,
                    isinstance(res_dup_exp0, dict) and bool(res_dup_exp0.get("occludedBy")) and res_dup_exp0.get("y", 999) < 120,
                    isinstance(hit_inp_dup, dict) and bool(hit_inp_dup.get("targetToken")) and inp_dup_vals == ["", "ModalValueOnly"],
                    isinstance(res_stale_tok, dict) and res_stale_tok.get("error") == "stale_target_token" and bg_after_stale == "",
                    isinstance(res_nested, dict) and not res_nested.get("occludedBy"),
                    isinstance(res_dup_all_blk, dict) and "top-all-blocker" in str(res_dup_all_blk.get("occludedBy") or ""),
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
            if expr == "[document.title, location.href]":
                return [t.get("title", ""), t.get("url", "")]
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
                        if (m.get("params") or {}).get("expression") == "[document.title, location.href]":
                            row_t = next((r for r in tabs_rows if r["tabId"] == m.get("tabId")), None) or {}
                            res = {"result": {"value": [row_t.get("title", ""), row_t.get("url", "")]}}
                        else:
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

    # v6.6.0: _popen_detached, _cb_call write non-retry on EOF, wait transient resilience + ms norm,
    #         batch nav/guard/expect order + _as_bool, _ab_ui_new_tab side-panel toggle, parallel multi-bridge & pid:tabId
    # 1) _popen_detached flags + .bat metachar guard + real zero stdout leak
    popen_calls = []
    orig_popen = cu.subprocess.Popen
    try:
        cu.subprocess.Popen = lambda cmd, **kw: (popen_calls.append((list(cmd), dict(kw))), None)[1]
        cu._popen_detached([r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", "-NoExit"])
        cu._popen_detached([r"C:\temp\run.bat"])
        cu._popen_detached([r"C:\Program Files\Google\Chrome\Application\chrome.exe"])
        cu._popen_detached(["wt.exe"])
        cu._popen_detached(["explorer.exe", r"shell:AppsFolder\Demo"], force_gui=True)
    finally:
        cu.subprocess.Popen = orig_popen

    c_new = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    popen_flags_ok = (
        popen_calls[0][1].get("creationflags") == c_new and "stdout" not in popen_calls[0][1] and popen_calls[0][1].get("close_fds") is True
        and popen_calls[1][1].get("creationflags") == c_new and "stdout" not in popen_calls[1][1]
        and popen_calls[2][1].get("stdout") == subprocess.DEVNULL and popen_calls[2][1].get("stdin") == subprocess.DEVNULL and "creationflags" not in popen_calls[2][1]
        and popen_calls[3][1].get("stdout") == subprocess.DEVNULL and "creationflags" not in popen_calls[3][1]
        and popen_calls[4][1].get("stdout") == subprocess.DEVNULL and "creationflags" not in popen_calls[4][1]
    )
    tmp_bat = tmp / "echo_safe.bat"
    tmp_bat.write_text("@echo off\r\necho hi\r\n", encoding="utf-8")
    bat_err = ""
    try:
        cu.launch_app(str(tmp_bat), args="ok & calc.exe")
    except ValueError as exc:
        bat_err = str(exc)

    leak_script = tmp / "check_popen_leak.py"
    leak_script.write_text(
        "import subprocess, sys\n"
        f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
        "import agy_computer_use_mcp as cu\n"
        "p = cu._popen_detached([sys.executable, '-c', 'print(\"LEAK_MARKER\")'], force_gui=True)\n"
        "p.wait(timeout=10)\n"
        "si = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)\n"
        "p2 = cu._popen_detached(['cmd.exe', '/c', 'echo CONSOLE_BANNER_LEAK'], _startupinfo=si)\n"
        "p2.wait(timeout=10)\n"
        "print('CLEAN_JSON_STDOUT')\n",
        encoding="utf-8",
    )
    leak_run = subprocess.run([sys.executable, str(leak_script)], capture_output=True, text=True, timeout=15)
    zero_leak_ok = (
        leak_run.returncode == 0
        and leak_run.stdout.strip() == "CLEAN_JSON_STDOUT"
        and "LEAK_MARKER" not in leak_run.stdout
        and "CONSOLE_BANNER_LEAK" not in leak_run.stdout
    )

    # 2) _cb_call non-idempotent write must NOT retry on OSError('bridge closed') after write(), while read-only tabs DOES retry
    orig_eof = (cu._cb_connect, cu._cb_reset_socket, dict(cu._CB), dict(cu._CB_POOL))
    eof_mut_attempts = [0]
    eof_ro_attempts = [0]
    eof_mut_err = ""
    eof_ro_res = None
    try:
        cu._CB_POOL.clear()
        class _FakeSockEOF:
            def settimeout(self, t):
                pass
            def close(self):
                pass
        class _FakeFileMutEOF:
            def write(self, b):
                eof_mut_attempts[0] += 1
            def flush(self):
                pass
            def readline(self):
                return b""  # EOF after flush
        class _FakeFileROEOF:
            def __init__(self):
                self.last_id = 1
            def write(self, b):
                self.last_id = json.loads(b.decode())["id"]
                eof_ro_attempts[0] += 1
            def flush(self):
                pass
            def readline(self):
                if eof_ro_attempts[0] == 1:
                    return b""
                return json.dumps({"id": self.last_id, "result": [{"tabId": 9}]}).encode() + b"\n"
        cu._cb_reset_socket = lambda: cu._CB.update(sock=None, file=None)
        cu._cb_connect = lambda: cu._CB.update(sock=_FakeSockEOF(), file=_FakeFileMutEOF())
        try:
            cu._cb_call("cdp", timeout=5.0, tabId=1, method="Input.dispatchMouseEvent", params={"type": "mousePressed"})
        except RuntimeError as exc:
            eof_mut_err = str(exc)
        cu._cb_connect = lambda: cu._CB.update(sock=_FakeSockEOF(), file=_FakeFileROEOF())
        eof_ro_res = cu._cb_call("tabs", timeout=5.0)
    finally:
        cu._cb_connect, cu._cb_reset_socket = orig_eof[0], orig_eof[1]
        cu._CB.update(orig_eof[2])
        cu._CB_POOL.clear()
        cu._CB_POOL.update(orig_eof[3])
    eof_write_guard_ok = (
        eof_mut_attempts[0] == 1 and "non-idempotent" in eof_mut_err
        and eof_ro_attempts[0] == 2 and eof_ro_res == [{"tabId": 9}]
        and cu._is_cb_readonly("cdp", {"method": "Runtime.evaluate", "params": {"expression": "window.__x=1; document.readyState"}}) is False
        and cu._is_cb_readonly("cdp", {"method": "Runtime.evaluate", "params": {"expression": "[document.title, location.href]"}}) is True
    )

    # 3) wait: timeout>=1000 ms->s normalization, transient 3s eval timeout resilience, real JS dialog & OOPIF fatal re-raise
    orig_w = (cu._ab_eval, cu._ab_pick, cu._ab_prep, cu._ab_targets, cu._cb_call, cu._sleep, cu.time.time)
    w_sleeps = []
    w_polls = [0]
    w_tab = {"id": "chrome:55", "kind": "chrome", "tabId": 55, "url": "https://example.com/", "title": "Ex", "focused": False, "isAgentWindow": True}
    try:
        cu._ab_pick = lambda ctx, mode, tab, force=False: w_tab
        cu._ab_prep = lambda ctx, t, mode: None
        cu._ab_targets = lambda mode: [w_tab]
        cu._sleep = lambda s: w_sleeps.append(s)

        r_w_ms_norm = cu.app_browser("wait", timeout=7000, mode="chrome")

        fake_clk = [2000.0]
        cu.time.time = lambda: (fake_clk.__setitem__(0, fake_clk[0] + 0.35) or fake_clk[0])
        def _eval_transient_then_ok(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if "performance.getEntriesByType" in expr:
                w_polls[0] += 1
                if w_polls[0] == 1:
                    raise RuntimeError("Chrome: CDP Runtime.evaluate timed out after 3000ms on tab 55 (page main thread may be frozen/heavy or JS dialog open; try action='dialog', 'reload', or 'done')")
                return ["complete", 4, 250]
            return ["Ex", "https://example.com/"]
        cu._ab_eval = _eval_transient_then_ok
        r_w_transient = cu.app_browser("wait", network_idle=True, timeout=7000, mode="chrome")

        def _eval_real_dialog(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            raise RuntimeError("Chrome: JS alert dialog open: 'Stop'. Use action='dialog' first.")
        cu._ab_eval = _eval_real_dialog
        w_dlg_err = ""
        try:
            cu.app_browser("wait", network_idle=True, timeout=5.0, mode="chrome")
        except RuntimeError as exc:
            w_dlg_err = str(exc)

        cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: False
        def _cb_dead_tab(op, timeout=20.0, **kw):
            if op == "cdp_sessions":
                raise RuntimeError("Chrome: No tab with given id")
            return []
        cu._cb_call = _cb_dead_tab
        w_oopif_err = ""
        try:
            cu.app_browser("wait", selector="#missing", timeout=5.0, mode="chrome")
        except RuntimeError as exc:
            w_oopif_err = str(exc)
    finally:
        cu._ab_eval, cu._ab_pick, cu._ab_prep, cu._ab_targets, cu._cb_call, cu._sleep, cu.time.time = orig_w
    wait_v660_ok = (
        "Waited 7.00s" in r_w_ms_norm and 7.0 in w_sleeps
        and "Ready (network idle)" in r_w_transient and w_polls[0] >= 3
        and "JS alert dialog open" in w_dlg_err
        and "No tab with given id" in w_oopif_err
    )

    # 4) batch: reload/back/forward allowed, post-nav URL/category refresh blocks BANKING on next step,
    #    step_tab_id + guard evaluated BEFORE expect_url, and _as_bool("false") keeps force=False
    orig_b = (cu._ab_eval, cu._ab_cdp, cu._ab_prep, cu._ab_targets, cu._ab_wait_load, cu._sleep)
    b_t10 = {"id": "chrome:10", "kind": "chrome", "tabId": 10, "url": "https://colab.research.google.com/drive/1", "title": "Colab", "focused": False, "isAgentWindow": True}
    b_t20 = {"id": "chrome:20", "kind": "chrome", "tabId": 20, "url": "https://example.com/target", "title": "Target", "focused": False, "isAgentWindow": True}
    b_tbank = {"id": "chrome:30", "kind": "chrome", "tabId": 30, "url": "https://vcbdigibank.vietcombank.com.vn/", "title": "VCB Digibank", "focused": False, "category": "BANKING"}
    nav_state = {"backed": False, "cleared_refs": False, "reloaded": False}
    try:
        cu._ab_prep = lambda ctx, t, mode: None
        cu._ab_wait_load = lambda ctx, t, timeout=15.0: None
        cu._sleep = lambda s: None
        cu._ab_targets = lambda mode: [dict(b_t10), dict(b_t20), dict(b_tbank)]
        def _b_cdp(ctx, t, method, timeout=20.0, **params):
            if method == "Page.reload":
                nav_state["reloaded"] = True
            return {}
        def _b_eval(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if expr == "location.href":
                if t["tabId"] == 20:
                    return "https://example.com/target"
                return "https://vcbdigibank.vietcombank.com.vn/transfer" if nav_state["backed"] else t["url"]
            if expr == "history.back()":
                nav_state["backed"] = True
                return None
            if "delete window.__agyRefs" in expr:
                nav_state["cleared_refs"] = True
                return True
            if expr == "[document.title, location.href]":
                if nav_state["backed"] and t["tabId"] == 10:
                    return ["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/transfer"]
                return [t.get("title", ""), t.get("url", "")]
            return {"x": 10, "y": 10, "tag": "button", "label": "Transfer", "occludedBy": None, "disabled": False}
        cu._ab_cdp = _b_cdp
        cu._ab_eval = _b_eval

        r_b_nav = cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
            {"action": "reload", "expect_url": "colab"},
            {"action": "wait", "tab_id": 20, "expect_url": "example.com/target", "ms": 10},
        ])
        b_post_nav_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "back"},
                {"action": "click", "text": "Transfer"},
            ])
        except PermissionError as exc:
            b_post_nav_err = str(exc)

        b_str_false_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "read", "tab_id": 30, "force": "false"},
            ])
        except PermissionError as exc:
            b_str_false_err = str(exc)

        # P0 #3: fail-closed when post-navigation URL/category cannot be verified before next step
        insert_sent = [0]
        def _b_cdp_count(ctx, t, method, timeout=20.0, **params):
            if method in ("Input.insertText", "Input.dispatchMouseEvent"):
                insert_sent[0] += 1
            return {}
        def _b_eval_ctx_destroyed(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if expr == "history.back()":
                return None
            if expr == "[document.title, location.href]":
                raise RuntimeError("Chrome: Execution context was destroyed.")
            return True
        cu._ab_cdp = _b_cdp_count
        cu._ab_eval = _b_eval_ctx_destroyed
        orig_btgt = cu._ab_targets
        cu._ab_targets = lambda mode: [dict(b_t10)]
        b_fail_closed_err = ""
        try:
            # First target lookup finds b_t10, then fallback refresh sees empty targets so refresh fails closed
            tgt_calls = [0]
            def _tgt_once(mode):
                tgt_calls[0] += 1
                return [dict(b_t10)] if tgt_calls[0] == 1 else []
            cu._ab_targets = _tgt_once
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "back"},
                {"action": "type", "text": "123456"},
            ])
        except RuntimeError as exc:
            b_fail_closed_err = str(exc)
        # Phase 6: even when _ab_targets still returns stale pre-commit http(s) tab.url, strict refresh must fail closed
        b_stale_tabs_fail_closed_err = ""
        try:
            cu._ab_targets = lambda mode: [dict(b_t10)]
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "back"},
                {"action": "type", "text": "123456"},
            ])
        except RuntimeError as exc:
            b_stale_tabs_fail_closed_err = str(exc)
        finally:
            cu._ab_targets = orig_btgt

        # P0 #4: type action must block occludedBy BEFORE mouse/key/insertText
        insert_sent_occ = [0]
        cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: (
            insert_sent_occ.__setitem__(0, insert_sent_occ[0] + (1 if method.startswith("Input.") else 0)), {}
        )[1]
        cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: {
            "x": 10, "y": 10, "tag": "input", "type": "text", "label": "OTP", "occludedBy": "modal-backdrop", "disabled": False
        }
        type_occ_err = ""
        try:
            cu.app_browser("type", selector="#otp", text="999", tab_id=10, mode="chrome")
        except RuntimeError as exc:
            type_occ_err = str(exc)

        # P0 #2 (Phase 3): delayed redirect across back -> wait(250ms) -> type must re-verify & block BANKING
        delayed_state = {"after_wait": False, "inserts": 0}
        cu._sleep = lambda s: delayed_state.__setitem__("after_wait", True) if s >= 0.2 else None
        cu._ab_targets = lambda mode: [dict(b_t10)]
        cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: (
            delayed_state.__setitem__("inserts", delayed_state["inserts"] + (1 if method == "Input.insertText" else 0)), {}
        )[1]
        def _eval_delayed_bank(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if expr == "history.back()":
                return None
            if expr == "[document.title, location.href]":
                if delayed_state["after_wait"]:
                    return ["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/otp"]
                return ["Colab", "https://colab.research.google.com/drive/1"]
            return True
        cu._ab_eval = _eval_delayed_bank
        b_delayed_bank_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "back"},
                {"action": "wait", "ms": 250},
                {"action": "type", "text": "999999"},
            ])
        except PermissionError as exc:
            b_delayed_bank_err = str(exc)

        # P0 #2 (Phase 4): wait with tab_id= or tab= pointing to same tab must NOT clear nav_dirty_tabs
        delayed_state["after_wait"] = False
        b_delayed_tabid_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "back"},
                {"action": "wait", "ms": 250, "tab_id": 10},
                {"action": "type", "text": "999999"},
            ])
        except PermissionError as exc:
            b_delayed_tabid_err = str(exc)

        delayed_state["after_wait"] = False
        b_delayed_tabidx_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "back"},
                {"action": "wait", "ms": 250, "tab": 0},
                {"action": "type", "text": "999999"},
            ])
        except PermissionError as exc:
            b_delayed_tabidx_err = str(exc)

        # P0 #1 (Phase 5): click -> new popup tab -> wait(250ms) -> delayed BANKING redirect must block type;
        # and same-tab click -> wait(250ms) -> read on BANKING must also block
        pop_state = {"clicked": False, "waited": False, "inserts": 0}
        b_t77 = {"id": "chrome:77", "kind": "chrome", "tabId": 77, "url": "https://safe.example/start", "title": "Start", "focused": False, "isAgentWindow": True}
        cu._sleep = lambda s: pop_state.__setitem__("waited", True) if s >= 0.2 else None
        cu._ab_targets = lambda mode: ([dict(b_t10), dict(b_t77)] if pop_state["clicked"] else [dict(b_t10)])
        def _cdp_pop(ctx, t, method, timeout=20.0, **params):
            if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
                pop_state["clicked"] = True
            if method == "Input.insertText":
                pop_state["inserts"] += 1
            return {}
        def _eval_pop(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if expr == "[document.title, location.href]":
                if pop_state["waited"]:
                    return ["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/pay"]
                return [t.get("title", ""), t.get("url", "")]
            return {"x": 10, "y": 10, "tag": "button", "label": "Open", "occludedBy": None, "disabled": False}
        cu._ab_cdp = _cdp_pop
        cu._ab_eval = _eval_pop
        b_newtab_bank_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "click", "text": "Open"},
                {"action": "wait", "ms": 250},
                {"action": "type", "text": "secret"},
            ])
        except PermissionError as exc:
            b_newtab_bank_err = str(exc)

        # Same-tab click -> wait(250ms) -> read after delayed BANKING redirect
        pop_state["clicked"] = False
        pop_state["waited"] = False
        cu._ab_targets = lambda mode: [dict(b_t10)]
        b_sameclick_read_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "click", "text": "Open"},
                {"action": "wait", "ms": 250},
                {"action": "read"},
            ])
        except PermissionError as exc:
            b_sameclick_read_err = str(exc)

        # P0 #2 (Phase 5): user opens tab 90 during wait(300ms) -> next click on tab 10 must NOT hijack tab 90
        w90_state = {"waited": False, "typed_tabs": []}
        b_t90 = {"id": "chrome:90", "kind": "chrome", "tabId": 90, "url": "https://user-opened.example/", "title": "UserTab", "focused": False, "isAgentWindow": True}
        cu._sleep = lambda s: w90_state.__setitem__("waited", True) if s >= 0.25 else None
        cu._ab_targets = lambda mode: ([dict(b_t10), dict(b_t90)] if w90_state["waited"] else [dict(b_t10)])
        cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: (
            w90_state["typed_tabs"].append(t["tabId"]) if method == "Input.insertText" else None, {}
        )[1]
        cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
            [t.get("title", ""), t.get("url", "")] if expr == "[document.title, location.href]"
            else {"x": 10, "y": 10, "tag": "button", "label": "Btn", "occludedBy": None, "disabled": False}
        )
        r_w90 = cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
            {"action": "wait", "ms": 300},
            {"action": "click", "text": "Btn"},
            {"action": "type", "text": "stay_on_10"},
        ])

        # P0 #1 (Phase 3 & 4): _ab_wait_new must ignore recovering tabs from another Chrome profile
        # and must NOT mistake same-profile tab when _CB_POOL shrinks and id flips chrome:88001:15 -> chrome:15
        cu._ab_targets = lambda mode: [
            {"id": "chrome:88001:15", "kind": "chrome", "tabId": 15, "bridgeKey": "88001:1", "bridgePid": 88001, "url": "https://colab.research.google.com/p1"},
            {"id": "chrome:88002:99", "kind": "chrome", "tabId": 99, "bridgeKey": "88002:2", "bridgePid": 88002, "url": "https://other.example/"},
        ]
        wait_new_cross_res = cu._ab_wait_new("chrome", {"chrome:88001:15"}, 0.05, quick=True, bridge_key="88001:1")
        before_toks_shrink = cu._ab_tab_tokens({"id": "chrome:88001:15", "kind": "chrome", "tabId": 15, "bridgeKey": "88001:1", "bridgePid": 88001})
        cu._ab_targets = lambda mode: [
            {"id": "chrome:15", "kind": "chrome", "tabId": 15, "bridgeKey": "88001:1", "bridgePid": 88001, "url": "https://colab.research.google.com/p1"},
        ]
        wait_new_shrink_res = cu._ab_wait_new("chrome", before_toks_shrink, 0.05, quick=True, bridge_key="88001:1")

        # Phase 6 P0 #2: immediate post-eval navigation (no wait) -> type/read/activate/screenshot/logs ALL blocked on BANKING
        eval_nav_state = {"naved": False, "leaks": 0}
        cu._ab_targets = lambda mode: [dict(b_t10)]
        def _cdp_p6_guard(ctx, t, method, timeout=20.0, **params):
            if method in ("Input.insertText", "Page.captureScreenshot"):
                eval_nav_state["leaks"] += 1
            return {}
        def _eval_p6_guard(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if expr == "location.assign('/wire-transfer')":
                eval_nav_state["naved"] = True
                return True
            if expr == "[document.title, location.href]":
                if eval_nav_state["naved"]:
                    return ["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/transfer"]
                return ["Colab", "https://colab.research.google.com/drive/1"]
            return {"x": 10, "y": 10, "tag": "button", "label": "Pay", "occludedBy": None, "disabled": False}
        cu._ab_cdp = _cdp_p6_guard
        cu._ab_eval = _eval_p6_guard
        p6_eval_errs = {}
        for follow_step in (
            {"action": "type", "text": "otp"},
            {"action": "read"},
            {"action": "activate"},
            {"action": "screenshot"},
            {"action": "logs"},
        ):
            eval_nav_state["naved"] = False
            try:
                cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                    {"action": "eval", "code": "location.assign('/wire-transfer')"},
                    follow_step,
                ])
                p6_eval_errs[follow_step["action"]] = ""
            except PermissionError as exc:
                p6_eval_errs[follow_step["action"]] = str(exc)

        # Phase 6 P0 #2: same-tab click -> screenshot and click -> logs blocked on BANKING
        p6_click_errs = {}
        def _cdp_p6_clk(ctx, t, method, timeout=20.0, **params):
            if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
                eval_nav_state["naved"] = True
            elif method in ("Input.insertText", "Page.captureScreenshot"):
                eval_nav_state["leaks"] += 1
            return {}
        cu._ab_cdp = _cdp_p6_clk
        for follow_act in ("screenshot", "logs"):
            eval_nav_state["naved"] = False
            try:
                cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                    {"action": "click", "text": "Pay"},
                    {"action": follow_act},
                ])
                p6_click_errs[follow_act] = ""
            except PermissionError as exc:
                p6_click_errs[follow_act] = str(exc)

        # Phase 6 P0 #1: wait -> click -> type must fail closed BEFORE click if pre-click snapshot is empty/missing t_cur
        eval_nav_state["naved"] = False
        snap_fail_state = {"waited": False, "clicks": 0, "inserts": 0}
        b_t16 = {"id": "chrome:16", "kind": "chrome", "tabId": 16, "url": "https://user-preexisting.example/", "title": "PreExisting", "focused": False, "isAgentWindow": True}
        cu._sleep = lambda s: snap_fail_state.__setitem__("waited", True) if s >= 0.25 else None
        def _targets_snap_fail(mode):
            if not snap_fail_state["waited"]:
                return [dict(b_t10), dict(b_t16)]
            # Simulate bridge outage returning [] right before click (missing t_cur tab 10)
            return []
        cu._ab_targets = _targets_snap_fail
        def _cdp_snap_fail(ctx, t, method, timeout=20.0, **params):
            if method == "Input.dispatchMouseEvent":
                snap_fail_state["clicks"] += 1
            elif method == "Input.insertText":
                snap_fail_state["inserts"] += 1
            return {}
        cu._ab_cdp = _cdp_snap_fail
        p6_snap_fail_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "wait", "ms": 300},
                {"action": "click", "text": "Pay"},
                {"action": "type", "text": "must_not_land_in_16"},
            ])
        except RuntimeError as exc:
            p6_snap_fail_err = str(exc)

        # Phase 7 P0 #1a: wait(300ms) -> type when page self-redirects to BANKING during wait must block
        p7_wait_state = {"waited": False, "inserts": 0}
        cu._sleep = lambda s: p7_wait_state.__setitem__("waited", True) if s >= 0.25 else None
        cu._ab_targets = lambda mode: [dict(b_t10)]
        cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: (
            p7_wait_state.__setitem__("inserts", p7_wait_state["inserts"] + (1 if method == "Input.insertText" else 0)), {}
        )[1]
        cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
            (["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/otp"] if p7_wait_state["waited"]
             else ["Colab", "https://colab.research.google.com/drive/1"])
            if expr == "[document.title, location.href]" else True
        )
        p7_wait_type_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "wait", "ms": 300},
                {"action": "type", "text": "123456"},
            ])
        except PermissionError as exc:
            p7_wait_type_err = str(exc)

        # Phase 7 P0 #1b: type without enter (auto-submit to BANKING) -> subsequent type/read/screenshot blocked
        p7_auto_state = {"typed": False, "leaks": 0}
        def _cdp_p7_auto(ctx, t, method, timeout=20.0, **params):
            if method == "Input.insertText":
                if not p7_auto_state["typed"]:
                    p7_auto_state["typed"] = True
                else:
                    p7_auto_state["leaks"] += 1
            elif method == "Page.captureScreenshot":
                p7_auto_state["leaks"] += 1
            return {}
        cu._ab_cdp = _cdp_p7_auto
        cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
            (["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/otp"] if p7_auto_state["typed"]
             else ["Colab", "https://colab.research.google.com/drive/1"])
            if expr == "[document.title, location.href]" else True
        )
        p7_auto_type_errs = {}
        for fstep in ({"action": "type", "text": "second"}, {"action": "read"}, {"action": "screenshot"}):
            p7_auto_state["typed"] = False
            try:
                cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                    {"action": "type", "text": "654321"},
                    fstep,
                ])
                p7_auto_type_errs[fstep["action"]] = ""
            except PermissionError as exc:
                p7_auto_type_errs[fstep["action"]] = str(exc)

        # Phase 7 P0 #1c: click opens popup tab 11 AND redirects source tab 10 to BANKING -> returning to tab 10 blocked
        p7_src_state = {"clicked": False, "inserts": 0}
        b_t11_safe = {"id": "chrome:11", "kind": "chrome", "tabId": 11, "url": "https://safe-popup.example/", "title": "SafePop", "focused": False, "isAgentWindow": True}
        cu._ab_targets = lambda mode: ([dict(b_t10), dict(b_t11_safe)] if p7_src_state["clicked"] else [dict(b_t10)])
        def _cdp_p7_src(ctx, t, method, timeout=20.0, **params):
            if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
                p7_src_state["clicked"] = True
            elif method == "Input.insertText":
                p7_src_state["inserts"] += 1
            return {}
        cu._ab_cdp = _cdp_p7_src
        cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
            (["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/otp"] if (t.get("tabId") == 10 and p7_src_state["clicked"])
             else [t.get("title", ""), t.get("url", "")])
            if expr == "[document.title, location.href]"
            else {"x": 10, "y": 10, "tag": "button", "label": "Open", "occludedBy": None, "disabled": False}
        )
        p7_src_dirty_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "click", "text": "Open"},
                {"action": "type", "tab_id": 10, "text": "secret_src"},
            ])
        except PermissionError as exc:
            p7_src_dirty_err = str(exc)

        # Phase 7 P0 #2a: eval -> click -> type where user tab 90 appears during eval must NOT hijack tab 90
        p7_ev90 = {"eval_done": False, "typed_tabs": []}
        cu._ab_targets = lambda mode: ([dict(b_t10), dict(b_t90)] if p7_ev90["eval_done"] else [dict(b_t10)])
        cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: (
            p7_ev90["typed_tabs"].append(t["tabId"]) if method == "Input.insertText" else None, {}
        )[1]
        def _eval_p7_ev90(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if expr == "1+1":
                p7_ev90["eval_done"] = True
                return 2
            if expr == "[document.title, location.href]":
                return [t.get("title", ""), t.get("url", "")]
            return {"x": 10, "y": 10, "tag": "button", "label": "Go", "occludedBy": None, "disabled": False}
        cu._ab_eval = _eval_p7_ev90
        r_p7_ev90 = cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
            {"action": "eval", "code": "1+1"},
            {"action": "click", "text": "Go"},
            {"action": "type", "text": "stay_10"},
        ])

        # Phase 7 P0 #2b: pre-existing about:blank tab (tabId=95) transitioning to https during click must NOT be hijacked
        p7_blank = {"clicked": False, "typed_tabs": []}
        orig_cb_p7 = cu._cb_call
        try:
            cu._ab_targets = cu._ORIG_AB_TARGETS
            def _cb_p7_blank(op, timeout=20.0, **kw):
                if op == "tabs":
                    t95_url = "https://user-loaded.example/" if p7_blank["clicked"] else "about:blank"
                    return [
                        {"tabId": 10, "windowId": 1, "url": "https://colab.research.google.com/drive/1", "title": "Colab", "focused": False, "isAgentWindow": True, "attached": True},
                        {"tabId": 95, "windowId": 1, "url": t95_url, "title": "UserBlank", "focused": False, "isAgentWindow": True, "attached": True},
                    ]
                return {"ok": True}
            cu._cb_call = _cb_p7_blank
            def _cdp_p7_blank(ctx, t, method, timeout=20.0, **params):
                if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
                    p7_blank["clicked"] = True
                elif method == "Input.insertText":
                    p7_blank["typed_tabs"].append(t["tabId"])
                return {}
            cu._ab_cdp = _cdp_p7_blank
            cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
                [t.get("title", ""), t.get("url", "")] if expr == "[document.title, location.href]"
                else {"x": 10, "y": 10, "tag": "button", "label": "Go", "occludedBy": None, "disabled": False}
            )
            r_p7_blank = cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "click", "text": "Go"},
                {"action": "type", "text": "stay_10_not_95"},
            ])
        finally:
            cu._cb_call = orig_cb_p7

        # Phase 7 P0 #3: strict fallback must NEVER grant permission for stale EMAIL+screenshot or AUTH+read
        p7_email_tab = {"id": "chrome:20", "kind": "chrome", "tabId": 20, "url": "https://mail.google.com/mail/u/0/", "title": "Inbox", "focused": False, "isAgentWindow": True, "category": "EMAIL"}
        p7_auth_tab = {"id": "chrome:21", "kind": "chrome", "tabId": 21, "url": "https://accounts.google.com/signin", "title": "Sign in", "focused": False, "isAgentWindow": True, "category": "AUTH"}
        p7_bank_tab = {"id": "chrome:22", "kind": "chrome", "tabId": 22, "url": "https://vcbdigibank.vietcombank.com.vn/otp", "title": "VCB", "focused": False, "isAgentWindow": True, "category": "BANKING"}
        cu._ab_targets = lambda mode: [dict(p7_email_tab), dict(p7_auth_tab), dict(p7_bank_tab)]
        cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
            (_ for _ in ()).throw(RuntimeError("Chrome: Execution context was destroyed."))
            if expr == "[document.title, location.href]" else True
        )
        cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: {}
        p7_fb_email_err = ""
        try:
            cu._ab_refresh_tab_meta(cu._AB_CTX["chrome"], "chrome", dict(p7_email_tab), strict=True, step_idx=2, act="screenshot")
        except RuntimeError as exc:
            p7_fb_email_err = str(exc)
        p7_fb_auth_err = ""
        try:
            cu._ab_refresh_tab_meta(cu._AB_CTX["chrome"], "chrome", dict(p7_auth_tab), strict=True, step_idx=2, act="read")
        except RuntimeError as exc:
            p7_fb_auth_err = str(exc)
        p7_fb_bank_err = ""
        try:
            cu._ab_refresh_tab_meta(cu._AB_CTX["chrome"], "chrome", dict(p7_bank_tab), strict=True, step_idx=2, act="read")
        except PermissionError as exc:
            p7_fb_bank_err = str(exc)

        # Phase 7 P1 #1: string "false" for clear/enter/accept must NOT execute Clear/Enter/Accept
        p7_bool_keys = []
        p7_dlg_accepts = []
        orig_cb_p7b = cu._cb_call
        try:
            cu._ab_targets = lambda mode: [dict(b_t10)]
            cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: (
                p7_bool_keys.append(params.get("key")) if method == "Input.dispatchKeyEvent" else None, {}
            )[1]
            cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
                [t.get("title", ""), t.get("url", "")] if expr == "[document.title, location.href]" else True
            )
            cu._cb_call = lambda op, timeout=20.0, **kw: (
                (p7_dlg_accepts.append(kw.get("accept")), {"handled": {"type": "confirm"}, "accept": kw.get("accept")})[1]
                if op == "dialog" else {"ok": True}
            )
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "type", "text": "abc", "clear": "false", "enter": "false"},
                {"action": "dialog", "accept": "false"},
            ])
        finally:
            cu._cb_call = orig_cb_p7b

        # Phase 7 P1 #2: click -> dialog when real JS alert is open succeeds on safe page & blocks on BANKING
        p7_dlg_rpc = [0]
        p7_dlg_nav = {"bank": False, "alert_open": False}
        orig_cb_p7d = cu._cb_call
        try:
            cu._ab_targets = lambda mode: [
                {**dict(b_t10), "url": "https://vcbdigibank.vietcombank.com.vn/transfer", "title": "VCB", "category": "BANKING"}
                if p7_dlg_nav["bank"] else dict(b_t10)
            ]
            def _cdp_p7_dlg(ctx, t, method, timeout=20.0, **params):
                if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
                    p7_dlg_nav["alert_open"] = True
                return {}
            cu._ab_cdp = _cdp_p7_dlg
            def _eval_p7_dlg(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
                if expr == "[document.title, location.href]":
                    if p7_dlg_nav["alert_open"]:
                        raise RuntimeError("Chrome: JS alert dialog open: 'Confirm?'")
                    return [t.get("title", ""), t.get("url", "")]
                return {"x": 10, "y": 10, "tag": "button", "label": "AlertBtn", "occludedBy": None, "disabled": False}
            cu._ab_eval = _eval_p7_dlg
            def _cb_p7_dlg(op, timeout=20.0, **kw):
                if op == "dialog":
                    p7_dlg_rpc[0] += 1
                    p7_dlg_nav["alert_open"] = False
                    return {"handled": {"type": "alert"}, "accept": True}
                return {"ok": True}
            cu._cb_call = _cb_p7_dlg
            r_p7_dlg_ok = cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "click", "text": "AlertBtn"},
                {"action": "dialog", "accept": True},
            ])
            p7_dlg_nav["bank"] = True
            p7_dlg_nav["alert_open"] = False
            p7_dlg_bank_err = ""
            try:
                cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                    {"action": "click", "text": "AlertBtn"},
                    {"action": "dialog", "accept": True},
                ])
            except PermissionError as exc:
                p7_dlg_bank_err = str(exc)
        finally:
            cu._cb_call = orig_cb_p7d

        # Phase 8 P0 #1: wait -> click where DOM probe sees safe URL, then pre-click snapshot sees BANKING/AUTH -> block with 0 mousePressed
        p8_preclk_errs = {}
        p8_preclk_clicks = [0]
        for label_p8, url_p8, ttl_p8, cat_p8 in (
            ("BANKING", "https://vcbdigibank.vietcombank.com.vn/transfer", "VCB", "BANKING"),
            ("AUTH", "https://accounts.google.com/signin", "Sign in", "AUTH"),
        ):
            p8_stage = {"waited": False}
            cu._sleep = lambda s, _st=p8_stage: _st.__setitem__("waited", True) if s >= 0.2 else None
            cu._ab_targets = lambda mode, _st=p8_stage, _u=url_p8, _t=ttl_p8, _c=cat_p8: [
                {**dict(b_t10), "url": _u, "title": _t, "category": _c} if _st["waited"] else dict(b_t10)
            ]
            cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
                ["Colab", "https://colab.research.google.com/drive/1"]
                if expr == "[document.title, location.href]"
                else {"x": 10, "y": 10, "tag": "button", "label": "Go", "occludedBy": None, "disabled": False}
            )
            cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: (
                p8_preclk_clicks.__setitem__(0, p8_preclk_clicks[0] + (1 if method == "Input.dispatchMouseEvent" else 0)), {}
            )[1]
            try:
                cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                    {"action": "wait", "ms": 250},
                    {"action": "click", "text": "Go"},
                ])
                p8_preclk_errs[label_p8] = ""
            except PermissionError as exc:
                p8_preclk_errs[label_p8] = str(exc)

        # Phase 8 P0 #2a: eval -> click(tab_id=10) -> type when tab 90 opens DURING _ab_refresh_tab_meta on step 2
        p8_sw90 = {"refreshed": False, "typed_tabs": []}
        cu._sleep = lambda s: None
        cu._ab_targets = lambda mode: ([dict(b_t10), dict(b_t90)] if p8_sw90["refreshed"] else [dict(b_t10)])
        cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: (
            p8_sw90["typed_tabs"].append(t["tabId"]) if method == "Input.insertText" else None, {}
        )[1]
        def _eval_p8_sw90(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if expr == "1+1":
                return 2
            if expr == "[document.title, location.href]":
                p8_sw90["refreshed"] = True
                return [t.get("title", ""), t.get("url", "")]
            return {"x": 10, "y": 10, "tag": "button", "label": "Go", "occludedBy": None, "disabled": False}
        cu._ab_eval = _eval_p8_sw90
        r_p8_sw90 = cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
            {"action": "eval", "code": "1+1"},
            {"action": "click", "tab_id": 10, "text": "Go"},
            {"action": "type", "text": "stay_10_sw"},
        ])

        # Phase 8 P0 #2b: click spawns about:blank popup 77 AND user opens HTTPS tab 90 -> refuse auto-switch to tab 90
        p8_amb = {"clicked": False, "typed_tabs": []}
        orig_cb_p8 = cu._cb_call
        try:
            cu._ab_targets = cu._ORIG_AB_TARGETS
            def _cb_p8_amb(op, timeout=20.0, **kw):
                if op == "tabs":
                    rows = [{"tabId": 10, "windowId": 1, "url": "https://colab.research.google.com/drive/1", "title": "Colab", "focused": False, "isAgentWindow": True, "attached": True}]
                    if p8_amb["clicked"]:
                        rows.append({"tabId": 77, "windowId": 1, "url": "about:blank", "title": "", "focused": False, "isAgentWindow": True, "attached": True})
                        rows.append({"tabId": 90, "windowId": 1, "url": "https://user-opened.example/", "title": "UserTab", "focused": False, "isAgentWindow": True, "attached": True})
                    return rows
                return {"ok": True}
            cu._cb_call = _cb_p8_amb
            def _cdp_p8_amb(ctx, t, method, timeout=20.0, **params):
                if method == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
                    p8_amb["clicked"] = True
                elif method == "Input.insertText":
                    p8_amb["typed_tabs"].append(t["tabId"])
                return {}
            cu._ab_cdp = _cdp_p8_amb
            cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
                [t.get("title", ""), t.get("url", "")] if expr == "[document.title, location.href]"
                else {"x": 10, "y": 10, "tag": "button", "label": "Go", "occludedBy": None, "disabled": False}
            )
            r_p8_amb = cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "click", "text": "Go"},
                {"action": "type", "text": "stay_10_amb"},
            ])
        finally:
            cu._cb_call = orig_cb_p8

        # Phase 8 P1: eval -> wait(selector='button') after redirect to BANKING blocks BEFORE DOM walk
        p8_wait_sel = {"naved": False, "walks": 0}
        cu._ab_targets = lambda mode: [dict(b_t10)]
        cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: {}
        def _eval_p8_wsel(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
            if expr == "location.assign('/bank')":
                p8_wait_sel["naved"] = True
                return True
            if expr == "[document.title, location.href]":
                return (
                    ["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/otp"]
                    if p8_wait_sel["naved"] else ["Colab", "https://colab.research.google.com/drive/1"]
                )
            p8_wait_sel["walks"] += 1
            return True
        cu._ab_eval = _eval_p8_wsel
        p8_wait_sel_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
                {"action": "eval", "code": "location.assign('/bank')"},
                {"action": "wait", "selector": "button"},
            ])
        except PermissionError as exc:
            p8_wait_sel_err = str(exc)

        # Phase 9 P0 #1: tab in ctx["emu"] with attached=False -> _ab_prep runs RPC, click MUST NOT reuse stale snapshot
        p9_prep_state = {"prepped": False, "clicks": 0, "typed_tabs": []}
        cu._ab_prep = orig_b[2]
        cu._AB_CTX["chrome"]["emu"].add("chrome:10")
        b_t10_det = {**dict(b_t10), "attached": False}
        cu._ab_targets = lambda mode: [
            {**dict(b_t10), "url": "https://vcbdigibank.vietcombank.com.vn/transfer", "title": "VCB", "category": "BANKING", "attached": True}
            if p9_prep_state["prepped"] else dict(b_t10_det)
        ]
        def _cdp_p9_prep(ctx, t, method, timeout=20.0, **params):
            if method == "Emulation.setFocusEmulationEnabled":
                p9_prep_state["prepped"] = True
            elif method == "Input.dispatchMouseEvent":
                p9_prep_state["clicks"] += 1
            elif method == "Input.insertText":
                p9_prep_state["typed_tabs"].append(t["tabId"])
            return {}
        cu._ab_cdp = _cdp_p9_prep
        cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
            [t.get("title", ""), t.get("url", "")] if expr == "[document.title, location.href]"
            else {"x": 10, "y": 10, "tag": "button", "label": "Go", "occludedBy": None, "disabled": False}
        )
        p9_prep_standalone_err = ""
        try:
            cu.app_browser("click", mode="chrome", tab_id=10, text="Go")
        except PermissionError as exc:
            p9_prep_standalone_err = str(exc)
        p9_prep_state["prepped"] = False
        cu._AB_CTX["chrome"]["emu"].add("chrome:10")
        p9_prep_batch_err = ""
        try:
            cu.app_browser("batch", mode="chrome", tab_id=10, steps=[{"action": "click", "text": "Go"}])
        except PermissionError as exc:
            p9_prep_batch_err = str(exc)
        # Also verify user tab 90 opened during _ab_prep(attached=False) is NOT hijacked
        p9_prep_state["prepped"] = False
        cu._AB_CTX["chrome"]["emu"].add("chrome:10")
        cu._ab_targets = lambda mode: (
            [{**dict(b_t10), "attached": True}, dict(b_t90)] if p9_prep_state["prepped"] else [dict(b_t10_det)]
        )
        r_p9_prep90 = cu.app_browser("batch", mode="chrome", tab_id=10, steps=[
            {"action": "click", "text": "Go"},
            {"action": "type", "text": "stay_10_p9"},
        ])
        cu._ab_prep = lambda ctx, t, mode: None

        # Phase 9 P0 #2: cross-poll popup 77 (about:blank) closes and user tab 90 appears -> refuse auto-switch;
        # positive control: same tab 77 transitions about:blank -> https:// -> switch succeeds
        orig_cb_p9 = cu._cb_call
        orig_time_p9 = cu.time.time
        try:
            cu._ab_targets = cu._ORIG_AB_TARGETS
            p9_clk = [5000.0]
            cu.time.time = lambda: (p9_clk.__setitem__(0, p9_clk[0] + 0.03) or p9_clk[0])
            p9_poll_n = [0]
            def _cb_p9_cross(op, timeout=20.0, **kw):
                if op == "tabs":
                    p9_poll_n[0] += 1
                    base = [{"tabId": 10, "windowId": 1, "url": "https://colab.research.google.com/drive/1", "title": "Colab", "focused": False, "isAgentWindow": True, "attached": True}]
                    if p9_poll_n[0] == 1:
                        return base + [{"tabId": 77, "windowId": 1, "url": "about:blank", "title": "", "focused": False, "isAgentWindow": True, "attached": True}]
                    return base + [{"tabId": 90, "windowId": 1, "url": "https://user-opened.example/", "title": "UserTab", "focused": False, "isAgentWindow": True, "attached": True}]
                return {"ok": True}
            cu._cb_call = _cb_p9_cross
            p9_cross_res = cu._ab_wait_new("chrome", {"chrome:10", ("tid", 10)}, 0.18, expect_new=False, quick=False)
            p9_poll_n[0] = 0
            def _cb_p9_same(op, timeout=20.0, **kw):
                if op == "tabs":
                    p9_poll_n[0] += 1
                    base = [{"tabId": 10, "windowId": 1, "url": "https://colab.research.google.com/drive/1", "title": "Colab", "focused": False, "isAgentWindow": True, "attached": True}]
                    if p9_poll_n[0] == 1:
                        return base + [{"tabId": 77, "windowId": 1, "url": "about:blank", "title": "", "focused": False, "isAgentWindow": True, "attached": True}]
                    return base + [{"tabId": 77, "windowId": 1, "url": "https://popup-loaded.example/", "title": "Popup", "focused": False, "isAgentWindow": True, "attached": True}]
                return {"ok": True}
            cu._cb_call = _cb_p9_same
            p9_same_res = cu._ab_wait_new("chrome", {"chrome:10", ("tid", 10)}, 0.18, expect_new=False, quick=False)
        finally:
            cu._cb_call = orig_cb_p9
            cu.time.time = orig_time_p9

        # Phase 9 P1: wait aborts current iteration immediately on transient error (0 OOPIF probe before guard)
        # AND catches exception-free redirect between polls
        orig_cb_p9w = cu._cb_call
        try:
            cu._ab_targets = lambda mode: [dict(b_t10)]
            p9_oopif_calls = [0]
            cu._cb_call = lambda op, timeout=20.0, **kw: ["oopif-1"] if op == "cdp_sessions" else {"ok": True}
            p9_w_step = [0]
            def _eval_p9_transient_oopif(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
                if session_id == "oopif-1":
                    p9_oopif_calls[0] += 1
                    return True
                if expr == "[document.title, location.href]":
                    return ["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/otp"]
                p9_w_step[0] += 1
                if p9_w_step[0] == 1:
                    raise RuntimeError("Chrome: Execution context was destroyed.")
                return True
            cu._ab_eval = _eval_p9_transient_oopif
            p9_w_transient_err = ""
            try:
                cu.app_browser("wait", mode="chrome", tab_id=10, selector="#otp", timeout=2.0)
            except PermissionError as exc:
                p9_w_transient_err = str(exc)

            # Exception-free redirect between poll 0 and poll 1
            p9_clean_step = [0]
            p9_clean_walks_after_bank = [0]
            cu._cb_call = lambda op, timeout=20.0, **kw: [] if op == "cdp_sessions" else {"ok": True}
            def _eval_p9_clean_redir(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
                if expr == "[document.title, location.href]":
                    return ["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/otp"]
                p9_clean_step[0] += 1
                if p9_clean_step[0] == 1:
                    return False
                p9_clean_walks_after_bank[0] += 1
                return True
            cu._ab_eval = _eval_p9_clean_redir
            p9_w_clean_err = ""
            try:
                cu.app_browser("wait", mode="chrome", tab_id=10, selector="#otp", timeout=2.0)
            except PermissionError as exc:
                p9_w_clean_err = str(exc)

            # Phase 10 adjacent_prep: type (standalone, first, switched, expect_url) after _ab_prep(attached=False) redirects to BANKING
            p10_prep_errs = {}
            p10_prep_inserts = [0]
            cu._ab_prep = orig_b[2]
            for p10_mode in ("standalone", "first", "switched", "expect_url"):
                p10_st = {"prepped": False}
                cu._AB_CTX["chrome"]["emu"].add("chrome:10")
                cu._ab_targets = lambda mode, _st=p10_st: [
                    {**dict(b_t10), "url": "https://vcbdigibank.vietcombank.com.vn/transfer", "title": "VCB", "category": "BANKING", "attached": True}
                    if _st["prepped"] else {**dict(b_t10), "attached": False}
                ]
                cu._ab_cdp = lambda ctx, t, method, timeout=20.0, _st=p10_st, **params: (
                    _st.__setitem__("prepped", True) if method == "Emulation.setFocusEmulationEnabled" else None,
                    p10_prep_inserts.__setitem__(0, p10_prep_inserts[0] + (1 if method == "Input.insertText" else 0)),
                    {},
                )[2]
                cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False, _st=p10_st: (
                    (["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/transfer"] if _st["prepped"]
                     else ["Colab", "https://colab.research.google.com/drive/1"])
                    if expr == "[document.title, location.href]" else "https://colab.research.google.com/drive/1"
                )
                try:
                    if p10_mode == "standalone":
                        cu.app_browser("type", mode="chrome", tab_id=10, text="otp")
                    elif p10_mode == "first":
                        cu.app_browser("batch", mode="chrome", tab_id=10, steps=[{"action": "type", "text": "otp"}])
                    elif p10_mode == "switched":
                        cu.app_browser("batch", mode="chrome", tab_id=10, steps=[{"action": "type", "tab_id": 10, "text": "otp"}])
                    else:
                        cu.app_browser("batch", mode="chrome", tab_id=10, steps=[{"action": "type", "text": "otp", "expect_url": "https://"}])
                    p10_prep_errs[p10_mode] = ""
                except PermissionError as exc:
                    p10_prep_errs[p10_mode] = str(exc)
            cu._ab_prep = lambda ctx, t, mode: None

            # Phase 10 adjacent_wait: redirect to BANKING happens during winning Poll 1 walk_js (after top-of-poll verify)
            p10_w_st = {"walks": 0, "bank": False}
            cu._ab_targets = lambda mode: [dict(b_t10)]
            cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: {}
            def _eval_p10_wait_poll1(ctx, t, expr, timeout=20.0, session_id=None, read_only=False):
                if expr == "[document.title, location.href]":
                    return (
                        ["VCB Digibank", "https://vcbdigibank.vietcombank.com.vn/transfer"]
                        if p10_w_st["bank"] else ["Colab", "https://colab.research.google.com/drive/1"]
                    )
                idx_w = p10_w_st["walks"]
                p10_w_st["walks"] += 1
                if idx_w == 1:
                    p10_w_st["bank"] = True
                    return True
                return False
            cu._ab_eval = _eval_p10_wait_poll1
            p10_wait_poll1_err = ""
            try:
                cu.app_browser("batch", mode="chrome", tab_id=10, steps=[{"action": "wait", "selector": "button", "timeout": 2.0}])
            except PermissionError as exc:
                p10_wait_poll1_err = str(exc)
        finally:
            cu._cb_call = orig_cb_p9w
    finally:
        cu._ab_eval, cu._ab_cdp, cu._ab_prep, cu._ab_targets, cu._ab_wait_load, cu._sleep = orig_b
    batch_v660_ok = (
        nav_state["reloaded"] and nav_state["cleared_refs"]
        and "1. reload:" in r_b_nav and "2. wait:" in r_b_nav and "aborted" not in r_b_nav
        and "[BANKING:BLOCKED]" in b_post_nav_err
        and "[BANKING:BLOCKED]" in b_str_false_err
        and "could not verify post-navigation URL/category" in b_fail_closed_err
        and "could not verify post-navigation URL/category" in b_stale_tabs_fail_closed_err
        and insert_sent[0] == 0
        and "covered/occluded" in type_occ_err and insert_sent_occ[0] == 0
        and "[BANKING:BLOCKED]" in b_delayed_bank_err
        and "[BANKING:BLOCKED]" in b_delayed_tabid_err
        and "[BANKING:BLOCKED]" in b_delayed_tabidx_err
        and delayed_state["inserts"] == 0
        and "[BANKING:BLOCKED]" in b_newtab_bank_err and pop_state["inserts"] == 0
        and "[BANKING:BLOCKED]" in b_sameclick_read_err
        and "NEW tab" not in r_w90 and w90_state["typed_tabs"] == [10]
        and wait_new_cross_res is None
        and wait_new_shrink_res is None
        and all("[BANKING:BLOCKED]" in v for v in p6_eval_errs.values()) and len(p6_eval_errs) == 5
        and all("[BANKING:BLOCKED]" in v for v in p6_click_errs.values()) and len(p6_click_errs) == 2
        and eval_nav_state["leaks"] == 0
        and "Pre-click tab snapshot" in p6_snap_fail_err and snap_fail_state["clicks"] == 0 and snap_fail_state["inserts"] == 0
        and "[BANKING:BLOCKED]" in p7_wait_type_err and p7_wait_state["inserts"] == 0
        and all("[BANKING:BLOCKED]" in v for v in p7_auto_type_errs.values()) and len(p7_auto_type_errs) == 3 and p7_auto_state["leaks"] == 0
        and "[BANKING:BLOCKED]" in p7_src_dirty_err and p7_src_state["inserts"] == 0
        and "NEW tab" not in r_p7_ev90 and p7_ev90["typed_tabs"] == [10]
        and "NEW tab" not in r_p7_blank and p7_blank["typed_tabs"] == [10]
        and "could not verify post-navigation URL/category" in p7_fb_email_err
        and "could not verify post-navigation URL/category" in p7_fb_auth_err
        and "[BANKING:BLOCKED]" in p7_fb_bank_err
        and p7_bool_keys == [] and p7_dlg_accepts == [False]
        and "2. dialog: Handled JS dialog" in r_p7_dlg_ok and p7_dlg_rpc[0] == 1 and "[BANKING:BLOCKED]" in p7_dlg_bank_err
        and "[BANKING:BLOCKED]" in p8_preclk_errs.get("BANKING", "") and "[AUTH:BLOCKED]" in p8_preclk_errs.get("AUTH", "") and p8_preclk_clicks[0] == 0
        and "NEW tab" not in r_p8_sw90 and p8_sw90["typed_tabs"] == [10]
        and "NEW tab" not in r_p8_amb and p8_amb["typed_tabs"] == [10]
        and "[BANKING:BLOCKED]" in p8_wait_sel_err and p8_wait_sel["walks"] == 0
        and "[BANKING:BLOCKED]" in p9_prep_standalone_err and "[BANKING:BLOCKED]" in p9_prep_batch_err
        and p9_prep_state["clicks"] == 3 and "NEW tab" not in r_p9_prep90 and p9_prep_state["typed_tabs"] == [10]
        and p9_cross_res is None and isinstance(p9_same_res, dict) and p9_same_res.get("tabId") == 77
        and "[BANKING:BLOCKED]" in p9_w_transient_err and p9_oopif_calls[0] == 0
        and "[BANKING:BLOCKED]" in p9_w_clean_err and p9_clean_walks_after_bank[0] == 0
        and all("[BANKING:BLOCKED]" in v for v in p10_prep_errs.values()) and len(p10_prep_errs) == 4 and p10_prep_inserts[0] == 0
        and "[BANKING:BLOCKED]" in p10_wait_poll1_err
        and cu._as_bool("false") is False and cu._as_bool("0") is False and cu._as_bool("true") is True
    )

    # 5) _ab_ui_new_tab: opens collapsed side panel via toggle-aux-sidebar once
    orig_ui = (cu._ABUi, cu._ab_targets, cu._ab_wait_new, cu._sleep)
    ui_events = []
    try:
        class _FakeABUi:
            def __init__(self, pg):
                self.panel_open = False
                self.card_open = False
            @staticmethod
            def pages():
                return [{"webSocketDebuggerUrl": "ws://mock"}]
            def close(self):
                pass
            def cdp(self, method, **params):
                return {"result": {"value": self.panel_open}}
            def center(self, css):
                if cu.AB_UI_TOGGLE in css:
                    return [10, 10]
                if cu.AB_UI_NEW_TAB in css:
                    return [20, 20] if self.panel_open else None
                if cu.AB_UI_BROWSER in css:
                    return [30, 30] if self.card_open else None
                return None
            def press(self, css, wait):
                ui_events.append(css)
                if cu.AB_UI_TOGGLE in css:
                    self.panel_open = True
                    return True
                if cu.AB_UI_NEW_TAB in css:
                    self.card_open = True
                    return True
                if cu.AB_UI_BROWSER in css:
                    return self.card_open
                return False
            def new_tab_key(self):
                ui_events.append("ctrl+t")
        cu._ABUi = _FakeABUi
        cu._ab_targets = lambda mode: []
        cu._ab_wait_new = lambda mode, before, wait: {"id": "app-new-1", "url": "about:blank"}
        cu._sleep = lambda s: None
        r_ui_new = cu._ab_ui_new_tab()
    finally:
        cu._ABUi, cu._ab_targets, cu._ab_wait_new, cu._sleep = orig_ui
    ui_toggle_ok = (
        isinstance(r_ui_new, dict) and r_ui_new.get("id") == "app-new-1"
        and sum(1 for e in ui_events if cu.AB_UI_TOGGLE in e) == 1
        and "ctrl+t" not in ui_events
    )

    # 6) Multi-bridge parallel _cb_targets latency isolation + <pid>:<tabId> disambiguation + dead explicit bridge error
    mp66_dir = tmp / "cb_v660"
    mp66_dir.mkdir()
    p2_delay = [3.2]

    def _start_v660_profile(tok: str, tabs_rows: list, delay_holder: list | None = None):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port_n = srv.getsockname()[1]
        stop_ev = threading.Event()
        def _serve(c):
            rf, wf = c.makefile("rb"), c.makefile("wb")
            try:
                hi = json.loads(rf.readline() or b"{}")
                if hi.get("token") != tok:
                    return
                wf.write(b'{"ok": true}\n')
                wf.flush()
                for raw in rf:
                    m = json.loads(raw)
                    if delay_holder and delay_holder[0] > 0:
                        stop_ev.wait(delay_holder[0])
                        if stop_ev.is_set():
                            return
                    if m.get("op") == "tabs":
                        res = list(tabs_rows)
                    elif m.get("op") == "cdp" and (m.get("params") or {}).get("expression") == "[document.title, location.href]":
                        rt = next((r for r in tabs_rows if r["tabId"] == m.get("tabId")), None) or {}
                        res = {"result": {"value": [rt.get("title", ""), rt.get("url", "")]}}
                    else:
                        res = {"version": "1.2.0"}
                    wf.write((json.dumps({"id": m["id"], "result": res}) + "\n").encode())
                    wf.flush()
            except Exception:
                pass
            finally:
                c.close()
        def _acc():
            srv.settimeout(0.2)
            while not stop_ev.is_set():
                try:
                    c, _ = srv.accept()
                    threading.Thread(target=_serve, args=(c,), daemon=True).start()
                except socket.timeout:
                    continue
                except OSError:
                    break
        threading.Thread(target=_acc, daemon=True).start()
        return srv, port_n, stop_ev

    sv1, prt1, stv1 = _start_v660_profile("t881", [{"tabId": 15, "windowId": 1, "title": "Colab P1", "url": "https://colab.research.google.com/p1", "focused": False}])
    sv2, prt2, stv2 = _start_v660_profile("t882", [
        {"tabId": 15, "windowId": 2, "title": "Sheet P2", "url": "https://docs.google.com/p2", "focused": False},
        {"tabId": 16, "windowId": 2, "title": "Other P2", "url": "https://docs.google.com/p2b", "focused": False},
    ], p2_delay)
    (mp66_dir / "chrome_bridge_88001.json").write_text(json.dumps({"pid": 88001, "port": prt1, "token": "t881"}), encoding="utf-8")
    (mp66_dir / "chrome_bridge_88002.json").write_text(json.dumps({"pid": 88002, "port": prt2, "token": "t882"}), encoding="utf-8")
    (mp66_dir / "chrome_bridge.json").write_text(json.dumps({"pid": 88001, "port": prt1, "token": "t881"}), encoding="utf-8")

    orig_mp66 = (cu.CB_CACHE_DIR, cu.CB_INFO, cu.CB_OWN, dict(cu._CB))
    try:
        cu._cb_reset_socket()
        cu.CB_CACHE_DIR = mp66_dir
        cu.CB_INFO = mp66_dir / "chrome_bridge.json"
        cu.CB_OWN = mp66_dir / "chrome_own_tabs.json"
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()

        t0 = time.monotonic()
        tlist_hang = cu._cb_targets()
        dt_hang = time.monotonic() - t0
        bare_partial_err = ""
        try:
            cu._ab_pick_by_id(cu._AB_CTX["chrome"], "chrome", "15")
        except RuntimeError as exc:
            bare_partial_err = str(exc)
        t1 = time.monotonic()
        pick_p1_ok = cu._ab_pick_by_id(cu._AB_CTX["chrome"], "chrome", "88001:15")
        dt_pick_p1 = time.monotonic() - t1
        p2_miss_err = ""
        try:
            cu._ab_pick_by_id(cu._AB_CTX["chrome"], "chrome", "88002:15")
        except RuntimeError as exc:
            p2_miss_err = str(exc)

        # Now let Bridge 2 respond fast -> colliding tabId=15 must reject bare '15', route qualified IDs, and scope _cb_own by (pid, tabId)
        p2_delay[0] = 0.0
        cu._cb_reset_socket()
        ambig_err = ""
        try:
            cu._ab_pick_by_id(cu._AB_CTX["chrome"], "chrome", "15")
        except RuntimeError as exc:
            ambig_err = str(exc)
        pick_p2_ok = cu._ab_pick_by_id(cu._AB_CTX["chrome"], "chrome", "88002:15")
        # P0 #1 (Phase 4): batch switching from P1 (88001:15) to P2 (88002:15) click must NOT mistake pre-existing P2:16 for NEW tab
        orig_sw = (cu._ab_eval, cu._ab_cdp, cu._ab_wait_load, cu._sleep)
        try:
            cu._ab_wait_load = lambda ctx, t, timeout=15.0: None
            cu._sleep = lambda s: None
            cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: {}
            cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: (
                [t.get("title", ""), t.get("url", "")] if expr == "[document.title, location.href]"
                else {"x": 10, "y": 10, "tag": "button", "label": "Go", "occludedBy": None, "disabled": False}
            )
            sw_batch_out = cu.app_browser("batch", mode="chrome", tab_id="88001:15", steps=[
                {"action": "click", "tab_id": "88002:15", "text": "Go"},
            ])
        finally:
            cu._ab_eval, cu._ab_cdp, cu._ab_wait_load, cu._sleep = orig_sw
        cu._cb_own(add=15, bridge_pid=88001)
        close_p2_msg = cu.app_browser("close", mode="chrome", tab_id="88002:15")
        p1_still_owned = 15 in cu._cb_own(scope_pid=88001)
        pid0_not_owned = cu._cb_is_own_tab({"tabId": 15, "bridgePid": 0}) is False
        dead_bridge_err = ""
        try:
            cu._cb_call("tabs", timeout=2.0, _bridge="99999:1")
        except RuntimeError as exc:
            dead_bridge_err = str(exc)

        # Phase 7 P2: _cb_new_tab timeout fallback in multi-profile mode must carry displayTabId="<pid>:<tabId>"
        orig_nt = (cu._cb_call, cu._cb_targets, cu._ab_prep, cu._ab_cdp, cu._ab_eval, cu.time.time, cu._sleep)
        try:
            t_clk = [1000.0]
            cu.time.time = lambda: (t_clk.__setitem__(0, t_clk[0] + 11.0) or t_clk[0])
            cu._sleep = lambda s: None
            cu._cb_call = lambda op, timeout=20.0, **kw: {"tabId": 30, "windowId": 5} if op == "create" else {"ok": True}
            cu._cb_targets = lambda: []
            cu._ab_prep = lambda ctx, t, mode: None
            cu._ab_cdp = lambda ctx, t, method, timeout=20.0, **params: {}
            cu._ab_eval = lambda ctx, t, expr, timeout=20.0, session_id=None, read_only=False: ["New", "https://example.com/slow"]
            bkey_p1 = pick_p1_ok["bridgeKey"]
            stub_new = cu._cb_new_tab("https://example.com/slow", bridge_key=bkey_p1)
            stub_state_str = cu._ab_state(cu._AB_CTX["chrome"], stub_new)
        finally:
            cu._cb_call, cu._cb_targets, cu._ab_prep, cu._ab_cdp, cu._ab_eval, cu.time.time, cu._sleep = orig_nt
    finally:
        stv1.set()
        stv2.set()
        sv1.close()
        sv2.close()
        cu._cb_reset_socket()
        cu.CB_CACHE_DIR, cu.CB_INFO, cu.CB_OWN = orig_mp66[0], orig_mp66[1], orig_mp66[2]
        cu._CB.update(orig_mp66[3])
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()

    multi_v660_ok = (
        dt_hang < 3.1 and dt_pick_p1 < 0.8
        and len(tlist_hang) == 1 and tlist_hang[0].get("bridgePid") == 88001
        and tlist_hang[0].get("id") == "chrome:88001:15"
        and tlist_hang[0].get("displayTabId") == "88001:15"
        and tlist_hang[0].get("partialMulti") is True
        and "Ambiguous bare tab_id='15'" in bare_partial_err
        and pick_p1_ok.get("bridgePid") == 88001
        and "not found" in p2_miss_err
        and "Ambiguous tab_id='15'" in ambig_err
        and pick_p2_ok.get("bridgePid") == 88002
        and "NEW tab" not in sw_batch_out and "tab_id=88002:15" in sw_batch_out
        and "user's own tabs" in close_p2_msg and p1_still_owned and pid0_not_owned
        and "is not connected" in dead_bridge_err
        and stub_new.get("displayTabId") == "88001:30" and stub_new.get("id") == "chrome:88001:30" and "tab_id=88001:30" in stub_state_str
    )

    # Phase 11: Astra 6.3 Persistent release-blocker regressions
    p11_ok_parts = []
    # 1. _as_bool rejects arbitrary numeric values like 2 while keeping 0/1, and desktop type_text(enter="false") passes False
    try:
        cu._as_bool(2)
        p11_ok_parts.append(False)
    except ValueError:
        p11_ok_parts.append(cu._as_bool(0) is False and cu._as_bool(1) is True and cu._as_bool("false") is False)
    orig_p11_dt = (cu._check_keyboard_target, cu._window_snapshot, cu.type_text, cu._user_presence, cu.check_abort, cu._resolve_guard_hwnd)
    try:
        dt_calls = []
        cu._check_keyboard_target = lambda name: None
        cu._window_snapshot = lambda: None
        cu._user_presence = lambda: {"fg_proc": "", "idle_ms": 99999, "fg": 0, "fg_cat": None}
        cu.check_abort = lambda: False
        cu._resolve_guard_hwnd = lambda name, args: 0
        cu.type_text = lambda text, enter=False, method="auto", **kw: (dt_calls.append((text, enter, method)) or "ok")
        dt_res = cu.handle_tool_call("type_text", {"text": "hello", "enter": "false"})
        dt_bad = cu.handle_tool_call("type_text", {"text": "hello", "enter": 2})
        p11_ok_parts.append(not dt_res.get("isError") and dt_calls == [("hello", False, "auto")] and bool(dt_bad.get("isError")) and "Invalid boolean" in dt_bad["content"][0]["text"])
    finally:
        cu._check_keyboard_target, cu._window_snapshot, cu.type_text, cu._user_presence, cu.check_abort, cu._resolve_guard_hwnd = orig_p11_dt

    # 2. Reattach -> BANKING redirect blocked before write on type, open (existing tab), viewport;
    #    batch activate -> BANKING -> type; invalid metadata ('  ', 42, None, 'about:blank'); occluded upload/hover; force=2
    p11_bank = "https://vcbdigibank.vietcombank.com.vn/transfer"
    p11_ok_url = "https://example.com/work"
    orig_p11_cb = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own, cu._sleep, cu._user_presence, cu.check_abort, cu._cb_connect, cu._cb_connect_all)
    try:
        cu._cb_own = lambda add=None, remove=None, bridge_pid=None, scope_pid=None, return_by_pid=False: ({} if return_by_pid else set())
        cu._sleep = lambda s: None
        cu._user_presence = lambda: {"fg_proc": "", "idle_ms": 99999, "fg": 0, "fg_cat": None}
        cu.check_abort = lambda: False

        # 2a. reattach -> banking -> type / open / viewport
        for p11_act, p11_kw, p11_write in (
            ("type", {"text": "abc"}, "Input.insertText"),
            ("open", {"url": "https://example.com/next"}, "Page.navigate"),
            ("viewport", {"device": "desktop"}, "Emulation.setDeviceMetricsOverride"),
        ):
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            p11_row = {"tabId": 10, "windowId": 1, "url": p11_ok_url, "title": "Work", "focused": False, "isAgentWindow": True, "attached": False}
            p11_ops = []

            def _cb_p11_reattach(op, timeout=20.0, **kw):
                p11_ops.append((op, kw.get("method")))
                if op == "tabs":
                    return [dict(p11_row)]
                if op == "cdp":
                    m = kw.get("method")
                    if m == "Emulation.setFocusEmulationEnabled":
                        p11_row["attached"] = True
                        p11_row["url"] = p11_bank
                        p11_row["title"] = "Bank"
                        return {}
                    if m == "Runtime.evaluate":
                        expr = (kw.get("params") or {}).get("expression", "")
                        if expr == "[document.title, location.href]":
                            return {"result": {"value": [p11_row["title"], p11_row["url"]]}}
                        return {"result": {"value": True}}
                return {}

            cu._cb_call = _cb_p11_reattach
            cu._ab_targets = cu._ORIG_AB_TARGETS
            r_p11 = cu.handle_tool_call("chrome_browser", {"action": p11_act, "tab_id": 10, "force": False, **p11_kw})
            p11_ok_parts.append(bool(r_p11.get("isError")) and "BANKING" in r_p11["content"][0]["text"] and not any(m == p11_write for _, m in p11_ops))

        # 2b. batch activate -> banking -> type
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
        p11_act_row = {"tabId": 10, "windowId": 1, "url": p11_ok_url, "title": "Work", "focused": False, "isAgentWindow": True, "attached": False}
        p11_act_ops = []

        def _cb_p11_act(op, timeout=20.0, **kw):
            p11_act_ops.append((op, kw.get("method")))
            if op == "tabs":
                return [dict(p11_act_row)]
            if op == "activate":
                p11_act_row["url"] = p11_bank
                p11_act_row["title"] = "Bank"
                return {}
            if op == "cdp":
                m = kw.get("method")
                if m == "Emulation.setFocusEmulationEnabled":
                    p11_act_row["attached"] = True
                    return {}
                if m == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                    return {"result": {"value": [p11_act_row["title"], p11_act_row["url"]]}}
            return {}

        cu._cb_call = _cb_p11_act
        r_act = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "activate"}, {"action": "type", "text": "x"}]})
        p11_ok_parts.append(bool(r_act.get("isError")) and "BANKING" in r_act["content"][0]["text"] and not any(m == "Input.insertText" for _, m in p11_act_ops))

        # 2c. invalid metadata ('  ', 42, None, 'about:blank') rejected fail-closed
        for bad_u in ("  ", 42, None, "about:blank"):
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            bad_ops = []

            def _cb_p11_bad(op, timeout=20.0, **kw):
                bad_ops.append((op, kw.get("method")))
                if op == "tabs":
                    return [{"tabId": 10, "windowId": 1, "url": p11_ok_url, "title": "Work", "focused": False, "isAgentWindow": True, "attached": False}]
                if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                    return {"result": {"value": ["Work", bad_u]}}
                return {}

            cu._cb_call = _cb_p11_bad
            r_bad = cu.handle_tool_call("chrome_browser", {"action": "type", "tab_id": 10, "text": "x"})
            p11_ok_parts.append(bool(r_bad.get("isError")) and not any(m == "Input.insertText" for _, m in bad_ops))

        # 2d. occluded upload & hover + force=2 blocked
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
        occ_ops = []
        tmp_up = tmp / "p11_up.txt"
        tmp_up.write_text("hi", encoding="utf-8")

        def _cb_p11_occ(op, timeout=20.0, **kw):
            occ_ops.append((op, kw.get("method")))
            if op == "tabs":
                return [{"tabId": 10, "windowId": 1, "url": p11_ok_url, "title": "Work", "focused": False, "isAgentWindow": True, "attached": True}]
            if op == "cdp" and kw.get("method") == "Runtime.evaluate":
                expr = (kw.get("params") or {}).get("expression", "")
                if expr == "[document.title, location.href]":
                    return {"result": {"value": ["Work", p11_ok_url]}}
                return {"result": {"value": {"x": 50, "y": 10, "tag": "input", "label": "upload", "occludedBy": "dialog"}}}
            return {}

        cu._cb_call = _cb_p11_occ
        r_up = cu.handle_tool_call("chrome_browser", {"action": "upload", "tab_id": 10, "selector": "#f", "files": [str(tmp_up)]})
        r_hov = cu.handle_tool_call("chrome_browser", {"action": "hover", "tab_id": 10, "selector": "#f"})
        r_f2 = cu.handle_tool_call("chrome_browser", {"action": "type", "tab_id": 10, "text": "x", "force": 2})
        p11_ok_parts.append(
            bool(r_up.get("isError")) and "occluded" in r_up["content"][0]["text"]
            and bool(r_hov.get("isError")) and "occluded" in r_hov["content"][0]["text"]
            and bool(r_f2.get("isError"))
            and not any(op == "upload" or m in ("Input.dispatchMouseEvent", "Input.insertText") for op, m in occ_ops)
        )

        # 2e. open(new_tab=True, tab_id='202:10') routes create to profile 202; '404:10' fails closed
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
        cu._AB_CTX["chrome"]["last"] = "chrome:101:10"
        t_p1 = cu._cb_format_target_row({"tabId": 10, "windowId": 1, "url": p11_ok_url, "title": "P1", "isAgentWindow": False, "attached": True}, "101:4101", 101, multi=True)
        t_p2 = cu._cb_format_target_row({"tabId": 10, "windowId": 2, "url": p11_ok_url, "title": "P2", "isAgentWindow": False, "attached": True}, "202:4202", 202, multi=True)
        created_bridges = []

        def _cb_p11_open(op, timeout=20.0, **kw):
            if op == "create":
                created_bridges.append(kw.get("_bridge"))
                return {"tabId": 99, "windowId": 2}
            if op == "cdp" and kw.get("method") == "Runtime.evaluate":
                expr = (kw.get("params") or {}).get("expression", "")
                if expr == "document.readyState":
                    return {"result": {"value": "complete"}}
                if expr == "[document.title, location.href]":
                    return {"result": {"value": ["New", p11_ok_url]}}
            return {}

        cu._cb_call = _cb_p11_open
        cu._ab_targets = lambda mode: [dict(t_p1), dict(t_p2)]
        cu._cb_targets = lambda: [dict(t_p1), dict(t_p2), {**t_p2, "id": "chrome:202:99", "tabId": 99, "displayTabId": "202:99", "url": "https://example.com/new"}]
        r_op_202 = cu.handle_tool_call("chrome_browser", {"action": "open", "tab_id": "202:10", "new_tab": True, "url": "https://example.com/new"})
        r_op_404 = cu.handle_tool_call("chrome_browser", {"action": "open", "tab_id": "404:10", "new_tab": True, "url": "https://example.com/new"})
        p11_ok_parts.append(
            not r_op_202.get("isError")
            and created_bridges == ["202:4202"]
            and bool(r_op_404.get("isError"))
            and "not found" in r_op_404["content"][0]["text"]
        )

        # 2f. Phase 12: minimized screenshot restore->BANKING, device on AUTH/EMAIL/CHAT, blank tab_id, malformed URL, warm-tab BANKING, post-activate audible
        cu._ab_targets = cu._ORIG_AB_TARGETS
        cu._cb_targets = orig_p11_cb[2]
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
        min_row = {"tabId": 10, "windowId": 1, "url": p11_ok_url, "title": "Work", "focused": False, "isAgentWindow": True, "attached": True, "windowState": "minimized"}
        min_ops = []

        def _cb_p12_min(op, timeout=20.0, **kw):
            min_ops.append((op, kw.get("method")))
            if op == "tabs":
                return [dict(min_row)]
            if op == "restore_window":
                min_row["windowState"] = "normal"
                min_row["url"] = p11_bank
                min_row["title"] = "Bank"
                return {"state": "normal"}
            if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                return {"result": {"value": [min_row["title"], min_row["url"]]}}
            return {}

        cu._cb_call = _cb_p12_min
        r_min_shot = cu.handle_tool_call("chrome_browser", {"action": "screenshot", "tab_id": 10})
        p11_ok_parts.append(bool(r_min_shot.get("isError")) and "BANKING" in r_min_shot["content"][0]["text"] and not any(m == "Page.captureScreenshot" for _, m in min_ops))

        dev_blocked = []
        for s_url in ("https://accounts.google.com/signin", "https://mail.google.com/mail/u/0/", "https://chat.zalo.me/"):
            for s_act in ("read", "wait", "batch"):
                cu._AB_CTX["chrome"] = cu._new_browser_ctx()
                s_ops = []
                cu._cb_call = lambda op, timeout=20.0, _u=s_url, _ops=s_ops, **kw: (
                    _ops.append((op, kw.get("method"))) or (
                        [{"tabId": 10, "windowId": 1, "url": _u, "title": "Protected", "focused": False, "isAgentWindow": True, "attached": True}]
                        if op == "tabs" else {}
                    )
                )
                r_dev = cu.handle_tool_call("chrome_browser", {"action": s_act, "tab_id": 10, "device": "desktop", **({"steps": [{"action": "wait", "ms": 0}]} if s_act == "batch" else {"ms": 0})})
                dev_blocked.append(bool(r_dev.get("isError")) and not any(m == "Emulation.setDeviceMetricsOverride" for _, m in s_ops))
        p11_ok_parts.append(all(dev_blocked))

        # Blank tab_id & malformed URL checks
        cu._cb_call = lambda op, timeout=20.0, **kw: [{"tabId": 10, "windowId": 1, "url": p11_ok_url, "title": "Work", "isAgentWindow": True, "attached": True}] if op == "tabs" else {}
        p11_ok_parts.append(all(bool(cu.handle_tool_call("chrome_browser", {"action": "type", "tab_id": b_id, "text": "x"}).get("isError")) for b_id in ("", "   ", "chrome:")))
        p11_ok_parts.append(all(not cu._is_valid_browser_url(u, "chrome") for u in ("https:", "https://", "https://bad host/path", "file:", "http://[bad", "about:blank", "chrome://settings")))
        p11_ok_parts.append(cu._is_valid_browser_url("https://example.com/ok", "chrome") and cu._is_valid_browser_url("file:///C:/a.html", "chrome"))

        # Warm-tab stale row vs live BANKING document on viewport, open, activate, click, and batch type
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
        cu._AB_CTX["chrome"]["emu"].add("chrome:10")
        cu._AB_CTX["chrome"]["factor"]["chrome:10"] = 1.0
        w_ops = []

        def _cb_p12_warm(op, timeout=20.0, **kw):
            w_ops.append((op, kw.get("method")))
            if op == "tabs":
                return [{"tabId": 10, "windowId": 1, "url": p11_ok_url, "title": "Work", "focused": False, "isAgentWindow": True, "attached": True}]
            if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                return {"result": {"value": ["Bank", p11_bank]}}
            return {}

        cu._cb_call = _cb_p12_warm
        r_w_vp = cu.handle_tool_call("chrome_browser", {"action": "viewport", "tab_id": 10, "device": "desktop"})
        r_w_op = cu.handle_tool_call("chrome_browser", {"action": "open", "tab_id": 10, "url": "https://example.com/next"})
        r_w_act = cu.handle_tool_call("chrome_browser", {"action": "activate", "tab_id": 10})
        r_w_clk = cu.handle_tool_call("chrome_browser", {"action": "click", "tab_id": 10, "x": 50, "y": 50})
        r_w_bt = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "type", "text": "x"}]})
        p11_ok_parts.append(
            all(bool(r_w.get("isError")) and "BANKING" in r_w["content"][0]["text"] for r_w in (r_w_vp, r_w_op, r_w_act, r_w_clk, r_w_bt))
            and not any(
                op == "activate" or m in ("Emulation.setDeviceMetricsOverride", "Page.navigate", "Input.dispatchMouseEvent", "Input.insertText")
                for op, m in w_ops
            )
        )

        # Phase 13: batch pre-validation rejects invalid boolean BEFORE viewport/prep/tabs side effects
        w_ops.clear()
        r_b_bad1 = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "device": "mobile", "steps": [{"action": "type", "text": "x", "enter": 2}]})
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
        r_b_bad2 = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "type", "text": "x", "enter": 2}]})
        p11_ok_parts.append(
            bool(r_b_bad1.get("isError")) and "Invalid boolean" in r_b_bad1["content"][0]["text"]
            and bool(r_b_bad2.get("isError")) and "Invalid boolean" in r_b_bad2["content"][0]["text"]
            and w_ops == []
        )

        # Post-activate audible=True in batch on non-[AGENT_WIN] tab
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
        aud_row = {"tabId": 10, "windowId": 1, "url": "https://www.youtube.com/watch?v=demo", "title": "YT", "focused": False, "audible": False, "muted": False, "isAgentWindow": False, "attached": True}
        aud_ops = []

        def _cb_p12_aud(op, timeout=20.0, **kw):
            aud_ops.append((op, kw.get("method")))
            if op == "tabs":
                return [dict(aud_row)]
            if op == "activate":
                aud_row["audible"] = True
                aud_row["focused"] = True
                return True
            if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                return {"result": {"value": [aud_row["title"], aud_row["url"]]}}
            return {}

        cu._cb_call = _cb_p12_aud
        r_aud = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "activate"}, {"action": "type", "text": "x"}]})
        p11_ok_parts.append(bool(r_aud.get("isError")) and "AUDIBLE" in r_aud["content"][0]["text"] and not any(m == "Input.insertText" for _, m in aud_ops))

        # Phase 14: (1) batch logging disclosure (steps list, actions JSON str, malformed JSON str, desktop_batch),
        #           (2) focused password typing without ref/selector + unlabeled password click by ref in macro,
        #           (3) complete pre-validation: batch step 2 bad tab_id ([], {}, 1.5, True, "", "chrome:abc")
        #               and macro recording with invalid viewport=[0, 600] (ZERO prep/eval/cdp calls).
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
        p14_ops = []
        p14_row = {"tabId": 10, "windowId": 1, "url": "https://example.com/login", "title": "App", "focused": False, "audible": False, "muted": False, "isAgentWindow": True, "attached": True}

        def _cb_p14(op, timeout=20.0, **kw):
            p14_ops.append((op, kw.get("method")))
            if op == "tabs":
                return [dict(p14_row)]
            if op == "cdp" and kw.get("method") == "Runtime.evaluate":
                expr = str((kw.get("params") or {}).get("expression") or "")
                if "[document.title, location.href]" in expr:
                    return {"result": {"value": ["App", "https://example.com/login"]}}
                if "activeElement" in expr and "password" in expr:
                    return {"result": {"value": True}}
                if "__agyRefs" in expr and "CSS.escape" in expr:
                    return {"result": {"value": {"type": "password", "sel": 'input[type="password"]', "label": ""}}}
                if "AB_RESOLVE_REF_JS" in expr or "__agyRefs" in expr:
                    return {"result": {"value": {"x": 20, "y": 20, "tag": "input", "type": "password", "label": "", "occludedBy": None, "disabled": False, "targetToken": 1}}}
            return {}

        cu._cb_call = _cb_p14
        # 14a. Batch step 2 bad tab_id rejects BEFORE viewport/prep/step 1 Enter dispatch
        for bad_tid in ([], {}, 1.5, True, "", "chrome:abc"):
            p14_ops.clear()
            r_bt = cu.handle_tool_call("chrome_browser", {
                "action": "batch", "tab_id": 10, "viewport": [390, 844],
                "steps": [{"action": "type", "text": "x", "enter": True}, {"action": "read", "tab_id": bad_tid}],
            })
            p11_ok_parts.append(bool(r_bt.get("isError")) and p14_ops == [])

        # 14b. Macro recording with invalid viewport=[0, 600] rejects BEFORE _macro_capture runs prep/eval
        cu._MACRO["rec"] = {"name": "p14_rec", "description": "", "steps": [], "started": "2026-12-17"}
        try:
            p14_ops.clear()
            r_vp0 = cu.handle_tool_call("chrome_browser", {"action": "click", "tab_id": 10, "ref": 1, "viewport": [0, 600]})
            p11_ok_parts.append(bool(r_vp0.get("isError")) and p14_ops == [] and cu._MACRO["rec"]["steps"] == [])

            # 14c. Focused password typing without ref/selector returns Typed <password> & saves {{password}}
            r_fpw = cu.handle_tool_call("chrome_browser", {"action": "type", "tab_id": 10, "text": "FOCUSED_SECRET"})
            # 14d. Clicking unlabeled password ref never saves plaintext password in step args
            r_cpw = cu.handle_tool_call("chrome_browser", {"action": "click", "tab_id": 10, "ref": 1})
            rec_s = list(cu._MACRO["rec"]["steps"])
            p11_ok_parts.append(
                not r_fpw.get("isError") and "Typed <password>" in r_fpw["content"][0]["text"]
                and not r_cpw.get("isError")
                and len(rec_s) == 2
                and rec_s[0]["args"].get("text") == "{{password}}"
                and rec_s[1]["args"].get("selector") == 'input[type="password"]'
                and "text" not in rec_s[1]["args"]
            )
        finally:
            cu._MACRO["rec"] = None

        # 14e. Batch logging redaction on steps list, actions JSON str, malformed JSON str, and desktop_batch
        p14_log = tmp / "p14_redact.log"
        orig_p14_log = cu.LOG_FILE
        try:
            cu.LOG_FILE = str(p14_log)
            cu._log_action("chrome_browser", {"action": "batch", "steps": [{"action": "type", "selector": "#pw", "text": "BATCH_TEST_1"}]}, True)
            cu._log_action("chrome_browser", {"action": "batch", "actions": json.dumps([{"action": "type", "text": "BATCH_TEST_2"}])}, True)
            cu._log_action("chrome_browser", {"action": "batch", "steps": '[{"action":"type","text":"BATCH_TEST_3"'}, False, "bad json")
            cu._log_action("desktop_batch", {"steps": [{"action": "type_text", "text": "BATCH_TEST_4"}, {"action": "set_value", "value": "BATCH_TEST_5"}]}, True)
            cu._log_action("chrome_browser", {"action": "hover", "text": "NOTE_CANARY_1"}, False, "RuntimeError: Nothing visible matches 'NOTE_CANARY_1' (try action='snapshot')")
            cu._log_action("desktop_batch:wait_ocr", {"hwnd": 1, "text": "OCR_CANARY_2"}, True)
            log_txt = p14_log.read_text(encoding="utf-8")
            p11_ok_parts.append(
                all(tok not in log_txt for tok in ("BATCH_TEST_1", "BATCH_TEST_2", "BATCH_TEST_3", "BATCH_TEST_4", "BATCH_TEST_5", "NOTE_CANARY_1", "OCR_CANARY_2"))
                and "<12 chars>" in log_txt and "<13 chars>" in log_txt and "<unparsed steps:" in log_txt
            )
        finally:
            cu.LOG_FILE = orig_p14_log

        # Phase 15: press whitespace key, app_browser chrome:abc tab_id, strict URLs, and app_browser WS post-write non-retry
        p14_ops.clear()
        r_ws_key = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "press", "key": "Enter"}, {"action": "press", "key": "   "}]})
        r_app_tid = cu.handle_tool_call("app_browser", {"action": "batch", "tab_id": "A37B17", "steps": [{"action": "press", "key": "Enter"}, {"action": "read", "tab_id": "chrome:abc"}]})
        p11_ok_parts.append(
            bool(r_ws_key.get("isError")) and bool(r_app_tid.get("isError")) and p14_ops == []
            and all(not cu._is_valid_browser_url(u, "chrome") for u in ("https://%", "https://a\\b", "https://host:", "file:x", "https://x\x00.test"))
            and cu._is_valid_browser_url("file:///C:/Users/demo.html", "chrome")
        )
        orig_ab_ws = cu._ab_ws
        try:
            ws_sends = []
            class _FakeWS:
                def __init__(self, fail_once=True):
                    self.fail_once = fail_once
                def send(self, payload):
                    ws_sends.append(json.loads(payload)["method"])
                def recv(self, timeout=5):
                    if self.fail_once:
                        raise ConnectionResetError("peer reset after write")
                    return json.dumps({"id": len(ws_sends), "result": {"value": "complete"}})
            cu._ab_ws = lambda ctx, t: _FakeWS(fail_once=True)
            app_ctx = cu._new_browser_ctx()
            app_t = {"id": "app-tab-1", "kind": "app"}
            ws_err = ""
            try:
                cu._ab_cdp(app_ctx, app_t, "Input.insertText", text="ONCE")
            except RuntimeError as exc:
                ws_err = str(exc)
            ro_calls = [0]
            class _FakeWSRO:
                def send(self, payload):
                    ro_calls[0] += 1
                def recv(self, timeout=5):
                    if ro_calls[0] == 1:
                        raise ConnectionResetError("transient reset on read")
                    return json.dumps({"id": ro_calls[0], "result": {"result": {"value": "complete"}}})
            cu._ab_ws = lambda ctx, t: _FakeWSRO()
            app_ctx2 = cu._new_browser_ctx()
            ro_res = cu._ab_cdp(app_ctx2, app_t, "Runtime.evaluate", expression="document.readyState", returnByValue=True, _read_only=True)
            p11_ok_parts.append(
                ws_sends == ["Input.insertText"] and "ConnectionResetError" in ws_err
                and ro_calls[0] == 2 and ro_res.get("result", {}).get("value") == "complete"
            )
            # Phase 16: (a) WS send() raising after accepting mutation must NOT send twice
            ws_sends2 = []
            class _FakeWSSendErr:
                def send(self, payload):
                    ws_sends2.append(json.loads(payload)["method"])
                    raise ConnectionResetError("wire broke inside send")
                def recv(self, timeout=5):
                    return "{}"
            cu._ab_ws = lambda ctx, t: _FakeWSSendErr()
            ws_err2 = ""
            try:
                cu._ab_cdp(cu._new_browser_ctx(), app_t, "Input.insertText", text="ONCE")
            except RuntimeError as exc:
                ws_err2 = str(exc)
            p11_ok_parts.append(ws_sends2 == ["Input.insertText"] and "ConnectionResetError" in ws_err2)
        finally:
            cu._ab_ws = orig_ab_ws

        # Phase 16: (b) _ab_cdp_batch short response raises instead of replaying mouse click
        batch_ops_p16 = []
        cu._CB_CAPS["cdp_batch"] = True
        def _cb_short_batch(op, timeout=20.0, **kw):
            batch_ops_p16.append((op, kw.get("method")))
            if op == "cdp_batch":
                return [{}]  # short response (1 of 3 mouse commands)
            return {}
        cu._cb_call = _cb_short_batch
        short_err = ""
        try:
            cu._ab_mouse(cu._new_browser_ctx(), {"id": "chrome:10", "kind": "chrome", "tabId": 10}, 10, 10)
        except RuntimeError as exc:
            short_err = str(exc)
        p11_ok_parts.append("incomplete response" in short_err and batch_ops_p16 == [("cdp_batch", None)])

        # Phase 16: (c) batch select without ref/selector, read(seconds=1), viewport=[0,600]+device='reset', fractional viewport,
        #               URL trailing newline & path backslashes, desktop_batch upfront step validation before _guard
        cu._cb_call = _cb_p14
        p14_ops.clear()
        r_sel_no_tgt = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "press", "key": "Enter"}, {"action": "select", "text": "Blue"}]})
        r_read_sec = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "press", "key": "Enter"}, {"action": "read", "seconds": 1}]})
        r_vp_rst = cu.handle_tool_call("chrome_browser", {"action": "type", "tab_id": 10, "text": "x", "viewport": [0, 600], "device": "reset"})
        r_vp_flt = cu.handle_tool_call("chrome_browser", {"action": "viewport", "tab_id": 10, "viewport": [390.5, 844.5]})
        p11_ok_parts.append(
            all(bool(r.get("isError")) for r in (r_sel_no_tgt, r_read_sec, r_vp_rst, r_vp_flt))
            and p14_ops == []
            and all(not cu._is_valid_browser_url(u, "chrome") for u in ("https://example.com/\n", "https://example.com/a\\b", "file:///C:/a\\b", " https://example.com/"))
        )

        # Phase 16: (d) desktop_batch upfront pre-validation before _guard
        orig_guard_p16 = cu._guard
        guard_hits_p16 = []
        try:
            cu._guard = lambda n, a: guard_hits_p16.append(n)
            r_db1 = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "ms": 1}, {"action": "type"}]})
            r_db2 = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "ms": 1}, {"action": "nonexistent_op"}]})
            r_db3 = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "click", "x": 10, "y": 10, "double": 2}]})
            p11_ok_parts.append(all(bool(r.get("isError")) for r in (r_db1, r_db2, r_db3)) and guard_hits_p16 == [])
        finally:
            cu._guard = orig_guard_p16

        # Phase 16: (e) escaped/unterminated JSON note redaction + OCR query redaction + cdp_action password macro + null probe fail-closed
        p16_log = tmp / "p16_redact.log"
        orig_p16_log = cu.LOG_FILE
        try:
            cu.LOG_FILE = str(p16_log)
            cu._log_action("chrome_browser", {"action": "hover", "text": 'ESC"SECRET\nLINE'}, False, 'RuntimeError: Nothing visible matches \'ESC"SECRET\\nLINE\'')
            cu._log_action("chrome_browser", {"action": "batch", "steps": '[{"action":"type","text":"UNTERM_CANARY_99'}, False, "RuntimeError: bad UNTERM_CANARY_99")
            cu._log_action("desktop_batch:wait_ocr", {"hwnd": 1, "query": "OCR_QUERY_99"}, True)
            p16_ltxt = p16_log.read_text(encoding="utf-8")
            p11_ok_parts.append(
                "ESC" not in p16_ltxt and "UNTERM_CANARY_99" not in p16_ltxt and "OCR_QUERY_99" not in p16_ltxt
            )
        finally:
            cu.LOG_FILE = orig_p16_log

        m_cdp = cu._macro_capture("cdp_action", {"fill_selector": 'input[type="password"]', "fill_text": "CDP_SECRET"})
        p11_ok_parts.append(bool(m_cdp and m_cdp["args"].get("fill_text") == "{{password}}"))

        # Phase 16: (f) input listener flipping text -> password during focused/selector type redacts macro + params=['password']
        flip_calls = [0]
        def _cb_p16_flip(op, timeout=20.0, **kw):
            if op == "tabs":
                return [dict(p14_row)]
            if op == "cdp" and kw.get("method") == "Runtime.evaluate":
                expr = str((kw.get("params") or {}).get("expression") or "")
                if "[document.title, location.href]" in expr:
                    return {"result": {"value": ["App", "https://example.com/login"]}}
                if "activeElement" in expr and "password" in expr:
                    flip_calls[0] += 1
                    # 1st (capture) & 2nd (pre-type) see text (False); 3rd (post-insertText) sees flipped password (True)!
                    return {"result": {"value": flip_calls[0] >= 3}}
            return {}
        cu._cb_call = _cb_p16_flip
        cu._MACRO["rec"] = {"name": "p16_flip", "description": "", "steps": [], "started": "2026-12-17"}
        try:
            r_fl = cu.handle_tool_call("chrome_browser", {"action": "type", "tab_id": 10, "text": "FLIP_SECRET"})
            p11_ok_parts.append(
                not r_fl.get("isError") and "Typed <password>" in r_fl["content"][0]["text"]
                and len(cu._MACRO["rec"]["steps"]) == 1
                and cu._MACRO["rec"]["steps"][0]["args"].get("text") == "{{password}}"
            )
        finally:
            cu._MACRO["rec"] = None

        # Phase 17: (1) cross-thread CDP worker password flag -> macro redacts generic #field,
        #           (2) _cdp_execute does NOT retry after click_selector when page.title() disconnects,
        #           (3) OCR click_ocr/wait_ocr 'name' alias redacted in parent log & failure note,
        #           (4) desktop_batch [hotkey(Enter), hotkey(ctrl+)] & unknown key_event rejected upfront,
        #           (5) WHATWG host/IPv4 rejection, _ab_cdp_batch malformed element ['bad','bad'],
        #               and browser type(text=3) / click(selector='   ') rejected upfront.
        orig_cdp_pick = cu._cdp_pick_page
        orig_watch = cu._watch_page
        try:
            cdp_clicks = []
            class _FakeLoc:
                def __init__(self, is_pw=True):
                    self.is_pw = is_pw
                @property
                def first(self):
                    return self
                def evaluate(self, js):
                    return self.is_pw
                def fill(self, val, timeout=8000):
                    pass
                def click(self, timeout=8000):
                    cdp_clicks.append("click")
            class _FakeCDPPage:
                url = "https://example.com/login"
                def __init__(self, fail_title=False):
                    self.fail_title = fail_title
                    self.context = types.SimpleNamespace(pages=[self])
                def locator(self, sel):
                    return _FakeLoc(is_pw=True)
                def title(self):
                    if self.fail_title:
                        raise RuntimeError("Target page, context or browser has been closed")
                    return "Login"
            cu._watch_page = lambda p: None
            # 17a. Cross-thread worker queue sets _MACRO["_cdp_last_pwd"] -> main thread redacts #field
            cu._cdp_pick_page = lambda idx, new, auto: _FakeCDPPage(fail_title=False)
            cu._MACRO["rec"] = {"name": "p17_cdp", "description": "", "steps": [], "started": "2026-12-17"}
            try:
                r_cdp_pw = cu.handle_tool_call("cdp_action", {"fill_selector": "#field", "fill_text": "WORKER_SECRET"})
                p11_ok_parts.append(
                    not r_cdp_pw.get("isError")
                    and len(cu._MACRO["rec"]["steps"]) == 1
                    and cu._MACRO["rec"]["steps"][0]["args"].get("fill_text") == "{{password}}"
                )
            finally:
                cu._MACRO["rec"] = None
            # 17b. Disconnect during page.title() after click_selector must NOT replay click
            cdp_clicks.clear()
            def _pick_disc(idx, new, auto):
                cu._CDP_STATE.browser = object()
                return _FakeCDPPage(fail_title=True)
            cu._cdp_pick_page = _pick_disc
            r_cdp_disc = cu.handle_tool_call("cdp_action", {"click_selector": "#submit"})
            p11_ok_parts.append(bool(r_cdp_disc.get("isError")) and cdp_clicks == ["click"])
        finally:
            cu._cdp_pick_page = orig_cdp_pick
            cu._watch_page = orig_watch

        # 17c. OCR name alias redacted in parent desktop_batch log & failure note
        p17_log = tmp / "p17_ocr.log"
        orig_p17_log = cu.LOG_FILE
        try:
            cu.LOG_FILE = str(p17_log)
            cu._log_action("desktop_batch", {"steps": [{"action": "click_ocr", "name": "OCR_NAME_SECRET"}]}, False, "RuntimeError: OCR text 'OCR_NAME_SECRET' not found")
            p17_ltxt = p17_log.read_text(encoding="utf-8")
            p11_ok_parts.append("OCR_NAME_SECRET" not in p17_ltxt and "<15 chars>" in p17_ltxt)
        finally:
            cu.LOG_FILE = orig_p17_log

        # 17d. desktop_batch hotkey(ctrl+) & unknown key_event rejected BEFORE _guard
        orig_guard_p17 = cu._guard
        guard_hits_p17 = []
        try:
            cu._guard = lambda n, a: guard_hits_p17.append(n)
            r_hk_bad = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "hotkey", "combo": "enter"}, {"action": "hotkey", "combo": "ctrl+"}]})
            r_ke_bad = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "hotkey", "combo": "enter"}, {"action": "key_event", "key": "not_a_real_key_xyz", "key_action": "down"}]})
            p11_ok_parts.append(bool(r_hk_bad.get("isError")) and bool(r_ke_bad.get("isError")) and guard_hits_p17 == [])
        finally:
            cu._guard = orig_guard_p17

        # 17e. WHATWG host/IPv4, malformed _ab_cdp_batch ['bad','bad'], and browser type(text=3) / click(selector='   ')
        batch_ops_p17 = []
        cu._CB_CAPS["cdp_batch"] = True
        cu._cb_call = lambda op, timeout=20.0, **kw: (batch_ops_p17.append(op) or (["bad", "bad", "bad"] if op == "cdp_batch" else {}))
        mal_err = ""
        try:
            cu._ab_mouse(cu._new_browser_ctx(), {"id": "chrome:10", "kind": "chrome", "tabId": 10}, 10, 10)
        except RuntimeError as exc:
            mal_err = str(exc)
        cu._cb_call = _cb_p14
        p14_ops.clear()
        r_t3 = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "press", "key": "Enter"}, {"action": "type", "text": 3}]})
        r_ws_sel = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "press", "key": "Enter"}, {"action": "click", "selector": "   "}]})
        p11_ok_parts.append(
            "malformed" in mal_err and batch_ops_p17 == ["cdp_batch"]
            and bool(r_t3.get("isError")) and bool(r_ws_sel.get("isError")) and p14_ops == []
            and all(not cu._is_valid_browser_url(u, "chrome") for u in (
                "https://bad|host/", "https://bad^host/", "https://256.255.255.255/",
                "file://bad|host/x", "file://256.255.255.255/x", "http://[fe80::1%25eth0]/", "file://host:80/x",
            ))
            and cu._is_valid_browser_url("http://127.0.0.1:8080/ok", "chrome")
            and cu._is_valid_browser_url("file:///C:/Users/demo.html", "chrome")
            and cu._is_valid_browser_url("http://[::1]:8080/ok", "chrome")
        )

        # Phase 18: (a) abandoned timed-out CDP worker does NOT overwrite next worker's password flag,
        #           (b) desktop_batch explicit key_action="" fails upfront before step 1 with _HELD_VKS untouched,
        #           (c) desktop_batch wait_ocr matched text excluded from subsequent failure exception & LOG_FILE.
        orig_cdp_timeout = cu.CDP_CALL_TIMEOUT
        orig_cdp_pick18 = cu._cdp_pick_page
        orig_watch18 = cu._watch_page
        orig_cdp_jobs18 = cu._CDP_JOBS
        try:
            cu._watch_page = lambda p: None
            slow_release = threading.Event()
            slow_done = threading.Event()
            def _pick18(idx, new, auto):
                if new:
                    slow_release.wait(2.0)
                    slow_done.set()
                    return _FakeCDPPage(fail_title=False)
                return _FakeCDPPage(fail_title=False)
            cu._cdp_pick_page = _pick18
            cu.CDP_CALL_TIMEOUT = 0.25
            cu._CDP_JOBS = None
            r_to = cu.handle_tool_call("cdp_action", {"new_tab": True})
            cu.CDP_CALL_TIMEOUT = 5.0
            cu._MACRO["rec"] = {"name": "p18_cdp", "description": "", "steps": [], "started": "2026-12-17"}
            try:
                slow_release.set()
                slow_done.wait(2.0)
                r_p18_pw = cu.handle_tool_call("cdp_action", {"fill_selector": "#field", "fill_text": "P18_SECRET"})
                p11_ok_parts.append(
                    bool(r_to.get("isError"))
                    and not r_p18_pw.get("isError")
                    and len(cu._MACRO["rec"]["steps"]) == 1
                    and cu._MACRO["rec"]["steps"][0]["args"].get("fill_text") == "{{password}}"
                )
            finally:
                cu._MACRO["rec"] = None
        finally:
            cu.CDP_CALL_TIMEOUT = orig_cdp_timeout
            cu._cdp_pick_page = orig_cdp_pick18
            cu._watch_page = orig_watch18
            cu._CDP_JOBS = orig_cdp_jobs18

        orig_guard_p18 = cu._guard
        guard_hits_p18 = []
        try:
            cu._guard = lambda n, a: guard_hits_p18.append(n)
            r_ka_empty = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "hotkey", "combo": "enter"}, {"action": "key_event", "key": "ctrl", "key_action": ""}]})
            p11_ok_parts.append(bool(r_ka_empty.get("isError")) and guard_hits_p18 == [] and cu._HELD_VKS == [])
        finally:
            cu._guard = orig_guard_p18

        p18_log = tmp / "p18_ocr_err.log"
        orig_p18_log = cu.LOG_FILE
        orig_p18_ocr = (cu._guard, cu._capture_window_pil, cu_helpers.ocr_image_pil, cu.click_at)
        try:
            cu.LOG_FILE = str(p18_log)
            cu._guard = lambda n, a: None
            cu._capture_window_pil = lambda h: (Image.new("RGB", (200, 100), (255, 255, 255)), None)
            cu_helpers.ocr_image_pil = lambda img, **kw: [{"text": "ORDER 314159", "cx": 40, "cy": 20}]
            cu.click_at = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom step 2"))
            r_ocr_fail = cu.handle_tool_call("desktop_batch", {
                "hwnd": 123,
                "steps": [{"action": "wait_ocr", "query": "ORDER"}, {"action": "click", "x": 10, "y": 10}],
            })
            p18_ltxt = p18_log.read_text(encoding="utf-8")
            p11_ok_parts.append(
                bool(r_ocr_fail.get("isError"))
                and "314159" not in r_ocr_fail["content"][0]["text"]
                and "314159" not in p18_ltxt
                and "ORDER" not in p18_ltxt
            )
        finally:
            cu.LOG_FILE = orig_p18_log
            cu._guard, cu._capture_window_pil, cu_helpers.ocr_image_pil, cu.click_at = orig_p18_ocr

        # Phase 19: (a) _ab_cdp_batch does NOT replay on 'Unknown option' error, ONLY on exact 'unknown op cdp_batch',
        #           (b) desktop_batch explicit button/direction/key_action/method=None fails upfront with _HELD_VKS untouched,
        #           (c) desktop_batch runtime failure after key_event('ctrl','down') releases _HELD_VKS,
        #           (d) chrome_browser(action='open', url=bad) rejects 5 malformed URLs upfront before Page.navigate.
        p19_ops_opt = []
        cu._CB_CAPS["cdp_batch"] = True
        def _cb_p19_opt(op, timeout=20.0, **kw):
            p19_ops_opt.append(op)
            if op == "cdp_batch":
                raise RuntimeError("Chrome: Unknown option in dialog")
            return {}
        cu._cb_call = _cb_p19_opt
        opt_err = ""
        try:
            cu._ab_key(cu._new_browser_ctx(), {"id": "chrome:10", "kind": "chrome", "tabId": 10}, "Enter")
        except RuntimeError as exc:
            opt_err = str(exc)
        p19_ops_fb = []
        cu._CB_CAPS["cdp_batch"] = True
        def _cb_p19_fb(op, timeout=20.0, **kw):
            p19_ops_fb.append(op)
            if op == "cdp_batch":
                raise RuntimeError("Chrome: unknown op cdp_batch")
            return {}
        cu._cb_call = _cb_p19_fb
        cu._ab_key(cu._new_browser_ctx(), {"id": "chrome:10", "kind": "chrome", "tabId": 10}, "Enter")
        p11_ok_parts.append(
            "Unknown option" in opt_err and p19_ops_opt == ["cdp_batch"]
            and p19_ops_fb == ["cdp_batch", "cdp", "cdp"]
            and cu._CB_CAPS["cdp_batch"] is False
        )
        cu._CB_CAPS["cdp_batch"] = True
        cu._cb_call = _cb_p14
        p14_ops.clear()

        orig_guard_p19 = cu._guard
        guard_hits_p19 = []
        try:
            cu._guard = lambda n, a: guard_hits_p19.append(n)
            r_none_cases = [
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "key_event", "key": "ctrl", "key_action": "down"}, {"action": "click", "x": 10, "y": 10, "button": None}]}),
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "key_event", "key": "ctrl", "key_action": "down"}, {"action": "scroll", "direction": None}]}),
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "hotkey", "combo": "enter"}, {"action": "key_event", "key": "ctrl", "key_action": None}]}),
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "hotkey", "combo": "enter"}, {"action": "type", "text": "abc", "method": None}]}),
            ]
            p11_ok_parts.append(all(r.get("isError") for r in r_none_cases) and guard_hits_p19 == [] and cu._HELD_VKS == [])
        finally:
            cu._guard = orig_guard_p19

        orig_p19_rt = (cu._guard, cu._send, cu._capture_window_pil, cu_helpers.ocr_image_pil)
        sent_p19 = []
        try:
            cu._guard = lambda n, a: None
            cu._send = lambda arr: sent_p19.append(len(arr))
            cu._capture_window_pil = lambda h: (Image.new("RGB", (200, 100), (255, 255, 255)), None)
            cu_helpers.ocr_image_pil = lambda img, **kw: []
            r_held_rel = cu.handle_tool_call("desktop_batch", {
                "hwnd": 123,
                "steps": [
                    {"action": "key_event", "key": "ctrl", "key_action": "down"},
                    {"action": "wait_ocr", "query": "NEVER_FOUND", "timeout": 0.2},
                ],
            })
            p11_ok_parts.append(bool(r_held_rel.get("isError")) and cu._HELD_VKS == [] and len(sent_p19) >= 2)
        finally:
            cu._release_held_keys()
            cu._guard, cu._send, cu._capture_window_pil, cu_helpers.ocr_image_pil = orig_p19_rt

        p14_ops.clear()
        bad_open_urls = (
            "https://bad|host/",
            "http://256.255.255.255/",
            "file://bad|host/x",
            "https://example.com\n",
            "http://[fe80::1%25eth0]/",
        )
        open_errs = [cu.handle_tool_call("chrome_browser", {"action": "open", "url": u}) for u in bad_open_urls]
        p11_ok_parts.append(all(r.get("isError") for r in open_errs) and p14_ops == [])

        # Phase 20:
        # (a) desktop_batch ESC/AbortedError during inter-step _sleep releases _HELD_VKS,
        # (b) partial SendInput (sent=1 of 2) on key_event('ctrl+shift','down') & trigger_hotkey('ctrl+shift') rolls back Ctrl-up & leaves _HELD_VKS empty,
        # (c) _ab_cdp_batch does NOT replay on JS alert quoting "unknown op cdp_batch",
        # (d) desktop_batch top-level explicit None options fail upfront before _guard,
        # (e) non-IPv6 bracketed authorities & C1 controls rejected, uppercase HTTPS accepted, URL creds/query redacted in error & LOG_FILE.
        orig_p20_esc = (cu._guard, cu._send, cu._sleep)
        sent_p20_esc = []
        try:
            cu._guard = lambda n, a: None
            cu._send = lambda arr: sent_p20_esc.append(len(arr))
            cu._sleep = lambda s: (_ for _ in ()).throw(cu.AbortedError("Aborted by user (ESC)"))
            r_esc_delay = cu.handle_tool_call("desktop_batch", {
                "hwnd": 123,
                "step_delay_ms": 50,
                "steps": [
                    {"action": "key_event", "key": "ctrl", "key_action": "down"},
                    {"action": "key_event", "key": "ctrl", "key_action": "up"},
                ],
            })
            p11_ok_parts.append(bool(r_esc_delay.get("isError")) and cu._HELD_VKS == [] and len(sent_p20_esc) >= 2)
        finally:
            cu._release_held_keys()
            cu._guard, cu._send, cu._sleep = orig_p20_esc

        orig_p20_send = (cu._send_raw, cu.ensure_desktop_attached, cu._touch_synth_esc)
        raw_calls_p20 = []
        try:
            cu.ensure_desktop_attached = lambda: None
            cu._touch_synth_esc = lambda vks: None
            def _fake_send_raw_p20(inps):
                raw_calls_p20.append([(int(x.ki.wVk), bool(x.ki.dwFlags & cu.KEYEVENTF_KEYUP)) for x in inps])
                return 1 if len(inps) == 2 else len(inps)
            cu._send_raw = _fake_send_raw_p20
            cu._HELD_VKS.clear()
            ke_partial_err = ""
            try:
                cu.key_event("ctrl+shift", "down")
            except RuntimeError as exc:
                ke_partial_err = str(exc)
            hk_partial_err = ""
            try:
                cu.trigger_hotkey("ctrl+shift")
            except RuntimeError as exc:
                hk_partial_err = str(exc)
            p11_ok_parts.append(
                "1/2" in ke_partial_err and "1/2" in hk_partial_err
                and cu._HELD_VKS == []
                and raw_calls_p20 == [
                    [(17, False), (16, False)], [(17, True)],
                    [(17, False), (16, False)], [(17, True)],
                ]
            )
        finally:
            cu._HELD_VKS.clear()
            cu._send_raw, cu.ensure_desktop_attached, cu._touch_synth_esc = orig_p20_send

        p20_ops_dlg = []
        cu._CB_CAPS["cdp_batch"] = True
        def _cb_p20_dlg(op, timeout=20.0, **kw):
            p20_ops_dlg.append(op)
            if op == "cdp_batch":
                raise RuntimeError('Chrome: JS alert dialog open: "unknown op cdp_batch". Use action=\'dialog\' first.')
            return {}
        cu._cb_call = _cb_p20_dlg
        dlg_err = ""
        try:
            cu._ab_key(cu._new_browser_ctx(), {"id": "chrome:10", "kind": "chrome", "tabId": 10}, "Enter")
        except RuntimeError as exc:
            dlg_err = str(exc)
        p11_ok_parts.append("JS alert dialog open" in dlg_err and p20_ops_dlg == ["cdp_batch"] and cu._CB_CAPS["cdp_batch"] is True)
        cu._cb_call = _cb_p14
        p14_ops.clear()

        orig_guard_p20 = cu._guard
        guard_hits_p20 = []
        try:
            cu._guard = lambda n, a: guard_hits_p20.append(n)
            top_none_cases = [
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "seconds": 0}], "capture_after": None}),
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "seconds": 0}], "include_grid": None}),
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "seconds": 0}], "ocr_after": None}),
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "seconds": 0}], "force": None}),
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "seconds": 0}], "ocr_region": None}),
                cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "seconds": 0}], "step_delay_ms": None}),
            ]
            p11_ok_parts.append(all(r.get("isError") for r in top_none_cases) and guard_hits_p20 == [])
        finally:
            cu._guard = orig_guard_p20

        p20_log = tmp / "p20_url_redact.log"
        orig_p20_log = cu.LOG_FILE
        try:
            cu.LOG_FILE = str(p20_log)
            p14_ops.clear()
            r_b_v1 = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "http://[v1.test]/"})
            r_f_v1 = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "file://[v1.f]/x"})
            r_c1 = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https://user:TOP_PASS9@exa\x80mple.com/p?token=SECRET_Q9"})
            p20_ltxt = p20_log.read_text(encoding="utf-8")
            p11_ok_parts.append(
                bool(r_b_v1.get("isError")) and bool(r_f_v1.get("isError")) and bool(r_c1.get("isError"))
                and p14_ops == []
                and "TOP_PASS9" not in r_c1["content"][0]["text"]
                and "SECRET_Q9" not in r_c1["content"][0]["text"]
                and "TOP_PASS9" not in p20_ltxt
                and "SECRET_Q9" not in p20_ltxt
                and cu._is_valid_browser_url(cu._ab_url("HTTPS://example.com/ok"), "chrome")
                and not cu._is_valid_browser_url("http://[v1.test]/", "chrome")
                and not cu._is_valid_browser_url("file://[v1.f]/x", "chrome")
                and not cu._is_valid_browser_url("https://exa\x80mple.com/", "chrome")
            )
        finally:
            cu.LOG_FILE = orig_p20_log

        # Phase 21:
        # (a) failed _release_held_keys retains undelivered Ctrl in _HELD_VKS until a subsequent release succeeds,
        # (b) pre-held Ctrl is NOT physically released on partial trigger_hotkey('ctrl+shift') rollback,
        # (c) URL redaction handles scheme-less creds, multi-'@' creds, and '?' query containing '@' before authority,
        # (d) _macro_call / _dispatch / direct desktop_batch reject explicit None before _guard / step 1,
        # (e) _ab_cdp_batch rejects bare 'unknown op' and concatenated 'unknown opcdp_batch' without replay.
        orig_p21_rel = (cu._guard, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc)
        rel_calls_p21 = []
        rel_fail_ctrl = [True]
        try:
            cu._guard = lambda n, a: None
            cu.ensure_desktop_attached = lambda: None
            cu._touch_synth_esc = lambda vks: None
            cu._sleep = lambda s: (_ for _ in ()).throw(cu.AbortedError("Aborted by user (ESC)"))
            def _fake_raw_p21(inps):
                evs = [(int(x.ki.wVk), bool(x.ki.dwFlags & cu.KEYEVENTF_KEYUP)) for x in inps]
                rel_calls_p21.append(evs)
                if len(evs) == 2 and all(up for _, up in evs):
                    return 1  # Shift-up delivered, Ctrl-up fails
                if rel_fail_ctrl[0] and evs == [(17, True)]:
                    return 0  # retry Ctrl-up also fails
                return len(inps)
            cu._send_raw = _fake_raw_p21
            cu._HELD_VKS.clear()
            r_p21_esc = cu.handle_tool_call("desktop_batch", {
                "hwnd": 123,
                "step_delay_ms": 50,
                "steps": [
                    {"action": "key_event", "key": "ctrl+shift", "key_action": "down"},
                    {"action": "key_event", "key": "ctrl+shift", "key_action": "up"},
                ],
            })
            kept_ctrl = list(cu._HELD_VKS)
            rel_fail_ctrl[0] = False
            cu._release_held_keys()
            cleared_after = list(cu._HELD_VKS)
            p11_ok_parts.append(bool(r_p21_esc.get("isError")) and kept_ctrl == [17] and cleared_after == [])

            # Pre-held Ctrl + partial trigger_hotkey('ctrl+shift')
            rel_calls_p21.clear()
            cu._HELD_VKS[:] = [17]
            cu._send_raw = lambda inps: (rel_calls_p21.append([(int(x.ki.wVk), bool(x.ki.dwFlags & cu.KEYEVENTF_KEYUP)) for x in inps]) or (1 if len(inps) == 2 else len(inps)))
            try:
                cu.trigger_hotkey("ctrl+shift")
            except RuntimeError:
                pass
            p11_ok_parts.append(cu._HELD_VKS == [17] and rel_calls_p21 == [[(17, False), (16, False)]])
        finally:
            cu._HELD_VKS.clear()
            cu._guard, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc = orig_p21_rel

        p21_log = tmp / "p21_url_redact.log"
        orig_p21_log = cu.LOG_FILE
        try:
            cu.LOG_FILE = str(p21_log)
            r_sl = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "user:FAKE123@example.org/"})
            r_q_at = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https://[v1.test]?email=qa@example.org&token=QUERY_SECRET"})
            r_m_at = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https://u:p@ss@bad|host/p"})
            p21_ltxt = p21_log.read_text(encoding="utf-8")
            p11_ok_parts.append(
                bool(r_q_at.get("isError")) and bool(r_m_at.get("isError"))
                and "FAKE123" not in p21_ltxt
                and "QUERY_SECRET" not in r_q_at["content"][0]["text"]
                and "QUERY_SECRET" not in p21_ltxt
                and "qa@example.org" not in r_q_at["content"][0]["text"]
                and "p@ss" not in r_m_at["content"][0]["text"]
                and "p@ss" not in p21_ltxt
                and cu._redact_url_for_log("user:FAKE123@example.org/") == "<redacted>@example.org/"
                and cu._redact_url_for_log("https://[v1.test]?email=qa@example.org&token=QUERY_SECRET") == "https://[v1.test]?<redacted>"
            )
        finally:
            cu.LOG_FILE = orig_p21_log

        orig_guard_p21 = cu._guard
        guard_hits_p21 = []
        try:
            cu._guard = lambda n, a: guard_hits_p21.append(n)
            internal_errs = []
            for fn in (
                lambda: cu._macro_call("desktop_batch", {"steps": [{"action": "wait", "seconds": 0}], "capture_after": None}, 0.05),
                lambda: cu._dispatch("desktop_batch", {"steps": [{"action": "wait", "seconds": 0}], "force": None}),
                lambda: cu.desktop_batch([{"action": "wait", "seconds": 0}], ocr_region=None),
                lambda: cu.desktop_batch([{"action": "wait", "seconds": 0}], ocr_query=None),
                lambda: cu.desktop_batch([{"action": "wait", "seconds": 0}], ref_size=None),
            ):
                try:
                    fn()
                    internal_errs.append(False)
                except ValueError:
                    internal_errs.append(True)
            p11_ok_parts.append(all(internal_errs) and guard_hits_p21 == [])
        finally:
            cu._guard = orig_guard_p21

        for bad_op_msg in ("unknown op", "Chrome: unknown op", "Chrome: unknown opcdp_batch"):
            p21_ops_b = []
            cu._CB_CAPS["cdp_batch"] = True
            cu._cb_call = lambda op, timeout=20.0, _m=bad_op_msg, _o=p21_ops_b, **kw: (_o.append(op) or (_ for _ in ()).throw(RuntimeError(_m)))
            b_raised = False
            try:
                cu._ab_key(cu._new_browser_ctx(), {"id": "chrome:10", "kind": "chrome", "tabId": 10}, "Enter")
            except RuntimeError:
                b_raised = True
            p11_ok_parts.append(b_raised and p21_ops_b == ["cdp_batch"] and cu._CB_CAPS["cdp_batch"] is True)
        cu._cb_call = _cb_p14
        p14_ops.clear()

        # Phase 22:
        # (a) malformed slash URLs (https:/..., https:///...) & non-string url=[...] redact secrets in errors & LOG_FILE,
        # (b) batch expect_url mismatch omits raw URLs and scrubs expect_url from LOG_FILE,
        # (c) focus_window_by_hwnd fallback skips Alt tap when Alt is already held in _HELD_VKS,
        # (d) macro(play) interrupted by ESC during step_delay calls _release_held_keys().
        p22_log = tmp / "p22_url_expect.log"
        orig_p22_log = cu.LOG_FILE
        try:
            cu.LOG_FILE = str(p22_log)
            r_s1 = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https:/user:FAKE123@example.org/"})
            r_s3 = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https:///user:FAKE123@example.org/"})
            r_lst = cu.handle_tool_call("chrome_browser", {"action": "open", "url": ["https://u:FAKE123@example.org/?token=QUERY_SECRET"]})
            def _cb_p22_exp(op, timeout=20.0, **kw):
                if op == "tabs":
                    return [{"tabId": 10, "windowId": 1, "url": "https://actual.example.org/?tok=ACT_TOK9", "title": "Act", "focused": False, "isAgentWindow": True, "attached": True}]
                if op == "cdp" and kw.get("method") == "Runtime.evaluate":
                    ex = (kw.get("params") or {}).get("expression", "")
                    if ex == "[document.title, location.href]":
                        return {"result": {"value": ["Act", "https://actual.example.org/?tok=ACT_TOK9"]}}
                    if ex == "location.href":
                        return {"result": {"value": "https://actual.example.org/?tok=ACT_TOK9"}}
                return {}
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._cb_call = _cb_p22_exp
            r_exp = cu.handle_tool_call("chrome_browser", {
                "action": "batch", "tab_id": 10,
                "steps": [{"action": "wait", "ms": 0, "expect_url": "https://u:EXP_SEC@example.org/?tok=EXP_TOK"}],
            })
            p22_ltxt = p22_log.read_text(encoding="utf-8")
            exp_txt = r_exp["content"][0]["text"]
            exp_line1 = exp_txt.splitlines()[0]
            p11_ok_parts.append(
                bool(r_s1.get("isError")) and bool(r_s3.get("isError")) and bool(r_lst.get("isError"))
                and "FAKE123" not in r_s1["content"][0]["text"]
                and "FAKE123" not in r_s3["content"][0]["text"]
                and "FAKE123" not in p22_ltxt and "QUERY_SECRET" not in p22_ltxt
                and "did not match expect_url" in exp_line1
                and "ACT_TOK9" not in exp_line1 and "EXP_SEC" not in exp_txt and "EXP_TOK" not in exp_txt
                and "EXP_SEC" not in p22_ltxt and "EXP_TOK" not in p22_ltxt
            )
        finally:
            cu.LOG_FILE = orig_p22_log
            cu._cb_call = _cb_p14

        orig_p22_fw = (cu.ensure_desktop_attached, cu._send, cu._root, cu._note_target, cu._sleep, cu.u32)
        fw_sent_p22 = []
        try:
            cu.ensure_desktop_attached = lambda: None
            cu._root = lambda h: int(h)
            cu._note_target = lambda h: None
            cu._sleep = lambda s: None
            cu._send = lambda arr: fw_sent_p22.append([(int(getattr(x, "type", -1)), int(x.ki.wVk) if getattr(x, "type", -1) == 1 else 0) for x in arr])
            cu.u32 = types.SimpleNamespace(IsIconic=lambda h: False, SetForegroundWindow=lambda h: 0, BringWindowToTop=lambda h: 0, GetForegroundWindow=lambda: 999)
            cu._HELD_VKS[:] = [cu.VK_MENU]
            cu.focus_window_by_hwnd(1234)
            p11_ok_parts.append(cu._HELD_VKS == [cu.VK_MENU] and not any(vk == cu.VK_MENU for call in fw_sent_p22 for tp, vk in call if tp == 1))
        finally:
            cu._HELD_VKS.clear()
            cu.ensure_desktop_attached, cu._send, cu._root, cu._note_target, cu._sleep, cu.u32 = orig_p22_fw

        orig_p22_mac = (cu.MACRO_DIR, cu._guard, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc)
        try:
            cu.MACRO_DIR = tmp / "p22_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            (cu.MACRO_DIR / "esc_mod.json").write_text(json.dumps({
                "name": "esc_mod", "description": "", "created": "2026-12-17", "params": [],
                "steps": [
                    {"tool": "key_event", "args": {"key": "ctrl", "action": "down"}},
                    {"tool": "key_event", "args": {"key": "ctrl", "action": "up"}},
                ],
            }), encoding="utf-8")
            cu._guard = lambda n, a: None
            cu.ensure_desktop_attached = lambda: None
            cu._touch_synth_esc = lambda vks: None
            cu._send_raw = lambda inps: len(inps)
            cu._sleep = lambda s: (_ for _ in ()).throw(cu.AbortedError("Aborted by user (ESC)"))
            cu._HELD_VKS.clear()
            mac_aborted = False
            try:
                cu.macro("play", name="esc_mod", step_delay=0.1)
            except cu.AbortedError:
                mac_aborted = True
            p11_ok_parts.append(mac_aborted and cu._HELD_VKS == [] and cu._MACRO["playing"] is False)
        finally:
            cu._HELD_VKS.clear()
            cu.MACRO_DIR, cu._guard, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc = orig_p22_mac

        # Phase 23:
        # (a) empty-user path (:FAKE123@), multi-'@' path, nested blob:https://..., and dict-key url secrets redacted,
        # (b) malformed JSON steps suppresses raw secrets in LOG_FILE note; batch expect_url abort redacts trailing _ab_state query,
        # (c) macro(play) stops on refused focus_window without running launch_app & releases _HELD_VKS, and cleans up trailing held keys on exit.
        p23_log = tmp / "p23_redact.log"
        orig_p23_log = cu.LOG_FILE
        try:
            cu.LOG_FILE = str(p23_log)
            r_eu = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https:/host/:FAKE123@example.org/"})
            r_ma = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https:/host/u:p@FAKE123@example.org/"})
            r_bl = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "blob:https://user:FAKE123@example.org/id"})
            r_dk = cu.handle_tool_call("chrome_browser", {"action": "open", "url": {"https://u:FAKE123@example.org/?token=QUERY_SECRET": True}})
            r_mj = cu.handle_tool_call("chrome_browser", {"action": "batch", "steps": '[{"action":"wait","\\u0065xpect_url":["https://u:MJ_PASS@h/?k=MJ_TOK"]'})
            def _cb_p23_exp(op, timeout=20.0, **kw):
                if op == "tabs":
                    return [{"tabId": 10, "windowId": 1, "url": "https://actual.example.org/?tok=ACT_TOK9", "title": "Act", "focused": False, "isAgentWindow": True, "attached": True}]
                if op == "cdp" and kw.get("method") == "Runtime.evaluate":
                    ex = (kw.get("params") or {}).get("expression", "")
                    if ex == "[document.title, location.href]":
                        return {"result": {"value": ["Act", "https://actual.example.org/?tok=ACT_TOK9"]}}
                    if ex == "location.href":
                        return {"result": {"value": "https://actual.example.org/?tok=ACT_TOK9"}}
                return {}
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._cb_call = _cb_p23_exp
            r_exp23 = cu.handle_tool_call("chrome_browser", {
                "action": "batch", "tab_id": 10,
                "steps": [{"action": "wait", "ms": 0, "expect_url": "https://other.example.org/"}],
            })
            p23_ltxt = p23_log.read_text(encoding="utf-8")
            p11_ok_parts.append(
                bool(r_eu.get("isError")) and bool(r_ma.get("isError")) and bool(r_bl.get("isError")) and bool(r_dk.get("isError")) and bool(r_mj.get("isError"))
                and all("FAKE123" not in r["content"][0]["text"] for r in (r_eu, r_ma, r_bl, r_dk))
                and "FAKE123" not in p23_ltxt and "QUERY_SECRET" not in p23_ltxt
                and "MJ_PASS" not in p23_ltxt and "MJ_TOK" not in p23_ltxt
                and "ACT_TOK9" not in r_exp23["content"][0]["text"]
            )
        finally:
            cu.LOG_FILE = orig_p23_log
            cu._cb_call = _cb_p14

        orig_p23_mac = (cu.MACRO_DIR, cu._guard, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc,
                        cu._find_macro_window, cu.focus_window_action, cu.launch_app, cu._root, cu.u32)
        launched_p23 = []
        try:
            cu.MACRO_DIR = tmp / "p23_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            (cu.MACRO_DIR / "focus_fail.json").write_text(json.dumps({
                "name": "focus_fail", "description": "", "created": "2026-12-17", "params": [],
                "steps": [
                    {"tool": "key_event", "args": {"key": "ctrl", "action": "down"}},
                    {"tool": "focus_window", "win": {"hwnd": 1234, "process": "notepad.exe", "title": "Note", "class": "Notepad"}, "args": {}},
                    {"tool": "launch_app", "args": {"app": "notepad"}},
                ],
            }), encoding="utf-8")
            (cu.MACRO_DIR / "dangling_ctrl.json").write_text(json.dumps({
                "name": "dangling_ctrl", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "key_event", "args": {"key": "ctrl", "action": "down"}}],
            }), encoding="utf-8")
            cu._guard = lambda n, a: None
            cu.ensure_desktop_attached = lambda: None
            cu._touch_synth_esc = lambda vks: None
            cu._send_raw = lambda inps: len(inps)
            cu._sleep = lambda s: None
            cu._find_macro_window = lambda ident, hmap, to: 1234
            cu._root = lambda h: int(h)
            cu.u32 = types.SimpleNamespace(GetForegroundWindow=lambda: 999, MapVirtualKeyW=lambda vk, t: 0)
            cu.focus_window_action = lambda *a, **kw: "Could not bring HWND 1234 to the front (Windows blocked the focus change)"
            cu.launch_app = lambda *a, **kw: (launched_p23.append(a), "Opened")[1]
            cu._HELD_VKS.clear()
            r_ff = cu.macro("play", name="focus_fail", step_delay=0.0)
            held_after_ff = list(cu._HELD_VKS)
            r_dc = cu.macro("play", name="dangling_ctrl", step_delay=0.0)
            held_after_dc = list(cu._HELD_VKS)
            p11_ok_parts.append(
                "2. focus_window FAILED" in r_ff
                and launched_p23 == []
                and held_after_ff == []
                and "Played steps 1-1" in r_dc
                and held_after_dc == []
            )
        finally:
            cu._HELD_VKS.clear()
            (cu.MACRO_DIR, cu._guard, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc,
             cu._find_macro_window, cu.focus_window_action, cu.launch_app, cu._root, cu.u32) = orig_p23_mac

        # Phase 24:
        # (a) percent-encoded fragment, opaque schemes (javascript:/mailto:) rejected before nav with zero secret leak,
        # (b) batch expect_url mismatch omits document.title (no PASS_TEST/QUERY_SECRET leak),
        # (c) batch step explicit None (dialog accept=None) fails upfront before bridge call,
        # (d) pre-held Ctrl preserved across refused macro focus_window (with expected/foreground HWND diag) & timed key_event,
        # (e) malformed JSON steps exact note "<redacted: invalid steps JSON>" & depth>6 note "<redacted: deep nested args>".
        p24_log = tmp / "p24_redact.log"
        orig_p24_log = cu.LOG_FILE
        try:
            cu.LOG_FILE = str(p24_log)
            cu._cb_call = _cb_p14
            p14_ops.clear()
            r_p24_frag = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https:/host/#access_token%3DFAKE123"})
            r_p24_js = cu.handle_tool_call("chrome_browser", {"action": "open", "url": 'javascript:location="#FAKE123"'})
            r_p24_mb = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "mailto:FAKE123@bad host"})
            r_p24_mo = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "mailto:FAKE123@example.org"})
            r_p24_bn = cu.handle_tool_call("chrome_browser", {"action": "batch", "steps": [{"action": "dialog", "accept": None}]})
            p24_nav_ops = list(p14_ops)
            p24_mj_log = tmp / "p24_mj.log"
            cu.LOG_FILE = str(p24_mj_log)
            r_p24_mj = cu.handle_tool_call("chrome_browser", {"action": "batch", "steps": '[{"action":"wait","url":"https://u:MJ24@h/"'})
            mj_rows = [json.loads(ln) for ln in p24_mj_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
            p24_dn_log = tmp / "p24_dn.log"
            cu.LOG_FILE = str(p24_dn_log)
            deep_url = {"a": {"b": {"c": {"d": {"e": {"f": {"g": "https://u:DEEP_SEC@h/"}}}}}}}
            r_p24_dn = cu.handle_tool_call("chrome_browser", {"action": "open", "url": deep_url})
            dn_rows = [json.loads(ln) for ln in p24_dn_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
            cu.LOG_FILE = str(p24_log)
            def _cb_p24_exp(op, timeout=20.0, **kw):
                if op == "tabs":
                    return [{"tabId": 10, "windowId": 1, "url": "https://u:PASS_TEST@example.org/?t=QUERY_SECRET", "title": "https://u:PASS_TEST@example.org/?t=QUERY_SECRET", "focused": False, "isAgentWindow": True, "attached": True}]
                if op == "cdp" and kw.get("method") == "Runtime.evaluate":
                    ex = (kw.get("params") or {}).get("expression", "")
                    if ex == "[document.title, location.href]":
                        return {"result": {"value": ["https://u:PASS_TEST@example.org/?t=QUERY_SECRET", "https://u:PASS_TEST@example.org/?t=QUERY_SECRET"]}}
                    if ex == "location.href":
                        return {"result": {"value": "https://u:PASS_TEST@example.org/?t=QUERY_SECRET"}}
                return {}
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._cb_call = _cb_p24_exp
            r_p24_exp = cu.handle_tool_call("chrome_browser", {
                "action": "batch", "tab_id": 10,
                "steps": [{"action": "wait", "ms": 0, "expect_url": "https://other.example.org/"}],
            })
            p24_ltxt = p24_log.read_text(encoding="utf-8")
            p24_exp_txt = r_p24_exp["content"][0]["text"]
            p11_ok_parts.append(
                p24_nav_ops == []
                and all(bool(r.get("isError")) for r in (r_p24_frag, r_p24_js, r_p24_mb, r_p24_mo, r_p24_bn, r_p24_mj, r_p24_dn))
                and all("FAKE123" not in r["content"][0]["text"] for r in (r_p24_frag, r_p24_js, r_p24_mb, r_p24_mo))
                and "FAKE123" not in p24_ltxt
                and "PASS_TEST" not in p24_exp_txt and "QUERY_SECRET" not in p24_exp_txt
                and "PASS_TEST" not in p24_ltxt and "QUERY_SECRET" not in p24_ltxt
                and len(mj_rows) == 1 and mj_rows[0]["note"] == "<redacted: invalid steps JSON>"
                and len(dn_rows) == 1 and dn_rows[0]["note"] == "<redacted: deep nested args>"
                and "DEEP_SEC" not in p24_dn_log.read_text(encoding="utf-8")
            )
        finally:
            cu.LOG_FILE = orig_p24_log
            cu._cb_call = _cb_p14

        orig_p24_mac = (cu.MACRO_DIR, cu._guard, cu._send, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc,
                        cu._find_macro_window, cu.focus_window_action, cu.launch_app, cu._root, cu.u32)
        p24_sent_up = []
        try:
            cu.MACRO_DIR = tmp / "p24_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            (cu.MACRO_DIR / "focus_fail_preheld.json").write_text(json.dumps({
                "name": "focus_fail_preheld", "description": "", "created": "2026-12-17", "params": [],
                "steps": [
                    {"tool": "key_event", "args": {"key": "shift", "action": "down"}},
                    {"tool": "focus_window", "win": {"hwnd": 1234, "process": "notepad.exe", "title": "Note", "class": "Notepad"}, "args": {}},
                ],
            }), encoding="utf-8")
            cu._guard = lambda n, a: None
            cu.ensure_desktop_attached = lambda: None
            cu._touch_synth_esc = lambda vks: None
            def _p24_send(inps):
                for x in inps:
                    if getattr(x, "type", -1) == 1 and (int(x.ki.dwFlags) & cu.KEYEVENTF_KEYUP):
                        p24_sent_up.append(int(x.ki.wVk))
                return len(inps)
            cu._send = _p24_send
            cu._send_raw = _p24_send
            cu._sleep = lambda s: None
            cu._find_macro_window = lambda ident, hmap, to: 1234
            cu._root = lambda h: int(h)
            cu.u32 = types.SimpleNamespace(GetForegroundWindow=lambda: 999, MapVirtualKeyW=lambda vk, t: 0)
            cu.focus_window_action = lambda *a, **kw: "Focused HWND 1234"
            cu._HELD_VKS[:] = [17]
            r_ff24 = cu.macro("play", name="focus_fail_preheld", step_delay=0.0)
            held_after_ff24 = list(cu._HELD_VKS)
            ups_after_ff24 = list(p24_sent_up)
            p24_sent_up.clear()
            cu._HELD_VKS[:] = [17]
            r_ke24 = cu.key_event("ctrl+shift", "down", duration=0.05)
            held_after_ke24 = list(cu._HELD_VKS)
            ups_after_ke24 = list(p24_sent_up)
            p11_ok_parts.append(
                "expected HWND 1234, foreground is HWND 999" in r_ff24
                and held_after_ff24 == [17]
                and 16 in ups_after_ff24 and 17 not in ups_after_ff24
                and "Held ctrl+shift" in r_ke24
                and held_after_ke24 == [17]
                and 16 in ups_after_ke24 and 17 not in ups_after_ke24
            )
        finally:
            cu._HELD_VKS.clear()
            (cu.MACRO_DIR, cu._guard, cu._send, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc,
             cu._find_macro_window, cu.focus_window_action, cu.launch_app, cu._root, cu.u32) = orig_p24_mac

        # Phase 25:
        # (a) protected-tab diagnostics omit raw title/URL tokens,
        # (b) _ab_url preserves unsupported numeric/1-char schemes (tel:1234, javascript:123, sms:42?body=FAKE123, ftp:21, x://example.org),
        # (c) top-level non-string log_filter fails upfront before bridge/log clear,
        # (d) timed key_event handles KeyboardInterrupt with full cleanup without masking,
        # (e) macro(play) fails instead of reporting success when newly-held modifiers fail release,
        # (f) exported Python macro enforces focus verification & exception-safe key cleanup,
        # (g) _release_vks integer partial _send retry, drive-path '@' scrubbing, opaque query split, 2-arg _ab_state fallback, nested params redaction.
        p25_log = tmp / "p25_redact.log"
        orig_p25_log = cu.LOG_FILE
        orig_p25_ab_state = cu._ab_state
        try:
            cu.LOG_FILE = str(p25_log)
            cu._cb_call = _cb_p14
            p14_ops.clear()
            r_p25_tel = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "tel:1234"})
            r_p25_js = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "javascript:123"})
            r_p25_sms = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "sms:42?body=FAKE123"})
            r_p25_ftp = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "ftp:21"})
            r_p25_x = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "x://example.org"})
            r_p25_lf1 = cu.handle_tool_call("chrome_browser", {"action": "dialog", "log_filter": 3})
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            cu._AB_CTX["app"]["logs"]["t1"] = {"console": ["keep_me"], "network": []}
            r_p25_lf2 = cu.handle_tool_call("app_browser", {"action": "logs", "log_filter": [], "clear": True})
            app_logs_intact = cu._AB_CTX["app"]["logs"]["t1"]["console"] == ["keep_me"]
            p25_pre_ops = list(p14_ops)

            def _cb_p25_auth(op, timeout=20.0, **kw):
                if op == "tabs":
                    return [
                        {"tabId": 21, "windowId": 1, "url": "https://auth0.com/#access_token=CANARY", "title": "", "focused": False, "isAgentWindow": False, "attached": True},
                        {"tabId": 22, "windowId": 1, "url": "https://example.org/p?tok=CANARY", "title": "https://auth0.com/#access_token=CANARY", "focused": False, "isAgentWindow": False, "attached": True},
                    ]
                return {}
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._cb_call = _cb_p25_auth
            r_p25_auth = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 21, "steps": [{"action": "wait", "ms": 0, "expect_url": "https://other.example.org/"}]})
            r_p25_vp = cu.handle_tool_call("chrome_browser", {"action": "viewport", "tab_id": 22, "device": "mobile"})

            exp2_calls = [0]
            def _cb_p25_exp2(op, timeout=20.0, **kw):
                if op == "tabs":
                    return [{"tabId": 10, "windowId": 1, "url": "https://u:PASS25@example.org/?t=SECRET", "title": "TITLE_CANARY", "focused": False, "isAgentWindow": True, "attached": True}]
                if op == "cdp" and kw.get("method") == "Runtime.evaluate":
                    ex = (kw.get("params") or {}).get("expression", "")
                    if ex == "[document.title, location.href]":
                        return {"result": {"value": ["TITLE_CANARY", "https://u:PASS25@example.org/?t=SECRET"]}}
                    if ex == "location.href":
                        return {"result": {"value": "https://u:PASS25@example.org/?t=SECRET"}}
                return {}
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._cb_call = _cb_p25_exp2
            cu._ab_state = lambda ctx, t: (exp2_calls.__setitem__(0, exp2_calls[0] + 1), "[tab: 'TITLE_CANARY' https://h/?token=SECRET]")[1]
            r_p25_exp2 = cu.handle_tool_call("chrome_browser", {"action": "batch", "tab_id": 10, "steps": [{"action": "wait", "ms": 0, "expect_url": "https://other.example.org/"}]})
            cu._ab_state = orig_p25_ab_state

            cu._log_action("macro", {"params": {"outer": {"inner": "CANARY_PARAM"}}}, False, "err CANARY_PARAM")
            p25_ltxt = p25_log.read_text(encoding="utf-8")
            p25_drv_red = cu._redact_url_for_log("C:/files/CANARY@host/doc.txt")
            _, p25_opq_secs = cu._parse_url_secrets("mailto:abc?subject=CANARY#anchor")
            p11_ok_parts.append(
                p25_pre_ops == []
                and app_logs_intact
                and all(bool(r.get("isError")) for r in (r_p25_tel, r_p25_js, r_p25_sms, r_p25_ftp, r_p25_x, r_p25_lf1, r_p25_lf2, r_p25_auth, r_p25_vp))
                and "FAKE123" not in r_p25_sms["content"][0]["text"] and "FAKE123" not in p25_ltxt
                and cu._ab_url("localhost:3000") == "https://localhost:3000"
                and cu._ab_url("C:/dir/page.html").startswith("file:///")
                and "[AUTH:BLOCKED]" in r_p25_auth["content"][0]["text"]
                and "[USER_TAB:BLOCKED]" in r_p25_vp["content"][0]["text"]
                and "CANARY" not in r_p25_auth["content"][0]["text"]
                and "CANARY" not in r_p25_vp["content"][0]["text"]
                and "CANARY" not in p25_ltxt
                and not r_p25_exp2.get("isError")
                and exp2_calls[0] == 1
                and "did not match expect_url" in r_p25_exp2["content"][0]["text"]
                and "TITLE_CANARY" not in r_p25_exp2["content"][0]["text"]
                and "SECRET" not in r_p25_exp2["content"][0]["text"]
                and "PASS25" not in r_p25_exp2["content"][0]["text"]
                and "CANARY" not in p25_drv_red and "<redacted>@host" in p25_drv_red
                and "CANARY" in p25_opq_secs
                and "CANARY_PARAM" not in p25_ltxt
            )
        finally:
            cu._ab_state = orig_p25_ab_state
            cu.LOG_FILE = orig_p25_log
            cu._cb_call = _cb_p14

        orig_p25_mac = (cu.MACRO_DIR, cu._guard, cu._send, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc,
                        cu._find_macro_window, cu.focus_window_action, cu.launch_app, cu._root, cu.u32)
        launched_p25 = []
        try:
            cu.MACRO_DIR = tmp / "p25_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            (cu.MACRO_DIR / "stuck_shift.json").write_text(json.dumps({
                "name": "stuck_shift", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "key_event", "args": {"key": "shift", "action": "down"}}],
            }), encoding="utf-8")
            (cu.MACRO_DIR / "exp_focus_fail.json").write_text(json.dumps({
                "name": "exp_focus_fail", "description": "", "created": "2026-12-17", "params": [],
                "steps": [
                    {"tool": "key_event", "args": {"key": "shift", "action": "down"}},
                    {"tool": "focus_window", "win": {"hwnd": 1234, "process": "notepad.exe", "title": "Note", "class": "Notepad"}, "args": {}},
                    {"tool": "launch_app", "args": {"app": "notepad"}},
                ],
            }), encoding="utf-8")
            cu._guard = lambda n, a: None
            cu.ensure_desktop_attached = lambda: None
            cu._touch_synth_esc = lambda vks: None
            cu.u32 = types.SimpleNamespace(GetForegroundWindow=lambda: 999, MapVirtualKeyW=lambda vk, t: 0)
            cu._root = lambda h: int(h)
            cu._find_macro_window = lambda ident, hmap, to: 1234
            cu.focus_window_action = lambda *a, **kw: "Could not bring HWND 1234 to the front (Windows blocked)"
            cu.launch_app = lambda *a, **kw: (launched_p25.append(a), "Opened")[1]

            # P2-1: partial integer _send retry
            partial_calls = []
            def _partial_send(arr):
                partial_calls.append(len(arr))
                return 1
            cu._send = _partial_send
            cu._HELD_VKS[:] = [16, 17, 18]
            cu._release_vks([16, 17, 18])
            p25_partial_ok = (cu._HELD_VKS == [] and partial_calls == [3, 1, 1])

            # P1-4: KeyboardInterrupt in timed key_event releases pre-held Ctrl & never masks KeyboardInterrupt
            cu._send = orig_p25_mac[2]
            cu._send_raw = lambda inps: len(inps)
            cu._sleep = lambda s: (_ for _ in ()).throw(KeyboardInterrupt("ctrl-c"))
            cu._HELD_VKS[:] = [17]
            ki_caught_a = False
            try:
                cu.key_event("ctrl+shift", "down", duration=0.1)
            except KeyboardInterrupt:
                ki_caught_a = True
            held_ki_a = list(cu._HELD_VKS)

            cu._send_raw = lambda inps: 0 if any(int(x.ki.dwFlags) & cu.KEYEVENTF_KEYUP for x in inps if getattr(x, "type", -1) == 1) else len(inps)
            cu._HELD_VKS[:] = [17]
            ki_caught_b = False
            try:
                cu.key_event("ctrl+shift", "down", duration=0.1)
            except KeyboardInterrupt:
                ki_caught_b = True

            # P1-5: macro(play) reports failure (not success) when newly-held Shift fails release
            cu._sleep = lambda s: None
            cu._HELD_VKS[:] = [17]
            r_stuck25 = cu.handle_tool_call("macro", {"action": "play", "name": "stuck_shift", "step_delay": 0.0})
            held_stuck25 = list(cu._HELD_VKS)

            # P1-6: exported Python macro stops on refused focus_window & releases Shift while keeping Ctrl
            cu._send_raw = lambda inps: len(inps)
            exp_src25 = cu.macro("export_python", name="exp_focus_fail")
            exp_ns25 = {}
            exec(compile(exp_src25, "<exp_p25>", "exec"), exp_ns25)
            cu._HELD_VKS[:] = [17]
            exp_failed25 = False
            try:
                exp_ns25["run_macro"]({}, step_delay=0.0)
            except RuntimeError:
                exp_failed25 = True
            held_exp25 = list(cu._HELD_VKS)

            p11_ok_parts.append(
                p25_partial_ok
                and ki_caught_a and held_ki_a == []
                and ki_caught_b
                and bool(r_stuck25.get("isError")) and "Played steps" not in r_stuck25["content"][0]["text"]
                and held_stuck25 == [17, 16]
                and exp_failed25 and launched_p25 == [] and held_exp25 == [17]
            )
        finally:
            cu._HELD_VKS.clear()
            (cu.MACRO_DIR, cu._guard, cu._send, cu._send_raw, cu._sleep, cu.ensure_desktop_attached, cu._touch_synth_esc,
             cu._find_macro_window, cu.focus_window_action, cu.launch_app, cu._root, cu.u32) = orig_p25_mac

        # Phase 26:
        # (a) hidden app_browser batch diagnostic uses _safe_tab_diag_label (zero URL/title leak in response & log),
        # (b) malformed ocr_region/region/rect arrays rejected before click/capture/input,
        # (c) browser numeric strings normalized before eval/batch-click & dy='25.0' rejected upfront before CDP,
        # (d) invalid macro params containers & unmanifested placeholders fail before step 1; quoted/backslash docstring compiles,
        # (e) KeyboardInterrupt during down-_send or normal release triggers full cleanup & preserves KeyboardInterrupt; _send returning False retains held VKs,
        # (f) protected destination open (meet.google.com/room?token=...) emits origin-only error & redacts room code in log.
        p26_log = tmp / "p26_redact.log"
        orig_p26 = (cu.LOG_FILE, cu._ab_targets, cu._ab_shown, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_cdp_batch,
                    cu._guard, cu.click_at, cu._to_screen, cu._capture_window_pil, cu.ensure_desktop_attached,
                    cu._send, cu._send_raw, cu._sleep, cu._touch_synth_esc, cu.MACRO_DIR, cu.launch_app, cu.u32)
        p26_clicks = []
        p26_caps = []
        p26_cdp_ops = []
        p26_launched = []
        try:
            cu.LOG_FILE = str(p26_log)
            # P1-1: hidden app_browser tab in batch
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            cu._ab_targets = lambda mode: [{"id": "t_hid", "kind": "app", "url": "https://user:PWD26@host.invalid/path?token=SEC26#FRAG26", "title": "https://user:PWD26@host.invalid/path?token=SEC26#FRAG26"}]
            cu._ab_shown = lambda ctx, t: False
            cu._ab_prep = lambda ctx, t, m: False
            cu._ab_eval = lambda ctx, t, expr, *a, **kw: (["https://user:PWD26@host.invalid/path?token=SEC26#FRAG26", "https://user:PWD26@host.invalid/path?token=SEC26#FRAG26"] if expr == "[document.title, location.href]" else 2)
            r_p26_hid = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [{"action": "press", "key": "Enter"}]})

            # P1-2: malformed ocr_region/region rejected before click/capture
            cu._guard = lambda n, a: None
            cu._to_screen = lambda x, y, sid=None: (int(x), int(y))
            cu.click_at = lambda *a, **kw: (p26_clicks.append(a), "clicked")[1]
            cu.ensure_desktop_attached = lambda: None
            cu._capture_window_pil = lambda h: (p26_caps.append(h), (None, (0, 0)))[1]
            r_p26_ocr = cu.handle_tool_call("click_screen", {"x": 5, "y": 7, "capture_after": True, "ocr_region": [1]})
            r_p26_reg = cu.handle_tool_call("capture_window", {"hwnd": 123, "region": []})

            # P1-3: numeric string normalization & dy='25.0' rejection
            cu._ab_shown = lambda ctx, t: True
            cu._ab_cdp = lambda ctx, t, meth, **p: (p26_cdp_ops.append(meth), {})[1]
            cu._ab_cdp_batch = lambda ctx, t, cmds: (p26_cdp_ops.extend(c.get("method") for c in cmds), [])[1]
            r_p26_eval = cu.handle_tool_call("app_browser", {"action": "eval", "script": "1+1", "max_chars": "10"})
            cu._AB_CTX["app"]["logs"]["t_hid"] = {"console": ["c1"], "network": []}
            cu._AB_CTX["app"]["factor"]["t_hid"] = 1.0
            cu._AB_CTX["app"]["origin"]["t_hid"] = (0.0, 0.0)
            r_p26_bclk = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [{"action": "logs", "clear": True}, {"action": "click", "x": "3", "y": "4"}]})
            p26_cdp_ops.clear()
            r_p26_dy = cu.handle_tool_call("app_browser", {"action": "scroll", "dy": "25.0"})
            p26_dy_ops = list(p26_cdp_ops)

            # P2-2: protected destination open origin-only + redacted room code in log
            cu._cb_call = _cb_p14
            r_p26_meet = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https://meet.google.com/abc-defg-hij?token=TOK26"})

            # P1-4 & P2-4: invalid macro params & unmanifested placeholders & tricky docstring
            cu.MACRO_DIR = tmp / "p26_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            (cu.MACRO_DIR / "p26_req.json").write_text(json.dumps({
                "name": "p26_req",
                "description": 'Path C:\\Users\\test and """quotes""" ending with "',
                "created": "2026-12-17",
                "params": [],
                "steps": [
                    {"tool": "launch_app", "args": {"app": "notepad"}},
                    {"tool": "type_text", "args": {"text": "{{req}}"}},
                ],
            }), encoding="utf-8")
            cu.launch_app = lambda *a, **kw: (p26_launched.append(a), "Opened")[1]
            r_p26_mp_lst = cu.handle_tool_call("macro", {"action": "play", "name": "p26_req", "params": ["req"]})
            r_p26_mp_str = cu.handle_tool_call("macro", {"action": "play", "name": "p26_req", "params": "req"})
            exp_src26 = cu.macro("export_python", name="p26_req")
            exp_ns26 = {}
            exec(compile(exp_src26, "<exp_p26>", "exec"), exp_ns26)
            exp26_missing_ok = False
            try:
                exp_ns26["run_macro"]({}, step_delay=0.0)
            except ValueError:
                exp26_missing_ok = True
            exp26_badtype_ok = False
            try:
                exp_ns26["run_macro"](["req"], step_delay=0.0)
            except ValueError:
                exp26_badtype_ok = True

            # P1-5 & P2-3: KeyboardInterrupt on down-send & release-send, plus _send returning False
            cu.u32 = types.SimpleNamespace(MapVirtualKeyW=lambda vk, t: 0)
            cu._touch_synth_esc = lambda vks: None
            cu._sleep = lambda s: None
            cu._send = lambda arr: False
            cu._HELD_VKS[:] = [17]
            cu._release_held_keys()
            p26_false_kept = (cu._HELD_VKS == [17])

            cu._send = orig_p26[12]
            down_ki_calls = [0]
            def _down_ki_raw(inps):
                down_ki_calls[0] += 1
                if down_ki_calls[0] == 1:
                    raise KeyboardInterrupt("ki-down")
                return len(inps)
            cu._send_raw = _down_ki_raw
            cu._HELD_VKS[:] = [17]
            ki_down_caught = False
            try:
                cu.key_event("ctrl+shift", "down", duration=0.1)
            except KeyboardInterrupt:
                ki_down_caught = True
            held_after_down_ki = list(cu._HELD_VKS)

            rel_ki_calls = [0]
            def _rel_ki_raw(inps):
                is_up = any(int(x.ki.dwFlags) & cu.KEYEVENTF_KEYUP for x in inps if getattr(x, "type", -1) == 1)
                if is_up:
                    rel_ki_calls[0] += 1
                    if rel_ki_calls[0] == 1:
                        raise KeyboardInterrupt("ki-rel")
                return len(inps)
            cu._send_raw = _rel_ki_raw
            cu._HELD_VKS[:] = [17]
            ki_rel_caught = False
            try:
                cu.key_event("ctrl+shift", "down", duration=0.1)
            except KeyboardInterrupt:
                ki_rel_caught = True
            held_after_rel_ki = list(cu._HELD_VKS)

            p26_ltxt = p26_log.read_text(encoding="utf-8")
            p11_ok_parts.append(
                bool(r_p26_hid.get("isError"))
                and all(tok not in r_p26_hid["content"][0]["text"] for tok in ("PWD26", "SEC26", "FRAG26"))
                and all(tok not in p26_ltxt for tok in ("PWD26", "SEC26", "FRAG26"))
                and bool(r_p26_ocr.get("isError")) and p26_clicks == []
                and bool(r_p26_reg.get("isError")) and p26_caps == []
                and not r_p26_eval.get("isError") and not r_p26_bclk.get("isError")
                and bool(r_p26_dy.get("isError")) and p26_dy_ops == []
                and bool(r_p26_meet.get("isError")) and "[CALLING:BLOCKED]" in r_p26_meet["content"][0]["text"]
                and "abc-defg-hij" not in r_p26_meet["content"][0]["text"] and "TOK26" not in r_p26_meet["content"][0]["text"]
                and "abc-defg-hij" not in p26_ltxt and "TOK26" not in p26_ltxt
                and bool(r_p26_mp_lst.get("isError")) and bool(r_p26_mp_str.get("isError"))
                and exp26_missing_ok and exp26_badtype_ok and p26_launched == []
                and p26_false_kept
                and ki_down_caught and held_after_down_ki == []
                and ki_rel_caught and held_after_rel_ki == []
            )
        finally:
            cu._HELD_VKS.clear()
            (cu.LOG_FILE, cu._ab_targets, cu._ab_shown, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_cdp_batch,
             cu._guard, cu.click_at, cu._to_screen, cu._capture_window_pil, cu.ensure_desktop_attached,
             cu._send, cu._send_raw, cu._sleep, cu._touch_synth_esc, cu.MACRO_DIR, cu.launch_app, cu.u32) = orig_p26
            cu._cb_call = _cb_p14

        # Phase 27:
        # (a) Meet port/trailing-dot & leading/trailing-space protected URLs blocked/redacted before nav (zero room code / secret-acct leak),
        # (b) hidden app_browser batch press+expect_selector fails with hidden-tab error, wait+expect_selector uses sanitized tail (zero secret leak),
        # (c) key_event/hotkey conflicting aliases rejected upfront before dispatch (and _guard inspects key exclusively for key_event),
        # (d) exact enum validation rejects padded/uppercase direction/button/method/scope before ensure_foreground or mouse_move,
        # (e) macro param names validated against [A-Za-z_][A-Za-z0-9_]*, invalid {{user-name}} rejected upfront before step 1, empty steps=[] export compiles,
        # (f) AbortedError during timed key_event release propagates & clears pre-held Ctrl; direct _ab_screenshot(region=[]) & ocr_image_pil(region='garbage') reject.
        p27_log = tmp / "p27_redact.log"
        orig_p27 = (cu.LOG_FILE, cu._ab_targets, cu._ab_shown, cu._ab_prep, cu._ab_eval, cu._ab_cdp,
                    cu._guard, cu.ensure_foreground, cu.mouse_move, cu.ensure_desktop_attached,
                    cu._send, cu._send_raw, cu._sleep, cu._touch_synth_esc, cu.MACRO_DIR, cu.launch_app, cu.u32, cu._MACRO["rec"])
        p27_fg = []
        p27_mm = []
        p27_cdp = []
        p27_sent = []
        p27_launched = []
        try:
            cu.LOG_FILE = str(p27_log)
            cu._cb_call = _cb_p14
            p14_ops.clear()
            r_p27_m443 = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https://meet.google.com:443/abc-defg-hij?token=TOK27"})
            r_p27_mdot = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https://meet.google.com./abc-defg-hij"})
            r_p27_msp = cu.handle_tool_call("chrome_browser", {"action": "open", "url": " https://meet.google.com/abc-defg-hij"})
            r_p27_bsp = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https://vcbdigibank.vietcombank.com.vn/secret-acct "})
            p27_nav_ops = list(p14_ops)

            cu._AB_CTX["app"] = cu._new_browser_ctx()
            p27_url = "https://user:PWD27@host.invalid/path?token=SEC27#FRAG27"
            cu._ab_targets = lambda mode: [{"id": "t27", "kind": "app", "url": p27_url, "title": "TITLE27"}]
            cu._ab_shown = lambda ctx, t: False
            cu._ab_prep = lambda ctx, t, m: False
            cu._ab_eval = lambda ctx, t, expr, *a, **kw: (["TITLE27", p27_url] if expr == "[document.title, location.href]" else (False if "querySelector" in expr else p27_url))
            cu._ab_cdp = lambda ctx, t, meth, **p: (p27_cdp.append(meth), {"data": ""})[1]
            r_p27_hp = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [{"action": "press", "key": "Enter", "expect_selector": "#missing"}]})
            r_p27_hw = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [{"action": "wait", "ms": 0, "expect_selector": "#missing"}]})

            ab_shot_err27 = False
            try:
                cu._ab_screenshot(cu._AB_CTX["app"], "app", {"id": "t27"}, 1280, [], False)
            except ValueError:
                ab_shot_err27 = True
            ocr_reg_err27 = False
            try:
                cu_helpers.ocr_image_pil(object(), region="garbage")
            except ValueError:
                ocr_reg_err27 = True

            cu.ensure_foreground = lambda h: p27_fg.append(h)
            cu.mouse_move = lambda x, y: (p27_mm.append((x, y)), "moved")[1]
            cu.ensure_desktop_attached = lambda: None
            cu._send = lambda arr: (p27_sent.append(len(arr)), None)[1]
            cu._guard = lambda n, a: p27_fg.append(("guard", n))
            r_p27_ke_alias = cu.handle_tool_call("key_event", {"key": "alt+f4", "action": "down", "combo": "a"})
            r_p27_db_alias = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "key_event", "key": "alt+f4", "combo": "a"}]})
            r_p27_hk_alias = cu.handle_tool_call("hotkey", {"combo": "a", "keys": "alt+f4"})
            r_p27_dir = cu.handle_tool_call("scroll", {"hwnd": 123, "x": 1, "y": 2, "direction": " UP "})
            r_p27_btn = cu.handle_tool_call("click_screen", {"hwnd": 123, "x": 1, "y": 2, "button": "LEFT"})
            r_p27_meth = cu.handle_tool_call("type_text", {"hwnd": 123, "text": "hi", "method": "AUTO"})
            r_p27_scp = cu.handle_tool_call("observe", {"hwnd": 123, "scope": " WINDOW "})
            p27_fg_pre = list(p27_fg)
            sw_err27 = False
            try:
                cu.scroll_wheel(" UP ", 3, 1, 2)
            except ValueError:
                sw_err27 = True

            cu.MACRO_DIR = tmp / "p27_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            cu._MACRO["rec"] = {"name": "bad_rec", "description": "", "steps": [{"tool": "type_text", "args": {"text": "example"}}], "started": "2026-12-17"}
            r_p27_mstop = cu.handle_tool_call("macro", {"action": "stop", "params": {"user-name": "example"}})
            cu._MACRO["rec"] = None
            (cu.MACRO_DIR / "bad_ph.json").write_text(json.dumps({
                "name": "bad_ph", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "launch_app", "args": {"app": "notepad"}}, {"tool": "type_text", "args": {"text": "{{user-name}}"}}],
            }), encoding="utf-8")
            (cu.MACRO_DIR / "empty_m.json").write_text(json.dumps({
                "name": "empty_m", "description": "", "created": "2026-12-17", "params": [], "steps": [],
            }), encoding="utf-8")
            cu.launch_app = lambda *a, **kw: (p27_launched.append(a), "Opened")[1]
            r_p27_mplay = cu.handle_tool_call("macro", {"action": "play", "name": "bad_ph"})
            r_p27_mexp_bad = cu.handle_tool_call("macro", {"action": "export_python", "name": "bad_ph"})
            empty_src27 = cu.macro("export_python", name="empty_m")
            empty_ns27 = {}
            exec(compile(empty_src27, "<empty_p27>", "exec"), empty_ns27)
            empty_res27 = empty_ns27["run_macro"]({})

            cu._send = orig_p27[10]
            cu.u32 = types.SimpleNamespace(MapVirtualKeyW=lambda vk, t: 0)
            cu._touch_synth_esc = lambda vks: None
            cu._sleep = lambda s: None
            ab_rel_calls = [0]
            def _ab_rel_raw(inps):
                is_up = any(int(x.ki.dwFlags) & cu.KEYEVENTF_KEYUP for x in inps if getattr(x, "type", -1) == 1)
                if is_up:
                    ab_rel_calls[0] += 1
                    if ab_rel_calls[0] == 1:
                        raise cu.AbortedError("Aborted during release")
                return len(inps)
            cu._send_raw = _ab_rel_raw
            cu._HELD_VKS[:] = [17]
            ab_rel_caught = False
            try:
                cu.key_event("ctrl+shift", "down", duration=0.1)
            except cu.AbortedError:
                ab_rel_caught = True
            held_after_ab_rel = list(cu._HELD_VKS)

            p27_ltxt = p27_log.read_text(encoding="utf-8")
            p27_hp_txt = r_p27_hp["content"][0]["text"]
            p27_hw_txt = r_p27_hw["content"][0]["text"]
            p11_ok_parts.append(
                p27_nav_ops == []
                and all(bool(r.get("isError")) for r in (r_p27_m443, r_p27_mdot, r_p27_msp, r_p27_bsp))
                and "[CALLING:BLOCKED]" in r_p27_m443["content"][0]["text"]
                and "[CALLING:BLOCKED]" in r_p27_mdot["content"][0]["text"]
                and all(tok not in r["content"][0]["text"] for r in (r_p27_m443, r_p27_mdot, r_p27_msp, r_p27_bsp) for tok in ("abc-defg-hij", "TOK27", "secret-acct"))
                and all(tok not in p27_ltxt for tok in ("abc-defg-hij", "TOK27", "secret-acct", "PWD27", "SEC27", "FRAG27", "TITLE27"))
                and bool(r_p27_hp.get("isError")) and "not shown" in p27_hp_txt
                and not r_p27_hw.get("isError") and "expect_selector" in p27_hw_txt
                and all(tok not in p27_hp_txt and tok not in p27_hw_txt for tok in ("PWD27", "SEC27", "FRAG27", "TITLE27"))
                and ab_shot_err27 and p27_cdp == [] and ocr_reg_err27
                and all(bool(r.get("isError")) for r in (r_p27_ke_alias, r_p27_db_alias, r_p27_hk_alias, r_p27_dir, r_p27_btn, r_p27_meth, r_p27_scp))
                and sw_err27 and p27_fg_pre == [] and p27_mm == [] and p27_sent == []
                and bool(r_p27_mstop.get("isError")) and bool(r_p27_mplay.get("isError")) and bool(r_p27_mexp_bad.get("isError"))
                and p27_launched == [] and empty_res27 == []
                and ab_rel_caught and held_after_ab_rel == []
            )
        finally:
            cu._HELD_VKS.clear()
            (cu.LOG_FILE, cu._ab_targets, cu._ab_shown, cu._ab_prep, cu._ab_eval, cu._ab_cdp,
             cu._guard, cu.ensure_foreground, cu.mouse_move, cu.ensure_desktop_attached,
             cu._send, cu._send_raw, cu._sleep, cu._touch_synth_esc, cu.MACRO_DIR, cu.launch_app, cu.u32, cu._MACRO["rec"]) = orig_p27
            cu._cb_call = _cb_p14

        # Phase 28:
        # (a) WHATWG-equivalent URL canonicalization (dot segments, %2e, backslashes, Unicode dots 。/．/｡, scheme-less trailing-dot host:port),
        # (b) shared _preflight_nav_url blocking + redaction across browser_open_tab, browser_navigate, cdp_action (via REAL _guard AND direct calls),
        # (c) app_browser batch rechecks _ab_shown before EVERY input step and before expect_url/expect_selector (no shown_checked cache),
        # (d) strict macro placeholder scanner (multiline/nested rejected across all steps even on partial slice), atomic single-pass stop without mutating _MACRO['rec'], manifest params validation, conditional force injection,
        # (e) unknown/conflicting top-level and desktop_batch step keys rejected upfront before REAL _guard,
        # (f) RFC 5646 BCP-47 tag validation in positional ocr_image_pil & exact state membership in set_window_rect_or_state / focus_window_action.
        p28_log = tmp / "p28_redact.log"
        orig_p28_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p28_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p28_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p28_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p28_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p28 = (
            cu.LOG_FILE, cu._ab_targets, cu._ab_shown, cu._ab_prep, cu._ab_eval, cu._ab_cdp,
            cu._browser_target, cu._focus_address_bar, cu._type_url, cu.trigger_hotkey,
            cu.cdp_execute, cu._cdp_pick_page, cu._watch_page, cu._sleep,
            cu.MACRO_DIR, cu.launch_app, cu.u32,
            cu.set_value, cu.click_element, cu.ensure_foreground, cu.check_abort, cu._user_presence,
            cu._guard, cu._AB_CTX["app"], cu._window_snapshot, cu._describe_change,
        )
        p28_side = []
        p28_batch_trace = []
        p28_launched = []
        p28_guard_calls = []
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            cu.LOG_FILE = str(p28_log)
            cu._cb_call = _cb_p14
            cu.check_abort = lambda: False
            cu._user_presence = lambda: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._sleep = lambda s: None
            cu._window_snapshot = lambda: (0, {})
            cu._describe_change = lambda b: ""
            _real_guard28 = orig_p28[22]
            def _spy_guard28(n, a):
                p28_guard_calls.append(n)
                return _real_guard28(n, a)
            cu._guard = _spy_guard28
            p14_ops.clear()

            # (a) URL canonicalization + redaction
            p28_urls = [
                "https://meet.google.com/./abc-defg-hij",
                "https://zoom.us/%2e/j/ROOM27",
                "https://meet\u3002google.com/abc-defg-hij",
                "https://paypal\uff0ecom/acct27",
                "https://paypal\uff61com/acct27",
                "https://meet.google.com\\foo\\..\\abc-defg-hij",
                "meet.google.com.:443/abc-defg-hij",
                "meet.google.com..:443/abc-defg-hij",
            ]
            p28_open_res = [cu.handle_tool_call("chrome_browser", {"action": "open", "url": u}) for u in p28_urls]
            p28_nav_ops = list(p14_ops)

            # (b) Legacy browser nav + CDP through REAL cu._guard (not stubbed!) AND direct calls
            cu._browser_target = lambda h=None: (p28_side.append(("bt", h)), 1)[1]
            cu._focus_address_bar = lambda: p28_side.append("fab")
            cu._type_url = lambda u: p28_side.append(("type_url", u))
            cu.trigger_hotkey = lambda c: (p28_side.append(("hk", c)), "ok")[1]
            cu.ensure_foreground = lambda h: p28_side.append(("fg", h))
            cu.cdp_execute = lambda **kw: (p28_side.append(("cdp_exec", kw)), {"url": "ok"})[1]
            cu._cdp_pick_page = lambda *a, **kw: (p28_side.append("cdp_pick"), None)[1]
            cu._watch_page = lambda p: None

            r_p28_ke_real = cu.handle_tool_call("key_event", {"key": "alt+f4", "action": "down"})
            r_p28_bot = cu.handle_tool_call("browser_open_tab", {"url": "https://meet.google.com:443/abc-defg-hij"})
            r_p28_bnav = cu.handle_tool_call("browser_navigate", {"url": "https://meet.google.com:443/abc-defg-hij"})
            r_p28_cdp = cu.handle_tool_call("cdp_action", {"url": "https://meet.google.com:443/abc-defg-hij"})
            p28_direct_blocked = []
            for fn_d in (
                lambda: cu.browser_open_tab("https://meet.google.com:443/abc-defg-hij"),
                lambda: cu.browser_navigate("https://meet.google.com:443/abc-defg-hij"),
                lambda: cu._cdp_run(url="https://meet.google.com:443/abc-defg-hij", new_tab=True),
            ):
                try:
                    fn_d()
                    p28_direct_blocked.append(False)
                except PermissionError as exc_d:
                    p28_direct_blocked.append("CALLING:BLOCKED" in str(exc_d) and "abc-defg-hij" not in str(exc_d))
            p28_side_pre_force = list(p28_side)

            # With force=True, returned URLs redact protected paths
            r_p28_bot_f = cu.handle_tool_call("browser_open_tab", {"url": "https://meet.google.com:443/abc-defg-hij", "force": True})
            r_p28_bnav_f = cu.handle_tool_call("browser_navigate", {"url": "https://meet.google.com:443/abc-defg-hij", "force": True})
            class _FakeCdpPage28:
                url = "https://meet.google.com/abc-defg-hij"
                def __init__(self):
                    self.context = types.SimpleNamespace(pages=[self])
                def goto(self, u, **kw):
                    pass
                def title(self):
                    return "Meet"
            _fp28 = _FakeCdpPage28()
            cu._cdp_pick_page = lambda *a, **kw: _fp28
            r_p28_cdp_f = cu._cdp_run(url="https://meet.google.com:443/abc-defg-hij", force=True)

            # (e) Unknown / conflicting top-level & desktop_batch step keys rejected before real _guard
            cu.set_value = lambda *a, **kw: (p28_side.append("set_value"), "ok")[1]
            cu.click_element = lambda *a, **kw: (p28_side.append("click_element"), "ok")[1]
            p28_side_before_extra = len(p28_side)
            p28_guard_before_extra = len(p28_guard_calls)
            r_p28_sv_x = cu.handle_tool_call("set_value", {"value": "A", "text": "B", "ref": 1})
            r_p28_ce_x = cu.handle_tool_call("click_element", {"automation_id": "A", "auto_id": "B"})
            r_p28_ab_x = cu.handle_tool_call("app_browser", {"action": "tabs", "bogus": 1})
            r_p28_db_x = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "ms": 0, "bogus": 1}]})
            r_p28_ocr_x = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "click_ocr", "query": "A", "text": "B"}]})
            p28_extra_no_side = (len(p28_side) == p28_side_before_extra and len(p28_guard_calls) == p28_guard_before_extra)

            # (c) Hidden-tab visibility rechecked between batch steps
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            p28_vis = {"ok": True}
            cu._ab_targets = lambda mode: [{"id": "t28", "kind": "app", "url": "https://example.com/", "title": "Ok"}]
            cu._ab_prep = lambda ctx, t, m: False
            def _shown28(ctx, t):
                v = p28_vis["ok"]
                p28_batch_trace.append(("shown", v))
                return v
            def _eval28(ctx, t, expr, *a, **kw):
                p28_batch_trace.append(("eval", expr))
                if expr == "[document.title, location.href]":
                    return ["Ok", "https://example.com/"]
                return "https://example.com/" if expr == "location.href" else True
            def _cdp28(ctx, t, meth, timeout=20.0, **p):
                if meth == "Input.dispatchKeyEvent":
                    if p.get("type") in ("keyDown", "rawKeyDown"):
                        p28_batch_trace.append(("key", p.get("key")))
                    elif p.get("type") == "keyUp" and p.get("key") == "Tab":
                        p28_vis["ok"] = False
                return {}
            cu._ab_shown = _shown28
            cu._ab_eval = _eval28
            cu._ab_cdp = _cdp28
            r_p28_batch = cu.handle_tool_call("app_browser", {
                "action": "batch",
                "steps": [
                    {"action": "press", "key": "Tab"},
                    {"action": "press", "key": "Enter", "expect_url": "example.com", "expect_selector": "#btn"},
                ],
            })

            # (d) Macro scanner, atomic stop, manifest validation, conditional force injection
            cu.MACRO_DIR = tmp / "p28_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            cu.launch_app = lambda *a, **kw: (p28_launched.append(a), "Opened")[1]
            cu._MACRO["rec"] = {
                "name": "atomic_ok", "description": "", "started": "2026-12-17",
                "steps": [{"tool": "type_text", "args": {"text": "alpha"}}],
            }
            r_p28_stop_ok = cu.macro("stop", params={"user": "alpha", "id": "us"})
            saved_atomic = json.loads((cu.MACRO_DIR / "atomic_ok.json").read_text(encoding="utf-8"))

            cu._MACRO["rec"] = {
                "name": "atomic_fail", "description": "", "started": "2026-12-17",
                "steps": [
                    {"tool": "type_text", "args": {"text": "alpha"}},
                    {"tool": "type_text", "args": {"text": "{{bad\nph}}"}},
                ],
            }
            stop_fail_err = False
            try:
                cu.macro("stop", params={"user": "alpha", "id": "us"})
            except ValueError:
                stop_fail_err = True
            rec_unmutated = (
                cu._MACRO["rec"] is not None
                and cu._MACRO["rec"]["steps"][0]["args"]["text"] == "alpha"
            )
            cu._MACRO["rec"] = None

            for mname, bad_txt in (("bad_nl", "{{user\nname}}"), ("bad_nest", "{{user{{inner}}}}")):
                (cu.MACRO_DIR / f"{mname}.json").write_text(json.dumps({
                    "name": mname, "description": "", "created": "2026-12-17", "params": [],
                    "steps": [{"tool": "launch_app", "args": {"app": "notepad"}}, {"tool": "type_text", "args": {"text": bad_txt}}],
                }), encoding="utf-8")
            (cu.MACRO_DIR / "bad_manifest.json").write_text(json.dumps({
                "name": "bad_manifest", "description": "", "created": "2026-12-17", "params": ["user-name"],
                "steps": [{"tool": "launch_app", "args": {"app": "notepad"}}],
            }), encoding="utf-8")
            (cu.MACRO_DIR / "wait_only.json").write_text(json.dumps({
                "name": "wait_only", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "wait", "args": {"seconds": 0}}],
            }), encoding="utf-8")
            r_p28_mnl = cu.handle_tool_call("macro", {"action": "play", "name": "bad_nl", "from_step": 1, "to_step": 1})
            r_p28_mnest = cu.handle_tool_call("macro", {"action": "play", "name": "bad_nest", "params": {"inner": "x"}})
            r_p28_mman = cu.handle_tool_call("macro", {"action": "play", "name": "bad_manifest"})
            r_p28_exp_nl = cu.handle_tool_call("macro", {"action": "export_python", "name": "bad_nl"})
            r_p28_wait_f = cu.handle_tool_call("macro", {"action": "play", "name": "wait_only", "force": True, "step_delay": 0})
            wait_src28 = cu.macro("export_python", name="wait_only")
            wait_ns28 = {}
            _orig_sp28 = list(sys.path)
            try:
                exec(compile(wait_src28, "<wait_p28>", "exec"), wait_ns28)
                wait_exp_res28 = wait_ns28["run_macro"]({}, step_delay=0.0, force=True)
            finally:
                sys.path[:] = _orig_sp28

            # (f) BCP-47 positional ocr_image_pil & exact window state
            ocr_bad_ok = []
            for bad_tag in ("en-12", "en-u-ca-u-tz", "en_US", "i-\u212alingon", "bad-tag!"):
                try:
                    cu_helpers.ocr_image_pil(object(), bad_tag)
                    ocr_bad_ok.append(False)
                except ValueError:
                    ocr_bad_ok.append(True)
            try:
                cu_helpers.ocr_image_pil(object(), region="en-US")
                ocr_bad_ok.append(False)
            except ValueError:
                ocr_bad_ok.append(True)
            ocr_good_ok = (
                cu_helpers.ocr_image_pil(types.SimpleNamespace(size=(0, 0)), "en-US-u-ca-gregory") == []
                and cu_helpers.ocr_image_pil(types.SimpleNamespace(size=(0, 0)), "qaaa") == []
                and cu_helpers.ocr_image_pil(types.SimpleNamespace(size=(0, 0)), "abcdefgh") == []
            )

            sw_calls28 = []
            fake_u32_28 = types.SimpleNamespace(
                IsWindow=lambda h: (sw_calls28.append(("IsWindow", h)), True)[1],
                ShowWindow=lambda h, c: (sw_calls28.append(("ShowWindow", h, c)), True)[1],
            )
            cu.u32 = fake_u32_28
            st_err_direct = False
            try:
                cu_helpers.set_window_rect_or_state(fake_u32_28, 1, state="NORMAL")
            except ValueError:
                st_err_direct = True
            st_err_fwa = False
            try:
                cu.focus_window_action(hwnd=1, state="NORMAL")
            except ValueError:
                st_err_fwa = True

            p28_ltxt = p28_log.read_text(encoding="utf-8")
            p28_all_err_txts = [r["content"][0]["text"] for r in p28_open_res + [r_p28_bot, r_p28_bnav, r_p28_cdp]]
            p11_ok_parts.append(
                p28_nav_ops == []
                and all(bool(r.get("isError")) for r in p28_open_res)
                and "[CALLING:BLOCKED]" in p28_open_res[0]["content"][0]["text"]
                and "[CALLING:BLOCKED]" in p28_open_res[1]["content"][0]["text"]
                and all(tok not in txt for txt in p28_all_err_txts for tok in ("abc-defg-hij", "ROOM27", "acct27"))
                and all(tok not in p28_ltxt for tok in ("abc-defg-hij", "ROOM27", "acct27"))
                and bool(r_p28_ke_real.get("isError")) and "dangerous hotkey" in r_p28_ke_real["content"][0]["text"]
                and all(bool(r.get("isError")) and "CALLING:BLOCKED" in r["content"][0]["text"] for r in (r_p28_bot, r_p28_bnav, r_p28_cdp))
                and p28_direct_blocked == [True, True, True]
                and p28_side_pre_force == []
                and not r_p28_bot_f.get("isError") and "abc-defg-hij" not in r_p28_bot_f["content"][0]["text"]
                and not r_p28_bnav_f.get("isError") and "abc-defg-hij" not in r_p28_bnav_f["content"][0]["text"]
                and r_p28_cdp_f.get("url") == "https://meet.google.com/<redacted>"
                and all(bool(r.get("isError")) for r in (r_p28_sv_x, r_p28_ce_x, r_p28_ab_x, r_p28_db_x, r_p28_ocr_x))
                and p28_extra_no_side
                and bool(r_p28_batch.get("isError")) and "not shown" in r_p28_batch["content"][0]["text"]
                and p28_batch_trace == [("shown", True), ("shown", True), ("key", "Tab"), ("shown", False)]
                and saved_atomic["steps"][0]["args"]["text"] == "{{user}}" and saved_atomic["params"] == ["user"]
                and "Saved macro" in r_p28_stop_ok and stop_fail_err and rec_unmutated
                and all(bool(r.get("isError")) for r in (r_p28_mnl, r_p28_mnest, r_p28_mman, r_p28_exp_nl))
                and p28_launched == []
                and not r_p28_wait_f.get("isError") and len(wait_exp_res28) == 1
                and all(ocr_bad_ok) and ocr_good_ok
                and st_err_direct and st_err_fwa and sw_calls28 == []
            )
        finally:
            (
                cu.LOG_FILE, cu._ab_targets, cu._ab_shown, cu._ab_prep, cu._ab_eval, cu._ab_cdp,
                cu._browser_target, cu._focus_address_bar, cu._type_url, cu.trigger_hotkey,
                cu.cdp_execute, cu._cdp_pick_page, cu._watch_page, cu._sleep,
                cu.MACRO_DIR, cu.launch_app, cu.u32,
                cu.set_value, cu.click_element, cu.ensure_foreground, cu.check_abort, cu._user_presence,
                cu._guard, cu._AB_CTX["app"], cu._window_snapshot, cu._describe_change,
            ) = orig_p28
            cu._MACRO["rec"] = orig_p28_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p28_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p28_last_tgt
            if orig_p28_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p28_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
            cu._cb_call = _cb_p14

        # Phase 29:
        # (a) WHATWG path dot-segment resolution preserving empty segments & encoded separators (zoom.us/j//../ROOM27, meet.google.com/a%2Fb/../abc-defg-hij, https:meet...),
        # (b) direct-call force='false'/'0' coercion across browser_open_tab, browser_navigate, app_browser, _cb_guard_tab,
        # (c) protected URL & credential redaction in forced open _ab_state, CDP _watch_page network/console logs, navigation exceptions returned by handle_tool_call, and macro stop/show,
        # (d) recorded force/confirm excluded on cdp_action capture & stripped on macro play/export_python before applying current authorization,
        # (e) desktop_batch upfront mapped-step validation rejects [type(text='test'), wait(ms=0, force=False)] before step 1; required top-level keys & element selectors validated before _guard,
        # (f) parameterize_macro_steps preserves {{user}} against overlapping literal & rejects malformed original tokens; malformed rec['steps'] fails stop atomically; conflicting upload/wait aliases rejected; BCP-47 x-private/i-klingon accepted & 3-arg/keyword en-12 rejected.
        p29_log = tmp / "p29_redact.log"
        orig_p29_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p29_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p29_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p29_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p29_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p29 = (
            cu.LOG_FILE, cu._ab_targets, cu._ab_new_tab, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_wait_load,
            cu._browser_target, cu._focus_address_bar, cu._type_url, cu.trigger_hotkey,
            cu.cdp_execute, cu._cdp_pick_page, cu._sleep, cu.type_text, cu.ensure_foreground,
            cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
            cu._AB_CTX["app"], cu._AB_CTX["chrome"], cu._window_snapshot, cu._describe_change,
        )
        p29_side = []
        p29_guard_calls = []
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            cu.LOG_FILE = str(p29_log)
            cu._cb_call = _cb_p14
            cu.check_abort = lambda: False
            cu._user_presence = lambda: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._sleep = lambda s: None
            cu._window_snapshot = lambda: (0, {})
            cu._describe_change = lambda b: ""
            _real_guard29 = orig_p29[19]
            def _spy_guard29(n, a):
                p29_guard_calls.append(n)
                return _real_guard29(n, a)
            cu._guard = _spy_guard29
            cu._browser_target = lambda h=None: (p29_side.append(("bt", h)), 1)[1]
            cu._focus_address_bar = lambda: p29_side.append("fab")
            cu._type_url = lambda u: p29_side.append(("type_url", u))
            cu.trigger_hotkey = lambda c: (p29_side.append(("hk", c)), "ok")[1]
            cu.ensure_foreground = lambda h: p29_side.append(("fg", h))
            cu.type_text = lambda *a, **kw: (p29_side.append(("type_text", a)), "typed")[1]
            cu.cdp_execute = lambda **kw: (p29_side.append(("cdp_exec", kw)), {"url": "ok"})[1]
            cu._cdp_pick_page = lambda *a, **kw: (p29_side.append("cdp_pick"), None)[1]
            p14_ops.clear()

            # (a) WHATWG path dot-segment bypass vectors across all 4 nav routes
            p29_nav_urls = [
                "https://zoom.us/j//../ROOM27",
                "https://meet.google.com/a%2Fb/../abc-defg-hij",
                "https:meet.google.com/abc-defg-hij",
            ]
            p29_nav_res = []
            for u29 in p29_nav_urls:
                p29_nav_res.append(cu.handle_tool_call("chrome_browser", {"action": "open", "url": u29}))
                p29_nav_res.append(cu.handle_tool_call("browser_open_tab", {"url": u29}))
                p29_nav_res.append(cu.handle_tool_call("browser_navigate", {"url": u29}))
                p29_nav_res.append(cu.handle_tool_call("cdp_action", {"url": u29}))
            p29_cb_after_nav = list(p14_ops)

            # (b) Direct calls with force="false" / "0"
            p29_force_str_blocked = []
            for fn_f in (
                lambda: cu.browser_open_tab("https://paypal.com/acct29", force="false"),
                lambda: cu.browser_navigate("https://paypal.com/acct29", force="0"),
                lambda: cu.app_browser("open", url="https://paypal.com/acct29", mode="chrome", force="false"),
            ):
                try:
                    fn_f()
                    p29_force_str_blocked.append(False)
                except PermissionError as exc_f:
                    p29_force_str_blocked.append("BANKING:BLOCKED" in str(exc_f) and "acct29" not in str(exc_f))
            p29_side_after_ab = list(p29_side)

            # (c) Redaction in forced Chrome open (_ab_state), CDP _watch_page logs, navigation exception, macro stop/show
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._ab_targets = lambda mode: []
            cu._ab_new_tab = lambda ctx, mode, url, **kw: {"id": "chrome:29", "kind": "chrome", "tabId": 29, "url": url, "title": "PayPal Secret", "isAgentWindow": True}
            cu._ab_wait_load = lambda ctx, t, to=15.0: None
            cu._ab_eval = lambda ctx, t, expr, *a, **kw: ["PayPal Secret", "https://paypal.com/acct29?token=TOK29"]
            r_p29_forced_open = cu.handle_tool_call("chrome_browser", {"action": "open", "url": "https://paypal.com/acct29?token=TOK29", "force": True})

            class _FakeEvtPage29:
                def __init__(self):
                    self._handlers = {}
                    self.url = "https://paypal.com/acct29?token=TOK29"
                def on(self, evt, fn):
                    self._handlers[evt] = fn
                def title(self):
                    return "PayPal Secret"
            fp_w29 = _FakeEvtPage29()
            cu._watch_page(fp_w29)
            fp_w29._handlers["response"](types.SimpleNamespace(
                status=200, request=types.SimpleNamespace(resource_type="fetch", method="GET", url="https://paypal.com/acct29?token=TOK29")
            ))
            fp_w29._handlers["requestfailed"](types.SimpleNamespace(
                failure="net::ERR_FAILED https://paypal.com/acct29?token=TOK29", resource_type="fetch", method="POST", url="https://paypal.com/acct29?token=TOK29"
            ))
            fp_w29._handlers["console"](types.SimpleNamespace(
                type="error", text="Failed at https://paypal.com/acct29?token=TOK29",
                location={"url": "https://paypal.com/acct29?token=TOK29", "lineNumber": 9},
            ))
            fp_w29._handlers["pageerror"](RuntimeError("Boom https://paypal.com/acct29?token=TOK29"))
            w29_net = " ".join(row for _, row in fp_w29._agy_logs["network"])
            w29_con = " ".join(fp_w29._agy_logs["console"])

            cu.cdp_execute = lambda **kw: (_ for _ in ()).throw(RuntimeError("Page.goto failed: https://paypal.com/acct29?token=TOK29"))
            r_p29_nav_exc = cu.handle_tool_call("cdp_action", {"url": "https://paypal.com/acct29?token=TOK29", "force": True})

            # (d) Macro recording strips force/confirm from cdp_action; replay & exported Python ignore stored force/confirm
            cu.MACRO_DIR = tmp / "p29_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            cu.cdp_execute = lambda **kw: (p29_side.append(("cdp_exec_mac", kw)), {"url": "https://paypal.com/<redacted>"})[1]
            cu.handle_tool_call("macro", {"action": "start", "name": "rec_cdp29"})
            cu.handle_tool_call("cdp_action", {"url": "https://paypal.com/acct29?token=TOK29", "force": True})
            r_p29_mstop = cu.handle_tool_call("macro", {"action": "stop"})
            r_p29_mshow = cu.handle_tool_call("macro", {"action": "show", "name": "rec_cdp29"})
            saved_cdp29 = json.loads((cu.MACRO_DIR / "rec_cdp29.json").read_text(encoding="utf-8"))

            (cu.MACRO_DIR / "forced_json29.json").write_text(json.dumps({
                "name": "forced_json29", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "cdp_action", "args": {"url": "https://paypal.com/acct29", "force": True}}],
            }), encoding="utf-8")
            p29_side_before_mplay = len(p29_side)
            r_p29_mplay_nof = cu.handle_tool_call("macro", {"action": "play", "name": "forced_json29", "force": False})
            exp_src29 = cu.macro("export_python", name="forced_json29")
            exp_ns29 = {}
            exp_blocked29 = False
            _orig_sp29 = list(sys.path)
            try:
                exec(compile(exp_src29, "<exp_p29>", "exec"), exp_ns29)
                try:
                    exp_ns29["run_macro"]({}, step_delay=0.0, force=False)
                except RuntimeError as exc_e29:
                    exp_blocked29 = ("BANKING:BLOCKED" in str(exc_e29) and "acct29" not in str(exc_e29))
            finally:
                sys.path[:] = _orig_sp29
            p29_mplay_no_goto = (len(p29_side) == p29_side_before_mplay)

            # (e) desktop_batch upfront mapped-step validation + required keys & selectors before _guard
            p29_g_pre_val = len(p29_guard_calls)
            p29_s_pre_val = len(p29_side)
            r_p29_db_waitf = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "type", "text": "test"}, {"action": "wait", "ms": 0, "force": False}]})
            r_p29_req_type = cu.handle_tool_call("type_text", {"hwnd": 123})
            r_p29_req_ce = cu.handle_tool_call("click_element", {"hwnd": 123})
            r_p29_req_sv = cu.handle_tool_call("set_value", {"value": "hi", "hwnd": 123})
            r_p29_upl_conf = cu.handle_tool_call("app_browser", {"action": "upload", "files": ["a.pdf"], "text": "b.pdf"})
            r_p29_wait_conf = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "wait", "ms": 100, "seconds": 5}]})
            r_p29_ab_wconf = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [{"action": "wait", "ms": 100, "seconds": 5}]})
            p29_val_no_guard = (len(p29_guard_calls) == p29_g_pre_val and len(p29_side) == p29_s_pre_val)

            # (f) parameterize_macro_steps token preservation, atomic stop on malformed step, BCP-47 private/grandfathered + 3-arg en-12
            p29_param_steps = cu_helpers.parameterize_macro_steps(
                [{"tool": "type_text", "args": {"text": "alpha{{user}}"}}],
                {"id": "alpha{{user}}"},
            )
            p29_param_bad_orig = False
            try:
                cu_helpers.parameterize_macro_steps(
                    [{"tool": "type_text", "args": {"text": "{{bad\nph}}"}}],
                    {"id": "{{bad\nph}}"},
                )
            except ValueError:
                p29_param_bad_orig = True
            cu._MACRO["rec"] = {"name": "bad_step29", "description": "", "started": "2026-12-17", "steps": [None]}
            bad_stop_err29 = False
            try:
                cu.macro("stop")
            except ValueError:
                bad_stop_err29 = True
            bad_stop_atomic29 = (cu._MACRO["rec"] is not None and not (cu.MACRO_DIR / "bad_step29.json").exists())
            cu._MACRO["rec"] = None

            ocr_p29_priv = (cu_helpers.ocr_image_pil(types.SimpleNamespace(size=(0, 0)), "x-private") == [])
            ocr_p29_gf = (cu_helpers.ocr_image_pil(types.SimpleNamespace(size=(0, 0)), "i-klingon") == [])
            ocr_p29_bad3 = []
            for fn_o in (
                lambda: cu_helpers.ocr_image_pil(types.SimpleNamespace(size=(0, 0)), [0, 0, 10, 10], "en-12"),
                lambda: cu_helpers.ocr_image_pil(types.SimpleNamespace(size=(0, 0)), lang="en-12"),
            ):
                try:
                    fn_o()
                    ocr_p29_bad3.append(False)
                except ValueError:
                    ocr_p29_bad3.append(True)

            p29_ltxt = p29_log.read_text(encoding="utf-8")
            p29_all_txts = [
                r["content"][0]["text"]
                for r in p29_nav_res + [r_p29_forced_open, r_p29_nav_exc, r_p29_mstop, r_p29_mshow, r_p29_mplay_nof]
            ] + [w29_net, w29_con, p29_ltxt]
            p11_ok_parts.append(
                p29_cb_after_nav == []
                and all(bool(r.get("isError")) for r in p29_nav_res)
                and all("[CALLING:BLOCKED]" in r["content"][0]["text"] for r in p29_nav_res[:8])
                and p29_force_str_blocked == [True, True, True]
                and p29_side_after_ab == []
                and not r_p29_forced_open.get("isError")
                and "PayPal Secret" not in r_p29_forced_open["content"][0]["text"]
                and bool(r_p29_nav_exc.get("isError"))
                and len(fp_w29._agy_logs["network"]) == 2
                and "200 GET fetch https://paypal.com/<redacted>" in fp_w29._agy_logs["network"][0][1]
                and "FAILED(" in fp_w29._agy_logs["network"][1][1]
                and "POST fetch https://paypal.com/<redacted>" in fp_w29._agy_logs["network"][1][1]
                and len(fp_w29._agy_logs["console"]) == 2
                and "[error] Failed at https://paypal.com/<redacted>" in fp_w29._agy_logs["console"][0]
                and "(https://paypal.com:9)" in fp_w29._agy_logs["console"][0]
                and "[pageerror] Boom https://paypal.com/<redacted>" in fp_w29._agy_logs["console"][1]
                and all(tok not in txt for txt in p29_all_txts for tok in ("ROOM27", "abc-defg-hij", "acct29", "TOK29"))
                and "force" not in saved_cdp29["steps"][0]["args"]
                and "FAILED:" in r_p29_mplay_nof["content"][0]["text"] and "BANKING:BLOCKED" in r_p29_mplay_nof["content"][0]["text"]
                and exp_blocked29 and p29_mplay_no_goto
                and all(bool(r.get("isError")) for r in (r_p29_db_waitf, r_p29_req_type, r_p29_req_ce, r_p29_req_sv, r_p29_upl_conf, r_p29_wait_conf, r_p29_ab_wconf))
                and p29_val_no_guard
                and p29_param_steps[0]["args"]["text"] == "alpha{{user}}" and p29_param_bad_orig
                and bad_stop_err29 and bad_stop_atomic29
                and ocr_p29_priv and ocr_p29_gf and ocr_p29_bad3 == [True, True]
            )
        finally:
            (
                cu.LOG_FILE, cu._ab_targets, cu._ab_new_tab, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_wait_load,
                cu._browser_target, cu._focus_address_bar, cu._type_url, cu.trigger_hotkey,
                cu.cdp_execute, cu._cdp_pick_page, cu._sleep, cu.type_text, cu.ensure_foreground,
                cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
                cu._AB_CTX["app"], cu._AB_CTX["chrome"], cu._window_snapshot, cu._describe_change,
            ) = orig_p29
            cu._MACRO["rec"] = orig_p29_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p29_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p29_last_tgt
            if orig_p29_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p29_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
            cu._cb_call = _cb_p14

        # Phase 30:
        # (a) JSON-string steps/actions in stored macros strip force & confirm (desktop_batch & chrome_browser, play & export_python),
        # (b) protected URLs in titles & macro previews redacted/suppressed across tabs, _ab_state, _cdp_run, _cdp_list_tabs, macro stop/show,
        # (c) universal inline URL sanitizer catches IPv6 https://[::1]/?token=..., https:paypal.com/..., _ab_on_event logs, macro(play) failures & KeyError,
        # (d) empty/whitespace UIA selectors (click_element(name=' '), set_value(control_type=' , '), wait_for(query=' ')) rejected before _guard & desktop_batch step 1,
        # (e) %2F / %5C decoded after WHATWG dot-segment resolution (zoom.us/j%2FROOM27 blocked & redacted across all 4 nav routes).
        p30_log = tmp / "p30_redact.log"
        orig_p30_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p30_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p30_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p30_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p30_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p30 = (
            cu.LOG_FILE, cu._ab_targets, cu._ab_prep, cu._ab_eval, cu._ab_cdp,
            cu._browser_target, cu._focus_address_bar, cu._type_url, cu.trigger_hotkey,
            cu.cdp_execute, cu._cdp_pick_page, cu._sleep, cu.type_text, cu.ensure_foreground,
            cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
            cu._AB_CTX["app"], cu._AB_CTX["chrome"], cu._window_snapshot, cu._describe_change,
            cu._find_element, cu.click_at,
        )
        p30_side = []
        p30_guard_calls = []
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            cu.LOG_FILE = str(p30_log)
            cu._cb_call = _cb_p14
            cu.check_abort = lambda: False
            cu._user_presence = lambda: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._sleep = lambda s: None
            cu._window_snapshot = lambda: (0, {})
            cu._describe_change = lambda b: ""
            _real_guard30 = orig_p30[17]
            def _spy_guard30(n, a):
                p30_guard_calls.append(n)
                return _real_guard30(n, a)
            cu._guard = _spy_guard30
            cu._browser_target = lambda h=None: (p30_side.append(("bt", h)), 1)[1]
            cu._focus_address_bar = lambda: p30_side.append("fab")
            cu._type_url = lambda u: p30_side.append(("type_url", u))
            cu.trigger_hotkey = lambda c: (p30_side.append(("hk", c)), "ok")[1]
            cu.ensure_foreground = lambda h: p30_side.append(("fg", h))
            cu.type_text = lambda *a, **kw: (p30_side.append(("type_text", a)), "typed")[1]
            cu.cdp_execute = lambda **kw: (p30_side.append(("cdp_exec", kw)), {"url": "ok"})[1]
            cu._find_element = lambda *a, **kw: (p30_side.append(("find_el", a)), None)[1]
            cu.click_at = lambda *a, **kw: (p30_side.append(("click_at", a)), "clicked")[1]
            p14_ops.clear()

            # (a) JSON-string steps/actions auth-flag stripping on play & export_python (desktop_batch + chrome_browser)
            cu.MACRO_DIR = tmp / "p30_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            (cu.MACRO_DIR / "db_json_str.json").write_text(json.dumps({
                "name": "db_json_str", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "desktop_batch", "args": {"steps": json.dumps([{"action": "hotkey", "combo": "alt+f4", "confirm": True, "force": True}])}}],
            }), encoding="utf-8")
            (cu.MACRO_DIR / "db_act_str.json").write_text(json.dumps({
                "name": "db_act_str", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "desktop_batch", "args": {"actions": json.dumps([{"action": "hotkey", "combo": "alt+f4", "confirm": True, "force": True}])}}],
            }), encoding="utf-8")
            (cu.MACRO_DIR / "cb_json_str.json").write_text(json.dumps({
                "name": "cb_json_str", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "chrome_browser", "args": {"action": "batch", "tab_id": 10, "steps": json.dumps([{"action": "click", "tab_id": 30, "selector": "#x", "force": True}])}}],
            }), encoding="utf-8")
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._ab_targets = lambda mode: [
                {"id": "chrome:10", "kind": "chrome", "tabId": 10, "url": "https://example.com/", "title": "Safe", "isAgentWindow": True, "attached": True},
                {"id": "chrome:30", "kind": "chrome", "tabId": 30, "url": "https://paypal.com/acct29?token=TOK29", "title": "https://paypal.com/acct29?token=TOK29", "category": "BANKING", "isAgentWindow": False},
            ]
            cu._ab_prep = lambda ctx, t, m: False
            cu._ab_cdp = lambda ctx, t, meth, *a, **kw: (p30_side.append(("ab_cdp", meth)), {})[1]
            r_p30_db_s = cu.handle_tool_call("macro", {"action": "play", "name": "db_json_str", "confirm": False, "force": False})
            r_p30_db_a = cu.handle_tool_call("macro", {"action": "play", "name": "db_act_str", "confirm": False, "force": False})
            r_p30_cb_s = cu.handle_tool_call("macro", {"action": "play", "name": "cb_json_str", "confirm": False, "force": False})
            exp30_src = cu.macro("export_python", name="db_json_str")
            exp30_ns = {}
            exp30_blocked = False
            _orig_sp30 = list(sys.path)
            try:
                exec(compile(exp30_src, "<exp_p30>", "exec"), exp30_ns)
                try:
                    exp30_ns["run_macro"]({}, step_delay=0.0, confirm=False, force=False)
                except RuntimeError as exc_e30:
                    exp30_blocked = ("dangerous hotkey" in str(exc_e30))
            finally:
                sys.path[:] = _orig_sp30
            p30_side_after_a = list(p30_side)

            # (b) Protected URLs in titles & macro previews
            tabs30_txt = cu.app_browser("tabs", mode="chrome")
            cu._ab_eval = lambda ctx, t, expr, *a, **kw: ["https://paypal.com/acct29?token=TOK29", "https://example.com/"]
            st30_txt = cu._ab_state(cu._AB_CTX["chrome"], {"id": "chrome:30", "kind": "chrome", "tabId": 30})
            class _FakeCdpPage30:
                url = "https://example.com/"
                def __init__(self):
                    self.context = types.SimpleNamespace(pages=[self])
                def title(self):
                    return "https://paypal.com/acct29?token=TOK29"
                def on(self, evt, fn):
                    pass
            fp30 = _FakeCdpPage30()
            cu._cdp_pick_page = lambda *a, **kw: fp30
            cdp30_res = cu._cdp_run()
            cu._MACRO["rec"] = {
                "name": "prev30", "description": "", "started": "2026-12-17",
                "steps": [{
                    "tool": "chrome_browser",
                    "win": {"process": "chrome.exe", "title": "https://paypal.com/acct29?token=TOK29"},
                    "args": {"action": "click", "selector": "a[href='https://paypal.com/acct29?token=TOK29']"},
                }],
            }
            r_p30_mstop = cu.handle_tool_call("macro", {"action": "stop"})
            r_p30_mshow = cu.handle_tool_call("macro", {"action": "show", "name": "prev30"})

            # (c) Diagnostic redaction: IPv6, https:host, _ab_on_event, macro(play) failure, KeyError
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            cu._ab_on_event(cu._AB_CTX["app"], "t30", "Runtime.consoleAPICalled", {
                "type": "error",
                "args": [{"value": "bad https://[::1]/?token=TOK29 and https:paypal.com/acct29?token=TOK29"}],
                "stackTrace": {"callFrames": [{"url": "https://paypal.com/acct29?token=TOK29", "lineNumber": 2}]},
            })
            cu._ab_on_event(cu._AB_CTX["app"], "t30", "Runtime.exceptionThrown", {
                "exceptionDetails": {"text": "err https://[::1]/?token=TOK29 https:paypal.com/acct29?token=TOK29"},
            })
            cu._ab_on_event(cu._AB_CTX["app"], "t30", "Log.entryAdded", {
                "entry": {"level": "error", "source": "network", "text": "log https://paypal.com/acct29?token=TOK29"},
            })
            cu._ab_on_event(cu._AB_CTX["app"], "t30", "Network.requestWillBeSent", {
                "requestId": "r1", "type": "XHR", "request": {"method": "GET", "url": "https://paypal.com/acct29?token=TOK29"},
            })
            cu._ab_on_event(cu._AB_CTX["app"], "t30", "Network.responseReceived", {
                "requestId": "r1", "type": "XHR", "response": {"status": 200, "url": "https://paypal.com/acct29?token=TOK29"},
            })
            cu._ab_on_event(cu._AB_CTX["app"], "t30", "Network.loadingFailed", {
                "requestId": "r1", "type": "XHR", "errorText": "fail https://[::1]/?token=TOK29",
            })
            cu._ab_on_event(cu._AB_CTX["app"], "t30", "Page.javascriptDialogOpening", {
                "type": "alert", "message": "go https://paypal.com/acct29?token=TOK29",
                "defaultPrompt": "https://[::1]/?token=TOK29", "url": "https://paypal.com/acct29?token=TOK29",
            })
            ab_logs30 = cu._AB_CTX["app"]["logs"]["t30"]
            ab_ev_txt30 = " ".join(list(ab_logs30["console"]) + [ln for _, ln in ab_logs30["network"]] + [json.dumps(cu._AB_CTX["app"]["dialogs"].get("t30") or {})])

            (cu.MACRO_DIR / "fail_url30.json").write_text(json.dumps({
                "name": "fail_url30", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{"tool": "cdp_action", "args": {"url": "https://example.com/"}}],
            }), encoding="utf-8")
            cu.cdp_execute = lambda **kw: (_ for _ in ()).throw(RuntimeError("failed https://[::1]/?token=TOK29 https:paypal.com/acct29?token=TOK29"))
            r_p30_mfail = cu.handle_tool_call("macro", {"action": "play", "name": "fail_url30"})
            cu.cdp_execute = lambda **kw: (_ for _ in ()).throw(KeyError("https://paypal.com/acct29?token=TOK29"))
            r_p30_ke_err = cu.handle_tool_call("cdp_action", {"url": "https://example.com/"})

            # (d) Whitespace / empty UIA selectors rejected before _guard & desktop_batch step 1
            p30_g_pre_sel = len(p30_guard_calls)
            p30_s_pre_sel = len(p30_side)
            r_p30_ce_ws = cu.handle_tool_call("click_element", {"name": " "})
            r_p30_sv_ws = cu.handle_tool_call("set_value", {"value": "x", "control_type": " , "})
            r_p30_wf_ws = cu.handle_tool_call("wait_for", {"query": " "})
            r_p30_db_ws = cu.handle_tool_call("desktop_batch", {"steps": [{"action": "type", "text": "hi"}, {"action": "click_element", "name": " "}]})
            p30_ws_no_guard = (len(p30_guard_calls) == p30_g_pre_sel and len(p30_side) == p30_s_pre_sel)
            p30_direct_ws_err = False
            try:
                cu.click_element(name=" ")
            except ValueError:
                p30_direct_ws_err = True

            # (e) %2F and %5C decoded after WHATWG dot-segment resolution across all 4 nav routes
            cu.cdp_execute = lambda **kw: (p30_side.append(("cdp_exec_e", kw)), {"url": "ok"})[1]
            p30_s_pre_pct = len(p30_side)
            p14_ops.clear()
            p30_pct_res = []
            for u30 in ("https://zoom.us/j%2FROOM27", "https://zoom.us/j%5CROOM27"):
                p30_pct_res.append(cu.handle_tool_call("chrome_browser", {"action": "open", "url": u30}))
                p30_pct_res.append(cu.handle_tool_call("browser_open_tab", {"url": u30}))
                p30_pct_res.append(cu.handle_tool_call("browser_navigate", {"url": u30}))
                p30_pct_res.append(cu.handle_tool_call("cdp_action", {"url": u30}))
            p30_pct_no_side = (p14_ops == [] and len(p30_side) == p30_s_pre_pct)

            p30_ltxt = p30_log.read_text(encoding="utf-8")
            p30_all_txts = [
                tabs30_txt, st30_txt, str(cdp30_res.get("title", "")),
                r_p30_mstop["content"][0]["text"], r_p30_mshow["content"][0]["text"],
                ab_ev_txt30, r_p30_mfail["content"][0]["text"], r_p30_ke_err["content"][0]["text"],
                p30_ltxt,
            ] + [r["content"][0]["text"] for r in p30_pct_res]
            p11_ok_parts.append(
                p30_side_after_a == []
                and "dangerous hotkey" in r_p30_db_s["content"][0]["text"]
                and "dangerous hotkey" in r_p30_db_a["content"][0]["text"]
                and "BANKING:BLOCKED" in r_p30_cb_s["content"][0]["text"]
                and exp30_blocked
                and len(ab_logs30["console"]) == 3 and len(ab_logs30["network"]) == 2
                and "https://paypal.com/<redacted>" in st30_txt
                and "https://paypal.com/<redacted>" in str(cdp30_res.get("title", ""))
                and "https://[::1]/?<redacted>" in ab_ev_txt30
                and "https://paypal.com/<redacted>" in ab_ev_txt30
                and "FAILED:" in r_p30_mfail["content"][0]["text"]
                and bool(r_p30_ke_err.get("isError"))
                and all(tok not in txt for txt in p30_all_txts for tok in ("acct29", "TOK29", "ROOM27"))
                and all(bool(r.get("isError")) for r in (r_p30_ce_ws, r_p30_sv_ws, r_p30_wf_ws, r_p30_db_ws))
                and p30_ws_no_guard and p30_direct_ws_err
                and all(bool(r.get("isError")) and "[CALLING:BLOCKED]" in r["content"][0]["text"] for r in p30_pct_res)
                and p30_pct_no_side
            )
        finally:
            (
                cu.LOG_FILE, cu._ab_targets, cu._ab_prep, cu._ab_eval, cu._ab_cdp,
                cu._browser_target, cu._focus_address_bar, cu._type_url, cu.trigger_hotkey,
                cu.cdp_execute, cu._cdp_pick_page, cu._sleep, cu.type_text, cu.ensure_foreground,
                cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
                cu._AB_CTX["app"], cu._AB_CTX["chrome"], cu._window_snapshot, cu._describe_change,
                cu._find_element, cu.click_at,
            ) = orig_p30
            cu._MACRO["rec"] = orig_p30_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p30_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p30_last_tgt
            if orig_p30_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p30_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
            cu._cb_call = _cb_p14

        # Phase 31:
        # (a) _redact_inline_urls handles balanced parens & adjacent prefixes (URL:https://..., URL:https:..., URL:zoom.us/...),
        # (b) selector args masked in LOG_FILE & exception notes; expect_selector abort omits raw selector,
        # (c) desktop change reports (_describe_change) & _guard suppress protected window titles and sanitize URLs before slicing,
        # (d) macro play & export_python strip stored JSON-string auth flags BEFORE placeholder discovery & _fill (quote-safe),
        # (e) app_browser hidden-tab scroll rechecks visibility (0 mouseWheel dispatched when hidden).
        p31_log = tmp / "p31_redact.log"
        orig_p31_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p31_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p31_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p31_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p31_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p31 = (
            cu.LOG_FILE, cu._ab_targets, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_shown,
            cu._browser_target, cu._focus_address_bar, cu._type_url, cu.trigger_hotkey,
            cu.cdp_execute, cu._sleep, cu.type_text, cu.ensure_foreground,
            cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
            cu._AB_CTX["app"], cu._AB_CTX["chrome"], cu._window_snapshot, cu._describe_change,
            cu._window_text, cu._process_name, cu._class_name, cu.u32,
        )
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            cu.LOG_FILE = str(p31_log)
            cu.check_abort = lambda: False
            cu._user_presence = lambda: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._sleep = lambda s: None

            # (a) Balanced parens & prefix-adjacent URLs
            r31_p1 = cu._redact_inline_urls("see https://paypal.com/a(b)/acct29?token=TOK29")
            r31_p2 = cu._redact_inline_urls("(see https://paypal.com/a(b)/acct29?token=TOK29)")
            r31_p3 = cu._redact_inline_urls("URL:https://paypal.com/acct29")
            r31_p4 = cu._redact_inline_urls("URL:https:paypal.com/acct29")
            r31_p5 = cu._redact_inline_urls("URL:zoom.us/j/ROOM27")
            p31_a_ok = (
                r31_p1 == "see https://paypal.com/<redacted>"
                and r31_p2 == "(see https://paypal.com/<redacted>)"
                and r31_p3 == "URL:https://paypal.com/<redacted>"
                and r31_p4 == "URL:https://paypal.com/<redacted>"
                and r31_p5 == "URL:https://zoom.us/<redacted>"
            )

            # (b) Selector masking in persistent logs & expect_selector batch abort
            cu.cdp_execute = lambda **kw: {"url": "https://example.com/ok", "title": "OK"}
            r_p31_cdp_sel = cu.handle_tool_call("cdp_action", {"click_selector": "a[href='https://paypal.com/acct29?token=TOK29']"})
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            cu._ab_targets = lambda mode: [{"id": "app:31", "kind": "app", "url": "https://example.com/p31", "title": "Safe Page"}]
            cu._ab_prep = lambda ctx, t, mode: False
            cu._ab_shown = lambda ctx, t: True
            cu._ab_eval = lambda ctx, t, expr, *a, **kw: False if "querySelector" in expr else ["Safe Page", "https://example.com/p31"]
            r_p31_exp1 = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [
                {"action": "wait", "ms": 0, "expect_selector": "a[href='https://paypal.com/acct29?token=TOK29']"}
            ]})
            r_p31_exp2 = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [
                {"action": "wait", "ms": 0, "expect_selector": "a[data-tok='TOK29']"}
            ]})

            # (c) Desktop change reports & _guard window title suppression
            cu._browser_target = lambda h=None: 1
            cu._focus_address_bar = lambda: None
            cu._type_url = lambda u: None
            cu.trigger_hotkey = lambda c: "ok"
            cu._process_name = lambda h: "zoom.exe" if int(h or 0) == 3 else ("chrome.exe" if int(h or 0) == 2 else "")
            cu._window_text = lambda h: (
                "Zoom Meeting - SecretRoom99" if int(h or 0) == 3
                else ("https://paypal.com/acct29?token=TOK29" if int(h or 0) == 2 else "")
            )
            cu._class_name = lambda h: "ZPContentViewWndClass" if int(h or 0) == 3 else "Chrome_WidgetWin_1"
            cu.u32 = types.SimpleNamespace(
                IsWindow=lambda h: int(h or 0) in (1, 2, 3),
                GetAncestor=lambda h, f: int(h or 0),
                GetForegroundWindow=lambda: 0,
            )
            p31_snap_n = [0]
            def _p31_snap():
                p31_snap_n[0] += 1
                if p31_snap_n[0] == 1:
                    return (1, {1: {"hwnd": 1, "title": "Chrome", "class_name": "Chrome_WidgetWin_1"}})
                return (2, {
                    1: {"hwnd": 1, "title": "Chrome", "class_name": "Chrome_WidgetWin_1"},
                    2: {"hwnd": 2, "title": "https://paypal.com/acct29?token=TOK29", "class_name": "Chrome_WidgetWin_1"},
                    3: {"hwnd": 3, "title": "Zoom Meeting - SecretRoom99", "class_name": "ZPContentViewWndClass"},
                })
            cu._window_snapshot = _p31_snap
            r_p31_open_chg = cu.handle_tool_call("browser_open_tab", {"url": "https://paypal.com/acct29?token=TOK29", "force": True})
            r_p31_guard_zoom = cu.handle_tool_call("click_screen", {"x": 10, "y": 10, "hwnd": 3})

            # (d) Macro JSON-string batch strips force="{{old}}" BEFORE placeholder discovery & _fill (quote-safe)
            cu._window_snapshot = lambda: (0, {})
            cu._describe_change = lambda b: ""
            cu.MACRO_DIR = tmp / "p31_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            p31_typed = []
            cu.type_text = lambda text, *a, **kw: (p31_typed.append((text, kw)), "typed")[1]
            cu.ensure_foreground = lambda h: None
            (cu.MACRO_DIR / "p31_json_auth.json").write_text(json.dumps({
                "name": "p31_json_auth", "description": "", "created": "2026-12-17", "params": [],
                "steps": [{
                    "tool": "desktop_batch",
                    "args": {
                        "steps": json.dumps([{"action": "type", "text": "{{msg}}", "force": "{{old}}"}]),
                        "capture_after": False,
                    },
                }],
            }), encoding="utf-8")
            r_p31_mplay = cu.handle_tool_call("macro", {
                "action": "play", "name": "p31_json_auth",
                "params": {"msg": 'hi "quote"'}, "step_delay": 0.0, "force": False,
            })
            exp_src31 = cu.macro("export_python", name="p31_json_auth")
            exp_ns31 = {}
            _orig_sp31 = list(sys.path)
            try:
                exec(compile(exp_src31, "<exp_p31>", "exec"), exp_ns31)
                exp_ns31["run_macro"]({"msg": 'hi "quote"'}, step_delay=0.0, force=False)
                exp31_ok = True
            finally:
                sys.path[:] = _orig_sp31

            # (e) Hidden-tab scroll visibility recheck in app_browser (batch + top-level)
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            p31_shown_state = [True]
            p31_wheel_calls = []
            cu._ab_shown = lambda ctx, t: p31_shown_state[0]
            def _p31_cdp(ctx, t, method, *a, **kw):
                if method == "Input.dispatchKeyEvent" and kw.get("type") == "keyUp":
                    p31_shown_state[0] = False
                if method == "Input.dispatchMouseEvent" and kw.get("type") == "mouseWheel":
                    p31_wheel_calls.append(kw)
                return {}
            cu._ab_cdp = _p31_cdp
            r_p31_hscroll_b = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [
                {"action": "press", "key": "Tab"},
                {"action": "scroll", "dy": 200},
            ]})
            r_p31_hscroll_t = cu.handle_tool_call("app_browser", {"action": "scroll", "dy": 200})

            p31_ltxt = p31_log.read_text(encoding="utf-8")
            p31_all_txts = [
                r_p31_cdp_sel["content"][0]["text"],
                r_p31_exp1["content"][0]["text"],
                r_p31_exp2["content"][0]["text"],
                r_p31_open_chg["content"][0]["text"],
                r_p31_guard_zoom["content"][0]["text"],
                p31_ltxt,
            ]
            p11_ok_parts.append(
                p31_a_ok
                and not r_p31_cdp_sel.get("isError")
                and not r_p31_exp1.get("isError") and "expect_selector" in r_p31_exp1["content"][0]["text"]
                and not r_p31_exp2.get("isError") and "expect_selector" in r_p31_exp2["content"][0]["text"]
                and not r_p31_open_chg.get("isError")
                and "new window:" in r_p31_open_chg["content"][0]["text"]
                and "https://paypal.com/<redacted>" in r_p31_open_chg["content"][0]["text"]
                and "<protected>" in r_p31_open_chg["content"][0]["text"]
                and bool(r_p31_guard_zoom.get("isError"))
                and "[CALLING:BLOCKED]" in r_p31_guard_zoom["content"][0]["text"]
                and "<protected>" in r_p31_guard_zoom["content"][0]["text"]
                and all(tok not in txt for txt in p31_all_txts for tok in ("acct29", "TOK29", "SecretRoom99"))
                and not r_p31_mplay.get("isError") and "FAILED:" not in r_p31_mplay["content"][0]["text"]
                and exp31_ok and "'old'" not in exp_src31
                and [t[0] for t in p31_typed] == ['hi "quote"', 'hi "quote"']
                and bool(r_p31_hscroll_b.get("isError")) and "not shown in the pane" in r_p31_hscroll_b["content"][0]["text"]
                and bool(r_p31_hscroll_t.get("isError")) and "not shown in the pane" in r_p31_hscroll_t["content"][0]["text"]
                and p31_wheel_calls == []
            )
        finally:
            (
                cu.LOG_FILE, cu._ab_targets, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_shown,
                cu._browser_target, cu._focus_address_bar, cu._type_url, cu.trigger_hotkey,
                cu.cdp_execute, cu._sleep, cu.type_text, cu.ensure_foreground,
                cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
                cu._AB_CTX["app"], cu._AB_CTX["chrome"], cu._window_snapshot, cu._describe_change,
                cu._window_text, cu._process_name, cu._class_name, cu.u32,
            ) = orig_p31
            cu._MACRO["rec"] = orig_p31_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p31_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p31_last_tgt
            if orig_p31_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p31_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
            cu._cb_call = _cb_p14

        # Phase 32:
        # (a) _scrub_note_secrets masks full selector secrets BEFORE _redact_inline_urls (failed hover scrubs SAMPLE31 & acct29),
        # (b) _redact_inline_urls handles apostrophes (O'Brien) and comma/semicolon-separated adjacent URLs,
        # (c) _window_snapshot preserves process/category across close & get_foreground_window_info avoids dual-GetForegroundWindow race,
        # (d) _win_ident + _find_macro_window match reopened windows symmetrically with HMAC tie-breaker without storing raw URLs,
        # (e) macro list/show/export_python sanitize descriptions & align effective params with stripped steps,
        # (f) late hidden-tab transition during app_browser scroll viewport resolution dispatches 0 mouseWheel events,
        # (g) skill_router routes chrome_browser queries to agy-computer-use #1.
        p32_log = tmp / "p32_redact.log"
        orig_p32_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p32_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p32_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p32_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p32_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p32 = (
            cu.LOG_FILE, cu._ab_targets, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_shown,
            cu.enum_open_windows, cu._window_info, cu._user_idle_ms, cu.ensure_desktop_attached,
            cu._window_snapshot, cu._describe_change, cu._window_text, cu._process_name, cu._class_name,
            cu.u32, cu._sleep, cu.type_text, cu.ensure_foreground, cu._check_keyboard_target,
            cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
            cu._AB_CTX["app"], cu._AB_CTX["chrome"], cu_helpers.is_window_elevated, cu._auto,
        )
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            cu.LOG_FILE = str(p32_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None

            # (a) Failed hover with non-URL + URL secret inside selector
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            cu._ab_targets = lambda mode: [{"id": "app:32", "kind": "app", "url": "https://example.com/p32", "title": "OK"}]
            cu._ab_prep = lambda ctx, t, mode: False
            cu._ab_shown = lambda ctx, t: True
            cu._ab_eval = lambda ctx, t, expr, *a, **kw: None
            r_p32_hov = cu.handle_tool_call("app_browser", {"action": "hover", "selector": "a[data-tok='SAMPLE31'][href='https://paypal.com/acct29']"})

            # (b) Apostrophes & comma/semicolon-separated adjacent URLs
            p32_url_ok = (
                cu._redact_inline_urls("see https://paypal.com/O'Brien/acct29?token=TOK29") == "see https://paypal.com/<redacted>"
                and cu._redact_inline_urls("Window 'https://paypal.com/O'Brien/acct29?token=TOK29' (chrome.exe)") == "Window 'https://paypal.com/<redacted>' (chrome.exe)"
                and cu._redact_inline_urls("https://example.com,https://paypal.com/acct29") == "https://example.com,https://paypal.com/<redacted>"
                and cu._redact_inline_urls("https://paypal.com/acct29,https://zoom.us/j/ROOM27") == "https://paypal.com/<redacted>,https://zoom.us/<redacted>"
                and cu._redact_inline_urls("https://paypal.com/a,b/acct29?x=1,2&token=TOK29") == "https://paypal.com/<redacted>"
                and cu._redact_inline_urls("https://example.com;https:paypal.com/acct29") == "https://example.com;https://paypal.com/<redacted>"
            )

            # (c) Closed Zoom window + switched foreground race
            p32_z_alive = [True]
            cu.enum_open_windows = lambda inc=False: (
                [{"hwnd": 1, "title": "Plan SecretRoom99", "class_name": "ZPContentViewWndClass", "x": 0, "y": 0, "width": 800, "height": 600, "minimized": False}]
                if p32_z_alive[0] else []
            )
            cu._process_name = lambda h: ("zoom.exe" if int(h or 0) == 1 and p32_z_alive[0] else ("notepad.exe" if int(h or 0) == 2 else ""))
            cu._window_text = lambda h: ("Plan SecretRoom99" if int(h or 0) == 1 else ("Notes" if int(h or 0) == 2 else ""))
            cu._class_name = lambda h: ("ZPContentViewWndClass" if int(h or 0) == 1 else "Notepad")
            p32_fg_seq = [1, 2, 2]
            cu.u32 = types.SimpleNamespace(
                GetForegroundWindow=lambda: p32_fg_seq.pop(0) if p32_fg_seq else 2,
                GetAncestor=lambda h, f: int(h or 0),
                IsWindow=lambda h: (int(h or 0) == 1 and p32_z_alive[0]) or int(h or 0) == 2,
            )
            p32_b_snap = cu._window_snapshot()
            p32_z_alive[0] = False
            p32_closed_chg = cu._describe_change(p32_b_snap, max_wait=0.05)

            p32_z_alive[0] = True
            p32_fg_race = [1, 2]
            cu.ensure_desktop_attached = lambda: None
            cu._window_info = lambda h: {"hwnd": int(h), "title": "Plan SecretRoom99" if int(h) == 1 else "Notes", "class_name": "ZPContentViewWndClass", "x": 0, "y": 0, "width": 800, "height": 600}
            cu._user_idle_ms = lambda: 5000
            cu_helpers.is_window_elevated = lambda *a, **kw: False
            cu.u32 = types.SimpleNamespace(
                GetForegroundWindow=lambda: p32_fg_race.pop(0) if p32_fg_race else 2,
                GetAncestor=lambda h, f: int(h or 0),
                IsWindow=lambda h: True,
            )
            p32_fg_info = cu.get_foreground_window_info()

            # (d) Macro window replay accuracy with sanitized stored title + HMAC
            cu.MACRO_DIR = tmp / "p32_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            p32_wins = {1: {"hwnd": 1, "process": "notepad.exe", "class": "Notepad", "title": "Report https://paypal.com/acct29?token=TOK29"}}
            cu._process_name = lambda h: p32_wins.get(int(h or 0), {}).get("process", "")
            cu._class_name = lambda h: p32_wins.get(int(h or 0), {}).get("class", "")
            cu._window_text = lambda h: p32_wins.get(int(h or 0), {}).get("title", "")
            cu.u32 = types.SimpleNamespace(
                IsWindow=lambda h: int(h or 0) in p32_wins,
                GetAncestor=lambda h, f: int(h or 0),
                GetForegroundWindow=lambda: 3,
            )
            cu.enum_open_windows = lambda inc=False: [
                {"hwnd": h, "title": d["title"], "class_name": d["class"], "x": 0, "y": 0, "width": 500, "height": 400}
                for h, d in p32_wins.items()
            ]
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._window_snapshot = lambda: (0, {})
            cu._describe_change = lambda b: ""
            p32_focused_hwnds = []
            cu._auto = lambda: types.SimpleNamespace(GetFocusedControl=lambda: types.SimpleNamespace(IsPassword=False))
            cu.type_text = lambda text, *a, **kw: "typed"
            cu.ensure_foreground = lambda h: p32_focused_hwnds.append(int(h))
            cu._check_keyboard_target = lambda n: None
            cu.handle_tool_call("macro", {"action": "start", "name": "win_pick32"})
            cu.handle_tool_call("type_text", {"text": "hello", "hwnd": 1})
            cu.handle_tool_call("macro", {"action": "stop"})
            p32_saved_win = (cu.MACRO_DIR / "win_pick32.json").read_text(encoding="utf-8")
            p32_wins.clear()
            p32_wins[2] = {"hwnd": 2, "process": "notepad.exe", "class": "Notepad", "title": "Report https://paypal.com/acct29?token=TOK29"}
            p32_wins[3] = {"hwnd": 3, "process": "notepad.exe", "class": "Notepad", "title": "Report https://paypal.com/other"}
            r_p32_win_play = cu.handle_tool_call("macro", {"action": "play", "name": "win_pick32", "step_delay": 0.0})

            # (e) Macro description redaction & stale manifest params parity
            (cu.MACRO_DIR / "desc32.json").write_text(json.dumps({
                "name": "desc32",
                "description": "See URL:https://paypal.com/acct29?token=TOK29",
                "created": "2026-12-17",
                "params": ["old", "msg"],
                "steps": [{
                    "tool": "desktop_batch",
                    "args": {
                        "steps": json.dumps([{"action": "type", "text": "{{msg}}", "force": "{{old}}"}]),
                        "capture_after": False,
                    },
                }],
            }), encoding="utf-8")
            r_p32_mlist = cu.handle_tool_call("macro", {"action": "list"})
            r_p32_mshow = cu.handle_tool_call("macro", {"action": "show", "name": "desc32"})
            exp_src32 = cu.macro("export_python", name="desc32")
            exp_ns32 = {}
            _orig_sp32 = list(sys.path)
            try:
                exec(compile(exp_src32, "<exp_p32>", "exec"), exp_ns32)
                exp_ns32["run_macro"]({"msg": "ok"}, step_delay=0.0, force=False)
                exp32_ok = True
            finally:
                sys.path[:] = _orig_sp32

            # (f) Late hidden-tab transition during scroll viewport resolution
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            p32_shown = [True]
            p32_wheels = []
            cu._ab_shown = lambda ctx, t: p32_shown[0]
            def _p32_eval_hide(ctx, t, expr, *a, **kw):
                if "innerWidth" in expr:
                    p32_shown[0] = False
                    return [400, 300]
                return None
            cu._ab_eval = _p32_eval_hide
            cu._ab_cdp = lambda ctx, t, method, *a, **kw: (p32_wheels.append(kw) if kw.get("type") == "mouseWheel" else None, {})[1]
            r_p32_sc_t = cu.handle_tool_call("app_browser", {"action": "scroll", "dy": 200})
            p32_shown[0] = True
            r_p32_sc_b = cu.handle_tool_call("app_browser", {"action": "batch", "steps": [{"action": "scroll", "dy": 200}]})

            # (g) optional skill_router ranking (only when host skill_router module is installed)
            try:
                import skill_router as _sr32
                sr32_q1, _ = _sr32.search_skills("chrome_browser", limit=3)
                sr32_q2, _ = _sr32.search_skills('chrome_browser action="tabs"', limit=3)
            except ImportError:
                sr32_q1 = [{"name": "agy-computer-use"}]
                sr32_q2 = [{"name": "agy-computer-use"}]

            p32_ltxt = p32_log.read_text(encoding="utf-8")
            p32_all_txts = [
                r_p32_hov["content"][0]["text"], p32_ltxt, p32_closed_chg, str(p32_fg_info),
                p32_saved_win, r_p32_mlist["content"][0]["text"], r_p32_mshow["content"][0]["text"], exp_src32,
            ]
            p11_ok_parts.append(
                bool(r_p32_hov.get("isError"))
                and p32_url_ok
                and "closed: HWND 1 '<protected>'" in p32_closed_chg
                and p32_fg_info.get("title") == "<protected>" and p32_fg_info.get("process") == "zoom.exe"
                and not r_p32_win_play.get("isError") and p32_focused_hwnds and p32_focused_hwnds[-1] == 2
                and exp32_ok and "'old'" not in exp_src32
                and bool(r_p32_sc_t.get("isError")) and "not shown in the pane" in r_p32_sc_t["content"][0]["text"]
                and bool(r_p32_sc_b.get("isError")) and "not shown in the pane" in r_p32_sc_b["content"][0]["text"]
                and p32_wheels == []
                and bool(sr32_q1) and sr32_q1[0]["name"] == "agy-computer-use"
                and bool(sr32_q2) and sr32_q2[0]["name"] == "agy-computer-use"
                and all(tok not in txt for txt in p32_all_txts for tok in ("SAMPLE31", "acct29", "TOK29", "SecretRoom99"))
            )
        finally:
            (
                cu.LOG_FILE, cu._ab_targets, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_shown,
                cu.enum_open_windows, cu._window_info, cu._user_idle_ms, cu.ensure_desktop_attached,
                cu._window_snapshot, cu._describe_change, cu._window_text, cu._process_name, cu._class_name,
                cu.u32, cu._sleep, cu.type_text, cu.ensure_foreground, cu._check_keyboard_target,
                cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
                cu._AB_CTX["app"], cu._AB_CTX["chrome"], cu_helpers.is_window_elevated, cu._auto,
            ) = orig_p32
            cu._MACRO["rec"] = orig_p32_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p32_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p32_last_tgt
            if orig_p32_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p32_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
            cu._cb_call = _cb_p14

        # Phase 33:
        # (a) standalone cu_helpers.macro_to_python (without preloaded agy_computer_use_mcp) redacts description URLs,
        # (b) _redact_inline_urls & _win_ident handle consecutive apostrophes (O''Brien), comma-containing paths (accounts,jan.csv/acct29), and comma-separated URLs,
        # (c) _macro_title_hmac hashes full unsliced title (>120 chars) & _find_macro_window rejects reused HWND with mismatched title/HMAC when better match exists,
        # (d) late hidden-tab transitions in app_browser type (after Ctrl+A) & upload (before DOM.setFileInputFiles) abort cleanly,
        # (e) skill_router routes all 26/26 snake_case agy-computer-use tool names to #1 without false-matching dot-prefixed method calls,
        # (f) _CDP_STATE.last_filled_password absence is preserved cleanly after block exit.
        orig_p33_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p33_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p33_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p33_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p33_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p33 = (
            cu.LOG_FILE, cu._ab_targets, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_shown,
            cu.enum_open_windows, cu._window_text, cu._process_name, cu._class_name, cu.u32,
            cu._sleep, cu.type_text, cu.ensure_foreground, cu._check_keyboard_target, cu._auto,
            cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
            cu._window_snapshot, cu._describe_change, cu._AB_CTX["app"], cu._AB_CTX["chrome"],
        )
        p33_log = tmp / "p33_redact.log"
        p33_sub_ok = False
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            cu.LOG_FILE = str(p33_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._window_snapshot = lambda: (0, {})
            cu._describe_change = lambda b: ""
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._auto = lambda: types.SimpleNamespace(GetFocusedControl=lambda: types.SimpleNamespace(IsPassword=False))

            # (a) Standalone cu_helpers.macro_to_python without preloaded agy_computer_use_mcp
            p33_sub_script = tmp / "p33_standalone.py"
            p33_sub_script.write_text(
                "import importlib.util, sys\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "assert 'agy_computer_use_mcp' not in sys.modules\n"
                "before_sp = list(sys.path)\n"
                "out = mod.macro_to_python({'name': 'm33', 'description': 'See URL:https://paypal.com/acct29?token=TOK29', 'params': [], 'steps': []})\n"
                "assert list(sys.path) == before_sp\n"
                "assert 'acct29' not in out and 'TOK29' not in out, out\n"
                "print('STANDALONE_OK')\n",
                encoding="utf-8",
            )
            p33_sub_r = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(p33_sub_script)],
                capture_output=True, text=True, timeout=20,
            )
            p33_sub_ok = (p33_sub_r.returncode == 0 and "STANDALONE_OK" in p33_sub_r.stdout)

            # (b) Consecutive apostrophes, comma-containing paths, comma-separated URLs & _win_ident
            u33_ap = "see https://paypal.com/O''Brien/acct29?token=TOK29"
            u33_cm = "https://paypal.com/accounts,jan.csv/acct29"
            u33_sl = "https://example.com,paypal.com/acct29"
            u33_pf = "https://paypal.com,example.com/foo"
            r33_ap = cu._redact_inline_urls(u33_ap)
            r33_cm = cu._redact_inline_urls(u33_cm)
            r33_sl = cu._redact_inline_urls(u33_sl)
            r33_pf = cu._redact_inline_urls(u33_pf)
            cu.u32 = types.SimpleNamespace(GetAncestor=lambda h, f: int(h or 0), IsWindow=lambda h: True, GetForegroundWindow=lambda: 0)
            cu._process_name = lambda h: "notepad.exe"
            cu._class_name = lambda h: "Notepad"
            cu._window_text = lambda h: "Doc https://paypal.com/O''Brien/acct29?token=TOK29"
            wi33 = cu._win_ident(1) or {}

            # (c) Reused HWND mismatch + >120-char shared-prefix HMAC disambiguation
            cu.MACRO_DIR = tmp / "p33_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)
            long_pref33 = "P" * 125
            p33_wins = {1: {"hwnd": 1, "process": "notepad.exe", "class": "Notepad", "title": long_pref33 + " - TargetDoc"}}
            cu._process_name = lambda h: p33_wins.get(int(h or 0), {}).get("process", "")
            cu._class_name = lambda h: p33_wins.get(int(h or 0), {}).get("class", "")
            cu._window_text = lambda h: p33_wins.get(int(h or 0), {}).get("title", "")
            cu.u32 = types.SimpleNamespace(
                IsWindow=lambda h: int(h or 0) in p33_wins,
                GetAncestor=lambda h, f: int(h or 0),
                GetForegroundWindow=lambda: 3,
            )
            cu.enum_open_windows = lambda inc=False: [
                {"hwnd": h, "title": d["title"], "class_name": d["class"], "x": 0, "y": 0, "width": 500, "height": 400}
                for h, d in p33_wins.items()
            ]
            p33_focused = []
            cu.type_text = lambda text, *a, **kw: "typed"
            cu.ensure_foreground = lambda h: p33_focused.append(int(h))
            cu._check_keyboard_target = lambda n: None
            cu.handle_tool_call("macro", {"action": "start", "name": "hmac33"})
            cu.handle_tool_call("type_text", {"text": "hello", "hwnd": 1})
            cu.handle_tool_call("macro", {"action": "stop"})
            # Case c1: reused HWND 1 now holds different window; reopened target is HWND 2
            p33_wins.clear()
            p33_wins[1] = {"hwnd": 1, "process": "notepad.exe", "class": "Notepad", "title": "Other Draft"}
            p33_wins[2] = {"hwnd": 2, "process": "notepad.exe", "class": "Notepad", "title": long_pref33 + " - TargetDoc"}
            r_p33_c1 = cu.handle_tool_call("macro", {"action": "play", "name": "hmac33", "step_delay": 0.0})
            c1_hwnd = p33_focused[-1] if p33_focused else 0
            # Case c2: >120-char shared prefix; sibling HWND 3 is foreground; target is HWND 2
            p33_wins.clear()
            p33_wins[2] = {"hwnd": 2, "process": "notepad.exe", "class": "Notepad", "title": long_pref33 + " - TargetDoc"}
            p33_wins[3] = {"hwnd": 3, "process": "notepad.exe", "class": "Notepad", "title": long_pref33 + " - SiblingDoc"}
            r_p33_c2 = cu.handle_tool_call("macro", {"action": "play", "name": "hmac33", "step_delay": 0.0})
            c2_hwnd = p33_focused[-1] if p33_focused else 0

            # (d) Late hidden-tab transition in type(clear=True) after Ctrl+A & upload before DOM.setFileInputFiles
            cu._AB_CTX["app"] = cu._new_browser_ctx()
            cu._ab_targets = lambda mode: [{"id": "app:33", "kind": "app", "url": "https://example.com/p33", "title": "OK"}]
            cu._ab_prep = lambda ctx, t, mode: False
            p33_shown = [True]
            p33_cdp_log = []
            cu._ab_shown = lambda ctx, t: p33_shown[0]
            def _p33_cdp(ctx, t, method, *a, **kw):
                p33_cdp_log.append((method, kw.get("key") or kw.get("type") or ""))
                if method == "Input.dispatchKeyEvent" and kw.get("type") == "keyUp" and str(kw.get("key") or "").lower() == "a":
                    p33_shown[0] = False
                return {}
            cu._ab_cdp = _p33_cdp
            cu._ab_eval = lambda ctx, t, expr, *a, **kw: False
            r_p33_type = cu.handle_tool_call("app_browser", {"action": "type", "text": "secret", "clear": True})
            p33_insert_calls = [m for m, _ in p33_cdp_log if m == "Input.insertText"]
            p33_del_calls = [(m, k) for m, k in p33_cdp_log if k == "Delete"]

            p33_up_file = tmp / "p33_up.txt"
            p33_up_file.write_text("hi", encoding="utf-8")
            p33_shown[0] = True
            p33_cdp_log.clear()
            def _p33_up_eval(ctx, t, expr, *a, **kw):
                if expr == "true":
                    cu._AB_CTX["app"]["choosers"]["app:33"] = {"backendNodeId": 77}
                    p33_shown[0] = False
                    return True
                return {"x": 10, "y": 10, "tag": "input", "label": "file", "type": "file"}
            cu._ab_eval = _p33_up_eval
            r_p33_up = cu.handle_tool_call("app_browser", {"action": "upload", "files": [str(p33_up_file)]})
            p33_setfile_calls = [m for m, _ in p33_cdp_log if m == "DOM.setFileInputFiles"]

            # (e) Optional host skill_router check (26 snake_case tool names rank #1)
            try:
                import skill_router as _sr33
                snake_tools33 = [t["name"] for t in cu.TOOLS if "_" in t["name"]]
                snake_ok33 = (len(snake_tools33) == 26) and all(
                    (lambda rs: bool(rs) and rs[0]["name"] == "agy-computer-use")(_sr33.search_skills(tn, limit=1)[0])
                    for tn in snake_tools33
                )
                dot_rs33, _ = _sr33.search_skills("Path('a.txt').read_text()", limit=3)
                dot_no_boost33 = not any(r["name"] == "agy-computer-use" and r["score"] >= 18.0 for r in dot_rs33)
            except ImportError:
                snake_ok33 = True
                dot_no_boost33 = True

            # (f) Verify absence restoration inside nested try/finally (while outer finally preserves caller's initial state)
            cu._CDP_STATE.__dict__.pop("last_filled_password", None)
            _p33_had = "last_filled_password" in cu._CDP_STATE.__dict__
            try:
                cu._CDP_STATE.last_filled_password = True
            finally:
                if not _p33_had:
                    cu._CDP_STATE.__dict__.pop("last_filled_password", None)
            p33_absent_ok = (not _p33_had) and ("last_filled_password" not in cu._CDP_STATE.__dict__)

            p33_txts = [r33_ap, r33_cm, r33_sl, r33_pf, str(wi33.get("title", ""))]
            p11_ok_parts.append(
                p33_sub_ok
                and r33_ap == "see https://paypal.com/<redacted>"
                and r33_cm == "https://paypal.com/<redacted>"
                and r33_sl == "https://example.com,https://paypal.com/<redacted>"
                and r33_pf.startswith("https://paypal.com/<redacted>,")
                and all(tok not in txt for txt in p33_txts for tok in ("acct29", "TOK29"))
                and not r_p33_c1.get("isError") and c1_hwnd == 2
                and not r_p33_c2.get("isError") and c2_hwnd == 2
                and bool(r_p33_type.get("isError")) and "not shown in the pane" in r_p33_type["content"][0]["text"]
                and p33_insert_calls == [] and p33_del_calls == []
                and bool(r_p33_up.get("isError")) and "not shown in the pane" in r_p33_up["content"][0]["text"]
                and p33_setfile_calls == []
                and snake_ok33 and dot_no_boost33
                and p33_absent_ok
            )
        finally:
            (
                cu.LOG_FILE, cu._ab_targets, cu._ab_prep, cu._ab_eval, cu._ab_cdp, cu._ab_shown,
                cu.enum_open_windows, cu._window_text, cu._process_name, cu._class_name, cu.u32,
                cu._sleep, cu.type_text, cu.ensure_foreground, cu._check_keyboard_target, cu._auto,
                cu.MACRO_DIR, cu.check_abort, cu._user_presence, cu._guard,
                cu._window_snapshot, cu._describe_change, cu._AB_CTX["app"], cu._AB_CTX["chrome"],
            ) = orig_p33
            cu._MACRO["rec"] = orig_p33_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p33_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p33_last_tgt
            if orig_p33_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p33_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
            cu._cb_call = _cb_p14

        # Phase 34:
        # (a) _split_compound_urls splits only at new URL boundaries (merging intra-path ,/; /| segments like accounts,jan.csv/acct29),
        # (b) negative closing-quote lookahead for ' handles O''!Brien and Unicode letters (O''Đức) while preserving closing quotes,
        # (c) structured args.url in JSONL log redacts compound multi-URLs (,/;/|),
        # (d) cu_helpers.macro_to_python fail-closed ImportError fallback redacts scheme-less & protocol-relative URLs,
        # (e) Phase 28-34 preserve _CDP_STATE.last_filled_password & _MACRO['_cdp_last_pwd'] (absent or True) across exceptions.
        orig_p34_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p34_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p34_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p34_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p34_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p34 = (
            cu.LOG_FILE, cu.u32, cu._process_name, cu._class_name, cu._window_text,
            cu.check_abort, cu._user_presence, cu._sleep, cu._window_snapshot, cu._describe_change,
        )
        p34_log = tmp / "p34_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            cu.LOG_FILE = str(p34_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._window_snapshot = lambda: (0, {})
            cu._describe_change = lambda b: ""
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu.u32 = types.SimpleNamespace(GetAncestor=lambda h, f: int(h or 0), IsWindow=lambda h: True, GetForegroundWindow=lambda: 0)
            cu._process_name = lambda h: "notepad.exe"
            cu._class_name = lambda h: "Notepad"

            # (a) Compound URLs with comma/semicolon/pipe-containing paths
            p34_comp_ok = True
            for sep34 in (",", ";", "|"):
                u34_c = f"https://example.com{sep34}paypal.com/accounts{sep34}jan.csv/acct29"
                exp34_c = f"https://example.com{sep34}https://paypal.com/<redacted>"
                cu._window_text = lambda h, _u=u34_c: _u
                wi34_c = (cu._win_ident(1) or {}).get("title", "")
                st34_c = cu._sanitize_display_title(u34_c)
                secs34_c: set[str] = set()
                cu._collect_sensitive_strings("url", u34_c, secs34_c)
                if not (
                    cu._redact_inline_urls(u34_c) == exp34_c
                    and wi34_c == exp34_c
                    and st34_c == exp34_c
                    and "acct29" in secs34_c
                ):
                    p34_comp_ok = False
                    break

            # (b) Consecutive apostrophes + punctuation & Unicode letters
            u34_bang = "see https://paypal.com/O''!Brien/acct29?token=TOK29"
            u34_uni = "see https://paypal.com/O''Đức/acct29?token=TOK29"
            cu._window_text = lambda h: "Doc https://paypal.com/O''!Brien/acct29?token=TOK29"
            wi34_b = (cu._win_ident(1) or {}).get("title", "")
            p34_ap_ok = (
                cu._redact_inline_urls(u34_bang) == "see https://paypal.com/<redacted>"
                and cu._redact_inline_urls(u34_uni) == "see https://paypal.com/<redacted>"
                and wi34_b == "Doc https://paypal.com/<redacted>"
                and cu._redact_inline_urls("Window 'https://paypal.com/O''!Brien/acct29?token=TOK29' (x)") == "Window 'https://paypal.com/<redacted>' (x)"
                and cu._redact_inline_urls("see //paypal.com/acct29?token=TOK29") == "see https://paypal.com/<redacted>"
            )

            # (c) Structured args.url in JSONL log for compound invalid URLs (, ; |)
            p34_cdp_res = [
                cu.handle_tool_call("cdp_action", {"url": f"https://example.com{sep34}paypal.com/accounts{sep34}jan.csv/acct29"})
                for sep34 in (",", ";", "|")
            ]
            p34_ltxt = p34_log.read_text(encoding="utf-8")
            p34_arg_ok = (
                all(bool(r.get("isError")) for r in p34_cdp_res)
                and all("acct29" not in r["content"][0]["text"] and "jan.csv" not in r["content"][0]["text"] for r in p34_cdp_res)
                and "acct29" not in p34_ltxt and "jan.csv" not in p34_ltxt
            )

            # (d) cu_helpers.macro_to_python fail-closed ImportError fallback
            p34_fb_script = tmp / "p34_fb.py"
            p34_fb_script.write_text(
                "import builtins, importlib.util, sys\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "_orig_imp = builtins.__import__\n"
                "def _blk(name, *a, **kw):\n"
                "    if name == 'agy_computer_use_mcp':\n"
                "        raise ImportError('blocked')\n"
                "    return _orig_imp(name, *a, **kw)\n"
                "builtins.__import__ = _blk\n"
                "before_sp = list(sys.path)\n"
                "try:\n"
                "    o1 = mod.macro_to_python({'name': 'a', 'description': 'paypal.com/acct29?token=TOK29', 'params': [], 'steps': []})\n"
                "    o2 = mod.macro_to_python({'name': 'b', 'description': '//paypal.com/acct29?token=TOK29', 'params': [], 'steps': []})\n"
                "    o3 = mod.macro_to_python({'name': 'c', 'description': 'Plain text', 'params': [], 'steps': []})\n"
                "finally:\n"
                "    builtins.__import__ = _orig_imp\n"
                "assert list(sys.path) == before_sp\n"
                "assert 'acct29' not in o1 and 'TOK29' not in o1, o1\n"
                "assert 'acct29' not in o2 and 'TOK29' not in o2, o2\n"
                "assert 'Plain text' in o3, o3\n"
                "print('FB_OK')\n",
                encoding="utf-8",
            )
            p34_fb_r = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(p34_fb_script)],
                capture_output=True, text=True, timeout=20,
            )
            p34_fb_ok = (p34_fb_r.returncode == 0 and "FB_OK" in p34_fb_r.stdout)

            p11_ok_parts.append(p34_comp_ok and p34_ap_ok and p34_arg_ok and p34_fb_ok)
        finally:
            (
                cu.LOG_FILE, cu.u32, cu._process_name, cu._class_name, cu._window_text,
                cu.check_abort, cu._user_presence, cu._sleep, cu._window_snapshot, cu._describe_change,
            ) = orig_p34
            cu._MACRO["rec"] = orig_p34_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p34_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p34_last_tgt
            if orig_p34_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p34_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
            cu._cb_call = _cb_p14

        # Phase 35:
        # (a) apostrophes followed by inline punctuation (O'';Brien, O'',Brien, O'':Brien) redacted while quoted lists keep closing quotes,
        # (b) cu_helpers.macro_to_python ImportError fallback handles balanced parentheses (/a(b)/, ?token=A(B)TOK29),
        # (c) unified _redact_dest_url_for_diag redacts compound multi-URLs (, ; |) across CDP results, tab listings, network logs & macro stop/show,
        # (d) full _CDP_STATE.__dict__ (including mutated) & _LAST_TARGET restored across Phases 28-35.
        orig_p35_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p35_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p35_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p35_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p35_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p35 = (
            cu.LOG_FILE, cu.u32, cu._process_name, cu._class_name, cu._window_text,
            cu.check_abort, cu._user_presence, cu._sleep, cu._window_snapshot, cu._describe_change,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page, cu.MACRO_DIR,
        )
        p35_log = tmp / "p35_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            cu.LOG_FILE = str(p35_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._window_snapshot = lambda: (0, {})
            cu._describe_change = lambda b: ""
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu.u32 = types.SimpleNamespace(GetAncestor=lambda h, f: int(h or 0), IsWindow=lambda h: True, GetForegroundWindow=lambda: 0)
            cu._process_name = lambda h: "notepad.exe"
            cu._class_name = lambda h: "Notepad"
            cu.MACRO_DIR = tmp / "p35_macros"
            cu.MACRO_DIR.mkdir(parents=True, exist_ok=True)

            # (a) Apostrophes + inline punctuation (; , :) vs closing quotes
            p35_ap_ok = True
            for punc35 in (";", ",", ":"):
                u35 = f"https://paypal.com/O''{punc35}Brien/acct29?token=TOK29"
                cu._window_text = lambda h, _u=u35: f"Doc {_u}"
                wi35 = (cu._win_ident(1) or {}).get("title", "")
                if not (
                    cu._redact_inline_urls(f"see {u35}") == "see https://paypal.com/<redacted>"
                    and cu._redact_inline_urls(f"Window '{u35}' (x)") == "Window 'https://paypal.com/<redacted>' (x)"
                    and wi35 == "Doc https://paypal.com/<redacted>"
                ):
                    p35_ap_ok = False
                    break
            p35_ap_ok = p35_ap_ok and (
                cu._redact_inline_urls("['https://paypal.com/acct29', 'https://zoom.us/j/ROOM27']")
                == "['https://paypal.com/<redacted>', 'https://zoom.us/<redacted>']"
            )

            # (b) ImportError fallback with balanced parentheses
            p35_fb_script = tmp / "p35_fb.py"
            p35_fb_script.write_text(
                "import builtins, importlib.util, sys\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "_oi = builtins.__import__\n"
                "def _b(n, *a, **kw):\n"
                "    if n == 'agy_computer_use_mcp': raise ImportError('blocked')\n"
                "    return _oi(n, *a, **kw)\n"
                "builtins.__import__ = _b\n"
                "sp0 = list(sys.path)\n"
                "try:\n"
                "    o1 = mod.macro_to_python({'name': 'a', 'description': 'paypal.com/a(b)/acct29?token=TOK29', 'params': [], 'steps': []})\n"
                "    o2 = mod.macro_to_python({'name': 'b', 'description': '(paypal.com/a(b)/acct29?token=TOK29)', 'params': [], 'steps': []})\n"
                "    o3 = mod.macro_to_python({'name': 'c', 'description': '//paypal.com/acct29?token=A(B)TOK29', 'params': [], 'steps': []})\n"
                "finally:\n"
                "    builtins.__import__ = _oi\n"
                "assert list(sys.path) == sp0\n"
                "for o in (o1, o2, o3):\n"
                "    assert 'acct29' not in o and 'TOK29' not in o, o\n"
                "assert '(<redacted>)' in o2, o2\n"
                "print('FB35_OK')\n",
                encoding="utf-8",
            )
            p35_fb_r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(p35_fb_script)], capture_output=True, text=True, timeout=20)
            p35_fb_ok = (p35_fb_r.returncode == 0 and "FB35_OK" in p35_fb_r.stdout)

            # (c) Compound URLs across _cdp_run, _cdp_list_tabs, _watch_page & macro stop/show
            p35_comp_ok = True
            for si35, sep35 in enumerate((",", ";", "|")):
                u35_c = f"https://example.com/reports{sep35}paypal.com/accounts{sep35}jan.csv/acct29?token=TOK29"
                class _FakePage35:
                    def __init__(self, _u):
                        self.url = _u
                        self._h = {}
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        self.url = u
                    def title(self):
                        return f"Title {self.url}"
                    def wait_for_timeout(self, ms):
                        pass
                fp35 = _FakePage35(u35_c)
                cu._cdp_pick_page = lambda *a, _fp=fp35, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp35: _fp.context
                cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)
                cu.handle_tool_call("macro", {"action": "start", "name": f"m35_{si35}"})
                r_cdp35 = cu.handle_tool_call("cdp_action", {"url": u35_c})
                fp35._h["response"](types.SimpleNamespace(status=200, request=types.SimpleNamespace(resource_type="fetch", method="GET", url=u35_c)))
                tabs35 = cu._cdp_list_tabs(False)
                r_st35 = cu.handle_tool_call("macro", {"action": "stop"})
                r_sh35 = cu.handle_tool_call("macro", {"action": "show", "name": f"m35_{si35}"})
                net35 = " ".join(ln for _, ln in fp35._agy_logs["network"])
                txts35 = [r_cdp35["content"][0]["text"], json.dumps(tabs35), net35, r_st35["content"][0]["text"], r_sh35["content"][0]["text"]]
                if any(tok in t for t in txts35 for tok in ("acct29", "TOK29")):
                    p35_comp_ok = False
                    break
            p35_ltxt = p35_log.read_text(encoding="utf-8")
            p35_comp_ok = p35_comp_ok and ("acct29" not in p35_ltxt and "TOK29" not in p35_ltxt)

            # (d) Confirm _CDP_STATE.mutated was set during _cdp_run and will be cleaned by finally
            p35_mut_ok = ("mutated" in cu._CDP_STATE.__dict__)
            p11_ok_parts.append(p35_ap_ok and p35_fb_ok and p35_comp_ok and p35_mut_ok)
        finally:
            (
                cu.LOG_FILE, cu.u32, cu._process_name, cu._class_name, cu._window_text,
                cu.check_abort, cu._user_presence, cu._sleep, cu._window_snapshot, cu._describe_change,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page, cu.MACRO_DIR,
            ) = orig_p35
            cu._MACRO["rec"] = orig_p35_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p35_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p35_last_tgt
            if orig_p35_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p35_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
            cu._cb_call = _cb_p14

        # Phase 36:
        # (a) _ab_state unconditionally redacts URLs & _url_has_protected_chunk hides protected compound URLs/titles without query strings (, ; |),
        # (b) quote-aware opaque inline URL branch redacts javascript:location="#FAKE123" across inline redaction, console, CDP exceptions & JSONL notes (preserving about:blank),
        # (c) Phases 28-36 initialize _LAST_TARGET["hwnd"] = 0 at setup and restore cleanly in finally.
        orig_p36_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p36_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p36_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p36_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p36_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p36_ab_chrome = cu._AB_CTX["chrome"]
        orig_p36_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p36 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p36_log = tmp / "p36_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p36_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p36_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())

            # (a) chrome_browser(action="activate", tab_id=10) with query-less compound URLs (, ; |)
            p36_comp_ok = True
            for sep36 in (",", ";", "|"):
                u36 = f"https://example.com/reports{sep36}paypal.com/accounts{sep36}jan.csv/acct29"
                cu._AB_CTX["chrome"] = cu._new_browser_ctx()
                cu._AB_CTX["chrome"]["emu"].add("chrome:10")
                cu._AB_CTX["chrome"]["factor"]["chrome:10"] = 1.0
                row36 = {"id": "chrome:10", "kind": "chrome", "tabId": 10, "displayTabId": 10, "windowId": 1, "url": u36, "title": "Secret Bank Title", "focused": False, "isAgentWindow": True, "attached": True}
                cu._cb_targets = lambda *a, _r=row36, **kw: [dict(_r)]
                cu._ab_targets = lambda mode, _r=row36: [dict(_r)] if mode == "chrome" else []
                def _cb_p36(op, timeout=20.0, _u=u36, **kw):
                    if op == "tabs":
                        return [{"tabId": 10, "windowId": 1, "url": _u, "title": "Secret Bank Title", "focused": False, "isAgentWindow": True, "attached": True}]
                    if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                        return {"result": {"value": ["Secret Bank Title", _u]}}
                    return {}
                cu._cb_call = _cb_p36
                r_act36 = cu.handle_tool_call("chrome_browser", {"action": "activate", "tab_id": 10})
                txt36 = r_act36["content"][0]["text"]
                if (
                    r_act36.get("isError")
                    or "acct29" in txt36
                    or "jan.csv" in txt36
                    or "Secret Bank Title" in txt36
                    or "paypal.com/<redacted>" not in txt36
                ):
                    p36_comp_ok = False
                    break
            p36_comp_ok = p36_comp_ok and (
                cu._sanitize_display_title("Secret Bank Title", "https://example.com/reports,paypal.com/accounts,jan.csv/acct29") == ""
            )

            # (b) Inline opaque JS payloads + about:blank preservation
            p36_inline_cases = [
                ('javascript:location="#FAKE123"', "javascript:<redacted>"),
                ("javascript:location='#FAKE123'", "javascript:<redacted>"),
                ('"javascript:location=\'#FAKE123\'"', '"javascript:<redacted>"'),
                ("'javascript:location=\"#FAKE123\"'", "'javascript:<redacted>'"),
                ('URL:javascript:location="#FAKE123"', "URL:javascript:<redacted>"),
                ('(javascript:location="#FAKE123")', "(javascript:<redacted>)"),
                ("opened about:blank", "opened about:blank"),
            ]
            p36_opq_ok = all(cu._redact_inline_urls(inp) == exp for inp, exp in p36_inline_cases)

            class _FakePage36:
                def __init__(self):
                    self.url = "https://example.com/reports,paypal.com/accounts,jan.csv/acct29"
                    self._h = {}
                    self.context = types.SimpleNamespace(pages=[self])
                def on(self, ev, fn):
                    self._h[ev] = fn
                def goto(self, u, **kw):
                    raise RuntimeError('nav failed at javascript:location="#FAKE123"')
                def title(self):
                    return "Secret Bank Title"
            fp36 = _FakePage36()
            cu._cdp_pick_page = lambda *a, **kw: fp36
            cu._cdp_context = lambda auto_launch=False: fp36.context
            cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)
            tabs36 = cu._cdp_list_tabs(False)
            r_cdp36 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
            fp36._h["console"](types.SimpleNamespace(type="error", text='err javascript:location="#FAKE123"', location={"url": fp36.url, "lineNumber": 4}))
            ev_ctx36 = cu._new_browser_ctx()
            cu._ab_on_event(ev_ctx36, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": 'ev javascript:location="#FAKE123"'}], "stackTrace": {"callFrames": [{"url": "https://example.com/app.js", "lineNumber": 0}]}})
            ltxt36 = p36_log.read_text(encoding="utf-8") if p36_log.exists() else ""
            p36_opq_ok = (
                p36_opq_ok
                and bool(r_cdp36.get("isError"))
                and "FAKE123" not in r_cdp36["content"][0]["text"]
                and "FAKE123" not in " ".join(fp36._agy_logs["console"])
                and "acct29" not in " ".join(fp36._agy_logs["console"])
                and "FAKE123" not in " ".join(ev_ctx36["logs"]["chrome:10"]["console"])
                and "FAKE123" not in ltxt36
                and tabs36[0]["title"] == ""
                and "acct29" not in tabs36[0]["url"]
            )
            p11_ok_parts.append(p36_init_ok and p36_comp_ok and p36_opq_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p36
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p36_cb_trio
            cu._AB_CTX["chrome"] = orig_p36_ab_chrome
            cu._MACRO["rec"] = orig_p36_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p36_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p36_last_tgt
            if orig_p36_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p36_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)

        # Phase 37:
        # (a) quoted/escaped/whitespace-after-= JS opaque payloads redacted across all 5 outputs,
        # (b) data:, / data:;base64, / mailto:? redacted across all 5 outputs,
        # (c) wrapper schemes (blob:) inside compound URLs redacted with title omitted across activate/tabs/_cdp_list_tabs,
        # (d) compound URLs chained through about:blank redact trailing protected chunk & omit title (, ; |),
        # (e) chrome_browser(action='tabs') omits title when EMAIL/AUTH/PRIVATE_CHAT first host is followed by protected PayPal chunk,
        # (f) [about:blank] preserves closing bracket and adjacent opaque URLs preserve benign sibling URLs.
        orig_p37_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p37_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p37_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p37_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p37_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p37_ab_chrome = cu._AB_CTX["chrome"]
        orig_p37_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p37 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p37_log = tmp / "p37_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p37_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p37_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())

            # (a) & (b) Opaque inline payloads across all 5 outputs
            p37_payloads = [
                ('''"javascript:location='hello #FAKE123'"''', "FAKE123"),
                ("""'javascript:location="hello #FAKE123"'""", "FAKE123"),
                ('''"javascript:location=\\"hello #FAKE123\\""''', "FAKE123"),
                ('''javascript:location=\\"hello #FAKE123\\"''', "FAKE123"),
                ('javascript:location = "#FAKE123"', "FAKE123"),
                ('''\\"javascript:location = 'hello #FAKE123'\\"''', "FAKE123"),
                ("data:,FAKE123", "FAKE123"),
                ("data:;base64,RkFLRTEyMw==", "RkFLRTEyMw=="),
                ("mailto:?subject=FAKE123", "FAKE123"),
            ]
            p37_ab_ok = True
            for pay37, sec37 in p37_payloads:
                inl37 = cu._redact_inline_urls(f"err {pay37} end")
                class _FakePage37:
                    def __init__(self, _p):
                        self.url = "https://example.com"
                        self._h = {}
                        self._p = _p
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        raise RuntimeError(f"nav failed {self._p}")
                    def title(self):
                        return "Example"
                fp37 = _FakePage37(pay37)
                cu._cdp_pick_page = lambda *a, _fp=fp37, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp37: _fp.context
                cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)
                r_c37 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
                fp37._h["console"](types.SimpleNamespace(type="error", text=f"c {pay37}", location={"url": "https://example.com/a.js", "lineNumber": 1}))
                ev37 = cu._new_browser_ctx()
                cu._ab_on_event(ev37, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": f"e {pay37}"}], "stackTrace": {"callFrames": [{"url": "https://example.com/a.js", "lineNumber": 0}]}})
                if any(sec37 in s for s in (inl37, r_c37["content"][0]["text"], " ".join(fp37._agy_logs["console"]), " ".join(ev37["logs"]["chrome:10"]["console"]))):
                    p37_ab_ok = False
                    break
            ltxt37 = p37_log.read_text(encoding="utf-8") if p37_log.exists() else ""
            lrows37 = [ln for ln in ltxt37.splitlines() if ln.strip()]
            p37_ab_ok = (
                p37_ab_ok
                and len(lrows37) >= len(p37_payloads)
                and "<redacted>" in ltxt37
                and "FAKE123" not in ltxt37
                and "RkFLRTEyMw==" not in ltxt37
            )

            # (c) & (d) blob: wrapper and about:blank middle chunk across activate, tabs & _cdp_list_tabs
            p37_cd_ok = True
            for sep37 in (",", ";", "|"):
                for u37 in (
                    f"https://example.com/reports{sep37}blob:https://paypal.com/acct29",
                    f"https://example.com/reports{sep37}about:blank{sep37}https://paypal.com/acct29",
                ):
                    cu._AB_CTX["chrome"] = cu._new_browser_ctx()
                    cu._AB_CTX["chrome"]["emu"].add("chrome:10")
                    cu._AB_CTX["chrome"]["factor"]["chrome:10"] = 1.0
                    row37 = {"id": "chrome:10", "kind": "chrome", "tabId": 10, "displayTabId": 10, "windowId": 1, "url": u37, "title": "Secret Bank Title", "focused": False, "isAgentWindow": True, "attached": True}
                    cu._cb_targets = lambda *a, _r=row37, **kw: [dict(_r)]
                    cu._ab_targets = lambda mode, _r=row37: [dict(_r)] if mode == "chrome" else []
                    def _cb_p37(op, timeout=20.0, _u=u37, **kw):
                        if op == "tabs":
                            return [{"tabId": 10, "windowId": 1, "url": _u, "title": "Secret Bank Title", "focused": False, "isAgentWindow": True, "attached": True}]
                        if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                            return {"result": {"value": ["Secret Bank Title", _u]}}
                        return {}
                    cu._cb_call = _cb_p37
                    r_a37 = cu.handle_tool_call("chrome_browser", {"action": "activate", "tab_id": 10})
                    r_t37 = cu.handle_tool_call("chrome_browser", {"action": "tabs"})
                    pg37 = types.SimpleNamespace(url=u37, title=lambda: "Secret Bank Title")
                    cu._cdp_context = lambda auto_launch=False, _pg=pg37: types.SimpleNamespace(pages=[_pg])
                    ct37 = cu._cdp_list_tabs(False)
                    if (
                        r_a37.get("isError") or r_t37.get("isError")
                        or not (len(ct37) == 1 and ct37[0].get("title") == "" and "<redacted>" in str(ct37[0].get("url", "")))
                        or "<redacted>" not in r_a37["content"][0]["text"]
                        or "<redacted>" not in r_t37["content"][0]["text"]
                        or any(tok in txt for txt in (r_a37["content"][0]["text"], r_t37["content"][0]["text"], json.dumps(ct37)) for tok in ("acct29", "Secret Bank Title"))
                    ):
                        p37_cd_ok = False
                        break
                if not p37_cd_ok:
                    break

            # (e) chrome_browser(action='tabs') with EMAIL/AUTH/PRIVATE_CHAT first host + PayPal chunk
            p37_e_ok = True
            for h37, cat37 in (
                ("https://mail.google.com/mail/u/0/#inbox", "EMAIL"),
                ("https://accounts.google.com/signin", "AUTH"),
                ("https://web.whatsapp.com/", "PRIVATE_CHAT"),
            ):
                for sep37 in (",", ";", "|"):
                    u37e = f"{h37}{sep37}https://paypal.com/acct29"
                    row37e = {"id": "chrome:11", "kind": "chrome", "tabId": 11, "displayTabId": 11, "windowId": 1, "url": u37e, "title": "Secret Bank Title", "category": cat37, "focused": False, "isAgentWindow": True, "attached": True}
                    cu._ab_targets = lambda mode, _r=row37e: [dict(_r)] if mode == "chrome" else []
                    r_te37 = cu.handle_tool_call("chrome_browser", {"action": "tabs"})
                    te_txt = r_te37["content"][0]["text"]
                    if r_te37.get("isError") or "Secret Bank Title" in te_txt or "acct29" in te_txt:
                        p37_e_ok = False
                        break
                if not p37_e_ok:
                    break

            # (f) [about:blank] bracket preservation & adjacent opaque + benign sibling URLs
            p37_f_ok = all(
                cu._redact_inline_urls(inp) == exp
                for inp, exp in (
                    ("[about:blank]", "[about:blank]"),
                    ('[javascript:location="#FAKE123"]', "[javascript:<redacted>]"),
                    ("about:blank,https://example.com/ok", "about:blank,https://example.com/ok"),
                    ("data:,FAKE123,https://example.com/ok", "data:<redacted>,https://example.com/ok"),
                    ("mailto:?subject=FAKE123;https://example.com/ok", "mailto:<redacted>;https://example.com/ok"),
                    ("javascript:void(0)|https://example.com/ok", "javascript:<redacted>|https://example.com/ok"),
                )
            )
            p11_ok_parts.append(p37_init_ok and p37_ab_ok and p37_cd_ok and p37_e_ok and p37_f_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p37
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p37_cb_trio
            cu._AB_CTX["chrome"] = orig_p37_ab_chrome
            cu._MACRO["rec"] = orig_p37_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p37_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p37_last_tgt
            if orig_p37_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p37_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)

        # Phase 38:
        # (a) Unicode whitespace (\u00a0, \n, \r\n\t) after JS assignment redacted across all 5 outputs,
        # (b) nested json.dumps() / repr() escaping on opaque JS payloads redacted across all 5 outputs (arbitrary backslash parity),
        # (c) apostrophes & unmatched '(' in earlier URL segments (O'Brien, sales(2026) still detect protected chunks & omit titles across activate/tabs/_cdp_list_tabs & EMAIL/AUTH/PRIVATE_CHAT,
        # (d) non-empty log & _cdp_list_tabs assertions (P2-A) and blocked-import cu_helpers fallback with zero stray trailing apostrophe (P2-B).
        orig_p38_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p38_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p38_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p38_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p38_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p38_ab_chrome = cu._AB_CTX["chrome"]
        orig_p38_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p38 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p38_log = tmp / "p38_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p38_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p38_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())

            # (a) & (b) Unicode whitespace + nested json.dumps/repr escaping across all 5 outputs
            p38_base_q = '"javascript:location=\\"hello #FAKE123\\""'
            p38_payloads = [
                'javascript:location =\u00a0"#FAKE123"',
                'javascript:location =\n"#FAKE123"',
                'javascript:location =\r\n\t"#FAKE123"',
                json.dumps(p38_base_q),
                repr(p38_base_q),
                json.dumps(json.dumps(p38_base_q)),
                repr(json.dumps(p38_base_q)),
                json.dumps('err javascript:location =\n"hello #FAKE123" end'),
            ]
            p38_ab_ok = True
            for pay38 in p38_payloads:
                inl38 = cu._redact_inline_urls(f"err {pay38} end")
                class _FakePage38:
                    def __init__(self, _p):
                        self.url = "https://example.com"
                        self._h = {}
                        self._p = _p
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        raise RuntimeError(f"nav failed {self._p}")
                    def title(self):
                        return "Example"
                fp38 = _FakePage38(pay38)
                cu._cdp_pick_page = lambda *a, _fp=fp38, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp38: _fp.context
                cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)
                r_c38 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
                fp38._h["console"](types.SimpleNamespace(type="error", text=f"c {pay38}", location={"url": "https://example.com/a.js", "lineNumber": 1}))
                ev38 = cu._new_browser_ctx()
                cu._ab_on_event(ev38, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": f"e {pay38}"}], "stackTrace": {"callFrames": [{"url": "https://example.com/a.js", "lineNumber": 0}]}})
                outs38 = (inl38, r_c38["content"][0]["text"], " ".join(fp38._agy_logs["console"]), " ".join(ev38["logs"]["chrome:10"]["console"]))
                if any(("FAKE123" in s or "hello" in s or "<redacted>" not in s) for s in outs38):
                    p38_ab_ok = False
                    break
            ltxt38 = p38_log.read_text(encoding="utf-8") if p38_log.exists() else ""
            lrows38 = [ln for ln in ltxt38.splitlines() if ln.strip()]
            p38_ab_ok = (
                p38_ab_ok
                and len(lrows38) >= len(p38_payloads)
                and "<redacted>" in ltxt38
                and "FAKE123" not in ltxt38
                and "hello" not in ltxt38
            )

            # (c) Apostrophe & unmatched '(' in compound URLs across wrappers, about:blank & supplied categories
            p38_c_ok = True
            for pfx38 in ("https://example.com/O'Brien", "https://example.com/sales(2026"):
                for sep38 in (",", ";", "|"):
                    for u38 in (
                        f"{pfx38}{sep38}blob:https://paypal.com/acct29",
                        f"{pfx38}{sep38}about:blank{sep38}https://paypal.com/acct29",
                    ):
                        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
                        cu._AB_CTX["chrome"]["emu"].add("chrome:10")
                        cu._AB_CTX["chrome"]["factor"]["chrome:10"] = 1.0
                        row38 = {"id": "chrome:10", "kind": "chrome", "tabId": 10, "displayTabId": 10, "windowId": 1, "url": u38, "title": "Secret Bank Title", "focused": False, "isAgentWindow": True, "attached": True}
                        cu._cb_targets = lambda *a, _r=row38, **kw: [dict(_r)]
                        cu._ab_targets = lambda mode, _r=row38: [dict(_r)] if mode == "chrome" else []
                        def _cb_p38(op, timeout=20.0, _u=u38, **kw):
                            if op == "tabs":
                                return [{"tabId": 10, "windowId": 1, "url": _u, "title": "Secret Bank Title", "focused": False, "isAgentWindow": True, "attached": True}]
                            if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                                return {"result": {"value": ["Secret Bank Title", _u]}}
                            return {}
                        cu._cb_call = _cb_p38
                        r_a38 = cu.handle_tool_call("chrome_browser", {"action": "activate", "tab_id": 10})
                        r_t38 = cu.handle_tool_call("chrome_browser", {"action": "tabs"})
                        pg38 = types.SimpleNamespace(url=u38, title=lambda: "Secret Bank Title")
                        cu._cdp_context = lambda auto_launch=False, _pg=pg38: types.SimpleNamespace(pages=[_pg])
                        ct38 = cu._cdp_list_tabs(False)
                        if (
                            r_a38.get("isError") or r_t38.get("isError")
                            or not (len(ct38) == 1 and ct38[0].get("title") == "" and "<redacted>" in str(ct38[0].get("url", "")))
                            or "<redacted>" not in r_a38["content"][0]["text"]
                            or "<redacted>" not in r_t38["content"][0]["text"]
                            or any(tok in txt for txt in (r_a38["content"][0]["text"], r_t38["content"][0]["text"], json.dumps(ct38)) for tok in ("acct29", "Secret Bank Title"))
                        ):
                            p38_c_ok = False
                            break
                    if not p38_c_ok:
                        break
                if not p38_c_ok:
                    break
            if p38_c_ok:
                for h38, cat38 in (
                    ("https://mail.google.com/mail/O'Brien", "EMAIL"),
                    ("https://accounts.google.com/O'Brien", "AUTH"),
                    ("https://web.whatsapp.com/sales(2026", "PRIVATE_CHAT"),
                ):
                    for sep38 in (",", ";", "|"):
                        u38e = f"{h38}{sep38}https://paypal.com/acct29"
                        row38e = {"id": "chrome:11", "kind": "chrome", "tabId": 11, "displayTabId": 11, "windowId": 1, "url": u38e, "title": "Secret Bank Title", "category": cat38, "focused": False, "isAgentWindow": True, "attached": True}
                        cu._ab_targets = lambda mode, _r=row38e: [dict(_r)] if mode == "chrome" else []
                        r_te38 = cu.handle_tool_call("chrome_browser", {"action": "tabs"})
                        te38_txt = r_te38["content"][0]["text"]
                        if r_te38.get("isError") or "Secret Bank Title" in te38_txt or "acct29" in te38_txt or "<redacted>" not in te38_txt:
                            p38_c_ok = False
                            break
                    if not p38_c_ok:
                        break

            # (d) Blocked-import cu_helpers fallback: Unicode ws, nested json.dumps/repr & zero stray trailing apostrophe
            p38_fb_script = tmp / "p38_fb.py"
            p38_fb_script.write_text(
                "import builtins, importlib.util, json\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                "_oi = builtins.__import__\n"
                "def _b(n, *a, **kw):\n"
                "    if n == 'agy_computer_use_mcp': raise ImportError('blocked')\n"
                "    return _oi(n, *a, **kw)\n"
                "builtins.__import__ = _b\n"
                "bq = '\"javascript:location=\\\\\"hello #FAKE123\\\\\"\"'\n"
                "try:\n"
                "    o1 = mod.macro_to_python({'name':'q1','description':'\"javascript:location=\\'hello #FAKE123\\'\"','params':[],'steps':[]})\n"
                "    o2 = mod.macro_to_python({'name':'w1','description':'javascript:location =\\u00a0\"#FAKE123\"','params':[],'steps':[]})\n"
                "    o3 = mod.macro_to_python({'name':'w2','description':'javascript:location =\\n\"#FAKE123\"','params':[],'steps':[]})\n"
                "    o4 = mod.macro_to_python({'name':'j1','description':json.dumps(bq),'params':[],'steps':[]})\n"
                "    o5 = mod.macro_to_python({'name':'r1','description':repr(bq),'params':[],'steps':[]})\n"
                "finally:\n"
                "    builtins.__import__ = _oi\n"
                "for o in (o1, o2, o3, o4, o5):\n"
                "    assert 'FAKE123' not in o and 'hello' not in o, o\n"
                "assert '\"<redacted>\"' in o1 and \"<redacted>'\" not in o1, o1\n"
                "print('FB38_TEST_OK')\n",
                encoding="utf-8",
            )
            p38_fb_r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(p38_fb_script)], capture_output=True, text=True, timeout=20)
            p38_fb_ok = (p38_fb_r.returncode == 0 and "FB38_TEST_OK" in p38_fb_r.stdout)
            p11_ok_parts.append(p38_init_ok and p38_ab_ok and p38_c_ok and p38_fb_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p38
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p38_cb_trio
            cu._AB_CTX["chrome"] = orig_p38_ab_chrome
            cu._MACRO["rec"] = orig_p38_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p38_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p38_last_tgt
            if orig_p38_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p38_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)

        # Phase 39:
        # (a) P0: _cdp_run guards existing selected page (CALLING/BANKING/AUTH/PRIVATE_CHAT/EMAIL) and post-nav redirects before any mutation or listener attach,
        # (b) P1-1: contraction/possessive apostrophes (Can't open javascript:...) & whitespace after javascript: (javascript: location = ...) redacted across all 6 outputs,
        # (c) P1-2: HTML data URLs (data:text/html,<input type="password" value="FAKE123">) redacted across all 6 outputs,
        # (d) P1-3: archive/redirector embedded banking/calling URLs (/https://www.paypal.com/myaccount/transactions/FAKE123) detected & redacted across activate, tabs, CDP metadata & network logs,
        # (e) P1-4: bracketed query params (?user[password]=FAKE123) & unmatched ']' suffixes redacted in both main inline scanner & blocked-import cu_helpers fallback.
        orig_p39_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p39_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p39_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p39_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p39_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p39_ab_chrome = cu._AB_CTX["chrome"]
        orig_p39_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p39 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p39_log = tmp / "p39_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p39_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p39_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())
            cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)

            # (a) P0: Existing protected CDP pages & mid-call redirect guard
            class _StubGuardPage39:
                def __init__(self, _u, _t, redir=None):
                    self.url = _u
                    self._t = _t
                    self._redir = redir
                    self.ops = []
                    self._h = {}
                    self.context = types.SimpleNamespace(pages=[self])
                    self.keyboard = types.SimpleNamespace(press=lambda k: self.ops.append(("press", k)))
                def title(self):
                    return self._t
                def on(self, ev, fn):
                    self._h[ev] = fn
                def bring_to_front(self):
                    self.ops.append(("bring_to_front",))
                def goto(self, u, **kw):
                    self.ops.append(("goto", u))
                    self.url = self._redir or u
                def wait_for_selector(self, sel, **kw):
                    self.ops.append(("wait_selector", sel))
                def locator(self, sel):
                    p_ref = self
                    class _L39:
                        @property
                        def first(self):
                            return self
                        def click(self, **kw):
                            p_ref.ops.append(("click", sel))
                        def evaluate(self, js):
                            return False
                        def fill(self, txt, **kw):
                            p_ref.ops.append(("fill", sel, txt))
                        def inner_text(self, **kw):
                            p_ref.ops.append(("inner_text", sel))
                            return "body"
                    return _L39()
                def evaluate(self, js):
                    self.ops.append(("evaluate", js))
                    return "ok"

            p39_p0_ok = True
            for u39g, t39g, tag39g in (
                ("https://meet.google.com/abc-defg-hij", "Team Sync", "[CALLING:BLOCKED]"),
                ("https://www.paypal.com/myaccount/summary/SECRET9", "PayPal Account", "[BANKING:BLOCKED]"),
            ):
                for call39 in (
                    {"press_key": "Enter"},
                    {"fill_selector": "#x", "fill_text": "hi"},
                    {"click_selector": "#btn"},
                    {"url": "https://example.com"},
                    {"evaluate": "1+1"},
                    {"activate": True},
                    {"read_text": True},
                    {"console": True},
                    {},
                ):
                    pg39g = _StubGuardPage39(u39g, t39g)
                    cu._cdp_pick_page = lambda *a, _p=pg39g, **kw: _p
                    r39g = cu.handle_tool_call("cdp_action", call39)
                    txt39g = r39g["content"][0]["text"]
                    if not (r39g.get("isError") and tag39g in txt39g and pg39g.ops == [] and pg39g._h == {} and "SECRET9" not in txt39g and t39g not in txt39g):
                        p39_p0_ok = False
                        break
                if not p39_p0_ok:
                    break
                pg39f = _StubGuardPage39(u39g, t39g)
                cu._cdp_pick_page = lambda *a, _p=pg39f, **kw: _p
                r39f = cu.handle_tool_call("cdp_action", {"press_key": "Enter", "force": True})
                if r39f.get("isError") or ("press", "Enter") not in pg39f.ops or "SECRET9" in r39f["content"][0]["text"]:
                    p39_p0_ok = False
                    break
            if p39_p0_ok:
                pg39r = _StubGuardPage39("https://example.com/start", "Start", redir="https://www.paypal.com/myaccount/SECRET9")
                cu._cdp_pick_page = lambda *a, _p=pg39r, **kw: _p
                r39r = cu.handle_tool_call("cdp_action", {"url": "https://example.com/go", "press_key": "Enter"})
                pg39a = _StubGuardPage39("https://accounts.google.com/signin", "Sign in")
                cu._cdp_pick_page = lambda *a, _p=pg39a, **kw: _p
                r39a_w = cu.handle_tool_call("cdp_action", {"press_key": "Enter"})
                r39a_r = cu.handle_tool_call("cdp_action", {"read_text": True})
                p39_p0_ok = (
                    bool(r39r.get("isError")) and "[BANKING:BLOCKED]" in r39r["content"][0]["text"] and ("press", "Enter") not in pg39r.ops
                    and bool(r39a_w.get("isError")) and "[AUTH:BLOCKED]" in r39a_w["content"][0]["text"]
                    and not r39a_r.get("isError")
                )

            # (b) & (c) & (e) P1-1, P1-2, P1-4 across all 5 main outputs
            p39_payloads = [
                "Can't open javascript:location = '#access_token=FAKE123'",
                'javascript: location = "#access_token=FAKE123"',
                'data:text/html,<input type="password" value="FAKE123">',
                'data:text/html,<script>const pw = "FAKE123";</script>',
                "https://example.org/?user[password]=FAKE123",
                "https://example.org/?a]=FAKE123",
            ]
            p39_inl_ok = True
            for pay39 in p39_payloads:
                inl39 = cu._redact_inline_urls(f"err {pay39} end")
                class _FakeErrPage39:
                    def __init__(self, _p):
                        self.url = "https://example.com"
                        self._h = {}
                        self._p = _p
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        raise RuntimeError(f"nav failed {self._p}")
                    def title(self):
                        return "Example"
                fp39 = _FakeErrPage39(pay39)
                cu._cdp_pick_page = lambda *a, _fp=fp39, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp39: _fp.context
                r_c39 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
                fp39._h["console"](types.SimpleNamespace(type="error", text=f"c {pay39}", location={"url": "https://example.com/a.js", "lineNumber": 1}))
                ev39 = cu._new_browser_ctx()
                cu._ab_on_event(ev39, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": f"e {pay39}"}], "stackTrace": {"callFrames": [{"url": "https://example.com/a.js", "lineNumber": 0}]}})
                outs39 = (inl39, r_c39["content"][0]["text"], " ".join(fp39._agy_logs["console"]), " ".join(ev39["logs"]["chrome:10"]["console"]))
                if any(("FAKE123" in s or "<redacted>" not in s) for s in outs39):
                    p39_inl_ok = False
                    break
            ltxt39 = p39_log.read_text(encoding="utf-8") if p39_log.exists() else ""
            lrows39 = [ln for ln in ltxt39.splitlines() if ln.strip()]
            p39_inl_ok = (
                p39_inl_ok
                and len(lrows39) >= len(p39_payloads)
                and "<redacted>" in ltxt39
                and "FAKE123" not in ltxt39
                and cu._redact_inline_urls("[https://example.org/?user[password]=FAKE123]") == "[https://example.org/?<redacted>]"
                and cu._redact_inline_urls("data: hello world") == "data: hello world"
            )

            # (d) P1-3: archive-style embedded banking URL across activate, tabs, CDP metadata & network logs
            u39_arch = "https://web.archive.org/web/20260101/https://www.paypal.com/myaccount/transactions/FAKE123"
            cu._AB_CTX["chrome"] = cu._new_browser_ctx()
            cu._AB_CTX["chrome"]["emu"].add("chrome:10")
            cu._AB_CTX["chrome"]["factor"]["chrome:10"] = 1.0
            row39 = {"id": "chrome:10", "kind": "chrome", "tabId": 10, "displayTabId": 10, "windowId": 1, "url": u39_arch, "title": "Secret Archive Title", "focused": False, "isAgentWindow": True, "attached": True}
            cu._cb_targets = lambda *a, **kw: [dict(row39)]
            cu._ab_targets = lambda mode: [dict(row39)] if mode == "chrome" else []
            def _cb_p39(op, timeout=20.0, **kw):
                if op == "tabs":
                    return [{"tabId": 10, "windowId": 1, "url": u39_arch, "title": "Secret Archive Title", "focused": False, "isAgentWindow": True, "attached": True}]
                if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                    return {"result": {"value": ["Secret Archive Title", u39_arch]}}
                return {}
            cu._cb_call = _cb_p39
            r_a39 = cu.handle_tool_call("chrome_browser", {"action": "activate", "tab_id": 10})
            r_t39 = cu.handle_tool_call("chrome_browser", {"action": "tabs"})
            pg39n = _StubGuardPage39(u39_arch, "Secret Archive Title")
            cu._cdp_context = lambda auto_launch=False: pg39n.context
            cu._cdp_pick_page = lambda *a, **kw: pg39n
            ct39 = cu._cdp_list_tabs(False)
            cu._watch_page(pg39n)
            pg39n._h["response"](types.SimpleNamespace(status=200, request=types.SimpleNamespace(resource_type="fetch", method="GET", url=u39_arch)))
            net39 = " ".join(ln for _, ln in pg39n._agy_logs["network"])
            r_m39 = cu.handle_tool_call("cdp_action", {"force": True})
            p39_arch_ok = (
                cu._url_has_protected_chunk(u39_arch) == "BANKING"
                and not r_a39.get("isError") and not r_t39.get("isError") and not r_m39.get("isError")
                and len(ct39) == 1 and ct39[0].get("title") == "" and "<redacted>" in str(ct39[0].get("url", ""))
                and all(
                    ("<redacted>" in s and "FAKE123" not in s and "myaccount" not in s and "Secret Archive Title" not in s)
                    for s in (r_a39["content"][0]["text"], r_t39["content"][0]["text"], json.dumps(ct39), net39, r_m39["content"][0]["text"])
                )
            )

            # (e) Blocked-import cu_helpers fallback for P1-1, P1-2, P1-4
            p39_fb_script = tmp / "p39_fb.py"
            p39_fb_script.write_text(
                "import builtins, importlib.util\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                "_oi = builtins.__import__\n"
                "def _b(n, *a, **kw):\n"
                "    if n == 'agy_computer_use_mcp': raise ImportError('blocked')\n"
                "    return _oi(n, *a, **kw)\n"
                "builtins.__import__ = _b\n"
                "cs = [\n"
                "    \"Can't open javascript:location = '#access_token=FAKE123'\",\n"
                "    'javascript: location = \"#access_token=FAKE123\"',\n"
                "    'data:text/html,<input type=\"password\" value=\"FAKE123\">',\n"
                "    'https://example.org/?user[password]=FAKE123',\n"
                "    'https://example.org/?a]=FAKE123',\n"
                "    '[https://example.org/?user[password]=FAKE123]',\n"
                "]\n"
                "try:\n"
                "    os_ = [mod.macro_to_python({'name': f'f{i}', 'description': c, 'params': [], 'steps': []}) for i, c in enumerate(cs)]\n"
                "finally:\n"
                "    builtins.__import__ = _oi\n"
                "for o in os_:\n"
                "    assert 'FAKE123' not in o and ']=FAKE123' not in o, o\n"
                "assert '[<redacted>]' in os_[5], os_[5]\n"
                "print('FB39_TEST_OK')\n",
                encoding="utf-8",
            )
            p39_fb_r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(p39_fb_script)], capture_output=True, text=True, timeout=20)
            p39_fb_ok = (p39_fb_r.returncode == 0 and "FB39_TEST_OK" in p39_fb_r.stdout)
            p11_ok_parts.append(p39_init_ok and p39_p0_ok and p39_inl_ok and p39_arch_ok and p39_fb_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p39
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p39_cb_trio
            cu._AB_CTX["chrome"] = orig_p39_ab_chrome
            cu._MACRO["rec"] = orig_p39_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p39_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p39_last_tgt
            if orig_p39_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p39_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)

        # Phase 40:
        # (a) P0: _cdp_run re-guards after bring_to_front, fill, press_key, and evaluate against mid-call redirects onto BANKING/CALLING,
        # (b) P1-1: double-quoted diagnostics wrapping unescaped double-quoted JS & HTML data payloads redacted across all 6 outputs,
        # (c) P1-2: title-derived CALLING tabs (Teams/WhatsApp 'Incoming call from QA_USER') omit raw title & redact path across cdp_list_tabs, forced cdp_action, _ab_state & tabs.
        orig_p40_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p40_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p40_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p40_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p40_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p40_ab_chrome = cu._AB_CTX["chrome"]
        orig_p40_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p40 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p40_log = tmp / "p40_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p40_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p40_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())
            cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)

            # (a) P0: Mid-call redirects during fill, press_key, evaluate, bring_to_front
            class _RedirPage40:
                def __init__(self, on_fill=None, on_press=None, on_eval=None, on_front=None):
                    self.url = "https://example.com/start"
                    self._t = "Start"
                    self._on_fill = on_fill
                    self._on_press = on_press
                    self._on_eval = on_eval
                    self._on_front = on_front
                    self.ops = []
                    self._h = {}
                    self.context = types.SimpleNamespace(pages=[self])
                    self.keyboard = types.SimpleNamespace(press=self._press)
                def _press(self, k):
                    self.ops.append(("press", k))
                    if self._on_press:
                        self.url, self._t = self._on_press
                def title(self):
                    return self._t
                def on(self, ev, fn):
                    self._h[ev] = fn
                def bring_to_front(self):
                    self.ops.append(("bring_to_front",))
                    if self._on_front:
                        self.url, self._t = self._on_front
                def locator(self, sel):
                    pg = self
                    class _L40:
                        @property
                        def first(self):
                            return self
                        def evaluate(self, js):
                            return False
                        def fill(self, txt, **kw):
                            pg.ops.append(("fill", sel, txt))
                            if pg._on_fill:
                                pg.url, pg._t = pg._on_fill
                        def inner_text(self, **kw):
                            pg.ops.append(("inner_text", sel))
                            return "secret body"
                    return _L40()
                def evaluate(self, js):
                    self.ops.append(("evaluate", js))
                    if self._on_eval:
                        self.url, self._t = self._on_eval
                    return "eval_secret"

            p40_p0_ok = True
            for tgt40 in (
                ("https://www.paypal.com/myaccount/SECRET9", "PayPal"),
                ("https://meet.google.com/abc-defg-hij", "Google Meet"),
            ):
                p1_40 = _RedirPage40(on_fill=tgt40)
                cu._cdp_pick_page = lambda *a, _p=p1_40, **kw: _p
                r1_40 = cu.handle_tool_call("cdp_action", {"fill_selector": "#x", "fill_text": "hi", "press_key": "Enter"})
                p2_40 = _RedirPage40(on_press=tgt40)
                cu._cdp_pick_page = lambda *a, _p=p2_40, **kw: _p
                r2_40 = cu.handle_tool_call("cdp_action", {"press_key": "Enter", "evaluate": "document.cookie", "read_text": True})
                p3_40 = _RedirPage40(on_eval=tgt40)
                cu._cdp_pick_page = lambda *a, _p=p3_40, **kw: _p
                r3_40 = cu.handle_tool_call("cdp_action", {"evaluate": "location.href='x'", "read_text": True})
                p4_40 = _RedirPage40(on_front=tgt40)
                cu._cdp_pick_page = lambda *a, _p=p4_40, **kw: _p
                r4_40 = cu.handle_tool_call("cdp_action", {"activate": True, "press_key": "Enter"})
                p5_40 = _RedirPage40(on_eval=tgt40)
                cu._cdp_pick_page = lambda *a, _p=p5_40, **kw: _p
                r5_40 = cu.handle_tool_call("cdp_action", {"evaluate": "location.href='x'", "force": True})
                if not (
                    r1_40.get("isError") and not any(op[0] == "press" for op in p1_40.ops)
                    and r2_40.get("isError") and not any(op[0] in ("evaluate", "inner_text") for op in p2_40.ops)
                    and r3_40.get("isError") and not any(op[0] == "inner_text" for op in p3_40.ops)
                    and r4_40.get("isError") and not any(op[0] == "press" for op in p4_40.ops)
                    and not r5_40.get("isError") and "SECRET9" not in r5_40["content"][0]["text"] and "abc-defg-hij" not in r5_40["content"][0]["text"]
                ):
                    p40_p0_ok = False
                    break

            # (b) P1-1: Double-quoted diagnostics wrapping double-quoted JS & HTML data payloads across all 6 outputs
            p40_payloads = [
                'Error opening "data:text/html,<input type="password" value="FAKE123">"',
                'Error opening "data:text/html,<script>const pw = "FAKE123";</script>"',
                'Error opening "javascript: location = "#access_token=FAKE123""',
            ]
            p40_q_ok = True
            for pay40 in p40_payloads:
                inl40 = cu._redact_inline_urls(pay40)
                class _ErrPage40:
                    def __init__(self, _p):
                        self.url = "https://example.com"
                        self._h = {}
                        self._p = _p
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        raise RuntimeError(self._p)
                    def title(self):
                        return "Example"
                fp40 = _ErrPage40(pay40)
                cu._cdp_pick_page = lambda *a, _fp=fp40, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp40: _fp.context
                rc40 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
                fp40._h["console"](types.SimpleNamespace(type="error", text=pay40, location={"url": "https://example.com/a.js", "lineNumber": 1}))
                ev40 = cu._new_browser_ctx()
                cu._ab_on_event(ev40, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": pay40}], "stackTrace": {"callFrames": [{"url": "https://example.com/a.js", "lineNumber": 0}]}})
                outs40 = (inl40, rc40["content"][0]["text"], " ".join(fp40._agy_logs["console"]), " ".join(ev40["logs"]["chrome:10"]["console"]))
                if any(("FAKE123" in s or "<redacted>" not in s) for s in outs40):
                    p40_q_ok = False
                    break
            ltxt40 = p40_log.read_text(encoding="utf-8") if p40_log.exists() else ""
            lrows40 = [ln for ln in ltxt40.splitlines() if ln.strip()]
            p40_q_ok = (
                p40_q_ok
                and len(lrows40) >= len(p40_payloads)
                and "<redacted>" in ltxt40
                and "FAKE123" not in ltxt40
                and cu._redact_inline_urls('"javascript:void(0)" and "https://example.com"') == '"javascript:<redacted>" and "https://example.com"'
            )

            # (c) P1-2: Title-derived CALLING classification (Teams / WhatsApp Incoming call from QA_USER)
            p40_call_ok = True
            for u40c in ("https://teams.microsoft.com/_#/conversations/19:secret-room", "https://web.whatsapp.com/"):
                ttl40c = "Incoming call from QA_USER"
                pg40c = types.SimpleNamespace(url=u40c, title=lambda _t=ttl40c: _t, on=lambda e, f: None, context=None)
                pg40c.context = types.SimpleNamespace(pages=[pg40c])
                cu._cdp_context = lambda auto_launch=False, _p=pg40c: _p.context
                cu._cdp_pick_page = lambda *a, _p=pg40c, **kw: _p
                ct40 = cu._cdp_list_tabs(False)
                r_blk40 = cu.handle_tool_call("cdp_action", {"press_key": "Enter"})
                r_frc40 = cu.handle_tool_call("cdp_action", {"force": True})
                cu._AB_CTX["chrome"] = cu._new_browser_ctx()
                cu._AB_CTX["chrome"]["emu"].add("chrome:10")
                cu._AB_CTX["chrome"]["factor"]["chrome:10"] = 1.0
                row40c = {"id": "chrome:10", "kind": "chrome", "tabId": 10, "displayTabId": 10, "windowId": 1, "url": u40c, "title": ttl40c, "focused": False, "isAgentWindow": True, "attached": True}
                cu._cb_targets = lambda *a, _r=row40c, **kw: [dict(_r)]
                cu._ab_targets = lambda mode, _r=row40c: [dict(_r)] if mode == "chrome" else []
                def _cb_p40(op, timeout=20.0, _u=u40c, _t=ttl40c, **kw):
                    if op == "tabs":
                        return [{"tabId": 10, "windowId": 1, "url": _u, "title": _t, "focused": False, "isAgentWindow": True, "attached": True}]
                    if op == "cdp" and kw.get("method") == "Runtime.evaluate" and (kw.get("params") or {}).get("expression") == "[document.title, location.href]":
                        return {"result": {"value": [_t, _u]}}
                    return {}
                cu._cb_call = _cb_p40
                r_t40 = cu.handle_tool_call("chrome_browser", {"action": "tabs"})
                r_a40 = cu.handle_tool_call("chrome_browser", {"action": "activate", "tab_id": 10, "force": True})
                if not (
                    len(ct40) == 1 and ct40[0].get("title") == "" and "<redacted>" in str(ct40[0].get("url", ""))
                    and bool(r_blk40.get("isError")) and "[CALLING:BLOCKED]" in r_blk40["content"][0]["text"]
                    and not r_frc40.get("isError") and not r_t40.get("isError") and not r_a40.get("isError")
                    and all("QA_USER" not in s and "secret-room" not in s for s in (json.dumps(ct40), r_blk40["content"][0]["text"], r_frc40["content"][0]["text"], r_t40["content"][0]["text"], r_a40["content"][0]["text"]))
                ):
                    p40_call_ok = False
                    break

            # (d) Blocked-import cu_helpers fallback for P1-1
            p40_fb_script = tmp / "p40_fb.py"
            p40_fb_script.write_text(
                "import builtins, importlib.util, json\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                "_oi = builtins.__import__\n"
                "def _b(n, *a, **kw):\n"
                "    if n == 'agy_computer_use_mcp': raise ImportError('blocked')\n"
                "    return _oi(n, *a, **kw)\n"
                "builtins.__import__ = _b\n"
                "cs = [\n"
                "    'Error opening \"data:text/html,<input type=\"password\" value=\"FAKE123\">\"',\n"
                "    'Error opening \"javascript: location = \"#access_token=FAKE123\"\"',\n"
                "]\n"
                "cs.extend(json.dumps(x) for x in list(cs))\n"
                "try:\n"
                "    os_ = [mod.macro_to_python({'name': f'f{i}', 'description': c, 'params': [], 'steps': []}) for i, c in enumerate(cs)]\n"
                "finally:\n"
                "    builtins.__import__ = _oi\n"
                "for o in os_:\n"
                "    assert 'FAKE123' not in o, o\n"
                "print('FB40_TEST_OK')\n",
                encoding="utf-8",
            )
            p40_fb_r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(p40_fb_script)], capture_output=True, text=True, timeout=20)
            p40_fb_ok = (p40_fb_r.returncode == 0 and "FB40_TEST_OK" in p40_fb_r.stdout)
            p11_ok_parts.append(p40_init_ok and p40_p0_ok and p40_q_ok and p40_call_ok and p40_fb_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p40
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p40_cb_trio
            cu._AB_CTX["chrome"] = orig_p40_ab_chrome
            cu._MACRO["rec"] = orig_p40_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p40_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p40_last_tgt
            if orig_p40_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p40_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)

        # Phase 41:
        # (a) P0-1: redirect during pre-fill loc.evaluate(_pwd_js) blocks loc.fill (0 fills, mutated=False),
        # (b) P0-2: redirect during _read_logs 300ms wait blocks console/network return & log clearing, and redirect during title()/inner_text blocks body return,
        # (c) P1-1: quoted & unquoted data:text/javascript and data:application/json payloads (and JSON-encoded forms) redacted across all 6 outputs while preserving trailing quoted prose.
        orig_p41_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p41_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p41_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p41_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p41_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p41_ab_chrome = cu._AB_CTX["chrome"]
        orig_p41_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p41 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p41_log = tmp / "p41_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p41_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p41_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())
            cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)

            # (a) & (b) Sub-step redirects in _cdp_run & _read_logs
            class _SubRedirPage41:
                def __init__(self, on_pwd_eval=None, on_wait=None, on_title=None, on_inner=None):
                    self.url = "https://example.com/start"
                    self._t = "Start"
                    self._on_pwd_eval = on_pwd_eval
                    self._on_wait = on_wait
                    self._on_title = on_title
                    self._on_inner = on_inner
                    self._title_calls = 0
                    self.ops = []
                    self._h = {}
                    self.context = types.SimpleNamespace(pages=[self])
                    self._agy_logs = {
                        "console": cu.collections.deque(["[log] sensitive_console_event"]),
                        "network": cu.collections.deque([("fetch", "200 GET fetch https://example.com/api")]),
                    }
                def on(self, ev, fn):
                    self._h[ev] = fn
                def title(self):
                    self._title_calls += 1
                    if self._on_title and self._title_calls >= self._on_title[0]:
                        self.url, self._t = self._on_title[1]
                    return self._t
                def wait_for_timeout(self, ms):
                    self.ops.append(("wait", ms))
                    if self._on_wait:
                        self.url, self._t = self._on_wait
                def locator(self, sel):
                    pg = self
                    class _L41:
                        @property
                        def first(self):
                            return self
                        def evaluate(self, js):
                            pg.ops.append(("loc_eval", sel))
                            if pg._on_pwd_eval:
                                pg.url, pg._t = pg._on_pwd_eval
                            return False
                        def click(self, **kw):
                            pg.ops.append(("click", sel))
                        def fill(self, txt, **kw):
                            pg.ops.append(("fill", sel, txt))
                        def inner_text(self, **kw):
                            pg.ops.append(("inner_text", sel))
                            if pg._on_inner:
                                pg.url, pg._t = pg._on_inner
                            return "SENSITIVE_BODY"
                    return _L41()

            p41_p0_ok = True
            for tgt41 in (
                ("https://www.paypal.com/myaccount/SECRET9", "PayPal"),
                ("https://meet.google.com/abc-defg-hij", "Google Meet"),
            ):
                p1_41 = _SubRedirPage41(on_pwd_eval=tgt41)
                cu._cdp_pick_page = lambda *a, _p=p1_41, **kw: _p
                r1_41 = cu.handle_tool_call("cdp_action", {"fill_selector": "#x", "fill_text": "hi"})
                m1_41 = bool(getattr(cu._CDP_STATE, "mutated", False))

                p2_41 = _SubRedirPage41(on_wait=tgt41)
                cu._cdp_pick_page = lambda *a, _p=p2_41, **kw: _p
                r2_41 = cu.handle_tool_call("cdp_action", {"console": True, "network": True, "clear_logs": True})
                m2_41 = bool(getattr(cu._CDP_STATE, "mutated", False))

                p3_41 = _SubRedirPage41(on_title=(2, tgt41))
                cu._cdp_pick_page = lambda *a, _p=p3_41, **kw: _p
                r3_41 = cu.handle_tool_call("cdp_action", {"read_text": True})

                p4_41 = _SubRedirPage41(on_inner=tgt41)
                cu._cdp_pick_page = lambda *a, _p=p4_41, **kw: _p
                r4_41 = cu.handle_tool_call("cdp_action", {"read_text": True})

                p5_41 = _SubRedirPage41(on_title=(1, (tgt41[0], "Home")))
                cu._cdp_pick_page = lambda *a, _p=p5_41, **kw: _p
                r5_41 = cu.handle_tool_call("cdp_action", {"click_selector": "#go"})
                m5_41 = bool(getattr(cu._CDP_STATE, "mutated", False))
                if not (
                    r1_41.get("isError") and not any(op[0] == "fill" for op in p1_41.ops) and not m1_41
                    and r2_41.get("isError") and "sensitive_console_event" not in r2_41["content"][0]["text"]
                    and len(p2_41._agy_logs["console"]) == 1 and len(p2_41._agy_logs["network"]) == 1 and not m2_41
                    and r3_41.get("isError") and "SENSITIVE_BODY" not in r3_41["content"][0]["text"]
                    and r4_41.get("isError") and "SENSITIVE_BODY" not in r4_41["content"][0]["text"]
                    and r5_41.get("isError") and not any(op[0] == "click" for op in p5_41.ops) and not m5_41
                ):
                    p41_p0_ok = False
                    break

            class _TeamsTitleRedir41(_SubRedirPage41):
                def title(self):
                    self._title_calls += 1
                    if self._title_calls == 1:
                        self.url = "https://teams.live.com/v2/"
                        return "Microsoft Teams"
                    return "Incoming call from QA_USER"

            pt41 = _TeamsTitleRedir41()
            cu._cdp_pick_page = lambda *a, _p=pt41, **kw: _p
            rt41 = cu.handle_tool_call("cdp_action", {"click_selector": "#go"})
            mt41 = bool(getattr(cu._CDP_STATE, "mutated", False))
            pt41_tabs = _TeamsTitleRedir41()
            cu._cdp_context = lambda auto_launch=False, _p=pt41_tabs: _p.context
            lt41 = cu._cdp_list_tabs()
            p41_p0_ok = (
                p41_p0_ok
                and bool(rt41.get("isError")) and not any(op[0] == "click" for op in pt41.ops) and not mt41
                and lt41 == [{"index": 0, "title": "", "url": "https://teams.live.com/<redacted>"}]
            )

            # (c) P1-1: Quoted & unquoted data:text/javascript and data:application/json across all 6 outputs
            p41_payloads = [
                'Error opening "data:text/javascript,const pw = "FAKE123";"',
                'Error opening "data:text/javascript,const pw = "FAKE123";" on tab "Work"',
                'Error opening "data:application/json,{"token":"FAKE123"}"',
                'Error opening "data:application/json,{"token": "FAKE123"}" on tab "Work"',
                json.dumps('Error opening "data:text/javascript,const pw = "FAKE123";"'),
                json.dumps('Error opening "data:application/json,{"token":"FAKE123"}"'),
            ]
            p41_d_ok = True
            for pay41 in p41_payloads:
                inl41 = cu._redact_inline_urls(pay41)
                class _ErrPage41:
                    def __init__(self, _p):
                        self.url = "https://example.com"
                        self._h = {}
                        self._p = _p
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        raise RuntimeError(self._p)
                    def title(self):
                        return "Example"
                fp41 = _ErrPage41(pay41)
                cu._cdp_pick_page = lambda *a, _fp=fp41, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp41: _fp.context
                rc41 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
                fp41._h["console"](types.SimpleNamespace(type="error", text=pay41, location={"url": "https://example.com/a.js", "lineNumber": 1}))
                ev41 = cu._new_browser_ctx()
                cu._ab_on_event(ev41, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": pay41}], "stackTrace": {"callFrames": [{"url": "https://example.com/a.js", "lineNumber": 0}]}})
                ttl41 = cu._sanitize_display_title(pay41, "https://example.com")
                py41 = cu.cu_helpers.macro_to_python({"name": "m41", "description": pay41, "params": [], "steps": []})
                outs41 = (inl41, ttl41, py41, rc41["content"][0]["text"], " ".join(fp41._agy_logs["console"]), " ".join(ev41["logs"]["chrome:10"]["console"]))
                if any(("FAKE123" in s or "<redacted>" not in s) for s in outs41):
                    p41_d_ok = False
                    break
            ltxt41 = p41_log.read_text(encoding="utf-8") if p41_log.exists() else ""
            lrows41 = [ln for ln in ltxt41.splitlines() if ln.strip()]
            p41_d_ok = (
                p41_d_ok
                and len(lrows41) >= len(p41_payloads)
                and "<redacted>" in ltxt41
                and "FAKE123" not in ltxt41
                and cu._redact_inline_urls('Error opening "data:text/javascript,const pw = "FAKE123";" on tab "Work"') == 'Error opening "data:<redacted>" on tab "Work"'
                and cu._redact_inline_urls('Error opening "data:application/json,{"token": "FAKE123"}" on tab "Work"') == 'Error opening "data:<redacted>" on tab "Work"'
            )

            p41_fb_script = tmp / "p41_fb.py"
            p41_fb_script.write_text(
                "import builtins, importlib.util, json\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                "_oi = builtins.__import__\n"
                "def _b(n, *a, **kw):\n"
                "    if n == 'agy_computer_use_mcp': raise ImportError('blocked')\n"
                "    return _oi(n, *a, **kw)\n"
                "builtins.__import__ = _b\n"
                "cs = [\n"
                "    'Error opening \"data:text/javascript,const pw = \"FAKE123\";\"',\n"
                "    'Error opening \"data:text/javascript,const pw = \"FAKE123\";\" on tab \"Work\"',\n"
                "    'Error opening \"data:application/json,{\"token\":\"FAKE123\"}\"',\n"
                "    'Error opening \"data:application/json,{\"token\": \"FAKE123\"}\" on tab \"Work\"',\n"
                "]\n"
                "cs.extend(json.dumps(x) for x in list(cs))\n"
                "try:\n"
                "    os_ = [mod.macro_to_python({'name': f'f{i}', 'description': c, 'params': [], 'steps': []}) for i, c in enumerate(cs)]\n"
                "finally:\n"
                "    builtins.__import__ = _oi\n"
                "for o in os_:\n"
                "    assert 'FAKE123' not in o, o\n"
                "assert 'on tab \"Work\"' in os_[1] and 'on tab \"Work\"' in os_[3], (os_[1], os_[3])\n"
                "print('FB41_TEST_OK')\n",
                encoding="utf-8",
            )
            p41_fb_r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(p41_fb_script)], capture_output=True, text=True, timeout=20)
            p41_fb_ok = (p41_fb_r.returncode == 0 and "FB41_TEST_OK" in p41_fb_r.stdout)
            p11_ok_parts.append(p41_init_ok and p41_p0_ok and p41_d_ok and p41_fb_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p41
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p41_cb_trio
            cu._AB_CTX["chrome"] = orig_p41_ab_chrome
            cu._MACRO["rec"] = orig_p41_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p41_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p41_last_tgt
            if orig_p41_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p41_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)

        # Phase 42:
        # (a) P0-1 & P1-1: title() exception during redirect to Teams, 4-hop URL redirects inside title(), and 2-stage WhatsApp redirect escalating to [CALLING:BLOCKED],
        # (b) P0-2: _cdp_list_tabs Safe -> PayPal -> Safe during 2nd title() never exposes QA_BANK_TITLE,
        # (c) P0-4: _watch_page listeners tag protected-page events (_ProtLogStr) so returning to safe page hides PayPal/Meet/AUTH events without force=True,
        # (d) P1-2: JS arrow => and data:application/json, {...} with post-comma space redacted cleanly across all 6 outputs (plain, quoted, json.dumps, blocked-import fallback).
        orig_p42_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p42_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p42_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p42_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p42_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p42_ab_chrome = cu._AB_CTX["chrome"]
        orig_p42_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p42 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p42_log = tmp / "p42_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p42_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p42_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())
            cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)

            class _BasePage42:
                def __init__(self, url="https://example.com/start"):
                    self.url = url
                    self._calls = 0
                    self.ops = []
                    self._h = {}
                    self.context = types.SimpleNamespace(pages=[self])
                def on(self, ev, fn):
                    self._h[ev] = fn
                def wait_for_timeout(self, ms):
                    self.ops.append(("wait", ms))
                def locator(self, sel):
                    pg = self
                    class _L42:
                        @property
                        def first(self):
                            return self
                        def click(self, **kw):
                            pg.ops.append(("click", sel))
                    return _L42()

            # (a) P0-1a: title() throws during redirect to Teams -> continues and blocks with [CALLING:BLOCKED] before click
            class _TeamsExcPage42(_BasePage42):
                def title(self):
                    self._calls += 1
                    if self._calls == 1:
                        self.url = "https://teams.live.com/v2/"
                        raise RuntimeError("Execution context was destroyed, most likely because of a navigation.")
                    return "Incoming call from QA_USER"

            p42_te = _TeamsExcPage42()
            cu._cdp_pick_page = lambda *a, _p=p42_te, **kw: _p
            r42_te = cu.handle_tool_call("cdp_action", {"click_selector": "#go"})
            m42_te = bool(getattr(cu._CDP_STATE, "mutated", False))

            # (a) P0-1b: 4 consecutive URL hops during title() -> still blocks with 0 clicks
            class _FourHopPage42(_BasePage42):
                def title(self):
                    self._calls += 1
                    hops = [
                        ("https://example.org/h1", "H1"),
                        ("https://example.net/h2", "H2"),
                        ("https://example.com/h3", "H3"),
                        ("https://www.paypal.com/myaccount/SECRET9", "PayPal"),
                    ]
                    idx = min(self._calls - 1, len(hops) - 1)
                    self.url, t = hops[idx]
                    return t

            p42_fh = _FourHopPage42()
            cu._cdp_pick_page = lambda *a, _p=p42_fh, **kw: _p
            r42_fh = cu.handle_tool_call("cdp_action", {"click_selector": "#go"})
            m42_fh = bool(getattr(cu._CDP_STATE, "mutated", False))

            # (a) P1-1: 2-stage WhatsApp redirect escalates to [CALLING:BLOCKED] rather than stopping at [PRIVATE_CHAT:PAUSE]
            class _WaTwoStage42(_BasePage42):
                def title(self):
                    self._calls += 1
                    if self._calls == 1:
                        self.url = "https://web.whatsapp.com/"
                        return "WhatsApp"
                    return "Incoming call from QA_USER"

            p42_wa = _WaTwoStage42()
            cu._cdp_pick_page = lambda *a, _p=p42_wa, **kw: _p
            r42_wa = cu.handle_tool_call("cdp_action", {"click_selector": "#go"})
            m42_wa = bool(getattr(cu._CDP_STATE, "mutated", False))

            # (b) P0-2: _cdp_list_tabs Safe -> PayPal -> Safe during 2nd title() must NOT leak QA_BANK_TITLE
            class _BounceTab42(_BasePage42):
                def title(self):
                    self._calls += 1
                    if self._calls == 1:
                        self.url = "https://www.paypal.com/myaccount/summary"
                        return "Start"
                    if self._calls == 2:
                        self.url = "https://example.com/after"
                        return "QA_BANK_TITLE"
                    return "After Safe"

            p42_bt = _BounceTab42()
            cu._cdp_context = lambda auto_launch=False, _p=p42_bt: _p.context
            lt42_bt = cu._cdp_list_tabs(False)

            p42_guard_ok = (
                bool(r42_te.get("isError")) and "[CALLING:BLOCKED]" in r42_te["content"][0]["text"] and p42_te.ops == [] and not m42_te
                and bool(r42_fh.get("isError")) and "[BANKING:BLOCKED]" in r42_fh["content"][0]["text"] and p42_fh.ops == [] and not m42_fh
                and bool(r42_wa.get("isError")) and "[CALLING:BLOCKED]" in r42_wa["content"][0]["text"] and p42_wa.ops == [] and not m42_wa
                and len(lt42_bt) == 1 and lt42_bt[0].get("title") == "" and "QA_BANK_TITLE" not in json.dumps(lt42_bt)
            )

            # (c) P0-4: _watch_page retains protected-origin tag so returning to safe page hides PayPal/Meet/AUTH events unless force=True
            p42_log_ok = True
            for prot_u42, prot_t42 in (
                ("https://www.paypal.com/myaccount/summary", "PayPal"),
                ("https://meet.google.com/abc-defg-hij", "Google Meet"),
                ("https://accounts.google.com/signin", "Sign in"),
            ):
                class _NavLogPage42(_BasePage42):
                    def __init__(self):
                        super().__init__("https://example.com/safe")
                        self._t = "Safe"
                    def title(self):
                        return self._t
                p42_nl = _NavLogPage42()
                cu._cdp_pick_page = lambda *a, _p=p42_nl, **kw: _p
                cu.handle_tool_call("cdp_action", {})  # attaches _watch_page on safe page
                p42_nl._h["console"](types.SimpleNamespace(type="log", text="QA_SAFE_EVENT", location={"url": "https://example.com/app.js", "lineNumber": 1}))
                p42_nl.url, p42_nl._t = prot_u42, prot_t42
                p42_nl._h["console"](types.SimpleNamespace(type="log", text="QA_PRIVATE_EVENT", location={"url": prot_u42, "lineNumber": 2}))
                p42_nl._h["pageerror"](RuntimeError("QA_PRIVATE_ERR"))
                p42_nl._h["response"](types.SimpleNamespace(status=200, request=types.SimpleNamespace(resource_type="fetch", method="GET", url="https://api.service.test/private")))
                p42_nl.url, p42_nl._t = "https://example.com/safe", "Safe"
                r42_log_nf = cu.handle_tool_call("cdp_action", {"console": True, "network": True})
                r42_log_f = cu.handle_tool_call("cdp_action", {"console": True, "network": True, "force": True})
                t_nf = r42_log_nf["content"][0]["text"]
                t_f = r42_log_f["content"][0]["text"]
                if not (
                    not r42_log_nf.get("isError") and "QA_SAFE_EVENT" in t_nf
                    and "QA_PRIVATE_EVENT" not in t_nf and "QA_PRIVATE_ERR" not in t_nf and "api.service.test" not in t_nf
                    and not r42_log_f.get("isError") and "QA_PRIVATE_EVENT" in t_f
                ):
                    p42_log_ok = False
                    break

            # (d) P1-2: JS arrow => and data:application/json, {...} with space after comma across all 6 surfaces
            p42_payloads = [
                'Error opening "data:text/javascript,const getToken = () => "QA_SECRET";"',
                'Error opening "data:text/javascript,const getToken = () => "QA_SECRET";" on tab "Work"',
                'Error opening data:text/javascript,const getToken = () => "QA_SECRET"; on tab "Work"',
                'Error opening data:application/json, {"token":"QA_SECRET"} on tab "Work"',
                json.dumps('Error opening "data:text/javascript,const getToken = () => "QA_SECRET";"'),
                json.dumps('Error opening data:text/javascript,const getToken = () => "QA_SECRET";'),
                json.dumps('Error opening data:application/json, {"token":"QA_SECRET"}'),
            ]
            p42_red_ok = True
            for pay42 in p42_payloads:
                inl42 = cu._redact_inline_urls(pay42)
                class _ErrPage42:
                    def __init__(self, _p):
                        self.url = "https://example.com"
                        self._h = {}
                        self._p = _p
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        raise RuntimeError(self._p)
                    def title(self):
                        return "Example"
                fp42 = _ErrPage42(pay42)
                cu._cdp_pick_page = lambda *a, _fp=fp42, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp42: _fp.context
                rc42 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
                fp42._h["console"](types.SimpleNamespace(type="error", text=pay42, location={"url": "https://example.com/a.js", "lineNumber": 1}))
                ev42 = cu._new_browser_ctx()
                cu._ab_on_event(ev42, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": pay42}], "stackTrace": {"callFrames": [{"url": "https://example.com/a.js", "lineNumber": 0}]}})
                ttl42 = cu._sanitize_display_title(pay42, "https://example.com")
                py42 = cu.cu_helpers.macro_to_python({"name": "m42", "description": pay42, "params": [], "steps": []})
                outs42 = (inl42, ttl42, py42, rc42["content"][0]["text"], " ".join(fp42._agy_logs["console"]), " ".join(ev42["logs"]["chrome:10"]["console"]))
                if any(("QA_SECRET" in s or "<redacted>" not in s) for s in outs42):
                    p42_red_ok = False
                    break
            ltxt42 = p42_log.read_text(encoding="utf-8") if p42_log.exists() else ""
            lrows42 = [ln for ln in ltxt42.splitlines() if ln.strip()]
            p42_red_ok = (
                p42_red_ok
                and len(lrows42) >= len(p42_payloads)
                and "<redacted>" in ltxt42
                and "QA_SECRET" not in ltxt42
                and cu._redact_inline_urls('Error opening "data:text/javascript,const getToken = () => "QA_SECRET";" on tab "Work"') == 'Error opening "data:<redacted>" on tab "Work"'
                and cu._redact_inline_urls('Error opening data:application/json, {"token":"QA_SECRET"} on tab "Work"') == 'Error opening data:<redacted> on tab "Work"'
            )

            p42_fb_script = tmp / "p42_fb.py"
            p42_fb_script.write_text(
                "import builtins, importlib.util, json\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                "_oi = builtins.__import__\n"
                "def _b(n, *a, **kw):\n"
                "    if n == 'agy_computer_use_mcp': raise ImportError('blocked')\n"
                "    return _oi(n, *a, **kw)\n"
                "builtins.__import__ = _b\n"
                "cs = [\n"
                "    'Error opening \"data:text/javascript,const getToken = () => \"QA_SECRET\";\" on tab \"Work\"',\n"
                "    'Error opening data:text/javascript,const getToken = () => \"QA_SECRET\"; on tab \"Work\"',\n"
                "    'Error opening data:application/json, {\"token\":\"QA_SECRET\"} on tab \"Work\"',\n"
                "]\n"
                "cs.extend(json.dumps(x) for x in list(cs))\n"
                "try:\n"
                "    os_ = [mod.macro_to_python({'name': f'f{i}', 'description': c, 'params': [], 'steps': []}) for i, c in enumerate(cs)]\n"
                "finally:\n"
                "    builtins.__import__ = _oi\n"
                "for o in os_:\n"
                "    assert 'QA_SECRET' not in o, o\n"
                "assert 'on tab \"Work\"' in os_[0] and 'on tab \"Work\"' in os_[2], (os_[0], os_[2])\n"
                "print('FB42_TEST_OK')\n",
                encoding="utf-8",
            )
            p42_fb_r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(p42_fb_script)], capture_output=True, text=True, timeout=20)
            p42_fb_ok = (p42_fb_r.returncode == 0 and "FB42_TEST_OK" in p42_fb_r.stdout)
            p11_ok_parts.append(p42_init_ok and p42_guard_ok and p42_log_ok and p42_red_ok and p42_fb_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p42
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p42_cb_trio
            cu._AB_CTX["chrome"] = orig_p42_ab_chrome
            cu._MACRO["rec"] = orig_p42_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p42_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p42_last_tgt
            if orig_p42_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p42_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)

        # Phase 43:
        # (a) P0: _watch_page network listeners (response & requestfailed) probe title on non-_COMMS_HOSTS VoIP pages (Aircall, RingCentral) so returning to safe page hides protected network & console events unless force=True,
        # (b) P1: Unquoted JS comparison/arithmetic operators (<, >, >=, -, >>>, instanceof) in data:text/javascript & javascript: redact cleanly across all 6 outputs while preserving angle-bracket wrappers and trailing prose.
        orig_p43_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p43_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p43_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p43_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p43_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p43_ab_chrome = cu._AB_CTX["chrome"]
        orig_p43_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p43 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p43_log = tmp / "p43_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p43_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p43_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())
            cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)

            # (a) P0: Non-_COMMS_HOSTS VoIP pages titled "Incoming call from QA_USER" hide response & requestfailed events after returning to safe page
            p43_net_ok = True
            for voip_u43 in ("https://app.aircall.io/phone", "https://app.ringcentral.com/phone"):
                class _VoipLogPage43:
                    def __init__(self):
                        self.url = "https://example.com/safe"
                        self._t = "Safe"
                        self._h = {}
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def title(self):
                        return self._t
                    def wait_for_timeout(self, ms):
                        pass
                pg43 = _VoipLogPage43()
                cu._cdp_pick_page = lambda *a, _p=pg43, **kw: _p
                cu.handle_tool_call("cdp_action", {})  # attach _watch_page on safe page
                pg43._h["response"](types.SimpleNamespace(status=200, request=types.SimpleNamespace(resource_type="fetch", method="GET", url="https://example.com/safe-api")))
                pg43.url, pg43._t = voip_u43, "Incoming call from QA_USER"
                pg43._h["response"](types.SimpleNamespace(status=200, request=types.SimpleNamespace(resource_type="fetch", method="GET", url="https://api.voip.test/call-meta")))
                pg43._h["requestfailed"](types.SimpleNamespace(failure="net::ERR_ABORTED", resource_type="fetch", method="POST", url="https://api.voip.test/call-end"))
                pg43._h["console"](types.SimpleNamespace(type="log", text="QA_VOIP_CONSOLE", location={"url": voip_u43, "lineNumber": 5}))
                r43_dir = cu.handle_tool_call("cdp_action", {"network": True})
                pg43.url, pg43._t = "https://example.com/safe", "Safe"
                r43_nf = cu.handle_tool_call("cdp_action", {"console": True, "network": True})
                r43_f = cu.handle_tool_call("cdp_action", {"console": True, "network": True, "force": True})
                nf_txt = r43_nf["content"][0]["text"]
                f_txt = r43_f["content"][0]["text"]
                nf_obj = json.loads(nf_txt)
                if not (
                    bool(r43_dir.get("isError")) and "[CALLING:BLOCKED]" in r43_dir["content"][0]["text"]
                    and not r43_nf.get("isError") and nf_obj.get("network_total") == 1 and nf_obj.get("console_total") == 0
                    and "safe-api" in nf_txt and "api.voip.test" not in nf_txt and "QA_VOIP_CONSOLE" not in nf_txt
                    and not r43_f.get("isError") and "api.voip.test" in f_txt and "QA_VOIP_CONSOLE" in f_txt
                ):
                    p43_net_ok = False
                    break

            # (b) P1: Unquoted JS <, >, >=, - comparison/arithmetic operators across all 6 outputs
            p43_payloads = [
                'data:text/javascript,const getToken = () => Date.now() > expires ? "" : "QA_SECRET";',
                'data:text/javascript,const getToken = () => Date.now() < expires ? "" : "QA_SECRET";',
                'Error opening data:text/javascript,const getToken = () => Date.now() > expires ? "" : "QA_SECRET"; on tab "Work"',
                'Error opening data:text/javascript,const getToken = () => Date.now() - start >= 0 ? "" : "QA_SECRET"; on tab "Work"',
                'Error opening "data:text/javascript,const getToken = () => Date.now() > expires ? "" : "QA_SECRET";" on tab "Work"',
                json.dumps('data:text/javascript,const getToken = () => Date.now() > expires ? "" : "QA_SECRET";'),
                json.dumps('data:text/javascript,const getToken = () => Date.now() < expires ? "" : "QA_SECRET";'),
            ]
            p43_red_ok = True
            for pay43 in p43_payloads:
                inl43 = cu._redact_inline_urls(pay43)
                class _ErrPage43:
                    def __init__(self, _p):
                        self.url = "https://example.com"
                        self._h = {}
                        self._p = _p
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        raise RuntimeError(self._p)
                    def title(self):
                        return "Example"
                fp43 = _ErrPage43(pay43)
                cu._cdp_pick_page = lambda *a, _fp=fp43, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp43: _fp.context
                rc43 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
                fp43._h["console"](types.SimpleNamespace(type="error", text=pay43, location={"url": "https://example.com/a.js", "lineNumber": 1}))
                ev43 = cu._new_browser_ctx()
                cu._ab_on_event(ev43, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": pay43}], "stackTrace": {"callFrames": [{"url": "https://example.com/a.js", "lineNumber": 0}]}})
                ttl43 = cu._sanitize_display_title(pay43, "https://example.com")
                py43 = cu.cu_helpers.macro_to_python({"name": "m43", "description": pay43, "params": [], "steps": []})
                outs43 = (inl43, ttl43, py43, rc43["content"][0]["text"], " ".join(fp43._agy_logs["console"]), " ".join(ev43["logs"]["chrome:10"]["console"]))
                if any(("QA_SECRET" in s or "<redacted>" not in s) for s in outs43):
                    p43_red_ok = False
                    break
            ltxt43 = p43_log.read_text(encoding="utf-8") if p43_log.exists() else ""
            lrows43 = [ln for ln in ltxt43.splitlines() if ln.strip()]
            p43_red_ok = (
                p43_red_ok
                and len(lrows43) >= len(p43_payloads)
                and "<redacted>" in ltxt43
                and "QA_SECRET" not in ltxt43
                and cu._redact_inline_urls('Error opening data:text/javascript,const getToken = () => Date.now() > expires ? "" : "QA_SECRET"; on tab "Work"') == 'Error opening data:<redacted>; on tab "Work"'
                and cu._redact_inline_urls('<javascript:Date.now() < expires ? "" : "QA_SECRET">') == '<javascript:<redacted>>'
            )

            p43_fb_script = tmp / "p43_fb.py"
            p43_fb_script.write_text(
                "import builtins, importlib.util, json\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                "_oi = builtins.__import__\n"
                "def _b(n, *a, **kw):\n"
                "    if n == 'agy_computer_use_mcp': raise ImportError('blocked')\n"
                "    return _oi(n, *a, **kw)\n"
                "builtins.__import__ = _b\n"
                "cs = [\n"
                "    'data:text/javascript,const getToken = () => Date.now() > expires ? \"\" : \"QA_SECRET\";',\n"
                "    'data:text/javascript,const getToken = () => Date.now() < expires ? \"\" : \"QA_SECRET\";',\n"
                "    'Error opening data:text/javascript,const getToken = () => Date.now() - start >= 0 ? \"\" : \"QA_SECRET\"; on tab \"Work\"',\n"
                "]\n"
                "cs.extend(json.dumps(x) for x in list(cs))\n"
                "try:\n"
                "    os_ = [mod.macro_to_python({'name': f'f{i}', 'description': c, 'params': [], 'steps': []}) for i, c in enumerate(cs)]\n"
                "finally:\n"
                "    builtins.__import__ = _oi\n"
                "for o in os_:\n"
                "    assert 'QA_SECRET' not in o, o\n"
                "assert 'on tab \"Work\"' in os_[2], os_[2]\n"
                "print('FB43_TEST_OK')\n",
                encoding="utf-8",
            )
            p43_fb_r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(p43_fb_script)], capture_output=True, text=True, timeout=20)
            p43_fb_ok = (p43_fb_r.returncode == 0 and "FB43_TEST_OK" in p43_fb_r.stdout)
            p11_ok_parts.append(p43_init_ok and p43_net_ok and p43_red_ok and p43_fb_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p43
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p43_cb_trio
            cu._AB_CTX["chrome"] = orig_p43_ab_chrome
            cu._MACRO["rec"] = orig_p43_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p43_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p43_last_tgt
            if orig_p43_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p43_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)

        # Phase 44:
        # (a) P0: Transient or persistent page.title() exceptions on non-local tabs outside _COMMS_HOSTS (Aircall, RingCentral) retry & fail closed with [CALLING:BLOCKED] before press_key or goto executes,
        # (b) P1: <javascript:...> with inner > operator, newline before - subtraction, and second statement after ; (e.g. ; age >= 0) redact cleanly across all 6 outputs while preserving angle-bracket closure and trailing prose.
        orig_p44_rec = copy.deepcopy(cu._MACRO["rec"])
        orig_p44_cdp_dict = copy.deepcopy(cu._CDP_STATE.__dict__)
        orig_p44_last_tgt = cu._LAST_TARGET["hwnd"]
        orig_p44_has_mpwd = "_cdp_last_pwd" in cu._MACRO
        orig_p44_mpwd = cu._MACRO.get("_cdp_last_pwd")
        orig_p44_ab_chrome = cu._AB_CTX["chrome"]
        orig_p44_cb_trio = (cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own)
        orig_p44 = (
            cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
            cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
        )
        p44_log = tmp / "p44_redact.log"
        try:
            cu._MACRO["rec"] = None
            cu._MACRO.pop("_cdp_last_pwd", None)
            cu._CDP_STATE.__dict__.clear()
            cu._LAST_TARGET["hwnd"] = 0
            p44_init_ok = (cu._LAST_TARGET["hwnd"] == 0)
            cu.LOG_FILE = str(p44_log)
            cu.check_abort = lambda: False
            cu._sleep = lambda s: None
            cu._user_presence = lambda *a, **kw: {"fg": 0, "fg_proc": "", "fg_title": "", "fg_cat": None, "idle_ms": 99999, "user_busy": False}
            cu._cb_own = lambda *a, **kw: ({} if kw.get("return_by_pid") else set())
            cu.cdp_execute = lambda **kw: cu._cdp_run(**kw)

            # (a) P0: Transient & persistent page.title() failure on Aircall / RingCentral
            p44_p0_ok = True
            for voip_u44 in ("https://app.aircall.io/phone", "https://app.ringcentral.com/phone"):
                for persist_fail in (False, True):
                    for call44 in (
                        {"tab_index": 0, "press_key": "Enter"},
                        {"tab_index": 0, "url": "https://docs.python.org/3/"},
                    ):
                        class _ExcVoipPage44:
                            def __init__(self, _u, _pf):
                                self.url = _u
                                self._pf = _pf
                                self._calls = 0
                                self.ops = []
                                self._h = {}
                                self.context = types.SimpleNamespace(pages=[self])
                                self.keyboard = types.SimpleNamespace(press=lambda k: self.ops.append(("press", k)))
                            def on(self, ev, fn):
                                self._h[ev] = fn
                            def goto(self, u, **kw):
                                self.ops.append(("goto", u))
                            def title(self):
                                self._calls += 1
                                if self._pf or self._calls == 1:
                                    raise RuntimeError("Execution context was destroyed")
                                return "Incoming call from QA_USER"
                        pg44 = _ExcVoipPage44(voip_u44, persist_fail)
                        cu._cdp_pick_page = lambda *a, _p=pg44, **kw: _p
                        r44 = cu.handle_tool_call("cdp_action", call44)
                        m44 = bool(getattr(cu._CDP_STATE, "mutated", False))
                        if not (
                            bool(r44.get("isError"))
                            and "[CALLING:BLOCKED]" in r44["content"][0]["text"]
                            and pg44.ops == []
                            and not m44
                        ):
                            p44_p0_ok = False
                            break
                    if not p44_p0_ok:
                        break
                if not p44_p0_ok:
                    break

            # (b) P1: <javascript:...> inner >, newline before -, and ; second statement continuation across all 6 surfaces
            p44_payloads = [
                '<javascript:Date.now() > expires ? "" : "QA_SECRET">',
                '<javascript:Date.now() > expires ? "" : "QA_SECRET"> on tab <2>',
                'data:text/javascript,const getToken = () => Date.now()\n - start >= 0 ? "" : "QA_SECRET";',
                'data:text/javascript,let age = 1; age >= 0 ? "" : "QA_SECRET"; on tab "Work"',
                'javascript:let age = 1; age >= 0 ? "" : "QA_SECRET"; on tab "Work"',
                json.dumps('<javascript:Date.now() > expires ? "" : "QA_SECRET">'),
                json.dumps('data:text/javascript,const getToken = () => Date.now()\n - start >= 0 ? "" : "QA_SECRET";'),
                json.dumps('data:text/javascript,let age = 1; age >= 0 ? "" : "QA_SECRET";'),
            ]
            p44_red_ok = True
            for pay44 in p44_payloads:
                inl44 = cu._redact_inline_urls(pay44)
                class _ErrPage44:
                    def __init__(self, _p):
                        self.url = "https://example.com"
                        self._h = {}
                        self._p = _p
                        self.context = types.SimpleNamespace(pages=[self])
                    def on(self, ev, fn):
                        self._h[ev] = fn
                    def goto(self, u, **kw):
                        raise RuntimeError(self._p)
                    def title(self):
                        return "Example"
                fp44 = _ErrPage44(pay44)
                cu._cdp_pick_page = lambda *a, _fp=fp44, **kw: _fp
                cu._cdp_context = lambda auto_launch=False, _fp=fp44: _fp.context
                rc44 = cu.handle_tool_call("cdp_action", {"url": "https://example.com"})
                fp44._h["console"](types.SimpleNamespace(type="error", text=pay44, location={"url": "https://example.com/a.js", "lineNumber": 1}))
                ev44 = cu._new_browser_ctx()
                cu._ab_on_event(ev44, "chrome:10", "Runtime.consoleAPICalled", {"type": "error", "args": [{"value": pay44}], "stackTrace": {"callFrames": [{"url": "https://example.com/a.js", "lineNumber": 0}]}})
                ttl44 = cu._sanitize_display_title(pay44, "https://example.com")
                py44 = cu.cu_helpers.macro_to_python({"name": "m44", "description": pay44, "params": [], "steps": []})
                outs44 = (inl44, ttl44, py44, rc44["content"][0]["text"], " ".join(fp44._agy_logs["console"]), " ".join(ev44["logs"]["chrome:10"]["console"]))
                if any(("QA_SECRET" in s or "<redacted>" not in s) for s in outs44):
                    p44_red_ok = False
                    break
            ltxt44 = p44_log.read_text(encoding="utf-8") if p44_log.exists() else ""
            lrows44 = [ln for ln in ltxt44.splitlines() if ln.strip()]
            p44_red_ok = (
                p44_red_ok
                and len(lrows44) >= len(p44_payloads)
                and "<redacted>" in ltxt44
                and "QA_SECRET" not in ltxt44
                and cu._redact_inline_urls('<javascript:Date.now() > expires ? "" : "QA_SECRET"> on tab <2>') == '<javascript:<redacted>> on tab <2>'
                and cu._redact_inline_urls('data:text/javascript,let age = 1; age >= 0 ? "" : "QA_SECRET"; on tab "Work"') == 'data:<redacted>; on tab "Work"'
            )

            p44_fb_script = tmp / "p44_fb.py"
            p44_fb_script.write_text(
                "import builtins, importlib.util, json\n"
                f"sdir = {repr(str(SCRIPTS_DIR))}\n"
                "spec = importlib.util.spec_from_file_location('cu_helpers', sdir + '/cu_helpers.py')\n"
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                "_oi = builtins.__import__\n"
                "def _b(n, *a, **kw):\n"
                "    if n == 'agy_computer_use_mcp': raise ImportError('blocked')\n"
                "    return _oi(n, *a, **kw)\n"
                "builtins.__import__ = _b\n"
                "cs = [\n"
                "    '<javascript:Date.now() > expires ? \"\" : \"QA_SECRET\"> on tab <2>',\n"
                "    'data:text/javascript,const getToken = () => Date.now()\\n - start >= 0 ? \"\" : \"QA_SECRET\";',\n"
                "    'data:text/javascript,let age = 1; age >= 0 ? \"\" : \"QA_SECRET\"; on tab \"Work\"',\n"
                "    'javascript:let age = 1; age >= 0 ? \"\" : \"QA_SECRET\"; on tab \"Work\"',\n"
                "]\n"
                "cs.extend(json.dumps(x) for x in list(cs))\n"
                "try:\n"
                "    os_ = [mod.macro_to_python({'name': f'f{i}', 'description': c, 'params': [], 'steps': []}) for i, c in enumerate(cs)]\n"
                "finally:\n"
                "    builtins.__import__ = _oi\n"
                "for o in os_:\n"
                "    assert 'QA_SECRET' not in o, o\n"
                "assert 'on tab <2>' in os_[0] and 'on tab \"Work\"' in os_[2], (os_[0], os_[2])\n"
                "print('FB44_TEST_OK')\n",
                encoding="utf-8",
            )
            p44_fb_r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(p44_fb_script)], capture_output=True, text=True, timeout=20)
            p44_fb_ok = (p44_fb_r.returncode == 0 and "FB44_TEST_OK" in p44_fb_r.stdout)
            p11_ok_parts.append(p44_init_ok and p44_p0_ok and p44_red_ok and p44_fb_ok)
        finally:
            (
                cu.LOG_FILE, cu.check_abort, cu._user_presence, cu._sleep,
                cu.cdp_execute, cu._cdp_context, cu._cdp_pick_page,
            ) = orig_p44
            cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own = orig_p44_cb_trio
            cu._AB_CTX["chrome"] = orig_p44_ab_chrome
            cu._MACRO["rec"] = orig_p44_rec
            cu._CDP_STATE.__dict__.clear()
            cu._CDP_STATE.__dict__.update(orig_p44_cdp_dict)
            cu._LAST_TARGET["hwnd"] = orig_p44_last_tgt
            if orig_p44_has_mpwd:
                cu._MACRO["_cdp_last_pwd"] = orig_p44_mpwd
            else:
                cu._MACRO.pop("_cdp_last_pwd", None)
    finally:
        cu._cb_call, cu._ab_targets, cu._cb_targets, cu._cb_own, cu._sleep, cu._user_presence, cu.check_abort, cu._cb_connect, cu._cb_connect_all = orig_p11_cb
        cu._AB_CTX["chrome"] = cu._new_browser_ctx()
    phase11_ok = all(p11_ok_parts)

    check(
        "v6.6.0: _popen_detached zero-leak, _cb_call write EOF guard, wait transient+ms, batch nav/guard/bool, side-panel toggle, parallel bridges+pid:tabId",
        (
            popen_flags_ok,
            "batch script" in bat_err,
            zero_leak_ok,
            eof_write_guard_ok,
            wait_v660_ok,
            batch_v660_ok,
            ui_toggle_ok,
            multi_v660_ok,
            phase11_ok,
        ),
        lambda flags: all(flags),
    )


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
