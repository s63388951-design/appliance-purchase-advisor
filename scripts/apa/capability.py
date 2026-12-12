"""能力探测：落地前先问一句「这台机器现在到底能拿到什么」。

这是「能力声明 + 适配层」的执行端。核心区分两类依赖：

  hard  可离线探测的硬依赖（二进制、Python 包、Node）
  state 无法离线判断的运行时状态（登录态、API 凭据）

available = 硬依赖齐全；ready = 硬依赖齐全且运行时状态无需额外准备。
把这两件事混为一谈，就会出现「装了 Chrome 就以为能抓京东」的误判。
"""
from __future__ import annotations

import importlib.util
import socket
import shutil
from typing import Any

# 每条采集路径的依赖与产出质量
LADDERS: dict[str, list[dict[str, Any]]] = {
    "jd": [
        {"tier": "api", "via": "京东宙斯开放平台 / 第三方按次接口",
         "hard": [], "state": ["商家授权或付费 Key"], "quality": 1.0,
         "note": "公开商品评论无免费官方接口；第三方按次约 $0.3/千条量级"},
        {"tier": "browser", "via": "CDP 抓 pc_club_productPageComments",
         "hard": ["chrome"], "state": ["京东登录态"], "quality": 0.9,
         "note": "新接口需 h5st（SHA256+环境指纹+动态密钥，时间窗约 ±300ms），由真实浏览器生成"},
        {"tier": "public", "via": "公开榜单 / 搜索 / 测评视频",
         "hard": [], "state": [], "quality": 0.6,
         "note": "拿不到评论原文，只能做口碑方向定性判断"},
        {"tier": "manual", "via": "用户提供导出文件",
         "hard": [], "state": [], "quality": 0.5,
         "note": "样本有选择性偏差，报告须标注"},
    ],
    "taobao": [
        {"tier": "api", "via": "淘宝开放平台 / 第三方按次接口",
         "hard": [], "state": ["商家授权或付费 Key"], "quality": 1.0,
         "note": "开放平台仅限自家店铺；读他人商品需第三方接口"},
        {"tier": "browser", "via": "登录态抓 rate.taobao.com",
         "hard": ["chrome"], "state": ["淘宝登录态"], "quality": 0.9,
         "note": "需登录 Cookie + MTOP 签名"},
        {"tier": "public", "via": "公开搜索 / 榜单",
         "hard": [], "state": [], "quality": 0.6, "note": "定性参考"},
        {"tier": "manual", "via": "用户提供", "hard": [], "state": [],
         "quality": 0.5, "note": "须标注偏差"},
    ],
    "pdd": [
        {"tier": "browser", "via": "pddcli（CDP 登录态，评论导出）",
         "hard": ["node", "pddcli"], "state": ["拼多多登录态"], "quality": 0.9,
         "note": "MIT；缺 ecommerce-browser 时可自建 CDP(9223) 绕过；未登录会等 300s，故先 session ensure 快速失败"},
        {"tier": "public", "via": "公开搜索", "hard": [], "state": [], "quality": 0.6,
         "note": "定性参考"},
        {"tier": "manual", "via": "用户提供", "hard": [], "state": [],
         "quality": 0.5, "note": "须标注偏差"},
    ],
    "xhs": [
        {"tier": "browser", "via": "MediaCrawler（Playwright 登录态）",
         "hard": ["python", "node"], "state": ["小红书登录态", "住宅 IP"], "quality": 0.9,
         "note": "非商用学习许可，商用需作者书面授权"},
        {"tier": "public", "via": "搜索摘要", "hard": [], "state": [], "quality": 0.6,
         "note": "只到摘要级"},
    ],
    "bili": [
        {"tier": "api", "via": "B站公开评论接口", "hard": [], "state": [], "quality": 0.85,
         "note": "无需登录即可读公开评论与视频信息"},
        {"tier": "public", "via": "搜索摘要", "hard": [], "state": [], "quality": 0.6,
         "note": "兜底"},
    ],
}

_PROBES: dict[str, tuple[str, list[str]]] = {
    "chrome": ("binary", ["google-chrome", "chromium", "chrome"]),
    "node": ("binary", ["node"]),
    "pddcli": ("binary", ["pddcli"]),
    "ecommerce-browser": ("binary", ["ecommerce-browser"]),
    "cn-scraper-mcp": ("binary", ["cn-scraper-mcp"]),
    "python": ("module", ["sys"]),
    "playwright": ("module", ["playwright"]),
    "requests": ("module", ["requests"]),
    "curl_cffi": ("module", ["curl_cffi"]),
}


def _has_binary(names: list[str]) -> tuple[bool, str]:
    for n in names:
        p = shutil.which(n)
        if p:
            return True, p
    return False, ""


def _has_module(names: list[str]) -> tuple[bool, str]:
    for n in names:
        if importlib.util.find_spec(n) is not None:
            return True, n
    return False, ""


def _net_probe(host: str, timeout: float = 3.0) -> bool:
    """只做 TCP 连通性探测，不发起业务请求。"""
    try:
        with socket.create_connection((host, 443), timeout=timeout):
            return True
    except OSError:
        return False


def _cdp_probe(port: int = 9223) -> tuple[bool, str]:
    """探测本地是否已有可用的 CDP 端点。pddcli 可复用已有浏览器，绕过启动器缺失。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.8):
            return True, f"http://127.0.0.1:{port}"
    except OSError:
        return False, ""


def detect(network: bool = False) -> dict[str, Any]:
    caps: dict[str, Any] = {"tools": {}, "network": {}, "ladders": {}}

    for name, (kind, args) in _PROBES.items():
        ok, detail = _has_binary(args) if kind == "binary" else _has_module(args)
        caps["tools"][name] = {"available": ok, "detail": detail}

    ok, detail = _cdp_probe()
    caps["tools"]["cdp_9223"] = {"available": ok, "detail": detail}

    if network:
        for host in ("item.jd.com", "rate.taobao.com", "mobile.pinduoduo.com", "www.bilibili.com"):
            caps["network"][host] = _net_probe(host)

    try:
        from .browser import probe_forms
        caps["browser_forms"] = {p: probe_forms(p) for p in ("jd", "taobao")}
    except Exception:                                  # pragma: no cover
        caps["browser_forms"] = {}

    for platform, ladder in LADDERS.items():
        rows = []
        for step in ladder:
            missing = [h for h in step["hard"]
                       if h not in caps["tools"] or not caps["tools"][h]["available"]]
            rows.append({
                **step,
                "available": not missing,
                "ready": not missing and not step["state"],
                "missing": missing,
            })

        ready = next((r for r in rows if r["ready"]), None)
        pending = next((r for r in rows if r["available"] and not r["ready"]), None)

        caps["ladders"][platform] = {
            "steps": rows,
            "best_ready": ready["tier"] if ready else None,
            "best_pending": pending["tier"] if pending else None,
            "effective_quality": (ready or pending or {}).get("quality", 0.0),
            "degraded": bool(ready and ready["tier"] in ("public", "manual", "unknown")),
        }
    return caps


def doctor_text(caps: dict[str, Any]) -> str:
    lines = ["能力探测结果", "=" * 44, "\n[本地工具]"]
    for k, v in caps["tools"].items():
        lines.append(f"  {'OK ' if v['available'] else '-- '} {k:<16} {v['detail']}")

    if caps["network"]:
        lines.append("\n[网络连通性（仅 TCP 443）]")
        for k, v in caps["network"].items():
            lines.append(f"  {'OK ' if v else '-- '} {k}")

    lines.append("\n[各平台可用档位]   ✓可用  ~需登录/授权  ×缺依赖")
    lines.append("  注意：✓ 只代表适配器能启动，不代表取数成功；")
    lines.append("        云主机/机房 IP 扫码登录常被风控，真实登录建议在本地住宅网络下完成。")
    for p, l in caps["ladders"].items():
        best = l["best_ready"] or (f"{l['best_pending']}（待登录）" if l["best_pending"] else "无")
        lines.append(f"\n  {p:<8} 当前最优 → {best}   质量系数 {l['effective_quality']}")
        for s in l["steps"]:
            mark = "✓" if s["ready"] else ("~" if s["available"] else "×")
            extra = ""
            if s["missing"]:
                extra = f"   缺: {','.join(s['missing'])}"
            elif s["state"]:
                extra = f"   需: {','.join(s['state'])}"
            lines.append(f"      {mark} {s['tier']:<8} {s['via']}{extra}")
    return "\n".join(lines)


def summarize_for_report(caps: dict[str, Any], platforms: list[str]) -> dict[str, Any]:
    used = {}
    for p in platforms:
        l = caps["ladders"].get(p, {})
        tier = l.get("best_ready") or l.get("best_pending")
        used[p] = {
            "tier": tier,
            "quality": l.get("effective_quality"),
            "degraded": l.get("degraded"),
            "needs_setup": bool(l.get("best_pending") and not l.get("best_ready")),
        }
    return {
        "platforms": used,
        "any_degraded": any(v["degraded"] for v in used.values()),
    }


if __name__ == "__main__":
    print(doctor_text(detect(network=True)))
