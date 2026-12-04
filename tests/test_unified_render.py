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
