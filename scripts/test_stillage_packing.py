#!/usr/bin/env python3
"""Upright stillages: several panels in one frame, only when the caller asks for it (tools/stillage.py has the model).

The first users got 6 x 40HQ for 24 ordinary unitised panels, one panel in a crate; a forwarder stands 12 to 20 of them
in one container. The arithmetic behind the figures below, for panels of 4200 x 1500 x 250 mm and 450 kg:

  across a frame   60 + 30 + 3 x (250 + 30) + 60 = 990 mm  <= 1,150 mm; a 4th panel: 1,270 mm, too wide
  frame            4200 + 200 = 4,400 mm long, 1500 + 200 = 1,700 mm high (door of a 40HQ: 2,566 - 100 = 2,466 mm)
  mass             empty 100 + 75 x 4.4 = 430 kg; loaded 3 x 450 + 430 = 1,780 kg  <= 2,500 kg
  container        2 x 1,150 + 30 = 2,330 mm <= 2,352 mm: two side by side; 2 x 4,400 + 30 = 8,830 mm <= 12,032 mm: two
                   behind each other, a third would need 13,260 mm. 4 frames = 12 panels, 7,120 kg of 28,610 kg
  24 panels        24 / 12 = 2 x 40HQ
"""
from __future__ import annotations

import os
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("PACKING_SKIP_SKJOLBER", "1")

from packing_assistant.agents.loader import agent_loader  # noqa: E402
from packing_assistant.tools import stillage  # noqa: E402
from packing_assistant.tools.cargo_conservation import PANEL_TOO_HIGH, PIECE_TOO_HEAVY, check_conservation  # noqa: E402
from packing_assistant.tools.pack_ship_solve import _solve_boxes, run_plan  # noqa: E402
from test_engine_limits import NOT_FOR_PEOPLE, layout_faults, panels, row  # noqa: E402


def option(limit=None, number=None):
    return {"panel_stillage": {"max_gross_kg": limit, "panels_per_stillage": number, "source": "Clause 4.7"}}


class Stillages(unittest.TestCase):
    def solve(self, materials, kind="40HQ", limit=None, number=None, **kw):
        solved = _solve_boxes(materials, container_type=kind, packing_options=option(limit, number), **kw)
        boxes, plan = solved["boxes"], solved["plan"]
        self.assertTrue(solved["conservation"]["ok"], solved["conservation"])
        self.assertEqual(layout_faults(boxes, plan), [])
        model = plan["packaging_model"]
        self.assertEqual(model["units"], sum(1 for b in boxes if stillage.is_stillage(b)))
        self.assertEqual(model["panels"], sum(b["stillage"]["panels"] for b in boxes if stillage.is_stillage(b)))
        for word in NOT_FOR_PEOPLE:
            self.assertNotIn(word, model["text"])
        return boxes, plan, model

    def test_the_built_in_example_by_hand(self):
        boxes, plan, model = self.solve(panels(24))
        self.assertEqual(stillage.needed_width_mm([250] * 3), 60 + 30 + 3 * (250 + 30) + 60)
        self.assertGreater(stillage.needed_width_mm([250] * 4), stillage.FRAME_WIDTH_MM)
        self.assertEqual(len(boxes), 24 / 3)
        for box in boxes:
            self.assertEqual(box["outer_size_mm"], {"length": 4400.0, "width": 1150.0, "height": 1700.0})
            self.assertEqual((box["net_weight_kg"], box["gross_weight_kg"]), (3 * 450, 3 * 450 + 430))
            self.assertEqual((box["stackable"], box["structure_conclusion"]), (False, "待详设"))
        self.assertEqual((plan["can_fit"], plan["containers_used"]), (True, 2))
        self.assertEqual([(c["boxes"], c["load_kg"]) for c in plan["per_container"]], [(4, 4 * 1780.0)] * 2)
        self.assertEqual({p["position"]["z"] for p in plan["layout"]}, {0})
        self.assertEqual((model["kind"], model["panels_per_unit"], model["units"], model["tare_kg_each"], model["max_gross_kg"]),
                         ("stillage", 3, 8, 430.0, 2500.0))
        self.assertIs(model["max_gross_assumed"], True)
        self.assertEqual(model["heaviest_unit_kg"], 1780.0)
        for part in ("24 panels in 8 upright stillages, 3 panels in each", "weighs up to 1,780 kg with its empty frame of 430 kg",
                     "side by side", "nothing stands on top", "(2,286 x 2,566 mm) are assumptions, and so is the limit of 2,500 kg"):
            self.assertIn(part, model["text"])
        self.assertEqual((plan["search"]["reason"], plan["estimate_containers"]), ("fits", 2))

    def test_the_example_in_the_other_container_types(self):
        # 20GP: 5,898 mm take one frame of 4,400 behind the door, two side by side = 6 panels; 45HQ: 13,556 mm take three
        for kind, containers in (("20GP", 4), ("40GP", 2), ("40HQ", 2), ("45HQ", 2)):
            _boxes, plan, _model = self.solve(panels(24), kind)
            self.assertEqual((plan["container_type"], plan["containers_used"], plan["can_fit"]), (kind, containers, True))

    def test_a_floor_plan_of_184_panels_of_mixed_sizes(self):
        # 60 x 465, 48 x 448, 40 x 310, 36 x 136 kg = 66,700 kg; frames: 60/3 + 48/3 + 40/3 -> 20 + 16 + 14 of 4.4 m and
        # 36/4 = 9 of 2.3 m. Four long frames a container: 50 / 4 -> 13; the 3.2 m left beside them take the 9 short ones.
        rows = []
        for mark, long, high, thick, kg, count in (("A", 4200, 1500, 250, 465, 60), ("B", 4200, 1450, 250, 448, 48),
                                                   ("C", 4200, 900, 300, 310, 40), ("D", 2100, 1200, 180, 136, 36)):
            rows += [row(f"{mark}{i:02d}", long, high, thick, kg, 4) for i in range(count // 4)]
        self.assertEqual((sum(r["quantity"] for r in rows), sum(r["quantity"] * r["weight_kg"] for r in rows)), (184, 66700))
        random.Random(1).shuffle(rows)
        boxes, plan, model = self.solve(rows)
        self.assertEqual(len(boxes), 20 + 16 + 14 + 9)
        self.assertEqual((model["panels_per_unit_min"], model["panels_per_unit"]), (1, 4))
        self.assertEqual((plan["can_fit"], plan["containers_used"]), (True, 13))        # a contractor expects 10 to 14
        self.assertLess(max(c["load_kg"] for c in plan["per_container"]), 28610)

    def test_a_named_number_is_used_or_the_limit_is_named(self):
        two = self.solve(panels(24), number=2)
        self.assertEqual((two[2]["panels_per_unit"], two[2]["units"], two[1]["containers_used"]), (2, 12, 3))
        self.assertNotIn("You asked for", two[2]["text"])
        # 4 panels: 2,230 kg are allowed, but the frame is 1,270 mm wide and stands alone: 8 panels a container
        four = self.solve(panels(24), number=4)
        self.assertEqual((four[2]["panels_per_unit"], four[2]["units"], four[1]["containers_used"]), (4, 6, 3))
        self.assertIn("no room for a second one beside it", four[2]["text"])
        # 5 panels: 5 x 450 + 430 = 2,680 kg, over the assumed 2,500 kg; allowed when the tender says 3,000 kg
        five = self.solve(panels(24), number=5)
        self.assertEqual((five[2]["panels_per_unit"], five[2]["limits_hit"]), (3, ["mass"]))
        self.assertIn("You asked for 5 panels in each. That is over the 2,500 kg limit for a loaded stillage (assumed), so the plan uses "
                      "at most 3.", five[2]["text"])
        self.assertEqual(self.solve(panels(24), number=5, limit=3000)[2]["panels_per_unit"], 5)
        many = self.solve(panels(24), number=20, limit=20000)[2]
        self.assertEqual(many["limits_hit"], ["width"])
        self.assertIn("the width of the container door (2,286 mm)", many["text"])

    def test_the_most_panels_a_tender_allows_is_kept(self):
        def model(**more):
            plan = _solve_boxes(panels(24), packing_options={"panel_stillage": {"max_gross_kg": None, **more}})["plan"]
            return plan["containers_used"], plan["packaging_model"]

        used, two = model(max_panels=2)
        self.assertEqual((used, two["panels_per_unit"], two["units"]), (3, 2, 12))
        self.assertIn("The tender allows at most 2 panels in each, and the plan keeps to that.", two["text"])
        used, asked = model(max_panels=2, panels_per_stillage=3)                       # a person's wish does not go above it
        self.assertEqual((used, asked["panels_per_unit"], asked["limits_hit"]), (3, 2, ["count"]))
        self.assertIn("You asked for 3 panels in each, but the tender allows at most 2, and the plan keeps to that.", asked["text"])
        self.assertEqual(model(max_panels=6)[1]["panels_per_unit"], 3)                  # more than fit is no order to fill it
        self.assertEqual(model(max_panels="x")[1]["max_panels"], None)

    def test_the_mass_limit_of_the_tender_is_kept(self):
        # 1,500 kg: 2 x 450 + 430 = 1,330 kg; a third panel would make 1,780 kg
        boxes, _plan, model = self.solve(panels(24), limit=1500)
        self.assertEqual((model["panels_per_unit"], model["max_gross_kg"], model["max_gross_assumed"]), (2, 1500.0, False))
        self.assertLessEqual(max(b["gross_weight_kg"] for b in boxes), 1500)
        self.assertIn("the limit of 1,500 kg for a loaded stillage is the one given", model["text"])
        for useless in (0, -5, "heavy", float("nan"), None):
            self.assertEqual(self.solve(panels(6), limit=useless)[2]["max_gross_assumed"], True)

    def test_the_payload_of_the_container_is_kept(self):
        # stone, 60 mm: 11 in a frame, 11 x 350 + 250 = 4,100 kg. Ten frames of 2.0 m have room in one 40HQ, but
        # 7 x 4,100 = 28,700 kg is over its 28,610 kg: six in the first, four in the second
        _boxes, plan, model = self.solve([row("ST", 1800, 1200, 60, 350, 110)], limit=5000)
        self.assertEqual((model["panels_per_unit"], model["units"], plan["containers_used"]), (11, 10, 2))
        self.assertEqual([c["load_kg"] for c in plan["per_container"]], [24600.0, 16400.0])

    def test_a_panel_over_the_limit_stands_alone_and_is_named(self):
        rows = [row("H1", 4200, 1500, 250, 2300, 2), *panels(6)]
        boxes, plan, model = self.solve(rows)
        alone = [b for b in boxes if b["stillage"]["over_limit"]]
        self.assertEqual([(b["stillage"]["panels"], b["gross_weight_kg"]) for b in alone], [(1, 2730.0)] * 2)
        self.assertTrue(plan["can_fit"])
        self.assertIn("2 panels (H1) with a frame weigh more than 2,500 kg", model["text"])
        self.assertIn("a person must decide how it is packed and lifted", model["text"])
        # 610 kg is ordinary: two or three of them share a frame (3 x 610 + 430 = 2,260 kg)
        self.assertEqual(self.solve([row("CW", 4200, 1500, 250, 610, 14)])[2]["panels_per_unit"], 3)

    def test_what_cannot_be_loaded_is_asked_once(self):
        high = [row("T1", 4000, 2300, 200, 500, 3), row("T2", 3900, 2320, 200, 500, 3), *panels(4)]
        out = run_plan(materials=high, packing_options=option(), lang="en")
        self.assertEqual((out["ok"], out["error"], len(out["needs_human"])), (False, PANEL_TOO_HIGH, 1))
        for part in ("T1, 2,300 mm", "T2, 2,320 mm", "2,566 mm high", "no plan was made"):
            self.assertIn(part, out["needs_human"][0]["ask"])
        # 2,100 mm: over the 2,261 mm door of a 40GP with its frame, through the one of a 40HQ
        tall = [row("T1", 4000, 2100, 200, 500, 3)]
        self.assertIn("40HQ or 45HQ would take it", run_plan(materials=tall, container_type="40GP", packing_options=option(),
                                                            lang="en")["needs_human"][0]["ask"])
        self.assertTrue(run_plan(materials=tall, packing_options=option())["can_fit"])
        heavy = run_plan(materials=[row("S", 4000, 1500, 250, 40000), *panels(4)], packing_options=option(), lang="en")
        self.assertEqual((heavy["error"], heavy["needs_human"][0]["ids"]), (PIECE_TOO_HEAVY, ["S"]))

    def test_goods_that_are_no_panels_stay_in_crates(self):
        rows = [*panels(12), row("MU", 3000, 150, 100, 20, 60), row("SC", 600, 400, 300, 25, 20)]
        boxes, plan, model = self.solve(rows)
        self.assertEqual(model["panels"], 12)
        self.assertGreater(model["crates"], 0)
        self.assertEqual(len(boxes), model["units"] + model["crates"])
        self.assertIn("80 pieces of the list were not taken for flat panels (MU, SC) and are planned in", model["text"])
        self.assertTrue(plan["can_fit"])
        for m, flat in ((row("a", 4200, 1500, 250, 1), True), (row("a", 1200, 900, 10, 1), True), (row("a", 3000, 150, 100, 1), False),
                        (row("a", 1200, 1200, 1000, 1), False), (row("a", 6000, 200, 50, 1), False)):
            self.assertIs(stillage.is_flat_panel(m), flat, m)

    def test_the_name_decides_where_the_shape_does_not(self):
        def flat(name, long, wide, high):
            return stillage.is_flat_panel({"name": name, "外尺寸_mm": {"长": long, "宽": wide, "高": high}})

        for name in ("Corner unitised panel, L-shaped 1500 + 600", "转角单元板块"):
            self.assertTrue(flat(name, 4200, 1500, 600), name)              # stood upright like the others: the clause asks for it
        for name in ("Bracket crate", "Carton of sealant", "Pallet, anchor channels", "支座箱", "铝型材"):
            self.assertFalse(flat(name, 1200, 800, 400), name)              # the shape of a panel, and never tipped on its edge
        self.assertTrue(flat("P-01", 4200, 1500, 250))                      # a mark alone: the shape decides
        self.assertFalse(flat("P-01", 4200, 1500, 600))
        self.assertFalse(flat("Brackets for panels, boxed", 1200, 800, 400))
        self.assertTrue(flat("Panel with fixing brackets", 4200, 1500, 250))

    def test_an_unknown_name_needs_the_proportions_of_a_panel(self):
        def why(name, long, wide, high, sizes=(), **more):
            return stillage.panel_by({"name": name, "id": "X9", "外尺寸_mm": {"长": long, "宽": wide, "高": high}, **more}, sizes)

        # packs that have the shape of a panel, roughly, and stood on their edge in a frame
        for name, *size in (("Silicone sausages", 1200, 1000, 400), ("Hinges and handles", 1000, 600, 300), ("Rockwool, packed flat", 1200, 1000, 300),
                            ("Loose fittings for curtain wall", 1200, 800, 280), ("Glass clips", 1200, 800, 300), ("岩棉", 1200, 1000, 300)):
            self.assertEqual(why(name, *size), "", name)
        self.assertEqual(why("Bracket", 1200, 800, 350, spec="crate"), "")               # the goods word stands in another column
        self.assertEqual(why("BR-01", 1200, 800, 350, category="Bracket crate"), "")
        for name in ("Shadow box unit", "Corner unit", "Façade unit", "CW unit type 3", "转角单元"):
            self.assertEqual(why(name, 3900, 1500, 600 if "orner" in name or "转角" in name else 200), "name", name)
        # an L-shaped corner unit is as thick as it is high on its frame, and stands on one all the same: never in a stack
        self.assertEqual(why("转角单元板块", 3600, 900, 900), "name")
        corner = _solve_boxes([{**row("ZJ", 3600, 900, 900, 420, 12), "name": "Corner unitised panel"}], packing_options=option())["plan"]
        self.assertEqual((corner["containers_used"], corner["packaging_model"]["units"], corner["packaging_model"]["stacked"]), (2, 12, 0))
        self.assertEqual(why("Sheet G1 east", 3000, 1500, 40), "shape")
        self.assertEqual(why("Type east", 3850, 1480, 205), "shape")
        self.assertEqual(why("Type east", 3850, 900, 290, [(3900, 900, 290)]), "size")      # as large as the named panels beside it
        self.assertEqual(why("Type east", 3850, 900, 290), "")
        named = _solve_boxes([row("CW-1", 3900, 1500, 200, 450, 4), {**row("CW-2", 3900, 1500, 40, 300, 4), "name": "Laminated G1 east"}],
                             packing_options=option())["plan"]["packaging_model"]
        self.assertIn("Taken for flat panels by their shape alone: CW-2.", named["text"])

    def test_glass_and_corner_panels_stand_up_and_machines_do_not(self):
        def why(name, long, wide, high, ident="X9"):
            return stillage.panel_by({"name": name, "id": ident, "外尺寸_mm": {"长": long, "宽": wide, "高": high}}, ())

        for name, *size in (("Glass pane", 1500, 900, 12), ("玻璃", 1500, 900, 12), ("Vision glass", 1500, 900, 24), ("Double glazed unit", 1400, 1000, 32),
                            ("中空玻璃", 1500, 900, 32), ("开启扇", 1200, 900, 80), ("Facade element", 3600, 1500, 400), ("外墙板", 3600, 1500, 350),
                            ("Return panel 90 deg", 3600, 900, 900), ("Corner module", 3600, 900, 900), ("转角幕墙", 3600, 900, 900),
                            ("Unitised panel with fixing brackets", 3600, 1500, 250), ("单元板块（含支座）", 3600, 1500, 250)):
            self.assertEqual(why(name, *size), "name", name)
        for name, *size in (("空调单元", 1200, 900, 400), ("Control panel", 2000, 800, 400), ("Distribution panel", 2000, 800, 400), ("控制单元", 2000, 800, 400),
                            ("Window cleaning machine", 2000, 1000, 500), ("Panel trolley", 2000, 1000, 500), ("吊篮单元", 2000, 1200, 600),
                            ("Batteries", 2000, 1500, 300), ("Paint, liquid", 2000, 1200, 250), ("发电机", 2000, 1200, 300), ("油漆", 2000, 1200, 250),
                            ("Fixing brackets for panels", 1200, 800, 300)):
            self.assertEqual(why(name, *size), "", name)
        for mark in ("CTN-01", "PLT-02", "Kit 3"):
            self.assertEqual(why("", 1200, 800, 400, mark), "", mark)
        self.assertEqual((why("", 3600, 1500, 250, "W-01"), why("", 3600, 1500, 400, "W-01")), ("mark", "shape"))       # the thick one is named for a person

    def test_the_program_builds_its_crates_for_the_door(self):
        # light panels of 1.7 m were stacked in a crate as high as the container is inside, and then refused at its door
        for rows in ([row("P1", 3600, 1500, 250, 400, 8), {**row("A1", 2200, 1700, 150, 56, 16), "name": "Cladding panel"}],
                     [{**row("A1", 1700, 2200, 200, 90, 10), "name": "Cladding panel"}]):
            solved = _solve_boxes(rows, container_type="40HQ")
            self.assertTrue(solved["plan"]["can_fit"], solved["plan"].get("unpacked_reason"))
            self.assertLessEqual(max(b["outer_size_mm"]["height"] for b in solved["boxes"]), stillage.door_opening_mm("40HQ")[1])
            self.assertEqual(stillage.crates_too_tight(solved["boxes"]), [])
        tight = [{"box_id": "B1", "outer_size_mm": {"length": 2200, "width": 500, "height": 1700}, "contents": [{"outer_size_mm": {"length": 2150, "width": 1500, "height": 100}}]}]
        self.assertEqual(stillage.crates_too_tight(tight), ["B1"])

    def test_a_crate_that_misses_the_door_is_asked_about(self):
        # a container is higher inside than its door: these crates stood in it and never got in
        def plan(kind, wide):
            solved = _solve_boxes([row("VP-01", 2700, wide, 180, 380, 4)], container_type=kind)
            return solved, [b["cannot_load"]["kind"] for b in solved["boxes"] if b.get("cannot_load")]

        self.assertEqual(plan("40GP", 2100)[1], ["crate_over_door"] * 4)
        self.assertEqual(plan("40HQ", 2100)[1], [])
        self.assertEqual(plan("40GP", 1500)[1], [])
        import openpyxl
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            wb = openpyxl.Workbook()
            wb.active.append(["Panel Mark", "Qty", "Length (mm)", "Width (mm)", "Thickness (mm)", "Unit Wt (kg)"])
            wb.active.append(["VP-01", 4, 2700, 2100, 180, 380])
            wb.save(Path(tmp) / "tall.xlsx")
            got = run_plan(file_path=str(Path(tmp) / "tall.xlsx"), container_type="40GP", lang="en")
            self.assertEqual((got["ok"], got["error"]), (False, "crate_too_large_for_door"))
            self.assertIn("row 2 (VP-01), 2,290 mm high. The door of a 40GP is taken as 2,261 mm high, so no plan was made. 40HQ or 45HQ would take it.",
                          got["needs_human"][0]["ask"])
            self.assertIn("装箱后进不了柜门：第 2 行（VP-01） 2,290 mm（高）", run_plan(file_path=str(Path(tmp) / "tall.xlsx"), container_type="40GP")["needs_human"][0]["ask"])
            self.assertTrue(run_plan(file_path=str(Path(tmp) / "tall.xlsx"))["can_fit"])

    def test_a_count_far_above_mass_and_volume_says_so(self):
        # 60 mullions of 3.4 t in all took 4 containers, and nothing told a person that a packer needs one
        bars = _solve_boxes([row("M-1", 6200, 200, 80, 57, 60)])["plan"]
        self.assertEqual((bars["containers_used"], bars["packaging_model"]["enough_by_volume"]), (4, 1))
        self.assertIn("would go into about 1 container: these crates are simple", bars["packaging_model"]["text"])
        full = _solve_boxes([row("B", 2000, 1000, 1000, 1800, 40)])["plan"]
        self.assertIsNone(full["packaging_model"]["enough_by_volume"])

    def test_every_row_is_found_in_a_container(self):
        # a crate that comes ready on the list was counted and not named: "container 4: (no rows)"
        got = run_plan(file_path=str(ROOT / "examples/facade-demo/facade_panels_mixed.xlsx"), packing_options=option())
        self.assertEqual((got["containers_used"], got["packaging_model"]["units"], got["packaging_model"]["crates"]), (4, 12, 2))
        rows = {}
        for one in got["per_container"]:
            self.assertTrue(one["rows"], one)
            for mark, pieces in one["rows"].items():
                rows[mark] = rows.get(mark, 0) + pieces
        self.assertEqual((len(rows), sum(rows.values()), rows["BRK-01"]), (9 + 1, 34, 2))

    def test_a_limit_on_the_cargo_of_a_container_is_kept(self):
        # packing_options["max_cargo_kg"]: a tender allows less than the container takes. In stillages and in crates
        heavy = [row("A", 2400, 1500, 250, 690, 48)]
        free = _solve_boxes(heavy, packing_options=option())["plan"]
        self.assertEqual((free["containers_used"], max(c["load_kg"] for c in free["per_container"])), (2, 18960.0))
        for cap, containers in ((16110, 3), (8110, 6), (30000, 2)):
            held = _solve_boxes(heavy, packing_options={**option(), "max_cargo_kg": cap})
            self.assertEqual((held["plan"]["can_fit"], held["plan"]["containers_used"]), (True, containers), cap)
            self.assertLessEqual(max(c["load_kg"] for c in held["plan"]["per_container"]), cap)
            self.assertEqual(layout_faults(held["boxes"], held["plan"]), [])
        crates = _solve_boxes(panels(24), packing_options={"max_cargo_kg": 2000})["plan"]
        self.assertEqual((crates["can_fit"], crates["containers_used"]), (True, 8))
        self.assertLessEqual(max(c["load_kg"] for c in crates["per_container"]), 2000)
        # one unit alone is over the limit: more containers do not help, the plan is the one without the limit
        alone = _solve_boxes(panels(24), packing_options={**option(), "max_cargo_kg": 1500})["plan"]
        self.assertEqual((alone["can_fit"], alone["containers_used"]), (True, 2))
        # and nothing of it is left behind for the next plan
        self.assertEqual(_solve_boxes(heavy, packing_options=option())["plan"]["containers_used"], 2)

    def test_without_the_option_nothing_changes(self):
        for none in ({}, {"panel_stillage": None}, {"panel_stillage": False}):
            out = _solve_boxes(panels(24), packing_options=none)
            self.assertEqual((out["plan"]["containers_used"], len(out["boxes"])), (6, 24))
            model = out["plan"]["packaging_model"]
            self.assertEqual((model["kind"], model["panels_per_unit"], model["units"], model["max_gross_kg"]), ("crate", 1, 24, None))
            self.assertIn("Upright stillages usually take more panels, so the real number of containers can be much lower", model["text"])
            self.assertIn("The fullest container holds 4 crates", model["text"])
        bars = _solve_boxes([row("MU", 3000, 150, 100, 20, 60)])["plan"]["packaging_model"]
        self.assertNotIn("stillage", bars["text"])

    def test_random_lists_keep_every_rule(self):
        chance = random.Random(21)
        for _ in range(40):
            kind = chance.choice(["20GP", "40GP", "40HQ", "45HQ"])
            limit, number = chance.choice([None, 1500, 3000]), chance.choice([None, 1, 4, 9])
            rows = [row(f"R{i}", chance.randint(900, 5400), chance.randint(400, 1900), chance.choice([20, 60, 120, 250, 400]),
                        chance.randint(20, 900), chance.choice([1, 2, 6, 12])) for i in range(chance.randint(1, 9))]
            boxes, plan, model = self.solve(rows, kind, limit, number)
            for box in (b for b in boxes if stillage.is_stillage(b)):
                size, count = box["outer_size_mm"], box["stillage"]["panels"]
                self.assertTrue(count == 1 or box["gross_weight_kg"] <= model["max_gross_kg"] + 0.01, box)
                self.assertLessEqual(count, number or 99)
                self.assertLessEqual(size["width"], 2286 - 100)
                self.assertLessEqual(size["height"], stillage.DOOR_OPENING_MM[kind][1] - 100)
                need = stillage.needed_width_mm([c["outer_size_mm"]["width"] for c in box["contents"] for _ in range(c["quantity"])])
                self.assertLessEqual(need, size["width"] + 0.01)
            self.assertLessEqual(plan["estimate_containers"], max(plan["containers_used"], 1))

    def test_the_loader_reads_the_boxes_not_a_promise(self):
        # boxes confirmed by a person and loaded later: the same plan, and a box that must not go is still stopped
        solved = _solve_boxes(panels(24), packing_options=option())
        again = agent_loader({"materials": panels(24), "boxes": solved["boxes"], "container_type": "40HQ", "packing_options": option()})
        self.assertEqual(again["container_plan"]["layout"], solved["plan"]["layout"])
        self.assertTrue(check_conservation(panels(24), solved["boxes"])["ok"])
        marked = [dict(solved["boxes"][0], cannot_load=stillage.piece_refusal("too_heavy", [("P01", 30000.0)], "40HQ",
                                                                              limit_kg=28610.0)), *solved["boxes"][1:]]
        stopped = agent_loader({"materials": panels(24), "boxes": marked, "container_type": "40HQ", "packing_options": option()})
        self.assertEqual((stopped["container_plan"]["can_fit"], stopped["container_plan"]["layout"]), (False, []))


if __name__ == "__main__":
    unittest.main()
