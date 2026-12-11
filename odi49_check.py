#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""odi49-check：逐笔判断对外投资动作要办什么手续、最晚哪天办、漏办的后果。

依据《对外投资管理办法》（国家发展改革委令2026年第49号，2026-12-01施行）
和《国务院关于对外投资的规定》（国务院令第837号，2026-07-01施行）。

用法：
    python odi49_check.py examples/plan.json --today 2026-12-11 --usd-cny 7.10 -o examples/output
    python odi49_check.py plan.json --json

退出码：有 must 或 risk 级结论返回 1，否则返回 0。

工作日口径：周一到周五算工作日，未扣除法定节假日；所有含“工作日”的日期
均附提示“未扣除法定节假日，节前请再往前留几天”。
"""
import argparse
import csv
import json
import os
import sys
from datetime import date, timedelta

from rules_text import RULES

EFFECTIVE = date(2026, 12, 1)   # 49号令施行日
REG837 = date(2026, 7, 1)       # 837号令施行日
USD_100M = 100_000_000          # 1亿美元
USD_300M = 300_000_000          # 3亿美元
CN = "国家发展改革委"

WORKDAY_NOTE = "以上工作日按周一至周五计算，未扣除法定节假日，节前请再往前留几天。"


# ------------------------------------------------------------------ 基础函数

def parse_d(s):
    return date.fromisoformat(s)


def add_workdays(d, n):
    """从日期 d 出发加减 n 个工作日（仅跳过周六日，不扣法定节假日）。"""
    step = 1 if n >= 0 else -1
    remaining = abs(int(n))
    while remaining > 0:
        d += timedelta(days=step)
        if d.weekday() < 5:
            remaining -= 1
    return d


def add_years(d, years):
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 2月29日
        return d.replace(year=d.year + years, day=28)


def next_annual_deadline(today):
    """年度报告下一个截止日：每年6月30日之前。当天（6月30日）仍算本年。"""
    cand = date(today.year, 6, 30)
    if today > cand:
        cand = date(today.year + 1, 6, 30)
    return cand


def money_cny(amount_usd, usd_cny):
    return amount_usd * usd_cny


def fine_range(amount_usd, usd_cny, lo_permille, hi_permille):
    cny = money_cny(amount_usd, usd_cny)
    lo = cny * lo_permille / 1000.0
    hi = cny * hi_permille / 1000.0
    return "约{:,}元～{:,}元".format(round(lo), round(hi))


def rule(code):
    return RULES[code]


def finding(action_id, level, code, ref, what, deadline=None):
    r = RULES[code]
    return {
        "action_id": action_id,
        "level": level,
        "code": code,
        "ref": ref or r["ref"],
        "what": what,
        "deadline": deadline,
        "quote": r["quote"],
    }


# ------------------------------------------------------------------ 备案机关

def filing_authority(inv, amount_usd):
    """按第十三条确定备案机关，返回 (机关文字, 是否因无法证明经常居住地回落户籍地)。"""
    t = inv.get("type")
    prov = inv.get("province", "")
    if t == "central_enterprise":
        return CN, False
    if t == "local_enterprise":
        if amount_usd >= USD_300M:
            return CN, False
        return "{}省级政府发展改革部门（注册地）".format(prov), False
    if t == "other_org":
        # 第十三条：“投资者是其他组织的，参照企业执行。”
        if amount_usd >= USD_300M:
            return CN, False
        return "{}省级政府发展改革部门（注册地）".format(prov), False
    if t == "individual":
        home = "{}省级政府发展改革部门（户籍所在地）".format(prov)
        if inv.get("residence_proof"):
            res = inv.get("residence_province", "")
            return "{}；也可向{}省级政府发展改革部门（经常居住地）申报".format(home, res), False
        return home, True
    raise ValueError("未知 investor.type: %r" % t)


# ------------------------------------------------------------------ 判定主体

REPORT_CODES_FOR_PENALTY = ("REINVEST", "PREWORK", "DONE_REPORT", "ANNUAL")


def fm_triggered(act):
    """第七十三条但书：取得控制权，或合计持股达到10%的整数倍。"""
    if act.get("control_after"):
        return True
    after = float(act.get("stake_after_pct") or 0)
    before = float(act.get("stake_before_pct") or 0)
    if after >= 10 and int(after // 10) > int(before // 10):
        return True
    return False


def annual_findings(act, ctx):
    """第五十四条 + 1670号文年度报告填报指南：逐项列报只有三类，其余存量出“请核对”。"""
    findings = []
    aid = act["id"]
    kind = act["kind"]
    deadline = fmt_d(ctx["annual_deadline"])
    ongoing = bool(act.get("ongoing"))
    done_status = act.get("status") == "done" or bool(act.get("done_date"))
    is_stock = ongoing or done_status or kind == "existing"
    amount = float(act.get("cn_amount_usd") or 0)

    if kind == "offshore_trust":
        findings.append(finding(
            aid, "must", "ANNUAL_GUIDE", None,
            "离岸信托须在对外投资信息年度报告中填报（前期已置入境外资产且仍然存续的离岸信托属于逐项列报范围），"
            " {}之前提交，将有关信息告知发展改革部门。".format(deadline), deadline))
    elif ongoing:
        findings.append(finding(
            aid, "must", "ANNUAL_GUIDE", None,
            "截至上年末正在实施的项目须逐项列入对外投资信息年度报告，{}之前提交。".format(deadline), deadline))
    elif done_status and amount >= USD_100M:
        findings.append(finding(
            aid, "must", "ANNUAL_GUIDE", None,
            "已完成投资但仍持有资产权益且中方投资额1亿美元及以上的项目，须逐项列入对外投资信息年度报告，{}之前提交。".format(deadline), deadline))
    elif is_stock:
        findings.append(finding(
            aid, "check", "ANNUAL_GUIDE", None,
            "该存量项目不在填报指南要求逐项列报的三类之内（正在实施／已完成且仍持有且中方投资额1亿美元及以上／存续离岸信托），"
            "但是否仍须在年度报告“存量总体情况”中体现，原文没写清，请核对后再决定。"))
    for f in findings:
        f["ref"] = RULES["ANNUAL"]["ref"] + "＋" + RULES["ANNUAL_GUIDE"]["ref"]
    return findings


def overdue_risk(act, base_findings, ctx):
    """报告类义务已过截止日的，附第六十三条后果提示。"""
    risks = []
    for f in base_findings:
        if f["code"] in REPORT_CODES_FOR_PENALTY and f["deadline"]:
            dl = parse_d(f["deadline"])
            if dl < ctx["today"]:
                risks.append(finding(
                    act["id"], "risk", "REPORT_PENALTY", None,
                    "上述报告义务的截止日（{}）已过，如未提交即属漏报：由发展改革部门责令限期改正；"
                    "情节严重或者逾期不改正的，处以警告或者通报批评（无罚款）。".format(f["deadline"])))
    return risks


def evaluate_action(act, inv, ctx):
    """返回该动作的结论列表（每条为 finding dict）。"""
    findings = []
    aid = act["id"]
    kind = act["kind"]
    d = parse_d(act["date"])
    status = act.get("status")
    amount = float(act.get("cn_amount_usd") or 0)

    # ---- 1. 施行日闸门
    gated = d < EFFECTIVE or kind == "existing"
    if gated:
        findings.append(finding(
            aid, "info", "GATE_EFFECTIVE", None,
            "施行前已实施：49号令自2026年12月1日起施行，没有溯及既往或集中补办条款，本工具不判定当时是否合规。"))
        if REG837 <= d < EFFECTIVE:
            findings.append(finding(
                aid, "info", "GATE_837", None,
                "该动作日期在2026-07-01至2026-11-30之间：837号令已施行，其第十二条要求依法需要履行核准备案等手续的，应当依照国家有关规定办理。"))
        findings.extend(annual_findings(act, ctx))
        return findings

    # ---- 2. 境外金融市场（第七十三条）
    if kind == "financial_market":
        if not fm_triggered(act):
            findings.append(finding(
                aid, "info", "FM_EXEMPT", None,
                "通过QDII、港股通、跨境理财通等在境外金融市场投资，未触发第七十三条但书情形，不适用核准、备案、报告的规定。"))
            findings.append(finding(
                aid, "check", "FM_EXEMPT", None,
                "请核对：第七十三条列举的是QDII、港股通、跨境理财通“等”，如用境外券商账户直接买卖股票是否属于“等”，原文没写，请自行核实。"))
            return findings
        # 触发但书：按普通对外投资继续判断
    # offshore_trust 本身不设核准/备案/完成报告，只进年度报告
    if kind == "offshore_trust":
        findings.extend(annual_findings(act, ctx))
        return findings

    via_ctrl = kind in ("reinvest", "round_trip") or act.get("via") == "controlled_offshore"
    sensitive = bool(act.get("sensitive_place") or act.get("sensitive_industry"))
    in_scope_for_done_report = True  # 走到这里必属核准、备案或再投资报告范围

    # ---- 3. 敏感类核准（第十二条）
    need_appr = sensitive
    need_file = (not sensitive) and (not via_ctrl)
    if sensitive:
        appr_deadline = fmt_d(add_workdays(d, -(20 + 10 + 60)))
        findings.append(finding(
            aid, "must", "SENSITIVE", None,
            "敏感类对外投资实行核准管理：无论直接还是通过其控制的境外企业，核准机关均为{}；应当在实施对外投资前取得核准文件。"
            "受理后20个工作日内作出决定，可延长不超过10个工作日；咨询机构评估不超过30个工作日（情况复杂的延长不超过60个工作日），不计入核准时限。"
            "最晚提交建议日＝实施日往前推20+10+60个工作日（按各环节最长时限倒推），即{}。".format(CN, appr_deadline),
            appr_deadline))
    # ---- 4. 非敏感、直接投资备案（第十三条）
    filing_auth = None
    if need_file:
        filing_auth, fell_back = filing_authority(inv, amount)
        file_deadline = fmt_d(add_workdays(d, -14))
        note = ""
        if fell_back:
            note = "注意：投资者无法证明经常居住地的，应当向户籍所在地的省级政府发展改革部门申报办理有关手续（1670号文格式文本）。"
        findings.append(finding(
            aid, "must", "FILING", None,
            "非敏感类直接投资实行备案管理：备案机关为{}；应当在实施对外投资前取得备案通知书。"
            "受理后7个工作日出备案通知书，可延长不超过7个工作日。最晚提交建议日＝实施日往前推14个工作日，即{}。{}".format(
                filing_auth, file_deadline, note), file_deadline))
        if fell_back:
            findings.append(finding(
                aid, "check", "MAT_RESIDENCE", None,
                "请核对：如能补充连续居住一年以上的居住登记、居住证、租赁合同等证明，可向经常居住地省级发改申报；否则只能向户籍所在地申报。"))
    # ---- 5. 再投资报告（第十四条，仅限非敏感类）
    if via_ctrl and not sensitive:
        re_deadline = fmt_d(add_workdays(d, -10))
        rt = ""
        if kind == "round_trip":
            rt = "返程投资：按第十四条第二款，参照提交境外再投资报告。"
        findings.append(finding(
            aid, "must", "REINVEST", None,
            "通过其控制的境外企业开展的非敏感类对外投资：应当在实施投资的10个工作日之前提交境外再投资报告。"
            "最晚提交日＝实施日往前推10个工作日，即{}。{}".format(re_deadline, rt), re_deadline))
        if act.get("funding") == "offshore_earnings":
            findings.append(finding(
                aid, "info", "SCOPE_INVESTOR", None,
                "注意资金来源：第二条规定“投资者在境外再投资的，属于本办法所称对外投资”，第十四条按“通过其控制的境外企业”开展判定，"
                "原文没有按资金是否出境区分，用境外赚的钱再投资照样要报告。"))

    # ---- 6. 前期工作报告（第四十一条）
    if amount >= USD_100M or act.get("diplomatic"):
        why = []
        if amount >= USD_100M:
            why.append("中方投资额1亿美元及以上")
        if act.get("diplomatic"):
            why.append("关乎我国与有关国家外交关系")
        pd = act.get("prework_date")
        if pd:
            pw_deadline = fmt_d(add_workdays(parse_d(pd), -10))
            findings.append(finding(
                aid, "must", "PREWORK", None,
                "符合（{}）：应当在开展重要前期工作的10个工作日之前提交对外投资前期工作情况报告。"
                "按所提供的重要前期工作日期{}推算，最晚提交日为{}。".format("；".join(why), pd, pw_deadline), pw_deadline))
        else:
            findings.append(finding(
                aid, "must", "PREWORK", None,
                "符合（{}）：应当在开展重要前期工作（对外方政府作出投资承诺、签署投资协议等）的10个工作日之前提交对外投资前期工作情况报告。"
                "未提供前期工作日期，请以实际日期倒推10个工作日。".format("；".join(why))))

    # ---- 7. 完成/终止报告（第四十二条）
    dd = act.get("done_date")
    if dd:
        done_deadline = fmt_d(add_workdays(parse_d(dd), 10))
        findings.append(finding(
            aid, "must", "DONE_REPORT", None,
            "属于核准、备案、境外再投资报告范围：应当在对外投资完成之日起10个工作日内提交完成或终止情况报告，截止日为{}。".format(done_deadline),
            done_deadline))
    else:
        findings.append(finding(
            aid, "must", "DONE_REPORT", None,
            "属于核准、备案、境外再投资报告范围：完成或者终止后10个工作日内应当提交完成或终止情况报告。"))

    # ---- 8. 变更（第三十六条）
    filed = act.get("filed_amount_usd")
    if filed:
        filed = float(filed)
        delta = abs(amount - filed)
        if delta >= 0.2 * filed or delta >= USD_100M:
            findings.append(finding(
                aid, "must", "CHANGE", None,
                "已核准备案金额{}美元与实际中方投资额{}美元相差{}美元（超过原金额的20%或变化1亿美元及以上）："
                "须在有关情形发生前向核准、备案机关提出变更申请并完成变更手续。".format(
                    int(filed), int(amount), int(delta))))

    # ---- 9. 有效期（第三十七条）
    doc_date = act.get("doc_date")
    if doc_date:
        expiry = add_years(parse_d(doc_date), 2)
        if d > expiry:
            ext_deadline = fmt_d(add_workdays(expiry, -30))
            findings.append(finding(
                aid, "must", "VALIDITY", None,
                "核准备案文件出具日为{}，有效期至{}，计划实施日已过期：须重新办理，或在有效期届满的30个工作日前申请延期；"
                "延期申请最晚日为{}。".format(doc_date, fmt_d(expiry), ext_deadline), ext_deadline))
        else:
            findings.append(finding(
                aid, "info", "VALIDITY", None,
                "核准备案文件出具日为{}，有效期至{}；确需延长的，应在届满30个工作日前提出延期申请。".format(doc_date, fmt_d(expiry))))

    # ---- 11. 未完成核准备案即实施 Done 的后果
    if (need_appr or need_file) and status == "done" and not act.get("doc_type"):
        what = ("需{}但未取得文件即已完成投资（status=done、无核准/备案文件）：{}".format(
            "核准" if need_appr else "备案",
            "由核准、备案机关责令改正、没收违法所得，处中方投资额1‰以上5‰以下的罚款（折合人民币{}）；"
            "拒不改正的，责令停止投资活动、限期处分股份资产，处中方投资额5‰以上10‰以下的罚款（折合人民币{}）；"
            "对直接负责的主管人员和其他直接责任人员处2万元以上5万元以下的罚款。").format(
                fine_range(amount, ctx["usd_cny"], 1, 5),
                fine_range(amount, ctx["usd_cny"], 5, 10)))
        findings.append(finding(aid, "risk", "PENALTY_ART60", None, what))
        findings.append(finding(aid, "risk", "PENALTY_837", None,
                                "837号令第二十七条第二款同旨：未按规定履行境外投资核准备案手续的，责令改正，没收违法所得并按投资额比例罚款。"))
        findings.append(finding(aid, "risk", "BLOCK_FINANCE", None,
                                "没有有效核准文件或备案通知书：外汇管理、海关等不予办理相关手续，金融企业不予办理相关资金结算和融资、担保等业务。"))
        findings.append(finding(aid, "risk", "BAN_APP", None,
                                "如因此受处罚：处罚决定生效之日起，核准、备案机关可在3年内不受理其申请，或禁止其在1～3年内从事对外投资。"))
    elif (need_appr or need_file) and status == "done" and act.get("doc_type"):
        findings.append(finding(aid, "info", "FILING" if need_file else "SENSITIVE", None,
                                "已取得{}文件（doc_type={}），实施前手续已办结。".format(
                                    act["doc_type"], act["doc_type"])))

    findings.extend(overdue_risk(act, findings, ctx))

    # ---- 10. 年度报告（非闸门动作也按存量状态判断）
    if kind != "financial_market":
        ann = annual_findings(act, ctx)
        findings.extend(ann)
        findings.extend(overdue_risk(act, ann, ctx))
    return findings


def materials_for(act, inv):
    """12. 居民个人材料提醒（仅在核准/备案结论下附上）。"""
    kind = act["kind"]
    d = parse_d(act["date"])
    gated = d < EFFECTIVE or kind == "existing" or kind == "financial_market" or kind == "offshore_trust"
    via_ctrl = kind in ("reinvest", "round_trip") or act.get("via") == "controlled_offshore"
    sensitive = bool(act.get("sensitive_place") or act.get("sensitive_industry"))
    needs_appr_or_file = (not gated) and ((sensitive) or ((not sensitive) and (not via_ctrl)))
    if inv.get("type") != "individual" or not needs_appr_or_file:
        return []
    return [rule(c) for c in ("MAT_RESIDENCE", "MAT_IDDOC", "MAT_REASON", "MAT_FUNDING")]


def fmt_d(d):
    return d.isoformat() if isinstance(d, date) else d


# ------------------------------------------------------------------ 输出

CSV_COLS = ["action_id", "level", "code", "ref", "what", "deadline", "quote"]


def build_plan(plan, today, usd_cny):
    inv = plan["investor"]
    ctx = {"today": today, "usd_cny": usd_cny, "annual_deadline": next_annual_deadline(today)}
    results = []
    for act in plan.get("actions", []):
        findings = evaluate_action(act, inv, ctx)
        results.append({
            "action": act,
            "findings": findings,
            "materials": materials_for(act, inv),
        })
    counts = {"must": 0, "risk": 0, "check": 0, "info": 0}
    for r in results:
        for f in r["findings"]:
            counts[f["level"]] = counts.get(f["level"], 0) + 1
    exit_code = 1 if (counts["must"] or counts["risk"]) else 0
    return {"today": fmt_d(today), "usd_cny": usd_cny,
            "annual_deadline": fmt_d(ctx["annual_deadline"]),
            "actions": results, "counts": counts, "exit_code": exit_code}


LEVEL_CN = {"must": "必须办", "risk": "后果", "check": "请核对", "info": "说明"}


def render_markdown(result):
    lines = []
    lines.append("# odi49-check 判定报告")
    lines.append("")
    lines.append("- 判定基准日（--today）：{}".format(result["today"]))
    lines.append("- 美元兑人民币汇率：{}".format(result["usd_cny"]))
    lines.append("- 年度报告下一个截止日：{}（每年6月30日之前）".format(result["annual_deadline"]))
    lines.append("- 依据：《对外投资管理办法》（国家发展改革委令2026年第49号）、《国务院关于对外投资的规定》（国务院令第837号）及1670号文配套格式文本。")
    lines.append("")
    for r in result["actions"]:
        act = r["action"]
        lines.append("## {} {}".format(act["id"], act.get("desc", "")))
        lines.append("")
        musts = [f for f in r["findings"] if f["level"] == "must"]
        risks = [f for f in r["findings"] if f["level"] == "risk"]
        checks = [f for f in r["findings"] if f["level"] == "check"]
        infos = [f for f in r["findings"] if f["level"] == "info"]
        # 结论一句话
        if risks:
            concl = "有漏办后果风险：{}。".format(risks[0]["what"].split("。")[0])
        elif musts:
            items = "；".join(m["what"].split("。")[0] for m in musts[:3])
            concl = "须办理：{}。".format(items)
        elif infos and all(i["code"] == "FM_EXEMPT" for i in infos):
            concl = "境外金融市场投资，不适用核准、备案、报告规定，但有一处需核对（见下）。"
        else:
            concl = "本工具未识别出必须办理的手续，详见下列条目。"
        lines.append("**结论**：{}".format(concl))
        lines.append("")
        # 手续表
        rows = []
        has_workday = False
        for f in musts:
            dl = f["deadline"] or "—"
            if dl != "—":
                has_workday = True
            rows.append((f["code"], f["what"], f["deadline"] or "—"))
        lines.append("| 手续 | 说明 | 最晚日期 |")
        lines.append("| --- | --- | --- |")
        for code, what, dl in rows:
            what_one = what.replace("\n", " ")
            lines.append("| {} | {} | {} |".format(code, what_one, dl))
        if not rows:
            lines.append("| （无必须办理项） | — | — |")
        lines.append("")
        if has_workday:
            lines.append("> {}".format(WORKDAY_NOTE))
            lines.append("")
        # 全部结论
        lines.append("### 条目")
        lines.append("")
        for f in r["findings"]:
            dl = "（截止 {}）".format(f["deadline"]) if f["deadline"] else ""
            lines.append("- **[{}]** [{}] {}{}".format(
                LEVEL_CN[f["level"]], f["ref"], f["what"], dl))
        lines.append("")
        # 原文摘录
        seen = set()
        quotes = []
        for f in r["findings"]:
            if f["quote"] not in seen:
                seen.add(f["quote"])
                quotes.append((f["ref"], f["quote"]))
        if quotes:
            lines.append("### 原文摘录")
            lines.append("")
            for ref, q in quotes:
                lines.append("> 【{}】{}".format(ref, q))
                lines.append("")
        # 材料提醒
        if r["materials"]:
            lines.append("### 居民个人材料提醒")
            lines.append("")
            for m in r["materials"]:
                lines.append("> 【{}】{}".format(m["ref"], m["quote"]))
                lines.append("")
    return "\n".join(lines) + "\n"


def write_outputs(result, outdir):
    os.makedirs(outdir, exist_ok=True)
    md_path = os.path.join(outdir, "report.md")
    csv_path = os.path.join(outdir, "findings.csv")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(result))
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLS)
        w.writeheader()
        for r in result["actions"]:
            for f in r["findings"]:
                w.writerow({k: (f.get(k) if f.get(k) is not None else "") for k in CSV_COLS})
    return md_path, csv_path


def main(argv=None):
    ap = argparse.ArgumentParser(description="按49号令、837号令逐笔判断对外投资手续与期限")
    ap.add_argument("plan", help="plan.json 路径")
    ap.add_argument("--today", default=None, help="判定基准日 YYYY-MM-DD，默认今天")
    ap.add_argument("--usd-cny", type=float, default=7.10, help="美元兑人民币汇率，用于罚款换算，默认 7.10")
    ap.add_argument("-o", "--outdir", default=None, help="输出目录（生成 report.md 与 findings.csv）")
    ap.add_argument("--json", action="store_true", help="把结果打印成 JSON 到 stdout")
    args = ap.parse_args(argv)

    today = parse_d(args.today) if args.today else date.today()
    with open(args.plan, encoding="utf-8") as fh:
        plan = json.load(fh)
    result = build_plan(plan, today, args.usd_cny)

    if args.outdir:
        md, cs = write_outputs(result, args.outdir)
        if not args.json:
            print("已生成：{}".format(md))
            print("已生成：{}".format(cs))

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))

    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())