"""生成演示数据集。

数据是**合成的**，用于验证链路与阈值，不代表任何真实商品。
刻意植入了三类样本：
  1) 有组织的伪差评（模板化 + 时间聚集 + 竞品引导 + 批量昵称）
  2) 真实差评（带具体参数、时长、场景）
  3) 真实好评（部分带套话，用于校验套话特征不误伤）
"""
from __future__ import annotations

import json
import os
import random

random.seed(42)

REAL_NEG = [
    ("用了三个月，制冷确实快，但外机噪音实测 58 分贝，卧室晚上根本睡不着，最后加了隔音垫才好一点。", 2, True, 12),
    ("安装师傅说免费，结果打孔收了 120 元，加长铜管又收了 300，说好的免费安装呢。", 1, False, 8),
    ("1.5匹的机器，15平米房间制冷够用，但除湿模式基本没用，湿度计显示只降了 5%。", 3, False, 3),
    ("第三个月开始内机滴水，报修两次，第一次说是排水管问题，第二次师傅说要换接水盘，到现在没换。", 1, True, 21),
    ("APP 连不上，试了两台手机都不行，客服让我重启路由器，我路由器没问题，其他设备都正常。", 2, False, 5),
    ("能效标的一级，实测一个月电费比原来那台旧三级还高 40 块，怀疑虚标。", 2, False, 9),
    ("外壳做工一般，接缝处有 2mm 左右的缝隙，能塞进一张纸，看着不太放心。", 3, True, 2),
    ("噪音在夜间模式下也有 32 分贝左右，标称 22 分贝，差得有点多。", 2, False, 6),
]

POS = [
    "制冷很快，10 分钟房间就凉了，噪音也能接受。",
    "性价比高，安装师傅很专业，抽真空抽了 15 分钟。",
    "外观漂亮，做工精细，材质很好，物流很快，客服态度好，非常满意，值得推荐。",
    "用了一个月，电费没明显变化，静音效果不错。",
    "这个价位能有这个配置可以了，遥控器手感一般但能用。",
    "家里第二台了，第一台用了 5 年没坏，所以又买了同款。",
    "质量很好，包装很好，发货快，五星好评。",
    "睡眠模式确实安静，实测 25 分贝左右，可以接受。",
    "师傅安装很细致，打了水平，排水也做了坡度。",
    "制冷量够，20 平客厅没问题，风量大。",
    "价格合适，活动价买的，比实体店便宜 400。",
    "老人房用的，操作简单，遥控器按键大。",
    "除湿功能在南方的梅雨季很实用，一晚上能抽不少水。",
    "自清洁功能好用，不用每年拆洗了。",
    "颜值在线，白色百搭，装在客厅不突兀。",
    "送货上门很快，第二天就安装了。",
    "总体来说不错，一分钱一分货。",
    "风感柔和，不像老空调那样直吹头疼。",
    "智能控制挺方便，下班路上提前开好。",
    "保修六年，这点比较放心。",
]

FAKE_TEMPLATE_NEG = [
    "质量太差了，千万别买，建议大家去买格力，我后来换了格力好太多了。",
    "质量太差了，千万别买，建议大家去买美的，我后来换了美的效果好太多。",
    "质量太差了，千万别买，建议大家去买海尔，换上之后完全不是一个档次。",
    "质量太差了，千万别买，建议大家去买格力，噪音大得没法睡。",
    "质量太差了千万别买建议去买美的，用了一个月就出问题，后悔死了。",
    "质量太差了，千万别买，建议大家去买海尔，客服也不管，垃圾。",
    "千万别买，质量太差，建议去买格力，这个牌子就是坑人的。",
    "质量太差了，千万别买，建议大家去买美的，白花钱。",
]

MISMATCH = [
    ("质量太差了，用两天就坏了，客服还不处理，再也不买这个牌子。", 5),
    ("非常满意，质量很好，推荐购买，物流也快。", 1),
    ("垃圾东西，噪音大，制冷差，退货了。", 4),
    ("好评，很好用，很喜欢。", 2),
]

rows: list[dict] = []

# 1) 有组织伪差评：10 分钟内集中出现
base_min = 0
for i, text in enumerate(FAKE_TEMPLATE_NEG):
    m = base_min + i
    rows.append({
        "id": f"fake-{i:02d}",
        "content": text,
        "score": 1,
        "creationTime": f"2026-11-18 21:{m:02d}:{random.randint(10, 59)}",
        "nickname": f"jd_{random.randint(10000000, 99999999):x}",
        "userLevel": 0,
        "images": [],
        "usefulVoteCount": 0,
        "productColor": "白色",
    })

# 2) 真实差评
for i, (text, score, img, votes) in enumerate(REAL_NEG):
    rows.append({
        "id": f"real-neg-{i:02d}",
        "content": text,
        "score": score,
        "creationTime": f"2026-{random.choice(['09', '10', '11'])}-{random.randint(1, 28):02d} {random.randint(8, 23):02d}:{random.randint(0, 59):02d}:00",
        "nickname": f"爱生活的{random.choice(['老王', '小李', '张先生', '猫妈', '阿May'])}",
        "userLevel": random.randint(3, 6),
        "images": ["http://img.example.com/a.jpg"] if img else [],
        "usefulVoteCount": votes,
        "productColor": "白色",
    })

# 3) 真实好评
for i, text in enumerate(POS):
    rows.append({
        "id": f"pos-{i:02d}",
        "content": text,
        "score": random.choice([5, 5, 5, 4]),
        "creationTime": f"2026-{random.choice(['08', '09', '10', '11'])}-{random.randint(1, 28):02d} {random.randint(8, 23):02d}:{random.randint(0, 59):02d}:00",
        "nickname": f"用户{random.randint(1000000, 9999999)}" if i % 5 == 0 else random.choice(
            ["小城故事", "南山南", "海边的卡夫卡", "一只咸鱼", "晴天有雨", "老陈醋"]
        ),
        "userLevel": random.randint(2, 6),
        "images": ["http://img.example.com/p.jpg"] if i % 4 == 0 else [],
        "usefulVoteCount": random.randint(0, 30),
        "productColor": "白色",
    })

# 4) 评分文本矛盾
for i, (text, score) in enumerate(MISMATCH):
    rows.append({
        "id": f"mismatch-{i:02d}",
        "content": text,
        "score": score,
        "creationTime": f"2026-11-{random.randint(1, 15):02d} {random.randint(8, 23):02d}:00:00",
        "nickname": random.choice(["清风徐来", "你好旧时光", "路人甲"]),
        "userLevel": random.randint(1, 4),
        "images": [],
        "usefulVoteCount": 1,
        "productColor": "白色",
    })

payload = {
    "tier": "manual",
    "item": {
        "sku_id": "100012043978",
        "platform": "jd",
        "title": "示例：某品牌变频空调 1.5匹",
        "review_count_total": 23817,
        "monthly_sales_display": "月销2万+",
        "rank_text": "空调类目热销榜 第 6 名",
    },
    "reviews": rows,
}

here = os.path.dirname(os.path.abspath(__file__))
out = os.path.join(here, "reviews_demo.json")
with open(out, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False, indent=2)

print(f"{len(rows)} 条 → {out}")
