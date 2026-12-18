# Release `v6.6.0` — `agy-cpt-use-mcp.sou` (Deep Security Hardening, Parallel Multi-Profile Chrome Bridge & Expanded `batch`)

Major security, reliability, and multi-profile engineering release for **`agy-cpt-use-mcp.sou`** — adding **40+ adversarial hardening phases**, structural zero-leak URL/secret redaction, upfront 32-tool schema prevalidation, parallel `<pid>:<tabId>` multi-profile Chrome Bridge routing, `batch` navigation (`reload`/`back`/`forward`), and **zero** M8ven Trust Index quality warnings.

## Highlights (`v6.5.1` -> `v6.6.0`)

- **Parallel Multi-Profile Chrome Bridge & `<pid>:<tabId>` Disambiguation (`src/agy_computer_use_mcp.py`):**
  - `chrome_browser(action="tabs")` and `downloads` now query all live browser profiles in parallel via `_CB_POOL` (`concurrent.futures`), and accept full `tab_id="<pid>:<tabId>"` identifiers so colliding tab IDs across multiple Chrome/Edge profiles never cross-route.
  - Added `_CbPreWriteError` write-boundary guard in `_cb_call`: socket EOF after request bytes were written fails cleanly instead of blindly retrying a mutation.
- **Stronger Browser `batch`, Resilient `wait` & Modal/Shadow DOM Accuracy (`src/agy_computer_use_mcp.py`, `src/cu_helpers.py`):**
  - `batch` now supports `reload`, `back`, and `forward` steps with fail-closed post-navigation privacy checks (`_ab_refresh_tab_meta`) and strict boolean parsing (`_as_bool`).
  - `wait` tolerates transient navigation CDP errors (`_is_transient_wait_eval_err`) and auto-normalizes `timeout >= 1000` values as milliseconds.
  - Improved `SELECT_OPTION_JS`, 64-layer Shadow DOM/iframe occlusion checks, and modal duplicate-button ranking (picking the visible button inside an active `[role=dialog]` over an occluded duplicate behind it).
- **40+ Phase Security, Privacy & Fail-Closed Hardening (`src/agy_computer_use_mcp.py`, `src/cu_helpers.py`):**
  - **Upfront 32-Tool Prevalidation:** Validates types, aliases, URL syntax (`_is_valid_browser_url`), and UIA selectors before touching desktop or browser state.
  - **Structural URL & Secret Redaction Engine:** Scans inline URLs inside HTML/JS/JSON payloads with backslash-parity parsing (`_scan_payload_opaque_spans`, `_redact_inline_urls`, `_scrub_note_secrets`, `_ProtLogStr`), keeping sensitive tokens, banking/call URLs, and protected window titles (`<protected>`) out of errors, logs, and exported Python macros (`cu_helpers.macro_to_python` with `repr(...)` escaping & fail-closed fallback).
  - **Zero-Leak Spawning & Safe Rollback:** `_popen_detached` prevents child processes from leaking bytes into the MCP JSON-RPC stdio pipe; `_release_vks` safely restores only newly pressed keys on error; `_cdp_guard_page` enforces redirect/fail-closed privacy on every `cdp_action` sub-step; macros enforce fail-closed password checks (`_is_password_or_unknown`) and full-title HMAC window binding (`_macro_title_hmac`).
- **Verification & M8ven Trust Index:**
  - **+6,400 lines** of new adversarial regression tests in `tests/test_computer_use.py` (**26/26 ok** full local Windows suite, **12/12 ok** `--ci`) + `tests/test_computer_use_upgrades.py` (**14/14 OK** on Python `3.12` & `3.14`).
  - **0 quality suggestions** remaining on [M8ven Trust Index](https://m8ven.ai/mcp/athsou-agy-cpt-use-mcp-sou-26sf64?s=readme) (**Verified Publisher · ⚡ Live Monitored**).

## Upgrading

1. Pull the latest repo (`git pull`) — `Agy Chrome Bridge v1.2.0` stays compatible with no manifest change required.
2. If upgrading from a release older than `v6.5.0`, run `.venv\Scripts\python.exe chrome-bridge\install.py` and click **Reload** on **Agy Chrome Bridge** in `chrome://extensions`.

— **Sou** (`@athsou` · https://sou.io.vn)
