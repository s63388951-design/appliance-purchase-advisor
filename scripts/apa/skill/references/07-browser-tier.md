# 浏览器档：三种落地形态与降级判定

> 这一档决定了 Skill 到底能拿到真评论，还是只能做定性。用户环境不同，形态必须不同。

## 一、先纠正一个常见误解

「用 Playwright 模拟真实用户点击」——**点击像人不是关键**。

真正决定能不能拿到数据的，是三件事：

1. **请求签名由页面自己生成**（京东 `h5st`、淘宝 MTOP）。你的脚本再像人，签名算错一样 403。
2. **请求节奏落在平台容忍区间**（单商品 ≥15 秒/次，单 IP ≤60 次/小时）。
3. **浏览器指纹与账号历史一致**（同一 profile、同一 UA、同一时区、住宅 IP）。

点击轨迹、随机停顿这些，是锦上添花；上面三条缺一条就直接失败。

**结论：不要自己发请求，要让页面自己发。** 脚本只负责导航、滚动、读取响应。

## 二、三种形态

### 形态 A：接管用户已登录的浏览器（首选）

用户本来就有登录态，我们只是"借用"。

```python
# 伪代码：连接用户已开的 Chrome（需 --remote-debugging-port=9222）
browser = playwright.chromium.connect_over_cdp("http://127.0.0.1:9222")
ctx = browser.contexts[0]          # 复用现有 profile、cookie、指纹
page = ctx.pages[0]
```

- 优点：指纹天然真实，登录态现成，风控命中率最低
- 要求：用户 Chrome 以调试端口启动；或使用专用 profile
- 适用：桌面端、用户自己的电脑

### 形态 B：持久化 Profile + 一次性人工登录（标准做法）

```python
ctx = playwright.chromium.launch_persistent_context(
    user_data_dir="~/.apa/jd_profile",
    headless=False,                # 首次登录必须可见
)
# 用户在窗口里扫码；之后每次复用这个 profile
```

- 优点：登录一次长期有效，指纹稳定
- 要求：**首次必须有人工介入**（扫码/输密码），这是绕不过的
- 适用：桌面端、常驻机器

### 形态 C：纯无头 + 自建凭证（不推荐）

无头浏览器 + 手动塞 cookie。

- 问题：缺 JS 环境指纹，`h5st` 大概率算不对；cookie 过期就被动
- 只在「用户明确提供了有效 cookie 且量很小」时使用，并标注为低可信

## 三、环境判定与降级（你问的核心）

| 环境 | 判定依据 | 走哪种形态 | 拿不到时怎么办 |
|---|---|---|---|
| 桌面 + 用户已登录浏览器 | 本地 9222/9223 端口可连 | A | — |
| 桌面 + 有显示器 | `DISPLAY` 非空 + 有 Chrome | B（引导登录一次） | 提示用户扫码，等他完成 |
| 移动端 App | 无本地浏览器 | 不可能走 A/B | 让用户从 App 内导出/截图，走 manual |
| 云沙箱（无登录态） | 无持久化 profile、无人工介入 | 只能到「登录门」 | **明确告知：需在真机完成登录后回传** |
| 云沙箱（有登录态注入） | 注入 profile + 住宅 IP | B | 数据中心 IP 会被风控，需住宅代理 |

### 关键判定代码（已实现在 `capability.py`）

```
hard 依赖：chrome / node / pddcli      → 可离线探测
state 依赖：登录态 / 住宅 IP / 凭据     → 无法离线探测，必须标「待登录」
```

**装了 Chrome ≠ 能抓。** 这条区分是整个降级逻辑的地基。

## 四、实测：拼多多在云沙箱里到底停在哪

本机（Linux 云主机，有 Xvfb 无人工）实测记录：

| 步骤 | 结果 |
|---|---|
| `npm i -g @petercjl/pddcli` | 成功（需指定官方 registry，npmmirror 没有） |
| `pddcli doctor` | `cdpReachable: false`，缺 `ecommerce-browser` 启动器 |
| 手动拉起 chromium `--remote-debugging-port=9223` | `doctor` 转为 `ok: true`，证明**可绕过启动器** |
| `pddcli session ensure --login-timeout-ms 12000` | **`AUTH_REQUIRED`**，等待 14.7s 后返回 |
| `pddcli reviews fetch`（未先 ensure） | **阻塞 300 秒**才返回，因为该子命令没有 login-timeout 参数 |

由此得到两条必须写进代码的结论：

1. **`reviews fetch` 前必须先跑 `session ensure --login-timeout-ms`**，否则一次失败要等 5 分钟。
2. **「未登录」不是「失败」**，是可恢复状态。必须用独立字段 `needs_login` 表达，
   否则上层会当成抓取错误，误触发降级到 public 档，用定性数据冒充统计结论。

## 五、限速与风控红线

| 平台 | 单商品间隔 | 单 IP 频次 | 备注 |
|---|---|---|---|
| 京东 | ≥15s | ≤60 次/小时 | 超了会 444/验证码 |
| 淘宝 | ≥10s | ≤80 次/小时 | MTOP 签名错误也会空返回 |
| 拼多多 | 2–3s（pddcli 内置） | 单会话首次搜索才放行 | 超了返回"系统繁忙" |

遇到验证码：**停下来，交给用户**。不要尝试识别或绕过——这是合规红线，也是稳定性的分水岭。

## 六、一句话总结

能拿到真评论的前提不是"技术够强"，而是**"这台机器上有一个真人登录过的浏览器"**。
没有这个前提，正确动作是降级 + 明说，而不是硬抓出一堆看起来像数据的东西。

## 七、双形态已实现，并做过机械验证

代码：`scripts/apa/browser.py`（选择器 + 会话）、`scripts/apa/adapters/browser_review.py`（JD/淘宝评论）。

### 自动选择逻辑

```
pick(platform)
 ├─ 遍历 CDP 端口（9222/9223）
 │    ├─ 端口活着 + /json/version 通 + UA 不含 HeadlessChrome → 形态 A（attach）
 │    └─ 若是无头浏览器 → 跳过（没有真实登录态，接管没意义）
 ├─ playwright + 系统 chromium 都在 → 形态 B（persistent）
 └─ 否则 → unavailable（明确报缺什么，不硬试）
```

### 本机验证记录（2026-12）

| 验证项 | 结果 |
|---|---|
| 形态 A：connect_over_cdp 接管 9222 | ✅ 成功读 cookie、执行页面 JS |
| 形态 A：登录态判定 | ✅ 无 `pt_key`/`thor` 时返回 `logged_in: False` |
| 形态 B：launch_persistent_context | ✅ 系统 chromium 启动、profile 目录生成、页面 JS 可执行 |
| 形态 B 的坑 | playwright 自带 headless shell 缺失 → 自动回落到系统 chromium（`executable_path`） |
| 京东评论链路（未登录） | ✅ 0.67 秒返回 `needs_login`，不抓任何数据 |

### 一个反直觉的实证：B 站

用 curl 直接请求 B 站排行榜：`{"code": -352}`（风控校验失败）。
用浏览器上下文执行同样的 fetch：`{"code": 0, ...}`。

同一台机器、同一个接口、同一时刻。差别只有一个：**请求是从页面里发出去的**。

这就是「不要自己发请求」最直接的证据——它比任何指纹伪装技巧都有效。

同时也要如实说：B 站的评论分页走 `wbi` 接口（要 `w_rid` 签名），
即便在浏览器上下文里，直接 fetch 也拿不到完整分页；正确做法是监听页面自己滚动时发出的请求。
这条尚未在真实数据上跑通，属于已知未完成项。
