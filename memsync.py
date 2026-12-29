"""CLI 入口：`python memsync.py <command>`，可在任意目录运行。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from memsync.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())