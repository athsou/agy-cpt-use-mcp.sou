#!/usr/bin/env python3
"""Helper routines & browser JS scripts for agy_computer_use_mcp.py:
- DWM bounds / cloaked-window / black-frame checks, 1:1 region zoom crop, Pillow Set-of-Mark badges.
- Fast UIA CacheRequest walker preserving RawView parity with lazy Control materialization.
- Recursive same-origin iframe + open #shadow-root DOM snapshot / occlusion / SoM / React input JS payloads.
"""
from __future__ import annotations

import atexit
import ctypes
try:
    from ctypes import wintypes
except Exception:
    wintypes = None
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from urllib.parse import urlparse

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


def ocr_image_pil(img, region: list | tuple | None = None, lang: str = "",
                  query: str | None = None, exact: bool = False, timeout_s: float = 10.0) -> list[dict]:
    """Run fast local Windows.Media.Ocr on `img` (or `region=[x1, y1, x2, y2]` in `img` pixels).

    Returns a list of dicts sorted top-to-bottom, left-to-right:
      [{"text": str, "norm": str, "cx": int, "cy": int, "box": [x1, y1, x2, y2]}, ...]
    where all coordinates are in `img` pixel space (matching shot_id coordinates directly).
    If `query` is provided, filters items using `filter_ocr_items(..., query, exact=exact)`.
    """
    from PIL import Image, ImageOps

    if isinstance(region, str):
        lang, region = region, None

    iw, ih = img.size
    if iw <= 0 or ih <= 0:
        return []
    ox, oy = 0, 0
    work = img.convert("RGB")
    if region is not None:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            raise ValueError("ocr_region must be [x1, y1, x2, y2] in pixels")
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
  while (cur && cur !== document) {
    const win = cur.defaultView;
    const fe = win && win.frameElement;
    if (!fe) break;
    const r = fe.getBoundingClientRect();
    const cs = fe.ownerDocument.defaultView.getComputedStyle(fe);
    ox += r.left + (parseFloat(cs.borderLeftWidth) || 0) + (parseFloat(cs.paddingLeft) || 0);
    oy += r.top + (parseFloat(cs.borderTopWidth) || 0) + (parseFloat(cs.paddingTop) || 0);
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
  for (let i = 0; i < 32 && cur; i++) {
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
const __agyOccludedBy = (e, rect) => {
  const doc = e.ownerDocument;
  const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
  const win = doc.defaultView;
  if (cx < 0 || cy < 0 || cx > win.innerWidth || cy > win.innerHeight) return null;
  let hit = doc.elementFromPoint(cx, cy);
  if (e.getRootNode && e.getRootNode().elementFromPoint) {
    try { hit = e.getRootNode().elementFromPoint(cx, cy) || hit; } catch (_) {}
  }
  if (hit && hit !== e && !__agyComposedContains(e, hit) && !__agyComposedContains(hit, e) && !__agySameControlHost(e, hit)) {
    const isOwnLabel = !!(e.labels && Array.from(e.labels).some(lb => lb === hit || lb.contains(hit)));
    if (!isOwnLabel) {
      const lbl = (hit.getAttribute && (hit.getAttribute('aria-label') || hit.id)) || hit.tagName.toLowerCase();
      return String(lbl).slice(0, 40);
    }
  }
  if (doc !== document) {
    const [ox, oy] = __agyFrameOffset(doc);
    const tx = cx + ox, ty = cy + oy;
    if (tx >= 0 && ty >= 0 && tx <= window.innerWidth && ty <= window.innerHeight) {
      const topHit = document.elementFromPoint(tx, ty);
      const fe = win && win.frameElement;
      if (topHit && fe && topHit !== fe && !__agyComposedContains(fe, topHit) && !__agyComposedContains(topHit, fe)) {
        const lbl = (topHit.getAttribute && (topHit.getAttribute('aria-label') || topHit.id)) || topHit.tagName.toLowerCase();
        return String(lbl).slice(0, 40);
      }
    }
  }
  return null;
};
const __agyWalk = (rootNode, doc, out, depth) => {
  if (!rootNode || depth > 8) return;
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
const __agyLabel = (e) => {
  const norm = s => String(s || '').replace(/\s+/g, ' ').trim();
  const al = e.getAttribute && e.getAttribute('aria-label');
  if (al) return norm(al);
  const lb = e.labels && e.labels[0] ? norm(e.labels[0].innerText) : '';
  if (lb) return lb;
  return norm(e.innerText || e.value || e.placeholder || e.title || e.alt || e.name || '');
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
    const itype = tag === 'INPUT' ? (el.type || 'text').toLowerCase() : '';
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
  if (q.scroll !== false) el.scrollIntoView({ block: 'center', inline: 'center' });
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return { error: 'Element is hidden or 0x0 now' };
  const [ox, oy] = __agyFrameOffset(doc);
  if (q.focus) el.focus();
  return {
    x: r.left + ox + r.width / 2,
    y: r.top + oy + r.height / 2,
    tag: el.tagName.toLowerCase(),
    type: (el.type || '').toLowerCase(),
    label: __agyLabel(el).slice(0, 60),
    occludedBy: __agyOccludedBy(el, r),
    disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
  };
})"""

AB_FIND_JS_V2 = r"""(q => {
""" + _DOM_LIB_JS + r"""
  const all = [];
  __agyWalk(document.documentElement, document, all, 0);
  let matches = [];
  if (q.selector) {
    for (const { el, doc } of all) {
      try { if (el.matches(q.selector) && __agyVis(el)) matches.push({ el, doc }); } catch (_) {}
    }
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
    matches = [...exact, ...partial, ...anyExact];
  }
  const pick = matches[q.index || 0];
  if (!pick) return null;
  const { el, doc } = pick;
  el.scrollIntoView({ block: 'center', inline: 'center' });
  const r = el.getBoundingClientRect();
  const [ox, oy] = __agyFrameOffset(doc);
  if (q.focus) el.focus();
  return {
    x: r.left + ox + r.width / 2,
    y: r.top + oy + r.height / 2,
    tag: el.tagName.toLowerCase(),
    type: (el.type || '').toLowerCase(),
    label: __agyLabel(el).slice(0, 60),
    occludedBy: __agyOccludedBy(el, r),
    disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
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
  const rec = q.ref ? (window.__agyRefs || {})[q.ref] : null;
  const el = rec ? rec.el : (q.selector ? findSel(q.selector) : document.activeElement);
  if (!el || !el.isConnected) return { error: 'Element not found or detached' };
  el.focus();
  const tag = el.tagName;
  const win = el.ownerDocument.defaultView || window;
  if (tag === 'INPUT' || tag === 'TEXTAREA') {
    const proto = tag === 'TEXTAREA' ? win.HTMLTextAreaElement.prototype : win.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    const tracker = el._valueTracker;
    const oldVal = el.value;
    if (desc && desc.set) desc.set.call(el, q.value); else el.value = q.value;
    if (tracker) tracker.setValue(oldVal);
    el.dispatchEvent(new win.Event('input', { bubbles: true }));
    el.dispatchEvent(new win.Event('change', { bubbles: true }));
    return { ok: true, value: (el.type === 'password') ? '<password>' : String(el.value || '').slice(0, 80) };
  }
  return { ok: false, tag };
})"""

SELECT_OPTION_JS = r"""(q => {
""" + _DOM_LIB_JS + r"""
  const findSel = sel => {
    const direct = document.querySelector(sel);
    if (direct) return direct;
    const all = [];
    __agyWalk(document.documentElement, document, all, 0);
    for (const { el } of all) { try { if (el.matches(sel)) return el; } catch (_) {} }
    return null;
  };
  const rec = q.ref ? (window.__agyRefs || {})[q.ref] : null;
  const el = rec ? rec.el : (q.selector ? findSel(q.selector) : null);
  if (!el || !el.isConnected || el.tagName !== 'SELECT') return { error: 'SELECT element not found' };
  const want = String(q.value ?? '').trim();
  const wantLow = want.toLowerCase();
  const opts = [...(el.options || [])];
  let match = opts.find(o => o.value === want) || opts.find(o => o.text.trim().toLowerCase() === wantLow)
           || opts.find(o => o.text.trim().toLowerCase().includes(wantLow));
  if (!match) return { error: 'Option not found', available: opts.slice(0, 20).map(o => ({ value: o.value, text: o.text.trim() })) };
  el.focus();
  const win = el.ownerDocument.defaultView || window;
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
      const pieces = [el.innerText || el.textContent || el.value || ''];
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
    if not h or not u32.IsWindow(h):
        raise RuntimeError(f"Window HWND {hwnd} does not exist")
    try:
        if hasattr(u32, "GetAncestor"):
            h = int(u32.GetAncestor(h, 2) or h)
    except Exception:
        pass

    st = None
    if state is not None:
        st = str(state).strip().lower()
        if st not in ("normal", "restore", "maximized", "maximize", "minimized", "minimize"):
            raise ValueError(f"Unsupported window state {state!r}; expected 'normal', 'maximized', or 'minimized'")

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


def is_local_or_test_url(url: str) -> bool:
    """True for localhost/file/about/RFC-2606 test URLs that must never trip privacy blockers."""
    raw = (url or "").strip()
    if not raw:
        return False
    try:
        u = urlparse(raw)
    except Exception:
        return False
    if u.scheme.lower() in ("about", "file"):
        return True
    host = (u.hostname or "").lower().rstrip(".")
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
    if is_local_or_test_url(url):
        return None
    try:
        u = urlparse((url or "").strip())
    except Exception:
        return None
    scheme = (u.scheme or "").lower()
    host = (u.hostname or "").lower().rstrip(".")
    path = (u.path or "").lower()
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
        or _CALL_URL_RE.search(url or "")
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


def macro_to_python(macro_or_path: dict | str | Path, scripts_dir: Path | str | None = None) -> str:
    """Convert an agy-computer-use macro JSON into an editable, runnable Python script using cu.handle_tool_call."""
    if isinstance(macro_or_path, (str, Path)):
        macro = json.loads(Path(macro_or_path).read_text(encoding="utf-8-sig"))
    else:
        macro = macro_or_path
    sdir = str(Path(scripts_dir) if scripts_dir else _SCRIPTS_DIR)
    name = str(macro.get("name") or "macro_run")
    desc = str(macro.get("description") or "")
    params = list(macro.get("params") or [])
    lines = [
        "#!/usr/bin/env python3",
        f'"""Exported by agy-cpt-use-mcp.sou (by Sou · https://sou.io.vn) — macro {name!r}: {desc}"""',
        "import re",
        "import sys",
        f"sys.path.insert(0, {repr(sdir)})",
        "import agy_computer_use_mcp as cu",
        "",
        "def run_macro(params: dict | None = None, step_delay: float = 0.3, confirm: bool = False, force: bool = False) -> list:",
        "    params = params or {}",
        "    hmap, log = {}, []",
    ]
    for idx, step in enumerate(macro.get("steps") or [], 1):
        tool = str(step.get("tool") or "")
        args = dict(step.get("args") or {})
        win = step.get("win")
        rel = step.get("rel")
        rel2 = step.get("rel2")
        lines.append(f"    # Step {idx}: {tool}")
        lines.append(f"    args = {{k: cu._fill(v, params) for k, v in {repr(args)}.items()}}")
        if win:
            lines.append(f"    hwnd = cu._find_macro_window({repr(win)}, hmap, 10.0)")
            lines.append("    if hwnd:")
            lines.append("        args['hwnd'] = hwnd")
            if rel:
                lines.append("        w = cu._window_info(hwnd)")
                if tool == "drag" and rel2:
                    lines.append(f"        args.update(x1=w['x'] + {int(rel[0])}, y1=w['y'] + {int(rel[1])}, x2=w['x'] + {int(rel2[0])}, y2=w['y'] + {int(rel2[1])})")
                else:
                    lines.append(f"        args.update(x=w['x'] + {int(rel[0])}, y=w['y'] + {int(rel[1])})")
        if tool in ("hotkey", "key_event"):
            lines.append("    if confirm: args['confirm'] = True")
        if tool != "focus_window":
            lines.append("    if force: args['force'] = True")
        lines.append(f"    res = cu.handle_tool_call({repr(tool)}, args)")
        lines.append("    if res.get('isError'):")
        lines.append(f"        raise RuntimeError(f'Step {idx} ({tool}) failed: ' + str(res))")
        if tool == "launch_app" and step.get("launched"):
            lines.append("    txt_out = ((res.get('content') or [{}])[0]).get('text', '')")
            lines.append("    m_h = re.search(r'HWND (\\d+)', txt_out)")
            lines.append(f"    if m_h: hmap[{repr(step['launched'])}] = int(m_h.group(1))")
        lines.append("    log.append(res)")
        lines.append("    cu._sleep(step_delay)")
    lines.extend([
        "    return log",
        "",
        "if __name__ == '__main__':",
        f"    # Required params: {params}",
        "    run_macro({})",
    ])
    return "\n".join(lines) + "\n"
