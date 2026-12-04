# -*- coding: utf-8 -*-
"""
Dọn dẹp tệp trung gian sau khi Render Video MP4 cho chế độ RENDER ONLY (Mexico Ông Già).

Quy chuẩn đầu ra sạch ngoài thư mục dự án / nơi lưu video (KHÔNG dùng thư mục con renders/):
- `{ma_id}_master.mp4`
- `subtitles.srt`
- `TIMESTAMPS.txt`
- `{ma_id}_SEO.txt`
- `THUMBNAIL-NENXANH.png` (9:16 nền xanh dùng cho dựng video & lưu trữ kênh)
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import List, Optional, Tuple


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except Exception:
        return os.path.abspath(str(a)) == os.path.abspath(str(b))


def _sync_file_if_changed(src: Path, dst: Path) -> bool:
    try:
        if not src.exists() or not src.is_file():
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() and dst.is_file():
            try:
                if src.resolve() == dst.resolve():
                    return False
                if dst.stat().st_size == src.stat().st_size and dst.read_bytes() == src.read_bytes():
                    return False
            except Exception:
                pass
        shutil.copy2(src, dst)
        return True
    except Exception:
        return False


def _safe_unlink(path: Path, removed: List[str]) -> int:
    try:
        sz = path.stat().st_size if path.exists() else 0
        path.unlink()
        removed.append(str(path))
        return int(sz)
    except Exception:
        return 0


def _safe_rmtree(path: Path, removed: List[str]) -> int:
    freed = 0
    try:
        if path.exists():
            for f in path.rglob("*"):
                if f.is_file():
                    try:
                        freed += int(f.stat().st_size)
                    except Exception:
                        pass
            shutil.rmtree(path, ignore_errors=True)
            removed.append(str(path))
    except Exception:
        pass
    return freed


def _is_kept_post_render_filename(filename: str, ma_id: str) -> bool:
    """Bộ 4 file kết quả + `THUMBNAIL-NENXANH.png` giữ lại ở thư mục ngoài sau Render."""
    base_allowed = {
        f"{ma_id}_master.mp4",
        "subtitles.srt",
        "TIMESTAMPS.txt",
        f"{ma_id}_SEO.txt",
        "THUMBNAIL-NENXANH.png",
    }
    if filename in base_allowed:
        return True
    if re.fullmatch(rf"{re.escape(ma_id)}_THUMBNAIL_NENXANH\.(?:png|jpg|jpeg|webp)", filename, flags=re.IGNORECASE):
        return True
    return False


def cleanup_empty_renders_dir(proj_dir: Path) -> bool:
    rdir = Path(proj_dir) / "renders"
    if rdir.exists() and rdir.is_dir():
        try:
            if not any(rdir.iterdir()):
                rdir.rmdir()
                return True
        except Exception:
            pass
    return False


def sync_youtube_publish_bundle_to_dirs(
    *,
    proj_dir: Path,
    ma_id: str,
    target_render_dirs: List[Path],
    final_proj_dir: Optional[Path] = None,
    include_seo_and_thumbs: bool = True,
    sync_assets_backup: bool = False,
) -> List[str]:
    proj_dir = Path(proj_dir)
    f_proj = Path(final_proj_dir) if final_proj_dir is not None else None
    unique_targets: List[Path] = []
    for td in target_render_dirs:
        if td is None:
            continue
        if not any(_same_dir(td, x) for x in unique_targets):
            unique_targets.append(Path(td))

    written: List[str] = []
    assets_dir = proj_dir / "assets"

    src_srt = next(
        (
            c
            for c in (
                *(t / "subtitles.srt" for t in unique_targets),
                proj_dir / "subtitles.srt",
                proj_dir / "renders" / "subtitles.srt",
                assets_dir / "subtitles.srt",
                proj_dir / "renders" / f"{ma_id}.srt",
                f_proj / "renders" / "subtitles.srt" if f_proj else None,
                f_proj / f"{ma_id}.srt" if f_proj else None,
            )
            if c is not None and c.exists() and c.is_file() and c.stat().st_size > 10
        ),
        None,
    )
    src_ts = next(
        (
            c
            for c in (
                *(t / "TIMESTAMPS.txt" for t in unique_targets),
                proj_dir / "TIMESTAMPS.txt",
                proj_dir / "renders" / "TIMESTAMPS.txt",
                assets_dir / "TIMESTAMPS.txt",
                proj_dir / "renders" / f"{ma_id}_TIMESTAMPS.txt",
                f_proj / "renders" / "TIMESTAMPS.txt" if f_proj else None,
                f_proj / f"{ma_id}_TIMESTAMPS.txt" if f_proj else None,
            )
            if c is not None and c.exists() and c.is_file() and c.stat().st_size > 5
        ),
        None,
    )

    src_seo = None
    src_green = None
    if include_seo_and_thumbs:
        src_seo = next(
            (
                c
                for c in (
                    *(t / f"{ma_id}_SEO.txt" for t in unique_targets),
                    proj_dir / f"{ma_id}_SEO.txt",
                    proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                    proj_dir / "seo_publish_pack.txt",
                    proj_dir / "renders" / f"{ma_id}_SEO.txt",
                    f_proj / f"{ma_id}_SEO.txt" if f_proj else None,
                )
                if c is not None and c.exists() and c.is_file() and c.stat().st_size > 10
            ),
            None,
        )
        src_green = next(
            (
                c
                for c in (
                    *(t / "THUMBNAIL-NENXANH.png" for t in unique_targets),
                    proj_dir / "THUMBNAIL-NENXANH.png",
                    proj_dir / f"{ma_id}_THUMBNAIL_NENXANH.png",
                    proj_dir / "renders" / "THUMBNAIL-NENXANH.png",
                    f_proj / "THUMBNAIL-NENXANH.png" if f_proj else None,
                )
                if c is not None and c.exists() and c.is_file() and c.stat().st_size > 1000
            ),
            None,
        )

    for t_dir in unique_targets:
        t_dir.mkdir(parents=True, exist_ok=True)
        if src_srt and _sync_file_if_changed(src_srt, t_dir / "subtitles.srt"):
            written.append(str(t_dir / "subtitles.srt"))
        if src_ts and _sync_file_if_changed(src_ts, t_dir / "TIMESTAMPS.txt"):
            written.append(str(t_dir / "TIMESTAMPS.txt"))
        if src_seo and _sync_file_if_changed(src_seo, t_dir / f"{ma_id}_SEO.txt"):
            written.append(str(t_dir / f"{ma_id}_SEO.txt"))
        if src_green and _sync_file_if_changed(src_green, t_dir / "THUMBNAIL-NENXANH.png"):
            written.append(str(t_dir / "THUMBNAIL-NENXANH.png"))

    if sync_assets_backup and assets_dir.exists():
        if src_srt:
            _sync_file_if_changed(src_srt, assets_dir / "subtitles.srt")
        if src_ts:
            _sync_file_if_changed(src_ts, assets_dir / "TIMESTAMPS.txt")
    return written


def cleanup_after_render(
    proj_dir: Path,
    ma_id: str,
    min_pure_chars: int = 300,
    final_proj_dir: Optional[Path] = None,
    keep_outer_four_files_only: bool = True,
) -> Tuple[int, List[str]]:
    """
    Sau khi Video MP4 đã render xong:
    - Xuất thẳng ra thư mục ngoài (`out_dir`, bỏ `renders/`):
      `{ma_id}_master.mp4`, `subtitles.srt`, `TIMESTAMPS.txt`, `{ma_id}_SEO.txt`, `THUMBNAIL-NENXANH.png`.
    - Xóa toàn bộ thư mục/tệp trung gian (`renders/`, `assets/`, `script_green_images/`, `part_*`, `THUMBNAIL.png`...)
      khi MP4 đã hợp lệ (> 50 KB).
    """
    proj_dir = Path(proj_dir)
    out_dir = Path(final_proj_dir) if final_proj_dir is not None else proj_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    separate_final = final_proj_dir is not None and not _same_dir(proj_dir, out_dir)
    removed: List[str] = []
    freed = 0

    target_mp4 = out_dir / f"{ma_id}_master.mp4"
    mp4_sources = [
        out_dir / "renders" / f"{ma_id}_master.mp4",
        proj_dir / f"{ma_id}_master.mp4",
        proj_dir / "renders" / f"{ma_id}_master.mp4",
    ]
    if not (target_mp4.exists() and target_mp4.is_file() and target_mp4.stat().st_size > 50_000):
        for cand_mp4 in mp4_sources:
            try:
                if cand_mp4.exists() and cand_mp4.is_file() and cand_mp4.stat().st_size > 50_000:
                    if cand_mp4.resolve() != target_mp4.resolve():
                        shutil.move(str(cand_mp4), str(target_mp4))
                    break
            except Exception:
                continue

    sync_youtube_publish_bundle_to_dirs(
        proj_dir=proj_dir,
        ma_id=ma_id,
        target_render_dirs=[out_dir],
        final_proj_dir=final_proj_dir,
        include_seo_and_thumbs=True,
        sync_assets_backup=False,
    )

    if not keep_outer_four_files_only:
        cleanup_empty_renders_dir(proj_dir)
        return freed, removed

    # Cổng an toàn: chỉ dọn khi MP4 thực sự hợp lệ (> 50 KB)
    if not (target_mp4.exists() and target_mp4.is_file() and target_mp4.stat().st_size > 50_000):
        return freed, removed

    for item in list(out_dir.iterdir()):
        try:
            if item.is_dir():
                freed += _safe_rmtree(item, removed)
            elif item.is_file() and not _is_kept_post_render_filename(item.name, ma_id):
                freed += _safe_unlink(item, removed)
        except Exception:
            pass

    if separate_final and proj_dir.exists():
        for item in list(proj_dir.iterdir()):
            try:
                if item.is_dir():
                    freed += _safe_rmtree(item, removed)
                elif item.is_file():
                    freed += _safe_unlink(item, removed)
            except Exception:
                pass
        try:
            if proj_dir.exists() and not any(proj_dir.iterdir()):
                proj_dir.rmdir()
        except Exception:
            pass

    return freed, removed
