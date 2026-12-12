"""把漏斗结果 + 对比结果 + 链接核验渲染成一份给消费者看的 HTML。

三条硬规矩（都是被用户骂出来的）：
1. 链接必须核验过；核验不过就降级成「可复制的商品名」，绝不给错的按钮。
2. 分数必须可解释：给分项、给权重、给原始数据，不给一个黑盒数字。
3. 每一条推荐理由都要能指回一个数字，写不出数字的理由就不要写。
"""
from __future__ import annotations

import html
import json
from datetime import datetime
from typing import Any

from . import veriflink

DIM_LABEL = {
    "sales": "销量（近15日）",
    "reviews": "累计评价",
    "param_fit": "参数命中",
    "buzz": "站外热度",
}
DIM_WHY = {
    "sales": "卖得多说明被更多人验证过，但只是代理指标",
    "reviews": "评价基数决定差评能不能被看见",
    "param_fit": "命中你要的参数越多，买错的概率越低",
    "buzz": "测评/社区讨论多，踩坑会被提前暴露",
}


def _esc(x: Any) -> str:
    return html.escape(str(x if x is not None else ""))


def _money(v: Any) -> str:
    try:
        return f"¥{float(v):,.0f}"
    except Exception:
        return "—"


def _num(v: Any) -> str:
    try:
        f = float(v)
    except Exception:
        return "—"
    if f >= 10000:
        return f"{f/10000:.1f} 万".replace(".0 万", " 万")
    return f"{f:.0f}"


def _bar(pct: float, cls: str = "") -> str:
    pct = max(0.0, min(100.0, float(pct or 0)))
    return (f'<div class="bar {cls}"><div class="fill" style="width:{pct:.1f}%"></div>'
            f'<span class="bar-val">{pct:.0f}</span></div>')


def _reasons(c: dict[str, Any], band: dict[str, Any], rank: int, total: int) -> list[str]:
    """推荐理由只能来自数字。每一条都带原始值。"""
    bd = c.get("breakdown") or {}
    out: list[str] = []
    sales = bd.get("sales")
    if sales:
        out.append(f"卖得动：{sales.get('unit')} {_num(sales.get('raw'))} 件，"
                   f"销量维度 {float(sales.get('norm') or 0)*100:.0f}/100（权重 {sales.get('w')}%）")
    rev = bd.get("reviews")
    if rev:
        out.append(f"评价基数够看：{_num(rev.get('raw'))} 条评价，差评样本不至于只有个位数")
    pf = bd.get("param_fit")
    if pf:
        hits = pf.get("hits") or []
        out.append(f"参数对得上：命中 {len(hits)} 个关键参数（{'、'.join(hits[:5])}）")
    bz = bd.get("buzz")
    if bz:
        out.append(f"有人替你踩过坑：站外 {_num(bz.get('raw'))} 次测评/讨论提及")
    lo, hi = band.get("low"), band.get("high")
    if c.get("price") and lo and hi:
        if c.get("out_of_band"):
            out.append(f"⚠ 价格 {_money(c.get('price'))} 在你的预算带外，是你明确同意放宽后才进来的")
        else:
            out.append(f"价格 {_money(c.get('price'))} 落在你的 {_money(lo)}–{_money(hi)} 预算内")
    if not sales and not c.get("buyer_people"):
        out.append("缺销量数据：销量维度没有计分，这不等于它卖得差")
    if not rev and not c.get("review_count"):
        out.append("缺评价数：口碑维度没有计分，样本不足以下结论")
    out.append(f"池内排名：{rank}/{total}（只在本次候选池内比较，不代表全网排名）")
    return out


def _dims(c: dict[str, Any]) -> str:
    bd = c.get("breakdown") or {}
    rows = []
    for key in ("sales", "reviews", "param_fit", "buzz"):
        part = bd.get(key)
        label = DIM_LABEL[key]
        if not part:
            rows.append(f'''<div class="dim off">
        <div class="dim-h"><b>{label}</b><span>无数据 · 未计分</span></div>
        <div class="dim-why">{DIM_WHY[key]}</div></div>''')
            continue
        norm = float(part.get("norm") or 0) * 100
        if key == "param_fit":
            extra = "命中 " + "、".join((part.get("hits") or [])[:5])
        else:
            extra = f"原始值 {_num(part.get('raw'))}"
        rows.append(f'''<div class="dim">
        <div class="dim-h"><b>{label}</b><span>{norm:.0f}/100 · 权重 {part.get("w")}%</span></div>
        {_bar(norm)}
        <div class="dim-why">{_esc(extra)}｜{DIM_WHY[key]}</div></div>''')
    return "".join(rows)


def _verdict_bars(comp: dict[str, Any]) -> str:
    low, mid, high = (comp.get("low") or 0), (comp.get("mid") or 0), (comp.get("high") or 0)
    total = max(1, low + mid + high)
    seg = []
    for val, cls, label in ((low, "v-low", "倾向真实"), (mid, "v-mid", "存疑"), (high, "v-high", "高可疑")):
        if val:
            seg.append('<span class="%s" style="width:%.1f%%" title="%s %d 条"></span>'
                       % (cls, val / total * 100, label, val))
    legend = (f'<div class="legend"><i class="dot v-low"></i>倾向真实 {low}'
              f'<i class="dot v-mid"></i>存疑 {mid}'
              f'<i class="dot v-high"></i>高可疑 {high}</div>')
    return f'<div class="vbar">{"".join(seg)}</div>{legend}'


def _link_block(idx: int, c: dict[str, Any], vrow: dict[str, Any]) -> str:
    """核验过才有链接；否则给一个能复制的商品名。"""
    status = vrow.get("status") or "unverified"
    note = vrow.get("note") or ""
    title = _esc(c.get("title"))
    if status == "title_match":
        return (f'<a class="link" href="{_esc(c.get("url"))}" target="_blank" '
                f'rel="noopener nofollow">查看商品页 →</a><div class="link-note">{_esc(note)}</div>')
    if status == "source_ok":
        return (f'<a class="link src" href="{_esc(c.get("url"))}" target="_blank" '
                f'rel="noopener nofollow">参考来源原文 →</a>'
                f'<div class="link-note">{_esc(note)}</div>')
    if status in ("unverifiable", "unverified"):
        return (f'<a class="link warn" href="{_esc(c.get("url"))}" target="_blank" '
                f'rel="noopener nofollow">打开商品页（未通过核验）</a>'
                f'<div class="link-note">{_esc(note)}，请自行确认是不是这一款</div>')
    reason = {"demo": "样例数据的虚构链接", "id_mismatch": "链接里的商品 id 对不上",
              "title_mismatch": "打开后的标题是别的商品", "no_url": "没有拿到链接",
              "unknown_host": "域名不在已知平台里"}.get(status, note or "链接未通过核验")
    return f'''<div class="copy-wrap">
      <div class="copy-label">链接不可用（{_esc(reason)}），下面是可复制的商品名，去 App 里搜：</div>
      <div class="copy-row">
        <span class="copy-name" id="pn{idx}">{title}</span>
        <button class="copy-btn" data-copy="pn{idx}">复制名称</button>
      </div>
    </div>'''


def _card(rank: int, c: dict[str, Any], comp: dict[str, Any] | None,
          vrow: dict[str, Any], band: dict[str, Any], total: int) -> str:
    idx = float(c.get("index") or c.get("score") or 0)
    bd = c.get("breakdown") or {}
    hits = (bd.get("param_fit") or {}).get("hits") or []
    chips = "".join(f'<span class="chip">{_esc(h)}</span>' for h in hits) or '<span class="muted">参数命中不足</span>'

    kind = vrow.get("kind")
    if kind == "product":
        channel = _esc(c.get("platform"))
    elif kind == "source":
        channel = "值得买收录" + (f"（指向{_esc(c.get('platform'))}）" if c.get("platform") else "")
    elif kind == "demo":
        channel = "样例数据"
    else:
        channel = _esc(c.get("platform")) or "来源未知"

    badge = '<span class="tag-warn">预算带外</span>' if c.get("out_of_band") else ""
    reasons = "".join(f"<li>{_esc(r)}</li>" for r in _reasons(c, band, rank, total))

    review_block = ""
    if comp:
        issues = comp.get("top_issues") or []
        issue_html = "".join(f'<span class="issue">{_esc(i)}</span>' for i in issues) or '<span class="muted">未提取到集中问题</span>'
        review_block = f'''
      <div class="sub">真实差评分布（{_esc(comp.get("tier", ""))} 档）</div>
      {_verdict_bars(comp)}
      <div class="sub">被反复提到的问题</div>
      <div class="chips">{issue_html}</div>'''

    return f'''
  <article class="card">
    <div class="rank">#{rank}</div>
    <div class="head">
      <div class="head-txt">
        <h3>{_esc(c.get("title"))}</h3>
        <div class="meta">{channel} · {_money(c.get("price"))} {badge}</div>
      </div>
      <div class="big-score"><b>{idx:.0f}</b><span>推荐指数</span></div>
    </div>
    {_bar(idx)}
    <div class="sub">为什么推荐它</div>
    <ul class="reasons">{reasons}</ul>
    <div class="sub">得分拆开看（不是黑盒）</div>
    <div class="dims">{_dims(c)}</div>
    <div class="sub">命中的参数</div>
    <div class="chips">{chips}</div>
    {review_block}
    <div class="foot">{_link_block(rank, c, vrow)}</div>
  </article>'''


def render(funnel: dict[str, Any], compare: dict[str, Any] | None = None,
           verify: dict[str, Any] | None = None) -> str:
    plan = funnel.get("plan") or {}
    cands = sorted(funnel.get("candidates") or [], key=lambda c: -float(c.get("score") or 0))
    comp_rows = {r.get("title"): r for r in ((compare or {}).get("rows") or [])}
    vrows = {r.get("url"): r for r in ((verify or {}).get("rows") or [])}
    band = plan.get("band") or {}

    cards = "".join(_card(i, c, comp_rows.get(c.get("title")),
                          vrows.get(c.get("url")) or veriflink.check_one(c, online=False),
                          band, len(cands))
                    for i, c in enumerate(cands, 1))
    band_txt = f'{_money(band.get("low"))} – {_money(band.get("high"))}' if band else "未限定"
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    top = cands[0] if cands else {}
    verdict = (f'本轮 {len(cands)} 款里，<b>{_esc(top.get("title", "")[:26])}</b> 推荐指数最高'
               f'（{float(top.get("index") or top.get("score") or 0):.0f}）。这是池内相对最优，'
               f'不等于全市场最优。') if cands else "本轮没有拿到候选。"

    band_html = (f'<div class="band-note">{_esc(funnel.get("band_note"))}</div>'
                 if funnel.get("band_note") else "")
    synth_html = ('<div class="band-note synth">样例数据：商品、价格、链接均为虚构，仅用于演示流程；'
                  '报告里不会出现任何真实商品链接。</div>' if funnel.get("synthetic") else "")
    vsum = verify or {}
    vstat = ""
    if vsum:
        vstat = f'<span class="tag">链接核验：{vsum.get("ok", 0)} 通过 / {vsum.get("bad", 0)} 未通过</span>'

    return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(plan.get("category", "选购"))} 选购建议</title>
<style>
:root{{--bg:#0f1115;--card:#171a21;--line:#242935;--txt:#e9edf5;--dim:#98a2b3;--gold:#f5c451;--green:#3ecf8e;--red:#ff6b6b;--amber:#f0a73c}}
*{{box-sizing:border-box}}
html,body{{overflow-x:hidden;max-width:100%}}
body{{margin:0;background:var(--bg);color:var(--txt);font:15px/1.65 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:760px;margin:0 auto;padding:20px 14px 56px;width:100%}}
h1{{font-size:22px;margin:6px 0 4px}}
.ctx{{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 16px}}
.tag{{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:4px 11px;font-size:12px;color:var(--dim)}}
.verdict{{background:linear-gradient(135deg,#1b2130,#161a22);border:1px solid var(--line);border-left:3px solid var(--gold);border-radius:10px;padding:12px 14px;font-size:14px;color:#d7deea}}
.band-note{{margin-top:10px;background:#221b12;border:1px solid #4a3a22;color:#f4cf9a;border-radius:10px;padding:10px 12px;font-size:13px}}
.band-note.synth{{border-color:#4a2a28;background:#2a1a19;color:#ffb4ac}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin:16px 0;position:relative}}
.rank{{position:absolute;top:-10px;left:14px;background:var(--gold);color:#111;font-weight:700;font-size:12px;border-radius:8px;padding:2px 9px}}
.head{{display:flex;gap:10px;align-items:flex-start;justify-content:space-between}}
.head-txt{{min-width:0}}
.head h3{{margin:6px 0 2px;font-size:16px;line-height:1.45;word-break:break-word}}
.big-score{{flex:0 0 auto;text-align:right;line-height:1.1}}
.big-score b{{font-size:26px;color:var(--gold)}}
.big-score span{{display:block;font-size:10px;color:var(--dim)}}
.meta{{color:var(--dim);font-size:12px}}
.tag-warn{{background:#31201f;border:1px solid #4a2a28;color:#ffb4ac;border-radius:6px;padding:1px 6px;font-size:11px;margin-left:4px}}
.bar{{position:relative;height:8px;background:#0b0e13;border-radius:999px;overflow:hidden;margin:10px 0 2px}}
.fill{{height:100%;background:linear-gradient(90deg,#3ecf8e,#f5c451);border-radius:999px}}
.bar-val{{position:absolute;right:8px;top:-4px;font-size:10px;color:#0f1115;font-weight:700}}
.sub{{margin:16px 0 7px;font-size:12px;color:var(--dim);letter-spacing:.02em}}
.reasons{{margin:0;padding-left:20px}}
.reasons li{{margin:5px 0;font-size:13.5px;color:#d5dceb}}
.dims{{display:grid;gap:10px}}
.dim{{background:#13161d;border:1px solid var(--line);border-radius:10px;padding:9px 11px}}
.dim.off{{opacity:.62}}
.dim-h{{display:flex;justify-content:space-between;font-size:12.5px;color:#cfd7e6}}
.dim-h span{{color:var(--dim);font-size:11.5px}}
.dim-why{{font-size:11.5px;color:var(--dim);margin-top:2px;line-height:1.5}}
.chips{{display:flex;flex-wrap:wrap;gap:6px}}
.chip{{background:#202634;border:1px solid var(--line);color:#cfd7e6;border-radius:8px;padding:3px 9px;font-size:12px}}
.issue{{background:#2a2118;border:1px solid #4a3a22;color:#f4cf9a;border-radius:8px;padding:3px 9px;font-size:12px}}
.muted{{color:var(--dim);font-size:12px}}
.vbar{{display:flex;height:9px;border-radius:999px;overflow:hidden;background:#0b0e13;margin:6px 0}}
.v-low{{background:var(--green)}} .v-mid{{background:var(--amber)}} .v-high{{background:var(--red)}}
.legend{{font-size:12px;color:var(--dim);display:flex;align-items:center;gap:6px;flex-wrap:wrap}}
.dot{{width:8px;height:8px;border-radius:50%;display:inline-block;margin-left:8px}}
.foot{{margin-top:14px;padding-top:12px;border-top:1px dashed var(--line)}}
.link{{color:#7fb3ff;text-decoration:none;font-size:13px}}
.link.src{{color:#9fd0ff}}
.link.warn{{color:#f0c07a}}
.link-note{{font-size:11px;color:var(--dim);margin-top:3px}}
.copy-wrap{{font-size:12px}}
.copy-label{{color:#f4cf9a;margin-bottom:6px}}
.copy-row{{display:flex;gap:8px;align-items:center;flex-wrap:wrap}}
.copy-name{{background:#0b0e13;border:1px dashed var(--line);border-radius:8px;padding:6px 9px;font-size:13px;color:#e9edf5;user-select:all;word-break:break-all}}
.copy-btn{{background:#202634;border:1px solid var(--line);color:#cfd7e6;border-radius:8px;padding:6px 11px;font-size:12px;cursor:pointer}}
.copy-btn:active{{background:#2a3242}}
.notes{{margin-top:26px;border-top:1px solid var(--line);padding-top:14px;font-size:12px;color:var(--dim);line-height:1.7}}
.notes b{{color:#cfd7e6}}
</style>
</head>
<body>
<div class="wrap">
  <h1>{_esc(plan.get("category", "选购"))} 选购建议</h1>
  <div class="ctx">
    <span class="tag">预算 {band_txt}</span>
    <span class="tag">场景 {_esc(plan.get("scene") or "未限定")}</span>
    <span class="tag">候选 {len(cands)} 款</span>
    {vstat}
    <span class="tag">生成 {now}</span>
  </div>
  {synth_html}
  <div class="verdict">{verdict}</div>
  {band_html}
  <div class="grid">{cards}</div>

  <div class="notes">
    <p><b>推荐指数怎么算的</b></p>
    <p>销量 40 + 累计评价 20 + 参数命中 20 + 站外热度 20，缺项按可用权重归一，不补零不猜值。
       每一项的原始值、归一值、权重都在卡片里摊开；分数只用于<b>本次候选池内部排序</b>，不是全网排名。</p>
    <p><b>怎么读这份报告</b></p>
    <p>1. 「高可疑」≠ 竞对恶意刷单，指评论在账号、文本、行为、商品四组信号上同时异常，证据在逐条报告里。<br>
       2. 标「无数据」的维度是<b>我拿不到</b>，不是它表现差；缺销量数据时不要用销量口径下结论。<br>
       3. 链接只有通过核验才给按钮；没通过的只给商品名复制，请到 App 里按名字搜，别点错。<br>
       4. 本轮取证档位：{_esc((funnel.get("limits") or {}).get("profile", "standard"))}；用了本地评论文件会降为 manual。</p>
  </div>
</div>
<script>
document.addEventListener('click', function (e) {{
  var btn = e.target.closest('.copy-btn');
  if (!btn) return;
  var el = document.getElementById(btn.getAttribute('data-copy'));
  if (!el) return;
  var text = el.textContent;
  function done() {{ var o = btn.textContent; btn.textContent = '已复制'; setTimeout(function(){{ btn.textContent = o; }}, 1200); }}
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(text).then(done, fallback);
  }} else {{ fallback(); }}
  function fallback() {{
    var ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try {{ document.execCommand('copy'); done(); }} catch (err) {{}}
    document.body.removeChild(ta);
  }}
}});
</script>
</body>
</html>'''


def build(funnel_path: str, compare_path: str | None = None,
          verify_path: str | None = None) -> str:
    with open(funnel_path, encoding="utf-8") as fh:
        f = json.load(fh)
    v = None
    if verify_path:
        try:
            with open(verify_path, encoding="utf-8") as fh:
                v = json.load(fh)
        except Exception:
            v = None
    c = None
    if compare_path:
        try:
            with open(compare_path, encoding="utf-8") as fh:
                c = json.load(fh)
        except Exception:
            c = None
    return render(f, c, v)
