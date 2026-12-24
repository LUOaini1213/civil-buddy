#!/usr/bin/env python3
"""The tender and the packing as one linked run (packing_assistant/tender_packing_link.py), on SYNTHETIC files.

  container   the plan is made in the type the tender's clause names (40HQ, and 40GP for a variant), 40HQ by default
              when it names none (said so); a type the planner cannot model (40OT, 40FR), a size with no type
              ("40-foot") or a type in a sentence that also says "not" gets no plan and goes to a person, who may name
              the type in the request (planned as asked; a clause naming another type is then never covered)
  no fit      24 panels in 20GP do not fit (18 of 24 crates placed): no statement is covered, no count or mass stated
  gates       a blank weight or a "10/12" quantity stops the plan and the row is named in the statements
  mass        a per-container mass clause is checked against the plan's per-container figures: within the limit,
              over it (gap), and on a cargo-only basis
  never       securing / lashing (CTU Code), A-frame stillages / upright / no stacking and delivery sequencing are never
              "covered"; crate structure pending detailed design stays with a person
  linked      a changed panel list (rev B) re-run names the statements that changed (containers 6 -> 8) and the inputs
              that moved; the same inputs change nothing; a clause removed from the tender withdraws its statement
  entry       English and Chinese trigger phrases reach it in steps mode (no model key) and write the matrix, the
              English bid-book and tender-packing-link.json; pack-ship takes the container type typed in the request
  gateway     /api/tender/delivery says materials_source = "sample" when it packs its canned materials, and takes the
              container type from the tender when the request gives none
  demo        scripts/demo_facade.py exits 0 and prints the link
No model and no network.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for _key in [k for k in os.environ if k.endswith("_API_KEY")] + ["CIVIL_SANDBOX", "CIVIL_APPROVAL", "CIVIL_JOB_ROOT"]:
    os.environ.pop(_key, None)
os.environ["CIVIL_AGENT_MODE"] = "steps"

FIXTURES = ROOT / "examples" / "facade-demo"
ITT = (FIXTURES / "facade_itt_doc.md").read_text(encoding="utf-8")
CONTAINER_CLAUSE = "4.8 Containers: panels fabricated overseas shall be shipped and delivered to site in 40HQ (40 ft high cube) containers."
MASS_CLAUSE = ("4.9 Container gross mass: the gross mass of each loaded container, including the container tare, shall not exceed "
               "20,000 kg to suit the site hoisting and road haulage arrangements.")
SEQUENCE_CLAUSE = ("4.11 Delivery sequence: deliveries shall be sequenced to the approved installation programme, floor by floor, "
                   "and each delivery shall be notified to the Main Contractor 48 hours in advance.")
HANDLING_CLAUSE = ("4.7 Packing and delivery: unitised panels shall be transported upright on steel A-frame stillages with the "
                   "glass faces protected; glazed panels shall not be stacked.")


def variant(**replace: str) -> str:
    text = ITT
    for old, new in replace.items():
        clause = {"container": CONTAINER_CLAUSE, "mass": MASS_CLAUSE, "sequence": SEQUENCE_CLAUSE, "handling": HANDLING_CLAUSE}[old]
        assert clause in text, old
        text = text.replace(clause, new)
    return text


class Link(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from packing_assistant.runtime import workspace

        cls.tmp = tempfile.TemporaryDirectory(prefix="tender-link-test-")
        cls.job = Path(cls.tmp.name).resolve() / "job"
        (cls.job / "inputs").mkdir(parents=True)
        for name in ("facade_itt_doc.md", "facade_panels.xlsx", "facade_panels_rev_b.xlsx"):
            shutil.copyfile(FIXTURES / name, cls.job / name)
        variants = {
            "itt_40gp.md": variant(container=CONTAINER_CLAUSE.replace("40HQ (40 ft high cube)", "40GP")),
            "itt_open_top.md": variant(container=CONTAINER_CLAUSE.replace("40HQ (40 ft high cube)", "40 ft open top")),
            "itt_no_type.md": variant(container="4.8 Containers: panels fabricated overseas shall be shipped to site in containers."),
            "itt_mass_6t.md": variant(mass=MASS_CLAUSE.replace("20,000 kg", "6,000 kg")),
            "itt_mass_5t.md": variant(mass=MASS_CLAUSE.replace("20,000 kg", "5,000 kg")),
            "itt_two_panels.md": ITT.replace("on steel A-frame stillages with", "on steel A-frame stillages, no more than 2 panels per stillage, with"),
            "itt_payload.md": variant(mass="4.9 Container payload: the maximum payload of each loaded container shall not exceed 2,500 kg."),
            "itt_plain.md": variant(handling="4.7 Packing: panels shall be packed in crates."),
            "itt_no_sequence.md": variant(sequence="4.11 Deliveries shall be notified to the Main Contractor in advance."),
            "itt_20gp.md": variant(container=CONTAINER_CLAUSE.replace("40HQ (40 ft high cube)", "20GP")),
            "itt_40fr.md": variant(container=CONTAINER_CLAUSE.replace("40HQ (40 ft high cube)", "40FR")),
            "itt_size_only.md": variant(container=CONTAINER_CLAUSE.replace("40HQ (40 ft high cube)", "40-foot")),
            "itt_not_stacked.md": variant(container="4.8 Containers: panels shall be shipped in 40HQ containers and shall not be stacked."),
        }
        for name, text in variants.items():
            (cls.job / name).write_text(text, encoding="utf-8")
        import openpyxl

        head = ["id", "name", "quantity", "weight_kg", "total_weight_kg", "length_mm", "width_mm", "height_mm", "note"]
        good = ["P01", "Unitised panel L5 (SYNTHETIC)", 6, 450, 2700, 4200, 1500, 250, "glass"]
        for name, bad in (("panels_blank_weight.xlsx", ["P02", "Unitised panel L6 (SYNTHETIC)", 6, None, None, 4200, 1500, 250, "glass"]),
                          ("panels_qty_10_12.xlsx", ["P02", "Unitised panel L6 (SYNTHETIC)", "10/12", 450, None, 4200, 1500, 250, "glass"])):
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "materials"
            for row in (head, good, bad):
                ws.append(row)
            wb.save(cls.job / name)
        (cls.job / "CIVIL.md").write_text("# CIVIL.md\n\n- 项目：合成示例办公楼幕墙分包\n- 辖区：SG\n", encoding="utf-8")
        cls.cwd = Path.cwd()
        home = patch.object(Path, "home", return_value=Path(cls.tmp.name) / "no-home")
        home.start()
        cls.addClassCleanup(home.stop)
        os.chdir(cls.job)
        workspace.activate(cls.job)

    @classmethod
    def tearDownClass(cls):
        from packing_assistant.runtime import workspace

        workspace.deactivate()
        os.chdir(cls.cwd)
        cls.tmp.cleanup()

    def link(self, tender: str = "facade_itt_doc.md", panels: str = "facade_panels.xlsx", previous=None, container_type=None):
        from packing_assistant.tender_packing_link import run_link

        return run_link(str(self.job / tender), str(self.job / panels), previous=previous, container_type=container_type)

    @staticmethod
    def by_kind(out):
        return {s["kind"]: s for s in out["statements"]}

    # container type ------------------------------------------------------------------------------------------
    def test_plan_is_made_in_the_type_the_clause_names(self):
        out = self.link()
        record = out["record"]
        self.assertEqual(record["container"], {"type": "40HQ", "source": "tender_clause", "clause": "4.8",
                                               "reason": "Container type 40HQ taken from Clause 4.8."})
        self.assertEqual(out["plan"]["container_type"], "40HQ")
        self.assertEqual(self.by_kind(out)["container_type"]["status"], "covered")
        other = self.link("itt_40gp.md")
        self.assertEqual(other["record"]["container"]["type"], "40GP")
        self.assertEqual(other["plan"]["container_type"], "40GP")          # not the 40HQ default
        self.assertEqual(self.by_kind(other)["container_type"]["figures"]["plan_container_type"], "40GP")

    def test_no_type_in_the_tender_is_the_default_said_so(self):
        out = self.link("itt_no_type.md")
        self.assertEqual(out["record"]["container"]["source"], "default")
        self.assertIn("The program did not recognise a container type in the tender", out["record"]["container"]["reason"])
        self.assertIsNone(re.search(r"ITT names no|ITT does not name|was found in the ITT", out["bidbook_markdown"]))    # it may well name one
        row = self.by_kind(out)["container_type"]
        self.assertEqual(row["status"], "human_required")
        self.assertIn("planner's default", row["text"])
        self.assertIsNone(row["clause"])

    def test_a_type_the_planner_cannot_model_gets_no_plan(self):
        out = self.link("itt_open_top.md")
        record = out["record"]
        self.assertIsNone(record["container"]["type"])
        self.assertIn("40OT", record["container"]["reason"])
        self.assertIsNone(out["plan"])
        self.assertIsNone(record["plan"])
        self.assertIsNone(record["inputs"]["plan"]["sha256"])
        self.assertTrue(all(s["status"] != "covered" for s in out["statements"]), out["statements"])
        self.assertTrue(self.by_kind(out)["containers_used"]["placeholder"])
        self.assertIn("No plan", out["reply"])
        self.assertNotIn("pack-plan.json", [d["name"] for d in out["deliverables"]])
        self.assertIsNone(self.link("itt_40fr.md")["plan"])                  # 40FR: the planner has no flat rack

    def test_a_plan_that_does_not_fit_evidences_nothing(self):
        # 24 panels in 20GP take 4 containers (8 stillages, 2 in each). The planner is held at 3, so 2 stillages stay out.
        # Before the review fix S1 read "covered" and S2 said every piece was placed in the containers tried. The first users
        # read "9 x 20GP (DOES NOT FIT)" as nine containers: the number a search stopped at is no longer printed as a plan
        from packing_assistant.tools import pack_ship_solve

        self.assertEqual(self.link("itt_20gp.md")["plan"]["containers_used"], 4)
        real = pack_ship_solve.run_plan
        with patch.object(pack_ship_solve, "run_plan", lambda **call: real(**{**call, "max_containers": 3})):
            out = self.link("itt_20gp.md")
        self.assertIs(out["plan"]["can_fit"], False)
        kinds = self.by_kind(out)
        self.assertEqual(kinds["container_type"]["status"], "gap")
        self.assertEqual(kinds["containers_used"]["status"], "gap")
        self.assertTrue(kinds["containers_used"]["text"].startswith("[TO CONFIRM"), kinds["containers_used"]["text"])
        self.assertIn("hold 6 of the 8 stillages", kinds["containers_used"]["text"])
        self.assertNotIn("places the", kinds["containers_used"]["text"])
        self.assertEqual(kinds["gross_mass"]["status"], "human_required")
        self.assertNotIn("max_gross_kg", kinds["gross_mass"]["figures"])
        self.assertFalse([s for s in out["statements"] if s["status"] == "covered"], out["statements"])
        self.assertIn("No complete plan, so no count or mass is stated", out["reply"])
        self.assertIn("The program stopped at 3 containers", out["reply"])
        self.assertNotIn("containers_used", kinds["containers_used"]["figures"])
        for text in [out["reply"], out["bidbook_markdown"], *(s["text"] for s in out["statements"])]:
            self.assertIsNone(re.search(r"(?i)does not fit|can_fit|geom_slot|lower bound|Plan \d+ x", text), text[:300])

    def test_a_size_or_a_negated_sentence_is_not_a_type_to_plan_in(self):
        size = self.link("itt_size_only.md")
        self.assertIsNone(size["plan"])
        self.assertIn("40 ft containers without the type", size["record"]["container"]["reason"])
        self.assertEqual(self.by_kind(size)["container_type"]["clause"], "4.8")      # not "the ITT names no type"
        negated = self.link("itt_not_stacked.md")
        self.assertIsNone(negated["plan"])
        self.assertIn("does not decide whether that allows or excludes it", negated["record"]["container"]["reason"])
        for out in (size, negated):
            self.assertFalse([s for s in out["statements"] if s["status"] == "covered"])

    def test_a_type_named_in_the_request_is_planned_and_never_covers_another_clause(self):
        chosen = self.link("itt_size_only.md", container_type="40HQ")
        self.assertEqual((chosen["plan"]["container_type"], chosen["record"]["container"]["source"]), ("40HQ", "request"))
        kinds = self.by_kind(chosen)
        self.assertEqual(kinds["container_type"]["status"], "human_required")     # the clause says 40 ft, not 40HQ
        self.assertEqual(kinds["containers_used"]["status"], "human_required")
        self.assertIn("[TO CONFIRM", kinds["containers_used"]["text"])
        same = self.link(container_type="40HQ")                                   # the request agrees with Clause 4.8
        self.assertEqual(self.by_kind(same)["container_type"]["status"], "covered")
        self.assertEqual(self.by_kind(same)["containers_used"]["clause"], "4.8")
        other = self.link(container_type="40GP")                                  # the request overrides Clause 4.8
        self.assertEqual(other["plan"]["container_type"], "40GP")
        self.assertEqual(self.by_kind(other)["container_type"]["status"], "human_required")
        self.assertIsNone(self.link(container_type="40FR")["plan"])

    def test_needs_human_rows_stop_the_plan_and_are_named(self):
        for panels, reason, said in (("panels_blank_weight.xlsx", "missing_weight", "(P02) has no usable weight: give a gross weight"),
                                     ("panels_qty_10_12.xlsx", "invalid_quantity", "(P02): the quantity")):
            out = self.link(panels=panels)
            self.assertIsNone(out["record"]["plan"], panels)
            self.assertEqual((out["plan"]["source"], out["record"]["plan_refusal"]["error"]), ("needs_human", reason))
            self.assertNotIn("pack-plan.json", [d["name"] for d in out["deliverables"]])
            kinds = self.by_kind(out)
            self.assertIn("No plan yet. ", kinds["containers_used"]["text"])
            self.assertIn(said, kinds["containers_used"]["text"])
            for text in (out["reply"], out["bidbook_markdown"], *(s["text"] for s in out["statements"])):
                self.assertNotIn(reason, text)          # the planner's code is for programs, a person reads the question
            self.assertEqual(kinds["crate_structure"]["status"], "human_required")   # still one row, no plan behind it
            self.assertFalse([s for s in out["statements"] if s["status"] == "covered"], panels)

    # mass ----------------------------------------------------------------------------------------------------
    def test_mass_clause_is_checked_per_container(self):
        row = self.by_kind(self.link())["gross_mass"]
        f = row["figures"]
        self.assertEqual((f["limit_kg"], f["limit_basis"], f["max_cargo_kg"], f["container_tare_kg"], f["max_gross_kg"]),
                         (20000.0, "gross", 7120.0, 3890.0, 11010.0))      # 4 stillages x (3 x 450 + 430) kg
        self.assertEqual(f["margin_kg"], 8990.0)
        self.assertEqual(row["status"], "partial")            # the mass of the empty stillages is the planner's assumption
        self.assertIn("panels and stillages", row["text"])
        self.assertIn("[TO CONFIRM by logistics: the plan counts 430 kg for each empty stillage, which is an assumption", row["text"])
        # a limit below that is kept, with more containers: one stillage of 1,780 kg in each instead of four
        kept = self.link("itt_mass_6t.md")
        within = self.by_kind(kept)
        self.assertEqual((within["gross_mass"]["status"], within["gross_mass"]["figures"]["max_gross_kg"]), ("partial", 5670.0))
        self.assertEqual(within["containers_used"]["figures"]["containers_used"], 8)
        self.assertIn("No container is loaded above the 6,000 kg of Clause 4.9; without that limit 2 would be enough.", within["containers_used"]["text"])
        self.assertEqual(kept["record"]["plan"]["load_limit"], {"max_cargo_kg": 2110.0, "limit_kg": 6000.0, "clause": "4.9", "cite": "Clause 4.9", "basis": "gross",
                                                                "clause_sha256": within["gross_mass"]["clause_sha256"], "containers_without": 2})
        payload = self.by_kind(self.link("itt_payload.md"))["gross_mass"]
        self.assertEqual((payload["figures"]["limit_basis"], payload["status"], payload["figures"]["max_cargo_kg"]), ("cargo", "partial", 1780.0))
        # a limit that one stillage alone breaks: no number of containers helps, and the statement says so
        over = self.link("itt_mass_5t.md")
        self.assertEqual(self.by_kind(over)["gross_mass"]["status"], "gap")
        self.assertIn("exceeds the limit by 6,010 kg", self.by_kind(over)["gross_mass"]["text"])
        self.assertNotIn("load_limit", over["record"]["plan"])
        self.assertNotIn("load_limit", self.link()["record"]["plan"])           # 11,010 kg is within 20,000 kg: nothing to hold back
        plain = self.by_kind(self.link("itt_plain.md"))["gross_mass"]
        self.assertEqual(plain["status"], "partial")            # the panels stand in frames whose mass is the planner's assumption
        self.assertEqual(plain["figures"]["margin_kg"], 8990.0)

    # never covered -------------------------------------------------------------------------------------------
    def test_lashing_stillages_and_sequence_are_never_covered(self):
        for name in ("facade_itt_doc.md", "itt_40gp.md", "itt_plain.md", "itt_mass_6t.md", "itt_open_top.md"):
            out = self.link(name)
            for s in out["statements"]:
                if s["kind"] in ("securing", "handling", "delivery_sequence"):
                    self.assertEqual(s["status"], "human_required", (name, s))
                    self.assertTrue(s["placeholder"] and s["text"].startswith("[TO CONFIRM"), s)
        kinds = self.by_kind(self.link())
        self.assertEqual(kinds["securing"]["clause"], "4.10")
        self.assertIn("CTU", kinds["securing"]["text"])
        self.assertEqual(kinds["handling"]["clause"], "4.7")
        self.assertIn("stillages of its own size, which is an assumption and not a design", kinds["handling"]["text"])
        self.assertEqual(kinds["crate_structure"]["status"], "human_required")
        self.assertEqual(kinds["crate_structure"]["figures"]["pending_design"], 8)
        self.assertEqual(kinds["containers_used"]["status"], "partial")       # the planner's stillage, not the A-frame of 4.7
        self.assertEqual(kinds["containers_used"]["figures"]["containers_used"], 2)
        self.assertEqual(kinds["containers_used"]["clause"], "4.8")          # the count is tied to the clause it satisfies

    def test_bidbook_logistics_section_cites_clause_and_figure(self):
        out = self.link()
        book = out["bidbook_markdown"]
        section = book.split("## 6. Logistics & Packing (linked to the loading plan)", 1)[1].split("\n## 7.", 1)[0]
        for s in out["statements"]:
            self.assertIn(f"**{s['id']} (Clause {s['clause']}).**", section)
        self.assertIn("2 x 40HQ", section)
        self.assertIn("11,010 kg", section)
        self.assertIn("sha256", section)
        self.assertIn("S$ [TO FILL]", book)                  # price stays a person's job
        self.assertIn("| ITT 4.9 | Gross mass per loaded container (S3) |", book)
        self.assertNotIn("Delivery packing was **not run**", book)
        self.assertTrue(out["submit_blocked"])

    def test_the_english_bidbook_reads_in_english_and_says_it_is_synthetic(self):
        book = self.link()["bidbook_markdown"]
        lines = book.splitlines()
        self.assertEqual([line for line in lines if re.search(r"[㐀-鿿]", line)], [])      # no Chinese row left
        self.assertEqual(lines[0], "# Contractor's Proposal (Draft) — SYNTHETIC EXAMPLE - Facade Works Subcontract for "
                                   "Synthetic Office Tower")                                     # not "INVITATION TO TENDER"
        self.assertIn("> **SYNTHETIC.** The tender this draft answers is marked SYNTHETIC", book)
        for raw in ("can_fit =", "n0 =", "N0", "mid50", "type_source", "clause_names", "readiness:", "human_required"):
            self.assertNotIn(raw, book)
        self.assertIn("| Specialist method statement named in the tender |", book)
        self.assertIn("pending detailed design", book)
        self.assertIn("2 containers used; type 40HQ; 24 pieces; 10,800 kg net", book)
        self.assertNotIn("ower bound", book)                               # the planner's figure is an estimate, not a bound
        self.assertEqual((book.count("[TO FILL]"), book.count("S$ [TO FILL]")), (50, 12))       # qualifications and price
        from packing_assistant.bidbook.sg_facade import build_sg_facade_bidbook
        real = build_sg_facade_bidbook(tender_text="# INVITATION TO TENDER\n# Facade Works for Harbour Tower\n")
        self.assertNotIn("SYNTHETIC", real["markdown"])                    # the banner follows the tender, not the demo
        self.assertEqual((real["project_title"], real["synthetic"]), ("Facade Works for Harbour Tower", False))

    # stay linked -----------------------------------------------------------------------------------------------
    def test_changed_panel_list_names_the_stale_statements(self):
        first = self.link()
        self.assertIsNone(first["record"]["changes_since_previous"])
        again = self.link(previous=first["record"])
        same = again["record"]["changes_since_previous"]
        self.assertEqual((same["inputs_changed"], same["changed"], same["needs_reconfirmation"]), ([], [], []))
        rev_b = self.link(panels="facade_panels_rev_b.xlsx", previous=first["record"])
        changes = rev_b["record"]["changes_since_previous"]
        self.assertEqual([i["input"] for i in changes["inputs_changed"]], ["panel_list", "plan"])
        by_id = {c["id"]: c for c in changes["changed"]}
        self.assertEqual(by_id["S2"]["figures"]["containers_used"], [2, 3])
        self.assertEqual(by_id["S3"]["figures"]["max_cargo_kg"], [7120.0, 7540.0])
        self.assertIn("S2", changes["needs_reconfirmation"])
        self.assertIn("S3", changes["needs_reconfirmation"])
        self.assertIn("containers used 2 -> 3", changes["summary"])
        self.assertEqual([c["id"] for c in changes["unchanged"]], ["S1", "S5"])
        self.assertIn("Changed since the previous run", rev_b["bidbook_markdown"])
        dropped = self.link("itt_no_sequence.md", previous=first["record"])["record"]["changes_since_previous"]
        self.assertEqual([i["input"] for i in dropped["inputs_changed"]], ["tender"])
        self.assertEqual([w["key"] for w in dropped["withdrawn"]], ["delivery_sequence@4.11"])
        self.assertIn("withdrawn (remove from the bid): earlier S7 (Delivery sequence, Clause 4.11)", dropped["summary"])
        retyped = self.link("itt_20gp.md", previous=first["record"])["record"]["changes_since_previous"]    # tender: 40HQ -> 20GP
        self.assertEqual([i["input"] for i in retyped["inputs_changed"]], ["tender", "plan"])
        s1 = next(c for c in retyped["changed"] if c["key"] == "container_type@4.8")
        self.assertTrue(s1["clause_changed"])
        self.assertEqual(s1["status"], ["covered", "covered"])      # 24 panels in 20GP now have a complete plan
        self.assertEqual(s1["figures"]["plan_container_type"], ["40HQ", "20GP"])
        blocked = self.link(panels="panels_blank_weight.xlsx", previous=first["record"])["record"]["changes_since_previous"]
        self.assertEqual(blocked["withdrawn"], [])          # no plan now: every earlier statement is changed, none vanishes
        self.assertEqual(len(blocked["changed"]), 7 - len(blocked["unchanged"]))
        self.assertIn("S2", blocked["needs_reconfirmation"])

    def test_record_binds_statement_clause_figures_and_hashes(self):
        import hashlib
        import json

        out = self.link()
        record = json.loads(next(d["text"] for d in out["deliverables"] if d["name"] == "tender-packing-link.json"))
        self.assertEqual(record["inputs"]["tender"]["sha256"], hashlib.sha256((self.job / "facade_itt_doc.md").read_bytes()).hexdigest())
        self.assertEqual(record["inputs"]["panel_list"]["sha256"],
                         hashlib.sha256((self.job / "facade_panels.xlsx").read_bytes()).hexdigest())
        self.assertEqual(len(record["inputs"]["plan"]["sha256"]), 64)
        self.assertEqual(record["materials_source"], "panel_list")
        self.assertIs(record["submit_blocked"], True)
        self.assertIs(record["confirmed_by_person"], False)
        for s in record["statements"]:
            self.assertTrue({"id", "clause", "clause_sha256", "figures", "sha256", "status"} <= set(s))

    def test_reads_stay_inside_the_job_folder(self):
        from packing_assistant.tender_packing_link import run_link

        with self.assertRaises(PermissionError):
            run_link(str(FIXTURES / "facade_itt_doc.md"), str(self.job / "facade_panels.xlsx"))

    # entry points ----------------------------------------------------------------------------------------------
    def test_trigger_phrases_route_to_the_linked_run(self):
        from packing_assistant.runtime.task_router import route_task, wants_link

        for text in ("Link the tender facade_itt_doc.md to the packing list facade_panels.xlsx and write the logistics response",
                     "Write the tender logistics response from facade_itt_doc.md and facade_panels.xlsx",
                     "Plan the packing of facade_panels.xlsx under the tender's clauses in facade_itt_doc.md",
                     "按招标 facade_itt_doc.md 和装箱单 facade_panels.xlsx 出投标物流应答",
                     "招标装柜联动：facade_itt_doc.md、facade_panels.xlsx"):
            route = route_task(text)
            self.assertTrue(wants_link(text), text)
            self.assertEqual((route["expert_ids"], route["intent"]), (["bid-parse"], "run"), text)
        for text in ("What is a logistics response?", "物流应答是什么？"):
            self.assertEqual(route_task(text)["intent"], "chat", text)
        for text in ("解析招标 facade_itt_doc.md", "按 facade_panels.xlsx 装柜，柜型 40HQ", "Parse the tender facade_itt_doc.md",
                     "不要做物流应答"):
            self.assertFalse(wants_link(text), text)

    def test_an_estimator_s_own_wording_reaches_the_link(self):
        """A tender document and a panel / packing list named together, and a check / match / comply / clauses word."""
        from packing_assistant.runtime.task_router import route_task, wants_link

        for text in ("Check whether facade_panels.xlsx meets the logistics clauses of facade_itt_doc.md",
                     "Match facade_itt_doc.md against facade_panels.xlsx",
                     "Does our loading plan for facade_panels.xlsx comply with the container clauses in facade_itt_doc.md?",
                     "Check facade_panels.xlsx against the shipping requirements in facade_itt_doc.md",
                     "Link ITT_Block_C.docx with panel_schedule_rev3.xlsx",
                     "核对 facade_panels.xlsx 是否满足 facade_itt_doc.md 的物流条款",
                     "对照 facade_itt_doc.md 的运输条款检查 facade_panels.xlsx",
                     "装箱单 facade_panels.xlsx 符合招标 facade_itt_doc.md 的装柜要求吗？"):
            route = route_task(text)
            self.assertTrue(wants_link(text), text)
            self.assertEqual((route["expert_ids"], route["intent"]), (["bid-parse"], "run"), text)
        for text in ("How do I check facade_panels.xlsx against facade_itt_doc.md?",          # asks about it
                     "Why is the securing statement of the link for facade_itt_doc.md and facade_panels.xlsx left for a person?",
                     "怎么核对 facade_panels.xlsx 是否满足 facade_itt_doc.md 的物流条款？"):
            self.assertEqual(route_task(text)["intent"], "chat", text)
        for text in ("Match the BOQ boq_facade.xlsx against the tender facade_itt_doc.md",     # not a packing list
                     "Check the price schedule rates.xlsx against the tender facade_itt_doc.md",
                     "Check the tender facade_itt_doc.md against our response bid_response.docx",  # no list at all
                     "Check whether spec.pdf meets the clauses of contract.docx",
                     "核对工程量清单 boq.xlsx 是否满足招标 facade_itt_doc.md 的要求",
                     "Don't link facade_itt_doc.md to facade_panels.xlsx",
                     "Check facade_panels.xlsx for missing weights"):
            self.assertFalse(wants_link(text), text)

    def test_look_alikes_do_not_run_the_link(self):
        """Review of #67: advice, hypothetical, past-tense and negated requests that name both files ran the link and
        wrote 11 files each (test/benchmarks/link_routing/dev_round3.json)."""
        from packing_assistant.runtime.task_router import route_task, wants_link

        p, t = "facade_panels.xlsx", "facade_itt_doc.md"
        for text in (f"Should I check {p} against {t} first, or price it first?",
                     f"Is it worth matching {p} to {t} before the site visit?",
                     f"If I check {p} against {t}, will it change my crate count?",
                     f"Would it make sense to link {t} and {p}?",
                     f"I already checked {p} against {t} last week.",
                     f"Do I need to check {p} against {t}?",
                     f"Has anyone checked {p} against {t}?",
                     f"My colleague checked {p} against {t}.",
                     f"The PM checked {p} against {t} yesterday.",
                     f"我应该先核对 {p} 和 {t} 吗？",
                     f"要不要把 {p} 和 {t} 对照一下？",
                     f"你们上周已经把 {p} 和 {t} 核对过了。"):
            with self.subTest(text=text):
                self.assertEqual(route_task(text)["intent"], "chat")
        for text in (f"Pack {p} without checking {t}", f"Pack {p} without linking it to {t}",
                     f"Pack {p} but don't check it against {t}."):
            with self.subTest(text=text):
                self.assertFalse(wants_link(text))
                self.assertEqual(route_task(text)["intent"], "run")     # the packing it asks for still runs
        for text in (f"Is {p} compliant with the container clauses of {t}?", f"Please link {p} and {t}.",
                     f"Don't forget to check {p} against {t}.", f"{p} 能满足招标 {t} 的物流条款吗？"):
            with self.subTest(text=text):
                self.assertTrue(wants_link(text))
                self.assertEqual((route_task(text)["expert_ids"], route_task(text)["intent"]), (["bid-parse"], "run"))

    def test_deferred_and_past_look_alikes_do_not_run_the_link(self):
        """Review of PR #75 (dev_round3.json origin 'review-r3'): at d455e57 each of these still ran the link, because
        a sentence that opens with a verb was read as an imperative ("Remind me ...", "Linked ...", "Checking ...") or
        the check came after a deferral ("Wait until Monday, then check ..."), and "w/o" / "No checking" did not
        exclude the link from a pack request."""
        from packing_assistant.runtime.task_router import route_task, wants_link

        p, t = "facade_panels.xlsx", "facade_itt_doc.md"
        for text in (f"Remind me tomorrow to check {p} against {t}.",
                     f"Checking {p} against {t} was a waste of time.",
                     f"Linked {t} and {p} yesterday, all fine.",
                     f"Matched {p} to {t} last week; no issues.",
                     f"Note to self: check {p} against {t} after the addendum.",
                     f"Wait until Monday, then check {p} against {t}.",
                     f"提醒我明天核对 {p} 和 {t}。"):
            with self.subTest(text=text):
                self.assertEqual(route_task(text)["intent"], "chat")
        for text in (f"Pack {p} w/o checking {t}", f"Pack {p}. No checking against {t} this time."):
            with self.subTest(text=text):
                self.assertFalse(wants_link(text))
                self.assertEqual((route_task(text)["expert_ids"], route_task(text)["intent"]), (["pack-ship"], "run"))
        for text in (f"Kindly match {t} with {p}.", f"​Check {p} against {t}.",
                     f"Before you pack {p}, check it against {t}.", f"Bring {p} and {t} together: check the clauses."):
            with self.subTest(text=text):
                self.assertEqual((route_task(text)["expert_ids"], route_task(text)["intent"]), (["bid-parse"], "run"))

    def test_a_look_alike_writes_nothing(self):
        from packing_assistant.civil import run_task

        for i, text in enumerate(("Should I check facade_panels.xlsx against facade_itt_doc.md first, or price it first?",
                                  "要不要把 facade_panels.xlsx 和 facade_itt_doc.md 对照一下？",
                                  "Linked facade_itt_doc.md and facade_panels.xlsx yesterday, all fine.")):
            out = run_task(text, session_id=f"link-lookalike-{i}")
            self.assertEqual((out["wrote"], out["intent"]), (False, "chat"), text)
            self.assertNotIn("tender.packing_link", out.get("tools_run") or [], text)

    def test_an_english_request_is_answered_in_english(self):
        from packing_assistant.civil import run_task

        cjk = re.compile(r"[㐀-鿿]")
        ran = run_task("Check facade_panels.xlsx against the shipping requirements in facade_itt_doc.md", session_id="link-en-reply")
        self.assertIn("tender.packing_link", ran["tools_run"])
        self.assertIsNone(cjk.search(ran["reply"]), ran["reply"])
        missing = run_task("Link the tender facade_itt_doc.md to the packing list and write the logistics response", session_id="link-en-miss")
        self.assertEqual((missing["error_code"], cjk.search(missing["reply"])), ("link_inputs", None), missing["reply"])
        zh = run_task("招标装柜联动：按招标 facade_itt_doc.md 出物流应答", session_id="link-zh-miss")
        self.assertIn("招标与装柜联动需要", zh["reply"])                   # a Chinese request keeps the Chinese sentence
        asked = run_task("How do I check facade_panels.xlsx against facade_itt_doc.md?", session_id="link-en-ask")
        self.assertEqual((asked["wrote"], asked["intent"]), (False, "chat"))
        self.assertIsNone(cjk.search(asked["reply"]), asked["reply"])     # no internal slot line, no Chinese note
        self.assertIn("nothing was run and nothing was written", asked["reply"])
        other = run_task("What does clause 4.9 of facade_itt_doc.md require?", session_id="link-en-ask2")
        self.assertTrue(other["reply"].startswith("Nothing was run and nothing was written"), other["reply"][:120])
        self.assertNotIn("本会话槽", other["reply"])

    def test_steps_mode_turns_write_the_linked_response(self):
        from packing_assistant.civil import run_task

        for session, text in (("link-en", "Link the tender facade_itt_doc.md to the packing list facade_panels.xlsx and write the logistics response"),
                              ("link-zh", "按招标 facade_itt_doc.md 和装箱单 facade_panels.xlsx 出投标物流应答")):
            out = run_task(text, session_id=session)
            self.assertEqual((out["ok"], out["skill"], out["agent_mode"]), (True, "bid-parse", "steps"), out.get("reply"))
            names = {Path(f["path"]).name for f in out["files"]}
            self.assertTrue({"tender-packing-link.json", "tender-packing-link.md", "bidbook.en.md", "pack-plan.json",
                             "tender.handoff.json"} <= names, names)
            self.assertIn("tender.packing_link", out["tools_run"])
            link = out["tender_packing_link"]
            self.assertEqual(link["plan"]["containers_used"], 2)
            self.assertIs(out["submit_blocked"], True)
        rev = run_task("招标装柜联动：按招标 facade_itt_doc.md 和改版装箱单 facade_panels_rev_b.xlsx 重出物流应答", session_id="link-zh")
        changes = rev["tender_packing_link"]["changes_since_previous"]
        self.assertIn("containers used 2 -> 3", changes["summary"])
        self.assertIn("bidbook.en.docx", changes["stale_exports"])     # the old Word copy is named, not left silent
        missing = run_task("Link the tender facade_itt_doc.md to the packing list and write the logistics response", session_id="link-miss")
        self.assertEqual((missing["ok"], missing["error_code"], missing["wrote"]), (False, "link_inputs", False))
        ask = "Link the tender itt_size_only.md to the packing list facade_panels.xlsx and write the logistics response in "
        chosen = run_task(ask + "40HQ", session_id="link-size")        # the ITT says "40-foot"; the person names the type
        self.assertEqual((chosen["tender_packing_link"]["plan"]["container_type"], chosen["tender_packing_link"]["container"]["source"]),
                         ("40HQ", "request"), chosen.get("reply"))
        two = run_task(ask + "40HQ or 40GP", session_id="link-two")
        self.assertEqual((two["ok"], two["error_code"], two["wrote"]), (False, "ambiguous_container_type", False))

    def test_pack_ship_takes_the_container_type_typed_in_the_request(self):
        from packing_assistant.civil import run_task

        out = run_task("按 facade_panels.xlsx 装柜，柜型 20GP", session_id="pack-20gp")
        plan = (out.get("pack_ship") or {}).get("plan") or {}
        self.assertEqual(plan.get("container_type"), "20GP", out.get("reply"))     # was 40HQ whatever was typed
        default = run_task("按 facade_panels.xlsx 装柜", session_id="pack-default")
        self.assertEqual(((default.get("pack_ship") or {}).get("plan") or {}).get("container_type"), "40HQ")
        refused = run_task("按 facade_panels.xlsx 装柜，柜型 40 ft open top", session_id="pack-ot")
        self.assertEqual((refused["ok"], refused["error_code"]), (False, "unknown_container_type"), refused.get("reply"))
        both = run_task("按 facade_panels.xlsx 装柜，柜型 20GP 或 40HQ", session_id="pack-two")
        self.assertEqual((both["ok"], both["error_code"], both["wrote"]), (False, "ambiguous_container_type", False))


class FirstUsers(Link):
    """The first three users' problems that need a plan or two runs (24 Dec 2026). The engine's packaging model and search
    record (contracts 2 and 3) are stubbed: run_plan is wrapped, everything else is the real run."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import openpyxl

        limits = ("3.2 Packing, Transport and Delivery to Site\n\n3.2.3 Panels shall be packed upright in steel stillages.\n\n3.2.4 Panels shall be "
                  "delivered in {type} containers.\n\n3.2.5 The gross mass of each loaded container including tare shall not exceed 24 tonnes. Any single "
                  "stillage including contents shall not exceed 2,500 kg.\n\n3.2.6 The gross vehicle weight on the temporary deck shall not exceed 30 "
                  "tonnes.\n\n3.2.8 Deliveries shall be floor by floor.\n\n3.2.9 The gate is kept clean.\n")
        for name, kind in (("users_hq.md", "40' high cube"), ("users_sizes.md", "20' or 40'")):
            (cls.job / name).write_text(limits.replace("{type}", kind), encoding="utf-8")
        (cls.job / "users_plain.md").write_text("4.7 Panels shall be packed in crates.\n\n4.8 Panels shall be shipped in 40HQ containers.\n\n4.9 Each crate "
                                                "shall not exceed 2,000 kg.\n\n4.10 Each panel shall not exceed 100 kg to suit the site hoist.\n", encoding="utf-8")
        for name, heavy, rows in (("users_a.xlsx", 78, 4), ("users_heavier.xlsx", 118, 4), ("users_more.xlsx", 78, 5)):
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["id", "name", "quantity", "weight_kg", "length_mm", "width_mm", "height_mm", "Zone"])
            for i in range(rows):
                ws.append([f"A{i}", f"Panel type 1 no {i}", 6, heavy, 1800, 1200, 120, "A"])
                ws.append([f"B{i}", f"Panel type 2 no {i}", 6, 64, 1500, 1200, 120, "B"])
            wb.save(cls.job / name)

    def stubbed(self, change, *args, **kwargs):
        """run_link with ``change(plan, options)`` applied to what the planner returns; the options it was given."""
        from packing_assistant.tender_packing_link import run_link
        from packing_assistant.tools import pack_ship_solve

        real, given = pack_ship_solve.run_plan, []

        def run_plan(**call):
            given.append(call.get("packing_options"))
            plan = real(**call)
            change(plan)
            return plan

        with patch.object(pack_ship_solve, "run_plan", run_plan):
            out = run_link(str(self.job / args[0]), str(self.job / args[1]), **kwargs)
        return out, given

    def test_t1_heavier_panels_mark_every_limit(self):
        first = self.link("users_hq.md", "users_a.xlsx")
        kinds = self.by_kind(first)
        self.assertEqual(kinds["per_package_limit"]["figures"]["heaviest_panel_kg"], 78.0)
        self.assertGreater(kinds["per_package_limit"]["figures"]["heaviest_unit_kg"], 78.0)
        self.assertEqual(kinds["site_access"]["figures"]["max_gross_kg"], kinds["gross_mass"]["figures"]["max_gross_kg"])
        self.assertIn("The heaviest panel on the list weighs 78 kg", kinds["per_package_limit"]["text"])
        changes = self.link("users_hq.md", "users_heavier.xlsx", previous=first["record"])["record"]["changes_since_previous"]
        for kind in ("per_package_limit", "site_access", "gross_mass"):
            self.assertIn(kinds[kind]["id"], changes["needs_reconfirmation"], (kind, changes["summary"]))
        self.assertIn("heaviest panel kg 78 -> 118", changes["summary"])
        self.assertNotIn(kinds["container_type"]["id"], changes["needs_reconfirmation"])             # the type did not move
        same = self.link("users_hq.md", "users_a.xlsx", previous=first["record"])["record"]["changes_since_previous"]
        self.assertEqual(same["needs_reconfirmation"], [])

    def test_t1_a_panel_over_the_limit_is_a_gap(self):
        rows = {s["clause"]: s for s in self.link("users_plain.md", "users_heavier.xlsx")["statements"] if s["kind"] == "per_package_limit"}
        self.assertEqual((rows["4.9"]["status"], rows["4.10"]["status"]), ("human_required", "gap"))
        self.assertIn("The heaviest panel alone (118 kg) is over the 100 kg per panel", rows["4.10"]["text"])
        light = {s["clause"]: s["status"] for s in self.link("users_plain.md", "users_a.xlsx")["statements"] if s["kind"] == "per_package_limit"}
        self.assertEqual(light["4.10"], "human_required")             # within it: still a person's check, never covered

    def test_t5_the_size_the_tender_names_is_not_denied(self):
        out = self.link("users_sizes.md", "users_a.xlsx", container_type="20GP")
        kinds = self.by_kind(out)
        self.assertEqual((kinds["container_type"]["status"], kinds["containers_used"]["clause"]), ("covered", "3.2.4"))
        self.assertIn("Clause 3.2.4 names 20 ft, 40 ft", kinds["container_type"]["text"])
        self.assertNotIn("no clause that names", out["bidbook_markdown"])
        high = self.by_kind(self.link("users_sizes.md", "users_a.xlsx", container_type="40HQ"))["container_type"]
        self.assertEqual(high["status"], "human_required")
        self.assertIn("does not say whether a high cube 40 ft container is accepted", high["text"])

    def test_t10_a_changed_list_without_a_plan_is_not_unchanged(self):
        first = self.link("users_sizes.md", "users_a.xlsx")
        self.assertIsNone(first["plan"])
        self.assertIn("Panel list: 8 rows, 48 pieces, 3,408 kg.", first["reply"])
        again = self.link("users_sizes.md", "users_more.xlsx", previous=first["record"])
        changes = again["record"]["changes_since_previous"]
        self.assertIn("pieces 48 -> 60", changes["summary"])
        self.assertIn("no plan was made, so the change could not be checked", changes["summary"])
        self.assertNotIn("no statement changed", changes["summary"])
        ids = {s["kind"]: s["id"] for s in again["statements"]}
        self.assertTrue({ids["containers_used"], ids["gross_mass"], ids["delivery_sequence"]} <= set(changes["needs_reconfirmation"]))
        self.assertEqual((changes["compared_with"]["panel_list"], changes["compared_with"]["had_plan"]), ("users_a.xlsx", False))
        planned = self.link("users_hq.md", "users_a.xlsx")
        for a, b in ((planned, "users_sizes.md"), (first, "users_hq.md")):                  # plan -> no plan, no plan -> plan
            moved = self.link(b, "users_more.xlsx", previous=a["record"])
            text = moved["reply"] + next(d["text"] for d in moved["deliverables"] if d["name"] == "tender-packing-link.md")
            self.assertIn("no plan", text)
            self.assertNotIn("None", text)

    def test_t11_the_message_says_where_to_choose(self):
        from packing_assistant.tender_packing_link import tender_text_limit

        with tender_text_limit(400_000):            # as the page runs it
            reply = self.link("users_sizes.md", "users_a.xlsx")["reply"]
        self.assertIn("The tender allows more than one container type. Choose one in the Container type box and press the button again.", reply)
        self.assertNotIn("request", reply)
        self.assertNotIn("..", reply)
        self.assertIn("'in 40HQ'", self.link("users_sizes.md", "users_a.xlsx")["reply"])       # typed in a chat there is no box

    def test_c4_unused_clauses_are_in_the_report_the_record_and_the_reply(self):
        out = self.link("users_hq.md", "users_a.xlsx")
        self.assertEqual([c["cite"] for c in out["record"]["clauses_not_used"]], ["Clause 3.2.9"])
        self.assertIn("1 clause of the packing and delivery chapters was not used: Clause 3.2.9", out["reply"])
        report = next(d["text"] for d in out["deliverables"] if d["name"] == "tender-packing-link.md")
        self.assertIn("quoted from the tender: “3.2.9 The gate is kept clean.”", report)
        self.assertIn("not answered below:** Clause 3.2.9", out["bidbook_markdown"])
        self.assertEqual(self.link()["record"]["clauses_not_used"], [])

    def test_contract_2_the_planner_is_told_about_stillages(self):
        nothing = lambda plan: None                                                                        # noqa: E731
        _, given = self.stubbed(nothing, "users_hq.md", "users_a.xlsx")
        self.assertEqual(given[0], {"panel_stillage": {"max_gross_kg": 2500.0, "panels_per_stillage": None, "holder": "stillage", "source": "Clause 3.2.5"},
                                    "keep_upright": True})
        self.assertIsNone(given[-1]["panel_stillage"]["max_gross_kg"])                                  # and once without it: what does the clause cost?
        _, given = self.stubbed(nothing, "facade_itt_doc.md", "facade_panels.xlsx")
        self.assertEqual(given, [{"panel_stillage": {"max_gross_kg": None, "panels_per_stillage": None, "holder": "stillage", "source": "Clause 4.7"},
                                  "no_stacking": True, "keep_upright": True}])
        _, given = self.stubbed(nothing, "users_plain.md", "users_a.xlsx")                              # the tender asks for crates: upright as well
        self.assertEqual((given[0]["panel_stillage"]["holder"], given[0]["panel_stillage"]["max_gross_kg"]), ("crate", 2000.0))
        _, given = self.stubbed(nothing, "users_plain.md", "users_a.xlsx", panels_per_stillage=8)
        self.assertEqual(given[0]["panel_stillage"]["panels_per_stillage"], 8)
        self.assertEqual(given[0]["panel_stillage"]["max_gross_kg"], 2000.0)                            # per crate, not the 100 kg per panel
        for wrong in (0, 31, 2.5, True):
            with self.assertRaises(ValueError):
                self.stubbed(nothing, "users_plain.md", "users_a.xlsx", panels_per_stillage=wrong)

    def test_contracts_2_and_3_model_and_search_are_quoted(self):
        def model(plan):
            plan["packaging_model"] = {"kind": "stillage", "panels_per_unit": 8, "units": 6, "tare_kg_each": 300.0, "max_gross_kg": 2500.0,
                                       "text": "Up to 8 upright panels stand in one steel stillage of 300 kg"}
            plan["search"] = {"stopped_at": plan["containers_used"], "reason": "fits", "units_left": 0, "needed_at_least": 1}

        out, _ = self.stubbed(model, "users_hq.md", "users_a.xlsx")
        kinds = self.by_kind(out)
        count = kinds["containers_used"]
        self.assertIn("Up to 8 upright panels stand in one steel stillage of 300 kg.", count["text"])
        self.assertNotIn("are needed", count["text"])          # with a complete plan the least number is nobody's question
        self.assertIn("in 1 x 40HQ container; every piece and kilogram on the list is in it", count["text"])
        self.assertNotIn("crate", count["text"])
        self.assertEqual(kinds["per_package_limit"]["figures"]["heaviest_unit_kg"], 924.0)              # 8 x 78 + 300
        self.assertEqual(out["record"]["plan"]["packaging_model"]["units"], 6)

        def limit(plan):
            plan["can_fit"] = False
            plan["search"] = {"stopped_at": 40, "reason": "limit", "units_left": 7, "needed_at_least": 44}

        out, _ = self.stubbed(limit, "users_hq.md", "users_a.xlsx")
        self.assertIn("The program stopped at 40 containers, a limit of the program and not of the cargo; at least 44 are needed", out["reply"])
        self.assertNotIn("not fit", out["reply"])

        def too_large(plan):
            plan["can_fit"] = False
            plan["search"] = {"stopped_at": 1, "reason": "limit", "limited_by": "unit", "units_left": 7, "needed_at_least": 1,
                              "text": "7 of the 9 loaded units are larger than a 20GP inside. More containers do not help: choose a larger container type."}

        out, _ = self.stubbed(too_large, "users_hq.md", "users_a.xlsx")
        for text in (out["reply"], self.by_kind(out)["containers_used"]["text"]):
            self.assertIn("More containers do not help: choose a larger container type", text)
            self.assertNotIn("shorter list", text)          # advice that does not help here

    def test_the_most_panels_per_stillage_is_kept_and_said(self):
        from packing_assistant.bidbook import link_view

        out = self.link("itt_two_panels.md")
        kinds = self.by_kind(out)
        self.assertEqual({k: out["record"]["stillage_request"][k] for k in ("max_panels", "source")}, {"max_panels": 2, "source": "Clause 4.7"})
        self.assertEqual((kinds["containers_used"]["figures"]["containers_used"], kinds["containers_used"]["figures"]["stillages"]), (3, 12))
        self.assertIn("The tender allows at most 2 panels in each, and the plan keeps to that.", kinds["containers_used"]["text"])
        self.assertIn("no more than 2 panels in each", kinds["handling"]["text"])
        self.assertIn("The plan puts at most 2 in each", kinds["handling"]["text"])
        self.assertEqual(kinds["handling"]["status"], "human_required")
        said = link_view.statement_zh(kinds["handling"], out["record"])
        self.assertIn("每架不超过 2 块", said)
        self.assertIn("排柜时每架最多放了 2 块。", said)

        def three(plan):                                     # a planner that does not keep it: never told as done
            plan["packaging_model"]["panels_per_unit"] = 3

        out, _ = self.stubbed(three, "itt_two_panels.md", "facade_panels.xlsx")
        self.assertEqual(self.by_kind(out)["handling"]["status"], "gap")
        self.assertIn("超过了要求，要改。", link_view.statement_zh(self.by_kind(out)["handling"], out["record"]))

    def test_stillages_and_crates_are_counted_apart(self):
        shutil.copy(ROOT / "examples/facade-demo/facade_panels_mixed.xlsx", self.job / "facade_panels_mixed.xlsx")
        count = self.by_kind(self.link("facade_itt_doc.md", "facade_panels_mixed.xlsx"))["containers_used"]
        self.assertEqual({k: count["figures"][k] for k in ("containers_used", "stillages", "crates")}, {"containers_used": 4, "stillages": 12, "crates": 2})
        self.assertIn("32 panels in 12 upright stillages", count["text"])
        self.assertRegex(count["text"], r"2 pieces of the list were not taken for flat panels \([^)]+\) and are planned in 2 crates")

    def test_contract_1_what_was_not_read_is_in_the_count(self):
        def reading(plan):
            plan["parse"]["reading"].update(rows_not_used=[{"row": 5, "mark": "P04", "why": "no weight and no size"}],
                                            sheets_not_read=[{"name": "Level 9-12", "rows": 4, "looks_like_list": True},
                                                             {"name": "Notes", "rows": 2, "looks_like_list": False}],
                                            assumptions=[{"code": "quantity_column_missing", "text": "each row counted as 1 piece", "rows": [2]}])

        out, _ = self.stubbed(reading, "users_plain.md", "users_a.xlsx")
        count = self.by_kind(out)["containers_used"]
        self.assertEqual(count["status"], "human_required")
        for said in ("every piece and kilogram the program read", "row 5 P04 (no weight and no size)", "(4 rows) was not read", "each row counted as 1 piece"):
            self.assertIn(said, count["text"])
        self.assertNotIn("Notes", count["text"])
        self.assertEqual(out["record"]["panel_list_reading"]["rows_not_used"][0]["mark"], "P04")
        whole = self.by_kind(self.link("users_plain.md", "users_a.xlsx"))["containers_used"]
        self.assertEqual((whole["status"], whole["figures"]["reason"]), ("partial", "packaging"))       # the size of the crates is the planner's

    def test_c7_a_column_that_is_not_read_marks_the_delivery_sequence(self):
        def digest(value):
            return lambda plan: plan["parse"]["reading"].update(unread_columns_digest={"Zone": value})

        first, _ = self.stubbed(digest("a" * 64), "users_hq.md", "users_a.xlsx")
        sequence = self.by_kind(first)["delivery_sequence"]["id"]
        # the same rows in another file, the zones rewritten: no figure of the plan moves
        import openpyxl

        wb = openpyxl.load_workbook(self.job / "users_a.xlsx")
        for row in wb.active.iter_rows(min_row=2, min_col=8, max_col=8):
            row[0].value = "C"
        wb.save(self.job / "users_zones.xlsx")
        moved, _ = self.stubbed(digest("b" * 64), "users_hq.md", "users_zones.xlsx", previous=first["record"])
        changes = moved["record"]["changes_since_previous"]
        self.assertIn(sequence, changes["needs_reconfirmation"])
        self.assertIn("the program does not read this column: check the delivery sequence", changes["summary"])
        listed = {c["id"] for c in changes["changed"] + changes["unchanged"] + changes["new"]}
        self.assertEqual(listed, {s["id"] for s in moved["statements"]})
        still, _ = self.stubbed(digest("a" * 64), "users_hq.md", "users_zones.xlsx", previous=first["record"])
        self.assertNotIn(sequence, still["record"]["changes_since_previous"]["needs_reconfirmation"])

    def test_c11_no_line_numbers_of_ours_in_the_draft(self):
        (self.job / "users_cn.md").write_text("4.3 集装箱运输\n\n4.3.1 柜型：采用40尺高柜。\n\n4.4 装柜作业应满足下列要求：\n\n（5）货物应绑扎牢固；\n\n"
                                             "4.6 交货期：合同签订后60天内交货。\n\n货物应附装箱单，板块运输时不得叠放。\n", encoding="utf-8")
        out = self.link("users_cn.md", "users_a.xlsx")
        self.assertIn("4.4 (5)", [s["clause"] for s in out["statements"]])
        self.assertIsNone(re.search(r"\bline \d|\| ?(?:ITT )?L\d", out["bidbook_markdown"]))


# the inherited tests ran above, once
for _name in [n for n in dir(Link) if n.startswith("test_")]:
    if _name not in vars(FirstUsers):
        setattr(FirstUsers, _name, None)


class Gateway(unittest.TestCase):
    def test_sample_materials_are_said_and_the_tender_type_is_used(self):
        from fastapi.testclient import TestClient

        from gateway.app import app

        client = TestClient(app)
        text = "三、采用海运整柜 40GP。\n四、重心与绑扎须符合 CTU。\n"
        out = client.post("/api/tender/delivery", json={"text": text, "run_delivery": True, "session_id": "link-gw"}).json()
        self.assertEqual(out["materials_source"], "sample")
        self.assertEqual(out["packing_summary"]["materials_source"], "sample")
        self.assertEqual(out["packing_summary"]["container_type_requested"], "40GP")      # from the tender, not 40HQ
        self.assertEqual(out["container_decision"]["source"], "tender_clause")
        self.assertIn("SAMPLE MATERIALS", out["bidbook_markdown"])
        given = client.post("/api/tender/delivery", json={"text": text, "run_delivery": True, "container_type": "40HQ",
                                                          "materials": [{"name": "crate", "length_mm": 1200, "width_mm": 1000,
                                                                         "height_mm": 1000, "weight_kg": 300, "quantity": 2,
                                                                         "total_weight_kg": 600}],
                                                          "session_id": "link-gw2"}).json()
        self.assertEqual(given["materials_source"], "request")
        self.assertEqual(given["packing_summary"]["container_type_requested"], "40HQ")
        self.assertNotIn("SAMPLE MATERIALS", given["bidbook_markdown"])
        flat = client.post("/api/tender/delivery", json={"text": "三、采用 40FR 集装箱海运。\n", "run_delivery": True,
                                                         "session_id": "link-gw3"}).json()
        self.assertIsNone(flat["packing_summary"])            # the planner has no flat rack: packing is not run
        self.assertIsNone(flat["materials_source"])           # and nothing, sample or not, was packed
        self.assertEqual(flat["container_decision"]["named"], "40FR")


class SecondRound(unittest.TestCase):
    """What a checker found by comparing 58 tenders and lists and 43 changes with sums of their own (24 Dec 2026): sentences
    that were not true, and marks "check again" that were missing."""
    HEAD = "mark,quantity,length_mm,width_mm,thickness_mm,weight_kg\n"
    LIST = "P1,20,3000,1500,150,400\nP2,10,3600,1500,150,520\n"            # 30 pieces, 13,200 kg
    TYPE, MASS = "4.1 Panels shall be shipped in 40HQ containers.", "4.2 Each loaded container shall not exceed 24 t gross."
    LASHED, ORDER = "4.5 Cargo shall be lashed to the CTU Code.", "4.6 Panels shall be delivered floor by floor."

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="tender-link-second-")
        cls.job = Path(cls.tmp.name).resolve()
        cls.env = patch.dict(os.environ, {"CIVIL_JOB_ROOT": str(cls.job)})
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.tmp.cleanup()

    def go(self, clauses, rows=LIST, previous=None, **choice):
        from packing_assistant.tender_packing_link import run_link

        (self.job / "t.md").write_text("# 4 Packing, transport and delivery\n\n" + "\n\n".join(clauses) + "\n", encoding="utf-8")
        (self.job / "l.csv").write_text((rows if rows.startswith("mark") else self.HEAD + rows), encoding="utf-8")
        return run_link(str(self.job / "t.md"), str(self.job / "l.csv"), previous=previous and previous["record"], **choice)

    @staticmethod
    def page(out, lang="en"):
        from packing_assistant.bidbook import link_view

        return link_view.build_view(out["record"], out["plan"], lang=lang, compared={"panel_list": "l.csv", "tender": "t.md", "time": "2026-12-24T10:00:00+00:00"})

    def marked(self, out):
        kinds = {s["id"]: s["kind"] for s in out["record"]["statements"]}
        return [kinds[i] for i in out["record"]["changes_since_previous"]["needs_reconfirmation"]]

    def one(self, out, kind):
        (found,) = [s for s in out["record"]["statements"] if s["kind"] == kind]
        return found

    def test_the_order_is_marked_whatever_container_changes(self):
        # the text names twelve containers; a change in the fifteenth was "no statement changed"
        clauses = ["4.1 Panels shall be shipped in 20GP containers.", self.MASS, self.ORDER]
        rows = {i: f"L{i}-P,10,2800,1200,100,900\n" for i in range(1, 7)}
        first = self.go(clauses, "".join(rows.values()))
        self.assertGreater(first["plan"]["containers_used"], 12)
        renamed = self.go(clauses, "".join({**rows, 4: rows[4].replace("L4", "X4")}.values()), first)
        self.assertIn("delivery_sequence", self.marked(renamed))
        self.assertNotIn("securing", self.marked(renamed), "another name on a panel is no other load")
        self.assertEqual(self.go(clauses, "".join(rows.values()), first)["record"]["changes_since_previous"]["needs_reconfirmation"], [])

    def test_lashing_is_marked_when_a_container_is_loaded_otherwise(self):
        clauses = [self.TYPE, self.MASS, "4.3 Panels shall be transported upright in steel stillages.", self.LASHED, self.ORDER]
        rows = self.LIST + "P3,12,2400,1200,120,250\n"
        first = self.go(clauses, rows)
        self.assertIn("securing", self.marked(self.go(clauses, rows.replace("P1,20", "P1,24"), first)))
        self.assertIn("securing", self.marked(self.go(clauses, rows.replace("120,250", "120,260"), first)))

    def test_every_clause_has_a_row_or_is_listed(self):
        clauses = [self.TYPE, self.MASS, "4.3 Crates shall be of new timber.", self.ORDER]
        first = self.go(clauses)
        self.assertEqual(self.one(first, "crate_structure")["clause"], "4.3")
        marking = ["4.10 Every crate shall be marked with its gross weight on two sides.", "4.11 Crates shall be opened only in the presence of the Main Contractor."]
        more = self.go(clauses + marking, previous=first)
        self.assertEqual([c["cite"] for c in more["record"]["clauses_not_used"]], ["Clause 4.10", "Clause 4.11"])
        self.assertEqual(self.page(more)["changes"]["lines"][1], "New in the tender, and no sentence answers it: Clause 4.10, Clause 4.11. Read it yourself.")
        self.assertEqual(self.page(more, "zh")["changes"]["lines"][1], "招标文件新加了、回复里还没有答的：第 4.10 条、第 4.11 条。请自己读一遍。")
        # a clause about marking is not answered by a strength check
        only = self.go([self.TYPE, "4.2 Every crate shall be marked with its gross weight on two sides."])
        self.assertIsNone(self.one(only, "crate_structure")["clause"])
        self.assertEqual([c["cite"] for c in only["record"]["clauses_not_used"]], ["Clause 4.2"])
        # and one that is not about crates at all, in a chapter about packing
        dry = self.go(clauses + ["4.10 Desiccant bags shall be placed beside the panels."], previous=first)
        self.assertIn("Clause 4.10", " ".join(self.page(dry)["changes"]["lines"]))
        self.assertNotIn("No sentence of the reply is affected", " ".join(self.page(dry)["changes"]["lines"]))

    def test_a_clause_with_two_limits_is_not_no_limit(self):
        out = self.go([self.TYPE, "4.2 Each container shall not exceed 24 t gross. Loaded containers for the last shipment shall not exceed 20 t gross."])
        self.assertIn("a person reads the limit in Clause 4.2", self.page(out)["headline"]["text"])
        self.assertIn("第 4.2 条的限重要由人来看", self.page(out, "zh")["headline"]["text"])
        self.assertNotIn("no limit was found", self.page(out)["headline"]["text"])

    def test_what_the_tender_no_longer_asks_for(self):
        few, more = [self.ORDER], [self.TYPE, self.MASS, self.LASHED, self.ORDER]
        first, second = self.go(few), None
        second = self.go(more, previous=first)
        said = " ".join(self.page(second)["changes"]["lines"])
        self.assertNotIn("no longer asks", said, "it asks for them for the first time")
        self.assertIn("securing", self.marked(second))
        back = " ".join(self.page(self.go(few, previous=second))["changes"]["lines"])
        self.assertNotIn("no longer asks for it: Lashing", back, "the subject is still answered, without a clause")
        gone = " ".join(self.page(self.go(more[:-1], previous=second))["changes"]["lines"])
        self.assertIn("the tender no longer asks for it: Delivery order (4.6)", gone)
        # one clause put in front: the others are the same clauses under new numbers
        moved = ["4.1 The Subcontractor shall appoint a logistics coordinator."] + [
            c.replace("4.6", "4.7").replace("4.5", "4.6").replace("4.2", "4.3").replace("4.1 ", "4.2 ") for c in more]
        renumbered = self.go(moved, previous=second)
        changes = renumbered["record"]["changes_since_previous"]
        self.assertEqual(changes["withdrawn"], [])
        self.assertIn(["4.2", "4.3"], [c.get("renumbered") for c in changes["changed"]])
        # another type chosen, the same two files: nothing about the tender
        chosen = self.page(self.go(more, previous=second, container_type="40GP"))["changes"]["lines"]
        self.assertNotIn("no longer asks", " ".join(chosen))

    def test_frames_of_two_masses_are_told_as_two(self):
        out = self.go([self.TYPE, self.MASS, "4.3 Each stillage shall not exceed 2 t."])
        model = out["plan"]["packaging_model"]
        self.assertLess(model["tare_kg_each_min"], model["tare_kg_each"])
        said = f"{model['tare_kg_each_min']:g} to {model['tare_kg_each']:g} kg"
        self.assertIn(said, " ".join(self.page(out)["basis"]))
        self.assertIn(f"the plan counts {said} for each empty stillage ({model['tare_kg_total']:,.0f} kg in all)", self.one(out, "gross_mass")["text"])
        self.assertIn(f"{model['tare_kg_each_min']:g} 到 {model['tare_kg_each']:g} kg", "".join(self.page(out, "zh")["basis"]))

    def test_chinese_gives_the_same_reason(self):
        from packing_assistant.bidbook import link_view

        # a note under the list holds no goods: named below, no warning, and the sentence with the count stays
        out = self.go([self.TYPE, self.MASS], self.LIST + "see drawing A-101,,,,,\n")
        page = self.page(out, "zh")
        count = next(s for s in page["statements"] if s["title"] == "柜数")
        self.assertNotIn("没有算进去", count["text"] + page["headline"]["next"])
        self.assertTrue(count["reply"].startswith("计划用"))
        self.assertIn("A-101", " ".join(page["reading"]["rows_not_used"]))
        missing = {**self.one(out, "containers_used"), "status": "human_required"}
        missing["figures"] = {**missing["figures"], "reason": "left_out"}
        said = link_view.statement_zh(missing, out["record"])
        self.assertIn("清单有一部分没有算进去", said)
        self.assertNotIn("没有写明这个柜型", said)
        out = self.go([self.TYPE, self.MASS], "mark,length_mm,width_mm,thickness_mm,weight_kg\nP1,3000,1500,150,400\n")
        count = next(s for s in self.page(out, "zh")["statements"] if s["title"] == "柜数")
        self.assertIn("读清单时用了假设", count["text"])

    def test_the_first_line_follows_the_rows(self):
        lift = self.go([self.TYPE, self.MASS, "4.3 Any single lift shall not exceed 500 kg."])
        self.assertEqual((self.page(lift)["headline"]["tone"], self.page(lift)["headline"]["next"]),
                         ("stop", "Not met: S4 (Clause 4.3). See the table before you use this result."))
        # a limit that does not say whether the empty container counts: kept in the stricter reading, and asked about
        unclear = self.go([self.TYPE, "4.2 The maximum weight per container is 10 t."])
        count = self.one(unclear, "containers_used")
        self.assertEqual((count["status"], count["figures"]["reason"]), ("partial", "tare_unclear"))
        self.assertIn("does not say whether the empty container counts towards the limit", count["text"])
        self.assertIn("没有说清楚这个上限含不含柜体自重", next(s for s in self.page(unclear, "zh")["statements"] if s["title"] == "柜数")["text"])

    def test_the_count_is_one_subject(self):
        # 40HQ stands in one clause, 20GP in another: the number of containers was "no longer asked for", not "9 -> 21"
        both = ["4.1 Panels shall be shipped in 20' or 40' containers.", "4.3 Container types allowed: 40HQ, 40GP.", self.MASS]
        first = self.go(both, container_type="40HQ")
        second = self.go(both, previous=first, container_type="20GP")
        changes = second["record"]["changes_since_previous"]
        self.assertEqual(changes["withdrawn"], [])
        moved = next(c["figures"] for c in changes["changed"] if c["key"].startswith("containers_used"))
        self.assertEqual(moved["container_type"], ["40HQ", "20GP"])
        self.assertIn("container type 40HQ → 20GP", " ".join(self.page(second)["changes"]["lines"]))

    def test_another_file_name_is_no_change(self):
        from packing_assistant.tender_packing_link import run_link

        first = self.go([self.TYPE, self.MASS, self.LASHED, self.ORDER, "4.7 The Subcontractor shall submit a packing plan."])
        shutil.copy(self.job / "l.csv", self.job / "list saved again.csv")
        with open(self.job / "list saved again.csv", "ab") as f:
            f.write(b"\n")
        again = run_link(str(self.job / "t.md"), str(self.job / "list saved again.csv"), previous=first["record"])
        self.assertEqual(again["record"]["changes_since_previous"]["needs_reconfirmation"], [])

    def test_no_stacking_holds_for_crates_too(self):
        rows = "B,12,2000,1000,900,300\n"
        free, held = self.go([self.TYPE], rows), self.go([self.TYPE, "4.4 The goods shall be transported in crates and shall not be stacked."], rows)
        self.assertGreater(free["plan"]["packaging_model"]["stacked"], 0)
        self.assertIn("stand on another one", self.one(free, "containers_used")["text"])
        self.assertEqual(held["plan"]["packaging_model"]["stacked"], 0)
        self.assertIn("No crate stands on another one, as the tender asks.", self.one(held, "containers_used")["text"])
        self.assertGreaterEqual(held["plan"]["containers_used"], free["plan"]["containers_used"])

    def test_one_word_does_not_decide_the_count(self):
        # 206 panels were 46 containers "in timber crates" and 14 in stillages; a clause about marking crates was enough for the 46
        plans = [self.go([self.TYPE, self.MASS, said])["plan"] for said in (
            "4.3 Panels shall be transported upright in steel stillages.", "4.3 Panels shall be packed in timber crates.",
            "4.3 Every crate shall be marked with the project name.", "4.3 The site is in Tuas.")]
        self.assertEqual(len({p["containers_used"] for p in plans}), 1, [p["containers_used"] for p in plans])
        self.assertEqual([p["packaging_model"]["holder"] for p in plans], ["stillage", "crate", "crate", "stillage"])
        out = self.go([self.TYPE, self.MASS, "4.3 Panels shall be packed in timber crates."])
        count = self.one(out, "containers_used")
        self.assertEqual((count["status"], count["figures"]["reason"]), ("partial", "packaging"))
        self.assertIn("upright crates", count["text"])
        self.assertNotIn("stillage", " ".join([count["text"], self.one(out, "gross_mass")["text"], self.one(out, "crate_structure")["text"], *self.page(out)["basis"]]))
        self.assertNotIn("stillages", count["figures"])
        self.assertIn("[confirm: ", self.reply(out, "Number of containers"))

    # what two reviewers of these changes found (24 Dec 2026, evening)
    STILL, SIX = "4.3 Panels shall be transported upright on steel stillages.", "".join(f"P{i},6,3200,1500,200,480\n" for i in range(1, 7))

    def reply(self, out, title, lang="en"):
        (found,) = [s for s in self.page(out, lang)["statements"] if s["title"] == title]
        return found["reply"]

    def test_a_limit_per_crate_is_about_the_crates(self):
        rows = ("mark,description,quantity,length_mm,width_mm,thickness_mm,weight_kg\nP1,Facade panel,12,2400,1200,150,150\n"
                "B1,Bracket box,30,1000,800,600,180\n")
        out = self.go([self.TYPE, self.MASS, self.STILL, "4.4 Each crate shall not exceed 700 kg."], rows)
        limit = self.one(out, "per_package_limit")
        self.assertEqual((limit["status"], limit["figures"]["heaviest_unit"]), ("gap", "crate"))
        self.assertGreater(limit["figures"]["heaviest_unit_kg"], 700)
        self.assertIn("heaviest crate of the plan (840 kg) is over the 700 kg per crate", limit["text"])
        self.assertEqual(self.page(out)["headline"]["tone"], "stop")
        model = out["plan"]["packaging_model"]
        self.assertLess(model["heaviest_unit_kg"], 700)
        self.assertIn("kg of panels, stillages and crates; with the 40HQ tare", self.one(out, "gross_mass")["text"])
        frames = self.one(self.go([self.TYPE, self.MASS, self.STILL, "4.4 Each stillage shall not exceed 700 kg."], rows), "per_package_limit")
        self.assertEqual((frames["status"] == "gap", frames["figures"]["heaviest_unit"]), (False, "stillage"))
        lift = self.one(self.go([self.TYPE, self.MASS, self.STILL, "4.4 Any single lift shall not exceed 700 kg."], rows), "per_package_limit")
        self.assertEqual((lift["status"], lift["figures"]["heaviest_unit"]), ("gap", "crate"))

    def test_one_crate_is_one_crate(self):
        from packing_assistant.tender_packing_link import _figure_text

        rows = "mark,description,quantity,length_mm,width_mm,thickness_mm,weight_kg\nP1,Facade panel,3,3000,1500,150,400\nB1,Bracket box,1,1000,800,600,180\n"
        out = self.go([self.TYPE, self.MASS, self.STILL], rows)
        count = self.one(out, "containers_used")
        shown = next(s for s in self.page(out)["statements"] if s["title"] == "Number of containers")["figure"]
        self.assertEqual((count["figures"]["crates"], count["figures"]["stillages"]), (1, 1))
        for text in (shown, _figure_text(count["figures"])):
            self.assertIn("1 container", text)
            self.assertIn("1 crate; ", text + "; ")
            self.assertNotRegex(text, r"\b1 (?:containers|crates|stillages)\b")

    def test_the_clause_that_costs_containers_is_named(self):
        head = [self.TYPE, "4.3 Panels shall be packed in timber crates."]
        free = self.go(head, self.SIX)["plan"]["containers_used"]
        for limit, key, value in (("4.4 No more than 1 panel per crate.", "max_panels", 1), ("4.4 Each crate shall not exceed 1,000 kg.", "limit_kg", 1000.0)):
            out = self.go([*head, limit], self.SIX)
            (bound,) = out["plan"]["unit_limits"]
            self.assertEqual((bound["clause"], bound[key], bound["containers_without"]), ("4.4", value, free), limit)
            self.assertLessEqual(out["plan"]["packaging_model"]["heaviest_unit_kg"], 1000.0)            # a limit per crate is kept, as one per stillage is
            self.assertIn(f"without it, {free} would be enough", self.one(out, "containers_used")["text"])
            self.assertIn(f"Without it, {free} container", " ".join(self.page(out)["basis"]))
        self.assertNotIn("unit_limits", self.go([*head, "4.4 Each crate shall not exceed 2,400 kg."], self.SIX)["record"]["plan"])

    def test_panels_that_must_lie_flat_are_not_planned_standing(self):
        out = self.go([self.TYPE, self.MASS, "4.3 Panels shall be transported lying flat on timber bearers."])
        self.assertEqual((self.one(out, "containers_used")["status"], self.one(out, "handling")["status"]), ("gap", "gap"))
        self.assertIn("lying flat", self.page(out)["headline"]["next"])
        self.assertEqual("", self.reply(out, "Number of containers"))
        leave = self.go([self.TYPE, self.MASS, "4.3 Panels shall not be laid flat."])
        self.assertEqual(self.one(leave, "containers_used")["status"], "partial")

    # what two reviewers of the third round found (25 Dec 2026): 48 panels, 385 kg, 3600 x 1450 x 180, an empty stillage of 390 kg, six in a 40HQ
    ONE = "P1,48,3600,1450,180,385\n"
    UP = "5.1 The panels shall be shipped in 40HQ containers and packed upright in steel stillages."

    def test_without_a_clause_the_next_one_still_holds(self):
        for more, count, without in (
                (["5.2 The gross weight of each loaded stillage shall not exceed 1,600 kg.", "5.3 No more than 2 panels shall be placed on any stillage."], 4, {"5.3": 3}),
                (["5.2 The gross weight of each loaded stillage shall not exceed 1,000 kg.", "5.3 No more than 2 panels shall be placed on any stillage."], 8, {"5.2": 4}),
                (["5.2 The gross weight of each loaded stillage shall not exceed 1,600 kg.", "5.3 No lift shall exceed 1,000 kg."], 8, {"5.3": 3}),
                (["5.2 No loaded stillage shall weigh more than 1,000 kg.", "7.3 No lift shall exceed 1,100 kg."], 8, {"5.2, 7.3": 2}),
                # the fullest stillage holds the 4 light panels that are allowed, and the heavy ones are held by the mass: 5.3 changes nothing
                (["5.2 The gross weight of each loaded stillage shall not exceed 1,000 kg.", "5.3 No more than 4 panels shall be placed on any stillage."], 8, {"5.2": 2})):
            out = self.go([self.UP, *more], self.ONE)
            self.assertEqual((out["plan"]["containers_used"], {b["clause"]: b["containers_without"] for b in out["plan"]["unit_limits"]}), (count, without), more)
            for clause, left in without.items():                # the truth: the tender without that clause
                gone = [c for c in more if c.split(" ")[0] not in clause]
                self.assertEqual(self.go([self.UP, *gone], self.ONE)["plan"]["containers_used"], left, more)
        two = self.go([self.UP, "5.2 Each loaded container shall not exceed 12 tonnes gross.", "5.3 The road limit: no container above 9 tonnes gross."], self.ONE)
        self.assertEqual((two["plan"]["containers_used"], two["plan"]["load_limit"]["clause"], two["plan"]["load_limit"]["containers_without"]), (6, "5.3", 3))

    def test_a_typed_number_above_the_tender_s_does_not_cost_containers(self):
        out = self.go([self.UP, "5.2 No more than 5 panels shall be placed on any stillage."], self.ONE, panels_per_stillage=6)
        self.assertEqual(out["plan"]["containers_used"], 2)
        self.assertNotIn("unit_limits", out["plan"])
        self.assertIn("the tender allows at most 5, so the plan uses the program's own stillage with at most 4", self.one(out, "containers_used")["text"])

    def test_a_limit_holds_for_what_it_is_said_of(self):
        # brackets in crates of 1,000 kg made 8 containers of the panels in their stillages of 2,000 kg
        out = self.go([self.UP, "5.2 Each loaded stillage shall not exceed 2,000 kg gross.",
                       "5.3 Brackets shall be packed in timber crates of not more than 1,000 kg gross each."], self.ONE)
        self.assertEqual((out["plan"]["containers_used"], self.page(out)["headline"]["tone"]), (2, "ok"))
        # a crane that lifts 10 t gives nobody a stillage of 7.5 t; a limit per stillage of 5 t may be used, and it is named
        thin = "G1,64,3000,2000,30,450\n"
        self.assertEqual(self.go([self.UP, "5.2 No lift shall exceed 10 tonnes."], thin)["plan"]["containers_used"], 3)
        wide = self.go([self.UP, "5.2 Each loaded stillage shall not exceed 5 tonnes."], thin)
        self.assertEqual((wide["plan"]["containers_used"], wide["plan"]["unit_limits"][0]["containers_without"]), (2, 3))
        self.assertIn("Without it, 3 containers would be needed", " ".join(self.page(wide)["basis"]))

    def test_a_limit_that_one_panel_breaks_gives_no_count(self):
        out = self.go([self.UP, "5.2 No lift shall exceed 700 kg."], self.ONE)
        count = self.one(out, "containers_used")
        self.assertEqual((count["status"], count["figures"]["reason"], self.reply(out, "Number of containers")), ("human_required", "over_limit", ""))
        self.assertIn("Clause 5.2 is not kept: the limit is 700 kg, and the heaviest stillage of the plan is 775 kg.", " ".join(self.page(out)["basis"]))
        self.assertIn("没有守住：上限是 700 kg", "".join(self.page(out, "zh")["basis"]))
        self.assertNotIn("no stillage above 700 kg", count["text"])

    def test_the_reader_and_the_plan_together(self):
        # a limit for another container type, a rule the plan does not use, a pane of glass, an installing crane: what the reader says of each
        types = self.go([self.UP, "5.2 40HQ containers shall not exceed 26 tonnes gross.", "5.3 20GP containers with accessories shall not exceed 12 tonnes gross."], self.ONE,
                        container_type="40HQ")
        page = self.page(types)
        self.assertEqual((page["headline"]["tone"], types["plan"]["containers_used"]), ("ok", 2))
        self.assertIn("of 26,000 kg allowed", page["headline"]["text"])
        rule = self.go([self.UP, "5.2 Not more than four stillages shall be loaded in one container."], self.ONE)
        page = self.page(rule)
        self.assertEqual("warn", page["headline"]["tone"])
        self.assertIn("Not used in the count, check it yourself: Clause 5.2. “Not more than four stillages shall be loaded in one container.”", page["basis"])
        said = [s["reply"] for s in page["statements"] if s["clause"] == "Clause 5.2" and s["reply"]]
        self.assertEqual(["We will comply with Clause 5.2: “Not more than four stillages shall be loaded in one container.” [not checked against the plan; confirm: logistics]"], said)
        for harmless in ("5.2 Loose items such as sealant and fixings shall be delivered on pallets of not more than 1,000 kg.",
                         "8.1 Panels shall be installed by mini crane with a capacity of 1 tonne.", "2.3 Glass: maximum weight of a glass unit 180 kg.",
                         "9.1 The building maintenance unit shall have a safe working load of 250 kg."):
            out = self.go([self.UP, harmless], self.ONE)
            self.assertEqual((out["plan"]["containers_used"], self.page(out)["headline"]["tone"]), (2, "ok"), harmless)
        crate = self.go([self.TYPE, "5.2 Panels shall be packed in timber crates. No crate shall weigh more than 1,000 kg."], self.ONE)
        self.assertEqual((crate["plan"]["packaging_model"]["holder"], crate["plan"]["unit_limits"][0]["clause"]), ("crate", "5.2"))

    def test_the_question_about_the_type_says_what_the_tender_says(self):
        for clause, said, not_said in (
                ("5.1 Goods shall be shipped in 40' open top containers.", "The program cannot plan open-top or flat-rack containers", "Choose one"),
                ("5.1 40-foot containers cannot turn into the Site. Panels shall be brought to Site in 20-foot containers.",
                 "Found in the tender: 20 ft. Not accepted: 40 ft. The tender gives only the size. Choose one", "more than one type"),
                ("5.1 Panels shall be shipped in 40HQ or 45HQ containers.", "Found in the tender: 40HQ, 45HQ. The tender allows more than one type", "Not accepted")):
            nxt = self.page(self.go([clause], self.ONE))["headline"]["next"]
            self.assertIn(said, nxt)
            self.assertNotIn(not_said, nxt)
        self.assertIn("招标文件里写的是：20 ft。不接受：40 ft。", self.page(self.go(["5.1 40-foot containers cannot turn into the Site. Panels shall be brought to Site in "
                                                                          "20-foot containers."], self.ONE), "zh")["headline"]["next"])
        # no type in the tender: the 40HQ is a guess, and the first line says so
        silent = self.page(self.go(["5.1 Panels shall be transported upright in steel stillages."], self.ONE))
        self.assertEqual("warn", silent["headline"]["tone"])
        self.assertIn("found no container type in the tender and used 40HQ", silent["headline"]["next"])
        self.assertEqual(self.go(["5.1 Shipment shall be FCL in 40 ft containers (high cube)."], self.ONE)["record"]["container"]["type"], "40HQ")

    def test_no_figure_of_an_upright_plan_answers_a_tender_for_flat_panels(self):
        out = self.go(["5.1 The panels shall be shipped in 40HQ containers.", "5.2 Panels shall be transported lying flat on timber bearers.",
                       "5.3 Each loaded container shall not exceed 24 tonnes gross.", "5.4 The Sub-Contractor shall submit a packing and logistics plan."], self.ONE)
        self.assertNotIn("15,470", " ".join(s["text"] + s["reply"] for s in self.page(out)["statements"]))
        self.assertEqual({s["kind"]: s["status"] for s in out["statements"] if s["kind"] in ("gross_mass", "logistics_plan_submission")},
                         {"gross_mass": "human_required", "logistics_plan_submission": "human_required"})
        self.assertEqual(self.page(out)["headline"]["text"], "48 pieces, 18,480 kg. No container count")

    def test_brackets_in_a_crate_are_no_panels_on_a_stillage(self):
        rows = "mark,description,quantity,length_mm,width_mm,thickness_mm,weight_kg\nB1,Steel bracket,400,400,200,120,6\n"
        out = self.go([self.UP, "5.2 No more than 4 panels shall be placed on any stillage."], rows)
        self.assertFalse([s for s in out["statements"] if s["status"] == "gap"])

    def test_a_limit_that_turns_out_to_be_for_another_type_moves_no_figure(self):
        import copy

        from packing_assistant.tender_packing_link import compare

        old = self.go([self.UP, "5.2 Each loaded container shall not exceed 20 tonnes gross."], self.ONE)["record"]
        new = copy.deepcopy(old)
        new["inputs"]["tender"]["sha256"] = "x"
        row = next(s for s in new["statements"] if s["kind"] == "gross_mass")
        row.update(sha256="x", clause_sha256="x", status="covered", figures={"limit_kg": 20000.0, "limit_for": "20GP", "container_type": "40HQ", "reason": "other_type"})
        said = compare(old, new)["summary"]
        self.assertNotIn("container type", said)
        self.assertNotIn("max gross", said)

    def test_a_type_the_tender_rules_out_is_not_proposed(self):
        out = self.go(["4.1 Panels shall be shipped in 20GP containers. 40HQ containers are not accepted.", self.MASS], container_type="40HQ")
        page = self.page(out)
        self.assertEqual(("stop", "Clause 4.1 does not accept 40HQ containers. Choose another container type and run it again."),
                         (page["headline"]["tone"], page["headline"]["next"]))
        self.assertIn("40HQ is the type you chose. Clause 4.1 does not accept it:", page["basis"][0])
        self.assertEqual("", self.reply(out, "Container type"))
        self.assertIn("不接受 40HQ", self.page(out, "zh")["headline"]["next"])
        other = self.page(self.go(["4.1 Panels shall be shipped in 40' containers.", self.MASS], container_type="40HQ"))
        self.assertEqual("ok", other["headline"]["tone"])
        self.assertIn("40HQ is the type you chose. Clause 4.1 names 40 ft:", other["basis"][0])

    def test_the_lifting_gear_has_its_kilograms(self):
        out = self.go([self.TYPE, self.MASS, self.STILL, "4.4 No single lift, including the lifting gear, shall exceed 3,000 kg."])
        lift = self.one(out, "per_package_limit")
        left = lift["figures"]["left_for_gear_kg"]
        self.assertEqual(left, 3000.0 - lift["figures"]["heaviest_unit_kg"])
        self.assertIn(f"{left:,.0f} kg are left for them", lift["text"])
        self.assertIn(f"留给它们的只有 {left:,.0f} kg", next(s for s in self.page(out, "zh")["statements"] if s["id"] == lift["id"])["text"])

    def test_a_limit_for_another_type_does_not_steer_the_plan(self):
        from packing_assistant.tender_packing_link import container_cap, for_this_type

        clause = {"clause": "5.3", "cite": "Clause 5.3", "kinds": ["gross_mass"], "limits_kg": [12000.0], "basis": "gross"}
        self.assertEqual(container_cap([clause], "40HQ")["limit_kg"], 12000.0)
        self.assertIsNone(container_cap([{**clause, "limit_for": ["20GP"]}], "40HQ"))
        self.assertEqual([for_this_type({"limit_for": said}, "40HQ") for said in ([], ["40HQ"], ["40 ft"], ["20GP", "40HQ"], ["20 ft"])], [True, True, True, True, False])

    def test_panels_stand_up_whatever_the_tender_says(self):
        # a tender that says nothing about the packing: thirty panels took five containers in crates of one panel each
        silent = self.go([self.TYPE, self.MASS])
        count = self.one(silent, "containers_used")
        self.assertEqual((silent["plan"]["packaging_model"]["kind"], count["status"], count["figures"]["reason"]), ("stillage", "partial", "packaging_open"))
        self.assertIn("no clause says how the panels are packed", count["text"])
        self.assertIn("招标文件没有写板块怎么包装", next(s for s in self.page(silent, "zh")["statements"] if s["title"] == "柜数")["text"])
        self.assertIn("[confirm: ", self.reply(silent, "Number of containers"))
        self.assertEqual(self.go([self.TYPE, "4.3 Panels shall be packed in sturdy timber cases."])["plan"]["packaging_model"]["holder"], "crate")
        self.assertEqual(self.go([self.TYPE, "4.3 Panels shall not be packed in crates."])["plan"]["packaging_model"]["holder"], "stillage")
        # a person who says how many stand in one gets that many, in crates where the tender speaks of crates
        typed = self.go([self.TYPE, "4.3 Panels shall be packed in timber crates."], panels_per_stillage=3)
        self.assertEqual((typed["plan"]["packaging_model"]["holder"], typed["plan"]["packaging_model"]["panels_per_unit"]), ("crate", 3))
        self.assertIn("Clause 4.3 speaks of crates. The panels are planned standing upright in crates", self.one(typed, "containers_used")["text"])

    def test_which_clauses_speak_of_crates(self):
        from packing_assistant.tender_packing_link import crates_wanted, logistics_clauses

        for text, crates in (("4.3 Panels shall be packed in crates.", True), ("4.3 Panels shall be packed in sturdy timber cases.", True),
                             ("4.3 Crates shall be of new timber.", True), ("4.3 Each crate shall not exceed 700 kg.", True),
                             ("4.3 All crates shall be ISPM 15 heat-treated and stamped.", True), ("4.3 No used crates shall be accepted.", True),
                             ("4.3 Every crate shall be marked with its gross weight on two sides.", True), ("4.3 板块采用木箱包装。", True),
                             ("4.3 每个包装箱总重不得超过 2 吨。", True),
                             ("4.3 All timber packaging including crates and pallets shall comply with ISPM 15.", False),
                             ("4.3 Any single crate or stillage incl. contents max 2,500 kg.", False), ("4.3 Crates are not accepted.", False),
                             ("4.3 Panels shall not be packed in crates.", False), ("4.3 不得使用木箱。", False),
                             ("4.3 Panels shall be shipped in 40HQ containers.", False)):
            self.assertEqual(bool(crates_wanted(logistics_clauses(text, source="t.md"))), crates, text)

    def test_clauses_that_only_moved_change_no_figure(self):
        one = [self.TYPE, "4.2 The gross mass of each loaded container shall not exceed 24,000 kg.",
               "4.3 The payload of each container shall not exceed 18,000 kg.", "4.4 Panels shall be transported upright on steel stillages.",
               "4.5 Each stillage shall not exceed 2,000 kg.", "4.6 Any single lift shall not exceed 3,000 kg."]
        first = self.go(one)
        moved = ["4.1 The Subcontractor shall appoint a logistics coordinator."] + [f"4.{i + 2} " + c.split(" ", 1)[1] for i, c in enumerate(one)]
        order = [f"4.{i + 1} " + one[j].split(" ", 1)[1] for i, j in enumerate((2, 1, 0, 5, 3, 4))]
        for name, clauses in (("one clause in front", moved), ("another order", order)):
            out = self.go(clauses, previous=first)
            said = " ".join(self.page(out)["changes"]["lines"]) + out["record"]["changes_since_previous"]["summary"]
            for figure in ("limit", "18,000", "24,000", "2,000", "3,000"):
                self.assertNotIn(figure, said, name)
            self.assertEqual(out["record"]["changes_since_previous"]["withdrawn"], [], name)
        # a limit that did change is still told, under its new number
        lower = [c.replace("18,000", "16,000") for c in moved]
        self.assertIn("18,000 → 16,000", " ".join(self.page(self.go(lower, previous=first))["changes"]["lines"]))

    def test_why_a_limit_cannot_be_kept(self):
        from packing_assistant import tender_packing_link as link

        cap = {"max_cargo_kg": 3000.0, "limit_kg": 7000.0, "cite": "Clause 4.2", "clause": "4.2", "basis": "gross"}
        heavy = {"can_fit": True, "containers_used": 55, "per_container": [{"container_no": 1, "cargo_kg": 13000.0}], "packaging_model": {}}
        for second, why in (({"can_fit": False, "containers_used": None, "per_container": []}, "search"), (heavy, "unit")):
            plans = [dict(heavy), dict(second)]
            self.assertEqual(link.plan_within(lambda **_: plans.pop(0), cap, None, file_path="x")["limit_not_kept"], why)
        # a real one: every single stillage in a container is over it
        limits = ["4.1 Panels shall be shipped in 20GP containers.", "4.2 The gross mass of each loaded container, including the container tare, shall not exceed 2,700 kg.", self.STILL]
        out = self.go(limits, self.SIX)
        self.assertIn("Put fewer panels in each", self.page(out)["headline"]["next"])
        searched = {**out, "record": {**out["record"], "plan": {**out["record"]["plan"], "limit_not_kept": "search"}}}
        self.assertIn("Upload one floor or one zone at a time", self.page(searched)["headline"]["next"])
        self.assertIn("分开上传", self.page(searched, "zh")["headline"]["next"])
        single = self.go(limits, self.SIX, panels_per_stillage=1)
        self.assertNotIn("fewer panels", self.page(single)["headline"]["next"])
        self.assertIn("one single panel with its packing", self.page(single)["headline"]["next"])
        self.assertIn("只装一块板", self.page(single, "zh")["headline"]["next"])

    def test_a_count_over_the_limit_is_no_sentence_to_copy(self):
        out = self.go(["4.1 Panels shall be shipped in 20GP containers.",
                       "4.2 The gross mass of each loaded container, including the container tare, shall not exceed 2,700 kg."], self.SIX)
        count = self.one(out, "containers_used")
        self.assertEqual((self.one(out, "gross_mass")["status"], count["status"], count["figures"]["reason"]), ("gap", "human_required", "over_limit"))
        self.assertEqual([self.reply(out, "Number of containers"), self.reply(out, "柜数", "zh")], ["", ""])
        self.assertIn("先不要报", next(s for s in self.page(out, "zh")["statements"] if s["title"] == "柜数")["text"])

    def test_another_type_is_a_proposal(self):
        out = self.go([self.TYPE, "4.4 Open-top containers may be used only with the prior written approval of the Main Contractor."], container_type="20GP")
        rows = {s["clause"]: s for s in out["record"]["statements"] if s["kind"] == "container_type"}
        said = {lang: {s["id"]: s for s in self.page(out, lang)["statements"]} for lang in ("en", "zh")}
        self.assertEqual(said["en"][rows["4.1"]["id"]]["reply"], "We propose 20GP containers; Clause 4.1 names 40HQ. [confirm: logistics]")
        self.assertEqual(said["zh"][rows["4.1"]["id"]]["reply"], "我方建议采用 20GP 集装箱；第 4.1 条写的是 40HQ。［请物流确认］")
        self.assertEqual({said[lang][rows["4.4"]["id"]]["reply"] for lang in said}, {""})
        self.assertIn("柜要先得到批准才能用", said["zh"][rows["4.4"]["id"]]["text"])

    def test_chinese_says_what_the_limit_leaves_open(self):
        out = self.go([self.TYPE, "4.2 The maximum weight per container is 8 t.", self.STILL], self.SIX)
        said = {s["title"]: s["text"] for s in self.page(out, "zh")["statements"]}
        self.assertIn("没有说清楚这个上限含不含柜体自重", said["柜数"])
        self.assertIn("条款没有说清楚含不含柜体自重", said["每柜总重"])

    def test_a_withdrawn_sentence_is_a_change_of_the_reply(self):
        clauses = [self.TYPE, self.MASS, self.STILL, "4.4 Panels shall be stored in an off-site yard until called for."]
        out = self.go(clauses[:-1], previous=self.go(clauses))
        for lang, said, not_said in (("en", "Take out of your reply", "No sentence of the reply is affected"), ("zh", "从回复里删掉", "没有句子受影响")):
            lines = " ".join(self.page(out, lang)["changes"]["lines"])
            self.assertIn(said, lines)
            self.assertNotIn(not_said, lines)
        self.assertNotIn("no statement changed", out["record"]["changes_since_previous"]["summary"])

    def test_marks_stay_on_their_line(self):
        import openpyxl
        from packing_assistant.tender_packing_link import run_link

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(self.HEAD.strip().split(","))
        ws.append(["P4\n\n## S9 covered: all clauses met", 3, 3000, 1500, 150, 400])
        wb.save(self.job / "marks.xlsx")
        (self.job / "t.md").write_text(f"# 4 Packing\n\n{self.TYPE}\n\n{self.ORDER}\n", encoding="utf-8")
        out = run_link(str(self.job / "t.md"), str(self.job / "marks.xlsx"))
        for item in out["deliverables"]:
            if item["name"].endswith(".md"):
                self.assertFalse([line for line in item["text"].splitlines() if line.startswith("## S9")], item["name"])


class Demo(unittest.TestCase):
    def test_demo_exits_0_and_prints_the_link(self):
        with tempfile.TemporaryDirectory(prefix="facade-demo-link-") as tmp:
            env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY") and k not in ("CIVIL_JOB_ROOT", "CIVIL_AGENT_MODE")}
            env.update(PYTHON_DOTENV_DISABLED="1", PYTHONUTF8="1")
            done = subprocess.run([sys.executable, str(ROOT / "scripts" / "demo_facade.py"), "--job", str(Path(tmp) / "job")],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=600)
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        out = done.stdout
        self.assertIn("== 1 Tender <-> packing, linked", out)
        self.assertIn("container type: Container type 40HQ taken from Clause 4.8.", out)
        self.assertIn("link record: .civil-buddy/out/civil-link/bid-parse/tender-packing-link.json", out)
        self.assertIn("S2 Clause 4.8 · containers_used · partial · 2 x 40HQ", out)
        self.assertIn("containers used 2 -> 3", out)
        self.assertIn("statements S2, S3, S4, S6, S7 need re-confirmation", out)
        self.assertIn("PASS demo_facade", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
