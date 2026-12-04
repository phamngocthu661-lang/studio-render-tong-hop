# -*- coding: utf-8 -*-
"""
Hàm dùng chung cho chuẩn hóa URL, trích xuất/kiểm tra ID Video Stock (YouTube/Pexels/Pixabay)
và truy xuất link nguồn khi sử dụng hoặc trước khi tải Stock trên cả 2 kênh Render.
"""

from pathlib import Path
import re
from typing import Any, Dict, List, Optional

_MACHINE_PREFIXES = ("DESKTOP-", "LAPTOP-", "PC-", "WIN-", "WORKSTATION")


def is_valid_stock_id(vid_id: str) -> bool:
    """Kiểm tra mã ID video nguồn hợp lệ (PX_*, PB_* hoặc YouTube 11 ký tự)."""
    if not vid_id:
        return False
    s = str(vid_id).strip()
    upper_s = s.upper()
    if upper_s.startswith(_MACHINE_PREFIXES) or upper_s.startswith("PXPB_"):
        return False
    if re.match(r"^(?:PX|PB)_\d+$", s):
        return True
    if re.match(r"^[0-9A-Za-z_-]{11}$", s):
        return True
    return False


def extract_youtube_id(url: str) -> Optional[str]:
    """Trích xuất ID video YouTube 11 ký tự từ URL YouTube hoặc chuỗi ID hợp lệ."""
    if not url:
        return None
    u = str(url).strip()
    if "://" in u or re.search(r"(?:youtube\.com|youtu\.be|youtube-nocookie\.com)", u, re.IGNORECASE):
        if not re.search(r"(?:youtube\.com|youtu\.be|youtube-nocookie\.com)", u, re.IGNORECASE):
            return None
    patterns = (
        r"(?:v=|vi=)([0-9A-Za-z_-]{11})(?:[&#?/]|$)",
        r"(?:youtu\.be/|youtube\.com/(?:embed|v|shorts|live)/)([0-9A-Za-z_-]{11})(?:[&#?/]|$)",
    )
    for pattern in patterns:
        match = re.search(pattern, u, re.IGNORECASE)
        if match:
            cand = match.group(1)
            if is_valid_stock_id(cand):
                return cand
    if re.match(r"^[0-9A-Za-z_-]{11}$", u) and is_valid_stock_id(u):
        return u
    return None


def extract_stock_id_from_url(url: str) -> Optional[str]:
    """Trích xuất mã ID nguồn (PX_*, PB_* hoặc YouTube 11 ký tự) từ URL bất kỳ."""
    if not url:
        return None
    u = str(url).strip()

    for px_pat in (
        r"pexels\.com/video-files/(\d+)",
        r"pexels\.com/videos?/(?:[^/\s?#]*-)?(\d+)(?:[/?#]|$)",
    ):
        m_px = re.search(px_pat, u, re.IGNORECASE)
        if m_px:
            return f"PX_{m_px.group(1)}"

    for pb_pat in (
        r"pixabay\.com/video/\d+/\d+/\d+/(\d+)",
        r"pixabay\.com/videos/(?:[^/\s?#]*-)?(\d+)(?:[/?#]|$)",
    ):
        m_pb = re.search(pb_pat, u, re.IGNORECASE)
        if m_pb:
            return f"PB_{m_pb.group(1)}"

    yt_id = extract_youtube_id(u)
    if yt_id:
        return yt_id
    return None


def normalize_stock_url(url: Optional[str]) -> str:
    """
    Chuẩn hóa URL Stock để so khớp chống trùng chính xác:
    - Với YouTube: giữ nguyên dạng chuẩn https://www.youtube.com/watch?v=<id>, tuyệt đối không cắt thành /watch.
    - Với CDN Pexels/Pixabay: loại bỏ query token tạm (?token=..., ?utm=...) để tránh lách check trùng.
    """
    if not url:
        return ""
    u = str(url).strip()
    if not u:
        return ""

    yt_id = extract_youtube_id(u)
    if yt_id:
        return f"https://www.youtube.com/watch?v={yt_id}"

    no_frag = u.split("#", 1)[0].strip()
    base, has_q, _query = no_frag.partition("?")
    if re.search(r"/watch/?$", base, re.IGNORECASE):
        return no_frag

    if has_q:
        return base.rstrip("/")
    return no_frag.rstrip("/")


def is_polluted_watch_url(url: Optional[str]) -> bool:
    """Kiểm tra URL YouTube bị cụt đuôi (ví dụ https://www.youtube.com/watch) không mang ID."""
    if not url:
        return True
    s = str(url).strip().rstrip("/")
    return bool(re.match(r"^https?://(?:www\.|m\.)?youtube\.com/watch$", s, re.IGNORECASE))


def check_id_or_url_used(
    yt_id: Optional[str],
    url: Optional[str],
    used_ids: Dict[str, Any],
    all_links: Optional[List[str]] = None,
    imported_sources: Optional[Dict[str, Any]] = None,
) -> bool:
    """Kiểm tra chặt chẽ cả Mã ID lẫn Link URL đã chuẩn hóa xem có nằm trong Sổ Cái chưa."""
    clean_id = str(yt_id or "").strip()
    if clean_id and is_valid_stock_id(clean_id):
        if clean_id in used_ids:
            return True
        if imported_sources and clean_id in imported_sources:
            return True

    norm_u = normalize_stock_url(url)
    clean_u = str(url or "").strip()
    if norm_u:
        ext_id = extract_stock_id_from_url(norm_u)
        if ext_id and is_valid_stock_id(ext_id):
            if ext_id in used_ids:
                return True
            if imported_sources and ext_id in imported_sources:
                return True

        if all_links:
            for lnk in all_links:
                if not lnk or is_polluted_watch_url(lnk):
                    continue
                if str(lnk).strip() == clean_u or normalize_stock_url(lnk) == norm_u:
                    return True

        for info in used_ids.values():
            if not isinstance(info, dict):
                continue
            saved_u = str(info.get("url") or "").strip()
            if not saved_u or is_polluted_watch_url(saved_u):
                continue
            if saved_u == clean_u or normalize_stock_url(saved_u) == norm_u:
                return True

        if imported_sources:
            for info in imported_sources.values():
                if not isinstance(info, dict):
                    continue
                saved_u = str(info.get("url") or "").strip()
                if not saved_u or is_polluted_watch_url(saved_u):
                    continue
                if saved_u == clean_u or normalize_stock_url(saved_u) == norm_u:
                    return True

    return False


def extract_source_ids_from_stock_ref(
    stock_ref: str,
    item_meta: Optional[Dict[str, Any]] = None,
    used_video_ids: Optional[Dict[str, Any]] = None,
    imported_sources: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    Truy xuất danh sách ID nguồn hợp lệ (YouTube / PX_* / PB_*) gắn với một file Stock vừa sử dụng
    từ metadata, tên file/thư mục, imported_sources hoặc used_video_ids.
    """
    found: List[str] = []

    def _add(cid: Optional[str]):
        if cid:
            s = str(cid).strip()
            if is_valid_stock_id(s) and s not in found:
                found.append(s)

    candidates: List[str] = []
    if stock_ref:
        candidates.append(str(stock_ref))
    if isinstance(item_meta, dict):
        for k in ("source_id", "source_url", "id", "name", "rel_path", "abs_path", "path"):
            val = item_meta.get(k)
            if val:
                candidates.append(str(val))
        src_ids = item_meta.get("source_ids")
        if isinstance(src_ids, list):
            for sid in src_ids:
                _add(sid)

    folder_hints = set()
    for text in candidates:
        if "://" in text:
            _add(extract_stock_id_from_url(text))
        for m in re.finditer(r"stock_([0-9A-Za-z_-]{11})_part\d+", text):
            _add(m.group(1))
        for m in re.finditer(r"(?:^|[/\\])YT_([0-9A-Za-z_-]{11})(?:$|[/\\])", text):
            _add(m.group(1))
        for m in re.finditer(r"((?:PX|PB)_\d+)", text):
            _add(m.group(1))
        if is_valid_stock_id(text) and ("." not in text):
            _add(text)
        try:
            p = Path(text)
            if p.parent and p.parent.name:
                folder_hints.add(p.parent.name)
                folder_hints.add(str(p.parent))
        except Exception:
            pass

    for mapping in (imported_sources, used_video_ids):
        if not isinstance(mapping, dict):
            continue
        for sid, sinfo in mapping.items():
            if not is_valid_stock_id(sid):
                continue
            if isinstance(sinfo, dict):
                s_folder = str(sinfo.get("folder") or "").strip()
                if s_folder and (s_folder in folder_hints or Path(s_folder).name in folder_hints):
                    _add(sid)
                s_file = str(sinfo.get("stock_file") or "").strip()
                if s_file and any(s_file == Path(c).name for c in candidates if c):
                    _add(sid)

    return found
