"""扫码前置确认（TDD 守门）。

需求：京东/淘宝等评论需要登录时，**不要直接弹扫码**；
先以询问方式问用户「要不要采集该平台评论」，讲清代价，
用户明确同意后，下一步才出扫码。

对应改动：
- login.login_offer(platform) 生成 consent_request 询问（不开登录页、不出码）
- analyze / compare 遇到 needs_login 时返回 offer，而不是直接 prepare 出 qr
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from apa import compare as compare_mod  # noqa: E402
from apa import login  # noqa: E402


class TestLoginOfferShape(unittest.TestCase):
    """offer 必须是「先询问」，不带二维码、不触发登录页。"""

    def test_offer_is_consent_not_qr(self):
        offer = login.login_offer("jd")
        self.assertEqual(offer["status"], "login_consent")
        self.assertTrue(offer["consent_request"])
        self.assertTrue(offer["need_login"])
        self.assertEqual(offer["qr"], "")
        self.assertFalse(offer.get("qr_path"))

    def test_offer_asks_whether_to_collect(self):
        offer = login.login_offer("jd")
        self.assertTrue(offer["question"])
        self.assertIn("京东", offer["question"])
        self.assertTrue(offer["options"])
        self.assertIn("采集", offer["options"][0])

    def test_offer_states_tradeoff(self):
        offer = login.login_offer("jd")
        self.assertIn("风控", offer["tradeoff"])
        self.assertIn("二维码", offer["tradeoff"])
        # 明确不反复弹无效码
        self.assertIn("不会反复弹", offer["tradeoff"])

    def test_offer_per_platform(self):
        for p in ("jd", "taobao", "pdd", "xhs", "bili"):
            offer = login.login_offer(p)
            self.assertEqual(offer["platform"], p)
            self.assertTrue(offer["question"])

    def test_prepare_still_available_after_consent(self):
        """用户同意后，prepare 仍是真正出码的入口（本测试只校验契约存在）。"""
        self.assertTrue(callable(login.prepare))
        self.assertTrue(callable(login.hold))


class TestCompareDoesNotEmitQrDirectly(unittest.TestCase):
    """compare 遇到需要登录时，返回 consent 询问，而不是直接带 qr。"""

    def _funnel(self):
        return {
            "candidates": [{
                "cid": "jd:1", "title": "某空调 1.5匹 变频", "platform": "jd",
                "url": "https://item.jd.com/100012043978.html", "price": 2699,
                "goods_id": "100012043978",
            }],
        }

    def test_compare_login_returns_offer_no_qr(self):
        # 用 monkey-patch 模拟「未登录、需扫码」的取数结果，校验 compare 不直接出码
        import apa.compare as cm
        from apa.adapters.base import AdapterResult

        original_fetch = cm.registry.fetch_reviews
        cm.registry.fetch_reviews = lambda platform, **kw: (
            AdapterResult(ok=False, tier="browser", needs_login=True, error="未登录"), [])
        try:
            out = cm.run(self._funnel(), [1], out=tempfile.mkdtemp())
        finally:
            cm.registry.fetch_reviews = original_fetch

        self.assertEqual(out["status"], "login_consent")
        self.assertTrue(out["consent_request"])
        self.assertEqual(out["qr"], "")
        self.assertNotIn("qr_path", out)


class TestAnalyzeConsentContract(unittest.TestCase):
    """analyze 子命令在 needs_login 时走 consent 询问契约（CLI 层）。"""

    def test_cli_analyze_emits_consent_not_qr(self):
        import argparse
        from apa import cli

        calls = {"prepare": 0}
        original_prepare = login.prepare

        def fake_prepare(platform, out_dir="./out"):
            calls["prepare"] += 1
            return {"ok": False, "reason": "不应被直接调用"}

        login.prepare = fake_prepare
        try:
            from apa.adapters.base import AdapterResult
            original_fetch = cli.registry.fetch_reviews
            cli.registry.fetch_reviews = lambda platform, **kw: (
                AdapterResult(ok=False, tier="browser", needs_login=True, error="未登录"), [])
            try:
                args = argparse.Namespace(
                    input=None, sku="100012043978", goods_id="", url="",
                    platform="jd", title="某空调", review_count=None, monthly=None,
                    people_in_group=None, rank=None, out=tempfile.mkdtemp(), name=None)
                rc = cli.cmd_analyze(args)
            finally:
                cli.registry.fetch_reviews = original_fetch
        finally:
            login.prepare = original_prepare

        self.assertEqual(rc, 5)
        # 前置询问阶段不得直接调 prepare 出码
        self.assertEqual(calls["prepare"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
