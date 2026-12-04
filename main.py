# -*- coding: utf-8 -*-
r"""
Trình khởi chạy D:\STUDIO_RENDER_TONG_HOP (cổng mặc định 8899).
Hợp nhất 2 Pipeline Render tách biệt: [🇯🇵 Nhật Drama] và [🇲🇽 Ông Già Mexico],
dùng chung Khóa Bảo Mật Key với App Viết Kịch Bản (D:\STUDIO_VIET_KICH_BAN).
"""

import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
elif hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
elif hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

ROOT_DIR = Path(__file__).resolve().parent


def _ensure_preferred_python_runtime() -> None:
    if os.environ.get("STUDIO_PYTHON_SWITCHED") == "1":
        return
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    candidates = []
    pf = ROOT_DIR / "python_path.txt"
    if pf.exists():
        try:
            saved = pf.read_text(encoding="utf-8").strip().strip('"')
            if saved and os.path.exists(saved):
                candidates.append(saved)
        except Exception:
            pass
    for std_py in (
        os.path.join(local_app, "Programs", "Python", "Python311", "python.exe"),
        os.path.join(local_app, "Programs", "Python", "Python312", "python.exe"),
        r"C:\Program Files\Python311\python.exe",
    ):
        if os.path.exists(std_py) and std_py not in candidates:
            candidates.append(std_py)

    cur_exe = os.path.normcase(os.path.abspath(sys.executable))
    for cand in candidates:
        if os.path.normcase(os.path.abspath(cand)) == cur_exe:
            return
        try:
            chk = subprocess.run(
                [cand, "-c", "import fastapi, uvicorn, torch; assert torch.cuda.is_available()"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            if chk.returncode == 0:
                env = os.environ.copy()
                env["STUDIO_PYTHON_SWITCHED"] = "1"
                res = subprocess.run([cand, str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
                raise SystemExit(res.returncode)
        except SystemExit:
            raise
        except Exception:
            continue


_ensure_preferred_python_runtime()

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

os.environ.pop("HTTP_PROXY", None)
os.environ.pop("HTTPS_PROXY", None)
os.environ.pop("http_proxy", None)
os.environ.pop("https_proxy", None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"

PORT = 8899
UI_PROFILE_DIR = (
    Path(r"E:\CACHE\Studio_Render_Tong_Hop_UI")
    if Path("E:/").exists()
    else (ROOT_DIR / ".ui_profile")
)


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _http_ready(url: str) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{url}/api/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _find_chromium_app_browser() -> str:
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    for base in (prog_files, prog_x86, local_app):
        if base:
            for rel in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
                cand = os.path.join(base, rel)
                if os.path.isfile(cand):
                    return cand
    return ""


def _is_non_default_desktop() -> bool:
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        h_desk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
        buf = ctypes.create_unicode_buffer(256)
        if u32.GetUserObjectInformationW(h_desk, 2, buf, 512, None):
            desk_name = (buf.value or "").strip()
            if desk_name and desk_name.lower() != "default":
                return True
    except Exception:
        pass
    return False


def _close_stale_ui_windows() -> None:
    try:
        ps_cmd = (
            "Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
            "$_.Name -in @('chrome.exe','msedge.exe') -and "
            "($_.CommandLine -like '*--app=http://127.0.0.1:8899*' -or $_.CommandLine -like '*Studio_Render_Tong_Hop_UI*') "
            "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, timeout=4, creationflags=0x08000000)
        time.sleep(0.4)
    except Exception:
        pass


def _is_ui_window_alive() -> bool:
    try:
        ps_chk = (
            "$p = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { "
            "$_.Name -in @('chrome.exe','msedge.exe') -and "
            "($_.CommandLine -like '*--app=http://127.0.0.1:8899*' -or $_.CommandLine -like '*Studio_Render_Tong_Hop_UI*') "
            "}; if ($p) { Write-Output 'ALIVE' }"
        )
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps_chk], capture_output=True, text=True, timeout=4, creationflags=0x08000000)
        return "ALIVE" in (r.stdout or "")
    except Exception:
        return True


def _open_chromium_app_window(url: str):
    cache_url = f"{url}/?v={int(time.time())}"
    browser_exe = _find_chromium_app_browser()
    if not browser_exe:
        return None
    _close_stale_ui_windows()
    UI_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    args = [
        f"--app={cache_url}",
        f"--user-data-dir={UI_PROFILE_DIR}",
        "--window-size=1480,920",
        "--window-position=80,45",
        "--disk-cache-size=1",
        "--media-cache-size=1",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,CalculateNativeWinOcclusion",
        "--disable-gpu-sandbox",
        "--proxy-bypass-list=<-loopback>",
    ]
    if os.name == "nt" and _is_non_default_desktop():
        bat_path = UI_PROFILE_DIR / "open_ui.bat"
        bat_line = '@echo off\r\nchcp 65001 >nul\r\nstart "" "' + browser_exe + '" ' + " ".join(f'"{a}"' for a in args) + "\r\n"
        bat_path.write_text(bat_line, encoding="utf-8")
        subprocess.run(
            ["schtasks", "/Create", "/TN", "StudioRenderTongHopUI", "/TR", f'"{bat_path}"', "/SC", "ONCE", "/ST", "00:00", "/IT", "/F"],
            capture_output=True, timeout=5, creationflags=0x08000000,
        )
        subprocess.run(["schtasks", "/Run", "/TN", "StudioRenderTongHopUI"], capture_output=True, timeout=5, creationflags=0x08000000)
        time.sleep(1.5)
        return None
    return subprocess.Popen([browser_exe, *args], cwd=str(ROOT_DIR))


def _shutdown_processes() -> None:
    try:
        from channels.nhat_drama.backend.voicevox_service import VoicevoxStandaloneService
        VoicevoxStandaloneService.shutdown_all_workers()
    except Exception:
        pass
    if os.name == "nt":
        for img in ("run.exe", "ffmpeg.exe", "yt-dlp.exe"):
            try:
                subprocess.run(["taskkill", "/F", "/IM", img, "/T"], capture_output=True, timeout=3, creationflags=0x08000000)
            except Exception:
                pass


def _start_server(port: int) -> None:
    import uvicorn
    from backend.server import create_app

    app = create_app(ROOT_DIR)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main() -> None:
    import atexit

    port = PORT
    if "--port" in sys.argv:
        try:
            idx = sys.argv.index("--port")
            port = int(sys.argv[idx + 1])
        except Exception:
            pass
    target_url = f"http://127.0.0.1:{port}"
    reuse_existing = _port_open(port) and _http_ready(target_url)
    if not reuse_existing:
        atexit.register(_shutdown_processes)
        print(f"Dang khoi dong Studio Render Tong Hop tai {target_url} ...")
        threading.Thread(target=_start_server, args=(port,), daemon=True).start()
        for _ in range(120):
            if _http_ready(target_url):
                break
            time.sleep(0.25)

    if not _http_ready(target_url):
        print(f"[LOI] Khong khoi dong duoc Studio Render tai {target_url} sau 30s.")
        return

    print(f"Server da san sang tai {target_url} -> Dang mo cua so giao dien...")
    ui_proc = _open_chromium_app_window(target_url)
    if ui_proc is None and not _is_ui_window_alive():
        try:
            webbrowser.open(f"{target_url}/?v={int(time.time())}")
        except Exception:
            pass

    if reuse_existing:
        return

    print("Studio Render Tong Hop da mo thanh cong!")
    try:
        while True:
            time.sleep(2.0)
            if ui_proc is not None and ui_proc.poll() is not None and not _is_ui_window_alive():
                _shutdown_processes()
                os._exit(0)
    except KeyboardInterrupt:
        _shutdown_processes()
        os._exit(0)


if __name__ == "__main__":
    main()
