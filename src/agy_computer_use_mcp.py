#!/usr/bin/env python3
"""
Antigravity Native Computer & Browser Automation MCP Server (v6.6.0).
Standalone MCP server (stdio, JSON-RPC 2.0), Windows only.

Architecture:
1. Desktop attachment + per-monitor DPI awareness, so screenshot and click coordinates match.
2. Input via SendInput (keyboard, mouse, wheel, drag). Text is typed as Unicode key events
   (no clipboard) or pasted for long text (clipboard text is restored afterwards).
3. Windows UI Automation: window list, numbered element list (observe / ui_tree) with refs that
   click_element / set_value accept, accent-insensitive name matching, wait_for polling.
   Chromium page accessibility is woken via WM_GETOBJECT so web content is readable without screenshots.
4. Screenshots carry a shot_id: input tools take x,y in that image's pixels and convert them to
   screen coordinates themselves, so the model never does scale arithmetic.
5. Persistent Playwright CDP bridge to Chrome (launches a separate debug Chrome only with auto_launch=true),
   with per-tab console + network recording (cdp_action console=true / network=true).
7. Macros: record successful input actions once (macro start/stop -> ~/.gemini/macros/*.json) and replay them
   without the model (windows by app + title, elements by name, {{param}} text, password fields never stored).
8. app_browser: drives the Antigravity app's own built-in browser tabs (right-hand pane) over the app's DevTools
   port (%APPDATA%/Antigravity/DevToolsActivePort): pages only in `webview` targets; in the app UI it presses
   nothing but the side panel's Toggle / New tab / Browser buttons (fixed data-testid) to open a tab.
6. Safety: sticky ESC abort flag checked before every action, confirmation for dangerous hotkeys,
   optional foreground-window allowlist, verified auto-focus via optional hwnd on input tools, JSONL action log.

Environment variables:
  AGY_CU_ALLOW_TITLES   comma-separated title substrings; input actions only run when the
                        foreground window title matches one of them (unset = no restriction)
  AGY_CU_CDP_PORT       Chrome debug port (default 9222)
  AGY_CU_CHROME_PROFILE user-data-dir used when auto-launching Chrome
  AGY_CU_LOG            action log path (default %TEMP%\\agy_computer_use.log)
"""
from __future__ import annotations

import atexit
import base64
import ctypes
import collections
import concurrent.futures
import sys

_IS_WINDOWS = sys.platform == "win32"
if _IS_WINDOWS:
    from ctypes import wintypes
else:
    wintypes = None

import difflib
import hashlib
import hmac
import io
import itertools
import json
import math
import os
import queue
import re
import shutil
import tempfile
import socket
import struct
import subprocess
import threading
import time
import unicodedata
import urllib.parse
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import cu_helpers

SERVER_VERSION = "6.6.0"
_SELF_ELEVATED = cu_helpers.is_current_process_elevated() if _IS_WINDOWS else False
_SESSION_GRANT = {"hwnd_root": 0, "allow_while_calling": False}


def _as_bool(val, default: bool = False) -> bool:
    """Strict boolean parser: prevents string 'false'/'0' or arbitrary numbers from silently becoming True."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, int) and val in (0, 1):
        return bool(val)
    if isinstance(val, float) and val in (0.0, 1.0):
        return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1", "yes"):
            return True
        if s in ("false", "0", "no", ""):
            return False
    raise ValueError(f"Invalid boolean value: {val!r}")

# ---------------------------------------------------------------- Win32 setup
if _IS_WINDOWS:
    u32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    k32 = ctypes.windll.kernel32

    # DPI awareness first: every coordinate below is in physical pixels.
    try:
        u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            u32.SetProcessDPIAware()
        except Exception:
            pass

    u32.GetDC.restype = wintypes.HDC
    u32.GetDC.argtypes = [wintypes.HWND]
    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    u32.GetAncestor.restype = wintypes.HWND
    u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    u32.WindowFromPoint.restype = wintypes.HWND
    u32.WindowFromPoint.argtypes = [wintypes.POINT]
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    u32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                        wintypes.UINT, wintypes.UINT, ctypes.c_void_p]
    u32.OpenDesktopW.restype = wintypes.HANDLE
    u32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    # ---------------------------------------------------------------- SendInput structures
    ULONG_PTR = ctypes.c_size_t


    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


    u32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    u32.SendInput.restype = wintypes.UINT


    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


    u32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
    u32.GetLastInputInfo.restype = wintypes.BOOL
    k32.GetTickCount64.argtypes = []
    k32.GetTickCount64.restype = ctypes.c_uint64
else:
    u32 = None
    gdi32 = None
    k32 = None
    INPUT = None

_SELF_INPUT_SPAN = {"t0": 0, "t1": 0, "valid": False}


def _user_idle_ms() -> int | None:
    """Milliseconds since last real human OS input (ignoring our own SendInput calls, 32-bit wrap-safe)."""
    lii = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    if not u32.GetLastInputInfo(ctypes.byref(lii)):
        return None
    now32 = k32.GetTickCount64() & 0xFFFFFFFF
    if _SELF_INPUT_SPAN["valid"]:
        t0, t1 = _SELF_INPUT_SPAN["t0"], _SELF_INPUT_SPAN["t1"]
        span = (t1 - t0) & 0xFFFFFFFF
        if span < 10_000 and ((lii.dwTime - t0) & 0xFFFFFFFF) <= span + 50:
            return None
    return int((now32 - lii.dwTime) & 0xFFFFFFFF)

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
BUTTON_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}

VK_MAP = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12, "shift": 0x10,
    "win": 0x5B, "super": 0x5B, "cmd": 0x5B,
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "space": 0x20, "capslock": 0x14, "printscreen": 0x2C, "apps": 0x5D,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pageup": 0x21, "pagedown": 0x22, "home": 0x24, "end": 0x23,
}
for _i in range(1, 25):
    VK_MAP[f"f{_i}"] = 0x6F + _i
for _i in range(10):
    VK_MAP[f"num{_i}"] = 0x60 + _i
VK_MAP.update({"num*": 0x6A, "num+": 0x6B, "num-": 0x6D, "num.": 0x6E, "num/": 0x6F})
EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D}
VK_ESC = 0x1B
VK_MENU = 0x12

# Compared as virtual-key codes, so aliases (cmd/super = win, menu = alt, del = delete) cannot bypass it.
_VK_WIN, _VK_ALT, _VK_CTRL, _VK_SHIFT, _VK_DEL = 0x5B, 0x12, 0x11, 0x10, 0x2E
DANGEROUS_HOTKEYS = [
    {_VK_WIN, 0x52}, {_VK_ALT, 0x73}, {_VK_CTRL, _VK_ALT, _VK_DEL}, {_VK_CTRL, _VK_SHIFT, _VK_DEL},
    {_VK_WIN, 0x4C}, {_VK_WIN, 0x58},  # win+r, alt+f4, ctrl+alt+del, ctrl+shift+del, win+l, win+x
]
# Left/right variants -> generic modifier.
_VK_GENERIC = {0x5C: _VK_WIN, 0xA0: _VK_SHIFT, 0xA1: _VK_SHIFT, 0xA2: _VK_CTRL, 0xA3: _VK_CTRL,
               0xA4: _VK_ALT, 0xA5: _VK_ALT}

_SID = "".join(ch for ch in os.environ.get("AGY_CU_SESSION_ID", "") if ch.isalnum() or ch in "-_")[:24]
_SFX = f"_{_SID}" if _SID else ""
ABORT_FLAG_FILE = os.path.join(os.environ.get("TEMP", "."), f"agy_computer_use_abort{_SFX}.flag")
SYNTH_ESC_FILE = os.path.join(os.environ.get("TEMP", "."), f"agy_computer_use_synth_esc{_SFX}.ts")
LOG_FILE = os.environ.get("AGY_CU_LOG", os.path.join(os.environ.get("TEMP", "."), "agy_computer_use.log"))
CDP_PORT = int(os.environ.get("AGY_CU_CDP_PORT", "9222"))
CHROME_PROFILE = os.environ.get("AGY_CU_CHROME_PROFILE", str(Path.home() / ".gemini" / "chrome_debug_profile"))
OVERLAY_PROC = None


class AbortedError(Exception):
    pass


# ---------------------------------------------------------------- Overlay / abort / log
OVERLAY_TITLE = f"AGY_Computer_Use_Overlay{_SFX}"


def _find_overlay() -> int:
    return int(u32.FindWindowW(None, OVERLAY_TITLE) or 0)


def start_overlay(title: str = "Antigravity đang thao tác trên máy tính của bạn", hwnd: int | None = None,
                  allow_while_calling: bool = False) -> str:
    global OVERLAY_PROC
    stop_overlay()
    _clear_abort()  # a new session starts with a clean abort flag
    _SESSION_GRANT.update(hwnd_root=0, allow_while_calling=False)
    if allow_while_calling:
        if not hwnd:
            raise ValueError("allow_while_calling=True requires an explicit target hwnd")
        if not u32.IsWindow(int(hwnd)):
            raise RuntimeError(f"HWND {hwnd} does not exist (call list_windows again)")
        t_proc = _process_name(int(hwnd)) or ""
        t_title = _window_text(int(hwnd)) or ""
        t_cat = cu_helpers.classify_desktop_window(t_proc, t_title)
        if t_cat in ("CALLING", "BANKING", "PRIVATE_CHAT"):
            raise PermissionError(
                f"[{t_cat}:BLOCKED] Cannot scope allow_while_calling=True onto {_safe_win_title(t_title, t_proc, t_cat, 55)!r} ({t_proc}) itself."
            )
        if not _SELF_ELEVATED and cu_helpers.is_window_elevated(_root(int(hwnd)), u32, k32):
            raise PermissionError(f"[ADMIN:BLOCKED] Window {_safe_win_title(t_title, t_proc, t_cat, 55)!r} ({t_proc}) runs as Administrator.")
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agy_screen_overlay.py")
    if not os.path.exists(script_path):
        if allow_while_calling and hwnd:
            _SESSION_GRANT.update(hwnd_root=_root(int(hwnd)), allow_while_calling=True)
        return "Overlay script not found"
    prev = int(u32.GetForegroundWindow() or 0)
    target_h = int(hwnd or _LAST_TARGET.get("hwnd") or prev or 0)
    cmd = [sys.executable, script_path, "--title", title, "--parent-pid", str(os.getpid())]
    if target_h:
        cmd += ["--hwnd", str(target_h)]
    if _SID:
        cmd += ["--session", _SID]
    # DEVNULL: the child must not hold the JSON-RPC stdin/stdout pipes; --parent-pid: it closes itself
    # when this server exits, even if stop_overlay is never called.
    OVERLAY_PROC = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=0x08000000)  # CREATE_NO_WINDOW
    end = time.time() + 3.0  # return only once the overlay exists, so it never shows up as a 'new window' later
    while time.time() < end and not _find_overlay():
        time.sleep(0.025)
    if prev and int(u32.GetForegroundWindow() or 0) != prev:
        focus_window_by_hwnd(prev)  # Tk may grab the focus while creating the window: hand it back
    if allow_while_calling and hwnd:
        _SESSION_GRANT.update(hwnd_root=_root(int(hwnd)), allow_while_calling=True)
        return f"Started screen overlay indicator (ESC aborts; scoped focus allowed for HWND {int(hwnd)} while calling)"
    return "Started screen overlay indicator (ESC aborts)"


def stop_overlay() -> str:
    global OVERLAY_PROC
    _SESSION_GRANT.update(hwnd_root=0, allow_while_calling=False)
    _release_held_keys()
    if OVERLAY_PROC and OVERLAY_PROC.poll() is None:
        try:
            OVERLAY_PROC.terminate()
            OVERLAY_PROC.wait(timeout=1.0)
        except Exception:
            pass
    OVERLAY_PROC = None
    # Overlays left by an earlier server process (crash, restart) are not our child: close them by window.
    end = time.time() + 1.5
    while time.time() < end:
        h = _find_overlay()
        if not h:
            break
        u32.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE
        time.sleep(0.1)
    # NOTE: the abort flag is intentionally kept; only start_overlay clears it.
    return "Stopped screen overlay indicator"


def _clear_abort() -> None:
    try:
        if os.path.exists(ABORT_FLAG_FILE):
            os.remove(ABORT_FLAG_FILE)
    except Exception:
        pass


def check_abort() -> bool:
    """Sticky: stays True until start_overlay() is called again."""
    return os.path.exists(ABORT_FLAG_FILE)


_HELD_VKS: list[int] = []  # keys pressed by key_event(action='down') and not released yet


_ORIG_SEND = None


def _release_vks(target_vks) -> None:
    """Release a specific subset of currently held VKs (preserving pre-held modifiers; retaining failed releases)."""
    if not _HELD_VKS or not target_vks:
        return
    tset = set(target_vks)
    held = [v for v in reversed(_HELD_VKS) if v in tset]
    if not held:
        return
    if _ORIG_SEND is not None and _send is not _ORIG_SEND:
        try:
            res_s = _send([_key_input(v, False) for v in held])
            if res_s is None or res_s is True:
                sent_m = len(held)
            elif res_s is False:
                sent_m = 0
            elif isinstance(res_s, int) and not isinstance(res_s, bool):
                sent_m = max(0, min(res_s, len(held)))
            else:
                sent_m = len(held)
        except (AbortedError, KeyboardInterrupt):
            raise
        except Exception:
            sent_m = 0
        if sent_m > 0:
            delivered_m = set(held[:sent_m])
            _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv not in delivered_m]
        for v in held[sent_m:]:
            try:
                r1 = _send([_key_input(v, False)])
                if r1 is None or r1 is True or (isinstance(r1, int) and not isinstance(r1, bool) and r1 >= 1):
                    _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv != v]
            except (AbortedError, KeyboardInterrupt):
                raise
            except Exception:
                pass
        return
    try:
        sent = _send_raw([_key_input(v, False) for v in held])
    except (AbortedError, KeyboardInterrupt):
        raise
    except Exception:
        sent = 0
    if sent > 0:
        delivered = set(held[:sent])
        _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv not in delivered]
    for v in held[sent:]:
        try:
            if _send_raw([_key_input(v, False)]) == 1:
                _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv != v]
        except (AbortedError, KeyboardInterrupt):
            raise
        except Exception:
            pass


def _release_held_keys() -> None:
    """Release keys key_event left down, so an abort or exit never leaves Shift/Ctrl/Win stuck."""
    _release_vks(list(_HELD_VKS))


_SENSITIVE_LOG_KEYS = {
    "text", "evaluate", "fill_text", "value", "params", "script", "code",
    "query", "ocr_query", "expect_url",
    "selector", "click_selector", "fill_selector", "wait_selector", "expect_selector",
}


def _parse_url_secrets(u: str, _depth: int = 0) -> tuple[str, list[str]]:
    secrets: list[str] = []
    if _depth > 4:
        return "<redacted>", [u] if len(u) >= 2 else []
    def _add_sec(val: str) -> None:
        if isinstance(val, str) and len(val) >= 2:
            secrets.append(val)
            st = val.strip()
            if len(st) >= 2 and st != val:
                secrets.append(st)
            try:
                uq = urllib.parse.unquote(val)
                if len(uq) >= 2 and uq != val:
                    secrets.append(uq)
            except Exception:
                pass

    def _add_kv_secrets(raw_kv: str) -> None:
        _add_sec(raw_kv)
        candidates = [raw_kv]
        try:
            uq_kv = urllib.parse.unquote(raw_kv)
            if uq_kv != raw_kv:
                candidates.append(uq_kv)
        except Exception:
            pass
        for cand in candidates:
            for _, kv_v in urllib.parse.parse_qsl(cand, keep_blank_values=False):
                _add_sec(kv_v)
            for part in re.split(r"[&;]", cand):
                if "=" in part:
                    _add_sec(part.split("=", 1)[1])

    m_ws0 = re.match(r"^(\s*)(.*)$", u, re.S)
    ws0, u0 = (m_ws0.group(1), m_ws0.group(2)) if m_ws0 else ("", u)
    m_wrap0 = re.match(r"^((?:blob|filesystem|view-source):)(.*)$", u0, re.I | re.S)
    if m_wrap0:
        inner_red, inner_secs = _parse_url_secrets(m_wrap0.group(2), _depth + 1)
        secrets.extend(inner_secs)
        return f"{ws0}{m_wrap0.group(1)}{inner_red}", secrets
    m_opq = re.match(
        r"^((?:data|javascript|vbscript|mailto|tel|sms|urn|magnet|intent|chrome|edge|devtools|chrome-extension|moz-extension):)(.*)$",
        u0, re.I | re.S,
    )
    if m_opq:
        payload0 = m_opq.group(2)
        _add_sec(payload0)
        _add_kv_secrets(payload0)
        opq_pre_frag, opq_hsep, opq_frag = payload0.partition("#")
        if opq_hsep and opq_frag:
            _add_sec(opq_frag)
            _add_kv_secrets(opq_frag)
            try:
                uq_of = urllib.parse.unquote(opq_frag)
            except Exception:
                uq_of = opq_frag
            _, of_secs = _parse_url_secrets(uq_of, _depth + 1)
            secrets.extend(of_secs)
        opq_head, opq_qsep, opq_query = opq_pre_frag.partition("?")
        if opq_head:
            _add_sec(opq_head)
            _add_kv_secrets(opq_head)
            if "@" in opq_head:
                for sub_p in opq_head.split("@"):
                    _add_sec(sub_p)
                    if ":" in sub_p:
                        _add_sec(sub_p.split(":", 1)[1])
        if opq_qsep and opq_query:
            _add_sec(opq_query)
            _add_kv_secrets(opq_query)
        return f"{ws0}{m_opq.group(1)}<redacted>", secrets
    if re.match(r"^about:", u0, re.I):
        if re.match(r"^about:[A-Za-z0-9_-]*$", u0, re.I):
            return u, secrets
        _, ab_pay = u0.split(":", 1)
        _add_sec(ab_pay)
        _add_kv_secrets(ab_pay)
        ab_pre_frag, ab_hsep, ab_frag = ab_pay.partition("#")
        if ab_hsep and ab_frag:
            _add_sec(ab_frag)
            _add_kv_secrets(ab_frag)
        ab_head, ab_qsep, ab_query = ab_pre_frag.partition("?")
        if ab_head:
            _add_sec(ab_head)
            _add_kv_secrets(ab_head)
        if ab_qsep and ab_query:
            _add_sec(ab_query)
            _add_kv_secrets(ab_query)
        return f"{ws0}about:<redacted>", secrets

    before_frag, hash_sep, frag = u.partition("#")
    if hash_sep:
        if frag:
            _add_kv_secrets(frag)
            try:
                uq_f = urllib.parse.unquote(frag)
            except Exception:
                uq_f = frag
            _, f_secs = _parse_url_secrets(uq_f, _depth + 1)
            secrets.extend(f_secs)
            red_frag = "<redacted>"
        else:
            red_frag = ""
    else:
        red_frag = ""

    head, q_sep, query = before_frag.partition("?")
    if q_sep:
        if query:
            _add_kv_secrets(query)
            red_query = "<redacted>"
        else:
            red_query = ""
    else:
        red_query = ""

    m_ws = re.match(r"^(\s*)(.*)$", head, re.S)
    ws_lead, h_core = (m_ws.group(1), m_ws.group(2)) if m_ws else ("", head)
    if re.match(r"^[a-zA-Z]:(?:\\|/(?![/\\]))", h_core):
        drv_prefix, drv_tail = h_core[:3], h_core[3:]
        if "@" in drv_tail:
            parts_d = re.split(r"([/\\]+)", drv_tail)
            for pi in range(0, len(parts_d), 2):
                seg = parts_d[pi]
                if "@" in seg:
                    seg_ui, seg_rest = seg.rsplit("@", 1)
                    _add_sec(seg_ui)
                    if ":" in seg_ui:
                        _add_sec(seg_ui.split(":", 1)[1])
                    parts_d[pi] = f"<redacted>@{seg_rest}"
            drv_tail = "".join(parts_d)
        red_head = f"{ws_lead}{drv_prefix}{drv_tail}"
    else:
        m_sch = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*:[/\\]+)(.*)$", h_core, re.S)
        if m_sch:
            prefix, rem = m_sch.group(1), m_sch.group(2)
        else:
            m_sch0 = re.match(r"^((?:https?|file|ftp|wss?):)(?![/\\])(.*)$", h_core, re.I | re.S)
            if m_sch0:
                prefix, rem = m_sch0.group(1), m_sch0.group(2)
            else:
                m_sl = re.match(r"^([/\\]+)(.*)$", h_core, re.S)
                if m_sl:
                    prefix, rem = m_sl.group(1), m_sl.group(2)
                else:
                    prefix, rem = "", h_core
        m_ap = re.match(r"^([^/\\]*)(.*)$", rem, re.S)
        auth, path_tail = (m_ap.group(1), m_ap.group(2)) if m_ap else (rem, "")
        if "@" in path_tail:
            parts_p = re.split(r"([/\\]+)", path_tail)
            for pi in range(0, len(parts_p), 2):
                seg = parts_p[pi]
                if "@" in seg:
                    seg_ui, seg_rest = seg.rsplit("@", 1)
                    _add_sec(seg_ui)
                    if ":" in seg_ui:
                        _add_sec(seg_ui.split(":", 1)[1])
                    parts_p[pi] = f"<redacted>@{seg_rest}"
            path_tail = "".join(parts_p)
        if "@" in auth:
            userinfo, host_port = auth.rsplit("@", 1)
            _add_sec(userinfo)
            if ":" in userinfo:
                _add_sec(userinfo.split(":", 1)[1])
            red_head = f"{ws_lead}{prefix}<redacted>@{host_port}{path_tail}"
        else:
            red_head = f"{ws_lead}{prefix}{auth}{path_tail}"
    return f"{red_head}{q_sep}{red_query}{hash_sep}{red_frag}", secrets


def _unwrap_url_prefix(u: str) -> tuple[str, str]:
    prefixes: list[str] = []
    cur = u
    for _ in range(4):
        m = re.match(r"^((?:blob|filesystem|view-source):)(.*)$", cur, re.I | re.S)
        if not m:
            break
        prefixes.append(m.group(1))
        cur = m.group(2)
    return "".join(prefixes), cur


def _probe_protected_dest_url(raw_u: str) -> tuple[str | None, str]:
    if not isinstance(raw_u, str):
        return None, ""
    cleaned = cu_helpers._clean_url_for_classify(raw_u)
    if not cleaned:
        return None, ""
    wrap_pfx, inner_clean = _unwrap_url_prefix(cleaned)
    if wrap_pfx:
        return _probe_protected_dest_url(inner_clean) if inner_clean else (None, cleaned)
    try:
        if cleaned.startswith(("//", "\\\\")):
            alt_pr = "https://" + cleaned.lstrip("/\\")
            cat_pr = cu_helpers.classify_browser_tab(alt_pr, "")
            if cat_pr:
                return cat_pr, alt_pr
        cand = _ab_url(cleaned)
        cat = cu_helpers.classify_browser_tab(cand, "")
        if not cat and "://" not in cand and "." in cleaned.split("/", 1)[0]:
            alt = "https://" + cleaned
            cat_alt = cu_helpers.classify_browser_tab(alt, "")
            if cat_alt:
                return cat_alt, alt
        return cat, cand
    except Exception:
        return None, cleaned


def _find_embedded_protected_url(raw_u: str) -> tuple[str | None, int, str, str]:
    if not isinstance(raw_u, str) or len(raw_u) < 8:
        return None, -1, "", ""
    if re.match(r"^\s*(?i:data|javascript|vbscript|mailto|tel|sms|urn|magnet|intent):", raw_u):
        return None, -1, "", ""
    cands: list[tuple[int, bool]] = []
    seen_idx: set[int] = set()
    for m_em in re.finditer(r"(?i:(?:(?:blob|filesystem|view-source):)*(?:https?|wss?|ftp):/+)", raw_u):
        idx = m_em.start()
        if idx > 0 and idx not in seen_idx:
            seen_idx.add(idx)
            cands.append((idx, False))
    for m_ep in re.finditer(r"(?i:(?:(?:blob|filesystem|view-source)%3A)*(?:https?|wss?|ftp)%3A%2F%2F)", raw_u):
        idx = m_ep.start()
        if idx > 0 and idx not in seen_idx:
            seen_idx.add(idx)
            cands.append((idx, True))
    # Also probe slash-delimited host paths after outer authority (e.g. /web/2026/www.paypal.com/myaccount/...)
    m_auth = re.match(r"^\s*(?:(?:blob|filesystem|view-source):)*(?:[a-zA-Z][a-zA-Z0-9+.-]*:/+|//)[^/?#]*", raw_u, re.I)
    scan_from = m_auth.end() if m_auth else 0
    if scan_from > 0:
        j_sl = raw_u.find("/", scan_from)
        while j_sl != -1 and j_sl + 1 < len(raw_u):
            idx = j_sl + 1
            if idx not in seen_idx and re.match(r"^(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}(?::\d+)?(?:/|\?|#|$)", raw_u[idx:]):
                seen_idx.add(idx)
                cands.append((idx, False))
            j_sl = raw_u.find("/", idx)
    cands.sort(key=lambda x: x[0])
    for idx, is_pct in cands:
        sub = raw_u[idx:]
        if is_pct:
            sub_q = sub.split("&", 1)[0]
            try:
                probe_s = urllib.parse.unquote(sub_q)
            except Exception:
                probe_s = sub_q
            wrap_s = ""
        else:
            probe_s = sub
            wrap_s, _ = _unwrap_url_prefix(sub)
        cat_e, cand_e = _probe_protected_dest_url(probe_s)
        if cat_e in ("CALLING", "BANKING"):
            return cat_e, idx, cand_e, wrap_s
    return None, -1, "", ""


def _redact_embedded_or_log(target_u: str) -> str:
    base_red = _redact_url_for_log(target_u)
    cat_emb, emb_idx, cand_emb, emb_wrap = _find_embedded_protected_url(base_red)
    if cat_emb in ("CALLING", "BANKING") and emb_idx >= 0:
        orig_lbl = _safe_url_origin_label(cand_emb)
        red_tail = f"{emb_wrap}{orig_lbl + '/<redacted>' if orig_lbl else '<redacted>'}"
        return f"{base_red[:emb_idx]}{red_tail}"
    return base_red


def _redact_single_url_for_diag(u_raw: str) -> str:
    m_ws = re.match(r"^(\s*)(.*)$", u_raw, re.S)
    ws0, u0 = (m_ws.group(1), m_ws.group(2)) if m_ws else ("", u_raw)
    wrap_pfx, inner_u = _unwrap_url_prefix(u0)
    if wrap_pfx:
        if not inner_u:
            return f"{ws0}{wrap_pfx}<redacted>"
        cat_in, cand_in = _probe_protected_dest_url(inner_u)
        if cat_in in ("CALLING", "BANKING"):
            orig_lbl = _safe_url_origin_label(cand_in)
            return f"{ws0}{wrap_pfx}{orig_lbl + '/<redacted>' if orig_lbl else '<redacted>'}"
        return f"{ws0}{wrap_pfx}{_redact_embedded_or_log(inner_u)}"
    cat, cand = _probe_protected_dest_url(u_raw)
    if cat in ("CALLING", "BANKING"):
        return f"{_safe_url_origin_label(cand) or '<redacted>'}/<redacted>"
    return _redact_embedded_or_log(u_raw)


def _redact_dest_url_for_diag(u_raw: str) -> str:
    if not isinstance(u_raw, str) or not u_raw:
        return u_raw
    chunks0 = _split_compound_urls(u_raw)
    if len(chunks0) > 1:
        return "".join(sep_c + _redact_dest_url_for_diag(tok_c) for sep_c, tok_c in chunks0)
    if re.match(r"^\s*(?i:data|mailto|javascript|vbscript|tel|sms|urn|magnet|intent):", u_raw):
        return _redact_single_url_for_diag(u_raw)
    res = _redact_inline_urls(u_raw)
    chunks = _split_compound_urls(res)
    if len(chunks) > 1:
        return "".join(sep_c + _redact_single_url_for_diag(tok_c) for sep_c, tok_c in chunks)
    return _redact_single_url_for_diag(res)


def _redact_url_arg_for_diag(u_raw: str) -> str:
    return _redact_dest_url_for_diag(u_raw)


def _redact_url_for_log(u: str) -> str:
    return _parse_url_secrets(u)[0]


def _sanitize_log_arg(k: str, v, depth: int = 0):
    if k in _SENSITIVE_LOG_KEYS:
        return None if v is None else f"<{len(str(v))} chars>"
    if depth > 6:
        return "<nested>"
    if k == "url":
        if v is None:
            return None
        if isinstance(v, str):
            rv = _redact_url_arg_for_diag(v)
            return rv if len(rv) < 200 else rv[:200] + "..."
        return f"<invalid url: {type(v).__name__}>"
    if k in ("steps", "actions"):
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
            except Exception:
                return f"<unparsed {k}: {len(v)} chars>"
            if not isinstance(parsed, list):
                return f"<unparsed {k}: {len(v)} chars>"
            v = parsed
        if isinstance(v, (list, tuple)):
            out_s = []
            for it in v:
                if isinstance(it, (dict, list, tuple)):
                    out_s.append(_sanitize_log_arg("", it, depth + 1))
                elif isinstance(it, (int, float, bool)) or it is None:
                    out_s.append(it)
                else:
                    out_s.append(f"<{type(it).__name__}>")
            return out_s
        if isinstance(v, dict):
            return {str(sk): _sanitize_log_arg(str(sk), sv, depth + 1) for sk, sv in v.items()}
        return None if v is None else f"<{type(v).__name__}>"
    if isinstance(v, dict):
        is_ocr_d = str(v.get("action") or "").strip().lower() in ("click_ocr", "wait_ocr")
        return {
            str(sk): _sanitize_log_arg("query" if (is_ocr_d and str(sk) == "name") else str(sk), sv, depth + 1)
            for sk, sv in v.items()
        }
    if isinstance(v, (list, tuple)):
        def _san_list_item(it):
            if isinstance(it, (dict, list, tuple)):
                return _sanitize_log_arg("", it, depth + 1)
            if isinstance(it, str):
                rs = _redact_inline_urls(it)
                return rs if len(rs) < 120 else rs[:120] + "..."
            return it if len(str(it)) < 120 else str(it)[:120] + "..."
        return [_san_list_item(it) for it in v]
    if isinstance(v, str):
        rv_s = _redact_inline_urls(v)
        return rv_s if len(rv_s) < 200 else rv_s[:200] + "..."
    return v if len(str(v)) < 200 else str(v)[:200] + "..."


def _collect_sensitive_strings(k: str, v, out: set[str], depth: int = 0, overflow: list[bool] | None = None) -> None:
    if v is None:
        return
    if depth > 6:
        if overflow is not None:
            overflow[0] = True
        return
    if k == "url":
        if isinstance(v, str) and v:
            out.add(v)
            _, u_secs = _parse_url_secrets(v)
            out.update(u_secs)
            try:
                cat_u, cand_u = _probe_protected_dest_url(v)
                if cat_u not in ("CALLING", "BANKING"):
                    _cat_emb, _, _cand_emb, _ = _find_embedded_protected_url(v)
                    if _cat_emb in ("CALLING", "BANKING") and _cand_emb:
                        cat_u, cand_u = _cat_emb, _cand_emb
                if cat_u in ("CALLING", "BANKING") and cand_u:
                    _dot_toks = {".", "..", "%2e", "%2e%2e", ".%2e", "%2e."}
                    _norm_u = cu_helpers._normalize_special_url_slashes(cand_u)
                    _raw_segs_s = list(urllib.parse.urlsplit(_norm_u).path.split("/"))
                    _, _, _canon_p = cu_helpers.canonicalize_url_for_classify(cand_u)
                    _raw_segs_s.extend(_canon_p.split("/"))
                    for _pseg in _raw_segs_s:
                        if not _pseg or _pseg.lower() in _dot_toks:
                            continue
                        try:
                            _uq_seg = urllib.parse.unquote(_pseg)
                        except Exception:
                            _uq_seg = _pseg
                        if _uq_seg.lower() in _dot_toks:
                            continue
                        if len(_pseg) >= 2:
                            out.add(_pseg)
                        if len(_uq_seg) >= 2:
                            out.add(_uq_seg)
                        for _sub in _uq_seg.split("/"):
                            if _sub.lower() not in _dot_toks and len(_sub) >= 2:
                                out.add(_sub)
            except Exception:
                pass
            if any(c in v for c in ",;|") and depth <= 4:
                _u_chunks = _split_compound_urls(v)
                if len(_u_chunks) > 1:
                    for _, _up in _u_chunks:
                        if _up and _up != v:
                            _uc_p, _ = _probe_protected_dest_url(_up)
                            _, _us_p = _parse_url_secrets(_up)
                            if _uc_p in ("CALLING", "BANKING") or _us_p:
                                _collect_sensitive_strings("url", _up, out, depth + 1, overflow)
        elif isinstance(v, (list, tuple, set)):
            for it in v:
                _collect_sensitive_strings("url", it, out, depth + 1, overflow)
        elif isinstance(v, dict):
            for sk, sv in v.items():
                _collect_sensitive_strings("url", sk, out, depth + 1, overflow)
                _collect_sensitive_strings("url", sv, out, depth + 1, overflow)
        return
    if k in _SENSITIVE_LOG_KEYS:
        if isinstance(v, str) and v:
            out.add(v)
            if k == "expect_url" or any(c in v for c in ("://", "@", "?", "=", "#")):
                out.update(_parse_url_secrets(v)[1])
            for _u_iu in _iter_inline_url_strings(v):
                _collect_sensitive_strings("url", _u_iu, out, depth + 1, overflow)
        elif isinstance(v, (list, tuple, set)):
            for it in v:
                _collect_sensitive_strings(k, it, out, depth + 1, overflow)
        elif isinstance(v, dict):
            for sk, sv in v.items():
                if isinstance(sk, str) and sk:
                    if k != "params" or depth >= 1 or any(c in sk for c in ("://", "@", "?", "=", "#")):
                        out.add(sk)
                        out.update(_parse_url_secrets(sk)[1])
                elif sk is not None:
                    _collect_sensitive_strings(k, sk, out, depth + 1, overflow)
                _collect_sensitive_strings(k, sv, out, depth + 1, overflow)
        return
    if k in ("steps", "actions") and isinstance(v, str):
        try:
            parsed = json.loads(v)
        except Exception:
            pat = (
                r'"(?:text|value|fill_text|evaluate|params|script|code|query|ocr_query|expect_url|selector|click_selector|fill_selector|wait_selector|expect_selector|name)"\s*:\s*"((?:\\.|[^"\\])*)'
                if ("click_ocr" in v.lower() or "wait_ocr" in v.lower())
                else r'"(?:text|value|fill_text|evaluate|params|script|code|query|ocr_query|expect_url|selector|click_selector|fill_selector|wait_selector|expect_selector)"\s*:\s*"((?:\\.|[^"\\])*)'
            )
            for m in re.finditer(pat, v):
                raw_m = m.group(1)
                if raw_m:
                    out.add(raw_m)
                    for _u_iu in _iter_inline_url_strings(raw_m):
                        _collect_sensitive_strings("url", _u_iu, out, depth + 1, overflow)
                    try:
                        unesc = json.loads('"' + raw_m + '"')
                        if isinstance(unesc, str) and unesc:
                            out.add(unesc)
                            for _u_iu2 in _iter_inline_url_strings(unesc):
                                _collect_sensitive_strings("url", _u_iu2, out, depth + 1, overflow)
                    except Exception:
                        pass
            for m_u in re.finditer(r'"(?:url|expect_url)"\s*:\s*"((?:\\.|[^"\\])*)', v):
                raw_u = m_u.group(1)
                if raw_u:
                    _, u_secs = _parse_url_secrets(raw_u)
                    out.update(u_secs)
                    try:
                        unesc_u = json.loads('"' + raw_u + '"')
                        if isinstance(unesc_u, str) and unesc_u:
                            _, u_secs2 = _parse_url_secrets(unesc_u)
                            out.update(u_secs2)
                    except Exception:
                        pass
            return
        if isinstance(parsed, (list, dict)):
            _collect_sensitive_strings("", parsed, out, depth + 1, overflow)
        return
    if isinstance(v, dict):
        is_ocr_d = str(v.get("action") or "").strip().lower() in ("click_ocr", "wait_ocr")
        for sk, sv in v.items():
            _collect_sensitive_strings("query" if (is_ocr_d and str(sk) == "name") else str(sk), sv, out, depth + 1, overflow)
    elif isinstance(v, (list, tuple)):
        for it in v:
            _collect_sensitive_strings("", it, out, depth + 1, overflow)
    elif isinstance(v, str) and v:
        for _u_iu in _iter_inline_url_strings(v):
            _collect_sensitive_strings("url", _u_iu, out, depth + 1, overflow)


_HIER_INLINE_SCHEMES = r"(?i:https?|wss?|ftp|file|chrome|edge)"
_WRAPPER_INLINE_SCHEMES = r"(?i:blob|filesystem|view-source)"
_ABOUT_INLINE_SCHEME = r"(?i:about)"
_PAYLOAD_OPAQUE_SCHEMES = r"(?i:javascript|vbscript|data|mailto|tel|sms)"
_OPAQUE_INLINE_SCHEMES = r"(?:" + _PAYLOAD_OPAQUE_SCHEMES + r"|" + _WRAPPER_INLINE_SCHEMES + r"|" + _ABOUT_INLINE_SCHEME + r")"
_KNOWN_INLINE_SCHEMES = r"(?:" + _HIER_INLINE_SCHEMES + r"|" + _OPAQUE_INLINE_SCHEMES + r")"
_OPAQUE_START_LA = r"(?=[\\/]+|[a-zA-Z0-9\[@'\"`({!~_+$%#?,;.*=-]|\\+['\"`])"
_SCHEMELESS_INLINE_START = (
    r"(?:[a-zA-Z0-9._~-]+:[^\s'\"<>@]+@)?"
    r"(?:localhost|(?:[a-zA-Z0-9-]+[.\u3002\uff0e\uff61])+[a-zA-Z]{2,})"
    r"[.\u3002\uff0e\uff61]*(?::\d+)?[/?#]"
)
_NEXT_SCHEMED_URL_RE = (
    r"(?:[a-zA-Z][a-zA-Z0-9+.-]*://|"
    + _HIER_INLINE_SCHEMES + r":(?:[\\/]+|(?=[a-zA-Z0-9\[@]))|"
    + _WRAPPER_INLINE_SCHEMES + r":(?=[\\/]+|[a-zA-Z0-9\[@])|"
    + _ABOUT_INLINE_SCHEME + r":(?=[a-zA-Z0-9_#?-])|"
    + _PAYLOAD_OPAQUE_SCHEMES + r":" + _OPAQUE_START_LA + r"|"
    r"[a-zA-Z][a-zA-Z0-9+.-]*:(?=(?:[a-zA-Z][a-zA-Z0-9+.-]*://|" + _KNOWN_INLINE_SCHEMES + r":)))"
)
_NEXT_SCHEMED_OR_PR_RE = r"(?:" + _NEXT_SCHEMED_URL_RE + r"|//(?=[a-zA-Z0-9\[]))"
_JS_QUOTED_LIT = (
    r'(?:\\"(?:\\\\|\\(?!")|[^\\"\r\n])*\\"'
    r"|\\'(?:\\\\|\\(?!')|[^\\'\r\n])*\\'"
    r'|"(?:\\.|[^"\\\r\n])*"'
    r"|'(?:\\.|[^'\\\r\n])*'"
    r"|`(?:\\.|[^`\\\r\n])*`)"
)
_JS_GROUP_ATOM = (
    r"(?:\[(?:\\.|" + _JS_QUOTED_LIT + r"|[^\[\]\\\r\n])*\]"
    r"|\((?:\\.|" + _JS_QUOTED_LIT + r"|[^()\\\r\n])*\))"
)
_JS_WS_BRIDGE = (
    r"(?:\s*[=+?:!~*/%&^]\s*(?=(?:\\)*[\"'`(\[{a-zA-Z0-9_$!~+-])"
    r"|\s+(?=[=+?:!~*/%&^])"
    r"|(?:return|throw|void|typeof|delete|new)\s+(?=(?:\\)*[\"'`(\[{a-zA-Z0-9_$!~+-]))"
)
_JS_UNQUOTED_ATOM = (
    r"(?:" + _JS_QUOTED_LIT
    + r"|" + _JS_GROUP_ATOM
    + r"|" + _JS_WS_BRIDGE
    + r"|[,;|](?!" + _NEXT_SCHEMED_OR_PR_RE + r")"
    + r"|\\(?![\"'])[^\s\r\n]"
    + r"|[^\s'\"`<>\\\[\],;|]"
    + r")"
)
_DATA_MAIL_ATOM = (
    r"(?:" + _JS_QUOTED_LIT
    + r"|\[(?:\\.|[^\[\]\\\r\n])*\]"
    + r"|[,;|](?!" + _NEXT_SCHEMED_OR_PR_RE + r")"
    + r"|\\(?![\"'])[^\s\r\n]"
    + r"|[^\s'\"`<>\\\[\],;|]"
    + r")"
)
_OPAQUE_INLINE_BRANCH = (
    r'(?<=")(?<!\\")' + _PAYLOAD_OPAQUE_SCHEMES + r":" + _OPAQUE_START_LA + r'(?:\\.|[^\\"\r\n])+'
    + r'|(?<=\\")' + _PAYLOAD_OPAQUE_SCHEMES + r":" + _OPAQUE_START_LA + r'(?:\\\\|\\(?!")|[^\\"\r\n])+'
    + r"|(?<=')(?<!\\')" + _PAYLOAD_OPAQUE_SCHEMES + r":" + _OPAQUE_START_LA + r"(?:\\.|[^\\'\r\n])+"
    + r"|(?<=\\')" + _PAYLOAD_OPAQUE_SCHEMES + r":" + _OPAQUE_START_LA + r"(?:\\\\|\\(?!')|[^\\'\r\n])+"
    + r'|(?<![a-zA-Z0-9+.\-\'"])(?i:javascript|vbscript):' + _OPAQUE_START_LA + _JS_UNQUOTED_ATOM + r"+"
    + r'|(?<![a-zA-Z0-9+.\-\'"])(?i:data|mailto|tel|sms):' + _OPAQUE_START_LA + r"(?:[,;?]|" + _DATA_MAIL_ATOM + r")" + _DATA_MAIL_ATOM + r"*"
)
_INLINE_URL_ATOM = (
    r"(?:[^\s'\"<>\[\],;|]"
    r"|\[(?!" + _NEXT_SCHEMED_OR_PR_RE + r")"
    r"|\](?!\(" + _NEXT_SCHEMED_OR_PR_RE + r")"
    r"|'(?!'*(?:$|[\s\"<>\[\]\)\}]|[.,;:|](?:$|[\s\"'<>\[\]\)\}])|[,;|]?" + _NEXT_SCHEMED_OR_PR_RE + r"))"
    r"|[,;|](?!" + _NEXT_SCHEMED_OR_PR_RE + r"))"
)
_INLINE_URL_RE = re.compile(
    r"(?:"
    r"[a-zA-Z][a-zA-Z0-9+.-]*://" + _INLINE_URL_ATOM + r"+"
    r"|" + _OPAQUE_INLINE_BRANCH
    + r"|(?<![a-zA-Z0-9+.-])" + _HIER_INLINE_SCHEMES + r":(?:[\\/]+|(?=[a-zA-Z0-9\[@]))" + _INLINE_URL_ATOM + r"+"
    + r"|(?<![a-zA-Z0-9+.-])" + _WRAPPER_INLINE_SCHEMES + r":(?=[\\/]+|[a-zA-Z0-9\[@])" + _INLINE_URL_ATOM + r"+"
    + r"|(?<![a-zA-Z0-9+.-])" + _ABOUT_INLINE_SCHEME + r":(?=[a-zA-Z0-9_#?-])" + _INLINE_URL_ATOM + r"+"
    + r"|(?:(?<![a-zA-Z0-9+.-:/\\])//)?" + _SCHEMELESS_INLINE_START + _INLINE_URL_ATOM + r"*"
    r")"
)
_BARE_HOST_RE = re.compile(
    r"^(?:[a-zA-Z0-9._~-]+:[^\s'\"<>@/?#]+@)?"
    r"(?:localhost|(?:[a-zA-Z0-9-]+[.\u3002\uff0e\uff61])+[a-zA-Z]{2,})"
    r"[.\u3002\uff0e\uff61]*(?::\d+)?$"
)
_OPT_INLINE_WS = r"(?:[ \t]|(?:\\\\)*\\[tfv])*"
_OPT_SCRIPT_WS = r"(?:\s|(?:\\\\)*\\(?:[nrtfv]|x20|xa0|u0020|u00a0|u2028|u2029))*"
_PAYLOAD_OPAQUE_HEAD_RE = re.compile(
    r"(?:"
    r"(?i:javascript|vbscript):(?=" + _OPT_SCRIPT_WS + r"(?:[\\/]+|[a-zA-Z0-9\[@'\"`({!~_+$%#?,;.*=-]|\\+['\"`]))"
    r"|(?i:data):(?=[\\/]+|[a-zA-Z0-9\[@'\"`({!~_+$%#?,;.*=-]|\\+['\"`]|" + _OPT_INLINE_WS + r"(?:[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+|;base64\b|,))"
    r"|(?i:mailto):(?=[\\/]+|[a-zA-Z0-9\[@'\"`({!~_+$%#?,;.*=-]|\\+['\"`]|" + _OPT_INLINE_WS + r"(?:[^\s'\"<>@/?#]+@|\?[a-zA-Z0-9_]))"
    r"|(?i:tel|sms):" + _OPAQUE_START_LA +
    r")"
)
_VOID_HTML_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img",
    "input", "link", "meta", "param", "source", "track", "wbr",
}
_NEXT_SCHEMED_OR_PR_COMPILED = re.compile(_NEXT_SCHEMED_OR_PR_RE)
_ESCAPED_WS_CTRL_END_RE = re.compile(r"(?<!\\)(?:\\\\)*\\(?:[nrtfv0]|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4})$")
_ESCAPED_WS_RUN_RE = re.compile(r"^(?:\\\\)*\\(?:[nrtfv]|x20|xa0|u0020|u00a0|u2028|u2029)", re.I)
_JS_KW_RHS = {
    "return", "throw", "void", "typeof", "delete", "new",
    "in", "instanceof", "yield", "await",
    "const", "let", "var", "function", "async",
}


def _count_prev_backslashes(s: str, idx: int) -> int:
    k = idx - 1
    while k >= 0 and s[k] == "\\":
        k -= 1
    return idx - 1 - k


def _find_matching_escaped_quote(s: str, q_idx: int, b_open: int, start_from: int | None = None) -> int:
    q_ch = s[q_idx]
    j = (q_idx + 1) if start_from is None else start_from
    n = len(s)
    while j < n:
        pos_q = s.find(q_ch, j)
        if pos_q == -1:
            return -1
        if _count_prev_backslashes(s, pos_q) == b_open:
            return pos_q
        j = pos_q + 1
    return -1


def _is_inside_outer_quote(s: str, limit: int, q_ch: str, b_level: int) -> bool:
    in_q = False
    j = 0
    while j < limit:
        pos_q = s.find(q_ch, j, limit)
        if pos_q == -1:
            break
        if _count_prev_backslashes(s, pos_q) == b_level:
            if (not in_q) and b_level == 0 and q_ch == "'" and pos_q > 0 and s[pos_q - 1].isalnum():
                is_py_pfx = (s[pos_q - 1] in "rRbBuUfF") and (pos_q == 1 or not s[pos_q - 2].isalnum())
                if not is_py_pfx:
                    j = pos_q + 1
                    continue
            in_q = not in_q
        j = pos_q + 1
    return in_q


def _scan_html_tag_end(s: str, lt_idx: int) -> int:
    n = len(s)
    j = lt_idx + 1
    while j < n:
        ch = s[j]
        if ch in "\r\n":
            return -1
        b_lit = 0
        while j + b_lit < n and s[j + b_lit] == "\\":
            b_lit += 1
        if j + b_lit < n and s[j + b_lit] in ('"', "'"):
            cj = _find_matching_escaped_quote(s, j + b_lit, b_lit)
            if cj != -1:
                j = cj + 1
                continue
        if ch == ">":
            return j
        j += 1
    return -1


def _find_quoted_opaque_close(s: str, q_open_idx: int, b_open: int, colon_end: int, sch_low: str) -> int:
    q_ch = s[q_open_idx]
    n = len(s)
    is_script = sch_low in ("javascript", "vbscript")
    data_seen_comma = False
    in_html_tag = False
    tag_open_i = -1
    html_elem_depth = 0
    p_depth = 0
    b_depth = 0
    c_depth = 0
    expect_rhs = True
    i = colon_end
    while i < n:
        b_lit = 0
        while i + b_lit < n and s[i + b_lit] == "\\":
            b_lit += 1
        if i + b_lit < n and s[i + b_lit] in ('"', "'", "`"):
            q_c = s[i + b_lit]
            q_pos = i + b_lit
            if q_c != q_ch or b_lit > b_open:
                cj = _find_matching_escaped_quote(s, q_pos, b_lit)
                if cj != -1:
                    i = cj + 1
                    expect_rhs = False
                    continue
                i = q_pos + 1
                continue
            if b_lit == b_open:
                is_expr_q = is_script or (sch_low == "data" and data_seen_comma and not in_html_tag)
                if (
                    in_html_tag
                    or (sch_low == "data" and html_elem_depth > 0)
                    or (is_expr_q and (expect_rhs or p_depth > 0 or b_depth > 0 or c_depth > 0))
                ):
                    cj = _find_matching_escaped_quote(s, q_pos, b_open)
                    if cj != -1 and _find_matching_escaped_quote(s, cj, b_open) != -1:
                        i = cj + 1
                        expect_rhs = False
                        continue
                return q_pos
        if b_lit > 0:
            m_ew = _ESCAPED_WS_RUN_RE.match(s[i:])
            if m_ew:
                i += len(m_ew.group(0))
                continue
            i += b_lit + (1 if i + b_lit < n else 0)
            expect_rhs = False
            continue
        ch = s[i]
        if sch_low == "data":
            if ch == "," and not data_seen_comma:
                data_seen_comma = True
                expect_rhs = True
                i += 1
                continue
            if data_seen_comma:
                if (not in_html_tag) and ch == "<" and i + 1 < n and (s[i + 1].isalpha() or s[i + 1] in "/!?"):
                    in_html_tag = True
                    tag_open_i = i
                    i += 1
                    continue
                if in_html_tag and ch == ">":
                    in_html_tag = False
                    inner_tag = s[tag_open_i + 1:i].strip()
                    if inner_tag and inner_tag[0] not in "!?":
                        is_close_t = inner_tag.startswith("/")
                        self_close_t = inner_tag.endswith("/")
                        m_tn = re.match(r"^/?([a-zA-Z][a-zA-Z0-9:-]*)", inner_tag)
                        tname = m_tn.group(1).lower() if m_tn else ""
                        if is_close_t:
                            html_elem_depth = max(0, html_elem_depth - 1)
                        elif (not self_close_t) and tname and (tname not in _VOID_HTML_TAGS):
                            html_elem_depth += 1
                    i += 1
                    continue
        if (is_script or (sch_low == "data" and data_seen_comma)) and not in_html_tag:
            if ch.isspace():
                i += 1
                continue
            if ch == "(":
                p_depth += 1
                expect_rhs = True
                i += 1
                continue
            if ch == ")":
                if p_depth > 0:
                    p_depth -= 1
                expect_rhs = False
                i += 1
                continue
            if ch == "[":
                b_depth += 1
                expect_rhs = True
                i += 1
                continue
            if ch == "]":
                if b_depth > 0:
                    b_depth -= 1
                expect_rhs = False
                i += 1
                continue
            if ch == "{":
                c_depth += 1
                expect_rhs = True
                i += 1
                continue
            if ch == "}":
                if c_depth > 0:
                    c_depth -= 1
                expect_rhs = False
                i += 1
                continue
            if ch == ";":
                expect_rhs = False
                i += 1
                continue
            if ch in "=+?:!~*/%&|^-<>,":
                expect_rhs = not (ch in "+-" and i > colon_end and s[i - 1] == ch)
                i += 1
                continue
            if ch.isalpha() or ch in "_$":
                id_s = i
                while i < n and (s[i].isalnum() or s[i] in "_$"):
                    i += 1
                prev_c = s[id_s - 1] if id_s > colon_end else ""
                expect_rhs = (prev_c != "." and s[id_s:i] in _JS_KW_RHS)
                continue
            expect_rhs = False
        i += 1
    return -1


def _scan_payload_opaque_spans(text: str) -> list[tuple[int, int]]:
    if not text or ":" not in text:
        return []
    spans: list[tuple[int, int]] = []
    pos = 0
    n = len(text)

    def _skip_ws_all(idx: int) -> tuple[int, bool]:
        saw_nl = False
        while idx < n:
            if text[idx].isspace():
                if text[idx] in "\r\n\u2028\u2029":
                    saw_nl = True
                idx += 1
                continue
            if text[idx] == "\\":
                m_ew = _ESCAPED_WS_RUN_RE.match(text[idx:])
                if m_ew:
                    tok_w = m_ew.group(0).lower()
                    if tok_w.endswith(("\\n", "\\r", "\\u2028", "\\u2029")):
                        saw_nl = True
                    idx += len(m_ew.group(0))
                    continue
            break
        return idx, saw_nl

    while pos < n:
        m = _PAYLOAD_OPAQUE_HEAD_RE.search(text, pos)
        if not m:
            break
        start, colon_end = m.start(), m.end()
        sch_low = text[start:colon_end - 1].lower()
        if start > 0 and text[start - 1] in ('"', "'", "`"):
            q_ch = text[start - 1]
            b_open = _count_prev_backslashes(text, start - 1)
            if _is_inside_outer_quote(text, start, q_ch, b_open):
                close_j = _find_quoted_opaque_close(text, start - 1, b_open, colon_end, sch_low)
                if close_j != -1:
                    span_end = close_j - b_open
                    if span_end > colon_end:
                        spans.append((start, span_end))
                    pos = close_j + 1
                    continue
                last_even_q = -1
                j_fb = colon_end
                while j_fb < n:
                    pq = text.find(q_ch, j_fb)
                    if pq == -1:
                        break
                    bj = _count_prev_backslashes(text, pq)
                    if bj > b_open and (bj - b_open) % 2 == 0:
                        last_even_q = pq
                    j_fb = pq + 1
                if last_even_q != -1:
                    span_end = last_even_q - b_open
                    if span_end > colon_end:
                        spans.append((start, span_end))
                    pos = last_even_q + 1
                    continue
                spans.append((start, n))
                pos = n
                continue
        if start > 0 and re.match(r"[a-zA-Z0-9+.-]", text[start - 1]):
            if not _ESCAPED_WS_CTRL_END_RE.search(text[:start]):
                pos = colon_end
                continue
        tok_l = start
        while tok_l > 0 and not text[tok_l - 1].isspace() and text[tok_l - 1] not in "',;|\"`()[]{}<>":
            tok_l -= 1
        if re.match(r"^(?:(?:blob|filesystem|view-source):)*(?:[a-zA-Z][a-zA-Z0-9+.-]*://|//)", text[tok_l:start]):
            pos = colon_end
            continue
        is_script = sch_low in ("javascript", "vbscript")
        is_data_js = (
            sch_low == "data"
            and bool(re.match(r"^\s*(?:(?:text|application)/(?:x-)?(?:javascript|ecmascript)|(?:application|text)/(?:[a-z0-9.+-]+\+)?json)\b", text[colon_end:], re.I))
        )
        wrapped_in_lt = (start > 0 and text[start - 1] == "<")
        data_seen_comma = False
        html_elem_depth = 0
        p_depth = 0
        b_depth = 0
        c_depth = 0
        expect_rhs = True
        i = colon_end
        if sch_low in ("data", "mailto"):
            while i < n and text[i] in " \t":
                i += 1
        def _is_inner_lt_js_gt(gt_i: int) -> bool:
            if ">" not in text[gt_i + 1:]:
                return False
            r_i, _ = _skip_ws_all(gt_i + 1)
            if r_i >= n:
                return False
            rc = text[r_i]
            if rc in "'\"`([+!~-" or (rc == "\\" and r_i + 1 < n and text[r_i + 1] in "'\"`"):
                return True
            if rc.isdigit():
                id_e = r_i
                while id_e < n and (text[id_e].isalnum() or text[id_e] in "._"):
                    id_e += 1
                op_i, _ = _skip_ws_all(id_e)
                return bool(op_i < n and (text[op_i] in ">?:;,+-*/%&|^=!.<[(" or re.match(r"^instanceof\b", text[op_i:])))
            if rc.isalpha() or rc in "_$":
                id_e = r_i
                while id_e < n and (text[id_e].isalnum() or text[id_e] in "_$."):
                    id_e += 1
                if text[r_i:id_e] in ("typeof", "void", "await", "new", "delete"):
                    return True
                op_i, _ = _skip_ws_all(id_e)
                return bool(op_i < n and (text[op_i] in ">?:;,+-*/%&|^=!.<[(" or re.match(r"^instanceof\b", text[op_i:])))
            return False

        while i < n:
            ch = text[i]
            is_unq_expr = is_script or (is_data_js and data_seen_comma)
            if ch in ",;|" and p_depth == 0 and b_depth == 0 and c_depth == 0 and html_elem_depth == 0:
                is_data_hdr = (sch_low == "data" and (not data_seen_comma) and ch in (",", ";"))
                if (not is_data_hdr) and _NEXT_SCHEMED_OR_PR_COMPILED.match(text, i + 1):
                    break
                if sch_low == "data" and ch == ",":
                    data_seen_comma = True
                    expect_rhs = bool(is_data_js)
                    i += 1
                    continue
                if ch == ";":
                    k_semi, _ = _skip_ws_all(i + 1)
                    expect_rhs = bool(
                        is_unq_expr
                        and k_semi < n
                        and (
                            re.match(
                                r"^(?:(?:const|let|var|function|async|await|return|throw|void|typeof|delete|new|if|for|while|do|switch|try)\b|[(!~+\-\[{\"'`0-9]|\\[\"'`])",
                                text[k_semi:],
                            )
                            or re.match(
                                r"^[a-zA-Z_$][a-zA-Z0-9_$.]*(?:\s|\\[trnbfv]|\\u00[0-9a-fA-F]{2})*(?:[=+\-*/%&|^!<>?:.\(\[\{;]|instanceof\b)",
                                text[k_semi:],
                            )
                        )
                    )
                else:
                    expect_rhs = True if is_unq_expr else False
                i += 1
                continue
            if sch_low == "data" and ch == ",":
                data_seen_comma = True
            if sch_low == "data" and data_seen_comma and (not wrapped_in_lt) and ch == "<" and i + 1 < n and (text[i + 1].isalpha() or text[i + 1] in "/!?"):
                gt_j = _scan_html_tag_end(text, i)
                if gt_j != -1:
                    inner_tag = text[i + 1:gt_j].strip()
                    if inner_tag and inner_tag[0] not in "!?":
                        is_close_t = inner_tag.startswith("/")
                        self_close_t = inner_tag.endswith("/")
                        m_tn = re.match(r"^/?([a-zA-Z][a-zA-Z0-9:-]*)", inner_tag)
                        tname = m_tn.group(1).lower() if m_tn else ""
                        if is_close_t:
                            html_elem_depth = max(0, html_elem_depth - 1)
                        elif (not self_close_t) and tname and (tname not in _VOID_HTML_TAGS):
                            html_elem_depth += 1
                    i = gt_j + 1
                    expect_rhs = False
                    continue
            b_lit = 0
            while i + b_lit < n and text[i + b_lit] == "\\":
                b_lit += 1
            if i + b_lit < n and text[i + b_lit] in ('"', "'", "`"):
                q_c = text[i + b_lit]
                outer_q = _is_inside_outer_quote(text, start, q_c, b_lit)
                close_j = _find_matching_escaped_quote(text, i + b_lit, b_lit)
                in_data_struct = (sch_low == "data" and data_seen_comma and (p_depth > 0 or b_depth > 0 or c_depth > 0))
                if (not outer_q) or (is_unq_expr and expect_rhs and close_j != -1) or ((html_elem_depth > 0 or in_data_struct) and close_j != -1):
                    if close_j != -1:
                        i = close_j + 1
                        expect_rhs = False
                        continue
                    if (not outer_q) and is_unq_expr and expect_rhs:
                        i += b_lit + 1
                        continue
                break
            k_next, saw_nl = _skip_ws_all(i)
            if k_next > i:
                if html_elem_depth > 0 or (sch_low == "data" and data_seen_comma and (p_depth > 0 or b_depth > 0 or c_depth > 0)):
                    i = k_next
                    continue
                if is_unq_expr and (
                    p_depth > 0 or b_depth > 0 or c_depth > 0 or expect_rhs
                    or (k_next < n and (
                        text[k_next] in ("=?:*/%&|^." if saw_nl else "=+?:!~*/%&|^.")
                        or (text[k_next] == "+" and text[k_next:k_next + 2] != "++")
                        or (text[k_next] == "-" and text[k_next:k_next + 2] != "--")
                        or (text[k_next] == "<" and not _NEXT_SCHEMED_OR_PR_COMPILED.match(text, k_next + 1))
                        or (text[k_next] == ">" and ((not wrapped_in_lt) or text[k_next:k_next + 2] in (">=", ">>") or _is_inner_lt_js_gt(k_next)))
                        or bool(re.match(r"^instanceof\b", text[k_next:]))
                    ))
                ):
                    i = k_next
                    continue
                break
            if ch == "\\":
                i += 2 if (i + 1 < n) else 1
                expect_rhs = False
                continue
            if ch in "<>" and p_depth == 0 and b_depth == 0 and c_depth == 0 and html_elem_depth == 0:
                if is_unq_expr:
                    if ch == ">" and i > colon_end and text[i - 1] == "=":
                        i += 1
                        expect_rhs = True
                        continue
                    if text[i:i + 3] == ">>>":
                        i += 3
                        expect_rhs = True
                        continue
                    if text[i:i + 2] in ("<=", ">=", "<<", ">>"):
                        i += 2
                        expect_rhs = True
                        continue
                    if ch == "<" and not _NEXT_SCHEMED_OR_PR_COMPILED.match(text, i + 1):
                        i += 1
                        expect_rhs = True
                        continue
                    if ch == ">" and ((not wrapped_in_lt) or _is_inner_lt_js_gt(i)):
                        i += 1
                        expect_rhs = True
                        continue
                break
            if ch == "(":
                p_depth += 1
                expect_rhs = True
                i += 1
                continue
            if ch == ")":
                if p_depth > 0:
                    p_depth -= 1
                    expect_rhs = False
                    i += 1
                    continue
                if html_elem_depth > 0:
                    i += 1
                    continue
                break
            if ch == "[":
                b_depth += 1
                expect_rhs = True
                i += 1
                continue
            if ch == "]":
                if b_depth > 0:
                    b_depth -= 1
                    expect_rhs = False
                    i += 1
                    continue
                if html_elem_depth > 0 or ((not is_script) and i + 1 < n and not text[i + 1].isspace() and text[i + 1] not in "'\"`<>.,;:)]}"):
                    i += 1
                    continue
                break
            if ch == "{":
                c_depth += 1
                expect_rhs = True
                i += 1
                continue
            if ch == "}":
                if c_depth > 0:
                    c_depth -= 1
                    expect_rhs = False
                    i += 1
                    continue
                if html_elem_depth > 0:
                    i += 1
                    continue
                break
            if is_unq_expr and ch in "=+?:!~*/%&|^-":
                if ch in "+-" and i > colon_end and text[i - 1] == ch:
                    expect_rhs = False
                else:
                    expect_rhs = True
                i += 1
                continue
            if is_unq_expr and (ch.isalpha() or ch in "_$"):
                id_s = i
                while i < n and (text[i].isalnum() or text[i] in "_$"):
                    i += 1
                prev_c = text[id_s - 1] if id_s > colon_end else ""
                expect_rhs = (prev_c != "." and text[id_s:i] in _JS_KW_RHS)
                continue
            expect_rhs = False
            i += 1
        end_i = i
        while end_i > colon_end and text[end_i - 1] in ".,;:" and not re.match(r"^(?i:data):[,;]$", text[start:end_i]):
            end_i -= 1
        if end_i > colon_end:
            spans.append((start, end_i))
            pos = end_i
        else:
            pos = colon_end
    return spans


def _iter_inline_url_strings(text: str) -> list[str]:
    if not text:
        return []
    res = [text[a:b] for a, b in _scan_payload_opaque_spans(text)]
    res.extend(m.group(0) for m in _INLINE_URL_RE.finditer(text))
    return res


def _split_top_level_seps(s: str) -> list[str]:
    if not re.search(r"(?i:javascript|vbscript):", s):
        return re.split(r"([,;|])", s)
    parts: list[str] = []
    buf: list[str] = []
    in_script = bool(re.match(r"^\s*(?i:javascript|vbscript):", s))
    p_depth = 0
    b_depth = 0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_script:
            b_lit = 0
            while i + b_lit < n and s[i + b_lit] == "\\":
                b_lit += 1
            if i + b_lit < n and s[i + b_lit] in ('"', "'", "`"):
                close_j = _find_matching_escaped_quote(s, i + b_lit, b_lit)
                if close_j != -1:
                    buf.append(s[i:close_j + 1])
                    i = close_j + 1
                    continue
            if ch == "(" and ")" in s[i + 1:]:
                p_depth += 1
                buf.append(ch)
                i += 1
                continue
            if ch == ")" and p_depth > 0:
                p_depth -= 1
                buf.append(ch)
                i += 1
                continue
            if ch == "[" and "]" in s[i + 1:]:
                b_depth += 1
                buf.append(ch)
                i += 1
                continue
            if ch == "]" and b_depth > 0:
                b_depth -= 1
                buf.append(ch)
                i += 1
                continue
        if ch in ",;|" and ((not in_script) or (p_depth == 0 and b_depth == 0)):
            parts.append("".join(buf))
            buf = []
            parts.append(ch)
            p_depth = 0
            b_depth = 0
            in_script = bool(re.match(r"^\s*(?i:javascript|vbscript):", s[i + 1:]))
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _split_compound_urls(s: str) -> list[tuple[str, str]]:
    if not s or not any(c in s for c in ",;|"):
        return [("", s)]
    raw_parts = _split_top_level_seps(s)
    if len(raw_parts) <= 1:
        return [("", s)]
    chunks: list[tuple[str, str]] = [("", raw_parts[0])]
    for idx in range(1, len(raw_parts), 2):
        sep = raw_parts[idx]
        cand = raw_parts[idx + 1] if idx + 1 < len(raw_parts) else ""
        prev_sep, prev_u = chunks[-1]
        if re.match(r"^\s*data:[^,]*$", prev_u, re.I) and sep in (",", ";"):
            chunks[-1] = (prev_sep, prev_u + sep + cand)
            continue
        prev_is_payload_opaque = bool(re.match(r"^\s*(?i:data|mailto|javascript|vbscript|tel|sms):", prev_u))
        prev_is_about_simple = bool(re.match(r"^\s*(?i:about):[A-Za-z0-9_-]*$", prev_u))
        _, prev_unwrapped = _unwrap_url_prefix(prev_u.strip())
        prev_after_scheme = prev_unwrapped.split("://", 1)[-1].lstrip("/\\") if "://" in prev_unwrapped else prev_unwrapped.lstrip("/\\")
        prev_in_host_only = prev_is_about_simple or (
            (not prev_is_payload_opaque)
            and (not prev_unwrapped.lower().startswith("about:"))
            and ("/" not in prev_after_scheme)
            and ("?" not in prev_unwrapped)
            and ("#" not in prev_unwrapped)
        )
        cand_is_schemed = bool(cand and (re.match(_NEXT_SCHEMED_URL_RE, cand) or re.match(r"^//(?=[a-zA-Z0-9\[])", cand)))
        cand_looks_host = bool(cand and (re.match(_SCHEMELESS_INLINE_START, cand) or _BARE_HOST_RE.match(cand)))
        cand_has_userinfo = bool(cand and re.match(r"^[a-zA-Z0-9._~-]+:[^\s'\"<>@/?#]+@", cand))
        cand_is_protected = cand_looks_host and (
            _probe_protected_dest_url(cand)[0] in ("CALLING", "BANKING") or cand_has_userinfo
        )
        if cand_is_schemed or cand_is_protected or (prev_in_host_only and cand_looks_host):
            chunks.append((sep, cand))
        else:
            chunks[-1] = (prev_sep, prev_u + sep + cand)
    return chunks


def _url_has_protected_chunk(raw_u: str) -> str | None:
    if not isinstance(raw_u, str) or not raw_u:
        return None
    cat_whole, _ = _probe_protected_dest_url(raw_u)
    if cat_whole in ("CALLING", "BANKING"):
        return cat_whole
    cat_emb0, _, _, _ = _find_embedded_protected_url(raw_u)
    if cat_emb0 in ("CALLING", "BANKING"):
        return cat_emb0
    for _, tok_c in _split_compound_urls(raw_u):
        if not tok_c:
            continue
        cat_c, _ = _probe_protected_dest_url(tok_c)
        if cat_c in ("CALLING", "BANKING"):
            return cat_c
        cat_ec, _, _, _ = _find_embedded_protected_url(tok_c)
        if cat_ec in ("CALLING", "BANKING"):
            return cat_ec
        m_d = re.match(r"^\s*data:[^,]*,(.*)$", tok_c, re.I | re.S)
        if m_d and m_d.group(1):
            cat_d, _ = _probe_protected_dest_url(m_d.group(1))
            if cat_d in ("CALLING", "BANKING"):
                return cat_d
            cat_ed, _, _, _ = _find_embedded_protected_url(m_d.group(1))
            if cat_ed in ("CALLING", "BANKING"):
                return cat_ed
    return None


def _redact_inline_urls(text: str) -> str:
    if not text:
        return text
    def _redact_one_tok(tok: str) -> str:
        if not tok:
            return tok
        core_t = tok if re.match(r"^(?i:data|mailto|javascript|vbscript|tel|sms|about|blob|filesystem|view-source):", tok) else tok.rstrip("'")
        q_tail = tok[len(core_t):]
        if not core_t:
            return tok
        if "://" not in core_t and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]+:", core_t):
            cat_t, _ = _probe_protected_dest_url(core_t)
            _, secs_t = _parse_url_secrets(core_t)
            if cat_t not in ("CALLING", "BANKING") and not secs_t:
                return tok
        return _redact_single_url_for_diag(core_t) + q_tail

    opq_spans = _scan_payload_opaque_spans(text)
    if opq_spans:
        out_parts: list[str] = []
        last_i = 0
        for a, b in opq_spans:
            out_parts.append(text[last_i:a])
            span_s = text[a:b]
            chunks_s = _split_compound_urls(span_s)
            if len(chunks_s) > 1:
                res_s = "".join(sep_c + _redact_one_tok(tok_c) for sep_c, tok_c in chunks_s)
            else:
                res_s = _redact_one_tok(span_s)
            if res_s.endswith("<redacted>") and text[b:].startswith("<redacted>"):
                res_s = res_s[:-len("<redacted>")]
            out_parts.append(res_s)
            last_i = b
        out_parts.append(text[last_i:])
        text = "".join(out_parts)

    def _rep(m: re.Match) -> str:
        raw = m.group(0)
        trimmed = raw
        tail = ""
        while trimmed:
            if trimmed[-1] in ".,;:" and not re.match(r"^(?i:data):[,;]$", trimmed):
                tail = trimmed[-1] + tail
                trimmed = trimmed[:-1]
            elif trimmed[-1] == ")" and trimmed.count(")") > trimmed.count("("):
                tail = ")" + tail
                trimmed = trimmed[:-1]
            elif trimmed[-1] == "]" and trimmed.count("]") > trimmed.count("["):
                tail = "]" + tail
                trimmed = trimmed[:-1]
            elif trimmed[-1] == "}" and trimmed.count("}") > trimmed.count("{"):
                tail = "}" + tail
                trimmed = trimmed[:-1]
            else:
                break
        if not trimmed:
            return raw
        cat_whole, _ = _probe_protected_dest_url(trimmed)
        if cat_whole not in ("CALLING", "BANKING"):
            chunks = _split_compound_urls(trimmed)
            if len(chunks) > 1:
                res_u = "".join(sep_c + _redact_one_tok(tok_c) for sep_c, tok_c in chunks) + tail
                if res_u.endswith("<redacted>") and text[m.end():].startswith("<redacted>"):
                    return res_u[:-len("<redacted>")]
                return res_u
        res_u = _redact_one_tok(trimmed) + tail
        if res_u.endswith("<redacted>") and text[m.end():].startswith("<redacted>"):
            return res_u[:-len("<redacted>")]
        return res_u
    return _INLINE_URL_RE.sub(_rep, text)


def _tab_effective_protected_cat(raw_u: str, raw_title: str = "", category: str | None = None) -> str | None:
    if category in ("CALLING", "BANKING"):
        return category
    u_str = str(raw_u or "")
    u_cat = _url_has_protected_chunk(u_str)
    if u_cat in ("CALLING", "BANKING"):
        return u_cat
    t_str = str(raw_title or "")
    if u_str or t_str:
        try:
            bt_cat = cu_helpers.classify_browser_tab(u_str, t_str)
            if bt_cat in ("CALLING", "BANKING"):
                return bt_cat
        except Exception:
            pass
    return None


def _redact_tab_url_with_cat(raw_u: str, eff_cat: str | None) -> str:
    if not isinstance(raw_u, str) or not raw_u:
        return raw_u
    if eff_cat in ("CALLING", "BANKING") and _url_has_protected_chunk(raw_u) not in ("CALLING", "BANKING"):
        orig = _safe_url_origin_label(raw_u)
        return f"{orig}/<redacted>" if orig else _redact_dest_url_for_diag(raw_u)
    return _redact_dest_url_for_diag(raw_u)


def _sanitize_display_title(raw_title, raw_url: str = "", category: str | None = None) -> str:
    t_str = str(raw_title or "")
    if _tab_effective_protected_cat(str(raw_url or ""), t_str, category) in ("CALLING", "BANKING"):
        return ""
    if not t_str:
        return ""
    if _url_has_protected_chunk(t_str.strip()) in ("CALLING", "BANKING"):
        return _redact_dest_url_for_diag(t_str.strip())
    return _redact_inline_urls(t_str)


def _scrub_note_secrets(args: dict | None, note: str, *, keep_exc_prefix: bool = False) -> str:
    clean_note = str(note or "")
    if not clean_note:
        return clean_note
    exc_pref = ""
    if keep_exc_prefix:
        m_ep = re.match(r"^([A-Za-z_][A-Za-z0-9_]*Error:\s+|Exception:\s+|Missing argument:\s+)", clean_note)
        if m_ep:
            exc_pref = m_ep.group(1)
    if isinstance(args, dict):
        for _sk in ("steps", "actions"):
            _sv = args.get(_sk)
            if isinstance(_sv, str):
                try:
                    _parsed_sv = json.loads(_sv)
                    _ok_sv = isinstance(_parsed_sv, list)
                except Exception:
                    _ok_sv = False
                if not _ok_sv:
                    return f"{exc_pref}<redacted: invalid {_sk} JSON>"
    body = clean_note[len(exc_pref):] if exc_pref else clean_note
    if isinstance(args, dict) and args:
        secrets: set[str] = set()
        depth_ov = [False]
        for k, v in args.items():
            _collect_sensitive_strings(str(k), v, secrets, 0, depth_ov)
        if depth_ov[0]:
            return f"{exc_pref}<redacted: deep nested args>"
        for s in sorted(secrets, key=len, reverse=True):
            rep_tag = f"<{len(s)} chars>"
            if len(s) >= 2:
                variants = {s}
                red_s = _redact_inline_urls(s)
                if red_s and red_s != s:
                    variants.add(red_s)
                for base_v in list(variants):
                    r_body = repr(base_v)[1:-1]
                    if r_body:
                        variants.add(r_body)
                    try:
                        j_uni = json.dumps(base_v, ensure_ascii=False)[1:-1]
                        if j_uni:
                            variants.add(j_uni)
                        j_asc = json.dumps(base_v, ensure_ascii=True)[1:-1]
                        if j_asc:
                            variants.add(j_asc)
                    except Exception:
                        pass
                for v_str in sorted(variants, key=len, reverse=True):
                    if len(v_str) >= 2:
                        body = body.replace(v_str, rep_tag)
            elif len(s) == 1:
                body = body.replace(repr(s), "'<1 chars>'").replace(f'"{s}"', '"<1 chars>"')
    body = _redact_inline_urls(body)
    return exc_pref + body


def _log_action(name: str, args: dict, ok: bool, note: str = "") -> None:
    try:
        safe = {str(k): _sanitize_log_arg(str(k), v) for k, v in (args or {}).items()}
        clean_note = _scrub_note_secrets(args, str(note or ""), keep_exc_prefix=False)
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) >= 512 * 1024:
            with open(LOG_FILE, "rb") as rf:
                rf.seek(-256 * 1024, os.SEEK_END)
                tail = rf.read()
            nl = tail.find(b"\n")
            if nl != -1:
                tail = tail[nl + 1:]
            with open(LOG_FILE, "wb") as wf:
                wf.write(tail)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": name, "args": safe,
                                "ok": ok, "note": clean_note[:240]}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _sleep(seconds: float) -> None:
    """Sleep in small steps so an abort interrupts long waits."""
    end = time.time() + seconds
    while time.time() < end:
        if check_abort():
            raise AbortedError("Aborted by user (ESC)")
        time.sleep(min(0.1, max(0.0, end - time.time())))


_DESKTOP = None  # opened once: a desktop handle per call leaked 2 handles per window snapshot


def _desktop_handle():
    global _DESKTOP
    if not _DESKTOP:
        _DESKTOP = u32.OpenDesktopW("default", 0, False, 0x01FF) or None
    return _DESKTOP


def ensure_desktop_attached() -> None:
    try:
        hdesk = _desktop_handle()
        if hdesk:
            u32.SetThreadDesktop(hdesk)
    except Exception:
        pass


def _auto():
    import uiautomation as auto
    return auto


# ---------------------------------------------------------------- Windows
def _window_text(hwnd) -> str:
    length = u32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    u32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _window_info(hwnd) -> dict:
    cls_buf = ctypes.create_unicode_buffer(256)
    u32.GetClassNameW(hwnd, cls_buf, 256)
    rect = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rect))
    return {"hwnd": int(hwnd), "title": _window_text(hwnd), "class_name": cls_buf.value,
            "x": rect.left, "y": rect.top, "width": rect.right - rect.left, "height": rect.bottom - rect.top}


def enum_open_windows(include_minimized: bool = False) -> list[dict]:
    ensure_desktop_attached()
    wins = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        iconic = u32.IsIconic(hwnd)
        if u32.IsWindowVisible(hwnd) and (include_minimized or not iconic) and u32.GetWindowTextLengthW(hwnd) > 0:
            info = _window_info(hwnd)
            if info["title"] == OVERLAY_TITLE:  # our own border/banner is never a target
                return True
            if iconic or (info["width"] > 10 and info["height"] > 10):
                info["minimized"] = bool(iconic)
                wins.append(info)
        return True

    hdesk = _desktop_handle()
    if hdesk:
        u32.EnumDesktopWindows(wintypes.HANDLE(hdesk), WNDENUMPROC(cb), 0)
    else:
        u32.EnumWindows(WNDENUMPROC(cb), 0)
    return wins


def _user_presence(fg_hwnd: int | None = None) -> dict:
    """Return human idle time and foreground app/sensitivity state without counting our own SendInput."""
    idle_ms = _user_idle_ms()
    fg = int(fg_hwnd) if fg_hwnd is not None else int(u32.GetForegroundWindow() or 0)
    fg_proc = (_process_name(fg) or "").lower() if fg else ""
    fg_title = _window_text(fg) if fg else ""
    fg_cat = cu_helpers.classify_desktop_window(fg_proc, fg_title) if fg else None
    thresh = int(os.environ.get("AGY_CU_PRESENCE_MS", "2500") or 0)
    busy = bool(thresh > 0 and fg and fg_proc not in HOST_PROCESSES and idle_ms is not None and idle_ms < thresh)
    return {"idle_ms": idle_ms, "fg": fg, "fg_proc": fg_proc, "fg_title": fg_title,
            "fg_cat": fg_cat, "user_busy": busy}


def _safe_hwnd_proc(h) -> str:
    try:
        return _process_name(int(h)) or "" if h else ""
    except Exception:
        return ""


def _safe_win_title(title, proc: str = "", cat: str | None = None, max_len: int = 55, placeholder: str = "<protected>") -> str:
    raw_t = str(title or "")
    if not raw_t:
        return ""
    eff_cat = cat
    if eff_cat is None:
        try:
            eff_cat = cu_helpers.classify_desktop_window(str(proc or ""), raw_t)
        except Exception:
            eff_cat = None
    if eff_cat in ("CALLING", "BANKING"):
        return placeholder
    t_url_cat = _url_has_protected_chunk(raw_t.strip())
    if t_url_cat in ("CALLING", "BANKING"):
        clean_t = _redact_dest_url_for_diag(raw_t.strip())
    else:
        clean_t = _redact_inline_urls(raw_t)
    return clean_t[:max_len] if (max_len and max_len > 0) else clean_t


def list_windows_text(include_minimized: bool = True, query: str | None = None) -> str:
    q = _norm(query) if query else ""
    pres = _user_presence()
    lines = []
    for w in enum_open_windows(include_minimized):
        proc = _process_name(w["hwnd"])
        if q and q not in _norm(w["title"]) and q not in _norm(proc):
            continue
        cat = cu_helpers.classify_desktop_window(proc, w["title"])
        tags = []
        if cat:
            tags.append(f"[{cat}]")
        if not _SELF_ELEVATED and cu_helpers.is_window_elevated(w["hwnd"], u32, k32):
            tags.append("[ADMIN]")
        if pres["user_busy"] and _root(w["hwnd"]) == _root(pres["fg"]):
            tags.append("[USER_ACTIVE]")
        tag_s = f" | {' '.join(tags)}" if tags else ""
        lines.append(f"{w['hwnd']} | {_safe_win_title(w['title'], proc, cat, 80)} | {proc or '?'} | {w['width']}x{w['height']}"
                     f"{' | minimized' if w.get('minimized') else ''}{tag_s}")
    head = "HWND | title | process | size" + (f"  (filter: {query})" if query else "")
    return "\n".join([head] + lines) if lines else f"No window matches '{query}'" if query else "No windows"


def get_foreground_window_info() -> dict:
    ensure_desktop_attached()
    hwnd = int(u32.GetForegroundWindow() or 0)
    if not hwnd:
        return {"hwnd": 0, "title": "None", "class_name": ""}
    info = _window_info(hwnd)
    own_proc = _safe_hwnd_proc(hwnd).lower()
    raw_t = info.get("title", "")
    own_cat = cu_helpers.classify_desktop_window(own_proc, raw_t)
    try:
        pres = _user_presence(hwnd)
    except TypeError:
        pres = _user_presence()
    same_fg = (int(pres.get("fg") or 0) == hwnd)
    eff_proc = own_proc or (str(pres.get("fg_proc") or "").lower() if same_fg else "")
    eff_cat = own_cat or (pres.get("fg_cat") if same_fg else None)
    info["title"] = _safe_win_title(raw_t, eff_proc, eff_cat, 0)
    info["process"] = eff_proc
    if pres.get("idle_ms") is not None:
        info["user_idle_ms"] = pres["idle_ms"]
    info["user_busy"] = bool(pres.get("user_busy")) if (same_fg or not int(pres.get("fg") or 0)) else False
    if eff_cat:
        info["category"] = eff_cat
    if not _SELF_ELEVATED and cu_helpers.is_window_elevated(hwnd, u32, k32):
        info["admin"] = True
    return info


_ORIG_GET_FG_INFO = get_foreground_window_info


def focus_window_by_hwnd(hwnd: int) -> str:
    ensure_desktop_attached()
    hwnd = _root(hwnd)
    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # A zero-distance mouse move makes this process the source of the last input event, which is
    # what SetForegroundWindow requires, and unlike an Alt tap it cannot open menus or Office KeyTips.
    _send([_mouse_input(0, 0, 0, MOUSEEVENTF_MOVE)])
    u32.SetForegroundWindow(hwnd)
    u32.BringWindowToTop(hwnd)
    _sleep(0.08)
    if int(u32.GetForegroundWindow() or 0) != int(hwnd):
        if not any(vk in _HELD_VKS for vk in (VK_MENU, 0xA4, 0xA5)):
            # Fallback: the Alt tap is released BEFORE the switch, so a menu can only open in the old window.
            _send([_key_input(VK_MENU, True), _key_input(VK_MENU, False)])
        u32.SetForegroundWindow(hwnd)
        u32.BringWindowToTop(hwnd)
        _sleep(0.08)
    _note_target(hwnd)
    if _root(int(u32.GetForegroundWindow() or 0)) != _root(hwnd):
        return (f"Could not bring HWND {hwnd} to the front (Windows blocked the focus change); pass hwnd= to the "
                f"next input tool so it retries and verifies, or ask the user to click that window")
    return f"Focused window HWND {hwnd}"


def _validate_box4(val, kind: str, prefix: str = "") -> None:
    if not isinstance(val, (list, tuple)) or len(val) != 4 or any(
        isinstance(rv, bool) or not isinstance(rv, (int, float)) or not math.isfinite(float(rv)) for rv in val
    ):
        raise ValueError(f"{prefix}invalid {kind}={val!r}")
    if kind == "rect":
        if int(round(float(val[2]))) <= 0 or int(round(float(val[3]))) <= 0:
            raise ValueError(f"{prefix}Invalid rect dimensions {val!r}: width and height must be > 0")
    else:
        if float(val[2]) <= float(val[0]) or float(val[3]) <= float(val[1]):
            raise ValueError(f"{prefix}invalid {kind}={val!r}: expected x2 > x1 and y2 > y1")


def focus_window_action(hwnd: int | None = None, title: str | None = None,
                        state: str | None = None, rect: list[int] | None = None) -> str:
    if rect is not None:
        _validate_box4(rect, "rect")
    if state is not None and (not isinstance(state, str) or state not in ("normal", "restore", "maximized", "maximize", "minimized", "minimize")):
        raise ValueError(f"Unsupported window state {state!r}; expected 'normal', 'maximized', or 'minimized'")
    if state is None and rect is None:
        if hwnd:
            return focus_window_by_hwnd(int(hwnd))
        if title:
            return focus_window_by_title(title)
        return "Provide either 'hwnd' or 'title'."
    target_h = 0
    if hwnd:
        target_h = _root(int(hwnd))
    elif title:
        q = title.lower()
        for w in enum_open_windows(False):
            if q in w["title"].lower():
                target_h = _root(w["hwnd"])
                break
        if not target_h:
            for w in enum_open_windows(True):
                if q in w["title"].lower():
                    target_h = _root(w["hwnd"])
                    break
        if not target_h:
            return f"No open window matching '{title}'"
    else:
        return "Provide either 'hwnd' or 'title'."
    geom = cu_helpers.set_window_rect_or_state(u32, target_h, state=state, rect=rect)
    st_norm = state or ""
    if st_norm in ("minimized", "minimize") or geom.get("state") == "minimized":
        return f"Updated window HWND {geom['hwnd']} (state={geom['state']}, rect={geom['rect']})"
    f_msg = focus_window_by_hwnd(geom["hwnd"])
    return f"{f_msg} (state={geom['state']}, rect={geom['rect']})"


def _root(hwnd) -> int:
    return int(u32.GetAncestor(int(hwnd), 2) or hwnd)  # GA_ROOT: child HWND -> top-level window


def _is_foreground(hwnd) -> bool:
    return int(u32.GetForegroundWindow() or 0) == _root(hwnd)


def ensure_foreground(hwnd: int) -> None:
    """Bring hwnd's top-level window to the front and VERIFY it, so input never lands on a covering window."""
    ensure_desktop_attached()
    root = _root(hwnd)
    if not u32.IsWindow(root):
        raise RuntimeError(f"HWND {hwnd} does not exist (call list_windows again)")
    for _ in range(3):
        if _is_foreground(root):
            return
        cur = k32.GetCurrentThreadId()
        fg_thread = u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), None)
        attached = bool(fg_thread and fg_thread != cur and u32.AttachThreadInput(cur, fg_thread, True))
        try:
            focus_window_by_hwnd(root)
        finally:
            if attached:
                u32.AttachThreadInput(cur, fg_thread, False)
        _sleep(0.12)
    if not _is_foreground(root):
        raise RuntimeError(f"Could not bring HWND {root} to the foreground; input aborted to avoid hitting another window")


def _window_at(x: int, y: int) -> str:
    try:
        h = _root(u32.WindowFromPoint(wintypes.POINT(int(x), int(y))) or 0)
        return f"HWND {h} '{_safe_win_title(_window_text(h), _safe_hwnd_proc(h), max_len=60)}'" if h else "no window"
    except Exception:
        return "unknown"


def focus_window_by_title(title_query: str) -> str:
    q = title_query.lower()
    for w in enum_open_windows():
        if q in w["title"].lower():
            focus_window_by_hwnd(w["hwnd"])
            return f"Found and focused '{_safe_win_title(w['title'], _safe_hwnd_proc(w['hwnd']), max_len=80)}' (HWND {w['hwnd']})"
    return f"No open window matching '{title_query}'"


BROWSER_EXES = ("chrome.exe", "msedge.exe", "brave.exe", "coccoc.exe")


def _process_name(hwnd) -> str:
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
    hproc = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(520)
        if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        k32.CloseHandle(hproc)


def find_chrome_window() -> int | None:
    """Foremost visible Chrome/Edge/Brave/Coc Coc window in z-order (falling back to minimized)."""
    wins = [w for w in enum_open_windows(True) if w["class_name"] == "Chrome_WidgetWin_1"]
    visible = [w for w in wins if not w.get("minimized")]
    for pool in (visible, wins):
        for w in pool:
            if _process_name(w["hwnd"]) in BROWSER_EXES:
                return w["hwnd"]
    return None


def browser_get_active_tab(hwnd: int | None = None) -> dict:
    ensure_desktop_attached()
    auto = _auto()
    target = hwnd or find_chrome_window()
    if not target:
        return {"error": "Chrome/Edge window not found"}
    win = auto.ControlFromHandle(target)
    if not win.Exists(0.2):
        return {"error": f"Window HWND {target} does not exist"}
    url = "unknown"
    # The omnibox is OmniboxViewViews in Chrome/Edge/Brave/Cốc Cốc. The first Edit in the tree can be the find
    # bar (Ctrl+F) or a dialog field instead, so it is only the fallback.
    edit = win.EditControl(searchDepth=16, ClassName="OmniboxViewViews")
    if edit.Exists(0.3):
        try:
            url = edit.GetValuePattern().Value or "unknown"
        except Exception:
            pass
    if url == "unknown" and not u32.IsIconic(_root(target)):
        # Chrome drops the omnibox from the UIA tree while the find bar (Ctrl+F) is open: read the URL of the
        # page itself instead (the shown tab's RootWebArea carries it as its value).
        _wake_chromium_a11y(target)
        page = _active_document(win, win.Name or "")
        if page is not None:
            try:
                url = page.GetValuePattern().Value or "unknown"
            except Exception:
                pass
    raw_w_ttl = win.Name or ""
    w_proc = _safe_hwnd_proc(target)
    u_cat = (_url_has_protected_chunk(url) or _probe_protected_dest_url(url)[0]) if (isinstance(url, str) and url and url != "unknown") else None
    d_cat = cu_helpers.classify_desktop_window(w_proc, raw_w_ttl)
    w_cat = u_cat if u_cat in ("CALLING", "BANKING") else (d_cat or u_cat)
    safe_u = _redact_dest_url_for_diag(url) if (isinstance(url, str) and url and url != "unknown") else url
    result = {"hwnd": target, "title": _safe_win_title(raw_w_ttl, w_proc, w_cat, 0), "url": safe_u}
    if url == "unknown" and win.EditControl(searchDepth=16, ClassName="Textfield").Exists(0.2):
        # With the find bar open Chrome exposes nothing but the find field to UI Automation.
        result["note"] = ("Chrome's find bar (Ctrl+F) is open and hides the address bar and page from UI Automation: "
                          "hotkey('esc', hwnd=...) closes it, then call browser_get_active_tab again")
    return result


# ---------------------------------------------------------------- Input (SendInput)
def _send_raw(inputs: list) -> int:
    if not inputs:
        return 0
    arr = (INPUT * len(inputs))(*inputs)
    t0 = k32.GetTickCount64() & 0xFFFFFFFF
    sent = int(u32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) or 0)
    t1 = k32.GetTickCount64() & 0xFFFFFFFF
    if sent > 0:
        _SELF_INPUT_SPAN.update(t0=t0, t1=t1, valid=True)
    return max(0, min(sent, len(inputs)))


def _raise_send_error(sent: int, total: int) -> None:
    elev = not _SELF_ELEVATED and cu_helpers.is_window_elevated(int(u32.GetForegroundWindow() or 0), u32, k32)
    why = "blocked by UIPI: target runs as Administrator (run Antigravity as Administrator)" if elev else "blocked by UIPI/secure desktop?"
    raise RuntimeError(f"SendInput injected {sent}/{total} events ({why})")


def _send(inputs: list) -> None:
    pre_held = set(_HELD_VKS)
    sent = _send_raw(inputs)
    if sent != len(inputs):
        unmatched: list[tuple[str, int]] = []
        for inp in inputs[:sent]:
            if getattr(inp, "type", None) != 1:
                continue
            ki = inp.ki
            flags = int(getattr(ki, "dwFlags", 0) or 0)
            is_up = bool(flags & KEYEVENTF_KEYUP)
            is_uni = bool(flags & KEYEVENTF_UNICODE)
            tok = ("u", int(ki.wScan)) if is_uni else (("vk", int(ki.wVk)) if ki.wVk else None)
            if tok is None:
                continue
            if is_up:
                if tok in unmatched:
                    unmatched.remove(tok)
                if tok[0] == "vk" and tok[1] in _HELD_VKS:
                    _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv != tok[1]]
            elif tok not in unmatched:
                unmatched.append(tok)
        for kind, code in reversed(unmatched):
            if kind == "vk" and code in pre_held:
                continue
            up_ev = _unicode_input(code, False) if kind == "u" else _key_input(code, False)
            try:
                sent_up = _send_raw([up_ev])
            except Exception:
                sent_up = 0
            if kind == "vk":
                if sent_up == 1:
                    if code in _HELD_VKS:
                        _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv != code]
                elif code not in _HELD_VKS:
                    _HELD_VKS.append(code)
        _raise_send_error(sent, len(inputs))


_ORIG_SEND = _send


def _key_input(vk: int, down: bool) -> INPUT:
    flags = 0 if down else KEYEVENTF_KEYUP
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    scan = u32.MapVirtualKeyW(vk, 0)
    i = INPUT(type=1)
    i.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def _mouse_input(dx=0, dy=0, data=0, flags=0) -> INPUT:
    i = INPUT(type=0)
    i.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _combo_parts(combo: str) -> list[str]:
    """'ctrl+shift+s' -> ['ctrl','shift','s']; a trailing '++' or a lone '+' means the '+' key itself."""
    s = re.sub(r"\bnum\+(?=\+|$)", "numadd", (combo or "").strip().lower())  # keypad plus: 'num+', 'ctrl+num+'
    if s == "+":
        return ["+"]
    parts = s[:-2].split("+") + ["+"] if s.endswith("++") else s.split("+")
    parts = [p.strip() for p in parts]
    if any(not p for p in parts):
        raise ValueError(f"Empty key in hotkey '{combo}' (write the plus key as 'ctrl++' or 'ctrl+plus')")
    return parts


def _parse_combo(combo: str) -> list[int]:
    vks = []
    for p in _combo_parts(combo):
        p = {"plus": "+", "numadd": "num+"}.get(p, p)
        if p in VK_MAP:
            vks.append(VK_MAP[p])
        elif len(p) == 1:
            if u32 is not None and hasattr(u32, "VkKeyScanW"):
                res = u32.VkKeyScanW(ord(p))  # layout-aware; covers digits and punctuation like / , .
                if res == -1:
                    raise ValueError(f"Unsupported character in hotkey: '{p}'")
                vk, shift = res & 0xFF, (res >> 8) & 1
                if shift and VK_MAP["shift"] not in vks:
                    vks.append(VK_MAP["shift"])
                vks.append(vk)
            elif 0x20 <= ord(p) <= 0x7E:
                vks.append(ord(p.upper()))
            else:
                raise ValueError(f"Unsupported character in hotkey: '{p}'")
        else:
            raise ValueError(f"Unknown key in hotkey: '{p}'")
    if not vks:
        raise ValueError("Empty hotkey")
    return vks


def _touch_synth_esc(vks: list[int]) -> None:
    if VK_ESC in vks:
        try:
            Path(SYNTH_ESC_FILE).write_text(str(time.time()))
        except Exception:
            pass


def trigger_hotkey(combo: str) -> str:
    ensure_desktop_attached()
    vks = _parse_combo(combo)
    _touch_synth_esc(vks)
    pre_held = set(_HELD_VKS)
    newly_hk = [v for v in vks if v not in pre_held]
    try:
        _send([_key_input(v, True) for v in vks])
        for v in vks:
            if v not in _HELD_VKS:
                _HELD_VKS.append(v)
        try:
            time.sleep(0.02)
            ups = [v for v in reversed(vks) if v not in pre_held]
            if ups:
                _send([_key_input(v, False) for v in ups])
        except BaseException as hk_exc:
            if isinstance(hk_exc, (AbortedError, KeyboardInterrupt)):
                raise
            for v in reversed(vks):
                if v in _HELD_VKS and v not in pre_held:
                    try:
                        if _send_raw([_key_input(v, False)]) == 1:
                            _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv != v]
                    except Exception:
                        pass
            raise
    except (AbortedError, KeyboardInterrupt):
        _HELD_VKS.extend(v for v in newly_hk if v not in _HELD_VKS)
        try:
            _touch_synth_esc(list(_HELD_VKS))
        except BaseException:
            pass
        try:
            _release_held_keys()
        except BaseException:
            pass
        raise
    _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv not in vks or hv in pre_held]
    time.sleep(0.03)
    return f"Triggered hotkey: {combo}"


def key_event(key: str, action: str, duration: float = 0.0) -> str:
    ensure_desktop_attached()
    vks = _parse_combo(key)
    _touch_synth_esc(vks)
    if action == "down":
        pre_held = set(_HELD_VKS)
        newly_held = [v for v in vks if v not in pre_held]
        timed = bool(duration and float(duration) > 0)
        try:
            _send([_key_input(v, True) for v in vks])
            _HELD_VKS.extend(v for v in vks if v not in _HELD_VKS)
            if timed:
                sec = max(0.05, min(float(duration), 5.0))
                try:
                    _sleep(sec)
                except BaseException as sl_exc:
                    if isinstance(sl_exc, (AbortedError, KeyboardInterrupt)):
                        raise
                    if newly_held:
                        try:
                            _touch_synth_esc(newly_held)
                        except Exception:
                            pass
                        _release_vks(newly_held)
                    raise
                if newly_held:
                    _touch_synth_esc(newly_held)
                    before_rel = [v for v in reversed(newly_held) if v in _HELD_VKS]
                    _release_vks(newly_held)
                    still_stuck = [v for v in before_rel if v in _HELD_VKS]
                    if still_stuck:
                        _raise_send_error(len(before_rel) - len(still_stuck), len(before_rel))
                return f"Held {key} for {sec:.2f}s and released"
        except (AbortedError, KeyboardInterrupt):
            _HELD_VKS.extend(v for v in newly_held if v not in _HELD_VKS)
            try:
                _touch_synth_esc(list(_HELD_VKS))
            except BaseException:
                pass
            try:
                _release_held_keys()
            except BaseException:
                pass
            raise
    else:
        try:
            _send([_key_input(v, False) for v in reversed(vks)])
        except (AbortedError, KeyboardInterrupt):
            try:
                _release_held_keys()
            except BaseException:
                pass
            raise
        except BaseException:
            for v in reversed(vks):
                if v in _HELD_VKS:
                    try:
                        if _send_raw([_key_input(v, False)]) == 1:
                            _HELD_VKS[:] = [hv for hv in _HELD_VKS if hv != v]
                    except Exception:
                        pass
            raise
        _HELD_VKS[:] = [v for v in _HELD_VKS if v not in vks]
    return f"Key {key} {action}"


KEYEVENTF_UNICODE = 0x0004
VK_RETURN = 0x0D
VK_TAB = 0x09
PASTE_THRESHOLD = 200  # longer text is pasted; shorter text is typed as key events
# Per-character pause. Unicode key events (VK_PACKET) carry their character in per-thread state: when
# they are injected faster than the target reads them, WinUI/RichEdit apps (Win11 Notepad, Office)
# turn every queued character into the last one ("Báo 1111111"). One character at a time is reliable.
UNICODE_CHAR_DELAY = 0.012


def _unicode_input(code_unit: int, down: bool) -> INPUT:
    i = INPUT(type=1)
    i.ki = KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE | (0 if down else KEYEVENTF_KEYUP), 0, 0)
    return i


def send_unicode_text(text: str) -> None:
    """Type text as Unicode key events (VK_PACKET): exact Vietnamese, no clipboard, unaffected by
    the keyboard layout or a Telex/VNI input method."""
    for n, ch in enumerate(text.replace("\r\n", "\n").replace("\r", "\n")):
        if n % 20 == 0 and check_abort():
            raise AbortedError("Aborted by user (ESC)")
        if ch == "\n":
            events = [_key_input(VK_RETURN, True), _key_input(VK_RETURN, False)]
        elif ch == "\t":
            events = [_key_input(VK_TAB, True), _key_input(VK_TAB, False)]
        else:
            events = []
            data = ch.encode("utf-16-le")
            for k in range(0, len(data), 2):  # astral characters (emoji) are two UTF-16 code units
                unit = int.from_bytes(data[k:k + 2], "little")
                events += [_unicode_input(unit, True), _unicode_input(unit, False)]
        _send(events)
        time.sleep(UNICODE_CHAR_DELAY)


TEXT_ONLY_FORMATS = {1, 7, 13, 16}  # CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT, CF_LOCALE (Windows adds the last 3 itself)


def _clipboard_text_only() -> bool:
    """True when the clipboard is empty or holds plain text only, i.e. pasting and restoring it loses nothing.
    Images, copied files, HTML/RTF from Word or browsers cannot be restored by paste_text."""
    import win32clipboard
    for _ in range(10):  # another process may hold the clipboard for a moment
        try:
            win32clipboard.OpenClipboard()
            break
        except Exception:
            time.sleep(0.05)
    else:
        return False
    try:
        formats, fmt = set(), 0
        while True:
            fmt = win32clipboard.EnumClipboardFormats(fmt)
            if not fmt:
                break
            formats.add(fmt)
        return formats <= TEXT_ONLY_FORMATS
    finally:
        win32clipboard.CloseClipboard()


def _clipboard_open_retry(win32clipboard) -> bool:
    for _ in range(10):
        try:
            win32clipboard.OpenClipboard()
            return True
        except Exception:
            time.sleep(0.05)
    return False


def _clipboard_snapshot_and_set(text: str) -> tuple[bool, str | None]:
    """Read current Unicode clipboard text (if any) with retries, then set `text`. Returns (ok, old_text)."""
    import win32clipboard
    if not _clipboard_open_retry(win32clipboard):
        return False, None
    old = None
    try:
        if win32clipboard.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
            old = win32clipboard.GetClipboardData(13)
        elif win32clipboard.CountClipboardFormats() == 0:
            old = ""
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(13, text)
        return True, old
    finally:
        win32clipboard.CloseClipboard()


def _clipboard_restore(old: str | None) -> None:
    if old is None:
        return
    import win32clipboard
    if not _clipboard_open_retry(win32clipboard):
        return
    try:
        win32clipboard.EmptyClipboard()
        if old:
            win32clipboard.SetClipboardData(13, old)
    finally:
        win32clipboard.CloseClipboard()


def paste_text(text: str) -> None:
    ensure_desktop_attached()
    ok, old = _clipboard_snapshot_and_set(text)
    if not ok:
        raise RuntimeError("Could not open clipboard to paste text")
    time.sleep(0.05)
    try:
        trigger_hotkey("ctrl+v")
        proc = _process_name(int(u32.GetForegroundWindow() or 0))
        time.sleep(0.5 if proc in ("winword.exe", "excel.exe", "powerpnt.exe") else 0.22)
    finally:
        _clipboard_restore(old)


VN_IME_PROCESSES = {"unikeynt.exe", "unikey.exe", "unikey64.exe", "evkey64.exe", "evkey.exe", "evkey32.exe",
                    "openkey.exe", "openkey64.exe", "openkey32.exe", "vietkey.exe", "gotiengviet.exe"}
TERMINAL_CLASSES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "VirtualConsoleClass"}
_IME_CACHE = {"t": 0.0, "name": ""}


def _vn_ime_running() -> str:
    """Name of a running Vietnamese input method (UniKey, EVKey, OpenKey...), cached for 30 s. Their keyboard hook
    rewrites injected keys too: in VNI mode '5.2' arrived as '..2' in a live test."""
    if time.time() - _IME_CACHE["t"] > 30:
        name = ""
        try:
            import psutil
            for p in psutil.process_iter(["name"]):
                if (p.info.get("name") or "").lower() in VN_IME_PROCESSES:
                    name = p.info["name"]
                    break
        except Exception:
            pass
        _IME_CACHE.update(t=time.time(), name=name)
    return _IME_CACHE["name"]


def _focused_ctrl_safe():
    try:
        return _auto().GetFocusedControl()
    except Exception:
        return None


def _read_focused_text(c, max_tail: int) -> str | None:
    if c is None:
        return None
    try:
        return c.GetValuePattern().Value
    except Exception:
        pass
    try:
        return _text_before_caret(c, max_tail)
    except Exception:
        pass
    try:
        return c.GetTextPattern().DocumentRange.GetText(20000)
    except Exception:
        return None


def type_text(text: str, hit_enter: bool = False, method: str = "auto",
              clear_backspaces: int = 0, focus_delay_ms: int = 0) -> str:
    ensure_desktop_attached()
    if method not in ("auto", "keys", "unicode", "paste"):
        raise ValueError("method must be auto, keys, unicode or paste")
    if focus_delay_ms and int(focus_delay_ms) > 0:
        _sleep(min(2.0, float(focus_delay_ms) / 1000.0))
    if clear_backspaces and int(clear_backspaces) > 0:
        n_bs = min(200, int(clear_backspaces))
        _send([_key_input(0x23, True), _key_input(0x23, False)])  # VK_END so backspaces wipe from end of text
        time.sleep(0.01)
        for idx_bs in range(n_bs):
            if idx_bs % 20 == 0 and check_abort():
                raise AbortedError("Aborted by user (ESC)")
            _send([_key_input(0x08, True), _key_input(0x08, False)])  # VK_BACK
            time.sleep(0.005)
    focused = _focused_ctrl_safe()
    is_pwd = focused is not None and _is_password(focused)
    fg_hwnd = int(u32.GetForegroundWindow() or 0)
    is_term = _class_name(fg_hwnd) in TERMINAL_CLASSES
    ime = _vn_ime_running() if method == "auto" and any(c.isascii() and c.isalnum() for c in text) else ""
    if is_pwd:
        use_paste = False  # never put passwords onto the clipboard (Win+V history / leak protection)
    elif method == "paste":
        use_paste = True
    elif method in ("keys", "unicode") or is_term:
        use_paste = False
    else:
        use_paste = len(text) > PASTE_THRESHOLD or bool(ime)
    kept = ""
    if use_paste and not _clipboard_text_only():
        use_paste = False  # pasting would destroy the user's copied image / files / formatted text
        kept = (" (typed via Unicode instead of pasting: the clipboard holds an image, files or formatted content, "
                "left untouched; note code editors may auto-close brackets when typing)")
    elif use_paste and ime and len(text) <= PASTE_THRESHOLD:
        kept = f" (via the clipboard because {ime} is running; the previous text clipboard was restored)"
    pre_text = None if is_pwd else _read_focused_text(focused, len(text) + 50)
    if use_paste:
        paste_text(text)
    else:
        send_unicode_text(text)
    check = " (password field)" if is_pwd else _verify_typed(text, focused=focused, pre_text=pre_text)
    if hit_enter:
        trigger_hotkey("enter")
    how = "Pasted" if use_paste else "Typed"
    return (f"{how} {len(text)} chars{' + Enter' if hit_enter else ''} into "
            f"{_safe_win_title(_window_info(fg_hwnd)['title'], _safe_hwnd_proc(fg_hwnd), max_len=60)!r}{kept}{check}")


_TYPO_FIXES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-",
                              "—": "-", "…": "...", " ": " "})


def _typed_norm(s: str) -> str:
    """Whitespace, case and the usual AutoCorrect changes (smart quotes, dashes, ellipsis) do not count as errors;
    accents do, since broken diacritics are what this check is for."""
    s = (s or "").translate(_TYPO_FIXES).replace("--", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def _text_before_caret(c, n: int) -> str:
    """Up to n characters before the caret, so text typed deep into a long document can be checked."""
    auto = _auto()
    sel = c.GetTextPattern().GetSelection()
    if not sel:
        raise RuntimeError("no caret")
    r = sel[0].Clone()
    r.MoveEndpointByUnit(auto.TextPatternRangeEndpoint.Start, auto.TextUnit.Character, -n, waitTime=0)
    return r.GetText(-1) or ""


def _verify_typed(text: str, focused=None, pre_text: str | None = None) -> str:
    """Read the focused element back (ValuePattern / TextPattern) and say whether the text arrived intact."""
    want = _typed_norm(text)
    if not want:
        return ""
    c = focused or _focused_ctrl_safe()
    if c is None:
        return ""
    try:
        is_doc = c.ControlTypeName == "DocumentControl"
    except Exception:
        is_doc = False
    pre_norm = _typed_norm(pre_text) if pre_text is not None else None
    pre_cnt = pre_norm.count(want) if pre_norm is not None else 0
    got = None
    for _ in range(10):  # the app consumes queued input asynchronously
        time.sleep(0.08)
        got = _read_focused_text(c, len(text) + 50)
        if got is None:
            return ""
        gn = _typed_norm(got)
        if want in gn and (pre_norm is None or gn.count(want) > pre_cnt or gn != pre_norm):
            return " (verified in the focused field)"
    tail = _short((got or "")[-120:], 120)
    if is_doc:  # editors (Word, rich text) reformat as you type: never suggest set_value, it would replace everything
        return (f"\nNote: could not confirm the text in this document (the text before the caret reads '{tail}'); "
                f"editors may have autocorrected it. Check with read_text or observe before retyping.")
    return (f"\nWARNING: the focused field does not contain the text as typed (it ends with '{tail}'). "
            f"Replace it with set_value, or retype with method='paste'.")


def _virtual_screen() -> tuple[int, int, int, int]:
    return (u32.GetSystemMetrics(76), u32.GetSystemMetrics(77),
            u32.GetSystemMetrics(78), u32.GetSystemMetrics(79))


def mouse_move(x: int, y: int) -> str:
    ensure_desktop_attached()
    vx, vy, vw, vh = _virtual_screen()
    nx = round((int(x) - vx) * 65535 / max(1, vw - 1))
    ny = round((int(y) - vy) * 65535 / max(1, vh - 1))
    _send([_mouse_input(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])
    return f"Moved cursor to ({x}, {y})"


def click_at(x: int, y: int, button: str = "left", double: bool = False, clicks: int = 1) -> str:
    if button not in BUTTON_FLAGS:
        raise ValueError(f"Unknown button '{button}'")
    n_clicks = max(1, min(int(clicks), 3)) if clicks and int(clicks) != 1 else (2 if double else 1)
    mouse_move(x, y)
    time.sleep(0.02)
    down, up = BUTTON_FLAGS[button]
    for n in range(n_clicks):
        _send([_mouse_input(flags=down)])
        time.sleep(0.02)
        _send([_mouse_input(flags=up)])
        if n < n_clicks - 1:
            time.sleep(0.05)
    return f"Clicked ({x}, {y}) [{button}, clicks={n_clicks}] on {_window_at(x, y)}"


def drag(x1: int, y1: int, x2: int, y2: int, button: str = "left", duration: float = 0.4) -> str:
    if button not in BUTTON_FLAGS:
        raise ValueError(f"Unknown button '{button}'")
    down, up = BUTTON_FLAGS[button]
    mouse_move(x1, y1)
    time.sleep(0.05)
    _send([_mouse_input(flags=down)])
    steps = 15
    try:
        for i in range(1, steps + 1):
            mouse_move(int(x1 + (x2 - x1) * i / steps), int(y1 + (y2 - y1) * i / steps))
            _sleep(max(0.005, min(duration, 5.0) / steps))
    finally:
        _send([_mouse_input(flags=up)])  # always release the button, even on abort
    return f"Dragged ({x1}, {y1}) -> ({x2}, {y2})"


def scroll_wheel(direction: str = "down", amount: int = 3, x: int | None = None, y: int | None = None) -> str:
    if direction not in ("up", "down", "left", "right"):
        raise ValueError("direction must be up/down/left/right")
    ensure_desktop_attached()
    if x is not None and y is not None:
        mouse_move(x, y)
    amount = int(amount)
    if direction in ("up", "down"):
        delta, flag = amount * (120 if direction == "up" else -120), MOUSEEVENTF_WHEEL
    elif direction in ("left", "right"):
        delta, flag = amount * (120 if direction == "right" else -120), MOUSEEVENTF_HWHEEL
    else:
        raise ValueError("direction must be up/down/left/right")
    _send([_mouse_input(data=delta, flags=flag)])
    return f"Scrolled {direction} by {amount} ticks"


# ---------------------------------------------------------------- Screenshots
_SHOTS: dict[str, dict] = {}
_SHOT_SEQ = itertools.count(1)
MAX_SHOTS_KEPT = 20
SHOT_FILE_PATTERNS = ("agy_screen_*.png", "agy_win_*.png", "agy_zoom_*.png")


def _remove_shot_file(path: str | None) -> None:
    """Only files this server named itself in %TEMP% (never a path the caller asked for)."""
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _clean_old_shot_files(max_age_s: float = 86400.0) -> None:
    """Full-res copies left in %TEMP% by earlier sessions."""
    now = time.time()
    for pattern in SHOT_FILE_PATTERNS:
        for p in Path(os.environ.get("TEMP", ".")).glob(pattern):
            try:
                if now - p.stat().st_mtime > max_age_s:
                    p.unlink()
            except OSError:
                pass


def _live_window_bounds(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return live visible DWM bounds `(left, top, width, height)` for a valid non-iconic window, else None."""
    if not hwnd:
        return None
    try:
        h = int(hwnd)
        if not u32.IsWindow(h) or u32.IsIconic(h) or cu_helpers.is_window_cloaked(h):
            return None
        ext_l, ext_t, ext_r, ext_b = cu_helpers.dwm_window_bounds(u32, h)
        w, h_px = ext_r - ext_l, ext_b - ext_t
        if w > 10 and h_px > 10:
            return int(ext_l), int(ext_t), int(w), int(h_px)
    except Exception:
        pass
    return None


def _image_result(img, path: str | None, prefix: str, max_dim: int, origin: tuple[int, int], hwnd: int = 0,
                  som_boxes: list | None = None, include_grid: bool = False, grid_step: int = 0,
                  grid_note: str = "", win_origin: tuple[int, int] | None = None,
                  win_size: tuple[int, int] | None = None, ocr: bool = False,
                  ocr_region: list | None = None, ocr_query: str | None = None) -> list:
    """Save full-res PNG internally (for lossless 1:1 region zoom), return compact inline JPEG + shot_id (+ optional OCR)."""
    from PIL import Image

    ow, oh = img.size
    auto_file = not path
    full_path = path or str(Path(os.environ.get("TEMP", ".")) / f"{prefix}_{int(time.time() * 1000)}_{next(_SHOT_SEQ)}.png")
    cu_helpers.save_png_fast(img, full_path)
    scale = min(1.0, max_dim / max(ow, oh)) if max_dim and max_dim > 0 else 1.0
    small = img.convert("RGB")
    if scale < 1.0:
        small = small.resize((max(1, int(ow * scale)), max(1, int(oh * scale))), Image.LANCZOS)
    ocr_txt = ""
    if ocr or ocr_region is not None or ocr_query is not None:
        ocr_items = cu_helpers.ocr_image_pil(small, region=ocr_region, query=ocr_query)
        ocr_txt = "\n" + cu_helpers.format_ocr_lines(ocr_items, region=ocr_region, query=ocr_query)
    shown_img = cu_helpers.draw_som_pil(small, som_boxes, origin, scale) if som_boxes else small
    used_grid_step = 0
    if include_grid:
        used_grid_step = cu_helpers.resolve_grid_step(shown_img.size[0], shown_img.size[1], grid_step)
        shown_img = cu_helpers.draw_grid_pil(shown_img, step=used_grid_step)
    buf = io.BytesIO()
    if shown_img.size[0] * shown_img.size[1] <= 1_000_000:
        shown_img.save(buf, format="JPEG", quality=88, optimize=True)
    else:
        shown_img.save(buf, format="JPEG", quality=88)
    shot_id = f"s{next(_SHOT_SEQ)}"
    eff_win_origin = win_origin if (hwnd and win_origin) else (origin if hwnd else None)
    eff_win_size = win_size if (hwnd and win_size) else ((ow, oh) if hwnd else None)
    rel_offset = (
        (origin[0] - eff_win_origin[0], origin[1] - eff_win_origin[1])
        if eff_win_origin is not None
        else (0, 0)
    )
    _SHOTS[shot_id] = {
        "origin": origin, "scale": scale, "shown": shown_img.size, "hwnd": int(hwnd),
        "win_origin": eff_win_origin, "win_size": eff_win_size, "rel_offset": rel_offset,
        "file": full_path if auto_file else None, "full_path": full_path,
    }
    for old in list(_SHOTS)[:-MAX_SHOTS_KEPT]:
        _remove_shot_file(_SHOTS.pop(old).get("file"))
    grid_tag = f" | grid {used_grid_step}px" + (f" ({grid_note})" if grid_note else "") if used_grid_step else ""
    note = (f"shot_id={shot_id} | image {shown_img.size[0]}x{shown_img.size[1]} px"
            + (f" (native {ow}x{oh}, zoomed/cropped 1:1)" if ow == shown_img.size[0] else f" (native {ow}x{oh})")
            + grid_tag
            + f".\nTo act on THIS image pass shot_id='{shot_id}' with x,y read straight off the image "
            f"(click_screen / desktop_batch / mouse_move / drag / scroll): conversion"
            f"{' and window focus are' if hwnd else ' is'} automatic. To zoom 1:1 on tiny UI, pass region=[x1,y1,x2,y2], shot_id='{shot_id}'."
            + ocr_txt)
    return [{"type": "image", "data": base64.b64encode(buf.getvalue()).decode("ascii"), "mimeType": "image/jpeg"},
            {"type": "text", "text": note}]


def _zoom_existing_shot(shot_id: str, region, path: str | None, max_dim: int,
                        include_grid: bool = False, grid_step: int = 0,
                        ocr: bool = False, ocr_region: list | None = None,
                        ocr_query: str | None = None) -> list:
    if region is not None:
        _validate_box4(region, "region")
    if ocr_region is not None:
        _validate_box4(ocr_region, "ocr_region")
    from PIL import Image
    shot = _SHOTS.get(shot_id)
    if not shot:
        raise RuntimeError(f"Unknown or expired shot_id '{shot_id}': take a new capture_window / take_screenshot")
    fp = shot.get("full_path")
    if not fp or not os.path.exists(fp):
        raise RuntimeError(f"Full-res buffer for shot_id '{shot_id}' expired: capture a fresh screenshot")
    with Image.open(fp) as full_img:
        crop_full, _, new_origin, _ = cu_helpers.crop_region_pil(
            full_img.copy(), region, shot["origin"], shot["scale"], max_dim
        )
    return _image_result(crop_full, path, f"agy_zoom_{shot['hwnd'] or 'scr'}", max_dim, new_origin, shot["hwnd"],
                         include_grid=include_grid, grid_step=grid_step,
                         win_origin=shot.get("win_origin"), win_size=shot.get("win_size"),
                         ocr=ocr, ocr_region=ocr_region, ocr_query=ocr_query)


def _to_screen(x, y, shot_id: str | None) -> tuple[int, int]:
    """Image pixels of a registered screenshot -> physical screen pixels (tracks live HWND bounds post-focus)."""
    if not shot_id:
        return int(x), int(y)
    shot = _SHOTS.get(shot_id)
    if not shot:
        raise RuntimeError(f"Unknown or expired shot_id '{shot_id}' (only the last {MAX_SHOTS_KEPT} are kept): "
                           f"take a new capture_window / take_screenshot")
    sw, sh = shot["shown"]
    if not (0 <= float(x) <= sw and 0 <= float(y) <= sh):
        raise ValueError(f"({x}, {y}) is outside shot {shot_id} ({sw}x{sh} px image)")
    if shot.get("hwnd") and shot.get("win_size"):
        live = _live_window_bounds(int(shot["hwnd"]))
        if live is not None:
            live_l, live_t, live_w, live_h = live
            win_w, win_h = shot["win_size"]
            rx_off, ry_off = shot.get("rel_offset") or (0, 0)
            wx = rx_off + float(x) / shot["scale"]
            wy = ry_off + float(y) / shot["scale"]
            if abs(live_w - win_w) <= 4 and abs(live_h - win_h) <= 4:
                return live_l + int(round(wx)), live_t + int(round(wy))
            if win_w > 0 and win_h > 0:
                return (live_l + int(round(wx * live_w / win_w)),
                        live_t + int(round(wy * live_h / win_h)))
    ox, oy = shot["origin"]
    return ox + int(round(float(x) / shot["scale"])), oy + int(round(float(y) / shot["scale"]))


def _capture_window_pil(hwnd: int) -> tuple[object, tuple[int, int]]:
    from PIL import Image, ImageGrab
    if not u32.IsWindow(int(hwnd)):
        raise RuntimeError(f"HWND {hwnd} does not exist (call list_windows again)")
    if u32.IsIconic(int(hwnd)):
        u32.ShowWindow(_root(hwnd), 4)  # SW_SHOWNOACTIVATE
        time.sleep(0.25)
    if cu_helpers.is_window_cloaked(hwnd):
        raise RuntimeError(f"HWND {hwnd} is cloaked/hidden on another virtual desktop or suspended")
    rect = wintypes.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = max(1, rect.right - rect.left), max(1, rect.bottom - rect.top)
    hdc_screen = u32.GetDC(0)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    ok = False
    try:
        gdi32.SelectObject(hdc_mem, hbmp)
        ok = bool(u32.PrintWindow(hwnd, hdc_mem, 2))  # PW_RENDERFULLCONTENT
        bmp_info = bytearray(40)
        struct.pack_into("<IiiHHIIIIII", bmp_info, 0, 40, w, -h, 1, 32, 0, w * h * 4, 0, 0, 0, 0)
        buf = bytearray(w * h * 4)
        gdi32.GetDIBits(hdc_mem, hbmp, 0, h, (ctypes.c_char * len(buf)).from_buffer(buf),
                        (ctypes.c_char * 40).from_buffer(bmp_info), 0)
        img = Image.frombuffer("RGBA", (w, h), bytes(buf), "raw", "BGRA", 0, 1)
    finally:
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        u32.ReleaseDC(0, hdc_screen)

    ext_l, ext_t, ext_r, ext_b = cu_helpers.dwm_window_bounds(u32, hwnd)
    # Crop invisible DWM shadow margin in sync with updating origin so shot_id coordinates stay exact.
    cl = max(0, min(w - 1, ext_l - rect.left))
    ct = max(0, min(h - 1, ext_t - rect.top))
    cr = max(cl + 1, min(w, ext_r - rect.left))
    cb = max(ct + 1, min(h, ext_b - rect.top))
    if (cl, ct, cr, cb) != (0, 0, w, h):
        img = img.crop((cl, ct, cr, cb))
        origin = (rect.left + cl, rect.top + ct)
    else:
        origin = (rect.left, rect.top)

    if not ok or cu_helpers.is_image_blank_black(img):
        if _is_foreground(hwnd):
            img = ImageGrab.grab(bbox=(origin[0], origin[1], origin[0] + img.size[0], origin[1] + img.size[1]),
                                 all_screens=True)
        else:
            raise RuntimeError(f"Window HWND {hwnd} returned a black frame (GPU/protected surface); focus it or capture_screen")
    else:
        dpi_pad = cu_helpers.detect_printwindow_dpi_pad(img)
        if dpi_pad:
            # DPI-unaware/system-scaled app (e.g. DirectX game on 125%/150% display): PrintWindow paints the
            # logical 96-DPI surface in top-left of the physical DWM bitmap, leaving black right/bottom strips
            # that shift shot_id click coordinates by ~20-33%. Grab real DWM pixels if foreground, else unpad.
            if _is_foreground(hwnd):
                try:
                    img = ImageGrab.grab(bbox=(origin[0], origin[1], origin[0] + img.size[0], origin[1] + img.size[1]),
                                         all_screens=True)
                except Exception:
                    img = cu_helpers.fix_printwindow_dpi_pad(img, dpi_pad)
            else:
                img = cu_helpers.fix_printwindow_dpi_pad(img, dpi_pad)
    return img, origin


def _interactive_som_boxes(hwnd: int) -> list:
    try:
        root, _ = _ui_root(hwnd, "window")
        boxes = []
        _ref_reset(hwnd)
        for _, c, rect in _walk_ui(root, 25, 1800, 3.0):
            if rect[2] - rect[0] <= 0 or rect[3] - rect[1] <= 0:
                continue
            if c.ControlTypeName in INTERACTIVE_TYPES and (c.Name or c.AutomationId or c.ControlTypeName in UNNAMED_OK_TYPES):
                ref = _ref_add(hwnd, c)
                boxes.append((ref, rect))
                if len(boxes) >= 80:
                    break
        return boxes
    except Exception:
        return []


def capture_window(hwnd: int, path: str | None = None, max_dim: int = 1280, region: list | None = None,
                   shot_id: str | None = None, include_som: bool = False,
                   ref: int | None = None, preset: str | None = None,
                   include_grid: bool = False, grid_step: int = 0,
                   ocr: bool = False, ocr_region: list | None = None,
                   ocr_query: str | None = None) -> list:
    if region is not None:
        _validate_box4(region, "region")
    if ocr_region is not None:
        _validate_box4(ocr_region, "ocr_region")
    ensure_desktop_attached()
    if region is not None and shot_id:
        return _zoom_existing_shot(shot_id, region, path, max_dim, include_grid=include_grid, grid_step=grid_step,
                                   ocr=ocr, ocr_region=ocr_region, ocr_query=ocr_query)
    img, origin = _capture_window_pil(hwnd)
    full_win_size = img.size
    if region is None and ref is not None:
        _, c = _ref_get(ref, hwnd)
        rc = c.BoundingRectangle
        if rc.right <= rc.left or rc.bottom <= rc.top:
            raise ValueError(f"Element #{ref} has no screen bounding box to crop")
        ox, oy = origin
        rx1 = max(0, min(img.size[0] - 1, int(rc.left) - ox))
        ry1 = max(0, min(img.size[1] - 1, int(rc.top) - oy))
        rx2 = max(rx1 + 1, min(img.size[0], int(rc.right) - ox))
        ry2 = max(ry1 + 1, min(img.size[1], int(rc.bottom) - oy))
        region = [rx1, ry1, rx2, ry2]
    elif region is None and preset:
        proc = _process_name(hwnd) or ""
        title = _window_text(hwnd) or ""
        region = cu_helpers.resolve_app_region(proc, preset, img.size[0], img.size[1], title=title)
        if not region:
            raise ValueError(f"No UI region preset {preset!r} configured for '{proc}' ({_safe_win_title(title, proc, max_len=40)!r}) in ui_regions.json")
    if region is not None:
        crop_full, _, new_origin, _ = cu_helpers.crop_region_pil(img, region, origin, 1.0, max_dim)
        return _image_result(crop_full, path, f"agy_zoom_{hwnd}", max_dim, new_origin, hwnd,
                             include_grid=include_grid, grid_step=grid_step,
                             win_origin=origin, win_size=full_win_size, ocr=ocr,
                             ocr_region=ocr_region, ocr_query=ocr_query)
    som_boxes = _interactive_som_boxes(hwnd) if include_som else None
    auto_grid = bool(include_som and not som_boxes)
    eff_grid = bool(include_grid or auto_grid)
    res = _image_result(img, path, f"agy_win_{hwnd}", max_dim, origin, hwnd, som_boxes=som_boxes,
                        include_grid=eff_grid, grid_step=grid_step,
                        grid_note="auto: 0 UIA elements" if (auto_grid and not include_grid) else "",
                        win_origin=origin, win_size=full_win_size, ocr=ocr,
                        ocr_region=ocr_region, ocr_query=ocr_query)
    if not _is_foreground(hwnd):
        res[1]["text"] += (f"\nNote: HWND {hwnd} is not in foreground; input with this shot_id focuses it first.")
    return res


def capture_screen(path: str | None = None, max_dim: int = 1280, region: list | None = None,
                   shot_id: str | None = None, include_grid: bool = False, grid_step: int = 0,
                   ocr: bool = False, ocr_region: list | None = None,
                   ocr_query: str | None = None) -> list:
    if region is not None:
        _validate_box4(region, "region")
    if ocr_region is not None:
        _validate_box4(ocr_region, "ocr_region")
    ensure_desktop_attached()
    if region is not None and shot_id:
        return _zoom_existing_shot(shot_id, region, path, max_dim, include_grid=include_grid, grid_step=grid_step,
                                   ocr=ocr, ocr_region=ocr_region, ocr_query=ocr_query)
    from PIL import ImageGrab

    img = ImageGrab.grab(all_screens=True)
    vx, vy, _, _ = _virtual_screen()
    if region is not None:
        crop_full, _, new_origin, _ = cu_helpers.crop_region_pil(img, region, (vx, vy), 1.0, max_dim)
        return _image_result(crop_full, path, "agy_zoom_scr", max_dim, new_origin,
                             include_grid=include_grid, grid_step=grid_step, ocr=ocr,
                             ocr_region=ocr_region, ocr_query=ocr_query)
    return _image_result(img, path, "agy_screen", max_dim, (vx, vy),
                         include_grid=include_grid, grid_step=grid_step, ocr=ocr,
                         ocr_region=ocr_region, ocr_query=ocr_query)


# ---------------------------------------------------------------- UI Automation tree
INTERACTIVE_TYPES = {"ButtonControl", "EditControl", "CheckBoxControl", "RadioButtonControl", "ComboBoxControl",
                     "ListItemControl", "MenuItemControl", "TabItemControl", "HyperlinkControl", "TreeItemControl",
                     "SliderControl", "SpinnerControl", "SplitButtonControl", "DocumentControl"}
# Unnamed elements still worth listing (inputs); unnamed list items / links are just noise.
UNNAMED_OK_TYPES = {"EditControl", "ComboBoxControl", "CheckBoxControl", "RadioButtonControl", "DocumentControl"}


def _walk_ui(root, max_depth: int, max_nodes: int, budget_s: float = 8.0):
    """Yield (depth, control, rect) depth-first using fast UIA CacheRequest, pruning offscreen subtrees."""
    return cu_helpers.walk_ui_cached(_auto(), root, int(max_depth), int(max_nodes), float(budget_s), True)


CHROMIUM_RENDER_CLASS = "Chrome_RenderWidgetHostHWND"
_WOKEN: set[int] = set()


def _wake_chromium_a11y(hwnd: int) -> bool:
    """Chromium only exposes web-page content to UIA after an accessibility client asks for it.
    Caches woken HWNDs and prunes closed ones so repeated observe/wait_for calls cost 0 ms."""
    _WOKEN.intersection_update({h for h in _WOKEN if u32.IsWindow(h)})
    found = []
    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(h, _):
        buf = ctypes.create_unicode_buffer(64)
        u32.GetClassNameW(h, buf, 64)
        if buf.value == CHROMIUM_RENDER_CLASS:
            found.append(h)
        return True

    h_int = int(hwnd)
    if h_int in _WOKEN:
        return True
    u32.EnumChildWindows(h_int, ENUMPROC(cb), 0)
    if not found:
        return False
    result = ctypes.c_size_t()
    for h in found:
        u32.SendMessageTimeoutW(h, 0x003D, 0, -4, 0x0002, 500, ctypes.byref(result))  # WM_GETOBJECT, OBJID_CLIENT
        u32.SendMessageTimeoutW(h, 0x003D, 0, -25, 0x0002, 500, ctypes.byref(result))  # UiaRootObjectId
    _WOKEN.add(h_int)
    time.sleep(0.5)  # first time: give Chromium a moment to build the accessibility tree
    return True


def _ui_root(h: int, scope: str = "window"):
    """Root control for a walk. For Chromium windows the page tree is woken up; scope='document'
    starts at the web page (DocumentControl) so the browser chrome does not use up depth/nodes."""
    if scope not in ("window", "document"):
        raise ValueError(f"scope must be 'window' or 'document', got {scope!r}")
    auto = _auto()
    if u32.IsIconic(_root(h)):  # minimized windows expose an all-offscreen tree: restore without stealing focus
        u32.ShowWindow(_root(h), 4)  # SW_SHOWNOACTIVATE
        time.sleep(0.3)
    root = None
    for attempt in range(3):  # UIA can throw transient COMErrors right after a window changes state
        try:
            root = auto.ControlFromHandle(h)
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(0.3)
    is_browser = _wake_chromium_a11y(h)
    if is_browser and scope == "document":
        page = _active_document(root, _window_text(_root(h)))
        if page is not None:
            return page, True
    return root, is_browser


def _active_document(root, window_title: str):
    """The web page of the tab being shown. Chromium also exposes every background tab as a DocumentControl,
    but those have a 0x0 rectangle; among the visible ones prefer the page whose name starts the window title
    ("Example Domain - Google Chrome")."""
    visible = []
    for _, c, (l, t, r, b) in _walk_ui(root, 14, 3000, 5.0):
        if c.ControlTypeName == "DocumentControl" and r > l and b > t and (c.AutomationId == "RootWebArea" or c.Name):
            if c.Name and window_title.startswith(c.Name):
                return c
            visible.append(c)
    return visible[0] if visible else None


def _resolve_hwnd(hwnd: int | None) -> int:
    ensure_desktop_attached()
    h = hwnd or u32.GetForegroundWindow()
    if not h:
        raise RuntimeError("No window to inspect")
    h = int(h)
    if not u32.IsWindow(h):
        raise RuntimeError(f"Window HWND {h} does not exist or is invalid")
    return h


def _norm(text: str | None) -> str:
    """Case-, accent- and whitespace-insensitive form, so 'Cho phép' matches 'cho phep'."""
    text = (text or "").replace("đ", "d").replace("Đ", "D")
    text = "".join(ch for ch in unicodedata.normalize("NFD", text) if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text).strip().lower()


def _norm_control_types(control_type: str | None) -> list[str]:
    if not control_type:
        return []
    return [
        w for w in (p.strip().lower().replace("control", "").strip() for p in str(control_type).split(","))
        if w
    ]


def _validate_uia_selector_fields(d: dict, *, require_target: bool = True,
                                  allow_auto_id_alias: bool = False,
                                  use_query: bool = False, prefix: str = "") -> None:
    name_key = "query" if use_query else "name"
    raw_name = d.get(name_key)
    if raw_name is not None and raw_name != "" and not _norm(str(raw_name)):
        raise ValueError(f"{prefix}{name_key} must not be whitespace-only")
    if not use_query:
        for ak in (("automation_id", "auto_id") if allow_auto_id_alias else ("automation_id",)):
            raw_aid = d.get(ak)
            if raw_aid is not None and raw_aid != "" and not str(raw_aid).strip():
                raise ValueError(f"{prefix}{ak} must not be whitespace-only")
    raw_ct = d.get("control_type")
    if raw_ct is not None and raw_ct != "" and not _norm_control_types(str(raw_ct)):
        raise ValueError(f"{prefix}control_type must name at least one UIA control type")
    if require_target and d.get("ref") is None:
        has_name = bool(raw_name and _norm(str(raw_name)))
        has_ct = bool(raw_ct and _norm_control_types(str(raw_ct)))
        has_aid = False
        if not use_query:
            aid_v = d.get("automation_id") if d.get("automation_id") is not None else (d.get("auto_id") if allow_auto_id_alias else None)
            has_aid = bool(aid_v and str(aid_v).strip())
        if not (has_name or has_aid or has_ct):
            if use_query:
                raise ValueError(f"{prefix}Provide query and/or control_type")
            raise ValueError(f"{prefix}Provide ref (from observe) or name / automation_id / control_type")


def _type_matches(c, control_type: str | None) -> bool:
    if control_type is None or control_type == "":
        return True
    wants = _norm_control_types(control_type)
    if not wants:
        return False
    c_norm = c.ControlTypeName.lower().replace("control", "").strip()
    return c_norm in wants


def _matches(c, name, automation_id, control_type) -> bool:
    if name is not None and name != "":
        qn = _norm(name)
        if not qn or qn not in _norm(c.Name):
            return False
    if automation_id is not None and automation_id != "":
        qa = str(automation_id).strip()
        if not qa or qa != (c.AutomationId or ""):
            return False
    return _type_matches(c, control_type)


# Multi-HWND numbered refs from recent observe / ui_tree (+ wait_for hits): retains last 4 observed HWNDs so
# inspecting a Save As dialog does not wipe the main window's refs, while re-observing a window retires its old refs.
MAX_REF_WINDOWS = 4
_REFS: dict = {"windows": collections.OrderedDict(), "index": {}, "next": 1}


def _ref_reset(h: int) -> None:
    h = int(h)
    old = _REFS["windows"].pop(h, None)
    if old:
        for k in old["items"]:
            _REFS["index"].pop(k, None)
    _REFS["windows"][h] = {"first": _REFS["next"], "items": {}}
    while len(_REFS["windows"]) > MAX_REF_WINDOWS:
        _, dropped = _REFS["windows"].popitem(last=False)
        for k in dropped["items"]:
            _REFS["index"].pop(k, None)


def _ref_add(h: int, c) -> int:
    h = int(h)
    if h not in _REFS["windows"]:
        _ref_reset(h)
    else:
        _REFS["windows"].move_to_end(h)
    n = _REFS["next"]
    _REFS["next"] = n + 1
    _REFS["windows"][h]["items"][n] = c
    _REFS["index"][n] = (h, c)
    return n


def _ref_num(ref) -> int:
    """12, '12' or '#12' -> 12: observe prints refs as #N and models often pass them back that way."""
    s = str(ref).strip().lstrip("#").strip()
    if not s.isdigit():
        raise ValueError(f"ref must be a number like 12 or '#12', got {ref!r}")
    return int(s)


def _ref_get(ref, hwnd: int | None):
    ref = _ref_num(ref)
    pair = _REFS["index"].get(ref)
    if pair is None:
        if _REFS["windows"]:
            latest_h = next(reversed(_REFS["windows"]))
            first = _REFS["windows"][latest_h]["first"]
            if 0 < ref < first:
                raise RuntimeError(f"ref #{ref} is from an older observe/ui_tree list; latest HWND {latest_h} "
                                   f"starts at #{first}. Use a number from the current list or observe again")
        raise RuntimeError(f"Unknown ref #{ref}: refs come from recent observe/ui_tree calls; call observe again")
    ref_h, c = pair
    if hwnd and _root(hwnd) != _root(ref_h):
        raise RuntimeError(f"ref #{ref} belongs to HWND {ref_h}, not {hwnd}; call observe on that window")
    return ref_h, c


def _short(text: str, limit: int) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "⏎")
    return text if len(text) <= limit else text[:limit] + f"…(+{len(text) - limit} chars)"


def _element_line(n: int, d: int, c, rect) -> str:
    l, t, r, b = rect
    name = (c.Name or "").replace("\n", " ")[:80]
    tags = []
    if not getattr(c, "IsEnabled", True):
        tags.append("disabled")
    is_pwd = _is_password(c)
    if is_pwd:
        tags.append("password")
    extra = ""
    try:
        ct = c.ControlTypeName
        if ct in ("EditControl", "ComboBoxControl") and not is_pwd:
            vp = c.GetValuePattern()
            if vp.IsReadOnly:
                tags.append("readonly")
            val = vp.Value
            if val and val != c.Name:
                extra = f" value='{_short(val, 120)}'"
        elif ct == "DocumentControl":  # editors and web pages: show the start of the text
            txt = c.GetTextPattern().DocumentRange.GetText(400)
            if txt and txt.strip():
                extra = f" text='{_short(txt.strip(), 200)}'"
        elif ct in ("CheckBoxControl", "ButtonControl", "MenuItemControl"):
            try:
                ts = c.GetTogglePattern().ToggleState
                extra = f" state={['off', 'on', 'mixed'][ts]}"
            except Exception:
                pass
        if ct in ("ListItemControl", "TabItemControl", "TreeItemControl", "RadioButtonControl"):
            try:
                if c.GetSelectionItemPattern().IsSelected:
                    tags.append("selected")
            except Exception:
                pass
        if ct in ("ComboBoxControl", "TreeItemControl", "MenuItemControl", "ButtonControl"):
            try:
                es = c.GetExpandCollapsePattern().ExpandCollapseState
                if es in (0, 1):
                    tags.append("collapsed" if es == 0 else "expanded")
            except Exception:
                pass
    except Exception:
        pass
    tag_s = (" [" + ",".join(tags) + "]") if tags else ""
    return (f"#{n} {'  ' * min(d, 6)}{c.ControlTypeName.replace('Control', '')} '{name}'"
            f"{f' [{c.AutomationId}]' if c.AutomationId else ''}{tag_s}{extra} "
            f"center={(l + r) // 2},{(t + b) // 2} rect=({l},{t},{max(0, r - l)},{max(0, b - t)})")


def ui_tree(hwnd: int | None = None, max_depth: int = 30, max_nodes: int = 3000, only_named: bool = True,
            query: str | None = None, control_type: str | None = None, scope: str = "window",
            max_lines: int = 150, interactive_only: bool = False, offset: int = 0,
            collect_boxes: list | None = None) -> str:
    if scope not in ("window", "document"):
        raise ValueError(f"scope must be 'window' or 'document', got {scope!r}")
    h = _resolve_hwnd(hwnd)
    root, is_browser = _ui_root(h, scope)
    _ref_reset(h)
    lines = [f"# Elements of HWND {h} ('{_safe_win_title(root.Name or '', _safe_hwnd_proc(h), max_len=60)}'), scope={scope}"
             f"{' [chromium a11y on]' if is_browser else ''}"
             f"{' [interactive only]' if interactive_only else ''}"
             f"{' [not foreground: input tools focus it when given hwnd/ref]' if not _is_foreground(h) else ''}. "
             f"Use #N as ref= in click_element / set_value."]
    shown = skipped = truncated = 0
    off_n = max(0, int(offset))
    candidates = []
    for d, c, rect in _walk_ui(root, int(max_depth), int(max_nodes), 10.0):
        l, t, r, b = rect
        if r - l <= 0 or b - t <= 0:
            continue
        aid = c.AutomationId or ""
        if aid.startswith("System.") and aid != "System.ItemNameDisplay":
            continue  # Explorer / file-dialog detail columns (date, type, size...): pure noise for the agent
        if interactive_only and c.ControlTypeName not in INTERACTIVE_TYPES:
            continue
        if query or control_type:
            if not _matches(c, query, None, control_type):
                if query and c.Name and c.ControlTypeName in INTERACTIVE_TYPES:
                    candidates.append(c.Name)
                continue
        elif only_named and not c.Name and not aid and c.ControlTypeName not in UNNAMED_OK_TYPES:
            continue
        if skipped < off_n:
            skipped += 1
            continue
        if shown >= max_lines:
            truncated += 1
            continue
        shown += 1
        ref_id = _ref_add(h, c)
        if collect_boxes is not None and (c.ControlTypeName in INTERACTIVE_TYPES or c.Name):
            collect_boxes.append((ref_id, rect))
        lines.append(_element_line(ref_id, d, c, rect))
    if truncated:
        lines.append(f"... {truncated} more hidden; pass offset={off_n + shown}, interactive_only=true, or query=/control_type=/scope='document'")
    if shown == 0:
        close = _close_names(query, candidates)
        lines.append("(no matching elements" + (f"; similar names: {close}" if close else "") +
                     ". Try another query, scope='window', interactive_only=false, or observe with include_screenshot=true)")
    return "\n".join(lines)


def _close_names(query: str | None, names: list[str]) -> list[str]:
    if not query or not names:
        return []
    by_norm = {}
    for n in names:
        by_norm.setdefault(_norm(n), n)
    hits = difflib.get_close_matches(_norm(query), list(by_norm), n=6, cutoff=0.45)
    return [by_norm[k][:60] for k in hits]


def _find_element(h: int, name, automation_id, control_type, index: int):
    """Walk the window and pick a match: exact name first, then prefix, then substring (tree order inside each)."""
    root, _ = _ui_root(h)
    exact, prefix, partial, names = [], [], [], []
    q = _norm(name)
    for _, c, (l, t, r, b) in _walk_ui(root, 45, 8000, 15.0):
        if r - l <= 0 or b - t <= 0:
            continue
        if not _matches(c, name, automation_id, control_type):
            if name and c.Name and c.ControlTypeName in INTERACTIVE_TYPES:
                names.append(c.Name)
            continue
        cn = _norm(c.Name)
        (exact if not q or cn == q else prefix if cn.startswith(q) else partial).append(c)
        if len(exact) > index:
            break
    matches = exact + prefix + partial
    if not matches:
        close = _close_names(name, names)
        raise RuntimeError("No matching UI element" + (f"; similar names: {close}" if close else "") +
                           " (scroll it into view, try scope='document' in observe, or use a screenshot shot_id)")
    if index >= len(matches):
        raise RuntimeError(f"Only {len(matches)} matches, index {index} out of range")
    return matches[index]


def _element_center(c) -> tuple[int, int]:
    r = c.BoundingRectangle
    if r.right - r.left <= 0 or r.bottom - r.top <= 0 or c.IsOffscreen:
        try:
            c.GetScrollItemPattern().ScrollIntoView()
            time.sleep(0.25)
            r = c.BoundingRectangle
        except Exception:
            pass
    if r.right - r.left <= 0 or r.bottom - r.top <= 0:
        raise RuntimeError(f"Element '{c.Name}' has no on-screen area (scroll it into view first)")
    return (r.left + r.right) // 2, (r.top + r.bottom) // 2


def _invoke_uia_patterns(c) -> str | None:
    """Try UIA Invoke -> Toggle -> SelectionItem -> ExpandCollapse in order without moving mouse/focus."""
    try:
        c.GetInvokePattern().Invoke()
        return "InvokePattern"
    except Exception:
        pass
    try:
        c.GetTogglePattern().Toggle()
        return "TogglePattern"
    except Exception:
        pass
    try:
        c.GetSelectionItemPattern().Select()
        return "SelectionItemPattern"
    except Exception:
        pass
    try:
        ec = c.GetExpandCollapsePattern()
        st = getattr(ec, "ExpandCollapseState", None)
        if st == 1:
            ec.Collapse()
        else:
            ec.Expand()
        return "ExpandCollapsePattern"
    except Exception:
        pass
    return None


def click_element(name: str | None = None, automation_id: str | None = None, control_type: str | None = None,
                  hwnd: int | None = None, index: int = 0, button: str = "left", double: bool = False,
                  ref: int | None = None, clicks: int = 1, invoke_only: bool = False) -> str:
    _validate_uia_selector_fields({"ref": ref, "name": name, "automation_id": automation_id, "control_type": control_type}, require_target=True)
    if ref is not None:
        h, c = _ref_get(ref, hwnd)
    elif name or automation_id or control_type:
        h = _resolve_hwnd(hwnd)
        c = _find_element(h, name, automation_id, control_type, int(index))
    else:
        raise ValueError("Provide ref (from observe) or name / automation_id / control_type")
    if invoke_only:
        pat = _invoke_uia_patterns(c)
        if pat:
            return f"Invoked '{c.Name}' ({c.ControlTypeName}) via UIA {pat} (invoke_only=true)"
        raise RuntimeError(
            f"Element '{c.Name}' ({c.ControlTypeName}) supports none of Invoke/Toggle/SelectionItem/ExpandCollapse UIA patterns (invoke_only=true)"
        )
    try:
        x, y = _element_center(c)
    except Exception as exc:
        if button == "left" and not double and int(clicks or 1) == 1:  # fall back to the accessibility default action
            pat = _invoke_uia_patterns(c)
            if pat:
                return f"Invoked '{c.Name}' ({c.ControlTypeName}) via UIA {pat} (element not clickable on screen: {exc})"
        raise RuntimeError(f"Element went stale or is hidden ({type(exc).__name__}: {exc}); call observe again")
    ensure_foreground(h)
    res = click_at(x, y, button, double, clicks)
    return f"{res} -> element '{c.Name}' ({c.ControlTypeName})"


def _class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    u32.GetClassNameW(int(hwnd), buf, 256)
    return buf.value


def set_value(value: str, ref: int | None = None, name: str | None = None, automation_id: str | None = None,
              control_type: str | None = None, hwnd: int | None = None, index: int = 0, method: str = "auto") -> str:
    """Replace a field's content: UIA ValuePattern (no focus needed) or click + select-all + type.
    Common dialogs (#32770) and Chromium web inputs ignore or fail React onChange on ValuePattern, so auto types there."""
    if method not in ("auto", "pattern", "keys"):
        raise ValueError("method must be auto, pattern or keys")
    _validate_uia_selector_fields({"ref": ref, "name": name, "automation_id": automation_id, "control_type": control_type}, require_target=True)
    if ref is not None:
        h, c = _ref_get(ref, hwnd)
    elif name or automation_id or control_type:
        h = _resolve_hwnd(hwnd)
        c = _find_element(h, name, automation_id, control_type or None, int(index))
    else:
        raise ValueError("Provide ref (from observe) or name / automation_id")
    root_cls = _class_name(_root(h))
    if method == "auto" and (root_cls == "#32770" or (root_cls == "Chrome_WidgetWin_1" and c.ControlTypeName == "EditControl")):
        method = "keys"
    if method in ("auto", "pattern"):
        try:
            vp = c.GetValuePattern()
            if not vp.IsReadOnly:
                vp.SetValue(value)
                if _is_password(c):
                    return f"Set value of '{c.Name}' ({c.ControlTypeName}) via UIA ({len(value)} chars, password field)"
                time.sleep(0.1)
                if vp.Value == value:
                    return f"Set value of '{c.Name}' ({c.ControlTypeName}) via UIA ({len(value)} chars)"
        except Exception as exc:
            if method == "pattern":
                raise RuntimeError(f"ValuePattern not available on '{c.Name}': {exc}")
    x, y = _element_center(c)
    ensure_foreground(h)
    click_at(x, y)
    _sleep(0.1)
    trigger_hotkey("ctrl+a")
    send_unicode_text(value)
    if _is_password(c):
        return f"Typed new value into '{c.Name}' ({c.ControlTypeName}) after select-all ({len(value)} chars, password field)"
    check = "not verifiable via UIA"
    deadline = time.time() + 2.0  # the app consumes queued key events asynchronously
    while time.time() < deadline:
        _sleep(0.1)
        try:
            now = c.GetValuePattern().Value
        except Exception:
            break
        if now == value:
            check = "verified"
            break
        check = f"field shows '{_short(now, 80)}'"
    return f"Typed new value into '{c.Name}' ({c.ControlTypeName}) after select-all ({len(value)} chars, {check})"


# ---------------------------------------------------------------- Launch apps
APP_ALIASES = {
    "notepad": "notepad.exe", "calc": "calc.exe", "calculator": "calc.exe", "may tinh": "calc.exe",
    "paint": "mspaint.exe", "mspaint": "mspaint.exe", "explorer": "explorer.exe", "file explorer": "explorer.exe",
    "cmd": "cmd.exe", "powershell": "powershell.exe", "terminal": "wt.exe", "task manager": "taskmgr.exe",
    "settings": "ms-settings:", "cai dat": "ms-settings:", "chrome": "chrome.exe", "edge": "msedge.exe",
    "word": "winword.exe", "excel": "excel.exe", "powerpoint": "powerpnt.exe", "outlook": "outlook.exe",
}


def _resolve_app_path(exe: str) -> str | None:
    """Resolve an executable name or path to an absolute binary path (direct, PATH, or Windows App Paths)."""
    cand = exe.strip().strip('"')
    if not cand:
        return None
    if os.path.exists(cand):
        return cand
    found = shutil.which(cand)
    if found:
        return found
    reg_name = cand if cand.lower().endswith(".exe") else cand + ".exe"
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{reg_name}") as k:
                val, _ = winreg.QueryValueEx(k, "")
                path = os.path.expandvars(str(val or "").strip().strip('"'))
                if path and os.path.exists(path):
                    return path
        except OSError:
            continue
    return None


def _app_path_registered(exe: str) -> bool:
    return _resolve_app_path(exe) is not None


def _split_win_args(args: str) -> list[str]:
    """Parse a Windows command-line argument string natively (supports quoted args & backslashes without cmd.exe)."""
    text = (args or "").strip()
    if not text:
        return []
    shell32 = ctypes.windll.shell32
    shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    k32.LocalFree.argtypes = [wintypes.HLOCAL]
    k32.LocalFree.restype = wintypes.HLOCAL
    argc = ctypes.c_int(0)
    # Prefix dummy argv[0] because CommandLineToArgvW applies special program-name quoting rules to argv[0].
    argv_ptr = shell32.CommandLineToArgvW("x " + text, ctypes.byref(argc))
    if not argv_ptr:
        raise ValueError("Could not parse command-line arguments")
    try:
        return [argv_ptr[i] for i in range(1, argc.value)]
    finally:
        k32.LocalFree(argv_ptr)


_START_APPS_CACHE = {"t": 0.0, "links": {}, "uwp": {}}


def _find_start_menu_item(query: str) -> tuple[str, str] | None:
    """Best Start-menu match for query: .lnk shortcuts first, then Store/UWP apps (cached 300s)."""
    q = _norm(query)
    now = time.time()
    if now - _START_APPS_CACHE["t"] > 300:
        roots = [Path(os.environ.get("ProgramData", "")) / r"Microsoft\Windows\Start Menu\Programs",
                 Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs"]
        links = {}
        for r in roots:
            for p in r.rglob("*.lnk") if r.is_dir() else []:
                links.setdefault(_norm(p.stem), str(p))
        apps = {}
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "Get-StartApps | ForEach-Object { $_.Name + \"`t\" + $_.AppID }"],
                                 capture_output=True, text=True, encoding="utf-8", timeout=15).stdout
            for line in out.splitlines():
                if "\t" in line:
                    nm, app_id = line.split("\t", 1)
                    apps.setdefault(_norm(nm), app_id.strip())
        except Exception:
            pass
        _START_APPS_CACHE.update(t=now, links=links, uwp=apps)
    links, apps = _START_APPS_CACHE["links"], _START_APPS_CACHE["uwp"]
    hit = next((k for k in links if k == q), None) or next((k for k in links if k.startswith(q)), None) \
        or next((k for k in links if q in k), None)
    if hit:
        return hit, links[hit]
    hit = next((k for k in apps if k == q), None) or next((k for k in apps if q in k), None)
    return (hit, rf"shell:AppsFolder\{apps[hit]}") if hit else None


_CONSOLE_LAUNCH_EXES = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "wsl.exe", "bash.exe",
    "python.exe", "py.exe", "node.exe",
}


def _popen_detached(cmd: list[str], *, force_gui: bool = False, _startupinfo=None):
    """Spawn a child process without leaking stdout/stderr into the MCP JSON-RPC pipe.
    Console hosts/scripts get CREATE_NEW_CONSOLE (interactive window, detached stdio);
    GUI apps get DEVNULL on stdin/stdout/stderr with no extra console window."""
    exe_low = os.path.basename(cmd[0] or "").lower()
    is_console = (not force_gui) and (
        exe_low in _CONSOLE_LAUNCH_EXES or exe_low.endswith((".bat", ".cmd"))
    )
    extra = {"startupinfo": _startupinfo} if _startupinfo is not None else {}
    if is_console:
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        return subprocess.Popen(cmd, shell=False, close_fds=True, creationflags=flags, **extra)
    return subprocess.Popen(
        cmd,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **extra,
    )


def launch_app(app: str, args: str = "", wait: float = 15.0) -> str:
    """Start an app by alias, exe name, full path, URI (ms-settings:...) or Start-menu name, then wait for its window."""
    target = APP_ALIASES.get(_norm(app), app.strip())
    if any(ch in target for ch in '&|<>^"\r\n\x00') or any(ch in (args or "") for ch in '\r\n\x00'):
        raise ValueError("app/args must not contain control characters or shell metacharacters in app name")
    before = {w["hwnd"] for w in enum_open_windows(True)}
    fg0 = int(u32.GetForegroundWindow() or 0)
    is_uri = re.match(r"^[a-z][a-z0-9+.-]+:(?![\\/])", target, re.I) is not None
    argv = _split_win_args(args)
    resolved_exe = None if is_uri else _resolve_app_path(target)
    if is_uri:
        if argv:
            raise ValueError("URI apps do not accept command-line args")
        how = target
        os.startfile(target)
    elif resolved_exe:
        how = target
        if resolved_exe.lower().endswith((".bat", ".cmd")) and any(ch in (args or "") for ch in "&|<>^"):
            raise ValueError("batch script (.bat/.cmd) args must not contain shell metacharacters (&|<>^)")
        if not argv and not resolved_exe.lower().endswith((".exe", ".com", ".bat", ".cmd")):
            os.startfile(resolved_exe)
        else:
            _popen_detached([resolved_exe, *argv])
    else:
        found = _find_start_menu_item(app)
        if not found:
            raise RuntimeError(f"Could not find an app called '{app}' (not an alias, exe on PATH, registered app, "
                               f"path, URI or Start-menu entry)")
        how = f"Start menu '{found[0]}'"
        if found[1].startswith("shell:"):
            _popen_detached(["explorer.exe", found[1]], force_gui=True)
        else:
            os.startfile(found[1])
    deadline = time.time() + max(1.0, min(float(wait), 60.0))
    while time.time() < deadline:
        _sleep(0.3)
        new = [w for w in enum_open_windows(False) if w["hwnd"] not in before]
        fg = int(u32.GetForegroundWindow() or 0)
        if new:
            # Prefer the new window that took the foreground (splash screens also show up as new windows).
            w = next((x for x in new if x["hwnd"] == fg), new[0])
            pres = _user_presence()
            kept_bg = False
            if w["hwnd"] != fg:  # focus-stealing prevention can leave the caller's window (e.g. Claude) in front
                if pres["user_busy"] or pres["fg_cat"] in ("CALLING", "PRIVATE_CHAT", "BANKING"):
                    kept_bg = True
                else:
                    try:
                        focus_window_by_hwnd(w["hwnd"])
                    except Exception:
                        pass
            if not kept_bg:
                _note_target(w["hwnd"])
            ready = _wait_ui_ready(w["hwnd"], max(1.0, deadline - time.time()))
            bg_note = " [kept background: user active]" if kept_bg else ""
            return (f"Launched '{app}' via {how} -> HWND {w['hwnd']} '{_safe_win_title(_window_text(w['hwnd']), _safe_hwnd_proc(w['hwnd']), max_len=70)}' "
                    f"({_process_name(w['hwnd'])}){bg_note}{'' if ready else ' - UI still loading: wait_for an element'}")
        if fg and fg != fg0:  # single-instance apps (Notepad tabs, Chrome) reuse a window
            _note_target(fg)
            return f"Launched '{app}' via {how} -> foreground HWND {fg} '{_safe_win_title(_window_text(fg), _safe_hwnd_proc(fg), max_len=70)}' (existing window)"
    return f"Launched '{app}' via {how}; no new window within {wait}s (it may still be loading: use list_windows)"


def _wait_ui_ready(h: int, timeout: float = 6.0) -> bool:
    """A new window exists before its content does (UWP frames, Electron, splash screens): wait until it
    exposes a few interactive elements so the next observe/click sees the real UI."""
    end = time.time() + min(timeout, 8.0)
    while time.time() < end:
        try:
            root, _ = _ui_root(h)
            n = sum(1 for _, c, _ in _walk_ui(root, 25, 600, 1.5) if c.ControlTypeName in INTERACTIVE_TYPES)
            if n >= 3:
                return True
        except Exception:
            pass
        _sleep(0.4)
    return False


# ---------------------------------------------------------------- What an action changed
def _window_snapshot() -> tuple[int, dict]:
    # Minimized windows count too, so restoring one is not reported as a "new window".
    snap = {}
    for w in enum_open_windows(True):
        h = w["hwnd"]
        proc = w.get("process") or _safe_hwnd_proc(h)
        cat = w.get("category") if w.get("category") is not None else cu_helpers.classify_desktop_window(proc, w.get("title", ""))
        snap[h] = {**w, "process": proc, "category": cat}
    return int(u32.GetForegroundWindow() or 0), snap


def _describe_change(before: tuple[int, dict], max_wait: float = 1.0) -> str:
    """One line telling the agent which windows appeared/closed and what is in front now, so it does not
    need a list_windows round trip after every click or hotkey. Polls up to max_wait (dialogs often take
    ~1 s to appear) and returns as soon as something changed."""
    fg0, wins0 = before
    deadline = time.time() + max_wait
    while True:
        time.sleep(0.15)
        fg1, wins1 = _window_snapshot()
        if fg1 != fg0 or set(wins1) != set(wins0) or time.time() >= deadline:
            break
    if fg1 != fg0 or set(wins1) != set(wins0):
        time.sleep(0.2)  # let the new window finish creating its title/children before describing it
        fg1, wins1 = _window_snapshot()
    notes = []
    new = [w for h, w in wins1.items() if h not in wins0]
    gone = [w for h, w in wins0.items() if h not in wins1]
    if new:
        notes.append("new window: " + "; ".join(
            f"HWND {w['hwnd']} '{_safe_win_title(w.get('title', ''), w.get('process') or _safe_hwnd_proc(w.get('hwnd')), w.get('category'), max_len=50)}' [{w['class_name']}]"
            for w in new[:3]
        ))
    if gone:
        notes.append("closed: " + "; ".join(
            f"HWND {w['hwnd']} '{_safe_win_title(w.get('title', ''), w.get('process') or _safe_hwnd_proc(w.get('hwnd')), w.get('category'), max_len=40)}'"
            for w in gone[:3]
        ))
    if fg1 != fg0 and fg1 and not any(w["hwnd"] == fg1 for w in new):
        fg1_w = wins1.get(fg1)
        if fg1_w is not None:
            fg1_ttl = _safe_win_title(fg1_w.get("title", ""), fg1_w.get("process") or _safe_hwnd_proc(fg1), fg1_w.get("category"), max_len=50)
            fg1_cls = fg1_w.get("class_name") or _class_name(fg1)
        else:
            fg1_proc = _safe_hwnd_proc(fg1)
            fg1_ttl = _safe_win_title(_window_text(fg1), fg1_proc, max_len=50)
            fg1_cls = _class_name(fg1)
        notes.append(f"foreground now HWND {fg1} '{fg1_ttl}' [{fg1_cls}]")
    return ("\n-> " + " | ".join(notes)) if notes else ""


def wait_for(query: str | None = None, hwnd: int | None = None, control_type: str | None = None,
             timeout: float = 10.0, gone: bool = False, scope: str = "window") -> str:
    """Poll the window until an element matching query/control_type appears (or disappears with gone=true)."""
    if scope not in ("window", "document"):
        raise ValueError(f"scope must be 'window' or 'document', got {scope!r}")
    _validate_uia_selector_fields({"query": query, "control_type": control_type}, require_target=True, use_query=True)
    h = _resolve_hwnd(hwnd)
    deadline = time.time() + max(0.5, min(float(timeout), 60.0))
    while True:
        found = None
        root, _ = _ui_root(h, scope)
        for d, c, rect in _walk_ui(root, 40, 4000, 4.0):
            if rect[2] - rect[0] > 0 and rect[3] - rect[1] > 0 and _matches(c, query, None, control_type):
                found = (d, c, rect)
                break
        if gone and not found:
            return f"'{query or control_type}' is gone from HWND {h}"
        if found and not gone:
            d, c, rect = found
            return "Found: " + _element_line(_ref_add(h, c), 0, c, rect)
        if time.time() >= deadline:
            state = "still present" if gone else "not found"
            raise TimeoutError(f"'{query or control_type}' {state} in HWND {h} after {timeout}s")
        _sleep(0.5)


TEXT_TYPES = {"TextControl", "HyperlinkControl", "HeaderControl", "ListItemControl", "ButtonControl",
              "EditControl", "DataItemControl", "TreeItemControl", "MenuItemControl"}


def read_text(hwnd: int | None = None, ref: int | None = None, start: int = 0, max_chars: int = 6000) -> str:
    """Full text of a web page, editor or any element: UIA TextPattern when available, otherwise the names of
    text-bearing elements in reading order. Replaces screenshots for reading."""
    if ref is not None:
        h, c = _ref_get(ref, hwnd)
    else:
        h = _resolve_hwnd(hwnd)
        root, _ = _ui_root(h, "document")
        c = root
        if c.ControlTypeName != "DocumentControl":
            doc = next((x for _, x, _ in _walk_ui(root, 25, 2500, 4.0) if x.ControlTypeName == "DocumentControl"), None)
            c = doc or root
    text, how = "", "text pattern"
    try:
        text = c.GetTextPattern().DocumentRange.GetText(-1) or ""
    except Exception:
        pass
    if not text.strip():
        how = "element names"
        parts, last = [], None
        for _, x, _ in _walk_ui(c, 60, 12000, 8.0):
            nm = (x.Name or "").strip()
            line = nm
            ct = x.ControlTypeName
            if ct in ("EditControl", "ComboBoxControl") and not _is_password(x):
                try:
                    val = (x.GetValuePattern().Value or "").strip()
                    if val and val != nm:
                        line = f"{nm}: {val}" if nm else val
                except Exception:
                    pass
            elif ct == "CheckBoxControl":
                try:
                    st = ['off', 'on', 'mixed'][x.GetTogglePattern().ToggleState]
                    line = f"{nm} [{st}]" if nm else f"[{st}]"
                except Exception:
                    pass
            if line and ct in TEXT_TYPES and line != last:
                parts.append(line)
                last = line
        text = "\n".join(parts)
    text = re.sub(r"\n\s*\n+", "\n\n", text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    start = max(0, int(start))
    chunk = text[start:start + int(max_chars)]
    more = len(text) - (start + len(chunk))
    head = (f"# Text of '{(c.Name or '')[:60]}' ({c.ControlTypeName.replace('Control', '')}, HWND {h}) via {how}: "
            f"{len(text)} chars, showing {start}..{start + len(chunk)}")
    tail = f"\n... {more} more chars: call read_text again with start={start + len(chunk)}" if more > 0 else ""
    return f"{head}\n{chunk}{tail}"


def _window_dpi(hwnd: int) -> int:
    try:
        if hasattr(u32, "GetDpiForWindow"):
            u32.GetDpiForWindow.argtypes = [wintypes.HWND]
            u32.GetDpiForWindow.restype = wintypes.UINT
            dpi = int(u32.GetDpiForWindow(int(hwnd)) or 0)
            if dpi > 0:
                return dpi
    except Exception:
        pass
    try:
        hdc = u32.GetDC(0)
        if hdc:
            try:
                return int(gdi32.GetDeviceCaps(hdc, 88) or 96)
            finally:
                u32.ReleaseDC(0, hdc)
    except Exception:
        pass
    return 96


def observe(hwnd: int | None = None, query: str | None = None, control_type: str | None = None,
            scope: str = "window", max_lines: int = 120, include_screenshot: bool = False,
            max_dim: int = 1000, interactive_only: bool = False, offset: int = 0,
            include_som: bool = False, include_grid: bool = False, grid_step: int = 0) -> list:
    """One call to look at a window: numbered element list (+ optional screenshot/SoM/grid with shot_id)."""
    if scope not in ("window", "document"):
        raise ValueError(f"scope must be 'window' or 'document', got {scope!r}")
    h = _resolve_hwnd(hwnd)
    fg = get_foreground_window_info()
    dpi = _window_dpi(_root(h))
    header = f"Foreground: HWND {fg.get('hwnd')} '{fg.get('title', '')[:60]}' | dpi={dpi}\n"
    if not _SELF_ELEVATED and cu_helpers.is_window_elevated(_root(h), u32, k32):
        header += "[WARNING: Target window runs as Administrator (UIPI blocks non-admin input; run Antigravity as Administrator)]\n"
    boxes = [] if (include_screenshot and include_som) else None
    text = header + ui_tree(
        h, query=query, control_type=control_type, scope=scope, max_lines=int(max_lines),
        interactive_only=bool(interactive_only), offset=int(offset), collect_boxes=boxes,
    )
    blocks = [{"type": "text", "text": text}]
    if include_screenshot:
        rh = _root(h)
        img, origin = _capture_window_pil(rh)
        auto_grid = bool(include_som and not boxes)
        eff_grid = bool(include_grid or auto_grid)
        blocks += _image_result(img, None, f"agy_win_{rh}", int(max_dim), origin, rh, som_boxes=boxes,
                                include_grid=eff_grid, grid_step=int(grid_step),
                                grid_note="auto: 0 UIA elements" if (auto_grid and not include_grid) else "")
    return blocks


# ---------------------------------------------------------------- Browser via keyboard
def _browser_target(hwnd: int | None) -> int:
    target = hwnd or find_chrome_window()
    if not target:
        raise RuntimeError("No Chrome/Edge window is open: launch_app('chrome') (or 'edge') first, then retry with its hwnd")
    ensure_foreground(target)
    return _root(target)


def _type_url(url: str) -> None:
    """Type the URL into the focused omnibox without touching the clipboard. While typing, the omnibox may append
    a selected inline-autocomplete suffix (example.com -> example.com/old-page); Delete removes it before Enter."""
    trigger_hotkey("ctrl+a")
    send_unicode_text(url)
    _sleep(0.25)
    trigger_hotkey("delete")
    trigger_hotkey("enter")


def _focus_address_bar() -> None:
    """Ctrl+L can be swallowed by chrome-extension:// pages; verify the omnibox (Edit) really has focus."""
    auto = _auto()
    for combo in ("ctrl+l", "alt+d", "f6"):
        trigger_hotkey(combo)
        _sleep(0.12)
        try:
            if auto.GetFocusedControl().ControlTypeName == "EditControl":
                return
        except Exception:
            pass
    raise RuntimeError("Could not focus the browser address bar (tried ctrl+l, alt+d, f6). The window may be the "
                       "profile picker ('Who's using Chrome?') or a dialog: observe it and handle that first")


def browser_open_tab(url: str | None = None, hwnd: int | None = None, *, force: bool = False) -> str:
    force = _as_bool(force, False)
    full_u = None
    if url is not None and url != "":
        full_u = _preflight_nav_url(url, tool_label="browser_open_tab", mode="chrome", check_protected=True, force=force)
    _browser_target(hwnd)
    trigger_hotkey("ctrl+t")
    _sleep(0.2)
    if full_u is not None:
        _focus_address_bar()
        _type_url(full_u)
        return f"Opened new tab and navigated to {_redact_dest_url_for_diag(full_u)}"
    return "Opened new tab"


def browser_navigate(url: str, hwnd: int | None = None, *, force: bool = False) -> str:
    force = _as_bool(force, False)
    full_u = _preflight_nav_url(url, tool_label="browser_navigate", mode="chrome", check_protected=True, force=force)
    _browser_target(hwnd)
    _focus_address_bar()
    _type_url(full_u)
    return f"Navigated active tab to {_redact_dest_url_for_diag(full_u)}"


_ORIG_BROWSER_OPEN_TAB = browser_open_tab
_ORIG_BROWSER_NAVIGATE = browser_navigate


def browser_close_tab(hwnd: int | None = None) -> str:
    _browser_target(hwnd)
    trigger_hotkey("ctrl+w")
    return "Closed active tab"


# ---------------------------------------------------------------- CDP (persistent connection)
# Playwright's sync API is bound to the thread that started it, so all CDP work runs on one worker thread and
# the stdio loop waits with a time limit. A worker that hangs (never-settling evaluate, frozen tab) is abandoned
# together with its connection; the next call starts a fresh one.
_CDP_STATE = threading.local()  # .pw / .browser of the worker thread
_CDP_JOBS = None  # queue.Queue of the live worker
CDP_CALL_TIMEOUT = 60.0  # seconds, plus the caller's timeout_ms


def _cdp_worker(jobs) -> None:
    while True:
        fn, kw, box, done = jobs.get()
        try:
            _CDP_STATE.last_filled_password = False
            box["ok"] = fn(**kw)
            box["cdp_pwd"] = bool(getattr(_CDP_STATE, "last_filled_password", False))
        except BaseException as exc:  # noqa: BLE001 - handed back to the caller
            box["cdp_pwd"] = bool(getattr(_CDP_STATE, "last_filled_password", False))
            box["err"] = exc
        done.set()


def _cdp_call(fn, limit: float, **kw):
    global _CDP_JOBS
    if _CDP_JOBS is None:
        _CDP_JOBS = queue.Queue()
        threading.Thread(target=_cdp_worker, args=(_CDP_JOBS,), name="agy-cdp", daemon=True).start()
    box, done = {}, threading.Event()
    _CDP_JOBS.put((fn, kw, box, done))
    deadline = time.time() + limit
    while not done.wait(0.2):
        if check_abort() or time.time() >= deadline:
            _CDP_JOBS = None  # abandon the stuck worker (daemon thread) and its Playwright connection
            if check_abort():
                raise AbortedError("Aborted by user (ESC). Call start_overlay to begin a new session.")
            raise TimeoutError(f"CDP call did not finish within {limit:.0f}s (a page is busy or a promise never "
                               f"settled); the connection was reset. Pass tab_index to skip probing other tabs.")
    _MACRO["_cdp_last_pwd"] = bool(box.get("cdp_pwd", False))
    if "err" in box:
        raise box["err"]
    return box["ok"]


def _port_open() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", CDP_PORT), 0.3):
            return True
    except OSError:
        return False


def _launch_chrome() -> None:
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", ""), r"Google\Chrome\Application\chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), r"Google\Chrome\Application\chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
    ]
    exe = next((p for p in candidates if p and os.path.exists(p)), None)
    if not exe:
        raise RuntimeError(f"Chrome debug port {CDP_PORT} is closed and chrome.exe was not found")
    _popen_detached([exe, f"--remote-debugging-port={CDP_PORT}", f"--user-data-dir={CHROME_PROFILE}"], force_gui=True)
    for _ in range(50):
        if _port_open():
            return
        time.sleep(0.2)
    raise RuntimeError("Chrome started but the CDP port is not reachable")


def _cdp_connect(auto_launch: bool = False):
    st = _CDP_STATE
    if getattr(st, "browser", None) is not None:
        try:
            if st.browser.is_connected():
                return st.browser
        except Exception:
            pass
        st.browser = None
    if not _port_open():
        if not auto_launch:
            raise RuntimeError(
                f"CDP port {CDP_PORT} is closed: the user's normal Chrome does not expose DevTools "
                f"(Chrome 136+ also refuses remote debugging on the default profile). Do NOT screenshot-loop: "
                f"use ui_tree(hwnd, query=..., scope='document') / click_element(hwnd=..., name=...) / "
                f"browser_navigate(url, hwnd) on the existing Chrome window. Pass auto_launch=true only if a "
                f"separate Chrome window with its own profile ({CHROME_PROFILE}) is acceptable.")
        _launch_chrome()
    from playwright.sync_api import sync_playwright
    if getattr(st, "pw", None) is None:
        st.pw = sync_playwright().start()
    st.browser = st.pw.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP_PORT}", timeout=15000)
    return st.browser


def _cdp_context(auto_launch: bool = False):
    b = _cdp_connect(auto_launch)
    return b.contexts[0] if b.contexts else b.new_context()


def _cdp_pick_page(tab_index: int | None, new_tab: bool, auto_launch: bool = False):
    ctx = _cdp_context(auto_launch)
    if new_tab:
        _CDP_STATE.mutated = True
        return ctx.new_page()
    pages = ctx.pages
    if not pages:
        _CDP_STATE.mutated = True
        return ctx.new_page()
    if tab_index is not None:
        if not 0 <= tab_index < len(pages):
            raise RuntimeError(f"tab_index {tab_index} out of range (0..{len(pages) - 1})")
        return pages[tab_index]
    for p in pages:  # the tab the user actually sees
        try:
            if p.evaluate("document.visibilityState") == "visible":
                return p
        except Exception:
            continue
    return pages[-1]


def cdp_list_tabs(auto_launch: bool = False) -> list[dict]:
    return _cdp_call(_cdp_list_tabs, CDP_CALL_TIMEOUT, auto_launch=auto_launch)


def _cdp_list_tabs(auto_launch: bool = False) -> list[dict]:
    pages = _cdp_context(auto_launch).pages
    out = []
    for i, p in enumerate(pages):
        cur_u = p.url if isinstance(getattr(p, "url", None), str) else ""
        raw_ttl = ""
        stabilized = False
        saw_high_prot = (_tab_effective_protected_cat(cur_u, "") in ("CALLING", "BANKING"))
        for _ in range(6):
            try:
                ttl_try = str(p.title() or "")
            except Exception:
                ttl_try = ""
            post_u = p.url if isinstance(getattr(p, "url", None), str) else ""
            if (
                _tab_effective_protected_cat(cur_u, ttl_try) in ("CALLING", "BANKING")
                or _tab_effective_protected_cat(post_u, ttl_try) in ("CALLING", "BANKING")
            ):
                saw_high_prot = True
            if post_u == cur_u:
                raw_ttl = ttl_try
                stabilized = True
                break
            cur_u = post_u
        raw_u = cur_u
        if not stabilized:
            raw_ttl = ""
        eff_cat = _tab_effective_protected_cat(raw_u, raw_ttl)
        title = "" if (eff_cat in ("CALLING", "BANKING") or saw_high_prot or not stabilized) else _sanitize_display_title(raw_ttl, raw_u, eff_cat)
        url_val = _redact_tab_url_with_cat(raw_u, eff_cat) if isinstance(getattr(p, "url", None), str) else getattr(p, "url", "")
        out.append({"index": i, "title": title, "url": url_val})
    return out


# Console messages and network responses of every tab cdp_action has touched, recorded from that first call on
# (to see a page's own load requests, pass url in the same call). Kept per page, newest last, bounded.
LOG_STATIC_TYPES = {"image", "font", "stylesheet", "media", "manifest", "other"}


class _ProtLogStr(str):
    _agy_prot = True


def _is_comms_candidate_url(url: str) -> bool:
    if not url or cu_helpers.is_local_or_test_url(url):
        return False
    _, host, raw_path = cu_helpers.canonicalize_url_for_classify(url)
    if not host:
        return False
    path = (raw_path or "").lower()
    if cu_helpers._host_is(host, "facebook.com") and path.startswith(("/messages", "/groupcall", "/call", "/e2ee")):
        return True
    return any(cu_helpers._host_is(host, d) for d in cu_helpers._COMMS_HOSTS)


def _watch_page(page) -> None:
    if getattr(page, "_agy_logs", None) is not None:
        return
    logs = {"console": collections.deque(maxlen=300), "network": collections.deque(maxlen=500)}
    page._agy_logs = logs

    def _is_evt_prot(src_u: str = "", *, probe_title: bool = True) -> bool:
        pg_u = page.url if isinstance(getattr(page, "url", None), str) else ""
        if _cdp_classify_pair(pg_u, "") in ("CALLING", "BANKING", "AUTH"):
            return True
        if src_u and _cdp_classify_pair(src_u, "") in ("CALLING", "BANKING", "AUTH"):
            return True
        if probe_title and not cu_helpers.is_local_or_test_url(pg_u):
            try:
                pg_ttl = str(page.title() or "")
            except Exception:
                return True
            if _tab_effective_protected_cat(pg_u, pg_ttl) in ("CALLING", "BANKING", "AUTH"):
                return True
        return False

    def on_console(msg):
        try:
            loc = msg.location or {}
            raw_u = loc.get("url") or ""
            if raw_u:
                cat_u = _url_has_protected_chunk(raw_u)
                if cat_u in ("CALLING", "BANKING"):
                    u_lbl = _safe_url_origin_label(raw_u) or "<redacted>"
                else:
                    red_u = _redact_dest_url_for_diag(raw_u)
                    u_lbl = red_u.rstrip("/").rsplit("/", 1)[-1] or red_u
                where = f" ({u_lbl[:60]}:{loc.get('lineNumber', '')})"
            else:
                where = ""
            entry = f"[{msg.type}] {_redact_inline_urls(str(msg.text or ''))[:500]}{where}"
            logs["console"].append(_ProtLogStr(entry) if _is_evt_prot(raw_u, probe_title=True) else entry)
        except Exception:
            pass

    def on_pageerror(err):
        entry = f"[pageerror] {_redact_inline_urls(str(err))[:500]}"
        logs["console"].append(_ProtLogStr(entry) if _is_evt_prot("", probe_title=True) else entry)

    def on_response(resp):
        try:
            req = resp.request
            raw_req_u = str(req.url or "")
            safe_u = _redact_dest_url_for_diag(raw_req_u)[:300]
            entry = f"{resp.status} {req.method} {req.resource_type} {safe_u}"
            logs["network"].append((req.resource_type, _ProtLogStr(entry) if _is_evt_prot(raw_req_u) else entry))
        except Exception:
            pass

    def on_failed(req):
        try:
            raw_req_u = str(req.url or "")
            safe_f = _redact_inline_urls(str(req.failure or ""))[:80]
            safe_u = _redact_dest_url_for_diag(raw_req_u)[:300]
            entry = f"FAILED({safe_f}) {req.method} {req.resource_type} {safe_u}"
            logs["network"].append((req.resource_type, _ProtLogStr(entry) if _is_evt_prot(raw_req_u) else entry))
        except Exception:
            pass

    page.on("console", on_console)
    page.on("pageerror", on_pageerror)
    page.on("response", on_response)
    page.on("requestfailed", on_failed)


def _read_logs(page, kw: dict, *, console_b: bool | None = None, network_b: bool | None = None,
               all_res_b: bool | None = None, clear_logs_b: bool | None = None,
               force_b: bool | None = None) -> dict:
    console_b = _as_bool(kw.get("console"), False) if console_b is None else console_b
    network_b = _as_bool(kw.get("network"), False) if network_b is None else network_b
    all_res_b = _as_bool(kw.get("all_resources"), False) if all_res_b is None else all_res_b
    clear_logs_b = _as_bool(kw.get("clear_logs"), False) if clear_logs_b is None else clear_logs_b
    eff_force = _as_bool(kw.get("force"), False) if force_b is None else bool(force_b)
    _cdp_guard_page(
        page, force=eff_force, is_new_tab=False, post_nav=True,
        has_write=bool(clear_logs_b), reads_logs=bool(console_b or network_b),
    )
    page.wait_for_timeout(300)  # let Playwright dispatch events that are still queued
    _cdp_guard_page(
        page, force=eff_force, is_new_tab=False, post_nav=True,
        has_write=bool(clear_logs_b), reads_logs=bool(console_b or network_b),
    )
    logs = page._agy_logs
    flt = str(kw.get("log_filter") or "").lower()
    limit = max(1, min(int(kw.get("log_limit") or 40), 200))
    out = {}
    if console_b:
        rows = [str(r) for r in logs["console"] if (eff_force or not getattr(r, "_agy_prot", False)) and flt in r.lower()]
        out["console"] = rows[-limit:]
        out["console_total"] = len(rows)
    if network_b:
        rows = [
            str(r) for t, r in logs["network"]
            if (eff_force or not getattr(r, "_agy_prot", False))
            and flt in r.lower()
            and (flt or all_res_b or t not in LOG_STATIC_TYPES)
        ]
        out["network"] = rows[-limit:]
        out["network_total"] = len(rows)
    if clear_logs_b:
        _CDP_STATE.mutated = True
        logs["console"].clear()
        logs["network"].clear()
    return out


def _cdp_parse_bools(kw: dict) -> tuple[bool, bool, bool, bool, bool, bool, bool, bool]:
    return (
        _as_bool(kw.get("new_tab"), False),
        _as_bool(kw.get("auto_launch"), False),
        _as_bool(kw.get("activate"), False),
        _as_bool(kw.get("read_text"), False),
        _as_bool(kw.get("console"), False),
        _as_bool(kw.get("network"), False),
        _as_bool(kw.get("all_resources"), False),
        _as_bool(kw.get("clear_logs"), False),
    )


def _cdp_classify_pair(cur_u: str, cur_ttl: str) -> str | None:
    cat_cur = cu_helpers.classify_browser_tab(cur_u, cur_ttl)
    if cat_cur is None and cur_u and not cu_helpers.is_local_or_test_url(cur_u):
        cat_cur = _url_has_protected_chunk(cur_u) or _probe_protected_dest_url(cur_u)[0]
    return cat_cur


def _cdp_raise_for_cat(page, cur_u: str, cat_cur: str | None, *, has_write: bool, reads_logs: bool) -> None:
    if not cat_cur:
        return
    try:
        idx_lbl = f"tab_index={page.context.pages.index(page)}"
    except Exception:
        idx_lbl = "tab"
    orig_lbl = _safe_url_origin_label(cur_u)
    tab_lbl = f"[{idx_lbl} {orig_lbl}]" if orig_lbl else f"[{idx_lbl}]"
    if cat_cur == "CALLING":
        raise PermissionError(
            f"[CALLING:BLOCKED] CDP {tab_lbl} is an active call/meeting. Do NOT touch or disrupt it "
            f"(ask user before passing force=true)."
        )
    if cat_cur == "BANKING":
        raise PermissionError(
            f"[BANKING:BLOCKED] CDP {tab_lbl} is a banking/payment/password page. Paused for user confirmation "
            f"(force=true to override)."
        )
    if cat_cur == "AUTH" and (has_write or reads_logs):
        raise PermissionError(
            f"[AUTH:BLOCKED] Login/2FA CDP {tab_lbl} paused. Ask user or pass force=true to capture/interact."
        )
    if cat_cur == "PRIVATE_CHAT" and has_write:
        raise PermissionError(
            f"[PRIVATE_CHAT:PAUSE] Writing/navigating inside private chat CDP {tab_lbl} is paused until user confirms (force=true)."
        )
    if cat_cur == "EMAIL" and has_write:
        raise PermissionError(
            f"[EMAIL:CONFIRM] Modifying/navigating email CDP {tab_lbl} requires user confirmation (pass force=true after asking)."
        )


def _cdp_guard_page(
    page,
    *,
    force: bool = False,
    is_new_tab: bool = False,
    post_nav: bool = False,
    has_write: bool = False,
    reads_logs: bool = False,
    propagate_title_exc: bool = False,
) -> tuple[str, str]:
    if page is None:
        return ("", "")
    do_enforce = not _as_bool(force, False)
    cur_u = page.url if isinstance(getattr(page, "url", None), str) else ""
    if do_enforce:
        cat_pre = _cdp_classify_pair(cur_u, "")
        if cat_pre in ("CALLING", "BANKING"):
            _cdp_raise_for_cat(page, cur_u, cat_pre, has_write=has_write, reads_logs=reads_logs)
    cur_ttl = ""
    stabilized = False
    title_exc_retries = 0
    deferred_pairs: list[tuple[str, str]] = []
    for _ in range(8):
        try:
            cur_ttl = str(page.title() or "")
        except Exception:
            post_exc_u = page.url if isinstance(getattr(page, "url", None), str) else ""
            if do_enforce:
                for u_chk in (post_exc_u, cur_u):
                    cat_exc = _cdp_classify_pair(u_chk, "")
                    if cat_exc in ("CALLING", "BANKING"):
                        _cdp_raise_for_cat(page, u_chk, cat_exc, has_write=has_write, reads_logs=reads_logs)
                    elif cat_exc:
                        deferred_pairs.append((u_chk, cat_exc))
            if post_exc_u != cur_u:
                cur_u = post_exc_u
                cur_ttl = ""
                continue
            if not cu_helpers.is_local_or_test_url(cur_u):
                title_exc_retries += 1
                if title_exc_retries <= 2:
                    cur_ttl = ""
                    continue
                if do_enforce:
                    for u_def, cat_def in deferred_pairs:
                        if cat_def in ("CALLING", "BANKING"):
                            _cdp_raise_for_cat(page, u_def, cat_def, has_write=has_write, reads_logs=reads_logs)
                    _cdp_raise_for_cat(page, cur_u, "CALLING", has_write=has_write, reads_logs=reads_logs)
            if do_enforce:
                for u_def, cat_def in deferred_pairs:
                    _cdp_raise_for_cat(page, u_def, cat_def, has_write=has_write, reads_logs=reads_logs)
            if propagate_title_exc:
                raise
            cur_ttl = ""
            stabilized = True
            break
        post_u = page.url if isinstance(getattr(page, "url", None), str) else ""
        if do_enforce:
            for u_chk in (cur_u, post_u):
                cat_chk = _cdp_classify_pair(u_chk, cur_ttl)
                if cat_chk in ("CALLING", "BANKING"):
                    _cdp_raise_for_cat(page, u_chk, cat_chk, has_write=has_write, reads_logs=reads_logs)
                elif cat_chk:
                    deferred_pairs.append((u_chk, cat_chk))
        if post_u == cur_u:
            stabilized = True
            break
        cur_u = post_u
    if do_enforce:
        if not stabilized:
            if _is_comms_candidate_url(cur_u):
                _cdp_raise_for_cat(page, cur_u, "CALLING", has_write=has_write, reads_logs=reads_logs)
            for u_def, cat_def in deferred_pairs:
                _cdp_raise_for_cat(page, u_def, cat_def, has_write=has_write, reads_logs=reads_logs)
            raise RuntimeError("CDP tab URL did not stabilize across guard checks; retry after navigation settles.")
        cat_fin = _cdp_classify_pair(cur_u, cur_ttl)
        _cdp_raise_for_cat(page, cur_u, cat_fin, has_write=has_write, reads_logs=reads_logs)
        for u_def, cat_def in deferred_pairs:
            _cdp_raise_for_cat(page, u_def, cat_def, has_write=has_write, reads_logs=reads_logs)
    return (cur_u, cur_ttl)


def _cdp_run(**kw) -> dict:
    _CDP_STATE.last_filled_password = False
    _CDP_STATE.mutated = False
    new_tab_b, auto_launch_b, activate_b, read_text_b, console_b, network_b, all_res_b, clear_logs_b = _cdp_parse_bools(kw)
    cdp_force = _as_bool(kw.get("force"), False)
    cdp_url = None
    if kw.get("url") is not None and kw.get("url") != "":
        cdp_url = _preflight_nav_url(kw["url"], tool_label="cdp_action", mode="app",
                                     check_protected=True, force=cdp_force)
    cdp_has_write = bool(
        activate_b
        or cdp_url is not None
        or kw.get("click_selector")
        or (kw.get("fill_selector") and kw.get("fill_text") is not None)
        or kw.get("press_key")
        or kw.get("evaluate")
        or clear_logs_b
    )
    cdp_reads_logs = bool(console_b or network_b)
    if new_tab_b:
        _CDP_STATE.mutated = True
    page = _cdp_pick_page(kw.get("tab_index"), new_tab_b, auto_launch_b)

    def _recheck() -> None:
        _cdp_guard_page(
            page, force=cdp_force, is_new_tab=new_tab_b, post_nav=True,
            has_write=cdp_has_write, reads_logs=cdp_reads_logs,
        )

    init_u, init_ttl = _cdp_guard_page(
        page, force=cdp_force, is_new_tab=new_tab_b, post_nav=False,
        has_write=cdp_has_write, reads_logs=cdp_reads_logs,
    )
    if cdp_force or _cdp_classify_pair(init_u, init_ttl) not in ("CALLING", "BANKING", "AUTH"):
        _watch_page(page)
    if activate_b:
        _CDP_STATE.mutated = True
        page.bring_to_front()
        _recheck()
    if cdp_url is not None:
        _CDP_STATE.mutated = True
        page.goto(cdp_url, wait_until="domcontentloaded", timeout=20000)
        _recheck()
    if kw.get("wait_selector"):
        page.wait_for_selector(kw["wait_selector"], timeout=int(kw.get("timeout_ms") or 10000))
        _recheck()
    if kw.get("click_selector"):
        _CDP_STATE.mutated = True
        page.locator(kw["click_selector"]).first.click(timeout=8000)
        _recheck()
    if kw.get("fill_selector") and kw.get("fill_text") is not None:
        loc = page.locator(kw["fill_selector"]).first
        _pwd_js = "el => !!(el && String(el.tagName||'').toUpperCase()==='INPUT' && String(el.type||(el.getAttribute&&el.getAttribute('type'))||'').toLowerCase()==='password')"
        try:
            pre_p = bool(loc.evaluate(_pwd_js))
        except Exception:
            pre_p = (_MACRO["rec"] is not None)
        _recheck()
        _CDP_STATE.mutated = True
        _CDP_STATE.last_filled_password = bool(pre_p or (_MACRO["rec"] is not None))
        loc.fill(kw["fill_text"], timeout=8000)
        _recheck()
        try:
            post_p = bool(loc.evaluate(_pwd_js))
        except Exception:
            post_p = (_MACRO["rec"] is not None)
        _CDP_STATE.last_filled_password = bool(pre_p or post_p)
        _recheck()
    if kw.get("press_key"):
        _CDP_STATE.mutated = True
        page.keyboard.press(kw["press_key"])
        _recheck()
    if kw.get("evaluate"):
        _CDP_STATE.mutated = True
        eval_res = page.evaluate(kw["evaluate"])
        _recheck()
    else:
        eval_res = None
    vis_text = None
    if read_text_b:
        _recheck()
        body = page.locator("body").inner_text(timeout=8000)
        _recheck()
        text = "\n".join(line.strip() for line in body.splitlines() if line.strip())
        limit = int(kw.get("max_chars") or 4000)
        if len(text) > limit:
            text = text[:limit] + "\n... [Truncated for token savings]"
        vis_text = text
    log_out = None
    if console_b or network_b or clear_logs_b:
        _recheck()
        log_out = _read_logs(
            page, kw, console_b=console_b, network_b=network_b,
            all_res_b=all_res_b, clear_logs_b=clear_logs_b, force_b=cdp_force,
        )
    raw_p_u, raw_p_ttl = _cdp_guard_page(
        page, force=cdp_force, is_new_tab=new_tab_b, post_nav=True,
        has_write=cdp_has_write, reads_logs=cdp_reads_logs,
        propagate_title_exc=True,
    )
    eff_p_cat = _tab_effective_protected_cat(raw_p_u, raw_p_ttl)
    res_url = _redact_tab_url_with_cat(raw_p_u, eff_p_cat) if isinstance(getattr(page, "url", None), str) else getattr(page, "url", "")
    res_ttl = _sanitize_display_title(raw_p_ttl, raw_p_u, eff_p_cat)
    res = {"title": res_ttl, "url": res_url, "tab_index": page.context.pages.index(page)}
    if kw.get("evaluate"):
        res["result"] = eval_res
    if read_text_b:
        res["visible_text"] = vis_text
    if log_out is not None:
        res.update(log_out)
    return res


def _cdp_execute(**kw) -> dict:
    try:
        return _cdp_run(**kw)
    except Exception as exc:
        msg = str(exc).lower()
        if (
            not getattr(_CDP_STATE, "mutated", False)
            and getattr(_CDP_STATE, "browser", None) is not None
            and any(s in msg for s in ("closed", "disconnected", "has been closed", "connection"))
        ):
            _CDP_STATE.browser = None  # stale connection before mutation: reconnect once
            return _cdp_run(**kw)
        raise


def cdp_execute(**kw) -> dict:
    _cdp_parse_bools(kw)
    cdp_force = _as_bool(kw.get("force"), False)
    if kw.get("url") is not None and kw.get("url") != "":
        _preflight_nav_url(kw["url"], tool_label="cdp_action", mode="app", check_protected=True, force=cdp_force)
    try:
        extra = max(0, int(kw.get("timeout_ms") or 0)) / 1000.0
    except (TypeError, ValueError):
        extra = 0.0
    return _cdp_call(_cdp_execute, CDP_CALL_TIMEOUT + extra, **kw)


# ---------------------------------------------------------------- Antigravity built-in & Chrome extension browsers
AB_PORT_FILE = Path(os.environ.get("APPDATA", "")) / "Antigravity" / "DevToolsActivePort"


def _new_browser_ctx() -> dict:
    return {
        "ws": {}, "seq": itertools.count(1), "factor": {}, "origin": {}, "shots": {},
        "last": None, "emu": set(), "logs": {}, "dialogs": {}, "choosers": {}, "next_ref": 1,
    }


_AB_CTX = {"app": _new_browser_ctx(), "chrome": _new_browser_ctx()}
AB_KEYS = {"enter": ("Enter", 13), "tab": ("Tab", 9), "escape": ("Escape", 27), "esc": ("Escape", 27),
           "backspace": ("Backspace", 8), "delete": ("Delete", 46), "space": (" ", 32), "arrowup": ("ArrowUp", 38),
           "arrowdown": ("ArrowDown", 40), "arrowleft": ("ArrowLeft", 37), "arrowright": ("ArrowRight", 39),
           "pageup": ("PageUp", 33), "pagedown": ("PageDown", 34), "home": ("Home", 36), "end": ("End", 35)}
AB_MODS = {"alt": 1, "control": 2, "ctrl": 2, "meta": 4, "shift": 8}
AB_NO_TAB = ("Could not open a built-in browser tab in the Antigravity window (is a conversation shown?). Ask the "
             "user to press Ctrl+T in Antigravity and choose Browser, then retry.")
AB_UI_TOGGLE, AB_UI_NEW_TAB, AB_UI_BROWSER = "toggle-aux-sidebar", "side-panel-new-tab-button", "new-tab-card-new-preview"


def _ab_port() -> int:
    try:
        return int(AB_PORT_FILE.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        raise RuntimeError("The Antigravity app is not running (no DevToolsActivePort): open the app first")


_BRIDGE_EXT_DIR = Path(__file__).resolve().parent.parent / "chrome-bridge" / "extension"
CB_CACHE_DIR = Path(os.environ.get("AGY_CU_CACHE_DIR", str(Path.home() / ".gemini" / "auto_cache")))
CB_INFO = CB_CACHE_DIR / "chrome_bridge.json"
CB_SETUP = ("The Agy Chrome Bridge is not connected. Chrome/Edge must be open with 'Agy Chrome Bridge' loaded "
            "(once: run chrome-bridge/install.py, then chrome://extensions -> Developer mode -> Load unpacked -> "
            f"{_BRIDGE_EXT_DIR}, then reload the extension if just updated). "
            "Ask the user to do that, or use app_browser / desktop tools.")
_CB = {"sock": None, "file": None, "seq": itertools.count(1), "key": None, "lock": threading.RLock()}
_CB_POOL_LOCK = threading.RLock()
_CB_CONNECT_LOCKS: dict[str, threading.RLock] = {}
_CB_POOL: dict[str, dict] = {}
_CB_TAB_BRIDGE: dict[int, str] = {}
_CB_WIN_BRIDGE: dict[int, str] = {}
_CB_CAPS: dict[str, object] = {"cdp_batch": None}
CB_OWN = CB_CACHE_DIR / "chrome_own_tabs.json"


class _CbPreWriteError(OSError):
    """Raised when a bridge socket fails before request bytes are written (safe to retry)."""


def _cb_pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    h = k32.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
    finally:
        k32.CloseHandle(h)


def _cb_info_candidates() -> list[Path]:
    out = []
    if CB_INFO.is_file():
        out.append(CB_INFO)
    alive_list, other_list = [], []
    for p in sorted(CB_CACHE_DIR.glob("chrome_bridge_*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            pid = json.loads(p.read_text(encoding="utf-8")).get("pid")
            if pid and _cb_pid_alive(int(pid)):
                alive_list.append(p)
            else:
                other_list.append(p)
        except (OSError, ValueError, TypeError):
            other_list.append(p)
    return out + alive_list + other_list


def _cb_info_entries() -> list[tuple[str, dict, Path, bool]]:
    """Deduplicated (bridge_key, info_dict, path, is_primary) for all candidate Chrome bridges."""
    entries: list[tuple[str, dict, Path, bool]] = []
    seen_keys: set[str] = set()
    primary_key: str | None = None
    if CB_INFO.is_file():
        try:
            pinfo = json.loads(CB_INFO.read_text(encoding="utf-8"))
            if pinfo.get("port") and pinfo.get("token"):
                primary_key = f"{pinfo.get('pid') or 0}:{int(pinfo['port'])}"
        except (OSError, ValueError, TypeError):
            primary_key = None
    for p in _cb_info_candidates():
        try:
            info = json.loads(p.read_text(encoding="utf-8"))
            port = int(info["port"])
            token = str(info["token"])
            if not token or port <= 0:
                continue
            pid = int(info.get("pid") or 0)
            key = f"{pid}:{port}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            entries.append((key, info, p, key == primary_key))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return entries


def _cb_bridge_pid():
    for p in _cb_info_candidates():
        try:
            return json.loads(p.read_text(encoding="utf-8")).get("pid")
        except (OSError, ValueError):
            continue
    return None


def _cb_own(add: int | None = None, remove: int | None = None, bridge_pid: int | None = None,
            *, scope_pid: int | None = None, return_by_pid: bool = False):
    entries = _cb_info_entries()
    active_pids = {int(info.get("pid") or 0) for _, info, _, _ in entries if info.get("pid")}
    default_pid = bridge_pid if bridge_pid is not None else _cb_bridge_pid()
    if default_pid:
        active_pids.add(int(default_pid))
    by_pid: dict[str, list[int]] = {}
    try:
        data = json.loads(CB_OWN.read_text(encoding="utf-8"))
        if isinstance(data.get("by_pid"), dict):
            for k_pid, tlist in data["by_pid"].items():
                try:
                    ip = int(k_pid)
                except (ValueError, TypeError):
                    continue
                if ip in active_pids or _cb_pid_alive(ip):
                    by_pid[str(ip)] = sorted({int(x) for x in (tlist or [])})
        elif data.get("bridge_pid") is not None:
            ip = int(data["bridge_pid"])
            if ip in active_pids or _cb_pid_alive(ip):
                by_pid[str(ip)] = sorted({int(x) for x in (data.get("tabs") or [])})
    except (OSError, ValueError, KeyError, TypeError):
        by_pid = {}
    if add is not None:
        key_p = str(int(default_pid or 0))
        cur = set(by_pid.get(key_p, []))
        cur.add(int(add))
        by_pid[key_p] = sorted(cur)
    if remove is not None:
        rem = int(remove)
        if bridge_pid is not None and int(bridge_pid) > 0:
            k_target = str(int(bridge_pid))
            if k_target in by_pid:
                by_pid[k_target] = [x for x in by_pid[k_target] if x != rem]
                if not by_pid[k_target]:
                    del by_pid[k_target]
        elif any(k != "0" for k in by_pid):
            if "0" in by_pid:
                by_pid["0"] = [x for x in by_pid["0"] if x != rem]
                if not by_pid["0"]:
                    del by_pid["0"]
        else:
            for k_p in list(by_pid.keys()):
                by_pid[k_p] = [x for x in by_pid[k_p] if x != rem]
                if not by_pid[k_p]:
                    del by_pid[k_p]
    own = {tid for tlist in by_pid.values() for tid in tlist}
    if add is not None or remove is not None:
        CB_OWN.write_text(
            json.dumps({"bridge_pid": default_pid, "tabs": sorted(own), "by_pid": by_pid}),
            encoding="utf-8",
        )
    if return_by_pid:
        return {int(k): list(v) for k, v in by_pid.items()}
    if scope_pid is not None and int(scope_pid) > 0:
        return set(by_pid.get(str(int(scope_pid)), []))
    return own


def _cb_is_own_tab(t: dict) -> bool:
    tid = int(t["tabId"])
    bpid = int(t.get("bridgePid") or 0)
    if bpid > 0:
        return tid in _cb_own(scope_pid=bpid)
    own_by_pid = _cb_own(return_by_pid=True)
    return tid in set(own_by_pid.get(0, []))


def _cb_diagnose_error() -> str:
    """Distinguish browser not running vs browser open without Agy Chrome Bridge loaded/reloaded."""
    running = []
    try:
        ensure_desktop_attached()
        h = find_chrome_window()
        if h:
            running.append(_process_name(h) or "chrome.exe")
    except Exception:
        pass
    if not running:
        try:
            import psutil
            for p in psutil.process_iter(["name"]):
                pn = (p.info.get("name") or "").lower()
                if pn in BROWSER_EXES and pn not in running:
                    running.append(pn)
        except Exception:
            pass
    if not running:
        return ("No Chrome/Edge browser is running. Open Chrome/Edge first (or use launch_app('chrome') / app_browser).\n"
                + CB_SETUP)
    return (f"Chrome/Edge is running ({', '.join(running)}), but no active Agy Chrome Bridge connection answered "
            f"(extension not loaded in this Chrome profile, or needs Reload in chrome://extensions).\n{CB_SETUP}")


def _cb_close_entry(entry: dict | None) -> None:
    if not entry:
        return
    if entry.get("sock") is not None:
        try:
            entry["sock"].close()
        except Exception:
            pass
    entry.update(sock=None, file=None, cdp_batch=None)


def _cb_reset_socket(key: str | None = None, expected_ent: dict | None = None) -> None:
    with _CB_POOL_LOCK:
        if key is not None:
            if expected_ent is not None and _CB_POOL.get(key) is not expected_ent:
                return
            ent = _CB_POOL.pop(key, None)
            _cb_close_entry(ent)
            if _CB.get("key") == key:
                _CB.update(sock=None, file=None, key=None)
                _CB_CAPS["cdp_batch"] = None
            return
        for ent in list(_CB_POOL.values()):
            _cb_close_entry(ent)
        _CB_POOL.clear()
        _CB_TAB_BRIDGE.clear()
        _CB_WIN_BRIDGE.clear()
        if _CB.get("sock") is not None:
            try:
                _CB["sock"].close()
            except Exception:
                pass
        _CB.update(sock=None, file=None, key=None)
        _CB_CAPS["cdp_batch"] = None


_ORIG_CB_RESET_SOCKET = _cb_reset_socket


def _cb_prune_pool_cache_dir() -> None:
    cur_dir = str(CB_CACHE_DIR)
    with _CB_POOL_LOCK:
        for k in list(_CB_POOL.keys()):
            if _CB_POOL[k].get("cache_dir") != cur_dir:
                _cb_close_entry(_CB_POOL.pop(k))
                if _CB.get("key") == k:
                    _CB.update(sock=None, file=None, key=None)


def _cb_connect_entry(key: str, info: dict, info_path: Path) -> dict | None:
    cur_dir = str(CB_CACHE_DIR)
    with _CB_POOL_LOCK:
        key_lock = _CB_CONNECT_LOCKS.setdefault(key, threading.RLock())
    with key_lock:
        with _CB_POOL_LOCK:
            existing = _CB_POOL.get(key)
            if (
                existing is not None
                and existing.get("file") is not None
                and existing.get("cache_dir") == cur_dir
                and existing.get("token") == info.get("token")
                and existing.get("port") == int(info["port"])
            ):
                return existing
            if existing is not None:
                _cb_close_entry(_CB_POOL.pop(key, None))
        try:
            sock = socket.create_connection(("127.0.0.1", int(info["port"])), timeout=3.0)
            f = sock.makefile("rwb")
            f.write((json.dumps({"token": info["token"]}) + "\n").encode())
            f.flush()
            if json.loads(f.readline() or b"{}").get("ok"):
                ent = {
                    "key": key,
                    "sock": sock,
                    "file": f,
                    "seq": itertools.count(1),
                    "lock": threading.RLock(),
                    "pid": int(info.get("pid") or 0),
                    "port": int(info["port"]),
                    "token": info["token"],
                    "path": info_path,
                    "cache_dir": cur_dir,
                    "cdp_batch": None,
                }
                with _CB_POOL_LOCK:
                    prev = _CB_POOL.get(key)
                    if prev is not None and prev is not ent:
                        _cb_close_entry(prev)
                    _CB_POOL[key] = ent
                return ent
            sock.close()
        except (OSError, ValueError, KeyError):
            if info_path != CB_INFO:
                try:
                    stale_pid = info.get("pid")
                    if stale_pid and not _cb_pid_alive(int(stale_pid)):
                        info_path.unlink(missing_ok=True)
                except (OSError, ValueError, TypeError):
                    pass
    return None


def _cb_connect_all() -> list[dict]:
    """Connect to every live Agy Chrome Bridge native host (supports multiple Chrome profiles in parallel)."""
    _cb_prune_pool_cache_dir()
    entries = _cb_info_entries()
    live_keys: set[str] = set()
    connected: list[dict] = []
    primary_ent: dict | None = None
    for key, info, info_path, is_primary in entries:
        ent = _cb_connect_entry(key, info, info_path)
        if ent is not None:
            live_keys.add(key)
            connected.append(ent)
            if is_primary and primary_ent is None:
                primary_ent = ent
    with _CB_POOL_LOCK:
        for k in list(_CB_POOL.keys()):
            if k not in live_keys:
                _cb_close_entry(_CB_POOL.pop(k))
                if _CB.get("key") == k:
                    _CB.update(sock=None, file=None, key=None)
        if connected:
            chosen = primary_ent or connected[0]
            _CB.update(sock=chosen["sock"], file=chosen["file"], key=chosen["key"])
    return connected


def _cb_connect() -> None:
    _cb_prune_pool_cache_dir()
    if _CB["file"] is not None:
        return
    connected = _cb_connect_all()
    if connected:
        return
    raise RuntimeError(_cb_diagnose_error())


_ORIG_CB_CONNECT = _cb_connect


def _cb_select_bridge(op: str, kw: dict, bridge_key: str | None = None) -> dict:
    """Resolve which live Chrome Bridge socket should handle this op."""
    _cb_prune_pool_cache_dir()
    if bridge_key:
        with _CB_POOL_LOCK:
            ent = _CB_POOL.get(bridge_key)
        if ent and ent.get("file") is not None:
            return ent
        for k, info, p, _ in _cb_info_entries():
            if k == bridge_key:
                ent = _cb_connect_entry(k, info, p)
                if ent is not None:
                    return ent
        raise RuntimeError(f"Chrome bridge {bridge_key!r} is not connected (profile closed or extension reloaded)")
    if "tabId" in kw and kw["tabId"] is not None:
        try:
            tid_i = int(kw["tabId"])
        except (ValueError, TypeError):
            tid_i = None
        if tid_i is not None:
            with _CB_POOL_LOCK:
                bk = _CB_TAB_BRIDGE.get(tid_i)
                ent = _CB_POOL.get(bk) if bk else None
            if ent and ent.get("file") is not None:
                return ent
            if bk:
                for k, info, p, _ in _cb_info_entries():
                    if k == bk:
                        ent = _cb_connect_entry(k, info, p)
                        if ent is not None:
                            return ent
            if op != "tabs":
                # Discover owning bridge across all open profiles before falling back to primary.
                seen_disc: dict[int, list[str]] = {}
                for b in _cb_connect_all():
                    try:
                        rows = _cb_raw_request(b, "tabs", timeout=2.5) or []
                    except Exception:
                        continue
                    with _CB_POOL_LOCK:
                        for r in rows:
                            if r.get("tabId") is not None:
                                rtid = int(r["tabId"])
                                seen_disc.setdefault(rtid, []).append(b["key"])
                            if r.get("windowId") is not None:
                                _CB_WIN_BRIDGE[int(r["windowId"])] = b["key"]
                with _CB_POOL_LOCK:
                    for rtid, bkeys in seen_disc.items():
                        if len(bkeys) == 1:
                            _CB_TAB_BRIDGE[rtid] = bkeys[0]
                        else:
                            _CB_TAB_BRIDGE.pop(rtid, None)
                    bk = _CB_TAB_BRIDGE.get(tid_i)
                    ent = _CB_POOL.get(bk) if bk else None
                if ent and ent.get("file") is not None:
                    return ent
    if "windowId" in kw and kw["windowId"] is not None:
        try:
            wid_i = int(kw["windowId"])
        except (ValueError, TypeError):
            wid_i = None
        if wid_i is not None:
            with _CB_POOL_LOCK:
                bk = _CB_WIN_BRIDGE.get(wid_i)
                ent = _CB_POOL.get(bk) if bk else None
            if ent and ent.get("file") is not None:
                return ent
    connected = _cb_connect_all()
    if connected:
        with _CB_POOL_LOCK:
            ent = _CB_POOL.get(_CB.get("key")) if _CB.get("key") else None
        if ent and ent.get("file") is not None:
            return ent
        return connected[0]
    raise RuntimeError(_cb_diagnose_error())


def _cb_raw_request(ent: dict, op: str, timeout: float = 20.0, **kw):
    lock = ent.setdefault("lock", threading.RLock())
    with lock:
        sock = ent.get("sock")
        f = ent.get("file")
        if sock is None or f is None:
            raise _CbPreWriteError("bridge closed")
        n = next(ent["seq"])
        try:
            sock.settimeout(timeout)
            payload = (json.dumps({"id": n, "op": op, **kw}) + "\n").encode()
        except OSError as exc:
            raise _CbPreWriteError(str(exc)) from exc
        f.write(payload)
        f.flush()
        while True:
            line = f.readline()
            if not line:
                raise OSError("bridge closed")
            m = json.loads(line)
            if m.get("id") == n:
                if "error" in m:
                    raise RuntimeError(f"Chrome: {m['error']}")
                return m.get("result")


_EXACT_RO_EVAL_EXPRS = {
    "[document.title, location.href]",
    "document.title",
    "location.href",
    "document.readyState",
    "document.documentElement.clientWidth",
    "document.visibilityState === 'visible'",
    cu_helpers.AB_ACTIVE_IS_PASSWORD_JS.strip(),
}


def _is_cb_readonly(op: str, kw: dict, explicit: bool = False) -> bool:
    if op in ("tabs", "ping", "downloads", "cdp_sessions"):
        return True
    if op == "logs":
        return not bool(kw.get("clear"))
    if op == "cdp_batch":
        if explicit or kw.get("_read_only") is True:
            return True
        cmds = kw.get("commands") or []
        if not cmds:
            return False
        return all(
            isinstance(c, dict)
            and _is_cb_readonly("cdp", {"method": c.get("method"), "params": c.get("params")}, explicit=False)
            for c in cmds
        )
    if op == "cdp":
        if explicit:
            return True
        method = kw.get("method") or ""
        if method in ("Page.getLayoutMetrics", "Page.captureScreenshot"):
            return True
        if method == "Runtime.evaluate":
            expr = str((kw.get("params") or {}).get("expression") or "").strip()
            return expr in _EXACT_RO_EVAL_EXPRS
    return False


def _cb_ping_probe(timeout: float = 2.0, _bridge: str | None = None) -> bool:
    ent = None
    try:
        if _cb_connect is not _ORIG_CB_CONNECT:
            _cb_connect()
            with _CB.setdefault("lock", threading.RLock()):
                n = next(_CB["seq"])
                _CB["sock"].settimeout(timeout)
                _CB["file"].write((json.dumps({"id": n, "op": "ping"}) + "\n").encode())
                _CB["file"].flush()
                while True:
                    line = _CB["file"].readline()
                    if not line:
                        raise OSError("bridge closed")
                    m = json.loads(line)
                    if m.get("id") == n:
                        return "error" not in m
        ent = _cb_select_bridge("ping", {}, bridge_key=_bridge)
        _cb_raw_request(ent, "ping", timeout=timeout)
        return True
    except Exception:
        if _cb_connect is not _ORIG_CB_CONNECT:
            _cb_reset_socket()
        elif _cb_reset_socket is _ORIG_CB_RESET_SOCKET:
            _cb_reset_socket(_bridge, expected_ent=ent)
        else:
            _cb_reset_socket(_bridge)
        return False


def _cb_timeout_error_msg(op: str, exc: Exception, kw: dict) -> str:
    if isinstance(exc, (socket.timeout, TimeoutError)) and kw.get("tabId") is not None:
        return (f"Chrome did not answer {op} ({type(exc).__name__}) on tab_id={kw['tabId']} "
                f"(tab renderer may be frozen/heavy or blocked by a JS dialog; try action='dialog', 'reload', or 'done')")
    return f"Chrome did not answer {op} ({type(exc).__name__}); is Chrome/Edge still open?"


def _cb_call(op: str, timeout: float = 20.0, **kw):
    ro_explicit = bool(kw.pop("_read_only", False))
    bridge_key = kw.pop("_bridge", None)
    max_attempts = max(1, int(kw.pop("_max_attempts", 2)))
    read_only = _is_cb_readonly(op, kw, explicit=ro_explicit)
    use_legacy = (_cb_connect is not _ORIG_CB_CONNECT) or (
        bridge_key is None and _CB.get("file") is not None and not _CB_POOL
    )
    for attempt in range(1, max_attempts + 1):
        ent = None
        bkey = bridge_key
        if use_legacy:
            _cb_connect()
            after_write = False
            try:
                with _CB.setdefault("lock", threading.RLock()):
                    n = next(_CB["seq"])
                    _CB["sock"].settimeout(timeout)
                    payload = (json.dumps({"id": n, "op": op, **kw}) + "\n").encode()
                    after_write = True
                    _CB["file"].write(payload)
                    _CB["file"].flush()
                    while True:
                        line = _CB["file"].readline()
                        if not line:
                            raise OSError("bridge closed")
                        m = json.loads(line)
                        if m.get("id") == n:
                            if "error" in m:
                                raise RuntimeError(f"Chrome: {m['error']}")
                            return m.get("result")
            except (OSError, socket.timeout, TimeoutError) as exc:
                _cb_reset_socket()
                is_to = isinstance(exc, (socket.timeout, TimeoutError))
                if attempt >= max_attempts:
                    raise RuntimeError(_cb_timeout_error_msg(op, exc, kw))
                if is_to:
                    if read_only and (op == "ping" or _cb_ping_probe(2.0)):
                        continue
                    raise RuntimeError(_cb_timeout_error_msg(op, exc, kw))
                if not read_only and after_write:
                    raise RuntimeError(
                        f"Chrome bridge connection dropped during non-idempotent {op} ({exc}); "
                        f"state may have changed — check tab before retrying"
                    )
            continue

        ent = _cb_select_bridge(op, kw, bridge_key=bkey)
        bkey = ent["key"]
        try:
            return _cb_raw_request(ent, op, timeout=timeout, **kw)
        except (OSError, socket.timeout, TimeoutError) as exc:
            if _cb_reset_socket is _ORIG_CB_RESET_SOCKET:
                _cb_reset_socket(bkey, expected_ent=ent)
            else:
                _cb_reset_socket(bkey)
            is_to = isinstance(exc, (socket.timeout, TimeoutError))
            if attempt >= max_attempts:
                raise RuntimeError(_cb_timeout_error_msg(op, exc, kw))
            if is_to:
                if read_only and (op == "ping" or _cb_ping_probe(2.0, _bridge=bkey)):
                    continue
                raise RuntimeError(_cb_timeout_error_msg(op, exc, kw))
            if not read_only and not isinstance(exc, _CbPreWriteError):
                raise RuntimeError(
                    f"Chrome bridge connection dropped during non-idempotent {op} ({exc}); "
                    f"state may have changed — check tab before retrying"
                )


_ORIG_CB_CALL = _cb_call


def _cb_raw_row_tokens(r: dict, bridge_key: str | None = None, bridge_pid: int | None = None) -> set:
    toks: set = set()
    if not isinstance(r, dict) or r.get("tabId") is None:
        return toks
    tid_i = int(r["tabId"])
    toks.add(f"chrome:{int(bridge_pid)}:{tid_i}" if bridge_pid else f"chrome:{tid_i}")
    if bridge_key:
        toks.add(("bk", str(bridge_key), tid_i))
    if bridge_pid:
        toks.add(("pid", int(bridge_pid), tid_i))
    if not bridge_key and not bridge_pid:
        toks.add(("tid", tid_i))
    return toks


def _cb_format_target_row(t: dict, bridge_key: str | None = None, bridge_pid: int | None = None,
                          profile_tag: str = "", collide: bool = False, multi: bool = False,
                          partial_multi: bool = False) -> dict | None:
    url = t.get("url") or ""
    if not re.match(r"^(https?|file):", url):
        return None
    title = t.get("title") or ""
    audible = bool(t.get("audible"))
    muted = bool(t.get("muted"))
    wtype = t.get("windowType") or "normal"
    tab_id = t["tabId"]
    tid_str = f"chrome:{bridge_pid}:{tab_id}" if ((collide or multi) and bridge_pid) else f"chrome:{tab_id}"
    row = {
        "kind": "chrome",
        "id": tid_str,
        "tabId": tab_id,
        "windowId": t.get("windowId"),
        "windowType": wtype,
        "windowState": t.get("windowState") or "normal",
        "windowFocused": bool(t.get("windowFocused")),
        "url": url,
        "title": title,
        "focused": bool(t.get("focused")),
        "audible": audible,
        "muted": muted,
        "pinned": bool(t.get("pinned")),
        "incognito": bool(t.get("incognito")),
        "isAgentWindow": bool(t.get("isAgentWindow")),
        "attached": t.get("attached"),
        "dialog": t.get("dialog"),
        "category": cu_helpers.classify_browser_tab(url, title, audible, muted, wtype),
    }
    if bridge_key:
        row["bridgeKey"] = bridge_key
    if bridge_pid:
        row["bridgePid"] = bridge_pid
    if profile_tag:
        row["profileTag"] = profile_tag
    if (collide or multi) and bridge_pid:
        row["displayTabId"] = f"{bridge_pid}:{tab_id}"
    if partial_multi:
        row["partialMulti"] = True
    return row


def _cb_targets() -> list[dict]:
    if _cb_call is not _ORIG_CB_CALL or _cb_connect is not _ORIG_CB_CONNECT:
        out = []
        raw_toks: set = set()
        raw_sets: list[set] = []
        for t in (_cb_call("tabs") or []):
            rt = _cb_raw_row_tokens(t)
            if rt:
                raw_toks.update(rt)
                raw_sets.append(rt)
            row = _cb_format_target_row(t)
            if row is not None:
                out.append(row)
        _AB_CTX["chrome"]["_last_raw_tokens"] = {None: raw_toks}
        _AB_CTX["chrome"]["_last_raw_tab_token_sets"] = {None: raw_sets}
        return out
    bridges = _cb_connect_all()
    if not bridges:
        raise RuntimeError(_cb_diagnose_error())
    expected_n = max(len(bridges), len(_cb_info_entries()))
    # Deterministic profile numbering across calls (by pid, port)
    ordered = sorted(bridges, key=lambda b: (b.get("pid") or 0, b.get("port") or 0))
    multi = (len(ordered) > 1) or (expected_n > 1)
    raw_batches: list[tuple[dict, str, list[dict]]] = []
    first_err: Exception | None = None
    if len(ordered) == 1:
        b = ordered[0]
        ptag = "P1" if multi else ""
        try:
            rows = _cb_call("tabs", timeout=5.0, _bridge=b["key"]) or []
            raw_batches.append((b, ptag, rows))
        except Exception as exc:
            first_err = exc
    else:
        pairs = [(b, f"P{idx}") for idx, b in enumerate(ordered, 1)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(pairs))) as pool:
            futs = [
                (b, ptag, pool.submit(_cb_call, "tabs", 2.5, _bridge=b["key"], _max_attempts=1))
                for b, ptag in pairs
            ]
            for b, ptag, fut in futs:
                try:
                    rows = fut.result() or []
                    raw_batches.append((b, ptag, rows))
                except Exception as exc:
                    if first_err is None:
                        first_err = exc
    if not raw_batches and first_err is not None:
        raise first_err
    partial_multi = multi and (len(raw_batches) < len(ordered) or len(raw_batches) < expected_n)
    seen_tids: dict[int, int] = {}
    for _, _, rows in raw_batches:
        for t in rows:
            tid = t.get("tabId")
            if tid is not None:
                seen_tids[int(tid)] = seen_tids.get(int(tid), 0) + 1
    out: list[dict] = []
    raw_by_bk: dict = {None: set()}
    raw_sets_by_bk: dict = {None: []}
    with _CB_POOL_LOCK:
        for b, ptag, rows in raw_batches:
            for t in rows:
                rt = _cb_raw_row_tokens(t, b["key"], b.get("pid"))
                if rt:
                    raw_by_bk.setdefault(b["key"], set()).update(rt)
                    raw_by_bk[None].update(rt)
                    raw_sets_by_bk.setdefault(b["key"], []).append(rt)
                    raw_sets_by_bk[None].append(rt)
                tid = t.get("tabId")
                collide = tid is not None and seen_tids.get(int(tid), 0) > 1
                if tid is not None:
                    if collide or partial_multi:
                        _CB_TAB_BRIDGE.pop(int(tid), None)
                    else:
                        _CB_TAB_BRIDGE[int(tid)] = b["key"]
                if t.get("windowId") is not None:
                    _CB_WIN_BRIDGE[int(t["windowId"])] = b["key"]
                row = _cb_format_target_row(t, bridge_key=b["key"], bridge_pid=b.get("pid"),
                                            profile_tag=ptag, collide=collide, multi=multi,
                                            partial_multi=partial_multi)
                if row is not None:
                    out.append(row)
    _AB_CTX["chrome"]["_last_raw_tokens"] = raw_by_bk
    _AB_CTX["chrome"]["_last_raw_tab_token_sets"] = raw_sets_by_bk
    return out


def _ab_targets(mode: str) -> list[dict]:
    if mode == "chrome":
        return _cb_targets()
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{_ab_port()}/json/list", timeout=5) as r:
            targets = json.load(r)
    except OSError:
        raise RuntimeError("The Antigravity window is closed (the app may still sit in the tray): ask the user to "
                           "open it, then retry")
    return [t for t in targets if t.get("type") == "webview" and not t.get("url", "").startswith("devtools:")]


_ORIG_AB_TARGETS = _ab_targets


def _ab_ws(ctx: dict, t: dict):
    ws = ctx["ws"].get(t["id"])
    if ws is None:
        from websockets.sync.client import connect
        ws = connect(t["webSocketDebuggerUrl"], max_size=64 * 1024 * 1024, open_timeout=5)
        ctx["ws"][t["id"]] = ws
    return ws


def _ab_on_event(ctx: dict, tid: str, method: str, p: dict) -> None:
    logs = ctx["logs"].setdefault(tid, {"console": collections.deque(maxlen=300), "network": collections.deque(maxlen=500), "reqs": {}})
    if method == "Runtime.consoleAPICalled":
        args = " ".join(str(a["value"]) if "value" in a else str(a.get("description") or a.get("type") or "")
                        for a in (p.get("args") or []))
        frames = (p.get("stackTrace") or {}).get("callFrames") or []
        fr = frames[0] if frames else {}
        raw_fu = str(fr.get("url") or "")
        if raw_fu:
            cat_fu = _url_has_protected_chunk(raw_fu)
            if cat_fu in ("CALLING", "BANKING"):
                fu_lbl = _safe_url_origin_label(raw_fu) or "<redacted>"
            else:
                red_fu = _redact_dest_url_for_diag(raw_fu)
                fu_lbl = red_fu.rstrip("/").rsplit("/", 1)[-1] or red_fu
            where = f" ({fu_lbl[:50]}:{int(fr.get('lineNumber', 0)) + 1})"
        else:
            where = ""
        logs["console"].append(f"[{p.get('type', 'log')}] {_redact_inline_urls(args)[:500]}{where}")
    elif method == "Runtime.exceptionThrown":
        d = p.get("exceptionDetails") or {}
        msg = (d.get("exception") or {}).get("description") or d.get("text") or "Exception"
        logs["console"].append(f"[pageerror] {_redact_inline_urls(str(msg))[:500]}")
    elif method == "Log.entryAdded":
        e = p.get("entry") or {}
        if e.get("level") in ("error", "warning"):
            logs["console"].append(f"[{e.get('level')}:{e.get('source', 'log')}] {_redact_inline_urls(str(e.get('text', '')))[:500]}")
    elif method == "Network.requestWillBeSent":
        rid, req = p.get("requestId"), p.get("request") or {}
        if rid:
            if len(logs["reqs"]) > 800:
                logs["reqs"].pop(next(iter(logs["reqs"])))
            logs["reqs"][rid] = {
                "method": req.get("method", "GET"),
                "url": _redact_dest_url_for_diag(str(req.get("url", "")))[:300],
                "type": p.get("type", "Other"),
            }
    elif method == "Network.responseReceived":
        rid = p.get("requestId")
        req = logs["reqs"].get(rid, {})
        resp = p.get("response") or {}
        rt = str(p.get("type") or req.get("type") or "Other")
        safe_ru = _redact_dest_url_for_diag(str(resp.get("url") or req.get("url") or ""))[:300]
        logs["network"].append((rt.lower(), f"{resp.get('status', 0)} {req.get('method', 'GET')} {rt.lower()} {safe_ru}"))
    elif method == "Network.loadingFailed":
        rid = p.get("requestId")
        req = logs["reqs"].pop(rid, {})
        rt = str(p.get("type") or req.get("type") or "Other")
        safe_et = _redact_inline_urls(str(p.get("errorText", "error")))[:80]
        safe_ru = _redact_dest_url_for_diag(str(req.get("url", "")))[:300]
        logs["network"].append((rt.lower(), f"FAILED({safe_et}) {req.get('method', 'GET')} {rt.lower()} {safe_ru}"))
    elif method == "Network.loadingFinished":
        logs["reqs"].pop(p.get("requestId"), None)
    elif method == "Page.javascriptDialogOpening":
        ctx["dialogs"][tid] = {
            "type": p.get("type", "alert"),
            "message": _redact_inline_urls(str(p.get("message", ""))),
            "defaultPrompt": _redact_inline_urls(str(p.get("defaultPrompt", ""))),
            "url": _redact_dest_url_for_diag(str(p.get("url", ""))),
        }
    elif method == "Page.javascriptDialogClosed":
        ctx["dialogs"].pop(tid, None)
    elif method == "Page.fileChooserOpened":
        ctx["choosers"][tid] = {"backendNodeId": p.get("backendNodeId"), "frameId": p.get("frameId"),
                                "mode": p.get("mode", "selectSingle")}


def _cb_target_kw(t: dict | None) -> dict:
    bk = t.get("bridgeKey") if isinstance(t, dict) else None
    return {"_bridge": bk} if bk else {}


def _ab_cdp(ctx: dict, t: dict, method: str, timeout: float = 20.0, **params):
    ro_flag = bool(params.pop("_read_only", False))
    session_id = params.pop("_session_id", None)
    fast_sock = bool(params.pop("_fast_sock", False))
    max_att = params.pop("_max_attempts", None)
    if t.get("kind") == "chrome":
        extra_cb = {"sessionId": session_id} if session_id else {}
        if ro_flag:
            extra_cb["_read_only"] = True
        if max_att is not None:
            extra_cb["_max_attempts"] = int(max_att)
        extra_cb.update(_cb_target_kw(t))
        # Keep Python socket timeout > extension timeoutMs (+6s for attach/enableDomains) so the extension returns
        # a clean per-tab CDP timeout error without dropping the bridge socket or triggering 44s blind retries.
        sock_to = max(0.6, float(timeout) + 0.5) if fast_sock else (float(max(1.0, timeout)) + 6.0)
        return _cb_call("cdp", sock_to, tabId=t["tabId"], timeoutMs=int(max(1, timeout) * 1000),
                        method=method, params=params, **extra_cb) or {}
    if ctx["dialogs"].get(t["id"]) and method != "Page.handleJavaScriptDialog":
        dlg = ctx["dialogs"][t["id"]]
        raise RuntimeError(f"JS {dlg['type']} dialog open: {dlg['message']!r}. Call action='dialog' first.")
    can_retry_ws = _is_cb_readonly("cdp", {"method": method, "params": params}, explicit=ro_flag)
    for attempt in (1, 2):
        send_attempted = False
        try:
            ws = _ab_ws(ctx, t)
            n = next(ctx["seq"])
            send_attempted = True
            ws.send(json.dumps({"id": n, "method": method, "params": params}))
            deadline = time.time() + timeout
            while True:
                m = json.loads(ws.recv(timeout=max(0.1, deadline - time.time())))
                if "method" in m and "id" not in m:
                    _ab_on_event(ctx, t["id"], m["method"], m.get("params") or {})
                    continue
                if m.get("id") == n:
                    if "error" in m:
                        raise RuntimeError(f"{method}: {m['error'].get('message')}")
                    return m.get("result", {})
        except (TimeoutError, OSError, ConnectionError) as exc:
            ctx["ws"].pop(t["id"], None)
            if attempt == 2 or isinstance(exc, TimeoutError) or (send_attempted and not can_retry_ws):
                hint = " (if a JS alert/confirm is blocking, call action='dialog')" if isinstance(exc, TimeoutError) else ""
                raise RuntimeError(f"{method} did not answer ({type(exc).__name__}){hint}")
        except Exception as exc:
            if "ConnectionClosed" not in type(exc).__name__:
                raise
            ctx["ws"].pop(t["id"], None)
            if attempt == 2 or (send_attempted and not can_retry_ws):
                raise RuntimeError(f"{method} did not answer ({type(exc).__name__})") from exc


def _cb_supports_cdp_batch(bridge_key: str | None = None) -> bool:
    if bridge_key and bridge_key in _CB_POOL:
        cached = _CB_POOL[bridge_key].get("cdp_batch")
        if cached is not None:
            return bool(cached)
        try:
            info = _cb_call("ping", timeout=2.0, _bridge=bridge_key)
            ver = str((info or {}).get("version") or "0") if isinstance(info, dict) else "0"
            parts = tuple(int(p) for p in ver.split(".")[:3] if p.isdigit())
            ok = parts >= (1, 1, 0)
        except Exception:
            ok = False
        if bridge_key in _CB_POOL:
            _CB_POOL[bridge_key]["cdp_batch"] = ok
        return ok
    cached = _CB_CAPS.get("cdp_batch")
    if cached is not None:
        return bool(cached)
    try:
        info = _cb_call("ping", timeout=2.0)
        ver = str((info or {}).get("version") or "0") if isinstance(info, dict) else "0"
        parts = tuple(int(p) for p in ver.split(".")[:3] if p.isdigit())
        ok = parts >= (1, 1, 0)
    except Exception:
        ok = False
    _CB_CAPS["cdp_batch"] = ok
    return ok


_ORIG_AB_CDP = _ab_cdp


def _ab_cdp_batch(ctx: dict, t: dict, commands: list[dict], timeout: float = 20.0,
                  read_only: bool = False) -> list[dict]:
    bkey = t.get("bridgeKey")
    if (
        t.get("kind") == "chrome"
        and len(commands) > 1
        and _ab_cdp is _ORIG_AB_CDP
        and _cb_supports_cdp_batch(bkey)
    ):
        try:
            kw = {"tabId": t["tabId"], "timeoutMs": int(max(1, timeout) * 1000), "commands": commands}
            if read_only:
                kw["_read_only"] = True
            kw.update(_cb_target_kw(t))
            res = _cb_call("cdp_batch", float(max(1.0, timeout)) + 6.0, **kw)
            if isinstance(res, list) and len(res) == len(commands) and all(r is None or isinstance(r, dict) for r in res):
                return [r or {} for r in res]
            got_desc = len(res) if isinstance(res, list) else type(res).__name__
            raise RuntimeError(f"Chrome cdp_batch returned malformed/incomplete response ({got_desc}/{len(commands)} commands)")
        except RuntimeError as exc:
            if re.fullmatch(r"(?:chrome:\s*)?unknown op(?:\s+|:\s*)cdp_batch", str(exc).strip().lower()):
                if bkey and bkey in _CB_POOL:
                    _CB_POOL[bkey]["cdp_batch"] = False
                else:
                    _CB_CAPS["cdp_batch"] = False
            else:
                raise
    out = []
    for cmd in commands:
        kw = dict(cmd.get("params") or {})
        if cmd.get("sessionId"):
            kw["_session_id"] = cmd["sessionId"]
        if read_only:
            kw["_read_only"] = True
        out.append(_ab_cdp(ctx, t, cmd["method"], timeout, **kw))
    return out


def _ab_eval(ctx: dict, t: dict, expr: str, timeout: float = 20.0,
             session_id: str | None = None, read_only: bool = False,
             *, _fast_sock: bool = False, _max_attempts: int | None = None):
    kw = {"expression": expr, "returnByValue": True, "awaitPromise": True}
    if session_id:
        kw["_session_id"] = session_id
    if read_only:
        kw["_read_only"] = True
    if _fast_sock:
        kw["_fast_sock"] = True
    if _max_attempts is not None:
        kw["_max_attempts"] = int(_max_attempts)
    r = _ab_cdp(ctx, t, "Runtime.evaluate", timeout, **kw)
    if r.get("exceptionDetails"):
        d = r["exceptionDetails"]
        raise RuntimeError("JS error: " + str((d.get("exception") or {}).get("description") or d.get("text"))[:300])
    return (r.get("result") or {}).get("value")


_ORIG_AB_EVAL = _ab_eval


def _ab_eval_wait_probe(ctx: dict, t: dict, expr: str, timeout: float, session_id: str | None = None):
    if _ab_eval is _ORIG_AB_EVAL:
        return _ab_eval(ctx, t, expr, timeout, session_id=session_id, read_only=True, _fast_sock=True, _max_attempts=1)
    if session_id is not None:
        return _ab_eval(ctx, t, expr, timeout, session_id=session_id, read_only=True)
    return _ab_eval(ctx, t, expr, timeout, read_only=True)


def _ab_tab_tokens(t: dict) -> set:
    toks: set = set()
    if t.get("id"):
        toks.add(t["id"])
    if t.get("kind") == "chrome" and t.get("tabId") is not None:
        tid_i = int(t["tabId"])
        if t.get("bridgeKey"):
            toks.add(("bk", str(t["bridgeKey"]), tid_i))
        if t.get("bridgePid"):
            toks.add(("pid", int(t["bridgePid"]), tid_i))
        if not t.get("bridgeKey") and not t.get("bridgePid"):
            toks.add(("tid", tid_i))
    return toks


def _ab_targets_token_set(targets: list[dict] | None, bridge_key: str | None = None) -> set:
    out: set = set()
    for x in (targets or []):
        if bridge_key and x.get("bridgeKey") and x.get("bridgeKey") != bridge_key:
            continue
        out.update(_ab_tab_tokens(x))
    return out


def _ab_nav_key(t: dict) -> tuple:
    if t.get("kind") == "chrome" and t.get("tabId") is not None:
        return ("chrome", t.get("bridgeKey") or int(t.get("bridgePid") or 0), int(t["tabId"]))
    return ("app", t.get("id"))


def _ab_preclick_tokens(ctx: dict, mode: str, expect_tab: dict,
                        picked_targets: list[dict] | None = None,
                        raw_tokens_map: dict | None = None,
                        *, force: bool = False) -> set:
    bkey = expect_tab.get("bridgeKey")
    want_toks = _ab_tab_tokens(expect_tab)
    matched_formatted: dict | None = None
    matched_raw: dict | None = None
    if picked_targets is not None:
        toks = _ab_targets_token_set(picked_targets, bkey)
        for x in (picked_targets or []):
            if bkey and x.get("bridgeKey") and x.get("bridgeKey") != bkey:
                continue
            if want_toks and (_ab_tab_tokens(x) & want_toks):
                matched_formatted = x
        if mode == "chrome" and isinstance(raw_tokens_map, dict):
            toks.update(raw_tokens_map.get(bkey) or set())
            if not bkey:
                toks.update(raw_tokens_map.get(None) or set())
    elif (
        mode == "chrome"
        and bkey
        and _ab_targets is _ORIG_AB_TARGETS
        and _cb_call is _ORIG_CB_CALL
        and _cb_connect is _ORIG_CB_CONNECT
    ):
        try:
            rows = _cb_call("tabs", timeout=2.5, _max_attempts=1, _bridge=bkey) or []
        except Exception as exc:
            raise RuntimeError(f"Pre-click tab snapshot failed on bridge {bkey!r}: {exc}") from exc
        with _CB_POOL_LOCK:
            ent = _CB_POOL.get(bkey)
            pool_n = len(_CB_POOL)
        multi = (pool_n > 1) or (len(_cb_info_entries()) > 1)
        bpid = (ent or {}).get("pid")
        toks = set()
        for r in rows:
            rt = _cb_raw_row_tokens(r, bkey, bpid)
            toks.update(rt)
            if want_toks and (rt & want_toks):
                matched_raw = r
            row = _cb_format_target_row(r, bridge_key=bkey, bridge_pid=bpid, collide=False, multi=multi)
            if row is not None:
                rt_fmt = _ab_tab_tokens(row)
                toks.update(rt_fmt)
                if want_toks and (rt_fmt & want_toks):
                    matched_formatted = row
    else:
        ctx.pop("_last_raw_tokens", None)
        fresh = [x for x in _ab_targets(mode) if not bkey or x.get("bridgeKey") == bkey]
        toks = _ab_targets_token_set(fresh, bkey)
        for x in fresh:
            if want_toks and (_ab_tab_tokens(x) & want_toks):
                matched_formatted = x
        rmap = ctx.pop("_last_raw_tokens", None)
        if mode == "chrome" and isinstance(rmap, dict):
            toks.update(rmap.get(bkey) or set())
            if not bkey:
                toks.update(rmap.get(None) or set())
    tid_lbl = expect_tab.get("displayTabId") or expect_tab.get("tabId") or expect_tab.get("id")
    if mode == "chrome":
        if matched_formatted is None:
            if matched_raw is not None:
                raw_url = str(matched_raw.get("url") or "")
                raw_ttl = str(matched_raw.get("title") or "")
                tmp_row = {
                    **expect_tab,
                    "url": raw_url,
                    "title": raw_ttl,
                    "category": cu_helpers.classify_browser_tab(
                        raw_url, raw_ttl,
                        bool(matched_raw.get("audible")), bool(matched_raw.get("muted")),
                        matched_raw.get("windowType") or "normal",
                    ),
                }
                _cb_guard_tab(tmp_row, "click", force=force)
                raise RuntimeError(
                    f"Pre-click tab snapshot shows non-scriptable/unverified URL on target tab {tid_lbl!r}; aborting click"
                )
            raise RuntimeError(
                f"Pre-click tab snapshot did not contain target tab {tid_lbl!r}; "
                f"aborting click to prevent cross-tab popup misattribution"
            )
        _cb_guard_tab(matched_formatted, "click", force=force)
        if picked_targets is None:
            for k in ("url", "title", "category", "focused", "audible", "muted", "windowState", "windowFocused", "isAgentWindow"):
                if k in matched_formatted:
                    expect_tab[k] = matched_formatted[k]
            _cb_guard_tab(expect_tab, "click", force=force)
    elif want_toks and not (want_toks & toks):
        raise RuntimeError(
            f"Pre-click tab snapshot did not contain target tab {tid_lbl!r}; "
            f"aborting click to prevent cross-tab popup misattribution"
        )
    return toks


def _ab_bridge_targets_for_before(mode: str, bridge_key: str | None, *, expect_tab: dict | None = None) -> list[dict]:
    if (
        mode == "chrome"
        and bridge_key
        and _ab_targets is _ORIG_AB_TARGETS
        and _cb_call is _ORIG_CB_CALL
        and _cb_connect is _ORIG_CB_CONNECT
    ):
        try:
            rows = _cb_call("tabs", timeout=2.5, _max_attempts=1, _bridge=bridge_key) or []
        except Exception as exc:
            raise RuntimeError(f"Pre-click tab snapshot failed on bridge {bridge_key!r}: {exc}") from exc
        with _CB_POOL_LOCK:
            ent = _CB_POOL.get(bridge_key)
            pool_n = len(_CB_POOL)
        multi = (pool_n > 1) or (len(_cb_info_entries()) > 1)
        bpid = (ent or {}).get("pid")
        out = []
        for r in rows:
            row = _cb_format_target_row(r, bridge_key=bridge_key, bridge_pid=bpid, collide=False, multi=multi)
            if row is not None:
                out.append(row)
    else:
        out = [x for x in _ab_targets(mode) if not bridge_key or x.get("bridgeKey") == bridge_key]
    if expect_tab is not None:
        want_toks = _ab_tab_tokens(expect_tab)
        if want_toks and not any((_ab_tab_tokens(x) & want_toks) for x in out):
            tid_lbl = expect_tab.get("displayTabId") or expect_tab.get("tabId") or expect_tab.get("id")
            raise RuntimeError(
                f"Pre-click tab snapshot did not contain target tab {tid_lbl!r}; "
                f"aborting click to prevent cross-tab popup misattribution"
            )
    return out


def _ab_canonical_new_key(toks: set) -> tuple | None:
    if not toks:
        return None
    for x in toks:
        if isinstance(x, tuple) and len(x) == 3 and x[0] == "bk":
            return x
    for x in toks:
        if isinstance(x, tuple) and len(x) == 3 and x[0] == "pid":
            return x
    for x in toks:
        if isinstance(x, tuple) and len(x) == 2 and x[0] == "tid":
            return x
    strs = sorted(str(x) for x in toks)
    return ("id", strs[0])


def _ab_wait_new(mode: str, before: set, wait: float, expect_new: bool = True, quick: bool = False,
                 bridge_key: str | None = None) -> dict | None:
    seen_new_keys: set[tuple] = set()

    def _list_new() -> tuple[list[dict], int]:
        if (
            mode == "chrome"
            and bridge_key
            and _ab_targets is _ORIG_AB_TARGETS
            and _cb_call is _ORIG_CB_CALL
            and _cb_connect is _ORIG_CB_CONNECT
        ):
            try:
                rows = _cb_call("tabs", timeout=2.5, _max_attempts=1, _bridge=bridge_key) or []
            except Exception:
                return [], 0
            with _CB_POOL_LOCK:
                ent = _CB_POOL.get(bridge_key)
                pool_n = len(_CB_POOL)
            multi = (pool_n > 1) or (len(_cb_info_entries()) > 1)
            bpid = (ent or {}).get("pid")
            out = []
            raw_new_n = 0
            for r in rows:
                rt = _cb_raw_row_tokens(r, bridge_key, bpid)
                row = _cb_format_target_row(r, bridge_key=bridge_key, bridge_pid=bpid, collide=False, multi=multi)
                all_toks = set(rt)
                if row is not None:
                    all_toks.update(_ab_tab_tokens(row))
                if all_toks and not (all_toks & before):
                    raw_new_n += 1
                    ck = _ab_canonical_new_key(all_toks)
                    if ck is not None:
                        seen_new_keys.add(ck)
                    if row is not None:
                        out.append(row)
            return out, raw_new_n
        if mode == "chrome":
            _AB_CTX["chrome"].pop("_last_raw_tab_token_sets", None)
        targets = _ab_targets(mode)
        out = []
        for t in targets:
            if bridge_key and t.get("bridgeKey") != bridge_key:
                continue
            tt = _ab_tab_tokens(t)
            if tt and not (tt & before):
                out.append(t)
                ck = _ab_canonical_new_key(tt)
                if ck is not None:
                    seen_new_keys.add(ck)
        raw_new_n = len(out)
        if mode == "chrome":
            rsets_map = _AB_CTX["chrome"].pop("_last_raw_tab_token_sets", None)
            if isinstance(rsets_map, dict):
                rsets = rsets_map.get(bridge_key) if bridge_key else rsets_map.get(None)
                if rsets is not None:
                    cnt = 0
                    for rs in rsets:
                        if rs and not (rs & before):
                            cnt += 1
                            ck = _ab_canonical_new_key(rs)
                            if ck is not None:
                                seen_new_keys.add(ck)
                    raw_new_n = max(raw_new_n, cnt)
        return out, raw_new_n

    def _check_poll() -> tuple[dict | None, bool]:
        cands, raw_new_n = _list_new()
        if not expect_new and (len(cands) > 1 or raw_new_n > 1 or len(seen_new_keys) > 1):
            return None, True
        if not cands:
            return None, False
        return cands[-1], True

    if quick:
        _sleep(0.02)
        picked, _ = _check_poll()
        return picked
    eff_wait = float(wait) if expect_new else min(float(wait), 0.18)
    _sleep(min(0.06, eff_wait))
    picked, done = _check_poll()
    if done:
        return picked
    deadline = time.time() + max(0.0, eff_wait - 0.06)
    interval = 0.05 if not expect_new else 0.1
    while time.time() < deadline:
        _sleep(interval)
        picked, done = _check_poll()
        if done:
            return picked
    return None


class _ABUi:
    """CDP session on one Antigravity window page. Presses only fixed side-panel UI controls (New tab,
    Browser card, tab Close button, app Ctrl+T) using CDP input events: zero desktop focus steal."""

    def __init__(self, page: dict):
        from websockets.sync.client import connect
        self.ws = connect(page["webSocketDebuggerUrl"], max_size=16 * 1024 * 1024, open_timeout=5)
        self.seq = itertools.count(1)
        self.cdp("Emulation.setFocusEmulationEnabled", enabled=True)

    @staticmethod
    def pages() -> list[dict]:
        import urllib.request
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{_ab_port()}/json/list", timeout=5) as r:
                return [t for t in json.load(r) if t.get("type") == "page"
                        and t["url"].startswith(("https://127.0.0.1", "http://127.0.0.1"))]
        except OSError:
            return []

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass

    def cdp(self, method, **params):
        n = next(self.seq)
        self.ws.send(json.dumps({"id": n, "method": method, "params": params}))
        deadline = time.time() + 10
        while True:
            m = json.loads(self.ws.recv(timeout=max(0.1, deadline - time.time())))
            if m.get("id") == n:
                return m.get("result", {})

    def center(self, css: str):
        r = self.cdp("Runtime.evaluate", returnByValue=True, expression=(
            f"(() => {{ const e = document.querySelector({json.dumps(css)}); if (!e) return null; "
            f"const r = e.getBoundingClientRect(); return r.width > 0 ? [r.x + r.width / 2, r.y + r.height / 2] "
            f": null; }})()"))
        return (r.get("result") or {}).get("value")

    def move(self, xy):
        self.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=xy[0], y=xy[1])

    def new_tab_key(self) -> None:
        for kind in ("rawKeyDown", "keyUp"):
            self.cdp("Input.dispatchKeyEvent", type=kind, key="t", code="KeyT", windowsVirtualKeyCode=84, modifiers=2)

    def press(self, css: str, wait: float) -> bool:
        xy, deadline = None, time.time() + wait
        while xy is None and time.time() < deadline:
            xy = self.center(css)
            if xy is None:
                _sleep(0.2)
        if xy is None:
            return False
        self.move(xy)
        for kind in ("mousePressed", "mouseReleased"):
            self.cdp("Input.dispatchMouseEvent", type=kind, x=xy[0], y=xy[1], button="left", clickCount=1)
        return True


def _ab_ui_new_tab() -> dict | None:
    before = {t["id"] for t in _ab_targets("app")}
    for pg in _ABUi.pages():
        ui = None
        try:
            ui = _ABUi(pg)
            tid = lambda x: f"[data-testid={x}]"  # noqa: E731
            if ui.center(tid(AB_UI_BROWSER)) is None and ui.center(tid(AB_UI_NEW_TAB)) is None:
                _sleep(0.2)
            if ui.center(tid(AB_UI_BROWSER)) is None and ui.center(tid(AB_UI_NEW_TAB)) is None:
                toggle_css = tid(AB_UI_TOGGLE)
                if ui.center(toggle_css) is not None:
                    expanded = ui.cdp("Runtime.evaluate", returnByValue=True, expression=(
                        f"(() => {{ const e = document.querySelector({json.dumps(toggle_css)}); "
                        f"if (!e) return false; "
                        f"if (e.getAttribute('aria-expanded') === 'true' || e.getAttribute('aria-pressed') === 'true') return true; "
                        f"if (e.classList && (e.classList.contains('checked') || e.classList.contains('active'))) return true; "
                        f"return !!document.querySelector('[data-testid=\"side-panel-header\"], .auxiliary-bar-part:not([style*=\"display: none\"]) webview'); }})()"
                    )).get("result", {}).get("value")
                    if not expanded and ui.press(toggle_css, 0.6):
                        poll_end = time.time() + 0.8
                        while time.time() < poll_end:
                            if ui.center(tid(AB_UI_BROWSER)) is not None or ui.center(tid(AB_UI_NEW_TAB)) is not None:
                                break
                            _sleep(0.15)
            if ui.center(tid(AB_UI_BROWSER)) is None:
                if not (ui.center(tid(AB_UI_NEW_TAB)) and ui.press(tid(AB_UI_NEW_TAB), 1)):
                    ui.new_tab_key()
                _sleep(0.6)
            if ui.press(tid(AB_UI_BROWSER), 3):
                new = _ab_wait_new("app", before, 8)
                if new:
                    return new
        except Exception:
            continue
        finally:
            if ui:
                ui.close()
    return None


def _ab_ui_close_tab(ctx: dict, t: dict) -> bool:
    title = _ab_eval(ctx, t, "document.title", 5, read_only=True) or ""
    for pg in _ABUi.pages():
        ui = None
        try:
            ui = _ABUi(pg)
            css = "[data-agy-close='1']"
            tab_btn = ui.cdp("Runtime.evaluate", returnByValue=True, expression=(
                "(t => { const n = s => (s || '').replace(/\\s+/g, ' ').trim(); t = n(t);"
                " document.querySelectorAll('[data-agy-close]').forEach(e => e.removeAttribute('data-agy-close'));"
                " const all = [...document.querySelectorAll('[aria-label^=\"Close \"], [aria-label^=\"Đóng \"]')];"
                " const matchPrefix = p => all.find(e => n(e.getAttribute('aria-label')) === p + t)"
                "   || all.find(e => t && n(e.getAttribute('aria-label')).startsWith(p + t.slice(0, 40)));"
                " const c = matchPrefix('Close ') || matchPrefix('Đóng ');"
                " const b = c && c.closest('button'); if (!b) return null; c.setAttribute('data-agy-close', '1');"
                " const r = b.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })"
                f"({json.dumps(title)})")).get("result", {}).get("value")
            if not tab_btn:
                continue
            ui.move(tab_btn)
            _sleep(0.2)
            if ui.press(css, 2):
                deadline = time.time() + 4
                while time.time() < deadline:
                    if all(x["id"] != t["id"] for x in _ab_targets("app")):
                        return True
                    _sleep(0.25)
        except Exception:
            continue
        finally:
            if ui:
                ui.close()
    return False


def _cb_new_tab(url: str, isolate: bool = False, new_window: bool = False,
                bridge_key: str | None = None) -> dict:
    # Open about:blank and attach debugger (Network/Runtime/FocusEmulation) BEFORE navigating so initial page requests & logs are captured.
    fg0 = int(u32.GetForegroundWindow() or 0) if (isolate or new_window) else 0
    extra = {"_bridge": bridge_key} if bridge_key else {}
    created = _cb_call("create", url="about:blank", active=False, isolate=bool(isolate),
                       newWindow=bool(new_window), **extra)
    if fg0 and created.get("newWindow"):
        try:
            _sleep(0.05)
            fg1 = int(u32.GetForegroundWindow() or 0)
            if fg1 and fg1 != fg0:
                u32.SetForegroundWindow(fg0)
        except Exception:
            pass
    tab_id = created["tabId"]
    used_bkey = bridge_key or _CB.get("key")
    with _CB_POOL_LOCK:
        used_pid = (_CB_POOL.get(used_bkey) or {}).get("pid") if used_bkey else None
        pool_n = len(_CB_POOL)
    multi = (pool_n > 1) or (len(_cb_info_entries()) > 1)
    if used_bkey:
        if multi:
            _CB_TAB_BRIDGE.pop(int(tab_id), None)
        else:
            _CB_TAB_BRIDGE[int(tab_id)] = used_bkey
        if created.get("windowId") is not None:
            _CB_WIN_BRIDGE[int(created["windowId"])] = used_bkey
    _cb_own(add=tab_id, bridge_pid=used_pid)
    stub_id = f"chrome:{used_pid}:{tab_id}" if (multi and used_pid) else f"chrome:{tab_id}"
    stub = {"kind": "chrome", "id": stub_id, "tabId": tab_id, "url": "about:blank",
            "title": "", "focused": False, "attached": False, "windowId": created.get("windowId"),
            "isAgentWindow": bool(isolate or new_window), "windowState": "normal"}
    if used_bkey:
        stub["bridgeKey"] = used_bkey
    if used_pid:
        stub["bridgePid"] = used_pid
    if multi and used_pid:
        stub["displayTabId"] = f"{used_pid}:{tab_id}"
    _ab_prep(_AB_CTX["chrome"], stub, "chrome")
    _ab_cdp(_AB_CTX["chrome"], stub, "Page.navigate", url=url)
    deadline = time.time() + 10
    while time.time() < deadline:
        for t in _cb_targets():
            if t["tabId"] == tab_id and (not used_bkey or not t.get("bridgeKey") or t.get("bridgeKey") == used_bkey):
                return t
        _sleep(0.05)
    return {
        **stub,
        "url": url,
        "attached": True,
        "category": cu_helpers.classify_browser_tab(url, "", False, False, "normal"),
    }


def _ab_new_tab(ctx: dict, mode: str, url: str, isolate: bool = False, new_window: bool = False,
                bridge_key: str | None = None) -> dict | None:
    if mode == "chrome":
        return _cb_new_tab(url, isolate=isolate, new_window=new_window, bridge_key=bridge_key)
    new = _ab_ui_new_tab()
    if new:
        _ab_prep(ctx, new, mode)
        _ab_cdp(ctx, new, "Page.navigate", url=url)
        return new
    targets = _ab_targets(mode)
    if not targets:
        raise RuntimeError(AB_NO_TAB)
    t = _ab_pick(ctx, mode, None)
    if not t["url"].startswith("http") or not _ab_shown(ctx, t):
        return None
    before = {x["id"] for x in targets}
    try:
        _ab_eval(ctx, t, "(u => { const a = document.createElement('a'); a.href = u; a.target = '_blank'; a.rel = 'noopener'; "
                         "a.textContent = 'open'; a.style.cssText = 'position:fixed;left:0;top:0;width:12px;height:12px;"
                         "z-index:2147483647;opacity:0.01'; a.id = '__agy_newtab'; document.documentElement.appendChild(a);"
                         f" }})({json.dumps(url)})")
        _ab_mouse(ctx, t, 6, 6)
    finally:
        try:
            _ab_eval(ctx, t, "document.getElementById('__agy_newtab')?.remove()")
        except Exception:
            pass
    return _ab_wait_new(mode, before, 5)


def _ab_prep(ctx: dict, t: dict, mode: str) -> bool:
    if t.get("kind") == "chrome" and not t.get("attached"):
        ctx["emu"].discard(t["id"])
    if t["id"] in ctx["emu"]:
        return False
    try:
        _ab_cdp(ctx, t, "Emulation.setFocusEmulationEnabled", 3, enabled=True)
        if mode == "chrome":
            t["attached"] = True
    except Exception:
        pass
    if mode == "chrome":
        ctx["emu"].add(t["id"])
        return True
    for dom in ("Page.enable", "Runtime.enable", "Log.enable", "Network.enable"):
        try:
            _ab_cdp(ctx, t, dom, 1.8)
        except Exception:
            pass
    ctx["emu"].add(t["id"])
    return True


_ORIG_AB_PREP = _ab_prep


def _ab_shown(ctx: dict, t: dict) -> bool:
    if t.get("kind") == "chrome":
        return True
    try:
        _ab_prep(ctx, t, "app")
        n0 = _ab_eval(ctx, t, "(() => { if (window.__agyIn === undefined) { window.__agyIn = 0; addEventListener("
                              "'mousemove', () => window.__agyIn++, true); } return window.__agyIn; })()", 3)
        _ab_cdp(ctx, t, "Input.dispatchMouseEvent", 3, type="mouseMoved", x=1, y=1)
        _ab_cdp(ctx, t, "Input.dispatchMouseEvent", 3, type="mouseMoved", x=2, y=2)
        return (_ab_eval(ctx, t, "window.__agyIn", 3) or 0) > (n0 or 0)
    except Exception:
        return False


def _ab_pick(ctx: dict, mode: str, tab, force: bool = False) -> dict:
    force = _as_bool(force, False)
    targets = _ab_targets(mode)
    ctx["_last_targets"] = targets
    if not targets:
        raise RuntimeError("No browser tab is open: start with action='open' and a url")
    if tab is not None:
        if mode == "chrome" and any(t.get("partialMulti") for t in targets):
            raise RuntimeError(
                f"Ambiguous positional tab={tab!r} while another Chrome profile did not answer; "
                f"pass full tab_id='<pid>:<tabId>' from action='tabs'"
            )
        if not 0 <= int(tab) < len(targets):
            raise RuntimeError(f"tab {tab} out of range (0..{len(targets) - 1}); action='tabs' lists them")
        return targets[int(tab)]
    if mode == "chrome":
        last_t = next((t for t in targets if t["id"] == ctx["last"]), None)
        blocked_cats = ("CALLING", "BANKING", "PRIVATE_CHAT")
        if last_t and (force or last_t.get("category") not in blocked_cats):
            return last_t
        safe = [t for t in targets if t.get("category") not in ("CALLING", "BANKING", "PRIVATE_CHAT", "EMAIL")]
        if safe:
            return (next((t for t in safe if t.get("isAgentWindow")), None)
                    or next((t for t in safe if not t.get("focused")), None)
                    or safe[-1])
        if force:
            return next((t for t in targets if t.get("focused")), targets[-1])
        raise PermissionError(
            "All open Chrome tabs are calling/private/banking/email tabs. Use action='open' (opens an isolated "
            "window/tab) or pass explicit tab=N / ask the user first."
        )
    last_t = next((t for t in targets if t["id"] == ctx["last"]), None)
    if last_t:
        try:
            if _ab_eval(ctx, last_t, "document.visibilityState === 'visible'", 1.5, read_only=True):
                return last_t
        except Exception:
            pass
    for t in targets:
        if _ab_shown(ctx, t):
            return t
    return last_t or targets[-1]


def _ab_pick_by_id(ctx: dict, mode: str, tab_id: int | str) -> dict:
    if isinstance(tab_id, bool) or not isinstance(tab_id, (int, str)):
        raise ValueError(f"Invalid tab_id={tab_id!r}")
    if isinstance(tab_id, int) and tab_id < 0:
        raise ValueError(f"Invalid tab_id={tab_id!r}")
    want = str(tab_id).strip()
    if not want or any(ch.isspace() for ch in want) or want == "chrome:" or want.startswith(":") or want.endswith(":"):
        raise RuntimeError(f"Tab with tab_id={tab_id!r} not found (invalid empty tab_id; call action='tabs' to list open tabs)")
    m_pid = re.match(r"^(?:chrome:)?(\d+):(\d+)$", want)
    if (
        m_pid
        and mode == "chrome"
        and _ab_targets is _ORIG_AB_TARGETS
        and _cb_call is _ORIG_CB_CALL
        and _cb_connect is _ORIG_CB_CONNECT
    ):
        want_pid, want_tid = int(m_pid.group(1)), int(m_pid.group(2))
        bridges = _cb_connect_all()
        if not bridges:
            raise RuntimeError(_cb_diagnose_error())
        ordered = sorted(bridges, key=lambda x: (x.get("pid") or 0, x.get("port") or 0))
        b = next((x for x in ordered if int(x.get("pid") or 0) == want_pid), None)
        if b is None:
            raise RuntimeError(f"Tab with tab_id={tab_id!r} not found (profile pid={want_pid} is not connected; call action='tabs' to list open tabs)")
        multi = (len(ordered) > 1) or (len(_cb_info_entries()) > 1)
        ptag = f"P{ordered.index(b) + 1}" if multi else ""
        try:
            rows = _cb_call("tabs", timeout=2.5, _max_attempts=1, _bridge=b["key"]) or []
        except Exception as exc:
            raise RuntimeError(f"Tab with tab_id={tab_id!r} not found (profile pid={want_pid} did not answer: {exc})") from exc
        formatted_rows = []
        raw_toks: set = set()
        picked = None
        for r in rows:
            raw_toks.update(_cb_raw_row_tokens(r, b["key"], b.get("pid")))
            row = _cb_format_target_row(r, bridge_key=b["key"], bridge_pid=b.get("pid"), profile_tag=ptag, collide=False, multi=multi)
            if row is not None:
                formatted_rows.append(row)
                if int(r.get("tabId") or -1) == want_tid:
                    picked = row
        ctx["_last_targets"] = formatted_rows
        ctx["_last_raw_tokens"] = {b["key"]: raw_toks, None: set(raw_toks)}
        if picked is not None:
            return picked
        raise RuntimeError(f"Tab with tab_id={tab_id!r} not found (closed or invalid; call action='tabs' to list open tabs)")
    targets = _ab_targets(mode)
    ctx["_last_targets"] = targets
    if not targets:
        raise RuntimeError("No browser tab is open: start with action='open' and a url")
    if m_pid:
        want_pid, want_tid = int(m_pid.group(1)), int(m_pid.group(2))
        for t in targets:
            if int(t.get("bridgePid") or 0) == want_pid and int(t.get("tabId") or -1) == want_tid:
                return t
            if str(t.get("displayTabId", "")) == f"{want_pid}:{want_tid}" or str(t.get("id", "")) == f"chrome:{want_pid}:{want_tid}":
                return t
        raise RuntimeError(f"Tab with tab_id={tab_id!r} not found (closed or profile offline; call action='tabs' to list open tabs)")
    if mode == "chrome" and any(t.get("partialMulti") for t in targets):
        raise RuntimeError(
            f"Ambiguous bare tab_id={tab_id!r} while another Chrome profile did not answer; "
            f"pass full '<pid>:<tabId>' from action='tabs'"
        )
    bare = want.split(":", 1)[1].strip() if want.startswith("chrome:") else want
    if not bare:
        raise RuntimeError(f"Tab with tab_id={tab_id!r} not found (invalid empty tab_id; call action='tabs' to list open tabs)")
    matched = [
        t for t in targets
        if (
            (t.get("displayTabId") and str(t["displayTabId"]) == want)
            or (t.get("tabId") is not None and str(t["tabId"]) == want)
            or (t.get("id") and str(t["id"]) == want)
            or (want.startswith("chrome:") and (
                (t.get("displayTabId") and str(t["displayTabId"]) == bare)
                or (t.get("tabId") is not None and str(t["tabId"]) == bare)
            ))
        )
    ]
    if len(matched) == 1:
        return matched[0]
    if len(matched) > 1:
        opts = ", ".join(
            f"{t.get('profileTag') or 'P?'} tab_id={t.get('displayTabId') or (str(t.get('bridgePid') or 0) + ':' + str(t.get('tabId')))!r}"
            for t in matched
        )
        raise RuntimeError(
            f"Ambiguous tab_id={tab_id!r} matches {len(matched)} Chrome profiles ({opts}); "
            f"pass full '<pid>:<tabId>' from action='tabs'"
        )
    raise RuntimeError(f"Tab with tab_id={tab_id!r} not found (closed or invalid; call action='tabs' to list open tabs)")


def _ab_resolve_tab(ctx: dict, mode: str, tab, tab_id: int | str | None, force: bool = False) -> dict:
    force = _as_bool(force, False)
    if tab_id is not None:
        return _ab_pick_by_id(ctx, mode, tab_id)
    return _ab_pick(ctx, mode, tab, force=force)


_CB_READ_ACTIONS = {"snapshot", "read", "logs", "screenshot", "wait"}
_CB_WRITE_ACTIONS = {"click", "hover", "type", "select", "upload", "dialog", "press", "scroll",
                     "back", "forward", "reload", "close", "eval", "activate", "open", "viewport"}


def _safe_url_origin_label(raw_u: str) -> str:
    clean_u = cu_helpers._clean_url_for_classify(str(raw_u or ""))
    if not clean_u:
        return ""
    try:
        sch, h_clean, _ = cu_helpers.canonicalize_url_for_classify(clean_u)
        if sch in ("http", "https") and h_clean:
            h_s = f"[{h_clean}]" if ":" in h_clean else h_clean
            sp = urllib.parse.urlsplit(cu_helpers._normalize_special_url_slashes(clean_u))
            try:
                p_val = sp.port
                p_s = f":{p_val}" if p_val else ""
            except ValueError:
                p_s = ""
            return f"{sch}://{h_s}{p_s}"
        if sch in ("about", "file", "chrome", "edge", "devtools", "chrome-extension", "moz-extension", "data", "blob"):
            return f"{sch}:"
    except Exception:
        return ""
    return ""


def _safe_tab_diag_label(t: dict) -> str:
    tid = t.get("displayTabId") if t.get("displayTabId") is not None else (
        t.get("tabId") if t.get("tabId") is not None else t.get("id")
    )
    tid_part = f"tab_id={tid}" if tid is not None else "tab"
    host_lbl = _safe_url_origin_label(str(t.get("url") or ""))
    return f"{tid_part} ({host_lbl})" if host_lbl else tid_part


def _cb_guard_tab(t: dict, action: str, force: bool = False) -> None:
    """Protect the user's active call, banking/password, private chat, and audible/focused Chrome tabs."""
    force = _as_bool(force, False)
    if action in ("done", "tabs", "downloads") or force:
        return
    if action == "screenshot" and t.get("windowState") == "minimized" and not t.get("isAgentWindow"):
        raise RuntimeError("Target Chrome window is minimized (compositor paused, screenshot would hang). "
                           "Use action='snapshot' or action='read', or action='activate' first.")
    cat = t.get("category") or cu_helpers.classify_browser_tab(
        t.get("url", ""), t.get("title", ""), bool(t.get("audible")), bool(t.get("muted")), t.get("windowType", "normal")
    )
    ttl_lbl = _safe_tab_diag_label(t)
    if cat == "CALLING":
        raise PermissionError(
            f"[CALLING:BLOCKED] Tab {ttl_lbl} is an active call/meeting. Do NOT touch or disrupt it; complete any "
            f"independent work elsewhere, add this task to your report, and ask when the user is free (or force=true)."
        )
    if cat == "BANKING":
        raise PermissionError(
            f"[BANKING:BLOCKED] Tab {ttl_lbl} is a banking/payment/password page. Paused for user confirmation (force=true to override)."
        )
    if cat == "AUTH" and action not in {"snapshot", "read", "wait"}:
        raise PermissionError(
            f"[AUTH:BLOCKED] Login/2FA tab {ttl_lbl} paused. Ask user or pass force=true to capture/interact."
        )
    if t.get("isAgentWindow") and cat not in ("CALLING", "BANKING", "PRIVATE_CHAT", "EMAIL"):
        return
    pres = _user_presence()
    thresh = int(os.environ.get("AGY_CU_PRESENCE_MS", "2500") or 0)
    user_active_here = bool(
        t.get("focused") and thresh > 0 and pres["fg_proc"] in BROWSER_EXES
        and pres["idle_ms"] is not None and pres["idle_ms"] < thresh
    )
    if cat == "PRIVATE_CHAT":
        if user_active_here or (t.get("focused") and action not in _CB_READ_ACTIONS):
            raise PermissionError(
                f"[PRIVATE_CHAT:PAUSE] User is active/viewing private chat {ttl_lbl}. Pause chat-related steps, finish "
                f"independent work, and ask the user when ready (force=true after confirmation)."
            )
        if action in _CB_WRITE_ACTIONS:
            raise PermissionError(
                f"[PRIVATE_CHAT:PAUSE] Writing/clicking inside private chat {ttl_lbl} is paused until user confirms (force=true)."
            )
    elif cat == "AUTH" and action not in {"snapshot", "read", "wait"}:
        raise PermissionError(
            f"[AUTH:BLOCKED] Login/2FA tab {ttl_lbl} paused. Ask user or pass force=true to capture/interact."
        )
    elif cat == "EMAIL":
        if user_active_here:
            raise PermissionError(
                f"[USER_BUSY] User is actively working in email tab {ttl_lbl}. Pause or open an isolated tab."
            )
        if action in (_CB_WRITE_ACTIONS - {"scroll"}):
            raise PermissionError(
                f"[EMAIL:CONFIRM] Action '{action}' on {ttl_lbl} requires user confirmation (pass force=true after asking)."
            )
    if t.get("focused") and not cu_helpers.is_local_or_test_url(t.get("url", "")):
        if t.get("audible") and not t.get("muted") and action in _CB_WRITE_ACTIONS:
            raise PermissionError(
                f"[AUDIBLE:PAUSE] User's active tab {ttl_lbl} is playing audio/video. Use action='open' (isolated tab/window) "
                f"instead of writing into this tab (or force=true)."
            )
        if action in {"open", "close", "reload", "back", "forward"}:
            raise PermissionError(
                f"[USER_HERE:PAUSE] Tab {ttl_lbl} is the active tab the user is looking at. Pass new_tab=true to leave it "
                f"intact (or force=true)."
            )


def _ab_wait_load(ctx: dict, t: dict, timeout: float = 15.0) -> None:
    _sleep(0.05)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if _ab_eval(ctx, t, "document.readyState", 3, read_only=True) in ("interactive", "complete"):
                return
        except Exception:
            pass
        _sleep(0.08)


def _is_valid_url_host(netloc: str, host: str | None, *, allow_port: bool = True) -> bool:
    import ipaddress
    if not host:
        return False
    if any(ch.isspace() or ord(ch) < 32 or (0x7F <= ord(ch) <= 0x9F) for ch in host) or any(
        ch.isspace() or ord(ch) < 32 or (0x7F <= ord(ch) <= 0x9F) for ch in netloc
    ):
        return False
    if ":" in host or "[" in netloc or "]" in netloc:
        if "%" in host or "%" in netloc:
            return False
        nl = netloc.lower()
        hl = host.lower()
        if not allow_port:
            if nl != f"[{hl}]":
                return False
        else:
            hp = nl.rsplit("@", 1)[-1]
            if not (hp == f"[{hl}]" or (hp.startswith(f"[{hl}]:") and hp[len(hl) + 3:].isdigit())):
                return False
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return False
        return True
    if not allow_port and (":" in netloc or "@" in netloc):
        return False
    if host.startswith(".") or ".." in host:
        return False
    if cu_helpers._UNICODE_DOT_RE.search(host) or cu_helpers._UNICODE_DOT_RE.search(netloc.rsplit("@", 1)[-1]):
        return False
    if any(ord(c) < 0x80 and not (c.isalnum() or c in ".-_") for c in host) or any(c in host for c in "\uff00\ufffd"):
        return False
    h_clean = host[:-1] if host.endswith(".") else host
    if not h_clean:
        return False
    if not h_clean.isascii():
        for _lbl in h_clean.split("."):
            if not _lbl:
                return False
            if not _lbl.isascii():
                try:
                    _enc = _lbl.encode("idna")
                except Exception:
                    return False
                if not _enc or len(_enc) > 63:
                    return False
    last_lbl = h_clean.rsplit(".", 1)[-1]
    if re.match(r"^[0-9.]+$", h_clean) or last_lbl.isdigit() or re.match(r"^0x[0-9a-f]*$", last_lbl):
        try:
            ipaddress.IPv4Address(h_clean)
        except ValueError:
            return False
    return True


def _is_valid_browser_url(val, mode: str = "chrome") -> bool:
    if not isinstance(val, str) or not val:
        return False
    if any(ch.isspace() or ord(ch) < 32 or (0x7F <= ord(ch) <= 0x9F) for ch in val):
        return False
    try:
        sp = urllib.parse.urlsplit(val)
    except ValueError:
        return False
    scheme = (sp.scheme or "").lower()
    if scheme in ("http", "https"):
        if "\\" in val or not sp.netloc or not sp.hostname or sp.netloc.endswith(":"):
            return False
        try:
            _ = sp.port
        except ValueError:
            return False
        return _is_valid_url_host(sp.netloc, sp.hostname, allow_port=True)
    if scheme == "file":
        if ("\\" in val) or not val.lower().startswith("file://") or not sp.path.startswith("/"):
            return False
        if sp.netloc:
            return _is_valid_url_host(sp.netloc, sp.hostname, allow_port=False)
        return True
    if mode != "chrome":
        if scheme in ("about", "blob"):
            return bool(sp.path)
        if scheme == "data":
            return "," in (sp.path or "")
    return False


def _ab_state(ctx: dict, t: dict, *, redact_url: bool = False) -> str:
    tid_val = t.get("displayTabId") if t.get("displayTabId") is not None else (
        t.get("tabId") if t.get("tabId") is not None else t.get("id")
    )
    tid_s = f" tab_id={tid_val}" if tid_val is not None else ""
    st_mode = "chrome" if t.get("kind") == "chrome" else "app"
    try:
        info = _ab_eval(ctx, t, "[document.title, location.href]", 5, read_only=True)
        if not (isinstance(info, list) and len(info) == 2 and _is_valid_browser_url(info[1], st_mode)):
            return f"[tab{tid_s}: (loading)]"
        raw_u = info[1].strip()
        eff_cat = _tab_effective_protected_cat(raw_u, info[0])
        safe_u = _redact_tab_url_with_cat(raw_u, eff_cat)
        u = safe_u if len(safe_u) <= 140 else safe_u[:137] + "..."
        if redact_url or eff_cat in ("CALLING", "BANKING"):
            return f"[tab{tid_s}: {u}]"
        safe_ttl = _sanitize_display_title(info[0], raw_u, eff_cat)[:80]
        return f"[tab{tid_s}: '{safe_ttl}' {u}]"
    except Exception:
        return f"[tab{tid_s}: (loading)]"


_ORIG_AB_STATE = _ab_state


def _ab_url(url: str) -> str:
    url = url.strip()
    if re.match(r"^[a-zA-Z]:(?:\\|/(?![/\\]))", url):
        return Path(url).as_uri()
    if re.match(r"^(?:https?|file|about|data|blob):", url, re.I):
        return url
    if re.match(r"^(?:localhost|(?:[a-zA-Z0-9-]+[.\u3002\uff0e\uff61])+[a-zA-Z0-9-]+|\[[0-9a-fA-F:]+\])[.\u3002\uff0e\uff61]*:\d+(?:[/?#]|$)", url, re.I):
        return "https://" + url
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", url):
        return url
    return "https://" + url


def _preflight_nav_url(raw_u, *, tool_label: str, mode: str = "chrome",
                       check_protected: bool = False, force: bool = False) -> str:
    force_b = _as_bool(force, False)
    if not isinstance(raw_u, str) or not raw_u.strip():
        raise ValueError(f"{tool_label} needs url")
    if raw_u != raw_u.strip() or any(ord(ch) < 32 or (0x7F <= ord(ch) <= 0x9F) for ch in raw_u):
        raise ValueError(f"{tool_label}: invalid url={_redact_url_arg_for_diag(raw_u)!r}")
    full_u = _ab_url(raw_u)
    if not _is_valid_browser_url(full_u, mode):
        raise ValueError(f"{tool_label}: invalid url={_redact_url_arg_for_diag(raw_u)!r}")
    if check_protected and not force_b:
        dest_cat = cu_helpers.classify_browser_tab(full_u, "")
        if dest_cat in ("CALLING", "BANKING"):
            raise PermissionError(
                f"[{dest_cat}:BLOCKED] Opening banking/call destination "
                f"{(_safe_url_origin_label(full_u) or '<redacted>')!r} requires user confirmation (pass force=true)."
            )
    return full_u


def _ab_mouse(ctx: dict, t: dict, x: float, y: float, button: str = "left", count: int = 1) -> None:
    cmds = [{"method": "Input.dispatchMouseEvent", "params": {"type": "mouseMoved", "x": x, "y": y}}]
    for c in range(1, max(1, min(int(count), 3)) + 1):
        cmds.append({"method": "Input.dispatchMouseEvent", "params": {"type": "mousePressed", "x": x, "y": y, "button": button, "clickCount": c}})
        cmds.append({"method": "Input.dispatchMouseEvent", "params": {"type": "mouseReleased", "x": x, "y": y, "button": button, "clickCount": c}})
    _ab_cdp_batch(ctx, t, cmds)


def _ab_key(ctx: dict, t: dict, combo: str) -> None:
    parts = [p for p in re.split(r"[+\s]+", combo.strip()) if p]
    mods = sum(AB_MODS.get(p.lower(), 0) for p in parts[:-1])
    k = parts[-1]
    key, code = AB_KEYS.get(k.lower(), (k, ord(k.upper()) if len(k) == 1 else 0))
    text = key if len(key) == 1 and not mods & 7 else ""
    base = {"key": key, "windowsVirtualKeyCode": code, "modifiers": mods}
    _ab_cdp_batch(ctx, t, [
        {"method": "Input.dispatchKeyEvent", "params": {"type": "keyDown" if text else "rawKeyDown", "text": text, **base}},
        {"method": "Input.dispatchKeyEvent", "params": {"type": "keyUp", **base}},
    ])


def _ab_resolve_target(ctx: dict, t: dict, ref: int | None, selector: str | None, text: str | None,
                       index: int | None = None, focus: bool = False) -> dict:
    if ref is not None:
        hit = _ab_eval(ctx, t, f"{cu_helpers.AB_RESOLVE_REF_JS}({json.dumps({'ref': int(ref), 'focus': focus})})")
        if isinstance(hit, dict) and hit.get("error"):
            raise RuntimeError(f"ref={ref}: {hit['error']} (call action='snapshot' again)")
        return hit
    if selector or text:
        idx_val = int(index) if index is not None else None
        hit = _ab_eval(ctx, t, f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'selector': selector, 'text': text, 'index': idx_val, 'focus': focus})})")
        if not hit:
            raise RuntimeError(f"Nothing visible matches {selector or text!r} (try action='snapshot')")
        return hit
    raise ValueError("Provide ref, selector, or text")


def _ab_format_snapshot(snap: dict, dialog_info: dict | None, max_chars: int) -> str:
    if isinstance(snap, dict) and snap.get("error"):
        raise RuntimeError(snap["error"])
    lines = []
    if dialog_info:
        lines.append(f"[ALERT/CONFIRM DIALOG OPEN ({dialog_info.get('type')}): {dialog_info.get('message')!r} -> use action='dialog']")
    items = snap.get("items") or []
    for it in items:
        flags = []
        if it.get("disabled"):
            flags.append("disabled")
        if it.get("readonly"):
            flags.append("readonly")
        if it.get("checked") is True:
            flags.append("checked")
        if it.get("expanded") is True:
            flags.append("expanded")
        if it.get("inFrame"):
            flags.append("iframe")
        if it.get("occluded"):
            flags.append(f"occluded:{it['occluded']}")
        kind = f"{it['tag']}[{it['type']}]" if it.get("type") else it["tag"]
        if it.get("role"):
            kind += f"({it['role']})"
        nm = f" {it['name']!r}" if it.get("name") else ""
        val = f" val={it['value']!r}" if it.get("value") not in (None, "") else ""
        opts = f" opts={it['options'][:8]}" if it.get("options") else ""
        id_s = f" #{it['id']}" if it.get("id") else ""
        flg = f" [{' '.join(flags)}]" if flags else ""
        lines.append(f"[{it['ref']}] {kind}{id_s}{nm}{val}{opts}{flg}")
    if not items:
        lines.append("(no visible interactive elements matched)")
    body = "\n".join(lines)
    if len(body) > max_chars:
        body = body[:max_chars] + f"\n... [truncated to {max_chars} chars; pass selector or query text to narrow]"
    return body


def _ab_screenshot(ctx: dict, mode: str, t: dict, max_dim: int, region, som: bool,
                   full_page: bool = False, include_state: bool = True) -> list:
    if region is not None:
        _validate_box4(region, "region")
    from PIL import Image
    tid = t["id"]
    prev = ctx["shots"].get(tid)
    if region is not None and not som and not full_page and prev is not None:
        crop_full, show_img, new_raw_origin, new_scale = cu_helpers.crop_region_pil(
            prev["img"], region, prev["raw_origin"], prev["scale"], max_dim
        )
        css_per_img_px = prev["css_per_img_px"]
        stored_img = crop_full
        injected = False
    else:
        injected = False
        try:
            if som:
                snap = _ab_eval(
                    ctx, t,
                    f"{cu_helpers.SOM_SNAPSHOT_AND_MARK_JS}({json.dumps({'startRef': ctx['next_ref'], 'maxElements': 80})})",
                )
                if isinstance(snap, dict) and snap.get("nextRef"):
                    ctx["next_ref"] = int(snap["nextRef"])
                boxes = (snap.get("items") or []) if isinstance(snap, dict) else []
                injected = bool(snap.get("marked", len(boxes) > 0)) if isinstance(snap, dict) else False
            shot_kw: dict = {"format": "png"}
            if mode == "chrome":
                shot_kw["fromSurface"] = True
            if full_page:
                dims = _ab_eval(
                    ctx, t,
                    "[window.innerWidth || document.documentElement.clientWidth || 1280, "
                    "Math.min(Math.max(document.documentElement.scrollHeight, "
                    "document.body ? document.body.scrollHeight : 0, window.innerHeight || 0), 4096)]",
                    read_only=True,
                )
                vw = int(dims[0]) if isinstance(dims, list) and len(dims) == 2 and dims[0] else 1280
                vh = int(dims[1]) if isinstance(dims, list) and len(dims) == 2 and dims[1] else 900
                shot_kw["captureBeyondViewport"] = True
                shot_kw["clip"] = {"x": 0, "y": 0, "width": vw, "height": vh, "scale": 1}
            data = _ab_cdp(ctx, t, "Page.captureScreenshot", **shot_kw)["data"]
        finally:
            if injected:
                try:
                    _ab_eval(ctx, t, cu_helpers.SOM_CLEAR_JS)
                except Exception:
                    pass
        full_img = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
        # Measure true CSS layout viewport (unaffected by classic scrollbar width vs window.innerWidth)
        try:
            metrics = _ab_cdp(ctx, t, "Page.getLayoutMetrics")
            css_w = (metrics.get("cssVisualViewport") or {}).get("clientWidth") or (metrics.get("layoutViewport") or {}).get("clientWidth")
        except Exception:
            css_w = None
        css_w = css_w or _ab_eval(ctx, t, "document.documentElement.clientWidth || window.innerWidth", read_only=True) or full_img.size[0]
        css_per_img_px = float(css_w) / max(1, full_img.size[0])
        if region is not None:
            if prev is not None:
                adj_region = [
                    prev["raw_origin"][0] * prev["scale"] + float(region[0]),
                    prev["raw_origin"][1] * prev["scale"] + float(region[1]),
                    prev["raw_origin"][0] * prev["scale"] + float(region[2]),
                    prev["raw_origin"][1] * prev["scale"] + float(region[3]),
                ]
                parent_scale = prev["scale"]
            else:
                adj_region = region
                parent_scale = css_per_img_px
            crop_full, show_img, new_raw_origin, new_scale = cu_helpers.crop_region_pil(
                full_img, adj_region, (0, 0), parent_scale, max_dim
            )
            stored_img = crop_full
        else:
            new_scale = min(1.0, max_dim / max(full_img.size)) if max_dim and max_dim > 0 else 1.0
            show_img = (
                full_img.resize((max(1, int(full_img.size[0] * new_scale)), max(1, int(full_img.size[1] * new_scale))), Image.LANCZOS)
                if new_scale < 1.0 else full_img
            )
            new_raw_origin = (0, 0)
            stored_img = full_img

    if len(ctx["shots"]) >= 8 and tid not in ctx["shots"]:
        ctx["shots"].pop(next(iter(ctx["shots"])))
    ctx["shots"][tid] = {
        "img": stored_img,
        "raw_origin": new_raw_origin,
        "scale": new_scale or 1.0,
        "css_per_img_px": css_per_img_px,
    }
    ctx["factor"][tid] = css_per_img_px / (new_scale or 1.0)
    ctx["origin"][tid] = (new_raw_origin[0] * css_per_img_px, new_raw_origin[1] * css_per_img_px)
    buf = io.BytesIO()
    cu_helpers.save_png_fast(show_img, buf)
    fp_note = " (full_page; click coordinates remain viewport-relative)" if full_page else ""
    state_prefix = f"{_ab_state(ctx, t)} " if include_state else ""
    return [{"type": "image", "data": base64.b64encode(buf.getvalue()).decode("ascii"), "mimeType": "image/png"},
            {"type": "text", "text": f"{state_prefix}image {show_img.size[0]}x{show_img.size[1]} px"
                                     f"{' [SoM numbered]' if injected else ''}{fp_note}; pass action='click', x, y from this image"
                                     + (" (prefer action='snapshot' + ref= when DOM works)." if not som else ".")}]


def _ab_apply_viewport(ctx: dict, t: dict, mode: str, viewport=None, device: str | None = None,
                       force: bool = False) -> str:
    force = _as_bool(force, False)
    if mode == "chrome" and not t.get("isAgentWindow") and not force:
        raise PermissionError(
            f"[USER_TAB:BLOCKED] Viewport/device emulation on non-[AGENT_WIN] Chrome tab "
            f"{_safe_tab_diag_label(t)} requires force=true (or open an isolated [AGENT_WIN] tab)."
        )
    if device is not None and (not isinstance(device, str) or device not in ("mobile", "desktop", "reset")):
        raise ValueError(f"Unsupported device {device!r}; expected 'mobile', 'desktop', or 'reset'")
    dev = device if device is not None else None
    if dev == "reset":
        _ab_cdp(ctx, t, "Emulation.clearDeviceMetricsOverride")
        return "Viewport emulation cleared (persistent reset)."
    if viewport is not None:
        if not isinstance(viewport, (list, tuple)) or len(viewport) != 2:
            raise ValueError("viewport must be [width, height] in CSS pixels")
        vw, vh = int(viewport[0]), int(viewport[1])
        if vw <= 0 or vh <= 0:
            raise ValueError(f"Invalid viewport {viewport!r}: width and height must be > 0")
        is_mob = (dev == "mobile")
        dpr = 2 if is_mob else 1
    elif dev == "mobile":
        vw, vh, dpr, is_mob = 390, 844, 2, True
    elif dev == "desktop":
        vw, vh, dpr, is_mob = 1440, 900, 1, False
    else:
        raise ValueError(f"Unsupported device {device!r}; expected 'mobile', 'desktop', or 'reset'")
    _ab_cdp(ctx, t, "Emulation.setDeviceMetricsOverride", width=vw, height=vh,
            deviceScaleFactor=dpr, mobile=is_mob)
    return f"Viewport set to {vw}x{vh} (dpr={dpr}, mobile={is_mob}; persistent until device='reset')."


def _ab_log_is_error_console(line: str) -> bool:
    return bool(re.match(r"^\[(error|warning|pageerror|assert)(?::|\])", str(line or ""), re.I))


def _ab_log_is_error_network(line: str) -> bool:
    s = str(line or "")
    if s.startswith("FAILED("):
        return True
    m = re.match(r"^(\d{3})\s", s)
    return bool(m and int(m.group(1)) >= 400)


def _is_fatal_wait_tab_err(exc: Exception) -> bool:
    low = str(exc or "").lower()
    if re.search(r"\bjs \w+ dialog open:", low):
        return True
    return any(tok in low for tok in (
        "no tab with given id",
        "tab with tab_id=",
        "no browser tab is open",
        "target closed",
        "agy chrome bridge is not connected",
        "no chrome/edge browser is running",
    ))


def _is_transient_wait_eval_err(exc: Exception) -> bool:
    low = str(exc or "").lower()
    if _is_fatal_wait_tab_err(exc):
        return False
    return any(tok in low for tok in (
        "cdp runtime.evaluate timed out",
        "runtime.evaluate did not answer (timeouterror)",
        "chrome did not answer cdp (timeouterror)",
        "chrome did not answer cdp (timeout)",
        "execution context was destroyed",
        "cannot find context with specified id",
        "cannot find execution context",
        "inspected target navigated or closed",
        "frame with given id",
        "session with given id",
    ))


def _ab_exec_step(ctx: dict, mode: str, t: dict, action: str, *,
                  url: str | None = None, selector: str | None = None, text: str | None = None,
                  index: int | None = None, x: float | None = None, y: float | None = None, key: str | None = None,
                  script: str | None = None, max_chars: int = 4000, clear: bool = False, enter: bool = False,
                  timeout: float = 10.0, dy: int = 600, max_dim: int = 1280, double: bool = False,
                  ref: int | None = None, som: bool = False, region: list | None = None, clicks: int = 1,
                  dx: int = 0, files: list | str | None = None, accept: bool = True,
                  log_filter: str | None = None, all_resources: bool = False, log_limit: int = 40,
                  force: bool = False, code: str | None = None, errors_only: bool = False,
                  network_idle: bool = False, full_page: bool = False, viewport: list | None = None,
                  device: str | None = None, ms: int | float | None = None,
                  include_state: bool = True, in_batch: bool = False,
                  before_ids: set | None = None, batch_ref: dict | None = None,
                  emu_note: str = ""):
    clear = _as_bool(clear, False)
    enter = _as_bool(enter, False)
    double = _as_bool(double, False)
    som = _as_bool(som, False)
    accept = _as_bool(accept, True)
    all_resources = _as_bool(all_resources, False)
    force = _as_bool(force, False)
    errors_only = _as_bool(errors_only, False)
    network_idle = _as_bool(network_idle, False)
    full_page = _as_bool(full_page, False)
    if ref is not None:
        ref = int(ref)
    if index is not None:
        index = int(index)
    if x is not None:
        x = float(x)
    if y is not None:
        y = float(y)
    if ms is not None:
        ms = float(ms)
    timeout = float(timeout)
    max_chars = max(1, int(max_chars))
    max_dim = int(max_dim)
    clicks = int(clicks)
    log_limit = max(1, int(log_limit))
    dx = int(dx)
    dy = int(dy)

    def _st(s: str) -> str:
        return f"{s} {_ab_state(ctx, t)}" if include_state else s

    if action == "dialog":
        if mode == "chrome":
            res = _cb_call("dialog", tabId=t["tabId"], accept=accept, promptText=text, **_cb_target_kw(t))
        else:
            params = {"accept": bool(accept)}
            if text is not None:
                params["promptText"] = str(text)
            _ab_cdp(ctx, t, "Page.handleJavaScriptDialog", **params)
            res = {"handled": ctx["dialogs"].pop(t["id"], None), "accept": bool(accept)}
        return f"Handled JS dialog: {json.dumps(res, ensure_ascii=False)}"
    if action == "logs":
        if mode == "chrome":
            return _cb_call("logs", tabId=t["tabId"], filter=log_filter or "", allResources=all_resources,
                            errorsOnly=bool(errors_only), limit=log_limit, clear=clear, **_cb_target_kw(t))
        logs = ctx["logs"].get(t["id"]) or {"console": [], "network": []}
        flt = (log_filter or "").lower()
        c_rows = [
            r for r in logs["console"]
            if (not errors_only or _ab_log_is_error_console(r)) and flt in r.lower()
        ]
        n_rows = [
            ln for rt, ln in logs["network"]
            if (
                _ab_log_is_error_network(ln) and flt in ln.lower()
                if errors_only
                else flt in ln.lower() and (flt or all_resources or rt not in LOG_STATIC_TYPES)
            )
        ]
        out = {"pendingDialog": ctx["dialogs"].get(t["id"]), "console_total": len(c_rows),
               "console": c_rows[-log_limit:], "network_total": len(n_rows), "network": n_rows[-log_limit:]}
        if clear and t["id"] in ctx["logs"]:
            ctx["logs"][t["id"]]["console"].clear()
            ctx["logs"][t["id"]]["network"].clear()
        return out
    if action in ("back", "forward"):
        _ab_eval(ctx, t, f"history.{action}()")
        _ab_wait_load(ctx, t)
        return _ab_state(ctx, t) if include_state else f"Navigated {action}."
    if action == "reload":
        _ab_cdp(ctx, t, "Page.reload")
        _ab_wait_load(ctx, t)
        return _ab_state(ctx, t) if include_state else "Reloaded."
    if action == "read":
        arg_json = json.dumps({"selector": selector})
        js = f"{cu_helpers.AB_FIND_TEXT_WALK_JS}({arg_json})"
        body = _ab_eval(ctx, t, js, read_only=True)
        if mode == "chrome":
            try:
                sessions = _cb_call("cdp_sessions", tabId=t["tabId"], **_cb_target_kw(t)) or []
            except Exception:
                sessions = []
            if body is None and selector:
                for sid in sessions:
                    try:
                        cand = _ab_eval(ctx, t, js, session_id=sid, read_only=True)
                    except Exception:
                        cand = None
                    if cand is not None:
                        body = cand
                        break
            elif not selector and sessions:
                extra_chunks = []
                for sid in sessions:
                    try:
                        cand = _ab_eval(ctx, t, js, session_id=sid, read_only=True)
                    except Exception:
                        cand = None
                    if isinstance(cand, str) and cand.strip():
                        extra_chunks.append(cand.strip())
                if extra_chunks:
                    base = body.strip() if isinstance(body, str) else ""
                    body = "\n".join([x for x in (base, *extra_chunks) if x])
        if body is None:
            raise RuntimeError(f"No element matches {selector!r}")
        body = "\n".join(ln.strip() for ln in str(body).splitlines() if ln.strip())
        more = f"\n... [{len(body) - max_chars} more chars: read with a selector]" if len(body) > max_chars else ""
        prefix = f"{_ab_state(ctx, t)}\n" if include_state else ""
        return f"{prefix}{body[:max_chars]}{more}"
    if action == "snapshot":
        snap = _ab_eval(ctx, t, f"{cu_helpers.DOM_SNAPSHOT_JS}({json.dumps({'selector': selector, 'query': text, 'maxElements': 150, 'startRef': ctx['next_ref']})})", read_only=True)
        if isinstance(snap, dict) and snap.get("nextRef"):
            ctx["next_ref"] = int(snap["nextRef"])
        dlg = ctx["dialogs"].get(t["id"])
        snap_txt = _ab_format_snapshot(snap, dlg, max_chars)
        try:
            oopif_n = int(_ab_eval(
                ctx, t,
                "(() => [...document.querySelectorAll('iframe')].filter(f => { try { return !f.contentDocument && /^https?:/i.test(f.getAttribute('src') || ''); } catch(_) { return true; } }).length)()",
                3, read_only=True,
            ) or 0)
        except Exception:
            oopif_n = 0
        if oopif_n == 0 and mode == "chrome":
            try:
                oopif_n = len(_cb_call("cdp_sessions", tabId=t["tabId"], **_cb_target_kw(t)) or [])
            except Exception:
                oopif_n = 0
        if oopif_n > 0:
            snap_txt += (f"\n[Note: {oopif_n} cross-origin OOPIF iframe(s) detected; snapshot refs cover same-origin DOM only. "
                         f"Use action='read'(selector=...) or open the iframe URL directly to inspect cross-origin frames.]")
        prefix = f"{_ab_state(ctx, t)}\n" if include_state else ""
        return f"{prefix}{snap_txt}"
    if action == "screenshot":
        restored_win = False
        if mode == "chrome" and t.get("windowState") == "minimized":
            if t.get("isAgentWindow") and t.get("windowId") is not None:
                try:
                    _cb_call("restore_window", windowId=t["windowId"], **_cb_target_kw(t))
                    t["windowState"] = "normal"
                    restored_win = True
                    _sleep(0.08)
                except RuntimeError as exc:
                    if re.fullmatch(r"(?:chrome:\s*)?unknown op(?:\s+|:\s*)restore_window", str(exc).strip().lower()):
                        try:
                            _cb_call("activate", tabId=t["tabId"], **_cb_target_kw(t))
                            t["windowState"] = "normal"
                            restored_win = True
                            _sleep(0.08)
                        except Exception:
                            raise RuntimeError(
                                "Target Chrome window is minimized (compositor paused, screenshot would hang). "
                                "Use action='snapshot' or action='read', or action='activate' first."
                            ) from exc
                    else:
                        raise
            elif not force:
                raise RuntimeError("Target Chrome window is minimized (compositor paused, screenshot would hang). "
                                   "Use action='snapshot' or action='read', or action='activate' first.")
        if restored_win and mode == "chrome":
            _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act="screenshot", force=force)
            _cb_guard_tab(t, "screenshot", force=force)
        res_shot = _ab_screenshot(ctx, mode, t, int(max_dim), region, bool(som),
                                  full_page=bool(full_page), include_state=include_state)
        if emu_note:
            res_shot[-1]["text"] += f"\n{emu_note}"
        return res_shot
    def _ensure_app_shown() -> None:
        if mode == "app" and not _ab_shown(ctx, t):
            raise RuntimeError(f"Tab {_safe_tab_diag_label(t)} is not shown in the pane; clicks/keys do not reach hidden tabs.")

    if action == "click":
        n_clicks = max(1, min(int(clicks or 1), 3)) if int(clicks or 1) > 1 else (2 if double else 1)
        if ref is not None or selector or text:
            hit = _ab_resolve_target(ctx, t, ref, selector, text, index)
            if hit.get("occludedBy"):
                raise RuntimeError(f"Element {hit.get('label')!r} is covered/occluded by '{hit['occludedBy']}': dismiss modal/overlay first")
            if ref is None and not selector:
                _sleep(0.02)
            _ensure_app_shown()
            _ab_mouse(ctx, t, hit["x"], hit["y"], count=n_clicks)
            what = f"<{hit['tag']}> '{hit['label']}'"
        elif x is not None and y is not None:
            f = ctx["factor"].get(t["id"])
            if f is None:
                raise RuntimeError("Take action='screenshot' first, or prefer action='snapshot' + click(ref=...)")
            ox, oy = ctx["origin"].get(t["id"], (0.0, 0.0))
            _ensure_app_shown()
            _ab_mouse(ctx, t, ox + x * f, oy + y * f, count=n_clicks)
            what = f"({x}, {y})"
        else:
            raise ValueError("click needs ref, selector, text, or x+y from a screenshot")
        before = before_ids if before_ids is not None else set()
        new = _ab_wait_new(mode, before, 0.05 if in_batch else 1.0, expect_new=False, quick=in_batch,
                           bridge_key=t.get("bridgeKey"))
        if new:
            if mode == "chrome":
                _cb_guard_tab(new, "open", force=force)
            ctx["last"] = new["id"]
            if batch_ref is not None:
                batch_ref["new_tab"] = new
            _ab_wait_load(ctx, new, 15)
            return f"Clicked {what}; opened NEW tab (now active)." + (f" {_ab_state(ctx, new)}" if include_state else "")
        _ab_wait_load(ctx, t, 8)
        return _st(f"Clicked {what}.")
    if action == "hover":
        if ref is not None or selector or text:
            hit = _ab_resolve_target(ctx, t, ref, selector, text, index)
            if hit.get("occludedBy"):
                raise RuntimeError(f"Element {hit.get('label')!r} is covered/occluded by '{hit['occludedBy']}': dismiss modal/overlay first")
            _ensure_app_shown()
            _ab_cdp(ctx, t, "Input.dispatchMouseEvent", type="mouseMoved", x=hit["x"], y=hit["y"])
            return _st(f"Hovered <{hit['tag']}> '{hit['label']}'.")
        if x is not None and y is not None and t["id"] in ctx["factor"]:
            f = ctx["factor"][t["id"]]
            ox, oy = ctx["origin"].get(t["id"], (0.0, 0.0))
            _ensure_app_shown()
            _ab_cdp(ctx, t, "Input.dispatchMouseEvent", type="mouseMoved", x=ox + x * f, y=oy + y * f)
            return _st(f"Hovered ({x}, {y}).")
        raise ValueError("hover needs ref, selector, text, or x+y from a screenshot")
    if action == "type":
        if text is None:
            raise ValueError("type needs text")
        is_pwd = False
        target_tok = None
        if ref is not None or selector:
            hit = _ab_resolve_target(ctx, t, ref, selector, None, index, focus=True)
            if hit.get("occludedBy"):
                raise RuntimeError(f"Element {hit.get('label')!r} is covered/occluded by '{hit['occludedBy']}': dismiss modal/overlay first")
            is_pwd = hit.get("type") == "password"
            target_tok = hit.get("targetToken")
            _ensure_app_shown()
            _ab_mouse(ctx, t, hit["x"], hit["y"])
        else:
            try:
                _apw = _ab_eval(ctx, t, cu_helpers.AB_ACTIVE_IS_PASSWORD_JS, 2, read_only=True)
                is_pwd = (_apw is True or _apw == "unknown" or (_apw is None and _MACRO["rec"] is not None))
            except Exception:
                is_pwd = (_MACRO["rec"] is not None)
        _ensure_app_shown()
        if clear:
            _ab_key(ctx, t, "Control+a")
            _ensure_app_shown()
            _ab_key(ctx, t, "Delete")
        _ensure_app_shown()
        _ab_cdp(ctx, t, "Input.insertText", text=text)
        # Ensure React/Vue synthetic value tracker picks up change if element stayed empty and re-check password state
        if (ref is not None or selector) and text:
            fb_res = _ab_eval(ctx, t, f"""(q => {{
              let el = null;
              if (q.targetToken != null) {{
                const tokEl = window.__agyLastMap ? window.__agyLastMap[q.targetToken] : null;
                if (!tokEl || !tokEl.isConnected) return {{ error: 'stale_target_token' }};
                el = tokEl;
              }} else if (q.ref != null) {{
                const rec = (window.__agyRefs || {{}})[q.ref];
                if (!rec || !rec.el || !rec.el.isConnected) return {{ error: 'stale_or_unknown_ref' }};
                el = rec.el;
              }} else {{
                el = q.selector ? document.querySelector(q.selector) : document.activeElement;
              }}
              const prePwd = !!(el && String(el.tagName || '').toUpperCase() === 'INPUT'
                && String(el.type || (el.getAttribute && el.getAttribute('type')) || '').toLowerCase() === 'password');
              if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && el.value !== q.value) {{
                const r = ({cu_helpers.REACT_SET_VALUE_JS})(q);
                if (r && typeof r === 'object' && prePwd) {{ r.isPassword = true; r.value = '<password>'; }}
                return r;
              }}
              return {{ isPassword: prePwd }};
            }})({json.dumps({'ref': ref, 'selector': selector, 'targetToken': target_tok, 'value': text})})""")
            if isinstance(fb_res, dict):
                if fb_res.get("error") in ("stale_target_token", "stale_or_unknown_ref"):
                    raise RuntimeError(
                        f"type target detached/remounted during input ({fb_res['error']}); "
                        f"call action='snapshot' or 'read' to verify before retrying"
                    )
                if fb_res.get("isPassword") is True or fb_res.get("value") == "<password>":
                    is_pwd = True
            elif fb_res is None and _MACRO["rec"] is not None:
                is_pwd = True
        elif ref is None and not selector and not is_pwd and text:
            try:
                _apw2 = _ab_eval(ctx, t, cu_helpers.AB_ACTIVE_IS_PASSWORD_JS, 2, read_only=True)
                if _apw2 is True or _apw2 == "unknown" or (_apw2 is None and _MACRO["rec"] is not None):
                    is_pwd = True
            except Exception:
                if _MACRO["rec"] is not None:
                    is_pwd = True
        if enter:
            _ensure_app_shown()
            _ab_key(ctx, t, "Enter")
            _ab_wait_load(ctx, t, 8)
        return _st(f"Typed {'<password>' if is_pwd else f'{len(text)} chars'}{' + Enter' if enter else ''}.")
    if action == "select":
        if text is None:
            raise ValueError("select needs text (option label or value)")
        res = _ab_eval(ctx, t, f"{cu_helpers.SELECT_OPTION_JS}({json.dumps({'ref': ref, 'selector': selector, 'index': index, 'value': text})})")
        if not isinstance(res, dict):
            raise RuntimeError(f"select did not return a valid result (got {type(res).__name__})")
        if res.get("error"):
            raise RuntimeError(f"{res['error']}: {res.get('available', '')}")
        return _st(f"Selected option {res.get('text')!r} ({res.get('value')!r}).")
    if action == "upload":
        raw_files = files if files is not None else ([text] if text else [url] if url else [])
        file_list = [raw_files] if isinstance(raw_files, str) else list(raw_files or [])
        abs_files = [os.path.abspath(f) for f in file_list]
        if not abs_files:
            raise ValueError("upload needs files=[...]")
        missing = [f for f in abs_files if not os.path.isfile(f)]
        if missing:
            raise FileNotFoundError(f"Upload file not found: {missing[0]}")
        hit = _ab_resolve_target(ctx, t, ref, selector or "input[type=file]", text, index)
        if hit.get("occludedBy"):
            raise RuntimeError(f"Element {hit.get('label')!r} is covered/occluded by '{hit['occludedBy']}': dismiss modal/overlay first")
        if mode == "chrome":
            res = _cb_call("upload", tabId=t["tabId"], files=abs_files, clickX=hit["x"], clickY=hit["y"], **_cb_target_kw(t))
            return _st(f"Uploaded {len(abs_files)} file(s) ({res.get('mode', 'ok')}).")
        ctx["choosers"].pop(t["id"], None)
        _ab_cdp(ctx, t, "Page.setInterceptFileChooserDialog", enabled=True)
        try:
            _ensure_app_shown()
            _ab_mouse(ctx, t, hit["x"], hit["y"])
            deadline = time.time() + 6.0
            chooser = None
            while time.time() < deadline:
                _ab_eval(ctx, t, "true", 2)  # pump async CDP events on ws
                chooser = ctx["choosers"].pop(t["id"], None)
                if chooser:
                    break
                _sleep(0.15)
            if not chooser or not chooser.get("backendNodeId"):
                raise RuntimeError("File chooser did not open after clicking upload target")
            _ensure_app_shown()
            _ab_cdp(ctx, t, "DOM.setFileInputFiles", backendNodeId=chooser["backendNodeId"], files=abs_files)
            return _st(f"Uploaded {len(abs_files)} file(s).")
        finally:
            try:
                _ab_cdp(ctx, t, "Page.setInterceptFileChooserDialog", enabled=False)
            except Exception:
                pass
    if action == "press":
        if not key:
            raise ValueError("press needs key, e.g. Enter, Tab, Escape, ArrowDown, Control+a")
        _ab_key(ctx, t, key)
        _sleep(0.05 if in_batch else 0.2)
        return _st(f"Pressed {key}.")
    if action == "scroll":
        sx, sy = (x, y) if (x is not None and y is not None) else (None, None)
        if ref is not None or selector:
            hit = _ab_resolve_target(ctx, t, ref, selector, None, index)
            if hit.get("occludedBy"):
                raise RuntimeError(f"Element {hit.get('label')!r} is covered/occluded by '{hit['occludedBy']}': dismiss modal/overlay first")
            sx, sy = hit["x"], hit["y"]
        if sx is None:
            vp = _ab_eval(ctx, t, "[window.innerWidth / 2, window.innerHeight / 2]", 3, read_only=True) or [400, 300]
            sx, sy = vp[0], vp[1]
        elif t["id"] in ctx["factor"] and ref is None and not selector:
            ox, oy = ctx["origin"].get(t["id"], (0.0, 0.0))
            sx, sy = ox + sx * ctx["factor"][t["id"]], oy + sy * ctx["factor"][t["id"]]
        _ensure_app_shown()
        _ab_cdp(ctx, t, "Input.dispatchMouseEvent", type="mouseWheel", x=float(sx), y=float(sy),
                deltaX=float(dx or 0), deltaY=float(dy))
        return _st(f"Scrolled (dx={int(dx or 0)}, dy={int(dy)}) at ({int(sx)}, {int(sy)}).")
    if action == "wait":
        raw_to = float(timeout)
        norm_to = (raw_to / 1000.0) if raw_to >= 1000.0 else raw_to
        to_s = max(0.05, min(norm_to, 60.0))
        if not selector and not text and not network_idle:
            if ms is not None:
                secs = max(0.0, min(float(ms) / 1000.0, norm_to, 30.0))
            else:
                secs = max(0.05, min(to_s, 30.0))
            if secs > 0:
                _sleep(secs)
            return _st(f"Waited {secs:.2f}s.")
        deadline = time.time() + max(0.5, to_s)
        walk_js = f"{cu_helpers.AB_WAIT_WALK_JS}({json.dumps({'selector': selector, 'text': text})})" if (selector or text) else ""
        idle_last = None
        idle_since = None
        def _rem_probe() -> float:
            return max(0.2, min(3.0, deadline - time.time()))

        def _verify_wait_tab_ok() -> bool:
            try:
                nav_info = _ab_eval_wait_probe(ctx, t, "[document.title, location.href]", _rem_probe())
            except RuntimeError as exc:
                if not _is_transient_wait_eval_err(exc):
                    raise
                return False
            if not (
                isinstance(nav_info, list)
                and len(nav_info) == 2
                and _is_valid_browser_url(nav_info[1], mode)
            ):
                return False
            t["title"] = str(nav_info[0] or "")
            t["url"] = nav_info[1].strip()
            t["category"] = cu_helpers.classify_browser_tab(
                t["url"], t["title"], bool(t.get("audible")), bool(t.get("muted")), t.get("windowType", "normal")
            )
            _cb_guard_tab(t, "wait", force=force)
            return True

        saw_ctx_change = False
        polled_once = False
        while True:
            if time.time() >= deadline:
                break
            if (saw_ctx_change or polled_once) and mode == "chrome":
                if not _verify_wait_tab_ok():
                    idle_last = None
                    idle_since = None
                    _sleep(0.08 if network_idle else 0.15)
                    continue
                saw_ctx_change = False
            dom_ok = True
            where_note = ""
            if walk_js:
                try:
                    dom_ok = bool(_ab_eval_wait_probe(ctx, t, walk_js, _rem_probe()))
                except RuntimeError as exc:
                    if not _is_transient_wait_eval_err(exc):
                        raise
                    saw_ctx_change = True
                    idle_last = None
                    idle_since = None
                    _sleep(0.08 if network_idle else 0.15)
                    continue
                if not dom_ok and mode == "chrome":
                    if time.time() >= deadline:
                        break
                    try:
                        sids = _cb_call("cdp_sessions", timeout=max(0.3, _rem_probe()), _max_attempts=1, tabId=t["tabId"], **_cb_target_kw(t)) or []
                    except RuntimeError as exc:
                        if _is_fatal_wait_tab_err(exc):
                            raise
                        sids = []
                    oopif_transient = False
                    for sid in sids:
                        if time.time() >= deadline:
                            break
                        try:
                            if _ab_eval_wait_probe(ctx, t, walk_js, _rem_probe(), session_id=sid):
                                dom_ok = True
                                where_note = " (in OOPIF frame)"
                                break
                        except RuntimeError as exc:
                            if not _is_transient_wait_eval_err(exc):
                                raise
                            oopif_transient = True
                            break
                    if oopif_transient:
                        saw_ctx_change = True
                        idle_last = None
                        idle_since = None
                        _sleep(0.08 if network_idle else 0.15)
                        continue
            net_ok = True
            if network_idle:
                if time.time() >= deadline:
                    break
                try:
                    st_net = _ab_eval_wait_probe(
                        ctx, t,
                        "(() => { const e = performance.getEntriesByType('resource') || []; "
                        "let mx = 0; for (const r of e) { if (r.responseEnd > mx) mx = r.responseEnd; } "
                        "return [document.readyState, e.length, Math.round(mx)]; })()",
                        _rem_probe(),
                    )
                except RuntimeError as exc:
                    if not _is_transient_wait_eval_err(exc):
                        raise
                    saw_ctx_change = True
                    idle_last = None
                    idle_since = None
                    _sleep(0.08 if network_idle else 0.15)
                    continue
                else:
                    cur_sig = tuple(st_net) if isinstance(st_net, list) and len(st_net) == 3 else None
                    if cur_sig and cur_sig[0] == "complete":
                        t_now = time.time()
                        if cur_sig == idle_last:
                            if idle_since is None:
                                idle_since = t_now
                        else:
                            idle_last = cur_sig
                            idle_since = t_now
                        net_ok = bool(idle_since is not None and (t_now - idle_since) >= 0.5)
                    else:
                        idle_last = cur_sig
                        idle_since = None
                        net_ok = False
            if dom_ok and net_ok:
                if time.time() > deadline:
                    break
                if mode == "chrome":
                    if not _verify_wait_tab_ok():
                        saw_ctx_change = True
                        idle_last = None
                        idle_since = None
                        _sleep(0.08 if network_idle else 0.15)
                        continue
                what = f"{selector or text!r}{where_note}" if (selector or text) else "network idle"
                if (selector or text) and network_idle:
                    what = f"{selector or text!r}{where_note} + network idle"
                return _st(f"Ready ({what}).")
            polled_once = True
            _sleep(0.08 if network_idle else 0.15)
        target_desc = selector or text or "network idle"
        raise RuntimeError(f"{target_desc!r} did not appear/settle within {to_s:g}s")
    if action == "close":
        if mode == "chrome":
            if not _cb_is_own_tab(t):
                return "That is one of the user's own tabs; only tabs opened by this tool are closed. Use action='done'."
            _cb_call("close", tabId=t["tabId"], **_cb_target_kw(t))
            bpid = int(t.get("bridgePid") or 0) or None
            _cb_own(remove=t["tabId"], bridge_pid=bpid)
            ctx["last"] = None
            return "Closed the tab."
        count = len(_ab_targets("app"))
        if _ab_ui_close_tab(ctx, t) or (_ab_eval(ctx, t, "window.close(); true") and _sleep(0.6) is None and all(x["id"] != t["id"] for x in _ab_targets("app"))):
            ctx["last"] = None
            return "Closed the tab."
        if len(_ab_targets("app")) < count:
            return "Closed a duplicate-titled tab; action='tabs' shows what is left."
        return "Could not close this tab (it may still be loading); retry, or ask the user."
    if action == "eval":
        expr = script if script is not None else code
        if not expr:
            raise ValueError("eval needs script (or code)")
        res = _ab_eval(ctx, t, expr, max(5.0, float(timeout)))
        out = json.dumps(res, ensure_ascii=False, default=str)
        return out[:max_chars] + ("..." if len(out) > max_chars else "")
    raise ValueError("action must be open, tabs, activate, read, snapshot, screenshot, click, hover, type, select, "
                     "upload, dialog, press, scroll, wait, back, forward, reload, logs, downloads, batch, viewport, close, done or eval")


def _ab_refresh_tab_meta(ctx: dict, mode: str, t_cur: dict, *, strict: bool,
                         step_idx: int = 0, act: str = "", force: bool = False) -> None:
    """Refresh tab title/url/category after navigation inside batch; fail-closed if strict and unverified."""
    saw_js_dialog = False
    for attempt in range(4):
        try:
            nav_info = _ab_eval(ctx, t_cur, "[document.title, location.href]", 2.0, read_only=True)
            if isinstance(nav_info, list) and len(nav_info) == 2 and _is_valid_browser_url(nav_info[1], mode):
                t_cur["title"] = str(nav_info[0] or "")
                t_cur["url"] = nav_info[1].strip()
                if mode == "chrome":
                    t_cur["category"] = cu_helpers.classify_browser_tab(
                        t_cur["url"], t_cur["title"],
                        bool(t_cur.get("audible")), bool(t_cur.get("muted")),
                        t_cur.get("windowType", "normal"),
                    )
                return
            if attempt < 3:
                _sleep(0.12)
        except RuntimeError as exc:
            if act == "dialog" and re.search(r"\bjs \w+ dialog open:", str(exc or "").lower()):
                saw_js_dialog = True
                break
            if _is_fatal_wait_tab_err(exc):
                if strict:
                    raise
                return
            if attempt < 3:
                _sleep(0.12)
        except Exception:
            if attempt < 3:
                _sleep(0.12)
    if act == "dialog" and (saw_js_dialog or (mode == "app" and ctx.get("dialogs", {}).get(t_cur.get("id")))):
        try:
            want_toks = _ab_tab_tokens(t_cur)
            for cand in (_ab_targets(mode) or []):
                matched = bool(want_toks and (_ab_tab_tokens(cand) & want_toks)) if mode == "chrome" else (cand.get("id") == t_cur.get("id"))
                if matched and _is_valid_browser_url(cand.get("url"), mode):
                    t_cur["title"] = str(cand.get("title") or "")
                    t_cur["url"] = cand["url"].strip()
                    if mode == "chrome":
                        t_cur["category"] = cand.get("category") or cu_helpers.classify_browser_tab(
                            t_cur["url"], t_cur["title"],
                            bool(t_cur.get("audible")), bool(t_cur.get("muted")),
                            t_cur.get("windowType", "normal"),
                        )
                    return
        except Exception:
            pass
    if mode == "chrome":
        cand_found = False
        try:
            want_toks = _ab_tab_tokens(t_cur)
            for cand in (_ab_targets("chrome") or []):
                if want_toks and (_ab_tab_tokens(cand) & want_toks) and cand.get("url"):
                    t_cur["title"] = str(cand.get("title") or "")
                    t_cur["url"] = str(cand.get("url") or "")
                    t_cur["category"] = cand.get("category") or cu_helpers.classify_browser_tab(
                        t_cur["url"], t_cur["title"],
                        bool(t_cur.get("audible")), bool(t_cur.get("muted")),
                        t_cur.get("windowType", "normal"),
                    )
                    cand_found = True
                    break
        except Exception:
            pass
        if cand_found:
            if not strict:
                return
            # Only use unverified fallback metadata to DENY (raise PermissionError), never to grant permission.
            _cb_guard_tab(t_cur, act or "read", force=force)
    if strict:
        t_cur["category"] = "UNKNOWN"
        raise RuntimeError(
            f"batch step {step_idx} ({act}): could not verify post-navigation URL/category before step {step_idx + 1}; "
            f"re-check tab state"
        )


_VALID_AB_ACTIONS = {
    "open", "tabs", "activate", "read", "snapshot", "screenshot", "click", "hover", "type", "select",
    "upload", "dialog", "press", "scroll", "wait", "back", "forward", "reload", "logs", "downloads",
    "batch", "viewport", "close", "done", "eval",
}
_BATCH_ALLOWED_ACTIONS = {
    "snapshot", "click", "type", "select", "hover", "press", "scroll", "wait",
    "read", "logs", "screenshot", "dialog", "eval", "activate", "reload", "back", "forward",
}
_BATCH_ALLOWED_STEP_KEYS = {
    "action", "expect_url", "expect_selector", "force", "tab", "tab_id", "url", "selector", "text",
    "index", "x", "y", "key", "script", "code", "max_chars", "clear", "enter", "timeout", "ms",
    "seconds", "dy", "dx", "max_dim", "double", "ref", "som", "region", "clicks", "files", "accept",
    "log_filter", "all_resources", "log_limit", "errors_only", "network_idle", "full_page",
}
_AB_DISPATCH_KEYS = (
    "url", "tab", "tab_id", "selector", "text", "index", "x", "y", "key", "script", "code", "max_chars",
    "clear", "enter", "new_tab", "timeout", "ms", "dy", "dx", "max_dim", "double", "ref", "som", "region",
    "clicks", "files", "accept", "log_filter", "all_resources", "errors_only", "log_limit", "steps",
    "actions", "force", "new_window", "network_idle", "full_page", "viewport", "device",
)


def _validate_tab_id_arg(val, mode: str, label: str = "tab_id") -> None:
    if val is None:
        return
    if isinstance(val, bool) or not isinstance(val, (int, str)):
        raise ValueError(f"Invalid {label}={val!r}")
    if isinstance(val, int):
        if val < 0:
            raise ValueError(f"Invalid {label}={val!r}")
        return
    w = val.strip()
    if not w or any(ch.isspace() for ch in w) or w == "chrome:" or w.startswith(":") or w.endswith(":"):
        raise ValueError(f"Invalid {label}={val!r}")
    if mode == "chrome":
        if not re.match(r"^(?:chrome:)?\d+(?::\d+)?$", w):
            raise ValueError(f"Invalid {label}={val!r}")
    else:
        if not re.match(r"^[A-Za-z0-9_-]+$", w):
            raise ValueError(f"Invalid {label}={val!r}")


def _validate_tab_index_arg(val, label: str = "tab") -> None:
    if val is None:
        return
    if isinstance(val, bool) or not isinstance(val, (int, str)):
        raise ValueError(f"Invalid {label}={val!r}")
    if isinstance(val, int):
        if val < 0:
            raise ValueError(f"Invalid {label}={val!r}")
        return
    if not re.match(r"^\d+$", val.strip()):
        raise ValueError(f"Invalid {label}={val!r}")


_AB_INT_KEYS = ("ref", "index", "clicks", "max_chars", "max_dim", "log_limit", "dx", "dy")
_AB_FLOAT_KEYS = ("x", "y", "ms", "timeout", "seconds")


def _normalize_ab_numerics(d: dict) -> dict:
    out = dict(d)
    for ik in _AB_INT_KEYS:
        if out.get(ik) is not None:
            out[ik] = int(out[ik])
    for fk in _AB_FLOAT_KEYS:
        if out.get(fk) is not None:
            out[fk] = float(out[fk])
    if out.get("region") is not None:
        out["region"] = [float(rv) for rv in out["region"]]
    return out


def _validate_ab_common_types(d: dict, prefix: str = "", act: str = "") -> None:
    for ik in _AB_INT_KEYS:
        v = d.get(ik)
        if v is not None:
            if isinstance(v, (bool, float)) or not isinstance(v, (int, str)):
                raise ValueError(f"{prefix}invalid {ik}={v!r}")
            try:
                int(v)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{prefix}invalid {ik}={v!r}") from exc
    for fk in _AB_FLOAT_KEYS:
        v = d.get(fk)
        if v is not None:
            if isinstance(v, bool) or not isinstance(v, (int, float, str)):
                raise ValueError(f"{prefix}invalid {fk}={v!r}")
            try:
                fv = float(v)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{prefix}invalid {fk}={v!r}") from exc
            if not math.isfinite(fv):
                raise ValueError(f"{prefix}invalid {fk}={v!r}")
    reg = d.get("region")
    if reg is not None:
        _validate_box4(reg, "region", prefix=prefix)
    for sk in ("url", "selector", "text", "key", "script", "code", "log_filter", "expect_url", "expect_selector"):
        if d.get(sk) is not None and not isinstance(d[sk], str):
            raise ValueError(f"{prefix}{sk} must be a string")
    if d.get("files") is not None:
        rf_chk = d["files"]
        fl_chk = [rf_chk] if isinstance(rf_chk, str) else (list(rf_chk) if isinstance(rf_chk, (list, tuple)) else None)
        if not fl_chk or any(not isinstance(it, str) or not it.strip() for it in fl_chk):
            raise ValueError(f"{prefix}upload needs files=[...]")
    if d.get("selector") is not None:
        if (d["selector"] != "" and not d["selector"].strip()) or (
            d["selector"] == "" and act in ("click", "hover", "type", "select", "scroll", "wait", "upload")
        ):
            raise ValueError(f"{prefix}selector must be a non-empty CSS selector")


def _validate_ab_step_params(act: str, d: dict, prefix: str = "", mode: str = "app") -> None:
    _validate_ab_common_types(d, prefix=prefix, act=act)
    if act == "open":
        u_raw = d.get("url")
        if not isinstance(u_raw, str) or not u_raw.strip():
            raise ValueError(f"{prefix}open needs url")
        if u_raw != u_raw.strip() or any(ord(ch) < 32 or (0x7F <= ord(ch) <= 0x9F) for ch in u_raw):
            raise ValueError(f"{prefix}invalid url={_redact_dest_url_for_diag(u_raw)!r}")
        full_u = _ab_url(u_raw)
        if not _is_valid_browser_url(full_u, mode):
            raise ValueError(f"{prefix}invalid url={_redact_dest_url_for_diag(u_raw)!r}")
    elif act == "type":
        if d.get("text") is None:
            raise ValueError(f"{prefix}type needs text")
    elif act == "select":
        if d.get("text") is None:
            raise ValueError(f"{prefix}select needs text (option label or value)")
        if d.get("ref") is None and not (isinstance(d.get("selector"), str) and d["selector"].strip()):
            raise ValueError(f"{prefix}select needs ref or selector")
    elif act == "press":
        k_v = d.get("key")
        parts_k = [p for p in re.split(r"[+\s]+", k_v.strip()) if p] if isinstance(k_v, str) else []
        if not parts_k:
            raise ValueError(f"{prefix}press needs key, e.g. Enter, Tab, Escape, ArrowDown, Control+a")
    elif act == "eval":
        if d.get("script") is not None and d.get("code") is not None and d["script"] != d["code"]:
            raise ValueError(f"{prefix}conflicting 'script' and 'code' arguments")
        ex = d.get("script") if d.get("script") is not None else d.get("code")
        if not isinstance(ex, str) or not ex:
            raise ValueError(f"{prefix}eval needs script (or code)")
    elif act in ("click", "hover"):
        has_sel = isinstance(d.get("selector"), str) and bool(d["selector"].strip())
        has_txt = isinstance(d.get("text"), str) and bool(d["text"].strip())
        if d.get("ref") is None and not has_sel and not has_txt and (d.get("x") is None or d.get("y") is None):
            raise ValueError(f"{prefix}{act} needs ref, selector, text, or x+y from a screenshot")
    elif act == "wait":
        if d.get("ms") is not None and d.get("seconds") is not None:
            if abs(float(d["ms"]) / 1000.0 - float(d["seconds"])) > 1e-6:
                raise ValueError(f"{prefix}conflicting 'ms' and 'seconds' arguments")
        if (
            d.get("seconds") is not None
            and d.get("timeout") is not None
            and not d.get("selector")
            and not d.get("text")
            and not _as_bool(d.get("network_idle"), False)
        ):
            _to_v = float(d["timeout"])
            _norm_to_v = (_to_v / 1000.0) if _to_v >= 1000.0 else _to_v
            if abs(float(d["seconds"]) - _norm_to_v) > 1e-6:
                raise ValueError(f"{prefix}conflicting 'seconds' and 'timeout' arguments")
    elif act == "upload":
        _upl_norm: list[list[str]] = []
        for _uk in ("files", "text", "url"):
            if d.get(_uk) is None:
                continue
            _uv = d[_uk]
            if _uk == "files":
                _ul = [_uv] if isinstance(_uv, str) else (list(_uv) if isinstance(_uv, (list, tuple)) else None)
            else:
                _ul = [_uv] if isinstance(_uv, str) else None
            if _ul is None:
                raise ValueError(f"{prefix}upload needs files=[...]")
            _upl_norm.append(_ul)
        if len(_upl_norm) > 1 and any(_ul != _upl_norm[0] for _ul in _upl_norm[1:]):
            raise ValueError(f"{prefix}conflicting upload file arguments ('files', 'text', 'url')")
        raw_f = d.get("files") if d.get("files") is not None else ([d["text"]] if d.get("text") else [d["url"]] if d.get("url") else [])
        fl = [raw_f] if isinstance(raw_f, str) else (list(raw_f) if isinstance(raw_f, (list, tuple)) else None)
        if not fl or any(not isinstance(item, str) or not item.strip() for item in fl):
            raise ValueError(f"{prefix}upload needs files=[...]")


def _prevalidate_app_browser(action, mode: str = "app", **kw) -> list | None:
    if not isinstance(action, str) or action not in _VALID_AB_ACTIONS:
        raise ValueError(
            "action must be open, tabs, activate, read, snapshot, screenshot, click, hover, type, select, "
            "upload, dialog, press, scroll, wait, back, forward, reload, logs, downloads, batch, viewport, close, done or eval"
        )
    for bk, bdef in (
        ("force", False), ("clear", False), ("enter", False), ("new_tab", False), ("new_window", False),
        ("double", False), ("som", False), ("accept", True), ("all_resources", False),
        ("errors_only", False), ("network_idle", False), ("full_page", False),
    ):
        if bk in kw:
            if kw[bk] is None:
                raise ValueError(f"invalid {bk}=None")
            _as_bool(kw[bk], bdef)
    for nk_ab in ("max_chars", "max_dim", "clicks", "log_limit", "timeout", "dy", "dx"):
        if nk_ab in kw and kw[nk_ab] is None:
            raise ValueError(f"invalid {nk_ab}=None")
    _validate_tab_id_arg(kw.get("tab_id"), mode, "tab_id")
    _validate_tab_index_arg(kw.get("tab"), "tab")
    _validate_ab_common_types(kw, prefix="", act=action)
    viewport = kw.get("viewport")
    device = kw.get("device")
    if viewport is not None or device is not None:
        if device is not None and (not isinstance(device, str) or device not in ("mobile", "desktop", "reset")):
            raise ValueError(f"Unsupported device {device!r}; expected 'mobile', 'desktop', or 'reset'")
        if viewport is not None:
            if not isinstance(viewport, (list, tuple)) or len(viewport) != 2:
                raise ValueError("viewport must be [width, height] in CSS pixels")
            if any(isinstance(v, bool) or not isinstance(v, int) for v in viewport):
                raise ValueError("viewport dimensions must be positive integers [width, height]")
            if viewport[0] <= 0 or viewport[1] <= 0:
                raise ValueError(f"Invalid viewport {viewport!r}: width and height must be > 0")
        if viewport is None and not device:
            raise ValueError("viewport action requires viewport=[w, h] or device='mobile'|'desktop'|'reset'")
    elif action == "viewport":
        raise ValueError("viewport action requires viewport=[w, h] or device='mobile'|'desktop'|'reset'")
    if action == "batch":
        if kw.get("steps") is not None and kw.get("actions") is not None and kw["steps"] != kw["actions"]:
            raise ValueError("Pass either 'steps' or 'actions', not conflicting values")
        steps = kw.get("steps") if kw.get("steps") is not None else kw.get("actions")
        if isinstance(steps, str):
            try:
                steps = json.loads(steps)
            except ValueError as exc:
                raise ValueError(f"batch steps JSON parse error: {exc}") from exc
        if not isinstance(steps, list) or not (1 <= len(steps) <= 8):
            raise ValueError("batch needs steps=[...] with 1..8 steps")
        _batch_bool_keys = ("force", "clear", "enter", "double", "som", "accept",
                            "all_resources", "errors_only", "network_idle", "full_page")
        for idx_v, st_v in enumerate(steps, 1):
            if not isinstance(st_v, dict):
                raise ValueError(f"batch step {idx_v}: step must be an object")
            act_v = st_v.get("action")
            if act_v not in _BATCH_ALLOWED_ACTIONS:
                raise ValueError(f"batch step {idx_v}: action {act_v!r} not allowed (safe actions only: {sorted(_BATCH_ALLOWED_ACTIONS)})")
            extra_k = set(st_v) - _BATCH_ALLOWED_STEP_KEYS
            if extra_k:
                raise ValueError(f"batch step {idx_v}: unsupported argument(s) {sorted(extra_k)}")
            if "seconds" in st_v and act_v != "wait":
                raise ValueError(f"batch step {idx_v}: 'seconds' is only supported on action='wait'")
            for sk_v, sv_v in st_v.items():
                if sv_v is None and sk_v != "ref":
                    raise ValueError(f"batch step {idx_v}: invalid {sk_v}=None")
            for ek in ("expect_url", "expect_selector", "log_filter"):
                if ek in st_v and not isinstance(st_v[ek], str):
                    raise ValueError(f"batch step {idx_v}: {ek} must be a string")
            for bk in _batch_bool_keys:
                if bk in st_v:
                    _as_bool(st_v[bk], True if bk == "accept" else False)
            _validate_tab_id_arg(st_v.get("tab_id"), mode, f"batch step {idx_v} tab_id")
            _validate_tab_index_arg(st_v.get("tab"), f"batch step {idx_v} tab")
            _validate_ab_step_params(act_v, st_v, prefix=f"batch step {idx_v}: ", mode=mode)
        return [_normalize_ab_numerics(st_v) for st_v in steps]
    _validate_ab_step_params(action, kw, mode=mode)
    return None


def app_browser(action: str, url: str | None = None, tab: int | None = None, selector: str | None = None,
                text: str | None = None, index: int | None = None, x: float | None = None, y: float | None = None,
                key: str | None = None, script: str | None = None, max_chars: int = 4000, clear: bool = False,
                enter: bool = False, new_tab: bool = False, timeout: float = 10.0, dy: int = 600,
                max_dim: int = 1280, double: bool = False, mode: str = "app", ref: int | None = None,
                som: bool = False, region: list | None = None, clicks: int = 1, dx: int = 0,
                files: list | str | None = None, accept: bool = True, log_filter: str | None = None,
                all_resources: bool = False, log_limit: int = 40, steps: list | str | None = None,
                actions: list | str | None = None, force: bool = False, new_window: bool = False,
                code: str | None = None, errors_only: bool = False, network_idle: bool = False,
                full_page: bool = False, viewport: list | None = None, device: str | None = None,
                ms: int | float | None = None, tab_id: int | str | None = None):
    parsed_steps = _prevalidate_app_browser(
        action, mode=mode, url=url, tab=tab, tab_id=tab_id, selector=selector, text=text, index=index,
        x=x, y=y, key=key, script=script, code=code, max_chars=max_chars, clear=clear, enter=enter,
        new_tab=new_tab, new_window=new_window, timeout=timeout, ms=ms, dy=dy, dx=dx, max_dim=max_dim,
        double=double, ref=ref, som=som, region=region, clicks=clicks, files=files, accept=accept,
        log_filter=log_filter, all_resources=all_resources, log_limit=log_limit, steps=steps,
        actions=actions, force=force, errors_only=errors_only, network_idle=network_idle,
        full_page=full_page, viewport=viewport, device=device,
    )
    force = _as_bool(force, False)
    clear = _as_bool(clear, False)
    enter = _as_bool(enter, False)
    new_tab = _as_bool(new_tab, False)
    new_window = _as_bool(new_window, False)
    double = _as_bool(double, False)
    som = _as_bool(som, False)
    accept = _as_bool(accept, True)
    all_resources = _as_bool(all_resources, False)
    errors_only = _as_bool(errors_only, False)
    network_idle = _as_bool(network_idle, False)
    full_page = _as_bool(full_page, False)
    if ref is not None:
        ref = int(ref)
    if index is not None:
        index = int(index)
    if x is not None:
        x = float(x)
    if y is not None:
        y = float(y)
    if ms is not None:
        ms = float(ms)
    timeout = float(timeout)
    max_chars = int(max_chars)
    max_dim = int(max_dim)
    clicks = int(clicks)
    log_limit = int(log_limit)
    dx = int(dx)
    dy = int(dy)
    if action == "batch":
        steps = parsed_steps
    elif steps is None and actions is not None:
        steps = actions
    ctx = _AB_CTX[mode]
    where = "the user's Chrome (background tab)" if mode == "chrome" else "the Antigravity built-in browser (right-hand pane)"
    if action == "done":
        if mode != "chrome":
            return "Released built-in browser session."
        detached = 0
        try:
            if _cb_call is _ORIG_CB_CALL and _cb_connect is _ORIG_CB_CONNECT:
                own_by_pid = _cb_own(return_by_pid=True)
                own = {tid for tids in own_by_pid.values() for tid in tids}
                pid_to_bkey = {int(b.get("pid") or 0): b["key"] for b in _cb_connect_all() if b.get("pid")}
                for pid_k, tids in sorted(own_by_pid.items()):
                    for tid in sorted(tids):
                        try:
                            if pid_k > 0:
                                bkey = pid_to_bkey.get(pid_k)
                                if not bkey:
                                    continue
                                _cb_call("detach", tabId=tid, _bridge=bkey)
                            else:
                                _cb_call("detach", tabId=tid)
                            detached += 1
                        except Exception:
                            pass
            else:
                own = _cb_own()
                for tid in sorted(own):
                    try:
                        _cb_call("detach", tabId=tid)
                        detached += 1
                    except Exception:
                        pass
            if tab_id is not None:
                tgt = _ab_pick_by_id(ctx, mode, tab_id)
                _cb_call("detach", tabId=tgt["tabId"], **_cb_target_kw(tgt))
                detached += 1
            elif tab is not None:
                targets = _cb_targets()
                if 0 <= int(tab) < len(targets):
                    tgt = targets[int(tab)]
                    _cb_call("detach", tabId=tgt["tabId"], **_cb_target_kw(tgt))
                    detached += 1
            elif not own:
                if _cb_call is _ORIG_CB_CALL and _cb_connect is _ORIG_CB_CONNECT:
                    for b in _cb_connect_all():
                        try:
                            b_rows = _cb_call("tabs", timeout=5.0, _bridge=b["key"]) or []
                        except Exception:
                            continue
                        for row in b_rows:
                            if row.get("attached"):
                                try:
                                    _cb_call("detach", tabId=row["tabId"], _bridge=b["key"])
                                    detached += 1
                                except Exception:
                                    pass
                else:
                    for row in _cb_call("tabs"):
                        if row.get("attached"):
                            _cb_call("detach", tabId=row["tabId"])
                            detached += 1
        except RuntimeError:
            pass
        ctx["emu"].clear()
        return f"Released Chrome debugger ({detached} tab(s); debugging bar clears)."
    if action == "tabs":
        rows = []
        for i, t in enumerate(_ab_targets(mode)):
            tags = []
            if t.get("profileTag"):
                tags.append(f"[{t['profileTag']}]")
            if t.get("focused"):
                tags.append("[USER_HERE]")
            if t.get("isAgentWindow"):
                tags.append("[AGENT_WIN]")
            cat = t.get("category")
            if cat == "CALLING":
                tags.append("[CALLING]")
            elif t.get("audible") and not t.get("muted"):
                tags.append("[AUDIBLE]")
            if cat and cat != "CALLING":
                tags.append(f"[{cat}]")
            if t.get("pinned"):
                tags.append("[PINNED]")
            if t.get("incognito"):
                tags.append("[INCOGNITO]")
            dlg = t.get("dialog") or ctx["dialogs"].get(t["id"])
            if dlg:
                tags.append(f"[DIALOG:{dlg.get('type')}]")
            tag_s = (" ".join(tags) + " ") if tags else ""
            tid_val = t.get("displayTabId") or (t.get("tabId") if t.get("tabId") is not None else t.get("id"))
            raw_tab_u = str(t.get("url") or "")
            eff_tab_cat = _tab_effective_protected_cat(raw_tab_u, t.get("title", ""), cat)
            safe_tab_u = _redact_tab_url_with_cat(raw_tab_u, eff_tab_cat)[:120]
            safe_tab_ttl = _sanitize_display_title(t.get("title", ""), raw_tab_u, eff_tab_cat or cat)[:70]
            rows.append(f"{i}. [tab_id={tid_val}] {tag_s}{safe_tab_ttl} | {safe_tab_u}")
        return "\n".join(rows) if rows else "No browser tab is open (action='open', url=...)."
    if action == "downloads":
        if mode != "chrome":
            return "Downloads listing is supported on chrome_browser; for app_browser check local workspace/Downloads."
        if _cb_call is _ORIG_CB_CALL and _cb_connect is _ORIG_CB_CONNECT:
            bridges = _cb_connect_all()
            if len(bridges) > 1:
                ordered_dl = sorted(bridges, key=lambda b: (b.get("pid") or 0, b.get("port") or 0))
                items, events, seen_items = [], [], set()
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(ordered_dl))) as pool:
                    futs = [
                        pool.submit(_cb_call, "downloads", 2.5, _bridge=b["key"], _max_attempts=1)
                        for b in ordered_dl
                    ]
                    for fut in futs:
                        try:
                            res = fut.result() or {}
                        except Exception:
                            continue
                        for it in (res.get("items") or []):
                            sig = (it.get("id"), it.get("filename"), it.get("url"))
                            if sig not in seen_items:
                                seen_items.add(sig)
                                items.append(it)
                        events.extend(res.get("recentEvents") or [])
                events.sort(key=lambda e: e.get("ts") or 0)
                return {"items": items[:25], "recentEvents": events[-15:]}
        return _cb_call("downloads")
    if action == "open":
        full_url = _preflight_nav_url(url, tool_label="open", mode=mode,
                                      check_protected=(mode == "chrome"), force=force)
        ref_tab = None
        open_bkey = None
        if mode == "chrome" and (tab is not None or tab_id is not None):
            ref_tab = _ab_resolve_tab(ctx, mode, tab, tab_id, force)
            open_bkey = ref_tab.get("bridgeKey")
            if not open_bkey and ref_tab.get("bridgePid") and _cb_connect is _ORIG_CB_CONNECT:
                want_p = int(ref_tab["bridgePid"])
                b_match = next((b for b in _cb_connect_all() if int(b.get("pid") or 0) == want_p), None)
                if b_match is None:
                    raise RuntimeError(f"Profile pid={want_p} for tab_id={tab_id!r} is not connected")
                open_bkey = b_match["key"]
            existing = _ab_targets(mode) if (new_tab or new_window) else [ref_tab]
        else:
            existing = _ab_targets(mode)
        if mode == "chrome":
            if ref_tab is None:
                last_tab = next((x for x in existing if x["id"] == ctx["last"]), None)
                if last_tab and last_tab.get("bridgeKey"):
                    open_bkey = last_tab["bridgeKey"]
                if tab is None and tab_id is None and (
                    last_tab is None
                    or last_tab.get("category") in ("CALLING", "BANKING", "PRIVATE_CHAT", "EMAIL")
                    or last_tab.get("focused")
                    or (last_tab.get("audible") and not last_tab.get("muted"))
                ):
                    new_tab = True
            has_protected = any(
                x.get("category") in ("CALLING", "BANKING", "PRIVATE_CHAT")
                or (x.get("audible") and not x.get("muted"))
                for x in existing
            )
            has_agent_win = any(x.get("isAgentWindow") for x in existing)
            isolate = bool(new_window or has_protected or has_agent_win)
        else:
            isolate = False
        t = (
            _ab_new_tab(ctx, mode, full_url, isolate=isolate, new_window=bool(new_window), bridge_key=open_bkey)
            if (new_tab or new_window or (not existing and tab is None and tab_id is None)) else None
        )
        note = (
            "in an isolated Chrome window" if (t and t.get("isAgentWindow"))
            else ("in a new tab" if t else ("in the current tab (a new tab could not be opened)" if new_tab else "in the current tab"))
        )
        emu_note = ""
        if t is None:
            t = ref_tab if ref_tab is not None else _ab_resolve_tab(ctx, mode, tab, tab_id, force)
            if mode == "chrome":
                _cb_guard_tab(t, "open", force=force)
                if viewport is not None or device is not None:
                    _cb_guard_tab(t, "viewport", force=force)
                    if not t.get("isAgentWindow") and not force:
                        raise PermissionError(
                            f"[USER_TAB:BLOCKED] Viewport/device emulation on non-[AGENT_WIN] Chrome tab "
                            f"{_safe_tab_diag_label(t)} requires force=true (or open an isolated [AGENT_WIN] tab)."
                        )
            open_prep_ran = bool(_ab_prep(ctx, t, mode))
            if mode == "chrome" and (open_prep_ran or _ab_prep is _ORIG_AB_PREP):
                _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act="open", force=force)
                _cb_guard_tab(t, "open", force=force)
                if viewport is not None or device is not None:
                    _cb_guard_tab(t, "viewport", force=force)
            if viewport is not None or device is not None:
                emu_note = " " + _ab_apply_viewport(ctx, t, mode, viewport, device, force=force)
                if mode == "chrome":
                    _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act="open", force=force)
                    _cb_guard_tab(t, "open", force=force)
            _ab_cdp(ctx, t, "Page.navigate", url=full_url)
        elif viewport is not None or device is not None:
            if mode == "chrome":
                _cb_guard_tab(t, "viewport", force=force)
                if _ab_prep is _ORIG_AB_PREP:
                    _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act="viewport", force=force)
                    _cb_guard_tab(t, "viewport", force=force)
            emu_note = " " + _ab_apply_viewport(ctx, t, mode, viewport, device, force=force)
        ctx["last"] = t["id"]
        _ab_wait_load(ctx, t, 20)
        return f"Opened {note} of {where}.{emu_note} {_ab_state(ctx, t)}"

    ctx.pop("_last_targets", None)
    ctx.pop("_last_raw_tokens", None)
    t = _ab_resolve_tab(ctx, mode, tab, tab_id, force)
    picked_targets = ctx.pop("_last_targets", None)
    picked_raw_tokens = ctx.pop("_last_raw_tokens", None)
    if mode == "chrome":
        _cb_guard_tab(t, action, force=force)
        if viewport is not None or device is not None:
            _cb_guard_tab(t, "viewport", force=force)
            if not t.get("isAgentWindow") and not force:
                raise PermissionError(
                    f"[USER_TAB:BLOCKED] Viewport/device emulation on non-[AGENT_WIN] Chrome tab "
                    f"{_safe_tab_diag_label(t)} requires force=true (or open an isolated [AGENT_WIN] tab)."
                )
    if action == "activate":
        act_prep_ran = bool(_ab_prep(ctx, t, mode)) if (mode == "chrome" and _ab_prep is _ORIG_AB_PREP) else False
        if mode == "chrome" and (act_prep_ran or _ab_prep is _ORIG_AB_PREP):
            _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act="activate", force=force)
            _cb_guard_tab(t, "activate", force=force)
        ctx["last"] = t["id"]
        if mode == "chrome":
            _cb_call("activate", tabId=t["tabId"], **_cb_target_kw(t))
        else:
            _ab_cdp(ctx, t, "Page.bringToFront")
        return f"Activated tab. {_ab_state(ctx, t)}"

    top_pre_ok = (t["id"] in ctx["emu"]) and (t.get("kind") != "chrome" or bool(t.get("attached")))
    top_had_viewport = (viewport is not None or device is not None)
    top_prep_ran = bool(_ab_prep(ctx, t, mode))
    top_was_prepped = top_pre_ok and (not top_prep_ran)
    ctx["last"] = t["id"]
    emu_note = ""
    if viewport is not None or device is not None:
        if mode == "chrome" and (top_prep_ran or _ab_prep is _ORIG_AB_PREP):
            _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act=action, force=force)
            _cb_guard_tab(t, "viewport", force=force)
            _cb_guard_tab(t, action, force=force)
            top_prep_ran = False
        emu_note = _ab_apply_viewport(ctx, t, mode, viewport, device, force=force)
        if action == "viewport":
            return f"{emu_note} {_ab_state(ctx, t)}"
    elif action == "viewport":
        raise ValueError("viewport action requires viewport=[w, h] or device='mobile'|'desktop'|'reset'")

    if action == "batch":
        out_log = []
        image_blocks = []
        t_cur = t
        aborted_expect = False
        seen_nav_keys: set[tuple] = {_ab_nav_key(t_cur)}
        nav_dirty_tabs: set[tuple] = set()
        prep_dirty_tabs: set[tuple] = set()
        tab_row_dirty: set[tuple] = set()
        if mode == "chrome" and (top_prep_ran or top_had_viewport or _ab_prep is _ORIG_AB_PREP):
            prep_dirty_tabs.add(_ab_nav_key(t_cur))
        for idx, st in enumerate(steps, 1):
            act = st.get("action")
            kw = {k: v for k, v in st.items() if k not in ("action", "expect_url", "expect_selector") and v is not None}
            step_force = _as_bool(kw.pop("force", None), force)
            step_tab = kw.pop("tab", None)
            step_tab_id = kw.pop("tab_id", None)
            switched_tab = False
            step_was_prepped = False
            step_picked = None
            step_raw_tokens = None
            if step_tab is not None or step_tab_id is not None:
                ctx.pop("_last_targets", None)
                ctx.pop("_last_raw_tokens", None)
                t_next = _ab_resolve_tab(ctx, mode, step_tab, step_tab_id, step_force)
                step_picked = ctx.pop("_last_targets", None)
                step_raw_tokens = ctx.pop("_last_raw_tokens", None)
                if mode == "chrome":
                    _cb_guard_tab(t_next, act, force=step_force)
                step_pre_ok = (t_next["id"] in ctx["emu"]) and (t_next.get("kind") != "chrome" or bool(t_next.get("attached")))
                step_prep_ran = bool(_ab_prep(ctx, t_next, mode))
                step_was_prepped = step_pre_ok and (not step_prep_ran)
                t_cur = t_next
                if mode == "chrome" and (step_prep_ran or _ab_prep is _ORIG_AB_PREP):
                    prep_dirty_tabs.add(_ab_nav_key(t_cur))
                ctx["last"] = t_cur["id"]
                switched_tab = True
            nk = _ab_nav_key(t_cur)
            seen_nav_keys.add(nk)
            if mode == "app" and act in ("click", "hover", "type", "press", "scroll"):
                if not _ab_shown(ctx, t_cur):
                    raise RuntimeError(f"Tab {_safe_tab_diag_label(t_cur)} is not shown in the pane; clicks/keys do not reach hidden tabs.")
            is_pure_sleep_wait = (
                act == "wait"
                and not kw.get("selector")
                and not kw.get("text")
                and not _as_bool(kw.get("network_idle"), False)
                and not st.get("expect_url")
                and not st.get("expect_selector")
            )
            need_refresh = ((nk in nav_dirty_tabs or nk in prep_dirty_tabs) and not is_pure_sleep_wait)
            if need_refresh:
                if nk in tab_row_dirty and mode == "chrome":
                    tab_row_dirty.discard(nk)
                    want_toks_r = _ab_tab_tokens(t_cur)
                    for cand_r in (_ab_targets("chrome") or []):
                        if want_toks_r and (_ab_tab_tokens(cand_r) & want_toks_r):
                            for rk in ("audible", "muted", "focused", "windowState", "windowFocused", "isAgentWindow"):
                                if rk in cand_r:
                                    t_cur[rk] = cand_r[rk]
                            break
                _ab_refresh_tab_meta(ctx, mode, t_cur, strict=True, step_idx=idx, act=act, force=step_force)
                prep_dirty_tabs.discard(nk)
                if mode == "chrome":
                    _cb_guard_tab(t_cur, act, force=step_force)
            elif not switched_tab and mode == "chrome":
                _cb_guard_tab(t_cur, act, force=step_force)
            if st.get("expect_url"):
                try:
                    cur_u = _ab_eval(ctx, t_cur, "location.href", 3, read_only=True) or ""
                except RuntimeError as exc:
                    if act == "dialog" and re.search(r"\bjs \w+ dialog open:", str(exc or "").lower()):
                        cur_u = t_cur.get("url") or ""
                    else:
                        raise
                if str(st["expect_url"]).lower() not in str(cur_u).lower():
                    aborted_expect = True
                    out_log.append(f"Step {idx} aborted: current tab URL did not match expect_url")
                    break
            if st.get("expect_selector"):
                if not _ab_eval(ctx, t_cur, f"!!document.querySelector({json.dumps(st['expect_selector'])})", 3, read_only=True):
                    aborted_expect = True
                    out_log.append(f"Step {idx} aborted: expect_selector did not match")
                    break
            if act == "activate":
                ctx["last"] = t_cur["id"]
                if mode == "chrome":
                    _cb_call("activate", tabId=t_cur["tabId"], **_cb_target_kw(t_cur))
                    t_cur["focused"] = True
                    t_cur["windowState"] = "normal"
                else:
                    _ab_cdp(ctx, t_cur, "Page.bringToFront")
                nav_dirty_tabs.add(_ab_nav_key(t_cur))
                if mode == "chrome" and not t_cur.get("isAgentWindow"):
                    tab_row_dirty.add(_ab_nav_key(t_cur))
                r = "Activated tab."
            else:
                if act == "wait":
                    ms_v = kw.pop("ms", None)
                    sec_v = kw.pop("seconds", None)
                    if ms_v is not None:
                        kw["ms"] = ms_v
                    elif sec_v is not None and "timeout" not in kw:
                        kw["timeout"] = max(0.05, float(sec_v))
                before_for_click = None
                if act == "click":
                    can_reuse_snap = (
                        not need_refresh
                        and not st.get("expect_url")
                        and not st.get("expect_selector")
                    )
                    if switched_tab and can_reuse_snap and step_was_prepped:
                        before_for_click = _ab_preclick_tokens(ctx, mode, t_cur, step_picked, step_raw_tokens, force=step_force)
                    elif not switched_tab and idx == 1 and can_reuse_snap and top_was_prepped and not top_had_viewport:
                        before_for_click = _ab_preclick_tokens(ctx, mode, t_cur, picked_targets, picked_raw_tokens, force=step_force)
                    else:
                        before_for_click = _ab_preclick_tokens(ctx, mode, t_cur, force=step_force)
                was_min = (mode == "chrome" and t_cur.get("windowState") == "minimized")
                batch_ref: dict = {"new_tab": None}
                r = _ab_exec_step(
                    ctx, mode, t_cur, act,
                    include_state=False, in_batch=True,
                    before_ids=before_for_click,
                    batch_ref=batch_ref, force=step_force, **kw,
                )
                if batch_ref.get("new_tab") is not None:
                    nav_dirty_tabs.add(_ab_nav_key(t_cur))
                    t_cur = batch_ref["new_tab"]
                    nk_new = _ab_nav_key(t_cur)
                    nav_dirty_tabs.add(nk_new)
                    seen_nav_keys.add(nk_new)
                    ctx["last"] = t_cur["id"]
                    if bool(_ab_prep(ctx, t_cur, mode)) and mode == "chrome":
                        prep_dirty_tabs.add(nk_new)
                elif act == "wait":
                    nav_dirty_tabs.update(seen_nav_keys)
                elif act in ("reload", "back", "forward"):
                    nav_dirty_tabs.add(_ab_nav_key(t_cur))
                    try:
                        _ab_eval(ctx, t_cur, "delete window.__agyRefs; true", 2)
                    except Exception:
                        pass
                    _ab_refresh_tab_meta(ctx, mode, t_cur, strict=(idx < len(steps)), step_idx=idx, act=act, force=step_force)
                elif act in ("click", "type", "eval", "dialog", "press", "select", "hover", "scroll", "upload"):
                    nav_dirty_tabs.add(_ab_nav_key(t_cur))
                elif was_min and t_cur.get("windowState") != "minimized":
                    nav_dirty_tabs.add(_ab_nav_key(t_cur))
            if isinstance(r, list):
                imgs = [b for b in r if isinstance(b, dict) and b.get("type") == "image"]
                txts = [b.get("text", "") for b in r if isinstance(b, dict) and b.get("type") == "text"]
                image_blocks.extend(imgs)
                summary = (txts[0] if txts else f"captured {len(imgs)} image(s)").splitlines()[0][:120]
            else:
                summary = str(r).splitlines()[0][:120]
            out_log.append(f"{idx}. {act}: {summary}")
        if aborted_expect:
            if _ab_state is _ORIG_AB_STATE:
                st_tail = _ab_state(ctx, t_cur, redact_url=True)
            else:
                try:
                    st_tail = _ab_state(ctx, t_cur, redact_url=True)
                except TypeError:
                    try:
                        _ab_state(ctx, t_cur)
                    except Exception:
                        pass
                    tid_fb = t_cur.get("displayTabId") if t_cur.get("displayTabId") is not None else (
                        t_cur.get("tabId") if t_cur.get("tabId") is not None else t_cur.get("id")
                    )
                    tid_fb_s = f" tab_id={tid_fb}" if tid_fb is not None else ""
                    u_fb = _redact_dest_url_for_diag(str(t_cur.get("url") or "").strip()) if t_cur.get("url") else "(redacted)"
                    st_tail = f"[tab{tid_fb_s}: {u_fb[:140]}]"
        else:
            st_tail = _ab_state(ctx, t_cur)
        text_out = "\n".join(out_log) + f"\n{st_tail}"
        if image_blocks:
            return [*image_blocks, {"type": "text", "text": text_out}]
        return text_out

    if mode == "app" and action in ("click", "hover", "type", "press", "scroll") and not _ab_shown(ctx, t):
        raise RuntimeError(f"Tab {_safe_tab_diag_label(t)} is not shown in the pane; clicks/keys do not reach hidden tabs.")
    is_top_pure_sleep = (
        action == "wait"
        and not selector
        and not text
        and not network_idle
    )
    if mode == "chrome" and not is_top_pure_sleep and (
        top_prep_ran or top_had_viewport or _ab_prep is _ORIG_AB_PREP
    ):
        _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act=action, force=force)
        _cb_guard_tab(t, action, force=force)
        top_was_prepped = False
    before = None
    if action == "click":
        if top_was_prepped and not top_had_viewport:
            before = _ab_preclick_tokens(ctx, mode, t, picked_targets, picked_raw_tokens, force=force)
        else:
            before = _ab_preclick_tokens(ctx, mode, t, force=force)
    return _ab_exec_step(
        ctx, mode, t, action,
        url=url, selector=selector, text=text, index=index, x=x, y=y, key=key,
        script=script, max_chars=max_chars, clear=clear, enter=enter, timeout=timeout,
        dy=dy, max_dim=max_dim, double=double, ref=ref, som=som, region=region,
        clicks=clicks, dx=dx, files=files, accept=accept, log_filter=log_filter,
        all_resources=all_resources, log_limit=log_limit, force=force, code=code,
        errors_only=errors_only, network_idle=network_idle, full_page=full_page,
        viewport=viewport, device=device, ms=ms,
        include_state=True, in_batch=False, before_ids=before, emu_note=emu_note,
    )


# ---------------------------------------------------------------- Macros (record & replay)
# macro(start) records every successful input action; macro(stop) saves it as JSON in ~/.gemini/macros; macro(play)
# runs it again with no model in the loop. Steps are stored portably: windows by process + class + title (refs and
# HWNDs do not survive), elements by name / automation id / type / index, coordinates relative to their window.
# Text typed into password fields is never stored: it becomes a {{password}} parameter.
MACRO_DIR = Path(os.environ.get("AGY_CU_MACRO_DIR", str(Path.home() / ".gemini" / "macros")))
MACRO_SKIP = {"list_windows", "get_foreground_window", "observe", "ui_tree", "read_text", "capture_window",
              "take_screenshot", "cdp_list_tabs", "browser_get_active_tab", "start_overlay", "stop_overlay", "macro",
              "desktop_batch"}
_MACRO = {"rec": None, "playing": False}
_PARAM_RE = cu_helpers._MACRO_PARAM_RE


def _macro_name(name) -> str:
    n = re.sub(r"[^\w\-]+", "-", str(name or "").strip(), flags=re.UNICODE).strip("-")[:60]
    if not n:
        raise ValueError("macro needs a name (letters, digits, - or _)")
    return n


if _IS_WINDOWS:
    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]


def _recycle(path: Path) -> None:
    """Move a file to the Recycle Bin (FO_DELETE + FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT)."""
    op = _SHFILEOPSTRUCTW(None, 3, str(path.resolve()) + "\0", None, 0x40 | 0x10 | 0x4, False, None, None)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) or path.exists():
        raise RuntimeError(f"could not move {path} to the Recycle Bin")


_MACRO_TITLE_KEY_CACHE: list[bytes] = []


def _macro_title_key() -> bytes:
    if _MACRO_TITLE_KEY_CACHE:
        return _MACRO_TITLE_KEY_CACHE[0]
    key_path = Path(tempfile.gettempdir()) / "agy_cu_macro_salt.bin"
    try:
        if key_path.is_file():
            raw = key_path.read_bytes()
            if len(raw) == 32:
                _MACRO_TITLE_KEY_CACHE.append(raw)
                return raw
        raw = os.urandom(32)
        key_path.write_bytes(raw)
        _MACRO_TITLE_KEY_CACHE.append(raw)
        return raw
    except Exception:
        raw = os.urandom(32)
        _MACRO_TITLE_KEY_CACHE.append(raw)
        return raw


def _macro_title_hmac(proc: str, cls: str, raw_title: str) -> str:
    msg = f"{proc or ''}\0{cls or ''}\0{str(raw_title or '')}".encode("utf-8", "surrogatepass")
    return hmac.new(_macro_title_key(), msg, hashlib.sha256).hexdigest()[:32]


def _win_ident(h) -> dict | None:
    h = _root(int(h)) if h else 0
    if not h:
        return None
    p_nm = _process_name(h)
    c_nm = _class_name(h)
    raw_t = _window_text(h) or ""
    return {
        "hwnd": int(h),
        "process": p_nm,
        "class": c_nm,
        "title": _safe_win_title(raw_t, p_nm, max_len=120, placeholder=""),
        "title_hmac": _macro_title_hmac(p_nm, c_nm, raw_t) if raw_t else "",
    }


def _key_target(a: dict) -> int:
    return int(a.get("hwnd") or u32.GetForegroundWindow() or 0)


def _is_password(c) -> bool:
    try:
        return bool(c.IsPassword)
    except Exception:
        return False


def _is_password_or_unknown(c) -> bool:
    """Fail-closed password check for macro recording when UIA IsPassword is unavailable."""
    if c is None:
        return True
    try:
        val = c.IsPassword
    except Exception:
        return True
    if val is None:
        return True
    return bool(val)


def _element_index(h: int, c) -> int:
    """Position of c among the matches _find_element would return for its own name/id/type (0 if unsure)."""
    try:
        rid = tuple(c.GetRuntimeId())
        root, _ = _ui_root(h)
        q = _norm(c.Name)
        exact, prefix, partial = [], [], []
        for _, x, (l, t, r, b) in _walk_ui(root, 45, 8000, 8.0):
            if r - l <= 0 or b - t <= 0 or not _matches(x, c.Name or None, c.AutomationId or None, c.ControlTypeName):
                continue
            xn = _norm(x.Name)
            (exact if not q or xn == q else prefix if xn.startswith(q) else partial).append(x)
        for i, x in enumerate(exact + prefix + partial):
            if tuple(x.GetRuntimeId()) == rid:
                return i
    except Exception:
        pass
    return 0


def _element_spec(name: str, a: dict) -> tuple[dict, int, object]:
    if a.get("ref") is not None:
        h, c = _ref_get(a["ref"], a.get("hwnd"))
        spec = {"name": c.Name or None, "automation_id": c.AutomationId or None,
                "control_type": c.ControlTypeName, "index": _element_index(h, c)}
    else:
        h, c = _resolve_hwnd(a.get("hwnd")), None
        if name == "set_value" and (a.get("name") or a.get("automation_id") or a.get("control_type")):
            try:
                c = _find_element(h, a.get("name"), a.get("automation_id"), a.get("control_type") or None, int(a.get("index", 0)))
            except Exception:
                c = None
        spec = {k: a.get(k) for k in ("name", "automation_id", "control_type")}
        spec["index"] = int(a.get("index", 0))
    return {k: v for k, v in spec.items() if v not in (None, "")}, h, c


def _rel(h: int, x: int, y: int) -> list[int]:
    w = _window_info(h)
    return [int(x) - w["x"], int(y) - w["y"]]


_AB_MACRO_ACTIONS = {"open", "activate", "click", "hover", "type", "select", "press", "scroll", "wait",
                     "back", "forward", "reload", "upload"}


def _macro_capture(name: str, a: dict) -> dict | None:
    """Portable form of one tool call, taken before it runs (refs and shot_ids are only valid now)."""
    if name in MACRO_SKIP:
        return None
    step = {"tool": name, "args": {}}
    keep = lambda *ks: {k: a[k] for k in ks if a.get(k) not in (None, "")}  # noqa: E731
    if name == "launch_app":
        step["args"] = keep("app", "args", "wait")
    elif name == "focus_window":
        step["win"] = _win_ident(a["hwnd"]) if a.get("hwnd") else None
        step["args"] = {} if a.get("hwnd") else keep("title")
    elif name == "wait":
        step["args"] = keep("seconds")
    elif name == "wait_for":
        step["win"] = _win_ident(_resolve_hwnd(a.get("hwnd")))
        step["args"] = keep("query", "control_type", "timeout", "gone", "scope")
    elif name in ("click_element", "set_value"):
        spec, h, c = _element_spec(name, a)
        step["win"], step["args"] = _win_ident(h), spec
        if name == "click_element":
            step["args"].update(keep("button", "double", "clicks"))
        else:
            step["args"].update(keep("method"))
            step["args"]["value"] = "{{password}}" if _is_password_or_unknown(c) else a["value"]
    elif name == "type_text":
        step["win"] = _win_ident(_key_target(a))
        try:
            secret = _is_password_or_unknown(_auto().GetFocusedControl())
        except Exception:
            secret = True
        step["args"] = keep("enter", "method")
        step["args"]["text"] = "{{password}}" if secret else a["text"]
    elif name in ("hotkey", "key_event"):
        step["win"] = _win_ident(_key_target(a))
        step["args"] = keep("combo", "key", "action", "duration")
        if name == "hotkey" and "combo" not in step["args"] and a.get("keys") not in (None, ""):
            step["args"]["combo"] = a["keys"]
    elif name in ("click_screen", "mouse_move", "scroll", "drag"):
        if name == "drag":
            x, y = _to_screen(a["x1"], a["y1"], a.get("shot_id"))
            x2, y2 = _to_screen(a["x2"], a["y2"], a.get("shot_id"))
        elif name == "scroll" and (a.get("x") is None or a.get("y") is None):
            x = y = None
        else:
            x, y = _to_screen(a["x"], a["y"], a.get("shot_id"))
        if x is None:
            h = _key_target(a)
        elif a.get("shot_id") in _SHOTS and _SHOTS[a["shot_id"]]["hwnd"]:
            h = _SHOTS[a["shot_id"]]["hwnd"]
        else:
            h = _root(u32.WindowFromPoint(wintypes.POINT(int(x), int(y))) or 0)
        step["win"] = _win_ident(h)
        if x is not None:
            step["rel"] = _rel(h, x, y)
        if name == "drag":
            step["rel2"] = _rel(h, x2, y2)
        step["args"] = keep("button", "double", "clicks", "direction", "amount", "duration")
    elif name in ("browser_open_tab", "browser_navigate", "browser_close_tab"):
        step["win"] = _win_ident(a.get("hwnd") or find_chrome_window() or 0)
        step["args"] = keep("url")
    elif name == "cdp_action":
        step["args"] = {k: v for k, v in a.items() if k not in ("tab_index", "auto_launch", "clear_logs", "force", "confirm")}
        fsel = str(step["args"].get("fill_selector") or "").lower()
        if "fill_text" in step["args"] and (
            not fsel.strip()
            or "password" in fsel
            or "passwd" in fsel
            or re.search(r"(?:^|[^a-z0-9])(?:pwd|pass|pin|otp)(?:$|[^a-z0-9])", fsel)
        ):
            step["args"]["fill_text"] = "{{password}}"
    elif name in ("app_browser", "chrome_browser"):
        act = a.get("action")
        if act not in _AB_MACRO_ACTIONS:
            return None
        mode = "chrome" if name == "chrome_browser" else "app"
        step["browser_mode"] = mode
        b_args = keep("action", "url", "selector", "text", "index", "x", "y", "key", "clear",
                      "enter", "new_tab", "new_window", "timeout", "ms", "dy", "dx", "double",
                      "clicks", "files", "accept", "viewport", "device", "tab_id", "script", "code")
        m_force = _as_bool(a.get("force"), False)
        if a.get("ref") is not None and act in ("click", "hover", "type", "select", "upload"):
            try:
                ctx = _AB_CTX[mode]
                t = _ab_resolve_tab(ctx, mode, a.get("tab"), a.get("tab_id"), m_force)
                if mode == "chrome":
                    _cb_guard_tab(t, act, force=m_force)
                m_prep_ran = bool(_ab_prep(ctx, t, mode))
                if mode == "chrome" and (m_prep_ran or _ab_prep is _ORIG_AB_PREP):
                    _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act=act, force=m_force)
                    _cb_guard_tab(t, act, force=m_force)
                info = _ab_eval(
                    ctx, t,
                    f"""((bag, ref) => {{
                      const rec = (bag || {{}})[ref];
                      if (!rec || !rec.el || !rec.el.isConnected) return null;
                      const el = rec.el, tag = el.tagName.toLowerCase();
                      const type = tag === 'input'
                        ? String(el.type || (el.getAttribute && el.getAttribute('type')) || '').toLowerCase()
                        : String(el.type || '').toLowerCase();
                      const isPwd = (tag === 'input' && type === 'password');
                      const esc = ((el.ownerDocument && el.ownerDocument.defaultView) || window).CSS.escape;
                      let sel = '';
                      if (el.id && !/^\\d/.test(el.id)) sel = '#' + esc(el.id);
                      else if (el.getAttribute('data-testid')) sel = tag + '[data-testid=' + JSON.stringify(el.getAttribute('data-testid')) + ']';
                      else if (el.getAttribute('name')) sel = tag + '[name=' + JSON.stringify(el.getAttribute('name')) + ']';
                      else if (el.getAttribute('aria-label')) sel = tag + '[aria-label=' + JSON.stringify(el.getAttribute('aria-label')) + ']';
                      else if (isPwd) sel = 'input[type="password"]';
                      const rawVal = isPwd ? '' : (el.value || '');
                      const label = (el.innerText || rawVal || (el.getAttribute && el.getAttribute('aria-label')) || el.placeholder || el.title || '').replace(/\\s+/g, ' ').trim().slice(0, 60);
                      return {{ type, sel, label }};
                    }})(window.__agyRefs, {int(a['ref'])})""",
                )
                if isinstance(info, dict):
                    if (info.get("type") == "password" or "type" not in info) and act == "type" and "text" in b_args:
                        b_args["text"] = "{{password}}"
                    if info.get("sel") and not b_args.get("selector"):
                        b_args["selector"] = info["sel"]
                    elif act in ("click", "hover") and info.get("label") and info.get("type") != "password" and not b_args.get("text"):
                        b_args["text"] = info["label"]
                elif act == "type" and "text" in b_args:
                    b_args["text"] = "{{password}}"
            except Exception:
                if act == "type" and "text" in b_args:
                    b_args["text"] = "{{password}}"
        elif act == "type" and b_args.get("selector") and "text" in b_args:
            try:
                ctx = _AB_CTX[mode]
                t = _ab_resolve_tab(ctx, mode, a.get("tab"), a.get("tab_id"), m_force)
                if mode == "chrome":
                    _cb_guard_tab(t, act, force=m_force)
                m_prep_ran = bool(_ab_prep(ctx, t, mode))
                if mode == "chrome" and (m_prep_ran or _ab_prep is _ORIG_AB_PREP):
                    _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act=act, force=m_force)
                    _cb_guard_tab(t, act, force=m_force)
                idx_q = int(b_args["index"]) if b_args.get("index") is not None else None
                hit_m = _ab_eval(
                    ctx, t,
                    f"{cu_helpers.AB_FIND_JS_V2}({json.dumps({'selector': b_args['selector'], 'text': None, 'index': idx_q, 'focus': False})})",
                )
                if not isinstance(hit_m, dict) or "type" not in hit_m or hit_m.get("type") == "password":
                    b_args["text"] = "{{password}}"
            except Exception:
                b_args["text"] = "{{password}}"
        elif act == "type" and "text" in b_args:
            try:
                ctx = _AB_CTX[mode]
                t = _ab_resolve_tab(ctx, mode, a.get("tab"), a.get("tab_id"), m_force)
                if mode == "chrome":
                    _cb_guard_tab(t, act, force=m_force)
                m_prep_ran = bool(_ab_prep(ctx, t, mode))
                if mode == "chrome" and (m_prep_ran or _ab_prep is _ORIG_AB_PREP):
                    _ab_refresh_tab_meta(ctx, mode, t, strict=True, step_idx=1, act=act, force=m_force)
                    _cb_guard_tab(t, act, force=m_force)
                _apw_m = _ab_eval(ctx, t, cu_helpers.AB_ACTIVE_IS_PASSWORD_JS, 2, read_only=True)
                if _apw_m is not False:
                    b_args["text"] = "{{password}}"
            except Exception:
                b_args["text"] = "{{password}}"
        step["args"] = b_args
    else:
        return None
    return step


def _macro_after(step: dict, name: str, res) -> None:
    if name == "launch_app" and isinstance(res, str):
        m = re.search(r"HWND (\d+)", res)
        if m:
            step["launched"] = int(m.group(1))
    elif name == "focus_window" and not step.get("win"):
        step["win"], step["args"] = _win_ident(u32.GetForegroundWindow()), {}
    elif name in ("app_browser", "chrome_browser") and isinstance(res, str):
        if step.get("args", {}).get("action") == "type" and "text" in step["args"] and "Typed <password>" in res:
            step["args"]["text"] = "{{password}}"
    elif name == "cdp_action":
        if "_cdp_last_pwd" in _MACRO:
            was_cdp_pwd = bool(_MACRO.pop("_cdp_last_pwd", False))
        else:
            was_cdp_pwd = bool(getattr(_CDP_STATE, "last_filled_password", False))
        _CDP_STATE.last_filled_password = False
        if "fill_text" in step.get("args", {}) and was_cdp_pwd:
            step["args"]["fill_text"] = "{{password}}"
    elif name == "type_text" and isinstance(res, str):
        if "(password field)" in res and "text" in step.get("args", {}):
            step["args"]["text"] = "{{password}}"
    elif name == "set_value" and isinstance(res, str):
        if "password field)" in res and "value" in step.get("args", {}):
            step["args"]["value"] = "{{password}}"


def _find_macro_window(ident: dict, hmap: dict, timeout: float) -> int:
    deadline = time.time() + max(0.0, timeout)
    orig_h = ident["hwnd"]
    h0 = int(orig_h or 0)
    while True:
        if orig_h in hmap:
            hm = hmap[orig_h]
            if hm and u32.IsWindow(hm) and _process_name(hm) == ident["process"] and _class_name(hm) == ident["class"]:
                return hm
        same = [w for w in enum_open_windows(False)
                if _class_name(w["hwnd"]) == ident["class"] and _process_name(w["hwnd"]) == ident["process"]]
        if h0 and u32.IsWindow(h0) and _process_name(h0) == ident["process"] and _class_name(h0) == ident["class"]:
            if not any(w["hwnd"] == h0 for w in same):
                same.append({"hwnd": h0, "title": _window_text(h0) or ""})
        if same:
            fg = int(u32.GetForegroundWindow() or 0)
            ident_proc = ident.get("process") or ""
            ident_cls = ident.get("class") or ""
            ident_hmac = ident.get("title_hmac") or ""
            ident_norm = _safe_win_title(ident.get("title", ""), ident_proc, max_len=0, placeholder="")
            def _score_cand(w: dict) -> tuple:
                w_raw = str(w.get("title") or "")
                w_norm = _safe_win_title(w_raw, ident_proc, max_len=0, placeholder="")
                hmac_ok = bool(ident_hmac) and (_macro_title_hmac(ident_proc, ident_cls, w_raw) == ident_hmac)
                exact_ok = hmac_ok or (not ident_hmac and ((bool(ident_norm) and w_norm[:120] == ident_norm[:120]) or w_raw[:120] == str(ident.get("title") or "")))
                norm_eq = bool(ident_norm) and (w_norm[:120] == ident_norm[:120])
                sim = 1.0 if hmac_ok else difflib.SequenceMatcher(None, w_norm[:120], ident_norm[:120]).ratio()
                return (hmac_ok, exact_ok, norm_eq, sim, w["hwnd"] == h0, w["hwnd"] == fg)
            best = max(same, key=_score_cand)
            hmap[orig_h] = best["hwnd"]
            return best["hwnd"]
        if time.time() >= deadline:
            raise RuntimeError(f"window not found: {ident['process']} '{_safe_win_title(ident.get('title', ''), ident.get('process', ''), max_len=60)}' ({ident['class']})")
        _sleep(0.3)


def _fill(v, params: dict):
    if isinstance(v, str):
        return _PARAM_RE.sub(lambda m: str(params[m.group(1)]), v)
    if isinstance(v, (list, tuple)):
        return [_fill(x, params) for x in v]
    if isinstance(v, dict):
        return {k: _fill(val, params) for k, val in v.items()}
    return v


def _macro_call(tool: str, args: dict, retry_s: float):
    """Run one replayed step through the same prevalidation & guard as a model call; element lookups retry while the UI loads."""
    _prevalidate_tool_call(tool, args)
    deadline = time.time() + retry_s
    while True:
        try:
            _guard(tool, args)
            return _dispatch(tool, args)
        except RuntimeError as exc:
            msg = str(exc)
            if time.time() >= deadline or not any(s in msg for s in ("No matching UI element", "Only ", "no on-screen")):
                raise
            _sleep(0.4)


def _redact_macro_url_preview(u_val) -> str:
    if not isinstance(u_val, str) or not u_val:
        return ""
    if _PARAM_RE.fullmatch(u_val.strip()):
        return u_val
    saved_ph: list[str] = []
    def _save_ph(m: re.Match) -> str:
        idx = len(saved_ph)
        saved_ph.append(m.group(0))
        return f"__AGY_PH_{idx}__"
    masked = _PARAM_RE.sub(_save_ph, u_val)
    red = _redact_dest_url_for_diag(masked)
    for idx, tok in enumerate(saved_ph):
        red = red.replace(f"__AGY_PH_{idx}__", tok)
    return red


def _redact_macro_preview_text(val) -> str:
    if not isinstance(val, str) or not val:
        return ""
    if _PARAM_RE.fullmatch(val.strip()):
        return val
    saved_ph: list[str] = []
    def _save_ph(m: re.Match) -> str:
        idx = len(saved_ph)
        saved_ph.append(m.group(0))
        return f"__AGY_PH_{idx}__"
    masked = _PARAM_RE.sub(_save_ph, val)
    red = _redact_inline_urls(masked)
    red = re.sub(r"\?(?=[^\s'\"<>\]]*=)[^\s'\"<>\]]+", "?<redacted>", red)
    for idx, tok in enumerate(saved_ph):
        red = red.replace(f"__AGY_PH_{idx}__", tok)
    return red


def _macro_steps_text(steps: list) -> list[str]:
    cu_helpers.validate_macro_steps_list(steps)
    out = []
    for i, s in enumerate(steps, 1):
        a = s.get("args") or {}
        url_prev = _redact_macro_url_preview(a.get("url")) if a.get("url") else ""
        raw_what = a.get("name") or a.get("automation_id") or a.get("combo") or a.get("key") or url_prev or a.get("app")
        what = _redact_macro_preview_text(raw_what) if isinstance(raw_what, str) else raw_what
        shown = lambda v: v if _PARAM_RE.fullmatch(str(v).strip()) else f"<{len(str(v))} chars>"  # noqa: E731 - text may be private
        if s["tool"] == "type_text":
            what = shown(a.get("text", ""))
        elif s["tool"] == "set_value":
            val_prev = shown(a.get("value", ""))
            what = f"{what} = {val_prev}" if what else val_prev
        elif s["tool"] == "cdp_action":
            what = url_prev or _redact_macro_preview_text(
                a.get("click_selector") or a.get("fill_selector") or a.get("wait_selector") or ""
            )
        elif s["tool"] in ("browser_open_tab", "browser_navigate"):
            what = url_prev
        elif s["tool"] in ("app_browser", "chrome_browser"):
            act = a.get("action", "")
            sel_prev = _redact_macro_preview_text(a.get("selector") or "")
            t_prev = (
                shown(a["text"]) if act in ("type", "select", "dialog") and "text" in a
                else _redact_macro_preview_text(a.get("text") or "")
            ) or ""
            tgt = sel_prev or url_prev or t_prev
            what = f"{act} {tgt}".strip()
        win = s.get("win") or {}
        if isinstance(win, dict) and win:
            w_proc = str(win.get("process") or "")
            w_ttl_raw = str(win.get("title") or "")
            w_cat = cu_helpers.classify_desktop_window(w_proc, w_ttl_raw)
            w_ttl = "" if w_cat in ("CALLING", "BANKING") else _redact_macro_preview_text(w_ttl_raw)[:40]
            where = f" in {w_proc} '{w_ttl}'"
        else:
            where = ""
        out.append(f"{i}. {s['tool']}{' ' + repr(what) if what else ''}{where}")
    return out


def macro(action: str, name: str | None = None, description: str = "", params: dict | None = None,
          dry_run: bool = False, confirm: bool = False, from_step: int = 1, step_delay: float = 0.3,
          to_step: int = 0, force: bool = False) -> str:
    params = cu_helpers.validate_macro_params_dict(params)
    dry_run = _as_bool(dry_run, False)
    confirm = _as_bool(confirm, False)
    force = _as_bool(force, False)
    if action == "start":
        n = _macro_name(name)
        _MACRO["rec"] = {"name": n, "description": _redact_macro_preview_text(description), "steps": [], "started": time.strftime("%Y-%m-%d %H:%M")}
        return (f"Recording macro '{n}': every successful input action from now on is saved (observe/screenshots "
                f"are not). Finish with macro(action='stop'); macro(action='cancel') discards it.")
    if action == "cancel":
        _MACRO["rec"] = None
        return "Recording discarded."
    if action == "stop":
        rec = _MACRO["rec"]
        if not rec:
            raise RuntimeError("Not recording: call macro(action='start', name=...) first")
        if not rec["steps"]:
            raise RuntimeError("Nothing recorded yet (only input actions are recorded); keep going or cancel")
        cu_helpers.validate_macro_steps_list(rec["steps"])
        new_steps = cu_helpers.parameterize_macro_steps(rec["steps"], params)
        new_step_args = [s.get("args") or {} for s in new_steps]
        bad_ph_stop = cu_helpers.find_invalid_macro_placeholders(new_step_args)
        if bad_ph_stop:
            raise ValueError(f"macro '{rec['name']}' contains invalid placeholder(s): {bad_ph_stop}")
        names = sorted(cu_helpers.extract_macro_placeholders(new_step_args))
        summary_lines = _macro_steps_text(new_steps)
        data = {"name": rec["name"], "description": _redact_macro_preview_text(description or rec["description"]), "created": rec["started"],
                "params": names, "steps": new_steps}
        MACRO_DIR.mkdir(parents=True, exist_ok=True)
        path = MACRO_DIR / f"{rec['name']}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        _MACRO["rec"] = None
        return (f"Saved macro '{rec['name']}' ({len(new_steps)} steps, params: {names or 'none'}) to {path}\n"
                + "\n".join(summary_lines))
    if action == "list":
        MACRO_DIR.mkdir(parents=True, exist_ok=True)
        rows = []
        for p in sorted(MACRO_DIR.glob("*.json")):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                d_desc = _redact_macro_preview_text(str(d.get("description") or ""))
                d_steps = d["steps"]
                d_params = (
                    sorted(cu_helpers.extract_macro_placeholders([
                        cu_helpers.strip_macro_auth_flags(dict(st.get("args") or {}))
                        for st in d_steps if isinstance(st, dict)
                    ]))
                    if isinstance(d_steps, list)
                    else (d.get("params") or [])
                )
                rows.append(f"- {d['name']}: {d_desc} ({len(d_steps)} steps"
                            f"{', params ' + ', '.join(d_params) if d_params else ''})")
            except Exception:
                rows.append(f"- {p.stem}: unreadable")
        state = f"Recording '{_MACRO['rec']['name']}' ({len(_MACRO['rec']['steps'])} steps so far)\n" if _MACRO["rec"] else ""
        return state + ("\n".join(rows) if rows else f"No macros in {MACRO_DIR}")
    path = MACRO_DIR / f"{_macro_name(name)}.json"
    if not path.is_file():
        raise RuntimeError(f"No macro '{name}' (macro(action='list') shows them)")
    data = json.loads(path.read_text(encoding="utf-8"))
    if action == "show":
        cu_helpers.validate_macro_params_manifest(data.get("params"))
        cu_helpers.validate_macro_steps_list(data.get("steps"))
        show_params = sorted(cu_helpers.extract_macro_placeholders([
            cu_helpers.strip_macro_auth_flags(dict(st.get("args") or {})) for st in data["steps"]
        ]))
        show_desc = _redact_macro_preview_text(str(data.get("description") or ""))
        return (f"{data['name']}: {show_desc}\nparams: {show_params or 'none'}\n"
                + "\n".join(_macro_steps_text(data["steps"])))
    if action == "export_python":
        safe_data = {**data, "description": _redact_macro_preview_text(str(data.get("description") or ""))}
        return cu_helpers.macro_to_python(safe_data, _HERE)
    if action == "delete":
        _recycle(path)
        return f"Moved {path.name} to the Recycle Bin."
    if action != "play":
        raise ValueError("action must be start, stop, cancel, list, show, play, export_python or delete")
    cu_helpers.validate_macro_params_manifest(data.get("params"))
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"macro '{data['name']}' has no steps")
    cu_helpers.validate_macro_steps_list(steps)
    first = max(1, int(from_step))
    last = min(len(steps), int(to_step)) if to_step and int(to_step) > 0 else len(steps)
    if first > last:
        raise ValueError(f"from_step={first} exceeds to_step/length={last}")
    stripped_step_args = [cu_helpers.strip_macro_auth_flags(dict(s.get("args") or {})) for s in steps]
    bad_ph_play = cu_helpers.find_invalid_macro_placeholders(stripped_step_args)
    if bad_ph_play:
        raise ValueError(f"macro '{data['name']}' contains invalid placeholder(s): {bad_ph_play}")
    slice_args = stripped_step_args[first - 1:last]
    needed = cu_helpers.extract_macro_placeholders(slice_args)
    missing = sorted(p for p in needed if p not in params)
    if missing:
        raise ValueError(f"macro '{data['name']}' needs params: {missing} (pass params={{...}})")
    if _MACRO["rec"]:
        raise RuntimeError("Stop or cancel the recording before playing a macro")
    hmap, log = {}, []
    macro_pre_held = set(_HELD_VKS)
    _MACRO["playing"] = True
    try:
        for i in range(first, last + 1):
            s = steps[i - 1]
            args = cu_helpers.strip_macro_auth_flags({k: _fill(v, params) for k, v in stripped_step_args[i - 1].items()})
            if dry_run:
                try:
                    h = _find_macro_window(s["win"], hmap, 0.3) if s.get("win") else 0
                    log.append(f"{i}. {s['tool']} -> HWND {h or '-'}")
                except RuntimeError:
                    log.append(f"{i}. {s['tool']} -> {s['win']['process']} not open now (an earlier step may open it)")
                continue
            try:
                h = _find_macro_window(s["win"], hmap, 10.0) if s.get("win") else 0
                if h:
                    args["hwnd"] = h
                if s.get("rel") and h:
                    w = _window_info(h)
                    if s["tool"] == "drag":
                        args.update(x1=w["x"] + s["rel"][0], y1=w["y"] + s["rel"][1],
                                    x2=w["x"] + s["rel2"][0], y2=w["y"] + s["rel2"][1])
                    else:
                        args.update(x=w["x"] + s["rel"][0], y=w["y"] + s["rel"][1])
                if s["tool"] in ("hotkey", "key_event") and confirm:
                    args["confirm"] = True
                if force and _tool_accepts_force(s["tool"]):
                    args["force"] = True
                if s["tool"] == "focus_window":
                    args = {"hwnd": h, **({"force": True} if force else {})}
                res = _macro_call(s["tool"], args, 10.0 if s["tool"] in ("click_element", "set_value") else 0.0)
                if s["tool"] == "focus_window":
                    if isinstance(res, str) and (
                        res.startswith("Could not bring HWND")
                        or res.startswith("No open window")
                        or res.startswith("Provide either")
                    ):
                        raise RuntimeError(res)
                    if h and str(args.get("state") or "").strip().lower() not in ("minimized", "minimize"):
                        actual_fg = _root(int(u32.GetForegroundWindow() or 0))
                        expected_fg = _root(h)
                        if actual_fg != expected_fg:
                            raise RuntimeError(f"Focus verification failed: expected HWND {expected_fg}, foreground is HWND {actual_fg}")
            except Exception as exc:
                if isinstance(exc, AbortedError):
                    raise
                _release_vks([v for v in _HELD_VKS if v not in macro_pre_held])
                stuck_step = [v for v in _HELD_VKS if v not in macro_pre_held]
                safe_m_err = _scrub_note_secrets(args, f"{type(exc).__name__}: {exc}", keep_exc_prefix=True)
                log.append(f"{i}. {s['tool']} FAILED: {safe_m_err}")
                if stuck_step:
                    log.append(f"Warning: failed to release held VK(s) {stuck_step}")
                return ("\n".join(log) + f"\nStopped at step {i} of {len(steps)}. Fix the screen state (observe), "
                        f"then macro(action='play', name='{data['name']}', from_step={i}) to continue.")
            if s["tool"] == "launch_app" and s.get("launched") and isinstance(res, str):
                m = re.search(r"HWND (\d+)", res)
                if m:
                    hmap[s["launched"]] = int(m.group(1))
            lines_out = (res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, default=str)).splitlines()
            first_ln = _redact_inline_urls(lines_out[0])[:120] if lines_out else ""
            log.append(f"{i}. {s['tool']} ok: {first_ln}")
            _sleep(max(0.0, min(float(step_delay), 5.0)))
    except BaseException as exc:
        if isinstance(exc, (AbortedError, KeyboardInterrupt)):
            _release_held_keys()
        else:
            _release_vks([v for v in _HELD_VKS if v not in macro_pre_held])
        raise
    finally:
        _MACRO["playing"] = False
        if not dry_run and _HELD_VKS:
            _release_vks([v for v in _HELD_VKS if v not in macro_pre_held])
    if not dry_run:
        stuck_end = [v for v in _HELD_VKS if v not in macro_pre_held]
        if stuck_end:
            raise RuntimeError(f"Key release cleanup failed after playback: held VK(s) {stuck_end} remained down")
    return "\n".join(log) + ("\nDry run only, nothing was done." if dry_run else
                             f"\nPlayed steps {first}-{last} of {len(steps)}. Verify the "
                             f"result with observe before reporting.")


# ---------------------------------------------------------------- Tool registry
def _schema(props=None, required=None):
    schema = {"type": "object", "properties": props or {}}
    if required:
        schema["required"] = required
    return schema


def _tool(name, desc, props=None, required=None, read_only=False, destructive=False,
          idempotent=False, open_world=False):
    return {
        "name": name,
        "description": desc,
        "annotations": {
            "readOnlyHint": bool(read_only),
            "destructiveHint": bool(destructive),
            "idempotentHint": bool(idempotent),
            "openWorldHint": bool(open_world),
        },
        "inputSchema": _schema(props, required),
    }


_INT = {"type": "integer"}
_HWND = {"type": "integer", "description": "Optional window HWND"}
_CONFIRM = {"type": "boolean", "description": "Must be true for dangerous hotkeys (win+r, alt+f4, ...). Ask the user first."}
_FORCE = {"type": "boolean", "default": False,
          "description": "Allow acting on [CALLING]/[PRIVATE_CHAT]/[BANKING]/[USER_BUSY] targets ONLY after explicit user confirmation"}
_MAXDIM = {"type": "integer", "description": "Max image side in px for the inline image", "default": 1280}
_HWND_IN = {"type": "integer", "description": "Target window HWND: brought to the foreground (verified) before input"}
_SHOT = {"type": "string", "description": "shot_id of a capture_window/take_screenshot/observe image: x,y are then "
                                          "pixels of THAT image (converted server-side) and its window is focused"}
_REF = {"type": "integer", "description": "Element number #N from the latest observe / ui_tree / wait_for"}
_AUTOLAUNCH = {"type": "boolean", "default": False,
               "description": "Launch a separate debug Chrome (own profile, not logged in) if the port is closed"}
_GRID_PROPS = {
    "include_grid": {"type": "boolean", "default": False,
                     "description": "Overlay a 3-tier labeled pixel coordinate grid (100px cyan, 50px dashed cyan, 25px fine gray) in exact shot_id pixels"},
    "grid_step": {"type": "integer", "default": 0,
                  "description": "Coordinate grid spacing in px (0 = auto: 50px for crops <=650px, else 100px; range 25..400)"},
}
_OCR_PROPS = {
    "ocr": {"type": "boolean", "default": False,
            "description": "Run fast local Windows.Media.Ocr (~20ms) and return recognized text + (x,y) shot_id coords directly in TextContent (avoids extra read_file round-trip on offloaded images)"},
    "ocr_region": {"type": "array", "items": {"type": "integer"},
                   "description": "Run local OCR on [x1,y1,x2,y2] (in shot_id px) and return text + click coords directly in TextContent"},
    "ocr_query": {"type": "string",
                  "description": "Filter local OCR output to lines matching this query (accent/case-insensitive) and return @(x,y) click coords"},
}
_CAPTURE_AFTER_PROPS = {
    "capture_after": {"type": "boolean", "default": False,
                      "description": "Wait delay_ms after the action and return a fresh window screenshot + shot_id in the same call"},
    "delay_ms": {"type": "integer", "default": 350,
                 "description": "Milliseconds to wait before capture_after (0..5000, default 350)"},
    "include_grid": {"type": "boolean", "default": True,
                     "description": "Overlay labeled coordinate grid on the capture_after image (default true)"},
    "grid_step": {"type": "integer", "default": 0,
                  "description": "Coordinate grid spacing in px for capture_after (0 = auto: 50/100px)"},
    "ocr_after": {"type": "boolean", "default": False,
                  "description": "Run fast local Windows.Media.Ocr on the capture_after image and return text + (x,y) click coords in TextContent"},
    "ocr_region": {"type": "array", "items": {"type": "integer"},
                   "description": "Run fast local OCR on [x1,y1,x2,y2] of the capture_after image and return text + (x,y) coords in TextContent"},
    "ocr_query": {"type": "string",
                  "description": "Filter capture_after local OCR results to matching text and return @(x,y) coords in TextContent"},
    "max_dim": _MAXDIM,
}
_DESKTOP_BATCH_STEP = {
    "type": "object",
    "properties": {
        "action": {"type": "string",
                   "enum": ["click", "click_element", "click_ocr", "wait_ocr", "set_value",
                            "type", "hotkey", "key_event", "drag", "scroll", "wait", "capture"]},
        "x": _INT, "y": _INT, "x1": _INT, "y1": _INT, "x2": _INT, "y2": _INT,
        "button": {"type": "string", "enum": ["left", "right", "middle"]},
        "clicks": _INT, "double": {"type": "boolean"},
        "invoke_only": {"type": "boolean"},
        "ref": _REF, "name": {"type": "string"}, "automation_id": {"type": "string"},
        "auto_id": {"type": "string", "description": "Alias for automation_id"},
        "control_type": {"type": "string"}, "index": _INT,
        "query": {"type": "string", "description": "click_ocr/wait_ocr: text to find via Windows.Media.Ocr"},
        "exact": {"type": "boolean", "description": "click_ocr/wait_ocr: exact normalized match"},
        "value": {"type": "string", "description": "set_value: replacement text"},
        "text": {"type": "string"}, "enter": {"type": "boolean"},
        "method": {"type": "string", "enum": ["auto", "keys", "unicode", "paste"]},
        "clear_backspaces": {"type": "integer", "description": "type: send End + N Backspaces before typing (for DirectX/game inputs)"},
        "focus_delay_ms": {"type": "integer", "description": "type: wait N ms after focus/click before typing (default 0; use 150 for games)"},
        "combo": {"type": "string"}, "key": {"type": "string"},
        "key_action": {"type": "string", "enum": ["down", "up"]},
        "duration": {"type": "number"},
        "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
        "amount": _INT,
        "seconds": {"type": "number"}, "ms": _INT, "timeout": {"type": "number"},
        "hwnd": _HWND_IN, "shot_id": _SHOT, "confirm": _CONFIRM, "force": _FORCE,
        "include_grid": {"type": "boolean"}, "include_som": {"type": "boolean"},
        "grid_step": _INT, "max_dim": _INT,
        "ocr": {"type": "boolean"},
        "ocr_query": {"type": "string"},
        "ocr_region": {"type": "array", "items": {"type": "integer"}},
        "region": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["action"],
}

_AB_BATCH_STEP_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "action": {"type": "string", "enum": sorted(_BATCH_ALLOWED_ACTIONS)},
        "expect_url": {"type": "string"},
        "expect_selector": {"type": "string"},
        "force": {"type": "boolean"},
        "tab": _INT,
        "tab_id": {"type": "string", "description": "Stable tab_id string (runtime also accepts integer tabId)"},
        "url": {"type": "string"},
        "selector": {"type": "string"},
        "text": {"type": "string"},
        "index": _INT,
        "x": {"type": "number"},
        "y": {"type": "number"},
        "key": {"type": "string"},
        "script": {"type": "string"},
        "code": {"type": "string"},
        "max_chars": _INT,
        "clear": {"type": "boolean"},
        "enter": {"type": "boolean"},
        "timeout": {"type": "number"},
        "ms": {"type": "number"},
        "seconds": {"type": "number", "description": "wait action only"},
        "dy": _INT,
        "dx": _INT,
        "max_dim": _MAXDIM,
        "double": {"type": "boolean"},
        "ref": _INT,
        "som": {"type": "boolean"},
        "region": {"type": "array", "items": {"type": "integer"}},
        "clicks": _INT,
        "files": {"type": "array", "items": {"type": "string"}},
        "accept": {"type": "boolean"},
        "log_filter": {"type": "string"},
        "all_resources": {"type": "boolean"},
        "log_limit": _INT,
        "errors_only": {"type": "boolean"},
        "network_idle": {"type": "boolean"},
        "full_page": {"type": "boolean"},
    },
    "required": ["action"],
}

_AB_COMMON_PROPS = {
    "url": {"type": "string"}, "tab": _INT,
    "tab_id": {"type": "string",
               "description": "Stable Chrome tabId or CDP targetId string (preferred over positional tab=N; runtime also accepts integer tabId)"},
    "new_tab": {"type": "boolean"}, "selector": {"type": "string"},
    "ref": {"type": "integer", "description": "Element #N from action='snapshot'"},
    "text": {"type": "string", "description": "click/hover: visible text; type: text to type (Vietnamese-safe); "
                                              "select: option text/value; wait: text to wait for"},
    "index": _INT, "x": {"type": "number"}, "y": {"type": "number"}, "double": {"type": "boolean"},
    "clicks": {"type": "integer", "default": 1, "description": "1, 2 (double) or 3 (triple click)"},
    "key": {"type": "string"}, "clear": {"type": "boolean"}, "enter": {"type": "boolean"},
    "dy": _INT, "dx": _INT, "script": {"type": "string"},
    "code": {"type": "string", "description": "eval: alias for script"},
    "timeout": {"type": "number"},
    "ms": {"type": "number",
           "description": "Milliseconds to wait when action='wait' without selector/text/network_idle"},
    "network_idle": {"type": "boolean", "default": False,
                     "description": "wait: poll until document.readyState==='complete' and network resources settle for >=500ms"},
    "som": {"type": "boolean", "description": "screenshot: overlay [#N] Set-of-Mark badges on interactive elements"},
    "full_page": {"type": "boolean", "default": False,
                  "description": "screenshot: capture full scrollable height up to 4096px (click coordinates remain viewport-relative)"},
    "region": {"type": "array", "items": {"type": "integer"},
               "description": "screenshot: crop 1:1 zoomed [x1,y1,x2,y2] from previous tab image"},
    "viewport": {"type": "array", "items": _INT,
                 "description": "Emulate viewport [width, height] via CDP (persistent until device='reset'; chrome_browser requires [AGENT_WIN] or force=true)"},
    "device": {"type": "string", "enum": ["mobile", "desktop", "reset"],
               "description": "Preset viewport emulation: 'mobile' (390x844, dpr=2), 'desktop' (1440x900, dpr=1), or 'reset' (persistent until reset)"},
    "files": {"type": "array", "items": {"type": "string"},
              "description": "upload: local file path(s) to send to <input type='file'>"},
    "accept": {"type": "boolean", "default": True, "description": "dialog: accept (true) or dismiss (false)"},
    "log_filter": {"type": "string", "description": "logs: case-insensitive substring filter"},
    "all_resources": {"type": "boolean", "description": "logs: include images/fonts/css requests"},
    "errors_only": {"type": "boolean", "default": False,
                    "description": "logs: return only console errors/warnings/pageerrors and failed/HTTP>=400 network entries"},
    "log_limit": {"type": "integer", "default": 40},
    "steps": {"type": "array", "items": _AB_BATCH_STEP_SCHEMA, "minItems": 1, "maxItems": 8,
              "description": "batch: list of 1..8 step objects {'action': ..., ...} (allows snapshot, click, type, select, hover, press, scroll, wait, read, logs, screenshot, dialog, eval, activate, reload, back, forward; runtime also accepts JSON-stringified list)"},
    "actions": {"type": "array", "items": _AB_BATCH_STEP_SCHEMA, "minItems": 1, "maxItems": 8,
                "description": "Alias for steps in batch"},
    "max_chars": {"type": "integer", "default": 4000}, "max_dim": _MAXDIM,
}

_AB_ACTIONS_CORE = ["open", "tabs", "activate", "snapshot", "read", "screenshot", "click", "hover", "type", "select",
                    "press", "scroll", "wait", "back", "forward", "reload", "close", "eval", "upload", "dialog",
                    "logs", "batch", "viewport"]

TOOLS = [
    {
        "name": "start_overlay",
        "description": "Show the glowing border + banner (click-through) on the target monitor (via hwnd) and arm the ESC abort. "
                       "After explicit user permission to control a separate window while on a call, pass hwnd + allow_while_calling=true to scope focus solely to that hwnd without needing force=true on every call.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"title": {"type": "string", "default": "Antigravity đang thao tác trên máy tính của bạn"}, "hwnd": _HWND,
             "allow_while_calling": {"type": "boolean", "default": False,
                                     "description": "Scope focus permission strictly to `hwnd` while another window has an active call (requires explicit user permission; never allowed on call/banking/chat windows)"}}
        ),
    },
    {
        "name": "stop_overlay",
        "description": "Hide the screen overlay indicator.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(),
    },
    {
        "name": "list_windows",
        "description": "Visible top-level windows: HWND | title | process | size [| minimized] [| [CALLING]/[PRIVATE_CHAT]/[BANKING]/[ADMIN]/[USER_ACTIVE]]. "
                       "query= filters by title or process (accent-insensitive).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema({"include_minimized": {"type": "boolean", "default": True}, "query": {"type": "string"}}),
    },
    {
        "name": "launch_app",
        "description": "Open an app and return its window HWND: alias (notepad, calc, paint, explorer, settings, "
                       "chrome, edge, word, excel, powerpoint...), exe name, full path, URI (ms-settings:display) or "
                       "the name shown in the Start menu (also Store apps). Waits for the window.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"app": {"type": "string"}, "args": {"type": "string", "description": "Command-line arguments"},
             "wait": {"type": "number", "default": 15}},
            ["app"],
        ),
    },
    {
        "name": "get_foreground_window",
        "description": "HWND, title, class, rect, process, user_idle_ms, user_busy and sensitivity category of the active window.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(),
    },
    {
        "name": "focus_window",
        "description": "Bring a window to the foreground by HWND or title substring, and optionally set state ('normal'|'maximized'|'minimized') or rect=[x,y,width,height].",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"hwnd": _INT, "title": {"type": "string"},
             "state": {"type": "string", "enum": ["normal", "maximized", "minimized"]},
             "rect": {"type": "array", "items": _INT, "description": "Optional [x, y, width, height] in physical pixels"},
             "force": _FORCE}
        ),
    },
    {
        "name": "wait",
        "description": "Wait N seconds (max 30); interrupted by abort.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema({"seconds": {"type": "number"}}, ["seconds"]),
    },
    {
        "name": "browser_get_active_tab",
        "description": "Read URL and title of the active Chrome/Edge window via UIA (no screenshot).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema({"hwnd": _HWND}),
    },
    {
        "name": "browser_open_tab",
        "description": "Open a new Chrome tab (Ctrl+T), optionally navigate to a URL.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema({"url": {"type": "string"}, "hwnd": _HWND, "force": _FORCE}),
    },
    {
        "name": "browser_navigate",
        "description": "Navigate the active browser tab to a URL (Ctrl+L, type URL, Enter; clipboard untouched).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": _schema({"url": {"type": "string"}, "hwnd": _HWND, "force": _FORCE}, ["url"]),
    },
    {
        "name": "browser_close_tab",
        "description": "Close the active browser tab (Ctrl+W).",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": _schema({"hwnd": _HWND, "force": _FORCE}),
    },
    {
        "name": "hotkey",
        "description": "Press a key combo like 'ctrl+t', 'alt+tab', 'ctrl+/', 'f5'. Pass hwnd to auto-focus (verified) "
                       "the target window first. Dangerous combos need confirm=true. Pass capture_after=true to also return a fresh gridded screenshot.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"combo": {"type": "string"}, "hwnd": _HWND_IN, "confirm": _CONFIRM, "force": _FORCE, **_CAPTURE_AFTER_PROPS},
            ["combo"],
        ),
    },
    {
        "name": "key_event",
        "description": "Hold or release a key/combo (action=down|up). Pass duration=N (0.05..5.0s) with action='down' to auto-release.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"key": {"type": "string"}, "action": {"type": "string", "enum": ["down", "up"]}, "hwnd": _HWND_IN,
             "duration": {"type": "number", "default": 0}, "confirm": _CONFIRM, "force": _FORCE},
            ["key", "action"],
        ),
    },
    {
        "name": "type_text",
        "description": "Type text into a window. ALWAYS pass hwnd (from launch_app / list_windows / observe): it "
                       "focuses and verifies that window first; without it the call is refused when another app is "
                       f"in front. method=auto types key events, and pastes text over {PASTE_THRESHOLD} chars or "
                       "whenever a Vietnamese input method (UniKey/EVKey) is running, since it rewrites typed keys - "
                       "but only when the clipboard holds plain text (it is restored; an image, files or formatted "
                       "content are kept by typing instead). For DirectX/game inputs that ignore Ctrl+V, pass method='unicode' "
                       "(KEYEVENTF_UNICODE bypasses UniKey/EVKey Telex hooks) with focus_delay_ms=150 and clear_backspaces=N. "
                       "To REPLACE a normal UIA field's content use set_value. Pass capture_after=true to return a fresh screenshot.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"text": {"type": "string"}, "enter": {"type": "boolean", "default": False}, "hwnd": _HWND_IN,
             "method": {"type": "string", "enum": ["auto", "keys", "unicode", "paste"], "default": "auto"},
             "clear_backspaces": {"type": "integer", "default": 0, "description": "Send End + N Backspaces before typing (for game/canvas inputs that ignore Ctrl+A)"},
             "focus_delay_ms": {"type": "integer", "default": 0, "description": "Wait N ms before typing so DirectX/game inputs register focus"},
             "force": _FORCE,
             **_CAPTURE_AFTER_PROPS},
            ["text"],
        ),
    },
    {
        "name": "mouse_move",
        "description": "Move the cursor (screen pixels, or image pixels with shot_id).",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema({"x": _INT, "y": _INT, "hwnd": _HWND_IN, "shot_id": _SHOT, "force": _FORCE}, ["x", "y"]),
    },
    {
        "name": "click_screen",
        "description": "Click at a point. Prefer click_element(ref=...). When aiming from a screenshot pass its "
                       "shot_id and the x,y you see in that image: conversion and window focus are automatic. "
                       "Without shot_id x,y are physical screen pixels and you should pass hwnd. "
                       "Use clicks=2/3 for double/triple click. Pass capture_after=true (with delay_ms/include_grid) to click and capture in ONE call.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"x": _INT, "y": _INT, "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
             "double": {"type": "boolean", "default": False},
             "clicks": {"type": "integer", "default": 1, "description": "1, 2 (double) or 3 (triple click)"},
             "hwnd": _HWND_IN, "shot_id": _SHOT, "force": _FORCE, **_CAPTURE_AFTER_PROPS},
            ["x", "y"],
        ),
    },
    {
        "name": "drag",
        "description": "Press at (x1,y1), drag to (x2,y2), release. shot_id / hwnd / capture_after work as in click_screen.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"x1": _INT, "y1": _INT, "x2": _INT, "y2": _INT,
             "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
             "duration": {"type": "number", "default": 0.4}, "hwnd": _HWND_IN, "shot_id": _SHOT, "force": _FORCE,
             **_CAPTURE_AFTER_PROPS},
            ["x1", "y1", "x2", "y2"],
        ),
    },
    {
        "name": "scroll",
        "description": "Scroll the wheel, optionally at (x, y). Directions: up/down/left/right. shot_id / hwnd / capture_after work as "
                       "in click_screen.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": _schema(
            {"direction": {"type": "string", "enum": ["up", "down", "left", "right"], "default": "down"},
             "amount": {"type": "integer", "default": 3}, "x": _INT, "y": _INT, "hwnd": _HWND_IN, "shot_id": _SHOT,
             "force": _FORCE, **_CAPTURE_AFTER_PROPS}
        ),
    },
    {
        "name": "observe",
        "description": "START HERE to see a window: numbered list of its UI elements (#N type 'name' value/state "
                       "center) from UI Automation, for desktop apps and Chrome/Edge page content alike. Use the #N as "
                       "ref= in click_element / set_value. interactive_only=true trims static labels; offset=N pages. "
                       "include_screenshot=true adds an image with a shot_id (include_som=true stamps [#N] badges and auto-adds a coordinate grid when 0 UIA elements exist; include_grid=true forces the grid).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"hwnd": _HWND, "query": {"type": "string", "description": "Accent-insensitive substring of element name"},
             "control_type": {"type": "string", "description": "e.g. Button, Edit, Hyperlink, CheckBox (comma-separated allowed)"},
             "scope": {"type": "string", "enum": ["window", "document"], "default": "window",
                       "description": "'document' = only the browser page content"},
             "max_lines": {"type": "integer", "default": 120},
             "interactive_only": {"type": "boolean", "default": False},
             "offset": {"type": "integer", "default": 0},
             "include_screenshot": {"type": "boolean", "default": False},
             "include_som": {"type": "boolean", "default": False},
             "max_dim": {"type": "integer", "default": 1000}, **_GRID_PROPS}
        ),
    },
    {
        "name": "set_value",
        "description": "Replace the content of a text field / combo box. method=auto uses UIA ValuePattern (no focus "
                       "needed) and types into Save As / Open dialogs, which ignore ValuePattern; the result says "
                       "whether the field now holds the value. In a Save As dialog put the FULL path here, then "
                       "click Save.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"value": {"type": "string"}, "ref": _REF, "name": {"type": "string"}, "automation_id": {"type": "string"},
             "control_type": {"type": "string"}, "hwnd": _HWND, "index": {"type": "integer", "default": 0},
             "method": {"type": "string", "enum": ["auto", "pattern", "keys"], "default": "auto"}, "force": _FORCE},
            ["value"],
        ),
    },
    {
        "name": "wait_for",
        "description": "Wait until an element matching query/control_type appears in a window (or disappears with "
                       "gone=true), instead of fixed waits or repeated screenshots. Returns the element with a ref.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"query": {"type": "string"}, "control_type": {"type": "string"}, "hwnd": _HWND,
             "timeout": {"type": "number", "default": 10}, "gone": {"type": "boolean", "default": False},
             "scope": {"type": "string", "enum": ["window", "document"], "default": "window"}}
        ),
    },
    {
        "name": "read_text",
        "description": "Read ALL the text of a web page (Chrome/Edge), document or editor window - or of one element "
                       "via ref - as plain text, paged with start/max_chars. Use it to read pages and documents "
                       "instead of screenshots or scrolling.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"hwnd": _HWND, "ref": _REF, "start": {"type": "integer", "default": 0},
             "max_chars": {"type": "integer", "default": 6000}}
        ),
    },
    {
        "name": "ui_tree",
        "description": "Same numbered element list as observe (text only, more tuning knobs). "
                       "Use query= to search by visible text, interactive_only=true for controls only, and offset=N to page.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"hwnd": _HWND, "query": {"type": "string", "description": "Case-insensitive substring of element name"},
             "control_type": {"type": "string", "description": "e.g. Button, Edit, Hyperlink, CheckBox (comma-separated allowed)"},
             "scope": {"type": "string", "enum": ["window", "document"], "default": "window",
                       "description": "'document' = only the browser page content"},
             "max_depth": {"type": "integer", "default": 30}, "max_nodes": {"type": "integer", "default": 3000},
             "max_lines": {"type": "integer", "default": 150},
             "only_named": {"type": "boolean", "default": True},
             "interactive_only": {"type": "boolean", "default": False},
             "offset": {"type": "integer", "default": 0}}
        ),
    },
    {
        "name": "click_element",
        "description": "PRIMARY way to click: ref=#N from observe, or find by name (accent-insensitive; exact "
                       "name beats partial) / automation_id / control_type. Brings the window to the front and "
                       "clicks the element's center (clicks=2/3 for double/triple click); on failure lists similar names. "
                       "Pass invoke_only=true to trigger UIA Invoke/Toggle/SelectionItem/ExpandCollapse in the background without stealing focus. Pass capture_after=true to return a fresh screenshot.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"ref": _REF, "name": {"type": "string"}, "automation_id": {"type": "string"},
             "control_type": {"type": "string", "description": "e.g. Button, Edit, MenuItem"}, "hwnd": _HWND,
             "index": {"type": "integer", "default": 0},
             "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
             "double": {"type": "boolean", "default": False},
             "clicks": {"type": "integer", "default": 1, "description": "1, 2 (double) or 3 (triple click)"},
             "invoke_only": {"type": "boolean", "default": False,
                             "description": "Trigger UIA pattern (Invoke/Toggle/Select/Expand) without stealing foreground focus"},
             "force": _FORCE, **_CAPTURE_AFTER_PROPS}
        ),
    },
    {
        "name": "capture_window",
        "description": "Screenshot of one window (works even if covered) with a shot_id for click_screen (tracks live HWND bounds post-focus). "
                       "Pass shot_id + region=[x1,y1,x2,y2], ref=#N, or preset='default' (from ui_regions.json) to crop 1:1 zoomed detail, "
                       "include_som=true for [#N] badges (auto-adds 3-tier coordinate grid when 0 UIA elements exist), include_grid=true for a labeled pixel ruler, "
                       "or ocr=true / ocr_region=[x1,y1,x2,y2] to return fast local Windows.Media.Ocr text + (x,y) coords directly in TextContent.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"hwnd": _INT, "path": {"type": "string"}, "max_dim": _MAXDIM,
             "region": {"type": "array", "items": {"type": "integer"}, "description": "Crop 1:1 zoomed [x1,y1,x2,y2]"},
             "shot_id": _SHOT, "include_som": {"type": "boolean", "default": False},
             "ref": _REF, "preset": {"type": "string", "description": "Named crop preset in ui_regions.json (e.g. 'default', 'chat_pane')"},
             **_GRID_PROPS, **_OCR_PROPS},
            ["hwnd"],
        ),
    },
    {
        "name": "take_screenshot",
        "description": "Screenshot of the whole virtual desktop (or 1:1 zoom crop with shot_id + region=[x1,y1,x2,y2]). Pass include_grid=true for a labeled pixel coordinate grid or ocr=true / ocr_region=[...] for local OCR text + coords. Prefer capture_window.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema(
            {"path": {"type": "string"}, "max_dim": _MAXDIM,
             "region": {"type": "array", "items": {"type": "integer"}, "description": "Crop 1:1 zoomed [x1,y1,x2,y2]"},
             "shot_id": _SHOT, **_GRID_PROPS, **_OCR_PROPS}
        ),
    },
    {
        "name": "desktop_batch",
        "description": "Run 1..25 known desktop/game steps (click, click_element, click_ocr, wait_ocr, set_value, type, hotkey, key_event, drag, scroll, wait, capture) "
                       "in ONE call (pass `steps` or alias `actions`), stopping on the first error and enforcing all ESC/privacy/admin guards on every step. "
                       "Pass ref_size=[w,h] (when shot_id is unset and hwnd is set) to auto-scale window-relative coords. "
                       "Defaults to capture_after=true with include_grid=true; pass ocr_region=[x1,y1,x2,y2], ocr_query='...', or ocr_after=true to read menu/button text + (x,y) coords straight in TextContent without an extra read_file turn.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"steps": {"type": "array", "items": _DESKTOP_BATCH_STEP, "description": "Ordered list of 1..25 steps to execute"},
             "actions": {"type": "array", "items": _DESKTOP_BATCH_STEP, "description": "Alias for steps"},
             "hwnd": _HWND_IN, "shot_id": _SHOT, "force": _FORCE,
             "ref_size": {"type": "array", "items": _INT,
                          "description": "Reference [width, height] for window-relative coordinates when shot_id is None and hwnd is set"},
             "step_delay_ms": {"type": "integer", "default": 250, "description": "Pause in ms between consecutive steps (0..3000, default 250)"},
             "capture_after": {"type": "boolean", "default": True, "description": "Capture the target window after the final step (default true)"},
             "include_grid": {"type": "boolean", "default": True, "description": "Overlay labeled coordinate grid on the final capture (default true)"},
             "grid_step": {"type": "integer", "default": 0, "description": "Grid spacing in px (0 = auto: 50/100px)"},
             "ocr_after": {"type": "boolean", "default": False, "description": "Run fast local Windows.Media.Ocr on the final capture and return text + (x,y) coords in TextContent"},
             "ocr_region": {"type": "array", "items": {"type": "integer"}, "description": "Run fast local OCR on [x1,y1,x2,y2] of the final capture and return text + (x,y) coords in TextContent"},
             "ocr_query": {"type": "string", "description": "Filter final capture OCR output to matching text and return @(x,y) click coords"},
             "max_dim": _MAXDIM}
        ),
    },
    {
        "name": "cdp_list_tabs",
        "description": "List tabs (index, title, url) of a Chrome exposing DevTools on the debug port. "
                       "The user's normal Chrome usually does NOT: then it errors instead of launching a new "
                       "window unless auto_launch=true.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": _schema({"auto_launch": _AUTOLAUNCH}),
    },
    {
        "name": "cdp_action",
        "description": "DOM actions via Chrome DevTools Protocol, run in order: url, wait_selector, click_selector, "
                       "fill_selector+fill_text, press_key, evaluate (JS), read_text, then console / network: the "
                       "tab's console messages + page errors and its responses (status method type url; images, "
                       "fonts, css skipped unless all_resources or log_filter), recorded from the first cdp_action "
                       "on that tab - pass url in the same call to capture a page load. Only for a Chrome with the "
                       "debug port open (see cdp_list_tabs).",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"url": {"type": "string"}, "tab_index": _INT, "activate": {"type": "boolean"},
             "new_tab": {"type": "boolean"}, "wait_selector": {"type": "string"}, "timeout_ms": _INT,
             "click_selector": {"type": "string"}, "fill_selector": {"type": "string"}, "fill_text": {"type": "string"},
             "press_key": {"type": "string", "description": "Playwright key, e.g. Enter, Control+A"},
             "evaluate": {"type": "string", "description": "JS expression/function evaluated in the page"},
             "read_text": {"type": "boolean"}, "max_chars": {"type": "integer", "default": 4000},
             "console": {"type": "boolean"}, "network": {"type": "boolean"}, "all_resources": {"type": "boolean"},
             "log_filter": {"type": "string", "description": "substring, case-insensitive"},
             "log_limit": {"type": "integer", "default": 40}, "clear_logs": {"type": "boolean"},
             "auto_launch": _AUTOLAUNCH}
        ),
    },
    {
        "name": "app_browser",
        "description": "The Antigravity app's OWN built-in browser (right-hand pane, its own profile, works without "
                       "touching the desktop). Actions: open (url; new_tab), tabs (reports tab_id=...), activate, snapshot (numbered #N "
                       "DOM tree across same-origin iframes/shadow roots), read, screenshot (som=true stamps [#N] "
                       "badges; full_page=true; region=[x1,y1,x2,y2] zooms 1:1), click (ref | text | selector | x,y; clicks=2/3), "
                       "hover, type (ref | selector, text - Vietnamese-safe & React-safe), select (<select> option), "
                       "upload (files), press (key), scroll (dx/dy), wait (selector | text | network_idle=true | ms), "
                       "back, forward, reload, close, eval (script/code), dialog (accept), logs (errors_only=true), "
                       "viewport (viewport=[w,h] | device='mobile'|'desktop'|'reset'), batch (steps: allows snapshot, click, type, select, hover, press, scroll, wait, read, logs, screenshot, dialog, eval, activate, reload, back, forward). Prefer tab_id= over positional tab=N.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema({"action": {"type": "string", "enum": _AB_ACTIONS_CORE}, **_AB_COMMON_PROPS}, ["action"]),
    },
    {
        "name": "chrome_browser",
        "description": "The USER'S OWN Chrome (logged-in accounts: Gmail, Zalo, tax, public services...) driven "
                       "in background tabs by Agy Chrome Bridge without taking mouse/keyboard. Always try THIS "
                       "before desktop UIA on the user's Chrome. 'tabs' flags [P1]/[P2], [USER_HERE], [AGENT_WIN], [CALLING], "
                       "[AUDIBLE], [PRIVATE_CHAT], [BANKING], [EMAIL] and reports tab_id=... (prefer tab_id= over positional tab=N). "
                       "'open' isolates into a separate background Chrome window ([AGENT_WIN]) whenever call/audio/chat/banking tabs exist or new_window=true; "
                       "minimized [AGENT_WIN] windows auto-restore cleanly on screenshot; viewport/device emulation is blocked on non-[AGENT_WIN] tabs unless force=true; "
                       "sensitive/calling/active tabs are protected unless force=true (only after user confirms). Supports ms= on wait and eval/activate/screenshot/dialog/reload/back/forward in batch.",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"action": {"type": "string", "enum": _AB_ACTIONS_CORE + ["downloads", "done"]},
             **_AB_COMMON_PROPS,
             "new_window": {"type": "boolean", "default": False,
                            "description": "open: create/use a dedicated background Chrome window separate from user/call windows"},
             "force": _FORCE},
            ["action"],
        ),
    },
    {
        "name": "macro",
        "description": "Record & replay a task without the model: start (name) records every successful input action "
                       "(desktop UIA + app_browser/chrome_browser; not observe/screenshots); stop saves to ~/.gemini/macros "
                       "(params={key: literal} turns typed text/selector/files/url into {{key}}; password fields become "
                       "{{password}}); play (name, params) runs it again; dry_run checks only; stops at failing step "
                       "(resume with from_step; to_step = stop after that step). export_python converts a saved macro to editable Python; list / show / delete (Recycle Bin).",
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": _schema(
            {"action": {"type": "string", "enum": ["start", "stop", "cancel", "list", "show", "play", "export_python", "delete"]},
             "name": {"type": "string"}, "description": {"type": "string"},
             "params": {"type": "object", "additionalProperties": {"type": "string"}},
             "dry_run": {"type": "boolean"}, "confirm": {"type": "boolean", "description": "allow dangerous hotkeys"},
             "force": _FORCE,
             "from_step": {"type": "integer", "default": 1}, "to_step": {"type": "integer"}, "step_delay": {"type": "number", "default": 0.3}},
            ["action"],
        ),
    },
]

_TOOL_NAMES = {t["name"] for t in TOOLS}
_TOOL_SCHEMA_MAP = {t["name"]: t["inputSchema"] for t in TOOLS}
_EXTRA_ALLOWED_TOP_KEYS: dict[str, set[str]] = {
    "hotkey": {"keys"},
    "cdp_action": {"force"},
    "app_browser": {"force", "new_window"},
}
_TOOL_FORCE_NAMES: set[str] = {
    n for n, sc in _TOOL_SCHEMA_MAP.items()
    if "force" in (sc.get("properties") or {}) or "force" in _EXTRA_ALLOWED_TOP_KEYS.get(n, ())
}
_ALLOWED_DB_STEP_KEYS: set[str] = (
    set(_DESKTOP_BATCH_STEP["properties"]) | {"keys", "gone", "capture_after", "delay_ms", "ocr_after"}
)


def _tool_accepts_force(name: str) -> bool:
    return name in _TOOL_FORCE_NAMES


def _prevalidate_top_tool_args(name: str, args: dict) -> None:
    schema = _TOOL_SCHEMA_MAP.get(name)
    if not schema or not isinstance(args, dict):
        return
    req = set(schema.get("required") or ())
    props = schema.get("properties") or {}
    extra_top = set(args) - set(props) - _EXTRA_ALLOWED_TOP_KEYS.get(name, set())
    if extra_top:
        raise ValueError(f"{name}: unsupported argument(s) {sorted(extra_top)}")
    for k, v in args.items():
        if v is None:
            if k in ("hwnd", "ref", "shot_id") and k not in req:
                continue
            raise ValueError(f"{name}: invalid {k}=None")
    for rk in (schema.get("required") or ()):
        if name == "hotkey" and rk == "combo":
            if "combo" not in args and "keys" not in args:
                raise KeyError("combo")
        elif rk not in args:
            raise KeyError(rk)
    for k, v in args.items():
        if v is None:
            continue
        if name in ("app_browser", "chrome_browser", "desktop_batch"):
            continue
        pinfo = props.get(k)
        if not isinstance(pinfo, dict):
            continue
        ptype = pinfo.get("type")
        if k in ("region", "ocr_region", "rect"):
            _validate_box4(v, k, prefix=f"{name}: ")
            continue
        if ptype == "string":
            if not isinstance(v, str):
                raise ValueError(f"{name}: {k} must be a string")
            if k == "button" and v not in ("left", "right", "middle"):
                raise ValueError(f"{name}: button must be left, right, or middle")
            elif k == "direction" and v not in ("up", "down", "left", "right"):
                raise ValueError(f"{name}: direction must be up, down, left, or right")
            elif k == "scope" and v not in ("window", "document"):
                raise ValueError(f"{name}: scope must be window or document")
            elif k == "state" and name == "focus_window" and v not in ("normal", "restore", "maximized", "maximize", "minimized", "minimize"):
                raise ValueError(f"{name}: Unsupported window state {v!r}; expected 'normal', 'maximized', or 'minimized'")
            elif k == "method" and name == "type_text" and v not in ("auto", "keys", "unicode", "paste"):
                raise ValueError(f"{name}: method must be auto, keys, unicode or paste")
            elif k == "method" and name == "set_value" and v not in ("auto", "pattern", "keys"):
                raise ValueError(f"{name}: method must be auto, pattern or keys")
            elif k == "action" and name == "key_event" and v not in ("down", "up"):
                raise ValueError("action must be 'down' or 'up'")
            elif k == "action" and name == "macro" and v not in ("start", "stop", "cancel", "list", "show", "play", "export_python", "delete"):
                raise ValueError("action must be start, stop, cancel, list, show, play, export_python or delete")
        elif ptype == "object":
            if not isinstance(v, dict):
                raise ValueError(f"{name}: {k} must be an object")
        elif ptype == "boolean":
            _as_bool(v, False)
        elif ptype == "integer":
            if k in ("x", "y", "x1", "y1", "x2", "y2"):
                if isinstance(v, bool) or not isinstance(v, (int, float, str)):
                    raise ValueError(f"{name}: invalid {k}={v!r}")
                try:
                    fv = float(v)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{name}: invalid {k}={v!r}") from exc
                if not math.isfinite(fv):
                    raise ValueError(f"{name}: invalid {k}={v!r}")
            else:
                if isinstance(v, (bool, float)) or not isinstance(v, (int, str)):
                    raise ValueError(f"{name}: invalid {k}={v!r}")
                try:
                    int(v.strip().lstrip("#")) if (k == "ref" and isinstance(v, str)) else int(v)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{name}: invalid {k}={v!r}") from exc
        elif ptype == "number":
            if isinstance(v, bool) or not isinstance(v, (int, float, str)):
                raise ValueError(f"{name}: invalid {k}={v!r}")
            try:
                fv = float(v)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name}: invalid {k}={v!r}") from exc
            if not math.isfinite(fv):
                raise ValueError(f"{name}: invalid {k}={v!r}")


def _prevalidate_tool_call(name: str, args: dict) -> None:
    if name not in _TOOL_NAMES:
        return
    _prevalidate_top_tool_args(name, args)
    if name in ("app_browser", "chrome_browser"):
        if "action" not in args:
            raise KeyError("action")
        _b_mode = "chrome" if name == "chrome_browser" else "app"
        _prevalidate_app_browser(
            args["action"], mode=_b_mode,
            **{k: args[k] for k in _AB_DISPATCH_KEYS if k in args},
        )
    elif name == "desktop_batch":
        _prevalidate_desktop_batch(args)
    elif name == "hotkey":
        if "key" in args:
            raise ValueError("hotkey uses 'combo' (or alias 'keys'), not 'key'")
        if "keys" in args and not isinstance(args["keys"], str):
            raise ValueError("hotkey: keys must be a string")
        if "combo" in args and "keys" in args and args["combo"] != args["keys"]:
            raise ValueError("hotkey: conflicting 'combo' and 'keys' arguments")
        _hk_c = args.get("combo") if args.get("combo") is not None else args.get("keys")
        if _hk_c is None:
            raise KeyError("combo")
        if not isinstance(_hk_c, str) or not _hk_c.strip():
            raise ValueError("Empty hotkey")
        _parse_combo(_hk_c)
    elif name == "key_event":
        if "combo" in args or "keys" in args:
            raise ValueError("key_event uses 'key', not 'combo' or 'keys'")
        if "key" not in args:
            raise KeyError("key")
        if "action" not in args:
            raise KeyError("action")
        if args["action"] not in ("down", "up"):
            raise ValueError("action must be 'down' or 'up'")
        if not isinstance(args["key"], str) or not args["key"].strip():
            raise ValueError("Empty key")
        _parse_combo(args["key"])
    elif name == "browser_open_tab":
        if args.get("url") is not None and args.get("url") != "":
            _preflight_nav_url(args["url"], tool_label="browser_open_tab", mode="chrome", check_protected=False)
    elif name == "browser_navigate":
        if "url" not in args:
            raise KeyError("url")
        _preflight_nav_url(args["url"], tool_label="browser_navigate", mode="chrome", check_protected=False)
    elif name == "cdp_action":
        if "force" in args:
            _as_bool(args["force"], False)
        _cdp_parse_bools(args)
        if args.get("url") is not None and args.get("url") != "":
            _preflight_nav_url(args["url"], tool_label="cdp_action", mode="app", check_protected=False)
    elif name in ("click_element", "set_value"):
        _validate_uia_selector_fields(args, require_target=True)
    elif name == "wait_for":
        _validate_uia_selector_fields(args, require_target=True, use_query=True)
    elif name in ("observe", "ui_tree"):
        _validate_uia_selector_fields(args, require_target=False, use_query=True)
    elif name == "cdp_list_tabs" and args.get("auto_launch") is not None:
        _as_bool(args.get("auto_launch"), False)
    elif name == "macro":
        if "action" not in args:
            raise KeyError("action")
        if args["action"] not in ("start", "stop", "cancel", "list", "show", "play", "export_python", "delete"):
            raise ValueError("action must be start, stop, cancel, list, show, play, export_python or delete")
        if "params" in args:
            cu_helpers.validate_macro_params_dict(args["params"])
        for _mbk in ("dry_run", "confirm", "force"):
            if args.get(_mbk) is not None:
                _as_bool(args.get(_mbk), False)

SERVER_INSTRUCTIONS = """agy-computer-use: observe -> act -> verify, one step at a time.
1. Target: launch_app(name) opens an app and returns its hwnd; list_windows(query=...) finds open ones (look for [CALLING]/[PRIVATE_CHAT]/[BANKING]/[ADMIN]/[USER_ACTIVE] tags); focus_window(hwnd=..., state=..., rect=...) focuses or resizes; browser_get_active_tab for Chrome/Edge; get_foreground_window shows user_busy. start_overlay(hwnd=...) before multi-step sessions, stop_overlay at the end.
2. Look: observe(hwnd, interactive_only=..., control_type='Button,Edit') -> numbered elements #N + rect + dpi (desktop apps and UIA; offset=N pages; read_text(hwnd, ref=N) for long docs/editors).
3. Act by ref: click_element(ref=N, clicks=1|2|3, invoke_only=true for background UIA), set_value(value, ref=N) to replace a field (also Save As path), type_text(text, hwnd=...), hotkey(combo, hwnd=...), key_event(key, action, duration=...). Click/hotkey results end with '-> new window ... / foreground now ...': use that hwnd directly.
4. Verify: after anything that changes state, observe again or wait_for(query) - never chain blind key sequences on an unseen state.
5. Vision fallback (games, canvas, custom-drawn UI, unclear labels): call capture_window(hwnd, include_grid=true) (or include_som=true, which auto-draws a 3-tier coordinate grid when 0 UIA elements exist; shot_id tracks live HWND bounds post-focus); pass ocr_region=[x1,y1,x2,y2] and/or ocr_query='...' (or ocr=true / ocr_after=true) to read menu/button text + exact (x,y) click coords straight in TextContent without an extra read_file turn; act with desktop_batch(steps=[...], ref_size=[w,h], ocr_region=[...]) (supports click_ocr/wait_ocr/set_value; method='unicode' + clear_backspaces + focus_delay_ms=150 for game inputs). For >= 5 repetitive items on canvas/games, inspect item #1 once via MCP then run a local scratch script with `cu_batch_runner.BatchSession` instead of looping 50+ turns through the model.
6. Prefer elements/refs over raw coordinates. Up to 4 recent window ref tables are retained simultaneously; stale refs from closed controls are rejected.
7. Web pages: use app_browser (Antigravity's right-hand pane browser) by default - prefer action='snapshot' -> ref=N (or screenshot som=true / full_page=true; viewport/device='mobile'|'desktop'|'reset'; wait network_idle=true / ms=...; logs errors_only=true; batch allows eval/activate/screenshot/dialog/reload/back/forward; prefer tab_id= over positional tab=N) before click/type/select/upload/batch. For the USER'S OWN Chrome or logged-in accounts: ALWAYS try chrome_browser first; 'tabs' marks [P1]/[P2], [CALLING], [AUDIBLE], [PRIVATE_CHAT], [BANKING], [USER_HERE], [AGENT_WIN] with tab_id=..., 'open' auto-isolates into a separate window when a call/audio/chat tab exists, and minimized [AGENT_WIN] windows auto-restore cleanly on screenshot. cdp_list_tabs/cdp_action only works on a debug-port Chrome.
8. Repeatable workflows: macro(action='start', name=...) -> act (desktop or app_browser/chrome_browser) -> macro(action='stop') -> macro(action='play'|'export_python', name=...).
9. Privacy & active-user triage: NEVER touch [CALLING] or [BANKING] windows/tabs, NEVER interrupt live [PRIVATE_CHAT] or [USER_BUSY] foreground apps, and NEVER pass force=true on your own. Complete independent parts elsewhere (e.g. [AGENT_WIN] or app_browser); if a blocked call/chat/bank/focus step cannot run safely, pause ONLY that step, put it in your report, and ask when the user has a free hand. ESC aborts all input."""

# Tools that send input to the machine (checked against abort + optional title allowlist).
INPUT_TOOLS = {"hotkey", "key_event", "type_text", "mouse_move", "click_screen", "click_element", "drag", "scroll",
               "set_value", "browser_open_tab", "browser_navigate", "browser_close_tab"}
# Input tools whose optional hwnd means "focus (verified) this window before acting".
PREFOCUS_TOOLS = {"hotkey", "key_event", "type_text", "mouse_move", "click_screen", "drag", "scroll"}
NO_ABORT_CHECK = {"start_overlay", "stop_overlay"}
# Input tools whose result also reports windows that opened/closed and the new foreground window.
CHANGE_REPORT_TOOLS = {"hotkey", "click_screen", "click_element", "browser_open_tab", "browser_navigate",
                       "browser_close_tab"}
CAPTURE_AFTER_TOOLS = {"click_screen", "click_element", "type_text", "hotkey", "drag", "scroll"}


KEYBOARD_TOOLS = {"type_text", "hotkey", "key_event"}
# The agent's own host apps: keys sent there without an explicit hwnd land in the user's chat or terminal.
HOST_PROCESSES = {"claude.exe", "antigravity.exe", "agy.exe", "windowsterminal.exe", "openconsole.exe", "conhost.exe",
                  "powershell.exe", "pwsh.exe", "cmd.exe"}
_LAST_TARGET = {"hwnd": 0}


def _note_target(hwnd) -> None:
    """Remember the window the agent last aimed at, so keystrokes without hwnd cannot drift into another app."""
    try:
        if hwnd and u32.IsWindow(int(hwnd)):
            _LAST_TARGET["hwnd"] = int(hwnd)
    except Exception:
        pass


def _check_keyboard_target(name: str) -> None:
    fg = int(u32.GetForegroundWindow() or 0)
    if not fg:
        return
    last = _LAST_TARGET["hwnd"]
    if last and u32.IsWindow(last) and _root(fg) != _root(last):
        raise PermissionError(
            f"Not sent: the foreground window is {_safe_win_title(_window_text(fg), _safe_hwnd_proc(fg), max_len=50)!r}, not your last target "
            f"{_safe_win_title(_window_text(last), _safe_hwnd_proc(last), max_len=50)!r} (HWND {last}). Call {name} again with hwnd={last} (it focuses that window "
            f"first) or focus_window, so the keys do not go into another app.")
    if not last and _process_name(fg).lower() in HOST_PROCESSES:
        raise PermissionError(
            f"Not sent: the foreground window is {_safe_win_title(_window_text(fg), _safe_hwnd_proc(fg), max_len=50)!r} ({_process_name(fg)}), the user's own "
            f"chat/terminal. Pass hwnd= of the window to type into (launch_app / list_windows give it).")


def _is_dangerous(vks) -> bool:
    keys = {_VK_GENERIC.get(v, v) for v in vks}
    return any(d <= keys for d in DANGEROUS_HOTKEYS)


def _resolve_guard_hwnd(name: str, args: dict) -> int:
    h = args.get("hwnd")
    if h:
        return int(h)
    if args.get("shot_id") in _SHOTS and _SHOTS[args["shot_id"]].get("hwnd"):
        return int(_SHOTS[args["shot_id"]]["hwnd"])
    if args.get("ref") is not None:
        m = re.search(r"(\d+)", str(args["ref"]))
        if m:
            entry = _REFS["index"].get(int(m.group(1)))
            if entry:
                return int(entry[0])
    if name in ("browser_open_tab", "browser_navigate", "browser_close_tab"):
        return int(find_chrome_window() or 0)
    if name == "focus_window" and args.get("title"):
        q = _norm(args["title"])
        for w in enum_open_windows(True):
            if q in _norm(w["title"]):
                return int(w["hwnd"])
    return int(u32.GetForegroundWindow() or 0)


def _guard(name: str, args: dict) -> None:
    releasing = name == "key_event" and args.get("action") == "up"
    if name not in NO_ABORT_CHECK and check_abort() and not releasing:  # releasing a held key is always allowed
        _SESSION_GRANT.update(hwnd_root=0, allow_while_calling=False)
        _release_held_keys()
        raise AbortedError("Aborted by user (ESC). Call start_overlay to begin a new session.")
    if name in ("browser_open_tab", "browser_navigate", "cdp_action"):
        _nav_u = args.get("url")
        if _nav_u is not None and _nav_u != "":
            _preflight_nav_url(
                _nav_u,
                tool_label=name,
                mode="app" if name == "cdp_action" else "chrome",
                check_protected=True,
                force=_as_bool(args.get("force"), False),
            )
    if name in ("hotkey", "key_event") and not releasing:
        if name == "key_event":
            combo = args.get("key") or ""
        else:
            combo = args.get("combo") if args.get("combo") is not None else (args.get("keys") or "")
        try:
            vks = _parse_combo(combo)
        except Exception:
            vks = []  # the tool itself reports the bad combo
        # Keys still held by key_event count too: key_event('win', 'down') + hotkey('r') is win+r.
        if _is_dangerous(set(vks) | set(_HELD_VKS)) and not _as_bool(args.get("confirm")):
            raise PermissionError(f"'{combo}' is a dangerous hotkey. Ask the user, then retry with confirm=true.")
    if name in (INPUT_TOOLS | {"focus_window"}) and not releasing and not _as_bool(args.get("force")):
        pres = _user_presence()
        target_hwnd = _resolve_guard_hwnd(name, args)
        if target_hwnd and u32.IsWindow(target_hwnd):
            t_proc = _process_name(target_hwnd) or ""
            t_title = _window_text(target_hwnd) or ""
            t_cat = cu_helpers.classify_desktop_window(t_proc, t_title)
            if t_cat in ("CALLING", "BANKING"):
                raise PermissionError(
                    f"[{t_cat}:BLOCKED] Window {_safe_win_title(t_title, t_proc, t_cat, 55)!r} ({t_proc}) is a call/banking/password window. "
                    f"Paused to avoid disruption (ask user before passing force=true)."
                )
            if t_cat == "PRIVATE_CHAT" and name in INPUT_TOOLS:
                raise PermissionError(
                    f"[PRIVATE_CHAT:PAUSE] Window {_safe_win_title(t_title, t_proc, t_cat, 55)!r} ({t_proc}) is a private chat app. "
                    f"Pause this step, finish independent work, and ask user when ready (force=true to override)."
                )
            if name in INPUT_TOOLS and not _SELF_ELEVATED and cu_helpers.is_window_elevated(_root(target_hwnd), u32, k32):
                raise PermissionError(
                    f"[ADMIN:BLOCKED] Window {_safe_win_title(t_title, t_proc, t_cat, 55)!r} ({t_proc}) runs as Administrator (UIPI blocks non-admin input). "
                    f"Run Antigravity as Administrator or ask the user (force=true to override)."
                )
        stealing_focus = (
            target_hwnd and pres["fg"] and _root(target_hwnd) != _root(pres["fg"])
            and (
                name in (PREFOCUS_TOOLS | {"focus_window", "browser_open_tab",
                                           "browser_navigate", "browser_close_tab"})
                or (name == "click_element" and not _as_bool(args.get("invoke_only")))
            )
        )
        if stealing_focus:
            scoped_call_ok = bool(
                _SESSION_GRANT.get("allow_while_calling")
                and _SESSION_GRANT.get("hwnd_root")
                and target_hwnd
                and _root(target_hwnd) == _SESSION_GRANT["hwnd_root"]
            )
            if pres["fg_cat"] == "CALLING" and not scoped_call_ok:
                raise PermissionError(
                    f"[CALLING:PAUSE] User is in an active call ({_safe_win_title(pres['fg_title'], pres['fg_proc'], pres['fg_cat'], 50)!r}). Cannot pull desktop focus; "
                    f"work in background chrome_browser/app_browser or ask user (start_overlay allow_while_calling=true / force=true)."
                )
            if pres["user_busy"]:
                if pres["fg_cat"] in ("PRIVATE_CHAT", "BANKING"):
                    raise PermissionError(
                        f"[{pres['fg_cat']}:PAUSE] User was active in {_safe_win_title(pres['fg_title'], pres['fg_proc'], pres['fg_cat'], 50)!r} ({pres['fg_proc']}) "
                        f"{pres['idle_ms']}ms ago. Do not steal focus; pause & ask user (force=true)."
                    )
                idle2 = _user_idle_ms()
                _sleep(0.25)
                idle3 = _user_idle_ms()
                if idle3 is not None and (idle2 is None or idle3 < idle2 or idle3 < 500):
                    raise PermissionError(
                        f"[USER_BUSY] User is actively typing/clicking in {_safe_win_title(pres['fg_title'], pres['fg_proc'], pres['fg_cat'], 50)!r} ({pres['fg_proc']}). "
                        f"Pause desktop focus-steal (prefer background chrome_browser/app_browser, or ask user / force=true)."
                    )
    if args.get("hwnd"):
        _note_target(args["hwnd"])
    if name in PREFOCUS_TOOLS:
        target = args.get("hwnd")
        if not target and args.get("shot_id") in _SHOTS:
            target = _SHOTS[args["shot_id"]]["hwnd"]  # a window screenshot names the window being aimed at
        if target:
            ensure_foreground(int(target))
            _note_target(target)
        elif name in KEYBOARD_TOOLS and not releasing:
            _check_keyboard_target(name)
    allow = [t.strip().lower() for t in os.environ.get("AGY_CU_ALLOW_TITLES", "").split(",") if t.strip()]
    if allow and name in INPUT_TOOLS:
        fg_allow_info = get_foreground_window_info()
        fg_allow_h = int(fg_allow_info.get("hwnd") or 0)
        raw_allow_t = (
            _window_text(fg_allow_h)
            if (fg_allow_h and get_foreground_window_info is _ORIG_GET_FG_INFO)
            else str(fg_allow_info.get("title", ""))
        ) or ""
        if not any(a in raw_allow_t.lower() for a in allow):
            safe_allow_t = _safe_win_title(raw_allow_t, str(fg_allow_info.get("process") or ""), fg_allow_info.get("category"), 60)
            raise PermissionError(f"Foreground window '{safe_allow_t}' is not in AGY_CU_ALLOW_TITLES; use focus_window first.")


def _dispatch(name: str, a: dict):
    if name in _TOOL_NAMES:
        _prevalidate_tool_call(name, a)
    if name == "start_overlay":
        return start_overlay(a.get("title", "Antigravity đang thao tác trên máy tính của bạn"),
                             a.get("hwnd"), _as_bool(a.get("allow_while_calling"), False))
    if name == "stop_overlay":
        return stop_overlay()
    if name == "list_windows":
        return list_windows_text(_as_bool(a.get("include_minimized"), True), a.get("query"))
    if name == "launch_app":
        return launch_app(a["app"], a.get("args", ""), float(a.get("wait", 15)))
    if name == "get_foreground_window":
        return get_foreground_window_info()
    if name == "focus_window":
        return focus_window_action(a.get("hwnd"), a.get("title"), a.get("state"), a.get("rect"))
    if name == "wait":
        secs = max(0.0, min(30.0, float(a["seconds"])))
        _sleep(secs)
        return f"Waited {secs}s"
    if name == "browser_get_active_tab":
        return browser_get_active_tab(a.get("hwnd"))
    if name == "browser_open_tab":
        if browser_open_tab is _ORIG_BROWSER_OPEN_TAB:
            return browser_open_tab(a.get("url"), a.get("hwnd"), force=_as_bool(a.get("force"), False))
        return browser_open_tab(a.get("url"), a.get("hwnd"))
    if name == "browser_navigate":
        if browser_navigate is _ORIG_BROWSER_NAVIGATE:
            return browser_navigate(a["url"], a.get("hwnd"), force=_as_bool(a.get("force"), False))
        return browser_navigate(a["url"], a.get("hwnd"))
    if name == "browser_close_tab":
        return browser_close_tab(a.get("hwnd"))
    if name == "hotkey":
        combo = a.get("combo") if a.get("combo") is not None else a.get("keys")
        if combo is None:
            raise KeyError("combo")
        return trigger_hotkey(combo)
    if name == "key_event":
        return key_event(a["key"], a["action"], float(a.get("duration", 0.0)))
    if name == "type_text":
        extra_t = {}
        if a.get("clear_backspaces"):
            extra_t["clear_backspaces"] = int(a["clear_backspaces"])
        if a.get("focus_delay_ms"):
            extra_t["focus_delay_ms"] = int(a["focus_delay_ms"])
        return type_text(a["text"], _as_bool(a.get("enter"), False), a.get("method", "auto"), **extra_t)
    if name == "mouse_move":
        return mouse_move(*_to_screen(a["x"], a["y"], a.get("shot_id")))
    if name == "click_screen":
        x, y = _to_screen(a["x"], a["y"], a.get("shot_id"))
        return click_at(x, y, a.get("button", "left"), _as_bool(a.get("double"), False), int(a.get("clicks", 1)))
    if name == "drag":
        x1, y1 = _to_screen(a["x1"], a["y1"], a.get("shot_id"))
        x2, y2 = _to_screen(a["x2"], a["y2"], a.get("shot_id"))
        return drag(x1, y1, x2, y2, a.get("button", "left"), float(a.get("duration", 0.4)))
    if name == "scroll":
        x, y = a.get("x"), a.get("y")
        if x is not None and y is not None:
            x, y = _to_screen(x, y, a.get("shot_id"))
        return scroll_wheel(a.get("direction", "down"), int(a.get("amount", 3)), x, y)
    if name == "observe":
        return observe(a.get("hwnd"), a.get("query"), a.get("control_type"), a.get("scope", "window"),
                       int(a.get("max_lines", 120)), _as_bool(a.get("include_screenshot"), False),
                       int(a.get("max_dim", 1000)), _as_bool(a.get("interactive_only"), False),
                       int(a.get("offset", 0)), _as_bool(a.get("include_som"), False),
                       _as_bool(a.get("include_grid"), False), int(a.get("grid_step", 0)))
    if name == "set_value":
        return set_value(a["value"], a.get("ref"), a.get("name"), a.get("automation_id"), a.get("control_type"),
                         a.get("hwnd"), int(a.get("index", 0)), a.get("method", "auto"))
    if name == "wait_for":
        return wait_for(a.get("query"), a.get("hwnd"), a.get("control_type"), float(a.get("timeout", 10)),
                        _as_bool(a.get("gone"), False), a.get("scope", "window"))
    if name == "read_text":
        return read_text(a.get("hwnd"), a.get("ref"), int(a.get("start", 0)), int(a.get("max_chars", 6000)))
    if name == "ui_tree":
        return ui_tree(a.get("hwnd"), int(a.get("max_depth", 30)), int(a.get("max_nodes", 3000)),
                       _as_bool(a.get("only_named"), True), a.get("query"), a.get("control_type"),
                       a.get("scope", "window"), int(a.get("max_lines", 150)),
                       _as_bool(a.get("interactive_only"), False), int(a.get("offset", 0)))
    if name == "click_element":
        return click_element(a.get("name"), a.get("automation_id"), a.get("control_type"), a.get("hwnd"),
                             int(a.get("index", 0)), a.get("button", "left"), _as_bool(a.get("double"), False),
                             a.get("ref"), int(a.get("clicks", 1)), _as_bool(a.get("invoke_only"), False))
    if name == "capture_window":
        extra_cw = {}
        if a.get("ocr") is not None and _as_bool(a.get("ocr"), False):
            extra_cw["ocr"] = True
        if a.get("ocr_region") is not None:
            extra_cw["ocr_region"] = a["ocr_region"]
        if a.get("ocr_query") is not None:
            extra_cw["ocr_query"] = a["ocr_query"]
        return capture_window(int(a["hwnd"]), a.get("path"), int(a.get("max_dim", 1280)),
                              a.get("region"), a.get("shot_id"), _as_bool(a.get("include_som"), False),
                              a.get("ref"), a.get("preset"),
                              _as_bool(a.get("include_grid"), False), int(a.get("grid_step", 0)), **extra_cw)
    if name == "take_screenshot":
        extra_ts = {}
        if a.get("ocr") is not None and _as_bool(a.get("ocr"), False):
            extra_ts["ocr"] = True
        if a.get("ocr_region") is not None:
            extra_ts["ocr_region"] = a["ocr_region"]
        if a.get("ocr_query") is not None:
            extra_ts["ocr_query"] = a["ocr_query"]
        return capture_screen(a.get("path"), int(a.get("max_dim", 1280)), a.get("region"), a.get("shot_id"),
                              _as_bool(a.get("include_grid"), False), int(a.get("grid_step", 0)), **extra_ts)
    if name == "desktop_batch":
        _prevalidate_desktop_batch(a)
        batch_steps = a["steps"] if "steps" in a else a.get("actions")
        db_kw: dict = {}
        for k in ("hwnd", "shot_id", "ocr_region", "ocr_query", "ref_size"):
            if k in a:
                db_kw[k] = a[k]
        if "force" in a:
            db_kw["force"] = _as_bool(a["force"], False)
        if "step_delay_ms" in a:
            db_kw["step_delay_ms"] = int(a["step_delay_ms"])
        if "capture_after" in a:
            db_kw["capture_after"] = _as_bool(a["capture_after"], True)
        if "include_grid" in a:
            db_kw["include_grid"] = _as_bool(a["include_grid"], True)
        if "grid_step" in a:
            db_kw["grid_step"] = int(a["grid_step"])
        if "max_dim" in a:
            db_kw["max_dim"] = int(a["max_dim"])
        if "ocr_after" in a:
            db_kw["ocr_after"] = _as_bool(a["ocr_after"], False)
        return desktop_batch(batch_steps, **db_kw)
    if name == "cdp_list_tabs":
        return cdp_list_tabs(_as_bool(a.get("auto_launch"), False))
    if name == "cdp_action":
        return cdp_execute(**a)
    if name in ("app_browser", "chrome_browser"):
        mode = "chrome" if name == "chrome_browser" else "app"
        return app_browser(a["action"], mode=mode, **{k: a[k] for k in _AB_DISPATCH_KEYS if a.get(k) is not None})
    if name == "macro":
        return macro(a["action"], a.get("name"), a.get("description", ""), a.get("params"), _as_bool(a.get("dry_run")),
                     _as_bool(a.get("confirm")), int(a.get("from_step", 1)), float(a.get("step_delay", 0.3)),
                     int(a.get("to_step") or 0), _as_bool(a.get("force")))
    raise KeyError(name)


def _resolve_capture_hwnd(name: str, args: dict) -> int:
    h = _resolve_guard_hwnd(name, args)
    if h and u32.IsWindow(int(h)):
        return int(h)
    last = _LAST_TARGET.get("hwnd") or 0
    if last and u32.IsWindow(int(last)):
        return int(last)
    fg = int(u32.GetForegroundWindow() or 0)
    return fg if (fg and u32.IsWindow(fg)) else 0


def _capture_after_blocks(target_hwnd: int, action_text: str, delay_ms: int = 350,
                          include_grid: bool = True, grid_step: int = 0, max_dim: int = 1280,
                          ocr_after: bool = False, ocr_region: list | None = None,
                          ocr_query: str | None = None) -> list:
    if ocr_region is not None:
        _validate_box4(ocr_region, "ocr_region")
    wait_s = max(0.0, min(5.0, float(delay_ms) / 1000.0))
    if wait_s > 0:
        _sleep(wait_s)
    extra_ca = {}
    if ocr_after:
        extra_ca["ocr"] = True
    if ocr_region is not None:
        extra_ca["ocr_region"] = ocr_region
    if ocr_query is not None:
        extra_ca["ocr_query"] = ocr_query
    if target_hwnd and u32.IsWindow(int(target_hwnd)):
        shot_blocks = capture_window(int(target_hwnd), max_dim=max_dim,
                                     include_grid=include_grid, grid_step=grid_step, **extra_ca)
    else:
        shot_blocks = capture_screen(max_dim=max_dim, include_grid=include_grid, grid_step=grid_step, **extra_ca)
    out = [b for b in shot_blocks if b.get("type") != "text"]
    note = "\n".join(b.get("text", "") for b in shot_blocks if b.get("type") == "text")
    combined = f"{action_text}\n{note}".strip() if action_text else note
    out.append({"type": "text", "text": combined})
    return out


_BATCH_ACTION_MAP = {
    "click": "click_screen",
    "click_element": "click_element",
    "set_value": "set_value",
    "type": "type_text",
    "hotkey": "hotkey",
    "key_event": "key_event",
    "drag": "drag",
    "scroll": "scroll",
    "wait": "wait",
}


def _scale_ref_point(x, y, hwnd: int, ref_size: tuple[int, int]) -> tuple[int, int]:
    live = _live_window_bounds(hwnd)
    if live is None:
        w = _window_info(hwnd)
        live = (w["x"], w["y"], max(1, w["width"]), max(1, w["height"]))
    live_l, live_t, live_w, live_h = live
    rw, rh = ref_size
    return live_l + int(round(float(x) * live_w / rw)), live_t + int(round(float(y) * live_h / rh))


def _resolve_ocr_step_region(raw_reg, img_size: tuple[int, int], shot_id: str | None,
                             ref_size: tuple[int, int] | None) -> list[int] | None:
    if raw_reg is None:
        return None
    if not isinstance(raw_reg, (list, tuple)) or len(raw_reg) != 4:
        raise ValueError("ocr_region must be [x1, y1, x2, y2]")
    iw, ih = img_size
    if shot_id is None and ref_size is not None:
        rw, rh = ref_size
        return [
            int(round(float(raw_reg[0]) * iw / rw)),
            int(round(float(raw_reg[1]) * ih / rh)),
            int(round(float(raw_reg[2]) * iw / rw)),
            int(round(float(raw_reg[3]) * ih / rh)),
        ]
    if shot_id and shot_id in _SHOTS:
        sh = _SHOTS[shot_id]
        rx_off, ry_off = sh.get("rel_offset") or (0, 0)
        sc = sh.get("scale") or 1.0
        return [
            int(round(rx_off + float(raw_reg[0]) / sc)),
            int(round(ry_off + float(raw_reg[1]) / sc)),
            int(round(rx_off + float(raw_reg[2]) / sc)),
            int(round(ry_off + float(raw_reg[3]) / sc)),
        ]
    return [int(round(float(v))) for v in raw_reg]


_DB_CAPTURE_KEYS = {
    "action", "hwnd", "shot_id", "region", "include_grid", "include_som",
    "grid_step", "max_dim", "ocr", "ocr_query", "ocr_region", "force",
}
_DB_CLICK_OCR_KEYS = {
    "action", "query", "text", "name", "exact", "index", "button",
    "double", "clicks", "hwnd", "shot_id", "region", "ocr_region", "force",
}
_DB_WAIT_OCR_KEYS = {
    "action", "query", "text", "name", "exact", "timeout", "ms",
    "hwnd", "shot_id", "region", "ocr_region", "force",
}


def _build_db_mapped_sub_args(raw_step: dict, mapped: str, *, st_hwnd: int = 0,
                              st_shot: str | None = None, st_force: bool = False,
                              parsed_ref_size: tuple[int, int] | None = None,
                              scale_coords: bool = False) -> dict:
    drop_k = {"action"}
    if mapped == "key_event":
        drop_k.add("key_action")
    if mapped == "wait":
        drop_k.add("ms")
    if mapped in CAPTURE_AFTER_TOOLS:
        drop_k.update(("capture_after", "delay_ms", "ocr_after"))
    sub_args = {k: v for k, v in raw_step.items() if k not in drop_k and v is not None}
    if mapped in ("click_element", "set_value") and "auto_id" in sub_args:
        auto_id_val = sub_args.pop("auto_id")
        if auto_id_val is not None and not sub_args.get("automation_id"):
            sub_args["automation_id"] = auto_id_val
    if mapped == "wait":
        if "ms" in raw_step and raw_step.get("ms") is not None and "seconds" not in sub_args:
            sub_args["seconds"] = max(0.0, min(30.0, float(raw_step["ms"]) / 1000.0))
        elif "seconds" not in sub_args:
            sub_args["seconds"] = 0.25
    else:
        if mapped == "key_event":
            sub_args["action"] = "down" if raw_step.get("key_action") is None else raw_step["key_action"]
        if mapped == "hotkey" and "keys" in sub_args:
            _hk_kv = sub_args.pop("keys")
            if "combo" not in sub_args:
                sub_args["combo"] = _hk_kv
        if mapped == "set_value" and "text" in sub_args:
            _sv_tv = sub_args.pop("text")
            if "value" not in sub_args:
                sub_args["value"] = _sv_tv
        if st_hwnd and "hwnd" not in sub_args:
            sub_args["hwnd"] = st_hwnd
        if mapped in ("click_screen", "drag", "scroll") and st_shot and "shot_id" not in sub_args:
            sub_args["shot_id"] = st_shot
        if scale_coords and st_shot is None and st_hwnd and parsed_ref_size is not None:
            if mapped in ("click_screen", "scroll") and sub_args.get("x") is not None and sub_args.get("y") is not None:
                sub_args["x"], sub_args["y"] = _scale_ref_point(sub_args["x"], sub_args["y"], st_hwnd, parsed_ref_size)
            elif mapped == "drag":
                if sub_args.get("x1") is not None and sub_args.get("y1") is not None:
                    sub_args["x1"], sub_args["y1"] = _scale_ref_point(sub_args["x1"], sub_args["y1"], st_hwnd, parsed_ref_size)
                if sub_args.get("x2") is not None and sub_args.get("y2") is not None:
                    sub_args["x2"], sub_args["y2"] = _scale_ref_point(sub_args["x2"], sub_args["y2"], st_hwnd, parsed_ref_size)
        if st_force and _tool_accepts_force(mapped):
            sub_args["force"] = True
    return sub_args


def _prevalidate_desktop_batch(args_or_kw: dict) -> tuple[list, tuple[int, int] | None]:
    for bk, bdef in (("force", False), ("capture_after", True), ("include_grid", True), ("ocr_after", False)):
        if bk in args_or_kw:
            if args_or_kw[bk] is None:
                raise ValueError(f"desktop_batch: invalid {bk}=None")
            _as_bool(args_or_kw[bk], bdef)
    for ik in ("step_delay_ms", "grid_step", "max_dim"):
        if ik in args_or_kw:
            v = args_or_kw[ik]
            if v is None or isinstance(v, (bool, float)) or not isinstance(v, (int, str)):
                raise ValueError(f"desktop_batch: invalid {ik}={v!r}")
            try:
                int(v)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"desktop_batch: invalid {ik}={v!r}") from exc
    if args_or_kw.get("hwnd") is not None:
        vh = args_or_kw["hwnd"]
        if isinstance(vh, (bool, float)) or not isinstance(vh, (int, str)):
            raise ValueError(f"desktop_batch: invalid hwnd={vh!r}")
        try:
            int(vh)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"desktop_batch: invalid hwnd={vh!r}") from exc
    if "shot_id" in args_or_kw and args_or_kw["shot_id"] is not None and not isinstance(args_or_kw["shot_id"], str):
        raise ValueError(f"desktop_batch: invalid shot_id={args_or_kw['shot_id']!r}")
    for nk in ("ocr_region", "ocr_query", "ref_size", "steps", "actions"):
        if nk in args_or_kw and args_or_kw[nk] is None:
            raise ValueError(f"desktop_batch: invalid {nk}=None")
    if args_or_kw.get("ocr_query") is not None and not isinstance(args_or_kw["ocr_query"], str):
        raise ValueError(f"desktop_batch: invalid ocr_query={args_or_kw['ocr_query']!r}")
    if args_or_kw.get("ocr_region") is not None:
        _validate_box4(args_or_kw["ocr_region"], "ocr_region", prefix="desktop_batch: ")
    if args_or_kw.get("steps") is not None and args_or_kw.get("actions") is not None and args_or_kw["steps"] != args_or_kw["actions"]:
        raise ValueError("desktop_batch: pass either 'steps' or 'actions', not conflicting values")
    raw_steps = args_or_kw.get("steps") if args_or_kw.get("steps") is not None else args_or_kw.get("actions")
    if isinstance(raw_steps, str):
        try:
            steps = json.loads(raw_steps)
        except ValueError as exc:
            raise ValueError(f"desktop_batch steps JSON parse error: {exc}") from exc
    else:
        steps = raw_steps
    if not isinstance(steps, list) or not steps:
        raise ValueError("desktop_batch requires a non-empty 'steps' (or 'actions') list (1..25 items)")
    if len(steps) > 25:
        raise ValueError(f"desktop_batch supports at most 25 steps per call (got {len(steps)})")

    ref_size = args_or_kw.get("ref_size")
    parsed_ref_size: tuple[int, int] | None = None
    if ref_size is not None:
        if not isinstance(ref_size, (list, tuple)) or len(ref_size) != 2:
            raise ValueError("ref_size must be [width, height]")
        if any(isinstance(rv, bool) or not isinstance(rv, int) for rv in ref_size):
            raise ValueError(f"ref_size dimensions must be positive integers, got {ref_size!r}")
        rw, rh = ref_size[0], ref_size[1]
        if rw <= 0 or rh <= 0:
            raise ValueError(f"ref_size dimensions must be > 0, got {ref_size!r}")
        parsed_ref_size = (rw, rh)

    _db_bool_keys = ("force", "include_grid", "include_som", "ocr", "exact", "double",
                     "enter", "invoke_only", "gone", "confirm", "capture_after", "ocr_after")
    _db_int_keys = ("hwnd", "ref", "index", "clicks", "amount", "grid_step", "max_dim",
                    "clear_backspaces", "focus_delay_ms", "delay_ms")
    _db_float_keys = ("x", "y", "x1", "y1", "x2", "y2", "ms", "seconds", "timeout", "duration")
    for idx_v, rs_v in enumerate(steps, 1):
        if not isinstance(rs_v, dict) or not isinstance(rs_v.get("action"), str) or not rs_v["action"]:
            raise ValueError(f"Step {idx_v}/{len(steps)} must be an object with 'action'")
        act_v = rs_v["action"]
        if act_v not in ("capture", "click_ocr", "wait_ocr") and act_v not in _BATCH_ACTION_MAP:
            raise ValueError(f"Step {idx_v}/{len(steps)}: unsupported desktop_batch action {act_v!r}")
        extra_db = set(rs_v) - _ALLOWED_DB_STEP_KEYS
        if extra_db:
            raise ValueError(f"Step {idx_v}/{len(steps)}: unsupported argument(s) {sorted(extra_db)}")
        for sk_d, sv_d in rs_v.items():
            if sv_d is None and sk_d not in ("hwnd", "ref", "shot_id"):
                raise ValueError(f"Step {idx_v}/{len(steps)}: invalid {sk_d}=None")
        if rs_v.get("automation_id") is not None and rs_v.get("auto_id") is not None and rs_v["automation_id"] != rs_v["auto_id"]:
            raise ValueError(f"Step {idx_v}/{len(steps)}: conflicting 'automation_id' and 'auto_id' arguments")
        for stk in ("button", "name", "automation_id", "auto_id", "control_type", "query",
                    "value", "text", "method", "combo", "keys", "key", "key_action",
                    "direction", "shot_id", "ocr_query"):
            if stk in rs_v and rs_v[stk] is not None and not isinstance(rs_v[stk], str):
                raise ValueError(f"Step {idx_v}/{len(steps)}: {stk} must be a string")
        if "scope" in rs_v and rs_v["scope"] not in ("window", "document"):
            raise ValueError(f"Step {idx_v}/{len(steps)}: scope must be window or document")
        for bk in _db_bool_keys:
            if bk in rs_v:
                if rs_v[bk] is None:
                    raise ValueError(f"Step {idx_v}/{len(steps)}: invalid {bk}=None")
                _as_bool(rs_v[bk], False)
        for ik in _db_int_keys:
            if ik in rs_v:
                v = rs_v[ik]
                if v is None:
                    if ik in ("hwnd", "ref"):
                        continue
                    raise ValueError(f"Step {idx_v}/{len(steps)}: invalid {ik}=None")
                if isinstance(v, (bool, float)) or not isinstance(v, (int, str)):
                    raise ValueError(f"Step {idx_v}/{len(steps)}: invalid {ik}={v!r}")
                try:
                    int(v)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Step {idx_v}/{len(steps)}: invalid {ik}={v!r}") from exc
        for fk in _db_float_keys:
            if fk in rs_v:
                v = rs_v[fk]
                if v is None or isinstance(v, bool) or not isinstance(v, (int, float, str)):
                    raise ValueError(f"Step {idx_v}/{len(steps)}: invalid {fk}={v!r}")
                try:
                    fv = float(v)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Step {idx_v}/{len(steps)}: invalid {fk}={v!r}") from exc
                if not math.isfinite(fv):
                    raise ValueError(f"Step {idx_v}/{len(steps)}: invalid {fk}={v!r}")
        for rk in ("region", "ocr_region"):
            if rk in rs_v:
                _validate_box4(rs_v[rk], rk, prefix=f"Step {idx_v}/{len(steps)}: ")
        if act_v == "capture":
            extra_cap = set(rs_v) - _DB_CAPTURE_KEYS
            if extra_cap:
                raise ValueError(f"Step {idx_v}/{len(steps)}: capture unsupported argument(s) {sorted(extra_cap)}")
        elif act_v in ("click_ocr", "wait_ocr"):
            allowed_ocr = _DB_CLICK_OCR_KEYS if act_v == "click_ocr" else _DB_WAIT_OCR_KEYS
            extra_ocr = set(rs_v) - allowed_ocr
            if extra_ocr:
                raise ValueError(f"Step {idx_v}/{len(steps)}: {act_v} unsupported argument(s) {sorted(extra_ocr)}")
            if act_v == "wait_ocr" and rs_v.get("ms") is not None and rs_v.get("timeout") is not None:
                if abs(float(rs_v["ms"]) / 1000.0 - float(rs_v["timeout"])) > 1e-6:
                    raise ValueError(f"Step {idx_v}/{len(steps)}: conflicting 'ms' and 'timeout' arguments")
            _ocr_qs = {rs_v[k] for k in ("query", "text", "name") if rs_v.get(k) is not None}
            if len(_ocr_qs) > 1:
                raise ValueError(f"Step {idx_v}/{len(steps)}: conflicting OCR query arguments")
            q_v = rs_v.get("query") or rs_v.get("text") or rs_v.get("name")
            if not isinstance(q_v, str) or not q_v.strip():
                raise ValueError(f"Step {idx_v}/{len(steps)}: {act_v} requires 'query'")
        elif act_v == "wait":
            if rs_v.get("ms") is not None and rs_v.get("seconds") is not None:
                if abs(float(rs_v["ms"]) / 1000.0 - float(rs_v["seconds"])) > 1e-6:
                    raise ValueError(f"Step {idx_v}/{len(steps)}: conflicting 'ms' and 'seconds' arguments")
        elif act_v == "type":
            if not isinstance(rs_v.get("text"), str):
                raise ValueError(f"Step {idx_v}/{len(steps)}: type requires 'text'")
            if "method" in rs_v and rs_v["method"] not in ("auto", "keys", "unicode", "paste"):
                raise ValueError(f"Step {idx_v}/{len(steps)}: method must be auto, keys, unicode or paste")
        elif act_v == "set_value":
            if rs_v.get("value") is not None and rs_v.get("text") is not None and rs_v["value"] != rs_v["text"]:
                raise ValueError(f"Step {idx_v}/{len(steps)}: conflicting 'value' and 'text' arguments")
            if rs_v.get("value") is None and rs_v.get("text") is None:
                raise ValueError(f"Step {idx_v}/{len(steps)}: set_value requires 'value' (or 'text')")
            _validate_uia_selector_fields(rs_v, require_target=True, allow_auto_id_alias=True, prefix=f"Step {idx_v}/{len(steps)}: ")
            if "method" in rs_v and rs_v["method"] not in ("auto", "pattern", "keys"):
                raise ValueError(f"Step {idx_v}/{len(steps)}: method must be auto, pattern or keys")
        elif act_v == "click_element":
            _validate_uia_selector_fields(rs_v, require_target=True, allow_auto_id_alias=True, prefix=f"Step {idx_v}/{len(steps)}: ")
        elif act_v == "click":
            if rs_v.get("x") is None or rs_v.get("y") is None:
                raise ValueError(f"Step {idx_v}/{len(steps)}: click requires x and y")
        elif act_v == "drag":
            if any(rs_v.get(k) is None for k in ("x1", "y1", "x2", "y2")):
                raise ValueError(f"Step {idx_v}/{len(steps)}: drag requires x1, y1, x2, y2")
        elif act_v == "hotkey":
            if "key" in rs_v:
                raise ValueError(f"Step {idx_v}/{len(steps)}: hotkey uses 'combo' (or 'keys'), not 'key'")
            if "combo" in rs_v and "keys" in rs_v and rs_v["combo"] != rs_v["keys"]:
                raise ValueError(f"Step {idx_v}/{len(steps)}: conflicting 'combo' and 'keys' arguments")
            c_v = rs_v.get("combo") if rs_v.get("combo") is not None else rs_v.get("keys")
            if not isinstance(c_v, str) or not c_v.strip():
                raise ValueError(f"Step {idx_v}/{len(steps)}: hotkey requires 'combo' (or 'keys')")
            _parse_combo(c_v)
        elif act_v == "key_event":
            if "combo" in rs_v or "keys" in rs_v:
                raise ValueError(f"Step {idx_v}/{len(steps)}: key_event uses 'key', not 'combo' or 'keys'")
            if not isinstance(rs_v.get("key"), str) or not rs_v["key"].strip():
                raise ValueError(f"Step {idx_v}/{len(steps)}: key_event requires 'key'")
            if "key_action" in rs_v:
                ka = rs_v["key_action"]
                if not isinstance(ka, str) or ka not in ("down", "up"):
                    raise ValueError(f"Step {idx_v}/{len(steps)}: key_action must be down or up")
            _parse_combo(rs_v["key"])
        if "button" in rs_v and rs_v["button"] not in ("left", "right", "middle"):
            raise ValueError(f"Step {idx_v}/{len(steps)}: button must be left, right, or middle")
        if "direction" in rs_v and rs_v["direction"] not in ("up", "down", "left", "right"):
            raise ValueError(f"Step {idx_v}/{len(steps)}: direction must be up, down, left, or right")
        if act_v in _BATCH_ACTION_MAP:
            mapped_v = _BATCH_ACTION_MAP[act_v]
            preview_sub = _build_db_mapped_sub_args(rs_v, mapped_v)
            _prevalidate_tool_call(mapped_v, preview_sub)
    return steps, parsed_ref_size


_OMITTED = object()


def desktop_batch(steps: list, hwnd: int | None = None, shot_id: str | None = None, force: bool = False,
                  step_delay_ms: int = 250, capture_after: bool = True, include_grid: bool = True,
                  grid_step: int = 0, max_dim: int = 1280, ocr_after: bool = False,
                  ocr_region: list | None = _OMITTED, ocr_query: str | None = _OMITTED,
                  ref_size: list | tuple | None = _OMITTED):
    """Execute 1..25 desktop steps sequentially with full _guard checks and optional final gridded capture (+ local OCR)."""
    pre_d: dict = {
        "steps": steps, "hwnd": hwnd, "shot_id": shot_id, "force": force,
        "step_delay_ms": step_delay_ms, "capture_after": capture_after, "include_grid": include_grid,
        "grid_step": grid_step, "max_dim": max_dim, "ocr_after": ocr_after,
    }
    if ocr_region is not _OMITTED:
        pre_d["ocr_region"] = ocr_region
    if ocr_query is not _OMITTED:
        pre_d["ocr_query"] = ocr_query
    if ref_size is not _OMITTED:
        pre_d["ref_size"] = ref_size
    steps, parsed_ref_size = _prevalidate_desktop_batch(pre_d)
    if ocr_region is _OMITTED:
        ocr_region = None
    if ocr_query is _OMITTED:
        ocr_query = None
    if ref_size is _OMITTED:
        ref_size = None
    force = _as_bool(force, False)
    capture_after = _as_bool(capture_after, True)
    include_grid = _as_bool(include_grid, True)
    ocr_after = _as_bool(ocr_after, False)

    cur_hwnd = int(hwnd) if hwnd else (int(_SHOTS[shot_id]["hwnd"]) if (shot_id and shot_id in _SHOTS and _SHOTS[shot_id].get("hwnd")) else 0)
    cur_shot_id = shot_id or None
    step_delay_s = max(0.0, min(3.0, float(step_delay_ms) / 1000.0))
    log: list[str] = []
    err_log: list[str] = []
    last_img_blocks: list | None = None
    last_was_capture = False
    batch_pre_held = set(_HELD_VKS)

    try:
        for idx, raw_step in enumerate(steps, 1):
            if not isinstance(raw_step, dict) or not raw_step.get("action"):
                raise ValueError(f"Step {idx}/{len(steps)} must be an object with 'action'")
            act = str(raw_step["action"]).strip().lower()
            st_hwnd = int(raw_step["hwnd"]) if raw_step.get("hwnd") else cur_hwnd
            st_shot = raw_step.get("shot_id") or cur_shot_id
            st_force = _as_bool(raw_step.get("force"), force) if "force" in raw_step else force
            last_was_capture = False

            try:
                if act == "capture":
                    if check_abort():
                        _release_held_keys()
                        raise AbortedError("Aborted by user (ESC). Call start_overlay to begin a new session.")
                    c_grid = _as_bool(raw_step.get("include_grid"), include_grid)
                    c_som = _as_bool(raw_step.get("include_som"), False)
                    c_gstep = int(raw_step.get("grid_step", grid_step))
                    c_mdim = int(raw_step.get("max_dim", max_dim))
                    extra_st_cap = {}
                    if raw_step.get("ocr") is not None and _as_bool(raw_step.get("ocr"), False):
                        extra_st_cap["ocr"] = True
                    if raw_step.get("ocr_region") is not None:
                        extra_st_cap["ocr_region"] = raw_step["ocr_region"]
                    if raw_step.get("ocr_query") is not None:
                        extra_st_cap["ocr_query"] = raw_step["ocr_query"]
                    if st_hwnd:
                        res = capture_window(st_hwnd, None, c_mdim, raw_step.get("region"), st_shot, c_som,
                                             None, None, c_grid, c_gstep, **extra_st_cap)
                    else:
                        res = capture_screen(None, c_mdim, raw_step.get("region"), st_shot, c_grid, c_gstep, **extra_st_cap)
                    note = "\n".join(b.get("text", "") for b in res if b.get("type") == "text")
                    m_sid = re.search(r"shot_id=(s\d+)", note)
                    if m_sid:
                        cur_shot_id = m_sid.group(1)
                        if cur_shot_id in _SHOTS and _SHOTS[cur_shot_id].get("hwnd"):
                            cur_hwnd = int(_SHOTS[cur_shot_id]["hwnd"])
                    last_img_blocks = res
                    last_was_capture = True
                    first_line = note.splitlines()[0] if note else "captured"
                    log.append(f"{idx}. capture ok: {first_line}")
                    err_log.append(f"{idx}. capture ok")
                    continue

                if act in ("click_ocr", "wait_ocr"):
                    query_txt = raw_step.get("query") or raw_step.get("text") or raw_step.get("name")
                    if not query_txt:
                        raise ValueError(f"{act} step requires 'query'")
                    eff_hwnd = st_hwnd or (_LAST_TARGET.get("hwnd") or 0) or int(u32.GetForegroundWindow() or 0)
                    if not eff_hwnd:
                        raise RuntimeError(f"{act} requires a target hwnd")
                    guard_tool = "click_screen" if act == "click_ocr" else "wait_for"
                    guard_args = {"hwnd": eff_hwnd, "force": st_force}
                    if st_shot:
                        guard_args["shot_id"] = st_shot
                    _guard(guard_tool, guard_args)
                    exact_match = _as_bool(raw_step.get("exact"), False)
                    raw_reg = raw_step.get("ocr_region") if raw_step.get("ocr_region") is not None else raw_step.get("region")

                    if act == "wait_ocr":
                        to_s = max(0.2, min(30.0, float(
                            raw_step["timeout"] if raw_step.get("timeout") is not None
                            else (float(raw_step["ms"]) / 1000.0 if raw_step.get("ms") is not None else 5.0)
                        )))
                        deadline = time.time() + to_s
                        hit = None
                        while True:
                            img, _ = _capture_window_pil(eff_hwnd)
                            eff_reg = _resolve_ocr_step_region(raw_reg, img.size, st_shot, parsed_ref_size)
                            items = cu_helpers.ocr_image_pil(img, region=eff_reg, query=str(query_txt), exact=exact_match)
                            if items:
                                hit = items[0]
                                break
                            if time.time() >= deadline:
                                raise RuntimeError(f"OCR text {query_txt!r} not found in HWND {eff_hwnd} within {to_s}s")
                            _sleep(0.25)
                        log.append(f"{idx}. wait_ocr ok: {hit['text']!r} @({hit['cx']},{hit['cy']})")
                        err_log.append(f"{idx}. wait_ocr ok @({hit['cx']},{hit['cy']})")
                        _log_action("desktop_batch:wait_ocr", {"hwnd": eff_hwnd, "query": query_txt}, True)
                    else:
                        img, _ = _capture_window_pil(eff_hwnd)
                        eff_reg = _resolve_ocr_step_region(raw_reg, img.size, st_shot, parsed_ref_size)
                        items = cu_helpers.ocr_image_pil(img, region=eff_reg, query=str(query_txt), exact=exact_match)
                        if not items:
                            raise RuntimeError(f"OCR text {query_txt!r} not found in HWND {eff_hwnd}")
                        hit_idx = int(raw_step.get("index", 0))
                        if not (0 <= hit_idx < len(items)):
                            raise RuntimeError(f"OCR match index {hit_idx} out of range (found {len(items)})")
                        hit = items[hit_idx]
                        live = _live_window_bounds(eff_hwnd)
                        if live is None:
                            raise RuntimeError(f"Window HWND {eff_hwnd} has no live bounds for click_ocr")
                        live_l, live_t, live_w, live_h = live
                        img_w, img_h = img.size
                        if img_w == live_w and img_h == live_h:
                            sx = live_l + int(hit["cx"])
                            sy = live_t + int(hit["cy"])
                        else:
                            sx = live_l + int(round(float(hit["cx"]) * live_w / max(1, img_w)))
                            sy = live_t + int(round(float(hit["cy"]) * live_h / max(1, img_h)))
                        ensure_foreground(eff_hwnd)
                        res = click_at(sx, sy, raw_step.get("button", "left"),
                                       _as_bool(raw_step.get("double"), False), int(raw_step.get("clicks", 1)))
                        log.append(f"{idx}. click_ocr ok: {hit['text']!r} -> ({sx},{sy})")
                        err_log.append(f"{idx}. click_ocr ok -> ({sx},{sy})")
                        _log_action("desktop_batch:click_ocr", {"hwnd": eff_hwnd, "query": query_txt, "x": sx, "y": sy}, True)
                    cur_hwnd = eff_hwnd
                    continue

                mapped = _BATCH_ACTION_MAP.get(act)
                if not mapped:
                    raise ValueError(f"Unsupported desktop_batch action {act!r}")

                sub_args = _build_db_mapped_sub_args(
                    raw_step, mapped,
                    st_hwnd=st_hwnd, st_shot=st_shot, st_force=st_force,
                    parsed_ref_size=parsed_ref_size, scale_coords=True,
                )

                _prevalidate_tool_call(mapped, sub_args)
                _guard(mapped, sub_args)
                mstep = None
                if _MACRO["rec"] is not None and not _MACRO["playing"]:
                    try:
                        mstep = _macro_capture(mapped, sub_args)
                    except Exception:
                        mstep = None
                res = _dispatch(mapped, sub_args)
                if mstep is not None and _MACRO["rec"] is not None:
                    _macro_after(mstep, mapped, res)
                    _MACRO["rec"]["steps"].append(mstep)
                if st_hwnd:
                    cur_hwnd = st_hwnd
                txt = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, default=str)
                first_line = txt.splitlines()[0][:140] if txt else "ok"
                log.append(f"{idx}. {act} ok: {first_line}")
                err_log.append(f"{idx}. {act} ok")
                _log_action(f"desktop_batch:{mapped}", sub_args, True)
            except Exception as exc:
                if isinstance(exc, AbortedError):
                    _release_held_keys()
                else:
                    _release_vks([v for v in _HELD_VKS if v not in batch_pre_held])
                done_txt = ("\nCompleted before failure:\n" + "\n".join(err_log)) if err_log else ""
                safe_db_err = _scrub_note_secrets(raw_step, f"{type(exc).__name__}: {exc}", keep_exc_prefix=True)
                raise RuntimeError(f"Step {idx}/{len(steps)} ({act}) failed: {safe_db_err}{done_txt}") from exc

            if idx < len(steps) and step_delay_s > 0:
                next_act = str((steps[idx] or {}).get("action") or "").strip().lower()
                if act != "wait" and next_act != "wait":
                    _sleep(step_delay_s)

        summary = f"desktop_batch: {len(steps)}/{len(steps)} steps ok\n" + "\n".join(log)
        if capture_after and not last_was_capture:
            target_h = cur_hwnd or (_LAST_TARGET.get("hwnd") or 0) or int(u32.GetForegroundWindow() or 0)
            return _capture_after_blocks(target_h, summary, delay_ms=int(step_delay_ms),
                                         include_grid=bool(include_grid), grid_step=int(grid_step), max_dim=int(max_dim),
                                         ocr_after=bool(ocr_after), ocr_region=ocr_region, ocr_query=ocr_query)
        if last_img_blocks is not None:
            out = [b for b in last_img_blocks if b.get("type") != "text"]
            note = "\n".join(b.get("text", "") for b in last_img_blocks if b.get("type") == "text")
            out.append({"type": "text", "text": f"{summary}\n{note}".strip()})
            return out
        return summary
    except BaseException as exc:
        if isinstance(exc, (AbortedError, KeyboardInterrupt)):
            _release_held_keys()
        else:
            _release_vks([v for v in _HELD_VKS if v not in batch_pre_held])
        raise


def handle_tool_call(name: str, args: dict) -> dict:
    args = args or {}
    if not _IS_WINDOWS:
        if name not in _TOOL_NAMES:
            return {"isError": True, "content": [{"type": "text", "text": f"Unknown tool: {name}"}]}
        if name != "wait":
            return {"isError": True, "content": [{"type": "text", "text": f"RuntimeError: Tool '{name}' requires Windows (Win32 API is unavailable on {sys.platform})."}]}
    try:
        _prevalidate_tool_call(name, args)
        enter_after = _as_bool(args.get("enter"), False) if name == "type_text" else False
        cap_after = _as_bool(args.get("capture_after"), False) if name in CAPTURE_AFTER_TOOLS else False
        cap_grid = _as_bool(args.get("include_grid"), True) if name in CAPTURE_AFTER_TOOLS else True
        cap_ocr = _as_bool(args.get("ocr_after"), False) if name in CAPTURE_AFTER_TOOLS else False
        _guard(name, args)
        watch = name in CHANGE_REPORT_TOOLS or (name == "type_text" and enter_after)
        before = _window_snapshot() if watch else None
        step = None
        if _MACRO["rec"] is not None and not _MACRO["playing"]:
            try:
                step = _macro_capture(name, args)
            except Exception as exc:  # recording must never break the action itself
                _log_action("macro", {"capture": name}, False, f"{type(exc).__name__}: {exc}")
        res = _dispatch(name, args)
        if step is not None and _MACRO["rec"] is not None:
            _macro_after(step, name, res)
            _MACRO["rec"]["steps"].append(step)
        if before is not None and isinstance(res, str):
            res += _describe_change(before)
        if name in CAPTURE_AFTER_TOOLS and cap_after:
            action_text = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, default=str)
            cap_hwnd = _resolve_capture_hwnd(name, args)
            res = _capture_after_blocks(
                cap_hwnd, action_text,
                delay_ms=int(args.get("delay_ms", 350)),
                include_grid=cap_grid,
                grid_step=int(args.get("grid_step", 0)),
                max_dim=int(args.get("max_dim", 1280)),
                ocr_after=cap_ocr,
                ocr_region=args.get("ocr_region"),
                ocr_query=args.get("ocr_query"),
            )
        _log_action(name, args, True)
        if isinstance(res, list) and res and isinstance(res[0], dict) and "type" in res[0]:
            return {"content": res}
        text = res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, indent=2, default=str)
        return {"content": [{"type": "text", "text": text}]}
    except KeyError as exc:
        if exc.args and exc.args[0] == name:
            return {"isError": True, "content": [{"type": "text", "text": f"Unknown tool: {name}"}]}
        _log_action(name, args, False, f"missing argument {exc}")
        safe_ke = _scrub_note_secrets(args, f"Missing argument: {exc}", keep_exc_prefix=True)
        return {"isError": True, "content": [{"type": "text", "text": safe_ke}]}
    except Exception as exc:
        raw_err = f"{type(exc).__name__}: {exc}"
        _log_action(name, args, False, raw_err)
        safe_err = _scrub_note_secrets(args, raw_err, keep_exc_prefix=True)
        return {"isError": True, "content": [{"type": "text", "text": safe_err}]}


# ---------------------------------------------------------------- MCP stdio loop
def _write(obj: dict) -> None:
    data = json.dumps(obj, ensure_ascii=False)
    try:
        data.encode("utf-8")
    except UnicodeEncodeError:  # lone surrogates (truncated emoji in titles / page text): send them escaped
        data = json.dumps(obj, ensure_ascii=True)
    sys.stdout.write(data + "\n")
    sys.stdout.flush()


def _error(msg_id, code: int, message: str) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def _clear_stale_abort(max_age_s: float = 120.0) -> None:
    """A new MCP process means a new agent session: an old ESC flag left in %TEMP% would otherwise make
    every input tool fail with 'Aborted by user'. A fresh flag (user just pressed ESC) is kept."""
    try:
        if time.time() - os.path.getmtime(ABORT_FLAG_FILE) > max_age_s:
            os.remove(ABORT_FLAG_FILE)
    except OSError:
        pass


def _handle_message(msg: dict) -> None:
    method, msg_id = msg.get("method"), msg.get("id")
    is_notification = "id" not in msg
    params = msg.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        if not is_notification:
            _error(msg_id, -32602, "Invalid params: 'params' must be an object")
        return

    if method == "initialize":
        client_ver = params.get("protocolVersion") or "2024-11-05"
        _write({"jsonrpc": "2.0", "id": msg_id, "result": {
            "protocolVersion": client_ver, "capabilities": {"tools": {}},
            "serverInfo": {"name": "agy-cpt-use-mcp.sou", "version": SERVER_VERSION},
            "instructions": SERVER_INSTRUCTIONS}})
    elif method == "ping":
        _write({"jsonrpc": "2.0", "id": msg_id, "result": {}})
    elif method == "tools/list":
        _write({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        name, args = params.get("name", ""), params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(name, str) or not isinstance(args, dict):
            _error(msg_id, -32602, "Invalid params: 'name' must be a string and 'arguments' an object")
            return
        res = handle_tool_call(name, args)
        _write({"jsonrpc": "2.0", "id": msg_id, "result": res})
    elif is_notification:
        return  # notifications/initialized, notifications/cancelled, ...: no reply allowed
    else:
        _error(msg_id, -32601, f"Method not found: {method}")


def _shutdown() -> None:
    if _IS_WINDOWS:
        _release_held_keys()
    if OVERLAY_PROC is not None:  # only our own overlay: another session's overlay is not ours to close
        try:
            stop_overlay()
        except Exception:
            pass


def main() -> None:
    if any(a in ("--version", "-V", "--about") for a in sys.argv[1:]):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(
            f"agy-cpt-use-mcp.sou v{SERVER_VERSION}\n"
            "32 MCP Tools · Windows UIA CacheRequest · ~20ms WinRT OCR · Agy Chrome Bridge MV3\n"
            "Crafted by Sou (@athsou) · https://sou.io.vn\n"
            "https://github.com/athsou/agy-cpt-use-mcp.sou"
        )
        return
    # errors='replace': a stray invalid byte must not end the read loop
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8")
    _clear_stale_abort()
    _clean_old_shot_files()
    atexit.register(_shutdown)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            _error(None, -32700, "Parse error")
            continue
        if not isinstance(msg, dict):
            _error(None, -32600, "Invalid Request")
            continue
        try:
            _handle_message(msg)
        except Exception as exc:  # one bad message must never end the session
            try:
                if "id" in msg:
                    _error(msg.get("id"), -32603, f"Internal error: {type(exc).__name__}: {exc}")
            except Exception:
                pass


if __name__ == "__main__":
    main()
