#!/usr/bin/env python3
r"""Safe local conditional batch runner for repetitive canvas/game UI workflows (>= 5 items).

Why this exists:
- Each MCP round-trip with an offloaded screenshot costs ~12-30s of model inference.
- Configuring 15-45 game items (e.g. Soul Sets, dropdown scrolls, stat filters) takes 20-30 minutes turn-by-turn,
  whereas running locally via `BatchSession` finishes in ~15-25 seconds while preserving EVERY safety invariant:
    1. Hardware ESC (`GetAsyncKeyState(VK_ESCAPE)`) + overlay `ABORT_FLAG_FILE` checked every <=50ms (`AbortedError`).
    2. Initial `_guard` privacy/elevation check (`[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, `[ADMIN]`).
    3. Strict target-window lock: if the user clicks away to another app mid-run, `BatchSession` pauses immediately
       instead of stealing focus back.
    4. Live `dwm_window_bounds` coordinate scaling + fast local `Windows.Media.Ocr` (`click_ocr`, `scroll_until_ocr`).

Example usage from a script in `<your-script-dir>`:
    import sys
    sys.path.insert(0, r"<repo>\src")
    from cu_batch_runner import BatchSession

    with BatchSession(hwnd=2032986, ref_size=(873, 531), allow_while_calling=True) as s:
        s.click(740, 148, wait_ms=300)
        s.scroll_until_ocr("Healing Amount", region=[705, 140, 835, 335], scroll_xy=(775, 220), click_match=True)
        s.type_text("Soultaker", method="unicode", clear_backspaces=16, focus_delay_ms=150)
        info = s.capture_summary()
        print(info["text"])
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import agy_computer_use_mcp as cu  # noqa: E402
import cu_helpers  # noqa: E402

cu.u32.GetAsyncKeyState.argtypes = [cu.ctypes.c_int]
cu.u32.GetAsyncKeyState.restype = cu.ctypes.c_short


class BatchSession:
    """Target-locked, ESC-interruptible local UI runner backed by `agy_computer_use_mcp` + `Windows.Media.Ocr`."""

    def __init__(
        self,
        hwnd: int,
        ref_size: tuple[int, int] | None = None,
        allow_while_calling: bool = False,
        force: bool = False,
        start_overlay: bool = True,
        title: str = "Antigravity đang chạy tác vụ lặp tự động (ESC dừng)",
        warm_ocr: bool | None = None,
    ):
        if not hwnd or not cu.u32.IsWindow(int(hwnd)):
            raise RuntimeError(f"Target HWND {hwnd} does not exist")
        self.hwnd = int(hwnd)
        self.root_hwnd = cu._root(self.hwnd)
        self.target_proc = (cu._process_name(self.root_hwnd) or "").lower()
        self.ref_size = (int(ref_size[0]), int(ref_size[1])) if ref_size else None
        self.allow_while_calling = bool(allow_while_calling)
        self.force = bool(force)
        self._manage_overlay = bool(start_overlay)
        self._warm_ocr = bool(start_overlay) if warm_ocr is None else bool(warm_ocr)
        self._overlay_title = title
        self.log: list[str] = []
        self._attached = False

    def __enter__(self) -> "BatchSession":
        self.attach()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        cu._release_held_keys()
        if self._manage_overlay and exc_type is not cu.AbortedError:
            try:
                cu.stop_overlay()
            except Exception:
                pass
        return False

    def check_abort_fast(self) -> None:
        """Abort within <50ms on either overlay flag or physical ESC keypress."""
        if cu.check_abort():
            cu._release_held_keys()
            raise cu.AbortedError("Aborted by user (ESC)")
        try:
            state = cu.u32.GetAsyncKeyState(cu.VK_ESC)
            if state & 0x8000:
                # Ignore synthetic ESC injected by our own hotkey('esc') within the last 250ms
                synth_recent = False
                try:
                    if os.path.exists(cu.SYNTH_ESC_FILE):
                        synth_recent = (time.time() - float(Path(cu.SYNTH_ESC_FILE).read_text().strip())) < 0.3
                except Exception:
                    synth_recent = False
                if not synth_recent:
                    try:
                        Path(cu.ABORT_FLAG_FILE).write_text("esc", encoding="utf-8")
                    except OSError:
                        pass
                    cu._release_held_keys()
                    raise cu.AbortedError("Aborted by user (ESC)")
        except cu.AbortedError:
            raise
        except Exception:
            pass

    def sleep_ms(self, ms: int | float) -> None:
        end = time.time() + max(0.0, float(ms) / 1000.0)
        while True:
            self.check_abort_fast()
            rem = end - time.time()
            if rem <= 0:
                break
            time.sleep(min(0.04, rem))

    def attach(self) -> None:
        """Run initial privacy/admin guard, optionally arm overlay, and bring target HWND to foreground once."""
        self.check_abort_fast()
        if self._warm_ocr:
            cu_helpers.warm_ocr_worker()
        if self._manage_overlay:
            cu.start_overlay(self._overlay_title, hwnd=self.root_hwnd, allow_while_calling=self.allow_while_calling)
        elif self.allow_while_calling:
            # Still validate target window safety before granting scoped calling focus
            t_cat = cu_helpers.classify_desktop_window(self.target_proc, cu._window_text(self.root_hwnd) or "")
            if t_cat in ("CALLING", "BANKING", "PRIVATE_CHAT"):
                raise PermissionError(f"[{t_cat}:BLOCKED] Cannot target {self.target_proc} with allow_while_calling")
            cu._SESSION_GRANT.update(hwnd_root=self.root_hwnd, allow_while_calling=True)

        cu._guard("focus_window", {"hwnd": self.root_hwnd, "force": self.force})
        cu.ensure_foreground(self.root_hwnd)
        live = cu._live_window_bounds(self.root_hwnd)
        if self.ref_size is None and live is not None:
            self.ref_size = (live[2], live[3])
        self._attached = True
        self.log.append(f"attached HWND {self.root_hwnd} ({self.target_proc})")

    def _verify_still_focused(self) -> tuple[int, int, int, int]:
        """Ensure user has not switched away from the target app; never yank focus back mid-batch."""
        self.check_abort_fast()
        if not self._attached:
            self.attach()
        if not cu.u32.IsWindow(self.root_hwnd):
            raise RuntimeError(f"Target HWND {self.root_hwnd} was closed")
        fg = int(cu.u32.GetForegroundWindow() or 0)
        if fg and cu._root(fg) != self.root_hwnd:
            fg_proc = (cu._process_name(fg) or "").lower()
            if not self.target_proc or fg_proc != self.target_proc:
                raise RuntimeError(
                    f"Foreground changed to HWND {fg} ({fg_proc or '?'}: {cu._window_text(fg)[:45]!r}); "
                    "batch stopped safely to avoid sending input to another window"
                )
        live = cu._live_window_bounds(self.root_hwnd)
        if live is None:
            w = cu._window_info(self.root_hwnd)
            return w["x"], w["y"], max(1, w["width"]), max(1, w["height"])
        return live

    def _scale_point(self, live: tuple[int, int, int, int], x: float, y: float) -> tuple[int, int]:
        live_l, live_t, live_w, live_h = live
        if self.ref_size and self.ref_size[0] > 0 and self.ref_size[1] > 0:
            rw, rh = self.ref_size
            if abs(live_w - rw) <= 4 and abs(live_h - rh) <= 4:
                return live_l + int(round(x)), live_t + int(round(y))
            return (
                live_l + int(round(float(x) * live_w / rw)),
                live_t + int(round(float(y) * live_h / rh)),
            )
        return live_l + int(round(x)), live_t + int(round(y))

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        return self._scale_point(self._verify_still_focused(), x, y)

    def click(self, x: float, y: float, button: str = "left", clicks: int = 1, wait_ms: int = 200) -> str:
        sx, sy = self.to_screen(x, y)
        res = cu.click_at(sx, sy, button, False, clicks)
        self.log.append(f"click ({x},{y}) -> ({sx},{sy})")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def type_text(
        self,
        text: str,
        enter: bool = False,
        method: str = "unicode",
        clear_backspaces: int = 0,
        focus_delay_ms: int = 150,
        wait_ms: int = 150,
    ) -> str:
        self._verify_still_focused()
        res = cu.type_text(
            text, hit_enter=enter, method=method,
            clear_backspaces=clear_backspaces, focus_delay_ms=focus_delay_ms,
        )
        self.log.append(f"type ({len(text)} chars, method={method})")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def hotkey(self, combo: str, confirm: bool = False, wait_ms: int = 150) -> str:
        self._verify_still_focused()
        vks = cu._parse_combo(combo)
        if cu._is_dangerous(set(vks) | set(cu._HELD_VKS)) and not confirm:
            raise PermissionError(f"'{combo}' is a dangerous hotkey; confirm=True required")
        res = cu.trigger_hotkey(combo)
        self.log.append(f"hotkey {combo}")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def scroll(
        self,
        direction: str = "down",
        amount: int = 5,
        x: float | None = None,
        y: float | None = None,
        wait_ms: int = 220,
    ) -> str:
        sx, sy = self.to_screen(x, y) if (x is not None and y is not None) else (None, None)
        if sx is None:
            self._verify_still_focused()
        res = cu.scroll_wheel(direction, amount, sx, sy)
        self.log.append(f"scroll {direction} {amount} @({x},{y})")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def drag(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        button: str = "left",
        duration_ms: int = 150,
        wait_ms: int = 200,
    ) -> str:
        live = self._verify_still_focused()
        sx1, sy1 = self._scale_point(live, x1, y1)
        sx2, sy2 = self._scale_point(live, x2, y2)
        duration_s = max(0.02, float(duration_ms) / 1000.0)
        res = cu.drag(sx1, sy1, sx2, sy2, button=button, duration=duration_s)
        self.log.append(f"drag ({x1},{y1})->({x2},{y2})")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def mouse_move(self, x: float, y: float, wait_ms: int = 50) -> str:
        sx, sy = self.to_screen(x, y)
        res = cu.mouse_move(sx, sy)
        self.log.append(f"mouse_move ({x},{y}) -> ({sx},{sy})")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def key_event(
        self,
        key: str,
        action: str = "press",
        duration: float = 0.05,
        confirm: bool = False,
        wait_ms: int = 100,
    ) -> str:
        act = (action or "press").strip().lower()
        if act not in ("press", "down", "up"):
            raise ValueError("action must be 'press', 'down', or 'up'")
        self._verify_still_focused()
        if act != "up":
            vks = cu._parse_combo(key)
            if cu._is_dangerous(set(vks) | set(cu._HELD_VKS)) and not confirm:
                raise PermissionError(f"'{key}' is a dangerous key/hotkey; confirm=True required")
        if act == "press":
            dur = float(duration or 0.0)
            if dur > 0:
                res = cu.key_event(key, "down", duration=dur)
            else:
                cu.key_event(key, "down", duration=0.0)
                res = cu.key_event(key, "up", duration=0.0)
        else:
            res = cu.key_event(key, act, duration=float(duration or 0.0))
        self.log.append(f"key_event {key} {act}")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def click_element(
        self,
        name: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        ref: int | None = None,
        index: int = 0,
        button: str = "left",
        double: bool = False,
        clicks: int = 1,
        wait_ms: int = 200,
        invoke_only: bool = False,
    ) -> str:
        self._verify_still_focused()
        extra = {"invoke_only": True} if invoke_only else {}
        res = cu.click_element(
            name=name,
            automation_id=automation_id,
            control_type=control_type,
            hwnd=self.root_hwnd,
            index=index,
            button=button,
            double=double,
            ref=ref,
            clicks=clicks,
            **extra,
        )
        self.log.append(f"click_element {name or automation_id or control_type or ref}")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def set_value(
        self,
        value: str,
        ref: int | None = None,
        name: str | None = None,
        automation_id: str | None = None,
        control_type: str | None = None,
        index: int = 0,
        method: str = "auto",
        wait_ms: int = 150,
    ) -> str:
        self._verify_still_focused()
        res = cu.set_value(
            value,
            ref=ref,
            name=name,
            automation_id=automation_id,
            control_type=control_type,
            hwnd=self.root_hwnd,
            index=index,
            method=method,
        )
        self.log.append(f"set_value {name or automation_id or control_type or ref} ({len(value)} chars)")
        if wait_ms > 0:
            self.sleep_ms(wait_ms)
        return res

    def _grab_scaled_pil(self):
        from PIL import Image

        self.check_abort_fast()
        img, _ = cu._capture_window_pil(self.root_hwnd)
        if self.ref_size and img.size != self.ref_size and self.ref_size[0] > 0 and self.ref_size[1] > 0:
            img = img.resize(self.ref_size, Image.LANCZOS)
        return img

    def ocr(self, region: list[int] | None = None, lang: str = "") -> list[dict]:
        img = self._grab_scaled_pil()
        return cu_helpers.ocr_image_pil(img, region=region, lang=lang)

    def find_ocr(self, query: str, region: list[int] | None = None, exact: bool = False) -> dict | None:
        items = self.ocr(region=region)
        hits = cu_helpers.filter_ocr_items(items, query, exact=exact)
        return hits[0] if hits else None

    def wait_ocr(self, query: str, region: list[int] | None = None, timeout: float = 5.0, exact: bool = False) -> dict:
        deadline = time.time() + max(0.2, float(timeout))
        while True:
            hit = self.find_ocr(query, region=region, exact=exact)
            if hit is not None:
                return hit
            if time.time() >= deadline:
                seen = [it["text"] for it in self.ocr(region=region)[:15]]
                raise RuntimeError(f"OCR text {query!r} not found within {timeout}s (seen: {seen})")
            self.sleep_ms(120)

    def wait_ocr_gone(
        self,
        query: str,
        region: list[int] | None = None,
        timeout: float = 5.0,
        exact: bool = False,
    ) -> bool:
        deadline = time.time() + max(0.2, float(timeout))
        while True:
            hit = self.find_ocr(query, region=region, exact=exact)
            if hit is None:
                self.log.append(f"wait_ocr_gone {query!r}")
                return True
            if time.time() >= deadline:
                raise RuntimeError(f"OCR text {query!r} still visible after {timeout}s")
            self.sleep_ms(120)

    def wait_stable(
        self,
        region: list[int] | None = None,
        timeout: float = 5.0,
        interval_ms: int = 250,
    ) -> bool:
        from PIL import ImageChops

        def _crop(img):
            rgb = img.convert("RGB")
            if region is None:
                return rgb
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                raise ValueError("region must be [x1, y1, x2, y2] in pixels")
            iw, ih = rgb.size
            rx1, ry1, rx2, ry2 = [int(round(float(v))) for v in region]
            rx1 = max(0, min(iw - 1, rx1))
            ry1 = max(0, min(ih - 1, ry1))
            rx2 = max(rx1 + 1, min(iw, rx2))
            ry2 = max(ry1 + 1, min(ih, ry2))
            return rgb.crop((rx1, ry1, rx2, ry2))

        step_ms = max(50, int(interval_ms))
        deadline = time.time() + max(0.2, float(timeout))
        prev = _crop(self._grab_scaled_pil())
        while True:
            rem_ms = (deadline - time.time()) * 1000.0
            if rem_ms <= 0:
                raise RuntimeError(f"Window/region did not stabilize within {timeout}s")
            self.sleep_ms(min(step_ms, rem_ms))
            curr = _crop(self._grab_scaled_pil())
            if curr.size == prev.size:
                extrema = ImageChops.difference(prev, curr).getextrema()
                if all(hi <= 2 for (_, hi) in extrema):
                    self.log.append(f"wait_stable (region={region})")
                    return True
            prev = curr

    def click_ocr(
        self,
        query: str,
        region: list[int] | None = None,
        exact: bool = False,
        wait_ms: int = 250,
    ) -> dict:
        hit = self.find_ocr(query, region=region, exact=exact)
        if hit is None:
            seen = [it["text"] for it in self.ocr(region=region)[:15]]
            raise RuntimeError(f"OCR text {query!r} not visible in region {region} (seen: {seen})")
        self.click(hit["cx"], hit["cy"], wait_ms=wait_ms)
        return hit

    def scroll_until_ocr(
        self,
        query: str,
        region: list[int],
        scroll_xy: tuple[float, float] | None = None,
        direction: str = "down",
        amount: int = 5,
        max_scrolls: int = 12,
        reset_top_scrolls: int = 0,
        exact: bool = False,
        click_match: bool = False,
        wait_ms: int = 250,
    ) -> dict:
        sx = scroll_xy[0] if scroll_xy else (region[0] + region[2]) / 2.0
        sy = scroll_xy[1] if scroll_xy else (region[1] + region[3]) / 2.0
        if reset_top_scrolls > 0:
            opp = "up" if direction == "down" else "down"
            for _ in range(int(reset_top_scrolls)):
                self.scroll(direction=opp, amount=max(amount, 8), x=sx, y=sy, wait_ms=140)
        for step_i in range(max_scrolls + 1):
            hit = self.find_ocr(query, region=region, exact=exact)
            if hit is not None:
                if click_match:
                    self.click(hit["cx"], hit["cy"], wait_ms=wait_ms)
                return hit
            if step_i < max_scrolls:
                self.scroll(direction=direction, amount=amount, x=sx, y=sy, wait_ms=220)
        seen = [it["text"] for it in self.ocr(region=region)[:15]]
        raise RuntimeError(f"OCR text {query!r} not found after {max_scrolls} scrolls (last seen: {seen})")

    def capture_summary(self, path: str | None = None, include_grid: bool = True, max_dim: int = 1280) -> dict:
        self.check_abort_fast()
        blocks = cu.capture_window(self.root_hwnd, path=path, max_dim=max_dim, include_grid=include_grid)
        txt = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        shot_entry = next(reversed(cu._SHOTS.values())) if cu._SHOTS else {}
        return {
            "steps_run": len(self.log),
            "text": txt,
            "full_path": shot_entry.get("full_path"),
            "log_tail": self.log[-20:],
        }
