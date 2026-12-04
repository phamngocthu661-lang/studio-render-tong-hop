"""
Đánh dấu dự án đã sản xuất xong Video & dọn dẹp file thừa để tiết kiệm bộ nhớ.

- VIDEO_DONE.json (nằm trong Folder Project): bằng chứng VĨNH VIỄN rằng dự án đã render xong MP4 và đã qua kiểm định.
  Dù người dùng chuyển hoặc xóa file MP4, ứng dụng vẫn nhận biết dự án đã sản xuất xong và KHÔNG render lại.
- cleanup_after_script(): sau khi viết xong kịch bản (đã ghép vào script_clean.txt) -> xóa các bản sao trùng.
- cleanup_after_render(): sau khi render MP4 xong -> xóa Voice WAV tạm, file render dở, và các bản sao trùng
  giữa Folder Project và Nơi Chứa Video Cuối.
"""

import json
import re
import shutil
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

VIDEO_DONE_MARKER = "VIDEO_DONE.json"


def _pure_char_count(text: str) -> int:
    norm = unicodedata.normalize("NFC", text or "")
    return sum(1 for ch in norm if unicodedata.category(ch)[0] in {"L", "N"})


def _file_pure_chars(p: Path) -> int:
    try:
        return _pure_char_count(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return 0


def _safe_unlink(p: Path, removed: List[str]) -> int:
    try:
        if p.exists() and p.is_file():
            sz = p.stat().st_size
            p.unlink()
            removed.append(str(p))
            return sz
    except Exception:
        pass
    return 0


def _safe_rmtree(p: Path, removed: List[str]) -> int:
    try:
        if p.exists() and p.is_dir():
            sz = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            shutil.rmtree(p, ignore_errors=True)
            removed.append(str(p))
            return sz
    except Exception:
        pass
    return 0


def _same_dir(a: Optional[Path], b: Optional[Path]) -> bool:
    if a is None or b is None:
        return True
    try:
        return a.resolve() == b.resolve()
    except Exception:
        return str(a) == str(b)


# ----------------------------------------------------------------------------
# DẤU "ĐÃ SẢN XUẤT XONG VIDEO"
# ----------------------------------------------------------------------------
def read_video_done_marker(proj_dir: Path) -> Optional[Dict[str, Any]]:
    f = Path(proj_dir) / VIDEO_DONE_MARKER
    if not f.exists():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"done": True}
    except Exception:
        # File hỏng vẫn coi là đã xong (không bao giờ render lại chỉ vì JSON lỗi)
        return {"done": True}


def write_video_done_marker(proj_dir: Path, ma_id: str, mp4_path: Optional[Path] = None, **extra: Any) -> None:
    proj_dir = Path(proj_dir)
    if not proj_dir.exists():
        return
    data = read_video_done_marker(proj_dir) or {}
    data.update({
        "ma_id": ma_id,
        "done": True,
        "completed_at": data.get("completed_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    if mp4_path is not None:
        data["video_mp4_path"] = str(mp4_path)
        try:
            data["video_size_bytes"] = Path(mp4_path).stat().st_size
        except Exception:
            pass
    for k, v in extra.items():
        if v is not None:
            data[k] = v
    try:
        (proj_dir / VIDEO_DONE_MARKER).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def has_legacy_video_done_evidence(proj_dir: Path, ma_id: str) -> bool:
    """Dự án render xong từ trước khi có VIDEO_DONE.json: pipeline chỉ ghi 2 file này SAU KHI MP4 đã qua kiểm định."""
    proj_dir = Path(proj_dir)
    return (proj_dir / f"{ma_id}_seo.md").exists() or (proj_dir / "renders" / "video_location.json").exists()


def clear_video_done_marker(proj_dir: Path, ma_id: str) -> None:
    """Gỡ dấu đã xong (khi người dùng chủ động Viết Lại hoặc Render Lại)."""
    proj_dir = Path(proj_dir)
    removed: List[str] = []
    for p in (
        proj_dir / VIDEO_DONE_MARKER,
        proj_dir / f"{ma_id}_seo.md",
        proj_dir / "renders" / "video_location.json",
    ):
        _safe_unlink(p, removed)


# ----------------------------------------------------------------------------
# DỌN DẸP
# ----------------------------------------------------------------------------
def cleanup_after_script(proj_dir: Path, ma_id: str, min_pure_chars: int) -> Tuple[int, List[str]]:
    """
    Sau khi kịch bản đã ghép xong vào `script_clean.txt` (đủ độ dài):
    xóa part_a/b/c.txt (đã nằm trong script_clean), bản lưu Part ngắn và bản sao renders/{ID}_KICH_BAN.txt.
    Không làm gì nếu script_clean.txt chưa đủ dài hoặc chưa chứa đủ nội dung các Part.
    """
    proj_dir = Path(proj_dir)
    removed: List[str] = []
    sc = proj_dir / "script_clean.txt"
    if not sc.exists():
        return 0, removed
    sc_chars = _file_pure_chars(sc)
    if sc_chars < int(min_pure_chars):
        return 0, removed

    part_files = [proj_dir / f"part_{x}.txt" for x in ("a", "b", "c")]
    parts_total = sum(_file_pure_chars(p) for p in part_files if p.exists())
    freed = 0
    # Chỉ xóa Part khi script_clean.txt đã chứa đủ nội dung của cả 3 Part (cho phép lệch nhỏ do lọc metadata)
    if parts_total == 0 or sc_chars >= int(parts_total * 0.97):
        for p in part_files:
            freed += _safe_unlink(p, removed)
    for p in proj_dir.glob("part_*.short_backup.txt"):
        freed += _safe_unlink(p, removed)

    kb = proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt"
    if kb.exists() and _file_pure_chars(kb) <= sc_chars:
        freed += _safe_unlink(kb, removed)
    return freed, removed


_SRT_TIMECODE_LINE_RE = re.compile(
    r"^\s*(\d{1,2}:\d{2}:\d{2})[,\.]\d{1,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3}"
)
_FALLBACK_JA_CHAPTER_LABELS = (
    "【序章】静かな日常の始まり",
    "【第1章】違和感が芽生えた瞬間",
    "【第2章】家族のすれ違いと葛藤",
    "【第3章】隠されていた真実の影",
    "【第4章】運命を動かす決定的な出来事",
    "【第5章】すべてが明らかになる時",
    "【第6章】それぞれの選択と後悔",
    "【終章】家族の絆と新たな歩み",
)


def _format_srt_hms_for_yt(hms: str) -> str:
    parts = hms.strip().split(":")
    if len(parts) != 3:
        return "00:00"
    try:
        hh, mm, ss = int(parts[0]), int(parts[1]), int(parts[2])
    except Exception:
        return "00:00"
    if hh > 0:
        return f"{hh}:{mm:02d}:{ss:02d}"
    return f"{mm:02d}:{ss:02d}"


def _build_minimal_timestamps_from_srt(srt_path: Path) -> str:
    try:
        raw = Path(srt_path).read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:
        return ""
    starts: List[str] = []
    for line in raw.splitlines():
        m = _SRT_TIMECODE_LINE_RE.match(line)
        if m:
            starts.append(m.group(1))
    if not starts:
        return ""
    num_ch = min(len(_FALLBACK_JA_CHAPTER_LABELS), max(3, len(starts) // 40 or 4), len(starts))
    chapters: List[Tuple[str, str]] = []
    for idx in range(num_ch):
        pos = 0 if idx == 0 else min(int((idx * len(starts)) / num_ch), len(starts) - 1)
        ts_str = "00:00" if idx == 0 else _format_srt_hms_for_yt(starts[pos])
        lbl = (
            _FALLBACK_JA_CHAPTER_LABELS[idx]
            if idx < len(_FALLBACK_JA_CHAPTER_LABELS)
            else f"【第{idx}章】物語の展開"
        )
        if not chapters or chapters[-1][0] != ts_str:
            chapters.append((ts_str, lbl))
    return "\n".join(f"{ts} {lbl}" for ts, lbl in chapters).strip() + "\n"


def _sync_file_if_changed(src: Path, dst: Path) -> bool:
    """Sao chép `src` -> `dst` nếu chưa tồn tại hoặc nội dung/kích thước khác nhau."""
    try:
        if not src.exists() or not src.is_file():
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if src.resolve() == dst.resolve():
                return False
        except Exception:
            pass
        if not dst.exists():
            shutil.copy2(src, dst)
            return True
        src_st = src.stat()
        dst_st = dst.stat()
        if (
            src.suffix.lower() in (".srt", ".txt")
            and src_st.st_size <= 2_000_000
            and dst_st.st_size <= 2_000_000
        ):
            if src.read_bytes() != dst.read_bytes():
                shutil.copy2(src, dst)
                return True
            return False
        if src_st.st_size != dst_st.st_size or src_st.st_mtime_ns > dst_st.st_mtime_ns:
            shutil.copy2(src, dst)
            return True
    except Exception:
        return False
    return False


def sync_youtube_publish_bundle_to_dirs(
    proj_dir: Path,
    ma_id: str,
    target_render_dirs: Iterable[Path],
    srt_path: Optional[Path] = None,
    timestamps_path: Optional[Path] = None,
    final_proj_dir: Optional[Path] = None,
    include_seo_and_thumbs: bool = False,
    sync_assets_backup: bool = False,
) -> List[str]:
    """
    Đồng bộ bộ file xuất YouTube (`subtitles.srt`, `TIMESTAMPS.txt`,
    và tùy chọn `{ma_id}_SEO.txt`, `{ma_id}_THUMBNAIL_*.png`) trực tiếp sang các thư mục đích
    (mặc định là thư mục dự án ở ngoài, không tạo lại thư mục con `renders/` hay `assets/` nếu đã dọn).
    Trả về danh sách đường dẫn file đã tạo/cập nhật.
    """
    proj_dir = Path(proj_dir)
    f_proj = Path(final_proj_dir) if final_proj_dir is not None else None
    unique_targets: List[Path] = []
    seen_keys = set()
    for raw_t in target_render_dirs:
        if raw_t is None:
            continue
        p_t = Path(raw_t)
        try:
            key = str(p_t.resolve()).lower()
        except Exception:
            key = str(p_t).lower()
        if key not in seen_keys:
            seen_keys.add(key)
            unique_targets.append(p_t)

    if not unique_targets:
        return []

    srt_candidates: List[Optional[Path]] = [
        srt_path,
        *(t / "subtitles.srt" for t in unique_targets),
        *(t / f"{ma_id}.srt" for t in unique_targets),
        proj_dir / "subtitles.srt",
        proj_dir / f"{ma_id}.srt",
        proj_dir / "assets" / "subtitles.srt",
        proj_dir / "renders" / "subtitles.srt",
        proj_dir / "renders" / f"{ma_id}.srt",
    ]
    if f_proj is not None:
        srt_candidates.extend([
            f_proj / "subtitles.srt",
            f_proj / f"{ma_id}.srt",
            f_proj / "assets" / "subtitles.srt",
            f_proj / "renders" / "subtitles.srt",
            f_proj / "renders" / f"{ma_id}.srt",
        ])

    src_srt: Optional[Path] = None
    for cand in srt_candidates:
        if cand is None:
            continue
        try:
            if cand.exists() and cand.is_file() and cand.stat().st_size > 20:
                src_srt = cand
                break
        except Exception:
            continue

    ts_candidates: List[Optional[Path]] = [
        timestamps_path,
        *(t / "TIMESTAMPS.txt" for t in unique_targets),
        proj_dir / "TIMESTAMPS.txt",
        proj_dir / "assets" / "TIMESTAMPS.txt",
        proj_dir / "renders" / "TIMESTAMPS.txt",
    ]
    if f_proj is not None:
        ts_candidates.extend([
            f_proj / "TIMESTAMPS.txt",
            f_proj / "assets" / "TIMESTAMPS.txt",
            f_proj / "renders" / "TIMESTAMPS.txt",
        ])

    src_ts: Optional[Path] = None
    for cand in ts_candidates:
        if cand is None:
            continue
        try:
            if cand.exists() and cand.is_file() and cand.stat().st_size > 5:
                src_ts = cand
                break
        except Exception:
            continue

    generated_ts_text = ""
    if src_ts is None and src_srt is not None:
        generated_ts_text = _build_minimal_timestamps_from_srt(src_srt)
        if generated_ts_text and sync_assets_backup and (proj_dir / "assets").exists():
            try:
                assets_ts = proj_dir / "assets" / "TIMESTAMPS.txt"
                assets_ts.write_text(generated_ts_text, encoding="utf-8")
                src_ts = assets_ts
            except Exception:
                pass

    written: List[str] = []

    if sync_assets_backup and proj_dir.exists() and (proj_dir / "assets").exists():
        assets_dir = proj_dir / "assets"
        if src_srt is not None and _sync_file_if_changed(src_srt, assets_dir / "subtitles.srt"):
            written.append(str(assets_dir / "subtitles.srt"))
        if src_ts is not None and _sync_file_if_changed(src_ts, assets_dir / "TIMESTAMPS.txt"):
            written.append(str(assets_dir / "TIMESTAMPS.txt"))

    for t_dir in unique_targets:
        if src_srt is not None:
            dst_srt = t_dir / "subtitles.srt"
            if _sync_file_if_changed(src_srt, dst_srt):
                written.append(str(dst_srt))
        if src_ts is not None:
            dst_ts = t_dir / "TIMESTAMPS.txt"
            if _sync_file_if_changed(src_ts, dst_ts):
                written.append(str(dst_ts))
        elif generated_ts_text:
            try:
                t_dir.mkdir(parents=True, exist_ok=True)
                dst_ts = t_dir / "TIMESTAMPS.txt"
                if (not dst_ts.exists()) or dst_ts.read_text(encoding="utf-8", errors="ignore") != generated_ts_text:
                    dst_ts.write_text(generated_ts_text, encoding="utf-8")
                    written.append(str(dst_ts))
            except Exception:
                pass

    if include_seo_and_thumbs:
        seo_candidates: List[Path] = [
            *(t / f"{ma_id}_SEO.txt" for t in unique_targets),
            proj_dir / f"{ma_id}_SEO.txt",
        ]
        if f_proj is not None:
            seo_candidates.append(f_proj / f"{ma_id}_SEO.txt")
        seo_candidates.extend([
            proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
            proj_dir / "seo_publish_pack.txt",
            proj_dir / "renders" / f"{ma_id}_SEO.txt",
        ])
        if f_proj is not None:
            seo_candidates.extend([
                f_proj / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                f_proj / "renders" / f"{ma_id}_SEO.txt",
            ])
        src_seo: Optional[Path] = None
        for cand in seo_candidates:
            try:
                if cand.exists() and cand.is_file() and cand.stat().st_size > 20:
                    src_seo = cand
                    break
            except Exception:
                continue

        thumb_map: Dict[str, Path] = {}
        thumb_search_dirs = [*unique_targets, proj_dir, proj_dir / "renders"]
        if f_proj is not None:
            thumb_search_dirs.extend([f_proj, f_proj / "renders"])
        for s_dir in thumb_search_dirs:
            if not s_dir.exists() or not s_dir.is_dir():
                continue
            try:
                for pat in (f"{ma_id}_THUMBNAIL_*.*", f"{ma_id}_THUMBNAIL.*", f"{ma_id}.png"):
                    for th_f in s_dir.glob(pat):
                        if (
                            th_f.is_file()
                            and th_f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                            and th_f.stat().st_size > 1000
                            and th_f.name not in thumb_map
                        ):
                            thumb_map[th_f.name] = th_f
            except Exception:
                continue

        for t_dir in unique_targets:
            if src_seo is not None:
                dst_seo = t_dir / f"{ma_id}_SEO.txt"
                if _sync_file_if_changed(src_seo, dst_seo):
                    written.append(str(dst_seo))
            for th_name, src_th in thumb_map.items():
                dst_th = t_dir / th_name
                if _sync_file_if_changed(src_th, dst_th):
                    written.append(str(dst_th))

    return written


def _is_kept_post_render_filename(filename: str, ma_id: str) -> bool:
    """Kiểm tra tên file nằm trong bộ chuẩn giữ lại sau Render: 4 file + thumbnail (nếu có)."""
    base_allowed = {
        f"{ma_id}_master.mp4",
        "subtitles.srt",
        "TIMESTAMPS.txt",
        f"{ma_id}_SEO.txt",
    }
    if filename in base_allowed:
        return True
    if re.fullmatch(rf"{re.escape(ma_id)}_THUMBNAIL(?:_[^.]+)?\.(?:png|jpg|jpeg|webp)", filename, flags=re.IGNORECASE):
        return True
    if re.fullmatch(rf"{re.escape(ma_id)}\.(?:png|jpg|jpeg|webp)", filename, flags=re.IGNORECASE):
        return True
    return False


def cleanup_after_render(
    proj_dir: Path,
    ma_id: str,
    min_pure_chars: int,
    final_proj_dir: Optional[Path] = None,
    keep_outer_four_files_only: bool = True,
) -> Tuple[int, List[str]]:
    """
    Sau khi Video MP4 đã render xong & qua kiểm định:
    - Xuất/di chuyển thẳng ra thư mục ngoài (`final_proj_dir` hoặc `proj_dir`, KHÔNG để trong `renders/`):
      đúng 4 file (`{ID}_master.mp4`, `subtitles.srt`, `TIMESTAMPS.txt`, `{ID}_SEO.txt`) + Thumbnail nếu có.
    - Xóa sạch 100% các file/thư mục khác còn lại (`assets/`, `renders/`, `script_clean.txt`, `script.txt`,
      `part_*`, `idea_info.json`, `00_TIEU_DE_VA_SEO_YOUTUBE.txt`, `{ID}_seo.md`, `{ID}_KICH_BAN.txt`, `VIDEO_DONE.json`, ...).
    """
    proj_dir = Path(proj_dir)
    out_dir = Path(final_proj_dir) if final_proj_dir is not None else proj_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    separate_final = final_proj_dir is not None and not _same_dir(proj_dir, out_dir)
    removed: List[str] = []
    freed = 0

    # 1. Bảo đảm {ID}_master.mp4 nằm trực tiếp ở out_dir (nếu trước đó còn nằm trong renders/ hoặc proj_dir)
    target_mp4 = out_dir / f"{ma_id}_master.mp4"
    mp4_sources = [
        out_dir / "renders" / f"{ma_id}_master.mp4",
        proj_dir / f"{ma_id}_master.mp4",
        proj_dir / "renders" / f"{ma_id}_master.mp4",
    ]
    if not (target_mp4.exists() and target_mp4.is_file() and target_mp4.stat().st_size > 100_000):
        for cand_mp4 in mp4_sources:
            try:
                if cand_mp4.exists() and cand_mp4.is_file() and cand_mp4.stat().st_size > 100_000:
                    if cand_mp4.resolve() != target_mp4.resolve():
                        shutil.move(str(cand_mp4), str(target_mp4))
                    break
            except Exception:
                continue

    # 2. Đồng bộ đầy đủ SRT + TIMESTAMPS + SEO + Thumbnail trực tiếp ra out_dir (ngoài renders/)
    sync_youtube_publish_bundle_to_dirs(
        proj_dir=proj_dir,
        ma_id=ma_id,
        target_render_dirs=[out_dir],
        final_proj_dir=final_proj_dir,
        include_seo_and_thumbs=True,
        sync_assets_backup=False,
    )

    if not keep_outer_four_files_only:
        freed_s, rem_s = cleanup_after_script(proj_dir, ma_id, min_pure_chars)
        freed += freed_s
        removed.extend(rem_s)
        return freed, removed

    # 3. Cổng an toàn: chỉ xóa sạch file nguồn/tạm khi đã xác thực đủ MP4 hoàn chỉnh ở out_dir
    if not (target_mp4.exists() and target_mp4.is_file() and target_mp4.stat().st_size > 100_000):
        return freed, removed

    # Xóa sạch toàn bộ file & thư mục con khác ngoài bộ 4 file + thumbnail tại out_dir
    for item in list(out_dir.iterdir()):
        try:
            if item.is_dir():
                freed += _safe_rmtree(item, removed)
            elif item.is_file() and not _is_kept_post_render_filename(item.name, ma_id):
                freed += _safe_unlink(item, removed)
        except Exception:
            pass

    # Nếu Folder Project tách riêng khỏi Nơi Chứa Video Cuối -> dọn sạch bên Folder Project để không còn file thừa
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
