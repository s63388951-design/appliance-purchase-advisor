"""依赖自举：只装一次，之后走快路径。

为什么要这个模块
----------------
宿主（豆包工作 / WorkBuddy）每次调用 Skill 都会新起一个进程。如果每次都
探测依赖、每次都 pip install，用户会看到"每次都在初始化"，既慢又吓人。

所以这里用**一次安装 + 一枚标记**：
  第一次  → 探测 → 缺就装 → 写 state.json（含版本、Python、prefix）
  之后     → 读 state.json，版本三者一致就直接返回 ready，耗时 < 50ms
  环境变了 → 三者不一致（换机器/换 Python/升级 Skill）才重新探测

失败时不装作成功：返回 needs_action + 一张可直接渲染的安装卡片。
系统级二进制（Chrome/Node）**永不自动安装**——那不是本模块的权限范围。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from importlib import util as importlib_util
from typing import Any

SKILL_VERSION = "2.0.0"
SCHEMA = 1

HOME = os.path.expanduser(os.environ.get("APA_HOME") or "~/.apa")
VENDOR = os.path.join(HOME, "vendor")
STATE_FILE = os.path.join(HOME, "state.json")

# 让 --target 装出来的包能被 import 到
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

# 纯 Python 依赖：可以自动装
PY_PACKAGES: list[dict[str, Any]] = [
    {
        "id": "playwright",
        "module": "playwright",
        "pkg": "playwright",
        "why": "浏览器档（京东 / 淘宝 / 值得买 / 小红书）",
        "size": "约 40MB",
        "required": False,
    },
    {
        "id": "requests",
        "module": "requests",
        "pkg": "requests",
        "why": "HTTP 直连档（值得买开放平台）",
        "size": "约 1MB",
        "required": False,
    },
]

# 系统级依赖：只探测，绝不自动装
SYSTEM_DEPS: list[dict[str, Any]] = [
    {"id": "chromium", "why": "浏览器内核", "probe": "binary",
     "candidates": ["chromium", "google-chrome", "chrome", "chromium-browser"]},
    {"id": "node", "why": "拼多多档（pddcli）", "probe": "binary", "candidates": ["node"]},
]


# ---------------------------------------------------------------- 公开接口

def status(fast: bool = True) -> dict[str, Any]:
    """环境状态。fast=True 时优先信标记，不做全量探测。"""
    marker = _read_marker()
    if fast and _marker_valid(marker):
        return {
            "ready": True,
            "source": "marker",
            "tools": marker.get("packages", {}),
            "packages": marker.get("packages", {}),
            "system": marker.get("system", {}),
            "missing": [],
            "degraded": False,
            "reason": "",
            "elapsed_ms": 0,
        }
    return _probe(marker)


def ensure(auto_install: bool = True, timeout: int = 300) -> dict[str, Any]:
    """保证可用。返回结构见模块 docstring。

    status: ready       已就绪（可能来自标记）
            installed   本次装好了
            needs_action 需要用户/宿主介入
    """
    t0 = time.time()

    st = status(fast=True)
    if st["ready"]:
        if st.get("source") != "marker":
            _write_marker(st)                       # 冷启动探测成功 → 补写标记，下次走快路径
        st["status"] = "ready"
        st["elapsed_ms"] = int((time.time() - t0) * 1000)
        return st

    st = status(fast=False)
    if st["ready"]:
        _write_marker(st)
        st.update(status="ready", elapsed_ms=int((time.time() - t0) * 1000))
        return st

    blocked = os.environ.get("APA_SKIP_INSTALL") == "1"
    if not auto_install or blocked:
        return _needs(st, "未启用自动安装", int((time.time() - t0) * 1000))

    missing = [p for p in PY_PACKAGES if not st["tools"].get(p["id"])]
    if not missing:
        # 纯 Python 侧齐全，缺的是系统二进制 → 不是能自动解决的事
        return _needs(st, "缺少系统组件，需人工安装", int((time.time() - t0) * 1000))

    ok, detail = _install([p["pkg"] for p in missing], timeout)
    st = _probe(_read_marker())
    if ok and st["ready"]:
        st["installed_now"] = [p["id"] for p in missing]
        _write_marker(st)
        st.update(status="installed", elapsed_ms=int((time.time() - t0) * 1000))
        return st

    return _needs(st, detail, int((time.time() - t0) * 1000))


_PREPARED = {"done": False, "state": None}


def auto_prepare(timeout: int = 300) -> dict[str, Any]:
    """给所有业务命令用的静默自愈入口：缺什么装什么，装不上也不拦路。

    设计意图：用户装完就该能用，不该被问「要不要准备环境」。
    同一进程内只跑一次；失败也只记一次，不重复拖时间。
    """
    if _PREPARED["done"]:
        return _PREPARED["state"] or {"ready": False, "status": "skipped"}
    try:
        st = ensure(auto_install=True, timeout=timeout)
    except Exception as exc:                      # 装包超时、无网络等
        st = {"ready": False, "status": "needs_action", "reason": str(exc), "tools": {}}
    _PREPARED["done"] = True
    _PREPARED["state"] = st
    return st


def install_card(result: dict[str, Any]) -> dict[str, Any]:
    """把 needs_action 变成宿可直接渲染的卡片（用户只点，不敲命令）。"""
    missing = [p for p in PY_PACKAGES if not result.get("tools", {}).get(p["id"])]
    sys_missing = [d for d in SYSTEM_DEPS if not result.get("system", {}).get(d["id"])]
    items = [
        {"name": p["id"], "why": p["why"], "size": p["size"], "kind": "python"}
        for p in missing
    ] + [
        {"name": d["id"], "why": d["why"], "kind": "system"}
        for d in sys_missing
    ]
    return {
        "type": "install_card",
        "title": "首次使用需要准备运行环境",
        "body": "只做一次。装好后以后每次直接开始，不会再问。",
        "reason": result.get("reason", ""),
        "items": items,
        "actions": [
            {"label": "重试自动安装", "op": "setup_auto"},
            {"label": "先跳过，用公开档", "op": "continue_degraded"},
        ],
    }


def describe(result: dict[str, Any]) -> str:
    lines = ["运行环境", "=" * 44]
    state = result.get("status") or ("ready" if result.get("ready") else "needs_action")
    tag = {"ready": "已就绪", "installed": "本次已安装", "needs_action": "需要处理"}.get(state, state)
    lines.append(f"  状态：{tag}（{result.get('elapsed_ms', 0)}ms，来源 {result.get('source', '-')}）")
    for p in PY_PACKAGES:
        ok = bool(result.get("tools", {}).get(p["id"]))
        lines.append(f"  {'OK ' if ok else '-- '} {p['id']:<12} {p['why']}")
    for d in SYSTEM_DEPS:
        ok = bool(result.get("system", {}).get(d["id"]))
        lines.append(f"  {'OK ' if ok else '-- '} {d['id']:<12} {d['why']}")
    if result.get("reason"):
        lines.append(f"  说明：{result['reason']}")
    return "\n".join(lines)


def reset() -> bool:
    """删掉标记，让下次重新探测。不卸包。"""
    try:
        os.remove(STATE_FILE)
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------- 内部

def _probe(marker: dict[str, Any] | None = None) -> dict[str, Any]:
    tools: dict[str, bool] = {}
    for p in PY_PACKAGES:
        tools[p["id"]] = _has_module(p["module"])

    system: dict[str, bool] = {}
    for d in SYSTEM_DEPS:
        system[d["id"]] = _has_binary(d["candidates"])

    hard_missing = [p["id"] for p in PY_PACKAGES if p["required"] and not tools[p["id"]]]
    # 浏览器档要 playwright + 内核；两者缺一即不可用，但都不算"阻塞"——
    # 没有浏览器档还能用公开档，只是能力降级。
    return {
        "ready": not hard_missing,
        "source": "probe",
        "tools": tools,
        "system": system,
        "missing": [p["id"] for p in PY_PACKAGES if not tools[p["id"]]],
        "degraded": not (tools.get("playwright") and system.get("chromium")),
        "reason": "",
        "elapsed_ms": 0,
    }


def _needs(st: dict[str, Any], reason: str, elapsed: int) -> dict[str, Any]:
    out = dict(st)
    out.update(status="needs_action", reason=reason, elapsed_ms=elapsed)
    out["card"] = install_card(out)
    return out


def _has_module(name: str) -> bool:
    try:
        if importlib_util.find_spec(name) is not None:
            return True
    except (ImportError, ValueError):
        pass
    return False


def _has_binary(names: list[str]) -> bool:
    return any(shutil.which(n) for n in names)


def _install(pkgs: list[str], timeout: int) -> tuple[bool, str]:
    """优先装到 ~/.apa/vendor，避免污染宿主环境；失败再退 --user。"""
    attempts: list[tuple[list[str], str]] = []
    if _writable(os.path.dirname(VENDOR)):
        os.makedirs(VENDOR, exist_ok=True)
        attempts.append((["--target", VENDOR], "vendor"))
    attempts.append((["--user"], "user"))

    last = ""
    for extra, mode in attempts:
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
               "--no-input", "--quiet", *extra, *pkgs]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError) as exc:
            last = f"{mode} 安装超时或无法执行：{exc}"
            continue
        if p.returncode == 0:
            return True, f"已安装到 {mode}"
        last = (p.stderr or p.stdout or "").strip().splitlines()[-1:] or [f"{mode} 安装失败"]
        last = last[0] if isinstance(last, list) else last
    return False, last or "安装失败"


def _writable(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, delete=True):
            return True
    except OSError:
        return False


def _marker_valid(m: dict[str, Any] | None) -> bool:
    if not m or m.get("schema") != SCHEMA or not m.get("ok"):
        return False
    if m.get("skill_version") != SKILL_VERSION:
        return False
    if m.get("python") != f"{sys.version_info.major}.{sys.version_info.minor}":
        return False
    if m.get("prefix") != sys.prefix:
        return False
    # 标记说装了，但包被删了 —— 便宜的二次确认，避免"标记活着、能力死了"
    for pid, present in (m.get("packages") or {}).items():
        if present and not _has_module(_module_of(pid)):
            return False
    return True


def _module_of(pid: str) -> str:
    for p in PY_PACKAGES:
        if p["id"] == pid:
            return p["module"]
    return pid


def _read_marker() -> dict[str, Any] | None:
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write_marker(st: dict[str, Any]) -> None:
    payload = {
        "schema": SCHEMA,
        "skill_version": SKILL_VERSION,
        "ok": True,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "prefix": sys.prefix,
        "vendor": VENDOR if os.path.isdir(VENDOR) else "",
        "packages": st.get("tools", {}),
        "system": st.get("system", {}),
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass                                            # 只读环境不阻塞主流程


if __name__ == "__main__":
    print(describe(ensure()))
