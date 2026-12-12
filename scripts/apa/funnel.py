"""上层漏斗：从「一句话需求」到「3 个值得尽调的 SKU」。

为什么需要这一层
----------------
原来的 Skill 只有"筛选"没有"流入"：模型凭印象找 5 款，候选池又小又不可复现。
漏斗的作用是把候选池做宽、且每一步都可解释——**谁进的、谁被谁筛掉的、为什么**。

五层职责（与 progress.STAGE_SPEC 一一对应）
    L0 需求解析   一句话 → 品类 / 价格带 / 场景词 / 检索词组
    L1 广撒网     多信源拉候选，去重合并，目标 100+
    L2 硬筛       纯规则：类目、配件、价格带。这一步不烧算力
    L3 软排序     销量代理 + 评价数 + 参数命中 + 口碑热度，收敛到 10
    L4 候选清单   收敛到 5–6 款，连同价格与命中参数交给用户
    P1 用户选型   用户挑 2–3 款，再进评论尽调（这一步不替用户决定）

一条硬约束：**L1 的数字要真。** 信源拿不到就记 0 并说明原因，
不允许用"大约几十款"这种模糊表述把漏斗凑满。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from . import taxonomy
from .normalize import extract_ids
from .veriflink import classify as link_kind
from .paths import data_file
from .progress import Progress

_UNITS = {"万": 10_000, "亿": 100_000_000, "千": 1_000, "w": 10_000, "W": 10_000}

_SALES_RE = re.compile(r"(?:售出|已售|销量)[^\d]{0,4}([\d.]+)\s*([万亿千]?)\s*(?:件|台|套)?")
_PEOPLE_RE = re.compile(r"([\d.]+)\s*([万亿千]?)\s*人(?:买过|已买|购买|付款)")
_PRICE_RE = re.compile(r"(\d+(?:\.\d+)?)")
_MODEL_RE = re.compile(r"[A-Za-z]{2,}[-_ ]?\d{2,}[A-Za-z0-9\-]*")
_DIGITS_RE = re.compile(r"\d{6,}")


# ---------------------------------------------------------------- 配置

def load_config() -> dict[str, Any]:
    try:
        with open(data_file("funnel.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"profiles": {"standard": {}}, "sources": {}, "scoring": {},
                "exclude_words": [], "param_tokens": {}, "scene_tokens": {}}


# ---------------------------------------------------------------- 数据模型

@dataclass
class Candidate:
    cid: str
    title: str
    platform: str = ""
    url: str = ""
    shop: str = ""
    price: float | None = None
    sales_text: str = ""
    sales_low: int | None = None
    buyer_people: int | None = None
    review_count: int | None = None
    buzz: int = 0
    sources: list[str] = field(default_factory=list)
    desc: str = ""
    tier: str = "public"
    score: float = 0.0
    coverage: float = 0.0
    breakdown: dict[str, Any] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    dropped: str = ""
    out_of_band: bool = False
    ids: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        ids = self.ids or extract_ids(self.url)
        goods_id = next(iter(ids.values()), "")
        return {
            "cid": self.cid,
            "goods_id": goods_id,
            "ids": ids,
            "url_kind": link_kind(self.url, self.platform, goods_id),
            "out_of_band": self.out_of_band,
            "title": self.title,
            "platform": self.platform,
            "url": self.url,
            "shop": self.shop,
            "price": self.price,
            "desc": self.desc,
            "sales_text": self.sales_text,
            "sales_low": self.sales_low,
            "buyer_people": self.buyer_people,
            "review_count": self.review_count,
            "buzz": self.buzz,
            "sources": self.sources,
            "tier": self.tier,
            "score": round(self.score, 1),
            "coverage": round(self.coverage, 2),
            "breakdown": self.breakdown,
            "reasons": self.reasons,
            "dropped": self.dropped,
        }


# ---------------------------------------------------------------- 数值解析

def parse_count(num: str, unit: str) -> int | None:
    try:
        v = float(num)
    except (TypeError, ValueError):
        return None
    return int(v * _UNITS.get(unit or "", 1))


def parse_sales_text(text: str) -> tuple[int | None, int | None]:
    """从「1691万人买过 近15日售出超2万件」里取两个数。

    返回 (近15日销量下限, 累计买过人数)。都拿不到就是 (None, None)。
    """
    if not text:
        return None, None
    sales = None
    people = None
    m = _SALES_RE.search(text)
    if m:
        sales = parse_count(m.group(1), m.group(2))
    m2 = _PEOPLE_RE.search(text)
    if m2:
        people = parse_count(m2.group(1), m2.group(2))
    return sales, people


def parse_price(value: Any) -> float | None:
    """把「1299元」「¥1,299.5」「1299」「3200.0」都归一成数值；拿不到就 None。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    m = _PRICE_RE.search(str(value).replace(",", ""))
    if not m:
        return None
    try:
        v = float(m.group(1))
    except ValueError:
        return None
    return v if v > 0 else None


def _to_int(value: Any) -> int | None:
    """「23817」「10万+」「1.2万条评价」都尽量转成整数；转不了就 None。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    m = re.search(r"([\d.]+)\s*([万亿千]?)", str(value))
    if not m:
        return None
    return parse_count(m.group(1), m.group(2))


def parse_budget(text: str) -> tuple[float | None, float | None]:
    """「2000-3500」「2k~3.5k」「3000以下」「2500以上」都能吃。"""
    if not text:
        return None, None
    s = str(text).lower().replace("，", ",").replace("～", "-").replace("~", "-")
    s = s.replace("元", "").replace("块", "").replace(" ", "")
    mult = 1.0
    if "k" in s:
        mult = 1000.0
        s = s.replace("k", "")
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", s)]
    if not nums:
        return None, None
    if "以上" in s or "起" in s:
        return nums[0] * mult, None
    if "以下" in s or "以内" in s or "不超过" in s:
        return None, nums[0] * mult
    if len(nums) >= 2:
        lo, hi = sorted(nums[:2])
        return lo * mult, hi * mult
    return nums[0] * mult * 0.8, nums[0] * mult * 1.2


# ---------------------------------------------------------------- L0 需求解析

def plan(category: str, budget: str = "", scene: str = "", cfg: dict | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    spec = taxonomy.get(category) or {}
    params = cfg.get("param_tokens", {}).get(category, [])
    scene_toks = _scene_tokens(scene, cfg)

    base: list[str] = [category] + list(spec.get("aliases", []))[:3]
    keywords: list[str] = []
    for b in base:
        keywords.append(b)
    for t in scene_toks[:2]:
        keywords.append(f"{category} {t}")
    for p in params[:4]:
        keywords.append(f"{category} {p}")
    keywords = _uniq(keywords)[:12]

    lo, hi = parse_budget(budget)
    return {
        "category": category,
        "category_known": bool(spec),
        "budget_text": budget,
        "band": {"low": lo, "high": hi},
        "keywords": keywords,
        "param_tokens": params,
        "exclude_words": list(cfg.get("exclude_words", [])),
        "scene": scene,
        "ask": spec.get("ask", []),
        "param_weight": spec.get("param_weight"),
        "critical_issues": spec.get("critical_issues", []),
    }


def _scene_tokens(scene: str, cfg: dict) -> list[str]:
    table = cfg.get("scene_tokens", {})
    out: list[str] = []
    for key, toks in table.items():
        if key in (scene or ""):
            out.extend(toks)
    return out


def _uniq(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        k = it.strip()
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


# ---------------------------------------------------------------- L1 归一 + 去重

_ALIASES = {
    "title": ("title", "name", "goods_name", "item_name", "product_name"),
    "url": ("url", "link", "goods_url", "item_url", "clean_link", "detail_url"),
    "shop": ("shop", "mall_name", "shop_name", "seller", "brand"),
    "price": ("price", "price_1", "promo_price", "promotion_price", "current_price"),
    "review": ("review_count", "comment_cnt", "comment_count", "reviews", "review_cnt"),
    "sales": ("sales_text", "sales", "sales_desc", "rank_text", "hot_text"),
}


def _classify_source_error(exc: str | Exception) -> str:
    """把信源异常归成可恢复类别，便于降级链与报告区分。

    类目：
      login_required  需要登录/扫码
      rate_limited    风控/频控/反爬拦截
      empty           页面可访问但无条目
      parse_error     结构改版/字段解析失败
      network         超时/连接失败
      unknown         其余
    """
    msg = str(exc).lower()
    name = type(exc).__name__.lower()
    if any(k in msg for k in ("login", "登录", "扫码", "need_login", "unauthorized", "401")):
        return "login_required"
    if any(k in msg for k in ("风控", "频控", "rate", "403", "418", "captcha", "验证", "反爬", "blocked")):
        return "rate_limited"
    if "未取到任何条目" in msg or "0 条" in msg or "empty" in msg:
        return "empty"
    if any(k in msg for k in ("timeout", "timed out", "超时", "连接", "connection", "network", "proxy")):
        return "network"
    if any(k in name for k in ("timeout", "connection", "network", "proxy")):
        return "network"
    if any(k in msg for k in ("structure", "改版", "parse", "typeerror", "valueerror", "indexerror")):
        return "parse_error"
    return "unknown"


def _first(raw: dict, keys: tuple[str, ...]) -> Any:
    for k in keys:
        v = raw.get(k)
        if v not in (None, "", 0):
            return v
    return None


def from_raw(raw: dict[str, Any], source: str, cfg: dict | None = None) -> Candidate:
    cfg = cfg or load_config()
    tier = (cfg.get("sources", {}).get(source, {}) or {}).get("tier", "public")
    title = str(_first(raw, _ALIASES["title"]) or "").strip()
    url = str(_first(raw, _ALIASES["url"]) or "").strip()
    platform = raw.get("platform") or _platform_of(url) or source
    price = parse_price(_first(raw, _ALIASES["price"]))
    sales_text = str(_first(raw, _ALIASES["sales"]) or "")
    sales_low, people = parse_sales_text(sales_text)
    if raw.get("sales_low") is not None and sales_low is None:
        sales_low = int(raw["sales_low"])
    review = _to_int(_first(raw, _ALIASES["review"]))

    cid = _make_cid(platform, url, title)
    return Candidate(
        cid=cid,
        title=title,
        platform=platform,
        url=url,
        shop=str(_first(raw, _ALIASES["shop"]) or ""),
        price=price,
        sales_text=sales_text,
        sales_low=sales_low,
        buyer_people=people,
        review_count=review,
        buzz=int(raw.get("buzz") or 0),
        sources=[source],
        desc=str(raw.get("desc") or "")[:800],
        tier=str(raw.get("tier") or tier),
    )


def _platform_of(url: str) -> str:
    u = (url or "").lower()
    if "jd.com" in u or "jd.hk" in u:
        return "jd"
    if "yangkeduo" in u or "pinduoduo" in u:
        return "pdd"
    if "taobao" in u or "tmall" in u:
        return "taobao"
    if "smzdm" in u:
        return "smzdm"
    if "bilibili" in u:
        return "bili"
    if "xiaohongshu" in u or "xhslink" in u:
        return "xhs"
    return ""


def _make_cid(platform: str, url: str, title: str) -> str:
    sku = ""
    m = _DIGITS_RE.search(url or "")
    if m:
        sku = m.group(0)
    if not sku:
        m2 = _MODEL_RE.search(title or "")
        sku = (m2.group(0) if m2 else "").upper().replace(" ", "").replace("_", "-")
    if not sku:
        sku = hashlib.sha1((title or "").encode("utf-8")).hexdigest()[:10]
    return f"{platform or 'na'}:{sku}"


def _dedupe_key(c: Candidate) -> str:
    if c.cid.split(":", 1)[-1] and not c.cid.endswith(":"):
        tail = c.cid.split(":", 1)[-1]
        if len(tail) >= 6:
            return tail
    m = _MODEL_RE.search(c.title or "")
    if m:
        return "m:" + m.group(0).upper().replace(" ", "").replace("_", "-")
    return "t:" + re.sub(r"[\s\W]+", "", (c.title or ""))[:20]


def dedupe(cands: list[Candidate]) -> list[Candidate]:
    """同一款商品在多个信源出现时合并，不重复计数。

    合并规则：保留信息更全的那条，其余只贡献来源与缺失字段。
    绝不合并价格——价格冲突说明是不同规格，宁可留两条。
    """
    buckets: dict[str, list[Candidate]] = {}
    for c in cands:
        buckets.setdefault(_dedupe_key(c), []).append(c)

    out: list[Candidate] = []
    for key, group in buckets.items():
        if len(group) == 1:
            out.append(group[0])
            continue
        same_sku = key.isdigit() and len(key) >= 6
        prices = {round(g.price, 2) for g in group if g.price}
        # 标题逐字相同时，价格不同只是不同店铺/不同时间的好价，不是不同规格。
        # 这种情况必须合并，否则同一台机器会占掉 3 个候选位（投影仪实测踩过）。
        identical = len({re.sub(r"[\s\W]+", "", g.title or "") for g in group}) == 1
        if len(prices) > 1 and not same_sku and not identical:
            out.extend(group)
            continue
        group.sort(key=lambda g: (_tier_rank(g.tier), _info_score(g)), reverse=True)
        keep = group[0]
        alts: list[dict[str, Any]] = []
        if len(prices) > 1:
            alts = [{"source": g.sources[0] if g.sources else "", "price": g.price}
                    for g in group if g.price]
            keep.reasons.append("同一 SKU 多个信源价格不一致：" +
                                "、".join(f"{a['source']}¥{a['price']:.0f}" for a in alts))
        for g in group[1:]:
            keep.sources = _uniq(keep.sources + g.sources)
            for attr in ("url", "shop", "sales_text"):
                if not getattr(keep, attr) and getattr(g, attr):
                    setattr(keep, attr, getattr(g, attr))
            if keep.price is None and g.price is not None:
                keep.price = g.price
            if keep.sales_low is None and g.sales_low is not None:
                keep.sales_low = g.sales_low
            if keep.buyer_people is None and g.buyer_people is not None:
                keep.buyer_people = g.buyer_people
            if keep.review_count is None and g.review_count is not None:
                keep.review_count = g.review_count
            keep.buzz = max(keep.buzz, g.buzz)
        out.append(keep)
    out.sort(key=lambda c: (-len(c.sources), c.title))
    return out


def _info_score(c: Candidate) -> int:
    return sum(1 for v in (c.price, c.sales_low, c.review_count, c.url) if v)


def _tier_rank(tier: str) -> int:
    return {"api": 4, "browser": 3, "public": 2, "manual": 1}.get(tier, 0)


def apply_buzz(cands: list[Candidate], mentions: list[dict]) -> dict[str, int]:
    """把「测评提及」折成候选的热度分。

    只做字面命中：测评标题里出现该型号/品牌词，就算一次提及。
    不做语义推断——"空调推荐"这种泛标题不会给任何具体款加分。
    """
    if not mentions:
        return {}
    hits: dict[str, int] = {}
    for c in cands:
        title = (c.title or "").lower()
        if not title:
            continue
        model = _MODEL_RE.search(c.title or "")
        keys = []
        if model:
            keys.append(model.group(0).lower().replace(" ", ""))
        brand = (c.title or "").split(" ")[0][:4].lower()
        if brand:
            keys.append(brand)
        n_model = 0
        n_brand = 0
        for m in mentions:
            mt = (m.get("title") or "").lower().replace(" ", "")
            if model and model.group(0).lower().replace(" ", "") in mt:
                n_model += 1
            elif brand and brand in mt:
                n_brand += 1
        # 只提品牌不提型号的，最多算 1 次——避免"某某品牌测评"把所有同品牌款都抬起来
        n = n_model + (1 if n_brand else 0)
        if n:
            c.buzz = n
            hits[c.cid] = n
    return hits


# ---------------------------------------------------------------- L2 硬筛

def coarse_filter(cands: list[Candidate], pl: dict[str, Any]) -> tuple[list[Candidate], dict[str, int]]:
    """纯规则。每条被筛掉的商品都要留下可读理由。"""
    cat = pl["category"]
    tokens = [cat] + list((taxonomy.get(cat) or {}).get("aliases", []))
    exclude = pl.get("exclude_words", [])
    lo, hi = pl["band"]["low"], pl["band"]["high"]

    kept: list[Candidate] = []
    stats: dict[str, int] = {}

    def drop(c: Candidate, why: str) -> None:
        c.dropped = why
        stats[why] = stats.get(why, 0) + 1

    for c in cands:
        title = c.title or ""
        if not any(t and t in title for t in tokens):
            drop(c, "类目不符")
            continue
        hit = next((w for w in exclude if w in title), None)
        if hit:
            drop(c, f"配件/服务类（命中「{hit}」）")
            continue
        if c.price is not None:
            if lo is not None and c.price < lo:
                drop(c, "低于预算下限")
                continue
            if hi is not None and c.price > hi:
                drop(c, "超出预算上限")
                continue
        else:
            c.reasons.append("缺价格：无法校验预算，保留但降权")
        kept.append(c)
    return kept, stats


# ---------------------------------------------------------------- L3 软排序

def score_all(cands: list[Candidate], pl: dict[str, Any], cfg: dict | None = None) -> None:
    cfg = cfg or load_config()
    w = cfg.get("scoring", {})
    w_sales = float(w.get("sales", 40))
    w_rev = float(w.get("reviews", 20))
    w_par = float(w.get("param_fit", 20))
    w_buzz = float(w.get("buzz", 20))
    params = pl.get("param_tokens", [])

    for c in cands:
        parts: dict[str, Any] = {}
        total_w = 0.0
        acc = 0.0

        if c.sales_low:
            s = _sat(math.log10(c.sales_low + 1) / math.log10(200_000))
            parts["sales"] = {"raw": c.sales_low, "unit": "近15日件", "norm": round(s, 3), "w": w_sales}
            acc += w_sales * s
            total_w += w_sales
        elif c.buyer_people:
            # 累计买过人数 → 折算成保守的销量代理，并明确标注这是代理
            s = 0.65 * _sat(math.log10(c.buyer_people + 1) / math.log10(50_000_000))
            parts["sales"] = {"raw": c.buyer_people, "unit": "累计人数(代理)", "norm": round(s, 3), "w": w_sales}
            acc += w_sales * s
            total_w += w_sales

        if c.review_count:
            s = _sat(math.log10(c.review_count + 1) / math.log10(500_000))
            parts["reviews"] = {"raw": c.review_count, "norm": round(s, 3), "w": w_rev}
            acc += w_rev * s
            total_w += w_rev

        if params:
            hay = ((c.title or "") + " " + (c.desc or "")).lower()
            hits = [p for p in params if p.lower() in hay]
            s = min(1.0, len(hits) / 5.0)
            parts["param_fit"] = {"hits": hits, "norm": round(s, 3), "w": w_par}
            acc += w_par * s
            total_w += w_par

        if c.buzz:
            s = min(1.0, c.buzz / 5.0)
            parts["buzz"] = {"raw": c.buzz, "norm": round(s, 3), "w": w_buzz}
            acc += w_buzz * s
            total_w += w_buzz

        full = w_sales + w_rev + w_par + w_buzz
        c.coverage = round(total_w / full, 2) if full else 0.0
        c.score = round(100 * acc / total_w, 1) if total_w else 0.0
        c.breakdown = parts
        if c.coverage < 0.5:
            c.reasons.append("可用维度不足，分数仅供参考")


def _sat(x: float) -> float:
    return max(0.0, min(1.0, x))


# ---------------------------------------------------------------- 编排

def default_providers(names: list[str]) -> dict[str, Callable[[dict], list[dict]]]:
    from .adapters import sourcing
    return sourcing.providers(names)


def candidate_from_dict(d: dict) -> Candidate:
    """从快照重建候选。用于「复用上次 L1」时重新排序，不重新取数。"""
    return Candidate(
        cid=str(d.get("cid") or ""),
        title=str(d.get("title") or ""),
        platform=str(d.get("platform") or ""),
        url=str(d.get("url") or ""),
        shop=str(d.get("shop") or ""),
        price=d.get("price"),
        sales_text=str(d.get("sales_text") or ""),
        sales_low=d.get("sales_low"),
        buyer_people=d.get("buyer_people"),
        review_count=d.get("review_count"),
        buzz=int(d.get("buzz") or 0),
        sources=list(d.get("sources") or []),
        desc=str(d.get("desc") or ""),
        tier=str(d.get("tier") or "public"),
        out_of_band=bool(d.get("out_of_band")),
        ids=dict(d.get("ids") or {}),
    )


def _collect_l1(pl, cfg, limits, raw, pool, providers, pg):
    """L1：取候选 → 归一 → 去重。

    返回 (merged, rows_by_src, flat_count, source_failures)。
    """
    if pool is not None:
        pg.begin("L1", "复用上次快照")
        merged = [c for c in (candidate_from_dict(d) for d in pool if isinstance(d, dict)) if c.title]
        pg.metric("L1", "快照候选", len(merged), "未重新取数，直接进 L2")
        pg.end("L1", f"{len(merged)} 款（快照）")
        return merged, {}, len(merged), {}

    pg.begin("L1", f"目标 {limits['l1_target']}+")
    srcs = [k for k, v in (cfg.get("sources", {}) or {}).items() if v.get("enabled")]
    provs = providers if providers is not None else (default_providers(srcs) if raw is None else {})
    pools: dict[str, list[dict]] = dict(raw or {})
    rows_by_src: dict[str, int] = {}
    source_failures: dict[str, dict[str, str]] = {}

    for name in srcs:
        if name in pools:
            rows_by_src[name] = len(pools[name])
            pg.metric("L1", _src_label(name, cfg), rows_by_src[name], "注入数据" if raw else "")
            continue
        fn = provs.get(name)
        if not fn:
            pg.warn(f"{_src_label(name, cfg)} 无可用适配器，本轮跳过")
            source_failures[name] = {"kind": "no_adapter", "reason": "无可用适配器"}
            continue
        try:
            rows = fn(pl) or []
            pools[name] = rows
            rows_by_src[name] = len(rows)
            pg.metric("L1", _src_label(name, cfg), len(rows))
        except Exception as exc:                     # 信源挂了不能拖垮整条链
            kind = _classify_source_error(exc)
            source_failures[name] = {"kind": kind, "reason": f"{type(exc).__name__}: {exc}"}
            pg.warn(f"{_src_label(name, cfg)} 取数失败（{kind}）：{type(exc).__name__}: {exc}")

    flat: list[Candidate] = []
    mentions: list[dict] = []
    for name in srcs:
        rows = pools.get(name) or []
        for r in rows:
            if not isinstance(r, dict):
                continue
            if r.get("kind") == "mention":
                mentions.append({**r, "_src": name})
                continue
            c = from_raw(r, name, cfg)
            if c.title:
                flat.append(c)
    merged = dedupe(flat)
    apply_buzz(merged, mentions)
    pg.metric("L1", "原始条目", len(flat))
    if mentions:
        pg.metric("L1", "口碑提及", len(mentions), "B站/小红书，仅用于热度加权")
    pg.metric("L1", "去重后", len(merged), "跨信源同一款已合并")
    pg.end("L1", f"{len(merged)} 款（目标 {limits['l1_target']}）")
    if len(merged) < limits["l1_target"] * 0.5:
        pg.warn("候选池不到目标的一半，结论的覆盖面会明显变窄，建议换更宽的信源或放宽预算")
    return merged, rows_by_src, len(flat), source_failures


def run(
    category: str,
    budget: str = "",
    scene: str = "",
    profile: str = "standard",
    raw: dict[str, list[dict]] | None = None,
    pool: list[dict] | None = None,
    providers: dict[str, Callable[[dict], list[dict]]] | None = None,
    progress: Progress | None = None,
    cfg: dict | None = None,
    top: int | None = None,
    allow_widen: bool = False,
    given_params: list[str] | None = None,
    synthetic: bool | None = None,
) -> dict[str, Any]:
    """跑完 L0–L4。

    raw  给定时不触网（离线/测试）；
    pool 给定时复用上次 L1 快照（不重新取数，只重跑 L2–L4），用于换预算重排。
    """
    cfg = cfg or load_config()
    limits = (cfg.get("profiles", {}) or {}).get(profile) or cfg["profiles"]["standard"]
    pg = progress or Progress()

    pl = plan(category, budget, scene, cfg)

    # ---- S1 需求澄清：先查品类参数基线，再把问题交给模型去问用户
    pg.begin("S1", f"{category} · 确认需求（预算与关键取舍）")
    spec = taxonomy.get(category) or {}
    core_params = spec.get("core_params", [])
    asks = list(spec.get("ask", []))
    if pl["band"]["low"] is None and pl["band"]["high"] is None:
        asks = [{"q": "预算大概在什么区间？",
                 "options": ["1000 元以内", "1000–2000 元", "2000–3500 元", "3500 元以上"]}] + asks
    pg.metric("S1", "核心参数", len(core_params), "系统内部口径，不向用户提问")
    if core_params:
        pg.info("S1", "该品类要看的参数：" + "、".join(p["name"] for p in core_params[:5]))
    pg.metric("S1", "待用户确认", len(asks), "预算 + 品类关键参数")
    if not pl["category_known"]:
        pg.warn("品类未收录，追问项退化为通用问题，结论精度会下降")

    if pl["band"]["low"] is None and pl["band"]["high"] is None:
        pg.fail("S1", "缺预算区间，无法继续", recoverable=True)
        return {
            "status": "needs_input",
            "plan": pl,
            "ask": asks[:4],
            "message": "先把预算和场景问清楚，否则后面的候选没有可比性。",
            "trace": pg.to_dict(),
        }
    pg.end("S1", f"预算 {_band_text(pl['band'])} · 待确认 {len(asks)} 项")

    # ---- L0 需求解析
    pg.begin("L0", f"{category} / {budget or '未给预算'}")
    pg.metric("L0", "品类", category, "命中品类库" if pl["category_known"] else "品类库未收录，按通用规则")
    pg.metric("L0", "价格带", _band_text(pl["band"]))
    pg.metric("L0", "检索词", len(pl["keywords"]),
              "、".join(pl["keywords"][:5]) + ("…" if len(pl["keywords"]) > 5 else ""))
    pg.end("L0", f"关键词 {len(pl['keywords'])} 组")

    # ---- L1
    merged, rows_by_src, flat_count, source_failures = _collect_l1(
        pl, cfg, limits, raw, pool, providers, pg)

    # ---- 动态基线：品类没收录时，参数从候选池自己归纳，不问用户也不靠模型现编
    if not pl.get("param_tokens"):
        titles = [c.title for c in merged if c.title]
        if given_params:
            derived = taxonomy.derive(category, titles, given=given_params)
        else:
            cache = taxonomy.load_cached(category)
            derived = cache or taxonomy.derive(category, titles)
        pl["param_tokens"] = derived.get("params", [])
        pl["baseline_source"] = derived.get("source", "derived")
        pl["baseline_confidence"] = derived.get("confidence", 0.0)
        if pl["param_tokens"] and derived.get("usable", True):
            pg.metric("L1", "参数口径", len(pl["param_tokens"]),
                      ("人工给定：" if pl["baseline_source"] == "user" else "从候选池归纳：")
                      + "、".join(pl["param_tokens"][:6]))
        else:
            # 归纳不出像样维度就认怂：宁可少打一列分，也不要拿「详情领补贴」当参数。
            pl["param_tokens"] = []
            pg.warn("L1", derived.get("reason") or "标题里没有可比较的参数，本轮排序只看销量、评价数与热度")

    # ---- L2
    pg.begin("L2", f"目标保留 {limits['l2_keep']}")
    kept, stats = coarse_filter(merged, pl)

    # 池子撑不起候选清单时，只「探明」带外还有几款，绝不偷偷改掉用户的预算。
    # 用户的预算是一条硬约束；放宽必须由用户点头，或者显式 allow_widen。
    floor_need = max(4, limits.get("deep_dive", 3) + 1)
    outside: list[Candidate] = []
    band_note = ""
    if 0 < len(kept) < floor_need and pl["band"]["low"] and pl["band"]["high"]:
        lo, hi = pl["band"]["low"], pl["band"]["high"]
        wide = {"low": round(lo * 0.7), "high": round(hi * 1.3)}
        probe, _ = coarse_filter(merged, dict(pl, band=wide))
        outside = [c for c in probe
                   if c.price and (c.price < lo or c.price > hi) and c.cid not in {k.cid for k in kept}]
        if outside and allow_widen:
            for c in outside:
                c.out_of_band = True
            kept = kept + outside
            pl["band_widened"] = True
            pl["band_wide"] = wide
            band_note = (f"预算带 {lo:.0f}–{hi:.0f} 元内只有 {len(kept) - len(outside)} 款，"
                         f"按你的允许放宽到 {wide['low']}–{wide['high']} 元，多纳入 {len(outside)} 款，已在候选上标注")
            pg.warn("L2", band_note)
        elif outside:
            band_note = (f"预算带 {lo:.0f}–{hi:.0f} 元内只有 {len(kept)} 款；带外还有 {len(outside)} 款"
                         f"（{'、'.join('¥%d' % c.price for c in outside[:3])}），没有纳入。要放宽就说一声")
            pg.warn("L2", band_note)
        outside = [c.to_dict() for c in outside]
    for why, n in sorted(stats.items(), key=lambda kv: -kv[1]):
        pg.metric("L2", f"筛掉·{why}", n)
    if len(kept) > limits["l2_keep"]:
        kept.sort(key=lambda c: (_info_score(c), c.review_count or 0), reverse=True)
        kept = kept[: limits["l2_keep"]]
        pg.info(f"按信息完整度收敛到 {len(kept)} 款（L3 前先控规模）")
    pg.end("L2", f"保留 {len(kept)} 款")

    # ---- L3
    pg.begin("L3", f"目标 {limits['l3_keep']}")
    score_all(kept, pl, cfg)
    # 同分破平：参数命中更多者优先，再按价格从低到高（不改分数，只改次序）
    kept.sort(key=lambda c: (
        -c.score,
        -len((c.breakdown.get("param_fit") or {}).get("hits", [])),
        c.price if c.price else 1e12,
    ))
    short = kept[: limits["l3_keep"]]
    no_sales = sum(1 for c in short if not c.sales_low and not c.buyer_people)
    pg.metric("L3", "进入排序", len(kept))
    pg.metric("L3", "缺销量代理", no_sales, "这些款的排序主要靠评价数与参数命中")
    pg.end("L3", f"前 {len(short)} 款")

    # ---- L4 候选清单：给用户 5–6 款，不是直接替他定 3 款
    pg.begin("L4", f"目标 {limits['l4_keep']} 款候选")
    n = top or limits["l4_keep"]
    # 硬护栏：候选少于 4 款就不叫「给用户挑」，那是替用户定案。
    floor = max(4, limits.get("deep_dive", 3) + 1)
    if top and top < floor:
        pg.info("L4", f"忽略过小的 --top={top}（候选清单至少 {floor} 款，否则等于替用户定案）")
        n = limits["l4_keep"]
    final = short[:n]
    pg.info("L4", f"输出 {len(final)} 款，附各自的价格与命中参数")
    pg.end("L4", f"{len(final)} 款候选")

    # 零候选显式失败：商品信源没取到可比对的款，不能假装到了 P1 等用户挑。
    if not final:
        pg.fail("L4", "商品信源未产出候选，本轮无法形成对比清单", recoverable=True)
        return {
            "status": "source_failed",
            "profile": profile,
            "plan": pl,
            "limits": limits,
            "funnel": {
                "L1_rows": rows_by_src,
                "L1_raw": flat_count,
                "L1_merged": len(merged),
                "L2_kept": len(kept),
                "L3_kept": len(short),
                "L4_kept": 0,
            },
            "candidates": [],
            "outside_band": outside,
            "synthetic": bool(synthetic if synthetic is not None else (raw or {}).get("_synthetic")),
            "band_note": band_note,
            "shortlist": [],
            "pool": [c.to_dict() for c in merged][:500],
            "dropped": [c.to_dict() for c in merged if c.dropped][:80],
            "source_failures": source_failures,
            "message": ("商品信源本轮不可用或未取到符合预算的款，候选为空。"
                        "可换更宽信源/放宽预算，或用 --input 提供本地候选；"
                        "不要把空清单当成「该价位无货」。"),
            "next_action": {
                "type": "source_failed",
                "sources": rows_by_src,
                "failures": source_failures,
                "then": "检查信源可用性或放宽预算/补本地候选后重跑",
            },
            "trace": pg.to_dict(),
        }

    # ---- P1 用户选型：这一步必须停下来，等用户挑
    want = limits.get("deep_dive", 3)
    pg.begin("P1", f"等用户选 {want} 款深挖")
    pg.info("P1", "把清单发给用户勾选，不要替他决定")
    pg.wait("P1", f"等待用户从 {len(final)} 款中选 {max(2, want - 1)}–{want} 款")

    return {
        "status": "awaiting_pick",
        "profile": profile,
        "plan": pl,
        "limits": limits,
        "funnel": {
            "L1_rows": rows_by_src,
            "L1_raw": flat_count,
            "L1_merged": len(merged),
            "L2_kept": len(kept),
            "L3_kept": len(short),
            "L4_kept": len(final),
        },
        "candidates": [c.to_dict() for c in final],
        "outside_band": outside,
        "synthetic": bool(synthetic if synthetic is not None else (raw or {}).get("_synthetic")),
        "band_note": band_note,
        "shortlist": [c.to_dict() for c in short],
        "pool": [c.to_dict() for c in merged][:500],
        "dropped": [c.to_dict() for c in merged if c.dropped][:80],
        "source_failures": source_failures,
        "sop": {
            "s1": "answered",
            "l4_candidates": len(final),
            "p1": "waiting",
            "note": "P1 未完成前不要进入评论尽调，也不要替用户从清单里挑",
        },
        "next_action": {
            "type": "pick_shortlist",
            "candidates": len(final),
            "pick_min": max(2, want - 1),
            "pick_max": want,
            "then": "对选中的每一款调 run.py analyze，再做横向对比",
        },
        "handoff": {
            "next": "analyze",
            "how": "对每个 cid 调 run.py analyze；--title 必须传完整标题",
            "items": [
                {"cid": c.cid, "title": c.title, "platform": c.platform, "url": c.url,
                 "price": c.price, "sales_text": c.sales_text}
                for c in final
            ],
            "caveat": "缺销量代理的商品，结论里不得出现销量口径的表述",
        },
        "trace": pg.to_dict(),
    }


def _src_label(name: str, cfg: dict) -> str:
    return (cfg.get("sources", {}).get(name, {}) or {}).get("label", name)


def _band_text(band: dict[str, Any]) -> str:
    lo, hi = band.get("low"), band.get("high")
    if lo is not None and hi is not None:
        return f"{lo:.0f}–{hi:.0f} 元"
    if lo is not None:
        return f"≥ {lo:.0f} 元"
    if hi is not None:
        return f"≤ {hi:.0f} 元"
    return "未限定"


# ---------------------------------------------------------------- 渲染

def render_markdown(res: dict[str, Any]) -> str:
    if res.get("status") == "needs_input":
        return "## 还差一步：预算区间\n\n" + "\n".join(
            f"- {a.get('q')}：{' / '.join(a.get('options', []))}" for a in res.get("ask", [])
        )

    pl = res["plan"]
    f = res["funnel"]
    L = [f"# 候选漏斗：{pl['category']}", ""]
    L.append(f"- 价格带：{_band_text(pl['band'])}")
    lim = res.get("limits") or {}
    L.append(f"- 档位：{res.get('profile')}（100+ → {lim.get('l2_keep', 30)} → "
             f"{lim.get('l3_keep', 10)} → 出 {lim.get('l4_keep', 6)} 款候选 → 你选 "
             f"{lim.get('deep_dive', 3)} 款深挖）")
    L.append("")

    L.append("## 一、漏斗收窄过程")
    L.append("")
    L.append("| 阶段 | 数量 | 说明 |")
    L.append("|---|---|---|")
    src_txt = ("；".join(f"{k} {v}" for k, v in f["L1_rows"].items())
               if f.get("L1_rows") else "复用上次快照，未重新取数")
    L.append(f"| L1 广撒网（去重后） | {f['L1_merged']} | {src_txt} |")
    L.append(f"| L2 硬筛 | {f['L2_kept']} | 类目 / 配件 / 价格带 |")
    L.append(f"| L3 软排序 | {f['L3_kept']} | 销量代理 + 评价数 + 参数命中 + 热度 |")
    L.append(f"| L4 候选清单 | {f['L4_kept']} | 交给用户挑选 |")
    L.append("")

    L.append("## 二、候选清单（请从中选 2–3 款深挖）")
    L.append("")
    L.append("| # | 商品 | 平台 | 价格 | 销量代理 | 评分 | 覆盖度 |")
    L.append("|---|---|---|---|---|---|---|")
    for i, c in enumerate(res["candidates"], 1):
        sales = c["sales_text"] or ("—" if not c["sales_low"] else str(c["sales_low"]))
        price = f"¥{c['price']:.0f}" if c["price"] else "—"
        L.append(f"| {i} | {c['title'][:38]} | {c['platform']} | {price} | {sales} | {c['score']} | {c['coverage']} |")
    L.append("")

    dropped = res.get("dropped") or []
    if dropped:
        L.append("## 三、被筛掉的（可审计）")
        L.append("")
        why: dict[str, int] = {}
        for d in dropped:
            why[d["dropped"]] = why.get(d["dropped"], 0) + 1
        for k, v in sorted(why.items(), key=lambda kv: -kv[1]):
            L.append(f"- {k}：{v} 款")
        L.append("")

    L.append("## 四、下一步")
    L.append("")
    na = res.get("next_action") or {}
    if na:
        L.append(f"- 先让用户在以上 {na.get('candidates', 0)} 款里选 {na.get('pick_min', 2)}–{na.get('pick_max', 3)} 款")
        L.append(f"- {na.get('then', '')}")
    handoff = res.get("handoff") or {}
    if handoff:
        L.append(f"- {handoff.get('how', '')}")
        L.append(f"- {handoff.get('caveat', '')}")
    return "\n".join(L)
