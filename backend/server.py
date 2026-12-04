r"""
FastAPI Gateway & Channel Dispatcher cho D:\STUDIO_RENDER_TONG_HOP (cổng mặc định 8899).
Hợp nhất 2 Pipeline Render GPU tách biệt hoàn toàn:
- Kênh 1 ('nhat_drama'): Engine nguyên bản TOOL_NHAT_DRAMA (VOICEVOX DirectML + OmniVoice Nhật, sao/drawbox/watermark + .srt).
- Kênh 2 ('padre_mx'): Engine nguyên bản Mexico ông già (OmniVoice es-MX + FFmpeg 4 lớp + DeepLabV3 9:16 + Karaoke .ASS + xuất 5 file sạch).
- Dùng chung 1 Hệ Thống Khóa Bảo Mật Key (shared/shared_license.py) với D:\STUDIO_VIET_KICH_BAN.
"""

import hmac
import json
import os
import re
import secrets
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT_DIR_DEFAULT = Path(__file__).resolve().parent.parent
if str(ROOT_DIR_DEFAULT) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR_DEFAULT))

os.environ["STUDIO_UNIFIED_HOST"] = "1"

from shared.shared_license import UnifiedLicenseManager, get_channel_metadata, normalize_channel_key
from shared.shared_ota import (
    apply_github_update as ota_apply_github_update,
    check_for_github_update as ota_check_for_github_update,
    get_local_version_info as ota_get_local_version_info,
)
from channels.nhat_drama.backend.server import create_app as create_jp_app
from channels.padre_mx.backend.server import create_app as create_mx_app

_LOOPBACK_HOSTNAMES = {"127.0.0.1", "localhost", "[::1]"}
_UNSAFE_HTTP_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_UI_COOKIE_PATHS = {
    "/",
    "/index.html",
    "/static/",
    "/static/index.html",
    "/ui/nhat_drama/index.html",
    "/ui/nhat_drama/",
    "/ui/padre_mx/index.html",
    "/ui/padre_mx/",
}

_PUBLIC_GET_PASSTHROUGH = {
    "/api/config",
    "/api/hardware",
    "/api/update/status",
}
_PUBLIC_POST_PASSTHROUGH = {
    "/api/app/heartbeat-alive",
    "/api/app/window-closed",
}
_GPU_HEAVY_POST_PREFIXES = (
    "/api/start",
    "/api/start-batch",
    "/api/adas/render-only",
    "/api/voice-engine/preview",
    "/api/voice-engine/switch-server",
)


def _load_or_create_token(base_dir: Path) -> str:
    token_path = base_dir / "config" / ".local_api_token"
    try:
        saved = token_path.read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9a-f]{64}", saved):
            return saved
    except OSError:
        pass
    token = secrets.token_hex(32)
    try:
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(token, encoding="ascii")
    except OSError:
        pass
    return token


class UnifiedLocalRequestGuard:
    """Bảo vệ toàn bộ Host & 2 Sub-App Render chỉ cho phép truy cập nội bộ có Cookie phiên hợp lệ."""

    def __init__(self, app: Any, token: str):
        self.app = app
        self.token = token
        self.state = getattr(app, "state", None)

    @staticmethod
    def _hostname_and_port(host: str) -> tuple[str, str]:
        match = re.fullmatch(r"(\[[^\]]+\]|[^:]+)(?::(\d+))?", host.strip().lower())
        return (match.group(1), match.group(2) or "80") if match else ("", "")

    def _has_valid_session(self, headers: Dict[str, str], cookie_name: str) -> bool:
        for part in headers.get("cookie", "").split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name == cookie_name:
                return hmac.compare_digest(value.encode(), self.token.encode())
        return False

    def _deny_reason(self, scope: Dict[str, Any], headers: Dict[str, str]) -> str:
        host = headers.get("host", "")
        hostname, port = self._hostname_and_port(host)
        if hostname not in _LOOPBACK_HOSTNAMES:
            return "host"
        origin = headers.get("origin")
        if origin is not None and origin.lower() != f"http://{host.lower()}":
            return "origin"
        path = scope.get("path", "")
        is_api = path == "/api" or path.startswith("/api/")
        fetch_site = headers.get("sec-fetch-site", "").lower()
        fetch_mode = headers.get("sec-fetch-mode", "").lower()
        if fetch_site in ("cross-site", "same-site") and (
            scope["type"] == "websocket" or is_api or fetch_mode != "navigate"
        ):
            return "fetch-site"
        if (
            scope["type"] == "http"
            and is_api
            and scope.get("method", "").upper() in _UNSAFE_HTTP_METHODS
            and not self._has_valid_session(headers, f"studio_session_{port}")
        ):
            return "session"
        return ""

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        reason = self._deny_reason(scope, headers)
        if reason:
            if scope["type"] == "websocket":
                await receive()
                await send({"type": "websocket.close", "code": 1008})
                return
            body = json.dumps(
                {"detail": "Yêu cầu bị chặn bởi LocalRequestGuard.", "code": f"LOCAL_GUARD_{reason.upper()}"},
                ensure_ascii=False,
            ).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return

        path = scope.get("path", "")
        should_set = (
            scope["type"] == "http"
            and scope.get("method") in ("GET", "HEAD")
            and path in _UI_COOKIE_PATHS
        )
        if not should_set:
            await self.app(scope, receive, send)
            return

        _, port = self._hostname_and_port(headers.get("host", ""))
        cookie = f"studio_session_{port}={self.token}; Path=/; HttpOnly; SameSite=Strict"

        async def send_with_cookie(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = [*message.get("headers", []), (b"set-cookie", cookie.encode("ascii"))]
            await send(message)

        await self.app(scope, receive, send_with_cookie)


def _find_pipeline_for_app(sub_app: Any):
    if getattr(sub_app.state, "pipeline", None) is not None:
        return sub_app.state.pipeline
    for route in getattr(sub_app, "routes", []):
        ep = getattr(route, "endpoint", None)
        if ep and getattr(ep, "__closure__", None):
            for cell in ep.__closure__:
                val = cell.cell_contents
                if hasattr(val, "start_batch_production_async") and hasattr(val, "voice_service"):
                    return val
    return None


def create_app(root_dir: Optional[Path] = None):
    base_dir = Path(root_dir).resolve() if root_dir else ROOT_DIR_DEFAULT
    frontend_dir = base_dir / "frontend"
    cfg_path = base_dir / "config.json"

    def _load_host_cfg() -> Dict[str, Any]:
        if cfg_path.exists():
            try:
                d = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                if isinstance(d, dict):
                    return d
            except Exception:
                pass
        return {"app": "STUDIO_RENDER_TONG_HOP", "default_port": 8899, "active_channel_key": "nhat_drama"}

    def _save_host_cfg(updates: Dict[str, Any]) -> Dict[str, Any]:
        cur = _load_host_cfg()
        cur.update(updates)
        tmp = cfg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, cfg_path)
        return cur

    cfg0 = _load_host_cfg()
    active_ck0 = normalize_channel_key(cfg0.get("active_channel_key"), default="nhat_drama")
    host_state: Dict[str, Any] = {"active_channel": active_ck0}
    gpu_switch_lock = threading.Lock()

    license_mgr = UnifiedLicenseManager(base_dir, app_role="render")

    # Tránh 2 channel cùng nạp model GPU đè nhau ngay lúc boot
    prev_skip_gpu = os.environ.get("STUDIO_SKIP_GPU_BOOT")
    os.environ["STUDIO_SKIP_GPU_BOOT"] = "1"
    try:
        jp_root = base_dir / "channels" / "nhat_drama"
        mx_root = base_dir / "channels" / "padre_mx"
        jp_app = create_jp_app(jp_root)
        mx_app = create_mx_app(mx_root)
    finally:
        if prev_skip_gpu is None:
            os.environ.pop("STUDIO_SKIP_GPU_BOOT", None)
        else:
            os.environ["STUDIO_SKIP_GPU_BOOT"] = prev_skip_gpu

    jp_pipeline = _find_pipeline_for_app(jp_app)
    mx_pipeline = _find_pipeline_for_app(mx_app)

    def _release_other_gpu(target_ck: str) -> None:
        with gpu_switch_lock:
            if target_ck == "padre_mx" and jp_pipeline is not None:
                try:
                    if hasattr(jp_pipeline, "voicevox_service"):
                        jp_pipeline.voicevox_service.stop_all_workers()
                except Exception:
                    pass
                try:
                    vs = getattr(jp_pipeline, "voice_service", None)
                    if vs and hasattr(vs, "unload_engine"):
                        vs.unload_engine()
                    elif vs and getattr(vs, "model", None) is not None:
                        vs.model = None
                except Exception:
                    pass
            elif target_ck == "nhat_drama" and mx_pipeline is not None:
                try:
                    vs = getattr(mx_pipeline, "voice_service", None)
                    if vs and hasattr(vs, "unload_engine"):
                        vs.unload_engine()
                    elif vs and getattr(vs, "model", None) is not None:
                        vs.model = None
                except Exception:
                    pass

    def _switch_gpu_voice_engine(target_ck: str) -> None:
        _release_other_gpu(target_ck)
        if os.environ.get("STUDIO_SKIP_GPU_BOOT") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
            return
        with gpu_switch_lock:
            if target_ck == "nhat_drama" and jp_pipeline is not None:
                try:
                    jp_pipeline.activate_gpu_voice_server("voicevox_gpu")
                except Exception:
                    pass
            elif target_ck == "padre_mx" and mx_pipeline is not None:
                try:
                    mx_pipeline.activate_gpu_voice_server("omnivoice_gpu")
                except Exception:
                    pass

    def _other_pipeline_busy(target_ck: str) -> bool:
        other = mx_pipeline if target_ck == "nhat_drama" else jp_pipeline
        return bool(other is not None and getattr(other, "is_running", False))

    # Host FastAPI app xử lý shell UI, chuyển kênh và License dùng chung
    host_app = FastAPI(title="STUDIO RENDER GPU TỔNG HỢP — NHẬT & MEXICO", version="3.0.0")

    @host_app.on_event("startup")
    async def _on_host_startup():
        for sub_app in (jp_app, mx_app):
            try:
                await sub_app.router.startup()
            except Exception:
                pass
        if not prev_skip_gpu:
            threading.Thread(
                target=_switch_gpu_voice_engine,
                args=(host_state["active_channel"],),
                daemon=True,
            ).start()

    @host_app.on_event("shutdown")
    async def _on_host_shutdown():
        for sub_app in (jp_app, mx_app):
            try:
                await sub_app.router.shutdown()
            except Exception:
                pass

    class ActivateLicenseRequest(BaseModel):
        license_key: str

    class SwitchChannelRequest(BaseModel):
        channel_key: str

    @host_app.get("/")
    @host_app.get("/index.html")
    def serve_host_index():
        idx = frontend_dir / "index.html"
        if idx.exists():
            return FileResponse(str(idx), headers={"Cache-Control": "no-store"})
        return {"ok": True, "app": "STUDIO_RENDER_TONG_HOP", "active_channel": host_state["active_channel"]}

    @host_app.get("/api/health")
    def api_health():
        lic = license_mgr.get_license_status(check_online_time=False)
        return {
            "ok": True,
            "status": "ok",
            "app": "STUDIO_RENDER_TONG_HOP",
            "app_role": "render",
            "active_channel": host_state["active_channel"],
            "channels": {
                "nhat_drama": {"running": bool(jp_pipeline and getattr(jp_pipeline, "is_running", False))},
                "padre_mx": {"running": bool(mx_pipeline and getattr(mx_pipeline, "is_running", False))},
            },
            "license": lic,
        }

    @host_app.get("/api/studio/state")
    def api_studio_state():
        lic = license_mgr.get_license_status(check_online_time=False)
        ck = host_state["active_channel"]
        return {
            "ok": True,
            "app": "STUDIO_RENDER_TONG_HOP",
            "active_channel": ck,
            "channel_meta": get_channel_metadata(ck),
            "channels": {
                "nhat_drama": {
                    "label": "🇯🇵 Key Nhật Drama (VOICEVOX DirectML)",
                    "voice_engine": "voicevox_gpu",
                    "unlocked": "nhat_drama" in (lic.get("unlocked_channels") or []),
                    "running": bool(jp_pipeline and getattr(jp_pipeline, "is_running", False)),
                },
                "padre_mx": {
                    "label": "🇲🇽 Key Ông Già Mexico (OmniVoice CUDA + Nền Xanh 9:16)",
                    "voice_engine": "omnivoice_gpu",
                    "unlocked": "padre_mx" in (lic.get("unlocked_channels") or []),
                    "running": bool(mx_pipeline and getattr(mx_pipeline, "is_running", False)),
                },
            },
            "license": lic,
        }

    @host_app.post("/api/studio/switch-channel")
    def api_studio_switch_channel(req: SwitchChannelRequest):
        ck = normalize_channel_key(req.channel_key, default="nhat_drama")
        if ck not in ("nhat_drama", "padre_mx"):
            raise HTTPException(status_code=400, detail=f"Kênh không hợp lệ: {req.channel_key}")
        host_state["active_channel"] = ck
        _save_host_cfg({"active_channel_key": ck})
        if not _other_pipeline_busy(ck):
            threading.Thread(target=_switch_gpu_voice_engine, args=(ck,), daemon=True).start()
        lic = license_mgr.get_license_status(check_online_time=False)
        return {
            "ok": True,
            "active_channel": ck,
            "voice_engine": "voicevox_gpu" if ck == "nhat_drama" else "omnivoice_gpu",
            "channel_meta": get_channel_metadata(ck),
            "unlocked": ck in (lic.get("unlocked_channels") or []),
            "license": lic,
        }

    @host_app.get("/api/license/status")
    def api_license_status():
        return license_mgr.get_license_status(check_online_time=False)

    @host_app.post("/api/license/activate")
    def api_license_activate(req: ActivateLicenseRequest):
        res = license_mgr.activate_license(req.license_key)
        if not res.get("valid"):
            raise HTTPException(status_code=400, detail=res.get("message", "Key không hợp lệ!"))
        return res

    @host_app.post("/api/license/switch-key")
    def api_license_switch_key(req: SwitchChannelRequest):
        res = license_mgr.set_active_channel_key(req.channel_key)
        return {"success": True, **res}

    @host_app.get("/api/update/status")
    def api_host_update_status():
        return ota_get_local_version_info(base_dir)

    @host_app.get("/api/update/check")
    def api_host_update_check(force: bool = False):
        return ota_check_for_github_update(base_dir, force_refresh=bool(force))

    @host_app.post("/api/update/apply")
    def api_host_update_apply(restart: bool = True):
        def _stop_both():
            for p_obj in (jp_pipeline, mx_pipeline):
                if p_obj is not None and hasattr(p_obj, "stop"):
                    try:
                        p_obj.stop()
                    except Exception:
                        pass

        return ota_apply_github_update(
            base_dir,
            pipeline=jp_pipeline or mx_pipeline,
            restart_app=bool(restart),
            on_stop_tasks=_stop_both,
        )

    if (frontend_dir / "ui").exists():
        host_app.mount("/ui", StaticFiles(directory=str(frontend_dir / "ui"), html=True), name="channel_uis")
    if frontend_dir.exists():
        host_app.mount("/static", StaticFiles(directory=str(frontend_dir), html=True), name="host_static")

    _HOST_EXACT_PATHS = {
        "/",
        "/index.html",
        "/api/health",
        "/api/studio/state",
        "/api/studio/switch-channel",
        "/api/license/status",
        "/api/license/activate",
        "/api/license/switch-key",
        "/api/update/status",
        "/api/update/check",
        "/api/update/apply",
    }
    _HOST_PREFIXES = ("/static/", "/ui/")

    def _resolve_channel_from_scope(scope: Dict[str, Any]) -> str:
        qs = urllib.parse.parse_qs(scope.get("query_string", b"").decode("latin-1"))
        if "channel" in qs and qs["channel"]:
            return normalize_channel_key(qs["channel"][0], default=host_state["active_channel"])
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        x_ch = headers.get("x-studio-channel")
        if x_ch:
            return normalize_channel_key(x_ch, default=host_state["active_channel"])
        ref = headers.get("referer", "")
        if "/ui/padre_mx/" in ref or "channel=padre_mx" in ref:
            return "padre_mx"
        if "/ui/nhat_drama/" in ref or "channel=nhat_drama" in ref:
            return "nhat_drama"
        return host_state["active_channel"]

    async def _send_json_error(send, status: int, detail: str):
        body = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        })
        await send({"type": "http.response.body", "body": body})

    class UnifiedRenderDispatcher:
        def __init__(self):
            self.state = host_app.state
            self.state.base_dir = base_dir
            self.state.host_state = host_state
            self.state.license_mgr = license_mgr
            self.state.jp_app = jp_app
            self.state.mx_app = mx_app
            self.state.jp_pipeline = jp_pipeline
            self.state.mx_pipeline = mx_pipeline

        async def __call__(self, scope, receive, send):
            if scope["type"] == "lifespan":
                await host_app(scope, receive, send)
                return

            path = scope.get("path", "")
            if path in _HOST_EXACT_PATHS or any(path.startswith(p) for p in _HOST_PREFIXES):
                await host_app(scope, receive, send)
                return

            ck = _resolve_channel_from_scope(scope)
            if scope["type"] == "websocket":
                ok, _, _ = license_mgr.verify_channel_access(ck)
                if not ok:
                    await receive()
                    await send({"type": "websocket.close", "code": 1008})
                    return

            method = scope.get("method", "GET").upper()
            if scope["type"] == "http" and (path == "/api" or path.startswith("/api/")):
                is_public = (
                    (method == "GET" and path in _PUBLIC_GET_PASSTHROUGH)
                    or (method == "POST" and path in _PUBLIC_POST_PASSTHROUGH)
                )
                if not is_public:
                    ok, msg, _ = license_mgr.verify_channel_access(ck)
                    if not ok:
                        await _send_json_error(send, 403, msg)
                        return
            if scope["type"] == "http" and method == "POST":
                if any(path.startswith(p) for p in _GPU_HEAVY_POST_PREFIXES):
                    if _other_pipeline_busy(ck):
                        other_lbl = "🇯🇵 Nhật Drama" if ck == "padre_mx" else "🇲🇽 Ông Già Mexico"
                        await _send_json_error(
                            send,
                            409,
                            f"⚠️ Kênh [{other_lbl}] đang Render GPU! Vui lòng đợi hoàn tất hoặc bấm Dừng để tránh tràn VRAM.",
                        )
                        return
                    _release_other_gpu(ck)

            target_app = mx_app if ck == "padre_mx" else jp_app
            await target_app(scope, receive, send)

    dispatcher = UnifiedRenderDispatcher()
    guarded = UnifiedLocalRequestGuard(dispatcher, token=_load_or_create_token(base_dir))
    return guarded
