# -*- coding: utf-8 -*-
import sys
from pathlib import Path
from typing import Any, Dict, Optional

_STUDIO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
if str(_STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(_STUDIO_ROOT))

from shared.shared_license import (
    PLAN_LABELS,
    UnifiedLicenseManager,
    generate_license_key,
    get_machine_hwid,
    normalize_hwid_tag,
)


class LicenseManager(UnifiedLicenseManager):
    """Adapter kenh nhat_drama tro ve UnifiedLicenseManager dung chung."""

    def __init__(self, root_dir: Optional[Path] = None):
        super().__init__(root_dir=_STUDIO_ROOT, app_role="render")

    def get_license_status(self, check_online_time: bool = False) -> Dict[str, Any]:
        st = super().get_license_status(check_online_time=check_online_time)
        ok, msg, _ = self.verify_channel_access("nhat_drama")
        out = dict(st)
        out["valid"] = bool(ok)
        if not ok:
            out["message"] = msg
        return out
