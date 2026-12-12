"""适配器注册表 + 降级链。

调用顺序永远是：结构化接口 → 登录态浏览器 → 本地文件 → 失败。
每一次降级都记录在 log 里，最终写进报告，不允许"悄悄降级"。
"""
from __future__ import annotations

from typing import Any, Callable

from .base import Adapter, AdapterResult
from .browser_review import BrowserReviewAdapter
from .cn_scraper import CnScraperCatalogAdapter
from .local_json import LocalJSONAdapter
from .pddcli import PddCliAdapter

# 评论源（按优先级）
REVIEW_CHAIN: dict[str, list[Callable[..., Adapter]]] = {
    "pdd": [lambda **kw: PddCliAdapter()],
    "jd": [lambda **kw: BrowserReviewAdapter(platform="jd")],
    "taobao": [lambda **kw: BrowserReviewAdapter(platform="taobao")],
    "manual": [],
}

# 商品目录源
CATALOG_CHAIN: dict[str, list[Callable[..., Adapter]]] = {
    "jd": [lambda **kw: CnScraperCatalogAdapter(platform="jd")],
    "taobao": [lambda **kw: CnScraperCatalogAdapter(platform="taobao")],
    "pdd": [lambda **kw: PddCliAdapter()],
}


def available_adapters(platform: str, purpose: str = "reviews", **kw: Any) -> list[Adapter]:
    chain = REVIEW_CHAIN if purpose == "reviews" else CATALOG_CHAIN
    out = []
    for factory in chain.get(platform, []):
        try:
            a = factory(**kw)
        except TypeError:
            a = factory()
        if purpose == "reviews" and not a.supports_reviews:
            continue
        if purpose == "catalog" and not a.supports_catalog:
            continue
        ok, _ = a.probe()
        if ok:
            out.append(a)
    return out


def fetch_reviews(
    platform: str,
    local_path: str | None = None,
    on_log: Callable[[str], None] | None = None,
    **kwargs: Any,
) -> tuple[AdapterResult, list[str]]:
    log: list[str] = []

    def note(msg: str) -> None:
        log.append(msg)
        if on_log:
            on_log(msg)

    adapters = available_adapters(platform, "reviews", **kwargs)
    need_login = False
    for a in adapters:
        note(f"尝试 {a.name}（档位 {a.tier}）")
        res = a.fetch(**kwargs)
        if res.ok and res.rows:
            note(f"{a.name} 成功，{len(res.rows)} 条")
            return res, log
        if getattr(res, "needs_login", False):
            need_login = True
            note(f"{a.name} 需要登录后重试：{res.error}")
        else:
            note(f"{a.name} 未取到数据：{res.error or '空结果'}")

    if local_path:
        note("降级到本地文件")
        res = LocalJSONAdapter(local_path, platform=platform).fetch()
        if res.ok and res.rows:
            return res, log
        note(f"本地文件不可用：{res.error}")

    note("全部档位失败")
    if need_login:
        hint = (f"{platform} 已就绪但未登录：请在浏览器完成扫码登录后重跑同一命令，"
                f"无需改任何配置")
    else:
        hint = f"{platform} 无可用评论源：请提供评论文件，或先完成该平台登录态配置"
    return AdapterResult(ok=False, tier="unknown", error=hint, needs_login=need_login), log


def describe_all(platforms: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"reviews": {}, "catalog": {}}
    for p in platforms:
        out["reviews"][p] = [a.describe() for a in available_adapters(p, "reviews")]
        out["catalog"][p] = [a.describe() for a in available_adapters(p, "catalog")]
    return out
