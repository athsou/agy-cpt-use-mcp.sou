<div align="center">

![agy-cpt-use-mcp.sou](assets/banner.svg)

<h3>MCP Server Điều Khiển Windows Native, Canvas/Game &amp; Chrome Đang Đăng Nhập Sẵn</h3>

<p>
  <a href="README.md"><b>English</b></a> &nbsp;|&nbsp; <a href="README.vi.md"><b>Tiếng Việt</b></a>
</p>

<p>
  <img src="https://img.shields.io/badge/version-v6.6.0-00E5FF?style=for-the-badge&labelColor=0D1422" alt="Version v6.6.0" />
  <img src="https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-0078D6?style=for-the-badge&labelColor=0D1422" alt="Windows 10/11" />
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?style=for-the-badge&labelColor=0D1422" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/MCP%20Tools-32-10B981?style=for-the-badge&labelColor=0D1422" alt="32 MCP Tools" />
  <img src="https://img.shields.io/badge/license-MIT-A855F7?style=for-the-badge&labelColor=0D1422" alt="MIT License" />
  <a href="https://sou.io.vn">
    <img src="https://img.shields.io/badge/Crafted%20by-Sou%20%C2%B7%20sou.io.vn-F59E0B?style=for-the-badge&labelColor=0D1422" alt="Crafted by Sou" />
  </a>
  <a href="https://github.com/athsou/agy-cpt-use-mcp.sou/actions/workflows/test.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/athsou/agy-cpt-use-mcp.sou/test.yml?branch=main&style=for-the-badge&label=CI&labelColor=0D1422" alt="Windows CI" />
  </a>
  <a href="https://glama.ai/mcp/servers/athsou/agy-cpt-use-mcp.sou">
    <img src="https://glama.ai/mcp/servers/athsou/agy-cpt-use-mcp.sou/badges/score.svg" alt="Glama MCP Server Score" height="28" />
  </a>
  <a href="https://m8ven.ai/mcp/athsou-agy-cpt-use-mcp-sou-26sf64?s=readme">
    <img src="https://m8ven.ai/badge/mcp/athsou-agy-cpt-use-mcp-sou-26sf64?v=c084c36bd4a72c6f9af10ca353f5e499" alt="M8ven Score" height="28" />
  </a>
</p>

<p>
  <a href="#kiến-trúc-hệ-thống">Kiến trúc</a> ·
  <a href="chrome-bridge/README.md">Extension Chrome Bridge</a> ·
  <a href="#cài-đặt-nhanh-trong-60-giây">Cài đặt 60s</a> ·
  <a href="#lá-chắn-an-toàn--riêng-tư-đặt-con-người-làm-trung-tâm">An toàn</a> ·
  <a href="#danh-sách-đầy-đủ-32-mcp-tool">32 Tool</a> ·
  <a href="#mcp-registry-chỉ-số-tin-cậy--kiểm-thử-trực-tuyến">Tin cậy &amp; Registry</a> ·
  <a href="docs/LAUNCH_POSTS.md">Bài giới thiệu</a>
</p>

<p align="center">
  <img src="assets/demo.gif" alt="agy-cpt-use-mcp.sou live showcase — Chrome Bridge v1.2.0, WinRT OCR & ESC Guard" width="880" />
</p>

</div>

---

## Điểm mới nổi bật trong bản `v6.6.0` (`Agy Chrome Bridge v1.2.0`)

Đợt nâng cấp lớn về bảo mật, độ ổn định và đa profile trong **`v6.6.0`**:
- **Đa profile Chrome Bridge song song & định tuyến `<pid>:<tabId>`:** Quét song song `tabs`/`downloads` trên mọi profile Chrome/Edge đang bật native host (`_CB_POOL`), phân biệt chính xác tab trùng số ID giữa các profile bằng `tab_id="<pid>:<tabId>"`, và chặn retry mù sau khi đã ghi byte lệnh thay đổi trạng thái (`_CbPreWriteError`).
- **Mở rộng `batch`, bền bỉ cho `wait` & chuẩn hóa Shadow DOM / Modal:** Bổ sung `reload`, `back`, `forward` vào `batch` kèm kiểm tra lại ngữ cảnh bảo vệ sau điều hướng (`_ab_refresh_tab_meta`) và ép kiểu boolean nghiêm ngặt (`_as_bool`); tự chịu lỗi CDP tạm thời khi `wait` đang tải trang (tự đổi `timeout >= 1000` sang ms); nâng cấp kiểm tra che khuất Shadow DOM/iframe 64 tầng và ưu tiên nút hiển thị trong `[role=dialog]`.
- **Hơn 40 vòng gia cố bảo mật & chống rò rỉ (Fail-Closed Hardening):** Thêm tiền kiểm tra lược đồ & URL cho cả 32 tool trước khi chạy (`_prevalidate_tool_call`, `_is_valid_browser_url`); bộ che URL/token bí mật theo cấu trúc HTML/JS/JSON (`_scan_payload_opaque_spans`, `_redact_inline_urls`, `_ProtLogStr`, đồng bộ với `macro_to_python` chế độ fail-closed) giữ tiêu đề/URL nhạy cảm (`<protected>`) tuyệt đối không lọt vào log, lỗi hay macro xuất ra; bảo vệ từng bước con `_cdp_guard_page`, kiểm tra mật khẩu fail-closed (`_is_password_or_unknown`), khóa tiêu đề cửa sổ macro bằng HMAC (`_macro_title_hmac`), nhả phím an toàn `_release_vks` và `_popen_detached` không rò stdout vào ống MCP.
- **Bộ test mở rộng & 0 cảnh báo trên M8ven:** Bổ sung **+6.400 dòng** test đối kháng (**`26/26 ok`** bản đầy đủ Windows, **`12/12`** `--ci`, **`14/14 OK`** upgrade test trên Python `3.12` & `3.14`) và đạt **0 quality suggestions** trên [M8ven Trust Index](https://m8ven.ai/mcp/athsou-agy-cpt-use-mcp-sou-26sf64?s=readme) (**Verified Publisher · Live Monitored**).

Kế thừa trọn vẹn từ `v6.5.0`–`v6.5.1` (`Agy Chrome Bridge v1.2.0`):
- **Đủ 4 MCP Tool Annotations (`32/32` Tool) & Khởi chạy an toàn trên sandbox non-Windows:** Khai báo tường minh `"description"` và 4 cờ boolean `readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint`, phủ test **100% (`32/32`)** tool, chạy sạch `initialize`/`tools/list` trên Linux/macOS cùng marker PEP 508 `; sys_platform == "win32"`.
- **Cô lập lỗi treo tab, `launch_app` Win32 chuẩn & tốc độ `v6.4.0`:** Bộ đệm socket `+6.0s`, khóa timeout `4s` cho `chrome.debugger.attach`, `CommandLineToArgvW` + `shell=False` trong `launch_app`, `19.1x` `batch`, `10.8x` SoM, `3.3–7.3x` `save_png_fast`, `3.3–11.8x` WinRT OCR lạnh và `2.8–3.1x` overlay `.sou`.

---

## Vì sao mình viết `agy-cpt-use-mcp.sou`?

Hầu hết các trình điều khiển máy tính (Computer Use) bằng AI khi dùng thực tế trên Windows đều vướng 6 lỗi chí mạng:

1. **Cướp chuột/bàn phím khi bạn đang họp hoặc nhắn tin** — tự ý nhảy focus đè lên cuộc gọi Google Meet/Zoom, cửa sổ chat Messenger/Zalo, hay trang ngân hàng.
2. **Mất sạch phiên đăng nhập trình duyệt** — mở một Chromium trắng tinh qua Playwright, không có cookie Gmail, Cổng Dịch vụ công, Thuế điện tử hay trang nội bộ công ty.
3. **Gõ tiếng Việt & UniKey/EVKey bị biến dạng chữ** — bộ gõ Telex tự sửa `oo` thành `ô`, `w` thành `ư` khi điền vào ô tìm kiếm game DirectX hoặc app custom.
4. **Lệch tọa độ click trên màn hình scale `125%` / `150%`** — lỗi viền đen DPI của `PrintWindow` hoặc khi cửa sổ bị dịch chuyển sau lúc chụp ảnh.
5. **Chậm lê thê trên giao diện Canvas & Game** — mỗi thao tác phải chụp ảnh -> gửi model đọc -> trả tọa độ, lặp 15–45 lần mất hàng chục phút.
6. **Tốn token vô ích cho quy trình lặp lại** — thao tác điền form hay xuất báo cáo giống hệt nhau nhưng lần nào cũng gọi LLM chạy lại từ đầu.

**`agy-cpt-use-mcp.sou`** giải quyết trọn vẹn cả 6 vấn đề trong **một MCP server stdio JSON-RPC 2.0 thuần** với **32 tool** (**31 tool dùng chung cho mọi MCP client** như Claude Desktop, Cursor, Windsurf, Antigravity, cộng thêm `app_browser` dành riêng cho khung trình duyệt tích hợp trong Antigravity IDE).

---

## Bảng so sánh nhanh

| Khả năng | `agy-cpt-use-mcp.sou` | Computer Use thuần chụp ảnh | MCP Playwright thuần | Wrapper UIA cơ bản |
|---|---|---|---|---|
| **Tốc độ cây UIA (`CacheRequest`)** | `IUIAutomation CacheRequest` 1 lần IPC + đánh số `#N` | Không có (click mù theo pixel) | Chỉ đọc được DOM web | Gọi IPC từng thuộc tính (~7 lần) |
| **Chrome/Edge đang đăng nhập (không cướp chuột)** | MV3 Chrome Bridge (`chrome_browser`) + OOPIF + khôi phục session | Chiếm chuột & bàn phím thật | Profile trắng (chưa đăng nhập) | Chỉ bấm UIA nổi lên trước |
| **Bảo vệ quyền riêng tư & cuộc gọi** | Tự gắn nhãn `[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, `[USER_BUSY]` | Click đè lên mọi thứ trên màn hình | Không áp dụng | Không có |
| **Ngắt khẩn cấp phần cứng** | Phím `ESC` ngắt `<50ms` + viền cyan xuyên chuột | Đợi model hết lượt | Không áp dụng | Không có |
| **Chống lỗi UniKey / EVKey & DirectX** | Tự giữ clipboard gốc + chế độ `KEYEVENTF_UNICODE` | Gõ lệch dấu Telex | Chỉ trên web | `SendInput` mặc định |
| **Chuẩn DPI & Vision cho Canvas/Game** | Tự cắt viền đen `PrintWindow`, lưới 3 tầng, zoom 1:1, OCR WinRT `~20ms` | Chụp lại toàn màn hình liên tục | Không áp dụng | Không có |
| **Lặp tốc độ cao & Macro 0-token** | `desktop_batch`, `BatchSession` cục bộ, `macro` JSON/Python | Gọi LLM từng bước một | Chỉ chạy kịch bản test | Tự viết script tay |

---

## Kiến trúc hệ thống

```mermaid
flowchart TB
    Client["MCP Client (Claude Desktop / Cursor / Windsurf / Antigravity)"] <-->|"Stdio JSON-RPC 2.0"| Server["agy_computer_use_mcp.py (v6.6.0 - 32 Tools)"]

    Server --> Desktop["Nhân Win32 & UIA (cu_helpers.py + agy_screen_overlay.py)"]
    Server --> Vision["Thị giác & WinRT OCR (Windows.Media.Ocr + SoM + Lưới 3 tầng)"]
    Server --> Bridge["Agy Chrome Bridge (MV3 Extension + Native Host)"]
    Server --> Replay["Macro & Chạy Lô Cục Bộ (macro JSON/Python + BatchSession)"]
    Server -.->|"Tính năng mở rộng cho Antigravity IDE"| AppPane["Trình duyệt tích hợp Antigravity (app_browser qua DevTools)"]

    Desktop -->|"SendInput + UIA CacheRequest + ESC Guard"| WinApps["Ứng dụng Windows & Canvas/Game"]
    Vision -->|"Chữ + tọa độ @(cx,cy) trả thẳng trong TextContent"| Client
    Bridge -->|"127.0.0.1 Token TCP <-> Native Messaging"| Chrome["Chrome / Edge đang đăng nhập sẵn của bạn"]
```

---

## Điểm sáng nổi bật: Extension `Agy Chrome Bridge` — Không chiếm chuột, không chiếm tab

Đa số MCP điều khiển trình duyệt đều bắt bạn chọn một trong hai cực khó chịu: hoặc mở một Chromium trắng tinh chưa đăng nhập qua Playwright, hoặc click chiếm chuột đè thẳng lên tab bạn đang dùng. **`agy-cpt-use-mcp.sou` đóng gói sẵn trọn bộ extension MV3 [`Agy Chrome Bridge`](chrome-bridge/) + Native Messaging Host ngay trong repo** ([xem chi tiết tại `chrome-bridge/README.md`](chrome-bridge/README.md)):

- **Không chiếm chuột, không chiếm bàn phím:** Mọi thao tác đọc DOM, click, gõ chữ, chọn dropdown, upload file, chụp ảnh hay soi console/network đều chạy ngầm qua `chrome.debugger` + cầu nối TCP `127.0.0.1` xác thực token (`agy_chrome_host.py`). Bạn vẫn rê chuột và gõ phím bình thường trên màn hình của mình.
- **Không chiếm tab, không làm phiền cửa sổ chính:** AI không bao giờ tự giật tab `[USER_HERE]` bạn đang đọc/gõ. Khi máy đang có tab `[CALLING]`, `[AUDIBLE]`, `[PRIVATE_CHAT]` hoặc `[BANKING]` (hoặc truyền `new_window=true`), `chrome_browser(action="open")` tự mở hoặc tái sử dụng một cửa sổ Chrome nền tách biệt (`[AGENT_WIN]`, `focused: false`) và giữ nguyên focus cửa sổ của bạn — cửa sổ chính **không bị đẻ thêm tab lạ** và **không bị dính thanh thông báo `"started debugging this browser"`**.
- **Tôn trọng `F12` DevTools & kích thước cửa sổ người dùng:** Extension từ chối chen ngang vào tab bạn đang mở sẵn `F12` DevTools, chặn đổi `viewport`/`device` trên tab thường (ngoài `[AGENT_WIN]`) trừ khi bạn truyền `force=true`, và thu hồi debugger gọn gàng khi gọi `action="done"` (kèm tự ngắt sau 120s rảnh).
- **Giữ nguyên tài khoản thật + Pipeline `v1.2.0` đa profile:** Dùng luôn phiên đăng nhập sẵn (Gmail, Zalo, Thuế điện tử, Cổng dịch vụ công, hệ thống nội bộ) trên nhiều profile Chrome/Edge cùng lúc (`[P1]`/`[P2]`), xuyên qua `<iframe>`, **OOPIF** cross-origin, Shadow DOM / `<slot>`, input React, hỗ trợ **`cdp_batch` (tăng tốc `batch` `19.1x`)**, cô lập timeout khi tab treo, tự phục hồi `[AGENT_WIN]` đang thu nhỏ (`restore_window`, `focused: false`), và tự nối lại kết nối khi Service Worker MV3 ngủ đông (`syncAttachedFromTargets` + `chrome.storage.session`).

---

## Cài đặt nhanh trong 60 giây

### 1. Clone repo & cài thư viện Python

Yêu cầu **Windows 10/11** và **Python 3.10+**.

```powershell
git clone https://github.com/athsou/agy-cpt-use-mcp.sou.git
cd agy-cpt-use-mcp.sou
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

> **Tùy chọn:** Chỉ cần cài Playwright (`pip install playwright` + `playwright install chromium`) nếu bạn muốn dùng `cdp_action` / `cdp_list_tabs` kết nối tới Chrome mở debug port riêng. Toàn bộ tính năng điều khiển Desktop UIA, OCR, viền overlay, macro và Chrome Bridge MV3 **không cần** Playwright.

---

### 2. Kết nối vào MCP Client của bạn

Trỏ cấu hình `mcpServers` về `python.exe` trong `.venv` và file `src/agy_computer_use_mcp.py`. File mẫu có sẵn trong [`examples/`](examples/).

<details open>
<summary><b>Claude Desktop / Cursor / Windsurf / Antigravity (<code>mcpServers</code> JSON)</b></summary>

```json
{
  "mcpServers": {
    "agy-computer-use": {
      "command": "C:/path/to/agy-cpt-use-mcp.sou/.venv/Scripts/python.exe",
      "args": [
        "C:/path/to/agy-cpt-use-mcp.sou/src/agy_computer_use_mcp.py"
      ]
    }
  }
}
```

Đường dẫn file cấu hình phổ biến:
- **Claude Desktop:** `%APPDATA%\Claude\claude_desktop_config.json` (mẫu: [`examples/mcp_config.claude_desktop.json`](examples/mcp_config.claude_desktop.json))
- **Cursor:** `.cursor/mcp.json` hoặc `%USERPROFILE%\.cursor\mcp.json` (mẫu: [`examples/mcp_config.cursor.json`](examples/mcp_config.cursor.json))
- **Antigravity:** `%USERPROFILE%\.gemini\antigravity\mcp_config.json` (mẫu: [`examples/mcp_config.antigravity.json`](examples/mcp_config.antigravity.json))

</details>

---

### 3. Bật điều khiển Chrome / Edge đang đăng nhập sẵn (Tùy chọn, 2 bước)

Muốn AI thao tác trong tab nền ngay trên **Chrome/Edge thật của bạn** (đã đăng nhập Gmail, Zalo, Thuế điện tử, Dịch vụ công...) mà không đụng tới chuột hay bàn phím?

**Bước A — Chạy script đăng ký Native Host & tạo key cục bộ cho extension:**

```powershell
.venv\Scripts\python.exe chrome-bridge\install.py
```

Chạy `install.py` trước sẽ tự sinh khóa công khai RSA cục bộ vào `chrome-bridge/extension/manifest.json` (cố định Extension ID trên máy bạn) và đăng ký `agy.chrome.bridge` trong Registry cho cả Chrome và Edge (`HKCU\Software\Google\Chrome\NativeMessagingHosts` & `HKCU\Software\Microsoft\Edge\NativeMessagingHosts`).

**Bước B — Nạp extension một lần:**

1. Mở `chrome://extensions` (hoặc `edge://extensions`)
2. Bật **Developer mode** (Chế độ dành cho nhà phát triển)
3. Chọn **Load unpacked** (Tải tiện ích đã giải nén) -> trỏ tới thư mục `<repo>\chrome-bridge\extension`

> **Mẹo:** Sau khi cập nhật `background.js`, chỉ cần bấm **Reload** một lần trên thẻ extension trong `chrome://extensions`.

---

### 4. Tùy chọn: Cài Agent Skill

Nếu bạn dùng Antigravity hoặc client hỗ trợ `SKILL.md`, copy file [`skills/agy-computer-use/SKILL.md`](skills/agy-computer-use/SKILL.md) để AI nắm ngay quy trình `observe -> act -> verify`, mẹo OCR cục bộ và các quy tắc an toàn.

---

## Lá chắn an toàn & riêng tư đặt con người làm trung tâm

Mọi lệnh gửi thao tác đều đi qua tầng kiểm tra an toàn tích hợp sẵn:

| Nhãn / Cơ chế | Bảo vệ cái gì | Hành vi thực tế |
|---|---|---|
| `[CALLING]` | Cuộc gọi Google Meet, Zoom, Teams, Messenger/Zalo/Discord | Chặn click, gõ phím, kéo focus và gắn debugger vào tab/cửa sổ gọi |
| `[BANKING]` | Cổng ngân hàng, thanh toán, phần mềm tài chính | Chặn mặc định, chỉ chạy nếu người dùng xác nhận `force=true` |
| `[PRIVATE_CHAT]` | Cửa sổ/tab chat Messenger, Zalo, Telegram, WhatsApp, Discord | Không làm gián đoạn cửa sổ chat bạn đang mở |
| `[AUDIBLE]` | Tab đang phát âm thanh hoặc video | Tự tách tab mới của AI sang cửa sổ Chrome chạy nền riêng `[AGENT_WIN]` |
| `[EMAIL]` | Webmail và ứng dụng email (`outlook.exe`, `olk.exe`, `thunderbird.exe`) | Gắn nhãn cảnh báo rõ ràng trong danh sách cửa sổ/tab |
| `[ADMIN]` | Cửa sổ chạy quyền Administrator (ranh giới UIPI Windows) | Cảnh báo sớm để tránh bấm trượt vô hình |
| `[USER_HERE]` / `[USER_ACTIVE]` / `[USER_BUSY]` | Phát hiện tay người dùng thật qua `GetLastInputInfo` | Không giành lại focus khi bạn vừa di chuột hoặc gõ phím |
| **Viền Cyan + Ngắt `ESC` `<50ms`** | Dừng khẩn cấp bằng phím vật lý | `start_overlay` vẽ khung cyan xuyên chuột quanh màn hình đang chạy; bấm `ESC` ngắt tức thì và nhả toàn bộ phím đang giữ |
| **Cho phép có phạm vi khi đang gọi** | Vừa họp/gọi video vừa để AI thao tác app khác | `start_overlay(hwnd=X, allow_while_calling=true)` chỉ mở quyền cho đúng cửa sổ `X`, mọi cửa sổ gọi/ngân hàng/chat vẫn khóa 100% |
| **Khóa cửa sổ & tổ hợp phím nguy hiểm** | Tránh gõ nhầm vào terminal/IDE đang mở | Từ chối phím nếu không truyền `hwnd`; yêu cầu `confirm=true` cho `win+r`, `alt+f4`, `ctrl+alt+delete`, `win+l`, v.v. |

---

## Thị giác cho Canvas, Game & Tốc độ cao

Khi ứng dụng dùng DirectX/Unity/Canvas hoặc tự vẽ UI khiến UI Automation trả về 0 phần tử, `agy-cpt-use-mcp.sou` tự động kích hoạt bộ công cụ thị giác chính xác cao:

- **Lưới tọa độ 3 tầng & `shot_id` tự bám cửa sổ:** `capture_window(hwnd, include_som=true)` tự vẽ lưới `100px` / `50px` / `25px` khi UIA không có phần tử. Khi truyền `shot_id` vào `click_screen`, `drag`, `scroll`, server tự quy đổi tọa độ ảnh sang **tọa độ `HWND` thực tế sau khi focus** — model không phải tự tính phép nhân scale.
- **Tự cắt viền đen DPI của `PrintWindow`:** Tự phát hiện và sửa lỗi đệm đen khi chụp cửa sổ trên màn hình laptop scale `125%`/`150%`.
- **WinRT OCR cục bộ (`~20ms`) không tốn thêm lượt đọc ảnh:** Truyền `ocr=true`, `ocr_region=[x1, y1, x2, y2]` hoặc `ocr_query="Xác nhận"` vào `capture_window`, `take_screenshot`, hoặc `desktop_batch` (`ocr_after=true`). Worker `Windows.Media.Ocr` chạy nền trả thẳng `"Nhãn" @(cx, cy)` trong `TextContent` để bước sau click trúng ngay.
- **`desktop_batch` 1 lệnh ăn ngay 25 bước:** Gộp `click`, `click_element`, `click_ocr`, `wait_ocr`, `set_value`, `type`, `hotkey`, `key_event`, `drag`, `scroll`, `wait`, `capture` với `ref_size=[w, h]` tự scale và `method="unicode"` + `clear_backspaces` + `focus_delay_ms` trị dứt điểm lỗi dính UniKey Telex trong game.
- **`cu_batch_runner.BatchSession` cho tác vụ lặp `>= 5` mục:** Xem [`examples/batch_runner_example.py`](examples/batch_runner_example.py) — chạy cục bộ hoàn toàn trong vài chục giây nhưng vẫn khóa chặt target HWND và giữ ngắt cứng `ESC <50ms`:

```python
from cu_batch_runner import BatchSession

with BatchSession(hwnd=target_hwnd, ref_size=(1280, 720)) as session:
    session.click(220, 140, wait_ms=250)
    session.scroll_until_ocr(
        "Mục cần chọn",
        region=[180, 160, 460, 440],
        scroll_xy=(320, 300),
        click_match=True,
    )
    session.type_text("Noi dung chinh xac", method="unicode", clear_backspaces=16, focus_delay_ms=150)
```

---

## Macro 0-Token (`ghi một lần -> tham số hóa -> phát lại`)

Với các form, báo cáo hoặc quy trình lặp lại hằng ngày:

1. **Ghi:** `macro(action="start", name="xuat_bao_cao")` — ghi nhận các thao tác đầu vào (cả Desktop UIA và trình duyệt), tự chuyển `#ref` tạm thời thành selector/automation ID bền vững.
2. **Tham số hóa & che mật khẩu:** `macro(action="stop", params={"khach_hang": "Công ty A"})` — tự biến giá trị thành `{{khach_hang}}`, đồng thời **ẩn toàn bộ ô mật khẩu thành `{{password}}`** (không bao giờ lưu mật khẩu ra file).
3. **Phát lại hoặc xuất thành Python:**
   - `macro(action="play", name="xuat_bao_cao", params={"khach_hang": "Công ty B"})` (hỗ trợ `dry_run=true`, `from_step`, `to_step`)
   - `macro(action="export_python", name="xuat_bao_cao")` — xuất thẳng thành script Python có thể chỉnh sửa tự do.

---

## Danh sách đầy đủ 32 MCP Tool

> **Lưu ý tương thích:** **31 tool** hoạt động trên mọi MCP client chuẩn stdio (Claude Desktop, Cursor, Windsurf...). Riêng `app_browser` (#30) điều khiển khung trình duyệt bên phải của **Antigravity IDE** qua `DevToolsActivePort`.

<details>
<summary><b>Bấm để xem chi tiết 32 MCP tool theo 6 nhóm chức năng</b></summary>

### 1. Quản lý cửa sổ & Overlay an toàn (7)
| Tool | Chức năng |
|---|---|
| `start_overlay` | Hiển thị khung viền cyan xuyên chuột + banner trên màn hình mục tiêu, bật cờ ngắt `ESC`, hỗ trợ `allow_while_calling=true` giới hạn theo `hwnd`. |
| `stop_overlay` | Tắt lớp phủ overlay trên màn hình. |
| `list_windows` | Liệt kê cửa sổ kèm `HWND`, tiêu đề, tiến trình, kích thước và các nhãn `[CALLING]`/`[PRIVATE_CHAT]`/`[BANKING]`/`[ADMIN]`/`[USER_ACTIVE]`. |
| `launch_app` | Mở ứng dụng theo tên ngắn (`notepad`, `calc`, `chrome`, `edge`, `word`, `excel`...), file `.exe`, URI (`ms-settings:`) hoặc tên trong Start Menu (cả Store apps). |
| `get_foreground_window` | Xem cửa sổ đang ở foreground, `user_idle_ms`, `user_busy` và mức độ nhạy cảm. |
| `focus_window` | Đưa cửa sổ lên foreground theo `HWND` hoặc tiêu đề, hỗ trợ đổi `state` (`normal`/`maximized`/`minimized`) hoặc `rect=[x, y, w, h]`. |
| `wait` | Chờ tối đa 30 giây, tự ngắt ngay nếu bấm `ESC`. |

### 2. Windows UI Automation & Phần tử giao diện (6)
| Tool | Chức năng |
|---|---|
| `observe` | Điểm bắt đầu chuẩn: đọc cây UIA siêu nhanh qua `IUIAutomation CacheRequest`, trả `#N` + tọa độ + DPI; hỗ trợ `query`, `control_type`, `scope="window\|document"`, `interactive_only`, `include_screenshot`, `include_som`, `include_grid`. |
| `ui_tree` | Đọc cây UIA dạng chữ với nhiều tùy chọn lọc sâu (`max_depth`, `max_nodes`, `only_named`, `offset`). |
| `click_element` | Click theo `#ref`, tên không phân biệt dấu, `automation_id`, hoặc `control_type` (`clicks=1\|2\|3`, `invoke_only=true` kích hoạt ngầm không cướp focus). |
| `set_value` | Thay thế nội dung ô nhập/combobox qua UIA `ValuePattern` hoặc gõ trực tiếp (hoạt động cả với hộp thoại `Save As`/`Open`) và đọc kiểm tra lại. |
| `wait_for` | Đợi phần tử khớp `query`/`control_type` xuất hiện (hoặc biến mất với `gone=true`). |
| `read_text` | Đọc toàn bộ chữ của trang web, văn bản hoặc một phần tử theo trang (`start`/`max_chars`). |

### 3. Nhập liệu & Batch Desktop/Canvas (8)
| Tool | Chức năng |
|---|---|
| `type_text` | Gõ chữ có kiểm tra đúng `hwnd`, tự né lỗi UniKey/EVKey (khôi phục clipboard chữ gốc), hỗ trợ `method="unicode"` + `clear_backspaces` + `focus_delay_ms` cho game/DirectX. |
| `hotkey` | Gửi tổ hợp phím (`ctrl+s`, `alt+tab`, `f5`...), khóa an toàn đòi `confirm=true` với phím hệ thống nguy hiểm. |
| `key_event` | Nhấn giữ hoặc nhả phím (`down`/`up`, giữ theo `duration` 0.05..5.0s). |
| `mouse_move` | Di chuyển con trỏ theo pixel màn hình hoặc theo tọa độ ảnh `shot_id`. |
| `click_screen` | Click theo tọa độ ảnh `shot_id` tự quy đổi sang cửa sổ thật + tùy chọn `capture_after`. |
| `drag` | Kéo thả từ `(x1, y1)` đến `(x2, y2)` hỗ trợ `shot_id` và `capture_after`. |
| `scroll` | Cuộn chuột 4 hướng (`up`/`down`/`left`/`right`) tại tọa độ chỉ định. |
| `desktop_batch` | Chạy gộp 1–25 bước (`click`, `click_element`, `click_ocr`, `wait_ocr`, `set_value`, `type`, `hotkey`, `key_event`, `drag`, `scroll`, `wait`, `capture`) trong 1 lần gọi. |

### 4. Chụp màn hình & OCR cục bộ (2)
| Tool | Chức năng |
|---|---|
| `capture_window` | Chụp riêng một cửa sổ kể cả khi bị che khuất, tự sửa viền DPI, hỗ trợ zoom `1:1` (`region`/`ref`/`preset`), `include_som`, lưới 3 tầng, và WinRT OCR (`ocr`, `ocr_region`, `ocr_query`). |
| `take_screenshot` | Chụp toàn màn hình desktop ảo hoặc crop `1:1` theo `shot_id` kèm lưới tọa độ và WinRT OCR. |

### 5. Điều khiển trình duyệt (8)
| Tool | Chức năng |
|---|---|
| `chrome_browser` | Điều khiển **Chrome/Edge đang đăng nhập sẵn của bạn** trong tab nền qua Agy Chrome Bridge (`open`, `tabs`, `activate`, `snapshot`, `read`, `screenshot` có SoM & `full_page`, `click`, `hover`, `type`, `select`, `upload`, `dialog`, `press`, `scroll`, `wait`, `logs` có `errors_only`, `downloads`, `viewport`/`device`, `batch`, `eval`, `done`). Hỗ trợ OOPIF iframe, shadow DOM, input React và tự cách ly `[AGENT_WIN]`. |
| `app_browser` | *(Riêng cho Antigravity IDE)* Điều khiển trình duyệt tích hợp ở khung bên phải Antigravity. |
| `browser_get_active_tab` | Đọc nhanh URL và tiêu đề tab Chrome/Edge qua UIA không cần chụp ảnh. |
| `browser_open_tab` | Mở tab mới (`Ctrl+T`) và điều hướng URL. |
| `browser_navigate` | Nhập URL vào thanh địa chỉ (`Ctrl+L`) không đụng clipboard. |
| `browser_close_tab` | Đóng tab hiện tại (`Ctrl+W`). |
| `cdp_list_tabs` | Liệt kê tab của Chrome đang mở cổng debug `--remote-debugging-port`. |
| `cdp_action` | Chạy thao tác DOM + ghi log console/network qua Playwright CDP debug port. |

### 6. Ghi & phát lại Macro (1)
| Tool | Chức năng |
|---|---|
| `macro` | `start`, `stop`, `cancel`, `list`, `show`, `play`, `export_python`, `delete` (đưa vào Recycle Bin). Hỗ trợ tham số hóa `{{param}}` và tự động ẩn mật khẩu `{{password}}`. |

</details>

---

## Biến môi trường cấu hình

| Biến | Mặc định | Công dụng |
|---|---|---|
| `AGY_CU_ALLOW_TITLES` | Không đặt | Danh sách chuỗi tiêu đề cửa sổ (cách nhau bằng dấu phẩy) được phép nhận thao tác |
| `AGY_CU_PRESENCE_MS` | `2500` | Ngưỡng thời gian (ms) phát hiện người dùng vừa thao tác `[USER_BUSY]` |
| `AGY_CU_SESSION_ID` | Rỗng | Cô lập file lock/abort overlay theo từng phiên agent (tối đa 24 ký tự) |
| `AGY_CU_CDP_PORT` | `9222` | Cổng debug cho `cdp_list_tabs` / `cdp_action` |
| `AGY_CU_CHROME_PROFILE` | `~/.gemini/chrome_debug_profile` | Thư mục profile Chrome khi bật `auto_launch=true` ở tool CDP |
| `AGY_CU_CACHE_DIR` | `~/.gemini/auto_cache` | Nơi lưu file kết nối `chrome_bridge.json` |
| `AGY_CU_MACRO_DIR` | `~/.gemini/macros` | Thư mục lưu các file macro JSON |
| `AGY_CU_LOG` | `%TEMP%\agy_computer_use.log` | Đường dẫn log JSONL xoay vòng |

---

## Chạy kiểm thử (Tests)

```powershell
# Kiểm thử nâng cấp & xuất macro sang Python
python tests/test_computer_use_upgrades.py

# Bộ test CI chuẩn (kiểm tra cú pháp, stdio MCP JSON-RPC, schema, unit & mock)
python tests/test_computer_use.py --ci

# Bộ test đầy đủ trên máy Windows thật (kèm Win32 Notepad + smoke test overlay 1.2s)
python tests/test_computer_use.py
```

---

## MCP Registry, Chỉ số tin cậy & Kiểm thử trực tuyến

Bạn có thể xem trước toàn bộ lược đồ **32 MCP tool** (đầy đủ 4 cờ `annotations` chuẩn `readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint` cùng **100% (`32/32`)** tool test coverage), báo cáo kiểm toán bảo mật độc lập và thử nghiệm trực tuyến trước khi cài trên máy:

- **Trang danh bạ Glama:** [glama.ai/mcp/servers/athsou/agy-cpt-use-mcp.sou](https://glama.ai/mcp/servers/athsou/agy-cpt-use-mcp.sou) — hỗ trợ thử trực tuyến qua [MCP Inspector](https://glama.ai/mcp/inspector).
- **M8ven Trust Index (Verified Publisher · Live Monitored):** [![M8ven Score](https://m8ven.ai/badge/mcp/athsou-agy-cpt-use-mcp-sou-26sf64?v=c084c36bd4a72c6f9af10ca353f5e499)](https://m8ven.ai/mcp/athsou-agy-cpt-use-mcp-sou-26sf64?s=readme) — huy hiệu kiểm định bảo mật & mức độ tin cậy tự động quét theo từng commit.
- **Official MCP Registry ID:** `io.github.athsou/agy-cpt-use-mcp` ([`server.json`](server.json) kèm gói `.mcpb` đã kiểm băm trên [GitHub Releases](https://github.com/athsou/agy-cpt-use-mcp.sou/releases/latest)).

<p align="center">
  <a href="https://glama.ai/mcp/servers/athsou/agy-cpt-use-mcp.sou">
    <img src="https://glama.ai/mcp/servers/athsou/agy-cpt-use-mcp.sou/badges/card.svg" width="380" alt="agy-cpt-use-mcp.sou MCP server on Glama" />
  </a>
</p>

---

## Đóng góp & Bảo mật

- Xem [CONTRIBUTING.md](CONTRIBUTING.md) để biết cấu trúc mã nguồn và quy trình PR.
- Xem [SECURITY.md](SECURITY.md) để hiểu cơ chế bảo vệ và cách báo cáo lỗ hổng bảo mật.

## Giấy phép

Phát hành theo giấy phép [MIT License](LICENSE) — Copyright (c) 2026 Sou (`@athsou`).

---

<div align="center">

### Crafted by **Sou** ([@athsou](https://github.com/athsou)) · [sou.io.vn](https://sou.io.vn)

Nếu `agy-cpt-use-mcp.sou` giúp ích cho công việc hằng ngày của bạn, hãy tặng repo một ⭐ **Star** hoặc trích dẫn qua [`CITATION.cff`](CITATION.cff) nhé!

</div>
