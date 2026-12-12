# 来源矩阵与开源项目实测

## 一、结论先行

| 需求 | 有没有现成方案 | 结论 |
|---|---|---|
| 京东商品评论 | ❌ 没有可用开源方案 | 必须自建 CDP 档，或让用户导出 |
| 淘宝商品评论 | ⚠️ 只有付费第三方 | 开源基本靠登录态，维护成本高 |
| 拼多多商品评论 | ✅ 有 | `pddcli`，MIT，agent-ready |
| 小红书/抖音/B站/B站评论 | ✅ 有 | MediaCrawler（非商用许可） |
| 商品价格/规格/店铺 | ✅ 有 | `cn-scraper-mcp`（MIT），**但不含评论** |
| 真实销量 | ❌ 三家都不公开 | 只能给代理指标 |

## 二、实测记录（2026-12，本机）

| 探测对象 | 结果 | 含义 |
|---|---|---|
| `club.jd.com/comment/productPageComments.action` | **HTTP 444 The Request Forbidden** | 老接口彻底封死。GitHub 上绝大多数教程都是这一版，照抄必挂 |
| `api.m.jd.com` + `functionId=pc_club_productPageComments` | **HTTP 403** | 需 `h5st` 动态签名 + 登录态 |
| `rate.taobao.com` | 200（页面在，数据需登录态 + MTOP 签名） | 可作 browser 档目标 |

> 这两条实测是本文档最重要的部分：**它证明"用 requests 直连抓京东评论"这条路今天已经不通了**。任何仍这样写的方案，都是在制造"看起来能跑"的假象。

## 三、可用项目清单

### 1. pddcli（推荐，拼多多）—— 已本机实测通过至登录门
- 包名：`@petercjl/pddcli`，npm，MIT，v0.4.x（2026-09）
- 能力：`reviews export`（评论导出）、`groups count`（拼单人数，销量代理）
- 原理：CDP 连接受登录态的 Chrome，等页面 `window.rawData` 结构化态，滚动触发真实分页后重放请求
- 优点：**只读、不导出 cookie、不代替你登录**；命令即接口，天然适配 agent
- 限制：需 Node ≥ 20、本机 Chrome；每次调用之间有 2–3 秒随机间隔

```bash
# 安装（npmmirror 没有这个包，必须走官方源）
npm i -g @petercjl/pddcli --registry=https://registry.npmjs.org

pddcli doctor --json
pddcli session ensure --json --login-timeout-ms 12000   # 必须先跑，否则 fetch 会阻塞 300s
pddcli reviews fetch --goods-id <id> --calls 5 --out ./pdd.json --json
```

**本机实测（Linux 云主机）**：
- 缺 `ecommerce-browser` 启动器 → `spawn ENOENT`；手动拉起 `chromium --remote-debugging-port=9223` 后 `doctor` 即转 `ok`
- 无人工登录 → `session ensure` 在 14.7s 返回 `AUTH_REQUIRED`，这是**可恢复状态**，不是失败
- `reviews fetch` 未登录会阻塞 **300 秒**，且无 `login-timeout` 参数

详见 `07-browser-tier.md`。

### 2. cn-scraper-mcp（商品目录，淘宝/京东）
- 包名：`cn-scraper-mcp`，PyPI，MIT，0.5.0（2026-07）
- 能力：`taobao_search`、`taobao_product`、`jd_search`、`jd_product`、`pdd_search`、`pdd_product_detail`
- 原理：淘宝走 `curl_cffi` + MTOP 签名（无需浏览器）；京东走 Chrome CDP 登录态
- **关键边界：没有任何评论工具。** 把它当评论源会静默返回空，污染结论。
- 用于：S2 候选收敛阶段的型号/价格/规格/店铺

### 3. MediaCrawler（内容社区口碑）
- 仓库：`NanmiCoder/MediaCrawler`，约 67k star
- 覆盖：小红书、抖音、快手、B站、微博、贴吧、知乎
- 能力：关键词搜索、指定 ID、二级评论、登录态缓存、代理池、CSV/JSON/SQLite/MySQL
- 原理：Playwright 驱动真实浏览器，执行 JS 取签名参数，不逆向
- **许可证：Non-Commercial Learning License 1.1** —— 商用需作者书面授权，且明确禁止大规模抓取
- 用于：S2 的参数口碑、S4 的定性补充

### 4. mcp-cn-commerce（商家后台，仅自店）
- 覆盖京东/淘宝/拼多多/抖店等，走官方开放平台
- 只能读**授权给你自己店铺**的评价，看不到别人家商品
- 用于：品牌方自检，不适用于消费者选购

## 四、自建 CDP 档的可行路径（京东/淘宝）

既然没有现成方案，自建要守住三条：

1. **绝不逆向 `h5st`。** 它是 SHA256 + 环境指纹 + 平台下发动态密钥，时间窗 ±300ms，且持续对抗更新。逆向的维护成本远高于收益。
2. **由真实浏览器生成请求。** 用 Playwright/CDP 保持登录上下文，直接在页面上下文里发请求或读响应，让签名由页面自己算。
3. **限速与随机化。** 单商品评论采集间隔 ≥ 15 秒，单 IP 单小时 ≤ 60 次。这是平台容忍区间，超过就是自找封号。

伪代码：

```python
# 思路示意，不是可直接运行的代码
context = browser.new_context(storage_state="jd_state.json")
page = context.new_page()
page.goto(f"https://item.jd.com/{sku}.html")
# 在页面上下文内发请求，签名由页面 JS 生成
data = page.evaluate("""async (sku) => {
  const r = await fetch(`/comment/productPageComments.action?productId=${sku}&score=1&page=0`);
  return await r.json();
}""", sku)
```

## 五、来源选择决策树

```
要评论？
├─ 拼多多 → pddcli（先跑 doctor）
├─ 小红书/B站 → MediaCrawler / B站公开接口
├─ 京东/淘宝
│   ├─ 有登录态 → 自建 CDP（守三条铁律）
│   └─ 没有 → 请用户导出，或降 public 做定性
└─ 只要价格/型号 → cn-scraper-mcp
```

## 六、合规底线（写进报告也要守）

- 仅采集公开可见内容，不碰私信、订单、支付
- 不绕过验证码、不破解签名算法
- 不导出、不存储他人 cookie 与账号凭据
- 采集频率控制在平台容忍区间
- MediaCrawler 商用前必须取得作者授权
- 评论原文引用只做摘要，不整段复制他人内容
