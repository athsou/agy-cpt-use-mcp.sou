# Release `v6.5.0` — `agy-cpt-use-mcp.sou` (`Chrome Bridge v1.2.0`)

Multi-profile resilience, tab-freeze timeout isolation, and Web Component Shadow DOM precision for **`agy-cpt-use-mcp.sou`** — preserving all `v6.4.0` speedups (`19.1x` `batch`, `10.8x` SoM, `~20ms` WinRT OCR, `· .sou` `<50ms` `ESC` guard) while solving real-world Chrome & Material Web edge cases.

## Highlights (`v6.4.0` -> `v6.5.0`)

- **Multi-Profile `Agy Chrome Bridge v1.2.0` (`_CB_POOL`):**
  Run multiple Chrome/Edge profiles side-by-side (`[P1]`, `[P2]`). `chrome_browser(action="tabs")` aggregates all live native-messaging hosts and automatically routes every `tab_id` / `windowId` command (`eval`, `logs`, `upload`, `dialog`, `downloads`, `done`) to the exact owning browser profile, with `_parent_browser_name` walking past wrapper `cmd.exe` launchers cleanly.
- **Tab-Freeze Isolation (`+6s` Socket Buffer + `4s` Attach Guard):**
  `background.js` now guards `chrome.debugger.attach` (`4s`) and `syncAttachedFromTargets` (`2s`), paired with a `+6.0s` Python socket buffer above `timeoutMs` so one frozen page never resets the bridge socket or affects sibling tabs.
- **Material Shadow DOM / `<slot>` Non-Occlusion (`__agyComposedContains` & `__agySameControlHost`):**
  Resolves composed DOM ancestry (`assignedSlot` / `parentNode` / Shadow `.host`) so slotted controls like `<md-icon-button>` + `<md-icon>` click cleanly without false occlusion errors while keeping real modal overlay blocking intact.
- **Safer `launch_app` & Ergonomic Input:**
  Native Win32 `CommandLineToArgvW` + `shell=False` in `launch_app` (supports `--profile-directory="Profile 10"` and `&` in URLs without `cmd.exe`), `hotkey(keys=...)` alias for `combo`, and cleaner `KEYEVENTF_UNICODE` feedback.
- **M8ven Trust Index Verified Badge:**
  Added the live M8ven security/trust badge alongside Glama and the Official MCP Registry (`io.github.athsou/agy-cpt-use-mcp`).

## Upgrading Chrome Bridge

1. Pull the latest repo (`git pull`) and optionally re-run `.venv\Scripts\python.exe chrome-bridge\install.py`
2. Open `chrome://extensions` in your Chrome profile(s) and click **Reload** on **Agy Chrome Bridge** (`v1.2.0`).

— **Sou** (`@athsou` · https://sou.io.vn)
