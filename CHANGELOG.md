# Changelog

All notable changes to `agy-cpt-use-mcp.sou` are documented in this file.

## [6.5.1] — 2026-12-12

### Added & Improved
- **Explicit 4-Flag MCP Tool Annotations & Top-Level Descriptions (`32/32` Tools in `src/agy_computer_use_mcp.py`):**
  - Replaced helper-generated `TOOLS` entries with explicit dict declarations containing `"name"`, top-level `"description"`, and all four literal boolean hints (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), satisfying OpenAI/Claude MCP directory requirements and ensuring static scanners capture each tool's true description cleanly.
- **Non-Windows / Linux Sandbox-Safe Startup (`src/agy_computer_use_mcp.py`, `src/cu_helpers.py`, `requirements.txt`, `pyproject.toml`):**
  - Added `from __future__ import annotations` (fixing eager type-annotation evaluation on Python `3.10–3.13`) and guarded `wintypes`, top-level Win32 `user32`/`gdi32`/`k32` setup (`INPUT`, `_SHFILEOPSTRUCTW`), and `_shutdown()` under `_IS_WINDOWS`.
  - `initialize`, `ping`, `tools/list`, and `wait` now run cleanly in non-Windows sandboxes while Windows-only `tools/call` requests return an explicit `isError` message (`Tool '...' requires Windows`).
  - Added PEP 508 `; sys_platform == "win32"` markers to `uiautomation` and `pywin32` in `requirements.txt` and `pyproject.toml`.
- **`100%` Tool Test Coverage & Expanded CI Verification (`tests/test_computer_use_upgrades.py`, `tests/test_computer_use.py`):**
  - Added AST + runtime checks enforcing all 4 literal boolean hints on all 32 tools, mocked dispatch tests covering the remaining 12 tools (bringing test coverage to **`32/32` tools = `100%`**), and an isolated Linux-sandbox subprocess test (verified on Python `3.12` & `3.14`).
  - Added live stdio `tools/list` 4-hint validation in `tests/test_computer_use.py` (**25/25** full Windows checks, **12/12** `--ci`, and **14/14 OK** in `tests/test_computer_use_upgrades.py`).
- **M8ven Verified Publisher & Live Monitored Proof (`README.md`, `README.vi.md`):**
  - Connected repository publisher claim verification and automated Live Monitored re-scans on every push to `main`.

## [6.5.0] — 2026-12-10

### Added & Improved
- **Multi-Profile `Agy Chrome Bridge v1.2.0` Pool (`src/agy_computer_use_mcp.py`, `chrome-bridge/host/agy_chrome_host.py`):**
  - Replaced single-socket `_CB` with **`_CB_POOL`**, connecting simultaneously to all live `chrome_bridge_*.json` native host instances (`chrome_browser(action="tabs")` labels multiple active profiles `[P1]` / `[P2]` and routes `tab_id` / `windowId` across `eval`, `logs`, `upload`, `dialog`, `activate`, `close`, `downloads`, and `done`, with `by_pid` ownership tracking in `chrome_own_tabs.json` and per-bridge `cdp_batch` capability caching).
  - Updated `_parent_browser_name()` via `CreateToolhelp32Snapshot` (`_parent_pid`) to walk past wrapper `cmd.exe`/`conhost.exe`/`powershell.exe` launchers and detect the real `chrome.exe`/`msedge.exe` host process.
- **Tab-Freeze Isolation & Timeout Guards (`src/agy_computer_use_mcp.py`, `chrome-bridge/extension/background.js`, `manifest.json` `1.2.0`):**
  - Added a `+6.0s` Python socket timeout buffer above the extension's `timeoutMs` so a frozen page reports an explicit per-tab timeout rather than resetting the bridge socket and triggering blind retries.
  - Wrapped `chrome.debugger.attach` (`4s`) and `syncAttachedFromTargets` (`2s`) in `withTimeout` guards inside `background.js`.
- **Material Shadow DOM / `<slot>` Non-Occlusion & Input/Launch Fixes (`src/cu_helpers.py`, `src/agy_computer_use_mcp.py`):**
  - Upgraded `__agyOccludedBy` with **`__agyComposedContains`** and **`__agySameControlHost`** (`assignedSlot` / `parentNode` / `.host`), fixing false occlusion blocks on nested Web Components (such as `<md-icon-button>` + `<md-icon>`) while keeping modal occlusion blocking strict.
  - Switched `launch_app` argument parsing to native Win32 `CommandLineToArgvW` (`_split_win_args`) with `subprocess.Popen(..., shell=False)`, supporting `--profile-directory="Profile 10"` and `&` in URLs safely without `cmd.exe`.
  - Added `keys` alias for `combo` on `hotkey` (consistent across `_guard`, `_dispatch`, and `desktop_batch`) and suppressed noisy UniKey warnings when `type_text` uses `KEYEVENTF_UNICODE`.
- **Trust & Discoverability (`README.md`, `README.vi.md`):**
  - Added the free [M8ven Trust Index](https://m8ven.ai/mcp/athsou/agy-cpt-use-mcp.sou) live verification badge alongside Glama and Official MCP Registry links.

### Verified
- Expanded `tests/test_computer_use.py` to **24/24** checks (adding real Playwright `<md-icon-button>` Shadow DOM non-occlusion and dual mock multi-profile Chrome Bridge tests) and updated `tests/test_computer_use_upgrades.py` (**12/12 OK**).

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
