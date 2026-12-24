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
  second round   what the next testers met: refused types, forbidden hours, the holder of a limit, tare in or out, turned
                 handling rules, floor loads and ratings, exceptions, lead-in lines, offices - each with other wordings of
                 the same fault and with clauses that must read as before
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

    def test_a_130_kB_tender_is_read_in_seconds(self):
        # _subject re-read the whole sentence before every figure: a 130 kB clause with no sentence break took 152-258 s
        # on 923ed38, so an upload outlived the 60 s tool timeout and kept its worker busy (429 for minutes). CPU time of
        # this process, so a busy machine does not fail it - not by much: with every core taken 3,000 table rows cost 5.5 s, twice the time of a
        # free one. The bound is there for a reader whose time grows with the square of the text, and that is minutes away from 10 s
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
                self.assertLess(took, 10.0, f"{name}: {took:.1f} s")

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


class SecondRound(unittest.TestCase):
    """What the second round of testers met (24 Dec 2026); the numbers are those of their report, A to E came after it. The
    rule behind all of them: the program may say less than the clause, never something else. Every finding stands here with
    other wordings of the same fault, English and Chinese, and with clauses that must read as before ("as before")."""

    HEAD = "4 Packing, transport and delivery\n"
    KEYS = ("allowed", "sizes", "refused", "unclear", "by_leave", "limits_kg", "package_pairs", "vehicle_limits_kg", "unmodelled",
            "access_terms", "notice_terms")

    def read(self, text, head=None):
        """All clauses of a text in one: the lists under their names, basis, kinds, and what is quoted for a person."""
        found = clauses((self.HEAD if head is None else head) + text)
        got = {key: [x for c in found for x in c.get(key) or []] for key in self.KEYS}
        got["package_pairs"] = sorted(got["package_pairs"])
        got["basis"] = sorted({c["basis"] for c in found if c.get("limits_kg")})
        got["kinds"] = sorted({k for c in found for k in c["kinds"]})
        got["cites"] = [c["cite"] for c in found]
        got["quoted"] = " ".join([c["unplaced_text"] for c in found if c.get("unplaced_text")]
                                 + [t for key in ("unmodelled", "access_terms", "notice_terms") for t in got[key] if t.startswith('"')])
        return got

    def same(self, key, cases):
        """{clause: what it must give under this key}; a key "limits basis" reads both."""
        for text, want in cases.items():
            with self.subTest(text=text):
                got = self.read(text)
                self.assertEqual([got[k] for k in key.split()] if " " in key else got[key], want)

    def to_a_person(self, *texts, never=("limits_kg", "package_pairs", "vehicle_limits_kg")):
        """The sentence itself is quoted, and no number and no type is taken from it."""
        for text in texts:
            with self.subTest(text=text):
                got = self.read(text)
                self.assertIn(re.sub(r"^[\d.]+\s+", "", text.split("\n")[-1]).split("...")[0].strip(), got["quoted"])
                self.assertEqual([got[k] for k in never], [[] for _ in never])

    # 1: a refused container type was offered and marked covered
    def test_1_a_refused_type_is_never_offered(self):
        from packing_assistant.tender_packing_link import container_decision

        self.same("allowed refused", {
            "4.1 40HQ containers cannot be accepted at the site.": [[], ["40HQ"]],
            "4.1 Neither 20GP nor 40GP containers may be used.": [[], ["20GP", "40GP"]],
            "4.1 20GP containers are unacceptable; panels shall be shipped in 40HQ containers.": [["40HQ"], ["20GP"]],
            "4.1 Containers of 40GP type will be rejected.": [[], ["40GP"]],
            "4.1 Avoid the use of 40GP containers.": [[], ["40GP"]],
            "4.1 The site gate cannot take 40HQ containers; 20GP containers shall be used.": [["20GP"], ["40HQ"]],
            "4.1 40HQ集装箱无法进入工地，应采用20GP。": [["20GP"], ["40HQ"]],
            "4.1 避免使用40GP。": [[], ["40GP"]],
            "4.1 The gantry is unable to handle 45HQ containers; use 40HQ containers.": [["40HQ"], ["45HQ"]],
            "4.1 The use of 40GP containers is banned.": [[], ["40GP"]],
            "4.1 The loading bay is too low for 40HQ containers, so panels shall be shipped in 40GP containers.": [["40GP"], ["40HQ"]],
            "4.1 All container types except 45HQ may be used.": [[], ["45HQ"]],
            "4.1 No containers other than 40HQ will be accepted.": [[], ["40HQ"]],
            "4.1 Unless otherwise approved, only 40HQ containers may be used.": [["40HQ"], []],          # was: a 40HQ only with approval
            "4.1 不宜采用45HQ集装箱，建议采用40HQ。": [["40HQ"], ["45HQ"]],
            "4.1 现场拒收40GP。": [[], ["40GP"]],
            "4.1 请勿使用20尺平柜。": [[], ["20GP"]]})
        self.same("allowed refused", {                                                          # as before
            "4.1 Panels shall be shipped in 40HQ containers.": [["40HQ"], []],
            "4.1 Panels shall be shipped in 40HQ containers to avoid damage in transit.": [["40HQ"], []],
            "4.1 The payload of each 40HQ shall not exceed 22 t.": [["40HQ"], []],
            "4.1 Panels shall be shipped in 40HQ containers unless otherwise agreed in writing.": [["40HQ"], []],
            "4.1 Containers shall be 40HQ. No. 4 gate shall be used.": [["40HQ"], []],
            "4.1 板块应采用40HQ装运，不锈钢件另行包装。": [["40HQ"], []],
            "4.1 12米超长钢梁采用框架柜。": [["FR"], []]})
        known = ["20GP", "40GP", "40HQ", "45HQ"]
        refused = clauses(self.HEAD + "4.1 Neither 20GP nor 40GP containers may be used.")
        self.assertIsNone(container_decision(refused, known)["type"])
        # a person may still plan in it, but the clause that refuses the type never covers it and the count does not cite it
        chosen = container_decision(refused, known, "40GP")
        self.assertEqual((chosen["type"], chosen["clause"]), ("40GP", None))
        self.assertIn("Clause 4.1 refuses it", chosen["reason"])

    def test_1_a_list_shares_its_refusal(self):
        # one item the reader does not know, or a few words between commas, must not cut the "not" from the types
        never = {
            ("OT", "FR"): ("No soft-top, open-top or flat-rack containers shall be used.", "The Subcontractor shall not use soft-top, open-top or flat-rack containers.",
                           "There shall be no soft-top, open-top or flat-rack containers on Site.", "Avoid soft-sided, open-top and flat-rack containers.",
                           "The use of open-top, flat-rack, or any other non-standard container is not permitted.",
                           "The following types are prohibited: soft-sided, open-top, flat-rack.",
                           "不得使用软顶柜、开顶柜或框架柜。", "禁止软顶柜、开顶柜、框架柜使用。", "开顶柜，框架柜，一律禁止。", "不得采用拼箱，开顶柜，框架柜。"),
            ("20GP", "40GP"): ("No 20GP, 40GP or open-top containers shall be used.", "20GP, 40GP, LCL and breakbulk shipments will not be accepted.",
             "拼箱、20GP、40GP不予接收。",
                               "None of the following may be used: 20GP, 40GP, open-top containers.",
                               "Any 20GP, 40GP or reefer container arriving at Site will be returned unopened.",
                               "20GP, 40GP, etc. may not be used.", "20GP containers are not accepted, 40GP containers will block the road."),
            ("40GP",): ("The Subcontractor shall not, under any circumstances, use 40GP containers.", "40GP containers shall, in no case, be used.",
                        "Under no circumstances, 40GP containers shall be used.", "The gate does not, for reasons of height, admit 40GP containers.", "40GP集装箱，不得进入施工现场。",
                        "40GP containers have caused damage at the gate, their use is prohibited.", "40GP集装箱超出转弯半径，不能进场。",
                        # words behind "is" and "will" that the program does not know offer nothing
                        "The road is narrow, hence 40GP containers are out of the question.", "The use of 40GP containers, although cheaper, is ruled out.",
                        "40GP containers would block the access road.", "40GP containers, although cheaper, would block the access road.",
                        "For this project 40GP containers are off the menu.", "40GP containers will, at this gate, block the road.",
                        "We advise against 40GP containers.", "40GP难以进场。", "码头不具备40GP装卸条件。")}
        for types, texts in never.items():
            for text in texts:
                with self.subTest(text=text):
                    got = self.read("4.1 " + text)
                    self.assertEqual([t for t in types if t in got["allowed"] or t not in got["refused"]], [])
        self.same("allowed refused", {
            "4.1 The Subcontractor shall not use soft-top, open-top or flat-rack containers; only dry 40HQ containers are acceptable.": [["40HQ"], ["FR", "OT"]],
            "4.1 Use 40HQ containers, not soft-top, open-top or flat-rack containers.": [["40HQ"], ["FR", "OT"]],
            "4.1 45HQ集装箱超出转弯半径，不能进场，请用40HQ。": [["40HQ"], ["45HQ"]],
            "4.1 LCL shipments will not be accepted, 40HQ only.": [["40HQ"], []],
            "4.1 40HQ containers, no LCL.": [["40HQ"], []],
            "4.1 Panels shall be transported upright, not flat, in 40HQ containers.": [["40HQ"], []],
            "4.1 Damaged or leaking containers will be rejected, and only 40HQ containers may be used.": [["40HQ"], []]})
        self.same("allowed refused", {                                                          # as before
            "4.1 40HQ containers shall be clean, dry and odour-free.": [["40HQ"], []],
            "4.1 Each 40HQ container shall carry a packing list on the door.": [["40HQ"], []],
            "4.1 40HQ containers can be brought to the unloading bay by the south gate.": [["40HQ"], []],
            "4.1 Panels in 40HQ containers shall be wrapped and braced.": [["40HQ"], []],
            "4.1 Each 40HQ container shall be insured, numbered and photographed.": [["40HQ"], []],
            "4.1 Each 40HQ container shall be swept before loading.": [["40HQ"], []],
            "4.1 Empty 40HQ containers shall be returned to the depot.": [["40HQ"], []],
            "4.1 40HQ containers are planned for the tower.": [["40HQ"], []],
            "4.1 The Subcontractor's price is based on 40HQ containers.": [["40HQ"], []],
            "4.1 Panels shall, wherever practicable, be shipped in 40HQ containers.": [["40HQ"], []],
            "4.1 40HQ集装箱应干燥、清洁、无异味。": [["40HQ"], []]})

    def test_1_two_clauses_that_contradict_each_other(self):
        from packing_assistant.tender_packing_link import container_decision

        known = ["20GP", "40GP", "40HQ", "45HQ"]
        offer = self.HEAD + "4.1 Panels shall be shipped in 40HQ containers.\n"
        both = clauses(offer + "4.9 40HQ containers cannot be accepted at Gate 2.")
        decided = container_decision(both, known)
        self.assertEqual((decided["type"], decided["clause"]), (None, "4.1, 4.9"))
        self.assertIn("Clause 4.1 names 40HQ, but Clause 4.9 refuses it", decided["reason"])
        self.assertIn("Clause 4.9 refuses it", container_decision(both, known, "40HQ")["reason"])
        for other in ("4.9 The 40HQ containers shall not be stacked on Site.", "4.9 20GP containers are not accepted.",                    # as before
                      "4.9 Empty 40HQ containers shall be returned to the depot within 7 days."):
            with self.subTest(other=other):
                self.assertEqual(container_decision(clauses(offer + other), known)["type"], "40HQ")

    # 2: hours in which deliveries are forbidden were stated as the delivery hours
    def test_2_forbidden_hours_are_no_delivery_hours(self):
        self.same("access_terms", {
            "4.3 No deliveries shall be made between 7.30 am and 9.30 am.": ["no deliveries between 7.30 am and 9.30 am"],
            "4.3 No deliveries between 0730 hrs and 0930 hrs.": ["no deliveries between 0730 hrs and 0930 hrs"],
            "4.3 Deliveries are prohibited from 11 pm to 7 am.": ["no deliveries from 11 pm to 7 am"],
            "4.3 Deliveries will not be accepted between 12 noon and 1 pm.": ["no deliveries between 12 noon and 1 pm"],
            "4.3 Delivery vehicles shall not enter the site between 07:30 and 09:30.": ["no deliveries between 07:30 and 09:30"],
            "4.3 Deliveries shall avoid the peak hours 7.30 am to 9.30 am and 5 pm to 8 pm.":
                ["no deliveries 7.30 am to 9.30 am", "no deliveries 5 pm to 8 pm"],
            "4.3 早上7:30至9:30不得送货。": ["no deliveries 早上7:30至9:30"],
            "4.3 送货应避开7:30至9:30高峰时段。": ["no deliveries 7:30至9:30"],
            "4.3 每日7:00至9:00、17:00至19:00禁止货车进入工地。": ["no deliveries 每日7:00至9:00", "no deliveries 17:00至19:00"],
            "4.3 No deliveries:\n(a) 7.30 am to 9.30 am;\n(b) 5 pm to 8 pm.": ["no deliveries 7.30 am to 9.30 am", "no deliveries 5 pm to 8 pm"],
            "4.3 No deliveries shall be made\nbetween 7.30 am and 9.30 am.": ["no deliveries between 7.30 am and 9.30 am"],
            "4.3 Deliveries are allowed between 9.30 am and 4.30 pm, no deliveries between 12 noon and 1 pm.":
                ["delivery hours between 9.30 am and 4.30 pm", "no deliveries between 12 noon and 1 pm"],
            "4.3 No deliveries before 9 am or after 5 pm.": ["no deliveries before 9 am or after 5 pm"],
            "4.3 Working hours on Site are 8 am to 6 pm.": ["working hours 8 am to 6 pm"]})
        # where the direction is not plain the sentence stands there itself, without a label
        for text in ("Deliveries only outside 07:30 to 09:30.", "No deliveries except between 10 am and 4 pm.", "The gate is closed from 7 pm to 7 am.",
                     "Deliveries are restricted between 7.30 am and 9.30 am.", "Vehicles arriving between 11 pm and 6 am will be turned away.",
                     "Trucks exceeding 24 t shall only enter between 11 pm and 5 am.", "Noisy work is not allowed between 10 pm and 7 am.",
                     "除12:00至13:00外，每日8:00至18:00可送货。"):
            with self.subTest(text=text):
                self.assertEqual(self.read("4.3 " + text)["access_terms"], [f'"{text}"'])
        table = "\n| Ref | Requirement |\n|---|---|\n| 5.6 | No deliveries between 7 am and 9 am |"
        self.assertEqual(self.read(table)["access_terms"], ["no deliveries between 7 am and 9 am"])
        self.same("access_terms", {                                                             # as before
            "4.3 Deliveries are allowed between 9.30 am and 4.30 pm on weekdays.": ["delivery hours between 9.30 am and 4.30 pm on weekdays"],
            "4.3 Deliveries to site are limited to 08:00 to 17:00.": ["delivery hours 08:00 to 17:00"],
            "4.3 The loading bay is available from 10 am to 4 pm and shall be booked 48 hours in advance.":
                ["loading bay", "delivery hours from 10 am to 4 pm"],
            "4.3 Deliveries shall be made between 8 am and 5 pm unless otherwise agreed.": ["delivery hours between 8 am and 5 pm"],
            "4.3 Vehicles no longer than 12 m may enter between 9 am and 5 pm.": ["vehicle length", "delivery hours between 9 am and 5 pm"],
            "4.3 送货时间：每日8:00至18:00。": ["delivery hours 每日8:00至18:00"]})

    def test_2_hours_are_delivery_hours_only_when_the_clause_says_so(self):
        for text in ("Lunch break is from 12 noon to 1 pm.", "The canteen is open between 12 noon and 1 pm.", "Peak hours for deliveries are 7 am to 10 am.",
                     "Delivery charges apply between 7 am and 10 am.", "Refrain from delivering between 7 am and 10 am.",
                     "Deliveries between 7 am and 9 am are at the Subcontractor's own risk.", "The loading bay is occupied from 7 am to 10 am.",
                     "Deliveries are allowed at all times save between 7 am and 9 am.", "Deliveries between 10 pm and 6 am: LTA permit required.",
                     "7:00至9:00送货加收费用。", "12:00至13:00为午休时间，不收货。", "分包商应在送货前一天9:00至10:00电话确认。", "7:00至9:00、17:00至19:00外可送货。",
                     # "ope-ratio-nal" is no drawing ratio: these hours were lost
                     "Site is operational 8 am to 6 pm, no deliveries on Sundays."):
            with self.subTest(text=text):
                self.assertEqual(self.read("4.3 " + text)["access_terms"], [f'"{text}"'])
        self.same("access_terms", {                                                             # as before
            "4.3 Delivery hours: 0900 hrs to 1600 hrs.": ["delivery hours 0900 hrs to 1600 hrs"],
            "4.3 Deliveries: Monday to Friday, 9 am to 4 pm.": ["delivery hours Monday to Friday, 9 am to 4 pm"],
            "4.3 Deliveries are only possible from 9 am to 4 pm.": ["delivery hours from 9 am to 4 pm"],
            "4.3 货车9:00至16:00进场。": ["delivery hours 9:00至16:00"]})
        self.same("access_terms", {"4.3 工地大门7:00至19:00开放。": ["delivery hours 7:00至19:00"], "4.3 早高峰7:00至9:00期间不得进入工地。": ["no deliveries 7:00至9:00"],
                                   "4.3 Site working hours are 8 am to 6 pm on weekdays and 8 am to 1 pm on Saturdays.":
                                       ["working hours 8 am to 6 pm on weekdays", "working hours 8 am to 1 pm on Saturdays"],
                                   "4.3 Deliveries are allowed between 9 am and 4 pm: use Gate 2.": ["delivery hours between 9 am and 4 pm"]})       # was: "and 4"

    # 3 and A: the limit of a stillage, a crate or a lift was given to the panels in it
    def test_3_the_holder_counts_and_not_what_it_holds(self):
        from packing_assistant.tender_packing_link import stillage_option

        stillage = [("stillage", 2000.0)]
        self.same("package_pairs", {
            "4.3 A stillage loaded with panels shall not exceed 2 t.": stillage,
            "4.3 Each stillage shall hold not more than 6 panels and weigh not more than 2 t.": stillage,
            "4.3 Each stillage for panels shall not exceed 2 t.": stillage,
            "4.3 Each crate shall contain panels of one floor only and shall not exceed 1.5 t.": [("crate", 1500.0)],
            "4.3 Each lift of panels shall not exceed 2 t.": [("lift", 2000.0)],
            "4.3 每架连板块总重不得超过2吨。": [("frame", 2000.0)],
            "4.3 No crate containing glass units shall exceed 1,500 kg.": [("crate", 1500.0)],
            "4.3 The total mass of panels on each stillage shall not exceed 2 t.": stillage,
            "4.3 Pallets carrying unitised panels must not weigh more than 1.2 t.": [("pallet", 1200.0)],
            "4.3 Each A-frame and its panels shall not exceed 2.5 tonnes.": [("A-frame", 2500.0)],
            "4.3 The hoist can carry a maximum of two stillages at a time, not exceeding 5 t in total.": [("lift", 5000.0)],
            "4.3 每个钢架最多装6块板块，板块单重不超过400公斤，连架总重不超过2.8吨。": [("frame", 2800.0), ("panel", 400.0)],
            # both could be meant: both are named, the holder first
            "4.3 Panels packed in crates shall not exceed 2 t.": [("crate", 2000.0), ("panel", 2000.0)]})
        self.same("vehicle_limits_kg package_pairs", {"4.3 Each truck carrying stillages of panels shall not exceed 26 t.": [[26000.0], []],
                                                      "4.3 Vehicles carrying stillages shall not exceed 26 t.": [[26000.0], []]})
        # the planner gets the figure: with "each stillage shall not exceed 2 t" it plans the same stillages
        given = clauses(self.HEAD + "4.3 A stillage loaded with panels shall not exceed 2 t.")
        self.assertEqual(stillage_option(given)["max_gross_kg"], 2000.0)
        self.same("package_pairs", {                                                            # as before
            "4.3 Each stillage shall not exceed 2 t.": stillage,
            "4.3 Each panel shall not exceed 800 kg.": [("panel", 800.0)],
            "4.3 每块板块重量不得超过500公斤。": [("panel", 500.0)],
            "4.3 采用木箱包装，板块重量不得超过500公斤。": [("panel", 500.0)]})

    def test_a_contents_joined_in_chinese(self):
        self.same("package_pairs", {
            "4.5 每个 A 字架连同板块总重不得超过 1200 公斤。": [("A-frame", 1200.0)],
            "4.5 每个钢架连同板块总重不得超过 1.2 吨。": [("frame", 1200.0)],
            "4.5 每个 A 字架及板块总重不得超过 1.2 吨。": [("A-frame", 1200.0)],
            "4.5 每个 A 字架（含板块）总重不得超过 1.2 吨。": [("A-frame", 1200.0)],
            "4.5 单个木箱包括构件总重不超过2吨。": [("crate", 2000.0)],
            "4.5 每只铁架连同所装板块重量不得大于1.5吨。": [("frame", 1500.0)],
            "4.5 任一钢架及其板块总重不应超过1.2吨。": [("frame", 1200.0)],
            "4.5 每个 A 字架装板后的总重不得超过 1.2 吨。": [("A-frame", 1200.0)]})                # as before

    # 4 and E: a limit that leaves the tare out was read as gross mass
    def test_4_whether_a_limit_counts_the_empty_container(self):
        from packing_assistant.tender_packing_link import container_cap

        cargo = [[14000.0], ["cargo"]]
        self.same("limits_kg basis", {
            "4.2 每柜重量不超过14吨（不包括柜体自重），用钢架运输。": cargo,
            "4.4 Container weight limit: 14 t, container tare not included.": cargo,
            "4.4 Each container shall not exceed 14 t before tare.": cargo,
            "4.4 每柜重量不超过14吨（未计柜重）。": cargo,
            "4.4 Each container shall not exceed 14 t excluding the weight of the container itself.": cargo,
            "4.4 Each container shall not exceed 14 t net of the empty container.": cargo,
            "4.4 Each container shall not exceed 14 t plus tare.": cargo,
            "4.4 Each container shall not exceed 14 t, tare excluded.": cargo,
            "4.4 每个集装箱载重不得超过14吨，柜体自重另计。": cargo,
            "4.4 每柜限重14吨，箱重除外。": cargo,
            # a tare word beside a "not" the reader does not know: it does not guess
            "4.4 Each container shall not exceed 14 t, ignoring the tare.": [[14000.0], ["unstated"]],
            "4.4 每柜重量不得超过14吨，非含柜重。": [[14000.0], ["unstated"]],
            "4.4 每柜重量不超过14吨。": [[14000.0], ["unstated"]],                                 # 柜重 of 每柜重量 is no tare
            # E: the cargo is what is weighed
            "14.3.2 The cargo in any one container shall not exceed 18 tonnes, inclusive of stillages and dunnage.": [[18000.0], ["cargo"]],
            "14.3.2 The weight of the goods in each container shall not exceed 18 t.": [[18000.0], ["cargo"]],
            "14.3.2 柜内货物不得超过18吨。": [[18000.0], ["cargo"]]})
        self.assertEqual(container_cap(clauses("4.4 Container weight limit: 14 t, container tare not included."), "40HQ")["max_cargo_kg"], 14000.0)
        gross = [[24000.0], ["gross"]]
        self.same("limits_kg basis", {                                                          # as before
            "4.4 No container shall exceed 24 t including tare.": gross,
            "4.4 The cargo plus tare of each container shall not exceed 24 t gross.": gross,
            "4.4 Loaded containers shall not exceed 24 t gross, excluding dunnage.": gross,
            "4.4 每个集装箱总重（含箱体自重）不得超过24吨。": gross,
            "4.4 Gross mass of each loaded container including tare ≤ 24,000 kg.": gross,
            "4.4 The total mass of panels in each container shall not exceed 24 t.": [[24000.0], ["unstated"]]})

    # 10: rules on lying, standing and stacking were turned round or made absolute
    def test_10_a_turned_rule_is_quoted_and_not_labelled(self):
        for text in ("板块不宜平放。", "板块无需竖直运输。", "Panels need not be transported upright.",
                     "Containers must not be stacked more than two high.", "Panels shall not be stacked unless separated by timber battens.",
                     "Panels which arrive laid flat, stacked or without edge protection may be rejected.", "Upright transport is not required.",
                     "Panels may be laid flat with the approval of the Engineer.", "Crates shall not be stacked higher than 2.4 m.",
                     "Panels over 3 m high shall be laid flat.", "除非垫有木条，板块不得叠放。", "木箱无需熏蒸。",
                     "No protective film is needed.", "板块可平放运输。"):
            with self.subTest(text=text):
                self.assertEqual(self.read("4.7 " + text)["unmodelled"], [f'"{text}"'])
        self.same("unmodelled", {
            "4.4 Stillages shall not be stacked more than two high.": ["stillages", '"Stillages shall not be stacked more than two high."'],
            "4.4 Stacking of crates is not permitted.": ["no stacking"],
            "4.4 Under no circumstances shall panels be laid flat.": ["not laid flat"],
            "4.4 Panels shall not be laid flat or stacked during transport and storage.": ["not laid flat", "no stacking"],
            "4.4 Panels shall not be dropped, dragged, tilted or laid flat.": ["not laid flat"],
            "4.4 The following are not permitted:\n(a) panels laid flat.": ['"The following are not permitted: (a) panels laid flat."']})
        # stillages a clause does without are not planned: the sentence goes to a person
        from packing_assistant.tender_packing_link import asks_for_stillages

        without = self.read("4.4 Panels need not be packed in stillages.")
        self.assertEqual((without["unmodelled"], without["quoted"]), ([], "4.4 Panels need not be packed in stillages."))
        self.assertFalse(asks_for_stillages(['"Panels in stillages may be laid flat."']))
        self.same("unmodelled", {                                                               # as before
            "4.7 Panels shall be packed upright and shall not be laid flat.": ["upright transport", "not laid flat"],
            "4.7 Panels must not be stacked.": ["no stacking"],
            "4.7 Panels shall under no circumstances be stacked.": ["no stacking"],
            "4.7 Units shall travel on returnable steel racks, standing on edge, and nothing shall be placed on top of them.":
                ["returnable steel racks", "upright transport", "no stacking"],
            "4.7 Crates may be stacked two high in the container.": ["stacking rules"],
            "4.7 Panels shall be transported upright unless otherwise agreed in writing.": ["upright transport"],
            "4.7 The protective film shall not be removed before handover.": ["protective film"],
            "4.7 板块应竖直放置，不得平放、叠放。": ["upright transport", "not laid flat", "no stacking"]})

    def test_10_a_mention_or_a_condition_is_no_duty(self):
        for text in ("Panels that have been laid flat shall be inspected.", "Panels which are transported upright shall be braced.", "板块竖直运输时应加固。",
                     "The panels were tested in the upright position.", "If the panels are laid flat, foam shall be used.",
                     "Upright transport shall be at the Subcontractor's cost.", "Panels shall be laid flat only for the last metre of the lift.",
                     "It is the Subcontractor's choice whether the panels travel upright or flat.", "Panels shall not be laid flat until the sealant has cured.",
                     "Units longer than 6 m shall not be transported upright.", "严禁板块在工地平放过夜。", "板块平放运输时，每层加垫泡沫。", "板块竖直运输费用由分包商承担。", "板块竖直或平放运输由分包商自行决定。"):
            with self.subTest(text=text):
                got = self.read("4.7 " + text)["unmodelled"]
                self.assertIn(f'"{text}"', got)
                self.assertEqual([t for t in got if t in ("upright transport", "laid flat", "not laid flat", "no upright transport")], [])
        self.same("unmodelled", {                                                               # as before
            "4.7 Panels are not to be laid flat.": ["not laid flat"], "4.7 Upright transport is mandatory.": ["upright transport"],
            "4.7 The Subcontractor shall transport the panels upright at its own cost.": ["upright transport"],
            "4.7 Panels shall be loaded upright against padded A-frames.": ["padded A-frames", "upright transport"],
            "4.7 Panels shall be laid flat on battens.": ["laid flat"], "4.7 板块必须立放。": ["upright transport"]})
        self.same("unmodelled", {"4.7 Stacking crates is not acceptable.": ["no stacking"]})

    def test_10_a_rule_that_is_not_asked_for_makes_no_statement(self):
        for text, kind in (("4.6 Deliveries need not follow the installation sequence.", "delivery_sequence"), ("4.6 无需按安装顺序到货。", "delivery_sequence"),
                           ("4.6 No packing plan need be submitted.", "logistics_plan_submission"),
                           ("4.6 Lashing is not required for brackets.", "securing")):
            with self.subTest(text=text):
                got = self.read(text)
                self.assertEqual((kind in got["kinds"], got["quoted"]), (False, text))
        self.assertIn("delivery_sequence", self.read("4.6 Deliveries shall follow the installation sequence.")["kinds"])      # as before

    # 11: a floor load per m2 was a limit per package and sized the stillages
    def test_11_a_figure_per_area_is_no_mass_of_a_thing(self):
        from packing_assistant.tender_packing_link import stillage_option

        self.to_a_person("4.2 Floor loading shall not exceed 500 kg/m2 where stillages are placed.", "4.2 堆场地面荷载不超过2吨/平米，铁架应分散放置。",
                         "4.2 The storage slab shall not be loaded above 1.5 t per square metre; ...stillages shall be spread out.",
                         "4.2 The kerb load of crates shall not exceed 300 kg/m.", "4.2 The load per m² under a stillage shall not exceed 500 kg.",
                         "4.2 每平方米荷载不得超过500公斤，铁架不得集中堆放。", "4.2 The hoist is limited to 20 t per day.",
                         "4.2 The unloading platform where stillages are placed is limited to 3 t.")
        floor = clauses(self.HEAD + "4.2 Floor loading shall not exceed 500 kg/m2 where stillages are placed.")
        self.assertIsNone(stillage_option(floor)["max_gross_kg"])
        self.same("package_pairs", {"4.2 Each stillage shall not exceed 2 t and the floor load shall not exceed 500 kg/m².": [("stillage", 2000.0)],
                                    "4.2 Each stillage shall not exceed 2 t.": [("stillage", 2000.0)]})                            # as before
        self.same("limits_kg", {"4.2 Each 12 m container shall not exceed 24 t.": [24000.0]})                                        # as before

    # 12: the mass of an empty stillage and the rating of a lashing point were limits
    def test_12_a_figure_needs_a_limit_word_of_its_own(self):
        for text, pairs in (("4.2 Stillages weigh 250 kg and carry up to 1,500 kg each.", [("stillage", 1500.0)]),
                            ("4.2 铁架自重200公斤，最大载重1500公斤。", [("frame", 1500.0)]),
                            ("4.2 Each stillage (tare 250 kg) shall not exceed 2 t.", [("stillage", 2000.0)]),
                            ("4.2 Each crate shall not exceed 2 t and the pallet weighs 90 kg.", [("crate", 2000.0)]),
                            ("4.2 每个铁架皮重约250公斤，装板后不得超过2吨。", [("frame", 2000.0)])):
            with self.subTest(text=text):
                got = self.read(text)
                self.assertEqual((got["package_pairs"], got["quoted"]), (pairs, text))              # the empty mass is quoted beside it
        self.to_a_person("4.2 Each container lashing point is rated 1,000 kg.", "4.2 The lashing rings of each container are rated 2 t.",
                         "4.2 Each stillage shall have four lifting lugs rated 1 t.", "4.2 The spreader beam used for containers has a capacity of 40 t.",
                         "4.2 The stillage tare shall not exceed 300 kg.", "4.2 集装箱每个绑扎点额定载荷不超过1吨。",
                         # the limit word is spent on the count of panels; which figure is whose is not taken apart
                         "4.2 Each stillage shall hold not more than 6 panels of 300 kg each.",
                         "4.2 Pallets and crates: maximum gross weight 1,000 kg and 2,000 kg respectively.")
        self.same("limits_kg package_pairs quoted", {                                           # as before
            "4.2 Each container shall not exceed 24 t and each crate 1.5 t.": [[24000.0], [("crate", 1500.0)], ""],
            "4.2 Maximum 20 t per container, including tare, and 2 t per crate.": [[20000.0], [("crate", 2000.0)], ""],
            "4.2 The tower crane is rated 5 t.": [[], [("lift", 5000.0)], ""],
            "4.2 Loaded stillages may weigh up to 2.4 t; the site forklift can lift 3 t.": [[], [("lift", 3000.0), ("stillage", 2400.0)], ""],
            "4.2 The weight marked on each crate shall be accurate to within 50 kg.":
                [[], [], "4.2 The weight marked on each crate shall be accurate to within 50 kg."],
            "4.2 The maximum gross mass of each container is 24 t.": [[24000.0], [], ""]})

    def test_12_a_figure_that_is_no_limit_of_one_thing(self):
        self.to_a_person("4.2 The difference between the declared and the actual weight of a container shall not exceed 1 t.", "4.2 集装箱称重误差不得超过1吨。",
                         "4.2 No stillage shall be loaded to more than 80 % of its capacity of 2.5 t.", "4.2 每柜装载不得超过26吨的90%。",
                         "4.2 Each stillage shall be tested with a load of up to 3 t.", "4.2 The combined weight of two 20GP containers on one trailer shall not exceed 30 t.",
                         "4.2 两只铁架总重不得超过4吨。", "4.2 The panels of one floor shall not exceed 20 t.", "4.2 每层板块总重不超过20吨。",
                         "4.2 Containers of up to 10 t may be delivered to Gate 2.", "4.2 Crates up to 1 t may be unloaded by hand pallet truck.",
                         "4.2 起重费：20吨以下的集装箱每柜150元。", "4.2 1吨以下的木箱可人工卸货。", "4.2 Weighing scales with a capacity of 3 t are available for stillages.")
        self.same("limits_kg package_pairs vehicle_limits_kg", {
            "4.2 The weight limit is 24 t for containers and 2 t for stillages.": [[24000.0], [("stillage", 2000.0)], []],
            "4.2 The stillage, with 6 panels of up to 300 kg each, shall not exceed 2 t.": [[], [("panel", 300.0), ("stillage", 2000.0)], []],
            "4.2 Containers exceeding 24 t gross will be rejected.": [[24000.0], [], []]})
        self.same("limits_kg package_pairs vehicle_limits_kg", {                                # as before
            "4.2 The gross weight of all containers shall not exceed 24 t each.": [[24000.0], [], []],
            "4.2 The gross weight of all containers shall not exceed 24 t.": [[24000.0], [], []],
            "4.2 All stillages shall not exceed 2 t.": [[], [("stillage", 2000.0)], []],
            "4.2 The two stillages of type B shall not exceed 2 t each.": [[], [("stillage", 2000.0)], []],
            "4.2 The gross weight of one stillage must not exceed 2.4 t.": [[], [("stillage", 2400.0)], []],
            "4.2 Stillages are to be limited to 2 t, crates to 1.2 t and pallets to 800 kg.":
                [[], [("crate", 1200.0), ("pallet", 800.0), ("stillage", 2000.0)], []]})

    # 13: "t of panels per container" was a limit per package, and the container limit was lost
    def test_13_the_figure_of_the_goods_belongs_to_what_holds_them(self):
        from packing_assistant.tender_packing_link import container_cap

        self.same("limits_kg basis package_pairs", {
            "4.2 Maximum 10 t of panels per container, in steel stillages.": [[10000.0], ["cargo"], []],
            "4.2 Not more than 12 t of glass units shall be loaded in each container.": [[12000.0], ["cargo"], []],
            "4.2 Up to 9 t of panels in each container.": [[9000.0], ["cargo"], []],
            "4.2 每柜最多装10吨板块。": [[10000.0], ["cargo"], []],
            "4.2 No more than 2 t of panels on each stillage.": [[], [], [("stillage", 2000.0)]],
            "4.2 Maximum 20 t per container and 2 t per crate.": [[20000.0], ["unstated"], [("crate", 2000.0)]]})                  # as before
        cap = container_cap(clauses(self.HEAD + "4.2 Maximum 10 t of panels per container, in steel stillages."), "40HQ")
        self.assertEqual((cap["max_cargo_kg"], cap["cite"]), (10000.0, "Clause 4.2"))
        self.to_a_person("4.2 Maximum 10 t of panels.")

    # 18: the mass limit of a road was dropped, and so was every figure beside another kind
    def test_18_vehicle_limits_and_figures_nobody_took(self):
        self.same("vehicle_limits_kg", {
            "4.2 The access road is restricted to vehicles of 16 tonnes and below, of steel stillages.": [16000.0],
            "4.2 The access road is restricted to vehicles of 18 tonnes and below.": [18000.0],
            "4.2 The slab at the unloading bay is designed for 5 kPa; lorries over 10 t shall not enter.": [10000.0],
            "4.2 Vehicles above 16 t are not allowed on the ramp.": [16000.0],
            "4.2 No vehicle over 20 tonnes may enter the site.": [20000.0],
            "4.2 进场道路仅允许16吨及以下车辆通行。": [16000.0],
            "4.2 20吨以上车辆禁止通行。": [20000.0],
            "4.2 Each delivery truck shall not exceed 26 t.": [26000.0]})                       # as before
        self.to_a_person("4.2 Vehicles below 5 t shall not use the ramp.", "4.2 The road is limited to 10 t per axle for delivery trucks.",
                         "4.2 Each truck shall carry one container of max. 24 t.",
                         "4.2 Panels shall be packed upright. ...The heaviest panel is 620 kg.",
                         "4.2 The site gate is at Synthetic Avenue, site access by Gate 2, where a 7 t roller is parked.")
        self.assertEqual(self.read("4.22 Each panel weighs approximately 450 kg.")["kinds"], [])          # as before: no kind, no transport

    # 19: everyday limits were not recognised
    def test_19_everyday_words_for_a_limit(self):
        self.same("limits_kg", {
            "4.2 每柜总重上限24吨。": [24000.0], "4.2 每个货柜限装20吨。": [20000.0], "4.2 单柜重量限值24吨。": [24000.0], "4.2 每柜封顶24吨。": [24000.0],
            "4.2 每柜毛重不超24吨。": [24000.0], "4.2 Keep each container below 14 t gross.": [14000.0],
            "4.2 Loaded containers must stay under 24 t.": [24000.0], "4.2 Each container shall weigh less than 24 t gross.": [24000.0],
            "4.2 Gross mass of each container < 24 t.": [24000.0], "4.2 Gross mass of each container: 24 t or less.": [24000.0],
            "4.2 The 26 t container limit applies to every shipment.": [26000.0],
            "4.2 Each container shall not exceed 24 t.": [24000.0]})                            # as before
        self.same("package_pairs", {"4.2 每个木箱重量应小于2吨。": [("crate", 2000.0)], "4.2 Each stillage shall weigh less than 1.8 tonnes.": [("stillage", 1800.0)]})
        # a lower bound, a class of containers and "under" as a word like others are none
        self.to_a_person("4.2 每柜总重下限10吨。", "4.2 Containers shall not weigh less than 10 t.", "4.2 No container shall be loaded below 10 t.",
                         "4.2 Containers below 10 t will be charged at the minimum rate.",
                         "4.2 Containers under the supervision of the Main Contractor weigh 24 t.")

    # 20: an exception was the limit, and the words of a line ending in ":" did not reach its items
    def test_20_an_exception_is_no_limit(self):
        from packing_assistant.tender_packing_link import container_cap

        both = clauses(self.HEAD + "4.2 Keep each container below 14 t gross.\n4.3 The container limit may be raised to 26 t only in writing.")
        self.assertEqual([(c["cite"], c["kinds"], c.get("limits_kg")) for c in both],
                         [("Clause 4.2", ["gross_mass"], [14000.0]), ("Clause 4.3", ["unplaced"], None)])
        self.assertEqual(container_cap(both, "40HQ")["limit_kg"], 14000.0)
        self.to_a_person("4.3 The container limit may be raised to 26 t only in writing.",
                         "4.3 The limit per container may be increased to 28 t with the approval of the Engineer.",
                         "4.3 With the written consent of the Main Contractor, a container may weigh up to 27 t.",
                         "4.3 In exceptional cases containers up to 26 t may be accepted.", "4.3 Each container shall not exceed 24 t except the last one.",
                         "4.3 The 24 t limit per container does not apply to open top containers.",
                         "4.3 特殊情况下，经总包书面同意，每柜可放宽至26吨。", "4.3 除最后一柜外，每柜不得超过24吨。")
        self.same("limits_kg quoted", {                                 # as before: the rule stands where only leave could lift it
            "4.3 Each container shall not exceed 24 t gross unless otherwise approved in writing by the Main Contractor.": [[24000.0], ""],
            "4.3 Containers heavier than 24 t will not be accepted without prior written approval.": [[24000.0], ""],
            "4.3 未经总包书面同意，每柜毛重不得超过24吨。": [[24000.0], ""],
            "4.3 The mass of each container shall be declared in writing and shall not exceed 24 t.": [[24000.0], ""]})

    def test_20_the_line_above_a_list_belongs_to_its_items(self):
        limits = [[24000.0], [("stillage", 2000.0)]]
        self.same("limits_kg package_pairs", {
            "2.2 Mass limits:\n(a) each loaded container: 24 t gross;\n(b) each stillage: 2 t.\nThe limit may be raised to 26 t only in writing.": limits,
            "4.3 The following limits shall not be exceeded:\n(a) each loaded container 24 t gross;\n(b) each stillage 2 t.": limits,
            "4.3 Maximum weights:\n- loaded container: 24 t gross\n- stillage: 2 t": limits,
            "4.3 Weight restrictions\n4.3.1 Loaded containers: 24 t gross.\n4.3.2 Stillages: 2 t.": limits,
            "4.3 限重要求：\n（1）每柜总重24吨；\n（2）每架2吨。": [[24000.0], [("frame", 2000.0)]],
            # the words end with the list, and a "not" or a "minimum" above it counts as well
            "4.3 Mass limits:\n(a) each loaded container: 24 t gross;\n4.4 Each stillage weighs 250 kg.": [[24000.0], []],
            "4.3 Minimum loads:\n(a) each container: 10 t.": [[], []],
            "4.3 Exceptions:\n(a) containers up to 26 t.": [[], []],
            "4.9 Limits\n(a) The gross mass of each loaded container shall not exceed 24 t.": [[24000.0], []]})                    # as before
        self.assertEqual(self.read("4.3 The following containers will not be accepted:\n(a) 20GP;\n(b) 40GP.")["allowed"], [])
        self.assertEqual(self.read("4.3 Containers shall be one of:\n(a) 20GP;\n(b) 40GP.")["allowed"], ["20GP", "40GP"])         # as before
        # a table's column does the same as a line above a list
        table = "\n| Item | Allowed | Not allowed |\n|---|---|---|\n| Containers | 40HQ | 20GP |"
        got = self.read(table)
        self.assertEqual((got["allowed"], got["refused"]), (["40HQ"], ["20GP"]))

    # 22: a container clause about something else stopped the plan
    def test_22_offices_and_sizes_do_not_undo_the_type(self):
        from packing_assistant.tender_packing_link import container_decision

        known = ["20GP", "40GP", "40HQ", "45HQ"]
        for other in ("4.2 Site offices shall be 20 ft containers supplied by the Main Contractor.", "4.2 Temporary toilets are 20 ft containers.",
                      "4.2 Refuse containers (20 ft) shall be emptied weekly.", "4.2 现场办公室采用20尺集装箱。",
                      "4.2 The Main Contractor provides one 20 ft container as a tool store."):
            with self.subTest(other=other):
                found = clauses(self.HEAD + "4.1 Panels shall be shipped in 40HQ containers.\n" + other)
                self.assertEqual((container_decision(found, known)["type"], [c["cite"] for c in found]), ("40HQ", ["Clause 4.1"]))
        # a size in another clause has its own row and stops nothing
        gate = clauses(self.HEAD + "4.1 Panels shall be shipped in 40HQ containers.\n4.2 The site can receive 40-foot containers, but 45-foot "
                                   "containers are too long for the gate.")
        self.assertEqual((container_decision(gate, known)["type"], gate[1]["sizes"], gate[1]["refused"]), ("40HQ", ["40 ft"], ["45 ft"]))
        yard = clauses(self.HEAD + "4.1 Panels shall be shipped in 40HQ containers.\n4.2 The yard has room for two 20-foot containers.")
        self.assertEqual((container_decision(yard, known)["type"], yard[1]["sizes"]), ("40HQ", ["20 ft"]))
        for text, kind in (("4.1 Panels shall be shipped in 20' or 40' HC containers.", None),                                    # as before
                           # (was None - a person chooses - until the third round: the 20GP is for the brackets, and the plan loads the panels)
                           ("4.1 Panels shall be shipped in 40HQ containers.\n4.2 Brackets shall be shipped in 20GP containers.", "40HQ"),
                           ("4.2 Brackets shall be shipped in 20GP containers.", None),
                           ("4.1 20GP containers shall be delivered to the gate at the site office.", "20GP")):
            with self.subTest(text=text):
                self.assertEqual(container_decision(clauses(self.HEAD + text), known)["type"], kind)

    # B: a clause with its chapter in front was taken for a heading
    def test_b_the_chapter_in_front_of_a_clause_number(self):
        text = "第四章 4.3.2 单元板块应竖直放置于专用钢架，每个钢架连同板块总重不得超过 1800kg，禁止叠放。"
        padding = "\n\n第九章 其他\n\n" + "\n".join(f"9.{i} 与本项目有关的一般说明文字，编号为{i}。" for i in range(500))
        for name, tender in (("short text", text), ("document", "第三章 价格\n3.1 单价固定。\n" + text + padding)):
            with self.subTest(name):
                got = self.read(tender, head="")
                self.assertEqual((got["cites"], got["package_pairs"], got["unmodelled"]),
                                 (["Clause 4.3.2"], [("frame", 1800.0)], ["steel frames (专用钢架)", "upright transport", "no stacking"]))
        for text, cite in (("第四章 包装运输 4.3 单元板块应竖直放置。", "Clause 4.3"), ("Section 4 4.3.2 The Subcontractor shall ship all panels upright.", "Clause 4.3.2"),
                           ("Section 4 Packing and Transport 4.3 Panels shall be transported upright.", "Clause 4.3"),
                           ("Section 4.3.2 Panels shall be transported upright.", "Section 4.3.2"),
                           ("Part C Clause 12.3(b) Panels shall be transported upright.", "Part C Clause 12.3(b)")):              # as before
            with self.subTest(text=text):
                self.assertEqual(self.read(text, head="")["cites"], [cite])
        # a heading that itself asks for something and that nothing uses is listed; a plain heading is not
        from packing_assistant.tender_packing_link import logistics_clauses

        for text, listed in (("SECTION 5 DELIVERY - THE SUBCONTRACTOR SHALL KEEP THE GATE CLEAN", 1), ("SECTION 5 DELIVERY", 0)):
            for tender in (text, "SECTION 1 GENERAL\n" + "General words.\n" * 700 + text):
                left = []
                logistics_clauses(tender, "itt.md", not_used=left)
                self.assertEqual(len(left), listed, text)

    # C: the refusal of one type took every type of the sentence with it
    def test_c_a_refusal_belongs_to_its_own_part(self):
        from packing_assistant.tender_packing_link import container_decision

        self.same("allowed refused", {
            "4.3.1 单元板块一律采用 40 尺高柜（40HQ）装运，不接受开顶柜和框架柜。": [["40HQ"], ["FR", "OT"]],
            "4.3.1 采用40HQ，不得使用开顶柜。": [["40HQ"], ["OT"]],
            "4.3.1 一律采用40HQ，开顶柜、框架柜不予接收。": [["40HQ"], ["FR", "OT"]],
            "4.3.1 本工程不接受拼箱，全部采用40HQ整柜。": [["40HQ"], []],
            "4.3.1 采用40HQ，不接受其他柜型。": [["40HQ"], []],
            "4.3.1 严禁使用破损集装箱，柜型为40HQ。": [["40HQ"], []],
            "4.3.1 优先采用40HQ，条件不允许时可采用40GP。": [["40HQ"], ["40GP"]],
            "4.3.1 Panels shall not only be shipped in 40HQ containers but also be shrink-wrapped.": [["40HQ"], []],
            "4.3.1 Either 20GP or 40HQ containers may be used but no open top containers unless the panels cannot be accommodated otherwise.":
                [["20GP", "40HQ"], ["OT"]],
            "4.3.1 单元板块采用40HQ装运，竖直放置，不得平放。": [["40HQ"], []],
            "4.3.1 Panels shall be shipped in 40HQ containers, but open top containers are not accepted.": [["40HQ"], ["OT"]],
            "4.3.1 Use 40HQ containers, not 20GP or 40GP.": [["40HQ"], ["20GP", "40GP"]],
            "4.3.1 20GP, 40GP and open top containers are not accepted, use 40HQ.": [["40HQ"], ["20GP", "40GP", "OT"]],
            "4.3.1 Panels shall be shipped in 40HQ; open top and flat rack containers are not accepted.": [["40HQ"], ["FR", "OT"]]})  # as before
        # the 40GP is the way out, not a refused type: the clause is quoted as unclear about it, not as refusing it
        self.same("refused unclear", {"4.3.1 优先采用40HQ，条件不允许时可采用40GP。": [["40GP"], ["40GP"]], "4.3.1 采用40HQ，不得使用40GP。": [["40GP"], []]})
        # a refusal in the next sentence beats the offer, a "not" about something else does not
        self.same("allowed refused", {
            "4.3.1 Panels shall be shipped in 40HQ containers. 40HQ containers, owing to the gate height, cannot be accepted at Gate 2.": [[], ["40HQ"]],
            "4.3.1 Panels shall be shipped in 40HQ containers. The 40HQ containers shall not be stacked on Site.": [["40HQ"], []],
            "4.3.1 Panels shall be shipped in 40HQ containers. Stacking of 40HQ containers is prohibited.": [["40HQ"], []]})
        # where the parts cannot be told apart the whole sentence goes to a person; the clause a person then chooses by is cited
        known = ["20GP", "40GP", "40HQ", "45HQ"]
        for text in ("4.8 Panels shall be shipped in 40HQ containers and shall not be stacked.", "4.8 40HQ集装箱，因工地限高，不得使用。",
                     "4.8 20GP containers may be used instead of 40HQ."):
            with self.subTest(text=text):
                found = clauses(self.HEAD + text)
                self.assertIsNone(container_decision(found, known)["type"])
                self.assertIn("40HQ", found[0]["unclear"])
                self.assertEqual(container_decision(found, known, "40HQ")["clause"], "4.8")

    # D: hours and the height of the gate in Chinese, and which floors share a container
    def test_d_hours_height_and_floors(self):
        self.same("access_terms", {
            "4.6 货车只准在 21:00 至次日 05:30 之间进入工地，工地门口道路限高 4.2 米。": ["delivery hours 21:00 至次日 05:30", "限高 4.2 米"],
            "4.6 Vehicles enter by Gate 2; headroom 4.2 m at the gate.": ["headroom 4.2 m"],
            "4.6 The headroom at the site gate is 4.2 m.": ["headroom at the site gate is 4.2 m"],
            "4.6 Vehicles shall not exceed 12 m in length and 4.2 m in height.": ["vehicle height 4.2 m"],
            "4.6 工地入口净高4.5米。": ["净高4.5米"],
            "4.6 周六、周日及公众假期不得进场。": ["周六、周日及公众假期不得进场"],
            "4.6 吊顶净高2.35米。": [],                                                            # a ceiling is no gate
            "4.6 市区道路白天限行。": ["限行"]})                                                    # as before
        for text in ("同一柜内不得混装两个以上楼层。", "No container shall hold panels of more than two floors.", "每柜只装同一楼层的板块。",
                     "Panels for different floors shall not be mixed in one container.", "Each container shall carry panels for one floor only."):
            with self.subTest(text=text):
                got = self.read("4.6 " + text)
                self.assertEqual((got["kinds"], got["notice_terms"]), (["delivery_sequence"], [f'"{text}"']))
        self.assertEqual(self.read("4.6 Panels shall be delivered floor by floor.")["notice_terms"], [])                       # as before

    # E: "fumigation" for every clause that names ISPM 15
    def test_e_ispm_15_is_no_fumigation(self):
        ispm = "ISPM 15 treatment of timber packaging"
        self.same("unmodelled", {
            "14.2.5 Timber packaging shall be heat treated to ISPM 15": [ispm], "14.2.5 All timber dunnage shall comply with ISPM No. 15.": [ispm],
            "14.2.5 木箱应经热处理。": [ispm], "14.2.5 Timber crates shall be fumigated or heat treated to ISPM 15.": [ispm, "fumigation"],
            "14.2.5 Heat-treated glass panels shall be packed upright.": ["upright transport"],
            "14.2.5 木箱应经熏蒸处理。": ["fumigation"]})                                            # as before

    def test_a_short_text_and_a_document_read_alike(self):
        # a long tender goes through the document reader: the same clauses, the same reading
        padding = "\n\nSECTION 9 GENERAL\n" + "\n".join(f"9.{i} General words about nothing that matters to anybody, item {i}." for i in range(150))
        head = "SECTION 4 PACKING, TRANSPORT AND DELIVERY\n"
        for text in ("4.3 Mass limits:\n(a) each loaded container: 24 t gross;\n(b) each stillage: 2 t.\n4.4 Each stillage weighs 250 kg.",
                     "4.3 No deliveries shall be made\nbetween 7.30 am and 9.30 am.", "4.3 Each loaded container shall not exceed\n24 t gross.",
                     "4.3 The following containers will not be accepted:\n(a) 20GP;\n(b) 40GP.", "4.3 Stillages weigh 250 kg and carry up to 1,500 kg each.",
                     "4.3 Panels shall not be stacked unless separated by timber battens."):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, head), self.read(text + padding, head))

    def test_no_mass_figure_beside_another_kind_is_silent(self):
        # words of the trade thrown together at random (fixed seed): whatever comes out, no figure of a clause with a row disappears,
        # and no type is both offered and refused
        import random

        from packing_assistant.tender_packing_link import _mass_figures

        words = ("each every no the stillage stillages crates panels container containers 40HQ 20GP open top truck vehicles crane lashing point floor "
                 "shall must may not exceed be more than less below under over maximum limited to up weigh tare including excluding cargo of per in on with "
                 "and or but unless except approved in writing accepted rejected refused , ; . : ( ) deliveries upright stacked need 每个 每柜 每架 铁架 板块 连同 "
                 "总重 自重 不得 不宜 无需 超过 上限 以内 送货").split() + ["2 t", "24 t", "1,500 kg", "500 kg/m2", "10 t of panels", "between 7 am and 9 am", "24吨", "2吨"]
        rng = random.Random(20261224)
        for _ in range(1200):
            text = "4.2 " + " ".join(rng.choice(words) for _ in range(rng.randint(3, 40)))
            for c in clauses(self.HEAD + text):
                taken = {round(kg, 1) for key in ("limits_kg", "package_limits_kg", "vehicle_limits_kg") for kg in c.get(key) or []}
                lost = [kg for kg, _, _ in _mass_figures(c["text"]) if round(kg, 1) not in taken]
                self.assertTrue(not lost or c.get("unplaced_text") or c.get("dense"), text)
                self.assertFalse(set(c.get("allowed") or []) & set(c.get("refused") or []), text)

    def test_the_second_round_stays_fast(self):
        import time

        n = 130_000
        many = ("Each stillage loaded with panels shall not exceed 2 t and shall be packed upright.", "No deliveries between 7.30 am and 9.30 am, 5 pm to 8 pm.",
                "Panels shall be shipped in 40HQ containers, open top and flat rack containers are not accepted.",
                "每个 A 字架连同板块总重不得超过 1200 公斤，板块不得叠放。", "Stillages shall not be stacked more than two high unless approved in writing.")
        for name, text in (("clauses", "\n".join(f"4.{i} {many[i % 5]}" for i in range(2200))),
                           ("items", "4.9 Mass limits:\n" + "\n".join(f"({i % 98 + 1}) each loaded container: {i % 20 + 5} t gross;" for i in range(4000))),
                           ("chapters", "\n".join(f"第四章 包装运输 4.{i} 每个铁架连同板块总重不得超过2吨，不得叠放。" for i in range(1, 2500))),
                           ("types", "4.8 containers " + "40HQ, 20GP not accepted, " * (n // 25)), ("not", "4.7 containers " + "not no never " * (n // 13)),
                           ("stacked", "4.7 panels in crates " + "shall not be stacked, " * (n // 22)),
                           ("hours", "4.6 " + "no deliveries 7 am to 9 am, " * (n // 28)),
                           ("days", "4.6 Deliveries only " + "Monday, Tuesday, Saturday, " * 12 + "x 9 am to 5 pm."),
                           ("adverbs", "4.1 40HQ containers are " + "only " * 40 + "odd."),
                           ("insertions", "4.1 containers shall, not, " * (n // 27)), ("types before a verb",
                            "4.1 40HQ containers, 20GP, " + "being high, " * (n // 12) + "are no good."), ("without",
                            "4.7 without " + "timber " * (n // 7) + "stillages")):
            with self.subTest(name):
                start = time.process_time()
                clauses(text[:n], "big.md")
                self.assertLess(time.process_time() - start, 5.0)


class ThirdRound(unittest.TestCase):
    """What the last trial met (25 Dec 2026): 90 chapters of a tester, a Chinese logistics user and a Singapore user. The other side now quotes every
    clause, so what still does harm is a wrong number that steers the plan, a wrong clause reference, another clause's words, a wrong container type
    and a clause that disappears. Each finding stands here with other wordings of its own, English and Chinese, and with what must read as before."""

    HEAD = "5 Packing, transport and delivery\n"

    def read(self, text, head=None):
        """All clauses of a text in one."""
        from packing_assistant.tender_packing_link import logistics_clauses

        self.left = []
        found = logistics_clauses((self.HEAD if head is None else head) + text, not_used=self.left)
        lists = ("package_pairs", "limits_kg", "vehicle_limits_kg", "limit_for", "load_rules", "allowed", "sizes", "refused", "unclear", "access_terms", "unmodelled")
        got = {key: [x for c in found for x in c.get(key) or []] for key in lists}
        got.update(max_panels=min([c["max_panels"] for c in found if c.get("max_panels")], default=None), gear_included=any(c.get("gear_included") for c in found),
                   laid_flat=any(c.get("laid_flat") for c in found), quoted=" ".join(c.get("unplaced_text") or "" for c in found), cites=[c["cite"] for c in found], found=found)
        return got

    def each(self, key, cases, **head):
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.read(text, **head)[key], want)

    def nobody_s(self, *texts, **head):
        """The figure steers nothing, and the sentence stands in front of a person."""
        for text in texts:
            with self.subTest(text=text):
                got = self.read(text, **head)
                self.assertEqual((got["package_pairs"], got["limits_kg"]), ([], []))
                self.assertTrue(got["quoted"])

    def test_1_a_limit_on_other_goods_is_not_the_panels(self):
        self.nobody_s("5.2 Loose items such as sealant and fixings shall be delivered on pallets of not more than 1,000 kg.",
                      "5.2 Fixings and sealant shall be delivered on pallets. Each pallet shall not exceed 1,000 kg.", "5.2 Crates of accessories shall not exceed 500 kg each.",
                      "5.2 Pallets for fixings, brackets and tools: max. 1 t each.", "5.2 Canopy steelwork: 40' flat racks, bundles of max. 3 tonnes.",
                      "5.2 配件及密封胶用托盘包装，每托重量不超过1吨。", "5.2 散件用托盘打包，托盘总重不大于800kg。", "5.4 Accessories\n5.4.1 Each pallet shall not exceed 800 kg.")
        # what goes along with the panels is no other goods, and one clause may speak of both
        self.each("package_pairs", {"5.2 Each stillage, including brackets and dunnage, shall not weigh more than 2,000 kg.": [("stillage", 2000.0)],
                                    "5.2 Stillages shall not exceed 2 t, including fixings.": [("stillage", 2000.0)],
                                    "5.2 每个周转架连同板块及配件的重量不得超过2吨。": [("frame", 2000.0)],
                                    "5.2 单元板块用钢架包装，每架毛重不得超过3吨；配件用木箱包装，每箱毛重不得超过1吨。": [("frame", 3000.0)],
                                    "5.2 A loaded stillage shall not exceed 2.5 t.\n5.3 Crates with brackets shall not exceed 500 kg.": [("stillage", 2500.0)]})
        # nor is the container of the accessories the one the panels are planned in
        from packing_assistant.tender_packing_link import container_decision

        got = self.read("5.1 The panels shall be shipped in 40HQ containers.\n5.2 20ft containers may be used for accessories and brackets.")
        self.assertEqual(container_decision(got["found"])["type"], "40HQ")
        self.assertIsNone(container_decision(self.read("5.2 20GP containers shall be used for brackets.")["found"])["type"])
        # a word for an accessory that is none: screws that close the crate, an annex, the fixing of the cargo, a lorry; and the next sentence's container
        self.each("package_pairs", {"5.2 Crates shall be closed with screws and shall not weigh more than 2 t.": [("crate", 2000.0)], "5.2 Each crate shall be openable without tools and shall not exceed 1.5 t.": [("crate", 1500.0)],
                                    "附件3 包装运输要求\n1、每架总重不超过2吨。": [("frame", 2000.0)], "5.4 Fixing of cargo\n5.4.1 Each pallet shall not exceed 1 t.": [("pallet", 1000.0)]})
        self.each("limits_kg", {"5.2 Fixings shall be delivered in the first container. The gross weight of each container shall not exceed 24 t.": [24000.0]})
        self.nobody_s("5.4 包装箱可以两层堆放，上层重量不得超过1吨。", "5.4 Crates stacked on top shall not exceed 500 kg.")                  # what may stand on top is no limit of every crate

    def test_1_a_limit_on_a_machine_that_installs_or_cleans(self):
        self.nobody_s("8.1 Panels shall be installed by mini crane with a capacity of 1 tonne.", "8.2 No lift shall exceed 900 kg.", "8.1 The panels are hung one by one by a monorail hoist limited to 800 kg.",
                      "8.1 Units shall be installed by spider crane, SWL 995 kg.", "8.1 吊篮载重不得超过500公斤。", "8.1 单轨吊额定起重量不小于1吨。",
                      "8.1 采用小型吊机安装，单次吊装重量不得超过800公斤。", head="8 Installation\n")
        self.nobody_s("9.1 The building maintenance unit shall have a safe working load of 250 kg.", "9.1 The gondola shall not carry more than 300 kg per lift.", "9.1 擦窗机额定载重250公斤。", head="9 Maintenance\n")
        # a minimum is no limit
        self.nobody_s("5.2 The crane shall have a capacity of at least 5 t.", "5.2 塔吊起重能力应不低于3吨。", "5.2 A hoist of not less than 2,000 kg is required for the stillages.")
        # as before: what unloads the stillages limits them, and so does a lift under a heading of its own
        self.each("package_pairs", {"5.2 Stillages are unloaded by a mini crane with a capacity of 1.5 tonnes.": [("lift", 1500.0)], "5.2 No single lift shall exceed 2,000 kg.": [("lift", 2000.0)],
                                    "5.2 Each frame loaded with panels shall not weigh more than 1.5 tons as the passenger hoist is rated at 2 tons.": [("frame", 1500.0)]})

    def test_1_9_a_container_limit_names_its_container(self):
        two = self.read("5.2 40HQ containers shall not exceed 26 tonnes gross.\n5.3 20GP containers with accessories shall not exceed 12 tonnes gross.\n5.4 Each container shall not exceed 28 t.")
        self.assertEqual([(c["limits_kg"], c["limit_for"]) for c in two["found"]], [([26000.0], ["40HQ"]), ([12000.0], ["20GP"]), ([28000.0], [])])
        table = self.read("3.2 集装箱限重：\n\n| 柜型 | 每柜总重 |\n| --- | --- |\n| 20GP | 不超过 17.5 吨 |\n| 40尺高柜 | 不超过 22 吨 |", head="3 包装运输\n")
        self.assertEqual([(c["limits_kg"], c["limit_for"]) for c in table["found"] if c.get("limits_kg")], [([17500.0], ["20GP"]), ([22000.0], ["40HQ"])])
        self.each("limit_for", {"5.2 采用20尺柜时，每柜总重不超过18吨。": ["20 ft"], "5.2 For 20GP the gross weight is limited to 17.5 t.": ["20GP"],
                                "5.2 45HQ containers are refused. The gross weight of each container shall not exceed 24 t.": []})

    def test_3_the_most_panels_in_ordinary_words(self):
        self.each("max_panels", {
            "5.2 The number of panels per stillage shall not exceed 2.": 2, "5.2 Maximum panels per stillage: 3.": 3, "5.2 Stillages shall not hold more than three units.": 3,
            "5.2 The panels are to be packed 3 per stillage.": 3, "5.2 Each stillage shall contain 3 panels.": 3, "5.2 Panels shall be packed three to a stillage.": 3, "5.2 Max 3 panels/stillage.": 3,
            "5.2 Only one panel shall be packed in each crate.": 1, "5.2 Not more than two (2) panels are allowed on any one pallet.": 2, "5.2 Units shall be transported vertically in cassettes of up to 8 units.": 8,
            "5.2 Not less than 4 and not more than 6 panels per stillage.": 6, "| Item | Limit |\n|---|---|\n| Maximum number of panels per stillage | 2 |": 2,
            "| Item | Limit |\n|---|---|\n| Units per stillage | max. 2 |": 2,
            "5.2 每架装 5 块。": 5, "5.2 单元板块采用木箱包装，每箱装 4 块。": 4, "5.2 每托不多于 6 块。": 6, "5.2 每架装板不少于 4 块、不多于 6 块。": 6, "5.2 每架以 4～6 块为宜。": 6, "5.2 按5块一架包装。": 5,
            "5.2 每个插放架放6块单元体。": 6, "5.2 每个 stillage 不多于 4 块。": 4, "| 项目 | 要求 |\n|---|---|\n| 每架块数 | 不超过 6 块 |": 6, "| 名称 | 参数 |\n|---|---|\n| 周转架装板数量 | 最多4块 |": 4,
            # and no number of something else
            "5.2 Storage is charged at £15 per stillage per week.": None, "5.2 Maximum weight per stillage: 1.5 ton.": None, "5.2 The net weight of the panels in each stillage shall not exceed 1,000 kg.": None,
            "5.2 每个钢架不超过2千公斤。": None, "5.2 每架板块重量不超过400公斤。": None, "A34/160 Frames are to be returned to the factory.": None, "5.2 Crates shall not be stacked more than two high.": None})

    def test_3_a_number_the_plan_does_not_keep_is_handed_on(self):
        for text in ("5.2 Not more than four stillages shall be loaded in one container.", "5.2 A container holds 16 panels.", "5.2 No more than 6 panels per truck.", "5.2 采用 40 尺高柜装运，每柜装载板块不得超过 12 块。",
                     "5.2 每个集装箱限装6个钢架。", "5.2 每车装2个插放架。", "5.2 采用40HQ集装箱，每箱装20块。",                                              # per container, per truck
                     "5.2 Stillages shall not be higher than 1.8 m so that they pass under the scaffold.", "5.2 The maximum size of a crate is 3.5 x 1.2 x 2.2 m.", "5.2 架体外形尺寸不得超过 4.5 m × 1.1 m × 2.3 m。",
                     "5.2 木箱高度不得超过2.2米。",                                                                                                      # the size of what holds the panels
                     "5.2 At least 2 panels per stillage.", "5.2 Fewer than 5 panels per stillage.", "5.2 Panels over 3 m high: 2 per stillage.", "5.2 每个A字架每侧放3块。", "5.2 3 panels per side of each A-frame."):
            with self.subTest(text=text):
                got = self.read(text)
                self.assertEqual((got["load_rules"], got["max_panels"]), ([text[4:]], None))
                self.assertIn("handling", got["found"][0]["kinds"])
        towers = self.read("5.2 Each stillage shall hold not more than 5 panels. For panels of Tower B each stillage shall hold not more than 3 panels.")
        self.assertEqual((towers["max_panels"], len(towers["load_rules"])), (3, 2))                    # the lower one for all, and a person sees both
        both = self.read("5.2 单元板块采用 A 字架竖放，每架装 5 块，每柜装 4 架。")
        self.assertEqual((both["max_panels"], both["load_rules"]), (5, ["单元板块采用 A 字架竖放，每架装 5 块，每柜装 4 架。"]))
        self.each("load_rules", {text: [] for text in ("5.2 No more than 4 panels shall be placed on any stillage.", "5.2 Panels shall be packed in stillages with 20 mm foam pads.",
                                                       "5.2 Each stillage shall be marked with the panel numbers and its gross weight.", "5.1 The panels shall be shipped in 40HQ containers, 4 panels per stillage.",
                                                       "5.2 The height clearance at the gate is 4.2 m.", "5.2 每架总重不得超过 2.5 吨。")})

    def test_4_a_mass_in_words(self):
        self.each("package_pairs", {f"5.2 The gross weight of each loaded stillage shall not exceed {said}.": [("stillage", kg)] for said, kg in (
            ("one (1) tonne", 1000.0), ("1 (one) tonne", 1000.0), ("two tonnes", 2000.0), ("one and a half tonnes", 1500.0), ("2te", 2000.0), ("1.2te", 1200.0), ("1½ tonnes", 1500.0), ("1-1/2 tonnes", 1500.0),
            ("one thousand five hundred kilograms", 1500.0), ("half a tonne", 500.0))})
        self.each("package_pairs", {"5.2 每架总重不得超过一（1）吨。": [("frame", 1000.0)], "5.2 每架总重不得超过2（贰）吨。": [("frame", 2000.0)]})
        self.each("limits_kg", {"5.2 The gross weight of each loaded container shall not exceed twelve (12) tonnes.": [12000.0], "5.2 The gross weight shall be capped at 12,000 kg per container.": [12000.0],
                                "5.2 The gross weight of each container shall not exceed twenty-four (24) tonnes.": [24000.0]})
        self.nobody_s("5.2 The gross weight of each loaded container shall not exceed one (10) tonnes.")            # which of the two?

    def test_5_every_frame_that_carries_panels_is_a_frame(self):
        words = ("周转架", "运输架", "专用架", "专用钢制运输架", "转运架", "板块架", "插放架", "摆放架", "铁架", "A 型架")
        self.each("package_pairs", {f"5.2 每个{word}装载板块后的总重不得超过 1.8 吨。": [("A-frame" if "A" in word else "frame", 1800.0)] for word in words})
        self.each("package_pairs", {
            "5.2 The panels shall be packed upright in steel transport frames. Each frame loaded with panels shall not weigh more than 1 tonne.": [("frame", 1000.0)],
            "5.2 Loaded frames shall be limited to 1,500 kg each.": [("frame", 1500.0)], "5.2 Rack + panels ≤ 2T.": [("rack", 2000.0)], "5.2 Each cage with its panels shall not exceed 1.5 t.": [("cage", 1500.0)],
            "5.2 Each wooden box shall not exceed 1.5 t.": [("crate", 1500.0)], "5.2 Each loaded trolley shall not exceed 900 kg.": [("trolley", 900.0)], "5.2 板块连同运输架的总重不得超过 1.8 吨。": [("frame", 1800.0)],
            "5.2 A maximum of 1 tonne on each stillage.": [("stillage", 1000.0)],
            # as before: the panel's own limit
            "5.2 No panel shall weigh more than 450 kg.": [("panel", 450.0)]})
        self.nobody_s("5.2 The frame of each window shall not weigh more than 60 kg.", "5.2 脚手架每层荷载不得超过2吨。", "5.2 每个支架承重不超过2吨。", "5.2 Window frames shall not weigh more than 60 kg.")

    def test_6_every_item_has_its_own_reference(self):
        nested = ("5.1 The Sub-Contractor shall comply with the following:\n(a) Containers:\n(i) containers shall be 40' HC;\n(ii) the gross weight of each loaded container shall not exceed 24 tonnes;\n"
                  "(b) Stillages:\n(i) each stillage shall hold not more than 4 panels;\n(ii) no loaded stillage shall weigh more than 2,000 kg.\n5.2 Deliveries shall be made between 9 am and 4 pm.")
        want = ["Clause 5.1(a)(i)", "Clause 5.1(a)(ii)", "Clause 5.1(b)(i)", "Clause 5.1(b)(ii)", "Clause 5.2"]
        padding = "\n\nSECTION 9 GENERAL\n" + "\n".join(f"9.{i} General words about nothing that matters to anybody, item {i}." for i in range(150))
        self.each("cites", {nested: want, "SECTION 5 PACKING\n" + nested + padding: want}, head="")              # as a short text and as a document
        got = self.read(nested, head="")
        self.assertEqual({c["clause"]: c["text"] for c in got["found"]}["5.1(b)(ii)"], "(ii) no loaded stillage shall weigh more than 2,000 kg.")
        # a heading of a group gives its words to the items under it: "Stillages" over "(ii) gross weight ... each"
        plain = self.read("5.2 Packing\n(a) Stillages\n(i) no more than 4 panels per stillage;\n(ii) gross weight not more than 2,000 kg each;\n(b) Containers\n(i) 40HQ only;\n(ii) not more than 24 tonnes gross each.")
        self.assertEqual((plain["package_pairs"], plain["limits_kg"], plain["cites"][-1]), ([("stillage", 2000.0)], [24000.0], "Clause 5.2(b)(ii)"))
        chinese = "一、包装运输\n（一）包装\n1、板块用 A 字架竖放。\n2、每架总重不超过 2.5 吨。\n（二）运输\n1、采用 40 尺高柜，每柜总重不超过 22 吨。\n2、每批到货提前 3 天书面通知。"
        want = ["Clause 一（一）1", "Clause 一（一）2", "Clause 一（二）1", "Clause 一（二）2"]
        cn_padding = "\n第六章 其他\n" + "\n".join(f"6.{i} 与本项目有关的一般说明文字，编号为{i}。" for i in range(300))
        self.each("cites", {chinese: want, "第五章 包装与运输\n" + chinese + cn_padding: want}, head="")
        self.each("cites", {"五、包装\n1、每架不超过4块；\n（1）板块竖直放置；\n（2）架子不得叠放。\n2、采用40HQ集装箱。": ["Clause 五、1", "Clause 五、1（1）", "Clause 五、1（2）", "Clause 五、2"],
                            "5.1 要求如下：\n（1）集装箱\n①采用40HQ集装箱；\n（2）钢架\n①每个钢架不超过4块。": ["Clause 5.1 (1) ①", "Clause 5.1 (2) ①"],
                            "第5.2条 采用40HQ集装箱运输。": ["第5.2条"],
                            "12.3(b) Panels shall be shipped in 40HQ containers.\n(i) Panels shall be packed upright.\n(c) Stillages shall not be stacked.": ["Clause 12.3(b)", "Clause 12.3(b)(i)", "Clause 12.3(c)"]}, head="")
        listed = self.read("(a) Containers\n1. 40' HC containers shall be used.\n2. The gross weight of each loaded container shall not exceed 24 tonnes.\n(b) Stillages\n1. Each stillage shall hold not more than 4 panels.\n"
                           "2. Gross weight not more than 2,000 kg each.", head="# 5 Packing\n")
        self.assertEqual([c.split(' "')[0] for c in listed["cites"]], ["item (a) 1", "item (a) 2", "item (b) 1", "item (b) 2"])
        self.assertEqual(listed["package_pairs"], [("stillage", 2000.0)])

    def test_6_two_sections_with_the_same_numbers(self):
        text = "Section 5 Site rules\n1.1 Hoarding shall be painted.\n1.2 Site hours are 8 am to 6 pm.\nSection 6 Delivery\n1.1 Panels shall be shipped in 40HQ containers.\n1.2 The gross weight of each loaded container shall not exceed 24 tonnes."
        got = self.read(text, head="")
        self.assertEqual({c["cite"]: c["kinds"][0] for c in got["found"]}, {"Section 5 Clause 1.2": "site_access", "Section 6 Clause 1.1": "container_type", "Section 6 Clause 1.2": "gross_mass"})
        self.assertEqual(len({c["clause"] for c in got["found"]}), 3)
        self.assertEqual(self.read("Section 5 Delivery\n5.1 Panels shall be shipped in 40HQ containers.\nSection 6 General\n6.1 Payment is monthly.", head="")["cites"], ["Clause 5.1"])        # as before

    def test_8_two_figures_for_one_lift(self):
        self.each("package_pairs", {"5.2 The hoist has a capacity of 2,000 kg. The load to be lifted, including the lifting gear, shall not exceed 1,600 kg.": [("lift", 1600.0)],
                                    "5.2 Hoist capacity 2,000 kg; loads hoisted shall be kept under 1.5 t.": [("lift", 1500.0)], "5.2 塔吊额定起重量3吨，每次吊装重量不得超过2.5吨。": [("lift", 2500.0)],
                                    "5.2 The tower crane lifts 4 t at 25 m and up to 2.5 t at 45 m.": [("lift", 2500.0)]})
        self.each("gear_included", {"5.2 No single lift, including the stillage and the lifting gear, shall exceed 2,000 kg.": True, "5.2 The load to be lifted shall not exceed 2.5 t including slings and spreader.": True,
                                    "5.2 每吊重量（含吊具、钢丝绳）不超过2.5吨。": True, "5.2 No single lift shall exceed 2,000 kg.": False, "5.2 Maximum lift: 2 t excluding lifting gear.": False, "5.2 吊装重量不含吊具不得超过2吨。": False})

    def test_9_hours_that_are_not_the_deliveries(self):
        for text in ("The site is open from 8 am to 6 pm, but deliveries shall arrive before 4 pm.", "Deliveries from 5 pm to 10 pm need prior approval.", "Night deliveries between 11 pm and 5 am are subject to an LTA permit.",
                     "Deliveries between 7 pm and 9 pm on request only.", "工地开放时间为8:00至18:00，送货车辆须在16:00前到达。", "17:00至22:00送货须经总包批准。", "Deliveries shall arrive before 4 pm.", "送货车辆应在上午10点前到达。",
                     "Vehicles shall not exceed 12 m in length."):
            with self.subTest(text=text):
                self.assertEqual(self.read("5.2 " + text)["access_terms"], [f'"{text}"'])
        asked = self.read("5.2 Out-of-hours deliveries (18:00 - 22:00) can be arranged with 5 days' notice.")["access_terms"]
        self.assertFalse([t for t in asked if t.startswith("delivery hours")])
        self.each("access_terms", {"5.2 Vehicles shall not exceed 18 tonnes gross.": [], "5.2 Deliveries shall be made between 9 am and 4 pm.": ["delivery hours between 9 am and 4 pm"],
                                   "5.2 Deliveries are allowed from 9 am to 5 pm, Mondays to Fridays.": ["delivery hours from 9 am to 5 pm, Mondays to Fridays"], "5.2 Clauses 4.10 to 4.12 apply to every delivery.": []})

    def test_10_a_type_and_the_reason_for_it(self):
        from packing_assistant.tender_packing_link import container_decision

        self.each("sizes", {text: ["20 ft"] for text in ("5.1 Only 20 ft containers can be used because the access road is not wide enough for longer trailers.", "5.1 As the gate is too narrow for long trailers, only 20 ft containers can be used.",
                                                         "5.1 20-foot containers only: the service road does not allow a 40-foot trailer to turn.", "5.1 The Sub-Contractor shall use 20 ft containers since 40 ft trailers cannot enter the site.",
                                                         "5.1 40-foot containers cannot turn into the Site. Panels shall be brought to Site in 20-foot containers.", "5.1 40尺柜无法在工地门口转弯，应采用20尺柜。")})
        self.each("refused", {"5.1 40-foot containers cannot turn into the Site. Panels shall be brought to Site in 20-foot containers.": ["40 ft"], "5.1 Panels shall come in 20 ft containers because a 40 ft container does not fit through the gate.": ["40 ft"],
                              "5.2 因隧道限高，不允许使用高柜。": ["HQ"], "5.2 40HQ containers cannot be used because the gate is too low.": ["40HQ"]})
        first = "5.1 The panels shall be shipped in 40HQ containers.\n"
        for other, kind in (("5.2 40HQ containers will not be allowed to enter the site before 9 am.", "40HQ"), ("5.2 40HQ containers shall not remain on site for more than 2 hours.", "40HQ"),
                            ("5.2 Any container other than 40HQ needs the Main Contractor's written consent.", "40HQ"), ("5.2 不允许使用高柜。", None), ("5.2 40-foot containers cannot turn into the site.", None),
                            ("5.2 40HQ containers are not accepted.", None)):
            with self.subTest(other=other):
                self.assertEqual(container_decision(self.read(first + other)["found"])["type"], kind)
        site = self.read("5.1 40-foot containers cannot turn into the Site. Panels shall be brought to Site in 20-foot containers.")["found"]
        self.assertIn("names 20 ft containers without the type (20GP) and refuses 40 ft", container_decision(site)["reason"])
        self.assertIn("Clause 5.1 refuses it", container_decision(site, requested="40HQ")["reason"])
        self.assertEqual(container_decision(self.read("5.1 Any container other than 40HQ needs written consent.")["found"])["type"], "40HQ")
        self.assertEqual(container_decision(self.read("5.1 除尾货外均用40HQ。")["found"])["type"], "40HQ")

    def test_12_short_items_and_neutral_headings_do_not_vanish(self):
        self.read("5.2 The Sub-Contractor shall not:\n(a) deliver on Fridays\n(b) park lorries on the pavement\n(c) leave packaging on the floors overnight\n5.3 Deliveries shall be made between 9 am and 4 pm.")
        self.assertEqual([(u["cite"], u["text"]) for u in self.left], [("Clause 5.2(a)", "The Sub-Contractor shall not: (a) deliver on Fridays"),
                                                                       ("Clause 5.2(b)", "The Sub-Contractor shall not: (b) park lorries on the pavement"),
                                                                       ("Clause 5.2(c)", "The Sub-Contractor shall not: (c) leave packaging on the floors overnight")])
        self.read("5.2 送货时分包单位应：\n（1）派两名指挥人员\n（2）每次只进一辆车\n（3）由总包签收")
        self.assertEqual([u["cite"] for u in self.left], ["Clause 5.2 (1)", "Clause 5.2 (2)", "Clause 5.2 (3)"])
        self.read("7.2.2 Each stillage shall be marked with:\n(a) the unit reference and floor;\n(b) the gross mass; and\n(c) the lifting points.")
        self.assertEqual([u["cite"] for u in self.left], ["Clause 7.2.2(a)", "Clause 7.2.2(b)", "Clause 7.2.2(c)"])
        # an item that is used is quoted with the "not" above it
        turned = self.read("5.2 The Sub-Contractor shall not:\n(a) stack stillages in the loading bay;")["found"]
        self.assertEqual(turned[0]["text"], "The Sub-Contractor shall not: (a) stack stillages in the loading bay;")
        # a neutral heading: the clauses about the goods on their way, beside one that is used - not the glass, the drawings and the tests
        self.read("5 PARTICULAR REQUIREMENTS\n5.1 Goods shall be shipped in 40-foot HC containers.\n5.2 Panels shall be covered with waterproof sheeting during sea and road transport.\n"
                  "5.3 A joint inspection shall be carried out upon arrival.\n5.4 Transport insurance (warehouse to warehouse) shall be maintained until the panels are fixed.\n5.5 Glass shall be heat soaked and tested.\n"
                  "5.6 Shop drawings shall be delivered within 14 days.\n6 GLASS\n6.1 Panels damaged in transit shall be replaced.", head="")
        self.assertEqual([u["cite"] for u in self.left], ["Clause 5.2", "Clause 5.3", "Clause 5.4"])
        self.read("Schedule of Compliance\n\n| No. | Requirement |\n|---|---|\n| 1 | Goods shall be shipped in 40' HC containers. |\n| 2 | Panels shall be covered during transport. |\n| 3 | Sealant shall be tested. |", head="")
        self.assertEqual([u["text"] for u in self.left], ["| 2 | Panels shall be covered during transport. |"])

    def test_sg2_warehouse_to_warehouse_is_no_storage(self):
        for text, kept in (("5.4 Transport insurance (warehouse to warehouse) shall be maintained by the Sub-Contractor until the panels are fixed.", False), ("5.4 Insurance shall cover the goods from the supplier's warehouse to the site.", False),
                           ("5.4 保险范围为仓至仓，直至板块安装完毕。", False), ("5.4 Panels shall be kept in the Sub-Contractor's warehouse until called off.", True), ("5.4 板块存放于场外仓库。", True)):
            with self.subTest(text=text):
                self.assertEqual(any("storage" in c["kinds"] for c in self.read(text)["found"]) or not self.left, kept)

    def test_sg5_a_figure_with_the_prime_mover_is_a_vehicle_s(self):
        for text in ("5.2 The gross weight of the container including prime mover and trailer shall not exceed 38 tonnes.", "5.2 The container together with its trailer and prime mover shall not weigh more than 38 tonnes.",
                     "5.2 集装箱连同拖车总重不得超过38吨。"):
            with self.subTest(text=text):
                got = self.read(text)
                self.assertEqual((got["limits_kg"], got["vehicle_limits_kg"]), ([], [38000.0]))
        self.each("limits_kg", {"5.2 The gross weight of each container, excluding prime mover and trailer, shall not exceed 24 tonnes.": [24000.0],
                                "5.2 The gross mass of each container shall not exceed 30 t, and each delivery truck shall not exceed 38 t.": [30000.0],
                                "5.2 The gross weight of each container delivered on a truck shall not exceed 24 t.": [24000.0], "5.2 每个集装箱装载后的总重（包括集装箱自重、钢架及绑扎材料）不得超过24吨。": [24000.0],
                                "5.2 每柜毛重（含柜皮）限24吨。": [24000.0]})

    def test_cn7_flat_packing_is_said(self):
        self.each("laid_flat", {"5.2 Panels shall be transported lying flat on timber bearers.": True, "5.2 Panels shall be stacked horizontally on pallets.": True, "3.1 板块应水平放置在钢制托盘上运输，每托不多于 6 块。": True,
                                "5.2 板块水平叠放运输，每叠不超过5块。": True, "5.1 单元板块采用平放叠装。": True, "5.2 Panels shall not be laid flat.": False, "5.2 Panels may be laid flat.": False, "5.2 严禁水平放置。": False,
                                "5.2 板块竖直放置，不得平放。": False, "5.2 Panels shall be shipped on flat racks.": False})

    def test_sg8_a_pdf_with_letters_in_its_clause_numbers(self):
        from packing_assistant.tools.pdf_layout import rebuild

        beside = "SECTION C - PACKING\nC2.2  All timber used in packing shall be heat treated and stamped to ISPM 15.\nC2.3  The gross mass of each crate shall not exceed 2,500 kg.\nC4.1  Goods shall be shipped in 40' high cube containers.\n"
        apart = ("C2\nPacking\nC2.2\nAll timber used in packing shall be heat treated and marked in accordance with ISPM 15.\nC2.3\nThe gross mass of each crate shall not exceed 2,500 kg.\nC4.1\n"
                 "Goods shall be shipped in 40' high cube containers unless otherwise agreed.\nC4.2\nThe Sub-Contractor shall declare the verified gross mass (VGM) of each container to the\nshipping line.\n")
        for name, text in (("beside its text", beside), ("in a column of its own", apart)):
            with self.subTest(name):
                got = self.read(rebuild(text), head="")
                self.assertEqual({c["cite"]: c.get("package_pairs") for c in got["found"] if c.get("package_pairs")}, {"Clause C2.3": [("crate", 2500.0)]})
                self.assertIn("Clause C4.1", got["cites"])
        self.assertIn("Clause C4.2", got["cites"])
        # a sentence that goes on with a reference is no new clause
        self.assertIn("in accordance with Clause C2.3 and the drawings.", rebuild("C4.4 The Sub-Contractor shall pack all goods for the project in accordance with Clause\nC2.3 and the drawings.\n"))
        # the page mark of the PDF reader is no line of the tender
        self.read("〔第1页〕\n5 PACKING AND DELIVERY\n5.1 Panels shall be shipped in 40HQ containers.\n〔第2页〕\n5.2 The gate shall be kept clean.", head="")
        self.assertEqual([u["cite"] for u in self.left], ["Clause 5.2"])

    def test_the_third_round_stays_fast(self):
        import time

        n = 130_000
        for name, text in (("frames", "5.2 " + "每个专用钢制周转架装板块不超过六块，每柜装四架，" * (n // 60)), ("counts", "5.2 " + "not more than four panels per stillage and " * (n // 44)),
                           ("words", "5.2 stillage weight " + "one hundred and twenty two thousand " * (n // 38)), ("sizes", "5.2 crates " + "3.5 x 1.2 x 2.2 m, " * (n // 20)),
                           ("reasons", "5.1 40HQ containers because " * (n // 28)), ("items", "5.1 The following:\n" + "(a) Stillages\n(i) no more than 4 panels per stillage\n(ii) gross weight 2 t each\n" * (n // 90)),
                           ("clauses", "\n".join(f"5.{i} Each frame loaded with panels shall not weigh more than one (1) tonne and shall hold at most 4 panels." for i in range(1200)))):
            with self.subTest(name):
                start = time.process_time()
                self.read(text[:n], head="")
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
