import sys

sys.modules["channels.padre_mx.backend.license_manager"] = sys.modules[__name__]
sys.modules["channels.padre_mx.backend.updater_service"] = sys.modules[__name__]
# -*- coding: utf-8 -*-
"""
HỆ THỐNG GHI LOG & CHẨN ĐOÁN LỖI TOÀN DIỆN (SYSTEM LOGGER & DIAGNOSTICS)
========================================================================
Ghi nhận toàn bộ hoạt động và lỗi của:
1. Khởi động Server (main.py / FastAPI / Uvicorn) -> logs/server_startup.log
2. Toàn bộ tiến trình chạy Đa luồng Kịch bản, Chrome CDP, Voice AI, Stock, FFmpeg Render -> logs/system_runtime.log
3. Riêng các lỗi / nguyên nhân bị dừng -> logs/error_diagnostic.log
4. Cung cấp bộ đệm Ring-Buffer trong RAM để hiển thị thời gian thực trên giao diện Web/Desktop.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if ROOT_DIR.name.lower() == "app":
    ROOT_DIR = ROOT_DIR.parent
elif not (ROOT_DIR / "bin").exists() and (ROOT_DIR.parent / "bin").exists():
    ROOT_DIR = ROOT_DIR.parent

LOGS_DIR = ROOT_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)

RUNTIME_LOG_FILE = LOGS_DIR / "system_runtime.log"
ERROR_LOG_FILE = LOGS_DIR / "error_diagnostic.log"
STARTUP_LOG_FILE = LOGS_DIR / "server_startup.log"


class SystemLogger:
    _instance = None
    _lock = threading.Lock()

    def __init__(self):
        self.entries: List[Dict[str, Any]] = []
        self.max_entries = 600
        self.file_lock = threading.Lock()
        self.subscribers: List[Callable[[Dict[str, Any]], None]] = []
        self._load_recent_logs_from_disk()

    def subscribe(self, cb: Callable[[Dict[str, Any]], None]):
        if cb not in self.subscribers:
            self.subscribers.append(cb)

    @classmethod
    def get_instance(cls) -> "SystemLogger":
        with cls._lock:
            if cls._instance is None:
                cls._instance = SystemLogger()
            return cls._instance

    def _load_recent_logs_from_disk(self):
        """Khôi phục 150 dòng log gần nhất từ ổ cứng khi khởi động lại app để không mất dấu lỗi cũ."""
        if not RUNTIME_LOG_FILE.exists():
            return
        try:
            lines = RUNTIME_LOG_FILE.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()[-150:]
            for ln in lines:
                ln = ln.strip()
                if not ln:
                    continue
                level = (
                    "ERROR"
                    if "[ERROR]" in ln or "❌" in ln
                    else ("WARN" if "[WARN]" in ln or "⚠️" in ln else "INFO")
                )
                cat = "SYSTEM"
                for c_candidate in (
                    "SCRIPT",
                    "VOICE",
                    "RENDER",
                    "CHROME",
                    "SERVER",
                    "STOCK",
                ):
                    if f"[{c_candidate}]" in ln:
                        cat = c_candidate
                        break
                self.entries.append(
                    {
                        "ts": ln[1:20]
                        if ln.startswith("[20") and len(ln) > 21
                        else time.strftime("%Y-%m-%d %H:%M:%S"),
                        "timestamp": ln[1:20]
                        if ln.startswith("[20") and len(ln) > 21
                        else time.strftime("%Y-%m-%d %H:%M:%S"),
                        "level": level,
                        "category": cat,
                        "project_id": "",
                        "message": ln,
                        "detail": "",
                    }
                )
        except Exception:
            pass

    def _trim_log_file_if_huge(self, file_path: Path, max_bytes: int = 5 * 1024 * 1024):
        try:
            if file_path.exists() and file_path.stat().st_size > max_bytes:
                content = file_path.read_text(encoding="utf-8", errors="replace")
                kept = "\n".join(content.splitlines()[-2500:]) + "\n"
                file_path.write_text(kept, encoding="utf-8")
        except Exception:
            pass

    def log(
        self,
        message: str,
        level: str = "INFO",
        category: str = "SYSTEM",
        project_id: str = "",
        exc: Optional[BaseException] = None,
        detail: str = "",
    ):
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        lvl = (level or "INFO").upper()
        cat = (category or "SYSTEM").upper()
        proj_tag = f"[{project_id}] " if project_id else ""

        tb_str = ""
        if exc is not None:
            tb_str = "".join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)
            ).strip()
        if detail:
            tb_str = f"{detail}\n{tb_str}".strip() if tb_str else detail

        formatted_line = f"[{ts}] [{lvl}] [{cat}] {proj_tag}{message}"

        entry = {
            "ts": ts,
            "timestamp": ts,
            "level": lvl,
            "category": cat,
            "project_id": project_id or "",
            "message": f"{proj_tag}{message}",
            "detail": tb_str,
            "raw_line": formatted_line,
        }

        with self.file_lock:
            self.entries.append(entry)
            if len(self.entries) > self.max_entries:
                self.entries = self.entries[-self.max_entries :]

            try:
                self._trim_log_file_if_huge(RUNTIME_LOG_FILE)
                with open(RUNTIME_LOG_FILE, "a", encoding="utf-8") as f:
                    f.write(formatted_line + "\n")
                    if tb_str:
                        for tbl in tb_str.splitlines():
                            f.write(f"    | {tbl}\n")

                if lvl in ("ERROR", "CRITICAL", "WARN", "WARNING") or "❌" in message:
                    self._trim_log_file_if_huge(ERROR_LOG_FILE)
                    with open(ERROR_LOG_FILE, "a", encoding="utf-8") as ef:
                        ef.write(formatted_line + "\n")
                        if tb_str:
                            for tbl in tb_str.splitlines():
                                ef.write(f"    | {tbl}\n")
                            ef.write("-" * 72 + "\n")

                if cat == "SERVER" or cat == "STARTUP":
                    with open(STARTUP_LOG_FILE, "a", encoding="utf-8") as sf:
                        sf.write(formatted_line + "\n")
                        if tb_str:
                            sf.write(tb_str + "\n")
            except Exception:
                pass

        for cb in list(self.subscribers):
            try:
                cb({"type": "sys_log", "entry": entry})
            except Exception:
                pass

    def get_logs(
        self,
        limit: int = 200,
        level_filter: Optional[str] = None,
        category_filter: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self.file_lock:
            items = list(self.entries)

        if level_filter and level_filter.upper() != "ALL":
            lf = level_filter.upper()
            if lf == "ERROR":
                items = [
                    x
                    for x in items
                    if x["level"] in ("ERROR", "CRITICAL", "WARN", "WARNING")
                    or "❌" in x["message"]
                    or "⚠️" in x["message"]
                ]
            else:
                items = [x for x in items if x["level"] == lf]

        if category_filter and category_filter.upper() != "ALL":
            cf = category_filter.upper()
            if cf == "VIDEO":
                items = [
                    x
                    for x in items
                    if x["category"] in ("VIDEO", "VOICE", "RENDER", "STOCK")
                ]
            else:
                items = [x for x in items if x["category"] == cf]

        return items[-max(1, min(limit, 600)) :]

    def get_recent_logs(
        self,
        limit: int = 200,
        level_filter: Optional[str] = None,
        category_filter: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return self.get_logs(
            limit=limit, level_filter=level_filter, category_filter=category_filter
        )

    def clear_logs(self):
        with self.file_lock:
            self.entries.clear()
            for fp in (RUNTIME_LOG_FILE, ERROR_LOG_FILE):
                try:
                    if fp.exists():
                        fp.write_text("", encoding="utf-8")
                except Exception:
                    pass
        self.log(
            "Đã xóa trắng lịch sử nhật ký theo yêu cầu người dùng.",
            level="INFO",
            category="SYSTEM",
        )

    def clear_memory_logs(self):
        self.clear_logs()

    def get_log_file_paths(self) -> Dict[str, str]:
        return {
            "logs_dir": str(LOGS_DIR),
            "runtime_log_file": str(RUNTIME_LOG_FILE),
            "error_log_file": str(ERROR_LOG_FILE),
            "startup_log_file": str(STARTUP_LOG_FILE),
        }


_KNOWN_CATEGORIES = {
    "SYSTEM",
    "SERVER",
    "STARTUP",
    "SCRIPT",
    "VIDEO",
    "VOICE",
    "RENDER",
    "STOCK",
    "CHROME",
}


def _normalize_cat_and_msg(arg1: str, arg2: str = "SYSTEM") -> tuple[str, str]:
    """Hỗ trợ cả 2 kiểu gọi: log_info(msg, category) hoặc log_info(category, msg)."""
    a1 = (arg1 or "").strip()
    a2 = (arg2 or "SYSTEM").strip()
    if a1.upper() in _KNOWN_CATEGORIES and a2.upper() not in _KNOWN_CATEGORIES:
        return a2, a1.upper()
    return a1, (a2.upper() if a2.upper() in _KNOWN_CATEGORIES else "SYSTEM")


def get_logger(root_dir: Optional[Path] = None) -> SystemLogger:
    return SystemLogger.get_instance()


def log_info(
    arg1: str,
    arg2: str = "SYSTEM",
    category: Optional[str] = None,
    project_id: str = "",
    detail: str = "",
):
    msg, cat = _normalize_cat_and_msg(arg1, category or arg2)
    SystemLogger.get_instance().log(
        msg, level="INFO", category=cat, project_id=project_id, detail=detail
    )


def log_warn(
    arg1: str,
    arg2: str = "SYSTEM",
    category: Optional[str] = None,
    project_id: str = "",
    detail: str = "",
):
    msg, cat = _normalize_cat_and_msg(arg1, category or arg2)
    SystemLogger.get_instance().log(
        msg, level="WARN", category=cat, project_id=project_id, detail=detail
    )


def log_error(
    arg1: str,
    arg2: str = "SYSTEM",
    category: Optional[str] = None,
    project_id: str = "",
    exc: Optional[BaseException] = None,
    detail: str = "",
    include_trace: bool = False,
):
    msg, cat = _normalize_cat_and_msg(arg1, category or arg2)
    if include_trace and exc is None:
        tb_cur = traceback.format_exc()
        if tb_cur and "NoneType: None" not in tb_cur:
            detail = f"{detail}\n{tb_cur}".strip() if detail else tb_cur
    SystemLogger.get_instance().log(
        msg, level="ERROR", category=cat, project_id=project_id, exc=exc, detail=detail
    )


REQUIRED_PYTHON_LIBRARIES = [
    ("torch", "torch", "PyTorch (Nhân AI & GPU CUDA)"),
    ("torchaudio", "torchaudio", "TorchAudio (Xử lý âm thanh GPU)"),
    ("transformers", "transformers", "Transformers (Model ngôn ngữ & Voice)"),
    ("accelerate", "accelerate", "Accelerate (Tối ưu nạp Model GPU)"),
    ("safetensors", "safetensors", "SafeTensors (Đọc trọng số Model)"),
    ("huggingface_hub", "huggingface-hub", "HuggingFace Hub (Tải Model AI)"),
    ("soundfile", "soundfile", "SoundFile (Xuất file WAV chất lượng cao)"),
    ("scipy", "scipy", "SciPy (Xử lý tín hiệu âm thanh)"),
    ("numpy", "numpy", "NumPy (Tính toán ma trận)"),
    ("einops", "einops", "Einops (Biến đổi Tensor cho VoiceStudio)"),
    ("fastapi", "fastapi", "FastAPI (Máy chủ Backend)"),
    ("uvicorn", "uvicorn", "Uvicorn (ASGI Server)"),
    ("websockets", "websockets", "WebSockets (Đồng bộ Log & Chrome CDP)"),
    ("requests", "requests", "Requests (Giao tiếp HTTP)"),
    ("webview", "pywebview", "PyWebView (Giao diện cửa sổ Desktop)"),
]


def _detect_nvidia_hardware() -> Dict[str, Any]:
    """Kiểm tra phần cứng Card rời NVIDIA và Driver qua nvidia-smi."""
    info = {
        "has_nvidia_gpu": False,
        "gpu_name": "",
        "driver_version": "",
        "vram_total_mb": 0,
        "raw_error": "",
    }
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,driver_version,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if res.returncode == 0 and res.stdout.strip():
            first_line = res.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first_line.split(",")]
            info["has_nvidia_gpu"] = True
            if len(parts) >= 1:
                info["gpu_name"] = parts[0]
            if len(parts) >= 2:
                info["driver_version"] = parts[1]
            if len(parts) >= 3:
                try:
                    info["vram_total_mb"] = int(float(parts[2]))
                except Exception:
                    pass
    except FileNotFoundError:
        info["raw_error"] = (
            "Không tìm thấy nvidia-smi (Chưa cài NVIDIA Driver hoặc máy không có card NVIDIA)."
        )
    except Exception as e:
        info["raw_error"] = str(e)
    return info


def _check_ffmpeg_nvenc_support(ffmpeg_bin: Path) -> bool:
    """Kiểm tra xem FFmpeg có hỗ trợ bộ mã hóa phần cứng h264_nvenc hay không."""
    if not ffmpeg_bin.exists():
        return False
    try:
        res = subprocess.run(
            [str(ffmpeg_bin), "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return "h264_nvenc" in (res.stdout or "")
    except Exception:
        return False


def run_system_diagnostics(
    root_dir: Optional[Path] = None, pipeline: Any = None, adas_engine: Any = None
) -> Dict[str, Any]:
    """
    Chạy kiểm tra sức khỏe toàn diện 7 hạng mục (bao gồm Phần cứng GPU, Driver NVIDIA, CUDA, Thư viện Python, FFmpeg NVENC, Model Voice, Kho Stock, Chrome):
    Thông báo rõ những thành phần nào máy khách hàng CHƯA CÓ để yêu cầu tải về hoặc bấm cài đặt tự động.
    """
    base = Path(root_dir) if root_dir else ROOT_DIR
    if base.name.lower() == "app":
        base = base.parent
    elif not (base / "bin").exists() and (base.parent / "bin").exists():
        base = base.parent

    checks: List[Dict[str, Any]] = []
    missing_requirements: List[Dict[str, str]] = []
    overall_ok = True

    # 1. Kiểm tra Phần cứng Card đồ họa NVIDIA & Driver + CUDA PyTorch
    nv_hw = _detect_nvidia_hardware()
    cuda_ok = False
    torch_ver = "Chưa cài"
    cuda_ver = "Không có"
    cudnn_ok = False
    gpu_name = nv_hw.get("gpu_name") or "CPU Mode"

    try:
        import torch

        torch_ver = getattr(torch, "__version__", "Đã cài")
        cuda_ok = bool(torch.cuda.is_available())
        cuda_ver = getattr(torch.version, "cuda", None) or "CPU-only"
        if cuda_ok:
            gpu_name = torch.cuda.get_device_name(0)
            cudnn_ok = bool(torch.backends.cudnn.is_available())
    except Exception as e:
        torch_ver = f"Lỗi ({e})"

    if cuda_ok:
        vram_gb = (
            round(nv_hw.get("vram_total_mb", 0) / 1024.0, 1)
            if nv_hw.get("vram_total_mb")
            else "?"
        )
        checks.append(
            {
                "name": "1. Tối Ưu Hóa GPU & Thư Viện NVIDIA CUDA",
                "ok": True,
                "detail": (
                    f"✅ ĐÃ BẬT TĂNG TỐC GPU: {gpu_name} ({vram_gb} GB VRAM) | "
                    f"NVIDIA Driver: {nv_hw.get('driver_version', 'OK')} | "
                    f"PyTorch: {torch_ver} (CUDA {cuda_ver}, cuDNN: {'Bật' if cudnn_ok else 'Tắt'})"
                ),
            }
        )
    elif nv_hw.get("has_nvidia_gpu"):
        overall_ok = False
        missing_requirements.append(
            {
                "id": "pytorch_cuda",
                "title": f"Thư viện PyTorch CUDA cho Card rời {nv_hw.get('gpu_name')}",
                "reason": f"Máy của bạn có Card NVIDIA ({nv_hw.get('gpu_name')}, Driver {nv_hw.get('driver_version')}) nhưng Python đang chạy PyTorch bản thường ({torch_ver}) chưa có CUDA nên chưa tối ưu được GPU!",
                "action_label": "⚡ Bấm nút [Tự Động Cài Thư Viện Thiếu & CUDA] bên dưới hoặc tải CUDA PyTorch",
                "download_url": "https://pytorch.org/get-started/locally/",
                "command": f'"{sys.executable}" -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu124 --upgrade',
            }
        )
        checks.append(
            {
                "name": "1. Tối Ưu Hóa GPU & Thư Viện NVIDIA CUDA",
                "ok": False,
                "detail": (
                    f"⚠️ PHÁT HIỆN CARD RỜI {nv_hw.get('gpu_name')} (Driver {nv_hw.get('driver_version')}) NHƯNG THIẾU THƯ VIỆN PYTORCH CUDA! "
                    f"Hiện đang chạy {torch_ver} (Chế độ CPU chậm). Vui lòng bấm nút [⚡ Cài Đặt CUDA & Thư Viện Thiếu] để kích hoạt tối ưu GPU!"
                ),
            }
        )
    else:
        missing_requirements.append(
            {
                "id": "nvidia_driver_cuda",
                "title": "Driver Card Đồ Họa NVIDIA & CUDA Toolkit",
                "reason": "Không phát hiện Card đồ họa rời NVIDIA (hoặc máy chưa cài đặt NVIDIA Driver). Hệ thống sẽ chạy bằng CPU (tốc độ tạo Voice và Render sẽ chậm hơn GPU).",
                "action_label": "Nếu máy có Card rời NVIDIA, vui lòng tải và cài đặt NVIDIA Driver + CUDA",
                "download_url": "https://www.nvidia.com/Download/index.aspx",
                "command": "",
            }
        )
        checks.append(
            {
                "name": "1. Tối Ưu Hóa GPU & Thư Viện NVIDIA CUDA",
                "ok": False,
                "detail": (
                    "⚠️ CHƯA PHÁT HIỆN GPU NVIDIA / DRIVER CUDA: Máy đang chạy chế độ CPU. "
                    "Nếu máy có card rời NVIDIA, hãy tải và cài đặt NVIDIA Game Ready / Studio Driver tại https://www.nvidia.com/Download/index.aspx để mở khóa tăng tốc GPU!"
                ),
            }
        )

    # 2. Kiểm tra đầy đủ 16 Thư viện Python cần thiết để chạy Tool
    installed_libs: List[str] = []
    missing_libs: List[Dict[str, str]] = []
    for mod_name, pip_name, desc in REQUIRED_PYTHON_LIBRARIES:
        spec = importlib.util.find_spec(mod_name)
        if spec is not None:
            installed_libs.append(mod_name)
        else:
            missing_libs.append({"module": mod_name, "pip": pip_name, "desc": desc})

    if not missing_libs:
        checks.append(
            {
                "name": f"2. Thư Viện Python Hệ Thống ({len(installed_libs)}/{len(REQUIRED_PYTHON_LIBRARIES)} thư viện)",
                "ok": True,
                "detail": f"✅ Đầy đủ 100% ({len(installed_libs)}/{len(REQUIRED_PYTHON_LIBRARIES)}) thư viện bắt buộc: {', '.join(installed_libs[:10])}...",
            }
        )
    else:
        overall_ok = False
        missing_names = ", ".join([f"{x['pip']} ({x['desc']})" for x in missing_libs])
        pip_pkgs = " ".join([x["pip"] for x in missing_libs])
        missing_requirements.append(
            {
                "id": "missing_python_libs",
                "title": f"Thiếu {len(missing_libs)} thư viện Python bắt buộc",
                "reason": f"Máy chưa có các thư viện: {missing_names}",
                "action_label": "Bấm nút [⚡ Cài Đặt CUDA & Thư Viện Thiếu] để tải tự động",
                "download_url": "https://pypi.org/",
                "command": f'"{sys.executable}" -m pip install {pip_pkgs}',
            }
        )
        checks.append(
            {
                "name": f"2. Thư Viện Python Hệ Thống ({len(installed_libs)}/{len(REQUIRED_PYTHON_LIBRARIES)} thư viện)",
                "ok": False,
                "detail": f"❌ THIẾU {len(missing_libs)} THƯ VIỆN CẦN TẢI VỀ: {missing_names}",
            }
        )

    # 3. Kiểm tra FFmpeg & FFprobe & Mã hóa GPU h264_nvenc
    ffmpeg_bin = base / "bin" / "ffmpeg.exe"
    ffprobe_bin = base / "bin" / "ffprobe.exe"
    ffmpeg_ok = ffmpeg_bin.exists() and ffprobe_bin.exists()
    nvenc_ok = _check_ffmpeg_nvenc_support(ffmpeg_bin) if ffmpeg_ok else False
    if not ffmpeg_ok:
        overall_ok = False
        missing_requirements.append(
            {
                "id": "ffmpeg_bin",
                "title": "Bộ công cụ Render Video FFmpeg & FFprobe",
                "reason": f"Thiếu file thực thi ffmpeg.exe hoặc ffprobe.exe trong thư mục {base / 'bin'}.",
                "action_label": "Tải FFmpeg Windows Build (gyan.dev / BtbN) và giải nén vào thư mục bin/",
                "download_url": "https://github.com/BtbN/FFmpeg-Builds/releases",
                "command": "",
            }
        )
    checks.append(
        {
            "name": "3. Bộ Kết Xuất Video (FFmpeg & Mã Hóa GPU NVENC)",
            "ok": ffmpeg_ok,
            "detail": (
                f"✅ Đã sẵn sàng tại {base / 'bin'} | Hỗ trợ Render GPU (h264_nvenc): {'🟢 Có' if nvenc_ok else '🟡 Không'}"
                if ffmpeg_ok
                else f"❌ Thiếu ffmpeg.exe hoặc ffprobe.exe trong {base / 'bin'}! Vui lòng tải về bổ sung."
            ),
        }
    )

    # 4. Kiểm tra Bộ Clone Giọng Đọc AI (VoiceStudio — Kho_Voice)
    kho_voices_cnt = 0
    try:
        from .voice_service import list_kho_voices, load_voice_config

        voices_list = list_kho_voices(base)
        kho_voices_cnt = len(voices_list)
        v_cfg = load_voice_config(base)
        sel_voice = v_cfg.get("selected_preset_id", "04_mx_ong_gia_padre_implacable")
        vv_detail = f"Kho_Voice: {kho_voices_cnt} giọng mẫu (Đang chọn: {sel_voice} | Speed={v_cfg.get('speedScale', 1.0)}x)"
    except Exception as e:
        vv_detail = f"Lỗi kiểm tra Kho_Voice: {e}"

    model_dir = base / "pretrained_models" / "OmniVoice"
    main_w = model_dir / "model.safetensors"
    tok_w = model_dir / "audio_tokenizer" / "model.safetensors"
    weights_ready = (
        main_w.exists() and main_w.stat().st_size > 1_000_000_000 and tok_w.exists()
    )
    voice_ok = kho_voices_cnt > 0 or weights_ready
    checks.append(
        {
            "name": "4. Bộ Clone Giọng Đọc AI (VoiceStudio — Kho_Voice)",
            "ok": voice_ok,
            "detail": (
                f"✅ {vv_detail} | VoiceStudio Clone: {'Đã sẵn sàng' if weights_ready else 'Tự tải khi cần'}"
                if voice_ok
                else f"⚠️ {vv_detail} | Chưa tải sẵn Model VoiceStudio tại {model_dir}"
            ),
        }
    )

    # 5. Kiểm tra Kho Video Stock (STOOK)
    try:
        if pipeline and hasattr(pipeline, "stock_manager"):
            st_info = pipeline.stock_manager.get_all_stocks()
            avail_cnt = st_info.get("available_count", 0)
            avail_h = st_info.get("available_raw_hours", 0.0)
            stook_path = st_info.get("stook_dir", "")
            stock_ok = avail_cnt > 0
            checks.append(
                {
                    "name": "5. Kho Video Nền 720p (STOOK)",
                    "ok": stock_ok,
                    "detail": (
                        f"✅ Sẵn sàng {avail_cnt} video khả dụng ({avail_h:.1f} giờ) tại {stook_path}"
                        if stock_ok
                        else f"⚠️ Kho STOOK ({stook_path}) đang trống (0 video khả dụng) — Hệ thống sẽ tự động tải 720p từ YouTube khi chạy!"
                    ),
                }
            )
    except Exception as e:
        checks.append(
            {
                "name": "5. Kho Video Nền 720p (STOOK)",
                "ok": False,
                "detail": f"❌ Lỗi đọc kho Stock: {e}",
            }
        )

    # 6. Kiểm tra 3 Tài khoản Chrome ChatGPT Web
    try:
        from .adas_script_engine import check_all_web_accounts_status

        acc_st = check_all_web_accounts_status(force_refresh=False).get("accounts", {})
        logged_in_labels = [
            v.get("label", k) for k, v in acc_st.items() if v.get("logged_in")
        ]
        open_labels = [
            v.get("label", k) for k, v in acc_st.items() if v.get("browser_open")
        ]
        checks.append(
            {
                "name": "6. Trạm Chrome ChatGPT Web (3 Tài Khoản)",
                "ok": len(logged_in_labels) > 0,
                "detail": (
                    f"✅ Đã đăng nhập {len(logged_in_labels)}/3 tài khoản: {', '.join(logged_in_labels)}"
                    if logged_in_labels
                    else (
                        f"⚠️ Đang mở {len(open_labels)} trình duyệt nhưng chưa đăng nhập ChatGPT!"
                        if open_labels
                        else "⚪ Chưa mở trình duyệt Chrome ChatGPT (Chỉ cần mở khi viết kịch bản mới; chạy Voice/Render không cần mở Chrome)."
                    )
                ),
            }
        )
    except Exception as e:
        checks.append(
            {
                "name": "6. Trạm Chrome ChatGPT Web",
                "ok": False,
                "detail": f"Lỗi kiểm tra Chrome: {e}",
            }
        )

    # 7. Kiểm tra các Dự án đã có Kịch bản chờ Render hoặc bị lỗi
    script_ready_list = []
    projects_ready_for_video = []
    video_done_list = []
    error_list = []
    try:
        if adas_engine:
            adas_engine._sync_projects_disk_state()
            ideas = adas_engine.load_saved_ideas()
            for it in ideas:
                mid = it.get("ma_id", "")
                has_script, _, sc_chars = adas_engine.has_valid_script_on_disk(mid)
                has_mp4, _, _ = adas_engine.has_valid_video_mp4_on_disk(
                    mid, sc_chars=sc_chars
                )
                if has_mp4:
                    video_done_list.append(mid)
                elif has_script:
                    script_ready_list.append(mid)
                    projects_ready_for_video.append(
                        {"ma_id": mid, "pure_chars": sc_chars}
                    )
                if "ERROR" in str(it.get("status", "")).upper() and not has_mp4:
                    error_list.append(f"{mid} ({it.get('current_step', '')})")
    except Exception:
        pass

    checks.append(
        {
            "name": "7. Trạng Thái Kho Dự Án & Hàng Đợi Render",
            "ok": len(error_list) == 0,
            "detail": (
                f"🎬 Đã xuất MP4: {len(video_done_list)} mã | "
                f"📝 Đã có sẵn Kịch bản (Chờ Render MP4): {len(script_ready_list)} mã ({', '.join(script_ready_list[:8]) or 'Không có'}) | "
                f"❌ Dự án báo lỗi gần nhất: {len(error_list)} ({'; '.join(error_list[:3]) or 'Không có lỗi'})"
            ),
        }
    )

    for c in checks:
        c["status"] = (
            "OK"
            if c.get("ok")
            else (
                "WARN"
                if "⚠️" in str(c.get("detail", "")) or "⚪" in str(c.get("detail", ""))
                else "ERROR"
            )
        )

    overall_status = (
        "OK"
        if all(c["status"] == "OK" for c in checks)
        else ("ERROR" if any(c["status"] == "ERROR" for c in checks) else "WARN")
    )
    ts_now = time.strftime("%Y-%m-%d %H:%M:%S")

    log_info(
        f"🔍 Chẩn Đoán Hệ Thống & GPU: GPU={'CUDA (' + gpu_name + ')' if cuda_ok else 'Chưa có CUDA'}, "
        f"Thư viện={len(installed_libs)}/{len(REQUIRED_PYTHON_LIBRARIES)}, "
        f"MP4={len(video_done_list)}, Chờ Render={len(script_ready_list)}",
        category="SYSTEM",
    )

    return {
        "overall_ok": overall_ok,
        "overall_status": overall_status,
        "checked_at": ts_now,
        "timestamp": ts_now,
        "logs_dir": str(LOGS_DIR),
        "runtime_log_file": str(RUNTIME_LOG_FILE),
        "error_log_file": str(ERROR_LOG_FILE),
        "startup_log_file": str(STARTUP_LOG_FILE),
        "checks": checks,
        "gpu_hardware": nv_hw,
        "cuda_available": cuda_ok,
        "torch_version": torch_ver,
        "cuda_version": cuda_ver,
        "missing_libs": missing_libs,
        "missing_requirements": missing_requirements,
        "script_ready_ids": script_ready_list,
        "projects_ready_for_video": projects_ready_for_video,
        "video_done_ids": video_done_list,
        "error_projects": error_list,
    }


def install_missing_libraries_async(install_cuda: bool = True) -> Dict[str, Any]:
    """
    Tự động tải và cài đặt các thư viện Python còn thiếu và/hoặc bản PyTorch CUDA tối ưu GPU
    trong luồng nền, đồng thời đẩy thông báo tiến trình trực tiếp lên bảng Nhật Ký Hệ Thống (System Logs).
    """
    missing_pkgs: List[str] = []
    for mod_name, pip_name, _ in REQUIRED_PYTHON_LIBRARIES:
        if importlib.util.find_spec(mod_name) is None:
            missing_pkgs.append(pip_name)

    nv_hw = _detect_nvidia_hardware()
    need_cuda_torch = False
    try:
        import torch

        if nv_hw.get("has_nvidia_gpu") and not torch.cuda.is_available():
            need_cuda_torch = True
    except Exception:
        need_cuda_torch = bool(nv_hw.get("has_nvidia_gpu"))

    if not missing_pkgs and not (install_cuda and need_cuda_torch):
        log_info(
            "SYSTEM",
            "✅ Máy đã cài đặt đầy đủ 100% thư viện Python và tối ưu GPU CUDA, không cần tải thêm!",
        )
        return {
            "started": False,
            "message": "Máy đã có đầy đủ thư viện và tối ưu GPU CUDA!",
        }

    def _worker():
        try:
            if missing_pkgs:
                log_info(
                    "SYSTEM",
                    f"⏳ Đang tự động tải và cài đặt {len(missing_pkgs)} thư viện thiếu: {', '.join(missing_pkgs)}...",
                )
                cmd = [sys.executable, "-m", "pip", "install", *missing_pkgs]
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                if proc.stdout:
                    for line in proc.stdout:
                        ln = line.strip()
                        if ln:
                            log_info("SYSTEM", f"[PIP] {ln}")
                proc.wait()
                if proc.returncode == 0:
                    log_info(
                        "SYSTEM",
                        f"✅ Đã cài đặt xong các thư viện: {', '.join(missing_pkgs)}",
                    )
                else:
                    log_error(
                        "SYSTEM", f"❌ Lỗi khi cài thư viện (Mã lỗi {proc.returncode})."
                    )

            if install_cuda and need_cuda_torch:
                log_info(
                    "SYSTEM",
                    "🚀 Đang tải và cài đặt bộ thư viện PyTorch CUDA 12.4 để tối ưu GPU NVIDIA (Dung lượng ~2.4GB, vui lòng đợi)...",
                )
                cmd_cuda = [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "torch",
                    "torchaudio",
                    "--index-url",
                    "https://download.pytorch.org/whl/cu124",
                    "--upgrade",
                ]
                proc_c = subprocess.Popen(
                    cmd_cuda,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                if proc_c.stdout:
                    for line in proc_c.stdout:
                        ln = line.strip()
                        if ln:
                            log_info("SYSTEM", f"[CUDA-PIP] {ln}")
                proc_c.wait()
                if proc_c.returncode == 0:
                    log_info(
                        "SYSTEM",
                        "✅ Đã cài đặt thành công PyTorch CUDA! Vui lòng khởi động lại ứng dụng để nhận GPU CUDA.",
                    )
                else:
                    log_error(
                        "SYSTEM",
                        f"❌ Cài đặt PyTorch CUDA thất bại (Mã lỗi {proc_c.returncode}).",
                    )
        except Exception as e:
            log_error(
                "SYSTEM", f"❌ Lỗi trong quá trình tự động cài đặt thư viện: {e}", exc=e
            )

    threading.Thread(target=_worker, daemon=True).start()
    return {
        "started": True,
        "message": "Đã bắt đầu tải và cài đặt thư viện thiếu / CUDA trong nền. Xem tiến trình tại bảng Nhật Ký Hệ Thống!",
    }


# ==============================================================================
# MODEL PHẦN 2: QUẢN LÝ BẢN QUYỀN KHÓA MÁY (LICENSE MANAGER)
# ==============================================================================

import datetime
import hashlib
import hmac
import json
import re
import secrets
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

# Khóa bí mật HMAC-SHA256 dùng riêng cho Mexico Ông Già Studio (Tách biệt 100% với Key Nhật)
_MASTER_SECRET = b"MEXICO_ONG_GIA_STUDIO_2026_MASTER_SECRET_KEY_#8899001122_PADRE_MX"
PLAN_LABELS = {
    "D07": "Dùng Thử 7 Ngày",
    "M01": "Gói 1 Tháng (30 Ngày)",
    "M03": "Gói 3 Tháng (90 Ngày)",
    "M06": "Gói 6 Tháng (180 Ngày)",
    "Y01": "Gói 1 Năm (365 Ngày)",
    "Y02": "Gói 2 Năm (730 Ngày)",
    "Y99": "Gói Vĩnh Viễn (Trọn Đời)",
    "VIP": "Gói Tùy Chỉnh Thời Hạn",
}

CHANNEL_KEY_METADATA: Dict[str, Dict[str, Any]] = {
    "padre_mx": {
        "channel_key": "padre_mx",
        "prefix": "MEXICO",
        "id_code": "MXC",
        "label": "🇲🇽 Mexico Ông Già (PADRE MX V4.0 — es-MX)",
        "short_label": "🇲🇽 Mexico Ông Già",
        "language": "es",
        "default_voice_id": "04_mx_ong_gia_padre_implacable",
        "use_script_green_image": True,
        "layout_config_file": "video_layout_padre_mx.json",
    },
    "homeless": {
        "channel_key": "homeless",
        "prefix": "HOMELESS",
        "id_code": "HL",
        "label": "🏚️ Homeless Story US (V3.0 — en-US, Không Ảnh Green)",
        "short_label": "🏚️ Homeless US",
        "language": "en",
        "default_voice_id": "homeless",
        "use_script_green_image": False,
        "layout_config_file": "video_layout_homeless.json",
    },
    "mafia": {
        "channel_key": "mafia",
        "prefix": "MAFIA",
        "id_code": "MF",
        "label": "🕴️ Mafia × Maid US (V2.0 — en-US, Không Ảnh Green)",
        "short_label": "🕴️ Mafia US",
        "language": "en",
        "default_voice_id": "mafia",
        "use_script_green_image": False,
        "layout_config_file": "video_layout_mafia.json",
    },
}


def normalize_channel_key(raw_key: Optional[str]) -> str:
    """Chuẩn hóa mã kênh/key về 'padre_mx', 'homeless' hoặc 'mafia' (Mặc định 'padre_mx')."""
    s = str(raw_key or "").strip().lower()
    if s in ("homeless", "hl", "homeless_us", "homeless_story", "en_homeless", "us_homeless") or "homeless" in s:
        return "homeless"
    if s in ("mafia", "mf", "mafia_us", "mafia_maid", "nguoi_hau", "en_mafia", "us_mafia") or "mafia" in s:
        return "mafia"
    return "padre_mx"


def get_channel_metadata(channel_key: Optional[str] = None) -> Dict[str, Any]:
    ck = normalize_channel_key(channel_key)
    return dict(CHANNEL_KEY_METADATA.get(ck, CHANNEL_KEY_METADATA["padre_mx"]))


def get_channel_id_tag(channel_key: Optional[str] = None) -> str:
    """Trả về mã viết tắt chuẩn cho phần giữa của mã video: MXC, HL hoặc MF."""
    meta = get_channel_metadata(channel_key)
    return str(meta.get("id_code") or "MXC").strip().upper()


def normalize_machine_code(raw_code: Optional[str]) -> str:
    """Chuẩn hóa Mã Máy riêng (chỉ giữ A-Z, 0-9, '-' để phân tách sạch với dấu '_' trong MAY1_MXC_001)."""
    s = re.sub(r"[^A-Za-z0-9\-]", "", str(raw_code or "").strip().upper())
    s = re.sub(r"-{2,}", "-", s).strip("-")[:20]
    return s or "MAY1"


def extract_ma_id_sequence(ma_id: Optional[str]) -> int:
    """Trích xuất số thứ tự (STT) từ mã cũ ('1', '12') hoặc mã mới ('MAY1_MXC_001', 'PC2_HL_045')."""
    s = str(ma_id or "").strip()
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    m = re.search(r"_(\d+)$", s)
    if m:
        return int(m.group(1))
    return 0


def format_project_ma_id(
    machine_code: Optional[str] = None,
    channel_key: Optional[str] = None,
    seq_num: int = 1,
) -> str:
    """Định dạng mã sản video mới theo chuẩn: `{MA_MAY}_{KEY_TAG}_{STT_3_SO}` (VD: MAY1_MXC_001)."""
    mc = normalize_machine_code(machine_code)
    tag = get_channel_id_tag(channel_key)
    n = max(1, int(seq_num or 1))
    return f"{mc}_{tag}_{n:03d}"


def _resolve_machine_code_files(root_dir: Optional[Path] = None) -> List[Path]:
    base = Path(root_dir) if root_dir else ROOT_DIR
    if base.name.lower() == "app":
        base = base.parent
    local_appdata = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    appdata_dir = Path(local_appdata) / "StudioTongHop_Mexico"
    return [
        base / "config" / "machine_code.json",
        appdata_dir / "machine_code.json",
    ]


def get_machine_code_config(root_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Đọc cấu hình Mã Máy riêng (ưu tiên `config/machine_code.json`, dự phòng AppData để sống sót qua OTA)."""
    files = _resolve_machine_code_files(root_dir)
    for fp in files:
        if fp.exists():
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("machine_code"):
                    mc = normalize_machine_code(data.get("machine_code"))
                    res = dict(data)
                    res["machine_code"] = mc
                    # Đồng bộ ngược lại nếu một trong hai file bị thiếu
                    for other_fp in files:
                        if not other_fp.exists():
                            try:
                                other_fp.parent.mkdir(parents=True, exist_ok=True)
                                other_fp.write_text(
                                    json.dumps(res, ensure_ascii=False, indent=2),
                                    encoding="utf-8",
                                )
                            except Exception:
                                pass
                    return res
            except Exception:
                pass
    return {"machine_code": "MAY1", "updated_at": ""}


def save_machine_code_config(
    machine_code: str, root_dir: Optional[Path] = None
) -> Dict[str, Any]:
    """Lưu Mã Máy riêng an toàn vào `config/machine_code.json` và AppData."""
    mc = normalize_machine_code(machine_code)
    payload = {
        "machine_code": mc,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    raw_txt = json.dumps(payload, ensure_ascii=False, indent=2)
    for fp in _resolve_machine_code_files(root_dir):
        try:
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(raw_txt, encoding="utf-8")
        except Exception:
            pass
    return payload


class LicenseManager:
    def __init__(self, root_dir: Optional[Path] = None):
        if root_dir:
            self.root_dir = Path(root_dir)
        else:
            p = Path(__file__).resolve().parent.parent
            self.root_dir = p.parent if p.name == "app" else p

        self.license_file = self.root_dir / "config" / "license.json"
        local_appdata = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        self.backup_dir = Path(local_appdata) / "StudioTongHop_Mexico"
        try:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self.backup_file = self.backup_dir / "license_state.json"
        self.hwid = get_machine_hwid()
        self.hwid_tag = normalize_hwid_tag(self.hwid)

    def _load_saved_data(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        app_lic = self.root_dir / "license.json"
        for fpath in [self.license_file, self.backup_file, app_lic]:
            if fpath.exists():
                try:
                    with open(fpath, "r", encoding="utf-8-sig") as f:
                        d = json.load(f)
                        if isinstance(d, dict) and (
                            d.get("license_key") or d.get("keys_by_channel")
                        ):
                            prev_ts = int(data.get("last_seen_ts", 0) or 0)
                            cur_ts = int(d.get("last_seen_ts", 0) or 0)
                            if not data or cur_ts >= prev_ts:
                                data = dict(d)
                                data["last_seen_ts"] = max(prev_ts, cur_ts)
                except Exception:
                    pass
        return data

    def _save_data(self, data: Dict[str, Any]):
        targets = [self.license_file, self.backup_file]
        if (self.root_dir / "app").exists():
            targets.append(self.root_dir / "app" / "license.json")
        for fpath in targets:
            try:
                fpath.parent.mkdir(parents=True, exist_ok=True)
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
            except Exception:
                pass

    def verify_key_string(
        self, key_str: str, check_online_time: bool = True
    ) -> Dict[str, Any]:
        """Kiểm tra tính hợp lệ, chữ ký số, mã máy HWID và thời hạn của một License Key (MEXICO / HOMELESS / MULTI)."""
        if not key_str or not key_str.strip():
            return {
                "valid": False,
                "status": "missing",
                "hwid": self.hwid,
                "channel_key": "padre_mx",
                "unlocked_channels": [],
                "message": "Chưa kích hoạt Key bản quyền. Vui lòng nhập Key Mexico Ông Già hoặc Homeless để mở khóa ứng dụng.",
            }

        clean_key = key_str.strip().upper()
        pattern = r"^(MEXICO|HOMELESS|MAFIA|MULTI)-(\d{8})-([A-Z0-9]{3})-([A-Z0-9]{8})-([A-Z0-9]{4})-([A-Z0-9]{12})$"
        m = re.match(pattern, clean_key)
        if not m:
            return {
                "valid": False,
                "status": "invalid_format",
                "hwid": self.hwid,
                "channel_key": "padre_mx",
                "unlocked_channels": [],
                "message": "❌ Định dạng Key không hợp lệ! Vui lòng nhập đúng Key (VD: MEXICO-..., HOMELESS-... hoặc MAFIA-...).",
            }

        key_prefix, expiry_ymd, plan_code, key_hwid_tag, nonce, sig = m.groups()
        expected_sig = _compute_signature(
            expiry_ymd, plan_code, key_hwid_tag, nonce, key_prefix=key_prefix
        )
        if not hmac.compare_digest(sig, expected_sig):
            return {
                "valid": False,
                "status": "invalid_signature",
                "hwid": self.hwid,
                "channel_key": "padre_mx",
                "unlocked_channels": [],
                "message": "❌ Mã Key không hợp lệ hoặc đã bị chỉnh sửa sai chữ ký bảo mật!",
            }

        # Kiểm tra khóa Mã Máy (HWID)
        if key_hwid_tag != "ANYPC000" and key_hwid_tag != self.hwid_tag:
            bound_display = f"MXG-{key_hwid_tag[:4]}-{key_hwid_tag[4:8]}"
            return {
                "valid": False,
                "status": "hwid_mismatch",
                "hwid": self.hwid,
                "channel_key": "padre_mx",
                "unlocked_channels": [],
                "message": f"❌ Key này được cấp riêng cho Mã Máy [{bound_display}], không khớp với Mã Máy hiện tại [{self.hwid}]!",
            }

        # Phân tích ngày hết hạn (23:59:59 của ngày expiry_ymd)
        try:
            exp_year = int(expiry_ymd[:4])
            exp_month = int(expiry_ymd[4:6])
            exp_day = int(expiry_ymd[6:8])
            exp_date = datetime.date(exp_year, exp_month, exp_day)
            exp_dt_end = datetime.datetime(exp_year, exp_month, exp_day, 23, 59, 59)
            exp_ts = int(exp_dt_end.timestamp())
        except Exception:
            return {
                "valid": False,
                "status": "invalid_date",
                "hwid": self.hwid,
                "channel_key": "padre_mx",
                "unlocked_channels": [],
                "message": "❌ Ngày hết hạn trong Key không hợp lệ!",
            }

        # Kiểm tra thời gian thực tế & chống chỉnh lùi giờ hệ thống
        sys_ts = int(time.time())
        net_ts = get_network_timestamp(timeout=2.0) if check_online_time else None
        effective_ts = net_ts if net_ts is not None else sys_ts

        saved = self._load_saved_data()
        last_seen_ts = int(saved.get("last_seen_ts", 0) or 0)

        if net_ts is None and last_seen_ts > 0 and sys_ts < (last_seen_ts - 21600):
            return {
                "valid": False,
                "status": "clock_tampered",
                "hwid": self.hwid,
                "channel_key": "padre_mx",
                "unlocked_channels": [],
                "expiry_formatted": exp_date.strftime("%d/%m/%Y"),
                "message": "⚠️ Phát hiện đồng hồ máy tính bị chỉnh lùi ngày giờ! Vui lòng chỉnh lại đúng ngày giờ thực tế hoặc kết nối Internet.",
            }

        now_dt = datetime.datetime.fromtimestamp(effective_ts)
        today_date = now_dt.date()

        if key_prefix == "HOMELESS":
            primary_channel = "homeless"
            unlocked_channels = ["homeless"]
        elif key_prefix == "MAFIA":
            primary_channel = "mafia"
            unlocked_channels = ["mafia"]
        elif key_prefix == "MULTI":
            primary_channel = "padre_mx"
            unlocked_channels = ["padre_mx", "homeless", "mafia"]
        else:
            primary_channel = "padre_mx"
            unlocked_channels = ["padre_mx"]

        ch_meta = get_channel_metadata(primary_channel)

        if effective_ts > exp_ts or today_date > exp_date:
            return {
                "valid": False,
                "status": "expired",
                "hwid": self.hwid,
                "license_key": clean_key,
                "key_prefix": key_prefix,
                "channel_key": primary_channel,
                "unlocked_channels": [],
                "channel_meta": ch_meta,
                "plan_code": plan_code,
                "plan_label": PLAN_LABELS.get(plan_code, "Gói Bản Quyền"),
                "expiry_ymd": expiry_ymd,
                "expiry_formatted": exp_date.strftime("%d/%m/%Y"),
                "days_remaining": 0,
                "message": f"⏰ Key bản quyền của bạn đã HẾT HẠN vào ngày {exp_date.strftime('%d/%m/%Y')}. Vui lòng liên hệ Admin để gia hạn Key mới!",
            }

        days_left = (exp_date - today_date).days + 1
        mode_label = (
            "Đa Máy (Multi-PC)"
            if key_hwid_tag == "ANYPC000"
            else f"Khóa Máy ({self.hwid})"
        )
        plan_label = PLAN_LABELS.get(plan_code, "Gói Bản Quyền")

        return {
            "valid": True,
            "status": "active",
            "hwid": self.hwid,
            "license_key": clean_key,
            "key_prefix": key_prefix,
            "channel_key": primary_channel,
            "active_channel_key": primary_channel,
            "unlocked_channels": unlocked_channels,
            "channel_meta": ch_meta,
            "channels_catalog": CHANNEL_KEY_METADATA,
            "plan_code": plan_code,
            "plan_label": plan_label,
            "mode_label": mode_label,
            "expiry_ymd": expiry_ymd,
            "expiry_formatted": exp_date.strftime("%d/%m/%Y"),
            "days_remaining": days_left,
            "effective_ts": max(effective_ts, last_seen_ts),
            "message": f"✅ Bản quyền hợp lệ ({ch_meta['short_label']} • {plan_label}) — Hạn dùng đến hết {exp_date.strftime('%d/%m/%Y')} (Còn {days_left} ngày).",
        }

    def activate_license(self, key_str: str) -> Dict[str, Any]:
        """
        Kích hoạt và lưu Key bản quyền vào Ví Đa Key (Multi-Key Wallet):
        - Nếu máy đã có Key MEXICO và người dùng nhập thêm Key HOMELESS (hoặc ngược lại),
          cả 2 Key đều được lưu song song trong `keys_by_channel` để chạy hỗn hợp đa kịch bản!
        """
        res = self.verify_key_string(key_str, check_online_time=True)
        if not res.get("valid"):
            return res

        now_ts = int(res.get("effective_ts") or time.time())
        clean_key = res["license_key"]
        saved = self._load_saved_data()
        keys_by_channel: Dict[str, str] = {}
        if isinstance(saved.get("keys_by_channel"), dict):
            for ck, kv in saved["keys_by_channel"].items():
                if ck in ("padre_mx", "homeless", "mafia") and isinstance(kv, str) and kv.strip():
                    keys_by_channel[ck] = kv.strip().upper()
        old_primary = str(saved.get("license_key") or "").strip().upper()
        if old_primary:
            if old_primary.startswith("HOMELESS-") and "homeless" not in keys_by_channel:
                keys_by_channel["homeless"] = old_primary
            elif old_primary.startswith("MAFIA-") and "mafia" not in keys_by_channel:
                keys_by_channel["mafia"] = old_primary
            elif old_primary.startswith("MEXICO-") and "padre_mx" not in keys_by_channel:
                keys_by_channel["padre_mx"] = old_primary
            elif old_primary.startswith("MULTI-"):
                keys_by_channel["padre_mx"] = old_primary
                keys_by_channel["homeless"] = old_primary
                keys_by_channel["mafia"] = old_primary

        for ck_unlock in res.get("unlocked_channels") or [res.get("channel_key", "padre_mx")]:
            if ck_unlock in ("padre_mx", "homeless", "mafia"):
                keys_by_channel[ck_unlock] = clean_key

        active_ck = normalize_channel_key(res.get("channel_key"))
        save_payload = {
            "license_key": clean_key,
            "active_channel_key": active_ck,
            "keys_by_channel": keys_by_channel,
            "hwid": self.hwid,
            "plan_code": res["plan_code"],
            "plan_label": res["plan_label"],
            "expiry_ymd": res["expiry_ymd"],
            "expiry_formatted": res["expiry_formatted"],
            "activated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "last_seen_ts": now_ts,
            "state_mac": _compute_state_mac(clean_key, now_ts),
        }
        self._save_data(save_payload)
        return self.get_license_status(check_online_time=False)

    def set_active_channel_key(self, channel_key: str) -> Dict[str, Any]:
        """Chuyển đổi Key/Chủ đề đang chọn làm mặc định trên giao diện ('padre_mx' hoặc 'homeless')."""
        target_ck = normalize_channel_key(channel_key)
        saved = self._load_saved_data()
        st = self.get_license_status(check_online_time=False)
        unlocked = st.get("unlocked_channels") or ["padre_mx"]
        if target_ck not in unlocked:
            return {
                **st,
                "switch_ok": False,
                "switch_error": f"Key '{target_ck}' chưa được kích hoạt trên máy này. Vui lòng nhập Key {target_ck.upper()} trước!",
            }
        saved["active_channel_key"] = target_ck
        keys_map = saved.get("keys_by_channel") or {}
        if isinstance(keys_map, dict) and keys_map.get(target_ck):
            saved["license_key"] = keys_map[target_ck]
        self._save_data(saved)
        new_st = self.get_license_status(check_online_time=False)
        new_st["switch_ok"] = True
        return new_st

    def get_license_status(self, check_online_time: bool = False) -> Dict[str, Any]:
        """Kiểm tra trạng thái bản quyền hiện tại của ứng dụng (Hỗ trợ Ví Đa Key: padre_mx + homeless)."""
        saved = self._load_saved_data()
        key_str = str(saved.get("license_key") or "").strip()
        keys_by_channel: Dict[str, str] = {}
        if isinstance(saved.get("keys_by_channel"), dict):
            for ck, kv in saved["keys_by_channel"].items():
                if ck in ("padre_mx", "homeless", "mafia") and isinstance(kv, str) and kv.strip():
                    keys_by_channel[ck] = kv.strip().upper()
        if key_str:
            up_k = key_str.upper()
            if up_k.startswith("HOMELESS-") and "homeless" not in keys_by_channel:
                keys_by_channel["homeless"] = up_k
            elif up_k.startswith("MAFIA-") and "mafia" not in keys_by_channel:
                keys_by_channel["mafia"] = up_k
            elif up_k.startswith("MULTI-"):
                keys_by_channel.setdefault("padre_mx", up_k)
                keys_by_channel.setdefault("homeless", up_k)
                keys_by_channel.setdefault("mafia", up_k)
            elif "padre_mx" not in keys_by_channel:
                keys_by_channel["padre_mx"] = up_k

        if not key_str and not keys_by_channel:
            return {
                "valid": False,
                "status": "missing",
                "hwid": self.hwid,
                "channel_key": "padre_mx",
                "active_channel_key": "padre_mx",
                "unlocked_channels": [],
                "channel_meta": get_channel_metadata("padre_mx"),
                "channels_catalog": CHANNEL_KEY_METADATA,
                "plan_label": "Chưa kích hoạt",
                "expiry_formatted": "--/--/----",
                "days_remaining": 0,
                "message": "Vui lòng nhập Key bản quyền để sử dụng Studio.",
            }

        unlocked_channels: List[str] = []
        valid_results_by_channel: Dict[str, Dict[str, Any]] = {}
        last_invalid_res: Optional[Dict[str, Any]] = None

        for ck_order in ("padre_mx", "homeless", "mafia"):
            cand_k = keys_by_channel.get(ck_order)
            if not cand_k:
                continue
            v_res = self.verify_key_string(cand_k, check_online_time=check_online_time)
            if v_res.get("valid"):
                for u_ck in v_res.get("unlocked_channels") or [ck_order]:
                    if u_ck not in unlocked_channels:
                        unlocked_channels.append(u_ck)
                    valid_results_by_channel[u_ck] = v_res
            else:
                last_invalid_res = v_res

        if not unlocked_channels and key_str:
            v_primary = self.verify_key_string(key_str, check_online_time=check_online_time)
            if v_primary.get("valid"):
                for u_ck in v_primary.get("unlocked_channels") or [
                    v_primary.get("channel_key", "padre_mx")
                ]:
                    if u_ck not in unlocked_channels:
                        unlocked_channels.append(u_ck)
                    valid_results_by_channel[u_ck] = v_primary
            else:
                last_invalid_res = v_primary

        if not unlocked_channels:
            fail_res = last_invalid_res or {
                "valid": False,
                "status": "missing",
                "hwid": self.hwid,
                "message": "Key bản quyền không hợp lệ hoặc đã hết hạn.",
            }
            fail_res["channel_key"] = "padre_mx"
            fail_res["active_channel_key"] = "padre_mx"
            fail_res["unlocked_channels"] = []
            fail_res["channel_meta"] = get_channel_metadata("padre_mx")
            fail_res["channels_catalog"] = CHANNEL_KEY_METADATA
            return fail_res

        preferred_ck = normalize_channel_key(saved.get("active_channel_key"))
        active_ck = (
            preferred_ck
            if preferred_ck in unlocked_channels
            else unlocked_channels[0]
        )
        active_res = dict(
            valid_results_by_channel.get(active_ck)
            or next(iter(valid_results_by_channel.values()))
        )
        ch_meta = get_channel_metadata(active_ck)

        now_ts = int(active_res.get("effective_ts") or time.time())
        prev_ts = int(saved.get("last_seen_ts", 0) or 0)
        if (
            now_ts > prev_ts
            or saved.get("active_channel_key") != active_ck
            or saved.get("keys_by_channel") != keys_by_channel
        ):
            saved["last_seen_ts"] = max(now_ts, prev_ts)
            saved["active_channel_key"] = active_ck
            saved["keys_by_channel"] = keys_by_channel
            saved["license_key"] = active_res.get("license_key", key_str)
            saved["state_mac"] = _compute_state_mac(saved["license_key"], saved["last_seen_ts"])
            self._save_data(saved)

        unlocked_labels = [
            get_channel_metadata(c)["short_label"] for c in unlocked_channels
        ]
        active_res["channel_key"] = active_ck
        active_res["active_channel_key"] = active_ck
        active_res["unlocked_channels"] = unlocked_channels
        active_res["unlocked_labels"] = unlocked_labels
        active_res["channel_meta"] = ch_meta
        active_res["channels_catalog"] = CHANNEL_KEY_METADATA
        active_res["keys_by_channel"] = keys_by_channel
        active_res["message"] = (
            f"✅ Đang dùng [{ch_meta['short_label']}] ({active_res.get('plan_label')}) — "
            f"Đã mở khóa {len(unlocked_channels)} Key ({', '.join(unlocked_labels)}) • "
            f"Còn {active_res.get('days_remaining', 0)} ngày."
        )
        return active_res


def get_license_manager(root_dir: Optional[Path] = None) -> LicenseManager:
    """Trả về đối tượng LicenseManager dùng chung cho toàn hệ thống."""
    base = (
        Path(root_dir)
        if root_dir is not None
        else Path(os.path.abspath(__file__)).parent.parent
    )
    return LicenseManager(base)


def get_machine_hwid() -> str:
    """
    Lấy Mã Máy (Hardware ID) cố định của máy tính hiện tại theo định dạng: MXG-XXXX-XXXX.
    Kết hợp MachineGuid trong Registry của Windows và muối riêng của Mexico Ông Già Studio.
    """
    raw_id = ""
    if os.name == "nt":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            )
            val, _ = winreg.QueryValueEx(key, "MachineGuid")
            winreg.CloseKey(key)
            if val:
                raw_id = str(val).strip()
        except Exception:
            pass

    if not raw_id:
        try:
            raw_id = f"{uuid.getnode()}-{os.environ.get('COMPUTERNAME', 'PC')}"
        except Exception:
            raw_id = "DEFAULT-MEXICO-PC"

    digest = (
        hashlib.sha256((raw_id + "|MEXICO_ONG_GIA_HWID_SALT").encode("utf-8"))
        .hexdigest()
        .upper()
    )
    part1 = digest[:4]
    part2 = digest[4:8]
    return f"MXG-{part1}-{part2}"


def normalize_hwid_tag(hwid_input: Optional[str]) -> str:
    """
    Chuẩn hóa Mã Máy về 8 ký tự (VD: 'MXG-8F4A-92C1' -> '8F4A92C1').
    Nếu để trống hoặc 'ANY' -> trả về 'ANYPC000' (dùng cho mọi máy).
    """
    if not hwid_input:
        return "ANYPC000"
    cleaned = re.sub(r"[^0-9A-Za-z]", "", hwid_input.upper())
    if cleaned in ("", "ANY", "ALL", "ANYPC", "ANYPC000", "MULTIPC"):
        return "ANYPC000"
    if (cleaned.startswith("MXG") or cleaned.startswith("DNS")) and len(cleaned) >= 11:
        cleaned = cleaned[3:]
    if len(cleaned) >= 8:
        return cleaned[:8]
    return cleaned.ljust(8, "0")


def _compute_signature(
    expiry_ymd: str,
    plan_code: str,
    hwid_tag: str,
    nonce: str,
    key_prefix: str = "MEXICO",
) -> str:
    pfx = str(key_prefix or "MEXICO").strip().upper()
    if pfx not in ("MEXICO", "HOMELESS", "MAFIA", "MULTI"):
        pfx = "MEXICO"
    payload = f"{pfx}|{expiry_ymd}|{plan_code}|{hwid_tag}|{nonce}".encode("utf-8")
    sig = hmac.new(_MASTER_SECRET, payload, hashlib.sha256).hexdigest().upper()
    return sig[:12]


def _compute_state_mac(key_str: str, last_seen_ts: int) -> str:
    payload = f"STATE|{key_str}|{last_seen_ts}".encode("utf-8")
    return hmac.new(_MASTER_SECRET, payload, hashlib.sha256).hexdigest().upper()[:16]


def generate_license_key(
    plan_code: str = "M01",
    expiry_date_str: Optional[str] = None,
    days: Optional[int] = None,
    hwid_input: Optional[str] = None,
    nonce: Optional[str] = None,
    key_prefix: str = "MEXICO",
    channel_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Tạo mã License Key bản quyền có chữ ký số HMAC-SHA256.
    Hỗ trợ 3 loại tiền tố Key:
    - MEXICO-YYYYMMDD-PLAN-HWIDTAG8-NONCE4-SIG12 (Kênh Mexico Ông Già — padre_mx)
    - HOMELESS-YYYYMMDD-PLAN-HWIDTAG8-NONCE4-SIG12 (Kênh Homeless US — homeless)
    - MULTI-YYYYMMDD-PLAN-HWIDTAG8-NONCE4-SIG12 (Mở khóa đồng thời cả 2 kênh)
    """
    plan_code = (plan_code or "M01").upper().strip()[:3]
    if plan_code not in PLAN_LABELS:
        plan_code = "VIP"

    if channel_key:
        ck_low = str(channel_key).strip().lower()
        if ck_low in ("homeless", "hl"):
            key_prefix = "HOMELESS"
        elif ck_low in ("mafia", "mf", "mafia_maid"):
            key_prefix = "MAFIA"
        elif ck_low in ("multi", "all", "both"):
            key_prefix = "MULTI"
        else:
            key_prefix = "MEXICO"
    pfx = str(key_prefix or "MEXICO").strip().upper()
    if pfx not in ("MEXICO", "HOMELESS", "MAFIA", "MULTI"):
        pfx = "MEXICO"

    now_dt = datetime.date.today()
    if expiry_date_str:
        clean_ymd = re.sub(r"[^0-9]", "", expiry_date_str)
        if len(clean_ymd) == 8:
            expiry_ymd = clean_ymd
            exp_dt = datetime.date(
                int(clean_ymd[:4]), int(clean_ymd[4:6]), int(clean_ymd[6:8])
            )
        else:
            raise ValueError("Ngày hết hạn phải có định dạng YYYY-MM-DD hoặc YYYYMMDD.")
    else:
        plan_days_map = {
            "D07": 7,
            "M01": 30,
            "M03": 90,
            "M06": 180,
            "Y01": 365,
            "Y02": 730,
            "Y99": 36500,
        }
        add_days = (
            days
            if (days is not None and days > 0)
            else plan_days_map.get(plan_code, 30)
        )
        exp_dt = now_dt + datetime.timedelta(days=add_days)
        expiry_ymd = exp_dt.strftime("%Y%m%d")

    hwid_tag = normalize_hwid_tag(hwid_input)
    if not nonce:
        nonce = secrets.token_hex(2).upper()
    else:
        nonce = re.sub(r"[^0-9A-F]", "", nonce.upper())[:4].ljust(4, "A")

    sig = _compute_signature(expiry_ymd, plan_code, hwid_tag, nonce, key_prefix=pfx)
    full_key = f"{pfx}-{expiry_ymd}-{plan_code}-{hwid_tag}-{nonce}-{sig}"
    if pfx == "HOMELESS":
        resolved_ck = "homeless"
    elif pfx == "MAFIA":
        resolved_ck = "mafia"
    else:
        resolved_ck = "padre_mx"

    return {
        "key": full_key,
        "key_prefix": pfx,
        "channel_key": resolved_ck,
        "plan_code": plan_code,
        "plan_label": PLAN_LABELS.get(plan_code, "Gói Tùy Chỉnh"),
        "expiry_ymd": expiry_ymd,
        "expiry_formatted": exp_dt.strftime("%d/%m/%Y"),
        "hwid_tag": hwid_tag,
        "hwid_display": "Mọi Máy (Multi-PC)"
        if hwid_tag == "ANYPC000"
        else f"MXG-{hwid_tag[:4]}-{hwid_tag[4:8]}",
        "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


RENDER_PERF_LOG_FILE = LOGS_DIR / "render_performance.jsonl"
_RENDER_PERF_LOCK = threading.Lock()
_RENDER_PERF_MAX_BYTES = 5 * 1024 * 1024


def build_render_slowdown_hints(entry: Dict[str, Any]) -> List[str]:
    """Rút ra lý do có thể làm video chậm từ số đo thật của lần render."""
    hints: List[str] = []
    if entry.get("encoder") != "nvenc":
        hints.append("Video được encode bằng CPU thay vì NVENC")
    if int(entry.get("nvenc_retries") or 0) > 0:
        hints.append(f"NVENC gián đoạn {entry['nvenc_retries']} lần")
    voice = entry.get("voice") or {}
    if voice.get("device") and voice.get("device") != "cuda":
        hints.append(f"Voice chạy trên {voice.get('device')} thay vì GPU")
    cpu_pct = entry.get("system_cpu_pct")
    agent_pct = entry.get("agent_cpu_pct")
    if cpu_pct is not None and float(cpu_pct) >= 85.0:
        detail = f"CPU hệ thống bận {float(cpu_pct):.0f}%"
        if agent_pct is not None:
            detail += f", Antigravity dùng {float(agent_pct):.0f}%"
        hints.append(detail)
    if int(entry.get("concurrent_renders") or 1) > 1:
        hints.append(f"Đang render song song {entry['concurrent_renders']} video")
    return hints


def record_render_performance(entry: Dict[str, Any]) -> None:
    """Ghi một dòng JSON cho mỗi video; lỗi ghi log không được làm hỏng lần render."""
    try:
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _RENDER_PERF_LOCK:
            if (
                RENDER_PERF_LOG_FILE.exists()
                and RENDER_PERF_LOG_FILE.stat().st_size > _RENDER_PERF_MAX_BYTES
            ):
                os.replace(
                    RENDER_PERF_LOG_FILE,
                    RENDER_PERF_LOG_FILE.with_suffix(".old.jsonl"),
                )
            with open(RENDER_PERF_LOG_FILE, "a", encoding="utf-8") as handle:
                handle.write(line)
    except OSError:
        pass


def get_network_timestamp(timeout: float = 2.5) -> Optional[int]:
    """
    Lấy thời gian thực từ Header Date của Google / Cloudflare để chống gian lận chỉnh lùi ngày giờ Windows.
    Nếu không có mạng, trả về None (sẽ đối chiếu với mốc thời gian monotonic lưu trên máy).
    """
    import email.utils
    import urllib.request

    urls = ["https://www.google.com", "https://1.1.1.1", "https://rentry.co"]
    for url in urls:
        try:
            req = urllib.request.Request(
                url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                date_hdr = resp.headers.get("Date")
                if date_hdr:
                    dt = email.utils.parsedate_to_datetime(date_hdr)
                    return int(dt.timestamp())
        except Exception:
            continue
    return None


# ==============================================================================
# MODEL PHẦN 3: CẬP NHẬT TỰ ĐỘNG OTA TỪ GITHUB (UPDATER SERVICE)
# ==============================================================================

import importlib
import shutil
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import requests

DEFAULT_GITHUB_REPO = "phamngocthu661-lang/studio-render-tong-hop"
DEFAULT_GITHUB_BRANCH = "main"
DEFAULT_VERSION = "V3.1.2-UNIFIED"
DEFAULT_BUILD_NUMBER = 312

_ROOT_STUDIO_OTA = Path(__file__).resolve().parents[3]
if str(_ROOT_STUDIO_OTA) not in sys.path:
    sys.path.insert(0, str(_ROOT_STUDIO_OTA))

from shared.shared_ota import (  # noqa: E402, F401
    DEFAULT_PROTECTED_NAMES as PROTECTED_CUSTOMER_PATHS,
    _fetch_remote_version_json,
    _safe_copy_file,
    apply_github_update as _shared_apply_github_update,
    check_for_github_update as _shared_check_for_github_update,
    get_local_version_info as _shared_get_local_version_info,
    parse_version_tuple,
    resolve_root_dir,
)


def _ensure_ota_crypto_available() -> bool:
    try:
        import cryptography.hazmat.primitives.asymmetric.ed25519  # noqa: F401
        return True
    except ImportError:
        return False

_update_check_cache: Dict[str, Any] = {
    "ts": 0.0,
    "data": None,
}
_update_lock = threading.Lock()


def _resolve_root_dir(root_dir: Optional[Path] = None) -> Path:
    return resolve_root_dir(root_dir)


def get_local_version_info(root_dir: Optional[Path] = None) -> Dict[str, Any]:
    return _shared_get_local_version_info(resolve_root_dir(root_dir))


def check_for_github_update(
    root_dir: Optional[Path] = None, force_refresh: bool = False
) -> Dict[str, Any]:
    return _shared_check_for_github_update(
        resolve_root_dir(root_dir), force_refresh=force_refresh
    )


def _hot_reload_backend_modules(adas_engine: Any = None, pipeline: Any = None):
    """Ủy quyền nạp nóng sang shared.shared_ota."""
    _ = (adas_engine, pipeline)
    from shared.shared_ota import _hot_reload_backend_modules as _shared_reload

    _shared_reload()


def _stop_all_tasks_and_subprocesses(adas_engine: Any = None, pipeline: Any = None):
    """Ủy quyền dừng tác vụ con sang shared.shared_ota."""
    from shared.shared_ota import _stop_running_workers

    root = resolve_root_dir()
    _stop_running_workers(root, "STUDIO_RENDER_TONG_HOP", 8899, adas_engine=adas_engine, pipeline=pipeline)


def _schedule_full_application_reset(root_dir: Path):
    """Ủy quyền khởi động lại ứng dụng sau OTA sang shared.shared_ota."""
    from shared.shared_ota import _schedule_app_restart

    _schedule_app_restart(resolve_root_dir(root_dir), 8899, "Studio_Render_Tong_Hop_UI")


def apply_github_update(
    root_dir: Optional[Path] = None,
    adas_engine: Any = None,
    pipeline: Any = None,
    restart_app: bool = True,
) -> Dict[str, Any]:
    """Tải và cài đặt bản cập nhật có chữ ký Ed25519 qua shared.shared_ota."""
    resolved = resolve_root_dir(root_dir)
    try:
        from backend import migrate_customer_workspace_layout

        migrate_customer_workspace_layout(resolved)
    except Exception:
        pass
    res = _shared_apply_github_update(
        resolved,
        adas_engine=adas_engine,
        pipeline=pipeline,
        restart_app=restart_app,
    )
    if res.get("success"):
        try:
            from channels.padre_mx.backend.voice_service import _ensure_default_padre_voice_profile

            _ensure_default_padre_voice_profile(resolved)
        except Exception:
            pass
    return res


sys.modules["channels.padre_mx.backend.license_manager"] = sys.modules[__name__]
sys.modules["channels.padre_mx.backend.updater_service"] = sys.modules[__name__]


# === UNIFIED_STUDIO_LICENSE_BRIDGE ===
import sys as _u_sys
from pathlib import Path as _u_Path
_U_STUDIO_ROOT = _u_Path(__file__).resolve().parent.parent.parent.parent
if str(_U_STUDIO_ROOT) not in _u_sys.path:
    _u_sys.path.insert(0, str(_U_STUDIO_ROOT))
from shared.shared_license import UnifiedLicenseManager as _BaseUnifiedLicenseManager


class LicenseManager(_BaseUnifiedLicenseManager):  # type: ignore[no-redef]
    """Adapter kenh padre_mx tro ve UnifiedLicenseManager dung chung."""

    def __init__(self, root_dir=None):
        super().__init__(root_dir=_U_STUDIO_ROOT, app_role="render")

    def get_license_status(self, check_online_time: bool = False):
        st = super().get_license_status(check_online_time=check_online_time)
        ok, msg, _ = self.verify_channel_access("padre_mx")
        out = dict(st)
        out["valid"] = bool(ok)
        if not ok:
            out["message"] = msg
        return out
