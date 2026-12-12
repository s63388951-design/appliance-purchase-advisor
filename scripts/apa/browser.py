"""浏览器档引擎：两种形态 + 运行时自动选择。

形态 A（attach）：接管用户已登录的浏览器（CDP 端口）
形态 B（persistent）：持久化 Profile，首次人工登录一次

选择顺序：先试 A，失败退 B，都不行就明确报 unavailable。
绝不静默退回「无头 + 硬塞 cookie」——那是低可信路径，必须由调用方显式选择。

安全边界写在代码里：
  - 不读取、不落盘、不传输任何 cookie 值
  - 只判断「有没有某个 cookie」，不打印内容
  - 不代替用户登录，不在遇到验证码时做任何尝试
"""
from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass, field
from typing import Any
from urllib.request import urlopen

# 各平台的登录态判据：只判断存在性，不读取值
LOGIN_COOKIES: dict[str, tuple[str, ...]] = {
    "jd": ("pt_key", "thor", "pin"),
    "taobao": ("cookie2", "_m_h5_tk", "sgcookie"),
    "pdd": ("PDDAccessToken", "pdd_user_id"),
    "xhs": ("web_session", "a1"),
    "bili": ("SESSDATA", "bili_jct"),
}

DEFAULT_CDP_PORTS = (9222, 9223)

# 容器里常预装了系统 chromium，但没有 playwright 自带的 headless shell。
# 优先用系统浏览器，避免要求用户再跑一次 playwright install。
CHROMIUM_CANDIDATES = (
    "/usr/local/bin/chromium", "/usr/bin/chromium",
    "/usr/bin/google-chrome", "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def find_chromium() -> str | None:
    env = os.environ.get("APA_CHROMIUM")
    if env and os.path.exists(env):
        return env
    for cand in CHROMIUM_CANDIDATES:
        if os.path.exists(cand):
            return cand
    return None


@dataclass
class BrowserChoice:
    form: str                      # attach / persistent / unavailable
    cdp_url: str = ""
    profile_dir: str = ""
    reason: str = ""
    hard_missing: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return self.form != "unavailable"

    def describe(self) -> dict[str, Any]:
        return {
            "form": self.form,
            "cdp_url": self.cdp_url,
            "profile_dir": self.profile_dir,
            "reason": self.reason,
            "hard_missing": self.hard_missing,
        }


def _port_alive(port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _cdp_version(port: int, timeout: float = 2.0) -> dict[str, Any] | None:
    try:
        with urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _has_playwright() -> bool:
    try:
        import playwright  # noqa: F401
        return True
    except ImportError:
        return False


def pick(
    platform: str = "jd",
    profile_root: str | None = None,
    cdp_ports: tuple[int, ...] = DEFAULT_CDP_PORTS,
    chromium_binary: str | None = None,
) -> BrowserChoice:
    """运行时自动选择形态。纯探测，不启动浏览器、不产生副作用。"""
    # --- 形态 A：找一个已开调试端口、且看起来是我们能用的浏览器
    for port in cdp_ports:
        if not _port_alive(port):
            continue
        info = _cdp_version(port)
        if not info:
            continue
        ua = info.get("User-Agent", "")
        if "HeadlessChrome" in ua:
            # 无头浏览器没有真实用户登录态，接管它没有意义
            continue
        return BrowserChoice(
            form="attach",
            cdp_url=f"http://127.0.0.1:{port}",
            reason=f"接管已开调试端口的浏览器（Chrome {info.get('Browser', '?')}）",
        )

    # --- 形态 B：持久化 Profile
    missing = []
    if not _has_playwright():
        missing.append("playwright")
    chromium_binary = chromium_binary or find_chromium()
    if not chromium_binary and not _has_playwright():
        missing.append("chromium")

    if missing:
        return BrowserChoice(
            form="unavailable",
            hard_missing=missing,
            reason="缺少 " + "、".join(missing) + "，无法启用浏览器档",
        )

    root = profile_root or os.path.expanduser("~/.apa/profiles")
    return BrowserChoice(
        form="persistent",
        profile_dir=os.path.join(root, platform),
        reason="使用持久化 Profile（首次需人工扫码登录一次）",
    )


class BrowserSession:
    """上下文管理器。用一个真实浏览器会话访问目标站点。

    典型用法：
        with BrowserSession(choice) as s:
            state = s.login_state("jd")
            if not state["logged_in"]:
                return needs_login
            data = s.evaluate_on(page_url, js, arg)
    """

    def __init__(self, choice: BrowserChoice, headless: bool | None = None,
                 slow_mo: int = 80) -> None:
        self.choice = choice
        self.headless = headless
        self.slow_mo = slow_mo
        self._pw = None
        self.browser = None
        self.context = None
        self.executable_path = find_chromium()

    def __enter__(self) -> "BrowserSession":
        if not self.choice.usable:
            raise RuntimeError(self.choice.reason)
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        if self.choice.form == "attach":
            self.browser = self._pw.chromium.connect_over_cdp(self.choice.cdp_url)
            self.context = (self.browser.contexts[0] if self.browser.contexts
                            else self.browser.new_context())
        else:
            os.makedirs(self.choice.profile_dir, exist_ok=True)
            headless = self.headless
            if headless is None:
                headless = not bool(os.environ.get("DISPLAY"))
            kwargs: dict[str, Any] = {
                "headless": headless,
                "slow_mo": self.slow_mo,
                "args": ["--no-sandbox", "--disable-blink-features=AutomationControlled"],
            }
            if self.executable_path:
                kwargs["executable_path"] = self.executable_path
            self.context = self._pw.chromium.launch_persistent_context(
                self.choice.profile_dir, **kwargs
            )
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            if self.choice.form == "persistent" and self.context:
                self.context.close()
            elif self.browser:
                self.browser.close()      # 只断开 CDP 连接，不关用户浏览器
        finally:
            if self._pw:
                self._pw.stop()

    # -- 登录态：只看存不存在，不读取值 ------------------------------
    def login_state(self, platform: str) -> dict[str, Any]:
        names = LOGIN_COOKIES.get(platform, ())
        try:
            cookies = self.context.cookies()
        except Exception as exc:                      # pragma: no cover
            return {"logged_in": False, "reason": f"读取 cookie 失败: {exc}", "matched": []}
        present = {c.get("name") for c in cookies}
        matched = [n for n in names if n in present]
        if matched:
            return {"logged_in": True, "reason": "已检测到登录态 Cookie", "matched": matched}
        return {
            "logged_in": False,
            "reason": f"未检测到 {platform} 登录态，需人工登录一次",
            "matched": [],
        }

    def new_page(self, url: str = "about:blank"):
        page = self.context.pages[0] if self.context.pages else self.context.new_page()
        if url != "about:blank":
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        return page

    def evaluate_on(self, page_url: str, js: str, arg: Any = None) -> Any:
        """在目标站点自己的上下文里执行 JS —— 签名由页面生成，我们不碰算法。"""
        page = self.new_page(page_url)
        return page.evaluate(js, arg)


def probe_forms(platform: str = "jd") -> dict[str, Any]:
    """给 doctor 用的只读探测：只看形态可用性，不启动任何浏览器。"""
    choice = pick(platform)
    out = {"picked": choice.describe(), "candidates": []}
    for port in DEFAULT_CDP_PORTS:
        alive = _port_alive(port)
        info = _cdp_version(port) if alive else None
        out["candidates"].append({
            "form": "attach",
            "cdp_url": f"http://127.0.0.1:{port}",
            "alive": alive,
            "headless": bool(info and "HeadlessChrome" in info.get("User-Agent", "")),
            "browser": (info or {}).get("Browser"),
        })
    out["candidates"].append({
        "form": "persistent",
        "playwright": _has_playwright(),
        "profile_dir": os.path.expanduser(f"~/.apa/profiles/{platform}"),
        "exists": os.path.isdir(os.path.expanduser(f"~/.apa/profiles/{platform}")),
    })
    return out
