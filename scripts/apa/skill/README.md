# appliance-purchase-advisor

电器选购顾问的可执行引擎：**多信源漏斗**把候选池做大，**评论尽调**把差评真伪判清楚。

## 安装

```bash
pip install appliance-purchase-advisor        # 只要引擎（apa 命令）
apa install-skill --target ~/.doubao/agent_mode/workspace/.user_skills/appliance-purchase-advisor
```

## 三个命令

```bash
apa setup --check      # 环境自检（只第一次装依赖）
apa funnel --category 洗地机 --budget 500-3500 --out ./out
apa analyze --platform jd --title "完整商品标题" --out ./out
```

引擎纯 stdlib，可选 playwright（浏览器档）/ requests（网页档）。判分与漏斗逻辑全在代码里，模型只做"问一句、解释一句"。
