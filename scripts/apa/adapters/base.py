"""适配器基类。

每个数据源实现三件事：能不能用（probe）、怎么拿（fetch）、拿到的是什么档（tier）。
上层只跟 AdapterResult 打交道，不关心底下是 MCP、CLI 还是本地文件。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AdapterResult:
    ok: bool
    tier: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    item: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    notes: list[str] = field(default_factory=list)
    source: str = ""
    needs_login: bool = False   # 区分「失败」与「等用户登录」——后者是可恢复的

    @property
    def degraded(self) -> bool:
        return self.tier in ("public", "manual", "unknown")


class Adapter:
    name: str = "base"
    platform: str = ""
    tier: str = "unknown"
    supports_reviews: bool = True
    supports_catalog: bool = False

    def probe(self) -> tuple[bool, str]:
        raise NotImplementedError

    def fetch(self, **kwargs: Any) -> AdapterResult:
        raise NotImplementedError

    def describe(self) -> dict[str, Any]:
        ok, reason = self.probe()
        return {
            "name": self.name,
            "platform": self.platform,
            "tier": self.tier,
            "available": ok,
            "reason": reason,
            "supports_reviews": self.supports_reviews,
            "supports_catalog": self.supports_catalog,
        }
