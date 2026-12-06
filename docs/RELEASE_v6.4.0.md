# Release `v6.4.0` — `agy-cpt-use-mcp.sou` (`Chrome Bridge v1.1.0`)

Speed, resilience, and ergonomic release for **`agy-cpt-use-mcp.sou`** — preserving every human-first safety guardrail and `.sou` brand detail while cutting latency across Chrome automation, lossless screenshots, local WinRT OCR, and the Win32 cyan overlay.

## Highlights & Measured Speedups (`v6.3.0` -> `v6.4.0`)

- **`19.1x` Faster Browser `batch` (`1620.9ms -> 84.9ms` for 8 steps):**
  Bundled **`Agy Chrome Bridge v1.1.0`** adds `cdp_batch` multi-command pipelining, while `app_browser` / `chrome_browser` resolve tabs once, expand `batch` with `eval`, `activate`, `dialog`, and multi-`screenshot` image blocks, and enforce per-step `[CALLING]`/`[BANKING]`/`[PRIVATE_CHAT]`/`[AUTH]` safety guards before any tab prep or state mutation.
- **`10.8x` Faster SoM Screenshots (`125.8ms -> 11.6ms`) & `5.6x` Faster Clicks (`1461.3ms -> 262.5ms`):**
  Single-pass `SOM_SNAPSHOT_AND_MARK_JS` + double-`rAF` paint settle, fewer tab sweeps, and zero wasted `_user_presence()` checks on isolated `[AGENT_WIN]` tabs.
- **Durable `tab_id=` Addressing, `wait(ms=...)`, & Auto-Restored `[AGENT_WIN]` Windows:**
  Target tabs cleanly with `tab_id=` when tabs open or shift indices, sleep down to millisecond granularity via `wait(ms=...)`, and automatically un-minimize `[AGENT_WIN]` windows via `restore_window` (`focused: false`) when capturing screenshots.
- **`3.3–7.3x` Faster 1440p PNG Saves & `3.3–11.8x` Faster Cold WinRT OCR:**
  `save_png_fast` (`compress_level=1`, 100% pixel-identical lossless output) cuts `2560x1440` `p95` encode latency from `1083.4ms` to `148.6ms`; uncompressed `BMP` worker handoff + `warm_ocr_worker()` slashes cold WinRT OCR startup from `2401.7ms` down to `719.5ms` (`204.3ms` pre-warmed).
- **`2.8–3.1x` Faster Instant `.sou` Safety Overlay:**
  Lazy Pillow loading + immediate Win32 layered-window show on spinner frame `0` lowers `start_overlay` `p50` from `523.6ms` to `188.0ms` while keeping the `· .sou` capsule signature intact.

## Upgrading Chrome Bridge

If you already loaded the unpacked extension from `chrome-bridge\extension`:
1. Pull/sync the updated repo (`git pull`) and optionally re-run `.venv\Scripts\python.exe chrome-bridge\install.py`
2. Open `chrome://extensions` and click **Reload** once on **Agy Chrome Bridge** (`v1.1.0`).

— **Sou** (`@athsou` · https://sou.io.vn)
