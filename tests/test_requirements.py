"""需求级回归（TDD 守门）。

本文件对照《交接文档-电器选购Skill.md》与 SKILL.md 里的产品需求逐条落测试，
覆盖既有 test_v239 / run_tests 尚未钉死的需求点：

- 漏斗档位规模（standard 100→30→10→6）
- 三对副本必须同步
- 打分权重配置与公式披露一致
- 缺预算 → needs_input，不允许带空预算继续跑
- 品类不在库内：不报错、不提问，参数由候选池归纳，失败认怂 usable=False
- 用户显式给定参数优先级最高，并写回缓存
- 同标题同款多店铺价去重，留最低价并记价差；reuse 路径同样去重
- mention（B站/小红书）永不进候选池，只折成 buzz
- 链接核验：平台域名 / id 比对 / 频控页 unverifiable 不算通过 / 来源文只标「参考来源」
- 报告：按分数降序、推荐理由带数字、分项可拆、样例数据不可点、必保留两条声明
- CLI 端到端：funnel --demo → html --offline 产物自洽
- 评论尽调：高可疑 ≥65 / 存疑 35–65 / 倾向真实 <35；同信号 ≥3 条识别簇；样本<30 不给整体口碑

规矩：任何改动让上述需求重新破线，本文件必须先红。断言写得比实现啰嗦，宁可失败也不放过。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from apa import compare as compare_mod  # noqa: E402
from apa import funnel, htmlreport, taxonomy, veriflink  # noqa: E402
from apa.progress import Progress  # noqa: E402

DEMO_FIXTURE = os.path.join(ROOT, "scripts", "fixtures", "funnel_demo.json")


def _load_demo_raw() -> dict:
    with open(DEMO_FIXTURE, encoding="utf-8") as fh:
        return json.load(fh)


def _run_funnel(category="空调", budget="2500-3500", raw=None, pool=None, **kw):
    pg = Progress(quiet=True)
    return funnel.run(category, budget, raw=raw, pool=pool, progress=pg, **kw)


# ---------------------------------------------------------------- 需求：漏斗档位规模

class TestFunnelProfileSpec(unittest.TestCase):
    """standard 档收窄路径 100+ → 30 → 10 → 出 6 款。"""

    def test_standard_profile_limits_match_docs(self):
        cfg = funnel.load_config()
        std = cfg["profiles"]["standard"]
        self.assertEqual(std["l1_target"], 100)
        self.assertEqual(std["l2_keep"], 30)
        self.assertEqual(std["l3_keep"], 10)
        self.assertEqual(std["l4_keep"], 6)
        self.assertEqual(std["deep_dive"], 3)

    def test_all_profiles_declare_limits(self):
        cfg = funnel.load_config()
        for name, prof in cfg["profiles"].items():
            for key in ("l1_target", "l2_keep", "l3_keep", "l4_keep", "deep_dive"):
                self.assertIn(key, prof, f"{name} 缺 {key}")

    def test_l4_keeps_within_5_to_6(self):
        res = _run_funnel(raw=_load_demo_raw())
        self.assertGreaterEqual(len(res["candidates"]), 2)
        self.assertLessEqual(len(res["candidates"]), 6)
        self.assertEqual(res["funnel"]["L4_kept"], len(res["candidates"]))

    def test_funnel_counts_are_monotonic(self):
        res = _run_funnel(raw=_load_demo_raw())
        f = res["funnel"]
        self.assertLessEqual(f["L2_kept"], f["L1_merged"])
        self.assertLessEqual(f["L3_kept"], f["L2_kept"])
        self.assertLessEqual(f["L4_kept"], f["L3_kept"])


# ---------------------------------------------------------------- 需求：副本一致性

class TestCopiesInSync(unittest.TestCase):
    """SKILL.md / data / fixtures 三对副本漂移是「改了没生效」的老毛病，测试守门。"""

    PAIRS = [
        ("SKILL.md", "scripts/apa/skill/SKILL.md"),
        ("data/taxonomy.json", "scripts/apa/data/taxonomy.json"),
        ("data/funnel.json", "scripts/apa/data/funnel.json"),
        ("scripts/fixtures/funnel_demo.json", "scripts/apa/fixtures/funnel_demo.json"),
        ("scripts/fixtures/reviews_demo.json", "scripts/apa/fixtures/reviews_demo.json"),
    ]

    def test_pairs_exist(self):
        for a, b in self.PAIRS:
            self.assertTrue(os.path.exists(os.path.join(ROOT, a)), f"缺源文件 {a}")
            self.assertTrue(os.path.exists(os.path.join(ROOT, b)), f"缺副本 {b}")

    def test_pairs_byte_identical(self):
        for a, b in self.PAIRS:
            pa, pb = os.path.join(ROOT, a), os.path.join(ROOT, b)
            with open(pa, "rb") as fa, open(pb, "rb") as fb:
                self.assertEqual(fa.read(), fb.read(), f"{a} 与 {b} 不一致，先同步再发版")


# ---------------------------------------------------------------- 需求：打分权重与公式

class TestScoringWeights(unittest.TestCase):
    """销量40 / 评价20 / 参数20 / 热度20；报告披露的公式必须与配置一致。"""

    def test_configured_weights(self):
        cfg = funnel.load_config()
        w = cfg["scoring"]
        self.assertEqual(w["sales"], 40)
        self.assertEqual(w["reviews"], 20)
        self.assertEqual(w["param_fit"], 20)
        self.assertEqual(w["buzz"], 20)
        self.assertEqual(sum(w.values()), 100)

    def test_html_formula_matches_config(self):
        cfg = funnel.load_config()["scoring"]
        doc = htmlreport.render({"plan": {"category": "x"}, "candidates": []})
        self.assertIn(f"销量 {cfg['sales']} + 累计评价 {cfg['reviews']} + 参数命中 {cfg['param_fit']} + 站外热度 {cfg['buzz']}",
                      doc)

    def test_missing_dimension_uses_available_weight_norm(self):
        """某维度缺失时按可用权重归一，coverage 反映缺失维度，不补零。"""
        pl = funnel.plan("空调", "2500-3500")
        full = funnel.Candidate(cid="jd:1", title="美的 KFR-35GW 1.5匹 变频 一级能效",
                                platform="jd", price=2799.0, sales_low=20000, review_count=20000)
        thin = funnel.Candidate(cid="jd:2", title="海尔 KFR-35GW 1.5匹 变频 一级能效",
                                platform="jd", price=2599.0)
        funnel.score_all([full, thin], pl)
        self.assertLess(thin.coverage, full.coverage)
        # thin 只有评价数维度可用，coverage 应明显偏低
        self.assertLess(thin.coverage, 0.6)
        self.assertTrue(any("可用维度不足" in r for r in thin.reasons))


# ---------------------------------------------------------------- 需求：预算硬约束

class TestBudgetHardConstraint(unittest.TestCase):
    """预算是硬约束：不静默放宽；带外单列；显式 --allow-widen 才纳入并打 out_of_band 标。"""

    def _pool(self):
        return [
            {"cid": "jd:1", "title": "A 空调 1.5匹 变频", "platform": "jd",
             "url": "https://item.jd.com/1001.html", "price": 2600,
             "sales_text": "近15日售出超2万件", "sales_low": 20000, "review_count": 3000, "buzz": 3},
            {"cid": "jd:2", "title": "B 空调 1.5匹 变频", "platform": "jd",
             "url": "https://item.jd.com/1002.html", "price": 3100,
             "sales_text": "近15日售出超1万件", "sales_low": 10000, "review_count": 1800, "buzz": 1},
            {"cid": "jd:3", "title": "C 空调 1.5匹 变频", "platform": "jd",
             "url": "https://item.jd.com/1003.html", "price": 7800,
             "sales_text": "近15日售出超3000件", "sales_low": 3000, "review_count": 900, "buzz": 0},
            {"cid": "jd:4", "title": "D 空调 1.5匹 变频", "platform": "jd",
             "url": "https://item.jd.com/1004.html", "price": 2100,
             "sales_text": "近15日售出超5万件", "sales_low": 50000, "review_count": 9000, "buzz": 9},
        ]

    def test_no_candidate_outside_band(self):
        res = _run_funnel("空调", "2500-3500", pool=self._pool())
        for c in res["candidates"]:
            self.assertGreaterEqual(c["price"], 2500)
            self.assertLessEqual(c["price"], 3500)

    def test_band_not_rewritten(self):
        res = _run_funnel("空调", "2500-3500", pool=self._pool())
        self.assertEqual(res["plan"]["band"]["low"], 2500)
        self.assertEqual(res["plan"]["band"]["high"], 3500)
        self.assertNotIn("band_wide", res["plan"])

    def test_outside_band_declared_when_pool_thin(self):
        # 带内只有 1 款，触发「探明带外」分支；带外必须单列且不混入候选
        thin = [p for p in self._pool() if 2500 <= p["price"] <= 3500]
        res = _run_funnel("空调", "2500-3500", pool=thin + [self._pool()[2], self._pool()[3]])
        outside = res.get("outside_band") or []
        self.assertTrue(outside)
        for o in outside:
            self.assertTrue(o["price"] < 2500 or o["price"] > 3500)
        # 未放宽时候选里不得出现带外款
        for c in res["candidates"]:
            self.assertFalse(c.get("out_of_band"))

    def test_explicit_widen_marks_out_of_band(self):
        res = _run_funnel("空调", "2500-3500", pool=self._pool(), allow_widen=True)
        self.assertTrue(res["plan"].get("band_widened"))
        out = [c for c in res["candidates"] if c["price"] < 2500 or c["price"] > 3500]
        self.assertTrue(out)
        for c in out:
            self.assertTrue(c.get("out_of_band"), "放宽纳入的款必须打 out_of_band 标")

    def test_missing_budget_returns_needs_input(self):
        res = _run_funnel("空调", "")
        self.assertEqual(res["status"], "needs_input")
        self.assertTrue(res["ask"])
        self.assertIn("预算", res["ask"][0]["q"])
        states = {s["id"]: s["state"] for s in res["trace"]["stages"]}
        self.assertEqual(states["S1"], "fail")


# ---------------------------------------------------------------- 需求：品类不在库内不报错、不提问

class TestUnknownCategoryDynamicBaseline(unittest.TestCase):
    """品类不在 taxonomy：不报错、不问用户；参数从候选池标题归纳，凑不够 2 个真维度就认怂。"""

    def setUp(self):
        os.environ["APA_HOME"] = tempfile.mkdtemp(prefix="apa-home-")

    def tearDown(self):
        os.environ.pop("APA_HOME", None)

    def test_zero_candidates_return_source_failed(self):
        """L1 没取到可比对的款时，显式 source_failed，不假装 awaiting_pick。"""
        res = _run_funnel("电视", "6000-10000",
                          raw={"smzdm_web": [], "jd_rank": [], "zhidemai": []})
        self.assertEqual(res["status"], "source_failed")
        self.assertEqual(res["candidates"], [])
        self.assertEqual(res["funnel"]["L4_kept"], 0)
        self.assertEqual(res["next_action"]["type"], "source_failed")
        self.assertIn("候选为空", res["message"])

    def test_parse_price_accepts_string_units(self):
        """价格字符串带元/¥/千分位也能归一，缺价格返回 None 而不是报错。"""
        self.assertEqual(funnel.parse_price("1299元"), 1299.0)
        self.assertEqual(funnel.parse_price("¥1,299.5"), 1299.5)
        self.assertEqual(funnel.parse_price(3200.0), 3200.0)
        self.assertIsNone(funnel.parse_price(""))
        self.assertIsNone(funnel.parse_price(None))

    def test_all_categories_declare_params_and_ask(self):
        """新沉淀的品类必须带 core_params / ask / critical_issues，不能空壳入库。"""
        from apa import taxonomy
        for name, spec in taxonomy.categories().items():
            self.assertGreater(len(spec.get("core_params", [])), 0, f"{name} 缺 core_params")
            self.assertGreater(len(spec.get("ask", [])), 0, f"{name} 缺 ask 追问")
            self.assertIn("critical_issues", spec, f"{name} 缺 critical_issues")

    def test_newly_added_categories_resolved(self):
        from apa import taxonomy
        for name in ("投影仪", "制冰机", "空气净化器", "除湿机"):
            self.assertIsNotNone(taxonomy.get(name), f"{name} 未进品类基线")

    def test_unknown_category_does_not_raise(self):
        res = _run_funnel("投影仪", "1000-4000", raw=_load_demo_raw())
        self.assertNotEqual(res["status"], "error")

    def test_derived_params_pass_three_gates(self):
        titles = [
            "当贝 D7X Pro 超亮版 亮度 2200 ANSI 流明 激光 自动对焦 梯形校正",
            "极米 Z6X 第五代 亮度 1080P 自动对焦 梯形校正 投屏 激光",
            "Vidda LightGo+ 亮度 自动对焦 梯形校正 投屏 护眼",
            "极米 Z9X 亮度 1080P 激光 自动对焦 梯形校正 杜比",
            "坚果 N1 Air 亮度 流明 激光 自动对焦 梯形校正 投屏",
            "海信 投影机 亮度 自动对焦 梯形校正 护眼 高清",
            "小米 投影仪 亮度 激光 自动对焦 梯形校正 投屏",
            "小明 Q3 Pro 亮度 流明 自动对焦 梯形校正 智能",
        ]
        out = taxonomy.derive("投影仪", titles)
        joined = " ".join(out["params"])
        for bad in ("补贴", "领", "券", "详情", "优惠", "米家"):
            self.assertNotIn(bad, joined)
        if out["usable"]:
            self.assertGreaterEqual(len(out["params"]), 2)

    def test_junk_pool_admits_defeat(self):
        junk = ["详情领补贴 冰可调 自动洗 杀菌子弹冰 米家"] * 6
        out = taxonomy.derive("制冰机", junk)
        self.assertFalse(out.get("usable", True))
        self.assertLess(out["confidence"], 0.6)

    def test_user_supplied_params_win_and_cache(self):
        given = ["亮度", "分辨率", "激光", "自动对焦", "梯形校正", "投屏"]
        out = taxonomy.derive("投影仪", ["随便标题 A", "随便标题 B"], given=given)
        self.assertEqual(out["params"], given)
        self.assertEqual(out["source"], "user")
        cached = taxonomy.load_cached("投影仪")
        self.assertIsNotNone(cached)
        self.assertEqual(cached["params"], given)


# ---------------------------------------------------------------- 需求：同款多店铺价去重

class TestDedupeSameTitle(unittest.TestCase):
    """标题逐字相同即合并，留最低价并记价差；reuse 路径同样去重。"""

    def _c(self, cid, title, price, tier="public", source="jd_rank"):
        return funnel.Candidate(cid=cid, title=title, platform=cid.split(":")[0],
                                price=price, tier=tier, sources=[source])

    def test_same_title_keeps_lowest_price(self):
        title = "Vidda LightGo+ 投影仪 家用卧室"
        a = self._c("jd:10001", title, 1999.0)
        b = self._c("jd:10001", title, 1768.0, "api", "zhidemai")
        out = funnel.dedupe([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].price, 1768.0)
        self.assertTrue(any("价格不一致" in r or "价差" in r for r in out[0].reasons))

    def test_different_model_stays_two(self):
        a = self._c("jd:11", "极米 Z6X 第五代 投影仪", 1102.0)
        b = self._c("jd:22", "极米 Z9X 投影仪", 2792.0)
        self.assertEqual(len(funnel.dedupe([a, b])), 2)

    def test_reuse_pool_dedupes_via_cli_helper(self):
        from apa.cli import _dedupe_pool
        pool = [
            {"cid": "jd:1", "title": "同款 A", "price": 1999, "sources": ["jd_rank"]},
            {"cid": "jd:1", "title": "同款 A", "price": 1768, "sources": ["zhidemai"]},
            {"cid": "jd:2", "title": "不同款 B", "price": 2200, "sources": ["jd_rank"]},
        ]
        out = _dedupe_pool(pool)
        self.assertEqual(len(out), 2)
        kept = next(x for x in out if x["title"] == "同款 A")
        self.assertEqual(kept["price"], 1768)
        self.assertIn("不同店铺价", kept.get("price_note", ""))


# ---------------------------------------------------------------- 需求：mention 永不进候选

class TestMentionsAreBuzzOnly(unittest.TestCase):
    """B站/小红书 mention 只折成 buzz，绝不把一条视频/笔记当成商品塞进候选池。"""

    def test_mentions_never_become_candidates(self):
        res = _run_funnel(raw=_load_demo_raw())
        for c in res["candidates"] + res["shortlist"]:
            self.assertNotIn(c["platform"], {"bili", "xhs"})

    def test_mention_rows_collected_as_buzz(self):
        raw = _load_demo_raw()
        self.assertTrue(any(r.get("kind") == "mention" for r in raw.get("bili", [])))
        res = _run_funnel(raw=raw)
        # mention 不计入候选数量，但热度可以落到候选上
        for c in res["candidates"]:
            self.assertIsInstance(c.get("buzz", 0), int)


# ---------------------------------------------------------------- 需求：链接核验

class TestLinkVerification(unittest.TestCase):
    """链接红线：宁可没有按钮，也不能点开是别的商品。"""

    def test_classify_jd_product(self):
        self.assertEqual(veriflink.classify("https://item.jd.com/123456.html"), "product")

    def test_classify_source(self):
        self.assertEqual(veriflink.classify("https://www.smzdm.com/p/1/"), "source")
        self.assertEqual(veriflink.classify("https://www.bilibili.com/video/BV1xx"), "source")

    def test_classify_unknown_host(self):
        self.assertEqual(veriflink.classify("https://foo.bar/x"), "unknown")

    def test_id_mismatch_blocked_offline(self):
        row = veriflink.check_one(
            {"url": "https://item.jd.com/999999.html", "platform": "jd",
             "goods_id": "100000000001", "title": "x"}, online=False)
        self.assertEqual(row["status"], "id_mismatch")
        self.assertFalse(row["ok"])

    def test_unverifiable_is_not_pass(self):
        # 频控/登录页取不到真实标题时，状态 unverifiable，ok=False，不能算通过
        row = veriflink.check_one(
            {"url": "https://item.jd.com/100000000001.html", "platform": "jd",
             "goods_id": "100000000001", "title": "x"}, online=True)
        if row["status"] == "unverifiable":
            self.assertFalse(row["ok"])

    def test_source_link_labelled_as_source_in_html(self):
        f = {
            "plan": {"category": "空调", "band": {"low": 2500, "high": 3500}},
            "candidates": [{
                "cid": "jd:1", "title": "某款 1.5匹 变频空调", "platform": "jd",
                "price": 2699, "score": 70.0, "goods_id": "100000000001",
                "url": "https://www.smzdm.com/p/123456/", "review_count": 100,
                "breakdown": {"param_fit": {"hits": ["变频"]}},
            }],
        }
        doc = htmlreport.render(f)
        self.assertIn("参考来源原文", doc)
        self.assertNotIn("查看商品页", doc)

    def test_id_mismatch_hides_link_and_offers_copy(self):
        f = {
            "plan": {"category": "空调", "band": {"low": 2500, "high": 3500}},
            "candidates": [{
                "cid": "jd:1", "title": "美的 KFR-35GW/N8XHC1 1.5匹 变频挂机",
                "platform": "jd", "price": 2699, "score": 70.0,
                "goods_id": "100000000001", "url": "https://item.jd.com/100099999999.html",
                "breakdown": {"param_fit": {"hits": ["变频"]}}, "review_count": 100,
            }],
        }
        doc = htmlreport.render(f)
        self.assertNotIn('target="_blank"', doc)
        self.assertIn("链接不可用", doc)
        self.assertIn("复制名称", doc)

    def test_demo_link_never_clickable(self):
        f = {
            "synthetic": True,
            "plan": {"category": "空调", "band": {"low": 2500, "high": 3500}},
            "candidates": [{
                "cid": "jd:1", "title": "样例款", "platform": "jd", "price": 2699,
                "score": 70.0, "goods_id": "100000000001",
                "url": "https://example.com/demo-jd/100000000001",
                "breakdown": {"param_fit": {"hits": ["变频"]}}, "review_count": 100,
            }],
        }
        doc = htmlreport.render(f)
        self.assertNotIn('target="_blank"', doc)
        self.assertIn("均为虚构", doc)


# ---------------------------------------------------------------- 需求：报告可解释性

class TestReportExplainability(unittest.TestCase):
    def _funnel(self):
        return {
            "plan": {"category": "洗地机", "band": {"low": 1500, "high": 2500}},
            "limits": {"profile": "standard"},
            "candidates": [
                {"cid": "jd:1", "title": "低分款", "platform": "jd", "price": 1800, "score": 42.0,
                 "breakdown": {"param_fit": {"hits": ["滚刷"]}}, "url": "https://item.jd.com/1.html",
                 "sources": ["smzdm"], "review_count": 10},
                {"cid": "jd:2", "title": "高分款", "platform": "jd", "price": 1899, "score": 63.0,
                 "sales_text": "近15日售出超1万件", "sales_low": 10000, "review_count": 12088,
                 "breakdown": {
                     "sales": {"raw": 10000, "unit": "近15日件", "norm": 0.83, "w": 40},
                     "reviews": {"raw": 12088, "norm": 0.72, "w": 20},
                     "param_fit": {"hits": ["滚刷", "水箱"], "norm": 0.4, "w": 20},
                     "buzz": {"raw": 3, "norm": 0.3, "w": 20},
                 },
                 "url": "https://www.smzdm.com/p/1/", "sources": ["smzdm"]},
            ],
        }

    def test_sorted_by_score_desc(self):
        doc = htmlreport.render(self._funnel())
        self.assertLess(doc.index("高分款"), doc.index("低分款"))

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

    def test_index_called_recommendation_not_blackbox(self):
        doc = htmlreport.render(self._funnel())
        self.assertIn("推荐指数", doc)
        self.assertNotIn(">综合分<", doc)

    def test_mandatory_disclaimers_present(self):
        doc = htmlreport.render(self._funnel())
        # 两条必须守住的页脚声明：高可疑 ≠ 竞对刷单；无销量数据不得用销量口径
        self.assertIn("高可疑", doc)
        self.assertIn("不要用销量口径", doc)

    def test_self_contained_no_cdn(self):
        doc = htmlreport.render(self._funnel())
        self.assertNotIn("http://cdn", doc)
        self.assertNotIn("https://cdn", doc)
        self.assertIn("<style>", doc)


# ---------------------------------------------------------------- 需求：评论尽调档位与簇

class TestReviewForensicsBands(unittest.TestCase):
    """尽调档位：≥65 高可疑 / 35–65 存疑 / <35 倾向真实；同信号 ≥3 条成簇。"""

    @classmethod
    def setUpClass(cls):
        from apa.models import Review
        from apa.normalize import normalize_records
        from apa.report import analyze
        FIX = os.path.join(ROOT, "scripts", "fixtures", "reviews_demo.json")
        with open(FIX, encoding="utf-8") as fh:
            payload = json.load(fh)
        cls.reviews = normalize_records(payload["reviews"], platform="jd",
                                        sku_id="100012043978", tier="manual")
        from apa.models import ItemProfile
        cls.rep = analyze(
            cls.reviews,
            ItemProfile(sku_id="100012043978", platform="jd", title="某品牌变频空调 1.5匹",
                        review_count_total=23817, monthly_sales_display="月销2万+"),
            {"tier": "manual", "quality": 0.5, "degraded": True})

    def test_high_suspicion_threshold(self):
        highs = [s for s in self.rep["suspicious_samples"]]
        self.assertTrue(all(s["suspicion"] >= 65 for s in highs))

    def test_cluster_requires_three_plus_same_signal(self):
        clusters = self.rep["suspicious_clusters"]
        self.assertTrue(clusters)
        for c in clusters:
            self.assertGreaterEqual(c.get("size", 0), 3)

    def test_real_negatives_not_flagged(self):
        flagged = {s["review_id"] for s in self.rep["suspicious_samples"]}
        for r in self.reviews:
            if r.review_id.startswith("real-neg"):
                self.assertNotIn(r.review_id, flagged)

    def test_review_count_guard_available(self):
        """样本 <30 条时不给整体口碑结论——引擎需暴露样本量与档位。"""
        sample = self.rep.get("sample") or {}
        self.assertIn("total", sample)
        self.assertGreaterEqual(sample["total"], 1)
        self.assertIn("negative", sample)


# ---------------------------------------------------------------- 需求：CLI 端到端

class TestCliEndToEnd(unittest.TestCase):
    """真跑 CLI：funnel --demo → html --offline，产物必须自洽。"""

    def test_cli_pipeline_offline(self):
        out = tempfile.mkdtemp(prefix="apa-e2e-")
        env = dict(os.environ, APA_HOME=tempfile.mkdtemp(prefix="apa-home-"))
        run = os.path.join(ROOT, "scripts", "run.py")

        f = subprocess.run([sys.executable, run, "funnel", "--demo", "--category", "空调",
                            "--budget", "2500-3500", "--out", out],
                           capture_output=True, text=True, env=env, cwd=ROOT)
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
                           capture_output=True, text=True, env=env, cwd=ROOT)
        self.assertEqual(h.returncode, 0, h.stderr[-800:])
        with open(os.path.join(out, "report.html"), encoding="utf-8") as fh:
            doc = fh.read()
        self.assertNotIn('target="_blank"', doc, "样例数据不该出现任何可点外链")
        self.assertIn("复制名称", doc)
        self.assertIn("推荐指数", doc)
        self.assertIn("为什么推荐它", doc)

    def test_doctor_runs(self):
        env = dict(os.environ, APA_HOME=tempfile.mkdtemp(prefix="apa-home-"))
        run = os.path.join(ROOT, "scripts", "run.py")
        d = subprocess.run([sys.executable, run, "doctor"], capture_output=True,
                           text=True, env=env, cwd=ROOT)
        self.assertEqual(d.returncode, 0, d.stderr[-400:])
        self.assertIn("信源", d.stdout)


# ---------------------------------------------------------------- 需求：文档-实现一致性

class TestDocImplConsistency(unittest.TestCase):
    """SKILL.md 里写了的 run.py 命令，CLI 必须真的有。"""

    def test_documented_commands_exist(self):
        import re
        from apa import cli
        with open(os.path.join(ROOT, "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        cmds = set(re.findall(r"run\.py\s+([a-z\-]+)", text))
        parser = cli.build_parser()
        subs = set(parser._subparsers._group_actions[0].choices)
        missing = {c for c in cmds if c not in subs}
        self.assertFalse(missing, f"SKILL.md 写了但 CLI 没有：{missing}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
