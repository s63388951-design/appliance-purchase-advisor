"""把 P1 之后断掉的链子接上：用户选完 2–3 款，一条命令跑到对比表。

为什么要单独一个命令：
- funnel 故意停在 P1（不替用户决定），这是设计；
- 但「停下来」不等于「剩下的让用户自己敲」——选完之后应该一条命令继续到底。
"""
from __future__ import annotations

import json
import os
from typing import Any

from . import login as login_mod
from . import report
from .adapters import registry
from .models import ItemProfile
from .normalize import normalize_records

QUALITY = {"api": 1.0, "browser": 0.9, "public": 0.6, "manual": 0.5}


def _summary(c: dict[str, Any], rep: dict[str, Any], tier: str) -> dict[str, Any]:
    health = rep.get("review_health") or {}
    issues = rep.get("issues") or []
    top = []
    for it in issues[:3]:
        if isinstance(it, dict):
            top.append(it.get("issue") or it.get("label") or it.get("name") or "")
        else:
            top.append(str(it))
    return {
        "title": c.get("title", ""),
        "platform": c.get("platform", ""),
        "price": c.get("price"),
        "tier": tier,
        "reviews": (rep.get("sample") or {}).get("n") or (rep.get("sample") or {}).get("total"),
        "high": (health.get("high") or health.get("high_suspicion") or 0),
        "mid": (health.get("mid") or health.get("uncertain") or 0),
        "low": (health.get("low") or health.get("likely_real") or 0),
        "top_issues": [t for t in top if t],
        "category_focus": rep.get("category_focus"),
    }


def run(funnel: dict[str, Any], picks: list[int], out: str = "./out",
        on_log=None) -> dict[str, Any]:
    cands = funnel.get("candidates") or []
    if not cands:
        return {"status": "no_candidates", "hint": "先跑 funnel 拿到候选清单"}

    chosen = []
    for i in picks:
        if 1 <= i <= len(cands):
            chosen.append(cands[i - 1])
    if not chosen:
        return {"status": "bad_picks", "hint": f"候选只有 {len(cands)} 款，请按 1–{len(cands)} 选"}

    log = on_log or (lambda m: None)
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for c in chosen:
        platform = c.get("platform") or "jd"
        # 漏斗已经把平台商品 id 抠出来放在 goods_id/ids 里，直接吃，别再让用户重贴链接
        sku = str(c.get("sku") or c.get("goods_id") or "")
        if not sku and c.get("ids"):
            sku = str(next(iter(c["ids"].values()), ""))
        if not sku and (c.get("url") or c.get("title")):
            try:
                info = login_mod.resolve_sku(c.get("url", ""), platform, title=c.get("title", ""))
            except Exception as exc:
                skipped.append({"title": c.get("title", ""), "why": f"解析商品 id 失败：{type(exc).__name__}"})
                continue
            if info.get("needs_login"):
                # 先询问是否采集，不直接弹扫码；同意后重跑再出码
                offer = login_mod.login_offer(platform)
                return offer
            if info.get("ok"):
                sku = info["sku"]
                log(f"{c.get('title','')[:20]} → sku {sku}（{info.get('via')}）")
        if not sku:
            skipped.append({"title": c.get("title", ""), "why": "拿不到商品 id（导购页未暴露）"})
            continue

        try:
            res, flog = registry.fetch_reviews(
                platform, sku_id=sku, goods_id=sku if platform == "pdd" else "",
            )
        except Exception as exc:
            skipped.append({"title": c.get("title", ""), "why": f"评论采集异常：{type(exc).__name__}"})
            continue
        if not res.ok:
            if getattr(res, "needs_login", False):
                offer = login_mod.login_offer(platform)
                return offer
            skipped.append({"title": c.get("title", ""), "why": res.error})
            continue

        try:
            reviews = normalize_records(res.rows, platform=platform, sku_id=sku, tier=res.tier)
            item = ItemProfile(sku_id=sku, platform=platform, title=c.get("title", ""),
                               price=c.get("price"))
            rep = report.analyze(reviews, item, {
                "tier": res.tier, "quality": QUALITY.get(res.tier, 0.4),
                "degraded": res.degraded, "source": res.source, "fetch_log": flog,
            })
            row = _summary(c, rep, res.tier)
            row["sku"] = sku
            rows.append(row)
        except Exception as exc:
            skipped.append({"title": c.get("title", ""), "why": f"尽调分析异常：{type(exc).__name__}"})
            continue

    os.makedirs(out, exist_ok=True)
    payload = {"status": "ok" if rows else "empty", "rows": rows, "skipped": skipped}
    with open(os.path.join(out, "compare.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(out, "compare.md"), "w", encoding="utf-8") as fh:
        fh.write(render(payload))
    return payload


def render(payload: dict[str, Any]) -> str:
    rows = payload.get("rows") or []
    L = ["# 横向对比", ""]
    if not rows:
        L.append("这一轮没有拿到可用评论，被跳过的原因如下：")
        for s in payload.get("skipped", []):
            L.append(f"- {s.get('title','')[:40]}：{s.get('why')}")
        return "\n".join(L) + "\n"

    L.append("| 维度 | " + " | ".join(r["title"][:16] for r in rows) + " |")
    L.append("|---|" + "---|" * len(rows))
    for key, label in (("price", "价格"), ("reviews", "评论数"), ("low", "倾向真实"),
                       ("mid", "存疑"), ("high", "高可疑")):
        L.append(f"| {label} | " + " | ".join(str(r.get(key) or "—") for r in rows) + " |")
    L.append("| 主要问题 | " + " | ".join("、".join(r["top_issues"]) or "—" for r in rows) + " |")
    L.append("")
    L.append("> 高可疑数不是「竞争对家」，只代表这条评论的证据组合异常（账号/文本/行为/商品四组信号）。")
    return "\n".join(L) + "\n"
