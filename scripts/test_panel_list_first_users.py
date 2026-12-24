#!/usr/bin/env python3
"""Panel lists as the first three users of the trial program wrote them (24 Dec 2026).

Each of these lists either gave a confident wrong count ("every piece and kilogram on the list is in a crate" with half
of the panels missing) or no plan with a hint that named the wrong column. The rule now: what was not read, was filled
in or was taken for granted is said with the row, sheet or column, and a row that cannot be read stops the plan. Next to
each case stands a normal list that must read as before.

reading (table_mapper.last_reading, carried by run_plan in parse["reading"]) holds sheet, sheets_not_read, rows_used,
pieces, total_kg, rows_not_used, assumptions, problems and unread_columns_digest.

Every sheet is SYNTHETIC and built in a temp folder. No model, no network. ~10 s. Runs alone and with
scripts/test_panel_list_reading.py (the check panel-list-reading).
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

import openpyxl  # noqa: E402

from packing_assistant.tools.pack_ship_solve import draft_booking, reading_sentence, run_plan, unread_columns_sentence  # noqa: E402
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
        self.assertIn("5 other rows not used", reading_sentence(self.reading))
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


if __name__ == "__main__":
    unittest.main(verbosity=1)
