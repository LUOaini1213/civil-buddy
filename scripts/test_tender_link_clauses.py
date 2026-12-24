#!/usr/bin/env python3
"""How the tender <-> packing link reads logistics clauses (packing_assistant/tender_packing_link.py), on SYNTHETIC text.

  never silent   a clause with a mass or container term in a transport / packing context that the reader cannot place
                 becomes a row for a person that quotes it; no gross-mass or no securing clause at all is said so
  mass limits    gross weight / payload / VGM / MGW / "mass limit" / "weigh no more than", kg / t / tonnes / MT
                 (upper case only); including / excluding tare sets the basis; a limit on a stillage, a crate, a piece
                 or a crane lift is a per-package limit and a truck's GVW a site-access limit - neither is ever compared
                 with a container's gross mass
  cites          4.9(a) under 4.9, "Part C Clause 12" as written, "4.4 (5)" for a full-width （5） under 4.4, "Table 4-1, row 4.9"; a paragraph
                 without a number by its first words, in quote marks - never an invented "Clause L3", never a line number,
                 which Word does not show
  new kinds      a packing / logistics plan to submit (partial, the draft plan attached with its sha256), site access and
                 delivery hours (a person), "general purpose" / "dry" = GP, several allowed types stay a person's choice
  Word numbers   a DOCX whose clause numbers come from Word numbering with a start override reads 4.7-4.11, not 1.7-1.11;
                 an ordered list exported from Markdown (starting at 3) reads back as 3., 4.
  demo           examples/facade-demo/facade_itt_doc.md still gives 5 logistics clauses (4.7-4.11) and 7 statements
  dev set        test/benchmarks/tender_link/dev.json (DEV, used while building): nothing silently lost, no false
                 container limit, no invalid cite, no false "covered"; the recall floors hold
No model and no network.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for _key in [k for k in os.environ if k.endswith("_API_KEY")] + ["CIVIL_SANDBOX", "CIVIL_APPROVAL", "CIVIL_JOB_ROOT"]:
    os.environ.pop(_key, None)
os.environ["CIVIL_AGENT_MODE"] = "steps"

FIXTURES = ROOT / "examples" / "facade-demo"
ITT = (FIXTURES / "facade_itt_doc.md").read_text(encoding="utf-8")
MASS_CLAUSE = ("4.9 Container gross mass: the gross mass of each loaded container, including the container tare, shall not exceed "
               "20,000 kg to suit the site hoisting and road haulage arrangements.")
SECURING_CLAUSE = ("4.10 Cargo securing: cargo shall be packed and secured in each container in accordance with the IMO/ILO/UNECE "
                   "Code of Practice for Packing of Cargo Transport Units (CTU Code).")
HEAD = "SECTION 4 PACKING, DELIVERY AND LOGISTICS\n\n4.8 Containers: panels shall be shipped in 40HQ containers.\n\n"
INVALID_CITE = re.compile(r"Clause L\d+\b")

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
CT = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
      '<Default Extension="xml" ContentType="application/xml"/>'
      '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
      '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
      '</Types>')
RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '</Relationships>')
DOCRELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
           '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>'
           '</Relationships>')
# section 4 is list level 0 of numId 1, restarted at 4 by the list instance - what Word writes for "Set numbering value"
NUMBERING = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering {W}><w:abstractNum w:abstractNumId="0">'
             '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1"/></w:lvl>'
             '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1.%2"/></w:lvl></w:abstractNum>'
             '<w:num w:numId="1"><w:abstractNumId w:val="0"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="4"/></w:lvlOverride></w:num>'
             '</w:numbering>')


def autonum_docx(markdown: str) -> bytes:
    """The SYNTHETIC ITT as a Word file whose section-4 clause numbers are Word list numbers (not typed text)."""
    def para(text, level=None):
        props = f'<w:pPr><w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="1"/></w:numPr></w:pPr>' if level is not None else ""
        return f'<w:p>{props}<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'

    body, table, in_s4 = [], [], False
    for raw in markdown.splitlines() + [""]:
        line = raw.strip()
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if not all(re.fullmatch(r"-+", c) for c in cells):
                table.append(cells)
            continue
        if table:
            body.append("<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{para(c)}</w:tc>" for c in row) + "</w:tr>" for row in table)
                        + "</w:tbl>")
            table = []
        if not line:
            continue
        line = line.lstrip("# ").strip()
        if line.startswith("SECTION 4"):
            in_s4 = True
            body.append(para(line.replace("SECTION 4 ", ""), 0))
            continue
        numbered = re.match(r"^4\.\d+\s+(.*)$", line)
        body.append(para(numbered.group(1), 1) if (in_s4 and numbered) else para(line))
    document = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body>{"".join(body)}</w:body></w:document>'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", CT)
        z.writestr("_rels/.rels", RELS)
        z.writestr("word/_rels/document.xml.rels", DOCRELS)
        z.writestr("word/document.xml", document)
        z.writestr("word/numbering.xml", NUMBERING)
    return out.getvalue()


def clauses(text: str, source: str = "itt.md"):
    from packing_assistant.tender_packing_link import logistics_clauses

    return logistics_clauses(text, source=source)


class Reading(unittest.TestCase):
    """logistics_clauses alone: no plan, no job folder."""

    def test_demo_itt_reads_as_before(self):
        found = clauses(ITT, "facade_itt_doc.md")
        self.assertEqual([(c["clause"], c["kinds"]) for c in found],
                         [("4.7", ["handling"]), ("4.8", ["container_type"]), ("4.9", ["gross_mass"]), ("4.10", ["securing"]),
                          ("4.11", ["delivery_sequence"])])
        self.assertEqual([c["cite"] for c in found], ["Clause 4.7", "Clause 4.8", "Clause 4.9", "Clause 4.10", "Clause 4.11"])
        mass = found[2]
        self.assertEqual((mass["limits_kg"], mass["basis"]), ([20000.0], "gross"))

    def test_mass_limits_in_many_phrasings(self):
        cases = {
            "4.9 Container weight: the loaded container weight including tare shall not exceed 6 tonnes.": (6000, "gross"),
            "4.9 Each loaded container shall weigh no more than 6,000 kg including tare.": (6000, "gross"),
            "4.9 The VGM of every container shall not exceed 20,000 kg.": (20000, "gross"),
            "4.9 Loaded containers heavier than 20 t will not be accepted at site.": (20000, "unstated"),
            "4.9 Maximum container weight 20,000 kg.": (20000, "unstated"),
            "4.9 Mass limit per loaded container: 20 t including tare.": (20000, "gross"),
            "4.9 Max. gross weight per container 26 MT.": (26000, "gross"),
            "4.9 Total cargo weight per 40ft container not to exceed 20 MT.": (20000, "cargo"),
            "4.9 Max. load per container 21,000 kg excluding tare.": (21000, "cargo"),
            "4.9 Loaded containers shall not exceed 30,480 kg MGW.": (30480, "gross"),
            "4.9 No single loaded container arriving at the gate may weigh more than 6 tonnes all-in, box included.": (6000, "gross"),
            "4.9 Container weight shall be limited to 25 metric tonnes including dunnage.": (25000, "unstated"),
            "4.9 每个集装箱总重（含箱体自重）不得超过20吨。": (20000, "gross"),
        }
        for text, (kg, basis) in cases.items():
            with self.subTest(text=text):
                mass = [c for c in clauses(text) if "gross_mass" in c["kinds"]]
                self.assertEqual(len(mass), 1, clauses(text))
                self.assertEqual((mass[0]["limits_kg"], mass[0]["basis"]), ([float(kg)], basis))
        # "mt" in lower case is metres, not a mass: no limit is read from it
        self.assertFalse([c for c in clauses("4.9 The Subcontractor shall ship in 20GP; units 30 mt long shall be split.")
                          if "gross_mass" in c["kinds"]])

    def test_a_package_lift_or_truck_limit_is_never_a_container_limit(self):
        cases = {
            "4.9 Maximum weight per stillage (loaded): 1.5 t.": ("per_package_limit", 1500),
            "4.9 The maximum gross weight of any single crate shall be 2,000 kg to suit the tower crane.": ("per_package_limit", 2000),
            "4.10 Each crate shall not exceed 1,500 kg gross weight for site handling.": ("per_package_limit", 1500),
            "4.9 The tower crane has a maximum lifting capacity of 5 tonnes at the working radius.": ("per_package_limit", 5000),
            "4.9 Each panel shall weigh no more than 800 kg to suit the site hoist.": ("per_package_limit", 800),
            "4.10 单件木箱重量不得超过2吨，以满足塔吊起重能力。": ("per_package_limit", 2000),
            "4.12 Each truck delivery to site shall not exceed a gross vehicle weight of 32 t.": ("site_access", 32000),
        }
        for text, (kind, kg) in cases.items():
            with self.subTest(text=text):
                found = clauses(HEAD + text)
                self.assertFalse([c for c in found if "gross_mass" in c["kinds"]], found)
                row = next(c for c in found if kind in c["kinds"])
                figures = row.get("package_limits_kg") if kind == "per_package_limit" else row.get("vehicle_limits_kg")
                self.assertEqual(figures, [float(kg)])
        # the truck and the container in one clause: only the container's MGW is the container limit
        both = clauses("Part C Clause 12.3(b) Each delivery truck shall not carry more than 26 tonnes gross. "
                       "Loaded containers shall not exceed 30,480 kg MGW.")
        self.assertEqual((both[0]["limits_kg"], both[0]["vehicle_limits_kg"]), ([30480.0], [26000.0]))
        # a structural load is no transport limit
        self.assertEqual(clauses("9.21 The dead load of each panel shall not exceed 600 kg for the structural design of the brackets."), [])

    def test_lower_bounds_never_become_upper_mass_limits(self):
        for requirement in ("shall be more than 20 t", "shall exceed 20 t", "must be greater than 20 t",
                            "shall have a minimum of 20 t", "shall be at least 20 t", "shall not be less than 20 t",
                            "shall exceed 20 t and no crate shall exceed 2 t",
                            "shall not exceed 30 t and shall exceed 20 t"):
            with self.subTest(requirement=requirement):
                text = f"4.9 The gross mass of each loaded container {requirement}."
                found = clauses(text)
                self.assertFalse(any("gross_mass" in c["kinds"] for c in found), found)
                self.assertTrue(any("unplaced" in c["kinds"] for c in found), found)
                self.assertTrue(any(c.get("unplaced_text") == text for c in found), found)

    def test_each_mass_figure_keeps_its_subject_in_one_sentence(self):
        for second, kind, field in (("and no crate shall exceed {n} t", "per_package_limit", "package_limits_kg"),
                                    ("while the site crane capacity is {n} t", "per_package_limit", "package_limits_kg"),
                                    ("and each delivery truck shall not exceed {n} t", "site_access", "vehicle_limits_kg")):
            for number in (2, 30):
                with self.subTest(second=second, number=number):
                    found = clauses("4.9 The gross mass of each container shall not exceed 30 t, " + second.format(n=number) + ".")
                    self.assertEqual(len(found), 1)
                    self.assertEqual(found[0]["limits_kg"], [30000.0])
                    self.assertIn(kind, found[0]["kinds"])
                    self.assertEqual(found[0][field], [float(number * 1000)])

    def test_included_cargo_does_not_take_the_next_container_limit(self):
        text = ("4.9 The gross mass of each container shall not exceed 30 t, including stillages, "
                "and shall not exceed 25 t.")
        found = clauses(text)
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]["limits_kg"], [25000.0, 30000.0])
        self.assertNotIn("per_package_limit", found[0]["kinds"])
        self.assertEqual(found[0]["text"], text)

    def test_unsupported_direction_reaches_human_checks_with_source(self):
        from packing_assistant.tender_packing_link import build_checks, container_decision

        plan = {"ok": True, "source": "solver", "can_fit": True, "container_type": "40HQ", "n_boxes": 1,
                "containers_used": 1, "n0": 1, "conservation": {"pieces_in": 1, "pieces_out": 1, "kg_in": 1000},
                "per_container": [{"container_no": 1, "cargo_kg": 1000, "boxes": 1, "box_types": {}}]}
        text = "4.9 The gross mass of each loaded container shall be more than 20 t."
        found = clauses(HEAD + text)
        checks = build_checks(found, container_decision(found), plan, "synthetic.csv")
        sourced = [c for c in checks if c["clause"] == "4.9"]
        self.assertTrue(sourced)
        self.assertTrue(all(c["status"] == "human_required" for c in sourced), sourced)
        self.assertTrue(any(c["clause_text"] == text and c["cite"] == "Clause 4.9" for c in sourced))
        self.assertFalse(any(c["kind"] == "gross_mass" and c["status"] == "covered" for c in checks))
        # The same valid plan still supports an explicit upper bound.
        found = clauses(HEAD + text.replace("shall be more than", "shall not exceed"))
        checks = build_checks(found, container_decision(found), plan, "synthetic.csv")
        self.assertEqual(next(c["status"] for c in checks if c["kind"] == "gross_mass"), "covered")

    def test_nothing_with_a_logistics_term_disappears(self):
        for text in ("4.9 Containers arriving at site shall be within the permissible limits of the authorities for road haulage.",
                     "4.9 The heaviest container shall be declared to the Main Contractor before shipment, with its VGM certificate."):
            with self.subTest(text=text):
                found = clauses(text)
                self.assertEqual([c["kinds"] for c in found], [["unplaced"]])
                self.assertEqual(found[0]["unplaced_text"], text)
        # distractors stay silent: no transport context
        for text in ("9.22 Refuse containers shall be provided on each floor by the Main Contractor.",
                     "4.21 The design wind load shall be 2.4 kPa.", "4.22 Each panel weighs approximately 450 kg.",
                     "4.17 Packing and containerisation: Not applicable. Panels will be collected ex-works by the Main Contractor's own transport."):
            with self.subTest(text=text):
                self.assertEqual(clauses(text), [])

    def test_each_container_then_a_crane_or_stillage_is_not_a_container_limit(self):
        # review of PR #68: "each container" named first, a crane / forklift / stillage between it and the figure. Read as
        # a container limit, 50 t or 32 t was "covered" by any plan and 2 t a false gap; now a person reads each, quoted
        for text in ("4.9 Each container shall be lifted off the trailer by a mobile crane rated 50 t.",
                     "4.9 Every container shall be unloaded with a forklift of 32 t capacity.",
                     "4.9 Each container shall carry no more than 8 stillages of 2 t each."):
            with self.subTest(text=text):
                found = clauses(text)
                self.assertFalse([c for c in found if "gross_mass" in c["kinds"]], found)
                self.assertIn("unplaced", found[0]["kinds"])
        # the mass frame still wins over nouns between: "the gross mass of each loaded container, including stillages"
        found = clauses("4.9 The gross mass of each loaded container, including stillages and dunnage, shall not exceed 26 t.")
        self.assertEqual((found[0]["limits_kg"], found[0].get("package_limits_kg")), ([26000.0], None))

    def test_space_grouped_thousands_and_a_limit_after_a_semicolon(self):
        # "26 000 kg" was read as 0 kg and "30 480 kg" as 480 kg: a false gap "limits ... to 0 kg"
        for text, kg in (("4.9 The gross mass of each loaded container shall not exceed 26 000 kg.", 26000.0),
                         ("4.9 The gross mass of each loaded container shall not exceed 30 480 kg (MGW).", 30480.0)):
            with self.subTest(text=text):
                self.assertEqual(clauses(text)[0]["limits_kg"], [kg])
        # "per crate: 2 t" after a semicolon keeps the "Maximum" before it: before, the crate limit was dropped silently
        found = clauses("4.9 Containers shall be 40HQ. Maximum weight per container: 26 t; per crate: 2 t.")
        self.assertEqual((found[0]["limits_kg"], found[0]["package_limits_kg"]), ([26000.0], [2000.0]))
        # a figure in a container clause that names no subject goes to a person, quoted - not silence
        found = clauses("4.9 Containers: 40HQ only. Each container's VGM shall be declared; the terminal accepts up to 32 t.")
        self.assertEqual(found[0]["kinds"], ["container_type", "unplaced"])
        self.assertEqual(found[0]["unplaced_text"], "the terminal accepts up to 32 t.")

    # round 3 (the two reviews of PR #68, 2026-09-27): every sentence below was read wrongly or not at all on 923ed38
    def test_crate_crane_and_aframe_limits_are_never_the_container_limit(self):
        def read(text):
            found = [c for c in clauses(HEAD + text) if c["clause"] != "4.8"]
            return {k: v for c in found for k, v in (("kinds", c["kinds"]), ("limits_kg", c.get("limits_kg")),
                                                      ("package_limits_kg", c.get("package_limits_kg"))) if v}

        # was: a 1,500 kg / 8,000 kg container limit, and [2000, 20000] as two container limits
        self.assertEqual(read("4.13 Crates delivered in containers shall weigh no more than 1,500 kg each."),
                         {"kinds": ["per_package_limit", "crating"], "package_limits_kg": [1500.0]})
        self.assertEqual(read("4.13 The mobile crane capacity for container offloading is limited to 8 tonnes."),
                         {"kinds": ["per_package_limit"], "package_limits_kg": [8000.0]})
        self.assertEqual(read("4.13 Each container load shall not exceed 20 t and each A-frame shall not exceed 2 t."),
                         {"kinds": ["gross_mass", "per_package_limit", "handling"], "limits_kg": [20000.0],
                          "package_limits_kg": [2000.0]})
        # a limit on what a container holds is a container limit (was: a 5,000 / 18,000 kg per-panel limit)
        self.assertEqual(read("4.9 The total mass of panels in each container shall not exceed 5 t."),
                         {"kinds": ["gross_mass"], "limits_kg": [5000.0]})
        self.assertEqual(read("4.9 The weight of panels in any container, including stillages and dunnage, shall not exceed 18 t.")
                         ["limits_kg"], [18000.0])
        # one limit for a crate, a stillage and a container: whose? a person reads it (was: a per-package limit)
        shared = read("4.13 The loaded weight of any one crate, stillage or container shall not exceed 25 t.")
        self.assertIn("unplaced", shared["kinds"])
        self.assertNotIn("limits_kg", shared)
        self.assertNotIn("package_limits_kg", shared)
        # and what stays as it was: the stillage is the subject; "8 stillages of 2 t each" stays with a person
        self.assertEqual(read("4.9 Each stillage loaded into a container shall not exceed 1.5 t.")["package_limits_kg"], [1500.0])
        self.assertEqual(read("4.9 Loaded 40HQ containers shall weigh no more than 26 t each.")["limits_kg"], [26000.0])
        self.assertIn("unplaced", read("4.9 Each container shall carry no more than 8 stillages of 2 t each.")["kinds"])
        self.assertNotIn("limits_kg", read("4.9 Each container shall be unloaded with the site crane of 50 t."))

    def test_limits_that_went_silent_are_read_or_quoted(self):
        def one(text):
            (found,) = [c for c in clauses(text) if c["clause"] not in ("4.8",)]
            return found

        for text, kg, basis in (("4.9 Each 40HQ shall not exceed 26 t.", 26000.0, "unstated"),
                                ("4.9 Max. gross wt. per 40HQ: 26,500kg.", 26500.0, "gross"),
                                ("5.2 Max payload 20 mt per 40HQ.", 20000.0, "cargo"),
                                ("4.9 Containers: the maximum permissible weight is 44,000 lbs gross per container.", 19958.1, "gross"),
                                ("4.9 The maximum gross mass of each loaded container is 20 short tons.", 18143.7, "gross")):
            with self.subTest(text=text):
                found = one(text)
                self.assertIn("gross_mass", found["kinds"])
                self.assertEqual((found["limits_kg"], found["basis"]), ([kg], basis))
        self.assertEqual(one("4.9 Containers: the maximum permissible weight is 44,000 lbs gross per container.")["limits_written"],
                         {"19,958.1": "44,000 lbs"})
        # a limit with no figure goes to a person, quoted
        vgm = "5.10 The VGM of each container shall be declared and shall not exceed the MGW on the CSC plate."
        self.assertEqual((one(vgm)["kinds"], one(vgm)["unplaced_text"]), (["unplaced"], vgm))
        # a bare number under a "(t)" header is tonnes; the row is quoted as written
        table = ("SECTION 4 LOGISTICS\n\nTable 4-1 Container limits\n\n| Item | Max gross mass (t) |\n|---|---|\n"
                 "| Loaded 40HQ container | 5 |")
        row = one(table)
        self.assertEqual((row["cite"], row["kinds"], row["limits_kg"]), ("Table 4-1, row 1", ["container_type", "gross_mass"], [5000.0]))
        self.assertEqual(row["text"], "| Loaded 40HQ container | 5 |")
        # delivery hours and vehicle length, as a clause and as a table row
        hours = "4.11 Deliveries to site are limited to 08:00 to 17:00 on weekdays; vehicles no longer than 12 m."
        self.assertEqual((one(hours)["kinds"], one(hours)["access_terms"]),
                         (["site_access"], ["delivery hours 08:00 to 17:00 on weekdays", "vehicle length"]))
        row = one("Table 4-1 Site logistics\n\n| Ref | Requirement |\n|---|---|\n| 4.11 | " + hours[5:] + " |")
        self.assertEqual((row["cite"], row["kinds"]), ("Table 4-1, row 4.11", ["site_access"]))
        # ... and nothing over-reaches: "30 mt long" is a length, a bin is not a shipping container, clause numbers
        # are no delivery hours
        self.assertFalse([c for c in clauses("4.9 Panels shall ship in 40HQ; units 30 mt long shall be split.") if c.get("limits_kg")])
        self.assertEqual(clauses("9.22 Refuse containers on each floor shall not exceed 1,100 litres."), [])
        self.assertEqual(clauses("SECTION 4 LOGISTICS\n\n4.13 Clauses 4.10 to 4.12 apply to every delivery."), [])

    def test_in_the_demo_itt_a_table_and_a_continuation_are_read(self):
        # the demo ITT is read as a document (tools/tender_document.py): a captioned table and an unnumbered paragraph
        # after 4.11 were container_type only, their 5 t and 26 t silent
        text = ITT.replace("4.12 Insurance:", "Table 4-1 Container limits\n\n| Item | Max gross mass (t) |\n|---|---|\n"
                                              "| Loaded 40HQ container | 5 |\n\nEach 40HQ shall not exceed 26 t.\n\n4.12 Insurance:")
        found = clauses(text, "itt.md")
        mass = {c["cite"]: c["limits_kg"] for c in found if "gross_mass" in c["kinds"]}
        self.assertEqual(mass, {"Clause 4.9": [20000.0], "Table 4-1, row 1": [5000.0], "Clause 4.11": [26000.0]})
        self.assertFalse([c for c in found if c["text"] == "Table 4-1 Container limits"])     # the caption is no requirement

    def test_a_130_kB_tender_is_read_in_under_5_s(self):
        # _subject re-read the whole sentence before every figure: a 130 kB clause with no sentence break took 152-258 s
        # on 923ed38, so an upload outlived the 60 s tool timeout and kept its worker busy (429 for minutes). CPU time of
        # this process, so a busy machine does not fail it
        import time

        clauses("4.9 warm up: 20 t per container.")
        run_on = "4.9 " + " ".join(f"the loaded weight of crate {i} in container {i} is limited to {i % 30 + 1} t and"
                                   for i in range(1, 4000))
        body = ITT.split("SECTION 4", 1)[1]
        document = ITT.split("SECTION 4", 1)[0] + "".join(f"SECTION {n}" + body.replace("4.", f"{n}.") for n in range(4, 80))
        table = "SECTION 4 LOGISTICS\n\nTable 4-1 Limits\n\n| Ref | Item | Max gross mass (t) |\n|---|---|---|\n" + "\n".join(
            f"| 4.{i} | Loaded 40HQ container type {i} | {i % 30 + 1} |" for i in range(1, 3000))
        for name, text in (("one clause, no sentence break", run_on), ("a document of many clauses", document),
                           ("one long table", table)):
            text = text[:130_000]
            with self.subTest(name):
                self.assertGreaterEqual(len(text), 128_000)
                start = time.process_time()
                found = clauses(text, "big.md")
                took = time.process_time() - start
                self.assertTrue(found)
                self.assertLess(took, 5.0, f"{name}: {took:.1f} s")

    def test_clauses_are_cited_the_way_the_tender_writes_them(self):
        def cite(text, kind, source="itt.md"):
            return next(c["cite"] for c in clauses(text, source) if kind in c["kinds"])

        self.assertEqual(cite("4.9 Container limits\n(a) The gross mass of each loaded container shall not exceed 20,000 kg including tare.\n"
                              "(b) Containers shall be 40HQ.", "gross_mass"), "Clause 4.9(a)")
        self.assertEqual(cite("4.9 Container limits\n(a) Gross mass per container 20 t.\n(b) Containers shall be 40HQ.", "container_type"),
                         "Clause 4.9(b)")
        self.assertEqual(cite("Part C Clause 12 - Max. payload per container 18 tonnes.", "gross_mass"), "Part C Clause 12")
        self.assertEqual(cite("Part C Clause 12.3(b) Loaded containers shall not exceed 28 t VGM.", "gross_mass"), "Part C Clause 12.3(b)")
        self.assertEqual(cite("Clause 12.3(b) Loaded containers shall not exceed 28 t VGM.", "gross_mass"), "Clause 12.3(b)")
        table = ("Table 4-1 Logistics requirements\n\n| Clause | Item | Requirement |\n|---|---|---|\n| 4.8 | Container type | 40ft HC |\n"
                 "| 4.9 | Max. gross mass per container | 25 t |\n| 4.10 | Lashing | CTU Code 2014 |")
        self.assertEqual([(c["cite"], c["kinds"]) for c in clauses(table)],
                         [("Table 4-1, row 4.8", ["container_type"]), ("Table 4-1, row 4.9", ["gross_mass"]),
                          ("Table 4-1, row 4.10", ["securing"])])
        self.assertEqual(cite("SECTION 4 LOGISTICS\n\nThe gross weight of each container shall not exceed 20 t including tare.",
                              "gross_mass", "tender.md"), 'the paragraph "The gross weight of each container shall not..."')
        self.assertEqual(cite("SECTION 4 LOGISTICS\n\n(a) Containers: 40' HC only.", "container_type", "tender.md"),
                         'item (a) "Containers: 40\' HC only."')

    def test_a_chinese_delivery_sequence_is_read(self):
        for text in ("4.11 到货顺序须与安装进度一致，由低层到高层。", "4.11 幕墙板块的进场次序应符合经批准的安装顺序。",
                     "4.11 货物按楼层顺序分批交货。"):
            kinds = [k for c in clauses(text) for k in c["kinds"]]
            self.assertIn("delivery_sequence", kinds, text)
        for text in ("4.12 货物须附装箱单和合格证。", "4.13 每个集装箱毛重不得超过20吨。"):
            self.assertNotIn("delivery_sequence", [k for c in clauses(text) for k in c["kinds"]], text)

    def test_new_kinds_and_spelt_out_types(self):
        from packing_assistant.tender_packing_link import container_decision

        plan = clauses("4.14 The Subcontractor shall submit a packing and logistics plan for the Main Contractor's approval not later "
                       "than 14 days prior to the first delivery.")
        self.assertEqual(plan[0]["kinds"], ["logistics_plan_submission"])
        access = clauses("4.15 Site access is restricted to vehicles not exceeding 12.2 m in length. No deliveries between 10 pm and 7 am.")
        self.assertEqual(access[0]["kinds"], ["site_access"])
        self.assertFalse(access[0].get("limits_kg"))
        gp = clauses("4.8 Panels shall be shipped in 40' general purpose containers.")
        self.assertEqual(container_decision(gp, known=["20GP", "40GP", "40HQ"])["type"], "40GP")
        option = clauses("4.8 Containers shall be either 40ft general purpose or 40ft high cube at the Subcontractor's option.")
        decision = container_decision(option, known=["20GP", "40GP", "40HQ"])
        self.assertIsNone(decision["type"])                      # several types allowed: a person's choice
        self.assertIn("40GP, 40HQ", decision["reason"])
        # the "not" of a mass limit refuses no container type
        payload = clauses("4.9 The payload of each 40HQ shall not exceed 22 tonnes.")
        self.assertEqual(container_decision(payload, known=["40HQ"])["type"], "40HQ")


class FirstUsers(unittest.TestCase):
    """What the first three users of the trial pack met (24 Dec 2026): T = tender coordinator in Singapore, C = logistics
    desk in China. Each case stands next to one that must read as before."""

    def one(self, text):
        found = clauses(text)
        self.assertEqual(len(found), 1, found)
        return found[0]

    def types(self, text):
        c = self.one(text)
        return c["allowed"], c["sizes"], c["refused"], c["by_leave"]

    def test_t5_every_size_of_a_list_is_read(self):
        both = ["20 ft", "40 ft"]
        for text in ("4.8 Panels shall be delivered in 20' or 40' containers.", "4.8 Panels in 20\u2019 or 40\u2019 containers.",
                     "4.8 Panels in 20'/40' containers.", "4.8 Use 20ft and 40ft containers.", "4.8 Use 20 ft. or 40 ft. containers.",
                     "4.8 Use 20- or 40-foot shipping containers.", "4.8 Container size: 20ft / 40ft.", "4.8 采用20尺或40尺柜。",
                     "4.8 应使用20/40尺集装箱。"):
            with self.subTest(text=text):
                self.assertEqual(self.types(text), ([], both, [], []))
        self.assertEqual(self.types("4.8 Use 40' HC containers; 20' containers are not accepted."), (["40HQ"], [], ["20 ft"], []))
        self.assertEqual(self.types("4.8 Use 20' or 40' HC containers."), (["40HQ"], ["20 ft"], [], []))
        # as before: one size, and a count of containers is no size
        self.assertEqual(self.types("4.8 Use 40-foot containers."), ([], ["40 ft"], [], []))
        self.assertFalse([c for c in clauses("4.8 The Subcontractor shall load 20 or 40 containers of panels.") if "container_type" in c["kinds"]])

    def test_t5_t11_a_size_offers_its_general_purpose_type_and_a_person_chooses(self):
        from packing_assistant.tender_packing_link import container_decision

        found = clauses("3.2.4 Panels shall be delivered in 20' or 40' containers.")
        known = ["20GP", "40GP", "40HQ", "45HQ"]
        open_ = container_decision(found, known)
        self.assertIsNone(open_["type"])
        self.assertEqual(open_["reason"], "Clause 3.2.4 names 20 ft and 40 ft containers. The tender allows more than one container type. "
                                          "Choose one in the Container type box and press the button again.")
        self.assertEqual([container_decision(found, known, code)["clause"] for code in ("20GP", "40GP", "40HQ", "45HQ")],
                         ["3.2.4", "3.2.4", None, None])           # 40 ft does not say that a high cube is accepted
        # "40' high cube" and then "each 40' container" is one type
        same = clauses("4.8 Panels shall be shipped in 40' high cube containers.\n4.9 Each 40' container shall be sealed.")
        self.assertEqual(container_decision(same, known)["type"], "40HQ")

    def test_t9_types_that_need_approval_are_not_offered(self):
        from packing_assistant.tender_packing_link import container_decision

        text = ("3.2.4 Panels shall be delivered in 40' high cube containers. Open-top or flat rack containers may be used only with the "
                "prior written approval of the Main Contractor.")
        self.assertEqual(self.types(text), (["40HQ"], [], [], ["FR", "OT"]))
        self.assertEqual(container_decision(clauses(text), ["40HQ"])["type"], "40HQ")
        self.assertNotIn("handling", self.one(text)["kinds"])           # a flat rack is a container, not a steel rack
        self.assertEqual(self.types("4.8 应采用40尺高柜；开顶柜未经总包单位书面同意不得使用。"), (["40HQ"], [], [], ["OT"]))
        # an approval of something else needs no permission for the type; a plain option stays an option
        self.assertEqual(self.types("4.8 Containers shall be 40HQ, subject to the approval of the packing plan."), (["40HQ"], [], [], []))
        self.assertEqual(self.types("4.8 Containers shall be 40GP or 40HQ."), (["40GP", "40HQ"], [], [], []))

    def test_t9_the_words_are_the_clause_s_own(self):
        cases = {
            "3.2.3 Panels shall be packed vertically in purpose-made steel stillages and covered with a protective film.":
                ["purpose-made steel stillages", "upright transport", "protective film"],
            "4.7 Panels shall be transported upright on steel A-frame stillages with the glass faces protected; panels shall not be stacked.":
                ["steel A-frame stillages", "upright transport", "no stacking", "face protection"],
            "4.7 Units shall travel on returnable steel racks, and nothing shall be placed on top of them.": ["returnable steel racks", "no stacking"],
            "4.7 Crates may be stacked two high in the container.": ["stacking rules"],
            "4.7 Panels shall be packed upright and shall not be laid flat.": ["upright transport", "not laid flat"],
        }
        for text, words in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.one(text)["unmodelled"], words)
        # the subject after the figure is the limit's: "2.5 tonnes per stillage" is no limit per crane lift
        table = "Appendix C Limits\n\n| Item | Subject | Requirement |\n|---|---|---|\n| 8 | Tower crane | Maximum 2.5 tonnes per stillage |"
        self.assertEqual(self.one(table)["package_pairs"], [("stillage", 2500.0)])
        self.assertEqual(self.one("4.9 The tower crane lifts a maximum of 5 tonnes.")["package_pairs"], [("lift", 5000.0)])
        self.assertEqual(clauses("4.7 Vertical hoisting of panels is by the Main Contractor."), [])

    def test_t9_hours_notice_just_in_time_and_storage(self):
        hours = self.one("3.2.6 Deliveries are allowed between 9.30 am and 4.30 pm on weekdays and between 9.30 am and 12.30 pm on Saturdays. "
                         "No deliveries on Sundays and public holidays.")
        self.assertEqual(hours["access_terms"], ["delivery hours between 9.30 am and 4.30 pm on weekdays",
                                                 "delivery hours between 9.30 am and 12.30 pm on Saturdays",
                                                 "no deliveries on Sundays and public holidays"])
        for said in ("Mon to Fri 9.30 am to 4.30 pm", "9.30 am to 4.30 pm (Mon-Fri)", "Mondays to Fridays: 0930 hrs to 1630 hrs"):
            with self.subTest(said=said):
                self.assertEqual(self.one(f"3.2.6 Deliveries: {said}.")["access_terms"], [f"delivery hours {said.rstrip(')')}"])
        self.assertEqual(self.one("3.2.5 Crates are lifted by the tower crane at the unloading bay.")["access_terms"], ["unloading bay"])
        notice = self.one("3.2.7 The Subcontractor shall give three working days' notice of each delivery through the booking system; deliveries "
                          "are just-in-time.")
        self.assertEqual((notice["notice_terms"], notice["sequence_terms"]), (["three working days' notice", "booking system"], ["just-in-time"]))
        store = self.one("3.2.2 There is no storage on Site. The Subcontractor shall provide an off-site yard for two weeks' stock.")
        self.assertEqual(store["kinds"], ["storage"])
        self.assertIn("off-site yard for two weeks' stock", store["storage_text"])
        # a notice that is no delivery's, a scale, and clause numbers are none of this
        for text in ("9.1 Either party may terminate the Subcontract by giving 14 days' notice.", "4.5 Shop drawings at scales 1:50 to 1:20.",
                     "4.13 Clauses 4.10 to 4.12 apply to every delivery.", "9.2 No storage of flammable liquids on site."):
            with self.subTest(text=text):
                self.assertEqual(clauses(text), [])

    def test_c4_a_paragraph_inherits_its_heading(self):
        text = "4.2.1 单元板块应采用钢制A字架竖直放置，玻璃面应贴膜保护，板块之间垫橡胶条，不得叠放。"
        words = ["A-frames (A字架)", "upright transport", "no stacking", "protective film", "padding / edge protection"]
        self.assertEqual(self.one("4.2 包装要求\n\n" + text)["unmodelled"], words)
        self.assertEqual(self.one(text)["unmodelled"], words)
        for said, label in (("板块应竖直放置", "upright transport"), ("板块应立式放置", "upright transport"), ("板块应直立放置", "upright transport"),
                            ("玻璃面应贴膜", "protective film"), ("板块不得平放", "not laid flat"), ("应采用A型架", "A-frames (A型架)")):
            with self.subTest(said=said):
                self.assertEqual(self.one(f"4.2 包装要求\n4.2.1 {said}")["unmodelled"], [label])
        # the heading ends where the next one begins, and packing the BID is no logistics
        self.assertEqual(clauses("4.2 包装要求\n4.3 安装要求\n4.3.1 板块安装后应竖直。"), [])
        self.assertEqual(clauses("3.1 Submission and delivery of tenders\n(a) The envelope shall stand upright."), [])

    def test_c4_what_the_logistics_chapter_says_and_nothing_used_is_listed(self):
        from packing_assistant.tender_packing_link import logistics_clauses

        text = ("SECTION 3 CONDITIONS\n3.2 Packing, Transport and Delivery to Site\n3.2.1 The Subcontractor shall keep the gate clean.\n"
                "3.2.2 Panels shall be packed upright.\n3.3 Payment\n3.3.1 Payment is monthly.")
        padding = "\n\nSECTION 9 GENERAL\n" + "\n".join(f"9.{i} General words about nothing that matters to a delivery, item {i}." for i in range(150))
        for name, tender in (("short text", text), ("document", text + padding)):
            with self.subTest(name):
                left = []
                found = logistics_clauses(tender, "itt.docx", not_used=left)
                self.assertEqual([c["clause"] for c in found], ["3.2.2"])
                self.assertEqual([(c["cite"], c["text"]) for c in left], [("Clause 3.2.1", "3.2.1 The Subcontractor shall keep the gate clean.")])
                self.assertIn("Packing, Transport and Delivery to Site", left[0]["heading"])
        for title in ("Wind loading", "Vertical transportation", "Air handling units"):          # no logistics chapters
            left = []
            logistics_clauses(f"4.2 {title}\n4.2.1 The Subcontractor shall submit calculations.", not_used=left)
            self.assertEqual(left, [], title)
        left = []
        logistics_clauses(ITT, "itt.md", not_used=left)
        self.assertEqual(left, [])                  # the demo's section 4 is a facade specification, no logistics chapter

    def test_c5_chinese_container_names(self):
        for said, code in (("40尺高柜", "40HQ"), ("40英尺高柜", "40HQ"), ("40英尺高箱", "40HQ"), ("40尺集装箱（高柜）", "40HQ"), ("四十尺高柜", "40HQ"),
                           ("45尺高柜", "45HQ"), ("20尺平柜", "20GP"), ("40尺普柜", "40GP"), ("20尺标准柜", "20GP"), ("40尺开顶柜", "40OT")):
            with self.subTest(said=said):
                self.assertEqual(self.types(f"4.3.1 柜型：采用{said}。"), ([code], [], [], []))
        self.assertEqual(self.types("4.3.1 柜型：20尺。"), ([], ["20 ft"], [], []))
        self.assertEqual(self.types("4.3.1 采用45尺柜运输。"), ([], ["45 ft"], [], []))
        self.assertFalse([c for c in clauses("4.3.1 本批货物共需20个标准柜。") if c.get("allowed")])

    def test_c8_entry_times_and_notice_in_chinese(self):
        for text, terms in (("4.6 进场时间：运输车辆仅可于每日22:00至次日06:00进入工地，每批到货应提前48小时书面通知总包单位。",
                             ["delivery hours 每日22:00至次日06:00", "提前48小时书面通知"]),
                            ("4.6 进场时间：每日22:00至次日06:00。", ["delivery hours 每日22:00至次日06:00"]),
                            ("4.6 车辆进场时间为夜间22点至次日6点。", ["车辆进场", "delivery hours 夜间22点至次日6点"]),
                            ("4.6 卸货时间由总包单位安排。", ["卸货时间"]), ("4.6 市区道路白天限行。", ["限行"])):
            with self.subTest(text=text):
                found = self.one(text)
                self.assertIn("site_access", found["kinds"])
                self.assertEqual(found["access_terms"], terms)
        self.assertEqual(clauses("4.6 施工人员进场时间以开工令为准。"), [])

    def test_c9_more_ways_to_write_a_limit(self):
        for said, kg in (("单柜载重不得大于22吨", 22000), ("每个货柜重量控制在二十二吨以内", 22000), ("每个集装箱总重不宜超过22吨", 22000),
                         ("每个集装箱总重不高于二十二点五吨", 22500), ("单柜总重不得超过两万二千公斤", 22000), ("每个货柜毛重不大于2.2万公斤", 22000),
                         ("每个集装箱总重不得超过二十二吨（22吨）", 22000), ("每个货柜毛重不得超过十二吨半", 12500)):
            with self.subTest(said=said):
                found = self.one(f"4.3.2 {said}。")
                self.assertEqual((found["kinds"], found["limits_kg"]), (["gross_mass"], [float(kg)]))
        self.assertEqual(self.one("4.3.3 每件重量不高于两吨半。")["package_limits_kg"], [2500.0])
        # what the limit is about, by its own name: with the space Chinese typography puts after a letter it was "package"
        for said, noun in (("每个 A 字架装板后的总重", "A-frame"), ("每个A字架的总重", "A-frame"), ("每架总重", "frame"), ("每个包装箱（含箱体）总重", "crate"),
                           ("每个木箱总重", "crate"), ("单个包装件重量", "package")):
            with self.subTest(said=said):
                self.assertEqual(self.one(f"4.1.2 {said}不得超过 2.5 吨。")["package_pairs"], [(noun, 2500.0)])
        # a lower bound, "tens of tonnes" and a plain 以下 are no limit
        for text in ("4.3.2 每个集装箱装载不得低于二十吨。", "4.3.2 每个集装箱可装载数十吨。", "4.3.2 每个集装箱应满足以下要求：自重二吨。"):
            with self.subTest(text=text):
                self.assertFalse([c for c in clauses(text) if c.get("limits_kg")])

    def test_the_most_panels_a_frame_may_hold(self):
        # the count of containers rests on the panels in one stillage: a clause that names the most is no matter of taste
        from packing_assistant.tender_packing_link import most_panels

        for said, most in (("Panels shall be packed vertically in steel stillages with no more than 2 panels per stillage.", 2),
                           ("Each A-frame shall carry a maximum of four panels.", 4), ("Stillages: max. 2 panels each, upright.", 2),
                           ("Not more than 6 nos. of panels shall be loaded on each stillage.", 6),
                           ("Every loaded steel stillage shall hold not more than three (3) unitised panels.", 3),
                           ("每个 A 字架最多放置 2 块板块，竖直放置。", 2), ("每架不得超过 4 块。", 4), ("每个A字架上的板块应控制在六块以内。", 6)):
            with self.subTest(said=said):
                found = self.one("4.7 " + said)
                self.assertEqual((found["max_panels"], "handling" in found["kinds"]), (most, True))
        for said in ("A maximum of 20 panels shall be loaded in each container.", "No more than 2 stillages per truck.", "At least 2 panels per stillage.",
                     "Each stillage shall not exceed 2.5 tonnes.", "No more than 6 panels per floor per day, delivered on stillages.",
                     "每个集装箱装载板块不得超过 24 块。", "每个 A 字架装板后的总重不得超过 2.5 吨。", "每批到货不超过 4 个架，每车 6 块。"):
            with self.subTest(said=said):
                self.assertIsNone(most_panels("4.7 " + said))

    def test_c11_items_are_cited_under_their_clause(self):
        def cites(text):
            return [c["cite"] for c in clauses(text)]

        items = "4.4 装柜作业应满足下列要求：\n\n（1）木箱须经熏蒸处理；\n\n（5）货物应绑扎牢固"
        self.assertEqual(cites(items), ["Clause 4.4 (1)", "Clause 4.4 (5)"])
        padding = "\n\n第九章 其他\n\n" + "\n".join(f"9.{i} 与本项目有关的一般说明文字，编号为{i}。" for i in range(500))
        self.assertEqual(cites("第四章 运输\n\n" + items + padding), ["Clause 4.4 (1)", "Clause 4.4 (5)"])      # read as a document too
        self.assertEqual(cites("4.4 装柜要求：\n①货物应绑扎牢固。\n②板块不得叠放。"), ["Clause 4.4 ①", "Clause 4.4 ②"])
        self.assertEqual(cites("第五条 包装\n（二）货物应绑扎牢固。\n第六条 板块运输时不得叠放。"), ["第五条 (二)", "第六条"])
        self.assertEqual(cites("第四章 运输\n（5）货物应绑扎牢固。"), ["第四章 (5)"])
        self.assertEqual(cites("运输\n\n货物应绑扎牢固，防止运输途中移动，并由专人检查。"), ['the paragraph "货物应绑扎牢固，防止运输途中移动，并..."'])
        # a new list number is not "(a)" of the clause before it
        self.assertEqual(cites("4.9 The site is clean.\n5. Delivery\n(a) Panels shall be delivered upright."), ["item 5(a)"])
        # "3." after 2.'s own 1. and 2. may be either's: no number is guessed
        self.assertEqual(cites("2. Delivery\n1. Panels shall be packed upright.\n2. Crates shall not be stacked.\n3. Containers shall be lashed."),
                         ["item 2, item 1", "item 2, item 2", 'item 3 "Containers shall be lashed."'])
        # as before
        self.assertEqual(cites("4.9 Limits\n(a) Gross mass per container 20 t."), ["Clause 4.9(a)"])
        self.assertEqual(cites("4.3.1 每个集装箱毛重不得超过20吨。"), ["Clause 4.3.1"])

    def test_c18_a_bare_heading_is_no_requirement(self):
        self.assertEqual([c["clause"] for c in clauses("4.3 集装箱运输\n4.3.1 每个集装箱毛重不得超过20吨。")], ["4.3.1"])
        self.assertEqual([c["clause"] for c in clauses("4.9 Container limits\n(a) Gross mass per container 20 t.")], ["4.9(a)"])
        # a short line that asks for something is one, with clauses under it or not
        self.assertEqual([c["clause"] for c in clauses("4.9 No stacking in containers\n4.9.1 Panels shall be upright in transit.")], ["4.9", "4.9.1"])
        self.assertEqual([c["clause"] for c in clauses("4.8 40HQ containers\n4.8.1 Panels shall be upright in transit.")], ["4.8", "4.8.1"])

    def test_the_new_patterns_stay_fast(self):
        import time

        n = 130_000
        for name, text in (("hours", "4.6 deliver " + "08:00 - " * (n // 8)), ("days", "4.6 deliver 9 am to 5 pm on " + "monday, " * (n // 8)),
                           ("spaces", "4.6 deliver" + " " * n + "x"), ("sizes", "4.8 container " + "20' or 40' / " * (n // 13)),
                           ("chinese run-on", ("4.2 包装 " + "每日22:00至次日06:00提前48小时书面通知每件重量不得大于二十二吨，" * 4000)[:n // 3]),
                           ("numerals", "4.2 包装重量" + "一" * (n // 3)), ("items", "4.4 包装要求：\n" + "（3）板块应竖直放置\n" * 4000)):
            with self.subTest(name):
                start = time.process_time()
                clauses(text, "big.md")
                self.assertLess(time.process_time() - start, 5.0)


class WordNumbers(unittest.TestCase):
    def test_t6_a_tab_or_a_line_break_after_the_clause_number(self):
        from packing_assistant.tools.tender_ingest import decode_file, docx_text

        def para(*runs):
            # the tab STOPS in the paragraph properties are no characters
            return ('<w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs></w:pPr>'
                    + "".join(f"<w:r>{r}</w:r>" for r in runs) + "</w:p>")

        def word(text):
            return f'<w:t xml:space="preserve">{escape(text)}</w:t>'

        body = (para(word("3.2"), "<w:tab/>", word("Packing and Delivery")) + para(word("3.2.4"), "<w:tab/>", word("Panels shall be in 40HQ containers."))
                + para(word("3.2.5") + "<w:br/>" + word("Gross mass per container: max. 24 tonnes."))
                + para(word("3.2.6 Panels shall be packed upright.") + "<w:br/>" + word("3.2.7 Crates shall not be stacked.") + "<w:br/>" + word("They stay dry."))
                + "<w:tbl><w:tr><w:tc>" + para(word("Item")) + "</w:tc><w:tc>" + para(word("Limit")) + "</w:tc></w:tr><w:tr><w:tc>" + para(word("8"))
                + "</w:tc><w:tc>" + para(word("Each stillage") + "<w:br/>" + word("max. 2.5 tonnes")) + "</w:tc></w:tr></w:tbl>"
                + para(word("3.2.8  Containers shall be lashed.")))
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("[Content_Types].xml", CT)
            z.writestr("_rels/.rels", RELS)
            z.writestr("word/document.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body>{body}</w:body></w:document>')
        text = docx_text(out.getvalue(), 60_000)
        self.assertEqual([line for line in text.splitlines() if line and "|" not in line],
                         ["3.2 Packing and Delivery", "3.2.4 Panels shall be in 40HQ containers.", "3.2.5 Gross mass per container: max. 24 tonnes.",
                          "3.2.6 Panels shall be packed upright.", "3.2.7 Crates shall not be stacked. They stay dry.", "3.2.8  Containers shall be lashed."])
        self.assertIn("Each stillage max. 2.5 tonnes", text)
        self.assertEqual([c["clause"] for c in clauses(text, "itt.docx") if not c["context"]], ["3.2.4", "3.2.5", "3.2.6", "3.2.7", "3.2.8"])
        self.assertIn("3.2.4 Panels shall be in 40HQ containers.", decode_file("itt.docx", out.getvalue())["text"].splitlines())
        # and it is the reader the link uses
        from packing_assistant.tender_packing_link import _read_tender

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "itt.docx").write_bytes(out.getvalue())
            with patch("packing_assistant.office_job._resolve_job_file", lambda path: path):        # the job folder's guard: other tests
                self.assertEqual(_read_tender(Path(tmp) / "itt.docx"), text)

    def test_start_override_and_export_read_back(self):
        from packing_assistant.office_job import _read_docx_text
        from packing_assistant.word_export import markdown_docx_bytes

        with tempfile.TemporaryDirectory() as tmp:
            auto = Path(tmp) / "itt_autonum.docx"
            auto.write_bytes(autonum_docx(ITT))
            text = _read_docx_text(auto, 60_000)
            self.assertIn("4.9 Container gross mass", text)
            self.assertEqual([c["clause"] for c in clauses(text, auto.name)], ["4.7", "4.8", "4.9", "4.10", "4.11"])
            exported = Path(tmp) / "exported.docx"
            exported.write_bytes(markdown_docx_bytes("Steps\n\n3. Pack the panels\n4. Load the containers\n\n1. Sign the VGM\n"))
            lines = [line for line in _read_docx_text(exported, 10_000).splitlines() if line.strip()]
            self.assertEqual(lines, ["Steps", "3. Pack the panels", "4. Load the containers", "1. Sign the VGM"])
            itt = Path(tmp) / "itt_export.docx"
            itt.write_bytes(markdown_docx_bytes(ITT))
            self.assertEqual([c["clause"] for c in clauses(_read_docx_text(itt, 60_000), itt.name)], ["4.7", "4.8", "4.9", "4.10", "4.11"])


class Linked(unittest.TestCase):
    """run_link on SYNTHETIC variants of the demo ITT with the demo panel list."""

    @classmethod
    def setUpClass(cls):
        from packing_assistant.runtime import workspace

        cls.tmp = tempfile.TemporaryDirectory(prefix="tender-link-clauses-")
        cls.job = Path(cls.tmp.name).resolve() / "job"
        cls.job.mkdir(parents=True)
        shutil.copyfile(FIXTURES / "facade_panels.xlsx", cls.job / "facade_panels.xlsx")
        (cls.job / "itt.md").write_text(ITT, encoding="utf-8")
        (cls.job / "itt_autonum.docx").write_bytes(autonum_docx(ITT))
        variants = {
            "itt_rephrased.md": ITT.replace(MASS_CLAUSE, "4.9 Container weight: the loaded container weight including tare shall not exceed "
                                                         "6 tonnes to suit the site hoist."),
            "itt_unreadable.md": ITT.replace(MASS_CLAUSE, "4.9 Container limits: loaded containers shall comply with the weight "
                                                          "restrictions of the site hoist and the road haulage permit."),
            "itt_paraphrased.md": ITT.replace(MASS_CLAUSE, "4.9 No single loaded container arriving at the gate may weigh more than 6 "
                                                           "tonnes all-in, box included.")
                                     .replace(SECURING_CLAUSE, "4.10 Loads shall be restrained inside each container so that they "
                                                               "cannot shift in transit."),
            "itt_stillage.md": ITT.replace(MASS_CLAUSE, MASS_CLAUSE + "\n\n4.13 Maximum weight per stillage (loaded): 1.5 t."),
            "itt_no_mass.md": ITT.replace(MASS_CLAUSE + "\n", "").replace(SECURING_CLAUSE + "\n", ""),
            "itt_new_kinds.md": ITT.replace("4.12 Insurance:", "4.13 The Subcontractor shall submit a packing and logistics plan for "
                                            "the Main Contractor's approval not later than 14 days prior to the first delivery.\n\n"
                                            "4.14 Site access is restricted to vehicles not exceeding 12.2 m in length. No deliveries "
                                            "between 10 pm and 7 am.\n\n4.12 Insurance:"),
            "itt_lettered.md": ITT.replace(MASS_CLAUSE, "4.9 Container limits\n\n(a) The gross mass of each loaded container shall not "
                                                        "exceed 20,000 kg including the container tare."),
            # round 3: a limit on the panels in each container; a continuation paragraph that the document reads as 4.9;
            # a limit in pounds
            "itt_frame_limit.md": ITT + "\n\n4.12 Each loaded A-frame shall not exceed 2.5 tonnes.\n",
            "itt_frame_limit_and_more.md": ITT + "\n\n4.12 Each loaded A-frame shall not exceed 2.5 tonnes and shall be fumigated.\n",
            "itt_panels_9t.md": ITT.replace(MASS_CLAUSE, "4.9 The total mass of panels in each container shall not exceed 9 t."),
            "itt_panels_5t.md": ITT.replace(MASS_CLAUSE, "4.9 The total mass of panels in each container shall not exceed 5 t."),
            "itt_continuation.md": ITT.replace(MASS_CLAUSE, MASS_CLAUSE + "\n\nAll loaded containers shall not exceed 24 tonnes "
                                                                          "gross including tare."),
            "itt_lbs.md": ITT.replace(MASS_CLAUSE, "4.9 Containers: the maximum permissible weight is 44,000 lbs gross per container."),
        }
        shutil.copyfile(FIXTURES / "facade_panels_rev_b.xlsx", cls.job / "facade_panels_rev_b.xlsx")
        for name, text in variants.items():
            assert text != ITT, name
            (cls.job / name).write_text(text, encoding="utf-8")
        cls.cwd = Path.cwd()
        home = patch.object(Path, "home", return_value=Path(cls.tmp.name) / "no-home")
        home.start()
        cls.addClassCleanup(home.stop)
        os.chdir(cls.job)
        workspace.activate(cls.job)
        cls.runs = {}

    @classmethod
    def tearDownClass(cls):
        from packing_assistant.runtime import workspace

        workspace.deactivate()
        os.chdir(cls.cwd)
        cls.tmp.cleanup()

    def link(self, tender: str):
        from packing_assistant.tender_packing_link import run_link

        if tender not in self.runs:
            self.runs[tender] = run_link(str(self.job / tender), str(self.job / "facade_panels.xlsx"))
        return self.runs[tender]

    def statements(self, tender: str, kind: str):
        return [s for s in self.link(tender)["statements"] if s["kind"] == kind]

    def test_demo_story_is_unchanged(self):
        out = self.link("itt.md")
        self.assertEqual([(s["id"], s["kind"], s["clause"], s["status"]) for s in out["statements"]],
                         [("S1", "container_type", "4.8", "covered"), ("S2", "containers_used", "4.8", "partial"),
                          ("S3", "gross_mass", "4.9", "partial"), ("S4", "securing", "4.10", "human_required"),
                          ("S5", "handling", "4.7", "human_required"), ("S6", "crate_structure", "4.7", "human_required"),
                          ("S7", "delivery_sequence", "4.11", "human_required")])
        self.assertEqual(out["statements"][2]["figures"]["limit_kg"], 20000.0)
        self.assertIn("5 logistics clauses, 7 statements", out["reply"])

    def test_word_autonumbered_tender_cites_the_right_clauses(self):
        out = self.link("itt_autonum.docx")
        self.assertEqual([s["clause"] for s in out["statements"]], ["4.8", "4.8", "4.9", "4.10", "4.7", "4.7", "4.11"])
        self.assertEqual(out["record"]["container"]["reason"], "Container type 40HQ taken from Clause 4.8.")

    def test_a_rephrased_limit_is_read_and_checked(self):
        (mass,) = self.statements("itt_rephrased.md", "gross_mass")
        # read as a limit on the loaded container: kept, with one stillage in each container
        self.assertEqual((mass["clause"], mass["figures"]["limit_kg"], mass["status"]), ("4.9", 6000.0, "partial"))
        self.assertEqual(mass["figures"]["max_gross_kg"], 5670.0)

    def test_an_unreadable_limit_goes_to_a_person_quoted(self):
        out = self.link("itt_unreadable.md")
        (row,) = self.statements("itt_unreadable.md", "unplaced")
        self.assertEqual((row["clause"], row["status"], row["owner"]), ("4.9", "human_required", "logistics"))
        self.assertIn("limit/requirement not placed — Clause 4.9: \"4.9 Container limits: loaded containers shall comply", row["text"])
        (missing,) = self.statements("itt_unreadable.md", "gross_mass")
        self.assertIsNone(missing["clause"])
        self.assertEqual(missing["status"], "human_required")
        self.assertIn("no gross-mass limit per loaded container was recognised", missing["text"])
        self.assertIn("see also Clause 4.9", missing["text"])
        report = next(d["text"] for d in out["deliverables"] if d["name"] == "tender-packing-link.md")
        self.assertIn("Clause 4.9 (unplaced)", report)
        self.assertFalse([s for s in out["statements"] if s["status"] == "covered" and s["kind"] == "gross_mass"])

    def test_paraphrased_mass_and_securing_are_not_lost(self):
        (mass,) = self.statements("itt_paraphrased.md", "gross_mass")
        self.assertEqual((mass["figures"]["limit_kg"], mass["figures"]["limit_basis"], mass["status"]), (6000.0, "gross", "partial"))
        (securing,) = self.statements("itt_paraphrased.md", "securing")
        self.assertEqual((securing["clause"], securing["status"]), ("4.10", "human_required"))

    def test_a_stillage_limit_is_its_own_row_not_the_container_limit(self):
        (mass,) = self.statements("itt_stillage.md", "gross_mass")
        self.assertEqual((mass["clause"], mass["figures"]["limit_kg"], mass["status"]), ("4.9", 20000.0, "partial"))
        (package,) = self.statements("itt_stillage.md", "per_package_limit")
        self.assertEqual((package["status"], package["owner"], package["figures"]["limit_kg"], package["figures"]["limit_per"]),
                         ("human_required", "packing designer", 1500.0, "stillage"))
        self.assertIn("not per container", package["text"])
        self.assertNotIn("1,500 kg", mass["text"])

    def test_no_mass_and_no_securing_clause_is_said_so(self):
        out = self.link("itt_no_mass.md")
        rows = {s["kind"]: s for s in out["statements"] if s["clause"] is None}
        self.assertEqual(set(rows), {"gross_mass", "securing"})
        self.assertIn("11,010 kg gross", rows["gross_mass"]["text"])
        self.assertIn("no cargo securing / lashing clause was recognised", rows["securing"]["text"])
        self.assertTrue(all(r["status"] == "human_required" for r in rows.values()))

    def test_plan_submission_and_site_access(self):
        (plan,) = self.statements("itt_new_kinds.md", "logistics_plan_submission")
        self.assertEqual((plan["clause"], plan["status"], plan["figures"]["plan_file"]), ("4.13", "partial", "pack-plan.json"))
        self.assertEqual(plan["figures"]["plan_sha256"], self.link("itt_new_kinds.md")["record"]["inputs"]["plan"]["sha256"])
        (access,) = self.statements("itt_new_kinds.md", "site_access")
        self.assertEqual((access["clause"], access["status"], access["owner"]), ("4.14", "human_required", "project manager"))

    def test_a_limit_on_the_panels_in_each_container_is_checked_per_container(self):
        # 923ed38: this limit was read as one per PANEL, "not compared with any container's gross mass", while the heaviest
        # container was above it. Now it is the container's limit. The clause does not say whether the tare counts, so the
        # plan keeps the stricter reading: 2 stillages (3,560 kg) and the empty container (3,890 kg) are within 9,000 kg
        (mass,) = self.statements("itt_panels_9t.md", "gross_mass")
        self.assertEqual((mass["clause"], mass["figures"]["limit_kg"], mass["status"], mass["figures"]["max_gross_kg"]), ("4.9", 9000.0, "partial", 7450.0))
        self.assertIn("the stricter reading, because the clause does not say", mass["text"])
        self.assertFalse(self.statements("itt_panels_9t.md", "per_package_limit"))
        # where the stricter reading cannot be kept (one stillage of 1,780 kg and the tare are 5,670 kg), a person decides
        import openpyxl
        from packing_assistant.tender_packing_link import run_link

        wb = openpyxl.load_workbook(self.job / "facade_panels.xlsx")
        ws = wb["materials"]
        ws.delete_rows(3, 10)
        ws["C2"], ws["E2"] = 3, 1350
        wb.save(self.job / "one_stillage.xlsx")
        out = run_link(str(self.job / "itt_panels_5t.md"), str(self.job / "one_stillage.xlsx"))
        (mass,) = [s for s in out["statements"] if s["kind"] == "gross_mass"]
        self.assertEqual((mass["status"], mass["figures"]["max_cargo_kg"], mass["figures"]["max_gross_kg"]), ("human_required", 1780.0, 5670.0))
        self.assertIn("does not say whether the limit includes the tare", mass["text"])

    def test_a_limit_per_frame_is_one_row(self):
        # that the panels stand on A-frames is said once, under the clause that asks for it, and not again under the limit
        out = self.link("itt_frame_limit.md")
        self.assertEqual([(s["kind"], s["clause"]) for s in out["statements"] if s["clause"] in ("4.7", "4.12")],
                         [("per_package_limit", "4.12"), ("handling", "4.7"), ("crate_structure", "4.7")])
        self.assertEqual(out["record"]["stillage_request"]["max_gross_kg"], 2500.0)
        # a limit with a requirement of its own beside it keeps both rows
        both = self.link("itt_frame_limit_and_more.md")
        self.assertEqual([s["kind"] for s in both["statements"] if s["clause"] == "4.12"], ["per_package_limit", "handling"])

    def test_a_limit_in_pounds_is_converted_and_said_as_written(self):
        (mass,) = self.statements("itt_lbs.md", "gross_mass")
        self.assertEqual((mass["figures"]["limit_kg"], mass["status"]), (19958.1, "partial"))
        self.assertIn("to 19,958.1 kg (written as 44,000 lbs; 1 lb = 0.45359237 kg)", mass["text"])

    def test_the_gross_mass_statement_names_its_container(self):
        # independent review of PR #76: on 8282779 the sentence after the limit lost its f-prefix, so every gross-mass
        # statement (and the bid book) read "The heaviest planned container (no. {heaviest.get('container_no')} of
        # {len(per)})"
        for tender in ("itt.md", "itt_lbs.md"):
            with self.subTest(tender=tender):
                (mass,) = self.statements(tender, "gross_mass")
                self.assertIn("The heaviest planned container (no. 1 of 2) carries", mass["text"])
                self.assertFalse([s["id"] for s in self.link(tender)["statements"] if "{" in s["text"] or "}" in s["text"]])

    def test_statement_keys_are_unique_and_a_rerun_reports_every_change(self):
        from packing_assistant.tender_packing_link import compare, run_link

        first = self.link("itt_continuation.md")
        keys = [s["key"] for s in first["statements"]]
        self.assertEqual(len(keys), len(set(keys)), keys)
        self.assertEqual([s["key"] for s in first["statements"] if s["kind"] == "gross_mass"], ["gross_mass@4.9", "gross_mass@4.9#2"])
        again = run_link(str(self.job / "itt_continuation.md"), str(self.job / "facade_panels_rev_b.xlsx"),
                         previous=first["record"])
        changes = again["record"]["changes_since_previous"]
        moved = {c["id"]: c["figures"].get("max_gross_kg") for c in changes["changed"]}
        # 923ed38: both keys were "gross_mass@4.9"; the change of S3 was in neither list
        self.assertEqual((moved.get("S3"), moved.get("S4")), ([11010.0, 11430.0], [11010.0, 11430.0]))
        self.assertIn("S3", changes["needs_reconfirmation"])
        listed = {c["id"] for c in changes["changed"] + changes["unchanged"] + changes["new"]}
        self.assertEqual(listed, {s["id"] for s in again["statements"]})
        # a record written with repeated keys (before this change) matches nothing: every statement is re-confirmed
        doubled = {**first["record"], "statements": [{**s, "key": s["key"].split("#")[0]} for s in first["record"]["statements"]]}
        failed_closed = compare(doubled, again["record"])
        self.assertEqual(failed_closed["needs_reconfirmation"], [s["id"] for s in again["statements"]])
        self.assertIn("statement keys repeat (gross_mass@4.9)", failed_closed["summary"])

    def test_no_invented_clause_and_the_bidbook_cites_as_written(self):
        out = self.link("itt_lettered.md")
        (mass,) = self.statements("itt_lettered.md", "gross_mass")
        self.assertEqual((mass["clause"], mass["cite"]), ("4.9(a)", "Clause 4.9(a)"))
        self.assertIn("**S3 (Clause 4.9(a)).** Clause 4.9(a) limits the gross mass", out["bidbook_markdown"])
        for name in self.runs:
            for d in self.link(name)["deliverables"]:
                self.assertIsNone(INVALID_CITE.search(d["text"]), (name, d["name"]))


class DevSet(unittest.TestCase):
    def test_dev_set_floors(self):
        import bench_tender_link

        result = bench_tender_link.run()
        t = result["totals"]
        summary = "\n".join(bench_tender_link.summary_lines(t))
        for never in ("silently_lost", "false_container_limit", "invalid_cites", "false_covered", "unplaced_on_no_kind_cases"):
            self.assertEqual(t[never], 0, f"{never}\n{summary}")
        # floors measured on the DEV set on 2026-09-26 (it was used while building - not a held-out score)
        self.assertGreaterEqual(t["kinds_found"], 98, summary)
        self.assertGreaterEqual(t["limit_ok"], 32, summary)
        self.assertGreaterEqual(t["package_ok"], 11, summary)
        self.assertGreaterEqual(t["basis_ok"], 28, summary)
        self.assertGreaterEqual(t["decision_ok"], 18, summary)
        self.assertGreaterEqual(t["cite_ok"], 22, summary)

    def test_round_3_dev_set(self):
        # test/benchmarks/tender_link/dev_round3.json: the two reviews' failing inputs and the builder's counter-probes
        # (DEV, used while building). 923ed38 scored kind recall 11/26, silently lost 14, false container limits 3,
        # false covered 1
        import bench_tender_link

        result = bench_tender_link.run(ROOT / "test" / "benchmarks" / "tender_link" / "dev_round3.json")
        t = result["totals"]
        summary = "\n".join(bench_tender_link.summary_lines(t))
        for never in ("silently_lost", "false_container_limit", "invalid_cites", "false_covered", "unplaced_on_no_kind_cases",
                      "extra_kinds"):
            self.assertEqual(t[never], 0, f"{never}\n{summary}")
        for got, of in (("kinds_found", "kinds_expected"), ("limit_ok", "limit_labelled"), ("package_ok", "package_labelled"),
                        ("basis_ok", "basis_labelled"), ("decision_ok", "decision_labelled"), ("cite_ok", "cite_labelled")):
            self.assertEqual(t[got], t[of], f"{got}\n{summary}")


    def test_round_3_reviewer_dev_set(self):
        # test/benchmarks/tender_link/dev_round3_review.json: the independent reviewer's adversarial inputs for PR #76
        # (DEV). On the PR head 8282779: a trailing "each" gave a container's 24 t to the crates, "5,000 pounds per
        # container per day" was a 2,268 kg container limit, "20.000 kg" a 20 kg one, "1:50 to 1:100" delivery hours, and
        # a bare number under "(lbs)" or a five-digit one under "(kg)" was silent (kind recall 12/20, 5 false container
        # limits, 1 false covered)
        import bench_tender_link

        result = bench_tender_link.run(ROOT / "test" / "benchmarks" / "tender_link" / "dev_round3_review.json")
        t = result["totals"]
        summary = "\n".join(bench_tender_link.summary_lines(t))
        for never in ("silently_lost", "false_container_limit", "invalid_cites", "false_covered", "unplaced_on_no_kind_cases",
                      "extra_kinds"):
            self.assertEqual(t[never], 0, f"{never}\n{summary}")
        for got, of in (("kinds_found", "kinds_expected"), ("limit_ok", "limit_labelled"), ("package_ok", "package_labelled"),
                        ("basis_ok", "basis_labelled"), ("decision_ok", "decision_labelled")):
            self.assertEqual(t[got], t[of], f"{got}\n{summary}")

if __name__ == "__main__":
    unittest.main(verbosity=2)
