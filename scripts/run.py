#!/usr/bin/env python3
"""统一入口。

存在的理由：直接 `python3 scripts/apa/cli.py` 会因相对导入失败。
任何 agent 只要会用 shell，就能跑这一行：

    python3 scripts/run.py doctor
    python3 scripts/run.py demo
    python3 scripts/run.py analyze --input reviews.json --platform jd --title "..."

也支持在 scripts/ 目录下用 `python3 -m apa.cli`。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from apa.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
