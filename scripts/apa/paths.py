"""数据文件定位：同一份代码要能在三种形态下找到 data/。

1. 仓库/技能目录形态：<root>/data/*.json         （scripts/apa/ 的上一级再上一级）
2. pip 安装形态：    <site-packages>/apa/data/*   （打包时随包带走）
3. 用户覆盖形态：    环境变量 APA_DATA_DIR 指向的目录

顺序：环境变量 > 技能根目录 data > 包内 data > 上上级 data。
哪一个先命中用哪一个，找不到就返回第一候选（调用方自行处理缺文件）。
"""
from __future__ import annotations

import os

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(os.path.dirname(PKG_DIR))


def candidates(name: str) -> list[str]:
    out: list[str] = []
    env = os.environ.get("APA_DATA_DIR")
    if env:
        out.append(os.path.join(env, name))
    out.append(os.path.join(SKILL_ROOT, "data", name))
    out.append(os.path.join(PKG_DIR, "data", name))
    out.append(os.path.join(os.path.dirname(SKILL_ROOT), "data", name))
    return out


def data_file(name: str) -> str:
    """返回第一个真实存在的候选；都不存在时返回首选路径。"""
    cands = candidates(name)
    for path in cands:
        if os.path.exists(path):
            return path
    return cands[0]


def exists(name: str) -> bool:
    return any(os.path.exists(p) for p in candidates(name))
