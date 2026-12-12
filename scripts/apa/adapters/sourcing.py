"""上层漏斗的信源适配器。

与 adapters/ 里那批「评论源」的区别：
  评论源回答「这款商品的用户怎么说」
  信源回答「市面上有哪些款值得看」

四路信源的角色分工（不是并列的四个爬虫）：
  jd_rank   产出候选商品（价格 + 评价数 + 销量文案）
  zhidemai  产出候选商品（跨商城，能把好价转成具体 SKU）
  bili      只产出口碑热度（mentions），不产候选
  xhs       只产出口碑热度（mentions），只读，默认辅助

接口约定：provider(plan) -> list[dict]
  无法运行时抛 SourceUnavailable，让上层把原因写进日志，而不是静默返回空。
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from typing import Any, Callable

from ..browser import BrowserSession, pick

TIMEOUT = 25


class SourceUnavailable(RuntimeError):
    """信源当前不可用（缺依赖 / 未登录 / 风控 / 无凭据）。"""


# ---------------------------------------------------------------- 浏览器闸门

def _session(platform: str):
    choice = pick(platform)
    if not choice.usable:
        raise SourceUnavailable(choice.reason)
    return BrowserSession(choice, slow_mo=60)


def _need(obj: Any) -> None:
    if not obj:
        raise SourceUnavailable("未取到任何条目（页面结构变化或被风控）")


# ---------------------------------------------------------------- 京东榜单

_JD_SEARCH_JS = """
() => {
  const pick = (root, sel) => { const e = root.querySelector(sel); return e ? (e.innerText || '').trim() : ''; };
  const cards = [...document.querySelectorAll('li.gl-item')];
  return cards.map(li => {
    const a = li.querySelector('.p-name a');
    let href = a ? a.getAttribute('href') : '';
    if (href && href.startsWith('//')) href = 'https:' + href;
    const txt = li.innerText || '';
    const m = txt.match(/已售\\s*[\\d.]+\\s*[万亿]?\\+?/);
    return {
      title: (pick(li, '.p-name em') || pick(li, '.p-name')).replace(/\\s+/g, ' ').trim(),
      url: href,
      price: pick(li, '.p-price i'),
      review_count: pick(li, '.p-commit strong a') || pick(li, '.p-commit'),
      sales_text: m ? m[0] : ''
    };
  }).filter(x => x.title);
}
"""


def jd_rank(plan: dict) -> list[dict]:
    """京东搜索页按销量排序。公开页，不需要登录，但会被风控降级。"""
    kw = plan["keywords"][0] if plan.get("keywords") else plan["category"]
    url = ("https://search.jd.com/Search?keyword=" + urllib.parse.quote(kw)
           + "&enc=utf-8&sort=sort_totl_sales")
    out: list[dict] = []
    with _session("jd") as s:
        page = s.new_page(url)
        try:
            page.wait_for_selector("li.gl-item", timeout=7000)
        except Exception:
            pass
        rows = page.evaluate(_JD_SEARCH_JS) or []
        for r in rows:
            r["platform"] = "jd"
            if not r.get("url"):
                continue
            out.append(r)
    _need(out)
    return out


# ---------------------------------------------------------------- 什么值得买

def zhidemai(plan: dict) -> list[dict]:
    """优先走官方开放平台（免签的商品检索），无凭据再退浏览器搜索页。"""
    kw = plan["category"]
    err = ""
    try:
        rows = _zhidemai_api(kw)
        if rows:
            return rows
        err = "开放平台返回 0 条"
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"

    try:
        rows = _zhidemai_browser(plan)
        if rows:
            return rows
    except Exception as exc:
        raise SourceUnavailable(f"开放平台不可用（{err}）；浏览器档也不可用（{exc}）")
    _need(rows)
    return rows


def _zhidemai_api(keyword: str) -> list[dict]:
    url = ("https://openapi.smzdm.com/v1/agent/search/list?keyword="
           + urllib.parse.quote(keyword))
    req = urllib.request.Request(url, headers={
        "User-Agent": "apa/2.0 (+skill; contact=local)",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if payload.get("error_code") not in (0, "0", None):
        raise SourceUnavailable(payload.get("error_msg") or "开放平台返回错误码")
    data = payload.get("data") or []
    flat: list[dict] = []
    for group in data:
        for item in (group if isinstance(group, list) else [group]):
            if isinstance(item, dict) and item.get("title"):
                item["platform"] = _platform_of_url(item.get("url", ""))
                flat.append(item)
    return flat


_SMZDM_JS = """
() => {
  const cards = [...document.querySelectorAll('.feed-block, li.feed-row-wide')].slice(0, 60);
  return cards.map(c => {
    const a = c.querySelector('a.feed-block-link, h2 a, a');
    const t = c.querySelector('.feed-block-title a, h2, .feed-block-title');
    const p = c.querySelector('.z-highlight, .feed-block-params-price b, .red');
    return {
      title: t ? t.innerText.trim() : '',
      url: a ? a.href : '',
      price: p ? p.innerText.trim() : '',
      sales_text: (c.innerText || '').match(/值\\s*\\d+|评论\\s*\\d+/g)?.join(' ') || ''
    };
  }).filter(x => x.title && x.url);
}
"""


def _zhidemai_browser(plan: dict) -> list[dict]:
    url = "https://search.smzdm.com/?c=home&s=" + urllib.parse.quote(plan["category"])
    with _session("smzdm") as s:
        page = s.new_page(url)
        try:
            page.wait_for_selector(".feed-block, li.feed-row-wide", timeout=10000)
        except Exception:
            pass
        rows = page.evaluate(_SMZDM_JS) or []
    for r in rows:
        r["platform"] = "smzdm"
    return rows


_SMZDM_LINKS_JS = """() => [...document.querySelectorAll('a[href*="/p/"]')].map(a => a.href)"""
_SMZDM_DETAIL_JS = """() => ({t: document.title, txt: (document.body.innerText || '').slice(0, 2500)})"""
_ART_RE = re.compile(r"^https?://(?:www\.)?smzdm\.com/p/(\d+)/?$")
_SELLERS = (("京东", "jd"), ("天猫", "taobao"), ("淘宝", "taobao"), ("拼多多", "pdd"), ("苏宁", "suning"))


def smzdm_web(plan: dict) -> list[dict]:
    """值得买网页档：未登录也能读。

    路径：搜索页取好价文章链接 → 逐篇读标题与到手价。
    开放平台（api 档）需要签名，没有 app_key 时走这条。
    """
    kw = plan["category"]
    rows: list[dict] = []
    with _session("smzdm") as s:
        page = s.new_page("https://search.smzdm.com/?c=home&s=" + urllib.parse.quote(kw))
        page.wait_for_timeout(2500)
        for _ in range(3):
            page.mouse.wheel(0, 1600)
            page.wait_for_timeout(700)
        hrefs = page.evaluate(_SMZDM_LINKS_JS) or []
        arts: list[str] = []
        for h in hrefs:
            m = _ART_RE.match((h or "").split("#")[0])
            if m and m.group(1) not in arts:
                arts.append(m.group(1))
        if not arts:
            raise SourceUnavailable("搜索页没有解析到好价文章链接")
        for aid in arts[:10]:
            url = f"https://www.smzdm.com/p/{aid}/"
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1500)
                d = page.evaluate(_SMZDM_DETAIL_JS) or {}
            except Exception:
                continue
            title = _clean_zdm_title(d.get("t", ""))
            if not title or kw not in title:
                continue
            txt = d.get("txt", "")
            rows.append({
                "title": title,
                "url": url,
                "price": _zdm_price(txt),
                "review_count": _zdm_reviews(txt),
                "platform": _zdm_seller(txt) or "smzdm",
                "kind": "product",
                "desc": _zdm_body(txt, title),
            })
    _need(rows)
    return rows


def _zdm_body(txt: str, title: str) -> str:
    """正文摘要：剥掉导航和推荐位，只留标题之后的产品描述。"""
    t = txt or ""
    key = (title or "")[:12]
    if key:
        i = t.find(key)
        if i > 0:
            t = t[i:]
    t = re.sub(r"\s+", " ", t)
    # 去掉「大家都在看 / 排行榜 / 我的兴趣」这类导航残留
    for junk in ("大家都在看", "排行榜", "我的兴趣", "兴趣管理"):
        t = t.replace(junk, " ")
    return t[:800]


def _clean_zdm_title(t: str) -> str:
    t = (t or "").split("多少钱")[0]
    t = t.replace("-什么值得买", "").replace("_什么值得买", "")
    t = re.sub(r"^【[^】]*】", "", t)
    return t.strip(" -_|")


def _zdm_price(txt: str) -> str:
    for pat in (r"(?:到手价|券后|实付|折后)[^\d]{0,8}(\d{2,5}(?:\.\d+)?)",
                r"[¥￥]\s*(\d{2,5}(?:\.\d+)?)",
                r"(\d{2,5}(?:\.\d+)?)\s*元"):
        m = re.search(pat, txt)
        if m:
            return m.group(1) + "元"
    return ""


def _zdm_reviews(txt: str) -> str:
    """好价页上能看到的评论数/购买人数，拿不到就空串。"""
    for pat in (r"(\d+)\s*条评论", r"(\d+)\s*人(?:已)?(?:购买|买过|付款)"):
        m = re.search(pat, txt)
        if m:
            return m.group(1)
    return ""


def _zdm_seller(txt: str) -> str:
    best, name = None, ""
    for label, code in _SELLERS:
        i = txt.find(label)
        if i >= 0 and (best is None or i < best):
            best, name = i, code
    return name


# ---------------------------------------------------------------- B站（只产热度）

def bili(plan: dict) -> list[dict]:
    kw = plan["category"]
    url = "https://search.bilibili.com/all?keyword=" + urllib.parse.quote(kw)
    rows: list[dict] = []
    with _session("bili") as s:
        page = s.new_page(url)
        try:
            page.wait_for_selector(".bili-video-card", timeout=10000)
        except Exception:
            pass
        rows = page.evaluate("""
        () => [...document.querySelectorAll('.bili-video-card')].slice(0, 30).map(c => {
          const t = c.querySelector('.bili-video-card__info--tit');
          const a = c.querySelector('a');
          return {title: t ? t.getAttribute('title') || t.innerText.trim() : '',
                  url: a ? a.href : '', kind: 'mention', platform: 'bili'};
        }).filter(x => x.title)
        """) or []
    _need(rows)
    return rows


# ---------------------------------------------------------------- 小红书（只产热度）

def xhs(plan: dict) -> list[dict]:
    """只读公开搜索结果。不碰账号动作、不发布、不点赞。

    已知风险：小红书对自动化访问会限流甚至提示"疑似第三方工具"，
    所以这里只取标题层面，且失败即放弃，不做任何重试与规避。
    """
    kw = plan["category"]
    url = "https://www.xiaohongshu.com/search_result?keyword=" + urllib.parse.quote(kw)
    with _session("xhs") as s:
        page = s.new_page(url)
        try:
            page.wait_for_selector("section.note-item", timeout=10000)
        except Exception:
            pass
        rows = page.evaluate("""
        () => [...document.querySelectorAll('section.note-item')].slice(0, 30).map(c => {
          const t = c.querySelector('.title span, .footer .title');
          const a = c.querySelector('a');
          return {title: t ? t.innerText.trim() : '', url: a ? a.href : '',
                  kind: 'mention', platform: 'xhs'};
        }).filter(x => x.title)
        """) or []
    _need(rows)
    return rows


# ---------------------------------------------------------------- 工具

def _platform_of_url(url: str) -> str:
    u = (url or "").lower()
    if "yangkeduo" in u or "pinduoduo" in u:
        return "pdd"
    if "taobao" in u or "tmall" in u:
        return "taobao"
    if "jd.com" in u:
        return "jd"
    if "smzdm" in u:
        return "smzdm"
    return ""


_REGISTRY: dict[str, Callable[[dict], list[dict]]] = {
    "jd_rank": jd_rank,
    "zhidemai": zhidemai,
    "smzdm_web": smzdm_web,
    "bili": bili,
    "xhs": xhs,
}

# 这两个只产 mentions，不进候选池
MENTION_ONLY = {"bili", "xhs"}


def providers(names: list[str]) -> dict[str, Callable[[dict], list[dict]]]:
    return {n: _REGISTRY[n] for n in names if n in _REGISTRY}
