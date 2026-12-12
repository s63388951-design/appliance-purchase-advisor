"""本地 JSON 适配器：0 号档位，也是所有自动化档失败后的终点。

只要用户能提供一份评论文件（自己导出、别人给的、或上一轮抓取的落盘），
整条分析链路就能跑起来。这也是"可离线验证"的基础。
"""
from __future__ import annotations

import json
import os
from typing import Any

from .base import Adapter, AdapterResult


class LocalJSONAdapter(Adapter):
    name = "local_json"
    supports_catalog = True

    def __init__(self, path: str, platform: str = "jd", tier: str = "manual") -> None:
        self.path = path
        self.platform = platform
        self.tier = tier

    def probe(self) -> tuple[bool, str]:
        if not self.path:
            return False, "未提供文件路径"
        if not os.path.exists(self.path):
            return False, f"文件不存在: {self.path}"
        return True, self.path

    def fetch(self, **kwargs: Any) -> AdapterResult:
        ok, reason = self.probe()
        if not ok:
            return AdapterResult(ok=False, tier=self.tier, error=reason, source=self.name)
        try:
            with open(self.path, encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            return AdapterResult(ok=False, tier=self.tier, error=f"读取失败: {exc}", source=self.name)

        rows, item = [], {}
        if isinstance(payload, list):
            rows = payload
        elif isinstance(payload, dict):
            rows = payload.get("reviews") or payload.get("comments") or payload.get("rows") or []
            item = payload.get("item") or {}
        return AdapterResult(
            ok=True,
            tier=payload.get("tier", self.tier) if isinstance(payload, dict) else self.tier,
            rows=rows,
            item=item,
            source=self.name,
            notes=[f"本地文件载入 {len(rows)} 条"],
        )
