import ctypes
import importlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import voice_service as _voice_service_mod

try:
    importlib.reload(_voice_service_mod)
except Exception:
    pass
from .logger_service import log_error, log_info, log_warn
from .stock_manager import StockManager
from .voice_service import (
    VoiceStudioService,
    compute_voice_signature,
    load_voice_config,
    save_voice_config,
    strip_leaked_titles_and_metadata,
)

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class HardwareResourceBalancer:
    """
    Bộ Cân Đối Tài Nguyên Động (Smart Resource Balancer — Mục tiêu tối ưu ~85%–90% GPU & CPU):
    - Đo lường tải CPU, RAM, GPU Core, GPU NVENC Encoder và VRAM theo thời gian thực.
    - Tự động mở thêm luồng xử lý song song (Voice GPU + FFmpeg NVENC) ngay khi thấy máy còn khoảng trống (< 88%–90%).
    """

    target_max_percent: float = 90.0
    max_concurrent_videos: int = 5
    performance_mode: str = "full_100"

    def __init__(self, target_max_percent: float = 90.0):
        self.target_max_percent = float(target_max_percent)
        self.max_concurrent_videos = 5
        self.performance_mode = "full_100"
        self._lock = threading.Lock()
        self._last_cpu_times = self._read_win_cpu_times()
        self._last_metrics: Dict[str, float] = {
            "cpu_percent": 15.0,
            "ram_percent": 40.0,
            "gpu_core_percent": 10.0,
            "gpu_enc_percent": 0.0,
            "gpu_percent": 10.0,
            "vram_percent": 30.0,
            "vram_used_mb": 0.0,
            "vram_total_mb": 0.0,
            "vram_free_mb": 0.0,
            "timestamp": 0.0,
        }

    def _read_win_cpu_times(self) -> Optional[tuple[int, int, int]]:
        if os.name != "nt":
            return None
        try:
            idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
            if ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                to_u64 = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime
                return to_u64(idle), to_u64(kernel), to_u64(user)
        except Exception:
            pass
        return None

    def get_metrics(self, force_refresh: bool = False) -> Dict[str, float]:
        now = time.time()
        with self._lock:
            if not force_refresh and (now - self._last_metrics["timestamp"] < 3.5):
                return dict(self._last_metrics)

            # 1. Đo CPU % qua Windows Kernel API
            cpu_pct = self._last_metrics["cpu_percent"]
            t_now = self._read_win_cpu_times()
            if t_now and self._last_cpu_times:
                idle_d = t_now[0] - self._last_cpu_times[0]
                kern_d = t_now[1] - self._last_cpu_times[1]
                user_d = t_now[2] - self._last_cpu_times[2]
                total_d = kern_d + user_d
                if total_d > 0:
                    cpu_pct = max(
                        0.0,
                        min(100.0, round((1.0 - (idle_d / float(total_d))) * 100.0, 1)),
                    )
            if t_now:
                self._last_cpu_times = t_now

            # 2. Đo RAM %
            ram_pct = self._last_metrics["ram_percent"]
            if os.name == "nt":
                try:
                    mem = _MEMORYSTATUSEX()
                    mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
                    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                        ram_pct = float(mem.dwMemoryLoad)
                except Exception:
                    pass

            # 3. Đo GPU Core %, NVENC Encoder % & VRAM % qua nvidia-smi
            gpu_core = 0.0
            gpu_enc = 0.0
            vram_pct = 0.0
            mem_used = 0.0
            mem_tot = 0.0
            try:
                creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                res = subprocess.run(
                    [
                        "nvidia-smi",
                        "--query-gpu=utilization.gpu,utilization.encoder,memory.used,memory.total",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    creationflags=creation_flags,
                )
                if res.returncode == 0 and res.stdout.strip():
                    first_line = res.stdout.strip().splitlines()[0]
                    parts = [p.strip() for p in first_line.split(",")]
                    if len(parts) >= 4:
                        gpu_core = float(parts[0])
                        gpu_enc = float(parts[1])
                        mem_used = float(parts[2])
                        mem_tot = max(1.0, float(parts[3]))
                        vram_pct = round((mem_used / mem_tot) * 100.0, 1)
            except Exception:
                pass

            vram_free = max(0.0, mem_tot - mem_used) if mem_tot > 0 else 0.0
            gpu_effective = max(gpu_core, gpu_enc)
            self._last_metrics = {
                "cpu_percent": cpu_pct,
                "ram_percent": ram_pct,
                "gpu_core_percent": gpu_core,
                "gpu_enc_percent": gpu_enc,
                "gpu_percent": gpu_effective,
                "vram_percent": vram_pct,
                "vram_used_mb": round(mem_used, 1),
                "vram_total_mb": round(mem_tot, 1),
                "vram_free_mb": round(vram_free, 1),
                "timestamp": now,
            }
            return dict(self._last_metrics)

    def has_headroom_for_parallel_task(
        self,
        current_active_tasks: int,
        max_concurrent: Optional[int] = None,
        active_voice_jobs: int = 0,
        active_ffmpeg_jobs: int = 0,
    ) -> bool:
        """
        Kiểm tra xem máy còn khoảng trống tài nguyên (CPU, RAM, GPU Core/NVENC và VRAM)
        để đẩy thêm luồng chạy song song mà không bị tràn VRAM sang Shared GPU Memory:
        - Trên GPU <=7.5GB VRAM (card 6GB GTX 1060 / RTX 2060): tuyệt đối KHÔNG cho Voice AI và FFmpeg NVENC/DeepLabV3
          chạy đè lên nhau cùng lúc (`active_voice_jobs > 0` chặn FFmpeg, `active_ffmpeg_jobs > 0` chặn Voice).
        - Sau khi Voice xong toàn bộ trên card 6GB, cho phép tối đa 2 luồng FFmpeg song song nếu VRAM trống đủ.
        """
        perf_mode = getattr(self, "performance_mode", "full_100")
        default_max = 3 if perf_mode == "work_70" else 5
        eff_max = (
            max_concurrent
            if max_concurrent is not None
            else int(getattr(self, "max_concurrent_videos", default_max) or default_max)
        )
        m = self.get_metrics(force_refresh=True)
        vram_tot = float(m.get("vram_total_mb", 0.0) or 0.0)
        if 0 < vram_tot <= 7500:
            if active_voice_jobs > 0 or active_ffmpeg_jobs > 0:
                # Trên GPU <=7.5GB VRAM, cô lập hoàn toàn Voice AI với FFmpeg NVENC/DeepLabV3 để tránh tràn sang Shared RAM (chậm 20x-50x)
                return False
        if current_active_tasks <= 0:
            return True
        if vram_tot > 0:
            if vram_tot <= 6500:
                # Card 6GB (RTX 2060 / GTX 1060): tối đa 2 Render song song sau khi Voice hoàn tất
                eff_max = min(eff_max, 2)
            elif vram_tot <= 9000:
                eff_max = min(eff_max, 3)
        if current_active_tasks >= eff_max:
            return False

        limit = float(
            getattr(
                self, "target_max_percent", 70.0 if perf_mode == "work_70" else 90.0
            )
        )
        ram_limit = 84.0 if perf_mode == "work_70" else 92.0
        vram_limit = 76.0 if perf_mode == "work_70" else 86.0
        min_free_vram = 1000.0 if perf_mode == "work_70" else 850.0
        vram_free = float(m.get("vram_free_mb", 0.0) or 0.0)
        vram_ok = (vram_tot <= 0) or (
            float(m.get("vram_percent", 0.0) or 0.0) < vram_limit
            and vram_free >= min_free_vram
        )
        if (
            m["cpu_percent"] < limit
            and m["gpu_percent"] < limit
            and m["ram_percent"] < ram_limit
            and vram_ok
        ):
            return True
        return False


class ProductionPipeline:
    performance_mode: str = "full_100"

    def __init__(self, root_dir: Optional[Path] = None):
        if root_dir:
            self.root_dir = Path(os.path.abspath(str(root_dir)))
        else:
            p = Path(os.path.abspath(__file__)).parent.parent
            if (p / "STOOK").exists():
                self.root_dir = p
            elif (p.parent / "STOOK").exists():
                self.root_dir = p.parent
            else:
                self.root_dir = p
        self.default_projects_dir = self.root_dir / "projects"
        self.projects_dir = self.default_projects_dir
        self.final_video_dir = self.projects_dir
        self.ssd_staging_dir = (
            Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            / "StudioTongHop_Mexico"
            / "SSD_Render_Staging"
        )
        self.use_ssd_staging = True
        self.default_projects_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.ssd_staging_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

        self.stock_manager = StockManager(self.root_dir)
        self.voice_service = VoiceStudioService(self.root_dir)
        self.resource_balancer = HardwareResourceBalancer(target_max_percent=90.0)
        self.performance_mode: str = "full_100"

        # Trạng thái hiện tại & Hàng đợi động đa luồng (Dynamic Multi-Worker Queue)
        self.lock = threading.Lock()
        self.stock_alloc_lock = threading.Lock()
        self.voice_synth_lock = threading.Lock()
        self.is_running = False
        self.should_stop = False
        self.pending_jobs: List[Dict[str, Any]] = []
        self.active_projects: set[str] = set()
        self.active_jobs_detail: Dict[str, Dict[str, Any]] = {}
        self.active_job_map: Dict[str, Dict[str, Any]] = {}
        self.paused_for_perf_downscale: set[str] = set()
        self.active_voice_jobs: int = 0
        self.active_ffmpeg_jobs: int = 0
        self.adas_engine: Any = None
        self.job_status_callback: Optional[Callable[[str, str, str], None]] = None

        self.state = {
            "status": "idle",  # idle, running, completed, error
            "stage": "",  # voice, stock, render, qa_sync
            "progress": 0.0,
            "message": "Hệ thống sẵn sàng (Server GPU đã bật)",
            "batch_total": 1,
            "batch_current": 1,
            "current_project": "",
            "start_time": 0,
            "elapsed_seconds": 0,
            "results": [],
            "active_jobs": [],
            "active_count": 0,
            "pending_count": 0,
            "completed_count": 0,
            "error": None,
            "hardware_load": {},
            "performance_mode": "full_100",
        }
        self.subscribers: list[Callable[[Dict[str, Any]], None]] = []

        # Khôi phục chế độ hiệu suất (100% hoặc 70%) đã lưu trong config.json
        self._init_performance_mode_from_config()

        # BẬT NGAY SERVER VOICE GPU KHI ỨNG DỤNG KHỞI ĐỘNG!
        if not os.environ.get("STUDIO_SKIP_GPU_BOOT"):
            threading.Thread(
                target=self._auto_start_gpu_server_on_boot, daemon=True
            ).start()

    def _ensure_hot_reload_compat(self):
        """
        Đảm bảo tương thích ngược 100% khi Hot-Reload từ các phiên bản cũ (V1.0.0..V1.0.2)
        mà không cần tắt mở lại ứng dụng: Tự động nâng cấp class và thuộc tính của `resource_balancer` và `pipeline`.
        """
        try:
            if "active_job_map" not in self.__dict__:
                self.active_job_map = {}
            if "paused_for_perf_downscale" not in self.__dict__:
                self.paused_for_perf_downscale = set()
            if "voice_synth_lock" not in self.__dict__:
                self.voice_synth_lock = threading.Lock()

            env_mode = os.environ.get("STUDIO_PERF_MODE", "").strip().lower()
            if env_mode in ("full_100", "work_70"):
                self.performance_mode = env_mode
            elif "performance_mode" not in self.__dict__ or not self.performance_mode:
                saved_mode = "full_100"
                cfg_file = (
                    getattr(self, "root_dir", Path(".")) / "config" / "config.json"
                )
                if cfg_file.exists():
                    try:
                        cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                        if cfg.get("performance_mode") in ("full_100", "work_70"):
                            saved_mode = cfg["performance_mode"]
                    except Exception:
                        pass
                self.performance_mode = saved_mode

            is_70 = self.performance_mode == "work_70"
            rb = getattr(self, "resource_balancer", None)
            if rb is None:
                self.resource_balancer = HardwareResourceBalancer(
                    target_max_percent=70.0 if is_70 else 90.0
                )
                rb = self.resource_balancer
            else:
                if rb.__class__ is not HardwareResourceBalancer:
                    for attr_name, attr_val in vars(HardwareResourceBalancer).items():
                        if not attr_name.startswith("__"):
                            try:
                                setattr(rb.__class__, attr_name, attr_val)
                            except Exception:
                                pass
                    try:
                        rb.__class__ = HardwareResourceBalancer
                    except Exception:
                        pass
            # LUÔN KHÓA CỨNG số luồng tối đa theo chế độ hiện tại (3 luồng cho 70% | 5 luồng cho 100%)
            rb.performance_mode = "work_70" if is_70 else "full_100"
            rb.max_concurrent_videos = 3 if is_70 else 5
            rb.target_max_percent = 70.0 if is_70 else 90.0
        except Exception:
            pass

    def _init_performance_mode_from_config(self):
        cfg_file = self.root_dir / "config" / "config.json"
        saved_mode = "full_100"
        if cfg_file.exists():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                if cfg.get("performance_mode") in ("full_100", "work_70"):
                    saved_mode = cfg["performance_mode"]
            except Exception:
                pass
        self.set_performance_mode(saved_mode, persist=False)

    def get_performance_mode_info(self) -> Dict[str, Any]:
        self._ensure_hot_reload_compat()
        is_70 = getattr(self, "performance_mode", "full_100") == "work_70"
        default_target_pct = 70.0 if is_70 else 90.0
        return {
            "mode": "work_70" if is_70 else "full_100",
            "label": "💼 Chạy 70% (3 Video • 5 Luồng AI — Vừa Chạy Vừa Làm Việc Khác)"
            if is_70
            else "🔥 Chạy Full 100% (Tối Đa Tốc Độ — 5 Video • 15 Luồng AI)",
            "target_max_percent": float(
                getattr(
                    self.resource_balancer, "target_max_percent", default_target_pct
                )
                or default_target_pct
            ),
            "max_concurrent_videos": 3 if is_70 else 5,
            "max_total_threads": 5 if is_70 else 15,
            "max_ai_threads": 5 if is_70 else 15,
            "threads_per_account": 1 if is_70 else 3,
        }

    def set_performance_mode(self, mode: str, persist: bool = True) -> Dict[str, Any]:
        """
        Chuyển đổi tức thì giữa 2 chế độ hoạt động (áp dụng ngay cả khi đang chạy):
        1. `full_100`: Chạy Full 100% công suất (Tối đa 5 video render song song, <90% CPU/GPU, 3 tab AI/Acc × 5 Acc = 15 luồng).
        2. `work_70`: Chạy 70% công suất (Tối đa 5 luồng viết kịch bản AI = 1 tab mỗi Acc trong 5 Acc,
           tối đa 3 luồng render video, <70% CPU/GPU, ưu tiên tiến trình BelowNormal) để người dùng vừa chạy vừa làm việc khác mượt mà.
        """
        norm_mode = (
            "work_70"
            if str(mode or "").strip().lower() in ("work_70", "70", "70%", "balanced")
            else "full_100"
        )
        self.performance_mode = norm_mode
        os.environ["STUDIO_PERF_MODE"] = norm_mode
        self._ensure_hot_reload_compat()

        if norm_mode == "work_70":
            self.resource_balancer.performance_mode = "work_70"
            self.resource_balancer.target_max_percent = 70.0
            self.resource_balancer.max_concurrent_videos = 3
            threads_per_acc = 1
        else:
            self.resource_balancer.performance_mode = "full_100"
            self.resource_balancer.target_max_percent = 90.0
            self.resource_balancer.max_concurrent_videos = 5
            threads_per_acc = 3

        try:
            import channels.padre_mx.backend.chatgpt_web_client as _cwc

            _cwc.MAX_THREADS_PER_ACCOUNT = threads_per_acc
        except Exception:
            pass
        try:
            import channels.padre_mx.backend.adas_script_engine as _ase

            _ase.MAX_THREADS_PER_ACCOUNT = threads_per_acc
        except Exception:
            pass

        with self.lock:
            self.state["performance_mode"] = norm_mode
            if norm_mode == "work_70" and len(self.active_projects) > 3:
                active_unpaused = [
                    p
                    for p in self.active_projects
                    if p not in self.paused_for_perf_downscale
                ]
                if len(active_unpaused) > 3:
                    active_unpaused.sort(
                        key=lambda p: int(
                            (self.active_job_map.get(p) or {}).get("job_num", 999999)
                        ),
                        reverse=True,
                    )
                    for p_yield in active_unpaused[: len(active_unpaused) - 3]:
                        self.paused_for_perf_downscale.add(p_yield)
            elif norm_mode == "full_100":
                self.paused_for_perf_downscale.clear()

        # Luôn giữ mức ưu tiên Normal cho ffmpeg.exe trên Windows để tránh Windows 11 Thread Director đẩy sang E-Core làm nghẽn NVENC
        if os.name == "nt":
            try:
                subprocess.Popen(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        "Get-Process ffmpeg -ErrorAction SilentlyContinue | ForEach-Object { $_.PriorityClass = 'Normal' }",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=0x08000000,
                )
            except Exception:
                pass

        if persist:
            cfg_file = self.root_dir / "config" / "config.json"
            try:
                cfg = (
                    json.loads(cfg_file.read_text(encoding="utf-8"))
                    if cfg_file.exists()
                    else {}
                )
                cfg["performance_mode"] = norm_mode
                cfg_file.write_text(
                    json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception:
                pass
            log_info(
                "SYSTEM",
                f"⚡ Đã chuyển sang chế độ [{'💼 CHẠY 70% — Vừa chạy vừa làm việc khác (Giới hạn 70% CPU/GPU • Tối đa 3 video • 1 tab AI/Acc)' if norm_mode == 'work_70' else '🔥 CHẠY FULL 100% — Tối đa công suất (Ngưỡng 90% CPU/GPU • Tối đa 5 video • 3 tab AI/Acc)'}]!",
            )

        self._notify()
        return self.get_performance_mode_info()

    def _auto_start_gpu_server_on_boot(self):
        """Khởi động sẵn Model OmniVoice GPU In-Process sau khi giao diện chính đã mở ổn định (không bật dư Server cổng 3900 để tránh ngốn RAM/VRAM)."""
        try:
            time.sleep(4.0)
            server_ok = False
            if os.environ.get("VOICESTUDIO_ENABLE_DAEMON") == "1":
                log_info(
                    "VOICE",
                    "🚀 [AUTO-BOOT GPU] Đang tự động mở Server VoiceStudio (http://127.0.0.1:3900)...",
                )
                try:
                    server_ok = self.voice_service.ensure_voicestudio_server_running(
                        port=3900
                    )
                except Exception as se:
                    log_warn("VOICE", f"Lưu ý khi mở cổng 3900 VoiceStudio Server: {se}")

            # Đợi cửa sổ giao diện chính hiển thị hoàn tất rồi mới nạp ngầm Model OmniVoice (nếu đã tải sẵn trên ổ cứng)
            time.sleep(5.0)
            main_weights = self.voice_service.model_path / "model.safetensors"
            if (
                not self.is_running
                and main_weights.exists()
                and main_weights.stat().st_size > 1_000_000_000
            ):
                try:
                    with self.voice_synth_lock:
                        if not self.is_running:
                            self.voice_service._ensure_engine()
                except Exception as ee:
                    log_warn("VOICE", f"Lưu ý khi nạp sớm Model OmniVoice GPU: {ee}")
            omni_loaded = getattr(self.voice_service, "model", None) is not None
            log_info(
                "VOICE",
                f"✅ [VOICESTUDIO GPU] Chế độ In-Process (Port 3900: {'ONLINE' if server_ok else 'OFF - Tiết kiệm RAM'}) "
                f"& trạng thái Model Clone Giọng GPU: {'READY' if omni_loaded else 'STANDBY'}!",
            )
        except Exception as e:
            log_warn("VOICE", f"Lưu ý khi khởi động sớm VoiceStudio: {e}")

    def activate_gpu_voice_server(
        self, server_mode: Optional[str] = None
    ) -> Dict[str, Any]:
        """Kích hoạt VoiceStudio CUDA GPU In-Process để clone giọng từ Kho_Voice."""
        saved_cfg = save_voice_config(
            {"active_gpu_server": "omnivoice_gpu", "engine_mode": "voicestudio"}
        )
        try:
            if os.environ.get("VOICESTUDIO_ENABLE_DAEMON") == "1":
                self.voice_service.ensure_voicestudio_server_running(port=3900)
            self.voice_service._ensure_engine()
        except Exception:
            pass
        omni_loaded = getattr(self.voice_service, "model", None) is not None
        return {
            "active_gpu_server": "omnivoice_gpu",
            "engine_mode": "voicestudio",
            "omnivoice_loaded": omni_loaded,
            "voicestudio_server_online": omni_loaded
            or self.voice_service.is_voicestudio_server_alive(3900),
            "selected_preset_id": saved_cfg.get(
                "selected_preset_id", "04_mx_ong_gia_padre_implacable"
            ),
            "voices": self.voice_service.list_kho_voices(),
        }

    def set_job_status_callback(self, cb: Callable[[str, str, str], None]):
        """Đăng ký callback(ma_id, status_code, step_text) để đồng bộ trạng thái sang ADASScriptEngine."""
        self.job_status_callback = cb

    def _update_job_card_status(
        self,
        proj_name: str,
        status_code: str,
        step_text: str,
        extra: Optional[Dict[str, Any]] = None,
    ):
        if self.job_status_callback:
            try:
                self.job_status_callback(proj_name, status_code, step_text, extra)
            except TypeError:
                try:
                    self.job_status_callback(proj_name, status_code, step_text)
                except Exception:
                    pass
            except Exception:
                pass

    def subscribe(self, callback: Callable[[Dict[str, Any]], None]):
        self.subscribers.append(callback)

    def _set_project_live_detail(
        self,
        proj_name: str,
        stage: str,
        stage_label: str,
        progress: float,
        detail: str,
        job_num: int = 0,
    ):
        now_ts = time.time()
        with self.lock:
            prev = self.active_jobs_detail.get(proj_name) or {}
            start_ts = float(prev.get("started_at") or now_ts)
            j_num = int(job_num or prev.get("job_num") or 0)
            self.active_jobs_detail[proj_name] = {
                "project_name": proj_name,
                "job_num": j_num,
                "stage": stage,
                "stage_label": stage_label,
                "progress": round(float(progress), 1),
                "detail": detail,
                "started_at": start_ts,
                "elapsed_seconds": max(0, int(now_ts - start_ts)),
            }

    def _get_sorted_active_jobs_locked(self) -> List[Dict[str, Any]]:
        now_ts = time.time()
        items: List[Dict[str, Any]] = []
        for info in self.active_jobs_detail.values():
            entry = dict(info)
            entry["elapsed_seconds"] = max(
                0, int(now_ts - float(entry.get("started_at") or now_ts))
            )
            items.append(entry)
        items.sort(
            key=lambda x: (
                int(x.get("job_num") or 999999),
                str(x.get("project_name") or ""),
            )
        )
        return items

    def _notify(
        self,
        message: str = "",
        progress: Optional[float] = None,
        stage: Optional[str] = None,
    ):
        self._ensure_hot_reload_compat()
        hw = self.resource_balancer.get_metrics(force_refresh=False)
        with self.lock:
            if message:
                self.state["message"] = message
            if progress is not None:
                self.state["progress"] = progress
            if stage is not None:
                self.state["stage"] = stage
            if self.is_running:
                self.state["elapsed_seconds"] = int(
                    time.time() - self.state["start_time"]
                )
            self.state["hardware_load"] = hw
            self.state["active_jobs"] = self._get_sorted_active_jobs_locked()
            self.state["active_count"] = len(self.active_jobs_detail)
            self.state["pending_count"] = len(self.pending_jobs)
            self.state["completed_count"] = len(self.state.get("results") or [])
            snapshot = dict(self.state)

        for cb in self.subscribers:
            try:
                cb(snapshot)
            except Exception:
                pass

    def get_state(self) -> Dict[str, Any]:
        self._ensure_hot_reload_compat()
        hw = self.resource_balancer.get_metrics(force_refresh=False)
        with self.lock:
            if self.is_running:
                self.state["elapsed_seconds"] = int(
                    time.time() - self.state["start_time"]
                )
            self.state["hardware_load"] = hw
            self.state["active_jobs"] = self._get_sorted_active_jobs_locked()
            self.state["active_count"] = len(self.active_jobs_detail)
            self.state["pending_count"] = len(self.pending_jobs)
            self.state["completed_count"] = len(self.state.get("results") or [])
            return dict(self.state)

    def stop(self):
        with self.lock:
            self.should_stop = True
            self.pending_jobs.clear()
            self.active_jobs_detail.clear()
        try:
            from channels.padre_mx.backend.renderer import terminate_active_ffmpeg_processes

            terminate_active_ffmpeg_processes()
        except Exception:
            pass
        log_warn(
            "Đã nhận lệnh dừng dây chuyền sản xuất Video từ người dùng.",
            category="RENDER",
        )
        self._notify("🛑 Đang dừng dây chuyền sản xuất Video...", stage="stopped")

    def start_batch_production_async(
        self,
        jobs: List[Dict[str, Any]],
        output_dir: Optional[str] = None,
        channel_name: str = ".",
        resolution: str = "1920x1080",
        fps: int = 24,
        stock_selection: str = "auto_unique",
        bgm_path: Optional[str] = None,
        bgm_volume: float = 0.08,
        delete_used_stocks: bool = True,
        auto_ensure_stock_hours: bool = True,
        target_stock_hours: float = 30.0,
        voice_config: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Bắt đầu chạy danh sách kịch bản hoặc tự động bơm thẳng vào Pool Đa Luồng nếu dây chuyền đang chạy!
        Nếu có `voice_config` truyền từ giao diện xuống, lưu và áp dụng ngay lập tức 100%.
        """
        self._ensure_hot_reload_compat()
        if not jobs:
            return False

        # Đồng bộ chế độ hiệu suất (70% 3 luồng hoặc 100% 5 luồng) trực tiếp từ giao diện nếu có gửi kèm
        if isinstance(voice_config, dict) and voice_config.get("performance_mode") in (
            "full_100",
            "work_70",
        ):
            self.set_performance_mode(voice_config["performance_mode"], persist=True)

        # Lưu cấu hình Voice mới nhất từ giao diện ngay khi bấm Render
        if isinstance(voice_config, dict) and voice_config:
            clean_vcfg = {
                k: v for k, v in voice_config.items() if k != "performance_mode"
            }
            saved_vcfg = save_voice_config(clean_vcfg)
            log_info(
                "VOICE",
                f"🎙️ [RENDER SYNC] Áp dụng cấu hình Voice trực tiếp từ giao diện: "
                f"{saved_vcfg.get('selected_preset_id')} (Server={saved_vcfg.get('active_gpu_server')}, Speed={saved_vcfg.get('speedScale')}x, Pitch={saved_vcfg.get('pitchScale')})",
            )
        else:
            saved_vcfg = load_voice_config()

        for j in jobs:
            if not isinstance(j.get("voice_config"), dict):
                j["voice_config"] = dict(saved_vcfg)

        with self.lock:
            if self.is_running:
                existing_names = {
                    j.get("name") for j in self.pending_jobs if j.get("name")
                } | set(self.active_projects)
                added_cnt = 0
                for j in jobs:
                    jname = j.get("name")
                    if jname and jname not in existing_names:
                        self.pending_jobs.append(j)
                        existing_names.add(jname)
                        added_cnt += 1
                if added_cnt > 0:
                    self.state["batch_total"] = (
                        self.state.get("batch_total", 1) + added_cnt
                    )
                    log_info(
                        f"⚡ [AUTO-BALANCER] Đã thêm {added_cnt} video vào Pool Đa Luồng (Tổng hàng đợi: {self.state['batch_total']}). Bộ điều phối sẽ tự động đẩy lên ~90% GPU/CPU!",
                        category="RENDER",
                    )
                return True

            self.is_running = True
            self.should_stop = False
            self.pending_jobs = list(jobs)
            self.active_projects.clear()
            run_id = int(getattr(self, "_batch_run_id", 0)) + 1
            self._batch_run_id = run_id

            save_base = (
                Path(output_dir)
                if output_dir and output_dir.strip()
                else self.default_projects_dir
            )
            save_base.mkdir(parents=True, exist_ok=True)

            first_name = jobs[0].get("name", "video_01")
            self.state = {
                "status": "running",
                "stage": "init",
                "progress": 1.0,
                "message": f"⚡ Khởi động Bộ Điều Phối Đa Luồng (Mục tiêu ~90% GPU/CPU) cho {len(jobs)} video...",
                "batch_total": len(jobs),
                "batch_current": 1,
                "current_project": first_name,
                "start_time": time.time(),
                "elapsed_seconds": 0,
                "results": [],
                "error": None,
                "hardware_load": self.resource_balancer.get_metrics(force_refresh=True),
            }

        log_info(
            f"🚀 Khởi chạy Bộ Điều Phối Đa Luồng (Auto-Scale 90% GPU/CPU) cho {len(jobs)} dự án "
            f"(Độ phân giải: {resolution}, FPS: {fps}, Voice: {saved_vcfg.get('selected_preset_id')} {saved_vcfg.get('speedScale')}x).",
            category="RENDER",
        )

        thread = threading.Thread(
            target=self._run_batch,
            args=(
                save_base,
                channel_name,
                resolution,
                fps,
                stock_selection,
                bgm_path,
                bgm_volume,
                delete_used_stocks,
                auto_ensure_stock_hours,
                target_stock_hours,
                run_id,
            ),
            daemon=True,
        )
        thread.start()
        return True

    def _resolve_active_storage_dirs(
        self, save_base: Optional[Path] = None
    ) -> tuple[Path, Path]:
        """
        Luôn phân tách rõ ràng:
        1. `base_proj_root` (`Folder Project` đã chọn): Nơi lưu Kịch bản + toàn bộ file Voice & Phụ đề (`assets/`).
        2. `final_base_root` (`Nơi Chứa Video Cuối` / `VIDEO XONG`): Chỉ nhận Video MP4 khi đã Render hoàn thiện 100%.
        """
        proj_root: Optional[Path] = None
        final_root: Optional[Path] = None

        adas_ref = getattr(self, "adas_engine", None)
        if adas_ref is not None:
            if getattr(adas_ref, "projects_dir", None):
                proj_root = Path(adas_ref.projects_dir)
            if getattr(adas_ref, "final_video_dir", None):
                final_root = Path(adas_ref.final_video_dir)
            if getattr(adas_ref, "ssd_staging_dir", None):
                self.ssd_staging_dir = Path(adas_ref.ssd_staging_dir)
            if hasattr(adas_ref, "use_ssd_staging"):
                self.use_ssd_staging = bool(adas_ref.use_ssd_staging)

        for cfg_cand in (
            self.root_dir / "config" / "storage_paths.json",
            self.root_dir / "app" / "storage_paths.json",
            self.root_dir / "config" / "config.json",
        ):
            if cfg_cand.exists():
                try:
                    raw_cfg = json.loads(cfg_cand.read_text(encoding="utf-8"))
                    if not proj_root and raw_cfg.get("projects_dir"):
                        proj_root = Path(str(raw_cfg["projects_dir"]).strip())
                    if not final_root and raw_cfg.get("final_video_dir"):
                        final_root = Path(str(raw_cfg["final_video_dir"]).strip())
                except Exception:
                    pass

        if not proj_root:
            curr_p = getattr(self, "projects_dir", None)
            if curr_p and (not save_base or Path(curr_p) != Path(save_base)):
                proj_root = Path(curr_p)
            else:
                proj_root = self.default_projects_dir

        if not final_root:
            if save_base:
                final_root = Path(save_base)
            elif getattr(self, "final_video_dir", None):
                final_root = Path(self.final_video_dir)
            else:
                final_root = proj_root

        self.projects_dir = proj_root
        self.final_video_dir = final_root
        return proj_root, final_root

    def _synthesize_project_voice(
        self,
        proj_name: str,
        script_text: str,
        assets_dir: Path,
        v_cfg: Dict[str, Any],
        voice_cb: Callable[[float, str], None],
    ) -> Dict[str, Any]:
        """Tổng hợp Voice & Subtitles bằng VoiceStudio Clone Giọng (Kho_Voice/)."""
        preset_id = str(
            v_cfg.get("selected_preset_id") or "04_mx_ong_gia_padre_implacable"
        )
        ref_wav_name = str(v_cfg.get("ref_wav") or preset_id)
        current_sig = compute_voice_signature(v_cfg)

        log_info(
            f"🧬 [VOICESTUDIO CLONE GPU] Tổng hợp giọng Clone [{preset_id}] cho '{proj_name}'...",
            category="VOICE",
            project_id=proj_name,
        )
        voice_started_at = time.time()
        res = self.voice_service.generate_full_voice_and_subtitles(
            script_text=script_text,
            output_dir=assets_dir,
            ref_voice=ref_wav_name,
            progress_callback=voice_cb,
        )
        self._note_voice_performance(proj_name, res, time.time() - voice_started_at)
        try:
            (assets_dir / "voice_signature.json").write_text(
                json.dumps(
                    {
                        "signature": current_sig,
                        "selected_preset_id": preset_id,
                        "engine_mode": "voicestudio",
                        "ref_wav": ref_wav_name,
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass
        return res

    def _note_voice_performance(
        self, proj_name: str, voice_res: Any, elapsed_sec: float
    ) -> None:
        try:
            audio_sec = float((voice_res or {}).get("total_duration") or 0.0)
            device = str(getattr(self.voice_service, "device", "") or "unknown")
            self.__dict__.setdefault("_voice_perf_by_project", {})[proj_name] = {
                "sec": round(elapsed_sec, 1),
                "audio_sec": round(audio_sec, 1),
                "speed_x": round(audio_sec / max(0.001, elapsed_sec), 2),
                "device": device,
            }
        except Exception:
            pass

    def _sample_agent_cpu_seconds(self) -> Optional[float]:
        """Đo tổng CPU đã dùng của Antigravity để biết nó có tranh tải với render không."""
        if os.name != "nt":
            return None
        try:
            res = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-Process -Name Antigravity,language_server -ErrorAction SilentlyContinue | Measure-Object CPU -Sum).Sum",
                ],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=0x08000000,
            )
            text = (res.stdout or "").strip().replace(",", ".")
            return float(text) if text else 0.0
        except Exception:
            return None

    def _begin_render_perf_sample(self) -> Dict[str, Any]:
        sample: Dict[str, Any] = {"started_at": time.time()}
        try:
            sample["cpu_times"] = self.resource_balancer._read_win_cpu_times()
            sample["agent_cpu_sec"] = self._sample_agent_cpu_seconds()
            sample["concurrent"] = int(getattr(self, "active_ffmpeg_jobs", 1) or 1)
        except Exception:
            pass
        return sample

    def _record_render_performance(
        self,
        proj_name: str,
        channel_key: str,
        render_res: Any,
        sample: Dict[str, Any],
    ) -> None:
        """Ghi tốc độ, bộ mã hóa và mức tranh tải; không bao giờ làm hỏng video đã render xong."""
        try:
            from channels.padre_mx.backend.logger_service import (
                build_render_slowdown_hints,
                record_render_performance,
            )

            result = render_res if isinstance(render_res, dict) else {}
            wall_sec = max(0.001, time.time() - float(sample.get("started_at", time.time())))
            cores = os.cpu_count() or 1
            system_cpu = None
            cpu_start = sample.get("cpu_times")
            cpu_end = self.resource_balancer._read_win_cpu_times()
            if cpu_start and cpu_end:
                idle_delta = cpu_end[0] - cpu_start[0]
                total_delta = (cpu_end[1] - cpu_start[1]) + (cpu_end[2] - cpu_start[2])
                if total_delta > 0:
                    system_cpu = round((1.0 - idle_delta / float(total_delta)) * 100.0, 1)
            agent_cpu = None
            agent_start = sample.get("agent_cpu_sec")
            agent_end = self._sample_agent_cpu_seconds()
            if agent_start is not None and agent_end is not None:
                agent_cpu = round(
                    max(0.0, agent_end - agent_start) / (wall_sec * cores) * 100.0, 1
                )
            concurrent = max(
                int(sample.get("concurrent") or 1),
                int(getattr(self, "active_ffmpeg_jobs", 1) or 1),
            )
            voice = self.__dict__.get("_voice_perf_by_project", {}).pop(proj_name, None)
            entry = {
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "project": proj_name,
                "channel_key": channel_key,
                "video_sec": round(float(result.get("duration") or 0.0), 1),
                "render_total_sec": round(float(result.get("render_time") or wall_sec), 1),
                "encoder": result.get("encoder"),
                "encode_speed_x": result.get("encode_speed_x"),
                "encoded_sec": result.get("encoded_sec"),
                "nvenc_retries": result.get("nvenc_retries", 0),
                "cpu_fallback": bool(result.get("cpu_fallback")),
                "encoder_events": result.get("encoder_events") or [],
                "green_cache": result.get("green_cache_mode"),
                "voice": voice,
                "python": Path(sys.executable).parent.name,
                "performance_mode": getattr(self, "performance_mode", "full_100"),
                "system_cpu_pct": system_cpu,
                "agent_cpu_pct": agent_cpu,
                "concurrent_renders": concurrent,
            }
            hints = build_render_slowdown_hints(entry)
            entry["slowdown_hints"] = hints
            record_render_performance(entry)
            voice_text = (
                f" | Voice {voice['speed_x']}x trên {voice['device']}" if voice else ""
            )
            cpu_text = f" | CPU {system_cpu:.0f}%" if system_cpu is not None else ""
            agent_text = f", Antigravity {agent_cpu:.0f}%" if agent_cpu is not None else ""
            message = (
                f"📊 Hiệu năng '{proj_name}': Render {entry['encode_speed_x']}x bằng "
                f"{str(entry['encoder']).upper()}{voice_text}{cpu_text}{agent_text}"
            )
            if hints:
                log_warn(
                    f"{message} | Có thể chậm do: {'; '.join(hints)}",
                    category="RENDER",
                    project_id=proj_name,
                )
            else:
                log_info(message, category="RENDER", project_id=proj_name)
        except Exception as e_perf:
            log_warn(
                f"Không ghi được log hiệu năng: {e_perf}",
                category="RENDER",
                project_id=proj_name,
            )

    def _run_batch(
        self,
        save_base: Path,
        channel_name: str,
        resolution: str,
        fps: int,
        stock_selection: str,
        bgm_path: Optional[str],
        bgm_volume: float,
        delete_used_stocks: bool = False,
        auto_ensure_stock_hours: bool = False,
        target_stock_hours: float = 30.0,
        batch_run_id: Optional[int] = None,
    ):
        completed_results: List[Dict[str, Any]] = []
        failed_projects: List[str] = []
        allocated_stock_ids: set[str] = set()
        job_counter = 0
        progress_map: Dict[str, float] = {}

        try:
            # Đồng bộ chế độ nguồn Stock nếu người dùng chọn từ giao diện (chỉ cần khi có job Render MP4)
            has_render_job = any(
                not bool(j.get("voice_only", False)) for j in self.pending_jobs
            )
            if has_render_job:
                if stock_selection in ("auto_download", "local_available"):
                    self.stock_manager.set_stock_source_mode(stock_selection)
                # Quét nhanh kho Stock có sẵn; KHÔNG chặn đồng bộ trước Voice để các job bắt đầu Voice AI ngay lập tức
                st_info = self.stock_manager.scan_and_update_inventory()
                active_stock_mode = self.stock_manager.get_stock_source_mode()
                if (
                    active_stock_mode == "auto_download"
                    and auto_ensure_stock_hours
                    and float(st_info.get("available_raw_hours", 0.0)) < 0.5
                ):
                    log_info(
                        f"🌐 [Chế độ 1: Stock Tải Về] Kho STOOK hiện có {st_info.get('available_raw_hours', 0.0)}h. Ưu tiên chạy Voice AI trước và tự tải bù Stock ngay trước bước ghép MP4 (không chặn chờ trước Voice).",
                        category="STOCK",
                    )

            def _update_overall_progress(latest_msg: str, stage_name: str):
                with self.lock:
                    total_j = max(1, self.state.get("batch_total", 1))
                    sum_pct = sum(progress_map.values())
                    overall = min(99.5, max(1.0, round(sum_pct / float(total_j), 1)))
                    active_cnt = len(self.active_projects)
                    done_cnt = len(completed_results)
                    pend_cnt = len(self.pending_jobs)
                hw = self.resource_balancer.get_metrics(force_refresh=False)
                summary_header = (
                    f"⚡ Đa luồng đang chạy: {active_cnt} video song song • "
                    f"Đã xong: {done_cnt}/{total_j} video (Chờ: {pend_cnt}) | "
                    f"GPU {hw['gpu_percent']:.0f}% • CPU {hw['cpu_percent']:.0f}%"
                )
                self._notify(summary_header, overall, stage_name)

            def _process_single_job(job: Dict[str, Any], job_num: int):
                import shutil

                proj_name = (
                    job.get("name")
                    or f"drama_nhat_{time.strftime('%Y%m%d_%H%M%S')}_{job_num}"
                )
                proj_name = "".join(
                    c if c.isalnum() or c in "-_" else "_" for c in proj_name
                ).strip("_")
                script_text = (job.get("script_text") or "").strip()

                base_proj_root, final_base_root = self._resolve_active_storage_dirs(
                    save_base
                )
                proj_dir = base_proj_root / proj_name
                final_proj_dir = final_base_root / proj_name
                final_renders_dir = final_proj_dir

                use_ssd = bool(getattr(self, "use_ssd_staging", True))
                ssd_root = Path(
                    getattr(self, "ssd_staging_dir", None)
                    or (
                        Path(
                            os.environ.get("LOCALAPPDATA")
                            or (Path.home() / "AppData" / "Local")
                        )
                        / "StudioTongHop_Mexico"
                        / "SSD_Render_Staging"
                    )
                )
                ssd_proj_dir = ssd_root / proj_name
                ssd_assets_dir = ssd_proj_dir / "assets"

                with self.lock:
                    self._ensure_hot_reload_compat()
                    self.active_projects.add(proj_name)
                    self.active_job_map[proj_name] = {"job": job, "job_num": job_num}
                    self.state["current_project"] = ", ".join(
                        sorted(self.active_projects)
                    )
                    progress_map[proj_name] = 1.0
                self._set_project_live_detail(
                    proj_name=proj_name,
                    stage="init",
                    stage_label="🚀 Khởi tạo",
                    progress=1.0,
                    detail="Đang đọc kịch bản & khởi tạo luồng sản xuất...",
                    job_num=job_num,
                )
                _update_overall_progress("", "init")

                try:
                    if not script_text:
                        for cand_script in (
                            proj_dir / "script_clean.txt",
                            proj_dir / f"{proj_name}_KICH_BAN.txt",
                            proj_dir / "renders" / f"{proj_name}_KICH_BAN.txt",
                            proj_dir / "script.txt",
                            final_proj_dir / f"{proj_name}_KICH_BAN.txt",
                            final_proj_dir / "script_clean.txt",
                            final_proj_dir / "renders" / f"{proj_name}_KICH_BAN.txt",
                        ):
                            if cand_script.exists():
                                try:
                                    script_text = cand_script.read_text(
                                        encoding="utf-8"
                                    ).strip()
                                    if script_text:
                                        break
                                except Exception:
                                    pass

                    if not script_text:
                        msg_skip = f"Bỏ qua '{proj_name}' vì chưa có nội dung kịch bản tiếng Nhật."
                        log_warn(msg_skip, category="RENDER", project_id=proj_name)
                        self._update_job_card_status(
                            proj_name, "ERROR", f"❌ {msg_skip}"
                        )
                        with self.lock:
                            failed_projects.append(f"{proj_name}: Chưa có kịch bản")
                            progress_map[proj_name] = 100.0
                        return

                    # Quét và xóa tự động 100% các dòng [LOCKED_TITLE] / Metadata bị rò rỉ trước khi tạo Voice & Render Video
                    cleaned_script_text, leaked_lines = (
                        strip_leaked_titles_and_metadata(script_text)
                    )
                    if leaked_lines:
                        script_text = cleaned_script_text
                        sample_leak = " | ".join(
                            [
                                str(
                                    ln[1]
                                    if isinstance(ln, (tuple, list)) and len(ln) > 1
                                    else ln
                                )[:55]
                                for ln in leaked_lines[:2]
                            ]
                        )
                        log_warn(
                            f"🛡️ [Agent Kiểm Tra Kịch Bản] Đã phát hiện & xóa tự động {len(leaked_lines)} dòng [LOCKED_TITLE]/Metadata bị rò rỉ trong '{proj_name}' trước khi tạo Voice/Video: {sample_leak}",
                            category="RENDER",
                            project_id=proj_name,
                        )
                        try:
                            for clean_target in (
                                proj_dir / "script_clean.txt",
                                proj_dir / "renders" / f"{proj_name}_KICH_BAN.txt",
                                proj_dir / "part_a.txt",
                                proj_dir / "part_b.txt",
                                proj_dir / "part_c.txt",
                            ):
                                if clean_target.exists():
                                    ct_raw = clean_target.read_text(
                                        encoding="utf-8", errors="ignore"
                                    )
                                    ct_clean, ct_rem = strip_leaked_titles_and_metadata(
                                        ct_raw
                                    )
                                    if ct_rem and ct_clean:
                                        clean_target.write_text(
                                            ct_clean, encoding="utf-8"
                                        )
                        except Exception:
                            pass

                    # Xác định channel_key của dự án hiện tại (`padre_mx` hoặc `homeless`) để tự động đồng bộ Giọng đọc + Preview Layout riêng của từng Key
                    from channels.padre_mx.backend.logger_service import (
                        get_license_manager,
                        normalize_channel_key,
                    )

                    raw_job_ck = job.get("channel_key")
                    if not raw_job_ck:
                        for info_cand in (
                            proj_dir / "idea_info.json",
                            final_proj_dir / "idea_info.json",
                        ):
                            if info_cand.exists():
                                try:
                                    info_obj = json.loads(
                                        info_cand.read_text(encoding="utf-8")
                                    )
                                    if isinstance(info_obj, dict) and info_obj.get(
                                        "channel_key"
                                    ):
                                        raw_job_ck = info_obj.get("channel_key")
                                        break
                                except Exception:
                                    pass
                    if not raw_job_ck:
                        try:
                            raw_job_ck = get_license_manager().get_active_channel_key()
                        except Exception:
                            raw_job_ck = "padre_mx"
                    job_channel_key = normalize_channel_key(raw_job_ck)

                    # CHỐT CHẶN BẮT BUỘC TRƯỚC VOICE & RENDER: Chỉ cần THUMBNAIL-NENXANH.png khi dùng nhân vật nền xanh (không bắt buộc THUMBNAIL.png 16:9)!
                    import channels.padre_mx.backend.renderer as _renderer_preq_mod

                    preq_early = _renderer_preq_mod.check_render_thumbnail_prerequisites(
                        proj_dir=proj_dir,
                        final_proj_dir=final_proj_dir,
                        proj_name=proj_name,
                        channel_key=job_channel_key,
                        thumb_mode=job.get("thumb_mode"),
                        require_main_thumb=False,
                    )
                    has_local_profiles = (self.root_dir / "config" / "browser_profiles").exists()
                    if (
                        not preq_early.get("ok")
                        and has_local_profiles
                        and not getattr(self, "disable_auto_thumb_failover", False)
                    ):
                        # Nếu trên máy có nick ChatGPT đang đăng nhập hợp lệ -> tự mở vẽ bù ảnh nền xanh thiếu tuần tự rồi render luôn
                        try:
                            from channels.padre_mx.backend.adas_script_engine import (
                                ADASScriptEngine,
                                ensure_all_saved_chatgpt_accounts_open,
                                get_provider_logged_accounts,
                            )

                            logged_raw = ensure_all_saved_chatgpt_accounts_open(
                                run_hidden=False, open_browsers_now=False
                            )
                            logged_now = (
                                logged_raw.get("logged_in")
                                if isinstance(logged_raw, dict)
                                else logged_raw
                            )
                            gem_logged_now, _ = get_provider_logged_accounts(
                                "gemini_web", force_refresh=False
                            )
                            if logged_now or gem_logged_now:
                                missing_now = ", ".join(
                                    preq_early.get("missing") or ["THUMBNAIL-NENXANH.png"]
                                )
                                log_info(
                                    f"[{proj_name}] 🎨 Phát hiện thiếu {missing_now} trước Voice/Render -> Tự động gọi AI vẽ bù...",
                                    category="RENDER",
                                    project_id=proj_name,
                                )
                                self._update_job_card_status(
                                    proj_name,
                                    "VIDEO_RENDERING",
                                    f"🎨 Đang tự vẽ bù {missing_now} trước khi Render...",
                                )
                                thumb_fill_lock = getattr(
                                    self, "_auto_thumb_fill_lock", None
                                )
                                if thumb_fill_lock is None:
                                    thumb_fill_lock = threading.Lock()
                                    self._auto_thumb_fill_lock = thumb_fill_lock
                                with thumb_fill_lock:
                                    eng_auto_th = ADASScriptEngine(root_dir=self.root_dir)
                                    eng_auto_th.ensure_project_thumbnail_with_failover_sync(
                                        proj_name,
                                        max_failover_rounds=2,
                                        thumb_mode="green_only" if preq_early.get("requires_green") else job.get("thumb_mode"),
                                        ai_provider=job.get("ai_provider") or ("gemini_web" if (gem_logged_now and not logged_now) else None),
                                    )
                                preq_early = _renderer_preq_mod.check_render_thumbnail_prerequisites(
                                    proj_dir=proj_dir,
                                    final_proj_dir=final_proj_dir,
                                    proj_name=proj_name,
                                    channel_key=job_channel_key,
                                    thumb_mode=job.get("thumb_mode"),
                                    require_main_thumb=False,
                                )
                        except Exception as e_auto_th:
                            log_warn(
                                "RENDER",
                                f"[{proj_name}] Không thể tự vẽ bù ảnh trước Render: {e_auto_th}",
                                project_id=proj_name,
                            )

                    if not preq_early.get("ok"):
                        missing_early = ", ".join(
                            preq_early.get("missing") or ["THUMBNAIL-NENXANH.png"]
                        )
                        msg_preq = (
                            f"⛔ KHÔNG RENDER MP4: Thiếu {missing_early} "
                            f"(Key={job_channel_key.upper()}). Bắt buộc phải có ảnh nhân vật nền xanh trước khi Render!"
                        )
                        log_error(
                            f"[{proj_name}] {msg_preq}",
                            category="RENDER",
                            project_id=proj_name,
                        )
                        self._update_job_card_status(
                            proj_name,
                            "ERROR",
                            f"⛔ Không Render MP4: Thiếu {missing_early}",
                            extra={"has_thumbnail": False},
                        )
                        with self.lock:
                            failed_projects.append(f"{proj_name}: Thiếu {missing_early}")
                            progress_map[proj_name] = 100.0
                        return

                    # Luôn đọc cấu hình Voice mới nhất (ưu tiên cấu hình đi kèm job hoặc vừa chọn trên UI)
                    v_cfg = load_voice_config()
                    if (
                        isinstance(job.get("voice_config"), dict)
                        and job["voice_config"]
                    ):
                        v_cfg.update(job["voice_config"])

                    # Tự động chọn đúng Voice Clone tương ứng với `job_channel_key` khi chạy lô đa key (ví dụ 10 MXC + 10 Homeless + 10 Mafia)
                    cur_preset_low = str(
                        v_cfg.get("selected_preset_id") or ""
                    ).lower()
                    if job_channel_key == "homeless":
                        hl_voice_wav = (
                            Path(self.root_dir) / "Kho_Voice" / "homeless" / "sample.wav"
                        )
                        if hl_voice_wav.exists() and (
                            not cur_preset_low
                            or cur_preset_low == "mafia"
                            or "mx" in cur_preset_low
                            or "mexico" in cur_preset_low
                            or "ernesto" in cur_preset_low
                        ):
                            v_cfg["selected_preset_id"] = "homeless"
                            v_cfg["ref_wav"] = "homeless"
                            v_cfg["language"] = "en"
                    elif job_channel_key == "mafia":
                        mf_voice_wav = (
                            Path(self.root_dir) / "Kho_Voice" / "mafia" / "sample.wav"
                        )
                        if mf_voice_wav.exists() and (
                            not cur_preset_low
                            or cur_preset_low == "homeless"
                            or "mx" in cur_preset_low
                            or "mexico" in cur_preset_low
                            or "ernesto" in cur_preset_low
                        ):
                            v_cfg["selected_preset_id"] = "mafia"
                            v_cfg["ref_wav"] = "mafia"
                            v_cfg["language"] = "en"
                    elif job_channel_key == "padre_mx" and cur_preset_low in (
                        "homeless",
                        "mafia",
                    ):
                        v_cfg["selected_preset_id"] = (
                            "04_mx_ong_gia_padre_implacable"
                        )
                        v_cfg["ref_wav"] = "04_mx_ong_gia_padre_implacable"
                        v_cfg["language"] = "es"

                    current_sig = compute_voice_signature(v_cfg)
                    preset_id = str(v_cfg.get("selected_preset_id") or "Drama")
                    speed_val = float(v_cfg.get("speedScale", 0.97))

                    log_info(
                        f"🎬 [LUỒNG #{job_num} • KEY={job_channel_key.upper()}] Bắt đầu xử lý '{proj_name}' ({len(script_text):,} chữ) với giọng [{preset_id} • {speed_val}x] "
                        f"| Voice tại Folder Project: {proj_dir / 'assets'} -> Đích lưu trữ cuối: {final_proj_dir}",
                        category="RENDER",
                        project_id=proj_name,
                    )
                    self._update_job_card_status(
                        proj_name,
                        "VIDEO_RENDERING",
                        f"🎙️ Đang chuẩn bị tạo Voice GPU [{preset_id} • {speed_val}x]...",
                    )

                    proj_dir.mkdir(parents=True, exist_ok=True)
                    assets_dir = proj_dir / "assets"
                    assets_dir.mkdir(parents=True, exist_ok=True)
                    renders_dir = proj_dir / "renders"
                    if not (proj_dir / "script_clean.txt").exists():
                        (proj_dir / "script_clean.txt").write_text(
                            script_text, encoding="utf-8"
                        )
                    if (proj_dir / "script.txt").exists() and (
                        proj_dir / "script_clean.txt"
                    ).exists():
                        try:
                            (proj_dir / "script.txt").unlink()
                        except Exception:
                            pass

                    # Nếu trước đó có file Voice bị lưu nhầm ở Nơi Chứa Video Cuối (VIDEO XONG) hoặc SSD Staging cũ,
                    # tự động thu hồi 100% về đúng Folder Project (proj_dir / 'assets') và dọn sạch thư mục thừa ở VIDEO XONG!
                    for legacy_assets in (
                        (final_proj_dir / "assets")
                        if final_proj_dir.resolve() != proj_dir.resolve()
                        else None,
                        ssd_assets_dir
                        if ssd_assets_dir.resolve() != assets_dir.resolve()
                        else None,
                    ):
                        if legacy_assets and legacy_assets.exists():
                            try:
                                for item in legacy_assets.iterdir():
                                    dest_item = assets_dir / item.name
                                    if item.is_dir():
                                        shutil.copytree(
                                            item, dest_item, dirs_exist_ok=True
                                        )
                                    elif (
                                        not dest_item.exists()
                                        or item.stat().st_size
                                        > dest_item.stat().st_size
                                    ):
                                        shutil.copy2(item, dest_item)
                                shutil.rmtree(legacy_assets, ignore_errors=True)
                            except Exception:
                                pass

                    if (
                        final_proj_dir.resolve() != proj_dir.resolve()
                        and final_proj_dir.exists()
                    ):
                        if not (final_proj_dir / f"{proj_name}_master.mp4").exists() and not (
                            final_proj_dir / "renders" / f"{proj_name}_master.mp4"
                        ).exists():
                            try:
                                legacy_fin_ren = final_proj_dir / "renders"
                                if legacy_fin_ren.exists() and not any(
                                    legacy_fin_ren.iterdir()
                                ):
                                    legacy_fin_ren.rmdir()
                                if final_proj_dir.exists() and not any(
                                    final_proj_dir.iterdir()
                                ):
                                    final_proj_dir.rmdir()
                            except Exception:
                                pass

                    # ==========================================================
                    # GIAI ĐOẠN 1: TẠO VOICE GPU & SUBTITLES TRỰC TIẾP TẠI FOLDER PROJECT (assets_dir)
                    # ==========================================================
                    existing_master_wav = assets_dir / "master_voice.wav"
                    existing_srt = assets_dir / "subtitles.srt"
                    existing_ts = assets_dir / "TIMESTAMPS.txt"
                    sig_file = assets_dir / "voice_signature.json"

                    saved_sig = ""
                    if sig_file.exists():
                        try:
                            saved_sig = json.loads(
                                sig_file.read_text(encoding="utf-8")
                            ).get("signature", "")
                        except Exception:
                            saved_sig = ""

                    # Kiểm tra xem subtitles.srt cũ có bị dính LOCKED_TITLE / SELECTED_TITLE không
                    srt_has_leaked_meta = False
                    if existing_srt.exists():
                        try:
                            srt_txt_check = existing_srt.read_text(
                                encoding="utf-8", errors="ignore"
                            )
                            if (
                                "LOCKED_TITLE" in srt_txt_check
                                or "SELECTED_TITLE" in srt_txt_check
                                or "日本語脚本" in srt_txt_check
                            ):
                                srt_has_leaked_meta = True
                                log_warn(
                                    f"🛡️ [{proj_name}] Phát hiện phụ đề/voice cũ có chứa [LOCKED_TITLE]/Metadata -> Tự động ghép lại Voice & Phụ đề sạch!",
                                    category="VOICE",
                                    project_id=proj_name,
                                )
                        except Exception:
                            pass

                    # Chỉ tái sử dụng master_voice.wav nếu CÙNG CHỮ KÝ GIỌNG (hoặc chưa có file chữ ký), KHÔNG dính LOCKED_TITLE VÀ đủ thời lượng tương ứng độ dài kịch bản!
                    reuse_wav_dur = 0.0
                    min_expected_wav_dur = (
                        max(120.0, float(len(script_text)) * 0.08)
                        if len(script_text) >= 5000
                        else 15.0
                    )
                    if (
                        existing_master_wav.exists()
                        and existing_master_wav.stat().st_size > 500_000
                        and existing_srt.exists()
                        and existing_srt.stat().st_size > 200
                        and not srt_has_leaked_meta
                        and not leaked_lines
                        and (not saved_sig or saved_sig == current_sig)
                        and not job.get("force_regenerate_voice")
                    ):
                        try:
                            import wave

                            with wave.open(str(existing_master_wav), "rb") as wf:
                                reuse_wav_dur = wf.getnframes() / float(
                                    wf.getframerate() or 24000
                                )
                        except Exception:
                            reuse_wav_dur = 0.0

                    can_reuse_voice = reuse_wav_dur >= min_expected_wav_dur

                    def voice_cb(pct, msg):
                        if self.should_stop:
                            raise InterruptedError("Đã dừng tạo Voice theo yêu cầu")
                        if proj_name in getattr(
                            self, "paused_for_perf_downscale", set()
                        ):
                            raise InterruptedError("PERF_DOWNSCALE_YIELD")
                        job_pct = round(2.0 + (pct * 0.45), 1)
                        with self.lock:
                            progress_map[proj_name] = job_pct
                        vs_dev = str(
                            getattr(self.voice_service, "device", "cuda") or "cuda"
                        ).strip().lower()
                        is_cpu_voice = vs_dev == "cpu"
                        dev_tag = "Voice CPU ⚠️" if is_cpu_voice else "Voice GPU [CUDA]"
                        dev_icon = "🐢" if is_cpu_voice else "🎙️"
                        self._set_project_live_detail(
                            proj_name=proj_name,
                            stage="voice",
                            stage_label=f"{dev_icon} Tạo {dev_tag} [{preset_id}]",
                            progress=job_pct,
                            detail=f"{dev_tag} ({pct:.0f}%): {msg}",
                            job_num=job_num,
                        )
                        _update_overall_progress(f"[{proj_name}] {msg}", "voice")
                        self._update_job_card_status(
                            proj_name,
                            "VIDEO_RENDERING",
                            f"{dev_icon} {dev_tag} [{preset_id} {speed_val}x] ({pct:.0f}%): {msg[:48]}",
                        )

                    if can_reuse_voice:
                        dur_sec = reuse_wav_dur
                        log_info(
                            f"♻️ Khôi phục Voice [{preset_id} • {speed_val}x] có sẵn ({dur_sec / 60:.1f} phút) trực tiếp từ Folder Project cho '{proj_name}'.",
                            category="VOICE",
                            project_id=proj_name,
                        )
                        voice_res = {
                            "master_voice": str(existing_master_wav),
                            "subtitles_srt": str(existing_srt),
                            "timestamps_txt": str(existing_ts),
                            "total_duration": dur_sec,
                        }
                        with self.lock:
                            progress_map[proj_name] = 48.0
                        self._set_project_live_detail(
                            proj_name=proj_name,
                            stage="voice",
                            stage_label=f"♻️ Voice có sẵn [{preset_id}]",
                            progress=48.0,
                            detail=f"Khôi phục Voice [{preset_id}] ({dur_sec / 60:.1f} phút)",
                            job_num=job_num,
                        )
                        _update_overall_progress(
                            f"[{proj_name}] ♻️ Khôi phục Voice [{preset_id}] ({dur_sec / 60:.1f} phút)",
                            "voice",
                        )
                    else:
                        if existing_master_wav.exists():
                            if saved_sig != current_sig:
                                log_info(
                                    f"🔄 [{proj_name}] Phát hiện bạn đã chọn cấu hình Voice mới ({saved_sig or 'cũ'} -> {current_sig}). Đang tạo lại âm thanh bằng Voice mới trên GPU!",
                                    category="VOICE",
                                    project_id=proj_name,
                                )
                            else:
                                log_warn(
                                    f"⚠️ [{proj_name}] File master_voice.wav trước đó chưa đủ thời lượng ({reuse_wav_dur / 60:.1f} phút). Đang tổng hợp tiếp các câu còn thiếu!",
                                    category="VOICE",
                                    project_id=proj_name,
                                )
                            try:
                                existing_master_wav.unlink()
                            except Exception:
                                pass

                        while not self.should_stop:
                            if proj_name in getattr(
                                self, "paused_for_perf_downscale", set()
                            ):
                                raise InterruptedError("PERF_DOWNSCALE_YIELD")
                            with self.lock:
                                curr_ff = self.active_ffmpeg_jobs
                            try:
                                voice_headroom_ok = self.resource_balancer.has_headroom_for_parallel_task(
                                    curr_ff,
                                    active_ffmpeg_jobs=curr_ff,
                                )
                            except TypeError:
                                voice_headroom_ok = self.resource_balancer.has_headroom_for_parallel_task(
                                    curr_ff
                                )
                            if voice_headroom_ok:
                                break
                            self._set_project_live_detail(
                                proj_name=proj_name,
                                stage="waiting_gpu",
                                stage_label="⏳ Đợi FFmpeg nhường VRAM cho Voice",
                                progress=2.0,
                                detail="FFmpeg đang dùng GPU 6GB — tạm chờ ghép xong để Voice chạy max tốc độ...",
                                job_num=job_num,
                            )
                            time.sleep(1.5)

                        if self.should_stop:
                            raise InterruptedError(
                                "Đã dừng tiến trình Render theo yêu cầu"
                            )
                        if proj_name in getattr(
                            self, "paused_for_perf_downscale", set()
                        ):
                            raise InterruptedError("PERF_DOWNSCALE_YIELD")

                        # Dồn 100% công suất Server VOICEVOX GPU hoàn thành xong Voice cho từng kịch bản tại Folder Project (assets_dir)
                        # để kịch bản đó lập tức chuyển sang Render Video FFmpeg mà không bị 3-4 kịch bản chia nhỏ tốc độ tạo Voice!
                        if self.voice_synth_lock.locked():
                            self._set_project_live_detail(
                                proj_name=proj_name,
                                stage="voice_queue",
                                stage_label="⏳ Đang xếp hàng GPU Voice",
                                progress=2.0,
                                detail="Đang đợi luồng trước hoàn tất đọc Voice AI...",
                                job_num=job_num,
                            )
                            self._update_job_card_status(
                                proj_name,
                                "VIDEO_RENDERING",
                                "⏳ Đang xếp hàng chờ GPU Voice AI (Job trước đang đọc)...",
                            )
                        with self.voice_synth_lock:
                            if self.should_stop:
                                raise InterruptedError(
                                    "Đã dừng tiến trình Render theo yêu cầu"
                                )
                            if proj_name in getattr(
                                self, "paused_for_perf_downscale", set()
                            ):
                                raise InterruptedError("PERF_DOWNSCALE_YIELD")
                            with self.lock:
                                self.active_voice_jobs += 1
                            try:
                                voice_res = self._synthesize_project_voice(
                                    proj_name=proj_name,
                                    script_text=script_text,
                                    assets_dir=assets_dir,
                                    v_cfg=v_cfg,
                                    voice_cb=voice_cb,
                                )
                            finally:
                                with self.lock:
                                    self.active_voice_jobs = max(
                                        0, self.active_voice_jobs - 1
                                    )

                        rtf_val = voice_res.get("rtf") if isinstance(voice_res, dict) else None
                        dev_done = str(
                            (voice_res.get("device") if isinstance(voice_res, dict) else None)
                            or getattr(self.voice_service, "device", "cuda")
                            or "cuda"
                        ).upper()
                        rtf_suffix = f" | RTF={rtf_val}x" if rtf_val else ""
                        log_info(
                            f"✅ Hoàn tất tạo Voice [{dev_done}] [{preset_id} • {speed_val}x{rtf_suffix}] & Phụ đề tại '{assets_dir}' cho '{proj_name}' (Thời lượng: {voice_res.get('total_duration', 0) / 60:.2f} phút).",
                            category="VOICE",
                            project_id=proj_name,
                        )

                    if self.should_stop:
                        raise InterruptedError("Đã dừng tiến trình Render theo yêu cầu")
                    if proj_name in getattr(self, "paused_for_perf_downscale", set()):
                        raise InterruptedError("PERF_DOWNSCALE_YIELD")

                    # Nếu job chạy chế độ CHỈ TẠO VOICE (Chưa Render MP4) -> Đánh dấu VOICE_DONE và kết thúc tại đây!
                    if bool(job.get("voice_only", False)):
                        voice_dur_sec = float((voice_res or {}).get("total_duration", 0.0) or 0.0)
                        try:
                            (assets_dir / "voice_meta.json").write_text(
                                json.dumps(
                                    {
                                        "ma_id": proj_name,
                                        "preset_id": preset_id,
                                        "speed": speed_val,
                                        "duration_sec": round(voice_dur_sec, 2),
                                        "voice_only": True,
                                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    },
                                    ensure_ascii=False,
                                    indent=2,
                                ),
                                encoding="utf-8",
                            )
                        except Exception:
                            pass
                        with self.lock:
                            completed_results.append(
                                {
                                    "project": proj_name,
                                    "voice_only": True,
                                    "voice_path": str(assets_dir / "master_voice.wav"),
                                    "srt_path": str(assets_dir / "subtitles.srt"),
                                    "duration": voice_dur_sec,
                                }
                            )
                            progress_map[proj_name] = 100.0
                        dur_min = voice_dur_sec / 60.0
                        self._set_project_live_detail(
                            proj_name=proj_name,
                            stage="voice_done",
                            stage_label="🎙️ Đã xong Voice GPU",
                            progress=100.0,
                            detail=f"Hoàn tất Voice GPU (~{dur_min:.1f} phút) — Chưa Render MP4",
                            job_num=job_num,
                        )
                        self._update_job_card_status(
                            proj_name,
                            "VOICE_DONE",
                            f"🎙️ Đã xong KB + Voice GPU [{preset_id} • {speed_val}x] (~{dur_min:.1f}p) — Chưa Render MP4",
                            extra={
                                "has_voice": True,
                                "voice_only": True,
                                "voice_duration_sec": round(voice_dur_sec, 1),
                            },
                        )
                        _update_overall_progress("", "voice_done")
                        log_info(
                            f"🎙️ [{proj_name}] Hoàn tất tạo Voice GPU (~{dur_min:.1f} phút). Chưa Render MP4 (Lần Render sau sẽ tái sử dụng Voice này)!",
                            category="VOICE",
                            project_id=proj_name,
                        )
                        return

                    # ==========================================================
                    # GIAI ĐOẠN 2: CẤP PHÁT VIDEO STOCK (KHÔI PHỤC STOCK CŨ NẾU ĐANG RENDER DỞ & CÒN TỒN TẠI TRÊN Ổ CỨNG)
                    # ==========================================================
                    saved_stock_json = assets_dir / "selected_stock.json"
                    with self.stock_alloc_lock:
                        chosen_stock = None

                        if (
                            saved_stock_json.exists()
                            and stock_selection == "auto_unique"
                        ):
                            try:
                                prev_st = json.loads(
                                    saved_stock_json.read_text(encoding="utf-8")
                                )
                                prev_abs = (
                                    str(prev_st.get("abs_path") or "").strip()
                                    if isinstance(prev_st, dict)
                                    else ""
                                )
                                prev_id = (
                                    str(prev_st.get("id") or "").strip()
                                    if isinstance(prev_st, dict)
                                    else ""
                                )
                                if (
                                    prev_abs
                                    and os.path.exists(prev_abs)
                                    and os.path.getsize(prev_abs) > 100_000
                                    and prev_abs not in allocated_stock_ids
                                    and prev_id not in allocated_stock_ids
                                ):
                                    chosen_stock = prev_st
                                    log_info(
                                        f"♻️ Khôi phục đúng Stock Video cũ '{chosen_stock.get('name')}' để Render nối tiếp cho '{proj_name}'.",
                                        category="STOCK",
                                        project_id=proj_name,
                                    )
                            except Exception:
                                chosen_stock = None

                        if not chosen_stock:
                            chosen_stock = self.stock_manager.get_best_available_stock(
                                exclude_ids=allocated_stock_ids,
                                selection=stock_selection,
                            )
                            # Nếu đang ở Chế độ 1 (Dùng Stock Tải Về) mà hết cuộn chưa dùng -> Tự động tải bù ngay từ Pexels/Pixabay/YouTube
                            if (
                                not chosen_stock
                                and self.stock_manager.get_stock_source_mode()
                                == "auto_download"
                            ):
                                log_info(
                                    f"🌐 Kho Stock tải về đã dùng hết cuộn mới. Đang tự động tải cuộn Stock mới cho '{proj_name}' (Theo dõi chống trùng trên Note Online)...",
                                    category="STOCK",
                                    project_id=proj_name,
                                )
                                self.stock_manager.ensure_minimum_stock_hours(
                                    target_hours=1.5,
                                    slice_minutes=30,
                                )
                                chosen_stock = (
                                    self.stock_manager.get_best_available_stock(
                                        exclude_ids=allocated_stock_ids,
                                        selection=stock_selection,
                                    )
                                )

                        if not chosen_stock:
                            mode_now = self.stock_manager.get_stock_source_mode()
                            if mode_now == "local_available":
                                raise RuntimeError(
                                    f"Đang chọn '2. Dùng Stock Sẵn Có' nhưng thư mục STOOK ({self.stock_manager.stook_dir}) chưa có video nào. "
                                    f"Vui lòng chép video vào STOOK hoặc chuyển sang '1. Dùng Stock Tải Về Tự Động'!"
                                )
                            raise RuntimeError(
                                f"Kho STOOK ({self.stock_manager.stook_dir}) hiện không có video khả dụng và không thể tải tự động. "
                                f"Vui lòng bấm 'Tải Sẵn Đủ 30 Tiếng Stock' hoặc chuyển sang '2. Dùng Stock Sẵn Có'!"
                            )

                        slot_key = chosen_stock.get(
                            "slot_key", f"{chosen_stock['id']}::use1"
                        )
                        allocated_stock_ids.add(slot_key)
                        allocated_stock_ids.add(str(chosen_stock.get("id", "")))
                        allocated_stock_ids.add(str(chosen_stock.get("abs_path", "")))
                        try:
                            saved_stock_json.write_text(
                                json.dumps(chosen_stock, ensure_ascii=False, indent=2),
                                encoding="utf-8",
                            )
                        except Exception:
                            pass

                    use_number = chosen_stock.get("use_number", 1)
                    flip_horizontal = chosen_stock.get("flip_horizontal", False)
                    zoom_factor = chosen_stock.get("zoom_factor", 1.0)
                    transform_label = chosen_stock.get(
                        "transform_label", "Lần 1/2 (Bản Gốc 100%)"
                    )
                    stock_file = chosen_stock["abs_path"]

                    log_info(
                        f"Đã cấp phát Stock: {chosen_stock['name']} ({transform_label}) cho '{proj_name}'.",
                        category="STOCK",
                        project_id=proj_name,
                    )

                    # ==========================================================
                    # GIAI ĐOẠN 3: CÂN ĐỐI TÀI NGUYÊN ĐA LUỒNG (~90% GPU & CPU) & RENDER FFMPEG NVENC
                    # ==========================================================
                    self._set_project_live_detail(
                        proj_name=proj_name,
                        stage="stock",
                        stage_label="🎞️ Đã cấp phát Stock",
                        progress=50.0,
                        detail=f"Stock: {chosen_stock['name']} ({transform_label})",
                        job_num=job_num,
                    )
                    _update_overall_progress("", "stock")

                    while not self.should_stop:
                        if proj_name in getattr(
                            self, "paused_for_perf_downscale", set()
                        ):
                            raise InterruptedError("PERF_DOWNSCALE_YIELD")
                        with self.lock:
                            curr_ff = self.active_ffmpeg_jobs
                            curr_voice = self.active_voice_jobs
                        try:
                            headroom_ok = self.resource_balancer.has_headroom_for_parallel_task(
                                curr_ff,
                                active_voice_jobs=curr_voice,
                            )
                        except TypeError:
                            headroom_ok = self.resource_balancer.has_headroom_for_parallel_task(
                                curr_ff
                            )
                        if headroom_ok:
                            break
                        self._set_project_live_detail(
                            proj_name=proj_name,
                            stage="waiting_gpu",
                            stage_label="⏳ Chờ tải GPU/CPU (<90%)",
                            progress=51.0,
                            detail="Đã tạo xong Voice! Đang đợi khoảng trống GPU/CPU (<90%) để ghép MP4...",
                            job_num=job_num,
                        )
                        _update_overall_progress("", "waiting_gpu")
                        self._update_job_card_status(
                            proj_name,
                            "VIDEO_RENDERING",
                            "⏳ Đã tạo xong Voice! Đang đợi khoảng trống GPU/CPU (<90%) để ghép MP4 đa luồng...",
                        )
                        time.sleep(1.5)

                    # Trước khi khởi chạy FFmpeg NVENC / DeepLabV3 trên card <=7.5GB VRAM:
                    # Luôn xả trọng số TTS khi không có job Voice đang chạy và VRAM trống < 2.8GB (hoặc >= 58%),
                    # giữ prompt cache nhẹ để video sau nạp lại model sạch trên VRAM trống hoàn toàn mà không spill Shared RAM.
                    try:
                        hw_pre_render = self.resource_balancer.get_metrics(force_refresh=True)
                        vram_tot_mb = float(hw_pre_render.get("vram_total_mb", 0.0) or 0.0)
                        vram_free_mb = float(hw_pre_render.get("vram_free_mb", 0.0) or 0.0)
                        vram_pct_val = float(hw_pre_render.get("vram_percent", 0.0) or 0.0)
                        need_vram_reclaim = (vram_free_mb > 0 and vram_free_mb < 2800.0) or (vram_pct_val >= 58.0)
                        if (
                            0 < vram_tot_mb <= 7500
                            and need_vram_reclaim
                            and hasattr(self.voice_service, "unload_engine")
                        ):
                            with self.lock:
                                voice_busy_now = self.active_voice_jobs > 0
                            if not voice_busy_now and not self.voice_synth_lock.locked():
                                if self.voice_service.unload_engine(clear_prompt_cache=False):
                                    log_info(
                                        f"🧹 [{proj_name}] VRAM trống thấp ({vram_free_mb:.0f}MB/{vram_tot_mb:.0f}MB) -> Đã xả Model TTS khỏi VRAM trước khi chạy FFmpeg NVENC.",
                                        category="VOICE",
                                        project_id=proj_name,
                                    )
                    except Exception:
                        pass

                    if self.should_stop:
                        raise InterruptedError("Đã dừng tiến trình Render theo yêu cầu")
                    if proj_name in getattr(self, "paused_for_perf_downscale", set()):
                        raise InterruptedError("PERF_DOWNSCALE_YIELD")

                    final_proj_dir.mkdir(parents=True, exist_ok=True)
                    final_video = final_proj_dir / f"{proj_name}_master.mp4"
                    particles_path = str(
                        self.root_dir
                        / "assets"
                        / "particles"
                        / "star_particles_30s.mov"
                    )
                    fonts_dir = str(self.root_dir / "assets" / "fonts")

                    def render_cb(pct, msg):
                        if self.should_stop:
                            raise InterruptedError("Đã dừng Render Video theo yêu cầu")
                        if proj_name in getattr(
                            self, "paused_for_perf_downscale", set()
                        ):
                            raise InterruptedError("PERF_DOWNSCALE_YIELD")
                        job_pct = round(52.0 + (pct * 0.44), 1)
                        with self.lock:
                            progress_map[proj_name] = job_pct
                        self._set_project_live_detail(
                            proj_name=proj_name,
                            stage="render",
                            stage_label="🎬 Render Video FFmpeg",
                            progress=job_pct,
                            detail=msg,
                            job_num=job_num,
                        )
                        _update_overall_progress(f"[{proj_name}] {msg}", "render")
                        self._update_job_card_status(
                            proj_name,
                            "VIDEO_RENDERING",
                            f"🎬 Đang Render MP4 [{preset_id}] ({pct:.0f}% — Chờ 100%)",
                        )

                    import channels.padre_mx.backend.renderer as _renderer_mod
                    import channels.padre_mx.backend.sync_checker as _sync_mod

                    with self.lock:
                        self.active_ffmpeg_jobs += 1
                    try:
                        max_video_sync_attempts = 2

                        for sync_attempt in range(1, max_video_sync_attempts + 1):
                            if sync_attempt > 1:
                                log_warn(
                                    f"Đang tự động tạo lại các câu Voice bị lệch bằng GPU và Render lại MP4 (Lần {sync_attempt}/{max_video_sync_attempts})...",
                                    category="RENDER",
                                    project_id=proj_name,
                                )
                                if self.voice_synth_lock.locked():
                                    self._set_project_live_detail(
                                        proj_name=proj_name,
                                        stage="voice_queue",
                                        stage_label="⏳ Đang xếp hàng GPU Voice",
                                        progress=50.0,
                                        detail="Đang đợi luồng trước hoàn tất đọc Voice AI để bù đồng bộ...",
                                        job_num=job_num,
                                    )
                                    self._update_job_card_status(
                                        proj_name,
                                        "VIDEO_RENDERING",
                                        "⏳ Đang xếp hàng chờ GPU Voice AI (Tạo bù đồng bộ)...",
                                    )
                                with self.voice_synth_lock:
                                    voice_res = self._synthesize_project_voice(
                                        proj_name=proj_name,
                                        script_text=script_text,
                                        assets_dir=assets_dir,
                                        v_cfg=v_cfg,
                                        voice_cb=voice_cb,
                                    )

                            if (
                                not stock_file
                                or not os.path.exists(stock_file)
                                or os.path.getsize(stock_file) < 100_000
                            ):
                                with self.stock_alloc_lock:
                                    self.stock_manager.scan_and_update_inventory()
                                    re_stock = (
                                        self.stock_manager.get_best_available_stock(
                                            exclude_ids=allocated_stock_ids
                                        )
                                    )
                                    if (
                                        re_stock
                                        and re_stock.get("abs_path")
                                        and os.path.exists(re_stock["abs_path"])
                                    ):
                                        chosen_stock = re_stock
                                        stock_file = chosen_stock["abs_path"]
                                        flip_horizontal = chosen_stock.get(
                                            "flip_horizontal", False
                                        )
                                        zoom_factor = chosen_stock.get(
                                            "zoom_factor", 1.0
                                        )
                                        transform_label = chosen_stock.get(
                                            "transform_label", "Kho STOOK có sẵn"
                                        )
                                        s_key = chosen_stock.get(
                                            "slot_key", f"{chosen_stock['id']}::use1"
                                        )
                                        allocated_stock_ids.add(s_key)
                                        allocated_stock_ids.add(
                                            str(chosen_stock.get("id", ""))
                                        )
                                        allocated_stock_ids.add(str(stock_file))
                                        try:
                                            saved_stock_json.write_text(
                                                json.dumps(
                                                    chosen_stock,
                                                    ensure_ascii=False,
                                                    indent=2,
                                                ),
                                                encoding="utf-8",
                                            )
                                        except Exception:
                                            pass

                            green_screen_img = None
                            use_script_green = _renderer_mod._is_script_green_character_enabled(
                                job_channel_key, root_dir=self.root_dir
                            )
                            if use_script_green:
                                try:
                                    from channels.padre_mx.backend.renderer import (
                                        _is_green_plate_clean_and_large,
                                    )
                                except Exception:
                                    _is_green_plate_clean_and_large = lambda p: (
                                        p.exists() and p.stat().st_size > 10_000
                                    )

                                for gs_cand in (
                                    renders_dir / "THUMBNAIL-NENXANH.png",
                                    renders_dir / f"{proj_name}_THUMBNAIL_NENXANH.png",
                                    proj_dir / "THUMBNAIL-NENXANH.png",
                                    proj_dir / f"{proj_name}_THUMBNAIL_NENXANH.png",
                                    final_renders_dir / "THUMBNAIL-NENXANH.png",
                                    final_renders_dir
                                    / f"{proj_name}_THUMBNAIL_NENXANH.png",
                                ):
                                    if _is_green_plate_clean_and_large(gs_cand):
                                        green_screen_img = str(gs_cand)
                                        break

                                if not green_screen_img:
                                    try:
                                        from channels.padre_mx.backend.adas_script_engine import (
                                            ADASScriptEngine,
                                        )

                                        log_info(
                                            f"[{proj_name}] 🟩 Đang gọi ChatGPT tạo ảnh nhân vật nền xanh khổ dọc 9:16 (chế độ green_only)...",
                                            category="RENDER",
                                            project_id=proj_name,
                                        )
                                        self._set_project_live_detail(
                                            proj_name=proj_name,
                                            stage="render",
                                            stage_label="🟩 Tạo ảnh nhân vật Green 9:16",
                                            progress=74.5,
                                            detail="Đang gọi ChatGPT tạo ảnh nhân vật nền xanh khổ dọc 9:16...",
                                            job_num=job_num,
                                        )
                                        self._update_job_card_status(
                                            proj_name,
                                            "VIDEO_RENDERING",
                                            "🟩 Đang tạo ảnh nhân vật Green 9:16...",
                                        )
                                        eng_gr = ADASScriptEngine(root_dir=self.root_dir)
                                        eng_gr.ensure_project_thumbnail_with_failover_sync(
                                            proj_name,
                                            thumb_mode="green_only",
                                            ai_provider=job.get("ai_provider"),
                                        )
                                        for gs_cand2 in (
                                            renders_dir / "THUMBNAIL-NENXANH.png",
                                            proj_dir / "THUMBNAIL-NENXANH.png",
                                        ):
                                            if _is_green_plate_clean_and_large(gs_cand2):
                                                green_screen_img = str(gs_cand2)
                                                break
                                    except Exception as e_gr_pipe:
                                        log_warn(
                                            "RENDER",
                                            f"[{proj_name}] Lưu ý khi tự động gọi ChatGPT tạo THUMBNAIL-NENXANH.png 9:16: {e_gr_pipe}",
                                            project_id=proj_name,
                                        )
                            else:
                                log_info(
                                    f"🎬 [{proj_name}] Key={job_channel_key.upper()} -> Không dùng ảnh nhân vật nền xanh kịch bản (Giữ nguyên các lớp còn lại theo Preview của key {job_channel_key.upper()}).",
                                    category="RENDER",
                                    project_id=proj_name,
                                )

                            # CHỐT CHẶN CUỐI TRƯỚC KHI GHÉP FFmpeg: Chỉ kiểm tra ảnh nhân vật nền xanh (nếu đang bật); không bắt buộc THUMBNAIL.png 16:9
                            preq_render = _renderer_mod.check_render_thumbnail_prerequisites(
                                proj_dir=proj_dir,
                                final_proj_dir=final_proj_dir,
                                proj_name=proj_name,
                                channel_key=job_channel_key,
                                thumb_mode=job.get("thumb_mode"),
                                require_main_thumb=False,
                            )
                            if not preq_render.get("ok"):
                                missing_ren = ", ".join(
                                    preq_render.get("missing") or ["THUMBNAIL-NENXANH.png"]
                                )
                                raise RuntimeError(
                                    f"⛔ CHẶN RENDER FFmpeg [{proj_name}]: Thiếu {missing_ren} (Key={job_channel_key.upper()}). Không render khi chưa đủ ảnh bắt buộc!"
                                )
                            if preq_render.get("requires_green") and not (
                                green_screen_img and os.path.exists(green_screen_img)
                            ):
                                if preq_render.get("green_path") and os.path.exists(
                                    preq_render["green_path"]
                                ):
                                    green_screen_img = preq_render["green_path"]
                                else:
                                    raise RuntimeError(
                                        f"⛔ CHẶN RENDER FFmpeg [{proj_name}]: Chưa có ảnh nhân vật nền xanh THUMBNAIL-NENXANH.png hợp lệ!"
                                    )

                            # Khởi tạo / cập nhật Bộ Điều Phối Hình Ảnh (`visual_cues.json` + `script_green_images/green_part_01..07.png` + `TIMESTAMPS.txt`)
                            cues_json_path = assets_dir / "visual_cues.json"
                            try:
                                from channels.padre_mx.backend.renderer import (
                                    build_7part_timestamps_and_inject_seo,
                                    build_visual_cues_schedule,
                                )

                                ts_file_p = Path(
                                    voice_res.get("timestamps_txt")
                                    or (assets_dir / "TIMESTAMPS.txt")
                                )
                                if (
                                    not ts_file_p.exists()
                                    or "Parte 2"
                                    not in ts_file_p.read_text(
                                        encoding="utf-8", errors="ignore"
                                    )
                                ):
                                    ts_file_p, _ = (
                                        build_7part_timestamps_and_inject_seo(
                                            proj_dir=proj_dir,
                                            assets_dir=assets_dir,
                                            timeline=voice_res.get("timeline") or [],
                                            total_duration=float(
                                                voice_res.get("total_duration", 0.0)
                                            ),
                                        )
                                    )
                                    voice_res["timestamps_txt"] = str(ts_file_p)
                                build_visual_cues_schedule(
                                    proj_dir=proj_dir,
                                    assets_dir=assets_dir,
                                    srt_path=Path(voice_res["subtitles_srt"]),
                                    timestamps_path=ts_file_p,
                                    total_duration=float(
                                        voice_res.get("total_duration", 0.0)
                                    ),
                                    root_dir=self.root_dir,
                                )
                            except Exception as e_vc_pipe:
                                log_warn(
                                    f"Lưu ý khi tạo visual_cues.json: {e_vc_pipe}",
                                    category="RENDER",
                                    project_id=proj_name,
                                )

                            log_info(
                                f"🔥 Bắt đầu FFmpeg GPU Render chuẩn Preview Key [{job_channel_key.upper()}] ({'Có Nhân Vật Green 7 Part + Icon Green SFX • ' if (job_channel_key not in ('homeless', 'mafia') and (green_screen_img or cues_json_path.exists())) else 'Không dùng ảnh Green Kịch bản • '}{'SSD Staging -> ' if use_ssd else ''}{final_video}) (Lần {sync_attempt})...",
                                category="RENDER",
                                project_id=proj_name,
                            )
                            render_perf_sample = self._begin_render_perf_sample()
                            render_perf_res = _renderer_mod.render_drama_nhat_video(
                                audio_path=voice_res["master_voice"],
                                subtitle_path=voice_res["subtitles_srt"],
                                stock_video_path=stock_file,
                                output_path=str(final_video),
                                channel_name=channel_name,
                                resolution=resolution,
                                fps=fps,
                                font_size=135,
                                outline=4.0,
                                flip_horizontal=flip_horizontal,
                                zoom_factor=zoom_factor,
                                particles_clip=particles_path
                                if os.path.exists(particles_path)
                                else None,
                                fonts_dir=fonts_dir
                                if os.path.exists(fonts_dir)
                                else None,
                                bgm_path=bgm_path,
                                bgm_volume=bgm_volume,
                                progress_callback=render_cb,
                                performance_mode=getattr(
                                    self, "performance_mode", "full_100"
                                ),
                                ssd_staging_dir=str(ssd_root),
                                use_ssd_staging=use_ssd,
                                green_screen_image_path=green_screen_img
                                if job_channel_key not in ("homeless", "mafia")
                                else None,
                                visual_cues_path=str(cues_json_path)
                                if (
                                    job_channel_key not in ("homeless", "mafia")
                                    and cues_json_path.exists()
                                )
                                else None,
                                channel_key=job_channel_key,
                            )

                            # Kiểm định nghiêm ngặt tính toàn vẹn & thời lượng của file MP4 vừa xuất
                            mp4_integrity = _sync_mod.validate_completed_mp4_file(
                                mp4_path=final_video,
                                master_wav_path=Path(voice_res["master_voice"]),
                                script_char_count=len(script_text),
                            )
                            if not mp4_integrity.get("valid"):
                                bad_reason = str(
                                    mp4_integrity.get("reason")
                                    or "File MP4 không hợp lệ"
                                )
                                if final_video.exists():
                                    try:
                                        final_video.unlink()
                                    except Exception:
                                        pass
                                if sync_attempt >= max_video_sync_attempts:
                                    raise RuntimeError(
                                        f"Kiểm định Video MP4 thất bại ({bad_reason}) — Hủy kết quả lỗi để Render lại!"
                                    )
                                log_warn(
                                    f"Kiểm định MP4 lần {sync_attempt} phát hiện lỗi ({bad_reason}), đang thử Render lại...",
                                    category="RENDER",
                                    project_id=proj_name,
                                )
                                continue

                            # Khi file MP4 đã qua kiểm định toàn vẹn cấu trúc + đủ thời lượng khớp với master_voice.wav (mp4_integrity["valid"] == True),
                            # TUYỆT ĐỐI KHÔNG BAO GIỜ xóa file MP4 dài 2-3 tiếng đi để render lại từ 0% chỉ vì chỉ số CPS/RMS của 1 câu lẻ!
                            log_info(
                                f"✅ Kiểm định Video MP4 ĐẠT 100% cho '{proj_name}' (Thời lượng: {mp4_integrity.get('duration', 0.0) / 60:.2f} phút).",
                                category="RENDER",
                                project_id=proj_name,
                            )
                            self._record_render_performance(
                                proj_name,
                                job_channel_key,
                                render_perf_res,
                                render_perf_sample,
                            )
                            break
                    finally:
                        with self.lock:
                            self.active_ffmpeg_jobs = max(
                                0, self.active_ffmpeg_jobs - 1
                            )

                    # Xác nhận lần cuối file MP4 tồn tại và hợp lệ 100% trước khi đánh dấu COMPLETED_VIDEO
                    final_check = _sync_mod.validate_completed_mp4_file(
                        mp4_path=final_video,
                        master_wav_path=Path(voice_res["master_voice"]),
                        script_char_count=len(script_text),
                    )
                    if not final_check.get("valid"):
                        if final_video.exists():
                            try:
                                final_video.unlink()
                            except Exception:
                                pass
                        raise RuntimeError(
                            f"Video MP4 chưa hoàn chỉnh ({final_check.get('reason')}) — Không thể công nhận thành công!"
                        )

                    # Dọn sạch thư mục SSD Staging của dự án sau khi MP4 đã hoàn tất 100% và chuyển sang ổ đích
                    if (
                        use_ssd
                        and ssd_proj_dir.exists()
                        and ssd_proj_dir.resolve() != proj_dir.resolve()
                    ):
                        try:
                            shutil.rmtree(ssd_proj_dir, ignore_errors=True)
                        except Exception:
                            pass

                    # 4. ĐÁNH DẤU LƯỢT DÙNG STOCK (Chế độ 1: Dùng xong tự xóa • Chế độ 2: Xoay vòng kho STOOK có sẵn, giữ nguyên file)
                    with self.stock_alloc_lock:
                        self.stock_manager.mark_as_used(chosen_stock["id"], proj_name)
                        if (
                            delete_used_stocks
                            and self.stock_manager.get_stock_source_mode()
                            == "auto_download"
                        ):
                            self.stock_manager.delete_used_stock_file(
                                chosen_stock["id"], proj_name
                            )

                    # 5. Đóng gói 6 file kết quả trực tiếp vào thư mục theo tên Mã (<final_video_dir>/<proj_name>/) — KHÔNG dùng thư mục con renders/
                    timestamps_content = ""
                    ts_src_path = Path(
                        voice_res.get("timestamps_txt")
                        or (assets_dir / "TIMESTAMPS.txt")
                    )
                    if ts_src_path.exists():
                        try:
                            timestamps_content = ts_src_path.read_text(encoding="utf-8")
                        except Exception:
                            timestamps_content = ""

                    srt_src_path = Path(
                        voice_res.get("subtitles_srt") or (assets_dir / "subtitles.srt")
                    )

                    seo_tech_block = (
                        f"# GÓI SEO YOUTUBE & THÔNG SỐ VIDEO: {proj_name}\n\n"
                        f"- 🏷️ Kênh: {channel_name}\n"
                        f"- 🎙️ Giọng đọc: {preset_id} ({speed_val}x)\n"
                        f"- 📐 Thông số render: {resolution} | {fps} FPS | Chế độ Stock: {transform_label}\n"
                        f"- ⏱️ Thời lượng: {voice_res['total_duration'] / 60:.2f} phút\n\n"
                        f"## 📋 Chapters / Timestamps:\n```\n{timestamps_content}```\n"
                    )

                    final_proj_dir.mkdir(parents=True, exist_ok=True)
                    script_dest = final_proj_dir / f"{proj_name}_KICH_BAN.txt"
                    seo_dest = final_proj_dir / f"{proj_name}_SEO.txt"
                    thumb_dest = final_proj_dir / f"{proj_name}_THUMBNAIL.png"
                    srt_dest = final_proj_dir / f"{proj_name}.srt"
                    ts_dest = final_proj_dir / f"{proj_name}_TIMESTAMPS.txt"

                    try:
                        master_seo_src = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
                        if not master_seo_src.exists():
                            master_seo_src = proj_dir / f"{proj_name}_SEO.txt"
                        if master_seo_src.exists():
                            full_seo_txt = master_seo_src.read_text(encoding="utf-8")
                            if (
                                "Chapters / Timestamps" not in full_seo_txt
                                and "TIMESTAMPS / CAPÍTULOS" not in full_seo_txt
                                and timestamps_content
                            ):
                                full_seo_txt += (
                                    "\n\n================================================================================\n"
                                    "⏱️ TIMESTAMPS / CHAPTERS YOUTUBE (TỰ ĐỘNG TÍNH THEO GIỌNG ĐỌC)\n"
                                    "================================================================================\n"
                                    f"{timestamps_content}\n"
                                )
                        elif job.get("seo_text"):
                            full_seo_txt = str(job["seo_text"])
                        else:
                            full_seo_txt = seo_tech_block

                        # 2 : Kịch bản
                        script_dest.write_text(script_text, encoding="utf-8")
                        # 3 : SEO
                        seo_dest.write_text(full_seo_txt, encoding="utf-8")
                        # 4 : Thumbnail (1 file ảnh Thumbnail chính 16:9 duy nhất)
                        for th_cand in (
                            proj_dir / f"{proj_name}_THUMBNAIL.png",
                            proj_dir / "THUMBNAIL.png",
                            proj_dir / f"{proj_name}_THUMBNAIL_1.png",
                            renders_dir / f"{proj_name}_THUMBNAIL.png",
                            renders_dir / "THUMBNAIL.png",
                            renders_dir / f"{proj_name}_THUMBNAIL_1.png",
                            final_proj_dir / "THUMBNAIL.png",
                            final_proj_dir / f"{proj_name}_THUMBNAIL_1.png",
                            final_proj_dir / "renders" / "THUMBNAIL.png",
                            final_proj_dir / "renders" / f"{proj_name}_THUMBNAIL_1.png",
                        ):
                            if th_cand.exists() and th_cand.stat().st_size > 2_000:
                                if th_cand.resolve() != thumb_dest.resolve():
                                    shutil.copy2(th_cand, thumb_dest)
                                break
                        # 5 : SRT
                        if srt_src_path.exists():
                            if srt_src_path.resolve() != srt_dest.resolve():
                                shutil.copy2(srt_src_path, srt_dest)
                        # 6 : Timestamps
                        if ts_src_path.exists():
                            if ts_src_path.resolve() != ts_dest.resolve():
                                shutil.copy2(ts_src_path, ts_dest)
                        elif timestamps_content:
                            ts_dest.write_text(timestamps_content, encoding="utf-8")

                        # Dọn sạch thư mục con renders/ cũ trong Folder Project (nếu có) để tránh trùng lặp file
                        if renders_dir.exists() and renders_dir.is_dir():
                            try:
                                shutil.rmtree(renders_dir, ignore_errors=True)
                            except Exception:
                                pass

                        # Chế độ RENDER ONLY cho PADRE MX: xuất thẳng ngoài thư mục (không renders/) 4 file + THUMBNAIL-NENXANH.png & xóa file trung gian
                        _is_ro_mode = False
                        try:
                            _cfg_p = Path(self.root_dir) / "config" / "config.json"
                            if _cfg_p.exists():
                                _is_ro_mode = bool(json.loads(_cfg_p.read_text(encoding="utf-8-sig")).get("render_only_mode"))
                        except Exception:
                            _is_ro_mode = False

                        if _is_ro_mode and job_channel_key == "padre_mx":
                            from channels.padre_mx.backend.project_cleanup import cleanup_after_render

                            cleanup_after_render(
                                proj_dir=proj_dir,
                                ma_id=proj_name,
                                min_pure_chars=300,
                                final_proj_dir=final_proj_dir,
                                keep_outer_four_files_only=True,
                            )
                            srt_dest = final_proj_dir / "subtitles.srt"
                            ts_dest = final_proj_dir / "TIMESTAMPS.txt"
                            green_outer = final_proj_dir / "THUMBNAIL-NENXANH.png"
                            if green_outer.exists():
                                thumb_dest = green_outer
                        # Nếu Nơi Chứa Video Cuối tách biệt với Folder Project (chế độ legacy):
                        elif final_proj_dir.resolve() != proj_dir.resolve():
                            allowed_final_files = {
                                f"{proj_name}_master.mp4",
                                f"{proj_name}_KICH_BAN.txt",
                                f"{proj_name}_SEO.txt",
                                f"{proj_name}_THUMBNAIL.png",
                                f"{proj_name}.srt",
                                f"{proj_name}_TIMESTAMPS.txt",
                            }
                            for item_f in list(final_proj_dir.iterdir()):
                                try:
                                    if item_f.is_dir():
                                        shutil.rmtree(item_f, ignore_errors=True)
                                    elif item_f.name not in allowed_final_files:
                                        item_f.unlink()
                                except Exception:
                                    pass

                            loc_payload = {
                                "ma_id": proj_name,
                                "video_mp4_path": str(final_video),
                                "final_renders_dir": str(final_proj_dir),
                                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            }
                            (proj_dir / "video_location.json").write_text(
                                json.dumps(loc_payload, ensure_ascii=False, indent=2),
                                encoding="utf-8",
                            )
                            old_local_mp4 = proj_dir / f"{proj_name}_master.mp4"
                            if (
                                old_local_mp4.exists()
                                and old_local_mp4.resolve() != final_video.resolve()
                            ):
                                try:
                                    old_local_mp4.unlink()
                                except Exception:
                                    pass
                    except Exception as copy_err:
                        log_warn(
                            f"Lưu ý khi đóng gói 6 file kết quả vào {final_proj_dir}: {copy_err}",
                            category="RENDER",
                            project_id=proj_name,
                        )

                    job_result = {
                        "project_name": proj_name,
                        "project_dir": str(final_proj_dir),
                        "final_video": str(final_video),
                        "master_voice": str(assets_dir / "master_voice.wav"),
                        "subtitles_srt": str(srt_dest if srt_dest.exists() else srt_src_path),
                        "timestamps_txt": str(ts_dest if ts_dest.exists() else ts_src_path),
                        "seo_pack": str(seo_dest),
                        "script_file": str(script_dest),
                        "thumbnail_file": str(thumb_dest) if thumb_dest.exists() else "",
                        "duration": voice_res["total_duration"],
                        "duration_formatted": f"{int(voice_res['total_duration'] // 60):02d}:{int(voice_res['total_duration'] % 60):02d}",
                        "resolution": resolution,
                        "fps": fps,
                        "voice_preset": preset_id,
                        "stock_used": chosen_stock["name"],
                        "stock_use_number": use_number,
                        "stock_transform": transform_label,
                    }
                    with self.lock:
                        completed_results.append(job_result)
                        self.state["results"] = list(completed_results)
                        progress_map[proj_name] = 100.0

                    packed_msg = (
                        f"✅ Đã xuất xong 6 file (Video, Kịch bản, SEO, Thumbnail, SRT, Timestamps) tại {final_proj_dir}"
                        if thumb_dest.exists()
                        else f"✅ Đã xuất xong 5 file (Video, Kịch bản, SEO, SRT, Timestamps) tại {final_proj_dir}"
                    )
                    self._update_job_card_status(
                        proj_name,
                        "COMPLETED_VIDEO",
                        packed_msg,
                        extra={"video_path": str(final_video)},
                    )
                    _update_overall_progress(
                        f"🎉 Hoàn tất xuất MP4 cho {proj_name} ({job_result['duration_formatted']})!",
                        "completed_one",
                    )
                    log_info(
                        f"🎉 XUẤT VIDEO THÀNH CÔNG 100% (Đóng gói gọn {'6' if thumb_dest.exists() else '5'} file tại {final_proj_dir}): {final_video} (Giọng: {preset_id} {speed_val}x • Thời lượng: {job_result['duration_formatted']})",
                        category="RENDER",
                        project_id=proj_name,
                    )

                except InterruptedError as yield_err:
                    try:
                        for clean_d in (final_proj_dir, proj_dir, proj_dir / "renders"):
                            if clean_d.exists():
                                for tmp_f in clean_d.glob("*_rendering_tmp.mp4"):
                                    try:
                                        tmp_f.unlink()
                                    except Exception:
                                        pass
                    except Exception:
                        pass

                    if "PERF_DOWNSCALE_YIELD" in str(yield_err):
                        with self.lock:
                            self.paused_for_perf_downscale.discard(proj_name)
                            existing_q = {
                                j.get("name")
                                for j in self.pending_jobs
                                if j.get("name")
                            }
                            if proj_name not in existing_q:
                                self.pending_jobs.insert(0, job)
                            progress_map.pop(proj_name, None)
                        self._update_job_card_status(
                            proj_name,
                            "VIDEO_QUEUED",
                            "⏳ Đã lưu Checkpoint & tạm nhường luồng (Chế độ 70% chạy tối đa 3 video song song)",
                        )
                        log_info(
                            f"💼 [{proj_name}] Đã lưu Checkpoint & tạm xếp hàng chờ để đảm bảo Chế độ 70% chạy tối đa 3 video song song!",
                            category="RENDER",
                            project_id=proj_name,
                        )
                    else:
                        ckpt_msg = (
                            "⏸️ Đã dừng theo yêu cầu (Đã lưu Checkpoint để chạy tiếp)"
                        )
                        try:
                            import channels.padre_mx.backend.renderer as _r_ckpt

                            ckpt_info = _r_ckpt.get_saved_render_progress(
                                str(final_proj_dir / f"{proj_name}_master.mp4")
                            )
                            if ckpt_info.get("has_checkpoint"):
                                ckpt_pct = ckpt_info.get("percent", 0.0)
                                ckpt_sec = ckpt_info.get("completed_sec", 0.0)
                                ckpt_msg = f"⏸️ Đã lưu Checkpoint Render {ckpt_pct}% ({ckpt_sec:.0f}s) — Bấm Render để chạy tiếp đoạn còn lại!"
                        except Exception:
                            pass
                        self._update_job_card_status(proj_name, "ERROR_VIDEO", ckpt_msg)
                        with self.lock:
                            failed_projects.append(f"{proj_name}: {yield_err}")
                            progress_map[proj_name] = 100.0

                except Exception as job_err:
                    # Dọn sạch mọi file MP4 dở dang / lỗi để tuyệt đối không bao giờ bị nhận nhầm là thành công
                    try:
                        for clean_d in (final_proj_dir, proj_dir, proj_dir / "renders"):
                            if clean_d.exists():
                                for tmp_f in clean_d.glob("*_rendering_tmp.mp4"):
                                    try:
                                        tmp_f.unlink()
                                    except Exception:
                                        pass
                                cand_mp4 = clean_d / f"{proj_name}_master.mp4"
                                if cand_mp4.exists():
                                    import channels.padre_mx.backend.sync_checker as _sc_clean

                                    chk = _sc_clean.validate_completed_mp4_file(
                                        cand_mp4,
                                        master_wav_path=proj_dir
                                        / "assets"
                                        / "master_voice.wav",
                                        script_char_count=len(script_text),
                                    )
                                    if not chk.get("valid"):
                                        cand_mp4.unlink()
                    except Exception:
                        pass

                    log_error(
                        f"Lỗi hoặc ngắt giữa chừng khi tạo Voice/Render cho dự án '{proj_name}': {job_err}",
                        category="RENDER",
                        project_id=proj_name,
                        exc=job_err,
                    )
                    ckpt_msg = (
                        f"❌ Chưa xong / Lỗi Render (Chờ chạy lại): {str(job_err)[:85]}"
                    )
                    try:
                        import channels.padre_mx.backend.renderer as _r_ckpt

                        ckpt_info = _r_ckpt.get_saved_render_progress(
                            str(final_proj_dir / f"{proj_name}_master.mp4")
                        )
                        if ckpt_info.get("has_checkpoint"):
                            ckpt_pct = ckpt_info.get("percent", 0.0)
                            ckpt_sec = ckpt_info.get("completed_sec", 0.0)
                            ckpt_msg = f"⏸️ Đã lưu Checkpoint Render {ckpt_pct}% ({ckpt_sec:.0f}s) — Bấm Render để chạy tiếp đoạn còn lại!"
                        elif (proj_dir / "assets" / "master_voice.wav").exists():
                            ckpt_msg = "⏸️ Đã tạo xong 100% Voice GPU — Bấm Render để ghép tiếp Video MP4!"
                    except Exception:
                        pass
                    self._update_job_card_status(
                        proj_name,
                        "ERROR_VIDEO",
                        ckpt_msg,
                    )
                    with self.lock:
                        failed_projects.append(f"{proj_name}: {job_err}")
                        progress_map[proj_name] = 100.0
                finally:
                    with self.lock:
                        self.active_projects.discard(proj_name)
                        self.active_jobs_detail.pop(proj_name, None)
                        if hasattr(self, "active_job_map"):
                            self.active_job_map.pop(proj_name, None)
                        if hasattr(self, "paused_for_perf_downscale"):
                            self.paused_for_perf_downscale.discard(proj_name)
                        self.state["current_project"] = ", ".join(
                            sorted(self.active_projects)
                        )
                    if self.is_running and not self.should_stop:
                        _update_overall_progress("", "running")

            # ==================================================================
            # VÒNG LẶP ĐIỀU PHỐI ĐA LUỒNG ĐỘNG (DYNAMIC MULTI-VIDEO DISPATCHER)
            # Cân đối thông minh:
            # - Chế độ Full 100%: Tối đa 5 video song song (~90% GPU/CPU)
            # - Chế độ 70%: Khóa cứng TỐI ĐA 3 video song song (~70% GPU/CPU)
            # ==================================================================
            active_threads: List[threading.Thread] = []

            while True:
                active_threads = [t for t in active_threads if t.is_alive()]

                with self.lock:
                    if self.should_stop:
                        try:
                            from channels.padre_mx.backend.renderer import (
                                terminate_active_ffmpeg_processes,
                            )

                            terminate_active_ffmpeg_processes()
                        except Exception:
                            pass
                        break
                    has_pending = len(self.pending_jobs) > 0

                if not has_pending and not active_threads:
                    for t in active_threads:
                        t.join()
                    with self.lock:
                        if not self.pending_jobs or self.should_stop:
                            if completed_results and not failed_projects:
                                voice_only_cnt = sum(
                                    1 for r in completed_results if isinstance(r, dict) and r.get("voice_only")
                                )
                                video_cnt = len(completed_results) - voice_only_cnt
                                self.state["status"] = "completed"
                                self.state["progress"] = 100.0
                                if voice_only_cnt > 0 and video_cnt == 0:
                                    self.state["message"] = (
                                        f"🎙️ Hoàn tất tạo Voice GPU thành công 100% ({voice_only_cnt} dự án — Sẵn sàng Render MP4)!"
                                    )
                                elif voice_only_cnt > 0:
                                    self.state["message"] = (
                                        f"🎉 Hoàn tất {video_cnt} video MP4 & {voice_only_cnt} Voice GPU sẵn sàng!"
                                    )
                                else:
                                    self.state["message"] = (
                                        f"🎉 Hoàn tất xuất thành công 100% ({len(completed_results)} video MP4)!"
                                    )
                            elif completed_results and failed_projects:
                                self.state["status"] = "completed"
                                self.state["progress"] = 100.0
                                self.state["message"] = (
                                    f"⚠️ Đã xuất xong {len(completed_results)} video MP4 • "
                                    f"Có {len(failed_projects)} video lỗi/bị ngắt (Đã lọc vào mục '📦 Chưa Render' để chạy tiếp)"
                                )
                            else:
                                self.state["status"] = "error"
                                self.state["error"] = "; ".join(failed_projects)
                                self.state["message"] = (
                                    f"❌ Có {len(failed_projects)} video bị lỗi hoặc ngắt giữa chừng (Đã lọc vào '📦 Chưa Render' để render tiếp): "
                                    f"{failed_projects[0] if failed_projects else ''}"
                                )
                            self.state["results"] = completed_results
                            break
                        else:
                            # Có kịch bản mới vừa được AI viết xong và đẩy vào đúng lúc video trước hoàn tất -> chạy tiếp ngay!
                            continue

                # ĐIỀU PHỐI THEO CHẾ ĐỘ HIỆU SUẤT ĐỘNG (Full 100%: tối đa 5 video <90% CPU/GPU | Chế độ 70%: KHÓA CỨNG TỐI ĐA 3 VIDEO <70% CPU/GPU):
                self._ensure_hot_reload_compat()
                is_70_mode = (
                    getattr(self, "performance_mode", "full_100") == "work_70"
                    or os.environ.get("STUDIO_PERF_MODE") == "work_70"
                )
                max_concurrent_videos = 3 if is_70_mode else 5
                self.resource_balancer.max_concurrent_videos = max_concurrent_videos
                self.resource_balancer.target_max_percent = 70.0 if is_70_mode else 90.0
                self.resource_balancer.performance_mode = (
                    "work_70" if is_70_mode else "full_100"
                )

                # Nếu đang chạy 5 video mà chuyển sang chế độ 70%, lập tức tạm dừng 2 video thừa (đã lưu Checkpoint) để chỉ giữ đúng 3 video chạy!
                if is_70_mode:
                    with self.lock:
                        if len(self.active_projects) > 3:
                            active_unpaused = [
                                p
                                for p in self.active_projects
                                if p not in self.paused_for_perf_downscale
                            ]
                            if len(active_unpaused) > 3:
                                active_unpaused.sort(
                                    key=lambda p: int(
                                        (self.active_job_map.get(p) or {}).get(
                                            "job_num", 999999
                                        )
                                    ),
                                    reverse=True,
                                )
                                for p_yield in active_unpaused[
                                    : len(active_unpaused) - 3
                                ]:
                                    self.paused_for_perf_downscale.add(p_yield)

                if (
                    has_pending
                    and len(active_threads) < max_concurrent_videos
                    and len(self.active_projects) < max_concurrent_videos
                ):
                    if len(active_threads) == 0:
                        can_dispatch = True
                    else:
                        try:
                            can_dispatch = (
                                self.resource_balancer.has_headroom_for_parallel_task(
                                    len(active_threads),
                                    max_concurrent=max_concurrent_videos,
                                )
                            )
                        except TypeError:
                            can_dispatch = (
                                len(active_threads) < max_concurrent_videos
                                and self.resource_balancer.has_headroom_for_parallel_task(
                                    len(active_threads)
                                )
                            )
                    if can_dispatch:
                        with self.lock:
                            if (
                                self.pending_jobs
                                and not self.should_stop
                                and len(self.active_projects) < max_concurrent_videos
                            ):
                                next_job = self.pending_jobs.pop(0)
                                job_counter += 1
                                total_jobs = max(
                                    len(completed_results)
                                    + len(self.active_projects)
                                    + 1
                                    + len(self.pending_jobs),
                                    self.state.get("batch_total", 1),
                                )
                                self.state["batch_total"] = total_jobs
                                self.state["batch_current"] = (
                                    len(completed_results)
                                    + len(self.active_projects)
                                    + 1
                                )
                            else:
                                next_job = None

                        if next_job is not None:
                            t_worker = threading.Thread(
                                target=_process_single_job,
                                args=(next_job, job_counter),
                                daemon=True,
                            )
                            t_worker.start()
                            active_threads.append(t_worker)
                            # Chờ 2.5s để luồng mới kịp ăn tải CPU/GPU thực tế trước khi xét mở luồng tiếp theo
                            time.sleep(2.5)
                            continue

                time.sleep(0.8)

            for t in active_threads:
                t.join(timeout=12.0 if self.should_stop else None)

            # Xả sạch Model TTS khỏi VRAM khi kết thúc lô chạy (nhẹ VRAM cho Windows / chạy Render lẻ sau đó)
            is_owner = True
            with self.lock:
                cur_run_id = getattr(self, "_batch_run_id", None)
                if batch_run_id is not None and cur_run_id is not None and batch_run_id != cur_run_id:
                    is_owner = False
                has_more_pending = bool(self.pending_jobs)
            if is_owner and not has_more_pending:
                try:
                    if hasattr(self.voice_service, "unload_engine"):
                        self.voice_service.unload_engine(clear_prompt_cache=False)
                except Exception:
                    pass

            should_notify = False
            with self.lock:
                cur_run_id = getattr(self, "_batch_run_id", None)
                if batch_run_id is None or cur_run_id is None or batch_run_id == cur_run_id:
                    if self.should_stop and self.state.get("status") not in ("completed", "error"):
                        self.state["status"] = "stopped"
                        self.state["message"] = "🛑 Đã dừng dây chuyền sản xuất Video."
                    self.is_running = False
                    should_notify = True

            if should_notify:
                self._notify()

        except Exception as e:
            log_error(
                f"Lỗi nghiêm trọng trong luồng Batch Pipeline: {e}",
                category="RENDER",
                exc=e,
            )
            should_notify_err = False
            with self.lock:
                cur_run_id = getattr(self, "_batch_run_id", None)
                if batch_run_id is None or cur_run_id is None or batch_run_id == cur_run_id:
                    self.state["status"] = "error"
                    self.state["error"] = str(e)
                    self.state["message"] = f"❌ Lỗi hệ thống Render: {str(e)}"
                    self.is_running = False
                    should_notify_err = True
            if should_notify_err:
                self._notify()


def _auto_patch_live_instances_on_reload():
    """
    Tự động chạy ngay khi `importlib.reload(backend.pipeline)` được gọi trong quá trình Update OTA:
    1. Nâng cấp trực tiếp các instance `ProductionPipeline`, `HardwareResourceBalancer`, `AdasScriptEngine`
       đang sống trong RAM của máy khách.
    2. Tự động gắn route `/api/performance-mode` và `/api/adas/check-and-repair-all` vào FastAPI `app` đang chạy
       mà không cần tắt mở lại ứng dụng!
    """
    try:
        import gc
        import importlib

        try:
            import channels.padre_mx.backend.voice_service as _vs_mod

            importlib.reload(_vs_mod)
        except Exception:
            pass
        try:
            import channels.padre_mx.backend.renderer as _ren_mod

            importlib.reload(_ren_mod)
        except Exception:
            pass
        try:
            import channels.padre_mx.backend.sync_checker as _sc_mod

            importlib.reload(_sc_mod)
        except Exception:
            pass
        try:
            import channels.padre_mx.backend.updater_service as _upd_mod

            importlib.reload(_upd_mod)
        except Exception:
            pass

        live_pipelines: List[Any] = []
        live_balancers: List[Any] = []
        live_adas_engines: List[Any] = []
        live_fastapi_apps: List[Any] = []

        for obj in gc.get_objects():
            try:
                cls_name = type(obj).__name__
                if cls_name == "HardwareResourceBalancer":
                    live_balancers.append(obj)
                elif cls_name == "ProductionPipeline":
                    live_pipelines.append(obj)
                elif cls_name in ("ADASScriptEngine", "AdasScriptEngine"):
                    live_adas_engines.append(obj)
                elif cls_name == "FastAPI":
                    live_fastapi_apps.append(obj)
            except Exception:
                continue

        for rb in live_balancers:
            try:
                for k, v in vars(HardwareResourceBalancer).items():
                    if not k.startswith("__"):
                        try:
                            setattr(rb.__class__, k, v)
                        except Exception:
                            pass
                try:
                    rb.__class__ = HardwareResourceBalancer
                except Exception:
                    pass
            except Exception:
                pass

        for p_inst in live_pipelines:
            try:
                for k, v in vars(ProductionPipeline).items():
                    if not k.startswith("__"):
                        try:
                            setattr(p_inst.__class__, k, v)
                        except Exception:
                            pass
                try:
                    p_inst.__class__ = ProductionPipeline
                except Exception:
                    pass
                if hasattr(p_inst, "_ensure_hot_reload_compat"):
                    p_inst._ensure_hot_reload_compat()
                if getattr(p_inst, "performance_mode", "full_100") == "work_70":
                    p_inst.set_performance_mode("work_70", persist=False)
            except Exception:
                pass

        try:
            import channels.padre_mx.backend.adas_script_engine as _adas_mod

            try:
                importlib.reload(_adas_mod)
            except Exception:
                pass
            adas_cls = getattr(_adas_mod, "ADASScriptEngine", None) or getattr(
                _adas_mod, "AdasScriptEngine", None
            )
            if adas_cls is not None:
                for a_inst in live_adas_engines:
                    try:
                        for k, v in vars(adas_cls).items():
                            if not k.startswith("__"):
                                try:
                                    setattr(a_inst.__class__, k, v)
                                except Exception:
                                    pass
                        try:
                            a_inst.__class__ = adas_cls
                        except Exception:
                            pass
                        if hasattr(a_inst, "_load_storage_paths_config"):
                            a_inst._load_storage_paths_config()
                    except Exception:
                        pass
        except Exception:
            pass

        # Tự động tiêm/cập nhật route /api/performance-mode, /api/storage-paths và /api/adas/check-and-repair-all vào FastAPI app
        if live_fastapi_apps:
            from starlette.responses import JSONResponse
            from starlette.routing import Route

            main_pipeline = live_pipelines[0] if live_pipelines else None
            main_adas = live_adas_engines[0] if live_adas_engines else None

            async def _dynamic_perf_mode_handler(request):
                if main_pipeline is None:
                    return JSONResponse(
                        {"success": False, "detail": "Pipeline not found"},
                        status_code=500,
                    )
                if request.method == "POST":
                    try:
                        body = await request.json()
                    except Exception:
                        body = {}
                    mode_val = (
                        body.get("mode", "full_100")
                        if isinstance(body, dict)
                        else "full_100"
                    )
                    info = main_pipeline.set_performance_mode(mode_val, persist=True)
                    return JSONResponse({"success": True, **info})
                return JSONResponse(
                    {"success": True, **main_pipeline.get_performance_mode_info()}
                )

            async def _dynamic_storage_paths_handler(request):
                if main_adas is None:
                    return JSONResponse(
                        {"success": False, "detail": "ADAS Engine not found"},
                        status_code=500,
                    )
                try:
                    if request.method == "POST":
                        try:
                            body = await request.json()
                        except Exception:
                            body = {}
                        if not isinstance(body, dict):
                            body = {}
                        from starlette.concurrency import run_in_threadpool

                        res = await run_in_threadpool(
                            main_adas.set_storage_paths,
                            body.get("projects_dir"),
                            body.get("final_video_dir"),
                            body.get("ssd_staging_dir"),
                            body.get("use_ssd_staging"),
                        )
                        return JSONResponse({"success": True, **res})
                    return JSONResponse(
                        {"success": True, **main_adas.get_storage_paths()}
                    )
                except Exception as e:
                    return JSONResponse(
                        {"success": False, "detail": str(e)}, status_code=500
                    )

            async def _dynamic_check_and_repair_all_handler(request):
                try:
                    try:
                        body = await request.json()
                    except Exception:
                        body = {}
                    if not isinstance(body, dict):
                        body = {}
                    action = str(body.get("action") or "").strip().lower()
                    folder_path = str(body.get("folder_path") or "").strip() or None

                    if main_adas is not None:
                        if action == "start" and hasattr(
                            main_adas, "start_check_and_repair_async"
                        ):
                            res = main_adas.start_check_and_repair_async(
                                custom_folder=folder_path
                            )
                            return JSONResponse({"success": True, **res})
                        if action == "status" and hasattr(
                            main_adas, "get_check_and_repair_status"
                        ):
                            res = main_adas.get_check_and_repair_status()
                            return JSONResponse({"success": True, **res})
                        if hasattr(main_adas, "check_and_repair_all_projects"):
                            from starlette.concurrency import run_in_threadpool

                            res = await run_in_threadpool(
                                main_adas.check_and_repair_all_projects, folder_path
                            )
                            return JSONResponse({"success": True, **res})

                    from channels.padre_mx.backend.voice_service import check_and_repair_all_projects_sync

                    p_dir = (
                        Path(folder_path)
                        if folder_path
                        else (
                            getattr(main_adas, "projects_dir", None)
                            or (Path(__file__).resolve().parent.parent / "projects")
                        )
                    )
                    res = check_and_repair_all_projects_sync(p_dir)
                    return JSONResponse({"success": True, **res})
                except Exception as e:
                    return JSONResponse(
                        {"success": False, "detail": str(e)}, status_code=500
                    )

            for f_app in live_fastapi_apps:
                try:
                    routes_list = getattr(
                        getattr(f_app, "router", None), "routes", None
                    )
                    if isinstance(routes_list, list):
                        existing_paths = {getattr(r, "path", "") for r in routes_list}
                        if (
                            "/api/performance-mode" not in existing_paths
                            and main_pipeline is not None
                        ):
                            routes_list.insert(
                                0,
                                Route(
                                    "/api/performance-mode",
                                    endpoint=_dynamic_perf_mode_handler,
                                    methods=["GET", "POST"],
                                ),
                            )
                        routes_list[:] = [
                            r
                            for r in routes_list
                            if getattr(r, "path", "")
                            not in (
                                "/api/adas/check-and-repair-all",
                                "/api/storage-paths",
                            )
                        ]
                        routes_list.insert(
                            0,
                            Route(
                                "/api/storage-paths",
                                endpoint=_dynamic_storage_paths_handler,
                                methods=["GET", "POST"],
                            ),
                        )
                        routes_list.insert(
                            0,
                            Route(
                                "/api/adas/check-and-repair-all",
                                endpoint=_dynamic_check_and_repair_all_handler,
                                methods=["POST"],
                            ),
                        )
                except Exception:
                    pass
    except Exception:
        pass


_auto_patch_live_instances_on_reload()
