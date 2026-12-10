#!/usr/bin/env python3
"""Native messaging host "agy.chrome.bridge" (started by Chrome/Edge when the Agy Chrome Bridge extension loads).

Relays requests between local agy-computer-use MCP processes and the extension:
  MCP client --TCP 127.0.0.1 (token, one JSON object per line)--> this host --native messaging--> extension
Writes port/token to ~/.gemini/auto_cache/chrome_bridge_<pid>.json (and chrome_bridge.json for default clients).
"""
import ctypes
import itertools
import json
import msvcrt
import os
import secrets
import socket
import struct
import sys
import threading
from pathlib import Path

CACHE_DIR = Path.home() / ".gemini" / "auto_cache"
INFO = CACHE_DIR / "chrome_bridge.json"
PID_INFO = CACHE_DIR / f"chrome_bridge_{os.getpid()}.json"
TOKEN = secrets.token_hex(24)
_out_lock = threading.Lock()
_pending = {}          # global id -> (client file, client id)
_pending_lock = threading.Lock()
_seq = itertools.count(1)

msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)


def to_extension(msg: dict) -> None:
    data = json.dumps(msg).encode("utf-8")
    with _out_lock:
        sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
        sys.stdout.buffer.flush()


def from_extension() -> None:
    """Route the extension's replies back to the client that asked; exit when browser closes the port."""
    stdin = sys.stdin.buffer
    while True:
        head = stdin.read(4)
        if len(head) < 4:
            break
        body = stdin.read(struct.unpack("<I", head)[0])
        try:
            msg = json.loads(body)
        except ValueError:
            continue
        with _pending_lock:
            target = _pending.pop(msg.get("id"), None)
        if target:
            wfile, cid = target
            msg["id"] = cid
            try:
                wfile.write((json.dumps(msg) + "\n").encode("utf-8"))
                wfile.flush()
            except OSError:
                pass
    cleanup()
    os._exit(0)


def serve_client(conn: socket.socket) -> None:
    rfile, wfile = conn.makefile("rb"), conn.makefile("wb")
    try:
        hello = json.loads(rfile.readline() or b"{}")
        if hello.get("token") != TOKEN:
            return
        wfile.write(b'{"ok": true}\n')
        wfile.flush()
        for line in rfile:
            try:
                req = json.loads(line)
            except ValueError:
                continue
            gid = next(_seq)
            with _pending_lock:
                _pending[gid] = (wfile, req.get("id"))
            req["id"] = gid
            to_extension(req)
    except (OSError, ValueError):
        pass
    finally:
        conn.close()


def cleanup() -> None:
    for p in (PID_INFO, INFO):
        try:
            if p == PID_INFO or json.loads(p.read_text(encoding="utf-8")).get("pid") == os.getpid():
                p.unlink()
        except (OSError, ValueError):
            pass


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
    finally:
        k32.CloseHandle(h)


def _parent_pid(pid: int) -> int:
    if not isinstance(pid, int) or pid <= 0:
        return 0
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap in (0, -1, ctypes.c_void_p(-1).value):
        return 0
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if pe.th32ProcessID == pid:
                    return int(pe.th32ParentProcessID)
                if not k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
        return 0
    finally:
        k32.CloseHandle(snap)


def _proc_image_name(pid: int) -> str:
    if not isinstance(pid, int) or pid <= 0:
        return ""
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        sz = wintypes.DWORD(520)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        k32.CloseHandle(h)


def _parent_browser_name(ppid: int) -> str:
    """Walk past wrapper cmd.exe/conhost.exe to identify the real chrome.exe/msedge.exe parent."""
    cur = ppid
    first = ""
    for _ in range(4):
        name = _proc_image_name(cur)
        if not name:
            break
        if not first:
            first = name
        if name not in ("cmd.exe", "conhost.exe", "powershell.exe", "pwsh.exe"):
            return name
        nxt = _parent_pid(cur)
        if not nxt or nxt == cur:
            break
        cur = nxt
    return first


def _prune_dead_pid_files() -> None:
    for p in CACHE_DIR.glob("chrome_bridge_*.json"):
        if p == PID_INFO:
            continue
        try:
            pid = json.loads(p.read_text(encoding="utf-8")).get("pid")
            if not _pid_alive(int(pid or 0)):
                p.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError):
            pass


def main() -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _prune_dead_pid_files()
    ppid = os.getppid()
    payload = json.dumps({
        "port": srv.getsockname()[1],
        "token": TOKEN,
        "pid": os.getpid(),
        "ppid": ppid,
        "browser": _parent_browser_name(ppid),
    })
    PID_INFO.write_text(payload, encoding="utf-8")
    INFO.write_text(payload, encoding="utf-8")
    threading.Thread(target=from_extension, daemon=True).start()
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=serve_client, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
