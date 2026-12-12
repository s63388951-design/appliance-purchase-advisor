"""拼多多适配器：包装社区现成的 pddcli（MIT）。

为什么直接包而不自己写：拼多多的移动端评论页把首页数据塞在
window.rawData 里，后续分页要靠真实滚动触发，自己实现等于重写一遍
翻页时序。pddcli 已经把这套时序和多 agent 的 CLI 接口做完了。

实测得到的两个关键约束（2026-12，本机验证）：
  1. 它依赖一个叫 `ecommerce-browser` 的启动器。缺失时 `session ensure`
     会报 BROWSER_UNAVAILABLE / spawn ENOENT，此时可自建 CDP 端点绕过。
  2. `reviews fetch` **没有** login-timeout 参数，未登录会阻塞 300 秒。
     所以必须先跑 `session ensure --login-timeout-ms` 快速失败，
     把「等登录」和「抓取失败」区分开——前者是可恢复状态，不该当错误吞掉。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from typing import Any

from .base import Adapter, AdapterResult


def _run(cmd: list[str], timeout: int) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except OSError as exc:
        return -1, "", str(exc)


def _payload(stdout: str) -> dict[str, Any]:
    """pddcli 会在 JSON 前后打印提示行，取第一个平衡的 JSON 对象。"""
    start = stdout.find("{")
    if start < 0:
        return {}
    depth = 0
    for i in range(start, len(stdout)):
        if stdout[i] == "{":
            depth += 1
        elif stdout[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(stdout[start : i + 1])
                except json.JSONDecodeError:
                    return {}
    return {}


class PddCliAdapter(Adapter):
    name = "pddcli"
    platform = "pdd"
    tier = "browser"
    supports_catalog = True  # groups count 可作销量代理

    def __init__(self, binary: str = "pddcli", timeout: int = 180,
                 login_wait_ms: int = 12000, cdp_url: str = "") -> None:
        self.binary = binary
        self.timeout = timeout
        self.login_wait_ms = login_wait_ms
        self.cdp_url = cdp_url or os.environ.get("PDDCLI_CDP_URL", "")

    def probe(self) -> tuple[bool, str]:
        path = shutil.which(self.binary)
        if not path:
            return False, "未安装 pddcli（npm i -g @petercjl/pddcli --registry=https://registry.npmjs.org）"
        return True, path

    # -- 预检：把「未登录」变成 12 秒的快速失败，而不是 300 秒阻塞 --------
    def ensure_session(self) -> tuple[bool, str, bool]:
        ok, reason = self.probe()
        if not ok:
            return False, reason, False

        cmd = [self.binary, "session", "ensure", "--json",
               "--login-timeout-ms", str(self.login_wait_ms)]
        if self.cdp_url:
            cmd += ["--cdp-url", self.cdp_url]
        _, out, err = _run(cmd, timeout=max(30, self.login_wait_ms // 1000 + 25))

        data = _payload(out) or _payload(err)   # pddcli 把 JSON 写到 stderr
        if data.get("ok"):
            return True, "会话就绪", False

        code = (data.get("error") or {}).get("code", "")
        if code == "AUTH_REQUIRED":
            return False, "需在浏览器完成拼多多扫码登录", True
        if code == "BROWSER_UNAVAILABLE":
            return False, "电商浏览器不可用（缺 ecommerce-browser，且无可用 CDP 端点）", False
        return False, (data.get("error") or {}).get("message") or err[:200] or "session ensure 失败", False

    def fetch(self, goods_id: str = "", calls: int = 5, **kwargs: Any) -> AdapterResult:
        ready, reason, needs_login = self.ensure_session()
        if not ready:
            return AdapterResult(
                ok=False, tier=self.tier, error=reason,
                needs_login=needs_login, source=self.name,
                notes=["登录后可自动继续，无需改配置"] if needs_login else [],
            )
        if not goods_id:
            return AdapterResult(ok=False, tier=self.tier, error="缺少 goods_id", source=self.name)

        out_path = os.path.join(tempfile.mkdtemp(prefix="pdd_"), "reviews.json")
        cmd = [self.binary, "reviews", "fetch",
               "--goods-id", str(goods_id),
               "--calls", str(max(3, min(20, calls))),
               "--out", out_path, "--json"]
        if self.cdp_url:
            cmd += ["--cdp-url", self.cdp_url]

        code, out, err = _run(cmd, timeout=self.timeout)
        data = _payload(out) or _payload(err)
        if code != 0 or not data.get("ok", True):
            e = data.get("error") or {}
            return AdapterResult(
                ok=False, tier=self.tier,
                error=e.get("message") or err[:200] or "reviews fetch 失败",
                needs_login=e.get("code") == "AUTH_REQUIRED",
                source=self.name,
            )
        if not os.path.exists(out_path):
            return AdapterResult(ok=False, tier=self.tier, error="未生成输出文件", source=self.name)

        with open(out_path, encoding="utf-8") as fh:
            payload = json.load(fh)
        rows = payload.get("reviews") or payload.get("items") or []
        return AdapterResult(
            ok=True, tier=self.tier, rows=rows, source=self.name,
            notes=[f"pddcli 抓取 {len(rows)} 条", "档位：登录态浏览器"],
        )

    def groups_count(self, goods_id: str) -> AdapterResult:
        """拼单人数：销量代理指标，非真实销量。"""
        ready, reason, needs_login = self.ensure_session()
        if not ready:
            return AdapterResult(ok=False, tier=self.tier, error=reason, needs_login=needs_login,
                                 source=self.name)
        cmd = [self.binary, "groups", "count", "--goods-id", str(goods_id), "--json"]
        if self.cdp_url:
            cmd += ["--cdp-url", self.cdp_url]
        _, out, err = _run(cmd, timeout=90)
        data = _payload(out) or _payload(err)
        if not data.get("ok", True):
            e = data.get("error") or {}
            return AdapterResult(ok=False, tier=self.tier, error=e.get("message") or err[:200],
                                 source=self.name)
        return AdapterResult(ok=True, tier=self.tier, item={"people_in_group": data.get("count")},
                             source=self.name,
                             notes=["拼单人数含未成交，仅作销量代理"])
