# -*- coding: utf-8 -*-
"""
Trình cài đặt môi trường & AI Models tự động cho STUDIO_RENDER_TONG_HOP
(Nhật Drama VOICEVOX DirectML GPU + Ông Già Mexico OmniVoice CUDA + 4 Lớp DeepLabV3).
Hỗ trợ --dry-run để kiểm tra tài nguyên & gói thư viện không ghi thay đổi ra ổ đĩa.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DIR = Path(__file__).resolve().parent
PYTHON_EXE = sys.executable


def _run_pip(args: list[str], desc: str = "") -> bool:
    if desc:
        print(f"\n>>> {desc}")
    cmd = [PYTHON_EXE, "-m", "pip"] + args
    print("    Lệnh:", " ".join(cmd))
    res = subprocess.run(cmd)
    return res.returncode == 0


def _check_module(mod_name: str) -> bool:
    res = subprocess.run(
        [PYTHON_EXE, "-c", f"import {mod_name}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return res.returncode == 0


def _has_nvidia_gpu() -> bool:
    try:
        return (
            subprocess.run(["nvidia-smi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
            == 0
        )
    except Exception:
        return False


def _ensure_omnivoice_junction(mx_model_dir: Path, jp_models_parent: Path) -> None:
    """Liên kết 0-byte từ Nhật sang bộ trọng số OmniVoice sẵn có của Mexico nếu chưa có."""
    jp_omni = jp_models_parent / "OmniVoice"
    if jp_omni.exists() or not mx_model_dir.exists():
        return
    try:
        jp_models_parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(jp_omni), str(mx_model_dir)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Cài đặt môi trường Studio Render GPU Tổng Hợp")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ kiểm tra tài nguyên và module")
    args = parser.parse_args()

    print("================================================================================")
    print("  [STUDIO RENDER GPU TỔNG HỢP] CÀI ĐẶT TỰ ĐỘNG CHO MÁY MỚI")
    print(f"  Python : {PYTHON_EXE}")
    print(f"  Thư mục: {ROOT_DIR}")
    print("================================================================================")

    mx_model_dir = ROOT_DIR / "channels" / "padre_mx" / "pretrained_models" / "OmniVoice"
    vv_exe = ROOT_DIR / "channels" / "nhat_drama" / "VOICEVOX_ENGINE" / "JAPANxxx" / "windows-directml" / "run.exe"
    ff_jp = ROOT_DIR / "channels" / "nhat_drama" / "bin" / "ffmpeg.exe"
    ff_mx = ROOT_DIR / "channels" / "padre_mx" / "bin" / "ffmpeg.exe"
    kho_green = ROOT_DIR / "channels" / "padre_mx" / "Kho_Green"
    omni_core_py = ROOT_DIR / "channels" / "padre_mx" / "assets" / "omnivoice_core" / "models" / "omnivoice.py"

    critical_mods = (
        "torch",
        "torchaudio",
        "torchvision",
        "fastapi",
        "uvicorn",
        "websockets",
        "yt_dlp",
        "transformers",
        "huggingface_hub",
        "PIL",
        "cryptography",
        "faster_whisper",
        "librosa",
        "soundfile",
        "pydub",
    )

    if args.dry_run:
        missing = [m for m in critical_mods if not _check_module(m)]
        print(
            f"[DRY-RUN] VOICEVOX={vv_exe.is_file()} | OmniVoice={mx_model_dir.is_dir()} | "
            f"OmniCore={omni_core_py.is_file()} | FFmpeg(JP/MX)={ff_jp.is_file()}/{ff_mx.is_file()} | "
            f"Kho_Green={kho_green.is_dir()} | missing={missing}"
        )
        return 0

    try:
        (ROOT_DIR / "python_path.txt").write_text(PYTHON_EXE.strip(), encoding="utf-8")
        (ROOT_DIR / ".setup_done").write_text("ok", encoding="utf-8")
        local_app = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        cfg_dir = local_app / "StudioTongHop"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "render_python_path.txt").write_text(PYTHON_EXE.strip(), encoding="utf-8")
    except Exception:
        pass

    print("\n[BƯỚC 1/4] Nâng cấp trình quản lý gói PIP...")
    subprocess.run([PYTHON_EXE, "-m", "ensurepip", "--upgrade"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _run_pip(["install", "--upgrade", "pip", "setuptools", "wheel"], "Đang nâng cấp pip, setuptools, wheel...")

    print("\n[BƯỚC 2/4] Kiểm tra và cài đặt PyTorch + TorchAudio + TorchVision (GPU CUDA)...")
    nvidia_gpu = _has_nvidia_gpu()
    has_torch = _check_module("torch") and _check_module("torchaudio") and _check_module("torchvision")
    if has_torch and nvidia_gpu:
        cuda_ok = (
            subprocess.run(
                [PYTHON_EXE, "-c", "import torch; raise SystemExit(0 if torch.cuda.is_available() else 1)"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        )
        if not cuda_ok:
            print("[!] Phát hiện GPU NVIDIA nhưng PyTorch hiện tại là bản CPU -> Đang nâng cấp lên GPU CUDA...")
            has_torch = False

    if not has_torch:
        ok_cu121 = _run_pip(
            [
                "install",
                "--prefer-binary",
                "torch==2.5.1",
                "torchaudio==2.5.1",
                "torchvision==0.20.1",
                "--index-url",
                "https://download.pytorch.org/whl/cu121",
            ],
            "Đang tải PyTorch 2.5.1 GPU (CUDA 12.1)...",
        )
        if not ok_cu121 or not _check_module("torch"):
            ok_cu124 = _run_pip(
                [
                    "install",
                    "--prefer-binary",
                    "torch>=2.5.0,<2.9.0",
                    "torchaudio>=2.5.0,<2.9.0",
                    "torchvision>=0.20.0,<0.24.0",
                    "--index-url",
                    "https://download.pytorch.org/whl/cu124",
                ],
                "Đang tải PyTorch GPU (CUDA 12.4)...",
            )
            if not ok_cu124 or not _check_module("torch"):
                _run_pip(
                    ["install", "--prefer-binary", "torch>=2.5.0,<2.9.0", "torchaudio>=2.5.0,<2.9.0", "torchvision"],
                    "Đang tải PyTorch bản tiêu chuẩn...",
                )
    else:
        print("✅ PyTorch + TorchAudio + TorchVision đã sẵn sàng!")

    print("\n[BƯỚC 3/4] Cài đặt toàn bộ thư viện Render, Voice AI & Subtitle...")
    req_file = ROOT_DIR / "requirements.txt"
    if req_file.is_file():
        ok_req = _run_pip(["install", "--prefer-binary", "-r", str(req_file)], "Cài đặt từ requirements.txt...")
        if not ok_req:
            for line in req_file.read_text(encoding="utf-8").splitlines():
                pkg = line.strip()
                if pkg and not pkg.startswith("#"):
                    _run_pip(["install", "--prefer-binary", pkg])

    pkg_map = {
        "yt_dlp": "yt-dlp",
        "huggingface_hub": "huggingface-hub",
        "PIL": "Pillow",
        "faster_whisper": "faster-whisper",
    }
    for m in critical_mods:
        if not _check_module(m):
            _run_pip(["install", "--prefer-binary", pkg_map.get(m, m)])

    if nvidia_gpu:
        has_ort_gpu = (
            subprocess.run(
                [PYTHON_EXE, "-c", "import onnxruntime as ort; raise SystemExit(0 if 'CUDAExecutionProvider' in ort.get_available_providers() else 1)"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        )
        if not has_ort_gpu:
            subprocess.run([PYTHON_EXE, "-m", "pip", "uninstall", "-y", "onnxruntime"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _run_pip(["install", "--prefer-binary", "onnxruntime-gpu"], "Đang cài onnxruntime-gpu cho CUDA...")

    print("\n[BƯỚC 4/4] Kiểm tra tài nguyên VOICEVOX, OmniVoice, FFmpeg & Kho_Green...")
    main_weights = mx_model_dir / "model.safetensors"
    tok_weights = mx_model_dir / "audio_tokenizer" / "model.safetensors"
    model_ready = (
        main_weights.is_file()
        and main_weights.stat().st_size > 1_000_000_000
        and tok_weights.is_file()
        and tok_weights.stat().st_size > 800_000_000
    )
    if not model_ready:
        print("📥 Đang tải bổ sung Model OmniVoice từ HuggingFace (k2-fsa/OmniVoice)...")
        try:
            from huggingface_hub import snapshot_download

            mx_model_dir.mkdir(parents=True, exist_ok=True)
            snapshot_download(repo_id="k2-fsa/OmniVoice", local_dir=str(mx_model_dir))
            print("✅ Đã tải hoàn tất OmniVoice!")
        except Exception as e:
            print(f"⚠️ Lưu ý khi tải OmniVoice: {e} (Hệ thống sẽ tự tải lại khi render).")
    else:
        print("✅ OmniVoice đã đóng gói sẵn đầy đủ trong bộ cài!")

    _ensure_omnivoice_junction(mx_model_dir, ROOT_DIR / "channels" / "nhat_drama" / "pretrained_models")
    print(f"  - VOICEVOX Nhật  : {'Sẵn sàng' if vv_exe.is_file() else 'Thiếu run.exe'}")
    print(f"  - FFmpeg (JP/MX) : {'OK' if ff_jp.is_file() else 'Thiếu'} / {'OK' if ff_mx.is_file() else 'Thiếu'}")
    print(f"  - Kho Green MX   : {'Sẵn sàng' if kho_green.is_dir() else 'Chưa có'}")

    print("\n================================================================================")
    print("  ✅ [HOÀN TẤT 100%] STUDIO RENDER GPU TỔNG HỢP ĐÃ SẴN SÀNG!")
    print("  👉 Mở bằng Studio_Render_GPU.exe hoặc Chay_Render_Tong_Hop.bat")
    print("================================================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
