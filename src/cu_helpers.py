#!/usr/bin/env python3
"""Helper routines & browser JS scripts for agy_computer_use_mcp.py:
- DWM bounds / cloaked-window / black-frame checks, 1:1 region zoom crop, Pillow Set-of-Mark badges.
- Fast UIA CacheRequest walker preserving RawView parity with lazy Control materialization.
- Recursive same-origin iframe + open #shadow-root DOM snapshot / occlusion / SoM / React input JS payloads.
"""
from __future__ import annotations

import atexit
import copy
import ctypes
try:
    from ctypes import wintypes
except Exception:
    wintypes = None
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from urllib.parse import unquote, urlparse, urlsplit

# ---------------------------------------------------------------- Win32 / DWM helpers
try:
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
except Exception:
    dwmapi = None

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14


def dwm_window_bounds(u32, hwnd: int) -> tuple[int, int, int, int]:
    """Return DWM visible frame bounds (stripping invisible Win10/11 shadows), fallback to GetWindowRect."""
    rc = wintypes.RECT()
    if dwmapi is not None:
        try:
            hr = dwmapi.DwmGetWindowAttribute(int(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rc), ctypes.sizeof(rc))
            if hr == 0 and (rc.right - rc.left) > 0 and (rc.bottom - rc.top) > 0:
                return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
        except Exception:
            pass
    u32.GetWindowRect(int(hwnd), ctypes.byref(rc))
    return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)


def is_window_cloaked(hwnd: int) -> bool:
    """True when window is hidden by DWM (another virtual desktop, suspended UWP frame)."""
    if dwmapi is None:
        return False
    val = wintypes.DWORD(0)
    try:
        hr = dwmapi.DwmGetWindowAttribute(int(hwnd), DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
        return hr == 0 and val.value != 0
    except Exception:
        return False


def is_image_blank_black(img) -> bool:
    """Fast extrema check: True when every RGB pixel is near zero (e.g. PrintWindow failed on GPU/DirectX surface)."""
    try:
        extrema = img.convert("RGB").getextrema()
        return all(hi <= 1 for (_, hi) in extrema)
    except Exception:
        return False


def detect_printwindow_dpi_pad(img) -> tuple[int, int] | None:
    """Detect DPI-unaware PrintWindow black padding on right & bottom edges (e.g. 125%/150% laptop scaling).

    Returns (content_w, content_h) when the painted surface sits at top-left and both right & bottom strips
    are pure black with matching isotropic DPI ratios (1.12x..3.15x); otherwise None.
    """
    try:
        w, h = img.size
        if w < 200 or h < 150:
            return None
        bbox = img.convert("RGB").getbbox()
        if not bbox:
            return None
        bx0, by0, bx1, by1 = bbox
        if bx0 > max(20, int(w * 0.08)) or by0 > max(20, int(h * 0.08)):
            return None
        if bx1 <= 0 or by1 <= 0 or bx1 >= w or by1 >= h:
            return None
        rx = w / bx1
        ry = h / by1
        if not (1.12 <= rx <= 3.15 and 1.12 <= ry <= 3.15):
            return None
        if abs(rx - ry) / max(rx, ry) > 0.06:
            return None
        return int(bx1), int(by1)
    except Exception:
        return None


def fix_printwindow_dpi_pad(img, pad: tuple[int, int] | None = None):
    """Crop DPI-unaware PrintWindow black padding and stretch logical surface to full physical window size."""
    from PIL import Image

    if pad is None:
        pad = detect_printwindow_dpi_pad(img)
    if not pad:
        return img
    bx1, by1 = pad
    w, h = img.size
    return img.crop((0, 0, bx1, by1)).resize((w, h), Image.LANCZOS)


def crop_region_pil(img, region, parent_origin: tuple[int, int], parent_scale: float, max_dim: int):
    """Crop a 1:1 sub-region [x1, y1, x2, y2] (in parent shown-image px) from full-res `img`.

    Returns (crop_full, small_shown, new_origin, new_scale).
    """
    from PIL import Image

    if not isinstance(region, (list, tuple)) or len(region) != 4:
        raise ValueError("region must be [x1, y1, x2, y2] in pixels")
    rx1, ry1, rx2, ry2 = [float(v) for v in region]
    if rx2 <= rx1 or ry2 <= ry1:
        raise ValueError(f"Invalid region {region}: expected x2 > x1 and y2 > y1")
    ow, oh = img.size
    inv = 1.0 / (parent_scale or 1.0)
    px1 = max(0, min(ow - 1, int(round(rx1 * inv))))
    py1 = max(0, min(oh - 1, int(round(ry1 * inv))))
    px2 = max(px1 + 1, min(ow, int(round(rx2 * inv))))
    py2 = max(py1 + 1, min(oh, int(round(ry2 * inv))))

    crop_full = img.crop((px1, py1, px2, py2))
    cw, ch = crop_full.size
    scale = min(1.0, max_dim / max(cw, ch)) if max_dim and max_dim > 0 else 1.0
    small = crop_full.convert("RGB")
    if scale < 1.0:
        small = small.resize((max(1, int(cw * scale)), max(1, int(ch * scale))), Image.LANCZOS)
    ox, oy = parent_origin
    return crop_full, small, (ox + px1, oy + py1), scale


def draw_som_pil(img, boxes: list[tuple[int, tuple[int, int, int, int]]], origin: tuple[int, int], scale: float):
    """Draw crisp Set-of-Mark [#N] pills directly onto a copy of `small` without touching the user's screen."""
    from PIL import ImageDraw, ImageFont

    if not boxes:
        return img
    out = img.copy()
    draw = ImageDraw.Draw(out)
    try:
        font = ImageFont.truetype("consola.ttf", 11)
    except Exception:
        font = ImageFont.load_default()
    ox, oy = origin
    iw, ih = out.size
    placed = []
    for ref, (l, t, r, b) in boxes:
        if r <= l or b <= t:
            continue
        x1 = int(round((l - ox) * scale))
        y1 = int(round((t - oy) * scale))
        x2 = int(round((r - ox) * scale))
        y2 = int(round((b - oy) * scale))
        if x2 <= 2 or y2 <= 2 or x1 >= iw - 2 or y1 >= ih - 2:
            continue
        bx1, by1 = max(0, x1), max(0, y1)
        bx2, by2 = min(iw - 1, x2), min(ih - 1, y2)
        draw.rectangle([bx1, by1, bx2, by2], outline=(250, 204, 21), width=1)
        label = f"#{ref}"
        tw = max(14, len(label) * 7 + 4)
        th = 13
        lx = max(0, min(iw - tw - 1, bx1))
        ly = max(0, by1 - th if by1 >= th else min(ih - th - 1, by1))
        for px, py in placed[-12:]:
            if abs(lx - px) < tw and abs(ly - py) < th:
                ly = min(ih - th - 1, by2 - th if by2 > th else by1 + th)
                break
        placed.append((lx, ly))
        draw.rectangle([lx, ly, lx + tw, ly + th], fill=(17, 24, 39), outline=(250, 204, 21), width=1)
        draw.text((lx + 2, ly + 1), label, fill=(250, 204, 21), font=font)
    return out


def resolve_grid_step(width: int, height: int, step: int = 0) -> int:
    """Resolve pixel spacing for coordinate grid: 0 = auto (50px for small/zoomed crops <=650px, else 100px)."""
    if step and int(step) > 0:
        return max(25, min(400, int(step)))
    return 50 if max(width, height) <= 650 else 100


def draw_grid_pil(img, step: int = 0):
    """Draw a 3-tier semi-transparent labeled pixel coordinate grid onto a copy of `img`:
    - Major lines (`100px` or `50px` on zoomed crops): solid bright cyan + yellow/navy edge pills.
    - Half-step lines (`50px` when major=100, `25px` when major=50): dashed sky-cyan + edge ticks + compact labels.
    - Quarter-step lines (`25px` when major=100): subtle thin gray lines for fine 25-30px dropdown rows.
    """
    from PIL import Image, ImageDraw, ImageFont

    base = img.convert("RGBA")
    iw, ih = base.size
    major = resolve_grid_step(iw, ih, step)
    half = major // 2 if major >= 50 else 0
    quarter = major // 4 if major >= 100 else 0

    overlay = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    try:
        font = ImageFont.truetype("consola.ttf", 11)
        font_sm = ImageFont.truetype("consola.ttf", 9)
    except Exception:
        font = ImageFont.load_default()
        font_sm = font

    # Tier 3: subtle 25px subdivisions (odd multiples of quarter)
    if quarter >= 25:
        for x in range(quarter, iw, quarter * 2):
            draw.line([(x, 0), (x, ih - 1)], fill=(255, 255, 255, 42), width=1)
        for y in range(quarter, ih, quarter * 2):
            draw.line([(0, y), (iw - 1, y)], fill=(255, 255, 255, 42), width=1)

    # Tier 2: dashed half-step lines (50px when major=100; 25px when major=50) + edge ticks
    if half >= 25 and half < major:
        dash_col = (56, 189, 248, 110)
        tick_col = (56, 189, 248, 185)
        for x in range(half, iw, major):
            for seg_y in range(0, ih, 10):
                draw.line([(x, seg_y), (x, min(ih - 1, seg_y + 5))], fill=dash_col, width=1)
            draw.line([(x, 0), (x, min(ih - 1, 4))], fill=tick_col, width=1)
            draw.line([(x, max(0, ih - 5)), (x, ih - 1)], fill=tick_col, width=1)
        for y in range(half, ih, major):
            for seg_x in range(0, iw, 10):
                draw.line([(seg_x, y), (min(iw - 1, seg_x + 5), y)], fill=dash_col, width=1)
            draw.line([(0, y), (min(iw - 1, 4), y)], fill=tick_col, width=1)
            draw.line([(max(0, iw - 5), y), (iw - 1, y)], fill=tick_col, width=1)
            if major >= 100 and iw >= 320 and 12 < y < ih - 14:
                lbl_h = str(y)
                tw_h = len(lbl_h) * 5 + 4
                lx_h = max(0, iw - tw_h - 2)
                draw.rectangle([lx_h, y - 5, lx_h + tw_h, y + 5], fill=(15, 23, 42, 175))
                draw.text((lx_h + 2, y - 5), lbl_h, fill=(125, 211, 252, 235), font=font_sm)

    # Tier 1: solid major lines + labeled coordinate pills
    for x in range(major, iw, major):
        draw.line([(x, 0), (x, ih - 1)], fill=(0, 229, 255, 130), width=1)
    for y in range(major, ih, major):
        draw.line([(0, y), (iw - 1, y)], fill=(0, 229, 255, 130), width=1)

    def _pill(px: int, py: int, text: str) -> None:
        tw = max(18, len(text) * 6 + 6)
        th = 13
        lx = max(0, min(iw - tw - 1, px))
        ly = max(0, min(ih - th - 1, py))
        draw.rectangle([lx, ly, lx + tw, ly + th], fill=(15, 23, 42, 205), outline=(0, 229, 255, 190), width=1)
        draw.text((lx + 3, ly + 1), text, fill=(250, 204, 21, 255), font=font)

    for x in range(major, iw - 12, major):
        lbl = str(x)
        tw = max(18, len(lbl) * 6 + 6)
        _pill(x - tw // 2, 2, lbl)
        if ih >= 300:
            _pill(x - tw // 2, ih - 15, lbl)
    for y in range(major, ih - 12, major):
        lbl = str(y)
        tw = max(18, len(lbl) * 6 + 6)
        _pill(2, y - 6, lbl)
        if iw >= 400:
            _pill(iw - tw - 2, y - 6, lbl)

    return Image.alpha_composite(base, overlay).convert("RGB")


def save_png_fast(img, path_or_buf) -> None:
    """Save lossless PNG quickly using zlib compress_level=1 (avoids slow default/optimize=True)."""
    img.save(path_or_buf, format="PNG", compress_level=1)


# ---------------------------------------------------------------- Local WinRT OCR worker (Windows.Media.Ocr)
_PS_WINRT_OCR_WORKER = r"""
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.FileAccessMode, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$defaultEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $defaultEngine) {
    foreach ($lg in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
        $defaultEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lg)
        if ($defaultEngine) { break }
    }
}

while (($line = [Console]::In.ReadLine()) -ne $null) {
    if (-not $line.Trim()) { continue }
    try {
        $req = ConvertFrom-Json $line
        if ($req.ping) {
            $out = @{ ok = $true; items = @() } | ConvertTo-Json -Compress
            [Console]::Out.WriteLine($out)
            [Console]::Out.Flush()
            continue
        }
        $eng = $defaultEngine
        if ($req.lang) {
            try {
                $lObj = New-Object Windows.Globalization.Language($req.lang)
                if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lObj)) {
                    $cand = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lObj)
                    if ($cand) { $eng = $cand }
                }
            } catch {}
        }
        if (-not $eng) {
            throw "No Windows.Media.Ocr language recognizer installed"
        }
        $sf = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($req.path)) ([Windows.Storage.StorageFile])
        $dec = $null
        $bmp = $null
        $stream = Await ($sf.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bmp = Await ($dec.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $res = Await ($eng.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
        } finally {
            if ($bmp -is [System.IDisposable]) { $bmp.Dispose() }
            if ($dec -is [System.IDisposable]) { $dec.Dispose() }
            if ($stream -is [System.IDisposable]) { $stream.Dispose() }
        }
        $items = New-Object System.Collections.ArrayList
        foreach ($ln in $res.Lines) {
            if (-not $ln.Words -or $ln.Words.Count -eq 0) { continue }
            $x1 = 999999.0; $y1 = 999999.0; $x2 = 0.0; $y2 = 0.0
            foreach ($w in $ln.Words) {
                $r = $w.BoundingRect
                if ($r.X -lt $x1) { $x1 = $r.X }
                if ($r.Y -lt $y1) { $y1 = $r.Y }
                if (($r.X + $r.Width) -gt $x2) { $x2 = $r.X + $r.Width }
                if (($r.Y + $r.Height) -gt $y2) { $y2 = $r.Y + $r.Height }
            }
            [void]$items.Add(@{
                text = $ln.Text
                x1 = [math]::Round($x1, 1)
                y1 = [math]::Round($y1, 1)
                x2 = [math]::Round($x2, 1)
                y2 = [math]::Round($y2, 1)
            })
        }
        $out = @{ ok = $true; items = @($items) } | ConvertTo-Json -Compress -Depth 4
        [Console]::Out.WriteLine($out)
        [Console]::Out.Flush()
    } catch {
        $err = @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($err)
        [Console]::Out.Flush()
    }
}
"""

_OCR_LOCK = threading.Lock()
_OCR_STATE: dict[str, object] = {"proc": None}


def _stop_ocr_worker() -> None:
    p = _OCR_STATE.get("proc")
    _OCR_STATE["proc"] = None
    if p is not None:
        if getattr(p, "poll", lambda: 0)() is None:
            try:
                p.terminate()
                p.wait(timeout=1.0)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        for pipe in (getattr(p, "stdin", None), getattr(p, "stdout", None)):
            if pipe is not None:
                try:
                    pipe.close()
                except Exception:
                    pass


atexit.register(_stop_ocr_worker)
shutdown_ocr_worker = _stop_ocr_worker


def _spawn_ocr_worker_locked():
    proc = _OCR_STATE.get("proc")
    if proc is None or proc.poll() is not None:
        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_WINRT_OCR_WORKER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            creationflags=0x08000000,
        )
        _OCR_STATE["proc"] = proc
    return proc


def warm_ocr_worker(lang: str = "", blocking: bool = False, timeout_s: float = 10.0) -> bool:
    """Pre-spawn the persistent WinRT OCR PowerShell worker (non-blocking by default)."""
    def _boot() -> bool:
        try:
            with _OCR_LOCK:
                proc = _spawn_ocr_worker_locked()
                if blocking:
                    req = json.dumps({"ping": True, "lang": lang or ""}, ensure_ascii=False)
                    proc.stdin.write(req + "\n")
                    proc.stdin.flush()
                    raw_line = _readline_with_timeout(proc.stdout, timeout_s)
                    if not raw_line:
                        _stop_ocr_worker()
                        return False
                    resp = json.loads(raw_line)
                    return bool(resp.get("ok"))
            return True
        except Exception:
            if blocking:
                with _OCR_LOCK:
                    _stop_ocr_worker()
            return False

    if blocking:
        return _boot()
    t = threading.Thread(target=_boot, daemon=True)
    t.start()
    return True


def _norm_ocr_text(text: str) -> str:
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    s = "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", s).strip().lower()


def filter_ocr_items(items: list[dict], query: str, exact: bool = False) -> list[dict]:
    """Filter OCR item dicts by normalized query (case-insensitive substring or exact match)."""
    if not items:
        return []
    q = _norm_ocr_text(query or "")
    if not q:
        return list(items)
    matched: list[dict] = []
    for it in items:
        norm = it.get("norm")
        if norm is None:
            norm = _norm_ocr_text(str(it.get("text") or ""))
        else:
            norm = _norm_ocr_text(str(norm))
        if (norm == q) if exact else (q in norm):
            matched.append(it)
    return matched


def _readline_with_timeout(stream, timeout_s: float) -> str:
    """Read a single line from a blocking pipe stream with a hard timeout."""
    box: list[str] = []
    err: list[BaseException] = []
    done = threading.Event()

    def _reader() -> None:
        try:
            box.append(stream.readline())
        except BaseException as exc:
            err.append(exc)
        finally:
            done.set()

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    if not done.wait(max(0.01, float(timeout_s))):
        raise TimeoutError(f"WinRT OCR worker timed out after {timeout_s}s")
    if err:
        raise err[0]
    return box[0] if box else ""


_BCP47_PRIVATE_RE = re.compile(r"^[xX](?:-[a-zA-Z0-9]{1,8})+$")
_BCP47_GRANDFATHERED = {
    "en-gb-oed", "i-ami", "i-bnn", "i-default", "i-enochian", "i-hak",
    "i-klingon", "i-lux", "i-mingo", "i-navajo", "i-pwn", "i-tao",
    "i-tay", "i-tsu", "sgn-be-fr", "sgn-be-nl", "sgn-ch-de",
    "art-lojban", "cel-gaulish", "no-bok", "no-nyn", "zh-guoyu",
    "zh-hakka", "zh-min", "zh-min-nan", "zh-xiang",
}
_BCP47_LANG_RE = re.compile(
    r"^(?:[a-zA-Z]{2,3}(?:-[a-zA-Z]{3}){0,3}|[a-zA-Z]{4}|[a-zA-Z]{5,8})"
    r"(?:-[a-zA-Z]{4})?"
    r"(?:-(?:[a-zA-Z]{2}|[0-9]{3}))?"
    r"(?:-(?:[a-zA-Z0-9]{5,8}|[0-9][a-zA-Z0-9]{3}))*"
    r"(?:-[0-9A-WY-Za-wy-z](?:-[a-zA-Z0-9]{2,8})+)*"
    r"(?:-[xX](?:-[a-zA-Z0-9]{1,8})+)?$"
)


def _is_bcp47_lang_tag(tag: str) -> bool:
    if not isinstance(tag, str) or not tag or not tag.isascii():
        return False
    if tag.lower() in _BCP47_GRANDFATHERED or _BCP47_PRIVATE_RE.fullmatch(tag):
        return True
    if not _BCP47_LANG_RE.fullmatch(tag):
        return False
    seen_ext: set[str] = set()
    seen_var: set[str] = set()
    in_ext = False
    for idx, sub in enumerate(tag.lower().split("-")):
        if idx == 0:
            continue
        if sub == "x":
            break
        if len(sub) == 1:
            in_ext = True
            if sub in seen_ext:
                return False
            seen_ext.add(sub)
        elif not in_ext and (len(sub) >= 5 or (len(sub) == 4 and sub[0].isdigit())):
            if sub in seen_var:
                return False
            seen_var.add(sub)
    return True


def ocr_image_pil(img, *legacy_pos, region: list | tuple | None = None, lang: str = "",
                  query: str | None = None, exact: bool = False, timeout_s: float = 10.0) -> list[dict]:
    """Run fast local Windows.Media.Ocr on `img` (or `region=[x1, y1, x2, y2]` in `img` pixels).

    Returns a list of dicts sorted top-to-bottom, left-to-right:
      [{"text": str, "norm": str, "cx": int, "cy": int, "box": [x1, y1, x2, y2]}, ...]
    where all coordinates are in `img` pixel space (matching shot_id coordinates directly).
    If `query` is provided, filters items using `filter_ocr_items(..., query, exact=exact)`.
    """
    from PIL import Image, ImageOps

    if len(legacy_pos) > 2:
        raise TypeError(f"ocr_image_pil expected at most 3 positional arguments, got {1 + len(legacy_pos)}")
    if len(legacy_pos) >= 1:
        p0 = legacy_pos[0]
        if (
            len(legacy_pos) == 1
            and isinstance(p0, str)
            and region is None
            and not lang
            and (p0 == "" or _is_bcp47_lang_tag(p0))
        ):
            lang = p0
        else:
            if region is not None:
                raise TypeError("ocr_image_pil got multiple values for argument 'region'")
            region = p0
    if len(legacy_pos) == 2:
        if lang:
            raise TypeError("ocr_image_pil got multiple values for argument 'lang'")
        if not isinstance(legacy_pos[1], str):
            raise ValueError("lang must be a string")
        lang = legacy_pos[1]
    if not isinstance(lang, str):
        raise ValueError("lang must be a string")
    if lang != "" and not _is_bcp47_lang_tag(lang):
        raise ValueError(f"Invalid BCP-47 language tag {lang!r}")
    if region is not None:
        if not isinstance(region, (list, tuple)) or len(region) != 4 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in region
        ):
            raise ValueError("ocr_region must be [x1, y1, x2, y2] in pixels")
        if float(region[2]) <= float(region[0]) or float(region[3]) <= float(region[1]):
            raise ValueError(f"Invalid ocr_region {region}: expected x2 > x1 and y2 > y1")

    iw, ih = img.size
    if iw <= 0 or ih <= 0:
        return []
    ox, oy = 0, 0
    work = img.convert("RGB")
    if region is not None:
        rx1, ry1, rx2, ry2 = [int(round(float(v))) for v in region]
        rx1 = max(0, min(iw - 1, rx1))
        ry1 = max(0, min(ih - 1, ry1))
        rx2 = max(rx1 + 1, min(iw, rx2))
        ry2 = max(ry1 + 1, min(ih, ry2))
        work = work.crop((rx1, ry1, rx2, ry2))
        ox, oy = rx1, ry1

    cw, ch = work.size
    # Upscale small game/canvas UI crops 2x so 11-14px dropdown text achieves near-100% recall
    upscale = 2 if (min(cw, ch) < 420 or max(cw, ch) < 950) else 1
    if upscale > 1:
        work = work.resize((cw * upscale, ch * upscale), Image.LANCZOS)
    pad = 8
    bg_rgb = work.getpixel((0, 0))
    work = ImageOps.expand(work, border=pad, fill=bg_rgb)

    tmp_img = Path(tempfile.gettempdir()) / f"agy_ocr_{os.getpid()}_{threading.get_ident()}.bmp"
    try:
        try:
            work.save(tmp_img, format="BMP")
        except Exception:
            tmp_img = tmp_img.with_suffix(".png")
            save_png_fast(work, tmp_img)
        with _OCR_LOCK:
            proc = _spawn_ocr_worker_locked()
            req = json.dumps({"path": str(tmp_img), "lang": lang or ""}, ensure_ascii=False)
            proc.stdin.write(req + "\n")
            proc.stdin.flush()
            try:
                raw_line = _readline_with_timeout(proc.stdout, timeout_s)
            except TimeoutError:
                _stop_ocr_worker()
                raise
            if not raw_line:
                _stop_ocr_worker()
                raise RuntimeError("WinRT OCR worker exited unexpectedly")
            resp = json.loads(raw_line)
    finally:
        tmp_img.unlink(missing_ok=True)

    if not resp.get("ok"):
        raise RuntimeError(f"WinRT OCR failed: {resp.get('error', 'unknown error')}")

    results: list[dict] = []
    for it in resp.get("items") or []:
        txt = str(it.get("text") or "").strip()
        if not txt:
            continue
        bx1 = max(0.0, (float(it["x1"]) - pad) / upscale) + ox
        by1 = max(0.0, (float(it["y1"]) - pad) / upscale) + oy
        bx2 = max(bx1 + 1.0, (float(it["x2"]) - pad) / upscale + ox)
        by2 = max(by1 + 1.0, (float(it["y2"]) - pad) / upscale + oy)
        x1_i = max(0, min(iw - 1, int(round(bx1))))
        y1_i = max(0, min(ih - 1, int(round(by1))))
        x2_i = max(x1_i + 1, min(iw, int(round(bx2))))
        y2_i = max(y1_i + 1, min(ih, int(round(by2))))
        cx_i = (x1_i + x2_i) // 2
        cy_i = (y1_i + y2_i) // 2
        results.append({
            "text": txt,
            "norm": _norm_ocr_text(txt),
            "cx": cx_i,
            "cy": cy_i,
            "box": [x1_i, y1_i, x2_i, y2_i],
        })
    results.sort(key=lambda r: (r["cy"] // 14, r["cx"]))
    if query is not None:
        results = filter_ocr_items(results, query, exact=exact)
    return results


def format_ocr_lines(items: list[dict], region: list | tuple | None = None,
                     max_items: int = 60, max_chars: int = 2400,
                     prefix: str = "ocr_boxes", query: str | None = None,
                     exact: bool = False) -> str:
    """Format `ocr_image_pil` output as compact TextContent lines so Antigravity never offloads the text."""
    if isinstance(region, str):
        prefix, region = region, None
    if query is not None:
        items = filter_ocr_items(items, query, exact=exact)
    reg_tag = (
        f"region {int(region[0])},{int(region[1])}..{int(region[2])},{int(region[3])}"
        if isinstance(region, (list, tuple)) and len(region) == 4
        else "full image"
    )
    q_tag = f", query={query!r}" if query is not None else ""
    if not items:
        return f"{prefix} ({reg_tag}{q_tag}): (no match)" if query is not None else f"{prefix} ({reg_tag}): (no text detected)"
    shown = items[:max_items]
    parts = [f"{it['text']!r} @({it['cx']},{it['cy']})" for it in shown]
    body = " | ".join(parts)
    if len(body) > max_chars:
        body = body[:max_chars].rsplit(" | ", 1)[0] + " | ..."
    more = f" (+{len(items) - len(shown)} more)" if len(items) > len(shown) else ""
    return f"{prefix} ({reg_tag}{q_tag}, coords in shot_id px{more}):\n  {body}"


# ---------------------------------------------------------------- UIA CacheRequest walker
class CachedUINode:
    """Lightweight UIA node wrapping a cached IUIAutomationElement; creates full Control only on demand."""
    __slots__ = ("_raw", "_auto", "Name", "ControlTypeName", "AutomationId", "BoundingRectangle",
                 "IsOffscreen", "IsEnabled", "IsPassword", "_ctrl")

    def __init__(self, raw, auto_mod):
        self._raw = raw
        self._auto = auto_mod
        self._ctrl = None
        self.Name = raw.CachedName or ""
        ct_id = int(raw.CachedControlType or 0)
        ct_name = auto_mod.ControlTypeNames.get(ct_id, "")
        self.ControlTypeName = ct_name if ct_name.endswith("Control") else f"{ct_name}Control" if ct_name else "CustomControl"
        self.AutomationId = raw.CachedAutomationId or ""
        self.BoundingRectangle = raw.CachedBoundingRectangle
        self.IsOffscreen = bool(raw.CachedIsOffscreen)
        self.IsEnabled = bool(raw.CachedIsEnabled)
        self.IsPassword = bool(raw.CachedIsPassword)

    def control(self):
        if self._ctrl is None:
            self._ctrl = self._auto.Control.CreateControlFromElement(self._raw)
        return self._ctrl

    def GetRuntimeId(self):
        return self.control().GetRuntimeId()

    def GetValuePattern(self):
        return self.control().GetValuePattern()

    def GetTogglePattern(self):
        return self.control().GetTogglePattern()

    def GetExpandCollapsePattern(self):
        return self.control().GetExpandCollapsePattern()

    def GetSelectionItemPattern(self):
        return self.control().GetSelectionItemPattern()

    def GetTextPattern(self):
        return self.control().GetTextPattern()

    def GetScrollItemPattern(self):
        return self.control().GetScrollItemPattern()

    def GetInvokePattern(self):
        return self.control().GetInvokePattern()


def walk_ui_cached(auto_mod, root_ctrl, max_depth: int, max_nodes: int, budget_s: float = 8.0, prune_offscreen: bool = True):
    """Yield (depth, node, (l,t,r,b)) using IUIAutomation CacheRequest (1 IPC per element instead of ~7)."""
    deadline = time.time() + budget_s
    try:
        cl = auto_mod.uiautomation._AutomationClient.instance().IUIAutomation
        cr = cl.CreateCacheRequest()
        for pid in (30001, 30003, 30005, 30010, 30011, 30019, 30022):
            cr.AddProperty(pid)
        rw = cl.RawViewWalker
        root_raw = root_ctrl.Element.BuildUpdatedCache(cr)
    except Exception:
        # Clean fallback to direct Control walk if BuildUpdatedCache is unsupported on an exotic control
        count = 0
        stack = [(root_ctrl, 0)]
        while stack and count < max_nodes and time.time() < deadline:
            c, d = stack.pop()
            try:
                r = c.BoundingRectangle
                rect = (r.left, r.top, r.right, r.bottom)
                off = bool(c.IsOffscreen) and d > 0
            except Exception:
                continue
            count += 1
            if prune_offscreen and off:
                continue
            yield d, c, rect
            if d < max_depth:
                try:
                    children = c.GetChildren()
                except Exception:
                    children = []
                for ch in reversed(children):
                    stack.append((ch, d + 1))
        return

    count = 0
    stack = [(root_raw, 0)]
    while stack and count < max_nodes and time.time() < deadline:
        raw, d = stack.pop()
        try:
            node = CachedUINode(raw, auto_mod)
            r = node.BoundingRectangle
            rect = (r.left, r.top, r.right, r.bottom)
        except Exception:
            continue
        count += 1
        if prune_offscreen and node.IsOffscreen and d > 0:
            continue
        yield d, node, rect
        if d < max_depth:
            try:
                kids = []
                ch = rw.GetFirstChildElementBuildCache(raw, cr)
                while ch:
                    kids.append(ch)
                    if len(kids) >= 2000:
                        break
                    ch = rw.GetNextSiblingElementBuildCache(ch, cr)
                for ch in reversed(kids):
                    stack.append((ch, d + 1))
            except Exception:
                pass


# ---------------------------------------------------------------- Browser JS engines
# Shared helper preamble for recursive same-origin iframe + open #shadow-root traversal + occlusion check.
_DOM_LIB_JS = r"""
const __agyFrameOffset = (doc) => {
  let ox = 0, oy = 0, cur = doc;
  for (let i = 0; i < 64 && cur && cur !== document; i++) {
    const win = cur.defaultView;
    const fe = win && win.frameElement;
    if (!fe) break;
    const r = fe.getBoundingClientRect();
    const pWin = fe.ownerDocument && fe.ownerDocument.defaultView;
    const cs = (pWin && pWin.getComputedStyle && pWin.getComputedStyle(fe)) || {};
    ox += r.left + (parseFloat(cs.borderLeftWidth) || fe.clientLeft || 0) + (parseFloat(cs.paddingLeft) || 0);
    oy += r.top + (parseFloat(cs.borderTopWidth) || fe.clientTop || 0) + (parseFloat(cs.paddingTop) || 0);
    cur = fe.ownerDocument;
  }
  return [ox, oy];
};
const __agyVis = (e) => {
  if (!e || !e.isConnected) return false;
  const r = e.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const win = e.ownerDocument.defaultView;
  const s = win.getComputedStyle(e);
  return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity) > 0;
};
const __agyComposedContains = (parent, child) => {
  if (!parent || !child) return false;
  if (parent === child) return true;
  if (parent.contains && parent.contains(child)) return true;
  let cur = child;
  for (let i = 0; i < 128 && cur; i++) {
    if (cur === parent) return true;
    if (cur.assignedSlot) { cur = cur.assignedSlot; continue; }
    if (cur.parentNode) { cur = cur.parentNode; continue; }
    if (cur.host) { cur = cur.host; continue; }
    break;
  }
  return false;
};
const __agySameControlHost = (a, b) => {
  const hostOf = (node) => {
    const r = node && node.getRootNode ? node.getRootNode() : null;
    return (r && r.host) ? r.host : null;
  };
  const ha = hostOf(a), hb = hostOf(b);
  const shared = (ha && ha === hb)
    ? ha
    : (ha && __agyComposedContains(ha, b) ? ha : (hb && __agyComposedContains(hb, a) ? hb : null));
  if (!shared) return false;
  const tag = (shared.tagName || '').toLowerCase();
  const role = ((shared.getAttribute && shared.getAttribute('role')) || '').toLowerCase();
  return /button|icon|link|tab|menu-?item|switch|checkbox|radio|chip|fab|toggle/.test(tag)
    || ['button', 'menuitem', 'tab', 'link', 'switch', 'checkbox', 'radio', 'option'].includes(role);
};
const __agyDeepElementFromPoint = (doc, targetEl, x, y) => {
  let hit = doc && doc.elementFromPoint ? doc.elementFromPoint(x, y) : null;
  for (let i = 0; i < 64 && hit && hit.shadowRoot && hit.shadowRoot.elementFromPoint; i++) {
    let inner = null;
    try { inner = hit.shadowRoot.elementFromPoint(x, y); } catch (_) { break; }
    if (!inner || inner === hit) break;
    hit = inner;
  }
  const rn = targetEl && targetEl.getRootNode ? targetEl.getRootNode() : null;
  if (rn && rn !== doc && rn.elementFromPoint && (!hit || (hit !== targetEl && __agyComposedContains(hit, targetEl)))) {
    try {
      const rHit = rn.elementFromPoint(x, y);
      if (rHit) {
        hit = rHit;
        for (let i = 0; i < 64 && hit && hit.shadowRoot && hit.shadowRoot.elementFromPoint; i++) {
          let inner = null;
          try { inner = hit.shadowRoot.elementFromPoint(x, y); } catch (_) { break; }
          if (!inner || inner === hit) break;
          hit = inner;
        }
      }
    } catch (_) {}
  }
  return hit;
};
const __agyOccludedBy = (e, rect) => {
  const doc = e.ownerDocument;
  const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
  const win = doc.defaultView;
  if (cx < 0 || cy < 0 || cx >= win.innerWidth || cy >= win.innerHeight) {
    return doc !== document ? 'iframe-clipped' : null;
  }
  const hit = __agyDeepElementFromPoint(doc, e, cx, cy);
  if (hit && hit !== e && !__agyComposedContains(e, hit) && !__agyComposedContains(hit, e) && !__agySameControlHost(e, hit)) {
    const isOwnLabel = !!(e.labels && Array.from(e.labels).some(lb => lb === hit || lb.contains(hit)));
    if (!isOwnLabel) {
      const lbl = (hit.getAttribute && (hit.getAttribute('aria-label') || hit.id)) || hit.tagName.toLowerCase();
      return String(lbl).slice(0, 40);
    }
  }
  if (doc !== document) {
    let curWin = win, curX = cx, curY = cy, reachedTop = false;
    for (let depth = 0; depth < 64 && curWin && curWin.frameElement; depth++) {
      const fe = curWin.frameElement;
      const pDoc = fe.ownerDocument;
      const pWin = pDoc && pDoc.defaultView;
      if (!pWin) break;
      const fr = fe.getBoundingClientRect();
      const fcs = (pWin.getComputedStyle && pWin.getComputedStyle(fe)) || {};
      const offL = (parseFloat(fcs.borderLeftWidth) || fe.clientLeft || 0) + (parseFloat(fcs.paddingLeft) || 0);
      const offT = (parseFloat(fcs.borderTopWidth) || fe.clientTop || 0) + (parseFloat(fcs.paddingTop) || 0);
      const offR = (parseFloat(fcs.borderRightWidth) || 0) + (parseFloat(fcs.paddingRight) || 0);
      const offB = (parseFloat(fcs.borderBottomWidth) || 0) + (parseFloat(fcs.paddingBottom) || 0);
      const cW = Math.max(0, fr.width - offL - offR);
      const cH = Math.max(0, fr.height - offT - offB);
      if (curX < 0 || curY < 0 || curX >= cW || curY >= cH) return 'iframe-clipped';
      curX += fr.left + offL;
      curY += fr.top + offT;
      if (curX < 0 || curY < 0 || curX >= pWin.innerWidth || curY >= pWin.innerHeight) {
        return pDoc === document ? 'iframe-offscreen' : 'iframe-clipped';
      }
      const pHit = __agyDeepElementFromPoint(pDoc, fe, curX, curY);
      if (!pHit) return 'iframe-clipped';
      if (pHit !== fe && !__agyComposedContains(fe, pHit) && !__agyComposedContains(pHit, fe)) {
        const lbl = (pHit.getAttribute && (pHit.getAttribute('aria-label') || pHit.id)) || pHit.tagName.toLowerCase();
        return String(lbl).slice(0, 40);
      }
      if (pDoc === document) { reachedTop = true; break; }
      curWin = pWin;
    }
    if (!reachedTop) return 'iframe-clipped';
  }
  return null;
};
const __agyWalk = (rootNode, doc, out, depth) => {
  if (!rootNode || depth > 64) return;
  const stack = [rootNode];
  while (stack.length) {
    const cur = stack.pop();
    if (!cur) continue;
    if (cur.nodeType === 1) {
      out.push({ el: cur, doc });
      if (cur.shadowRoot) __agyWalk(cur.shadowRoot, doc, out, depth + 1);
      if (cur.tagName === 'IFRAME') {
        try {
          if (cur.contentDocument && cur.contentDocument.documentElement) {
            __agyWalk(cur.contentDocument.documentElement, cur.contentDocument, out, depth + 1);
          }
        } catch (_) {}
      }
    }
    const ch = cur.children;
    if (ch) {
      for (let i = ch.length - 1; i >= 0; i--) stack.push(ch[i]);
    }
  }
};
const __agyInputType = (e) => {
  if (!e || String(e.tagName || '').toUpperCase() !== 'INPUT') return '';
  return String(e.type || (e.getAttribute && e.getAttribute('type')) || 'text').toLowerCase();
};
const __agyIsPwd = (e) => __agyInputType(e) === 'password';
const __agyLabel = (e, forceMaskVal = false) => {
  const norm = s => String(s || '').replace(/\s+/g, ' ').trim();
  const al = e.getAttribute && e.getAttribute('aria-label');
  if (al) return norm(al);
  const lb = e.labels && e.labels[0] ? norm(e.labels[0].innerText) : '';
  if (lb) return lb;
  const val = (forceMaskVal || __agyIsPwd(e)) ? '' : (e.value || '');
  return norm(e.innerText || val || e.placeholder || e.title || e.alt || e.name || '');
};
const __agyInModal = (e) => {
  let cur = e;
  for (let i = 0; i < 96 && cur; i++) {
    if (cur.nodeType === 1) {
      const tag = cur.tagName;
      const role = ((cur.getAttribute && cur.getAttribute('role')) || '').toLowerCase();
      const ariaHidden = cur.getAttribute && cur.getAttribute('aria-hidden') === 'true';
      const isDlg = (tag === 'DIALOG' && cur.hasAttribute('open'))
        || (!ariaHidden && (role === 'dialog' || role === 'alertdialog' || (cur.getAttribute && cur.getAttribute('aria-modal') === 'true')));
      if (isDlg && __agyVis(cur)) return true;
    }
    if (cur.parentElement) { cur = cur.parentElement; continue; }
    const root = cur.getRootNode ? cur.getRootNode() : null;
    if (root && root.host && root.host !== cur) { cur = root.host; continue; }
    break;
  }
  return false;
};
const __agyInViewport = (e, r, doc) => {
  const d = doc || e.ownerDocument;
  const win = d && d.defaultView;
  if (!win || !r || r.width <= 0 || r.height <= 0) return false;
  const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
  if (cx < 0 || cy < 0 || cx >= win.innerWidth || cy >= win.innerHeight) return false;
  if (d !== document) {
    let curWin = win, curX = cx, curY = cy, reachedTop = false;
    for (let depth = 0; depth < 64 && curWin && curWin.frameElement; depth++) {
      const fe = curWin.frameElement;
      const pDoc = fe.ownerDocument;
      const pWin = pDoc && pDoc.defaultView;
      if (!pWin) return false;
      const fr = fe.getBoundingClientRect();
      const fcs = (pWin.getComputedStyle && pWin.getComputedStyle(fe)) || {};
      const offL = (parseFloat(fcs.borderLeftWidth) || fe.clientLeft || 0) + (parseFloat(fcs.paddingLeft) || 0);
      const offT = (parseFloat(fcs.borderTopWidth) || fe.clientTop || 0) + (parseFloat(fcs.paddingTop) || 0);
      const offR = (parseFloat(fcs.borderRightWidth) || 0) + (parseFloat(fcs.paddingRight) || 0);
      const offB = (parseFloat(fcs.borderBottomWidth) || 0) + (parseFloat(fcs.paddingBottom) || 0);
      const cW = Math.max(0, fr.width - offL - offR);
      const cH = Math.max(0, fr.height - offT - offB);
      if (curX < 0 || curY < 0 || curX >= cW || curY >= cH) return false;
      curX += fr.left + offL;
      curY += fr.top + offT;
      if (curX < 0 || curY < 0 || curX >= pWin.innerWidth || curY >= pWin.innerHeight) return false;
      if (pDoc === document) { reachedTop = true; break; }
      curWin = pWin;
    }
    if (!reachedTop) return false;
  }
  return true;
};
const __agyStoreResolved = (el) => {
  const w = window;
  w.__agyLastTok = (w.__agyLastTok || 0) + 1;
  const tok = w.__agyLastTok;
  w.__agyLastMap = w.__agyLastMap || Object.create(null);
  w.__agyLastMap[tok] = el;
  const old = tok - 16;
  if (old > 0 && w.__agyLastMap[old]) delete w.__agyLastMap[old];
  return tok;
};
const __agyScrollFrameIfNeeded = (doc) => {
  if (!doc || doc === document) return;
  const chain = [];
  let curWin = doc.defaultView;
  for (let i = 0; i < 64 && curWin && curWin.frameElement; i++) {
    const fe = curWin.frameElement;
    chain.push(fe);
    const pDoc = fe.ownerDocument;
    if (!pDoc || pDoc === document) break;
    curWin = pDoc.defaultView;
  }
  for (let i = chain.length - 1; i >= 0; i--) {
    const fe = chain[i];
    const pWin = fe.ownerDocument && fe.ownerDocument.defaultView;
    if (!pWin) continue;
    const fr = fe.getBoundingClientRect();
    if (fr.top < 0 || fr.left < 0 || fr.bottom > pWin.innerHeight || fr.right > pWin.innerWidth) {
      fe.scrollIntoView({ block: 'center', inline: 'center' });
    }
  }
};
"""

DOM_SNAPSHOT_JS = r"""(opts => {
""" + _DOM_LIB_JS + r"""
  const root = opts.selector ? document.querySelector(opts.selector) : document.documentElement;
  if (!root) return { error: 'Selector not found: ' + opts.selector };
  window.__agyRefs = window.__agyRefs || Object.create(null);
  let nextRef = opts.startRef || 1;
  const allNodes = [];
  __agyWalk(root, document, allNodes, 0);
  const norm = s => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const q = norm(opts.query || '');
  const interactiveRe = /^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY|DETAILS|OPTION)$/;
  const roleRe = /^(button|link|tab|menuitem|menuitemcheckbox|menuitemradio|option|checkbox|radio|switch|combobox|textbox|searchbox|spinbutton|slider)$/;
  const items = [];
  const cap = opts.maxElements || 150;
  for (const { el, doc } of allNodes) {
    const tag = el.tagName;
    const role = (el.getAttribute('role') || '').toLowerCase();
    const isCE = el.getAttribute('contenteditable') === 'true' || el.isContentEditable;
    const ti = el.getAttribute('tabindex');
    const isInter = interactiveRe.test(tag) || roleRe.test(role) || isCE || el.hasAttribute('onclick') || (ti !== null && ti !== '-1');
    if (!isInter) continue;
    if (tag === 'INPUT' && (el.type || '').toLowerCase() === 'hidden') continue;
    if (tag === 'A' && !el.hasAttribute('href') && !role && !el.hasAttribute('onclick')) continue;
    if (!__agyVis(el)) continue;
    const lbl = __agyLabel(el);
    if (q && !norm(lbl).includes(q) && !norm(tag).includes(q) && !norm(el.id).includes(q) && !norm(el.placeholder).includes(q)) continue;
    const r = el.getBoundingClientRect();
    const [ox, oy] = __agyFrameOffset(doc);
    const ref = nextRef++;
    window.__agyRefs[ref] = { el, doc };
    const occ = __agyOccludedBy(el, r);
    const itype = tag === 'INPUT' ? __agyInputType(el) : '';
    const isPwd = itype === 'password';
    const entry = {
      ref,
      tag: tag.toLowerCase(),
      role: role || '',
      type: itype,
      name: lbl.slice(0, 80),
      id: el.id ? String(el.id).slice(0, 40) : '',
      x: Math.round(r.left + ox),
      y: Math.round(r.top + oy),
      w: Math.round(r.width),
      h: Math.round(r.height),
      cx: Math.round(r.left + ox + r.width / 2),
      cy: Math.round(r.top + oy + r.height / 2),
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      inFrame: doc !== document,
      occluded: occ || '',
    };
    if (tag === 'INPUT' || tag === 'TEXTAREA') {
      entry.value = isPwd ? '<password>' : String(el.value || '').slice(0, 80);
      if (el.checked !== undefined && (itype === 'checkbox' || itype === 'radio')) entry.checked = !!el.checked;
      if (el.readOnly) entry.readonly = true;
    } else if (tag === 'SELECT') {
      const selOpt = el.options && el.selectedIndex >= 0 ? el.options[el.selectedIndex] : null;
      entry.value = selOpt ? String(selOpt.text || selOpt.value).slice(0, 60) : '';
      entry.options = [...(el.options || [])].slice(0, 20).map(o => String(o.text || o.value).slice(0, 40));
    } else if (el.hasAttribute('aria-checked')) {
      entry.checked = el.getAttribute('aria-checked') === 'true';
    } else if (el.hasAttribute('aria-expanded')) {
      entry.expanded = el.getAttribute('aria-expanded') === 'true';
    }
    items.push(entry);
    if (items.length >= cap) break;
  }
  return { items, nextRef, count: items.length };
})"""

AB_RESOLVE_REF_JS = r"""(q => {
""" + _DOM_LIB_JS + r"""
  const bag = window.__agyRefs || {};
  const rec = bag[q.ref];
  if (!rec || !rec.el || !rec.el.isConnected) return { error: 'stale_or_unknown_ref' };
  const el = rec.el, doc = rec.doc || el.ownerDocument;
  const win = doc.defaultView;
  if (q.scroll !== false) __agyScrollFrameIfNeeded(doc);
  const r0 = el.getBoundingClientRect();
  const fullyInVp = r0.width > 0 && r0.height > 0 && win && r0.top >= 0 && r0.left >= 0 && r0.bottom <= win.innerHeight && r0.right <= win.innerWidth;
  if (q.scroll !== false && !fullyInVp) el.scrollIntoView({ block: 'center', inline: 'center' });
  const r1 = el.getBoundingClientRect();
  if (r1.width <= 0 || r1.height <= 0) return { error: 'Element is hidden or 0x0 now' };
  const occ1 = __agyOccludedBy(el, r1) || (!__agyInViewport(el, r1, doc) ? 'offscreen' : null);
  const wasPwd = __agyIsPwd(el);
  if (q.focus && !occ1) {
    try { el.focus({ preventScroll: true }); } catch (_) { el.focus(); }
  }
  const isPwdNow = wasPwd || __agyIsPwd(el);
  const r = el.getBoundingClientRect();
  const [ox, oy] = __agyFrameOffset(doc);
  const occFinal = !el.isConnected ? 'detached' : (__agyOccludedBy(el, r) || (!__agyInViewport(el, r, doc) ? 'offscreen' : null));
  return {
    x: r.left + ox + r.width / 2,
    y: r.top + oy + r.height / 2,
    tag: el.tagName.toLowerCase(),
    type: isPwdNow ? 'password' : (el.tagName === 'INPUT' ? __agyInputType(el) : String(el.type || '').toLowerCase()),
    label: __agyLabel(el, isPwdNow).slice(0, 60),
    occludedBy: occFinal,
    disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
    targetToken: __agyStoreResolved(el),
  };
})"""

AB_FIND_JS_V2 = r"""(q => {
""" + _DOM_LIB_JS + r"""
  const all = [];
  __agyWalk(document.documentElement, document, all, 0);
  const rankTier = (arr) => {
    if (q.index != null || arr.length <= 1) return arr;
    const scored = arr.map((item, pos) => {
      const r = item.el.getBoundingClientRect();
      const inVp = __agyInViewport(item.el, r, item.doc);
      const occ = inVp ? __agyOccludedBy(item.el, r) : null;
      const inMod = __agyInModal(item.el);
      let score = 1;
      if (inVp && occ) score = 0;
      else if (inMod && inVp) score = 4;
      else if (inMod) score = 3;
      else if (inVp) score = 2;
      return { item, pos, score };
    });
    scored.sort((a, b) => (b.score - a.score) || (a.pos - b.pos));
    return scored.map(s => s.item);
  };
  let matches = [];
  if (q.selector) {
    for (const { el, doc } of all) {
      try { if (el.matches(q.selector) && __agyVis(el)) matches.push({ el, doc }); } catch (_) {}
    }
    matches = rankTier(matches);
  } else if (q.text) {
    const norm = s => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase(), t = norm(q.text);
    const interRe = /^(A|BUTTON|INPUT|SELECT|TEXTAREA|LABEL|SUMMARY)$/;
    const exact = [], partial = [], anyExact = [];
    for (const item of all) {
      const { el } = item;
      if (!__agyVis(el)) continue;
      const role = (el.getAttribute('role') || '').toLowerCase();
      const lbl = norm(__agyLabel(el));
      if (!lbl) continue;
      if (interRe.test(el.tagName) || role || el.hasAttribute('onclick') || el.isContentEditable) {
        if (lbl === t) exact.push(item);
        else if (lbl.includes(t)) partial.push(item);
      } else if (norm(el.innerText) === t) {
        anyExact.push(item);
      }
    }
    anyExact.sort((a, b) => a.el.innerText.length - b.el.innerText.length);
    matches = [...rankTier(exact), ...rankTier(partial), ...rankTier(anyExact)];
  }
  const idx = (q.index == null) ? 0 : q.index;
  const pick = matches[idx];
  if (!pick) return null;
  const { el, doc } = pick;
  const win = doc.defaultView;
  const r0 = el.getBoundingClientRect();
  const inVp0 = __agyInViewport(el, r0, doc);
  const occ0 = inVp0 ? __agyOccludedBy(el, r0) : null;
  if (q.index == null && inVp0 && occ0) {
    const [ox0, oy0] = __agyFrameOffset(doc);
    return {
      x: r0.left + ox0 + r0.width / 2,
      y: r0.top + oy0 + r0.height / 2,
      tag: el.tagName.toLowerCase(),
      type: (el.tagName === 'INPUT' ? __agyInputType(el) : String(el.type || '').toLowerCase()),
      label: __agyLabel(el).slice(0, 60),
      occludedBy: occ0,
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      targetToken: __agyStoreResolved(el),
    };
  }
  __agyScrollFrameIfNeeded(doc);
  const rPre = el.getBoundingClientRect();
  const fullyInVp = rPre.width > 0 && rPre.height > 0 && win && rPre.top >= 0 && rPre.left >= 0 && rPre.bottom <= win.innerHeight && rPre.right <= win.innerWidth;
  if (!fullyInVp) el.scrollIntoView({ block: 'center', inline: 'center' });
  const r1 = el.getBoundingClientRect();
  if (r1.width <= 0 || r1.height <= 0) return null;
  const occ1 = __agyOccludedBy(el, r1) || (!__agyInViewport(el, r1, doc) ? 'offscreen' : null);
  const wasPwd = __agyIsPwd(el);
  if (q.focus && !occ1) {
    try { el.focus({ preventScroll: true }); } catch (_) { el.focus(); }
  }
  const isPwdNow = wasPwd || __agyIsPwd(el);
  const r = el.getBoundingClientRect();
  const [ox, oy] = __agyFrameOffset(doc);
  const occFinal = !el.isConnected ? 'detached' : (__agyOccludedBy(el, r) || (!__agyInViewport(el, r, doc) ? 'offscreen' : null));
  return {
    x: r.left + ox + r.width / 2,
    y: r.top + oy + r.height / 2,
    tag: el.tagName.toLowerCase(),
    type: isPwdNow ? 'password' : (el.tagName === 'INPUT' ? __agyInputType(el) : String(el.type || '').toLowerCase()),
    label: __agyLabel(el, isPwdNow).slice(0, 60),
    occludedBy: occFinal,
    disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
    targetToken: __agyStoreResolved(el),
  };
})"""

REACT_SET_VALUE_JS = r"""(q => {
""" + _DOM_LIB_JS + r"""
  const findSel = sel => {
    const direct = document.querySelector(sel);
    if (direct) return direct;
    const all = [];
    __agyWalk(document.documentElement, document, all, 0);
    for (const { el } of all) { try { if (el.matches(sel)) return el; } catch (_) {} }
    return null;
  };
  let el = null;
  if (q.targetToken != null) {
    const tokEl = window.__agyLastMap ? window.__agyLastMap[q.targetToken] : null;
    if (!tokEl || !tokEl.isConnected) return { error: 'stale_target_token' };
    el = tokEl;
  } else if (q.ref != null) {
    const rec = (window.__agyRefs || {})[q.ref];
    if (!rec || !rec.el || !rec.el.isConnected) return { error: 'stale_or_unknown_ref' };
    el = rec.el;
  } else {
    el = q.selector ? findSel(q.selector) : document.activeElement;
  }
  if (!el || !el.isConnected) return { error: 'Element not found or detached' };
  let wasPwd = __agyIsPwd(el);
  el.focus();
  if (__agyIsPwd(el)) wasPwd = true;
  const tag = el.tagName;
  const win = el.ownerDocument.defaultView || window;
  if (tag === 'INPUT' || tag === 'TEXTAREA') {
    const proto = tag === 'TEXTAREA' ? win.HTMLTextAreaElement.prototype : win.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    const tracker = el._valueTracker;
    const oldVal = el.value;
    if (desc && desc.set) desc.set.call(el, q.value); else el.value = q.value;
    if (__agyIsPwd(el)) wasPwd = true;
    if (tracker) tracker.setValue(oldVal);
    el.dispatchEvent(new win.Event('input', { bubbles: true }));
    if (__agyIsPwd(el)) wasPwd = true;
    el.dispatchEvent(new win.Event('change', { bubbles: true }));
    if (__agyIsPwd(el)) wasPwd = true;
    return { ok: true, isPassword: wasPwd, value: wasPwd ? '<password>' : String(el.value || '').slice(0, 80) };
  }
  return { ok: false, tag };
})"""

SELECT_OPTION_JS = r"""(q => {
""" + _DOM_LIB_JS + r"""
  const rankTier = (arr) => {
    if (q.index != null || arr.length <= 1) return arr;
    const scored = arr.map((item, pos) => {
      const r = item.el.getBoundingClientRect();
      const inVp = __agyInViewport(item.el, r, item.doc);
      const occ = inVp ? __agyOccludedBy(item.el, r) : null;
      const inMod = __agyInModal(item.el);
      let score = 1;
      if (inVp && occ) score = 0;
      else if (inMod && inVp) score = 4;
      else if (inMod) score = 3;
      else if (inVp) score = 2;
      return { item, pos, score };
    });
    scored.sort((a, b) => (b.score - a.score) || (a.pos - b.pos));
    return scored.map(s => s.item);
  };
  let el = null, doc = document;
  if (q.targetToken != null) {
    const tokEl = window.__agyLastMap ? window.__agyLastMap[q.targetToken] : null;
    if (!tokEl || !tokEl.isConnected) return { error: 'stale_target_token' };
    el = tokEl;
    doc = el.ownerDocument || document;
  } else if (q.ref != null) {
    const rec = (window.__agyRefs || {})[q.ref];
    if (!rec || !rec.el || !rec.el.isConnected) return { error: 'stale_or_unknown_ref' };
    el = rec.el;
    doc = rec.doc || el.ownerDocument || document;
  } else if (q.selector) {
    const all = [];
    __agyWalk(document.documentElement, document, all, 0);
    let matches = [];
    for (const item of all) {
      try { if (item.el.matches(q.selector) && __agyVis(item.el)) matches.push(item); } catch (_) {}
    }
    matches = rankTier(matches);
    const idx = (q.index == null) ? 0 : q.index;
    const pick = matches[idx];
    if (pick) { el = pick.el; doc = pick.doc || el.ownerDocument || document; }
  }
  if (!el || !el.isConnected || el.tagName !== 'SELECT') return { error: 'SELECT element not found' };
  if (!__agyVis(el)) return { error: 'SELECT element is hidden' };
  const r0 = el.getBoundingClientRect();
  const inVp0 = __agyInViewport(el, r0, doc);
  const occ0 = inVp0 ? __agyOccludedBy(el, r0) : null;
  if (occ0) return { error: "Element is covered/occluded by '" + occ0 + "': dismiss modal/overlay first", occludedBy: occ0 };
  __agyScrollFrameIfNeeded(doc);
  const win = doc.defaultView || window;
  const rPre = el.getBoundingClientRect();
  const fullyInVp = rPre.width > 0 && rPre.height > 0 && win && rPre.top >= 0 && rPre.left >= 0 && rPre.bottom <= win.innerHeight && rPre.right <= win.innerWidth;
  if (!fullyInVp) el.scrollIntoView({ block: 'center', inline: 'center' });
  const r1 = el.getBoundingClientRect();
  if (!__agyInViewport(el, r1, doc)) return { error: 'SELECT element is outside viewport' };
  const occ1 = __agyOccludedBy(el, r1);
  if (occ1) return { error: "Element is covered/occluded by '" + occ1 + "': dismiss modal/overlay first", occludedBy: occ1 };
  const want = String(q.value ?? '').trim();
  const wantLow = want.toLowerCase();
  const opts = [...(el.options || [])];
  let match = opts.find(o => o.value === want) || opts.find(o => o.text.trim().toLowerCase() === wantLow)
           || opts.find(o => o.text.trim().toLowerCase().includes(wantLow));
  if (!match) return { error: 'Option not found', available: opts.slice(0, 20).map(o => ({ value: o.value, text: o.text.trim() })) };
  try { el.focus({ preventScroll: true }); } catch (_) { el.focus(); }
  if (!el.isConnected || !__agyVis(el)) return { error: 'SELECT element detached or hidden on focus' };
  const r2 = el.getBoundingClientRect();
  if (!__agyInViewport(el, r2, doc)) return { error: 'SELECT element moved outside viewport on focus' };
  const occ2 = __agyOccludedBy(el, r2);
  if (occ2) return { error: "Element is covered/occluded by '" + occ2 + "': dismiss modal/overlay first", occludedBy: occ2 };
  const desc = Object.getOwnPropertyDescriptor(win.HTMLSelectElement.prototype, 'value');
  if (desc && desc.set) desc.set.call(el, match.value); else el.value = match.value;
  el.dispatchEvent(new win.Event('input', { bubbles: true }));
  el.dispatchEvent(new win.Event('change', { bubbles: true }));
  return { ok: true, value: match.value, text: match.text.trim() };
})"""

SOM_OVERLAY_JS = r"""(boxes => {
  document.getElementById('__agy_som_layer')?.remove();
  const wrap = document.createElement('div');
  wrap.id = '__agy_som_layer';
  wrap.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483647;margin:0;padding:0;';
  const vw = window.innerWidth, vh = window.innerHeight;
  for (const b of boxes) {
    if (b.x + b.w < 0 || b.y + b.h < 0 || b.x > vw || b.y > vh) continue;
    const box = document.createElement('div');
    box.style.cssText = `position:fixed;left:${Math.max(0,b.x)}px;top:${Math.max(0,b.y)}px;width:${Math.max(4,b.w)}px;height:${Math.max(4,b.h)}px;border:1.5px solid #facc15;box-sizing:border-box;pointer-events:none;`;
    const tag = document.createElement('span');
    tag.textContent = `[${b.ref}]`;
    const ly = b.y >= 15 ? -14 : 0;
    tag.style.cssText = `position:absolute;left:-1px;top:${ly}px;background:#111827;color:#facc15;font:700 11px/12px monospace;padding:1px 3px;border:1px solid #facc15;border-radius:2px;white-space:nowrap;`;
    box.appendChild(tag);
    wrap.appendChild(box);
  }
  document.documentElement.appendChild(wrap);
  return boxes.length;
})"""

SOM_CLEAR_JS = "document.getElementById('__agy_som_layer')?.remove(); true"

AB_RAF_SETTLE_JS = "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))"

SOM_SNAPSHOT_AND_MARK_JS = r"""(opts => {
  const snap = (""" + DOM_SNAPSHOT_JS + r""")(opts || {});
  if (snap && snap.error) return snap;
  const boxes = (snap && snap.items) || [];
  (""" + SOM_OVERLAY_JS + r""")(boxes);
  if (!boxes.length) return { items: boxes, nextRef: snap.nextRef, count: 0, marked: 0 };
  return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve({
    items: boxes,
    nextRef: snap.nextRef,
    count: boxes.length,
    marked: boxes.length,
  }))));
})"""

AB_FIND_TEXT_WALK_JS = r"""(q => {
""" + _DOM_LIB_JS + r"""
  const opts = q || {};
  const findSel = sel => {
    try {
      const direct = document.querySelector(sel);
      if (direct) return direct;
    } catch (_) {}
    const all = [];
    __agyWalk(document.documentElement, document, all, 0);
    for (const { el } of all) {
      try { if (el.matches(sel)) return el; } catch (_) {}
    }
    return null;
  };
  const shadowText = sr => {
    const parts = [];
    for (const n of (sr.childNodes || [])) {
      if (n.nodeType === 3) {
        const t = String(n.textContent || '').trim();
        if (t) parts.push(t);
      } else if (n.nodeType === 1 && !/^(STYLE|SCRIPT|NOSCRIPT|TEMPLATE)$/.test(n.tagName)) {
        const t = String(n.innerText || n.textContent || '').trim();
        if (t) parts.push(t);
      }
    }
    return parts.join('\n');
  };
  const rootEl = opts.selector ? findSel(opts.selector) : (document.body || document.documentElement);
  if (!rootEl) return null;
  const chunks = [];
  const baseTxt = String(rootEl.innerText || '').trim();
  if (baseTxt) chunks.push(baseTxt);
  const all = [];
  __agyWalk(rootEl, rootEl.ownerDocument || document, all, 0);
  const seenDocs = new Set([rootEl.ownerDocument || document]);
  for (const { el } of all) {
    if (el.shadowRoot) {
      const st = shadowText(el.shadowRoot).trim();
      if (st) chunks.push(st);
    }
    if (el.tagName === 'IFRAME') {
      try {
        const fdoc = el.contentDocument;
        if (fdoc && !seenDocs.has(fdoc)) {
          seenDocs.add(fdoc);
          const froot = fdoc.body || fdoc.documentElement;
          const ft = froot ? String(froot.innerText || '').trim() : '';
          if (ft) chunks.push(ft);
        }
      } catch (_) {}
    }
  }
  return chunks.join('\n');
})"""

AB_WAIT_WALK_JS = r"""(q => {
""" + _DOM_LIB_JS + r"""
  const opts = q || {};
  const sel = opts.selector ? String(opts.selector) : '';
  const needle = opts.text ? String(opts.text).toLowerCase() : '';
  if (!sel && !needle) return false;
  const all = [];
  __agyWalk(document.documentElement, document, all, 0);
  if (sel) {
    for (const { el } of all) {
      let matched = false;
      try { matched = !!el.matches(sel); } catch (_) { matched = false; }
      if (!matched) continue;
      if (!needle) return true;
      const subAll = [];
      __agyWalk(el, el.ownerDocument || document, subAll, 0);
      const pieces = [el.innerText || el.textContent || (__agyIsPwd(el) ? '' : (el.value || ''))];
      for (const sub of subAll) {
        if (sub.el.shadowRoot) pieces.push(sub.el.shadowRoot.textContent || '');
        if (sub.el.tagName === 'IFRAME') {
          try {
            const fb = sub.el.contentDocument && (sub.el.contentDocument.body || sub.el.contentDocument.documentElement);
            if (fb) pieces.push(fb.innerText || '');
          } catch (_) {}
        }
      }
      if (pieces.join('\n').toLowerCase().includes(needle)) return true;
    }
    return false;
  }
  const seenDocs = new Set();
  for (const { el, doc } of all) {
    if (doc && !seenDocs.has(doc)) {
      seenDocs.add(doc);
      const b = doc.body || doc.documentElement;
      if (b && String(b.innerText || '').toLowerCase().includes(needle)) return true;
    }
    if (el.shadowRoot && String(el.shadowRoot.textContent || '').toLowerCase().includes(needle)) return true;
  }
  return false;
})"""

AB_ACTIVE_IS_PASSWORD_JS = r"""(() => {
  let cur = document.activeElement;
  for (let i = 0; i < 64 && cur; i++) {
    if (cur.shadowRoot && cur.shadowRoot.activeElement && cur.shadowRoot.activeElement !== cur) {
      cur = cur.shadowRoot.activeElement;
      continue;
    }
    const tag = String(cur.tagName || '').toUpperCase();
    if (tag === 'IFRAME' || tag === 'FRAME') {
      try {
        const fd = cur.contentDocument;
        if (!fd) return 'unknown';
        if (fd.activeElement && fd.activeElement !== cur) {
          cur = fd.activeElement;
          continue;
        }
      } catch (_) {
        return 'unknown';
      }
      break;
    }
    break;
  }
  if (!cur) return false;
  if ((cur.shadowRoot && cur.shadowRoot.activeElement && cur.shadowRoot.activeElement !== cur)
      || String(cur.tagName || '').toUpperCase() === 'IFRAME'
      || String(cur.tagName || '').toUpperCase() === 'FRAME') {
    return 'unknown';
  }
  if (String(cur.tagName || '').toUpperCase() !== 'INPUT') return false;
  const tp = String(cur.type || (cur.getAttribute && cur.getAttribute('type')) || '').toLowerCase();
  return tp === 'password';
})()"""


def set_window_rect_or_state(u32, hwnd: int, state: str | None = None, rect: list[int] | None = None) -> dict:
    """Apply window state ('normal'|'maximized'|'minimized') via ShowWindow and/or [x, y, width, height] via SetWindowPos."""
    h = int(hwnd or 0)
    if isinstance(u32, ctypes.CDLL):
        u32.IsWindow.argtypes = [wintypes.HWND]
        u32.IsWindow.restype = wintypes.BOOL
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u32.SetWindowPos.restype = wintypes.BOOL
        u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u32.GetWindowRect.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.IsZoomed.argtypes = [wintypes.HWND]
        u32.IsZoomed.restype = wintypes.BOOL
        if hasattr(u32, "GetAncestor"):
            u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            u32.GetAncestor.restype = wintypes.HWND
    st = None
    if state is not None:
        if not isinstance(state, str) or state not in ("normal", "restore", "maximized", "maximize", "minimized", "minimize"):
            raise ValueError(f"Unsupported window state {state!r}; expected 'normal', 'maximized', or 'minimized'")
        st = state

    if not h or not u32.IsWindow(h):
        raise RuntimeError(f"Window HWND {hwnd} does not exist")
    try:
        if hasattr(u32, "GetAncestor"):
            h = int(u32.GetAncestor(h, 2) or h)
    except Exception:
        pass

    parsed_rect = None
    if rect is not None:
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            raise ValueError("rect must be [x, y, width, height]")
        rx, ry, rw, rh = [int(round(float(v))) for v in rect]
        if rw <= 0 or rh <= 0:
            raise ValueError(f"Invalid rect dimensions {rect!r}: width and height must be > 0")
        parsed_rect = (rx, ry, rw, rh)

    if parsed_rect is not None:
        is_iconic = bool(u32.IsIconic(h)) if hasattr(u32, "IsIconic") else False
        is_zoomed = bool(u32.IsZoomed(h)) if hasattr(u32, "IsZoomed") else False
        if st in ("normal", "restore") or is_iconic or is_zoomed:
            u32.ShowWindow(h, 9)  # SW_RESTORE
        rx, ry, rw, rh = parsed_rect
        u32.SetWindowPos(h, 0, rx, ry, rw, rh, 0x0004 | 0x0010)  # SWP_NOZORDER | SWP_NOACTIVATE

    if st is not None:
        sw_map = {
            "normal": 9,     # SW_RESTORE
            "restore": 9,
            "maximized": 3,  # SW_MAXIMIZE
            "maximize": 3,
            "minimized": 6,  # SW_MINIMIZE
            "minimize": 6,
        }
        if parsed_rect is None or st not in ("normal", "restore"):
            u32.ShowWindow(h, sw_map[st])

    l, t, r, b = dwm_window_bounds(u32, h)
    is_min = bool(u32.IsIconic(h)) if hasattr(u32, "IsIconic") else False
    is_max = bool(u32.IsZoomed(h)) if hasattr(u32, "IsZoomed") else False
    final_state = "minimized" if is_min else ("maximized" if is_max else "normal")
    w_px = max(0, int(r - l))
    h_px = max(0, int(b - t))
    return {
        "hwnd": h,
        "state": final_state,
        "x": int(l),
        "y": int(t),
        "width": w_px,
        "height": h_px,
        "rect": [int(l), int(t), w_px, h_px],
    }


# ---------------------------------------------------------------- Privacy, Calling & Presence classifiers
_CALL_TITLE_RE = re.compile(
    r"\b(video call|voice call|incoming call|on a call|calling\.\.\.|in a meeting|zoom meeting|"
    r"cuộc gọi|đang gọi|gọi video|gọi thoại|đang chia sẻ màn hình|sharing your screen)\b",
    re.I,
)
_EXPLICIT_CALL_TITLE_RE = re.compile(
    r"\b(incoming call|on a call|zoom meeting|cuộc gọi|đang gọi|đang chia sẻ màn hình|"
    r"meet\s*[-–]\s*[a-z]{3}-[a-z]{4}-[a-z]{3})\b",
    re.I,
)
_CALL_URL_RE = re.compile(
    r"(messenger\.com/(group)?call|facebook\.com/groupcall|zoom\.us/(wc|j)/|meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3})",
    re.I,
)
_WORK_PORTAL_SUFFIXES = (
    "gdt.gov.vn", "dichvucong.gov.vn", "dangkykinhdoanh.gov.vn",
    "baohiemxahoi.gov.vn", "customs.gov.vn", "misa.vn",
)
_COMMS_HOSTS = (
    "messenger.com", "zalo.me", "meet.google.com", "zoom.us",
    "teams.microsoft.com", "teams.live.com", "discord.com",
    "web.whatsapp.com", "web.telegram.org", "slack.com", "skype.com",
)
_BANK_HOSTS = (
    "vietcombank.com.vn", "techcombank.com", "techcombank.com.vn", "mbbank.com.vn",
    "acb.com.vn", "bidv.com.vn", "vietinbank.vn", "tpb.vn", "vpbank.com.vn",
    "sacombank.com.vn", "vib.com.vn", "hdbank.com.vn", "ocb.com.vn", "shb.com.vn",
    "agribank.com.vn", "msb.com.vn", "seabank.com.vn", "timo.vn", "cake.vn",
    "momo.vn", "zalopay.vn", "vnpay.vn", "paypal.com", "stripe.com", "wise.com",
    "binance.com", "okx.com", "coinbase.com", "bitwarden.com", "1password.com",
    "lastpass.com", "dashlane.com",
)
_BANK_SUB_RE = re.compile(r"(^|\.)(ibanking|ebanking|smartbanking|digibank|onlinebanking)\b", re.I)
_BANK_PATH_RE = re.compile(r"/(chuyen-tien|chuyen_tien|wire-transfer|otp-verify)\b", re.I)
_BANK_TITLE_RE = re.compile(
    r"\b(vcb digibank|vietcombank|techcombank|mbbank|bidv smartbanking|vietinbank ipay|"
    r"tpbank|vpbank neo|sacombank|zalopay|1password|bitwarden|keepass)\b",
    re.I,
)
_AUTH_HOSTS = (
    "accounts.google.com", "login.microsoftonline.com", "login.live.com",
    "appleid.apple.com", "auth0.com", "okta.com", "id.zalo.me",
)
_CHAT_HOSTS = ("messenger.com", "chat.zalo.me", "web.whatsapp.com", "web.telegram.org")
_EMAIL_HOSTS = (
    "mail.google.com", "outlook.live.com", "outlook.office.com",
    "outlook.office365.com", "mail.yahoo.com", "mail.zoho.com", "proton.me",
)
_CALL_EXES = {"zoom.exe", "cpthost.exe", "teams.exe", "ms-teams.exe", "webexhost.exe", "ciscowebexstart.exe"}
_CHAT_EXES = {"zalo.exe", "messenger.exe", "telegram.exe", "whatsapp.exe", "viber.exe", "skype.exe", "discord.exe"}
_PWD_EXES = {"1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe"}
_EMAIL_EXES = {"outlook.exe", "olk.exe", "thunderbird.exe"}


def _host_is(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


_UNICODE_DOT_RE = re.compile(r"[\u3002\uff0e\uff61]")


def _clean_url_for_classify(url: str) -> str:
    return "".join(ch for ch in (url or "").strip() if ord(ch) >= 32 and not (0x7F <= ord(ch) <= 0x9F))


def _normalize_special_url_slashes(url: str) -> str:
    m_sch = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):(.*)$", url)
    if not m_sch:
        return url
    sch = m_sch.group(1).lower()
    if sch not in ("http", "https", "ws", "wss", "ftp", "file"):
        return url
    rest = m_sch.group(2)
    q_idx = len(rest)
    for sep in ("?", "#"):
        pos = rest.find(sep)
        if pos != -1 and pos < q_idx:
            q_idx = pos
    head = rest[:q_idx].replace("\\", "/")
    if sch in ("http", "https", "ws", "wss", "ftp") and head:
        head = "//" + head.lstrip("/")
    return f"{sch}:{head}{rest[q_idx:]}"


def canonicalize_url_host(host: str) -> str:
    raw_h = (host or "").strip()
    if not raw_h:
        return ""
    try:
        h = unquote(raw_h)
    except Exception:
        h = raw_h
    h = "".join(ch for ch in h if ord(ch) >= 32 and not (0x7F <= ord(ch) <= 0x9F))
    h = _UNICODE_DOT_RE.sub(".", h)
    h = unicodedata.normalize("NFKC", h).lower().rstrip(".")
    if not h or ":" in h or h.isascii():
        return h
    labels: list[str] = []
    for lbl in h.split("."):
        if not lbl or lbl.isascii():
            labels.append(lbl)
            continue
        try:
            labels.append(lbl.encode("idna").decode("ascii").lower())
        except Exception:
            labels.append(lbl)
    return ".".join(labels).rstrip(".")


_SINGLE_DOT_SEGMENTS = {".", "%2e"}
_DOUBLE_DOT_SEGMENTS = {"..", ".%2e", "%2e.", "%2e%2e"}
_NON_SEP_PCT_RE = re.compile(r"%(?![2][fF]|[5][cC])[0-9a-fA-F]{2}")


def _unquote_path_segment(seg: str) -> str:
    try:
        return _NON_SEP_PCT_RE.sub(lambda m: unquote(m.group(0)), seg)
    except Exception:
        return seg


def canonicalize_url_path(path: str) -> str:
    if not path:
        return ""
    p = path.replace("\\", "/")
    leading_slash = p.startswith("/")
    body = p[1:] if leading_slash else p
    raw_segs = body.split("/")
    last_idx = len(raw_segs) - 1
    parts: list[str] = []
    for idx, seg in enumerate(raw_segs):
        low = seg.lower()
        if low in _SINGLE_DOT_SEGMENTS:
            if idx == last_idx:
                parts.append("")
            continue
        if low in _DOUBLE_DOT_SEGMENTS:
            if parts:
                parts.pop()
            if idx == last_idx:
                parts.append("")
            continue
        parts.append(_unquote_path_segment(seg))
    out = ("/" if leading_slash else "") + "/".join(parts)
    try:
        out = unquote(out)
    except Exception:
        pass
    out = out.replace("\\", "/")
    if not out and leading_slash:
        return "/"
    return re.sub(r"/+", "/", out)


def canonicalize_url_for_classify(url: str) -> tuple[str, str, str]:
    raw = _clean_url_for_classify(url)
    if not raw:
        return "", "", ""
    raw = _normalize_special_url_slashes(raw)
    try:
        u = urlsplit(raw)
    except Exception:
        return "", "", ""
    scheme = (u.scheme or "").lower()
    host = canonicalize_url_host(u.hostname or "")
    path = canonicalize_url_path(u.path or "")
    return scheme, host, path


def _is_call_host_path(host: str, path: str) -> bool:
    if _host_is(host, "messenger.com") and re.match(r"^/(?:group)?call(?:/|$)", path):
        return True
    if _host_is(host, "facebook.com") and re.match(r"^/(?:group)?call(?:/|$)", path):
        return True
    if _host_is(host, "zoom.us") and re.match(r"^/(?:wc|j|s)(?:/|$)", path):
        return True
    if _host_is(host, "meet.google.com") and (
        re.match(r"^/[a-z]{3}-[a-z]{4}-[a-z]{3}(?:/|$)", path)
        or path.startswith(("/lookup/", "/_meet/"))
    ):
        return True
    if (_host_is(host, "teams.microsoft.com") or _host_is(host, "teams.live.com")) and (
        "/meetup-join/" in path or path.startswith("/meet/")
    ):
        return True
    return False


def is_local_or_test_url(url: str) -> bool:
    """True for localhost/file/about/RFC-2606 test URLs that must never trip privacy blockers."""
    scheme, host, _ = canonicalize_url_for_classify(url)
    if not scheme and not host:
        return False
    if scheme in ("about", "file"):
        return True
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        return True
    return any(_host_is(host, d) for d in ("example.com", "example.org", "example.net"))


def classify_browser_tab(
    url: str,
    title: str = "",
    audible: bool = False,
    muted: bool = False,
    window_type: str = "normal",
) -> str | None:
    """Return 'CALLING' | 'BANKING' | 'AUTH' | 'PRIVATE_CHAT' | 'EMAIL' | None."""
    clean_u = _clean_url_for_classify(url)
    if is_local_or_test_url(clean_u):
        return None
    scheme, host, raw_path = canonicalize_url_for_classify(clean_u)
    path = raw_path.lower()
    ttl = (title or "").lower()

    if scheme in ("chrome", "edge"):
        if any(k in (host + path) for k in ("password", "wallet", "settings/payments")):
            return "BANKING"
        return None

    is_work_portal = any(_host_is(host, d) for d in _WORK_PORTAL_SUFFIXES)
    is_fb_dm = _host_is(host, "facebook.com") and path.startswith(("/messages", "/groupcall", "/call", "/e2ee"))
    is_comms = is_fb_dm or any(_host_is(host, d) for d in _COMMS_HOSTS)

    if (
        (is_comms and ((audible and not muted) or window_type == "popup" or _CALL_TITLE_RE.search(ttl)))
        or _is_call_host_path(host, path)
        or _CALL_URL_RE.search(f"{host}{path}")
        or _EXPLICIT_CALL_TITLE_RE.search(ttl)
    ):
        return "CALLING"

    if not is_work_portal and (
        any(_host_is(host, d) for d in _BANK_HOSTS)
        or _BANK_SUB_RE.search(host)
        or _BANK_PATH_RE.search(path)
    ):
        return "BANKING"

    if (
        any(_host_is(host, d) for d in _AUTH_HOSTS)
        or (host == "github.com" and path.startswith("/login"))
        or (not is_work_portal and any(s in path for s in ("/oauth/authorize", "/oauth2/auth", "/2fa", "/mfa")))
    ):
        return "AUTH"

    if (
        any(_host_is(host, d) for d in _CHAT_HOSTS)
        or (_host_is(host, "facebook.com") and path.startswith(("/messages", "/e2ee")))
        or (_host_is(host, "discord.com") and path.startswith("/channels/@me"))
    ):
        return "PRIVATE_CHAT"

    if any(_host_is(host, d) for d in _EMAIL_HOSTS):
        return "EMAIL"

    return None


_HOST_EDITOR_EXES = {"antigravity.exe", "agy.exe", "claude.exe", "code.exe", "windowsterminal.exe",
                     "powershell.exe", "pwsh.exe", "cmd.exe", "conhost.exe"}


def classify_desktop_window(proc: str, title: str = "", browser_url: str = "") -> str | None:
    """Return 'CALLING' | 'BANKING' | 'PRIVATE_CHAT' | 'EMAIL' | None for a desktop HWND."""
    p = (proc or "").lower()
    if p in _HOST_EDITOR_EXES:
        return None
    if browser_url:
        cat = classify_browser_tab(browser_url, title)
        if cat in ("CALLING", "BANKING", "PRIVATE_CHAT", "EMAIL"):
            return cat
    ttl = (title or "").lower()
    if p in _PWD_EXES or _BANK_TITLE_RE.search(ttl):
        return "BANKING"
    if (p in _CALL_EXES and ttl) or (
        (p in _CHAT_EXES or p in {"chrome.exe", "msedge.exe", "brave.exe", "coccoc.exe"})
        and (_CALL_TITLE_RE.search(ttl) or _EXPLICIT_CALL_TITLE_RE.search(ttl))
    ):
        return "CALLING"
    if p in _CHAT_EXES:
        return "PRIVATE_CHAT"
    if p in _EMAIL_EXES:
        return "EMAIL"
    return None


# ---------------------------------------------------------------- Privilege, UI region presets & Macro-to-Python
_SCRIPTS_DIR = Path(__file__).resolve().parent
def _default_ui_regions_path() -> Path:
    local = _SCRIPTS_DIR / "ui_regions.json"
    if local.is_file():
        return local
    shared = Path(sys.prefix) / "share" / "agy-cpt-use-mcp" / "ui_regions.json"
    if shared.is_file():
        return shared
    try:
        import site
        if site.USER_BASE:
            user_shared = Path(site.USER_BASE) / "share" / "agy-cpt-use-mcp" / "ui_regions.json"
            if user_shared.is_file():
                return user_shared
    except Exception:
        pass
    return local


UI_REGIONS_PATH = _default_ui_regions_path()
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20
_ERROR_ACCESS_DENIED = 5
_WIN_ACCESSORS_LOCKED_CACHE: dict[str, object] = {}


def _advapi32():
    adv = _WIN_ACCESSORS_LOCKED_CACHE.get("advapi32")
    if adv is None:
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        adv.OpenProcessToken.restype = wintypes.BOOL
        adv.GetTokenInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        adv.GetTokenInformation.restype = wintypes.BOOL
        _WIN_ACCESSORS_LOCKED_CACHE["advapi32"] = adv
    return adv


def _k32_safe():
    k = _WIN_ACCESSORS_LOCKED_CACHE.get("kernel32")
    if k is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        k.GetCurrentProcess.restype = wintypes.HANDLE
        _WIN_ACCESSORS_LOCKED_CACHE["kernel32"] = k
    return k


def _u32_safe():
    u = _WIN_ACCESSORS_LOCKED_CACHE.get("user32")
    if u is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        _WIN_ACCESSORS_LOCKED_CACHE["user32"] = u
    return u


def is_current_process_elevated() -> bool:
    """True when the current Antigravity/MCP Python process runs elevated (Admin)."""
    try:
        adv = _advapi32()
        k = _k32_safe()
        tok = wintypes.HANDLE()
        if not adv.OpenProcessToken(k.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(tok)):
            return False
        try:
            elev = wintypes.DWORD(0)
            sz = wintypes.DWORD(ctypes.sizeof(elev))
            if adv.GetTokenInformation(tok, _TOKEN_ELEVATION, ctypes.byref(elev), sz, ctypes.byref(sz)):
                return bool(elev.value != 0)
            return False
        finally:
            if tok.value:
                k.CloseHandle(tok)
    except Exception:
        return False


def is_window_elevated(hwnd: int, u32_mod=None, k32_mod=None, adv_mod=None) -> bool:
    """True when hwnd belongs to an elevated/protected process (or OpenProcess/OpenProcessToken fails with Access Denied)."""
    if not hwnd or int(hwnd) <= 0:
        return False
    try:
        u = u32_mod or _u32_safe()
        k = k32_mod or _k32_safe()
        adv = adv_mod or _advapi32()
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        if not pid.value:
            return False
        ctypes.set_last_error(0)
        ph = k.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not ph:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        tok = wintypes.HANDLE()
        try:
            ctypes.set_last_error(0)
            if not adv.OpenProcessToken(ph, _TOKEN_QUERY, ctypes.byref(tok)):
                return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
            elev = wintypes.DWORD(0)
            sz = wintypes.DWORD(ctypes.sizeof(elev))
            if adv.GetTokenInformation(tok, _TOKEN_ELEVATION, ctypes.byref(elev), sz, ctypes.byref(sz)):
                return bool(elev.value != 0)
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        finally:
            if tok.value:
                k.CloseHandle(tok)
            k.CloseHandle(ph)
    except Exception:
        return False


def load_ui_regions(config_path: Path | str | None = None) -> dict:
    p = Path(config_path) if config_path else UI_REGIONS_PATH
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return {str(k).lower(): v for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


_UWP_TITLE_MAP = {"calculator": "calc.exe", "may tinh": "calc.exe"}


def _fold_title(t: str) -> str:
    import unicodedata
    s = (t or "").replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn").lower().strip()


def resolve_app_region(app_name: str, preset: str | None = None, width: int = 0, height: int = 0,
                       regions: dict | None = None, title: str = "") -> list[int] | None:
    """Resolve [x1, y1, x2, y2] pixels for an app preset; supports proportional [0..1] floats, pixel boxes, and UWP hosts."""
    cfg = regions if regions is not None else load_ui_regions()
    key_app = (app_name or "").strip().lower()
    entry = cfg.get(key_app)
    if entry is None and title:
        tl = _fold_title(title)
        for alias, target in _UWP_TITLE_MAP.items():
            if alias in tl and target in cfg:
                entry = cfg[target]
                break
        if entry is None:
            for k, v in cfg.items():
                stem = k[:-4] if k.endswith(".exe") else k
                if len(stem) >= 3 and re.search(rf"\b{re.escape(stem)}\b", tl):
                    entry = v
                    break
    if entry is None:
        return None
    spec = entry
    if isinstance(entry, dict):
        key = (preset or "default").strip().lower()
        norm_entry = {str(k).lower(): v for k, v in entry.items()}
        spec = norm_entry.get(key)
        if spec is None and not preset:
            spec = norm_entry.get("default") or next(iter(norm_entry.values()), None)
    if not isinstance(spec, (list, tuple)) or len(spec) != 4:
        return None
    vals = [float(v) for v in spec]
    is_ratio = any(isinstance(v, float) and 0.0 < v < 1.0 for v in spec) or all(0.0 <= v <= 1.0 and isinstance(v, float) for v in spec)
    if is_ratio:
        if width <= 0 or height <= 0:
            raise ValueError(f"Window dimensions required to scale proportional region {spec!r}")
        x1 = max(0, min(width - 1, int(round(vals[0] * width))))
        y1 = max(0, min(height - 1, int(round(vals[1] * height))))
        x2 = max(x1 + 1, min(width, int(round(vals[2] * width))))
        y2 = max(y1 + 1, min(height, int(round(vals[3] * height))))
        return [x1, y1, x2, y2]
    x1, y1, x2, y2 = [int(round(v)) for v in vals]
    if width > 0 and height > 0:
        x1 = max(0, min(width - 1, x1))
        y1 = max(0, min(height - 1, y1))
        x2 = max(x1 + 1, min(width, x2))
        y2 = max(y1 + 1, min(height, y2))
    return [x1, y1, x2, y2] if x2 > x1 and y2 > y1 else None


VALID_MACRO_PARAM_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MACRO_PARAM_RE = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")
_STRICT_BRACE_SCAN_RE = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}|\{\{|\}\}")
_MACRO_REP_KEYS = ("text", "value", "url", "fill_text", "selector", "query", "ocr_query", "expect_url")


def extract_macro_placeholders(v) -> set[str]:
    out: set[str] = set()
    if isinstance(v, str):
        for m in _STRICT_BRACE_SCAN_RE.finditer(v):
            if m.group(1) is not None:
                out.add(m.group(1))
    elif isinstance(v, (list, tuple)):
        for item in v:
            out.update(extract_macro_placeholders(item))
    elif isinstance(v, dict):
        for val in v.values():
            out.update(extract_macro_placeholders(val))
    return out


def find_invalid_macro_placeholders(v) -> list[str]:
    bad: set[str] = set()
    def _walk(obj) -> None:
        if isinstance(obj, str):
            for m in _STRICT_BRACE_SCAN_RE.finditer(obj):
                if m.group(1) is None:
                    bad.add(m.group(0))
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                _walk(item)
        elif isinstance(obj, dict):
            for val in obj.values():
                _walk(val)
    _walk(v)
    return sorted(bad)


def validate_macro_params_manifest(raw_params) -> list[str]:
    if raw_params is None:
        return []
    if not isinstance(raw_params, list):
        raise ValueError("Macro 'params' metadata must be a list of parameter names")
    for mp in raw_params:
        if not isinstance(mp, str) or not VALID_MACRO_PARAM_RE.fullmatch(mp):
            raise ValueError(f"Invalid macro parameter name {mp!r}: must match [A-Za-z_][A-Za-z0-9_]*")
    return list(raw_params)


def validate_macro_params_dict(params) -> dict:
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object mapping parameter names to scalar values")
    for pk, pv in params.items():
        if not isinstance(pk, str) or not VALID_MACRO_PARAM_RE.fullmatch(pk):
            raise ValueError(f"Invalid macro parameter name {pk!r}: must match [A-Za-z_][A-Za-z0-9_]*")
        if pv is None or isinstance(pv, (dict, list, tuple, set)):
            raise ValueError("params must be an object mapping parameter names to scalar values")
    return params


def validate_macro_steps_list(steps) -> list[dict]:
    if not isinstance(steps, list):
        raise ValueError("Macro 'steps' must be a list")
    for si, st in enumerate(steps, 1):
        if not isinstance(st, dict) or not isinstance(st.get("tool"), str) or not st["tool"]:
            raise ValueError(f"Invalid macro step {si}: expected object with 'tool'")
        if st.get("args") is not None and not isinstance(st.get("args"), dict):
            raise ValueError(f"Invalid macro step {si}: 'args' must be an object")
    return steps


def _strip_batch_container(v):
    if isinstance(v, str):
        try:
            parsed = json.loads(v)
        except Exception:
            return v
        if isinstance(parsed, (list, dict)):
            return strip_macro_auth_flags(parsed)
        return v
    return strip_macro_auth_flags(v)


def strip_macro_auth_flags(obj):
    if isinstance(obj, dict):
        return {
            k: (_strip_batch_container(v) if k in ("steps", "actions") else v)
            for k, v in obj.items()
            if k not in ("force", "confirm")
        }
    if isinstance(obj, (list, tuple)):
        return [strip_macro_auth_flags(x) for x in obj]
    return obj


def parameterize_macro_steps(steps: list, params: dict | None) -> list:
    """Return a deep copy of `steps` with param literals replaced outside double-brace tokens and auth flags stripped."""
    validate_macro_steps_list(steps)
    clean_params = validate_macro_params_dict(params)
    new_steps = copy.deepcopy(steps)
    for s in new_steps:
        if isinstance(s.get("args"), dict):
            s["args"] = strip_macro_auth_flags(s["args"])
    orig_bad = find_invalid_macro_placeholders([s.get("args") or {} for s in new_steps])
    if orig_bad:
        raise ValueError(f"Invalid macro placeholder(s): {orig_bad}")
    if not clean_params:
        return new_steps
    lit_to_tok: dict[str, str] = {}
    for key, literal in sorted(clean_params.items(), key=lambda kv: (-len(str(kv[1])), kv[0])):
        lit_s = str(literal)
        if lit_s:
            lit_to_tok.setdefault(lit_s, "{{" + key + "}}")
    if not lit_to_tok:
        return new_steps
    lit_re = re.compile("|".join(re.escape(lit) for lit in lit_to_tok))

    def _sub_str(s: str) -> str:
        out_parts: list[str] = []
        pos = 0
        for m in _STRICT_BRACE_SCAN_RE.finditer(s):
            if m.start() > pos:
                out_parts.append(lit_re.sub(lambda lm: lit_to_tok[lm.group(0)], s[pos:m.start()]))
            out_parts.append(m.group(0))
            pos = m.end()
        if pos < len(s):
            out_parts.append(lit_re.sub(lambda lm: lit_to_tok[lm.group(0)], s[pos:]))
        return "".join(out_parts)

    def _rep_obj(obj) -> None:
        if not isinstance(obj, dict):
            return
        for rk in _MACRO_REP_KEYS:
            if isinstance(obj.get(rk), str):
                obj[rk] = _sub_str(obj[rk])
        if isinstance(obj.get("files"), str):
            obj["files"] = _sub_str(obj["files"])
        elif isinstance(obj.get("files"), list):
            obj["files"] = [_sub_str(f) if isinstance(f, str) else f for f in obj["files"]]
        for nk in ("steps", "actions"):
            if isinstance(obj.get(nk), list):
                for sub in obj[nk]:
                    _rep_obj(sub)

    for s in new_steps:
        if isinstance(s, dict):
            _rep_obj(s.get("args"))
    return new_steps


def macro_to_python(macro_or_path: dict | str | Path, scripts_dir: Path | str | None = None) -> str:
    """Convert an agy-computer-use macro JSON into an editable, runnable Python script using cu.handle_tool_call."""
    if isinstance(macro_or_path, (str, Path)):
        macro = json.loads(Path(macro_or_path).read_text(encoding="utf-8-sig"))
    else:
        macro = macro_or_path
    sdir = str(Path(scripts_dir) if scripts_dir else _SCRIPTS_DIR)
    name = str(macro.get("name") or "macro_run")
    desc = str(macro.get("description") or "")
    _cu_mod = sys.modules.get("agy_computer_use_mcp")
    if _cu_mod is None:
        _cu_dir = str(_SCRIPTS_DIR)
        _sp_added = _cu_dir not in sys.path
        if _sp_added:
            sys.path.insert(0, _cu_dir)
        try:
            import agy_computer_use_mcp as _cu_mod  # type: ignore
        except Exception:
            _cu_mod = None
        finally:
            if _sp_added:
                try:
                    sys.path.remove(_cu_dir)
                except ValueError:
                    pass
    if _cu_mod is not None and hasattr(_cu_mod, "_redact_macro_preview_text"):
        desc = _cu_mod._redact_macro_preview_text(desc)
    elif desc:
        def _fb_bs(s_fb: str, idx_fb: int) -> int:
            k_fb = idx_fb - 1
            while k_fb >= 0 and s_fb[k_fb] == "\\":
                k_fb -= 1
            return idx_fb - 1 - k_fb

        def _fb_find_q(s_fb: str, q_idx: int, b_open: int, start_from: int | None = None) -> int:
            q_c = s_fb[q_idx]
            j_fb = (q_idx + 1) if start_from is None else start_from
            n_fb = len(s_fb)
            while j_fb < n_fb:
                pq = s_fb.find(q_c, j_fb)
                if pq == -1:
                    return -1
                if _fb_bs(s_fb, pq) == b_open:
                    return pq
                j_fb = pq + 1
            return -1

        def _fb_in_outer_q(s_fb: str, limit: int, q_c: str, b_lvl: int) -> bool:
            in_q = False
            j_fb = 0
            while j_fb < limit:
                pq = s_fb.find(q_c, j_fb, limit)
                if pq == -1:
                    break
                if _fb_bs(s_fb, pq) == b_lvl:
                    if (not in_q) and b_lvl == 0 and q_c == "'" and pq > 0 and s_fb[pq - 1].isalnum():
                        is_py_pfx = (s_fb[pq - 1] in "rRbBuUfF") and (pq == 1 or not s_fb[pq - 2].isalnum())
                        if not is_py_pfx:
                            j_fb = pq + 1
                            continue
                    in_q = not in_q
                j_fb = pq + 1
            return in_q

        def _fb_tag_end(s_fb: str, lt_i: int) -> int:
            n_t = len(s_fb)
            jt = lt_i + 1
            while jt < n_t:
                c_t = s_fb[jt]
                if c_t in "\r\n":
                    return -1
                bl_t = 0
                while jt + bl_t < n_t and s_fb[jt + bl_t] == "\\":
                    bl_t += 1
                if jt + bl_t < n_t and s_fb[jt + bl_t] in ('"', "'"):
                    cj_t = _fb_find_q(s_fb, jt + bl_t, bl_t)
                    if cj_t != -1:
                        jt = cj_t + 1
                        continue
                if c_t == ">":
                    return jt
                jt += 1
            return -1

        def _fb_redact_opaque(s_fb: str) -> str:
            opt_iw = r"(?:[ \t]|(?:\\\\)*\\[tfv])*"
            opt_sw = r"(?:\s|(?:\\\\)*\\(?:[nrtfv]|x20|xa0|u0020|u00a0|u2028|u2029))*"
            head_re = re.compile(
                r"(?:"
                r"(?i:javascript|vbscript):(?=" + opt_sw + r"(?:[\\/]+|[a-zA-Z0-9\[@'\"`({!~_+$%#?,;.*=-]|\\+['\"`]))"
                r"|(?i:data):(?=[\\/]+|[a-zA-Z0-9\[@'\"`({!~_+$%#?,;.*=-]|\\+['\"`]|" + opt_iw + r"(?:[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+|;base64\b|,))"
                r"|(?i:mailto):(?=[\\/]+|[a-zA-Z0-9\[@'\"`({!~_+$%#?,;.*=-]|\\+['\"`]|" + opt_iw + r"(?:[^\s'\"<>@/?#]+@|\?[a-zA-Z0-9_]))"
                r"|(?i:tel|sms):(?=[\\/]+|[a-zA-Z0-9\[@'\"`({!~_+$%#?,;.*=-]|\\+['\"`])"
                r")"
            )
            void_tags = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
            ew_re = re.compile(r"^(?:\\\\)*\\(?:[nrtfv]|x20|xa0|u0020|u00a0|u2028|u2029)", re.I)
            ec_end_re = re.compile(r"(?<!\\)(?:\\\\)*\\(?:[nrtfv0]|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4})$")
            js_kw = {
                "return", "throw", "void", "typeof", "delete", "new",
                "in", "instanceof", "yield", "await",
                "const", "let", "var", "function", "async",
            }
            next_url_re = re.compile(r"(?:[a-zA-Z][a-zA-Z0-9+.-]*://|//(?=[a-zA-Z0-9\[])|(?i:javascript|vbscript|data|mailto|tel|sms|about|blob|filesystem|view-source):)")

            def _fb_find_quoted_close(s_q: str, qo_i: int, bo_i: int, ce_i: int, sch_q: str) -> int:
                q_c0 = s_q[qo_i]
                nq = len(s_q)
                is_sq = sch_q in ("javascript", "vbscript")
                dc = False
                in_ht = False
                to_i = -1
                hed = 0
                pdq = bdq = cdq = 0
                erq = True
                iq = ce_i
                while iq < nq:
                    blq = 0
                    while iq + blq < nq and s_q[iq + blq] == "\\":
                        blq += 1
                    if iq + blq < nq and s_q[iq + blq] in ('"', "'", "`"):
                        qc2 = s_q[iq + blq]
                        qp2 = iq + blq
                        if qc2 != q_c0 or blq > bo_i:
                            cj2 = _fb_find_q(s_q, qp2, blq)
                            if cj2 != -1:
                                iq = cj2 + 1
                                erq = False
                                continue
                            iq = qp2 + 1
                            continue
                        if blq == bo_i:
                            is_eq = is_sq or (sch_q == "data" and dc and not in_ht)
                            if in_ht or (sch_q == "data" and hed > 0) or (is_eq and (erq or pdq > 0 or bdq > 0 or cdq > 0)):
                                cj2 = _fb_find_q(s_q, qp2, bo_i)
                                if cj2 != -1 and _fb_find_q(s_q, cj2, bo_i) != -1:
                                    iq = cj2 + 1
                                    erq = False
                                    continue
                            return qp2
                    if blq > 0:
                        mew2 = ew_re.match(s_q[iq:])
                        if mew2:
                            iq += len(mew2.group(0))
                            continue
                        iq += blq + (1 if iq + blq < nq else 0)
                        erq = False
                        continue
                    chq = s_q[iq]
                    if sch_q == "data":
                        if chq == "," and not dc:
                            dc = True
                            erq = True
                            iq += 1
                            continue
                        if dc:
                            if (not in_ht) and chq == "<" and iq + 1 < nq and (s_q[iq + 1].isalpha() or s_q[iq + 1] in "/!?"):
                                in_ht = True
                                to_i = iq
                                iq += 1
                                continue
                            if in_ht and chq == ">":
                                in_ht = False
                                it2 = s_q[to_i + 1:iq].strip()
                                if it2 and it2[0] not in "!?":
                                    ic2 = it2.startswith("/")
                                    sc2 = it2.endswith("/")
                                    mtn2 = re.match(r"^/?([a-zA-Z][a-zA-Z0-9:-]*)", it2)
                                    tn2 = mtn2.group(1).lower() if mtn2 else ""
                                    if ic2:
                                        hed = max(0, hed - 1)
                                    elif (not sc2) and tn2 and (tn2 not in void_tags):
                                        hed += 1
                                iq += 1
                                continue
                    if (is_sq or (sch_q == "data" and dc)) and not in_ht:
                        if chq.isspace():
                            iq += 1; continue
                        if chq == "(":
                            pdq += 1; erq = True; iq += 1; continue
                        if chq == ")":
                            if pdq > 0: pdq -= 1
                            erq = False; iq += 1; continue
                        if chq == "[":
                            bdq += 1; erq = True; iq += 1; continue
                        if chq == "]":
                            if bdq > 0: bdq -= 1
                            erq = False; iq += 1; continue
                        if chq == "{":
                            cdq += 1; erq = True; iq += 1; continue
                        if chq == "}":
                            if cdq > 0: cdq -= 1
                            erq = False; iq += 1; continue
                        if chq == ";":
                            erq = False; iq += 1; continue
                        if chq in "=+?:!~*/%&|^-<>,":
                            erq = not (chq in "+-" and iq > ce_i and s_q[iq - 1] == chq)
                            iq += 1; continue
                        if chq.isalpha() or chq in "_$":
                            ids2 = iq
                            while iq < nq and (s_q[iq].isalnum() or s_q[iq] in "_$"):
                                iq += 1
                            erq = ((s_q[ids2 - 1] if ids2 > ce_i else "") != "." and s_q[ids2:iq] in js_kw)
                            continue
                        erq = False
                    iq += 1
                return -1

            out_fb: list[str] = []
            pos_fb = 0
            n_fb = len(s_fb)
            while pos_fb < n_fb:
                m_o = head_re.search(s_fb, pos_fb)
                if not m_o:
                    break
                st, ce = m_o.start(), m_o.end()
                sch_l = s_fb[st:ce - 1].lower()
                if st > 0 and s_fb[st - 1] in ('"', "'", "`"):
                    qc = s_fb[st - 1]
                    bo = _fb_bs(s_fb, st - 1)
                    if _fb_in_outer_q(s_fb, st, qc, bo):
                        cj = _fb_find_quoted_close(s_fb, st - 1, bo, ce, sch_l)
                        if cj != -1:
                            se = cj - bo
                            out_fb.append(s_fb[pos_fb:st])
                            out_fb.append("<redacted>")
                            out_fb.append(s_fb[se:cj + 1])
                            pos_fb = cj + 1
                            continue
                        out_fb.append(s_fb[pos_fb:st])
                        out_fb.append("<redacted>")
                        pos_fb = n_fb
                        break
                if st > 0 and re.match(r"[a-zA-Z0-9+.-]", s_fb[st - 1]) and not ec_end_re.search(s_fb[:st]):
                    out_fb.append(s_fb[pos_fb:ce])
                    pos_fb = ce
                    continue
                is_sc = sch_l in ("javascript", "vbscript")
                is_djs = (
                    sch_l == "data"
                    and bool(re.match(r"^\s*(?:(?:text|application)/(?:x-)?(?:javascript|ecmascript)|(?:application|text)/(?:[a-z0-9.+-]+\+)?json)\b", s_fb[ce:], re.I))
                )
                wrap_lt = (st > 0 and s_fb[st - 1] == "<")
                d_comma = False
                h_depth = 0
                pd = bd = cd = 0
                erhs = True
                i_fb = ce
                if sch_l in ("data", "mailto"):
                    while i_fb < n_fb and s_fb[i_fb] in " \t":
                        i_fb += 1
                def _fb_skip_ws(idx_w: int) -> tuple[int, bool]:
                    sw_nl = False
                    while idx_w < n_fb:
                        if s_fb[idx_w].isspace():
                            if s_fb[idx_w] in "\r\n\u2028\u2029":
                                sw_nl = True
                            idx_w += 1
                            continue
                        if s_fb[idx_w] == "\\":
                            mew_w = ew_re.match(s_fb[idx_w:])
                            if mew_w:
                                if mew_w.group(0).lower().endswith(("\\n", "\\r", "\\u2028", "\\u2029")):
                                    sw_nl = True
                                idx_w += len(mew_w.group(0))
                                continue
                        break
                    return idx_w, sw_nl

                def _fb_inner_lt_gt(gt_idx: int) -> bool:
                    if ">" not in s_fb[gt_idx + 1:]:
                        return False
                    ri, _ = _fb_skip_ws(gt_idx + 1)
                    if ri >= n_fb:
                        return False
                    rc = s_fb[ri]
                    if rc in "'\"`([+!~-" or (rc == "\\" and ri + 1 < n_fb and s_fb[ri + 1] in "'\"`"):
                        return True
                    if rc.isdigit():
                        ide = ri
                        while ide < n_fb and (s_fb[ide].isalnum() or s_fb[ide] in "._"):
                            ide += 1
                        opi, _ = _fb_skip_ws(ide)
                        return bool(opi < n_fb and (s_fb[opi] in ">?:;,+-*/%&|^=!.<[(" or re.match(r"^instanceof\b", s_fb[opi:])))
                    if rc.isalpha() or rc in "_$":
                        ide = ri
                        while ide < n_fb and (s_fb[ide].isalnum() or s_fb[ide] in "_$."):
                            ide += 1
                        if s_fb[ri:ide] in ("typeof", "void", "await", "new", "delete"):
                            return True
                        opi, _ = _fb_skip_ws(ide)
                        return bool(opi < n_fb and (s_fb[opi] in ">?:;,+-*/%&|^=!.<[(" or re.match(r"^instanceof\b", s_fb[opi:])))
                    return False

                while i_fb < n_fb:
                    ch = s_fb[i_fb]
                    is_ue = is_sc or (is_djs and d_comma)
                    if ch in ",;|" and pd == 0 and bd == 0 and cd == 0 and h_depth == 0:
                        is_dh = (sch_l == "data" and (not d_comma) and ch in (",", ";"))
                        if (not is_dh) and next_url_re.match(s_fb, i_fb + 1):
                            break
                        if sch_l == "data" and ch == ",":
                            d_comma = True
                            erhs = bool(is_djs)
                            i_fb += 1
                            continue
                        if ch == ";":
                            kn_s, _ = _fb_skip_ws(i_fb + 1)
                            erhs = bool(
                                is_ue
                                and kn_s < n_fb
                                and (
                                    re.match(
                                        r"^(?:(?:const|let|var|function|async|await|return|throw|void|typeof|delete|new|if|for|while|do|switch|try)\b|[(!~+\-\[{\"'`0-9]|\\[\"'`])",
                                        s_fb[kn_s:],
                                    )
                                    or re.match(
                                        r"^[a-zA-Z_$][a-zA-Z0-9_$.]*(?:\s|\\[trnbfv]|\\u00[0-9a-fA-F]{2})*(?:[=+\-*/%&|^!<>?:.\(\[\{;]|instanceof\b)",
                                        s_fb[kn_s:],
                                    )
                                )
                            )
                        else:
                            erhs = True if is_ue else False
                        i_fb += 1
                        continue
                    if sch_l == "data" and ch == ",":
                        d_comma = True
                    if sch_l == "data" and d_comma and (not wrap_lt) and ch == "<" and i_fb + 1 < n_fb and (s_fb[i_fb + 1].isalpha() or s_fb[i_fb + 1] in "/!?"):
                        gt_j = _fb_tag_end(s_fb, i_fb)
                        if gt_j != -1:
                            itg = s_fb[i_fb + 1:gt_j].strip()
                            if itg and itg[0] not in "!?":
                                icl = itg.startswith("/")
                                scl = itg.endswith("/")
                                mtn = re.match(r"^/?([a-zA-Z][a-zA-Z0-9:-]*)", itg)
                                tn = mtn.group(1).lower() if mtn else ""
                                if icl:
                                    h_depth = max(0, h_depth - 1)
                                elif (not scl) and tn and (tn not in void_tags):
                                    h_depth += 1
                            i_fb = gt_j + 1
                            erhs = False
                            continue
                    bl = 0
                    while i_fb + bl < n_fb and s_fb[i_fb + bl] == "\\":
                        bl += 1
                    if i_fb + bl < n_fb and s_fb[i_fb + bl] in ('"', "'", "`"):
                        qc = s_fb[i_fb + bl]
                        oq = _fb_in_outer_q(s_fb, st, qc, bl)
                        cj = _fb_find_q(s_fb, i_fb + bl, bl)
                        in_ds = (sch_l == "data" and d_comma and (pd > 0 or bd > 0 or cd > 0))
                        if (not oq) or (is_ue and erhs and cj != -1) or ((h_depth > 0 or in_ds) and cj != -1):
                            if cj != -1:
                                i_fb = cj + 1
                                erhs = False
                                continue
                            if (not oq) and is_ue and erhs:
                                i_fb += bl + 1
                                continue
                        break
                    kn, snl = _fb_skip_ws(i_fb)
                    if kn > i_fb:
                        if h_depth > 0 or (sch_l == "data" and d_comma and (pd > 0 or bd > 0 or cd > 0)):
                            i_fb = kn
                            continue
                        if is_ue and (
                            pd > 0 or bd > 0 or cd > 0 or erhs
                            or (kn < n_fb and (
                                s_fb[kn] in ("=?:*/%&|^." if snl else "=+?:!~*/%&|^.")
                                or (s_fb[kn] == "+" and s_fb[kn:kn + 2] != "++")
                                or (s_fb[kn] == "-" and s_fb[kn:kn + 2] != "--")
                                or (s_fb[kn] == "<" and not next_url_re.match(s_fb, kn + 1))
                                or (s_fb[kn] == ">" and ((not wrap_lt) or s_fb[kn:kn + 2] in (">=", ">>") or _fb_inner_lt_gt(kn)))
                                or bool(re.match(r"^instanceof\b", s_fb[kn:]))
                            ))
                        ):
                            i_fb = kn
                            continue
                        break
                    if ch == "\\":
                        i_fb += 2 if (i_fb + 1 < n_fb) else 1
                        erhs = False
                        continue
                    if ch in "<>" and pd == 0 and bd == 0 and cd == 0 and h_depth == 0:
                        if is_ue:
                            if ch == ">" and i_fb > ce and s_fb[i_fb - 1] == "=":
                                i_fb += 1
                                erhs = True
                                continue
                            if s_fb[i_fb:i_fb + 3] == ">>>":
                                i_fb += 3
                                erhs = True
                                continue
                            if s_fb[i_fb:i_fb + 2] in ("<=", ">=", "<<", ">>"):
                                i_fb += 2
                                erhs = True
                                continue
                            if ch == "<" and not next_url_re.match(s_fb, i_fb + 1):
                                i_fb += 1
                                erhs = True
                                continue
                            if ch == ">" and ((not wrap_lt) or _fb_inner_lt_gt(i_fb)):
                                i_fb += 1
                                erhs = True
                                continue
                        break
                    if ch == "(":
                        pd += 1; erhs = True; i_fb += 1; continue
                    if ch == ")":
                        if pd > 0:
                            pd -= 1; erhs = False; i_fb += 1; continue
                        if h_depth > 0:
                            i_fb += 1; continue
                        break
                    if ch == "[":
                        bd += 1; erhs = True; i_fb += 1; continue
                    if ch == "]":
                        if bd > 0:
                            bd -= 1; erhs = False; i_fb += 1; continue
                        if h_depth > 0 or ((not is_sc) and i_fb + 1 < n_fb and not s_fb[i_fb + 1].isspace() and s_fb[i_fb + 1] not in "'\"`<>.,;:)]}"):
                            i_fb += 1; continue
                        break
                    if ch == "{":
                        cd += 1; erhs = True; i_fb += 1; continue
                    if ch == "}":
                        if cd > 0:
                            cd -= 1; erhs = False; i_fb += 1; continue
                        if h_depth > 0:
                            i_fb += 1; continue
                        break
                    if is_ue and ch in "=+?:!~*/%&|^-":
                        erhs = not (ch in "+-" and i_fb > ce and s_fb[i_fb - 1] == ch)
                        i_fb += 1
                        continue
                    if is_ue and (ch.isalpha() or ch in "_$"):
                        ids = i_fb
                        while i_fb < n_fb and (s_fb[i_fb].isalnum() or s_fb[i_fb] in "_$"):
                            i_fb += 1
                        erhs = ((s_fb[ids - 1] if ids > ce else "") != "." and s_fb[ids:i_fb] in js_kw)
                        continue
                    erhs = False
                    i_fb += 1
                ei = i_fb
                while ei > ce and s_fb[ei - 1] in ".,;:" and not re.match(r"^(?i:data):[,;]$", s_fb[st:ei]):
                    ei -= 1
                out_fb.append(s_fb[pos_fb:st])
                out_fb.append("<redacted>" if ei > ce else s_fb[st:ce])
                pos_fb = ei if ei > ce else ce
            out_fb.append(s_fb[pos_fb:])
            return "".join(out_fb)

        desc = _fb_redact_opaque(desc)
        def _fb_red(m_fb: re.Match) -> str:
            raw_fb = m_fb.group(0)
            core_fb = raw_fb
            tail_fb = ""
            skip_apos = bool(re.match(r"^(?i:javascript|vbscript|data|mailto|tel|sms|about|blob|filesystem|view-source):", raw_fb))
            while core_fb:
                if core_fb[-1] in (".,;:" if skip_apos else ".,;:'"):
                    tail_fb = core_fb[-1] + tail_fb
                    core_fb = core_fb[:-1]
                elif core_fb[-1] == ")" and core_fb.count(")") > core_fb.count("("):
                    tail_fb = ")" + tail_fb
                    core_fb = core_fb[:-1]
                elif core_fb[-1] == "]" and core_fb.count("]") > core_fb.count("["):
                    tail_fb = "]" + tail_fb
                    core_fb = core_fb[:-1]
                elif core_fb[-1] == "}" and core_fb.count("}") > core_fb.count("{"):
                    tail_fb = "}" + tail_fb
                    core_fb = core_fb[:-1]
                else:
                    break
            return ("<redacted>" + tail_fb) if core_fb else raw_fb
        desc = re.sub(
            r"(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)[^\s\"<>]+"
            r"|[^\s'\"<>]+@[^\s\"<>]+"
            r"|(?:localhost|(?:[a-zA-Z0-9-]+[.\u3002\uff0e\uff61])+[a-zA-Z]{2,})[.\u3002\uff0e\uff61]*(?::\d+)?(?:[/?#][^\s\"<>]*)?"
            r"|\?(?=[^\s\"<>]*=)[^\s\"<>]+",
            _fb_red,
            desc,
        )
    params = validate_macro_params_manifest(macro.get("params"))
    raw_steps_m = macro.get("steps")
    if raw_steps_m is not None and not isinstance(raw_steps_m, list):
        raise ValueError("Macro 'steps' must be a list")
    steps_list = validate_macro_steps_list(list(raw_steps_m or []))
    step_args_list = [strip_macro_auth_flags(dict(s.get("args") or {})) for s in steps_list]
    bad_ph = find_invalid_macro_placeholders(step_args_list)
    if bad_ph:
        raise ValueError(f"Invalid macro placeholder(s): {bad_ph}")
    step_params = extract_macro_placeholders(step_args_list)
    all_params = sorted(step_params)
    lines = [
        "#!/usr/bin/env python3",
        repr(f"Exported by agy-cpt-use-mcp.sou (by Sou · https://sou.io.vn) — macro {name!r}: {desc}"),
        "import re",
        "import sys",
        f"sys.path.insert(0, {repr(sdir)})",
        "import agy_computer_use_mcp as cu",
        "",
        "def run_macro(params: dict | None = None, step_delay: float = 0.3, confirm: bool = False, force: bool = False) -> list:",
        "    params = cu.cu_helpers.validate_macro_params_dict(params)",
        "    confirm = cu._as_bool(confirm, False)",
        "    force = cu._as_bool(force, False)",
        f"    for _rp in {repr(all_params)}:",
        "        if _rp not in params:",
        "            raise ValueError(f'Missing macro param {_rp!r}')",
        "    hmap, log = {}, []",
        "    _pre_held = set(cu._HELD_VKS)",
        "    try:",
    ]
    if not steps_list:
        lines.append("        pass")
    for idx, step in enumerate(steps_list, 1):
        tool = str(step.get("tool") or "")
        args = step_args_list[idx - 1]
        win = step.get("win")
        rel = step.get("rel")
        rel2 = step.get("rel2")
        lines.append(f"        # Step {idx}: {tool}")
        lines.append(f"        args = cu.cu_helpers.strip_macro_auth_flags({{k: cu._fill(v, params) for k, v in {repr(args)}.items()}})")
        if win:
            lines.append(f"        hwnd = cu._find_macro_window({repr(win)}, hmap, 10.0)")
            lines.append("        if not hwnd:")
            lines.append(f"            raise RuntimeError('Step {idx} ({tool}): target window not found')")
            if tool == "focus_window":
                lines.append("        args = {'hwnd': hwnd}")
            else:
                lines.append("        args['hwnd'] = hwnd")
            if rel:
                lines.append("        w = cu._window_info(hwnd)")
                if tool == "drag" and rel2:
                    lines.append(f"        args.update(x1=w['x'] + {int(rel[0])}, y1=w['y'] + {int(rel[1])}, x2=w['x'] + {int(rel2[0])}, y2=w['y'] + {int(rel2[1])})")
                else:
                    lines.append(f"        args.update(x=w['x'] + {int(rel[0])}, y=w['y'] + {int(rel[1])})")
        if tool in ("hotkey", "key_event"):
            lines.append("        if confirm: args['confirm'] = True")
        lines.append(f"        if force and cu._tool_accepts_force({repr(tool)}): args['force'] = True")
        lines.append(f"        res = cu.handle_tool_call({repr(tool)}, args)")
        lines.append("        if res.get('isError'):")
        lines.append("            _err_txt = ((res.get('content') or [{}])[0]).get('text', '')")
        lines.append("            if isinstance(_err_txt, str) and _err_txt.startswith('AbortedError:'):")
        lines.append("                raise cu.AbortedError(_err_txt)")
        lines.append(f"            raise RuntimeError(f'Step {idx} ({tool}) failed: ' + (_err_txt or str(res)))")
        if tool == "focus_window":
            lines.append("        _fw_txt = ((res.get('content') or [{}])[0]).get('text', '')")
            lines.append("        if isinstance(_fw_txt, str) and _fw_txt.startswith(('Could not bring HWND', 'No open window', 'Provide either')):")
            lines.append(f"            raise RuntimeError(f'Step {idx} (focus_window) failed: ' + _fw_txt)")
            lines.append("        _fw_h = args.get('hwnd')")
            lines.append("        if _fw_h and str(args.get('state') or '').strip().lower() not in ('minimized', 'minimize'):")
            lines.append("            _act_fg = cu._root(int(cu.u32.GetForegroundWindow() or 0))")
            lines.append("            _exp_fg = cu._root(int(_fw_h))")
            lines.append("            if _act_fg != _exp_fg:")
            lines.append(f"                raise RuntimeError(f'Step {idx} (focus_window) failed: Focus verification failed: expected HWND {{_exp_fg}}, foreground is HWND {{_act_fg}}')")
        if tool == "launch_app" and step.get("launched"):
            lines.append("        txt_out = ((res.get('content') or [{}])[0]).get('text', '')")
            lines.append("        m_h = re.search(r'HWND (\\d+)', txt_out)")
            lines.append(f"        if m_h: hmap[{repr(step['launched'])}] = int(m_h.group(1))")
        lines.append("        log.append(res)")
        lines.append("        cu._sleep(max(0.0, min(float(step_delay), 5.0)))")
    lines.extend([
        "    except BaseException as _exc:",
        "        if isinstance(_exc, (cu.AbortedError, KeyboardInterrupt)):",
        "            cu._release_held_keys()",
        "        else:",
        "            cu._release_vks([v for v in cu._HELD_VKS if v not in _pre_held])",
        "        raise",
        "    finally:",
        "        if cu._HELD_VKS:",
        "            cu._release_vks([v for v in cu._HELD_VKS if v not in _pre_held])",
        "    _stuck = [v for v in cu._HELD_VKS if v not in _pre_held]",
        "    if _stuck:",
        "        raise RuntimeError(f'Key release cleanup failed: held VK(s) {_stuck} remained down')",
        "    return log",
        "",
        "if __name__ == '__main__':",
        f"    # Required params: {all_params}",
        "    run_macro({})",
    ])
    return "\n".join(lines) + "\n"
