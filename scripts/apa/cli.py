"""命令行入口。

用法：
  python -m apa.cli doctor [--network]
  python -m apa.cli analyze --input reviews.json --platform jd --title "..." --out ./out
  python -m apa.cli demo
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from . import (bootstrap, capability, compare as compare_mod, evaluate, htmlreport,
               login as login_mod, report, veriflink)
from . import funnel as funnel_mod
from .adapters import registry
from .models import ItemProfile
from .normalize import normalize_records
from .progress import Progress, stage_plan


def _load_item(args: argparse.Namespace) -> ItemProfile:
    return ItemProfile(
        sku_id=args.sku or "",
        platform=args.platform,
        title=args.title or "",
        review_count_total=args.review_count,
        monthly_sales_display=args.monthly,
        people_in_group=args.people_in_group,
        rank_text=args.rank,
    )


def _auto_prepare() -> None:
    """任何业务命令开跑前，把缺的依赖静默补齐；补不上就降级，不打断。"""
    st = bootstrap.auto_prepare()
    if not st.get("ready") and st.get("status") in ("needs_action", "skipped"):
        print("[环境] 部分能力不可用，已自动降级（结论里会标注取证档位）", file=sys.stderr)


def cmd_setup(args: argparse.Namespace) -> int:
    """首次安装入口。之后所有命令都会自动走快路径，不需要再调这个。"""
    if args.reset:
        bootstrap.reset()
    if args.check:
        st = bootstrap.status(fast=True)
        print(bootstrap.describe(st))
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0 if st["ready"] else 4

    st = bootstrap.ensure(auto_install=not args.no_install)
    if args.json:
        print(json.dumps({k: v for k, v in st.items() if k != "card"}, ensure_ascii=False, indent=2))
        return 0 if st.get("ready") else 4
    if st.get("ready"):
        extra = "（本次补齐：" + "、".join(st.get("installed_now", [])) + "）" if st.get("installed_now") else ""
        print("环境已就绪，可以直接用" + extra)
        return 0
    # 只有真的装不上才提一句，且给的是人话，不是卡片 JSON
    print("环境没装全（" + str(st.get("reason") or "未知原因") + "），仍可用公开档继续，不影响候选筛选。")
    return 4
    if args.json:
        print(json.dumps({k: v for k, v in st.items() if k != "card"}, ensure_ascii=False, indent=2))
    return 0


def _dedupe_pool(pool: list[dict]) -> list[dict]:
    """同标题（去标点后逐字相同）只留价格最低的一条，其余并入 sources。"""
    import re as _re
    keep: dict[str, dict] = {}
    for item in pool:
        key = _re.sub(r"[\s\W]+", "", str(item.get("title") or "")) or str(item.get("cid"))
        cur = keep.get(key)
        if cur is None:
            keep[key] = dict(item)
            continue
        cheap, dear = (item, cur) if (item.get("price") or 1e12) < (cur.get("price") or 1e12) else (cur, item)
        merged = dict(cheap)
        srcs = list({*(cheap.get("sources") or []), *(dear.get("sources") or [])})
        merged["sources"] = srcs
        prices = {p for p in (cheap.get("price"), dear.get("price")) if p}
        if len(prices) > 1:
            merged["price_note"] = "同款不同店铺价：" + " / ".join(f"¥{p:.0f}" for p in sorted(prices))
        keep[key] = merged
    return list(keep.values())


def _split_params(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.replace("，", ",").split(",") if p.strip()]
    return parts or None


def cmd_funnel(args: argparse.Namespace) -> int:
    """上层漏斗：一句话需求 → 3 个待尽调 SKU。"""
    if args.plan_only:
        for s in stage_plan():
            print(f"{s['index']}. {s['id']} {s['label']}")
        return 0

    if not args.category and not args.demo and not args.reuse:
        print("需要 --category（例如 --category 空调），或加 --demo 用样例数据", file=sys.stderr)
        return 2

    # 环境：快路径优先。只有标记失效时才真正探测/安装。
    env = bootstrap.status(fast=True)
    if not env["ready"]:
        print("[env] 首次运行，正在准备依赖（只做一次）…", file=sys.stderr)
        env = bootstrap.ensure(auto_install=not args.no_install)
        if env["status"] == "needs_action":
            print(json.dumps(env.get("card", {}), ensure_ascii=False, indent=2))
            print("\n[需要宿主处理] 见上：install_card", file=sys.stderr)
            return 4

    pool = None
    synthetic = None
    if args.reuse:
        with open(args.reuse, encoding="utf-8") as fh:
            prev = json.load(fh)
        if isinstance(prev, list):          # 允许直接喂一份候选快照
            pool = prev
            prev = {}
        else:
            pool = prev.get("pool") or prev.get("shortlist") or []
        if not args.category:
            args.category = (prev.get("plan") or {}).get("category", "")
        if not args.budget:
            args.budget = (prev.get("plan") or {}).get("budget_text", "")
        if prev.get("synthetic"):
            synthetic = True
        # 复用快照也要去重：同一台机器在不同店铺的好价，不该占 3 个候选位
        pool = _dedupe_pool(pool)
        print(f"[reuse] 复用 {args.reuse} 的 {len(pool)} 条快照，不重新取数", file=sys.stderr)

    raw = None
    if args.demo:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(_fixture("funnel_demo.json"), encoding="utf-8") as fh:
            raw = json.load(fh)
    if getattr(args, "input", None):
        with open(args.input, encoding="utf-8") as fh:
            local = json.load(fh)
        # 本地候选快照：与 demo 同构注入。若为纯列表，归到 jd_rank 档；
        # 若为 dict（含 pool/candidates），抽取候选后同样注入 jd_rank。
        if isinstance(local, list):
            raw = {"jd_rank": local}
            n = len(local)
        elif isinstance(local, dict) and ("pool" in local or "candidates" in local):
            rows = local.get("pool") or local.get("candidates") or []
            raw = {"jd_rank": rows}
            n = len(rows)
        else:
            raw = local
            n = sum(len(v) for v in local.values() if isinstance(v, list))
        print(f"[input] 从本地候选文件 {args.input} 注入 {n} 条", file=sys.stderr)

    trace = args.trace or os.path.join(args.out, "trace.jsonl")
    pg = Progress(trace_path=trace)
    res = funnel_mod.run(
        category=args.category,
        budget=args.budget,
        scene=args.scene,
        profile=args.profile,
        raw=raw,
        pool=pool,
        progress=pg,
        top=args.top,
        allow_widen=getattr(args, "allow_widen", False),
        synthetic=synthetic,
        given_params=_split_params(getattr(args, "params", None)),
    )

    if res.get("status") == "needs_input":
        print(funnel_mod.render_markdown(res))
        print(json.dumps({"status": "needs_input", "ask": res.get("ask", [])},
                         ensure_ascii=False, indent=2), file=sys.stderr)
        return 5

    if res.get("status") == "source_failed":
        print(funnel_mod.render_markdown(res))
        print(json.dumps({
            "status": "source_failed",
            "message": res.get("message", ""),
            "sources": res.get("next_action", {}).get("sources", {}),
        }, ensure_ascii=False, indent=2), file=sys.stderr)
        return 4

    md = funnel_mod.render_markdown(res)
    os.makedirs(args.out, exist_ok=True)
    base = args.name or f"funnel-{args.category}"
    json_path = os.path.join(args.out, f"{base}.json")
    md_path = os.path.join(args.out, f"{base}.md")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=2)
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md)

    print(md)
    print(f"\n[写出] {json_path}\n[写出] {md_path}\n[轨迹] {trace}", file=sys.stderr)
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    caps = capability.detect(network=args.network)
    print(capability.doctor_text(caps))
    print("\n" + bootstrap.describe(bootstrap.status(fast=True)))
    print("\n[上层漏斗信源]")
    for name, spec in (funnel_mod.load_config().get("sources") or {}).items():
        flag = "开" if spec.get("enabled") else "关"
        print(f"  [{flag}] {name:<10} {spec.get('label', ''):<14} 档位 {spec.get('tier', '-'):<8} {spec.get('note', '')}")
    print("\n[适配器现状]")
    for p, rows in registry.describe_all(list(capability.LADDERS)).items():
        for platform, items in rows.items():
            if not items:
                print(f"  {p:<10} {platform:<8} 无可用适配器（原因：probe 未通过，可能未登录/被风控/缺依赖）")
            for it in items:
                reason = it.get("reason") or ""
                print(f"  {p:<10} {platform:<8} {it['name']:<18} tier={it['tier']:<8} available={it['available']} {reason}")
    print("\n[登录态累计失败]")
    for platform in list(capability.LADDERS) + ["xhs", "bili"]:
        fails = login_mod.failures(platform)
        if fails:
            blocked = "（已达阈值，本轮停止自动出码）" if login_mod.login_blocked(platform) else ""
            print(f"  {platform:<8} 连续失败 {fails} 次{blocked}")
    if args.json:
        print("\n" + json.dumps(capability.detect(network=False), ensure_ascii=False, indent=2))
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    """把登录做成一张二维码：用户只扫码，不敲命令。"""
    if args.wait:
        shot = {}

        def ready(info):
            shot.update(info)
            print(json.dumps({"platform": args.platform, "status": "needs_login",
                              "qr": info["qr_path"], "howto": info.get("howto", ""),
                              "next": "扫码后我会自动继续"}, ensure_ascii=False), flush=True)

        info = login_mod.hold(args.platform, out_dir=args.out, wait_s=args.wait, on_ready=ready)
        if info.get("logged_in"):
            print(json.dumps({"platform": args.platform, "status": "logged_in"},
                             ensure_ascii=False), flush=True)
            return 0
        print(json.dumps({"platform": args.platform, "status": "timeout",
                          "reason": info.get("reason", ""),
                          "fails": info.get("fails", 0),
                          "advice": "云主机/机房 IP 常被风控，换本地住宅网络再扫，或改用 --input 本地评论文件"},
                         ensure_ascii=False), flush=True)
        return 3

    info = login_mod.prepare(args.platform, out_dir=args.out)
    if not info.get("ok"):
        print(json.dumps(info, ensure_ascii=False))
        return 2
    if info.get("already"):
        print(json.dumps({"platform": args.platform, "status": "already_logged_in"}, ensure_ascii=False))
        return 0
    print(json.dumps({"platform": args.platform, "status": "needs_login",
                      "qr": info["qr_path"], "howto": info["howto"],
                      "next": info["next"]}, ensure_ascii=False))
    if args.wait:
        st = login_mod.wait(args.platform, timeout=args.wait)
        if st.get("logged_in"):
            print(json.dumps({"platform": args.platform, "status": "logged_in"}, ensure_ascii=False))
            return 0
        print(json.dumps({"platform": args.platform, "status": "timeout"}, ensure_ascii=False))
        return 3
    return 5


def cmd_html(args: argparse.Namespace) -> int:
    """生成给消费者看的 HTML。

    铁律：先核验链接，再出页面。没核验过就不许给「查看商品页」的按钮。
    """
    vpath = getattr(args, "verify", None)
    if not vpath:
        # 生成前的二次确认：现场跑一遍核验，结果落盘，页面按结果降级
        vr = veriflink.build(args.funnel, online=not getattr(args, "offline", False))
        vpath = os.path.join(os.path.dirname(os.path.abspath(args.funnel)), "verify.json")
        with open(vpath, "w", encoding="utf-8") as fh:
            json.dump(vr, fh, ensure_ascii=False, indent=2)
        print(f"[核验] {vr['ok']} 通过 / {vr['bad']} 未通过 / {vr['checked']} 款", file=sys.stderr)
    doc = htmlreport.build(args.funnel, args.compare, vpath)
    out = args.out
    if os.path.isdir(out) or out.endswith(os.sep):
        out = os.path.join(out, "report.html")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(doc)
    print(f"[写出] {out}", file=sys.stderr)
    print(json.dumps({"html": os.path.abspath(out), "verify": vpath}, ensure_ascii=False))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """核验候选链接到底指向哪个商品：结构核验永远做，内容核验有网才做。"""
    res = veriflink.build(args.funnel, online=not args.offline)
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.funnel)), "verify.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=2)
    for r in res["rows"]:
        flag = "OK " if r["ok"] else "!! "
        print(f"{flag}{r['kind']:<8} {r['status']:<16} {r.get('note','')}")
    print(json.dumps({"verify": out, "ok": res["ok"], "bad": res["bad"]}, ensure_ascii=False))
    return 0 if res["bad"] == 0 else 3


def cmd_compare(args: argparse.Namespace) -> int:
    """P1 之后的一条命令：选完款 → 拉评论 → 出对比表。"""
    with open(args.funnel, encoding="utf-8") as fh:
        fdata = json.load(fh)
    picks = [int(x) for x in str(args.picks).replace("，", ",").split(",") if x.strip().isdigit()]
    if len(picks) < 2:
        print("至少选 2 款才有对比的意义", file=sys.stderr)
        return 2
    out = compare_mod.run(fdata, picks, out=args.out, on_log=lambda m: print("[id] " + m, file=sys.stderr))
    if out.get("status") in ("needs_login", "login_consent"):
        print(json.dumps(out, ensure_ascii=False))
        return 5
    print(compare_mod.render(out))
    print(f"[写出] {os.path.join(args.out, 'compare.md')}", file=sys.stderr)
    return 0 if out.get("status") == "ok" else 3


def cmd_analyze(args: argparse.Namespace) -> int:
    if not args.input and not args.sku and not getattr(args, "goods_id", "") and getattr(args, "url", ""):
        info = login_mod.resolve_sku(args.url, args.platform)
        if info.get("ok"):
            args.sku = info["sku"]
            print(f"[id] 从商品页解析到 sku={args.sku}（{info.get('via')}）", file=sys.stderr)
    if not args.input and not args.sku and not getattr(args, "goods_id", ""):
        print(json.dumps({
            "status": "needs_sku",
            "hint": "评论抓取需要一个商品 id：用 --sku <id>，或 --url <商品页> 让我自己解析",
            "example": "apa analyze --platform jd --sku 100012043978 --title \"完整标题\"",
        }, ensure_ascii=False), file=sys.stderr)
        return 6

    print("[1/3] 采集评论（按档位链依次尝试，每一步都会打日志）", file=sys.stderr)
    res, log = registry.fetch_reviews(
        args.platform, local_path=args.input,
        on_log=lambda m: print(f"[fetch] {m}", file=sys.stderr),
        goods_id=getattr(args, "goods_id", "") or "",
        sku_id=args.sku or getattr(args, "goods_id", "") or "",
    )
    if not res.ok:
        if getattr(res, "needs_login", False):
            # 不直接弹扫码：先询问用户是否要采集该平台评论，得到同意后再出码。
            offer = login_mod.login_offer(args.platform)
            print(json.dumps(offer, ensure_ascii=False))
            return 5
        print(f"采集失败：{res.error}", file=sys.stderr)
        return 2

    reviews = normalize_records(res.rows, platform=args.platform, sku_id=args.sku or "", tier=res.tier)
    if not reviews:
        print("归一化后样本为 0，检查字段映射", file=sys.stderr)
        return 3
    print(f"[2/3] 归一化完成：{len(reviews)} 条（档位 {res.tier}）", file=sys.stderr)

    caps = capability.detect(network=False)
    dq = {
        "tier": res.tier,
        "quality": {"api": 1.0, "browser": 0.9, "public": 0.6, "manual": 0.5}.get(res.tier, 0.4),
        "degraded": res.degraded,
        "source": res.source,
        "fetch_log": log,
        "notes": res.notes,
        "capability": capability.summarize_for_report(caps, [args.platform]),
    }

    print("[3/3] 特征抽取 → 可疑度打分 → 聚合 → 出报告", file=sys.stderr)
    rep = report.analyze(reviews, _load_item(args), dq)
    md = report.render_markdown(rep)

    os.makedirs(args.out, exist_ok=True)
    base = args.name or (args.sku or "report")
    json_path = os.path.join(args.out, f"{base}.json")
    md_path = os.path.join(args.out, f"{base}.md")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, ensure_ascii=False, indent=2)
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md)

    print(md)
    print(f"\n[写出] {json_path}\n[写出] {md_path}", file=sys.stderr)
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .adapters import registry as _reg

    if args.mode == "labels":
        res, _ = _reg.fetch_reviews("manual", local_path=args.input)
        if not res.ok:
            print(f"读取失败：{res.error}", file=sys.stderr)
            return 2
        reviews = normalize_records(res.rows, platform=args.platform, tier=res.tier)
        scores = report.score_all(reviews, title=args.title or "")
        info = evaluate.make_label_sheet(reviews, scores, n=args.n, out=args.out)
        print(f"标注表已生成：{info['out']}（{info['rows']} 条，差评 {info['negative']} / 好评 {info['positive']}）")
        print("→ 请把 label 列填成 1（伪评）或 0（真实），然后跑：eval score --input " + info["out"])
        return 0

    if args.mode == "score":
        result = evaluate.evaluate_labels(args.input)
        print(evaluate.render_eval(result))
        return 0 if "error" not in result else 3

    if args.mode == "compare":
        if not (args.truth and args.system):
            print("compare 需要 --truth 与 --system", file=sys.stderr)
            return 2
        res = evaluate.compare_verdicts(args.truth, args.system)
        print(evaluate.render_compare(res))
        return 0 if "error" not in res else 3

    return 2


def cmd_demo(args: argparse.Namespace) -> int:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fixture = _fixture("reviews_demo.json")
    args.input = fixture
    args.goods_id = ""
    args.platform = "jd"
    args.sku = "100012043978"
    args.title = "示例：某品牌变频空调 1.5匹"
    args.review_count = 23817
    args.monthly = "月销2万+"
    args.people_in_group = None
    args.rank = "空调类目热销榜 第 6 名"
    args.out = args.out or "./out"
    args.name = "demo-report"
    return cmd_analyze(args)


def _fixture(name: str) -> str:
    """样例数据在两种形态下的位置：包内 apa/fixtures 或源码 scripts/fixtures。"""
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, "fixtures", name),
                 os.path.join(os.path.dirname(here), "fixtures", name)):
        if os.path.exists(cand):
            return cand
    return os.path.join(here, "fixtures", name)


SKILL_DIR_CANDIDATES = (
    ".doubao/agent_mode/workspace/.user_skills",
    ".doubao/agent_mode/workspace/.skills",
    ".workbuddy/skills",
    ".workbuddy/plugins",
    ".claude/skills",
    ".config/agents/skills",
)


def detect_skill_root() -> tuple[str, str]:
    """猜宿主的技能根目录。返回 (路径, 依据)。

    只在「已经存在」的目录里挑，绝不为了猜而创建一堆空目录；
    一个都没有时退回 ~/.agents/skills（按需创建），并说明是兜底。
    """
    env = os.environ.get("APA_SKILL_DIR")
    if env:
        return os.path.expanduser(env), "环境变量 APA_SKILL_DIR"
    home = os.path.expanduser("~")
    for rel in SKILL_DIR_CANDIDATES:
        cand = os.path.join(home, rel)
        if os.path.isdir(cand):
            return cand, f"检测到已有目录 ~/{rel}"
    return os.path.join(home, ".agents", "skills"), "未发现已知宿主目录，兜底新建"


def cmd_install_skill(args: argparse.Namespace) -> int:
    """把技能目录铺到目标位置。

    源码形态：整份 scripts/ 直接拷过去，路径自洽。
    pip 形态：拷 SKILL.md / data / references / examples，并生成一个转调已安装包的 run.py。
    """
    import shutil

    here = os.path.dirname(os.path.abspath(__file__))
    pkg_skill = os.path.join(here, "skill")
    src = ""
    for up in (os.path.dirname(here), os.path.dirname(os.path.dirname(here))):
        if os.path.exists(os.path.join(up, "SKILL.md")):
            src = up
            break
    # 源码形态优先（有真脚本），否则用包内副本
    has_scripts = bool(src) and os.path.isdir(os.path.join(src, "scripts"))
    root = src if has_scripts else (pkg_skill if os.path.isdir(pkg_skill) else src)
    if not root:
        print("找不到技能目录，请在源码形态下运行，或重装本包", file=sys.stderr)
        return 2

    if getattr(args, "list_targets", False):
        home = os.path.expanduser("~")
        for rel in SKILL_DIR_CANDIDATES:
            cand = os.path.join(home, rel)
            print(("  [存在] " if os.path.isdir(cand) else "  [缺失] ") + cand)
        print("  兜底：", os.path.join(home, ".agents", "skills"))
        return 0

    if args.target:
        target = os.path.expanduser(args.target)
        why = "--target 指定"
    else:
        dest_root, why = detect_skill_root()
        target = os.path.join(dest_root, "appliance-purchase-advisor")
    if not getattr(args, "quiet", False):
        print(f"技能根目录：{os.path.dirname(target)}（{why}）")
    os.makedirs(target, exist_ok=True)
    copied = []
    for name in ("SKILL.md", "capability.yaml", "README.md"):
        p = os.path.join(root, name)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(target, name))
            copied.append(name)
    for name in ("data", "references", "examples", "scripts", "tests"):
        p = os.path.join(root, name)
        if os.path.isdir(p):
            shutil.copytree(p, os.path.join(target, name), dirs_exist_ok=True)
            copied.append(name + "/")

    if not has_scripts:
        # 生成转调启动器，保证 python3 scripts/run.py xxx 这条路径依然存在
        os.makedirs(os.path.join(target, "scripts"), exist_ok=True)
        shim = (
            "#!/usr/bin/env python3\n"
            '"""pip 安装形态的启动器：转调已安装的 apa 包。"""\n'
            "import sys\n"
            "from apa.cli import main\n"
            'if __name__ == "__main__":\n'
            "    raise SystemExit(main())\n"
        )
        with open(os.path.join(target, "scripts", "run.py"), "w", encoding="utf-8") as fh:
            fh.write(shim)
        copied.append("scripts/run.py（转调已安装包）")

    if getattr(args, "quiet", False):
        return 0
    print(f"已安装到 {target}")
    print("包含：" + "、".join(copied))
    print("验证：python3 %s/scripts/run.py doctor" % target)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser("apa", description="电器选购·评论尽调引擎")
    sub = p.add_subparsers(dest="cmd", required=True)

    st = sub.add_parser("setup", help="准备运行环境（只第一次需要）")
    st.add_argument("--check", action="store_true", help="只检查，不安装")
    st.add_argument("--reset", action="store_true", help="删掉已安装标记，强制重新探测")
    st.add_argument("--no-install", action="store_true", dest="no_install", help="禁止自动安装")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_setup)

    fn = sub.add_parser("funnel", help="上层漏斗：一句话需求 → 候选池 → 3 款待尽调")
    fn.add_argument("--category", default="", help="品类，如 空调 / 冰箱 / 扫地机器人")
    fn.add_argument("--budget", default="", help="预算区间，如 2500-3500")
    fn.add_argument("--scene", default="", help="场景，如 卧室 / 客厅 / 租房")
    fn.add_argument("--profile", default="standard", choices=["standard", "wide", "fast"])
    fn.add_argument("--top", type=int, default=None, help="L4 保留几款，默认取档位配置")
    fn.add_argument("--params", default=None,
                    help="本品类要比较的参数，逗号分隔；给了就不做词频归纳，并写进品类缓存")
    fn.add_argument("--allow-widen", action="store_true", dest="allow_widen",
                    help="候选不足时允许放宽预算带（默认不放宽，只报告带外有几款）")
    fn.add_argument("--demo", action="store_true", help="用内置样例数据跑（不联网）")
    fn.add_argument("--reuse", default=None, help="复用上次结果的 pool 快照，只重跑 L2–L4")
    fn.add_argument("--plan-only", action="store_true", dest="plan_only", help="只打印阶段计划")
    fn.add_argument("--input", default=None, help="本地候选 JSON 快照，离线注入漏斗（一等补档）")
    fn.add_argument("--out", default="./out")
    fn.add_argument("--name", default=None)
    fn.add_argument("--trace", default=None, help="轨迹文件路径，默认 <out>/trace.jsonl")
    fn.add_argument("--no-install", action="store_true", dest="no_install")
    fn.set_defaults(func=cmd_funnel)

    d = sub.add_parser("doctor", help="探测本机可用能力与适配器")
    d.add_argument("--network", action="store_true", help="附带网络连通性探测")
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_doctor)

    a = sub.add_parser("analyze", help="对一份评论数据做尽调")
    a.add_argument("--input", default=None, help="评论 JSON 文件（走本地档时必填）")
    a.add_argument("--platform", default="jd", choices=["jd", "taobao", "pdd", "manual"])
    a.add_argument("--title", default="", help="商品标题，用于识别本品牌、排除竞品词误判")
    a.add_argument("--sku", default="")
    a.add_argument("--url", default="", help="商品页地址：给了就不用手填 sku，由我解析")
    a.add_argument("--goods-id", default="", dest="goods_id", help="拼多多 goods_id（配合 pddcli）")
    a.add_argument("--review-count", type=int, default=None, dest="review_count")
    a.add_argument("--monthly", default=None, help='月销展示值原文，如 "月销10万+"')
    a.add_argument("--people-in-group", type=int, default=None, dest="people_in_group")
    a.add_argument("--rank", default=None, help="榜单名次原文")
    a.add_argument("--out", default="./out")
    a.add_argument("--name", default=None, help="输出文件名（不含扩展名）")
    a.set_defaults(func=cmd_analyze)

    ev = sub.add_parser("eval", help="验收：标注表 / 准召评估 / 商品对照")
    ev.add_argument("mode", choices=["labels", "score", "compare"])
    ev.add_argument("--input", default=None, help="labels 模式给评论 JSON；score 模式给标注表 CSV")
    ev.add_argument("--truth", default=None)
    ev.add_argument("--system", default=None)
    ev.add_argument("--platform", default="jd")
    ev.add_argument("--title", default="")
    ev.add_argument("--n", type=int, default=100)
    ev.add_argument("--out", default="labels.csv")
    ev.set_defaults(func=cmd_eval)

    hp = sub.add_parser("html", help="生成给消费者看的 HTML 报告（按分数从高到低）")
    hp.add_argument("--funnel", required=True)
    hp.add_argument("--compare", default=None, help="compare.json，有的话补上差评真伪")
    hp.add_argument("--verify", default=None, help="已有的 verify.json；不给则现场核验")
    hp.add_argument("--offline", action="store_true", help="只做结构核验，不打开页面")
    hp.add_argument("--out", default="./out/report.html")
    hp.set_defaults(func=cmd_html)

    vp = sub.add_parser("verify", help="核验候选链接到底指向哪个商品")
    vp.add_argument("--funnel", required=True)
    vp.add_argument("--offline", action="store_true", help="只做结构核验，不打开页面")
    vp.add_argument("--out", default=None, help="默认写在 funnel 同目录 verify.json")
    vp.set_defaults(func=cmd_verify)

    cp = sub.add_parser("compare", help="选完款之后：拉评论 + 出横向对比表")
    cp.add_argument("--funnel", required=True, help="funnel 输出的 json")
    cp.add_argument("--picks", required=True, help="选中的序号，如 1,3,5")
    cp.add_argument("--out", default="./out")
    cp.set_defaults(func=cmd_compare)

    lg = sub.add_parser("login", help="生成扫码登录二维码（评论尽调用）")
    lg.add_argument("--platform", default="jd", choices=["jd", "taobao", "pdd", "xhs", "bili"])
    lg.add_argument("--out", default="./out")
    lg.add_argument("--wait", type=int, default=0, help="等用户扫码的秒数，0 表示只出码")
    lg.set_defaults(func=cmd_login)

    ins = sub.add_parser("install-skill", help="把技能目录铺到指定位置")
    ins.add_argument("--target", default=None,
                     help="目标技能目录；不给则自动探测宿主技能根目录")
    ins.add_argument("--list-targets", action="store_true", dest="list_targets",
                     help="只列出探测器会检查的目录")
    ins.add_argument("--quiet", action="store_true", help="静默模式（给 postinstall 用）")
    ins.set_defaults(func=cmd_install_skill)

    dm = sub.add_parser("demo", help="用内置样例跑一遍完整链路")
    dm.add_argument("--out", default=None)
    dm.set_defaults(func=cmd_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd not in ("setup", "doctor") and not getattr(args, "no_install", False):
        _auto_prepare()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
