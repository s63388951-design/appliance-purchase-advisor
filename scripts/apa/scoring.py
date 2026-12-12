"""可疑度打分。

模型：把每个「伪评信号」看成一个独立证据，用概率并集组合
    1 - Π(1 - w_i * s_i)
再用「真实感信号」做折扣。这样单条强证据（如竞品提及+引导购买）
就能把分数拉高，而多条弱证据叠加也不会爆表。

所有阈值和权重集中在本文件，改规则只改这里，不散落在提示词里。
"""
from __future__ import annotations

from typing import Any

# 权重 = 该信号作为「伪评证据」的可信度
WEIGHTS: dict[str, float] = {
    "template": 0.85,          # 模板化：最硬的一类
    "competitor": 0.80,        # 竞品提及
    "burst": 0.60,             # 时间聚集
    "mismatch": 0.55,          # 评分文本矛盾
    "boilerplate": 0.45,       # 套话密度
    "generic_author": 0.35,    # 批量昵称
    "low_level": 0.30,         # 低等级账号
    "dup_author": 0.45,        # 同账号多次
    "extreme_no_detail": 0.50, # 极端情绪无细节
    "ultra_short": 0.30,       # 超短差评
}

BANDS = ((65, "high"), (35, "mid"), (0, "low"))
BAND_LABEL = {
    "high": "高度可疑",
    "mid": "存疑",
    "low": "倾向真实",
}


def score_one(features: dict[str, dict[str, Any]]) -> dict[str, Any]:
    survive = 1.0
    contributions: list[dict[str, Any]] = []

    for name, f in features.items():
        if name == "real_signal":
            continue
        w = WEIGHTS.get(name)
        if w is None:
            continue
        s = float(f.get("s", 0))
        p = w * s
        survive *= (1 - p)
        contributions.append(
            {"feature": name, "weight": w, "strength": round(s, 2),
             "points": round(p * 100, 1), "evidence": f.get("evidence", "")}
        )

    raw = 1 - survive
    real = float(features.get("real_signal", {}).get("s", 0.0))
    adjusted = raw * (1 - real)
    score = round(max(0.0, min(100.0, adjusted * 100)), 1)

    band = next(b for th, b in BANDS if score >= th)
    contributions.sort(key=lambda x: x["points"], reverse=True)

    return {
        "suspicion": score,
        "band": band,
        "band_label": BAND_LABEL[band],
        "contributions": contributions,
        "flags": [c["feature"] for c in contributions],
        "real_discount": round(real, 2),
        "real_evidence": features.get("real_signal", {}).get("evidence", ""),
    }


def verdict_summary(scored: list[dict[str, Any]]) -> dict[str, Any]:
    """把逐条结果汇总成商品级结论。"""
    total = len(scored)
    if not total:
        return {"total": 0, "high": 0, "mid": 0, "low": 0, "suspicion_rate": 0.0}

    high = sum(1 for x in scored if x["band"] == "high")
    mid = sum(1 for x in scored if x["band"] == "mid")
    low = sum(1 for x in scored if x["band"] == "low")

    # 只看差评，因为选购决策真正依赖的是差评有多少可信
    neg = [x for x in scored if x.get("is_negative")]
    neg_total = len(neg)
    neg_high = sum(1 for x in neg if x["band"] == "high")
    neg_mid = sum(1 for x in neg if x["band"] == "mid")
    neg_trust = neg_total - neg_high - neg_mid

    return {
        "total": total,
        "high": high,
        "mid": mid,
        "low": low,
        "suspicion_rate": round(high / total, 3),
        "negative_total": neg_total,
        "negative_high": neg_high,
        "negative_mid": neg_mid,
        "negative_trustworthy": neg_trust,
        "negative_trust_ratio": round(neg_trust / neg_total, 3) if neg_total else None,
        "verdict": _verdict(neg_total, neg_high, neg_mid),
    }


def _verdict(neg_total: int, neg_high: int, neg_mid: int) -> str:
    if neg_total == 0:
        return "无差评样本，无法判断口碑风险"
    ratio = neg_high / neg_total
    if ratio >= 0.4:
        return "差评中疑似伪评比例偏高，差评整体可信度低，需人工复核"
    if ratio >= 0.2 or neg_mid / neg_total >= 0.3:
        return "部分差评存疑，建议只采信带具体细节的差评"
    return "差评结构正常，可作为选购依据"
