# Changelog

All notable changes to `agy-cpt-use-mcp.sou` are documented in this file.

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
