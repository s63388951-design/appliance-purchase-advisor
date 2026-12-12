"""验收台：证明「这个 Skill 到底准不准」。

两种验收方式（对应两条独立的问题）：

  A. 差评真伪判定：人工标 100 条，算 precision / recall / 误杀率
  B. 商品结论对照：30 个有已知答案的商品，看系统结论与人工结论一致率

设计原则：
  - 阈值不写死，扫一遍看曲线，避免「调参调到好看」
  - 误杀率单列并给上限（真实差评被判成水军，代价最大）
  - 只报实测数字，不报"提升 XX%"这类无法验证的说法
"""
from __future__ import annotations

import csv
import json
import os
from typing import Any, Iterable

# ---------------------------------------------------------------- A. 标注表

LABEL_FIELDS = ["review_id", "text", "rating", "suspicion", "band", "label"]


def make_label_sheet(reviews: list[Any], scores: dict[str, dict[str, Any]],
                     n: int = 100, out: str = "labels.csv") -> dict[str, Any]:
    """生成人工标注表。分层抽样：差评优先，保证正负样本都有。

    label 列留空，由人填：1 = 疑似伪评，0 = 真实评价。
    """
    neg, pos = [], []
    for r in reviews:
        sc = scores.get(r.review_id)
        if not sc:
            continue
        (neg if r.is_negative else pos).append(r)

    # 差评占 70%，好评占 30%，避免全是被刷的好评
    want_neg = min(len(neg), max(1, int(n * 0.7)))
    want_pos = min(len(pos), max(1, n - want_neg))
    sample = sorted(neg, key=lambda x: -scores[x.review_id]["suspicion"])[:want_neg]
    sample += sorted(pos, key=lambda x: len(x.text), reverse=True)[:want_pos]

    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=LABEL_FIELDS)
        w.writeheader()
        for r in sample:
            sc = scores[r.review_id]
            w.writerow({
                "review_id": r.review_id,
                "text": r.text[:200],
                "rating": r.rating,
                "suspicion": sc["suspicion"],
                "band": sc["band"],
                "label": "",
            })
    return {"out": out, "rows": len(sample), "negative": want_neg, "positive": want_pos}


# ---------------------------------------------------------------- B. 准召评估

def _prf(tp: int, fp: int, fn: int, tn: int) -> dict[str, float]:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    # 误杀率：把真实评价判成伪评的比例，越低越好
    fpr = fp / (fp + tn) if fp + tn else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4),
            "f1": round(f1, 4), "false_positive_rate": round(fpr, 4)}


def evaluate_labels(path: str, thresholds: Iterable[int] = range(30, 101, 5)) -> dict[str, Any]:
    """读标注表，扫阈值，输出准召曲线与最佳点。"""
    rows = []
    with open(path, encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            lab = (row.get("label") or "").strip()
            if lab not in ("0", "1"):
                continue
            rows.append({
                "id": row["review_id"],
                "label": int(lab),
                "score": float(row.get("suspicion") or 0),
            })

    if not rows:
        return {"error": "没有已标注样本：label 列需填 0 或 1"}

    positives = sum(1 for r in rows if r["label"] == 1)
    if positives == 0 or positives == len(rows):
        return {"error": "标注样本单一类别，无法计算准召"}

    curve = []
    for th in thresholds:
        tp = sum(1 for r in rows if r["score"] >= th and r["label"] == 1)
        fp = sum(1 for r in rows if r["score"] >= th and r["label"] == 0)
        fn = sum(1 for r in rows if r["score"] < th and r["label"] == 1)
        tn = sum(1 for r in rows if r["score"] < th and r["label"] == 0)
        curve.append({"threshold": th, **_prf(tp, fp, fn, tn), "tp": tp, "fp": fp, "fn": fn, "tn": tn})

    # 选择规则：误杀率 <= 10% 的前提下取 F1 最高；若无满足项则取 F1 最高
    safe = [c for c in curve if c["false_positive_rate"] <= 0.10]
    best = max(safe or curve, key=lambda c: c["f1"])

    return {
        "n": len(rows),
        "positives": positives,
        "negatives": len(rows) - positives,
        "curve": curve,
        "recommended": best,
        "rule": "误杀率≤10% 前提下 F1 最高" if safe else "无满足误杀率上限的阈值，取 F1 最高",
    }


def render_eval(result: dict[str, Any]) -> str:
    if "error" in result:
        return f"评估失败：{result['error']}"
    L = [f"标注样本 {result['n']} 条（伪评 {result['positives']} / 真实 {result['negatives']}）", ""]
    L.append("| 阈值 | 精确率 | 召回率 | F1 | 误杀率 |")
    L.append("|---|---|---|---|---|")
    for c in result["curve"]:
        L.append(f"| {c['threshold']} | {c['precision']:.3f} | {c['recall']:.3f} "
                 f"| {c['f1']:.3f} | {c['false_positive_rate']:.1%} |")
    b = result["recommended"]
    L.append("")
    L.append(f"**建议阈值 {b['threshold']}**（{result['rule']}）："
             f"P={b['precision']:.3f} R={b['recall']:.3f} F1={b['f1']:.3f} 误杀率={b['false_positive_rate']:.1%}")
    return "\n".join(L)


# ---------------------------------------------------------------- C. 商品结论对照

def _risk_level(rep: dict[str, Any]) -> str:
    """从 review_health 推风险等级。只比可计算的东西，不猜「推荐/不推荐」。"""
    h = rep.get("review_health") or {}
    ratio = h.get("negative_trust_ratio")
    high = h.get("negative_high") or 0
    total = h.get("negative_total") or 0
    if ratio is None:
        return "unknown"
    if ratio < 0.5 or (total and high / total >= 0.4):
        return "high"
    if ratio < 0.7:
        return "mid"
    return "low"


def compare_verdicts(truth_path: str, system_path: str) -> dict[str, Any]:
    """商品级对照：风险等级 + 首要问题维度 的一致率。

    truth.json: [{"sku": "...", "risk": "low|mid|high", "top_issue": "噪音与震动"}]
    system.json: analyze 输出（单个对象或数组）
    """
    with open(truth_path, encoding="utf-8") as fh:
        truth = {t["sku"]: t for t in json.load(fh)}
    with open(system_path, encoding="utf-8") as fh:
        sysrows = json.load(fh)
    if isinstance(sysrows, dict):
        sysrows = [sysrows]

    total = risk_ok = issue_ok = 0
    details = []
    for rep in sysrows:
        sku = (rep.get("item") or {}).get("sku_id", "")
        if sku not in truth:
            continue
        total += 1
        t = truth[sku]
        issues = rep.get("issues") or []
        sys_issue = issues[0]["issue"] if issues else ""
        sys_risk = _risk_level(rep)
        r_ok = bool(t.get("risk")) and t["risk"] == sys_risk
        i_ok = bool(t.get("top_issue")) and t["top_issue"] == sys_issue
        risk_ok += r_ok
        issue_ok += i_ok
        details.append({"sku": sku, "risk_match": r_ok, "issue_match": i_ok,
                        "system_risk": sys_risk, "truth_risk": t.get("risk"),
                        "system_top_issue": sys_issue, "truth_top_issue": t.get("top_issue")})

    if not total:
        return {"error": "truth 与 system 的 sku 无交集（检查 item.sku_id 是否一致）"}

    return {
        "total": total,
        "risk_agreement": round(risk_ok / total, 3),
        "issue_agreement": round(issue_ok / total, 3),
        "note": "只比可计算项；「推荐/不推荐」属 S5 模型输出，不纳入此处",
        "details": details,
    }


def render_compare(res: dict[str, Any]) -> str:
    if "error" in res:
        return f"对照失败：{res['error']}"
    L = [f"对照商品 {res['total']} 个", "",
         f"- 风险等级一致率：{res['risk_agreement']:.1%}",
         f"- 首要问题维度一致率：{res['issue_agreement']:.1%}",
         "", "| SKU | 系统风险 | 人工风险 | 系统首要问题 | 人工首要问题 |",
         "|---|---|---|---|---|"]
    for d in res["details"]:
        mark = lambda ok: "✓" if ok else "✗"
        L.append(f"| {d['sku']} | {mark(d['risk_match'])} {d['system_risk']} "
                 f"| {d['truth_risk']} | {mark(d['issue_match'])} {d['system_top_issue']} "
                 f"| {d['truth_top_issue']} |")
    return "\n".join(L)
