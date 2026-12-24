#!/usr/bin/env python3
"""What the packing engine does at its limits, as three first-time users met them (24 Dec 2026).

- 40 ordinary panels came back as "9 x 40HQ, does not fit": the search stopped at 9 containers. It now goes on until
  the goods are placed, and where it stops it says that the program stopped, not that the goods do not fit.
- One panel of 610 kg was cut into two parts on paper and the whole list refused. A piece stays whole now; only a
  piece that no container can take is refused, once, with the row, its mass and the limit.
- The estimate made before packing was printed as a "lower bound" and was higher than the count used.
- 3,000 rows ran for a minute and were refused. Equal panels are worked out once, and the tested size is a constant.

Usage: python scripts/test_engine_limits.py          (about a minute; the largest list alone takes 15 to 30 s)
"""
from __future__ import annotations

import os
import random
import sys
import time
import unittest
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PACKING_SKIP_SKJOLBER", "1")

from packing_assistant.adapters import material_api_to_internal  # noqa: E402
from packing_assistant.knowledge import container_inner_mm  # noqa: E402
from packing_assistant.tools import booking, packing  # noqa: E402
from packing_assistant.tools.cargo_conservation import (  # noqa: E402
    PHYSICAL_SPLIT_NOT_AUTHORIZED, PIECE_TOO_HEAVY, physical_split_issues)
from packing_assistant.tools.pack_ship_solve import _solve_boxes, run_plan  # noqa: E402

# words a person outside the program does not know, or that say the wrong thing about a limit
NOT_FOR_PEOPLE = ("can_fit", "geom_slot", "None", "not fit", "lower bound", "virtual")


def row(mark, long, high, thick, kg, pieces=1):
    return {"id": mark, "name": f"Panel {mark}", "quantity": pieces, "weight_kg": kg,
            "length_mm": long, "width_mm": high, "height_mm": thick}


def panels(pieces, rows=4, **kw):
    size = dict(long=4200, high=1500, thick=250, kg=450, **kw)
    return [row(f"P{i + 1:02d}", pieces=pieces // rows + (i < pieces % rows), **size) for i in range(rows)]


def layout_faults(boxes, plan):
    """Independent of the packer: every unit placed once, inside, without overlap, within the payload."""
    inner = container_inner_mm()[plan["container_type"]]
    by_id = {b["box_id"]: b for b in boxes}
    placed = [p["box_id"] for p in plan["layout"]]
    faults = [] if len(placed) == len(set(placed)) and set(placed) | set(plan["unpacked_box_ids"]) == set(by_id) else ["units lost or doubled"]
    seen, load = defaultdict(list), defaultdict(float)
    for p in plan["layout"]:
        at, size, no = p["position"], p["size"], p["container_no"]
        a = (at["x"], at["y"], at["z"], at["x"] + size["dx"], at["y"] + size["dy"], at["z"] + size["dz"])
        if min(a) < 0 or a[3] > inner["L"] + 1 or a[4] > inner["W"] + 1 or a[5] > inner["H"] + 1:
            faults.append(f"{p['box_id']} sticks out")
        if any(all(a[i] < b[i + 3] and b[i] < a[i + 3] for i in range(3)) for b in seen[no]):
            faults.append(f"{p['box_id']} overlaps")
        seen[no].append(a)
        load[no] += by_id[p["box_id"]]["gross_weight_kg"]
    faults += [f"container {no} carries {kg}" for no, kg in load.items() if kg > inner["max_load_kg"] + 1]
    if plan["can_fit"] and len(seen) != plan["containers_used"]:
        faults.append(f"{plan['containers_used']} stated, {len(seen)} loaded")
    return faults


class Search(unittest.TestCase):
    def solve(self, materials, **kw):
        solved = _solve_boxes(materials, **kw)
        self.assertEqual(layout_faults(solved["boxes"], solved["plan"]), [])
        self.assertTrue(solved["conservation"]["ok"], solved["conservation"])
        return solved["plan"]

    def clean(self, text):
        self.assertTrue(text)
        for word in NOT_FOR_PEOPLE:
            self.assertNotIn(word, text)

    def test_every_crate_gets_a_slot_of_its_own_size(self):
        # crates of the same volume and another shape shared one grid: 2,150 mm long ones lay in slots of 2,000 mm
        from unittest.mock import patch

        from packing_assistant.tools import bin3d
        from packing_assistant.tools.cargo_conservation import layout_violations

        rows = [row("SP", 2000, 450, 450, 1151, 5), row("AB", 1500, 1050, 800, 1220, 11)]
        solved = _solve_boxes(rows)
        self.assertEqual(layout_violations(solved["plan"]["layout"], solved["boxes"]), [])
        self.assertTrue(solved["conservation"]["ok"])

        def by_volume(items, tol=0.08):
            vols = [it.dx * it.dy * it.dz for it in items]
            return len(items) >= 8 and all(abs(v - vols[0]) / vols[0] <= tol for v in vols)

        # and should it ever come back, there is no plan instead of a wrong count
        with patch.object(bin3d, "_is_near_uniform", by_volume), patch.object(bin3d, "replace", lambda item, **_sizes: item):
            broken = _solve_boxes(rows)
        self.assertFalse(broken["conservation"]["ok"])
        self.assertIn("slot_smaller_than_box", {v["kind"] for v in broken["conservation"]["violations"]})
        self.assertEqual([v["kind"] for v in layout_violations(
            [{"box_id": i, "container_no": 1, "position": {"x": x, "y": 0, "z": 0}, "size": {"dx": 1000, "dy": 1000, "dz": 1000}} for i, x in (("a", 0), ("b", 900), ("c", 2000))], [])],
            ["boxes_overlap"])

    def test_goods_keep_their_way_up_when_asked(self):
        boxes = [row("AB", 1800, 1000, 700, 300, 10)]
        free, held = _solve_boxes(boxes), _solve_boxes(boxes, packing_options={"keep_upright": True})
        height = {b["box_id"]: b["outer_size_mm"]["height"] for b in held["boxes"]}
        self.assertEqual({p["size"]["dz"] - height[p["box_id"]] for p in held["plan"]["layout"]}, {0})
        self.assertGreaterEqual(held["plan"]["containers_used"], free["plan"]["containers_used"])

    def test_the_search_goes_on_past_nine_containers(self):
        # one panel in a crate, 4 crates in a 40HQ: 40 panels need 10 (they "did not fit" in 9), 500 need 125
        for pieces, containers in ((36, 9), (40, 10), (80, 20), (500, 125)):
            plan = self.solve(panels(pieces))
            self.assertEqual((plan["can_fit"], plan["containers_used"]), (True, containers), pieces)
            self.assertEqual((plan["search"]["reason"], plan["search"]["stopped_at"], plan["search"]["units_left"]),
                             ("fits", containers, 0))
            self.assertLessEqual(plan["search"]["needed_at_least"], containers)

    def test_a_short_list_gives_the_plan_it_gave_before(self):
        # figures of commit a7d0555, before the limits were lifted
        mixed = [row(f"D{i}", [3200, 3600, 3900][i % 3], [1200, 1500, 1800][i // 3 % 3], 180, 273, [3, 2, 3, 2][i % 4])
                 for i in range(12)]
        before = ((panels(24), "40HQ", 6, 24, [2582.8] * 6), (panels(36), "40HQ", 9, 36, [2582.8] * 9),
                  (mixed, "20GP", 7, 17, None), (mixed, "45HQ", 3, 17, [4364.8, 4809.0, 2085.0]))
        for materials, kind, containers, crates, loads in before:
            out = run_plan(materials=materials, container_type=kind)
            self.assertEqual((out["containers_used"], out["n_boxes"], out["can_fit"]), (containers, crates, True))
            if loads:
                self.assertEqual([c["cargo_kg"] for c in out["per_container"]], loads)

    def test_the_programs_own_limit_is_called_a_limit(self):
        with patch.object(booking, "MAX_CONTAINERS", 12):
            plan = self.solve(panels(80))
        found = plan["search"]
        self.assertIs(plan["can_fit"], False)
        self.assertEqual((found["reason"], found["stopped_at"], found["units_left"], found["limited_by"]), ("limit", 12, 32, "containers"))
        self.assertGreater(found["needed_at_least"], 12)
        self.clean(found["text"])
        self.assertIn("48 of the 80 loaded units have a place, 32 do not", found["text"])
        self.assertIn("Split the list", found["text"])

    def test_running_out_of_time_is_said(self):
        # 40 crates: 9 containers are not ruled out beforehand (7 by floor), so they are tried first, and are not enough
        self.assertEqual(booking.certain_minimum(_solve_boxes(panels(40))["boxes"]), 7)
        with patch.object(booking, "SEARCH_SECONDS", -1.0):
            found = self.solve(panels(40))["search"]
        self.assertEqual((found["reason"], found["limited_by"], found["stopped_at"]), ("limit", "time", 9))
        self.assertIn("its time was up", found["text"])
        self.clean(found["text"])

    def test_a_number_a_person_fixed_is_kept(self):
        for options in ({}, {"lock_max_containers": True}, {"panel_stillage": {}}):
            asked = 1 if "panel_stillage" in options else 3
            plan = self.solve(panels(24), max_containers=asked, packing_options=options)
            self.assertIs(plan["can_fit"], False, options)
            self.assertEqual((plan["search"]["reason"], plan["search"]["stopped_at"], plan["search"]["limited_by"]), ("limit", asked, "given"))
            self.assertIn("the number asked for", plan["search"]["text"])
            self.clean(plan["search"]["text"])

    def test_a_crate_longer_than_the_container_is_not_answered_with_more_containers(self):
        plan = self.solve([row("L1", 5700, 400, 250, 300, 2)], container_type="20GP")
        found = plan["search"]
        self.assertEqual((found["reason"], found["limited_by"]), ("limit", "unit"))
        self.assertEqual(len(found["units_too_large"]), found["units_left"])
        self.assertEqual(found["stopped_at"], sum(1 for c in plan["per_container"] if c["boxes"]))
        beside = self.solve([*panels(6), row("L1", 5800, 150, 100, 60, 4)], container_type="20GP", packing_options={"panel_stillage": {}})
        self.assertEqual((beside["search"]["limited_by"], beside["search"]["stopped_at"]), ("unit", 1))      # not 300, the limit
        self.assertIn("More containers do not help", found["text"])
        self.clean(found["text"])
        self.assertEqual(self.solve([row("L1", 5700, 400, 250, 300, 2)], container_type="40GP")["search"]["reason"], "fits")

    def test_the_estimate_is_never_above_the_count(self):
        plan = self.solve([row(f"P{i}", 3000, 1500, 250, 400, 6) for i in range(4)])
        self.assertEqual((plan["containers_used"], plan["n0"]), (4, 5))            # "4 containers used; lower bound 5"
        self.assertEqual(plan["estimate_containers"], 4)
        self.assertEqual(self.solve(panels(24))["estimate_containers"], 6)
        random.seed(4)
        for _ in range(12):
            plan = self.solve([row(f"R{i}", random.randint(800, 4300), random.randint(300, 1700), random.choice([60, 180, 250]),
                                   random.randint(20, 540), random.randint(1, 5)) for i in range(random.randint(1, 8))])
            self.assertLessEqual(plan["estimate_containers"], plan["containers_used"])
            self.assertLessEqual(plan["search"]["needed_at_least"], plan["containers_used"])


class HeavyPiece(unittest.TestCase):
    def test_a_610_kg_panel_has_a_crate_of_its_own(self):
        rows = [row("CW-01", 4200, 1500, 250, 610, 14), row("CW-02", 4200, 1450, 250, 448, 4)]
        solved = _solve_boxes(rows)
        self.assertTrue(solved["conservation"]["ok"])
        self.assertEqual(solved["conservation"]["mass_split_rows"], [])
        heavy = [b for b in solved["boxes"] if packing.HEAVY_PIECE_TAG in b["special_attributes"]]
        self.assertEqual(len(heavy), 14)
        for box in heavy:
            self.assertEqual([(c["source_material_id"], c["quantity"], c["split_of"], c["weight_kg"]) for c in box["contents"]],
                             [("CW-01", 1, 1, 610.0)])
            self.assertEqual(box["structure_conclusion"], "待详设")                     # a person sizes it
        ordinary = [b for b in solved["boxes"] if b not in heavy]
        self.assertTrue(ordinary and all(c["source_material_id"] == "CW-02" for b in ordinary for c in b["contents"]))
        text = solved["plan"]["packaging_model"]["text"]
        self.assertIn("14 pieces (CW-01) are heavier than the program's crate", text)
        self.assertIn("a person must size that crate or frame", text)
        out = run_plan(materials=rows, lang="en")
        self.assertTrue(out["ok"] and out["can_fit"])
        self.assertEqual(out["conservation"]["pieces_out"], 18)
        self.assertGreaterEqual(out["structure"]["pending_design"], 14)

    def test_the_length_limits_no_longer_refuse_ordinary_panels(self):
        for long, kg in ((3000, 406), (4200, 600), (4200, 1250), (5200, 620), (1800, 900), (2100, 3500)):
            out = run_plan(materials=[row("X", long, 1200, 250, kg, 2)], lang="en")
            self.assertTrue(out["ok"] and out["can_fit"], (long, kg, out.get("needs_human")))
            self.assertEqual((out["n_boxes"], out["conservation"]["pieces_out"]), (2, 2), (long, kg))
        # short and slim, two of them and some small goods would go into one crate: the heavy ones still stand alone
        slim = _solve_boxes([row("X", 1600, 200, 200, 720, 2), row("S", 600, 200, 150, 15, 6)])["boxes"]
        self.assertEqual(sorted(len(b["contents"]) for b in slim if packing.HEAVY_PIECE_TAG in b["special_attributes"]), [1, 1])
        # below the limit nothing changes: no mark, an ordinary crate
        box = _solve_boxes([row("X", 4200, 1500, 250, 465)])["boxes"][0]
        self.assertNotIn(packing.HEAVY_PIECE_TAG, box["special_attributes"])

    def test_a_piece_no_container_takes_is_refused_once(self):
        rows = [row("P1", 4200, 1500, 250, 450, 6), row("P2", 4200, 1500, 250, 40000, 2), row("P3", 3000, 1500, 250, 31000)]
        out = run_plan(materials=rows, lang="en")
        self.assertEqual((out["ok"], out["error"], out["can_fit"]), (False, PIECE_TOO_HEAVY, False))
        self.assertEqual(len(out["needs_human"]), 1)
        found = out["needs_human"][0]
        self.assertEqual(found["ids"], ["P2", "P3"])
        for part in ("P2, 40,000 kg", "P3, 31,000 kg", "A 40HQ takes at most 28,610 kg", "no plan was made", "flat rack"):
            self.assertIn(part, found["ask"])
        for word in NOT_FOR_PEOPLE:
            self.assertNotIn(word, found["ask"])
        boxes = _solve_boxes(rows)["boxes"]
        with_rows = physical_split_issues(rows, boxes, lang="en", sheet_rows=[5, 6, 9])[0]
        self.assertIn("row 6 (P2), 40,000 kg", with_rows["ask"])
        self.assertEqual(with_rows["sheet_row"], 6)

    def test_a_larger_container_is_named_when_it_helps(self):
        out = run_plan(materials=[row("T", 3500, 1500, 400, 24000)], container_type="20GP", lang="en")
        self.assertEqual(out["error"], PIECE_TOO_HEAVY)
        self.assertIn("40GP or 40HQ or 45HQ would take it", out["needs_human"][0]["ask"])
        self.assertTrue(run_plan(materials=[row("T", 3500, 1500, 400, 24000)], container_type="40HQ")["can_fit"])

    def test_a_crate_limit_a_person_names_still_stops_the_plan(self):
        out = run_plan(materials=[row("X", 4200, 1500, 250, 610)], packing_options={"max_box_net_kg": 500}, lang="en")
        self.assertEqual((out["ok"], out["error"]), (False, PHYSICAL_SPLIT_NOT_AUTHORIZED))


class Size(unittest.TestCase):
    def test_equal_panels_are_worked_out_once(self):
        items = [material_api_to_internal(m) for m in panels(60)]
        with patch.object(packing, "_can_merge_uncached", wraps=packing._can_merge_uncached) as asked:
            packing.run_packing(items)
        self.assertLess(asked.call_count, 60)              # 60 equal panels: thousands of questions, a handful of answers

    def test_the_shortcut_changes_no_crate(self):
        random.seed(11)
        for _ in range(6):
            items = [material_api_to_internal(row(f"R{i}", random.choice([900, 2100, 2100, 3000, 4200]), random.choice([300, 900, 1500]),
                                                  random.choice([60, 120, 250]), random.choice([25, 80, 260]), random.randint(1, 4)))
                     for i in range(14)]
            fast = packing.run_packing(items)
            slow = packing._run_packing(items, container_type="40HQ", max_box_net_kg=3200.0, revision_mode=False, dense_mode=False,
                                        standard_boxes=True, mix_mode=True, prefer_single_row=False, design_facts=None,
                                        whole_piece_up_to_kg=None)
            self.assertEqual([(b["外尺寸_mm"], b["装载内容"]) for b in fast["箱子列表"]],
                             [(b["外尺寸_mm"], b["装载内容"]) for b in slow["箱子列表"]])

    def test_the_largest_list_the_page_accepts_is_planned_in_time(self):
        self.assertGreaterEqual(packing.MAX_PIECES, 1000)
        random.seed(3)
        pieces = [1] * packing.MAX_ROWS
        while sum(pieces) < packing.MAX_PIECES:
            pieces[random.randrange(len(pieces))] += 1
        rows = [row(f"M{i:04d}", random.randint(24, 43) * 100, random.randint(9, 16) * 100, random.choice([120, 180, 250]),
                    random.randint(70, 640), n) for i, n in enumerate(pieces)]
        for options in ({}, {"panel_stillage": {}}):
            began = time.monotonic()
            solved = _solve_boxes(rows, packing_options=options)
            took = time.monotonic() - began
            self.assertTrue(solved["plan"]["can_fit"], solved["plan"]["search"])
            self.assertEqual(layout_faults(solved["boxes"], solved["plan"]), [])
            self.assertEqual(solved["conservation"]["pieces_out"], packing.MAX_PIECES)
            print(f"  {packing.MAX_ROWS} rows, {packing.MAX_PIECES} pieces, {'stillages' if options else 'crates'}: "
                  f"{solved['plan']['containers_used']} x 40HQ in {took:.1f} s", flush=True)
            self.assertLess(took, 60.0)                    # the tool engine stops a run at 60 s

    def test_a_longer_list_is_named_before_it_runs(self):
        self.assertEqual(packing.list_size_issue(packing.MAX_ROWS, packing.MAX_PIECES), "")
        text = packing.list_size_issue(3000, 3000)
        self.assertIn("3,000 rows and 3,000 pieces", text)
        self.assertIn("Split the list", text)


if __name__ == "__main__":
    unittest.main()
