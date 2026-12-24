#!/usr/bin/env python3
"""What a person reads of a linked run: packing_assistant/bidbook/link_view.py, word_file.py, the page's strings and the
bid-book for somebody's own files. Made-up records in the shape the link, the reader and the planner return."""
from __future__ import annotations

import copy
import io
import json
import re
import sys
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from packing_assistant.bidbook import DEMO_BIDDER, OWN_BIDDER, bidder_scope, build_sg_facade_bidbook, link_view  # noqa: E402
from packing_assistant.bidbook.word_file import WordFile  # noqa: E402

CJK = re.compile(r"[\u3400-\u9fff]")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def statement(n: int, kind: str, status: str, clause: str | None, owner: str = "logistics", **figures) -> dict:
    return {"id": f"S{n}", "key": f"{kind}@{clause or 'none'}", "kind": kind, "clause": clause, "cite": f"Clause {clause}" if clause else None,
            "status": status, "owner": owner, "text": f"English sentence {n}.", "figures": figures}


def good_record() -> dict:
    return {
        "schema": "tender.packing_link.v1",
        "clauses": [{"clause": "3.2.4", "text": "Panels shall be delivered in 40HQ containers."}, {"clause": "3.2.5", "text": "Max 24 tonnes."},
                    {"clause": "3.2.6", "text": "3.2.6 Lash and secure."}],
        "plan": {"container_type": "40HQ", "containers_used": 2, "can_fit": True, "n_boxes": 24,
                 "conservation": {"pieces_in": 160, "pieces_out": 160, "kg_in": 10720.0},
                 "per_container": [{"boxes": 12, "cargo_kg": 8320.0}, {"boxes": 12, "cargo_kg": 7000.0}]},
        "plan_refusal": None, "container": {"type": "40HQ", "source": "tender_clause", "reason": "x"},
        "statements": [
            statement(1, "container_type", "covered", "3.2.4", plan_container_type="40HQ", clause_names="40HQ"),
            statement(2, "containers_used", "partial", "3.2.4", containers_used=2, container_type="40HQ", pieces=160, cargo_net_kg=10720.0),
            statement(3, "gross_mass", "partial", "3.2.5", limit_kg=24000.0, limit_basis="gross", max_cargo_kg=8320.0,
                      container_tare_kg=3890.0, max_gross_kg=12210.0, margin_kg=11790.0, heaviest_container_no=1),
            statement(4, "securing", "human_required", "3.2.6", "competent person (lashing)"),
            statement(5, "a_kind_added_later", "human_required", "3.2.7", "project manager")],
        "changes_since_previous": None}


def plan_with(reading: dict, **more) -> dict:
    return {"parse": {"reading": reading, "stats": {"n_rows": 60}, "column_map": {"a": "id"}}, **more}


READING = {"sheet": "Level 5-8", "sheets_not_read": [{"name": "Cover", "rows": 3, "looks_like_list": False}], "rows_used": 60, "pieces": 160,
           "total_kg": 10720.0, "header_rows": [4], "unmapped_columns": ["Zone"], "skipped_summary_rows": [{"row": 65, "text": "TOTAL"}],
           "rows_not_used": [], "assumptions": [], "problems": []}


def refused(error: str, problems: list | None = None, needs_human: list | None = None) -> dict:
    record = good_record()
    record["plan"] = None
    record["plan_refusal"] = {"error": error, "needs_human": needs_human or []}
    for s in record["statements"]:
        s["status"] = "human_required"
        s["figures"] = {}
    record["panel_list_reading"] = {"problems": problems or []}
    return record


class FirstLine(unittest.TestCase):
    def view(self, record, plan=None, lang="en", **more):
        return link_view.build_view(record, plan, lang=lang, **more)

    def test_the_result_in_one_line(self):
        for lang, want in (("en", "160 pieces, 10,720 kg, 2 x 40HQ, heaviest container 12,210 kg of 24,000 kg allowed"),
                           ("zh", "160 件，10,720 kg，2 x 40HQ，最重的一柜总重 12,210 kg，上限 24,000 kg")):
            head = self.view(good_record(), plan_with(READING), lang)["headline"]
            self.assertEqual((want, "ok"), (head["text"], head["tone"]))

    def test_a_small_mass_keeps_its_decimal(self):
        record = good_record()
        view = self.view(record, plan_with({**READING, "total_kg": 8.2, "pieces": 160}))
        self.assertIn("160 pieces, 8.2 kg", view["headline"]["text"])       # 0.264 t read as kg must be seen at once

    def test_a_crate_larger_than_the_container_needs_another_type(self):
        record = good_record()
        record["plan"]["can_fit"] = False
        search = {"stopped_at": 1, "reason": "limit", "limited_by": "unit", "units_left": 7, "needed_at_least": 1, "text": "x"}
        for lang, word, wrong in (("en", "Choose a larger container type", "Upload one floor"), ("zh", "请选大一点的柜型", "分开上传")):
            head = self.view(record, plan_with(READING, search=search), lang)["headline"]
            self.assertEqual("stop", head["tone"])
            self.assertIn(word, head["next"])
            self.assertNotIn(wrong, head["next"])           # neither a shorter list nor more containers help

    def test_sentences_for_the_reply_and_notes_for_oneself(self):
        for lang, ready, never in (
                ("en", ["The panels will be shipped in 40HQ containers (Clause 3.2.4).", "We plan 2 x 40HQ for 160 pieces (10,720 kg net) (Clause 3.2.4). [confirm: logistics]",
                        "We will comply with Clause 3.2.5: “Max 24 tonnes.” The heaviest planned container is 12,210 kg gross. [confirm: logistics]",
                        "We will comply with Clause 3.2.6: “Lash and secure.” [confirm: a competent person]"], "TO CONFIRM"),
                ("zh", ["我方采用 40HQ 集装箱运输（第 3.2.4 条）。", "计划用 2 个 40HQ 集装箱，运 160 件（净重 10,720 kg）（第 3.2.4 条）。［请物流确认］",
                        "第 3.2.5 条要求“Max 24 tonnes.”，我方照此执行。计划中最重的一柜总重 12,210 kg。［请物流确认］",
                        "第 3.2.6 条要求“Lash and secure.”，我方照此执行。［请有资格的绑扎人员确认］"], "程序")):
            view = self.view(good_record(), plan_with(READING), lang)
            said = [s["reply"] for s in view["statements"]]
            self.assertEqual(ready, said[:4])
            self.assertFalse([x for x in said if never in x])
            with zipfile.ZipFile(io.BytesIO(link_view.logistics_docx(good_record(), view, tender="T.docx", panel_list="P.xlsx", lang=lang))) as z:
                text = z.read("word/document.xml").decode("utf-8")
            self.assertLess(text.index(ready[0].split("(")[0].split("（")[0]), text.index(link_view._WORD[lang]["reply"].split(":")[0].split("：")[0]))
        # nothing that is not so: a limit that is not met, a plan that is not there
        broken = good_record()
        broken["statements"][2] = statement(3, "gross_mass", "gap", "3.2.5", limit_kg=12000.0, max_cargo_kg=8320.0, max_gross_kg=12210.0)
        self.assertEqual("", self.view(broken, plan_with(READING))["statements"][2]["reply"])
        none = refused("missing_weight")
        self.assertFalse([s["reply"] for s in self.view(none, plan_with(READING))["statements"] if "container" in s["reply"] and "2 x" in s["reply"]])

    def test_the_number_a_person_typed_and_the_other_packing(self):
        model = {"kind": "stillage", "panels_per_unit": 5, "units": 44, "tare_kg_each": 390.0, "panels_per_stillage_asked": 20, "limits_hit": ["mass", "width"]}
        self.assertTrue(link_view.packaging_line({}, {"packaging_model": model}, "en").startswith(
            "You asked for 20 panels in each stillage. That is over the mass limit of a stillage and the width of the container door, so the plan uses at most 5. "))
        self.assertTrue(link_view.packaging_line({}, {"packaging_model": model}, "zh").startswith("你填了每架 20 块，超过了每个架的限重和柜门的宽度，所以按每架最多 5 块算。"))
        # "over the limit, so the plan uses at most 8" for a wish of 8: the lighter panels keep it, the heavier ones do not
        some = {**model, "panels_per_unit": 8, "panels_per_stillage_asked": 8, "limits_hit": ["mass"]}
        self.assertTrue(link_view.packaging_line({}, {"packaging_model": some}, "en").startswith(
            "You asked for 8 panels in each stillage. For some of the panels that is over the mass limit of a stillage, so those stillages hold fewer. "))
        self.assertTrue(link_view.packaging_line({}, {"packaging_model": some}, "zh").startswith("你填了每架 8 块。有的板块这样放会超过每个架的限重，那几架放得少一些。"))

    def test_a_clause_is_answered_in_its_own_words(self):
        # "Empty stillages shall be collected from Site within 5 days" was answered "The panels will be packed as required: stillages"
        def said(text, kind="handling", lang="en", cite=None, more=(), **figures):
            record = good_record()
            record["clauses"].append({"clause": "7.1", "text": text})
            record["statements"] += [{**statement(8, kind, "human_required", "7.1", **figures), **({"cite": cite} if cite else {})}, *more]
            return [s["reply"] for s in self.view(record, plan_with(READING), lang)["statements"]][5:]

        back = "7.1 Empty stillages shall be collected from Site within 5 days."
        self.assertEqual(["We will comply with Clause 7.1: “Empty stillages shall be collected from Site within 5 days.” [confirm: logistics]"], said(back))
        self.assertEqual(["第 7.1 条要求“Empty stillages shall be collected from Site within 5 days.”，我方照此执行。［请物流确认］"], said(back, lang="zh"))
        # one clause, one sentence, and everybody who has to look at it
        order = statement(9, "delivery_sequence", "human_required", "7.1", "project manager")
        self.assertEqual(["We will comply with Clause 7.1: “Empty stillages shall be collected from Site within 5 days.” [confirm: logistics, the project manager]", ""],
                         said(back, more=[order]))
        # a clause the plan does not meet has no sentence, whatever its other rows say
        self.assertEqual(["", ""], said(back, more=[{**order, "status": "gap"}]))
        # an English reply to a Chinese tender: the words that are missing are marked, not left in the sentence
        self.assertEqual(["We will comply with Clause 7.1: [translate: 分包商应提前48小时书面通知总包每批到货时间。] [confirm: logistics]"],
                         said("7.1 分包商应提前48小时书面通知总包每批到货时间。"))
        chinese = good_record()
        chinese["clauses"][1]["text"] = "3.2.5 每个集装箱装载后的总重不得超过 24 吨。"
        for record, there in ((chinese, True), (good_record(), False)):
            with zipfile.ZipFile(io.BytesIO(link_view.logistics_docx(record, self.view(record, plan_with(READING)), tender="T.docx", panel_list="P.xlsx"))) as z:
                self.assertEqual(there, "the program does not translate them" in z.read("word/document.xml").decode("utf-8"))
        # a paragraph without a number is not named by its first words and then quoted
        self.assertEqual(["We will comply with this requirement: “Panels shall be kept dry at all times.” [confirm: logistics]"],
                         said("Panels shall be kept dry at all times.", cite='the paragraph "Panels shall be kept dry at all times."'))
        # the plan's figure stands beside the words of the limit: nobody has to believe that the program knows whose limit it is
        self.assertEqual(["We will comply with Clause 7.1: “No single lift shall exceed 2 t.” The heaviest planned stillage, with its panels, is 1,964 kg. [confirm: logistics]"],
                         said("7.1 No single lift shall exceed 2 t.", "per_package_limit", limit_per="lift", limit_kg=2000.0, heaviest_unit_kg=1964.0, heaviest_unit="stillage"))
        long = "7.1 " + "Every stillage shall be inspected. " * 30
        self.assertTrue(said(long)[0].endswith("...” [confirm: logistics]"))
        self.assertLess(len(said(long)[0]), 520)

    def test_the_number_of_a_clause_is_not_quoted_and_a_figure_is(self):
        for text, ident, words in (
                ("5.2 Goods shall be dry.", "5.2", "Goods shall be dry."), ("5.2(a) Goods", "5.2(a)", "Goods"), ("(ii) Goods", "5.1(b)(ii)", "Goods"),
                ("C2.3 Goods", "C2.3", "Goods"), ("3. Goods", "5.1 item 3", "Goods"), ("3、板块竖放", "item 3", "板块竖放"), ("3.1单元板块", "3.1", "单元板块"),
                ("（二）板块竖放", "一（二）", "板块竖放"), ("2、板块竖放", "一（二）2", "板块竖放"), ("第五条 板块竖放", "第五条", "板块竖放"), ("a) Goods", "7.2(a)", "Goods"),
                ("(1) Pls use 40'HC only.", '(1) "Pls use 40\'HC only."', "Pls use 40'HC only."), ("1.2 Goods", "Section 6 Clause 1.2", "Goods"),
                ("| 4.9 | Loads | 24 t |", "Table 4-1 row 4.9", "Loads | 24 t"), ("| Loads | 24 t |", "Table 4-1 row 2", "Loads | 24 t"),
                # what looks like a second number is the tender's own word
                ("5.3 B2 loading bay: vehicles", "5.3", "B2 loading bay: vehicles"), ("5.4 L3 deliveries only", "5.4", "L3 deliveries only"),
                ("5.2 1.6吨是每个钢架的最大重量。", "5.2", "1.6吨是每个钢架的最大重量。"), ("5.3 8.00至17.00为送货时间", "5.3", "8.00至17.00为送货时间"),
                ("5.2 5.2 m is the most.", "5.2", "5.2 m is the most."), ("CW01 to CW12 stand upright.", '"CW01 to CW12 stand upright."', "CW01 to CW12 stand upright."),
                ("20 ft containers only.", '"20 ft containers only."', "20 ft containers only."), ("2.5 t is the limit.", "", "2.5 t is the limit.")):
            self.assertEqual(words, link_view._own_words(text, ident), text)

    def test_two_clauses_with_one_number_keep_their_words(self):
        record = good_record()
        record["clauses"] += [{"clause": "1.2", "sha256": "a", "text": "1.2 Deliveries between 9 am and 4 pm."}, {"clause": "1.2", "sha256": "b", "text": "1.2 Stillages are padded."}]
        record["statements"] += [{**statement(6, "site_access", "human_required", "1.2"), "clause_sha256": "a"}, {**statement(7, "handling", "human_required", "1.2"), "clause_sha256": "b"}]
        rows = self.view(record, plan_with(READING))["statements"][5:]
        self.assertEqual(["1.2 Deliveries between 9 am and 4 pm.", "1.2 Stillages are padded."], [r["quote"] for r in rows])
        self.assertEqual([True, True], ["9 am and 4 pm" in rows[0]["reply"], "are padded" in rows[1]["reply"]])

    def test_one_clause_that_decides_the_count_is_named_first(self):
        # a pallet of sealant with a limit of 1,000 kg made 8 containers out of 2, on a page that looked like any other
        record = good_record()
        record["clauses"].append({"clause": "8.1", "text": "8.1 Panels shall be installed by mini crane with a capacity of 1 tonne."})
        record["plan"].update(containers_used=8, unit_limits=[{"clause": "8.1", "cite": "Clause 8.1", "limit_kg": 1000.0, "containers_without": 2}],
                              packaging_model={"kind": "stillage", "panels_per_unit": 1, "units": 48, "tare_kg_each": 390.0})
        en, zh = self.view(record, plan_with(READING)), self.view(record, plan_with(READING), "zh")
        self.assertEqual(("warn", "One clause decides this count: without Clause 8.1, 2 containers would be enough. Read that clause first, see “What the count rests on”."),
                         (en["headline"]["tone"], en["headline"]["next"]))
        self.assertIn("没有第 8.1 条的话，2 个柜就够", zh["headline"]["next"])
        self.assertEqual("Clause 8.1: no stillage above 1,000 kg. “Panels shall be installed by mini crane with a capacity of 1 tonne.” Without it, 2 containers would be "
                         "enough. Check that the clause means the loaded stillages.", en["basis"][2])
        self.assertEqual("第 8.1 条：每架不超过 1,000 kg。“Panels shall be installed by mini crane with a capacity of 1 tonne.”没有这一条的话，2 个柜就够。"
                         "请核对说的是不是装好板块的架。", zh["basis"][2])
        # two clauses that hold the count only together
        two = [{"clause": "8.1", "cite": "Clause 8.1", "limit_kg": 1000.0}, {"clause": "3.2.5", "cite": "Clause 3.2.5", "max_panels": 1}]
        record["plan"]["unit_limits"] = [{"clause": "8.1, 3.2.5", "cite": "Clause 8.1, 3.2.5", "together": two, "containers_without": 2}]
        en, zh = self.view(record, plan_with(READING)), self.view(record, plan_with(READING), "zh")
        self.assertIn("These clauses decide this count: without Clause 8.1 and Clause 3.2.5, 2 containers would be enough. Read them first", en["headline"]["next"])
        self.assertIn("没有第 8.1 条和第 3.2.5 条的话，2 个柜就够", zh["headline"]["next"])
        self.assertIn("Clause 3.2.5: at most 1 panel in each stillage. “Max 24 tonnes.” Without them, 2 containers would be enough.", en["basis"][2])
        record["plan"]["unit_limits"] = [{**two[0], "containers_without": 7}]           # a limit that costs one container is said below, not in the first line
        self.assertEqual("ok", self.view(record, plan_with(READING))["headline"]["tone"])

    def test_no_promise_where_the_plan_may_break_it(self):
        def row(kind, status, more=(), **figures):
            record = good_record()
            record["clauses"].append({"clause": "7.1", "text": "7.1 A loaded 20 ft container shall not exceed 10 tonnes and a loaded 40 ft container 12 tonnes."})
            record["statements"] += [statement(8, kind, status, "7.1", **figures), *more]
            return self.view(record, plan_with(READING)), self.view(record, plan_with(READING), "zh")

        several = dict(limit_kg=[10000.0, 12000.0], limit_basis="gross", max_gross_kg=12210.0, max_cargo_kg=8320.0, reason="several")
        en, zh = row("gross_mass", "human_required", **several)
        self.assertEqual("", en["statements"][5]["reply"])
        self.assertEqual("warn", en["headline"]["tone"])
        self.assertIn("The heaviest container (12,210 kg) is above a limit in Clause 7.1", en["headline"]["next"])
        self.assertIn("超过了第 7.1 条里的一个上限", zh["headline"]["next"])
        en, _ = row("gross_mass", "human_required", **{**several, "limit_kg": [24000.0, 26000.0]})
        self.assertTrue(en["statements"][5]["reply"].startswith("We will comply"))
        # another part of the clause was not placed: the bracket says so
        en, zh = row("handling", "human_required", [statement(9, "unplaced", "human_required", "7.1", quoted="...")])
        self.assertTrue(en["statements"][5]["reply"].endswith("[not checked against the plan; confirm: logistics]"))
        self.assertTrue(zh["statements"][5]["reply"].endswith("［排柜没有核对这一条，请物流确认］"))
        # panels that do not pass the door upright: no promise to ship them upright, and the hours can still be promised
        none = refused("panel_too_high_to_stand")
        none["clauses"].append({"clause": "7.1", "text": "7.1 Deliveries between 9 am and 4 pm."})
        none["statements"].append(statement(8, "site_access", "human_required", "7.1", "project manager"))
        said = [s["reply"] for s in self.view(none)["statements"]]
        self.assertEqual(["", "", "", True], [*said[:3], said[5].startswith("We will comply with Clause 7.1: “Deliveries")])

    def test_a_long_clause_is_quoted_by_its_figure(self):
        long = ("7.1 The Sub-Contractor shall design, supply, maintain and finally remove all stillages, slings, spreaders and protective covers. " + "The register shall list the owner of each. " * 9
                + "No loaded stillage shall weigh more than 1,000 kg. The register is handed over.")
        record = good_record()
        record["clauses"].append({"clause": "7.1", "text": long})
        record["statements"].append(statement(8, "per_package_limit", "human_required", "7.1", limit_kg=1000.0, limit_per="stillage", heaviest_unit_kg=775.0, heaviest_unit="stillage"))
        record["plan"].update(containers_used=8, unit_limits=[{"clause": "7.1", "cite": "Clause 7.1", "limit_kg": 1000.0, "containers_without": 2}])
        view = self.view(record, plan_with(READING))
        self.assertIn("“... No loaded stillage shall weigh more than 1,000 kg. ...”", view["basis"][-1])
        self.assertIn("“... No loaded stillage shall weigh more than 1,000 kg. ...” The heaviest planned stillage, with its panels, is 775 kg.", view["statements"][5]["reply"])

    def test_what_the_count_does_not_use_is_said_beside_it(self):
        record = good_record()
        record["clauses"].append({"clause": "3.3", "text": "3.3 Not more than 12 panels in one container."})
        record["statements"][1]["figures"]["load_rules"] = [{"clause": "3.3", "cite": "Clause 3.3"}]
        en, zh = self.view(record, plan_with(READING)), self.view(record, plan_with(READING), "zh")
        self.assertEqual("warn", en["headline"]["tone"])
        self.assertIn("Clause 3.3 sets a number the program did not use", en["headline"]["next"])
        self.assertIn("第 3.3 条里有程序没有用到的数字", zh["headline"]["next"])
        self.assertIn("Not used in the count, check it yourself: Clause 3.3. “Not more than 12 panels in one container.”", en["basis"])
        self.assertTrue(en["statements"][1]["reply"].endswith("[confirm: logistics; check it against Clause 3.3]"))
        self.assertTrue(zh["statements"][1]["reply"].endswith("［请物流确认，并对照第 3.3 条］"))
        flat = good_record()
        flat["statements"][1].update(status="gap")
        flat["statements"][1]["figures"]["reason"] = "laid_flat"
        for lang, word in (("en", "wants the panels lying flat"), ("zh", "要求板块平放")):
            view = self.view(flat, plan_with(READING), lang)
            self.assertEqual("stop", view["headline"]["tone"])
            self.assertIn(word, view["headline"]["next"])
            self.assertEqual("", view["statements"][1]["reply"])

    def test_a_limit_for_another_type_is_no_limit_of_this_one(self):
        record = good_record()
        record["statements"].append(statement(6, "gross_mass", "covered", "3.9", limit_kg=12000.0, limit_for="20GP", container_type="40HQ", reason="other_type"))
        view = self.view(record, plan_with(READING))
        self.assertIn("of 24,000 kg allowed", view["headline"]["text"])
        self.assertEqual("", view["statements"][5]["reply"])
        self.assertIn("没有用到这种柜", self.view(record, plan_with(READING), "zh")["statements"][5]["text"])

    def test_the_list_is_shown_as_it_was_read(self):
        record = good_record()
        record["panel_list_sample"] = [{"row": 5, "mark": "CW-01", "quantity": 8, "size_mm": [3900.0, 1500.0, 200.0], "weight_kg": 412.5}]
        self.assertEqual(["CW-01 (row 5): 8 pieces, 3,900 x 1,500 x 200 mm, 412.5 kg each"], self.view(record, plan_with(READING))["reading"]["sample"])
        self.assertEqual(["CW-01（第 5 行）：8 件，3,900 x 1,500 x 200 mm，每件 412.5 kg"], self.view(record, plan_with(READING), "zh")["reading"]["sample"])

    def test_the_mass_in_the_reply_is_the_mass_of_the_list(self):
        record = good_record()
        record["statements"][1]["figures"]["weight_basis"] = "gross"
        self.assertIn("160 pieces (10,720 kg gross)", self.view(record, plan_with(READING))["statements"][1]["reply"])
        self.assertIn("160 件（毛重 10,720 kg）", self.view(record, plan_with(READING), "zh")["statements"][1]["reply"])

    def test_places_are_named_in_chinese(self):
        for clause, cite, want in (("3.2.4", "Clause 3.2.4", "第 3.2.4 条"), ("p", 'the paragraph "采用 40HQ 高柜运输。"', "“采用 40HQ 高柜运输。”这一段"),
                                   ("t", "the table under '第四章 包装运输要求', row 4.1", "“第四章 包装运输要求”下面的表格，第 4.1 行"),
                                   ("Annex C row 3", "Annex C, row 3", "Annex C 第 3 行")):
            self.assertEqual(want, link_view.clause_name({"clause": clause, "cite": cite}, "zh"))
            self.assertEqual(cite, link_view.clause_name({"clause": clause, "cite": cite}, "en"))

    def test_a_limit_that_costs_containers_is_said(self):
        record = good_record()
        record["plan"].update(containers_used=3, load_limit={"max_cargo_kg": 20110.0, "limit_kg": 24000.0, "clause": "3.2.5", "cite": "Clause 3.2.5",
                                                             "containers_without": 2})
        record["statements"][1]["figures"]["containers_used"] = 3
        plan = plan_with(READING, packaging_model={"kind": "stillage", "panels_per_unit": 6, "units": 24, "tare_kg_each": 430.0})
        en, zh = self.view(record, plan), self.view(record, plan, "zh")
        self.assertEqual("Every container is kept within the 24,000 kg of Clause 3.2.5; without that limit 2 containers would be enough. “Max 24 tonnes.”", en["basis"][2])
        self.assertTrue(en["basis"][1].startswith("The panels stand upright in 24 stillages with up to 6 panels in each"), en["basis"])
        self.assertEqual("每柜都按第 3.2.5 条的上限 24,000 kg 来装；不守这个上限的话 2 个柜就够。“Max 24 tonnes.”", zh["basis"][2])
        self.assertTrue(zh["basis"][1].startswith("板块竖着放在架子里算：共 24 个架，每架最多 6 块"), zh["basis"])
        self.assertIn("每柜都没有超过第 3.2.5 条的 24,000 kg；不守这个上限的话 2 个柜就够", zh["statements"][1]["text"])

    def test_a_problem_that_is_named_asks_for_that_correction(self):
        # "upload one floor at a time to find the rows" was the advice below a list that named the row
        problem = {"row": 3, "mark": "B1", "code": "mass_per_area", "text": "Row 3 (B1): too heavy", "text_zh": "第 3 行（B1）：太重"}
        record = refused("mass_per_area", [problem])
        self.assertIn("Correct the points below", self.view(record, plan_with({**READING, "problems": [problem]}))["headline"]["next"])

    def test_clauses_nobody_used_are_shown(self):
        record = good_record()
        self.assertEqual([], self.view(record, plan_with(READING))["unused"])
        record["clauses_not_used"] = [{"clause": "3.2.9", "cite": "Clause 3.2.9", "text": "3.2.9 Empty stillages shall be returned within 7 days."}]
        for lang, where in (("en", "Clause 3.2.9: "), ("zh", "第 3.2.9 条：")):
            view = self.view(record, plan_with(READING), lang)
            self.assertEqual([where + "“3.2.9 Empty stillages shall be returned within 7 days.”"], view["unused"])      # the tender's words, as a quotation
            with zipfile.ZipFile(io.BytesIO(link_view.logistics_docx(record, view, tender="T.docx", panel_list="P.xlsx", lang=lang))) as z:
                self.assertIn("returned within 7 days", z.read("word/document.xml").decode("utf-8"))
        record["clauses_not_used"] *= 15
        self.assertEqual(13, len(self.view(record, plan_with(READING))["unused"]))
        self.assertIn("and 3 more", self.view(record, plan_with(READING))["unused"][-1])

    def test_over_the_limit_is_not_green(self):
        record = good_record()
        record["statements"][2] = statement(3, "gross_mass", "gap", "3.2.5", limit_kg=12000.0, max_cargo_kg=8320.0, max_gross_kg=12210.0)
        head = self.view(record, plan_with(READING))["headline"]
        self.assertEqual("stop", head["tone"])
        self.assertIn("Too heavy", head["next"])

    def test_the_strictest_of_two_limits_is_named(self):
        record = good_record()
        record["statements"].append(statement(6, "gross_mass", "partial", "3.9", limit_kg=20000.0, max_cargo_kg=8320.0, max_gross_kg=12210.0))
        self.assertIn("of 20,000 kg allowed", self.view(record, plan_with(READING))["headline"]["text"])

    def test_pieces_missing_from_the_plan_stop_the_count(self):
        record = good_record()
        record["plan"]["conservation"]["pieces_in"] = 148
        for lang in link_view.LANGS:
            head = self.view(record, plan_with(READING), lang)["headline"]
            self.assertEqual("stop", head["tone"])
            self.assertIn("148", head["next"])
            self.assertIn("160", head["next"])

    def test_rows_or_sheets_left_out_are_a_warning(self):
        for extra in ({"rows_not_used": [{"row": 5, "mark": "P04", "why": "it has no weight and no size"}]},
                      {"sheets_not_read": [{"name": "Level 9-12", "rows": 4, "looks_like_list": True}]}):
            view = self.view(good_record(), plan_with({**READING, **extra}))
            self.assertEqual("warn", view["headline"]["tone"], extra)
        self.assertEqual("ok", self.view(good_record(), plan_with(READING))["headline"]["tone"], "a cover sheet is no warning")
        # a floor heading, a note and a signature are named below and hold no goods: a warning over every real list warns of nothing
        quiet = [{"row": 2, "mark": "LEVEL 5", "why": "a heading", "kind": "heading"}, {"row": 9, "mark": "Prepared by: Tan", "why": "a signature", "kind": "signature"}]
        view = self.view(good_record(), plan_with({**READING, "rows_not_used": quiet}))
        self.assertEqual(("ok", 2, 0), (view["headline"]["tone"], len(view["reading"]["rows_not_used"]), view["reading"]["rows_missing"]))
        # what the program assumed and a person has to look at first
        odd = [{"code": "total_differs", "text": "The total row says 140 pieces, the rows add up to 136.", "text_zh": "合计写 140 件，各行加起来是 136 件。", "check": True}]
        self.assertIn("Check the list first", self.view(good_record(), plan_with({**READING, "assumptions": odd}))["headline"]["next"])
        self.assertIn("先核对清单", self.view(good_record(), plan_with({**READING, "assumptions": odd}), "zh")["headline"]["next"])

    def test_a_search_that_stopped_is_a_limit_and_not_a_count(self):
        record = good_record()
        record["plan"].update(can_fit=False, containers_used=9, n_boxes=40, per_container=[{"boxes": 4}] * 9)
        for search in ({"stopped_at": 9, "reason": "limit", "units_left": 4, "needed_at_least": 10}, {}):
            view = self.view(record, plan_with(READING, search=search) if search else plan_with(READING))
            head = view["headline"]
            self.assertEqual("stop", head["tone"])
            self.assertNotIn("9 x 40HQ", head["text"])
            self.assertIn("No container count", head["text"])
            self.assertIn("4 crates or stillages are left over", head["text"])
            self.assertIn("stopped at 9 containers. That is a limit of the program", head["next"])
            self.assertIn("one floor or one zone at a time", head["next"])
        self.assertIn("at least 10 are needed", self.view(record, plan_with(READING, search={"stopped_at": 9, "needed_at_least": 10, "reason": "limit"}))["headline"]["next"])

    def test_no_plan_says_what_to_do(self):
        head = self.view(refused("container_type_undecided"))["headline"]
        self.assertIn("Choose one in the box", head["next"])
        head = self.view(refused("container_type_undecided"), lang="zh")["headline"]
        self.assertIn("“柜型”里选一种", head["next"])
        for error in link_view._NO_PLAN:
            for lang in link_view.LANGS:
                head = self.view(refused(error), lang=lang)["headline"]
                self.assertTrue(head["text"] and head["next"], (error, lang))
                self.assertNotIn(error, head["text"] + head["next"])
                self.assertEqual(lang == "zh", bool(CJK.search(head["text"])))

    def test_nothing_for_programmers_and_no_none(self):
        cases = [(good_record(), plan_with(READING)), (refused("missing_weight"), None), (refused("never_seen_before"), None),
                 (refused("no_materials"), None), (good_record(), None)]
        for record, plan in cases:
            for lang in link_view.LANGS:
                text = json.dumps(self.view(record, plan, lang), ensure_ascii=False)
                for word in ("None", "can_fit", "geom_slot", "human_required\", \"status_label\": \"human", "lower bound", "never_seen_before", "no_materials"):
                    self.assertNotIn(word, text, (lang, word))


class Reading(unittest.TestCase):
    def block(self, record, reading, lang="en"):
        return link_view.build_view(record, plan_with(reading), lang=lang)["reading"]

    def test_everything_read_from_the_list_is_told(self):
        reading = {**READING, "rows_not_used": [{"row": 9, "mark": "P07", "why": "quantity is 0"}],
                   "assumptions": [{"code": "quantity_column_missing", "text": "No quantity column: each row counted as 1 piece", "rows": []},
                                   {"code": "cell_unit_converted", "text": "0.45 t read as 450 kg", "rows": [5, 6]}],
                   "problems": [{"row": 5, "mark": "P04", "field": "weight_kg", "value": "TBC", "text": "The weight 'TBC' is not a number."}]}
        en = self.block(good_record(), reading)
        facts = dict(en["facts"])
        self.assertEqual({"Sheet": "Level 5-8", "Sheets not read": "Cover (3 rows)", "Header found in row": "4", "Rows used": "60", "Pieces": "160",
                          "Mass": "10,720 kg", "Total rows left out": "Row 65 (TOTAL)", "Columns not read": "Zone"}, facts)
        self.assertEqual(["Row 9 (P07): quantity is 0"], en["rows_not_used"])
        self.assertEqual("0.45 t read as 450 kg (rows 5, 6)", en["assumptions"][1])
        self.assertEqual(["Row 5 (P04): The weight 'TBC' is not a number."], en["problems"])
        zh = self.block(good_record(), reading, "zh")
        self.assertEqual(["第 5 行（P04）：重量写的是“TBC”，程序不能用：请改成数字"], zh["problems"])
        self.assertEqual("清单没有数量列，每一行按 1 件计算", zh["assumptions"][0])
        self.assertEqual("60", dict(zh["facts"])["用到的行"])

    def test_the_reader_s_own_chinese_goes_first(self):
        reading = {**READING, "problems": [{"row": 3, "mark": "A", "field": "size", "value": None, "text": "Row 3 (A) has no size.", "text_zh": "第 3 行（A）没有尺寸。"}],
                   "rows_not_used": [{"row": 4, "mark": "B", "why": "x", "why_zh": "这是标题"}],
                   "assumptions": [{"code": "new", "text": "y", "text_zh": "中文假设", "rows": [1]}]}
        zh = self.block(good_record(), reading, "zh")
        self.assertEqual((["第 3 行（A）没有尺寸。"], ["第 4 行（B）：这是标题"], ["中文假设"]), (zh["problems"], zh["rows_not_used"], zh["assumptions"]))
        self.assertEqual(["Row 3 (A) has no size."], self.block(good_record(), reading)["problems"])

    def test_absent_fields_show_nothing(self):
        got = self.block(good_record(), {})
        self.assertEqual(([], [], []), (got["rows_not_used"], got["assumptions"], got["problems"]))
        self.assertEqual({"Pieces", "Mass", "Rows used", "Columns not read"}, {k for k, _ in got["facts"]})     # from the plan itself

    def test_one_problem_in_many_rows_is_said_once(self):
        ask = "Automatic boxing would split an individual source piece."
        many = [{"id": f"CW-{n}", "sheet_row": n, "reason": "physical_split_not_authorized", "ask": ask} for n in range(5, 19)]
        for lang in link_view.LANGS:
            got = link_view.build_view(refused("physical_split_not_authorized", needs_human=many), None, lang=lang)["reading"]["problems"]
            self.assertEqual(1, len(got), got)
            self.assertIn("14", got[0])
            self.assertIn("CW-5", got[0])
        two = link_view.build_view(refused("missing_weight", needs_human=[
            {"id": "A", "sheet_row": 2, "reason": "missing_weight", "ask": "Row 2 (A) has no usable weight."},
            {"id": "B", "sheet_row": 3, "reason": "missing_weight", "ask": "Row 3 (B) has no usable weight."}]), None)["reading"]["problems"]
        self.assertEqual(["Row 2 (A) has no usable weight.", "Row 3 (B) has no usable weight."], two)

    def test_a_row_named_by_the_reader_is_not_asked_twice(self):
        record = refused("missing_weight", [{"row": 2, "rows": [2, 3, 4, 5], "mark": "A", "field": "weight", "text": "4 rows have the same problem."}],
                         [{"id": "B", "sheet_row": 3, "reason": "missing_weight", "ask": "again"}, {"id": "Z", "sheet_row": 9, "reason": "oversize_for_container", "ask": "Row 9 (Z) is too long."}])
        self.assertEqual(["Row 2 (A): 4 rows have the same problem.", "Row 9 (Z) is too long."], link_view.build_view(record, None)["reading"]["problems"])

    def test_header_without_rows_and_missing_columns(self):
        only_header = link_view.build_view(refused("no_materials"), plan_with({}))["reading"]["problems"]
        self.assertEqual(["The list has a header but no panel rows."], only_header)
        unread = link_view.build_view(refused("no_materials"), plan_with({"unmapped_columns": ["Foo"]}), lang="zh")["reading"]["problems"]
        self.assertEqual([link_view.COLUMNS_NEEDED[1]], unread)


class Statements(unittest.TestCase):
    def rows(self, lang, record=None):
        return link_view.build_view(record or good_record(), None, lang=lang)["statements"]

    def test_status_words(self):
        self.assertEqual(["covered", "partly covered", "partly covered", "needs a person", "needs a person"], [s["status_label"] for s in self.rows("en")])
        self.assertEqual(["已满足", "部分满足", "部分满足", "要由人来定", "要由人来定"], [s["status_label"] for s in self.rows("zh")])

    def test_chinese_sentences_come_from_the_figures(self):
        rows = self.rows("zh")
        self.assertEqual("第 3.2.4 条：清单上的 160 件（净重 10,720 kg）全部装进 2 个 40HQ 柜。柜数按程序假设的箱或架计算，和招标要求的包装不一定相同，请物流和包装方核实。", rows[1]["text"])
        self.assertIn("离上限还有 11,790 kg", rows[2]["text"])
        self.assertEqual("有资格的绑扎人员", rows[3]["owner"])
        self.assertEqual("We plan 2 x 40HQ for 160 pieces (10,720 kg net) (Clause 3.2.4). [confirm: logistics]", rows[1]["text_en"])
        self.assertIn("English sentence 5.", rows[4]["text"], "a kind without Chinese words is shown in English, not dropped")

    def test_every_kind_of_the_link_has_words_in_both_languages(self):
        from packing_assistant.tender_packing_link import KIND_TITLE

        for kind in KIND_TITLE:
            for lang in link_view.LANGS:
                self.assertIn(kind, link_view._TITLE[lang])
            for made in (good_record(), refused("missing_weight")):
                for clause in ("4.1", None):
                    for status in ("covered", "partial", "gap", "human_required"):
                        s = statement(1, kind, status, clause, limit_kg=20000.0, max_gross_kg=21000.0, max_cargo_kg=17000.0)
                        text = link_view.statement_zh(s, made)
                        self.assertTrue(CJK.search(text), (kind, clause, status))
                        self.assertNotIn("None", text, (kind, clause, status))

    def test_places_without_a_clause_number(self):
        s = {"clause": "line 41 of tender.docx", "cite": "line 41 of tender.docx"}
        self.assertEqual(("line 41 of tender.docx", "tender.docx 第 41 行"), (link_view.clause_name(s, "en"), link_view.clause_name(s, "zh")))
        self.assertEqual("第 4.4（5） 条", link_view.clause_name({"clause": "4.4（5）", "cite": "Clause 4.4（5）"}, "zh"))
        self.assertEqual("no clause", link_view.clause_name({"clause": None}, "en"))


class Changes(unittest.TestCase):
    BEFORE = {"panel_list": "P_ok.xlsx", "tender": "T.docx", "time": "2026-12-24T09:46:00+00:00"}

    def changed(self) -> dict:
        record = good_record()
        record["changes_since_previous"] = {
            "inputs_changed": [{"input": "panel_list"}, {"input": "plan"}],
            "changed": [{"id": "S2", "figures": {"containers_used": [6, 8], "pieces": [24, 30], "container_type": [None, "40HQ"]}}],
            "withdrawn": [{"key": "storage@3.9", "label": "earlier S9"}], "new": [], "unchanged": [], "needs_reconfirmation": ["S2"], "summary": "x None"}
        return record

    def test_the_earlier_run_is_named(self):
        got = link_view.build_view(self.changed(), None, compared=self.BEFORE)
        self.assertRegex(got["changes"]["title"], r"^Compared with P_ok\.xlsx, 24 Dec 2026, \d\d:46$")
        text = " ".join(got["changes"]["lines"])
        self.assertIn("Changed: the panel list; containers 6 → 8; pieces 24 → 30.", text)
        self.assertIn("Check again: S2", text)
        self.assertIn("Storage on or near the site (3.9)", text)
        self.assertNotIn("None", text)
        self.assertEqual([False, True], [s["stale"] for s in got["statements"][:2]])
        zh = link_view.build_view(self.changed(), None, compared=self.BEFORE, lang="zh")["changes"]
        self.assertIn("和“P_ok.xlsx”比较", zh["title"])
        self.assertIn("柜数 6 → 8", " ".join(zh["lines"]))

    def test_without_a_plan_nothing_was_checked(self):
        record = self.changed()
        record["plan"] = None
        got = link_view.build_view(record, None, compared=self.BEFORE)["changes"]
        self.assertIn("No plan was made this time, so the change could not be checked", got["lines"][0])
        self.assertEqual("stale", got["tone"])

    def test_first_run_and_no_change(self):
        self.assertEqual("none", link_view.build_view(good_record(), None)["changes"]["tone"])
        record = good_record()
        record["changes_since_previous"] = {"inputs_changed": [], "changed": [], "withdrawn": [], "needs_reconfirmation": []}
        self.assertEqual(["Both files are the same as before."], link_view.build_view(record, None, compared=self.BEFORE)["changes"]["lines"])


class Packaging(unittest.TestCase):
    def test_the_model_behind_the_count(self):
        model = {"kind": "stillage", "panels_per_unit": 6, "units": 4, "tare_kg_each": 430.0, "text": "The planner's own long text."}
        self.assertEqual("The panels stand upright in 4 stillages with up to 6 panels in each; an empty stillage is taken as 430 kg. These are "
                         "assumptions: check them with your packer.", link_view.packaging_line(good_record(), {"packaging_model": model}, "en"))
        self.assertEqual("板块竖着放在架子里算：共 4 个架，每架最多 6 块，每个空架按 430 kg 算。这些是程序的假设，请和包装方核对。",
                         link_view.packaging_line(good_record(), {"packaging_model": model}, "zh"))
        mixed = {**model, "crates": 2}
        self.assertIn("; 2 crates for the other pieces", link_view.packaging_line({}, {"packaging_model": mixed}, "en"))
        self.assertIn("不是平板的货另装 2 个箱", link_view.packaging_line({}, {"packaging_model": mixed}, "zh"))
        crates = {"kind": "crate", "panels_per_unit": 1, "units": 24, "tare_kg_each": 195.7}
        self.assertIn("can be lower", link_view.packaging_line({}, {"packaging_model": crates}, "en"))
        self.assertIn("实际柜数可能更少", link_view.packaging_line({}, {"packaging_model": crates}, "zh"))
        self.assertEqual("Something new.", link_view.packaging_line({}, {"packaging_model": {"kind": "bag", "text": "Something new."}}, "zh"))
        self.assertEqual("", link_view.packaging_line(good_record(), {}, "en"), "24 crates for 160 pieces is not one panel per crate")
        record = good_record()
        record["plan"]["n_boxes"] = 160
        self.assertIn("one panel per crate", link_view.packaging_line(record, {}, "en"))
        standing = {**model, "holder": "crate", "largest_unit_mm": [4400.0, 1150.0, 1850.0]}
        self.assertTrue(link_view.packaging_line({}, {"packaging_model": standing}, "en").startswith("The panels stand upright in 4 crates with up to 6 panels in each, up to "
                                                                                                      "4.40 m long, 1.15 m wide and 1.85 m high; an empty crate is taken as 430 kg"))
        self.assertTrue(link_view.packaging_line({}, {"packaging_model": standing}, "zh").startswith("板块竖着放在木箱里算：共 4 个箱，每箱最多 6 块，最大 4.40 × 1.15 × 1.85 米"))


class WordFiles(unittest.TestCase):
    def parts(self, data: bytes) -> dict:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertIsNone(z.testzip())
            return {n: ET.fromstring(z.read(n)) for n in z.namelist()}

    def test_the_structure_word_asks_for(self):
        view = link_view.build_view(good_record(), plan_with(READING))
        parts = self.parts(link_view.logistics_docx(good_record(), view, tender="招标 A&B <1>.docx", panel_list="P.xlsx"))
        types = {(e.get("PartName") or e.get("Extension")): e.get("ContentType") for e in parts["[Content_Types].xml"]}
        for name in parts:
            self.assertTrue("/" + name in types or name.rsplit(".", 1)[-1] in types or name == "[Content_Types].xml", name)
        targets = [r.get("Target") for r in parts["_rels/.rels"]] + ["word/" + r.get("Target") for r in parts["word/_rels/document.xml.rels"]]
        self.assertTrue(set(targets) <= set(parts), targets)
        body = parts["word/document.xml"].find(W + "body")
        self.assertEqual(W + "sectPr", body[-1].tag, "the last section closes the document")
        styles = {s.get(W + "styleId") for s in parts["word/styles.xml"].iter(W + "style")}
        self.assertTrue({p.get(W + "val") for p in body.iter(W + "pStyle")} <= styles)
        table = body.find(W + "tbl")
        order = [e.tag for e in table][:2]
        self.assertEqual([W + "tblPr", W + "tblGrid"], order)
        columns = len(table.find(W + "tblGrid"))
        rows = table.findall(W + "tr")
        self.assertEqual(1 + 5, len(rows))
        for row in rows:
            cells = row.findall(W + "tc")
            self.assertEqual(columns, len(cells))
            for cell in cells:
                self.assertEqual(W + "p", cell[-1].tag, "a cell ends with a paragraph")
        self.assertIsNotNone(rows[0].find(f"{W}trPr/{W}tblHeader"))
        text = "".join(t.text or "" for t in body.iter(W + "t"))
        for word in ("招标 A&B <1>.docx", "[TO FILL: your company]", "160 pieces, 10,720 kg, 2 x 40HQ", "English sentence 3.", "partly covered", "Max 24 tonnes."):
            self.assertIn(word, text)
        for word in ("sha256", "Harbourline", "submit_blocked", "human_required", "GeBIZ"):
            self.assertNotIn(word, text)

    def test_word_s_own_library_reads_it(self):
        try:
            import docx
        except ImportError:
            self.skipTest("python-docx is not installed (it is not in the pack either)")
        for lang in link_view.LANGS:
            view = link_view.build_view(good_record(), plan_with(READING), lang=lang)
            doc = docx.Document(io.BytesIO(link_view.logistics_docx(good_record(), view, tender="T.docx", panel_list="P.xlsx", lang=lang)))
            self.assertEqual("Title", doc.paragraphs[0].style.name)
            self.assertEqual(list(link_view._WORD[lang]["head"]), [c.text for c in doc.tables[0].rows[0].cells])
            self.assertEqual("S3", doc.tables[0].rows[3].cells[0].text)
            self.assertEqual(2, len(doc.sections))
            self.assertGreater(doc.sections[1].page_width, doc.sections[1].page_height)

    def test_odd_characters_and_wrong_rows(self):
        doc = WordFile("a\x0bb\ud800")
        doc.table(["x"], [["1\n2"]], [1])
        self.parts(doc.to_bytes())
        with self.assertRaises(ValueError):
            doc.table(["x", "y"], [["1"]], [1, 1])
        self.assertEqual(WordFile("t").to_bytes(), WordFile("t").to_bytes())


class Words(unittest.TestCase):
    def test_what_the_tender_said_in_full_stays_whole_in_chinese(self):
        # split at its comma, the sentence became "专用架": a requirement the tender does not make
        self.assertEqual(link_view._asks_zh('steel stillages, "Stillages shall not be stacked more than two high, ever.", no stacking'),
                         "钢架、“Stillages shall not be stacked more than two high, ever.”、不得叠放")
        self.assertEqual(link_view._access_zh('no deliveries between 7.30 am and 9.30 am, working hours 8 am to 5 pm, "Working hours are agreed on Site."'),
                         "不得送货 between 7.30 am and 9.30 am, 工作时间 8 am to 5 pm, “Working hours are agreed on Site.”")


class OwnBidBook(unittest.TestCase):
    PRIVATE = "Invitation to tender\nFacade Works for Harbour Tower\n3.2.4 Panels shall be delivered in 40HQ containers.\n"
    PUBLIC = ("GeBIZ", "PSSCOC", "Public Sector", "BCA", "Building and Construction Authority", "Singapore", "Harbourline", "demo", "S$",
              "Green Mark", "bizSAFE", "UEN", "SS 654", "Periodic")

    def test_somebody_else_s_tender_gets_no_demo_company_and_no_public_sector_words(self):
        with bidder_scope(OWN_BIDDER):
            book = build_sg_facade_bidbook(tender_text=self.PRIVATE, logistics_section="## 6. Logistics & Packing\n")
        self.assertIn("[TO FILL: your company]", book["markdown"])
        self.assertEqual("Facade Works for Harbour Tower", book["project_title"])
        self.assertEqual([], [w for w in self.PUBLIC if w in book["markdown"]])

    def test_words_the_tender_itself_uses_stay(self):
        text = self.PRIVATE + "Tenders are submitted through GeBIZ under the PSSCOC, Singapore. BCA workhead CR16. bizSAFE level 3.\n"
        book = build_sg_facade_bidbook(tender_text=text, bidder=OWN_BIDDER)["markdown"]
        for word in ("GeBIZ", "PSSCOC", "BCA workhead", "bizSAFE", "S$ [TO FILL]", "UEN"):
            self.assertIn(word, book)
        self.assertNotIn("Harbourline", book)
        self.assertNotIn("Green Mark", book, "this tender does not name it")

    def test_the_demo_keeps_its_company(self):
        demo = build_sg_facade_bidbook(tender_text="SYNTHETIC\nGlass Tower Package\n", logistics_section="## 6. x\n")
        self.assertIn(DEMO_BIDDER["legal_name"], demo["markdown"])
        self.assertIn("Not for GeBIZ submission", demo["markdown"])
        linked = build_sg_facade_bidbook(tender_text=self.PRIVATE, logistics_section="## 6. x\n")       # the CLI, own files
        self.assertNotIn(DEMO_BIDDER["legal_name"], linked["markdown"])

    def test_project_name_of_a_chinese_tender(self):
        from packing_assistant.bidbook.sg_facade import own_project_title

        self.assertEqual("虚构大厦幕墙工程招标文件", own_project_title("招标文件\n招标编号：XN-2026-018。招标人：虚构建设有限公司。\n虚构大厦幕墙工程招标文件\n"))
        self.assertEqual("[TO FILL: project]", own_project_title("招标编号：XN-2026-018。\n4.1 包装要求\n"))

    def test_no_lower_bound_for_people(self):
        for section in (None, "## 6. x\n"):
            text = build_sg_facade_bidbook(tender_text="a", packing_summary={"n0": 6, "can_fit": True}, logistics_section=section)["markdown"]
            self.assertNotIn("ower bound", text)


class Strings(unittest.TestCase):
    ALL = json.loads((ROOT / "gateway" / "pages" / "strings.json").read_text(encoding="utf-8"))

    def test_both_languages_have_the_same_sentences_and_blanks(self):
        en, zh = self.ALL["en"], self.ALL["zh"]
        self.assertEqual(en.keys(), zh.keys())
        for part in en:
            self.assertEqual(en[part].keys(), zh[part].keys(), part)
            for key, text in en[part].items():
                blanks = set(re.findall(r"\{(\w+)\}", text))
                self.assertTrue(set(re.findall(r"\{(\w+)\}", zh[part][key])) <= blanks | {"file", "which"}, (part, key))
                if key != "language":
                    self.assertIsNone(CJK.search(text), (part, key))
                if key not in ("language", "languageHref"):
                    self.assertTrue(CJK.search(zh[part][key]), (part, key))

    def test_the_html_says_what_the_strings_say(self):
        html = (ROOT / "gateway" / "pages" / "demo.html").read_text(encoding="utf-8")
        used = re.findall(r'data-t="(\w+)"[^>]*>([^<]*)<', html)
        self.assertGreater(len(used), 20)
        for key, text in used:
            self.assertIn(key, self.ALL["en"]["page"])
            shown = self.ALL["en"]["page"][key]
            self.assertTrue(shown.startswith(re.sub(r"[).]+$", "", text)), (key, text))

    def test_the_script_uses_only_known_sentences(self):
        script = (ROOT / "gateway" / "pages" / "demo.js").read_text(encoding="utf-8")
        self.assertIsNone(CJK.search(script))
        self.assertNotIn("innerHTML", script)
        for key in re.findall(r'\bt\("(\w+)"', script) + re.findall(r'\bT\.(\w+)', script):
            self.assertIn(key, self.ALL["en"]["page"], key)

    def test_no_words_for_programmers(self):
        for lang, parts in self.ALL.items():
            for key, text in {**parts["errors"], **parts["page"]}.items():
                if not key.startswith("tech"):
                    self.assertIsNone(re.search(r"HTTP|\bNUL\b|sha256|server|can_fit|geom_slot|None|lower bound|human_required", text), (lang, key))


if __name__ == "__main__":
    unittest.main()
