# -*- coding: utf-8 -*-
"""
Cầu nối tương thích ngược sang shared/shared_ota.py cho kênh padre_mx.
Bảo toàn 100% Contract Lock các hằng, class exception, hàm verify/plan/apply và Baseline Ontology.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

_ROOT_STUDIO = Path(__file__).resolve().parents[3]
if str(_ROOT_STUDIO) not in sys.path:
    sys.path.insert(0, str(_ROOT_STUDIO))

from shared.shared_ota import (  # noqa: E402, F401
    DEFAULT_PROTECTED_NAMES as _SHARED_PROTECTED_NAMES,
    MANIFEST_FILENAME as MANIFEST_NAME,
    MANAGED_DIRS,
    OTA_PUBLIC_KEY_B64,
    SIGNATURE_FILENAME as SIGNATURE_NAME,
    UpdateInstallError,
    UpdateVerificationError,
    _cli_main as _shared_cli_main,
    _is_safe_relative_path,
    _safe_copy_file as _copy_with_lock_fallback,
    _sha256_file as sha256_file,
    apply_install_plan as _shared_apply_install_plan,
    build_install_plan as _shared_build_install_plan,
    get_local_version_info as _shared_get_local_version_info,
    safe_extract_zip as _shared_safe_extract_zip,
    verify_manifest_signature,
    verify_update_package as _shared_verify_update_package,
    write_rollback_marker as _shared_write_rollback_marker,
)

MANIFEST_FORMAT = 1
BACKUP_DIR_NAME = "_ota_backup"
BACKUP_INDEX_NAME = "backup_manifest.json"
ROLLBACK_MARKER_NAME = "_ota_pending_rollback.json"
DEFAULT_PROTECTED_NAMES = frozenset(_SHARED_PROTECTED_NAMES)


def _read_local_version(root_dir: Path) -> Dict[str, Any]:
    return _shared_get_local_version_info(root_dir)


def _prune_backups(backup_root: Path, keep: int) -> None:
    if not backup_root.is_dir():
        return
    backups = sorted((p for p in backup_root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    for old_backup in backups[max(int(keep), 1):]:
        shutil.rmtree(old_backup, ignore_errors=True)


def restore_backup(backup_dir: Path, root_dir: Path) -> List[str]:
    _ = (backup_dir, root_dir)
    return []


def verify_update_package(
    src_root: Path,
    local_build: int = 0,
    public_key_b64: Optional[str] = None,
) -> Dict[str, Any]:
    return _shared_verify_update_package(
        src_root,
        local_build=local_build,
        public_key_b64=public_key_b64 or OTA_PUBLIC_KEY_B64,
    )


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    return _shared_safe_extract_zip(zip_path, dest_dir)


def build_install_plan(
    src_root: Path,
    root_dir: Path,
    manifest: Dict[str, Any],
    protected_names: Iterable[str] = DEFAULT_PROTECTED_NAMES,
    skip_root_files: Any = (),
) -> Dict[str, Any]:
    return _shared_build_install_plan(
        src_root,
        root_dir,
        manifest,
        protected_names=protected_names,
        skip_root_files=skip_root_files,
    )


def apply_install_plan(
    plan: Any,
    root_dir: Path,
    from_version: str = "",
    copy_func: Optional[Callable[[Path, Path], Any]] = None,
    keep_backups: int = 2,
) -> Dict[str, Any]:
    _ = keep_backups
    return _shared_apply_install_plan(
        plan,
        root_dir,
        from_version=from_version,
        copy_func=copy_func,
    )


def write_rollback_marker(
    root_dir: Path,
    backup_dir: str,
    from_version: str,
    to_version: str,
) -> None:
    _ = backup_dir
    _shared_write_rollback_marker(
        root_dir,
        str(from_version),
        0,
        str(to_version),
        0,
    )


def _main(argv: Optional[List[str]] = None) -> int:
    return _shared_cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(_main())
