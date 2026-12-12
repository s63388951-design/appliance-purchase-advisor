"""扫码登录：把「需要登录」这件事变成一张可以给用户看的二维码。

为什么单独成一件事：
- 评论尽调的质量上限由登录态决定，没有登录态只能用公开档，结论会打折；
- 但登录必须是用户自己完成的，我们不能代填账号密码，也不碰验证码；
- 所以这里只做三件事：打开登录页、截一张二维码、轮询是否登录成功。

对外契约：
    prepare(platform) -> {"platform","qr_path","howto","form"}
    wait(platform, timeout) -> bool          # 期间用户扫码
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

from . import browser as br

LOGIN_URLS: dict[str, str] = {
    "jd": "https://passport.jd.com/new/login.aspx",
    "taobao": "https://login.taobao.com/member/login.jhtml",
    "pdd": "https://mobile.yangkeduo.com/login.html",
    "xhs": "https://www.xiaohongshu.com/login",
    "bili": "https://passport.bilibili.com/login",
}

QR_SELECTORS = (
    ".qrcode-img img", "#qrcode img", "img[src*='qr']",
    ".QR-code-img", ".qrcode-img", "canvas",
)

# ---- 失败计数：连续扫不上就别再骗用户扫了 -------------------------

def _fail_file() -> str:
    return os.environ.get("APA_LOGIN_FAIL_FILE") or os.path.join(
        os.path.expanduser("~"), ".apa", "login_failures.json")


def _load_fail() -> dict[str, int]:
    try:
        with open(_fail_file(), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_fail(d: dict[str, int]) -> None:
    try:
        os.makedirs(os.path.dirname(os.path.abspath(_fail_file())), exist_ok=True)
        with open(_fail_file(), "w", encoding="utf-8") as fh:
            json.dump(d, fh)
    except Exception:
        pass


def failures(platform: str) -> int:
    return int(_load_fail().get(platform, 0))


# 连续登录/扫码失败累计到该阈值，本轮不再自动出码，直接告知用户人工处理。
LOGIN_FAIL_THRESHOLD = 3


def login_blocked(platform: str) -> bool:
    """连续失败达到阈值，本轮停止自动重试扫码。"""
    return failures(platform) >= LOGIN_FAIL_THRESHOLD


def note_failure(platform: str) -> int:
    d = _load_fail()
    d[platform] = int(d.get(platform, 0)) + 1
    _save_fail(d)
    return d[platform]


def reset_failures(platform: str) -> None:
    d = _load_fail()
    if platform in d:
        d.pop(platform)
        _save_fail(d)


HOWTO = {
    "jd": "用京东 App 或微信扫一扫",
    "taobao": "用淘宝 App 扫一扫",
    "pdd": "用拼多多 App 扫一扫",
    "xhs": "用小红书 App 扫一扫",
    "bili": "用哔哩哔哩 App 扫一扫",
}

# 各平台评论的采集说明：在出扫码前先问用户，得到同意再弹码。
LOGIN_PROMPT = {
    "jd": "需要采集京东商品评论（登录后才能取到评价数与差评内容）。",
    "taobao": "需要采集淘宝/天猫商品评论（登录后才能取到评价数与差评内容）。",
    "pdd": "需要采集拼多多商品评论（登录后才能取到评价数与差评内容）。",
    "xhs": "需要采集小红书笔记/评论（登录后才能取到公开内容）。",
    "bili": "需要采集哔哩哔哩测评内容（登录后才能取到公开内容）。",
}

# 扫码这一步的代价与风险，必须在询问时一并说清。
LOGIN_TRADEOFF = (
    "代价与注意：扫码在当前网络可能被风控（扫码后仍提示失效）；"
    "二维码有效期约 2 分钟，不会反复弹；如不采集可改用本地评论文件档。"
)


def login_offer(platform: str) -> dict[str, Any]:
    """生成「是否采集该平台评论」的前置询问，先不打开登录页、不出码。

    流程：先询问 → 用户明确同意 → 再调 prepare/hold 出扫码。
    返回结构带 consent_request 标记，宿主据此向用户弹确认；
    只有用户同意后，下一步才允许调用 prepare 生成二维码。

    连续失败达到阈值时，不再承诺自动出码，直接标注 blocked，
    提示用户换本地评论文件或换网络/人工登录。
    """
    blocked = login_blocked(platform)
    return {
        "status": "login_consent",
        "platform": platform,
        "need_login": True,
        "consent_request": True,
        "blocked": blocked,
        "failure_count": failures(platform),
        "question": LOGIN_PROMPT.get(platform, f"需要采集 {platform} 商品评论。"),
        "tradeoff": LOGIN_TRADEOFF,
        "options": ["采集并出扫码登录", "不采集，跳过该商品"],
        "next": "同意后重跑同一条命令并出扫码；拒绝则用公开档或本地评论文件继续",
        "qr": "",
    }


def _upscale(src: str) -> str:
    """京东的二维码支持 size 参数，直接要一张大的，比放大位图清楚。"""
    if "qr.m.jd.com" in src and "size=" in src:
        import re
        return re.sub(r"size=\d+", "size=400", src)
    return src


_KEEP: list[Any] = []


def hold(platform: str, out_dir: str = "./out", wait_s: int = 180,
         on_ready=None) -> dict[str, Any]:
    """出码后就地守着：同一个会话里等登录页自己轮询成功。

    为什么要守：登录页要靠自身 JS 轮询才把 cookie 落下来，
    出完码就断开（或换页面）会让扫码白费。
    """
    url = LOGIN_URLS.get(platform)
    choice = br.pick(platform)
    if not url or not choice.usable:
        return {"ok": False, "platform": platform,
                "reason": choice.reason or f"未知平台 {platform}"}

    os.makedirs(out_dir, exist_ok=True)
    qr_path = os.path.abspath(os.path.join(out_dir, f"login-{platform}.png"))

    with br.BrowserSession(choice) as session:
        if session.login_state(platform)["logged_in"]:
            reset_failures(platform)
            return {"ok": True, "platform": platform, "already": True, "logged_in": True}

        page = session.context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        time.sleep(2.5)
        _shoot(page, url, qr_path)

        info = {"ok": True, "platform": platform, "qr_path": qr_path,
                "howto": HOWTO.get(platform, "用对应 App 扫一扫"),
                "next": "扫码后我会自动继续，不需要再敲命令"}
        if on_ready:
            on_ready(info)

        deadline = time.time() + wait_s
        while time.time() < deadline:
            if session.login_state(platform)["logged_in"]:
                reset_failures(platform)
                info["logged_in"] = True
                try:
                    page.close()
                except Exception:
                    pass
                return info
            time.sleep(3)
    info["logged_in"] = False
    info["fails"] = note_failure(platform)
    info["reason"] = "等待超时（二维码有效期通常 2 分钟内）"
    return info


def _shoot(page: Any, url: str, qr_path: str) -> None:
    target = None
    for sel in QR_SELECTORS:
        el = page.query_selector(sel)
        if el:
            target = el
            break
    if target is None:
        page.screenshot(path=qr_path, clip={"x": 0, "y": 0, "width": 460, "height": 620})
        return
    src = None
    try:
        if target.evaluate("e=>e.tagName") == "IMG":
            src = target.get_attribute("src")
    except Exception:
        src = None
    if src:
        import requests
        full = _upscale(src if src.startswith("http") else "https:" + src)
        try:
            r = requests.get(full, headers={"Referer": url}, timeout=20)
            if r.ok and len(r.content) > 500:
                open(qr_path, "wb").write(r.content)
                return
        except Exception:
            pass
    target.screenshot(path=qr_path)


def prepare(platform: str, out_dir: str = "./out") -> dict[str, Any]:
    """打开登录页并截二维码。返回可直接展示给用户的结构。"""
    url = LOGIN_URLS.get(platform)
    if not url:
        return {"platform": platform, "ok": False, "reason": f"未知平台 {platform}"}

    n_fail = failures(platform)
    if n_fail >= 3:
        return {"platform": platform, "ok": False, "blocked": True,
                "reason": f"{platform} 已连续 {n_fail} 次扫码未生效，当前网络大概率被风控",
                "fallback": "换到本地电脑（住宅网络）再扫，或改用本地评论文件档"}

    choice = br.pick(platform)
    if not choice.usable:
        return {"platform": platform, "ok": False, "reason": choice.reason,
                "fallback": "用公开档继续，结论会标注档位"}

    os.makedirs(out_dir, exist_ok=True)
    qr_path = os.path.abspath(os.path.join(out_dir, f"login-{platform}.png"))

    with br.BrowserSession(choice) as session:
        if session.login_state(platform)["logged_in"]:
            return {"platform": platform, "ok": True, "already": True, "qr_path": ""}
        # 必须开独立标签页：登录页要靠自身轮询才能落 cookie，
        # 复用已有标签页会在后续导航时把轮询打断，扫码就等于白扫。
        page = session.context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        time.sleep(2.5)

        _shoot(page, url, qr_path)

    _KEEP.append(page)
    return {
        "platform": platform,
        "ok": True,
        "qr_path": qr_path,
        "howto": HOWTO.get(platform, "用对应 App 扫一扫"),
        "form": choice.form,
        "next": "扫码后重跑同一条 analyze 命令即可，不用改配置",
    }


def wait(platform: str, timeout: int = 180, interval: int = 3) -> dict[str, Any]:
    """轮询登录态。给「用户正在扫」的场景用。"""
    choice = br.pick(platform)
    if not choice.usable:
        return {"platform": platform, "logged_in": False, "reason": choice.reason}
    deadline = time.time() + timeout
    with br.BrowserSession(choice) as session:
        while time.time() < deadline:
            if session.login_state(platform)["logged_in"]:
                return {"platform": platform, "logged_in": True}
            time.sleep(interval)
    return {"platform": platform, "logged_in": False, "reason": "等待超时"}


def resolve_sku(url: str = "", platform: str = "jd", title: str = "") -> dict[str, Any]:
    """从一篇导购页里把真正的商品 id 挖出来。

    为什么需要：候选清单来自导购站，带的是导购站自己的 id，
    直接丢给评论适配器会报「缺少 sku_id」——这就是链路断掉的地方。
    """
    import re

    choice = br.pick(platform)
    if not choice.usable:
        return {"ok": False, "reason": choice.reason}

    patterns = {
        "jd": r"item\.jd\.com/(?:product/)?(\d{6,})",
        "taobao": r"[?&]id=(\d{6,})",
        "pdd": r"goods_id=(\d{6,})",
    }
    pat = patterns.get(platform, patterns["jd"])

    with br.BrowserSession(choice) as session:
        if not session.login_state(platform)["logged_in"]:
            return {"ok": False, "needs_login": True,
                    "reason": f"{platform} 未登录：导购页不暴露商品 id，需要登录后用站内搜索反查"}

        page = session.new_page()
        if not url and title:
            q = title.replace(" ", "+")
            base = {"jd": "https://search.jd.com/Search?keyword=",
                    "taobao": "https://s.taobao.com/search?q="}.get(platform, "https://search.jd.com/Search?keyword=")
            page.goto(base + q, wait_until="domcontentloaded", timeout=45000)
            time.sleep(3)
            hrefs = page.eval_on_selector_all("a", "els=>els.map(e=>e.href)")
            for h in hrefs:
                m = re.search(pat, h)
                if m:
                    return {"ok": True, "sku": m.group(1), "via": "站内搜索"}
            return {"ok": False, "reason": "站内搜索没命中，可能标题需要精简"}

        if url:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            time.sleep(2)
            final = page.url or ""
            m = re.search(pat, final)
            if m:
                return {"ok": True, "sku": m.group(1), "via": "最终跳转"}
            hrefs = page.eval_on_selector_all("a", "els=>els.map(e=>e.href)")
            for h in hrefs:
                m = re.search(pat, h)
                if m:
                    return {"ok": True, "sku": m.group(1), "via": "页面链接"}

        if title:
            # 导购页不给 id 时，退回站内搜索反查
            q = title.replace(" ", "+")
            base = {"jd": "https://search.jd.com/Search?keyword=",
                    "taobao": "https://s.taobao.com/search?q="}.get(platform, "https://search.jd.com/Search?keyword=")
            page.goto(base + q, wait_until="domcontentloaded", timeout=45000)
            time.sleep(3)
            hrefs = page.eval_on_selector_all("a", "els=>els.map(e=>e.href)")
            for h in hrefs:
                m = re.search(pat, h)
                if m:
                    return {"ok": True, "sku": m.group(1), "via": "站内搜索"}
            return {"ok": False, "reason": "站内搜索没命中（标题可能需要精简，或搜索页需登录）"}
    return {"ok": False, "reason": "页面里没找到商品 id（可能需要登录或页面改版）"}
