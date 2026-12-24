#!/usr/bin/env python3
"""Panel lists as the first three users of the trial program wrote them (24 Dec 2026).

Each of these lists either gave a confident wrong count ("every piece and kilogram on the list is in a crate" with half
of the panels missing) or no plan with a hint that named the wrong column. The rule now: what was not read, was filled
in or was taken for granted is said with the row, sheet or column, and a row that cannot be read stops the plan. Next to
each case stands a normal list that must read as before.

reading (table_mapper.last_reading, carried by run_plan in parse["reading"]) holds sheet, sheets_not_read, rows_used,
pieces, total_kg, rows_not_used, assumptions, problems and unread_columns_digest.

SecondRound holds what two checkers and three simulated users found next, on the same day: lists that were still read
wrong without a word (the weight of the row under "Weight (kg)", "Qty per floor" for the total, the glass for the panel,
pounds for kilograms, "Quantity (pcs)" not known), and ordinary lists that were refused. The rule there: where two
readings give different figures, the list itself proves one and the reading says so, or one question names the columns.

Every sheet is SYNTHETIC and built in a temp folder. No model, no network. ~25 s. Runs alone and with
scripts/test_panel_list_reading.py (the check panel-list-reading).
"""
from __future__ import annotations

import csv
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

import openpyxl  # noqa: E402

from packing_assistant.tools.pack_ship_solve import (draft_booking, load_materials, plan_blockers, reading_sentence, rows_needing_human,  # noqa: E402
                                                      run_plan, unread_columns_sentence)
from packing_assistant.tools.table_mapper import build_column_map, load_table, parse_table_file, parse_table_rows  # noqa: E402

HEAD = ["id", "name", "quantity", "weight_kg", "length_mm", "width_mm", "height_mm"]
ROWS = [[f"P0{i}", f"Panel L{i + 4}", 6, 450, 4200, 1500, 250] for i in range(1, 5)]        # 24 pieces, 10,800 kg
FACTORY = ["Panel Mark", "Description", "Qty", "Unit Wt (kg)", "W (mm)", "H (mm)", "D (mm)", "Level"]
CHINESE = ["板块编号", "宽(mm)", "高(mm)", "厚(mm)", "单重(kg)", "数量", "楼层"]


def factory(i: int, level: str = "L5") -> list:
    return [f"CW-0{i}", "Unitised panel", 6, 450, 1500, 4200, 250, level]


def chinese(weight: float = 264, floor: str = "5F") -> list:
    return [[f"DY-05-0{i}", 1500, 3200, 180, weight, 3, floor] for i in range(1, 5)]        # 12 pieces, 3,168 kg


class FirstUsers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="first-users-")
        cls.dir, cls.n = Path(cls.tmp.name), 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    def path(self, suffix: str) -> Path:
        type(self).n += 1
        return self.dir / f"list{self.n}{suffix}"

    def book(self, *sheets, merge=(), active: int = 0) -> Path:
        """sheets: (title, rows) or only rows; merge: ranges of the first sheet."""
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for k, item in enumerate(sheets):
            title, rows = item if isinstance(item, tuple) else (f"Panels {k + 1}", item)
            ws = wb.create_sheet(title)
            for row in rows:
                ws.append(row)
            for ref in merge if k == 0 else ():
                ws.merge_cells(ref)
        wb.active = active
        path = self.path(".xlsx")
        wb.save(path)
        return path

    def plan(self, *sheets, merge=(), lang="en", **more):
        path = sheets[0] if isinstance(sheets[0], Path) else self.book(*sheets, merge=merge, **more)
        out = run_plan(file_path=str(path), container_type="40HQ", lang=lang)
        self.reading = out["parse"]["reading"]
        return out

    def assertPlans(self, out, pieces, kg):
        self.assertTrue(out["ok"], (out.get("error"), out.get("needs_human"), out.get("detail")))
        kept = out["conservation"]
        self.assertEqual((kept["pieces_in"], kept["pieces_out"], kept["kg_in"]), (pieces, pieces, kg))
        # the statement about "every piece on the list" rests on the file
        self.assertEqual((kept["pieces_on_list"], self.reading["pieces"], self.reading["total_kg"]), (pieces, pieces, kg))
        self.assertEqual(self.reading["problems"], [])

    def assertStops(self, out, rows, *words):
        """No plan, no count; one question per row, and the person reads the same rows in reading["problems"]."""
        self.assertFalse(out["ok"])
        self.assertNotIn("containers_used", out)
        self.assertNotIn("can_fit", out)
        self.assertEqual([n.get("sheet_row") for n in out.get("needs_human") or []], rows)
        self.assertEqual(sorted({r for p in self.reading["problems"] for r in p["rows"]}), [r for r in rows if r])
        text = " ".join(p["text"] for p in self.reading["problems"])
        for word in words:
            self.assertIn(word, text)
        for p in self.reading["problems"]:
            self.assertTrue({"row", "mark", "field", "value", "text"} <= set(p), p)
            self.assertNotRegex(p["text"], r"None|can_fit|geom_slot|_mm\b|HTTP|M00\d")
            self.assertRegex(p["text_zh"], r"[\u4e00-\u9fff]")

    def codes(self):
        return [a["code"] for a in self.reading["assumptions"]]

    def said(self, code):
        return next(a for a in self.reading["assumptions"] if a["code"] == code)

    # ------------------------------------------------------------------ M1: rows that vanished
    def test_m1_a_row_without_weight_and_size_stops_the_plan(self):
        self.assertPlans(self.plan([HEAD, *ROWS]), 24, 10800.0)
        self.assertEqual((self.codes(), self.reading["rows_not_used"], self.reading["rows_used"], self.reading["sheet"]), ([], [], 4, "Panels 1"))
        out = self.plan([HEAD, *ROWS[:3], ["P04", "Panel L8", 6, None, None, None, None]])
        self.assertStops(out, [5], "Row 5 (P04) has no weight and no size")
        self.assertEqual(self.reading["rows_not_used"][0]["row"], 5)
        self.assertEqual(self.reading["pieces_on_list"], 24)         # the file's own count, not the 18 of the rows kept
        out = self.plan([HEAD, *ROWS[:3], ["P04", "Panel L8", 6, "TBC", "TBC", "TBC", "TBC"]])
        self.assertStops(out, [5], "Row 5 (P04)", "TBC")
        # no quantity either: a mark alone, or a mark and a floor
        for row in (["CW-05"], ["CW-05", None, None, None, None, None, None, "L7"], [None, "Unitised panel", "TBC", "TBC"]):
            with self.subTest(row=row):
                self.assertStops(self.plan([FACTORY, factory(1), factory(2), row]), [4], "Row 4")

    def test_m1_a_cell_that_is_not_a_number_is_named(self):
        out = self.plan([HEAD, *ROWS[:2], [*ROWS[2][:3], "TBC", *ROWS[2][4:]], [*ROWS[3][:6], "450-460"]])
        self.assertEqual([n["sheet_row"] for n in out["needs_human"]], [4, 5])
        self.assertIn("Row 4 (P03): the weight TBC is not a number", out["needs_human"][0]["ask"])
        self.assertIn("Row 5 (P04): 450-460 in the column height_mm is not one length", out["needs_human"][1]["ask"])

    def test_m1_figures_without_a_mark_stop_the_plan(self):
        self.assertStops(self.plan([FACTORY, factory(1), factory(2), [None, None, 2, 450, 1500, 4200, 250, "L7"]]), [4], "no panel mark or name")
        # an empty description beside a mark is no reason to lose the row (it was dropped without a word)
        out = self.plan([FACTORY, factory(1), ["CW-02", None, *factory(2)[2:]]])
        self.assertPlans(out, 12, 5400.0)

    def test_m1_headings_notes_and_totals_are_listed_and_do_not_stop(self):
        rows = [["Tower A"], FACTORY, ["LEVEL 5"], factory(1), factory(2), [], ["Level 6"], factory(3, "L6"), factory(4, "L6"),
                [None, None, 24], ["Notes:"], ["1. All panels to be shipped upright"], ["Prepared by", "A. Person", "Date", "26/9"]]
        self.assertPlans(self.plan(rows, merge=["A3:H3"]), 24, 10800.0)
        self.assertEqual([(r["row"], r["mark"]) for r in self.reading["rows_not_used"]],
                         [(3, "LEVEL 5"), (7, "Level 6"), (11, "Notes:"), (12, "1. All panels to be shipped upright"), (13, "Prepared by")])
        self.assertEqual([r["row"] for r in self.reading["skipped_summary_rows"]], [10])      # a total row without a label
        self.assertIn("5 headings, notes or signature lines passed over (rows 3, 7, 11, 12, 13)", reading_sentence(self.reading))       # they are no goods left out
        self.assertEqual([r["kind"] for r in self.reading["rows_not_used"]], ["heading", "heading", "note", "note", "signature"])
        # quantity 0 is written, so it is no question; it is listed
        self.assertPlans(self.plan([HEAD, *ROWS, ["P05", "Panel L9", 0, 450, 4200, 1500, 250]]), 24, 10800.0)
        self.assertEqual([(r["row"], r["why"]) for r in self.reading["rows_not_used"]], [(6, "the quantity is 0")])
        # a dash in the size cells is no size, and the word may stand last
        for label in ("TOTAL", "Level 5 total", "5F小计"):
            with self.subTest(label=label):
                self.assertPlans(self.plan([FACTORY, factory(1), [label, None, 6, 2700, "-", "-", "-"], factory(2)]), 12, 5400.0)
        # the header repeated on the second page is no panel
        self.assertPlans(self.plan([FACTORY, factory(1), FACTORY, factory(2)]), 12, 5400.0)

    def test_m1_merged_cells_are_filled_and_said(self):
        merge = [f"{c}{r}:{c}{r + 1}" for c in "DEFG" for r in (2, 4)]
        self.assertPlans(self.plan([HEAD, *ROWS], merge=merge), 24, 10800.0)          # was 12 pieces, 3 containers
        note = self.said("merged_cells_filled")
        self.assertEqual(note["rows"], [2, 3, 4, 5])
        self.assertIn("size and weight", note["text"])
        # across the size columns: one combined cell
        out = self.plan([["Mark", "Qty", "Unit Wt (kg)", "L (mm)", "W (mm)", "H (mm)"], ["P1", 6, 450, "4200 x 1500 x 250"]], merge=["D2:F2"])
        self.assertPlans(out, 6, 2700.0)
        # a subtotal inside the merged range takes nothing from it
        self.assertPlans(self.plan([FACTORY, factory(1), factory(2), ["Subtotal", None, 12]], merge=["D2:D4", "E2:E4"]), 12, 5400.0)
        # the combined cell under a header that names only the length: all sizes are there, nothing is missing
        self.assertPlans(self.plan([["Mark", "Qty", "Unit Wt (kg)", "Length"], ["P1", 6, 450, "4200 x 1500 x 250"]]), 6, 2700.0)
        # the mark over several rows
        self.plan([FACTORY, factory(1), factory(2)], merge=["A2:A3", "B2:B3"])
        self.assertEqual(load_table(self.book([FACTORY, factory(1), factory(2)], merge=["A2:A3"]))[1]["id"], "CW-01")

    def test_m1_tall_rows_are_one_row(self):
        # each panel written over two sheet rows, every cell merged: nothing to fill and nothing to ask
        rows = [FACTORY]
        for i in range(1, 5):
            rows += [factory(i), []]
        self.assertPlans(self.plan(rows, merge=[f"{c}{r}:{c}{r + 1}" for c in "ABCDEFGH" for r in (2, 4, 6, 8)]), 24, 10800.0)
        self.assertNotIn("merged_cells_filled", self.codes())

    def test_m1_a_total_that_differs_is_shown(self):
        self.assertPlans(self.plan([FACTORY, *(factory(i) for i in range(1, 5)), ["TOTAL", None, 30]]), 24, 10800.0)
        self.assertIn("says 30 pieces, but the rows read add up to 24", self.said("total_row_differs")["text"])
        self.plan([FACTORY, *(factory(i) for i in range(1, 5)), ["TOTAL", None, 24]])
        self.assertNotIn("total_row_differs", self.codes())

    # ------------------------------------------------------------------ M2, C3: units and absurd values
    def test_m2_a_unit_in_the_cell_is_used(self):
        for cell, kg in (("0.45 t", 10800.0), ("0,45 t", 10800.0), ("0.45 tonnes", 10800.0), ("400 lb", 4354.487), ("450 kg/pc", 10800.0)):
            with self.subTest(cell=cell):
                self.assertPlans(self.plan([HEAD, *([*r[:3], cell, *r[4:]] for r in ROWS)]), 24, kg)
                if cell != "450 kg/pc":
                    self.assertIn(cell, self.said("cell_unit_converted")["text"])
        self.assertPlans(self.plan([HEAD, *([*r[:4], "4.2 m", "1.5 m", "250 mm"] for r in ROWS)]), 24, 10800.0)
        self.assertEqual(self.said("cell_unit_converted")["rows"], [2, 3, 4, 5])
        # the unit that the header names already: nothing was converted, nothing to say
        self.assertPlans(self.plan([HEAD, *([*r[:3], "450 kg", "4,200 mm", *r[5:]] for r in ROWS)]), 24, 10800.0)
        self.assertEqual(self.codes(), [])
        # a combined cell with its own units, and one without beside it
        out = self.plan([["Mark", "Qty", "Unit Wt (kg)", "Size"], ["P1", 6, 450, "4.2 m x 1.5 m x 250 mm"], ["P2", 6, 450, "4200x1500x250"]])
        self.assertPlans(out, 12, 5400.0)

    def test_m2_another_unit_stops_the_row(self):
        for cell in ("35 kg/m2", "35 kg/m²", "4.4 kN"):
            with self.subTest(cell=cell):
                out = self.plan([HEAD, [*ROWS[0][:3], cell, *ROWS[0][4:]], *ROWS[1:]])
                self.assertStops(out, [2], "Row 2 (P01): the weight", "is not a weight of one piece")
        # the same in the header: a weight per area is not the weight of a panel
        self.assertEqual(build_column_map(["Weight (kg/m2)", "重量(kg/㎡)", "Weight per m"]), {})
        out = self.plan([["Mark", "Qty", "Weight (kg/m2)", "W (mm)", "H (mm)", "D (mm)"], ["P1", 6, 60, 1500, 4200, 250]])
        self.assertIn("is a weight per area or length", out["detail"])
        self.assertEqual(build_column_map(["Weight (kg/pc)"]), {"Weight (kg/pc)": "weight_kg"})

    def test_m2_absurd_sizes_and_weights_stop(self):
        out = self.plan([HEAD, *([*r[:4], 4.2, 1.5, 0.25] for r in ROWS)])
        self.assertStops(out, [2, 3, 4, 5], "4 rows have the same problem (rows 2 to 5)", "the length is read as 4.2 mm", "in metres")
        self.assertEqual(len(self.reading["problems"]), 1)           # one mistake, one sentence, all rows named
        self.assertEqual(out["needs_human"][1]["ask"], "Row 3 (P02): the same as row 2 (4.2).")
        out = self.plan([FACTORY, ["CW-01", "Unitised panel", 6, 45000, 1500, 4200, 250, "L5"], factory(2)])
        self.assertStops(out, [2], "Row 2 (CW-01): the weight is read as 45,000 kg", "too heavy")
        # a cladding sheet is thin and light, a mullion long and slim, a crate of brackets no panel: all plausible
        for row in (["CL-01", "Cladding sheet", 6, 40, 1200, 2400, 4, ""], ["M-01", "Mullion", 6, 25, 60, 3600, 150, ""],
                    ["BR-01", "Bracket crate", 1, 800, 1000, 1200, 800, ""]):
            with self.subTest(row=row):
                self.plan([FACTORY, row])
                self.assertEqual(self.reading["problems"], [])
        # a thickness of 4 beside sizes in mm, no unit in the headers, is 4 mm and not 4 m
        parsed = parse_table_file(self.book([["Mark", "Qty", "Weight", "W", "H", "T"], ["P1", 6, 40, 1200, 2400, 4]]))
        self.assertEqual(sorted(parsed["materials"][0][k] for k in ("length_mm", "width_mm", "height_mm")), [4.0, 1200.0, 2400.0])

    def test_c3_tonnes_under_a_header_without_a_unit(self):
        head = [*CHINESE[:4], "重量", *CHINESE[5:]]
        out = self.plan([head, *chinese(0.264)])                   # was a plan for 3 kg with a green "covered"
        self.assertStops(out, [2, 3, 4, 5], "0.264 kg", "Is the weight in tonnes?")
        self.assertIn("按吨", self.reading["problems"][0]["text_zh"])
        self.assertPlans(self.plan([head, *chinese(264)]), 12, 3168.0)
        self.assertIn("read as kg", self.said("unit_assumed")["text"])

    # ------------------------------------------------------------------ M3: quantity
    def test_m3_missing_quantities(self):
        rows = [list(r) for r in ROWS]
        rows[1][2] = rows[3][2] = None
        self.assertStops(self.plan([HEAD, *rows]), [3, 5], "Row 3 (P02) has no quantity", "Row 5 (P04) has no quantity")
        # merged: the total of both rows, or the quantity of each?
        out = self.plan([HEAD, *ROWS], merge=["C2:C3"])
        self.assertStops(out, [2, 3], "the quantity 6 is in one merged cell for rows 2, 3", "Is it the total of these rows")
        # no quantity column at all: planned, and said
        out = self.plan([[h for h in HEAD if h != "quantity"], *([*r[:2], *r[3:]] for r in ROWS)])
        self.assertPlans(out, 4, 1800.0)
        self.assertIn("each row is counted as 1 piece (4 rows = 4 pieces)", self.said("quantity_column_missing")["text"])
        self.assertIn("each row is counted as 1 piece", reading_sentence(self.reading))
        self.assertFalse(draft_booking(file_path=str(self.book([HEAD, *rows])))["ok"])        # the other tools ask as well

    def test_m3_a_column_no_that_may_be_the_quantity(self):
        head = ["Mark", "No.", "Unit Wt (kg)", "W (mm)", "H (mm)", "D (mm)"]
        out = self.plan([head, *([f"P{i}", 6, 450, 1500, 4200, 250] for i in range(1, 4))])
        self.assertFalse(out["ok"])
        self.assertIn("rename the column to 'Qty'", out["needs_human"][0]["ask"])
        # 1, 2, 3 is a line number
        self.assertPlans(self.plan([head, *([f"P{i}", i, 450, 1500, 4200, 250] for i in range(1, 4))]), 3, 1350.0)

    # ------------------------------------------------------------------ M4: sheets
    def test_m4_two_lists_in_one_workbook_are_a_question(self):
        two = (("Level 5-8", [HEAD, *ROWS]), ("Level 9-12", [HEAD, *([f"Q{r[0][1:]}", *r[1:]] for r in ROWS)]))
        out = self.plan(*two)
        self.assertFalse(out["ok"])
        self.assertIn("'Level 5-8' (4 rows), 'Level 9-12' (4 rows)", self.reading["problems"][0]["text"])
        self.assertEqual((self.reading["sheet"], self.reading["sheets_not_read"]),
                         ("Level 5-8", [{"name": "Level 9-12", "rows": 4, "looks_like_list": True}]))
        # the caller chose the sheet: no question, the other one is still named
        chosen = parse_table_file(self.book(*two), sheet="Level 9-12")
        self.assertEqual(([m["id"] for m in chosen["materials"]], chosen["reading"]["problems"]), (["Q01", "Q02", "Q03", "Q04"], []))
        self.assertEqual(chosen["reading"]["sheets_not_read"][0]["name"], "Level 5-8")

    def test_m4_a_cover_sheet_first(self):
        out = self.plan(("Cover", [["Cover sheet"], ["Project X"]]), ("Panels", [HEAD, *ROWS]))
        self.assertPlans(out, 24, 10800.0)
        self.assertEqual((self.reading["sheet"], self.reading["sheets_not_read"]), ("Panels", [{"name": "Cover", "rows": 2, "looks_like_list": False}]))
        self.assertIn("Cover is not a panel list", self.said("sheet_chosen")["text"])
        # a list whose mark column is not known is still the list: another sheet does not take its place
        out = self.plan(("Rev B", [["Kennung", *HEAD[2:]], *([r[0], *r[2:]] for r in ROWS)]), ("Rev A", [HEAD, *ROWS[:2]]))
        self.assertFalse(out["ok"])
        self.assertEqual((self.reading["sheet"], self.reading["problems"][0]["code"]), ("Rev B", "several_lists"))
        # a drawing register and a calendar are no second list; they are named
        out = self.plan(("Panels", [HEAD, *ROWS]), ("Drawings", [["No", "Drawing title", "Rev"], [1, "Elevation", "A"]]),
                        ("Dates", [["Panel Mark", "Qty", "Date"], ["P01", 6, "1 Feb"]]))
        self.assertPlans(out, 24, 10800.0)
        self.assertEqual([s["name"] for s in self.reading["sheets_not_read"]], ["Drawings", "Dates"])
        self.assertIn("not read: Drawings (2 rows), Dates (2 rows)", reading_sentence(self.reading))

    # ------------------------------------------------------------------ T4: English headers
    def test_t4_the_usual_factory_headers(self):
        head = ["Panel ID", "Type", "W (mm)", "H (mm)", "D (mm)", "Unit wt (kg)", "Qty", "Zone"]
        rows = [[f"A05-CW-0{i}", "CW", 1500, 4200, 250, 450, 6, "A"] for i in range(1, 5)]
        self.assertPlans(self.plan([["Project"], ["List"], [], head, *rows, ["TOTAL", *[None] * 5, 24]]), 24, 10800.0)
        self.assertEqual(self.reading["unmapped_columns"], ["Zone"])
        for mark in ("Panel ID", "Panel No.", "Panel Ref", "PanelID", "Panel Code", "Panel", "Unit No"):
            self.assertEqual(build_column_map([mark]), {mark: "id"}, mark)
        for third in ("D", "T", "Thk", "D (mm)", "T_mm"):
            self.assertEqual(build_column_map(["W", "H", third])[third], "length_mm", third)
        # D and T fill a gap only: not beside L, W and H, not alone, and a glass thickness is not the panel's depth
        self.assertNotIn("D", build_column_map(["L", "W", "H", "D"]))
        self.assertEqual(build_column_map(["D"]), {})
        self.assertNotIn("Glass Thickness (mm)", build_column_map(["W", "H", "Glass Thickness (mm)"]))
        # a mark column is a better name than the line number beside it; alone the line number stays
        self.assertEqual(build_column_map(["No", "Panel ID"]), {"Panel ID": "id"})
        self.assertEqual(build_column_map(["No"]), {"No": "id"})
        self.assertNotIn("id", build_column_map(["No. of panels", "Project No", "Phone No"]).values())

    def test_t4_the_missing_column_is_named(self):
        head = ["Kennung", "W (mm)", "H (mm)", "D (mm)", "Unit wt (kg)", "Qty", "Zone"]
        rows = [[f"A05-CW-0{i}", 1500, 4200, 250, 450, 6, "A"] for i in range(1, 5)]
        out = self.plan([head, *rows])
        self.assertEqual(out["error"], "no_materials")
        self.assertIn("No column with the panel mark or name was found. Rename the column Kennung to 'Panel Mark'", out["detail"])
        self.assertIn("panel mark or name", unread_columns_sentence(self.reading))
        # rename only what the sentence says, and it plans
        self.assertPlans(self.plan([["Panel Mark", *head[1:]], *rows]), 24, 10800.0)
        out = self.plan([["Mark", "Qty", "Unit Wt (kg)", "W (mm)", "H (mm)"], ["P1", 1, 450, 1500, 4200]])
        self.assertIn("The third size of the panel was not found; the list gives 'W (mm)' and 'H (mm)'", out["detail"])
        out = self.plan([HEAD])
        self.assertEqual(out["detail"], "The list has a header but no rows with panels under it.")

    # ------------------------------------------------------------------ C1, C2, M14: Chinese headers
    def test_c1_width_height_thickness(self):
        out = self.plan([CHINESE, *chinese()])
        self.assertPlans(out, 12, 3168.0)
        self.assertIn("'高(mm)' is taken as the length and '厚(mm)' as the thickness", self.said("height_used_as_length")["text"])
        for mark in ("板块编号", "构件编号", "板号", "单元编号"):
            self.assertEqual(build_column_map([mark]), {mark: "id"}, mark)
        # with a length column nothing is moved; 件号 alone names the piece
        self.assertEqual(build_column_map(["长", "宽", "高", "厚"]), {"长": "length_mm", "宽": "width_mm", "高": "height_mm"})
        out = self.plan([["件号", "数量", "单重(kg)", "长(mm)", "宽(mm)", "厚度(mm)"], ["DY-1", 6, 450, 4200, 1500, 250]])
        self.assertPlans(out, 6, 2700.0)
        self.assertNotIn("height_used_as_length", self.codes())
        self.assertEqual(self.reading["name_from"], "件号")
        # numbers of other things, levels and the glass are not the panel
        self.assertEqual(build_column_map(["项目编号", "图纸编号", "箱号", "标高(m)", "玻璃厚度(mm)"]), {})

    def test_c2_weight_headers_with_units_and_full_width_brackets(self):
        for header, weight in (("重量（吨）", 0.264), ("单重(吨)", 0.264), ("单重（吨）", 0.264), ("单重(t)", 0.264), ("重量t", 0.264), ("毛重/t", 0.264),
                               ("重量(kg)", 264), ("重量（公斤）", 264), ("单件重量（千克）", 264), ("单重【kg】", 264)):
            with self.subTest(header=header):
                parsed = parse_table_file(self.book([[*CHINESE[:4], header, *CHINESE[5:]], *chinese(weight)]))
                self.assertEqual([m["weight_kg"] for m in parsed["materials"]], [264.0] * 4)
                self.assertEqual(parsed["reading"]["problems"], [])
        self.assertEqual(build_column_map(["总重量（吨）", "单重（kg）"]), {"总重量（吨）": "total_weight_kg", "单重（kg）": "weight_kg"})

    def test_m14_the_lists_of_the_third_user(self):
        for head in (["编号", "名称", "数量", "单重(kg)", "长(mm)", "宽(mm)", "厚(mm)"],
                     ["构件编号", "名称", "数量", "重量(kg)", "长度(mm)", "宽度(mm)", "厚度(mm)"]):
            with self.subTest(head=head):
                self.assertPlans(self.plan([head, *ROWS]), 24, 10800.0)
        # four rows with two mistakes each are four rows to fix
        out = self.plan([HEAD, *([*r[:3], None, None, *r[5:]] for r in ROWS)])
        self.assertEqual([n["sheet_row"] for n in out["needs_human"]], [2, 3, 4, 5])
        self.assertEqual(out["needs_human"][0]["reasons"], ["missing_weight", "missing_dimensions"])

    # ------------------------------------------------------------------ C13, C10, C7
    def test_c13_the_persons_own_mark_or_the_row(self):
        out = self.plan([CHINESE, *chinese()])
        self.assertEqual(sorted({r for c in out["per_container"] for r in c["rows"]}), [f"DY-05-0{i}" for i in range(1, 5)])
        out = self.plan([["名称", *CHINESE[1:]], *([f"单元板块 {i}", *r[1:]] for i, r in enumerate(chinese(), 1))])
        self.assertEqual(sorted({r for c in out["per_container"] for r in c["rows"]}), ["row 2", "row 3", "row 4", "row 5"])
        out = self.plan([["Name", "Qty", "Unit Wt (kg)", "L (mm)", "W (mm)", "H (mm)"], ["Corner panel", 1, None, 4200, 1500, 250]])
        self.assertIn("Row 2 ('Corner panel') has no usable weight", out["needs_human"][0]["ask"])
        # rows that come from no sheet have no row number to give
        rows = parse_table_rows([{"name": "Panel", "quantity": 1, "weight_kg": 450, "length_mm": 4200, "width_mm": 1500, "height_mm": 250}])
        self.assertEqual(rows["materials"][0]["id"], "M001")

    def test_c10_csv_encodings(self):
        text = "\n".join(",".join(map(str, r)) for r in [CHINESE, *chinese()]) + "\n"
        for encoding, code in (("gb18030", "encoding_gb18030"), ("utf-8", None), ("utf-8-sig", None)):
            with self.subTest(encoding=encoding):
                path = self.path(".csv")
                path.write_bytes(text.encode(encoding))
                self.assertPlans(self.plan(path), 12, 3168.0)
                self.assertEqual([c for c in self.codes() if c.startswith("encoding")], [code] if code else [])
        # a Western file is not turned into Chinese characters
        path = self.path(".csv")
        path.write_bytes("Mark,Description,Qty,Unit Wt (kg),W (mm),H (mm),D (mm)\nF1,Façade panel,2,450,1500,4200,250\n".encode("cp1252"))
        self.assertEqual(parse_table_file(path)["materials"][0]["name"], "Façade panel")

    def test_c7_a_changed_column_that_is_not_read(self):
        def digest(rows):
            return parse_table_file(self.book([CHINESE, *rows]))["reading"]["unread_columns_digest"]

        first = digest(chinese())
        self.assertEqual(list(first), ["楼层"])
        self.assertNotEqual(first, digest(chinese(floor="9F")))
        self.assertEqual(first, digest(chinese()[::-1]))             # another order of the rows is no other floor
        self.assertEqual(first, digest(chinese(280)))

    def test_nothing_is_lost_in_columns_without_a_header(self):
        # a second column of the same name took the place of the first one, and a column without a name was not mentioned
        out = self.plan([["Mark", "Qty", "Weight (kg)", "Weight (kg)", "W (mm)", "H (mm)", "D (mm)", None],
                         ["P1", 6, 450, 2700, 1500, 4200, 250, "north"], ["P2", 6, 450, 2700, 1500, 4200, 250, "south"]])
        self.assertPlans(out, 12, 5400.0)
        self.assertEqual(self.reading["unmapped_columns"], ["Weight (kg) (column D)", "column H, no header"])
        # units in a row of their own under the header
        out = self.plan([["Mark", "Qty", "Weight", "W", "H", "D"], [None, None, "t", "mm", "mm", "mm"], ["P1", 6, 0.45, 1500, 4200, 250]])
        self.assertPlans(out, 6, 2700.0)

    def test_every_way_in_asks_the_same_questions(self):
        # the ingest tool and the upload receipt of the workbench looked at weights and sizes only: a workbook with two
        # lists was "ready to plan" there, and the plan then refused it
        from packing_assistant.tools.pack_ship_mcp import ingest_tool
        from packing_assistant.tools.pack_ship_solve import parsed_file, plan_blockers

        path = self.book(("Level 5-8", [HEAD, *ROWS]), ("Level 9-12", [HEAD, *ROWS]))
        asked = [r["reason"] for r in run_plan(file_path=str(path))["needs_human"]]
        self.assertEqual(asked, ["several_lists"])
        self.assertEqual([r["reason"] for r in plan_blockers(parsed_file(parse_table_file(path)))], asked)
        got = ingest_tool(file_path=str(path))
        self.assertEqual((got["ok"], [r["reason"] for r in got["needs_human"]]), (False, asked))
        self.assertTrue(ingest_tool(file_path=str(self.book([HEAD, *ROWS])))["ok"])

    def test_what_the_engine_says_beside_its_count_reaches_the_plan(self):
        # run_plan builds its answer key by key: these three were dropped, so nobody read how the goods are packed
        path = self.book([HEAD, *ROWS])
        crates = run_plan(file_path=str(path))
        self.assertEqual((crates["packaging_model"]["kind"], crates["search"]["reason"]), ("crate", "fits"))
        self.assertLessEqual(crates["estimate_containers"], crates["containers_used"])
        frames = run_plan(file_path=str(path), packing_options={"panel_stillage": {"max_gross_kg": 2500}})
        self.assertEqual((frames["packaging_model"]["kind"], frames["packaging_model"]["units"], frames["containers_used"]), ("stillage", 8, 2))

    def test_a_panel_too_long_is_named_in_chinese_too(self):
        path = self.book([["Panel list"], HEAD, *ROWS[:1], ["TC-05", "Panel", 1, 900, 14500, 1500, 180]])
        (asked,) = run_plan(file_path=str(path))["needs_human"]
        self.assertTrue(asked["ask"].startswith("第 4 行（TC-05）14500×1500×180 mm，40HQ 柜内净空"), asked["ask"])

    def test_a_piece_no_container_takes_is_named_by_its_row(self):
        heavy = [["Panel list"], HEAD, *ROWS[:1], ["P09", "Stone block", 1, 40000, 3000, 2000, 1500]]
        refused = run_plan(file_path=str(self.book(heavy)), lang="en")
        self.assertFalse(refused["ok"])
        self.assertIn("row 4 (P09), 40,000 kg", refused["needs_human"][0]["ask"])


PLAIN = ["Panel Mark", "Qty", "Width (mm)", "Height (mm)", "Depth (mm)", "Unit Wt (kg)"]
PLAIN_ZH = ["编号", "数量", "宽(mm)", "高(mm)", "厚(mm)", "单重(kg)"]
CW = [["CW-01", 4, 1500, 3900, 200, 450], ["CW-02", 6, 1200, 3900, 200, 360], ["CW-03", 2, 1500, 4200, 200, 480]]     # 12 pieces, 4,920 kg
CW_SIZES = {"CW-01": (3900, 1500, 200), "CW-02": (3900, 1200, 200), "CW-03": (4200, 1500, 200)}
LINES = [[*r[:5], r[1] * r[5]] for r in CW]             # the same panels with the weight of the row: 1,800, 2,160 and 960 kg


class SecondRound(unittest.TestCase):
    path, book = FirstUsers.path, FirstUsers.book

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="second-round-")
        cls.dir, cls.n = Path(cls.tmp.name), 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    def csv(self, rows, sep=",", encoding="utf-8") -> Path:
        path, text = self.path(".csv"), io.StringIO()
        csv.writer(text, delimiter=sep, lineterminator="\n").writerows([["" if c is None else c for c in r] for r in rows])
        path.write_bytes(text.getvalue().encode(encoding))
        return path

    def read(self, rows, **more):
        """The list as the program reads it, and the questions that stop a plan (no engine run)."""
        got = load_materials(file_path=str(rows if isinstance(rows, Path) else self.book(rows, **more)))
        self.reading, self.mats = got["reading"], got["materials"]
        self.asks = plan_blockers(got, "40HQ", lang="en")
        self.codes = [a["code"] for a in self.reading["assumptions"]]
        return got

    def assertReads(self, rows, pieces, kg, sizes=None, **more):
        """A plan would be made, with these pieces, this mass and these sizes (length, width, thickness)."""
        self.read(rows, **more)
        self.assertEqual(self.asks, [])
        self.assertEqual(self.reading["problems"], [])
        self.assertEqual((self.reading["pieces"], self.reading["pieces_on_list"]), (pieces, pieces))
        self.assertAlmostEqual(self.reading["total_kg"], kg, delta=0.002 * kg)
        for m in self.mats if sizes else ():
            for have, want in zip((m["length_mm"], m["width_mm"], m["height_mm"]), sizes[m["id"]]):
                self.assertAlmostEqual(have, want, delta=1.5, msg=m["id"])

    def test_one_letter_says_which_size(self):
        # a shop drawing schedule: "Overall W" was no size, and "Size W" was taken for a cell with all three
        row = ["ZB-01", 12, 1500, 4200, 230, 520]
        for w, h, d in (("Overall W (mm)", "Overall H (mm)", "Overall D (mm)"), ("Size W (mm)", "Size H (mm)", "Size D (mm)"), ("Panel W", "Panel H", "Panel T"),
                        ("Unit W (mm)", "Unit H (mm)", "Unit D (mm)"), ("Dim. W, mm", "Dim. H, mm", "Dim. D, mm"), ("W overall mm", "H overall mm", "D overall mm")):
            self.assertReads([["Panel Mark", "No. of Panels", w, h, d, "Panel Wt. (kg)"], row], 12, 12 * 520, {"ZB-01": (4200, 1500, 230)})
        # a W with a unit of mass, or without one beside "unit", is no width
        self.assertReads([["Panel Mark", "Qty", "W (mm)", "H (mm)", "D (mm)", "Unit W (kg)"], row], 12, 12 * 520, {"ZB-01": (4200, 1500, 230)})
        self.read([["Panel Mark", "Qty", "Unit W", "H (mm)", "D (mm)", "Weight (kg)"], row])
        self.assertTrue(self.asks, "'Unit W' may be a weight: a person says so")

    def assertAsks(self, rows, code, *words, **more):
        """No plan; the question has this code and names the columns or rows in English, and is written in Chinese too."""
        self.read(rows, **more)
        self.assertIn(code, [a["reason"] for a in self.asks])
        found = [p for p in self.reading["problems"] if p["code"] == code]
        for word in words:
            self.assertIn(word, " ".join(p["text"] for p in found))
        self.assertTrue(all(any("\u4e00" <= ch <= "\u9fff" for ch in p["text_zh"]) for p in found))

    def said(self, code):
        return next((a["text"] for a in self.reading["assumptions"] if a["code"] == code), "")

    # ------------------------------------------------------------------ 1: the weight of the whole row
    def test_1_weights_of_the_whole_row(self):
        self.assertReads([PLAIN, *CW, ["TOTAL", 12, None, None, None, 4920]], 12, 4920.0, CW_SIZES)
        self.assertEqual(self.codes, [])
        # the column adds up to the total by itself: 22,080 kg was planned with nothing said
        for head, total in (("Weight (kg)", ["TOTAL", 12, None, None, None, 4920]), ("G.W. (kg)", [None, 12, None, None, None, 4920]),
                            ("重量(kg)", ["合计", 12, None, None, None, "4.92 t"]), ("Weight (kg)", ["Total: 12 pcs, 4,920 kg"])):
            with self.subTest(head=head, total=total):
                self.assertAsks([[*PLAIN[:5], head], *LINES, total], "weight_column_unclear", "for one piece or for the whole row", "row 5", "4,920 kg", "22,080 kg")
        self.assertAsks([["Total weight: 4,920 kg"], [*PLAIN[:5], "Weight (kg)"], *LINES], "weight_column_unclear", "row 1")
        out = run_plan(file_path=str(self.book([[*PLAIN[:5], "Weight (kg)"], *LINES, ["TOTAL", 12, None, None, None, 4920]])), lang="en")
        self.assertEqual((out["ok"], out["error"], "containers_used" in out), (False, "weight_column_unclear", False))
        # named as the question says, it is read
        self.assertReads([[*PLAIN[:5], "Total Wt (kg)"], *LINES, ["TOTAL", 12, None, None, None, 4920]], 12, 4920.0)
        # without a total: the panels weigh the same per m2 only when the weights are those of the rows
        self.assertAsks([[*PLAIN[:5], "Weight (kg)"], *LINES], "weight_column_unclear", "rise with the quantity")
        self.assertReads([[*PLAIN[:5], "Weight (kg)"], *CW], 12, 4920.0)
        self.assertIn("'Weight (kg)' is taken as the weight of one piece", self.said("weight_of_one_piece"))

    def test_1_other_totals_and_a_second_weight_column(self):
        # neither sum: shown, not decided
        self.assertReads([PLAIN, *CW, ["TOTAL", 12, None, None, None, 5000]], 12, 4920.0)
        self.assertIn("row 5 says 5,000 kg, but the rows read add up to 4,920 kg", self.said("total_weight_differs"))
        # "Unit Wt" with every column added up: the header and the kg per m2 agree, so this ordinary list is no question
        self.assertReads([PLAIN, *CW, ["TOTAL", 12, None, None, None, 1290]], 12, 4920.0)
        self.assertIn("is the plain sum of the column 'Unit Wt (kg)'", self.said("total_weight_differs"))
        # "Weight" beside "Unit Wt" is the weight of the row, in whichever order
        for heads, order in ((["Unit Wt (kg)", "Weight (kg)"], (5, 6)), (["Weight (kg)", "Unit Wt (kg)"], (6, 5))):
            with self.subTest(heads=heads):
                rows = [[*r, r[1] * r[5]] for r in CW]
                self.assertReads([[*PLAIN[:5], *heads], *[[*r[:5], *(r[k] for k in order)] for r in rows]], 12, 4920.0)
                self.assertIn("'Unit Wt (kg)' is used as the weight of one piece, and 'Weight (kg)' as the weight of the whole row", self.said("weight_column_used"))
        # glass + frame = total: the total of one panel, or of the row?
        self.assertAsks([[*PLAIN[:5], "Glass weight (kg)", "Frame weight (kg)", "Total weight (kg)"], [*CW[0][:5], 300, 150, 450]], "weight_column_unclear",
                        "the weight of one panel or of all panels of the row")

    # ------------------------------------------------------------------ 2: several quantity columns
    def test_2_the_quantity_that_counts(self):
        def with_counts(heads, counts, zh=False):
            base = PLAIN_ZH if zh else PLAIN
            return [[base[0], *heads, *base[2:]], *[[r[0], *c, *r[2:]] for r, c in zip(CW, counts)]]

        self.assertReads(with_counts(["Qty", "Crate Qty", "Crate No."], [(4, 1, 1), (6, 2, 2)]), 10, 3960.0)
        self.assertEqual(self.codes, [])
        for heads, zh in ((["Qty per floor", "No. of floors", "Total qty"], False), (["Nos/floor", "Floors", "Total Nos"], False), (["每层数量", "层数", "总数量"], True)):
            with self.subTest(heads=heads):
                self.assertReads(with_counts(heads, [(4, 10, 40), (6, 10, 60)], zh), 100, 39600.0)       # was 10 pieces, 3,960 kg
                self.assertIn("is used as the number of pieces (100 in all)", self.said("quantity_column_used"))
        for heads, zh in ((["L5 Qty", "L6 Qty", "Total"], False), (["L5", "L6", "Total"], False), (["5层数量", "6层数量", "合计"], True)):
            with self.subTest(heads=heads):
                self.assertReads(with_counts(heads, [(2, 2, 4), (3, 3, 6)], zh), 10, 3960.0)              # was the 5 of the first level
                self.assertIn("it is the sum of", self.said("quantity_column_used"))
        for heads, zh in ((["Order Qty", "This shipment Qty"], False), (["Qty", "Balance Qty"], False), (["订单数量", "本次发货数量"], True)):
            with self.subTest(heads=heads):
                self.assertAsks(with_counts(heads, [(20, 4), (30, 6)], zh), "several_quantity_columns", "(50)", "(10)", "Which one counts the pieces to pack?")
        # the same number in both is still two parts: 5 panels of each hand are 10
        for heads in (["L5 Qty", "L6 Qty"], ["Qty LH", "Qty RH"], ["左数量", "右数量"]):
            with self.subTest(heads=heads):
                self.assertAsks(with_counts(heads, [(2, 2), (3, 3)]), "several_quantity_columns", "count a part of the pieces each", "(10 in all)")
        # the total weights prove which quantity the list means
        rows = with_counts(["Order Qty", "Delivery Qty"], [(20, 4), (30, 6)])
        self.assertReads([[*rows[0], "Total Wt (kg)"], [*rows[1], 1800], [*rows[2], 2160]], 10, 3960.0)
        self.assertIn("with it the total weights fit", self.said("quantity_column_used"))
        self.assertAsks(with_counts(["Qty per floor", "No. of floors"], [(4, 10), (6, 10)]), "quantity_column_unclear", "'Qty per floor' (4, 6) counts only a part")

    def test_2_a_plain_qty_beside_other_counts(self):
        def with_counts(heads, counts, zh=False):
            base = PLAIN_ZH if zh else PLAIN
            return [[base[0], *heads, *base[2:]], *[[r[0], *c, *r[2:]] for r, c in zip(CW, counts)]]

        # what became of the pieces: "Qty" is then the ordered number, and nothing says which one goes now
        for heads, zh in ((["Qty", "Delivered", "Balance"], False), (["数量", "已发", "余量"], True), (["Qty", "Shipped", "To ship"], False)):
            with self.subTest(heads=heads):
                self.assertAsks(with_counts(heads, [(20, 16, 4), (30, 24, 6)], zh), "several_quantity_columns", "(50)", "(40) and", "(10)", "'Qty' and delete the others.")
        self.assertAsks(with_counts(["Qty", "Qty rev B"], [(4, 4), (6, 7)]), "several_quantity_columns", "Qty (10) and 'Qty rev B' (11)")
        # 4 pieces and 10 floors are 4 or 40
        for heads, zh in ((["Qty", "No. of floors"], False), (["数量", "层数"], True), (["Qty", "Repeat"], False)):
            with self.subTest(heads=heads):
                self.assertAsks(with_counts(heads, [(4, 10), (6, 10)], zh), "quantity_column_unclear", "(10 in all) already multiplied by", "'Total qty'")
        self.assertReads(with_counts(["Total qty", "No. of floors"], [(4, 10), (6, 10)]), 10, 3960.0)
        self.assertReads(with_counts(["Qty", "Floors"], [(40, 10), (60, 10)]), 100, 39600.0)
        self.assertIn("(100 in all; not multiplied by Floors)", self.said("quantity_column_used"))
        # neighbours that are no second count: a floor, a batch number, the crate it goes in, the sum of the batches, nothing delivered yet
        for heads, counts in ((["Qty", "Floor"], [(4, 10), (6, 11)]), (["Qty", "Batch"], [(4, 1), (6, 2)]), (["Qty", "Crate No."], [(4, 1), (6, 2)]), (["Qty", "Delivered"], [(4, 0), (6, 0)]),
                              (["Batch 1 Qty", "Batch 2 Qty", "Qty"], [(2, 2, 4), (3, 3, 6)])):
            with self.subTest(heads=heads):
                self.assertReads(with_counts(heads, counts), 10, 3960.0)

    # ------------------------------------------------------------------ 3: the glass, the opening, the crate
    def test_3_the_size_of_the_glass_is_not_the_panels(self):
        size = {"CW-01": (3900, 1500, 200)}
        for head, row in ((["Glass width (mm)", "Glass height (mm)", "Panel width (mm)", "Panel height (mm)", "Panel depth (mm)", "Glass weight (kg)", "Panel weight (kg)"],
                           [1200, 2500, 1500, 3900, 200, 300, 450]),
                          (["玻璃宽(mm)", "玻璃高(mm)", "板块宽(mm)", "板块高(mm)", "板块厚(mm)", "玻璃重量(kg)", "板块重量(kg)"], [1200, 2500, 1500, 3900, 200, 300, 450]),
                          (["Opening W (mm)", "Opening H (mm)", "W (mm)", "H (mm)", "D (mm)", "Unit Wt (kg)"], [1550, 3950, 1500, 3900, 200, 450]),
                          (["DLO Width (mm)", "DLO Height (mm)", "Width (mm)", "Height (mm)", "Depth (mm)", "Unit Wt (kg)"], [1300, 2600, 1500, 3900, 200, 450]),
                          (["净宽(mm)", "净高(mm)", "宽(mm)", "高(mm)", "厚(mm)", "单重(kg)"], [1480, 3880, 1500, 3900, 200, 450]),
                          (["Crate size (mm)", "Panel size (mm)", "Unit Wt (kg)"], ["4400 x 1200 x 2000", "3900 x 1500 x 200", 450])):
            with self.subTest(head=head):
                self.assertReads([["Panel Mark", "Qty", *head], ["CW-01", 4, *row]], 4, 1800.0, size)
        # a group in the row above says it for the columns under it
        self.assertReads([["Panel Mark", "Qty", "Glass size (mm)", None, "Panel size (mm)", None, None, "Weight (kg)", None],
                          [None, None, "W", "H", "W", "H", "D", "Glass", "Panel"], ["CW-01", 4, 1200, 2500, 1500, 3900, 200, 300, 450]], 4, 1800.0, size,
                         merge=["A1:A2", "B1:B2", "C1:D1", "E1:G1", "H1:I1"])
        # the glass alone, and two widths: a person says it
        self.assertAsks([["Panel Mark", "Qty", "Width (mm)", "Height (mm)", "Depth (mm)", "Glass weight (kg)"], [*CW[0][:5], 300]], "missing_weight",)
        self.assertIn("'Glass weight (kg)' is the weight of a part or of the packaging, not of the panel", self.reading["problems"][0]["text"])
        self.assertAsks([["Panel Mark", "Qty", "Width 1 (mm)", "Width 2 (mm)", "Height (mm)", "Depth (mm)", "Unit Wt (kg)"], ["CW-01", 4, 900, 600, 3900, 200, 450]],
                        "several_size_columns", "'Width 1 (mm)' and 'Width 2 (mm)'")
        for head in ("Glass size (mm)", "Opening size (mm)", "Crate size (mm)", "玻璃尺寸(mm)", "洞口尺寸(mm)"):
            with self.subTest(head=head):
                self.assertAsks([["Panel Mark", "Qty", head, "Unit Wt (kg)"], ["CW-01", 4, "1200 x 2500 x 30", 450]], "missing_dimensions")
                self.assertIn("is the size of a part, an opening or the packaging, not of the whole panel", self.reading["problems"][0]["text"])
        # in a list of cartons the carton is the piece, and its number counts
        for head, row in ((["品名", "数量", "外箱尺寸(cm)", "毛重(kg)"], ["支架", 10, "60×40×30", 25]), (["品名", "数量", "箱数", "外箱尺寸(cm)", "毛重(kg)"], ["支架", 500, 10, "60×40×30", 25]),
                          (["Description", "Qty (pcs)", "Cartons", "Carton size (cm)", "G.W. per carton (kg)"], ["Bracket", 500, 10, "60 x 40 x 30", 25])):
            with self.subTest(head=head):
                self.assertReads([head, row], 10, 250.0)                # was 500 cartons where the pieces stood first
                self.assertIn("one package is taken as one piece", self.said("packages_are_pieces"))
        # the noun before the measure counts: these are sizes of the panel
        self.assertReads([["Panel Mark", "Qty", "Glass panel width (mm)", "Overall height (mm)", "Unit depth (mm)", "Unit Wt (kg)"], CW[0]], 4, 1800.0, size)

    # ------------------------------------------------------------------ 4: units as whole words
    def test_4_units_without_brackets(self):
        for head in ("Unit Wt lbs", "Weight, lb", "Weight in lbs", "Unit Weight LB", "Weight (lb/pc)", "Weight (lbs/panel)", "Weight (lb each)", "Weight (US lb)", "单重 磅"):
            with self.subTest(head=head):
                self.assertReads([[*PLAIN[:5], head], [*CW[0][:5], 992], [*CW[1][:5], 794]], 10, 3960.8)         # was 8,732 kg
                self.assertNotIn("unit_assumed", self.codes)                                                   # "names no unit" was not true
        for head in ("Weight tonnes", "Weight t", "Weight (t/pc)", "Weight (metric tons)", "重量/吨"):
            with self.subTest(head=head):
                self.assertReads([[*PLAIN[:5], head], [*CW[0][:5], 0.45]], 4, 1800.0)
        for heads, cells in ((["Width inches", "Height in", "Depth in."], [59.06, 153.54, 7.87]), (["Width in cm", "Height in cm", "Depth in cm"], [150, 390, 20]),
                             (["宽(厘米)", "高(厘米)", "厚(厘米)"], [150, 390, 20]), (["W, m", "H, m", "D, m"], [1.5, 3.9, 0.2])):
            with self.subTest(heads=heads):
                self.assertReads([["Panel Mark", "Qty", *heads, "Unit Wt (kg)"], ["CW-01", 4, *cells, 450]], 4, 1800.0, {"CW-01": (3900, 1500, 200)})
        self.assertReads([[*PLAIN[:5], "Unit Wt"], *CW], 12, 4920.0)
        self.assertIn("'Unit Wt' names no unit: read as kg", self.said("unit_assumed"))
        # units in some of the cells: a bare 794 below "992 lb" may be either, a bare 0.36 below "0.45 t" only tonnes
        for rows in ([[*PLAIN[:5], "Unit Wt"], [*CW[0][:5], "992 lb"], [*CW[1][:5], 794]], [[*PLAIN[:5], "Unit Wt", "Unit"], [*CW[0][:5], 992, "lb"], [*CW[1][:5], 794, None], [*CW[2][:5], 1058, "lb"],
                                                                                          ["P4", 1, *CW[0][2:5], 992, "lb"], ["P5", 1, *CW[0][2:5], 992, "lb"]]):
            with self.subTest(head=rows[0]):
                self.assertAsks(rows, "missing_weight")
                self.assertEqual([p["code"] for p in self.reading["problems"]], ["weight_unit"])
                self.assertIn("Row 3 (CW-02): the weight 794 names no unit, and other weights of the column do ('992 lb'). Write the unit", self.reading["problems"][0]["text"])
        self.assertReads([[*PLAIN[:5], "Unit Wt"], [*CW[0][:5], "0.45 t"], [*CW[1][:5], 0.36]], 10, 3960.0)
        self.assertIn("the weight 0.36 names no unit and is read like '0.45 t'", self.said("unit_of_other_cells"))
        self.assertReads([[*PLAIN[:5], "Unit Wt"], [*CW[0][:5], "992 lb"], [*CW[1][:5], "794 lb"], ["TOTAL", 10, None, None, None, 8732]], 10, 3960.8)
        self.assertEqual(self.codes, ["cell_unit_converted"])           # not "names no unit: read as kg", which was not true

    # ------------------------------------------------------------------ 5: the row of units, in CSV as well
    def test_5_the_row_of_units(self):
        head, units = ["Panel Mark", "Qty", "Width", "Height", "Depth", "Unit Wt"], [None, "pcs", "cm", "cm", "cm", "t"]
        rows, sizes = [["CW-01", 4, 150, 390, 20, 0.45], ["CW-02", 6, 120, 390, 20, 0.36]], {k: CW_SIZES[k] for k in ("CW-01", "CW-02")}
        for path in (self.csv([head, units, *rows]), self.book([head, units, *rows]), self.csv([["Panel list"], head, ["Unit", "(pcs)", "(cm)", "(cm)", "(cm)", "(t)"], *rows]),
                     self.csv([["编号", "数量", "宽", "高", "厚", "单重"], [None, "块", "厘米", "厘米", "厘米", "吨"], *rows], encoding="gb18030"),
                     self.csv([head, [None, None, "mm", "mm", "mm", "lb"], [*CW[0][:5], 992], [*CW[1][:5], 794]])):
            with self.subTest(path=path.name):
                self.assertReads(path, 10, 3960.4, sizes)               # the CSV gave 3.96 kg in 1 crate
        # one unit alone, in any bracket, and one unit for the three sizes
        for unit, weight in (("[lb]", 992), ("磅", 992), ("(t)", 0.45)):
            for save in (self.book, self.csv):
                with self.subTest(unit=unit, save=save.__name__):
                    self.assertReads(save([[*PLAIN[:5], "Unit Wt"], [None, None, None, None, None, unit], [*CW[0][:5], weight]]), 4, 1800.0)
        self.assertReads([[*head[:5], "Unit Wt (kg)"], [None, None, "cm"], ["CW-01", 4, 150, 390, 20, 450]], 4, 1800.0, sizes, merge=["C2:E2"])
        self.assertAsks([PLAIN, [None, None, None, None, None, "lb"], [*CW[0][:5], 992]], "row_of_units", "for example 'Unit Wt (lb)'")
        # under a header of two rows, merged or not, in both kinds of file
        two = [["Panel Mark", "Qty", "Dimensions", None, None, "Unit Wt"], [None, None, "W", "H", "D", None], units, *rows]
        self.assertReads(two, 10, 3960.0, sizes, merge=["C1:E1", "A1:A2", "B1:B2", "F1:F2"])
        self.assertReads(self.csv(two), 10, 3960.0, sizes)
        # units further down cannot be used any more: a question, not a list in the wrong unit
        self.assertAsks([head, ["LEVEL 5"], units, *rows], "row_of_units", "Row 3 gives units")
        # no unit anywhere, and panels the size of a tile
        self.assertAsks([head, *rows], "size_unit_unclear", "390 x 150 x 20 mm")
        self.assertReads(self.csv([PLAIN, *CW]), 12, 4920.0, CW_SIZES)
        self.assertEqual((self.codes, self.reading["header_rows"]), ([], [1]))
        # the unit in a column beside the figures
        self.assertReads([[*PLAIN[:5], "Unit Wt", "Unit"], [*CW[0][:5], 0.45, "t"], [*CW[1][:5], 0.36, "t"], ["TOTAL", 10, None, None, None, 3.96, "t"]], 10, 3960.0, sizes)
        self.assertIn("'0.45 t' = 450 kg", self.said("cell_unit_converted"))
        self.assertReads([["编号", "数量", "宽", "高", "厚", "单位", "单重(kg)"], ["CW-01", 4, 150, 390, 20, "cm", 450], ["CW-02", 6, 120, 390, 20, "cm", 360]], 10, 3960.0, sizes)
        self.assertReads([["Mark", "Qty", "Size", "UOM", "Unit Wt (kg)"], ["CW-01", 4, "150 x 390 x 20", "cm", 450], ["CW-02", 6, "120 x 390 x 20", "cm", 360]], 10, 3960.0, sizes)
        self.assertEqual(self.reading["unmapped_columns"], [])

    # ------------------------------------------------------------------ 6, A, F: headers of the quantity
    def test_6_the_quantity_in_ordinary_words(self):
        for head in ("Quantity (pcs)", "Quantity (nos)", "Quantity (No.)", "Total Quantity", "Order Quantity", "Total Nos", "Nos Reqd", "Total pcs", "EA", "Sets", "Pieces",
                     "Panel Count", "Total panels", "Q'ty (nos)", "Q'ty (pcs)", "Q\u2019ty", "Q\u2019TY (PCS)", "片数", "块", "数量(块)", "总块数"):
            with self.subTest(head=head):
                self.assertReads([["Panel Mark", head, *PLAIN[2:]], *CW, ["TOTAL", 12]], 12, 4920.0)          # was 3 pieces
                self.assertEqual(self.codes, [])
        self.assertReads([["Panel Mark", "Pieces", *PLAIN[2:]], *[[r[0], f"{r[1]} pcs", *r[2:]] for r in CW]], 12, 4920.0)
        # words that may head something else are read when the cells are numbers, and that is said
        self.assertReads([["Panel Mark", "Panels", *PLAIN[2:]], *CW], 12, 4920.0)
        self.assertIn("Panels is used as the number of pieces (12 in all)", self.said("quantity_column_used"))
        self.assertReads([["Panel Mark", "Units", "Qty", *PLAIN[2:]], *[[r[0], "EA", *r[1:]] for r in CW]], 12, 4920.0)
        # a word the program does not know: asked, not one piece per row
        for head in ("Stk", "Menge", None):
            with self.subTest(head=head):
                self.assertAsks([["Panel Mark", head, *PLAIN[2:]], *CW], "quantity_column_unclear", "(4, 6, 2) the number of pieces?", "rename the column to 'Qty'")
        for head in ("Quantity (m2)", "数量(㎡)"):
            with self.subTest(head=head):
                self.assertAsks([["Panel Mark", head, *PLAIN[2:]], ["CW-01", 23.4, *CW[0][2:]], ["CW-02", 28.08, *CW[1][2:]]], "quantity_column_unclear", "is not a number of pieces")
        # the total of the list, or the marks, say that there are more
        bare = [["Panel Mark", "Finish", *PLAIN[2:]], *[[r[0], "PVDF", *r[2:]] for r in CW]]
        for total in (["TOTAL", 12], ["Total: 12 panels"]):
            with self.subTest(total=total):
                self.assertAsks([*bare, total], "quantity_column_unclear", "says 12 pieces and it has 3 rows")
        self.assertAsks([[PLAIN[0], *PLAIN[2:]], *[[f"{r[0]} ({r[1]} pcs)", *r[2:]] for r in CW]], "quantity_column_unclear", "names a number of pieces in its text")
        # floors, colours, crate numbers and line numbers are no pieces: one per row, and said
        for head in ("Package", "Rack", "Gridline", "Truck", "箱号"):
            with self.subTest(head=head):
                self.assertReads([["Panel Mark", head, *PLAIN[2:]], *[[r[0], n, *r[2:]] for n, r in zip((3, 3, 2), CW)]], 3, 1290.0)
                self.assertEqual(self.codes, ["quantity_column_missing"])
        self.assertReads([["No.", "Panel Mark", "Floor", "RAL", *PLAIN[2:]], *[[n, r[0], 5, 7016, *r[2:]] for n, r in enumerate(CW, 1)]], 3, 1290.0)
        self.assertEqual(self.codes, ["quantity_column_missing"])

    # ------------------------------------------------------------------ 7, 8, 9: more than one table
    def test_7_a_second_table_with_other_columns(self):
        other = ["Panel Mark", "Width (mm)", "Height (mm)", "Depth (mm)", "Qty", "Unit Wt (kg)"]
        for path in (self.book([PLAIN, *CW[:2], [], other, ["CW-03", 1500, 4200, 200, 2, 480]]), self.csv([PLAIN, *CW[:2], [], other, ["CW-03", 1500, 4200, 200, 2, 480]]),
                     self.book([PLAIN_ZH, *CW[:2], [], [PLAIN_ZH[0], *PLAIN_ZH[2:], PLAIN_ZH[1]], ["CW-03", 1500, 4200, 200, 480, 2]])):
            with self.subTest(path=path.name):
                self.assertReads(path, 12, 4920.0, CW_SIZES)            # was 1,510 pieces in 300 containers
                self.assertIn("Row 5 is a header again", self.said("second_table_read"))
        self.assertEqual(self.reading["header_rows"], [1, 5])
        # another unit, or a summary: one question that names the row
        for head in (["Panel Mark", "Qty", "Width (cm)", "Height (cm)", "Depth (cm)", "Unit Wt (kg)"], ["Type", "Qty", "Weight (kg)"]):
            with self.subTest(head=head):
                self.assertAsks([PLAIN, *CW[:2], [], head, ["CW", 2, 150, 420, 20, 480]], "second_table", "Row 5 is a header again, with other columns than row 1")
                self.assertEqual(self.reading["pieces"], 10)            # the rows under it are not read with the columns of the first table
        # the same header on the next page is no second table
        self.assertReads([PLAIN, *CW[:2], PLAIN, CW[2]], 12, 4920.0, CW_SIZES)
        self.assertEqual((self.codes, self.reading["rows_not_used"][0]["why"]), ([], "the header again"))

    def test_8_two_lists_side_by_side(self):
        for path in (self.book([[*PLAIN, None, *PLAIN], [*CW[0], None, *CW[1]], [*CW[2]]]), self.csv([[*PLAIN, None, *PLAIN], [*CW[0], None, *CW[1]], [*CW[2]]]),
                     self.book([[*PLAIN_ZH, *PLAIN_ZH], [*CW[0], *CW[1]], [*CW[2]]])):
            with self.subTest(path=path.name):
                self.assertReads(path, 12, 4920.0, CW_SIZES)            # the right half was dropped, or the left one
                self.assertRegex(self.said("lists_side_by_side"), r"columns A to F \(6 pieces\) and columns [GH] to [LM] \(6 pieces\)")
        self.assertReads([[*PLAIN, None, *PLAIN], [*CW[0], None, *CW[1]], ["TOTAL", 4, None, None, None, None, None, "TOTAL", 6]], 10, 3960.0)
        self.assertNotIn("total_row_differs", self.codes)
        self.assertAsks([[*PLAIN, None, "Panel Mark", "Qty", "Width (cm)", "Height (cm)", "Depth (cm)", "Unit Wt (kg)"], [*CW[0], None, "CW-02", 6, 120, 390, 20, 360]],
                        "lists_side_by_side", "columns H to M differ from the first list")
        # columns of the glass beside the panel are no second list
        self.assertReads([[*PLAIN, "Glass Mark", "Glass width (mm)", "Glass height (mm)"], [*CW[0], "G-1", 1400, 1900]], 4, 1800.0)
        self.assertEqual(self.codes, [])

    def test_9_the_same_header_twice_in_a_csv(self):
        for path in (self.csv([[*PLAIN, "Crate", "Qty"], [*CW[0], "C1", 1], [*CW[1], "C2", 2]]), self.book([[*PLAIN, "Crate", "Qty"], [*CW[0], "C1", 1], [*CW[1], "C2", 2]])):
            with self.subTest(path=path.name):
                self.assertReads(path, 10, 3960.0)                      # the CSV took the last one: 3 pieces
                self.assertEqual(self.reading["unmapped_columns"], ["Crate", "Qty (column H)"])
                self.assertIn("column B is used, column H is not", self.said("header_twice"))
        self.assertReads(self.csv([[*PLAIN, "Width (mm)", "Height (mm)"], [*CW[0], 1200, 2500]]), 4, 1800.0, {"CW-01": (3900, 1500, 200)})
        # the smaller pair first may be the glass
        self.assertAsks([["Panel Mark", "Qty", "Width (mm)", "Height (mm)", "Width (mm)", "Height (mm)", "Depth (mm)", "Unit Wt (kg)"], ["CW-01", 4, 1200, 2500, 1500, 3900, 200, 450]],
                        "several_size_columns", "the width of the whole panel")
        # "Weight (kg)" twice: the weight of the row first, then of one piece
        self.assertReads([[*PLAIN[:5], "Weight (kg)", "Weight (kg)"], *[[*r[:5], r[1] * r[5], r[5]] for r in CW]], 12, 4920.0)
        # spaces after the commas of a CSV file belong to no header, and a column without one is named
        self.assertReads(self.csv([[f" {h}" for h in PLAIN] + [""], [*CW[0], "north"]]), 4, 1800.0)
        self.assertEqual(self.reading["unmapped_columns"], ["column G, no header"])

    # ------------------------------------------------------------------ 10: hidden rows and columns
    def test_10_hidden_rows_are_counted_and_said(self):
        def hidden(rows=(), columns=()):
            wb = openpyxl.load_workbook(self.book([PLAIN, *CW]))
            for n in rows:
                wb.active.row_dimensions[n].hidden = True
            for c in columns:
                wb.active.column_dimensions[c].hidden = True
            path = self.path(".xlsx")
            wb.save(path)
            return path

        self.assertReads(hidden(rows=[3]), 12, 4920.0)
        self.assertEqual(self.said("hidden_rows_counted"), "Row 3 is hidden in the sheet and is counted, 6 pieces.")
        self.assertReads(hidden(rows=[2, 4], columns=["B"]), 12, 4920.0)
        self.assertEqual(self.said("hidden_rows_counted"), "Rows 2, 4 are hidden in the sheet and are counted, 6 pieces.")
        self.assertIn("Qty is hidden in the sheet and was read", self.said("hidden_columns_read"))
        self.assertIn("Row 3 is hidden", reading_sentence(self.read(hidden(rows=[3]))["reading"]))
        self.assertReads(hidden(), 12, 4920.0)
        self.assertEqual(self.codes, [])

    # ------------------------------------------------------------------ 11: line numbers
    def test_11_a_line_number_is_no_name(self):
        def items(cells, names=("Unitised panel", "Bracket crate"), head="Item"):
            return [[head, "Description", "Qty", "Length (mm)", "Width (mm)", "Height (mm)", "Unit Wt (kg)"],
                    [cells[0], names[0], 4, 3900, 1500, 200, 450], [cells[1], names[1], 2, 1200, 800, 350, 600]]

        for cells, head in (((1, 2), "Item"), (("1.1", "1.2"), "Item"), ((1, 2), "No."), (("CW-01", "BR-01"), "Item")):
            with self.subTest(cells=cells, head=head):
                self.assertReads(items(cells, head=head), 6, 3000.0)
                self.assertEqual([m["name"] for m in self.mats], ["Unitised panel", "Bracket crate"])           # was "1" and "2"
        self.assertEqual([m["id"] for m in self.mats], ["CW-01", "BR-01"])
        # beside the mark the line number says nothing; words under "Item" stay the name, as before
        self.assertReads([["Item", *PLAIN], *[[n, *r] for n, r in enumerate(CW, 1)]], 12, 4920.0)
        self.assertEqual(([m["name"] for m in self.mats], self.reading["name_from"]), (["CW-01", "CW-02", "CW-03"], "Panel Mark"))
        self.read(items(("Unitised panel", "Corner panel"), names=("level 5, east side", "level 6")))
        self.assertEqual([m["name"] for m in self.mats], ["Unitised panel", "Corner panel"])

    # ------------------------------------------------------------------ 15: two pairs are four panels
    def test_15_a_quantity_in_pairs_or_crates(self):
        for cell in ("2 pairs", "3 crates", "3 doz", "2箱", "4对", "4 m2"):
            with self.subTest(cell=cell):
                self.assertAsks([PLAIN, ["CW-01", cell, *CW[0][2:]]], "invalid_quantity", "how many panels are")
        for cell in ("4 pcs", "4 panels", "4 nos.", "4 set(s)", "4块", "4樘", "4 EA"):
            with self.subTest(cell=cell):
                self.assertReads([PLAIN, ["CW-01", cell, *CW[0][2:]]], 4, 1800.0)
        # the same word in a column of its own: 24 m2 were 24 panels, and 2 pairs 2
        for head, words in ((["Panel Mark", "Qty", "Unit", *PLAIN[2:]], ("pair", "m2", "crate", "kg")), (["板块编号", "数量", "单位", *PLAIN_ZH[2:]], ("对", "㎡", "箱")),
                            (["Panel Mark", "UOM", "Qty", *PLAIN[2:]], ("pairs",))):
            for word in words:
                with self.subTest(head=head[:3], word=word):
                    two = [2, word] if head[1] in ("Qty", "数量") else [word, 2]
                    self.assertAsks([head, ["CW-01", *two, *CW[0][2:]], ["CW-02", *two, *CW[1][2:]]], "quantity_column_unclear", "are not numbers of panels", "as their unit")
        self.assertAsks([["Panel Mark", "Qty", "Unit", *PLAIN[2:]], ["CW-01", 4, "nos", *CW[0][2:]], ["CW-02", 3, "pair", *CW[1][2:]]], "invalid_quantity", "Row 3 (CW-02)", "'3 pair'")
        for unit, word in (("Unit", "nos"), ("UOM", "EA"), ("单位", "块"), ("计量单位", "樘")):
            with self.subTest(unit=unit, word=word):
                self.assertReads([["Mark", "Qty", unit, *PLAIN[2:]], *[[r[0], r[1], word, *r[2:]] for r in CW[:2]], [None, 10, word], ["CW-03", 2, word, *CW[2][2:]], ["TOTAL", 12, word]], 12, 4920.0)
                self.assertEqual(self.codes, [])
        # where the list counts cartons, a carton is the piece, as before
        self.assertReads([["品名", "箱数", "外箱尺寸(cm)", "毛重(kg)"], ["支架", "10箱", "60×40×30", 25]], 10, 250.0)

    # ------------------------------------------------------------------ 16: a title is no header
    def test_16_a_title_with_the_word_size(self):
        for title in (["Panel schedule (all dimensions in mm)"], ["Panel size and weight list"], ["Curtain wall panel schedule, sizes in mm"], ["单元板块尺寸表"],
                      ["幕墙板块尺寸重量清单"], ["Panel schedule - all weights in lb, sizes in mm"], ["Panel schedule", "sizes in mm", "weights in kg"]):
            for path in (self.book([title, PLAIN, *CW]), self.csv([title, PLAIN, *CW])):
                with self.subTest(title=title, path=path.name):
                    self.assertReads(path, 12, 4920.0, CW_SIZES)
                    self.assertEqual(self.reading["header_row"], 2)
        for title in (["Goods: unitised panels", None, "Total Qty: 12"], ["货物名称：幕墙板块", None, "总数量：12"]):
            with self.subTest(title=title):
                self.assertReads([title, PLAIN, *CW], 12, 4920.0)
                self.assertEqual(self.codes, [])                        # the total of the title is the sum of the rows
        self.assertReads([["Project", "Total Qty", "Total Weight (kg)"], ["Tower X", 12, 4920], [], PLAIN, *CW], 12, 4920.0)
        self.assertReads([*[[f"{n}. All panels to be transported upright"] for n in range(1, 20)], PLAIN, *CW], 12, 4920.0, CW_SIZES)
        for path in (self.book([["Panel", "Qty", "Width", "Height", "Depth", "Unit"], ["Mark", "(nos)", "(cm)", "(cm)", "(cm)", "Wt (t)"], ["CW-01", 4, 150, 390, 20, 0.45]]),
                     self.csv([["Panel", "Qty", "Width", "Height", "Depth", "Unit"], ["Mark", "(nos)", "(cm)", "(cm)", "(cm)", "Wt (t)"], ["CW-01", 4, 150, 390, 20, 0.45]])):
            with self.subTest(path=path.name):
                self.assertReads(path, 4, 1800.0, {"CW-01": (3900, 1500, 200)})
        # the unit that only the title gives is used, and said
        head, row = ["Panel Mark", "Qty", "Width", "Height", "Depth", "Unit Wt"], ["CW-01", 4, 150, 390, 20, 992]
        self.assertReads([["All dimensions in cm, weights in lb"], head, row], 4, 1799.9, {"CW-01": (3900, 1500, 200)})
        self.assertIn("Row 1 says 'weights in lb': 'Unit Wt' names no unit and is read as lb", " ".join(a["text"] for a in self.reading["assumptions"]))
        # a header of row 1 stays the header
        self.assertReads([["Mark", "Size (mm)", "Qty", "Unit Wt (kg)"], ["CW-01", "3900 x 1500 x 200", 4, 450]], 4, 1800.0)
        self.assertEqual(self.reading["header_row"], 1)

    # ------------------------------------------------------------------ 17: width x height and a thickness
    def test_17_two_sizes_in_one_cell(self):
        size = {"CW-01": (3900, 1500, 200)}
        for head, cells in ((["Panel size (W x H) mm", "Thickness (mm)"], ["1500 x 3900", 200]), (["WxH(mm)", "厚(mm)"], ["1500x3900", 200]), (["宽x高(mm)", "厚(mm)"], ["1500x3900", 200]),
                            (["宽×高", "厚度"], ["1500×3900", 200]), (["Panel size (mm)", "Thk (mm)"], ["1500 x 3900", 200]), (["Size (H x W) mm", "Depth (mm)"], ["3900 x 1500", 200]),
                            (["W x H (mm)", "Thk (mm)"], ["1500 x 3900", 200])):
            with self.subTest(head=head):
                self.assertReads([["Panel Mark", "Qty", *head, "Unit Wt (kg)"], ["CW-01", 4, *cells, 450]], 4, 1800.0, size)
        for cell in ("W1500 x H3900 x D200", "3900H x 1500W x 200D", "1500(W) x 3900(H) x 200(D)", "宽1500×高3900×厚200"):
            with self.subTest(cell=cell):
                self.assertReads([["Panel Mark", "Qty", "Size (mm)", "Unit Wt (kg)"], ["CW-01", 4, cell, 450]], 4, 1800.0, size)
                self.assertIn("is read as 1500 wide, 3900 high, 200 thick", self.said("size_order"))
        self.assertAsks([["Panel Mark", "Qty", "Panel size (mm)", "Unit Wt (kg)"], ["CW-01", 4, "1500 x 3900", 450]], "missing_dimensions")
        self.assertIn("The third size of the panel was not found", self.reading["problems"][0]["text"])
        # a section and a length: a mullion keeps its length
        self.assertReads([["Mark", "Qty", "Size (mm)", "Length (mm)", "Unit Wt (kg)"], ["M-1", 60, "200 x 80", 6200, 57]], 60, 3420.0, {"M-1": (6200, 200, 80)})

    # ------------------------------------------------------------------ 18: rounded totals
    def test_18_a_rounded_total_is_no_contradiction(self):
        head = [*PLAIN, "Total Wt (kg)"]
        self.assertReads([head, ["CW-01", 12, *CW[0][2:5], 308.3, 3700], ["CW-02", 3, *CW[1][2:5], 333.33, 1000]], 15, 4700.0)
        self.assertIn("Row 2 (CW-01): 12 x 308.3 kg = 3,699.6 kg, and the total weight is 3,700 kg", self.said("weights_rounded"))
        self.assertIn("the total weight is used", self.said("weights_rounded"))
        self.assertReads([[*PLAIN[:5], "Unit Wt (lb)", "Total Wt (lb)"], ["CW-01", 12, *CW[0][2:5], 908.9, 10906.5]], 12, 4947.1)
        self.assertTrue(run_plan(file_path=str(self.book([head, ["CW-01", 12, *CW[0][2:5], 308.3, 3700]])))["conservation"]["ok"])
        # what the decimals do not explain stays a question: one piece more, or a wrong unit weight
        for cells in ((12, 308.3, 3900), (200, 450, 90450), (100, "450.00", "45030.00")):
            with self.subTest(cells=cells):
                self.assertAsks([head, ["CW-01", cells[0], *CW[0][2:5], *cells[1:]]], "source_weight_mismatch", "Correct the one that is wrong")
        self.assertReads([head, ["CW-01", 4, *CW[0][2:], 1800]], 4, 1800.0)
        self.assertEqual(self.codes, [])
        # the same for rows that come from no file
        row = {"id": "A", "name": "Panel", "quantity": 12, "weight_kg": 308.3}
        self.assertEqual([len(rows_needing_human([{**row, "total_weight_kg": kg}])) for kg in (3699.6, 3700, 3705)], [0, 0, 1])

    # ------------------------------------------------------------------ 19: sums without a label
    def test_19_the_sum_of_each_floor(self):
        for name, rows, sums in (
                ("no label", [*CW[:2], [None, 10], CW[2], [None, 2], [None, 12]], [4, 6, 7]), ("with weights", [*CW[:2], [None, 10, None, None, None, 3960], CW[2], [None, 2]], [4, 6]),
                ("the floor as label", [*CW[:2], ["L5", 10], CW[2], ["L6", 2]], [4, 6]), ("5层", [*CW[:2], ["5层", 10], CW[2], ["6层", 2], ["合计", 12]], [4, 6, 7]),
                ("the floor above its panels", [["L5", 10], *CW[:2], ["L6", 2], CW[2]], [2, 5]), ("weights only", [*CW[:2], [None, None, None, None, None, 3960], CW[2]], [4]),
                ("floors and a tower", [CW[0], ["L5", 4], CW[1], ["L6", 6], ["Tower A", 10], CW[2], ["Tower B", 2]], [3, 5, 6, 8])):
            with self.subTest(name=name):
                self.assertReads([PLAIN, *rows], 12, 4920.0)
                self.assertEqual([r["row"] for r in self.reading["skipped_summary_rows"]], sums)
        # a number that is no sum, a remark beside it, and marks that look like floors
        self.assertAsks([PLAIN, *CW[:2], [None, 9], CW[2]], "missing_mark", "Row 4 has figures but no panel mark")
        self.assertAsks([[*PLAIN, "Remarks"], [*CW[0], None], [None, 4, None, None, None, None, "spare"]], "missing_mark", "Row 3")
        self.assertReads([PLAIN, ["L1", *CW[0][1:]], ["L2", *CW[0][1:]]], 8, 3600.0)

    # ------------------------------------------------------------------ 20: spellings of depth and weight
    def test_20_ordinary_spellings(self):
        for head in ("Panel Depth mm", "Panel Depth/mm", "Thick", "Thick.", "Depth of panel (mm)", "总厚(mm)", "厚T(mm)"):
            with self.subTest(head=head):
                self.assertReads([["Panel Mark", "Qty", "Panel Width mm", "Panel Height mm", head, "Unit Wt (kg)"], *CW], 12, 4920.0, CW_SIZES)
        self.assertReads([["Panel Mark", "Qty", "Width (mm)", "Height (mm)", "Overall Depth_cm", "Unit Wt (kg)"], [*CW[0][:4], 20, 450]], 4, 1800.0, {"CW-01": (3900, 1500, 200)})
        for heads in (["B", "H", "T"], ["Breadth", "Height", "Thickness"], ["Wid. in mm", "Ht., mm", "Thk mm"]):
            with self.subTest(heads=heads):
                self.assertReads([["Panel Mark", "Qty", *heads, "Unit Wt (kg)"], *CW], 12, 4920.0, CW_SIZES)
        for head in ("GW (kg)", "NW (kg)", "KG/PC", "Kg/panel", "KGS", "Unit Wgt (kg)", "板重(kg)", "块重(kg)", "重量kg/块", "单重G(kg)"):
            with self.subTest(head=head):
                self.assertReads([[*PLAIN[:5], head], *CW], 12, 4920.0)
        self.assertReads([[*PLAIN[:5], "Total kg"], *LINES], 12, 4920.0)
        self.assertReads([[*PLAIN[:5], "总毛重(kg)"], *LINES], 12, 4920.0)              # 毛重 inside it made it the weight of one piece
        # a layer, a frame or a hole is not the depth of the panel, and a volume or a limit not its weight
        for head in ("Glass Thickness (mm)", "Frame depth (mm)", "玻璃厚度(mm)", "Weight limit (kg)", "Volumetric weight (kg)", "Tare (kg)"):
            self.assertEqual(build_column_map(["W (mm)", "H (mm)", head]).get(head), None, head)

    # ------------------------------------------------------------------ 22: decimal commas
    def test_22_decimal_commas(self):
        head = [*PLAIN[:5], "Unit Wt (t)"]
        self.assertReads(self.csv([head, [*CW[0][:5], "0,4505"], ["CW-02", 4, 1500, 3900, 200, "1,0505"]], sep=";"), 8, 6004.0)
        self.assertEqual([m["weight_kg"] for m in self.mats], [450.5, 1050.5])
        # "3,875" is 3.875 beside "3,9", under metres, and beside decimal commas in another column; the reading says it
        for cells in (("1,5", "3,875", "0,2"), ("1,500", "3,875", "0,200")):
            with self.subTest(cells=cells):
                self.assertReads(self.csv([["Panel Mark", "Qty", "Width (m)", "Height (m)", "Depth (m)", "Unit Wt (kg)"], ["CW-01", 4, *cells, 450]], sep=";"), 4, 1800.0,
                                 {"CW-01": (3875, 1500, 200)})
                self.assertIn("'3,875' in the column 'Height (m)' is read as 3.875", self.said("decimal_comma"))
        self.assertReads(self.csv([PLAIN, ["CW-01", "4,000", "1.500", "3.900", 200, "450,5"]], sep=";"), 4, 1802.0, {"CW-01": (3900, 1500, 200)})
        # a comma for thousands stays one
        self.assertReads([PLAIN, ["CW-01", 4, "1,500", "3,900", "200", "1,050"]], 4, 4200.0, {"CW-01": (3900, 1500, 200)})
        self.assertEqual(self.codes, [])

    # ------------------------------------------------------------------ a question helps only when its advice works
    def test_the_advice_of_a_question_works(self):
        def counts(heads, *rows):
            return [["Panel Mark", *heads, *PLAIN[2:]], *[[r[0], *c, *r[2:]] for r, c in zip(CW, rows)]]

        def weights(heads, *rows):
            return [[*PLAIN[:5], *heads], *[[*r[:5], *c] for r, c in zip(CW, rows)], ["TOTAL", 10]]

        for asked, answers in (
                (weights(["Weight (kg)"], [1800], [2160]) + [["Total weight: 3,960 kg"]], [weights(["Total Wt (kg)"], [1800], [2160]), weights(["总重(kg)"], [1800], [2160])]),
                (weights(["Glass weight (kg)", "Frame weight (kg)", "Total weight (kg)"], [300, 150, 450], [240, 120, 360]),
                 [weights(["Glass weight (kg)", "Frame weight (kg)", "Unit Wt (kg)"], [300, 150, 450], [240, 120, 360]),
                  weights(["Glass weight (kg)", "Frame weight (kg)", "Row Wt (kg)"], [1200, 600, 1800], [1440, 720, 2160])]),
                (weights(["Unit Wt"], ["992 lb"], [794]), [weights(["Unit Wt"], ["992 lb"], ["794 lb"])]),
                (counts(["Order Qty", "Balance Qty"], [20, 4], [30, 6]), [counts(["Qty"], [4], [6])]), (counts(["Qty", "Qty rev B"], [4, 5], [6, 6]), [counts(["Qty", "rev B"], [4, 5], [6, 6])]),
                (counts(["Qty LH", "Qty RH"], [2, 2], [3, 3]), [counts(["LH", "RH", "Qty"], [2, 2, 4], [3, 3, 6]), counts(["Qty LH", "Qty RH", "Qty"], [2, 2, 4], [3, 3, 6])]),
                (counts(["Qty", "No. of floors"], [2, 2], [3, 2]), [counts(["Qty per floor", "No. of floors", "Total qty"], [2, 2, 4], [3, 2, 6]), counts(["Total qty", "No. of floors"], [4, 2], [6, 2])]),
                (counts(["Menge"], [4], [6]), [counts(["Qty"], [4], [6])]), (counts(["Quantity (m2)"], [23.4], [28.08]), [counts(["Quantity (m2)", "Qty"], [23.4, 4], [28.08, 6])]),
                (counts(["Qty", "Unit"], [2, "pair"], [3, "pair"]), [counts(["Qty", "Unit"], [4, "pcs"], [6, "pcs"])])):
            with self.subTest(asked=asked[0]):
                self.read(asked)
                self.assertTrue(self.asks)
            for answer in answers:
                with self.subTest(asked=asked[0], answer=answer[0]):
                    self.assertReads(answer, 10, 3960.0)
        # the word "Qty" taken out of "Balance Qty" would leave a second count, so that is not offered
        self.assertAsks(counts(["Order Qty", "Balance Qty"], [20, 4], [30, 6]), "several_quantity_columns", "Name that column 'Qty' and delete the others.")
        self.assertAsks(counts(["Qty", "Qty rev B"], [4, 5], [6, 6]), "several_quantity_columns", "or take the word for quantity out of their headers")

    # ------------------------------------------------------------------ a cell can hold 32,000 characters
    def test_a_long_text_is_no_figure_and_holds_nobody_up(self):
        head = [*PLAIN, "Remarks"]
        began = time.monotonic()
        self.assertReads([head, [*CW[0], "1" * 2000], [*CW[1], "1 x " * 500], [*CW[2], "see drawing " * 200]], 12, 4920.0, CW_SIZES)
        self.assertAsks([PLAIN, ["CW-01", "4" * 2000, *CW[0][2:]]], "invalid_quantity", "Row 2")
        self.assertLess(time.monotonic() - began, 5.0)          # the cell of 2,000 digits alone took 13 seconds

    # ------------------------------------------------------------------ B, C, D, E: two more users
    def test_b_the_same_goods_however_they_are_written(self):
        goods = [("DY-1", 6, 900, 3600, 900, 400), ("DY-2", 6, 1500, 3600, 180, 380), ("DY-3", 4, 3000, 1500, 180, 330)]
        lists = {"one cell": [["编号", "数量", "尺寸(mm)", "单重(kg)"], *[[g[0], g[1], f"{g[2]}×{g[3]}×{g[4]}", g[5]] for g in goods]],
                 "宽 高 厚": [PLAIN_ZH, *[list(g) for g in goods]], "W H D": [PLAIN, *[list(g) for g in goods]],
                 "W x H and Thk": [["Mark", "Qty", "W x H (mm)", "Thk (mm)", "Unit Wt (kg)"], *[[g[0], g[1], f"{g[2]} x {g[3]}", g[4], g[5]] for g in goods]]}
        seen = {}
        for name, rows in lists.items():
            path = self.book(rows)
            self.assertReads(path, 16, 6000.0, {"DY-1": (3600, 900, 900), "DY-2": (3600, 1500, 180), "DY-3": (3000, 1500, 180)})
            plan = run_plan(file_path=str(path), packing_options={"panel_stillage": {}})
            seen[name] = ([{k: v for k, v in m.items() if k != "meta"} for m in self.mats], plan["containers_used"], plan["can_fit"])
        self.assertEqual([name for name in seen if seen[name] != seen["one cell"]], [])             # it was 12 containers one way and 9 the other
        self.read(lists["one cell"])
        self.assertIn("is read as 900 wide, 3600 high, 900 thick", self.said("size_order"))
        self.assertReads([["Mark", "Qty", "Size (mm)", "Unit Wt (kg)"], ["P1", 6, "3900 x 1500 x 200", 450]], 6, 2700.0, {"P1": (3900, 1500, 200)})
        self.assertIn("the longest side is taken as the length: '3900 x 1500 x 200' is 3900 mm long", self.said("size_order"))
        # a crate keeps its way up, and columns that name length, width and height are taken at their word
        self.assertReads([["Mark", "Description", "Qty", "Size (mm)", "Unit Wt (kg)"], ["C1", "Bracket crate", 1, "1200 x 800 x 1450", 600]], 1, 600.0, {"C1": (1200, 800, 1450)})
        self.assertReads([["Mark", "Qty", "L (mm)", "W (mm)", "H (mm)", "Unit Wt (kg)"], ["C1", 1, 1000, 1200, 1450, 600]], 1, 600.0, {"C1": (1000, 1200, 1450)})

    def test_c_sizes_under_another_header(self):
        cells = [["DY-1", "1500*3600*180", 3, 270], ["DY-2", "1200*3600*180", 2, 216]]
        size = {"DY-1": (3600, 1500, 180), "DY-2": (3600, 1200, 180)}
        for head in ("规格", "规格(mm)", "规格型号", "宽×高×厚(mm)", "宽*高*厚", "Model"):
            with self.subTest(head=head):
                self.assertReads([["编号", head, "数量", "单重(kg)"], *cells], 5, 1242.0, size)
                self.assertEqual("size_by_cells" in self.codes, head in ("规格", "规格(mm)", "规格型号", "Model"))
        self.assertReads([["编号", "名称", "数量", "单重(kg)"], *[[r[0], f"单元板块 {r[1]}", *r[2:]] for r in cells]], 5, 1242.0, size)
        self.assertReads([["编号", "规格", "数量", "单重(kg)"], ["DY-1", "宽1500×高3600×厚180", 3, 270]], 3, 810.0, size)
        # beside size columns 规格 stays what it was, and four numbers are the section of a profile
        self.assertReads([["编号", "规格", "数量", "长(mm)", "宽(mm)", "高(mm)", "单重(kg)"], ["G-1", "100x50x5", 3, 6000, 100, 50, 27]], 3, 81.0, {"G-1": (6000, 100, 50)})
        self.assertEqual(self.mats[0]["spec"], "100x50x5")
        self.assertAsks([["编号", "规格", "数量", "单重(kg)"], ["G-1", "HN400x200x8x13", 3, 270], ["G-2", "HN400x200x8x13", 3, 270]], "missing_dimensions")
        self.assertIn("one column 'Size (mm)' with 1500 x 3600 x 180 in each cell", self.reading["problems"][0]["text"])
        self.assertIn("只用一列“尺寸(mm)”，每格写 1500×3600×180", self.reading["problems"][0]["text_zh"])

    def test_d_the_same_list_in_three_kinds_of_file(self):
        lists = ([["幕墙板块尺寸清单"], ["编号", "规格", "数量（块）", "单重"], [None, "cm", "块", "吨"], ["DY-1", "150×360×18", 3, 0.27], ["DY-2", "120×360×18", 2, 0.216], [None, None, 5, None]],
                 [PLAIN_ZH, *CW[:2], ["5层", 10], [], [PLAIN_ZH[0], *PLAIN_ZH[2:], PLAIN_ZH[1]], ["CW-03", 1500, 4200, 200, 480, 2]],
                 [["板块编号", "每层数量", "层数", "总数量", "玻璃宽(mm)", *PLAIN_ZH[2:5], "净重(kg)", "毛重(kg)"], ["A", 2, 3, 6, 1300, 1500, 3600, 180, 250, 270]],
                 [["Mark", "Qty", "Dimensions (mm)", None, None, "Weight (kg)", None], [None, None, "W", "H", "D", "Unit", "Total"], ["A", 12, 1500, 3900, 200, 308.3, 3700]],
                 [["编号", "数量", "单位", "尺寸(cm)", "单重", "单位"], ["A", 4, "块", "150×390×20", 0.45, "吨"], ["B", 6, "块", "120×390×20", 0.36, "吨"]])
        for rows in lists:
            seen = []
            for path in (self.book(rows), self.csv(rows), self.csv(rows, encoding="gb18030")):
                self.read(path)
                self.assertEqual(self.asks, [])
                seen.append(([{k: v for k, v in m.items() if k != "meta"} for m in self.mats], self.reading["pieces"], self.reading["total_kg"], self.reading["skipped_summary_rows"],
                             [a for a in self.reading["assumptions"] if not a["code"].startswith("encoding")]))
            with self.subTest(rows=rows[0]):
                self.assertEqual(seen[0], seen[1])
                self.assertEqual(seen[1], seen[2])

    def test_e_gross_goes_before_net_and_is_said(self):
        for net, gross in (("Net weight (kg)", "Gross weight (kg)"), ("Net Wt (kg)", "Gross Wt (kg)"), ("N.W. (kg)", "G.W. (kg)"), ("净重(kg)", "毛重(kg)")):
            for heads, cells in (([net, gross], [450, 520]), ([gross, net], [520, 450])):
                with self.subTest(heads=heads):
                    self.assertReads([[*PLAIN[:5], *heads], [*CW[0][:5], *cells]], 4, 2080.0)
                    self.assertEqual(self.said("weight_column_used").replace("'", ""), f"The column {gross} is used as the weight of one piece; {net} is not.")
        self.assertReads([[*PLAIN[:5], "Glass weight (kg)", "Panel weight (kg)"], [*CW[0][:5], 300, 450]], 4, 1800.0)
        self.assertIn("'Panel weight (kg)' is used as the weight of one piece; 'Glass weight (kg)' is not", self.said("weight_column_used"))
        self.assertAsks([[*PLAIN[:5], "Unit weight (kg)", "Panel weight (kg)"], [*CW[0][:5], 450, 480]], "several_weight_columns", "'Unit weight (kg)' and 'Panel weight (kg)'")
        # other things are gross and net as well: a price of 3,600 was planned as 14,400 kg
        for head, value in (("Gross amount", 3600), ("Net price (SGD)", 900), ("Gross area (m2)", 5.85), ("Net area (m2)", 5.2), ("毛面积(m2)", 5.85)):
            with self.subTest(head=head):
                self.assertReads([[*PLAIN[:5], head, "Unit Wt (kg)"], [*CW[0][:5], value, 450]], 4, 1800.0, {"CW-01": (3900, 1500, 200)})
        # the net total of the row beside a gross weight is no contradiction
        self.assertReads([[*PLAIN[:5], "Net Wt (kg)", "Gross Wt (kg)", "Total net wt (kg)"], [*CW[0][:5], 450, 520, 1800]], 4, 2080.0)
        # one unit weight and one total weight: both are read, nothing to say
        self.assertReads([[*PLAIN, "Total Wt (kg)"], *[[*r, r[1] * r[5]] for r in CW]], 12, 4920.0)
        self.assertEqual(self.codes, [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
