"""聚合层：把逐条评分收敛成「能用来做决策」的几块结论。

输出三块：
  1. 可信差评的问题排行（已剔除高风险伪评）
  2. 伪评簇（有组织迹象）
  3. 销量代理指标（明确标注口径与置信度）
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from .features import classify_issue
from .models import Review

MONTHLY_MAP = (
    (re.compile(r"(\d+(?:\.\d+)?)\s*万\+?"), 10_000),
    (re.compile(r"(\d+)\+?"), 1),
)


def parse_monthly(text: str | None) -> dict[str, Any] | None:
    """把「月销10万+」这类展示值解析成区间，绝不输出单一精确值。"""
    if not text:
        return None
    s = str(text).replace(" ", "")
    for pat, unit in MONTHLY_MAP:
        m = pat.search(s)
        if m:
            v = float(m.group(1)) * unit
            # 展示值天然是下界/粗粒度，给 ±30% 区间
            return {
                "display": text,
                "low": int(v * 0.7),
                "high": int(v * 1.3),
                "caliber": "平台展示值区间估算（非真实销量）",
                "confidence": 0.45,
            }
    return None


def sales_proxy(profile: Any) -> dict[str, Any]:
    """销量代理指标。宁可标不确定，也不给假精确。"""
    out: dict[str, Any] = {"signals": [], "confidence": 0.0, "notes": []}

    rc = getattr(profile, "review_count_total", None)
    if rc:
        out["signals"].append(
            {"name": "累计评价数", "value": rc, "caliber": "页面展示的累计评价条数", "confidence": 0.7}
        )
        out["confidence"] = max(out["confidence"], 0.7)

    monthly = parse_monthly(getattr(profile, "monthly_sales_display", None))
    if monthly:
        out["signals"].append({"name": "月销展示值", **monthly})
        out["confidence"] = max(out["confidence"], 0.45)

    pig = getattr(profile, "people_in_group", None)
    if pig:
        out["signals"].append(
            {"name": "拼单人数", "value": pig, "caliber": "拼多多页面「正在拼单/已拼」人数，含未成交",
             "confidence": 0.55}
        )
        out["confidence"] = max(out["confidence"], 0.55)

    rank = getattr(profile, "rank_text", None)
    if rank:
        out["signals"].append({"name": "榜单名次", "value": rank, "caliber": "类目榜单原文", "confidence": 0.5})
        out["confidence"] = max(out["confidence"], 0.5)

    if not out["signals"]:
        out["notes"].append("未取到任何销量信号，本维度不作结论")
    else:
        out["notes"].append("以上均为代理指标，平台不公开真实销量；禁止换算成具体成交额")

    return out


def review_growth_proxy(snapshot_a: int | None, snapshot_b: int | None, days: int) -> dict[str, Any] | None:
    """两次采样算评价增速——比月销展示值更可信的活跃度代理。"""
    if not snapshot_a or not snapshot_b or days <= 0 or snapshot_b < snapshot_a:
        return None
    delta = snapshot_b - snapshot_a
    return {
        "name": "评价数增速",
        "delta": delta,
        "days": days,
        "per_day": round(delta / days, 2),
        "caliber": f"{days} 天内新增 {delta} 条评价，可反映动销与回评活跃度",
        "confidence": 0.65,
    }


def trustworthy_issues(
    reviews: list[Review], scores: dict[str, dict[str, Any]], min_band: str = "mid"
) -> list[dict[str, Any]]:
    """只聚合「可用的差评」。

    剔除两类，否则问题排行会被污染：
      - 高可疑伪评
      - 评分与文本矛盾（1 星好评 / 5 星差评），这类应作数据异常单独提示
    """
    buckets: dict[str, list[Review]] = defaultdict(list)
    for r in reviews:
        sc = scores.get(r.review_id)
        if sc is None or not r.is_negative:
            continue
        if sc["band"] == "high":
            continue
        if "mismatch" in sc.get("flags", []):
            continue
        buckets[classify_issue(r.text)].append(r)

    total = sum(len(v) for v in buckets.values()) or 1
    rows = []
    for dim, items in buckets.items():
        items.sort(key=lambda x: (-x.useful_votes, -len(x.text)))
        top = items[0]
        rows.append({
            "issue": dim,
            "count": len(items),
            "share": round(len(items) / total, 3),
            "severity": _severity(dim, len(items), total),
            "sample": top.text[:80],
            "sample_id": top.review_id,
            "sample_has_image": top.has_image,
        })
    rows.sort(key=lambda x: (-x["count"], x["issue"]))
    return rows


def anomalies(reviews: list[Review], scores: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """评分与文本矛盾的记录：多来自误选评分、系统自动好评或刷分。"""
    out = []
    by_id = {r.review_id: r for r in reviews}
    for rid, sc in scores.items():
        if "mismatch" in sc.get("flags", []):
            r = by_id[rid]
            out.append({
                "review_id": rid,
                "rating": r.rating,
                "text": r.text[:60],
                "note": next((c["evidence"] for c in sc["contributions"] if c["feature"] == "mismatch"), ""),
            })
    return out


_SEVERE_DIMS = {"性能与功能", "做工与材质", "描述不符", "耗材与寿命"}


def _severity(dim: str, n: int, total: int) -> str:
    share = n / total
    if dim in _SEVERE_DIMS and share >= 0.25:
        return "高"
    if share >= 0.35:
        return "高"
    if share >= 0.15:
        return "中"
    return "低"


def suspicious_clusters(
    reviews: list[Review], scores: dict[str, dict[str, Any]], min_size: int = 3
) -> list[dict[str, Any]]:
    """找出「有组织」迹象：同一信号组合在短时间窗内集中出现。"""
    flagged = [r for r in reviews if scores.get(r.review_id, {}).get("band") == "high"]
    if len(flagged) < min_size:
        return []

    by_feature: dict[str, list[Review]] = defaultdict(list)
    for r in flagged:
        for c in scores[r.review_id]["contributions"][:2]:
            by_feature[c["feature"]].append(r)

    clusters = []
    for feat, items in by_feature.items():
        if len(items) < min_size:
            continue
        ids = sorted(i.review_id for i in items)
        clusters.append({
            "signal": feat,
            "size": len(items),
            "review_ids": ids[:20],
            "sample": items[0].text[:60],
            "reading": _cluster_reading(feat, len(items)),
        })
    clusters.sort(key=lambda x: -x["size"])
    return clusters


_READING = {
    "template": "多条文本高度雷同，符合任务单/复制粘贴特征",
    "burst": "差评在极短时间窗内集中出现，符合有组织投放节奏",
    "competitor": "多条差评提及竞品并引导转移，疑似竞对行为",
    "generic_author": "多条差评来自疑似批量注册的账号",
    "mismatch": "多条差评存在评分与文本矛盾，可能是刷分或误操作",
}


def _cluster_reading(feat: str, n: int) -> str:
    base = _READING.get(feat, "多条评论共享同一异常信号")
    return f"{n} 条评论共享该信号：{base}"


def rating_distribution(reviews: list[Review]) -> dict[str, int]:
    dist = Counter()
    for r in reviews:
        if r.rating is None:
            dist["未评分"] += 1
        else:
            dist[f"{int(round(r.rating))}星"] += 1
    return dict(sorted(dist.items()))
