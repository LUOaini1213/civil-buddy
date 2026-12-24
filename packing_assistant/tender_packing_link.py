"""Tender <-> packing, in one run and kept linked: the tender's logistics clauses, a loading plan made from the
real panel list under those clauses, and the English statements that answer them.

The partner's problem, in its words: the tender response and the outbound packing "run as two disconnected
exercises and need to stay linked". Bid statements on packing were not tied to a loading plan, and container
counts were not tied to the clauses they should satisfy. This module is the tie:

  tender file ──> logistics clauses (clause no., kind, limit)      container type taken FROM the clause
  panel list  ──> pack_ship_solve.run_plan (the demo's own path: conservation check, needs-human gates)
  both        ──> one matrix row per clause check, with status and the plan figure behind it
              ──> the English bid-book logistics section: every statement cites its clause and figure; what the
                  plan cannot support is a marked placeholder for a named person
              ──> tender-packing-link.json: statement -> clause -> plan figures -> sha256 of tender, list, plan

On a re-run the new record is compared with the previous one: every earlier statement is reported as changed,
unchanged or withdrawn, and the inputs that moved are named. No statement is carried forward silently.

Nothing the reader finds goes silent: a clause with a mass or container term in a transport or packing context
that it cannot place becomes a row for a person quoting it ("limit/requirement not placed"), and a tender with no
gross-mass or no securing clause gets a row saying so. A limit per stillage, crate, piece or crane lift is its own
row (per_package_limit) and a truck's GVW a site-access row: neither is ever compared with a container's gross mass.
A clause under a packing / transport / delivery heading that no kind takes is listed with its text ("not used").
Statements cite clauses the way the tender does ("Clause 4.9(a)", "Clause 4.4 (5)", "Part C Clause 12", "Table 4-1,
row 4.9"), a paragraph without a number by its first words - never by an invented number or a line number of ours.

Not modelled, and so never "covered": securing / lashing to the CTU Code, the design of a stillage, upright transport,
no-stacking rules, delivery sequencing, site access and delivery hours, storage, per-package / per-lift limits. When a
clause asks for stillages, A-frames or upright transport the planner is told so (packing_options["panel_stillage"]) and
its own assumption (packaging_model) is quoted beside the count. A plan that is not complete (can_fit is not true: crates
left out of the containers) evidences no type, count or mass, and the number the search stopped at is not a count. A person confirms the plan before any booking; submit_blocked stays true.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

SCHEMA = "tender.packing_link.v1"
LINK_FILE = "tender-packing-link.json"
REPORT_FILE = "tender-packing-link.md"
BIDBOOK_FILE = "bidbook.en.md"
PLAN_FILE = "pack-plan.json"
DEFAULT_CONTAINER = "40HQ"

# kinds of logistics clause, in the order their statements are numbered (S1, S2, ...; "S" for statement, so they never read as the line references L7, L15 of the tender matrix)
KINDS = ("container_type", "containers_used", "gross_mass", "per_package_limit", "securing", "handling", "crate_structure",
         "delivery_sequence", "site_access", "storage", "logistics_plan_submission", "unplaced")
KIND_TITLE = {
    "container_type": "Container type",
    "containers_used": "Containers used",
    "gross_mass": "Gross mass per loaded container",
    "per_package_limit": "Mass limit per stillage / crate / lift (not per container)",
    "securing": "Cargo securing / lashing",
    "handling": "Handling: stillages, upright, stacking, protection",
    "crate_structure": "Crate / frame structure",
    "delivery_sequence": "Delivery sequence",
    "site_access": "Site access, vehicles and delivery hours",
    "storage": "Storage on site / holding yard",
    "logistics_plan_submission": "Packing / logistics plan submission",
    "unplaced": "Logistics limit or requirement not placed",
}
KIND_OWNER = {"container_type": "logistics", "containers_used": "logistics", "gross_mass": "logistics",
              "per_package_limit": "packing designer", "securing": "competent person (lashing)", "handling": "logistics",
              "crate_structure": "packing designer", "delivery_sequence": "project manager", "site_access": "project manager",
              "storage": "project manager",
              "logistics_plan_submission": "logistics", "unplaced": "logistics"}

_NO_L = r"(?<![A-Za-z])"
_NO_R = r"(?![A-Za-z])"
_CONTEXT_RE = re.compile(r"transport|deliver|ship|pack|container|cargo|load|stillage|haul|lorr(?:y|ies)|truck|vehicle|"
                         r"crat(?:e|es|ing)|crane|hoist|lift|logistic|transit|freight|travel|call(?:ed)?[\s-]off|"
                         r"运输|装运|包装|装柜|装箱|交货|发货|到货|集装箱|货物|货|柜|A\s?[字型形]\s?架|卸车|(?:材料|构件|板块)的?进场", re.I)
# a heading (or a chapter title) whose clauses are about packing and transport: "4.2 包装要求", "3.2 Packing, Transport and
# Delivery to Site". Its clauses inherit that context, and the ones the reader has no use for are listed. How to pack and
# hand in the TENDER ("投标文件的包装和密封", "Submission and delivery of tenders") is not logistics
_LOGISTICS_HEADING_RE = re.compile(r"(?<![A-Za-z])(?:pack(?:ing|aging)|(?<!vertical )transport(?:ation)?|deliver(?:y|ies)|shipping|shipments?|logistics?|"
                                   r"containers?|containeri[sz]ation|crat(?:es?|ing)|stillages?|haulage|freight|(?:un|off)loading|(?<!wind )(?<!live )(?<!dead )(?<!design )(?<!structural )(?<!floor )loading|"
                                   r"(?<!air )(?<!air-)handling|site\s+access|storage)(?![A-Za-z])|"
                                   r"包装|运输|装运|装柜|装箱|装车|卸车|卸货|交货|到货|送货|发运|发货|物流|集装箱|货柜|柜型|进场|绑扎|堆放|仓储", re.I)
_TENDER_PAPERS_RE = re.compile(r"(?:submission|delivery|sealing|packing)\b.{0,30}\b(?:tenders?|bids?|proposals?|documents)\b|"
                               r"投标|响应文件|标书|密封|文件的?(?:包装|递交)", re.I)
# words that make a short line a requirement, not a title: "4.9 No stacking", "4.2.1 板块应竖直运输"
_REQUIRES_RE = re.compile(r"(?<![A-Za-z])(?:shall|must|will|should|may|is|are|be|not|no|only|required|max(?:imum)?|min(?:imum)?|never)(?![A-Za-z])|"
                          r"应|须|不得|不可|不能|不允许|禁|严|宜|采用|使用|允许|仅|需(?!求)|要(?!求)", re.I)
# a mass figure: kg / t / tonnes / "MT" (upper case only: "30 mt long" is metres) - always a number with its unit.
# Thousands are grouped by a comma or by a (no-break / thin) space: "26,000 kg" and "26 000 kg" are both 26,000 kg,
# never 0 kg
_NUMBER = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:[   ]\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_MASS_RE = re.compile(r"(?<![\d.,])" + _NUMBER + r"\s*"
                      r"(kg|kgs|kilograms?|kilos?|(?:short|long|US)\s+tons?|tonnes?|tons?|metric\s+ton(?:ne)?s?|(?-i:MT)|t|"
                      r"lbs?|pounds?|公斤|千克|吨)(?![A-Za-z])", re.I)
# "二十二吨", "两吨半", "2.2万公斤"; not "数十吨", "一吨位", "百吨级"
_CN_MASS_RE = re.compile(r"(?<![几数上近第半\d零〇一二两三四五六七八九十百千万点.])([零〇一二两三四五六七八九十百千万]+(?:点[零〇一二三四五六七八九]+)?|"
                         r"\d+(?:\.\d+)?[千万])\s*(吨|公斤|千克)(?![位级])")
_TONNES = ("t", "tonne", "tonnes", "ton", "tons", "mt", "吨")
# "pounds" in a sentence about money is sterling ("liquidated damages ... 20,000 pounds per container")
_MONEY_RE = re.compile(r"(?i)(?<![A-Za-z])(?:pay(?:s|able|ment)?|paid|costs?|price[sd]?|charges?|fees?|damages|penalt(?:y|ies)|"
                       r"compensat\w*|insur\w*|bonds?|retention|invoice\w*|sterling|GBP|per\s+(?:day|week|month))(?![A-Za-z])|£")
# the text between a figure and the same figure in other units: "20 t (44,092 lbs)", "26,000 kg / 57,320 lbs"
_SAME_FIGURE_RE = re.compile(r"\s*(?:[(（\[/]|or|i\.e\.|即)\s*(?:(?:approx(?:imately|\.)?|about|abt\.?|c\.|ca\.|~|≈)\s*)?")
# a mass written in imperial units is read and converted, never dropped: "44,000 lbs gross per container" is 19,958.1 kg
_IMPERIAL_KG = {"lb": 0.45359237, "lbs": 0.45359237, "pound": 0.45359237, "pounds": 0.45359237,
                "short ton": 907.18474, "short tons": 907.18474, "us ton": 907.18474, "us tons": 907.18474,
                "long ton": 1016.0469088, "long tons": 1016.0469088}
# "20 mt per 40HQ": lower-case "mt" is a tonne only in a sentence about mass, and never before a length word ("30 mt long")
_LOWER_MT_RE = re.compile(r"(?<![\d.,])" + _NUMBER + r"\s*(?-i:mt)(?![A-Za-z])(?!\s*(?:long|length|wide|width|high|height|deep|span|run)\b)")
# a load that is no transport load: "the design wind load of 2.4 kPa", "the dead load of each panel"
_STRUCTURAL_LOAD_RE = re.compile(r"(?:dead|live|wind|imposed|design|seismic|snow|floor|roof|point|distributed)\s+loads?", re.I)
_TRANSPORT_RE = re.compile(r"transport|deliver|ship|pack|cargo|(?<![A-Za-z])(?:load(?:s|ed|ing)?|laden)(?![A-Za-z])|stillage|haul|"
                           r"lorr(?:y|ies)|truck|vehicle|crat(?:e|es|ing)|crane|hoist|lift|freight|consign|logistic|transit|travel|arriv|"
                           r"运输|包装|装柜|装箱|交货|发货|到货|货物|吊装|塔吊|车辆进场|(?:材料|构件|板块)的?进场", re.I)
_CONTAINER_TERM_RE = re.compile(r"(?<![A-Za-z])(?:containers?|CTUs?|VGM|MGW)(?![A-Za-z])|集装箱|货柜", re.I)
_MASS_WORD_RE = re.compile(r"(?<![A-Za-z])(?:weigh(?:s|t|ts|ed|ing)?|wts?\.?|gross|mass(?:es)?|payload|heav(?:y|ier|iest)|VGM|MGW|GVW|"
                           r"tonnage|loads?|loaded|laden|capacity|SWL)(?![A-Za-z])|重量|毛重|总重|限重|限载|载重|重", re.I)
_LIMIT_RE = re.compile(r"exceed|(?:not|no)\s+(?:be\s+)?(?:more|heavier|greater)\s+than|more\s+than|heavier\s+than|in\s+excess\s+of|"
                       r"(?<![A-Za-z])max(?:imum|\.)?(?![A-Za-z])|limit|up\s+to|at\s+most|capacity|(?<![A-Za-z])(?:SWL|WLL|rated)(?![A-Za-z])|"
                       r"safe\s+working\s+load|"
                       r"≤|≦|<=|不(?:得|应|能|宜|可|许|准)?(?:超过|超出|大于|高于|多于|重于)|小于等于|以内|之内|(?<=[吨斤克])以下|控制在|限制在|"
                       r"最大|限重|限载|超过|超出|大于", re.I)
# the subject of a mass limit: a container (its gross mass is checked against the plan), a package or a lift (a
# stillage, a crate, a crane's safe working load - never a container limit) or a vehicle (a truck's GVW includes the truck)
_SUBJECT_WORDS = {
    "container": r"containers?|CTUs?|(?:20|40|45)\s*(?:ft|foot|feet|['’])?\s*-?\s*(?:HQ|HC|GP|DV|DC)|集装箱|货柜|柜",
    "package": r"stillages?|a[-‐–]frames?|crates?|(?:timber|wooden|packing)\s+cases?|packages?|pallets?|bundles?|racks?|skids?|panels?|pieces?|"
               r"items?|units?|lifts?|lifting|cranes?|hoists?|SWL|forklifts?|A\s?[字型形]\s?架|铁架|钢架|货架|托架|每架|包装件|包装箱|木箱|铁箱|托盘|单件|每件|构件|"
               r"板块|塔吊|起重|吊",
    "vehicle": r"trucks?|lorr(?:y|ies)|vehicles?|trailers?|prime\s+movers?|GVW|axles?|车辆|货车|卡车|挂车|拖车|车货|整车",
}
_SUBJECT_RE = re.compile("|".join(f"(?P<{name}>(?<![A-Za-z])(?:{words})(?![A-Za-z]))" for name, words in _SUBJECT_WORDS.items()), re.I)
_ANY_SUBJECT = "|".join(f"(?:{words})" for words in _SUBJECT_WORDS.values())
# how a limit names its subject, most specific first: "the gross mass of each loaded container", "per stillage",
# "each delivery truck", "container weight"
_SUBJECT_FRAMES = (
    re.compile(r"(?:mass|weight|wt\.?|payload|VGM|load|limit|tonnage)\s+(?:of|per|for|in)\s+(?:(?:each|every|any|a|an|the|one|single|"
               r"individual|loaded|laden|packed|such)\s+){0,3}(?<![A-Za-z])(?:" + _ANY_SUBJECT + r")(?![A-Za-z])", re.I),
    re.compile(r"(?<![A-Za-z])(?:per|each|every|any|single|individual|no)\s+(?:[\w'’-]+\s+){0,2}?(?:" + _ANY_SUBJECT
               + r")(?![A-Za-z])|每(?:个|只|件)?(?:" + _ANY_SUBJECT + r")", re.I),
    # "container weight", "the mobile crane capacity for container offloading": a crane's capacity is a lift's limit
    re.compile(r"(?<![A-Za-z])(?:" + _ANY_SUBJECT + r")\s+(?:gross\s+|total\s+|loaded\s+|lifting\s+|rated\s+)?"
               r"(?:mass|weight|wt(?![A-Za-z])|payload|load|capacity)", re.I),
)
_PACKAGE_WORDS = _SUBJECT_WORDS["package"]
_CONTAINER_WORDS = _SUBJECT_WORDS["container"]
# "the total mass of panels in each container", "the weight of panels in any container, including stillages": the
# panels are what is weighed, the container is what the limit is per - a container limit, not a per-panel one
_CONTENTS_OF_CONTAINER_RE = re.compile(
    r"(?:mass|weight|wt\.?|load|tonnage|payload)\s+of\s+(?:(?:the|all|any)\s+)?(?:[\w'’-]+\s+){0,2}?(?<![A-Za-z])(?:" + _PACKAGE_WORDS
    + r")(?![A-Za-z])(?:\s*\([^)]{0,40}\))?\s+(?:(?:loaded|packed|carried|stowed|shipped)\s+)?(?:in|per|within|inside|into)\s+"
    r"(?:(?:each|every|any|a|an|the|one|single|loaded|laden)\s+){0,3}(?<![A-Za-z])(?:" + _CONTAINER_WORDS + r")(?![A-Za-z])", re.I)
# "any one crate, stillage or container": one limit named for a package AND a container - whose is it? a person reads it
_MIXED_LIST_RE = re.compile(r"(?<![A-Za-z])(?:" + _ANY_SUBJECT + r")(?:\s*(?:,|/|&|\band/or\b|\bor\b|\band\b)\s*(?:" + _ANY_SUBJECT
                            + r")(?![A-Za-z]))+", re.I)
_INCLUDED_RE = re.compile(r"(?<![A-Za-z])(?:including|incl\.?|inclusive\s+of|together\s+with)\s+"
                          r"[^,;:()]{0,80}", re.I)
_INCLUDED_APPOSITIVE_RE = re.compile(r",\s*" + _INCLUDED_RE.pattern + r"\s*,", re.I)
# "... shall weigh no more than 1,500 kg each": a bare "each" after the figure
# where one part of a sentence ends and the next begins, for a trailing "each"; and a list of subjects, which is none
_CONJUNCT_RE = re.compile(r"[,;:]|(?<![A-Za-z])(?:and|but|while|whereas)(?![A-Za-z])", re.I)
_SUBJECT_LIST_RE = re.compile(r"(?<![A-Za-z])(?:" + _ANY_SUBJECT + r")(?:\s*(?:,|/|&|\band/or\b|\bor\b|\band\b)\s*"
                              r"(?:(?:the|all|any|each|every|loaded|laden)\s+)?(?:" + _ANY_SUBJECT + r")(?![A-Za-z]))+", re.I)
_TRAILING_EACH_RE = re.compile(r"\s*(?:each|apiece|per\s+piece)(?![A-Za-z])", re.I)
# how far before a figure the reader looks for what it limits: a frame is a few words, and a bounded look keeps a
# 130 kB clause with hundreds of figures linear (it was quadratic: every figure re-scanned the sentence before it)
_LOOK_BACK = 240
# what a loaded shipping container's limit can be, in kg (an empty 20GP is ~2,200 kg; no ISO container is rated
# above ~36 t): a container figure outside this range is a misreading, and goes to a person
_CONTAINER_KG = (1000.0, 40000.0)
# "20 t per container", "2,000 kg each crate", "1.5 t/stillage": the subject named right after the figure
_AFTER_FIGURE_RE = re.compile(r"\s*(?:gross\s+|net\s+|max(?:imum|\.)?\s+)?(?:(?:per|each|a|an)\s+|/\s*)(?:loaded\s+|single\s+|laden\s+)?"
                             r"(?:" + _ANY_SUBJECT + r")(?![A-Za-z])", re.I)
_EXCL_TARE_RE = re.compile(r"(?:excluding|excl\.?|exclusive\s+of|not\s+including|net\s+of|without)\s+(?:the\s+)?(?:container(?:['’]s)?\s+)?tare|"
                           r"不含(?:箱体|柜)?(?:自重|皮重)|不含柜", re.I)
_TARE_RE = re.compile(r"tare|including\s+the\s+container|incl\.?\s+(?:the\s+)?container|all[\s-]in|box\s+included|含柜|柜重|箱体自重|含箱|皮重",
                      re.I)
_CARGO_BASIS_RE = re.compile(r"payload|cargo\s+(?:mass|weight)|net\s+(?:mass|weight)|货重|货载|净重", re.I)
_GROSS_WORD_RE = re.compile(r"gross|(?<![A-Za-z])(?:VGM|MGW)(?![A-Za-z])|毛重", re.I)
_LIMIT_NOT_RE = re.compile(r"(?<![A-Za-z])(?:not|no)\s+(?:to\s+)?(?:(?:be|weigh|carry)\s+)?(?:exceed(?:ing)?|more\s+than|heavier\s+than|greater\s+than)"
                           r"|(?:不(?:得|应|能|宜|可|许|准)?|严禁|禁止|切勿)(?:超过|超出|大于|高于|多于|重于)", re.I)
_LOWER_BOUND_RE = re.compile(r"\b(?:min(?:imum)?|at\s+least|not\s+less\s+than|no\s+less\s+than)\b|>=|≥|至少|最低|不(?:得|应|能|宜)?(?:小于|低于|少于)", re.I)
_POSITIVE_COMPARISON_RE = re.compile(r"\b(?:exceed(?:s|ed|ing)?|(?:more|heavier|greater)\s+than|in\s+excess\s+of)\b|超过|超出|大于|高于|多于|重于", re.I)
_REJECT_OVER_RE = re.compile(r"\b(?:not|never)\s+(?:be\s+)?(?:accepted|allowed|permitted)\b|不得(?:进场|入场)|拒收", re.I)
_NO_SUBJECT_UPPER_RE = re.compile(
    r"\bno\s+(?:[\w'-]+\s+){0,3}(?:" + _ANY_SUBJECT + r")(?![A-Za-z])"
    r"(?:(?!\b(?:and|while|but)\b)[^.;,:\d]){0,100}?"
    r"(?:exceed(?:s|ed|ing)?|(?:more|heavier|greater)\s+than)\b", re.I)
_SENTENCE_RE = re.compile(r"(?<=[;。；])\s*|(?<![Mm]ax)(?<!No)(?<!Nos)(?<!Cl)(?<!incl)(?<!excl)(?<!approx)(?<!Art)"
                          r"(?<=[a-z0-9)\]%])\.\s+(?=[A-Z(])")
_SEQUENCE_RE = re.compile(r"sequenc|installation\s+programme|installation\s+program|delivery\s+schedule|just[\s-]in[\s-]time|"
                          r"call(?:ed)?[\s-]off|order\s+of\s+(?:erection|installation)|level\s+by\s+level|floor\s+by\s+floor|"
                          r"按.{0,8}(?:顺序|进度)|(?:到货|进场|交货|发货)的?(?:顺序|次序)|安装(?:进度|顺序|次序)|分批|交货计划|到货计划", re.I)
# words the CTU Code's securing uses beyond lash / secure (tender_parse._LASHING_RE)
_SECURING_EXTRA_RE = re.compile(r"(?<![A-Za-z])(?:restrain(?:ed|t|ts|ing)?|chock(?:s|ed|ing)?|tie[\s-]?downs?|strap(?:s|ped|ping)?)(?![A-Za-z])",
                                re.I)
# a container type spelt out: "40ft general purpose", "20' dry", "40DV" are the planner's GP
_GP_RE = re.compile(r"(?<![A-Za-z0-9])(20|40|45)\s*-?\s*(?:ft|foot|feet|['’])?\.?[\s-]*(?:general[\s-]purpose|dry(?:[\s-](?:van|cargo))?|DV|DC|"
                    r"standard|STD)(?![A-Za-z])", re.I)
# the tender asks for the plan itself: "submit a packing and logistics plan ... 14 days prior to the first delivery"
_PLAN_RE = re.compile(r"(?:packing|packaging|logistics?|delivery|loading|shipping|transport(?:ation)?|containeri[sz]ation)"
                      r"(?:\s*(?:,|and|&)\s*(?:packing|packaging|logistics?|delivery|loading|shipping|transport(?:ation)?))*\s+plans?"
                      r"(?![A-Za-z])|装箱方案|包装方案|物流方案|运输方案|装柜方案", re.I)
_SUBMIT_RE = re.compile(r"submi(?:t|ts|tted|ssion)|provide|furnish|prepare|提交|报送|报审", re.I)
_SITE_ACCESS_RE = re.compile(
    r"site\s+access|access\s+(?:road|route)|(?:delivery|working|site)\s+hours|delivery\s+(?:times?|windows?)|"
    r"between\s+\d{1,2}(?:[.:]\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.|hrs|hours)(?![A-Za-z])|no\s+deliver(?:y|ies)\s+(?:between|on|before|after|during)|"
    r"(?<![A-Za-z])(?:un|off)?loading\s+bays?|height\s+clearance|headroom|(?:vehicles?|lorr(?:y|ies)|trucks?|trailers?)\s+(?:(?:shall|must|may)\s+)?not\s+exceed|"
    r"not\s+exceeding\s+[\d.]+\s*m(?![A-Za-z])|(?<![A-Za-z])GVW(?![A-Za-z])|gross\s+vehicle\s+weight|axle\s+loads?|road\s+closure|"
    # "Deliveries to site are limited to 08:00 to 17:00", "0800 hrs - 1700 hrs", "vehicles no longer than 12 m"
    r"deliver(?:y|ies)\b[^.;]{0,60}?\b(?:limited|restricted|permitted|allowed)\s+(?:to|between|only)|"
    # (clock times only - "1:50 to 1:100" is a drawing scale - and only in a clause about time: see _TIME_CONTEXT_RE)
    r"(?<![\d.:])(?:(?:[01]?\d|2[0-3]):[0-5]\d|(?:[01]\d|2[0-3])[0-5]\d\s*hrs?)\s*(?:hrs?\s*)?(?:to|-|–|and|until)\s*"
    r"(?:[01]?\d|2[0-3]):?[0-5]\d(?:\s*hrs?(?![A-Za-z]))?(?![\d:]|\.\d)|"
    r"(?:vehicles?|lorr(?:y|ies)|trucks?|trailers?)\s+(?:shall\s+be\s+|must\s+be\s+)?(?:no\s+|not\s+)?(?:longer|wider|higher|taller|heavier)\s+than|"
    r"traffic\s+management|车辆(?:进场|通行)|进场道路|限行|禁行|限高|通行证|卸[货车](?:区|平台|时间|点)|(?<!人员)(?<!队伍)(?<!机械)(?:进场|到场|送货)时间|"
    r"(?:进入|驶入)(?:施工)?(?:工地|现场|场地)|夜间(?:进场|送货|运输|卸[货车])", re.I)
# delivery hours in full: "between 9.30 am and 4.30 pm on weekdays", "Monday to Friday, 0930 hrs to 1630 hrs", "每日22:00至次日06:00"
_DAY = (r"(?:(?:mon|tue(?:s)?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:days?)?(?![A-Za-z])\.?|PHs?(?![A-Za-z])|weekdays?|weekends?|(?:public|school)\s+holidays?|working\s+days?|"
        r"the\s+eves?\s+of\s+public\s+holidays?)")
_DAYS = _DAY + r"(?:\s*(?:,|&|/|-|–|to|and|or)\s*(?:(?:and|or)\s+)?" + _DAY + r"){0,6}"
_CLOCK = (r"(?:(?:2[0-3]|[01]?\d)[.:][0-5]\d|(?:[01]\d|2[0-3])[0-5]\d(?=\s*h)|(?:1[0-2]|0?[1-9])(?=\s*(?:a\.?m|p\.?m|hrs|hours|noon))|noon|midnight)"
          r"(?:\s*(?:a\.m\.|p\.m\.|(?:am|pm|hrs?|hours|noon|midnight|h)(?![A-Za-z])))?")
_CN_DAY = r"(?:每日|每天|当日|夜间|晚间|白天|日间|工作日|节假日|周末|(?:周|星期)[一二三四五六日天](?:[至到\-~～、](?:(?:周|星期)?[一二三四五六日天]))*)"
_CN_CLOCK = r"(?:凌晨|早上|上午|中午|下午|晚上|夜间)?\s*(?:2[0-4]|[01]?\d)(?:[:：][0-5]\d|\s*[点时](?:半|[0-5]?\d分?)?)"
_HOURS_RE = re.compile(
    r"(?<![\w.:])(?:" + _DAYS + r"\s*(?:[:,(]\s*)?)?(?:(?:between|from)\s+)?" + _CLOCK + r"\s*(?:to|and|until|till|-|–|—)\s*" + _CLOCK
    + r"(?![\d:])(?:\s*,?\s*\(?(?:(?:on|from|every)\s+)?(?:(?:all|any|normal)\s+)?" + _DAYS + r")?|"
    + _CN_DAY + r"?\s*(?:的)?\s*" + _CN_CLOCK + r"\s*(?:至|到|-|–|—|~|～)\s*(?:次日|翌日|第二天|当日)?\s*" + _CN_CLOCK, re.I)
_NO_DELIVERY_RE = re.compile(r"no\s+deliver(?:y|ies)\b(?:\s+(?:is|are|shall\s+be|will\s+be))?(?:\s+(?:allowed|permitted|accepted|made))?\s+"
                             r"(?:on|during)\s+(?:any\s+)?" + _DAYS, re.I)
# how long before a delivery the site is told: "three working days' notice", "notified ... 48 hours in advance", "提前48小时书面通知"
_COUNT = r"(?:\d{1,3}|one|two|three|four|five|six|seven|eight|ten|twelve|fourteen|twenty-four|forty-eight|seventy-two)"
_NOTICE_RE = re.compile(
    r"(?<![A-Za-z\d.])" + _COUNT + r"\s*(?:\(\s*\w+\s*\)\s*)?(?:(?:clear|working|calendar|business|full)\s+){0,2}(?:hours?|hrs?|days?|weeks?)\s*['’]?\s*"
    r"(?:(?:prior|advance|written|advanced)\s+){0,3}(?:notice|notification|in\s+advance|(?:before|prior\s+to)\s+(?:each|every|any|the)\s+deliver(?:y|ies))|"
    r"提前(?:至少|不少于)?\s*(?:\d{1,3}|[一二两三四五六七八九十]{1,3})\s*个?(?:小时|工作日|日历日|天|日|周)(?:以上)?[^。；;，,\"“”]{0,8}?(?:通知|告知|报备|预约|申请|申报)", re.I)
_BOOKING_RE = re.compile(r"(?:(?:delivery|vehicle|online|electronic|web-based)\s+){0,2}booking\s+(?:system|portal|platform|slots?)|预约(?:系统|平台)|卸货预约", re.I)
_DELIVERY_WORD_RE = re.compile(r"deliver|arriv|shipment|d[ei]spatch|vehicle|lorr(?:y|ies)|truck|运输|到货|进场|送货|卸[货车]|发货|交货|车辆", re.I)
# storage: "no storage of panels on Site", "an off-site yard for two weeks' stock", "现场不提供堆场"
_STORAGE_RE = re.compile(
    r"(?<![A-Za-z])(?:stor(?:age|e|ed|ing)(?![A-Za-z])[^.;]{0,60}?\b(?:on|at|off)?[\s-]*sites?\b|(?:no|not)\b[^.;]{0,40}?\bstor(?:age|e|ed|ing)\b|"
    r"storage\s+(?:yard|area|space|facilit\w+|charges?)|(?:off|on)[\s-]?site\s+(?:storage|store|yard|warehouse)|"
    r"(?:holding|marshalling|staging|lay[\s-]?down|storage|buffer)\s+(?:yard|area)s?|yards?(?![A-Za-z])|warehous\w*|buffer\s+stock|"
    r"(?:weeks?|days?|months?)\s*['’]?\s+(?:worth\s+of\s+)?stock(?![A-Za-z]))|堆场|仓库|仓储|存放|堆放|暂存|库存", re.I)
_PANEL_WORD_RE = re.compile(r"panel|material|goods|stock|deliver|stillage|crate|curtain|板块|构件|材料|到货", re.I)
_STORED_GOODS_RE = re.compile(r"panel|unit|material|goods|deliver|stillage|crate|facade|façade|curtain|site|板块|构件|材料|货|现场|工地|到货", re.I)
# "Open-top containers may be used only with the prior written approval of ...": no type the tender offers
_APPROVAL_RE = re.compile(r"(?<![A-Za-z])(?:with|upon|subject\s+to|without|after|unless|on)(?![A-Za-z])[^.;]{0,50}?(?:approv\w+|consent|permission)|"
                          r"(?:未?经|取得|征得)[^。；;]{0,24}?(?:批准|同意|许可|认可)|(?:批准|同意)后", re.I)
_BY_LEAVE_RE = re.compile(r"(?<![A-Za-z])(?:may|can|might|permitted|allowed|accepted|acceptable|considered)(?![A-Za-z])|shall\s+not\s+be\s+used|"
                          r"不得|方可|可(?:以)?(?:采用|使用|选用)|才能|允许", re.I)
# a clock-time range is delivery hours only in a clause about deliveries or time, and never after a scale or a ratio
# ("Shop drawings at scales 1:50 to 1:20", "slopes 1:12 to 1:20" are no delivery hours)
_TIME_CONTEXT_RE = re.compile(r"deliver|arriv|hours?|(?<![A-Za-z])hrs?(?![A-Za-z])|(?<![A-Za-z])(?:a\.?m|p\.?m)\.?(?![A-Za-z])|"
                              r"working|weekdays?|weekends?|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|site|gate|access|"
                              r"traffic|time|送货|进场|时间", re.I)
_RATIO_WORD_RE = re.compile(r"(?i)scales?|ratios?|slopes?|gradients?|falls?|mix(?:es)?|proportions?|比例|坡度")
_CRATE_RE = re.compile(_NO_L + r"(?:crat(?:e|es|ed|ing)|timber\s+cases?|wooden\s+cases?|steel\s+frames?|packing\s+cases?)"
                       + _NO_R + r"|包装箱|木箱|铁箱|铁架|钢架", re.I)
# what a handling clause asks for, in words a bid statement can use. The words are the clause's own: a
# clause that says "steel stillages" asks for steel stillages, not for A-frames, and a flat rack container is no rack
_UNIT_ADJECTIVE = (r"(?:purpose[\s-](?:made|built)|returnable|reusable|steel|metal|timber|wooden|galvani[sz]ed|padded|upright|vertical|"
                   r"transport(?:ation)?|delivery|glazing|glass|custom(?:[\s-]made)?|a[\s-]?frame|dedicated)")
_STILLAGE_RE = re.compile(r"(?<![A-Za-z])((?:" + _UNIT_ADJECTIVE + r"\s*,?\s+){0,4})(stillages?|a[-‐–\s]?frames?(?!\s+stillage)|(?<!flat )(?<!flat-)racks?)"
                          r"(?![A-Za-z])", re.I)
_CN_STILLAGE = ((r"A\s?[字型形]\s?架", "A-frames"), ("(?:专用|钢制|周转)*(?:铁架|钢架|货架|托架|周转架|玻璃架)", "steel frames"))
_NOT_BEFORE = r"(?:(?<![A-Za-z])(?:not|no|never|nothing)(?![A-Za-z])(?:\s+[\w-]+){0,3}?\s+|(?:不得|严禁|禁止|不应|不可|不能|不允许|不准|切勿)[^。；;，,]{0,6}?)"
_HANDLING_LABELS = (
    # (what the clause says, the label, the label when the clause forbids it)
    (r"(?<![A-Za-z])(?:upright|vertical(?:ly)?(?!\s+(?:transport|hoist|lift|access|movement)))(?![A-Za-z])|(?<![A-Za-z])on\s+(?:its\s+|their\s+)?edge(?![A-Za-z])|竖放|立放|直立|竖立|竖直|立式|垂直(?:放置|运输|装运)",
     "upright transport", "no upright transport"),
    (r"(?<![A-Za-z])(?:laid|lying|lay|stored|transported)\s+(?:down\s+)?flat(?![A-Za-z])|平放|平躺", "laid flat", "not laid flat"),
    (r"(?<![A-Za-z])(?:double[\s-])?stack(?:ed|ing|able|s)?(?![A-Za-z])|堆叠|叠放|堆码|叠压|(?:placed|stacked|loaded)\s+on\s+top", "stacking rules", "no stacking"),
    (r"(?:protective|peelable|plastic|PE|polythene)\s+(?:film|sheet(?:ing)?|cover(?:ing|s)?|wrap(?:ping)?)|贴膜|保护膜|覆膜", "protective film", None),
    (r"(?:rubber|foam|timber|felt)\s+(?:pads?|strips?|spacers?|blocks?|separators?)|(?:corner|edge)\s+protect(?:ors?|ion)|橡胶[条垫]|胶垫|软垫|护角|隔垫",
     "padding / edge protection", None),
    (r"(?<![A-Za-z])protect(?:ed|ion|s)?(?![A-Za-z])|防护", "protection", None),
    (r"(?<![A-Za-z])fragile(?![A-Za-z])|易碎", "fragile handling", None), (r"防潮|防雨", "weather protection", None), 
    (r"熏蒸|(?<![A-Za-z])fumigat(?:ed|ion|ing)(?![A-Za-z])|(?<![A-Za-z])ISPM[\s-]*(?:No\.?\s*)?15(?!\d)", "fumigation", None))
_HANDLING_LABELS = tuple((re.compile(p, re.I), re.compile(_NOT_BEFORE + "(?:" + p + ")", re.I), label, no) for p, label, no in _HANDLING_LABELS)
_FACE_RE = re.compile(r"(?:glass|panel|finished|exposed)?\s*(?:faces?|surfaces?)(?![A-Za-z])|玻璃面|表面", re.I)
# how a clause is referred to, the way the tender writes it: "4.9", "4.8.1", "Clause 12", "Part C Clause 12.3(b)", "12.3(b)"
_REF_RE = re.compile(r"^\s*(?:(?P<part>(?:Part|Section|Appendix|Annex|Schedule|Volume)\s+(?-i:[A-Z]|\d{1,2}|[IVX]{1,5}))\s*[,:\-–—]?\s*)?"
                     r"(?:(?P<word>clause|cl\.|item|para(?:graph)?|article|art\.)\s*)?"
                     r"(?P<num>\d+(?:\.\d+){0,3})(?P<sub>(?:\s*\((?:[a-z]{1,2}|[ivx]{1,5}|\d{1,2})\))*)(?=[\s.:)\-–—,]|$)", re.I)
# a sub-item: "(a) ...", "b) ...", "(iv) ...", "(5) ...", full-width "（5）...", "（二）...", "①..."
_ITEM_RE = re.compile(r"^\s*(?:\(?([a-z]{1,2}|[ivx]{1,5}|\d{1,2})\)(?:\s+(?=\S)|(?=[一-鿿]))|"
                      r"[（(]\s*([a-z]{1,2}|[ivx]{1,5}|\d{1,2}|[一二三四五六七八九十]{1,3})\s*[)）]\s*(?=\S)|([①-⑳])\s*(?=\S))")
# "第五条 ...", "四、运输要求", and a plain list number "3. ..." / "3、..."
_ARTICLE_RE = re.compile(r"^\s*#*\s*(第[一二三四五六七八九十百零\d]{1,5}条)(?=[\s　:：.、]|[一-鿿])")
_CN_LIST_RE = re.compile(r"^\s*#*\s*([一二三四五六七八九十]{1,3})\s*[、.．]\s*(?=\S)")
_LIST_NO_RE = re.compile(r"^\s*#*\s*(\d{1,3})\s*[.、．]\s*(?=[^\d\s])")
_CHAPTER_RE = re.compile(r"^\s*#*\s*(第[一二三四五六七八九十百零\d]{1,5}(?:章|部分|篇|节))\s*(.*)$")
_SECTION_LINE_RE = re.compile(r"^\s*#|^\s*(?:SECTION|PART|CHAPTER|APPENDIX|ANNEX|SCHEDULE|VOLUME)\b|^\s*第[一二三四五六七八九十百零\d]{1,5}(?:章|部分|篇|节)", re.I)
# "Table 4-1", "Schedule 3", "Appendix B" - a label with a number or a letter, not "APPENDIX TO THE INSTRUCTIONS"
_TABLE_LABEL_RE = re.compile(r"^\s*((?i:Table|Schedule|Appendix|Annex)\s+(?:\d[\w.\-–]*|[A-Z](?:[.\-–]?\d[\w.\-–]*)?|[IVX]{1,5}))(?![A-Za-z])")
_ROW_REF_RE = re.compile(r"\d+(?:\.\d+){0,3}(?:\([a-z0-9]{1,3}\))*|[A-Z]\d{0,2}(?:\.\d+)*")
# container sizes with no type code ("20-foot containers", "20' or 40' containers", "20'/40' containers", "40尺柜",
# "container size: 20ft / 40ft"): 40 ft is a GP or an HQ, and the planner needs the type, so a clause like this names a
# container but not a type to plan in. The whole list is read, every size of it; a code in it stands as "§"
_SZ = r"(?:20|40|45|二十|四十五|四十)"
_SZ_UNIT = r"(?:\s*-?\s*(?:ft(?![A-Za-z])|foot(?![A-Za-z])|feet(?![A-Za-z])|footer|['’′´]|英尺|呎|尺))"
_SZ_ITEM = r"(?:§|(?<![A-Za-z0-9_.§])" + _SZ + r"(?:" + _SZ_UNIT + r"|-)?)"
_SZ_SEP = r"\s*(?:/|,|，|、|&|(?<![A-Za-z])(?:and/or|and|or)(?![A-Za-z])|或者|或|和|及|与)\s*(?:(?:and|or|或)\s*)?"
_SZ_LIST = _SZ_ITEM + r"(?:" + _SZ_SEP + _SZ_ITEM + r"){0,5}"
_SIZE_LIST_RE = re.compile(
    r"(" + _SZ_LIST + r")(?:\s*[A-Za-z]+){0,2}?\s*(?:的|标准|海运)*(?:containers?|集装箱|货柜|柜)|"
    r"(?:(?<![A-Za-z])containers?(?![A-Za-z])|集装箱|货柜|柜型|箱型|柜)(?:\s*(?:types?|sizes?|shall|must|may|be|to|is|are|of|in|either|the|used|尺寸|规格|型号|可|"
    r"采用|选用|使用|应|为|:|：|\(|（|-|–|=)){0,6}\s*(" + _SZ_LIST + r")(?![A-Za-z0-9%]|\.\d)", re.I)
_SZ_ONE_RE = re.compile(r"(" + _SZ + r")(" + _SZ_UNIT + r")?")

# what the reader stops at in one tender: the "not used" list and a quoted clause are for people to read
_QUOTE_CHARS = 600

# ---------------------------------------------------------------------------------------------------------
# tender -> logistics clauses

def _explicit_ref(line: str) -> Optional[Tuple[str, str, bool]]:
    """(id, cite, worded) of a clause reference at the start of a line: "4.9" -> ("4.9", "Clause 4.9"),
    "Part C Clause 12" -> ("Part C Clause 12", "Part C Clause 12"), "12.3(b)" -> ("12.3(b)", "Clause 12.3(b)").
    A bare number needs a dot ("4.9"), so a list number or a figure at the start of a line is no clause.
    "第五条" is cited as it stands."""
    article = _ARTICLE_RE.match(line)
    if article:
        return article.group(1), article.group(1), True
    found = _REF_RE.match(line)
    if not found:
        return None
    part, word, num = found.group("part"), found.group("word"), found.group("num")
    sub = re.sub(r"\s+", "", found.group("sub") or "")
    if not word and "." not in num:
        return None
    word = {"cl.": "Clause", "art.": "Article"}.get(word.lower(), word.capitalize()) if word else ""
    written = " ".join(p for p in (part, word or ("" if part else "Clause"), num + sub) if p)
    ident = written[len("Clause "):] if written.startswith("Clause ") else written
    return ident, written, bool(part or word or sub)


def _first_words(text: str) -> str:
    """The first words of a paragraph, to find it by: whole words up to ~50 characters, or 18 Chinese characters.
    Always printed between quote marks (its own are turned into single ones)."""
    plain = re.sub(r"\s+", " ", str(text or "")).strip().strip("|# ").replace('"', "'").replace("“", "'").replace("”", "'")
    chinese = len(re.findall(r"[一-鿿]", plain[:40])) > 8
    limit = 18 if chinese else 50
    if len(plain) <= limit:
        return plain
    cut = plain[:limit]
    if not chinese and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.，；：、") + "..."


def _by_words(text: str) -> Tuple[str, str]:
    """(id, cite) of a paragraph the tender gives no number: its first words, in quote marks. A line number would be
    ours, not the tender's: nobody finds "line 45" in Word."""
    words = _first_words(text)
    return f'"{words}"', f'the paragraph "{words}"'


def _title_of(line: str) -> str:
    """The words of a line without its number, mark or "SECTION 4"."""
    plain = re.sub(r"^\s*#+\s*", "", line).strip()
    chapter = _CHAPTER_RE.match(plain)
    if chapter:
        return chapter.group(2).strip()
    plain = re.sub(r"^(?:SECTION|PART|CHAPTER|APPENDIX|ANNEX|SCHEDULE|VOLUME)\s+(?:\d{1,2}|[IVX]{1,5}|[A-Z])(?![A-Za-z])\s*[-–—:.]?\s*", "", plain, flags=re.I)
    for mark in (_ARTICLE_RE, _CN_LIST_RE, _ITEM_RE):
        found = mark.match(plain)
        if found:
            return plain[found.end():].strip(" 　:：.、")
    return re.sub(r"^(?:(?:clause|cl\.|item|article|art\.)\s*)?\d+(?:\.\d+){0,4}[.)、]?(?:\s+|(?=[一-鿿]))", "", plain, flags=re.I).strip()


def _title_like(line: str) -> bool:
    """A line that only names a subject ("4.3 集装箱运输", "3.2 Packing, Transport and Delivery to Site"): short, no
    figure, no word that asks for anything, no full stop. "4.9 No stacking" and "4.8 40HQ containers" are not titles."""
    title = _title_of(line)
    return bool(title) and len(title) <= 80 and not re.search(r"\d|[。；;]|[.,，]$", title) and not _REQUIRES_RE.search(title)


class _Headings:
    """The headings a clause stands under. "4.2 包装要求" holds 4.2.1, 4.2.2 and the unnumbered text after it, and ends at
    4.3; a chapter ends at the next chapter."""

    def __init__(self) -> None:
        self.chapter = ""
        self.plain = ""                                 # the last heading without a number
        self.numbered: List[Tuple[str, str]] = []       # (number, title), outermost first

    def section(self, title: str) -> None:
        self.chapter, self.plain, self.numbered = title, "", []

    def at(self, number: str) -> None:
        """A clause with this number begins: headings it is not under end here."""
        self.numbered = [(n, t) for n, t in self.numbered if number != n and (number + ".").startswith(n + ".")]

    def add(self, number: str, title: str) -> None:
        if number:
            self.at(number)
            self.numbered.append((number, title))
        else:
            self.plain = title

    def text(self) -> str:
        return " / ".join(t for t in (self.chapter, self.plain, *(t for _, t in self.numbered)) if t)


def _table_ref(label: str, caption: str, row: str, table_line: Optional[int], where: str,
               header: Sequence[str] = ()) -> Tuple[str, str]:
    """A table row, cited by its table and row: "Table 4-1, row 4.9"."""
    named = _TABLE_LABEL_RE.match(label or caption or "")
    if named:
        table = named.group(1).rstrip(".:")
        return f"{table} row {row}", f"{table}, row {row}"
    if caption:
        short = caption if len(caption) <= 60 else caption[:57] + "..."
        return f"table '{short}' row {row}", f"the table under '{short}', row {row}"
    if header:
        # no caption: its column names say which table it is (never a line number, which Word does not show)
        names = _first_words(" / ".join(h for h in header if h))
        return f'table "{names}" row {row}', f'the table with the columns "{names}", row {row}'
    return f"table at line {table_line} row {row}", f"the table at line {table_line} of {where}, row {row}"


_HEADER_UNIT_RE = re.compile(r"\(\s*(kg|kgs|t|tonnes?|tons?|MT|lbs?|pounds?)\s*\)|\[\s*(kg|kgs|t|tonnes?|tons?|MT|lbs?|pounds?)\s*\]|"
                             r",\s*(kg|t|tonnes|lbs?)\s*$", re.I)
# a bare number: "5", "26,500", "26500" (a kg column is written without a separator as often as with one)
_BARE_NUMBER_RE = re.compile(r"^\s*(?:max(?:imum|\.)?\s*|≤\s*|<=\s*|up\s+to\s+)?(?:\d{1,3}(?:[,\s]\d{3})+|\d+)(?:\.\d+)?\s*$", re.I)


def _with_units(header: Sequence[str], cells: Sequence[str]) -> Optional[str]:
    """A table row as it reads with its column units: "| Loaded 40HQ container | 5 |" under "Max gross mass (t)"
    reads "Loaded 40HQ container | Max gross mass: 5 t". None when no bare number sits under a unit header (the
    row is then read as written)."""
    out, changed = [], False
    for index, cell in enumerate(cells):
        head = header[index] if index < len(header) else ""
        unit = _HEADER_UNIT_RE.search(head or "")
        if unit and _BARE_NUMBER_RE.match(cell or ""):
            name = _HEADER_UNIT_RE.sub("", head).strip(" :-")
            written = next(u for u in unit.groups() if u).lower()
            unit_name = "kg" if written.startswith("kg") else "lbs" if written.startswith(("lb", "pound")) else "t"
            out.append(f"{name}: {cell.strip()} {unit_name}".strip())
            changed = True
        else:
            out.append(cell)
    return " | ".join(out) if changed else None


def _number_of(ident: str) -> str:
    found = re.match(r"\d+(?:\.\d+)*", ident)
    return found.group(0) if found else ""


class _Items:
    """The clause a sub-item belongs to. "（5）..." under 4.4 is "4.4 (5)", "(a) ..." under 4.9 is "4.9(a)" as English
    tenders write it, "①..." under "4.4 (1)" is "4.4 (1) ①"."""

    def __init__(self) -> None:
        self.parent: Optional[Tuple[str, str]] = None       # (id, cite) of the last numbered clause, article or chapter
        self.item: Optional[Tuple[str, str]] = None         # the last "(n)" under it: what "①" stands under
        self.listed = 0                                     # the last "3." counted under the parent

    def set(self, ident: Optional[str], cite: str = "") -> None:
        self.parent, self.item, self.listed = ((ident, cite or f"Clause {ident}") if ident else None), None, 0

    def ref(self, body: str, parent: Optional[Tuple[str, str]] = None) -> Optional[Tuple[str, str]]:
        found = _ITEM_RE.match(body)
        if not found:
            return None
        mark = found.group(1) or found.group(2) or found.group(3)
        base = parent or self.parent
        if found.group(3):
            under = self.item or base
            if under is None:
                words = _first_words(body)
                return f'"{words}"', f'item "{words}"'
            return f"{under[0]} {mark}", f"{under[1]} {mark}"
        wide = "（" in found.group(0) or "）" in found.group(0) or not mark.isascii()
        shown = f" ({mark})" if wide else f"({mark})"
        if base is None:
            words = _first_words(body[found.end():])
            self.item = (f'({mark}) "{words}"', f'item ({mark}) "{words}"')
        else:
            self.item = (base[0] + shown, base[1] + shown)
        return self.item

    def list_number(self, body: str) -> Optional[Tuple[str, str]]:
        """"3. ..." / "3、...": an item of the clause above when the count began at 1 under it, else an item of its own."""
        found = _LIST_NO_RE.match(body)
        chinese = None if found else _CN_LIST_RE.match(body)
        if chinese:
            ident = (chinese.group(1) + "、", f"item {chinese.group(1)}、")
            self.set(*ident)
            return ident
        if not found:
            return None
        number = int(found.group(1))
        above = re.search(r"\d+", self.parent[0]) if self.parent else None
        if self.listed and number == self.listed + 1 and above and number == int(above.group(0)) + 1:
            # "item 2" with its own 1. and 2., and now "3.": the next of either. Named by its words, not by a guess
            words = f'item {number} "{_first_words(body[found.end():])}"'
            self.set(words, words)
            return words, words
        if self.parent and (number == 1 or number == self.listed + 1 and self.listed):
            self.listed, self.item = number, (f"{self.parent[0]} item {number}", f"{self.parent[1]}, item {number}")
            return self.item
        ident = (f"item {number}", f"item {number}")
        self.set(*ident)
        return ident


def _clause_units(text: str, source: Optional[str] = None) -> List[Dict[str, Any]]:
    """The tender as clauses: (id, cite, locator, text, heads).

    ``clause`` is the short id ("4.9", "4.9(a)", "4.4 (5)", "Table 4-1 row 4.9"); ``cite`` is how a statement names it,
    the way the tender does: "Clause 4.9", "Clause 4.9(a)" for an item under 4.9, "Part C Clause 12" as written, "第五条",
    "Table 4-1, row 4.9" for a table row. A paragraph without a number is cited by its first words, in quote marks -
    never by an invented "Clause L3", and not by a line number, which Word does not show. ``heads``: the titles it
    stands under. ``title``: a bare heading with its clauses below it, which asks for nothing itself. A structured
    document gives its own clause numbers (tools/tender_document.py)."""
    from packing_assistant.tools import tender_document

    where = source or "the tender"
    units: List[Dict[str, Any]] = []
    heads, items = _Headings(), _Items()
    if tender_document.is_document(text or ""):
        doc = tender_document.read(text or "")
        grouped: Dict[Tuple[str, int], Dict[str, Any]] = {}
        tables: Dict[str, bool] = {}
        caption = ""          # "Table 4-1 Container limits" on its own line names the rows under it
        row_no = 0
        chapter = None
        last_number = ""
        article: Optional[Tuple[str, str]] = None       # "第五条", which the document reader does not count
        for piece in doc.pieces:
            if piece.chapter != chapter:
                chapter, last_number, article = piece.chapter, "", None
                heads.section(_title_of(chapter) or chapter)
                named = _CHAPTER_RE.match(chapter or "")
                items.set(named.group(1) if named else None, named.group(1) if named else "")
            if piece.kind == "header":
                row_no = 0              # rows without a number of their own are counted from the header: "row 1"
                continue
            body = piece.text.strip()
            number = str(piece.number or "").strip()
            if piece.kind == "heading":
                if body == piece.chapter or _SECTION_LINE_RE.match(body):
                    if body != piece.chapter:
                        heads.section(_title_of(body) or body)
                    continue
                if number and number != last_number:
                    heads.at(number)
                if _title_like(body) or not _title_of(body):
                    heads.add(number, _title_of(body))
                    caption, row_no = (body if _TABLE_LABEL_RE.match(body) else ""), 0
                    continue
                # "4.2.1 板块应竖直运输", "4.8 40HQ containers": short, but it asks for something - read as a clause
            if piece.kind != "row":
                caption = body if _TABLE_LABEL_RE.match(body) else ""
                row_no = 0
            else:
                row_no += 1
            key = (piece.ref, piece.line)
            unit = grouped.get(key)
            if unit is None:
                context = ""
                read = None
                if piece.kind == "row":
                    cells = list(piece.cells)
                    row = number or (cells[0] if cells and _ROW_REF_RE.fullmatch(cells[0] or "") else "")
                    # (the document reader calls every front table 投标人须知前附表, also where the tender does not)
                    label = caption or (piece.table if tables.setdefault(piece.table, piece.table in text) else "") or piece.heading
                    ident, cite = _table_ref(label, label, row or str(row_no), piece.line, where, piece.header)
                    context = " ".join([label or "", *piece.header])
                    read = _with_units(list(piece.header), cells)
                else:
                    if number != last_number:
                        # (the items and the text that follow under the same number keep its own title: "4.4 包装要求：")
                        if number:
                            heads.at(number)
                        last_number, article = number, None
                        items.set(number or None)
                    explicit = _explicit_ref(body)
                    if explicit and (explicit[2] or not number):
                        ident, cite = explicit[0], explicit[1]          # "Part C Clause 12", "12.3(b)": as written
                        items.set(ident, cite)
                        article = (ident, cite) if ident.startswith("第") else None
                    else:
                        found = None if number.endswith(")") else items.ref(body)
                        if found:
                            ident, cite = found                          # "(a)" under 4.9 is 4.9(a), "（5）" is 4.4 (5)
                        elif article:
                            ident, cite = article
                        elif number:
                            ident, cite = number, f"Clause {number}"
                        else:
                            ident, cite = items.list_number(body) or _by_words(body)
                        if piece.page and '"' in cite:
                            ident, cite = f"page {piece.page} {ident}", f"page {piece.page} of {where}, {cite}"
                    if number and not _ITEM_RE.match(body) and (body.endswith((":", "：")) or _title_like(body)):
                        # "3.2 Packing, Transport and Delivery to Site" (too long for the document's own headings) and
                        # "4.4 装柜作业应满足下列要求：": what follows stands under it
                        heads.add(number, _title_of(body))
                grouped[key] = unit = {"clause": ident, "cite": cite, "locator": piece.ref, "line": piece.line,
                                       "context": context, "heads": heads.text(), "number": number, "parts": []}
                if read:
                    unit["read"] = read
                units.append(unit)
            unit["parts"].append(body)
        for unit in units:
            unit["text"] = " ".join(p for p in unit.pop("parts") if p)
            unit["titled"] = not unit["context"] and _title_like(unit["text"])
            if unit["text"].endswith((":", "：")) and not unit["context"]:
                unit["lead_in"] = True
    else:
        caption = ""
        header: Optional[List[str]] = None
        table_caption, table_line, row_no = "", 0, 0
        for n, raw in enumerate((text or "").splitlines(), 1):
            line = raw.strip()
            if not line:
                header = None
                continue
            if line.startswith("|") and line.endswith("|") and len(line) > 1:
                cells = [c.strip() for c in line.strip("|").split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    continue
                if header is None:
                    header, table_caption, table_line, row_no = cells, caption, n, 0
                    continue
                row_no += 1
                row = cells[0] if cells and _ROW_REF_RE.fullmatch(cells[0] or "") else str(row_no)
                ident, cite = _table_ref(table_caption, table_caption, row, table_line, where, header)
                units.append({"clause": ident, "cite": cite, "locator": f"L{n}", "line": n, "text": line, "heads": heads.text(),
                              "context": " ".join([table_caption, *header]), "read": _with_units(header, cells)})
                continue
            header = None
            unit = {"locator": f"L{n}", "line": n, "text": line, "context": ""}
            title = _title_like(line)
            number = ""
            if _SECTION_LINE_RE.match(line):
                # a new section: "(a)" below it is not under the last clause
                heads.section(_title_of(line) or line)
                named = _CHAPTER_RE.match(line)
                items.set(named.group(1) if named else None, named.group(1) if named else "")
                explicit = _explicit_ref(re.sub(r"^#+\s*", "", line))
                ident, cite = (named.group(1), named.group(1)) if named else _by_words(line)
                if explicit:
                    ident, cite = explicit[0], explicit[1]
                    items.set(ident, cite)
                    number = _number_of(ident)
                unit["title"] = title
            else:
                explicit = _explicit_ref(line)
                if explicit:
                    ident, cite = explicit[0], explicit[1]
                    items.set(ident, cite)
                    number = _number_of(ident)
                    if number:
                        heads.at(number)
                else:
                    ident, cite = items.ref(line) or items.list_number(line) or _by_words(line)
            unit.update(clause=ident, cite=cite, heads=heads.text(), number=number, titled=title)
            if title and not unit.get("title") and not _ITEM_RE.match(line) and not _TABLE_LABEL_RE.match(line):
                heads.add(number, _title_of(line))
            elif number and line.endswith((":", "：")):
                heads.add(number, _title_of(line))          # "4.4 装柜作业应满足下列要求：" - its items are about 装柜 too
                unit["lead_in"] = True
            caption = line if len(line) <= 80 else ""
            units.append(unit)
    # a bare heading asks for nothing when its own clauses follow it ("4.3 集装箱运输" over 4.3.1, "4.9 Container limits"
    # over (a)); alone, it stays a line a person reads. A short line without a number may be a heading or an item of a
    # list ("Upright transport"): what it names is still read, it only makes no "not placed" row
    for unit, after in zip(units, units[1:]):
        if unit.get("titled") and not unit.get("title"):
            own, following = unit.get("number") or "", after.get("number") or ""
            unit["title"] = bool(own and (following.startswith(own + ".") or _ITEM_RE.match(after["text"])))
        if unit.get("titled") and not unit.get("number"):
            unit["name_only"] = True
    return [u for u in units if u.get("text")]


# A sentence the reader does not take apart figure by figure: more mass figures, or more characters, than any limit
# sentence a tender carries (the repo's tenders, dev and sealed sets: at most 5 figures and 265 characters). Reading
# each figure against the words before it costs figures x length, so an upload of one run-on sentence with thousands
# of figures held a server slot for minutes. Such a sentence goes to a person whole: never read, never dropped.
MAX_FIGURES_PER_SENTENCE = 12
MAX_SENTENCE_CHARS = 2000


def _checkpoint() -> None:
    """Cooperative stop: a timed-out or cancelled tool run stops here and releases its slot (runtime/cancel.py)."""
    from packing_assistant.runtime import cancel

    cancel.check()


def _mass_figures(text: str) -> List[Tuple[float, int, int]]:
    """Every mass figure in ``text`` as (kg, start, end). Pounds and short / long tons are converted
    (1 lb = 0.45359237 kg); ``text[start:end]`` is the figure as written."""
    read: List[Tuple[float, int, int]] = []
    money = None
    for m in _MASS_RE.finditer(text):
        number = float(re.sub(r"[,\s\u00a0\u2009]", "", m.group(1)))
        unit = re.sub(r"\s+", " ", m.group(2).lower())
        if unit.startswith("pound"):
            # "pay up to 5,000 pounds per container per day" is money: a pound is a mass only in a sentence about mass
            if money is None:
                money = bool(_MONEY_RE.search(text)) or not _MASS_WORD_RE.search(text)
            if money:
                continue
        end = m.end()
        if unit in _IMPERIAL_KG:
            kg = round(number * _IMPERIAL_KG[unit], 1)
        else:
            if unit == "吨" and text[end:end + 1] == "半":
                number, end = number + 0.5, end + 1                 # "1吨半"
            kg = number * 1000.0 if unit in _TONNES or unit.startswith("metric") else number
        read.append((kg, m.start(), end))
    if "吨" in text or "斤" in text or "千克" in text:
        for m in _CN_MASS_RE.finditer(text):
            count = _cn_number(m.group(1))
            if count is None:
                continue                                            # "百吨": how many hundred it does not say
            end = m.end()
            if m.group(2) == "吨" and text[end:end + 1] == "半":
                count, end = count + 0.5, end + 1
            read.append((count * (1000.0 if m.group(2) == "吨" else 1.0), m.start(), end))
        read.sort(key=lambda item: item[1])
    out: List[Tuple[float, int, int]] = []
    for kg, start, end in read:
        if out and _SAME_FIGURE_RE.fullmatch(text, out[-1][2], start) and abs(kg - out[-1][0]) <= 0.03 * max(kg, out[-1][0]):
            # "20 t (44,092 lbs)", "44,000 lbs (19,958 kg)", "二十二吨（22吨）": the same limit written twice, one figure
            continue
        out.append((kg, start, end))
    if _MASS_WORD_RE.search(text):
        taken = {start for _, start, _ in out}
        for m in _LOWER_MT_RE.finditer(text):
            if m.start() not in taken:
                out.append((_number(m.group(1)) * 1000.0, m.start(), m.end()))
        out.sort(key=lambda item: item[1])
    return out


def _cn_number(written: str) -> Optional[float]:
    """"二十二" -> 22, "两" -> 2, "一万五千" -> 15000, "二点五" -> 2.5, "2.2万" -> 22000. None when it is no count ("百")."""
    tail = {"千": 1000.0, "万": 10000.0}.get(written[-1:])
    if written[:1].isascii():
        return float(written[:-1]) * tail if tail else float(written)
    whole, _, part = written.partition("点")
    if whole[:1] in "百千万":
        return None
    total = section = digit = 0
    for ch in whole:
        if ch in "十百千":
            section += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[ch]
            digit = 0
        elif ch == "万":
            total, section, digit = (total + section + digit) * 10000, 0, 0
        else:
            digit = "零一二三四五六七八九".find(ch.replace("〇", "零").replace("两", "二"))
    value = float(total + section + digit)
    if part:
        value += float("0." + "".join(str("零一二三四五六七八九".find(c.replace("〇", "零"))) for c in part))
    return value


def _number(written: str) -> float:
    return float(re.sub(r"[^\d.]", "", written))


def _written(text: str, start: int, end: int) -> Optional[str]:
    """A figure as written when it is not in kg or tonnes ("44,000 lbs"): said beside the converted kg."""
    figure = re.sub(r"\s+", " ", text[start:end])
    return figure if re.search(r"(?i)lb|pound|short|long|US\s", figure) else None


def _conversion(written: str) -> str:
    if re.search(r"(?i)long", written):
        return "1 long ton = 1,016.0469088 kg"
    if re.search(r"(?i)short|US\s", written):
        return "1 short ton = 907.18474 kg"
    return "1 lb = 0.45359237 kg"


def _subject(sentence: str, at: int, end: Optional[int] = None,
             kinds: Optional[set] = None) -> Tuple[Optional[str], str]:
    """What a mass figure at ``at`` limits - "container", "package" or "vehicle" (None: the sentence does not say) -
    and how that was read. A subject named right after the figure ("20 t per container, 2 t per crate") comes first,
    then a trailing "each" (the sentence's first subject), then the contents of a container ("the mass of panels in
    each container"), then a frame that names it before the figure ("the gross mass of each loaded container", "per
    stillage", "each delivery truck", "container weight"); failing all, the nearest subject noun before the figure,
    then after. A limit shared by a package and a container ("any crate, stillage or container"), or a container named
    only near a crane, a stillage or a truck, is no reading at all: None, and a person reads it.
    ``kinds``: the subject kinds of the whole sentence, when the caller already has them."""
    if end is not None:
        after = _AFTER_FIGURE_RE.match(sentence, end)
        if after:
            found = _SUBJECT_RE.search(after.group(0))
            if found:
                return found.lastgroup, "after"
    # only the words shortly before the figure are read (see _LOOK_BACK); the window starts at a word boundary
    start = max(0, at - _LOOK_BACK)
    before = sentence[start:at]
    if start:
        before = before[len(re.match(r"\S*", before).group(0)):]
    # A later figure with a new subject starts its own relation. Keep the
    # bounded window, but do not let an earlier "mass of each container"
    # capture ", and no crate ... 2 t" or ", while the crane ... 2 t".
    previous_figures = _mass_figures(before)
    if previous_figures:
        local = before[previous_figures[-1][2]:]
        # An included crate/stillage is cargo, not a newly stated limit subject.
        if _SUBJECT_RE.search(_INCLUDED_RE.sub(" ", local)):
            before = local
    subjects = list(_SUBJECT_RE.finditer(before))
    if not subjects:
        following = _SUBJECT_RE.search(sentence[at:at + _LOOK_BACK])
        return (following.lastgroup, "near") if following else (None, "none")

    def mixed_list(word: "re.Match[str]") -> bool:
        # the subject is one of "a crate, stillage or container": a package and a container share the limit
        for listed in _MIXED_LIST_RE.finditer(before):
            if listed.start() <= word.start() < listed.end():
                kinds = {m.lastgroup for m in _SUBJECT_RE.finditer(listed.group(0))}
                if "container" in kinds and len(kinds) > 1:
                    return True
        return False

    # "..., including stillages and dunnage, ...": what a limit includes does not stand between its subject and the figure
    included = [m.span() for m in _INCLUDED_RE.finditer(before)]

    def between(first: "re.Match[str]") -> bool:
        return any(m.lastgroup != first.lastgroup for m in subjects
                   if m.start() >= first.end() and not any(a <= m.start() < b for a, b in included))

    if end is not None and _TRAILING_EACH_RE.match(sentence, end):
        # "Crates delivered in containers shall weigh no more than 1,500 kg each": "each" is the sentence's subject.
        # "Each container shall carry 8 stillages of 2 t each": a stillage stands between - a person reads it.
        # "Crates shall not exceed 2 t each and containers shall not exceed 24 t each": the subject of the figure's own
        # part of the sentence (after the last ", ; and but"), not the sentence's first - a list of subjects ("crates
        # and stillages") is no break
        lists = [m.span() for m in _SUBJECT_LIST_RE.finditer(before)]
        cut = 0
        for m in _CONJUNCT_RE.finditer(before):
            if not any(a <= m.start() < b for a, b in lists):
                cut = m.end()
        own = [m for m in subjects if m.start() >= cut]
        first = own[0] if own else subjects[0]
        if (first.lastgroup == "container" and between(first)) or mixed_list(first):
            return None, "ambiguous"
        return first.lastgroup, "each"
    contents = list(_CONTENTS_OF_CONTAINER_RE.finditer(before))
    if contents:
        holder = [m for m in _SUBJECT_RE.finditer(before, contents[-1].start(), contents[-1].end())][-1]
        if not between(holder):
            return "container", "frame"
    for index, frame in enumerate(_SUBJECT_FRAMES):
        hits = list(frame.finditer(before))
        if hits:
            last = None
            for m in _SUBJECT_RE.finditer(before, hits[-1].start(), hits[-1].end()):
                last = m
            if last is not None:
                if index == 1 and last.lastgroup == "container" and between(last):
                    # "each container shall be lifted by a crane rated 50 t", "each container shall carry no more than 8
                    # stillages of 2 t": "each" names the container, but a crane, a stillage or a truck stands between it
                    # and the figure. Read as a container limit it would be "covered" by any plan - the tool does not
                    # guess whose limit it is, a person reads it
                    return None, "ambiguous"
                if mixed_list(last):
                    return None, "ambiguous"
                return last.lastgroup, "frame"
    last = subjects[-1]
    if mixed_list(last):
        return None, "ambiguous"
    if last.lastgroup == "package" and any(m.lastgroup == "container" for m in subjects):
        # no frame names it, and both a package and a container stand before the figure: a person reads it
        return None, "ambiguous"
    if kinds is None:
        kinds = _subject_kinds(_SUBJECT_RE.finditer(sentence))
    if last.lastgroup == "container" and ("vehicle" in kinds or "lift" in kinds):
        # "the mobile crane ... for container offloading is limited to 8 tonnes", "the prime mover and trailer with a
        # loaded 40HQ shall not exceed 40 t": whose limit is it? A crane's or a truck's would pass any container, so
        # the tool does not guess - a person reads it
        return None, "ambiguous"
    return last.lastgroup, "near"


def _basis(sentence: str) -> str:
    if _EXCL_TARE_RE.search(sentence):
        return "cargo"
    if _TARE_RE.search(sentence):
        return "gross"
    if _CARGO_BASIS_RE.search(sentence):
        return "cargo"
    if _GROSS_WORD_RE.search(sentence):
        return "gross"
    return "unstated"


def _upper_bound(sentence: str) -> bool:
    """Only recognise upper bounds; lower or mixed bounds need a person's reading.

    A naked "exceed" / "more than" is not an upper bound. Explicit negation,
    "no single container ... more than", or rejection of overweight deliveries
    provides its direction. This is deliberately conservative for mixed wording.
    """
    if _LOWER_BOUND_RE.search(sentence):
        return False
    # A bounded appositive does not change "no single lift ... shall exceed".
    # Keep other commas/conjunctions so one relation cannot borrow another's no.
    direction = _INCLUDED_APPOSITIVE_RE.sub(" ", sentence)
    remaining = _NO_SUBJECT_UPPER_RE.sub(" ", _LIMIT_NOT_RE.sub(" ", direction))
    if not _POSITIVE_COMPARISON_RE.search(remaining):
        return True
    # Do not borrow a "no" or refusal from another numeric relation in the sentence.
    if len(_mass_figures(sentence)) != 1:
        return False
    if _REJECT_OVER_RE.search(sentence):
        return True
    return False


def _mass_limits(body: str, context: str = "", in_chapter: bool = False) -> Dict[str, Any]:
    """The mass limits a clause sets, sorted by what they limit. A limit on a stillage, a crate, a piece or a crane
    lift is a per-package limit and a truck's is a vehicle limit: neither is ever compared with a container's gross
    mass. A figure in a sentence that reads like a transport limit but names none of these is returned as not placed,
    for a person - it never disappears. So does a sentence too dense to read figure by figure ("dense": its figure
    count and length; MAX_FIGURES_PER_SENTENCE, MAX_SENTENCE_CHARS)."""
    out: Dict[str, Any] = {"container": [], "basis": [], "written": {}, "package": [], "package_subjects": [], "vehicle": [],
                           "unplaced": [], "implausible": [], "pending": [], "dense": []}
    # the clause as a whole is about transport or packing ("Containers: 40HQ only. ... the terminal accepts up to 32 t")
    clause_transport = bool(_TRANSPORT_RE.search(_STRUCTURAL_LOAD_RE.sub(" ", body)) or _names_container(body)
                            or (context and _TRANSPORT_RE.search(context)))
    carried = (False, False)
    for sentence in (s for s in _SENTENCE_RE.split(body) if s and s.strip()):
        _checkpoint()
        plain = _STRUCTURAL_LOAD_RE.sub(" ", sentence)
        figures = _mass_figures(plain)
        own = (bool(_LIMIT_RE.search(plain)), bool(_MASS_WORD_RE.search(plain)))
        # "Maximum weight per container: 26 t; per crate: 2 t": a bare figure after a semicolon keeps the limit before it
        limit, massy = own if any(own) else carried
        carried = (limit, massy) if sentence.rstrip().endswith((";", "；")) else (False, False)
        if not figures:
            continue
        # "Each 40HQ shall not exceed 26 t": a container type code is a container term too
        # ... and under a packing / transport heading a limit needs no transport word of its own ("4.3.2 每件不得超过2吨")
        transport = bool(clause_transport or _TRANSPORT_RE.search(plain) or _names_container(plain) or (in_chapter and limit))
        if len(figures) > MAX_FIGURES_PER_SENTENCE or len(sentence.strip()) > MAX_SENTENCE_CHARS:
            # only a sentence whose figures could be read as a limit (placed or not placed below) goes to a person
            if (limit and (massy or transport)) or (transport and massy):
                out["dense"].append((len(figures), len(sentence.strip())))
            continue
        if limit and transport and not _upper_bound(plain):
            # Lower/mixed bounds are not maximum masses. Preserve the exact
            # sentence for human review rather than manufacturing an upper limit.
            out["unplaced"].append(sentence.strip())
            continue
        # the sentence's subject nouns, found once: every figure looks them up instead of re-scanning the sentence
        subjects = list(_SUBJECT_RE.finditer(plain))
        kinds = _subject_kinds(subjects)
        package_ends = [m.end() for m in subjects if m.lastgroup == "package"]
        package_words = [m.group(0).lower() for m in subjects if m.lastgroup == "package"]
        left = False
        implausible_before = len(out["implausible"])
        for kg, start, _end in figures:
            subject, how = _subject(plain, start, _end, kinds) if limit and (massy or transport) else (None, "none")
            if subject == "container" and not _CONTAINER_KG[0] <= kg <= _CONTAINER_KG[1]:
                # "shall not exceed 20.000 kg" (a European thousands point) is 20 kg, and no container is limited to 20 kg
                # or to 60 t: a figure outside what a container can weigh is never compared on its own. Beside a
                # plausible limit of the same clause it is one more figure (several figures: a person reads the clause);
                # alone, the sentence goes to a person (see logistics_clauses)
                out["implausible"].append(kg)
                continue
            if subject == "container":
                out["container"].append(kg)
                out["basis"].append(_basis(plain))
                written = _written(plain, start, _end)
                if written:
                    out["written"][kg] = written
            elif subject == "package":
                out["package"].append(kg)
                per = _SUBJECT_RE.search(_AFTER_FIGURE_RE.match(plain, _end).group(0)) if how == "after" else None
                if per:
                    out["package_subjects"].append(per.group(0).lower())        # "Tower crane | 2.5 tonnes per stillage"
                elif how == "each" and package_words:
                    out["package_subjects"].append(package_words[0])
                else:
                    before = bisect.bisect_right(package_ends, start)
                    out["package_subjects"].append(package_words[before - 1] if before else "package")
            elif subject == "vehicle":
                out["vehicle"].append(kg)
            else:
                left = True
        # a figure no kind took, in a sentence that reads like a transport limit, goes to a person - even when another
        # figure of the same sentence was placed ("20 t per container and 9,000 lbs per ...")
        if left and transport and (limit or massy):
            out["unplaced"].append(sentence.strip())
        elif implausible_before != len(out["implausible"]) and not out["container"]:
            out["pending"].append(sentence.strip())
    if out["implausible"]:
        if out["container"]:
            # one more figure beside the plausible limit: the clause has several figures and a person reads it
            out["container"] += out["implausible"]
        else:
            out["unplaced"] += out["pending"]
    return out


# a shipping container for certain: its VGM / MGW, a CTU, or a type code ("Refuse containers shall not exceed 1,100
# litres" names a bin)
_STRONG_CONTAINER_RE = re.compile(r"(?<![A-Za-z])(?:VGM|MGW|CTUs?|CSC)(?![A-Za-z])|(?<![A-Za-z0-9])(?:20|40|45)\s*(?:ft|foot|feet|['’])?"
                                  r"\s*-?\s*(?:HQ|HC|GP|DV|DC)(?![A-Za-z])|集装箱", re.I)
_LIFT_WORD_RE = re.compile(r"(?i)lift|crane|hoist|SWL|forklift|塔吊|起重|吊")


def _subject_kinds(matches) -> set:
    """The subject kinds a sentence names; "lift" when a crane, hoist or lift is among its packages."""
    kinds = set()
    for m in matches:
        kinds.add(m.lastgroup)
        if m.lastgroup == "package" and _LIFT_WORD_RE.search(m.group(0)):
            kinds.add("lift")
    return kinds


def _access_label(term: str) -> str:
    """A site-access term in words a statement can use: "08:00 to 17:00" -> "delivery hours 08:00 to 17:00",
    "vehicles no longer than" -> "vehicle length"; other terms as the tender writes them."""
    plain = re.sub(r"\s+", " ", term).strip()
    if re.match(r"\d", plain):
        return f"delivery hours {plain}"
    if re.match(r"(?i)deliver", plain):
        return "delivery hours"
    size = re.search(r"(?i)(longer|wider|higher|taller|heavier)\s+than", plain)
    if size:
        return "vehicle " + {"longer": "length", "wider": "width", "higher": "height", "taller": "height",
                             "heavier": "weight"}[size.group(1).lower()]
    return plain


_CODES: List["re.Pattern[str]"] = []


def _names_container(text: str) -> bool:
    """A container named in words or by a type code ("containers", "VGM", "40HQ", "40' HC", "20 ft general purpose")."""
    if not _CODES:
        from packing_assistant.tools.tender_parse import _CONTAINER_RE

        _CODES.append(_CONTAINER_RE)
    return bool(_CONTAINER_TERM_RE.search(text) or _CODES[0].search(text) or _GP_RE.search(text))


def _refuses(sentence: str) -> bool:
    """The "not" of a mass limit ("the payload of each 40HQ shall not exceed 22 t") refuses no type."""
    from packing_assistant.tools.tender_parse import _REFUSE_RE

    return bool(_REFUSE_RE.search(_LIMIT_NOT_RE.sub(" ", sentence)))


_FT_DOT_RE = re.compile(r"(?i)(?<=[\d\s-])(ft|foot)\.(?=\s*[a-z(/,])")         # "40 ft. containers": no end of a sentence


def _sizes_in(text: str) -> set:
    """Every container size named without a type: "20' or 40' containers" -> {"20 ft", "40 ft"}. "20' or 40' GP" gives
    20 ft too: the type stands after the last size only, and a person reads whether it is meant for both."""
    from packing_assistant.tools.tender_parse import _CN_SIZE, _CONTAINER_RE

    plain = _FT_DOT_RE.sub(r"\1", _GP_RE.sub("§", _CONTAINER_RE.sub("§", text)))
    sizes = set()
    for found in _SIZE_LIST_RE.finditer(plain):
        listed = [m for m in _SZ_ONE_RE.finditer(found.group(1) or found.group(2) or "")]
        # "20 or 40 containers" is a count: one size of the list must carry its unit ("20 or 40 ft", "20/40尺") or stand
        # beside a type code ("20 or 40' HC")
        if any(m.group(2) for m in listed) or ("§" in found.group(0) and listed):
            sizes |= {f"{_CN_SIZE.get(m.group(1), m.group(1))} ft" for m in listed}
    return sizes


def _container_types(body: str) -> Dict[str, List[str]]:
    """What a clause says about container types: named, allowed, refused (a sentence that also says not / no), by_leave
    ("only with the prior written approval of ..." - not a type the tender offers) and sizes without a type."""
    from packing_assistant.tools.tender_parse import _container_codes

    def codes_in(part: str) -> set:
        return _container_codes(part) | {f"{m.group(1)}GP" for m in _GP_RE.finditer(part)}

    codes, sizes = codes_in(body), _sizes_in(body)
    refused: set = set()
    by_leave: set = set()
    if codes or sizes:
        # a code in a sentence that also says not / no / excluded: the sentence may refuse it ("20GP containers are not
        # accepted") or not ("40HQ containers, which shall not be stacked"); the tool does not decide which
        for sentence in re.split(r"(?<=[;。；])\s*|(?<=[.])\s+", _FT_DOT_RE.sub(r"\1", body)):
            if _APPROVAL_RE.search(sentence) and _BY_LEAVE_RE.search(sentence):
                # "Panels shall be delivered in 40HQ, and open-top containers may be used only with approval": the part
                # that speaks of approval, when it names a type itself; else the whole sentence
                parts = [p for p in re.split(r"[,，]\s*|(?<![A-Za-z])(?:but|while|whereas)(?![A-Za-z])", sentence)
                         if _APPROVAL_RE.search(p) or _BY_LEAVE_RE.search(p)]
                named = set().union(*(codes_in(p) | _sizes_in(p) for p in parts)) if parts else set()
                by_leave |= named or (codes_in(sentence) | _sizes_in(sentence))
            elif _refuses(sentence):
                refused |= codes_in(sentence) | _sizes_in(sentence)
    offered = (codes | sizes) - by_leave
    return {"named": sorted((codes - by_leave) | (refused - by_leave)), "refused": sorted(refused - by_leave),
            "allowed": sorted((codes & offered) - refused), "sizes": sorted((sizes & offered) - refused), "by_leave": sorted(by_leave)}


def _handling_terms(body: str) -> List[str]:
    """What a clause asks of the packaging, in the clause's own words: "steel stillages", "A-frames", "upright transport",
    "no stacking", "protective film". "Flat rack containers" are containers, not racks."""
    out: List[str] = []
    for found in _STILLAGE_RE.finditer(body):
        noun = found.group(2).lower().rstrip("s")
        words = re.sub(r"[\s,]+", " ", found.group(1)).strip().lower()
        noun = "A-frame" if re.match(r"a[-‐–\s]?frame", noun) else noun
        words = re.sub(r"\ba[\s-]?frame\b", "A-frame", words)
        out.append(f"{words} {noun}s".strip())
    # "each stillage" beside "purpose-made steel stillages" is the same thing
    out = [t for t in dict.fromkeys(out) if not any(o != t and o.endswith(" " + t) for o in out)]
    for pattern, english in _CN_STILLAGE:
        found = re.search(pattern, body)
        if found:
            out.append(f"{english} ({found.group(0)})")
    for pattern, forbidden, label, no in _HANDLING_LABELS:
        if pattern.search(body):
            if label == "protection" and _FACE_RE.search(body):
                label = "face protection"
            out.append(no if no and forbidden.search(body) else label)
    return out


# "no more than 4 panels per stillage", "each A-frame shall carry a maximum of four (4) panels", "每个 A 字架最多放 4 块":
# the most panels one frame may hold. The same words about a container, a truck or a delivery are no such limit
_FEW = "one two three four five six seven eight nine ten eleven twelve".split()
_PANEL_COUNT = r"(\d{1,2}|" + "|".join(_FEW) + r")(?:\s*\(\s*\d{1,2}\s*\))?\s+(?:nos?\.?\s+(?:of\s+)?)?(?:[\w-]+\s+){0,2}?(?:panels?|units?|pieces?|pcs\.?)(?![A-Za-z])"
_AT_MOST = r"(?:(?:no|not)\s+more\s+than|not\s+exceed(?:ing)?|at\s+most|up\s+to|(?:a\s+)?max(?:imum)?\.?(?:\s+(?:number\s+)?of)?|limited\s+to)"
_ONE_FRAME = r"(?:stillages?|a[-‐–\s]?frames?|racks?|frames?|crates?)(?![A-Za-z])"
_OTHER_HOLDER_RE = re.compile(r"(?i)container|truck|lorr|trailer|vehicle|deliver|shipment|trip|day|floor|level|storey")
_FRAME_COUNT_RES = tuple(re.compile(p, re.I) for p in (
    r"(?<![A-Za-z])" + _AT_MOST + r"\s+" + _PANEL_COUNT + r"(?P<between>[^.;:]{0,60}?)(?<![A-Za-z])(?:per|each|every|any|one|a|the|on|in)\s+(?:[\w-]+\s+){0,2}?" + _ONE_FRAME,
    r"(?<![A-Za-z])(?:each|every|any|per|single|one|an?)\s+(?:[\w'-]+\s+){0,3}?" + _ONE_FRAME + r"(?P<between>[^.;]{0,60}?)(?<![A-Za-z])" + _AT_MOST + r"\s+" + _PANEL_COUNT,
    _ONE_FRAME + r"\s*[:,–-]\s*(?P<between>[^.;]{0,30}?)(?<![A-Za-z])" + _AT_MOST + r"\s+" + _PANEL_COUNT + r"\s+(?:each|per\s+\w+)"))
_CN_FRAME = r"(?:每(?:个|只|套)?|单个|一个)\s*(?:钢制|专用)?\s*(?:A\s?[字型形]\s?架|(?:钢|铁|货|托|运输|周转|玻璃|专用)?架子?)"
_CN_COUNT = r"(\d{1,2}|[一二两三四五六七八九十]{1,3})\s*(?:块|片|件|樘|榀)"
_CN_FRAME_COUNT_RES = (
    re.compile(_CN_FRAME + r"(?P<between>[^。；;]{0,20}?)(?:不(?:得|应|能|宜|可|许|准)?(?:超过|多于|大于)|最多|至多|限(?:放|装))[^。；;\d一二两三四五六七八九十]{0,8}" + _CN_COUNT, re.I),
    re.compile(_CN_FRAME + r"(?P<between>[^。；;\d一二两三四五六七八九十]{0,20}?)" + _CN_COUNT + r"[^。；;，,]{0,4}(?:以内|以下)", re.I))


def most_panels(body: str) -> Optional[int]:
    """The most panels one stillage, A-frame, rack or crate may hold by this clause (the lowest number), or None."""
    found = []
    for sentence in _SENTENCE_RE.split(body):
        for pattern in (*_FRAME_COUNT_RES, *_CN_FRAME_COUNT_RES):
            for m in pattern.finditer(sentence or ""):
                if _OTHER_HOLDER_RE.search(m.group("between")) or re.search("柜|车|集装箱|批", m.group("between")):
                    continue
                written = next(g for g in m.groups() if g and g != m.group("between"))
                number = _FEW.index(written.lower()) + 1 if written.lower() in _FEW else _cn_number(written)
                if number and 1 <= number <= 30:
                    found.append(int(number))
    return min(found, default=None)


def asks_for_stillages(terms: Sequence[str]) -> bool:
    """Whether handling terms ask for upright transport or for a frame that holds the panels."""
    return any(t == "upright transport" or re.search(r"stillages|A-frames|racks|steel frames", t) for t in terms)


_MAX_TERMS = 12         # terms of one clause a statement lists; a tender clause has a handful
_VAGUE_HOURS_RE = re.compile(r"(?i)delivery hours|(?:working|site) hours|(?:进场|到场|送货|卸[货车])时间|(?:进入|驶入)(?:施工)?(?:工地|现场|场地)")


def _access_terms(body: str) -> List[str]:
    """Site access terms in the clause's own words, delivery hours in full ("delivery hours between 9.30 am and 4.30 pm
    on weekdays"), in the order the clause gives them."""
    found: List[Tuple[int, str]] = []
    hours = []
    timed = bool(_TIME_CONTEXT_RE.search(body))
    for m in _HOURS_RE.finditer(body):
        written = re.sub(r"\s+", " ", m.group(0)).strip(" ,(的")
        written = written if re.search(r"\bm\.$", written) else written.rstrip(".")         # "4.30 p.m." keeps its stop, "Saturdays." does not
        # clock times only: "1:50 to 1:100" is a drawing scale, "4.10 to 4.12" are clauses
        if not timed or _RATIO_WORD_RE.search(body, max(0, m.start() - 40), m.start()):
            continue
        if not re.search(r"(?i)a\.?m|p\.?m|hrs?|hours|noon|midnight|[:：点时]", written):
            continue
        hours.append(m.span())
        found.append((m.start(), f"delivery hours {written}"))
    for m in _NO_DELIVERY_RE.finditer(body):
        hours.append(m.span())
        written = re.sub(r"\s+", " ", m.group(0))
        found.append((m.start(), written[:1].lower() + written[1:]))
    hours.sort()
    starts = [a for a, _ in hours]
    for m in _SITE_ACCESS_RE.finditer(body):
        before = bisect.bisect_left(starts, m.end())
        if before and hours[before - 1][1] > m.start():
            continue                    # part of the delivery hours already read in full
        if m.group(0)[:1].isdigit() and (not timed or _RATIO_WORD_RE.search(body, max(0, m.start() - 40), m.start())):
            continue
        found.append((m.start(), _access_label(m.group(0))))
    terms = list(dict.fromkeys(t for _, t in sorted(found)))
    # "delivery hours" (or 进场时间) says less than "delivery hours 08:00 to 17:00": the specific one is kept
    vague = _VAGUE_HOURS_RE if any(t.startswith("delivery hours ") for t in terms) else None
    terms = [t for t in terms if not (vague and vague.fullmatch(t))]
    return terms[:_MAX_TERMS] + ([f"and {len(terms) - _MAX_TERMS} more"] if len(terms) > _MAX_TERMS else [])


def _notice_terms(body: str) -> List[str]:
    """How a delivery is announced: "three working days' notice", "48 hours in advance", "delivery booking system"."""
    if not _DELIVERY_WORD_RE.search(body):
        return []
    return list(dict.fromkeys(re.sub(r"\s+", " ", m.group(0)).strip() for pattern in (_NOTICE_RE, _BOOKING_RE)
                              for m in pattern.finditer(body)))


def _storage_text(body: str) -> str:
    """The sentences of a clause that say where panels may be kept: "no storage on Site", "an off-site holding yard"."""
    said = [s.strip() for s in _SENTENCE_RE.split(body) if s and _STORAGE_RE.search(s) and _STORED_GOODS_RE.search(s)]
    return (_quote(body) if len(body) <= 300 else _quote(" ... ".join(said), 400)) if said else ""


def logistics_clauses(text: str, source: Optional[str] = None, *,
                      not_used: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Every clause of the tender that sets a logistics requirement, with its kinds and what it states.

    ``source``: the tender's file name (a page of a PDF is cited with it).
    ``not_used``: a list that receives the clauses standing under a packing / transport / delivery heading that the reader
    found no use for, with their text - so that a requirement it does not know is still in front of a person.
    A clause inherits the context of its headings: "4.2.1 ...A字架竖直放置" needs no 包装 of its own under "4.2 包装要求".
    Nothing with a mass or container term in a transport or packing context disappears: a clause (or a sentence of
    one) that the reader cannot place in a kind becomes an "unplaced" clause, which build_checks turns into a row
    for a person that quotes it."""
    from packing_assistant.tools.tender_parse import _CONTAINER_RE, _LASHING_RE

    found: List[Dict[str, Any]] = []
    # every row of a table shares its caption and header: what they say is read once per table, not once per row
    arounds: Dict[str, Tuple[bool, bool]] = {}
    chapters: Dict[str, bool] = {}
    for unit in _clause_units(text, source):
        _checkpoint()
        # a table row is read with its column's unit ("5" under "Max gross mass (t)" is 5 t); the row is quoted as written
        # (long runs of spaces read as one: the patterns below are written for words, not for layout)
        body = re.sub(r"\s{2,}", " ", unit.get("read") or unit["text"])
        around = unit.get("context") or ""
        if around not in arounds:
            arounds[around] = (bool(_CONTEXT_RE.search(around)), bool(_TRANSPORT_RE.search(around)))
        around_context, around_transport = arounds[around]
        under = unit.get("heads") or ""
        if under not in chapters:
            chapters[under] = bool(_LOGISTICS_HEADING_RE.search(_TENDER_PAPERS_RE.sub(" ", under)) and not _TENDER_PAPERS_RE.search(under))
        in_chapter = chapters[under]
        if unit.get("title") is True:
            continue                    # a bare heading: its clauses are read, it asks for nothing itself
        own_context = bool(around_context or _CONTEXT_RE.search(body))
        context = own_context or in_chapter
        kinds: List[str] = []
        detail: Dict[str, Any] = {}
        types = _container_types(body)
        if types["named"] or types["sizes"] or types["by_leave"]:
            kinds.append("container_type")
            detail.update(types)
        limits = _mass_limits(body, around, in_chapter)
        if limits["container"]:
            kinds.append("gross_mass")
            bases = list(dict.fromkeys(limits["basis"]))
            detail.update(limits_kg=sorted(set(limits["container"])), basis=bases[0] if len(bases) == 1 else "unstated")
        if limits["package"]:
            kinds.append("per_package_limit")
            detail.update(package_limits_kg=sorted(set(limits["package"])),
                          package_subjects=list(dict.fromkeys(limits["package_subjects"])),
                          package_pairs=sorted({(_noun(w), kg) for w, kg in zip(limits["package_subjects"], limits["package"])}))
        securing = sorted({m.group(0) for m in _LASHING_RE.finditer(body)} | {m.group(0) for m in _SECURING_EXTRA_RE.finditer(body)},
                          key=str.lower)
        # under a packing heading alone, "secured" may be a bond: the word must be one of lashing
        if securing and (own_context or (in_chapter and any(not re.match(r"(?i)secur", t) for t in securing))):
            kinds.append("securing")
            detail["securing_terms"] = securing
        unmodelled = _handling_terms(body)
        most = most_panels(body)
        if most:
            detail["max_panels"] = most
            unmodelled = [*unmodelled, f"no more than {most} panel{'' if most == 1 else 's'} in each"]
        if unmodelled and (context or most):
            kinds.append("handling")
            detail["unmodelled"] = unmodelled
        if _CRATE_RE.search(body) and context:
            kinds.append("crating")
        if _SEQUENCE_RE.search(body) and context:
            kinds.append("delivery_sequence")
            detail["sequence_terms"] = list(dict.fromkeys(re.sub(r"\s+", " ", m.group(0)).lower() for m in _SEQUENCE_RE.finditer(body)))[:6]
        access = _access_terms(body)
        notice = _notice_terms(body)
        if notice:
            detail["notice_terms"] = notice
            if "delivery_sequence" not in kinds:
                access += notice
        if access or limits["vehicle"]:
            kinds.append("site_access")
            detail.update(access_terms=access, vehicle_limits_kg=sorted(set(limits["vehicle"])))
        # ("no storage of flammable liquids on site" is no storage of panels)
        stored = _storage_text(body) if _STORAGE_RE.search(body) and (own_context or in_chapter or _PANEL_WORD_RE.search(body)) else ""
        if stored:
            kinds.append("storage")
            detail["storage_text"] = stored
        if _PLAN_RE.search(body) and _SUBMIT_RE.search(body):
            kinds.append("logistics_plan_submission")
            detail["plan_asked"] = _PLAN_RE.search(body).group(0)
        # the safety net: a mass or container term in a transport / packing context that no kind took
        plain = _STRUCTURAL_LOAD_RE.sub(" ", body)
        container_term = bool(_CONTAINER_TERM_RE.search(plain) or _CONTAINER_RE.search(plain) or _GP_RE.search(plain))
        term = bool(container_term or _mass_figures(plain) or _MASS_WORD_RE.search(plain))
        # a type code is transport ("Each 40HQ ..."); the bare word "container" is not ("Refuse containers ...")
        transport = bool(around_transport or _TRANSPORT_RE.search(_CONTAINER_TERM_RE.sub(" ", plain))
                         or _CONTAINER_RE.search(plain) or _GP_RE.search(plain)
                         or (in_chapter and _LIMIT_RE.search(plain) and _mass_figures(plain)))
        if limits["dense"]:
            # too many figures in one sentence to read them one by one: the clause goes to a person as a whole
            kinds.append("unplaced")
            detail["dense"] = {"sentences": len(limits["dense"]), "mass_figures": max(n for n, _ in limits["dense"]),
                               "chars": max(c for _, c in limits["dense"])}
        if limits["unplaced"]:
            if "unplaced" not in kinds:
                kinds.append("unplaced")
            detail["unplaced_text"] = " ... ".join(limits["unplaced"])
        elif not kinds and not unit.get("name_only") and term and (transport or (_STRONG_CONTAINER_RE.search(plain) and _LIMIT_RE.search(plain))) and not (
                _TABLE_LABEL_RE.match(plain) and len(plain.split()) <= 8 and not _mass_figures(plain)):
            # (a table's caption, "Table 4-1 Container limits", is read with its rows, not as a requirement)
            # "The VGM of each container ... shall not exceed the MGW on the CSC plate": no figure, still a limit
            kinds.append("unplaced")
            detail["unplaced_text"] = unit["text"]
        if limits["written"]:
            detail["limits_written"] = {_kg(kg): written for kg, written in limits["written"].items()}
        if kinds:
            found.append({**unit, "kinds": kinds, **detail, "sha256": _sha(unit["text"].encode("utf-8"))})
        elif in_chapter and not_used is not None and not (
                unit.get("lead_in") or unit.get("name_only") or _SECTION_LINE_RE.match(unit["text"])
                or (_TABLE_LABEL_RE.match(unit["text"]) and len(unit["text"].split()) <= 8)):
            not_used.append({"clause": unit["clause"], "cite": unit["cite"], "locator": unit["locator"],
                             "heading": _quote(under, 160), "text": _quote(unit["text"], _QUOTE_CHARS)})
    return found


_CHOOSE = "Choose one in the Container type box and press the button again."


def _and(words: Sequence[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else list(words))


def _offers(clause: Dict[str, Any], code: Optional[str]) -> bool:
    """Whether the clause allows this type: it names it, or it names its size without a type and the code is the plain
    (general purpose) container of that size. "20' containers" allows a 20GP; "40' containers" does not say that a high
    cube is accepted, so a 40HQ stays a question for a person."""
    if not code or code in (clause.get("refused") or []):
        return False
    return code in (clause.get("allowed") or []) or (code.endswith("GP") and f"{code[:2]} ft" in (clause.get("sizes") or []))


def _ref(clause: Dict[str, Any]) -> str:
    """How a statement names the clause: the tender's own reference ("Clause 4.9", "Clause 4.9(a)", "Part C Clause 12",
    "Table 4-1, row 4.9", "line 3 of itt.md")."""
    return clause.get("cite") or f"Clause {clause['clause']}"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _refs(clauses: Sequence[Dict[str, Any]]) -> str:
    cites = [_ref(c) for c in clauses]
    if cites and all(c.startswith("Clause ") for c in cites):
        return "Clause " + ", ".join(c[len("Clause "):] for c in cites)
    return "; ".join(cites)


def _ref_of(clauses: Sequence[Dict[str, Any]], ident: Optional[str]) -> str:
    return next((_ref(c) for c in clauses if c["clause"] == ident), f"Clause {ident}")


_NOUN = {"crane": "lift", "cranes": "lift", "lifting": "lift", "lifts": "lift", "hoist": "lift", "hoists": "lift", "swl": "lift",
         "塔吊": "lift", "起重": "lift", "吊": "lift", "木箱": "crate", "包装箱": "crate", "铁箱": "crate", "每架": "frame", "托盘": "pallet", "单件": "piece", "每件": "piece", "构件": "piece",
         "包装件": "package", "铁架": "frame", "钢架": "frame", "货架": "frame", "托架": "frame", "板块": "panel"}


def _noun(word: str) -> str:
    word = word.lower()
    if word in _NOUN:
        return _NOUN[word]
    if re.match(r"a\s?[字型形]\s?架|a[-‐–\s]?frame", word):
        return "A-frame"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


def _quote(text: str, limit: int = 300) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip().replace('"', "'")
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def container_decision(clauses: Sequence[Dict[str, Any]], known: Optional[Sequence[str]] = None,
                       requested: Optional[str] = None) -> Dict[str, Any]:
    """Which container type the plan is made for, and why: the type the request names, else the tender's clause,
    else 40HQ by default - said so (the program did not recognise one; that is not "the tender names none").

    A type the planner cannot model, several types, a size with no type ("40 ft containers") or a code in a sentence
    that also says not / no: no plan, a person chooses. The planner's own list of
    types is the only list (pack_ship_solve.known_container_types)."""
    if known is None:
        from packing_assistant.tools.pack_ship_solve import known_container_types

        known = known_container_types()
    if requested:
        code = str(requested).strip().upper()
        tender = container_decision(clauses, known)
        if code not in known:
            return {"type": None, "source": "request", "clause": None, "named": code, "tender": tender,
                    "reason": f"The request names {code}; the planner can only model {', '.join(known)}. No plan was made."}
        same = next((c for c in clauses if "container_type" in c["kinds"] and _offers(c, code)), None)
        others = [c for c in clauses if "container_type" in c["kinds"] and (c.get("named") or c.get("sizes")) and not _offers(c, code)]
        said = (f"; {_ref(same)} " + ("names the same type." if code in (same.get("allowed") or []) else
                                      f"names {code[:2]} ft containers.") if same else
                f"; {_refs(others)} {'name' if len(others) > 1 else 'names'} "
                f"{', '.join(dict.fromkeys(n for c in others for n in (c.get('named') or []) + (c.get('sizes') or [])))}." if others else
                "; the program did not recognise a container type in the tender.")
        return {"type": code, "source": "request", "clause": same["clause"] if same else None, "tender": tender,
                "reason": f"Container type {code} chosen by a person{said}"}
    # a type the tender only lets in "with the prior written approval" is not a type it offers
    naming = [c for c in clauses if "container_type" in c["kinds"] and (c.get("named") or c.get("sizes"))]
    if not naming:
        leave = [c for c in clauses if c.get("by_leave")]
        return {"type": DEFAULT_CONTAINER, "source": "default", "clause": None,
                "reason": "The program did not recognise a container type in the tender (20GP / 40GP / 40HQ / 45HQ, open top, flat rack); "
                          f"the plan uses {DEFAULT_CONTAINER}, the planner's default."
                          + (f" {_cap(_refs(leave))} allows {', '.join(sorted({t for c in leave for t in c['by_leave']}))} only with approval."
                             if leave else "")}
    allowed = sorted({code for c in naming for code in c.get("allowed") or []})
    # "40' high cube" in one clause and "each 40' container" in the next is one type, not two
    sizes = sorted({size for c in naming for size in c.get("sizes") or []} - {f"{code[:2]} ft" for code in allowed})
    refs = ", ".join(c["clause"] for c in naming)
    said = _cap(_refs(naming))
    if len(allowed) == 1 and not sizes:
        code = allowed[0]
        chosen = next(c for c in naming if code in (c.get("allowed") or []))
        clause = chosen["clause"]
        if code not in known:
            return {"type": None, "source": "tender_clause", "clause": clause, "named": code,
                    "reason": f"{_cap(_ref(chosen))} names {code}; the planner can only model {', '.join(known)}. No plan was made: "
                              "a person plans this container type."}
        return {"type": code, "source": "tender_clause", "clause": clause,
                "reason": f"Container type {code} taken from {_ref(chosen)}."}
    if not allowed and sizes:
        refused = sorted({code for c in naming for code in c.get("refused") or []})
        planned = {s: [k for k in known if k.startswith(s[:2])] for s in sizes}
        if len(sizes) > 1:
            why = f"{said} names {_and(sizes)} containers. The tender allows more than one container type. {_CHOOSE}"
        else:
            why = (f"{said} names {sizes[0]} containers without the type" + (f" ({' or '.join(planned[sizes[0]])})" if planned[sizes[0]] else "")
                   + f". {_CHOOSE}")
        return {"type": None, "source": "tender_clause", "clause": refs, "named": ", ".join(sizes + refused),
                "reason": why}
    if not allowed:
        refused = sorted({code for c in naming for code in c.get("refused") or []})
        return {"type": None, "source": "tender_clause", "clause": refs, "named": ", ".join(refused),
                "reason": f"{said} names {', '.join(refused)} in a sentence that also says not / no / excluded; the program "
                          f"does not decide whether that allows or excludes it. Read the clause. {_CHOOSE}"}
    options = allowed + [s for s in sizes]
    return {"type": None, "source": "tender_clause", "clause": refs, "named": ", ".join(options),
            "reason": f"{said} names {', '.join(options)}. The tender allows more than one container type. {_CHOOSE}"}


# ---------------------------------------------------------------------------------------------------------
# plan figures

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plan_sha256(plan: Optional[Dict[str, Any]]) -> Optional[str]:
    if not plan:
        return None
    stable = {k: v for k, v in plan.items() if k not in ("elapsed_s",)}
    if isinstance(stable.get("parse"), dict):
        # how the sheet was read is a function of the panel list's bytes (hashed in inputs.panel_list) and the reader;
        # kept out so the plan hash names the plan, and a plan made before the reading record keeps its hash
        stable["parse"] = {k: v for k, v in stable["parse"].items() if k != "reading"}
    return _sha(json.dumps(stable, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"))


def container_tare_kg(container_type: str) -> Optional[float]:
    """The container's tare from the in-repo knowledge base (approximate; the CSC plate on the box governs)."""
    from packing_assistant.knowledge import load_kb

    spec = (load_kb().get("containers") or {}).get(str(container_type or "").upper()) or {}
    if spec.get("tare_kg") is not None:
        return float(spec["tare_kg"])
    if spec.get("tare_ton_approx") is not None:
        return round(float(spec["tare_ton_approx"]) * 1000.0, 1)
    return None


def heaviest_container(per_container: Sequence[Dict[str, Any]], container_type: str) -> Dict[str, Any]:
    """The heaviest loaded container of a plan: its number, the cargo in it (panels and crates, from the engine's
    per-container load), the container's tare and their sum, the gross mass. One computation for the link's mass
    statement, the model's pack_plan result and the reply check, so the three cannot disagree. The rated payload
    of the container type is a different figure and is not here."""
    heaviest = max(per_container, key=lambda item: float(item.get("cargo_kg") or 0))
    cargo = float(heaviest.get("cargo_kg") or 0)
    tare = container_tare_kg(container_type)
    return {"heaviest_container_no": heaviest.get("container_no"), "max_cargo_kg": cargo, "container_tare_kg": tare,
            "max_gross_kg": round(cargo + tare, 1) if tare is not None else None, "containers": len(per_container)}


def container_cap(clauses: Sequence[Dict[str, Any]], container_type: str) -> Optional[Dict[str, Any]]:
    """The most cargo one container may carry under the tender's own limit, and the clause: {"max_cargo_kg", "limit_kg",
    "cite"}. The lowest limit counts. A limit on the loaded container leaves the cargo what the empty container does not
    weigh; so does one that does not say which it means (the stricter reading). Clauses with several figures are left
    to the person who reads them. None: no limit that can be used."""
    tare = container_tare_kg(container_type)
    caps = []
    for clause in clauses:
        limits = clause.get("limits_kg") or []
        if "gross_mass" not in clause["kinds"] or len(limits) != 1 or clause.get("dense") or tare is None:
            continue
        cargo = limits[0] if clause.get("basis") == "cargo" else limits[0] - tare
        if cargo > 0:
            caps.append({"max_cargo_kg": round(cargo, 1), "limit_kg": limits[0], "clause": clause["clause"], "cite": _ref(clause),
                         "basis": clause.get("basis") or "unstated"})
    return min(caps, key=lambda c: c["max_cargo_kg"], default=None)


def plan_within(run_plan: Any, cap: Optional[Dict[str, Any]], packing_options: Optional[Dict[str, Any]],
                upright: Optional[Dict[str, Any]] = None, **call: Any) -> Dict[str, Any]:
    """The loading plan; when its heaviest container is over the tender's limit, the plan with that limit kept instead
    (plan["load_limit"] says so, with the number of containers without it). Where no such plan is found - one panel alone
    is over the limit - the first plan stays, and the mass statement says that it is over (plan["limit_not_kept"]: why).
    ``upright``: the stillage option for a plan in crates, to say beside it what the panels take standing up."""
    def heaviest(made: Dict[str, Any]) -> float:
        return max((float(c.get("cargo_kg") or 0) for c in made.get("per_container") or []), default=0.0)

    options = dict(packing_options or {})
    plan = run_plan(**call, **({"packing_options": options} if options else {}))
    if plan.get("can_fit") is not True:
        return plan
    if cap and heaviest(plan) > cap["max_cargo_kg"]:
        _checkpoint()
        kept = run_plan(**call, packing_options={**options, "max_cargo_kg": cap["max_cargo_kg"]})
        if kept.get("can_fit") is True and heaviest(kept) <= cap["max_cargo_kg"]:
            kept["load_limit"] = {**cap, "containers_without": plan.get("containers_used")}
            plan = kept
        else:
            # one unit alone is over it, or the containers it takes are more than the program searches
            plan["limit_not_kept"] = "unit" if kept.get("can_fit") is True else "search"
    if upright and not options.get("panel_stillage") and (plan.get("packaging_model") or {}).get("flat_panels"):
        # the tender asks for crates, often with one panel in each: what the panels would take standing up is worth a question
        _checkpoint()
        other = run_plan(**call, packing_options={**options, "panel_stillage": upright, **({"max_cargo_kg": cap["max_cargo_kg"]} if cap else {})})
        if other.get("can_fit") is True and other["containers_used"] < plan["containers_used"] and (not cap or heaviest(other) <= cap["max_cargo_kg"]):
            plan["upright_containers"] = other["containers_used"]
    return plan


def list_totals(materials: Sequence[Dict[str, Any]], reading: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Rows, pieces and mass of the panel list and its heaviest panel, plan or no plan: the first thing a person checks
    against their own sum. The reader's own totals (reading: rows_used, pieces, total_kg) win where it gives them.
    ``unread``: rows whose count or mass could not be used, so the totals are not the whole list."""
    from packing_assistant.tools.pack_ship_solve import _first_written, _weight_cell

    pieces, mass, unread = 0, 0.0, 0
    heaviest: Optional[Tuple[float, str]] = None
    for m in materials or []:
        count = _weight_cell(_first_written(m, "quantity", "数量", "qty"))
        count = 1.0 if count is None and not (m.get("meta") or {}).get("quantity_invalid") else count
        unit = _weight_cell(_first_written(m, "weight_kg", "单重_kg"))
        total = _weight_cell(_first_written(m, "total_weight_kg", "总重_kg"))
        usable = count is not None and count == count and count >= 1 and not (m.get("meta") or {}).get("quantity_invalid")
        if usable:
            pieces += int(count)
        if not (unit and unit > 0) and total and total > 0 and usable:
            unit = total / count
        if not usable or not (unit and unit > 0):
            unread += 1
            continue
        mass += unit * count
        if heaviest is None or unit > heaviest[0]:
            heaviest = (round(unit, 1), str(m.get("id") or m.get("name") or ""))
    read = reading or {}
    return {"rows": read.get("rows_used") if read.get("rows_used") is not None else len(materials or []),
            "pieces": read.get("pieces") if read.get("pieces") is not None else pieces,
            "total_kg": round(float(read["total_kg"] if read.get("total_kg") is not None else mass), 1),
            "heaviest_panel_kg": heaviest[0] if heaviest else None, "heaviest_panel": heaviest[1] if heaviest else None, "unread": unread}


def totals_sentence(totals: Optional[Dict[str, Any]]) -> str:
    """"60 rows, 184 pieces, 67,328 kg" - and, when rows are missing from it, that they are."""
    if not totals or not totals.get("rows"):
        return ""
    count = lambda n, word: f"{_kg(n)} {word}{'' if n == 1 else 's'}"      # noqa: E731
    return (f"{count(totals['rows'], 'row')}, {count(totals['pieces'], 'piece')}, {_kg(totals['total_kg'])} kg"
            + (f" ({count(totals['unread'], 'row')} that must be fixed first {'is' if totals['unread'] == 1 else 'are'} not fully in these figures)" if totals.get("unread") else ""))


def heaviest_unit(plan: Optional[Dict[str, Any]], totals: Optional[Dict[str, Any]]) -> Tuple[Optional[float], str]:
    """The mass of the heaviest packed unit (stillage or crate with its panels) and how sure it is: "" as the planner
    gives it; "at most": the most panels one stillage holds x the heaviest panel + the stillage; "at least": the average
    crate of the container where that is highest (the planner gave containers, not crates). (None, "") without a plan."""
    model = (plan or {}).get("packaging_model") or {}
    for given in (model.get("heaviest_unit_kg"), (plan or {}).get("heaviest_unit_kg")):
        if given:
            return round(float(given), 1), ""
    panel = (totals or {}).get("heaviest_panel_kg")
    if model.get("kind") == "stillage" and panel and model.get("panels_per_unit"):
        most = float(panel) * int(model["panels_per_unit"]) + float(model.get("tare_kg_each") or 0)
        cap = model.get("max_gross_kg")
        return round(min(most, float(cap)) if cap else most, 1), "at most"
    average = [float(c.get("cargo_kg") or 0) / int(c["boxes"]) for c in (plan or {}).get("per_container") or [] if c.get("boxes")]
    return (round(max(average), 1), "at least") if average and max(average) > 0 else (None, "")


_ONE_PANEL = ("panel", "piece", "unit", "item")


_CRATE_WORDS = r"(?:crat(?:es?|ed|ing)|(?:timber|wooden|plywood|packing)\s+(?:cases?|boxes))"
_CRATE_WORD_RE = re.compile(r"(?<![A-Za-z])" + _CRATE_WORDS + r"(?![A-Za-z])|木箱|包装箱|胶合板箱|板条箱", re.I)
_FRAME_WORD_RE = re.compile(r"(?<![A-Za-z])(?:stillages?|a[\s-]?frames?|racks?|trestles?|(?:steel|metal|transport)\s+frames?)(?![A-Za-z])|架", re.I)
#: "packed in sturdy timber crates", "each crate shall ...": the panels are in crates. "All timber packaging including crates
#: shall be heat-treated" is a rule for whatever timber there is
_IN_CRATES_RE = re.compile(r"(?<![A-Za-z])(?:pack(?:ed)?|transport(?:ed)?|ship(?:ped)?|deliver(?:ed)?|suppl(?:y|ied)|placed?|protect(?:ed)?|load(?:ed)?)\s+(?:[\w-]+\s+){0,6}?" + _CRATE_WORDS + r"(?![A-Za-z])"
                           r"|(?:^|[.;:]\s*|\d\s+)(?:(?:the|all|any|each|every|no)\s+)?(?:[\w-]+\s+){0,2}?" + _CRATE_WORDS
                           + r"\s+(?:shall|must|is\s+to|are\s+to|to)(?![A-Za-z])|(?:采用|使用|装入|装在|放入|用)[^。；，]{0,8}(?:木箱|包装箱|胶合板箱|板条箱)", re.I)
_TREATED_RE = re.compile(r"(?<![A-Za-z])(?:ISPM|heat[\s-]treat\w*|fumigat\w*|phytosanitary)|热处理|熏蒸|检疫", re.I)
_NO_CRATES_RE = re.compile(r"(?<![A-Za-z])(?:not|no|never)(?![A-Za-z])(?:(?!used|old|damaged|second|exceed|more|heav|over|stack|open)[^.;]){0,40}?" + _CRATE_WORDS
                           + r"|" + _CRATE_WORDS + r"[^.;]{0,20}\s(?:shall|must|may|are|is)\s+not\s+(?:be\s+)?(?:used|accepted|allowed|permitted)"
                           r"|(?:不得|不应|不能|禁止|严禁|不接受)(?:(?!旧|破|超过)[^。；，]){0,8}(?:木箱|包装箱)", re.I)


def crates_wanted(clauses: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The clauses that take it that the panels are in crates or cases: they ask for them, or set a rule for each one. A
    clause that names stillages as well leaves it open, and a rule for timber packaging in general says nothing about it."""
    out = []
    for clause in clauses:
        text = clause["text"]
        if not {"crating", "per_package_limit"} & set(clause["kinds"]) or not _CRATE_WORD_RE.search(text) or _NO_CRATES_RE.search(text):
            continue
        if _IN_CRATES_RE.search(text) and not _FRAME_WORD_RE.search(text) or not (_FRAME_WORD_RE.search(text) or _TREATED_RE.search(text)):
            out.append(clause)
    return out


def stillage_option(clauses: Sequence[Dict[str, Any]], panels_per_stillage: Optional[int] = None, *,
                    anyway: bool = False) -> Optional[Dict[str, Any]]:
    """What the planner is told about stillages: ``packing_options["panel_stillage"]``. Large flat panels travel standing in
    frames, so that is how they are planned: when a clause asks for upright transport, stillages or A-frames, when a
    person says how many panels one stillage holds, and also when the tender says nothing about the packing - the
    program's crates, often with one panel in each, gave seven containers for thirty panels. None when the tender asks for
    crates (``anyway``: the option all the same, for the count that stands beside the crates). Goods that are no flat
    panels go into crates either way. The mass limit is the tender's own limit per stillage, crate, package or lift (the
    lowest one), never the limit per container or panel."""
    asking = [c for c in clauses if asks_for_stillages(c.get("unmodelled") or [])]
    if not asking and panels_per_stillage is None and not anyway and crates_wanted(clauses):
        return None
    limits = [(kg, c) for c in clauses for noun, kg in c.get("package_pairs") or [] if noun not in _ONE_PANEL]
    limit, clause = min(limits, key=lambda pair: pair[0]) if limits else (None, None)
    counts = [c for c in clauses if c.get("max_panels")]
    fewest = min(counts, key=lambda c: c["max_panels"], default=None)
    source = [_ref(clause)] if clause else [_refs(asking)] if asking else []
    if fewest and _ref(fewest) not in source:
        source.append(_ref(fewest))
    if panels_per_stillage is not None:
        source.append(f"{panels_per_stillage} panels per stillage, given by a person")
    if not source:
        source.append("the tender does not say how the panels are packed")
    return {"max_gross_kg": limit, "panels_per_stillage": panels_per_stillage,
            **({"max_panels": fewest["max_panels"]} if fewest else {}), "source": "; ".join(source)}


def _kg(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:,.1f}".rstrip("0").rstrip(".") if number != int(number) else f"{int(number):,}"


def _packed(plan: Dict[str, Any]) -> Dict[str, Any]:
    """The number of stillages and, apart from them, of crates: a list with brackets has both."""
    model = plan.get("packaging_model") or {}
    if model.get("kind") == "stillage" and model.get("units"):
        return {"stillages": model["units"], **({"crates": model["crates"]} if model.get("crates") else {})}
    return {"crates": plan.get("n_boxes")}


def _loads(plan: Optional[Dict[str, Any]], *, rows: bool) -> Optional[str]:
    """A fingerprint of what stands in each container: its units and cargo mass, or (rows) which rows of the list went into
    it. In the figures of the statements that rest on it, so that a change in container 15 is seen although the text
    names the first twelve, and a heavier container asks for its lashing to be looked at again."""
    per = (plan or {}).get("per_container")
    if not per:
        return None
    whole = [[c.get("container_no"), sorted((c.get("rows") or {}).items())] if rows else
             [c.get("container_no"), c.get("boxes"), c.get("cargo_kg"), sorted((c.get("box_types") or {}).items())] for c in per]
    return _sha(json.dumps(whole, ensure_ascii=False, default=str).encode("utf-8"))[:16]


def _tare_words(model: Dict[str, Any]) -> str:
    """"430 kg for each empty stillage", "340 to 390 kg for each empty stillage (2,530 kg in all)"."""
    most, least, total = model.get("tare_kg_each"), model.get("tare_kg_each_min"), model.get("tare_kg_total")
    if least is None or least == most:
        return f"{_kg(most)} kg for each empty stillage"
    return f"{_kg(least)} to {_kg(most)} kg for each empty stillage" + (f" ({_kg(total)} kg in all)" if total else "")


#: "Crates shall be of new timber, strong enough for ...": a crate clause the strength row answers. Marking, opening,
#: returning a crate is another matter
_STRENGTH_RE = re.compile(r"(?i)strength|strong|structur|design|robust|sturd|rigid|adequate|capable|withstand|calculat|engineer|load|timber|plywood|steel|"
                          r"materials?\b|强度|刚度|结构|设计|牢固|坚固|承载|承重|计算|木材|材质|钢")


def _rows_per_container(plan: Dict[str, Any], limit: int = 12) -> str:
    from packing_assistant.tools.pack_ship_solve import cell_text

    parts = []
    per = plan.get("per_container") or []
    for item in per[:limit]:
        rows = ", ".join(f"{cell_text(row)} x {n}" for row, n in (item.get("rows") or {}).items())
        parts.append(f"{item.get('container_no')}: {rows or '(no rows)'}")
    more = f"; (+{len(per) - limit} more in {PLAN_FILE})" if len(per) > limit else ""
    return "; ".join(parts) + more


# ---------------------------------------------------------------------------------------------------------
# the checks: one matrix row and one statement per (clause, kind)

def _check(kind: str, clause: Optional[Dict[str, Any]], status: str, text: str, figures: Dict[str, Any],
           note: str, placeholder: bool) -> Dict[str, Any]:
    ref = clause["clause"] if clause else None
    return {"key": f"{kind}@{ref or 'none'}", "kind": kind, "clause": ref, "cite": _ref(clause) if clause else None,
            "locator": clause["locator"] if clause else None,
            "clause_text": clause["text"] if clause else None, "clause_sha256": clause["sha256"] if clause else None,
            "status": status, "text": text, "figures": figures, "note": note, "placeholder": placeholder,
            "owner": KIND_OWNER[kind]}


def _placeholder(owner: str, body: str) -> str:
    return f"[TO CONFIRM by {owner}: {body}]"


def _not_complete(plan: Dict[str, Any], ctype: Optional[str], unit: str) -> str:
    """Why a plan states no count: crates are left over. A search that stopped at its own limit says so - that is not
    "the cargo does not fit"."""
    per = plan.get("per_container") or []
    search = plan.get("search") or {}
    if search.get("limited_by") == "unit" and search.get("text"):
        # more containers do not help here, and a shorter list neither: the planner says what does
        return "the loading plan is not complete: " + str(search["text"]).strip().rstrip(".")
    placed = sum(int(item.get("boxes") or 0) for item in per)
    stopped = search.get("stopped_at") or len(per)
    needed = search.get("needed_at_least")
    return (f"the loading plan is not complete: {len(per)} x {ctype} containers hold {placed} of the {plan.get('n_boxes')} {unit}s. "
            f"The program stopped at {stopped} containers"
            + (", a limit of the program and not of the cargo" if search.get("reason") == "limit" else "")
            + (f"; at least {needed} are needed" if needed and needed > stopped else "")
            + ". Link a shorter list (one zone or floor at a time) or choose a larger container type")


def list_caveats(reading: Optional[Dict[str, Any]], limit: int = 4) -> Tuple[List[str], List[str]]:
    """What the count does not hold, from how the list was read: (left out, assumed). Left out: other sheets that look
    like a list, rows with a mark or a quantity that were not planned. Assumed: "no quantity column: 1 piece per row"."""
    from packing_assistant.tools.pack_ship_solve import cell_text

    read = reading or {}
    out = [f"sheet {cell_text(s.get('name'))} ({s.get('rows')} rows) was not read" for s in read.get("sheets_not_read") or []
           if s.get("looks_like_list")]
    rows = read.get("rows_not_used") or []
    if rows:
        shown = "; ".join(f"row {r.get('row')}" + (f" {cell_text(r['mark'])}" if r.get("mark") else "") + (f" ({r['why']})" if r.get("why") else "")
                          for r in rows[:limit])
        out.append(f"{len(rows)} row{'s are' if len(rows) > 1 else ' is'} not in the plan: {shown}" + ("; ..." if len(rows) > limit else ""))
    return out, [str(a.get("text")).rstrip(".") for a in read.get("assumptions") or [] if a.get("text")]


def build_checks(clauses: Sequence[Dict[str, Any]], decision: Dict[str, Any], plan: Optional[Dict[str, Any]],
                 panel_list: str, *, totals: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """The rows of the logistics response. Never "covered" without a plan figure that shows it. ``totals``: rows, pieces
    and mass of the panel list (list_totals), stated whether or not a plan was made."""
    checks: List[Dict[str, Any]] = []
    solved = bool(plan and plan.get("ok") and plan.get("source") == "solver")
    # a plan that does not fit (can_fit is not true) leaves crates unplaced: it evidences no type, count or mass
    fits = solved and plan.get("can_fit") is True
    by_kind = {kind: [c for c in clauses if kind in c["kinds"]] for kind in ("container_type", "gross_mass", "per_package_limit",
                                                                              "securing", "handling", "crating", "delivery_sequence",
                                                                              "site_access", "storage", "logistics_plan_submission", "unplaced")}
    model = (plan or {}).get("packaging_model") or {}
    unit = "stillage" if model.get("kind") == "stillage" else "crate"       # what the planner packed the panels in
    packed = f"{unit}s and crates" if unit == "stillage" and model.get("crates") else f"{unit}s"
    unit_kg, unit_sure = heaviest_unit(plan if fits else None, totals)
    panel_kg = (totals or {}).get("heaviest_panel_kg")
    handling = by_kind["handling"]
    # "each A-frame weighs at most 2.5 t": the clause's row is the limit. That the panels stand on A-frames is another
    # clause's requirement; said again under this number it is one more row with nothing new in it
    telling = [c for c in handling if not ("per_package_limit" in c["kinds"] and asks_for_stillages(c.get("unmodelled") or [])
                                           and len(c["unmodelled"]) == 1)]
    handling = telling if any(asks_for_stillages(c.get("unmodelled") or []) for c in telling) else handling
    stillage_words = list(dict.fromkeys(w for c in handling for w in c.get("unmodelled") or []))
    # "purpose-made steel stillages" in one clause and "each stillage" in the next are the same stillages
    stillage_words = [w for w in stillage_words if not any(o != w and o.endswith(" " + w) for o in stillage_words)]
    unmodelled_packing = bool(handling)
    if decision.get("type") is None:
        no_plan_why = decision.get("reason")
    else:
        no_plan_why = _why_no_plan(plan)
    ctype = (plan or {}).get("container_type") if solved else decision.get("type")
    cons = (plan or {}).get("conservation") or {}
    per = (plan or {}).get("per_container") or []
    no_fit_why = _not_complete(plan, ctype, unit) if solved and not fits else ""
    if decision.get("source") == "request" and decision.get("type"):
        type_source = "a person"
    elif decision.get("source") == "tender_clause" and decision.get("type"):
        type_source = _ref_of(clauses, decision["clause"])
    else:
        type_source = None

    # container type: one row per clause that names one; a default is its own row
    deciding = next((c for c in by_kind["container_type"] if c["clause"] == decision.get("clause")), None)
    naming = [c for c in by_kind["container_type"] if c.get("named") or c.get("sizes")]
    for clause in by_kind["container_type"] if naming else [None, *by_kind["container_type"]]:
        leave = ", ".join((clause or {}).get("by_leave") or [])
        if clause is not None and clause not in naming:
            # "open-top or flat rack containers only with the prior written approval": not offered, so nothing to state
            why = f"{_ref(clause)} allows {leave} containers only with approval"
            checks.append(_check("container_type", clause, "human_required",
                                 _placeholder("logistics", why + (f". The plan uses {ctype} and none of them" if solved and ctype not in
                                                                  clause["by_leave"] else "") + "; ask for the approval if one is needed"),
                                 {"with_approval_only": leave, "plan_container_type": ctype if solved else None}, why, True))
            continue
        named = ", ".join((clause.get("named") or []) + (clause.get("sizes") or [])) if clause else ""
        if clause is None:
            figures = {"container_type": ctype, "source": decision.get("source")}
            if solved:
                why = (f"The program did not recognise a container type in the tender. The loading plan uses {ctype}, "
                       + ("the type a person chose. " if decision.get("source") == "request" else "the planner's default. "))
                checks.append(_check("container_type", None, "human_required",
                                     why + _placeholder("logistics", "read the tender for a container type and confirm the type to be offered"
                                                        + (f"; {no_fit_why}" if no_fit_why else "")),
                                     figures, decision["reason"], True))
            else:
                checks.append(_check("container_type", None, "human_required",
                                     _placeholder("logistics", f"container type; {no_plan_why}"), figures, no_plan_why, True))
            continue
        figures = {"clause_names": named, "plan_container_type": ctype if solved else None, "type_source": type_source,
                   "can_fit": plan.get("can_fit") if solved else None}
        if leave:
            figures["with_approval_only"] = leave
        only_by_leave = f" {leave} containers need approval and are not offered." if leave else ""
        if solved and not fits:
            checks.append(_check("container_type", clause, "gap",
                                 _placeholder("logistics", f"container type ({_ref(clause)} names {named}): {no_fit_why}. "
                                                           "The type is offered once a complete plan shows it"),
                                 figures, no_fit_why, True))
        elif solved and _offers(clause, ctype) and decision.get("type") == ctype:
            by_name = ctype in (clause.get("allowed") or [])
            checks.append(_check("container_type", clause, "covered",
                                 f"{_cap(_ref(clause))}: the panels will be shipped in {ctype} containers. The loading plan "
                                 f"was computed for {ctype}, "
                                 + (f"chosen by a person; {_ref(clause)} names {named}." if type_source == "a person" else
                                    f"the type taken from {type_source}" + ("." if type_source == _ref(clause) else
                                                                            f", which {_ref(clause)} also names."))
                                 + only_by_leave,
                                 figures, "plan container_type equals the type the clause names" if by_name else
                                 "the plan's type has the size the clause names", False))
        elif solved:
            why = (f"{_cap(_ref(clause))} names {named}; the plan was made in {ctype}"
                   + (" (the engine changed the requested type)" if decision.get("type") and ctype != decision.get("type") else "")
                   + (f". The clause does not say whether a high cube {ctype[:2]} ft container is accepted"
                      if ctype.endswith("HQ") and f"{ctype[:2]} ft" in (clause.get("sizes") or []) else ""))
            checks.append(_check("container_type", clause, "human_required", _placeholder("logistics", why + "."), figures, why, True))
        else:
            checks.append(_check("container_type", clause, "human_required",
                                 _placeholder("logistics", f"container type ({_ref(clause)} names {named}). {no_plan_why}"),
                                 figures, no_plan_why, True))

    # containers used: the count, tied to the clause the type came from
    count_clause = deciding
    if solved:
        n = plan.get("containers_used")
        search = plan.get("search") or {}
        types = sorted({t for item in plan.get("per_container") or [] for t in (item.get("box_types") or {})})
        figures = {"containers_used": n, "container_type": ctype, "pieces": cons.get("pieces_in"),
                   "cargo_net_kg": cons.get("kg_in"), "panel_list": panel_list, **_packed(plan),
                   "can_fit": plan.get("can_fit")}
        if model.get("panels_per_unit") and unit == "stillage":
            figures["panels_per_unit"] = model["panels_per_unit"]
        if not fits:
            # the number the search stopped at is no container count: it is not printed as one
            figures.pop("containers_used")
            figures["stopped_at"] = search.get("stopped_at") or n
        left_out, assumed = list_caveats(((plan.get("parse") or {}).get("reading")))
        where = f"{_cap(_ref(count_clause))}: t" if count_clause else "T"
        if not fits:
            # crates are left out of the containers: no count is stated, only why
            text = _placeholder("logistics", f"number of containers for the {cons.get('pieces_in')} items "
                                             f"({_kg(cons.get('kg_in'))} kg net) of panel list {panel_list}: {no_fit_why}. "
                                             "No count is stated until then")
            checks.append(_check("containers_used", count_clause, "gap", text, figures, "the plan is not complete", True))
        else:
            text = (f"{where}he loading plan places the {cons.get('pieces_in')} items ({_kg(cons.get('kg_in'))} kg net) of panel list "
                    f"{panel_list} in {n} x {ctype} container{'' if n == 1 else 's'}; every piece and kilogram "
                    + ("the program read" if left_out else "on the list")
                    + f" is in it ({cons.get('pieces_in')} pieces on the list, {cons.get('pieces_out')} in the plan).")
            if model.get("text"):
                text += f" {_cap(str(model['text']).strip().rstrip('.'))}."
            elif cons.get("pieces_in") and cons.get("pieces_in") == plan.get("n_boxes") and plan["n_boxes"] > (n or 0):
                text += " The plan puts each panel in a crate of its own; stillages that hold several panels usually need fewer containers."
            if plan.get("upright_containers"):
                text += (f" Standing upright in stillages the panels would take about {plan['upright_containers']} x {ctype}: to plan that way, give the "
                         "number of panels per stillage.")
            held = plan.get("load_limit")
            if held:
                fewer = held.get("containers_without")
                text += (f" No container is loaded above the {_kg(held['limit_kg'])} kg of {held['cite']}"
                         + (f"; without that limit {fewer} would be enough." if fewer and fewer < (n or 0) else "."))
                if held.get("basis") == "unstated":
                    # the stricter reading costs containers: which one is meant is worth a question
                    text += " " + _placeholder("logistics", f"{held['cite']} does not say whether the empty container counts towards the limit. "
                                                            "The plan takes it that it does; if only the cargo counts, fewer containers may be enough")
            if assumed:
                text += " Assumed when the list was read: " + "; ".join(assumed) + "."
            status, note, placeholder = "covered", "count from the loading plan", False
            if decision.get("type") and ctype != decision["type"]:
                status, note = "human_required", f"plan made in {ctype}, not the {decision['type']} asked for"
                text += " " + _placeholder("logistics", note)
                placeholder = True
            else:
                upright = any(asks_for_stillages(c.get("unmodelled") or []) for c in handling)
                if unit == "stillage" and not upright:
                    # no clause asks for it: that the panels stand in frames is a choice, and it decides the count
                    crated = crates_wanted(clauses)
                    figures["packaging_open"] = [{"clause": c.get("clause"), "cite": c.get("cite")} for c in crated] or True
                    text += " " + _placeholder("the packing designer", (
                        f"{_refs(crated)} speak{'s' if len(crated) == 1 else ''} of crates, and the panels are planned standing in stillages because the number "
                        "of panels per stillage was given. Confirm that stillages are accepted" if crated else
                        "no clause says how the panels are packed, so the program stands them in stillages, the usual way for large flat panels. Confirm that")
                        + ", and the stillage (size, own mass, panels per stillage), before the count is used")
                    status, note = "partial", "the planner's own stillage; no clause asks for it"
                if unmodelled_packing:
                    refs = _refs(handling)
                    if unit == "stillage" and not upright:
                        text += " " + _placeholder("the packing designer", f"confirm what {refs} asks for ({', '.join(stillage_words)}); it is not modelled")
                    elif unit == "stillage":
                        text += " " + _placeholder("the packing designer", f"confirm the stillage (size, own mass, panels per stillage) and what "
                                                   f"else {refs} asks for ({', '.join(stillage_words)}) before the count is used - the "
                                                   "stillage is the planner's assumption")
                    else:
                        text += (f" The count rests on the planner's own crate model ({plan.get('n_boxes')} crates, {len(types)} crate "
                                 f"type{'s' if len(types) != 1 else ''}, listed in {PLAN_FILE}); "
                                 + _placeholder("logistics", f"re-confirm the count once the packaging of {refs} "
                                                             f"({', '.join(stillage_words)}) is sized - it is not modelled"))
                    status, note = "partial", (f"the planner's own stillage, not a design for {refs}" if unit == "stillage" else
                                               f"crate model, not the packaging {refs} asks for")
                if not count_clause:
                    # the type came from the request or the default, not from a clause the count could satisfy
                    status, note = "human_required", "the program found no clause that names the planned container type"
                    text += " " + _placeholder("logistics", f"the program found no clause that names {ctype}; confirm the container "
                                                            "type before this count is stated")
                    placeholder = True
                if held and held.get("basis") == "unstated" and not unmodelled_packing and count_clause:
                    status, note = "partial", "the clause does not say whether its limit includes the empty container"
                    figures["reason"] = "tare_unclear"
                if assumed and status == "covered":
                    status, note = "partial", "the list was read with an assumption"
            figures["reason"] = ("left_out" if left_out else "no_clause" if not count_clause else "type_changed" if placeholder else
                                 "packaging" if unmodelled_packing and not figures.get("packaging_open") else figures.get("reason") or ("assumed" if assumed else None)
                                 or ("packaging_open" if figures.get("packaging_open") else None))
            if left_out:
                status, note, placeholder = "human_required", "part of the panel list is not in the count", True
                text += " " + _placeholder("logistics", "the count leaves out part of the panel list: " + "; ".join(left_out))
            checks.append(_check("containers_used", count_clause, status, text, figures, note, placeholder))
    else:
        checks.append(_check("containers_used", count_clause, "human_required",
                             _placeholder("logistics", "number of containers" + (f" for panel list {panel_list} ({totals_sentence(totals)})"
                                                                                 if totals_sentence(totals) else "") + f". {no_plan_why}"),
                             {"containers_used": None, **({"rows": totals["rows"], "pieces": totals["pieces"],
                                                           "cargo_net_kg": totals["total_kg"]} if totals_sentence(totals) else {})},
                             no_plan_why, True))

    # gross mass per loaded container, against each limit
    for clause in by_kind["gross_mass"]:
        limits = clause.get("limits_kg") or []
        basis = clause.get("basis")
        if not fits or not per:
            why = no_plan_why if not solved else no_fit_why or "the plan has no per-container figures"
            checks.append(_check("gross_mass", clause, "human_required",
                                 _placeholder("logistics", f"gross mass per container ({_ref(clause)}). {why}"),
                                 {"limit_kg": limits[0] if len(limits) == 1 else limits}, why, True))
            continue
        mass = heaviest_container(per, ctype)
        heaviest = {"container_no": mass["heaviest_container_no"]}
        cargo, tare, gross = mass["max_cargo_kg"], mass["container_tare_kg"], mass["max_gross_kg"]
        figures = {"limit_kg": limits[0] if len(limits) == 1 else limits, "limit_basis": basis, **mass}
        if len(limits) != 1 or tare is None or clause.get("dense"):
            why = (("several mass figures in one clause: " + ", ".join(_kg(x) for x in limits)) if len(limits) != 1 else
                   f"no tare for {ctype}" if tare is None else
                   "another sentence of the clause has too many figures to read one by one; a person reads it first")
            figures["reason"] = "several" if len(limits) != 1 else "no_tare" if tare is None else "dense"
            checks.append(_check("gross_mass", clause, "human_required",
                                 _placeholder("logistics", f"gross mass per container ({_ref(clause)}): {why}"), figures, why, True))
            continue
        limit = limits[0]
        compared = cargo if basis == "cargo" else gross
        label = f"cargo mass (panels and {packed})" if basis == "cargo" else "gross mass"
        written = (clause.get("limits_written") or {}).get(_kg(limit))
        head = (f"{_cap(_ref(clause))} limits the {'cargo' if basis == 'cargo' else 'gross'} mass of each loaded container to "
                f"{_kg(limit)} kg" + (f" (written as {written}; {_conversion(written)})" if written else "")
                + f". The heaviest planned container (no. {heaviest.get('container_no')} of {len(per)}) carries "
                f"{_kg(cargo)} kg of {'panels, stillages and crates' if ' and ' in packed else 'panels and ' + packed}; with the {ctype} tare of {_kg(tare)} kg (knowledge base, approximate - the "
                f"container's CSC plate governs) its gross mass is {_kg(gross)} kg.")
        if compared > limit:
            if basis == "unstated" and cargo <= limit:
                why = "the clause does not say whether the limit includes the tare: cargo is within it, gross is not"
                figures["reason"] = "tare_unclear"
                checks.append(_check("gross_mass", clause, "human_required", head + " " + _placeholder("logistics", why), figures, why, True))
            else:
                over = round(compared - limit, 1)
                checks.append(_check("gross_mass", clause, "gap",
                                     head + f" The {label} exceeds the limit by {_kg(over)} kg: the plan does not meet "
                                     f"{_ref(clause)}. " + _placeholder("logistics", "put less in each container and plan again before this statement can be made"),
                                     figures, f"over the limit by {_kg(over)} kg", True))
            continue
        margin = round(limit - compared, 1)
        figures["margin_kg"] = margin
        text = head + f" That is {_kg(margin)} kg under the limit" + (" (compared as gross, the stricter reading, because the clause does not say)" if basis == "unstated" else "") + "."
        if unmodelled_packing or unit == "stillage":
            refs = _refs(handling)
            if unit == "stillage":
                # the frames are in the figure, with a mass the planner assumed
                text += " " + _placeholder("logistics", f"the plan counts {_tare_words(model)}, which is "
                                                        "an assumption, and no dunnage; confirm both against the "
                                                        f"{_kg(margin)} kg margin before the VGM is signed")
                note = "within the limit by the plan's figures; the mass of the empty stillages is assumed"
            else:
                text += " " + _placeholder("logistics", f"the mass of the packaging of {refs} and of dunnage is not included; confirm it fits "
                                                        f"within the {_kg(margin)} kg margin before the VGM is signed")
                note = f"within the limit by the plan's figures; packaging mass of {refs} not modelled"
            checks.append(_check("gross_mass", clause, "partial", text, figures, note, False))
        else:
            text += " Dunnage and lashing material are not included; the shipper's signed VGM governs."
            checks.append(_check("gross_mass", clause, "covered", text, figures, "per-container figure within the limit", False))

    if not by_kind["gross_mass"]:
        # no container mass limit read: said so, never silence (a limit worded otherwise is also in an unplaced row)
        figures: Dict[str, Any] = {"limit_kg": None}
        known_gross = ""
        if fits and per:
            heaviest = max(per, key=lambda item: float(item.get("cargo_kg") or 0))
            tare = container_tare_kg(ctype)
            if tare is not None:
                figures.update(max_cargo_kg=float(heaviest.get("cargo_kg") or 0),
                               max_gross_kg=round(float(heaviest.get("cargo_kg") or 0) + tare, 1))
                known_gross = f" (the plan's heaviest container: {_kg(figures['max_gross_kg'])} kg gross, tare approximate)"
        others = [c for c in by_kind["per_package_limit"] + by_kind["unplaced"]]
        checks.append(_check("gross_mass", None, "human_required",
                             _placeholder("logistics", "no gross-mass limit per loaded container was recognised in the tender" + known_gross
                                          + ". A person checks the tender for a container mass limit (VGM, payload, maximum gross "
                                            "weight, a crane or road limit) before any container mass is stated"
                                          + (f"; see also {_refs(others)}" if others else "")),
                             figures, "no gross-mass clause recognised", True))

    broken = [c for c in checks if c["kind"] == "gross_mass" and c["status"] == "gap"]
    for count in [c for c in checks if c["kind"] == "containers_used" and broken and fits]:
        count["figures"]["reason"] = "over_limit"
        count.update(status="human_required", placeholder=True, note="the plan is over a limit per container",
                     text=count["text"] + " " + _placeholder("logistics", f"this count is over the limit of {', '.join(str(c['cite']) for c in broken)}; "
                                                                          "it changes once the limit is kept"))

    # a limit per stillage / crate / piece / lift: never a container limit, never compared with a container's gross mass
    for clause in by_kind["per_package_limit"]:
        limits = clause.get("package_limits_kg") or []
        subject = " / ".join(dict.fromkeys(_noun(w) for w in clause.get("package_subjects") or [])) or "package"
        figures = {"limit_kg": limits[0] if len(limits) == 1 else limits, "limit_per": subject,
                   **(_packed(plan) if solved else {unit + "s": None}),
                   # what the limit is about: when a panel or a packed unit gets heavier, this statement must be read again
                   "heaviest_panel_kg": panel_kg, "heaviest_unit_kg": unit_kg}
        pairs = clause.get("package_pairs") or [(subject, x) for x in limits]
        # with stillages and crates in one plan: a limit per crate is about the crates, one per stillage about the stillages,
        # one per package or lift about the heavier of the two
        crate_kg = model.get("heaviest_crate_kg") if unit == "stillage" else None

        def heaviest_of(noun: str) -> Tuple[Optional[float], str]:
            if not crate_kg or not unit_kg or noun in ("stillage", "A-frame", "frame", "rack"):
                return unit_kg, unit
            return (crate_kg, "crate") if noun == "crate" or crate_kg > unit_kg else (unit_kg, unit)

        about, about_word = max((heaviest_of(noun) for noun, _kg_ in pairs if noun not in _ONE_PANEL), key=lambda h: h[0] or 0, default=(unit_kg, unit))
        figures.update(heaviest_unit_kg=about, heaviest_unit=about_word if about else None)
        over = []
        if panel_kg:
            over += [f"the heaviest panel alone ({_kg(panel_kg)} kg) is over the {_kg(kg)} kg per {noun}" for noun, kg in pairs if panel_kg > kg]
        if unit_kg and unit_sure != "at most" and not over:
            over += [f"the heaviest {heaviest_of(noun)[1]} of the plan ({'at least ' if unit_sure else ''}{_kg(heaviest_of(noun)[0])} kg) is over the {_kg(kg)} kg per {noun}"
                     for noun, kg in pairs if noun not in _ONE_PANEL and heaviest_of(noun)[0] > kg]
        known = [f"the heaviest panel on the list weighs {_kg(panel_kg)} kg"] if panel_kg else []
        if about:
            known.append(f"the heaviest {about_word} of the plan weighs {unit_sure + ' ' if unit_sure else ''}{_kg(about)} kg "
                         f"(the planner's own {about_word}, not a design)")
        checks.append(_check("per_package_limit", clause, "gap" if over else "human_required",
                             _placeholder("the packing designer",
                                          f"{_ref(clause)} limits each {subject} to {' / '.join(_kg(x) + ' kg' for x in limits)}. "
                                          f"That is a limit per {subject}, not per container: it is not compared with any "
                                          "container's gross mass. "
                                          + (_cap("; ".join(over)) + ". " if over else "")
                                          + (_cap(" and ".join(known)) + ". " if known and not over else "")
                                          + f"A person checks each {subject} against the limit"),
                             figures, "over the limit" if over else "per-package limit; a person checks it", True))

    # not modelled: securing, handling, delivery sequence
    for clause in by_kind["securing"]:
        terms = ", ".join(clause.get("securing_terms") or [])
        figures = {"mid50": (plan or {}).get("mid50") if solved else None, "loads": _loads(plan, rows=False) if solved else None}
        checks.append(_check("securing", clause, "human_required",
                             _placeholder("a competent person", f"cargo securing / lashing to {_ref(clause)}"
                                                                 + (f" (the clause's terms: {terms})" if terms else "") + ". "
                                                                 "Not modelled by the planner: the lashing plan is designed and signed "
                                                                 "separately (the plan gives the centre of gravity only)"),
                             figures, "not modelled", True))
    if not by_kind["securing"]:
        checks.append(_check("securing", None, "human_required",
                             _placeholder("a competent person", "no cargo securing / lashing clause was recognised in the tender. Every "
                                                                 "container still needs a lashing plan (CTU Code), designed and signed "
                                                                 "separately; the planner does not model securing"),
                             {"mid50": (plan or {}).get("mid50") if solved else None, "loads": _loads(plan, rows=False) if solved else None},
                             "no securing clause recognised", True))
    for clause in handling:
        words = ", ".join(clause.get("unmodelled") or [])
        frame = next((re.sub(r"s(?=$| \()", "", w) for w in clause.get("unmodelled") or [] if re.search(r"stillages|A-frames|racks|steel frames", w)), "")
        if unit == "stillage":
            why = ("The plan stands the panels upright in stillages of its own size, which is an assumption and not a design; nothing stands on "
                   "top of them. Protection of the panels is not checked")
        else:
            why = ("Not modelled: " + (f"the planner has no {frame} size, tare or capacity, and " if frame else "the planner ")
                   + "does not model upright, no-stacking or protection rules")
        figures, status, note = {"asks_for": words}, "human_required", "not modelled"
        most, held = clause.get("max_panels"), model.get("panels_per_unit") if fits else None
        if most and held:
            figures.update(max_panels=most, panels_per_unit=held)
            why += f". The plan puts at most {held} in each"
            if held > most:
                status, note = "gap", "more panels in one stillage than the clause allows"
        checks.append(_check("handling", clause, status, _placeholder("logistics", f"{words} ({_ref(clause)}). {why}"), figures, note, True))
    for clause in by_kind["delivery_sequence"]:
        figures = {"rows_per_container": _rows_per_container(plan) if solved else None, "loads": _loads(plan, rows=True) if solved else None}
        asked = [t for t in clause.get("sequence_terms") or [] if re.match(r"just|call", t)] + (clause.get("notice_terms") or [])
        if asked:
            figures["asks_for"] = ", ".join(asked)
        checks.append(_check("delivery_sequence", clause, "human_required",
                             _placeholder("the project manager", f"delivery sequence ({_ref(clause)}"
                                                                   + (f"; the clause asks for {', '.join(asked)}" if asked else "")
                                                                   + "). Not modelled: the "
                                                                   "plan loads by packing, not by the installation programme"
                                                                   + (f" (plan: {figures['rows_per_container']})" if solved else "")),
                             figures, "not modelled", True))

    for clause in by_kind["site_access"]:
        terms = ", ".join(clause.get("access_terms") or [])
        vehicle = clause.get("vehicle_limits_kg") or []
        gross = heaviest_container(per, ctype)["max_gross_kg"] if vehicle and fits and per else None
        over = gross is not None and any(gross > x for x in vehicle)
        said = "; ".join(p for p in (terms, ("vehicle mass " + " / ".join(_kg(x) + " kg" for x in vehicle)) if vehicle else "") if p)
        checks.append(_check("site_access", clause, "gap" if over else "human_required",
                             _placeholder("the project manager", f"site access and delivery constraints of {_ref(clause)} ({said}). "
                                          "Not modelled: the plan does not check vehicle size or weight, delivery hours or "
                                          "loading-bay clearance"
                                          + ("; a vehicle's gross weight includes the vehicle, so a pass is never read from a "
                                             "container's gross mass" if vehicle else "")
                                          + (f". The heaviest planned container alone is {_kg(gross)} kg gross"
                                             + (", already over the vehicle limit" if over else "; the truck and trailer come on top")
                                             if gross is not None else "")),
                             {"access_terms": terms or None, "vehicle_limit_kg": (vehicle[0] if len(vehicle) == 1 else vehicle) or None,
                              **({"max_gross_kg": gross} if vehicle else {})},
                             "over the vehicle limit" if over else "not modelled", True))
    for clause in by_kind["storage"]:
        checks.append(_check("storage", clause, "human_required",
                             _placeholder("the project manager", f"storage ({_ref(clause)}): \"{clause['storage_text']}\". The plan does not cover "
                                          "storage; a person decides where the panels wait between the port and the site, and who pays"),
                             {"quoted": clause["storage_text"]}, "not modelled", True))
    for clause in by_kind["logistics_plan_submission"]:
        asked = clause.get("plan_asked") or "packing / logistics plan"
        if fits:
            sha = plan_sha256(plan) or ""
            figures = {"plan_file": PLAN_FILE, "plan_sha256": sha, "containers_used": plan.get("containers_used"),
                       "container_type": ctype, "panel_list": panel_list}
            checks.append(_check("logistics_plan_submission", clause, "partial",
                                 f"{_cap(_ref(clause))} asks for a {asked}. A draft loading plan made from panel list {panel_list} "
                                 f"is attached as {PLAN_FILE} (sha256 {sha[:12]}): {plan.get('containers_used')} x {ctype}. "
                                 + _placeholder("logistics", "the draft is internal and not confirmed; a person confirms the plan, "
                                                             "its format and the submission date the clause sets before it is sent"),
                                 figures, "draft plan attached; a person confirms it and the date", False))
        else:
            why = no_plan_why if not solved else no_fit_why
            checks.append(_check("logistics_plan_submission", clause, "human_required",
                                 _placeholder("logistics", f"the {asked} {_ref(clause)} asks for: there is no loading plan to "
                                                           f"attach. {why}"),
                                 {"plan_file": None}, why, True))
    # the safety net: what the reader found but could not place goes to a person, quoted - it never disappears
    for clause in by_kind["unplaced"]:
        dense = clause.get("dense")
        if dense:
            # one row for the clause, never read figure by figure and never quoted (it may be the whole upload)
            checks.append(_check("unplaced", clause, "human_required",
                                 _placeholder("logistics", ("too many figures in one sentence" if dense["mass_figures"] >
                                                            MAX_FIGURES_PER_SENTENCE else "a sentence too long")
                                                           + " for a reliable reading — "
                                                           f"{_ref(clause)} has a sentence with {dense['mass_figures']} mass "
                                                           f"figure(s) ({dense['chars']} characters). The tool did not read its "
                                                           f"limits one by one; a person reads {_ref(clause)} and says which "
                                                           "limits apply to the plan"),
                                 {"quoted": None, "mass_figures": dense["mass_figures"], "sentence_chars": dense["chars"],
                                  "dense_sentences": dense["sentences"]},
                                 "a sentence too dense to read figure by figure", True))
            continue
        quote = _quote(clause.get("unplaced_text") or clause["text"])
        checks.append(_check("unplaced", clause, "human_required",
                             _placeholder("logistics", f"limit/requirement not placed \u2014 {_ref(clause)}: \"{quote}\". The "
                                                       "tender states a mass or container term in a transport or packing context "
                                                       "here that the tool could not place; a person reads it and says whether it "
                                                       "limits the plan"),
                             {"quoted": quote}, "not placed by the reader", True))

    # crate structure: the plan's own verdict per crate; a pending design is a person's job, never a pass
    # (always one row, so a re-run without a plan names this statement as changed, not withdrawn)
    crate_clause = next((c for c in by_kind["crating"] if _STRENGTH_RE.search(c["text"])), None) or (handling or [None])[0]
    if not solved:
        checks.append(_check("crate_structure", crate_clause, "human_required",
                             _placeholder("the packing designer", f"crate structure. {no_plan_why}"),
                             {"n_boxes": None}, no_plan_why, True))
    else:
        st = plan.get("structure") or {}
        figures = {**{k: st.get(k) for k in ("n_boxes", "pass", "needs_reinforcement", "fail", "pending_design")},
                   "heaviest_unit_kg": unit_kg if fits else None}
        if st.get("n_boxes") and st.get("pass") == st.get("n_boxes") and unmodelled_packing:
            # the check is on the planner's own crates; the tender asks for packaging the planner does not model
            refs = _refs(handling)
            checks.append(_check("crate_structure", crate_clause, "partial",
                                 f"All {st.get('n_boxes')} crates of the planner's own crate model pass its structural check. "
                                 + _placeholder("the packing designer", f"the packaging {refs} asks for "
                                                                        f"({', '.join(stillage_words)}) is not modelled or checked"),
                                 figures, f"planner's crates pass; packaging of {refs} not modelled", False))
        elif st.get("n_boxes") and st.get("pass") == st.get("n_boxes"):
            checks.append(_check("crate_structure", crate_clause, "covered",
                                 f"All {st.get('n_boxes')} crates pass" if st.get("n_boxes") != 1 else "The one crate passes",
                                 figures, "structure check", False))
            checks[-1]["text"] += " the planner's structural check."
        else:
            said = {"pass": ("passes", "pass"), "needs_reinforcement": ("needs reinforcement", "need reinforcement"), "fail": ("fails", "fail"),
                    "pending_design": ("pending detailed design",) * 2}
            found = [f"{st[key]} {one if st[key] == 1 else many}" for key, (one, many) in said.items() if st.get(key)]
            checks.append(_check("crate_structure", crate_clause, "human_required",
                                 _placeholder("the packing designer", f"{unit} structure: of {st.get('n_boxes')} {packed}, {', '.join(found)}. "
                                              "The planner designs none of them"),
                                 figures, "detailed design", True))
    order = {kind: i for i, kind in enumerate(KINDS)}
    checks.sort(key=lambda c: order[c["kind"]])
    # a key names one statement: two statements of one kind under one clause number (4.9 and an unnumbered paragraph
    # the document reads as part of 4.9) get "#2", "#3" in document order. Keyed alike, compare() kept only one of them
    # and a changed figure (S3 6,472.8 -> 6,752.8 kg) was reported nowhere. The clause text's hash is not used: an
    # edited clause would then read as withdrawn + new instead of changed
    seen: Dict[str, int] = {}
    for check in checks:
        seen[check["key"]] = seen.get(check["key"], 0) + 1
        if seen[check["key"]] > 1:
            check["key"] = f"{check['key']}#{seen[check['key']]}"
    for i, check in enumerate(checks, 1):
        check["id"] = f"S{i}"
        check["sha256"] = _sha(json.dumps([check["text"], check["figures"], check["clause_sha256"]], ensure_ascii=False,
                                          sort_keys=True, default=str).encode("utf-8"))
    return checks


# ---------------------------------------------------------------------------------------------------------
# stay linked: compare with the previous record

#: statements a loading plan answers: with a new list and no plan they are all open again
_HEADLINE = ("containers_used", "max_cargo_kg", "max_gross_kg", "rows", "pieces", "cargo_net_kg", "container_type", "limit_kg",
             "heaviest_panel_kg", "heaviest_unit_kg")
_ON_THE_PLAN = ("containers_used", "gross_mass", "per_package_limit", "crate_structure", "delivery_sequence", "logistics_plan_submission")


def _when(stamp: Any) -> str:
    """"2026-12-24 17:50 (UTC+8)" of a record's UTC time, on this computer's clock."""
    try:
        local = datetime.fromisoformat(str(stamp)).astimezone()
    except ValueError:
        return str(stamp or "an unknown time")
    hours = (local.utcoffset().total_seconds() if local.utcoffset() else 0) / 3600
    return f"{local:%Y-%m-%d %H:%M} (UTC{hours:+g})"


def _pair(a: Any, b: Any, had: bool, has: bool) -> str:
    """"6 -> 8" for people: a figure that is not there reads "no plan" (that run made none) or "not stated"."""
    return " -> ".join(("no plan" if not plan else "not stated") if value is None else _kg(value) for value, plan in ((a, had), (b, has)))


def _unread_columns_moved(previous: Dict[str, Any], current: Dict[str, Any]) -> List[str]:
    """Columns the program does not read (楼层, Zone) whose content is not the same as in the previous run."""
    old = (previous.get("panel_list_reading") or {}).get("unread_columns_digest")
    new = (current.get("panel_list_reading") or {}).get("unread_columns_digest")
    if not isinstance(old, dict) or not isinstance(new, dict):
        return []               # one of the runs did not look: nothing can be said
    return [str(c) for c in dict.fromkeys([*new, *old]) if old.get(c) != new.get(c)]


def _without_number(text: Any) -> str:
    """A clause by its words: "4.2 Each container ..." and "4.3 Each container ..." are the same clause renumbered."""
    return re.sub(r"\s+", " ", _REF_RE.sub("", str(text or ""), count=1)).strip(" .:-–—\t").lower()


def _same_but_for_file_names(old: Dict[str, Any], new: Dict[str, Any], previous: Dict[str, Any], current: Dict[str, Any]) -> bool:
    """The same list saved under another name or as another kind of file: nothing the sentence says has changed."""
    if old.get("clause_sha256") != new.get("clause_sha256") or old.get("status") != new.get("status"):
        return False
    figures = [{k: v for k, v in (s.get("figures") or {}).items() if k != "panel_list"} for s in (old, new)]
    if figures[0] != figures[1]:
        return False
    said = str(old.get("text"))
    for role in ("tender", "panel_list"):
        a, b = (((r.get("inputs") or {}).get(role) or {}).get("name") for r in (previous, current))
        if a and b and a != b and len(a) > 4:
            said = said.replace(a, b)
    return said == str(new.get("text"))


def _clause_of(key: Any) -> str:
    return str(key).partition("@")[2].split("#")[0]


def compare(previous: Optional[Dict[str, Any]], current: Dict[str, Any],
            earlier_exports: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
    """What moved since the previous record, statement by statement. None when there is no previous record.

    ``earlier_exports``: Word copies an earlier run left in the folder. A Word export never overwrites (a person may
    have edited it), so the old statements live on in them: they are named, not deleted.
    ``compared_with`` names the earlier run (its files, its time, whether it had a plan). A list that changed while no
    plan was made is never "no statement changed": the change could not be checked, and that is what is said."""
    if previous is None:
        return None
    if not isinstance(previous, dict) or previous.get("schema") != SCHEMA:
        ids = [s["id"] for s in current.get("statements") or []]
        return {"previous_generated_at": None, "inputs_changed": [{"input": "record", "label": "previous link record unreadable"}],
                "changed": [], "unchanged": [], "withdrawn": [], "new": [{"id": i, "key": s["key"]} for i, s in
                                                                       zip(ids, current.get("statements") or [])],
                "needs_reconfirmation": ids,
                "summary": "the previous link record could not be read: every statement (" + ", ".join(ids) + ") needs confirmation"}
    had, has = bool(previous.get("plan")), bool(current.get("plan"))
    files = previous.get("inputs") or {}
    compared_with = {"panel_list": (files.get("panel_list") or {}).get("name"), "tender": (files.get("tender") or {}).get("name"),
                     "generated_at": previous.get("generated_at"), "had_plan": had}
    inputs = []
    for key, label in (("tender", "tender"), ("panel_list", "panel list"), ("plan", "plan")):
        old, new = (previous.get("inputs") or {}).get(key) or {}, (current.get("inputs") or {}).get(key) or {}
        if old.get("sha256") != new.get("sha256"):
            gone = "no plan" if key == "plan" else "no file"
            names = f" ({old.get('name') or gone} -> {new.get('name') or gone})" if old.get("name") != new.get("name") else ""
            inputs.append({"input": key, "label": label + names, "old_sha256": old.get("sha256"), "new_sha256": new.get("sha256")})
    old_keys = [s.get("key") for s in previous.get("statements") or []]
    new_keys = [s.get("key") for s in current.get("statements") or []]
    if len(set(old_keys)) != len(old_keys) or len(set(new_keys)) != len(new_keys):
        # a record written before keys were made unique (two "gross_mass@4.9"): matched by key, one statement of each
        # pair would drop out of every list. Nothing is matched: every statement is re-confirmed
        ids = [s["id"] for s in current.get("statements") or []]
        doubled = sorted({k for k in old_keys if old_keys.count(k) > 1} | {k for k in new_keys if new_keys.count(k) > 1})
        return {"previous_generated_at": previous.get("generated_at"), "compared_with": compared_with, "inputs_changed": inputs or
                [{"input": "record", "label": "statement keys not unique"}],
                "changed": [], "unchanged": [], "withdrawn": [], "new": [{"id": s["id"], "key": s["key"]} for s in
                                                                         current.get("statements") or []],
                "needs_reconfirmation": ids, "stale_exports": list(earlier_exports),
                "summary": (", ".join(i["label"] + " changed" for i in inputs) + "; " if inputs else "")
                           + f"statement keys repeat ({', '.join(doubled)}), so statements cannot be matched with the previous "
                             f"run: every statement ({', '.join(ids)}) needs re-confirmation"}
    old_by = {s["key"]: s for s in previous.get("statements") or []}
    new_by = {s["key"]: s for s in current.get("statements") or []}
    # which earlier statement is this one? First the one under the same clause by its words: a clause put in front moves
    # every number behind it, and then 4.3 is what 4.2 was. Then the one under the same number (the clause was edited).
    # Then the only one left of its kind: another type was chosen, or the tender now names a limit
    words = [{str(c.get("clause")): _without_number(c.get("text")) for c in r.get("clauses") or [] if isinstance(c, dict)} for r in (previous, current)]
    was: Dict[str, str] = {}

    def kind_of(key: str) -> str:
        return key.partition("@")[0]

    for key in new_by:
        said = words[1].get(_clause_of(key))
        same = [k for k in old_by if k not in was.values() and kind_of(k) == kind_of(key) and said and words[0].get(_clause_of(k)) == said]
        if same:
            was[key] = key if key in same else same[0]
    for key in new_by:
        if key not in was and key in old_by and key not in was.values():
            was[key] = key
    for kind in {kind_of(k) for k in new_by if k not in was}:
        left = [k for k in old_by if k not in was.values() and kind_of(k) == kind]
        right = [k for k in new_by if k not in was and kind_of(k) == kind]
        if len(left) == len(right) == 1:
            was[right[0]] = left[0]
    changed, unchanged, withdrawn, added = [], [], [], []
    moved: Dict[str, Tuple[Any, Any]] = {}
    for key, new in new_by.items():
        old = old_by.get(was.get(key, ""))
        if old is None:
            added.append({"id": new["id"], "key": key})
            continue
        if old.get("sha256") == new.get("sha256") or _same_but_for_file_names(old, new, previous, current):
            unchanged.append({"id": new["id"], "key": key, "previous_id": old.get("id")})
            continue
        diffs = {k: [old.get("figures", {}).get(k), v] for k, v in (new.get("figures") or {}).items()
                 if old.get("figures", {}).get(k) != v}
        # a figure the new run cannot state (the count, when the plan is not complete) moved too
        diffs.update({k: [v, None] for k, v in (old.get("figures") or {}).items()
                      if k in _HEADLINE and k != "rows" and v is not None and k not in (new.get("figures") or {})})
        for k, pair in diffs.items():
            moved.setdefault(k, tuple(pair))
        changed.append({"id": new["id"], "key": key, "previous_id": old.get("id"), "figures": diffs,
                        "clause_changed": old.get("clause_sha256") != new.get("clause_sha256"),
                        **({"renumbered": [_clause_of(was[key]), _clause_of(key)]} if _clause_of(was[key]) != _clause_of(key) else {}),
                        "status": [old.get("status"), new.get("status")]})
    tender_changed = any(i["input"] == "tender" for i in inputs)
    for key, old in old_by.items():
        if key not in was.values():
            # the subject is still answered, under another clause or another choice: the new statement takes its place
            instead = [s["id"] for k, s in new_by.items() if kind_of(k) == kind_of(key) and k not in was]
            withdrawn.append({"id": old.get("id"), "key": key, "text": old.get("text"), "replaced_by": instead,
                              "not_asked_any_more": bool(tender_changed and not instead and old.get("clause")),
                              "label": f"earlier {old.get('id')} ({KIND_TITLE.get(old.get('kind'), old.get('kind'))}, "
                                       + (f"{old.get('cite') or 'Clause ' + str(old.get('clause'))})" if old.get("clause")
                                          else "no clause)")})
    # a requirement that is new in the tender and that no statement answers: "no sentence is affected" would hide it
    known = {_without_number(c.get("text")) for r in (previous.get("clauses"), previous.get("clauses_not_used")) for c in r or [] if isinstance(c, dict)}
    unanswered = [str(c.get("cite") or c.get("clause")) for c in current.get("clauses_not_used") or [] if _without_number(c.get("text")) not in known] \
        if tender_changed else []
    unread = _unread_columns_moved(previous, current) if inputs else []
    if unread:
        # 楼层 or Zone was rewritten: the plan does not use the column, but the delivery sequence depends on it
        for same in [u for u in unchanged if new_by[u["key"]].get("kind") == "delivery_sequence"]:
            unchanged.remove(same)
            changed.append({**same, "figures": {}, "clause_changed": False, "unread_columns": unread,
                            "status": [old_by[same["key"]].get("status"), new_by[same["key"]].get("status")]})
        order = {s["id"]: i for i, s in enumerate(current.get("statements") or [])}
        changed.sort(key=lambda c: order[c["id"]])
    figure_line = "; ".join(f"{k.replace('_', ' ')} {_pair(a, b, had or a is not None, has or b is not None)}"
                            for k, (a, b) in moved.items() if k in _HEADLINE)
    recheck = [c["id"] for c in changed] + [a["id"] for a in added]
    recheck = [s["id"] for s in current.get("statements") or [] if s["id"] in recheck]          # in the order of the table
    unchecked: List[str] = []
    if inputs and not has:
        # nothing was planned, so nothing was compared: what the plan answers is open, whatever the texts say
        unchecked = [s["id"] for s in current.get("statements") or [] if s.get("kind") in _ON_THE_PLAN and s["id"] not in recheck]
        recheck = [s["id"] for s in current.get("statements") or [] if s["id"] in recheck or s["id"] in unchecked]
    # statement ids are renumbered per run: where one moved, say which earlier statement it answers
    named = [c["id"] + (f" (was {c['previous_id']})" if c.get("previous_id") and c["previous_id"] != c["id"] else "")
             for c in changed] + [f"{a['id']} (new)" for a in added]
    if not inputs:
        summary = f"no input changed since the previous run; {len(unchanged)} statements re-derived with the same figures"
    else:
        summary = ", ".join(i["label"] + " changed" for i in inputs)
        if figure_line:
            summary += f": {figure_line}"
        if not has:
            summary += ("; no plan was made, so the change could not be checked: read statements " + ", ".join(recheck)
                        + " again once there is a plan")
        elif not had:
            summary += ("; the earlier run had no plan, so there is nothing to compare the new figures with: statements "
                        + ", ".join(named) + " need confirmation")
        else:
            summary += ("; statements " + ", ".join(named) + " need re-confirmation") if named else "" if withdrawn else "; no statement changed"
        if unread:
            from packing_assistant.tools.pack_ship_solve import cell_text

            rows = [c["id"] for c in changed if c.get("unread_columns")]
            summary += (f"; the content of {', '.join(cell_text(c) for c in unread)} changed and the program does not read "
                        f"{'these columns' if len(unread) > 1 else 'this column'}: check the delivery sequence" + (f" ({', '.join(rows)})" if rows else ""))
        gone, replaced = [w for w in withdrawn if not w["replaced_by"]], [w for w in withdrawn if w["replaced_by"]]
        if gone:
            summary += "; withdrawn (remove from the bid): " + ", ".join(w["label"] for w in gone)
        if replaced:
            summary += "; replaced: " + ", ".join(f"{w['label']} by {', '.join(w['replaced_by'])}" for w in replaced)
        if unanswered:
            summary += "; new in the tender and answered by no statement: " + ", ".join(unanswered[:12]) + (" ..." if len(unanswered) > 12 else "")
        if earlier_exports:
            summary += "; earlier Word copies " + ", ".join(earlier_exports) + " still hold the previous statements - do not send them"
    return {"previous_generated_at": previous.get("generated_at"), "compared_with": compared_with, "inputs_changed": inputs,
            "not_checked": unchecked, "unread_columns_changed": unread, "unanswered_new": unanswered, "changed": changed,
            "unchanged": unchanged, "withdrawn": withdrawn, "new": added, "needs_reconfirmation": recheck,
            "stale_exports": list(earlier_exports) if inputs else [], "summary": summary}


# ---------------------------------------------------------------------------------------------------------
# matrix rows for the bid-book, and the English section

_STATUS_DEV = {"covered": "No Deviation", "partial": "Partial Deviation", "gap": "Negative Deviation",
               "human_required": "Pending SME", "pending": "To confirm"}


def _requirement_ref(check: Dict[str, Any]) -> str:
    if not check["clause"]:
        return "(no clause)"
    cite = check.get("cite")
    return f"ITT {check['clause']}" if not cite or cite == f"Clause {check['clause']}" else f"ITT {cite}"


def matrix_rows(checks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for c in checks:
        rows.append({"req_id": c["key"], "title": f"{KIND_TITLE[c['kind']]} ({c['id']})", "category": "transport",
                     "item_kind": "logistics_clause", "requirement_ref": _requirement_ref(c),
                     "owner": c["owner"], "risk": "high", "requirement_type": "mandatory", "status": c["status"],
                     "proposal_location": f"§6 Logistics {c['id']}", "compliance_label": _STATUS_DEV.get(c["status"], "To confirm"),
                     "evidence": {"type": "packing_link", "figures": c["figures"], "note": c["note"]},
                     "snippets": [c["clause_text"]] if c["clause_text"] else [], "exact_text": c["clause_text"]})
    return rows


def _cell(value: Any) -> str:
    return str(value if value is not None else "—").replace("|", "/").replace("\n", " ")


# How a plan figure reads in the bid-book and the report: words, not the record's keys (the keys stay in the JSON).
_FIGURE_LABEL = {
    "clause_names": "clause names {}", "plan_container_type": "plan made in {}", "type_source": "type from {}",
    "source": "type source: {}", "containers_used": "{} containers used", "container_type": "type {}",
    "rows": "{} rows", "stopped_at": "the search stopped at {} containers", "panels_per_unit": "{} panels per stillage",
    "max_panels": "at most {} allowed",
    "stillages": "{} stillages", "heaviest_panel_kg": "heaviest panel {} kg", "heaviest_unit_kg": "heaviest packed unit about {} kg",
    "heaviest_unit": "it is a {}",
    "with_approval_only": "{} only with approval", "vehicle_limit_kg": "vehicle limit {} kg", "access_terms": "{}", "limit_per": "per {}",
    "pieces": "{} pieces", "cargo_net_kg": "{} kg net", "panel_list": "panel list {}",
    "crates": "{} crates", "limit_kg": "limit {} kg", "limit_basis": "limit on {} mass",
    "heaviest_container_no": "heaviest is container {}", "max_cargo_kg": "{} kg cargo", "container_tare_kg": "{} kg tare",
    "max_gross_kg": "{} kg gross", "containers": "of {} containers", "margin_kg": "{} kg margin",
    "mid50": "CTU mid-length mass share {}", "asks_for": "the clause asks for {}", "n_boxes": "{} crates checked",
    "pass": "{} pass", "needs_reinforcement": "{} need reinforcement", "fail": "{} fail",
    "pending_design": "{} pending detailed design", "rows_per_container": "rows by container: {}",
    "mass_figures": "{} mass figures in one sentence", "sentence_chars": "sentence of {} characters",
    "dense_sentences": "{} such sentence(s)",
}


def _figure_value(key: str, value: Any) -> str:
    if key == "can_fit":
        return "all crates placed" if value is True else "NOT all crates placed"
    if key == "mid50" and isinstance(value, (int, float)) and not isinstance(value, bool) and value <= 1:
        return f"{value * 100:.0f}%"
    return str(_kg(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value)


#: figures for programs: a fingerprint and a code. They decide what must be checked again; nobody reads them
_NOT_PRINTED = ("loads", "reason", "packaging_open")


def counted(words: str, value: Any) -> str:
    """"{} crates" for one crate is "{} crate"."""
    return re.sub(r"^(\{\} (?:container|piece|crate|stillage|row))s\b", r"\1", words) if value == 1 and value is not True else words


def _figure_text(figures: Dict[str, Any]) -> str:
    parts = []
    for k, v in figures.items():
        if v in (None, "", [], {}) or k in _NOT_PRINTED:
            continue
        text = _figure_value(k, v)
        parts.append(text if k == "can_fit" else counted(_FIGURE_LABEL.get(k, k.replace("_", " ") + " {}"), v).format(text))
    return "; ".join(parts) or "—"


def _compared(changes: Dict[str, Any]) -> str:
    """The earlier run, named: "panels_A.xlsx, 2026-12-24 17:46 (UTC+8)"."""
    run = changes.get("compared_with") or {}
    return ", ".join(p for p in (run.get("panel_list"), _when(run.get("generated_at") or changes.get("previous_generated_at"))) if p)


def _cites(clauses: Sequence[Dict[str, Any]], limit: int = 12) -> str:
    return _refs(clauses[:limit]) + (f" and {len(clauses) - limit} more" if len(clauses) > limit else "")


def logistics_section(record: Dict[str, Any]) -> str:
    """Chapter 6 of the English bid-book, written from the plan. Each statement cites its clause and figure."""
    from packing_assistant.bidbook.templates_en import STATUS_EN

    inputs = record["inputs"]
    decision = record["container"]
    lines = ["## 6. Logistics & Packing (linked to the loading plan)", "",
             "> DRAFT. Every statement below cites the ITT clause it answers and the loading-plan figure behind it "
             f"(`{LINK_FILE}`). Text in `[TO CONFIRM ...]` is not supported by the plan and waits for the named person. "
             "The plan is an internal draft: a person confirms it before any booking. Qualifications and price are not "
             "written here.", "",
             f"- Tender: `{inputs['tender']['name']}` (sha256 {inputs['tender']['sha256'][:12]})",
             f"- Panel list: `{inputs['panel_list']['name']}` (sha256 {inputs['panel_list']['sha256'][:12]})",
             "- Loading plan: " + (f"`{PLAN_FILE}` (sha256 {inputs['plan']['sha256'][:12]})" if inputs["plan"]["sha256"] else "none - no plan was made"),
             f"- Container type: {decision['reason']}", ""]
    changes = record.get("changes_since_previous")
    if changes and changes.get("inputs_changed"):
        lines += [f"> **Changed since the previous run ({_compared(changes)}):** {changes['summary']}.", ""]
    skipped = record.get("clauses_not_used") or []
    if skipped:
        lines += [f"> **{len(skipped)} clause{'s' if len(skipped) > 1 else ''} of the tender's packing and delivery chapters "
                  f"{'are' if len(skipped) > 1 else 'is'} not answered below:** {_cites(skipped)}. The program did not use "
                  f"{'them' if len(skipped) > 1 else 'it'}; a person reads {'them' if len(skipped) > 1 else 'it'} (text in `{REPORT_FILE}`).", ""]
    lines += ["| Stmt | ITT clause | Check | Status | Plan figure |", "|---|---|---|---|---|"]
    for s in record["statements"]:
        status = STATUS_EN.get(s["status"], s["status"])
        lines.append(f"| {s['id']} | {_cell(s['clause'])} | {KIND_TITLE[s['kind']]} | {status} | {_cell(_figure_text(s['figures']))} |")
    lines.append("")
    for s in record["statements"]:
        lines.append(f"**{s['id']} ({s.get('cite') or ('Clause ' + s['clause'] if s['clause'] else 'no clause')}).** {s['text']}")
        lines.append("")
    return "\n".join(lines)


def _annex_a(record: Dict[str, Any]) -> str:
    plan = record.get("plan") or {}
    lines = ["## Annex A — Loading plan summary", ""]
    if not plan:
        return "\n".join(lines + ["No loading plan was made; see §6.", ""])
    complete = plan.get("can_fit") is True
    for key, label in (("container_type", "Container type"),
                       ("containers_used", "Containers used" if complete else "Containers filled when the search stopped (no count)"),
                       ("can_fit", "Everything placed"), ("n_boxes", "Crates and stillages"),
                       ("utilization", "Volume utilisation"), ("weight_utilization", "Weight utilisation"),
                       ("mid50", "CTU mid-length mass share")):
        value = plan.get(key)
        lines.append(f"- {label}: " + ({True: "yes", False: "no"}[value] if isinstance(value, bool) else
                                       _figure_value(key, value) if key == "mid50" and value is not None else str(value)))
    from packing_assistant.tools.pack_ship_solve import cell_text

    what = "stillages or crates" if (plan.get("packaging_model") or {}).get("kind") == "stillage" else "crates"
    for item in plan.get("per_container") or []:
        lines.append(f"- container {item.get('container_no')}: {item.get('boxes')} {what}, {_kg(item.get('cargo_kg'))} kg cargo "
                     f"(panels + {what}), rows {', '.join(f'{cell_text(r)} x {n}' for r, n in (item.get('rows') or {}).items())}")
    return "\n".join(lines) + "\n"


def report_markdown(record: Dict[str, Any]) -> str:
    """The one-page link report: clauses, matrix, statements, what changed. For the bid and logistics leads."""
    lines = ["# Tender <-> packing link (internal draft)", "",
             "Not for submission (submit_blocked = true). A person confirms the loading plan before any booking.", "",
             "## Inputs", ""]
    for key in ("tender", "panel_list", "plan"):
        item = record["inputs"][key]
        lines.append(f"- {key}: {item.get('name') or '—'} · sha256 {item.get('sha256') or '—'}")
    read = record.get("panel_list_reading") or {}
    if totals_sentence(record.get("panel_list_totals")):
        lines.append(f"- panel list holds: {totals_sentence(record['panel_list_totals'])}")
    if read.get("summary"):
        lines.append(f"- panel list read: {read['summary']}")
    left_out, assumed = list_caveats(read)
    lines += [f"- NOT in the plan: {text}" for text in left_out] + [f"- assumed: {text}" for text in assumed]
    if read.get("unmapped_columns"):
        from packing_assistant.tools.pack_ship_solve import cell_text

        lines.append("- panel list columns not read: " + ", ".join(cell_text(c) for c in read["unmapped_columns"]))
    lines += ["", f"Container type: {record['container']['reason']}", "", "## Logistics clauses found in the tender", ""]
    if not record["clauses"]:
        lines.append("- none: the tender states no logistics requirement the tool recognises; a person checks it.")
    for c in record["clauses"]:
        # the tender's words, marked as a quotation: text planted in a tender reads as quoted input, never as ours
        lines.append(f"- {c.get('cite') or 'Clause ' + c['clause']} ({', '.join(c['kinds'])}), quoted from the tender: “{c['text']}”")
    skipped = record.get("clauses_not_used") or []
    if skipped:
        lines += ["", "## Clauses in the logistics chapters that were not used", "",
                  "The program found no use for these. No statement answers them: a person reads each one.", ""]
        # the heading is the tender's as well: a short line planted above a clause reads as its heading
        lines += [f"- {c['cite']} (under “{c['heading']}”), quoted from the tender: “{c['text']}”" for c in skipped]
    lines += ["", "## Response matrix (logistics)", "", "| Stmt | Clause | Check | Status | Owner | Plan figure | Note |",
              "|---|---|---|---|---|---|---|"]
    for s in record["statements"]:
        lines.append(f"| {s['id']} | {_cell(s['clause'])} | {KIND_TITLE[s['kind']]} | {s['status']} | {s['owner']} | "
                     f"{_cell(_figure_text(s['figures']))} | {_cell(s['note'])} |")
    lines += ["", "## Statements", ""]
    lines += [f"- {s['id']}: {s['text']}" for s in record["statements"]]
    changes = record.get("changes_since_previous")
    lines += ["", "## Changes since the previous run", ""]
    if not changes:
        lines.append("- first run: no previous link record in this folder.")
    else:
        lines.append(f"- compared with: {_compared(changes)}")
        lines.append(f"- {changes['summary']}")
        run = changes.get("compared_with") or {}
        had, has = run.get("had_plan") is not False, bool(record.get("plan"))
        for c in changes["changed"]:
            diffs = "; ".join(f"{k} {_pair(a, b, had or a is not None, has or b is not None)}" for k, (a, b) in c["figures"].items()) or (
                "a column the program does not read changed" if c.get("unread_columns") else "wording")
            was = f" (was {c['previous_id']})" if c.get("previous_id") and c["previous_id"] != c["id"] else ""
            lines.append(f"- {c['id']}{was} changed ({diffs}){' - its clause text changed' if c['clause_changed'] else ''}: re-confirm")
        for ident in changes.get("not_checked") or []:
            lines.append(f"- {ident} could not be checked: no plan was made")
        for c in changes["new"]:
            lines.append(f"- {c['id']} is new: confirm")
        for c in changes["withdrawn"]:
            lines.append(f"- {c.get('label') or c['id']} withdrawn: remove it from the bid ({str(c.get('text') or '')[:120]})")
        if changes["unchanged"]:
            lines.append("- re-derived with the same figures: " + ", ".join(c["id"] for c in changes["unchanged"]))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------------------
# the run

#: the most tender text (UTF-8 bytes) run_link reads in this context; None: no limit (the CLI, an agent turn). The web
#: upload sets one (gateway/web_link.py) and turns "too_large" into a 413 - known only once a .docx / .pdf is read.
_TEXT_LIMIT: ContextVar[Optional[Dict[str, int]]] = ContextVar("tender_text_limit", default=None)


@contextmanager
def tender_text_limit(max_bytes: int) -> Iterator[Dict[str, int]]:
    """Within the block run_link refuses tender text over ``max_bytes``; the yielded dict then holds "too_large"
    (the text's size). The tool's worker thread sees it through contextvars.copy_context(), as ToolEngine runs it."""
    seen = {"max_bytes": int(max_bytes)}
    token = _TEXT_LIMIT.set(seen)
    try:
        yield seen
    finally:
        _TEXT_LIMIT.reset(token)


def _tender_text(path: Path, limit: int) -> str:
    """The job folder's reader, and for Word the same reader with tabs and line breaks kept: "3.2.9<tab>The ..." is
    clause 3.2.9 (tools/tender_ingest.docx_text)."""
    from packing_assistant.office_job import _resolve_job_file, read_material
    from packing_assistant.tools.tender_ingest import docx_text

    target = _resolve_job_file(path)
    return docx_text(target.read_bytes(), limit) if target.suffix.lower() == ".docx" else read_material(target, limit)


def _read_tender(path: Path) -> str:
    from packing_assistant.office_job import DOCUMENT_FILE_CHARS, read_material_checked

    body, why = read_material_checked(path, DOCUMENT_FILE_CHARS, reader=_tender_text)
    if why:
        raise ValueError(f"the tender {path.name} could not be read: {why}")
    limit = _TEXT_LIMIT.get()
    if limit is not None:
        size = len(body.encode("utf-8"))
        if size > limit["max_bytes"]:
            limit["too_large"] = size
            raise ValueError(f"the tender {path.name} has {size // 1024} kB of text; at most {limit['max_bytes'] // 1024} kB "
                             "is read here")
    return body


def earlier_exports(folder: str) -> List[str]:
    """Word copies of the link report and bid-book already in ``folder`` (from earlier runs)."""
    root = Path(folder) if folder else None
    if not root or not root.is_dir():
        return []
    stems = (Path(REPORT_FILE).stem, Path(BIDBOOK_FILE).stem)
    return sorted(p.name for p in root.glob("*.docx") if any(p.stem == s or p.stem.startswith(s + "-") for s in stems))


def run_link(tender_path: str, packing_list: str, *, previous: Optional[Dict[str, Any]] = None,
             project_name: str = "", now: Optional[str] = None, exports: Sequence[str] = (),
             container_type: Optional[str] = None, panels_per_stillage: Optional[int] = None) -> Dict[str, Any]:
    """ITT + panel list -> clauses, plan, matrix rows, statements, bid-book, link record (and what changed).

    ``container_type``: the type the request names, when a person chose it (the ITT names none, several, or a size
    only). It is planned as asked; a clause that names another type then reads human_required, never covered.
    ``panels_per_stillage``: how many panels one stillage holds (1 to 30), when a person says so. The planner is told
    about stillages when a clause asks for them or when this is given (stillage_option)."""
    from packing_assistant.bidbook.sg_facade import build_sg_facade_bidbook
    from packing_assistant.tools.pack_ship_solve import load_materials, plan_record_json, reading_sentence, run_plan
    from packing_assistant.tools.tender_parse import (_count_by, _readiness_score, build_response_matrix, open_actions,
                                                      parse_tender_text)

    from packing_assistant.office_job import _resolve_job_file

    if panels_per_stillage is not None and (isinstance(panels_per_stillage, bool) or not isinstance(panels_per_stillage, int)
                                            or not 1 <= panels_per_stillage <= 30):
        raise ValueError("panels per stillage: a whole number from 1 to 30")
    # both inputs through the job folder's read guard (inside the job root, no secrets), as every job-file read
    tender, table = _resolve_job_file(Path(tender_path)), _resolve_job_file(Path(packing_list))
    text = _read_tender(tender)
    not_used: List[Dict[str, Any]] = []
    clauses = logistics_clauses(text, source=tender.name, not_used=not_used)
    _checkpoint()           # between phases too: a run past its deadline stops before the next one
    decision = container_decision(clauses, requested=container_type)
    plan: Optional[Dict[str, Any]] = None
    # the list is read whether or not it is planned: its rows, pieces and mass are always stated
    listed = load_materials(file_path=str(table))
    _checkpoint()
    stillage = stillage_option(clauses, panels_per_stillage)
    if decision["type"]:
        options = {**({"panel_stillage": stillage} if stillage else {}),
                   **({"no_stacking": True} if any("no stacking" in (c.get("unmodelled") or []) for c in clauses) else {}),
                   "keep_upright": True}
        plan = plan_within(run_plan, container_cap(clauses, decision["type"]), options, None if stillage else stillage_option(clauses, anyway=True),
                           file_path=str(table), container_type=decision["type"], lang="en")
    solved = bool(plan and plan.get("ok") and plan.get("source") == "solver")
    reading = ((plan or {}).get("parse") or {}).get("reading") or listed.get("reading") or {}
    totals = list_totals(listed.get("materials") or [], reading)
    checks = build_checks(clauses, decision, plan, table.name, totals=totals)
    # a clause the reader sorted ("a crate is mentioned") and no statement answers is in front of a person like the others
    answered = {c["clause"] for c in checks}
    not_used += [{"clause": c["clause"], "cite": c.get("cite"), "locator": c.get("locator"), "heading": _quote(c.get("heads") or "", 160),
                  "text": _quote(c["text"], _QUOTE_CHARS)} for c in clauses if c["clause"] not in answered]
    keys = [c["key"] for c in checks]
    if len(set(keys)) != len(keys):
        # compare() matches statements by key: a repeated key would hide a changed statement on the next run
        raise RuntimeError(f"statement keys are not unique: {keys}")
    record: Dict[str, Any] = {
        "schema": SCHEMA,
        "generated_at": now or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": {"tender": {"name": tender.name, "sha256": _sha(tender.read_bytes())},
                   "panel_list": {"name": table.name, "sha256": _sha(table.read_bytes())},
                   "plan": {"name": PLAN_FILE if solved else None, "sha256": plan_sha256(plan) if solved else None}},
        "container": decision,
        "materials_source": "panel_list",
        "clauses": [{k: c.get(k) for k in ("clause", "cite", "locator", "kinds", "text", "sha256")} for c in clauses],
        # clauses under a packing / transport / delivery heading that no statement answers, with their text
        "clauses_not_used": not_used,
        "panel_list_totals": totals,
        "stillage_request": stillage,
        "plan": ({**{k: plan.get(k) for k in ("container_type", "containers_used", "n0", "can_fit", "n_boxes", "utilization",
                                             "weight_utilization", "mid50", "per_container", "conservation", "structure")},
                  **{k: plan[k] for k in ("estimate_containers", "packaging_model", "search", "load_limit", "limit_not_kept", "upright_containers") if k in plan}}
                 if solved else None),
        "plan_refusal": None if solved else {k: (plan or {}).get(k) for k in ("source", "error", "detail", "needs_human")} if plan else
                        {"source": "not_run", "error": "container_type_undecided", "detail": decision["reason"]},
        "statements": [{k: c[k] for k in ("id", "key", "kind", "clause", "cite", "locator", "clause_sha256", "status", "text",
                                          "figures", "note", "placeholder", "owner", "sha256")} for c in checks],
        "confirmed_by_person": False,
        "submit_blocked": True,
    }
    read_note = reading_sentence(reading)
    unread = [str(c) for c in reading.get("unmapped_columns") or []]
    kept = {k: reading[k] for k in _READING_KEYS if reading.get(k) not in (None, [], {})}
    if read_note or unread or kept:
        # how the panel list was read, when it was more than "row 1 is the header, every column read, mm and kg", and
        # what the reader says about sheets, rows and columns it did not use
        record["panel_list_reading"] = {
            "summary": read_note, "header_rows": reading.get("header_rows"), "name_from": reading.get("name_from"),
            "unit_conversions": [u for u in reading.get("units") or [] if u.get("to_mm", u.get("to_kg")) not in (1, 1.0)],
            "skipped_summary_rows": reading.get("skipped_summary_rows") or [],
            "unmapped_columns": unread, **kept}
    record["changes_since_previous"] = compare(previous, record, exports)

    _checkpoint()
    parsed = parse_tender_text(text, source="tender-packing-link")
    _checkpoint()
    reqs = list(parsed.get("requirements") or [])
    base = build_response_matrix(reqs, packing_summary=None)
    rows = [r for r in _readable_refs(base["rows"], text, tender.name, parsed) if r.get("category") not in ("transport", "packaging")] + matrix_rows(checks)
    summary = {"n": len(rows), **{s: sum(1 for r in rows if r["status"] == s)
                                  for s in ("covered", "partial", "pending", "human_required", "gap", "review")},
               "by_owner": _count_by(rows, "owner"), "by_risk": _count_by(rows, "risk")}
    summary["readiness_score"] = _readiness_score(summary)
    matrix = {"schema": "tender.response_matrix.v1", "tool": "tender.packing_link", "rows": rows, "summary": summary}
    bidbook = build_sg_facade_bidbook(tender_text=text, parsed=parsed, matrix=matrix, open_actions=open_actions(matrix),
                                      project_title=project_name or None, logistics_section=logistics_section(record),
                                      annex_a=_annex_a(record))
    deliverables = [{"name": REPORT_FILE, "text": report_markdown(record)},
                    {"name": BIDBOOK_FILE, "text": bidbook["markdown"]},
                    {"name": LINK_FILE, "text": json.dumps(record, ensure_ascii=False, indent=2) + "\n"}]
    if solved:
        deliverables.append({"name": PLAN_FILE, "text": plan_record_json(plan, table.name)})
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in ("covered", "partial", "gap", "human_required")}
    reply = (f"Linked {tender.name} and {table.name}: {len(clauses)} logistics clauses, {len(checks)} statements "
             f"({counts['covered']} covered by the plan, {counts['partial']} partial, {counts['gap']} gap, "
             f"{counts['human_required']} for a person). "
             + _plan_sentence(plan, decision, solved, checks) + " "
             + (f"Panel list: {totals_sentence(totals)}. " if totals_sentence(totals) else "")
             + (f"Panel list read: {read_note}. " if read_note else "")
             + (_unread_columns(unread, solved, plan) + " " if unread else "")
             + (f"{len(not_used)} clause{'s' if len(not_used) > 1 else ''} of the packing and delivery chapters "
                f"{'were' if len(not_used) > 1 else 'was'} not used: {_cites(not_used, 6)} (text in {REPORT_FILE}). " if not_used else "")
             + (f"Since the previous run ({_compared(record['changes_since_previous'])}): "
                f"{record['changes_since_previous']['summary']}. " if record["changes_since_previous"] else "")
             + "Internal draft, not for submission; a person confirms the plan before booking.")
    return {"ok": True, "schema": SCHEMA, "record": record, "statements": record["statements"], "matrix": matrix,
            "handoff": parsed.get("handoff"), "bidbook_markdown": bidbook["markdown"], "deliverables": deliverables,
            "plan": plan, "reply": reply, "submit_blocked": True}


#: what the reader says about the list besides its columns (tools/table_mapper.py, the parse's ``reading``)
_READING_KEYS = ("sheet", "sheets_not_read", "rows_used", "pieces", "total_kg", "rows_not_used", "assumptions", "problems",
                 "unread_columns_digest")


def _unread_columns(columns: Sequence[str], solved: bool, plan: Optional[Dict[str, Any]]) -> str:
    from packing_assistant.tools.pack_ship_solve import cell_text, unread_columns_sentence

    if not solved and plan:
        return unread_columns_sentence({"unmapped_columns": list(columns)})       # often why a weight or a size is "missing"
    return (f"Columns not read: {', '.join(cell_text(c) for c in columns[:6])}" + (" ..." if len(columns) > 6 else "")
            + "; the plan does not use what they hold.")


def _plan_sentence(plan: Optional[Dict[str, Any]], decision: Dict[str, Any], solved: bool, checks: Sequence[Dict[str, Any]]) -> str:
    """The plan in one sentence. The number a search stopped at is never printed as a container count."""
    if solved and plan and plan.get("can_fit") is True:
        return f"Plan {plan.get('containers_used')} x {plan.get('container_type')} ({decision['reason'].rstrip('.')})."
    if solved and plan:
        unit = "stillage" if (plan.get("packaging_model") or {}).get("kind") == "stillage" else "crate"
        return f"No complete plan, so no count or mass is stated: {_not_complete(plan, plan.get('container_type'), unit)}."
    if not decision["type"]:
        # on the page the box is there to choose in; a typed request says it in words
        typed = "" if _TEXT_LIMIT.get() is not None else " In a typed request, name the type, for example 'in 40HQ'."
        return f"No plan: {decision['reason']}" + (typed if _CHOOSE in decision["reason"] else "")
    return _why_no_plan(plan)


def _readable_refs(rows: Sequence[Dict[str, Any]], text: str, source: str, parsed: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The rows of the other chapters, with "L10,L24" (lines of the converted text, which Word does not show) turned
    into the tender's own numbers or the first words of the paragraph. Left as they are when the lines do not match."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]       # what the parse counts
    if parsed.get("n_lines") != len(lines) or not any(re.match(r"L\d+\b", str(r.get("requirement_ref") or "")) for r in rows):
        return list(rows)

    def key(line: str) -> str:
        return re.sub(r"\s+", " ", line).strip()[:80]

    named: Dict[str, set] = {}
    for unit in _clause_units(text, source):
        named.setdefault(key(unit["text"]), set()).add(unit["clause"])
    where = {}
    for number, line in enumerate(lines, 1):
        found = named.get(key(line)) or set()
        # a line that stands in the tender twice under two numbers is named by its words
        where[f"L{number}"] = next(iter(found)) if len(found) == 1 else (_explicit_ref(line) or _by_words(line))[0]

    def shown(ref: str) -> str:
        return ", ".join(dict.fromkeys(where.get(part.strip(), part.strip()) for part in ref.split(",")))

    return [{**r, "requirement_ref": shown(str(r["requirement_ref"]))} if re.match(r"L\d+\b", str(r.get("requirement_ref") or "")) else r
            for r in rows]


def _why_no_plan(plan: Optional[Dict[str, Any]], limit: int = 4) -> str:
    """Why there is no plan and what a person corrects first, in sentences. The questions name the sheet row and the
    mark; the planner's codes ("missing_weight") are for programs and stay in the record."""
    from packing_assistant.bidbook.link_view import no_plan_reason

    rows = [r for r in (plan or {}).get("needs_human") or [] if isinstance(r, dict)]
    detail = (plan or {}).get("detail") or []
    detail = [detail] if isinstance(detail, str) else list(detail)
    # one text for many rows is said once; what the list lacks as a whole is said when no row says it
    said = list(dict.fromkeys(str(r["ask"]).strip() for r in rows if r.get("ask"))) or list(dict.fromkeys(str(d).strip() for d in detail))
    more = f" ({len(said) - limit} more in {LINK_FILE})" if len(said) > limit else ""
    return (f"No plan yet. {no_plan_reason((plan or {}).get('error'), rows=len(rows))}"
            + (" To correct first: " + " ".join(s if s.endswith((".", "?", "!")) else s + "." for s in said[:limit]) + more if said else ""))


def load_previous(path: str) -> Optional[Dict[str, Any]]:
    """The previous link record in the output folder, if any. An unreadable one is reported, not trusted."""
    target = Path(path) if path else None
    if not target or not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": "unreadable"}
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------------------------------------------
# the record, read back: what a model may explain and a question may be answered from

RECORD_VIEW = "tender.link_record.view.v1"
_VIEW_TEXT = 320


def link_record_view(record: Dict[str, Any], *, where: str = "") -> Dict[str, Any]:
    """The link record as a read-only tool result: every status, figure and clause text a reply may use, labelled so a
    small model cannot misread one figure for another (the heaviest container's gross mass is not the container's
    rated payload). Nothing here is computed afresh: it is the record as it was written."""
    statements = [s for s in record.get("statements") or [] if isinstance(s, dict)]
    plan = record.get("plan") or None
    decision = record.get("container") or {}
    heaviest = next((dict(s.get("figures") or {}) for s in statements if s.get("kind") == "gross_mass"
                     and (s.get("figures") or {}).get("max_gross_kg") is not None), None)
    if heaviest is None and plan and plan.get("can_fit") is True and plan.get("per_container"):
        heaviest = heaviest_container(plan["per_container"], plan.get("container_type") or decision.get("type"))
    if heaviest is not None:
        heaviest = {k: heaviest.get(k) for k in ("heaviest_container_no", "max_cargo_kg", "container_tare_kg", "max_gross_kg",
                                                 "containers", "limit_kg") if k in heaviest}
    counts = {s: sum(1 for c in statements if c.get("status") == s) for s in ("covered", "partial", "gap", "human_required")}
    return {
        "ok": True, "schema": RECORD_VIEW, "record": where or LINK_FILE, "generated_at": record.get("generated_at"),
        "inputs": {role: (record.get("inputs") or {}).get(role, {}).get("name") for role in ("tender", "panel_list")},
        "container_type": decision.get("type"), "container_source": decision.get("source"),
        "plan": ({"container_type": plan.get("container_type"), "containers_used": plan.get("containers_used"),
                  "can_fit": plan.get("can_fit")} if plan else None),
        "plan_refusal": record.get("plan_refusal"),
        "heaviest_container": heaviest,
        "labels": {"max_cargo_kg": "panels with their crates or stillages in the heaviest loaded container, no container tare",
                   "max_gross_kg": "max_cargo_kg + container tare: the gross mass of the heaviest loaded container",
                   "limit_kg": "the clause's limit, not a plan figure"},
        "counts": counts,
        "statements": [{"id": s.get("id"), "clause": s.get("clause"), "kind": s.get("kind"), "status": s.get("status"),
                        "text": str(s.get("text") or "")[:_VIEW_TEXT]} for s in statements],
        "clauses": [{"clause": c.get("clause"), "text": str(c.get("text") or "")[:_VIEW_TEXT]}
                    for c in record.get("clauses") or [] if isinstance(c, dict)],
        "confirmed_by_person": record.get("confirmed_by_person") is True,
        "submit_blocked": True,
        "rule": ("Statuses, figures and the container type are the record's. Explain them; do not change them. A person "
                 "confirms every statement before booking or submission."),
    }


def latest_link_record(roots: Sequence[Path], session_dir: Optional[Path] = None) -> Optional[Path]:
    """The link record a question means: this session's own, else the newest one under the given output roots."""
    if session_dir is not None:
        own = [p for p in session_dir.rglob(LINK_FILE) if p.is_file()]
        if own:
            return max(own, key=lambda p: p.stat().st_mtime)
    found = [p for root in roots if root and root.is_dir() for p in root.rglob(LINK_FILE) if p.is_file()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None
