# 11 · 首次安装与依赖自举

> 要求：**只装一次**，之后每次执行都走正常流程；真失败了才路由到安装提醒。

---

## 1. 为什么不能每次探测

宿主每轮都会新起一个进程。如果每次都：

```
import playwright → 失败 → pip install → 再 import
```

用户就会看到"怎么每次都在初始化"。

所以这里用的是**一次安装 + 一枚标记**。

---

## 2. 状态机

```
             ┌──────────────┐
   读标记 ──→ │ 三个键都一致？│ ──是──→ ready（< 50ms，不探测）
             └──────┬───────┘
                    否
                    ↓
             全量探测（import / which）
                    ↓
        ┌───────────┴───────────┐
      齐全                     缺纯 Python 包
        ↓                          ↓
   写标记 → ready           pip install --target ~/.apa/vendor
                                   ↓
                          成功 → 写标记 → ready
                          失败 → needs_action + install_card
```

三个键：`skill_version` / `python 主次版本` / `sys.prefix`。
任一变化（升级 Skill、换 Python、换机器）才重新探测。

---

## 3. 装到哪里

| 目标 | 位置 | 理由 |
|---|---|---|
| 纯 Python 包 | `~/.apa/vendor`（`pip --target`） | 不污染宿主环境，不需要 root |
| 失败回退 | `--user` | 某些环境 `--target` 不可写 |
| 系统二进制 | **不装** | chromium / node 需要 root，交给宿主 |

`APA_HOME` 可改状态目录；`APA_SKIP_INSTALL=1` 可全局关闭自动安装。

---

## 4. 失败时给什么

```json
{
  "type": "install_card",
  "title": "首次使用需要准备运行环境",
  "body": "只做一次。装好后以后每次直接开始，不会再问。",
  "reason": "pip 安装失败：No matching distribution found",
  "items": [{"name": "playwright", "why": "浏览器档", "size": "约 40MB", "kind": "python"}],
  "actions": [
    {"label": "重试自动安装", "op": "setup_auto"},
    {"label": "先跳过，用公开档", "op": "continue_degraded"}
  ]
}
```

宿主渲染成两个按钮。**禁止**把它变成"请复制以下命令到终端"。

---

## 5. 每次执行应该长什么样

```bash
# 第一次
python3 scripts/run.py setup          # 探测 + 安装 + 写标记
python3 scripts/run.py funnel --category 空调 --budget 2500-3500

# 之后每一次
python3 scripts/run.py funnel --category 空调 --budget 2500-3500
# 内部先 status(fast=True)，命中标记就直接进 L0，不打印任何安装相关内容
```

排查问题用：

```bash
python3 scripts/run.py setup --check   # 只读标记
python3 scripts/run.py setup --reset   # 删标记，下次重新探测
python3 scripts/run.py doctor          # 全量能力矩阵
```

---

## 6. 移植到别的宿主

只需满足三件事：

1. Python ≥ 3.9，能执行 `scripts/run.py`
2. 可写 `~/.apa`（或设置 `APA_HOME` 指向可写目录）
3. 允许 `pip install --target`（不允许也能跑，只是没有浏览器档）

不做这三件事也能用：引擎是纯 stdlib，缺浏览器档就降级到 public，
报告里会明确写"已降级，结论仅作方向参考"。
