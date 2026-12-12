# Release `v6.5.1` — `agy-cpt-use-mcp.sou` (MCP Tool Annotations, 100% Tool Test Coverage & Sandbox Safety)

Full MCP directory annotation compliance, **100% (`32/32`)** tool test coverage, and non-Windows/Linux sandbox-safe startup for **`agy-cpt-use-mcp.sou`** — building directly on `v6.5.0`'s multi-profile `Agy Chrome Bridge v1.2.0` (`_CB_POOL`), tab-freeze timeout isolation, Material Shadow DOM `<slot>` non-occlusion, and `~20ms` WinRT OCR engine.

## Highlights (`v6.5.0` -> `v6.5.1`)

- **All 4 MCP Tool Annotations on `32/32` Tools (`src/agy_computer_use_mcp.py`):**
  Converted every entry in `TOOLS` to explicit dict declarations with `"name"`, top-level `"description"`, and all four literal boolean hints (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) matching handler semantics — ensuring strict compatibility with OpenAI/Claude MCP directories and static security/trust analyzers.
- **Non-Windows / Linux Sandbox-Safe Startup (`src/agy_computer_use_mcp.py`, `src/cu_helpers.py`, `requirements.txt`, `pyproject.toml`):**
  Added `from __future__ import annotations` and `_IS_WINDOWS` guards around `wintypes`, top-level Win32 `user32`/`gdi32`/`kernel32` bindings, `SendInput` structs, and `_shutdown()`, allowing MCP `initialize`, `ping`, `tools/list`, and `wait` to start cleanly on Linux/macOS CI or audit sandboxes while returning clean `isError` responses for Windows-only desktop calls. Added PEP 508 `; sys_platform == "win32"` markers to `uiautomation` and `pywin32`.
- **`100%` Tool Test Coverage (`32/32` Tools):**
  - Expanded `tests/test_computer_use_upgrades.py` (**`14/14 OK`**) with AST + runtime validation of all 32 tool annotations, mocked `handle_tool_call` dispatch checks covering the remaining 12 tools, and an isolated non-Windows sandbox subprocess test (verified across Python `3.12` & `3.14`).
  - Expanded `tests/test_computer_use.py` (**`25/25 ok`**, **`12/12`** in `--ci`) to validate all four boolean hints across all 32 tools returned by live MCP stdio `tools/list`.
- **M8ven Trust Index Verified Publisher + Documentation Refresh:**
  Connected **Verified Publisher · ⚡ Live Monitored** verification on [M8ven Trust Index](https://m8ven.ai/mcp/athsou-agy-cpt-use-mcp-sou-26sf64?s=readme), updated `README.md`, `README.vi.md`, `CHANGELOG.md`, `docs/LAUNCH_POSTS.md`, `CITATION.cff`, `server.json`, and rebuilt the `.mcpb` bundle.

## Upgrading Chrome Bridge

Your `Agy Chrome Bridge v1.2.0` MV3 extension remains unchanged since `v6.5.0`. If upgrading from an older version:
1. Pull the latest repo (`git pull`) and optionally run `.venv\Scripts\python.exe chrome-bridge\install.py`
2. Open `chrome://extensions` in Chrome/Edge and click **Reload** on **Agy Chrome Bridge**.

— **Sou** (`@athsou` · https://sou.io.vn)
