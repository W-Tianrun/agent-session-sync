"""本机身份：机器 id（与 DSH 插件一致：hostname 小写、非字母数字转短横线）。"""

from __future__ import annotations

import os
import re
from typing import Optional


def machine_id(explicit: Optional[str] = None) -> str:
    raw = explicit or os.environ.get("MEMSYNC_MACHINE") or os.environ.get("COMPUTERNAME") or "unknown"
    cleaned = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return cleaned or "unknown"