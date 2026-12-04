# -*- coding: utf-8 -*-
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


@pytest.fixture
def isolated_render_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local_appdata"))
    monkeypatch.setenv("STUDIO_LICENSE_DIR", str(tmp_path / "lic_dir"))
    monkeypatch.setenv("STUDIO_SKIP_GPU_BOOT", "1")
    cfg_bak = {}
    for rel in (
        "config.json",
        "channels/nhat_drama/config.json",
        "channels/nhat_drama/storage_paths.json",
        "channels/padre_mx/config/config.json",
        "channels/padre_mx/config/storage_paths.json",
    ):
        fp = ROOT_DIR / rel
        if fp.exists():
            cfg_bak[fp] = fp.read_bytes()

    from backend.server import create_app

    app = create_app(ROOT_DIR)
    for pl, ch in ((app.state.jp_pipeline, "nhat_drama"), (app.state.mx_pipeline, "padre_mx")):
        if pl is not None:
            sb = tmp_path / ch
            (sb / "projects").mkdir(parents=True, exist_ok=True)
            (sb / "VIDEO XONG").mkdir(parents=True, exist_ok=True)
            pl.default_projects_dir = sb / "projects"
            pl.projects_dir = sb / "projects"
            pl.final_video_dir = sb / "VIDEO XONG"

    client = TestClient(app, base_url="http://127.0.0.1:8899")
    try:
        yield app, client, tmp_path
    finally:
        for fp, raw in cfg_bak.items():
            fp.write_bytes(raw)


def test_render_app_dual_pipelines_and_shared_license_gate(isolated_render_env):
    app, c, tmp_path = isolated_render_env
    from shared.shared_license import UnifiedLicenseManager, generate_license_key, get_machine_hwids

    # 1. Cookie guard chặn request không phải loopback/không session; sau GET / thì mở session hợp lệ
    r_root = c.get("/")
    assert r_root.status_code == 200
    assert 'class="channel-lock-gate show"' in r_root.text
    assert 'id="frame-nhat_drama" src="about:blank"' in r_root.text
    assert 'id="frame-padre_mx" src="about:blank"' in r_root.text
    assert c.get("/ui/nhat_drama/index.html").status_code == 200
    assert c.get("/ui/padre_mx/index.html").status_code == 200
    assert c.get("/api/health").status_code == 200

    # Kiểm tra cấu hình tách biệt của 2 kênh Render
    cfg_jp = c.get("/api/config", headers={"X-Studio-Channel": "nhat_drama"}).json()
    cfg_mx = c.get("/api/config", headers={"X-Studio-Channel": "padre_mx"}).json()
    assert cfg_mx["render_only_mode"] is True
    assert cfg_mx["thumb_mode"] == "green_only"
    assert cfg_mx["active_channel_key"] == "padre_mx"
    # Kênh Nhật dùng renderer Nhật riêng (particles/VOICEVOX), Mexico dùng 4 lớp DeepLabV3 + green_plate
    assert app.state.jp_pipeline is not app.state.mx_pipeline
    assert type(app.state.jp_pipeline).__module__ == "channels.nhat_drama.backend.pipeline"
    assert type(app.state.mx_pipeline).__module__ == "channels.padre_mx.backend.pipeline"

    # 2. Khi chưa có Key -> chặn TẤT CẢ các hành động nghiệp vụ cả 2 kênh (HTTP 403)
    assert c.post("/api/start", json={"script_text": "こんにちは"}, headers={"X-Studio-Channel": "nhat_drama"}).status_code == 403
    assert c.post("/api/start", json={"script_text": "Hola mundo"}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.post("/api/render-scripts/import-text", json={"script_text": "abc"}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.post("/api/chatgpt/open_browser", json={}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.post("/api/gemini/open_browser", json={}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.post("/api/adas/ideas/save", json={}, headers={"X-Studio-Channel": "nhat_drama"}).status_code == 403
    assert c.post("/api/open-folder", json={}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 403
    assert c.get("/api/render-scripts/app-viet-dirs", headers={"X-Studio-Channel": "padre_mx"}).status_code == 403

    # 3. Kích hoạt 1 Key ở App Viết KB mô phỏng -> App Render nhận tự động!
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    writer_mgr = UnifiedLicenseManager(tmp_path / "app1_mock", app_role="writer")
    act_writer = writer_mgr.activate_license(k_studio)
    assert act_writer["valid"] is True

    # App Render tự nhận bản quyền ngay lập tức mà KHÔNG cần nhập lại Key
    lic_render = c.get("/api/license/status").json()
    assert lic_render["valid"] is True
    assert set(lic_render["unlocked_channels"]) == {"nhat_drama", "padre_mx"}

    # Qua được cổng 403 trên cả 2 kênh (chỉ còn kiểm tra dữ liệu đầu vào rỗng -> 400)
    assert c.post("/api/start", json={"script_text": ""}, headers={"X-Studio-Channel": "nhat_drama"}).status_code == 400
    assert c.post("/api/start", json={"script_text": ""}, headers={"X-Studio-Channel": "padre_mx"}).status_code == 400


def test_gpu_cross_channel_lock_and_writer_inbox_integration(isolated_render_env):
    app, c, tmp_path = isolated_render_env
    from shared.shared_license import generate_license_key, get_machine_hwids

    assert c.get("/").status_code == 200
    hw = get_machine_hwids()
    k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
    assert c.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

    # Nếu Nhật đang chạy Render (is_running=True) -> bấm Render bên Mexico phải bị khóa GPU (409) chống tràn VRAM
    app.state.jp_pipeline.is_running = True
    try:
        r_conflict = c.post("/api/start", json={"script_text": "Hola"}, headers={"X-Studio-Channel": "padre_mx"})
        assert r_conflict.status_code == 409
    finally:
        app.state.jp_pipeline.is_running = False

    # Chuyển đổi kênh qua lại lưu trạng thái sạch
    sw_mx = c.post("/api/studio/switch-channel", json={"channel_key": "padre_mx"})
    assert sw_mx.status_code == 200 and sw_mx.json()["active_channel"] == "padre_mx"
    sw_jp = c.post("/api/studio/switch-channel", json={"channel_key": "nhat_drama"})
    assert sw_jp.status_code == 200 and sw_jp.json()["active_channel"] == "nhat_drama"

    # Kiểm tra nhận diện kho App 1 hợp nhất
    sib_dirs = c.get("/api/render-scripts/app-viet-dirs", headers={"X-Studio-Channel": "padre_mx"})
    assert sib_dirs.status_code == 200
    mx_paths = [d["path"] for d in sib_dirs.json().get("dirs", [])]
    assert any("STUDIO_VIET_KICH_BAN" in p and "padre_mx" in p for p in mx_paths), mx_paths
    sib_jp = c.get("/api/render-scripts/app-viet-dirs", headers={"X-Studio-Channel": "nhat_drama"})
    assert sib_jp.status_code == 200
    jp_paths = [d["path"] for d in sib_jp.json().get("dirs", [])]
    assert any("STUDIO_VIET_KICH_BAN" in p and "nhat_drama" in p for p in jp_paths), jp_paths



def test_render_shared_chatgpt_accounts_sync_with_writer(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    root_dir = Path(__file__).resolve().parents[1]
    if str(root_dir) not in sys.path:
        sys.path.insert(0, str(root_dir))

    from shared import shared_chatgpt_profiles as scp
    from channels.nhat_drama.backend import chatgpt_web_client as jp_render_client
    from channels.padre_mx.backend import adas_script_engine as mx_render_client

    expected_ports = [9222, 9223, 9224, 9228, 9229]
    expected_keys = ["acc_1", "acc_2", "acc_3", "acc_4", "acc_5"]

    assert list(jp_render_client.ACCOUNTS_CONFIG.keys()) == expected_keys
    assert list(mx_render_client.ACCOUNTS_CONFIG.keys()) == expected_keys
    assert [jp_render_client.ACCOUNTS_CONFIG[k]["port"] for k in expected_keys] == expected_ports
    assert [mx_render_client.ACCOUNTS_CONFIG[k]["port"] for k in expected_keys] == expected_ports
    assert [jp_render_client.ACCOUNTS_CONFIG[k]["profile_dir"] for k in expected_keys] == [
        mx_render_client.ACCOUNTS_CONFIG[k]["profile_dir"] for k in expected_keys
    ]

    shared_root = tmp_path / "STUDIO_CHATGPT_PROFILES"
    monkeypatch.setenv("STUDIO_SHARED_CHATGPT_DIR", str(shared_root))
    isolated_cfg = scp.build_shared_chatgpt_accounts_config()
    for k in expected_keys:
        assert isolated_cfg[k]["port"] == jp_render_client.ACCOUNTS_CONFIG[k]["port"]
        assert Path(isolated_cfg[k]["profile_dir"]).name == Path(
            jp_render_client.ACCOUNTS_CONFIG[k]["profile_dir"]
        ).name

    jobs_map = scp.create_shared_active_jobs_map(isolated_cfg)
    jobs_map["acc_2"]["tab_render_2"] = "proj_r2"
    assert scp.get_shared_active_tabs_for_port(9223) == {"tab_render_2": "proj_r2"}
    jobs_map["acc_2"].pop("tab_render_2", None)
    assert scp.get_shared_active_tabs_for_port(9223) == {}



def test_drama_locked_to_voicevox_and_mexico_locked_to_omnivoice(isolated_render_env):
    app, c, tmp_path = isolated_render_env
    from shared.shared_license import generate_license_key, get_machine_hwids
    from channels.nhat_drama.backend import voicevox_service as jp_vvs

    vv_cfg_path = ROOT_DIR / "channels" / "nhat_drama" / "voice_engine_config.json"
    vv_cfg_bak = vv_cfg_path.read_bytes() if vv_cfg_path.exists() else None
    try:
        assert c.get("/").status_code == 200
        hw = get_machine_hwids()
        k_studio = generate_license_key("M01", hwid_input=hw["hwid"], key_prefix="STUDIO")["key"]
        assert c.post("/api/license/activate", json={"license_key": k_studio}).status_code == 200

        # 1. Kênh Nhật Drama khóa cứng VOICEVOX DirectML & chỉ trả presets VOICEVOX
        sw_jp = c.post("/api/studio/switch-channel", json={"channel_key": "nhat_drama"})
        assert sw_jp.status_code == 200
        assert sw_jp.json()["voice_engine"] == "voicevox_gpu"

        jp_st = c.get("/api/voice-engine/status", headers={"X-Studio-Channel": "nhat_drama"})
        assert jp_st.status_code == 200
        jp_body = jp_st.json()
        assert jp_body["active_gpu_server"] == "voicevox_gpu"
        assert jp_body["config"]["engine_mode"] == "voicevox"
        assert jp_body["presets"] and all(p.get("engine") == "voicevox" for p in jp_body["presets"])

        # Kể cả khi gửi yêu cầu ép Omni_Drama_Clone hoặc omnivoice_gpu, Drama vẫn khóa về VOICEVOX
        forced = jp_vvs.save_voice_config(
            {"active_gpu_server": "omnivoice_gpu", "engine_mode": "omnivoice", "selected_preset_id": "Omni_Drama_Clone"}
        )
        assert forced["active_gpu_server"] == "voicevox_gpu"
        assert forced["engine_mode"] == "voicevox"
        assert not str(forced["selected_preset_id"]).startswith("Omni_")

        # 2. Kênh Mexico khóa cứng OmniVoice CUDA
        sw_mx = c.post("/api/studio/switch-channel", json={"channel_key": "padre_mx"})
        assert sw_mx.status_code == 200
        assert sw_mx.json()["voice_engine"] == "omnivoice_gpu"

        mx_st = c.get("/api/voice-engine/status", headers={"X-Studio-Channel": "padre_mx"})
        assert mx_st.status_code == 200
        assert mx_st.json()["config"]["active_gpu_server"] == "omnivoice_gpu"
    finally:
        if vv_cfg_bak is not None:
            vv_cfg_path.write_bytes(vv_cfg_bak)


def test_signed_ota_verification_protection_delegation_and_api(isolated_render_env, monkeypatch):
    import base64
    import hashlib
    import json
    import pytest
    from pathlib import Path
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    app, c, tmp_path = isolated_render_env
    from shared import shared_ota
    from channels.nhat_drama.backend import updater_service as jp_upd
    from channels.padre_mx.backend import logger_service as mx_upd

    # Cả 2 module ủy quyền đều phải resolve về root & repo STUDIO_RENDER_TONG_HOP
    assert jp_upd.get_local_version_info(ROOT_DIR)["repo"] == "phamngocthu661-lang/studio-render-tong-hop"
    assert mx_upd.get_local_version_info(ROOT_DIR / "channels" / "padre_mx")["repo"] == "phamngocthu661-lang/studio-render-tong-hop"

    priv = Ed25519PrivateKey.generate()
    pub_b64 = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    monkeypatch.setattr(shared_ota, "OTA_PUBLIC_KEY_B64", pub_b64)

    pkg = tmp_path / "render_pkg"
    dst = tmp_path / "render_dst"
    for p, txt in (
        ("version.json", json.dumps({"version": "V3.1.3-UNIFIED", "build_number": 313, "app": "STUDIO_RENDER_TONG_HOP", "repo": "phamngocthu661-lang/studio-render-tong-hop"})),
        ("backend/server.py", "# new render host\n"),
        ("shared/shared_ota.py", "# new shared ota\n"),
        ("channels/nhat_drama/backend/renderer.py", "# new jp renderer\n"),
        ("channels/padre_mx/backend/renderer.py", "# new mx renderer\n"),
    ):
        fp = pkg / p
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(txt, encoding="utf-8")

    for p, txt in (
        ("channels/nhat_drama/pretrained_models/model.onnx", "HEAVY_MODEL"),
        ("channels/padre_mx/Kho_Green/bg.mp4", "GREEN_BG"),
        ("channels/padre_mx/config/config.json", '{"port": 8899}'),
        ("channels/nhat_drama/voice_engine_config.json", '{"selected_preset_id": "JP1"}'),
        ("channels/padre_mx/backend/dead_helper.py", "# obsolete"),
    ):
        dp = dst / p
        dp.parent.mkdir(parents=True, exist_ok=True)
        dp.write_text(txt, encoding="utf-8")

    files_meta = {}
    for f in pkg.rglob("*"):
        if f.is_file():
            raw = f.read_bytes()
            files_meta[f.relative_to(pkg).as_posix()] = {
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }

    manifest = {
        "format": 1,
        "manifest_version": 1,
        "algorithm": "Ed25519",
        "app": "STUDIO_RENDER_TONG_HOP",
        "repo": "phamngocthu661-lang/studio-render-tong-hop",
        "version": "V3.1.3-UNIFIED",
        "build_number": 313,
        "files": files_meta,
    }
    m_bytes = shared_ota.canonical_manifest_bytes(manifest)
    (pkg / shared_ota.MANIFEST_FILENAME).write_bytes(m_bytes)
    (pkg / shared_ota.SIGNATURE_FILENAME).write_bytes(base64.b64encode(priv.sign(m_bytes)))

    verified = shared_ota.verify_update_package(pkg, expected_repo="phamngocthu661-lang/studio-render-tong-hop")
    plan = shared_ota.build_install_plan(pkg, dst, verified)
    res = shared_ota.apply_install_plan(plan, dst)
    assert res["copied"] >= 5
    assert res["deleted"] == 1
    assert (dst / "channels" / "nhat_drama" / "pretrained_models" / "model.onnx").exists()
    assert (dst / "channels" / "padre_mx" / "Kho_Green" / "bg.mp4").exists()
    assert (dst / "channels" / "padre_mx" / "config" / "config.json").exists()
    assert not (dst / "channels" / "padre_mx" / "backend" / "dead_helper.py").exists()

    # Sửa chữ ký -> phải bị từ chối
    (pkg / shared_ota.SIGNATURE_FILENAME).write_text("AAAA", encoding="ascii")
    with pytest.raises(shared_ota.UpdateVerificationError):
        shared_ota.verify_update_package(pkg, expected_repo="phamngocthu661-lang/studio-render-tong-hop")

    # API /api/update/status & /api/update/check trên host
    monkeypatch.setattr(shared_ota, "_fetch_remote_version_json", lambda repo, branch="main": {
        "version": "V3.1.9-UNIFIED",
        "build_number": 319,
        "changelog": "Render sync test",
    })
    assert c.get("/").status_code == 200
    st = c.get("/api/update/status")
    assert st.status_code == 200
    assert str(st.json()["version"]).startswith("V3.") and int(st.json()["build_number"]) >= 312
    chk = c.get("/api/update/check?force=true")
    assert chk.status_code == 200
    assert chk.json()["update_available"] is True
    assert chk.json()["repo"] == "phamngocthu661-lang/studio-render-tong-hop"

    # Đảm bảo /api/app/window-closed không tự giết server trong Unified Host khi cửa sổ desktop UI chính đang mở
    monkeypatch.setattr("shared.shared_ota.is_chromium_ui_window_alive", lambda port=8899, ui_profile_hint="": True)
    assert c.post("/api/app/window-closed", headers={"X-Studio-Channel": "nhat_drama"}).status_code == 200
    assert c.post("/api/app/window-closed", headers={"X-Studio-Channel": "padre_mx"}).status_code == 200


def test_stock_cloud_check_before_download_and_sync_on_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import importlib
    import requests
    from shared import shared_stock_links as ssl_mod

    # 1. Kiểm tra chuẩn hóa URL & bảo vệ chống cụt /watch
    assert ssl_mod.normalize_stock_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s") == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert ssl_mod.normalize_stock_url("https://youtu.be/dQw4w9WgXcQ?si=abc") == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert ssl_mod.is_polluted_watch_url("https://www.youtube.com/watch") is True
    assert ssl_mod.is_polluted_watch_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ") is False
    assert ssl_mod.extract_stock_id_from_url("https://www.pexels.com/video/forest-9988776/") == "PX_9988776"
    assert ssl_mod.extract_stock_id_from_url("https://pixabay.com/videos/id-6655443/") == "PB_6655443"

    # Không bao giờ nhầm URL watch mới khi danh sách cũ có YouTube ID khác
    used_sample = {"AAAAAAAAAAA": {"id": "AAAAAAAAAAA", "url": "https://www.youtube.com/watch?v=AAAAAAAAAAA"}}
    assert ssl_mod.check_id_or_url_used("BBBBBBBBBBB", "https://www.youtube.com/watch?v=BBBBBBBBBBB", used_sample) is False
    assert ssl_mod.check_id_or_url_used("AAAAAAAAAAA", "https://youtu.be/AAAAAAAAAAA", used_sample) is True

    # 2. Kênh Nhật Drama: mock Cloud Note Rentry hoàn toàn trên bộ nhớ
    jp_mod = importlib.import_module("channels.nhat_drama.backend.stock_manager")
    jp_root = tmp_path / "jp_stock_root"
    (jp_root / "STOOK").mkdir(parents=True, exist_ok=True)
    jp_cloud_store = {
        "raw": (
            "| `CLOUDJP0001` | https://www.youtube.com/watch?v=CLOUDJP0001 | Cloud JP Old | 2026-12-01 10:00:00 |\n"
            "| `PX_990011` | https://videos.pexels.com/video-files/990011/990011-hd_1280_720_30fps.mp4 | Pexels Cloud | 2026-12-01 10:00:00 |\n"
        ),
        "posts": [],
    }

    class _FakeResp:
        def __init__(self, status_code=200, text="", json_data=None):
            self.status_code = status_code
            self.text = text
            self._json = json_data

        def json(self):
            return self._json

    class _FakeSession:
        def __init__(self):
            self.headers = {}
            self.cookies = {"csrftoken": "fake-csrf"}

        def get(self, url, timeout=5, **kwargs):
            return _FakeResp(200, "<html></html>")

        def post(self, url, data=None, timeout=6, **kwargs):
            jp_cloud_store["raw"] = (data or {}).get("text", jp_cloud_store["raw"])
            jp_cloud_store["posts"].append({"url": url, "text": jp_cloud_store["raw"]})
            return _FakeResp(200, '{"status": "200"}')

    def _fake_req_get(url, **kwargs):
        if "rentry.co/nhat-drama-stock-9f8a7b6c/raw" in url:
            return _FakeResp(200, jp_cloud_store["raw"])
        if "rentry.co/nhat-drama-stock-9f8a7b6c" in url:
            return _FakeResp(200, jp_cloud_store["raw"])
        return _FakeResp(404, "")

    def _fake_req_post(url, **kwargs):
        return _FakeResp(200, "OK")

    monkeypatch.setattr(jp_mod, "check_internet_connection", lambda timeout=2.5: True)
    monkeypatch.setattr(requests, "get", _fake_req_get)
    monkeypatch.setattr(requests, "post", _fake_req_post)
    monkeypatch.setattr(requests, "Session", _FakeSession)

    jp_sm = jp_mod.StockManager(root_dir=jp_root)

    # Giả sử chuẩn bị tải 1 link YouTube đã tồn tại trên Cloud Note -> Phải kéo Cloud & CHẶN trước khi gọi yt_dlp
    import yt_dlp
    monkeypatch.setattr(yt_dlp, "YoutubeDL", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Không được gọi yt-dlp khi link đã có trên Cloud Note!")))

    blk_jp = jp_sm.download_youtube_and_slice("https://www.youtube.com/watch?v=CLOUDJP0001")
    assert blk_jp["success"] is False and blk_jp.get("already_exists") is True
    assert jp_sm.is_yt_id_used("PX_990011") is True
    assert jp_sm.is_yt_id_used(None, "https://videos.pexels.com/video-files/990011/990011-hd_1280_720_30fps.mp4?token=xyz") is True

    # Kiểm tra search_unused_pexels_pixabay_clips kéo Cloud Note trước và lọc bỏ PX_990011 có trên Cloud
    monkeypatch.setattr(jp_sm, "get_pexels_pixabay_keys", lambda: {"pexels_api_key": "pxk", "pixabay_api_key": ""})
    def _fake_px_search(url, params=None, headers=None, timeout=8, **kwargs):
        if "api.pexels.com/videos/search" in url:
            return _FakeResp(200, json_data={
                "videos": [
                    {
                        "id": 990011,
                        "duration": 15,
                        "video_files": [{"link": "https://videos.pexels.com/video-files/990011/990011-hd_1280_720_30fps.mp4", "width": 1280, "height": 720, "file_type": "video/mp4"}],
                    },
                    {
                        "id": 990022,
                        "duration": 18,
                        "video_files": [{"link": "https://videos.pexels.com/video-files/990022/990022-hd_1280_720_30fps.mp4", "width": 1280, "height": 720, "file_type": "video/mp4"}],
                    },
                ]
            })
        return _fake_req_get(url, **kwargs)
    monkeypatch.setattr(requests, "get", _fake_px_search)
    px_cands = jp_sm.search_unused_pexels_pixabay_clips(count_needed=4, sync_cloud_first=True)
    px_cand_ids = {c["id"] for c in px_cands}
    assert "PX_990011" not in px_cand_ids and "PX_990022" in px_cand_ids

    # Khi render dùng 1 file stock -> mark_as_used phải ghi link nguồn & đồng bộ NGAY lên Cloud Note (gộp chứ không xóa Cloud cũ)
    jp_vid_dir = jp_sm.stook_dir / "YT_USEDJP00002"
    jp_vid_dir.mkdir(parents=True, exist_ok=True)
    jp_vid_file = jp_vid_dir / "stock_USEDJP00002_part01.mp4"
    jp_vid_file.write_bytes(b"0" * 150_000)
    monkeypatch.setattr(jp_mod, "get_video_duration", lambda fp: 600.0)
    jp_sm.scan_and_update_inventory()
    inv_jp = jp_sm.load_inventory()
    first_jp_id = next(iter(inv_jp["items"].keys()))
    assert jp_sm.mark_as_used(first_jp_id, "JP_PROJ_REAL") >= 1
    assert "CLOUDJP0001" in jp_cloud_store["raw"]
    assert "USEDJP00002" in jp_cloud_store["raw"]
    assert len(jp_cloud_store["posts"]) >= 1

    # 3. Kênh Mexico Ông Già: mock Rentry HTTP + cô lập config/used links hoàn toàn
    mx_mod = importlib.import_module("channels.padre_mx.backend.stock_manager")
    monkeypatch.setattr(mx_mod, "GLOBAL_USED_LINKS_FILE", str(tmp_path / "mx_global_used.json"))
    monkeypatch.setattr(mx_mod, "STOOK_CONFIG_FILE", str(tmp_path / "mx_stook_cfg.json"))

    mx_stook = tmp_path / "mx_STOOK"
    mx_stook.mkdir(parents=True, exist_ok=True)
    mx_cloud_state = {
        "raw": "| 1 | `CLOUDMX0001` | 2026-12-01 09:00:00 | Old Cloud MX | https://www.youtube.com/watch?v=CLOUDMX0001 |\n",
        "pushes": [],
        "fail_rentry_get": False,
    }

    mx_sm = mx_mod.StockManager(stook_dir=str(mx_stook))
    monkeypatch.setattr(mx_sm, "_probe_video_duration", lambda fp: 600.0)

    def _mx_pull(slug, _orig=mx_sm._pull_from_rentry_detailed):
        if mx_cloud_state["fail_rentry_get"]:
            return ({"KV_ONLY_001": {"id": "KV_ONLY_001", "url": "https://www.youtube.com/watch?v=KV_ONLY_001", "title": "KV", "downloaded_at": "2026-12-01"}}, False)
        pulled = {}
        for ln in mx_cloud_state["raw"].splitlines():
            if "`" in ln:
                parts = [p.strip() for p in ln.strip("|").split("|")]
                if len(parts) >= 5:
                    vid = parts[1].strip("`").strip()
                    pulled[vid] = {"id": vid, "downloaded_at": parts[2], "title": parts[3], "url": parts[4]}
        return pulled, True

    def _mx_push(slug, edit_code, markdown_text, used_ids=None):
        mx_cloud_state["raw"] = markdown_text
        mx_cloud_state["pushes"].append({"slug": slug, "count": len(used_ids or {}), "text": markdown_text})
        return True

    monkeypatch.setattr(mx_sm, "_pull_from_rentry_detailed", _mx_pull)
    monkeypatch.setattr(mx_sm, "_push_to_rentry", _mx_push)
    monkeypatch.setattr(mx_sm, "_run_ytdlp_with_Workarounds", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Không được probe yt-dlp khi Cloud Note đã có link!")))

    # Tải link đã có trên Cloud Note MX -> PHẢI kéo Cloud & chặn trước khi gọi yt-dlp!
    blk_mx = mx_sm.download_youtube_and_slice("https://youtu.be/CLOUDMX0001")
    assert blk_mx["success"] is False and blk_mx.get("already_exists") is True
    assert mx_sm.is_yt_id_used("CLOUDMX0001", "https://www.youtube.com/watch?v=CLOUDMX0001") is True

    # Ghi 1 link mới bằng record_used_yt_link -> PHẢI gộp CLOUDMX0001 vào rồi mới đẩy (tuyệt đối KHÔNG xóa mất CLOUDMX0001!)
    mx_sm.record_used_yt_link("NEWMX000002", "https://www.youtube.com/watch?v=NEWMX000002", title="New MX Stock")
    assert "CLOUDMX0001" in mx_cloud_state["raw"]
    assert "NEWMX000002" in mx_cloud_state["raw"]

    # Khi Rentry GET bị lỗi tạm thời (chỉ đọc được KV fallback, rentry_reachable=False) -> KHÔNG được ghi đè xóa mất link trên Rentry!
    before_raw = mx_cloud_state["raw"]
    before_pushes = len(mx_cloud_state["pushes"])
    mx_cloud_state["fail_rentry_get"] = True
    mx_sm.record_used_yt_link("LOCALONLY99", "https://www.youtube.com/watch?v=LOCALONLY99", title="Offline Rentry Test")
    assert mx_cloud_state["raw"] == before_raw
    assert len(mx_cloud_state["pushes"]) == before_pushes
    mx_cloud_state["fail_rentry_get"] = False

    # Khi render dùng file stock trên Mexico -> mark_as_used phải tự trích ID & đồng bộ gộp mọi link pending lên Rentry!
    mx_used_file = mx_stook / "stock_USEDMX00003_part01.mp4"
    mx_used_file.write_bytes(b"0" * 2_000_000)
    mx_sm.scan_and_sync()
    mx_sm.mark_as_used(mx_used_file.name, "MX_PROJ_TEST")
    assert "CLOUDMX0001" in mx_cloud_state["raw"]
    assert "NEWMX000002" in mx_cloud_state["raw"]
    assert "LOCALONLY99" in mx_cloud_state["raw"]
    assert "USEDMX00003" in mx_cloud_state["raw"]

    # Khi Cloud Note MX chứa PX_888999 từ máy khác -> download_pexels_pixabay_stock_reel phải kéo Cloud & chặn trước khi tải!
    mx_cloud_state["raw"] += "| 99 | `PX_888999` | 2026-12-01 10:00:00 | Pexels Cloud MX | https://videos.pexels.com/video-files/888999/888999.mp4 |\n"
    monkeypatch.setattr(mx_sm, "_search_pexels_videos", lambda q, per_page=35, page=1: [
        {"id": "PX_888999", "source": "Pexels", "duration": 20.0, "download_url": "https://videos.pexels.com/video-files/888999/888999.mp4?token=1", "page_url": "https://www.pexels.com/video/888999/", "title": "Dup PX"}
    ])
    monkeypatch.setattr(mx_sm, "_search_pixabay_videos", lambda q, per_page=35, page=1: [])
    monkeypatch.setattr(mx_sm, "_search_pixabay_web_fallback", lambda q, page=1: [])
    px_blk = mx_sm.download_pexels_pixabay_stock_reel(query="nature", target_minutes=1)
    assert px_blk["success"] is False
    assert mx_sm.is_yt_id_used("PX_888999", "https://videos.pexels.com/video-files/888999/888999.mp4?token=999") is True
