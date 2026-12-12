# 适配器：如何接一个新的数据源

## 一、为什么要有这一层

不同宿主的工具生态不一样：豆包工作有 `video_search`，workbuddy 可能只有 shell，
别的 agent 可能挂了 MCP。如果 Skill 里硬写"调用某个工具"，换一个宿主就废了。

所以这里把"取数据"抽象成一个接口，谁来都实现同一个形状。

## 二、接口契约

```python
class Adapter:
    name: str                  # 适配器名，进日志
    platform: str              # jd / taobao / pdd / xhs / bili
    tier: str                  # api / browser / public / manual
    supports_reviews: bool     # 必须显式声明能不能给评论
    supports_catalog: bool     # 能不能给商品目录

    def probe(self) -> tuple[bool, str]        # 能不能用，原因
    def fetch(self, **kwargs) -> AdapterResult # 取数
```

`AdapterResult` 必须带 `tier`：上层靠它决定结论强度。**不声明档位的适配器一律按 unknown 处理，质量为 0.4。**

## 三、已经实现的四个

| 适配器 | 平台 | 档位 | 干什么 |
|---|---|---|---|
| `LocalJSONAdapter` | 任意 | manual | 读本地评论文件，所有自动档失败后的终点 |
| `PddCliAdapter` | 拼多多 | browser | 调 `pddcli` 导出评论 |
| `CnScraperCatalogAdapter` | 京东/淘宝 | browser | 只取商品目录，`supports_reviews=False` |
| `registry` | — | — | 降级链 + 日志 |

## 四、接一个新源的四步

### 第 1 步：写适配器

```python
from .base import Adapter, AdapterResult

class MyAdapter(Adapter):
    name = "my_source"
    platform = "jd"
    tier = "browser"
    supports_reviews = True

    def probe(self):
        import shutil
        if not shutil.which("my-tool"):
            return False, "未安装 my-tool"
        return True, "ok"

    def fetch(self, **kw):
        rows = ...  # 统一成 list[dict]，字段名随意，交给 normalize
        return AdapterResult(ok=True, tier=self.tier, rows=rows, source=self.name)
```

### 第 2 步：注册到链上

```python
# registry.py
REVIEW_CHAIN["jd"] = [lambda **kw: MyAdapter()]
```

顺序即优先级。**新源如果只能拿目录，记得 `supports_reviews = False`**，否则会静默返回空并把结论带偏。

### 第 3 步：补字段映射（如果字段名不常见）

`normalize.py` 的 `FIELD_MAP` 加一张表即可，不用改逻辑：

```python
"jd": {
    "text": ("content", "commentData", "my_text_field"),
    ...
}
```

### 第 4 步：跑测试

```bash
python3 scripts/run.py doctor          # 确认 probe 为 True
python3 -m apa.cli analyze --input ... --platform jd
python3 tests/run_tests.py
```

## 五、宿主能力映射表

不同宿主拿到同一份 Skill，按这张表折算：

| Skill 需要 | 豆包工作 | workbuddy / 通用 agent | 无此能力时 |
|---|---|---|---|
| 评论抓取 | `pddcli` / 自建 CDP | shell + playwright | 请用户导出文件 |
| 内容口碑 | `video_search`、`general_search` | 通用 web 搜索 | 跳过 S2 口碑补充 |
| 商品目录 | `ecom_search_products` 或 `cn-scraper-mcp` | `cn-scraper-mcp` | 让用户给链接 |
| 文件读写 | 本地 workspace | 本地 workspace | 直接把 JSON 贴进对话 |

关键：**能力缺失要降级，不要报错退出。** 每次降级写进 `data_quality`。

## 六、三条禁止

1. **禁止在 `probe()` 里发业务请求。** 探测必须零副作用、零账号消耗。
2. **禁止把"有 Chrome"当成"有登录态"。** 二者是两件事，见 `capability.py` 的 hard/state 区分。
3. **禁止适配器内部偷偷重试到被封。** 重试交给 registry，限速写在适配器里。
