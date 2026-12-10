# Agy Chrome Bridge (MV3 Extension + Local Native Messaging Host)

<p>
  <b>English</b> — Built-in companion bridge for <a href="../README.md"><code>agy-cpt-use-mcp.sou</code></a> that drives your <b>real, logged-in Chrome or Microsoft Edge</b> in background tabs — with <b>zero mouse/keyboard hijacking</b> and <b>zero tab/window stealing</b>.
</p>

---

## Bundled Files

```text
chrome-bridge/
├── install.py                  # Registers NativeMessagingHosts (Chrome + Edge) & generates a local manifest key
├── extension/
│   ├── manifest.json           # MV3 manifest (ships without a hardcoded key; generated locally by install.py)
│   └── background.js           # MV3 service worker: background chrome.debugger, OOPIF, [AGENT_WIN], SW recovery
└── host/
    └── agy_chrome_host.py      # Stdio <-> 127.0.0.1 token-authenticated TCP relay for MCP calls
```

> Machine-specific files (`host/agy.chrome.bridge.json` and `host/agy_chrome_host.bat`) are generated locally by `install.py` and excluded from Git via `.gitignore`.

---

## Core Strengths

### 1. Zero Mouse & Keyboard Hijacking
- Runs DOM inspection, clicks, typing, selection, file uploads, scrolling, and screenshots over Chrome DevTools (`chrome.debugger`) inside background tabs — **your physical mouse cursor and keyboard stay 100% free** while the AI works.
- Never requires restarting Chrome with `--remote-debugging-port=9222` (which risks exposing an open debug port or losing convenience).

### 2. Zero Tab & Window Stealing
- **Never grabs your active tab (`[USER_HERE]`):** `chrome_browser(action="open")` opens background tabs (`active=False`) instead of switching focus away from what you are reading or typing.
- **Dedicated Background Window (`[AGENT_WIN]`):** Whenever any existing Chrome window holds a `[CALLING]`, `[AUDIBLE]`, `[PRIVATE_CHAT]`, or `[BANKING]` tab (or when `new_window=true`), the bridge opens/reuses a separate `[AGENT_WIN]` Chrome window with `focused: false` and restores focus to your previous window — so your main window gets **no extra tabs** and **no Chrome `"started debugging this browser"` banner**. Minimized `[AGENT_WIN]` windows auto-restore cleanly (`restore_window`, `focused: false`) when taking screenshots.
- **Multi-Profile Chrome/Edge Aggregation (`[P1]` / `[P2]`):** Running the unpacked extension across multiple simultaneous Chrome/Edge profiles connects each native host (`chrome_bridge_<pid>.json`) into a unified MCP bridge pool (`_CB_POOL`), auto-routing every `tab_id` / `windowId` command (`snapshot`, `eval`, `logs`, `upload`, `dialog`, `downloads`, `done`) to the exact owning profile without dropping sibling profiles.
- **Respects your `F12` DevTools:** Refuses to displace an existing attached debugger (`Another debugger (e.g. F12 DevTools) is attached to tab ...`) instead of overwriting your developer inspection session.
- **Protects your layout:** Viewport/device emulation (`mobile`/`desktop`) is blocked on non-`[AGENT_WIN]` user tabs unless you explicitly pass `force=true`.
- **Clean detach:** Calling `chrome_browser(action="done")` detaches all active debuggers cleanly so Chrome's debugging infobar disappears immediately (plus automatic idle auto-detach after 120s).

### 3. Keep All Your Real Logins
- Operates directly inside your existing authenticated Chrome/Edge profile (Gmail, Zalo, Google Workspace, public/tax portals, internal dashboards) instead of spawning an empty logged-out Playwright browser.

### 4. Modern Web, `v1.2.0` Multi-Profile Pipelining & MV3 Resilience
- **Deep DOM & Shadow DOM Safety:** Pierces same-origin `<iframe>`, cross-origin **OOPIF** frames (`cdp_sessions`), open `#shadow-root` trees, and slotted Web Components (`<md-icon-button>` / `<slot>`) without false occlusion blocks; safely sets React-controlled inputs.
- **CDP Batch Pipelining & Freeze Isolation (`v1.2.0`):** Bundles multi-command DevTools sequences (`cdp_batch`) and single-pass SoM snapshots (`SOM_SNAPSHOT_AND_MARK_JS` + `rAF` settle) over a single local bridge round-trip (`19.1x` faster `batch`, `10.8x` faster `screenshot(som=true)`), guarded by `4s` `debugger.attach` and `2s` `syncAttachedFromTargets` timeouts so one frozen tab never breaks the whole bridge socket.
- **Visual & Debug Tools:** Captures `full_page` (up to `4096px`) and Set-of-Mark (`[#N]`) screenshots, `1:1` zoomed regions, native JS `dialog` handling, `fileChooser` uploads, `downloads` inspection, and `console` / `network` ring buffers (`errors_only=true`).
- **MV3 Service-Worker Sleep Recovery:** Automatically re-syncs attached targets across MV3 30-second service worker suspension using `syncAttachedFromTargets` + `chrome.storage.session`.
- **Local-Only Security:** `agy_chrome_host.py` listens strictly on `127.0.0.1` with a random per-process cryptographic token written to `~/.gemini/auto_cache/chrome_bridge.json`.

---

## 2-Step Setup

### Step 1 — Run `install.py` FIRST
Run from the repository root using the Python interpreter/virtualenv that has `cryptography` installed:

```powershell
python chrome-bridge\install.py
```

This generates a fresh local RSA public key inside `chrome-bridge/extension/manifest.json` (giving your unpacked extension a deterministic local ID), creates the local native host launcher, and registers `agy.chrome.bridge` under:
- `HKCU\Software\Google\Chrome\NativeMessagingHosts\agy.chrome.bridge`
- `HKCU\Software\Microsoft\Edge\NativeMessagingHosts\agy.chrome.bridge`

### Step 2 — Load the Extension Once
1. Open `chrome://extensions` (or `edge://extensions`)
2. Enable **Developer mode**
3. Click **Load unpacked** and select `<repo>\chrome-bridge\extension`

> **Reload tip:** Whenever you pull updates to `chrome-bridge/extension/background.js`, click **Reload** once on the **Agy Chrome Bridge** card in `chrome://extensions`.
