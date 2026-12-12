"""v2.3.9 回归：三条真故障的守门测试。

规矩：这三条都是「用户已经骂过一次」的问题，以后任何改动让它重新出现，
这里必须先红。所以断言写得比实现更啰嗦，宁可失败也不要放过。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

from apa import funnel, htmlreport, normalize, taxonomy  # noqa: E402
from apa.progress import Progress  # noqa: E402

GARBAGE_TITLES = [
    "小米米家制冰机 家用小型 详情领补贴 杀菌子弹冰 自动洗 冰可调",
    "惠康制冰机 商用 30kg 日产冰量 储冰量 8kg 详情领补贴 自动洗",
    "美的制冰机 家用 15kg 日产冰量 冰块可调 详情领补贴 米家智控",
    "苏泊尔制冰机 子弹冰 自动洗 储冰量 6kg 详情领补贴 冰可调",
    "九阳制冰机 家用 日产冰量 12kg 自动洗 详情领补贴 冰可调",
    "奥克斯制冰机 商用 25kg 日产冰量 储冰量 详情领补贴 自动洗 冰可调",
]

MARKETING = ("补贴", "领", "详情", "券", "优惠", "赠", "秒", "折", "抢", "立减", "包邮", "价")
BRANDS = ("米家", "小米", "美的", "苏泊尔", "九阳", "奥克斯", "惠康")


class TestDeriveNotGarbage(unittest.TestCase):
    """参数自动归纳不许把营销词和品牌名当决策参数。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="apa-home-")
        os.environ["APA_HOME"] = cls._tmp

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("APA_HOME", None)

    def setUp(self):
        self.out = taxonomy.derive("制冰机", GARBAGE_TITLES)
        self.params = self.out["params"]

    def test_no_marketing_token(self):
        for p in self.params:
            for bad in MARKETING:
                self.assertNotIn(bad, p, f"营销词混进参数：{p}")

    def test_no_brand_token(self):
        for p in self.params:
            for b in BRANDS:
                self.assertNotEqual(p, b, f"品牌名被当成参数：{p}")
                self.assertFalse(p.startswith(b), f"品牌前缀被当成参数：{p}")

    def test_keeps_real_dimensions(self):
        joined = " ".join(self.params)
        self.assertTrue(any(k in joined for k in ("日产冰量", "储冰量", "制冷方式")),
                        f"真参数被误杀：{self.params}")

    def test_low_confidence_when_pool_is_junk(self):
        out = taxonomy.derive("制冰机", ["详情领补贴 冰可调 自动洗 杀菌子弹冰"] * 6)
        self.assertLess(out["confidence"], 0.6)
        self.assertFalse(out.get("usable", True))

    def test_user_supplied_params_win(self):
        given = ["制冷方式", "日产冰量", "储冰量", "冰块形状", "是否自清洗", "噪音"]
        out = taxonomy.derive("制冰机", GARBAGE_TITLES, given=given)
        self.assertEqual(out["params"], given)
        self.assertEqual(out["source"], "user")


class TestBudgetNotTampered(unittest.TestCase):
    """预算带不许静默放宽；带外商品必须单独列出、不得混进候选。"""

    def _pool(self):
        return [
            {"cid": "jd:1", "title": "A 制冰机", "platform": "jd", "url": "https://item.jd.com/1001.html",
             "price": 520, "sales_text": "月销 2000+", "sales_low": 2000, "review_count": 300, "buzz": 3},
            {"cid": "jd:2", "title": "B 制冰机", "platform": "jd", "url": "https://item.jd.com/1002.html",
             "price": 640, "sales_text": "月销 1000+", "sales_low": 1000, "review_count": 180, "buzz": 1},
            {"cid": "jd:3", "title": "C 制冰机", "platform": "jd", "url": "https://item.jd.com/1003.html",
             "price": 700, "sales_text": "月销 800+", "sales_low": 800, "review_count": 90, "buzz": 0},
            {"cid": "jd:4", "title": "D 制冰机", "platform": "jd", "url": "https://item.jd.com/1004.html",
             "price": 214, "sales_text": "月销 5万+", "sales_low": 50000, "review_count": 900, "buzz": 9},
            {"cid": "jd:5", "title": "E 制冰机", "platform": "jd", "url": "https://item.jd.com/1005.html",
             "price": 239, "sales_text": "月销 3万+", "sales_low": 30000, "review_count": 600, "buzz": 6},
        ]

    def _run(self, **kw):
        return funnel.run("制冰机", budget="300-800", pool=self._pool(),
                          progress=Progress(quiet=True), **kw)

    def test_no_candidate_outside_band(self):
        res = self._run()
        for c in res["candidates"]:
            self.assertGreaterEqual(c["price"], 300, f"带外商品混进候选：{c['title']} {c['price']}")
            self.assertLessEqual(c["price"], 800)

    def test_band_not_rewritten(self):
        res = self._run()
        self.assertEqual(res["plan"]["band"]["low"], 300)
        self.assertEqual(res["plan"]["band"]["high"], 800)
        self.assertNotIn("band_wide", res["plan"])

    def test_outside_band_is_declared(self):
        res = self._run()
        outside = res.get("outside_band") or []
        self.assertEqual(len(outside), 2, "带外商品应单独列出，供用户决定是否放宽")
        self.assertTrue(all("band_note" in res for _ in [0]))
        self.assertIn("放宽", res["band_note"])

    def test_explicit_widen_marks_output(self):
        res = funnel.run("制冰机", budget="300-800", pool=self._pool(),
                         progress=Progress(quiet=True), allow_widen=True)
        self.assertTrue(res["plan"].get("band_widened"))
        self.assertTrue(any(c["price"] < 300 for c in res["candidates"]))
        for c in res["candidates"]:
            if c["price"] < 300:
                self.assertTrue(c.get("out_of_band"), "放宽进来的款必须打标")


class TestIdsCarried(unittest.TestCase):
    """漏斗 → 尽调的断点：cid 里必须有平台商品 id。"""

    def test_extract_jd_id(self):
        self.assertEqual(normalize.extract_ids("https://item.jd.com/100012043978.html")["jd"],
                         "100012043978")

    def test_extract_taobao_id(self):
        self.assertEqual(normalize.extract_ids("https://detail.tmall.com/item.htm?id=681234567890")["taobao"],
                         "681234567890")

    def test_candidate_dict_has_ids(self):
        c = funnel.candidate_from_dict({
            "cid": "jd:100012043978", "title": "X", "platform": "jd",
            "url": "https://item.jd.com/100012043978.html", "price": 500,
        })
        d = c.to_dict()
        self.assertEqual(d["goods_id"], "100012043978")
        self.assertEqual(d["ids"]["jd"], "100012043978")


class TestHtmlReport(unittest.TestCase):
    """最终 HTML：按分数从高到低，证据齐、口径在。"""

    def _funnel(self):
        return {
            "status": "awaiting_pick",
            "profile": "standard",
            "plan": {"category": "制冰机", "scene": "家用", "band": {"low": 300, "high": 800}},
            "limits": {"profile": "standard"},
            "candidates": [
                {"cid": "jd:1", "title": "低分款", "platform": "jd", "price": 400, "score": 42.0,
                 "breakdown": {"param_fit": {"hits": ["日产冰量"]}}, "url": "https://item.jd.com/1.html",
                 "sources": ["smzdm"], "review_count": 10},
                {"cid": "jd:2", "title": "高分款", "platform": "jd", "price": 599, "score": 88.0,
                 "breakdown": {"param_fit": {"hits": ["日产冰量", "储冰量"]}}, "url": "https://item.jd.com/2.html",
                 "sources": ["smzdm"], "review_count": 500},
            ],
        }

    def test_sorted_by_score_desc(self):
        doc = htmlreport.render(self._funnel())
        self.assertLess(doc.index("高分款"), doc.index("低分款"))

    def test_has_disclaimer(self):
        doc = htmlreport.render(self._funnel())
        self.assertIn("高可疑", doc)
        self.assertIn("不要用销量口径", doc)

    def test_self_contained(self):
        doc = htmlreport.render(self._funnel())
        self.assertNotIn("http://cdn", doc)
        self.assertIn("<style>", doc)

    def test_compare_block_rendered(self):
        comp = {"rows": [{"title": "高分款", "tier": "manual",
                          "low": 6, "mid": 2, "high": 2,
                          "top_issues": ["噪音偏大", "冰块融化快"]}]}
        doc = htmlreport.render(self._funnel(), comp)
        self.assertIn("噪音偏大", doc)
        self.assertIn("高可疑", doc)


class TestLinksNeverLie(unittest.TestCase):
    """链接错配是信任级故障：宁可没有按钮，也不能点开是别的商品。"""

    def _funnel(self, url, goods_id="100000000001", synthetic=False, platform="jd"):
        return {
            "synthetic": synthetic,
            "plan": {"category": "空调", "band": {"low": 2500, "high": 3500}},
            "candidates": [{
                "cid": "jd:" + goods_id, "title": "美的 KFR-35GW/N8XHC1 1.5匹 变频 挂机空调",
                "platform": platform, "price": 2699, "score": 70.0,
                "goods_id": goods_id, "url": url,
                "breakdown": {"param_fit": {"hits": ["变频"]}}, "review_count": 100,
            }],
        }

    def test_id_mismatch_hides_link(self):
        f = self._funnel("https://item.jd.com/100099999999.html")
        doc = htmlreport.render(f)
        self.assertNotIn("target=\"_blank\"", doc, "id 对不上还给了可点链接")
        self.assertIn("链接不可用", doc)
        self.assertIn("复制名称", doc)

    def test_demo_link_never_clickable(self):
        f = self._funnel("https://example.com/demo-jd/100000000001")
        doc = htmlreport.render(f)
        self.assertNotIn("target=\"_blank\"", doc)
        self.assertIn("样例数据", doc)

    def test_synthetic_banner(self):
        f = self._funnel("https://item.jd.com/100000000001.html", synthetic=True)
        doc = htmlreport.render(f)
        self.assertIn("均为虚构", doc)

    def test_source_link_labelled_as_source(self):
        f = self._funnel("https://www.smzdm.com/p/123456/")
        doc = htmlreport.render(f)
        self.assertIn("参考来源原文", doc)
        self.assertNotIn("查看商品页", doc)

    def test_verified_link_ok(self):
        f = self._funnel("https://item.jd.com/100000000001.html")
        v = {"rows": [{"url": f["candidates"][0]["url"], "status": "title_match",
                       "kind": "product", "ok": True, "note": "标题相似度 0.6"}]}
        doc = htmlreport.render(f, verify=v)
        self.assertIn("查看商品页", doc)
        self.assertIn("target=\"_blank\"", doc)

    def test_title_mismatch_blocks(self):
        f = self._funnel("https://item.jd.com/100000000001.html")
        v = {"rows": [{"url": f["candidates"][0]["url"], "status": "title_mismatch",
                       "kind": "product", "ok": False, "note": "页面标题对不上"}]}
        doc = htmlreport.render(f, verify=v)
        self.assertNotIn("target=\"_blank\"", doc)
        self.assertIn("链接不可用", doc)
        self.assertIn("复制名称", doc)


class TestVerifyClassification(unittest.TestCase):
    def test_jd_is_product(self):
        from apa import veriflink
        self.assertEqual(veriflink.classify("https://item.jd.com/123456.html"), "product")

    def test_smzdm_is_source(self):
        from apa import veriflink
        self.assertEqual(veriflink.classify("https://www.smzdm.com/p/1/"), "source")

    def test_unknown_host(self):
        from apa import veriflink
        self.assertEqual(veriflink.classify("https://foo.bar/x"), "unknown")

    def test_offline_id_mismatch_flagged(self):
        from apa import veriflink
        row = veriflink.check_one({"url": "https://item.jd.com/999999.html",
                                   "platform": "jd", "goods_id": "100000000001",
                                   "title": "x"}, online=False)
        self.assertEqual(row["status"], "id_mismatch")
        self.assertFalse(row["ok"])


class TestNoCopyDrift(unittest.TestCase):
    """同一份文件被复制到多个目录，改一处忘另一处——这就是「老毛病反复浮现」的根因。"""

    PAIRS = [
        ("SKILL.md", "scripts/apa/skill/SKILL.md"),
        ("data/taxonomy.json", "scripts/apa/data/taxonomy.json"),
        ("data/funnel.json", "scripts/apa/data/funnel.json"),
        ("scripts/fixtures/funnel_demo.json", "scripts/apa/fixtures/funnel_demo.json"),
        ("scripts/fixtures/reviews_demo.json", "scripts/apa/fixtures/reviews_demo.json"),
    ]

    def test_copies_identical(self):
        root = os.path.dirname(HERE)
        for a, b in self.PAIRS:
            pa, pb = os.path.join(root, a), os.path.join(root, b)
            if not (os.path.exists(pa) and os.path.exists(pb)):
                continue
            with open(pa, "rb") as fa, open(pb, "rb") as fb:
                self.assertEqual(fa.read(), fb.read(), f"{a} 与 {b} 不一致，请同步后再发版")


class TestReportExplainsItself(unittest.TestCase):
    """分数不能是黑盒：必须给理由、给分项、给原始数据。"""

    def _funnel(self):
        return {
            "plan": {"category": "洗地机", "band": {"low": 1500, "high": 2500}},
            "limits": {"profile": "standard"},
            "candidates": [{
                "cid": "jd:1", "title": "某某洗地机 X1", "platform": "jd", "price": 1899,
                "score": 63.0, "goods_id": "100000000001",
                "url": "https://www.smzdm.com/p/1/",
                "sales_text": "近15日售出超1万件", "sales_low": 10000, "review_count": 12088,
                "breakdown": {
                    "sales": {"raw": 10000, "unit": "近15日件", "norm": 0.83, "w": 40},
                    "reviews": {"raw": 12088, "norm": 0.72, "w": 20},
                    "param_fit": {"hits": ["滚刷", "水箱"], "norm": 0.4, "w": 20},
                    "buzz": {"raw": 3, "norm": 0.3, "w": 20},
                },
            }],
        }

    def test_has_reasons_with_numbers(self):
        doc = htmlreport.render(self._funnel())
        self.assertIn("为什么推荐它", doc)
        self.assertIn("1.2 万", doc)
        self.assertIn("命中 2 个关键参数", doc)

    def test_has_dimension_breakdown(self):
        doc = htmlreport.render(self._funnel())
        self.assertIn("得分拆开看", doc)
        self.assertIn("权重 40%", doc)
        self.assertIn("83/100", doc)

    def test_not_called_blackbox_score(self):
        doc = htmlreport.render(self._funnel())
        self.assertIn("推荐指数", doc)
        self.assertNotIn(">综合分<", doc)

    def test_formula_disclosed(self):
        doc = htmlreport.render(self._funnel())
        self.assertIn("销量 40 + 累计评价 20 + 参数命中 20 + 站外热度 20", doc)


class TestDocImplConsistency(unittest.TestCase):
    """SKILL.md 里写了的命令，CLI 必须真的有——这是「说了没修」的自动化守门。"""

    def test_documented_commands_exist(self):
        import re
        from apa import cli
        root = os.path.dirname(HERE)
        with open(os.path.join(root, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        cmds = set(re.findall(r"run\.py\s+([a-z\-]+)", text))
        parser = cli.build_parser()
        try:
            subs = set(parser._subparsers._group_actions[0].choices)
        except Exception:
            subs = set()
        missing = {c for c in cmds if c not in subs}
        self.assertFalse(missing, f"SKILL.md 写了但 CLI 没有：{missing}")


class TestEndToEnd(unittest.TestCase):
    """真跑 CLI：漏斗 → 核验 → HTML，产物必须自洽。"""

    def test_cli_pipeline(self):
        import subprocess
        root = os.path.dirname(HERE)
        run = os.path.join(root, "scripts", "run.py")
        out = tempfile.mkdtemp(prefix="apa-e2e-")
        env = dict(os.environ, APA_HOME=tempfile.mkdtemp(prefix="apa-home-"))

        f = subprocess.run([sys.executable, run, "funnel", "--demo", "--category", "空调",
                            "--budget", "2500-3500", "--out", out],
                           capture_output=True, text=True, env=env, cwd=root)
        self.assertIn(f.returncode, (0, 3), f.stderr[-800:])
        fj = os.path.join(out, "funnel-空调.json")
        self.assertTrue(os.path.exists(fj))

        with open(fj, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertTrue(data.get("synthetic"), "样例数据必须带 synthetic 标记")
        for c in data["candidates"]:
            self.assertIn("goods_id", c)
            self.assertIn("url_kind", c)

        h = subprocess.run([sys.executable, run, "html", "--funnel", fj, "--offline",
                            "--out", os.path.join(out, "report.html")],
                           capture_output=True, text=True, env=env, cwd=root)
        self.assertEqual(h.returncode, 0, h.stderr[-800:])
        doc = open(os.path.join(out, "report.html"), encoding="utf-8").read()
        self.assertNotIn('target="_blank"', doc, "样例数据不该出现任何可点外链")
        self.assertIn("复制名称", doc)
        self.assertIn("推荐指数", doc)
        self.assertIn("为什么推荐它", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
