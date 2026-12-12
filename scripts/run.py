#! /usr/bin/env python3
"""统一启动器：apa 命令入口，把参数转给 cli.main。"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from apa.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
