# appliance-purchase-advisor · 电器选购顾问引擎

> 多信源漏斗把候选池做大，评论尽调把差评真伪判清楚。
> 判分、去重、核验、聚类等确定性环节全部落在代码里，模型只负责"问一句用户、解释一句结论"。

[![python](https://img.shields.io/badge/python-%3E%3D3.9-blue.svg)]()
[![license](https://img.shields.io/badge/license-MIT-green.svg)]()
[![tests](https://img.shields.io/badge/tests-155%20passing-brightgreen.svg)]()

`appliance-purchase-advisor`（命令行 `apa`）是一个可被任意 Agent / Skill 调用的选购顾问引擎。
它把"凭印象挑 5 款"换成一条可复现的漏斗链路：**广撒网 → 硬筛 → 软排序 → 候选清单 → 用户选型 → 评论尽调 → 横向对比 → HTML 报告**，并在每个需要用户决策的节点通过宿主自带弹窗工具交互。

---

## 目录

- [能力概览](#能力概览)
- [架构与流程](#架构与流程)
- [安装](#安装)
- [快速开始](#快速开始)
- [命令一览](#命令一览)
- [目录结构](#目录结构)
- [测试与验收](#测试与验收)
- [交互契约](#交互契约)
- [信源档位与口径](#信源档位与口径)
- [开发与提交](#开发与提交)
- [文档与参考](#文档与参考)

---

## 能力概览

- **多信源漏斗**：值得买导购站、京东/淘宝/拼多多公开档、浏览器登录档、B站/小红书提及（仅折热度，不进候选）。
- **硬筛规则**：类目/配件/价格带硬约束；预算是硬约束，不静默放宽。
- **同款去重**：同标题/同 SKU 跨信源合并，留最低价并记录价差；型号二次匹配。
- **可解释打分**：销量 40 / 累计评价 20 / 参数命中 20 / 站外热度 20；分项可拆，缺维度按可用权重归一并标注覆盖度。
- **评论真伪尽调**：账号 / 文本 / 行为 / 商品四组信号，可疑度打分；同信号 ≥3 条识别成簇；高可疑 ≠ 竞对刷单，只给可能性排序。
- **链接核验**：平台域名 + 商品 id 比对；频控/登录页标 `unverifiable`，不算通过；来源文只标"参考来源原文"；错配隐藏外链、给"复制名称"。
- **品类基线**：19 个家电品类的核心参数、追问问题、问题维度；未收录品类从候选池标题归纳参数，凑不够就认怂，不靠模型现编。
- **单文件 HTML 报告**：样式内联、无 CDN、移动端响应式；推荐指数、推荐理由带数字、分项得分、两条强制声明齐全。

## 架构与流程

```
用户提出需求
  ├─ S0 doctor        能力探测：api / browser / public / manual 档位
  ├─ S1 需求澄清      弹窗问预算 + 场景（问题来自品类基线 ask）
  ├─ L1 广撒网        跨信源收集候选，去重合并
  ├─ L2 硬筛         类目 / 配件 / 价格带过滤
  ├─ L3 软排序        销量代理 + 评价数 + 参数命中 + 热度
  ├─ L4 候选清单      出 5–6 款
  ├─ P1 用户选型      弹窗多选 2–3 款（不替用户定款）
  ├─ D1 评论采集      适配器链降级；未登录先弹窗确认，同意后才扫码
  ├─ D2 尽调         可疑度 / 簇 / 可信差评问题排行 / 销量代理
  ├─ D3 横向对比      参数 × 真实差评
  └─ S6 输出报告      HTML 自包含报告 + 结构化 JSON
```

**确定性环节（硬代码）**：品类/预算解析、检索词组合、去重合并、硬筛、销量文案解析、打分归一、字段归一化、相似度、时间聚集、可疑度打分、问题归类、链接核验。
**判断环节（模型）**：差评性质归因（只排序不点名）、卖点/痛点成句、适配性判断、预算与场景追问理解。

## 安装

引擎纯 Python 标准库即可跑；浏览器档需 `playwright`，网页档需 `requests`。

### 方式一：源码运行（推荐开发）

```bash
git clone https://github.com/s63388951-design/appliance-purchase-advisor.git
cd appliance-purchase-advisor

# 可选依赖
pip install -e ".[browser,http]"
# 或仅最小依赖
pip install -e .
```

### 方式二：npm 包（装完即得 `apa` 命令，并自动铺技能）

```bash
npm install appliance-purchase-advisor
```

### 方式三：Python 包

```bash
pip install appliance-purchase-advisor
```

首次运行前做环境自检：

```bash
python3 scripts/run.py doctor      # 或 apa setup --check
```

## 快速开始

```bash
# 1. 环境自检：看各平台可用档位
python3 scripts/run.py doctor

# 2. 跑漏斗：品类 + 预算，产出候选 JSON
python3 scripts/run.py funnel --category 洗地机 --budget 500-3500 --out ./out

# 3. 逐款尽调（可选；也可在 compare 里批量跑）
python3 scripts/run.py analyze --platform jd --title "完整商品标题" --out ./out

# 4. 对候选批量尽调并出横向对比
python3 scripts/run.py compare --funnel ./out/funnel-洗地机.json --picks 1,3,5 --out ./out

# 5. 生成自包含 HTML 报告
python3 scripts/run.py html --funnel ./out/funnel-洗地机.json --offline --out ./out/report.html
```

样例数据可一键演示（不触网）：

```bash
python3 scripts/run.py funnel --demo --category 空调 --budget 2500-3500 --out ./out
```

## 命令一览

| 命令 | 作用 |
|---|---|
| `doctor` / `setup --check` | 能力探测与环境自检，列出各平台可用档位与质量系数 |
| `funnel` | 需求解析 → 多信源漏斗 → 候选清单 JSON；`--demo` 用样例数据 |
| `analyze` | 单款评论尽调：可疑度、成簇、问题排行、销量代理 |
| `compare` | 对选中款批量尽调，出横向对比表 |
| `html` | 把漏斗/对比结果渲染成单文件 HTML；`--offline` 不产出可点外链 |
| `verify` | 候选链接结构核验：域名 + id 比对 |
| `eval labels` | 生成人工标注表（差评 70% + 好评 30%） |
| `eval score` | 按人工标注评估真伪判定一致率 |
| `install-skill` | 把技能铺到宿主技能目录 |

> 完整参数与退出码见 [`SKILL.md`](SKILL.md) 与 [`references/`](references/)。

## 目录结构

```
appliance-purchase-advisor/
├── SKILL.md                  # Skill 主契约（Agent 侧读取）
├── capability.yaml           # 能力声明
├── README.md                 # 本文件
├── package.json              # npm 包元数据 + bin 入口
├── pyproject.toml            # Python 打包元数据
├── bin/                      # apa 命令入口与 postinstall
├── data/                     # 品类基线、漏斗配置（发布源）
├── scripts/
│   ├── run.py                # CLI 启动器
│   ├── fixtures/             # 演示样例数据
│   └── apa/                  # 引擎实现
│       ├── funnel.py         # 漏斗：解析/收集/硬筛/去重/打分
│       ├── scoring.py        # 归一与权重
│       ├── features.py       # 评论特征与信号抽取（确定性词典）
│       ├── normalize.py      # 字段归一化
│       ├── report.py         # 尽调聚合
│       ├── aggregate.py      # 问题排行 / 伪评簇 / 销量代理
│       ├── taxonomy.py       # 品类基线 + 未知品类参数归纳
│       ├── veriflink.py       # 链接核验
│       ├── htmlreport.py     # HTML 渲染
│       ├── compare.py        # 横向对比编排
│       ├── login.py          # 登录态 + 扫码前置询问
│       ├── cli.py            # 命令行入口
│       ├── adapters/         # 平台适配器链（api/browser/public/local）
│       └── skill/            # 打包用的技能副本（与 data/scripts/fixtures 保持同步）
├── references/               # 十一份设计与验收文档
├── examples/                 # 演示产物样例
└── tests/                    # 回归测试（stdlib unittest）
```

> 注意：`data/`、`scripts/fixtures/`、`SKILL.md` 各有一份打包副本在 `scripts/apa/skill/`、`scripts/apa/data/`、`scripts/apa/fixtures/`，改源文件后必须同步副本，测试里有一致性守门。

## 测试与验收

### 回归测试

```bash
python3 tests/run_tests.py
```

覆盖：漏斗档位规模、副本一致性、打分权重与公式、预算硬约束、未知品类动态基线、同款去重、mention 不进候选、链接核验、报告可解释性、尽调档位与簇、CLI 端到端、扫码前置确认、文档-实现一致性。

### 真伪判定验收（人工标注）

```bash
# 1. 生成标注表
python3 scripts/run.py eval labels --input reviews.json --n 100 --out labels.csv

# 2. 人工填 label：1 = 伪评，0 = 真实（建议两人独立标注，先算一致率）

# 3. 跑评估
python3 scripts/run.py eval score --input labels.csv
```

## 交互契约

用户不敲命令、不改配置、不导数据。仅三个允许的交互点，优先走宿主自带弹窗工具（`interaction.ask`）：

| 交互点 | 形态 | 规则 |
|---|---|---|
| `budget_pick` | 单选弹窗 | 缺预算/场景时询问，选项取自品类基线 `ask` |
| `pick_shortlist` | 多选弹窗 | L4 之后必做，选 2–3 款 |
| `login_consent` | 单选弹窗 | 未登录先问"是否采集该平台评论"，讲清风控/有效期/不反复弹；**用户同意后**才出扫码，禁止直接弹码 |

其余信源调度、去重、筛除、打分、报告落盘对用户不可见。

## 信源档位与口径

| 档位 | 能否下统计结论 |
|---|---|
| `api` / `browser`，样本 ≥100 | 可以，并标注档位 |
| `api` / `browser`，样本 30–99 | 谨慎，标注"样本有限" |
| `api` / `browser`，样本 <30 | 不可以，只说方向 |
| `public` | 不可以，任何比例都不行 |
| `manual` | 不可以，须声明"用户提供的样本可能有偏" |

- 销量一律是代理指标（评价数 / 月销展示值 / 拼单人数 / 榜单名次），平台不公开真实销量，**禁止换算成成交额**。
- 高可疑差评只代表"有刷评迹象"，不等于竞对刷单；结论给可能性排序，不点名。

## 开发与提交

### 环境

```bash
python3 --version    # >= 3.9
node --version       # >= 16（仅 npm 入口需要）
```

### 本地流程

```bash
# 跑全量回归
python3 tests/run_tests.py

# 出包前先清杂物
find . -name "__pycache__" -type d -exec rm -rf {} +
find . -name "*.pyc" -delete
rm -rf scripts/*.egg-info

# 打包
npm pack          # 产出 .tgz
```

### Git 提交约定

- 主干 `main`；功能改动先开分支，再合回主干。
- 提交信息用 Conventional Commits：`feat:` / `fix:` / `test:` / `docs:` / `refactor:` / `chore:`。
- **改源文件后必须同步副本**：`SKILL.md`、`data/*`、`scripts/fixtures/*` 同步到 `scripts/apa/skill/`、`scripts/apa/data/`、`scripts/apa/fixtures/`，再跑回归。
- 新增需求先补测试（TDD），测试能复现问题再改实现。

```bash
git status
git add -A
git commit -m "feat: 描述本次变更"
git push origin main
```

## 文档与参考

- [`SKILL.md`](SKILL.md) — Skill 主契约、命令、输出格式与分工
- [`references/01-pipeline.md`](references/01-pipeline.md) — 全链路流程与判定树
- [`references/02-sourcing.md`](references/02-sourcing.md) — 信源与适配器
- [`references/03-review-forensics.md`](references/03-review-forensics.md) — 评论真伪尽调
- [`references/04-metrics.md`](references/04-metrics.md) — 指标口径
- [`references/05-adapters.md`](references/05-adapters.md) — 适配器实现
- [`references/06-output-contract.md`](references/06-output-contract.md) — 输出契约
- [`references/07-browser-tier.md`](references/07-browser-tier.md) — 浏览器档
- [`references/08-acceptance.md`](references/08-acceptance.md) — 验收方法
- [`references/09-funnel.md`](references/09-funnel.md) — 漏斗细节
- [`references/10-transparency.md`](references/10-transparency.md) — 透明度与声明
- [`references/11-bootstrap.md`](references/11-bootstrap.md) — 引导启动

## License

[MIT](LICENSE)
