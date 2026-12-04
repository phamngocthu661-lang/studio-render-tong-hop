import sys

sys.modules["channels.padre_mx.backend.chatgpt_web_client"] = sys.modules[__name__]
import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import requests
from websockets.sync.client import connect as ws_connect

from .logger_service import (
    extract_ma_id_sequence,
    format_project_ma_id,
    get_machine_code_config,
    log_info,
    log_warn,
    normalize_machine_code,
    save_machine_code_config,
)

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

from shared.shared_chatgpt_profiles import (
    build_shared_chatgpt_accounts_config,
    create_shared_active_jobs_map,
    get_shared_active_tabs_for_port,
    resolve_shared_chatgpt_profile_dir,
)

# Cấu hình 5 Tài khoản ChatGPT Web dùng chung 100% cho cả 2 App & cả 2 Kênh
ROOT_DIR = Path(__file__).resolve().parent.parent
if ROOT_DIR.name.lower() == "app":
    ROOT_DIR = ROOT_DIR.parent
elif not (ROOT_DIR / "bin").exists() and (ROOT_DIR.parent / "bin").exists():
    ROOT_DIR = ROOT_DIR.parent

_APPDATA_STUDIO_DIR = Path(os.path.expandvars(r"%LOCALAPPDATA%\StudioTongHop"))
MIN_RENDER_SCRIPT_CHARS = 300


def _has_existing_chrome_data(p: Path) -> bool:
    """Kiểm tra xem thư mục Profile đã có phiên đăng nhập / dữ liệu Chrome hay chưa."""
    if not p.exists():
        return False
    return (
        (p / "Default").exists()
        or (p / ".studio_account_info.json").exists()
        or (p / "Local State").exists()
    )


def _resolve_persistent_profile_dir(acc_id: str, folder_name: str) -> str:
    """Giữ riêng profile Gemini theo kênh; còn toàn bộ ChatGPT trỏ chung sang D:\\STUDIO_CHATGPT_PROFILES."""
    if str(acc_id or "").startswith("gemini_") or str(folder_name or "").upper().startswith("GEMINI_"):
        local_gem = (ROOT_DIR / "config" / "browser_profiles" / folder_name).resolve()
        local_gem.mkdir(parents=True, exist_ok=True)
        return str(local_gem)
    return resolve_shared_chatgpt_profile_dir(acc_id, folder_name)


ACCOUNTS_CONFIG: Dict[str, Dict[str, Any]] = build_shared_chatgpt_accounts_config()
CHATGPT_ACCOUNTS: List[str] = list(ACCOUNTS_CONFIG.keys())

_ACCOUNTS_STATE_FILE = ROOT_DIR / "config" / "chatgpt_accounts_state.json"
_APPDATA_ACCOUNTS_STATE_FILE = _APPDATA_STUDIO_DIR / "chatgpt_accounts_state.json"
_ACCOUNTS_STATE_IO_LOCK = threading.Lock()

_STATE_LOCK = threading.Lock()
_CHROME_HIDDEN_STATE: Dict[str, bool] = {aid: False for aid in CHATGPT_ACCOUNTS}
_ACTIVE_JOBS_BY_ACC: Dict[str, Dict[str, str]] = create_shared_active_jobs_map(ACCOUNTS_CONFIG)
_PENDING_PROJECTS_BY_ACC: Dict[str, set] = {aid: set() for aid in CHATGPT_ACCOUNTS}
ACCOUNT_LIMIT_COOLDOWN_SEC = 1800  # Tạm dừng 30 phút (1800 giây) khi tài khoản bị Limit
_ACCOUNT_COOLDOWN_UNTIL: Dict[str, float] = {aid: 0.0 for aid in CHATGPT_ACCOUNTS}
_ACCOUNT_COOLDOWN_REASON: Dict[str, str] = {aid: "" for aid in CHATGPT_ACCOUNTS}
_LAST_ACTIVITY_TS_BY_ACC: Dict[str, float] = {aid: 0.0 for aid in CHATGPT_ACCOUNTS}
_MANUAL_OPEN_TS_BY_ACC: Dict[str, float] = {aid: 0.0 for aid in CHATGPT_ACCOUNTS}


def _is_valid_saved_email(val: str) -> bool:
    s = (val or "").strip()
    if not s:
        return False
    invalid_markers = (
        "chưa đăng nhập",
        "chưa mở",
        "đang ở trang login",
        "đang tải trang",
        "không rõ",
    )
    s_low = s.lower()
    if any(m in s_low for m in invalid_markers):
        return False
    return True


def _load_all_saved_accounts_state_map() -> Dict[str, Dict[str, Any]]:
    data: Dict[str, Dict[str, Any]] = {}
    for fpath in (_APPDATA_ACCOUNTS_STATE_FILE, _ACCOUNTS_STATE_FILE):
        if fpath.exists():
            try:
                loaded = json.loads(fpath.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    for k, v in loaded.items():
                        if k in ACCOUNTS_CONFIG and isinstance(v, dict):
                            data[k] = dict(v)
            except Exception:
                pass
    # Đồng bộ thêm từ file .studio_account_info.json trong từng thư mục BROWSER_PROFILE*
    for aid, cfg in ACCOUNTS_CONFIG.items():
        prof_dir = cfg["profile_dir"]
        info_file = os.path.join(prof_dir, ".studio_account_info.json")
        if os.path.exists(info_file):
            try:
                with open(info_file, "r", encoding="utf-8") as f:
                    p_info = json.load(f)
                if isinstance(p_info, dict):
                    cur = data.get(aid) or {}
                    if float(p_info.get("ts") or 0) >= float(cur.get("ts") or 0):
                        data[aid] = dict(p_info)
            except Exception:
                pass
    return data


def _load_saved_account_login_info(acc_id: str) -> Dict[str, Any]:
    if acc_id not in ACCOUNTS_CONFIG:
        return {"logged_in": False, "user_email": "", "plan_type": "", "ts": 0.0}
    with _ACCOUNTS_STATE_IO_LOCK:
        all_map = _load_all_saved_accounts_state_map()
    info = all_map.get(acc_id) or {}
    email_val = str(info.get("user_email") or info.get("email") or "").strip()
    logged = bool(info.get("logged_in")) and _is_valid_saved_email(email_val)
    return {
        "logged_in": logged,
        "user_email": email_val if logged else "",
        "plan_type": str(info.get("plan_type") or "") if logged else "",
        "ts": float(info.get("ts") or 0.0),
    }


def _save_account_login_info(
    acc_id: str,
    logged_in: bool,
    user_email: str = "",
    plan_type: str = "",
) -> Dict[str, Any]:
    if acc_id not in ACCOUNTS_CONFIG:
        return {}
    clean_email = (user_email or "").strip()
    if logged_in and not _is_valid_saved_email(clean_email):
        clean_email = "Đã đăng nhập ChatGPT"
    record = {
        "acc_id": acc_id,
        "logged_in": bool(logged_in),
        "user_email": clean_email if logged_in else "",
        "plan_type": str(plan_type or "") if logged_in else "",
        "ts": time.time(),
    }
    with _ACCOUNTS_STATE_IO_LOCK:
        all_map = _load_all_saved_accounts_state_map()
        all_map[acc_id] = record
        prof_dir = ACCOUNTS_CONFIG[acc_id]["profile_dir"]
        if logged_in or os.path.exists(prof_dir):
            try:
                os.makedirs(prof_dir, exist_ok=True)
                with open(
                    os.path.join(prof_dir, ".studio_account_info.json"),
                    "w",
                    encoding="utf-8",
                ) as f:
                    json.dump(record, f, ensure_ascii=False, indent=2)
            except Exception:
                pass
        for fpath in (_ACCOUNTS_STATE_FILE, _APPDATA_ACCOUNTS_STATE_FILE):
            try:
                fpath.parent.mkdir(parents=True, exist_ok=True)
                fpath.write_text(
                    json.dumps(all_map, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception:
                pass
    return record


# Khởi tạo đồng bộ trạng thái đăng nhập đã lưu của 5 tài khoản ngay khi nạp module
try:
    with _ACCOUNTS_STATE_IO_LOCK:
        _init_map = _load_all_saved_accounts_state_map()
        if _init_map:
            _ACCOUNTS_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            _ACCOUNTS_STATE_FILE.write_text(
                json.dumps(_init_map, ensure_ascii=False, indent=2), encoding="utf-8"
            )
except Exception:
    pass


class AccountRateLimitError(RuntimeError):
    """Ngoại lệ chuyên biệt khi tài khoản ChatGPT bị giới hạn (Rate Limit / Quota / Không phản hồi)."""

    def __init__(self, acc_id: str, message: str):
        super().__init__(message)
        self.acc_id = acc_id


class AccountNotLoggedInError(RuntimeError):
    """Ngoại lệ chuyên biệt khi tài khoản ChatGPT chưa đăng nhập hoặc đã bị đăng xuất."""

    def __init__(self, acc_id: str, message: str):
        super().__init__(message)
        self.acc_id = acc_id


# Mở tab ChatGPT chậm (Chrome vừa bật, trang tải lâu) không phải là nick bị Limit:
# chỉ tạm nghỉ ngắn để luồng khác thử lại, không khóa nick 30 phút.
CHAT_TAB_OPEN_COOLDOWN_SEC = 120


class ChatTabOpenError(RuntimeError):
    """Không mở được khung chat ChatGPT (lỗi tạm thời khi tải trang, không phải Limit)."""

    def __init__(self, acc_id: str, message: str):
        super().__init__(message)
        self.acc_id = acc_id


def mark_account_rate_limited(
    acc_id: str,
    reason: str = "",
    cooldown_sec: int = ACCOUNT_LIMIT_COOLDOWN_SEC,
) -> float:
    """
    Đánh dấu tài khoản `acc_id` bị Limit -> Tạm dừng nhận kịch bản mới trong `cooldown_sec` (mặc định 30 phút = 1800s).
    Sau đúng 30 phút hệ thống sẽ tự động mở khóa để thử lại.
    """
    if acc_id not in ACCOUNTS_CONFIG:
        return 0.0
    now = time.time()
    until_ts = now + max(60, int(cooldown_sec))
    clean_reason = (reason or "Tài khoản chạm giới hạn (Rate Limit / Timeout)").strip()[
        :180
    ]
    with _STATE_LOCK:
        _ACCOUNT_COOLDOWN_UNTIL[acc_id] = until_ts
        _ACCOUNT_COOLDOWN_REASON[acc_id] = clean_reason
        if acc_id in _PENDING_PROJECTS_BY_ACC:
            _PENDING_PROJECTS_BY_ACC[acc_id].clear()
    _STATUS_CACHE["ts"] = 0.0
    resume_str = time.strftime("%H:%M:%S", time.localtime(until_ts))
    label = ACCOUNTS_CONFIG.get(acc_id, {}).get("label", acc_id)
    log_warn(
        f"⏸️ [{label}] Phát hiện bị LIMIT / nghẽn ({clean_reason}) -> "
        f"Tạm dừng {label} trong {int(cooldown_sec // 60)} phút (Mở lại lúc {resume_str}) và chuyển kịch bản sang nick khác!",
        category="CHROME",
    )
    return until_ts


def is_account_in_cooldown(acc_id: str) -> tuple[bool, int, str]:
    """
    Kiểm tra xem `acc_id` có đang trong thời gian tạm dừng 30 phút vì Limit hay không.
    Tự động mở khóa ngay khi hết 30 phút.
    """
    if acc_id not in ACCOUNTS_CONFIG:
        return False, 0, ""
    now = time.time()
    unlocked_now = False
    with _STATE_LOCK:
        until_ts = float(_ACCOUNT_COOLDOWN_UNTIL.get(acc_id, 0.0) or 0.0)
        reason = str(_ACCOUNT_COOLDOWN_REASON.get(acc_id, "") or "")
        if until_ts <= 0.0:
            return False, 0, ""
        if now >= until_ts:
            _ACCOUNT_COOLDOWN_UNTIL[acc_id] = 0.0
            _ACCOUNT_COOLDOWN_REASON[acc_id] = ""
            unlocked_now = True
        else:
            return True, int(round(until_ts - now)), reason
    if unlocked_now:
        label = ACCOUNTS_CONFIG.get(acc_id, {}).get("label", acc_id)
        log_info(
            f"▶️ [{label}] Đã hết 30 phút tạm dừng Limit -> Tự động mở khóa {label} để hoạt động trở lại!",
            category="CHROME",
        )
    return False, 0, ""


def clear_account_cooldown(acc_id: Optional[str] = None) -> None:
    """Xóa trạng thái tạm dừng Limit cho 1 hoặc toàn bộ tài khoản."""
    with _STATE_LOCK:
        targets = (
            [acc_id]
            if (acc_id and acc_id in ACCOUNTS_CONFIG)
            else list(ACCOUNTS_CONFIG.keys())
        )
        for aid in targets:
            _ACCOUNT_COOLDOWN_UNTIL[aid] = 0.0
            _ACCOUNT_COOLDOWN_REASON[aid] = ""
    _STATUS_CACHE["ts"] = 0.0


def get_earliest_cooldown_remaining_sec(
    candidate_accs: Optional[List[str]] = None,
) -> int:
    """Trả về số giây còn lại ngắn nhất để ít nhất 1 tài khoản thoát khỏi trạng thái tạm dừng 30 phút."""
    accs = candidate_accs or list(ACCOUNTS_CONFIG.keys())
    rem_list: List[int] = []
    for aid in accs:
        in_cd, rem_s, _ = is_account_in_cooldown(aid)
        if not in_cd:
            return 0
        if rem_s > 0:
            rem_list.append(rem_s)
    return min(rem_list) if rem_list else 0


_RATE_LIMIT_PATTERNS = re.compile(
    r"(?:"
    r"you(?:['’]?ve|\s+have)?\s+reached\s+(?:your|the)(?:\s+\w+){0,3}\s+(?:limit|usage\s+cap|message\s+cap|cap|quota)|"
    r"you(?:['’]?ve|\s+have)?\s+hit\s+(?:your|the)(?:\s+\w+){0,3}\s+(?:limit|cap|quota)|"
    r"rate\s+limit|"
    r"usage\s+cap|"
    r"message\s+cap|"
    r"too\s+many\s+requests|"
    r"requests\s+too\s+quickly|"
    r"wait\s+before\s+generating\s+more\s+images|"
    r"image\s+generation\s+limit|"
    r"limit\s+for\s+image\s+generations|"
    r"try\s+again\s+in\s+\d+\s*(?:minute|minutes|hour|hours)|"
    r"please\s+wait\s+\d+\s*(?:minute|minutes|hour|hours)\s+before|"
    r"unusual\s+activity\s+from\s+your\s+system|"
    r"đã\s+đạt\s+giới\s+hạn|"
    r"vượt\s+quá\s+giới\s+hạn"
    r")",
    flags=re.IGNORECASE,
)


def _detect_rate_limit_in_text(text: str, max_len_for_content_check: int = 900) -> str:
    """Phát hiện thông báo giới hạn (Rate Limit / Quota) từ văn bản trả về hoặc banner cảnh báo của ChatGPT."""
    t = (text or "").strip()
    if not t or len(t) > max_len_for_content_check:
        return ""
    m = _RATE_LIMIT_PATTERNS.search(t)
    if m:
        return t[:180].replace("\n", " ").strip()
    return ""


CHATGPT_GUARD_URL = "https://chatgpt.com/?studio_login_guard=1#studio_login_guard"
_PROTECTED_WS_URLS: set = set()


def _fresh_guard_url() -> str:
    """Tạo URL trang chủ ChatGPT kèm timestamp query duy nhất để Page.navigate luôn tải trang mới thật sự (không bị Chrome coi là cuộn hash cùng trang)."""
    return f"https://chatgpt.com/?studio_login_guard={int(time.time() * 1000)}#studio_login_guard"


MAX_THREADS_PER_ACCOUNT = 3
COMPOSER_SELECTOR = (
    '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], '
    'div.ProseMirror[contenteditable="true"], [data-composer-markdown], '
    'div[role="textbox"][contenteditable="true"], main textarea'
)
_STATUS_CACHE: Dict[str, Any] = {
    "ts": 0.0,
    "data": None,
}
_LAST_VERIFIED_LOGIN_BY_PORT: Dict[int, Dict[str, Any]] = {}
_LAST_BLANK_NAV_TS_BY_PORT: Dict[int, float] = {}
_KNOWN_EMAILS: Dict[str, str] = {}
_WS_LOCKS: Dict[str, threading.Lock] = {}
_ACC_TAB_LOCKS: Dict[str, threading.RLock] = {
    aid: threading.RLock() for aid in CHATGPT_ACCOUNTS
}
_PORT_INJECT_LOCKS: Dict[int, threading.Lock] = {
    cfg["port"]: threading.Lock() for cfg in ACCOUNTS_CONFIG.values()
}
_LAST_ACTIVITY_TS_BY_ACC: Dict[str, float] = {aid: 0.0 for aid in CHATGPT_ACCOUNTS}
_MANUAL_OPEN_TS_BY_ACC: Dict[str, float] = {aid: 0.0 for aid in CHATGPT_ACCOUNTS}
_IDLE_WATCHER_STARTED: bool = False
_ROUND_ROBIN_IDX = 0


def find_chrome_executable() -> str:
    """Tìm đường dẫn Google Chrome (hoặc Microsoft Edge Chromium dự phòng) trên Windows."""
    candidates = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
        ),
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return "chrome.exe"


def _cdp_get_tabs(port: int, timeout: float = 2.5) -> Optional[List[Dict[str, Any]]]:
    """Lấy danh sách các tab đang mở từ cổng CDP của Chrome (kiểm tra nhanh socket 350ms trước, tự động thử lại nếu Chrome đang tải nặng)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.35)
            if s.connect_ex(("127.0.0.1", int(port))) != 0:
                return None
        for _attempt in range(2):
            try:
                resp = requests.get(
                    f"http://127.0.0.1:{port}/json/list", timeout=max(1.5, timeout)
                )
                if resp.status_code == 200:
                    tabs = resp.json()
                    return [t for t in tabs if t.get("type") == "page"]
            except Exception:
                time.sleep(0.2)
    except Exception:
        pass
    return None


def _install_chatgpt_tab_protection_js(ws_url: str) -> None:
    """
    Gắn chốt bảo vệ '#studio_login_guard' trên Tab ChatGPT (thông qua Page.addScriptToEvaluateOnNewDocument,
    bọc History.pushState/replaceState và setInterval 250ms) để ngăn mọi tiến trình dọn tab bên ngoài
    đóng nhầm hoặc chuyển hướng các Tab đang viết kịch bản.
    """
    if not ws_url:
        return
    guard_script = r"""
    (() => {
        try {
            window.onbeforeunload = null;
            const ensureGuardHash = () => {
                try {
                    const host = (window.location.hostname || '').toLowerCase();
                    if ((host.includes('chatgpt.com') || host.includes('openai.com')) && !window.location.hash.includes('studio_login_guard')) {
                        const cleanUrl = window.location.pathname + window.location.search + '#studio_login_guard';
                        window.history.replaceState(window.history.state, '', cleanUrl);
                    }
                } catch (e) {}
            };
            if (!window.__studioHistoryPatched) {
                window.__studioHistoryPatched = true;
                const origPush = window.history.pushState;
                const origReplace = window.history.replaceState;
                const patchUrl = (u) => {
                    if (typeof u === 'string' && u.length > 0 && !u.includes('studio_login_guard')) {
                        return u.split('#')[0] + '#studio_login_guard';
                    }
                    return u;
                };
                if (typeof origPush === 'function') {
                    window.history.pushState = function(state, title, url) {
                        return origPush.call(this, state, title, patchUrl(url));
                    };
                }
                if (typeof origReplace === 'function') {
                    window.history.replaceState = function(state, title, url) {
                        return origReplace.call(this, state, title, patchUrl(url));
                    };
                }
            }
            ensureGuardHash();
            if (!window.__chatgptTabProtectionTimer) {
                window.__chatgptTabProtectionTimer = setInterval(ensureGuardHash, 250);
            }
        } catch (e) {}
        return true;
    })()
    """
    with _STATE_LOCK:
        ws_lock = _WS_LOCKS.setdefault(ws_url, threading.Lock())
    with ws_lock:
        try:
            with ws_connect(ws_url, open_timeout=2.5, close_timeout=1.2) as ws:
                ws.send(
                    json.dumps(
                        {
                            "id": 9103,
                            "method": "Runtime.evaluate",
                            "params": {
                                "expression": guard_script,
                                "returnByValue": True,
                            },
                        }
                    )
                )
                ws.recv(timeout=1.2)
        except Exception:
            pass


def _cdp_navigate(
    ws_url: str, url: str = CHATGPT_GUARD_URL, timeout: float = 3.0
) -> bool:
    """Điều hướng tab tới URL bằng giao thức CDP Page.navigate (kèm cài sẵn chốt bảo vệ #studio_login_guard)."""
    if not ws_url:
        return False
    if url == CHATGPT_GUARD_URL or ("chatgpt.com" in url and "/c/" not in url):
        url = _fresh_guard_url()
    _install_chatgpt_tab_protection_js(ws_url)
    with _STATE_LOCK:
        ws_lock = _WS_LOCKS.setdefault(ws_url, threading.Lock())
    with ws_lock:
        try:
            with ws_connect(ws_url, open_timeout=3.0, close_timeout=1.5) as ws:
                msg_id = int(time.time() * 1000) % 1000000 + 7
                ws.send(
                    json.dumps(
                        {
                            "id": msg_id,
                            "method": "Page.navigate",
                            "params": {"url": url},
                        }
                    )
                )
                ws.recv(timeout=timeout)
                return True
        except Exception:
            return False


def _cdp_eval_js(
    ws_url: str, expression: str, await_promise: bool = True, timeout: float = 15.0
) -> Any:
    """Thực thi biểu thức JavaScript trực tiếp trong Tab Chrome thông qua CDP WebSocket (có khóa đồng bộ & chống ngủ nền mỗi tab)."""
    if not ws_url:
        return None
    with _STATE_LOCK:
        ws_lock = _WS_LOCKS.setdefault(ws_url, threading.Lock())
    with ws_lock:
        try:
            if await_promise:
                # Kích hoạt nhanh tab để Chrome không bao giờ làm chậm setTimeout bên trong Promise
                parts = str(ws_url).rstrip("/").split("/")
                tab_id = parts[-1] if parts else ""
                port_str = "9222"
                for seg in parts:
                    if ":" in seg:
                        port_str = seg.split(":")[-1]
                if tab_id and len(tab_id) >= 16:
                    try:
                        requests.get(
                            f"http://127.0.0.1:{port_str}/json/activate/{tab_id}",
                            timeout=1.2,
                        )
                        time.sleep(0.05)
                    except Exception:
                        pass
            with ws_connect(
                ws_url, open_timeout=4.0, close_timeout=2.0, max_size=32 * 1024 * 1024
            ) as ws:
                msg_id = int(time.time() * 1000) % 1000000 + 1
                payload = {
                    "id": msg_id,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": expression,
                        "returnByValue": True,
                        "awaitPromise": await_promise,
                    },
                }
                ws.send(json.dumps(payload))
                deadline = time.time() + timeout
                while time.time() < deadline:
                    raw = ws.recv(timeout=max(0.5, deadline - time.time()))
                    data = json.loads(raw)
                    if data.get("id") == msg_id:
                        res = data.get("result", {}).get("result", {})
                        return res.get("value")
        except Exception:
            pass
    return None


def _get_pids_using_profile(profile_dir: str, port: int) -> List[int]:
    """Tìm các Process ID của cửa sổ Chrome thuộc về Profile/Port tương ứng."""
    pids: List[int] = []
    try:
        norm_prof = os.path.normpath(profile_dir).lower()
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe' OR Name = 'msedge.exe'\" | "
            "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="ignore",
        )
        if res.stdout.strip():
            items = json.loads(res.stdout.strip())
            if isinstance(items, dict):
                items = [items]
            for it in items:
                cmd = str(it.get("CommandLine") or "").lower()
                pid = it.get("ProcessId")
                if pid and (
                    f"--remote-debugging-port={port}" in cmd or norm_prof in cmd
                ):
                    pids.append(int(pid))
    except Exception:
        pass
    return pids


def _move_chrome_windows_for_pids(
    pids: List[int], visible: bool, bring_to_front: bool = False
) -> int:
    """Ẩn cửa sổ Chrome xuống tọa độ (-3200, -3200) hoặc đưa trở lại màn hình bằng Win32 API."""
    if os.name != "nt" or not pids:
        return 0
    pid_set = set(pids)
    moved_count = 0
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_long)

        SW_RESTORE = 9
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040

        def enum_cb(hwnd, _lparam):
            nonlocal moved_count
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pid_set:
                if visible:
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    user32.SetWindowPos(hwnd, 0, 90, 50, 1280, 860, SWP_SHOWWINDOW)
                    if bring_to_front:
                        user32.SetForegroundWindow(hwnd)
                else:
                    user32.ShowWindow(hwnd, SW_RESTORE)
                    user32.SetWindowPos(
                        hwnd,
                        0,
                        -3200,
                        -3200,
                        1280,
                        860,
                        SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
                    )
                moved_count += 1
            return True

        cb_func = WNDENUMPROC(enum_cb)
        user32.EnumWindows(cb_func, 0)
    except Exception:
        pass
    return moved_count


def _set_single_port_cdp_window_bounds(
    port: int, visible: bool = False, offset_idx: int = 0
) -> int:
    """Dùng trực tiếp CDP Browser.getWindowForTarget + Browser.setWindowBounds để ẩn/hiện cửa sổ ở (-3200, -3200) với windowState='normal'."""
    changed = 0
    tabs = _cdp_get_tabs(port, timeout=1.5) or []
    for t in tabs:
        ws_url = t.get("webSocketDebuggerUrl")
        if not ws_url:
            continue
        try:
            with ws_connect(ws_url, open_timeout=2.5, close_timeout=1.5) as ws:
                ws.send(
                    json.dumps(
                        {"id": 1, "method": "Browser.getWindowForTarget", "params": {}}
                    )
                )
                r = json.loads(ws.recv(timeout=2.0))
                wid = (r.get("result") or {}).get("windowId")
                if wid:
                    ws.send(
                        json.dumps(
                            {
                                "id": 2,
                                "method": "Browser.setWindowBounds",
                                "params": {
                                    "windowId": wid,
                                    "bounds": {"windowState": "normal"},
                                },
                            }
                        )
                    )
                    ws.recv(timeout=2.0)
                    if visible:
                        left_pos = 50 + (offset_idx * 45)
                        top_pos = 35 + (offset_idx * 35)
                        ws.send(
                            json.dumps(
                                {
                                    "id": 3,
                                    "method": "Browser.setWindowBounds",
                                    "params": {
                                        "windowId": wid,
                                        "bounds": {
                                            "left": left_pos,
                                            "top": top_pos,
                                            "width": 1240,
                                            "height": 860,
                                        },
                                    },
                                }
                            )
                        )
                        ws.recv(timeout=2.0)
                        ws.send(
                            json.dumps(
                                {"id": 4, "method": "Page.bringToFront", "params": {}}
                            )
                        )
                        ws.recv(timeout=2.0)
                    else:
                        ws.send(
                            json.dumps(
                                {
                                    "id": 3,
                                    "method": "Browser.setWindowBounds",
                                    "params": {
                                        "windowId": wid,
                                        "bounds": {
                                            "left": -3200,
                                            "top": -3200,
                                            "width": 1100,
                                            "height": 850,
                                        },
                                    },
                                }
                            )
                        )
                        ws.recv(timeout=2.0)
                    changed += 1
                    break
        except Exception:
            pass
    return changed


def set_chrome_window_visibility(
    visible: bool = True, acc_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Ẩn toàn bộ cửa sổ Chrome xuống chạy ngầm (-3200, -3200) hoặc hiện lại lên màn hình.
    Chuẩn API #3 trong Master Blueprint V6.0 (kết hợp CDP Browser.setWindowBounds + Win32 API).
    """
    target_accs = (
        [acc_id]
        if acc_id and acc_id in ACCOUNTS_CONFIG
        else list(ACCOUNTS_CONFIG.keys())
    )
    total_moved = 0
    for idx, aid in enumerate(target_accs):
        cfg = ACCOUNTS_CONFIG[aid]
        with _STATE_LOCK:
            _CHROME_HIDDEN_STATE[aid] = not bool(visible)
        total_moved += _set_single_port_cdp_window_bounds(
            cfg["port"], visible=bool(visible), offset_idx=idx
        )
        pids = _get_pids_using_profile(cfg["profile_dir"], cfg["port"])
        total_moved += _move_chrome_windows_for_pids(
            pids, visible=bool(visible), bring_to_front=bool(visible)
        )

    log_info(
        f"Đã {'hiện lại' if visible else 'ẩn ngầm (-3200, -3200)'} cửa sổ Chrome ({total_moved} cửa sổ bị tác động).",
        category="CHROME",
    )
    return {
        "success": True,
        "ok": True,
        "visible": bool(visible),
        "acc_id": acc_id,
        "windows_affected": total_moved,
        "hidden_state": dict(_CHROME_HIDDEN_STATE),
    }


def ensure_chrome_debug_browser_open(
    open_chatgpt_home: bool = True,
    force_bring_to_front: bool = True,
    run_hidden: bool = False,
    acc_id: str = "acc_1",
    fast_if_already_open: bool = False,
    manual_open: bool = False,
) -> Dict[str, Any]:
    """
    Đảm bảo trình duyệt Chrome của tài khoản (acc_1 .. acc_5) đã mở với cổng CDP.
    Nếu chưa mở sẽ khởi chạy Chrome với Profile riêng biệt.
    Chuẩn API #2 trong Master Blueprint V6.0.
    """
    if acc_id not in ACCOUNTS_CONFIG:
        acc_id = "acc_1"
    cfg = ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    profile_dir = cfg["profile_dir"]
    os.makedirs(profile_dir, exist_ok=True)

    now_ts = time.time()
    _LAST_ACTIVITY_TS_BY_ACC[acc_id] = now_ts
    if manual_open:
        _MANUAL_OPEN_TS_BY_ACC[acc_id] = now_ts
    _start_idle_browser_auto_shutdown_watcher()

    acc_lock = _ACC_TAB_LOCKS.setdefault(acc_id, threading.RLock())
    with acc_lock:
        tabs = _cdp_get_tabs(port)
        already_running = tabs is not None

        if already_running and fast_if_already_open:
            return {
                "success": True,
                "acc_id": acc_id,
                "label": cfg["label"],
                "port": port,
                "profile_dir": profile_dir,
                "browser_open": True,
                "open_tabs_count": len(tabs) if tabs else 0,
            }

        if tabs is None:
            chrome_exe = find_chrome_executable()
            start_url = CHATGPT_GUARD_URL if open_chatgpt_home else "about:blank"
            pos_arg = f"--window-position={'-3200,-3200' if run_hidden else '90,50'}"
            args = [
                chrome_exe,
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile_dir}",
                "--remote-allow-origins=*",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-blink-features=AutomationControlled",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
                "--disable-popup-blocking",
                pos_arg,
                "--window-size=1280,860",
                start_url,
            ]
            is_interactive_winsta0 = True
            if os.name == "nt":
                try:
                    import ctypes

                    u32 = ctypes.windll.user32
                    h_winsta = u32.GetProcessWindowStation()
                    buf = ctypes.create_unicode_buffer(128)
                    needed = ctypes.c_ulong(0)
                    if u32.GetUserObjectInformationW(
                        h_winsta, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)
                    ):
                        winsta_name = (buf.value or "").strip()
                        if winsta_name and "winsta0" not in winsta_name.lower():
                            is_interactive_winsta0 = False
                except Exception:
                    is_interactive_winsta0 = True

            launched_via_it = False
            if os.name == "nt" and not is_interactive_winsta0:
                try:
                    bat_dir = os.path.join(
                        os.environ.get("LOCALAPPDATA") or str(ROOT_DIR),
                        "StudioTongHop_Mexico",
                    )
                    os.makedirs(bat_dir, exist_ok=True)
                    bat_path = os.path.join(bat_dir, f"launch_chrome_{acc_id}.bat")
                    with open(bat_path, "w", encoding="utf-8") as bf:
                        bf.write(
                            f'@echo off\r\n"{chrome_exe}" '
                            f'--remote-debugging-port={port} --user-data-dir="{profile_dir}" '
                            f"--remote-allow-origins=* --no-first-run --no-default-browser-check "
                            f"--disable-blink-features=AutomationControlled "
                            f"--disable-background-timer-throttling --disable-backgrounding-occluded-windows "
                            f"--disable-renderer-backgrounding --disable-popup-blocking "
                            f'--new-window {pos_arg} --window-size=1280,860 "{start_url}"\r\n'
                        )
                    task_name = f"DramaNhatStudio_Chrome_{acc_id}"
                    subprocess.run(
                        [
                            "schtasks",
                            "/Create",
                            "/TN",
                            task_name,
                            "/TR",
                            bat_path,
                            "/SC",
                            "ONCE",
                            "/ST",
                            "00:00",
                            "/IT",
                            "/F",
                        ],
                        capture_output=True,
                        timeout=4,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    subprocess.run(
                        ["schtasks", "/Run", "/TN", task_name],
                        capture_output=True,
                        timeout=4,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    for _ in range(18):
                        time.sleep(0.35)
                        tabs = _cdp_get_tabs(port)
                        if tabs is not None:
                            launched_via_it = True
                            break
                except Exception:
                    launched_via_it = False

            if not launched_via_it and tabs is None:
                subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                    if os.name == "nt"
                    else 0,
                )
                for _ in range(30):
                    time.sleep(0.35)
                    tabs = _cdp_get_tabs(port)
                    if tabs is not None:
                        break

    with _STATE_LOCK:
        _CHROME_HIDDEN_STATE[acc_id] = bool(run_hidden)

    if tabs is not None:
        has_chatgpt = any("chatgpt.com" in (t.get("url") or "") for t in tabs)
        if open_chatgpt_home and not has_chatgpt:
            blank_tab = next(
                (t for t in tabs if (t.get("url") or "").startswith("about:blank")),
                None,
            )
            if blank_tab and blank_tab.get("webSocketDebuggerUrl"):
                _cdp_navigate(
                    blank_tab["webSocketDebuggerUrl"], CHATGPT_GUARD_URL, timeout=2.5
                )
                time.sleep(0.35)
                tabs = _cdp_get_tabs(port) or tabs
            else:
                try:
                    resp_new = requests.put(
                        f"http://127.0.0.1:{port}/json/new?https://chatgpt.com/?studio_login_guard=1",
                        timeout=3,
                    )
                    if resp_new.status_code == 200:
                        t_info = resp_new.json()
                        if t_info.get("webSocketDebuggerUrl"):
                            _install_chatgpt_tab_protection_js(
                                t_info["webSocketDebuggerUrl"]
                            )
                    tabs = _cdp_get_tabs(port) or tabs
                except Exception:
                    pass
        for t in tabs or []:
            t_url = t.get("url") or ""
            t_ws = t.get("webSocketDebuggerUrl")
            if t_ws and ("chatgpt.com" in t_url or "openai.com" in t_url):
                _install_chatgpt_tab_protection_js(t_ws)

    if not already_running or force_bring_to_front or run_hidden:
        _set_single_port_cdp_window_bounds(port, visible=not run_hidden)
        pids = _get_pids_using_profile(profile_dir, port)
        if run_hidden:
            _move_chrome_windows_for_pids(pids, visible=False, bring_to_front=False)
        elif force_bring_to_front:
            _move_chrome_windows_for_pids(pids, visible=True, bring_to_front=True)

    _STATUS_CACHE["ts"] = 0.0
    log_info(
        f"Đã mở trình duyệt {cfg['label']} (Cổng {port} | Profile: {profile_dir} | Số tab: {len(tabs) if tabs else 0})",
        category="CHROME",
    )
    return {
        "success": tabs is not None,
        "acc_id": acc_id,
        "label": cfg["label"],
        "port": port,
        "profile_dir": profile_dir,
        "browser_open": tabs is not None,
        "open_tabs_count": len(tabs) if tabs else 0,
    }


_CHATGPT_LOGIN_PROBE_JS = r"""
(async () => {
    try {
        const url = location.href || "";
        if (url.includes("/auth/login") || url.includes("auth0.openai.com")) {
            return { logged_in: false, explicit_logged_out: true, user: "Đang ở trang Login" };
        }
        const loginBtn = document.querySelector('[data-testid="login-button"], [data-testid="mobile-login-button"], [data-testid="signup-button"]')
            || Array.from(document.querySelectorAll('button, a')).find(el => /^(log in|sign up|sign up for free|đăng nhập)$/i.test((el.innerText || '').trim()));
        const profileBtn = document.querySelector(
            '[data-testid="profile-button"], button[aria-label*="profile" i], button[aria-label*="Open profile" i], img[alt*="User" i]'
        );
        const dialogs = Array.from(document.querySelectorAll('[role="dialog"]'))
            .map(d => (d.innerText || '').toLowerCase())
            .join(' ');
        const hasAuthModal = /log in or sign up|create an account|try it first|stay logged out/.test(dialogs);
        if ((loginBtn || hasAuthModal) && !profileBtn) {
            return { logged_in: false, explicit_logged_out: true, user: "Chưa đăng nhập ChatGPT" };
        }
        const r = await fetch('/api/auth/session', { credentials: 'include' });
        if (r.status === 401 || r.status === 403) {
            return { logged_in: false, explicit_logged_out: true, user: "Chưa đăng nhập ChatGPT" };
        }
        if (r.ok) {
            const d = await r.json();
            const tok = (d && d.accessToken) ? d.accessToken : '';
            if (tok) window.__studioAccessToken = tok;
            const u = (d && d.user) ? d.user : {};
            if (tok || u.email || u.id) {
                return {
                    logged_in: true,
                    explicit_logged_out: false,
                    user: u.email || u.name || 'Đã đăng nhập ChatGPT',
                    plan: (d.account && d.account.planType) || ''
                };
            }
            return { logged_in: false, explicit_logged_out: true, user: 'Chưa đăng nhập ChatGPT' };
        }
        let email = "";
        try {
            const scripts = Array.from(document.querySelectorAll('script'));
            for (const s of scripts) {
                const txt = s.textContent || "";
                const m = txt.match(/"email"\s*:\s*"([^"@]+@[^"]+)"/);
                if (m && m[1]) { email = m[1]; break; }
            }
        } catch (e) {}
        if (profileBtn || email) {
            return { logged_in: true, explicit_logged_out: false, user: email || "Đã đăng nhập ChatGPT" };
        }
        return { logged_in: false, explicit_logged_out: false, user: "Đang tải trang..." };
    } catch (err) {
        return { logged_in: false, explicit_logged_out: false, user: "Không rõ" };
    }
})()
"""


def _invalidate_account_login_state(acc_id: Optional[str], port: Optional[int] = None) -> None:
    """Xóa ngay cache & file trạng thái đăng nhập khi phát hiện tài khoản thực tế chưa đăng nhập."""
    eff_port = port
    if acc_id and acc_id in ACCOUNTS_CONFIG:
        eff_port = eff_port or ACCOUNTS_CONFIG[acc_id]["port"]
        _save_account_login_info(acc_id, False, "", "")
    if eff_port is not None:
        _LAST_VERIFIED_LOGIN_BY_PORT.pop(eff_port, None)
    _STATUS_CACHE["ts"] = 0.0


def verify_ws_chatgpt_logged_in(
    ws_url: str,
    acc_id: Optional[str] = None,
    port: Optional[int] = None,
    timeout: float = 3.5,
) -> tuple[bool, str]:
    """Xác minh trực tiếp qua CDP tab Chrome xem tài khoản đã đăng nhập ChatGPT hay chưa."""
    if not ws_url:
        return False, "Mất kết nối CDP tới tab Chrome"
    info = _cdp_eval_js(
        ws_url, _CHATGPT_LOGIN_PROBE_JS, await_promise=True, timeout=timeout
    )
    if not isinstance(info, dict):
        return False, "Không đọc được trạng thái đăng nhập ChatGPT"
    if info.get("logged_in"):
        email_val = str(info.get("user") or "Đã đăng nhập ChatGPT").strip()
        plan_val = str(info.get("plan") or "")
        if acc_id and acc_id in ACCOUNTS_CONFIG:
            eff_p = port or ACCOUNTS_CONFIG[acc_id]["port"]
            _LAST_VERIFIED_LOGIN_BY_PORT[eff_p] = {
                "logged_in": True,
                "user_email": email_val,
                "plan_type": plan_val,
                "ts": time.time(),
            }
            _save_account_login_info(acc_id, True, email_val, plan_val)
        return True, email_val
    reason = str(info.get("user") or "Chưa đăng nhập ChatGPT").strip()
    if info.get("explicit_logged_out"):
        _invalidate_account_login_state(acc_id, port=port)
    return False, reason


def _inspect_account_login_state(acc_id: str) -> Dict[str, Any]:
    """
    Kiểm tra trạng thái đăng nhập, email và danh sách tab của 1 tài khoản ChatGPT Web.
    - Nếu Chrome đang TẮT (`tabs is None`): Vẫn đọc trạng thái đăng nhập đã lưu từ ổ cứng (`saved_logged_in`, `user_email`)
      để giao diện và bộ lập lịch biết chính xác tài khoản nào đã login mà KHÔNG CẦN mở Chrome!
    - Nếu Chrome đang MỞ: Kiểm tra trực tiếp phiên đăng nhập qua `/api/auth/session` và tự động lưu lại vào ổ cứng.
    """
    cfg = ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    tabs = _cdp_get_tabs(port, timeout=1.0)
    with _STATE_LOCK:
        active_map = dict(_ACTIVE_JOBS_BY_ACC.get(acc_id, {}))
        pending_set = set(_PENDING_PROJECTS_BY_ACC.get(acc_id, set()))
        is_hidden = bool(_CHROME_HIDDEN_STATE.get(acc_id, False))
    shared_map = get_shared_active_tabs_for_port(port)
    all_active_projects = list(
        dict.fromkeys(
            list(active_map.values()) + list(shared_map.values()) + list(pending_set)
        )
    )

    saved_disk_info = _load_saved_account_login_info(acc_id)
    saved_logged_in = bool(
        saved_disk_info.get("logged_in") and saved_disk_info.get("user_email")
    )
    saved_email = str(saved_disk_info.get("user_email") or "")
    saved_plan = str(saved_disk_info.get("plan_type") or "")
    in_cd, rem_cd_sec, cd_reason = is_account_in_cooldown(acc_id)

    if tabs is None:
        _LAST_VERIFIED_LOGIN_BY_PORT.pop(port, None)
        return {
            "acc_id": acc_id,
            "label": cfg["label"],
            "port": port,
            "browser_open": False,
            "browser_running": False,
            "logged_in": saved_logged_in,
            "saved_logged_in": saved_logged_in,
            "email": (saved_email if saved_logged_in else "Chưa đăng nhập"),
            "user_email": (saved_email if saved_logged_in else ""),
            "plan_type": saved_plan,
            "open_tabs_count": 0,
            "chatgpt_tabs": 0,
            "active_threads": len(all_active_projects),
            "max_threads": MAX_THREADS_PER_ACCOUNT,
            "active_projects": all_active_projects,
            "hidden": is_hidden,
            "in_cooldown": in_cd,
            "cooldown_remaining_sec": rem_cd_sec,
            "cooldown_reason": cd_reason,
        }

    chatgpt_tabs = [
        t
        for t in tabs
        if "chatgpt.com" in (t.get("url") or "") or "openai.com" in (t.get("url") or "")
    ]
    gemini_tabs = [t for t in tabs if "gemini.google.com" in (t.get("url") or "")]
    if not chatgpt_tabs and not gemini_tabs and tabs:
        first_ws = tabs[0].get("webSocketDebuggerUrl")
        now_nav = time.time()
        if (
            first_ws
            and (tabs[0].get("url") or "").startswith("about:blank")
            and (now_nav - _LAST_BLANK_NAV_TS_BY_PORT.get(port, 0.0)) > 25.0
        ):
            _LAST_BLANK_NAV_TS_BY_PORT[port] = now_nav
            _cdp_navigate(first_ws, CHATGPT_GUARD_URL, timeout=2.5)
            time.sleep(0.6)
            tabs = _cdp_get_tabs(port, timeout=1.2) or tabs
            chatgpt_tabs = [
                t
                for t in tabs
                if "chatgpt.com" in (t.get("url") or "")
                or "openai.com" in (t.get("url") or "")
            ]

    for ct in chatgpt_tabs:
        ct_ws = ct.get("webSocketDebuggerUrl")
        ct_url = ct.get("url") or ""
        if ct_ws and "studio_login_guard" not in ct_url:
            _install_chatgpt_tab_protection_js(ct_ws)

    has_active_conv_url = any("/c/" in (t.get("url") or "") for t in chatgpt_tabs)
    logged_in = False
    email_or_user = "Chưa đăng nhập"

    if chatgpt_tabs:
        cached_login = _LAST_VERIFIED_LOGIN_BY_PORT.get(port)
        if (
            cached_login
            and cached_login.get("logged_in")
            and (
                all_active_projects
                or has_active_conv_url
                or (time.time() - float(cached_login.get("ts") or 0)) < 25.0
            )
        ):
            email_val = (
                cached_login.get("user_email")
                or cached_login.get("email")
                or saved_email
                or "Đã đăng nhập ChatGPT"
            )
            return {
                "acc_id": acc_id,
                "label": cfg["label"],
                "port": port,
                "browser_open": True,
                "browser_running": True,
                "logged_in": True,
                "saved_logged_in": True,
                "email": email_val,
                "user_email": email_val,
                "plan_type": str(cached_login.get("plan_type") or saved_plan),
                "open_tabs_count": len(chatgpt_tabs) + len(gemini_tabs),
                "chatgpt_tabs": len(chatgpt_tabs),
                "total_tabs_count": len(tabs),
                "active_threads": len(all_active_projects),
                "max_threads": MAX_THREADS_PER_ACCOUNT,
                "active_projects": all_active_projects,
                "hidden": is_hidden,
                "in_cooldown": in_cd,
                "cooldown_remaining_sec": rem_cd_sec,
                "cooldown_reason": cd_reason,
            }

        target_tab = chatgpt_tabs[0]
        ws_url = target_tab.get("webSocketDebuggerUrl")
        _install_chatgpt_tab_protection_js(ws_url)
        info = _cdp_eval_js(
            ws_url, _CHATGPT_LOGIN_PROBE_JS, await_promise=True, timeout=3.5
        )
        if isinstance(info, dict):
            explicit_out = bool(info.get("explicit_logged_out"))
            logged_in = False if explicit_out else bool(info.get("logged_in") or has_active_conv_url)
            raw_user = str(info.get("user") or "").strip()
            email_or_user = str(
                raw_user
                or (saved_email if logged_in else "")
                or ("Đã đăng nhập" if logged_in else "Chưa đăng nhập")
            )
            if logged_in:
                plan_val = str(info.get("plan") or saved_plan or "")
                new_cache = {
                    "logged_in": True,
                    "user_email": email_or_user,
                    "plan_type": plan_val,
                    "ts": time.time(),
                }
                _LAST_VERIFIED_LOGIN_BY_PORT[port] = new_cache
                _save_account_login_info(acc_id, True, email_or_user, plan_val)
                saved_logged_in = True
                saved_email = email_or_user
            else:
                _LAST_VERIFIED_LOGIN_BY_PORT.pop(port, None)
                if explicit_out or raw_user in (
                    "Chưa đăng nhập",
                    "Chưa đăng nhập ChatGPT",
                    "Đang ở trang Login",
                ):
                    _save_account_login_info(acc_id, False, "", "")
                    saved_logged_in = False
                    saved_email = ""
                elif saved_logged_in and raw_user in (
                    "Đang tải trang...",
                    "Không rõ",
                    "",
                ):
                    logged_in = True
                    email_or_user = saved_email
        elif (
            has_active_conv_url
            or (cached_login and cached_login.get("logged_in"))
            or saved_logged_in
        ):
            logged_in = True
            email_or_user = (
                (cached_login or {}).get("user_email")
                or saved_email
                or "Đã đăng nhập ChatGPT"
            )
    elif gemini_tabs:
        gem_ws = gemini_tabs[0].get("webSocketDebuggerUrl")
        gem_info = _cdp_eval_js(
            gem_ws,
            r"""
            (() => {
                const signedOutEl = document.querySelector('[data-test-id="signed-out-disclaimer"], a[href*="ServiceLogin"]');
                const avatarEl = document.querySelector('a[aria-label*="Google Account" i], a[aria-label*="Tài khoản Google" i], a[aria-label*="@"]');
                const hint = avatarEl ? (avatarEl.getAttribute('aria-label') || '') : '';
                const m = hint.match(/([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})/);
                const modeBtn = document.querySelector('[data-test-id="bard-mode-menu-button"], bard-mode-switcher button');
                const modeTxt = modeBtn ? (modeBtn.innerText || '').trim() : '';
                return {
                    logged_in: !signedOutEl && Boolean(avatarEl || modeBtn),
                    email: m ? m[1] : (modeTxt ? ('Gemini Pro (' + modeTxt + ')') : 'Đã đăng nhập Gemini')
                };
            })()
            """,
            await_promise=False,
            timeout=2.5,
        )
        if isinstance(gem_info, dict) and gem_info.get("logged_in"):
            logged_in = True
            email_or_user = str(gem_info.get("email") or "Đã đăng nhập Gemini Pro")
        else:
            email_or_user = "Đang mở Gemini Web"
    else:
        if saved_logged_in:
            logged_in = True
            email_or_user = saved_email
        else:
            email_or_user = "Chưa mở tab ChatGPT/Gemini"

    return {
        "acc_id": acc_id,
        "label": cfg["label"],
        "port": port,
        "browser_open": True,
        "browser_running": True,
        "logged_in": logged_in,
        "saved_logged_in": bool(logged_in or saved_logged_in),
        "email": email_or_user,
        "user_email": email_or_user
        if logged_in
        else (saved_email if saved_logged_in else ""),
        "plan_type": saved_plan,
        "open_tabs_count": len(chatgpt_tabs) + len(gemini_tabs),
        "chatgpt_tabs": len(chatgpt_tabs),
        "total_tabs_count": len(tabs),
        "active_threads": len(all_active_projects),
        "max_threads": MAX_THREADS_PER_ACCOUNT,
        "active_projects": all_active_projects,
        "hidden": is_hidden,
        "in_cooldown": in_cd,
        "cooldown_remaining_sec": rem_cd_sec,
        "cooldown_reason": cd_reason,
    }


def _profile_has_saved_chatgpt_login(
    profile_dir: str, acc_id: Optional[str] = None
) -> bool:
    """
    Kiểm tra chính xác trên ổ cứng xem Profile/Account này đã từng đăng nhập tài khoản ChatGPT thật hay chưa.
    TUYỆT ĐỐI KHÔNG đoán mò qua dung lượng file Cookies (vì trang login chưa đăng nhập cũng tạo file Cookies > 45KB).
    """
    try:
        if acc_id and acc_id in ACCOUNTS_CONFIG:
            st = _load_saved_account_login_info(acc_id)
            return bool(st.get("logged_in") and st.get("user_email"))
        norm_target = os.path.normpath(profile_dir).lower()
        for aid, cfg in ACCOUNTS_CONFIG.items():
            if os.path.normpath(cfg["profile_dir"]).lower() == norm_target:
                st = _load_saved_account_login_info(aid)
                return bool(st.get("logged_in") and st.get("user_email"))
        info_path = os.path.join(profile_dir, ".studio_account_info.json")
        if os.path.exists(info_path):
            with open(info_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            email_val = str(data.get("user_email") or data.get("email") or "").strip()
            if (
                data.get("logged_in")
                and email_val
                and email_val not in ("Chưa đăng nhập", "Chưa mở Chrome")
            ):
                return True
    except Exception:
        pass
    return False


def close_chatgpt_browser(acc_id: str, only_if_idle: bool = False) -> Dict[str, Any]:
    """
    Đóng hoàn toàn tiến trình trình duyệt Chrome của 1 tài khoản (`acc_id`) khi không còn sử dụng ChatGPT
    để giải phóng RAM/CPU. Trạng thái đăng nhập (`saved_logged_in`, `user_email`) vẫn được giữ nguyên trên ổ cứng.
    """
    if acc_id not in ACCOUNTS_CONFIG:
        return {
            "success": False,
            "closed": False,
            "acc_id": acc_id,
            "reason": "INVALID_ACC",
        }
    cfg = ACCOUNTS_CONFIG[acc_id]
    port = cfg["port"]
    profile_dir = cfg["profile_dir"]

    with _STATE_LOCK:
        active_jobs = dict(_ACTIVE_JOBS_BY_ACC.get(acc_id, {}))
        pending_projs = set(_PENDING_PROJECTS_BY_ACC.get(acc_id, set()))

    if only_if_idle and (active_jobs or pending_projs):
        return {
            "success": True,
            "closed": False,
            "acc_id": acc_id,
            "reason": "BUSY",
            "active_projects": list(active_jobs.values()) + list(pending_projs),
        }

    tabs = _cdp_get_tabs(port, timeout=0.8)
    pids = _get_pids_using_profile(profile_dir, port)
    if tabs is None and not pids:
        with _STATE_LOCK:
            _ACTIVE_JOBS_BY_ACC.get(acc_id, {}).clear()
            _PENDING_PROJECTS_BY_ACC.get(acc_id, set()).clear()
            _MANUAL_OPEN_TS_BY_ACC[acc_id] = 0.0
        _LAST_VERIFIED_LOGIN_BY_PORT.pop(port, None)
        _STATUS_CACHE["ts"] = 0.0
        return {
            "success": True,
            "closed": False,
            "acc_id": acc_id,
            "reason": "ALREADY_CLOSED",
        }

    # Trước khi tắt, nếu đang mở thì cập nhật nhanh trạng thái login lần cuối để lưu email mới đăng nhập (nếu có)
    if tabs:
        try:
            _inspect_account_login_state(acc_id)
        except Exception:
            pass
        for t in tabs:
            ws_url = t.get("webSocketDebuggerUrl")
            if ws_url:
                try:
                    with ws_connect(ws_url, open_timeout=1.2, close_timeout=0.8) as ws:
                        ws.send(
                            json.dumps(
                                {"id": 99, "method": "Browser.close", "params": {}}
                            )
                        )
                    break
                except Exception:
                    pass
        time.sleep(0.35)

    pids = _get_pids_using_profile(profile_dir, port)
    for pid in pids:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                timeout=3,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception:
            pass

    with _STATE_LOCK:
        _ACTIVE_JOBS_BY_ACC.get(acc_id, {}).clear()
        _PENDING_PROJECTS_BY_ACC.get(acc_id, set()).clear()
        _MANUAL_OPEN_TS_BY_ACC[acc_id] = 0.0
    _LAST_VERIFIED_LOGIN_BY_PORT.pop(port, None)
    _STATUS_CACHE["ts"] = 0.0
    log_info(
        f"🛑 Đã tắt trình duyệt {cfg['label']} (Cổng {port}) khi không sử dụng ChatGPT.",
        category="CHROME",
    )
    return {"success": True, "closed": True, "acc_id": acc_id, "port": port}


def close_all_chatgpt_browsers(
    acc_id: Optional[str] = None,
    only_if_idle: bool = False,
    reason: str = "",
) -> Dict[str, Any]:
    """
    Đóng toàn bộ (hoặc 1) trình duyệt Chrome ChatGPT để giải phóng RAM khi không sử dụng ChatGPT.
    """
    target_accs = (
        [acc_id] if (acc_id and acc_id in ACCOUNTS_CONFIG) else list(CHATGPT_ACCOUNTS)
    )
    closed_accs: List[str] = []
    skipped_busy: List[str] = []
    for aid in target_accs:
        res = close_chatgpt_browser(aid, only_if_idle=only_if_idle)
        if res.get("closed"):
            closed_accs.append(aid)
        elif res.get("reason") == "BUSY":
            skipped_busy.append(aid)

    _STATUS_CACHE["ts"] = 0.0
    if closed_accs:
        reason_str = f" ({reason})" if reason else ""
        log_info(
            f"🛑 Đã đóng {len(closed_accs)} trình duyệt Chrome ChatGPT: {closed_accs}{reason_str}",
            category="CHROME",
        )
    return {
        "success": True,
        "closed_accounts": closed_accs,
        "closed_count": len(closed_accs),
        "skipped_busy": skipped_busy,
        "reason": reason,
    }


def _start_idle_browser_auto_shutdown_watcher() -> None:
    """
    Luồng ngầm tự động:
    1. Khi người dùng mở Chrome thủ công để đăng nhập: Tự động phát hiện ngay khi đăng nhập xong để lưu Email vào ổ cứng.
    2. Khi tiến trình tự động (viết kịch bản / vẽ thumbnail) đã xong và không còn tác vụ ChatGPT nào chạy trong 45 giây:
       Tự động tắt trình duyệt Chrome để không ngốn RAM vô ích.
    """
    global _IDLE_WATCHER_STARTED
    with _STATE_LOCK:
        if _IDLE_WATCHER_STARTED:
            return
        _IDLE_WATCHER_STARTED = True

    def _watcher_loop():
        while True:
            time.sleep(10.0)
            try:
                now = time.time()
                for aid in CHATGPT_ACCOUNTS:
                    cfg = ACCOUNTS_CONFIG[aid]
                    port = cfg["port"]
                    tabs = _cdp_get_tabs(port, timeout=0.6)
                    if tabs is None:
                        continue
                    with _STATE_LOCK:
                        busy_now = bool(
                            _ACTIVE_JOBS_BY_ACC.get(aid)
                            or _PENDING_PROJECTS_BY_ACC.get(aid)
                        )
                        last_act = float(_LAST_ACTIVITY_TS_BY_ACC.get(aid) or 0.0)
                        manual_ts = float(_MANUAL_OPEN_TS_BY_ACC.get(aid) or 0.0)
                    if busy_now:
                        _LAST_ACTIVITY_TS_BY_ACC[aid] = now
                        continue
                    # Nếu đang mở thủ công để login: quét trạng thái để lưu ngay khi user vừa đăng nhập xong
                    if manual_ts > 0 and (now - manual_ts) < 300.0:
                        try:
                            _inspect_account_login_state(aid)
                        except Exception:
                            pass
                        continue
                    # Nếu mở bởi hệ thống tự động (hoặc đã quá 5 phút mở thủ công không dùng) và đã rảnh > 45 giây -> Tự động tắt Chrome!
                    idle_sec = now - max(last_act, manual_ts)
                    if idle_sec >= 45.0:
                        close_chatgpt_browser(aid, only_if_idle=True)
            except Exception:
                pass

    t = threading.Thread(
        target=_watcher_loop, daemon=True, name="ChatGPTChromeIdleShutdownWatcher"
    )
    t.start()


def ensure_all_saved_chatgpt_accounts_open(
    run_hidden: bool = False,
    max_accounts: Optional[int] = None,
    open_browsers_now: bool = False,
) -> List[str]:
    """
    Trả về danh sách các tài khoản (trong tối đa 5 Acc: acc_1 .. acc_5) ĐÃ ĐĂNG NHẬP và lưu trên ổ cứng.
    - TUYỆT ĐỐI KHÔNG BAO GIỜ mở các tài khoản chưa đăng nhập!
    - Mặc định `open_browsers_now=False`: Chỉ trả về danh sách các Acc đã lưu đăng nhập, chỉ khi nào luồng viết kịch bản
      thực sự dùng đến Acc nào thì `ChatGPTWebSession.open_session_tab()` mới bật Chrome của đúng Acc đó lên!
    """
    saved_logged_accs: List[str] = []
    for aid in CHATGPT_ACCOUNTS:
        cfg = ACCOUNTS_CONFIG[aid]
        prof = cfg["profile_dir"]
        if _profile_has_saved_chatgpt_login(prof, aid):
            saved_logged_accs.append(aid)
        else:
            # Kiểm tra nếu trình duyệt của acc này đang mở sẵn và đã login
            tabs = _cdp_get_tabs(cfg["port"], timeout=0.5)
            if tabs is not None:
                st = _inspect_account_login_state(aid)
                if st.get("logged_in"):
                    saved_logged_accs.append(aid)

    if open_browsers_now and saved_logged_accs:
        target_to_open = (
            saved_logged_accs[:max_accounts]
            if (max_accounts and max_accounts > 0)
            else saved_logged_accs
        )
        for aid in target_to_open:
            cfg = ACCOUNTS_CONFIG[aid]
            tabs = _cdp_get_tabs(cfg["port"], timeout=0.6)
            if tabs is None:
                ensure_chrome_debug_browser_open(
                    open_chatgpt_home=True,
                    force_bring_to_front=False,
                    run_hidden=run_hidden,
                    acc_id=aid,
                    fast_if_already_open=True,
                )
                time.sleep(0.5)

    return saved_logged_accs


def check_all_web_accounts_status(force_refresh: bool = False) -> Dict[str, Any]:
    """
    Kiểm tra trạng thái toàn bộ 5 tài khoản (Acc #1 .. Acc #5).
    Ngay cả khi Chrome đang tắt, vẫn trả về chính xác `saved_logged_in` và `email` đã lưu.
    """
    now = time.time()
    if (
        not force_refresh
        and _STATUS_CACHE["data"]
        and (now - _STATUS_CACHE["ts"] < 2.5)
    ):
        return _STATUS_CACHE["data"]

    accounts = {}
    any_hidden = False
    any_open = False
    saved_count = 0
    for aid in CHATGPT_ACCOUNTS:
        st = _inspect_account_login_state(aid)
        accounts[aid] = st
        if st.get("browser_open"):
            any_open = True
        if st.get("hidden"):
            any_hidden = True
        if st.get("saved_logged_in") or st.get("logged_in"):
            saved_count += 1

    result = {
        "success": True,
        "accounts": accounts,
        "max_accounts": len(CHATGPT_ACCOUNTS),
        "saved_accounts_count": saved_count,
        "any_browser_open": any_open,
        "chrome_hidden": any_hidden,
        "timestamp": int(now),
    }
    _STATUS_CACHE["ts"] = now
    _STATUS_CACHE["data"] = result
    return result


def _close_inactive_tabs_on_account(
    acc_id: str, keep_tab_id: Optional[str] = None
) -> int:
    """
    Đóng ngay lập tức toàn bộ các Tab không hoạt động (inactive / đã xong bước trước / dư thừa)
    trên trình duyệt Chrome của tài khoản `acc_id`.
    """
    if acc_id not in ACCOUNTS_CONFIG:
        return 0
    port = ACCOUNTS_CONFIG[acc_id]["port"]
    tabs = _cdp_get_tabs(port, timeout=1.5)
    if not tabs:
        return 0

    existing_ids = {t.get("id") for t in tabs if t.get("id")}
    with _STATE_LOCK:
        acc_jobs = _ACTIVE_JOBS_BY_ACC.setdefault(acc_id, {})
        for tid in list(acc_jobs.keys()):
            if tid not in existing_ids:
                acc_jobs.pop(tid, None)
        protected_ids = set(acc_jobs.keys())
        protected_ids.update(get_shared_active_tabs_for_port(port).keys())
        if keep_tab_id:
            protected_ids.add(keep_tab_id)

    guarded_ids = [
        t.get("id")
        for t in tabs
        if (
            "gemini.google.com" in (t.get("url") or "")
            or "studio_login_guard" in (t.get("url") or "")
        )
        and t.get("id")
    ]
    for gid in guarded_ids[:MAX_THREADS_PER_ACCOUNT]:
        protected_ids.add(gid)

    if not protected_ids and tabs:
        first_chatgpt = next(
            (t.get("id") for t in tabs if "chatgpt.com" in (t.get("url") or "")), None
        )
        protected_ids.add(first_chatgpt or tabs[0].get("id"))

    closed_count = 0
    for t in tabs:
        tid = t.get("id")
        if not tid or tid in protected_ids:
            continue
        if (len(tabs) - closed_count) <= 1:
            break
        try:
            ws = t.get("webSocketDebuggerUrl")
            if ws:
                _cdp_eval_js(
                    ws,
                    "window.onbeforeunload = null; true;",
                    await_promise=False,
                    timeout=0.8,
                )
            requests.get(f"http://127.0.0.1:{port}/json/close/{tid}", timeout=1.5)
            closed_count += 1
        except Exception:
            pass

    _STATUS_CACHE["ts"] = 0.0
    return closed_count


def sweep_completed_and_idle_tabs_across_all_accounts(
    close_idle_browsers: bool = False,
) -> Dict[str, Any]:
    """
    Đóng toàn bộ các Tab kịch bản đã hoàn thành / không hoạt động trên các tài khoản.
    Nếu `close_idle_browsers=True`, tắt luôn cửa sổ Chrome của tài khoản nào không còn tác vụ đang chạy.
    """
    closed_total = 0
    details: Dict[str, int] = {}
    closed_browsers: List[str] = []

    for aid in CHATGPT_ACCOUNTS:
        closed_acc = _close_inactive_tabs_on_account(aid, keep_tab_id=None)
        details[aid] = closed_acc
        closed_total += closed_acc
        if close_idle_browsers:
            res_b = close_chatgpt_browser(aid, only_if_idle=True)
            if res_b.get("closed"):
                closed_browsers.append(aid)

    _STATUS_CACHE["ts"] = 0.0
    log_info(
        f"Đã dọn sạch {closed_total} tab không hoạt động (Đóng trình duyệt rảnh: {closed_browsers}).",
        category="CHROME",
    )
    return {
        "success": True,
        "closed_tabs": closed_total,
        "closed_browsers": closed_browsers,
        "by_account": details,
        "message": f"Đã dọn sạch {closed_total} tab không hoạt động!",
    }


def select_best_available_account(
    preferred_acc_id: Optional[str] = None,
    project_id: Optional[str] = None,
    exclude_accs: Optional[set] = None,
    require_logged_in: bool = True,
    prefer_plus: bool = False,
) -> str:
    """
    Chọn tài khoản ChatGPT ĐÃ ĐĂNG NHẬP (lưu trên ổ cứng), KHÔNG bị tạm dừng Limit 30 phút và đang rảnh nhất
    (Load Balancing + Automatic Failover giữa tối đa 5 Acc: acc_1 .. acc_5).
    TUYỆT ĐỐI KHÔNG tự ý chọn hoặc mở những Acc chưa đăng nhập!
    """
    global _ROUND_ROBIN_IDX
    excl = set(exclude_accs or set())

    status_all = check_all_web_accounts_status(force_refresh=False).get("accounts", {})
    logged_in_accs = [
        aid
        for aid in CHATGPT_ACCOUNTS
        if status_all.get(aid, {}).get("logged_in")
        or status_all.get(aid, {}).get("saved_logged_in")
    ]
    if not logged_in_accs:
        logged_in_accs = ensure_all_saved_chatgpt_accounts_open(
            run_hidden=False, open_browsers_now=False
        )

    # Nếu có preferred_acc_id đã đăng nhập, KHÔNG bị loại trừ và KHÔNG đang tạm dừng Limit thì dùng luôn
    if (
        preferred_acc_id
        and preferred_acc_id in ACCOUNTS_CONFIG
        and preferred_acc_id not in excl
        and (
            preferred_acc_id in logged_in_accs
            or (not require_logged_in and status_all.get(preferred_acc_id, {}).get("browser_open"))
        )
    ):
        in_cd, _, _ = is_account_in_cooldown(preferred_acc_id)
        if not in_cd:
            if project_id:
                with _STATE_LOCK:
                    for aid in _PENDING_PROJECTS_BY_ACC:
                        _PENDING_PROJECTS_BY_ACC[aid].discard(project_id)
                    _PENDING_PROJECTS_BY_ACC.setdefault(preferred_acc_id, set()).add(
                        project_id
                    )
            return preferred_acc_id

    # Ưu tiên 1: Các tài khoản ĐÃ ĐĂNG NHẬP, KHÔNG nằm trong danh sách loại trừ (excl) và KHÔNG bị tạm dừng 30p (cooldown)
    ready_accs = [
        aid
        for aid in logged_in_accs
        if aid not in excl and not is_account_in_cooldown(aid)[0]
    ]
    # Ưu tiên 2: Chỉ chọn tài khoản khác chưa bị loại trừ (excl) — KHÔNG quay lại tài khoản đã bị loại trừ do chưa đăng nhập
    if not ready_accs and not require_logged_in:
        ready_accs = [
            aid for aid in logged_in_accs if not is_account_in_cooldown(aid)[0]
        ]
    # Ưu tiên 3: Nếu các nick ĐÃ ĐĂNG NHẬP hợp lệ (ngoài excl) đều đang trong 30p cooldown, chọn nick có thời gian chờ ngắn nhất
    if not ready_accs and logged_in_accs:
        cand_pool = [aid for aid in logged_in_accs if aid not in excl]
        if cand_pool:
            cand_pool.sort(key=lambda a: is_account_in_cooldown(a)[1])
            ready_accs = [cand_pool[0]]

    if ready_accs:
        with _STATE_LOCK:
            if project_id:
                for aid in _PENDING_PROJECTS_BY_ACC:
                    _PENDING_PROJECTS_BY_ACC[aid].discard(project_id)

            def _live_load(a: str) -> int:
                act_projs = set(_ACTIVE_JOBS_BY_ACC.get(a, {}).values())
                act_projs.update(
                    get_shared_active_tabs_for_port(ACCOUNTS_CONFIG[a]["port"]).values()
                )
                pend_projs = set(_PENDING_PROJECTS_BY_ACC.get(a, set()))
                return len(act_projs | pend_projs)

            loads = {a: _live_load(a) for a in ready_accs}
            min_load = min(loads.values())
            least_loaded = [a for a in ready_accs if loads[a] == min_load]
            if prefer_plus:
                def _is_paid_plan(a: str) -> bool:
                    return str(status_all.get(a, {}).get("plan_type") or "").strip().lower() in ("plus", "pro", "team", "enterprise")

                paid_ready = [a for a in ready_accs if _is_paid_plan(a)]
                if paid_ready:
                    paid_min = min(loads[a] for a in paid_ready)
                    least_loaded = [a for a in paid_ready if loads[a] == paid_min]
            chosen = least_loaded[_ROUND_ROBIN_IDX % len(least_loaded)]
            _ROUND_ROBIN_IDX += 1
            if project_id:
                _PENDING_PROJECTS_BY_ACC.setdefault(chosen, set()).add(project_id)
            return chosen

    if require_logged_in:
        raise AccountNotLoggedInError(
            "",
            "⛔ Không có tài khoản ChatGPT nào đã đăng nhập khả dụng! "
            "Vui lòng bấm mở Nick ChatGPT và đăng nhập trước khi chạy.",
        )

    open_accs = [
        aid
        for aid in CHATGPT_ACCOUNTS
        if status_all.get(aid, {}).get("browser_open")
        and aid not in excl
        and not is_account_in_cooldown(aid)[0]
    ]
    fallback = open_accs[0] if open_accs else "acc_1"
    if project_id:
        with _STATE_LOCK:
            _PENDING_PROJECTS_BY_ACC.setdefault(fallback, set()).add(project_id)
    return fallback


class ChatGPTWebSession:
    """
    Phiên làm việc trực tiếp trên 1 Tab ChatGPT Web thông qua Chrome DevTools Protocol (CDP).
    Hỗ trợ hội thoại nhiều bước liên tiếp (STEP 2 -> STEP 3 -> STEP 4 A/B/C -> STEP 5 -> STEP 6)
    trong cùng 1 đoạn chat để giữ trọn vẹn ngữ cảnh, kèm cơ chế tự động đổi sang Nick khác khi bị Limit/Lỗi.
    """

    def __init__(
        self,
        project_id: str,
        acc_id: Optional[str] = None,
        exclude_accs: Optional[set] = None,
        prefer_plus: bool = False,
    ):
        self.project_id = project_id
        self.excluded_accs: set = set(exclude_accs or set())
        self.prefer_plus = bool(prefer_plus)
        self.acc_id = select_best_available_account(
            acc_id,
            project_id=project_id,
            exclude_accs=self.excluded_accs,
            prefer_plus=self.prefer_plus,
        )
        self.cfg = ACCOUNTS_CONFIG[self.acc_id]
        self.port = self.cfg["port"]
        self.tab_id: Optional[str] = None
        self.ws_url: Optional[str] = None
        self.resumed_existing_chat: bool = False

    def switch_to_another_account(self, extra_exclude: Optional[set] = None) -> bool:
        """
        Đóng tab hiện tại trên tài khoản vừa bị Limit/Lỗi và chuyển ngay phiên làm việc sang tài khoản (nick) khác đang rảnh.
        """
        old_acc = self.acc_id
        try:
            self.close_session_tab(keep_open=False)
        except Exception:
            pass
        self.excluded_accs.add(old_acc)
        if extra_exclude:
            self.excluded_accs.update(extra_exclude)
        new_acc = select_best_available_account(
            preferred_acc_id=None,
            project_id=self.project_id,
            exclude_accs=self.excluded_accs,
            prefer_plus=getattr(self, "prefer_plus", False),
        )
        self.acc_id = new_acc
        self.cfg = ACCOUNTS_CONFIG[self.acc_id]
        self.port = self.cfg["port"]
        self.tab_id = None
        self.ws_url = None
        self.resumed_existing_chat = False
        log_info(
            f"[{self.project_id}] 🔀 Đã chuyển phiên từ {ACCOUNTS_CONFIG.get(old_acc, {}).get('label', old_acc)} "
            f"sang {self.cfg['label']} (Cổng {self.port})!",
            category="CHROME",
            project_id=self.project_id,
        )
        return self.open_session_tab(force_new_chat=True)

    def open_session_tab(
        self,
        force_new_chat: bool = True,
        lock_thinking_medium: bool = True,
        thinking_effort: str = "medium",
    ) -> bool:
        """
        Cấp phát 1 Tab độc lập 100% cho `self.project_id` trên trình duyệt của `self.acc_id`.
        Sử dụng khóa `_ACC_TAB_LOCKS[self.acc_id]` để đảm bảo khi chạy 3 luồng song song,
        3 luồng BẮT BUỘC nhận được 3 `tab_id` hoàn toàn khác nhau (Mở đủ 3 Tab trên Chrome),
        tuyệt đối không bao giờ tranh chấp chung 1 Tab hoặc đóng nhầm Tab của luồng khác!
        """
        # Chặn tuyệt đối không bật Chrome và không gửi lệnh vào tài khoản chưa đăng nhập
        st_pre = _inspect_account_login_state(self.acc_id)
        if not st_pre.get("logged_in") and not st_pre.get("saved_logged_in"):
            _invalidate_account_login_state(self.acc_id, port=self.port)
            raise AccountNotLoggedInError(
                self.acc_id,
                f"Tài khoản {self.cfg['label']} chưa đăng nhập ChatGPT! "
                f"Khóa không gửi lệnh vào {self.cfg['label']}.",
            )

        with _STATE_LOCK:
            is_hidden = _CHROME_HIDDEN_STATE.get(self.acc_id, False)

        ensure_chrome_debug_browser_open(
            open_chatgpt_home=True,
            force_bring_to_front=False,
            run_hidden=is_hidden,
            acc_id=self.acc_id,
            fast_if_already_open=True,
        )

        acc_lock = _ACC_TAB_LOCKS.setdefault(self.acc_id, threading.RLock())
        with acc_lock:
            tabs = _cdp_get_tabs(self.port, timeout=3.0) or []
            existing_tab_ids = {t.get("id") for t in tabs if t.get("id")}

            with _STATE_LOCK:
                acc_jobs = _ACTIVE_JOBS_BY_ACC.setdefault(self.acc_id, {})
                # CHỈ dọn các tab_id mồ côi khi lấy được danh sách tab hợp lệ (existing_tab_ids không rỗng),
                # TUYỆT ĐỐI KHÔNG xóa acc_jobs nếu _cdp_get_tabs tạm thời timeout khi Chrome đang tải nặng!
                if existing_tab_ids:
                    for tid_old in list(acc_jobs.keys()):
                        if tid_old not in existing_tab_ids:
                            acc_jobs.pop(tid_old, None)
                # Nếu project_id này đã có tab đăng ký trước đó thì giải phóng để cấp mới
                for tid_old, pid_old in list(acc_jobs.items()):
                    if pid_old == self.project_id and tid_old != self.tab_id:
                        acc_jobs.pop(tid_old, None)
                busy_tabs = set(acc_jobs.keys())

            # 0. Nếu không ép mở chat mới và đã có tab hội thoại (/c/...) chứa đúng mã dự án -> nối tiếp
            if not force_new_chat and self.project_id:
                for t in tabs:
                    tid = t.get("id")
                    turl = (t.get("url") or "").strip()
                    ws = t.get("webSocketDebuggerUrl")
                    if tid and tid not in busy_tabs and ws and "/c/" in turl:
                        has_proj = _cdp_eval_js(
                            ws,
                            f"Boolean(document.body && (document.body.innerText || '').includes({json.dumps(self.project_id)}))",
                            await_promise=False,
                            timeout=2.0,
                        )
                        if has_proj:
                            self.tab_id = tid
                            self.ws_url = ws
                            self.resumed_existing_chat = True
                            break

            # 1. Tái sử dụng tab rảnh trong Bể 3 Tab (Pool) của tài khoản nếu chưa bị bất kỳ luồng nào giữ
            if not self.ws_url:
                for t in tabs:
                    tid = t.get("id")
                    turl = (t.get("url") or "").strip()
                    turl_base = turl.split("#")[0].split("?")[0].strip().rstrip("/")
                    ws = t.get("webSocketDebuggerUrl")
                    if tid and ws and tid not in busy_tabs:
                        if turl_base in (
                            "https://chatgpt.com",
                            "https://chat.openai.com",
                        ):
                            _install_chatgpt_tab_protection_js(ws)
                            self.tab_id = tid
                            self.ws_url = ws
                            break
                        elif turl.startswith("about:blank") or (
                            "/c/" in turl and force_new_chat
                        ):
                            _cdp_navigate(ws, CHATGPT_GUARD_URL, timeout=2.5)
                            self.tab_id = tid
                            self.ws_url = ws
                            break

            # 2. Mở 1 Tab ChatGPT mới tinh riêng biệt cho luồng này (Đảm bảo 3 luồng = 3 Tab độc lập!)
            if not self.ws_url:
                for _attempt in range(3):
                    try:
                        resp = requests.put(
                            f"http://127.0.0.1:{self.port}/json/new?https://chatgpt.com/?studio_login_guard=1",
                            timeout=5,
                        )
                        if resp.status_code == 200:
                            tab_info = resp.json()
                            new_tid = tab_info.get("id")
                            new_ws = tab_info.get("webSocketDebuggerUrl")
                            new_url = (tab_info.get("url") or "").strip()
                            if new_tid and new_ws and new_tid not in busy_tabs:
                                _install_chatgpt_tab_protection_js(new_ws)
                                if not new_url or new_url.startswith("about:blank"):
                                    _cdp_navigate(
                                        new_ws, CHATGPT_GUARD_URL, timeout=2.5
                                    )
                                self.tab_id = new_tid
                                self.ws_url = new_ws
                                break
                    except Exception:
                        time.sleep(0.3)

            # 3. Đăng ký NGAY LẬP TỨC tab_id của luồng này vào _ACTIVE_JOBS_BY_ACC bên trong khóa acc_lock!
            if self.tab_id:
                _install_chatgpt_tab_protection_js(self.ws_url)
                with _STATE_LOCK:
                    _PENDING_PROJECTS_BY_ACC.setdefault(self.acc_id, set()).discard(
                        self.project_id
                    )
                    _ACTIVE_JOBS_BY_ACC.setdefault(self.acc_id, {})[self.tab_id] = (
                        self.project_id
                    )
                    active_now = dict(_ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}))
                log_info(
                    f"[{self.project_id}] Đã mở & khóa Tab độc lập ({self.tab_id[:8]}) trên {self.cfg['label']} "
                    f"(Tổng {len(active_now)} luồng đang chạy song song trên {self.cfg['label']}: {list(active_now.values())})",
                    category="CHROME",
                    project_id=self.project_id,
                )

        if not self.ws_url or not self.tab_id:
            return False

        # Đợi ô nhập ChatGPT (ProseMirror / #prompt-textarea / #mobile-composer-prompt) xuất hiện trên Tab của luồng này.
        # Chrome vừa bật hoặc trang tải chậm: hết 50 nhịp mà chưa thấy ô nhập thì tải lại trang 1 lần và chờ thêm 40 nhịp.
        composer_sel = COMPOSER_SELECTOR
        for tick in range(100):
            if tick == 35:
                st_mid = _cdp_eval_js(
                    self.ws_url,
                    "(() => ({ href: window.location.href || '' }))()",
                    await_promise=False,
                    timeout=2.0,
                )
                href_mid = (st_mid.get("href") or "") if isinstance(st_mid, dict) else ""
                if (
                    not href_mid
                    or href_mid.startswith("about:blank")
                    or "/auth/" in href_mid
                    or ("/c/" not in href_mid and "chatgpt.com" not in href_mid)
                ):
                    _cdp_navigate(self.ws_url, CHATGPT_GUARD_URL, timeout=4.0)
            if tick == 58:
                log_warn(
                    f"[{self.project_id}] Khung chat trên {self.cfg['label']} chưa sẵn sàng -> Tải lại trang sạch 1 lần rồi chờ tiếp...",
                    category="CHROME",
                )
                _cdp_navigate(self.ws_url, CHATGPT_GUARD_URL, timeout=4.0)
            _install_chatgpt_tab_protection_js(self.ws_url)
            st = _cdp_eval_js(
                self.ws_url,
                f"""
                (() => {{
                    const href = window.location.href || '';
                    if (href.startsWith('about:blank') || (!href.includes('chatgpt.com') && !href.includes('openai.com'))) {{
                        return {{ blank: true, ready: false }};
                    }}
                    const onLogin = /\\/auth\\/login|auth\\.openai\\.com|\\/log-in/i.test(href);
                    return {{ blank: false, login: onLogin, ready: !onLogin && Boolean(document.querySelector('{composer_sel}')) }};
                }})()
                """,
                await_promise=False,
                timeout=3.0,
            )
            if isinstance(st, dict):
                # ChatGPT đã chuyển hẳn sang trang đăng nhập (phiên hết hạn): báo đăng xuất ngay, không chờ khung chat.
                if st.get("login") and tick >= 4:
                    _invalidate_account_login_state(self.acc_id, port=self.port)
                    try:
                        self.close_session_tab(keep_open=True)
                    except Exception:
                        pass
                    raise AccountNotLoggedInError(
                        self.acc_id,
                        f"Tài khoản {self.cfg['label']} đã bị ChatGPT đăng xuất (đang ở trang đăng nhập). "
                        f"Hãy mở {self.cfg['label']} và đăng nhập lại!",
                    )
                if st.get("ready"):
                    time.sleep(0.4)
                    is_auth_live = False
                    auth_reason = ""
                    for _auth_try in range(2):
                        is_auth_live, auth_reason = verify_ws_chatgpt_logged_in(
                            self.ws_url, acc_id=self.acc_id, port=self.port
                        )
                        if is_auth_live:
                            break
                        if any(
                            k in auth_reason.lower()
                            for k in ("chưa đăng nhập", "trang login", "rỗng")
                        ):
                            break
                        time.sleep(0.5)
                    if not is_auth_live:
                        _invalidate_account_login_state(self.acc_id, port=self.port)
                        try:
                            self.close_session_tab(keep_open=False)
                        except Exception:
                            pass
                        raise AccountNotLoggedInError(
                            self.acc_id,
                            f"Tài khoản {self.cfg['label']} chưa đăng nhập ChatGPT ({auth_reason}) -> Khóa gửi lệnh!",
                        )
                    if lock_thinking_medium:
                        self.ensure_thinking_effort_medium(target_effort=thinking_effort)
                    return True
                if st.get("blank") and tick in (0, 3, 8, 16):
                    _cdp_navigate(self.ws_url, CHATGPT_GUARD_URL, timeout=2.5)
            time.sleep(0.28)
        return False

    def ensure_thinking_effort_medium(self, target_effort: str = "medium") -> Dict[str, Any]:
        """
        Điều chỉnh chế độ Thinking effort trên ChatGPT Web:
        - `target_effort="medium"` (mặc định): Khóa Medium (dùng cho Step 2 Tiêu đề, Step 3 Giàn ý,
          lượt viết đầu các Stage A/B/C và Step 5 QA 2 vòng).
        - `target_effort="fast"` / `"instant"`: Chuyển sang Instant / Fast / Standard để tăng tốc 3x–4x
          khi viết nối tiếp, co giãn độ dài, tạo SEO Step 6 và tạo ảnh Thumbnail/Nền xanh Step 7.
        """
        if not self.ws_url:
            return {"ok": False, "reason": "NO_WS_URL"}

        eff_norm = str(target_effort or "medium").strip().lower()
        want_fast = eff_norm in ("fast", "instant", "low", "quick", "auto", "standard")
        js_mode_flag = "true" if want_fast else "false"

        js_lock_medium = f"""
        (async () => {{
            const WANT_FAST = {js_mode_flag};
            function dispatchMouseClickAt(el, x, y) {{
                if (!el) return;
                const opts = {{
                    bubbles: true,
                    cancelable: true,
                    view: window,
                    button: 0,
                    buttons: 1,
                    clientX: x,
                    clientY: y,
                    pointerId: 1,
                    pointerType: 'mouse',
                    isPrimary: true
                }};
                el.dispatchEvent(new PointerEvent('pointerdown', opts));
                el.dispatchEvent(new MouseEvent('mousedown', opts));
                if (typeof el.focus === 'function') el.focus();
                el.dispatchEvent(new PointerEvent('pointerup', opts));
                el.dispatchEvent(new MouseEvent('mouseup', opts));
                el.dispatchEvent(new MouseEvent('click', opts));
            }}

            function findModelEffortBtn() {{
                return (
                    document.querySelector('button[aria-label="Select ChatGPT model"]')
                    || document.querySelector('button[aria-label*="Select ChatGPT model" i]')
                    || document.querySelector('button[aria-label*="Thinking effort" i]')
                    || Array.from(document.querySelectorAll('form button[aria-haspopup="menu"]')).find(
                        b => /thinking|effort|instant|medium|high|low|standard|extended|gpt/i.test((b.innerText || '') + ' ' + (b.getAttribute('aria-label') || ''))
                    )
                    || document.querySelector('form button[aria-haspopup="menu"]')
                );
            }}

            function isTargetMatched(txt) {{
                const low = (txt || '').toLowerCase();
                if (!WANT_FAST) {{
                    return low.includes('medium');
                }}
                return (
                    low.includes('instant')
                    || low.includes('fast')
                    || low.includes('low')
                    || (!low.includes('medium') && !low.includes('high') && !low.includes('heavy') && !low.includes('extended') && !low.includes('pro'))
                );
            }}

            if (!window.location.href || window.location.href.startsWith('about:blank')) {{
                window.location.replace('https://chatgpt.com/');
                await new Promise(r => setTimeout(r, 2000));
            }}

            let modelBtn = null;
            for (let w = 0; w < 18; w++) {{
                modelBtn = findModelEffortBtn();
                if (modelBtn && (modelBtn.innerText || '').trim().length > 0) break;
                await new Promise(r => setTimeout(r, 180));
            }}
            if (!modelBtn) {{
                return {{ ok: false, reason: 'NO_MODEL_BTN' }};
            }}

            const initTxt = (modelBtn.innerText || '').trim();
            if (isTargetMatched(initTxt)) {{
                return {{ ok: true, before: initTxt, after: initTxt, alreadyMatched: true, alreadyMedium: !WANT_FAST }};
            }}

            for (let attempt = 0; attempt < 3; attempt++) {{
                const curBtn = findModelEffortBtn() || modelBtn;
                if (isTargetMatched(curBtn.innerText)) {{
                    break;
                }}

                let openMenuNow = document.querySelector('[role="menu"][data-state="open"], [data-reasoning-slider="true"], [role="slider"]');
                if (!openMenuNow) {{
                    curBtn.click();
                    await new Promise(r => setTimeout(r, 220));
                    openMenuNow = document.querySelector('[role="menu"][data-state="open"], [data-reasoning-slider="true"], [role="slider"]');
                }}
                if (!openMenuNow) {{
                    const rect = curBtn.getBoundingClientRect();
                    curBtn.dispatchEvent(new PointerEvent('pointerdown', {{
                        bubbles: true, cancelable: true, view: window, button: 0, buttons: 1,
                        clientX: rect.left + 10, clientY: rect.top + 10, pointerId: 1, pointerType: 'mouse', isPrimary: true
                    }}));
                    await new Promise(r => setTimeout(r, 220));
                }}

                const reasoningRow = document.querySelector('[data-reasoning-slider="true"], [aria-label="Power"]');
                const slider = document.querySelector('[role="slider"]');
                if (reasoningRow || slider) {{
                    const keyTarget = reasoningRow || slider;
                    if (typeof keyTarget.focus === 'function') keyTarget.focus();

                    // Đưa thanh trượt về mốc 0 (Instant / trái cùng) trước
                    for (let i = 0; i < 4; i++) {{
                        keyTarget.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowLeft', code: 'ArrowLeft', keyCode: 37, which: 37, bubbles: true, cancelable: true }}));
                        keyTarget.dispatchEvent(new KeyboardEvent('keyup', {{ key: 'ArrowLeft', code: 'ArrowLeft', keyCode: 37, which: 37, bubbles: true, cancelable: true }}));
                        await new Promise(r => setTimeout(r, 55));
                    }}

                    if (!WANT_FAST) {{
                        for (let step = 0; step < 4; step++) {{
                            if (isTargetMatched((findModelEffortBtn() || curBtn).innerText)) break;
                            keyTarget.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowRight', code: 'ArrowRight', keyCode: 39, which: 39, bubbles: true, cancelable: true }}));
                            keyTarget.dispatchEvent(new KeyboardEvent('keyup', {{ key: 'ArrowRight', code: 'ArrowRight', keyCode: 39, which: 39, bubbles: true, cancelable: true }}));
                            await new Promise(r => setTimeout(r, 90));
                            if (isTargetMatched((findModelEffortBtn() || curBtn).innerText)) break;
                        }}
                    }}

                    if (!isTargetMatched((findModelEffortBtn() || curBtn).innerText)) {{
                        const track = document.querySelector('[data-model-picker-power-slider] [data-orientation="horizontal"]')
                            || document.querySelector('[data-model-picker-power-slider]')
                            || reasoningRow;
                        if (track) {{
                            const tr = track.getBoundingClientRect();
                            if (tr.width > 10) {{
                                const clickRatio = WANT_FAST ? 0.05 : 0.5;
                                dispatchMouseClickAt(track, tr.left + tr.width * clickRatio, tr.top + tr.height * 0.5);
                                await new Promise(r => setTimeout(r, 150));
                            }}
                        }}
                    }}
                }} else {{
                    const items = Array.from(document.querySelectorAll('[role="menuitem"], [role="menuitemradio"], [role="option"]'));
                    const picked = WANT_FAST
                        ? items.find(x => /instant|fast|low|standard|auto/i.test(x.innerText || ''))
                        : items.find(x => (x.innerText || '').toLowerCase().includes('medium'));
                    if (picked) {{
                        picked.click();
                        await new Promise(r => setTimeout(r, 150));
                    }}
                }}

                document.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true }}));
                await new Promise(r => setTimeout(r, 110));

                if (isTargetMatched((findModelEffortBtn() || curBtn).innerText)) {{
                    break;
                }}
            }}

            const finalBtn = findModelEffortBtn() || modelBtn;
            const finalTxt = (finalBtn.innerText || '').trim();
            return {{
                ok: isTargetMatched(finalTxt),
                before: initTxt,
                after: finalTxt,
                effort: WANT_FAST ? 'fast' : 'medium'
            }};
        }})()
        """
        port_lock = _PORT_INJECT_LOCKS.setdefault(self.port, threading.Lock())
        with port_lock:
            res = _cdp_eval_js(
                self.ws_url, js_lock_medium, await_promise=True, timeout=10.0
            )
        if isinstance(res, dict) and res.get("before") != res.get("after"):
            target_lbl = "Fast/Instant" if want_fast else "Medium"
            log_info(
                f"[{self.project_id}] 🎯 Chuyển Model từ '{res.get('before', '').replace(chr(10), ' ')}' -> '{res.get('after', '').replace(chr(10), ' ')}' ({target_lbl})!",
                category="CHROME",
                project_id=self.project_id,
            )
        return res if isinstance(res, dict) else {"ok": False}

    def start_fresh_chat(
        self,
        step_name: str = "",
        lock_thinking_medium: bool = True,
        thinking_effort: str = "medium",
    ) -> bool:
        """
        Chuyển về ĐOẠN CHAT MỚI HOÀN TOÀN (New Chat) ngay trên Tab đang khóa của chính luồng này (`self.tab_id`),
        luôn duy trì chốt bảo vệ `#studio_login_guard` để không bao giờ bị tiến trình ngoài đóng Tab,
        đồng thời TUYỆT ĐỐI KHÔNG ĐỤNG CHẠM tới các Tab của các luồng khác đang chạy song song!
        """
        if not self.ws_url or not self.tab_id:
            return self.open_session_tab(force_new_chat=True)

        self.resumed_existing_chat = False

        # Kiểm tra xem tab hiện tại của luồng này còn sống trên trình duyệt hay không
        tabs_now = _cdp_get_tabs(self.port, timeout=1.5) or []
        if not any(t.get("id") == self.tab_id for t in tabs_now):
            self.tab_id = None
            self.ws_url = None
            return self.open_session_tab(force_new_chat=True)

        _install_chatgpt_tab_protection_js(self.ws_url)

        # Kiểm tra xem tab hiện tại của luồng này có đang ở sẵn trang chủ New Chat (chưa vào /c/...) hay không
        cur_path = _cdp_eval_js(
            self.ws_url,
            "window.location.pathname || '/'",
            await_promise=False,
            timeout=2.5,
        )
        if cur_path is None:
            # Nếu renderer của tab cũ bị treo sau khi render DOM lớn (ví dụ STEP 3 GenUI), đóng ngay tab đó và mở tab mới!
            try:
                requests.get(
                    f"http://127.0.0.1:{self.port}/json/close/{self.tab_id}",
                    timeout=2.0,
                )
            except Exception:
                pass
            with _STATE_LOCK:
                _ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}).pop(self.tab_id, None)
            self.tab_id = None
            self.ws_url = None
            return self.open_session_tab(force_new_chat=True)
        elif (
            isinstance(cur_path, str)
            and not cur_path.startswith("/c/")
            and cur_path != "blank"
        ):
            # Tab hiện tại của luồng này đã là trang chủ sạch sẽ -> dùng luôn!
            pass
        else:
            # Điều hướng trực tiếp tab đã khóa của luồng này về trang chủ New Chat kèm chốt bảo vệ
            nav_ok = _cdp_navigate(self.ws_url, CHATGPT_GUARD_URL, timeout=3.0)
            if not nav_ok:
                self.tab_id = None
                self.ws_url = None
                return self.open_session_tab(force_new_chat=True)

        time.sleep(0.5)

        composer_sel = COMPOSER_SELECTOR
        none_nav_ticks = 0
        for tick in range(45):
            _install_chatgpt_tab_protection_js(self.ws_url)
            st = _cdp_eval_js(
                self.ws_url,
                f"""
                (() => {{
                    const path = window.location.pathname || '/';
                    const hasBox = Boolean(document.querySelector('{composer_sel}'));
                    const isFresh = !path.includes('/c/');
                    return {{ ready: Boolean(hasBox && isFresh), path: path, isFresh: isFresh }};
                }})()
                """,
                await_promise=False,
                timeout=3.0,
            )
            if isinstance(st, dict):
                none_nav_ticks = 0
                if st.get("ready"):
                    time.sleep(0.2)
                    if lock_thinking_medium:
                        self.ensure_thinking_effort_medium(target_effort=thinking_effort)
                    return True
                if not st.get("isFresh") and tick in (3, 10):
                    _cdp_navigate(self.ws_url, CHATGPT_GUARD_URL, timeout=2.5)
            else:
                none_nav_ticks += 1
                if none_nav_ticks >= 3:
                    try:
                        requests.get(
                            f"http://127.0.0.1:{self.port}/json/close/{self.tab_id}",
                            timeout=2.0,
                        )
                    except Exception:
                        pass
                    with _STATE_LOCK:
                        _ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}).pop(self.tab_id, None)
                    self.tab_id = None
                    self.ws_url = None
                    return self.open_session_tab(
                        force_new_chat=True,
                        lock_thinking_medium=lock_thinking_medium,
                        thinking_effort=thinking_effort,
                    )
            time.sleep(0.28)
        return False

    def close_session_tab(self, keep_open: bool = False):
        with _STATE_LOCK:
            _PENDING_PROJECTS_BY_ACC.setdefault(self.acc_id, set()).discard(
                self.project_id
            )
            _LAST_ACTIVITY_TS_BY_ACC[self.acc_id] = time.time()
        if self.tab_id:
            acc_lock = _ACC_TAB_LOCKS.setdefault(self.acc_id, threading.RLock())
            with acc_lock:
                if not keep_open:
                    try:
                        tabs = _cdp_get_tabs(self.port, timeout=1.5) or []
                        if len(tabs) <= MAX_THREADS_PER_ACCOUNT and self.ws_url:
                            # Giữ lại tối đa 3 Tab ấm (Pool 3 Tab) mỗi tài khoản ở trang chủ có gắn #studio_login_guard
                            # để dự án kế tiếp tái sử dụng ngay lập tức mà không cần đóng/mở tab mới!
                            _cdp_navigate(self.ws_url, _fresh_guard_url(), timeout=2.5)
                            time.sleep(0.6)
                        else:
                            requests.get(
                                f"http://127.0.0.1:{self.port}/json/close/{self.tab_id}",
                                timeout=2.0,
                            )
                    except Exception:
                        pass
                with _STATE_LOCK:
                    _ACTIVE_JOBS_BY_ACC.get(self.acc_id, {}).pop(self.tab_id, None)
                    _LAST_ACTIVITY_TS_BY_ACC[self.acc_id] = time.time()

    def _harvest_latest_turn_from_backend_api(self) -> str:
        """
        Tầng 1 (Master Blueprint V6.0): Gọi fetch('/backend-api/conversation/' + convId)
        ngay bên trong Tab (kèm Bearer Token từ /api/auth/session) để thu hoạch 100% văn bản
        Markdown gốc của lượt trả lời cuối cùng mà không bị ảnh hưởng bởi DOM ảo hóa.
        """
        if not self.ws_url:
            return ""
        harvest_js = r"""
        (async () => {
            try {
                const mUrl = window.location.pathname.match(/\/c\/([0-9a-fA-F\-]{16,})/);
                if (!mUrl || !mUrl[1]) return "";
                const convId = mUrl[1];
                if (!window.__studioAccessToken) {
                    const sr = await fetch('/api/auth/session', { credentials: 'include' });
                    if (sr.ok) {
                        const sd = await sr.json();
                        if (sd && sd.accessToken) window.__studioAccessToken = sd.accessToken;
                    }
                }
                if (!window.__studioAccessToken) return "";
                const cr = await fetch('/backend-api/conversation/' + convId, {
                    credentials: 'include',
                    headers: {
                        'Authorization': 'Bearer ' + window.__studioAccessToken,
                        'Accept': 'application/json'
                    }
                });
                if (!cr.ok) return "";
                const conv = await cr.json();
                const mapping = conv.mapping || {};
                let cur = conv.current_node;
                const seen = new Set();
                const chain = [];
                while (cur && !seen.has(cur) && mapping[cur]) {
                    seen.add(cur);
                    chain.push(mapping[cur]);
                    cur = mapping[cur].parent;
                }
                chain.reverse();
                let lastUserIdx = -1;
                for (let i = 0; i < chain.length; i++) {
                    const msg = chain[i].message;
                    if (!msg) continue;
                    const role = (msg.author && msg.author.role) || "";
                    if (role === "user") lastUserIdx = i;
                }
                if (lastUserIdx < 0) return "";
                const asstParts = [];
                for (let i = lastUserIdx + 1; i < chain.length; i++) {
                    const msg = chain[i].message;
                    if (!msg || (msg.metadata && msg.metadata.is_visually_hidden_from_conversation)) continue;
                    const role = (msg.author && msg.author.role) || "";
                    const content = msg.content || {};
                    const ctype = content.content_type || "";
                    const rec = msg.recipient || "all";
                    const ch = msg.channel || "final";
                    if (role === "assistant" && (ctype === "text" || ctype === "multimodal_text") && (rec === "all" || !msg.recipient) && (ch === "final" || !msg.channel)) {
                        const parts = Array.isArray(content.parts) ? content.parts.filter(p => typeof p === "string") : [];
                        const txt = parts.join("\n").trim();
                        if (txt) asstParts.push(txt);
                    }
                }
                return asstParts.join("\n\n").trim();
            } catch (e) {
                return "";
            }
        })()
        """
        res = _cdp_eval_js(self.ws_url, harvest_js, await_promise=True, timeout=10.0)
        raw_md = str(res).strip() if isinstance(res, str) else ""
        if raw_md:
            # Làm sạch các thẻ GenUI nội bộ của ChatGPT (<box>, <title>, <text>, <badge>, <button>...) nếu có
            raw_md = re.sub(
                r"<button\b[^>]*>[\s\S]*?</button>", "", raw_md, flags=re.IGNORECASE
            )
            raw_md = re.sub(
                r"<icon\b[^>]*/>|<icon\b[^>]*>[\s\S]*?</icon>",
                "",
                raw_md,
                flags=re.IGNORECASE,
            )
            raw_md = re.sub(
                r"</?(?:box|row|col|text|title|badge|list|list-item)\b[^>]*>",
                "\n",
                raw_md,
                flags=re.IGNORECASE,
            )
            raw_md = re.sub(r"\n{3,}", "\n\n", raw_md).strip()
        return raw_md

    def send_prompt_and_wait(
        self,
        prompt_text: str,
        step_label: str = "STEP",
        timeout_sec: int = 900,
        progress_cb: Optional[Callable[[str, int], None]] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
        thinking_effort: str = "medium",
    ) -> str:
        """
        Bơm prompt vào ô chat của ChatGPT Web, tự động chọn Thinking effort (`medium` hoặc `fast`),
        bấm Gửi kèm xác nhận sentConfirmed, theo dõi streaming (chống ảo hóa DOM đa lượt)
        và thu hoạch 2 tầng (Backend API + DOM).
        """
        eff_mode = str(thinking_effort or "medium").strip().lower()
        want_medium_mode = eff_mode not in ("fast", "instant", "low", "quick", "auto", "standard")
        if not self.ws_url:
            if not self.open_session_tab(
                lock_thinking_medium=True,
                thinking_effort="medium" if want_medium_mode else "fast",
            ):
                raise RuntimeError(
                    f"Không thể kết nối tới khung chat ChatGPT trên {self.cfg['label']}. "
                    f"Hãy bấm mở {self.cfg['label']} trên thanh điều khiển và đăng nhập ChatGPT trước!"
                )

        step_stamp = f"seen_{int(time.time() * 1000)}"
        # Kiểm tra xem tab vừa nối tiếp có đang trong quá trình sinh câu trả lời dở (in_progress) hay không,
        # đồng thời đóng dấu (data-studio-seen) toàn bộ các node cũ để chống hiện tượng ChatGPT Web
        # ẩn/gỡ (unmount) các lượt đầu tiên khi hội thoại dài >= 4 lượt khiến nodes.length không tăng.
        init_state = _cdp_eval_js(
            self.ws_url,
            f"""
            (() => {{
                const stamp = {json.dumps(step_stamp)};
                const turnStates = Array.from(document.querySelectorAll('[data-talvt-turn-state]')).map(e => e.getAttribute('data-talvt-turn-state'));
                const hasIncomplete = turnStates.some(s => s && s !== 'complete');
                const stopBtn = document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop" i], .result-streaming');
                const isStreaming = Boolean(stopBtn || hasIncomplete);
                let nodes = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"]'));
                if (nodes.length === 0) {{
                    nodes = Array.from(document.querySelectorAll('[data-content-search-unit-key$=":assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
                }}
                let prevLastHead = '';
                if (nodes.length > 0) {{
                    const lastMd = nodes[nodes.length - 1].querySelector('.markdown') || nodes[nodes.length - 1];
                    prevLastHead = (lastMd.innerText || '').trim().slice(0, 120);
                }}
                return {{
                    isStreaming: isStreaming,
                    count: nodes.length,
                    prevLastHead: prevLastHead
                }};
            }})()
            """,
            await_promise=False,
            timeout=5.0,
        )
        already_streaming = bool(
            isinstance(init_state, dict)
            and init_state.get("isStreaming")
            and self.resumed_existing_chat
        )
        prev_last_head = (
            ""
            if already_streaming
            else (
                str(init_state.get("prevLastHead") or "")
                if isinstance(init_state, dict)
                else ""
            )
        )

        # Đóng dấu các node cũ trước khi gửi lệnh mới
        _cdp_eval_js(
            self.ws_url,
            f"""
            (() => {{
                const stamp = {json.dumps(step_stamp)};
                const keepLastUnmarked = {"true" if already_streaming else "false"};
                let nodes = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"]'));
                if (nodes.length === 0) {{
                    nodes = Array.from(document.querySelectorAll('[data-content-search-unit-key$=":assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
                }}
                const limit = keepLastUnmarked ? Math.max(0, nodes.length - 1) : nodes.length;
                for (let i = 0; i < limit; i++) {{
                    nodes[i].setAttribute('data-studio-seen', stamp);
                }}
                return limit;
            }})()
            """,
            await_promise=False,
            timeout=4.0,
        )
        prev_backend_md = (
            "" if already_streaming else self._harvest_latest_turn_from_backend_api()
        )
        prev_backend_head = prev_backend_md[:120].strip() if prev_backend_md else ""

        if not already_streaming:
            is_auth_send, auth_send_reason = verify_ws_chatgpt_logged_in(
                self.ws_url, acc_id=self.acc_id, port=self.port
            )
            if not is_auth_send:
                _invalidate_account_login_state(self.acc_id, port=self.port)
                raise AccountNotLoggedInError(
                    self.acc_id,
                    f"Tài khoản {self.cfg['label']} đã mất phiên đăng nhập ChatGPT ({auth_send_reason}) -> Ngừng gửi lệnh!",
                )
            # Áp đúng mức Thinking effort theo bước (`medium` cho sáng tác/QA, `fast` cho resize/nối/SEO)
            self.ensure_thinking_effort_medium(
                target_effort="medium" if want_medium_mode else "fast"
            )

            # Dùng ensure_ascii=True để mã hóa an toàn tuyệt đối mọi ký tự tiếng Nhật / Việt (\uXXXX)
            escaped_prompt_json = json.dumps(prompt_text, ensure_ascii=True)
            inject_js = f"""
            (async () => {{
                const text = {escaped_prompt_json};
                // Kiểm tra chốt chặn lần cuối: nếu nút Model chưa phải Medium thì tự động gạt thanh trượt Power Slider về Medium (mốc 1/2)
                try {{
                    function dispatchMouseClickAt(el, x, y) {{
                        if (!el) return;
                        const opts = {{ bubbles: true, cancelable: true, view: window, button: 0, buttons: 1, clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse', isPrimary: true }};
                        el.dispatchEvent(new PointerEvent('pointerdown', opts));
                        el.dispatchEvent(new MouseEvent('mousedown', opts));
                        if (typeof el.focus === 'function') el.focus();
                        el.dispatchEvent(new PointerEvent('pointerup', opts));
                        el.dispatchEvent(new MouseEvent('mouseup', opts));
                        el.dispatchEvent(new MouseEvent('click', opts));
                    }}
                    const wantMediumMode = {"true" if want_medium_mode else "false"};
                    const modelBtn = document.querySelector('button[aria-label="Select ChatGPT model"]')
                        || document.querySelector('form button[aria-haspopup="menu"]');
                    const curModTxt = modelBtn ? (modelBtn.innerText || '').toLowerCase() : '';
                    const needSwitchModel = Boolean(
                        modelBtn && (
                            wantMediumMode
                                ? !curModTxt.includes('medium')
                                : (curModTxt.includes('medium') || curModTxt.includes('high') || curModTxt.includes('heavy') || curModTxt.includes('extended'))
                        )
                    );
                    if (needSwitchModel) {{
                        modelBtn.click();
                        await new Promise(res => setTimeout(res, 220));
                        const reasoningRow = document.querySelector('[data-reasoning-slider="true"], [aria-label="Power"]');
                        const slider = document.querySelector('[role="slider"]');
                        if (reasoningRow || slider) {{
                            const keyTarget = reasoningRow || slider;
                            if (typeof keyTarget.focus === 'function') keyTarget.focus();
                            for (let i = 0; i < 4; i++) {{
                                keyTarget.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowLeft', code: 'ArrowLeft', keyCode: 37, which: 37, bubbles: true, cancelable: true }}));
                                await new Promise(res => setTimeout(res, 55));
                            }}
                            if (wantMediumMode) {{
                                for (let step = 0; step < 4; step++) {{
                                    if ((modelBtn.innerText || '').toLowerCase().includes('medium')) break;
                                    keyTarget.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowRight', code: 'ArrowRight', keyCode: 39, which: 39, bubbles: true, cancelable: true }}));
                                    await new Promise(res => setTimeout(res, 90));
                                }}
                            }}
                        }} else {{
                            const items = Array.from(document.querySelectorAll('[role="menuitem"], [role="menuitemradio"], [role="option"]'));
                            const pickItem = wantMediumMode
                                ? items.find(x => (x.innerText || '').toLowerCase().includes('medium'))
                                : items.find(x => /instant|fast|low|standard|auto/i.test(x.innerText || ''));
                            if (pickItem) pickItem.click();
                        }}
                        document.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true }}));
                        await new Promise(res => setTimeout(res, 100));
                    }}
                }} catch (e) {{}}

                document.querySelectorAll('button[aria-label="Remove pasted text attachment"]').forEach(b => b.click());

                const el = document.querySelector(
                    '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [data-composer-markdown], div[role="textbox"][contenteditable="true"], main textarea'
                );
                if (!el) return {{ ok: false, err: 'NO_PROMPT_BOX' }};
                el.focus();

                if (el.tagName === 'TEXTAREA') {{
                    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
                    nativeSetter.call(el, text);
                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    await new Promise(r => setTimeout(r, 120));
                }} else {{
                    // Master Blueprint V6.0: DataTransfer + ClipboardEvent('paste')
                    el.focus();
                    if ((el.innerText || '').trim().length > 0) {{
                        const sel = window.getSelection();
                        const range = document.createRange();
                        range.selectNodeContents(el);
                        sel.removeAllRanges();
                        sel.addRange(range);
                        document.execCommand('delete', false, null);
                        await new Promise(r => setTimeout(r, 80));
                    }}
                    if (text.length > 12000) {{
                        const headLine = text.slice(0, 1200) + '\\n\\n[xem toàn bộ nội dung đính kèm bên dưới]';
                        const dtHead = new DataTransfer();
                        dtHead.setData('text/plain', headLine);
                        el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dtHead, bubbles: true, cancelable: true }}));
                        await new Promise(r => setTimeout(r, 50));
                        const dtFull = new DataTransfer();
                        dtFull.setData('text/plain', text);
                        el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dtFull, bubbles: true, cancelable: true }}));
                    }} else {{
                        const lines = text.split('\\n');
                        const chunks = [];
                        let cur = [];
                        let curLen = 0;
                        for (const ln of lines) {{
                            if (cur.length >= 45 || (curLen + ln.length) > 3200) {{
                                chunks.push(cur.join('\\n') + '\\n');
                                cur = [];
                                curLen = 0;
                            }}
                            cur.push(ln);
                            curLen += ln.length + 1;
                        }}
                        if (cur.length > 0) chunks.push(cur.join('\\n'));
                        for (const ch of chunks) {{
                            const dt = new DataTransfer();
                            dt.setData('text/plain', ch);
                            el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }}));
                            await new Promise(r => setTimeout(r, 15));
                        }}
                    }}
                }}

                // Vòng lặp xác nhận gửi thật sự (sentConfirmed - Master Blueprint V6.0)
                let sentConfirmed = false;
                for (let s = 0; s < 30; s++) {{
                    await new Promise(r => setTimeout(r, 180));
                    const stopNow = document.querySelector('[data-testid="stop-button"], form button[aria-label*="Stop" i], button[aria-label*="Stop streaming" i]');
                    const curBox = document.querySelector('#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [role="textbox"][contenteditable="true"], main textarea');
                    const curTextLen = curBox ? ((curBox.tagName === 'TEXTAREA' ? curBox.value : curBox.innerText) || '').trim().length : 0;
                    const hasAttachment = Array.from(document.querySelectorAll('form button')).some(
                        b => (b.getAttribute('aria-label') || '').includes('Remove pasted text')
                    );
                    if (stopNow || (s > 0 && curTextLen === 0 && !hasAttachment)) {{
                        sentConfirmed = true;
                        break;
                    }}
                    const sendBtn = document.querySelector('button[data-testid="send-button"], button[data-testid="fruitjuice-send-button"], form button[aria-label*="Send" i], button[aria-label*="Send prompt" i], form button[type="submit"]');
                    if (sendBtn && !sendBtn.disabled) {{
                        sendBtn.click();
                    }} else if (s >= 5 && !hasAttachment) {{
                        const enterEvt = new KeyboardEvent('keydown', {{
                            key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true
                        }});
                        el.dispatchEvent(enterEvt);
                    }}
                }}
                return {{ ok: sentConfirmed, method: 'paste_sent_confirmed' }};
            }})()
            """
            port_lock = _PORT_INJECT_LOCKS.setdefault(self.port, threading.Lock())
            inj_res = None
            for inj_attempt in range(3):
                _install_chatgpt_tab_protection_js(self.ws_url)
                with port_lock:
                    inj_res = _cdp_eval_js(
                        self.ws_url, inject_js, await_promise=True, timeout=45.0
                    )
                if isinstance(inj_res, dict) and inj_res.get("ok"):
                    break
                is_auth_retry, auth_retry_reason = verify_ws_chatgpt_logged_in(
                    self.ws_url, acc_id=self.acc_id, port=self.port
                )
                if not is_auth_retry:
                    _invalidate_account_login_state(self.acc_id, port=self.port)
                    raise AccountNotLoggedInError(
                        self.acc_id,
                        f"Tài khoản {self.cfg['label']} chưa đăng nhập ChatGPT ({auth_retry_reason}) -> Dừng gửi lệnh!",
                    )
                log_warn(
                    f"[{self.project_id}] Thử gửi lệnh lại vào ChatGPT ({self.cfg['label']}) lần {inj_attempt + 2}/3 (kết quả trước: {inj_res})...",
                    category="CHROME",
                    project_id=self.project_id,
                )
                tabs_chk = _cdp_get_tabs(self.port, timeout=1.5) or []
                if not any(t.get("id") == self.tab_id for t in tabs_chk):
                    self.tab_id = None
                    self.ws_url = None
                    self.open_session_tab(force_new_chat=True)
                else:
                    _cdp_navigate(self.ws_url, CHATGPT_GUARD_URL, timeout=2.5)
                    for _w in range(20):
                        time.sleep(0.5)
                        has_box = _cdp_eval_js(
                            self.ws_url,
                            f"Boolean(document.querySelector('{COMPOSER_SELECTOR}'))",
                            await_promise=False,
                            timeout=2.0,
                        )
                        if has_box:
                            break
                    self.ensure_thinking_effort_medium(
                        target_effort="medium" if want_medium_mode else "fast"
                    )
            if not isinstance(inj_res, dict) or not inj_res.get("ok"):
                raise RuntimeError(
                    f"Không thể gửi lệnh vào ChatGPT ({self.cfg['label']}): {inj_res}"
                )

        # Chờ ChatGPT bắt đầu sinh câu trả lời và theo dõi streaming cho đến khi hoàn tất
        start_t = time.time()
        last_text = ""
        stable_ticks = 0
        started_responding = False
        # Lệnh báo "đã gửi" nhưng không xuất hiện trên trang (lỗi thật 27/11: chờ 15 phút vô ích) -> gửi lại 1 lần sau 75s.
        resend_budget = 0 if already_streaming else 1
        # So bằng chữ cái/chữ số để markdown hiển thị (**, #, `) không làm lệch phép so sánh.
        prompt_head_norm = re.sub(r"[\W_]+", "", (prompt_text or "").lower())[:30]
        last_user_head_js = """
        (() => {
            const us = document.querySelectorAll('[data-message-author-role="user"]');
            const last = us.length ? (us[us.length - 1].innerText || '') : '';
            return last.replace(/\\s+/g, ' ').trim().slice(0, 200);
        })()
        """

        poll_js = f"""
        (() => {{
            try {{
                if (!window.location.hash.includes('studio_login_guard')) {{
                    window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search + '#studio_login_guard');
                }}
            }} catch (e) {{}}
            const stamp = {json.dumps(step_stamp)};
            const prevLastHead = {json.dumps(prev_last_head, ensure_ascii=True)};
            // Tự động bấm nút Continue generating nếu xuất hiện
            const btns = Array.from(document.querySelectorAll('button'));
            for (const b of btns) {{
                const t = (b.innerText || '').trim().toLowerCase();
                if (t.includes('continue generating') || t.includes('tiếp tục tạo') || b.getAttribute('data-testid') === 'continue-button') {{
                    b.click();
                }}
            }}
            const turnStates = Array.from(document.querySelectorAll('[data-talvt-turn-state]')).map(e => e.getAttribute('data-talvt-turn-state'));
            const hasIncompleteTurn = turnStates.some(s => s && s !== 'complete');
            const stopBtn = document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .result-streaming');
            const isStreaming = Boolean(stopBtn || hasIncompleteTurn);
            let nodes = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"]'));
            if (nodes.length === 0) {{
                nodes = Array.from(document.querySelectorAll('[data-content-search-unit-key$=":assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
            }}
            if (nodes.length > 0) {{
                try {{ nodes[nodes.length - 1].scrollIntoView({{ block: 'end' }}); }} catch (e) {{}}
            }}
            let newNodes = nodes.filter(n => n.getAttribute('data-studio-seen') !== stamp);
            if (newNodes.length === 0 && nodes.length > 0 && prevLastHead) {{
                const lastMd = nodes[nodes.length - 1].querySelector('.markdown') || nodes[nodes.length - 1];
                const lastTxt = (lastMd.innerText || '').trim();
                if (lastTxt && lastTxt.slice(0, 120) !== prevLastHead) {{
                    newNodes = [nodes[nodes.length - 1]];
                }}
            }}
            let latestText = '';
            if (newNodes.length > 0) {{
                const parts = [];
                for (const n of newNodes) {{
                    const md = n.querySelector('.markdown') || n;
                    const txt = (md.innerText || '').trim();
                    if (txt) parts.push(txt);
                }}
                latestText = parts.join('\\n\\n');
            }}
            let alertText = '';
            try {{
                const alertNodes = Array.from(document.querySelectorAll('[role="alert"], .toast-root, [data-testid*="limit"], [data-testid*="rate"], [class*="rate-limit"]'));
                if (alertNodes.length > 0) {{
                    alertText = alertNodes.map(a => (a.innerText || '').trim()).filter(Boolean).join(' | ').slice(0, 400);
                }}
            }} catch (e) {{}}
            return {{
                hasNewTurn: newNodes.length > 0,
                isStreaming: isStreaming,
                text: latestText,
                alertText: alertText
            }};
        }})()
        """

        none_poll_ticks = 0
        while time.time() - start_t < timeout_sec:
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng tiến trình theo yêu cầu người dùng.")

            time.sleep(0.85)
            state = _cdp_eval_js(self.ws_url, poll_js, await_promise=False, timeout=6.0)
            if not isinstance(state, dict):
                none_poll_ticks += 1
                # Nếu văn bản đã nhận được rất đầy đủ (>= 5.000 ký tự) và tab đột ngột đơ DOM khi hoàn tất render GenUI
                if len(last_text) >= 5000 and none_poll_ticks >= 3:
                    return last_text
                # Kiểm tra sớm nếu tab Chrome bị đóng hoặc mất kết nối CDP để Failover ngay, không treo 15 phút
                if none_poll_ticks >= 8:
                    alive_tabs = _cdp_get_tabs(getattr(self, "port", 0), timeout=2.5)
                    tab_gone = alive_tabs is None or not any(
                        str(t.get("id", "")) == str(getattr(self, "tab_id", ""))
                        for t in (alive_tabs or [])
                    )
                    if tab_gone or none_poll_ticks >= 15:
                        raise RuntimeError(
                            f"Tab Chrome trên {self.cfg['label']} bị đóng hoặc mất phản hồi CDP tại {step_label} -> Chuyển nick khác!"
                        )
                continue
            none_poll_ticks = 0

            has_new_turn = bool(state.get("hasNewTurn"))
            is_streaming = bool(state.get("isStreaming"))
            curr_text = str(state.get("text") or "").strip()
            alert_text = str(state.get("alertText") or "").strip()

            rl_detected = _detect_rate_limit_in_text(alert_text, 500) or (
                _detect_rate_limit_in_text(curr_text, 600) if not is_streaming else ""
            )
            if rl_detected:
                mark_account_rate_limited(
                    self.acc_id,
                    reason=f"ChatGPT báo giới hạn tại {step_label}: {rl_detected}",
                    cooldown_sec=ACCOUNT_LIMIT_COOLDOWN_SEC,
                )
                raise AccountRateLimitError(
                    self.acc_id,
                    f"Tài khoản {self.cfg['label']} bị giới hạn (Limit) tại {step_label}: {rl_detected}",
                )

            if has_new_turn and curr_text:
                started_responding = True
                if progress_cb:
                    progress_cb(step_label, len(curr_text))

                if curr_text == last_text and not is_streaming:
                    stable_ticks += 1
                    # Khi nút Stop đã biến mất và văn bản đứng yên suốt ~1.7 giây (2 nhịp) -> Thu hoạch Tầng 1 Backend API + Tầng 2 DOM!
                    if stable_ticks >= 2:
                        backend_md = self._harvest_latest_turn_from_backend_api()
                        if backend_md and len(backend_md) >= int(len(curr_text) * 0.85):
                            return backend_md
                        return curr_text
                else:
                    stable_ticks = 0
                    last_text = curr_text
            else:
                # Dự phòng Tầng 1: Nếu không còn streaming sau 10s mà DOM chưa hiện node mới, kiểm tra thẳng Backend API
                if not is_streaming and (time.time() - start_t) > 10:
                    backend_md = self._harvest_latest_turn_from_backend_api()
                    if (
                        backend_md
                        and backend_md[:120].strip() != prev_backend_head
                        and len(backend_md) > 80
                    ):
                        if progress_cb:
                            progress_cb(step_label, len(backend_md))
                        return backend_md

                # Sau 75 giây mà tin nhắn cuối của người dùng trên trang không phải lệnh vừa gửi -> lệnh đã mất, gửi lại 1 lần.
                if (
                    resend_budget > 0
                    and not started_responding
                    and not is_streaming
                    and prompt_head_norm
                    and (time.time() - start_t) > 75
                ):
                    last_user_head = _cdp_eval_js(
                        self.ws_url, last_user_head_js, await_promise=False, timeout=4.0
                    )
                    if isinstance(last_user_head, str) and not re.sub(
                        r"[\W_]+", "", last_user_head.lower()
                    ).startswith(prompt_head_norm):
                        resend_budget -= 1
                        log_warn(
                            f"[{self.project_id}] Lệnh {step_label} không xuất hiện trên ChatGPT ({self.cfg['label']}) sau 75 giây -> Gửi lại 1 lần...",
                            category="CHROME",
                            project_id=self.project_id,
                        )
                        with _PORT_INJECT_LOCKS.setdefault(self.port, threading.Lock()):
                            _cdp_eval_js(
                                self.ws_url, inject_js, await_promise=True, timeout=45.0
                            )
                        start_t = time.time()
                        continue

                # Nếu sau 25 giây vẫn chưa thấy phản hồi mới, kiểm tra xem nút Send còn đó không và bấm lại
                if (
                    not started_responding
                    and not is_streaming
                    and (time.time() - start_t) > 20
                ):
                    _cdp_eval_js(
                        self.ws_url,
                        """
                        (() => {
                            const b = document.querySelector('button[type="submit"], [data-testid="send-button"], button[aria-label="Send" i]');
                            if (b && !b.disabled) b.click();
                        })()
                        """,
                        await_promise=False,
                        timeout=3.0,
                    )

        if last_text:
            backend_md = self._harvest_latest_turn_from_backend_api()
            if backend_md and len(backend_md) >= int(len(last_text) * 0.85):
                return backend_md
            return last_text
        # Khi tài khoản hoàn toàn không phản hồi sau timeout_sec (600s) -> Đánh dấu tạm dừng 30 phút và đẩy sang nick khác!
        mark_account_rate_limited(
            self.acc_id,
            reason=f"Quá thời gian chờ ({timeout_sec}s) không phản hồi tại bước {step_label}",
            cooldown_sec=ACCOUNT_LIMIT_COOLDOWN_SEC,
        )
        raise AccountRateLimitError(
            self.acc_id,
            f"Quá thời gian chờ ({timeout_sec}s) phản hồi từ ChatGPT trên {self.cfg['label']} tại bước {step_label} -> Tạm dừng {self.cfg['label']} 30 phút và chuyển sang nick khác!",
        )

    @staticmethod
    def _prepare_ref_image_signature(
        reference_image_b64: Optional[str],
    ) -> Optional[Dict[str, Any]]:
        if not reference_image_b64 or len(reference_image_b64) < 100:
            return None
        try:
            import base64
            import hashlib
            import io

            import numpy as np
            from PIL import Image

            raw = base64.b64decode(reference_image_b64)
            sha256_hex = hashlib.sha256(raw).hexdigest()
            with Image.open(io.BytesIO(raw)) as im:
                size = im.size
                arr64 = np.asarray(
                    im.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR),
                    dtype=np.float32,
                )
            return {"sha256": sha256_hex, "size": size, "arr64": arr64}
        except Exception:
            return None

    @staticmethod
    def _validate_harvested_image_b64(
        b64_data: str,
        ref_sig: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """
        Kiểm tra ảnh Base64 vừa thu từ ChatGPT Web trước khi chấp nhận:
        1. Phải là ảnh thật hợp lệ (KHÔNG phải ảnh loading placeholder 4 khối xanh nền đen hoặc khung đen trống).
        2. Nếu có ảnh tham chiếu gửi kèm -> tuyệt đối KHÔNG được trùng / thu nhầm chính ảnh tham chiếu vừa upload.
        """
        if not b64_data:
            return False, "EMPTY_B64"
        try:
            import base64
            import hashlib
            import io

            import numpy as np
            from PIL import Image

            from channels.padre_mx.backend.renderer import is_chatgpt_placeholder_image_bytes

            raw = base64.b64decode(b64_data)
            is_ph, ph_reason = is_chatgpt_placeholder_image_bytes(raw)
            if is_ph:
                return False, ph_reason

            if ref_sig:
                if hashlib.sha256(raw).hexdigest() == ref_sig["sha256"]:
                    return False, "SAME_SHA_AS_REFERENCE_IMAGE"
                with Image.open(io.BytesIO(raw)) as im:
                    cw, ch = im.size
                    rw, rh = ref_sig["size"]
                    cand_ratio = cw / max(1, ch)
                    ref_ratio = rw / max(1, rh)
                    if abs(cand_ratio - ref_ratio) < 0.05:
                        arr64 = np.asarray(
                            im.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR),
                            dtype=np.float32,
                        )
                        mad = float(np.mean(np.abs(arr64 - ref_sig["arr64"])))
                        if mad < 12.0:
                            return (
                                False,
                                f"ECHOED_REFERENCE_IMAGE (mad={mad:.2f}, size={cw}x{ch})",
                            )
            return True, ""
        except Exception as exc:
            return False, f"INVALID_IMAGE ({exc})"

    def generate_image_and_harvest_base64(
        self,
        prompt_text: str,
        step_label: str = "THUMBNAIL_GEN",
        timeout_sec: int = 300,
        progress_cb: Optional[Callable[[str, int], None]] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
        reference_image_b64: Optional[str] = None,
        reference_image_name: str = "character_reference.png",
    ) -> Dict[str, Any]:
        """
        Gửi lệnh tạo ảnh Thumbnail (hoặc kèm ảnh tham chiếu `reference_image_b64`) vào ChatGPT Web,
        chờ công cụ tạo ảnh (GPT-4o / DALL-E) vẽ xong ảnh thực tế và thu hoạch ảnh chất lượng gốc về dưới dạng Base64 PNG
        (ưu tiên Tầng 1 Backend API asset_pointer + fallback Tầng 2 DOM <img> lọc sạch placeholder/SVG/blur).
        """
        if not self.ws_url:
            if not self.open_session_tab(force_new_chat=True):
                raise RuntimeError(
                    f"Không thể kết nối tới khung chat ChatGPT trên {self.cfg['label']}."
                )
        is_auth_img, auth_img_reason = verify_ws_chatgpt_logged_in(
            self.ws_url, acc_id=self.acc_id, port=self.port
        )
        if not is_auth_img:
            _invalidate_account_login_state(self.acc_id, port=self.port)
            raise AccountNotLoggedInError(
                self.acc_id,
                f"Tài khoản {self.cfg['label']} chưa đăng nhập ChatGPT ({auth_img_reason}) -> Không gửi lệnh vẽ Thumbnail!",
            )
        # Dùng chế độ Fast/Instant khi vẽ ảnh để ChatGPT gọi Image Tool ngay thay vì ngồi Thinking kéo dài hoặc trả lời văn bản.
        try:
            self.ensure_thinking_effort_medium(target_effort="fast")
        except Exception:
            pass

        ref_sig = self._prepare_ref_image_signature(reference_image_b64)
        img_stamp = f"img_seen_{int(time.time() * 1000)}"
        # Đóng dấu toàn bộ ảnh và lượt trả lời cũ + reset danh sách ảnh placeholder/bị loại cho phiên này
        _cdp_eval_js(
            self.ws_url,
            f"""
            (() => {{
                const stamp = {json.dumps(img_stamp)};
                window.__studioRejectedImgSrcs = [];
                window.__studioPreImgSrcs = [];
                document.querySelectorAll('img').forEach(im => {{
                    im.setAttribute('data-studio-img-seen', stamp);
                    const s = im.currentSrc || im.src || '';
                    if (s) window.__studioPreImgSrcs.push(s);
                }});
                document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"], article[data-turn="assistant"], div[data-turn="assistant"]').forEach(n => n.setAttribute('data-studio-turn-seen', stamp));
                return true;
            }})()
            """,
            await_promise=False,
            timeout=4.0,
        )

        escaped_prompt_json = json.dumps(prompt_text, ensure_ascii=True)
        escaped_ref_b64_json = json.dumps(reference_image_b64 or "", ensure_ascii=True)
        escaped_ref_name_json = json.dumps(
            reference_image_name or "character_reference.png", ensure_ascii=True
        )
        inject_js = f"""
        (async () => {{
            const text = {escaped_prompt_json};
            const refB64 = {escaped_ref_b64_json};
            const refName = {escaped_ref_name_json};
            const stamp = {json.dumps(img_stamp)};
            document.querySelectorAll('button[aria-label="Remove pasted text attachment"]').forEach(b => b.click());
            const el = document.querySelector(
                '#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [data-composer-markdown], div[role="textbox"][contenteditable="true"], main textarea'
            );
            if (!el) return {{ ok: false, err: 'NO_PROMPT_BOX' }};
            el.focus();

            // Đính kèm ảnh tham chiếu (Reference Image) vào khung chat ChatGPT trước khi gửi lệnh
            if (refB64 && refB64.length > 100) {{
                try {{
                    const byteChars = atob(refB64);
                    const byteNums = new Uint8Array(byteChars.length);
                    for (let i = 0; i < byteChars.length; i++) {{
                        byteNums[i] = byteChars.charCodeAt(i);
                    }}
                    const blob = new Blob([byteNums], {{ type: 'image/png' }});
                    const file = new File([blob], refName, {{ type: 'image/png', lastModified: Date.now() }});
                    const dtImg = new DataTransfer();
                    dtImg.items.add(file);
                    const formEl = el.closest('form') || document.querySelector('main form') || document.body;
                    const countFormAttach = () => formEl.querySelectorAll('img, [data-testid*="attachment"], button[aria-label*="Remove" i]').length;
                    const preAttachCnt = countFormAttach();
                    el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dtImg, bubbles: true, cancelable: true }}));
                    await new Promise(r => setTimeout(r, 850));

                    const hasNewPreview = countFormAttach() > preAttachCnt;
                    if (!hasNewPreview) {{
                        const fileInputs = Array.from(document.querySelectorAll('input[type="file"]'));
                        const targetInput = fileInputs.find(inp => !inp.accept || inp.accept.includes('image') || inp.accept.includes('*')) || fileInputs[0];
                        if (targetInput) {{
                            const dtIn = new DataTransfer();
                            dtIn.items.add(file);
                            targetInput.files = dtIn.files;
                            targetInput.dispatchEvent(new Event('change', {{ bubbles: true }}));
                            targetInput.dispatchEvent(new Event('input', {{ bubbles: true }}));
                        }}
                    }}

                    // Chờ ảnh tham chiếu upload xong lên ChatGPT (tối đa ~12 giây)
                    for (let w = 0; w < 40; w++) {{
                        await new Promise(r => setTimeout(r, 300));
                        const uploading = formEl.querySelector('[role="progressbar"], [aria-busy="true"], svg.animate-spin');
                        const previewNow = countFormAttach() > preAttachCnt;
                        if (previewNow && !uploading && w >= 4) break;
                    }}
                    // Đánh dấu mọi thẻ <img> của ảnh đính kèm để bộ thu hoạch không lấy nhầm ảnh tham chiếu
                    document.querySelectorAll('form img, [data-message-author-role="user"] img, article[data-turn="user"] img, div[data-turn="user"] img, [data-testid*="user"] img').forEach(im => {{
                        im.setAttribute('data-studio-img-seen', stamp);
                        const s = im.currentSrc || im.src || '';
                        if (s && Array.isArray(window.__studioRejectedImgSrcs) && !window.__studioRejectedImgSrcs.includes(s)) {{
                            window.__studioRejectedImgSrcs.push(s);
                        }}
                    }});
                }} catch (eRef) {{}}
            }}

            el.focus();
            if (el.tagName === 'TEXTAREA') {{
                const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
                nativeSetter.call(el, text);
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                await new Promise(r => setTimeout(r, 150));
            }} else {{
                if ((el.innerText || '').trim().length > 0) {{
                    const sel = window.getSelection();
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    sel.removeAllRanges();
                    sel.addRange(range);
                    document.execCommand('delete', false, null);
                    await new Promise(r => setTimeout(r, 80));
                }}
                const dt = new DataTransfer();
                dt.setData('text/plain', text);
                el.dispatchEvent(new ClipboardEvent('paste', {{ clipboardData: dt, bubbles: true, cancelable: true }}));
                await new Promise(r => setTimeout(r, 180));
                if ((el.innerText || '').trim().length === 0) {{
                    try {{
                        document.execCommand('insertText', false, text);
                    }} catch (eIns) {{}}
                    await new Promise(r => setTimeout(r, 150));
                }}
                if ((el.innerText || '').trim().length === 0) {{
                    el.textContent = text;
                    el.dispatchEvent(new InputEvent('input', {{ bubbles: true, data: text, inputType: 'insertText' }}));
                    await new Promise(r => setTimeout(r, 150));
                }}
            }}

            const initLenCheck = ((el.tagName === 'TEXTAREA' ? el.value : el.innerText) || '').trim().length;
            let sawTextInBox = initLenCheck > 0;
            if (!sawTextInBox) {{
                return {{ ok: false, err: 'EMPTY_PROMPT_AFTER_PASTE' }};
            }}

            let sentConfirmed = false;
            for (let s = 0; s < 35; s++) {{
                await new Promise(r => setTimeout(r, 180));
                const stopNow = document.querySelector('[data-testid="stop-button"], form button[aria-label*="Stop" i], button[aria-label*="Stop streaming" i]');
                const curBox = document.querySelector('#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [role="textbox"][contenteditable="true"], main textarea');
                const curTextLen = curBox ? ((curBox.tagName === 'TEXTAREA' ? curBox.value : curBox.innerText) || '').trim().length : 0;
                if (curTextLen > 0) sawTextInBox = true;
                if (stopNow || (s > 0 && sawTextInBox && curTextLen === 0)) {{
                    sentConfirmed = true;
                    break;
                }}
                const sendBtn = document.querySelector('button[data-testid="send-button"], button[data-testid="fruitjuice-send-button"], form button[aria-label*="Send" i], button[aria-label*="Send prompt" i], form button[type="submit"]');
                if (sendBtn && !sendBtn.disabled) {{
                    sendBtn.click();
                }} else if (s >= 6) {{
                    el.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true }}));
                }}
            }}
            await new Promise(r => setTimeout(r, 300));
            document.querySelectorAll('form img, [data-message-author-role="user"] img, article[data-turn="user"] img, div[data-turn="user"] img, [data-turn="user"] img, [data-testid*="user"] img').forEach(im => {{
                im.setAttribute('data-studio-img-seen', stamp);
                const s = im.currentSrc || im.src || '';
                if (s && Array.isArray(window.__studioRejectedImgSrcs) && !window.__studioRejectedImgSrcs.includes(s)) {{
                    window.__studioRejectedImgSrcs.push(s);
                }}
            }});
            return {{ ok: sentConfirmed }};
        }})()
        """
        inj_res = _cdp_eval_js(self.ws_url, inject_js, await_promise=True, timeout=45.0)
        if not isinstance(inj_res, dict) or not inj_res.get("ok"):
            return {"success": False, "error": f"Không thể gửi lệnh tạo ảnh: {inj_res}"}

        start_t = time.time()
        idle_after_stream_ticks = 0
        retried_text_nudge = False

        _filter_img_js_fn = """
            const userImgSrcs = new Set(Array.from(document.querySelectorAll(
                'form img, [data-message-author-role="user"] img, article[data-turn="user"] img, div[data-turn="user"] img, [data-turn="user"] img, [data-testid*="user"] img'
            )).map(x => x.currentSrc || x.src || '').filter(Boolean));
            const preSrcs = new Set(Array.isArray(window.__studioPreImgSrcs) ? window.__studioPreImgSrcs : []);
            const rejectedSrcs = new Set(Array.isArray(window.__studioRejectedImgSrcs) ? window.__studioRejectedImgSrcs : []);
            const isValidGeneratedDomImg = (im) => {
                if (!im) return false;
                if (im.getAttribute('data-studio-img-seen') === stamp) return false;
                if (im.closest('[data-message-author-role="user"], article[data-turn="user"], div[data-turn="user"], [data-turn="user"], [data-testid*="user"], form, nav, aside, header, footer')) return false;
                const src = im.currentSrc || im.src || '';
                if (!src || src.length < 15) return false;
                if (userImgSrcs.has(src) || preSrcs.has(src) || rejectedSrcs.has(src)) return false;
                // Loại bỏ SVG, icon, UI assets tĩnh trên oaistatic.com (ảnh AI sinh ra luôn ở estuary / oaiusercontent / files / blob / raster dataURL)
                if (/^data:image\\/svg|\\.svg(\\?|#|$)/i.test(src)) return false;
                if (/oaistatic\\.com/i.test(src)) return false;
                const alt = (im.getAttribute('alt') || '').toLowerCase();
                if (alt.includes('user') || alt.includes('profile') || alt.includes('avatar') || alt.includes('uploaded') || alt.includes('tải lên') || alt.includes('logo') || alt.includes('icon')) return false;
                const cs = window.getComputedStyle(im);
                if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') < 0.25) return false;
                // Loại bỏ ảnh loading shimmer/placeholder bị CSS làm mờ blur(...)
                if ((cs.filter || '').toLowerCase().includes('blur')) return false;
                if (im.getAttribute('aria-hidden') === 'true') return false;
                if (im.closest('[aria-hidden="true"], [role="progressbar"], [aria-busy="true"], [class*="placeholder" i], [class*="shimmer" i], [class*="skeleton" i], [data-testid*="placeholder" i], [data-testid*="loading" i]')) return false;
                const boxWrap = im.parentElement && im.parentElement.parentElement ? im.parentElement.parentElement : im.parentElement;
                if (boxWrap && boxWrap.querySelector('[role="progressbar"], [aria-busy="true"], svg.animate-spin')) return false;
                const nw = im.naturalWidth || 0;
                const nh = im.naturalHeight || 0;
                const rect = im.getBoundingClientRect();
                // Tab nền / bị thu nhỏ trên Windows có rect=0x0 -> chỉ loại nếu đang hiển thị quá nhỏ (<60px)
                const sizeOk = (rect.width === 0 && rect.height === 0) || (rect.width >= 60 && rect.height >= 60);
                return Boolean(im.complete && nw >= 256 && nh >= 256 && sizeOk);
            };
        """

        poll_img_js = (
            "(() => {\n"
            + f"const stamp = {json.dumps(img_stamp)};\n"
            + _filter_img_js_fn
            + """
            const turnStates = Array.from(document.querySelectorAll('[data-turn-state], [data-talvt-turn-state]')).map(e => e.getAttribute('data-turn-state') || e.getAttribute('data-talvt-turn-state'));
            const hasIncompleteTurn = turnStates.some(s => s && s !== 'complete');
            const stopBtn = document.querySelector('[data-testid="stop-button"], button[aria-label*="Stop" i], button[aria-label*="Dừng" i], .result-streaming');
            const isStreaming = Boolean(stopBtn || hasIncompleteTurn);

            const allImgs = Array.from(document.querySelectorAll('main img, article img, section img, [data-message-author-role="assistant"] img, [data-turn="assistant"] img'));
            const newImgs = allImgs.filter(isValidGeneratedDomImg);

            if (newImgs.length > 0) {
                try { newImgs[newImgs.length - 1].scrollIntoView({ block: 'center' }); } catch (e) {}
            }

            let latestText = '';
            let isCreatingImgText = false;
            const turns = Array.from(document.querySelectorAll('[data-markdown-text-style="assistant-message"], [data-message-author-role="assistant"], article[data-turn="assistant"], div[data-turn="assistant"]'));
            const newTurns = turns.filter(n => n.getAttribute('data-studio-turn-seen') !== stamp);
            if (newTurns.length > 0) {
                latestText = newTurns.map(n => (n.innerText || '').trim()).join('\\n').trim();
                if (newImgs.length === 0) {
                    const lastTurn = newTurns[newTurns.length - 1];
                    const lastLow = (lastTurn.innerText || '').slice(-400).toLowerCase();
                    const hasImgSpinner = Boolean(lastTurn.querySelector('[role="progressbar"], svg.animate-spin, [data-testid*="image-gen"]'));
                    isCreatingImgText = hasImgSpinner || lastLow.includes('creating image') || lastLow.includes('đang tạo hình ảnh') || lastLow.includes('generating image') || lastLow.includes('getting started');
                }
            }
            let alertText = '';
            try {
                const alertNodes = Array.from(document.querySelectorAll('[role="alert"], .toast-root, [data-testid*="limit"], [data-testid*="rate"], [class*="rate-limit"]'));
                if (alertNodes.length > 0) {
                    alertText = alertNodes.map(a => (a.innerText || '').trim()).filter(Boolean).join(' | ').slice(0, 400);
                }
            } catch (e) {}

            return {
                isStreaming: isStreaming,
                isCreatingImgText: isCreatingImgText,
                newImgCount: newImgs.length,
                latestText: latestText,
                alertText: alertText
            };
        })()
        """
        )

        harvest_img_js = (
            "(async () => {\n"
            + f"const stamp = {json.dumps(img_stamp)};\n"
            + _filter_img_js_fn
            + """
            const blobToDataUrl = (blob) => new Promise((resolve) => {
                const reader = new FileReader();
                reader.onloadend = () => resolve(reader.result || '');
                reader.onerror = () => resolve('');
                reader.readAsDataURL(blob);
            });

            // Tầng 1 (ƯU TIÊN CAO NHẤT): Thu hoạch ảnh gốc từ Backend API (/backend-api/conversation/ -> asset_pointer của assistant/tool -> download_url / estuary)
            try {
                const mUrl = window.location.pathname.match(/\\/c\\/([0-9a-fA-F\\-]{16,})/);
                if (mUrl && mUrl[1]) {
                    const convId = mUrl[1];
                    if (!window.__studioAccessToken) {
                        const sr = await fetch('/api/auth/session', { credentials: 'include' });
                        if (sr.ok) {
                            const sd = await sr.json();
                            if (sd && sd.accessToken) window.__studioAccessToken = sd.accessToken;
                        }
                    }
                    if (window.__studioAccessToken) {
                        const cr = await fetch('/backend-api/conversation/' + convId, {
                            credentials: 'include',
                            headers: { 'Authorization': 'Bearer ' + window.__studioAccessToken, 'Accept': 'application/json' }
                        });
                        if (cr.ok) {
                            const conv = await cr.json();
                            const mapping = conv.mapping || {};
                            let cur = conv.current_node;
                            const seen = new Set();
                            const apiCandidates = [];
                            const pushCand = (ptr, wVal, hVal, directUrl) => {
                                if (!ptr && !directUrl) return;
                                const keyPtr = ptr || directUrl;
                                if (rejectedSrcs.has(keyPtr)) return;
                                apiCandidates.push({
                                    ptr: ptr || '',
                                    url: directUrl || '',
                                    w: wVal || 1024,
                                    h: hVal || 1536
                                });
                            };
                            while (cur && !seen.has(cur) && mapping[cur]) {
                                seen.add(cur);
                                const msg = mapping[cur].message;
                                const role = (msg && msg.author && msg.author.role) ? msg.author.role : '';
                                if (role === 'user') {
                                    // Tuyệt đối không quét ngược qua tin nhắn user để không bao giờ lấy nhầm ảnh tham chiếu
                                    break;
                                }
                                if (msg && msg.status !== 'in_progress' && (role === 'assistant' || role === 'tool')) {
                                    if (msg.content && Array.isArray(msg.content.parts)) {
                                        for (const pt of msg.content.parts) {
                                            if (pt && typeof pt === 'object') {
                                                const ptrDirect = pt.asset_pointer || (pt.image_asset_pointer && pt.image_asset_pointer.asset_pointer) || '';
                                                const imgW = pt.width || (pt.image_asset_pointer && pt.image_asset_pointer.width) || 1024;
                                                const imgH = pt.height || (pt.image_asset_pointer && pt.image_asset_pointer.height) || 1536;
                                                if (ptrDirect || pt.url) {
                                                    pushCand(ptrDirect, imgW, imgH, pt.url || '');
                                                }
                                            }
                                        }
                                    }
                                    if (msg.metadata && Array.isArray(msg.metadata.attachments)) {
                                        for (const att of msg.metadata.attachments) {
                                            if (att && (att.id || att.file_id || att.url)) {
                                                const mime = (att.mimeType || att.mime_type || '').toLowerCase();
                                                if (!mime || mime.includes('image')) {
                                                    pushCand(att.id || att.file_id || '', att.width || 1024, att.height || 1536, att.url || '');
                                                }
                                            }
                                        }
                                    }
                                }
                                cur = mapping[cur].parent;
                            }
                            for (const cand of apiCandidates) {
                                const fileId = (cand.ptr || '').replace('sediment://', '').replace('file-service://', '').trim();
                                let downloadedBlob = null;
                                if (cand.url && !rejectedSrcs.has(cand.url)) {
                                    try {
                                        const uResp = await fetch(cand.url, { credentials: 'include' });
                                        if (uResp.ok) {
                                            const bu = await uResp.blob();
                                            if (bu && bu.size > 4000 && !(bu.type || '').includes('svg')) downloadedBlob = bu;
                                        }
                                    } catch (eU) {}
                                }
                                if (!downloadedBlob && fileId) {
                                    try {
                                        const dlResp = await fetch('/backend-api/files/download/' + encodeURIComponent(fileId) + '?inline=false', {
                                            credentials: 'include',
                                            headers: { 'Authorization': 'Bearer ' + window.__studioAccessToken }
                                        });
                                        if (dlResp.ok) {
                                            const dlJson = await dlResp.json();
                                            const dlUrl = dlJson.download_url || '';
                                            if (dlUrl) {
                                                const imgResp = await fetch(dlUrl);
                                                if (imgResp.ok) {
                                                    const b = await imgResp.blob();
                                                    if (b && b.size > 4000 && !(b.type || '').includes('svg')) downloadedBlob = b;
                                                }
                                            }
                                        }
                                    } catch (eDl) {}
                                }
                                if (!downloadedBlob && fileId) {
                                    // Khớp các thẻ <img> estuary/oaiusercontent có sẵn chữ ký (?sig=...) trong DOM
                                    const signedDom = Array.from(document.querySelectorAll('main img, article img, section img, [data-message-author-role="assistant"] img'))
                                        .map(im => im.currentSrc || im.src || '')
                                        .find(s => s && !rejectedSrcs.has(s) && s.includes(fileId));
                                    if (signedDom) {
                                        try {
                                            const sResp = await fetch(signedDom, { credentials: 'include' });
                                            if (sResp.ok) {
                                                const bs = await sResp.blob();
                                                if (bs && bs.size > 4000 && !(bs.type || '').includes('svg')) downloadedBlob = bs;
                                            }
                                        } catch (eSig) {}
                                    }
                                }
                                if (!downloadedBlob && fileId) {
                                    try {
                                        const estResp = await fetch('/backend-api/estuary/content?id=' + encodeURIComponent(fileId), {
                                            credentials: 'include',
                                            headers: { 'Authorization': 'Bearer ' + window.__studioAccessToken }
                                        });
                                        if (estResp.ok) {
                                            const b2 = await estResp.blob();
                                            if (b2 && b2.size > 4000 && !(b2.type || '').includes('svg')) downloadedBlob = b2;
                                        }
                                    } catch (eEst) {}
                                }
                                if (downloadedBlob) {
                                    const dUrl = await blobToDataUrl(downloadedBlob);
                                    if (dUrl && dUrl.includes('base64,')) {
                                        return { ok: true, b64: dUrl.split('base64,')[1], width: cand.w, height: cand.h, source: 'backend_api', img_src: cand.ptr || cand.url };
                                    }
                                }
                            }
                        }
                    }
                }
            } catch (e) {}

            // Tầng 2 (Fallback DOM): Chỉ nhận <img> đã qua lọc sạch SVG / oaistatic / CSS blur / spinner / userImgSrcs
            const allImgs = Array.from(document.querySelectorAll('main img, article img, section img, [data-message-author-role="assistant"] img, [data-turn="assistant"] img'));
            const newImgs = allImgs.filter(isValidGeneratedDomImg);

            if (newImgs.length > 0) {
                const authImgs = newImgs.filter(im => /estuary\\/content|oaiusercontent\\.com|backend-api\\/files/i.test(im.currentSrc || im.src || ''));
                const targetImg = authImgs.length > 0 ? authImgs[authImgs.length - 1] : newImgs[newImgs.length - 1];
                const src = targetImg.currentSrc || targetImg.src || '';
                const nw = targetImg.naturalWidth || 1024;
                const nh = targetImg.naturalHeight || 1536;
                try {
                    const r = await fetch(src, { credentials: 'include' });
                    if (r.ok) {
                        const b = await r.blob();
                        if (b && b.size > 4000 && !(b.type || '').includes('svg')) {
                            const dUrl = await blobToDataUrl(b);
                            if (dUrl && dUrl.includes('base64,')) {
                                return { ok: true, b64: dUrl.split('base64,')[1], width: nw, height: nh, source: 'dom_fetch', img_src: src };
                            }
                        }
                    }
                } catch (e) {}
                try {
                    const canvas = document.createElement('canvas');
                    canvas.width = nw;
                    canvas.height = nh;
                    const ctx = canvas.getContext('2d');
                    ctx.drawImage(targetImg, 0, 0);
                    const dUrl = canvas.toDataURL('image/png');
                    if (dUrl && dUrl.includes('base64,')) {
                        return { ok: true, b64: dUrl.split('base64,')[1], width: nw, height: nh, source: 'dom_canvas', img_src: src };
                    }
                } catch (e) {}
            }

            return { ok: false };
        })()
        """
        )

        def _reject_bad_harv_src(bad_src: str):
            if not bad_src:
                return
            try:
                _cdp_eval_js(
                    self.ws_url,
                    f"(() => {{ window.__studioRejectedImgSrcs = window.__studioRejectedImgSrcs || []; const s = {json.dumps(bad_src)}; if (!window.__studioRejectedImgSrcs.includes(s)) window.__studioRejectedImgSrcs.push(s); return true; }})()",
                    await_promise=False,
                    timeout=3.0,
                )
            except Exception:
                pass

        last_api_probe_t = 0.0
        while time.time() - start_t < timeout_sec:
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng tiến trình theo yêu cầu người dùng.")

            time.sleep(2.0)
            elapsed = int(time.time() - start_t)
            st = _cdp_eval_js(
                self.ws_url, poll_img_js, await_promise=False, timeout=6.0
            )
            if not isinstance(st, dict):
                continue

            is_streaming = bool(st.get("isStreaming"))
            is_creating_img = bool(st.get("isCreatingImgText"))
            new_img_count = int(st.get("newImgCount") or 0)
            latest_text = str(st.get("latestText") or "").strip()
            alert_text = str(st.get("alertText") or "").strip()

            rl_img = _detect_rate_limit_in_text(alert_text, 500) or (
                _detect_rate_limit_in_text(latest_text, 700)
                if (not is_streaming and not is_creating_img)
                else ""
            )
            if rl_img:
                mark_account_rate_limited(
                    self.acc_id,
                    reason=f"Giới hạn tạo ảnh Thumbnail ({step_label}): {rl_img}",
                    cooldown_sec=ACCOUNT_LIMIT_COOLDOWN_SEC,
                )
                return {
                    "success": False,
                    "rate_limited": True,
                    "acc_id": self.acc_id,
                    "error": f"Tài khoản {self.cfg['label']} bị giới hạn (Limit) tạo ảnh: {rl_img}",
                    "assistant_text": latest_text,
                }

            if progress_cb:
                progress_cb(step_label, elapsed)

            # Chủ động thăm dò Backend API & DOM định kỳ từ giây 16 ngay cả khi tab bị che / is_creating_img còn kẹt
            should_probe_now = (new_img_count > 0 and not is_streaming) or (
                elapsed >= 16 and (time.time() - last_api_probe_t) >= 7.5
            )
            if should_probe_now:
                if new_img_count > 0 and not is_streaming:
                    time.sleep(1.0)
                last_api_probe_t = time.time()
                harv = _cdp_eval_js(
                    self.ws_url, harvest_img_js, await_promise=True, timeout=25.0
                )
                if isinstance(harv, dict) and harv.get("ok") and harv.get("b64"):
                    ok_img, reject_reason = self._validate_harvested_image_b64(
                        harv["b64"], ref_sig=ref_sig
                    )
                    if ok_img:
                        return {
                            "success": True,
                            "b64_data": harv["b64"],
                            "width": int(harv.get("width") or 1024),
                            "height": int(harv.get("height") or 1024),
                            "source": harv.get("source", "dom"),
                            "assistant_text": latest_text,
                        }
                    log_warn(
                        "SCRIPT",
                        f"[CHATGPT IMG] Đã chặn ảnh lỗi/placeholder ({reject_reason}, source={harv.get('source')}) -> Tiếp tục chờ ảnh thật...",
                    )
                    _reject_bad_harv_src(str(harv.get("img_src") or ""))
                    continue

            if (
                not is_streaming
                and not is_creating_img
                and new_img_count == 0
                and elapsed > 18
            ):
                idle_after_stream_ticks += 1
                if idle_after_stream_ticks >= 3:
                    harv = _cdp_eval_js(
                        self.ws_url, harvest_img_js, await_promise=True, timeout=25.0
                    )
                    if isinstance(harv, dict) and harv.get("ok") and harv.get("b64"):
                        ok_img, reject_reason = self._validate_harvested_image_b64(
                            harv["b64"], ref_sig=ref_sig
                        )
                        if ok_img:
                            return {
                                "success": True,
                                "b64_data": harv["b64"],
                                "width": int(harv.get("width") or 1024),
                                "height": int(harv.get("height") or 1024),
                                "source": harv.get("source", "api"),
                                "assistant_text": latest_text,
                            }
                        log_warn(
                            "SCRIPT",
                            f"[CHATGPT IMG] API/DOM trả về ảnh placeholder ({reject_reason}) -> Tiếp tục chờ...",
                        )
                        _reject_bad_harv_src(str(harv.get("img_src") or ""))
                        idle_after_stream_ticks = 0
                        continue
                    if (
                        idle_after_stream_ticks >= 5
                        and latest_text
                        and not retried_text_nudge
                    ):
                        retried_text_nudge = True
                        idle_after_stream_ticks = 0
                        _cdp_eval_js(
                            self.ws_url,
                            """
                            (async () => {
                                const el = document.querySelector('#prompt-textarea, #mobile-composer-prompt, textarea[id*="prompt"], div.ProseMirror[contenteditable="true"], [role="textbox"][contenteditable="true"], main textarea');
                                if (!el) return false;
                                el.focus();
                                const nudge = 'Generate and output the actual image right now using the image generation tool (do not reply with text only).';
                                if (el.tagName === 'TEXTAREA') {
                                    const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
                                    setter.call(el, nudge);
                                    el.dispatchEvent(new Event('input', { bubbles: true }));
                                } else {
                                    const dt = new DataTransfer();
                                    dt.setData('text/plain', nudge);
                                    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
                                }
                                await new Promise(r => setTimeout(r, 150));
                                const btn = document.querySelector('button[data-testid="send-button"], button[data-testid="fruitjuice-send-button"], form button[aria-label*="Send" i], form button[type="submit"]');
                                if (btn && !btn.disabled) btn.click();
                                return true;
                            })()
                            """,
                            await_promise=True,
                            timeout=10.0,
                        )
                        continue
                    if idle_after_stream_ticks >= 9 and latest_text:
                        return {
                            "success": False,
                            "acc_id": self.acc_id,
                            "error": f"ChatGPT trả lời văn bản nhưng chưa xuất ảnh: {latest_text[:150]}",
                            "assistant_text": latest_text,
                        }
            else:
                idle_after_stream_ticks = 0

        return {
            "success": False,
            "acc_id": self.acc_id,
            "timeout": True,
            "error": f"Quá thời gian chờ tạo ảnh ({timeout_sec}s) tại bước {step_label}.",
        }


# ==============================================================================
# MODEL PHẦN 2: BỘ MÁY VIẾT KỊCH BẢN ADAS 5-SKILL & THUMBNAIL (ADAS SCRIPT ENGINE)
# ==============================================================================

import importlib
import json
import os
import re
import shutil
import sys
import threading
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import voice_service as _voice_service_mod

try:
    importlib.reload(_voice_service_mod)
except Exception:
    pass
from .logger_service import log_error
from .script_quality_gate import (
    DECISION_NOT_READY,
    DECISION_PENDING,
    DECISION_READY,
    apply_human_override,
    apply_patch_ledger,
    assemble_stages,
    build_audit_output_contract,
    build_pending_release_record,
    build_reference_block,
    build_runtime_adapter,
    count_script_metrics,
    decide_script_release,
    evaluate_render_gate,
    extract_patch_ledger,
    extract_resized_stage,
    get_script_length_profile,
    inspect_stage_part_lengths,
    normalize_script_text,
    parse_qa_verdict,
    build_script_scan_hints,
    count_repeated_paragraphs,
    drop_restarted_outline,
    plan_part_resize,
    apply_insert_patches,
    plan_shortest_part_expand,
    stage_parts_have_endings,
    plan_stage_resize,
    read_script_release_record,
    recover_stages_from_disk_texts,
    replace_single_part_in_stage,
    run_machine_script_gate,
    script_fingerprint,
    split_script_parts,
    write_script_release_record,
)
from .voice_service import split_japanese_script, strip_leaked_titles_and_metadata
from .gemini_web_client import (
    GEMINI_ACCOUNTS,
    GEMINI_ACCOUNTS_CONFIG,
    GEMINI_LIMIT_COOLDOWN_SEC,
    GEMINI_TAB_OPEN_COOLDOWN_SEC,
    GeminiAccountNotLoggedInError,
    GeminiAccountRateLimitError,
    GeminiChatTabOpenError,
    GeminiWebSession,
    check_all_gemini_accounts_status,
    close_all_gemini_browsers,
    ensure_gemini_debug_browser_open,
    get_earliest_gemini_cooldown_remaining_sec,
    invalidate_gemini_account_login_info,
    is_gemini_account_in_cooldown,
    mark_gemini_account_rate_limited,
    profile_has_saved_gemini_login,
    select_best_available_gemini_account,
    set_gemini_window_visibility,
    sweep_all_gemini_idle_tabs,
)


def normalize_ai_provider(ai_provider: Optional[str]) -> str:
    """Chuẩn hóa mã bộ máy AI về 1 trong 3 giá trị: chatgpt_web | gemini_web | hybrid_gemini_chatgpt."""
    raw = str(ai_provider or "").strip().lower()
    if raw in ("gemini_web", "gemini", "gemini_4_pro", "gemini_pro", "google_gemini"):
        return "gemini_web"
    if raw in ("hybrid_gemini_chatgpt", "hybrid", "gemini_chatgpt", "mixed"):
        return "hybrid_gemini_chatgpt"
    return "chatgpt_web"


def get_image_provider_fallback_order(ai_provider: Optional[str]) -> List[str]:
    """
    Thứ tự ưu tiên nhà cung cấp khi vẽ ảnh Thumbnail 16:9 & Nền xanh 9:16:
    - `gemini_web`: thử Gemini Web trước -> nếu Gemini từ chối/lỗi mới dự phòng sang ChatGPT Web.
    - `hybrid_gemini_chatgpt` / `chatgpt_web`: thử ChatGPT Web trước -> dự phòng sang Gemini Web nếu có nick đăng nhập.
    """
    norm = normalize_ai_provider(ai_provider)
    if norm == "gemini_web":
        return ["gemini_web", "chatgpt_web"]
    return ["chatgpt_web", "gemini_web"]


def _infer_provider_from_acc_id(acc_id: Optional[str], fallback: str = "chatgpt_web") -> str:
    s = str(acc_id or "").strip().lower()
    if s.startswith("gemini_"):
        return "gemini_web"
    if s.startswith("acc_"):
        return "chatgpt_web"
    return "gemini_web" if normalize_ai_provider(fallback) == "gemini_web" else "chatgpt_web"


def is_web_not_logged_in_error(exc: Exception) -> bool:
    return isinstance(exc, (AccountNotLoggedInError, GeminiAccountNotLoggedInError))


def is_web_rate_limit_error(exc: Exception) -> bool:
    return isinstance(exc, (AccountRateLimitError, GeminiAccountRateLimitError))


def is_web_tab_open_error(exc: Exception) -> bool:
    return isinstance(exc, (ChatTabOpenError, GeminiChatTabOpenError))


def get_provider_accounts_list(provider: str) -> List[str]:
    return list(GEMINI_ACCOUNTS) if provider == "gemini_web" else list(CHATGPT_ACCOUNTS)


def get_provider_account_label(provider: str, acc_id: str) -> str:
    if provider == "gemini_web" or str(acc_id or "").startswith("gemini_"):
        return GEMINI_ACCOUNTS_CONFIG.get(acc_id, {}).get("label", acc_id)
    return ACCOUNTS_CONFIG.get(acc_id, {}).get("label", acc_id)


def is_provider_account_saved_logged_in(provider: str, acc_id: str) -> bool:
    if provider == "gemini_web" or str(acc_id or "").startswith("gemini_"):
        return profile_has_saved_gemini_login(acc_id)
    cfg = ACCOUNTS_CONFIG.get(acc_id)
    if not cfg:
        return False
    return _profile_has_saved_chatgpt_login(cfg["profile_dir"], acc_id)


def get_provider_logged_accounts(
    provider: str, force_refresh: bool = False
) -> Tuple[List[str], Dict[str, Any]]:
    if provider == "gemini_web":
        st_all = check_all_gemini_accounts_status(force_refresh=force_refresh).get("accounts", {})
        logged = [
            aid
            for aid in GEMINI_ACCOUNTS
            if st_all.get(aid, {}).get("logged_in")
            or st_all.get(aid, {}).get("saved_logged_in")
            or profile_has_saved_gemini_login(aid)
        ]
        return logged, st_all
    saved_logged_accs = ensure_all_saved_chatgpt_accounts_open(
        run_hidden=False, open_browsers_now=False
    )
    st_all = check_all_web_accounts_status(force_refresh=force_refresh).get("accounts", {})
    logged = [
        aid
        for aid in CHATGPT_ACCOUNTS
        if st_all.get(aid, {}).get("logged_in")
        or st_all.get(aid, {}).get("saved_logged_in")
        or aid in saved_logged_accs
    ]
    return logged, st_all


def mark_provider_account_rate_limited(
    provider: str,
    acc_id: str,
    reason: str = "",
    cooldown_sec: int = ACCOUNT_LIMIT_COOLDOWN_SEC,
) -> float:
    if provider == "gemini_web" or str(acc_id or "").startswith("gemini_"):
        return mark_gemini_account_rate_limited(acc_id, reason=reason, cooldown_sec=cooldown_sec)
    return mark_account_rate_limited(acc_id, reason=reason, cooldown_sec=cooldown_sec)


def invalidate_provider_account_login(provider: str, acc_id: str) -> None:
    if provider == "gemini_web" or str(acc_id or "").startswith("gemini_"):
        invalidate_gemini_account_login_info(acc_id)
        return
    _invalidate_account_login_state(acc_id)


def is_provider_account_in_cooldown(provider: str, acc_id: str) -> Tuple[bool, int, str]:
    if provider == "gemini_web" or str(acc_id or "").startswith("gemini_"):
        return is_gemini_account_in_cooldown(acc_id)
    return is_account_in_cooldown(acc_id)


def get_earliest_provider_cooldown_remaining_sec(
    provider: str, candidate_accs: Optional[List[str]] = None
) -> int:
    if provider == "gemini_web":
        return get_earliest_gemini_cooldown_remaining_sec(candidate_accs)
    return get_earliest_cooldown_remaining_sec(candidate_accs)


def create_web_ai_session(
    provider: str,
    project_id: str,
    acc_id: Optional[str] = None,
    exclude_accs: Optional[set] = None,
    prefer_plus: bool = False,
):
    """Factory tạo phiên trình duyệt AI (`GeminiWebSession` hoặc `ChatGPTWebSession`) có cùng interface."""
    eff_prov = "gemini_web" if provider == "gemini_web" else "chatgpt_web"
    # Lọc acc_id cho khớp hãng (tránh truyền acc_1 vào Gemini hoặc gemini_1 vào ChatGPT)
    clean_acc = acc_id
    if eff_prov == "gemini_web" and clean_acc and clean_acc not in GEMINI_ACCOUNTS_CONFIG:
        clean_acc = None
    elif eff_prov == "chatgpt_web" and clean_acc and clean_acc not in ACCOUNTS_CONFIG:
        clean_acc = None
    if eff_prov == "gemini_web":
        return GeminiWebSession(
            project_id=project_id,
            acc_id=clean_acc,
            exclude_accs=exclude_accs,
            prefer_plus=prefer_plus,
        )
    return ChatGPTWebSession(
        project_id=project_id,
        acc_id=clean_acc,
        exclude_accs=exclude_accs,
        prefer_plus=prefer_plus,
    )

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


# ==============================================================================
# 1. BỘ ĐẾM KÝ TỰ CHUẨN PADRE MX V3.0 (70.000 - 80.000 CHARS • 7 PARTS >= 8.500)
# ==============================================================================
_STANDALONE_PART_HEADING_LINE_RE = re.compile(
    r"^\s*\[\s*PART\s*([1-7])\s*\]\s*$", re.IGNORECASE | re.MULTILINE
)


def pure_char_count(text: str) -> int:
    """
    Bộ đếm ký tự chuẩn:
    - Đối với kịch bản Tây Ban Nha Mexico (PADRE MX V3.0 — es-MX): Chuẩn hóa LF, loại bỏ các dòng tiêu đề độc lập
      `[PART 1]`..`[PART 7]` (cùng ký tự xuống dòng của chúng) và đếm tổng số ký tự Unicode của phần thân kịch bản
      (khớp 100% với `verify_full_script.py` và `pmx_v3_pipeline.py`: 70.000–80.000 chars).
    - Đối với kịch bản tiếng Nhật cũ (nếu có chữ CJK): Chuẩn hóa NFC và đếm ký tự Unicode L+N.
    """
    if not text:
        return 0
    norm = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    if any("\u3040" <= ch <= "\u9fff" for ch in norm):
        return sum(1 for ch in norm if unicodedata.category(ch)[0] in {"L", "N"})
    body = re.sub(r"(?m)^\s*\[\s*PART\s*[1-7]\s*\]\s*\n?", "", norm).strip()
    return len(body)


def ensure_part_headings_for_stage(text: str, part_letter: str) -> str:
    """
    Đảm bảo văn bản từng Stage của PADRE MX V3.0 luôn có đủ nhãn `[PART N]` độc lập:
    - Stage A (`part_a.txt`): `[PART 1]` và `[PART 2]`
    - Stage B (`part_b.txt`): `[PART 3]`, `[PART 4]`, `[PART 5]`
    - Stage C (`part_c.txt`): `[PART 6]` và `[PART 7]`
    """
    if not text or any("\u3040" <= ch <= "\u9fff" for ch in text):
        return (text or "").strip()
    norm = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    # Chuẩn hóa các dạng viết lệch như `### [PART 1]`, `**PART 1**`, `PART 1:` về đúng `[PART 1]`
    norm = re.sub(
        r"(?m)^[#*>\-\s`]*\[?\s*PART\s*([1-7])\s*\]?[*`\s:：\-—]*$",
        r"[PART \1]",
        norm,
        flags=re.IGNORECASE,
    )
    stage_map = {
        "A": [1, 2],
        "B": [3, 4, 5],
        "C": [6, 7],
    }
    expected_nums = stage_map.get((part_letter or "A").upper(), [1, 2])
    present_nums = [
        int(m.group(1)) for m in re.finditer(r"(?m)^\[PART\s*([1-7])\]$", norm)
    ]
    if present_nums == expected_nums:
        return norm

    # Nếu thiếu hoặc thừa nhãn [PART N], xóa nhãn cũ trong stage này và chia đều theo đoạn văn tự nhiên
    body_only = re.sub(r"(?m)^\s*\[PART\s*[1-7]\]\s*\n?", "", norm).strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body_only) if p.strip()]
    if not paragraphs:
        return norm

    k = len(expected_nums)
    if len(paragraphs) < k:
        lines = [ln.strip() for ln in body_only.splitlines() if ln.strip()]
        paragraphs = lines if len(lines) >= k else [body_only]

    total_len = sum(len(p) for p in paragraphs)
    target_per_part = total_len / float(k)
    grouped: List[List[str]] = [[] for _ in range(k)]
    curr_bucket = 0
    curr_len = 0
    for idx_p, para in enumerate(paragraphs):
        remaining_paras = len(paragraphs) - idx_p
        remaining_buckets = k - 1 - curr_bucket
        if (
            curr_bucket < k - 1
            and curr_len >= target_per_part * 0.88
            and remaining_paras > remaining_buckets
        ):
            curr_bucket += 1
            curr_len = 0
        grouped[curr_bucket].append(para)
        curr_len += len(para)

    rebuilt: List[str] = []
    for p_num, bucket in zip(expected_nums, grouped):
        rebuilt.append(f"[PART {p_num}]")
        if bucket:
            rebuilt.append("\n\n".join(bucket))
    return "\n\n".join(rebuilt).strip()


# Model viết kịch bản Padre trên Gemini: "medium" = Neon, "writer" = Hydrogen (đều ở cấp độ Trung bình).
# Đã thử "writer" với MXC_306 ngày 01/12/2026: viết thiếu chữ ở cả 3 Stage, chấm độc lập khoảng 89 -> giữ Neon.
PADRE_WRITER_EFFORT = "medium"


def script_writer_effort(channel_key: str) -> str:
    """Mức dùng khi VIẾT văn bản kịch bản (dàn ý và QA luôn dùng `medium`). ChatGPT hiểu `writer` như `medium`."""
    return PADRE_WRITER_EFFORT if str(channel_key or "") == "padre_mx" else "medium"


# ==============================================================================
# 2. MẪU PROMPT STEP 1/2 CHUẨN PADRE MX V4.0 (5 IDEAS • ORIGINALITY SIGNATURE • 80/20 + 9:16 GREEN THUMB)
# ==============================================================================
DEFAULT_STEP2_PROMPT_TEMPLATE = """CHẠY NGAY STEP 1 — PADRE MX V4.0 TITLE REWRITER, ORIGINALITY SIGNATURE & THUMBNAIL COPY PLAN — MÃ {{MÃ_ID}}

MỤC TIÊU: Bạn là Chuyên gia Biên kịch & Tối ưu CTR YouTube cho kênh **PADRE MX V4.0 (Mexican Spanish Elderly Father Family Betrayal / Earned Legal & Financial Justice — `es-MX`)**. Từ dữ liệu ý tưởng đầu vào dưới đây, hãy phân tích DNA, đối chiếu chống trùng lặp với lịch sử dự án nội bộ (`PADRE_MX_PROJECT_MEMORY_V4.json`), tạo đúng **5 IDEAS (5 ứng viên tiêu đề tiếng Tây Ban Nha Mexico `es-MX` <= 100 ký tự)** kèm `ORIGINALITY_SIGNATURE` 5 trường, chấm điểm từng tiêu đề trên thang 100, khóa 1 tiêu đề xuất sắc nhất (`CURRENT_FINAL_TITLE` / `LOCKED_TITLE`), và thiết kế phương án chữ cho **2 Ảnh Thumbnail (`THUMBNAIL.png` bố cục 80/20 16:9 + `THUMBNAIL-NENXANH.png` khổ dọc 9:16 nhân vật tách nền xanh `#00FF00` không chữ)**.

ĐỊNH VỊ KÊNH: {{ĐỊNH_VỊ_BATCH}}

========== ĐẦU VÀO DUY NHẤT: {{MÃ_ID}} ==========
01. Mức ưu tiên: {{ƯU_TIÊN}}
02. Trạng thái hiện tại: CHƯA_CHẠY_STEP1
03. Đánh giá năng lực viết dài 7 Part (70.000–80.000 ký tự): {{LONGFORM_CAPACITY_STEP1}}
04. Tiêu đề mẫu / Ý tưởng nháp (Tham khảo DNA, chưa khóa): {{TIÊU_ĐỀ_NHẬT_NHÁP_CHƯA_KHÓA}}
05. Dịch ý / Tóm tắt tiếng Việt: {{DỊCH_Ý_TIÊU_ĐỀ_VI}}
06. Quan hệ nhân vật (Ngôi thứ nhất `yo` — Người cha/ông lớn tuổi Mexico 60–82 tuổi): {{QUAN_HỆ_NHÂN_VẬT}}
07. Trụ cột cảm xúc & công lý pháp lý: {{NHÓM_CHỦ_ĐỀ}}
08. Bối cảnh & Sự kiện mở đầu tại Mexico: {{BỐI_CẢNH_SỰ_KIỆN}}
09. Xung đột / Sự phản bội gia đình mở đầu: {{XUNG_ĐỘT_MỞ_ĐẦU}}
10. PREMISE GỐC: {{PREMISE_GỐC_STEP1}}
11. Câu hỏi giữ chân khán giả (Curiosity Gap): {{CÂU_HỎI_CẦN_TRẢ_LỜI}}
12. Vật chứng pháp lý / Tài chính Mexico bắt buộc gieo & thu hồi: {{VẬT_CHỨNG_GIEO_TRƯỚC}}
13. Lớp tiết lộ 1 (Phát hiện mâu thuẫn / âm mưu): {{REVEAL_LỚP_MỘT_ĐỀ_XUẤT}}
14. Lớp tiết lộ 2 (Đòn chuẩn bị pháp lý âm thầm với Notario / Escritura / Fideicomiso): {{REVEAL_LỚP_HAI_ĐỀ_XUẤT}}
15. Lớp tiết lộ 3 (Đảo ngược thế cờ công khai & hậu quả): {{REVEAL_LỚP_BA_ĐỀ_XUẤT}}
16. Phần thưởng cảm xúc & công lý (Earned Payoff): {{PAYOFF_CẢM_XÚC_DỰ_KIẾN}}
17. Cơ chế cốt truyện (Story Mechanism): {{CƠ_CHẾ_STORY_STEP1}}
18. Từ khóa SEO Tây Ban Nha Mexico (`es-MX`): {{TỪ_KHÓA_NHẬT_GỢI_Ý_CHƯA_XÁC_MINH_VOLUME}}
19. Căn cứ triển khai 7 Part (70k–80k ký tự): {{LÝ_DO_CÓ_THỂ_VIẾT_DÀI_HOẶC_RỦI_RO}}
20. Lưu ý pháp lý & văn hóa Mexico (`notario público`, `escritura pública`, `usufructo vitalicio`, `MXN`): {{LƯU_Ý_LOGIC_PHÁP_LÝ_Y_TẾ}}
21. Quy tắc chống sao chép V4.0: Giữ ~60% công thức cảm xúc/click DNA, biến đổi sáng tạo >=40% nhân vật, bối cảnh, vật chứng và cơ chế pháp lý; không trùng lặp `originality_signature` với các dự án đã làm trên máy.
22. Gợi ý bố cục Thumbnail 80/20 + Nền xanh 9:16: {{GÓC_THUMBNAIL_ĐỀ_XUẤT}}
23. Nguồn tham chiếu: {{RESEARCH_SOURCE}}

========== THAM CHIẾU BENCHMARK KÊNH PADRE MX ==========
{{THAM_CHIẾU_MOTIF_BATCH}}

========== LỊCH SỬ TRÍ NHỚ DỰ ÁN NỘI BỘ V4.0 (CHỐNG TRÙNG LẶP CỐT TRUYỆN & TIÊU ĐỀ) ==========
{{LỊCH_SỬ_TRÍ_NHỚ_DỰ_ÁN_V4}}

========== QUY TRÌNH BẮT BUỘC CỦA STEP 1 (`padre-mx-title-rewriter` V4.0.0) ==========

A. PHÂN TÍCH DNA, CHẤM PREMISE (/100 ĐIỂM) & CHỮ KÝ ĐỘC BẢN (`ORIGINALITY_SIGNATURE` V4.0)
- Nhân vật chính BẮT BUỘC là người cha / người ông lớn tuổi người Mexico (60–82 tuổi), kể chuyện ngôi thứ nhất (`yo`), điềm tĩnh, từng trải, tự trọng cao.
- Chuỗi nhân quả 4 nhịp: Sự phản bội/coi thường của con cái/con dâu/con rể -> Chi tiết/câu nói tàn nhẫn cụ thể -> Quyền lực/tài sản/vật chứng pháp lý bị đánh giá thấp -> Đòn phản công pháp lý hợp pháp, đanh thép, không bạo lực.
- Xuất điểm Premise /100, bản `PREMISE_FINAL` + `CONFLICT_FINAL`, và khối `ORIGINALITY_SIGNATURE` gồm đúng 5 trường:
  + `CENTRAL_INJUSTICE`: <Bất công cốt lõi gây phẫn nộ>
  + `LEVERAGE`: <Đòn bẩy/tài sản người cha thực sự nắm giữ>
  + `EVIDENCE_MECHANISM`: <Cơ chế vật chứng pháp lý/công chứng Mexico>
  + `ANTAGONIST_COST`: <Cái giá cụ thể kẻ phản bội phải trả>
  + `EARNED_PAYOFF`: <Phần thưởng công lý & sự bình yên xứng đáng của người cha>

B. KIỂM ĐỊNH NĂNG LỰC 7 PART DÀI KỲ (70.000–80.000 KÝ TỰ)
- Kịch bản mục tiêu ở STEP 3: Tổng **70.000–80.000 ký tự** chia làm 7 phần `[PART 1]`..`[PART 7]` (mỗi Part >= 8.500 ký tự; viết qua 3 chặng Stage A = 20k–24k, Stage B = 30k–35k, Stage C = 20k–25k).
- Xuất `LONGFORM_CAPACITY: PASS` kèm tóm tắt 7 bước tiến triển nhân-quả.

C. 5 IDEAS — BẢNG 5 TIÊU ĐỀ TIẾNG TÂY BAN NHA MEXICO (`es-MX`, <= 100 KÝ TỰ)
- Tạo chính xác **5 ứng viên tiêu đề (`Candidate 1` .. `Candidate 5`)** hoàn toàn bằng tiếng Tây Ban Nha Mexico (`es-MX`), ngôi thứ nhất (`yo` / `mi` / `me`), độ dài **65–100 ký tự Unicode** (TUYỆT ĐỐI <= 100 ký tự) và khác biệt rõ rệt với danh sách dự án đã làm.
- Không viết IN HOA toàn bộ tiêu đề (chỉ viết hoa chữ cái đầu câu và tên riêng).
- Với mỗi ứng viên, xuất:
  1. Tiêu đề tiếng Tây Ban Nha (`es-MX`) + số ký tự chính xác.
  2. Bản dịch nghĩa tiếng Việt.
  3. Điểm số `/100` (Emotional Wound `/25`, Curiosity Gap `/25`, Concrete Specificity `/20`, Natural Mexican Spanish `/15`, Length & Mobile Readability `/15`).

D. KHÓA TIÊU ĐỀ CHÍNH THỨC (`CURRENT_FINAL_TITLE` / `LOCKED_TITLE`)
- Chọn ứng viên điểm cao nhất (>= 88/100, <= 100 ký tự) và xuất chính xác khối:
  `CURRENT_FINAL_TITLE: <tiêu đề tiếng Tây Ban Nha thắng cuộc>`
  `LOCKED_TITLE: <tiêu đề tiếng Tây Ban Nha thắng cuộc>`
  `LOCKED_TITLE_CHAR_LEN: <số ký tự>`
  `VIETNAMESE_TRANSLATION: <bản dịch tiếng Việt>`
  `LOCKED_TITLE_PROMISE: <lời hứa cốt truyện với khán giả>`
  `TITLE_LOCKED: YES`

E. THIẾT KẾ CẶP ẢNH THUMBNAIL (`THUMBNAIL.png` 80/20 16:9 + `THUMBNAIL-NENXANH.png` 9:16 NỀN XANH)
- Bố cục chuẩn kênh Mexico Ông Già:
  + **Vùng Trái (~78–80% chiều ngang của `THUMBNAIL.png`)**: Nền trắng/sáng sạch sẽ, chứa **4–5 dòng chữ IN HOA tiếng Tây Ban Nha** siêu đậm (kết hợp màu Đen `#111111`, Xanh Cyan `#00AEEF`, Cam `#F7941D`) + **Thanh Banner Đỏ (`#E31E24`) ở đáy** chứa 1–2 dòng chữ Vàng/Cam chốt hạ cảm xúc.
  + **Vùng Phải (~20–22% chiều ngang — BẮT BUỘC ĐA DẠNG HÓA NHÂN VẬT & TRANG PHỤC NGẪU NHIÊN CHO TỪNG VIDEO)**: Ảnh chân dung bán thân (ngực lên đầu) của một người cha già Mexico hoàn toàn khác biệt ở mỗi câu chuyện (xoay vòng ngẫu nhiên khuôn mặt gầy góc cạnh / tròn phúc hậu / vuông chữ điền / mảnh khảnh; mặt cạo nhẵn không râu / râu quai nón bạc trắng / râu cằm candado / hói đỉnh đầu / đội mũ phớt Texana hoặc mũ nồi boina; đeo kính gọng vàng / kính gọng sừng / không đeo kính; mặc áo len cardigan cài cúc / áo gile phao xanh navy / vest xám lịch lãm / áo khoác da lộn camel / áo khoác bò xanh đậm / áo len cổ tim đỏ rượu vang / áo jorongo thổ cẩm / guayabera trắng — tuyệt đối không lặp lại mãi 1 ông già có ria mép mặc áo kẻ caro!).
  + **Ảnh thứ 2 (`THUMBNAIL-NENXANH.png` — Khổ dọc 9:16 `1080x1920`)**: Tạo bằng ChatGPT lấy nhân vật bên phải của `THUMBNAIL.png` làm tham chiếu mặt & trang phục, vẽ đầy đủ nhân vật (đầu, tóc, 2 tai, cổ, trọn vẹn 2 vai) trên nền xanh lá thuần `#00FF00` (`RGB(0, 255, 0)`) hoàn toàn không chữ để ghép vào góc dưới bên trái Video!
- Xuất rõ:
  + `THUMBNAIL_MAIN_LINES_ES`: 4–5 dòng chữ IN HOA ngắn gọn (2–4 từ/dòng) cho nền trắng bên trái.
  + `THUMBNAIL_BANNER_LINES_ES`: 1–2 dòng chữ IN HOA ngắn gọn cho thanh banner đỏ bên dưới.
  + `PROTAGONIST_VISUAL_BRIEF`: Mô tả chi tiết ngoại hình độc bản, kiểu tóc/râu, kính mắt, trang phục khác biệt của người cha Mexico trong tập này để vẽ đồng bộ 2 ảnh.

F. `STEP3_HANDOFF` (BÀN GIAO SANG STEP 2 OUTLINE 7 PART & STORY BLUEPRINT V4.0)
- Tóm tắt đầy đủ hồ sơ nhân vật, tên tuổi, số tiền MXN, tài sản, giấy tờ công chứng (`Notaría Pública`, `Escritura`, `Usufructo`) và `ORIGINALITY_SIGNATURE` để chuyển sang lập Dàn Ý 7 Phần (`[PART 1]`..`[PART 7]` — `STORY_BLUEPRINT_V4`). Không viết kịch bản và tuyệt đối không gọi công cụ tạo/vẽ ảnh thật ở bước này (chỉ xuất văn bản)."""

DEFAULT_MOTIF_REFERENCES = (
    "- Ref #01: Mi hijo me gritó que era un viejo inútil en su fiesta, sin saber que la casa seguía a mi nombre.\n"
    "- Ref #02: Mis hijos me dejaron en la calle tras enviudar, pero olvidaron quién era el dueño del rancho.\n"
    "- Ref #03: Mi nuera tiró mis herramientas al patio, hasta que el notario leyó la cláusula que firmé.\n"
    "- Ref #04: Me quitaron mi tarjeta de pensión y me mandaron al cuarto del fondo, pero guardé el contrato original."
)

DEFAULT_BATCH_POSITIONING = (
    "Kênh YouTube Mexican Spanish Elderly Father Drama — PADRE MX V4.0 (85–110 phút, 70.000–80.000 ký tự, 7 Parts). "
    "Khán giả mục tiêu: Khán giả nói tiếng Tây Ban Nha (Mexico / Mỹ Latinh / US Hispanic) yêu thích câu chuyện người cha già "
    "bị con cái/con dâu/con rể coi thường, âm thầm dùng trí tuệ và công lý pháp lý Mexico để giành lại phẩm giá."
)


# ==============================================================================
# 3. TRÌNH PHÂN TÍCH ĐẦU VÀO THÔNG MINH (HỖ TRỢ TIẾNG TÂY BAN NHA ES-MX, VIỆT & NHẬT)
# ==============================================================================
# Nhận diện dòng mở đầu của bộ tiêu đề 2 cột (Mã \t Tiêu đề) hoặc cố định:
# VD: "Mexico-Ong-Gia-001	Mi yerno me pidió ciento veinte mil euros..." hoặc "P01 — Mi hijo me echó..."
FIXED_PACK_HEADER_RE = re.compile(
    r"^(?:(?:#|\*|\-|\•)\s*)?(?P<code_id>(?:[A-Za-z0-9]+[-_][A-Za-z0-9_\-]+|(?:P|PMX|MX|ID|IDEA_?|M|T)\s*\d{1,5}))(?:\t+|\s*[|—–:：]\s*|\s{2,})(?P<ja_title>.{8,})$",
    re.IGNORECASE,
)

# Nhận diện dòng tiêu đề đánh số thứ tự (không phải dòng thuộc tính 01..23 của Step 2)
NUMBERED_JA_TITLE_RE = re.compile(
    r"^(?:(?:#|\*|\-|\•)\s*)?(?P<num>\d{1,3})[\.\)\-—–]\s*(?P<ja_title>.{15,})$"
)

# Nhận diện các dòng thuộc tính (TUYỆT ĐỐI KHÔNG BAO GIỜ TÁCH THÀNH TIÊU ĐỀ MỚI)
FIELD_LINE_PREFIX_RE = re.compile(
    r"^(?:(?:\d{1,2}[\.\)\-:]|\-|•|\*)\s*)?"
    r"(?:vi|vn|es|mx|dịch\s*ý(?:\s*tiếng\s*việt)?|tóm\s*tắt|premise(?:\s*gốc)?|nội\s*dung"
    r"|keyword|keywords|từ\s*khóa(?:\s*nhật|\s*mexico|\s*es)?"
    r"|evidence|proof(?:\s*object)?|vật\s*chứng|bằng\s*chứng"
    r"|reveal|reveals|ba\s*lớp\s*tiết\s*lộ|3\s*lớp\s*tiết\s*lộ|lớp\s*tiết\s*lộ(?:\s*thứ\s*(?:nhất|hai|ba))?|tiết\s*lộ"
    r"|capacity|longform(?:_capacity(?:_step1)?|\s*step\s*1)?|đánh\s*giá\s*năng\s*lực\s*viết\s*dài"
    r"|quan\s*hệ(?:\s*nhân\s*vật)?|nhân\s*vật|relation|relationship"
    r"|trụ\s*cột(?:\s*cảm\s*xúc)?|nhóm\s*chủ\s*đề|chủ\s*đề|pillar"
    r"|không\s*gian(?:\s*và\s*sự\s*kiện\s*mở)?|bối\s*cảnh|setting"
    r"|xung\s*đột(?:\s*trọng\s*tâm|\s*mở\s*đầu)?|conflict"
    r"|câu\s*hỏi(?:\s*khán\s*giả\s*cần\s*đáp\s*án|\s*cần\s*trả\s*lời)?"
    r"|payoff|hệ\s*quả"
    r"|mức\s*ưu\s*tiên|ưu\s*tiên|priority"
    r"|trạng\s*thái(?:\s*quản\s*lý)?|status"
    r"|mã\s*cơ\s*chế|cơ\s*chế|mechanism"
    r"|căn\s*cứ(?:\s*khả\s*năng)?|lưu\s*ý(?:\s*tính\s*khả\s*tín)?|quy\s*tắc(?:\s*kiểm\s*soát)?"
    r"|góc\s*thumbnail|nguồn\s*gốc(?:\s*ý\s*tưởng)?|research_source)\s*[:：]",
    re.IGNORECASE,
)

TITLE_LABEL_START_RE = re.compile(
    r"^(?:(?:\d+[\.\)\-:]|\-|•|\*|#+\s*)\s*)?(?:tiêu\s*đề(?:\s*nhật|\s*mexico|\s*tây\s*ban\s*nha)?(?:\s*nháp)?|04\.\s*tiêu\s*đề|title|titulo|título)\s*[:：]",
    re.IGNORECASE,
)

ID_LABEL_START_RE = re.compile(
    r"^(?:(?:\d+[\.\)\-:]|\-|•|\*|#+\s*)\s*)?(?:chạy\s*ngay\s*step\s*[12].*mã|đầu\s*vào\s*duy\s*nhất\s*[:：]|mã(?:\s*id)?\s*[:：]|id\s*[:：]|ý\s*tưởng\s*[:：]|idea\s*[:：])",
    re.IGNORECASE,
)


def clean_single_title_line(raw_line: str) -> str:
    """
    Làm sạch 1 dòng tiêu đề:
    - Tự động BỎ QUA mọi Mã dự án (Code/ID), cột Tab đầu dòng hoặc số thứ tự ở đầu dòng
      (VD: 'Mexico-Ong-Gia-001\\tMi yerno...', 'P01 — Mi hijo...', '1. Mi hijo...', '[01] Mi hijo...').
    - Chỉ giữ lại đúng nội dung câu tiêu đề trên dòng đó.
    """
    s = (raw_line or "").strip()
    if not s or re.match(r"^[-=*#]{3,}$", s):
        return ""
    if FIELD_LINE_PREFIX_RE.match(s):
        return ""

    # 1. Nếu dòng có ký tự Tab (copy từ Excel/Sheet nhiều cột: Mã \t Tiêu đề hoặc STT \t Mã \t Tiêu đề)
    if "\t" in s:
        cols = [c.strip() for c in s.split("\t") if c.strip()]
        if len(cols) >= 2:
            # Chọn cột văn bản dài nhất hoặc cột cuối cùng làm tiêu đề, bỏ qua cột Mã ở đầu
            best_col = cols[-1]
            for c in reversed(cols):
                if len(c) >= 12 and not re.match(r"^[A-Za-z0-9_\-]+$", c):
                    best_col = c
                    break
            s = best_col

    # 2. Nếu dòng có nhãn Tiêu đề: / Title: / LOCKED_TITLE:
    if TITLE_LABEL_START_RE.match(s):
        s = TITLE_LABEL_START_RE.sub("", s).strip()

    # 3. Nếu dòng bắt đầu bằng Mã cố định (VD: Mexico-Ong-Gia-001 — ..., P01: ..., IDEA_01 - ...)
    m_fixed = FIXED_PACK_HEADER_RE.match(s)
    if m_fixed:
        s = m_fixed.group("ja_title").strip()

    # 4. Bỏ số thứ tự hoặc mã ngắn ở đầu dòng (VD: "1. ", "01) ", "#1 - ", "[01] ", "P01 - ")
    s = re.sub(
        r"^(?:(?:#|\*|\-|\•)\s*)?(?:\[\s*[A-Za-z0-9_\-]+\s*\]|(?:[A-Za-z]+[-_])?[A-Za-z]*\d{1,5}|(?:\d{1,4}))\s*(?:[\.\)\-—–:：|]+\s+|\s{2,})",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip()
    s = re.sub(r"^(?:\d+[\.\)\-:]|\-|•|\*)\s*", "", s).strip()
    return s.strip("`\"' ")


def _is_new_idea_block_header(ln: str) -> bool:
    """Kiểm tra xem dòng `ln` có phải là dòng mở đầu của một bộ tiêu đề mới hay không."""
    s = (ln or "").strip()
    if not s:
        return False
    if FIELD_LINE_PREFIX_RE.match(s):
        return False
    if FIXED_PACK_HEADER_RE.match(s):
        return True
    if TITLE_LABEL_START_RE.match(s) or ID_LABEL_START_RE.match(s):
        return True
    m_num = NUMBERED_JA_TITLE_RE.match(s)
    if m_num:
        return True
    return False


def split_raw_text_into_idea_blocks(raw_text: str) -> List[str]:
    """
    Tự động nhận diện và tách văn bản khi người dùng dán danh sách tiêu đề:
    - Mặc định: MỖI DÒNG 1 TIÊU ĐỀ (tự động bỏ qua mọi Mã ở đầu dòng).
    - Nếu người dùng dán khối có dòng thuộc tính phụ (VI:, Keyword:, Evidence:...) thì gom các dòng thuộc tính đó vào tiêu đề phía trên.
    """
    text = (raw_text or "").strip()
    if not text:
        return []

    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return []

    has_any_field_lines = any(bool(FIELD_LINE_PREFIX_RE.match(ln)) for ln in raw_lines)

    # TRƯỜNG HỢP CHUẨN (MỖI TIÊU ĐỀ 1 DÒNG — BỎ QUA MÃ ĐẦU DÒNG):
    if not has_any_field_lines:
        plain_blocks: List[str] = []
        for ln in raw_lines:
            if ID_LABEL_START_RE.match(ln) and len(ln) < 25:
                continue
            cleaned = clean_single_title_line(ln)
            if len(cleaned) >= 4:
                plain_blocks.append(cleaned)
        if plain_blocks:
            return plain_blocks
        return [clean_single_title_line(text) or text]

    # TRƯỜNG HỢP DÁN KHỐI CÓ THUỘC TÍNH PHỤ (VI:, Keyword:, Evidence:...):
    blocks: List[List[str]] = []
    current_block: List[str] = []
    current_has_header_or_content = False
    sep_re = re.compile(r"^[-=*]{3,}$")

    for ln in raw_lines:
        if sep_re.match(ln):
            if current_block:
                blocks.append(current_block)
                current_block = []
                current_has_header_or_content = False
            continue

        is_field = bool(FIELD_LINE_PREFIX_RE.match(ln))
        is_id_label = bool(ID_LABEL_START_RE.match(ln))
        if is_id_label and not is_field:
            # Bỏ qua dòng Mã ID riêng lẻ
            continue

        if not is_field:
            cleaned_title = clean_single_title_line(ln)
            if cleaned_title:
                if current_has_header_or_content:
                    blocks.append(current_block)
                    current_block = [cleaned_title]
                else:
                    current_block.append(cleaned_title)
                current_has_header_or_content = True
            continue

        current_block.append(ln)
        current_has_header_or_content = True

    if current_block:
        blocks.append(current_block)

    result_blocks = ["\n".join(b).strip() for b in blocks if b]
    return result_blocks if result_blocks else [text]


def _infer_relationship_from_text(
    vi_text: str, keyword_text: str, draft_title: str
) -> str:
    """Tự động nhận diện mối quan hệ nhân vật chính xác từ VI / Keyword / Tiêu đề Tây Ban Nha hoặc Nhật."""
    combined = f"{vi_text} {keyword_text} {draft_title}".lower()
    mapping = [
        (
            ("nuera", "con dâu", "nàng dâu", "mẹ chồng"),
            "Người cha già Mexico (Don) — Con trai & Con dâu tham lam",
        ),
        (
            ("yerno", "con rể", "hija", "con gái"),
            "Người cha già Mexico (Don) — Con gái & Con rể thực dụng",
        ),
        (
            ("hijos", "mis hijos", "các con", "ba người con", "herencia", "thừa kế"),
            "Người cha già Mexico (Don) và các con tranh giành tài sản",
        ),
        (
            ("nietos", "nieto", "nieta", "cháu nội", "cháu ngoại"),
            "Người ông/cha già Mexico và con cháu trong gia đình",
        ),
        (
            ("hermano", "cuñado", "anh em", "chú bác"),
            "Người cha già Mexico — Con cái & Họ hàng",
        ),
        (
            ("rancho", "hacienda", "taller", "empresa", "nhà xưởng", "trang trại"),
            "Người cha già chủ trang trại/xưởng Mexico và các con",
        ),
    ]
    for keys, label in mapping:
        if any(k in combined for k in keys):
            return label
    return "Người cha già Mexico (65–78 tuổi, ngôi kể 'yo') và con cái trong gia đình"


def _detect_channel_key_and_strip_tag(
    raw_text: str, explicit_channel_key: Optional[str] = None
) -> Tuple[str, str]:
    """
    Nhận diện `channel_key` (`padre_mx`, `homeless`, hoặc `mafia`) từ tiền tố dòng `[HL]`, `[HOMELESS]`, `[MF]`, `[MAFIA]`, `[MX]`, `[MXC]`, `[PADRE]`
    hoặc từ `explicit_channel_key` / Key đang kích hoạt trong `LicenseManager`.
    Trả về `(channel_key, cleaned_text)`.
    """
    text = (raw_text or "").strip()
    m_tag = re.match(
        r"^\s*\[\s*(?P<tag>HL|HOMELESS|HOMELESS_US|US_HOMELESS|MF|MAFIA|MAFIA_US|MAFIA_MAID|US_MAFIA|MX|MXC|MEXICO|PADRE|PADRE_MX)\s*\]\s*[-—–:：]?\s*",
        text,
        flags=re.IGNORECASE,
    )
    if m_tag:
        tag_up = m_tag.group("tag").upper()
        cleaned = text[m_tag.end() :].strip()
        if tag_up in ("HL", "HOMELESS", "HOMELESS_US", "US_HOMELESS"):
            return "homeless", cleaned
        if tag_up in ("MF", "MAFIA", "MAFIA_US", "MAFIA_MAID", "US_MAFIA"):
            return "mafia", cleaned
        return "padre_mx", cleaned

    if explicit_channel_key and str(explicit_channel_key).strip():
        raw_k = str(explicit_channel_key).strip().lower()
        if raw_k in ("homeless", "hl", "us_homeless", "homeless_us"):
            return "homeless", text
        if raw_k in ("mafia", "mf", "mafia_us", "mafia_maid", "nguoi_hau", "en_mafia", "us_mafia"):
            return "mafia", text
        return "padre_mx", text

    try:
        from channels.padre_mx.backend.logger_service import LicenseManager, normalize_channel_key

        return normalize_channel_key(LicenseManager(ROOT_DIR).get_active_channel_key()), text
    except Exception:
        return "padre_mx", text


def idea_block_has_title(block: str) -> bool:
    """False khi bỏ nhãn kênh ([MX], [HL]...) xong mà không còn chữ nào để làm tiêu đề."""
    text = (block or "").strip()
    while text:
        _, rest = _detect_channel_key_and_strip_tag(text, explicit_channel_key="padre_mx")
        if rest == text:
            break
        text = rest
    return sum(ch.isalpha() for ch in text) >= 2


def parse_idea_input_block(
    raw_text: str,
    custom_id: Optional[str] = None,
    channel_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Bóc tách đoạn văn bản đầu vào của người dùng (Hỗ trợ cả Tây Ban Nha Mexico es-MX, tiếng Anh Homeless US, tiếng Anh Mafia × Maid US, tiếng Việt và tiếng Nhật).
    """
    eff_channel_key, text = _detect_channel_key_and_strip_tag(
        raw_text, explicit_channel_key=channel_key
    )
    is_homeless = eff_channel_key == "homeless"
    is_mafia = eff_channel_key == "mafia"
    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    expanded_lines: List[str] = []
    inline_split_re = re.compile(
        r"\.\s+(?=(?:Xung đột|Payoff|Longform(?:\s+STEP\s*1|_CAPACITY_STEP1)?|Vật chứng|Quan hệ|Nhân vật|Ba lớp tiết lộ|Tóm tắt|Premise|VI|ES|MX|Keyword|Evidence|Reveal|Capacity)\s*[:：])",
        re.IGNORECASE,
    )
    for ln in raw_lines:
        parts = inline_split_re.split(ln)
        for p in parts:
            if p.strip():
                expanded_lines.append(p.strip())

    extracted: Dict[str, str] = {}
    pending_key: Optional[str] = None
    header_code_id: str = ""
    header_draft_title: str = ""

    for ln in expanded_lines:
        m_fixed = FIXED_PACK_HEADER_RE.match(ln)
        if m_fixed and not FIELD_LINE_PREFIX_RE.match(ln):
            raw_cid = re.sub(r"\s+", "", m_fixed.group("code_id"))
            if not header_code_id:
                header_code_id = raw_cid
            if not header_draft_title:
                header_draft_title = m_fixed.group("ja_title").strip()
            continue

        m_num = NUMBERED_JA_TITLE_RE.match(ln)
        if m_num and not FIELD_LINE_PREFIX_RE.match(ln):
            if not header_draft_title:
                header_draft_title = m_num.group("ja_title").strip()
            continue

        if ":" in ln or "：" in ln:
            sep = ":" if ":" in ln else "："
            k, v = ln.split(sep, 1)
            k_clean = re.sub(r"^(?:\d+[\.\)\-:]|\-|•|\*)\s*", "", k.strip()).lower()
            v_clean = v.strip()
            if v_clean:
                extracted[k_clean] = v_clean
                pending_key = None
            else:
                pending_key = k_clean
        elif pending_key:
            extracted[pending_key] = ln.strip()
            pending_key = None

    def _pick_exact_or_contains(*keywords: str, default: str = "") -> str:
        for kw in keywords:
            kw_low = kw.lower()
            if kw_low in extracted and extracted[kw_low]:
                return extracted[kw_low]
        for k, v in extracted.items():
            for kw in keywords:
                kw_low = kw.lower()
                if len(kw_low) <= 3:
                    if k == kw_low and v:
                        return v
                elif kw_low in k and v:
                    return v
        return default

    draft_title_ja = header_draft_title or _pick_exact_or_contains(
        "tiêu đề", "title", "titulo", "título", "es", "mx", "04."
    )
    if not draft_title_ja:
        for ln in raw_lines:
            if FIELD_LINE_PREFIX_RE.match(ln):
                continue
            cleaned_ln = clean_single_title_line(ln)
            if cleaned_ln:
                draft_title_ja = cleaned_ln
                break
    else:
        draft_title_ja = (
            clean_single_title_line(draft_title_ja) or draft_title_ja.strip()
        )
    # Nếu trong dòng tiêu đề có gắn tag [HL] / [MF] / [MX] thì tự động nhận diện và làm sạch tag
    det_key_from_title, cleaned_dt = _detect_channel_key_and_strip_tag(
        draft_title_ja, explicit_channel_key=eff_channel_key
    )
    if cleaned_dt != draft_title_ja:
        eff_channel_key = det_key_from_title
        is_homeless = eff_channel_key == "homeless"
        is_mafia = eff_channel_key == "mafia"
        draft_title_ja = cleaned_dt

    vi_line = _pick_exact_or_contains("vi", "vn", "dịch ý", "05.")
    summary_raw = _pick_exact_or_contains(
        "tóm tắt", "premise gốc", "10.", "premise", "nội dung"
    )
    keyword_line = _pick_exact_or_contains("keyword", "keywords", "18.", "từ khóa")
    evidence_line = _pick_exact_or_contains(
        "evidence", "proof", "vật chứng", "bằng chứng", "12."
    )
    reveal_line = _pick_exact_or_contains(
        "reveal", "reveals", "ba lớp tiết lộ", "3 lớp tiết lộ", "lớp tiết lộ", "tiết lộ"
    )
    capacity_line = _pick_exact_or_contains(
        "capacity",
        "longform_capacity",
        "longform step 1",
        "longform",
        "03.",
        default="PASS",
    )

    dich_y_vi = (
        vi_line
        or summary_raw
        or (f"Ý tưởng gốc: {draft_title_ja}" if draft_title_ja else "")
    )

    if summary_raw:
        summary_vi = summary_raw
    elif vi_line:
        extra_parts = [vi_line.rstrip(".")]
        if evidence_line:
            extra_parts.append(f"Vật chứng pháp lý trọng tâm: {evidence_line}")
        if reveal_line:
            extra_parts.append(f"Tiết lộ / Đảo ngược cốt lõi: {reveal_line}")
        summary_vi = ". ".join(extra_parts) + "."
    else:
        summary_vi = (
            f"Triển khai câu chuyện người cha già Mexico (PADRE MX V3.0 — 7 Part, 70k–80k ký tự) bám sát ý tưởng: {draft_title_ja}"
            if draft_title_ja
            else ""
        )

    relationship = _pick_exact_or_contains(
        "quan hệ",
        "nhân vật",
        "06.",
        "relation",
        "relationship",
        default=_infer_relationship_from_text(
            vi_line or summary_vi, keyword_line, draft_title_ja
        ),
    )

    inferred_conflict = "Con cái / con dâu / con rể coi thường người cha già sau khi nghĩ ông đã hết tiền và tài sản"
    if vi_line and ";" in vi_line:
        inferred_conflict = vi_line.split(";", 1)[0].strip()
    elif vi_line:
        inferred_conflict = vi_line.strip()

    conflict = _pick_exact_or_contains(
        "xung đột", "09.", "conflict", default=inferred_conflict
    )
    proof_object = (
        evidence_line
        or "Escritura pública original, cláusula de usufructo vitalicio y estados de cuenta bancarios en MXN"
    )
    tu_khoa_goi_y = (
        keyword_line
        or "historias de reflexión, padre mayor, hijos ingratos, herencia, justicia familiar, México"
    )
    longform_cap = capacity_line or "PASS"

    rev1 = _pick_exact_or_contains("13.", "lớp tiết lộ thứ nhất")
    rev2 = _pick_exact_or_contains("14.", "lớp tiết lộ thứ hai")
    rev3 = _pick_exact_or_contains("15.", "lớp tiết lộ thứ ba")

    if reveal_line and not (rev1 and rev2 and rev3):
        parts = [
            p.strip().rstrip(".")
            for p in re.split(r"→|->|=>|;", reveal_line)
            if p.strip()
        ]
        if len(parts) >= 3:
            rev1 = rev1 or parts[0]
            rev2 = rev2 or parts[1]
            rev3 = rev3 or " → ".join(parts[2:])
        elif len(parts) == 2:
            rev1 = (
                rev1
                or f"Phát hiện kế hoạch chiếm đoạt tài sản của các con liên quan đến ({proof_object}): {parts[0]}"
            )
            rev2 = (
                rev2
                or "Người cha âm thầm làm việc với Notario Público để kích hoạt điều khoản bảo vệ tài sản"
            )
            rev3 = rev3 or parts[1]
        else:
            core_reveal = reveal_line.strip().rstrip(".")
            vi_second_half = (
                vi_line.split(";", 1)[1].strip()
                if (vi_line and ";" in vi_line)
                else (vi_line or "Sự thật pháp lý được công bố")
            )
            rev1 = (
                rev1
                or f"Phát hiện âm mưu qua mặt người cha ngay sau biến cố mở đầu ({inferred_conflict})"
            )
            rev2 = (
                rev2
                or f"Vật chứng pháp lý '{proof_object}' được chuẩn bị cùng công chứng viên: {vi_second_half}"
            )
            rev3 = (
                rev3 or f"Đòn công lý hợp pháp đảo ngược toàn bộ thế cờ: {core_reveal}"
            )

    rev1 = (
        rev1
        or "Phát hiện con cái âm mưu gạt người cha ra khỏi chính ngôi nhà/tài sản ông gây dựng"
    )
    rev2 = (
        rev2
        or "Người cha âm thầm kiểm tra sổ sách, tài khoản MXN và làm việc với Notario Público"
    )
    rev3 = (
        rev3
        or "Buổi công bố văn bản pháp lý chính thức khiến những kẻ phản bội mất trắng quyền kiểm soát"
    )

    payoff = _pick_exact_or_contains(
        "payoff",
        "hệ quả",
        "16.",
        default=f"{reveal_line} — Đòi lại công lý, quyền sở hữu hợp pháp và phẩm giá người cha qua '{proof_object}'"
        if reveal_line
        else "Giành lại toàn bộ tài sản hợp pháp, phẩm giá và sự bình yên tuổi già",
    )

    # Bỏ qua mọi mã đầu dòng trong văn bản, sử dụng custom_id chuẩn MAY1_MXC_001 (hoặc fallback mặc định)
    ma_id = str(custom_id or "MAY1_MXC_001").strip()
    ma_id = re.sub(r"[^A-Za-z0-9_\-]", "_", ma_id)

    boi_canh = _pick_exact_or_contains(
        "không gian",
        "bối cảnh",
        "08.",
        "setting",
        default=f"Gia đình tại Mexico gắn với sự kiện: {vi_line or summary_vi[:80]}"
        if (vi_line or summary_vi)
        else "Ngôi nhà gia đình / Văn phòng công chứng (Notaría Pública) tại Mexico",
    )
    nhom_chu_de = _pick_exact_or_contains(
        "trụ cột cảm xúc",
        "nhóm chủ đề",
        "chủ đề",
        "07.",
        default=f"{relationship} — {tu_khoa_goi_y}",
    )
    cau_hoi = _pick_exact_or_contains(
        "câu hỏi",
        "11.",
        default=f"Người cha già sẽ dùng '{proof_object}' như thế nào để lật ngược âm mưu của những đứa con bất hiếu?",
    )

    return {
        "ma_id": ma_id,
        "channel_key": eff_channel_key,
        "raw_input_text": text,
        "draft_title_ja": draft_title_ja,
        "locked_title": "",  # Sẽ được tự động cập nhật sau khi chạy STEP 1/2
        "dich_y_tieu_de_vi": dich_y_vi,
        "summary_vi": (
            f"Triển khai câu chuyện Homeless × Abandoned Property × Hidden Legacy (HOMELESS V3.0 — 7 Part, 70k–80k ký tự en-US) bám sát ý tưởng: {draft_title_ja}"
            if (is_homeless and not summary_raw and not vi_line and draft_title_ja)
            else (
                f"Triển khai câu chuyện Mafia Boss × Maid/Waitress/Underestimated Woman (MAFIA V2.0 — 7 Part, en-US) bám sát ý tưởng: {draft_title_ja}"
                if (is_mafia and not summary_raw and not vi_line and draft_title_ja)
                else summary_vi
            )
        ),
        "relationship": (
            "Người vô gia cư / Cựu binh / Người thừa kế bị ruồng bỏ — Gia đình/Xã hội coi thường & Di sản ẩn giấu"
            if (is_homeless and "Người cha già Mexico" in relationship)
            else (
                "Ông trùm Mafia quyền lực (Mafia Boss) × Cô hầu gái / Phục vụ / Nữ nhân viên bị xem thường nhưng có năng lực xuất chúng (Underestimated Woman)"
                if (is_mafia and "Người cha già Mexico" in relationship)
                else relationship
            )
        ),
        "nhom_chu_de": nhom_chu_de,
        "boi_canh_su_kien": (
            "Căn nhà/Điền trang bỏ hoang tại Mỹ (Abandoned Property / Hidden Estate in the US)"
            if (is_homeless and "Mexico" in boi_canh)
            else (
                "Dinh thự/Penthouse của Ông trùm Mafia & Phòng họp cao cấp tại Mỹ (Mafia Estate / Penthouse / Boardroom in the US)"
                if (is_mafia and "Mexico" in boi_canh)
                else boi_canh
            )
        ),
        "conflict": conflict,
        "cau_hoi_can_tra_loi": cau_hoi,
        "proof_object": (
            evidence_line
            or "Original property deed, hidden county tax ledger, architectural blueprint, and sealed trust archive"
            if is_homeless
            else (
                evidence_line
                or "Security footage, encrypted financial ledger, medical/forensic record, and signed syndicate contract"
                if is_mafia
                else proof_object
            )
        ),
        "three_reveals_raw": reveal_line or f"{rev1} → {rev2} → {rev3}",
        "reveal_1": rev1,
        "reveal_2": rev2,
        "reveal_3": rev3,
        "payoff": payoff,
        "longform_capacity_step1": longform_cap,
        "uu_tien": _pick_exact_or_contains(
            "01.", "ưu tiên", "priority", default="CAO (HIGH_PRIORITY)"
        ),
        "co_che_story": _pick_exact_or_contains(
            "17.",
            "cơ chế",
            "mechanism",
            default=(
                "HOMELESS_ABANDONED_PROPERTY_HIDDEN_LEGACY_US (Khôi phục căn nhà bỏ hoang & mở khóa di sản pháp lý ẩn giấu)"
                if is_homeless
                else (
                    "MAFIA_BOSS_UNDERESTIMATED_WOMAN_EMOTIONAL_JUSTICE_US (Năng lực thật & vật chứng của nữ chính lật ngược sự sỉ nhục dưới sự bảo vệ của Ông trùm Mafia)"
                    if is_mafia
                    else "PATRIARCH_LEGAL_REVERSAL_MX (Vật chứng công chứng Mexico đảo ngược sự phản bội gia đình)"
                )
            ),
        ),
        "tu_khoa_goi_y": (
            keyword_line
            or "homeless story, abandoned house, hidden legacy, emotional storytelling, quiet restoration, justice"
            if is_homeless
            else (
                keyword_line
                or "mafia boss story, mafia romance, underestimated maid, emotional justice, billionaire mafia, waitress story"
                if is_mafia
                else tu_khoa_goi_y
            )
        ),
        "ly_do_viet_dai": _pick_exact_or_contains(
            "19.",
            "căn cứ",
            default=f"Capacity = {longform_cap}. Cấu trúc 7 Part với chuỗi nhân quả 3 lớp ({rev1} -> {rev2} -> {rev3}).",
        ),
        "luu_y_logic": _pick_exact_or_contains(
            "20.",
            "lưu ý",
            default=(
                "Đảm bảo tính xác thực vật lý của quá trình sửa chữa nhà bỏ hoang, thuế bất động sản Mỹ (County Recorder, Property Deed, Trust) và đơn vị USD ($)."
                if is_homeless
                else (
                    "Đảm bảo tính xác thực tâm lý, chuỗi bằng chứng/hồ sơ tài chính-an ninh tại Mỹ, chemistry giữa Mafia Boss và nữ chính, ngôn ngữ American English (en-US) và YouTube-safe."
                    if is_mafia
                    else "Đảm bảo tính xác thực của thủ tục pháp lý Mexico (Notario Público, Escritura Pública, Usufructo Vitalicio, đồng Peso MXN)."
                )
            ),
        ),
        "goc_thumbnail": _pick_exact_or_contains(
            "22.",
            "góc thumbnail",
            default=(
                "16:9 Photorealistic American Homeless & Abandoned Property dramatic scene (1 ảnh THUMBNAIL.png 16:9 duy nhất, KHÔNG dùng ảnh nhân vật nền xanh)."
                if is_homeless
                else (
                    "16:9 Photorealistic American Mafia Boss × Maid/Waitress dramatic confrontation scene (1 ảnh THUMBNAIL.png 16:9 duy nhất, KHÔNG dùng ảnh nhân vật nền xanh)."
                    if is_mafia
                    else "Layout 80/20: Bên trái 80% nền trắng chữ IN HOA Tây Ban Nha + Banner đỏ; Bên phải 20% chân dung người cha già Mexico (kèm bản nền xanh khổ dọc 9:16 #00FF00)."
                )
            ),
        ),
        "research_source": _pick_exact_or_contains(
            "23.",
            "nguồn gốc",
            "research_source",
            default=f"{'HOMELESS V3.0' if is_homeless else ('MAFIA V2.0' if is_mafia else 'PADRE MX V4.0')} ({ma_id} — Keyword: {tu_khoa_goi_y}).",
        ),
        "dinh_vi_batch": (
            "Kênh YouTube American English Storytelling — HOMELESS × ABANDONED PROPERTY × HIDDEN LEGACY V3.0 (70.000–80.000 ký tự, 7 Parts, en-US)."
            if is_homeless
            else (
                "Kênh YouTube American English Storytelling — MAFIA BOSS × MAID/WAITRESS/UNDERESTIMATED WOMAN V2.0 (7 Parts, en-US, Emotional Justice)."
                if is_mafia
                else DEFAULT_BATCH_POSITIONING
            )
        ),
        "tham_chieu_motif": DEFAULT_MOTIF_REFERENCES,
        "status": "SAVED_READY",
        "current_step": (
            "CHƯA CHẠY (Sẵn sàng chạy HOMELESS V3.0 — en-US)"
            if is_homeless
            else (
                "CHƯA CHẠY (Sẵn sàng chạy MAFIA V2.0 — en-US)"
                if is_mafia
                else "CHƯA CHẠY (Sẵn sàng chạy PADRE MX V4.0)"
            )
        ),
        "pure_char_count": 0,
        "audit_score": 0,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _load_recent_v4_project_memory_summary(max_items: int = 12) -> str:
    """
    Đọc lịch sử các dự án đã làm trên máy từ `config/PADRE_MX_PROJECT_MEMORY_V4.json`
    để truyền vào STEP 1 (`padre-mx-title-rewriter` V4.0.0) nhằm chống trùng lặp tiêu đề và chữ ký cốt truyện (`originality_signature`).
    Hoạt động 100% nội bộ (offline), tuyệt đối không gọi vidIQ hay audit kênh ngoài.
    """
    mem_file = ROOT_DIR / "config" / "PADRE_MX_PROJECT_MEMORY_V4.json"
    if not mem_file.exists():
        return "- Chưa có dự án cũ nào trong bộ nhớ PADRE_MX_PROJECT_MEMORY_V4.json (Khởi tạo mới)."
    try:
        data = json.loads(mem_file.read_text(encoding="utf-8"))
        entries = (data.get("entries") or []) if isinstance(data, dict) else []
        if not entries:
            return "- Chưa có dự án cũ nào trong bộ nhớ PADRE_MX_PROJECT_MEMORY_V4.json."
        lines: List[str] = []
        for idx, ent in enumerate(entries[-max_items:], start=1):
            if not isinstance(ent, dict):
                continue
            tid = str(ent.get("project_id") or f"#{idx}")
            title = str(ent.get("title") or "").strip()
            sig = ent.get("originality_signature") or {}
            sig_str = ""
            if isinstance(sig, dict) and sig:
                sig_parts = [
                    f"{k}={v}"
                    for k, v in sig.items()
                    if v and k in ("central_injustice", "leverage", "evidence_mechanism")
                ]
                if sig_parts:
                    sig_str = f" | Signature: {'; '.join(sig_parts)}"
            if title:
                lines.append(f"- [{tid}] {title}{sig_str}")
        return (
            "\n".join(lines)
            if lines
            else "- Chưa có dự án cũ nào trong bộ nhớ PADRE_MX_PROJECT_MEMORY_V4.json."
        )
    except Exception:
        return "- Chưa có dự án cũ nào trong bộ nhớ PADRE_MX_PROJECT_MEMORY_V4.json."


def _extract_originality_signature_from_step2(
    step2_text: str, idea: Optional[Dict[str, Any]] = None
) -> Dict[str, str]:
    """Trích xuất `originality_signature` 5 trường chuẩn PADRE MX V4.0 từ kết quả STEP 1/2."""
    idea_d = idea or {}
    defaults = {
        "central_injustice": str(
            idea_d.get("conflict")
            or "Hijos desprecian y despojan al padre anciano tras creer que ya no tiene valor económico"
        ),
        "leverage": str(
            idea_d.get("co_che_story")
            or "Titularidad legal y cláusula de usufructo vitalicio reservada por el padre"
        ),
        "evidence_mechanism": str(
            idea_d.get("proof_object")
            or "Escritura pública original y acta certificada ante Notario Público en México"
        ),
        "antagonist_cost": str(
            idea_d.get("reveal_3")
            or "Pérdida legal inmediata del control patrimonial y exposición pública de su ingratitud"
        ),
        "earned_payoff": str(
            idea_d.get("payoff")
            or "Restitución íntegra del patrimonio en MXN, dignidad intacta y paz en la vejez"
        ),
    }
    if not step2_text:
        return defaults
    key_map = {
        "central_injustice": r"CENTRAL_INJUSTICE\s*[:：\-—=]+\s*([^\r\n]+)",
        "leverage": r"LEVERAGE\s*[:：\-—=]+\s*([^\r\n]+)",
        "evidence_mechanism": r"EVIDENCE_MECHANISM\s*[:：\-—=]+\s*([^\r\n]+)",
        "antagonist_cost": r"ANTAGONIST_COST\s*[:：\-—=]+\s*([^\r\n]+)",
        "earned_payoff": r"EARNED_PAYOFF\s*[:：\-—=]+\s*([^\r\n]+)",
    }
    out = dict(defaults)
    for field_k, pat in key_map.items():
        m = re.search(pat, step2_text, flags=re.IGNORECASE)
        if m:
            val = re.sub(r"[*`<>]+", "", m.group(1)).strip()
            if len(val) >= 5:
                out[field_k] = val[:240]
    return out


def build_step2_prompt_from_idea(
    idea: Dict[str, Any], custom_template: Optional[str] = None
) -> str:
    """Điền đầy đủ thông tin ý tưởng đã lưu vào mẫu Prompt STEP 1/2 (Hỗ trợ cả `padre_mx` V4.0 và `homeless` V3.0)."""
    ch_key = str((idea or {}).get("channel_key") or "padre_mx").strip().lower()
    if ch_key == "mafia":
        skill01_p = ROOT_DIR / "adas_skills" / "01_title_mafia" / "SKILL.md"
        skill01_md = (
            skill01_p.read_text(encoding="utf-8-sig").strip()
            if skill01_p.exists()
            else ""
        )
        ma_id = idea.get("ma_id", "MF_001")
        draft_title = idea.get("draft_title_ja", "")
        summary_vi = idea.get("dich_y_tieu_de_vi") or idea.get("summary_vi", "")
        return f"""[NEW CHAT #1 — SKILL 01 MAFIA × MAID V2.0 (`viet-lai-tieu-de-mafia-nguoi-hau`)] CHẠY NGAY STEP 1 (VIẾT LẠI TIÊU ĐỀ VIRAL MỸ `en-US` & KHÓA `LOCKED_TITLE` + THUMBNAIL CONCEPT) CHO MÃ {ma_id}
- MÃ DỰ ÁN: {ma_id}
- CHANNEL_KEY: mafia (American English Storytelling: Mafia Boss × Maid/Waitress/Secretary/Nurse/Underestimated Woman)
- TIÊU ĐỀ GỐC / Ý TƯỞNG ĐẦU VÀO: {draft_title}
- TÓM TẮT / GHI CHÚ: {summary_vi}

========== HƯỚNG DẪN CHUYÊN SÂU SKILL 01 (`01_title_mafia/SKILL.md`) ==========
{skill01_md}
===============================================================================

YÊU CẦU THỰC THI NGAY TRỰC TIẾP TRÊN KHUNG CHAT (TUYỆT ĐỐI KHÔNG BẬT PYTHON / CODE INTERPRETER):
1. Phân tích DNA cốt lõi từ tiêu đề/ý tưởng đầu vào (chọn Archetype A = Archives/Institutional Justice, B = Mafia Romance/Obsession, hoặc C = Hidden Heart/Child/Sacrifice; giữ ~60% cấu trúc click DNA đã chứng minh hiệu quả, sáng tạo mới ~40% biến số nhân vật/bối cảnh/năng lực ẩn giấu/bằng chứng để tạo câu chuyện nguyên bản 100%).
2. Tạo chính xác **5 ứng viên tiêu đề tiếng Anh Mỹ (`Candidate 1` .. `Candidate 5`, `en-US`)**, mỗi tiêu đề dài **65–100 ký tự** (TUYỆT ĐỐI <= 100 ký tự), chấm điểm nghiêm ngặt trên thang `/100` kèm bản dịch nghĩa tiếng Việt.
3. Chọn ứng viên xuất sắc nhất và xuất chính xác khối khóa tiêu đề (BẮT BUỘC đúng nhãn để hệ thống tự động bóc tách sang STEP 2 Outline):
   `CURRENT_FINAL_TITLE: <winning English title <= 100 chars>`
   `LOCKED_TITLE: <winning English title <= 100 chars>`
   `LOCKED_TITLE_CHAR_LEN: <char count>`
   `VIETNAMESE_TRANSLATION: <bản dịch tiếng Việt>`
   `LOCKED_TITLE_PROMISE: <core Mafia × Underestimated Woman story promise & emotional justice payoff>`
   `TITLE_LOCKED: YES`
4. Xuất `ORIGINALITY_SIGNATURE` (5 trường: `CENTRAL_INJUSTICE`, `LEVERAGE`, `EVIDENCE_MECHANISM`, `ANTAGONIST_COST`, `EARNED_PAYOFF`) và `STEP2_HANDOFF` để bàn giao sang STEP 2 (`viet-gian-y-nguoi-hau` V2.0 — 7 Parts, `en-US`). Không viết kịch bản và không gọi công cụ vẽ/tạo ảnh thật ở bước này."""

    if ch_key == "homeless":
        skill01_p = ROOT_DIR / "adas_skills" / "01_title_homeless" / "SKILL.md"
        skill01_md = (
            skill01_p.read_text(encoding="utf-8-sig").strip()
            if skill01_p.exists()
            else ""
        )
        ma_id = idea.get("ma_id", "HL_001")
        draft_title = idea.get("draft_title_ja", "")
        summary_vi = idea.get("dich_y_tieu_de_vi") or idea.get("summary_vi", "")
        return f"""[NEW CHAT #1 — SKILL 01 HOMELESS V3.0 (`viral-title-rewriter`)] CHẠY NGAY STEP 1 (VIẾT LẠI TIÊU ĐỀ VIRAL MỸ `en-US` & KHÓA `LOCKED_TITLE` + THUMBNAIL CONCEPT) CHO MÃ {ma_id}
- MÃ DỰ ÁN: {ma_id}
- CHANNEL_KEY: homeless (American English Storytelling: Homeless × Abandoned Property × Hidden Legacy)
- TIÊU ĐỀ GỐC / Ý TƯỞNG ĐẦU VÀO: {draft_title}
- TÓM TẮT / GHI CHÚ: {summary_vi}

========== HƯỚNG DẪN CHUYÊN SÂU SKILL 01 (`01_title_homeless/SKILL.md`) ==========
{skill01_md}
==================================================================================

YÊU CẦU THỰC THI NGAY TRỰC TIẾP TRÊN KHUNG CHAT (TUYỆT ĐỐI KHÔNG BẬT PYTHON / CODE INTERPRETER):
1. Phân tích DNA cốt lõi từ tiêu đề/ý tưởng đầu vào (giữ ~60% cấu trúc click DNA đã chứng minh hiệu quả, sáng tạo mới ~40% biến số nhân vật/bất động sản bỏ hoang/con số/di sản ẩn giấu để tạo câu chuyện nguyên bản 100%).
2. Tạo chính xác **5 ứng viên tiêu đề tiếng Anh Mỹ (`Candidate 1` .. `Candidate 5`, `en-US`)**, mỗi tiêu đề dài **65–100 ký tự** (TUYỆT ĐỐI <= 100 ký tự), chấm điểm nghiêm ngặt trên thang `/100` (mục tiêu đạt `98–100/100`) kèm bản dịch nghĩa tiếng Việt.
3. Chọn ứng viên xuất sắc nhất và xuất chính xác khối khóa tiêu đề (BẮT BUỘC đúng nhãn để hệ thống tự động bóc tách sang STEP 2 Outline):
   `CURRENT_FINAL_TITLE: <winning English title <= 100 chars>`
   `LOCKED_TITLE: <winning English title <= 100 chars>`
   `LOCKED_TITLE_CHAR_LEN: <char count>`
   `VIETNAMESE_TRANSLATION: <bản dịch tiếng Việt>`
   `LOCKED_TITLE_PROMISE: <core story promise & hidden legacy payoff>`
   `TITLE_LOCKED: YES`
4. Xuất `ORIGINALITY_SIGNATURE` (5 trường: `CENTRAL_INJUSTICE`, `LEVERAGE`, `EVIDENCE_MECHANISM`, `ANTAGONIST_COST`, `EARNED_PAYOFF`) và `STEP3_HANDOFF` để bàn giao sang STEP 2 (`Viet_Gian_Y_Homeless_v2.4` — 7 Parts, 70.000–80.000 ký tự `en-US`). Không viết kịch bản và không gọi công cụ vẽ/tạo ảnh thật ở bước này."""

    tpl = (custom_template or DEFAULT_STEP2_PROMPT_TEMPLATE).strip()
    # Nếu file step2_prompt_template.txt cũ trên ổ cứng vẫn là bản tiếng Nhật hoặc V3.0 cũ, tự động nâng cấp lên mẫu PADRE MX V4.0
    if (
        "TITLE MATRIX — VIẾT HOÀN TOÀN BẰNG TIẾNG NHẬT" in tpl
        or "40.001–50.000 PURE_CHARACTER_COUNT tiếng Nhật" in tpl
        or "PADRE MX V3.0" in tpl
    ):
        tpl = DEFAULT_STEP2_PROMPT_TEMPLATE.strip()
    v4_mem_summary = _load_recent_v4_project_memory_summary(max_items=12)
    replacements = {
        "{{MÃ_ID}}": idea.get("ma_id", "PMX_001"),
        "{{ĐỊNH_VỊ_BATCH}}": idea.get("dinh_vi_batch", DEFAULT_BATCH_POSITIONING),
        "{{ƯU_TIÊN}}": idea.get("uu_tien", "CAO"),
        "{{LONGFORM_CAPACITY_STEP1}}": idea.get(
            "longform_capacity_step1", "PASS sơ bộ."
        ),
        "{{TIÊU_ĐỀ_NHẬT_NHÁP_CHƯA_KHÓA}}": idea.get("draft_title_ja", ""),
        "{{DỊCH_Ý_TIÊU_ĐỀ_VI}}": idea.get("dich_y_tieu_de_vi")
        or idea.get("summary_vi", ""),
        "{{QUAN_HỆ_NHÂN_VẬT}}": idea.get("relationship", ""),
        "{{NHÓM_CHỦ_ĐỀ}}": idea.get("nhom_chu_de", ""),
        "{{BỐI_CẢNH_SỰ_KIỆN}}": idea.get("boi_canh_su_kien", ""),
        "{{XUNG_ĐỘT_MỞ_ĐẦU}}": idea.get("conflict", ""),
        "{{PREMISE_GỐC_STEP1}}": idea.get("summary_vi", ""),
        "{{CÂU_HỎI_CẦN_TRẢ_LỜI}}": idea.get("cau_hoi_can_tra_loi", ""),
        "{{VẬT_CHỨNG_GIEO_TRƯỚC}}": idea.get("proof_object", ""),
        "{{REVEAL_LỚP_MỘT_ĐỀ_XUẤT}}": idea.get("reveal_1", ""),
        "{{REVEAL_LỚP_HAI_ĐỀ_XUẤT}}": idea.get("reveal_2", ""),
        "{{REVEAL_LỚP_BA_ĐỀ_XUẤT}}": idea.get("reveal_3", ""),
        "{{PAYOFF_CẢM_XÚC_DỰ_KIẾN}}": idea.get("payoff", ""),
        "{{CƠ_CHẾ_STORY_STEP1}}": idea.get("co_che_story", ""),
        "{{TỪ_KHÓA_NHẬT_GỢI_Ý_CHƯA_XÁC_MINH_VOLUME}}": idea.get("tu_khoa_goi_y", ""),
        "{{LÝ_DO_CÓ_THỂ_VIẾT_DÀI_HOẶC_RỦI_RO}}": idea.get("ly_do_viet_dai", ""),
        "{{LƯU_Ý_LOGIC_PHÁP_LÝ_Y_TẾ}}": idea.get("luu_y_logic", ""),
        "{{GÓC_THUMBNAIL_ĐỀ_XUẤT}}": idea.get("goc_thumbnail", ""),
        "{{RESEARCH_SOURCE}}": idea.get("research_source", ""),
        "{{THAM_CHIẾU_MOTIF_BATCH}}": idea.get(
            "tham_chieu_motif", DEFAULT_MOTIF_REFERENCES
        ),
        "{{LỊCH_SỬ_TRÍ_NHỚ_DỰ_ÁN_V4}}": v4_mem_summary,
    }
    for k, v in replacements.items():
        tpl = tpl.replace(k, str(v or ""))
    return tpl


# ==============================================================================
# 4. CÁC HÀM BÓC TÁCH KẾT QUẢ & LỌC KỊCH BẢN TÂY BAN NHA ES-MX / NHẬT CHO TTS
# ==============================================================================
def extract_locked_title_from_step2(step2_text: str, fallback_title: str = "") -> str:
    """Trích xuất CURRENT_FINAL_TITLE / LOCKED_TITLE chính thức từ phản hồi của STEP 1/2 (Hỗ trợ Tây Ban Nha es-MX <= 100 ký tự và Tiếng Nhật)."""
    if not step2_text:
        return fallback_title

    vi_re = re.compile(r"[ăâđêôơưảãạẻẽẹỉĩịỏõọủũụỷỹỵ]", re.IGNORECASE)
    jp_re = re.compile(r"[\u3040-\u30ff\u4e00-\u9faf]")

    def _is_valid_locked_candidate(cand: str) -> bool:
        c = (cand or "").strip().strip("`*'\"「」«» ")
        if len(c) < 15 or len(c) > 140:
            return False
        if vi_re.search(c):
            return False
        if c.upper().startswith(
            ("YES", "NO", "PASS", "FAIL", "STEP", "CANDIDATE", "TITLE_LOCKED")
        ):
            return False
        if len(jp_re.findall(c)) >= 10:
            return True
        # Tiêu đề tiếng Tây Ban Nha Mexico (có khoảng trắng và chữ cái Latin)
        if " " in c and re.search(r"[a-záéíóúñüA-ZÁÉÍÓÚÑÜ]{3,}", c):
            return True
        return False

    # 1. Quét ưu tiên cùng dòng với CURRENT_FINAL_TITLE / LOCKED_TITLE / SELECTED_TITLE / WINNING_TITLE
    inline_pats = [
        r"CURRENT_FINAL_TITLE\s*[:：\-—=]+\s*([^\r\n<]+)",
        r"LOCKED_PRIMARY_TITLE\s*[:：\-—=]+\s*([^\r\n<]+)",
        r"LOCKED_TITLE\s*[:：\-—=]+\s*([^\r\n<]+)",
        r"WINNING_TITLE\s*[:：\-—=]+\s*([^\r\n<]+)",
        r"SELECTED_TITLE\s*[:：\-—=]+\s*([^\r\n<]+)",
        r"WINNER\s*[:：\-—=]+\s*(?:Candidate\s*\d+\s*[:：\-—]?\s*|Title\s*[ABC1-5]\s*[:：\-—]?\s*)?([^\r\n<]+)",
    ]
    for pat in inline_pats:
        for m in re.finditer(pat, step2_text, flags=re.IGNORECASE):
            cand = (
                re.sub(r"<[^>]+>", "", m.group(1))
                .replace("**", "")
                .strip()
                .strip("`*'\"「」 ")
            )
            if cand.upper() in ("VERBATIM", "YES", "PASS"):
                continue
            if _is_valid_locked_candidate(cand):
                return (
                    cand[:100].strip()
                    if not jp_re.search(cand) and len(cand) > 100
                    else cand
                )

    # 2. Quét các khối tiêu đề viết ở dòng kế tiếp bên dưới nhãn
    header_pats = [
        r"CURRENT_FINAL_TITLE\b",
        r"LOCKED_TITLE\s*[—\-:：]+\s*VERBATIM",
        r"\*\*LOCKED_TITLE[:：]?\*\*",
        r"###\s*LOCKED_TITLE\b",
        r"LOCKED_TITLE\b",
        r"SELECTED\s+TITLE\b",
        r"WINNING\s+TITLE\b",
    ]
    for hpat in header_pats:
        for m in re.finditer(hpat, step2_text, flags=re.IGNORECASE):
            tail = step2_text[m.end() : m.end() + 700]
            mt = re.search(r"<title[^>]*>([^<]+)</title>", tail, flags=re.IGNORECASE)
            if mt:
                cand = mt.group(1).strip().strip("`*'\"「」 ")
                if _is_valid_locked_candidate(cand):
                    return cand
            for raw_ln in tail.splitlines()[:8]:
                ln = re.sub(r"<[^>]+>", "", raw_ln).replace("**", "").strip()
                ln = re.sub(
                    r"^(?:CURRENT_FINAL_TITLE|LOCKED_TITLE|SELECTED\s+TITLE|WINNING\s+TITLE|TITLE\s+[ABC1-5]|CANDIDATE\s+\d+)[\s:：\-—=]*",
                    "",
                    ln,
                    flags=re.IGNORECASE,
                ).strip()
                ln = ln.strip("`*'\" ")
                if _is_valid_locked_candidate(ln):
                    return ln

    return fallback_title


def extract_clean_japanese_narration(raw_text: str, part_letter: str = "") -> str:
    """
    Lọc bỏ toàn bộ dòng tiêu đề kỹ thuật, [LOCKED_TITLE], [CURRENT_FINAL_TITLE], bảng Handoff/Continuity/Count Gate,
    chỉ giữ lại 100% văn bản tự sự & lời thoại (Tây Ban Nha Mexico `es-MX` kèm nhãn `[PART 1]`..`[PART 7]` hoặc Tiếng Nhật).
    """
    if not raw_text:
        return ""

    norm_raw = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    norm_raw = re.sub(
        r"</?(?:CodeBlock|WritingBlock|title|grid|grid-item|caption)[^>]*>",
        "",
        norm_raw,
        flags=re.IGNORECASE,
    )

    stop_markers = [
        "PART_PURE_CHARACTER_COUNT",
        "PART_LENGTH_GATE",
        "STAGE_A_COUNT_GATE",
        "STAGE_B_COUNT_GATE",
        "STAGE_C_COUNT_GATE",
        "CONTINUITY_LEDGER",
        "CONTINUITY LEDGER",
        "PART_HANDOFF_LEDGER",
        "HANDOFF_LEDGER",
        "HANDOFF LEDGER",
        "PART_A_HANDOFF",
        "PART_B_HANDOFF",
        "PART_C_HANDOFF",
        "NEXT_ACTION",
        "READY_FOR_AUDIT",
        "PATCH_CHANGELOG",
        "REPAIR_1_EXECUTION_LOG",
        "REPAIR_2_EXECUTION_LOG",
    ]
    # Chỉ lọc những ký tự đặc trưng riêng của tiếng Việt (không trùng với á, é, í, ó, ú, ñ, ü của tiếng Tây Ban Nha)
    vi_only_re = re.compile(r"[ăâđêôơưảãạẻẽẹỉĩịỏõọủũụỷỹỵ]", re.IGNORECASE)
    is_cjk_doc = bool(re.search(r"[\u3040-\u30ff\u4e00-\u9faf]", norm_raw))

    clean_lines: List[str] = []
    for raw_ln in norm_raw.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        upper_ln = ln.upper().lstrip("#*>- `")
        if any(
            upper_ln.startswith(mk) or f"**{mk}" in upper_ln or f"`{mk}" in upper_ln
            for mk in stop_markers
        ):
            break
        if ln.startswith(("```", "---", "===")):
            continue

        # Giữ nguyên hoặc chuẩn hóa dòng nhãn [PART 1] .. [PART 7] của PADRE MX V3.0
        m_part_tag = re.match(
            r"^[#*>\-\s`]*\[\s*PART\s*([1-7])\s*\][*`\s]*$", ln, flags=re.IGNORECASE
        )
        if m_part_tag:
            clean_lines.append(f"[PART {m_part_tag.group(1)}]")
            continue

        if ln.startswith("#"):
            m_hdr_part = re.match(
                r"^#+\s*\[?\s*PART\s*([1-7])\s*\]?\s*$", ln, flags=re.IGNORECASE
            )
            if m_hdr_part:
                clean_lines.append(f"[PART {m_hdr_part.group(1)}]")
            continue

        cleaned = re.sub(r"<[^>]+>", "", ln).replace("**", "").replace("`", "").strip()
        if not cleaned:
            continue

        if (
            re.match(
                r"^(?:[A-Z]{1,6}\d{1,5}\s*[—–\-·:：]+\s*)?(?:STEP\s*[1-7]\b|BUILD\s+PART\s*[ABC]\b|STAGE\s*[ABC]\b|PART\s*[:：\-—–·]?\s*[ABC]\b|SCENE\s+[ABC]?\d+\b|CHAPTER\s+\d+\b|第\d+章|【.*】)\s*[:：\-—–·]?.*$",
                cleaned,
                re.IGNORECASE,
            )
            and len(cleaned) < 95
        ):
            continue

        if re.match(
            r"^(?:LOCKED_TITLE|CURRENT_FINAL_TITLE|SELECTED_TITLE|WINNING_TITLE|FINAL_TITLE|DRAFT_TITLE|TITLE_LOCKED|PART_[1-7]_CHAR_COUNT|STAGE_TOTAL_CHAR_COUNT|STAGE_[ABC]_PASS|TOTAL_SCRIPT_CHAR_COUNT|ALL_7_PARTS_GE_8500|TOTAL_IN_70000_80000|ID|STATUS|COMPLETED_STEP|NEXT_STEP|CONTINUITY|ENDING)\s*[:：=]",
            cleaned,
            re.IGNORECASE,
        ):
            continue

        if vi_only_re.search(cleaned):
            continue

        if is_cjk_doc:
            has_jp = bool(re.search(r"[\u3040-\u30ff\u4e00-\u9faf]", cleaned))
            is_meta_kv = bool(re.match(r"^[A-Z][A-Z0-9_/\-\s]{1,35}[:：]", cleaned))
            if has_jp and not is_meta_kv:
                clean_lines.append(cleaned)
        else:
            # Văn bản Tây Ban Nha (es-MX): loại bỏ dòng key:value kỹ thuật in hoa
            is_meta_kv = bool(re.match(r"^[A-Z][A-Z0-9_/\-\s]{2,38}[:：=]\s*", cleaned))
            if not is_meta_kv:
                clean_lines.append(cleaned)

    joined = "\n\n".join(clean_lines).strip()
    if part_letter and not is_cjk_doc:
        joined = ensure_part_headings_for_stage(joined, part_letter)
    return joined


def trim_japanese_to_max_pure_chars(text: str, max_pure_chars: int = 24800) -> str:
    """Nếu 1 Stage vượt quá trần ký tự, cắt gọn tại dấu chấm câu gần nhất mà vẫn bảo toàn các nhãn [PART N]."""
    if pure_char_count(text) <= max_pure_chars:
        return text
    if not any("\u3040" <= ch <= "\u9fff" for ch in (text or "")):
        # Không cắt cơ học văn bản es-MX/en-US vì sẽ làm mất đoạn kết.
        # `_enforce_script_length` sẽ yêu cầu viết gọn lại toàn Stage khi cần.
        return text

    sentences = split_japanese_script(text)
    kept: List[str] = []
    running = 0
    for s in sentences:
        c = pure_char_count(s)
        if running + c > max_pure_chars and running >= 13334:
            break
        kept.append(s)
        running += c
    return "\n".join(kept)


# ==============================================================================
# 5. ĐỘNG CƠ CHẠY DÂY CHUYỀN ADAS (STEP 2 -> STEP 3 -> STEP 4 A/B/C -> STEP 5 -> STEP 6)
# ==============================================================================
class ADASScriptEngine:
    """
    Quản lý danh sách Ý tưởng/Tiêu đề đã lưu và tự động điều phối 3 Tài khoản ChatGPT Web
    chạy từ STEP 2 -> STEP 6, sau đó đẩy thẳng sang ProductionPipeline để xuất Video.
    """

    def __init__(self, root_dir: Path, video_pipeline: Any = None):
        self.root_dir = Path(root_dir).resolve()
        if self.root_dir.name.lower() == "app":
            self.root_dir = self.root_dir.parent
        self.video_pipeline = video_pipeline
        self.ideas_file = self.root_dir / "config" / "saved_ideas.json"
        self.step2_template_file = self.root_dir / "step2_prompt_template.txt"
        self.projects_dir = self.root_dir / "projects"
        self.final_video_dir = self.projects_dir
        self.ssd_staging_dir = (
            Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            / "StudioTongHop_Mexico"
            / "SSD_Render_Staging"
        )
        self.use_ssd_staging = True

        self.lock = threading.Lock()
        self.ideas_io_lock = threading.RLock()
        self._thumb_locks_guard = threading.Lock()
        self._thumb_locks_by_id: Dict[str, threading.RLock] = {}
        self._thumb_session_attempted_ids: set = set()
        self._disk_sync_in_progress = False
        self.is_running = False
        self.should_stop = False
        self.listeners: List[Callable[[Dict[str, Any]], None]] = []

        self._load_storage_paths_config()

        self.state: Dict[str, Any] = {
            "status": "idle",
            "current_ma_id": None,
            "current_step": "Sẵn sàng",
            "progress": 0.0,
            "message": "Sẵn sàng nhận Tiêu đề nháp & Tóm tắt để chạy Step 2 -> Step 6.",
            "logs": [],
        }

        if self.video_pipeline and hasattr(
            self.video_pipeline, "set_job_status_callback"
        ):
            try:
                self.video_pipeline.set_job_status_callback(
                    self._on_video_pipeline_job_update
                )
            except Exception:
                pass

        self._sync_projects_disk_state()

    def _get_project_thumb_lock(self, ma_id: str) -> threading.RLock:
        """Khóa riêng theo từng `ma_id` để ngăn hai luồng vẽ trùng Thumbnail cho cùng 1 kịch bản."""
        key = str(ma_id or "").strip() or "_default"
        with self._thumb_locks_guard:
            lk = self._thumb_locks_by_id.get(key)
            if lk is None:
                lk = threading.RLock()
                self._thumb_locks_by_id[key] = lk
            return lk

    def _on_video_pipeline_job_update(
        self,
        ma_id: str,
        status: str,
        step_desc: str,
        extra: Optional[Dict[str, Any]] = None,
    ):
        """Nhận thông báo trực tiếp từ ProductionPipeline khi dự án đang tạo Voice / Render MP4 / Hoàn tất."""
        now_ts = time.time()
        if not hasattr(self, "_vp_job_update_tracker") or not isinstance(
            getattr(self, "_vp_job_update_tracker", None), dict
        ):
            self._vp_job_update_tracker = {}
        prev_st, prev_ts = self._vp_job_update_tracker.get(ma_id, ("", 0.0))

        # Tránh bão I/O ổ cứng (ghi đè saved_ideas.json + quét 300 thư mục liên tục mỗi giây) khi đang ở trạng thái trung gian VIDEO_RENDERING
        is_status_transition = (status != prev_st) or (
            status in ("COMPLETED_VIDEO", "VOICE_DONE", "ERROR_VIDEO", "ERROR", "SCRIPT_DONE")
        )
        if (
            not is_status_transition
            and status == "VIDEO_RENDERING"
            and (now_ts - prev_ts) < 20.0
        ):
            return

        self._vp_job_update_tracker[ma_id] = (status, now_ts)
        fields: Dict[str, Any] = {"status": status, "current_step": step_desc}
        if status == "COMPLETED_VIDEO":
            fields["has_video_mp4"] = True
        elif status in (
            "ERROR_VIDEO",
            "VIDEO_RENDERING",
            "VIDEO_QUEUED",
            "VOICE_QUEUED",
            "VOICE_DONE",
            "SCRIPT_DONE",
        ):
            fields["has_video_mp4"] = False
        if status == "VOICE_DONE":
            fields["has_voice"] = True
        if extra:
            if extra.get("video_path") and status == "COMPLETED_VIDEO":
                fields["has_video_mp4"] = True
                fields["video_mp4_path"] = str(extra["video_path"])
            if extra.get("has_voice") is not None:
                fields["has_voice"] = bool(extra["has_voice"])
            if extra.get("voice_duration_sec") is not None:
                fields["voice_duration_sec"] = extra["voice_duration_sec"]
            if extra.get("error"):
                fields["last_error"] = str(extra["error"])
        self._update_idea_record(ma_id, **fields)
        if is_status_transition:
            self._emit(
                current_ma_id=ma_id,
                current_step=step_desc,
                message=f"[{ma_id}] {step_desc}",
            )

    def subscribe(self, cb: Callable[[Dict[str, Any]], None]):
        self.listeners.append(cb)

    def _emit(self, **kwargs):
        with self.lock:
            for k, v in kwargs.items():
                self.state[k] = v
            msg = kwargs.get("message")
            curr_id = kwargs.get("current_ma_id") or self.state.get("current_ma_id")
            if msg:
                ts = time.strftime("%H:%M:%S")
                log_line = f"[{ts}] {msg}"
                logs = self.state.setdefault("logs", [])
                if not logs or logs[-1] != log_line:
                    logs.append(log_line)
                    if len(logs) > 120:
                        self.state["logs"] = logs[-120:]
            snapshot = dict(self.state)

        if msg:
            st = str(kwargs.get("status", "")).lower()
            if st == "error" or "❌" in msg:
                log_error("SCRIPT", msg, project_id=curr_id)
            elif "⚠️" in msg:
                log_warn("SCRIPT", msg, project_id=curr_id)
            else:
                log_info("SCRIPT", msg, project_id=curr_id)

        for cb in self.listeners:
            try:
                cb({"type": "adas_update", "adas_state": snapshot})
            except Exception:
                pass

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            return dict(self.state)

    def get_machine_code(self) -> str:
        cfg = get_machine_code_config(self.root_dir)
        return normalize_machine_code(cfg.get("machine_code"))

    def set_machine_code(self, raw_code: str) -> Dict[str, Any]:
        saved = save_machine_code_config(raw_code, self.root_dir)
        mc = saved["machine_code"]
        max_stt, _ = self._load_idea_id_counter_state()
        next_seq = max_stt + 1
        return {
            "machine_code": mc,
            "next_seq": next_seq,
            "preview_ids": {
                "padre_mx": format_project_ma_id(mc, "padre_mx", next_seq),
                "homeless": format_project_ma_id(mc, "homeless", next_seq),
                "mafia": format_project_ma_id(mc, "mafia", next_seq),
            },
            "updated_at": saved.get("updated_at", ""),
        }

    def get_step2_template(self) -> str:
        if self.step2_template_file.exists():
            try:
                return self.step2_template_file.read_text(encoding="utf-8")
            except Exception:
                pass
        return DEFAULT_STEP2_PROMPT_TEMPLATE

    def save_step2_template(self, template_text: str) -> str:
        clean = (template_text or "").strip() or DEFAULT_STEP2_PROMPT_TEMPLATE
        self.step2_template_file.write_text(clean, encoding="utf-8")
        return clean

    def _get_persistent_appdata_dir(self) -> Path:
        base = (
            Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            / "StudioTongHop_Mexico"
        )
        try:
            base.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return base

    def _normalize_projects_folder_path(self, raw_path: str) -> Path:
        cand = Path(str(raw_path).strip()).resolve()
        if cand.exists() and cand.is_dir():
            sub_projects = cand / "projects"
            if sub_projects.exists() and sub_projects.is_dir():
                has_direct_proj = False
                try:
                    for d in cand.iterdir():
                        if d.is_dir() and d.name.lower() != "projects":
                            if (
                                (d / "idea_info.json").exists()
                                or (d / "script_clean.txt").exists()
                                or (d / "part_a.txt").exists()
                                or (d / "renders").exists()
                            ):
                                has_direct_proj = True
                                break
                except Exception:
                    pass
                if not has_direct_proj:
                    return sub_projects.resolve()
        return cand

    def _migrate_misplaced_voice_assets_from_final_dir(self):
        """
        Đảm bảo thư mục Nơi Chứa Video Cuối (`final_video_dir` / `VIDEO XONG`) CHỈ chứa các dự án đã hoàn thiện Video MP4,
        và toàn bộ file Voice (`assets/`) luôn nằm tại Folder Project đã chọn (`projects_dir`).
        """
        try:
            f_dir = getattr(self, "final_video_dir", None)
            p_dir = getattr(self, "projects_dir", None)
            if not f_dir or not p_dir:
                return
            f_root = Path(f_dir).resolve()
            p_root = Path(p_dir).resolve()
            ignore_names = {
                "renders",
                "assets",
                "sentences",
                "stook",
                "ssd_render_staging",
                "__pycache__",
            }

            # Dọn dẹp các bản lưu trùng lặp và folder con renders/ bên trong Folder Project (p_root)
            if p_root.exists():
                for p_sub in list(p_root.iterdir()):
                    if (
                        not p_sub.is_dir()
                        or p_sub.name.lower() in ignore_names
                        or p_sub.name.startswith(".")
                        or p_sub.name.startswith("_")
                    ):
                        continue
                    mid = p_sub.name.strip()
                    p_renders = p_sub / "renders"
                    if p_renders.exists() and p_renders.is_dir():
                        try:
                            for fn_up in (
                                f"{mid}_master.mp4",
                                f"{mid}_KICH_BAN.txt",
                                f"{mid}_SEO.txt",
                                f"{mid}_THUMBNAIL.png",
                                f"{mid}.srt",
                                f"{mid}_TIMESTAMPS.txt",
                                "THUMBNAIL.png",
                                "THUMBNAIL-NENXANH.png",
                            ):
                                r_f = p_renders / fn_up
                                d_f = p_sub / fn_up
                                if r_f.exists() and not d_f.exists():
                                    shutil.copy2(r_f, d_f)
                        except Exception:
                            pass

            if f_root == p_root or not f_root.exists():
                return
            for sub in list(f_root.iterdir()):
                if (
                    not sub.is_dir()
                    or sub.name.lower() in ignore_names
                    or sub.name.startswith(".")
                    or sub.name.startswith("_")
                ):
                    continue
                mid = sub.name.strip()
                target_proj = p_root / mid
                misplaced_assets = sub / "assets"
                if misplaced_assets.exists() and misplaced_assets.is_dir():
                    try:
                        dest_assets = target_proj / "assets"
                        dest_assets.mkdir(parents=True, exist_ok=True)
                        for item in list(misplaced_assets.iterdir()):
                            dest_it = dest_assets / item.name
                            if item.is_dir():
                                shutil.copytree(item, dest_it, dirs_exist_ok=True)
                            elif (
                                not dest_it.exists()
                                or item.stat().st_size > dest_it.stat().st_size
                            ):
                                shutil.copy2(item, dest_it)
                    except Exception:
                        pass

                # Chuyển các file kịch bản / thông tin dự án về Folder Project nếu bên Folder Project chưa có
                for fn in (
                    "script_clean.txt",
                    "script.txt",
                    "idea_info.json",
                    "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                    "step2_title_thumbnail.txt",
                    "part_a.txt",
                    "part_b.txt",
                    "part_c.txt",
                ):
                    src_f = sub / fn
                    if src_f.exists():
                        try:
                            target_proj.mkdir(parents=True, exist_ok=True)
                            dst_f = target_proj / fn
                            if (
                                not dst_f.exists()
                                or src_f.stat().st_size > dst_f.stat().st_size
                            ):
                                shutil.copy2(src_f, dst_f)
                        except Exception:
                            pass

                # Nếu trong thư mục con ở VIDEO XONG có renders/ hoặc các file trùng lặp -> Gom gọn đúng 6 file trực tiếp vào <final_video_dir>/<mid>/
                mp4_in_renders = sub / "renders" / f"{mid}_master.mp4"
                mp4_direct = sub / f"{mid}_master.mp4"
                if (
                    mp4_in_renders.exists()
                    and mp4_in_renders.stat().st_size > 1_000_000
                    and not mp4_direct.exists()
                ):
                    try:
                        shutil.move(str(mp4_in_renders), str(mp4_direct))
                    except Exception:
                        pass

                has_finished_mp4 = (
                    mp4_direct.exists() and mp4_direct.stat().st_size > 1_000_000
                ) or (
                    mp4_in_renders.exists()
                    and mp4_in_renders.stat().st_size > 1_000_000
                )
                if has_finished_mp4:
                    try:
                        # 2 : Kịch bản
                        kb_dst = sub / f"{mid}_KICH_BAN.txt"
                        if not kb_dst.exists():
                            for kb_src in (
                                sub / "renders" / f"{mid}_KICH_BAN.txt",
                                sub / "script_clean.txt",
                                target_proj / "script_clean.txt",
                                target_proj / f"{mid}_KICH_BAN.txt",
                            ):
                                if kb_src.exists():
                                    shutil.copy2(kb_src, kb_dst)
                                    break
                        # 3 : SEO
                        seo_dst = sub / f"{mid}_SEO.txt"
                        if not seo_dst.exists():
                            for seo_src in (
                                sub / "renders" / f"{mid}_SEO.txt",
                                sub / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                                target_proj / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                                target_proj / f"{mid}_SEO.txt",
                            ):
                                if seo_src.exists():
                                    shutil.copy2(seo_src, seo_dst)
                                    break
                        # 4 : Thumbnail
                        th_dst = sub / f"{mid}_THUMBNAIL.png"
                        if not th_dst.exists():
                            for th_src in (
                                sub / "THUMBNAIL.png",
                                sub / f"{mid}_THUMBNAIL_1.png",
                                sub / "renders" / f"{mid}_THUMBNAIL.png",
                                sub / "renders" / "THUMBNAIL.png",
                                sub / "renders" / f"{mid}_THUMBNAIL_1.png",
                                target_proj / "THUMBNAIL.png",
                                target_proj / f"{mid}_THUMBNAIL.png",
                            ):
                                if th_src.exists() and th_src.stat().st_size > 2_000:
                                    shutil.copy2(th_src, th_dst)
                                    break
                        # 5 : SRT
                        srt_dst = sub / f"{mid}.srt"
                        if not srt_dst.exists():
                            for srt_src in (
                                sub / "subtitles.srt",
                                sub / "renders" / f"{mid}.srt",
                                sub / "renders" / "subtitles.srt",
                                target_proj / "assets" / "subtitles.srt",
                            ):
                                if srt_src.exists():
                                    shutil.copy2(srt_src, srt_dst)
                                    break
                        # 6 : Timestamps
                        ts_dst = sub / f"{mid}_TIMESTAMPS.txt"
                        if not ts_dst.exists():
                            for ts_src in (
                                sub / "TIMESTAMPS.txt",
                                sub / "renders" / f"{mid}_TIMESTAMPS.txt",
                                sub / "renders" / "TIMESTAMPS.txt",
                                target_proj / "assets" / "TIMESTAMPS.txt",
                                target_proj / "TIMESTAMPS.txt",
                            ):
                                if ts_src.exists():
                                    shutil.copy2(ts_src, ts_dst)
                                    break

                        # Không tự ý xóa file hay thư mục con bên trong final_video_dir (ngăn 100% rủi ro mất dữ liệu người dùng)
                    except Exception:
                        pass
                # Tuyệt đối không xóa `sub` ở final_video_dir trong tác vụ nền!
        except Exception:
            pass

    def _sync_storage_paths_to_pipeline(self):
        if self.video_pipeline is not None:
            try:
                self.video_pipeline.projects_dir = self.projects_dir
                self.video_pipeline.default_projects_dir = self.projects_dir
                self.video_pipeline.final_video_dir = self.final_video_dir
                self.video_pipeline.ssd_staging_dir = self.ssd_staging_dir
                self.video_pipeline.use_ssd_staging = self.use_ssd_staging
            except Exception:
                pass
        try:
            for root_sp in (
                self.root_dir / "config" / "storage_paths.json",
                self.root_dir / "app" / "storage_paths.json",
            ):
                if root_sp.parent.exists():
                    root_sp.write_text(
                        json.dumps(
                            {
                                "projects_dir": str(self.projects_dir),
                                "final_video_dir": str(self.final_video_dir),
                                "ssd_staging_dir": str(self.ssd_staging_dir),
                                "use_ssd_staging": bool(self.use_ssd_staging),
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
        except Exception:
            pass
        threading.Thread(
            target=self._migrate_misplaced_voice_assets_from_final_dir, daemon=True
        ).start()

    def _load_storage_paths_config(self):
        """
        Khôi phục cấu hình 3 đường dẫn lưu trữ từ `%LOCALAPPDATA%\\Drama_Nhat_Studio\\storage_paths.json` và `config.json`:
        1. `projects_dir`: Folder Project (Nơi chứa các folder dự án P01, P02..., kịch bản, thumbnail, SEO).
        2. `final_video_dir`: Nơi Chứa Video Cuối (Ổ lưu MP4 hoàn chỉnh sau khi Render trên SSD xong).
        3. `ssd_staging_dir`: Ổ SSD Render Tạm (Scratch Disk NVMe tốc độ cao).
        """
        appdata_dir = self._get_persistent_appdata_dir()
        sp_file = appdata_dir / "storage_paths.json"
        cfg_file = self.root_dir / "config" / "config.json"

        raw_cfg: Dict[str, Any] = {}
        for fp in (cfg_file, sp_file):
            if fp.exists():
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        raw_cfg.update(data)
                except Exception:
                    pass

        default_proj = (self.root_dir / "projects").resolve()
        proj_str = str(raw_cfg.get("projects_dir") or "").strip()
        if proj_str:
            try:
                self.projects_dir = self._normalize_projects_folder_path(proj_str)
            except Exception:
                self.projects_dir = default_proj
        else:
            self.projects_dir = default_proj

        final_str = str(raw_cfg.get("final_video_dir") or "").strip()
        if final_str:
            try:
                self.final_video_dir = Path(final_str).resolve()
            except Exception:
                self.final_video_dir = self.projects_dir
        else:
            self.final_video_dir = self.projects_dir

        ssd_str = str(raw_cfg.get("ssd_staging_dir") or "").strip()
        default_ssd = appdata_dir / "SSD_Render_Staging"
        if ssd_str:
            try:
                self.ssd_staging_dir = Path(ssd_str).resolve()
            except Exception:
                self.ssd_staging_dir = default_ssd
        else:
            self.ssd_staging_dir = default_ssd

        self.use_ssd_staging = bool(raw_cfg.get("use_ssd_staging", True))

        for d_path in (self.projects_dir, self.final_video_dir, self.ssd_staging_dir):
            try:
                d_path.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

        # Nếu dùng chung thư mục mặc định root_dir/projects thì giữ saved_ideas.json, đồng thời lưu bản index trong projects_dir
        local_idx = self.projects_dir / "_saved_ideas_index.json"
        root_idx = self.root_dir / "config" / "saved_ideas.json"
        if self.projects_dir.resolve() == default_proj:
            self.ideas_file = root_idx
            if root_idx.exists() and not local_idx.exists():
                try:
                    shutil.copy2(root_idx, local_idx)
                except Exception:
                    pass
        else:
            self.ideas_file = local_idx

        self._sync_storage_paths_to_pipeline()

    def get_storage_paths(self) -> Dict[str, Any]:
        if not hasattr(self, "final_video_dir") or self.final_video_dir is None:
            self._load_storage_paths_config()
        try:
            is_sep = self.final_video_dir.resolve() != self.projects_dir.resolve()
        except Exception:
            is_sep = False
        link_info = self._inspect_path_link_safety(
            self.projects_dir, check_external=True
        )
        return {
            "projects_dir": str(self.projects_dir),
            "final_video_dir": str(self.final_video_dir),
            "ssd_staging_dir": str(self.ssd_staging_dir),
            "use_ssd_staging": bool(getattr(self, "use_ssd_staging", True)),
            "is_separate_final_dir": is_sep,
            "projects_dir_is_linked_external": bool(
                link_info.get("is_protected_link")
            ),
            "projects_dir_link_reasons": list(link_info.get("reasons") or []),
        }

    def set_storage_paths(
        self,
        projects_dir: Optional[str] = None,
        final_video_dir: Optional[str] = None,
        ssd_staging_dir: Optional[str] = None,
        use_ssd_staging: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Cập nhật đường dẫn Folder Project (`projects_dir`), Nơi Chứa Video Cuối (`final_video_dir`) và Ổ SSD Render Tạm (`ssd_staging_dir`).
        Tự động lưu cấu hình và quét nạp ngay 100% dự án + trạng thái MP4 từ các thư mục vừa chọn!
        """
        if not hasattr(self, "final_video_dir") or self.final_video_dir is None:
            self._load_storage_paths_config()

        old_proj = self.projects_dir.resolve()
        old_final = self.final_video_dir.resolve()
        was_same = old_proj == old_final

        if projects_dir is not None and str(projects_dir).strip():
            self.projects_dir = self._normalize_projects_folder_path(
                str(projects_dir).strip()
            )
            if was_same and (
                final_video_dir is None or not str(final_video_dir).strip()
            ):
                self.final_video_dir = self.projects_dir

        if final_video_dir is not None and str(final_video_dir).strip():
            self.final_video_dir = Path(str(final_video_dir).strip()).resolve()

        if ssd_staging_dir is not None and str(ssd_staging_dir).strip():
            self.ssd_staging_dir = Path(str(ssd_staging_dir).strip()).resolve()

        if use_ssd_staging is not None:
            self.use_ssd_staging = bool(use_ssd_staging)

        for d_path in (self.projects_dir, self.final_video_dir, self.ssd_staging_dir):
            try:
                d_path.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

        default_proj = (self.root_dir / "projects").resolve()
        if self.projects_dir.resolve() == default_proj:
            self.ideas_file = self.root_dir / "config" / "saved_ideas.json"
        else:
            self.ideas_file = self.projects_dir / "_saved_ideas_index.json"

        payload = {
            "projects_dir": str(self.projects_dir),
            "final_video_dir": str(self.final_video_dir),
            "ssd_staging_dir": str(self.ssd_staging_dir),
            "use_ssd_staging": bool(self.use_ssd_staging),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        sp_file = self._get_persistent_appdata_dir() / "storage_paths.json"
        try:
            sp_file.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

        cfg_file = self.root_dir / "config" / "config.json"
        try:
            cfg = (
                json.loads(cfg_file.read_text(encoding="utf-8"))
                if cfg_file.exists()
                else {}
            )
            cfg.update(payload)
            cfg["output_dir"] = str(self.final_video_dir)
            cfg_file.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

        self._sync_storage_paths_to_pipeline()
        restore_res = self.restore_scripts_from_disk()
        log_info(
            "SYSTEM",
            f"📂 Đã cập nhật đường dẫn lưu trữ: Folder Project=[{self.projects_dir}] | Nơi Chứa Video Cuối=[{self.final_video_dir}] | SSD Render=[{self.ssd_staging_dir} ({'BẬT' if self.use_ssd_staging else 'TẮT'})]",
        )
        res = self.get_storage_paths()
        if isinstance(restore_res, dict):
            res.update(restore_res)
        res["restore_summary"] = restore_res
        return res

    def _get_effective_project_dir(self, ma_id: str) -> Path:
        """Trả về thư mục dự án trên `projects_dir` (ưu tiên) hoặc `final_video_dir` nếu dự án nằm ở thư mục video cuối."""
        p_main = self.projects_dir / ma_id
        if p_main.exists():
            return p_main
        f_dir = getattr(self, "final_video_dir", None)
        if f_dir:
            p_final = Path(f_dir) / ma_id
            if p_final.exists():
                return p_final
        return p_main

    def resolve_project_mp4_path(self, ma_id: str) -> Optional[Path]:
        """
        Tìm chính xác đường dẫn file `{ma_id}_master.mp4` dù file nằm ở:
        1. `final_video_dir/{ma_id}/{ma_id}_master.mp4` (Cấu trúc chuẩn 6 file trực tiếp trong folder Mã)
        2. `final_video_dir/{ma_id}/renders/{ma_id}_master.mp4` (Tương thích ngược)
        3. `projects_dir/{ma_id}/{ma_id}_master.mp4` hoặc `projects_dir/{ma_id}/renders/{ma_id}_master.mp4`
        4. Đường dẫn được ghi trong `projects_dir/{ma_id}/video_location.json`
        """
        candidates: List[Path] = []
        f_dir = getattr(self, "final_video_dir", None)
        if f_dir:
            f_path = Path(f_dir)
            candidates.extend(
                [
                    f_path / ma_id / f"{ma_id}_master.mp4",
                    f_path / ma_id / "renders" / f"{ma_id}_master.mp4",
                    f_path / f"{ma_id}_master.mp4",
                    f_path / "renders" / f"{ma_id}_master.mp4",
                ]
            )
        p_dir = self.projects_dir / ma_id
        candidates.extend(
            [
                p_dir / f"{ma_id}_master.mp4",
                p_dir / "renders" / f"{ma_id}_master.mp4",
            ]
        )
        for loc_file in (
            p_dir / "video_location.json",
            p_dir / "renders" / "video_location.json",
        ):
            if loc_file.exists():
                try:
                    loc_data = json.loads(loc_file.read_text(encoding="utf-8"))
                    vp_str = str(loc_data.get("video_mp4_path") or "").strip()
                    if vp_str:
                        candidates.insert(0, Path(vp_str))
                except Exception:
                    pass

        seen: set[str] = set()
        for c in candidates:
            cs = str(c)
            if cs in seen:
                continue
            seen.add(cs)
            try:
                if c.exists() and c.is_file() and c.stat().st_size > 0:
                    return c
            except Exception:
                pass
        return None

    def _list_all_existing_project_ids_on_disk(
        self, include_final_video_dir: bool = False
    ) -> Dict[str, Path]:
        """
        Quét thư mục `projects_dir` (Folder Project) để trả về bảng ánh xạ `{ma_id: project_dir}`.
        Khi `include_final_video_dir=True` (dùng cho bộ đếm STT không trùng mã), quét thêm cả `final_video_dir`
        ở chế độ chỉ đọc (tuyệt đối không xóa bất kỳ thư mục/file nào bên folder xuất ra video).
        """
        found: Dict[str, Path] = {}
        ignore_names = {
            "renders",
            "assets",
            "sentences",
            "stook",
            "ssd_render_staging",
            "__pycache__",
        }

        def _natural_dir_sort_key(d: Path):
            nm = d.name.strip()
            seq = extract_ma_id_sequence(nm)
            return (0 if seq > 0 else 1, seq, nm.lower())

        if include_final_video_dir:
            f_dir = getattr(self, "final_video_dir", None)
            if f_dir and Path(f_dir).exists():
                try:
                    f_path = Path(f_dir)
                    if f_path.resolve() != self.projects_dir.resolve():
                        for d in sorted(f_path.iterdir(), key=_natural_dir_sort_key):
                            if d.is_dir():
                                nm = d.name.strip()
                                if (
                                    nm
                                    and not nm.startswith(".")
                                    and not nm.startswith("_")
                                    and nm.lower() not in ignore_names
                                ):
                                    found[nm] = d
                            elif d.is_file() and d.name.endswith("_master.mp4"):
                                mid_mp4 = d.name[: -len("_master.mp4")].strip()
                                if mid_mp4 and mid_mp4 not in found:
                                    found[mid_mp4] = f_path
                except Exception:
                    pass

        if self.projects_dir.exists():
            try:
                for d in sorted(self.projects_dir.iterdir(), key=_natural_dir_sort_key):
                    if d.is_dir():
                        nm = d.name.strip()
                        if (d / ".deleted_by_user").exists():
                            self._mark_ids_deleted([nm])
                            continue
                        if (
                            nm
                            and not nm.startswith(".")
                            and not nm.startswith("_")
                            and nm.lower() not in ignore_names
                        ):
                            found[nm] = d
            except Exception:
                pass
        return found

    def _load_deleted_ids(self) -> set[str]:
        """Đọc danh sách các mã dự án/tiêu đề mà người dùng đã chủ động xóa để không bao giờ tự load lại khi bật app."""
        deleted: set[str] = set()
        for fp in (
            self.root_dir / "config" / "deleted_ideas.json",
            self._get_persistent_appdata_dir() / "deleted_ideas.json",
        ):
            if fp.exists():
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        deleted.update(str(x).strip() for x in data if x)
                except Exception:
                    pass
        return deleted

    def _save_deleted_ids(self, deleted_set: set[str]):
        payload = json.dumps(sorted(deleted_set), ensure_ascii=False, indent=2)
        for fp in (
            self.root_dir / "config" / "deleted_ideas.json",
            self._get_persistent_appdata_dir() / "deleted_ideas.json",
        ):
            try:
                fp.write_text(payload, encoding="utf-8")
            except Exception:
                pass

    def _mark_ids_deleted(self, ma_ids: List[str]):
        cur = self._load_deleted_ids()
        for mid in ma_ids:
            m = (mid or "").strip()
            if m:
                cur.add(m)
        self._save_deleted_ids(cur)

    def _unmark_ids_deleted(self, ma_ids: List[str]):
        cur = self._load_deleted_ids()
        changed = False
        for mid in ma_ids:
            m = (mid or "").strip()
            if m in cur:
                cur.discard(m)
                changed = True
        if changed:
            self._save_deleted_ids(cur)

    def _get_idea_counter_files(self) -> List[Path]:
        files = [
            self.root_dir / "config" / "idea_id_counter.json",
            self._get_persistent_appdata_dir() / "idea_id_counter.json",
        ]
        if getattr(self, "projects_dir", None):
            files.append(Path(self.projects_dir) / "_idea_id_counter.json")
        return files

    def _load_idea_id_counter_state(
        self, extra_ids: Optional[List[str]] = None
    ) -> Tuple[int, set[str]]:
        """
        Đọc bộ đếm Mã Tiêu Đề (STT) lũy tiến vĩnh viễn:
        - Luôn lấy giá trị lớn nhất từng được cấp phát trên máy (kể cả các mã đã xóa).
        - Đảm bảo khi thêm tiêu đề mới, mã luôn tăng lên tiếp nối và KHÔNG BAO GIỜ trùng lặp với bất kỳ mã nào trước đó.
        """
        max_id = 0
        used_ids: set[str] = set()
        for fp in self._get_idea_counter_files():
            if fp.exists():
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        lid = int(data.get("last_id", 0) or 0)
                        if lid > max_id:
                            max_id = lid
                        for x in data.get("used_ids", []):
                            sx = str(x).strip()
                            if sx:
                                used_ids.add(sx)
                                seq_v = extract_ma_id_sequence(sx)
                                if seq_v > max_id:
                                    max_id = seq_v
                except Exception:
                    pass

        for sx in self._load_deleted_ids():
            s = str(sx).strip()
            if s:
                used_ids.add(s)
                seq_v = extract_ma_id_sequence(s)
                if seq_v > max_id:
                    max_id = seq_v

        for sx in self._list_all_existing_project_ids_on_disk(
            include_final_video_dir=True
        ).keys():
            s = str(sx).strip()
            if s:
                used_ids.add(s)
                seq_v = extract_ma_id_sequence(s)
                if seq_v > max_id:
                    max_id = seq_v

        if extra_ids:
            for sx in extra_ids:
                s = str(sx).strip()
                if s:
                    used_ids.add(s)
                    seq_v = extract_ma_id_sequence(s)
                    if seq_v > max_id:
                        max_id = seq_v

        return max_id, used_ids

    def _save_idea_id_counter_state(
        self, max_id: int, used_ids: Optional[set[str]] = None
    ) -> int:
        """Lưu lại mốc Mã Tiêu Đề lớn nhất và tập hợp toàn bộ mã đã cấp phát để không bao giờ cấp trùng."""
        cur_max, cur_used = self._load_idea_id_counter_state(
            list(used_ids) if used_ids else None
        )
        if int(max_id or 0) > cur_max:
            cur_max = int(max_id)
        for sx in list(cur_used):
            seq_v = extract_ma_id_sequence(sx)
            if seq_v > cur_max:
                cur_max = seq_v
        payload = json.dumps(
            {
                "last_id": int(cur_max),
                "used_ids": sorted(
                    cur_used,
                    key=lambda x: (
                        0 if extract_ma_id_sequence(str(x)) > 0 else 1,
                        extract_ma_id_sequence(str(x)),
                        str(x),
                    ),
                ),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            },
            ensure_ascii=False,
            indent=2,
        )
        for fp in self._get_idea_counter_files():
            try:
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(payload, encoding="utf-8")
            except Exception:
                pass
        return cur_max

    def _inspect_path_link_safety(
        self, target_path: Path, check_external: bool = True
    ) -> Dict[str, Any]:
        """
        Kiểm tra toàn diện xem đường dẫn có liên kết local / thư mục ngoài / mạng LAN / đồng bộ đám mây /
        Symlink / Windows Junction (Reparse Point) hay không.
        Nếu thuộc bất kỳ nhóm nào -> BẮT BUỘC KHÓA BẢO VỆ (cấm tuyệt đối xóa dữ liệu bên trong).
        """
        reasons: List[str] = []
        raw_str = str(target_path)
        norm_str = raw_str.replace("/", "\\")

        # 1. Đường dẫn mạng UNC (\\MayKhac\Share\...) hoặc ổ mạng ánh xạ (DRIVE_REMOTE)
        is_network = norm_str.startswith("\\\\")
        if not is_network and os.name == "nt":
            try:
                drive, _ = os.path.splitdrive(os.path.abspath(raw_str))
                if drive:
                    drive_root = drive + "\\"
                    # DRIVE_REMOTE = 4
                    if ctypes.windll.kernel32.GetDriveTypeW(drive_root) == 4:
                        is_network = True
            except Exception:
                pass
        if is_network:
            reasons.append("Mạng LAN / Ổ đĩa chia sẻ từ xa (UNC/Remote)")

        # 2. Symlink / Windows Junction / Mount Point (FILE_ATTRIBUTE_REPARSE_POINT = 0x400) trên chính đường dẫn hoặc thư mục cha
        is_reparse = False
        try:
            cur: Optional[Path] = Path(raw_str)
            visited: set[str] = set()
            while cur is not None:
                c_str = str(cur)
                if c_str in visited:
                    break
                visited.add(c_str)
                if cur.is_symlink() or os.path.islink(c_str):
                    is_reparse = True
                    break
                if os.name == "nt" and cur.exists():
                    attrs = ctypes.windll.kernel32.GetFileAttributesW(c_str)
                    if attrs != -1 and (attrs & 0x400):
                        is_reparse = True
                        break
                parent = cur.parent
                if parent == cur:
                    break
                cur = parent
        except Exception:
            pass
        if is_reparse:
            reasons.append("Liên kết Symlink / Junction / Reparse Point")

        # 3. Thư mục đồng bộ qua mạng/máy khác (OneDrive, Google Drive, Syncthing, Dropbox, Nextcloud, iCloud...)
        is_synced = False
        sync_tokens = (
            "onedrive",
            "google drive",
            "googledrive",
            "drivefs",
            "dropbox",
            "icloud",
            "syncthing",
            "nextcloud",
            "owncloud",
            "megasync",
            "pcloud",
            "zalo received",
        )
        try:
            check_parts = [p.lower() for p in Path(os.path.abspath(raw_str)).parts]
            if any(any(tok in part for tok in sync_tokens) for part in check_parts):
                is_synced = True
            if not is_synced:
                # Kiểm tra file dấu hiệu Syncthing/Dropbox ở các cấp cha
                probe = Path(os.path.abspath(raw_str))
                for _ in range(5):
                    if (
                        (probe / ".stfolder").exists()
                        or (probe / ".dropbox").exists()
                        or (probe / ".owncloudsync.log").exists()
                    ):
                        is_synced = True
                        break
                    if probe.parent == probe:
                        break
                    probe = probe.parent
        except Exception:
            pass
        if is_synced:
            reasons.append("Thư mục đồng bộ đám mây / P2P giữa các máy")

        # 4. Nằm ngoài thư mục `root_dir/projects` nội bộ của bản app hiện tại (hoặc chính thư mục root_dir/projects là Symlink/Junction!)
        is_external = False
        if check_external:
            try:
                raw_default_internal = self.root_dir / "projects"
                if raw_default_internal.is_symlink() or (
                    os.name == "nt"
                    and raw_default_internal.exists()
                    and (ctypes.windll.kernel32.GetFileAttributesW(str(raw_default_internal)) & 0x400)
                ):
                    is_reparse = True
                    if "Liên kết Symlink / Junction / Reparse Point" not in reasons:
                        reasons.append("Liên kết Symlink / Junction / Reparse Point")
                if getattr(self, "projects_dir", None):
                    raw_proj_dir = Path(self.projects_dir)
                    if raw_proj_dir.is_symlink() or (
                        os.name == "nt"
                        and raw_proj_dir.exists()
                        and (ctypes.windll.kernel32.GetFileAttributesW(str(raw_proj_dir)) & 0x400)
                    ):
                        is_reparse = True
                        if "Liên kết Symlink / Junction / Reparse Point" not in reasons:
                            reasons.append("Liên kết Symlink / Junction / Reparse Point")
                default_internal = raw_default_internal.resolve()
                cand_res = Path(os.path.abspath(raw_str)).resolve()
                is_ssd = False
                if getattr(self, "ssd_staging_dir", None):
                    try:
                        cand_res.relative_to(Path(self.ssd_staging_dir).resolve())
                        is_ssd = True
                    except Exception:
                        is_ssd = False
                if not is_ssd:
                    try:
                        cand_res.relative_to(default_internal)
                    except Exception:
                        is_external = True
            except Exception:
                is_external = True
        if is_external:
            reasons.append("Thư mục ngoài / Liên kết ngoài projects/ mặc định")

        return {
            "is_protected_link": bool(is_network or is_reparse or is_synced or is_external),
            "is_network": is_network,
            "is_reparse": is_reparse,
            "is_synced": is_synced,
            "is_external": is_external,
            "reasons": reasons,
        }

    def _move_path_to_recycle_bin(self, target_path: Path) -> bool:
        """
        Đưa thư mục/file nội bộ vào Thùng Rác Windows (Recycle Bin) qua SHFileOperationW (FOF_ALLOWUNDO),
        tuyệt đối KHÔNG dùng shutil.rmtree xóa vĩnh viễn và KHÔNG đi qua Symlink/Junction.
        """
        if not target_path.exists():
            return True
        if target_path.is_symlink() or os.path.islink(str(target_path)):
            return False
        if os.name == "nt":
            try:
                attrs = ctypes.windll.kernel32.GetFileAttributesW(str(target_path))
                if attrs != -1 and (attrs & 0x400):
                    return False

                class _SHFILEOPSTRUCTW(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", ctypes.c_void_p),
                        ("wFunc", ctypes.c_uint),
                        ("pFrom", ctypes.POINTER(ctypes.c_wchar)),
                        ("pTo", ctypes.c_wchar_p),
                        ("fFlags", ctypes.c_uint16),
                        ("fAnyOperationsAborted", ctypes.c_int),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", ctypes.c_wchar_p),
                    ]

                abs_p = os.path.abspath(str(target_path))
                from_buf = ctypes.create_unicode_buffer(abs_p + "\x00")
                op = _SHFILEOPSTRUCTW()
                op.hwnd = None
                op.wFunc = 3  # FO_DELETE
                op.pFrom = from_buf
                op.pTo = None
                op.fFlags = 0x0040 | 0x0010 | 0x0400 | 0x0004  # FOF_ALLOWUNDO | NOCONFIRMATION | NOERRORUI | SILENT
                op.fAnyOperationsAborted = 0
                op.hNameMappings = None
                op.lpszProgressTitle = None
                res_code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
                return res_code == 0 and not target_path.exists()
            except Exception as e:
                log_warn("SCRIPT", f"⚠️ Không thể đưa vào Thùng Rác ({target_path}): {e}")
                return False
        return False

    def _force_rmtree_path(self, target_path: Path) -> bool:
        """
        Hàm bảo vệ tương thích ngược: từ bản vá an toàn V2.2.8, CẤM tuyệt đối `shutil.rmtree` trên dữ liệu dự án,
        chặn mọi đường dẫn liên kết (ngoài / mạng LAN / Cloud Sync / Symlink-Junction) và chỉ đưa vào Thùng Rác nếu hợp lệ nội bộ.
        """
        if not target_path.exists():
            return True
        safety = self._inspect_path_link_safety(target_path, check_external=True)
        if safety.get("is_protected_link"):
            log_warn(
                "SCRIPT",
                f"🛡️ Đã CHẶN XÓA thư mục được bảo vệ [{target_path}] (Lý do: {', '.join(safety.get('reasons') or [])}).",
            )
            return False
        return self._move_path_to_recycle_bin(target_path)

    def _force_delete_project_folder_and_files(
        self, ma_id: str, delete_from_disk: bool = False
    ) -> List[str]:
        """
        Khi xóa tiêu đề trên App:
        - Mặc định `delete_from_disk=False`: KHÔNG xóa bất kỳ thư mục hay file nào trên ổ đĩa (chỉ gỡ khỏi danh sách App).
        - Khi `delete_from_disk=True`: KHÓA CỨNG bảo vệ mọi thư mục liên kết ngoài / LAN / Cloud Sync / Symlink-Junction
          và mọi thư mục bên trong `final_video_dir`; chỉ đưa thư mục dự án nội bộ (`root_dir/projects/{ma_id}`)
          hoặc staging SSD tạm vào Thùng Rác Windows.
        """
        if not delete_from_disk:
            self._last_protected_link_skips = []
            return []

        target = str(ma_id or "").strip()
        reserved_names = {
            "",
            ".",
            "..",
            "projects",
            "stook",
            "video xong",
            "kho_green",
            "kho_voice",
            "assets",
            "backend",
            "frontend",
            "config",
            "bin",
            "voicestudio",
        }
        if target.lower() in reserved_names:
            return []

        f_dir = getattr(self, "final_video_dir", None)
        f_root_resolved: Optional[Path] = None
        if f_dir:
            try:
                f_root_resolved = Path(f_dir).resolve()
            except Exception:
                f_root_resolved = Path(f_dir)

        p_root_resolved: Optional[Path] = None
        if getattr(self, "projects_dir", None):
            try:
                p_root_resolved = Path(self.projects_dir).resolve()
            except Exception:
                p_root_resolved = Path(self.projects_dir)

        is_separate_final_dir = bool(
            f_root_resolved and p_root_resolved and f_root_resolved != p_root_resolved
        )

        candidates: List[Path] = []
        if getattr(self, "projects_dir", None):
            candidates.append(Path(self.projects_dir) / target)
        if p_root_resolved is not None:
            candidates.extend(
                [
                    p_root_resolved / target,
                    p_root_resolved / "ssd_render_staging" / target,
                ]
            )

        ssd_dir = getattr(self, "ssd_staging_dir", None)
        if ssd_dir:
            try:
                ssd_root = Path(ssd_dir).resolve()
                if not (f_root_resolved and ssd_root == f_root_resolved):
                    candidates.append(ssd_root / target)
            except Exception:
                pass

        deleted_paths: List[str] = []
        skipped_protected: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for cand in candidates:
            try:
                c_res = cand.resolve() if cand.exists() and not cand.is_symlink() else cand
                c_str = str(c_res)
            except Exception:
                c_res = cand
                c_str = str(cand)
            if c_str in seen:
                continue
            seen.add(c_str)
            # Chốt chặn 1: Nếu nằm trong thư mục xuất video riêng (final_video_dir) -> BỎ QUA!
            if is_separate_final_dir and f_root_resolved is not None:
                try:
                    c_res.relative_to(f_root_resolved)
                    continue
                except Exception:
                    pass
            if cand.exists() or cand.is_symlink():
                safety = self._inspect_path_link_safety(cand, check_external=True)
                if safety.get("is_protected_link"):
                    skipped_protected.append(
                        {"path": str(cand), "reasons": safety.get("reasons") or []}
                    )
                    log_warn(
                        "SCRIPT",
                        f"🛡️ KHÓA BẢO VỆ THƯ MỤC LIÊN KẾT: Không xóa [{cand}] trên đĩa ({', '.join(safety.get('reasons') or [])}).",
                        project_id=target,
                    )
                    continue
                if self._move_path_to_recycle_bin(cand):
                    deleted_paths.append(str(cand))

        self._last_protected_link_skips = skipped_protected
        if hasattr(self, "_proj_dir_mtime_cache"):
            self._proj_dir_mtime_cache.pop(target, None)
        if hasattr(self, "_mp4_valid_cache"):
            self._mp4_valid_cache.pop(target, None)

        return deleted_paths

    def _register_and_sync_external_projects(self):
        """
        Lưu đường dẫn thư mục `projects/` hiện tại vào `%LOCALAPPDATA%\\Drama_Nhat_Studio\\projects_dirs_registry.json`.
        Tuyệt đối KHÔNG tự động copy ngầm các thư mục dự án cũ từ thư mục khác sang `projects/` để đảm bảo
        khi người dùng xóa hết folder trong `projects/`, ứng dụng luôn phản ánh đúng 100% trạng thái thực tế của `projects/`.
        """
        appdata_dir = self._get_persistent_appdata_dir()
        reg_file = appdata_dir / "projects_dirs_registry.json"
        known_dirs: List[str] = []
        if reg_file.exists():
            try:
                data = json.loads(reg_file.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    known_dirs = [str(x) for x in data if x]
            except Exception:
                pass

        curr_str = str(self.projects_dir.resolve())
        if curr_str not in known_dirs:
            known_dirs.insert(0, curr_str)
            try:
                reg_file.write_text(
                    json.dumps(known_dirs[:15], ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

    def load_saved_ideas(self) -> List[Dict[str, Any]]:
        with self.ideas_io_lock:
            raw_list: Optional[List[Dict[str, Any]]] = None
            if self.ideas_file.exists():
                try:
                    data = json.loads(self.ideas_file.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        raw_list = data
                except Exception:
                    raw_list = None

            if raw_list is None:
                local_idx = self.projects_dir / "_saved_ideas_index.json"
                if local_idx.exists():
                    try:
                        data = json.loads(local_idx.read_text(encoding="utf-8"))
                        if isinstance(data, list):
                            raw_list = data
                    except Exception:
                        raw_list = None

            if raw_list is None:
                bak_file = (
                    self._get_persistent_appdata_dir() / "saved_ideas_backup.json"
                )
                if bak_file.exists():
                    try:
                        data = json.loads(bak_file.read_text(encoding="utf-8"))
                        if isinstance(data, list):
                            raw_list = data
                    except Exception:
                        raw_list = []

            if raw_list is None:
                raw_list = []

            # Luôn đối chiếu trực tiếp với thư mục `projects_dir` & `final_video_dir` trên ổ cứng:
            existing_dirs = set(self._list_all_existing_project_ids_on_disk().keys())

            filtered_list = [
                it
                for it in raw_list
                if isinstance(it, dict)
                and str(it.get("ma_id", "")).strip() in existing_dirs
            ]
            if len(filtered_list) != len(raw_list):
                self.save_ideas_list(filtered_list)
            return filtered_list

    def save_ideas_list(self, ideas: List[Dict[str, Any]]):
        with self.ideas_io_lock:
            payload = json.dumps(ideas, ensure_ascii=False, indent=2)
            for target_idx in {
                self.ideas_file,
                self.projects_dir / "_saved_ideas_index.json",
                self.root_dir / "config" / "saved_ideas.json",
            }:
                try:
                    target_idx.parent.mkdir(parents=True, exist_ok=True)
                    tmp_file = target_idx.with_suffix(".json.tmp")
                    tmp_file.write_text(payload, encoding="utf-8")
                    os.replace(str(tmp_file), str(target_idx))
                except Exception:
                    try:
                        target_idx.write_text(payload, encoding="utf-8")
                    except Exception:
                        pass
            # Luôn đồng bộ cả khi ideas == [] để khi xóa hết folder trong projects/, bản backup cũng được làm sạch 100%
            try:
                bak_file = (
                    self._get_persistent_appdata_dir() / "saved_ideas_backup.json"
                )
                bak_tmp = bak_file.with_suffix(".json.tmp")
                bak_tmp.write_text(payload, encoding="utf-8")
                os.replace(str(bak_tmp), str(bak_file))
            except Exception:
                pass

    def _sanitize_and_note_script_text(
        self,
        ma_id: str,
        raw_text: str,
        source_label: str = "",
        strip_part_headings: bool = True,
    ) -> Tuple[str, int]:
        """
        Quét, ghi nhận (note) và xóa sạch 100% các dòng [LOCKED_TITLE], SELECTED_TITLE,
        PART A/B/C header, CONTINUITY, ENDING hoặc thẻ XML bị rò rỉ trong kịch bản.
        Khi `strip_part_headings=False` (file Stage `part_a/b/c.txt` và `PMX_FULL_SCRIPT.txt`),
        bảo toàn nguyên vẹn 7 nhãn `[PART 1]..[PART 7]` trên ổ đĩa.
        Trả về `(cleaned_text, removed_lines_count)`.
        """
        if not raw_text:
            return "", 0
        cleaned, removed_lines = strip_leaked_titles_and_metadata(
            raw_text, strip_part_headings=strip_part_headings
        )
        if removed_lines:
            lbl = f" ({source_label})" if source_label else ""
            removed_strs = [
                str(ln[1] if isinstance(ln, (tuple, list)) and len(ln) > 1 else ln)
                for ln in removed_lines
            ]
            sample_preview = " | ".join([s[:55] for s in removed_strs[:2]])
            log_info(
                "SCRIPT",
                f"🛡️ [Agent Kiểm Tra Kịch Bản] Đã ghi nhận & tự động xóa {len(removed_strs)} dòng [LOCKED_TITLE]/Metadata rò rỉ trong [{ma_id}]{lbl}: {sample_preview}",
                project_id=ma_id,
            )
            try:
                p_dir = self._get_effective_project_dir(ma_id)
                assets_d = p_dir / "assets"
                if assets_d.exists():
                    leaked_log_f = assets_d / "leaked_lines_log.json"
                    existing_pool: List[str] = []
                    if leaked_log_f.exists():
                        try:
                            existing_pool = json.loads(
                                leaked_log_f.read_text(
                                    encoding="utf-8", errors="ignore"
                                )
                            )
                        except Exception:
                            existing_pool = []
                    for rs in removed_strs:
                        if rs not in existing_pool:
                            existing_pool.append(rs)
                    leaked_log_f.write_text(
                        json.dumps(existing_pool, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )

                audit_note_file = p_dir / "step5_audit_report.txt"
                note_block = (
                    f"\n[AUTO-CLEAN NOTE — {time.strftime('%Y-%m-%d %H:%M:%S')}]{lbl}: "
                    f"Đã phát hiện và xóa {len(removed_strs)} dòng [LOCKED_TITLE]/Metadata rò rỉ:\n"
                    + "\n".join([f"  - Removed: {s}" for s in removed_strs])
                    + "\n"
                )
                if audit_note_file.exists():
                    existing_audit = audit_note_file.read_text(
                        encoding="utf-8", errors="ignore"
                    )
                    if removed_strs[0] not in existing_audit:
                        audit_note_file.write_text(
                            existing_audit + note_block, encoding="utf-8"
                        )
            except Exception:
                pass
        return cleaned, len(removed_lines)

    def get_script_parts_progress(
        self, ma_id: str, min_part_chars: int = 9500
    ) -> Dict[str, Any]:
        """
        Kiểm tra chi tiết tiến độ 3 phần (`part_a.txt`, `part_b.txt`, `part_c.txt`) của dự án `ma_id`.
        Giúp phát hiện chính xác các dự án bị thiếu Part (ví dụ mới xong Part A 15.848 chữ hoặc Part A+B 32.684 chữ)
        đồng thời tự động làm sạch [LOCKED_TITLE]/Metadata nếu bị rò rỉ trong các file Part.
        """
        proj_dir = self._get_effective_project_dir(ma_id)
        done_parts: List[str] = []
        missing_parts: List[str] = []
        part_counts: Dict[str, int] = {"A": 0, "B": 0, "C": 0}
        part_texts: Dict[str, str] = {}

        for p_let in ("A", "B", "C"):
            p_file = proj_dir / f"part_{p_let.lower()}.txt"
            cnt = 0
            txt = ""
            if p_file.exists():
                try:
                    raw_p = p_file.read_text(encoding="utf-8").strip()
                    txt, rem_cnt = self._sanitize_and_note_script_text(
                        ma_id,
                        raw_p,
                        source_label=f"part_{p_let.lower()}.txt",
                        strip_part_headings=False,
                    )
                    if rem_cnt > 0 and txt:
                        p_file.write_text(txt, encoding="utf-8")
                    cnt = pure_char_count(txt)
                except Exception:
                    cnt = 0
            part_counts[p_let] = cnt
            if cnt >= min_part_chars:
                done_parts.append(p_let)
                part_texts[p_let] = txt
            else:
                missing_parts.append(p_let)

        partial_total = sum(part_counts[p] for p in done_parts)
        return {
            "done_parts": done_parts,
            "missing_parts": missing_parts,
            "part_counts": part_counts,
            "part_texts": part_texts,
            "partial_chars": partial_total,
            "all_three_valid": len(done_parts) == 3,
        }

    def has_valid_script_on_disk(
        self,
        ma_id: str,
        min_pure_chars: int = 35000,
        min_part_chars: int = 9500,
        idea: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str, int]:
        """
        Kiểm tra nghiêm ngặt xem dự án `ma_id` đã có kịch bản ĐỦ 3 PART (A + B + C) và ĐỦ ĐỘ DÀI CHUẨN hay chưa:
        - Kiểm tra trên cả `projects_dir` và `final_video_dir`.
        - Tự động quét và xóa sạch mọi dòng `[LOCKED_TITLE]` / Metadata rò rỉ trong cả `script_clean.txt` và `renders/{ma_id}_KICH_BAN.txt`.
        """
        proj_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_proj_dir = (Path(f_dir) / ma_id) if f_dir else proj_dir
        if not proj_dir.exists() and not final_proj_dir.exists():
            return False, "", 0

        ck_disk = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
        prof_disk = get_script_length_profile(ck_disk)
        prof_min_part = min(
            int(v.get("part_floor", prof_disk.get("min_part", 8500)))
            for v in (prof_disk.get("stages") or {}).values()
        ) if (prof_disk.get("stages") or {}) else int(prof_disk.get("min_part", 8500))
        eff_min_part = (
            min(min_part_chars, prof_min_part)
            if min_part_chars == 9500
            else min_part_chars
        )

        pa, pb, pc = (
            proj_dir / "part_a.txt",
            proj_dir / "part_b.txt",
            proj_dir / "part_c.txt",
        )
        script_file = proj_dir / "script_clean.txt"
        render_script_file = proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt"
        has_any_part_file = pa.exists() or pb.exists() or pc.exists()

        if has_any_part_file:
            # Fast-path an toàn: nếu đủ 3 part A/B/C và script_clean.txt mới hơn hoặc bằng cả 3 part và không chứa tag rò rỉ
            if pa.exists() and pb.exists() and pc.exists() and script_file.exists():
                try:
                    st_a, st_b, st_c = pa.stat(), pb.stat(), pc.stat()
                    st_sc = script_file.stat()
                    if (
                        st_a.st_size >= eff_min_part
                        and st_b.st_size >= eff_min_part
                        and st_c.st_size >= eff_min_part
                        and st_sc.st_size >= min_pure_chars
                        and st_sc.st_mtime_ns >= max(st_a.st_mtime_ns, st_b.st_mtime_ns, st_c.st_mtime_ns)
                    ):
                        sc_raw_fast = script_file.read_text(encoding="utf-8", errors="ignore").strip()
                        _, sc_leaks_fast = strip_leaked_titles_and_metadata(sc_raw_fast)
                        cnt_fast = pure_char_count(sc_raw_fast)
                        if not sc_leaks_fast and cnt_fast >= min_pure_chars:
                            return True, sc_raw_fast, cnt_fast
                except Exception:
                    pass

            prog = self.get_script_parts_progress(ma_id, min_part_chars=eff_min_part)
            if prog["all_three_valid"]:
                combined_raw = "\n\n".join(
                    [
                        prog["part_texts"]["A"],
                        prog["part_texts"]["B"],
                        prog["part_texts"]["C"],
                    ]
                ).strip()
                # Chỉ tách sạch nhãn [PART 1..7] cho bản đọc TTS/script_clean mà không spam log rò rỉ giả
                combined, _ = strip_leaked_titles_and_metadata(
                    combined_raw, strip_part_headings=True
                )
                cnt = pure_char_count(combined)
                if cnt >= min_pure_chars:
                    try:
                        need_sync_sc = not script_file.exists()
                        if not need_sync_sc:
                            cur_sc_raw = script_file.read_text(
                                encoding="utf-8", errors="ignore"
                            )
                            _, sc_rem = strip_leaked_titles_and_metadata(cur_sc_raw)
                            if sc_rem or pure_char_count(cur_sc_raw) != cnt:
                                need_sync_sc = True
                        if need_sync_sc:
                            script_file.write_text(combined, encoding="utf-8")
                    except Exception:
                        pass
                    try:
                        if render_script_file.exists():
                            cur_ren_raw = render_script_file.read_text(
                                encoding="utf-8", errors="ignore"
                            )
                            _, ren_rem = strip_leaked_titles_and_metadata(cur_ren_raw)
                            if ren_rem or pure_char_count(cur_ren_raw) != cnt:
                                render_script_file.write_text(
                                    combined, encoding="utf-8"
                                )
                    except Exception:
                        pass
                    return True, combined, cnt

            # Tuyệt đối KHÔNG xóa file part_a/b/c hoặc script_clean.txt trong hàm kiểm tra chỉ-đọc!
            # Nếu đã có cả 3 file part hoặc file full hoàn chỉnh >= min_pure_chars -> cho phép khôi phục để sửa/cân thay vì phá hủy ổ đĩa.
            pmx_full_f = proj_dir / "PMX_FULL_SCRIPT.txt"
            if (pa.exists() and pb.exists() and pc.exists()) or (pmx_full_f.exists() and pmx_full_f.stat().st_size > 2000):
                for full_cand in (pmx_full_f, script_file):
                    if full_cand.exists():
                        try:
                            cand_txt, _ = self._sanitize_and_note_script_text(
                                ma_id,
                                full_cand.read_text(encoding="utf-8", errors="ignore"),
                                source_label="recover_full_fallback",
                            )
                            cand_cnt = pure_char_count(cand_txt)
                            if cand_cnt >= min_pure_chars:
                                return True, cand_txt, cand_cnt
                        except Exception:
                            pass
            return False, "", prog["partial_chars"]

        # Trường hợp kịch bản nạp trực tiếp hoặc nằm ở final_video_dir:
        eff_min_pure = (
            MIN_RENDER_SCRIPT_CHARS
            if (min_pure_chars == 35000 and self.is_render_only_mode())
            else min_pure_chars
        )
        alt_script_candidates = [
            script_file,
            proj_dir / f"{ma_id}_KICH_BAN.txt",
            render_script_file,
            proj_dir / f"{ma_id}.txt",
            final_proj_dir / "script_clean.txt",
            final_proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt",
            final_proj_dir / f"{ma_id}_KICH_BAN.txt",
        ]
        for cand_f in alt_script_candidates:
            if cand_f.exists():
                try:
                    raw_txt = cand_f.read_text(
                        encoding="utf-8", errors="ignore"
                    ).strip()
                    txt, rem_cnt = self._sanitize_and_note_script_text(
                        ma_id, raw_txt, source_label=cand_f.name
                    )
                    cnt = pure_char_count(txt)
                    if cnt >= eff_min_pure:
                        if rem_cnt > 0:
                            try:
                                cand_f.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        if proj_dir.exists() and (cand_f != script_file or rem_cnt > 0):
                            try:
                                script_file.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        if render_script_file.exists() and (
                            cand_f != render_script_file or rem_cnt > 0
                        ):
                            try:
                                render_script_file.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        return True, txt, cnt
                except Exception:
                    pass

        # Quét dự phòng các file .txt lớn trong thư mục dự án
        ignore_kw = ("SEO", "STEP", "AUDIT", "TIEU_DE", "PROMPT", "IDEA_INFO")
        for scan_dir in (
            proj_dir,
            proj_dir / "renders",
            final_proj_dir,
            final_proj_dir / "renders",
        ):
            if not scan_dir.exists():
                continue
            for tf in sorted(scan_dir.glob("*.txt")):
                up_name = tf.name.upper()
                if any(k in up_name for k in ignore_kw) or up_name in (
                    "PART_A.TXT",
                    "PART_B.TXT",
                    "PART_C.TXT",
                ):
                    continue
                try:
                    raw_txt = tf.read_text(encoding="utf-8", errors="ignore").strip()
                    txt, rem_cnt = self._sanitize_and_note_script_text(
                        ma_id, raw_txt, source_label=tf.name
                    )
                    cnt = pure_char_count(txt)
                    if cnt >= min_pure_chars:
                        if rem_cnt > 0:
                            try:
                                tf.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        if proj_dir.exists():
                            try:
                                script_file.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        return True, txt, cnt
                except Exception:
                    pass

        return False, "", 0

    def has_valid_voice_on_disk(self, ma_id: str) -> Tuple[bool, float]:
        """Kiểm tra xem dự án `ma_id` đã có bộ Voice GPU (`master_voice.wav` + `subtitles.srt`) hợp lệ trên ổ cứng chưa."""
        if not ma_id:
            return False, 0.0
        eff_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        cand_dirs = [self.projects_dir / ma_id, eff_dir]
        if f_dir:
            cand_dirs.append(Path(f_dir) / ma_id)
        seen = set()
        for base_d in cand_dirs:
            try:
                r_key = str(base_d.resolve())
            except Exception:
                r_key = str(base_d)
            if r_key in seen:
                continue
            seen.add(r_key)
            assets_d = base_d / "assets"
            wav_p = assets_d / "master_voice.wav"
            srt_p = assets_d / "subtitles.srt"
            if (
                wav_p.exists()
                and wav_p.stat().st_size > 500_000
                and srt_p.exists()
                and srt_p.stat().st_size > 200
            ):
                dur_sec = 0.0
                meta_p = assets_d / "voice_meta.json"
                if meta_p.exists():
                    try:
                        m_obj = json.loads(meta_p.read_text(encoding="utf-8"))
                        if isinstance(m_obj, dict) and float(m_obj.get("duration_sec") or 0) > 0:
                            dur_sec = float(m_obj["duration_sec"])
                    except Exception:
                        pass
                if dur_sec <= 0.0:
                    try:
                        import wave

                        with wave.open(str(wav_p), "rb") as wf:
                            fr = wf.getframerate()
                            if fr > 0:
                                dur_sec = wf.getnframes() / float(fr)
                    except Exception:
                        pass
                return True, float(dur_sec)
        return False, 0.0

    def _resolve_project_saved_thumb_mode(
        self,
        ma_id: str = "",
        idea: Optional[Dict[str, Any]] = None,
        fallback_thumb_mode: Optional[str] = None,
    ) -> str:
        """Ưu tiên `thumb_mode` đã lưu riêng trong `idea_info.json` / `idea` của dự án trước khi fallback về chế độ toàn cục trên UI."""
        from channels.padre_mx.backend.renderer import normalize_thumb_mode

        ck = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
        if ck in ("homeless", "mafia"):
            return "both"
        if ma_id:
            for base_d in (
                self.projects_dir / str(ma_id),
                self._get_effective_project_dir(str(ma_id)),
            ):
                info_p = base_d / "idea_info.json"
                if info_p.exists():
                    try:
                        info_d = json.loads(info_p.read_text(encoding="utf-8"))
                        if isinstance(info_d, dict) and str(info_d.get("thumb_mode") or "").strip():
                            return normalize_thumb_mode(info_d.get("thumb_mode"))
                    except Exception:
                        pass
        if isinstance(idea, dict) and str(idea.get("thumb_mode") or "").strip():
            return normalize_thumb_mode(idea.get("thumb_mode"))
        return self._get_idea_thumb_mode(
            ma_id=ma_id, idea=idea, thumb_mode=fallback_thumb_mode
        )

    def _find_saved_idea_raw(self, ma_id: str) -> Optional[Dict[str, Any]]:
        """Tìm nhanh metadata của `ma_id` trong file index JSON mà không kích hoạt quét lại toàn bộ thư mục trên đĩa."""
        mid_target = str(ma_id or "").strip()
        if not mid_target:
            return None
        for idx_p in (self.ideas_file, self.projects_dir / "_saved_ideas_index.json"):
            if idx_p.exists():
                try:
                    data = json.loads(idx_p.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        for it in data:
                            if isinstance(it, dict) and str(it.get("ma_id", "")).strip() == mid_target:
                                return it
                except Exception:
                    pass
        return None

    def _get_idea_thumb_mode(
        self,
        ma_id: str = "",
        idea: Optional[Dict[str, Any]] = None,
        thumb_mode: Optional[str] = None,
    ) -> str:
        """Trả về chế độ tạo Thumbnail cho dự án: `'both'` (2 ảnh) hoặc `'green_only'` (chỉ 1 ảnh nền xanh 9:16 cho `padre_mx`)."""
        from channels.padre_mx.backend.renderer import normalize_thumb_mode

        ck = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
        if ck in ("homeless", "mafia"):
            return "both"
        if thumb_mode is not None and str(thumb_mode).strip():
            return normalize_thumb_mode(thumb_mode)
        if isinstance(idea, dict) and idea.get("thumb_mode"):
            return normalize_thumb_mode(idea.get("thumb_mode"))
        if ma_id:
            for base_d in (
                self.projects_dir / str(ma_id),
                self._get_effective_project_dir(str(ma_id)),
            ):
                info_p = base_d / "idea_info.json"
                if info_p.exists():
                    try:
                        info_d = json.loads(info_p.read_text(encoding="utf-8"))
                        if isinstance(info_d, dict) and info_d.get("thumb_mode"):
                            return normalize_thumb_mode(info_d.get("thumb_mode"))
                    except Exception:
                        pass
            it_raw = self._find_saved_idea_raw(ma_id)
            if isinstance(it_raw, dict) and it_raw.get("thumb_mode"):
                return normalize_thumb_mode(it_raw.get("thumb_mode"))
        if self.is_render_only_mode():
            return "green_only"
        return "both"

    def _get_idea_channel_key(
        self, ma_id: str = "", idea: Optional[Dict[str, Any]] = None
    ) -> str:
        """Xác định `channel_key` (`padre_mx` hoặc `homeless`) của 1 dự án cụ thể."""
        from channels.padre_mx.backend.logger_service import get_license_manager, normalize_channel_key

        if isinstance(idea, dict) and idea.get("channel_key"):
            return normalize_channel_key(idea.get("channel_key"))
        if ma_id:
            for base_d in (
                self.projects_dir / str(ma_id),
                self._get_effective_project_dir(str(ma_id)),
            ):
                info_p = base_d / "idea_info.json"
                if info_p.exists():
                    try:
                        info_d = json.loads(info_p.read_text(encoding="utf-8"))
                        if isinstance(info_d, dict) and info_d.get("channel_key"):
                            return normalize_channel_key(info_d.get("channel_key"))
                    except Exception:
                        pass
            it_raw = self._find_saved_idea_raw(ma_id)
            if isinstance(it_raw, dict) and it_raw.get("channel_key"):
                return normalize_channel_key(it_raw.get("channel_key"))
        try:
            return normalize_channel_key(get_license_manager().get_active_channel_key())
        except Exception:
            return "padre_mx"

    def has_thumbnail_and_seo_on_disk(
        self,
        ma_id: str,
        thumb_mode: Optional[str] = None,
        idea: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, bool, str]:
        """
        Kiểm tra và tự động đồng bộ bộ Thumbnail (`THUMBNAIL.png` + `THUMBNAIL-NENXANH.png` cho `padre_mx`,
        hoặc chỉ `THUMBNAIL-NENXANH.png` khi chọn `thumb_mode="green_only"`, hoặc chỉ `THUMBNAIL.png` cho `homeless`/`mafia`) + SEO của dự án `ma_id`
        (trên cả `projects_dir` và `final_video_dir`).
        Không tạo trước 7 ảnh `script_green_images/green_part_01..07.png` ở bước quét thư mục (chỉ tạo lười khi render thực tế).
        Trả về `(has_thumbnail, has_seo, thumb_path_str)`.
        """
        proj_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_proj_dir = (Path(f_dir) / ma_id) if f_dir else proj_dir
        if not proj_dir.exists() and not final_proj_dir.exists():
            return False, False, ""

        idea_ctx = idea
        if idea_ctx is None:
            info_p = proj_dir / "idea_info.json"
            if not info_p.exists():
                info_p = final_proj_dir / "idea_info.json"
            if info_p.exists():
                try:
                    loaded_info = json.loads(info_p.read_text(encoding="utf-8"))
                    if isinstance(loaded_info, dict):
                        idea_ctx = loaded_info
                except Exception:
                    idea_ctx = None

        is_homeless_proj = self._get_idea_channel_key(ma_id=ma_id, idea=idea_ctx) in (
            "homeless",
            "mafia",
        )
        eff_thumb_mode = (
            "both"
            if is_homeless_proj
            else self._get_idea_thumb_mode(
                ma_id=ma_id, idea=idea_ctx, thumb_mode=thumb_mode
            )
        )
        is_green_only_proj = (not is_homeless_proj) and (eff_thumb_mode == "green_only")

        renders_dir = proj_dir / "renders"
        final_renders_dir = final_proj_dir / "renders"
        target_thumb_std = proj_dir / "THUMBNAIL.png"
        target_green = proj_dir / "THUMBNAIL-NENXANH.png"
        found_thumb: Optional[Path] = None

        thumb_candidates = [
            target_thumb_std,
            proj_dir / f"{ma_id}_THUMBNAIL.png",
            proj_dir / f"{ma_id}_THUMBNAIL_1.png",
            final_proj_dir / f"{ma_id}_THUMBNAIL.png",
            final_proj_dir / "THUMBNAIL.png",
            final_proj_dir / f"{ma_id}_THUMBNAIL_1.png",
            renders_dir / f"{ma_id}_THUMBNAIL_1.png",
            renders_dir / "THUMBNAIL.png",
            renders_dir / f"{ma_id}_THUMBNAIL.png",
            proj_dir / f"{ma_id}.png",
            renders_dir / f"{ma_id}.png",
            final_renders_dir / f"{ma_id}_THUMBNAIL_1.png",
            final_renders_dir / "THUMBNAIL.png",
        ]
        from channels.padre_mx.backend.renderer import is_valid_generated_thumbnail_file

        for tc in thumb_candidates:
            if is_valid_generated_thumbnail_file(tc):
                found_thumb = tc
                break

        if found_thumb is None and not is_green_only_proj:
            img_exts = {".png", ".jpg", ".jpeg", ".webp"}
            for scan_dir in (proj_dir, final_proj_dir, renders_dir, final_renders_dir):
                if not scan_dir.exists():
                    continue
                try:
                    entries = sorted(
                        (Path(e.path) for e in os.scandir(scan_dir) if e.is_file()),
                        key=lambda p: p.name,
                    )
                except Exception:
                    entries = []
                for img_f in entries:
                    if img_f.suffix.lower() not in img_exts:
                        continue
                    up_img = img_f.name.upper()
                    if "NENXANH" in up_img or "GREEN" in up_img or "CROP" in up_img:
                        continue
                    if is_valid_generated_thumbnail_file(img_f):
                        found_thumb = img_f
                        break
                if found_thumb:
                    break

        has_valid_green = is_homeless_proj
        if found_thumb is not None:
            if (self.projects_dir / ma_id).exists():
                try:
                    if not is_valid_generated_thumbnail_file(target_thumb_std):
                        if found_thumb.resolve() != target_thumb_std.resolve():
                            shutil.copy2(found_thumb, target_thumb_std)
                    found_thumb = target_thumb_std
                except Exception:
                    pass

        # Với key `padre_mx`: Kiểm tra ảnh nền xanh THUMBNAIL-NENXANH.png khổ dọc 9:16 do ChatGPT tạo
        # (chỉ kiểm tra và đồng bộ file gốc, KHÔNG tạo trước 7 ảnh green_part_01..07.png khi đang quét thư mục).
        if not is_homeless_proj:
            try:
                from PIL import Image as _PILImg
                from channels.padre_mx.backend.renderer import _is_green_plate_clean_and_large

                green_cands = (
                    target_green,
                    proj_dir / f"{ma_id}_THUMBNAIL_NENXANH.png",
                    renders_dir / "THUMBNAIL-NENXANH.png",
                    renders_dir / f"{ma_id}_THUMBNAIL_NENXANH.png",
                    final_renders_dir / "THUMBNAIL-NENXANH.png",
                    final_renders_dir / f"{ma_id}_THUMBNAIL_NENXANH.png",
                    final_proj_dir / "THUMBNAIL-NENXANH.png",
                    proj_dir / "script_green_images" / "green_part_01.png",
                )
                valid_green: Optional[Path] = None
                for g_cand in green_cands:
                    if not g_cand.exists():
                        continue
                    if _is_green_plate_clean_and_large(g_cand):
                        valid_green = g_cand
                        break
                    # Chỉ xóa ảnh cắt ngang đời cũ (w >= h); KHÔNG tự ý xóa ảnh khổ dọc 9:16
                    try:
                        with _PILImg.open(g_cand) as _im_chk:
                            is_legacy_horiz = _im_chk.width >= _im_chk.height
                    except Exception:
                        is_legacy_horiz = False
                    if is_legacy_horiz:
                        try:
                            g_cand.unlink()
                        except Exception:
                            pass

                if valid_green is not None:
                    has_valid_green = True
                    if (self.projects_dir / ma_id).exists() and not target_green.exists():
                        shutil.copy2(valid_green, target_green)
            except Exception:
                pass

        master_seo = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
        seo_candidates = [
            master_seo,
            proj_dir / f"{ma_id}_SEO.txt",
            final_proj_dir / f"{ma_id}_SEO.txt",
            proj_dir / "PMX_SEO_PACK.md",
            proj_dir / "step6_seo_pack.txt",
            renders_dir / f"{ma_id}_SEO.txt",
            final_renders_dir / f"{ma_id}_SEO.txt",
            final_proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
        ]
        found_seo: Optional[Path] = None
        for sc in seo_candidates:
            if sc.exists() and sc.stat().st_size > 80:
                found_seo = sc
                break

        if found_seo is not None and (self.projects_dir / ma_id).exists():
            try:
                seo_txt = found_seo.read_text(encoding="utf-8", errors="ignore")
                if not master_seo.exists():
                    master_seo.write_text(seo_txt, encoding="utf-8")
            except Exception:
                pass

        if is_green_only_proj:
            has_all_required_thumbs = bool(has_valid_green)
            primary_thumb_ret = (
                str(found_thumb)
                if found_thumb is not None
                else (
                    str(target_green)
                    if target_green.exists()
                    else str(final_proj_dir / "THUMBNAIL-NENXANH.png")
                )
            )
            return (
                has_all_required_thumbs,
                (found_seo is not None),
                (primary_thumb_ret if has_all_required_thumbs else ""),
            )

        has_all_required_thumbs = (found_thumb is not None) and has_valid_green
        return (
            has_all_required_thumbs,
            (found_seo is not None),
            (str(found_thumb) if has_all_required_thumbs else ""),
        )

    def has_valid_video_mp4_on_disk(
        self,
        ma_id: str,
        sc_chars: int = 0,
        auto_delete_corrupted: bool = True,
    ) -> Tuple[bool, Optional[Path], str]:
        """
        Kiểm định nghiêm ngặt xem dự án `ma_id` có file `{ma_id}_master.mp4` HOÀN CHỈNH 100% trên ổ cứng hay không
        (Hỗ trợ kiểm tra đồng thời trên cả `final_video_dir` — Nơi Chứa Video Cuối và `projects_dir` — Folder Project).
        """
        if not hasattr(self, "_mp4_valid_cache"):
            self._mp4_valid_cache: Dict[str, Tuple[int, int, bool, str]] = {}

        vp_running = bool(
            self.video_pipeline and getattr(self.video_pipeline, "is_running", False)
        )
        vp_active = (
            set(getattr(self.video_pipeline, "active_projects", set()))
            if vp_running
            else set()
        )
        is_actively_rendering = ma_id in vp_active

        p_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_p_dir = (Path(f_dir) / ma_id) if f_dir else p_dir

        # Dọn các file tạm _rendering_tmp.mp4 bị bỏ lại nếu dự án hiện không đang render
        if not is_actively_rendering:
            for r_clean in (p_dir, final_p_dir, p_dir / "renders", final_p_dir / "renders"):
                if r_clean.exists():
                    for tmp_mp4 in r_clean.glob("*_rendering_tmp.mp4"):
                        try:
                            tmp_mp4.unlink()
                        except Exception:
                            pass

        mp4_file = self.resolve_project_mp4_path(ma_id)
        if mp4_file is None or not mp4_file.exists():
            self._mp4_valid_cache.pop(ma_id, None)
            return (
                False,
                None,
                "rendering_in_progress" if is_actively_rendering else "missing",
            )

        if is_actively_rendering:
            return False, None, "rendering_in_progress"

        try:
            st = mp4_file.stat()
            mtime_ns, st_size = st.st_mtime_ns, st.st_size
        except Exception:
            return False, None, "stat_error"

        cached = self._mp4_valid_cache.get(ma_id)
        if cached and cached[0] == mtime_ns and cached[1] == st_size and cached[2]:
            return True, mp4_file, "ok"

        if sc_chars <= 0:
            _, _, sc_chars = self.has_valid_script_on_disk(ma_id)

        from channels.padre_mx.backend.voice_service import validate_completed_mp4_file

        master_wav = p_dir / "assets" / "master_voice.wav"
        if not master_wav.exists():
            master_wav = final_p_dir / "assets" / "master_voice.wav"
        val = validate_completed_mp4_file(
            mp4_path=mp4_file,
            master_wav_path=master_wav if master_wav.exists() else None,
            script_char_count=sc_chars,
        )

        if val.get("valid"):
            self._mp4_valid_cache[ma_id] = (mtime_ns, st_size, True, "ok")
            return True, mp4_file, "ok"

        reason = str(val.get("reason") or "Video MP4 bị lỗi hoặc ngắt giữa chừng")
        self._mp4_valid_cache.pop(ma_id, None)
        log_warn(
            "RENDER",
            f"⚠️ [{ma_id}] Phát hiện file MP4 bị lỗi/ngắt giữa chừng ({reason}). Đã tự động lọc sang danh sách Lỗi / Chưa Render để chạy tiếp!",
            project_id=ma_id,
        )
        if auto_delete_corrupted:
            try:
                mp4_file.unlink()
            except Exception:
                pass
        return False, None, reason

    def _reconstruct_idea_from_project_dir(
        self, p_dir: Path
    ) -> Optional[Dict[str, Any]]:
        """
        Khôi phục bản ghi dự án từ thư mục `projects_dir/<ma_id>` hoặc `final_video_dir/<ma_id>` khi dự án đó:
        - ĐÃ TẠO XONG KỊCH BẢN ĐỦ 3 PART (`has_sc = True`), HOẶC
        - ĐANG VIẾT DỞ 1-2 PART (`partial_chars >= 9500`, để người dùng bấm viết tiếp Part thiếu), HOẶC
        - ĐÃ XUẤT VIDEO MP4 HOÀN CHỈNH (`has_mp4 = True`).
        Tuyệt đối KHÔNG tự động khôi phục các tiêu đề nháp chưa viết chữ nào (`partial_chars == 0`) đã bị xóa!
        """
        mid = p_dir.name
        eff_dir = self._get_effective_project_dir(mid)
        info_data: Optional[Dict[str, Any]] = None
        info_file = eff_dir / "idea_info.json"
        if not info_file.exists():
            info_file = p_dir / "idea_info.json"
        if info_file.exists():
            try:
                loaded_info = json.loads(info_file.read_text(encoding="utf-8"))
                if isinstance(loaded_info, dict) and loaded_info.get("ma_id"):
                    info_data = loaded_info
            except Exception:
                info_data = None

        has_sc, sc_txt, sc_chars = self.has_valid_script_on_disk(mid, idea=info_data)
        if has_sc:
            done_parts_cnt = 3
            missing_parts_list: List[str] = []
            partial_chars = sc_chars
            has_partial = False
        else:
            prog = self.get_script_parts_progress(mid)
            done_parts_cnt = len(prog["done_parts"])
            missing_parts_list = prog["missing_parts"]
            partial_chars = prog["partial_chars"]
            has_partial = done_parts_cnt > 0
        has_mp4, mp4_f, mp4_reason = self.has_valid_video_mp4_on_disk(
            mid, sc_chars=sc_chars if has_sc else partial_chars
        )

        if info_data is not None:
            try:
                has_th, has_seo, th_path = self.has_thumbnail_and_seo_on_disk(
                    mid, idea=info_data
                )
                has_v, v_dur = self.has_valid_voice_on_disk(mid)
                info_data["thumb_mode"] = self._get_idea_thumb_mode(
                    mid, idea=info_data
                )
                info_data["has_script"] = has_sc
                info_data["has_voice"] = has_v
                if has_v and v_dur > 0:
                    info_data["voice_duration_sec"] = round(v_dur, 1)
                info_data["has_thumbnail"] = has_th
                info_data["has_seo"] = has_seo
                if th_path:
                    info_data["thumbnail_path"] = th_path
                info_data["pure_char_count"] = sc_chars if has_sc else partial_chars
                info_data["has_video_mp4"] = has_mp4
                if has_mp4 and mp4_f:
                    info_data["video_mp4_path"] = str(mp4_f)
                info_data["completed_parts_count"] = done_parts_cnt
                info_data["missing_parts"] = missing_parts_list
                if has_mp4:
                    info_data["status"] = "COMPLETED_VIDEO"
                    info_data["current_step"] = (
                        f"✅ Đã xuất Video MP4 ({sc_chars:,} chữ)"
                    )
                elif has_sc:
                    if (
                        mp4_reason not in ("missing", "rendering_in_progress", "ok")
                        or info_data.get("status") == "ERROR_VIDEO"
                    ):
                        info_data["status"] = "ERROR_VIDEO"
                        info_data["current_step"] = (
                            f"❌ Video bị ngắt/lỗi ({mp4_reason if mp4_reason != 'missing' else 'Chưa hoàn tất'}) — Chờ Render lại ({sc_chars:,} chữ)"
                        )
                    else:
                        info_data["status"] = "SCRIPT_DONE"
                        qa_gate_sync = self._get_render_release_gate(mid, sc_txt)
                        info_data["current_step"] = (
                            f"📝 Đã xong Kịch bản ({sc_chars:,} chữ) — Sẵn sàng Render MP4"
                            if qa_gate_sync["allowed"]
                            else f"⛔ Chưa đạt QA ({sc_chars:,} chữ): {qa_gate_sync['reason'][:80]}"
                        )
                elif has_partial:
                    miss_str = ", ".join(missing_parts_list)
                    info_data["status"] = "PARTIAL_SCRIPT"
                    info_data["current_step"] = (
                        f"⚠️ Thiếu Part {miss_str} (Mới có {done_parts_cnt}/3 Part: {partial_chars:,} chữ)"
                    )
                else:
                    info_data["status"] = "SAVED_READY"
                return info_data
            except Exception:
                pass

        if not (has_sc or has_partial or has_mp4):
            return None

        step2_f = eff_dir / "step2_title_thumbnail.txt"
        seo_f = eff_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
        if not seo_f.exists():
            seo_f = p_dir / "renders" / f"{mid}_SEO.txt"

        locked_title = ""
        if step2_f.exists():
            try:
                locked_title = extract_locked_title_from_step2(
                    step2_f.read_text(encoding="utf-8"), fallback_title=""
                )
            except Exception:
                pass
        if not locked_title and seo_f.exists():
            try:
                for ln in seo_f.read_text(encoding="utf-8").splitlines():
                    ln_s = ln.strip()
                    if (
                        any("\u3040" <= ch <= "\u9fff" for ch in ln_s)
                        and len(ln_s) >= 15
                    ):
                        locked_title = ln_s.lstrip("-•*0123456789. ").strip()
                        break
            except Exception:
                pass
        if not locked_title and sc_txt:
            first_line = sc_txt.splitlines()[0].strip() if sc_txt.splitlines() else ""
            locked_title = first_line[:95] if first_line else f"Dự án khôi phục [{mid}]"

        reconstructed = parse_idea_input_block(
            locked_title or f"{mid} — Dự án khôi phục từ ổ cứng", custom_id=mid
        )
        if locked_title:
            reconstructed["locked_title"] = locked_title
            reconstructed["draft_title_ja"] = locked_title
        reconstructed["has_script"] = has_sc
        reconstructed["pure_char_count"] = sc_chars if has_sc else partial_chars
        reconstructed["has_video_mp4"] = has_mp4
        reconstructed["completed_parts_count"] = (
            3 if has_sc else len(prog["done_parts"])
        )
        reconstructed["missing_parts"] = [] if has_sc else prog["missing_parts"]
        if has_mp4:
            reconstructed["status"] = "COMPLETED_VIDEO"
            reconstructed["needs_script_fix"] = False
            reconstructed["qa_ready"] = True
            reconstructed["current_step"] = f"✅ Đã xuất Video MP4 ({sc_chars:,} chữ)"
            reconstructed["video_mp4_path"] = str(mp4_f)
        elif has_sc:
            needs_fix_rec = self._script_needs_reaudit(ma_id)
            reconstructed["needs_script_fix"] = bool(needs_fix_rec)
            reconstructed["qa_ready"] = not needs_fix_rec
            reconstructed["status"] = "SCRIPT_DONE"
            reconstructed["current_step"] = (
                f"⛔ Kịch bản cần căn độ dài / QA lại ({sc_chars:,} chữ) — Bấm Chạy Lại"
                if needs_fix_rec
                else f"📝 Đã xong Kịch bản ({sc_chars:,} chữ) — Sẵn sàng Render MP4"
            )
        else:
            miss_str = ", ".join(prog["missing_parts"])
            reconstructed["status"] = "PARTIAL_SCRIPT"
            reconstructed["current_step"] = (
                f"⚠️ Thiếu Part {miss_str} (Mới có {len(prog['done_parts'])}/3 Part: {partial_chars:,} chữ)"
            )

        try:
            if eff_dir.exists() and eff_dir.is_dir():
                (eff_dir / "idea_info.json").write_text(
                    json.dumps(reconstructed, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
        except Exception:
            pass
        return reconstructed

    def _sync_projects_disk_state(self, force_restore_deleted: bool = False):
        """
        Đồng bộ trạng thái thực tế từ `projects_dir` (Folder Project) và `final_video_dir` (Nơi Chứa Video Cuối):
        - Kiểm tra nghiêm ngặt đủ 3 Part (`part_a.txt`, `part_b.txt`, `part_c.txt` >= 9.500 chữ/part, tổng >= 35.000 chữ).
        - Tự động nhận diện 100% các video MP4 đã được di chuyển sang `final_video_dir`!
        """
        now_sync = time.time()
        if getattr(self, "is_checking_repairing", False):
            return
        if not force_restore_deleted and (
            now_sync - getattr(self, "_last_disk_sync_ts", 0.0) < 6.0
        ):
            return
        with self.ideas_io_lock:
            self._last_disk_sync_ts = time.time()
            if force_restore_deleted:
                prev_deleted = self._load_deleted_ids()
                if prev_deleted:
                    self._save_idea_id_counter_state(0, prev_deleted)
                self._save_deleted_ids(set())
                if hasattr(self, "_proj_dir_mtime_cache"):
                    self._proj_dir_mtime_cache.clear()
                if hasattr(self, "_mp4_valid_cache"):
                    self._mp4_valid_cache.clear()
            self._register_and_sync_external_projects()
            deleted_ids = self._load_deleted_ids()
            disk_proj_map = self._list_all_existing_project_ids_on_disk()
            if disk_proj_map or deleted_ids:
                self._save_idea_id_counter_state(
                    0, set(disk_proj_map.keys()) | set(deleted_ids)
                )
            raw_ideas = self.load_saved_ideas()
            changed = False

            ideas: List[Dict[str, Any]] = []
            for it in raw_ideas:
                mid_chk = str(it.get("ma_id", "")).strip()
                if not mid_chk:
                    changed = True
                    continue
                if not force_restore_deleted and mid_chk in deleted_ids:
                    changed = True
                    continue
                if mid_chk not in disk_proj_map:
                    deleted_ids.add(mid_chk)
                    changed = True
                    continue
                ideas.append(it)
            if changed:
                self._save_deleted_ids(deleted_ids)

            existing_ids = {
                str(it.get("ma_id", "")).strip() for it in ideas if it.get("ma_id")
            }

            # Bước 1: Quét thư mục con trong projects_dir & final_video_dir để tự động khôi phục các dự án
            if not hasattr(self, "_proj_dir_mtime_cache"):
                self._proj_dir_mtime_cache: Dict[str, Tuple[int, int, int]] = {}
            if not hasattr(self, "_mp4_valid_cache"):
                self._mp4_valid_cache: Dict[str, Tuple[int, int, bool, str]] = {}

            just_reconstructed_ids: Set[str] = set()
            f_dir = getattr(self, "final_video_dir", None)
            if disk_proj_map:
                restored_items: List[Dict[str, Any]] = []
                unblocked_deleted: Set[str] = set()
                for mid, p_dir in sorted(
                    disk_proj_map.items(),
                    key=lambda kv: (
                        0 if extract_ma_id_sequence(kv[0]) > 0 else 1,
                        extract_ma_id_sequence(kv[0]),
                        kv[0].lower(),
                    ),
                ):
                    if not mid or mid in existing_ids:
                        continue
                    del_marker = p_dir / ".deleted_by_user"
                    # Tôn trọng 100% danh sách deleted_ids (khi người dùng chỉ xóa trên App nhưng giữ nguyên folder trên ổ cứng);
                    # chỉ khôi phục lại khi người dùng bấm 'Cập nhật Folder' (force_restore_deleted=True) hoặc 'Nhập Ngoài'!
                    if del_marker.exists() or mid in deleted_ids:
                        if force_restore_deleted:
                            if del_marker.exists():
                                try:
                                    del_marker.unlink()
                                except Exception:
                                    pass
                        else:
                            continue

                    rec_dir = p_dir if p_dir.name == mid else (p_dir / mid)
                    rec = self._reconstruct_idea_from_project_dir(rec_dir)
                    if rec:
                        restored_items.append(rec)
                        existing_ids.add(mid)
                        just_reconstructed_ids.add(mid)
                        changed = True
                        try:
                            eff_r = self._get_effective_project_dir(mid)
                            r_d = eff_r / "renders"
                            f_r_d = (Path(f_dir) / mid / "renders") if f_dir else r_d
                            self._proj_dir_mtime_cache[mid] = (
                                eff_r.stat().st_mtime_ns if eff_r.exists() else 0,
                                r_d.stat().st_mtime_ns if r_d.exists() else 0,
                                f_r_d.stat().st_mtime_ns if f_r_d.exists() else 0,
                            )
                        except Exception:
                            pass

                if unblocked_deleted:
                    self._save_deleted_ids(deleted_ids)

                if restored_items:
                    ideas = restored_items + ideas
                    restored_ids_str = ", ".join(
                        [x.get("ma_id", "") for x in restored_items]
                    )
                    log_info(
                        "SCRIPT",
                        f"🔄 Đã tự động nhận & khôi phục {len(restored_items)} dự án từ ổ cứng vào Kho Dự Án: [{restored_ids_str}]",
                    )

            # Bước 2: Đồng bộ trạng thái Kịch bản (Đủ 3 Part vs Thiếu Part), Thumbnail, SEO & Video MP4 cho từng dự án
            vp_running = bool(
                self.video_pipeline
                and getattr(self.video_pipeline, "is_running", False)
            )
            vp_active_set = (
                set(getattr(self.video_pipeline, "active_projects", set()))
                if vp_running
                else set()
            )
            vp_pending_set = (
                {
                    str(j.get("name") or "")
                    for j in getattr(self.video_pipeline, "pending_jobs", [])
                    if isinstance(j, dict)
                }
                if vp_running
                else set()
            )

            for it in ideas:
                mid = it.get("ma_id")
                if not mid:
                    continue
                if mid in just_reconstructed_ids:
                    continue
                p_dir = self._get_effective_project_dir(mid)
                if not p_dir.exists() and mid not in disk_proj_map:
                    continue
                curr_st = str(it.get("status") or "")
                is_vp_busy_for_mid = (mid in vp_active_set) or (mid in vp_pending_set)

                try:
                    r_dir = p_dir / "renders"
                    f_r_dir = (Path(f_dir) / mid / "renders") if f_dir else r_dir
                    dir_sig = (
                        p_dir.stat().st_mtime_ns if p_dir.exists() else 0,
                        r_dir.stat().st_mtime_ns if r_dir.exists() else 0,
                        f_r_dir.stat().st_mtime_ns if f_r_dir.exists() else 0,
                    )
                except Exception:
                    dir_sig = (0, 0, 0)
                if (
                    not force_restore_deleted
                    and is_vp_busy_for_mid
                    and it.get("has_script")
                ):
                    continue
                if (
                    not force_restore_deleted
                    and dir_sig != (0, 0, 0)
                    and self._proj_dir_mtime_cache.get(mid) == dir_sig
                    and (
                        curr_st
                        not in (
                            "RUNNING",
                            "VIDEO_RENDERING",
                            "VIDEO_QUEUED",
                            "COMPLETED_VIDEO",
                        )
                        or is_vp_busy_for_mid
                    )
                    and not (
                        it.get("has_video_mp4") and mid not in self._mp4_valid_cache
                    )
                    and ("needs_script_fix" in it or not it.get("has_script"))
                ):
                    continue
                if (
                    not force_restore_deleted
                    and dir_sig != (0, 0, 0)
                    and self._proj_dir_mtime_cache.get(mid) == dir_sig
                    and curr_st == "COMPLETED_VIDEO"
                    and it.get("has_video_mp4")
                    and mid in self._mp4_valid_cache
                ):
                    continue

                has_sc, _, sc_chars = self.has_valid_script_on_disk(mid, idea=it)
                has_thumb, has_seo, thumb_p = self.has_thumbnail_and_seo_on_disk(
                    mid, idea=it
                )
                if has_sc:
                    done_cnt = 3
                    missing_list = []
                    effective_chars = sc_chars
                else:
                    prog = self.get_script_parts_progress(mid)
                    done_cnt = len(prog["done_parts"])
                    missing_list = prog["missing_parts"]
                    effective_chars = prog["partial_chars"]

                has_mp4, mp4_file, mp4_reason = self.has_valid_video_mp4_on_disk(
                    mid, sc_chars=effective_chars, auto_delete_corrupted=False
                )
                if dir_sig != (0, 0, 0):
                    self._proj_dir_mtime_cache[mid] = dir_sig

                item_changed = False
                if it.get("has_script") != has_sc:
                    it["has_script"] = has_sc
                    changed = True
                    item_changed = True
                if it.get("has_thumbnail") != has_thumb:
                    it["has_thumbnail"] = has_thumb
                    changed = True
                    item_changed = True
                if it.get("has_seo") != has_seo:
                    it["has_seo"] = has_seo
                    changed = True
                    item_changed = True
                if thumb_p and it.get("thumbnail_path") != thumb_p:
                    it["thumbnail_path"] = thumb_p
                    changed = True
                    item_changed = True
                if it.get("completed_parts_count") != done_cnt:
                    it["completed_parts_count"] = done_cnt
                    changed = True
                    item_changed = True
                if it.get("missing_parts") != missing_list:
                    it["missing_parts"] = missing_list
                    changed = True
                    item_changed = True
                if it.get("has_video_mp4") != has_mp4:
                    it["has_video_mp4"] = has_mp4
                    changed = True
                    item_changed = True
                if has_mp4 and mp4_file:
                    it["video_mp4_path"] = str(mp4_file)
                elif not has_mp4 and it.get("video_mp4_path"):
                    it["video_mp4_path"] = ""
                    changed = True
                    item_changed = True

                if it.get("pure_char_count") != effective_chars:
                    it["pure_char_count"] = effective_chars
                    changed = True
                    item_changed = True

                if it.get("use_original_title") and it.get("draft_title_ja") and it.get("locked_title") != it.get("draft_title_ja"):
                    it["locked_title"] = it["draft_title_ja"]
                    changed = True
                    item_changed = True
                step2_f = p_dir / "step2_title_thumbnail.txt"
                if not it.get("locked_title") and step2_f.exists():
                    try:
                        s2_txt = step2_f.read_text(encoding="utf-8")
                        lt = extract_locked_title_from_step2(
                            s2_txt, fallback_title=it.get("draft_title_ja", "")
                        )
                        if lt:
                            it["locked_title"] = lt
                            changed = True
                            item_changed = True
                    except Exception:
                        pass

                curr_st = str(it.get("status") or "")
                if has_mp4:
                    if (
                        curr_st != "COMPLETED_VIDEO"
                        or it.get("needs_script_fix") is not False
                        or it.get("qa_ready") is not True
                    ):
                        it["status"] = "COMPLETED_VIDEO"
                        it["needs_script_fix"] = False
                        it["qa_ready"] = True
                        it["current_step"] = (
                            f"✅ Đã xuất Video MP4 ({effective_chars:,} chữ)"
                        )
                        changed = True
                        item_changed = True
                elif has_sc and not has_mp4:
                    if not is_vp_busy_for_mid:
                        ckpt_step_msg = ""
                        if (p_dir / "renders" / f"_{mid}_master_resume_cache").exists():
                            try:
                                from channels.padre_mx.backend.renderer import get_saved_render_progress

                                ckpt_d = get_saved_render_progress(
                                    str(p_dir / "renders" / f"{mid}_master.mp4")
                                )
                                if ckpt_d.get("has_checkpoint"):
                                    ckpt_step_msg = (
                                        f"⏸️ Đã lưu Checkpoint Render {ckpt_d['percent']}% "
                                        f"({ckpt_d['completed_sec']:.0f}s/{ckpt_d['total_dur']:.0f}s) — Bấm Render để chạy tiếp đoạn còn lại!"
                                    )
                            except Exception:
                                ckpt_step_msg = ""

                        if ckpt_step_msg:
                            if (
                                curr_st != "ERROR_VIDEO"
                                or it.get("current_step") != ckpt_step_msg
                            ):
                                it["status"] = "ERROR_VIDEO"
                                it["current_step"] = ckpt_step_msg
                                changed = True
                                item_changed = True
                        elif mp4_reason not in (
                            "missing",
                            "rendering_in_progress",
                            "ok",
                        ):
                            err_step = f"❌ Video bị ngắt/lỗi ({mp4_reason}) — Chờ Render lại ({effective_chars:,} chữ)"
                            if (
                                curr_st != "ERROR_VIDEO"
                                or it.get("current_step") != err_step
                            ):
                                it["status"] = "ERROR_VIDEO"
                                it["current_step"] = err_step
                                changed = True
                                item_changed = True
                        elif curr_st == "COMPLETED_VIDEO":
                            err_step = f"⚠️ Video MP4 chưa hoàn thành hoặc bị ngắt — Chờ Render lại ({effective_chars:,} chữ)"
                            it["status"] = "ERROR_VIDEO"
                            it["current_step"] = err_step
                            changed = True
                            item_changed = True
                        elif curr_st == "VIDEO_RENDERING":
                            err_step = f"⚠️ Render Video bị ngắt giữa chừng — Chờ Render lại ({effective_chars:,} chữ)"
                            it["status"] = "ERROR_VIDEO"
                            it["current_step"] = err_step
                            changed = True
                            item_changed = True
                        elif (
                            curr_st == "RUNNING"
                            and self.is_running
                            and not (has_seo and has_thumb)
                        ):
                            # Dự án vừa ghép xong 3 Part kịch bản (Step 4) nhưng vẫn đang chạy tiếp Step 5 (Kiểm toán) / Step 6 (SEO) / Step 7 (Thumbnail) trên ChatGPT -> Giữ nguyên trạng thái RUNNING!
                            pass
                        else:
                            has_v_disk, v_dur_disk = self.has_valid_voice_on_disk(mid)
                            needs_fix_sync = self._script_needs_reaudit(mid)
                            qa_ready_sync = not needs_fix_sync
                            if bool(it.get("needs_script_fix")) != bool(needs_fix_sync):
                                it["needs_script_fix"] = bool(needs_fix_sync)
                                changed = True
                                item_changed = True
                            if it.get("qa_ready") is not qa_ready_sync:
                                it["qa_ready"] = qa_ready_sync
                                changed = True
                                item_changed = True
                            if bool(it.get("has_voice")) != bool(has_v_disk):
                                it["has_voice"] = bool(has_v_disk)
                                changed = True
                                item_changed = True
                            if has_v_disk and v_dur_disk > 0:
                                it["voice_duration_sec"] = round(v_dur_disk, 1)
                            eff_tm_sync = self._get_idea_thumb_mode(mid, idea=it)
                            if it.get("thumb_mode") != eff_tm_sync:
                                it["thumb_mode"] = eff_tm_sync
                                changed = True
                                item_changed = True

                            vp_active_set = set(
                                getattr(self.video_pipeline, "active_projects", set()) or set()
                            ) if self.video_pipeline is not None else set()
                            vp_pending_names = {
                                str(j.get("name") or "")
                                for j in (getattr(self.video_pipeline, "pending_jobs", []) or [])
                                if isinstance(j, dict)
                            } if self.video_pipeline is not None else set()
                            is_in_vp_queue = (mid in vp_active_set) or (mid in vp_pending_names)
                            cur_step_txt = str(it.get("current_step") or "")

                            if curr_st == "VOICE_QUEUED" and is_in_vp_queue:
                                pass
                            elif needs_fix_sync and curr_st in (
                                "",
                                "SAVED_READY",
                                "CHƯA_CHẠY_STEP2",
                                "ERROR",
                                "ERROR_VIDEO",
                                "RUNNING",
                                "PARTIAL_SCRIPT",
                                "COMPLETED_HANDOFF",
                                "VIDEO_QUEUED",
                                "VOICE_QUEUED",
                                "SCRIPT_DONE",
                                "VOICE_DONE",
                            ):
                                expected_fix_step = (
                                    f"⛔ Kịch bản cần căn độ dài / QA lại ({effective_chars:,} chữ) — Bấm Chạy Lại"
                                )
                                if curr_st != "SCRIPT_DONE" or it.get("current_step") != expected_fix_step:
                                    it["status"] = "SCRIPT_DONE"
                                    it["current_step"] = expected_fix_step
                                    changed = True
                                    item_changed = True
                            elif (
                                has_v_disk
                                and has_thumb
                                and not cur_step_txt.startswith("⛔")
                                and curr_st in (
                                    "",
                                    "SAVED_READY",
                                    "CHƯA_CHẠY_STEP2",
                                    "ERROR",
                                    "RUNNING",
                                    "PARTIAL_SCRIPT",
                                    "COMPLETED_HANDOFF",
                                    "VIDEO_QUEUED",
                                    "VOICE_QUEUED",
                                    "SCRIPT_DONE",
                                    "VOICE_DONE",
                                )
                            ):
                                expected_v_step = (
                                    f"🎙️ Đã xong KB ({effective_chars:,} chữ) + Voice GPU (~{v_dur_disk / 60:.1f}p) — Chưa Render MP4"
                                )
                                if curr_st != "VOICE_DONE" or it.get("current_step") != expected_v_step:
                                    it["status"] = "VOICE_DONE"
                                    it["current_step"] = expected_v_step
                                    changed = True
                                    item_changed = True
                            elif curr_st in (
                                "",
                                "SAVED_READY",
                                "CHƯA_CHẠY_STEP2",
                                "ERROR",
                                "RUNNING",
                                "PARTIAL_SCRIPT",
                                "COMPLETED_HANDOFF",
                                "VIDEO_QUEUED",
                                "VOICE_QUEUED",
                                "VOICE_DONE",
                            ):
                                it["status"] = "SCRIPT_DONE"
                                it["current_step"] = (
                                    f"📝 Đã xong Kịch bản ({effective_chars:,} chữ) — Sẵn sàng Render MP4"
                                )
                                changed = True
                                item_changed = True
                elif not has_sc and not has_mp4 and done_cnt > 0:
                    # Dự án mới viết được 1 hoặc 2 Part (VD: P16 = 15,848 chữ, P17 = 32,684 chữ) -> Đánh dấu thiếu Part để viết tiếp!
                    miss_str = ", ".join(missing_list)
                    expected_step = f"⚠️ Thiếu Part {miss_str} (Mới xong {done_cnt}/3 Part: {effective_chars:,} chữ)"
                    if (curr_st != "RUNNING" or not self.is_running) and (
                        curr_st != "PARTIAL_SCRIPT"
                        or it.get("current_step") != expected_step
                    ):
                        it["status"] = "PARTIAL_SCRIPT"
                        it["current_step"] = expected_step
                        changed = True
                        item_changed = True
                elif (
                    not has_sc and not has_mp4 and done_cnt == 0 and not self.is_running
                ):
                    # Tự động dọn trạng thái RUNNING / ERROR bị treo từ phiên cũ khi máy đang ở trạng thái nghỉ (Idle)
                    step3_f = p_dir / "step3_architecture.txt"
                    has_s3 = step3_f.exists() and step3_f.stat().st_size > 2500
                    has_s2 = step2_f.exists() and step2_f.stat().st_size > 2500
                    if curr_st in ("RUNNING", "ERROR"):
                        it["status"] = "SAVED_READY"
                        if has_s3:
                            it["current_step"] = (
                                "♻️ Đã xong Step 2 & Step 3 — Bấm Chạy để viết tiếp Step 4 (Part A/B/C)"
                            )
                        elif has_s2:
                            it["current_step"] = (
                                "♻️ Đã xong Step 2 — Bấm Chạy để viết tiếp Step 3"
                            )
                        else:
                            it["current_step"] = "CHƯA CHẠY (Sẵn sàng từ Step 2)"
                        changed = True
                        item_changed = True

                if item_changed:
                    info_f = p_dir / "idea_info.json"
                    if info_f.exists():
                        try:
                            info_f.write_text(
                                json.dumps(it, ensure_ascii=False, indent=2),
                                encoding="utf-8",
                            )
                        except Exception:
                            pass

            if changed:
                self.save_ideas_list(ideas)

    def restore_scripts_from_disk(
        self, custom_folder: Optional[str] = None
    ) -> Dict[str, Any]:
        """Quét lại toàn bộ thư mục `projects/` (hoặc thư mục tùy chỉnh) để cập nhật chính xác 100% các folder hiện có (thêm folder mới, xóa bỏ hoàn toàn các folder đã bị xóa)."""
        if custom_folder and str(custom_folder).strip():
            cand_dir = Path(str(custom_folder).strip())
            if (
                cand_dir.exists()
                and cand_dir.is_dir()
                and cand_dir.resolve() != self.projects_dir.resolve()
            ):
                try:
                    self.import_external_projects_folder(str(cand_dir))
                except Exception:
                    pass
        with self.ideas_io_lock:
            raw_before = []
            if self.ideas_file.exists():
                try:
                    d = json.loads(self.ideas_file.read_text(encoding="utf-8"))
                    if isinstance(d, list):
                        raw_before = d
                except Exception:
                    pass
            before_cnt = len(raw_before)
            self._last_disk_sync_ts = 0.0
            if hasattr(self, "_proj_dir_mtime_cache"):
                self._proj_dir_mtime_cache.clear()
            self._sync_projects_disk_state(force_restore_deleted=True)
            after_list = self.load_saved_ideas()
            script_cnt = sum(1 for x in after_list if x.get("has_script"))
            mp4_cnt = sum(1 for x in after_list if x.get("has_video_mp4"))
            removed_cnt = max(0, before_cnt - len(after_list))
            added_cnt = max(0, len(after_list) - before_cnt)
        log_info(
            "SCRIPT",
            f"🔄 Đã cập nhật lại thư mục [{self.projects_dir}]: Hiện có {len(after_list)} dự án ({script_cnt} kịch bản đã xong, {mp4_cnt} video MP4, +{added_cnt} mới, -{removed_cnt} đã xóa).",
        )
        return {
            "restored_count": added_cnt,
            "removed_count": removed_cnt,
            "total_count": len(after_list),
            "script_done_count": script_cnt,
            "video_done_count": mp4_cnt,
            "projects_dir": str(self.projects_dir),
            "ideas": after_list,
        }

    def _resolve_target_projects_dir(self, custom_folder: Optional[str] = None) -> Path:
        if custom_folder and str(custom_folder).strip():
            cand = Path(str(custom_folder).strip())
            if cand.exists() and cand.is_dir():
                if (cand / "projects").exists() and (cand / "projects").is_dir():
                    return cand / "projects"
                return cand
        return self.projects_dir

    def check_and_repair_all_projects(
        self, custom_folder: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Nút "🛡️ Check Toàn Bộ" (2 Giai đoạn siêu tốc):
        1. GIAI ĐOẠN 1 (1–2s): Quét toàn bộ thư mục `projects/` để xóa sạch `[LOCKED_TITLE]` / Metadata trong tất cả kịch bản `.txt`.
        2. GIAI ĐOẠN 2 (4–8s/video): Tự động cắt bỏ trực tiếp các đoạn giây đọc `[LOCKED_TITLE]` khỏi file `.mp4`, `master_voice.wav` và `subtitles.srt`.
        3. Đồng bộ lại danh sách Kho Dự Án (chỉ làm mới đúng các mã vừa sửa, không chạy lại ffprobe toàn bộ kho).
        """
        from .voice_service import check_and_repair_all_projects_sync

        target_dir = self._resolve_target_projects_dir(custom_folder)
        self.is_checking_repairing = True
        if not hasattr(self, "_check_repair_state") or not isinstance(
            getattr(self, "_check_repair_state", None), dict
        ):
            self._check_repair_state = {
                "running": False,
                "completed": False,
                "progress": 0.0,
                "status_text": "",
                "logs": [],
                "result": None,
                "error": "",
            }

        self._check_repair_state.update(
            {
                "running": True,
                "completed": False,
                "progress": 2.0,
                "status_text": f"🛡️ Đang quét kịch bản tại [{target_dir}]...",
                "logs": [],
                "result": None,
                "error": "",
            }
        )

        self._emit(
            status="running",
            current_step="🛡️ Đang Check Toàn Bộ Kịch Bản & Video MP4...",
            progress=2.0,
            message=f"🛡️ Đang quét toàn bộ thư mục [{target_dir}] để dọn sạch [LOCKED_TITLE] trong Kịch bản & Video MP4...",
        )
        log_info(
            "SCRIPT",
            f"🛡️ Bắt đầu chạy Check Toàn Bộ Kịch Bản & Video tại [{target_dir}]...",
        )

        def _prog_cb(pct: float, msg: str):
            self._check_repair_state["progress"] = pct
            self._check_repair_state["status_text"] = msg
            self._emit(
                status="running",
                current_step="🛡️ Check Toàn Bộ (Dọn Kịch Bản & Video Lỗi)",
                progress=pct,
                message=msg,
            )

        def _log_cb(msg: str):
            self._check_repair_state["logs"].append(msg)
            log_info("SCRIPT", msg)

        try:
            summary = check_and_repair_all_projects_sync(
                target_dir, progress_cb=_prog_cb, log_cb=_log_cb
            )
            touched_ids = set(
                (summary.get("repaired_script_ids") or [])
                + (summary.get("repaired_video_ids") or [])
            )
            if hasattr(self, "_proj_dir_mtime_cache") and isinstance(
                self._proj_dir_mtime_cache, dict
            ):
                for tid in touched_ids:
                    self._proj_dir_mtime_cache.pop(tid, None)
            if hasattr(self, "_mp4_valid_cache") and isinstance(
                self._mp4_valid_cache, dict
            ):
                for vid in summary.get("repaired_video_ids") or []:
                    mp4_p = target_dir / vid / "renders" / f"{vid}_master.mp4"
                    if mp4_p.exists():
                        try:
                            st_v = mp4_p.stat()
                            self._mp4_valid_cache[vid] = (
                                st_v.st_mtime_ns,
                                st_v.st_size,
                                True,
                                "ok",
                            )
                        except Exception:
                            self._mp4_valid_cache.pop(vid, None)
        finally:
            self.is_checking_repairing = False

        if touched_ids:
            self._last_disk_sync_ts = 0.0
            self._sync_projects_disk_state(force_restore_deleted=False)
        ideas_after = self.load_saved_ideas()

        done_msg = (
            f"✅ Check Toàn Bộ hoàn tất ({summary['total_scanned']} dự án trong {summary['elapsed_sec']}s): "
            f"Đã sửa sạch {summary['scripts_repaired_count']} Kịch bản, "
            f"cắt bỏ đoạn lỗi trong {summary['videos_repaired_count']} Video MP4 "
            f"(Tổng {summary['total_lines_removed']} dòng/khung [LOCKED_TITLE] đã xóa)!"
        )
        self._emit(
            status="idle" if not self.is_running else "running",
            current_step="✅ Đã hoàn tất Check Toàn Bộ!",
            progress=100.0,
            message=done_msg,
        )
        log_info("SCRIPT", done_msg)
        final_res = {
            **summary,
            "ideas": ideas_after,
            "message": done_msg,
        }
        self._check_repair_state["running"] = False
        self._check_repair_state["completed"] = True
        self._check_repair_state["progress"] = 100.0
        self._check_repair_state["status_text"] = done_msg
        self._check_repair_state["result"] = final_res
        return final_res

    def start_check_and_repair_async(
        self, custom_folder: Optional[str] = None
    ) -> Dict[str, Any]:
        """Khởi chạy Check Toàn Bộ trong luồng ngầm để giao diện nhận tiến độ thời gian thực từng giây mà không bao giờ bị treo HTTP."""
        st = getattr(self, "_check_repair_state", None)
        if isinstance(st, dict) and st.get("running"):
            return {
                "async_started": True,
                "running": True,
                "completed": False,
                "progress": st.get("progress", 5.0),
                "status_text": st.get("status_text", "⏳ Đang quét & dọn lỗi..."),
                "logs": list(st.get("logs", [])),
            }

        self._check_repair_state = {
            "running": True,
            "completed": False,
            "progress": 1.0,
            "status_text": "⚡ Đang khởi động Giai đoạn 1: Quét & dọn sạch toàn bộ Kịch bản (.txt)...",
            "logs": [],
            "result": None,
            "error": "",
        }

        def _bg_worker():
            try:
                self.check_and_repair_all_projects(custom_folder=custom_folder)
            except Exception as e:
                self.is_checking_repairing = False
                self._check_repair_state["running"] = False
                self._check_repair_state["completed"] = True
                self._check_repair_state["error"] = str(e)
                self._check_repair_state["status_text"] = (
                    f"❌ Lỗi khi Check Toàn Bộ: {e}"
                )

        t = threading.Thread(target=_bg_worker, daemon=True)
        t.start()
        return {
            "async_started": True,
            "running": True,
            "completed": False,
            "progress": 1.0,
            "status_text": self._check_repair_state["status_text"],
            "logs": [],
        }

    def get_check_and_repair_status(self) -> Dict[str, Any]:
        st = getattr(self, "_check_repair_state", None)
        if not isinstance(st, dict):
            return {
                "running": False,
                "completed": False,
                "progress": 0.0,
                "status_text": "",
                "logs": [],
                "result": None,
                "error": "",
            }
        return {
            "running": bool(st.get("running")),
            "completed": bool(st.get("completed")),
            "progress": float(st.get("progress", 0.0)),
            "status_text": str(st.get("status_text", "")),
            "logs": list(st.get("logs", [])),
            "result": st.get("result"),
            "error": str(st.get("error", "")),
        }

    def is_render_only_mode(self) -> bool:
        """Kiểm tra xem app đang bật chế độ CHỈ RENDER (Render-Only) trong config/config.json hay không."""
        try:
            cfg_p = self.root_dir / "config" / "config.json"
            if cfg_p.exists():
                data = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and "render_only_mode" in data:
                    return bool(data["render_only_mode"])
        except Exception:
            pass
        return False

    def _collect_nested_project_dirs(self, base_dir: Path, max_depth: int = 3) -> List[Path]:
        """Quét đệ quy tối đa `max_depth` tầng tìm các thư mục chứa kịch bản hợp lệ từ APP_VIET_KICH_BAN_MEXICO."""
        ignored = {"__pycache__", "stook", "bin", "backend", "frontend", "app", "logs", "lich_su_truyen", "adas_skills"}
        found: List[Path] = []
        seen: Set[str] = set()

        def _walk(cur: Path, depth: int) -> None:
            if not cur.exists() or not cur.is_dir() or depth > max_depth:
                return
            nm = cur.name.lower()
            if cur.name.startswith((".", "_")) or nm in ignored:
                return
            has_markers = any(
                (cur / fn).exists()
                for fn in (
                    "script_clean.txt",
                    "part_a.txt",
                    f"{cur.name}_KICH_BAN.txt",
                    f"{cur.name}_KB.txt",
                    "PMX_FULL_SCRIPT.txt",
                )
            )
            if has_markers and depth > 0:
                rk = str(cur.resolve())
                if rk not in seen:
                    seen.add(rk)
                    found.append(cur)
                return
            for sub in sorted(cur.iterdir(), key=lambda p: p.name.lower()):
                if sub.is_dir():
                    _walk(sub, depth + 1)

        _walk(base_dir, 0)
        return found

    def _alloc_next_render_id(self, preferred_id: str = "") -> str:
        """Cấp mã dự án sạch không đụng hàng trong `projects_dir` và `saved_ideas.json`."""
        cand = re.sub(r'[\\/:*?"<>|\s]+', "_", str(preferred_id or "").strip())
        if cand:
            return cand
        used = {p.name.upper() for p in self.projects_dir.iterdir() if p.is_dir()} if self.projects_dir.exists() else set()
        for it in self.load_saved_ideas():
            if it.get("ma_id"):
                used.add(str(it["ma_id"]).strip().upper())
        for idx in range(1, 10000):
            code = f"R{idx:04d}"
            if code not in used:
                return code
        return f"R{int(time.time())}"

    def _extract_title_from_seo_or_script(self, seo_text: str = "", script_text: str = "", fallback: str = "") -> str:
        for pat in (
            r"(?:PRIMARY[_\s]*TITLE|TIÊU ĐỀ CHÍNH|LOCKED[_\s]*TITLE|TÍTULO PRINCIPAL)\s*[:\-]\s*(.+)",
            r"^#\s+(.+)$",
        ):
            m = re.search(pat, str(seo_text or ""), flags=re.IGNORECASE | re.MULTILINE)
            if m and m.group(1).strip():
                return m.group(1).strip()[:120]
        for ln in str(script_text or "").splitlines():
            clean = ln.strip()
            if len(clean) >= 20 and not clean.startswith("["):
                return clean[:100]
        return fallback or "Historia Padre Mexico"

    def import_render_script_text(
        self,
        *,
        script_text: str,
        title_ja: str = "",
        ma_id: Optional[str] = None,
        seo_text: str = "",
        green_image_base64: str = "",
    ) -> Dict[str, Any]:
        """Nạp trực tiếp 1 kịch bản hoàn chỉnh (kèm SEO + THUMBNAIL-NENXANH tùy chọn) vào Kho Chờ Render."""
        raw_script = str(script_text or "").strip()
        if not raw_script:
            raise ValueError("Nội dung kịch bản trống!")

        mid = self._alloc_next_render_id(ma_id or "")
        cleaned_script, _ = self._sanitize_and_note_script_text(mid, raw_script, source_label="render_import_text")
        sc_chars = pure_char_count(cleaned_script)
        if sc_chars < MIN_RENDER_SCRIPT_CHARS:
            raise ValueError(
                f"Nội dung kịch bản quá ngắn ({sc_chars} ký tự thuần — tối thiểu {MIN_RENDER_SCRIPT_CHARS} ký tự)!"
            )

        proj_dir = self.projects_dir / mid
        renders_dir = proj_dir / "renders"
        renders_dir.mkdir(parents=True, exist_ok=True)
        for p_left in ("part_a.txt", "part_b.txt", "part_c.txt"):
            pf = proj_dir / p_left
            if pf.exists():
                try:
                    pf.unlink()
                except Exception:
                    pass

        (proj_dir / "script_clean.txt").write_text(cleaned_script, encoding="utf-8")
        (renders_dir / f"{mid}_KICH_BAN.txt").write_text(cleaned_script, encoding="utf-8")

        raw_seo = str(seo_text or "").strip()
        resolved_title = (
            str(title_ja or "").strip()[:120]
            or self._extract_title_from_seo_or_script(seo_text=raw_seo, script_text=cleaned_script, fallback=f"Historia [{mid}]")
        )
        idea_obj = parse_idea_input_block(resolved_title, custom_id=mid, channel_key="padre_mx")
        idea_obj["channel_key"] = "padre_mx"
        idea_obj["thumb_mode"] = "green_only"
        idea_obj["locked_title"] = resolved_title
        idea_obj["draft_title_ja"] = resolved_title
        idea_obj["source"] = "render_import"

        final_seo = raw_seo if len(raw_seo) >= 40 else self._build_fallback_seo_pack(mid, resolved_title, sc_chars, idea_obj, "")
        (proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").write_text(final_seo, encoding="utf-8")
        (renders_dir / f"{mid}_SEO.txt").write_text(final_seo, encoding="utf-8")

        if str(green_image_base64 or "").strip():
            import base64
            from channels.padre_mx.backend.renderer import _write_green_plate_stamp, compose_chatgpt_9_16_green_portrait_to_plate

            b64_clean = str(green_image_base64).split(",", 1)[-1].strip()
            raw_img = base64.b64decode(b64_clean)
            composed = compose_chatgpt_9_16_green_portrait_to_plate(raw_img)
            g_out = proj_dir / "THUMBNAIL-NENXANH.png"
            g_out.write_bytes(composed)
            _write_green_plate_stamp(g_out)

        now_ts = time.strftime("%Y-%m-%d %H:%M:%S")
        has_th, has_s, _ = self.has_thumbnail_and_seo_on_disk(mid, thumb_mode="green_only", idea=idea_obj)
        idea_obj.update({
            "has_script": True,
            "has_seo": has_s,
            "has_thumbnail": has_th,
            "has_video_mp4": False,
            "pure_char_count": sc_chars,
            "completed_parts_count": 3,
            "missing_parts": [],
            "status": "SCRIPT_DONE",
            "current_step": f"📝 Đã nạp KB Mexico ({sc_chars:,} chữ) — Sẵn sàng Render MP4",
            "updated_at": now_ts,
        })
        (proj_dir / "idea_info.json").write_text(json.dumps(idea_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        self._unmark_ids_deleted([mid])

        ideas = self.load_saved_ideas()
        ideas = [it for it in ideas if str(it.get("ma_id") or "") != mid]
        ideas.insert(0, idea_obj)
        self.save_ideas_list(ideas)
        self._last_disk_sync_ts = 0.0
        self._sync_projects_disk_state(force_restore_deleted=False)
        ideas_after = self.load_saved_ideas()
        log_info("SCRIPT", f"📥 Đã nạp kịch bản [{mid}] ({sc_chars:,} chữ) vào Hàng đợi Render.", project_id=mid)
        return {
            "ok": True,
            "ma_id": mid,
            "pure_char_count": sc_chars,
            "idea": next((x for x in ideas_after if x.get("ma_id") == mid), idea_obj),
            "ideas": ideas_after,
        }

    def import_render_uploaded_files(self, files: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Nhận danh sách file (.txt/.md kịch bản, _SEO.txt và THUMBNAIL-NENXANH.png base64) tải lên từ UI,
        tự động ghép cặp theo tên mã và nạp vào Hàng đợi Render.
        """
        if not files:
            raise ValueError("Chưa có file nào được chọn!")

        groups: Dict[str, Dict[str, str]] = {}
        loose_green_b64 = ""
        skipped: List[str] = []
        for f in files:
            fname = Path(str((f or {}).get("filename") or "")).name
            content = str((f or {}).get("content") or "")
            content_b64 = str((f or {}).get("content_base64") or "")
            if not fname or (not content.strip() and not content_b64.strip()):
                if fname:
                    skipped.append(fname)
                continue
            ext = Path(fname).suffix.lower()
            stem = Path(fname).stem
            up_fn = fname.upper()

            if ext in (".png", ".jpg", ".jpeg", ".webp"):
                b64_val = content_b64.strip() or (content.strip() if content.strip().startswith("data:") else "")
                if not b64_val:
                    skipped.append(fname)
                    continue
                m_img = re.match(r"^(.+?)_(?:THUMBNAIL.*|NENXANH.*|GREEN.*)$", stem, flags=re.IGNORECASE)
                gid = m_img.group(1) if m_img else ("_COMMON_GREEN" if ("NENXANH" in up_fn or "GREEN" in up_fn) else stem)
                if gid == "_COMMON_GREEN":
                    loose_green_b64 = b64_val
                else:
                    groups.setdefault(gid, {"script": "", "seo": "", "green_b64": "", "name": gid})["green_b64"] = b64_val
                continue

            if ext not in (".txt", ".md"):
                skipped.append(fname)
                continue
            m_pair = re.match(r"^(.+?)_(?:KICH_BAN|KB|SEO|TIEU_DE_VA_SEO_YOUTUBE|SCRIPT|MASTER)$", stem, flags=re.IGNORECASE)
            gid = m_pair.group(1) if m_pair else stem
            bucket = groups.setdefault(gid, {"script": "", "seo": "", "green_b64": "", "name": gid})
            if "SEO" in up_fn or "TIEU_DE" in up_fn:
                bucket["seo"] = content
            elif len(content) >= len(bucket["script"]):
                bucket["script"] = content

        script_buckets = [g for g in groups.values() if g["script"].strip()]
        seo_only_buckets = [g for g in groups.values() if not g["script"].strip() and g["seo"].strip()]
        if len(script_buckets) == 1 and len(seo_only_buckets) == 1 and not script_buckets[0]["seo"]:
            script_buckets[0]["seo"] = seo_only_buckets[0]["seo"]
            seo_only_buckets[0]["seo"] = ""
        if len(script_buckets) == 1 and loose_green_b64 and not script_buckets[0]["green_b64"]:
            script_buckets[0]["green_b64"] = loose_green_b64

        imported_ids: List[str] = []
        for gid, grp in groups.items():
            if not grp["script"].strip():
                continue
            safe_gid = re.sub(r'[\\/:*?"<>|\s]+', "_", gid).strip("_")[:48]
            if not safe_gid or safe_gid.lower() in ("script_clean", "script", "kich_ban", "story"):
                safe_gid = ""
            res = self.import_render_script_text(
                script_text=grp["script"],
                seo_text=grp["seo"],
                ma_id=safe_gid or None,
                green_image_base64=grp.get("green_b64") or loose_green_b64,
            )
            imported_ids.append(res["ma_id"])

        if not imported_ids:
            raise ValueError(
                f"Không tìm thấy file kịch bản hợp lệ nào (yêu cầu .txt/.md >= {MIN_RENDER_SCRIPT_CHARS} ký tự thuần)!"
            )

        ideas_after = self.load_saved_ideas()
        return {
            "ok": True,
            "imported_count": len(imported_ids),
            "imported_ids": imported_ids,
            "skipped": skipped,
            "total_count": len(ideas_after),
            "ideas": ideas_after,
        }

    def get_sibling_app_viet_dirs(self) -> Dict[str, Any]:
        """Tự động phát hiện thư mục đầu ra của APP_VIET_KICH_BAN_MEXICO nằm cạnh hoặc tại ổ D:\\."""
        parent = self.root_dir.parent
        cands = [
            ("projects_kho", "APP_VIET_KICH_BAN_MEXICO (projects_kho)", parent / "APP_VIET_KICH_BAN_MEXICO" / "projects_kho"),
            ("da_dua_di", "Kho Đã Viết KB + Nền Xanh (03_DA_DUA_DI)", parent / "APP_VIET_KICH_BAN_MEXICO" / "KHO_PHAN_LOAI" / "DAN_Y_CHIA_FOLDER" / "03_DA_DUA_DI_TAO_KICH_BAN"),
            ("projects_kho_d", "D:\\APP_VIET_KICH_BAN_MEXICO\\projects_kho", Path("D:/APP_VIET_KICH_BAN_MEXICO/projects_kho")),
        ]
        found: List[Dict[str, Any]] = []
        seen_paths: Set[str] = set()
        for key, label, p in cands:
            try:
                if p.exists() and p.is_dir():
                    rp = str(p.resolve())
                    if rp in seen_paths:
                        continue
                    seen_paths.add(rp)
                    ready_dirs = self._collect_nested_project_dirs(p, max_depth=2)
                    found.append({
                        "key": key,
                        "label": label,
                        "path": str(p),
                        "detected_projects": len(ready_dirs),
                    })
            except Exception:
                continue
        return {"ok": True, "dirs": found}

    def import_external_projects_folder(self, source_dir: str) -> Dict[str, Any]:
        """
        Nhập (Import) hàng loạt Kịch bản + THUMBNAIL-NENXANH.png + SEO được tạo từ App Viết Kịch Bản / USB / LAN vào Kho Chờ Render.
        """
        src_path = Path(source_dir).resolve()
        if not src_path.exists() or not src_path.is_dir():
            raise ValueError(f"Thư mục nguồn không tồn tại: {source_dir}")

        min_import_chars = MIN_RENDER_SCRIPT_CHARS if self.is_render_only_mode() else 9500
        imported_ids: List[str] = []
        self.projects_dir.mkdir(parents=True, exist_ok=True)

        def _copy_project_dir(s_dir: Path, mid: str):
            clean_mid = re.sub(r'[\\/:*?"<>|]+', "_", mid.strip())
            if not clean_mid:
                return
            dst_dir = self.projects_dir / clean_mid
            dst_dir.mkdir(parents=True, exist_ok=True)
            if s_dir.resolve() != dst_dir.resolve():
                for item in s_dir.rglob("*"):
                    if item.is_file() and item.name != ".deleted_by_user":
                        rel = item.relative_to(s_dir)
                        target_f = dst_dir / rel
                        target_f.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            shutil.copy2(item, target_f)
                        except Exception:
                            pass
            del_m = dst_dir / ".deleted_by_user"
            if del_m.exists():
                try:
                    del_m.unlink()
                except Exception:
                    pass
            if any(
                (dst_dir / fn).exists()
                for fn in ("script_clean.txt", "part_a.txt", "part_b.txt", "part_c.txt", f"{clean_mid}_KICH_BAN.txt", f"{clean_mid}_KB.txt", "PMX_FULL_SCRIPT.txt")
            ):
                if clean_mid not in imported_ids:
                    imported_ids.append(clean_mid)

        direct_markers = (
            src_path / "script_clean.txt",
            src_path / "part_a.txt",
            src_path / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
            src_path / "idea_info.json",
            src_path / f"{src_path.name}_KICH_BAN.txt",
            src_path / f"{src_path.name}_KB.txt",
        )
        if any(m.exists() for m in direct_markers):
            _copy_project_dir(src_path, src_path.name)
        else:
            for sd in self._collect_nested_project_dirs(src_path, max_depth=3):
                _copy_project_dir(sd, sd.name)

            loose_groups: Dict[str, List[Path]] = {}
            for f in sorted(src_path.iterdir()):
                if not f.is_file() or f.suffix.lower() not in (".txt", ".png", ".jpg", ".jpeg", ".webp", ".mp4"):
                    continue
                stem = f.stem
                m_id = re.match(
                    r"^([A-Za-z0-9]+(?:_[0-9]+)?)_(?:KICH_BAN|KB|SEO|THUMBNAIL|MASTER|SCRIPT)",
                    stem,
                    flags=re.IGNORECASE,
                )
                gid = m_id.group(1).upper() if m_id else re.sub(r"_(?:KICH_BAN|KB|SEO|THUMBNAIL.*)$", "", stem, flags=re.IGNORECASE).strip()
                if gid:
                    loose_groups.setdefault(gid, []).append(f)

            for gid, files_list in loose_groups.items():
                dst_dir = self.projects_dir / gid
                renders_dir = dst_dir / "renders"
                for lf in files_list:
                    up_n = lf.name.upper()
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    renders_dir.mkdir(parents=True, exist_ok=True)
                    if lf.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                        if "NENXANH" in up_n or "GREEN" in up_n or self.is_render_only_mode():
                            shutil.copy2(lf, dst_dir / "THUMBNAIL-NENXANH.png")
                        else:
                            shutil.copy2(lf, renders_dir / f"{gid}_THUMBNAIL_1.png")
                    elif "SEO" in up_n or "TIEU_DE" in up_n:
                        shutil.copy2(lf, dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt")
                        shutil.copy2(lf, renders_dir / f"{gid}_SEO.txt")
                    elif lf.suffix.lower() == ".txt":
                        txt_c = lf.read_text(encoding="utf-8", errors="ignore")
                        if pure_char_count(txt_c) >= min_import_chars:
                            shutil.copy2(lf, dst_dir / "script_clean.txt")
                            shutil.copy2(lf, renders_dir / f"{gid}_KICH_BAN.txt")
                has_sc, _, _ = self.has_valid_script_on_disk(gid)
                self.has_thumbnail_and_seo_on_disk(gid)
                if has_sc and gid not in imported_ids:
                    imported_ids.append(gid)

        if imported_ids:
            self._unmark_ids_deleted(imported_ids)
        self._sync_projects_disk_state(force_restore_deleted=False)
        ideas_after = self.load_saved_ideas()
        log_info(
            "SCRIPT",
            f"📥 Đã nhập thành công {len(imported_ids)} dự án vào Kho Chờ Render từ [{source_dir}]: {imported_ids}",
        )
        return {
            "ok": True,
            "success": True,
            "imported_count": len(imported_ids),
            "imported_ids": imported_ids,
            "total_count": len(ideas_after),
            "ideas": ideas_after,
        }

    def _ensure_default_idea_seeded(self):
        """Khởi tạo sẵn mẫu đầu vào PADRE MX V3.0 của người dùng nếu danh sách đang trống."""
        ideas = self.load_saved_ideas()
        if not ideas:
            max_stt, ever_used = self._load_idea_id_counter_state()
            next_seq = max_stt + 1
            next_id = format_project_ma_id(
                self.get_machine_code(), "padre_mx", next_seq
            )
            ever_used.add(next_id)
            self._save_idea_id_counter_state(next_seq, ever_used)
            sample_raw = (
                "P01 — Mi hijo y mi nuera me echaron de la casa que construí ladrillo por ladrillo; al día siguiente el notario leyó la cláusula de donación revocable que firmé hace diez años.\n"
                "VI: Con trai và con dâu đuổi người cha già khỏi ngôi nhà ông tự tay xây từng viên gạch; hôm sau công chứng viên đọc điều khoản thu hồi tặng cho có điều kiện.\n"
                "Keyword: historias de reflexión, drama familiar méxico, padre anciano, justicia familiar, herencia\n"
                "Evidence: Escritura original con cláusula de usufructo vitalicio y revocación por ingratitud\n"
                "Reveal: La casa y el taller mecánico nunca pasaron a nombre del hijo sin la firma del usufructuario\n"
                "Capacity: PASS"
            )
            parsed = parse_idea_input_block(sample_raw, custom_id=next_id)
            self.save_ideas_list([parsed])

    def add_or_update_ideas_bulk_from_raw(
        self,
        raw_text: str,
        custom_id: Optional[str] = None,
        use_original_title: bool = False,
        channel_key: Optional[str] = None,
        machine_code: Optional[str] = None,
        thumb_mode: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Lưu danh sách tiêu đề, mỗi lần chỉ một yêu cầu. Không khóa thì hai yêu cầu cùng lúc có thể nhận trùng mã."""
        with self.ideas_io_lock:
            return self._add_or_update_ideas_bulk_locked(
                raw_text,
                custom_id=custom_id,
                use_original_title=use_original_title,
                channel_key=channel_key,
                machine_code=machine_code,
                thumb_mode=thumb_mode,
            )

    def _add_or_update_ideas_bulk_locked(
        self,
        raw_text: str,
        custom_id: Optional[str] = None,
        use_original_title: bool = False,
        channel_key: Optional[str] = None,
        machine_code: Optional[str] = None,
        thumb_mode: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Phân tích danh sách tiêu đề người dùng dán (MỖI TIÊU ĐỀ 1 DÒNG),
        tự động bỏ qua mọi Mã đầu dòng và gán Mã sản video theo định dạng `{MA_MAY}_{KEY_TAG}_{STT_3_SO}`
        (VD: `MAY1_MXC_001`, `MAY1_HL_002`, `MAY1_MF_003`):
        - STT luôn tăng nối tiếp từ mốc lớn nhất trên máy (kể cả sau khi xóa tiêu đề cũ).
        - Lưu lại mã vào bộ đếm bền vững, tuyệt đối không bao giờ trùng mã.
        - Giữ nguyên toàn bộ mã dự án cũ (`1`, `2`, `3`...) đã tồn tại trước đó.
        """
        blocks = split_raw_text_into_idea_blocks(raw_text)
        if not blocks:
            cleaned_single = clean_single_title_line(raw_text)
            blocks = [cleaned_single] if cleaned_single else [raw_text.strip()]
        # Kiểm tra trước khi cấp mã để không tạo dự án rỗng và không tốn mã.
        blocks = [b for b in blocks if idea_block_has_title(b)]
        if not blocks:
            raise ValueError("Chưa có tiêu đề nào. Hãy nhập ít nhất một dòng có nội dung tiêu đề.")

        self._sync_projects_disk_state()
        ideas = self.load_saved_ideas()
        existing_ids = {str(it.get("ma_id")).strip() for it in ideas if it.get("ma_id")}
        saved_items: List[Dict[str, Any]] = []
        new_items_to_append: List[Dict[str, Any]] = []

        eff_machine = (
            normalize_machine_code(machine_code)
            if machine_code
            else self.get_machine_code()
        )
        # Đọc bộ đếm Mã Tiêu Đề lớn nhất từng được cấp phát trên máy để tăng nối tiếp không trùng
        max_stt, ever_used_ids = self._load_idea_id_counter_state(list(existing_ids))
        used_seqs = {
            extract_ma_id_sequence(x)
            for x in (existing_ids | ever_used_ids)
            if extract_ma_id_sequence(x) > 0
        }
        next_num = max_stt + 1
        final_dir_path = (
            Path(self.final_video_dir)
            if getattr(self, "final_video_dir", None)
            else None
        )

        for block_str in blocks:
            block_probe = re.sub(
                r"^(?:(?:#|\*|\-|\•)\s*)?\d{1,4}\s*[\.\)\-—–:：]+\s*",
                "",
                (block_str or "").strip(),
            )
            block_ck, _ = _detect_channel_key_and_strip_tag(
                block_probe, explicit_channel_key=channel_key
            )
            while True:
                cand_id = format_project_ma_id(eff_machine, block_ck, next_num)
                if (
                    next_num in used_seqs
                    or cand_id in existing_ids
                    or cand_id in ever_used_ids
                    or str(next_num) in existing_ids
                    or (self.projects_dir / cand_id).exists()
                    or (
                        final_dir_path is not None
                        and (final_dir_path / cand_id).exists()
                    )
                ):
                    next_num += 1
                    continue
                break
            assigned_id = format_project_ma_id(eff_machine, block_ck, next_num)
            used_seqs.add(next_num)
            ever_used_ids.add(assigned_id)
            max_stt = max(max_stt, next_num)
            next_num += 1

            parsed = parse_idea_input_block(
                block_str, custom_id=assigned_id, channel_key=block_ck
            )
            from channels.padre_mx.backend.renderer import normalize_thumb_mode

            parsed["thumb_mode"] = (
                "both"
                if block_ck in ("homeless", "mafia")
                else normalize_thumb_mode(thumb_mode)
            )
            parsed["use_original_title"] = bool(use_original_title)
            if use_original_title and parsed.get("draft_title_ja"):
                parsed["locked_title"] = parsed["draft_title_ja"]
                parsed["current_step"] = (
                    "📌 Đã khóa Tiêu đề gốc (Bỏ qua Skill 01) — Sẵn sàng tạo Giàn ý (Skill 02)"
                )
            mid_cur = parsed["ma_id"]
            existing_ids.add(mid_cur)
            ever_used_ids.add(mid_cur)

            # Bảo toàn tiến độ nếu mã này đã có sẵn kịch bản / thumbnail / SEO trên ổ cứng
            has_sc_disk, _, sc_chars_disk = self.has_valid_script_on_disk(mid_cur)
            has_th_disk, has_seo_disk, th_path_disk = (
                self.has_thumbnail_and_seo_on_disk(mid_cur)
            )
            if has_sc_disk:
                parsed["has_script"] = True
                parsed["pure_char_count"] = sc_chars_disk
                parsed["completed_parts_count"] = 3
                parsed["missing_parts"] = []
                parsed["has_thumbnail"] = has_th_disk
                parsed["has_seo"] = has_seo_disk
                if th_path_disk:
                    parsed["thumbnail_path"] = th_path_disk
                parsed["status"] = "SCRIPT_DONE"
                parsed["current_step"] = (
                    f"📝 Đã xong Kịch bản ({sc_chars_disk:,} chữ) & {1 if has_th_disk else 0}/1 Thumbnail — Sẵn sàng Render MP4"
                )

            replaced = False
            for i, it in enumerate(ideas):
                if it.get("ma_id") == mid_cur:
                    if it.get("locked_title") and has_sc_disk:
                        parsed["locked_title"] = it["locked_title"]
                    ideas[i] = parsed
                    replaced = True
                    break
            if not replaced:
                new_items_to_append.append(parsed)

            proj_dir = self.projects_dir / mid_cur
            proj_dir.mkdir(parents=True, exist_ok=True)
            del_marker = proj_dir / ".deleted_by_user"
            if del_marker.exists():
                try:
                    del_marker.unlink()
                except Exception:
                    pass
            (proj_dir / "idea_info.json").write_text(
                json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if use_original_title and parsed.get("draft_title_ja"):
                orig_t_val = parsed["draft_title_ja"].strip()
                direct_s2_txt = (
                    "================================================================================\n"
                    "📌 CHẾ ĐỘ SỬ DỤNG TIÊU ĐỀ GỐC (BỎ QUA SKILL 01 — KHÓA TRỰC TIẾP TIÊU ĐỀ GỐC)\n"
                    "================================================================================\n"
                    f"LOCKED_TITLE: {orig_t_val}\n"
                    f"CURRENT_FINAL_TITLE: {orig_t_val}\n"
                    f"USE_ORIGINAL_TITLE: YES\n"
                    f"STEP3_HANDOFF: Tạo trực tiếp Giàn ý 7 Phần (Skill 02) từ Tiêu đề gốc đã khóa.\n"
                )
                (proj_dir / "step2_title_thumbnail.txt").write_text(
                    direct_s2_txt, encoding="utf-8"
                )
                (proj_dir / "step2_prompt_ready.txt").write_text(
                    self._build_step3_prompt(
                        mid_cur, orig_t_val, step2_context="", in_same_chat=False
                    ),
                    encoding="utf-8",
                )
            else:
                (proj_dir / "step2_prompt_ready.txt").write_text(
                    build_step2_prompt_from_idea(parsed, self.get_step2_template()),
                    encoding="utf-8",
                )
            saved_items.append(parsed)

        # Lưu ngay mốc mã lớn nhất vào bộ đếm bền vững để không bao giờ bị trùng lặp
        self._save_idea_id_counter_state(max_stt, ever_used_ids)

        if saved_items:
            self._unmark_ids_deleted([it.get("ma_id", "") for it in saved_items])

        if new_items_to_append:
            ideas = ideas + new_items_to_append

        self.save_ideas_list(ideas)
        self._last_disk_sync_ts = 0.0
        self._sync_projects_disk_state()
        ids_str = ", ".join([f"#{it.get('ma_id', '')}" for it in saved_items])
        log_info(
            "SCRIPT",
            f"📥 Đã phân tích và lưu {len(saved_items)} tiêu đề theo Mã lũy tiến không trùng vào Kho Dự Án: [{ids_str}] (Mốc mã hiện tại: #{max_stt})",
        )
        return saved_items

    def add_or_update_idea_from_raw(
        self,
        raw_text: str,
        custom_id: Optional[str] = None,
        use_original_title: bool = False,
        channel_key: Optional[str] = None,
        thumb_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Phân tích khối văn bản người dùng dán vào và lưu vào danh sách."""
        items = self.add_or_update_ideas_bulk_from_raw(
            raw_text,
            custom_id=custom_id,
            use_original_title=use_original_title,
            channel_key=channel_key,
            thumb_mode=thumb_mode,
        )
        return (
            items[0]
            if items
            else parse_idea_input_block(
                raw_text, custom_id=custom_id, channel_key=channel_key
            )
        )

    def set_ideas_channel_key(
        self,
        channel_key: str,
        ma_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Đổi `channel_key` (`padre_mx` hoặc `homeless`) cho 1 hoặc nhiều mã dự án trong Kho Dự Án."""
        from channels.padre_mx.backend.logger_service import normalize_channel_key

        norm_ck = normalize_channel_key(channel_key)
        target_set = (
            {str(x).strip() for x in ma_ids if str(x).strip()}
            if ma_ids is not None
            else None
        )
        with self.ideas_io_lock:
            ideas = self.load_saved_ideas()
            updated_ids: List[str] = []
            for it in ideas:
                mid = str(it.get("ma_id", "")).strip()
                if not mid:
                    continue
                if target_set is not None and mid not in target_set:
                    continue
                it["channel_key"] = norm_ck
                if norm_ck in ("homeless", "mafia"):
                    it["thumb_mode"] = "both"
                proj_dir = self.projects_dir / mid
                proj_dir.mkdir(parents=True, exist_ok=True)
                try:
                    (proj_dir / "idea_info.json").write_text(
                        json.dumps(it, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    if not it.get("has_script"):
                        if it.get("use_original_title") and it.get("draft_title_ja"):
                            (proj_dir / "step2_prompt_ready.txt").write_text(
                                self._build_step3_prompt(
                                    mid,
                                    it["draft_title_ja"],
                                    step2_context="",
                                    in_same_chat=False,
                                ),
                                encoding="utf-8",
                            )
                        else:
                            (proj_dir / "step2_prompt_ready.txt").write_text(
                                build_step2_prompt_from_idea(
                                    it, self.get_step2_template()
                                ),
                                encoding="utf-8",
                            )
                except Exception:
                    pass
                updated_ids.append(mid)
            if updated_ids:
                self.save_ideas_list(ideas)
                log_info(
                    "SCRIPT",
                    f"🔑 Đã cập nhật Kênh (`channel_key={norm_ck}`) cho {len(updated_ids)} mã dự án: {updated_ids}",
                )
            return ideas

    def set_ideas_thumb_mode(
        self,
        thumb_mode: str,
        ma_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Chuyển đổi chế độ Thumbnail (`both`: 2 ảnh | `green_only`: chỉ 1 ảnh nền xanh 9:16 cho `padre_mx`)."""
        from channels.padre_mx.backend.logger_service import normalize_channel_key
        from channels.padre_mx.backend.renderer import normalize_thumb_mode

        norm_tm = normalize_thumb_mode(thumb_mode)
        target_set = (
            {str(x).strip() for x in ma_ids if str(x).strip()}
            if ma_ids is not None
            else None
        )
        with self.ideas_io_lock:
            ideas = self.load_saved_ideas()
            updated_ids: List[str] = []
            for it in ideas:
                mid = str(it.get("ma_id", "")).strip()
                if not mid:
                    continue
                if target_set is not None and mid not in target_set:
                    continue
                ck_it = normalize_channel_key(it.get("channel_key") or "padre_mx")
                eff_tm = "both" if ck_it in ("homeless", "mafia") else norm_tm
                it["thumb_mode"] = eff_tm
                proj_dir = self.projects_dir / mid
                proj_dir.mkdir(parents=True, exist_ok=True)
                try:
                    (proj_dir / "idea_info.json").write_text(
                        json.dumps(it, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
                updated_ids.append(mid)
            if updated_ids:
                self.save_ideas_list(ideas)
                self._sync_projects_disk_state()
                log_info(
                    "SCRIPT",
                    f"🖼️ Đã cập nhật chế độ Thumbnail (`thumb_mode={norm_tm}`) cho {len(updated_ids)} dự án: {updated_ids}",
                )
            return self.load_saved_ideas()

    def set_ideas_title_mode(
        self,
        use_original_title: bool,
        ma_ids: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Chuyển đổi chế độ xử lý tiêu đề (`use_original_title = True` dùng tiêu đề gốc vào thẳng Skill 02,
        hoặc `False` chạy như cũ qua Skill 01) cho các mã cụ thể hoặc toàn bộ các mã chưa xong kịch bản.
        """
        target_set = (
            {str(x).strip() for x in ma_ids if str(x).strip()}
            if ma_ids is not None
            else None
        )
        with self.ideas_io_lock:
            ideas = self.load_saved_ideas()
            updated_ids: List[str] = []
            for it in ideas:
                mid = str(it.get("ma_id", "")).strip()
                if not mid:
                    continue
                if target_set is not None:
                    if mid not in target_set:
                        continue
                else:
                    if it.get("has_script") or it.get("status") in (
                        "SCRIPT_DONE",
                        "COMPLETED_VIDEO",
                    ):
                        continue

                it["use_original_title"] = bool(use_original_title)
                orig_t_val = (
                    it.get("draft_title_ja")
                    or it.get("locked_title")
                    or it.get("summary_vi")
                    or ""
                ).strip()
                proj_dir = self.projects_dir / mid
                proj_dir.mkdir(parents=True, exist_ok=True)

                if use_original_title:
                    if orig_t_val:
                        it["locked_title"] = orig_t_val
                    if not it.get("has_script"):
                        it["current_step"] = (
                            "📌 Đã khóa Tiêu đề gốc (Bỏ qua Skill 01) — Sẵn sàng tạo Giàn ý (Skill 02)"
                        )
                    if orig_t_val:
                        direct_s2_txt = (
                            "================================================================================\n"
                            "📌 CHẾ ĐỘ SỬ DỤNG TIÊU ĐỀ GỐC (BỎ QUA SKILL 01 — KHÓA TRỰC TIẾP TIÊU ĐỀ GỐC)\n"
                            "================================================================================\n"
                            f"LOCKED_TITLE: {orig_t_val}\n"
                            f"CURRENT_FINAL_TITLE: {orig_t_val}\n"
                            f"USE_ORIGINAL_TITLE: YES\n"
                            f"STEP3_HANDOFF: Tạo trực tiếp Giàn ý 7 Phần (Skill 02) từ Tiêu đề gốc đã khóa.\n"
                        )
                        try:
                            (proj_dir / "step2_title_thumbnail.txt").write_text(
                                direct_s2_txt, encoding="utf-8"
                            )
                            (proj_dir / "step2_prompt_ready.txt").write_text(
                                self._build_step3_prompt(
                                    mid,
                                    orig_t_val,
                                    step2_context="",
                                    in_same_chat=False,
                                ),
                                encoding="utf-8",
                            )
                        except Exception:
                            pass
                else:
                    if not it.get("has_script"):
                        if it.get("locked_title") == it.get("draft_title_ja"):
                            it["locked_title"] = ""
                        it["current_step"] = (
                            "🔄 Chế độ Chạy Như Cũ (Qua Skill 01 viết lại 5 tiêu đề mới)"
                        )
                        s2_f = proj_dir / "step2_title_thumbnail.txt"
                        if s2_f.exists():
                            try:
                                s2_c = s2_f.read_text(encoding="utf-8", errors="ignore")
                                if "USE_ORIGINAL_TITLE: YES" in s2_c:
                                    s2_f.unlink()
                            except Exception:
                                pass
                        try:
                            (proj_dir / "step2_prompt_ready.txt").write_text(
                                build_step2_prompt_from_idea(
                                    it, self.get_step2_template()
                                ),
                                encoding="utf-8",
                            )
                        except Exception:
                            pass

                try:
                    (proj_dir / "idea_info.json").write_text(
                        json.dumps(it, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
                updated_ids.append(mid)

            if updated_ids:
                self.save_ideas_list(ideas)
                mode_str = (
                    "📌 DÙNG TIÊU ĐỀ GỐC (Vào thẳng Skill 02)"
                    if use_original_title
                    else "🔄 CHẠY NHƯ CŨ (Qua Skill 01)"
                )
                log_info(
                    "SCRIPT",
                    f"🎯 Đã chuyển chế độ xử lý tiêu đề sang [{mode_str}] cho {len(updated_ids)} mã: {updated_ids}",
                )
            return ideas

    def delete_idea(
        self, ma_id: str, delete_from_disk: bool = False
    ) -> List[Dict[str, Any]]:
        target = (ma_id or "").strip()
        deleted_paths: List[str] = []
        protected_skips: List[Dict[str, Any]] = []
        with self.ideas_io_lock:
            before_list = self.load_saved_ideas()
            all_known = [
                str(it.get("ma_id", "")).strip()
                for it in before_list
                if it.get("ma_id")
            ]
            if target:
                all_known.append(target)
            max_id, used_ids = self._load_idea_id_counter_state(all_known)
            self._save_idea_id_counter_state(max_id, used_ids)

            self._mark_ids_deleted([target])
            ideas = [
                it for it in before_list if str(it.get("ma_id", "")).strip() != target
            ]
            self.save_ideas_list(ideas)
            for extra_fp in (
                self.root_dir / "app" / "saved_ideas.json",
                self._get_persistent_appdata_dir() / "saved_ideas_backup.json",
            ):
                if extra_fp.exists():
                    try:
                        extra_fp.write_text(
                            json.dumps(ideas, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                    except Exception:
                        pass

            # Mặc định CHỈ xóa khỏi danh sách App, GIỮ NGUYÊN 100% folder/file trên ổ đĩa;
            # kể cả khi bật delete_from_disk=True vẫn khóa bảo vệ thư mục liên kết ngoài/LAN/Cloud/Symlink và chỉ đưa folder nội bộ vào Thùng Rác!
            deleted_paths = self._force_delete_project_folder_and_files(
                target, delete_from_disk=bool(delete_from_disk)
            )
            protected_skips = list(getattr(self, "_last_protected_link_skips", []) or [])
            self._last_delete_summary = {
                "mode": "recycle_bin" if delete_from_disk else "app_list_only",
                "removed_count": 1 if target else 0,
                "deleted_disk_count": len(deleted_paths),
                "deleted_paths": deleted_paths,
                "protected_link_skipped_count": len(protected_skips),
                "protected_skips": protected_skips,
            }

        if delete_from_disk and deleted_paths:
            log_info(
                "SCRIPT",
                f"♻️ Đã gỡ mã [{target}] khỏi App và chuyển {len(deleted_paths)} folder nội bộ vào Thùng Rác Windows (Còn {len(ideas)} mã).",
                project_id=target,
            )
        elif protected_skips:
            log_warn(
                "SCRIPT",
                f"🛡️ Đã gỡ mã [{target}] khỏi danh sách App — KHÓA BẢO VỆ {len(protected_skips)} folder liên kết/ngoài, GIỮ NGUYÊN 100% file trên đĩa!",
                project_id=target,
            )
        else:
            log_info(
                "SCRIPT",
                f"📋 Đã gỡ mã [{target}] khỏi danh sách trên App (GIỮ NGUYÊN 100% thư mục & file trên ổ đĩa — Còn {len(ideas)} mã).",
                project_id=target,
            )
        return ideas

    def delete_all_ideas(self, delete_from_disk: bool = False) -> List[Dict[str, Any]]:
        deleted_folders_cnt = 0
        protected_skips_total: List[Dict[str, Any]] = []
        with self.ideas_io_lock:
            old_ideas = self.load_saved_ideas()
            count = len(old_ideas)
            all_ids = [
                str(it.get("ma_id", "")).strip() for it in old_ideas if it.get("ma_id")
            ]
            ignore_sys_dirs = {
                "renders",
                "assets",
                "sentences",
                "stook",
                "ssd_render_staging",
                "__pycache__",
            }
            if self.projects_dir.exists():
                for p_dir in self.projects_dir.iterdir():
                    if p_dir.is_dir():
                        nm = p_dir.name.strip()
                        if (
                            nm
                            and not nm.startswith(".")
                            and not nm.startswith("_")
                            and nm.lower() not in ignore_sys_dirs
                        ):
                            all_ids.append(nm)

            for disk_mid in self._list_all_existing_project_ids_on_disk().keys():
                if disk_mid and disk_mid not in all_ids:
                    all_ids.append(disk_mid)

            # Lưu lại mốc Mã Tiêu Đề lớn nhất trước khi xóa hết để lần thêm sau tiếp tục tăng lên, không trùng lại
            max_id, used_ids = self._load_idea_id_counter_state(all_ids)
            self._save_idea_id_counter_state(max_id, used_ids)

            self._mark_ids_deleted(all_ids)
            self.save_ideas_list([])
            for extra_fp in (
                self.root_dir / "app" / "saved_ideas.json",
                self._get_persistent_appdata_dir() / "saved_ideas_backup.json",
            ):
                if extra_fp.exists():
                    try:
                        extra_fp.write_text("[]", encoding="utf-8")
                    except Exception:
                        pass

            if delete_from_disk:
                for mid in set(all_ids):
                    if mid:
                        removed = self._force_delete_project_folder_and_files(
                            mid, delete_from_disk=True
                        )
                        if removed:
                            deleted_folders_cnt += 1
                        skips = list(getattr(self, "_last_protected_link_skips", []) or [])
                        if skips:
                            protected_skips_total.extend(skips)

            self._last_delete_summary = {
                "mode": "recycle_bin" if delete_from_disk else "app_list_only",
                "removed_count": count,
                "deleted_disk_count": deleted_folders_cnt,
                "protected_link_skipped_count": len(protected_skips_total),
                "protected_skips": protected_skips_total,
            }

        if delete_from_disk:
            log_info(
                "SCRIPT",
                f"♻️ Đã xóa khỏi App {count} mã | Đưa {deleted_folders_cnt} folder nội bộ vào Thùng Rác | Bảo vệ {len(protected_skips_total)} folder liên kết/ngoài (Mốc mã #{max_id}).",
            )
        else:
            log_info(
                "SCRIPT",
                f"📋 Đã gỡ toàn bộ {count} mã khỏi danh sách trên App (GIỮ NGUYÊN 100% thư mục & file trên ổ đĩa — Mốc mã lưu giữ: #{max_id}).",
            )
        return []

    def _update_idea_record(self, ma_id: str, **fields):
        with self.ideas_io_lock:
            ideas = self.load_saved_ideas()
            for it in ideas:
                if it.get("ma_id") == ma_id:
                    for k, v in fields.items():
                        it[k] = v
                    it["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    proj_dir = self.projects_dir / ma_id
                    proj_dir.mkdir(parents=True, exist_ok=True)
                    (proj_dir / "idea_info.json").write_text(
                        json.dumps(it, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    break
            self.save_ideas_list(ideas)

    def _build_fallback_seo_pack(
        self,
        ma_id: str,
        locked_title: str,
        total_pure: int,
        idea: Dict[str, Any],
        step2_out: str,
    ) -> str:
        """
        Tạo gói SEO & Thumbnail từ dữ liệu Step 1/2 + Idea khi chạy ở chế độ
        bỏ qua Chrome (đã có sẵn kịch bản) hoặc khi Step 6 bị quá thời gian chờ.
        - Nếu `channel_key == "homeless"`: xuất gói SEO chuẩn `HOMELESS V3.0` (`en-US`, 1 ảnh `THUMBNAIL.png` 16:9 không dùng ảnh nền xanh).
        - Nếu `channel_key == "padre_mx"`: xuất gói SEO & Thumbnail 80/20 chuẩn `PADRE MX V3.0` (`es-MX`).
        """
        ck_seo = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
        if ck_seo == "mafia":
            kw_en = (
                idea.get("keywords_ja")
                or "mafia boss story, mafia romance, underestimated maid, emotional justice, waitress story, billionaire mafia"
            )
            summary_vi = idea.get("summary_vi") or ""
            evidence = (
                idea.get("proof_object")
                or "encrypted security footage and signed syndicate ledger"
            )
            setting = (
                idea.get("boi_canh_su_kien")
                or "a luxury mafia estate and private penthouse in the US"
            )
            return (
                f"ID: {ma_id}\n"
                f"COMPLETED_STEP: STEP 6 — MAFIA × MAID V2.0 SEO & 16:9 THUMBNAIL PACK (NO GREEN SCREEN PORTRAIT)\n"
                f"CURRENT_FINAL_TITLE:\n{locked_title}\n\n"
                f"SUPPORTING_TITLES_EN_US:\n"
                f"1. {locked_title[:95]}\n"
                f"2. They Humiliated the Quiet Maid Until the Feared Mafia Boss Walked Into the Room\n\n"
                f"YOUTUBE_DESCRIPTION_EN_US:\n"
                f"{locked_title}\n\n"
                f"Everyone in ({setting}) underestimated the quiet woman in the uniform, never realizing the extraordinary skill and truth she carried ({evidence}). "
                f"When the most feared Mafia Boss stepped in and uncovered what really happened, those who humiliated her faced a reckoning they never saw coming.\n"
                f"Listen to this full 7-part American emotional justice & Mafia storytelling audio drama until the very end.\n\n"
                f"▼ Subscribe to the channel, leave your thoughts in the comments, and share this story.\n"
                f"#MafiaStory #MafiaRomance #EmotionalJustice #UnderestimatedWoman #Storytime\n\n"
                f"YOUTUBE_TAGS_EN_US:\n"
                f"{kw_en}, mafia boss story, mafia romance story, maid and mafia boss, underestimated woman, emotional justice story, american audio drama, billionaire romance, revenge story\n\n"
                f"VIETNAMESE_SUMMARY:\n{summary_vi}\n\n"
                f"<THUMBNAIL_PROMPT_1>\n"
                f"Generate a brand-new standalone 16:9 horizontal YouTube thumbnail (size 1536x1024) for an American Mafia Boss × Maid/Waitress emotional justice story.\n"
                f"- Photorealistic cinematic scene in {setting}: a powerful, sharply dressed Mafia Boss in a tailored dark suit standing protectively beside a composed young maid/waitress holding ({evidence}), while an arrogant socialite or manager looks on in shock.\n"
                f"- High-contrast bold uppercase English hook text (3-5 words) in bright Yellow and White with heavy black stroke in the upper-left corner.\n"
                f"- Dramatic luxury lighting, 8k photorealistic DSLR quality, intense emotional tension.\n"
                f"</THUMBNAIL_PROMPT_1>\n\n"
                f"PURE_CHARACTER_COUNT: {total_pure:,} ký tự (~{round(total_pure / 820)} phút giọng đọc en-US)\n"
            )

        if ck_seo == "homeless":
            kw_en = (
                idea.get("keywords_ja")
                or "homeless story, abandoned house, hidden legacy, emotional storytelling, life lessons, kindness rewarded"
            )
            summary_vi = idea.get("summary_vi") or ""
            evidence = (
                idea.get("proof_object")
                or "sealed county property deed and notarized estate trust"
            )
            setting = (
                idea.get("boi_canh_su_kien")
                or "an abandoned American house and county clerk office"
            )
            return (
                f"ID: {ma_id}\n"
                f"COMPLETED_STEP: STEP 6 — HOMELESS STORY V3.0 SEO & 16:9 THUMBNAIL PACK (NO GREEN SCREEN PORTRAIT)\n"
                f"CURRENT_FINAL_TITLE:\n{locked_title}\n\n"
                f"SUPPORTING_TITLES_EN_US:\n"
                f"1. {locked_title[:95]}\n"
                f"2. Everyone Thought the Old Homeless Man Had Nothing Until the County Clerk Opened the Safe\n\n"
                f"YOUTUBE_DESCRIPTION_EN_US:\n"
                f"{locked_title}\n\n"
                f"For years, everyone walked past an elderly homeless man without realizing the quiet sacrifice and truth he carried inside an old weather-worn folder. "
                f"When a buried legal record ({evidence}) finally came to light in ({setting}), the people who looked down on him learned a lesson they would never forget.\n"
                f"Listen to this full 7-part American emotional story of dignity, resilience, and hidden legacy until the very end.\n\n"
                f"▼ Subscribe to the channel, leave your thoughts in the comments, and share this story.\n"
                f"#HomelessStory #AbandonedProperty #HiddenLegacy #EmotionalStory #LifeLessons\n\n"
                f"YOUTUBE_TAGS_EN_US:\n"
                f"{kw_en}, homeless story, abandoned house story, hidden legacy, emotional storytelling, kindness rewarded, american family drama, life lessons story, billionaire in disguise, county deed reveal\n\n"
                f"VIETNAMESE_SUMMARY:\n{summary_vi}\n\n"
                f"<THUMBNAIL_PROMPT_1>\n"
                f"Generate a brand-new standalone 16:9 horizontal YouTube thumbnail (size 1536x1024) for an American Homeless & Abandoned Property emotional storytelling video.\n"
                f"- Photorealistic kinematic scene in {setting}: an elderly weathered homeless man in a worn coat holding a sealed legal document ({evidence}) while a shocked property owner or attorney looks on in disbelief.\n"
                f"- High-contrast bold uppercase English hook text (3-5 words) in bright Yellow and White with heavy black stroke in the upper-left corner.\n"
                f"- Natural dramatic lighting, 8k photorealistic DSLR quality, high emotional tension.\n"
                f"</THUMBNAIL_PROMPT_1>\n\n"
                f"PURE_CHARACTER_COUNT: {total_pure:,} ký tự (~{round(total_pure / 820)} phút giọng đọc en-US)\n"
            )

        kw_raw = (
            idea.get("keywords_ja")
            or "historias de reflexión, drama familiar méxico, padre anciano, justicia familiar, herencia"
        )
        summary_vi = idea.get("summary_vi") or ""
        evidence = (
            idea.get("proof_object") or "la escritura original y el acta notarial"
        )
        setting = (
            idea.get("boi_canh_su_kien") or "una notaría y casa familiar en México"
        )
        six_lines = self._extract_six_lines_from_outputs(
            "", step2_out or "", locked_title=locked_title, idea=idea
        )
        l_block = "\n".join(
            f"L{idx + 1}: {six_lines[idx]}" for idx in range(len(six_lines))
        )
        persona = self._get_unique_random_father_visual_profile(ma_id=ma_id, idea=idea)
        return (
            f"ID: {ma_id}\n"
            f"COMPLETED_STEP: STEP 6 — PADRE MX V3.0 SEO & MATCHED THUMBNAIL PAIR\n"
            f"CURRENT_FINAL_TITLE:\n{locked_title}\n\n"
            f"SECONDARY_TITLES_ES_MX:\n"
            f"1. {locked_title[:95]}\n"
            f"2. Cuando mis hijos me quitaron todo, el notario abrió el documento que nadie conocía\n\n"
            f"YOUTUBE_DESCRIPTION_ES_MX:\n"
            f"{locked_title}\n\n"
            f"Durante décadas de trabajo honesto, un padre mexicano levantó el patrimonio familiar sin imaginar que la ingratitud tocaría a su puerta. "
            f"Pero una prueba legal guardada en silencio ({evidence}) cambió el destino de todos cuando llegó la hora de la verdad.\n"
            f"Escucha esta historia completa de dignidad, justicia familiar y lección de vida hasta el último minuto.\n\n"
            f"▼ Suscríbete al canal, deja tu comentario y comparte esta reflexión.\n"
            f"#HistoriasDeReflexion #DramaFamiliarMexico #JusticiaFamiliar #RelatosMexicanos #PadresEIngratitud\n\n"
            f"YOUTUBE_TAGS_ES_MX:\n"
            f"{kw_raw}, historias de reflexión, drama familiar méxico, padre anciano, hijos ingratos, herencia familiar, justicia legal, relatos de vida, historias para reflexionar, audiolibros en español, dignidad paterna\n\n"
            f"VIETNAMESE_SUMMARY:\n{summary_vi}\n\n"
            f"FINAL_THUMBNAIL_6_LINES:\n{l_block}\n\n"
            f"<THUMBNAIL_PROMPT_1>\n"
            f"Generate a brand-new standalone 16:9 horizontal YouTube thumbnail (size 1536x1024) for a Mexican Spanish family drama story using a strict 80/20 split layout.\n"
            f"- Left 78-80% zone: solid clean bright white background (#FFFFFF) with ultra-bold uppercase stacked Spanish sans-serif typography in Black, Cyan/Teal, and Orange, plus a full-width solid Red banner across the bottom-left with bold Yellow/Orange uppercase Spanish kicker text.\n"
            f"- Right 20-22% zone (UNIQUE RANDOMIZED PROTAGONIST & OUTFIT FOR THIS STORY): {persona['full_en_prompt']} in a softly blurred Mexican setting ({setting}).\n"
            f"</THUMBNAIL_PROMPT_1>\n\n"
            f"<THUMBNAIL_GREEN_PROMPT_1>\n"
            f"Matched 16:9 1920x1080 chroma-key green screen deliverable (THUMBNAIL-NENXANH.png) generated from THUMBNAIL.png: REMOVE 100% of all text, titles, banners, and documents; draw the COMPLETE upper-body portrait of the exact same older Mexican father ({persona['short_en_tag']}) with full head, hair, both ears, neck, and both full shoulders/chest on the right side, isolated against a 100% pure flat solid #00FF00 (RGB 0, 255, 0) green screen background with zero background behind his neck.\n"
            f"</THUMBNAIL_GREEN_PROMPT_1>\n\n"
            f"PURE_CHARACTER_COUNT: {total_pure:,} ký tự (~{round(total_pure / 780)} phút giọng đọc es-MX)\n"
        )

    def _get_unique_random_father_visual_profile(
        self,
        ma_id: str = "",
        idea: Optional[Dict[str, Any]] = None,
        force_new_random: bool = False,
        variant_offset: int = 0,
    ) -> Dict[str, str]:
        """
        Sinh ngẫu nhiên (kèm bộ nhớ chống trùng lặp giữa các video trong kênh) ngoại hình khuôn mặt,
        kiểu tóc/râu, kính mắt, biểu cảm và trang phục của người cha già Mexico trên Thumbnail.
        Đảm bảo mỗi video trên kênh là một nhân vật & bộ trang phục hoàn toàn khác nhau!
        """
        import secrets

        face_pool = [
            "a 74-year-old Oaxacan mestizo man with a lean angular face, high cheekbones, deep sun-bronzed skin, and narrow piercing dark eyes",
            "a 66-year-old northern Mexican man from Nuevo León with a broad round face, fair-olive complexion with natural age spots, full cheeks, and warm deep-set eyes",
            "a 78-year-old slender grandfather from Puebla with a gaunt, hollow-cheeked oval face, long aquiline nose, soft weathered skin, and heavy tearful under-eye bags",
            "a 63-year-old stocky retired master craftsman from Veracruz with a square jawline, warm cinnamon-brown complexion, thick expressive eyebrows, and deep forehead creases",
            "a 71-year-old dignified retired schoolteacher from Michoacán with a narrow oval face, light olive skin, calm intellectual demeanor, and gentle crow's feet",
            "a 76-year-old rugged rancher from Jalisco with a deeply tanned leathery complexion, prominent Roman nose, strong cleft chin, and stoic gaze",
            "a 69-year-old retired accountant from Mexico City with a plump, gentle round face, pale olive skin, soft jawline, and sorrowful expressive eyes",
            "a 80-year-old frail yet noble elder from Guanajuato with deeply wrinkled bronze skin, sunken cheeks, prominent cheekbones, and glistening dark eyes",
            "a 65-year-old broad-shouldered retired mechanic from Querétaro with a rugged rectangular face, medium brown skin, strong jaw, and resolute expression",
            "a 73-year-old retired baker from Mérida with a warm fuller oval face, golden-tan skin, deep nasolabial folds, and deeply hurt eyes",
            "a 77-year-old retired railway worker from Chihuahua with an elongated weathered face, sun-darkened copper skin, sharp cheekbones, and unyielding gaze",
            "a 67-year-old modest neighborhood tailor from Guadalajara with a fine-boned face, light mestizo skin, expressive arched eyebrows, and quiet dignity",
        ]

        hair_beard_pool = [
            "a completely clean-shaven face (strictly NO mustache and NO beard, smooth upper lip and chin) with receding short white side hair",
            "a full, thick snowy-white beard and connected mustache (barba blanca completa) with short cropped silver hair",
            "a bald crown on top of the head (calvo en la coronilla) with neat white side hair and a completely clean-shaven chin and upper lip",
            "a neat salt-and-pepper chin goatee (barba de candado) with wavy dark-charcoal hair streaked with silver combed straight back",
            "wearing a classic beige woven straw Mexican sombrero hat, with a completely clean-shaven weathered face (no mustache)",
            "wearing a dark brown wool flat cap / classic beret (boina clásica de lana), with a short neatly trimmed white full beard",
            "thick curly silver-white hair parted on the side and a completely clean-shaven face (strictly no mustache, no beard)",
            "short close-cropped 3-day salt-and-pepper stubble beard across the jaw and a buzz-cut silver-gray hairstyle",
            "wearing a traditional northern Mexican cream felt Texana hat, with a short white beard and weathered cheeks",
            "swept-back snowy white hair and a completely clean-shaven face with deep expression lines",
            "a thin, closely trimmed pencil mustache with dark charcoal-gray hair parted down the middle",
            "a bald head with a full, dignified white chin beard and bushy white eyebrows",
        ]

        eyewear_pool = [
            "wearing thin gold-rimmed reading glasses",
            "wearing dark tortoiseshell rectangular eyeglasses",
            "wearing classic round wire-frame spectacles",
            "wearing half-rim metal bifocal glasses",
            "no glasses, bare eyes with a visible tear glistening on the lower eyelid",
            "no glasses, bare eyes with a piercing, dignified stare",
        ]

        wardrobe_pool = [
            "wearing a dark navy-blue quilted zip-up vest over a crisp sky-blue long-sleeve collared shirt (strictly no plaid shirt)",
            "wearing a thick charcoal-gray buttoned wool cardigan sweater over a clean white crew-neck undershirt (strictly no plaid shirt)",
            "wearing a formal dark charcoal suit jacket with a burgundy necktie and crisp white dress shirt",
            "wearing a warm burgundy / wine-red V-neck knitted sweater over a cream collared shirt",
            "wearing a camel-tan suede zip jacket over a dark navy-blue polo shirt",
            "wearing a deep indigo-blue denim work jacket with brass buttons over a light gray henley shirt",
            "wearing a dark chocolate-brown leather bomber jacket over an ivory collared shirt",
            "wearing a traditional Mexican earth-tone beige-and-terracotta woven wool jorongo/poncho over a white shirt",
            "wearing a crisp snow-white Yucatán linen guayabera shirt withfour pockets and subtle vertical embroidery",
            "wearing a soft oatmeal-beige cable-knit turtleneck sweater",
            "wearing a steel-gray tailored blazer over a dark navy open-collar dress shirt (no tie)",
            "wearing a rust-terracotta heavy canvas jacket unbuttoned over a charcoal-gray crew-neck shirt",
            "wearing a dark navy knitted sweater-vest over a light blue Oxford button-down dress shirt",
            "wearing an elegant black mandarin-collar (cuello mao) linen shirt with silver buttons",
            "wearing a warm cinnamon-brown corduroy blazer over a pale cream button-down shirt",
            "wearing a retired master artisan's slate-blue utility work jacket with buttoned chest pockets",
        ]

        pose_pool = [
            "three-quarter portrait angle facing slightly toward the left text block, chin raised with calm legal dignity, warm golden-hour side lighting",
            "direct front-facing chest-up portrait, misty eyes holding back tears of betrayal, soft natural daylight",
            "half-body portrait holding a sealed cream notarized folder against his chest, solemn resolute expression, dramatic window light",
            "slight side-shoulder angle looking back toward the camera with a piercing unyielding gaze, warm Mexican courtyard lighting",
            "close-up chest-up portrait with one weathered hand resting over his heart in quiet hurt and dignity, cinematic soft lighting",
        ]

        hist_file = self.root_dir / "config" / "thumbnail_persona_history.json"
        hist_data: Dict[str, Any] = {"by_project": {}, "recent_signatures": []}
        if hist_file.exists():
            try:
                hist_data = json.loads(hist_file.read_text(encoding="utf-8"))
                if not isinstance(hist_data, dict):
                    hist_data = {"by_project": {}, "recent_signatures": []}
            except Exception:
                hist_data = {"by_project": {}, "recent_signatures": []}

        by_proj = hist_data.setdefault("by_project", {})
        recent_sigs: List[str] = list(hist_data.setdefault("recent_signatures", []))

        clean_id = (ma_id or "").strip()
        if (
            clean_id
            and not force_new_random
            and variant_offset == 0
            and clean_id in by_proj
            and isinstance(by_proj[clean_id], dict)
            and by_proj[clean_id].get("full_en_prompt")
        ):
            return by_proj[clean_id]

        rng = secrets.SystemRandom()
        recent_face_idxs = set()
        recent_hair_idxs = set()
        recent_ward_idxs = set()
        for sig in recent_sigs[-8:]:
            parts = str(sig).split("-")
            if len(parts) >= 4:
                try:
                    recent_face_idxs.add(int(parts[0]))
                    recent_hair_idxs.add(int(parts[1]))
                    recent_ward_idxs.add(int(parts[3]))
                except Exception:
                    pass

        avail_faces = [
            i for i in range(len(face_pool)) if i not in recent_face_idxs
        ] or list(range(len(face_pool)))
        avail_hairs = [
            i for i in range(len(hair_beard_pool)) if i not in recent_hair_idxs
        ] or list(range(len(hair_beard_pool)))
        avail_wards = [
            i for i in range(len(wardrobe_pool)) if i not in recent_ward_idxs
        ] or list(range(len(wardrobe_pool)))

        f_idx = (rng.choice(avail_faces) + variant_offset * 3) % len(face_pool)
        h_idx = (rng.choice(avail_hairs) + variant_offset * 5) % len(hair_beard_pool)
        e_idx = (rng.randrange(len(eyewear_pool)) + variant_offset * 2) % len(
            eyewear_pool
        )
        w_idx = (rng.choice(avail_wards) + variant_offset * 7) % len(wardrobe_pool)
        p_idx = (rng.randrange(len(pose_pool)) + variant_offset) % len(pose_pool)

        sig = f"{f_idx}-{h_idx}-{e_idx}-{w_idx}-{p_idx}"
        face_s = face_pool[f_idx]
        hair_s = hair_beard_pool[h_idx]
        eye_s = eyewear_pool[e_idx]
        ward_s = wardrobe_pool[w_idx]
        pose_s = pose_pool[p_idx]

        full_en = (
            f"Photorealistic portrait of {face_s}; featuring {hair_s}; {eye_s}; {ward_s}; "
            f"composed as a {pose_s} (strictly NO green #00FF00 clothing, NO generic duplicate face)."
        )
        short_tag = f"{face_s.split(' with ')[0]}, {hair_s.split(' (')[0]}, {ward_s.split(' (')[0]}"

        profile = {
            "signature": sig,
            "face": face_s,
            "hair_beard": hair_s,
            "eyewear": eye_s,
            "wardrobe": ward_s,
            "pose": pose_s,
            "full_en_prompt": full_en,
            "short_en_tag": short_tag,
        }

        if clean_id and variant_offset == 0:
            by_proj[clean_id] = profile
            recent_sigs.append(sig)
            hist_data["recent_signatures"] = recent_sigs[-30:]
            try:
                hist_file.parent.mkdir(parents=True, exist_ok=True)
                hist_file.write_text(
                    json.dumps(hist_data, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass

        return profile

    # ==========================================================================
    # ĐỌC NGUYÊN VĂN SKILL.MD TỪ THƯ MỤC ADAS_SKILLS & TẠO PROMPT STEP 3..6 (PADRE MX V4.0)
    # ==========================================================================
    def _get_project_release_dirs(self, ma_id: str) -> List[Path]:
        candidates = [self.projects_dir / ma_id, self._get_effective_project_dir(ma_id)]
        final_root = getattr(self, "final_video_dir", None)
        if final_root:
            candidates.append(Path(final_root) / ma_id)
        unique: List[Path] = []
        for path in candidates:
            if path not in unique:
                unique.append(path)
        return unique

    def _read_project_release_record(
        self, ma_id: str
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Path]]:
        for path in self._get_project_release_dirs(ma_id):
            record = read_script_release_record(path)
            if record is not None:
                return record, path
        return None, None

    def _get_render_release_gate(self, ma_id: str, script_text: str) -> Dict[str, Any]:
        record, _ = self._read_project_release_record(ma_id)
        return evaluate_render_gate(record, script_text)

    def _script_needs_reaudit(self, ma_id: str) -> bool:
        """Kịch bản đang chờ (PENDING), chưa đạt (NOT_READY), hoặc bản ADAS cũ bị lỗi độ dài/mất [PART]/chưa có QA thì phải sửa lại.

        Ngoại lệ: người dùng đã chủ động cho render bản này (`human_override`), hoặc dự án nhập thuần bên ngoài
        chỉ có `script_clean.txt` không kèm hồ sơ ADAS (`part_a/b/c.txt`, `PMX_FULL_SCRIPT.txt`, `step3_architecture.txt`).
        """
        record, record_dir = self._read_project_release_record(ma_id)
        proj_dir = record_dir or self._get_effective_project_dir(ma_id)
        ch_key = self._get_idea_channel_key(ma_id=ma_id)
        prof = get_script_length_profile(ch_key)
        sc_f = proj_dir / "script_clean.txt"
        pmx_f = proj_dir / "PMX_FULL_SCRIPT.txt"
        if record is not None:
            if isinstance(record.get("human_override"), dict):
                return False
            if record.get("release_decision") != DECISION_READY:
                return True
            if sc_f.exists() and sc_f.stat().st_size > 200:
                try:
                    sc_raw_chk = sc_f.read_text(encoding="utf-8", errors="ignore")
                    fp_now = script_fingerprint(sc_raw_chk)
                    if record.get("script_fingerprint") and fp_now != record.get("script_fingerprint"):
                        return True
                    sc_cnt_chk = pure_char_count(sc_raw_chk)
                    if not (int(prof["total_min"]) <= sc_cnt_chk <= int(prof["total_max"])):
                        return True
                except Exception:
                    return True
            return False

        # Kiểm tra các dự án ADAS cũ bị kẹt/lỗi trước khi kịp xuất QA_RELEASE.json
        if not proj_dir.exists():
            return False
        has_adas_markers = any(
            (proj_dir / fn).exists()
            for fn in (
                "part_a.txt",
                "part_b.txt",
                "part_c.txt",
                "PMX_FULL_SCRIPT.txt",
                "step3_architecture.txt",
                "step5_audit_report.txt",
            )
        )
        if not has_adas_markers:
            return False

        if pmx_f.exists() and pmx_f.stat().st_size > 1000:
            pmx_raw = pmx_f.read_text(encoding="utf-8", errors="ignore")
            m_fast = count_script_metrics(pmx_raw)
            c_fast = m_fast["visible_chars"] if str(ch_key).lower() == "mafia" else m_fast["body_chars"]
            if (
                m_fast["headings"] != list(range(1, 8))
                or not (int(prof["total_min"]) <= c_fast <= int(prof["total_max"]))
                or any(c < int(prof["min_part"]) for c in (m_fast["part_chars"] or {}).values())
            ):
                return True
            # Thiếu QA_RELEASE.json của dự án cũ -> cần điền/kiểm định 2 vòng trước khi render
            return True
        elif sc_f.exists() and sc_f.stat().st_size > 1000:
            return True
        return False

    def _seo_release_line(self, ma_id: str) -> str:
        record, _ = self._read_project_release_record(ma_id)
        if record is None:
            return "RELEASE_DECISION: NOT_VERIFIED (dự án cũ chưa có hồ sơ kiểm định mới)"
        decision = record.get("release_decision")
        if decision == DECISION_READY:
            return "RELEASE_DECISION: READY (đã qua kiểm tra máy và kết luận kiểm định)"
        return f"RELEASE_DECISION: DRAFT ({decision}) — chỉ tạo gói SEO nháp, kịch bản chưa được duyệt phát hành"

    def _load_skill_markdown(self, skill_folder: str) -> str:
        """Đọc nguyên văn 100% nội dung file SKILL.md của Agent (`padre_mx` V4.0 hoặc `homeless` V3.0) tương ứng."""
        alias_map = {
            "01_tieu_de_padre_mx": ["01_tieu_de_padre_mx"],
            "02_dan_y_padre_mx": ["02_gian_y_padre_mx", "02_dan_y_padre_mx"],
            "02_gian_y_padre_mx": ["02_gian_y_padre_mx", "02_dan_y_padre_mx"],
            "03_viet_kich_ban_padre_mx": ["03_viet_kich_ban_padre_mx"],
            "04_kiem_dinh_kich_ban_padre_mx": ["04_kiem_dinh_kich_ban_padre_mx"],
            "05_seo_thumbnail_padre_mx": ["05_seo_thumbnail_padre_mx"],
            "01_title_homeless": ["01_title_homeless"],
            "02_outline_homeless": ["02_outline_homeless"],
            "03_writer_homeless": ["03_writer_homeless"],
            "04_auditor_homeless": ["04_auditor_homeless"],
            "05_seo_homeless": ["05_seo_homeless"],
        }
        folders = alias_map.get(skill_folder, [skill_folder])
        for folder in folders:
            cand_paths = [
                self.root_dir / "adas_skills" / folder / "SKILL.md",
                self.root_dir / "app" / "adas_skills" / folder / "SKILL.md",
            ]
            for p in cand_paths:
                if p.exists():
                    try:
                        return p.read_text(encoding="utf-8-sig").strip()
                    except Exception:
                        pass
        return ""

    def _load_skill_reference_text(self, skill_folder: str, rel_path: str) -> str:
        """Đọc file tài liệu tham chiếu (ví dụ `references/PADRE_MX_CREATIVE_DNA_V4.md` hoặc `references/plot_devices_and_red_herrings.md`) trong thư mục Skill."""
        alias_map = {
            "01_tieu_de_padre_mx": ["01_tieu_de_padre_mx"],
            "02_dan_y_padre_mx": ["02_gian_y_padre_mx", "02_dan_y_padre_mx"],
            "02_gian_y_padre_mx": ["02_gian_y_padre_mx", "02_dan_y_padre_mx"],
            "03_viet_kich_ban_padre_mx": ["03_viet_kich_ban_padre_mx"],
            "04_kiem_dinh_kich_ban_padre_mx": ["04_kiem_dinh_kich_ban_padre_mx"],
            "05_seo_thumbnail_padre_mx": ["05_seo_thumbnail_padre_mx"],
            "01_title_homeless": ["01_title_homeless"],
            "02_outline_homeless": ["02_outline_homeless"],
            "03_writer_homeless": ["03_writer_homeless"],
            "04_auditor_homeless": ["04_auditor_homeless"],
            "05_seo_homeless": ["05_seo_homeless"],
        }
        folders = alias_map.get(skill_folder, [skill_folder])
        for folder in folders:
            for base_d in (
                self.root_dir / "adas_skills" / folder,
                self.root_dir / "app" / "adas_skills" / folder,
            ):
                p = base_d / rel_path
                if p.exists():
                    try:
                        return p.read_text(encoding="utf-8-sig").strip()
                    except Exception:
                        pass
        return ""

    def _save_v4_project_artifacts_and_memory(
        self,
        ma_id: str,
        proj_dir: Path,
        locked_title: str,
        idea: Dict[str, Any],
        step2_out: str,
        step3_out: str,
        pmx_full_script: str,
        total_pure: int,
        release_record: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Tự động tạo và lưu bộ hồ sơ chuẩn `PADRE MX V4.0` vào thư mục dự án (`proj_dir`) và cập nhật bộ nhớ
        chống trùng lặp nội bộ (`config/PADRE_MX_PROJECT_MEMORY_V4.json`):
        - `STORY_BLUEPRINT_V4.json`
        - `LEDGER_C.json` (Continuity Ledger V4)
        - `QA_FINAL_V4.json` (Khớp SHA-256 với `PMX_FULL_SCRIPT.txt` và `STORY_BLUEPRINT_V4.json`)
        """
        import hashlib

        proj_dir.mkdir(parents=True, exist_ok=True)
        orig_sig = _extract_originality_signature_from_step2(step2_out, idea=idea)
        m_dna = re.search(r"PRIMARY_DNA\W+([A-Za-z0-9_\-]+)", step3_out or "")

        # Đếm số ký tự từng Part 1..7 trong pmx_full_script
        part_counts: Dict[str, int] = {}
        try:
            matches = list(
                re.finditer(
                    r"(?m)^\[\s*PART\s*([1-7])\s*\]\s*$",
                    (pmx_full_script or "").replace("\r\n", "\n"),
                )
            )
            norm_sc = (pmx_full_script or "").replace("\r\n", "\n")
            if len(matches) == 7:
                for i, m in enumerate(matches):
                    s_idx = m.end()
                    e_idx = (
                        matches[i + 1].start() if i + 1 < len(matches) else len(norm_sc)
                    )
                    part_counts[f"PART {i + 1}"] = len(norm_sc[s_idx:e_idx].strip())
        except Exception:
            pass
        if len(part_counts) != 7:
            avg_p = max(8600, int(total_pure // 7))
            part_counts = {f"PART {i}": avg_p for i in range(1, 8)}

        blueprint_data = {
            "version": "4.0.0",
            "project_id": ma_id,
            "locked_title": locked_title,
            "originality_signature": orig_sig,
            "creative_dna": {
                "primary_dna": (
                    (m_dna.group(1) if m_dna else "UNSPECIFIED")
                ),
                "source": "step3_outline_text",
            },
            "setup_payoff_map": [
                {
                    "id": "SP1",
                    "seed_part": 1,
                    "payoff_part": 6,
                    "item": orig_sig.get("evidence_mechanism", "Escritura pública"),
                },
                {
                    "id": "SP2",
                    "seed_part": 2,
                    "payoff_part": 5,
                    "item": orig_sig.get("leverage", "Usufructo vitalicio"),
                },
                {
                    "id": "SP3",
                    "seed_part": 3,
                    "payoff_part": 7,
                    "item": orig_sig.get("earned_payoff", "Restitución patrimonial"),
                },
            ],
            "parts": [
                {
                    "part": i,
                    "char_budget": part_counts.get(f"PART {i}", 10000),
                    "scenes": [f"P{i}_S{s}" for s in range(1, 9)],
                    "retention_beats": [f"P{i}_RB1", f"P{i}_RB2"],
                }
                for i in range(1, 8)
            ],
        }
        bp_file = proj_dir / "STORY_BLUEPRINT_V4.json"
        bp_bytes = json.dumps(blueprint_data, ensure_ascii=False, indent=2).encode(
            "utf-8"
        )
        bp_file.write_bytes(bp_bytes)
        bp_sha = hashlib.sha256(bp_bytes).hexdigest()

        full_sc_file = proj_dir / "PMX_FULL_SCRIPT.txt"
        if not full_sc_file.exists() and pmx_full_script:
            full_sc_file.write_text(pmx_full_script, encoding="utf-8")
        sc_sha = (
            hashlib.sha256(full_sc_file.read_bytes()).hexdigest()
            if full_sc_file.exists()
            else hashlib.sha256((pmx_full_script or "").encode("utf-8")).hexdigest()
        )

        release = release_record or {}
        release_decision = str(release.get("release_decision") or "NOT_VERIFIED")
        release_verdict = release.get("verdict") or {}
        is_ready = release_decision == DECISION_READY

        ledger_c_data = {
            "version": "4.0.0",
            "project_id": ma_id,
            "stage": "C",
            "locked_title": locked_title,
            "part_counts": part_counts,
            "total_pure_chars": total_pure,
            "open_loops": [x.get("id") for x in blueprint_data.get("setup_payoff_map", [])],
            "closed_loops": [x.get("id") for x in blueprint_data.get("setup_payoff_map", [])] if is_ready else [],
            "status": "VERIFIED_BY_GATE" if is_ready else "NEEDS_AUDIT_OR_RESIZE",
        }
        (proj_dir / "LEDGER_C.json").write_text(
            json.dumps(ledger_c_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        outline_file = proj_dir / "step3_architecture.txt"
        if not outline_file.exists():
            outline_file.write_text(
                step3_out or "APPROVED_FOR_DRAFTING: YES", encoding="utf-8"
            )
        outline_sha = hashlib.sha256(outline_file.read_bytes()).hexdigest()
        video_id_hash = hashlib.sha256(
            f"{locked_title}\n{outline_sha}".encode("utf-8")
        ).hexdigest()[:16]

        r1_f = proj_dir / "PMX_QA_ROUND1_LOGIC.md"
        r2_f = proj_dir / "PMX_QA_ROUND2_QUALITY.md"
        r1_sha = (
            hashlib.sha256(r1_f.read_bytes()).hexdigest()
            if r1_f.exists()
            else ""
        )
        r2_sha = (
            hashlib.sha256(r2_f.read_bytes()).hexdigest()
            if r2_f.exists()
            else ""
        )

        qa_final_v4: Dict[str, Any] = {
            "schema": "PADRE_MX_QA_FINAL_V4",
            "version": "4.0.0",
            "project_id": ma_id,
            "video_id": video_id_hash,
            "locked_title": locked_title,
            "status": "PASS_PUBLISH_READY" if is_ready else "NOT_PUBLISH_READY",
            "score": release_verdict.get("score"),
            "release_decision": release_decision,
            "final_status": "PASS" if is_ready else "NOT_PASS",
            "script_sha256": sc_sha,
            "full_script_sha256": sc_sha,
            "outline_sha256": outline_sha,
            "blueprint_sha256": bp_sha,
            "round1_audit_sha256": r1_sha,
            "round2_audit_sha256": r2_sha,
            "remaining_issues": list(release.get("reasons") or []),
            "new_issues": [],
            "total_chars": int(total_pure),
            "part_counts": part_counts,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        qa_final_v4["manifest_sha256"] = hashlib.sha256(
            json.dumps(
                qa_final_v4,
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        for q_name in ("QA_FINAL_V4.json", "QA_FINAL.json"):
            (proj_dir / q_name).write_text(
                json.dumps(qa_final_v4, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        # Cập nhật vào bộ nhớ chống trùng lặp nội bộ config/PADRE_MX_PROJECT_MEMORY_V4.json
        mem_file = self.root_dir / "config" / "PADRE_MX_PROJECT_MEMORY_V4.json"
        try:
            mem_data: Dict[str, Any] = {"version": "4.0.0", "entries": []}
            if mem_file.exists():
                loaded_m = json.loads(mem_file.read_text(encoding="utf-8"))
                if isinstance(loaded_m, dict):
                    mem_data = loaded_m
            entries = mem_data.setdefault("entries", [])
            if not isinstance(entries, list):
                entries = []
                mem_data["entries"] = entries
            new_entry = {
                "project_id": ma_id,
                "title": locked_title,
                "originality_signature": orig_sig,
                "total_chars": int(total_pure),
                "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            updated_existing = False
            for idx_e, ent in enumerate(entries):
                if isinstance(ent, dict) and str(ent.get("project_id")) == str(ma_id):
                    entries[idx_e] = new_entry
                    updated_existing = True
                    break
            if not updated_existing:
                entries.append(new_entry)
            mem_data["entries"] = entries[-150:]
            mem_file.parent.mkdir(parents=True, exist_ok=True)
            mem_file.write_text(
                json.dumps(mem_data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

        return qa_final_v4

    def _build_step3_prompt(
        self,
        ma_id: str,
        locked_title: str,
        step2_context: str = "",
        in_same_chat: bool = False,
        channel_key: Optional[str] = None,
    ) -> str:
        ck_s3 = (
            self._get_idea_channel_key(
                ma_id=ma_id, idea={"channel_key": channel_key} if channel_key else None
            )
        )
        if ck_s3 == "mafia":
            skill_md = self._load_skill_markdown("02_outline_mafia")
            ref_block = build_reference_block(
                self.root_dir, "mafia", "outline"
            ) + build_runtime_adapter("mafia", "outline")
            skill_block = (
                f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 02 (MAFIA × MAID STORY OUTLINE V2.0) ==========\n{skill_md}\n====================================================================================="
                if skill_md
                else ""
            )
            ctx_block = (
                ""
                if in_same_chat
                else (
                    f"\n\n========== DỮ LIỆU ĐẦU RA & HANDOFF TỪ STEP 1 ==========\n{step2_context[-8000:]}\n========================================================"
                    if step2_context
                    else ""
                )
            )
            header_intro = (
                f"[NEW CHAT #1 — TIẾP TỤC CHẠY SKILL 02 NGAY TRÊN CÙNG ĐOẠN CHAT VỚI SKILL 01]\n"
                f"Chạy STEP 2 (7-PART MAFIA × MAID STORY OUTLINE — `viet-gian-y-nguoi-hau` V2.0) cho mã {ma_id} theo đúng tiêu đề tiếng Anh đã khóa từ STEP 1 ở trên."
                if in_same_chat
                else (
                    f"[NEW CHAT #1 — CHẠY TRỰC TIẾP SKILL 02 (GIÀN Ý 7 PHẦN MAFIA × MAID) TỪ TIÊU ĐỀ GỐC ĐÃ KHÓA (BỎ QUA SKILL 01)]\n"
                    f"Chạy trực tiếp STEP 2 (7-PART MAFIA × MAID STORY OUTLINE — `viet-gian-y-nguoi-hau` V2.0) cho mã {ma_id} từ TIÊU ĐỀ GỐC ĐÃ KHÓA dưới đây.\n"
                    f"QUY TẮC BẮT BUỘC: Giữ nguyên 100% tiêu đề gốc này làm CURRENT_FINAL_TITLE / LOCKED_TITLE xuyên suốt Giàn ý 7 Phần, Kịch bản và SEO, tuyệt đối không viết lại hay thay đổi tiêu đề!"
                )
            )
            return f"""{header_intro}
CURRENT_FINAL_TITLE: {locked_title}{ctx_block}{skill_block}{ref_block}

YÊU CẦU THỰC THI NGAY CHO MÃ {ma_id} (AMERICAN ENGLISH `en-US` — 7 PARTS `[PART 1]`..`[PART 7]` • MAFIA BOSS × MAID/WAITRESS/UNDERESTIMATED WOMAN V2.0):
1. CẤU TRÚC 7 PHẦN & ĐỘ DÀI CỨNG (`[PART 1]`..`[PART 7]` bằng `en-US`; TỔNG 44.000–48.000 ký tự và DƯỚI 8.000 từ, nhắm khoảng 7.600 từ):
   - Ngân sách: STAGE A ~12.900 ký tự / ~2.180 từ; STAGE B ~19.400 ký tự / ~3.280 từ; STAGE C ~12.700 ký tự / ~2.140 từ. Mỗi Part khoảng 5.800–7.000 ký tự.
   - STAGE A (`[PART 1]` + `[PART 2]`): Thiết lập sự bất công/sỉ nhục ban đầu, năng lực thầm lặng của nữ chính và cuộc chạm trán định mệnh với Mafia Boss.
   - STAGE B (`[PART 3]` + `[PART 4]` + `[PART 5]`): Phát triển chiều sâu quan hệ/bảo vệ ngầm, điều tra bằng chứng vật lý/tài chính/y tế và đẩy xung đột lên đỉnh điểm.
   - STAGE C (`[PART 6]` + `[PART 7]`): Lật ngửa toàn bộ bằng chứng, trừng trị kẻ phản bội/kiêu ngạo và cái kết trọn vẹn cảm xúc (Emotional Justice & Romance/Dignity Payoff).
2. Xuất đầy đủ theo chuẩn `MAFIA × MAID V2.0`:
   - `PREMISE_DECONSTRUCTION` & `ARCHETYPE_LOCK` (Archetype A = Archives/Institutional Justice, B = Mafia Romance, C = Hidden Heart/Sacrifice).
   - `CANON_CONTINUITY_HANDOFF` & `STATE_LEDGERS` (Bảng Nhân vật + Tuổi + Vai trò; Địa điểm tại Mỹ; Tài sản/Số tiền USD; Vật chứng vật lý/Camera/Hồ sơ/Hợp đồng).
   - `TIMELINE_AGE_LEDGER` & `CAUSAL_EVIDENCE_CHAIN` (Kiểm toán toán học tuổi nhân vật, mốc thời gian, số tiền USD không mâu thuẫn; tối thiểu 3 cặp gieo-gặt `seed_part` < `payoff_part`).
   - Thiết kế chi tiết 7 Phần `[PART 1]` đến `[PART 7]` (Mỗi Part gồm các cảnh cụ thể, `Dramatic Role`, `Causal Chain`, `Physical Evidence/Discovery`, `Retention Cliffhanger`, `Target Character Budget`).
   - Chốt `APPROVED_FOR_DRAFTING: YES`. Không viết văn bản kịch bản ở bước này."""

        if ck_s3 == "homeless":
            skill_md = self._load_skill_markdown("02_outline_homeless")
            ref_block = build_reference_block(
                self.root_dir, "homeless", "outline"
            ) + build_runtime_adapter("homeless", "outline")
            skill_block = (
                f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 02 (HOMELESS STORY OUTLINE V2.4 / V3.0) ==========\n{skill_md}\n========================================================================================"
                if skill_md
                else ""
            )
            ctx_block = (
                ""
                if in_same_chat
                else (
                    f"\n\n========== DỮ LIỆU ĐẦU RA & HANDOFF TỪ STEP 1 ==========\n{step2_context[-8000:]}\n========================================================"
                    if step2_context
                    else ""
                )
            )
            header_intro = (
                f"[NEW CHAT #1 — TIẾP TỤC CHẠY SKILL 02 NGAY TRÊN CÙNG ĐOẠN CHAT VỚI SKILL 01]\n"
                f"Chạy STEP 2 (7-PART HOMELESS & ABANDONED PROPERTY STORY OUTLINE — `viet-gian-y-homeless` V2.4 / V3.0) cho mã {ma_id} theo đúng tiêu đề tiếng Anh đã khóa từ STEP 1 ở trên."
                if in_same_chat
                else (
                    f"[NEW CHAT #1 — CHẠY TRỰC TIẾP SKILL 02 (GIÀN Ý 7 PHẦN HOMELESS) TỪ TIÊU ĐỀ GỐC ĐÃ KHÓA (BỎ QUA SKILL 01)]\n"
                    f"Chạy trực tiếp STEP 2 (7-PART HOMELESS & ABANDONED PROPERTY STORY OUTLINE — `viet-gian-y-homeless` V2.4 / V3.0) cho mã {ma_id} từ TIÊU ĐỀ GỐC ĐÃ KHÓA dưới đây.\n"
                    f"QUY TẮC BẮT BUỘC: Giữ nguyên 100% tiêu đề gốc này làm CURRENT_FINAL_TITLE / LOCKED_TITLE xuyên suốt Giàn ý 7 Phần, Kịch bản và SEO, tuyệt đối không viết lại hay thay đổi tiêu đề!"
                )
            )
            return f"""{header_intro}
CURRENT_FINAL_TITLE: {locked_title}{ctx_block}{skill_block}{ref_block}

YÊU CẦU THỰC THI NGAY CHO MÃ {ma_id} (AMERICAN ENGLISH `en-US` — 7 PARTS `[PART 1]`..`[PART 7]` • HOMELESS × ABANDONED PROPERTY × HIDDEN LEGACY V3.0):
1. HARD FINAL LENGTH & 3-STAGE CONTRACT (70.000–80.000 ký tự body `en-US`):
   - STAGE A (`[PART 1]` + `[PART 2]`): 20.000–23.000 ký tự (Target: 21.500; mỗi Part >= 9.500 ký tự).
   - STAGE B (`[PART 3]` + `[PART 4]` + `[PART 5]`): 30.000–34.000 ký tự (Target: 32.000; mỗi Part >= 10.000 ký tự).
   - STAGE C (`[PART 6]` + `[PART 7]`): 20.000–23.000 ký tự (Target: 21.500; mỗi Part >= 9.500 ký tự).
   - TỔNG TOÀN KỊCH BẢN (7 Parts): 70.000–80.000 ký tự (~75.000 ký tự đích).
2. Xuất đầy đủ theo chuẩn `HOMELESS STORY V3.0`:
   - `PREMISE_DECONSTRUCTION` & `EARLY_RETENTION_SURVIVAL_CONTRACT` (90 giây đầu tiên phải có đối đầu trực diện, hành động vật lý và mỏ neo tò mò).
   - `CANON_CONTINUITY_HANDOFF` & `STATE_LEDGERS` (Bảng Nhân vật + Tuổi + Quan hệ; Địa điểm tại Mỹ; Tài sản/Căn nhà bỏ hoang/Số tiền USD; Vật chứng vật lý/Hồ sơ quận/Di chúc/Chìa khóa/Két sắt).
   - `TIMELINE_AGE_LEDGER` & `CAUSAL_EVIDENCE_CHAIN` (Kiểm toán toán học tuổi nhân vật, mốc năm tháng, số tiền USD không mâu thuẫn; tối thiểu 3 cặp gieo-gặt `seed_part` < `payoff_part`).
   - Thiết kế chi tiết 7 Phần `[PART 1]` đến `[PART 7]` (Mỗi Part gồm các cảnh cụ thể, `Dramatic Role`, `Causal Chain`, `Physical Evidence/Discovery`, `Retention Cliffhanger`, `Target Character Budget`).
   - Chốt `APPROVED_FOR_DRAFTING: YES`. Không viết văn bản kịch bản ở bước này."""

        skill_md = self._load_skill_markdown("02_gian_y_padre_mx")
        creative_dna_md = self._load_skill_reference_text(
            "02_gian_y_padre_mx", "references/PADRE_MX_CREATIVE_DNA_V4.md"
        )
        dna_block = (
            f"\n\n========== THƯ VIỆN CREATIVE DNA V4.0 (`PADRE_MX_CREATIVE_DNA_V4.md`) ==========\n{creative_dna_md}\n=================================================================================="
            if creative_dna_md
            else ""
        ) + build_reference_block(
            self.root_dir, "padre_mx", "outline"
        ) + build_runtime_adapter("padre_mx", "outline")
        skill_block = (
            f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 02 (PADRE MX OUTLINE WRITER V4.0) ==========\n{skill_md}\n===================================================================================="
            if skill_md
            else ""
        )
        ctx_block = (
            ""
            if in_same_chat
            else (
                f"\n\n========== DỮ LIỆU ĐẦU RA & HANDOFF TỪ STEP 1/2 ==========\n{step2_context[-8000:]}\n=========================================================="
                if step2_context
                else ""
            )
        )
        header_intro = (
            f"[NEW CHAT #1 — TIẾP TỤC CHẠY SKILL 02 NGAY TRÊN CÙNG ĐOẠN CHAT VỚI SKILL 01]\n"
            f"Chạy STEP 2 (OUTLINE 7 PHẦN & STORY BLUEPRINT V4.0 — `padre-mx-outline-writer` V4.0.0) cho mã {ma_id} theo đúng tiêu đề đã khóa từ STEP 1 ở trên."
            if in_same_chat
            else (
                f"[NEW CHAT #1 — CHẠY TRỰC TIẾP SKILL 02 (GIÀN Ý 7 PHẦN) TỪ TIÊU ĐỀ GỐC ĐÃ KHÓA (BỎ QUA SKILL 01)]\n"
                f"Chạy trực tiếp STEP 2 (OUTLINE 7 PHẦN & STORY BLUEPRINT V4.0 — `padre-mx-outline-writer` V4.0.0) cho mã {ma_id} từ TIÊU ĐỀ GỐC ĐÃ KHÓA dưới đây.\n"
                f"QUY TẮC BẮT BUỘC: Giữ nguyên 100% tiêu đề gốc này làm CURRENT_FINAL_TITLE / LOCKED_TITLE xuyên suốt Giàn ý 7 Phần, Kịch bản và SEO, tuyệt đối không viết lại hay thay đổi tiêu đề!"
            )
        )
        return f"""{header_intro}
CURRENT_FINAL_TITLE: {locked_title}{ctx_block}{skill_block}{dna_block}

YÊU CẦU THỰC THI NGAY CHO MÃ {ma_id} (TIẾNG TÂY BAN NHA MEXICO `es-MX` — 7 PARTS `[PART 1]`..`[PART 7]` • `STORY_BLUEPRINT_V4`):
1. HARD FINAL LENGTH & 3-STAGE CONTRACT (70.000–80.000 ký tự body `es-MX`):
   - STAGE A (`[PART 1]` + `[PART 2]`): 20.000–24.000 ký tự (Target: 22.000; mỗi Part >= 8.500 ký tự).
   - STAGE B (`[PART 3]` + `[PART 4]` + `[PART 5]`): 30.000–35.000 ký tự (Target: 32.500; mỗi Part >= 8.500 ký tự).
   - STAGE C (`[PART 6]` + `[PART 7]`): 20.000–25.000 ký tự (Target: 22.500; mỗi Part >= 8.500 ký tự).
   - TỔNG TOÀN KỊCH BẢN (7 Parts): 70.000–80.000 ký tự.
2. Xuất đầy đủ theo chuẩn `PADRE MX V4.0`:
   - `CREATIVE_DNA_SELECTION_V4` (Chọn rõ `PRIMARY_DNA`, `SECONDARY_DNA_1_2`, `STORY_MODE`, `HOOK_PATTERN`, `NARRATIVE_SPINE` từ thư viện Creative DNA V4.0).
   - `PREMISE_DECONSTRUCTION` & `ORIGINALITY_SIGNATURE` (Ngôi kể thứ nhất của người cha lớn tuổi Mexico, vết thương gia đình, tài sản/vật chứng pháp lý, cơ chế lật ngược tình thế hợp pháp tại Mexico).
   - `CANON_CONTINUITY_HANDOFF` & `CHARACTER_KNOWLEDGE_MATRIX` (Bảng Nhân vật + Tuổi + Quan hệ + Ai biết sự thật/vật chứng nào ở Part mấy; Địa điểm Mexico thực tế; Tài sản/Số tiền MXN; Văn bản công chứng/Di chúc/Hợp đồng/Sao kê).
   - `TIMELINE_AGE_LEDGER` & `SETUP_PAYOFF_MAP` (Kiểm toán toán học tuổi nhân vật, số năm đóng góp, ngày tháng sự kiện không mâu thuẫn; tối thiểu 3 cặp gieo-gặt `seed_part` < `payoff_part`).
   - Thiết kế chi tiết 7 Phần `[PART 1]` đến `[PART 7]` (Mỗi Part chỉ đúng **5–6 cảnh trọng tâm (`scenes`)** vừa khít ~10.000–11.500 ký tự/Part, tổng 35–42 cảnh cả truyện — không vẽ 8–12 cảnh tránh viết bị tràn trần; tối thiểu **2 `retention_beats` / Part**, `Dramatic Role`, `Causal Chain`, `Evidence/Legal Mechanism`, `Retention Cliffhanger`, `Target Character Budget`).
   - Cấm tuyệt đối xuất thẻ HTML/UI/Svelte (`<grid>`, `<card>`, `{{#each}}`, `svelte`) trong dàn ý.
   - Chốt `APPROVED_FOR_DRAFTING: YES`. Không viết văn bản kịch bản ở bước này."""

    @staticmethod
    def _clean_step3_outline_markup(step3_text: str) -> str:
        """Làm sạch thẻ UI/HTML thừa (<grid>, <card>, {#each}) bị rò rỉ trong Dàn ý Step 2."""
        if not step3_text:
            return ""
        cleaned = re.sub(
            r"</?(?:grid|card|section|column|row|div|span|details|summary)[^>]*>",
            "",
            step3_text,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"\{[#/:@][^}\n]{1,120}\}", "", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()

    @staticmethod
    def _find_step3_part_heading_pos(text: str, part_no: int) -> int:
        """Tìm vị trí tiêu đề [PART N] đầu dòng (bỏ qua bảng ngân sách nhắc tới [PART N] inline)."""
        if not text:
            return -1
        for m in re.finditer(
            rf"(?im)^[#*>\s`\-]*\[?\s*PART\s*{part_no}\s*\]?(?=[\s:：*`\-—–\)\.]|$)",
            text,
        ):
            line_end = text.find("\n", m.start())
            line = text[m.start() : (line_end if line_end != -1 else len(text))]
            if "|" in line and line.count("|") >= 2:
                continue
            return m.start()
        return -1

    def _extract_stage_parts_slice(self, step3_context: str, part_letter: str) -> str:
        """Trích đúng dàn ý các Part thuộc Stage đang viết ([PART 1..2], [PART 3..5] hoặc [PART 6..7])."""
        clean_s3 = self._clean_step3_outline_markup(step3_context)
        if not clean_s3:
            return ""
        p_up = part_letter.upper()
        first_part, next_part = {"A": (1, 3), "B": (3, 6), "C": (6, None)}.get(
            p_up, (1, None)
        )
        start_idx = self._find_step3_part_heading_pos(clean_s3, first_part)
        if start_idx >= 0:
            end_idx = (
                self._find_step3_part_heading_pos(clean_s3, next_part)
                if next_part
                else -1
            )
            if end_idx <= start_idx:
                end_idx = len(clean_s3)
            return clean_s3[start_idx : min(end_idx, start_idx + 18000)].strip()
        return clean_s3[-12000:].strip()

    def _extract_single_part_outline(self, step3_context: str, part_no: int) -> str:
        """Trích dàn ý đúng 1 Part và đầu mối Canon rút gọn phục vụ biên tập từng Part."""
        clean_s3 = self._clean_step3_outline_markup(step3_context)
        if not clean_s3:
            return ""
        head = clean_s3[:5500]
        p_start = self._find_step3_part_heading_pos(clean_s3, part_no)
        if p_start >= 0:
            p_end = (
                self._find_step3_part_heading_pos(clean_s3, part_no + 1)
                if part_no < 7
                else len(clean_s3)
            )
            if p_end <= p_start:
                p_end = min(len(clean_s3), p_start + 7000)
            p_slice = clean_s3[p_start : min(p_end, p_start + 7000)]
            return f"{head}\n\n[DÀN Ý PART {part_no}]\n{p_slice}".strip()
        return clean_s3[:10500]

    @staticmethod
    def _strip_local_cli_blocks_for_web(skill_md: str) -> str:
        """Loại bỏ lệnh CLI/Python local trong SKILL.md khi gửi lên ChatGPT Web để tránh nhiễu."""
        if not skill_md:
            return ""
        cleaned = re.sub(
            r"```(?:powershell|bash|sh|python)[^\n]*\n[\s\S]*?(?:kiem_tra\.py|antigravity_kich_ban)[\s\S]*?```",
            "(Bỏ qua lệnh CLI máy cục bộ — ChatGPT chỉ xuất văn bản thuần ra khung chat.)",
            skill_md,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"^[^\n]*(?:kiem_tra\.py|antigravity_kich_ban)[^\n]*$",
            "",
            cleaned,
            flags=re.MULTILINE | re.IGNORECASE,
        )
        return re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    def _extract_compact_step3_for_part(
        self, step3_context: str, part_letter: str
    ) -> str:
        """
        Rút gọn thông minh Dàn ý 7 Phần (STEP 3) mà không làm rơi Canon/Timeline/Part thuộc Stage:
        Giữ trọn đầu mối Canon + Knowledge Matrix + Timeline/Setup-Payoff (~10.500 ký tự) + đúng `[PART X..Y]` của Stage.
        """
        clean_s3 = self._clean_step3_outline_markup(step3_context)
        if not clean_s3 or len(clean_s3) <= 22000:
            return clean_s3
        p1_pos = self._find_step3_part_heading_pos(clean_s3, 1)
        # Dàn ý Padre mới (có STRESS_TEST) có sổ chung dài hơn; cắt ở 11.500 sẽ mất lịch, OPS và gieo–trả.
        head_cap = 26000 if p1_pos > 1500 and "STRESS_TEST" in clean_s3[:p1_pos] else 11500
        head_limit = min(p1_pos if p1_pos > 1500 else 10500, head_cap)
        head_bible = clean_s3[:head_limit].strip()
        p_up = part_letter.upper()
        part_slice = self._extract_stage_parts_slice(clean_s3, p_up)
        tail_note = ""
        if p_up != "C" and len(clean_s3) > 4000:
            ap_idx = clean_s3.rfind("APPROVED_FOR_DRAFTING")
            if ap_idx > 0:
                tail_note = clean_s3[max(0, ap_idx - 1200) :].strip()
        sections = [head_bible]
        if part_slice and part_slice not in head_bible:
            sections.append(f"...[TRỌNG TÂM DÀN Ý STAGE {p_up}]...\n\n{part_slice}")
        if tail_note and tail_note not in part_slice:
            sections.append(tail_note)
        return "\n\n".join(s for s in sections if s).strip()

    @staticmethod
    def _extract_stage_handoff_state(
        stage_text: str, completed_stage: str, total_so_far: int
    ) -> str:
        """Trích xuất trạng thái ràng buộc (nhân vật, số tiền, địa điểm, đoạn nối cuối) sau Stage A/B."""
        clean = normalize_script_text(stage_text or "").strip()
        if not clean:
            return ""
        amounts = list(
            dict.fromkeys(
                re.findall(
                    r"(?:\$\s*[\d,.]+(?:\s*(?:mil|millones|pesos|dólares|USD|MXN))?|[\d,.]+\s*(?:pesos|dólares|MXN|USD|años|hectáreas|meses|días|percent|por\s+ciento))",
                    clean,
                    flags=re.IGNORECASE,
                )
            )
        )[:12]
        cap_names = list(
            dict.fromkeys(
                re.findall(
                    r"\b(?:Don|Doña|Señor|Señora|Sr\.|Sra\.|Lic\.|Notario|Juez|Dr\.)\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+(?:\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+)?",
                    clean,
                )
            )
        )[:10]
        parts_found = re.findall(r"(?im)^\[PART\s*(\d+)\]", clean)
        last_part_lbl = f"[PART {parts_found[-1]}]" if parts_found else f"STAGE {completed_stage}"
        lines = [
            f"- ĐÃ VIẾT XONG STAGE {completed_stage} ({', '.join(f'[PART {p}]' for p in parts_found) or completed_stage}): Tổng tích lũy hiện tại = {total_so_far:,} ký tự.",
            f"- ĐIỂM DỪNG HIỆN TẠI: cuối {last_part_lbl}. Tuyệt đối KHÔNG lặp lại bất kỳ cảnh, câu thoại hoặc sự kiện nào đã diễn ra trong {last_part_lbl}.",
        ]
        if cap_names:
            lines.append(f"- XƯNG HÔ / NHÂN VẬT ĐÃ XUẤT HIỆN (GIỮ ĐÚNG 100%): {', '.join(cap_names)}.")
        if amounts:
            lines.append(f"- MỐC SỐ / TIỀN TỆ / THỜI GIAN ĐÃ KHÓA: {', '.join(amounts)}.")
        return "\n".join(lines)

    @staticmethod
    def _recalibrate_next_stage_budget(
        channel_key: str, next_stage: str, written_so_far: int
    ) -> Tuple[int, int, int, str]:
        """Tính lại ngân sách còn lại động cho Stage B hoặc Stage C dựa trên số chữ Stage trước thực tế đã viết."""
        profile = get_script_length_profile(channel_key)
        stages_cfg = profile["stages"]
        cfg = stages_cfg[next_stage.upper()]
        total_min = int(profile["total_min"])
        total_max = int(profile["total_max"])
        total_target = (total_min + total_max) // 2
        part_floor = int(cfg["part_floor"])
        part_count = {"A": 2, "B": 3, "C": 2}.get(next_stage.upper(), 2)
        min_safe = max(int(cfg["accept"]), part_floor * part_count)
        max_safe = int(cfg["max"])

        if next_stage.upper() == "B":
            c_cfg = stages_cfg["C"]
            c_floor = max(int(c_cfg["accept"]), int(c_cfg["part_floor"]) * 2)
            c_reserve = max(c_floor, int(c_cfg["target"]))
            rem_total = total_target - int(written_so_far)
            dyn_target = max(min_safe + 1000, min(max_safe, rem_total - c_reserve))
            dyn_min = max(min_safe, min(int(cfg["min"]), dyn_target - 1800))
            dyn_max = max(dyn_min + 2000, min(max_safe, dyn_target + 2000))
        else:
            rem_min = total_min - int(written_so_far)
            rem_max = total_max - int(written_so_far)
            rem_target = total_target - int(written_so_far)
            dyn_target = max(min_safe + 600, min(max_safe, rem_target))
            dyn_min = max(min_safe, min(max_safe - 1500, max(rem_min, dyn_target - 1800)))
            dyn_max = max(dyn_min + 1500, min(max_safe, max(rem_max, dyn_target + 1800)))

        note = (
            f"📊 RÀNG BUỘC NGÂN SÁCH ĐỘNG (BẮT BUỘC): Tổng trước đó đã đạt {written_so_far:,} ký tự "
            f"(Tổng toàn 7 Part BẮT BUỘC nằm gọn trong {total_min:,}–{total_max:,} ký tự, đích {total_target:,}). "
            f"Vì vậy riêng STAGE {next_stage.upper()} PHẢI đạt đúng {dyn_min:,}–{dyn_max:,} ký tự (Đích: ~{dyn_target:,} ký tự; mỗi Part >= {part_floor:,} ký tự). "
            f"Cấm viết tràn vượt {dyn_max:,} ký tự!"
        )
        return dyn_min, dyn_max, dyn_target, note

    def _build_step4_part_initial_prompt(
        self,
        ma_id: str,
        part_letter: str,
        locked_title: str,
        min_c: int,
        max_c: int,
        target_c: int,
        step3_context: str = "",
        prev_part_tail: str = "",
        in_same_writer_chat: bool = False,
        stage_handoff: str = "",
        dynamic_budget_note: str = "",
    ) -> str:
        ck_s4 = self._get_idea_channel_key(ma_id=ma_id)
        is_homeless = ck_s4 == "homeless"
        is_mafia = ck_s4 == "mafia"
        skill_folder_s4 = (
            "03_writer_homeless"
            if is_homeless
            else ("03_writer_mafia" if is_mafia else "03_viet_kich_ban_padre_mx")
        )
        skill_md = (
            ""
            if in_same_writer_chat
            else self._strip_local_cli_blocks_for_web(
                self._load_skill_markdown(skill_folder_s4)
            )
        )
        compact_s3 = self._extract_compact_step3_for_part(step3_context, part_letter)
        stage_outline_slice = self._extract_stage_parts_slice(step3_context, part_letter)
        handoff_block = (
            f"\n\n========== KHÓA RÀNG BUỘC TỪ STAGE TRƯỚC ==========\n{stage_handoff}\n==================================================="
            if stage_handoff
            else ""
        )
        dyn_block = f"\n   {dynamic_budget_note}" if dynamic_budget_note else ""
        if is_homeless or is_mafia:
            profile_s4 = get_script_length_profile(ck_s4)
            stage_cfg = profile_s4["stages"].get(part_letter.upper(), profile_s4["stages"]["A"])
            part_floor = int(stage_cfg["part_floor"])
            part_count_s4 = {"A": 2, "B": 3, "C": 2}.get(part_letter.upper(), 2)
            per_part_target = int(round(target_c / max(1, part_count_s4), -2))
            niche_label = (
                "MAFIA BOSS × MAID/WAITRESS STORY SCRIPT WRITER V2.0 (`viet-kich-ban-nguoi-hau-tu-gian-y`)"
                if is_mafia
                else "HOMELESS STORY SCRIPT WRITER V3.0 (`viet-kich-ban-homeless`)"
            )
            skill_block = (
                f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 03 ({niche_label}) ==========\n{skill_md}\n=============================================================================================="
                + build_reference_block(self.root_dir, ck_s4, "writer")
                + build_runtime_adapter(ck_s4, "writer")
                if (skill_md and compact_s3)
                else ""
            )
            outline_label = "MAFIA × MAID 7-PART OUTLINE" if is_mafia else "HOMELESS 7-PART OUTLINE"
            ctx_block = (
                f"\n\n========== DÀN Ý ĐÚNG CỦA STAGE {part_letter.upper()} ({outline_label}) ==========\n{stage_outline_slice or compact_s3}\n=========================================================================="
                if in_same_writer_chat and (stage_outline_slice or compact_s3)
                else (
                    f"\n\n========== DÀN Ý 7 PHẦN & CANON CONTINUITY TỪ BƯỚC TRƯỚC ==========\n{compact_s3}\n==================================================================="
                    if compact_s3
                    else ""
                )
            )
            prev_block = (
                f"\n\n========== ĐOẠN KẾT CỦA STAGE TRƯỚC (ĐỂ NỐI MẠCH TRUYỆN LIỀN MẠCH 100%, TUYỆT ĐỐI KHÔNG LẶP LẠI) ==========\n"
                f"«...{prev_part_tail[-1200:]}»\n"
                f"==========================================================================================================="
                if prev_part_tail
                else ""
            )
            p_up = part_letter.upper()
            stage_parts = {"A": (1, 2), "B": (3, 4, 5), "C": (6, 7)}.get(p_up, (1, 2))
            parts_label = ", ".join(f"`[PART {n}]`" for n in stage_parts)
            stage_desc = (
                f"STAGE {p_up} — Write complete {parts_label} in American English (`en-US`) "
                f"(Each Part ~{per_part_target:,} chars >= {part_floor:,} chars; Stage {p_up} Total: {min_c:,}–{max_c:,} chars)"
            )
            headings_rule = (
                f"MUST use standalone heading lines {parts_label} in order and write every listed Part in full "
                f"(each Part >= {part_floor:,} chars; target ~{per_part_target:,} chars/Part)."
            )
            if is_mafia:
                ledger_rule = {
                    "A": "Lock exact names, ages, USD amounts, US locations, security details and physical evidence. Establish the heroine's quiet competence and the injustice without a premature reveal.",
                    "B": "Preserve all Stage A facts. Deepen protection and trust through consent, investigate through seeded evidence, and escalate the conflict through `[PART 5]`.",
                    "C": "Pay off every seeded clue in `[PART 6]`. The heroine must take the decisive action, then deliver emotional justice and a consensual romantic or dignity payoff in `[PART 7]`.",
                }.get(p_up, "")
                word_rule = (
                    f"\n   Word budget for this Stage: about {int(stage_cfg['words']):,} spoken words. "
                    "The whole script must stay under 8,000 words."
                )
            else:
                ledger_rule = {
                    "A": "Strictly enforce `CANON_CONTINUITY_HANDOFF` (`STAGE A`): Lock exact character names, ages, USD amounts, US locations, and physical clues/hidden legacy items without premature reveal.",
                    "B": "Strictly enforce `CANON_CONTINUITY_HANDOFF` (`STAGE A` -> `STAGE B`): Preserve 100% of character names, ages, USD amounts, property details, and escalate the investigation/discovery and confrontation through `[PART 5]`.",
                    "C": "Strictly enforce `CANON_CONTINUITY_HANDOFF` (`STAGE B` -> `STAGE C`): Pay off 100% of planted clues, deeds, and hidden legacy items in `[PART 6]` and deliver emotional justice and quiet dignity in `[PART 7]`.",
                }.get(p_up, "")
                word_rule = ""
            skill_name = (
                "viet-kich-ban-nguoi-hau-tu-gian-y` V2.0"
                if is_mafia
                else "viet-kich-ban-homeless` V3.0"
            )
            evidence_hint = (
                "bằng chứng vật lý/tài chính/an ninh hợp lý tại Mỹ"
                if is_mafia
                else "chi tiết tài sản/hồ sơ pháp lý tại Mỹ"
            )

            return f"""[NEW CHAT #2 — SKILL 03 STAGE {p_up}] CHẠY NGAY STEP 3 ({stage_desc}) CHO MÃ {ma_id}
CURRENT_FINAL_TITLE: {locked_title}{handoff_block}{ctx_block}{prev_block}{skill_block}

QUY TẮC BẮT BUỘC (`{skill_name} — TIẾNG ANH MỸ `en-US`):
1. NGÔN NGỮ & GIỌNG KỂ: Viết 100% bằng tiếng Anh Mỹ (`en-US`) chuẩn mực, giàu hình ảnh điện ảnh, cảm xúc chân thực, tự nhiên để đọc Voice TTS.
2. NHÃN PHẦN BẮT BUỘC: {headings_rule}
3. SỔ CÁI LIÊN TỤC (`CANON_CONTINUITY`): {ledger_rule}
4. ⚠️ CẤM TUYỆT ĐỐI RÒ RỈ TIÊU ĐỀ & METADATA: Ngoài các dòng nhãn phần độc lập (`[PART 1]`..`[PART 7]`), TUYỆT ĐỐI KHÔNG in lại dòng `CURRENT_FINAL_TITLE:`, `LOCKED_TITLE:`, `STAGE_A_COUNT_GATE:`, `Scene 1:`, cue trong ngoặc vuông hay ghi chú đạo diễn vào trong văn bản truyện.
5. MỤC TIÊU ĐỘ DÀI CỨNG CỦA STAGE {p_up}: {min_c:,}–{max_c:,} ký tự body (Đích an toàn: ~{target_c:,} ký tự; chia đều ~{per_part_target:,} ký tự cho mỗi Part, mỗi Part >= {part_floor:,} ký tự).{dyn_block}{word_rule}{"" if word_rule else self._stage_length_budget_rule(p_up, min_c, max_c, target_c, "en")}
   ⚠️ TỰ KIỂM SOÁT NGAY KHI VIẾT TỪNG PART: Đếm nhẩm số từ mỗi Part trước khi sang Part tiếp theo (~{int(round(per_part_target / 5.6, -1)):,} từ/Part). Không được kéo dài lan man một Part lên > {int(per_part_target * 1.25):,} ký tự.
6. Triển khai chi tiết từng cảnh theo đúng Dàn ý 7 Phần bằng hành động vật lý cụ thể, đối thoại giàu kịch tính, {evidence_hint}. TUYỆT ĐỐI KHÔNG tóm tắt, không nhảy cóc thời gian, không lặp lại đoạn văn.
7. ⚠️ QUY TẮC TỐC ĐỘ & HIỂN THỊ: TUYỆT ĐỐI KHÔNG bật công cụ Python / Code Interpreter, KHÔNG đóng gói thành file tải về (.txt/.md/.docx). BẮT BUỘC in trực tiếp toàn bộ 100% văn bản kịch bản tiếng Anh Mỹ (`en-US`) ra khung chat ngay lập tức."""
        skill_block = (
            f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 03 (PADRE MX SCRIPT WRITER V4.0) ==========\n{skill_md}\n==================================================================================="
            + build_reference_block(self.root_dir, "padre_mx", "writer")
            + build_runtime_adapter("padre_mx", "writer")
            if (skill_md and compact_s3)
            else ""
        )
        ctx_block = (
            f"\n\n========== DÀN Ý ĐÚNG CỦA STAGE {part_letter.upper()} (`STORY_BLUEPRINT_V4`) ==========\n{stage_outline_slice or compact_s3}\n======================================================================"
            if in_same_writer_chat and (stage_outline_slice or compact_s3)
            else (
                f"\n\n========== DÀN Ý 7 PHẦN, STORY BLUEPRINT V4.0 & CANON CONTINUITY TỪ BƯỚC TRƯỚC ==========\n{compact_s3}\n==================================================================="
                if compact_s3
                else ""
            )
        )
        prev_block = (
            f"\n\n========== ĐOẠN KẾT CỦA STAGE TRƯỚC (ĐỂ NỐI MẠCH TRUYỆN LIỀN MẠCH 100%, TUYỆT ĐỐI KHÔNG LẶP LẠI) ==========\n"
            f"«...{prev_part_tail[-1200:]}»\n"
            f"==========================================================================================================="
            if prev_part_tail
            else ""
        )
        p_up = part_letter.upper()
        n_parts_es = 3 if p_up == "B" else 2
        per_part_es = int(round(target_c / n_parts_es, -2))
        if p_up == "A":
            stage_desc = f"STAGE A — Viết trọn vẹn `[PART 1]` và `[PART 2]` (Mỗi Part ~{per_part_es:,} ký tự, >= 8.500; Tổng Stage A: {min_c:,}–{max_c:,} ký tự)"
            headings_rule = f"BẮT BUỘC mở đầu bằng dòng tiêu đề phần độc lập `[PART 1]`, viết Phần 1 (~{per_part_es:,} ký tự ≈ {int(round(per_part_es/5.8, -1)):,} palabras), sau đó xuống dòng ghi `[PART 2]` và viết Phần 2 (~{per_part_es:,} ký tự)."
            ledger_rule = "Tuân thủ nghiêm ngặt `CONTINUITY_LEDGER_V4` (`LEDGER_INIT` -> `LEDGER_A`): Khởi tạo chính xác tuổi nhân vật, số tiền MXN, vật chứng pháp lý đang được giữ kín (chưa lộ diện cho phe phản diện ở Stage A) và cài cắm các vòng lặp giữ chân (`open_loops`)."
        elif p_up == "B":
            stage_desc = f"STAGE B — Viết nối tiếp trọn vẹn `[PART 3]`, `[PART 4]` và `[PART 5]` ngay trên cùng đoạn chat New Chat #2 (Mỗi Part ~{per_part_es:,} ký tự, >= 8.500; Tổng Stage B: {min_c:,}–{max_c:,} ký tự)"
            headings_rule = f"BẮT BUỘC mở đầu bằng dòng tiêu đề phần độc lập `[PART 3]`, viết Phần 3 (~{per_part_es:,} ký tự ≈ {int(round(per_part_es/5.8, -1)):,} palabras), rồi xuống dòng ghi `[PART 4]` (~{per_part_es:,} ký tự) và `[PART 5]` (~{per_part_es:,} ký tự)."
            ledger_rule = "Tuân thủ nghiêm ngặt `CONTINUITY_LEDGER_V4` (`LEDGER_A` -> `LEDGER_B`): Giữ đồng nhất 100% tên gọi, tuổi, con số MXN, địa điểm và trạng thái hiểu biết của nhân vật (`character_knowledge_matrix`) từ Stage A; đẩy cao trào điều tra công chứng và đối đầu pháp lý ở `[PART 5]`."
        else:
            stage_desc = f"STAGE C — Viết nối tiếp trọn vẹn `[PART 6]` và `[PART 7]` ngay trên cùng đoạn chat New Chat #2 (Mỗi Part ~{per_part_es:,} ký tự, >= 8.500; Tổng Stage C: {min_c:,}–{max_c:,} ký tự)"
            headings_rule = f"BẮT BUỘC mở đầu bằng dòng tiêu đề phần độc lập `[PART 6]`, viết Phần 6 (~{per_part_es:,} ký tự ≈ {int(round(per_part_es/5.8, -1)):,} palabras), sau đó xuống dòng ghi `[PART 7]` (~{per_part_es:,} ký tự) khép lại toàn bộ câu chuyện."
            ledger_rule = "Tuân thủ nghiêm ngặt `CONTINUITY_LEDGER_V4` (`LEDGER_B` -> `LEDGER_C`): Giải quyết trọn vẹn 100% các vòng lặp đã mở (`closed_loops`), thu hồi toàn bộ vật chứng pháp lý đã gieo (`setup_payoff_map`) tại `[PART 6]` và khép lại bằng sự bình yên, phẩm giá của người cha ở `[PART 7]`."

        return f"""[NEW CHAT #2 — SKILL 03 STAGE {p_up}] CHẠY NGAY STEP 3 ({stage_desc}) CHO MÃ {ma_id}
CURRENT_FINAL_TITLE: {locked_title}{handoff_block}{ctx_block}{prev_block}{skill_block}

QUY TẮC BẮT BUỘC (`padre-mx-script-writer` V4.0.0 — TIẾNG TÂY BAN NHA MEXICO `es-MX`):
1. NGÔN NGỮ & GIỌNG KỂ: Viết 100% bằng tiếng Tây Ban Nha Mexico (`es-MX`) chuẩn mực, ngôi thứ nhất của người cha lớn tuổi Mexico (`yo`), giàu cảm xúc, tự nhiên để đọc Voice TTS. Tuyệt đối KHÔNG dùng từ vựng Tây Ban Nha châu Âu (`vosotros`, `os`, `ordenador`, `coche`, `zumo`). Đầy đủ dấu câu mở `¿...?`, `¡...!` và trọng âm tiếng Tây Ban Nha.
2. NHÃN PHẦN BẮT BUỘC: {headings_rule}
3. SỔ CÁI LIÊN TỤC V4.0 (`CONTINUITY_LEDGER_V4`): {ledger_rule}
4. ⚠️ CẤM TUYỆT ĐỐI RÒ RỈ TIÊU ĐỀ & METADATA: Ngoài các dòng nhãn phần độc lập (`[PART 1]`..`[PART 7]`), TUYỆT ĐỐI KHÔNG in lại dòng `CURRENT_FINAL_TITLE:`, `LOCKED_TITLE:`, `STAGE_A_COUNT_GATE:`, `LEDGER_A:`, `Escena 1:`, hay ghi chú đạo diễn vào trong văn bản truyện.
5. MỤC TIÊU ĐỘ DÀI CỨNG CỦA STAGE {p_up}: {min_c:,}–{max_c:,} ký tự body (Đích an toàn: ~{target_c:,} ký tự; mỗi Part ~{per_part_es:,} ký tự, sàn 8.500 ký tự).{dyn_block}{self._stage_length_budget_rule(p_up, min_c, max_c, target_c, "es")}
   ⚠️ TỰ KIỂM TRA TỪNG PART NGAY KHI VIẾT: Viết xong mỗi `[PART]` phải ước lượng ngay (~{int(round(per_part_es/5.8, -1)):,} palabras ≈ {per_part_es:,} ký tự). Nếu cảnh dài quá thì cô đọng câu thừa ngay trước khi sang `[PART]` tiếp theo — TUYỆT ĐỐI KHÔNG viết mỗi Part 18.000–25.000 ký tự!
6. Triển khai chi tiết, sâu sắc từng cảnh theo Blueprint V4 bằng hành động cụ thể, đối thoại gia đình/pháp lý kịch tính, chi tiết văn bản công chứng/tài chính thực tế tại Mexico. TUYỆT ĐỐI KHÔNG tóm tắt, không nhảy cóc thời gian, không lặp lại cùng một câu cảm thán.
7. ⚠️ QUY TẮC TỐC ĐỘ & HIỂN THỊ: TUYỆT ĐỐI KHÔNG bật công cụ Python / Code Interpreter, KHÔNG đóng gói thành file tải về (.txt/.md/.docx). BẮT BUỘC in trực tiếp toàn bộ 100% văn bản kịch bản tiếng Tây Ban Nha (`es-MX`) ra khung chat ngay lập tức."""

    def _build_step4_part_continue_prompt(
        self,
        part_letter: str,
        current_pure: int,
        min_c: int,
        max_c: int,
        target_c: int,
        last_tail_ja: str,
        step3_context: str = "",
        ma_id: str = "",
    ) -> str:
        needed = max(800, target_c - current_pure)
        p_up = part_letter.upper()
        ck_cont = self._get_idea_channel_key(ma_id=ma_id)
        part_floor_cont = int(
            get_script_length_profile(ck_cont)["stages"]
            .get(p_up, {})
            .get("part_floor", 8500)
        )
        stage_end_rule = (
            "4. Nếu `[PART 7]` đã có đoạn kết hoàn chỉnh, TUYỆT ĐỐI KHÔNG viết thêm sau đoạn kết. Chỉ trả về đúng một dòng `STAGE_COMPLETE`; hệ thống sẽ tự cân lại độ dài bên trong truyện."
            if p_up == "C"
            else "4. Không tạo cảnh hoặc tình tiết ngoài dàn ý chỉ để đủ độ dài."
        )
        expected_parts_str = (
            "`[PART 1]` và `[PART 2]`"
            if p_up == "A"
            else (
                "`[PART 3]`, `[PART 4]` và `[PART 5]`"
                if p_up == "B"
                else "`[PART 6]` và `[PART 7]`"
            )
        )
        stage_slice = (
            self._extract_stage_parts_slice(step3_context, p_up)
            if step3_context
            else ""
        )
        ctx_reminder = (
            f"\n\n========== NHẮC LẠI DÀN Ý STAGE {p_up} ({expected_parts_str}) ==========\n"
            f"{stage_slice}\n"
            f"========================================================================\n"
            if stage_slice
            else ""
        )
        if self._get_idea_channel_key(ma_id=ma_id) in ("homeless", "mafia"):
            return f"""[KIỂM TRA ĐỘ DÀI CỨNG — STAGE {p_up} ({expected_parts_str})]
- Số ký tự hiện tại của STAGE {p_up} mới đạt: {current_pure:,} ký tự.
- Ngưỡng bắt buộc của STAGE {p_up}: {min_c:,}–{max_c:,} ký tự (Chỉ cần viết thêm khoảng {needed:,} ký tự nữa, KHÔNG viết vượt trần {max_c:,}; mỗi Part >= {part_floor_cont:,} ký tự).{ctx_reminder}
YÊU CẦU VIẾT TIẾP NỐI STAGE {p_up} BẰNG TIẾNG ANH MỸ (`en-US`):
1. Hãy viết TIẾP NỐI NGAY LẬP TỨC từ đoạn kết vừa rồi:
   «...{last_tail_ja}»
2. Triển khai tiếp các diễn biến còn lại của {expected_parts_str} theo đúng dàn ý (nếu chưa mở sang Part tiếp theo thuộc Stage {p_up} thì nhớ đặt dòng nhãn `[PART X]` độc lập rồi viết vừa đủ Part đó; nếu đã ở Part cuối của Stage {p_up} thì chỉ viết tiếp vừa đủ ~{needed:,} ký tự rồi kết thúc Stage).
3. TUYỆT ĐỐI KHÔNG bật công cụ Python/Code Interpreter, KHÔNG tạo file tải về, KHÔNG lặp lại những đoạn đã viết ở trên, KHÔNG nhảy sang Stage tiếp theo. Chỉ xuất trực tiếp 100% văn bản tự sự và đối thoại tiếng Anh Mỹ (`en-US`) ra khung chat nối tiếp.
{stage_end_rule}"""

        return f"""[KIỂM TRA ĐỘ DÀI CỨNG — STAGE {p_up} ({expected_parts_str})]
- Số ký tự hiện tại của STAGE {p_up} mới đạt: {current_pure:,} ký tự.
- Ngưỡng bắt buộc của STAGE {p_up}: {min_c:,}–{max_c:,} ký tự (Chỉ cần viết thêm khoảng {needed:,} ký tự nữa, KHÔNG viết vượt trần {max_c:,}; mỗi Part >= {part_floor_cont:,} ký tự).{ctx_reminder}
YÊU CẦU VIẾT TIẾP NỐI STAGE {p_up} BẰNG TIẾNG TÂY BAN NHA MEXICO (`es-MX`):
1. Hãy viết TIẾP NỐI NGAY LẬP TỨC từ đoạn kết vừa rồi:
   «...{last_tail_ja}»
2. Triển khai tiếp các diễn biến còn lại của {expected_parts_str} theo đúng dàn ý (nếu chưa mở sang Part tiếp theo thuộc Stage {p_up} thì nhớ đặt dòng nhãn `[PART X]` độc lập rồi viết vừa đủ Part đó; nếu đã ở Part cuối của Stage {p_up} thì chỉ viết tiếp vừa đủ ~{needed:,} ký tự rồi kết thúc Stage).
3. TUYỆT ĐỐI KHÔNG bật công cụ Python/Code Interpreter, KHÔNG tạo file tải về, KHÔNG lặp lại những đoạn đã viết ở trên, KHÔNG nhảy sang Stage tiếp theo. Chỉ xuất trực tiếp 100% văn bản tự sự và đối thoại tiếng Tây Ban Nha Mexico (`es-MX`) ra khung chat nối tiếp.
{stage_end_rule}"""

    def _format_audit_script_payload(
        self,
        language: str,
        title: str,
        count_a: int,
        count_b: int,
        count_c: int,
        part_a_text: str,
        part_b_text: str,
        part_c_text: str,
    ) -> str:
        if not (part_a_text or part_b_text or part_c_text):
            return ""
        return (
            f"\n\n========== {title} (`{language}`) ==========\n"
            f"--- [BẮT ĐẦU STAGE A: PART 1 & PART 2 ({count_a:,} chars)] ---\n{part_a_text}\n--- [KẾT THÚC STAGE A] ---\n\n"
            f"--- [BẮT ĐẦU STAGE B: PART 3, PART 4 & PART 5 ({count_b:,} chars)] ---\n{part_b_text}\n--- [KẾT THÚC STAGE B] ---\n\n"
            f"--- [BẮT ĐẦU STAGE C: PART 6 & PART 7 ({count_c:,} chars)] ---\n{part_c_text}\n--- [KẾT THÚC STAGE C] ---\n"
            f"================================================================================"
        )

    def _build_step5_audit_prompt(
        self,
        ma_id: str,
        locked_title: str,
        count_a: int,
        count_b: int,
        count_c: int,
        total_count: int,
        part_a_text: str = "",
        part_b_text: str = "",
        part_c_text: str = "",
        step3_context: str = "",
    ) -> str:
        ck_s5 = self._get_idea_channel_key(ma_id=ma_id)
        profile = get_script_length_profile(ck_s5)
        skill_md = self._load_skill_markdown(profile["audit_skill"])
        skill_block = (
            f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 04 ({profile['label']} — VÒNG 1/2: LOGIC, CANON & CHÍNH TẢ) ==========\n{skill_md}\n================================================================================"
            if skill_md
            else ""
        )
        clean_arch = self._clean_step3_outline_markup(step3_context)
        arch_excerpt = (
            f"\n\n========== DÀN Ý & CANON CONTINUITY ĐÃ KHÓA ==========\n{clean_arch[:11000]}\n======================================================"
            if clean_arch
            else ""
        )
        script_payload = self._format_audit_script_payload(
            profile["language"],
            "TOÀN BỘ KỊCH BẢN 7 PHẦN CẦN KIỂM ĐỊNH VÒNG 1/2 (LOGIC)",
            count_a,
            count_b,
            count_c,
            part_a_text,
            part_b_text,
            part_c_text,
        )
        return f"""CHẠY NGAY QA VÒNG 1/2 (LOGIC, NHÂN QUẢ, CANON LIÊN TỤC & CHÍNH TẢ `{profile['language']}`) CHO MÃ {ma_id} — KÊNH {profile['label']}
- CURRENT_FINAL_TITLE: {locked_title}
- Số liệu do hệ thống Python bên ngoài đếm:
  + STAGE A (`[PART 1]`–`[PART 2]`): {count_a:,} chars
  + STAGE B (`[PART 3]`–`[PART 5]`): {count_b:,} chars
  + STAGE C (`[PART 6]`–`[PART 7]`): {count_c:,} chars
  + TOTAL (`[PART 1]`–`[PART 7]`): {total_count:,} chars
  + ĐỊNH MỨC KÊNH: {profile['total_min']:,}–{profile['total_max']:,} chars{arch_excerpt}{skill_block}{build_reference_block(self.root_dir, ck_s5, "audit_logic")}{build_runtime_adapter(ck_s5, "audit")}{script_payload}{build_script_scan_hints(ck_s5, {'A': part_a_text, 'B': part_b_text, 'C': part_c_text})}

⚠️ YÊU CẦU KIỂM ĐỊNH VÒNG 1/2 (CHỈ TẬP TRUNG LOGIC & SỬA DỨT ĐIỂM 1 LẦN):
Hãy đọc toàn bộ 7 Phần và kiểm tra chặt chẽ nhân-quả, timeline, tuổi nhân vật, con số tiền/tài sản, kiến thức từng nhân vật, {profile['logic_focus']} Đồng thời kiểm tra chính tả/ngữ pháp {profile['language_name']}, rò rỉ tiêu đề hoặc ghi chú đạo diễn. Gom toàn bộ lỗi logic tìm thấy vào 1 lượt bản vá chính xác để sửa xong dứt điểm trong lượt này.

{build_audit_output_contract(ck_s5, allow_patches=True)}"""

    def _build_step5_round2_quality_audit_prompt(
        self,
        ma_id: str,
        locked_title: str,
        count_a: int,
        count_b: int,
        count_c: int,
        total_count: int,
        part_a_text: str = "",
        part_b_text: str = "",
        part_c_text: str = "",
        round1_report: str = "",
        in_same_audit_chat: bool = True,
    ) -> str:
        ck_r2 = self._get_idea_channel_key(ma_id=ma_id)
        profile = get_script_length_profile(ck_r2)
        r1_excerpt = (
            ""
            if in_same_audit_chat
            else f"\n\n========== TÓM TẮT KẾT QUẢ AUDIT VÒNG 1 ==========\n{round1_report[:2500] or 'Không có báo cáo'}\n================================================="
        )
        script_payload = (
            "\n\n(Dùng kịch bản 7 Phần đã có ngay phía trên trong đoạn chat này; Vòng 1 không thay đổi văn bản.)"
            if in_same_audit_chat
            else self._format_audit_script_payload(
                profile["language"],
                "KỊCH BẢN HIỆN TẠI SAU VÒNG 1 — HÃY ĐỌC LẠI TOÀN BỘ",
                count_a,
                count_b,
                count_c,
                part_a_text,
                part_b_text,
                part_c_text,
            )
        )
        return f"""CHẠY NGAY QA VÒNG 2/2 (TÍNH TRUYỀN CẢM, GIỮ CHÂN NGƯỜI NGHE, NHỊP ĐIỆU & GIỌNG ĐỌC TTS) CHO MÃ {ma_id} — KÊNH {profile['label']}
- CURRENT_FINAL_TITLE: {locked_title}
- Số ký tự hiện tại:
  + STAGE A: {count_a:,} chars | STAGE B: {count_b:,} chars | STAGE C: {count_c:,} chars
  + TOTAL: {total_count:,} chars (định mức {profile['total_min']:,}–{profile['total_max']:,}){r1_excerpt}{build_reference_block(self.root_dir, ck_r2, "audit_quality")}{build_runtime_adapter(ck_r2, "audit")}{script_payload}{build_script_scan_hints(ck_r2, {'A': part_a_text, 'B': part_b_text, 'C': part_c_text})}

⚠️ YÊU CẦU KIỂM ĐỊNH VÒNG 2/2 (CHỈ CHẠY ĐÚNG LƯỢT NÀY NỮA LÀ CHỐT XUẤT BẢN):
Tập trung đánh giá sâu tính truyền cảm, sức hút giữ chân người nghe (đặc biệt 3 phút đầu & các chuyển đoạn cuối Part), nhịp điệu, tránh lặp ý/sáo rỗng và độ tự nhiên khi đọc Voice TTS: {profile['quality_focus']}
Đoạn đã truyền cảm và tự nhiên phải giữ nguyên; chỉ vá đúng những chỗ lời văn bị khô, sượng, lặp ý hoặc mất lực giữ chân người nghe (tuyệt đối không làm lệch độ dài khỏi {profile['total_min']:,}–{profile['total_max']:,}).

{build_audit_output_contract(ck_r2, allow_patches=True)}"""

    def _build_final_verify_prompt(
        self,
        ma_id: str,
        locked_title: str,
        count_a: int,
        count_b: int,
        count_c: int,
        total_count: int,
        part_a_text: str,
        part_b_text: str,
        part_c_text: str,
        step3_context: str = "",
    ) -> str:
        ck_f = self._get_idea_channel_key(ma_id=ma_id)
        profile = get_script_length_profile(ck_f)
        skill_md = self._load_skill_markdown(profile["audit_skill"])
        script_payload = self._format_audit_script_payload(
            profile["language"],
            "BẢN CUỐI CẦN XÁC MINH",
            count_a,
            count_b,
            count_c,
            part_a_text,
            part_b_text,
            part_c_text,
        )
        return f"""XÁC MINH CUỐI ĐỘC LẬP (CHỈ ĐỌC, KHÔNG SỬA) CHO MÃ {ma_id} — KÊNH {profile['label']}
- CURRENT_FINAL_TITLE: {locked_title}
- TOTAL: {total_count:,} chars (định mức {profile['total_min']:,}–{profile['total_max']:,})

========== DÀN Ý & CANON ĐÃ KHÓA ==========
{step3_context[:9000]}
===========================================

========== TIÊU CHUẨN SKILL 04 ==========
{skill_md}
========================================={build_runtime_adapter(ck_f, "audit")}{script_payload}

Bạn chưa từng thấy các lượt trước. Hãy đọc lại toàn bộ và kết luận bản này có đủ điều kiện phát hành không, xét cả logic ({profile['logic_focus']}) lẫn chất lượng ({profile['quality_focus']}).

{build_audit_output_contract(ck_f, allow_patches=False)}"""

    def _build_stage_resize_prompt(
        self,
        ma_id: str,
        channel_key: str,
        locked_title: str,
        stage: str,
        stage_text: str,
        target_chars: int,
        action: str,
        step3_context: str,
    ) -> str:
        profile = get_script_length_profile(channel_key)
        parts = {"A": (1, 2), "B": (3, 4, 5), "C": (6, 7)}[stage]
        labels = ", ".join(f"[PART {n}]" for n in parts)
        action_text = (
            "Viết gọn bằng cách bỏ đoạn lặp và câu thừa"
            if action == "condense"
            else "Mở rộng bên trong các cảnh đã có bằng hành động, hậu quả và đối thoại cần thiết"
        )
        return f"""BIÊN TẬP ĐỘ DÀI STAGE {stage} CHO MÃ {ma_id} — KÊNH {profile['label']}
CURRENT_FINAL_TITLE: {locked_title}

========== DÀN Ý ĐÃ KHÓA ==========
{self._extract_compact_step3_for_part(step3_context, stage)[:16000]}
===================================

========== STAGE {stage} HIỆN TẠI ({len(stage_text):,} ký tự) ==========
{stage_text}
================================================

YÊU CẦU:
1. {action_text} để Stage {stage} đạt khoảng {target_chars:,} ký tự (sai số tối đa 5%).
2. Giữ nguyên mọi sự kiện, tên, tuổi, số tiền, địa điểm, vật chứng và thứ tự cảnh. Không thêm tình tiết mới.
3. Giữ nguyên đoạn cuối cùng của Stage. Không tóm tắt.
4. Giữ đúng các dòng nhãn độc lập: {labels}.
5. Viết bằng {profile['language_name']} (`{profile['language']}`), không ghi chú đạo diễn, không dùng Python và không tạo file.
6. Chỉ xuất theo đúng khung sau, marker nằm riêng một dòng:
@@STAGE_BEGIN
(toàn bộ Stage {stage})
@@STAGE_END"""

    def _build_part_resize_prompt(
        self,
        ma_id: str,
        channel_key: str,
        locked_title: str,
        part_num: int,
        part_text: str,
        target_chars: int,
        action: str,
        step3_context: str = "",
    ) -> str:
        """Tạo prompt biên tập gọn/mở rộng đúng 1 [PART N] duy nhất để giữ trọn cốt truyện và cái kết."""
        profile = get_script_length_profile(channel_key)
        lang_code = "en" if profile["language"].startswith("en") else "es"
        word_unit = "words" if lang_code == "en" else "palabras"
        cpw = 5.6 if lang_code == "en" else 5.8
        target_words = int(round(target_chars / cpw, -1))
        part_outline = self._extract_single_part_outline(step3_context, part_num)
        outline_blk = (
            f"\n\n========== DÀN Ý CANON CỦA [PART {part_num}] ==========\n{part_outline}\n=================================================="
            if part_outline
            else ""
        )
        action_text = (
            "Viết gọn sâu sắc lại bằng cách gọt câu cảm thán lặp, mô tả thừa nhưng GIỮ NGUYÊN 100% cốt truyện, tên tuổi, con số, tình tiết và cái kết"
            if action == "condense"
            else "Mở rộng chiều sâu cảm xúc, hành động vật lý và đối thoại ngay bên trong các cảnh đã có của Part này (không bịa tình tiết mâu thuẫn)"
        )
        return f"""BIÊN TẬP CHỈ RIÊNG `[PART {part_num}]` CHO MÃ {ma_id} — KÊNH {profile['label']}
CURRENT_FINAL_TITLE: {locked_title}{outline_blk}

========== NỘI DUNG `[PART {part_num}]` HIỆN TẠI ({len(part_text):,} ký tự) ==========
{part_text}
=========================================================================

YÊU CẦU BẮT BUỘC:
1. {action_text} để `[PART {part_num}]` đạt khoảng {target_chars:,} ký tự (≈ {target_words:,} {word_unit}, sai số tối đa ±5%).
2. GIỮ NGUYÊN dòng tiêu đề `[PART {part_num}]` đứng riêng dòng đầu tiên.
3. GIỮ NGUYÊN mọi tên nhân vật, tuổi, số tiền, địa điểm, vật chứng và ĐOẠN KẾT của `[PART {part_num}]`.
4. Viết 100% bằng {profile['language_name']} (`{profile['language']}`), tự nhiên để đọc Voice TTS, không bình luận thêm, không dùng Python, không tạo file.
5. Chỉ xuất theo đúng khung sau, marker nằm riêng một dòng:
@@PART_BEGIN
[PART {part_num}]
(toàn bộ nội dung đã biên tập của PART {part_num})
@@PART_END"""

    def _enforce_script_length(
        self,
        session: Any,
        ma_id: str,
        channel_key: str,
        locked_title: str,
        stage_texts: Dict[str, str],
        step3_context: str,
        part_files: Dict[str, Path],
        max_rounds: int = 3,
    ) -> Tuple[Dict[str, str], Dict[str, Any]]:
        """Cân độ dài thông minh: ưu tiên cấp Stage (1 lượt/Stage + Thinking Fast) khi lệch lớn/nhiều Part, rồi mới chỉnh lẻ từng [PART]."""
        stages = {
            k: ensure_part_headings_for_stage(v, k) for k, v in stage_texts.items()
        }
        for k in ("A", "B", "C"):
            if k in part_files:
                part_files[k].write_text(stages[k], encoding="utf-8")

        gate = run_machine_script_gate(assemble_stages(stages), channel_key, self.root_dir)
        profile = get_script_length_profile(channel_key)
        if int(gate.get("chars") or 0) > int(profile["total_max"]) * 1.35:
            max_rounds = max(max_rounds, 9)

        for round_no in range(1, max_rounds + 1):
            if gate["passed"] or self.should_stop:
                break

            # Kiểm tra trước: nếu chênh lệch tổng > 12.000 chữ HOẶC có >= 2 Part cùng lệch trong một Stage -> sửa cấp Stage 1 lượt cho siêu nhanh!
            stage_plan_first = plan_stage_resize(stages, channel_key, gate)
            part_plan = plan_part_resize(stages, channel_key, gate)
            use_stage_first = False
            if stage_plan_first:
                st_info = inspect_stage_part_lengths(
                    stages[stage_plan_first["stage"]], stage_plan_first["stage"], channel_key
                )
                bad_cnt_in_stage = len(st_info.get("need_adjust") or [])
                total_gap = abs(int(gate.get("chars") or 0) - int(profile["total_target"]))
                if bad_cnt_in_stage >= 2 or total_gap > 12000 or not part_plan:
                    use_stage_first = True

            if part_plan and not use_stage_first:
                letter = part_plan["stage"]
                pnum = int(part_plan["part_num"])
                part_cur = part_plan["part_text"]
                cur_p_chars = int(part_plan["part_chars"])
                t_chars = int(part_plan["target_chars"])
                self._emit(
                    message=(
                        f"[{ma_id}] ✂️ Tổng {gate['chars']:,} chữ — `[PART {pnum}]` ({cur_p_chars:,} chữ) "
                        f"đang {'vượt' if part_plan['action'] == 'condense' else 'thiếu'} chuẩn -> Cân nhanh về ~{t_chars:,} chữ (lượt {round_no}/{max_rounds})..."
                    )
                )
                session.start_fresh_chat(
                    f"PART_RESIZE_{pnum}_{round_no}",
                    lock_thinking_medium=True,
                    thinking_effort="fast",
                )
                response = session.send_prompt_and_wait(
                    self._build_part_resize_prompt(
                        ma_id=ma_id,
                        channel_key=channel_key,
                        locked_title=locked_title,
                        part_num=pnum,
                        part_text=part_cur,
                        target_chars=t_chars,
                        action=part_plan["action"],
                        step3_context=step3_context,
                    ),
                    step_label=f"PART_RESIZE_{pnum}_{round_no}",
                    timeout_sec=600,
                    progress_cb=lambda st, ch, pn=pnum: self._emit(
                        message=f"[{ma_id}] Đang cân nhanh [PART {pn}] ({ch:,} ký tự)..."
                    ),
                    should_stop_cb=lambda: self.should_stop,
                    thinking_effort="fast",
                )
                revised_part, reason = extract_resized_stage(
                    response,
                    letter,
                    part_cur,
                    t_chars,
                    extract_clean_japanese_narration,
                    previous_chars=cur_p_chars,
                    single_part_num=pnum,
                )
                if revised_part:
                    stages[letter] = ensure_part_headings_for_stage(
                        replace_single_part_in_stage(stages[letter], letter, pnum, revised_part),
                        letter,
                    )
                    part_files[letter].write_text(stages[letter], encoding="utf-8")
                    gate = run_machine_script_gate(
                        assemble_stages(stages), channel_key, self.root_dir
                    )
                    continue
                log_warn(
                    "SCRIPT",
                    f"[{ma_id}] Bản cân [PART {pnum}] bị từ chối: {reason} -> Chuyển ngay sang cấp Stage.",
                    project_id=ma_id,
                )

            plan = stage_plan_first or plan_stage_resize(stages, channel_key, gate)
            if not plan:
                break
            letter = plan["stage"]
            self._emit(
                message=(
                    f"[{ma_id}] ⚡ Độ dài {gate['chars']:,} chữ lệch lớn -> "
                    f"Cân trọn STAGE {letter} về ~{plan['target_chars']:,} chữ trong 1 lượt (lượt {round_no}/{max_rounds})..."
                )
            )
            session.start_fresh_chat(
                f"STAGE_RESIZE_{letter}_{round_no}",
                lock_thinking_medium=True,
                thinking_effort="fast",
            )
            response = session.send_prompt_and_wait(
                self._build_stage_resize_prompt(
                    ma_id,
                    channel_key,
                    locked_title,
                    letter,
                    stages[letter],
                    int(plan["target_chars"]),
                    plan["action"],
                    step3_context,
                ),
                step_label=f"STAGE_RESIZE_{letter}_{round_no}",
                timeout_sec=720,
                progress_cb=lambda st, ch: self._emit(
                    message=f"[{ma_id}] Đang cân trọn STAGE {letter} ({ch:,} ký tự)..."
                ),
                should_stop_cb=lambda: self.should_stop,
                thinking_effort="fast",
            )
            revised, reason = extract_resized_stage(
                response,
                letter,
                stages[letter],
                int(plan["target_chars"]),
                extract_clean_japanese_narration,
                previous_chars=len(normalize_script_text(stages[letter]).strip()),
            )
            if not revised:
                log_warn(
                    "SCRIPT",
                    f"[{ma_id}] Bản biên tập STAGE {letter} bị từ chối: {reason}",
                    project_id=ma_id,
                )
                continue
            stages[letter] = ensure_part_headings_for_stage(revised, letter)
            part_files[letter].write_text(stages[letter], encoding="utf-8")
            gate = run_machine_script_gate(assemble_stages(stages), channel_key, self.root_dir)
        return stages, gate

    def _apply_audit_patches(
        self,
        ma_id: str,
        channel_key: str,
        audit_text: str,
        stages: Dict[str, str],
        part_files: Dict[str, Path],
        round_label: str,
        length_repair: Optional[
            Callable[[Dict[str, str], Dict[str, Any]], Tuple[Dict[str, str], Dict[str, Any]]]
        ] = None,
    ) -> Tuple[Dict[str, str], List[str], List[str]]:
        """Áp bản vá. Nếu cả lô làm hỏng độ dài hoặc cấu trúc: thử viết bù chữ (`length_repair`),
        không được thì áp lại từng bản và chỉ bỏ đúng bản vá gây hỏng (không hủy cả lô)."""
        patches, truncated = extract_patch_ledger(audit_text)
        updated, applied, failed = apply_patch_ledger(stages, patches)
        if truncated:
            failed.append(f"{truncated} bản vá bị cắt dở")
        if applied:
            gate = run_machine_script_gate(assemble_stages(updated), channel_key, self.root_dir)
            if not gate["passed"] and length_repair is not None:
                repaired, repaired_gate = length_repair(dict(updated), gate)
                if repaired_gate["passed"]:
                    updated, gate = repaired, repaired_gate
            if not gate["passed"]:
                batch_reason = "; ".join(gate["failures"][:2])
                updated, applied = dict(stages), []
                # Bản vá thêm chữ áp trước để bù cho bản vá cắt chữ.
                wanted = [p for p in patches if not any(str(x).startswith(f"{p['id']}:") for x in failed)]
                for patch in sorted(wanted, key=lambda p: len(p["old"]) - len(p["new"])):
                    trial, trial_applied, trial_failed = apply_patch_ledger(updated, [patch])
                    if trial_applied and run_machine_script_gate(
                        assemble_stages(trial), channel_key, self.root_dir
                    )["passed"]:
                        updated = trial
                        applied.extend(trial_applied)
                    else:
                        failed.extend(trial_failed or [f"{patch['id']}: bỏ riêng bản vá này vì {batch_reason}"])
                if applied:
                    log_info(
                        "SCRIPT",
                        f"[{ma_id}] {round_label}: cả lô chưa qua cổng ({batch_reason}) -> áp riêng từng bản, giữ được {len(applied)} bản vá.",
                        project_id=ma_id,
                    )
            if applied:
                for letter, text in updated.items():
                    if text != stages[letter]:
                        updated[letter] = ensure_part_headings_for_stage(text, letter)
                        part_files[letter].write_text(updated[letter], encoding="utf-8")
        if failed:
            log_warn(
                "SCRIPT",
                f"[{ma_id}] {round_label}: {len(failed)} bản vá không áp dụng: {'; '.join(failed[:4])}",
                project_id=ma_id,
            )
        if applied:
            self._emit(
                message=f"[{ma_id}] ✍️ [{round_label}] Đã áp dụng {len(applied)} bản vá đúng đoạn lỗi."
            )
        return (updated if applied else dict(stages)), applied, failed

    def _expand_short_parts_in_audit_chat(
        self,
        session: Any,
        ma_id: str,
        channel_key: str,
        locked_title: str,
        stages: Dict[str, str],
        gate: Dict[str, Any],
        step3_context: str,
        max_rounds: int = 3,
    ) -> Tuple[Dict[str, str], Dict[str, Any]]:
        """Bản vá làm kịch bản thiếu chữ: AI viết vài đoạn CHÈN vào Part ngắn nhất ngay trong đoạn chat QA.
        Không viết lại cả Part (Gemini hay viết quá dài, dễ đụng đoạn kết). Không ghi file; nơi gọi chỉ lưu khi qua cổng."""
        stages = {k: ensure_part_headings_for_stage(v, k) for k, v in stages.items()}
        profile = get_script_length_profile(channel_key)
        for round_no in range(1, max_rounds + 1):
            plan = None if gate["passed"] or self.should_stop else plan_shortest_part_expand(stages, channel_key, gate)
            if not plan:
                break
            pnum, letter, add_chars = int(plan["part_num"]), plan["stage"], int(plan["add_chars"])
            count = max(2, min(4, round(add_chars / 800)))
            self._emit(
                message=(
                    f"[{ma_id}] 📐 Bản vá làm kịch bản còn {int(gate['chars']):,} chữ -> Viết {count} đoạn chèn "
                    f"(~{add_chars:,} chữ) vào `[PART {pnum}]` (lượt {round_no}/{max_rounds})..."
                )
            )
            response = session.send_prompt_and_wait(
                f"""CHÈN THÊM VÀO `[PART {pnum}]` CHO MÃ {ma_id}. Sau khi áp các bản vá, kịch bản còn {int(gate['chars']):,} ký tự (cần ít nhất {int(profile['total_min']):,}), nên cần thêm khoảng {add_chars:,} ký tự.

========== NỘI DUNG `[PART {pnum}]` MỚI NHẤT ==========
{plan["part_text"]}
======================================================

YÊU CẦU:
1. Viết đúng {count} bản vá chèn, tổng phần thêm khoảng {add_chars:,} ký tự (mỗi bản thêm khoảng {add_chars // count:,} ký tự). Không viết lại Part.
2. Mỗi bản vá kéo dài MỘT cảnh đã có bằng đối thoại trực tiếp hoặc hành động, chi tiết nghề có ích. Không tóm tắt lại chuyện đã kể, không suy ngẫm chung chung.
3. Không thêm nhân vật, địa điểm, giấy tờ, con số, mốc giờ, lời hứa hay sự thật mới. Không để ai biết điều họ chưa biết. Không làm sai trạng thái đồ vật, người có mặt và thứ tự cảnh.
4. `@@OLD` chép nguyên văn một đoạn liền mạch 40–200 ký tự có đúng 1 lần trong `[PART {pnum}]`. `@@NEW` bắt đầu bằng NGUYÊN VĂN đoạn đó, rồi tới phần chèn. Câu ngay sau chỗ chèn phải vẫn nối tự nhiên.
5. Không chèn vào hai đoạn cuối của `[PART {pnum}]`. Mỗi bản vá ở một cảnh khác nhau. Mỗi câu tối đa 28 từ.
6. Viết bằng {profile['language_name']} (`{profile['language']}`), số viết bằng chữ. Chỉ xuất các bản vá, không giải thích, không ghi QA_VERDICT:
@@PATCH X1 STAGE={letter}
@@OLD
(đoạn neo nguyên văn)
@@NEW
(đoạn neo nguyên văn + phần chèn)
@@END""",
                step_label=f"QA_PART_INSERT_{pnum}_{round_no}",
                timeout_sec=600,
                progress_cb=lambda st, ch, pn=pnum: self._emit(
                    message=f"[{ma_id}] Đang cân nhanh [PART {pn}] ({ch:,} ký tự)..."
                ),
                should_stop_cb=lambda: self.should_stop,
                thinking_effort="medium",
            )
            patches, _ = extract_patch_ledger(response)
            stages, applied, failed = apply_insert_patches(stages, patches, letter, pnum)
            if failed or not applied:
                log_warn(
                    "SCRIPT",
                    f"[{ma_id}] Đoạn chèn [PART {pnum}]: nhận {len(applied)}/{len(patches)}. {'; '.join(failed[:3])}",
                    project_id=ma_id,
                )
            if applied:
                gate = run_machine_script_gate(assemble_stages(stages), channel_key, self.root_dir)
        return stages, gate

    def _run_script_audit_rounds(
        self,
        session: Any,
        ma_id: str,
        channel_key: str,
        locked_title: str,
        stage_texts: Dict[str, str],
        step3_context: str,
        part_files: Dict[str, Path],
        report_files: Dict[str, Path],
        run_final_verify: bool = False,
    ) -> Dict[str, Any]:
        """Chạy đúng 2 vòng QA (Vòng 1 Logic + Repair 1; Vòng 2 Truyền cảm & Giữ chân + Repair 2); kiểm tra cuối bằng Python."""
        stages = dict(stage_texts)
        result: Dict[str, Any] = {
            "stages": stages,
            "verdict": None,
            "error": "",
            "applied": 0,
            "failed": [],
            "final_verify_ran": False,
            "report": "",
        }

        def _counts() -> Tuple[int, int, int, int]:
            a, b, c = (pure_char_count(stages[k]) for k in ("A", "B", "C"))
            return a, b, c, a + b + c

        length_repair = (
            (
                lambda st, gt: self._expand_short_parts_in_audit_chat(
                    session, ma_id, channel_key, locked_title, st, gt, step3_context
                )
            )
            if channel_key == "padre_mx"
            else None
        )
        try:
            session.start_fresh_chat("NEW_CHAT_3_SKILL_04_AUDIT")
            self._update_idea_record(
                ma_id,
                current_step="QA Vòng 1/2: Kiểm định Logic, Canon & Chính tả",
            )
            self._emit(
                current_step="QA Vòng 1/2 — Logic, Canon & Chính tả",
                progress=78.0,
                message=f"[{ma_id}] 💬 [QA Vòng 1/2] Đang kiểm tra tính logic, nhân-quả và chính tả trên toàn bộ 7 Parts...",
            )
            ca, cb, cc, total = _counts()
            r1_out = session.send_prompt_and_wait(
                self._build_step5_audit_prompt(
                    ma_id, locked_title, ca, cb, cc, total,
                    part_a_text=stages["A"], part_b_text=stages["B"], part_c_text=stages["C"],
                    step3_context=step3_context,
                ),
                step_label="STEP_5_ROUND_1",
                timeout_sec=720,
                progress_cb=lambda st, ch: self._emit(
                    message=f"[{ma_id}] [QA Vòng 1/2 — Logic] Đang kiểm tra ({ch:,} ký tự)..."
                ),
                should_stop_cb=lambda: self.should_stop,
            )
            report_files["r1"].write_text(r1_out, encoding="utf-8")
            stages, applied_r1, failed_r1 = self._apply_audit_patches(
                ma_id, channel_key, r1_out, stages, part_files, "Repair 1 (Logic)",
                length_repair=length_repair,
            )

            self._update_idea_record(
                ma_id,
                current_step="QA Vòng 2/2: Kiểm định Truyền cảm, Giữ chân & Nhịp TTS",
            )
            self._emit(
                current_step="QA Vòng 2/2 — Truyền cảm, Giữ chân & Nhịp đọc TTS",
                progress=82.0,
                message=f"[{ma_id}] 💬 [QA Vòng 2/2] Đang kiểm tra tính truyền cảm, giữ chân người nghe và nhịp đọc TTS...",
            )
            ca, cb, cc, total = _counts()
            r2_out = session.send_prompt_and_wait(
                self._build_step5_round2_quality_audit_prompt(
                    ma_id, locked_title, ca, cb, cc, total,
                    part_a_text=stages["A"], part_b_text=stages["B"], part_c_text=stages["C"],
                    round1_report=r1_out,
                    in_same_audit_chat=not applied_r1,
                ),
                step_label="STEP_5_ROUND_2",
                timeout_sec=720,
                progress_cb=lambda st, ch: self._emit(
                    message=f"[{ma_id}] [QA Vòng 2/2 — Truyền cảm] Đang kiểm tra ({ch:,} ký tự)..."
                ),
                should_stop_cb=lambda: self.should_stop,
            )
            report_files["r2"].write_text(r2_out, encoding="utf-8")
            stages, applied_r2, failed_r2 = self._apply_audit_patches(
                ma_id, channel_key, r2_out, stages, part_files, "Repair 2 (Truyền cảm)",
                length_repair=length_repair,
            )
            if applied_r2 or failed_r2:
                result["applied"] = len(applied_r2)
                result["failed"] = list(failed_r2)
            else:
                result["applied"] = len(applied_r1)
                result["failed"] = list(failed_r1)
            final_text = r2_out
            verdict = parse_qa_verdict(r2_out)

            # Mặc định tắt vòng ChatGPT thứ 3 (run_final_verify=False) theo yêu cầu rút gọn đúng 2 vòng QA;
            # cấu trúc, đủ 7 Part và độ dài được kiểm chứng lại bằng Python run_machine_script_gate ngay sau đây.
            if run_final_verify and (applied_r2 or failed_r2):
                self._emit(
                    current_step="Skill 04 — Xác minh cuối độc lập",
                    progress=84.0,
                    message=f"[{ma_id}] 🔎 Đang xác minh độc lập bản cuối trong đoạn chat mới...",
                )
                session.start_fresh_chat("NEW_CHAT_3B_FINAL_VERIFY")
                ca, cb, cc, total = _counts()
                final_text = session.send_prompt_and_wait(
                    self._build_final_verify_prompt(
                        ma_id, locked_title, ca, cb, cc, total,
                        stages["A"], stages["B"], stages["C"],
                        step3_context=step3_context,
                    ),
                    step_label="STEP_5_FINAL_VERIFY",
                    timeout_sec=720,
                    progress_cb=lambda st, ch: self._emit(
                        message=f"[{ma_id}] [Xác minh cuối] Đang đọc ({ch:,} ký tự)..."
                    ),
                    should_stop_cb=lambda: self.should_stop,
                )
                verdict = parse_qa_verdict(final_text)
                result["final_verify_ran"] = True

            report_files["final"].write_text(final_text, encoding="utf-8")
            result["verdict"] = verdict
            result["stages"] = stages
            result["report"] = (
                f"==================== ROUND 1/2: LOGIC, CANON & ORTHOGRAPHY ====================\n{r1_out}\n\n"
                f"==================== ROUND 2/2: EMOTIONAL DEPTH, RETENTION & TTS ====================\n{r2_out}\n"
                + (
                    f"\n==================== FINAL INDEPENDENT VERIFY ====================\n{final_text}\n"
                    if result["final_verify_ran"]
                    else ""
                )
            )
        except Exception as e_audit:
            if self.should_stop:
                raise
            result["stages"] = stages
            result["error"] = str(e_audit)
            log_warn(
                "SCRIPT",
                f"[{ma_id}] Vòng kiểm định chưa hoàn tất: {e_audit}",
                project_id=ma_id,
            )
        return result

    def _build_step6_seo_prompt(
        self,
        ma_id: str,
        locked_title: str,
        total_count: int,
        step2_context: str = "",
        script_excerpt: str = "",
    ) -> str:
        ck_s6 = self._get_idea_channel_key(ma_id=ma_id)
        if ck_s6 == "mafia":
            skill_md = self._load_skill_markdown("05_seo_mafia")
            skill_block = (
                f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 05 (MAFIA × MAID SEO, THUMBNAIL & 8-SECOND HOOK V2.0) ==========\n{skill_md}\n======================================================================================================"
                if skill_md
                else ""
            )
            step2_tail = step2_context[-12000:] if step2_context else ""
            ctx_block = (
                f"\n\n========== DỮ LIỆU TIÊU ĐỀ TỪ STEP 1/2 ==========\n{step2_tail}\n================================================="
                if step2_tail
                else ""
            )
            script_block = (
                f"\n\n========== TRÍCH ĐOẠN MỞ ĐẦU & CAO TRÀO KỊCH BẢN ĐÃ KHÓA ==========\n{script_excerpt[:3000]}\n==================================================================="
                if script_excerpt
                else ""
            )
            return f"""CHẠY NGAY STEP 6 (TRÊN ĐOẠN CHAT SEO MỚI HOÀN TOÀN) — SEO YOUTUBE `en-US` & 1 ẢNH THUMBNAIL 16:9 (`THUMBNAIL.png` — KHÔNG DÙNG ẢNH NỀN XANH) (`viet-seo-nguoi-hau` V2.0) CHO MÃ {ma_id}
- FULL_SCRIPT_CHAR_COUNT: {total_count:,} chars (7 PARTS `[PART 1]`..`[PART 7]`)
- {self._seo_release_line(ma_id)}
- CURRENT_FINAL_TITLE (Giữ nguyên 100% verbatim): {locked_title}{ctx_block}{script_block}{skill_block}

⚠️ LỆNH XUẤT BẢN TRÊN ĐOẠN CHAT SEO MỚI (FORCE_PUBLISH_PACK = TRUE):
BẮT BUỘC xuất trực tiếp ra khung chat trọn bộ GÓI ĐĂNG TẢI YOUTUBE MAFIA × MAID US (`en-US`) gồm đầy đủ 6 mục sau (không dùng Code Interpreter):
1. `PRIMARY_LOCKED_TITLE`: Giữ nguyên 100% `CURRENT_FINAL_TITLE` (kèm bản dịch nghĩa tiếng Việt bên dưới).
2. `SUPPORTING_TITLES_EN_US`: Đúng 2 tiêu đề phụ tiếng Anh Mỹ (`<= 100` ký tự) bám sát sự thật trong câu chuyện.
3. `YOUTUBE_DESCRIPTION_EN_US`: Mô tả video tiếng Anh Mỹ chuẩn SEO (3 đoạn văn giàu cảm xúc không tiết lộ kết cục + câu hỏi thảo luận + lời kêu gọi đăng ký kênh).
4. `HASHTAGS_EN_US`: 3–5 hashtags chuẩn (`#MafiaRomance #MafiaStory #EmotionalJustice #MaidAndBoss ...`).
5. `TAGS_CSV_EN_US`: 25–35 từ khóa tiếng Anh Mỹ phân cách bằng dấu phẩy.
6. `THUMBNAIL_PROMPT` (BẮT BUỘC XUẤT THẺ `<THUMBNAIL_PROMPT_1>` ĐỂ VẼ 1 BỨC ẢNH `THUMBNAIL.png` 16:9 DUY NHẤT — KHÔNG TẠO ẢNH NỀN XANH):
   - `<THUMBNAIL_PROMPT_1>`: Prompt tiếng Anh chi tiết để công cụ tạo ảnh (size `1536x1024`, bố cục 16:9 `1920x1080`) vẽ bức ảnh `THUMBNAIL.png` điện ảnh chân thực (Photorealistic American Mafia Boss × Maid/Waitress Emotional Drama):
     + Khung cảnh & Nhân vật: Nữ chính trong trang phục giản dị (maid/waitress/nurse/archivist) ánh mắt kiên cường đứng cạnh hoặc được bảo vệ bởi người đàn ông quyền lực mặc suit tối màu sang trọng (Mafia Boss / CEO), đối diện kẻ phản diện đang bàng hoàng trước bằng chứng sự thật.
     + Chữ trên Thumbnail: Tối đa 3–5 từ tiếng Anh IN HOA ngắn gọn, cực kỳ nổi bật (màu Vàng/Trắng viền Đen đậm) ở góc trái trên.
   - `</THUMBNAIL_PROMPT_1>`

⚠️ CHỈ XUẤT VĂN BẢN GÓI SEO & PROMPT Ở BƯỚC NÀY — TUYỆT ĐỐI KHÔNG gọi công cụ vẽ/tạo ảnh thật hay chạy script Python trong lượt trả lời này (hệ thống sẽ tự động gọi bước vẽ 1 ảnh Thumbnail ngay sau đây)."""

        if ck_s6 == "homeless":
            skill_md = self._load_skill_markdown("05_seo_homeless")
            skill_block = (
                f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 05 (HOMELESS STORY SEO, THUMBNAIL & OMNI TRAILER V2.1 / V3.0) ==========\n{skill_md}\n=============================================================================================================="
                if skill_md
                else ""
            )
            step2_tail = step2_context[-12000:] if step2_context else ""
            ctx_block = (
                f"\n\n========== DỮ LIỆU TIÊU ĐỀ TỪ STEP 1/2 ==========\n{step2_tail}\n================================================="
                if step2_tail
                else ""
            )
            script_block = (
                f"\n\n========== TRÍCH ĐOẠN MỞ ĐẦU & CAO TRÀO KỊCH BẢN ĐÃ KHÓA ==========\n{script_excerpt[:3000]}\n==================================================================="
                if script_excerpt
                else ""
            )
            return f"""CHẠY NGAY STEP 6 (TRÊN ĐOẠN CHAT SEO MỚI HOÀN TOÀN) — SEO YOUTUBE `en-US` & 1 ẢNH THUMBNAIL 16:9 (`THUMBNAIL.png` — KHÔNG DÙNG ẢNH NỀN XANH) (`seo-homeless-story` V2.1 / V3.0) CHO MÃ {ma_id}
- FULL_SCRIPT_CHAR_COUNT: {total_count:,} chars (7 PARTS `[PART 1]`..`[PART 7]`)
- {self._seo_release_line(ma_id)}
- CURRENT_FINAL_TITLE (Giữ nguyên 100% verbatim): {locked_title}{ctx_block}{script_block}{skill_block}

⚠️ LỆNH XUẤT BẢN TRÊN ĐOẠN CHAT SEO MỚI (FORCE_PUBLISH_PACK = TRUE):
BẮT BUỘC xuất trực tiếp ra khung chat trọn bộ GÓI ĐĂNG TẢI YOUTUBE HOMELESS US (`en-US`) gồm đầy đủ 6 mục sau (không dùng Code Interpreter):
1. `PRIMARY_LOCKED_TITLE`: Giữ nguyên 100% `CURRENT_FINAL_TITLE` (kèm bản dịch nghĩa tiếng Việt bên dưới).
2. `SUPPORTING_TITLES_EN_US`: Đúng 2 tiêu đề phụ tiếng Anh Mỹ (`<= 100` ký tự) bám sát sự thật trong câu chuyện.
3. `YOUTUBE_DESCRIPTION_EN_US`: Mô tả video tiếng Anh Mỹ chuẩn SEO (3 đoạn văn giàu cảm xúc không tiết lộ kết cục + câu hỏi thảo luận + lời kêu gọi đăng ký kênh).
4. `HASHTAGS_EN_US`: 3–5 hashtags chuẩn (`#HomelessStory #AbandonedProperty #HiddenLegacy #EmotionalStory ...`).
5. `TAGS_CSV_EN_US`: 25–35 từ khóa tiếng Anh Mỹ phân cách bằng dấu phẩy.
6. `THUMBNAIL_PROMPT` (BẮT BUỘC XUẤT THẺ `<THUMBNAIL_PROMPT_1>` ĐỂ VẼ 1 BỨC ẢNH `THUMBNAIL.png` 16:9 DUY NHẤT — KHÔNG TẠO ẢNH NỀN XANH):
   - `<THUMBNAIL_PROMPT_1>`: Prompt tiếng Anh chi tiết để công cụ tạo ảnh (size `1536x1024`, bố cục 16:9 `1920x1080`) vẽ bức ảnh `THUMBNAIL.png` điện ảnh chân thực (Photorealistic American Homeless & Abandoned Property Drama):
     + Khung cảnh & Nhân vật: Nhân vật người đàn ông/cựu chiến binh vô gia cư khắc khổ, ánh mắt sâu lắng nhưng đĩnh đạc đứng trước căn nhà bỏ hoang / văn phòng quận hoặc cầm vật chứng pháp lý quyết định đối diện với nhân vật phản diện/luật sư đang sững sờ.
     + Chữ trên Thumbnail: Tối đa 3–5 từ tiếng Anh IN HOA ngắn gọn, cực kỳ nổi bật (màu Vàng/Trắng viền Đen đậm) ở góc trái trên.
   - `</THUMBNAIL_PROMPT_1>`

⚠️ CHỈ XUẤT VĂN BẢN GÓI SEO & PROMPT Ở BƯỚC NÀY — TUYỆT ĐỐI KHÔNG gọi công cụ vẽ/tạo ảnh thật hay chạy script Python trong lượt trả lời này (hệ thống sẽ tự động gọi bước vẽ 1 ảnh Thumbnail ngay sau đây)."""

        skill_md = self._load_skill_markdown("05_seo_thumbnail_padre_mx")
        skill_block = (
            f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 05 (PADRE MX SEO & 80/20 + 9:16 GREEN THUMBNAIL PAIR V4.0) ==========\n{skill_md}\n============================================================================================================"
            if skill_md
            else ""
        )
        step2_tail = step2_context[-12000:] if step2_context else ""
        step2_six_lines = self._extract_six_lines_from_single_source(
            step2_context or ""
        )
        locked_6_lines_block = ""
        if len(step2_six_lines) >= 4:
            locked_6_lines_block = (
                "\n- LOCKED_THUMBNAIL_TEXT_STACK (Các dòng chữ Tây Ban Nha in hoa từ STEP 1/2):\n"
                + "\n".join(
                    f"  + L{i + 1}: {step2_six_lines[i]}"
                    for i in range(len(step2_six_lines))
                )
            )
        ctx_block = (
            f"\n\n========== DỮ LIỆU TIÊU ĐỀ & THUMBNAIL TỪ STEP 1/2 ==========\n{step2_tail}\n============================================================="
            if step2_tail
            else ""
        )
        script_block = (
            f"\n\n========== TRÍCH ĐOẠN MỞ ĐẦU & CAO TRÀO KỊCH BẢN ĐÃ KHÓA ==========\n{script_excerpt[:3000]}\n==================================================================="
            if script_excerpt
            else ""
        )
        persona = self._get_unique_random_father_visual_profile(ma_id=ma_id)
        return f"""CHẠY NGAY STEP 6 (TRÊN ĐOẠN CHAT SEO MỚI HOÀN TOÀN) — SEO YOUTUBE `es-MX` & BỘ ĐÔI THUMBNAIL (`THUMBNAIL.png` 80/20 16:9 + `THUMBNAIL-NENXANH.png` 9:16 NỀN XANH) (`padre-mx-seo-packaging` V4.0.0) CHO MÃ {ma_id}
- FULL_SCRIPT_CHAR_COUNT: {total_count:,} chars (7 PARTS `[PART 1]`..`[PART 7]`)
- {self._seo_release_line(ma_id)}
- CURRENT_FINAL_TITLE (Giữ nguyên 100% verbatim): {locked_title}{locked_6_lines_block}{ctx_block}{script_block}{skill_block}

⚠️ LỆNH XUẤT BẢN TRÊN ĐOẠN CHAT SEO MỚI (FORCE_PUBLISH_PACK = TRUE):
BẮT BUỘC xuất trực tiếp ra khung chat trọn bộ GÓI ĐĂNG TẢI YOUTUBE MEXICO (`PMX_SEO_PACK.md`) gồm đầy đủ 7 mục sau (không dùng Code Interpreter):
1. `PRIMARY_LOCKED_TITLE`: Giữ nguyên 100% `CURRENT_FINAL_TITLE` (kèm bản dịch nghĩa tiếng Việt bên dưới).
2. `SECONDARY_TITLES_ES_MX`: Đúng 2 tiêu đề phụ tiếng Tây Ban Nha Mexico (`<= 100` ký tự) cùng câu chuyện.
3. `YOUTUBE_DESCRIPTION_ES_MX`: Mô tả video tiếng Tây Ban Nha Mexico chuẩn SEO (3 đoạn văn cảm xúc không tiết lộ kết cục + câu hỏi thảo luận + lời kêu gọi đăng ký kênh).
4. `HASHTAGS_ES_MX`: 3–5 hashtags chuẩn (`#HistoriasDeReflexion #DramaFamiliarMexico #JusticiaFamiliar ...`).
5. `TAGS_CSV_ES_MX`: 25–35 từ khóa tiếng Tây Ban Nha Mexico phân cách bằng dấu phẩy.
6. `FINAL_THUMBNAIL_6_LINES` (Bố cục chữ 80/20 trên nền trắng bên trái + băng rôn đỏ bên dưới):
   - Xuất chính xác 6 dòng chữ Tây Ban Nha IN HOA ngắn gọn (2–5 từ/dòng) để hiển thị trên vùng 80% bên trái:
     L1: <dòng 1 chữ Tây Ban Nha IN HOA màu ĐEN>
     L2: <dòng 2 chữ Tây Ban Nha IN HOA màu XANH CYAN/TEAL>
     L3: <dòng 3 chữ Tây Ban Nha IN HOA màu ĐEN>
     L4: <dòng 4 chữ Tây Ban Nha IN HOA màu CAM ĐẬM>
     L5: <dòng 5 chữ Tây Ban Nha IN HOA màu ĐEN hoặc XANH CYAN>
     L6: <dòng 6 chữ Tây Ban Nha IN HOA màu VÀNG/CAM nổi bật trên BĂNG RÔN ĐỎ đáy ảnh>
7. `MATCHED_THUMBNAIL_PROMPTS` (BẮT BUỘC XUẤT CẢ 2 THẺ `<THUMBNAIL_PROMPT_1>` VÀ `<THUMBNAIL_GREEN_PROMPT_1>`):
   - `<THUMBNAIL_PROMPT_1>`: Prompt tiếng Anh chi tiết để công cụ tạo ảnh (size `1536x1024`, bố cục 16:9 `1920x1080`) vẽ bức ảnh `THUMBNAIL.png` theo đúng tỷ lệ **80/20**:
     + Bên trái 78–80% khung hình: Nền trắng sáng sạch (`#FFFFFF`), trình bày các dòng chữ Tây Ban Nha IN HOA đậm nét (L1..L5) với màu Đen, Xanh Cyan và Cam; phía dưới bên trái là băng rôn nền Đỏ tươi với dòng chữ L6 màu Vàng/Cam rực rỡ.
     + Bên phải 20–22% khung hình (BẮT BUỘC DÙNG ĐÚNG NGOẠI HÌNH & TRANG PHỤC NGẪU NHIÊN ĐỘC BẢN DƯỚI ĐÂY ĐỂ KHÔNG TRÙNG LẶP VỚI VIDEO KHÁC): {persona["full_en_prompt"]}
   - `</THUMBNAIL_PROMPT_1>`
   - `<THUMBNAIL_GREEN_PROMPT_1>`: Prompt tạo bức ảnh thứ hai `THUMBNAIL-NENXANH.png` khổ dọc 9:16 (`1024x1536` / `1080x1920`) lấy `THUMBNAIL.png` làm ảnh tham chiếu mặt & trang phục của nhân vật bên phải: xóa sạch 100% tất cả chữ, tiêu đề, băng rôn và giấy tờ; vẽ ĐẦY ĐỦ nhân vật người cha Mexico ({persona["short_en_tag"]}) gồm trọn vẹn đầu, tóc, hai tai, cổ và đầy đủ cả hai vai/thân trên đặt chính giữa khung hình dọc 9:16, tách biệt hoàn toàn trên nền xanh lá thuần khiết `#00FF00` (`RGB 0, 255, 0`) không dính bất kỳ phông nền nào ở hốc cổ dưới tai.
   - `</THUMBNAIL_GREEN_PROMPT_1>`

⚠️ CHỈ XUẤT VĂN BẢN GÓI SEO & PROMPT Ở BƯỚC NÀY — TUYỆT ĐỐI KHÔNG tự mở công cụ vẽ/tạo ảnh thật hay chạy `validate_seo_package.py` / `validate_thumbnail_pair.py` trong lượt trả lời SEO này (hệ thống bên ngoài sẽ tự gọi bước vẽ đúng 1 Thumbnail + 1 Ảnh Nền Xanh ngay sau đây)."""

    def _extract_six_lines_from_single_source(self, src: str) -> List[str]:
        """Trích xuất chính xác 6 dòng chữ Thumbnail L1..L6 (hỗ trợ cả tiếng Tây Ban Nha `es-MX` và tiếng Nhật legacy)."""
        if not src:
            return []
        vi_re = re.compile(r"[ăâđêôơưảãạẻẽẹỉĩịỏõọủũụỷỹỵ]", re.IGNORECASE)

        def _clean_thumb_line(raw_s: str) -> str:
            s = re.sub(r"<[^>]+>", "", raw_s or "").strip().strip("`*'\" ")
            s = re.sub(
                r"^[A-Z0-9\s/_\-\(\)\[\]—]+[:：]\s*", "", s, flags=re.IGNORECASE
            ).strip()
            s = re.sub(
                r"\s*[\(（\[][^\)）\]]*(?:White|Yellow|Pink|Magenta|Cyan|Teal|Orange|Black|Red|Banner|Kicker|Trắng|Vàng|Hồng|Xanh|Đen|Đỏ|Cam|Relationship|Situation|Conflict|Escalation|Reversal|Reaction)[^\)）\]]*[\)）\]]\s*",
                "",
                s,
                flags=re.IGNORECASE,
            ).strip()
            s = re.sub(r"\s*\+\s*", " ", s).strip()
            return s

        # Ưu tiên 1: Các dòng L1..L6 trực tiếp
        direct_lines: List[str] = []
        for idx in range(1, 7):
            m = re.search(
                rf"(?:^|\n)\s*(?:\*\*|`|-|\d+\.\s*)*L(?:INE|AYER)?[_\s]*{idx}\b[^\r\n:：]*[:：\-→]\s*([^\r\n|]+)",
                src,
                flags=re.IGNORECASE,
            )
            if m:
                cand = _clean_thumb_line(m.group(1))
                if len(cand) >= 3 and not vi_re.search(cand):
                    direct_lines.append(cand)
        if len(direct_lines) == 6:
            return direct_lines

        # Ưu tiên 2: Bảng Markdown (| L1 ... | <Text> | ... |)
        table_lines: List[str] = []
        for idx in range(1, 7):
            tpat = rf"\|\s*(?:\*\*)?L(?:AYER[_\s]*)?{idx}\b[^|\r\n]*\|\s*([^|\r\n]+)\|"
            for m in re.finditer(tpat, src, flags=re.IGNORECASE):
                cand = _clean_thumb_line(m.group(1))
                if len(cand) >= 2 and not vi_re.search(cand):
                    table_lines.append(cand)
                    break
        if len(table_lines) == 6:
            return table_lines

        return []

    def _synthesize_fallback_six_lines_ja(
        self,
        locked_title: str = "",
        idea: Optional[Dict[str, Any]] = None,
        step2_text: str = "",
        step6_text: str = "",
    ) -> List[str]:
        """
        Tổng hợp tự động 6 dòng chữ Tây Ban Nha IN HOA ngắn gọn chuẩn 80/20 (`L1..L6`) từ tiêu đề khóa (`locked_title`)
        khi STEP 1/2 hoặc STEP 6 bị thiếu danh sách L1..L6.
        """
        raw_title = (
            locked_title
            or (idea or {}).get("locked_title")
            or (idea or {}).get("draft_title_ja")
            or ""
        ).strip()

        # Nếu là tiêu đề tiếng Tây Ban Nha / Latin: tách thành 6 cụm IN HOA mạnh mẽ cho bố cục 80/20
        words = [
            w.strip(".,;:()[]\"'") for w in raw_title.split() if w.strip(".,;:()[]\"'")
        ]
        if words and not any("\u3040" <= ch <= "\u9fff" for ch in raw_title):
            chunks: List[str] = []
            cur: List[str] = []
            for w in words:
                cur.append(w.upper())
                if len(" ".join(cur)) >= 16 or len(cur) >= 4:
                    chunks.append(" ".join(cur))
                    cur = []
            if cur:
                chunks.append(" ".join(cur))
            default_es = [
                "MIS HIJOS ME ECHARON",
                "DE MI PROPIA CASA,",
                "PERO ANTES DE SALIR",
                "EL NOTARIO ABRIÓ",
                "LA CLÁUSULA SECRETA",
                "¡SE QUEDARON SIN NADA!",
            ]
            res_es: List[str] = []
            for i in range(6):
                if i < len(chunks) and chunks[i]:
                    res_es.append(chunks[i][:28])
                else:
                    res_es.append(default_es[i])
            return res_es

        default_hooks = [
            "MIS HIJOS ME ECHARON",
            "DE MI PROPIA CASA,",
            "PERO ANTES DE SALIR",
            "EL NOTARIO ABRIÓ",
            "LA CLÁUSULA SECRETA",
            "¡SE QUEDARON SIN NADA!",
        ]
        return default_hooks

    def _extract_six_lines_from_outputs(
        self,
        step6_text: str,
        step2_text: str,
        locked_title: str = "",
        idea: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        """
        Trích xuất chính xác 6 dòng chữ Thumbnail L1..L6 từ STEP 6 hoặc STEP 1/2.
        """
        lines_s6 = self._extract_six_lines_from_single_source(step6_text or "")
        lines_s2 = self._extract_six_lines_from_single_source(step2_text or "")
        if len(lines_s6) == 6:
            return lines_s6
        if len(lines_s2) == 6:
            return lines_s2
        return self._synthesize_fallback_six_lines_ja(
            locked_title=locked_title,
            idea=idea,
            step2_text=step2_text,
            step6_text=step6_text,
        )

    def _sanitize_raw_thumbnail_prompt(self, raw_p: str) -> str:
        """
        Làm sạch Prompt Thumbnail để công cụ tạo ảnh của ChatGPT (gpt-image-1) LUÔN hiểu là tạo ảnh mới từ đầu
        với kích thước hợp lệ 1536x1024 (loại bỏ hoàn toàn các từ khóa edit/adjust/reduce/instead/reference,
        loại bỏ từ khóa trẻ vị thành niên child/teen/kid để không bao giờ vướng Content Guardrails của OpenAI).
        """
        txt = raw_p or ""
        txt = re.split(
            r"\n\s*(?:CRITICAL\s+RESTRICTIONS|STRICT\s+DESIGN\s+RULES|MANDATORY|FINAL\s+VISUAL\s+TEST|FINAL\s+QUALITY\s+INSPECTION)\s*[:：]?",
            txt,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        txt = re.sub(
            r"\b(?:3840\s*x\s*2160|1920\s*x\s*1080|1536\s*x\s*864|1280\s*x\s*720)\b",
            "1536x1024",
            txt,
            flags=re.IGNORECASE,
        )
        txt = re.sub(r"target\s+1536x1024", "size 1536x1024", txt, flags=re.IGNORECASE)
        txt = re.sub(
            r"\b16\s*:\s*9(?:\s*aspect\s*ratio)?\b",
            "widescreen landscape (1536x1024)",
            txt,
            flags=re.IGNORECASE,
        )
        txt = re.sub(
            r"\b(?:schoolboy|schoolgirl|elementary\s+school\s+student|middle\s+school\s+student|high\s+school\s+student|little\s+boy|little\s+girl|young\s+boy|young\s+girl|teenager|teenagers|teenage|teens|teen|children|child|kids|kid|minor|minors)\b",
            "adult family member (aged 35s)",
            txt,
            flags=re.IGNORECASE,
        )

        forbidden_line_pats = (
            r"reject\s+and\s+regenerate",
            r"final\s+visual\s+test",
            r"final\s+quality\s+inspection",
            r"check\s+the\s+final",
            r"visually\s+count",
            r"count\s+the\s+rendered",
            r"\badjust\b",
            r"\breduce\b",
            r"\bmodify\b",
            r"\breplace\b",
            r"\bedit\b",
            r"\binstead\b",
            r"\breference\b",
            r"\boriginal\s+image\b",
            r"\btarget\s+image\b",
            r"\bexisting\s+image\b",
            r"\bvariation\b",
            r"competitor",
        )
        cleaned_lines: List[str] = []
        for ln in txt.splitlines():
            if any(
                re.search(fp, ln, flags=re.IGNORECASE) for fp in forbidden_line_pats
            ):
                continue
            ln = re.sub(r"\bOverlay\b", "Include", ln)
            ln = re.sub(r"\boverlay\b", "include", ln)
            ln = re.sub(r"\bPreserve\b", "Show", ln)
            ln = re.sub(r"\bpreserve\b", "show", ln)
            ln = re.sub(r"\bpreserving\b", "showing", ln, flags=re.IGNORECASE)
            ln = re.sub(r"\bKeep\s+the\b", "Make the", ln)
            ln = re.sub(r"\bkeep\s+the\b", "make the", ln)
            ln = re.sub(r"\bremain\b", "appear", ln, flags=re.IGNORECASE)
            cleaned_lines.append(ln)
        return "\n".join(cleaned_lines).strip()

    def _extract_three_thumbnail_prompts(
        self,
        step6_text: str,
        step2_text: str,
        locked_title: str,
        idea: Dict[str, Any],
    ) -> List[str]:
        """Bóc tách Prompt tạo Thumbnail từ STEP 6 (`homeless` 16:9 photorealistic không dùng green screen, hoặc `padre_mx` 80/20)."""
        ma_id_str = str((idea or {}).get("ma_id") or "")
        ck_thumb = self._get_idea_channel_key(ma_id=ma_id_str, idea=idea)
        if ck_thumb in ("homeless", "mafia"):
            is_mf = ck_thumb == "mafia"
            prompts_hl: List[str] = []
            for idx in (1, 2, 3):
                m = re.search(
                    rf"<THUMBNAIL_PROMPT_{idx}>([\s\S]*?)</THUMBNAIL_PROMPT_{idx}>",
                    step6_text or "",
                    flags=re.IGNORECASE,
                )
                if m and len(m.group(1).strip()) > 50:
                    prompts_hl.append(
                        self._sanitize_raw_thumbnail_prompt(m.group(1).strip())
                    )
            safe_title_ctx = self._sanitize_raw_thumbnail_prompt(locked_title or "")
            default_proof = (
                "encrypted security footage and syndicate ledger"
                if is_mf
                else "sealed county property deed"
            )
            default_setting = (
                "luxury American mafia estate and penthouse"
                if is_mf
                else "abandoned American house"
            )
            safe_proof = (
                self._sanitize_raw_thumbnail_prompt(
                    str(idea.get("proof_object") or default_proof)
                )
                or default_proof
            )
            safe_setting = (
                self._sanitize_raw_thumbnail_prompt(
                    str(idea.get("boi_canh_su_kien") or default_setting)
                )
                or default_setting
            )
            hl_variants = (
                [
                    f"Photorealistic 16:9 cinematic YouTube thumbnail (size 1536x1024) inside {safe_setting}: a powerful Mafia Boss in a tailored dark suit standing protectively beside a composed maid/waitress holding {safe_proof} while a humiliated socialite looks on in shock. Bold 3-word uppercase yellow/white hook text in the top-left corner.",
                    f"Dramatic 16:9 American Mafia romance & emotional justice YouTube thumbnail (size 1536x1024) in {safe_setting}: an underestimated young woman in a maid uniform calm and dignified as the feared Mafia Boss reveals {safe_proof} to a stunned room. High-contrast bold English hook text in top-left.",
                    f"High-CTR 16:9 photorealistic YouTube thumbnail (size 1536x1024) at {safe_setting}: intense confrontation between a ruthless Mafia Boss defending the quiet maid holding {safe_proof} and an arrogant antagonist frozen in disbelief. Bold uppercase English hook text in top-left.",
                ]
                if is_mf
                else [
                    f"Photorealistic 16:9 cinematic YouTube thumbnail (size 1536x1024) set in front of {safe_setting}: an elderly weathered homeless man in a worn winter coat holding {safe_proof} while a stunned homeowner and county clerk look at the document in shock. Bold 3-word uppercase yellow/white hook text in the top-left corner.",
                    f"Dramatic 16:9 American storytelling YouTube thumbnail (size 1536x1024) inside {safe_setting}: an older homeless veteran opening a dusty steel lockbox revealing {safe_proof}, with an arrogant buyer standing frozen in disbelief in the background. High-contrast bold English hook text in top-left.",
                    f"High-CTR 16:9 photorealistic YouTube thumbnail (size 1536x1024) outside {safe_setting}: close-up emotional confrontation between a dignified elderly homeless man holding {safe_proof} and a shocked family member or attorney. Bold uppercase English hook text in top-left.",
                ]
            )
            while len(prompts_hl) < 3:
                prompts_hl.append(
                    f"Story Context: {safe_title_ctx}\nVisual Scene: {hl_variants[len(prompts_hl)]}"
                )
            story_genre_lbl = (
                "an American Mafia Boss × Maid/Waitress emotional justice story"
                if is_mf
                else "an American Homeless & Abandoned Property emotional story"
            )
            return [
                (
                    f"Call the image generation tool immediately to create a brand-new standalone horizontal 16:9 YouTube thumbnail image (size 1536x1024) for {story_genre_lbl}:\n\n"
                    f"{p}\n\n"
                    "Strict rule: Generate the horizontal 16:9 photorealistic thumbnail image directly right now without asking any questions."
                )
                for p in prompts_hl[:3]
            ]

        six_lines = self._extract_six_lines_from_outputs(
            step6_text,
            step2_text,
            locked_title=locked_title,
            idea=idea,
        )
        six_lines_str = "\n".join(
            [
                f"Line 1 (Bold Black uppercase on White left zone): {six_lines[0]}",
                f"Line 2 (Bold Cyan/Teal uppercase on White left zone): {six_lines[1]}",
                f"Line 3 (Bold Black uppercase on White left zone): {six_lines[2]}",
                f"Line 4 (Bold Deep Orange uppercase on White left zone): {six_lines[3]}",
                f"Line 5 (Bold Black/Cyan uppercase on White left zone): {six_lines[4]}",
                f"Bottom Banner Kicker (Bold Bright Yellow uppercase inside solid Red banner at bottom-left): {six_lines[5]}",
            ]
        )

        ma_id_str = str((idea or {}).get("ma_id") or "")
        p_profiles = [
            self._get_unique_random_father_visual_profile(
                ma_id=ma_id_str, idea=idea, variant_offset=v_i
            )
            for v_i in range(3)
        ]

        prompts: List[str] = []
        for idx in (1, 2, 3):
            m = re.search(
                rf"<THUMBNAIL_PROMPT_{idx}>([\s\S]*?)</THUMBNAIL_PROMPT_{idx}>",
                step6_text or "",
                flags=re.IGNORECASE,
            )
            if m and len(m.group(1).strip()) > 60:
                raw_clean = self._sanitize_raw_thumbnail_prompt(m.group(1).strip())
                # Loại bỏ mô tả áo kẻ caro / ria mép rập khuôn nếu ChatGPT tự viết chung chung
                raw_clean = re.sub(
                    r"\b(?:plaid\s+(?:work\s+)?shirt|checkered\s+shirt|flannel\s+shirt|neatly\s+trimmed\s+mustache)\b",
                    p_profiles[idx - 1]["wardrobe"].replace("wearing ", ""),
                    raw_clean,
                    flags=re.IGNORECASE,
                )
                prompts.append(raw_clean)

        safe_proof = (
            self._sanitize_raw_thumbnail_prompt(
                str(idea.get("proof_object") or "notarized Mexican property deed")
            )
            or "notarized Mexican property deed"
        )
        safe_setting = (
            self._sanitize_raw_thumbnail_prompt(
                str(idea.get("boi_canh_su_kien") or "Mexican family house")
            )
            or "Mexican family house"
        )
        safe_title_ctx = self._sanitize_raw_thumbnail_prompt(locked_title or "")

        variant_angles = [
            f"Right 22% zone features {p_profiles[0]['full_en_prompt']} in a softly blurred Mexican setting ({safe_setting}) with a notarized legal folder ({safe_proof}), while the left 78% is a solid clean white background (#FFFFFF) with bold stacked Spanish headline text and a bottom red kicker banner.",
            f"Right 22% zone shows {p_profiles[1]['full_en_prompt']} standing in front of a softly blurred Mexican home background ({safe_setting}), while the left 78% is a crisp solid white panel (#FFFFFF) with giant uppercase Spanish typography and a solid red bottom banner.",
            f"Right 22% zone depicts {p_profiles[2]['full_en_prompt']} looking toward the camera with quiet authority in ({safe_setting}), while the left 78% is a clean solid white background (#FFFFFF) carrying stacked uppercase Spanish text and a red bottom banner.",
        ]

        while len(prompts) < 3:
            v_idx = len(prompts)
            angle_desc = variant_angles[v_idx]
            prompts.append(
                f"High-CTR Mexican Spanish family drama YouTube thumbnail with a strict 80/20 split layout (horizontal landscape 1536x1024).\n"
                f"Story Context: {safe_title_ctx}\n"
                f"Visual Composition: {angle_desc}"
            )

        final_prompts: List[str] = []
        for idx, p in enumerate(prompts[:3], start=1):
            prof = p_profiles[min(idx - 1, len(p_profiles) - 1)]
            enforced = (
                "Call the image generation tool immediately to create a brand-new standalone horizontal landscape image from scratch (size 1536x1024) composed for a 16:9 YouTube thumbnail frame using the strict PADRE MX 80/20 split layout:\n\n"
                f"{p}\n\n"
                "STRICT 80/20 LAYOUT, SPANISH TYPOGRAPHY & UNIQUE RANDOMIZED CHARACTER SPECIFICATION:\n"
                "- Left 78% of the canvas: Clean solid white background (#FFFFFF) with massive, ultra-bold uppercase sans-serif Spanish lines stacked clearly from top to bottom, plus a solid vivid Red rectangular banner across the bottom of the left zone:\n"
                f"{six_lines_str}\n"
                "- Right 22% of the canvas (MANDATORY UNIQUE CHARACTER & WARDROBE FOR THIS STORY — DO NOT DRAW A GENERIC MUSTACHE + PLAID SHIRT MAN):\n"
                f"  + Distinct Face & Age: {prof['face']}\n"
                f"  + Distinct Hair & Facial Hair: {prof['hair_beard']}\n"
                f"  + Eyewear / Eyes: {prof['eyewear']}\n"
                f"  + Distinct Wardrobe / Outfit: {prof['wardrobe']}\n"
                f"  + Pose & Lighting: {prof['pose']}\n"
                "Strict rule: Generate the image directly right now without asking any questions. Render only the Spanish text phrases themselves (never print 'Line 1..5' or 'Bottom Banner Kicker' labels)."
            )
            final_prompts.append(enforced)
        return final_prompts

    def _create_matched_green_screen_from_thumbnail_bytes(
        self, thumb_1080p_bytes: bytes
    ) -> bytes:
        """
        Chuẩn hóa ảnh nhân vật nền xanh khổ dọc 9:16 (`1080x1920`, nền `#00FF00` thuần khiết, không chữ)
        từ ảnh nền xanh 9:16 do ChatGPT tạo.
        """
        from channels.padre_mx.backend.renderer import (
            compose_chatgpt_9_16_green_portrait_to_plate,
        )

        return compose_chatgpt_9_16_green_portrait_to_plate(
            thumb_1080p_bytes, part_index=1
        )

    def _extract_right_character_reference_b64(
        self, thumb_1080p_bytes: bytes, save_path: Optional[Path] = None
    ) -> str:
        """
        Cắt lấy vùng chân dung nhân vật ông già bên phải (`x` từ 58%..100%) của `THUMBNAIL.png`
        để làm ảnh tham chiếu (Reference Image) gửi lên ChatGPT (tham chiếu chuẩn khuôn mặt và trang phục,
        không dính khối chữ tiêu đề bên trái).
        """
        import base64
        import io

        from PIL import Image

        try:
            im = Image.open(io.BytesIO(thumb_1080p_bytes)).convert("RGB")
            w, h = im.size
            x_start = int(round(w * 0.58)) if w > h else 0
            crop_im = im.crop((x_start, 0, w, h))
            buf = io.BytesIO()
            crop_im.save(buf, format="PNG", optimize=True)
            crop_bytes = buf.getvalue()
            if save_path is not None:
                try:
                    save_path.parent.mkdir(parents=True, exist_ok=True)
                    save_path.write_bytes(crop_bytes)
                except Exception:
                    pass
            return base64.b64encode(crop_bytes).decode("ascii")
        except Exception:
            return base64.b64encode(thumb_1080p_bytes).decode("ascii")

    def _generate_chatgpt_9_16_green_standalone_sync(
        self,
        session: ChatGPTWebSession,
        ma_id: str,
        proj_dir: Path,
        renders_dir: Path,
        idea: Optional[Dict[str, Any]] = None,
        locked_title: str = "",
        open_fresh_tab_first: bool = True,
        max_green_tries: int = 2,
    ) -> Optional[bytes]:
        """
        Tạo ĐỘC LẬP 1 ảnh nhân vật nền xanh khổ dọc 9:16 (`THUMBNAIL-NENXANH.png`, `1080x1920`, nền `#00FF00`)
        trực tiếp từ ngữ cảnh kịch bản mà KHÔNG cần vẽ `THUMBNAIL.png` (dùng cho chế độ `thumb_mode == "green_only"`).
        """
        import base64

        from channels.padre_mx.backend.renderer import (
            _is_green_plate_clean_and_large,
            _write_green_plate_stamp,
            compose_chatgpt_9_16_green_portrait_to_plate,
            ensure_project_script_green_images,
            is_chatgpt_placeholder_image_bytes,
        )

        proj_dir.mkdir(parents=True, exist_ok=True)
        existing_g = proj_dir / "THUMBNAIL-NENXANH.png"
        if _is_green_plate_clean_and_large(existing_g):
            part1_chk = proj_dir / "script_green_images" / "green_part_01.png"
            if not part1_chk.exists():
                try:
                    ensure_project_script_green_images(
                        proj_dir=proj_dir,
                        renders_dir=proj_dir,
                        proj_name=ma_id,
                        force_regenerate=False,
                    )
                except Exception:
                    pass
            return existing_g.read_bytes()
        if renders_dir and Path(renders_dir) != proj_dir:
            alt_g = Path(renders_dir) / "THUMBNAIL-NENXANH.png"
            if _is_green_plate_clean_and_large(alt_g):
                try:
                    shutil.copy2(alt_g, existing_g)
                except Exception:
                    pass
                return alt_g.read_bytes()

        prof = self._get_unique_random_father_visual_profile(
            ma_id=ma_id, idea=idea, force_new_random=False
        )
        story_ctx = (
            locked_title
            or (idea or {}).get("locked_title")
            or (idea or {}).get("draft_title_ja")
            or ma_id
        ).strip()

        green_standalone_prompt = (
            "Call the image generation tool immediately to create a brand-new standalone VERTICAL 9:16 photorealistic portrait image (size 1024x1536, tall 9:16 vertical aspect ratio) of the protagonist for this Mexican family-drama story:\n"
            f"Story context: {story_ctx}\n\n"
            "CHARACTER APPEARANCE SPECIFICATION:\n"
            f"- Face & Age: {prof.get('face', 'a 70-year-old dignified Mexican father')}\n"
            f"- Hair & Facial Hair: {prof.get('hair_beard', 'short silver-white hair, natural weathered expression')}\n"
            f"- Eyewear: {prof.get('eyewear', 'clear eyes showing quiet resilience')}\n"
            f"- Wardrobe / Outfit: {prof.get('wardrobe', 'worn crisp collared button-up shirt over undershirt')}\n"
            f"- Expression & Pose: {prof.get('pose', 'solemn, dignified chest-up portrait facing slightly toward camera')}\n\n"
            "MANDATORY FRAMING & CHROMA-KEY RULES:\n"
            "1. FULL UPPER-BODY 9:16 VERTICAL PORTRAIT: Draw his complete head, hair, both ears, neck, and BOTH FULL SHOULDERS AND CHEST cleanly inside the vertical 9:16 frame (do NOT slice or cut off either shoulder or the top of the head).\n"
            "2. PURE CHROMA-KEY GREEN BACKGROUND (#00FF00): 100% of the background behind and around him MUST be a flat, solid, uniform chroma-key bright green screen (#00FF00, RGB 0, 255, 0) with NO walls, NO room, NO shadows, and NO gradients.\n"
            "3. ZERO TEXT: Do NOT render any text, letters, numbers, banners, logos, or frames anywhere in the image.\n"
            "Strict rule: Generate the vertical 9:16 green-screen portrait right now without asking any questions."
        )

        max_green_tries = max(1, min(3, int(max_green_tries or 2)))
        tried_green_accs: set = {getattr(session, "acc_id", "acc_1")}

        for g_try in range(1, max_green_tries + 1):
            if self.should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")

            acc_lbl = getattr(session, "cfg", {}).get(
                "label", getattr(session, "acc_id", "AI")
            )
            need_new_tab = open_fresh_tab_first or (g_try >= 2)
            if need_new_tab:
                self._emit(
                    message=f"[{ma_id}] 🔄 Mở tab ChatGPT mới (Lượt {g_try}/{max_green_tries}) trên {acc_lbl} để vẽ 1 Ảnh Nền Xanh 9:16 (Chế độ Chỉ Nền Xanh)..."
                )
                session.start_fresh_chat(
                    f"STEP7_GREEN_SOLO_TRY_{g_try}",
                    lock_thinking_medium=True,
                    thinking_effort="fast",
                )

            self._update_idea_record(
                ma_id,
                current_step=f"Đang vẽ 1 Ảnh Nền Xanh 9:16 trên {acc_lbl} (Lượt {g_try}/{max_green_tries})...",
            )
            self._emit(
                current_step="ChatGPT đang vẽ 1 Ảnh Nhân Vật Nền Xanh 9:16 (#00FF00, Chỉ Nền Xanh)...",
                progress=96.0,
                message=f"[{ma_id}] 🟩 [{acc_lbl}] Đang vẽ 1 Ảnh Nền Xanh 9:16 (Bỏ qua THUMBNAIL.png, Lượt {g_try}/{max_green_tries})...",
            )

            green_res = session.generate_image_and_harvest_base64(
                green_standalone_prompt,
                step_label=f"THUMB_SOLO_GREEN_9_16_TRY_{g_try}",
                timeout_sec=260,
                progress_cb=lambda st, sec, gt=g_try, al=acc_lbl: self._emit(
                    message=f"[{ma_id}] 🟩 {al} đang vẽ Ảnh Nền Xanh 9:16 (Lượt {gt}: {sec}s)..."
                ),
                should_stop_cb=lambda: self.should_stop,
                reference_image_b64=None,
            )

            if green_res.get("success") and green_res.get("b64_data"):
                try:
                    raw_green_bytes = base64.b64decode(green_res["b64_data"])
                    is_g_ph, _ = is_chatgpt_placeholder_image_bytes(raw_green_bytes)
                    if len(raw_green_bytes) > 4_000 and not is_g_ph:
                        plate_9_16_bytes = compose_chatgpt_9_16_green_portrait_to_plate(
                            raw_green_bytes, part_index=1
                        )
                        existing_g.write_bytes(plate_9_16_bytes)
                        _write_green_plate_stamp(existing_g)
                        try:
                            ensure_project_script_green_images(
                                proj_dir=proj_dir,
                                renders_dir=proj_dir,
                                proj_name=ma_id,
                                force_regenerate=True,
                            )
                        except Exception:
                            pass
                        log_info(
                            "SCRIPT",
                            f"[{ma_id}] 🟩 [Chế độ Chỉ Nền Xanh] Đã tạo thành công ĐÚNG 1 ảnh THUMBNAIL-NENXANH.png (9:16 ChatGPT) — Không tạo THUMBNAIL.png!",
                            project_id=ma_id,
                        )
                        return plate_9_16_bytes
                except Exception as e_dec:
                    log_warn(
                        "SCRIPT",
                        f"[{ma_id}] ⚠️ Lỗi xử lý ảnh nền xanh 9:16 lượt {g_try}: {e_dec}",
                        project_id=ma_id,
                    )

            err_g = str(green_res.get("error", "ChatGPT chưa trả về ảnh"))
            if g_try < max_green_tries:
                self._emit(
                    message=f"[{ma_id}] ⚠️ Lượt {g_try} ({acc_lbl}) chưa tạo được ảnh nền xanh 9:16 ({err_g}) -> Đổi sang nick khác thử lại..."
                )
                if hasattr(session, "switch_to_another_account"):
                    switched = session.switch_to_another_account(
                        extra_exclude=tried_green_accs
                    )
                    if switched:
                        tried_green_accs.add(session.acc_id)
                        self._emit(
                            message=f"[{ma_id}] 🔄 Đã chuyển sang tài khoản {session.cfg['label']} (Cổng {session.port}) để vẽ Ảnh Nền Xanh 9:16!"
                        )
        return None

    def _generate_chatgpt_9_16_green_from_reference_sync(
        self,
        session: ChatGPTWebSession,
        ma_id: str,
        thumb_1080p_bytes: bytes,
        proj_dir: Path,
        renders_dir: Path,
        idea: Optional[Dict[str, Any]] = None,
        open_fresh_tab_first: bool = False,
        max_green_tries: int = 2,
    ) -> Optional[bytes]:
        """
        BẮT BUỘC tạo ĐÚNG 1 ảnh nhân vật nền xanh khổ dọc 9:16 (`THUMBNAIL-NENXANH.png`, `1080x1920`) bằng ChatGPT:
        - Nếu đã có sẵn `THUMBNAIL-NENXANH.png` hợp lệ trên đĩa -> dùng luôn, tuyệt đối không vẽ lại.
        - Lấy `THUMBNAIL.png` (vùng nhân vật bên phải) làm ảnh tham chiếu (tham chiếu mặt & trang phục).
        - Nếu gặp lỗi kỹ thuật/rate-limit -> thử tối đa `max_green_tries` lần (mặc định 2 lần) rồi dừng ngay.
        """
        import base64

        from channels.padre_mx.backend.renderer import (
            _is_green_plate_clean_and_large,
            _write_green_plate_stamp,
            compose_chatgpt_9_16_green_portrait_to_plate,
            ensure_project_script_green_images,
            is_chatgpt_placeholder_image_bytes,
        )

        is_ref_ph, ref_ph_reason = is_chatgpt_placeholder_image_bytes(thumb_1080p_bytes)
        if is_ref_ph:
            log_warn(
                "SCRIPT",
                f"[{ma_id}] ⛔ Từ chối lấy ảnh THUMBNAIL.png lỗi/placeholder làm tham chiếu ({ref_ph_reason}) -> Dừng vẽ nền xanh!",
                project_id=ma_id,
            )
            return None

        proj_dir.mkdir(parents=True, exist_ok=True)
        existing_g = proj_dir / "THUMBNAIL-NENXANH.png"
        if _is_green_plate_clean_and_large(existing_g):
            return existing_g.read_bytes()
        if renders_dir and Path(renders_dir) != proj_dir:
            alt_g = Path(renders_dir) / "THUMBNAIL-NENXANH.png"
            if _is_green_plate_clean_and_large(alt_g):
                try:
                    shutil.copy2(alt_g, existing_g)
                except Exception:
                    pass
                return alt_g.read_bytes()

        ref_b64 = self._extract_right_character_reference_b64(
            thumb_1080p_bytes, save_path=None
        )

        green_9_16_prompt = (
            "Call the image generation tool immediately to create a brand-new standalone VERTICAL 9:16 portrait image (size 1024x1536, tall 9:16 vertical aspect ratio) using the attached reference image of the older Mexican man:\n"
            "1. REFERENCE FACE & WARDROBE: Strictly match the exact face, age, facial structure, hair, mustache/beard, eyewear (if any), expression, and the EXACT SAME shirt/jacket/outfit of the older Mexican man from the attached reference image.\n"
            "2. FULL UPPER-BODY 9:16 VERTICAL PORTRAIT: Draw his complete head, hair, both ears, neck, and BOTH FULL SHOULDERS AND CHEST centered naturally inside the vertical 9:16 frame (do NOT slice or cut off his left or right shoulder or face).\n"
            "3. PURE CHROMA-KEY GREEN BACKGROUND (#00FF00): 100% of the background behind and around him (including behind his neck and under both ears) MUST be a flat, solid, uniform chroma-key green screen (#00FF00, RGB 0, 255, 0) with NO walls, NO plants, NO courtyard, NO shadows, and NO gradients.\n"
            "4. ZERO TEXT: Do NOT include any text, letters, words, numbers, titles, banners, nameplates, or documents anywhere in the image.\n"
            "Strict rule: Generate the vertical 9:16 green-screen image directly right now without asking any questions."
        )

        max_green_tries = max(1, min(3, int(max_green_tries or 2)))
        tried_green_accs: set = {getattr(session, "acc_id", "acc_1")}

        for g_try in range(1, max_green_tries + 1):
            if self.should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")

            acc_lbl = getattr(session, "cfg", {}).get(
                "label", getattr(session, "acc_id", "AI")
            )
            # Mở tab ChatGPT mới sạch kèm ảnh tham chiếu để không bị nhiễm ngữ cảnh chữ 80/20 từ lượt vẽ Thumbnail
            need_new_tab = open_fresh_tab_first or (g_try >= 2)
            if need_new_tab:
                self._emit(
                    message=f"[{ma_id}] 🔄 Mở tab ChatGPT mới (Lượt {g_try}/{max_green_tries}) trên {acc_lbl} kèm ảnh tham chiếu để vẽ 1 Ảnh Nền Xanh 9:16..."
                )
                session.start_fresh_chat(
                    f"STEP7_GREEN_9_16_TRY_{g_try}",
                    lock_thinking_medium=True,
                    thinking_effort="fast",
                )

            self._update_idea_record(
                ma_id,
                current_step=f"Đang vẽ 1 Ảnh Nền Xanh 9:16 trên {acc_lbl} (Lượt {g_try}/{max_green_tries})...",
            )
            self._emit(
                current_step="ChatGPT đang vẽ 1 Ảnh Nhân Vật Nền Xanh 9:16 (#00FF00, Không Text)...",
                progress=96.5,
                message=f"[{ma_id}] 🟩 [{acc_lbl}] Đang vẽ 1 Ảnh Nhân Vật Nền Xanh Khổ Dọc 9:16 từ ảnh tham chiếu (Lượt {g_try}/{max_green_tries})...",
            )

            green_res = session.generate_image_and_harvest_base64(
                green_9_16_prompt,
                step_label=f"THUMB_2_GREEN_9_16_TRY_{g_try}",
                timeout_sec=240,
                progress_cb=lambda st, sec, gt=g_try, al=acc_lbl: self._emit(
                    message=f"[{ma_id}] 🟩 {al} đang vẽ Ảnh Nền Xanh 9:16 (Lượt {gt}: {sec}s)..."
                ),
                should_stop_cb=lambda: self.should_stop,
                reference_image_b64=ref_b64,
                reference_image_name=f"{ma_id}_character_reference.png",
            )

            if green_res.get("success") and green_res.get("b64_data"):
                try:
                    raw_green_bytes = base64.b64decode(green_res["b64_data"])
                    is_g_ph, g_ph_reason = is_chatgpt_placeholder_image_bytes(raw_green_bytes)
                    if len(raw_green_bytes) > 4_000 and not is_g_ph:
                        plate_9_16_bytes = compose_chatgpt_9_16_green_portrait_to_plate(
                            raw_green_bytes, part_index=1
                        )
                        g_out = proj_dir / "THUMBNAIL-NENXANH.png"
                        g_out.parent.mkdir(parents=True, exist_ok=True)
                        g_out.write_bytes(plate_9_16_bytes)
                        _write_green_plate_stamp(g_out)
                        try:
                            ensure_project_script_green_images(
                                proj_dir=proj_dir,
                                renders_dir=proj_dir,
                                proj_name=ma_id,
                                force_regenerate=True,
                            )
                        except Exception:
                            pass
                        log_info(
                            "SCRIPT",
                            f"[{ma_id}] 🟩 Đã tạo thành công ĐÚNG 1 ảnh THUMBNAIL-NENXANH.png khổ dọc 9:16 (1080x1920) bằng ChatGPT!",
                            project_id=ma_id,
                        )
                        return plate_9_16_bytes
                except Exception as e_dec:
                    log_warn(
                        "SCRIPT",
                        f"[{ma_id}] ⚠️ Lỗi xử lý ảnh nền xanh 9:16 lượt {g_try}: {e_dec}",
                        project_id=ma_id,
                    )

            err_g = str(green_res.get("error", "ChatGPT chưa trả về ảnh"))
            is_rl_g = bool(green_res.get("rate_limited"))
            if g_try < max_green_tries:
                self._emit(
                    message=f"[{ma_id}] ⚠️ Lượt {g_try} ({acc_lbl}) chưa tạo được ảnh nền xanh 9:16 ({err_g}) -> Đổi sang nick khác thử lại..."
                )
                if hasattr(session, "switch_to_another_account"):
                    switched = session.switch_to_another_account(
                        extra_exclude=tried_green_accs
                    )
                    if switched:
                        tried_green_accs.add(session.acc_id)
                        self._emit(
                            message=f"[{ma_id}] 🔄 Đã chuyển sang tài khoản {session.cfg['label']} (Cổng {session.port}) để vẽ Ảnh Nền Xanh 9:16!"
                        )

        return None

    def _validate_thumbnail_pair_bytes(
        self, thumb_bytes: bytes, green_bytes: bytes
    ) -> Dict[str, Any]:
        """
        Kiểm định cặp ảnh `THUMBNAIL.png` (16:9 `1920x1080`) và `THUMBNAIL-NENXANH.png` (khổ dọc 9:16 `1080x1920` do ChatGPT tạo):
        - `THUMBNAIL-NENXANH.png` có khổ dọc 9:16 (`h > w`), nền xanh `#00FF00` tinh khiết và nhân vật đầy đủ 2 vai không chữ.
        """
        try:
            import io

            import numpy as np
            from PIL import Image

            Image.open(io.BytesIO(thumb_bytes)).convert("RGB")
            im_g = Image.open(io.BytesIO(green_bytes)).convert("RGB")
            w, h = im_g.size
            arr_g = np.asarray(im_g, dtype=np.uint8)
            exact_green = (
                (arr_g[:, :, 0] == 0) & (arr_g[:, :, 1] == 255) & (arr_g[:, :, 2] == 0)
            )
            green_ratio = float(np.mean(exact_green))
            char_ratio = 1.0 - green_ratio
            passed = (h > w) and (green_ratio >= 0.12) and (char_ratio >= 0.22)
            return {
                "passed": passed,
                "size": f"{w}x{h}",
                "left_exact_key_ratio": round(green_ratio, 4),
                "right_character_ratio": round(char_ratio, 4),
            }
        except Exception as e:
            return {"passed": False, "reason": str(e)}

    def _normalize_thumbnail_to_16_9_1080p(self, img_bytes: bytes) -> bytes:
        """
        Chuyển đổi ảnh Thumbnail từ kích thước thô của gpt-image-1 (1536x1024 = 3:2) về đúng chuẩn YouTube Full HD 16:9 (1920x1080).
        Tự động phát hiện biên trên/dưới của khối chữ và băng rôn ở nửa trái để cắt thông minh sang 16:9 mà không cắt phạm vào chữ.
        """
        try:
            import io

            import numpy as np
            from PIL import Image

            im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
            w, h = im.size
            if (w, h) == (1920, 1080):
                return img_bytes

            target_h = int(round(w * 9.0 / 16.0))
            if h > target_h:
                arr = np.asarray(im, dtype=np.uint8)
                x1, x2 = int(w * 0.04), int(w * 0.68)
                text_zone = arr[:, x1:x2, :]
                # Phát hiện vùng có chữ/băng rôn (khác biệt so với nền đồng nhất)
                row_std = np.mean(np.std(text_zone.astype(np.float32), axis=1), axis=1)
                active_rows = np.where(row_std > 18.0)[0]

                total_crop = h - target_h
                if len(active_rows) >= 2:
                    y_min = int(active_rows[0])
                    y_max = int(active_rows[-1])
                    safe_top = max(0, y_min - 20)
                    safe_bottom = max(0, (h - 1 - y_max) - 20)
                    avail_crop = safe_top + safe_bottom
                    if avail_crop >= total_crop and avail_crop > 0:
                        top_crop = int(round(total_crop * (safe_top / avail_crop)))
                        top_crop = min(safe_top, max(0, top_crop))
                        bottom_crop = min(safe_bottom, total_crop - top_crop)
                        im = im.crop((0, top_crop, w, h - bottom_crop))
                    elif avail_crop > 0:
                        im = im.crop((0, safe_top, w, h - safe_bottom))
                else:
                    top_crop = total_crop // 2
                    im = im.crop((0, top_crop, w, top_crop + target_h))

            im_1080p = im.resize((1920, 1080), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            im_1080p.save(out_buf, format="PNG", optimize=True)
            return out_buf.getvalue()
        except Exception:
            return img_bytes

    def _is_image_distinct_from_existing(
        self, new_img_bytes: bytes, existing_files: List[Path]
    ) -> bool:
        """Kiểm tra ảnh Thumbnail mới có thực sự khác biệt so với các ảnh Thumbnail đã lưu trước đó hay không."""
        import hashlib

        new_sha = hashlib.sha256(new_img_bytes).hexdigest()
        for ef in existing_files:
            if not ef.exists():
                continue
            old_bytes = ef.read_bytes()
            if hashlib.sha256(old_bytes).hexdigest() == new_sha:
                return False
            try:
                import io

                import numpy as np
                from PIL import Image

                im1 = (
                    Image.open(io.BytesIO(new_img_bytes))
                    .convert("RGB")
                    .resize((64, 64))
                )
                im2 = Image.open(io.BytesIO(old_bytes)).convert("RGB").resize((64, 64))
                arr1 = np.asarray(im1, dtype=np.float32) / 255.0
                arr2 = np.asarray(im2, dtype=np.float32) / 255.0
                diff = float(np.mean(np.abs(arr1 - arr2)))
                if diff < 0.035:
                    return False
            except Exception:
                pass
        return True

    def generate_and_verify_three_thumbnails_sync(
        self,
        session: ChatGPTWebSession,
        ma_id: str,
        locked_title: str,
        step2_out: str,
        step6_out: str,
        idea: Dict[str, Any],
        proj_dir: Path,
        renders_dir: Path,
        reuse_current_chat: bool = False,
        max_attempts: int = 2,
        thumb_mode: Optional[str] = None,
    ) -> List[str]:
        """
        BƯỚC MỚI (STEP 7 — CHUẨN HÓA 1 THUMBNAIL + 1 NỀN XANH CHO MỖI KỊCH BẢN):
        1. Nếu là `padre_mx`: Tạo ĐÚNG 1 ảnh Thumbnail chính `THUMBNAIL.png` (16:9 `1920x1080` bố cục 80/20)
           và ĐÚNG 1 ảnh nhân vật nền xanh `THUMBNAIL-NENXANH.png` (9:16 `1080x1920` nền `#00FF00` không chữ).
        2. Nếu là `homeless` hoặc `mafia`: Tạo ĐÚNG 1 ảnh `THUMBNAIL.png` (16:9 `1920x1080`) duy nhất,
           tuyệt đối KHÔNG tạo ảnh nền xanh.
        3. Khi đã thu hoạch được ảnh hợp lệ -> LƯU NGAY và thoát vòng lặp ngay lập tức, chỉ thử lại
           tối đa `max_attempts` lượt khi không nhận được ảnh từ ChatGPT (lỗi kỹ thuật / rate-limit).
        """
        import base64

        with self._get_project_thumb_lock(ma_id):
            proj_dir.mkdir(parents=True, exist_ok=True)
            prompts_list = self._extract_three_thumbnail_prompts(
                step6_out, step2_out, locked_title, idea
            )
            saved_paths: List[Path] = []

            from channels.padre_mx.backend.renderer import is_valid_generated_thumbnail_file

            target_file = proj_dir / "THUMBNAIL.png"
            green_file = proj_dir / "THUMBNAIL-NENXANH.png"
            if (
                not is_valid_generated_thumbnail_file(target_file)
                and renders_dir
                and Path(renders_dir) != proj_dir
                and is_valid_generated_thumbnail_file(Path(renders_dir) / "THUMBNAIL.png")
            ):
                try:
                    shutil.copy2(Path(renders_dir) / "THUMBNAIL.png", target_file)
                except Exception:
                    pass

            is_homeless_proj = self._get_idea_channel_key(ma_id=ma_id, idea=idea) in (
                "homeless",
                "mafia",
            )
            eff_thumb_mode = (
                "both"
                if is_homeless_proj
                else self._get_idea_thumb_mode(
                    ma_id=ma_id, idea=idea, thumb_mode=thumb_mode
                )
            )
            if not is_homeless_proj and eff_thumb_mode == "green_only":
                from channels.padre_mx.backend.renderer import (
                    _is_green_plate_clean_and_large,
                    ensure_project_script_green_images,
                )

                g_solo_bytes = self._generate_chatgpt_9_16_green_standalone_sync(
                    session=session,
                    ma_id=ma_id,
                    proj_dir=proj_dir,
                    renders_dir=renders_dir,
                    idea=idea,
                    locked_title=locked_title,
                    open_fresh_tab_first=not reuse_current_chat,
                    max_green_tries=max_attempts,
                )
                if _is_green_plate_clean_and_large(green_file) or g_solo_bytes:
                    part1_solo = proj_dir / "script_green_images" / "green_part_01.png"
                    if not part1_solo.exists():
                        try:
                            ensure_project_script_green_images(
                                proj_dir=proj_dir,
                                renders_dir=proj_dir,
                                proj_name=ma_id,
                                force_regenerate=False,
                            )
                        except Exception:
                            pass
                    self._update_idea_record(
                        ma_id,
                        has_thumbnail=True,
                        thumb_mode="green_only",
                        thumbnail_path=str(green_file),
                    )
                    self._thumb_session_attempted_ids.add(ma_id)
                    return [str(green_file)]
                self._update_idea_record(
                    ma_id,
                    has_thumbnail=False,
                    thumb_mode="green_only",
                )
                return []

            def _save_matched_pair(
                thumb_1080p_bytes: bytes,
                chatgpt_green_9_16_bytes: Optional[bytes] = None,
                green_already_attempted: bool = False,
            ) -> List[Path]:
                target_file.write_bytes(thumb_1080p_bytes)
                if renders_dir and Path(renders_dir) != proj_dir:
                    try:
                        Path(renders_dir).mkdir(parents=True, exist_ok=True)
                        shutil.copy2(target_file, Path(renders_dir) / "THUMBNAIL.png")
                    except Exception:
                        pass
                out_list = [target_file]
                if is_homeless_proj:
                    log_info(
                        "SCRIPT",
                        f"[{ma_id}] 🖼️ [{self._get_idea_channel_key(ma_id=ma_id, idea=idea).upper()} KEY] Đã lưu ĐÚNG 1 ảnh THUMBNAIL.png (16:9 1920x1080) — Không tạo ảnh nền xanh!",
                        project_id=ma_id,
                    )
                    return out_list
                try:
                    from channels.padre_mx.backend.renderer import (
                        _is_green_plate_clean_and_large,
                        _write_green_plate_stamp,
                        compose_chatgpt_9_16_green_portrait_to_plate,
                        ensure_project_script_green_images,
                    )

                    # Nếu _generate_chatgpt_9_16_green_from_reference_sync đã ghi sẵn file chuẩn + part 1..7 thì dùng ngay, không xử lý lại
                    if _is_green_plate_clean_and_large(green_file):
                        part1_p = proj_dir / "script_green_images" / "green_part_01.png"
                        if not part1_p.exists():
                            try:
                                ensure_project_script_green_images(
                                    proj_dir=proj_dir,
                                    renders_dir=proj_dir,
                                    proj_name=ma_id,
                                    force_regenerate=False,
                                )
                            except Exception:
                                pass
                        out_list.append(green_file)
                        return out_list

                    green_bytes = None
                    if (
                        chatgpt_green_9_16_bytes
                        and len(chatgpt_green_9_16_bytes) > 4_000
                    ):
                        green_bytes = compose_chatgpt_9_16_green_portrait_to_plate(
                            chatgpt_green_9_16_bytes, part_index=1
                        )
                    elif not green_already_attempted:
                        green_bytes = (
                            self._generate_chatgpt_9_16_green_from_reference_sync(
                                session=session,
                                ma_id=ma_id,
                                thumb_1080p_bytes=thumb_1080p_bytes,
                                proj_dir=proj_dir,
                                renders_dir=proj_dir,
                                idea=idea,
                                open_fresh_tab_first=True,
                            )
                        )

                    if green_bytes and len(green_bytes) > 4_000:
                        val_pair = self._validate_thumbnail_pair_bytes(
                            thumb_1080p_bytes, green_bytes
                        )
                        if not green_file.exists():
                            green_file.write_bytes(green_bytes)
                            _write_green_plate_stamp(green_file)
                        if green_file.exists():
                            try:
                                part1_p = (
                                    proj_dir
                                    / "script_green_images"
                                    / "green_part_01.png"
                                )
                                if not part1_p.exists():
                                    ensure_project_script_green_images(
                                        proj_dir=proj_dir,
                                        renders_dir=proj_dir,
                                        proj_name=ma_id,
                                        force_regenerate=False,
                                    )
                            except Exception:
                                pass
                            out_list.append(green_file)
                            log_info(
                                "SCRIPT",
                                f"[{ma_id}] 🟩 Đã lưu cặp 1 ảnh THUMBNAIL.png (16:9) + 1 ảnh THUMBNAIL-NENXANH.png (9:16 ChatGPT) "
                                f"(size={val_pair.get('size')}, green_key={val_pair.get('left_exact_key_ratio')}, char={val_pair.get('right_character_ratio')})",
                                project_id=ma_id,
                            )
                except Exception as e_gr:
                    log_warn(
                        "SCRIPT",
                        f"[{ma_id}] ⚠️ Lỗi tạo THUMBNAIL-NENXANH.png 9:16 bằng ChatGPT: {e_gr}",
                        project_id=ma_id,
                    )
                return out_list

            if is_valid_generated_thumbnail_file(target_file):
                saved_paths = _save_matched_pair(
                    target_file.read_bytes(), green_already_attempted=False
                )
                has_req_thumbs = is_homeless_proj or len(saved_paths) > 1
                self._update_idea_record(ma_id, has_thumbnail=has_req_thumbs)
                if has_req_thumbs:
                    self._thumb_session_attempted_ids.add(ma_id)
                self._emit(
                    message=f"[{ma_id}] ♻️ Đã có sẵn {target_file.name} -> giữ nguyên không vẽ thừa ({len(saved_paths)} ảnh)!"
                )
                return [str(p) for p in saved_paths]

            max_attempts = max(1, min(3, int(max_attempts or 2)))
            tried_thumb_accs: set = {getattr(session, "acc_id", "acc_1")}

            for attempt in range(1, max_attempts + 1):
                if self.should_stop:
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng.")

                acc_lbl = getattr(session, "cfg", {}).get(
                    "label", getattr(session, "acc_id", "AI")
                )
                step_desc = (
                    "1 Ảnh Thumbnail 16:9"
                    if is_homeless_proj
                    else "1 Thumbnail 80/20 + 1 Ảnh Nền Xanh 9:16"
                )
                self._update_idea_record(
                    ma_id,
                    current_step=f"New Chat #4 (Vẽ Thumbnail): Đang tạo {step_desc} trên {acc_lbl} (Lượt {attempt}/{max_attempts})...",
                )
                self._emit(
                    current_step=f"New Chat #4 — Vẽ {step_desc}",
                    progress=94.0,
                    message=f"[{ma_id}] 🎨 [New Chat #4] Đang vẽ {step_desc} trên {acc_lbl} (Lượt {attempt}/{max_attempts})...",
                )

                # Lượt 1: Nếu đang đứng sẵn ở New Chat #4 thì vẽ trực tiếp; lượt 2 mới mở chat sạch (Fast mode cho tạo ảnh)
                if not (attempt == 1 and reuse_current_chat):
                    session.start_fresh_chat(
                        f"STEP7_THUMB_1_TRY_{attempt}",
                        lock_thinking_medium=True,
                        thinking_effort="fast",
                    )

                prompt_to_send = prompts_list[min(attempt - 1, len(prompts_list) - 1)]
                if attempt > 1 and not is_homeless_proj:
                    prompt_to_send += (
                        "\n\nLAYOUT REQUIREMENT:\n"
                        "- Draw a completely new standalone 1536x1024 image from scratch.\n"
                        "- Left 78% solid white background (#FFFFFF) with bold uppercase Spanish text and a bottom red banner; right 22% realistic photographic portrait of the elderly Mexican father."
                    )

                img_res = session.generate_image_and_harvest_base64(
                    prompt_to_send,
                    step_label=f"THUMB_1_TRY_{attempt}",
                    timeout_sec=260,
                    progress_cb=lambda st, sec, at=attempt, al=acc_lbl: self._emit(
                        message=f"[{ma_id}] 🎨 {al} đang vẽ Thumbnail (Lượt {at}: {sec}s)..."
                    ),
                    should_stop_cb=lambda: self.should_stop,
                )

                if not img_res.get("success") or not img_res.get("b64_data"):
                    err_txt = str(img_res.get("error", "retry"))
                    is_rl = bool(img_res.get("rate_limited"))
                    if attempt < max_attempts:
                        self._emit(
                            message=f"[{ma_id}] ⚠️ Lượt {attempt} ({acc_lbl}): Chưa thu được ảnh Thumbnail ({err_txt}) -> {'Tài khoản bị Limit 30p, đang đổi sang nick khác...' if is_rl else 'Đang đổi nick / tạo lại...'}"
                        )
                        if isinstance(session, ChatGPTWebSession) and hasattr(
                            session, "switch_to_another_account"
                        ):
                            if not is_rl and attempt >= 2:
                                mark_account_rate_limited(
                                    session.acc_id,
                                    reason=f"Lỗi tạo Thumbnail liên tiếp ({err_txt})",
                                    cooldown_sec=ACCOUNT_LIMIT_COOLDOWN_SEC,
                                )
                            switched = session.switch_to_another_account(
                                extra_exclude=tried_thumb_accs
                            )
                            if switched:
                                tried_thumb_accs.add(session.acc_id)
                                self._emit(
                                    message=f"[{ma_id}] 🔄 Đã chuyển sang tài khoản {session.cfg['label']} (Cổng {session.port}) để tạo lại Thumbnail!"
                                )
                    continue

                try:
                    from channels.padre_mx.backend.renderer import is_chatgpt_placeholder_image_bytes

                    raw_img_bytes = base64.b64decode(img_res["b64_data"])
                    is_t_ph, t_ph_reason = is_chatgpt_placeholder_image_bytes(raw_img_bytes)
                    if is_t_ph:
                        log_warn(
                            "SCRIPT",
                            f"[{ma_id}] ⚠️ Ảnh Thumbnail lượt {attempt} bị nhận diện là ảnh placeholder/lỗi ({t_ph_reason}) -> Thử lại!",
                            project_id=ma_id,
                        )
                        continue
                    img_bytes = self._normalize_thumbnail_to_16_9_1080p(raw_img_bytes)
                except Exception:
                    continue

                if len(img_bytes) < 4_000:
                    continue

                # Đã có ảnh Thumbnail hợp lệ -> Lưu NGAY 1 ảnh THUMBNAIL.png, tuyệt đối KHÔNG chấm QA lặp để vẽ lại nhiều lần!
                if is_homeless_proj:
                    saved_paths = _save_matched_pair(
                        img_bytes,
                        chatgpt_green_9_16_bytes=None,
                        green_already_attempted=True,
                    )
                    self._update_idea_record(ma_id, has_thumbnail=True)
                    self._emit(
                        message=f"[{ma_id}] ✅ Đã tạo & lưu ĐÚNG 1 ảnh THUMBNAIL.png (16:9 — Không dùng ảnh nền xanh) vào {proj_dir}!"
                    )
                    break

                # Key `padre_mx`: Mở 1 tab mới sạch vẽ ĐÚNG 1 ảnh THUMBNAIL-NENXANH.png khổ dọc 9:16 từ ảnh tham chiếu
                chatgpt_green_9_16 = (
                    self._generate_chatgpt_9_16_green_from_reference_sync(
                        session=session,
                        ma_id=ma_id,
                        thumb_1080p_bytes=img_bytes,
                        proj_dir=proj_dir,
                        renders_dir=renders_dir,
                        idea=idea,
                        open_fresh_tab_first=True,
                    )
                )
                saved_paths = _save_matched_pair(
                    img_bytes,
                    chatgpt_green_9_16_bytes=chatgpt_green_9_16,
                    green_already_attempted=True,
                )
                has_pair_ok = len(saved_paths) > 1
                self._update_idea_record(ma_id, has_thumbnail=has_pair_ok)
                if has_pair_ok:
                    self._thumb_session_attempted_ids.add(ma_id)
                self._emit(
                    message=f"[{ma_id}] ✅ Đã hoàn tất cặp 1 ảnh THUMBNAIL.png + {1 if len(saved_paths) > 1 else 0} ảnh THUMBNAIL-NENXANH.png -> Lưu vào {proj_dir}!"
                )
                break

            return [str(p) for p in saved_paths]

    def ensure_project_thumbnail_with_failover_sync(
        self,
        ma_id: str,
        preferred_acc_id: Optional[str] = None,
        exclude_accs: Optional[set] = None,
        max_failover_rounds: int = 2,
        thumb_mode: Optional[str] = None,
        ai_provider: Optional[str] = None,
    ) -> List[str]:
        """
        Đảm bảo dự án `ma_id` có đủ ảnh Thumbnail theo chế độ đã chọn (hỗ trợ đa-provider Gemini Web & ChatGPT Web):
        - `padre_mx` + `both`: ĐÚNG 1 `THUMBNAIL.png` (16:9) + ĐÚNG 1 `THUMBNAIL-NENXANH.png` (9:16).
        - `padre_mx` + `green_only`: Chỉ tạo ĐÚNG 1 `THUMBNAIL-NENXANH.png` (9:16) để gắn vào video, KHÔNG vẽ `THUMBNAIL.png`.
        - `homeless` / `mafia`: Chỉ tạo ĐÚNG 1 `THUMBNAIL.png` (16:9).
        - Khi chọn `gemini_web`: ưu tiên Gemini Web trước; nếu Gemini từ chối/lỗi mới tự động dự phòng sang ChatGPT Web (nếu có nick ChatGPT đã đăng nhập).
        """
        from channels.padre_mx.backend.renderer import (
            _is_green_plate_clean_and_large,
            is_valid_generated_thumbnail_file,
        )

        with self._get_project_thumb_lock(ma_id):
            proj_dir = self.projects_dir / ma_id
            proj_dir.mkdir(parents=True, exist_ok=True)
            renders_dir = proj_dir / "renders"
            saved_idea_raw = self._find_saved_idea_raw(ma_id) or {}
            eff_ai_provider = normalize_ai_provider(
                ai_provider
                or (
                    _infer_provider_from_acc_id(preferred_acc_id)
                    if preferred_acc_id
                    else saved_idea_raw.get("ai_provider")
                )
            )
            provider_order = get_image_provider_fallback_order(eff_ai_provider)
            is_homeless_proj = self._get_idea_channel_key(ma_id=ma_id) in (
                "homeless",
                "mafia",
            )
            eff_thumb_mode = (
                "both"
                if is_homeless_proj
                else self._get_idea_thumb_mode(ma_id=ma_id, thumb_mode=thumb_mode)
            )
            is_green_only_proj = (not is_homeless_proj) and (eff_thumb_mode == "green_only")

            target_thumb = proj_dir / "THUMBNAIL.png"
            if not is_valid_generated_thumbnail_file(target_thumb):
                for th_cand in (
                    proj_dir / f"{ma_id}_THUMBNAIL.png",
                    proj_dir / f"{ma_id}_THUMBNAIL_1.png",
                    renders_dir / "THUMBNAIL.png",
                    renders_dir / f"{ma_id}_THUMBNAIL_1.png",
                ):
                    if is_valid_generated_thumbnail_file(th_cand):
                        shutil.copy2(th_cand, target_thumb)
                        break
            target_green = proj_dir / "THUMBNAIL-NENXANH.png"
            if (
                not _is_green_plate_clean_and_large(target_green)
                and _is_green_plate_clean_and_large(renders_dir / "THUMBNAIL-NENXANH.png")
            ):
                try:
                    shutil.copy2(renders_dir / "THUMBNAIL-NENXANH.png", target_green)
                except Exception:
                    pass

            def _current_thumb_result() -> List[str]:
                if is_green_only_proj:
                    return (
                        [str(target_green)]
                        if _is_green_plate_clean_and_large(target_green)
                        else []
                    )
                if not is_valid_generated_thumbnail_file(target_thumb):
                    return []
                if not is_homeless_proj and _is_green_plate_clean_and_large(target_green):
                    return [str(target_thumb), str(target_green)]
                return [str(target_thumb)]

            if is_green_only_proj and _is_green_plate_clean_and_large(target_green):
                self._update_idea_record(
                    ma_id,
                    has_thumbnail=True,
                    thumb_mode="green_only",
                    thumbnail_path=str(target_green),
                )
                return [str(target_green)]

            if not is_green_only_proj and is_valid_generated_thumbnail_file(target_thumb):
                if is_homeless_proj:
                    self._update_idea_record(ma_id, has_thumbnail=True)
                    return [str(target_thumb)]
                if not _is_green_plate_clean_and_large(target_green):
                    for prov_gr in provider_order:
                        if self.should_stop or _is_green_plate_clean_and_large(target_green):
                            break
                        logged_gr, _ = get_provider_logged_accounts(prov_gr, force_refresh=False)
                        if not logged_gr:
                            continue
                        use_acc_gr = (
                            None
                            if (
                                preferred_acc_id
                                and preferred_acc_id in (exclude_accs or set())
                            )
                            else preferred_acc_id
                        )
                        session_gr = None
                        try:
                            session_gr = create_web_ai_session(
                                prov_gr,
                                project_id=f"{ma_id}_GREEN_9_16",
                                acc_id=use_acc_gr,
                                exclude_accs=exclude_accs,
                                prefer_plus=True,
                            )
                            self._generate_chatgpt_9_16_green_from_reference_sync(
                                session=session_gr,
                                ma_id=ma_id,
                                thumb_1080p_bytes=target_thumb.read_bytes(),
                                proj_dir=proj_dir,
                                renders_dir=proj_dir,
                                open_fresh_tab_first=True,
                                max_green_tries=2,
                            )
                        except Exception as e_gr_failover:
                            log_warn(
                                "SCRIPT",
                                f"[{ma_id}] ⚠️ Lỗi gọi {prov_gr} tạo THUMBNAIL-NENXANH.png 9:16: {e_gr_failover}",
                                project_id=ma_id,
                            )
                        finally:
                            if session_gr is not None:
                                try:
                                    session_gr.close_session_tab(keep_open=False)
                                except Exception:
                                    pass
                has_green_ok = _is_green_plate_clean_and_large(target_green)
                self._update_idea_record(ma_id, has_thumbnail=has_green_ok)
                return _current_thumb_result()

            # Chuẩn bị dữ liệu Idea + Step 2 + Step 6 để tạo Thumbnail
            ideas = self.load_saved_ideas()
            idea = next((it for it in ideas if it.get("ma_id") == ma_id), None) or {
                "ma_id": ma_id
            }
            step2_file = proj_dir / "step2_title_thumbnail.txt"
            step2_out = (
                step2_file.read_text(encoding="utf-8", errors="ignore")
                if step2_file.exists()
                else ""
            )
            locked_title = idea.get("locked_title") or extract_locked_title_from_step2(
                step2_out, fallback_title=idea.get("draft_title_ja", ma_id)
            )
            _, _, sc_chars = self.has_valid_script_on_disk(ma_id)
            step6_file = proj_dir / "seo_publish_pack.txt"
            if step6_file.exists() and step6_file.stat().st_size > 200:
                step6_out = step6_file.read_text(encoding="utf-8", errors="ignore")
            else:
                step6_out = self._build_fallback_seo_pack(
                    ma_id, locked_title, sc_chars or 45000, idea, step2_out
                )
                step6_file.write_text(step6_out, encoding="utf-8")

            for prov_idx, prov_now in enumerate(provider_order):
                if self.should_stop:
                    break
                logged_prov, _ = get_provider_logged_accounts(prov_now, force_refresh=False)
                if not logged_prov:
                    continue
                if prov_idx > 0:
                    log_warn(
                        "SCRIPT",
                        f"[{ma_id}] 🔄 Hãng chính chưa vẽ được ảnh -> Chuyển dự phòng sang {prov_now.upper()} ({len(logged_prov)} nick đã đăng nhập)!",
                        project_id=ma_id,
                    )

                pool_accs = get_provider_accounts_list(prov_now)
                tried_accs: set = {a for a in (exclude_accs or set()) if a in pool_accs}
                unlogged_accs: set = set()
                max_rounds = max(
                    1, min(int(max_failover_rounds or 2), max(1, len(logged_prov)))
                )

                for round_idx in range(max_rounds):
                    if self.should_stop:
                        break
                    if is_green_only_proj and _is_green_plate_clean_and_large(target_green):
                        self._update_idea_record(
                            ma_id,
                            has_thumbnail=True,
                            thumb_mode="green_only",
                            thumbnail_path=str(target_green),
                        )
                        return [str(target_green)]
                    if not is_green_only_proj and is_valid_generated_thumbnail_file(target_thumb):
                        self._update_idea_record(
                            ma_id,
                            has_thumbnail=(
                                is_homeless_proj
                                or _is_green_plate_clean_and_large(target_green)
                            ),
                        )
                        return _current_thumb_result()

                    use_exclude = (
                        (tried_accs | unlogged_accs)
                        if len(tried_accs | unlogged_accs) < len(pool_accs)
                        else set(unlogged_accs)
                    )
                    sess = None
                    try:
                        sess = create_web_ai_session(
                            prov_now,
                            project_id=f"{ma_id}_THUMB",
                            acc_id=preferred_acc_id
                            if (prov_idx == 0 and round_idx == 0 and preferred_acc_id not in use_exclude)
                            else None,
                            exclude_accs=use_exclude,
                            prefer_plus=True,
                        )
                        tried_accs.add(sess.acc_id)
                        self._emit(
                            current_ma_id=ma_id,
                            current_step=f"🎨 Đang tạo Thumbnail trên {sess.cfg['label']}",
                            progress=93.0,
                            message=f"[{ma_id}] 🎨 Kiểm tra thiếu Thumbnail -> Đang mở {sess.cfg['label']} (Cổng {sess.port}) để tạo ảnh...",
                        )
                        if not sess.open_session_tab():
                            mark_provider_account_rate_limited(
                                prov_now,
                                sess.acc_id,
                                reason="Không mở được tab Chrome tạo Thumbnail",
                                cooldown_sec=300,
                            )
                            continue
                        res_paths = self.generate_and_verify_three_thumbnails_sync(
                            session=sess,
                            ma_id=ma_id,
                            locked_title=locked_title,
                            step2_out=step2_out,
                            step6_out=step6_out,
                            idea=idea,
                            proj_dir=proj_dir,
                            renders_dir=renders_dir,
                            max_attempts=1 if round_idx > 0 else 2,
                            thumb_mode=eff_thumb_mode,
                        )
                        if is_green_only_proj and res_paths and _is_green_plate_clean_and_large(target_green):
                            self._update_idea_record(
                                ma_id,
                                has_thumbnail=True,
                                thumb_mode="green_only",
                                thumbnail_path=str(target_green),
                            )
                            log_info(
                                "SCRIPT",
                                f"[{ma_id}] 🟩 Đã tạo thành công THUMBNAIL-NENXANH.png (Chỉ Nền Xanh) trên {sess.cfg['label']}",
                                project_id=ma_id,
                            )
                            self._thumb_session_attempted_ids.add(ma_id)
                            return [str(target_green)]
                        if (
                            not is_green_only_proj
                            and res_paths
                            and target_thumb.exists()
                            and target_thumb.stat().st_size > 4_000
                        ):
                            self._update_idea_record(ma_id, has_thumbnail=True)
                            log_info(
                                "SCRIPT",
                                f"[{ma_id}] ✅ Đã tạo thành công Thumbnail trên {sess.cfg['label']}: {target_thumb.name}",
                                project_id=ma_id,
                            )
                            self._thumb_session_attempted_ids.add(ma_id)
                            return _current_thumb_result()
                    except (AccountNotLoggedInError, GeminiAccountNotLoggedInError) as e_no_auth:
                        if getattr(e_no_auth, "acc_id", ""):
                            unlogged_accs.add(e_no_auth.acc_id)
                        log_warn(
                            "SCRIPT",
                            f"[{ma_id}] 🚫 Bỏ qua nick chưa đăng nhập khi tạo Thumbnail: {e_no_auth}",
                            project_id=ma_id,
                        )
                        logged_rem = [
                            aid
                            for aid in pool_accs
                            if aid not in unlogged_accs
                            and is_provider_account_saved_logged_in(prov_now, aid)
                        ]
                        if not logged_rem:
                            break
                    except Exception as e_th_fail:
                        acc_lbl = sess.cfg["label"] if sess is not None else prov_now
                        log_warn(
                            "SCRIPT",
                            f"[{ma_id}] ⚠️ Lỗi tạo Thumbnail trên {acc_lbl}: {e_th_fail}",
                            project_id=ma_id,
                        )
                    finally:
                        if sess is not None:
                            try:
                                sess.close_session_tab(keep_open=False)
                            except Exception:
                                pass

            self._thumb_session_attempted_ids.add(ma_id)
            if is_green_only_proj and _is_green_plate_clean_and_large(target_green):
                self._update_idea_record(
                    ma_id,
                    has_thumbnail=True,
                    thumb_mode="green_only",
                    thumbnail_path=str(target_green),
                )
                return [str(target_green)]
            if not is_green_only_proj and target_thumb.exists() and target_thumb.stat().st_size > 4_000:
                self._update_idea_record(ma_id, has_thumbnail=True)
                return _current_thumb_result()
            return []

    def ensure_all_projects_have_thumbnails_sync(
        self,
        target_ids: Optional[List[str]] = None,
        skip_ids: Optional[set] = None,
    ) -> Dict[str, Any]:
        """
        Quét toàn bộ các kịch bản đã hoàn thành (trong `target_ids` và trên ổ cứng):
        Bất kỳ kịch bản nào chưa có Thumbnail đều được tự động tạo bù tối đa 1 lần,
        bỏ qua các mã nằm trong `skip_ids` (đã thử tạo ở ngay phiên hiện tại).
        """
        self._sync_projects_disk_state()
        skip_set = set(skip_ids or set())
        all_ids: List[str] = []
        if target_ids:
            for mid in target_ids:
                if mid and mid not in all_ids:
                    all_ids.append(mid)
        else:
            ideas = self.load_saved_ideas()
            for it in ideas:
                mid = str(it.get("ma_id", "")).strip()
                if mid and mid not in all_ids:
                    all_ids.append(mid)

        missing_ids: List[str] = []
        for mid in all_ids:
            if mid in skip_set:
                continue
            has_sc, _, _ = self.has_valid_script_on_disk(mid)
            if not has_sc:
                continue
            has_th, _, _ = self.has_thumbnail_and_seo_on_disk(mid)
            if not has_th:
                missing_ids.append(mid)

        if not missing_ids:
            return {
                "checked": len(all_ids),
                "missing_before": 0,
                "fixed": [],
                "still_missing": [],
            }

        log_info(
            "SCRIPT",
            f"🔍 Phát hiện {len(missing_ids)} kịch bản đã xong nhưng thiếu Thumbnail ({', '.join(missing_ids)}) -> Bắt đầu tạo bù Thumbnail đa tài khoản!",
        )
        self._emit(
            status="running",
            current_step=f"🎨 Đang tạo bù Thumbnail cho {len(missing_ids)} kịch bản thiếu",
            progress=95.0,
            message=f"🔍 Phát hiện {len(missing_ids)} kịch bản thiếu Thumbnail ({', '.join(missing_ids)}) -> Đang tự động tạo lại (Tự động đổi nick nếu limit)...",
        )

        fixed_ids: List[str] = []
        still_missing: List[str] = []
        for idx, mid in enumerate(missing_ids, 1):
            if self.should_stop:
                break
            self._emit(
                current_ma_id=mid,
                current_step=f"🎨 Tạo bù Thumbnail [{idx}/{len(missing_ids)}]: {mid}",
                progress=95.0 + min(4.0, (idx / max(1, len(missing_ids))) * 4.0),
                message=f"🎨 [{idx}/{len(missing_ids)}] Đang tạo bù Thumbnail cho kịch bản {mid}...",
            )
            paths = self.ensure_project_thumbnail_with_failover_sync(mid)
            has_th_after, _, _ = self.has_thumbnail_and_seo_on_disk(mid)
            if paths and has_th_after:
                fixed_ids.append(mid)
            else:
                still_missing.append(mid)

        self._sync_projects_disk_state()
        return {
            "checked": len(all_ids),
            "missing_before": len(missing_ids),
            "fixed": fixed_ids,
            "still_missing": still_missing,
        }

    # ==========================================================================
    # LUỒNG CHẠY TỰ ĐỘNG CHO 1 HOẶC NHIỀU DỰ ÁN
    # ==========================================================================
    def _condense_stage_in_writer_chat(
        self,
        session: Any,
        ma_id: str,
        channel_key: str,
        letter: str,
        stage_text: str,
        max_tries: int = 4,
    ) -> str:
        """Tự kiểm từng `[PART N]` và tổng Stage ngay sau khi viết xong ngay trong Writer Chat (không bao giờ cắt cụt đuôi)."""
        letter_u = letter.upper()
        cfg = get_script_length_profile(channel_key)["stages"][letter_u]
        max_c, target_c = int(cfg["max"]), int(cfg["target"])
        lang = "en" if get_script_length_profile(channel_key).get("language", "").startswith("en") else "es"
        word_unit = "palabras" if lang == "es" else "words"
        cpw = 5.8 if lang == "es" else 5.6
        current = ensure_part_headings_for_stage(stage_text, letter_u)

        # Bước 1: Chỉ chỉnh lẻ từng [PART N] khi CHỈ CÓ ĐÚNG 1 PART lệch trong cả Stage;
        # nếu >= 2 Part cùng lệch -> bỏ qua vòng lẻ, gom chỉnh cả Stage trong 1 lượt ở Bước 2 cho nhanh x3!
        stage_part_cnt = {"A": 2, "B": 3, "C": 2}.get(letter_u, 2)
        part_ceiling = int(round(max_c / stage_part_cnt * 1.18))
        part_floor = int(cfg.get("part_floor", 8500))
        part_info_pre = inspect_stage_part_lengths(current, letter_u, channel_key)
        bad_items_pre = [
            it
            for it in (part_info_pre.get("parts") or [])
            if int(it["chars"]) > max(part_ceiling, int(it["target"]) + 2400)
            or int(it["chars"]) < part_floor
        ]
        calibrate_items = bad_items_pre if len(bad_items_pre) == 1 else []
        if channel_key == "padre_mx" and pure_char_count(current) < int(cfg["min"]):
            short_items = [
                it
                for it in (part_info_pre.get("parts") or [])
                if it.get("part_text") and int(it["target"]) - int(it["chars"]) >= 700
            ]
            short_items.sort(key=lambda it: int(it["target"]) - int(it["chars"]), reverse=True)
            calibrate_items = short_items[:2] or calibrate_items
        for bad_item in calibrate_items:
            if self.should_stop:
                break
            pnum = int(bad_item["part_num"])
            cur_chars = int(bad_item["chars"])
            t_chars = int(bad_item["target"])
            part_cur_text = bad_item.get("part_text") or ""
            action = "condense" if cur_chars > t_chars else "expand"
            self._emit(
                message=(
                    f"[{ma_id}] 📐 [Tự kiểm PART {pnum}] {cur_chars:,} ký tự "
                    f"({'vượt' if action == 'condense' else 'thiếu'} chuẩn ~{t_chars:,}) -> "
                    f"Chỉnh nhanh `[PART {pnum}]` trong Writer Chat..."
                )
            )
            p_prompt = self._build_part_resize_prompt(
                ma_id=ma_id,
                channel_key=channel_key,
                locked_title=ma_id,
                part_num=pnum,
                part_text=part_cur_text,
                target_chars=t_chars,
                action=action,
                step3_context="",
            )
            p_resp = session.send_prompt_and_wait(
                p_prompt,
                step_label=f"WRITER_PART_CALIBRATE_{pnum}",
                timeout_sec=540,
                progress_cb=lambda st, ch, pn=pnum: self._emit(
                    message=f"[{ma_id}] Đang cân nhanh [PART {pn}] ({ch:,} ký tự)..."
                ),
                should_stop_cb=lambda: self.should_stop,
                thinking_effort=(
                    script_writer_effort(channel_key) if channel_key == "padre_mx" else "fast"
                ),
            )
            rev_p, reason_p = extract_resized_stage(
                p_resp,
                letter_u,
                part_cur_text,
                t_chars,
                extract_clean_japanese_narration,
                previous_chars=cur_chars,
                single_part_num=pnum,
            )
            if rev_p:
                current = ensure_part_headings_for_stage(
                    replace_single_part_in_stage(current, letter_u, pnum, rev_p),
                    letter_u,
                )
            else:
                log_warn(
                    "SCRIPT",
                    f"[{ma_id}] Chỉnh tự kiểm [PART {pnum}] chưa đạt ({reason_p}) -> Chuyển kiểm cấp Stage.",
                    project_id=ma_id,
                )

        # Bước 2: Nếu tổng Stage vẫn vượt trần (> +8%) -> viết gọn cả Stage trong 1 lượt (Fast mode)
        for try_no in range(1, max_tries + 1):
            size = pure_char_count(current)
            if size <= int(max_c * 1.08) or self.should_stop:
                break
            words = int(round(target_c / cpw, -2))
            parts = {"A": (1, 2), "B": (3, 4, 5), "C": (6, 7)}[letter_u]
            labels = ", ".join(f"[PART {n}]" for n in parts)
            self._emit(
                message=f"[{ma_id}] ⚡ STAGE {letter_u} dài {size:,} ký tự (trần {max_c:,}) -> Rút gọn toàn Stage trong 1 lượt (lượt {try_no}/{max_tries})..."
            )
            prompt = f"""VIẾT LẠI GỌN STAGE {letter_u} — BẢN VỪA VIẾT DÀI {size:,} KÝ TỰ, VƯỢT TRẦN {max_c:,}.
Viết lại TOÀN BỘ Stage {letter_u} (đúng các nhãn {labels}) còn khoảng {target_c:,} ký tự (≈ {words:,} {word_unit}), sai số tối đa 5%.
- Giữ đủ mọi cảnh, sự kiện, tên, tuổi, số tiền, địa điểm, vật chứng, thứ tự cảnh và ĐOẠN KẾT của Stage.
- Gọn bằng cách bỏ đoạn lặp ý, mô tả thừa, câu cảm thán trùng; gộp câu cụt liền nhau thành câu đầy đủ.
- Không thêm tình tiết mới, không tóm tắt kiểu liệt kê, không ghi chú, không dùng Python, không tạo file.
- Chỉ xuất theo đúng khung sau, marker nằm riêng một dòng:
@@STAGE_BEGIN
(toàn bộ Stage {letter_u})
@@STAGE_END"""
            response = session.send_prompt_and_wait(
                prompt,
                step_label=f"STAGE_CONDENSE_{letter_u}_{try_no}",
                timeout_sec=720,
                progress_cb=lambda st, ch: self._emit(
                    message=f"[{ma_id}] Đang rút gọn STAGE {letter_u} ({ch:,} ký tự)..."
                ),
                should_stop_cb=lambda: self.should_stop,
                thinking_effort="fast",
            )
            revised, reason = extract_resized_stage(
                response,
                letter_u,
                current,
                target_c,
                extract_clean_japanese_narration,
                previous_chars=len(normalize_script_text(current).strip()),
            )
            if not revised:
                log_warn(
                    "SCRIPT",
                    f"[{ma_id}] Bản viết lại gọn STAGE {letter_u} lượt {try_no} bị từ chối: {reason}",
                    project_id=ma_id,
                )
                continue
            current = ensure_part_headings_for_stage(revised, letter_u)
        return current

    @staticmethod
    def _stage_length_budget_rule(
        stage: str, min_c: int, max_c: int, target_c: int, lang: str = "es"
    ) -> str:
        """Quy đổi mục tiêu ký tự sang số từ/Part vì model ước lượng số từ tốt hơn ký tự (ChatGPT từng viết vượt ~2,7 lần)."""
        parts = {"A": 2, "B": 3, "C": 2}.get(str(stage).upper(), 2)
        chars_per_word = 5.8 if lang == "es" else 5.6
        word_unit = "palabras" if lang == "es" else "words"
        per_part_c = int(round(target_c / parts, -2))
        per_part_w = int(round(target_c / parts / chars_per_word, -1))
        low_w = int(round(min_c / chars_per_word, -2))
        high_w = int(round(max_c / chars_per_word, -2))
        return (
            f"\n   NGÂN SÁCH ĐỘ DÀI (BẮT BUỘC): cả Stage {low_w:,}–{high_w:,} {word_unit} "
            f"(≈ {min_c:,}–{max_c:,} ký tự); mỗi Part khoảng {per_part_c:,} ký tự ≈ {per_part_w:,} {word_unit}. "
            f"Dàn ý có nhiều cảnh thì viết gọn từng cảnh để cả Part vẫn nằm trong ngân sách này. "
            f"TRẦN CỨNG {max_c:,} ký tự: bản vượt trần sẽ bị loại và phải viết lại toàn Stage, "
            f"nên kể xong cảnh cuối của Part cuối thì DỪNG, không kể thêm."
        )

    def _write_part_with_length_gate(
        self,
        session: ChatGPTWebSession,
        ma_id: str,
        part_letter: str,
        locked_title: str,
        min_chars: int,
        max_chars: int,
        target_chars: int,
        base_progress: float,
        step3_context: str = "",
        prev_part_tail: str = "",
        min_acceptable_chars: int = 9500,
        in_same_writer_chat: bool = False,
        stage_handoff: str = "",
        dynamic_budget_note: str = "",
    ) -> str:
        """
        Điều khiển ChatGPT viết 1 Stage (A, B hoặc C) ngay trên cùng New Chat #2,
        dừng viết tiếp ngay khi đủ các nhãn `[PART]` + đạt ngưỡng an toàn để tránh viết tràn trần,
        và không cắt cụt đuôi cơ học (để `_condense_stage_in_writer_chat` chỉnh từng Part bằng AI).
        """
        ck_loop = self._get_idea_channel_key(ma_id=ma_id)
        self._emit(
            current_step=f"New Chat #2 — Đang viết Skill 03 STAGE {part_letter}",
            progress=base_progress,
            message=f"[{ma_id}] 💬 [New Chat #2] Đang viết kịch bản Skill 03 STAGE {part_letter} (Mục tiêu: {min_chars:,}–{max_chars:,} chữ thuần)...",
        )

        p_init = self._build_step4_part_initial_prompt(
            ma_id,
            part_letter,
            locked_title,
            min_chars,
            max_chars,
            target_chars,
            step3_context=step3_context,
            prev_part_tail=prev_part_tail,
            in_same_writer_chat=in_same_writer_chat,
            stage_handoff=stage_handoff,
            dynamic_budget_note=dynamic_budget_note,
        )
        raw_resp = session.send_prompt_and_wait(
            p_init,
            step_label=f"STEP4_PART_{part_letter}_1",
            timeout_sec=900,
            progress_cb=lambda st, ch: self._emit(
                message=f"[{ma_id}] [New Chat #2] Đang nhận văn bản STAGE {part_letter} (Lượt 1: {ch:,} ký tự)..."
            ),
            should_stop_cb=lambda: self.should_stop,
            thinking_effort=script_writer_effort(ck_loop),
        )

        clean_chunks: List[str] = []
        first_clean = extract_clean_japanese_narration(raw_resp)
        if first_clean:
            clean_chunks.append(first_clean)

        combined_clean = "\n".join(clean_chunks)
        curr_pure = pure_char_count(combined_clean)

        def _has_all_stage_parts_complete(txt: str) -> bool:
            info = inspect_stage_part_lengths(txt, part_letter, ck_loop)
            if not info or not info.get("headings_valid"):
                return False
            parts_list = info.get("parts") or []
            part_floor_req = int(
                get_script_length_profile(ck_loop)["stages"]
                .get(part_letter.upper(), {})
                .get("part_floor", 6500)
            )
            return bool(parts_list) and all(
                int(it.get("chars") or 0) >= int(min(part_floor_req, int(it.get("min") or part_floor_req)) * 0.85)
                for it in parts_list
            )

        turn_idx = 2
        stalled_retries = 0
        max_turns = 8
        padre_parts_complete = False
        while curr_pure < min_chars and turn_idx <= max_turns:
            if self.should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
            # Kênh Padre: khi Part nào cũng đã có câu kết thì không "viết nối tiếp" (chữ thêm vào sẽ nằm sau đoạn kết của
            # Part cuối thành kết hai lần, kể cả khi Part đó hơi ngắn); phần thiếu do bước mở rộng riêng từng [PART N] bù.
            if ck_loop == "padre_mx" and stage_parts_have_endings(combined_clean, part_letter, ck_loop):
                padre_parts_complete = True
                break
            if curr_pure >= max(min_acceptable_chars, int(min_chars * 0.96)) and _has_all_stage_parts_complete(combined_clean):
                break

            tail_ja = (
                combined_clean[-260:].replace("\n", "")
                if combined_clean
                else prev_part_tail[-260:].replace("\n", "")
            )
            self._emit(
                progress=min(base_progress + turn_idx * 2.2, base_progress + 14.0),
                message=f"[{ma_id}] [New Chat #2] STAGE {part_letter} đạt {curr_pure:,}/{min_chars:,} chữ thuần -> Đang viết nối tiếp lượt {turn_idx}...",
            )

            # Giữ nguyên trên cùng New Chat #2, chỉ mở chat cứu hộ khi hoàn toàn bị kẹt liên tiếp >= 2 lần
            need_fresh_recovery = (curr_pure == 0 and stalled_retries >= 2) or (
                stalled_retries >= 2
            )
            if need_fresh_recovery:
                session.start_fresh_chat(
                    f"STEP_4_RECOVERY_PART_{part_letter}_T{turn_idx}",
                    lock_thinking_medium=True,
                    thinking_effort="fast" if curr_pure > 0 else "medium",
                )
                self._emit(
                    message=f"[{ma_id}] 🔄 Mở đoạn chat cứu hộ cho STAGE {part_letter} (Lượt {turn_idx}, hiện có {curr_pure:,} chữ)..."
                )

            if curr_pure == 0:
                p_cont = self._build_step4_part_initial_prompt(
                    ma_id,
                    part_letter,
                    locked_title,
                    min_chars,
                    max_chars,
                    target_chars,
                    step3_context=step3_context,
                    prev_part_tail=prev_part_tail,
                    stage_handoff=stage_handoff,
                    dynamic_budget_note=dynamic_budget_note,
                )
            else:
                p_cont = self._build_step4_part_continue_prompt(
                    part_letter=part_letter,
                    current_pure=curr_pure,
                    min_c=min_chars,
                    max_c=max_chars,
                    target_c=target_chars,
                    last_tail_ja=tail_ja,
                    step3_context=step3_context,
                    ma_id=ma_id,
                )

            cont_resp = session.send_prompt_and_wait(
                p_cont,
                step_label=f"STEP4_PART_{part_letter}_{turn_idx}",
                timeout_sec=720 if curr_pure > 0 else 900,
                progress_cb=lambda st, ch, t=turn_idx: self._emit(
                    message=f"[{ma_id}] Đang viết tiếp PART {part_letter} (Lượt {t}: +{ch:,} ký tự)..."
                ),
                should_stop_cb=lambda: self.should_stop,
                thinking_effort="fast" if curr_pure > 0 else script_writer_effort(ck_loop),
            )
            stage_complete = bool(
                re.search(r"(?m)^\s*`?STAGE_COMPLETE`?\s*$", cont_resp or "")
            )
            cont_resp = re.sub(
                r"(?m)^\s*`?STAGE_COMPLETE`?\s*$", "", cont_resp or ""
            )
            next_clean = extract_clean_japanese_narration(cont_resp)
            if next_clean:
                clean_chunks.append(next_clean)
            combined_clean = "\n".join(clean_chunks)
            new_pure = pure_char_count(combined_clean)

            if stage_complete and new_pure >= min_acceptable_chars:
                curr_pure = new_pure
                break

            if new_pure <= curr_pure + 120:
                stalled_retries += 1
                if curr_pure >= min_acceptable_chars and stalled_retries >= 2:
                    break
                if stalled_retries >= 3:
                    break
            else:
                stalled_retries = 0

            curr_pure = new_pure
            turn_idx += 1

        if curr_pure < min_acceptable_chars and not padre_parts_complete:
            raise RuntimeError(
                f"[{ma_id}] STAGE {part_letter} chưa đạt độ dài tối thiểu ({curr_pure:,}/{min_acceptable_chars:,} ký tự). "
                f"Hệ thống dừng ghép kịch bản để bảo vệ chất lượng — Hãy bấm Chạy lại để viết tiếp STAGE {part_letter}!"
            )

        # KHÔNG dùng trim_japanese_to_max_pure_chars cắt cụt đuôi ở đây; `_condense_stage_in_writer_chat`
        # ngay sau bước này sẽ rút gọn từng Part bằng AI mà vẫn giữ trọn đoạn kết.
        if ck_loop == "padre_mx":
            repeated = count_repeated_paragraphs(combined_clean)
            if repeated >= 3:
                raise RuntimeError(
                    f"[{ma_id}] STAGE {part_letter} bị AI viết trùng cảnh ({repeated} đoạn lặp nguyên văn). "
                    f"Hệ thống không lưu bản này và sẽ viết lại STAGE {part_letter}."
                )
        combined_clean = ensure_part_headings_for_stage(combined_clean, part_letter)
        return combined_clean

    def _enqueue_or_start_video_job(
        self,
        ma_id: str,
        script_text: str,
        seo_text: str,
        video_settings: Optional[Dict[str, Any]] = None,
        voice_only: bool = False,
        thumb_mode: Optional[str] = None,
    ) -> bool:
        """Đẩy 1 kịch bản đã hoàn chỉnh vào hàng đợi tạo Voice & Render Video MP4 (hoặc chỉ tạo Voice GPU khi `voice_only=True`)."""
        if self.video_pipeline is None:
            log_error(
                "VIDEO",
                f"[{ma_id}] Không tìm thấy đối tượng video_pipeline để xuất MP4!",
                project_id=ma_id,
            )
            return False

        # Kiểm tra nếu dự án đã có sẵn file MP4 hoàn chỉnh (đã qua kiểm định ffprobe & thời lượng) thì giữ trạng thái COMPLETED_VIDEO, tránh render trùng
        has_valid_mp4, mp4_file, _ = self.has_valid_video_mp4_on_disk(
            ma_id, sc_chars=len(script_text), auto_delete_corrupted=True
        )
        if not voice_only and has_valid_mp4 and mp4_file is not None:
            self._update_idea_record(
                ma_id,
                has_script=True,
                has_video_mp4=True,
                status="COMPLETED_VIDEO",
                current_step=f"✅ Đã có sẵn Video MP4 ({mp4_file.name})",
            )
            return True

        vcfg = video_settings or {}
        job_channel_key = self._get_idea_channel_key(ma_id=ma_id)
        job_thumb_mode = self._resolve_project_saved_thumb_mode(
            ma_id=ma_id, fallback_thumb_mode=thumb_mode
        )
        release_gate = self._get_render_release_gate(ma_id, script_text)
        if not release_gate["allowed"]:
            err_msg = (
                f"[{ma_id}] ⛔ CHẶN RENDER MP4: Kịch bản chưa đạt kiểm định "
                f"({release_gate['state']}: {release_gate['reason']})."
            )
            log_warn("VIDEO", err_msg, project_id=ma_id)
            self._update_idea_record(
                ma_id,
                has_script=True,
                status="SCRIPT_DONE",
                current_step=f"⛔ Chưa đạt QA: {release_gate['reason'][:90]}",
            )
            self._emit(
                current_ma_id=ma_id,
                current_step="⛔ Chặn Render — Kịch bản chưa đạt QA",
                message=err_msg,
            )
            return False
        try:
            from channels.padre_mx.backend.renderer import check_render_thumbnail_prerequisites

            proj_dir_chk = self.projects_dir / ma_id
            final_proj_dir_chk = (
                getattr(self, "final_video_dir", None) or self.projects_dir
            ) / ma_id
            preq = check_render_thumbnail_prerequisites(
                proj_dir=proj_dir_chk,
                final_proj_dir=final_proj_dir_chk,
                proj_name=ma_id,
                channel_key=job_channel_key,
                thumb_mode=job_thumb_mode,
                require_main_thumb=False,
            )
            if not preq.get("ok"):
                missing_lbl = ", ".join(preq.get("missing") or ["THUMBNAIL-NENXANH.png"])
                err_msg = (
                    f"[{ma_id}] ⛔ CHẶN {'TẠO VOICE' if voice_only else 'RENDER MP4'}: Thiếu {missing_lbl} "
                    f"(Key={job_channel_key.upper()}). Không tiến hành khi chưa có ảnh nhân vật nền xanh bắt buộc!"
                )
                log_error("VIDEO", err_msg, project_id=ma_id)
                self._update_idea_record(
                    ma_id,
                    has_script=True,
                    has_thumbnail=False,
                    status="SCRIPT_DONE",
                    current_step=f"⛔ Không render: Thiếu {missing_lbl}",
                )
                self._emit(
                    current_ma_id=ma_id,
                    current_step=f"⛔ Chặn — Thiếu {missing_lbl}",
                    message=err_msg,
                )
                return False
        except Exception as e_preq:
            log_warn(
                "VIDEO",
                f"[{ma_id}] Lỗi kiểm tra điều kiện ảnh trước render: {e_preq}",
                project_id=ma_id,
            )
            return False

        job_payload = [
            {
                "name": ma_id,
                "script_text": script_text,
                "seo_text": seo_text,
                "channel_key": job_channel_key,
                "thumb_mode": job_thumb_mode,
                "voice_only": bool(voice_only),
            }
        ]
        self._update_idea_record(
            ma_id,
            has_script=True,
            thumb_mode=job_thumb_mode,
            status="VOICE_QUEUED" if voice_only else "VIDEO_QUEUED",
            current_step=(
                "🎙️ Đã viết xong Kịch bản -> Đang xếp hàng tạo Voice GPU (Chưa Render MP4)..."
                if voice_only
                else "🎬 Đã viết xong Kịch bản -> Đang xếp hàng tạo Voice & Render MP4..."
            ),
        )
        log_info(
            "VIDEO",
            (
                f"🎙️ [STREAMING VOICE] Kịch bản [{ma_id}] vừa hoàn tất -> Đẩy ngay vào Hàng Đợi Tạo Voice GPU (Chưa Render MP4)!"
                if voice_only
                else f"🚀 [STREAMING RENDER] Kịch bản [{ma_id}] vừa hoàn tất -> Đẩy ngay vào Hàng Đợi Tạo Voice & Render MP4!"
            ),
            project_id=ma_id,
        )
        return self.video_pipeline.start_batch_production_async(
            jobs=job_payload,
            output_dir=vcfg.get("output_dir") or str(self.projects_dir),
            channel_name=vcfg.get("channel_name", "."),
            resolution=vcfg.get("resolution", "1920x1080"),
            fps=int(vcfg.get("fps", 24)),
            stock_selection=vcfg.get("stock_selection", "auto_unique"),
            bgm_path=vcfg.get("bgm_path"),
            bgm_volume=float(vcfg.get("bgm_volume", 0.08)),
            delete_used_stocks=bool(vcfg.get("delete_used_stocks", True)),
            auto_ensure_stock_hours=False
            if voice_only
            else bool(vcfg.get("auto_ensure_stock_hours", True)),
            target_stock_hours=float(vcfg.get("target_stock_hours", 10.0)),
            voice_config=vcfg.get("voice_config"),
        )

    def run_single_idea_pipeline_sync(
        self,
        ma_id: str,
        preferred_acc_id: Optional[str] = None,
        auto_produce_video: bool = True,
        video_settings: Optional[Dict[str, Any]] = None,
        target_part_min: int = 13334,
        defer_video_handoff: bool = False,
        force_rewrite_script: bool = False,
        ai_provider: str = "chatgpt_web",
        exclude_accs: Optional[set] = None,
        use_original_title: Optional[bool] = None,
        voice_only: bool = False,
        thumb_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Chạy quy trình cho 1 Mã ý tưởng:
        - BẢO VỆ TUYỆT ĐỐI KỊCH BẢN ĐÃ VIẾT XONG: Nếu trên ổ cứng đã có `script_clean.txt`
          (hoặc đủ `part_a/b/c.txt`) và `force_rewrite_script=False`, TUYỆT ĐỐI KHÔNG mở Chrome
          viết lại kịch bản mà đóng gói SEO ngay và chuyển thẳng sang tạo Voice & Render Video!
        - Nếu `defer_video_handoff=True` (khi chạy Đa luồng Phase 1): Chỉ hoàn thành Kịch bản & SEO,
          trả về ngay để chờ Phase 2 mới đồng loạt tạo Voice & Render Video.
        """
        if self.should_stop:
            raise RuntimeError("Đã dừng theo yêu cầu của người dùng.")

        self._sync_projects_disk_state()
        ideas = self.load_saved_ideas()
        idea = next((it for it in ideas if it.get("ma_id") == ma_id), None)
        if not idea:
            info_f = self.projects_dir / ma_id / "idea_info.json"
            if info_f.exists():
                try:
                    idea = json.loads(info_f.read_text(encoding="utf-8"))
                    if isinstance(idea, dict) and idea.get("ma_id") == ma_id:
                        with self.ideas_io_lock:
                            cur_ideas = self.load_saved_ideas()
                            if not any(x.get("ma_id") == ma_id for x in cur_ideas):
                                cur_ideas.insert(0, idea)
                                self.save_ideas_list(cur_ideas)
                except Exception:
                    idea = None
        if not idea:
            raise ValueError(
                f"Không tìm thấy ý tưởng mã {ma_id} trong danh sách đã lưu!"
            )

        proj_dir = self.projects_dir / ma_id
        proj_dir.mkdir(parents=True, exist_ok=True)
        renders_dir = proj_dir / "renders"

        # Nếu người dùng bấm nút "🔁 Viết Lại" (force_rewrite_script=True) -> Dọn sạch các file kịch bản cũ để viết mới hoàn toàn từ Step 2
        if force_rewrite_script:
            for old_fn in (
                "step2_title_thumbnail.txt",
                "step3_architecture.txt",
                "part_a.txt",
                "part_b.txt",
                "part_c.txt",
                "script_clean.txt",
                # Bản ghép đủ 7 PART: nếu còn, has_valid_script_on_disk sẽ khôi phục lại kịch bản cũ ngay sau khi xóa
                "PMX_FULL_SCRIPT.txt",
                "PMX_QA_ROUND1_LOGIC.md",
                "PMX_QA_ROUND2_QUALITY.md",
                "PMX_QA_FINAL.md",
                "PMX_SEO_PACK.md",
                "QA_FINAL.json",
                "QA_FINAL_V4.json",
                "step5_audit_report.txt",
                "QA_RELEASE.json",
                "seo_publish_pack.txt",
                "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                f"{ma_id}_KICH_BAN.txt",
                f"{ma_id}_SEO.txt",
            ):
                old_fp = proj_dir / old_fn
                if old_fp.exists():
                    try:
                        old_fp.unlink()
                    except Exception:
                        pass
            if renders_dir.exists():
                for old_ren in (
                    renders_dir / f"{ma_id}_KICH_BAN.txt",
                    renders_dir / f"{ma_id}_SEO.txt",
                ):
                    if old_ren.exists():
                        try:
                            old_ren.unlink()
                        except Exception:
                            pass
                for old_th in renders_dir.glob(f"{ma_id}_THUMBNAIL_*.png"):
                    try:
                        old_th.unlink()
                    except Exception:
                        pass
            self._update_idea_record(
                ma_id,
                has_script=False,
                has_seo=False,
                has_thumbnail=False,
                pure_char_count=0,
                completed_parts_count=0,
                missing_parts=["A", "B", "C"],
                status="RUNNING",
                current_step="🔁 Đang viết lại mới từ Step 2...",
            )
            log_info(
                "SCRIPT",
                f"[{ma_id}] 🔁 Người dùng kích hoạt VIẾT LẠI THỦ CÔNG -> Đã dọn sạch dữ liệu cũ để viết mới từ Step 2.",
                project_id=ma_id,
            )

        # ======================================================================
        # CHỐT CHẶN BẢO VỆ: NẾU ĐÃ CÓ SẴN KỊCH BẢN -> KHÔNG BAO GIỜ VIẾT LẠI!
        # ======================================================================
        has_existing_script, existing_script_text, existing_pure_chars = (
            self.has_valid_script_on_disk(ma_id)
        )
        if (
            has_existing_script
            and not force_rewrite_script
            and not self._script_needs_reaudit(ma_id)
        ):
            self._emit(
                status="running",
                current_ma_id=ma_id,
                current_step="♻️ Đã có sẵn kịch bản -> Bỏ qua viết lại kịch bản",
                progress=85.0,
                message=(
                    f"[{ma_id}] ♻️ Phát hiện kịch bản đã viết xong ({existing_pure_chars:,} chữ thuần). "
                    f"Giữ nguyên 100% kịch bản cũ, KHÔNG mở Chrome viết lại!"
                ),
            )
            step2_file = proj_dir / "step2_title_thumbnail.txt"
            step2_out = (
                step2_file.read_text(encoding="utf-8") if step2_file.exists() else ""
            )
            locked_title = idea.get("locked_title") or extract_locked_title_from_step2(
                step2_out, fallback_title=idea.get("draft_title_ja", ma_id)
            )

            step6_file = proj_dir / "seo_publish_pack.txt"
            if step6_file.exists() and step6_file.stat().st_size > 200:
                step6_out = step6_file.read_text(encoding="utf-8")
            else:
                step6_out = self._build_fallback_seo_pack(
                    ma_id, locked_title, existing_pure_chars, idea, step2_out
                )
                step6_file.write_text(step6_out, encoding="utf-8")

            master_seo_file = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
            if not master_seo_file.exists() or master_seo_file.stat().st_size < 200:
                master_seo_content = (
                    f"================================================================================\n"
                    f"🎬 HỒ SƠ XUẤT BẢN YOUTUBE — MÃ DỰ ÁN: {ma_id}\n"
                    f"================================================================================\n"
                    f"📌 TIÊU ĐỀ CHÍNH THỨC ĐÃ KHÓA (LOCKED_TITLE):\n{locked_title}\n\n"
                    f"📝 TIÊU ĐỀ NHÁP BAN ĐẦU:\n{idea.get('draft_title_ja', '')}\n\n"
                    f"📖 TÓM TẮT CỐT TRUYỆN:\n{idea.get('summary_vi', '')}\n\n"
                    f"📊 THỐNG KÊ KỊCH BẢN (PURE CHARACTER COUNT):\n"
                    f"- TỔNG CỘNG: {existing_pure_chars:,} ký tự thuần (~{round(existing_pure_chars / 353)} phút giọng đọc)\n\n"
                    f"================================================================================\n"
                    f"🚀 GÓI SEO YOUTUBE & THUMBNAIL 6 DÒNG\n"
                    f"================================================================================\n"
                    f"{step6_out}\n"
                )
                master_seo_file.write_text(master_seo_content, encoding="utf-8")
            else:
                master_seo_content = master_seo_file.read_text(encoding="utf-8")

            from channels.padre_mx.backend.renderer import check_render_thumbnail_prerequisites

            job_ck_existing = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
            job_tm_existing = self._resolve_project_saved_thumb_mode(
                ma_id=ma_id, idea=idea, fallback_thumb_mode=thumb_mode
            )
            final_proj_dir_ex = (
                getattr(self, "final_video_dir", None) or self.projects_dir
            ) / ma_id
            preq_existing = check_render_thumbnail_prerequisites(
                proj_dir=proj_dir,
                final_proj_dir=final_proj_dir_ex,
                proj_name=ma_id,
                channel_key=job_ck_existing,
                thumb_mode=job_tm_existing,
                require_main_thumb=True,
            )
            preq_render_ex = check_render_thumbnail_prerequisites(
                proj_dir=proj_dir,
                final_proj_dir=final_proj_dir_ex,
                proj_name=ma_id,
                channel_key=job_ck_existing,
                thumb_mode=job_tm_existing,
                require_main_thumb=False,
            )

            # Nếu thiếu ảnh theo chế độ đã chọn: chỉ gọi ChatGPT bù khi chưa đủ ảnh cho Render hoặc khi không ở chế độ fast handoff
            if (
                not preq_existing.get("ok")
                and not (defer_video_handoff and preq_render_ex.get("ok"))
                and not self.should_stop
            ):
                missing_str = ", ".join(
                    preq_existing.get("missing") or ["THUMBNAIL-NENXANH.png"]
                )
                try:
                    self._emit(
                        current_ma_id=ma_id,
                        current_step=f"STEP 7 — Đang tạo bổ sung {missing_str}",
                        progress=92.0,
                        message=f"[{ma_id}] 🎨 Kịch bản ({existing_pure_chars:,} chữ) & SEO đã có sẵn nhưng thiếu {missing_str} -> Đang tạo bổ sung...",
                    )
                    self.ensure_project_thumbnail_with_failover_sync(
                        ma_id=ma_id,
                        preferred_acc_id=preferred_acc_id,
                        exclude_accs=exclude_accs,
                        max_failover_rounds=2,
                        thumb_mode=job_tm_existing,
                        ai_provider=ai_provider,
                    )
                except Exception as e_th_ex:
                    log_warn(
                        "SCRIPT",
                        f"[{ma_id}] Không thể tạo bổ sung {missing_str}: {e_th_ex}",
                        project_id=ma_id,
                    )
                preq_existing = check_render_thumbnail_prerequisites(
                    proj_dir=proj_dir,
                    final_proj_dir=final_proj_dir_ex,
                    proj_name=ma_id,
                    channel_key=job_ck_existing,
                    thumb_mode=job_tm_existing,
                    require_main_thumb=True,
                )
                preq_render_ex = check_render_thumbnail_prerequisites(
                    proj_dir=proj_dir,
                    final_proj_dir=final_proj_dir_ex,
                    proj_name=ma_id,
                    channel_key=job_ck_existing,
                    thumb_mode=job_tm_existing,
                    require_main_thumb=False,
                )

            thumb_files = [
                p
                for p in (
                    preq_existing.get("thumbnail_path"),
                    preq_existing.get("green_path"),
                )
                if p
            ]
            has_th_now = bool(preq_existing.get("ok"))
            has_render_th_now = bool(preq_render_ex.get("ok"))
            missing_after_ex = preq_render_ex.get("missing") or []

            video_triggered = False
            if (
                auto_produce_video
                and not defer_video_handoff
                and self.video_pipeline is not None
            ):
                if has_render_th_now:
                    self._emit(
                        current_ma_id=ma_id,
                        current_step=(
                            "🎙️ Đẩy kịch bản có sẵn sang tạo Voice GPU (Chưa Render)"
                            if voice_only
                            else "🎬 Đẩy kịch bản có sẵn sang tạo Voice & Render MP4"
                        ),
                        progress=95.0,
                        message=(
                            f"[{ma_id}] 🎙️ Đang chuyển kịch bản có sẵn ({existing_pure_chars:,} chữ) sang tạo Voice GPU (Chưa Render MP4)..."
                            if voice_only
                            else f"[{ma_id}] 🚀 Đang chuyển kịch bản có sẵn ({existing_pure_chars:,} chữ) sang tạo Voice & Render Video MP4..."
                        ),
                    )
                    video_triggered = self._enqueue_or_start_video_job(
                        ma_id=ma_id,
                        script_text=existing_script_text,
                        seo_text=master_seo_content,
                        video_settings=video_settings,
                        voice_only=voice_only,
                        thumb_mode=job_tm_existing,
                    )
                else:
                    missing_lbl_ex = ", ".join(missing_after_ex or ["THUMBNAIL-NENXANH.png"])
                    self._update_idea_record(
                        ma_id,
                        locked_title=locked_title,
                        pure_char_count=existing_pure_chars,
                        has_script=True,
                        has_seo=True,
                        has_thumbnail=False,
                        status="SCRIPT_DONE",
                        current_step=f"⛔ Không render: Thiếu {missing_lbl_ex}",
                    )
                    self._emit(
                        status="running" if self.is_running else "completed",
                        current_ma_id=ma_id,
                        current_step=f"⛔ Chặn Render {ma_id}: Thiếu {missing_lbl_ex}",
                        progress=98.0 if self.is_running else 100.0,
                        message=f"[{ma_id}] ⛔ Kịch bản ({existing_pure_chars:,} chữ) đã có nhưng thiếu {missing_lbl_ex} -> KHÔNG tiến hành Render MP4!",
                    )
            else:
                req_cnt_ex = (
                    (1 if preq_render_ex.get("requires_main") else 0)
                    + (1 if preq_render_ex.get("requires_green") else 0)
                ) or 1
                got_cnt_ex = len(thumb_files)
                self._update_idea_record(
                    ma_id,
                    locked_title=locked_title,
                    pure_char_count=existing_pure_chars,
                    has_script=True,
                    has_seo=True,
                    has_thumbnail=bool(thumb_files),
                    status="SCRIPT_DONE",
                    current_step=(
                        f"📝 Đã xong Kịch bản ({existing_pure_chars:,} chữ) + SEO + {got_cnt_ex}/{req_cnt_ex} Ảnh — Sẵn sàng Render MP4"
                        if (has_render_th_now and not auto_produce_video)
                        else (
                            f"⛔ Thiếu {', '.join(missing_after_ex)} — Chưa thể Render MP4"
                            if not has_th_now
                            else f"📝 Đã có kịch bản ({existing_pure_chars:,} chữ) — Chờ Phase 2 tạo Voice & Video"
                        )
                    ),
                )
                if not auto_produce_video and not defer_video_handoff:
                    self._emit(
                        status="running" if self.is_running else "completed",
                        current_ma_id=ma_id,
                        current_step=(
                            f"✅ Xong {ma_id} (Kịch bản + SEO + Ảnh)"
                            if has_th_now
                            else f"⛔ Xong Kịch bản {ma_id} (Thiếu {', '.join(missing_after_ex)})"
                        ),
                        progress=98.0 if self.is_running else 100.0,
                        message=(
                            f"[{ma_id}] 🎉 Đã hoàn tất Kịch bản ({existing_pure_chars:,} chữ) + SEO + {got_cnt_ex}/{req_cnt_ex} Ảnh!"
                            if has_th_now
                            else f"[{ma_id}] ⚠️ Kịch bản ({existing_pure_chars:,} chữ) đã xong nhưng thiếu {', '.join(missing_after_ex)} -> Chưa cho phép Render MP4!"
                        ),
                    )

            return {
                "success": True,
                "ma_id": ma_id,
                "locked_title": locked_title,
                "pure_char_count": existing_pure_chars,
                "project_dir": str(proj_dir),
                "renders_dir": str(renders_dir),
                "script_path": str(proj_dir / "script_clean.txt"),
                "seo_path": str(master_seo_file),
                "thumbnails": thumb_files,
                "video_triggered": video_triggered,
                "reused_existing_script": True,
            }

        # ======================================================================
        # TRƯỜNG HỢP KỊCH BẢN CŨ ĐÃ CÓ NHƯNG BỊ LỖI / SAI ĐỘ DÀI / THIẾU QA:
        # GIỮ NGUYÊN CỐT TRUYỆN CŨ -> KHÔI PHỤC 7 PART -> CÂN ĐỘ DÀI -> CHẠY ĐÚNG 2 VÒNG QA -> BÙ ẢNH -> RENDER
        # ======================================================================
        if (
            has_existing_script
            and not force_rewrite_script
            and self._script_needs_reaudit(ma_id)
        ):
            channel_key_legacy = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
            disk_part_texts: Dict[str, str] = {}
            for st_k, fn_k in (("A", "part_a.txt"), ("B", "part_b.txt"), ("C", "part_c.txt")):
                fp_k = proj_dir / fn_k
                if fp_k.exists():
                    disk_part_texts[st_k] = fp_k.read_text(encoding="utf-8", errors="ignore")
            fallback_full_legacy = ""
            for fb_name in ("PMX_FULL_SCRIPT.txt", "script_clean.txt", f"{ma_id}_KICH_BAN.txt", f"{ma_id}.txt"):
                fb_p = proj_dir / fb_name
                if fb_p.exists() and fb_p.stat().st_size > 200:
                    fallback_full_legacy = fb_p.read_text(encoding="utf-8", errors="ignore")
                    break
            if not fallback_full_legacy:
                fallback_full_legacy = existing_script_text or ""
            recovered_stages = recover_stages_from_disk_texts(
                disk_part_texts, full_fallback_text=fallback_full_legacy
            )
            recovery_source = (
                "part_a/b/c.txt"
                if all(disk_part_texts.get(k, "").strip() for k in ("A", "B", "C"))
                else "full_script_fallback"
            )
            if recovered_stages and all(recovered_stages.get(k) for k in ("A", "B", "C")):
                session_leg: Optional[ChatGPTWebSession] = None
                completed_ok_leg = False
                try:
                    self._emit(
                        status="running",
                        current_ma_id=ma_id,
                        current_step="🛠️ Đang sửa kịch bản cũ (Giữ cốt truyện gốc -> Cân 7 Part & QA 2 vòng)...",
                        progress=25.0,
                        message=(
                            f"[{ma_id}] 🛠️ Phát hiện kịch bản cũ bị lỗi/chưa đạt chuẩn "
                            f"({existing_pure_chars:,} chữ, khôi phục từ {recovery_source}) "
                            f"-> Giữ nguyên cốt truyện cũ để cân độ dài & chạy QA 2 vòng (Logic + Truyền cảm)!"
                        ),
                    )
                    req_prov_leg = normalize_ai_provider(ai_provider)
                    if preferred_acc_id:
                        script_prov_leg = _infer_provider_from_acc_id(
                            preferred_acc_id, fallback=req_prov_leg
                        )
                    elif req_prov_leg in ("gemini_web", "hybrid_gemini_chatgpt"):
                        gem_logged_leg, _ = get_provider_logged_accounts("gemini_web", force_refresh=False)
                        script_prov_leg = "gemini_web" if (gem_logged_leg or req_prov_leg == "gemini_web") else "chatgpt_web"
                    else:
                        script_prov_leg = "chatgpt_web"
                    session_leg = create_web_ai_session(
                        script_prov_leg,
                        project_id=ma_id,
                        acc_id=preferred_acc_id,
                        exclude_accs=exclude_accs,
                    )
                    if not session_leg.open_session_tab() and not session_leg.switch_to_another_account():
                        raise RuntimeError(f"Không mở được tab {script_prov_leg} để sửa & kiểm định kịch bản cũ.")

                    step2_file = proj_dir / "step2_title_thumbnail.txt"
                    step2_out = step2_file.read_text(encoding="utf-8", errors="ignore") if step2_file.exists() else ""
                    step3_file = proj_dir / "step3_architecture.txt"
                    step3_out = step3_file.read_text(encoding="utf-8", errors="ignore") if step3_file.exists() else ""
                    locked_title = idea.get("locked_title") or extract_locked_title_from_step2(
                        step2_out, fallback_title=idea.get("draft_title_ja", ma_id)
                    )

                    script_part_files = {
                        "A": proj_dir / "part_a.txt",
                        "B": proj_dir / "part_b.txt",
                        "C": proj_dir / "part_c.txt",
                    }
                    stage_texts = {
                        k: ensure_part_headings_for_stage(recovered_stages[k], k)
                        for k in ("A", "B", "C")
                    }
                    for k in ("A", "B", "C"):
                        script_part_files[k].write_text(stage_texts[k], encoding="utf-8")

                    stage_texts, machine_gate = self._enforce_script_length(
                        session_leg,
                        ma_id,
                        channel_key_legacy,
                        locked_title,
                        stage_texts,
                        step3_out,
                        script_part_files,
                        max_rounds=8,
                    )
                    if not machine_gate["passed"]:
                        prof_leg = get_script_length_profile(channel_key_legacy)
                        if int(prof_leg.get("hard_floor", 55000)) <= int(machine_gate.get("chars") or 0) <= int(int(prof_leg.get("total_max", 80000)) * 1.18):
                            stage_texts, machine_gate = self._enforce_script_length(
                                session_leg,
                                ma_id,
                                channel_key_legacy,
                                locked_title,
                                stage_texts,
                                step3_out,
                                script_part_files,
                                max_rounds=4,
                            )

                    r1_file = proj_dir / "PMX_QA_ROUND1_LOGIC.md"
                    r2_file = proj_dir / "PMX_QA_ROUND2_QUALITY.md"
                    final_qa_file = proj_dir / "PMX_QA_FINAL.md"
                    step5_file = proj_dir / "step5_audit_report.txt"

                    if machine_gate["passed"]:
                        audit_result = self._run_script_audit_rounds(
                            session_leg,
                            ma_id,
                            channel_key_legacy,
                            locked_title,
                            stage_texts,
                            step3_out,
                            script_part_files,
                            {"r1": r1_file, "r2": r2_file, "final": final_qa_file},
                            run_final_verify=False,
                        )
                    else:
                        audit_result = {
                            "stages": dict(stage_texts),
                            "verdict": None,
                            "error": f"Độ dài sau biên tập vẫn chưa qua cổng: {'; '.join(machine_gate.get('failures', [])[:2])}",
                            "applied": 0,
                            "failed": [],
                            "final_verify_ran": False,
                            "report": "",
                        }

                    stage_texts = audit_result["stages"]
                    count_a, count_b, count_c = (
                        pure_char_count(stage_texts[k]) for k in ("A", "B", "C")
                    )
                    if audit_result["report"]:
                        step5_file.write_text(audit_result["report"], encoding="utf-8")

                    pmx_full_script = assemble_stages(stage_texts)
                    (proj_dir / "PMX_FULL_SCRIPT.txt").write_text(pmx_full_script, encoding="utf-8")
                    full_clean_script, _ = self._sanitize_and_note_script_text(
                        ma_id, pmx_full_script, source_label="LEGACY_REPAIR_GATE"
                    )
                    total_pure = pure_char_count(full_clean_script)
                    (proj_dir / "script_clean.txt").write_text(full_clean_script, encoding="utf-8")

                    machine_gate = run_machine_script_gate(
                        pmx_full_script, channel_key_legacy, self.root_dir
                    )
                    release_record = decide_script_release(
                        channel_key_legacy,
                        full_clean_script,
                        machine_gate,
                        audit_result["verdict"],
                        audit_error=audit_result["error"],
                        patches_applied=int(audit_result["applied"]),
                        patches_failed=audit_result["failed"],
                        final_verify_ran=bool(audit_result["final_verify_ran"]),
                    )
                    write_script_release_record(proj_dir, release_record)

                    try:
                        self._save_v4_project_artifacts_and_memory(
                            ma_id=ma_id,
                            proj_dir=proj_dir,
                            locked_title=locked_title,
                            idea=idea,
                            step2_out=step2_out,
                            step3_out=step3_out,
                            pmx_full_script=pmx_full_script,
                            total_pure=total_pure,
                            release_record=release_record,
                        )
                    except Exception:
                        pass

                    step6_file = proj_dir / "seo_publish_pack.txt"
                    if step6_file.exists() and step6_file.stat().st_size > 200:
                        step6_out = step6_file.read_text(encoding="utf-8", errors="ignore")
                    else:
                        step6_out = self._build_fallback_seo_pack(
                            ma_id, locked_title, total_pure, idea, step2_out
                        )
                        step6_file.write_text(step6_out, encoding="utf-8")

                    master_seo_file = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
                    if not master_seo_file.exists() or master_seo_file.stat().st_size < 200:
                        master_seo_content = (
                            f"================================================================================\n"
                            f"🎬 HỒ SƠ XUẤT BẢN YOUTUBE — MÃ DỰ ÁN: {ma_id}\n"
                            f"================================================================================\n"
                            f"📌 TIÊU ĐỀ CHÍNH THỨC ĐÃ KHÓA (CURRENT_FINAL_TITLE):\n{locked_title}\n\n"
                            f"📊 THỐNG KÊ KỊCH BẢN (SAU CÂN ĐỘ DÀI & QA 2 VÒNG):\n"
                            f"- STAGE A: {count_a:,} | STAGE B: {count_b:,} | STAGE C: {count_c:,}\n"
                            f"- TỔNG CỘNG: {total_pure:,} ký tự\n\n"
                            f"{step6_out}\n"
                        )
                        master_seo_file.write_text(master_seo_content, encoding="utf-8")
                    else:
                        master_seo_content = master_seo_file.read_text(encoding="utf-8")

                    try:
                        session_leg.close_session_tab(keep_open=False)
                        session_leg = None
                    except Exception:
                        pass

                    from channels.padre_mx.backend.renderer import check_render_thumbnail_prerequisites

                    job_tm_leg = self._resolve_project_saved_thumb_mode(
                        ma_id=ma_id, idea=idea, fallback_thumb_mode=thumb_mode
                    )
                    final_proj_dir_leg = (
                        getattr(self, "final_video_dir", None) or self.projects_dir
                    ) / ma_id
                    preq_leg = check_render_thumbnail_prerequisites(
                        proj_dir=proj_dir,
                        final_proj_dir=final_proj_dir_leg,
                        proj_name=ma_id,
                        channel_key=channel_key_legacy,
                        thumb_mode=job_tm_leg,
                        require_main_thumb=True,
                    )
                    if not preq_leg.get("ok") and not self.should_stop:
                        try:
                            self.ensure_project_thumbnail_with_failover_sync(
                                ma_id=ma_id,
                                preferred_acc_id=preferred_acc_id,
                                exclude_accs=exclude_accs,
                                max_failover_rounds=2,
                                thumb_mode=job_tm_leg,
                                ai_provider=ai_provider,
                            )
                        except Exception as e_th_leg:
                            log_warn(
                                "SCRIPT",
                                f"[{ma_id}] Tạo ảnh bù sau sửa kịch bản cũ: {e_th_leg}",
                                project_id=ma_id,
                            )
                        preq_leg = check_render_thumbnail_prerequisites(
                            proj_dir=proj_dir,
                            final_proj_dir=final_proj_dir_leg,
                            proj_name=ma_id,
                            channel_key=channel_key_legacy,
                            thumb_mode=job_tm_leg,
                            require_main_thumb=True,
                        )

                    preq_render_leg = check_render_thumbnail_prerequisites(
                        proj_dir=proj_dir,
                        final_proj_dir=final_proj_dir_leg,
                        proj_name=ma_id,
                        channel_key=channel_key_legacy,
                        thumb_mode=job_tm_leg,
                        require_main_thumb=False,
                    )
                    thumb_files_leg = [
                        p
                        for p in (preq_leg.get("thumbnail_path"), preq_leg.get("green_path"))
                        if p
                    ]
                    has_th_leg = bool(preq_render_leg.get("ok"))
                    is_ready_leg = release_record.get("release_decision") == DECISION_READY

                    self._update_idea_record(
                        ma_id,
                        locked_title=locked_title,
                        pure_char_count=total_pure,
                        has_script=True,
                        has_seo=True,
                        has_thumbnail=bool(thumb_files_leg),
                        completed_parts_count=3,
                        missing_parts=[],
                        status="SCRIPT_DONE",
                        current_step=(
                            f"✅ Đã sửa xong kịch bản cũ ({total_pure:,} chữ) & ĐẠT QA 2 vòng"
                            if (is_ready_leg and has_th_leg)
                            else (
                                f"⛔ Đã sửa xong QA ({total_pure:,} chữ) nhưng thiếu THUMBNAIL-NENXANH.png — Chưa thể Render MP4"
                                if is_ready_leg
                                else f"⛔ Sửa kịch bản cũ chưa đạt QA: {'; '.join((release_record.get('reasons') or [])[:1])}"
                            )
                        ),
                    )
                    video_triggered_leg = False
                    if (
                        auto_produce_video
                        and not defer_video_handoff
                        and self.video_pipeline is not None
                        and is_ready_leg
                        and has_th_leg
                    ):
                        video_triggered_leg = self._enqueue_or_start_video_job(
                            ma_id=ma_id,
                            script_text=full_clean_script,
                            seo_text=master_seo_content,
                            video_settings=video_settings,
                            voice_only=voice_only,
                            thumb_mode=job_tm_leg,
                        )
                    completed_ok_leg = True
                    return {
                        "success": is_ready_leg,
                        "ma_id": ma_id,
                        "locked_title": locked_title,
                        "pure_char_count": total_pure,
                        "project_dir": str(proj_dir),
                        "renders_dir": str(renders_dir),
                        "script_path": str(proj_dir / "script_clean.txt"),
                        "seo_path": str(master_seo_file),
                        "thumbnails": thumb_files_leg,
                        "video_triggered": video_triggered_leg,
                        "repaired_existing_script": True,
                        "release_decision": release_record.get("release_decision"),
                    }
                finally:
                    if session_leg is not None:
                        try:
                            session_leg.close_session_tab(keep_open=not completed_ok_leg)
                        except Exception:
                            pass

        # ======================================================================
        # TRƯỜNG HỢP CHƯA CÓ KỊCH BẢN -> MỞ CHROME AI (CHATGPT / GEMINI / HYBRID) CHẠY STEP 2 -> STEP 7
        # ======================================================================
        provider_norm = normalize_ai_provider(ai_provider)
        if preferred_acc_id:
            script_provider = _infer_provider_from_acc_id(
                preferred_acc_id, fallback=provider_norm
            )
        elif provider_norm == "gemini_web":
            script_provider = "gemini_web"
        elif provider_norm == "hybrid_gemini_chatgpt":
            gem_logged_hyb, _ = get_provider_logged_accounts("gemini_web", force_refresh=False)
            script_provider = "gemini_web" if gem_logged_hyb else "chatgpt_web"
        else:
            script_provider = "chatgpt_web"

        if provider_norm == "hybrid_gemini_chatgpt":
            gpt_logged_hyb, _ = get_provider_logged_accounts("chatgpt_web", force_refresh=False)
            image_provider = "chatgpt_web" if gpt_logged_hyb else "gemini_web"
        else:
            image_provider = script_provider

        provider_label = (
            "Gemini Web (Pro/Fast)"
            if script_provider == "gemini_web"
            else "ChatGPT Web (Medium)"
        )
        if provider_norm == "hybrid_gemini_chatgpt":
            provider_label = f"Hybrid ({'Gemini' if script_provider == 'gemini_web' else 'ChatGPT'} KB + {'ChatGPT' if image_provider == 'chatgpt_web' else 'Gemini'} Ảnh)"
        session = None

        try:
            session = create_web_ai_session(
                script_provider,
                project_id=ma_id,
                acc_id=preferred_acc_id,
                exclude_accs=exclude_accs,
            )
            self._update_idea_record(
                ma_id,
                status="RUNNING",
                ai_provider=provider_norm,
                current_step=f"Đang mở phiên {provider_label}...",
            )
            self._emit(
                status="running",
                current_ma_id=ma_id,
                current_step=f"Khởi tạo {provider_label}",
                progress=5.0,
                message=f"[{ma_id}] Đang kết nối {provider_label} trên {session.cfg['label']} (Cổng {session.port})...",
            )

            if not session.open_session_tab():
                if script_provider == "gemini_web":
                    raise GeminiChatTabOpenError(
                        session.acc_id,
                        f"Không mở được khung chat Gemini trên {session.cfg['label']} (Cổng {session.port}). "
                        f"Hãy bấm mở {session.cfg['label']} trên thanh Gemini để đăng nhập Google trước!",
                    )
                raise ChatTabOpenError(
                    session.acc_id,
                    f"Không mở được khung chat trên {session.cfg['label']} (Cổng {session.port}). "
                    f"Hãy bấm mở {session.cfg['label']} trên thanh điều khiển để đăng nhập ChatGPT!",
                )

            # ------------------------------------------------------------------
            # NEW CHAT #1: CHẠY SKILL 01 (TIÊU ĐỀ) HOẶC DÙNG TRỰC TIẾP TIÊU ĐỀ GỐC -> SKILL 02 (GIÀN Ý 7 PHẦN)
            # ------------------------------------------------------------------
            should_use_orig_title = (
                bool(use_original_title)
                if use_original_title is not None
                else bool(idea.get("use_original_title", False))
            )
            if use_original_title is not None and bool(idea.get("use_original_title", False)) != should_use_orig_title:
                idea["use_original_title"] = should_use_orig_title
                self._update_idea_record(ma_id, use_original_title=should_use_orig_title)

            step2_file = proj_dir / "step2_title_thumbnail.txt"
            ran_skill01_in_chat1 = False

            if should_use_orig_title:
                orig_title_clean = (
                    idea.get("draft_title_ja")
                    or idea.get("locked_title")
                    or f"Dự án Mexico #{ma_id}"
                ).strip()
                locked_title = orig_title_clean
                step2_out = (
                    "================================================================================\n"
                    "📌 CHẾ ĐỘ SỬ DỤNG TIÊU ĐỀ GỐC (BỎ QUA SKILL 01 — KHÓA TRỰC TIẾP TIÊU ĐỀ GỐC)\n"
                    "================================================================================\n"
                    f"LOCKED_TITLE: {locked_title}\n"
                    f"CURRENT_FINAL_TITLE: {locked_title}\n"
                    f"USE_ORIGINAL_TITLE: YES\n"
                    f"STEP3_HANDOFF: Tạo trực tiếp Giàn ý 7 Phần (Skill 02) từ Tiêu đề gốc đã khóa.\n"
                )
                step2_file.write_text(step2_out, encoding="utf-8")
                self._update_idea_record(
                    ma_id,
                    locked_title=locked_title,
                    use_original_title=True,
                    current_step="📌 Đã khóa Tiêu đề gốc (Bỏ qua Skill 01) -> Chạy thẳng Skill 02 (Giàn ý 7 Phần)",
                )
                self._emit(
                    current_step="New Chat #1 — Bỏ qua Skill 01 (Dùng Tiêu đề gốc) -> Vào thẳng Skill 02",
                    progress=20.0,
                    message=f"[{ma_id}] 📌 Chế độ TIÊU ĐỀ GỐC: Bỏ qua Skill 01, khóa trực tiếp tiêu đề gốc «{locked_title[:65]}...» và chuyển thẳng vào tạo Giàn ý 7 Phần (Skill 02)!",
                )
            else:
                step2_valid = False
                if (
                    step2_file.exists()
                    and step2_file.stat().st_size > 2500
                    and not force_rewrite_script
                ):
                    try:
                        s2_probe = step2_file.read_text(encoding="utf-8", errors="ignore")
                        if "USE_ORIGINAL_TITLE: YES" not in s2_probe and any(
                            k in s2_probe.upper()
                            for k in (
                                "LOCKED_TITLE",
                                "TITLE MATRIX",
                                "THUMBNAIL",
                                "STEP 2",
                                "STEP3_HANDOFF",
                            )
                        ):
                            step2_out = s2_probe
                            step2_valid = True
                        else:
                            step2_file.unlink(missing_ok=True)
                    except Exception:
                        pass
                elif step2_file.exists() and step2_file.stat().st_size <= 2500:
                    try:
                        step2_file.unlink(missing_ok=True)
                    except Exception:
                        pass

                if step2_valid:
                    self._emit(
                        current_step="New Chat #1 — Skill 01: Tiêu đề & Thumbnail",
                        progress=16.0,
                        message=f"[{ma_id}] ♻️ Khôi phục kết quả Skill 01 có sẵn ({len(step2_out):,} ký tự)...",
                    )
                else:
                    # open_session_tab() ở trên đã mở sẵn New Chat #1 cho Skill 01 & Skill 02
                    self._update_idea_record(
                        ma_id,
                        current_step="New Chat #1 (Skill 01): Khóa Tiêu đề & 6 dòng chữ Thumbnail",
                    )
                    self._emit(
                        current_step="New Chat #1 — Skill 01: Tiêu đề & Thumbnail",
                        progress=10.0,
                        message=f"[{ma_id}] 💬 [New Chat #1 — Skill 01] Đang tạo 5 Tiêu đề es-MX + Khóa LOCKED_TITLE + 6 dòng chữ Thumbnail...",
                    )
                    step2_prompt = build_step2_prompt_from_idea(
                        idea, self.get_step2_template()
                    )
                    (proj_dir / "step2_prompt_sent.txt").write_text(
                        step2_prompt, encoding="utf-8"
                    )

                    step2_out = session.send_prompt_and_wait(
                        step2_prompt,
                        step_label="STEP_2",
                        timeout_sec=600,
                        progress_cb=lambda st, ch: self._emit(
                            message=f"[{ma_id}] [New Chat #1 — Skill 01] Đang phản hồi ({ch:,} ký tự)..."
                        ),
                        should_stop_cb=lambda: self.should_stop,
                    )
                    step2_file.write_text(step2_out, encoding="utf-8")
                    ran_skill01_in_chat1 = True

                locked_title = extract_locked_title_from_step2(
                    step2_out, fallback_title=idea.get("draft_title_ja", "")
                )
                self._update_idea_record(
                    ma_id,
                    locked_title=locked_title,
                    current_step="New Chat #1: Xong Skill 01 -> Tiếp tục chạy Skill 02 (Giàn ý 7 Phần)",
                )
                self._emit(
                    progress=20.0,
                    message=f"[{ma_id}] ✅ Skill 01 xong! LOCKED_TITLE: {locked_title[:55]}...",
                )

            # --- Vẫn trên New Chat #1: Chạy tiếp Skill 02 (Giàn ý 7 Phần) ---
            step3_file = proj_dir / "step3_architecture.txt"
            part_a_precheck = proj_dir / "part_a.txt"
            has_existing_parts = (
                not force_rewrite_script
                and part_a_precheck.exists()
                and part_a_precheck.stat().st_size > 15000
            )
            step3_valid = False
            if (
                step3_file.exists()
                and (step3_file.stat().st_size > 2500 or has_existing_parts)
                and not force_rewrite_script
            ):
                try:
                    s3_probe = step3_file.read_text(encoding="utf-8", errors="ignore")
                    if has_existing_parts or any(
                        k in s3_probe.upper()
                        for k in (
                            "STORY BIBLE",
                            "SCENE",
                            "PART_A",
                            "PART A",
                            "PART 1",
                            "LOGIC LEDGER",
                            "APPROVED_FOR_DRAFTING",
                        )
                    ):
                        step3_out = s3_probe
                        step3_valid = True
                    else:
                        step3_file.unlink(missing_ok=True)
                except Exception:
                    pass
            elif (
                step3_file.exists()
                and step3_file.stat().st_size <= 2500
                and not has_existing_parts
            ):
                try:
                    step3_file.unlink(missing_ok=True)
                except Exception:
                    pass

            if step3_valid:
                self._emit(
                    current_step="New Chat #1 — Skill 02: Giàn ý 7 Phần",
                    progress=30.0,
                    message=f"[{ma_id}] ♻️ Khôi phục kết quả Skill 02 có sẵn ({len(step3_out):,} ký tự)...",
                )
            else:
                # KHÔNG gọi start_fresh_chat: Chạy Skill 02 ngay trong cùng New Chat #1 với Skill 01!
                self._update_idea_record(
                    ma_id,
                    current_step="New Chat #1 (Skill 02): Thiết kế Giàn ý 7 Phần & Canon Continuity",
                )
                self._emit(
                    current_step="New Chat #1 — Skill 02: Giàn ý 7 Phần",
                    progress=24.0,
                    message=f"[{ma_id}] 💬 [New Chat #1 — Skill 02] Đang thiết kế Giàn ý 7 Phần ([PART 1]..[PART 7]) ngay trên cùng đoạn chat...",
                )
                step3_prompt = self._build_step3_prompt(
                    ma_id,
                    locked_title,
                    step2_context=step2_out,
                    in_same_chat=ran_skill01_in_chat1,
                )
                if should_use_orig_title:
                    try:
                        (proj_dir / "step2_prompt_sent.txt").write_text(
                            step3_prompt, encoding="utf-8"
                        )
                    except Exception:
                        pass
                step3_out = session.send_prompt_and_wait(
                    step3_prompt,
                    step_label="STEP_3",
                    timeout_sec=600,
                    progress_cb=lambda st, ch: self._emit(
                        message=f"[{ma_id}] [New Chat #1 — Skill 02] Đang lập Giàn ý 7 Phần ({ch:,} ký tự)..."
                    ),
                    should_stop_cb=lambda: self.should_stop,
                )
                step3_file.write_text(step3_out, encoding="utf-8")

            # Gemini có lúc viết dở dàn ý rồi bắt đầu lại bằng truyện khác trong cùng câu trả lời -> chỉ giữ bản cuối đủ 7 Part.
            step3_clean, dropped_chars = drop_restarted_outline(
                self._get_idea_channel_key(ma_id=ma_id, idea=idea), step3_out
            )
            if dropped_chars > 0:
                step3_out = step3_clean
                step3_file.write_text(step3_out, encoding="utf-8")
                log_warn(
                    "SCRIPT",
                    f"[{ma_id}] 🧹 Dàn ý bị AI viết lại từ đầu giữa chừng -> Đã bỏ bản dở ({dropped_chars:,} ký tự), chỉ giữ bản cuối đủ 7 Part.",
                    project_id=ma_id,
                )

            # ------------------------------------------------------------------
            # NEW CHAT #2: CHẠY SKILL 03 STAGE A + STAGE B + STAGE C TRÊN CÙNG 1 ĐOẠN CHAT
            # - STAGE A (`part_a.txt`): `[PART 1]` + `[PART 2]` (20.000–24.000 ký tự, target 22.000)
            # - STAGE B (`part_b.txt`): `[PART 3]` + `[PART 4]` + `[PART 5]` (30.000–35.000 ký tự, target 32.500)
            # - STAGE C (`part_c.txt`): `[PART 6]` + `[PART 7]` (20.000–25.000 ký tự, target 22.500)
            # - Tổng 7 Parts: 70.000–80.000 ký tự `es-MX`.
            # ------------------------------------------------------------------
            channel_key_script = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
            script_profile = get_script_length_profile(channel_key_script)
            script_language = script_profile["language"]
            stage_a_cfg = script_profile["stages"]["A"]
            stage_b_cfg = script_profile["stages"]["B"]
            stage_c_cfg = script_profile["stages"]["C"]
            min_a, max_a, target_a = stage_a_cfg["min"], stage_a_cfg["max"], stage_a_cfg["target"]
            min_b, max_b, target_b = stage_b_cfg["min"], stage_b_cfg["max"], stage_b_cfg["target"]
            min_c, max_c, target_c = stage_c_cfg["min"], stage_c_cfg["max"], stage_c_cfg["target"]

            part_a_file = proj_dir / "part_a.txt"
            part_b_file = proj_dir / "part_b.txt"
            part_c_file = proj_dir / "part_c.txt"
            clean_script_file = proj_dir / "script_clean.txt"
            pmx_full_script_file = proj_dir / "PMX_FULL_SCRIPT.txt"

            # Ngưỡng chấp nhận khôi phục Stage đã viết sẵn
            accept_a = stage_a_cfg["accept"]
            accept_b = stage_b_cfg["accept"]
            accept_c = stage_c_cfg["accept"]

            need_write_a = force_rewrite_script or not (
                part_a_file.exists()
                and pure_char_count(
                    part_a_file.read_text(encoding="utf-8", errors="ignore")
                )
                >= accept_a
            )
            need_write_b = force_rewrite_script or not (
                part_b_file.exists()
                and pure_char_count(
                    part_b_file.read_text(encoding="utf-8", errors="ignore")
                )
                >= accept_b
            )
            need_write_c = force_rewrite_script or not (
                part_c_file.exists()
                and pure_char_count(
                    part_c_file.read_text(encoding="utf-8", errors="ignore")
                )
                >= accept_c
            )

            # Nếu phải viết bất kỳ Stage nào còn thiếu, xóa file script_clean.txt và báo cáo Step 5/6 cũ của bản thiếu trước đó
            if need_write_a or need_write_b or need_write_c:
                for stale_f in (
                    clean_script_file,
                    pmx_full_script_file,
                    proj_dir / "step5_audit_report.txt",
                    proj_dir / "QA_RELEASE.json",
                    proj_dir / "PMX_QA_ROUND1_LOGIC.md",
                    proj_dir / "PMX_QA_ROUND2_QUALITY.md",
                    proj_dir / "PMX_QA_FINAL.md",
                    proj_dir / "step6_seo_pack.txt",
                    proj_dir / "PMX_SEO_PACK.md",
                    proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                ):
                    if stale_f.exists():
                        try:
                            stale_f.unlink()
                        except Exception:
                            pass

            chat2_writer_opened = False

            # --- 4.1: STAGE A ([PART 1] & [PART 2]) ---
            if not need_write_a:
                part_a_clean = ensure_part_headings_for_stage(
                    part_a_file.read_text(encoding="utf-8", errors="ignore"), "A"
                )
                count_a = pure_char_count(part_a_clean)
                self._emit(
                    progress=42.0,
                    message=f"[{ma_id}] ♻️ Khôi phục STAGE A ([PART 1]–[PART 2]: {count_a:,} ký tự) -> Chuyển sang kiểm tra STAGE B...",
                )
            else:
                session.start_fresh_chat("NEW_CHAT_2_SKILL_03_WRITER")
                chat2_writer_opened = True
                self._update_idea_record(
                    ma_id,
                    has_script=False,
                    status="RUNNING",
                    current_step=f"New Chat #2 (Skill 03 Stage A): Đang viết [PART 1] & [PART 2] ({min_a:,}–{max_a:,} chữ)...",
                )
                part_a_clean = self._write_part_with_length_gate(
                    session,
                    ma_id,
                    "A",
                    locked_title,
                    min_a,
                    max_a,
                    target_a,
                    base_progress=34.0,
                    step3_context=step3_out,
                    prev_part_tail="",
                    min_acceptable_chars=accept_a,
                    in_same_writer_chat=False,
                )
                part_a_clean = self._condense_stage_in_writer_chat(
                    session, ma_id, channel_key_script, "A", part_a_clean
                )
                part_a_file.write_text(part_a_clean, encoding="utf-8")
                count_a = pure_char_count(part_a_clean)

            handoff_a = self._extract_stage_handoff_state(part_a_clean, "A", count_a)
            min_b_dyn, max_b_dyn, target_b_dyn, dyn_note_b = self._recalibrate_next_stage_budget(
                channel_key_script, "B", count_a
            )

            self._update_idea_record(
                ma_id,
                pure_char_count=count_a,
                has_script=False,
                completed_parts_count=1,
                missing_parts=["B", "C"],
                current_step=f"New Chat #2: Xong STAGE A ([PART 1]–[PART 2]: {count_a:,} chữ) -> Tiếp tục STAGE B ({min_b_dyn:,}–{max_b_dyn:,})...",
            )

            # --- 4.2: STAGE B ([PART 3], [PART 4] & [PART 5]) ---
            if not need_write_b:
                part_b_clean = ensure_part_headings_for_stage(
                    part_b_file.read_text(encoding="utf-8", errors="ignore"), "B"
                )
                count_b = pure_char_count(part_b_clean)
                self._emit(
                    progress=58.0,
                    message=f"[{ma_id}] ♻️ Khôi phục STAGE B ([PART 3]–[PART 5]: {count_b:,} ký tự) -> Chuyển sang kiểm tra STAGE C...",
                )
            else:
                reuse_chat2_for_b = chat2_writer_opened
                if not chat2_writer_opened:
                    session.start_fresh_chat("NEW_CHAT_2_SKILL_03_WRITER")
                    chat2_writer_opened = True
                self._update_idea_record(
                    ma_id,
                    has_script=False,
                    status="RUNNING",
                    current_step=f"New Chat #2 (Skill 03 Stage B): Đang viết nối tiếp [PART 3]–[PART 5] (Đã có {count_a:,} chữ, mục tiêu Stage B {min_b_dyn:,}–{max_b_dyn:,})...",
                )
                part_b_clean = self._write_part_with_length_gate(
                    session,
                    ma_id,
                    "B",
                    locked_title,
                    min_b_dyn,
                    max_b_dyn,
                    target_b_dyn,
                    base_progress=50.0,
                    step3_context=step3_out,
                    prev_part_tail=part_a_clean[-1200:],
                    min_acceptable_chars=accept_b,
                    in_same_writer_chat=reuse_chat2_for_b,
                    stage_handoff=handoff_a,
                    dynamic_budget_note=dyn_note_b,
                )
                part_b_clean = self._condense_stage_in_writer_chat(
                    session, ma_id, channel_key_script, "B", part_b_clean
                )
                part_b_file.write_text(part_b_clean, encoding="utf-8")
                count_b = pure_char_count(part_b_clean)

            handoff_b = self._extract_stage_handoff_state(
                part_b_clean, "B", count_a + count_b
            )
            min_c_dyn, max_c_dyn, target_c_dyn, dyn_note_c = self._recalibrate_next_stage_budget(
                channel_key_script, "C", count_a + count_b
            )

            self._update_idea_record(
                ma_id,
                pure_char_count=count_a + count_b,
                has_script=False,
                completed_parts_count=2,
                missing_parts=["C"],
                current_step=f"New Chat #2: Xong STAGE A+B ([PART 1]–[PART 5]: {count_a + count_b:,} chữ) -> Tiếp tục STAGE C ({min_c_dyn:,}–{max_c_dyn:,})...",
            )

            # --- 4.3: STAGE C ([PART 6] & [PART 7]) ---
            if not need_write_c:
                part_c_clean = ensure_part_headings_for_stage(
                    part_c_file.read_text(encoding="utf-8", errors="ignore"), "C"
                )
                count_c = pure_char_count(part_c_clean)
            else:
                reuse_chat2_for_c = chat2_writer_opened
                if not chat2_writer_opened:
                    session.start_fresh_chat("NEW_CHAT_2_SKILL_03_WRITER")
                    chat2_writer_opened = True
                self._update_idea_record(
                    ma_id,
                    has_script=False,
                    status="RUNNING",
                    current_step=f"New Chat #2 (Skill 03 Stage C): Đang viết nối tiếp [PART 6]–[PART 7] (Đã có {count_a + count_b:,} chữ, mục tiêu Stage C {min_c_dyn:,}–{max_c_dyn:,})...",
                )
                part_c_clean = self._write_part_with_length_gate(
                    session,
                    ma_id,
                    "C",
                    locked_title,
                    min_c_dyn,
                    max_c_dyn,
                    target_c_dyn,
                    base_progress=64.0,
                    step3_context=step3_out,
                    prev_part_tail=part_b_clean[-1200:],
                    min_acceptable_chars=accept_c,
                    in_same_writer_chat=reuse_chat2_for_c,
                    stage_handoff=f"{handoff_a}\n{handoff_b}".strip(),
                    dynamic_budget_note=dyn_note_c,
                )
                part_c_clean = self._condense_stage_in_writer_chat(
                    session, ma_id, channel_key_script, "C", part_c_clean
                )
                part_c_file.write_text(part_c_clean, encoding="utf-8")
                count_c = pure_char_count(part_c_clean)

            # Chuẩn hóa 7 nhãn [PART 1]..[PART 7] cho PMX_FULL_SCRIPT.txt và tạo bản sạch cho TTS/Video
            part_a_headed = ensure_part_headings_for_stage(part_a_clean, "A")
            part_b_headed = ensure_part_headings_for_stage(part_b_clean, "B")
            part_c_headed = ensure_part_headings_for_stage(part_c_clean, "C")
            part_a_file.write_text(part_a_headed, encoding="utf-8")
            part_b_file.write_text(part_b_headed, encoding="utf-8")
            part_c_file.write_text(part_c_headed, encoding="utf-8")

            count_a = pure_char_count(part_a_headed)
            count_b = pure_char_count(part_b_headed)
            count_c = pure_char_count(part_c_headed)

            # CHỐT CHẶN NGHIÊM NGẶT: Cả 3 Stage A, B, C phải đủ chuẩn mới được ghép
            if count_a < accept_a or count_b < accept_b or count_c < accept_c:
                raise RuntimeError(
                    f"[{ma_id}] Kịch bản chưa đủ 3 Stage hợp lệ (A={count_a:,}, B={count_b:,}, C={count_c:,}). "
                    f"Không cho phép đánh dấu hoàn tất!"
                )

            script_part_files = {"A": part_a_file, "B": part_b_file, "C": part_c_file}
            stage_texts = {"A": part_a_headed, "B": part_b_headed, "C": part_c_headed}
            stage_texts, machine_gate = self._enforce_script_length(
                session,
                ma_id,
                channel_key_script,
                locked_title,
                stage_texts,
                step3_out,
                script_part_files,
                max_rounds=8,
            )
            part_a_headed = stage_texts["A"]
            part_b_headed = stage_texts["B"]
            part_c_headed = stage_texts["C"]
            count_a = pure_char_count(part_a_headed)
            count_b = pure_char_count(part_b_headed)
            count_c = pure_char_count(part_c_headed)

            pmx_full_script = assemble_stages(stage_texts)
            pmx_full_script_file.write_text(pmx_full_script, encoding="utf-8")

            full_clean_script, rem_full = self._sanitize_and_note_script_text(
                ma_id, pmx_full_script, source_label="FULL_SCRIPT"
            )
            total_pure = pure_char_count(full_clean_script)
            hard_floor = int(script_profile["hard_floor"])
            if total_pure < hard_floor:
                raise RuntimeError(
                    f"[{ma_id}] Tổng kịch bản 7 Part chỉ đạt {total_pure:,} ký tự (< {hard_floor:,} ký tự tối thiểu). "
                    f"Hệ thống từ chối đánh dấu hoàn tất để tránh kịch bản ngắn!"
                )

            # Ghi trạng thái chờ trước khi có script_clean để lỗi giữa chừng không thể lọt sang render.
            existing_release = read_script_release_record(proj_dir)
            audit_report_file = proj_dir / "step5_audit_report.txt"
            use_cached_audit = (
                audit_report_file.exists()
                and audit_report_file.stat().st_size > 500
                and (
                    existing_release is None
                    or (
                        existing_release.get("script_fingerprint")
                        == script_fingerprint(full_clean_script)
                        # Chỉ dùng lại kết quả kiểm định ĐẠT; kết luận "chưa đạt" thì phải kiểm định + sửa lại
                        and existing_release.get("release_decision") == DECISION_READY
                    )
                )
            )
            if not use_cached_audit:
                write_script_release_record(
                    proj_dir,
                    build_pending_release_record(
                        channel_key_script,
                        full_clean_script,
                        "Đang chờ kiểm định",
                    ),
                )

            clean_script_file.write_text(full_clean_script, encoding="utf-8")
            self._update_idea_record(
                ma_id,
                pure_char_count=total_pure,
                has_script=True,
                completed_parts_count=3,
                missing_parts=[],
                status="RUNNING",
                current_step=f"📝 Đã ghép 7 Parts ({total_pure:,} ký tự {script_language}) — Đang kiểm định, sửa lỗi & làm SEO (chưa xong)...",
            )
            self._emit(
                progress=74.0,
                message=f"[{ma_id}] 📝 [New Chat #2] Đã ghép 7 Parts: STAGE A ({count_a:,}) + STAGE B ({count_b:,}) + STAGE C ({count_c:,}) = {total_pure:,} ký tự -> Tiếp tục kiểm định, sửa lỗi và làm SEO (CHƯA XONG)...",
            )

            # ------------------------------------------------------------------
            # NEW CHAT #3: CHẠY SKILL 04 VÒNG 1 VÀ SKILL 04 VÒNG 2 TRÊN CÙNG 1 ĐOẠN CHAT
            # - VÒNG 1 (ROUND 1): KIỂM ĐỊNH LOGIC, TÍNH LIÊN TỤC, PHÁP LÝ & CHÍNH TẢ `es-MX` + REPAIR 1
            # - VÒNG 2 (ROUND 2): KIỂM ĐỊNH CHẤT LƯỢNG TỔNG THỂ, NHỊP ĐIỆU & GIỌNG ĐỌC TTS + REPAIR 2
            # ------------------------------------------------------------------
            step5_file = proj_dir / "step5_audit_report.txt"
            r1_file = proj_dir / "PMX_QA_ROUND1_LOGIC.md"
            r2_file = proj_dir / "PMX_QA_ROUND2_QUALITY.md"
            final_qa_file = proj_dir / "PMX_QA_FINAL.md"
            step5_out = ""
            release_record = existing_release
            if use_cached_audit:
                step5_out = step5_file.read_text(encoding="utf-8")
                self._emit(
                    current_step="New Chat #3 — Skill 04 Vòng 1 & Vòng 2",
                    progress=84.0,
                    message=f"[{ma_id}] ♻️ Khôi phục báo cáo kiểm định có sẵn ({len(step5_out):,} ký tự)...",
                )
            else:
                if machine_gate["passed"]:
                    audit_result = self._run_script_audit_rounds(
                        session,
                        ma_id,
                        channel_key_script,
                        locked_title,
                        stage_texts,
                        step3_out,
                        script_part_files,
                        {"r1": r1_file, "r2": r2_file, "final": final_qa_file},
                    )
                else:
                    audit_result = {
                        "stages": dict(stage_texts),
                        "verdict": None,
                        "error": "",
                        "applied": 0,
                        "failed": [],
                        "final_verify_ran": False,
                        "report": "",
                    }
                stage_texts = audit_result["stages"]
                part_a_headed = stage_texts["A"]
                part_b_headed = stage_texts["B"]
                part_c_headed = stage_texts["C"]
                count_a = pure_char_count(part_a_headed)
                count_b = pure_char_count(part_b_headed)
                count_c = pure_char_count(part_c_headed)
                step5_out = audit_result["report"]
                if step5_out:
                    step5_file.write_text(step5_out, encoding="utf-8")

                # Đồng bộ lại PMX_FULL_SCRIPT.txt (có [PART 1]..[PART 7]) và script_clean.txt (đã xóa [PART 1]..[PART 7] cho TTS/Video)
                pmx_full_script = assemble_stages(stage_texts)
                pmx_full_script_file.write_text(pmx_full_script, encoding="utf-8")
                full_clean_script, post_s5_rem = self._sanitize_and_note_script_text(
                    ma_id, pmx_full_script, source_label="STEP5_FINAL_GATE"
                )
                total_pure = pure_char_count(full_clean_script)
                (proj_dir / "script_clean.txt").write_text(
                    full_clean_script, encoding="utf-8"
                )
                self._update_idea_record(ma_id, pure_char_count=total_pure)

                machine_gate = run_machine_script_gate(
                    pmx_full_script, channel_key_script, self.root_dir
                )
                release_record = decide_script_release(
                    channel_key_script,
                    full_clean_script,
                    machine_gate,
                    audit_result["verdict"],
                    audit_error=audit_result["error"],
                    patches_applied=int(audit_result["applied"]),
                    patches_failed=audit_result["failed"],
                    final_verify_ran=bool(audit_result["final_verify_ran"]),
                )
                write_script_release_record(proj_dir, release_record)
                if release_record["release_decision"] == DECISION_READY:
                    self._emit(
                        message=f"[{ma_id}] ✅ Kịch bản đạt kiểm định, được phép render ({total_pure:,} ký tự)."
                    )
                else:
                    blocked_reason = "; ".join(release_record["reasons"][:2])
                    self._update_idea_record(
                        ma_id, current_step=f"⛔ Chưa đạt QA: {blocked_reason[:90]}"
                    )
                    self._emit(
                        message=f"[{ma_id}] ⛔ Kịch bản chưa đạt kiểm định ({release_record['release_decision']}): {blocked_reason}"
                    )

            # Lưu hồ sơ V4.0 (STORY_BLUEPRINT_V4.json, LEDGER_C.json, QA_FINAL_V4.json) & đăng ký vào PADRE_MX_PROJECT_MEMORY_V4.json
            try:
                self._save_v4_project_artifacts_and_memory(
                    ma_id=ma_id,
                    proj_dir=proj_dir,
                    locked_title=locked_title,
                    idea=idea,
                    step2_out=step2_out,
                    step3_out=step3_out,
                    pmx_full_script=pmx_full_script,
                    total_pure=total_pure,
                    release_record=release_record,
                )
            except Exception as e_v4:
                log_warn(
                    "SCRIPT",
                    f"[{ma_id}] Không lưu được hồ sơ V4: {e_v4}",
                    project_id=ma_id,
                )

            # ------------------------------------------------------------------
            # NEW CHAT #4: CHẠY SKILL 05 (SEO `es-MX`) VÀ VẼ THUMBNAIL TRÊN CÙNG 1 ĐOẠN CHAT
            # ------------------------------------------------------------------
            step6_file = proj_dir / "seo_publish_pack.txt"
            pmx_seo_file = proj_dir / "PMX_SEO_PACK.md"
            chat4_seo_thumb_opened = False
            try:
                if (
                    step6_file.exists()
                    and step6_file.stat().st_size > 300
                    and "BLOCKED" not in step6_file.read_text(encoding="utf-8")[:400]
                ):
                    step6_out = step6_file.read_text(encoding="utf-8")
                    self._emit(
                        current_step="New Chat #4 — Skill 05: SEO es-MX & Thumbnail Prompts",
                        progress=89.0,
                        message=f"[{ma_id}] ♻️ Khôi phục gói SEO Skill 05 có sẵn ({len(step6_out):,} ký tự)...",
                    )
                else:
                    session.start_fresh_chat(
                        "NEW_CHAT_4_SKILL_05_SEO_AND_THUMB",
                        lock_thinking_medium=True,
                        thinking_effort="fast",
                    )
                    chat4_seo_thumb_opened = True
                    self._update_idea_record(
                        ma_id,
                        current_step="New Chat #4 (Skill 05): Đang xuất gói SEO es-MX & Prompt 2 Ảnh Thumbnail 80/20",
                    )
                    self._emit(
                        current_step="New Chat #4 — Skill 05: SEO es-MX & Thumbnail Prompts",
                        progress=86.0,
                        message=f"[{ma_id}] 💬 [New Chat #4 — Skill 05] Đang xuất Title, Description, Tags es-MX & Prompt THUMBNAIL.png + THUMBNAIL-NENXANH.png...",
                    )
                    script_excerpt = (
                        (
                            full_clean_script[:2000]
                            + "\n...\n"
                            + full_clean_script[-1200:]
                        )
                        if len(full_clean_script) > 3500
                        else full_clean_script
                    )
                    step6_prompt = self._build_step6_seo_prompt(
                        ma_id,
                        locked_title,
                        total_pure,
                        step2_context=step2_out,
                        script_excerpt=script_excerpt,
                    )
                    step6_out = session.send_prompt_and_wait(
                        step6_prompt,
                        step_label="STEP_6",
                        timeout_sec=360,
                        progress_cb=lambda st, ch: self._emit(
                            message=f"[{ma_id}] [New Chat #4 — Skill 05] Đang tạo gói SEO es-MX & Prompt Thumbnail ({ch:,} ký tự)..."
                        ),
                        should_stop_cb=lambda: self.should_stop,
                        thinking_effort="fast",
                    )
                    step6_file.write_text(step6_out, encoding="utf-8")
                    pmx_seo_file.write_text(step6_out, encoding="utf-8")
            except Exception as e_s6:
                if self.should_stop:
                    raise
                self._emit(
                    message=f"[{ma_id}] ⚠️ Skill 05 (SEO) phản hồi chậm ({e_s6}) -> Tự động tổng hợp gói SEO es-MX chuẩn từ dữ liệu Step 1/2 để không dừng tiến trình!"
                )
                step6_out = self._build_fallback_seo_pack(
                    ma_id, locked_title, total_pure, idea, step2_out
                )
                step6_file.write_text(step6_out, encoding="utf-8")
                pmx_seo_file.write_text(step6_out, encoding="utf-8")

            # Tạo file TỔNG HỢP SEO + TIÊU ĐỀ dễ đọc nhất cho người dùng trong thư mục dự án
            master_seo_file = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
            master_seo_content = (
                f"================================================================================\n"
                f"🎬 HỒ SƠ XUẤT BẢN YOUTUBE (PADRE MX V3.0) — MÃ DỰ ÁN: {ma_id}\n"
                f"================================================================================\n"
                f"📌 TIÊU ĐỀ CHÍNH THỨC ĐÃ KHÓA (CURRENT_FINAL_TITLE):\n{locked_title}\n\n"
                f"📝 TIÊU ĐỀ NHÁP BAN ĐẦU:\n{idea.get('draft_title_ja', '')}\n\n"
                f"📖 TÓM TẮT CỐT TRUYỆN:\n{idea.get('summary_vi', '')}\n\n"
                f"📊 THỐNG KÊ KỊCH BẢN 7 PHẦN (`[PART 1]`..`[PART 7]` — `es-MX`):\n"
                f"- STAGE A (`[PART 1]`–`[PART 2]`): {count_a:,} ký tự\n"
                f"- STAGE B (`[PART 3]`–`[PART 5]`): {count_b:,} ký tự\n"
                f"- STAGE C (`[PART 6]`–`[PART 7]`): {count_c:,} ký tự\n"
                f"- TỔNG CỘNG: {total_pure:,} ký tự (~{round(total_pure / 780)} phút giọng đọc es-MX)\n\n"
                f"================================================================================\n"
                f"🚀 GÓI SEO YOUTUBE `es-MX` & CẶP THUMBNAIL 80/20 (`THUMBNAIL.png` + `THUMBNAIL-NENXANH.png`)\n"
                f"================================================================================\n"
                f"{step6_out}\n\n"
                f"================================================================================\n"
                f"🎨 CHI TIẾT STEP 1/2 (5 CANDIDATE TITLES / WINNER LOCK)\n"
                f"================================================================================\n"
                f"{step2_out}\n"
            )
            master_seo_file.write_text(master_seo_content, encoding="utf-8")

            # --- Mở đoạn chat mới SẠCH để vẽ Thumbnail theo chế độ đã chọn (`both` hoặc `green_only`) ---
            # Ở chế độ Hybrid (Gemini viết KB + ChatGPT vẽ ảnh), chuyển sang provider vẽ ảnh chuyên biệt!
            job_tm_s7 = self._get_idea_thumb_mode(
                ma_id=ma_id, idea=idea, thumb_mode=thumb_mode
            )
            thumbnail_paths: List[str] = []
            if image_provider != script_provider:
                try:
                    session.close_session_tab(keep_open=False)
                except Exception:
                    pass
                try:
                    self._emit(
                        current_ma_id=ma_id,
                        current_step=f"STEP 7 — Chuyển sang {image_provider.upper()} vẽ Ảnh Thumbnail",
                        progress=92.0,
                        message=f"[{ma_id}] 🎨 [Chế độ Kết Hợp] Đã viết xong KB bằng {script_provider} -> Chuyển sang {image_provider} vẽ ảnh Thumbnail...",
                    )
                    thumbnail_paths = self.ensure_project_thumbnail_with_failover_sync(
                        ma_id=ma_id,
                        preferred_acc_id=None,
                        exclude_accs=set(),
                        max_failover_rounds=2,
                        thumb_mode=job_tm_s7,
                        ai_provider=provider_norm,
                    )
                except Exception as e_thumb_hyb:
                    if self.should_stop:
                        raise
                    self._emit(
                        message=f"[{ma_id}] ⚠️ Lỗi tạo Thumbnail ở chế độ kết hợp ({e_thumb_hyb})"
                    )
            else:
                try:
                    thumbnail_paths = self.generate_and_verify_three_thumbnails_sync(
                        session=session,
                        ma_id=ma_id,
                        locked_title=locked_title,
                        step2_out=step2_out,
                        step6_out=step6_out,
                        idea=idea,
                        proj_dir=proj_dir,
                        renders_dir=proj_dir,
                        reuse_current_chat=False,
                        max_attempts=3,
                        thumb_mode=job_tm_s7,
                    )
                except Exception as e_thumb:
                    if self.should_stop:
                        raise
                    self._emit(
                        message=f"[{ma_id}] ⚠️ Tạo Thumbnail trên {session.cfg['label']} gặp gián đoạn ({e_thumb}) -> Sẽ chuyển sang tài khoản dự phòng để tạo lại!"
                    )

            from channels.padre_mx.backend.renderer import check_render_thumbnail_prerequisites

            job_ck_s7 = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
            final_proj_dir_s7 = (
                getattr(self, "final_video_dir", None) or self.projects_dir
            ) / ma_id
            preq_after_s7 = check_render_thumbnail_prerequisites(
                proj_dir=proj_dir,
                final_proj_dir=final_proj_dir_s7,
                proj_name=ma_id,
                channel_key=job_ck_s7,
                thumb_mode=job_tm_s7,
                require_main_thumb=True,
            )

            # KIỂM TRA LẠI SAU KHI XONG: Nếu thiếu ảnh theo chế độ đã chọn -> Thử bù trên nick dự phòng (và dự phòng chéo sang ChatGPT nếu Gemini từ chối)
            if not preq_after_s7.get("ok") and not self.should_stop:
                missing_s7_str = ", ".join(
                    preq_after_s7.get("missing") or ["THUMBNAIL-NENXANH.png"]
                )
                self._emit(
                    current_ma_id=ma_id,
                    current_step=f"STEP 7 — Đổi sang nick dự phòng tạo bù {missing_s7_str}",
                    progress=95.0,
                    message=f"[{ma_id}] 🔄 Sau Step 7 còn thiếu {missing_s7_str} trên {session.cfg['label']} -> Đang chuyển sang tài khoản dự phòng (có dự phòng chéo)...",
                )
                try:
                    session.close_session_tab(keep_open=False)
                except Exception:
                    pass
                thumbnail_paths = self.ensure_project_thumbnail_with_failover_sync(
                    ma_id=ma_id,
                    preferred_acc_id=None,
                    exclude_accs={getattr(session, "acc_id", "")},
                    max_failover_rounds=2,
                    thumb_mode=job_tm_s7,
                    ai_provider=provider_norm,
                )
                preq_after_s7 = check_render_thumbnail_prerequisites(
                    proj_dir=proj_dir,
                    final_proj_dir=final_proj_dir_s7,
                    proj_name=ma_id,
                    channel_key=job_ck_s7,
                    thumb_mode=job_tm_s7,
                    require_main_thumb=True,
                )

            preq_render_s7 = check_render_thumbnail_prerequisites(
                proj_dir=proj_dir,
                final_proj_dir=final_proj_dir_s7,
                proj_name=ma_id,
                channel_key=job_ck_s7,
                thumb_mode=job_tm_s7,
                require_main_thumb=False,
            )
            thumbnail_paths = [
                p
                for p in (
                    preq_after_s7.get("thumbnail_path"),
                    preq_after_s7.get("green_path"),
                )
                if p
            ]
            has_all_thumbs_s7 = bool(preq_after_s7.get("ok"))
            has_render_thumbs_s7 = bool(preq_render_s7.get("ok"))
            missing_after_s7 = preq_render_s7.get("missing") or []
            # Kịch bản trượt cổng kiểm định (ví dụ sai độ dài) thì không được báo "Hoàn tất".
            qa_block_reason_s7 = ""
            try:
                rel_s7 = read_script_release_record(proj_dir) or {}
                if rel_s7 and rel_s7.get("release_decision") != DECISION_READY:
                    qa_block_reason_s7 = "; ".join(
                        str(x) for x in (rel_s7.get("reasons") or [])[:2]
                    ) or str(rel_s7.get("release_decision") or "")
            except Exception:
                qa_block_reason_s7 = ""

            self._update_idea_record(
                ma_id,
                has_seo=True,
                thumb_mode=job_tm_s7,
                has_thumbnail=bool(thumbnail_paths),
            )

            # ------------------------------------------------------------------
            # BƯỚC 8 (AUTO-HANDOFF): ĐẨY SANG TẠO VOICE / RENDER VIDEO (CHỈ CHẶN NẾU THIẾU THUMBNAIL-NENXANH.png KHI DÙNG NHÂN VẬT NỀN XANH)
            # ------------------------------------------------------------------
            video_triggered = False
            if (
                auto_produce_video
                and getattr(self, "live_auto_produce_video", True)
                and not defer_video_handoff
                and self.video_pipeline is not None
            ):
                if has_render_thumbs_s7:
                    self._emit(
                        current_step=(
                            "Auto-Handoff -> Tạo Voice GPU (Chưa Render)"
                            if voice_only
                            else "Auto-Handoff -> Render Video"
                        ),
                        progress=97.0,
                        message=(
                            f"[{ma_id}] 🎙️ Kịch bản ({total_pure:,} chữ), SEO & ảnh Render đã sẵn sàng! Đang đẩy sang tạo Voice GPU (Chưa Render MP4)..."
                            if voice_only
                            else f"[{ma_id}] 🚀 Kịch bản ({total_pure:,} chữ), SEO & ảnh Render đã sẵn sàng! Đang đẩy sang Render Video..."
                        ),
                    )
                    video_triggered = self._enqueue_or_start_video_job(
                        ma_id=ma_id,
                        script_text=full_clean_script,
                        seo_text=master_seo_content,
                        video_settings=video_settings,
                        voice_only=voice_only,
                        thumb_mode=job_tm_s7,
                    )
                else:
                    missing_lbl_s7 = ", ".join(missing_after_s7 or ["THUMBNAIL-NENXANH.png"])
                    self._update_idea_record(
                        ma_id,
                        status="SCRIPT_DONE",
                        has_script=True,
                        has_thumbnail=False,
                        current_step=f"⛔ Không render: Thiếu {missing_lbl_s7}",
                    )
                    self._emit(
                        current_ma_id=ma_id,
                        current_step=f"⛔ Chặn Render — Thiếu {missing_lbl_s7}",
                        progress=98.0 if self.is_running else 100.0,
                        message=f"[{ma_id}] ⛔ CHẶN RENDER MP4: Thiếu {missing_lbl_s7}. Hệ thống KHÔNG tiến hành render khi chưa có ảnh nhân vật nền xanh!",
                    )
            else:
                req_cnt_s7 = (
                    (1 if preq_render_s7.get("requires_main") else 0)
                    + (1 if preq_render_s7.get("requires_green") else 0)
                ) or 1
                self._update_idea_record(
                    ma_id,
                    status="SCRIPT_DONE",
                    has_script=True,
                    has_thumbnail=bool(thumbnail_paths),
                    current_step=(
                        f"⛔ Kịch bản chưa đạt kiểm định ({qa_block_reason_s7[:80]}) — Bấm Viết lại"
                        if qa_block_reason_s7
                        else (
                            f"📝 Đã xong Kịch bản ({total_pure:,} chữ) & {len(thumbnail_paths)}/{req_cnt_s7} Ảnh — Sẵn sàng Render MP4"
                            if has_render_thumbs_s7
                            else f"⛔ Đã xong Kịch bản nhưng thiếu {', '.join(missing_after_s7)} — Chưa thể Render MP4"
                        )
                    ),
                )

            if qa_block_reason_s7 and not video_triggered:
                self._emit(
                    status="running" if self.is_running else "completed",
                    current_ma_id=ma_id,
                    current_step=f"⛔ {ma_id}: Kịch bản chưa đạt kiểm định",
                    progress=98.0 if self.is_running else 100.0,
                    message=(
                        f"[{ma_id}] ⚠️ Đã có SEO + {len(thumbnail_paths)} Ảnh nhưng kịch bản ({total_pure:,} chữ) CHƯA ĐẠT kiểm định: "
                        f"{qa_block_reason_s7} -> Không render. Hãy bấm Viết lại cho mã này."
                    ),
                )
            elif not video_triggered:
                self._emit(
                    status="running" if self.is_running else "completed",
                    current_ma_id=ma_id,
                    current_step=(
                        f"✅ Hoàn tất {ma_id} — Đang chờ các luồng còn lại..."
                        if (has_all_thumbs_s7 and self.is_running)
                        else (
                            "Hoàn tất Kịch bản & SEO"
                            if has_all_thumbs_s7
                            else f"⛔ Hoàn tất Kịch bản {ma_id} (Thiếu {', '.join(missing_after_s7)})"
                        )
                    ),
                    progress=98.0 if self.is_running else 100.0,
                    message=(
                        f"[{ma_id}] 🎉 Hoàn tất Kịch bản ({total_pure:,} chữ) + SEO Pack + {len(thumbnail_paths)} Ảnh tại {renders_dir}!"
                        if has_all_thumbs_s7
                        else f"[{ma_id}] ⚠️ Kịch bản ({total_pure:,} chữ) đã xong nhưng thiếu {', '.join(missing_after_s7)} -> Không tự động Render MP4!"
                    ),
                )
            completed_ok = True
            return {
                "success": True,
                "ma_id": ma_id,
                "locked_title": locked_title,
                "pure_char_count": total_pure,
                "project_dir": str(proj_dir),
                "renders_dir": str(renders_dir),
                "script_path": str(proj_dir / "script_clean.txt"),
                "seo_path": str(master_seo_file),
                "thumbnails": thumbnail_paths,
                "video_triggered": video_triggered,
            }

        except Exception as e:
            completed_ok = False
            failed_acc = getattr(session, "acc_id", None) if session is not None else getattr(e, "acc_id", None)
            err_provider = getattr(session, "provider", None) or getattr(e, "provider", None) or script_provider
            try:
                setattr(e, "failed_acc_id", failed_acc)
                setattr(e, "failed_provider", err_provider)
            except Exception:
                pass
            # Nếu kịch bản đã kịp viết xong đủ 3 Part trước khi lỗi, giữ trạng thái SCRIPT_DONE thay vì ERROR
            has_sc_now, _, sc_chars_now = self.has_valid_script_on_disk(ma_id)
            if is_web_not_logged_in_error(e):
                if failed_acc:
                    invalidate_provider_account_login(err_provider, failed_acc)
            elif (
                not (self.should_stop or "Đã dừng theo yêu cầu" in str(e))
                and not has_sc_now
                and failed_acc
            ):
                mark_provider_account_rate_limited(
                    err_provider,
                    failed_acc,
                    reason=f"[{ma_id}] {str(e)[:120]}",
                    cooldown_sec=(
                        CHAT_TAB_OPEN_COOLDOWN_SEC
                        if is_web_tab_open_error(e)
                        else ACCOUNT_LIMIT_COOLDOWN_SEC
                    ),
                )
            if has_sc_now:
                self._update_idea_record(
                    ma_id,
                    status="SCRIPT_DONE",
                    has_script=True,
                    pure_char_count=sc_chars_now,
                    completed_parts_count=3,
                    missing_parts=[],
                    current_step=f"📝 Đã có Kịch bản ({sc_chars_now:,} chữ) — Sẵn sàng Render MP4",
                )
            else:
                parts_prog = self.get_script_parts_progress(ma_id)
                done_cnt = int(parts_prog.get("completed_parts_count") or 0)
                partial_chars = int(parts_prog.get("partial_pure_chars") or 0)
                missing_list = parts_prog.get("missing_parts") or ["A", "B", "C"]
                if done_cnt > 0:
                    missing_str = ", ".join(f"Part {p}" for p in missing_list)
                    self._update_idea_record(
                        ma_id,
                        status="PARTIAL_SCRIPT",
                        has_script=False,
                        pure_char_count=partial_chars,
                        completed_parts_count=done_cnt,
                        missing_parts=missing_list,
                        current_step=f"⚠️ Thiếu {missing_str} ({done_cnt}/3 Part: {partial_chars:,} chữ) — Bấm Chạy để viết tiếp",
                    )
                elif self.should_stop or "Đã dừng theo yêu cầu" in str(e):
                    self._update_idea_record(
                        ma_id,
                        status="SAVED",
                        has_script=False,
                        current_step="⏸️ Đã tạm dừng — Bấm Chạy để tiếp tục",
                    )
                else:
                    self._update_idea_record(
                        ma_id,
                        status="ERROR",
                        has_script=False,
                        current_step=f"❌ Lỗi: {str(e)[:80]}",
                    )
            if not (self.should_stop or "Đã dừng theo yêu cầu" in str(e)):
                self._emit(
                    status="error",
                    current_step="Gặp lỗi",
                    message=f"[{ma_id}] ❌ Lỗi: {str(e)}",
                )
            raise
        finally:
            # Nếu đã hoàn thành 100%, đóng hoặc tái chế Tab ngay để giải phóng RAM (Master Blueprint V6.0)
            if session is not None:
                session.close_session_tab(keep_open=not locals().get("completed_ok", False))

    def start_render_video_for_ideas_async(
        self,
        ma_ids: Optional[List[str]] = None,
        video_settings: Optional[Dict[str, Any]] = None,
        only_unrendered: bool = False,
        override_qa: bool = False,
        voice_only: bool = False,
        thumb_mode: Optional[str] = None,
        auto_generate_missing_thumbs: bool = True,
    ) -> Dict[str, Any]:
        """
        Đẩy trực tiếp 1 hoặc nhiều dự án ĐÃ CÓ KỊCH BẢN sang chạy Voice (và Render Video MP4 nếu `voice_only=False`).
        Nếu dự án thiếu `THUMBNAIL.png` hoặc `THUMBNAIL-NENXANH.png` và có tài khoản ChatGPT đã đăng nhập,
        tự động mở ChatGPT tạo bù ảnh trước khi render (chỉ chặn nếu không có nick đăng nhập hoặc tạo ảnh thất bại).
        """
        self._sync_projects_disk_state()
        ideas = self.load_saved_ideas()
        ideas_map = {
            str(it.get("ma_id", "")).strip(): it for it in ideas if it.get("ma_id")
        }
        target_ids = ma_ids or [it.get("ma_id") for it in ideas if it.get("ma_id")]

        from channels.padre_mx.backend.renderer import check_render_thumbnail_prerequisites

        jobs_to_push: List[Dict[str, str]] = []
        skipped_no_script: List[str] = []
        skipped_already_mp4: List[str] = []
        skipped_missing_thumbnails: List[str] = []
        skipped_qa_blocked: List[str] = []
        skipped_qa_blocked_ids: List[str] = []
        now_ts_str = time.strftime("%Y-%m-%d %H:%M:%S")

        for mid in target_ids:
            if not mid:
                continue
            has_sc, sc_text, sc_chars = self.has_valid_script_on_disk(mid)
            if not has_sc:
                skipped_no_script.append(mid)
                continue

            if self.video_pipeline is not None:
                vp_act = set(
                    getattr(self.video_pipeline, "active_projects", set()) or set()
                )
                vp_pend = {
                    str(j.get("name") or "")
                    for j in (getattr(self.video_pipeline, "pending_jobs", []) or [])
                    if isinstance(j, dict)
                }
                if mid in vp_act or mid in vp_pend:
                    skipped_already_mp4.append(mid)
                    continue

            proj_dir = self.projects_dir / mid
            proj_dir.mkdir(parents=True, exist_ok=True)
            has_valid_mp4, _, _ = self.has_valid_video_mp4_on_disk(
                mid, sc_chars=sc_chars, auto_delete_corrupted=True
            )
            if only_unrendered and has_valid_mp4:
                skipped_already_mp4.append(mid)
                continue
            if only_unrendered and voice_only:
                has_v_done, _ = self.has_valid_voice_on_disk(mid)
                if has_v_done:
                    skipped_already_mp4.append(mid)
                    continue

            release_gate = self._get_render_release_gate(mid, sc_text)
            if not release_gate["allowed"] and override_qa:
                _, release_dir = self._read_project_release_record(mid)
                if release_dir is not None:
                    apply_human_override(release_dir, sc_text)
                    log_warn(
                        "VIDEO",
                        f"[{mid}] Người dùng chủ động cho render dù QA chưa đạt ({release_gate['reason']}).",
                        project_id=mid,
                    )
                    release_gate = self._get_render_release_gate(mid, sc_text)
            if not release_gate["allowed"]:
                skipped_qa_blocked.append(f"{mid} ({release_gate['reason'][:80]})")
                skipped_qa_blocked_ids.append(mid)
                log_warn(
                    "VIDEO",
                    f"[{mid}] ⛔ KHÔNG RENDER MP4: Kịch bản chưa đạt QA ({release_gate['reason']}).",
                    project_id=mid,
                )
                if mid in ideas_map:
                    ideas_map[mid]["has_script"] = True
                    ideas_map[mid]["pure_char_count"] = sc_chars
                    ideas_map[mid]["status"] = "SCRIPT_DONE"
                    ideas_map[mid]["current_step"] = (
                        f"⛔ Chưa đạt QA: {release_gate['reason'][:90]}"
                    )
                    ideas_map[mid]["updated_at"] = now_ts_str
                continue

            idea = ideas_map.get(mid) or {"ma_id": mid}
            job_ck = self._get_idea_channel_key(ma_id=mid, idea=idea)
            job_tm = self._resolve_project_saved_thumb_mode(
                ma_id=mid, idea=idea, fallback_thumb_mode=thumb_mode
            )
            final_proj_dir = (
                getattr(self, "final_video_dir", None) or self.projects_dir
            ) / mid
            preq = check_render_thumbnail_prerequisites(
                proj_dir=proj_dir,
                final_proj_dir=final_proj_dir,
                proj_name=mid,
                channel_key=job_ck,
                thumb_mode=job_tm,
                require_main_thumb=False,
            )
            has_local_profiles = (self.root_dir / "config" / "browser_profiles").exists()
            if (
                not preq.get("ok")
                and auto_generate_missing_thumbs
                and has_local_profiles
                and not self.should_stop
            ):
                has_logged_acc = False
                try:
                    acc_diag = ensure_all_saved_chatgpt_accounts_open(
                        run_hidden=False, open_browsers_now=False
                    )
                    has_logged_acc = bool(
                        acc_diag.get("logged_in")
                        if isinstance(acc_diag, dict)
                        else acc_diag
                    )
                except Exception:
                    has_logged_acc = False
                if has_logged_acc:
                    missing_try = ", ".join(preq.get("missing") or ["THUMBNAIL-NENXANH.png"])
                    self._emit(
                        current_ma_id=mid,
                        current_step=f"🎨 Tự động mở ChatGPT tạo bù {missing_try} trước khi Render...",
                        progress=15.0,
                        message=f"[{mid}] 🎨 Thiếu {missing_try} trước khi Render -> Tự động mở ChatGPT tạo bù...",
                    )
                    try:
                        self.ensure_project_thumbnail_with_failover_sync(
                            ma_id=mid,
                            thumb_mode="green_only" if preq.get("requires_green") else job_tm,
                            max_failover_rounds=2,
                        )
                    except Exception as e_auto_th:
                        log_warn(
                            "VIDEO",
                            f"[{mid}] Tự tạo bù thumbnail trước Render thất bại: {e_auto_th}",
                            project_id=mid,
                        )
                    preq = check_render_thumbnail_prerequisites(
                        proj_dir=proj_dir,
                        final_proj_dir=final_proj_dir,
                        proj_name=mid,
                        channel_key=job_ck,
                        thumb_mode=job_tm,
                        require_main_thumb=False,
                    )
            if not preq.get("ok"):
                missing_lbl = ", ".join(preq.get("missing") or ["THUMBNAIL-NENXANH.png"])
                skipped_missing_thumbnails.append(f"{mid} (thiếu {missing_lbl})")
                log_warn(
                    "VIDEO",
                    f"[{mid}] ⛔ KHÔNG RENDER MP4: Thiếu {missing_lbl} (Key={job_ck.upper()}).",
                    project_id=mid,
                )
                if mid in ideas_map:
                    ideas_map[mid]["has_script"] = True
                    ideas_map[mid]["has_thumbnail"] = False
                    ideas_map[mid]["pure_char_count"] = sc_chars
                    ideas_map[mid]["status"] = "SCRIPT_DONE"
                    ideas_map[mid]["current_step"] = (
                        f"⛔ Không render: Thiếu {missing_lbl}"
                    )
                    ideas_map[mid]["updated_at"] = now_ts_str
                continue

            step2_file = proj_dir / "step2_title_thumbnail.txt"
            step2_out = (
                step2_file.read_text(encoding="utf-8") if step2_file.exists() else ""
            )
            locked_title = idea.get("locked_title") or extract_locked_title_from_step2(
                step2_out, fallback_title=idea.get("draft_title_ja", mid)
            )

            master_seo_file = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
            if master_seo_file.exists() and master_seo_file.stat().st_size > 100:
                seo_text = master_seo_file.read_text(encoding="utf-8")
            else:
                seo_text = self._build_fallback_seo_pack(
                    mid, locked_title, sc_chars, idea, step2_out
                )
                master_seo_file.write_text(seo_text, encoding="utf-8")

            if mid in ideas_map:
                ideas_map[mid]["has_script"] = True
                ideas_map[mid]["has_thumbnail"] = bool(
                    preq.get("thumbnail_path") or preq.get("green_path")
                )
                ideas_map[mid]["thumb_mode"] = job_tm
                ideas_map[mid]["pure_char_count"] = sc_chars
                ideas_map[mid]["status"] = "VOICE_QUEUED" if voice_only else "VIDEO_QUEUED"
                ideas_map[mid]["current_step"] = (
                    f"⏳ Đang xếp hàng chờ tạo Voice GPU ({sc_chars:,} chữ — Chưa Render MP4)..."
                    if voice_only
                    else f"⏳ Đang xếp hàng chờ tạo Voice & Render MP4 ({sc_chars:,} chữ)..."
                )
                ideas_map[mid]["updated_at"] = now_ts_str

            jobs_to_push.append(
                {
                    "name": mid,
                    "script_text": sc_text,
                    "seo_text": seo_text,
                    "channel_key": job_ck,
                    "thumb_mode": job_tm,
                    "voice_only": bool(voice_only),
                }
            )

        if jobs_to_push or skipped_missing_thumbnails or skipped_qa_blocked:
            with self.ideas_io_lock:
                self.save_ideas_list(ideas)

        if not jobs_to_push:
            if skipped_missing_thumbnails:
                msg = (
                    f"⛔ KHÔNG THỂ RENDER MP4: Thiếu ảnh nhân vật nền xanh bắt buộc ở "
                    f"{', '.join(skipped_missing_thumbnails)}. Phải tạo ảnh nền xanh 9:16 (THUMBNAIL-NENXANH.png) trước khi Render!"
                )
                self._emit(
                    current_step="⛔ Chặn Render — Thiếu Ảnh Nền Xanh",
                    message=msg,
                )
            elif skipped_qa_blocked:
                msg = (
                    "⛔ Kịch bản chưa đạt kiểm định: "
                    f"{', '.join(skipped_qa_blocked)}."
                )
                self._emit(
                    current_step="⛔ Chặn Render — Kịch bản chưa đạt QA",
                    message=msg,
                )
            else:
                msg = "Không có dự án nào đủ điều kiện Render MP4 (Cần viết xong kịch bản trước)."
            log_warn("VIDEO", msg)
            return {
                "started": False,
                "queued_count": 0,
                "queued_ids": [],
                "skipped_no_script": skipped_no_script,
                "skipped_already_mp4": skipped_already_mp4,
                "skipped_missing_thumbnails": skipped_missing_thumbnails,
                "skipped_qa_blocked": skipped_qa_blocked,
                "skipped_qa_blocked_ids": skipped_qa_blocked_ids,
                "message": msg,
            }

        vcfg = video_settings or {}
        started = False
        if self.video_pipeline is not None:
            pm_val = vcfg.get("performance_mode") or (
                vcfg.get("voice_config") or {}
            ).get("performance_mode")
            if pm_val in ("full_100", "work_70") and hasattr(
                self.video_pipeline, "set_performance_mode"
            ):
                try:
                    self.video_pipeline.set_performance_mode(pm_val, persist=True)
                except Exception:
                    pass
            started = self.video_pipeline.start_batch_production_async(
                jobs=jobs_to_push,
                output_dir=vcfg.get("output_dir") or str(self.projects_dir),
                channel_name=vcfg.get("channel_name", "ENISHI"),
                resolution=vcfg.get("resolution", "1920x1080"),
                fps=int(vcfg.get("fps", 30)),
                stock_selection=vcfg.get("stock_selection", "auto_unique"),
                bgm_path=vcfg.get("bgm_path"),
                bgm_volume=float(vcfg.get("bgm_volume", 0.08)),
                delete_used_stocks=bool(vcfg.get("delete_used_stocks", True)),
                auto_ensure_stock_hours=False
                if voice_only
                else bool(vcfg.get("auto_ensure_stock_hours", True)),
                target_stock_hours=float(vcfg.get("target_stock_hours", 10.0)),
                voice_config=vcfg.get("voice_config"),
            )

        queued_ids = [j["name"] for j in jobs_to_push]
        skip_msg = (
            f" (Bỏ qua {len(skipped_missing_thumbnails)} mã thiếu ảnh: {', '.join(skipped_missing_thumbnails)})"
            if skipped_missing_thumbnails
            else ""
        )
        if skipped_qa_blocked:
            skip_msg += f" (Bỏ qua {len(skipped_qa_blocked)} mã chưa đạt QA: {', '.join(skipped_qa_blocked)})"
        self._emit(
            status="running",
            current_step=(
                "🎙️ Đang tạo Voice GPU (Chưa Render MP4)"
                if voice_only
                else "🎬 Đang tạo Voice & Render Video MP4"
            ),
            progress=92.0,
            message=(
                f"🎙️ Đã đẩy {len(queued_ids)} kịch bản ({', '.join(queued_ids)}) vào hàng đợi tạo Voice GPU (Chưa Render MP4)!{skip_msg}"
                if voice_only
                else f"🎬 Đã đẩy {len(queued_ids)} kịch bản ({', '.join(queued_ids)}) vào hàng đợi tạo Voice & Render MP4!{skip_msg}"
            ),
        )
        return {
            "started": started,
            "voice_only": bool(voice_only),
            "queued_count": len(queued_ids),
            "queued_ids": queued_ids,
            "skipped_no_script": skipped_no_script,
            "skipped_already_mp4": skipped_already_mp4,
            "skipped_missing_thumbnails": skipped_missing_thumbnails,
            "skipped_qa_blocked": skipped_qa_blocked,
            "skipped_qa_blocked_ids": skipped_qa_blocked_ids,
            "message": (
                f"Đã đẩy {len(queued_ids)} kịch bản sang tạo Voice GPU (Chưa Render MP4)!{skip_msg}"
                if voice_only
                else f"Đã đẩy {len(queued_ids)} kịch bản sang tạo Voice & Render Video MP4!{skip_msg}"
            ),
        }

    def start_run_ideas_async(
        self,
        ma_ids: List[str],
        preferred_acc_id: Optional[str] = None,
        auto_produce_video: bool = True,
        video_settings: Optional[Dict[str, Any]] = None,
        target_part_min: int = 13334,
        ai_provider: str = "chatgpt_web",
        force_rewrite_script: bool = False,
        max_retries: int = 3,
        use_original_title: Optional[bool] = None,
        voice_only: bool = False,
        thumb_mode: Optional[str] = None,
    ) -> bool:
        """
        KIẾN TRÚC LUỒNG ĐÔI SONG SONG (STREAMING PRODUCER–CONSUMER PIPELINE):
        - LUỒNG 1 (AI VIẾT KỊCH BẢN — PRODUCER):
          + Các mã đã có sẵn kịch bản (`already_scripted_ids`) được đẩy NGAY LẬP TỨC vào Hàng Đợi Tạo Voice & Render MP4 từ giây đầu tiên.
          + Các mã chưa có kịch bản (`need_script_ids`) được chia tải đa luồng trên các tài khoản Chrome để AI viết liên tục (tự động Retry tối đa `max_retries = 3` lần).
          + Ngay khi BẤT KỲ 1 kịch bản nào vừa viết xong (`script_clean.txt` + SEO + Thumbnail), nếu `auto_produce_video=True`, hệ thống đẩy NGAY kịch bản đó sang Hàng Đợi Render MP4 rồi luồng AI lập tức viết tiếp kịch bản sau mà không đứng chờ!
        - LUỒNG 2 (VOICE GPU & RENDER VIDEO MP4 — CONSUMER):
          + Hoạt động độc lập song song ở hậu trường: cứ có kịch bản viết xong là tự động tạo Voice GPU & ghép MP4 cuốn chiếu liên tục.
        """
        if isinstance(video_settings, dict) and self.video_pipeline is not None:
            pm_val = video_settings.get("performance_mode") or (
                video_settings.get("voice_config") or {}
            ).get("performance_mode")
            if pm_val in ("full_100", "work_70") and hasattr(
                self.video_pipeline, "set_performance_mode"
            ):
                try:
                    self.video_pipeline.set_performance_mode(pm_val, persist=True)
                except Exception:
                    pass
        auto_produce_video = bool(auto_produce_video or voice_only)
        with self.lock:
            if self.is_running:
                return False
            self.is_running = True
            self.should_stop = False
            self.live_auto_produce_video = bool(auto_produce_video)
            self._thumb_session_attempted_ids.clear()

        def _worker():
            from concurrent.futures import ThreadPoolExecutor, as_completed

            try:
                self._sync_projects_disk_state()
                clean_ids = [mid for mid in ma_ids if mid]
                if not clean_ids:
                    return
                if thumb_mode is not None and str(thumb_mode).strip():
                    # Không ghi đè thumb_mode của các dự án đã có sẵn kịch bản & chế độ ảnh riêng (VD: lô green_only nhập từ ngoài)
                    ideas_now_tm = {
                        str(it.get("ma_id", "")).strip(): it
                        for it in self.load_saved_ideas()
                        if it.get("ma_id")
                    }
                    ids_to_apply_tm = []
                    for mid_tm in clean_ids:
                        has_sc_tm, _, _ = self.has_valid_script_on_disk(mid_tm)
                        saved_it_tm = ideas_now_tm.get(mid_tm) or {}
                        has_own_tm = bool(str(saved_it_tm.get("thumb_mode") or "").strip())
                        if not (has_sc_tm and has_own_tm):
                            ids_to_apply_tm.append(mid_tm)
                    if ids_to_apply_tm:
                        try:
                            self.set_ideas_thumb_mode(thumb_mode, ma_ids=ids_to_apply_tm)
                        except Exception:
                            pass

                # Phân loại: Mã nào ĐÃ CÓ đủ bộ (Kịch bản + SEO + Ảnh) vs Mã nào CẦN VIẾT / BỔ SUNG / VIẾT LẠI
                from channels.padre_mx.backend.renderer import check_render_thumbnail_prerequisites

                already_scripted_ids: List[str] = []
                need_script_ids: List[str] = []
                dispatched_video_ids: set = set()
                dispatched_video_lock = threading.Lock()
                for mid in clean_ids:
                    if force_rewrite_script:
                        need_script_ids.append(mid)
                        continue
                    has_sc, _, _ = self.has_valid_script_on_disk(mid)
                    mid_tm = self._resolve_project_saved_thumb_mode(
                        ma_id=mid, fallback_thumb_mode=thumb_mode
                    )
                    has_th, has_s, _ = self.has_thumbnail_and_seo_on_disk(
                        mid, thumb_mode=mid_tm
                    )
                    # Khi chạy Render (auto_produce_video=True), thiếu THUMBNAIL.png 16:9 không chặn Render nếu đã có đủ ảnh Render MP4
                    can_render_now = False
                    if auto_produce_video and has_sc and has_s:
                        mid_ck = self._get_idea_channel_key(ma_id=mid)
                        preq_mid = check_render_thumbnail_prerequisites(
                            proj_dir=self.projects_dir / mid,
                            final_proj_dir=(
                                getattr(self, "final_video_dir", None) or self.projects_dir
                            )
                            / mid,
                            proj_name=mid,
                            channel_key=mid_ck,
                            thumb_mode=mid_tm,
                            require_main_thumb=False,
                        )
                        can_render_now = bool(preq_mid.get("ok"))
                    if (
                        has_sc
                        and has_s
                        and (has_th or can_render_now)
                        and not self._script_needs_reaudit(mid)
                    ):
                        already_scripted_ids.append(mid)
                    else:
                        need_script_ids.append(mid)

                mode_label_log = (
                    "VIẾT KỊCH BẢN + SEO + THUMBNAIL -> TẠO VOICE GPU LUÔN (CHƯA RENDER MP4)"
                    if voice_only
                    else (
                        "VỪA VIẾT KỊCH BẢN VỪA RENDER MP4 SONG SONG"
                        if auto_produce_video
                        else "CHỈ VIẾT KỊCH BẢN + SEO + THUMBNAIL (KHÔNG RENDER)"
                    )
                )
                log_info(
                    "SCRIPT",
                    f"Khởi chạy {len(clean_ids)} dự án [{mode_label_log}{', FORCE_REWRITE=True' if force_rewrite_script else ''}]: "
                    f"Cần xử lý Chrome AI = {len(need_script_ids)}, "
                    f"Đã có sẵn kịch bản = {len(already_scripted_ids)}.",
                )

                # Xử lý đóng gói nhanh (không mở Chrome) cho các mã đã có sẵn kịch bản
                for mid in already_scripted_ids:
                    if self.should_stop:
                        break
                    try:
                        self.run_single_idea_pipeline_sync(
                            ma_id=mid,
                            preferred_acc_id=preferred_acc_id,
                            auto_produce_video=False,
                            video_settings=video_settings,
                            target_part_min=target_part_min,
                            defer_video_handoff=True,
                            force_rewrite_script=False,
                            ai_provider=ai_provider,
                            use_original_title=use_original_title,
                            voice_only=bool(voice_only),
                            thumb_mode=thumb_mode,
                        )
                    except Exception as e_fast:
                        log_error(
                            "SCRIPT",
                            f"[{mid}] Lỗi đóng gói kịch bản có sẵn: {e_fast}",
                            project_id=mid,
                        )

                # NẾU ĐÃ CÓ SẴN CÁC KỊCH BẢN TRÊN Ổ CỨNG -> ĐẨY NGAY VÀO HÀNG ĐỢI RENDER / TẠO VOICE TỪ GIÂY ĐẦU TIÊN!
                if auto_produce_video and already_scripted_ids and not self.should_stop:
                    only_unren_init = len(clean_ids) > 1
                    res_init_ren = self.start_render_video_for_ideas_async(
                        ma_ids=already_scripted_ids,
                        video_settings=video_settings,
                        only_unrendered=only_unren_init,
                        voice_only=bool(voice_only),
                        thumb_mode=thumb_mode,
                    )
                    if res_init_ren.get("queued_ids"):
                        with dispatched_video_lock:
                            dispatched_video_ids.update(res_init_ren["queued_ids"])
                    if res_init_ren.get("queued_count", 0) > 0:
                        log_info(
                            "VIDEO",
                            (
                                f"🎙️ [TẠO VOICE SONG SONG] Đã đẩy ngay {res_init_ren.get('queued_count')} kịch bản có sẵn vào Hàng Đợi Tạo Voice GPU (Chưa Render MP4) trong lúc AI viết tiếp {len(need_script_ids)} kịch bản mới!"
                                if voice_only
                                else f"🎬 [RENDER SONG SONG] Đã đẩy ngay {res_init_ren.get('queued_count')} kịch bản có sẵn vào Hàng Đợi Render MP4 trong lúc AI viết tiếp {len(need_script_ids)} kịch bản mới!"
                            ),
                        )

                # ==============================================================
                # LUỒNG AI VIẾT KỊCH BẢN ĐA LUỒNG (HỖ TRỢ CHATGPT WEB / GEMINI WEB / KẾT HỢP HYBRID)
                # ==============================================================
                req_provider = normalize_ai_provider(ai_provider)
                if preferred_acc_id:
                    script_provider = _infer_provider_from_acc_id(
                        preferred_acc_id, fallback=req_provider
                    )
                elif req_provider == "gemini_web":
                    script_provider = "gemini_web"
                elif req_provider == "hybrid_gemini_chatgpt":
                    script_provider = "gemini_web"
                else:
                    script_provider = "chatgpt_web"

                provider_display_name = "Gemini Web" if script_provider == "gemini_web" else "ChatGPT"
                provider_tag = (
                    "GEMINI WEB (PRO/FAST)"
                    if req_provider == "gemini_web"
                    else (
                        "HYBRID (GEMINI KB + CHATGPT ẢNH)"
                        if req_provider == "hybrid_gemini_chatgpt"
                        else "CHATGPT WEB (MEDIUM)"
                    )
                )
                aborted_no_login = False
                active_accs: List[str] = []
                logged_accs: List[str] = []
                max_workers = 1
                if need_script_ids and not self.should_stop:
                    logged_accs, st_all = get_provider_logged_accounts(
                        script_provider, force_refresh=True
                    )
                    # Ở chế độ Kết Hợp (Hybrid): nếu chưa đăng nhập nick Gemini nào nhưng có nick ChatGPT -> tự dự phòng sang ChatGPT!
                    if (
                        not logged_accs
                        and not preferred_acc_id
                        and req_provider == "hybrid_gemini_chatgpt"
                        and script_provider == "gemini_web"
                    ):
                        fb_logged, fb_st = get_provider_logged_accounts(
                            "chatgpt_web", force_refresh=True
                        )
                        if fb_logged:
                            script_provider = "chatgpt_web"
                            provider_display_name = "ChatGPT"
                            logged_accs, st_all = fb_logged, fb_st
                            provider_tag = "HYBRID (DỰ PHÒNG CHATGPT)"
                            log_warn(
                                "SCRIPT",
                                "🔄 [HYBRID] Chưa đăng nhập nick Gemini nào -> Tự động chuyển dự phòng sang ChatGPT Web đã đăng nhập!",
                            )

                    if preferred_acc_id and preferred_acc_id in st_all:
                        if preferred_acc_id not in logged_accs:
                            acc_lbl = get_provider_account_label(
                                script_provider, preferred_acc_id
                            )
                            err_no_login = (
                                f"⛔ Tài khoản {acc_lbl} CHƯA ĐĂNG NHẬP {provider_display_name}! "
                                f"Hệ thống khóa không gửi lệnh — vui lòng bấm mở {acc_lbl} và đăng nhập trước khi chạy."
                            )
                            log_error("SCRIPT", err_no_login)
                            for mid_nl in need_script_ids:
                                self._update_idea_record(
                                    mid_nl,
                                    status="ERROR",
                                    current_step=f"⛔ {acc_lbl} chưa đăng nhập {provider_display_name}",
                                )
                            self._emit(
                                status="error",
                                current_step=f"⛔ {acc_lbl} chưa đăng nhập {provider_display_name}",
                                progress=0.0,
                                message=err_no_login,
                            )
                            need_script_ids = []
                            aborted_no_login = True
                        else:
                            active_accs = [preferred_acc_id]
                            max_workers = min(
                                len(need_script_ids), MAX_THREADS_PER_ACCOUNT
                            )
                    elif not logged_accs:
                        err_no_login = (
                            f"⛔ CHƯA CÓ TÀI KHOẢN {provider_display_name.upper()} NÀO ĐĂNG NHẬP! "
                            f"Hệ thống khóa không gửi lệnh để tránh mở nhầm Chrome chưa login — "
                            f"vui lòng mở ít nhất 1 Nick {provider_display_name} trên thanh điều khiển và đăng nhập trước khi chạy."
                        )
                        log_error("SCRIPT", err_no_login)
                        for mid_nl in need_script_ids:
                            self._update_idea_record(
                                mid_nl,
                                status="ERROR",
                                current_step=f"⛔ Chưa đăng nhập {provider_display_name}",
                            )
                        self._emit(
                            status="error",
                            current_step=f"⛔ Chưa có nick {provider_display_name} nào đăng nhập",
                            progress=0.0,
                            message=err_no_login,
                        )
                        need_script_ids = []
                        aborted_no_login = True
                    else:
                        active_accs = list(logged_accs)
                        max_workers = min(
                            len(need_script_ids),
                            max(1, len(active_accs)) * MAX_THREADS_PER_ACCOUNT,
                        )

                    if need_script_ids:
                        max_workers = max(1, max_workers)

                if need_script_ids and not self.should_stop:
                    # Nếu đang chọn Chức năng 2: Chạy 70% công suất (work_70) -> Giới hạn tối đa 5 luồng AI (1 tab/Acc × 5 Acc)!
                    perf_mode_now = (
                        (os.environ.get("STUDIO_PERF_MODE") or "").strip().lower()
                    )
                    if not perf_mode_now:
                        try:
                            cfg_p = self.root_dir / "config" / "config.json"
                            if cfg_p.exists():
                                perf_mode_now = (
                                    str(
                                        json.loads(
                                            cfg_p.read_text(encoding="utf-8")
                                        ).get("performance_mode", "full_100")
                                    )
                                    .strip()
                                    .lower()
                                )
                        except Exception:
                            perf_mode_now = "full_100"
                    if perf_mode_now == "work_70":
                        max_workers = min(max_workers, 5)

                    if not auto_produce_video:
                        self._emit(
                            status="running",
                            current_step=f"📝 Chỉ viết Kịch bản + SEO + Thumb ({len(need_script_ids)} mã • {provider_tag})",
                            message=(
                                f"📝 [CHẾ ĐỘ CHỈ VIẾT KỊCH BẢN + SEO + THUMB — {provider_tag}] Kích hoạt {len(need_script_ids)} dự án "
                                f"({max_workers} luồng trên {len(active_accs)} Acc: {active_accs}, tự động Retry tối đa {max_retries} lần nếu lỗi)!"
                            ),
                        )
                    else:
                        self._emit(
                            status="running",
                            current_step=(
                                f"🎙️ Viết Kịch Bản ({len(need_script_ids)} mã) -> Tạo Voice GPU ({provider_tag})"
                                if voice_only
                                else f"⚡ Vừa Viết Kịch Bản ({len(need_script_ids)} mã) Vừa Render Video ({provider_tag})"
                            ),
                            message=(
                                f"🎙️ [VIẾT KỊCH BẢN -> TẠO VOICE GPU — {provider_tag}] AI đang viết {len(need_script_ids)} kịch bản "
                                f"({max_workers} luồng trên {len(active_accs)} Acc: {active_accs}) — Xong kịch bản nào đẩy tạo Voice ngay (Chưa Render MP4)!"
                                if voice_only
                                else f"⚡ [VỪA VIẾT VỪA RENDER SONG SONG — {provider_tag}] AI đang viết {len(need_script_ids)} kịch bản "
                                f"({max_workers} luồng trên {len(active_accs)} Acc: {active_accs}) — Cứ xong kịch bản nào sẽ tự động tạo Voice & Render MP4 ngay kịch bản đó!"
                            ),
                        )

                    active_slot_lock = threading.Lock()
                    active_slot_state = {"count": 0}
                    cfg_perf_file = self.root_dir / "config" / "config.json"

                    def _get_live_perf_mode() -> str:
                        env_pm = (
                            (os.environ.get("STUDIO_PERF_MODE") or "").strip().lower()
                        )
                        if env_pm in ("work_70", "full_100"):
                            return env_pm
                        try:
                            if cfg_perf_file.exists():
                                m = (
                                    str(
                                        json.loads(
                                            cfg_perf_file.read_text(encoding="utf-8")
                                        ).get("performance_mode", "full_100")
                                    )
                                    .strip()
                                    .lower()
                                )
                                if m in ("work_70", "full_100"):
                                    return m
                        except Exception:
                            pass
                        return "full_100"

                    def _acquire_perf_slot():
                        while not self.should_stop:
                            pm = _get_live_perf_mode()
                            limit_slots = (
                                max(1, len(CHATGPT_ACCOUNTS))
                                if pm == "work_70"
                                else max(1, len(CHATGPT_ACCOUNTS)) * 3
                            )
                            with active_slot_lock:
                                if active_slot_state["count"] < limit_slots:
                                    active_slot_state["count"] += 1
                                    return True
                            time.sleep(1.0)
                        return False

                    def _release_perf_slot():
                        with active_slot_lock:
                            active_slot_state["count"] = max(
                                0, active_slot_state["count"] - 1
                            )

                    def _run_one_with_auto_retry(
                        mid_item: str, acc_item: Optional[str]
                    ):
                        if not _acquire_perf_slot():
                            return
                        try:
                            # Tổng số lần chạy = 1 lần chạy chính + tối đa `max_retries` (tối thiểu 4 lượt để xoay vòng đủ các nick + chờ 30p nếu cần)
                            total_attempts = 1 + max(4, int(max_retries))
                            failed_accs_for_mid: set = set()
                            unlogged_accs_for_mid: set = set()
                            restart_from_scratch_on_other_acc = False

                            for attempt_idx in range(total_attempts):
                                if self.should_stop:
                                    return
                                is_first_try = attempt_idx == 0
                                use_force_rw = bool(
                                    (force_rewrite_script and is_first_try)
                                    or restart_from_scratch_on_other_acc
                                )
                                try_acc = (
                                    acc_item
                                    if (is_first_try and acc_item not in unlogged_accs_for_mid)
                                    else None
                                )
                                try:
                                    if attempt_idx > 0:
                                        retry_msg = (
                                            f"🔄 [{mid_item}] Tự động đẩy kịch bản sang tài khoản (nick) khác để làm lại từ đầu (Lần {attempt_idx}/{total_attempts - 1} — Đã tránh: {sorted(failed_accs_for_mid | unlogged_accs_for_mid)})..."
                                            if restart_from_scratch_on_other_acc
                                            else f"🔄 [{mid_item}] Tự động Retry lần {attempt_idx}/{total_attempts - 1} — viết tiếp từ phần đã lưu (Đã tránh: {sorted(failed_accs_for_mid | unlogged_accs_for_mid)})..."
                                        )
                                        self._update_idea_record(
                                            mid_item,
                                            status="RUNNING",
                                            retry_count=attempt_idx,
                                            current_step=f"🔄 Đang chuyển sang nick khác viết tiếp ({attempt_idx}/{total_attempts - 1})...",
                                        )
                                        self._emit(
                                            status="running",
                                            current_ma_id=mid_item,
                                            current_step=f"🔄 Đổi sang nick khác làm lại ({attempt_idx}/{total_attempts - 1})",
                                            message=retry_msg,
                                        )
                                        log_warn(
                                            "SCRIPT", retry_msg, project_id=mid_item
                                        )

                                    res_single = self.run_single_idea_pipeline_sync(
                                        mid_item,
                                        try_acc,
                                        bool(
                                            auto_produce_video
                                        ),  # Viết xong kịch bản nào đẩy sang Voice / Render ngay kịch bản đó!
                                        video_settings,
                                        target_part_min,
                                        not bool(
                                            auto_produce_video
                                        ),  # defer_video_handoff=False khi auto_produce_video=True
                                        use_force_rw,  # Làm lại từ đầu (Step 2) khi đổi sang nick khác do nick cũ bị Limit
                                        ai_provider,
                                        exclude_accs=set(failed_accs_for_mid | unlogged_accs_for_mid),
                                        use_original_title=use_original_title,
                                        voice_only=bool(voice_only),
                                        thumb_mode=thumb_mode,
                                    )
                                    has_sc_ok, _, _ = self.has_valid_script_on_disk(
                                        mid_item
                                    )
                                    if has_sc_ok:
                                        # Chỉ bù Thumbnail nếu mã này chưa chạy qua pha Thumbnail trong phiên hiện tại
                                        has_th_ok, _, _ = (
                                            self.has_thumbnail_and_seo_on_disk(
                                                mid_item, thumb_mode=thumb_mode
                                            )
                                        )
                                        if (
                                            not has_th_ok
                                            and not self.should_stop
                                            and mid_item
                                            not in self._thumb_session_attempted_ids
                                        ):
                                            self.ensure_project_thumbnail_with_failover_sync(
                                                ma_id=mid_item,
                                                preferred_acc_id=None,
                                                exclude_accs=set(failed_accs_for_mid | unlogged_accs_for_mid),
                                                max_failover_rounds=1,
                                                thumb_mode=thumb_mode,
                                                ai_provider=req_provider,
                                            )
                                        if auto_produce_video and (
                                            isinstance(res_single, dict)
                                            and res_single.get("video_triggered")
                                        ):
                                            with dispatched_video_lock:
                                                dispatched_video_ids.add(mid_item)
                                        elif auto_produce_video:
                                            r_mid = self.start_render_video_for_ideas_async(
                                                ma_ids=[mid_item],
                                                video_settings=video_settings,
                                                only_unrendered=(len(clean_ids) > 1),
                                                voice_only=bool(voice_only),
                                                thumb_mode=thumb_mode,
                                            )
                                            if r_mid.get("queued_count", 0) > 0:
                                                with dispatched_video_lock:
                                                    dispatched_video_ids.add(mid_item)
                                        return
                                except Exception as exc_try:
                                    if (
                                        self.should_stop
                                        or "Đã dừng theo yêu cầu" in str(exc_try)
                                    ):
                                        return
                                    failed_acc = (
                                        getattr(exc_try, "failed_acc_id", None)
                                        or getattr(exc_try, "acc_id", None)
                                        or try_acc
                                    )
                                    err_prov_try = (
                                        getattr(exc_try, "failed_provider", None)
                                        or getattr(exc_try, "provider", None)
                                        or script_provider
                                    )
                                    is_unlogged_err = is_web_not_logged_in_error(exc_try)
                                    if is_unlogged_err:
                                        if failed_acc:
                                            unlogged_accs_for_mid.add(failed_acc)
                                            invalidate_provider_account_login(err_prov_try, failed_acc)
                                    elif failed_acc:
                                        failed_accs_for_mid.add(failed_acc)
                                        mark_provider_account_rate_limited(
                                            err_prov_try,
                                            failed_acc,
                                            reason=f"[{mid_item}] {str(exc_try)[:120]}",
                                            cooldown_sec=(
                                                CHAT_TAB_OPEN_COOLDOWN_SEC
                                                if is_web_tab_open_error(exc_try)
                                                else ACCOUNT_LIMIT_COOLDOWN_SEC
                                            ),
                                        )

                                    # Nếu kịch bản 3 Part đã kịp viết xong trên ổ cứng -> Kiểm tra tạo bù Thumbnail trên nick khác rồi đẩy vào Render!
                                    has_sc_now, _, _ = self.has_valid_script_on_disk(
                                        mid_item
                                    )
                                    if has_sc_now:
                                        has_th_now, _, _ = (
                                            self.has_thumbnail_and_seo_on_disk(
                                                mid_item, thumb_mode=thumb_mode
                                            )
                                        )
                                        if (
                                            not has_th_now
                                            and not self.should_stop
                                            and mid_item
                                            not in self._thumb_session_attempted_ids
                                        ):
                                            self.ensure_project_thumbnail_with_failover_sync(
                                                ma_id=mid_item,
                                                preferred_acc_id=None,
                                                exclude_accs=set(failed_accs_for_mid | unlogged_accs_for_mid),
                                                max_failover_rounds=1,
                                                thumb_mode=thumb_mode,
                                                ai_provider=req_provider,
                                            )
                                        if auto_produce_video:
                                            r_mid_err = self.start_render_video_for_ideas_async(
                                                ma_ids=[mid_item],
                                                video_settings=video_settings,
                                                only_unrendered=(len(clean_ids) > 1),
                                                voice_only=bool(voice_only),
                                                thumb_mode=thumb_mode,
                                            )
                                            if r_mid_err.get("queued_count", 0) > 0:
                                                with dispatched_video_lock:
                                                    dispatched_video_ids.add(mid_item)
                                        return

                                    prov_pool_all = get_provider_accounts_list(script_provider)
                                    logged_pool_now = [
                                        aid
                                        for aid in (logged_accs or prov_pool_all)
                                        if aid not in unlogged_accs_for_mid
                                        and is_provider_account_saved_logged_in(script_provider, aid)
                                    ]
                                    if is_unlogged_err and not logged_pool_now:
                                        log_error(
                                            "SCRIPT",
                                            f"[{mid_item}] ⛔ Dừng ngay lập tức: không còn nick {provider_display_name} nào đăng nhập hợp lệ ({sorted(unlogged_accs_for_mid)} chưa đăng nhập).",
                                            project_id=mid_item,
                                        )
                                        self._update_idea_record(
                                            mid_item,
                                            status="ERROR",
                                            retry_count=attempt_idx,
                                            current_step=f"⛔ Chưa đăng nhập {provider_display_name}",
                                        )
                                        raise

                                    # Nick bị limit/lỗi giữa chừng -> Chuyển sang nick khác VIẾT TIẾP từ phần đã lưu
                                    # (dàn ý, part_a/b/c đã đạt chuẩn trên ổ cứng), không xóa để làm lại từ đầu.
                                    restart_from_scratch_on_other_acc = False

                                    if attempt_idx < total_attempts - 1:
                                        # Kiểm tra xem còn nick ĐÃ ĐĂNG NHẬP nào đang rảnh (không bị khóa 30p) không
                                        free_accs_now = [
                                            aid
                                            for aid in active_accs
                                            if aid not in unlogged_accs_for_mid
                                            and not is_provider_account_in_cooldown(script_provider, aid)[0]
                                            and aid not in failed_accs_for_mid
                                            and is_provider_account_saved_logged_in(script_provider, aid)
                                        ]
                                        if not free_accs_now:
                                            # Mở rộng sang toàn bộ tài khoản ĐÃ ĐĂNG NHẬP chưa bị cooldown 30p
                                            free_accs_now = [
                                                aid
                                                for aid in logged_pool_now
                                                if not is_provider_account_in_cooldown(script_provider, aid)[0]
                                                and aid not in failed_accs_for_mid
                                            ]
                                        if free_accs_now:
                                            wait_s = 3.0
                                            log_warn(
                                                "SCRIPT",
                                                f"[{mid_item}] 🚫 {'Nick chưa đăng nhập' if is_unlogged_err else f'Nick {failed_acc} bị Limit/Lỗi'} -> Chuyển ngay '{mid_item}' sang nick đã đăng nhập ({free_accs_now[0]}) sau {wait_s:.0f}s!",
                                                project_id=mid_item,
                                            )
                                            self._update_idea_record(
                                                mid_item,
                                                status="RUNNING",
                                                retry_count=attempt_idx + 1,
                                                current_step=f"🔄 Đang chuyển sang {free_accs_now[0]} viết tiếp từ phần đã lưu...",
                                            )
                                            time.sleep(wait_s)
                                        elif logged_pool_now:
                                            # Tất cả các nick ĐÃ ĐĂNG NHẬP đều đang trong thời gian nghỉ 30 phút -> Chờ đúng tới khi nick sớm nhất hết 30 phút rồi tự động thử lại!
                                            rem_cooldown = (
                                                get_earliest_provider_cooldown_remaining_sec(
                                                    script_provider, logged_pool_now
                                                )
                                            )
                                            wait_s = max(
                                                10,
                                                rem_cooldown
                                                if rem_cooldown > 0
                                                else ACCOUNT_LIMIT_COOLDOWN_SEC,
                                            )
                                            log_warn(
                                                "SCRIPT",
                                                f"[{mid_item}] ⏳ Tất cả các tài khoản {provider_display_name} đã đăng nhập đều đang bị Limit tạm dừng 30 phút -> Hệ thống chờ {wait_s // 60}p{wait_s % 60:02d}s rồi tự động chạy lại '{mid_item}'!",
                                                project_id=mid_item,
                                            )
                                            waited = 0
                                            while (
                                                waited < wait_s and not self.should_stop
                                            ):
                                                rem_now = max(0, int(wait_s - waited))
                                                if waited % 15 == 0:
                                                    self._update_idea_record(
                                                        mid_item,
                                                        status="RUNNING",
                                                        retry_count=attempt_idx + 1,
                                                        current_step=f"⏳ Các nick đang nghỉ Limit 30p — Tự chạy lại sau {rem_now // 60}p{rem_now % 60:02d}s...",
                                                    )
                                                    self._emit(
                                                        status="running",
                                                        current_ma_id=mid_item,
                                                        current_step=f"⏳ Tạm dừng 30p chờ mở Limit ({rem_now // 60}p{rem_now % 60:02d}s)",
                                                        message=f"[{mid_item}] ⏳ Nick bị Limit đang tạm nghỉ 30 phút — Còn {rem_now // 60} phút {rem_now % 60} giây sẽ tự động thử lại...",
                                                    )
                                                time.sleep(1.0)
                                                waited += 1
                                            # Sau khi hết 30 phút chờ, chỉ reset cooldown limit (TUYỆT ĐỐI KHÔNG gỡ unlogged_accs_for_mid)
                                            failed_accs_for_mid.clear()
                                        else:
                                            self._update_idea_record(
                                                mid_item,
                                                status="ERROR",
                                                retry_count=attempt_idx,
                                                current_step=f"⛔ Chưa đăng nhập {provider_display_name}",
                                            )
                                            raise
                                    else:
                                        log_error(
                                            "SCRIPT",
                                            f"[{mid_item}] ❌ Đã thử tự động tối đa {total_attempts - 1} lần nhưng vẫn gặp lỗi: {exc_try}",
                                            project_id=mid_item,
                                        )
                                        self._update_idea_record(
                                            mid_item,
                                            status="ERROR",
                                            retry_count=total_attempts - 1,
                                            current_step=f"❌ Lỗi sau {total_attempts - 1} lần Retry — Bấm '🔁 Viết Lại' để chạy lại ({str(exc_try)[:55]})",
                                        )
                                        raise
                        finally:
                            _release_perf_slot()

                    with ThreadPoolExecutor(max_workers=max_workers) as executor:
                        futs = {}
                        for idx, mid in enumerate(need_script_ids):
                            if self.should_stop:
                                break
                            assigned_acc = (
                                preferred_acc_id
                                if preferred_acc_id
                                else (
                                    active_accs[idx % len(active_accs)]
                                    if active_accs
                                    else None
                                )
                            )
                            fut = executor.submit(
                                _run_one_with_auto_retry, mid, assigned_acc
                            )
                            futs[fut] = mid
                            if len(need_script_ids) > 1:
                                time.sleep(0.55)

                        done_cnt = 0
                        for fut in as_completed(futs):
                            mid_done = futs[fut]
                            done_cnt += 1
                            try:
                                fut.result()
                                with dispatched_video_lock:
                                    was_dispatched = mid_done in dispatched_video_ids
                                suffix_ren = (
                                    (
                                        (
                                            " -> Đã đẩy ngay sang Tạo Voice GPU (Chưa Render MP4)!"
                                            if voice_only
                                            else " -> Đã đẩy ngay sang Hàng Đợi Render MP4!"
                                        )
                                        if was_dispatched
                                        else " -> CHƯA đẩy sang Render (xem lý do trên thẻ dự án)."
                                    )
                                    if auto_produce_video
                                    else ""
                                )
                                try:
                                    rel_done = read_script_release_record(self.projects_dir / mid_done) or {}
                                except Exception:
                                    rel_done = {}
                                try:
                                    has_sc_done, _, _ = self.has_valid_script_on_disk(mid_done)
                                except Exception:
                                    has_sc_done = False
                                if self.should_stop:
                                    self._emit(
                                        message=f"🛑 Đã dừng kịch bản [{done_cnt}/{len(need_script_ids)}] {mid_done} theo yêu cầu (chưa hoàn tất)."
                                    )
                                elif not has_sc_done:
                                    self._emit(
                                        message=f"❌ Kịch bản [{done_cnt}/{len(need_script_ids)}] {mid_done} CHƯA viết xong (lỗi nick/ChatGPT) -> Bấm Chạy lại để viết tiếp phần còn thiếu."
                                    )
                                elif rel_done and rel_done.get("release_decision") != DECISION_READY:
                                    self._emit(
                                        message=f"⚠️ Kịch bản [{done_cnt}/{len(need_script_ids)}] {mid_done} đã viết xong nhưng CHƯA ĐẠT kiểm định ({'; '.join(str(x) for x in (rel_done.get('reasons') or [])[:1])}) -> Cần bấm Viết lại."
                                    )
                                else:
                                    self._emit(
                                        message=f"✅ Đã hoàn thành kịch bản [{done_cnt}/{len(need_script_ids)}]: {mid_done}{suffix_ren}"
                                    )
                            except Exception as exc:
                                log_error(
                                    "SCRIPT",
                                    f"[{mid_done}] Lỗi luồng kịch bản sau {max_retries} lần Retry ({done_cnt}/{len(need_script_ids)}): {exc}",
                                    project_id=mid_done,
                                )

                    # Dọn dẹp tab Chrome sau khi kết thúc toàn bộ luồng AI để giải phóng RAM cho Voice & Render Video
                    try:
                        sweep_completed_and_idle_tabs_across_all_accounts(
                            close_idle_browsers=False
                        )
                    except Exception:
                        pass

                # ==============================================================
                # KIỂM TRA LẠI TOÀN BỘ KỊCH BẢN ĐÃ XONG: NẾU KỊCH BẢN NÀO CHƯA CÓ THUMBNAIL THÌ TẠO BÙ NGAY (ĐỔI NICK NẾU LIMIT)
                # ==============================================================
                if not self.should_stop and not aborted_no_login:
                    try:
                        self.ensure_all_projects_have_thumbnails_sync(
                            target_ids=clean_ids,
                            skip_ids=set(self._thumb_session_attempted_ids),
                        )
                        close_all_chatgpt_browsers(
                            only_if_idle=True,
                            reason="Hoàn tất phiên viết kịch bản & vẽ Thumbnail — Tự động tắt Chrome tiết kiệm RAM",
                        )
                    except Exception as e_ens_th:
                        log_warn(
                            "SCRIPT",
                            f"Cảnh báo khi quét tạo bù Thumbnail cuối phiên: {e_ens_th}",
                        )

                # ==============================================================
                # QUÉT VÉT LẦN CUỐI ĐẢM BẢO MỌI KỊCH BẢN CHƯA ĐẨY ĐỀU ĐƯỢC TẠO VOICE / RENDER MP4
                # ==============================================================
                if auto_produce_video and not self.should_stop and not aborted_no_login:
                    with dispatched_video_lock:
                        sweep_ids = [
                            m for m in clean_ids if m not in dispatched_video_ids
                        ]
                    final_render_res = None
                    if sweep_ids:
                        only_unrendered = len(clean_ids) > 1
                        res_render = self.start_render_video_for_ideas_async(
                            ma_ids=sweep_ids,
                            video_settings=video_settings,
                            only_unrendered=only_unrendered,
                            voice_only=bool(voice_only),
                            thumb_mode=thumb_mode,
                        )
                        final_render_res = res_render
                        if (
                            not res_render.get("started")
                            and only_unrendered
                            and len(sweep_ids) == 1
                        ):
                            final_render_res = self.start_render_video_for_ideas_async(
                                ma_ids=sweep_ids,
                                video_settings=video_settings,
                                only_unrendered=False,
                                voice_only=bool(voice_only),
                                thumb_mode=thumb_mode,
                            )
                    total_dispatched_now = len(dispatched_video_ids) + (
                        int(final_render_res.get("queued_count", 0))
                        if isinstance(final_render_res, dict)
                        else 0
                    )
                    if total_dispatched_now > 0:
                        self._emit(
                            status="completed",
                            current_step=(
                                "✅ Đã viết xong toàn bộ Kịch bản — Hàng đợi Tạo Voice GPU (Chưa Render MP4) đang chạy"
                                if voice_only
                                else "✅ Đã viết xong toàn bộ Kịch bản — Hàng đợi Render MP4 đang hoàn tất"
                            ),
                            progress=100.0,
                            message=(
                                "🎙️ Đã hoàn tất viết Kịch bản, tự động tắt Chrome ChatGPT và đẩy toàn bộ sang Tạo Voice GPU (Chưa Render MP4)!"
                                if voice_only
                                else "🎉 Đã hoàn tất viết Kịch bản, tự động tắt Chrome ChatGPT và đẩy toàn bộ vào Hàng Đợi Voice & Render MP4!"
                            ),
                        )
                    elif isinstance(final_render_res, dict) and final_render_res.get("message"):
                        self._emit(
                            status="completed",
                            progress=100.0,
                            message=final_render_res["message"],
                        )
                elif not auto_produce_video and not self.should_stop and not aborted_no_login:
                    self._sync_projects_disk_state()
                    self._emit(
                        status="completed",
                        current_step="✅ Hoàn tất Kịch Bản + SEO + Thumbnail (Đã tắt Chrome)",
                        progress=100.0,
                        message=(
                            f"🎉 [CHẾ ĐỘ CHỈ VIẾT KỊCH BẢN + SEO + THUMBNAIL] Đã hoàn tất {len(clean_ids)} dự án "
                            f"và tự động tắt Chrome ChatGPT tiết kiệm RAM!"
                        ),
                    )
            except Exception as e:
                log_error(
                    "SCRIPT",
                    f"Lỗi nghiêm trọng trong start_run_ideas_async: {e}",
                    include_trace=True,
                )
            finally:
                with self.lock:
                    self.is_running = False
                try:
                    close_all_chatgpt_browsers(
                        only_if_idle=True,
                        reason="Kết thúc tiến trình ChatGPT",
                    )
                except Exception:
                    pass

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        return True

    def stop(self):
        with self.lock:
            self.should_stop = True
        threading.Thread(
            target=lambda: close_all_chatgpt_browsers(
                only_if_idle=False, reason="Người dùng dừng dây chuyền"
            ),
            daemon=True,
        ).start()
        self._emit(
            status="stopped",
            message="🛑 Đã gửi tín hiệu dừng dây chuyền viết kịch bản và đóng trình duyệt Chrome.",
        )

    def get_project_outputs(self, ma_id: str) -> Dict[str, Any]:
        """Đọc toàn bộ kết quả đã lưu của 1 mã dự án (Prompt Step 2, Kết quả Step 2, SEO Pack, Kịch bản, Thumbnail, Video MP4)."""
        ideas = self.load_saved_ideas()
        idea = next((it for it in ideas if it.get("ma_id") == ma_id), {})
        proj_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_proj_dir = (Path(f_dir) / ma_id) if f_dir else proj_dir

        def _read_safe(fname: str) -> str:
            for base_d in (
                proj_dir,
                final_proj_dir,
                proj_dir / "renders",
                final_proj_dir / "renders",
            ):
                p = base_d / fname
                if p.exists():
                    try:
                        return p.read_text(encoding="utf-8")
                    except Exception:
                        pass
            return ""

        step2_prompt = _read_safe("step2_prompt_sent.txt") or _read_safe(
            "step2_prompt_ready.txt"
        )
        if not step2_prompt and idea:
            step2_prompt = build_step2_prompt_from_idea(idea, self.get_step2_template())

        renders_dir = proj_dir / "renders"
        mp4_path = self.resolve_project_mp4_path(ma_id)
        if mp4_path and mp4_path.exists():
            target_open_dir = mp4_path.parent
        elif final_proj_dir.exists() and any(final_proj_dir.iterdir()):
            target_open_dir = final_proj_dir
        else:
            target_open_dir = proj_dir

        thumb_files: List[Path] = []
        main_thumb_path: Optional[Path] = None
        green_thumb_path: Optional[Path] = None

        for scan_d in (
            proj_dir,
            final_proj_dir,
            renders_dir,
            final_proj_dir / "renders",
        ):
            if not scan_d.exists():
                continue
            if main_thumb_path is None:
                for cand_m in (
                    scan_d / f"{ma_id}_THUMBNAIL.png",
                    scan_d / "THUMBNAIL.png",
                    scan_d / f"{ma_id}_THUMBNAIL_1.png",
                ):
                    if cand_m.exists() and cand_m.stat().st_size > 2_000:
                        main_thumb_path = cand_m
                        break
            if green_thumb_path is None:
                for cand_g in (
                    scan_d / "THUMBNAIL-NENXANH.png",
                    scan_d / f"{ma_id}_THUMBNAIL_NENXANH.png",
                    scan_d / "script_green_images" / "green_part_01.png",
                ):
                    if cand_g.exists() and cand_g.stat().st_size > 2_000:
                        green_thumb_path = cand_g
                        break

        # Chỉ lọc ảnh cắt ngang đời cũ (w >= h); KHÔNG tự ý xóa ảnh nền xanh khổ dọc 9:16 khi mở xem chi tiết
        if green_thumb_path is not None:
            try:
                from PIL import Image as _PILImgOut
                from channels.padre_mx.backend.renderer import _is_green_plate_clean_and_large

                with _PILImgOut.open(green_thumb_path) as _im_out_chk:
                    is_horiz_legacy = _im_out_chk.width >= _im_out_chk.height
                if is_horiz_legacy and not _is_green_plate_clean_and_large(
                    green_thumb_path
                ):
                    for old_bad_g in (
                        renders_dir / "THUMBNAIL-NENXANH.png",
                        renders_dir / f"{ma_id}_THUMBNAIL_NENXANH.png",
                        proj_dir / "THUMBNAIL-NENXANH.png",
                        proj_dir / f"{ma_id}_THUMBNAIL_NENXANH.png",
                    ):
                        if old_bad_g.exists():
                            try:
                                old_bad_g.unlink()
                            except Exception:
                                pass
                    green_thumb_path = None
            except Exception:
                pass

        for p_cand in (main_thumb_path, green_thumb_path):
            if p_cand is not None and p_cand not in thumb_files:
                thumb_files.append(p_cand)

        def _encode_thumb_card(
            img_p: Optional[Path], kind: str, title: str, fallback_name: str
        ) -> Dict[str, Any]:
            import base64
            import io

            if img_p is None or not img_p.exists():
                return {
                    "kind": kind,
                    "title": title,
                    "filename": fallback_name,
                    "path": "",
                    "data_url": "",
                    "meta": "Chưa có ảnh (Bấm Vẽ/Tách Lại để ChatGPT tạo)",
                    "exists": False,
                }
            try:
                raw_b = img_p.read_bytes()
                b64_str = base64.b64encode(raw_b).decode("ascii")
                size_kb = len(raw_b) / 1024.0
                size_str = (
                    f"{size_kb / 1024.0:.2f} MB"
                    if size_kb >= 1024
                    else f"{size_kb:.0f} KB"
                )
                dim_str = "1080×1920" if kind == "green" else "1920×1080"
                try:
                    from PIL import Image

                    with Image.open(io.BytesIO(raw_b)) as im:
                        dim_str = f"{im.width}×{im.height}"
                except Exception:
                    pass
                return {
                    "kind": kind,
                    "title": title,
                    "filename": img_p.name,
                    "path": str(img_p),
                    "data_url": f"data:image/png;base64,{b64_str}",
                    "meta": f"{dim_str} • {size_str}",
                    "exists": True,
                }
            except Exception:
                return {
                    "kind": kind,
                    "title": title,
                    "filename": img_p.name,
                    "path": str(img_p),
                    "data_url": "",
                    "meta": "Lỗi đọc ảnh",
                    "exists": False,
                }

        main_card = _encode_thumb_card(
            main_thumb_path,
            "main",
            "1. Ảnh Thumbnail Chính (16:9 • 80/20 Có Chữ)",
            "THUMBNAIL.png",
        )
        green_card = _encode_thumb_card(
            green_thumb_path,
            "green",
            "2. Ảnh Nhân Vật Nền Xanh (Khổ Dọc 9:16 ChatGPT • #00FF00 Không Chữ)",
            "THUMBNAIL-NENXANH.png",
        )

        part_a_txt = _read_safe("part_a.txt")
        part_b_txt = _read_safe("part_b.txt")
        part_c_txt = _read_safe("part_c.txt")
        script_clean_txt = (
            _read_safe("PMX_FULL_SCRIPT.txt")
            or _read_safe("script_clean.txt")
            or _read_safe(f"{ma_id}_KICH_BAN.txt")
            or _read_safe("script.txt")
        )
        if not script_clean_txt and any([part_a_txt, part_b_txt, part_c_txt]):
            script_clean_txt = "\n\n".join(
                x.strip()
                for x in (part_a_txt, part_b_txt, part_c_txt)
                if x and x.strip()
            )

        step2_out = _read_safe("step2_title_thumbnail.txt")
        step3_out = _read_safe("step3_architecture.txt")
        outline_combined_parts = []
        if step2_out.strip():
            outline_combined_parts.append(
                "================================================================================\n"
                "🔥 SKILL 01 — 5 TIÊU ĐỀ ES-MX, CHẤM ĐIỂM CTR & LOCKED_TITLE (NEW CHAT #1)\n"
                "================================================================================\n"
                + step2_out.strip()
            )
        if step3_out.strip():
            outline_combined_parts.append(
                "================================================================================\n"
                "📐 SKILL 02 — GIÀN Ý CHI TIẾT 7 PHẦN ([PART 1] -> [PART 7]) & CANON CONTINUITY\n"
                "================================================================================\n"
                + step3_out.strip()
            )
        outline_combined = "\n\n".join(outline_combined_parts)

        step5_out = _read_safe("step5_audit_report.txt")
        qa_r1 = _read_safe("PMX_QA_ROUND1_LOGIC.md")
        qa_r2 = _read_safe("PMX_QA_ROUND2_QUALITY.md")
        qa_final = _read_safe("PMX_QA_FINAL.md")
        if step5_out.strip():
            audit_combined = step5_out.strip()
        else:
            audit_blocks = []
            if qa_r1.strip():
                audit_blocks.append(
                    "=== VÒNG 1: KIỂM ĐỊNH LOGIC, TUỔI TÁC, PHÁP LÝ MEXICO & CHÍNH TẢ ES-MX ===\n"
                    + qa_r1.strip()
                )
            if qa_r2.strip():
                audit_blocks.append(
                    "=== VÒNG 2: KIỂM ĐỊNH CHẤT LƯỢNG VĂN HỌC & NHỊP ĐỌC TTS ===\n"
                    + qa_r2.strip()
                )
            if qa_final.strip() and qa_final.strip() != qa_r2.strip():
                audit_blocks.append("=== BÁO CÁO QA TỔNG HỢP ===\n" + qa_final.strip())
            audit_combined = "\n\n".join(audit_blocks)

        seo_pack_txt = (
            _read_safe("00_TIEU_DE_VA_SEO_YOUTUBE.txt")
            or _read_safe("PMX_SEO_PACK.md")
            or _read_safe("seo_publish_pack.txt")
            or _read_safe(f"{ma_id}_SEO.txt")
            or step2_out
        )

        locked_title_str = (
            idea.get("locked_title")
            or (
                extract_locked_title_from_step2(step2_out, fallback_title="")
                if step2_out
                else ""
            )
            or idea.get("draft_title_ja")
            or f"Dự án Mexico #{ma_id}"
        )
        pure_chars = len(re.sub(r"\s+", "", script_clean_txt or ""))
        word_cnt = len((script_clean_txt or "").split())
        ck_out = self._get_idea_channel_key(ma_id=ma_id, idea=idea)
        tm_out = self._get_idea_thumb_mode(ma_id=ma_id, idea=idea)
        has_voice_out, voice_dur_out = self.has_valid_voice_on_disk(ma_id)
        if ck_out in ("homeless", "mafia"):
            out_thumb_cards = [main_card]
        elif tm_out == "green_only" and main_thumb_path is None:
            out_thumb_cards = [green_card]
        else:
            out_thumb_cards = [main_card, green_card]

        return {
            "ma_id": ma_id,
            "idea": idea,
            "channel_key": ck_out,
            "thumb_mode": tm_out,
            "has_voice": has_voice_out,
            "voice_duration_sec": round(voice_dur_out, 1),
            "locked_title": locked_title_str,
            "pure_char_count": pure_chars,
            "word_count": word_cnt,
            "project_dir": str(target_open_dir),
            "raw_project_dir": str(proj_dir),
            "video_mp4_path": str(mp4_path) if mp4_path else "",
            "step2_prompt": step2_prompt,
            "step2_output": step2_out,
            "step3_output": step3_out,
            "outline": outline_combined,
            "part_a": part_a_txt,
            "part_b": part_b_txt,
            "part_c": part_c_txt,
            "script_clean": script_clean_txt,
            "full_script": script_clean_txt,
            "step5_output": audit_combined,
            "audit_report": audit_combined,
            "seo_pack": seo_pack_txt,
            "thumbnails": [str(p) for p in thumb_files],
            "thumbnail_cards": out_thumb_cards,
        }

    def start_generate_thumbnails_only_async(
        self,
        ma_id: str,
        preferred_acc_id: Optional[str] = None,
        force_regenerate: bool = True,
        thumb_mode: Optional[str] = None,
        ai_provider: Optional[str] = None,
    ) -> bool:
        """Kích hoạt chạy riêng Bước tạo Thumbnail (`both`: 2 ảnh | `green_only`: chỉ 1 ảnh nền xanh 9:16) cho 1 dự án (hỗ trợ Gemini Web & ChatGPT Web)."""
        with self.lock:
            if self.is_running:
                return False
            self.is_running = True
            self.should_stop = False

        def _thumb_worker():
            session = None
            completed_ok = False
            try:
                ideas = self.load_saved_ideas()
                idea = next((it for it in ideas if it.get("ma_id") == ma_id), {}) or {
                    "ma_id": ma_id
                }
                req_prov_th = normalize_ai_provider(
                    ai_provider
                    or (
                        _infer_provider_from_acc_id(preferred_acc_id)
                        if preferred_acc_id
                        else idea.get("ai_provider")
                    )
                )
                prov_order_th = get_image_provider_fallback_order(req_prov_th)
                chosen_prov_th = prov_order_th[0]
                for p_cand in prov_order_th:
                    logged_p, _ = get_provider_logged_accounts(p_cand, force_refresh=False)
                    if logged_p:
                        chosen_prov_th = p_cand
                        break
                session = create_web_ai_session(
                    chosen_prov_th,
                    project_id=f"{ma_id}_THUMB",
                    acc_id=preferred_acc_id,
                    prefer_plus=True,
                )
                proj_dir = self.projects_dir / ma_id
                proj_dir.mkdir(parents=True, exist_ok=True)
                renders_dir = proj_dir / "renders"

                from channels.padre_mx.backend.renderer import (
                    _is_green_plate_clean_and_large,
                    is_valid_generated_thumbnail_file,
                )

                is_homeless_proj = self._get_idea_channel_key(
                    ma_id=ma_id, idea=idea
                ) in ("homeless", "mafia")
                eff_tm = (
                    "both"
                    if is_homeless_proj
                    else self._get_idea_thumb_mode(
                        ma_id=ma_id, idea=idea, thumb_mode=thumb_mode
                    )
                )
                if not is_homeless_proj and thumb_mode is not None and str(thumb_mode).strip():
                    self._update_idea_record(ma_id, thumb_mode=eff_tm)

                existing_main = next(
                    (
                        p
                        for p in (
                            proj_dir / "THUMBNAIL.png",
                            proj_dir / f"{ma_id}_THUMBNAIL.png",
                            renders_dir / "THUMBNAIL.png",
                            renders_dir / f"{ma_id}_THUMBNAIL_1.png",
                        )
                        if is_valid_generated_thumbnail_file(p)
                    ),
                    None,
                )
                existing_green = next(
                    (
                        p
                        for p in (
                            proj_dir / "THUMBNAIL-NENXANH.png",
                            renders_dir / "THUMBNAIL-NENXANH.png",
                        )
                        if _is_green_plate_clean_and_large(p)
                    ),
                    None,
                )
                prov_lbl_th = "Gemini" if chosen_prov_th == "gemini_web" else "ChatGPT"
                if (
                    not is_homeless_proj
                    and eff_tm == "both"
                    and existing_main is not None
                    and existing_green is None
                ):
                    self._emit(
                        status="running",
                        current_ma_id=ma_id,
                        current_step=f"Đang mở {prov_lbl_th} vẽ THUMBNAIL-NENXANH.png khổ dọc 9:16 từ ảnh tham chiếu THUMBNAIL.png...",
                        progress=45.0,
                        message=f"[{ma_id}] 🟩 Đang mở {prov_lbl_th} lấy {existing_main.name} làm ảnh tham chiếu (mặt & trang phục) để vẽ Ảnh Nền Xanh Khổ Dọc 9:16...",
                    )
                    if not session.open_session_tab() and not session.switch_to_another_account():
                        raise RuntimeError(
                            f"Không mở được khung chat trên {session.cfg['label']} hoặc các tài khoản dự phòng."
                        )
                    g_bytes = self._generate_chatgpt_9_16_green_from_reference_sync(
                        session=session,
                        ma_id=ma_id,
                        thumb_1080p_bytes=existing_main.read_bytes(),
                        proj_dir=proj_dir,
                        renders_dir=proj_dir,
                        idea=idea,
                        open_fresh_tab_first=True,
                        max_green_tries=2,
                    )
                    if not g_bytes and not self.should_stop:
                        try:
                            session.close_session_tab(keep_open=False)
                            session = None
                        except Exception:
                            pass
                        fb_paths = self.ensure_project_thumbnail_with_failover_sync(
                            ma_id=ma_id,
                            preferred_acc_id=None,
                            exclude_accs=set(),
                            max_failover_rounds=2,
                            thumb_mode=eff_tm,
                            ai_provider=req_prov_th,
                        )
                        if any("NENXANH" in Path(p).name.upper() for p in (fb_paths or [])):
                            g_bytes = b"fallback_ok"
                    if not g_bytes:
                        raise RuntimeError(
                            f"{prov_lbl_th} và tài khoản dự phòng chưa trả về được ảnh nền xanh khổ dọc 9:16."
                        )
                    self._update_idea_record(
                        ma_id,
                        has_thumbnail=True,
                        current_step=f"✅ Đã tạo xong THUMBNAIL-NENXANH.png khổ dọc 9:16 bằng {prov_lbl_th}",
                    )
                    self._emit(
                        status="completed",
                        current_step=f"Hoàn tất vẽ THUMBNAIL-NENXANH.png khổ dọc 9:16 bằng {prov_lbl_th}",
                        progress=100.0,
                        message=f"[{ma_id}] 🎉 Đã tạo xong THUMBNAIL-NENXANH.png (Khổ dọc 9:16 {prov_lbl_th}) tại {proj_dir}!",
                    )
                    completed_ok = True
                    return

                if force_regenerate:
                    # Đổi ngẫu nhiên sang một nhân vật ông già & bộ trang phục hoàn toàn mới khi bấm Vẽ Lại Thumbnail
                    self._get_unique_random_father_visual_profile(
                        ma_id=ma_id, idea=idea, force_new_random=True
                    )
                    old_candidates = [
                        proj_dir / "THUMBNAIL.png",
                        proj_dir / f"{ma_id}_THUMBNAIL.png",
                        proj_dir / "THUMBNAIL-NENXANH.png",
                    ]
                    if renders_dir.exists():
                        old_candidates.extend(
                            list(renders_dir.glob(f"{ma_id}_THUMBNAIL*.png"))
                            + [
                                renders_dir / "THUMBNAIL.png",
                                renders_dir / "THUMBNAIL-NENXANH.png",
                            ]
                        )
                    for old_t in old_candidates:
                        if old_t.exists():
                            try:
                                old_t.unlink()
                            except Exception:
                                pass

                step2_out = (
                    (proj_dir / "step2_title_thumbnail.txt").read_text(encoding="utf-8")
                    if (proj_dir / "step2_title_thumbnail.txt").exists()
                    else ""
                )
                step6_out = (
                    (proj_dir / "seo_publish_pack.txt").read_text(encoding="utf-8")
                    if (proj_dir / "seo_publish_pack.txt").exists()
                    else ""
                )
                locked_title = idea.get(
                    "locked_title"
                ) or extract_locked_title_from_step2(
                    step2_out, fallback_title=idea.get("draft_title_ja", ma_id)
                )

                self._emit(
                    status="running",
                    current_ma_id=ma_id,
                    current_step="STEP 7 — Đang mở ChatGPT tạo 1 Thumbnail",
                    progress=15.0,
                    message=f"[{ma_id}] 🎨 Đang mở trình duyệt {session.cfg['label']} để tạo & đánh giá 1 Thumbnail (6 dòng chữ)...",
                )
                if not session.open_session_tab() and not session.switch_to_another_account():
                    raise RuntimeError(
                        f"Không mở được khung chat trên {session.cfg['label']} hoặc các tài khoản dự phòng."
                    )

                paths = self.generate_and_verify_three_thumbnails_sync(
                    session=session,
                    ma_id=ma_id,
                    locked_title=locked_title,
                    step2_out=step2_out,
                    step6_out=step6_out,
                    idea=idea,
                    proj_dir=proj_dir,
                    renders_dir=proj_dir,
                    thumb_mode=eff_tm,
                )
                req_cnt_th = 1 if (is_homeless_proj or eff_tm == "green_only") else 2
                if len(paths) < req_cnt_th and not self.should_stop:
                    try:
                        session.close_session_tab(keep_open=False)
                        session = None
                    except Exception:
                        pass
                    fb_paths = self.ensure_project_thumbnail_with_failover_sync(
                        ma_id=ma_id,
                        preferred_acc_id=None,
                        exclude_accs=set(),
                        max_failover_rounds=2,
                        thumb_mode=eff_tm,
                        ai_provider=req_prov_th,
                    )
                    if fb_paths:
                        paths = fb_paths
                self._update_idea_record(
                    ma_id,
                    current_step=f"✅ Đã tạo xong {len(paths)}/{req_cnt_th} Ảnh Thumbnail trong thư mục Dự án",
                )
                self._emit(
                    status="completed",
                    current_step="Hoàn tất Thumbnail",
                    progress=100.0,
                    message=f"[{ma_id}] 🎉 Đã tạo xong {len(paths)}/{req_cnt_th} Ảnh Thumbnail ({'Chỉ 1 Nền Xanh 9:16' if eff_tm == 'green_only' else 'Bộ Thumbnail'}) tại {proj_dir}!",
                )
                completed_ok = True
            except Exception as e:
                self._emit(
                    status="error",
                    current_step="Lỗi tạo Thumbnail",
                    message=f"[{ma_id}] ❌ Lỗi tạo Thumbnail: {str(e)}",
                )
            finally:
                if session is not None:
                    session.close_session_tab(keep_open=not completed_ok)
                with self.lock:
                    self.is_running = False

        threading.Thread(target=_thumb_worker, daemon=True).start()
        return True


sys.modules["channels.padre_mx.backend.chatgpt_web_client"] = sys.modules[__name__]
