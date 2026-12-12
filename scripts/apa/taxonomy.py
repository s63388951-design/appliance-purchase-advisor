"""品类基线加载。

参数基线是硬编码的领域知识，不放提示词里——否则模型每次现编，
同一款商品两次问答给出不同参数。
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any

from .paths import data_file


@lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    path = data_file("taxonomy.json")
    if not os.path.exists(path):
        return {"categories": {}}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def categories() -> dict[str, Any]:
    return load().get("categories", {})


def get(name: str) -> dict[str, Any] | None:
    cats = categories()
    if name in cats:
        return cats[name]
    for k, v in cats.items():
        if name in v.get("aliases", []):
            return v
    return None


def match(text: str) -> str | None:
    """从商品标题/用户话术里猜品类。只做包含匹配，不做语义推断。"""
    if not text:
        return None
    best, best_len = None, 0
    for name, spec in categories().items():
        for token in [name, *spec.get("aliases", [])]:
            if token and token in text and len(token) > best_len:
                best, best_len = name, len(token)
    return best


def focus(category: str | None, issues: list[dict[str, Any]]) -> dict[str, Any] | None:
    """把该品类的「决定权重」和「最该盯的维度」与实际差评对上。

    这是「参数 × 评论」的交叉验证：
    参数决定买对买错，差评验证参数是否真的踩坑。
    """
    if not category:
        return None
    spec = get(category)
    if not spec:
        return None
    critical = spec.get("critical_issues", [])
    hits = [
        {"issue": it["issue"], "count": it["count"], "critical": it["issue"] in critical}
        for it in issues
    ]
    crit_hits = [h for h in hits if h["critical"]]
    covered = {h["issue"] for h in crit_hits}
    missed = [c for c in critical if c not in covered]

    return {
        "category": category,
        "param_weight": spec.get("param_weight"),
        "critical_issues": critical,
        "hits": hits,
        "critical_hit_count": sum(h["count"] for h in crit_hits),
        "missed_critical": missed,
        "reading": _reading(crit_hits, missed, spec.get("param_weight")),
    }


def _reading(crit_hits: list[dict[str, Any]], missed: list[str], weight: float | None) -> str:
    if not crit_hits:
        return ("该品类的高风险维度没有出现真实差评，参数本身可能成为主要决策依据"
                if (weight or 0) >= 0.75 else "差评未命中高风险维度，结论以参数为主")
    names = "、".join(h["issue"] for h in crit_hits[:3])
    txt = f"真实差评命中该品类高风险维度：{names}"
    if missed:
        txt += f"；未出现：{'、'.join(missed[:3])}"
    return txt


# ---------------------------------------------------------------- 动态基线
#
# 为什么要有这一层：品类无穷，人工表撑不住。
# 但也不能让模型现编参数——编出来的词在标题里命中不了，排序就是随机的。
# 所以参数从「候选池自己的标题」里归纳：哪个词在 15%~80% 的商品标题里出现，
# 哪个词就有区分度；出现得太普遍=人人都有，太罕见=营销噪声。

_DERIVE_STOP = {
    "官方", "旗舰", "新款", "正品", "包邮", "秒杀", "直降", "预售", "现货",
    "国补", "补贴", "以旧换新", "赠品", "套装", "整机", "全新", "原装",
    "家用", "商用", "多功能", "智能", "全自动", "自动洗", "自动清洗",
    "冰可调", "可调", "详情", "领补贴", "优惠", "券", "旗舰店", "自营",
    "大牌", "爆款", "热卖", "推荐", "同款", "专柜", "正版", "入", "款",
}

# 一份商品标题里最像「可比较维度」的字——参数至少要沾一个，
# 否则就是「详情领补贴」这种营销串或品牌名。
_DIMENSION_HINTS = (
    "量", "容", "积", "寸", "重", "噪", "音", "率", "压", "功", "温", "速",
    "档", "升", "度", "级", "能效", "系统", "材质", "结构", "口径", "尺寸",
    "模式", "方式", "形状", "口径", "水箱", "功率", "续航", "转速", "吸力",
    "除菌", "清洗", "净化", "滤芯", "加热", "制冷", "烘干", "公斤", "kg", "ml",
)
_MARKETING_CHARS = ("补贴", "领", "券", "折", "抢", "赠", "优惠", "秒", "包邮",
                    "详情", "咨询", "客服", "下单", "立减", "到手价")
_BRAND_CACHE: dict[str, set[str]] = {}


def _slug(category: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in category)[:40]


def cache_path(category: str) -> str:
    import os
    # APA_HOME 让测试和「换个身份跑」互不污染；默认仍落在 ~/.apa
    base = os.environ.get("APA_HOME") or os.path.join(os.path.expanduser("~"), ".apa")
    return os.path.join(base, "categories", _slug(category) + ".json")


def _cache_ok(payload: dict[str, Any] | None) -> bool:
    """老版本缓存里可能存着「详情领补贴」这类垃圾，读到也要扔掉。"""
    if not payload:
        return False
    params = payload.get("params") or []
    if not params or payload.get("usable") is False:
        return False
    for p in params:
        if any(m in p for m in _MARKETING_CHARS) or len(p) < 2:
            return False
    return True


def load_cached(category: str) -> dict[str, Any] | None:
    import os
    path = cache_path(category)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if _cache_ok(data) else None
    except Exception:
        return None


def save_cached(category: str, payload: dict[str, Any]) -> None:
    import os
    path = cache_path(category)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _tokens(title: str) -> list[str]:
    import re
    # 去掉型号、数字、单位，只留中文词块
    t = re.sub(r"[A-Za-z0-9%./+\-]+", " ", title)
    t = re.sub(r"[（）()\[\]【】,，、:：|/]+", " ", t)
    out = []
    for chunk in t.split():
        chunk = chunk.strip()
        if 2 <= len(chunk) <= 6 and all("\u4e00" <= ch <= "\u9fff" for ch in chunk):
            out.append(chunk)
    return out


def derive(category: str, titles: list[str], top_k: int = 6,
           given: list[str] | None = None) -> dict[str, Any]:
    """从候选池标题归纳参数词。返回可直接当 baseline 用的结构。

    优先级：调用方给的参数 > 词频归纳。词频归纳只是兜底，
    且必须过三道闸：营销词黑名单、品牌名、维度字校验；过不了就明确认怂
    （usable=False），让上层退回「销量+评价」排序，而不是拿垃圾词硬排。
    """
    if given:
        given = [g.strip() for g in given if g and g.strip()][:12]
        payload = {"category": category, "params": given, "source": "user",
                   "pool_size": len(titles), "confidence": 1.0, "usable": True}
        save_cached(category, payload)
        return payload

    n = len(titles)
    if n < 5:
        return {"params": [], "source": "derived", "confidence": 0.0, "usable": False,
                "reason": "候选太少，无法归纳"}

    df: dict[str, int] = {}
    for title in titles:
        seen = set()
        for tok in _tokens(title):
            if tok in _DERIVE_STOP or tok in category or category in tok:
                continue
            if tok not in seen:
                df[tok] = df.get(tok, 0) + 1
                seen.add(tok)

    # 品牌位排除：标题第一个词出现得多的，多半是品牌名，不是参数
    head: dict[str, int] = {}
    for title in titles:
        toks = _tokens(title)
        if toks:
            head[toks[0]] = head.get(toks[0], 0) + 1
    brandish = {t for t, c in head.items() if c / n >= 0.25}

    scored = []
    for tok, cnt in df.items():
        if tok in brandish:
            continue
        if len(tok) < 2 or len(tok) > 8:
            continue
        if any(m in tok for m in _MARKETING_CHARS):
            continue
        if tok.startswith(("自动", "一键", "可调")) or tok.endswith("可调"):
            continue
        share = cnt / n
        if not (0.15 <= share <= 0.80):
            continue
        scored.append((share, len(tok), tok))
    scored.sort(reverse=True)

    picked: list[str] = []
    for _share, _len, tok in scored:
        if any(tok in p or p in tok for p in picked):
            continue
        picked.append(tok)
        if len(picked) >= top_k:
            break

    # 维度校验：真参数至少有一个词沾「可比较的量」，否则就是话术。
    dimensional = [p for p in picked if any(h in p for h in _DIMENSION_HINTS)]
    if len(dimensional) < 2:
        # 归纳不出像样的维度，宁可认怂也不端出垃圾参数。
        payload = {"category": category, "params": dimensional, "source": "derived",
                   "pool_size": n, "confidence": 0.2, "usable": False,
                   "reason": "标题里只找到 %d 个可比较维度，不足 2 个" % len(dimensional)}
        return payload
    picked = dimensional[:top_k]
    payload = {
        "category": category,
        "params": picked,
        "source": "derived",
        "pool_size": n,
        "df": {t: round(df[t] / n, 2) for t in picked},
        "confidence": round(min(1.0, len(picked) / max(3, top_k)) * 0.7, 2),
        "usable": len(picked) >= 2 and n >= 8,
    }
    if picked:
        save_cached(category, payload)
    return payload
