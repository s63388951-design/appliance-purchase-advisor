"""特征抽取：把每条评论变成一组可解释的、可复现的信号。

这一层是纯确定性代码——同样的输入永远得到同样的信号，
只有「这些信号合起来意味着什么」才交给模型。

所有 strength 取 0~1，代表该信号被命中的强度，权重在 scoring.py。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from .models import Review

# ---------------------------------------------------------------- 词典

# 电商评价里的高频套话。命中越多，越像模板/任务单。
MARKETING_PHRASES = (
    "物美价廉", "质量很好", "质量非常好", "性价比高", "性价比很高", "值得购买",
    "值得推荐", "强烈推荐", "非常满意", "很满意", "卖家服务好", "客服态度好",
    "物流很快", "物流迅速", "发货快", "包装很好", "包装精美", "正品",
    "良心卖家", "下次还来", "五星好评", "好评", "一分钱一分货",
    "高端大气上档次", "外观漂亮", "颜值高", "做工精细", "材质很好",
    "已经用了一段时间", "朋友推荐", "总体来说", "总而言之", "综上所述",
    "购物体验很棒", "售后无忧", "贴心", "棒棒哒", "赞赞赞", "好评如潮",
)

# 竞品品牌词。命中且非本商品品牌，是「恶意差评」最硬的一类证据。
BRAND_LEXICON = (
    "美的", "格力", "海尔", "海信", "小米", "米家", "华为", "荣耀", "苹果",
    "戴森", "追觅", "石头", "科沃斯", "云鲸", "添可", "九阳", "苏泊尔",
    "松下", "西门子", "博世", "LG", "三星", "索尼", "TCL", "创维", "方太",
    "老板", "华帝", "林内", "能率", "AO史密斯", "A.O.史密斯", "沁园", "安吉尔",
    "3M", "霍尼韦尔", "布鲁雅尔", "飞利浦", "莱克", "小狗", "德尔玛",
    "徕芬", "素士", "usmile", "倍轻松", "SKG", "欧乐B", "博朗", "飞科",
    "联想", "惠普", "戴尔", "华硕", "宏碁", "机械革命", "神舟", "雷神",
    "雅马哈", "Bose", "JBL", "哈曼卡顿", "漫步者", "森海塞尔", "铁三角",
    "anker", "安克", "倍思", "绿联", "紫米", "realme", "一加", "iQOO",
    "OPPO", "vivo", "魅族", "努比亚", "中兴", "摩托罗拉",
)

# 「引导去别处买」的句式，和竞品词一起出现时可信度极高
DIVERSION_PATTERNS = (
    r"建议(大家)?(去买|买|选|看看)",
    r"不如(买|选|去)",
    r"我(后来|最后)?(买|换)了",
    r"(换成|改用|入手)了",
    r"还是.{0,6}(牌子|品牌|家)的(好|香)",
    r"去看看.{0,10}(家|品牌|店)",
)

# 差评的问题维度。硬编码的好处：同一批评论多次分析，聚类结果稳定可比。
ISSUE_DIMENSIONS: dict[str, tuple[str, ...]] = {
    "做工与材质": ("做工", "材质", "质感", "塑料感", "缝隙", "毛刺", "掉漆", "开胶",
                   "变形", "薄", "廉价", "粗糙", "异味", "味道大", "甲醛"),
    "性能与功能": ("不制冷", "不制热", "吸力", "风量", "功率", "虚标", "达不到",
                   "效果差", "没效果", "效果一般", "性能", "速度慢", "卡顿", "死机",
                   "自动关机", "不工作", "失灵", "故障", "滴水", "漏水", "排水",
                   "不排水", "接水盘", "结冰", "不启动"),
    "噪音与震动": ("噪音", "声音大", "很响", "异响", "共振", "震动", "嗡嗡", "分贝"),
    "耗材与寿命": ("耗材", "滤芯", "寿命", "用不久", "几个月就", "坏了", "不耐用",
                   "老化", "电池", "续航", "掉电", "充电"),
    "物流与包装": ("物流", "快递", "包装", "破损", "压坏", "磕碰", "漏发", "少发",
                   "发错", "延迟", "到货慢"),
    "售后与客服": ("售后", "客服", "退货", "退款", "维修", "保修", "不处理",
                   "推诿", "态度差", "投诉", "维权", "报修", "上门", "换机",
                   "不给换", "拖延"),
    "描述不符": ("描述不符", "与描述", "图文不符", "货不对板", "虚假宣传", "夸大",
                 "和图片不一样", "色差", "尺寸不对", "缩水", "假货", "翻新", "二手"),
    "安装与使用": ("安装", "不会用", "说明书", "上手", "操作复杂", "难用", "麻烦",
                   "不方便", "装不上", "配件少"),
    "价格与降价": ("降价", "便宜了", "买贵", "价保", "优惠", "活动价", "掉价"),
}

# 具体细节：数字 + 单位 / 型号。真实用户几乎一定会带。
CONCRETE_PATTERN = re.compile(
    r"\d+(\.\d+)?\s*(ml|mL|L|升|cm|厘米|mm|毫米|kg|公斤|g|克|度|℃|瓦|W|w|"
    r"小时|分钟|天|周|个月|年|元|块|分贝|dB|档|层|平米|㎡|立方|m³|Hz|V|A|毫安|mAh)"
)
MODEL_PATTERN = re.compile(r"[A-Za-z]{1,6}[-]?\d{2,5}[A-Za-z0-9-]*")

GENERIC_AUTHOR = re.compile(
    r"^(jd_|tb_|user|用户|匿名|pdd_)?[a-zA-Z0-9_]{6,}$|^[a-zA-Z]{1,3}\d{5,}$|^用户\d+$"
)

# 情绪强度词，用于判断「极端情绪但零细节」
EXTREME_WORDS = ("垃圾", "骗子", "恶心", "无语", "千万别买", "史上最差", "气死",
                 "垃圾中的垃圾", "坑人", "黑心", "太差了", "烂透了")

POSITIVE_WORDS = ("好", "满意", "喜欢", "推荐", "不错", "棒", "赞", "值")


# ---------------------------------------------------------------- 基础工具

def char_ngrams(text: str, n: int = 3) -> frozenset[str]:
    t = re.sub(r"\s+", "", text)
    if len(t) < n:
        return frozenset([t]) if t else frozenset()
    return frozenset(t[i : i + n] for i in range(len(t) - n + 1))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def classify_issue(text: str) -> str:
    """把一条差评归到唯一一个问题维度（命中词最多者，平票取词典顺序）。"""
    scores = Counter()
    for dim, words in ISSUE_DIMENSIONS.items():
        for w in words:
            if w in text:
                scores[dim] += 1
    if not scores:
        return "其他"
    return scores.most_common(1)[0][0]


# ---------------------------------------------------------------- 主流程

def extract(reviews: list[Review], subject_brand: str = "") -> dict[str, Any]:
    """返回 {"per_review": {rid: {feature: {s, evidence}}}, "context": {...}}"""
    per: dict[str, dict[str, dict[str, Any]]] = {}
    grams = {r.review_id: char_ngrams(r.text) for r in reviews}

    # 作者出现频次（同商品下同一账号多次评价）
    author_count = Counter(r.author_name for r in reviews if r.author_name)

    # 时间聚集：按时间排序后滑动窗口，统计 10 分钟内出现的差评条数
    timeline = sorted(
        [(dt, r) for r in reviews if (dt := _parse_dt(r.created_at)) is not None],
        key=lambda x: x[0],
    )
    burst_ids: set[str] = set()
    window = 10 * 60  # 秒
    for i, (t0, r0) in enumerate(timeline):
        if not r0.is_negative:
            continue
        group = [r0]
        for t1, r1 in timeline[i + 1 :]:
            if (t1 - t0).total_seconds() > window:
                break
            if r1.is_negative:
                group.append(r1)
        if len(group) >= 3:
            burst_ids.update(g.review_id for g in group)

    for r in reviews:
        f: dict[str, dict[str, Any]] = {}
        text = r.text or ""
        full = text + (r.append_text or "")
        nchar = len(re.sub(r"\s+", "", text))

        # --- 1. 模板化：与其他评论的最大相似度
        best_sim, best_rid = 0.0, ""
        if nchar >= 12:
            for other in reviews:
                if other.review_id == r.review_id or len(other.text) < 12:
                    continue
                sim = jaccard(grams[r.review_id], grams[other.review_id])
                if sim > best_sim:
                    best_sim, best_rid = sim, other.review_id
        if best_sim >= 0.85:
            f["template"] = {"s": 0.95, "evidence": f"与 {best_rid} 相似度 {best_sim:.2f}"}
        elif best_sim >= 0.70:
            f["template"] = {"s": 0.60, "evidence": f"与 {best_rid} 相似度 {best_sim:.2f}"}
        elif best_sim >= 0.55:
            f["template"] = {"s": 0.30, "evidence": f"与 {best_rid} 相似度 {best_sim:.2f}"}

        # --- 2. 竞品提及 / 引导去别处买
        brands = [b for b in BRAND_LEXICON if b in full]
        rivals = [b for b in brands if subject_brand and b not in subject_brand]
        diversion = any(re.search(p, full) for p in DIVERSION_PATTERNS)
        if rivals:
            s = 0.85 if diversion else 0.55
            ev = f"提及竞品 {'、'.join(rivals[:3])}" + ("，并有引导购买句式" if diversion else "")
            f["competitor"] = {"s": s, "evidence": ev}
        elif diversion and r.is_negative:
            f["competitor"] = {"s": 0.60, "evidence": "含引导去别处购买的句式"}

        # --- 3. 时间聚集
        if r.review_id in burst_ids:
            f["burst"] = {"s": 0.70, "evidence": "10 分钟内出现 ≥3 条差评"}

        # --- 4. 评分与文本矛盾
        pos_hits = sum(1 for w in POSITIVE_WORDS if w in text)
        neg_hits = sum(1 for w in ("差", "烂", "坏", "失望", "垃圾", "退") if w in text)
        if r.rating is not None:
            if r.rating >= 4 and neg_hits >= 2 and pos_hits <= 1:
                f["mismatch"] = {"s": 0.55, "evidence": f"打 {r.rating} 星但文本为负面"}
            elif r.rating <= 2 and pos_hits >= 2 and neg_hits == 0:
                f["mismatch"] = {"s": 0.50, "evidence": f"打 {r.rating} 星但文本为正面"}

        # --- 5. 套话密度
        hits = [p for p in MARKETING_PHRASES if p in text]
        if nchar and hits:
            density = min(1.0, len(hits) / max(1, nchar / 12))
            if density >= 0.6 or len(hits) >= 3:
                f["boilerplate"] = {
                    "s": min(0.9, 0.3 + 0.2 * len(hits)),
                    "evidence": f"命中套话 {len(hits)} 处：{'、'.join(hits[:4])}",
                }

        # --- 6. 账号特征
        if r.author_name and GENERIC_AUTHOR.match(r.author_name):
            f["generic_author"] = {"s": 0.45, "evidence": f"昵称疑似批量生成：{r.author_name}"}
        if r.author_level is not None and r.author_level <= 1:
            f["low_level"] = {"s": 0.40, "evidence": f"账号等级 {r.author_level}"}
        if r.author_name and author_count[r.author_name] >= 2:
            f["dup_author"] = {
                "s": 0.50,
                "evidence": f"同一账号在本商品下出现 {author_count[r.author_name]} 次",
            }

        # --- 7. 极端情绪但零细节
        extreme = any(w in text for w in EXTREME_WORDS)
        concrete = bool(CONCRETE_PATTERN.search(full)) or bool(MODEL_PATTERN.search(full))
        if extreme and not concrete:
            f["extreme_no_detail"] = {"s": 0.55, "evidence": "情绪极端但无任何具体参数/型号"}
        if r.is_negative and nchar < 6:
            f["ultra_short"] = {"s": 0.35, "evidence": f"差评仅 {nchar} 字"}

        # --- 8. 真实感信号（减分项）
        concrete_hits = len(CONCRETE_PATTERN.findall(full)) + len(MODEL_PATTERN.findall(full))
        real = 0.0
        ev_real: list[str] = []
        if concrete_hits:
            real += min(0.30, 0.10 * concrete_hits)
            ev_real.append(f"含 {concrete_hits} 处具体参数/型号")
        if r.has_image:
            real += 0.12
            ev_real.append("带图")
        if r.has_append:
            real += 0.12
            ev_real.append("有追评")
        if r.useful_votes >= 5:
            real += 0.10
            ev_real.append(f"{r.useful_votes} 人觉得有用")
        if nchar >= 80 and concrete_hits:
            real += 0.08
            ev_real.append("长文且有细节")
        if real:
            f["real_signal"] = {"s": min(0.50, real), "evidence": "；".join(ev_real)}

        per[r.review_id] = f

    context = {
        "total": len(reviews),
        "negative": sum(1 for r in reviews if r.is_negative),
        "burst_group_size": len(burst_ids),
        "avg_length": round(sum(len(r.text) for r in reviews) / max(1, len(reviews)), 1),
        "image_ratio": round(sum(1 for r in reviews if r.has_image) / max(1, len(reviews)), 3),
    }
    return {"per_review": per, "context": context}
