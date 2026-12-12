"""链接核验：报告里每一个可点的链接，都要说清它到底是什么。

为什么必须做：样例数据里一个编造的京东 id，点开可能正好是别人的 iPhone。
把这种链接写成「查看商品页」，就是拿用户的信任换一个漂亮的按钮。

核验分两层：
1. 结构核验（离线、永远可跑）：域名是否对应平台、链接里的商品 id 是否等于候选自己的 goods_id。
2. 内容核验（有网才跑）：打开页面取标题，和候选标题做字符 n-gram 相似度。
   京东在机房 IP 常返回频控页，这时状态是 unverifiable——不许当成通过。
"""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Any

from .features import char_ngrams, jaccard

PRODUCT_HOSTS = {
    "jd": ("item.jd.com", "item.m.jd.com", "u.jd.com"),
    "pdd": ("mobile.yangkeduo.com", "yangkeduo.com"),
    "taobao": ("detail.tmall.com", "item.taobao.com", "detail.taobao.com"),
}
SOURCE_HOSTS = {
    "smzdm": ("smzdm.com",),
    "bili": ("bilibili.com", "b23.tv"),
    "xhs": ("xiaohongshu.com", "xhslink.com"),
}
DEMO_HOSTS = ("example.com", "example.org")

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
FREQ_WORDS = ("频控", "验证", "验证码", "滑块", "安全验证", "登录", "passport", "京东(JD.COM)")


def classify(url: str, platform: str = "", goods_id: str = "") -> str:
    """返回 product / source / demo / unknown。"""
    if not url:
        return "none"
    low = url.lower()
    if any(h in low for h in DEMO_HOSTS):
        return "demo"
    for p, hosts in PRODUCT_HOSTS.items():
        if any(h in low for h in hosts):
            return "product"
    for _p, hosts in SOURCE_HOSTS.items():
        if any(h in low for h in hosts):
            return "source"
    return "unknown"


def id_matches(url: str, goods_id: str) -> bool | None:
    """链接里的 id 与候选 id 是否一致。None = 链接里没有 id 可比。"""
    if not goods_id:
        return None
    ids = re.findall(r"(\d{6,})", url or "")
    if not ids:
        return None
    return goods_id in ids


def _page_title(url: str, timeout: int = 15) -> tuple[str, str]:
    """取页面标题。返回 (title, note)。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(60000).decode("utf-8", "ignore")
            final = resp.geturl()
    except Exception as exc:  # 网络/403/404 都算取不到
        return "", f"{type(exc).__name__}"
    m = _TITLE_RE.search(body)
    title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
    if any(w in title for w in FREQ_WORDS):
        return "", "页面是登录/频控页，取不到真实标题"
    return title, ("redirect:" + final if final != url else "")


def check_one(cand: dict[str, Any], online: bool = True) -> dict[str, Any]:
    url = cand.get("url") or ""
    platform = cand.get("platform") or ""
    goods_id = str(cand.get("goods_id") or "")
    kind = classify(url, platform, goods_id)
    out: dict[str, Any] = {"url": url, "kind": kind, "platform": platform,
                           "goods_id": goods_id, "ok": False, "status": "", "sim": None,
                           "page_title": "", "note": ""}

    if kind == "none":
        out.update(status="no_url", note="没有链接")
        return out
    if kind == "demo":
        out.update(status="demo", note="样例数据的虚构链接，不可当商品页")
        return out
    if kind == "unknown":
        out.update(status="unknown_host", note="域名不在已知平台里")
        return out

    if kind == "source":
        # 导购/测评文：能点，但只能叫「参考来源」，不能冒充商品页。
        # 注意：文章的 id 跟商品 id 不是一回事，这里不做 id 比对。
        out.update(ok=True, status="source_ok", note="导购/测评原文，非商品页")
        return out

    match = id_matches(url, goods_id)
    if match is False:
        out.update(status="id_mismatch", note=f"链接里的 id 不是这款的 {goods_id}")
        return out

    if not online:
        out.update(status="unverified", note="未做内容核验（离线）")
        return out

    title, note = _page_title(url)
    if not title:
        out.update(status="unverifiable", note=note or "取不到页面标题")
        return out
    sim = jaccard(char_ngrams(cand.get("title", "")), char_ngrams(title))
    out.update(page_title=title, sim=round(sim, 3))
    if sim >= 0.25:
        out.update(ok=True, status="title_match", note=f"标题相似度 {sim:.2f}")
    else:
        out.update(status="title_mismatch", note=f"页面标题对不上（{title[:40]}）")
    return out


def verify_funnel(funnel: dict[str, Any], online: bool = True) -> dict[str, Any]:
    rows = [check_one(c, online=online) for c in (funnel.get("candidates") or [])]
    return {
        "checked": len(rows),
        "ok": sum(1 for r in rows if r["ok"]),
        "bad": sum(1 for r in rows if r["kind"] in ("product",) and not r["ok"]),
        "synthetic": bool(funnel.get("synthetic")),
        "rows": rows,
    }


def build(funnel_path: str, online: bool = True) -> dict[str, Any]:
    with open(funnel_path, encoding="utf-8") as fh:
        f = json.load(fh)
    return verify_funnel(f, online=online)
