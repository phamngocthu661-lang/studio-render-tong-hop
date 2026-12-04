# -*- coding: utf-8 -*-
"""
Cầu nối OTA của kênh nhat_drama sang shared/shared_ota.py (Ed25519 Signed OTA).
Giữ nguyên 100% Contract Lock cho server.py, pipeline.py và Baseline Ontology.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, Optional

_ROOT_STUDIO = Path(__file__).resolve().parents[3]
if str(_ROOT_STUDIO) not in sys.path:
    sys.path.insert(0, str(_ROOT_STUDIO))

from shared.shared_ota import (  # noqa: E402, F401
    APP_DEFAULT_META,
    DEFAULT_PROTECTED_NAMES as PROTECTED_CUSTOMER_PATHS,
    _fetch_remote_version_json,
    _hot_reload_backend_modules as _shared_hot_reload_backend_modules,
    _safe_copy_file,
    _schedule_app_restart,
    _stop_running_workers,
    apply_github_update as _shared_apply_github_update,
    check_for_github_update as _shared_check_for_github_update,
    get_local_version_info as _shared_get_local_version_info,
    parse_version_tuple,
    resolve_root_dir,
)

DEFAULT_GITHUB_REPO = APP_DEFAULT_META["STUDIO_RENDER_TONG_HOP"]["repo"]
DEFAULT_GITHUB_BRANCH = APP_DEFAULT_META["STUDIO_RENDER_TONG_HOP"]["branch"]
DEFAULT_VERSION = APP_DEFAULT_META["STUDIO_RENDER_TONG_HOP"]["version"]
DEFAULT_BUILD_NUMBER = int(APP_DEFAULT_META["STUDIO_RENDER_TONG_HOP"]["build_number"])


def _resolve_root_dir(root_dir: Optional[Path] = None) -> Path:
    return resolve_root_dir(root_dir)


def get_local_version_info(root_dir: Optional[Path] = None) -> Dict[str, Any]:
    return _shared_get_local_version_info(resolve_root_dir(root_dir))


def check_for_github_update(root_dir: Optional[Path] = None, force_refresh: bool = False) -> Dict[str, Any]:
    return _shared_check_for_github_update(resolve_root_dir(root_dir), force_refresh=force_refresh)


def _hot_reload_backend_modules(adas_engine: Any = None, pipeline: Any = None) -> None:
    _ = (adas_engine, pipeline)
    _shared_hot_reload_backend_modules()


def _stop_all_tasks_and_subprocesses(adas_engine: Any = None, pipeline: Any = None) -> None:
    _stop_running_workers(resolve_root_dir(), "STUDIO_RENDER_TONG_HOP", 8899, adas_engine=adas_engine, pipeline=pipeline)


def _schedule_full_application_reset(root_dir: Path) -> None:
    _schedule_app_restart(resolve_root_dir(root_dir), 8899, "Studio_Render_Tong_Hop_UI")


def apply_github_update(
    root_dir: Optional[Path] = None,
    adas_engine: Any = None,
    pipeline: Any = None,
    restart_app: bool = True,
) -> Dict[str, Any]:
    return _shared_apply_github_update(
        resolve_root_dir(root_dir),
        adas_engine=adas_engine,
        pipeline=pipeline,
        restart_app=restart_app,
    )
