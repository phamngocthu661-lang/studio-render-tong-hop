# NHẬT KÝ TIẾN ĐỘ PHÁT TRIỂN — STUDIO RENDER GPU TỔNG HỢP (`D:\STUDIO_RENDER_TONG_HOP`)

## Phiên bản V3.0.0-UNIFIED — 04/12/2026: Hợp Nhất 2 Pipeline Render (Nhật Drama + Ông Già Mexico) & Khóa Key Dùng Chung
- **Kiến trúc hợp nhất 2 Pipeline Render tách biệt trên cổng `8899`:**
  - Giao diện chủ [`frontend/index.html`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/index.html) & [`frontend/shell.js`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/shell.js) cho phép chọn trực tiếp **`🇯🇵 Key Nhật Drama (VOICEVOX / Omni)`** hoặc **`🇲🇽 Key Ông Già Mexico (4 Lớp + Nền Xanh)`**.
  - **Engine Nhật Drama ([`channels/nhat_drama/`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/nhat_drama)):** giữ nguyên `VOICEVOX DirectML GPU Cluster` / `OmniVoice Nhật` (`nhat_drama.wav`, `Drama.wav`), hiệu ứng sao + drawbox + watermark + `.srt` Nhật (không cần ảnh nền xanh `9:16`).
  - **Engine Ông Già Mexico ([`channels/padre_mx/`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/padre_mx)):** giữ nguyên `OmniVoice CUDA es-MX` (`04_mx_ong_gia_padre_implacable`), FFmpeg 4 lớp (`Stock + Kho_Green + DeepLabV3 9:16 + CapCut Karaoke .ASS`), xuất 5 file sạch ngoài bỏ `renders/`.
  - **Bảo vệ VRAM & An toàn Web Local:** [`backend/server.py`](file:///D:/STUDIO_RENDER_TONG_HOP/backend/server.py) trang bị `UnifiedLocalRequestGuard` (loopback + Cookie `studio_session`), khóa GPU chéo 2 kênh (`HTTP 409` nếu kênh kia đang render, tự xả VRAM worker khi đổi kênh), và trỏ nút nhận kho 1-chạm sang [`D:\STUDIO_VIET_KICH_BAN`](file:///D:/STUDIO_VIET_KICH_BAN).
- **Khóa Bảo Mật Key dùng chung (`shared/shared_license.py`):**
  - Đồng bộ 100% với App Viết Kịch Bản qua [`shared/shared_license.py`](file:///D:/STUDIO_RENDER_TONG_HOP/shared/shared_license.py) và [`Quan_Ly_Cap_Key_Studio_Tong_Hop.exe`](file:///D:/STUDIO_ADMIN_KEYGEN/Quan_Ly_Cap_Key_Studio_Tong_Hop.exe). Chặn HTTP `403` mọi luồng render/import/preview khi chưa có Key mở khóa đúng kênh đang chọn.
- **Kiểm định & Test đã chạy:**
  - `node --check` trên `shell.js`, `channel_bridge.js`, `ui/nhat_drama/app.js`, `ui/padre_mx/app.js`: ĐẠT (`exit 0`).
  - `pytest tests/test_unified_render.py` (Python `3.11.9` CUDA): **2/2 PASSED** (`10.62s`).
  - `code_ontology_guard.py verify`: **`PASS`** (`149/149` file Python, 0 đứt gãy import).

## Cập nhật V3.0.1 — 04/12/2026: Siết Khóa Cứng Màn Hình Bản Quyền & Chặn 100% API Chưa Có Key
- **Frontend Hard Lock Gate ([`frontend/index.html`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/index.html) & [`frontend/shell.js`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/shell.js)):**
  - Thêm màn hình khóa cứng `#channel-lock-gate.show` mặc định che toàn bộ vùng Render ngay khi tải trang; hai iframe kênh giữ `src="about:blank"` (`data-src="/ui/..."`) và chỉ tải UI khi kênh tương ứng đã mở khóa.
  - Ẩn nút đóng & chặn `ESC` khi chưa có Key; tự động đồng bộ mở khóa ngay khi App Viết Kịch Bản kích hoạt `STUDIO-...` / `DRAMA-...` / `MEXICO-...`.
- **Backend Dispatcher ([`backend/server.py`](file:///D:/STUDIO_RENDER_TONG_HOP/backend/server.py)):**
  - Siết chặt `UnifiedRenderDispatcher`: chặn `HTTP 403` toàn bộ `/api/*` nghiệp vụ (bao gồm `open_browser`, `ideas/save`, `open-folder`, `stocks/*`, `render-scripts/app-viet-dirs`...) trừ `_PUBLIC_GET_PASSTHROUGH` (`/api/config`, `/api/hardware`) và `_PUBLIC_POST_PASSTHROUGH` (`heartbeat-alive`, `window-closed`), đồng thời đóng WebSocket nếu chưa kích hoạt Key.
- **Kết quả kiểm thử V3.0.1:**
  - `pytest tests/test_unified_render.py` (Python `3.11.9`): **2/2 PASSED** (`11.08s`).
  - `code_ontology_guard.py verify`: **`PASS`** (`149/149` file Python).

## Cập nhật V3.1.0 — 04/12/2026: Đồng Bộ Giao Diện Render Nhật Mẫu Sidebar Mexico & Dùng Chung 5 Nick ChatGPT (9222–9229)
- **Đồng Bộ Giao Diện Render Nhật ([`frontend/ui/nhat_drama/index.html`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/nhat_drama/index.html), [`style.css`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/nhat_drama/style.css), [`app.js`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/nhat_drama/app.js)):**
  - Chuyển sang bố cục Sidebar trái 5 tab chuẩn Mexico (`Nhận kịch bản`, `Dựng video`, `Giọng & Stock`, `Cài đặt`, `Chẩn đoán`), bảng màu `#0f1418` / `#161b20` / `#34c77b` và các nhóm thẻ `.sx` / `.sx-item` / `.set` / `.dx-*`, giữ thanh gọn 5 nút ChatGPT trên top bar.
  - Bảo toàn đầy đủ tính năng đặc thù Nhật (`VOICEVOX DirectML` vs `OmniVoice CUDA`, 4 thanh trượt giọng đọc, Preview 5 lớp Star/DarkBand/Sub `#FFFF15`, `SRT -> ChatGPT SEO`, Auto Stock `720p`).
- **Dùng Chung 5 Nick ChatGPT Giữa 2 App ([`shared/shared_chatgpt_profiles.py`](file:///D:/STUDIO_RENDER_TONG_HOP/shared/shared_chatgpt_profiles.py), [`channels/nhat_drama/backend/chatgpt_web_client.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/nhat_drama/backend/chatgpt_web_client.py), [`channels/padre_mx/backend/adas_script_engine.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/padre_mx/backend/adas_script_engine.py)):**
  - Thống nhất 5 tài khoản `acc_1..acc_5` (`9222, 9223, 9224, 9228, 9229`) tại `D:\STUDIO_CHATGPT_PROFILES` với khóa bảo vệ tab liên tiến trình `SharedActiveTabMap`; cập nhật nhãn cổng `9222–9229` trong [`frontend/ui/padre_mx/index.html`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/padre_mx/index.html) & [`frontend/ui/padre_mx/app.js`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/padre_mx/app.js).
- **Kết quả kiểm thử V3.1.0:**
  - `node --check` cho `frontend/ui/nhat_drama/app.js` & `frontend/ui/padre_mx/app.js`: **PASS**.
  - `pytest tests/test_unified_render.py`: **3/3 PASSED** (`10.38s`, Python `3.11.9`).
  - `code_ontology_guard.py verify`: **`PASS`** (`150/150` file Python).

## Cập nhật V3.1.1 — 04/12/2026: Bỏ Thanh ChatGPT Đầu Trang Render Nhật & Đưa Gọn Vào Tab Cài Đặt Giống Mexico
- **Đồng bộ Bố Cục Đầu Trang & Cài Đặt ([`frontend/ui/nhat_drama/index.html`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/nhat_drama/index.html), [`style.css`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/nhat_drama/style.css), [`app.js`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/nhat_drama/app.js)):**
  - Gỡ bỏ hoàn toàn thanh `.chatgpt-compact-bar` khỏi phần đầu trang Render Nhật để vùng header & workspace thoáng gọn đồng nhất với Render Mexico.
  - Chuyển khối quản lý 5 tài khoản ChatGPT dùng chung (`Acc #1..5`, cổng `9222, 9223, 9224, 9228, 9229`, nút `Hiện/Ẩn Chrome`, `Dọn tab`, bộ đếm `0/5`) vào thẻ **Tài khoản AI (ChatGPT)** bên trong **Tab Cài đặt (`#tab-settings`)** theo đúng lưới `.acc-grid` / `.ui-acc` của Mexico, vẫn giữ nguyên tính năng `SRT → ChatGPT SEO`.
- **Kết quả kiểm thử V3.1.1:**
  - `node --check` cho `frontend/ui/nhat_drama/app.js`: **PASS**.
  - `pytest tests/test_unified_render.py`: **3/3 PASSED** (`11.02s`, Python `3.11.9`).
  - `code_ontology_guard.py verify`: **`PASS`** (`150/150` file Python).

## Cập nhật V3.1.2 — 04/12/2026: Khóa Cứng Drama = VOICEVOX & Mexico = OmniVoice + Tự Động Chuyển GPU Theo Kênh
- **Chuyển đổi Engine GPU Tự Động Theo Kênh ([`backend/server.py`](file:///D:/STUDIO_RENDER_TONG_HOP/backend/server.py)):**
  - Bổ sung `_switch_gpu_voice_engine(target_ck)` dùng khóa `gpu_switch_lock`: khi chọn hoặc khởi động kênh `nhat_drama`, tự động giải phóng VRAM OmniVoice và khởi chạy `voicevox_gpu` (VOICEVOX DirectML); khi chọn hoặc khởi động `padre_mx`, tự động dừng các worker VOICEVOX và nạp `omnivoice_gpu` (OmniVoice CUDA).
  - Bổ sung `voice_engine` vào kết quả `/api/studio/switch-channel` và `/api/studio/state`.
- **Khóa Cứng Kênh Nhật Drama Dùng VOICEVOX ([`channels/nhat_drama/backend/voicevox_service.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/nhat_drama/backend/voicevox_service.py), [`pipeline.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/nhat_drama/backend/pipeline.py), [`server.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/nhat_drama/backend/server.py)):**
  - Tách danh sách `VOICEVOX_PRESETS` cho API & UI Nhật, khóa `load_voice_config` / `save_voice_config` / `activate_gpu_voice_server` / `_synthesize_project_voice` luôn dùng `voicevox_gpu` và tự giải phóng VRAM OmniVoice nếu từng nạp; cập nhật nhãn fallback diagnostics trong [`channels/padre_mx/backend/server.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/padre_mx/backend/server.py).
- **Ẩn Nút Chọn OmniVoice Khỏi UI Render Nhật ([`frontend/ui/nhat_drama/index.html`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/nhat_drama/index.html), [`app.js`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/ui/nhat_drama/app.js)):**
  - Gỡ nút `#btn-gpu-server-2` (OmniVoice CUDA GPU) khỏi Tab `Giọng & Stock` của Nhật và lọc dropdown mẫu giọng chỉ hiển thị các preset VOICEVOX.
- **Kết quả kiểm thử V3.1.2:**
  - `node --check` cho `frontend/ui/nhat_drama/app.js`: **PASS**.
  - `pytest tests/test_unified_render.py`: **4/4 PASSED** (`15.15s`, Python `3.11.9`).
  - `code_ontology_guard.py verify`: **`PASS`** (`150/150` file Python).

## Cập nhật V3.1.2-UNIFIED (OTA Sync) — 04/12/2026: Đồng Bộ GitHub Public & OTA Ký Ed25519 + Script Update Cả 2 App
- **Hệ Thống OTA Ký Ed25519 Dùng Chung ([`shared/shared_ota.py`](file:///D:/STUDIO_RENDER_TONG_HOP/shared/shared_ota.py), [`version.json`](file:///D:/STUDIO_RENDER_TONG_HOP/version.json)):**
  - Triển khai chung module OTA Ed25519 cho `D:\STUDIO_RENDER_TONG_HOP` (`phamngocthu661-lang/studio-render-tong-hop`), bảo vệ tuyệt đối `pretrained_models/`, `VOICEVOX_ENGINE/`, `bin/`, `assets/`, `Kho_Green/`, `Kho_Voice/`, `STOOK/`, `VIDEO XONG/`, `projects/`, `config/` và các junction/symlink.
  - Chuyển [`channels/nhat_drama/backend/updater_service.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/nhat_drama/backend/updater_service.py), [`channels/padre_mx/backend/logger_service.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/padre_mx/backend/logger_service.py), và [`channels/padre_mx/backend/ota_security.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/padre_mx/backend/ota_security.py) sang ủy quyền thống nhất qua `shared.shared_ota`, bảo toàn 100% Contract Lock.
- **Nối API Host & Giao Diện ([`backend/server.py`](file:///D:/STUDIO_RENDER_TONG_HOP/backend/server.py), [`frontend/index.html`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/index.html), [`frontend/shell.js`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/shell.js), `frontend/ui/*/app.js`):**
  - Hợp nhất `/api/update/status`, `/api/update/check`, `/api/update/apply` ở host_app + nút cập nhật trên topbar và sửa fallback GitHub URL sang `phamngocthu661-lang/studio-render-tong-hop`.
- **Tự Động Cập Nhật & Bảo Mật GitHub ([`.gitignore`](file:///D:/STUDIO_RENDER_TONG_HOP/.gitignore), [`Cap_Nhat_Nhanh.bat`](file:///D:/STUDIO_RENDER_TONG_HOP/Cap_Nhat_Nhanh.bat), [`Cap_Nhat_Ca_2_App.bat`](file:///D:/STUDIO_RENDER_TONG_HOP/Cap_Nhat_Ca_2_App.bat)):**
  - Tải & xác thực chữ ký cả 2 app trước khi dừng tiến trình (`8900`/`8899`), cài đặt an toàn và tự mở lại đồng thời cả 2 ứng dụng.

## Cập nhật V3.1.3-UNIFIED — 04/12/2026: Chống Tắt Nhầm App Khi Đóng Tab/Reload Iframe & Favicon Console
- **Khắc phục tắt oan tiến trình Render qua `/api/app/window-closed` ([`shared/shared_ota.py`](file:///D:/STUDIO_RENDER_TONG_HOP/shared/shared_ota.py), [`channels/nhat_drama/backend/server.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/nhat_drama/backend/server.py), [`channels/padre_mx/backend/server.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/padre_mx/backend/server.py)):**
  - Bổ sung `is_chromium_ui_window_alive()` để khi chạy ở chế độ Unified Host (`STUDIO_UNIFIED_HOST=1`), việc đóng tab phụ hoặc reload/chuyển key 1 trong 2 iframe không làm tắt nhầm toàn bộ server `8899` khi cửa sổ desktop UI chính vẫn đang mở.
- **Khắc phục 404 `/favicon.ico` tại [`frontend/index.html`](file:///D:/STUDIO_RENDER_TONG_HOP/frontend/index.html):** giúp trình duyệt đạt 0 console errors.

## Cập nhật V3.1.4-UNIFIED — 04/12/2026: Sửa Nạp Kịch Bản Từ App Viết KB, Portable Máy Khách & Render Thực Tế
- **Sửa lỗi tìm nhầm thư mục App Viết Kịch Bản (`get_sibling_app_viet_dirs()`) ([`shared/shared_paths.py`](file:///D:/STUDIO_RENDER_TONG_HOP/shared/shared_paths.py), `channels/nhat_drama/backend/adas_script_engine.py`, `channels/padre_mx/backend/adas_script_engine.py`, `frontend/ui/*`):**
  - Trước đây tìm nhầm thư mục cũ `APP_VIET_KICH_BAN` / `APP_VIET_KICH_BAN_MEXICO` khiến nút nạp kịch bản bị rỗng; đã sửa `find_sibling_writer_channel_dirs()` ưu tiên quét đúng `STUDIO_VIET_KICH_BAN/channels/<channel_key>/...` cùng cấp và hỏi trực tiếp `:8900/api/health`, giữ fallback cho app cũ.
- **Portable Launcher, ChatGPT Profile Fallback & Kho STOOK Di Động ([`Chay_Render_Tong_Hop.bat`](file:///D:/STUDIO_RENDER_TONG_HOP/Chay_Render_Tong_Hop.bat), [`Cap_Nhat_Nhanh.bat`](file:///D:/STUDIO_RENDER_TONG_HOP/Cap_Nhat_Nhanh.bat), [`Cap_Nhat_Ca_2_App.bat`](file:///D:/STUDIO_RENDER_TONG_HOP/Cap_Nhat_Ca_2_App.bat), [`shared/shared_chatgpt_profiles.py`](file:///D:/STUDIO_RENDER_TONG_HOP/shared/shared_chatgpt_profiles.py), [`channels/padre_mx/backend/stock_manager.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/padre_mx/backend/stock_manager.py)):**
  - Chạy portable qua `%~dp0`, tự động dò Python CUDA 3.11 trên máy lạ, tự fallback ChatGPT profiles sang `%LOCALAPPDATA%\StudioTongHop\STUDIO_CHATGPT_PROFILES` nếu thiếu ổ `D:\`, tự fallback `stook_dir` về `channels/padre_mx/STOOK` nếu đường dẫn máy cũ (`D:\Mexico ông già\STOOK`) không tồn tại trên máy khách, và bảo vệ `cache/`, `*.nut` khỏi bị GitHub/OTA đụng tới.
- **Nghiệm thu thực tế E2E:** Render thành công video Full HD thật `>= 60s` trên cả 2 kênh (**Nhật Drama** `VOICEVOX DirectML GPU` -> `88.98s`, `63.8 MB` & **Ông Già Mexico** `OmniVoice CUDA` + 4 lớp + tách nền xanh + Karaoke -> `80.28s`, `109.5 MB`), test khóa/mở 1 Key dùng chung từ `Quan_Ly_Cap_Key_Studio_Tong_Hop.exe`, OTA giải nén + verify Ed25519 thật từ GitHub và mở Chrome CDP dùng chung.

## Cập nhật V3.1.5-UNIFIED — 04/12/2026: Bắt Buộc Kiểm Tra Cloud Note Trước Khi Tải & Đồng Bộ Gộp Mỗi Lần Dùng Link Stock
- **Module chuẩn hóa & truy xuất link Stock dùng chung ([`shared/shared_stock_links.py`](file:///D:/STUDIO_RENDER_TONG_HOP/shared/shared_stock_links.py)):**
  - Thống nhất kiểm tra hợp lệ ID (`PX_*`, `PB_*`, YouTube 11 ký tự), trích xuất mã nguồn từ URL YouTube / Pexels / Pixabay & từ tên file/thư mục stock đã render (`stock_<ID>_part*`, `YT_<ID>`, `PEXELS_PIXABAY_*`).
  - Khắc phục triệt để lỗi chuẩn hóa URL làm cụt đuôi `youtube.com/watch?v=...` thành `/watch`, giữ nguyên ID video YouTube trong khi vẫn cắt `?token=...` ở link CDN Pexels/Pixabay.
- **Kênh Nhật Drama ([`channels/nhat_drama/backend/stock_manager.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/nhat_drama/backend/stock_manager.py)):**
  - `download_youtube_and_slice()` đồng bộ kéo Cloud Note (`https://rentry.co/nhat-drama-stock-9f8a7b6c`) & check cả ID lẫn URL TRƯỚC khi gọi `yt_dlp` lẫn ngay sau `extract_info(download=False)`.
  - `record_used_yt_link()` và `download_pexels_pixabay_stock_reel()` đồng bộ gộp trực tiếp lên Cloud Note thay vì đẩy ngầm qua daemon thread; `ensure_minimum_stock_hours()` sync Cloud Note trước các đợt tải bù.
  - `mark_as_used()` tự trích ID nguồn của stock vừa render, ghi sổ cái và đồng bộ gộp lên Cloud Note mỗi lần sử dụng.
- **Kênh Ông Già Mexico ([`channels/padre_mx/backend/stock_manager.py`](file:///D:/STUDIO_RENDER_TONG_HOP/channels/padre_mx/backend/stock_manager.py)):**
  - `download_youtube_and_slice()` kéo Cloud Note (`https://rentry.co/mexico-ong-gia-stock-8a9b2c`) và chặn trùng bằng cả ID lẫn URL TRƯỚC khi gọi probe `yt-dlp`.
  - `download_pexels_pixabay_stock_reel()` & `search_new_youtube_candidates()` check cả ID lẫn URL trước khi tải, đồng bộ 1 lần sau batch.
  - Sửa `record_used_yt_link()` & `sync_cloud_used_links()` luôn kéo & gộp Cloud Note trước khi đẩy lên và chặn ghi đè Rentry nếu GET trang Note thất bại tạm thời (chống mất 1.261+ ID từ các máy khác); `mark_as_used()` tự đồng bộ link nguồn lên Cloud Note mỗi khi render dùng stock.
- **Bảo vệ file dữ liệu & Kiểm thử ([`.gitignore`](file:///D:/STUDIO_RENDER_TONG_HOP/.gitignore), [`tests/test_unified_render.py`](file:///D:/STUDIO_RENDER_TONG_HOP/tests/test_unified_render.py)):**
  - Chặn `channels/*/used_stock_links.json`, `used_stocks_history.json`, `settings.json`, `custom_stock_links.txt` khỏi GitHub; bổ sung test cô lập hoàn toàn (`test_stock_cloud_check_before_download_and_sync_on_use`).
  - `code_ontology_guard.py verify`: **`PASS`** (`155/155` file Python) • `pytest tests/test_unified_render.py`: **6/6 PASSED**.

## Cập nhật V3.1.6-UNIFIED — 04/12/2026: Đóng Gói Bộ Cài Khách Hàng Độc Lập (`STUDIO_Render_GPU_Tong_Hop_Bo_Cai.zip`)
- **Trình cài đặt AI GPU & Tài nguyên đầy đủ ([`Cai_Dat_May_Moi.bat`](file:///D:/STUDIO_RENDER_TONG_HOP/Cai_Dat_May_Moi.bat), [`install_setup.py`](file:///D:/STUDIO_RENDER_TONG_HOP/install_setup.py), [`requirements.txt`](file:///D:/STUDIO_RENDER_TONG_HOP/requirements.txt), [`HUONG_DAN_CAI_DAT_KHACH_HANG.txt`](file:///D:/STUDIO_RENDER_TONG_HOP/HUONG_DAN_CAI_DAT_KHACH_HANG.txt)):**
  - Hỗ trợ kiểm tra/cài đặt tự động Python 3.11.9, PyTorch CUDA (`torch`, `torchaudio`, `torchvision`), `onnxruntime-gpu`, `omnivoice`, `faster-whisper` và tự động nối Junction 0-byte `channels/nhat_drama/pretrained_models/OmniVoice` sang bản đóng gói sẵn của `padre_mx`.
  - Đóng gói tách biệt ra `D:\STUDIO_Render_GPU_Tong_Hop_Bo_Cai.zip` kèm `Studio_Render_GPU.exe`, tích hợp sẵn `VOICEVOX_ENGINE`, `OmniVoice` (1 bản dùng chung không trùng lặp 3.1 GB), `ffmpeg`/`ffprobe`, `Kho_Green`, `Kho_Voice`, `assets`, loại bỏ 100% dữ liệu cá nhân (`used_stock_links.json`, `license*`, `config/`, `BROWSER_PROFILE*`, `STOOK`, `projects`, `ADMIN_KEYGEN`, `.git`).
