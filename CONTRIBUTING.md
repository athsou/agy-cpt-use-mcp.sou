# Contributing to `agy-cpt-use-mcp.sou`

Contributions, bug reports, and ideas are welcome!

## Repository Layout

```text
agy-cpt-use-mcp.sou/
├── src/
│   ├── agy_computer_use_mcp.py     # Main MCP stdio server (32 tools, JSON-RPC 2.0)
│   ├── cu_helpers.py               # UIA CacheRequest walker, WinRT OCR worker, SoM/grid, privacy tags
│   ├── agy_screen_overlay.py       # Click-through layered cyan safety border + ESC watcher
│   ├── cu_batch_runner.py          # Target-locked local BatchSession runner for >=5 repetitive UI steps
│   └── agy_computer_use_utils.py   # Macro-to-Python exporter & helper wrappers
├── chrome-bridge/
│   ├── install.py                  # Registers NativeMessagingHosts + generates local manifest key
│   ├── extension/                  # MV3 extension (background.js, manifest.json)
│   └── host/                       # Native messaging TCP relay (agy_chrome_host.py)
├── skills/agy-computer-use/        # Optional agent instructions (SKILL.md)
├── tests/                          # Unit, stdio JSON-RPC, Win32, and Playwright DOM tests
├── examples/                       # MCP client configs & BatchSession script example
└── .github/workflows/test.yml      # Windows CI pipeline
```

## Development Setup (Windows 10/11)

```powershell
git clone https://github.com/dtsou100/agy-cpt-use-mcp.sou.git
cd agy-cpt-use-mcp.sou
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Optional (only if you want to run live Playwright DOM tests or `cdp_action`):

```powershell
pip install playwright
playwright install chromium
```

## Running Tests

Fast CI / unit + stdio MCP suite (safe on headless runners):

```powershell
python tests/test_computer_use_upgrades.py
python tests/test_computer_use.py --ci
```

Full local desktop suite (launches Notepad/Win32 tests + 1.2s overlay smoke test):

```powershell
python tests/test_computer_use.py
```

JavaScript syntax check for the Chrome MV3 extension (requires Node.js):

```powershell
node --check chrome-bridge/extension/background.js
```

## Testing Chrome Bridge Changes

1. Run `python chrome-bridge/install.py` once after cloning.
2. Load `chrome-bridge/extension` via `chrome://extensions` -> **Developer mode** -> **Load unpacked**.
3. Whenever you edit `chrome-bridge/extension/background.js`, click **Reload** on the extension card in `chrome://extensions`.

## Pull Request Guidelines

- Keep the MCP tool schemas strict (no union type lists like `["string", "null"]`; always specify `items` on arrays).
- Never add hardcoded user paths, machine-specific extension keys, or personal tokens/emails.
- Keep functions focused and verify both `tests/test_computer_use_upgrades.py` and `tests/test_computer_use.py --ci` pass before opening a PR.
