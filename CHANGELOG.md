# Changelog

All notable changes to `agy-cpt-use-mcp.sou` are documented in this file.

## [6.4.0] — 2026-12-06

### Added & Improved
- **`Agy Chrome Bridge v1.1.0` (`chrome-bridge/extension/background.js`, `manifest.json`, `install.py`):**
  - Added multi-command **`cdp_batch`** pipelining over a single native-bridge round-trip (while keeping `_is_cb_readonly` safe defaults for write/eval batches).
  - Added **`restore_window`** (`focused: false`, with `activate` fallback) so minimized `[AGENT_WIN]` windows auto-restore cleanly before `screenshot`.
- **Up to `19.1x` Faster Browser Automation (`src/agy_computer_use_mcp.py`, `src/cu_helpers.py`):**
  - Integrated **`SOM_SNAPSHOT_AND_MARK_JS`** + double-`rAF` settle for single-pass SoM screenshots (**`10.8x` faster**: `125.8ms -> 11.6ms`).
  - Streamlined `click` settle (**`5.6x` faster**: `1461.3ms -> 262.5ms`), eliminated duplicate `_ab_targets` sweeps, skipped unnecessary `_user_presence()` checks on isolated `[AGENT_WIN]` tabs, added durable **`tab_id=`** addressing across shifted tab indices, and added `wait(ms=...)`.
  - Expanded **`batch`** to support `eval`, `activate`, `dialog`, and multi-`screenshot` image blocks with single tab resolution/prep and single end-of-batch state read (**`19.1x` faster**: `1620.9ms -> 84.9ms` on 8-step workflows) while strictly enforcing per-step `[CALLING]`/`[BANKING]`/`[PRIVATE_CHAT]`/`[AUTH]` privacy guards before `_ab_prep` or `ctx["last"]` mutation.
- **`3.3–7.3x` Faster Screenshot Encoding & `3.3–11.8x` Faster WinRT OCR (`src/cu_helpers.py`, `src/agy_computer_use_utils.py`, `src/cu_batch_runner.py`):**
  - Added `save_png_fast` (`compress_level=1`, 100% pixel-identical lossless PNG: `2560x1440` `p50` `454.6ms -> 139.4ms`, `p95` `1083.4ms -> 148.6ms`).
  - Switched WinRT OCR temp transfer to uncompressed `BMP` and added background pre-warming **`warm_ocr_worker()`** + `shutdown_ocr_worker` (`cold` OCR `2401.7ms -> 719.5ms`, or `204.3ms` pre-warmed).
  - Updated `BatchSession` with `warm_ocr`, shared `_scale_point` per `drag`, and tighter `120ms` OCR poll intervals.
- **Instant Win32 `.sou` Overlay Startup (`src/agy_screen_overlay.py`):**
  - Lazy Pillow imports, lighter perimeter glow gradient, and immediate layered-window display after frame `0` before baking spinner frames lazily (**`2.8–3.1x` faster**: `start_overlay` `p50` `523.6ms -> 188.0ms`) while preserving the `· .sou` brand tag.

### Verified
- Expanded `tests/test_computer_use_upgrades.py` with `v6.4.0` tests (including Node `vm` harness for `background.js`, Gate 2 privacy guard ordering, fast PNG/WinRT OCR recovery, packaging checks, and `.sou` brand identity checks) and updated `tests/test_computer_use.py` (`v6.4.0` MCP stdio & Playwright fallback launcher).

## [6.3.0] — 2026-12-05 (Initial Public Release)

### Added
- **32 Pure-Stdio JSON-RPC 2.0 MCP Tools** (`src/agy_computer_use_mcp.py`):
  - **31 universal tools** for Claude Desktop, Cursor, Windsurf, and any stdio MCP host, plus `app_browser` for the Antigravity IDE built-in browser pane.
- **Bundled `Agy Chrome Bridge` MV3 Extension + Native Host (`chrome-bridge/`):**
  - Drives the user's real, logged-in Chrome/Edge in background tabs via `chrome.debugger` + `127.0.0.1` token-authenticated TCP relay (`agy_chrome_host.py`).
  - Zero mouse/keyboard hijacking, zero active tab (`[USER_HERE]`) or `F12` DevTools stealing, automatic background `[AGENT_WIN]` isolation, OOPIF cross-origin iframe & open Shadow DOM piercing, React-safe input, `full_page` / SoM screenshots, console/network ring buffers, and MV3 service-worker sleep recovery (`syncAttachedFromTargets` + `chrome.storage.session`).
  - Custom `.sou` extension icon set (`16`, `48`, `128px`).
- **Human-First Safety & Privacy Guardrails:**
  - Auto-tagging for `[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, `[AUDIBLE]`, `[EMAIL]`, `[ADMIN]` (UIPI), and `[USER_HERE]` / `[USER_ACTIVE]` / `[USER_BUSY]` via `GetLastInputInfo`.
  - Click-through layered cyan monitor overlay (`src/agy_screen_overlay.py`) with `· .sou` brand mark and `<50ms` physical `ESC` emergency abort.
  - Scoped `allow_while_calling=true`, keyboard target window locking, `confirm=true` dangerous hotkey gate, and optional `AGY_CU_ALLOW_TITLES` allowlist.
- **Fast UIA, DPI Correction & ~20ms Local WinRT OCR:**
  - Single-IPC `IUIAutomation CacheRequest` walker (`src/cu_helpers.py`) + Chromium `WM_GETOBJECT` wakeup.
  - Automatic `PrintWindow` DPI-pad black-border cropping, 3-tier `100px`/`50px`/`25px` grid on 0-UIA canvases, `1:1` region/preset zooming (`src/ui_regions.json`), and persistent `Windows.Media.Ocr` worker returning `"Text" @(cx, cy)` directly in `TextContent`.
- **IME/DirectX Input, Batch Execution & Zero-Token Macros:**
  - UniKey/EVKey-safe clipboard-restoring `type_text` and `KEYEVENTF_UNICODE` mode (`clear_backspaces`, `focus_delay_ms`).
  - Single-call `desktop_batch` (1–25 steps) and local target-locked `cu_batch_runner.BatchSession`.
  - Record-once parameterized JSON `macro` engine with automatic `{{password}}` redaction and Python script export (`macro_to_python`).
- **Open-Source Packaging & CI:**
  - Bilingual `README.md` / `README.vi.md`, `chrome-bridge/README.md`, `CITATION.cff`, `SECURITY.md`, `CONTRIBUTING.md`, `examples/`, `docs/LAUNCH_POSTS.md`, GitHub Issue/PR templates, and Windows GitHub Actions workflow.
