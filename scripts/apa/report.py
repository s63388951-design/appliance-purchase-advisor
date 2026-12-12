"""编排 + 出报告。

analyze() 是整个 Skill 的「确定性主干」：
评论进 → 归一化 → 去重 → 特征 → 打分 → 聚合 → 结构化结论。
输出既是 JSON（给 agent 消费），也能渲染成 Markdown（给人看）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import aggregate, features, scoring, taxonomy
from .models import ItemProfile, Review
from .normalize import dedupe


def analyze(
    reviews: list[Review],
    item: ItemProfile | None = None,
    data_quality: dict[str, Any] | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    reviews = dedupe(reviews)
    subject_brand = _guess_brand(item.title if item else "")
    cat = category or taxonomy.match(
        (item.title if item else "") + " " + (item.extra.get("category", "") if item else "")
    )

    feats = features.extract(reviews, subject_brand=subject_brand)

    scored: dict[str, dict[str, Any]] = {}
    for r in reviews:
        sc = scoring.score_one(feats["per_review"].get(r.review_id, {}))
        sc["is_negative"] = r.is_negative
        sc["review_id"] = r.review_id
        scored[r.review_id] = sc

    verdict = scoring.verdict_summary(list(scored.values()))
    issues = aggregate.trustworthy_issues(reviews, scored)
    clusters = aggregate.suspicious_clusters(reviews, scored)

    by_id = {r.review_id: r for r in reviews}
    suspicious = sorted(
        (scored[rid] for rid in scored if scored[rid]["band"] == "high"),
        key=lambda x: -x["suspicion"],
    )[:5]
    trustworthy = sorted(
        (
            scored[rid] for rid in scored
            if scored[rid]["is_negative"] and scored[rid]["band"] == "low"
        ),
        key=lambda x: -len(by_id[x["review_id"]].text),
    )[:5]

    def pack(sc: dict[str, Any]) -> dict[str, Any]:
        r = by_id[sc["review_id"]]
        return {
            "review_id": r.review_id,
            "suspicion": sc["suspicion"],
            "band_label": sc["band_label"],
            "text": r.text[:200],
            "rating": r.rating,
            "created_at": r.created_at,
            "author": r.author_name,
            "evidence": [c["evidence"] for c in sc["contributions"][:3] if c.get("evidence")],
        }

    return {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "engine": "apa/1.0",
            "subject_brand": subject_brand,
        },
        "item": item.to_dict() if item else {},
        "data_quality": data_quality or {},
        "sample": feats["context"],
        "review_health": verdict,
        "category_focus": taxonomy.focus(cat, issues),
        "rating_distribution": aggregate.rating_distribution(reviews),
        "issues": issues,
        "data_anomalies": aggregate.anomalies(reviews, scored),
        "suspicious_clusters": clusters,
        "suspicious_samples": [pack(s) for s in suspicious],
        "trustworthy_negative_samples": [pack(s) for s in trustworthy],
        "sales_proxy": aggregate.sales_proxy(item) if item else {},
        "handoff_to_model": _model_tasks(issues, clusters, verdict),
    }


def score_all(reviews: list[Review], title: str = "") -> dict[str, dict[str, Any]]:
    """只算分不聚合。给标注表与验收台用。"""
    feats = features.extract(reviews, subject_brand=_guess_brand(title))
    out: dict[str, dict[str, Any]] = {}
    for r in reviews:
        sc = scoring.score_one(feats["per_review"].get(r.review_id, {}))
        sc["is_negative"] = r.is_negative
        out[r.review_id] = sc
    return out


def _guess_brand(title: str) -> str:
    for b in features.BRAND_LEXICON:
        if b.lower() in title.lower():
            return b
    return ""


def _model_tasks(issues: list[dict], clusters: list[dict], verdict: dict) -> list[dict[str, str]]:
    """显式声明「接下来该模型做什么」。这是硬代码与模型的分界线。"""
    tasks = [
        {
            "id": "issue_narrative",
            "input": "issues + trustworthy_negative_samples",
            "do": "把问题维度翻译成一句人话结论，并判断哪一条会真正影响使用体验",
            "must_not": "不得新增 issues 里不存在的问题",
        },
        {
            "id": "fit_judgement",
            "input": "用户场景 + issues + 参数基线",
            "do": "判断这款适不适合该用户，给出不适合的具体条件",
        },
    ]
    if clusters:
        tasks.append({
            "id": "cluster_attribution",
            "input": "suspicious_clusters",
            "do": "结合簇的信号组合，说明这批差评最可能属于哪种情形（竞对/任务单/真实情绪集中）",
            "must_not": "不得断言具体主体，只能给出可能性排序",
        })
    if verdict.get("negative_trust_ratio") is not None and verdict["negative_trust_ratio"] < 0.6:
        tasks.append({
            "id": "risk_warning",
            "input": "review_health",
            "do": "用一句话告诉用户差评可信度不足，需要人工复核或扩大样本",
        })
    return tasks


# ---------------------------------------------------------------- 渲染

def render_markdown(rep: dict[str, Any]) -> str:
    item = rep.get("item") or {}
    health = rep.get("review_health", {})
    dq = rep.get("data_quality", {})

    L: list[str] = []
    title = item.get("title") or item.get("sku_id") or "商品"
    L.append(f"# 评论尽调报告：{title}")
    L.append("")

    tier = dq.get("tier") or "unknown"
    L.append("## 一、数据可信度（先看这一节）")
    L.append("")
    L.append(f"- 采集档位：**{tier}**（质量系数 {dq.get('quality', 'N/A')}）")
    L.append(f"- 有效样本：{rep.get('sample', {}).get('total', 0)} 条，其中差评 {health.get('negative_total', 0)} 条")
    if dq.get("degraded"):
        L.append("- ⚠️ 已发生降级：结论只能作方向参考，不能当全量统计")
    for n in dq.get("notes", []):
        L.append(f"- {n}")
    L.append("")

    focus = rep.get("category_focus")
    if focus:
        L.append(f"> 品类基线：**{focus['category']}**（参数决定力 {focus['param_weight']}）")
        L.append(f"> {focus['reading']}")
        L.append("")

    L.append("## 二、差评可信度结论")
    L.append("")
    L.append(f"**{health.get('verdict', '')}**")
    L.append("")
    L.append("| 指标 | 数值 |")
    L.append("|---|---|")
    L.append(f"| 差评总数 | {health.get('negative_total', 0)} |")
    L.append(f"| 高度可疑 | {health.get('negative_high', 0)} |")
    L.append(f"| 存疑 | {health.get('negative_mid', 0)} |")
    L.append(f"| 倾向真实 | {health.get('negative_trustworthy', 0)} |")
    ratio = health.get("negative_trust_ratio")
    L.append(f"| 差评可信率 | {f'{ratio:.0%}' if ratio is not None else 'N/A'} |")
    L.append("")

    issues = rep.get("issues") or []
    if issues:
        L.append("## 三、真实差评在骂什么（已剔除高风险伪评与评分矛盾）")
        L.append("")
        L.append("| 问题维度 | 条数 | 占可信差评 | 严重度 | 代表原声 |")
        L.append("|---|---|---|---|---|")
        for it in issues:
            L.append(
                f"| {it['issue']} | {it['count']} | {it['share']:.0%} | {it['severity']} | {it['sample']} |"
            )
        L.append("")

    anomalies = rep.get("data_anomalies") or []
    if anomalies:
        L.append(f"### 数据异常：{len(anomalies)} 条评分与文本矛盾（未计入上面的排行）")
        L.append("")
        for a in anomalies[:4]:
            L.append(f"- {a['rating']} 星｜{a['text']}（{a['note']}）")
        L.append("")

    clusters = rep.get("suspicious_clusters") or []
    if clusters:
        L.append("## 四、疑似有组织差评")
        L.append("")
        for c in clusters:
            L.append(f"- **{c['signal']}** × {c['size']} 条 — {c['reading']}")
        L.append("")

    samples = rep.get("suspicious_samples") or []
    if samples:
        L.append("## 五、可疑样本举证")
        L.append("")
        for s in samples:
            L.append(f"- `{s['suspicion']}` {s['band_label']}｜{s['text'][:60]}")
            if s["evidence"]:
                L.append(f"  - 依据：{'；'.join(s['evidence'])}")
        L.append("")

    sp = rep.get("sales_proxy") or {}
    if sp.get("signals"):
        L.append("## 六、销量代理指标")
        L.append("")
        L.append("| 指标 | 数值 | 口径 | 置信度 |")
        L.append("|---|---|---|---|")
        for s in sp["signals"]:
            val = s.get("value")
            if val is None and s.get("low") is not None:
                val = f"{s['low']}–{s['high']}"
            L.append(f"| {s['name']} | {val} | {s.get('caliber', '')} | {s.get('confidence', '')} |")
        L.append("")
        for n in sp.get("notes", []):
            L.append(f"> {n}")
        L.append("")

    L.append("## 七、留给模型的判断")
    L.append("")
    for t in rep.get("handoff_to_model", []):
        L.append(f"- **{t['id']}**：{t['do']}")
    L.append("")
    return "\n".join(L)
