#!/usr/bin/env python3
"""
Antigravity Active Computer-Use Screen Overlay & Safety Guard.

Codex-inspired minimal UI:
- Thin translucent cool indigo-blue screen perimeter hairline + soft inward ambient glow.
- Centered frosted-slate floating capsule pill with smooth 4x-supersampled curves,
  animated orbital progress indicator, crisp text, and ESC keycap badge.
- Pure Win32 per-pixel alpha layered window (UpdateLayeredWindow / Indirect):
  zero focus steal (WS_EX_NOACTIVATE), full click-through (WS_EX_TRANSPARENT),
  zero Tkinter 1-bit jagged edges.
- Global ESC monitor (respects synthetic ESC marker) & parent-PID watchdog.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import math
import os
import sys
import time

_PIL_MODS = None


def _pil():
    global _PIL_MODS
    if _PIL_MODS is None:
        from PIL import Image, ImageDraw, ImageFilter, ImageFont
        _PIL_MODS = (Image, ImageDraw, ImageFilter, ImageFont)
    return _PIL_MODS

u32 = ctypes.WinDLL("user32", use_last_error=True)
g32 = ctypes.WinDLL("gdi32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
except Exception:
    shcore = None

# Per-monitor DPI awareness so coordinates and fonts stay sharp at 125%/150%/200%.
try:
    u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        u32.SetProcessDPIAware()
    except Exception:
        pass

def _session_paths(session_id: str | None) -> tuple[str, str, str]:
    sid = "".join(ch for ch in (session_id or os.environ.get("AGY_CU_SESSION_ID", "")) if ch.isalnum() or ch in "-_")[:24]
    sfx = f"_{sid}" if sid else ""
    temp = os.environ.get("TEMP", ".")
    return (
        f"AGY_Computer_Use_Overlay{sfx}",
        os.path.join(temp, f"agy_computer_use_abort{sfx}.flag"),
        os.path.join(temp, f"agy_computer_use_synth_esc{sfx}.ts"),
    )


OVERLAY_TITLE, ABORT_FLAG_FILE, SYNTH_ESC_FILE = _session_paths(None)

# Win32 window constants
WS_POPUP = 0x80000000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SW_SHOWNOACTIVATE = 4

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_TIMER = 0x0113

TIMER_ESC = 1
TIMER_ANIM = 2
TIMER_PARENT = 3
TIMER_TIMEOUT = 4

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0

SM_CXSCREEN = 0
SM_CYSCREEN = 1

# Win32 ctypes structures & prototypes (64-bit safe)
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class UPDATELAYEREDWINDOWINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hdcDst", wintypes.HDC),
        ("pptDst", ctypes.POINTER(wintypes.POINT)),
        ("psize", ctypes.POINTER(wintypes.SIZE)),
        ("hdcSrc", wintypes.HDC),
        ("pptSrc", ctypes.POINTER(wintypes.POINT)),
        ("crKey", wintypes.COLORREF),
        ("pblend", ctypes.POINTER(BLENDFUNCTION)),
        ("dwFlags", wintypes.DWORD),
        ("prcDirty", ctypes.POINTER(wintypes.RECT)),
    ]


def _setup_win32_types() -> None:
    u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u32.DefWindowProcW.restype = LRESULT
    u32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    u32.RegisterClassExW.restype = wintypes.ATOM
    u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    u32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    u32.CreateWindowExW.restype = wintypes.HWND
    u32.DestroyWindow.argtypes = [wintypes.HWND]
    u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.IsWindow.argtypes = [wintypes.HWND]
    u32.IsWindow.restype = wintypes.BOOL
    u32.IsIconic.argtypes = [wintypes.HWND]
    u32.IsIconic.restype = wintypes.BOOL
    u32.GetForegroundWindow.restype = wintypes.HWND
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowRect.restype = wintypes.BOOL
    u32.SetTimer.argtypes = [wintypes.HWND, wintypes.WPARAM, wintypes.UINT, ctypes.c_void_p]
    u32.KillTimer.argtypes = [wintypes.HWND, wintypes.WPARAM]
    u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u32.PostQuitMessage.argtypes = [ctypes.c_int]
    u32.GetDC.argtypes = [wintypes.HWND]
    u32.GetDC.restype = wintypes.HDC
    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    u32.MonitorFromWindow.restype = wintypes.HANDLE
    u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    u32.MonitorFromPoint.restype = wintypes.HANDLE
    u32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    u32.GetMonitorInfoW.restype = wintypes.BOOL
    if shcore is not None:
        shcore.GetDpiForMonitor.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        shcore.GetDpiForMonitor.restype = ctypes.c_long
    u32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
        wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
        ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
    ]
    u32.UpdateLayeredWindowIndirect.argtypes = [wintypes.HWND, ctypes.POINTER(UPDATELAYEREDWINDOWINFO)]

    g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g32.CreateCompatibleDC.restype = wintypes.HDC
    g32.DeleteDC.argtypes = [wintypes.HDC]
    g32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    g32.CreateDIBSection.restype = wintypes.HBITMAP
    g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g32.SelectObject.restype = wintypes.HGDIOBJ
    g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]

    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k32.GetModuleHandleW.restype = wintypes.HINSTANCE
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]


_setup_win32_types()


def _synthetic_esc_recent() -> bool:
    try:
        return (time.time() - os.path.getmtime(SYNTH_ESC_FILE)) < 0.5
    except OSError:
        return False


def is_esc_pressed() -> bool:
    if _synthetic_esc_recent():
        return False
    return bool(u32.GetAsyncKeyState(0x1B) & 0x8000)


def _process_alive(pid: int) -> bool:
    h = k32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not h:
        return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER = process gone
    try:
        return k32.WaitForSingleObject(h, 0) == 0x00000102  # WAIT_TIMEOUT = still running
    finally:
        k32.CloseHandle(h)


def _load_font(size_px: int, semibold: bool = False) -> ImageFont.FreeTypeFont:
    _, _, _, ImageFont = _pil()
    fonts_dir = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    candidates = ["seguisb.ttf", "segoeuib.ttf", "segoeui.ttf"] if semibold else ["segoeui.ttf", "seguisb.ttf"]
    for name in candidates:
        path = os.path.join(fonts_dir, name)
        if os.path.exists(path):
            return ImageFont.truetype(path, size_px)
    return ImageFont.load_default()


def _lerp_color(c1: tuple[int, ...], c2: tuple[int, ...], t: float) -> tuple[int, ...]:
    t = max(0.0, min(1.0, t))
    return tuple(round(a + (b - a) * t) for a, b in zip(c1, c2))


def _truncate_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    ellipsis = "..."
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(text[:mid] + ellipsis, font=font) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (text[:lo].rstrip() + ellipsis) if lo > 0 else ellipsis


def _build_edge_frame(width: int, height: int, scale: float) -> Image.Image:
    """Build a whisper-thin perimeter hairline + velvety inward ambient edge glow."""
    Image, ImageDraw, _, _ = _pil()
    # Cool Codex-inspired gradient color map (soft sky-blue -> periwinkle indigo -> sky-blue)
    stops = [(86, 156, 255), (124, 140, 255), (84, 178, 255)]
    gw, gh = 32, 16
    grad = Image.new("RGB", (gw, gh))
    gpx = grad.load()
    for x in range(gw):
        u = x / max(1, gw - 1)
        rgb = _lerp_color(stops[0], stops[1], u * 2) if u < 0.5 else _lerp_color(stops[1], stops[2], (u - 0.5) * 2)
        for y in range(gh):
            # Subtle vertical warm-to-cool shift for depth
            row_rgb = _lerp_color(rgb, (112, 148, 255), (y / max(1, gh - 1)) * 0.25)
            gpx[x, y] = row_rgb
    color_layer = grad.resize((width, height), Image.Resampling.BILINEAR)

    alpha = Image.new("L", (width, height), 0)
    adraw = ImageDraw.Draw(alpha)

    glow_depth = max(7, round(7.5 * scale))
    corner_r = max(8, round(10 * scale))
    hairline_w = max(2, round(1.3 * scale))

    # Draw inward soft glow from inner rings outward so outer hairline overwrites cleanly.
    for inset in range(glow_depth, hairline_w - 1, -1):
        t = (inset - hairline_w + 1) / max(1, glow_depth - hairline_w + 1)
        a = round(24 * ((1.0 - t) ** 2.4))
        if a <= 0:
            continue
        r = max(2, round(corner_r * (0.4 + 0.6 * t)))
        adraw.rounded_rectangle(
            [inset, inset, width - 1 - inset, height - 1 - inset],
            radius=r,
            outline=a,
            width=2,
        )

    # Crisp thin outer hairline hugging screen edges (subtle 44% alpha, never harsh neon)
    adraw.rectangle([0, 0, width - 1, height - 1], outline=112, width=hairline_w)

    color_layer.putalpha(alpha)
    return color_layer


def _render_capsule_patch(width: int, height: int, scale: float, keycap_rect: tuple[int, int, int, int]) -> tuple[Image.Image, int, int]:
    """Render supersampled frosted-slate pill + soft Gaussian drop shadow."""
    Image, ImageDraw, ImageFilter, _ = _pil()
    ss = 4
    pad = round(12 * scale)
    blur_r = round(5.5 * scale)
    shadow_dy = round(2.5 * scale)
    patch_w = width + 2 * pad
    patch_h = height + 2 * pad

    # 1. Soft drop shadow layer
    shadow = Image.new("RGBA", (patch_w, patch_h), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        [pad, pad + shadow_dy, pad + width - 1, pad + height - 1 + shadow_dy],
        radius=height // 2,
        fill=(6, 8, 15, 92),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(blur_r))

    # 2. High-res 4x capsule surface for razor-smooth curves & border (use "RGBA" compose mode so inner shapes never punch transparent holes)
    hi = Image.new("RGBA", (patch_w * ss, patch_h * ss), (0, 0, 0, 0))
    hdraw = ImageDraw.Draw(hi, "RGBA")
    px0, py0 = pad * ss, pad * ss
    px1, py1 = (pad + width) * ss - 1, (pad + height) * ss - 1
    rad = (height * ss) // 2

    # Dark Codex charcoal glass body + delicate perimeter rim
    hdraw.rounded_rectangle(
        [px0, py0, px1, py1],
        radius=rad,
        fill=(22, 24, 31, 238),
        outline=(118, 144, 232, 92),
        width=max(2, round(1.0 * scale * ss)),
    )

    # Keycap surface composited cleanly over capsule body
    kx0, ky0, kx1, ky1 = keycap_rect
    hdraw.rounded_rectangle(
        [(pad + kx0) * ss, (pad + ky0) * ss, (pad + kx1) * ss, (pad + ky1) * ss],
        radius=round(5 * scale * ss),
        fill=(42, 46, 58, 245),
        outline=(78, 86, 108, 230),
        width=max(2, round(1.0 * scale * ss)),
    )

    pill_1x = hi.resize((patch_w, patch_h), Image.Resampling.LANCZOS)
    return Image.alpha_composite(shadow, pill_1x), pad, patch_w


def _compose_pill_patch(title_text: str, screen_w: int, scale: float) -> tuple[Image.Image, dict]:
    """Measure typography cleanly and build the floating capsule + geometry metrics."""
    Image, ImageDraw, _, _ = _pil()
    pill_h = round(34 * scale)
    pad_l = round(12 * scale)
    pad_r = round(13 * scale)
    spin_box = round(20 * scale)
    gap_spin = round(8 * scale)
    gap_div_l = round(12 * scale)
    gap_div_r = round(10 * scale)
    gap_esc_lbl = round(6 * scale)

    font_title = _load_font(round(13.5 * scale), semibold=True)
    font_key = _load_font(round(10.5 * scale), semibold=True)
    font_hint = _load_font(round(12.0 * scale), semibold=False)

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    key_txt = "ESC"
    hint_txt = "Dừng"
    brand_txt = "· .sou"

    # Measure keycap, hint & subtle .sou brand tag widths
    k_w = round(probe.textlength(key_txt, font=font_key))
    keycap_w = k_w + round(12 * scale)
    keycap_h = round(19 * scale)
    hint_w = round(probe.textlength(hint_txt, font=font_hint))
    gap_brand = round(7 * scale)
    brand_w = round(probe.textlength(brand_txt, font=font_key))

    fixed_chrome = (
        pad_l + spin_box + gap_spin + gap_div_l + 1 + gap_div_r
        + keycap_w + gap_esc_lbl + hint_w + gap_brand + brand_w + pad_r
    )
    max_title_w = max(round(140 * scale), round(screen_w * 0.50) - fixed_chrome)
    display_title = _truncate_text(probe, title_text or "Gemini đang thao tác trên máy tính của bạn", font_title, max_title_w)
    title_w = round(probe.textlength(display_title, font=font_title))

    pill_w = fixed_chrome + title_w

    # Horizontal coordinates relative to pill left edge
    spin_x = pad_l
    title_x = spin_x + spin_box + gap_spin
    div_x = title_x + title_w + gap_div_l
    kx0 = div_x + 1 + gap_div_r
    ky0 = (pill_h - keycap_h) // 2
    kx1 = kx0 + keycap_w
    ky1 = ky0 + keycap_h
    hint_x = kx1 + gap_esc_lbl
    brand_x = hint_x + hint_w + gap_brand

    patch, pad, _ = _render_capsule_patch(pill_w, pill_h, scale, (kx0, ky0, kx1, ky1))
    draw = ImageDraw.Draw(patch, "RGBA")

    # Vertical optical centering based on Latin + Vietnamese cap/ascender bounds
    def _draw_centered(x: float, text: str, font: ImageFont.FreeTypeFont, color: tuple[int, ...], center_x: bool = False) -> None:
        ref = draw.textbbox((0, 0), "Đg", font=font)
        cy = pad + pill_h / 2.0 - (ref[1] + ref[3]) / 2.0
        if center_x:
            tb = draw.textbbox((0, 0), text, font=font)
            x = x - (tb[0] + tb[2]) / 2.0
        draw.text((x, cy), text, font=font, fill=color)

    # Hairline vertical divider
    div_pad_y = round(9 * scale)
    draw.line(
        [(pad + div_x, pad + div_pad_y), (pad + div_x, pad + pill_h - div_pad_y)],
        fill=(255, 255, 255, 32),
        width=max(1, round(scale * 0.8)),
    )

    _draw_centered(pad + title_x, display_title, font_title, (244, 244, 246, 248))
    _draw_centered(pad + (kx0 + kx1) / 2.0, key_txt, font_key, (236, 240, 248, 246), center_x=True)
    _draw_centered(pad + hint_x, hint_txt, font_hint, (180, 184, 196, 240))
    _draw_centered(pad + brand_x, brand_txt, font_key, (92, 225, 230, 225))

    # Screen placement for pill + patch
    pill_screen_x = (screen_w - pill_w) // 2
    pill_screen_y = round(14 * scale)
    patch_screen_x = pill_screen_x - pad
    patch_screen_y = pill_screen_y - pad

    spin_box_pad = spin_box + round(4 * scale)
    spin_in_patch_x = pad + spin_x - round(2 * scale)
    spin_in_patch_y = pad + (pill_h - spin_box_pad) // 2

    metrics = {
        "patch_x": patch_screen_x,
        "patch_y": patch_screen_y,
        "spin_patch_rect": (
            spin_in_patch_x,
            spin_in_patch_y,
            spin_in_patch_x + spin_box_pad,
            spin_in_patch_y + spin_box_pad,
        ),
        "spin_screen_rect": (
            patch_screen_x + spin_in_patch_x,
            patch_screen_y + spin_in_patch_y,
            patch_screen_x + spin_in_patch_x + spin_box_pad,
            patch_screen_y + spin_in_patch_y + spin_box_pad,
        ),
        "spin_size": spin_box_pad,
    }
    return patch, metrics


def _build_spinner_frame(base_crop: Image.Image, size: int, scale: float, idx: int, count: int = 24) -> bytes:
    """Pre-bake a single 4x-supersampled orbital ring + breathing center core frame as premultiplied BGRa bytes."""
    Image, ImageDraw, _, _ = _pil()
    ss = 4
    hi_size = size * ss
    cx = cy = hi_size / 2.0
    ring_r = 6.8 * scale * ss
    ring_w = max(2, round(1.55 * scale * ss))

    phase = idx / count
    angle_start = phase * 360.0 - 90.0
    arc_span = 140.0
    pulse = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)

    hi = Image.new("RGBA", (hi_size, hi_size), (0, 0, 0, 0))
    hdraw = ImageDraw.Draw(hi, "RGBA")

    # Faint circular track
    hdraw.ellipse(
        [cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r],
        outline=(148, 163, 184, 42),
        width=max(2, round(1.2 * scale * ss)),
    )

    # Smooth rotating arc with rounded endcaps
    arc_box = [cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r]
    arc_col = (126, 166, 255, 225)
    hdraw.arc(arc_box, start=angle_start, end=angle_start + arc_span, fill=arc_col, width=ring_w)
    cap_r = ring_w / 2.0
    for deg in (angle_start, angle_start + arc_span):
        rad = math.radians(deg)
        ex = cx + ring_r * math.cos(rad)
        ey = cy + ring_r * math.sin(rad)
        hdraw.ellipse([ex - cap_r, ey - cap_r, ex + cap_r, ey + cap_r], fill=arc_col)

    # Breathing inner core + soft aura
    aura_r = (3.8 + 0.8 * pulse) * scale * ss
    hdraw.ellipse(
        [cx - aura_r, cy - aura_r, cx + aura_r, cy + aura_r],
        fill=(96, 165, 250, round(36 + 34 * pulse)),
    )
    dot_r = (2.3 + 0.35 * pulse) * scale * ss
    dot_col = _lerp_color((96, 165, 250, 240), (165, 180, 252, 255), pulse)
    hdraw.ellipse([cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r], fill=dot_col)

    fg = hi.resize((size, size), Image.Resampling.LANCZOS)
    composed = Image.alpha_composite(base_crop, fg)
    return composed.convert("RGBa").tobytes("raw", "BGRa")


def _build_spinner_frames(base_crop: Image.Image, size: int, scale: float, count: int = 24) -> list[bytes]:
    """Pre-bake 4x-supersampled orbital ring + breathing center core frames as premultiplied BGRa bytes."""
    return [_build_spinner_frame(base_crop, size, scale, idx, count) for idx in range(count)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def _monitor_rect_and_dpi(target_hwnd: int | None) -> tuple[int, int, int, int, int]:
    """Return (left, top, width, height, dpi) for target_hwnd's monitor (graceful fallback for minimized/offscreen -> foreground -> primary)."""
    hmon = None
    try:
        candidates: list[int] = []
        if target_hwnd:
            candidates.append(int(target_hwnd))
        fg = int(u32.GetForegroundWindow() or 0)
        if fg and fg not in candidates:
            candidates.append(fg)

        for hw in candidates:
            if not hw or not u32.IsWindow(hw) or u32.IsIconic(hw):
                continue
            rc = wintypes.RECT()
            if u32.GetWindowRect(hw, ctypes.byref(rc)):
                if rc.right <= rc.left or rc.bottom <= rc.top:
                    continue
                if rc.left <= -30000 and rc.top <= -30000:
                    continue
            hmon = u32.MonitorFromWindow(hw, 0)  # MONITOR_DEFAULTTONULL: only if intersecting a real monitor
            if hmon:
                break

        if not hmon:
            for hw in candidates:
                if hw and u32.IsWindow(hw) and not u32.IsIconic(hw):
                    hmon = u32.MonitorFromWindow(hw, 2)  # MONITOR_DEFAULTTONEAREST
                    if hmon:
                        break
        if not hmon:
            hmon = u32.MonitorFromPoint(wintypes.POINT(0, 0), 1)  # MONITOR_DEFAULTTOPRIMARY
    except Exception:
        hmon = None
    if hmon:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            dpi = 96
            if shcore is not None:
                dx, dy = ctypes.c_uint(), ctypes.c_uint()
                try:
                    if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value:
                        dpi = int(dx.value)
                except Exception:
                    pass
            return r.left, r.top, max(1, r.right - r.left), max(1, r.bottom - r.top), dpi
    dpi = int(u32.GetDpiForSystem()) if hasattr(u32, "GetDpiForSystem") else 96
    return 0, 0, int(u32.GetSystemMetrics(SM_CXSCREEN)), int(u32.GetSystemMetrics(SM_CYSCREEN)), dpi


class ScreenOverlay:
    """Click-through, non-activating Win32 layered overlay with soft glass HUD (monitor & DPI aware)."""

    def __init__(self, title_text: str = "Antigravity đang thao tác trên máy tính của bạn",
                 parent_pid: int | None = None, target_hwnd: int | None = None):
        self.parent_pid = parent_pid
        self.title_text = title_text
        self.running = True
        self.frame_idx = 0
        self.hwnd = None
        self.mem_dc = None
        self.hbmp = None
        self.old_bmp = None
        self.bits_ptr = 0
        self.screen_dc = None

        self.mx, self.my, self.width, self.height, dpi = _monitor_rect_and_dpi(target_hwnd)
        scale = max(1.0, dpi / 96.0)
        self._scale = scale
        self._spin_count = 24
        self._spin_crop = None
        self.spin_frames: list[bytes | None] = [None] * self._spin_count

        # Clear any stale abort flag cleanly upon starting a new overlay session
        if os.path.exists(ABORT_FLAG_FILE):
            try:
                os.remove(ABORT_FLAG_FILE)
            except OSError:
                pass

        # Register & create the non-activating layered window immediately so FindWindowW sees HWND in <50ms,
        # then render edge + pill + frame 0 (deferring frames 1..23 until after ShowWindow).
        self._init_layered_window()
        try:
            canvas = _build_edge_frame(self.width, self.height, scale)
            pill_patch, metrics = _compose_pill_patch(self.title_text, self.width, scale)
            px, py = metrics["patch_x"], metrics["patch_y"]
            canvas.alpha_composite(pill_patch, dest=(px, py))

            self._spin_crop = pill_patch.crop(metrics["spin_patch_rect"])
            self.spin_size = metrics["spin_size"]
            self.spin_rect = metrics["spin_screen_rect"]
            frame0 = _build_spinner_frame(self._spin_crop, self.spin_size, scale, 0, self._spin_count)
            self.spin_frames[0] = frame0

            initial_bgra = canvas.convert("RGBa").tobytes("raw", "BGRa")
            ctypes.memmove(self.bits_ptr, initial_bgra, len(initial_bgra))
            self._blit_spinner_buf(frame0)
            self._push_frame(dirty_rect=None)
            u32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        except Exception:
            self.close()
            self._cleanup_gdi()
            raise

    def _init_layered_window(self) -> None:
        hinst = k32.GetModuleHandleW(None)
        self._class_name = f"AGY_Overlay_Class_{os.getpid()}"
        self._class_registered = False
        self._wndproc = WNDPROC(self._on_message)

        try:
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            if not u32.RegisterClassExW(ctypes.byref(wc)):
                err = ctypes.get_last_error()
                if err != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                    raise ctypes.WinError(err)
            self._class_registered = True

            ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            self.hwnd = u32.CreateWindowExW(
                ex_style, self._class_name, OVERLAY_TITLE, WS_POPUP,
                self.mx, self.my, self.width, self.height, None, None, hinst, None,
            )
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())

            # Allocate top-down 32bpp premultiplied ARGB DIBSection once
            self.screen_dc = u32.GetDC(None)
            if not self.screen_dc:
                raise ctypes.WinError(ctypes.get_last_error())
            self.mem_dc = g32.CreateCompatibleDC(self.screen_dc)
            if not self.mem_dc:
                raise ctypes.WinError(ctypes.get_last_error())
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = self.width
            bmi.bmiHeader.biHeight = -self.height  # top-down scanlines matching Pillow byte order
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB

            raw_ptr = ctypes.c_void_p()
            self.hbmp = g32.CreateDIBSection(self.screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(raw_ptr), None, 0)
            if not self.hbmp or not raw_ptr.value:
                raise ctypes.WinError(ctypes.get_last_error())
            self.bits_ptr = raw_ptr.value
            self.old_bmp = g32.SelectObject(self.mem_dc, self.hbmp)
        except Exception:
            self.close()
            self._cleanup_gdi()
            raise

    def _push_frame(self, dirty_rect: tuple[int, int, int, int] | None) -> None:
        pt_dst = wintypes.POINT(self.mx, self.my)
        sz = wintypes.SIZE(self.width, self.height)
        pt_src = wintypes.POINT(0, 0)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

        if dirty_rect is not None:
            rc = wintypes.RECT(*dirty_rect)
            info = UPDATELAYEREDWINDOWINFO(
                ctypes.sizeof(UPDATELAYEREDWINDOWINFO),
                self.screen_dc,
                ctypes.pointer(pt_dst),
                ctypes.pointer(sz),
                self.mem_dc,
                ctypes.pointer(pt_src),
                0,
                ctypes.pointer(blend),
                ULW_ALPHA,
                ctypes.pointer(rc),
            )
            if u32.UpdateLayeredWindowIndirect(self.hwnd, ctypes.byref(info)):
                return
        u32.UpdateLayeredWindow(
            self.hwnd, self.screen_dc, ctypes.byref(pt_dst), ctypes.byref(sz),
            self.mem_dc, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA,
        )

    def _blit_spinner_buf(self, buf: bytes) -> None:
        x0, y0, _, _ = self.spin_rect
        row_bytes = self.spin_size * 4
        stride = self.width * 4
        for row in range(self.spin_size):
            dst = self.bits_ptr + (y0 + row) * stride + x0 * 4
            src = buf[row * row_bytes : (row + 1) * row_bytes]
            ctypes.memmove(dst, src, row_bytes)

    def _tick_spinner(self) -> None:
        if not self.running or not self.bits_ptr:
            return
        self.frame_idx = (self.frame_idx + 1) % self._spin_count
        buf = self.spin_frames[self.frame_idx]
        if buf is None and self._spin_crop is not None:
            buf = _build_spinner_frame(self._spin_crop, self.spin_size, self._scale, self.frame_idx, self._spin_count)
            self.spin_frames[self.frame_idx] = buf
            if all(f is not None for f in self.spin_frames):
                self._spin_crop = None
        if buf is not None:
            self._blit_spinner_buf(buf)
            self._push_frame(dirty_rect=self.spin_rect)

    def _on_message(self, hwnd: wintypes.HWND, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TIMER:
            if wparam == TIMER_ESC:
                if is_esc_pressed():
                    self.abort()
            elif wparam == TIMER_ANIM:
                self._tick_spinner()
            elif wparam == TIMER_PARENT:
                if self.parent_pid and not _process_alive(self.parent_pid):
                    self.close()  # parent exited cleanly; do not raise ESC abort flag
            elif wparam == TIMER_TIMEOUT:
                self.close()
            return 0
        if msg == WM_CLOSE:
            self.close()
            return 0
        if msg == WM_DESTROY:
            self.running = False
            u32.PostQuitMessage(0)
            return 0
        return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def abort(self) -> None:
        self.running = False
        try:
            with open(ABORT_FLAG_FILE, "w", encoding="utf-8") as f:
                f.write("ABORT")
        except OSError:
            pass
        self.close()

    def close(self) -> None:
        self.running = False
        if self.hwnd:
            for tid in (TIMER_ESC, TIMER_ANIM, TIMER_PARENT, TIMER_TIMEOUT):
                u32.KillTimer(self.hwnd, tid)
            hwnd = self.hwnd
            self.hwnd = None
            u32.DestroyWindow(hwnd)

    def _cleanup_gdi(self) -> None:
        self.bits_ptr = 0
        if self.hwnd:
            self.close()
        if self.mem_dc and self.old_bmp:
            try:
                g32.SelectObject(self.mem_dc, self.old_bmp)
            except Exception:
                pass
            self.old_bmp = None
        if self.hbmp:
            try:
                g32.DeleteObject(self.hbmp)
            except Exception:
                pass
            self.hbmp = None
        if self.mem_dc:
            try:
                g32.DeleteDC(self.mem_dc)
            except Exception:
                pass
            self.mem_dc = None
        if self.screen_dc:
            try:
                u32.ReleaseDC(None, self.screen_dc)
            except Exception:
                pass
            self.screen_dc = None
        if getattr(self, "_class_registered", False) and getattr(self, "_class_name", None):
            try:
                u32.UnregisterClassW(self._class_name, k32.GetModuleHandleW(None))
            except Exception:
                pass
            self._class_registered = False

    def run(self, timeout: float | None = None) -> None:
        try:
            u32.SetTimer(self.hwnd, TIMER_ESC, 50, None)
            u32.SetTimer(self.hwnd, TIMER_ANIM, 45, None)
            if self.parent_pid:
                u32.SetTimer(self.hwnd, TIMER_PARENT, 1000, None)
            if timeout:
                u32.SetTimer(self.hwnd, TIMER_TIMEOUT, max(50, int(timeout * 1000)), None)

            msg = wintypes.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._cleanup_gdi()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=None, help="Auto close after N seconds")
    parser.add_argument("--title", type=str, default="Antigravity đang thao tác trên máy tính của bạn", help="Banner title")
    parser.add_argument("--parent-pid", type=int, default=None, help="Exit when this process is gone")
    parser.add_argument("--hwnd", type=int, default=None, help="Target HWND to match its monitor and DPI")
    parser.add_argument("--session", type=str, default=None, help="Optional session suffix for overlay/abort isolation")
    args = parser.parse_args()

    if args.session:
        OVERLAY_TITLE, ABORT_FLAG_FILE, SYNTH_ESC_FILE = _session_paths(args.session)

    overlay = ScreenOverlay(title_text=args.title, parent_pid=args.parent_pid, target_hwnd=args.hwnd)
    overlay.run(timeout=args.timeout)
