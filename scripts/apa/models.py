"""数据模型：跨平台评论的统一表示。

设计原则：所有平台差异在 normalize 层吃掉，下游只认 Review。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional


# 数据可信档位，由采集适配器标注，贯穿到最终报告
TIER_WEIGHT = {
    "api": 1.00,       # 官方/第三方结构化接口
    "browser": 0.90,   # 登录态浏览器抓取的真实页面数据
    "public": 0.60,    # 公开页/搜索结果，样本有偏
    "manual": 0.50,    # 人工粘贴，易选择性偏差
    "unknown": 0.40,
}


@dataclass
class Review:
    review_id: str
    platform: str                      # jd / taobao / pdd / xhs / bili / manual
    text: str = ""
    rating: Optional[float] = None     # 1-5，缺失为 None
    created_at: Optional[str] = None   # ISO8601 字符串
    author_name: str = ""
    author_level: Optional[int] = None
    has_image: bool = False
    has_append: bool = False
    append_text: str = ""
    useful_votes: int = 0
    sku_id: str = ""
    sku_spec: str = ""
    tier: str = "unknown"
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_negative(self) -> bool:
        """差评判定优先级：显式评分 > 文本情感保守兜底。"""
        if self.rating is not None:
            return self.rating <= 2.5
        return _looks_negative(self.text)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["is_negative"] = self.is_negative
        return d


_NEG_WORDS = (
    "差", "烂", "退货", "退了", "失望", "后悔", "垃圾", "坑", "故障", "坏",
    "漏水", "噪音", "异响", "掉漆", "开裂", "发霉", "异味", "卡顿", "死机",
    "不制冷", "不制热", "不工作", "虚标", "假货", "翻新", "二手", "漏发",
    "少发", "破损", "变形", "色差", "欺骗", "无语", "投诉", "维权", "别买",
    "不建议", "踩雷", "上当",
)


def _looks_negative(text: str) -> bool:
    if not text:
        return False
    hits = sum(1 for w in _NEG_WORDS if w in text)
    return hits >= 2


@dataclass
class ItemProfile:
    """商品主体信息，销量与口碑口径都挂在这里。"""
    sku_id: str
    platform: str
    title: str = ""
    price: Optional[float] = None
    shop: str = ""
    review_count_total: Optional[int] = None       # 累计评价数
    monthly_sales_display: Optional[str] = None    # 原样保留，如 "月销10万+"
    people_in_group: Optional[int] = None          # 拼多多拼单人数（销量代理）
    rank_text: Optional[str] = None                # 类目榜单原文
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
