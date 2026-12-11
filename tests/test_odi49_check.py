# -*- coding: utf-8 -*-
"""odi49-check 单元测试。运行：python -m unittest discover -s tests -v"""
import csv
import json
import os
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import odi49_check as oc
from rules_text import RULES

TODAY = date(2026, 12, 11)
CTX = {"today": TODAY, "usd_cny": 7.10, "annual_deadline": oc.next_annual_deadline(TODAY)}

INV_INDIV = {"type": "individual", "province": "浙江省", "residence_province": "广东省", "residence_proof": True}
INV_INDIV_NOPROOF = {"type": "individual", "province": "浙江省", "residence_province": "广东省", "residence_proof": False}


def act(**kw):
    base = {
        "id": "X1", "desc": "测试动作", "kind": "new", "via": "direct",
        "date": "2027-01-15", "cn_amount_usd": 50000, "status": "planned",
        "sensitive_place": False, "sensitive_industry": False,
    }
    base.update(kw)
    return base


def run(a, inv=None):
    return oc.evaluate_action(a, inv or INV_INDIV, CTX)


def codes(findings):
    return [f["code"] for f in findings]


def levels(findings):
    return [f["level"] for f in findings]


class TestWorkdays(unittest.TestCase):
    def test_back_14_workdays_from_friday(self):
        # 2027-01-15（周五）往前推14个工作日 = 2026-12-28（周一），跨两个周末
        self.assertEqual(oc.add_workdays(date(2027, 1, 15), -14), date(2026, 12, 28))

    def test_back_10_workdays_crosses_weekend(self):
        # 2027-03-01（周一）往前推10个工作日 = 2027-02-15（周一）
        self.assertEqual(oc.add_workdays(date(2027, 3, 1), -10), date(2027, 2, 15))

    def test_forward_10_workdays(self):
        # 2027-02-01（周一）往后推10个工作日 = 2027-02-15（周一）
        self.assertEqual(oc.add_workdays(date(2027, 2, 1), 10), date(2027, 2, 15))

    def test_result_never_weekend_when_starting_weekday(self):
        d = date(2027, 5, 12)  # 周三
        for n in (-85, -30, -14, -10, -7, 7, 10, 20, 30):
            r = oc.add_workdays(d, n)
            self.assertLess(r.weekday(), 5, "n={} 结果落在周末".format(n))

    def test_back_90_workdays_for_approval(self):
        # 核准倒推公式 20+10+60 = 90 个工作日
        self.assertEqual(oc.add_workdays(date(2027, 4, 1), -(20 + 10 + 60)),
                         date(2026, 11, 26))

    def test_add_years_leap_day(self):
        self.assertEqual(oc.add_years(date(2028, 2, 29), 2), date(2030, 2, 28))
        self.assertEqual(oc.add_years(date(2026, 12, 10), 2), date(2028, 12, 10))


class TestAnnualDeadline(unittest.TestCase):
    def test_june30_same_day_still_this_year(self):
        self.assertEqual(oc.next_annual_deadline(date(2027, 6, 30)), date(2027, 6, 30))

    def test_july1_next_year(self):
        self.assertEqual(oc.next_annual_deadline(date(2027, 7, 1)), date(2028, 6, 30))

    def test_before_june30(self):
        self.assertEqual(oc.next_annual_deadline(date(2027, 6, 29)), date(2027, 6, 30))
        self.assertEqual(oc.next_annual_deadline(date(2027, 1, 1)), date(2027, 6, 30))


class TestGate(unittest.TestCase):
    def test_before_effective_gated(self):
        fs = run(act(date="2026-11-30"))
        self.assertIn("GATE_EFFECTIVE", codes(fs))
        self.assertNotIn("FILING", codes(fs))
        self.assertNotIn("REINVEST", codes(fs))
        self.assertNotIn("SENSITIVE", codes(fs))

    def test_effective_day_not_gated(self):
        fs = run(act(date="2026-12-01"))
        self.assertNotIn("GATE_EFFECTIVE", codes(fs))
        self.assertIn("FILING", codes(fs))

    def test_between_july_and_december_mentions_837(self):
        fs = run(act(date="2026-09-15"))
        self.assertIn("GATE_837", codes(fs))

    def test_existing_kind_gated_even_after_effective(self):
        fs = run(act(kind="existing", date="2027-06-01"))
        self.assertIn("GATE_EFFECTIVE", codes(fs))
        self.assertNotIn("FILING", codes(fs))

    def test_gated_still_gets_annual_stock_check(self):
        fs = run(act(kind="existing", date="2025-06-01", status="done", cn_amount_usd=50000))
        self.assertIn("ANNUAL_GUIDE", codes(fs))
        self.assertEqual([f["level"] for f in fs if f["code"] == "ANNUAL_GUIDE"], ["check"])


class TestFilingAuthority(unittest.TestCase):
    def test_individual_with_proof_offers_both(self):
        auth, fell = oc.filing_authority(INV_INDIV, 50000)
        self.assertIn("户籍所在地", auth)
        self.assertIn("广东省", auth)
        self.assertFalse(fell)

    def test_individual_without_proof_falls_back_to_household(self):
        auth, fell = oc.filing_authority(INV_INDIV_NOPROOF, 50000)
        self.assertTrue(fell)
        self.assertIn("浙江省", auth)
        self.assertNotIn("经常居住地）申报", auth)

    def test_local_enterprise_300m_boundary_equal_goes_to_ndrc(self):
        inv = {"type": "local_enterprise", "province": "江苏省"}
        auth, _ = oc.filing_authority(inv, 300_000_000)
        self.assertEqual(auth, oc.CN)
        auth2, _ = oc.filing_authority(inv, 299_999_999)
        self.assertIn("江苏省", auth2)

    def test_central_enterprise_always_ndrc(self):
        inv = {"type": "central_enterprise", "province": ""}
        auth, _ = oc.filing_authority(inv, 1000)
        self.assertEqual(auth, oc.CN)

    def test_other_org_follows_enterprise(self):
        inv = {"type": "other_org", "province": "山东省"}
        auth, _ = oc.filing_authority(inv, 299_999_999)
        self.assertIn("山东省", auth)
        auth2, _ = oc.filing_authority(inv, 300_000_000)
        self.assertEqual(auth2, oc.CN)

    def test_no_proof_emits_mat_residence_reference(self):
        fs = run(act(), inv=INV_INDIV_NOPROOF)
        filing = [f for f in fs if f["code"] == "FILING"][0]
        self.assertIn("投资者无法证明经常居住地的，应当向户籍所在地", filing["what"])
        self.assertIn("MAT_RESIDENCE", codes(fs))


class TestSensitive(unittest.TestCase):
    def test_sensitive_place_requires_approval_by_ndrc(self):
        fs = run(act(sensitive_place=True, date="2027-04-01"))
        appr = [f for f in fs if f["code"] == "SENSITIVE"]
        self.assertEqual(len(appr), 1)
        self.assertEqual(appr[0]["level"], "must")
        self.assertIn("国家发展改革委", appr[0]["what"])
        self.assertEqual(appr[0]["deadline"], "2026-11-26")  # 2027-04-01 − 90 个工作日
        self.assertNotIn("FILING", codes(fs))

    def test_sensitive_industry_also_approval(self):
        fs = run(act(sensitive_industry=True))
        self.assertIn("SENSITIVE", codes(fs))

    def test_sensitive_via_controlled_still_approval(self):
        fs = run(act(kind="reinvest", via="controlled_offshore", sensitive_place=True, date="2027-04-01"))
        self.assertIn("SENSITIVE", codes(fs))
        self.assertNotIn("REINVEST", codes(fs))


class TestReinvest(unittest.TestCase):
    def test_reinvest_report_deadline_10_workdays(self):
        fs = run(act(kind="reinvest", via="controlled_offshore", date="2027-03-01"))
        r = [f for f in fs if f["code"] == "REINVEST"][0]
        self.assertEqual(r["deadline"], "2027-02-15")
        self.assertNotIn("FILING", codes(fs))

    def test_round_trip_same_report(self):
        fs = run(act(kind="round_trip", date="2027-03-01"))
        r = [f for f in fs if f["code"] == "REINVEST"][0]
        self.assertIn("返程投资", r["what"])

    def test_offshore_earnings_note(self):
        fs = run(act(kind="reinvest", date="2027-03-01", funding="offshore_earnings"))
        r = [f for f in fs if f["code"] == "SCOPE_INVESTOR"][0]
        self.assertIn("境外赚的钱再投资照样要报告", r["what"])
        self.assertIn("投资者在境外再投资的，属于本办法所称对外投资", r["quote"])


class TestFinancialMarket(unittest.TestCase):
    def fm(self, before, after, control=False):
        return run(act(kind="financial_market", date="2026-12-20",
                       stake_before_pct=before, stake_after_pct=after, control_after=control))

    def test_small_stake_exempt(self):
        fs = self.fm(0, 0.01)
        self.assertIn("FM_EXEMPT", codes(fs))
        self.assertNotIn("FILING", codes(fs))
        self.assertNotIn("REINVEST", codes(fs))

    def test_exemption_carries_check_on_deng_hao(self):
        fs = self.fm(0, 0.01)
        checks = [f for f in fs if f["level"] == "check" and f["code"] == "FM_EXEMPT"]
        self.assertEqual(len(checks), 1)
        self.assertIn("“等”", checks[0]["what"])

    def test_9_to_10_triggers(self):
        fs = self.fm(9, 10)
        self.assertIn("FILING", codes(fs))  # 直接投资 → 按普通对外投资备案

    def test_10_to_15_does_not_trigger(self):
        fs = self.fm(10, 15)
        self.assertIn("FM_EXEMPT", codes(fs))
        self.assertNotIn("FILING", codes(fs))

    def test_15_to_20_triggers(self):
        fs = self.fm(15, 20)
        self.assertIn("FILING", codes(fs))

    def test_control_after_triggers(self):
        fs = self.fm(0, 0.01, control=True)
        self.assertIn("FILING", codes(fs))


class TestChange(unittest.TestCase):
    def change_findings(self, filed, actual):
        fs = run(act(cn_amount_usd=actual, filed_amount_usd=filed, doc_type="备案", doc_date="2026-12-10"))
        return [f for f in fs if f["code"] == "CHANGE"]

    def test_equal_20pct_triggers(self):
        self.assertEqual(len(self.change_findings(100000, 120000)), 1)

    def test_below_20pct_no_trigger(self):
        self.assertEqual(len(self.change_findings(100000, 119999)), 0)

    def test_absolute_100m_triggers_even_under_20pct(self):
        # 差 1 亿美元但不足 20%
        self.assertEqual(len(self.change_findings(1_000_000_000, 1_100_000_000)), 1)

    def test_decrease_also_triggers(self):
        self.assertEqual(len(self.change_findings(100000, 70000)), 1)


class TestValidity(unittest.TestCase):
    def test_valid_until_two_years(self):
        fs = run(act(doc_type="备案", doc_date="2026-12-10", date="2027-05-01"))
        v = [f for f in fs if f["code"] == "VALIDITY"][0]
        self.assertEqual(v["level"], "info")
        self.assertIn("2028-12-10", v["what"])

    def test_expired_requires_refile_or_extension(self):
        fs = run(act(doc_type="备案", doc_date="2024-06-01", date="2027-01-15"))
        v = [f for f in fs if f["code"] == "VALIDITY"][0]
        self.assertEqual(v["level"], "must")
        self.assertIn("已过期", v["what"])
        # 到期日 2026-06-01 往前 30 个工作日 = 2026-04-21
        self.assertEqual(v["deadline"], oc.fmt_d(oc.add_workdays(date(2026, 6, 1), -30)))


class TestPreworkAndDoneReport(unittest.TestCase):
    def test_prework_100m(self):
        fs = run(act(cn_amount_usd=100_000_000, prework_date="2027-02-01"))
        p = [f for f in fs if f["code"] == "PREWORK"][0]
        self.assertEqual(p["deadline"], "2027-01-18")  # 2027-02-01 − 10 个工作日

    def test_prework_diplomatic_without_date(self):
        fs = run(act(diplomatic=True))
        p = [f for f in fs if f["code"] == "PREWORK"][0]
        self.assertIsNone(p["deadline"])
        self.assertIn("未提供前期工作日期", p["what"])

    def test_done_report_with_done_date(self):
        fs = run(act(done_date="2027-02-01"))
        d = [f for f in fs if f["code"] == "DONE_REPORT"][0]
        self.assertEqual(d["deadline"], "2027-02-15")  # +10 个工作日

    def test_done_report_without_done_date(self):
        fs = run(act())
        d = [f for f in fs if f["code"] == "DONE_REPORT"][0]
        self.assertIsNone(d["deadline"])
        self.assertIn("完成或者终止后10个工作日内", d["what"])


class TestPenalties(unittest.TestCase):
    def test_done_without_doc_triggers_risks(self):
        fs = run(act(status="done", doc_type=None, cn_amount_usd=400000))
        cs = codes(fs)
        for c in ("PENALTY_ART60", "PENALTY_837", "BLOCK_FINANCE", "BAN_APP"):
            self.assertIn(c, cs)
        risk = [f for f in fs if f["code"] == "PENALTY_ART60"][0]
        self.assertEqual(risk["level"], "risk")
        # 40万美元 × 7.10 = 284万元；1‰=2840元，5‰=14200元；5‰～10‰=14200～28400元
        self.assertIn("2,840", risk["what"])
        self.assertIn("14,200", risk["what"])
        self.assertIn("2万元", risk["what"])
        self.assertIn("5万元", risk["what"])

    def test_done_with_doc_no_penalty(self):
        fs = run(act(status="done", doc_type="备案"))
        self.assertNotIn("PENALTY_ART60", codes(fs))

    def test_report_overdue_gets_article63_risk(self):
        # 再投资报告截止日已过（2027-03-01 的动作截止 2027-02-15；把 today 推到之后）
        ctx2 = dict(CTX, today=date(2027, 6, 1), annual_deadline=date(2027, 6, 30))
        fs = oc.evaluate_action(act(kind="reinvest", date="2027-03-01"), INV_INDIV, ctx2)
        risks = [f for f in fs if f["code"] == "REPORT_PENALTY"]
        self.assertTrue(risks)
        self.assertEqual(risks[0]["level"], "risk")
        self.assertNotIn("没收违法所得", risks[0]["what"])  # 第六十三条只有警告/通报批评，无罚款、无没收

    def test_fine_range_math(self):
        s = oc.fine_range(400000, 7.10, 1, 5)
        self.assertEqual(s, "约2,840元～14,200元")


class TestAnnualReportCategories(unittest.TestCase):
    def test_ongoing_must_itemized(self):
        fs = run(act(status="done", ongoing=True, cn_amount_usd=10000))
        a = [f for f in fs if f["code"] == "ANNUAL_GUIDE"][0]
        self.assertEqual(a["level"], "must")
        self.assertEqual(a["deadline"], "2027-06-30")

    def test_done_over_100m_must_itemized(self):
        fs = run(act(status="done", cn_amount_usd=100_000_000))
        a = [f for f in fs if f["code"] == "ANNUAL_GUIDE"][0]
        self.assertEqual(a["level"], "must")

    def test_offshore_trust_must(self):
        fs = run(act(kind="offshore_trust", date="2026-12-15"))
        a = [f for f in fs if f["code"] == "ANNUAL_GUIDE"][0]
        self.assertEqual(a["level"], "must")
        self.assertIn("离岸信托", a["what"])

    def test_planned_small_action_no_annual(self):
        fs = run(act(status="planned", cn_amount_usd=50000))
        self.assertNotIn("ANNUAL_GUIDE", codes(fs))


class TestMaterials(unittest.TestCase):
    def test_individual_filing_gets_materials(self):
        m = oc.materials_for(act(), INV_INDIV)
        refs = [x["ref"] for x in m]
        self.assertTrue(any("经常居住" in r or "身份" in r for r in refs))
        quotes = [x["quote"] for x in m]
        self.assertTrue(any("继承或赠与证明" in q for q in quotes))
        self.assertTrue(any("选择以居民个人身份直接开展本项对外投资" in q for q in quotes))
        self.assertTrue(any("直至最终投资标的" in q for q in quotes))

    def test_enterprise_gets_no_materials(self):
        inv = {"type": "local_enterprise", "province": "江苏省"}
        self.assertEqual(oc.materials_for(act(), inv), [])

    def test_reinvest_gets_no_materials(self):
        self.assertEqual(oc.materials_for(act(kind="reinvest"), INV_INDIV), [])


class TestRulesText(unittest.TestCase):
    def test_every_rule_has_fields(self):
        for code, r in RULES.items():
            self.assertEqual(r["code"], code)
            self.assertTrue(r["ref"])
            self.assertTrue(r["quote"])

    def test_residence_quote_verbatim(self):
        self.assertIn("投资者无法证明经常居住地的", RULES["MAT_RESIDENCE"]["quote"])

    def test_quotes_exist_in_source_files(self):
        root = os.environ.get("ODI49_SRC_DIR", "")  # 放原文 txt 的目录；不设就跳过
        import re
        texts = {}
        for fn in ("ndrc49_clean.txt", "odi837.txt", "fmt1670.txt"):
            path = os.path.join(root, fn)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    t = fh.read()
                # 去掉分页标记与换行后再比对
                t = re.sub(r"=== 第 \d+ 页 ===", "", t)
                texts[fn] = t.replace("\n", "")
        if not texts:
            self.skipTest("原文文件不在本机")
        joined = "".join(texts.values())
        for code, r in RULES.items():
            for seg in r["quote"].split("……"):
                seg = seg.strip()
                if len(seg) >= 10:
                    self.assertIn(seg, joined, "{} 摘录与原文不符：{}".format(code, seg[:40]))


class TestEndToEnd(unittest.TestCase):
    def setUp(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.plan_path = os.path.join(here, "examples", "plan.json")
        with open(self.plan_path, encoding="utf-8") as fh:
            self.plan = json.load(fh)

    def build(self, today=date(2026, 12, 11)):
        return oc.build_plan(self.plan, today, 7.10)

    def test_example_exit_code_1(self):
        result = self.build()
        self.assertEqual(result["exit_code"], 1)

    def test_example_finding_count(self):
        result = self.build()
        n = sum(len(r["findings"]) for r in result["actions"])
        self.assertGreaterEqual(n, 12)

    def test_example_a5_has_risk_and_check(self):
        result = self.build()
        a5 = [r for r in result["actions"] if r["action"]["id"] == "A5"][0]
        lv = levels(a5["findings"])
        self.assertIn("risk", lv)
        self.assertIn("check", lv)

    def test_example_a4_exempt_with_check(self):
        result = self.build()
        a4 = [r for r in result["actions"] if r["action"]["id"] == "A4"][0]
        self.assertEqual(levels(a4["findings"]), ["info", "check"])

    def test_csv_output_columns_and_rows(self):
        result = self.build()
        with tempfile.TemporaryDirectory() as td:
            md, cs = oc.write_outputs(result, td)
            with open(cs, encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(list(rows[0].keys()), oc.CSV_COLS)
            self.assertGreaterEqual(len(rows), 12)
            for row in rows:
                self.assertIn(row["level"], ("must", "risk", "check", "info"))
            self.assertTrue(os.path.getsize(md) > 1000)

    def test_main_exit_code_and_files(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        plan_path = os.path.join(here, "examples", "plan.json")
        with tempfile.TemporaryDirectory() as td:
            rc = oc.main([plan_path, "--today", "2026-12-11", "--usd-cny", "7.10", "-o", td])
            self.assertEqual(rc, 1)
            self.assertTrue(os.path.exists(os.path.join(td, "report.md")))
            self.assertTrue(os.path.exists(os.path.join(td, "findings.csv")))

    def test_clean_plan_returns_zero(self):
        plan = {"investor": {"type": "central_enterprise", "province": ""},
                "actions": [act(kind="financial_market", date="2027-01-01",
                                stake_before_pct=0, stake_after_pct=0.001)]}
        result = oc.build_plan(plan, TODAY, 7.10)
        self.assertEqual(result["exit_code"], 0)

    def test_json_flag_prints_parsable_json(self):
        import io
        from contextlib import redirect_stdout
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        plan_path = os.path.join(here, "examples", "plan.json")
        buf = io.StringIO()
        with redirect_stdout(buf):
            oc.main([plan_path, "--today", "2026-12-11", "--json"])
        obj = json.loads(buf.getvalue())
        self.assertIn("actions", obj)
        self.assertEqual(obj["exit_code"], 1)


if __name__ == "__main__":
    unittest.main()