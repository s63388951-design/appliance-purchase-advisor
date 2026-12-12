"""京东 / 淘宝 评论：浏览器档（形态 A/B 自动选）。

核心原则：**不自己构造请求，监听页面自己发出的请求。**
这样签名（京东 h5st、淘宝 MTOP）由页面 JS 生成，我们不碰算法，
也不会因为签名过期而整条链路失效。

当前状态如实标注：
  - 会话管理、登录态判定、响应拦截、翻页触发：已实现并通过本机机械验证
  - 京东/淘宝真实评论产出：需在「有登录态的真实浏览器」上验证
    本沙箱无登录态，只会返回 needs_login —— 这是预期行为，不是失败
"""
from __future__ import annotations

import time
from typing import Any

from .. import browser as br
from .base import Adapter, AdapterResult

# 各平台评论接口的特征串，用于从网络流里挑出正确的响应
RESPONSE_MATCHERS = {
    "jd": ("productPageComments", "comment/productPageComments"),
    "taobao": ("rate.taobao.com", "detailRateList", "mtop.taobao.rate"),
}

ITEM_URLS = {
    "jd": "https://item.jd.com/{sku}.html",
    "taobao": "https://item.taobao.com/item.htm?id={sku}",
}


class BrowserReviewAdapter(Adapter):
    name = "browser_review"
    tier = "browser"
    supports_reviews = True

    def __init__(self, platform: str = "jd", max_scrolls: int = 8,
                 scroll_wait_ms: int = 1600, max_rows: int = 120) -> None:
        self.platform = platform
        self.max_scrolls = max_scrolls
        self.scroll_wait_ms = scroll_wait_ms
        self.max_rows = max_rows

    def probe(self) -> tuple[bool, str]:
        choice = br.pick(self.platform)
        return choice.usable, choice.reason

    def fetch(self, sku_id: str = "", **kwargs: Any) -> AdapterResult:
        choice = br.pick(self.platform)
        if not choice.usable:
            return AdapterResult(ok=False, tier=self.tier, error=choice.reason,
                                 source=self.name, notes=["缺少浏览器依赖，非登录问题"])
        if not sku_id:
            return AdapterResult(ok=False, tier=self.tier, error="缺少 sku_id", source=self.name)

        rows: list[dict[str, Any]] = []
        try:
            with br.BrowserSession(choice) as session:
                state = session.login_state(self.platform)
                if not state["logged_in"]:
                    return AdapterResult(
                        ok=False, tier=self.tier, needs_login=True,
                        error=f"{self.platform} 未登录，无法读取评论（{state['reason']}）",
                        source=self.name,
                        notes=[f"形态：{choice.form}；完成登录后重跑即可"],
                    )

                page = session.new_page()
                matchers = RESPONSE_MATCHERS.get(self.platform, ())

                def on_response(resp: Any) -> None:
                    if len(rows) >= self.max_rows:
                        return
                    if not any(m in resp.url for m in matchers):
                        return
                    try:
                        payload = resp.json()
                    except Exception:
                        return
                    rows.extend(_extract(payload))

                page.on("response", on_response)
                page.goto(ITEM_URLS[self.platform].format(sku=sku_id),
                          wait_until="domcontentloaded", timeout=45000)
                # 滚到评论区，让页面自己发起评论请求
                for _ in range(self.max_scrolls):
                    if len(rows) >= self.max_rows:
                        break
                    page.mouse.wheel(0, 2200)
                    time.sleep(self.scroll_wait_ms / 1000)
        except Exception as exc:                      # pragma: no cover
            return AdapterResult(ok=False, tier=self.tier, error=f"浏览器档异常：{exc}",
                                 source=self.name)

        if not rows:
            return AdapterResult(
                ok=False, tier=self.tier,
                error="已登录但未捕获到评论响应：可能是页面结构变更或评论未触发加载",
                source=self.name,
                notes=["检查 RESPONSE_MATCHERS 是否需要更新"],
            )
        return AdapterResult(ok=True, tier=self.tier, rows=rows, source=self.name,
                             notes=[f"拦截到 {len(rows)} 条", f"形态：{choice.form}"])


def _extract(payload: Any) -> list[dict[str, Any]]:
    """从各家响应里掏出评论数组，尽量宽容。"""
    if not isinstance(payload, dict):
        return []
    for key in ("comments", "replies", "rateList", "rate_list", "items"):
        v = payload.get(key)
        if isinstance(v, list) and v:
            return [x for x in v if isinstance(x, dict)]
    data = payload.get("data")
    if isinstance(data, dict):
        return _extract(data)
    return []
