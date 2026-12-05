# Security & Safety Architecture

`agy-cpt-use-mcp.sou` runs locally with desktop input privileges (`SendInput`, Windows UI Automation, screen capture, and optional Chrome DevTools attachment via a local Chrome extension). Safety and human-protection guardrails are built directly into the server runtime.

## Built-In Protections

1. **Hardware Panic Abort (`<50ms` ESC)**
   - Pressing physical `ESC` writes an abort flag and stops active input calls, `desktop_batch` steps, and `cu_batch_runner.BatchSession` loops, releasing any held modifier keys.
   - `start_overlay` draws a non-intrusive, click-through cyan border on the active monitor so you always see when automation is armed.

2. **Sensitive Window & Tab Isolation**
   - `list_windows`, `get_foreground_window`, and `chrome_browser(action="tabs")` automatically tag sensitive contexts:
     - `[CALLING]` — Active voice/video calls (Meet, Zoom, Teams, Messenger/Zalo/Discord calls)
     - `[BANKING]` — Banking & payment portals / apps
     - `[PRIVATE_CHAT]` — Personal messaging windows/tabs (Zalo, Messenger, Telegram, WhatsApp, Discord)
     - `[EMAIL]` — Mail clients & webmail
     - `[AUDIBLE]` — Tabs playing audio/video
     - `[ADMIN]` — Elevated UIPI processes
     - `[USER_HERE]` / `[USER_ACTIVE]` / `[USER_BUSY]` — Active human pointer/keyboard presence via `GetLastInputInfo`
   - Calls targeting `[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, or an actively busy foreground app are blocked unless explicitly overridden (`force=true` or window-scoped `allow_while_calling=true`).
   - `chrome_browser(action="open")` isolates automation into a separate background Chrome window (`[AGENT_WIN]`) whenever call/audio/chat/banking tabs exist.

3. **Keyboard Target Locking & Dangerous Hotkey Gate**
   - Keyboard tools (`type_text`, `hotkey`, `key_event`) refuse to send input without an explicit `hwnd` if the foreground window belongs to a host IDE/terminal or differs from the last targeted window.
   - Destructive shortcuts (`win+r`, `alt+f4`, `ctrl+alt+delete`, `ctrl+shift+delete`, `win+l`, `win+x`, etc.) require `confirm=true`.

4. **Password Redaction in Macros**
   - `macro(action="start")` redacts input typed into password fields as `{{password}}`. Passwords are never saved to macro JSON files.

5. **Optional Window Title Allowlist**
   - Set `AGY_CU_ALLOW_TITLES` (comma-separated substrings) to restrict all input actions exclusively to matching window titles.

6. **Local-Only Chrome Bridge Authentication**
   - `agy_chrome_host.py` binds strictly to `127.0.0.1` on an ephemeral port and requires a per-process cryptographic token stored in the local user profile directory (`~/.gemini/auto_cache/chrome_bridge.json`).
   - The extension manifest communicates only with the registered native messaging host `agy.chrome.bridge`.
   - `chrome-bridge/extension/manifest.json` ships **without** a static `"key"`; running `python chrome-bridge/install.py` generates a fresh local RSA public key per machine.

7. **Windows UIPI Boundary**
   - Standard-privilege processes cannot send input to elevated (`[ADMIN]`) windows; this server respects OS UIPI boundaries and reports `[ADMIN]` clearly rather than attempting bypasses.

## Reporting a Vulnerability

If you discover a security issue (for example, local privilege leakage, Chrome Bridge token exposure, or unintended bypass of sensitivity guards):

- **Do not** open a public GitHub issue with exploit details.
- Report it privately via [GitHub Security Advisories](https://github.com/dtsou100/agy-cpt-use-mcp.sou/security/advisories/new) or contact the maintainer directly on GitHub (`@dtsou100`).
- Include reproduction steps, Windows version, Python version, and affected module(s).
