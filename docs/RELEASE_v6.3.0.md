# Release `v6.3.0` — `agy-cpt-use-mcp.sou`

First public open-source release of **`agy-cpt-use-mcp.sou`** — a pure-stdio Windows Native Desktop, Canvas/Game & Logged-In Chrome Automation MCP Server (**32 MCP tools**, MIT License).

## Highlights

- **Bundled `Agy Chrome Bridge` (Zero Mouse Hijack, Zero Tab Stealing):**
  Drives your real, already-logged-in Chrome or Microsoft Edge in background tabs via MV3 `chrome.debugger` + a `127.0.0.1` token-authenticated Native Messaging host (`chrome-bridge/`). Never steals your cursor/keyboard, active `[USER_HERE]` tab, or `F12` DevTools tab, and automatically isolates agent tabs into a separate background `[AGENT_WIN]` window when call/audio/chat/banking tabs exist.
- **Human-First Guardrails:**
  Auto-tags `[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, `[AUDIBLE]`, `[EMAIL]`, `[ADMIN]` (UIPI), and `[USER_BUSY]`, backed by a click-through cyan border overlay and `<50ms` physical `ESC` kill switch.
- **Fast Win32 UIA + `~20ms` Local WinRT OCR:**
  `IUIAutomation CacheRequest` tree walking, automatic `PrintWindow` DPI-pad correction for `125%`/`150%` monitors, 3-tier pixel coordinate grids (`100px`/`50px`/`25px`), and local `Windows.Media.Ocr` returning `"Label" @(cx, cy)` directly in text output.
- **IME/DirectX Typing, Local Batching & Zero-Token Macros:**
  UniKey/EVKey-safe typing + `KEYEVENTF_UNICODE` mode, 25-step `desktop_batch`, local target-locked `BatchSession`, and record-once `macro` replay with `{{password}}` auto-redaction and Python export.

## Quick Setup

```powershell
git clone https://github.com/dtsou100/agy-cpt-use-mcp.sou.git
cd agy-cpt-use-mcp.sou
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

To enable `chrome_browser` (logged-in Chrome/Edge):

```powershell
.venv\Scripts\python.exe chrome-bridge\install.py
```

Then open `chrome://extensions` -> enable **Developer mode** -> **Load unpacked** -> select `chrome-bridge\extension`.

## Verification Included

- `tests/test_computer_use_upgrades.py`: **3/3** passed
- `tests/test_computer_use.py --ci`: **11/11** passed
- `tests/test_computer_use.py` (local Windows desktop suite): **20/20** non-Playwright checks passed (Playwright DOM check skips cleanly unless `playwright install chromium` is run)

— **Sou** (`@dtsou100` · https://sou.io.vn)
