"""钩子引导脚本：把 skill/ 放进 sys.path，再转交给 memsync.cli。

git 钩子由 sh 启动，不能依赖 PYTHONPATH（Windows 上分隔符会打架），
所以用这个小文件做路径引导。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from memsync.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["hook", "pre-commit"]))