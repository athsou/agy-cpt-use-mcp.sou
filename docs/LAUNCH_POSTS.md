# Launch & Promotion Kit — `agy-cpt-use-mcp.sou`

Ready-to-publish promotional copy, GitHub metadata, and technical storytelling assets across Vietnamese and global developer communities. Every technical claim below matches the actual `v6.6.0` codebase.

---

## 1. GitHub Repository Settings (Do This Right After Pushing)

### About Description (149 chars — fits GitHub's 160-char limit cleanly)

```text
Windows Native Desktop, Canvas & Logged-In Chrome MCP Server (32 tools: UIA CacheRequest, ~20ms WinRT OCR, MV3 Chrome Bridge, ESC guard & macros)
```

### Website URL

```text
https://github.com/athsou/agy-cpt-use-mcp.sou#readme
```

### Topics (12 tags)

```text
mcp, model-context-protocol, computer-use, windows-automation, ui-automation, chrome-extension, ocr, claude-desktop, cursor, windsurf, python, desktop-automation
```

### Social Preview Image (`Settings -> General -> Social preview`)

GitHub recommends `1280x640` PNG/JPG for link unfurls on Facebook, X, LinkedIn, and Discord. You can render `assets/banner.svg` to PNG (`1280x640`) or take a clean dark-mode screenshot of the cyan overlay + Chrome Bridge running side-by-side.

### High-Impact Demo GIF Checklist (Optional boost before posting)

Recording 2–3 short 10-second GIFs and dropping them under `assets/` dramatically boosts GitHub Star conversion:
1. **GIF 1 (The Hook):** AI opening a background `[AGENT_WIN]` Chrome tab in your logged-in Chrome while you keep moving your mouse freely over a `[CALLING]` window.
2. **GIF 2 (Canvas/Game OCR):** `capture_window(include_grid=true)` + `ocr_region` returning `"Button" @(cx, cy)` and clicking in 1 turn, then pressing `ESC` to stop instantly.
3. **GIF 3 (Zero-Token Macro):** `macro(start)` -> `macro(stop)` -> `macro(export_python)` showing `{{password}}` auto-redacted.

---

## 2. Vietnamese — Facebook / J2TEAM Community / AI Dev Groups

> **Best groups:** J2TEAM Community, Nghiện Code / Việt Nam AI Builders, Claude / Cursor / MCP Vietnam.
> **Tip:** Attach a short demo video/GIF or screenshot of `assets/banner.svg` + Chrome Bridge running in a background window.

```markdown
Mình vừa open-source bộ MCP Server điều khiển máy tính Windows & Chrome "chạy thực chiến" mà mình tự build và mài giũa suốt thời gian qua: **agy-cpt-use-mcp.sou (v6.6.0)** — MIT License, đã lên Official MCP Registry (`io.github.athsou/agy-cpt-use-mcp`), M8ven Verified Publisher (**0 cảnh báo chất lượng**), đầy đủ 4 MCP Tool Annotations cho cả 32 tool, phủ test 32/32 tool (100%) và trải qua 40+ vòng gia cố bảo mật fail-closed — dùng được luôn cho **Claude Desktop, Cursor, Windsurf, Antigravity** hay bất kỳ MCP client chuẩn stdio nào.

Trước đây dùng mấy tool Computer Use thuần chụp ảnh mình rất ức chế vì 6 bệnh kinh điển:
❌ Đang họp Meet/Zalo/nhắn tin mà AI tự nhảy vào cướp chuột, click đè lên màn hình
❌ Mở Chrome qua Playwright là ra profile trắng tinh, mất sạch login Gmail/cổng dịch vụ công/hệ thống nội bộ
❌ Gõ tiếng Việt qua UniKey/EVKey toàn bị Telex sửa thành chữ lỗi trong app/game DirectX (`oo -> ô`, `w -> ư`)
❌ Màn hình laptop scale 125%/150% hay bị lệch viền đen `PrintWindow`, click trượt tọa độ
❌ Gặp app Canvas/Game không có UIA là cứ chụp ảnh -> chờ AI đọc -> click -> chụp tiếp, 20 thao tác mất nửa tiếng
❌ Quy trình lặp đi lặp lại mỗi ngày nhưng lần nào cũng đốt token chạy lại từ đầu

Và đây là **6 điểm ăn tiền** của **agy-cpt-use-mcp.sou** (32 MCP tools, thuần Python stdio JSON-RPC 2.0):

1️⃣ **Extension `Agy Chrome Bridge` đóng gói sẵn — KHÔNG chiếm chuột, KHÔNG chiếm tab:**
Repo đi kèm trọn bộ Extension MV3 + Native Messaging Host `127.0.0.1` (`chrome-bridge/`). AI thao tác DOM, shadow DOM, OOPIF iframe, upload file, bắt log console/network ngay trong **tab nền của Chrome/Edge thật đã đăng nhập sẵn** (Gmail, Zalo, Thuế điện tử, Dịch vụ công...):
- **Không cướp chuột, không cướp bàn phím** — bạn vẫn gõ code/làm việc bình thường.
- **Không chiếm tab đang xem (`[USER_HERE]`):** Nếu có tab gọi điện/nhạc/chat/ngân hàng, AI tự tách sang một cửa sổ nền riêng (`[AGENT_WIN]`, `focused: false`) và giữ nguyên focus cho bạn — cửa sổ chính **không bị chèn thêm tab lạ** và **không dính thanh banner debug**.
- **Không chen ngang tab bạn đang bật `F12` DevTools**, khóa đổi `viewport` ngoài `[AGENT_WIN]`, và tự dọn sạch thanh debug khi xong (`done`).

2️⃣ **Lá chắn bảo vệ người dùng thật (Human-First Guardrails):**
Server tự gắn nhãn ngữ cảnh `[CALLING]` (Meet/Zoom/Teams/Zalo call), `[BANKING]`, `[PRIVATE_CHAT]`, `[AUDIBLE]`, `[ADMIN]`, `[USER_BUSY]` (đo `GetLastInputInfo`).
- Có cuộc gọi/nhạc/chat riêng tư? AI tự tách sang cửa sổ nền riêng `[AGENT_WIN]`, cấm tiệt việc nhảy vào màn hình chính của bạn.
- Nếu muốn AI tự chạy ở một app phụ trong lúc bạn đang call? Có cơ chế `allow_while_calling=true` khóa phạm vi duy nhất vào đúng `HWND` đó.
- Kèm khung viền cyan xuyên chuột (`start_overlay`) + **ngắt khẩn cấp phím `ESC` < 50ms** nhả toàn bộ phím ngay lập tức.

3️⃣ **Windows UIA siêu tốc qua `IUIAutomation CacheRequest`:**
Đọc cây phần tử UIA chỉ bằng 1 lần IPC cho mỗi node thay vì gọi từng thuộc tính, đánh số `#1, #2...` để AI click/điền form chuẩn xác, hỗ trợ `invoke_only=true` bấm ngầm không giật focus.

4️⃣ **Trị triệt để UniKey/EVKey & DPI Scale 125%/150%:**
`type_text` tự nhận biết bộ gõ tiếng Việt để dán khôi phục clipboard gốc, hoặc dùng `method="unicode"` (`KEYEVENTF_UNICODE`) + `clear_backspaces` xuyên qua hook Telex vào thẳng game/DirectX. Chụp ảnh tự cắt viền đen DPI của `PrintWindow` và tự quy đổi tọa độ ảnh `shot_id` theo vị trí cửa sổ live mới nhất.

5️⃣ **WinRT OCR cục bộ (~20ms) + Lưới 3 tầng cho Canvas/Game:**
Khi UIA trả 0 phần tử, `capture_window` tự kẻ lưới 3 tầng (`100px`/`50px`/`25px`) + gọi worker `Windows.Media.Ocr` chạy sẵn ở local, trả thẳng chữ + tọa độ `@(cx, cy)` ngay trong text response để bước sau click luôn, không tốn thêm lượt đọc ảnh. Kèm `desktop_batch` (gộp 25 bước/1 call) và `BatchSession` Python cho tác vụ lặp hàng chục mục trong vài chục giây.

6️⃣ **Macro 0-Token + Tự ẩn mật khẩu:**
`macro(start)` -> làm một lần -> `macro(stop, params=...)` -> `macro(play)` phát lại không qua LLM, hoặc `export_python` ra script sửa tay. Mọi ô nhập mật khẩu tự động bị che thành `{{password}}`, tuyệt đối không lưu ra ổ cứng.

🔗 **GitHub (MIT License — 32 tools, test suite đầy đủ):**
https://github.com/athsou/agy-cpt-use-mcp.sou

Anh em dev kéo về cắm thử vào Claude Desktop / Cursor / Antigravity xem có mượt không, cho mình xin 1 ⭐ hoặc góp ý PR nếu thấy chỗ nào tối ưu thêm được nhé!
```

---

## 3. Vietnamese — Viblo / Technical Blog Post

```markdown
# Tự xây dựng Computer-Use MCP Server thực chiến trên Windows: UIA CacheRequest, WinRT OCR ~20ms, Chrome MV3 Bridge và lá chắn chống AI cướp chuột

> Mã nguồn mở (MIT): https://github.com/athsou/agy-cpt-use-mcp.sou

Khi mới dùng thử các agent điều khiển máy tính (Computer Use), phần lớn mọi người đều trải qua một cảm giác giống nhau: demo nhìn rất ngầu, nhưng bật lên chạy công việc hằng ngày trên Windows thì vướng đủ thứ: AI nhảy đè lên cuộc gọi Google Meet, mở Chrome lên lại bắt đăng nhập lại từ đầu, gõ tiếng Việt qua UniKey thì dính chữ, còn màn hình laptop scale 150% thì click hụt liên tục.

Thay vì viết một wrapper mỏng quanh `pyautogui`, mình thiết kế **agy-cpt-use-mcp.sou** (`v6.6.0`, `Chrome Bridge v1.2.0` đa profile song song `<pid>:<tabId>`, 32 MCP tools đủ 4 annotation boolean chuẩn OpenAI/Claude directory, 40+ vòng gia cố fail-closed & che URL/secret theo cấu trúc, phủ test 32/32 tool và hỗ trợ sandbox kiểm thử non-Windows) từ gốc rễ kiến trúc Windows Win32 + Browser MV3 để giải quyết đúng các nút thắt đó. Dưới đây là 5 bài toán kỹ thuật cốt lõi trong repo:

### 1. Giảm chi phí đọc UI Desktop bằng `IUIAutomation CacheRequest`
Các thư viện UIA thông thường truy vấn từng thuộc tính (`Name`, `ControlType`, `BoundingRectangle`, `AutomationId`...) qua nhiều lần gọi COM/IPC cho mỗi phần tử. Trong `src/cu_helpers.py`, hàm `walk_ui_cached` dùng `CreateCacheRequest()` để gom toàn bộ thuộc tính vào một lần IPC duy nhất, kết hợp `TreeScope_Subtree` và `RawView` có kiểm soát, giúp danh sách `#ref` cho `observe()` phản hồi nhanh kể cả với cửa sổ nhiều control hoặc Electron/Chromium đã đánh thức accessibility qua `WM_GETOBJECT`.

### 2. Extension `Agy Chrome Bridge`: Không chiếm chuột, không chiếm tab, giữ nguyên Chrome đã đăng nhập
Playwright mặc định mở một trình duyệt tách biệt không có cookie. Còn bật `--remote-debugging-port` lên profile chính thì vừa bất tiện vừa lộ cổng debug.
`chrome-bridge/` (đóng gói sẵn trong repo) chọn kiến trúc 2 lớp:
- **MV3 Extension (`extension/background.js`):** Gắn `chrome.debugger` vào tab nền mà **không đụng tới chuột/bàn phím vật lý** và **không giật tab `[USER_HERE]` của người dùng**. Khi phát hiện tab gọi điện/âm thanh/chat/ngân hàng (hoặc `new_window=true`), bridge tạo cửa sổ nền tách biệt (`[AGENT_WIN]`, `focused: false` và trả focus về cửa sổ trước đó) để cửa sổ chính không bị thêm tab lạ hay dính banner debug; từ chối đè tab đang bật `F12` DevTools; hỗ trợ **OOPIF**, **open shadow DOM**, input **React** (`REACT_SET_VALUE_JS`), chụp ảnh `full_page` / SoM `[#N]`, vòng đệm console/network, và tự khôi phục trạng thái qua `syncAttachedFromTargets` + `chrome.storage.session` khi Service Worker MV3 ngủ đông.
- **Native Messaging Host (`host/agy_chrome_host.py`):** Mở server TCP cục bộ chỉ lắng nghe `127.0.0.1` kèm token ngẫu nhiên theo phiên.

### 3. Bảo vệ người dùng đang làm việc (`[CALLING]`, `[BANKING]`, `[USER_BUSY]`, `ESC <50ms`)
Một trình điều khiển desktop an toàn không chỉ có nút tắt trên UI:
- `GetLastInputInfo` (đã loại trừ chính khoảng thời gian `SendInput` của tool qua `_SELF_INPUT_SPAN` có xử lý tràn 32-bit `GetTickCount64`) để nhận biết khi nào tay người dùng thật vừa chạm chuột/phím (`[USER_BUSY]`).
- Phân loại tự động cả cửa sổ desktop lẫn tab Chrome (`[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, `[EMAIL]`, `[AUDIBLE]`, `[ADMIN]` UIPI). Nếu phát hiện tab gọi điện/ngân hàng/nhạc đang chạy, `chrome_browser(open)` tự mở một cửa sổ Chrome nền tách biệt (`[AGENT_WIN]`).
- `agy_screen_overlay.py` vẽ khung cyan click-through (`WS_EX_TRANSPARENT | WS_EX_LAYERED`) và theo dõi phím `ESC` vật lý để ngắt mọi chuỗi thao tác trong chưa đầy 50ms.

### 4. Khử lỗi DPI 125%/150% và biến OCR cục bộ thành tọa độ click ngay
- `detect_printwindow_dpi_pad` phát hiện phần đệm đen bên phải/dưới khi `PrintWindow` chụp cửa sổ ở DPI scale khác 100% và kéo khớp lại đúng kích thước vật lý `dwm_window_bounds`.
- Khi UIA trả 0 phần tử (Canvas/Game/DirectX), `capture_window` kẻ lưới 3 tầng (`100px` / `50px` / `25px`) và có thể gọi thẳng persistent PowerShell worker dùng `Windows.Media.Ocr` (`~20ms`) để trả về `"Text" @(cx, cy)` ngay trong nội dung text của response.
- Với tác vụ lặp `>= 5` bước trên Canvas/Game, `cu_batch_runner.BatchSession` cho phép chạy kịch bản cục bộ khóa chặt đúng `HWND` mục tiêu (tự dừng ngay nếu người dùng bấm sang cửa sổ khác) thay vì tốn 20–30 phút qua LLM từng bước.

### 5. Macro tham số hóa & che mật khẩu tự động
`macro(start)` ghi nhận thao tác (tự phân giải `#ref` sang selector/automation ID bền vững) -> `macro(stop, params=...)` tham số hóa biến `{{param}}`, tự ẩn mọi ô mật khẩu thành `{{password}}` -> `macro(play)` hoặc `macro(export_python)` sinh thẳng mã Python tái sử dụng.

---
Mời bạn tham khảo toàn bộ mã nguồn (MIT) và tài liệu cài đặt trong 60 giây tại:
👉 **https://github.com/athsou/agy-cpt-use-mcp.sou**
```

---

## 4. English — Reddit (`r/LocalLLaMA`, `r/ClaudeAI`, `r/mcp`)

### Title Options
- **Option A (`r/mcp` / `r/ClaudeAI`):** `I open-sourced a Windows Desktop + Logged-In Chrome MCP Server (32 tools: UIA CacheRequest, ~20ms WinRT OCR, MV3 Chrome Bridge & ESC safety guard)`
- **Option B (`r/LocalLLaMA`):** `Built a local-first Windows Computer Use MCP server that doesn't hijack your calls/chats, keeps your real Chrome logins, and avoids UniKey/DPI drift`

### Body

```markdown
Most computer-use MCP servers on Windows fall apart the moment you try using them on your actual daily machine:
- They click right over your Zoom/Meet call or personal chat when you're actively working.
- Browser automation launches a blank logged-out Chromium window instead of your real authenticated Chrome tabs.
- Typing into DirectX/game inputs or through IMEs (like Vietnamese UniKey Telex) mangles text.
- `125%`/`150%` Windows DPI scaling causes `PrintWindow` black padding and coordinate drift.
- Canvas/game UIs with 0 UIA controls force dozens of slow screenshot round-trips.

So I packaged and open-sourced **`agy-cpt-use-mcp.sou`** (`v6.6.0`, MIT, published on the Official MCP Registry + M8ven Verified Publisher with 0 quality warnings) — a standalone pure-stdio JSON-RPC 2.0 MCP server in Python (**32 tools** with full 4-flag MCP annotations, 40+ phases of adversarial fail-closed hardening & 100% test coverage: 31 universal for Claude Desktop / Cursor / Windsurf / any MCP host, plus `app_browser` for Antigravity IDE).

Repo: **https://github.com/athsou/agy-cpt-use-mcp.sou**

### What makes it different under the hood:
1. **Bundled `Agy Chrome Bridge` — Zero Mouse Hijack, Zero Tab Stealing (`chrome_browser`):**
   Ships with a lightweight local MV3 extension + `127.0.0.1` token-authenticated native messaging host (`chrome-bridge/`). Your physical mouse and keyboard never get hijacked, your active `[USER_HERE]` and `F12` DevTools tabs are never touched, and whenever `[CALLING]`/`[AUDIBLE]`/`[PRIVATE_CHAT]`/`[BANKING]` tabs exist it isolates automation into a separate background `[AGENT_WIN]` window (`focused: false`, restoring focus to you) so your main window never gets stray tabs or Chrome's debugging banner. Still gives you full OOPIF iframe, open shadow DOM, React-safe input, `full_page`/SoM screenshots, console/network buffers, and MV3 service-worker recovery on your real authenticated sessions.
2. **Human-First Safety & Privacy Isolation:**
   Automatically detects and tags `[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, `[AUDIBLE]`, `[EMAIL]`, `[ADMIN]` (UIPI), and `[USER_BUSY]` (via `GetLastInputInfo` excluding self-injected input). If a call/chat/banking tab is open, `chrome_browser(open)` isolates automation into a separate background `[AGENT_WIN]`. Pressing physical `ESC` aborts any action/batch within `<50ms` and releases held keys, paired with a click-through cyan monitor overlay.
3. **Fast Win32 UIA (`CacheRequest`) + Local WinRT OCR (`~20ms`):**
   `observe()` walks UIA trees with `IUIAutomation CacheRequest` (1 IPC per element instead of ~7) and wakes Chromium accessibility via `WM_GETOBJECT`. On canvas/custom UIs with 0 UIA elements, `capture_window` auto-fixes `PrintWindow` DPI padding, draws a 3-tier pixel grid (`100px`/`50px`/`25px`), tracks live post-focus `HWND` bounds via `shot_id`, and runs a persistent local `Windows.Media.Ocr` worker to return `"Label" @(cx, cy)` coords straight in text output (zero extra screenshot read turns).
4. **IME / DirectX Typing + Local Batch & Zero-Token Macros:**
   - `type_text` handles IME hooks cleanly (clipboard preservation + `KEYEVENTF_UNICODE` mode with `clear_backspaces` & `focus_delay_ms`).
   - `desktop_batch` runs up to 25 steps in 1 call; `cu_batch_runner.BatchSession` handles `>=5` repetitive canvas steps locally with strict target-window locking.
   - `macro` records desktop + browser steps once, parameterizes `{{vars}}`, auto-redacts passwords as `{{password}}`, and exports editable Python via `export_python`.

Would love feedback from anyone building Windows agents or MCP clients!
```

---

## 5. English — X (Twitter) Launch Thread

```markdown
1/7
Most "Computer Use" agents break on a real Windows desktop.
They click over your calls, lose your Chrome logins, mangle IME typing, and drift on 125%/150% DPI screens.

Today I'm open-sourcing **agy-cpt-use-mcp.sou** (`v6.6.0`, MIT) — a 32-tool native Windows & Parallel Multi-Profile Logged-In Chrome MCP Server (40+ phases of fail-closed security hardening, full 4-flag MCP annotations, 100% tool test coverage, Official MCP Registry & M8ven Verified Publisher with 0 warnings). 🧵👇

🔗 https://github.com/athsou/agy-cpt-use-mcp.sou

2/7
🌐 **Bundled `Agy Chrome Bridge`: Zero Mouse Hijack, Zero Tab Stealing (`chrome_browser`)**
Instead of spawning a logged-out Playwright browser or stealing your cursor, our included MV3 extension + Native Host lets AI work in *your real logged-in Chrome*:
- Zero mouse/keyboard capture
- Never steals `[USER_HERE]` or `F12` DevTools tabs
- Auto-isolates into a separate background `[AGENT_WIN]` (no stray tabs or debug banner on your main window!)
- Full OOPIF iframes, shadow DOM, React inputs, console/network logs

3/7
🛡️ **Human-First Guardrails**
Automation pauses for humans, not the other way around:
- Auto-tags `[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, `[AUDIBLE]`, `[ADMIN]`, `[USER_BUSY]`
- Isolates agent tabs into `[AGENT_WIN]` when you're on a call or watching video
- Click-through cyan border + `<50ms` hardware `ESC` kill switch

4/7
⚡ **Fast UIA + ~20ms Local WinRT OCR**
- `observe()` uses `IUIAutomation CacheRequest` (1 IPC/element instead of ~7)
- Zero-UIA canvas/game UI? `capture_window` fixes `PrintWindow` DPI padding, draws a 3-tier `100/50/25px` grid, and runs local `Windows.Media.Ocr` returning `"Button" @(cx, cy)` right in text output.

5/7
⌨️ **Built for tricky inputs & speed**
- Preserves clipboard text when bypassing IME/UniKey Telex hooks
- `KEYEVENTF_UNICODE` mode for DirectX/game search inputs
- `desktop_batch` (25 steps in 1 MCP call) + `cu_batch_runner.BatchSession` for local target-locked loops

6/7
🔁 **Zero-Token Macros (`record -> parameterize -> replay`)**
Record a workflow once with `macro(start)`, turn literals into `{{params}}` (passwords auto-redacted as `{{password}}`), and replay deterministically — or run `macro(export_python)` to generate clean Python.

7/7
Works out of the box with Claude Desktop, Cursor, Windsurf, and Antigravity (31 universal MCP tools + `app_browser` bonus for Antigravity IDE, full `readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint` annotations, multi-profile `Agy Chrome Bridge v1.2.0`).

⭐ Star or clone it here: https://github.com/athsou/agy-cpt-use-mcp.sou
```

---

## 6. English — Hacker News (`Show HN`) & LinkedIn

### Show HN

```text
Title: Show HN: Agy-cpt-use-mcp.sou – Windows Desktop and Logged-In Chrome MCP Server

Repo: https://github.com/athsou/agy-cpt-use-mcp.sou

Hi HN, I built and open-sourced a pure-stdio Python MCP server (32 tools, MIT) for Windows 10/11 desktop and browser automation that tries to solve the practical failure modes of running AI agents on a personal daily-driver PC:

1. Protecting active human sessions: uses GetLastInputInfo (subtracting self-injected SendInput windows) plus window/tab classification ([CALLING], [BANKING], [PRIVATE_CHAT], [AUDIBLE], [ADMIN]) to avoid interrupting calls, chats, or banking tabs, paired with a <50ms hardware ESC kill switch.
2. Bundled Agy Chrome Bridge extension for zero-mouse, zero-tab-hijack browser control: ships an MV3 extension (chrome.debugger + chrome.storage.session SW recovery + OOPIF) and 127.0.0.1 token-authenticated Native Messaging host so the agent drives your real logged-in Chrome/Edge without touching your physical mouse/keyboard, never steals your active [USER_HERE] or F12 DevTools tabs, and isolates into a separate background [AGENT_WIN] window (keeping stray tabs and debug banners out of your main window).
3. Handling non-UIA canvas/game surfaces and DPI scaling: fixes PrintWindow DPI black-border padding, attaches live post-focus HWND-tracking shot_ids, and runs a persistent local Windows.Media.Ocr worker (~20ms) returning text + @(cx, cy) directly in TextContent.
4. Deterministic replay: records UIA + browser steps into parameterized JSON macros (redacting password fields as {{password}}) or exports standalone Python scripts.

Happy to answer questions about Windows UIA CacheRequest, WinRT OCR over PowerShell stdio, or MV3 debugger isolation.
```

### LinkedIn Post

```markdown
Excited to open-source **agy-cpt-use-mcp.sou (v6.6.0)** — a native Windows Desktop & Parallel Multi-Profile Logged-In Chrome MCP Server built for real-world daily workflows (MIT License, Official MCP Registry `io.github.athsou/agy-cpt-use-mcp`, M8ven Verified Publisher with 0 quality warnings).

Most desktop AI automation demos fall apart on a real machine: they interrupt active video calls, lose browser logins, drift on scaled monitors, or burn LLM loops on repetitive UI steps.

`agy-cpt-use-mcp.sou` brings 32 pure-stdio MCP tools (each declaring full 4-flag MCP annotations with 100% tool test coverage) compatible with Claude Desktop, Cursor, Windsurf, and Antigravity:
• **Bundled `Agy Chrome Bridge` (Zero Mouse Hijack, Zero Tab Stealing):** Included MV3 extension + `127.0.0.1` token-authenticated native host keeps your real Chrome/Edge logins, never hijacks your mouse/keyboard or active/`F12` tabs, and auto-isolates into a background `[AGENT_WIN]` window with OOPIF, shadow DOM, and console/network capture.
• **Human-First Guardrails:** Auto-isolates `[CALLING]`, `[BANKING]`, `[PRIVATE_CHAT]`, and `[USER_BUSY]` contexts, plus a `<50ms` physical `ESC` abort and click-through cyan border overlay.
• **Fast Win32 UIA & Local WinRT OCR:** `IUIAutomation CacheRequest` tree inspection + persistent `Windows.Media.Ocr` worker returning text and `@(cx, cy)` coordinates directly in tool output, plus automatic `PrintWindow` DPI-pad correction.
• **Zero-Token Replay:** Record-once parameterized JSON macros (with `{{password}}` auto-redaction) and Python script export.

Explore the codebase, architecture diagram, and 60-second setup guide on GitHub:
https://github.com/athsou/agy-cpt-use-mcp.sou

#OpenSource #MCP #AI #Automation #WindowsDev #Python
```

---

## 7. Fresh `v6.6.0` Release & Hardening Spotlight Posts (Ready to Publish)

### 7.1 Vietnamese — Bài kỹ thuật / Cập nhật `v6.6.0` (Viblo / GitHub Discussions / Dev Community)

```markdown
# `agy-cpt-use-mcp.sou v6.6.0`: Chuyện gì xảy ra khi đem một Computer-Use MCP Server trên Windows đi kiểm thử đối kháng hơn 40 vòng?

> Mã nguồn mở (MIT): https://github.com/athsou/agy-cpt-use-mcp.sou
> Official MCP Registry: `io.github.athsou/agy-cpt-use-mcp` · M8ven Verified Publisher (0 cảnh báo chất lượng)

Làm một bản demo AI bấm chuột trên Windows mất vài tiếng. Nhưng để chạy ổn định trên **máy tính cá nhân làm việc hằng ngày** — mở song song nhiều profile Chrome đang đăng nhập, vừa họp vừa code, tuyệt đối không rò rỉ token/URL ngân hàng vào log lỗi, và không bao giờ bấm trùng nút khi socket bị ngắt — lại là một bài toán hoàn toàn khác.

Bản **`v6.6.0`** vừa phát hành là đợt nâng cấp sâu nhất về **bảo mật fail-closed, đa profile song song và độ tin cậy** từ trước đến nay (+6.400 dòng test đối kháng mới, tổng **26/26** bài kiểm thử đầy đủ + **14/14** unit test nâng cấp trên Python 3.12 & 3.14):

1. **Đa profile Chrome Bridge song song & định danh `<pid>:<tabId>`:**
   - Khi mở cùng lúc nhiều profile Chrome/Edge (`[P1]`, `[P2]`), `chrome_browser(action="tabs")` và `downloads` nay quét song song qua `concurrent.futures`, tránh nghẽn nối tiếp.
   - Nếu hai profile vô tình trùng số `tabId` của Chrome, bạn truyền thẳng `tab_id="<pid>:<tabId>"` để định tuyến chính xác từng profile.
   - Bổ sung ranh giới ghi `_CbPreWriteError`: nếu socket đứt **sau khi đã gửi byte lệnh click/submit**, server báo lỗi sạch thay vì retry mù gây bấm lặp ngoài ý muốn.

2. **Chống rò rỉ URL & token theo cấu trúc HTML/JS/JSON (Zero-Leak Redaction):**
   - Trong thực tế, lỗi CDP, log hành động hay mô tả macro rất dễ vô tình mang theo URL ngân hàng, query chứa `?token=...` hoặc tiêu đề cửa sổ đang họp.
   - `v6.6.0` tích hợp bộ quét theo ngữ cảnh ngoặc/escape (`_scan_payload_opaque_spans`, `_redact_inline_urls`, `_ProtLogStr`) và chế độ fail-closed ngay cả khi chạy tách rời `cu_helpers.macro_to_python`, tự thay thế các chuỗi nhạy cảm thành `<redacted>` / `<protected>`.

3. **Tiền kiểm tra lược đồ cả 32 tool + bảo vệ điều hướng trong `batch` & `cdp_action`:**
   - Mọi lệnh đi qua `_prevalidate_tool_call` (kiểm tra kiểu, URL hợp lệ, selector UIA, strict boolean `_as_bool`) trước khi chạm desktop hay trình duyệt.
   - `batch` nay hỗ trợ luôn `reload`, `back`, `forward` — và tự làm mới metadata bảo vệ sau mỗi bước chuyển trang (`_ab_refresh_tab_meta`) để chặn ngay nếu trang tự redirect sang tab `[BANKING]`/`[CALLING]`/`[AUTH]`.
   - `wait` tự chịu các lỗi CDP thoáng qua lúc trang đang nạp lại và tự chuẩn hóa `timeout >= 1000` sang mili-giây; Shadow DOM / iframe kiểm tra che khuất sâu 64 tầng và ưu tiên đúng nút trong `[role=dialog]`.

4. **Khóa an toàn tiến trình con & bàn phím:**
   - `_popen_detached` bảo đảm tiến trình con không bao giờ rò byte lạ vào đường ống stdio JSON-RPC của MCP.
   - `_release_vks` chỉ nhả đúng các phím do chuỗi hiện tại vừa nhấn khi gặp lỗi; macro dùng kiểm tra mật khẩu fail-closed (`_is_password_or_unknown`) và khóa tiêu đề đầy đủ bằng HMAC (`_macro_title_hmac`).

5. **Đạt chuẩn danh bạ MCP hiện đại:**
   - Đủ cả **4 cờ MCP Tool Annotations** (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) cho **32/32 tool**, phủ test **100% tool**, khởi chạy `initialize`/`tools/list` an toàn trên sandbox Linux/macOS, và đã xóa sạch **0 cảnh báo** ở M8ven Trust Index.

Xem release `v6.6.0` (kèm gói `.mcpb` đã ký băm SHA-256) tại:
👉 https://github.com/athsou/agy-cpt-use-mcp.sou/releases/tag/v6.6.0
```

### 7.2 English — Reddit (`r/mcp`, `r/LocalLLaMA`, `r/ClaudeAI`) & Show HN Update Post

```markdown
Title: Show HN / Update: agy-cpt-use-mcp.sou v6.6.0 — What 40+ rounds of adversarial hardening taught me building a Windows Desktop & Multi-Profile Chrome MCP server

Repo: https://github.com/athsou/agy-cpt-use-mcp.sou
Release: https://github.com/athsou/agy-cpt-use-mcp.sou/releases/tag/v6.6.0 (MIT · Official MCP Registry `io.github.athsou/agy-cpt-use-mcp` · M8ven Verified Publisher, 0 quality warnings)

When you run a Computer-Use MCP server on a daily-driver Windows machine (not a disposable Docker container), the hardest bugs aren't "how do I click a button" — they're edge cases that leak secrets, double-submit actions, or misfire mid-navigation.

I just shipped **v6.6.0** (+6,400 lines of adversarial regression tests; 26/26 full Windows checks + 14/14 upgrade unit tests on Python 3.12 & 3.14) covering what broke when I stress-tested every tool:

1. **Zero-duplicate mutation retries across parallel Chrome profiles:**
   - Multi-profile `Agy Chrome Bridge v1.2.0` (`_CB_POOL`) now queries `tabs` and `downloads` across all live Chrome/Edge profiles in parallel and supports `tab_id="<pid>:<tabId>"` when two profiles share a numeric Chrome tab ID.
   - Split bridge transport failures at the write boundary (`_CbPreWriteError`): if a socket EOF happens *after* a mutating request was written, it fails cleanly instead of blindly retrying a click/submit.
2. **Structural secret & protected-URL redaction (zero-leak logs, errors, and exported macros):**
   - Built a backslash-parity HTML/JS/JSON/URL scanner (`_scan_payload_opaque_spans`, `_redact_inline_urls`, `_ProtLogStr`) synced with a fail-closed fallback in `cu_helpers.macro_to_python` so banking/auth/call URLs, tokens, and protected window titles (`<protected>`) stay scrubbed out of diagnostics, action logs, and exported Python macros.
3. **Fail-closed mid-navigation guards & upfront 32-tool prevalidation:**
   - `app_browser`/`chrome_browser` `batch` now supports `reload`/`back`/`forward` and re-verifies live URL/title category (`_ab_refresh_tab_meta`) after navigation steps so redirects into `[BANKING]`/`[CALLING]`/`[AUTH]` tabs are blocked fail-closed.
   - `cdp_action` enforces `_cdp_guard_page` across every sub-step; `wait` handles transient navigation CDP errors cleanly; Shadow DOM/iframe occlusion walks up to 64 layers and ranks visible `[role=dialog]` buttons ahead of occluded duplicates behind modals.
   - Every tool call passes upfront schema/type/URL/strict-bool prevalidation (`_prevalidate_tool_call`) before touching the OS or browser.
4. **Zero-leak stdio & MCP directory compliance:**
   - `_popen_detached` guarantees child processes never corrupt the MCP JSON-RPC stdout pipe; `_release_vks` rolls back only newly pressed keys on failure.
   - All **32/32 tools** declare explicit literal boolean `readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint` annotations, **100% tool test coverage**, and safe non-Windows `initialize`/`tools/list` sandbox startup — clearing all M8ven Trust Index quality suggestions (0 warnings).

Happy to discuss any of the Win32 UIA, MV3 Chrome Bridge, or adversarial URL-redaction details!
```

### 7.3 English — Short Release Post (X / Dev.to / GitHub Discussions)

```markdown
Just shipped **agy-cpt-use-mcp.sou v6.6.0** (MIT) — our biggest security, reliability & multi-profile release yet for Windows Desktop & Logged-In Chrome MCP automation:

• Parallel multi-profile Chrome Bridge (`_CB_POOL`) + `tab_id="<pid>:<tabId>"` routing + post-write EOF no-retry guard (`_CbPreWriteError`)
• 40+ phases of adversarial fail-closed hardening: upfront 32-tool prevalidation, structural HTML/JS/JSON URL secret redaction, mid-batch `reload`/`back`/`forward` redirect guards, 64-layer Shadow DOM/modal ranking & `_popen_detached` zero-pipe-leak spawning
• Full 4-flag MCP annotations on all 32/32 tools, 100% tool test coverage (+6,400 lines of new tests), non-Windows sandbox-safe startup, and **0 quality warnings** on M8ven Trust Index (Verified Publisher · Live Monitored)

Release + signed `.mcpb`: https://github.com/athsou/agy-cpt-use-mcp.sou/releases/tag/v6.6.0
Official MCP Registry: `io.github.athsou/agy-cpt-use-mcp`
```
