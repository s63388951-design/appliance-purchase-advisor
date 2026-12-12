# 输出契约

## 一、JSON（给 agent 消费）

`analyze` 输出结构，字段固定，不得增删关键项：

```jsonc
{
  "meta": {
    "generated_at": "2026-12-12T05:00:00+00:00",
    "engine": "apa/1.0",
    "subject_brand": "美的"          // 从标题识别，用于排除竞品词误判
  },
  "item": {                          // 商品主体
    "sku_id": "100012043978",
    "platform": "jd",
    "title": "美的 KFR-35GW/N8XHC1",
    "review_count_total": 23817,
    "monthly_sales_display": "月销2万+",
    "rank_text": "空调类目热销榜 第 6 名"
  },
  "data_quality": {                  // 必须先读这一节
    "tier": "manual",
    "quality": 0.5,
    "degraded": true,
    "source": "local_json",
    "fetch_log": ["降级到本地文件", "本地文件载入 40 条"],
    "notes": ["仅前 5 页"]
  },
  "sample": {                        // 样本概况
    "total": 40, "negative": 16,
    "burst_group_size": 8,
    "avg_length": 26.4, "image_ratio": 0.175
  },
  "review_health": {
    "total": 40, "high": 8, "mid": 2, "low": 30,
    "suspicion_rate": 0.2,
    "negative_total": 16,
    "negative_high": 8,
    "negative_mid": 2,
    "negative_trustworthy": 6,
    "negative_trust_ratio": 0.375,
    "verdict": "差评中疑似伪评比例偏高，差评整体可信度低，需人工复核"
  },
  "issues": [                        // 已剔除伪评与评分矛盾
    {"issue": "噪音与震动", "count": 2, "share": 0.33, "severity": "中",
     "sample": "外机噪音实测 58 分贝…", "sample_id": "real-neg-00", "sample_has_image": true}
  ],
  "data_anomalies": [                // 评分与文本矛盾，单列不混入排行
    {"review_id": "mismatch-01", "rating": 1.0, "text": "非常满意…", "note": "打 1.0 星但文本为正面"}
  ],
  "suspicious_clusters": [
    {"signal": "competitor", "size": 8, "review_ids": ["fake-00", "..."],
     "sample": "质量太差了…", "reading": "8 条评论共享该信号：多条差评提及竞品并引导转移"}
  ],
  "suspicious_samples": [
    {"review_id": "fake-00", "suspicion": 83.8, "band_label": "高度可疑",
     "text": "...", "rating": 1.0, "created_at": "...", "author": "jd_8f3a2b1c",
     "evidence": ["含引导去别处购买的句式", "10 分钟内出现 ≥3 条差评"]}
  ],
  "trustworthy_negative_samples": [ /* 带细节的真实差评，用于转述 */ ],
  "sales_proxy": {
    "signals": [{"name": "累计评价数", "value": 23817, "caliber": "...", "confidence": 0.7}],
    "confidence": 0.7,
    "notes": ["以上均为代理指标，平台不公开真实销量；禁止换算成具体成交额"]
  },
  "handoff_to_model": [              // 明确交给模型的待办
    {"id": "issue_narrative", "input": "issues + samples",
     "do": "把问题维度翻译成一句人话结论", "must_not": "不得新增 issues 里不存在的问题"}
  ]
}
```

## 二、消费规则

模型读这份 JSON 时：

1. **先读 `data_quality`。** `tier` 是 public/manual 时，后面所有比例都不能对外说。
2. **`review_health.verdict` 可直接引用**，它是硬代码算的。
3. **`issues` 只能转述，不能增补。** 想加问题，必须回到原始评论找证据。
4. **`suspicious_samples` 引用时要带 evidence。** 只给结论不给依据，等于没做尽调。
5. **`sales_proxy` 只能原样引用数值与口径。** 禁止再加工成 GMV。
6. **`handoff_to_model` 是待办清单，逐项做完。** 漏项视为输出不合格。

## 三、Markdown 报告（给人看）

固定七节，顺序不可变：

```
# 评论尽调报告：<商品名>

## 一、数据可信度（先看这一节）
   档位 / 样本量 / 是否降级 / 降级日志

## 二、差评可信度结论
   一句话结论 + 五宫格指标

## 三、真实差评在骂什么（已剔除高风险伪评与评分矛盾）
   问题维度表：维度 / 条数 / 占可信差评 / 严重度 / 代表原声
   + 数据异常小节（评分文本矛盾）

## 四、疑似有组织差评
   按信号列簇

## 五、可疑样本举证
   每条带分数与依据

## 六、销量代理指标
   表：指标 / 数值 / 口径 / 置信度 + 免责说明

## 七、留给模型的判断
   逐条列出待办
```

## 四、最终给用户的建议（S5）

在尽调报告之外，另出一段**决策建议**，四块：

1. **需求回顾**：一句话复述预算与核心偏好
2. **对比表**：候选机型的 价格 / 核心优势 / 主要槽点 / 适合谁
3. **最终推荐**：首选 + 备选 + 为什么
4. **避坑提醒**：购买动作层面的（别买低配版、注意安装费、认准渠道）

## 五、禁止的输出

| 禁止 | 原因 |
|---|---|
| "好评率 96%"（public 档） | 数据不支持 |
| "月销 2 万件，GMV 6000 万" | 编数 |
| "这是竞对刷的" | 越权归因 |
| "综合评分 8.7 分" | 自造指标，无口径 |
| 无链接的结论 | 不可追溯 |
| 只列优点不列缺点 | 软广特征 |
