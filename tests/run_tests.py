"""回归测试：用 stdlib unittest，不引入额外依赖。

跑法：python3 tests/run_tests.py
"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

from apa import aggregate, bootstrap, capability, features, funnel, progress, scoring  # noqa: E402
from apa.models import ItemProfile, Review  # noqa: E402
from apa.normalize import dedupe, normalize_records  # noqa: E402
from apa.report import analyze, render_markdown  # noqa: E402

FIXTURE = os.path.join(HERE, "..", "scripts", "fixtures", "reviews_demo.json")
import json  # noqa: E402


def load_demo() -> list[Review]:
    with open(FIXTURE, encoding="utf-8") as fh:
        payload = json.load(fh)
    return normalize_records(payload["reviews"], platform="jd", sku_id="100012043978", tier="manual")


class TestFeatures(unittest.TestCase):
    def test_jaccard_identity(self):
        a = features.char_ngrams("质量太差了千万别买")
        self.assertEqual(features.jaccard(a, a), 1.0)

    def test_jaccard_disjoint(self):
        a = features.char_ngrams("制冷很快噪音很低")
        b = features.char_ngrams("安装收费不合理")
        self.assertLess(features.jaccard(a, b), 0.2)

    def test_marketing_phrase_hits(self):
        text = "质量很好，物流很快，客服态度好，非常满意，五星好评"
        hits = [p for p in features.MARKETING_PHRASES if p in text]
        self.assertGreaterEqual(len(hits), 4)

    def test_issue_classification(self):
        self.assertEqual(features.classify_issue("外机噪音实测58分贝"), "噪音与震动")
        self.assertEqual(features.classify_issue("内机滴水，排水管有问题"), "性能与功能")
        self.assertEqual(features.classify_issue("客服不处理，报修两次没人来"), "售后与客服")


class TestScoring(unittest.TestCase):
    def test_single_strong_signal_reaches_high(self):
        sc = scoring.score_one({
            "competitor": {"s": 0.85, "evidence": "x"},
            "burst": {"s": 0.70, "evidence": "y"},
        })
        self.assertGreaterEqual(sc["suspicion"], 65)
        self.assertEqual(sc["band"], "high")

    def test_real_signals_discount(self):
        base = scoring.score_one({"template": {"s": 0.60, "evidence": "x"}})
        discounted = scoring.score_one({
            "template": {"s": 0.60, "evidence": "x"},
            "real_signal": {"s": 0.50, "evidence": "带图+细节"},
        })
        self.assertLess(discounted["suspicion"], base["suspicion"])

    def test_score_bounded(self):
        sc = scoring.score_one({k: {"s": 1.0, "evidence": ""} for k in scoring.WEIGHTS})
        self.assertLessEqual(sc["suspicion"], 100.0)
        self.assertGreaterEqual(sc["suspicion"], 0.0)

    def test_empty_features(self):
        self.assertEqual(scoring.score_one({})["band"], "low")


class TestNormalize(unittest.TestCase):
    def test_field_mapping_jd(self):
        rows = [{"id": "1", "content": "还行", "score": 4, "creationTime": "2026-11-01 10:00:00",
                 "nickname": "abc", "usefulVoteCount": 3, "images": []}]
        r = normalize_records(rows, platform="jd")[0]
        self.assertEqual(r.text, "还行")
        self.assertEqual(r.rating, 4.0)
        self.assertTrue(r.created_at.startswith("2026-11-01"))
        self.assertEqual(r.useful_votes, 3)
        self.assertFalse(r.has_image)

    def test_chinese_date(self):
        r = normalize_records([{"id": "1", "content": "x", "creationTime": "2026年3月5日 12:00"}],
                              platform="jd")[0]
        self.assertEqual(r.created_at[:10], "2026-03-05")

    def test_dedupe_keeps_richer(self):
        a = Review(review_id="x", platform="jd", text="短")
        b = Review(review_id="x", platform="jd", text="更长的正文内容", has_image=True)
        out = dedupe([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].text, "更长的正文内容")


class TestAggregate(unittest.TestCase):
    def test_parse_monthly_range(self):
        p = aggregate.parse_monthly("月销10万+")
        self.assertEqual(p["low"], 70000)
        self.assertEqual(p["high"], 130000)
        self.assertIn("非真实销量", p["caliber"])

    def test_parse_monthly_plain(self):
        p = aggregate.parse_monthly("月销2000+")
        self.assertEqual(p["low"], 1400)

    def test_sales_proxy_never_returns_exact(self):
        prof = ItemProfile(sku_id="1", platform="jd", monthly_sales_display="月销5万+",
                           review_count_total=1234)
        sp = aggregate.sales_proxy(prof)
        names = {s["name"] for s in sp["signals"]}
        self.assertIn("累计评价数", names)
        self.assertTrue(any(s.get("low") for s in sp["signals"] if s["name"] == "月销展示值"))

    def test_growth_proxy(self):
        g = aggregate.review_growth_proxy(1000, 1300, 30)
        self.assertEqual(g["delta"], 300)
        self.assertAlmostEqual(g["per_day"], 10.0)

    def test_growth_proxy_rejects_regression(self):
        self.assertIsNone(aggregate.review_growth_proxy(1300, 1000, 30))


class TestPddParsing(unittest.TestCase):
    """pddcli 会把 JSON 混在提示文案里（且常写 stderr），解析必须容错。"""

    def test_payload_extracts_json_from_noise(self):
        from apa.adapters.pddcli import _payload
        raw = 'pddcli：电商浏览器已就绪\n{\n  "ok": false,\n  "error": {"code": "AUTH_REQUIRED"}\n}\n'
        data = _payload(raw)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"]["code"], "AUTH_REQUIRED")

    def test_payload_handles_garbage(self):
        from apa.adapters.pddcli import _payload
        self.assertEqual(_payload("no json here"), {})
        self.assertEqual(_payload("{broken"), {})

    def test_needs_login_default_false(self):
        from apa.adapters.base import AdapterResult
        self.assertFalse(AdapterResult(ok=False, tier="browser").needs_login)


class TestTaxonomy(unittest.TestCase):
    def test_match_by_title(self):
        from apa import taxonomy
        self.assertEqual(taxonomy.match("美的 KFR-35GW 变频空调 1.5匹"), "空调")
        self.assertEqual(taxonomy.match("小米 扫地机器人"), "扫地机器人")
        self.assertIsNone(taxonomy.match("完全无关的一句话"))

    def test_aliases(self):
        from apa import taxonomy
        self.assertIsNotNone(taxonomy.get("挂机"))       # 空调别名
        self.assertIsNotNone(taxonomy.get("洗烘一体"))   # 洗衣机别名

    def test_all_categories_have_meta(self):
        from apa import taxonomy
        for name, spec in taxonomy.categories().items():
            self.assertIn("param_weight", spec, f"{name} 缺 param_weight")
            self.assertIn("critical_issues", spec, f"{name} 缺 critical_issues")
            self.assertGreater(spec["param_weight"], 0)

    def test_focus_marks_critical(self):
        from apa import taxonomy, features
        dims = set(features.ISSUE_DIMENSIONS) | {"其他"}
        for name, spec in taxonomy.categories().items():
            for c in spec["critical_issues"]:
                self.assertIn(c, dims, f"{name} 的 critical_issues 与问题词典不一致: {c}")

    def test_focus_reading(self):
        from apa import taxonomy
        f = taxonomy.focus("空调", [{"issue": "噪音与震动", "count": 2}])
        self.assertTrue(f["hits"][0]["critical"])
        self.assertIn("噪音与震动", f["reading"])


class TestEvaluate(unittest.TestCase):
    def _write(self, rows, path):
        import csv
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["review_id","text","rating","suspicion","band","label"])
            w.writeheader()
            for i,(sc,lab) in enumerate(rows):
                w.writerow({"review_id":f"r{i}","text":"x","rating":1,
                            "suspicion":sc,"band":"high","label":lab})
        return path

    def test_prf_math(self):
        from apa.evaluate import _prf
        m = _prf(tp=8, fp=2, fn=2, tn=88)
        self.assertAlmostEqual(m["precision"], 0.8)
        self.assertAlmostEqual(m["recall"], 0.8)
        self.assertAlmostEqual(m["false_positive_rate"], 2/90, places=4)

    def test_evaluate_picks_safe_threshold(self):
        import tempfile, os
        from apa.evaluate import evaluate_labels
        p = self._write([(90,"1"),(80,"1"),(70,"1"),(85,"0"),(20,"0"),(10,"0")],
                        os.path.join(tempfile.mkdtemp(),"l.csv"))
        r = evaluate_labels(p)
        self.assertNotIn("error", r)
        self.assertEqual(r["n"], 6)
        self.assertLessEqual(r["recommended"]["false_positive_rate"], 0.10)

    def test_evaluate_rejects_single_class(self):
        import tempfile, os
        from apa.evaluate import evaluate_labels
        p = self._write([(90,"1"),(80,"1")], os.path.join(tempfile.mkdtemp(),"l.csv"))
        self.assertIn("error", evaluate_labels(p))


class TestBrowser(unittest.TestCase):
    def test_pick_returns_choice(self):
        from apa import browser
        c = browser.pick("jd")
        self.assertIn(c.form, ("attach", "persistent", "unavailable"))
        self.assertEqual(c.usable, c.form != "unavailable")

    def test_login_cookies_declared(self):
        from apa.browser import LOGIN_COOKIES
        for p in ("jd", "taobao", "pdd"):
            self.assertTrue(LOGIN_COOKIES[p])

    def test_probe_forms_shape(self):
        from apa import browser
        out = browser.probe_forms("jd")
        self.assertIn("picked", out)
        self.assertGreaterEqual(len(out["candidates"]), 2)


class TestCapability(unittest.TestCase):
    def test_login_state_not_counted_as_ready(self):
        caps = capability.detect(network=False)
        jd_browser = next(s for s in caps["ladders"]["jd"]["steps"] if s["tier"] == "browser")
        # 装了 Chrome 不等于能抓京东：登录态无法离线判定
        self.assertFalse(jd_browser["ready"])
        self.assertTrue(jd_browser["state"])

    def test_public_always_ready(self):
        caps = capability.detect()
        for p in ("jd", "taobao"):
            pub = next(s for s in caps["ladders"][p]["steps"] if s["tier"] == "public")
            self.assertTrue(pub["ready"])


class TestEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reviews = load_demo()
        cls.rep = analyze(cls.reviews, ItemProfile(sku_id="100012043978", platform="jd",
                                                   title="某品牌变频空调 1.5匹",
                                                   review_count_total=23817,
                                                   monthly_sales_display="月销2万+"),
                          {"tier": "manual", "quality": 0.5, "degraded": True})

    def test_detects_fake_cluster(self):
        self.assertTrue(self.rep["suspicious_clusters"])
        signals = {c["signal"] for c in self.rep["suspicious_clusters"]}
        self.assertIn("competitor", signals)

    def test_fake_reviews_are_high(self):
        highs = [s for s in self.rep["suspicious_samples"]]
        self.assertGreaterEqual(len(highs), 5)
        self.assertTrue(all(s["suspicion"] >= 65 for s in highs))

    def test_real_negatives_not_flagged(self):
        for r in self.reviews:
            if r.review_id.startswith("real-neg"):
                sc = self.rep
                # 真实差评不应出现在高可疑举证里
                ids = {s["review_id"] for s in self.rep["suspicious_samples"]}
                self.assertNotIn(r.review_id, ids)

    def test_mismatch_excluded_from_issues(self):
        anomaly_ids = {a["review_id"] for a in self.rep["data_anomalies"]}
        self.assertIn("mismatch-01", anomaly_ids)
        for it in self.rep["issues"]:
            self.assertNotIn(it["sample_id"], anomaly_ids)

    def test_no_other_bucket_garbage(self):
        dims = {it["issue"] for it in self.rep["issues"]}
        self.assertNotIn("其他", dims)

    def test_markdown_renders(self):
        md = render_markdown(self.rep)
        self.assertIn("评论尽调报告", md)
        self.assertIn("数据可信度", md)
        self.assertIn("销量代理指标", md)

    def test_handoff_tasks_present(self):
        ids = {t["id"] for t in self.rep["handoff_to_model"]}
        self.assertIn("issue_narrative", ids)
        self.assertIn("fit_judgement", ids)


class TestFunnelParsing(unittest.TestCase):
    def test_budget_range(self):
        self.assertEqual(funnel.parse_budget("2500-3500"), (2500.0, 3500.0))

    def test_budget_k_notation(self):
        lo, hi = funnel.parse_budget("2k~3.5k")
        self.assertEqual((lo, hi), (2000.0, 3500.0))

    def test_budget_upper_only(self):
        self.assertEqual(funnel.parse_budget("3000以下"), (None, 3000.0))

    def test_budget_lower_only(self):
        self.assertEqual(funnel.parse_budget("2500以上"), (2500.0, None))

    def test_budget_empty(self):
        self.assertEqual(funnel.parse_budget(""), (None, None))

    def test_sales_text_two_numbers(self):
        sales, people = funnel.parse_sales_text("1691万人买过 近15日售出超2万件")
        self.assertEqual(sales, 20000)
        self.assertEqual(people, 16910000)

    def test_sales_text_missing(self):
        self.assertEqual(funnel.parse_sales_text(""), (None, None))

    def test_to_int_with_unit(self):
        self.assertEqual(funnel._to_int("10万+"), 100000)
        self.assertEqual(funnel._to_int("23817"), 23817)
        self.assertIsNone(funnel._to_int("暂无"))

    def test_from_raw_infers_platform(self):
        c = funnel.from_raw({
            "title": "小米 KFR-35GW/N1A3 1.5匹",
            "url": "https://mobile.yangkeduo.com/goods.html?goods_id=590445866953",
            "price": "¥2099.0",
        }, "zhidemai")
        self.assertEqual(c.platform, "pdd")
        self.assertEqual(c.price, 2099.0)
        self.assertTrue(c.cid.startswith("pdd:"))


class TestFunnelDedupe(unittest.TestCase):
    def _c(self, cid, title, price, tier="public", source="jd_rank"):
        return funnel.Candidate(cid=cid, title=title, platform=cid.split(":")[0],
                                price=price, tier=tier, sources=[source])

    def test_same_sku_merges_and_keeps_api_price(self):
        a = self._c("jd:100012043978", "美的 KFR-35GW/N8XHC1 1.5匹", 2799.0, "public")
        b = self._c("jd:100012043978", "美的 KFR-35GW/N8XHC1 1.5匹", 2699.0, "api", "zhidemai")
        out = funnel.dedupe([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].price, 2699.0)
        self.assertEqual(set(out[0].sources), {"jd_rank", "zhidemai"})
        self.assertTrue(any("价格不一致" in r for r in out[0].reasons))

    def test_different_model_same_price_stays_two(self):
        a = self._c("jd:100011111111", "美的 KFR-35GW/AAAA 1.5匹", 2799.0)
        b = self._c("jd:100022222222", "美的 KFR-35GW/BBBB 1.5匹", 2799.0)
        self.assertEqual(len(funnel.dedupe([a, b])), 2)


class TestFunnelFilter(unittest.TestCase):
    def setUp(self):
        self.pl = funnel.plan("空调", "2500-3500")

    def test_accessory_dropped(self):
        c = funnel.Candidate(cid="jd:1", title="空调外机支架 不锈钢加厚", platform="jd", price=89.0)
        kept, stats = funnel.coarse_filter([c], self.pl)
        self.assertEqual(kept, [])
        self.assertTrue(any("配件" in k for k in stats))

    def test_over_budget_dropped(self):
        c = funnel.Candidate(cid="jd:2", title="格力 3匹 柜机 空调", platform="jd", price=7899.0)
        kept, stats = funnel.coarse_filter([c], self.pl)
        self.assertEqual(kept, [])
        self.assertIn("超出预算上限", stats)

    def test_category_mismatch_dropped(self):
        c = funnel.Candidate(cid="jd:3", title="净水器 RO 反渗透 600G", platform="jd", price=2999.0)
        kept, stats = funnel.coarse_filter([c], self.pl)
        self.assertEqual(kept, [])
        self.assertIn("类目不符", stats)

    def test_missing_price_kept_with_reason(self):
        c = funnel.Candidate(cid="jd:4", title="美的 1.5匹 变频 空调", platform="jd", price=None)
        kept, _ = funnel.coarse_filter([c], self.pl)
        self.assertEqual(len(kept), 1)
        self.assertTrue(any("缺价格" in r for r in kept[0].reasons))


class TestFunnelScore(unittest.TestCase):
    def test_coverage_reflects_missing_dimensions(self):
        pl = funnel.plan("空调", "2500-3500")
        full = funnel.Candidate(cid="jd:1", title="美的 KFR-35GW 1.5匹 变频 一级能效",
                                platform="jd", price=2799.0, sales_low=20000, review_count=20000)
        thin = funnel.Candidate(cid="jd:2", title="海尔 KFR-35GW 1.5匹 变频 一级能效",
                                platform="jd", price=2599.0)
        funnel.score_all([full, thin], pl)
        self.assertEqual(full.coverage, 0.8)          # 无 buzz，故最高 0.8
        self.assertLess(thin.coverage, full.coverage)
        self.assertIn("sales", full.breakdown)
        self.assertTrue(any("可用维度不足" in r for r in thin.reasons))


class TestFunnelRun(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(HERE, "..", "scripts", "fixtures", "funnel_demo.json"),
                  encoding="utf-8") as fh:
            self.raw = json.load(fh)
        self.pg = progress.Progress(echo=False)

    def test_pipeline_reaches_l4(self):
        res = funnel.run("空调", "2500-3500", raw=self.raw, progress=self.pg)
        self.assertEqual(res["status"], "awaiting_pick")
        self.assertEqual(res["funnel"]["L4_kept"], len(res["candidates"]))
        self.assertGreaterEqual(len(res["candidates"]), 2)
        self.assertLessEqual(len(res["candidates"]), 6)
        self.assertEqual(res["next_action"]["type"], "pick_shortlist")
        self.assertLessEqual(res["funnel"]["L2_kept"], res["funnel"]["L1_merged"])

    def test_mentions_never_become_candidates(self):
        res = funnel.run("空调", "2500-3500", raw=self.raw, progress=self.pg)
        for c in res["candidates"] + res["shortlist"]:
            self.assertNotIn(c["platform"], {"bili", "xhs"})

    def test_every_stage_has_terminal_state(self):
        res = funnel.run("空调", "2500-3500", raw=self.raw, progress=self.pg)
        self.assertEqual(res["trace"]["unfinished"], [])
        states = {s["id"]: s["state"] for s in res["trace"]["stages"]}
        self.assertEqual(states["S1"], "done")
        for sid in ("L0", "L1", "L2", "L3", "L4"):
            self.assertEqual(states[sid], "done")
        self.assertEqual(states["P1"], "wait")

    def test_missing_budget_returns_ask(self):
        res = funnel.run("空调", "", raw=self.raw, progress=self.pg)
        self.assertEqual(res["status"], "needs_input")
        self.assertTrue(res["ask"])
        self.assertIn("预算", res["ask"][0]["q"])
        states = {s["id"]: s["state"] for s in res["trace"]["stages"]}
        self.assertEqual(states["S1"], "fail")

    def test_markdown_has_funnel_table(self):
        res = funnel.run("空调", "2500-3500", raw=self.raw, progress=self.pg)
        md = funnel.render_markdown(res)
        self.assertIn("候选漏斗", md)
        self.assertIn("被筛掉的（可审计）", md)


class TestProgress(unittest.TestCase):
    def test_stage_plan_is_stable(self):
        plan = progress.stage_plan()
        self.assertEqual([s["id"] for s in plan], ["S1", "L0", "L1", "L2", "L3", "L4", "P1"])
        self.assertEqual(plan[0]["index"], 1)

    def test_unfinished_detects_open_stage(self):
        pg = progress.Progress(echo=False)
        pg.begin("L0")
        self.assertEqual(pg.unfinished(), ["L0"])
        pg.end("L0", "ok")
        self.assertEqual(pg.unfinished(), [])

    def test_events_are_sequential(self):
        pg = progress.Progress(echo=False)
        pg.begin("L0")
        pg.info("L0", "x")
        pg.end("L0", "done")
        seqs = [e["seq"] for e in pg.events]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(pg.events[-1]["event"], "done")

    def test_markdown_trace_rows(self):
        pg = progress.Progress(echo=False)
        pg.begin("L0")
        pg.end("L0", "关键词 8 组")
        md = pg.render_markdown()
        self.assertIn("L0 需求解析", md)
        self.assertIn("关键词 8 组", md)


class TestBootstrap(unittest.TestCase):
    def test_marker_valid_for_current_env(self):
        marker = {
            "schema": bootstrap.SCHEMA,
            "ok": True,
            "skill_version": bootstrap.SKILL_VERSION,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "prefix": sys.prefix,
            "packages": {},
        }
        self.assertTrue(bootstrap._marker_valid(marker))

    def test_marker_invalid_on_version_change(self):
        marker = {
            "schema": bootstrap.SCHEMA,
            "ok": True,
            "skill_version": "0.0.0-old",
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "prefix": sys.prefix,
            "packages": {},
        }
        self.assertFalse(bootstrap._marker_valid(marker))

    def test_marker_invalid_when_not_ok(self):
        self.assertFalse(bootstrap._marker_valid({"schema": 1, "ok": False}))

    def test_status_shape(self):
        st = bootstrap.status(fast=True)
        self.assertIn("ready", st)
        self.assertIn("tools", st)
        self.assertIn("system", st)

    def test_install_card_shape(self):
        card = bootstrap.install_card({"tools": {}, "system": {}})
        self.assertEqual(card["type"], "install_card")
        self.assertTrue(card["items"])
        self.assertEqual(len(card["actions"]), 2)


def _discover() -> unittest.TestSuite:
    """把 tests/test_*.py 也一起跑，别让回归测试只活在自己文件里。"""
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromModule(sys.modules[__name__]))
    suite.addTests(loader.discover(HERE, pattern="test_*.py"))
    return suite


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(_discover())
    sys.exit(0 if result.wasSuccessful() else 1)
