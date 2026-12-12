"""淘宝 / 京东商品目录适配器：包装 cn-scraper-mcp（MIT）。

重要边界：这个项目只有 search 和 product 两个工具，**没有评论工具**。
所以它只能解决「候选商品 + 价格 + 规格 + 店铺」这一段，
评论必须走别的档。把它当评论源用，会静默返回空结果并污染结论。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any

from .base import Adapter, AdapterResult


class CnScraperCatalogAdapter(Adapter):
    name = "cn_scraper_mcp"
    tier = "browser"          # 京东档依赖 CDP 登录态，淘宝档走 curl_cffi
    supports_reviews = False  # 关键声明：不提供评论
    supports_catalog = True

    def __init__(self, platform: str = "jd", binary: str = "cn-scraper-mcp", timeout: int = 90) -> None:
        self.platform = platform
        self.binary = binary
        self.timeout = timeout

    def probe(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        if not path:
            return False, "未安装 cn-scraper-mcp（pip install cn-scraper-mcp）"
        return True, path

    def fetch(self, keyword: str = "", **kwargs: Any) -> AdapterResult:
        """这里只做商品检索。真正的 MCP 调用由宿主 agent 发起，
        脚本侧保留同构入口，便于无 MCP 环境下的冒烟测试。"""
        ok, reason = self.probe()
        if not ok:
            return AdapterResult(ok=False, tier=self.tier, error=reason, source=self.name)
        if not keyword:
            return AdapterResult(ok=False, tier=self.tier, error="缺少关键词", source=self.name)

        tool = f"{self.platform}_search"
        cmd = [self.binary, "--tool", tool, "--query", keyword, "--json"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=self.timeout)
        except (subprocess.TimeoutExpired, OSError) as exc:
            return AdapterResult(ok=False, tier=self.tier, error=str(exc)[:200], source=self.name)

        if proc.returncode != 0:
            return AdapterResult(
                ok=False, tier=self.tier, error=(proc.stderr or "")[:300], source=self.name
            )
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return AdapterResult(ok=False, tier=self.tier, error="输出非 JSON", source=self.name)

        rows = payload.get("results") or payload.get("items") or []
        return AdapterResult(
            ok=True, tier=self.tier, rows=rows, source=self.name,
            notes=["仅商品目录（价格/规格/店铺），不含评论；评论需另走适配器"],
        )
